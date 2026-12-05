"""The raredx pack (packs/raredx): its driver of the site's script (desk.py),
its checker, and a run of it through the service.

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
run a copy of the pack whose PAUSE_S is 0 (`fast`).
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
from arf.pack import load_pack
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


# ---- next --------------------------------------------------------------------
def test_nothing_free_gives_retry_after(world):
    world.desk(next=[{"status": 200, "body": {"gap": None, "note": "all leased",
                                              "retry_after_s": 45}}])
    code, answer = desk(world, "next", "--level", "warmup", "--kind", "any")
    assert code == 0 and answer["unit"] is None and answer["retry_after_s"] == 45
    assert "all leased" in answer["detail"]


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


# ---- the checker -------------------------------------------------------------
def test_the_checker_adds_the_procedures_rules(world):
    unit = take(world, "extract")
    claims = json.loads(answer_bytes("extract"))
    del claims["claims"][1]["direction"]
    code, verdict = check(world, unit, json.dumps(claims).encode())
    assert code == 3 and "direction" in verdict["reason"]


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


