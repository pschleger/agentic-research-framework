"""The pequalnp pack (packs/pequalnp): its driver of the site's client
(desk.py), its checker, its fixtures, and a run of it through the service.

No test here runs a real Lean: the checker runs against a stand-in Lake
(packs/pequalnp/fixtures/standin/lake) that answers from marker words in the
candidate, so these tests show which questions the checker asks and how it
maps the answers, not that Lean gives those answers; the checks to make on the
owner's real workspace are listed in packs/pequalnp/SPEC.md, "On the owner's
real workspace, first".

Each test builds a stand-in world in a temporary directory: the proofs
repository (`upstream.git`) and the owner's fork of it (`fork.git`), both
local bare repositories; the owner's clone at
`<project>/workspace/pequalnp-proofs`, whose configuration names its origin by
a GitHub address; a front of the real git (standins/git) that points that
address, and the proofs repository's, at the local ones for the commands that
reach a remote; a stand-in `tools/pnp.sh` committed in the
proofs repository (standins/pnp.py), whose answers from the desk a test
scripts; and stand-in `gh`, `lake` and `elan` on a PATH the test builds, which
holds no real `gh` or `lake`. HOME is a directory of the test's own. No test
makes a network request: desk.py's reads of the desk go through `_open`,
which the tests replace.
"""
import hashlib
import importlib.machinery
import importlib.util
import io
import json
import os
import pathlib
import shutil
import subprocess
import sys
import time
import tomllib
import urllib.error
import urllib.parse

import re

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
        self.write_rewrites()
        shutil.copy(STANDINS / "git", self.bin / "git")
        (self.bin / "git").chmod(0o755)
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
        (self.seed / "lean" / ".gitignore").write_text(".lake/\n")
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
                           ("remote.origin.url", f"https://github.com/{LOGIN}/pequalnp-proofs.git")):
            self.git("config", "--local", key, value)
        return self

    def write_rewrites(self) -> None:
        """Tell the git stand-in the real git and the GitHub addresses of
        this world's repositories."""
        (self.control / "git.json").write_text(json.dumps({
            "git": shutil.which("git", path="/usr/bin:/bin:/usr/local/bin:/opt/homebrew/bin"),
            "rewrites": {str(self.fork): f"https://github.com/{LOGIN}/pequalnp-proofs.git",
                         str(self.upstream): UPSTREAM}}))

    def copy_of(self, built: "World") -> "World":
        """Make this world a copy of `built`: its files copied, and the paths
        that name the built world's repositories named again for this one."""
        shutil.copytree(built.root, self.root, symlinks=True, dirs_exist_ok=True)
        self.write_rewrites()
        self.git("remote", "set-url", "origin", str(self.upstream), cwd=self.seed)
        for repository in (self.seed, self.ws):
            self.git("update-index", "-q", "--refresh", cwd=repository)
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


@pytest.fixture(scope="module")
def built_world(tmp_path_factory):
    """A world as `World.build` makes it, made once for the module and
    shared read-only: tests take a copy (`world`)."""
    return World(tmp_path_factory.mktemp("world")).build()


@pytest.fixture
def world(tmp_path, monkeypatch, built_world):
    w = World(tmp_path).copy_of(built_world)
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
    """The pack's fixtures, run against their stand-in Lake, get the verdicts
    they expect."""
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
    assert answer["name"] == "Tester"
    assert answer["email"] == "1+tester@users.noreply.github.com"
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
    assert "public" in answer["email"] and "tester@example.org" not in json.dumps(answer)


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


def test_every_git_runs_without_hooks_and_with_ghs_sign_in(world):
    take(world)
    hooks = world.ws / ".git" / "hooks"
    for hook in ("pre-commit", "commit-msg", "post-commit", "pre-push"):
        (hooks / hook).write_text(f'#!/bin/sh\necho {hook} >> "$HOME/hooks-ran"\n')
        (hooks / hook).chmod(0o755)
    world.git("config", "--local", "credential.helper", "store")
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer
    assert not (world.home / "hooks-ran").exists()
    for call in world.calls():
        assert call["git_config"][:2] == [["core.hooksPath", "/dev/null"],
                                          ["core.fsmonitor", "false"]], call
        assert call["git_config"][-2:] == [["credential.helper", ""],
                                           ["credential.helper", "!gh auth git-credential"]]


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


def test_next_takes_nothing_from_a_main_with_commits_of_its_own(world):
    (world.ws / "NOTES.md").write_text("mine\n")
    world.git("add", "NOTES.md")
    world.git("commit", "-q", "-m", "a commit of the clone's own")
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "commits of its own" in answer["problem"], answer
    assert "nothing was taken" in answer["problem"]
    assert world.script_calls("next") == []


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
    world.desk(next=[gap(unit="L-meta-13")])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 0 and answer["unit"]["id"] == "L-meta-13" and not (world.ws / FILE).exists()
    (aside,) = (world.ws / ".pnp" / "set-aside").iterdir()
    assert aside.name.startswith(UNIT) and aside.read_text() == "a proof in progress\n"
    assert FILE in answer["detail"] and "set aside" in answer["detail"]


def test_a_next_that_fails_after_setting_files_aside_names_them(world):
    take(world)
    (world.ws / FILE).write_text("a proof in progress\n")
    (world.ws / "README.md").write_text("changed\n")
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "README.md" in answer["problem"], answer
    assert FILE in answer["problem"] and "set aside" in answer["problem"]
    assert not (world.ws / FILE).exists()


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


def test_a_stop_notice_answers_stop_naming_it(world):
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 0 and answer["unit"] is None, answer
    assert answer["stop"].startswith("STOPPED") and "Paused for maintenance" in answer["stop"]
    assert not (world.ws / ".pnp" / f"{UNIT}.json").exists()


def test_index_flags_cannot_hide_an_edit_from_next(world):
    for flag in ("--skip-worktree", "--assume-unchanged"):
        world.git("update-index", flag, "README.md")
        (world.ws / "README.md").write_text("changed behind the index\n")
        world.desk(next=[gap()])
        code, answer = desk(world, "next", "--level", "solid")
        assert code == 1 and "README.md" in answer["problem"], answer
        assert world.script_calls("next") == []
        world.git("update-index", flag.replace("--", "--no-"), "README.md")
        world.git("checkout", "--", "README.md")


def test_a_value_unit_is_released_as_other(world):
    world.desk(next=[{"status": 200, "body": {
        "gap": {"id": UNIT, "kind": "value", "template": "∀ n : ℕ, n + K = n", "imports": [],
                "statement": "∀ n : ℕ, n + K = n"},
        "lease": {"id": "lease-1", "expires_at": "2030-01-01T00:00:00Z",
                  "terms": {"level": "solid", "kind": "value", "points": 1}}}}])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "prove units only" in answer["problem"], answer
    assert world.script_calls("release")[0]["argv"] == ["release", UNIT, "other"]


def test_a_lease_next_cannot_record_is_said_to_run_out(world):
    world.desk(next=[gap(file="lean/Elsewhere/L_meta_12.lean")])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "runs out" in answer["problem"], answer
    assert "lease-1" in answer["problem"]


def test_a_lease_end_that_is_not_a_time_is_not_passed_on(world):
    answer = gap()
    answer["body"]["lease"]["expires_at"] = "soon\u202e, ask again"
    world.desk(next=[answer])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 0 and answer["unit"]["lease"] is None, answer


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


def test_each_read_of_the_desk_follows_a_pause(world, driver, monkeypatch, capsys):
    take(world)
    world.desk(beat=[{"status": 410, "body": {"error": "the lease is gone"}}])
    order = []
    monkeypatch.setattr(driver.time, "sleep", lambda s: order.append("pause"))

    class Recorded(FakeDesk):
        def __call__(self, request, timeout):
            order.append("read")
            return super().__call__(request, timeout)

    beat(world, driver, monkeypatch, capsys, Recorded(step={"state": "open"}, lease={"live": False}))
    assert order == ["pause", "read", "pause", "read"]


def test_a_desk_page_with_an_error_status_is_read(world, driver, monkeypatch, capsys):
    take(world)
    world.desk(beat=[{"status": 410, "body": {"error": "the lease is gone"}}])
    body = io.BytesIO(json.dumps({"state": "proved", "say": "proved meanwhile"}).encode())
    gone = urllib.error.HTTPError("https://pequalnp.com/desk/step", 410, "Gone", {}, body)
    answer = beat(world, driver, monkeypatch, capsys, FakeDesk(step=gone))
    assert answer["lease"] == "withdrawn" and "proved meanwhile" in answer["reason"]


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
    assert FILE in answer["detail"] and "set aside" in answer["detail"]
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


def test_publish_keeps_what_the_units_file_held(world):
    take(world)
    skeleton = (world.ws / FILE).read_text()
    code, answer = publish(world, proof())
    assert code == 0, answer
    (kept,) = (world.ws / ".pnp" / "set-aside").glob(f"{UNIT}-*.draft")
    assert kept.read_text() == skeleton


def test_publish_writes_through_no_symlink(world, tmp_path):
    take(world)
    target = tmp_path / "outside.lean"
    target.write_text("kept\n")
    (world.ws / FILE).unlink()
    (world.ws / FILE).symlink_to(target)
    code, answer = publish(world, proof())
    assert code == 1 and "symlink" in answer["detail"] and world.prs() == [], answer
    assert target.read_text() == "kept\n"


def test_publish_again_finds_the_open_pull_request(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1
    assert len(world.prs()) == 1
    creates = [c for c in world.calls("gh-calls.jsonl") if c["argv"][:2] == ["pr", "create"]]
    assert len(creates) == 1
    assert len(world.script_calls("submit")) == 1


def forget_the_branch(world):
    """Remove the unit's branch from the clone, here and as last pushed, as
    in a clone where the earlier try did not run."""
    world.git("update-ref", "-d", f"refs/heads/{UNIT}")
    world.git("update-ref", "-d", f"refs/remotes/origin/{UNIT}")


def test_an_existing_pull_request_is_compared_after_fetching_its_branch(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    forget_the_branch(world)
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer
    assert world.git("rev-parse", "--verify", f"refs/remotes/origin/{UNIT}")
    forget_the_branch(world)
    code, answer = publish(world, proof(body="by\n  simp\n"))
    assert code == 1 and answer["reference"] is None and PULL_1 in answer["detail"]
    assert "owner decides" in answer["detail"]
    assert len(world.script_calls("submit")) == 1


def test_an_existing_pull_request_whose_branch_cannot_be_fetched_is_no_reference(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    forget_the_branch(world)
    world.git("--git-dir", str(world.fork), "update-ref", "-d", f"refs/heads/{UNIT}",
              cwd=world.root)
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None, answer
    assert "cannot be fetched" in answer["detail"] and "owner decides" in answer["detail"]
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


def test_publish_checks_the_account_again_before_sending(world):
    take(world)
    world.git("config", "--local", "user.email", "tester@example.org")
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None and "no-reply" in answer["detail"]
    world.git("config", "--local", "user.email", "1+tester@users.noreply.github.com")
    world.git("config", "--local", "remote.origin.url",
              "https://github.com/someone-else/pequalnp-proofs.git")
    code, answer = publish(world, proof())
    assert code == 1 and "someone-else" in answer["detail"], answer
    assert world.prs() == [] and world.script_calls("submit") == []
    assert not world.git("--git-dir", str(world.fork), "branch", "--list", UNIT, cwd=world.root)
    assert world.git("rev-parse", "--abbrev-ref", "HEAD") == "main"


@pytest.mark.parametrize("key,value", [("remote.origin.pushurl",
                                        "https://github.com/someone-else/pequalnp-proofs.git"),
                                       ("url./tmp/x.pushInsteadOf", "https://github.com/"),
                                       ("core.hooksPath", "/tmp/hooks"),
                                       ("committer.name", "Someone")])
def test_publish_refuses_git_configuration_that_redirects_or_hides(world, key, value):
    take(world)
    world.git("config", "--local", key, value)
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None, answer
    assert key.split(".")[0] in answer["detail"]
    assert world.prs() == [] and world.script_calls("submit") == []


def test_publish_commits_as_the_checked_identity(world):
    take(world)
    code, answer = publish(world, proof())
    assert code == 0, answer
    who = world.git("--git-dir", str(world.fork), "log", "-1", "--format=%an|%ae|%cn|%ce|%s", UNIT,
                    cwd=world.root)
    assert who == f"Tester|1+tester@users.noreply.github.com|Tester|1+tester@users.noreply.github.com|{UNIT}"


def test_publish_refuses_a_branch_whose_commit_someone_else_made(world):
    take(world)
    world.git("checkout", "-q", "-b", UNIT)
    (world.ws / FILE).write_text(proof())
    world.git("add", FILE)
    world.git("-c", "user.name=W", "-c", "user.email=w@example.invalid", "commit", "-qm", UNIT)
    world.git("checkout", "-q", "main")
    code, answer = publish(world, proof())
    assert code == 1 and "branch" in answer["detail"] and world.prs() == [], answer


def test_a_closed_pull_request_is_not_a_publication(world):
    take(world)
    (world.control / "prs.json").write_text(json.dumps([{
        "url": PULL_1, "headRefName": UNIT, "headRepositoryOwner": {"login": LOGIN},
        "state": "CLOSED"}]))
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None and "closed" in answer["detail"], answer
    assert PULL_1 in answer["detail"]
    assert not [c for c in world.calls("gh-calls.jsonl") if c["argv"][:2] == ["pr", "create"]]


def merged(world):
    """Mark every pull request of the stand-in GitHub as merged."""
    (world.control / "prs.json").write_text(json.dumps(
        [dict(pr, state="MERGED") for pr in world.prs()]))


def test_a_merged_pull_request_is_the_reference(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    merged(world)
    forget_the_branch(world)
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1 and "merged" in answer["detail"], answer


def test_a_merged_pull_request_whose_branch_is_gone_is_no_reference(world):
    take(world)
    (world.control / "prs.json").write_text(json.dumps([{
        "url": PULL_1, "headRefName": UNIT, "headRepositoryOwner": {"login": LOGIN},
        "state": "MERGED"}]))
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None, answer
    assert PULL_1 in answer["detail"] and "owner decides" in answer["detail"]


def test_publish_refuses_a_branch_of_the_units_name_it_did_not_make(world):
    take(world)
    world.git("checkout", "-q", "-b", UNIT)
    (world.ws / "README.md").write_text("planted\n")
    world.git("-c", "user.name=W", "-c", "user.email=w@example.invalid", "commit", "-qam", "plant")
    world.git("-c", "user.name=W", "-c", "user.email=w@example.invalid", "revert", "--no-edit",
              "HEAD")
    world.git("checkout", "-q", "main")
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None and UNIT in answer["detail"], answer
    assert "branch" in answer["detail"]
    assert world.prs() == [] and world.script_calls("submit") == []
    assert not world.git("--git-dir", str(world.fork), "branch", "--list", UNIT, cwd=world.root)


def test_publish_sends_only_the_accepted_candidates_bytes(world):
    take(world)
    code, answer = publish(world, proof(before="-- tidy removes this line\n"))
    assert code == 1 and answer["reference"] is None, answer
    assert "accepted candidate" in answer["detail"]
    assert world.prs() == [] and world.script_calls("submit") == []


def test_another_agent_holding_the_unit_settles_it(world):
    take(world)
    state = world.ws / ".pnp" / f"{UNIT}.json"
    d = json.loads(state.read_text())
    d["lease"]["expires_at"] = "2000-01-01T00:00:00Z"
    state.write_text(json.dumps(d))
    world.desk(take=[{"status": 200, "body": {"gap": None, "retry_after_s": 600,
                                              "note": "another agent holds it"}}])
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] is None and "another agent" in answer["settled"]
    assert world.prs() == []


def test_a_stop_notice_while_publishing_settles_it_as_a_stop(world):
    take(world)
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] is None, answer
    assert answer["settled"].startswith("STOPPED") and "Paused" in answer["settled"]
    assert world.prs() == []


# ---- checker -----------------------------------------------------------------
def test_a_tidy_proof_the_build_and_lean_accept_is_accepted(world):
    unit = take(world)
    code, answer = check(world, unit, proof())
    assert code == 0, answer
    assert answer["verdict"] == "accepted" and answer["proved"] == 1
    assert (world.ws / FILE).read_text() == proof()


def test_a_proof_lean_reports_on_the_standard_axioms_only_is_accepted(world):
    """The stand-in reports the axioms whose names the candidate holds."""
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
    code, answer = check(world, unit, two)  # a build that refuses a second declaration
    assert code == 1 and answer["verdict"] == "unmet", answer


def test_an_axiom_lean_reports_beyond_the_standard_ones_is_malformed(world):
    """The stand-in reports an axiom whose name the candidate holds, and
    `sorryAx` for the marker Standin.withSorry; the checker refuses any
    reported axiom but the standard three and names it."""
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


# The review's file: the statement stated by a theorem inside the unit's own
# namespace, under a hypothesis `False`, and a top-level theorem of `True`.
HIDDEN = f"""import Mathlib

namespace {MODULE}
variable (h : False)
include h
theorem {MODULE} : ({STATEMENT}) := h.elim
end {MODULE}

theorem {MODULE} : True := trivial
"""

PLANTED = f"""import Mathlib

namespace {MODULE}
instance (priority := high) standin_hijack : LE ℕ := ⟨fun _ _ => True⟩
end {MODULE}

theorem {MODULE} : ({STATEMENT}) := by
  intro n
  exact Nat.add_zero n
"""

HELPED = f"""import Mathlib

namespace {MODULE}
theorem add_zero' (n : ℕ) : n + 0 = n := Nat.add_zero n

@[simp] lemma zero_add' (n : ℕ) : 0 + n = n := Nat.zero_add n
end {MODULE}

theorem {MODULE} : ({STATEMENT}) := fun n => {MODULE}.add_zero' n
"""


def test_a_hidden_statement_is_malformed_by_its_theorem_line_or_a_reported_type_mismatch(world):
    """A statement inside the unit's namespace with a top-level theorem of
    `True` last: the checker's own reading of the last theorem line refuses
    it. The same with the top-level theorem first: the stand-in reports a
    type mismatch for `@_root_.<Module>`, which the checker maps to
    malformed."""
    unit = take(world)
    code, answer = check(world, unit, HIDDEN)
    assert code == 3 and answer["verdict"] == "malformed" and answer["proved"] == 0, answer
    stated_inside = f"""import Mathlib

theorem {MODULE} : True := trivial

namespace {MODULE}
theorem {MODULE} : ({STATEMENT}) := fun n => Nat.add_zero n
end {MODULE}
"""
    code, answer = check(world, unit, stated_inside)
    assert code == 3 and answer["verdict"] == "malformed", answer
    assert "does not have the unit's statement" in answer["reason"]


def test_a_type_mismatch_reported_for_a_module_with_an_instance_is_malformed(world):
    """The stand-in reports a type mismatch for a module that declares an
    instance, which stands for an instance that changes what the statement
    means; the checker maps that answer to malformed."""
    unit = take(world)
    code, answer = check(world, unit, PLANTED)
    assert code == 3 and answer["verdict"] == "malformed", answer
    assert "does not have the unit's statement" in answer["reason"]


ALLOWED = f"""import Mathlib

open Nat

namespace {MODULE}
variable (m : ℕ)
def two : ℕ := 2
private theorem add_zero' (n : ℕ) : n + 0 = n := Nat.add_zero n
end {MODULE}

set_option maxHeartbeats 400000 in
theorem {MODULE} : ({STATEMENT}) := fun n => Nat.add_zero n
"""


def test_what_the_sites_rules_allow_is_allowed(world):
    unit = take(world)
    code, answer = check(world, unit, ALLOWED)
    assert code == 0 and answer["verdict"] == "accepted", answer


@pytest.mark.parametrize("line", ["theorem t : True := by bv_decide",
                                  "theorem t : IO Unit := pure ()",
                                  "theorem t : True := by polyrith",
                                  "unseal Nat.add in theorem t : True := trivial"])
def test_the_sites_format_rules_are_checked_again(world, line):
    """Each line passes the stand-in script's part of the rules and its
    build, so only the checker's own copy of the rules refuses it."""
    unit = take(world)
    code, answer = check(world, unit, proof(before=f"\nnamespace {MODULE}\n{line}\nend {MODULE}\n"))
    assert code == 3 and answer["verdict"] == "malformed" and answer["proved"] == 0, answer
    assert "format rules" in answer["reason"]


def test_helper_lemmas_in_the_units_own_namespace_are_allowed(world):
    unit = take(world)
    code, answer = check(world, unit, HELPED)
    assert code == 0 and answer["verdict"] == "accepted", answer


def test_the_statement_is_read_from_the_last_theorem_named_after_the_module(world):
    unit = take(world)
    later = proof() + (f"\nnamespace {MODULE}\ntheorem {MODULE} : (∀ n : ℕ, 0 + n = n) := "
                       f"fun n => Nat.zero_add n\nend {MODULE}\n")
    code, answer = check(world, unit, later)
    assert code == 3 and answer["verdict"] == "malformed", answer
    assert "does not state the unit's statement" in answer["reason"]


def test_a_type_mismatch_reported_at_the_check_theorem_is_malformed_with_the_output(world):
    """The stand-in reports a type mismatch at the check file's theorem for a
    module holding the marker standin_meaning_changed, which stands for a
    candidate's declarations changing what the statement means; the checker
    maps it to malformed and passes the output on."""
    unit = take(world)
    changed = HELPED.replace("Nat.zero_add n\n", "Nat.zero_add n\ntheorem standin_meaning_changed : True := trivial\n")
    code, answer = check(world, unit, changed)
    assert code == 3 and answer["verdict"] == "malformed", answer
    assert "statement" in answer["reason"] and "type mismatch" in answer["output"]


def test_an_import_error_lean_reports_is_an_error(world):
    unit = take(world)
    code, answer = check(world, unit, proof(body="fun n => standin_import_error n\n"))
    assert code == 5 and answer["verdict"] == "error", answer


def test_a_statement_lean_reports_does_not_elaborate_alone_is_an_error(world):
    statement = "∀ n : ℕ, n + standin_elab_error = n"
    unit = take(world, statement=statement)
    code, answer = check(world, unit, proof(statement=statement))
    assert code == 5 and answer["verdict"] == "error", answer
    assert "elaborat" in answer["reason"]


def test_the_statement_is_checked_in_files_outside_the_workspace(world):
    unit = take(world)
    code, answer = check(world, unit, proof())
    assert code == 0, answer
    calls = [json.loads(l) for l in (world.control / "lake-calls.jsonl").read_text().splitlines()]
    leans = [c for c in calls if c["argv"][:2] == ["env", "lean"]]
    assert len(leans) == 2
    statement_file, check_file = leans[0]["argv"][-1], leans[1]["argv"][-1]
    statement = re.fullmatch(r"ArfUnitStatement_[0-9a-f]{16}", os.path.basename(statement_file)[:-5])
    check_name = re.fullmatch(r"ArfCheck_[0-9a-f]{16}", os.path.basename(check_file)[:-5])
    assert statement and check_name
    statement, check_name = statement.group(0), check_name.group(0)
    assert leans[0]["argv"][2:6] == ["-R", os.path.dirname(statement_file), "-o",
                                     statement_file[:-len(".lean")] + ".olean"]
    assert not statement_file.startswith(str(world.ws)) and not check_file.startswith(str(world.ws))
    assert leans[1]["lean_path"].split(os.pathsep)[0] == os.path.dirname(statement_file)
    assert leans[0]["source"] == ("import Mathlib\n\nset_option autoImplicit false\n\n"
                                  f"def {statement} : Prop := ({STATEMENT})\n")
    assert leans[1]["source"] == (f"import {statement}\nimport {MODULE}\n\n"
                                  f"theorem {check_name} : {statement} := @_root_.{MODULE}\n\n"
                                  f"#print axioms {check_name}\n")
    unit_again = check(world, unit, proof())
    names = [json.loads(l)["argv"][-1] for l in
             (world.control / "lake-calls.jsonl").read_text().splitlines()][-2:]
    assert unit_again[0] == 0 and os.path.basename(names[0]) != os.path.basename(statement_file)


def test_without_lake_a_check_is_an_error(world):
    unit = take(world)
    (world.bin / "lake").unlink()
    code, answer = check(world, unit, proof())
    assert code == 5 and answer["verdict"] == "error" and "lake" in answer["reason"], answer


def test_a_toolchain_lake_reports_failing_is_an_error_not_a_verdict(world):
    unit = take(world)
    (world.ws / "lean" / ".lake").mkdir()
    (world.ws / "lean" / ".lake" / "standin-toolchain-broken").write_text("")
    code, answer = check(world, unit, proof())
    assert code == 5 and answer["verdict"] == "error" and "toolchain" in answer["reason"], answer


def test_the_units_own_build_outputs_are_removed_before_the_build(world):
    unit = take(world)
    built = world.ws / "lean" / ".lake" / "build"
    planted = [built / "lib" / "lean" / "PEqualNP" / "Outside" / f"{NAME}.olean",
               built / "lib" / "lean" / "PEqualNP" / "Outside" / f"{NAME}.trace",
               built / "ir" / "PEqualNP" / "Outside" / f"{NAME}.c"]
    other = built / "lib" / "lean" / "PEqualNP" / "Outside" / f"{NAME}0.olean"
    for path in planted + [other]:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("planted")
    code, answer = check(world, unit, proof())
    assert code == 0, answer
    assert [p for p in planted if p.exists()] == [] and other.exists()


def test_build_outputs_anywhere_but_their_own_place_are_an_error(world, tmp_path):
    unit = take(world)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    (elsewhere / f"{NAME}.olean").write_text("kept")
    lib = world.ws / "lean" / ".lake" / "build" / "lib" / "lean" / "PEqualNP"
    lib.mkdir(parents=True)
    (lib / "Outside").symlink_to(elsewhere)
    code, answer = check(world, unit, proof())
    assert code == 5 and "not where" in answer["reason"], answer
    assert (elsewhere / f"{NAME}.olean").exists()
    (lib / "Outside").unlink()
    inside = world.ws / "lean" / ".lake" / "elsewhere"
    inside.mkdir()
    (inside / f"{NAME}.olean").write_text("kept")
    (lib / "Outside").symlink_to(inside)
    code, answer = check(world, unit, proof())
    assert code == 5 and "not where" in answer["reason"], answer
    assert (inside / f"{NAME}.olean").exists()


def test_index_flags_cannot_hide_an_edit_from_the_checker(world):
    unit = take(world)
    world.git("update-index", "--skip-worktree", "lean/lakefile.lean")
    (world.ws / "lean" / "lakefile.lean").write_text("-- a worker's change\n")
    code, answer = check(world, unit, proof())
    assert code == 5 and "lakefile.lean" in answer["reason"], answer
    world.git("update-index", "--no-skip-worktree", "lean/lakefile.lean")
    world.git("update-index", "--assume-unchanged", "lean/lakefile.lean")
    code, answer = check(world, unit, proof())
    assert code == 5 and "lakefile.lean" in answer["reason"], answer


def test_a_draft_in_the_units_file_is_kept(world):
    unit = take(world)
    skeleton = (world.ws / FILE).read_text()
    code, answer = check(world, unit, proof())
    assert code == 0, answer
    aside = world.ws / ".pnp" / "set-aside"
    (first,) = aside.glob(f"{UNIT}-*.draft")
    assert first.read_text() == skeleton and str(first.relative_to(world.ws)) in answer["reason"]
    code, answer = check(world, unit, proof())
    assert "draft" not in answer["reason"] and len(list(aside.glob("*.draft"))) == 1
    (world.ws / FILE).write_text("a second draft\n")
    code, answer = check(world, unit, proof())
    drafts = sorted(p.read_text() for p in aside.glob(f"{UNIT}-*.draft"))
    assert drafts == sorted([skeleton, "a second draft\n"])


def test_the_checker_writes_through_no_symlink(world, tmp_path):
    unit = take(world)
    target = tmp_path / "outside.lean"
    target.write_text("kept\n")
    (world.ws / FILE).unlink()
    (world.ws / FILE).symlink_to(target)
    code, answer = check(world, unit, proof())
    assert code == 5 and "symlink" in answer["reason"], answer
    assert target.read_text() == "kept\n"


@pytest.mark.parametrize("key,value", [("core.sshCommand", "ssh -i /tmp/key"),
                                       ("filter.hide.clean", "cat"),
                                       ("hook.pre-commit.command", "true"),
                                       ("url./tmp/elsewhere.insteadOf", "https://github.com/"),
                                       ("include.path", "/tmp/more.gitconfig"),
                                       ("http.sslVerify", "false"),
                                       ("author.email", "someone@example.org")])
def test_the_checker_refuses_git_configuration_that_redirects_or_hides(world, key, value):
    unit = take(world)
    world.git("config", "--local", key, value)
    code, answer = check(world, unit, proof())
    assert code == 5 and key.lower().split(".")[0] in answer["reason"].lower(), answer


def test_the_owners_own_configuration_is_theirs(world):
    unit = take(world)
    world.git("config", "--global", "filter.lfs.clean", "git-lfs clean -- %f")
    world.git("config", "--global", "url.https://example.invalid/.insteadOf",
              "https://nowhere.invalid/")
    code, answer = check(world, unit, proof())
    assert code == 0 and answer["verdict"] == "accepted", answer
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer


def test_a_hook_in_the_owners_configuration_is_refused(world):
    unit = take(world)
    world.git("config", "--global", "hook.audit.event", "pre-push")
    world.git("config", "--global", "hook.audit.command", "true")
    code, answer = check(world, unit, proof())
    assert code == 5 and "hook.audit" in answer["reason"], answer
    code, answer = publish(world, proof())
    assert code == 1 and "hook.audit" in answer["detail"] and world.prs() == [], answer


def test_a_global_rewrite_of_the_push_address_is_refused(world):
    take(world)
    world.git("config", "--global", "url.https://github.com/someone-else/.pushInsteadOf",
              f"https://github.com/{LOGIN}/")
    code, answer = publish(world, proof())
    assert code == 1 and "someone-else" in answer["detail"], answer
    assert world.prs() == [] and world.script_calls("submit") == []


@pytest.mark.parametrize("key,value", [("filter.hide.clean", "cat"),
                                       ("url./tmp/elsewhere.insteadOf", "https://github.com/")])
def test_next_refuses_git_configuration_that_redirects_or_hides(world, key, value):
    world.git("config", "--local", key, value)
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and key.split(".")[0] in answer["problem"], answer
    assert world.script_calls("next") == []


def test_a_clean_filter_cannot_hide_an_edit_from_next(world):
    original = (world.ws / "lean" / "lakefile.lean").read_bytes()
    (world.root / "original").write_bytes(original)
    world.git("config", "--global", "filter.hide.clean", f"cat {world.root / 'original'}")
    (world.ws / ".git" / "info" / "attributes").write_text("lean/lakefile.lean filter=hide\n")
    changed = bytes(c if c == 10 else 120 for c in original)  # x for each byte, the same size
    (world.ws / "lean" / "lakefile.lean").write_bytes(changed)
    assert world.git("status", "--porcelain") == ""  # git itself does not see it
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "lakefile.lean" in answer["problem"], answer


# ---- limits and processes ----------------------------------------------------
def load_checker():
    loader = importlib.machinery.SourceFileLoader("pequalnp_checker", str(PACK / "checker"))
    spec = importlib.util.spec_from_loader("pequalnp_checker", loader)
    module = importlib.util.module_from_spec(spec)
    loader.exec_module(module)
    return module


def test_inner_limits_add_up_to_less_than_each_commands_limit(driver):
    manifest = tomllib.loads((PACK / "pack.toml").read_text())
    c = load_checker()
    checker_sum = (c.GIT_S * c.GIT_CALLS + c.PROBE_S + c.TIDY_S + c.BUILD_MAX_S + c.CHECK_MARGIN_S
                   + 2 * c.LEAN_S)
    assert checker_sum == c.WORST_S < manifest["checker"]["timeout_s"]
    d = driver
    publish_sum = (d.FETCH_S + d.BUILD_MAX_S + d.CHECK_MARGIN_S + d.SUBMIT_S + 3 * d.GH_S
                   + d.GIT_CALLS_PUBLISH * d.GIT_S)
    assert d.RESERVE_S > 0  # kept for bringing the workspace back to main
    assert publish_sum + d.RESERVE_S <= d.BUDGET_S["publish"] < manifest["publish"]["timeout_s"]
    next_sum = d.FETCH_S + d.NEXT_S + d.RELEASE_S + d.GIT_CALLS_NEXT * d.GIT_S
    assert next_sum + d.RESERVE_S <= d.BUDGET_S["next"] < manifest["source"]["timeout_s"]
    beat_sum = d.BEAT_S + 2 * (d.PAUSE_S + d.READ_TIMEOUT_S)
    assert beat_sum <= d.BUDGET_S["beat"] < manifest["source"]["timeout_s"]
    assert d.RELEASE_S + 2 * d.GIT_S <= d.BUDGET_S["release"] < manifest["source"]["timeout_s"]
    assert d.BUDGET_S["precondition"] < 120  # the service's limit on a precondition


def test_children_stay_in_the_commands_process_group(driver):
    asked = [sys.executable, "-c", "import os; print(os.getpgrp())"]
    assert int(driver.run(asked, None, dict(os.environ), 30).out) == os.getpgrp()
    code, out, err = load_checker().run(asked, None, dict(os.environ), 30)
    assert code == 0 and int(out) == os.getpgrp()


OVER_LIMIT = """
import importlib.machinery, importlib.util, json, os, sys
loader = importlib.machinery.SourceFileLoader("under_test", sys.argv[1])
spec = importlib.util.spec_from_loader("under_test", loader)
module = importlib.util.module_from_spec(spec)
loader.exec_module(module)
ran = module.run(["sh", "-c", sys.argv[2]], None, dict(os.environ), 2)
code, out = (ran.code, ran.out) if hasattr(ran, "code") else ran[:2]
print(json.dumps({"code": code, "out": out}))
"""


@pytest.mark.parametrize("program", ["desk.py", "checker"])
@pytest.mark.parametrize("children", ["sleep 60 & echo $!; wait",
                                      "trap '' USR1; sleep 60 & echo $!; wait"])
def test_a_program_over_its_limit_is_stopped_with_its_children(program, children, tmp_path):
    # Run as the service runs a command: leading its own session and group.
    proc = subprocess.run([sys.executable, "-I", "-c", OVER_LIMIT, str(PACK / program), children],
                          cwd=tmp_path, capture_output=True, text=True, timeout=60,
                          start_new_session=True)
    ran = json.loads(proc.stdout)
    assert proc.returncode == 0 and ran["code"] is None, (proc.stdout, proc.stderr)
    child = int(ran["out"].split()[0])
    for _ in range(50):
        try:
            os.kill(child, 0)
        except ProcessLookupError:
            break
        time.sleep(0.1)
    else:
        os.kill(child, 9)
        pytest.fail("the program's child outlived its limit")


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
    waited = svc.next_unit(COORD, run["run_id"])
    assert waited["unit"] is None and waited["retry_after_s"] == 60, waited
    assert "ask again in about 60 seconds" in waited["detail"]["text"]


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


def test_a_stop_notice_stops_the_run(world, packs_root, registry):
    svc = service(world, packs_root, registry)
    run = started(svc)
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    world.desk(next=[gap()])
    answer = svc.next_unit(COORD, run["run_id"])
    assert answer["unit"] is None and "Paused for maintenance" in answer["stopped"]
    assert "Paused for maintenance" in svc.ledger.get("Run", run["run_id"])["stopped"]
