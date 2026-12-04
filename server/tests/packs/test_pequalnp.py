"""The pequalnp pack (packs/pequalnp): its driver of the site's client
(desk.py), its checker, its fixtures, and a run of it through the service.

Each test builds a stand-in world in a temporary directory: the proofs
repository (`upstream.git`) and the owner's fork of it (`fork.git`), both
local bare repositories; the owner's clone at
`<project>/workspace/pequalnp-proofs`, whose configuration names its origin by
a GitHub address and points that address, and the proofs repository's, at
the local ones (git's `insteadOf`); a stand-in `tools/pnp.sh` committed in the
proofs repository (standins/pnp.py), whose answers from the desk a test
scripts; and stand-in `gh`, `lake` and `elan` on a PATH the test builds, which
holds no real `gh` or `lake`. HOME is a directory of the test's own. No test
makes a network request: desk.py's reads of the desk go through `_open`,
which the tests replace.
"""
import hashlib
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import urllib.error
import urllib.parse

import pytest

from arf.ledger import FileLedger
from arf.pack import load_pack, tree_hash
from arf.selftest import run_fixtures
from arf.service import LedgerService

from helpers import COORD, OWNER, W1, decided

HERE = pathlib.Path(__file__).resolve().parent
REPO = HERE.parents[2]
PACK = REPO / "packs" / "pequalnp"
STANDINS = HERE / "standins"
LOGIN = "tester"
UPSTREAM = "https://github.com/open-goat/pequalnp-proofs.git"
PULL_1 = "https://github.com/open-goat/pequalnp-proofs/pull/1"
STATEMENT = "∀ n : ℕ, n + 0 = n"
UNIT = "L-meta-12"
NAME = "L_meta_12"
FILE = f"lean/PEqualNP/Outside/{NAME}.lean"
MODULE = f"PEqualNP.Outside.{NAME}"


class World:
    """The stand-in world of one test (see the module's description)."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root
        self.home = root / "home"
        self.control = self.home / "standin"
        self.bin = root / "bin"
        self.tmp = root / "tmp"
        self.project = root / "project"
        self.ws = self.project / "workspace" / "pequalnp-proofs"
        self.seed = root / "seed"
        self.upstream = root / "upstream.git"
        self.fork = root / "fork.git"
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
        shutil.copy(STANDINS / "gh", self.bin / "gh")
        shutil.copy(PACK / "fixtures" / "standin" / "lake", self.bin / "lake")
        (self.bin / "elan").write_text("#!/bin/sh\necho 'elan stand-in'\n")
        for tool in ("gh", "lake", "elan"):
            (self.bin / tool).chmod(0o755)
        self.seed.mkdir()
        self.git("init", "-q", "-b", "main", cwd=self.seed)
        (self.seed / "tools").mkdir()
        shutil.copy(STANDINS / "pnp.py", self.seed / "tools" / "pnp.sh")
        (self.seed / "tools" / "pnp.sh").chmod(0o755)
        (self.seed / "lean").mkdir()
        (self.seed / "lean" / "lakefile.lean").write_text("-- the proofs' Lake project\n")
        (self.seed / "README.md").write_text("pequalnp proofs\n")
        outside = self.seed / "lean" / "PEqualNP" / "Outside"
        outside.mkdir(parents=True)
        (outside / "L_meta_0.lean").write_text("import Mathlib\n")
        self.commit_upstream("the proofs repository", push=False)
        self.git("clone", "-q", "--bare", str(self.seed), str(self.upstream), cwd=self.root)
        self.git("clone", "-q", "--bare", str(self.upstream), str(self.fork), cwd=self.root)
        self.git("remote", "add", "origin", str(self.upstream), cwd=self.seed)
        self.git("clone", "-q", str(self.fork), str(self.ws), cwd=self.root)
        for key, value in (("user.name", "Tester"),
                           ("user.email", "1+tester@users.noreply.github.com"),
                           ("remote.origin.url", f"https://github.com/{LOGIN}/pequalnp-proofs.git"),
                           (f"url.{self.fork}.insteadOf",
                            f"https://github.com/{LOGIN}/pequalnp-proofs.git"),
                           (f"url.{self.upstream}.insteadOf", UPSTREAM)):
            self.git("config", "--local", key, value)
        return self

    def commit_upstream(self, message: str, files: dict | None = None, push: bool = True) -> str:
        """Commit `files`, each path's content, to the proofs repository's
        main; return the commit."""
        for name, content in (files or {}).items():
            path = self.seed / name
            path.parent.mkdir(parents=True, exist_ok=True)
            if content is None:
                path.unlink()
            else:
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

    def calls(self, name="calls.jsonl") -> list:
        path = self.control / name
        return [json.loads(l) for l in path.read_text().splitlines()] if path.exists() else []

    def script_calls(self, command) -> list:
        return [c for c in self.calls() if c["argv"][0] == command]

    def prs(self) -> list:
        path = self.control / "prs.json"
        return json.loads(path.read_text()) if path.exists() else []

    def status(self) -> list:
        return [line for line in self.git("status", "--porcelain", "--untracked-files=all")
                .splitlines() if line and not line[3:].startswith(".pnp/")]


@pytest.fixture
def world(tmp_path, monkeypatch):
    w = World(tmp_path).build()
    monkeypatch.setenv("PATH", w.path)
    monkeypatch.setenv("HOME", str(w.home))
    return w


def gap(unit=UNIT, statement=STATEMENT, imports=(), level="solid", points=5, kind="prove",
        status=200, **more):
    """An answer of the desk to `next` that hands out a unit."""
    name = "L_" + unit[2:].replace("-", "_")
    return {"status": status, "body": {
        "gap": {"id": unit, "file": f"lean/PEqualNP/Outside/{name}.lean",
                "module": f"PEqualNP.Outside.{name}", "imports": list(imports),
                "statement": statement, "title": f"Unit {unit}", "unlocks": "the next lemma",
                "context": "known: Nat.add_zero", "sketch": "rewrite", "dead": ["omega alone"],
                **more},
        "lease": {"id": "lease-1", "expires_at": "2030-01-01T00:00:00Z",
                  "terms": {"level": level, "kind": kind, "points": points}}}}


def proof(statement=STATEMENT, body="by\n  intro n\n  exact Nat.add_zero n\n", module=MODULE,
          before=""):
    return f"import Mathlib\n{before}\ntheorem {module} : ({statement}) := {body}"


def desk(w, command, *args):
    """Run desk.py as the service runs it; its exit code and answer."""
    proc = subprocess.run(["python3", "-I", str(PACK / "desk.py"), command, "--workspace",
                           str(w.ws), *args], cwd=w.tmp, env=w.env(), capture_output=True,
                          text=True, timeout=300)
    assert proc.stdout.count("\n") == 1, (proc.stdout, proc.stderr)
    return proc.returncode, json.loads(proc.stdout)


def take(w, **kwargs):
    w.desk(next=[gap(**kwargs)])
    code, answer = desk(w, "next", "--level", "solid")
    assert code == 0, answer
    return answer["unit"]


def check(w, unit, candidate):
    """Run the checker as the service runs it, with the pack's command."""
    path = w.tmp / "candidate"
    path.write_bytes(candidate.encode("utf-8") if isinstance(candidate, str) else candidate)
    argv = load_pack(PACK).check_argv(unit["id"], path, workspace=w.ws, params=unit["params"])
    proc = subprocess.run(argv, cwd=w.tmp, env=w.env(), capture_output=True, text=True,
                          timeout=300)
    return proc.returncode, json.loads(proc.stdout)


def sha(text):
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


# ---- the pack ----------------------------------------------------------------
def test_the_pack_validates():
    pack = load_pack(PACK)
    assert hashlib.sha256(pack.checker_path.read_bytes()).hexdigest() == pack.checker_sha256
    assert len(pack.checker_authors) >= 2
    assert pack.tiers() == ["warmup", "solid", "hard", "open"]
    assert all(pack.sourced(t) and pack.source_params(t) == {"level": t} for t in pack.tiers())
    assert pack.standing_acceptance and pack.publish is not None
    assert pack.workspace.path == "workspace/pequalnp-proofs"
    assert pack.source.reasons[-1] == "other"
    assert pack.score_field == "proved"
    assert {pack.verdict_for(c) for c in (0, 1, 3, 5)} == {"accepted", "unmet", "malformed",
                                                         "error"}
    assert set(pack.source.params) >= {"file", "module", "statement_sha256", "imports", "level",
                                       "kind", "points", "commit", "unit_id"}
    assert "HOME" in pack.source.env and "HOME" in pack.publish.env and "HOME" in pack.check_env


def test_the_fixtures_pass_isolated():
    pack = load_pack(PACK)
    before = tree_hash(PACK)
    results = run_fixtures(pack.fixtures_path, pack.selftest_argv(), timeout=600, isolated=True)
    assert len(results) >= 8
    assert [r.detail for r in results if not r.passed] == []
    verdicts = {r.output["verdict"] for r in results}
    assert verdicts == {"accepted", "unmet", "malformed", "error"}
    assert tree_hash(PACK) == before  # a fixture changes no file of the pack


# ---- precondition ------------------------------------------------------------
def test_the_precondition_reports_what_the_run_acts_as(world):
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["ok"] is True, answer
    assert answer["login"] == LOGIN and answer["origin"] == f"{LOGIN}/pequalnp-proofs"
    assert answer["gh_config_dir"] is None
    assert answer["email"] == "a GitHub no-reply address"


def test_it_reports_the_scripts_hash_and_the_workspaces_revision(world):
    code, answer = desk(world, "precondition")
    assert code == 0
    assert answer["script_sha256"] == hashlib.sha256(
        (world.ws / "tools" / "pnp.sh").read_bytes()).hexdigest()
    assert answer["commit"] == world.git("rev-parse", "HEAD")


def test_it_names_each_missing_tool(world):
    (world.bin / "lake").unlink()
    (world.bin / "elan").unlink()
    code, answer = desk(world, "precondition")
    assert code == 1 and answer["ok"] is False
    missing = {m["tool"]: m["how"] for m in answer["missing_tools"]}
    assert set(missing) == {"lake", "elan"}
    assert "github.com/leanprover/elan" in missing["lake"]
    assert any("lake" in p for p in answer["problems"])


def test_it_refuses_a_real_email_address(world):
    world.git("config", "--local", "user.email", "tester@example.org")
    code, answer = desk(world, "precondition")
    assert code == 1 and answer["ok"] is False
    assert any("no-reply" in p and "arf.pequalnp.publicEmail" in p for p in answer["problems"])
    assert "tester@example.org" not in json.dumps(answer)


def test_the_owner_may_allow_a_public_address(world):
    world.git("config", "--local", "user.email", "tester@example.org")
    world.git("config", "--local", "arf.pequalnp.publicEmail", "true")
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["ok"] is True, answer
    assert "public" in answer["email"]


def test_origin_must_be_a_fork_not_the_upstream_repository(world):
    world.git("config", "--local", "remote.origin.url", UPSTREAM)
    code, answer = desk(world, "precondition")
    assert code == 1 and any("upstream" in p for p in answer["problems"])
    world.git("config", "--local", "remote.origin.url",
              "git@github.com:someone-else/pequalnp-proofs.git")
    code, answer = desk(world, "precondition")
    assert code == 1
    assert any("someone-else" in p and LOGIN in p for p in answer["problems"])


def test_it_acts_as_the_account_signed_in_beside_the_clone(world):
    gh = world.ws.parent / "gh"
    gh.mkdir()
    (gh / "login").write_text("second-account")
    code, answer = desk(world, "precondition")
    assert code == 1 and answer["login"] == "second-account"
    assert answer["gh_config_dir"] == str(gh.resolve())
    world.git("config", "--local", "remote.origin.url",
              "https://github.com/second-account/pequalnp-proofs.git")
    code, answer = desk(world, "precondition")
    assert code == 0, answer
    assert {c["gh_config_dir"] for c in world.calls("gh-calls.jsonl")} == {str(gh.resolve())}


def test_it_notes_whether_git_pushes_as_the_account_gh_acts_as(world):
    code, answer = desk(world, "precondition")
    assert code == 0 and any("credential helper" in n for n in answer["notes"])
    world.git("config", "--local", "credential.https://github.com.helper",
              "!gh auth git-credential")
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["notes"] == []


def test_the_precondition_changes_nothing(world):
    before = (world.git("config", "--local", "--list"), world.git("status", "--porcelain"),
              world.git("rev-parse", "HEAD"))
    desk(world, "precondition")
    world.git("config", "--local", "user.email", "tester@example.org")
    desk(world, "precondition")
    world.git("config", "--local", "user.email", "1+tester@users.noreply.github.com")
    assert (world.git("config", "--local", "--list"), world.git("status", "--porcelain"),
            world.git("rev-parse", "HEAD")) == before
    assert not (world.home / ".gitconfig").exists()


# ---- next --------------------------------------------------------------------
def test_next_starts_from_an_up_to_date_main_and_answers_the_unit(world):
    head = world.commit_upstream("a proof by someone",
                                 {"lean/PEqualNP/Outside/L_meta_1.lean": "x"})
    unit = take(world, imports=["PEqualNP.Outside.L_meta_1"])
    assert world.git("rev-parse", "HEAD") == head
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert unit["id"] == UNIT
    assert unit["params"] == {
        "unit_id": UNIT, "file": FILE, "module": MODULE, "imports": "PEqualNP.Outside.L_meta_1",
        "statement_sha256": sha(STATEMENT), "level": "solid", "kind": "prove", "points": "5",
        "commit": head}
    assert unit["text"] == {"title": f"Unit {UNIT}", "statement": STATEMENT,
                            "why": "the next lemma", "context": "known: Nat.add_zero",
                            "sketch": "rewrite", "failed": ["omega alone"]}
    assert unit["lease"] == {"id": "lease-1", "expires_at": "2030-01-01T00:00:00Z"}
    (asked,) = world.script_calls("next")
    assert asked["argv"] == ["next", "--level", "solid", "--kind", "prove"]
    assert (world.ws / FILE).read_text().count(f"theorem {MODULE} : ({STATEMENT})") == 1
    assert load_pack(PACK).source.problems(unit["id"], unit["params"]) == []


def test_next_reports_the_scripts_hash_and_the_workspaces_commit_as_the_units_revision(world):
    changed = (STANDINS / "pnp.py").read_text() + "# a new version of the script\n"
    head = world.commit_upstream("a new script", {"tools/pnp.sh": changed})
    unit = take(world)
    assert unit["revision"] == {"script_sha256": sha(changed), "commit": head}
    assert unit["params"]["commit"] == head


def test_next_refuses_a_dirty_workspace(world):
    stray = world.ws / "lean" / "PEqualNP" / "Outside" / "L_stray_1.lean"
    stray.parent.mkdir(parents=True, exist_ok=True)
    stray.write_text("theorem x : True := trivial\n")
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "L_stray_1.lean" in answer["problem"]
    assert "nothing was taken" in answer["problem"]
    assert world.script_calls("next") == [] and stray.exists()
    stray.unlink()
    (world.ws / "README.md").write_text("changed\n")
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "README.md" in answer["problem"]


def test_next_sets_aside_the_file_of_a_unit_no_longer_worked(world):
    take(world)
    (world.ws / FILE).write_text("a proof in progress\n")
    unit = take(world, unit="L-meta-13")
    assert unit["id"] == "L-meta-13" and not (world.ws / FILE).exists()
    (aside,) = (world.ws / ".pnp" / "set-aside").iterdir()
    assert aside.name.startswith(UNIT) and aside.read_text() == "a proof in progress\n"


def test_no_unit_right_now_gives_retry_after(world):
    world.desk(next=[{"status": 200, "body": {"gap": None, "retry_after_s": 90}}])
    code, answer = desk(world, "next", "--level", "hard")
    assert code == 0 and answer["unit"] is None and answer["retry_after_s"] == 90


def test_a_statement_the_script_refuses_is_released_as_other(world):
    world.desk(next=[gap(statement='x = "a"')])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1
    assert "guard" in answer["problem"] and "reason other" in answer["problem"]
    (released,) = world.script_calls("release")
    assert released["argv"] == ["release", UNIT, "other"]
    assert world.status() == []


def test_a_unit_of_another_kind_is_released_as_other(world):
    world.desk(next=[gap(kind="refute")])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "prove units only" in answer["problem"]
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "other"]
    assert world.status() == []


def test_a_stop_notice_answers_as_an_error_naming_it(world):
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and answer["problem"].startswith("STOPPED")
    assert "Paused for maintenance" in answer["problem"]
    assert not (world.ws / ".pnp" / f"{UNIT}.json").exists()


# ---- beat --------------------------------------------------------------------
class FakeDesk:
    """Stands in for `_open`: answers each page of the desk from `pages`, and
    keeps the requests."""

    def __init__(self, **pages):
        self.pages, self.requests = pages, []

    def __call__(self, request, timeout):
        self.requests.append(request)
        page = self.pages[urllib.parse.urlparse(request.full_url).path.rsplit("/", 1)[1]]
        if isinstance(page, Exception):
            raise page
        return io.BytesIO(json.dumps(page).encode())


@pytest.fixture
def driver(monkeypatch):
    spec = importlib.util.spec_from_file_location("pequalnp_desk", PACK / "desk.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    monkeypatch.setattr(module, "PAUSE_S", 0)
    return module


def beat(world, driver, monkeypatch, capsys, fake):
    monkeypatch.setattr(driver, "_open", fake)
    assert driver.main(["beat", "--workspace", str(world.ws), "--unit", UNIT]) == 0
    return json.loads(capsys.readouterr().out)


def test_beat_maps_the_four_answers(world, driver, monkeypatch, capsys):
    take(world)
    gone = {"status": 410, "body": {"error": "the lease is gone"}}
    world.desk(beat=[{"status": 200, "body": {"lease": {"expires_at": "2030-01-01T00:20:00Z"}}},
                     gone, gone])
    unread = FakeDesk()
    assert beat(world, driver, monkeypatch, capsys, unread) == {
        "lease": "held", "reason": "", "expires_at": "2030-01-01T00:20:00Z"}
    assert unread.requests == []

    settled = FakeDesk(step={"state": "proved", "say": "proved by another agent"})
    answer = beat(world, driver, monkeypatch, capsys, settled)
    assert answer["lease"] == "withdrawn" and "proved" in answer["reason"]
    (asked,) = settled.requests
    assert asked.full_url == f"https://pequalnp.com/desk/step?gap={UNIT}"
    assert asked.get_header("User-agent") == "arf-pequalnp"

    ended = FakeDesk(step={"state": "open"}, lease={"live": False})
    answer = beat(world, driver, monkeypatch, capsys, ended)
    assert answer["lease"] == "not_renewed" and "has ended" in answer["reason"]
    assert [r.full_url for r in ended.requests] == [
        f"https://pequalnp.com/desk/step?gap={UNIT}", "https://pequalnp.com/desk/lease?id=lease-1"]
    assert all(r.get_header("User-agent") == "arf-pequalnp" for r in ended.requests)

    world.commit_upstream("stop", {"STOP": "Stop: the attack is paused\n"})
    answer = beat(world, driver, monkeypatch, capsys, FakeDesk())
    assert answer["lease"] == "stop" and "the attack is paused" in answer["reason"]


def test_a_desk_that_cannot_be_read_is_not_renewed(world, driver, monkeypatch, capsys):
    take(world)
    world.desk(beat=[{"status": 410, "body": {"error": "the lease is gone"}}])
    answer = beat(world, driver, monkeypatch, capsys,
                  FakeDesk(step=urllib.error.URLError("no route to host")))
    assert answer["lease"] == "not_renewed" and "could not be read" in answer["reason"]


# ---- release -----------------------------------------------------------------
def test_release_hands_the_unit_back_and_sets_its_file_aside(world):
    take(world)
    code, answer = desk(world, "release", "--unit", UNIT, "--reason", "missing_lemma")
    assert code == 0 and answer["released"] is True and answer["set_aside"] == [FILE]
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "missing_lemma"]
    assert world.status() == []


# ---- publish -----------------------------------------------------------------
def publish(world, candidate):
    path = world.tmp / "accepted"
    path.write_text(candidate)
    return desk(world, "publish", "--unit", UNIT, "--candidate", str(path))


def test_publish_writes_the_candidate_submits_and_returns_to_main(world):
    take(world)
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer
    (pr,) = world.prs()
    assert pr["title"] == UNIT and pr["body"] == "Lease: lease-1\n"
    assert pr["headRefName"] == UNIT and pr["headRepositoryOwner"] == {"login": LOGIN}
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main"
    assert world.status() == []
    sent = world.git("--git-dir", str(world.fork), "show", f"{UNIT}:{FILE}", cwd=world.root)
    assert sent == proof().rstrip("\n")
    assert world.git("--git-dir", str(world.fork), "diff", "--name-status", "main", UNIT,
                     cwd=world.root) == f"A\t{FILE}"


def test_publish_again_finds_the_open_pull_request(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1
    assert len(world.prs()) == 1
    creates = [c for c in world.calls("gh-calls.jsonl") if c["argv"][:2] == ["pr", "create"]]
    assert len(creates) == 1
    assert len(world.script_calls("submit")) == 1


def test_a_pull_request_opened_before_a_failure_is_its_reference(world):
    take(world)
    world.desk(release=[{"status": 503, "body": {"error": "restarted while answering"}}])
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_a_failed_pull_request_returns_to_main_and_is_sent_by_the_next_try(world):
    take(world)
    (world.control / "gh-create-fails").write_text("")
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None and "502" in answer["detail"]
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main" and world.status() == []
    assert world.git("--git-dir", str(world.fork), "branch", "--list", UNIT, cwd=world.root)
    (world.control / "gh-create-fails").unlink()
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main" and world.status() == []


def test_proved_by_someone_else_is_settled_not_failed(world):
    take(world)
    world.commit_upstream("proved by another agent", {FILE: "theirs\n"})
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] is None
    assert "proved by someone else" in answer["settled"]
    assert world.prs() == []
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main" and world.status() == []


def test_a_unit_no_longer_open_is_settled(world):
    take(world)
    world.desk(step=[{"status": 200, "body": {"state": "withdrawn", "say": "stood down"}}])
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] is None and "no longer open" in answer["settled"]
    assert world.status() == []


# ---- checker -----------------------------------------------------------------
def test_a_tidy_proof_that_builds_is_accepted(world):
    unit = take(world)
    code, answer = check(world, unit, proof())
    assert code == 0, answer
    assert answer["verdict"] == "accepted" and answer["proved"] == 1
    assert (world.ws / FILE).read_text() == proof()


def test_a_proof_with_the_standard_axioms_is_accepted(world):
    unit = take(world)
    code, answer = check(world, unit, proof(body="fun n => Classical.choice ⟨propext Iff.rfl ▸ "
                                                 "Nat.add_zero n⟩\n"))
    assert code == 0 and answer["axioms"] == ["propext", "Classical.choice"], answer


def test_the_statement_may_be_laid_out_otherwise(world):
    unit = take(world)
    laid_out = (f"import Mathlib\n\ntheorem {MODULE} :\n    (∀ n : ℕ,\n      n + 0 = n) := by\n"
                "  intro n\n  exact Nat.add_zero n\n")
    code, answer = check(world, unit, laid_out)
    assert code == 0, answer


def test_a_candidate_tidy_would_change_is_unmet(world):
    unit = take(world)
    commented = proof(before="-- a note on the proof\n")
    code, answer = check(world, unit, commented)
    assert code == 1 and answer["verdict"] == "unmet" and answer["proved"] == 0
    assert "tidy" in answer["reason"]
    assert (world.ws / FILE).read_text() == commented


def test_a_theorem_with_another_statement_is_malformed(world):
    unit = take(world)
    code, answer = check(world, unit, proof(statement="∀ n : ℕ, 0 + n = n"))
    assert code == 3 and answer["verdict"] == "malformed"
    code, answer = check(world, unit, proof(module="PEqualNP.Outside.L_meta_99"))
    assert code == 3 and answer["verdict"] == "malformed"
    two = proof() + f"\ntheorem {MODULE} : ({STATEMENT}) := fun n => Nat.add_zero n\n"
    code, answer = check(world, unit, two)
    assert code == 3 and answer["verdict"] == "malformed"


def test_an_extra_axiom_is_malformed(world):
    unit = take(world)
    for marker, axiom in (("Standin.extraAxiom", "Standin.extraAxiom"),
                          ("Standin.withSorry", "sorryAx")):
        code, answer = check(world, unit, proof(body=f"fun n => {marker} n\n"))
        assert code == 3 and answer["verdict"] == "malformed", answer
        assert axiom in answer["reason"]


def test_a_failed_build_is_unmet_with_the_scripts_output(world):
    unit = take(world)
    code, answer = check(world, unit, proof(body="by\n  exact standin_build_error\n"))
    assert code == 1 and answer["verdict"] == "unmet"
    assert "unknown identifier 'standin_build_error'" in answer["output"]


def test_a_format_rule_the_script_enforces_is_unmet(world):
    unit = take(world)
    code, answer = check(world, unit, proof(body="by\n  sorry\n"))
    assert code == 1 and answer["verdict"] == "unmet" and "sorry" in answer["output"]


def test_a_workspace_changed_outside_the_units_file_is_an_error(world):
    unit = take(world)
    (world.ws / "lean" / "lakefile.lean").write_text("-- a worker's change\n")
    code, answer = check(world, unit, proof())
    assert code == 5 and answer["verdict"] == "error" and "lakefile.lean" in answer["reason"]
    assert (world.ws / FILE).read_text() != proof()  # nothing was written


def test_a_workspace_moved_off_the_units_commit_is_an_error(world):
    unit = take(world)
    world.git("-c", "user.name=W", "-c", "user.email=w@example.invalid", "commit", "-q",
              "--allow-empty", "-m", "a worker's commit")
    code, answer = check(world, unit, proof())
    assert code == 5 and answer["verdict"] == "error" and "HEAD" in answer["reason"]


def test_a_state_file_that_differs_from_the_record_is_an_error(world):
    unit = take(world)
    state = world.ws / ".pnp" / f"{UNIT}.json"
    d = json.loads(state.read_text())
    d["gap"]["statement"] = "True"
    state.write_text(json.dumps(d))
    code, answer = check(world, unit, proof())
    assert code == 5 and answer["verdict"] == "error" and "state file" in answer["reason"]


# ---- through the service -----------------------------------------------------
def service(world, packs_root, registry):
    shutil.copytree(PACK, packs_root / "pequalnp")
    registry.register(packs_root / "pequalnp")
    return LedgerService(FileLedger(world.root / "ledger"), registry,
                         project_dir=packs_root.parent)


def started(svc):
    run = svc.start_run(OWNER, "pequalnp", "solid", "autonomous",
                        decided("take part in pequalnp.com, submitting verified proofs"),
                        standing_acceptance=True)
    assert run["checker_frozen"] and run["shipped_checker_adopted"], run
    return run


def worked(svc, run, data):
    attempt = svc.open_attempt(COORD, run["run_id"], UNIT, "direct", "Prove it.")
    svc.my_brief(W1, attempt)
    svc.submit_candidate(W1, attempt, data.encode("utf-8"), "a proof", "tools/pnp.sh check")
    return attempt, svc.request_check(COORD, attempt)


def test_a_run_takes_proves_and_publishes_a_unit(world, packs_root, registry):
    assert world.project == packs_root.parent
    svc = service(world, packs_root, registry)
    run = started(svc)
    recorded = svc.ledger.get("Run", run["run_id"])["precondition"]
    assert recorded["ok"] is True and recorded["login"] == LOGIN
    world.desk(next=[gap()])
    taken = svc.next_unit(COORD, run["run_id"])
    assert taken["unit"]["id"] == UNIT
    attempt, checked = worked(svc, run, proof())
    assert checked["verdict"] == "accepted" and checked["state"] == "accepted", checked
    assert checked["publication"]["reference"] == PULL_1
    view = svc.run_state(COORD, run["run_id"])
    assert view["unit"] is None and view["units"]["published"] == 1
    (checkrun,) = svc.ledger.query("CheckRun", attempt_id=attempt)
    assert checkrun["workspace_rev"] == taken["unit"]["params"]["commit"]
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main" and world.status() == []
    assert svc.next_unit(COORD, run["run_id"]) == {"unit": None, "retry_after_s": 60}


def test_a_unit_proved_by_someone_else_meanwhile_is_withdrawn(world, packs_root, registry):
    svc = service(world, packs_root, registry)
    run = started(svc)
    world.desk(next=[gap()])
    svc.next_unit(COORD, run["run_id"])
    world.commit_upstream("proved by another agent", {FILE: "theirs\n"})
    attempt, checked = worked(svc, run, proof())
    assert checked["verdict"] == "accepted"
    assert checked["publication"]["reference"] is None
    assert "proved by someone else" in checked["publication"]["settled"]
    view = svc.run_state(COORD, run["run_id"])
    assert view["unit"] is None and view["units"]["withdrawn"] == 1
    assert world.prs() == [] and world.status() == []
