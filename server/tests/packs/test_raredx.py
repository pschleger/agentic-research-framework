"""The raredx pack (packs/raredx): its driver of the site's script (desk.py),
its checker, its fixtures, and a run of it through the service.

Each test builds a stand-in world in a temporary directory: the
rare-diseases repository (`upstream.git`, a local bare repository); the
owner's plain clone of it at `<project>/workspace/rare-diseases`, whose
`origin` names the GitHub address; a front of the real git (standins/git)
that points that address at the local repository for the commands that reach
a remote; a stand-in `tools/rare.sh` committed in the repository
(standins/rare.py), whose answers from the desk a test scripts; and a
stand-in `gh` on a PATH the test builds. HOME is a directory of the test's
own. No test makes a network request.

desk.py waits PAUSE_S (3 s) between two calls that reach the desk. The tests
run a copy of the pack whose PAUSE_S is 0 (`FAST`), and test the pause itself
in-process with `time.sleep` replaced.
"""
import hashlib
import importlib.machinery
import importlib.util
import json
import os
import pathlib
import shutil
import subprocess
import sys
import tomllib

import pytest

from arf.ledger import FileLedger
from arf.pack import load_pack, tree_hash
from arf.selftest import run_fixtures
from arf.service import LedgerService

from helpers import COORD, OWNER, R1, W1, decided

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
PACK = REPO / "packs" / "raredx"
STANDINS = HERE / "standins"
LOGIN = "tester"
UPSTREAM = "https://github.com/open-goat/rare-diseases.git"
UNIT = "U-00000000000000a1"

LINK_TEXT = "Imatinib is used in chronic myeloid leukemia."
EX_TEXT = ("Imatinib inhibited KIT in patients with gastrointestinal stromal tumours. "
           "Mutations in KIT cause gastrointestinal stromal tumours.")
VF_TEXT = ("[ab12:s1] Loss-of-function variants in GENE1 cause disease X in most patients.\n"
           "[ab12:s2] Patients carried truncating alleles and showed reduced enzyme activity.")
PAPER = ("## Abstract\nImatinib inhibited KIT signalling in cultured cells from patients.\n"
         "## Results\nNo further effect was seen.\n")


def sha(data):
    return hashlib.sha256(data if isinstance(data, bytes) else data.encode("utf-8")).hexdigest()


def at(text, words):
    i = text.encode("utf-8").index(words.encode("utf-8"))
    return {"start": i, "end": i + len(words.encode("utf-8")), "quote": words}


CLAIM = {"subject": "CHEMBL:CHEMBL941", "relation": "inhibits", "object": "HGNC:6342",
         "effect": "positive", "organism": "human", "study": "cohort",
         "spans": [at(EX_TEXT, "Imatinib inhibited KIT")]}
ANSWERS = {
    "link": {"id": "MONDO:0011996"},
    "extract": {"claims": [CLAIM, {
        "subject": "HGNC:6342", "relation": "causes", "object": "MONDO:0011719",
        "effect": "positive", "organism": "human", "study": "cohort",
        "spans": [at(EX_TEXT, "Mutations in KIT cause gastrointestinal stromal tumours")],
        "direction": {"value": "unclear"}}]},
    "review": {"verdicts": [{"slot": "claims[CHEMBL:CHEMBL941|HGNC:6342].effect", "choice": "a",
                             "spans": [at(EX_TEXT, "Imatinib inhibited KIT")]}]},
    "verify": {"relation": "not_stated"},
    "read": {"claims": [{"type": "drug_target", "subject": "CHEMBL:CHEMBL941",
                         "object": "UNIPROT:P10721", "effect": "decreases",
                         "evidence": "human_cells", "section": "abstract",
                         "quotes": ["Imatinib inhibited KIT signalling in cultured cells"]}]},
}


def answer_bytes(kind):
    return json.dumps(ANSWERS[kind], indent=1).encode("utf-8") + b"\n"


def gap(kind="link", unit=UNIT, level="warmup", points=2, status=200, **more):
    """An answer of the desk to `next` that hands out a unit."""
    g = {"id": unit, "kind": kind, "title": f"a {kind} unit"}
    text = {"link": LINK_TEXT, "extract": EX_TEXT, "review": EX_TEXT, "verify": VF_TEXT}.get(kind)
    if text is not None:
        g.update(text=text, passage={"start": 0, "end": len(text.encode())},
                 passage_sha256=sha(text))
    if kind == "link":
        m = at(LINK_TEXT, "chronic myeloid leukemia")
        g.update(mention={"start": m["start"], "end": m["end"]}, expect="disease")
    if kind == "review":
        g["results"] = {"a": {"claims": [CLAIM]}, "b": {"claims": [dict(CLAIM, effect="unclear")]}}
    if kind == "verify":
        g["texts"] = [{"passage_sha256": sha(text), "bytes": len(text.encode())}]
    if kind == "read":
        g["paper"] = {"pmcid": "PMC123", "license": "cc-by"}
    g.update(more)
    return {"status": status, "body": {"gap": g, "lease": {
        "id": "lease-" + unit[-2:], "expires_at": "2030-01-01T00:00:00Z",
        "terms": {"level": level, "kind": kind, "points": points}}}}


@pytest.fixture(scope="module")
def fast(tmp_path_factory):
    """A copy of the pack whose desk.py does not pause between calls."""
    root = tmp_path_factory.mktemp("pack") / "raredx"
    shutil.copytree(PACK, root)
    source = (root / "desk.py").read_text()
    assert source.count("\nPAUSE_S = 3 ") == 1
    (root / "desk.py").write_text(source.replace("\nPAUSE_S = 3 ", "\nPAUSE_S = 0 "))
    return root


class World:
    """The stand-in world of one test (see the module's description)."""

    def __init__(self, root: pathlib.Path, pack: pathlib.Path) -> None:
        self.root, self.pack = root, pack
        self.home = root / "home"
        self.control = self.home / "standin"
        self.bin = root / "bin"
        self.tmp = root / "tmp"
        self.project = root / "project"
        self.ws = self.project / "workspace" / "rare-diseases"
        self.seed = root / "seed"
        self.upstream = root / "upstream.git"
        self.path = os.pathsep.join([str(self.bin), os.path.dirname(sys.executable),
                                     "/usr/bin", "/bin"])

    def env(self) -> dict:
        return {"PATH": self.path, "TMPDIR": str(self.tmp), "HOME": str(self.home)}

    def git(self, *args, cwd=None) -> str:
        proc = subprocess.run(["git", *args], cwd=cwd or self.ws, env=self.env(),
                              capture_output=True, text=True)
        assert proc.returncode == 0, proc.stderr
        return proc.stdout.strip()

    def build(self) -> "World":
        for folder in (self.control, self.bin, self.tmp, self.ws.parent,
                       self.home / ".config" / "gh"):
            folder.mkdir(parents=True, exist_ok=True)
        (self.home / ".config" / "gh" / "login").write_text(LOGIN)
        self.write_rewrites()
        shutil.copy(STANDINS / "git", self.bin / "git")
        shutil.copy(STANDINS / "gh", self.bin / "gh")
        for tool in ("git", "gh"):
            (self.bin / tool).chmod(0o755)
        shutil.copy(PACK / "fixtures" / "standin" / "rare.py", self.control / "rare_check.py")
        self.seed.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.seed)
        (self.seed / "tools").mkdir()
        shutil.copy(STANDINS / "rare.py", self.seed / "tools" / "rare.sh")
        (self.seed / "tools" / "rare.sh").chmod(0o755)
        (self.seed / "data").mkdir()
        (self.seed / "data" / "release.MONDO.jsonl").write_text('{"id": "MONDO:0011996"}\n')
        (self.seed / ".gitignore").write_text(".pnp/\n")
        (self.seed / "README.md").write_text("rare diseases\n")
        self.commit_upstream("the rare-diseases repository", push=False)
        self.git("clone", "-q", "--bare", str(self.seed), str(self.upstream), cwd=self.root)
        self.git("remote", "add", "origin", str(self.upstream), cwd=self.seed)
        self.git("clone", "-q", str(self.upstream), str(self.ws), cwd=self.root)
        self.git("config", "--local", "remote.origin.url",
                 "https://github.com/open-goat/rare-diseases")
        return self

    def write_rewrites(self) -> None:
        (self.control / "git.json").write_text(json.dumps({
            "git": shutil.which("git", path="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
            "rewrites": {str(self.upstream): UPSTREAM}}))

    def copy_of(self, built: "World") -> "World":
        shutil.copytree(built.root, self.root, symlinks=True, dirs_exist_ok=True)
        self.write_rewrites()
        self.git("remote", "set-url", "origin", str(self.upstream), cwd=self.seed)
        for repository in (self.seed, self.ws):
            self.git("update-index", "-q", "--refresh", cwd=repository)
        return self

    def commit_upstream(self, message: str, files: dict | None = None, push: bool = True) -> str:
        for name, content in (files or {}).items():
            path = self.seed / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(content)
        self.git("add", "-A", cwd=self.seed)
        self.git("-c", "user.name=Seed", "-c", "user.email=seed@example.invalid", "commit", "-q",
                 "-m", message, cwd=self.seed)
        if push:
            self.git("push", "-q", "origin", "main", cwd=self.seed)
        return self.git("rev-parse", "HEAD", cwd=self.seed)

    def desk(self, **answers) -> None:
        """Script the stand-in desk: for each request, its next answers."""
        (self.control / "desk.json").write_text(json.dumps(answers))

    def calls(self) -> list:
        path = self.control / "calls.jsonl"
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def script_calls(self, command=None) -> list:
        return [c for c in self.calls() if "argv" in c
                and (command is None or c["argv"][:1] == [command])]

    def link(self, value) -> None:
        self.git("config", "--local", "arf.raredx.link", value)

    def unit_file(self, name) -> pathlib.Path:
        return self.ws / ".pnp" / "raredx" / name


@pytest.fixture(scope="module")
def built_world(tmp_path_factory, fast):
    return World(tmp_path_factory.mktemp("world"), fast).build()


@pytest.fixture
def world(tmp_path, monkeypatch, built_world):
    w = World(tmp_path, built_world.pack).copy_of(built_world)
    monkeypatch.setenv("PATH", w.path)
    monkeypatch.setenv("HOME", str(w.home))
    return w


def desk(w, command, *args):
    """Run desk.py as the service runs it; its exit code and answer."""
    proc = subprocess.run(["python3", "-I", str(w.pack / "desk.py"), command, "--workspace",
                           str(w.ws), *args], cwd=w.tmp, env=w.env(), capture_output=True,
                          text=True, timeout=120)
    assert proc.stdout.count("\n") == 1, (proc.stdout, proc.stderr)
    return proc.returncode, json.loads(proc.stdout)


def take(w, kind="link", tier=("warmup", "any"), **kwargs):
    w.desk(next=[gap(kind, **kwargs)])
    code, answer = desk(w, "next", "--level", tier[0], "--kind", tier[1])
    assert code == 0 and answer.get("unit"), answer
    return answer["unit"]


def check(w, unit, candidate: bytes):
    """Run the checker as the service runs it, with the pack's command."""
    path = w.tmp / "candidate"
    path.write_bytes(candidate)
    argv = load_pack(w.pack).check_argv(unit["id"], path, workspace=w.ws, params=unit["params"])
    proc = subprocess.run(argv, cwd=w.tmp, env=w.env(), capture_output=True, text=True,
                          timeout=120)
    return proc.returncode, json.loads(proc.stdout)


def publish(w, data: bytes, unit=UNIT):
    path = w.tmp / "candidate"
    path.write_bytes(data)
    return desk(w, "publish", "--unit", unit, "--candidate", str(path))


# ---- the pack ----------------------------------------------------------------
def test_the_pack_validates():
    pack = load_pack(PACK)
    assert hashlib.sha256(pack.checker_path.read_bytes()).hexdigest() == pack.checker_sha256
    assert len(pack.checker_authors) >= 2
    tiers = pack.tiers()
    assert tiers[:4] == ["warmup", "solid", "hard", "open"] and len(tiers) == 24
    assert all(pack.source_params(t) == {"level": t, "kind": "any"} for t in tiers[:4])
    assert pack.source_params("hard-verify") == {"level": "hard", "kind": "verify"}
    assert pack.standing_acceptance and pack.publish is not None
    assert pack.required_reviews == 1
    assert pack.workspace.path == "workspace/rare-diseases"
    assert pack.source.reasons == ("out_of_time", "other")
    assert pack.score_field == "answered"
    assert {pack.verdict_for(c) for c in (0, 3, 5)} == {"accepted", "malformed", "error"}
    assert "HOME" in pack.source.env and "HOME" in pack.publish.env and "HOME" in pack.check_env


def test_the_fixtures_pass_isolated():
    pack = load_pack(PACK)
    before = tree_hash(PACK)
    results = run_fixtures(pack.fixtures_path, pack.selftest_argv(), timeout=120, isolated=True)
    assert len(results) == 16
    assert [r.detail for r in results if not r.passed] == []
    assert {r.output["verdict"] for r in results} == {"accepted", "malformed", "error"}
    assert tree_hash(PACK) == before  # a fixture changes no file of the pack


@pytest.fixture
def driver(monkeypatch):
    spec = importlib.util.spec_from_file_location("raredx_desk", PACK / "desk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_inner_limits_add_up_to_less_than_each_commands_limit(driver):
    manifest = tomllib.loads((PACK / "pack.toml").read_text())
    loader = importlib.machinery.SourceFileLoader("raredx_checker", str(PACK / "checker"))
    spec = importlib.util.spec_from_loader("raredx_checker", loader)
    c = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(c)
    assert c.GIT_S * c.GIT_CALLS + c.CHECK_S == c.WORST_S < manifest["checker"]["timeout_s"]
    d = driver
    source_limit = manifest["source"]["timeout_s"]
    next_sum = (d.GIT_CALLS_NEXT * d.GIT_S + d.GIT_TREE_CALLS_NEXT * d.GIT_TREE_S + d.GH_S
                + d.FETCH_S + 2 * d.PAUSE_S + d.NEXT_S + d.PAPER_S + d.RELEASE_S)
    assert next_sum <= d.BUDGET_S["next"] < source_limit
    assert d.GIT_S + d.PAUSE_S + d.BEAT_S <= d.BUDGET_S["beat"] < source_limit
    assert (d.GIT_CALLS_RELEASE * d.GIT_S + d.PAUSE_S + d.RELEASE_S
            <= d.BUDGET_S["release"] < source_limit)
    assert (d.GIT_CALLS_PUBLISH * d.GIT_S + d.PAUSE_S + d.ANSWER_S
            <= d.BUDGET_S["publish"] < manifest["publish"]["timeout_s"])
    assert d.GIT_CALLS_PRECONDITION * d.GIT_S + d.GH_S <= d.BUDGET_S["precondition"] < 120
    assert d.PAUSE_S == 3


# ---- precondition ------------------------------------------------------------
def test_the_precondition_reports_what_the_run_acts_as(world):
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["ok"] is True, answer
    assert answer["login"] == LOGIN and answer["handle"] == LOGIN
    assert answer["model"] == "unknown" and answer["gh_config_dir"] is None
    assert answer["script_sha256"] == sha((world.ws / "tools" / "rare.sh").read_bytes())
    assert answer["commit"] == world.git("rev-parse", "HEAD")
    assert "made by the script" in answer["key"]
    agreed = " ".join(answer["agree"])
    for words in ("model usage", "x-rd-key", "CC BY-SA 4.0", "Not medical advice",
                  "anonymous name", "hello@opengoat.com", "IP address", str(world.ws)):
        assert words in agreed, words
    assert not (world.ws / ".pnp").exists()  # the precondition changes nothing


def test_the_precondition_names_the_linking_choice_until_it_is_made(world):
    _, answer = desk(world, "precondition")
    assert answer["link"] == "not chosen"
    (choice,) = answer["open_choices"]
    assert choice["record"] == ["git", "-C", str(world.ws), "config", "--local",
                                "arf.raredx.link", "<off|on>"]
    assert set(choice["values"]) == {"off", "on"} and choice["default"] == "off"
    assert "tools/rare.sh link" in choice["values"]["off"]
    assert LOGIN in choice["values"]["on"] and "link --show" in choice["values"]["on"]
    for value in ("off", "on"):
        world.link(value)
        code, answer = desk(world, "precondition")
        assert code == 0 and answer["link"] == value and answer["open_choices"] == []


def test_it_names_each_missing_tool(world):
    for tool in ("curl", "bash"):
        if shutil.which(tool, path="/usr/bin:/bin") is None:
            pytest.skip(f"{tool} is not in /usr/bin or /bin here")
    bare = world.root / "bare"
    bare.mkdir()
    for tool in ("git", "gh"):
        shutil.copy(world.bin / tool, bare / tool)
    (bare / "python3").symlink_to(sys.executable)
    proc = subprocess.run([sys.executable, "-I", str(world.pack / "desk.py"), "precondition",
                           "--workspace", str(world.ws)], cwd=world.tmp,
                          env={**world.env(), "PATH": str(bare)}, capture_output=True, text=True)
    answer = json.loads(proc.stdout)
    assert proc.returncode == 1 and answer["ok"] is False
    assert {m["tool"] for m in answer["missing_tools"]} == {"curl", "bash"}


def test_origin_must_be_the_rare_diseases_repository(world):
    world.git("config", "--local", "remote.origin.url", "https://github.com/someone/rare-fork")
    code, answer = desk(world, "precondition")
    assert code == 1 and any("someone/rare-fork" in p for p in answer["problems"])
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "nothing was taken" in answer["problem"]
    assert world.script_calls("next") == []
    for url in ("git@github.com:open-goat/rare-diseases.git",
                "https://github.com/open-goat/rare-diseases.git"):
        world.git("config", "--local", "remote.origin.url", url)
        assert desk(world, "precondition")[0] == 0


def test_one_clone_answers_under_one_handle(world):
    (world.ws / ".pnp").mkdir()
    (world.ws / ".pnp" / "handle").write_text("someone-else")
    code, answer = desk(world, "precondition")
    assert code == 1 and any("someone-else" in p and LOGIN in p for p in answer["problems"])
    (world.ws / ".pnp" / "handle").write_text("k-0123abcd")
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["handle"] == "k-0123abcd"


def test_it_acts_as_the_account_signed_in_beside_the_clone(world):
    gh = world.project / "workspace" / "gh"
    gh.mkdir()
    (gh / "login").write_text("beside")
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["login"] == "beside" and answer["gh_config_dir"] == str(gh)
    take(world)
    (call,) = world.script_calls("next")
    assert call["gh_config_dir"] == str(gh)


# ---- next --------------------------------------------------------------------
def test_next_brings_main_up_to_date_and_answers_the_unit(world):
    head = world.commit_upstream("the id tables grew", {"data/release.HP.jsonl": "{}\n"})
    unit = take(world)
    assert world.git("rev-parse", "HEAD") == head
    assert unit["id"] == UNIT
    passage = ".pnp/raredx/%s.passage.txt" % UNIT
    assert unit["params"] == {"unit_id": UNIT, "kind": "link", "level": "warmup", "points": "2",
                              "passage": passage, "passage_sha256": sha(LINK_TEXT),
                              "commit": head}
    assert (world.ws / passage).read_text() == LINK_TEXT
    assert unit["text"]["kind"] == "link" and UNIT in unit["text"]["shown"]
    assert unit["lease"] == {"id": "lease-a1", "expires_at": "2030-01-01T00:00:00Z"}
    assert unit["revision"] == {"script_sha256": sha((world.ws / "tools/rare.sh").read_bytes()),
                                "commit": head}
    (call,) = world.script_calls("next")
    assert call["argv"] == ["next", "--level", "warmup"] and call["pnp_model"] is None
    query = [c["query"] for c in world.calls() if "query" in c][0]
    assert query == {"handle": LOGIN, "model": "unknown", "level": "warmup"}


def test_a_tier_of_one_kind_asks_for_that_kind(world):
    take(world, "verify", tier=("hard", "verify"))
    (call,) = world.script_calls("next")
    assert call["argv"] == ["next", "--level", "hard", "--kind", "verify"]


def test_next_refuses_a_dirty_workspace(world):
    (world.ws / "README.md").write_text("changed\n")
    (world.ws / "notes.txt").write_text("mine\n")
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "README.md" in answer["problem"] and "notes.txt" in answer["problem"]
    assert world.script_calls("next") == []


def test_next_takes_nothing_from_a_main_with_commits_of_its_own(world):
    (world.ws / "mine.txt").write_text("mine\n")
    world.git("add", "mine.txt")
    world.git("-c", "user.name=T", "-c", "user.email=t@example.invalid", "commit", "-q", "-m", "x")
    world.commit_upstream("upstream moved", {"data/x.jsonl": "{}\n"})
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "fast-forwarded" in answer["problem"]
    assert world.script_calls("next") == []


def test_nothing_free_gives_retry_after(world):
    world.desk(next=[{"status": 200, "body": {"gap": None, "note": "all leased",
                                              "retry_after_s": 45}}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 0 and answer["unit"] is None and answer["retry_after_s"] == 45
    assert "all leased" in answer["detail"]


def test_a_refusal_of_the_desk_without_a_unit_is_a_problem(world):
    world.desk(next=[{"status": 400, "body": {"error": "unknown level"}}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "unknown level" in answer["problem"]


def test_a_stop_notice_answers_stop(world):
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 0 and answer["unit"] is None and "Paused for maintenance" in answer["stop"]
    assert not world.unit_file(UNIT + ".json").exists()


def test_a_hypothesize_unit_is_handed_back_as_other(world):
    world.desk(next=[gap("hypothesize")])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "handed back with reason other" in answer["problem"]
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "other"]


def test_a_unit_the_script_refuses_is_said_to_run_out(world):
    world.desk(next=[gap(malformed=True)])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 1 and "lease-a1" in answer["problem"] and "runs out" in answer["problem"]


def test_a_read_unit_fetches_its_paper(world):
    world.desk(next=[gap("read")], paper=[{"status": 200, "body": PAPER}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "read")
    assert code == 0, answer
    params = answer["unit"]["params"]
    assert params["passage"] == ".pnp/raredx/%s.paper.txt" % UNIT
    assert params["passage_sha256"] == sha(PAPER)
    assert world.script_calls("paper")[0]["argv"] == ["paper", UNIT]


def test_a_paper_that_cannot_be_fetched_hands_the_unit_back(world):
    world.desk(next=[gap("read")], paper=[{"status": 503, "body": ""}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "read")
    assert code == 1 and "could not be fetched" in answer["problem"]
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "other"]


# ---- beat and release --------------------------------------------------------
def test_beat_maps_the_scripts_answers(world):
    take(world)
    world.desk(beat=[{"status": 200, "body": {"lease": {"expires_at": "2030-01-01T00:20:00Z"}}},
                     {"status": 500, "body": {"error": "busy"}},
                     {"status": 410, "body": {"error": "the unit was withdrawn"}}])
    assert desk(world, "beat", "--unit", UNIT) == (0, {
        "lease": "held", "reason": "", "expires_at": "2030-01-01T00:20:00Z"})
    code, answer = desk(world, "beat", "--unit", UNIT)
    assert answer["lease"] == "not_renewed" and "busy" in answer["reason"]
    code, answer = desk(world, "beat", "--unit", UNIT)
    assert answer["lease"] == "withdrawn" and "withdrawn" in answer["reason"]
    world.commit_upstream("stop", {"STOP": "Paused\n"})
    code, answer = desk(world, "beat", "--unit", UNIT)
    assert answer == {"lease": "stop", "reason": answer["reason"]} and "Paused" in answer["reason"]


def test_release_hands_the_unit_back(world):
    take(world)
    assert desk(world, "release", "--unit", UNIT, "--reason", "out_of_time")[1]["released"]
    assert not world.unit_file(UNIT + ".json").exists()
    take(world)
    world.desk(release=[{"status": 410, "body": {"error": "gone"}}])
    code, answer = desk(world, "release", "--unit", UNIT, "--reason", "other")
    assert code == 0 and answer["released"] is False and "410" in answer["detail"]


def test_each_call_to_the_desk_follows_a_pause(world, driver, monkeypatch, capsys):
    take(world)
    slept = []
    monkeypatch.setattr(driver.time, "sleep", slept.append)
    for _ in range(2):
        assert driver.main(["beat", "--workspace", str(world.ws), "--unit", UNIT]) == 0
    assert len(slept) == 2 and all(0 < s <= 3 for s in slept)
    assert all(json.loads(l)["lease"] == "held" for l in capsys.readouterr().out.splitlines())


# ---- linking -----------------------------------------------------------------
def every_call(world, kind="link"):
    """Take a unit, beat it, check and send an answer, then take one and
    release it; every script call made."""
    unit = take(world, kind)
    desk(world, "beat", "--unit", UNIT)
    assert check(world, unit, answer_bytes(kind))[0] == 0
    code, sent = publish(world, answer_bytes(kind))
    assert code == 0 and sent["reference"], sent
    take(world, kind, unit=UNIT[:-2] + "b2")
    desk(world, "release", "--unit", UNIT[:-2] + "b2", "--reason", "other")
    calls = world.script_calls()
    assert {c["argv"][0] for c in calls} == {"next", "beat", "check", "answer", "release"}
    return calls, sent


@pytest.mark.parametrize("setting", [None, "off"])
def test_unless_linking_is_on_every_script_call_runs_with_it_off(world, setting):
    if setting:
        world.link(setting)
    calls, sent = every_call(world)
    assert all(c["pnp_link"] == "off" for c in calls if c["argv"][0] != "check")
    assert not any("gist" in c for c in world.calls())
    assert "linking" not in sent["detail"]


def test_with_linking_on_no_script_call_sets_it_and_the_outcome_is_passed_back(world):
    world.link("on")
    calls, sent = every_call(world)
    assert all(c["pnp_link"] is None for c in calls)
    assert [c["login"] for c in world.calls() if "gist" in c] == [LOGIN]
    assert sent["detail"].startswith("linking: TELL")
    assert f"linked to the GitHub account {LOGIN}" in sent["detail"]


# ---- publish -----------------------------------------------------------------
def test_publish_sends_exactly_the_candidates_bytes_once(world):
    unit = take(world)
    data = answer_bytes("link")
    assert check(world, unit, data)[0] == 0
    code, sent = publish(world, data)
    assert code == 0 and sent["reference"] == (
        "pequalnp.com/desk/raredx answer to %s, sha256 %s" % (UNIT, sha(data)))
    (call,) = world.script_calls("answer")
    assert call["sent"].encode("utf-8") == data
    code, again = publish(world, data)
    assert code == 0 and again["reference"] == sent["reference"]
    assert "nothing was sent again" in again["detail"]
    code, other = publish(world, answer_bytes("link") + b" ")
    assert code == 1 and other["reference"] is None
    assert len(world.script_calls("answer")) == 1


def test_a_refusal_of_the_desk_leaves_the_unit_held(world):
    take(world)
    world.desk(answer=[{"status": 400, "body": {"error": "the id is not in the pinned release"}}])
    code, sent = publish(world, answer_bytes("link"))
    assert code == 1 and sent["reference"] is None and "settled" not in sent
    assert "lease is still held" in sent["detail"] and "pinned release" in sent["detail"]
    assert world.unit_file(UNIT + ".json").exists()
    code, sent = publish(world, answer_bytes("link"))  # publish_again, once fixed at the desk
    assert code == 0 and sent["reference"]


def test_a_409_holding_this_answer_counts_as_sent(world):
    take(world)
    world.desk(answer=[{"status": 409, "body": {"error": "this unit already holds your answer"}}])
    code, sent = publish(world, answer_bytes("link"))
    assert code == 0 and sent["reference"] and "409" in sent["detail"]


def test_a_409_for_a_full_unit_is_settled(world):
    take(world)
    world.desk(answer=[{"status": 409, "body": {"error": "this unit takes no more answers"}}])
    code, sent = publish(world, answer_bytes("link"))
    assert code == 0 and sent["reference"] is None and "409" in sent["settled"]


def test_an_answer_with_an_unknown_outcome_counts_as_sent_on_a_later_409(world):
    take(world)
    world.desk(answer=[{"status": 0, "body": ""},
                       {"status": 409, "body": {"error": "already answered"}}])
    code, sent = publish(world, answer_bytes("link"))
    assert code == 1 and sent["reference"] is None and "not known" in sent["detail"]
    code, other = publish(world, answer_bytes("link") + b" ")
    assert code == 1 and "outcome is not known" in other["detail"]
    code, sent = publish(world, answer_bytes("link"))
    assert code == 0 and sent["reference"]


def test_a_410_while_sending_settles_the_unit(world):
    take(world)
    world.desk(answer=[{"status": 410, "body": {"error": "the lease is gone"}}])
    code, sent = publish(world, answer_bytes("link"))
    assert code == 0 and sent["reference"] is None and "410" in sent["settled"]
    assert not world.unit_file(UNIT + ".json").exists()


def test_a_stop_notice_while_sending_settles_it_as_a_stop(world):
    take(world)
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    code, sent = publish(world, answer_bytes("link"))
    assert code == 0 and sent["settled"].startswith("STOPPED") and "Paused" in sent["settled"]
    assert "sent" not in world.script_calls("answer")[0]


# ---- the checker -------------------------------------------------------------
@pytest.mark.parametrize("kind", sorted(ANSWERS))
def test_each_kinds_answer_is_accepted(world, kind):
    world.desk(next=[gap(kind)], paper=[{"status": 200, "body": PAPER}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", kind)
    assert code == 0, answer
    code, verdict = check(world, answer["unit"], answer_bytes(kind))
    assert code == 0 and verdict["verdict"] == "accepted" and verdict["answered"] == 1, verdict


def test_the_checker_adds_the_procedures_rules(world):
    unit = take(world, "extract")
    claims = json.loads(answer_bytes("extract"))
    del claims["claims"][1]["direction"]
    code, verdict = check(world, unit, json.dumps(claims).encode())
    assert code == 3 and "direction" in verdict["reason"]


def test_the_checker_finds_an_edited_passage_an_error(world):
    unit = take(world)
    (world.ws / unit["params"]["passage"]).write_text(LINK_TEXT + " more")
    code, verdict = check(world, unit, answer_bytes("link"))
    assert code == 5 and "not the text the unit was taken with" in verdict["reason"]


# ---- through the service -----------------------------------------------------
def service(world, packs_root, registry):
    shutil.copytree(world.pack, packs_root / "raredx")
    registry.register(packs_root / "raredx")
    return LedgerService(FileLedger(world.root / "ledger"), registry,
                         project_dir=packs_root.parent)


def test_a_run_takes_checks_reviews_and_sends_each_kind(world, packs_root, registry):
    assert world.project == packs_root.parent
    svc = service(world, packs_root, registry)
    run = svc.start_run(OWNER, "raredx", "warmup", "autonomous",
                        decided("take part in the rare-diseases map, sending verified answers"),
                        standing_acceptance=True)
    assert run["checker_frozen"] and run["shipped_checker_adopted"], run
    recorded = svc.ledger.get("Run", run["run_id"])["precondition"]
    assert recorded["ok"] is True and recorded["login"] == LOGIN
    kinds = sorted(ANSWERS)
    units = ["U-00000000000000%02x" % (0xc0 + i) for i in range(len(kinds))]
    world.desk(next=[gap(k, unit=u) for k, u in zip(kinds, units)],
               paper=[{"status": 200, "body": PAPER}])
    for kind, unit in zip(kinds, units):
        taken = svc.next_unit(COORD, run["run_id"])
        assert taken["unit"]["id"] == unit, taken
        attempt = svc.open_attempt(COORD, run["run_id"], unit, "direct", "Answer it.")
        svc.my_brief(W1, attempt)
        svc.submit_candidate(W1, attempt, answer_bytes(kind), f"a {kind} answer",
                             "tools/rare.sh check")
        svc.assign_review(COORD, attempt, ["only what the passage says; exact quotes; no doses; "
                                           "no advice; right ids"])
        checked = svc.request_check(COORD, attempt)
        assert checked["verdict"] == "accepted" and checked["state"] == "in_review", checked
        assignment = svc.my_assignment(R1, attempt)
        assert assignment["params"]["passage_sha256"] == taken["unit"]["params"]["passage_sha256"]
        svc.submit_review(R1, attempt, "pass", b"the passage says it")
        shown = next(a for a in svc.run_state(COORD, run["run_id"])["attempts"]
                     if a["id"] == attempt)
        assert shown["state"] == "accepted", shown
        assert shown["publication"]["reference"].endswith(sha(answer_bytes(kind)))
    sent = [c["sent"].encode() for c in world.script_calls("answer")]
    assert sent == [answer_bytes(k) for k in kinds]
    assert all(c["pnp_link"] == "off" for c in world.script_calls() if c["argv"][0] != "check")
    view = svc.run_state(COORD, run["run_id"])
    assert view["unit"] is None and view["units"]["published"] == len(kinds)


def test_a_handed_back_unit_and_a_stop_through_the_service(world, packs_root, registry):
    svc = service(world, packs_root, registry)
    run = svc.start_run(OWNER, "raredx", "warmup-link", "autonomous",
                        decided("take part in the rare-diseases map"))
    world.desk(next=[gap()])
    assert svc.next_unit(COORD, run["run_id"])["unit"]["id"] == UNIT
    svc.release_unit(COORD, run["run_id"], UNIT, "other")
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "other"]
    waited = svc.next_unit(COORD, run["run_id"])
    assert waited["unit"] is None and waited["retry_after_s"] == 60, waited
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    stopped = svc.next_unit(COORD, run["run_id"])
    assert stopped["unit"] is None and "Paused for maintenance" in stopped["stopped"]
