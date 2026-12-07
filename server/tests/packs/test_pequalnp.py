"""The pequalnp pack (packs/pequalnp): its driver of the site's client
(desk.py), its checker, and a run of it through the service.

No test here runs a real Lean: the checker runs against a stand-in Lake
(packs/pequalnp/fixtures/standin/lake) that answers from marker words in the
candidate, so these tests show which questions the checker asks and how it
maps the answers, not that Lean gives those answers; what a real Lean was
seen to answer is recorded in packs/pequalnp/SPEC.md, "The checker", step 7.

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
makes a network request.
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

    def build(self, bulk: int = 0) -> "World":
        """Make the world; the proofs repository holds `bulk` more tracked
        files, small ones, in lean/PEqualNP/Bulk/."""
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
        (self.seed / "lean" / "lake-manifest.json").write_text('{"version": "1.1.0", "packages": []}\n')
        (self.seed / "README.md").write_text("pequalnp proofs\n")
        outside = self.seed / "lean" / "PEqualNP" / "Outside"
        outside.mkdir(parents=True)
        (outside / "L_meta_0.lean").write_text("import Mathlib\n")
        if bulk:
            (self.seed / "lean" / "PEqualNP" / "Bulk").mkdir()
        for i in range(bulk):
            (self.seed / "lean" / "PEqualNP" / "Bulk" / f"B_{i}.lean").write_text("import Mathlib\n")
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


BULK = 3000


@pytest.fixture(scope="module")
def big_world(tmp_path_factory):
    """A world whose clone tracks more than BULK files, made once for the
    module and used by one test."""
    return World(tmp_path_factory.mktemp("big")).build(bulk=BULK)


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


# ---- the pack ----------------------------------------------------------------
def test_the_pack_validates():
    pack = load_pack(PACK)
    assert hashlib.sha256(pack.checker_path.read_bytes()).hexdigest() == pack.checker_sha256
    assert len(pack.checker_authors) >= 2
    assert pack.tiers() == ["any", "warmup", "solid", "hard", "open"]
    assert all(pack.sourced(t) and pack.source_params(t) == {"level": t} for t in pack.tiers()[1:])
    assert pack.source_params("any") == {"level": "solid,hard,warmup"}
    assert pack.standing_acceptance and pack.publish is not None
    assert pack.workspace.path == "workspace/pequalnp-proofs"
    assert pack.source.reasons[-1] == "other"
    assert pack.score_field == "proved"
    assert {pack.verdict_for(c) for c in (0, 1, 3, 5)} == {"accepted", "unmet", "malformed",
                                                         "error"}
    assert set(pack.source.params) >= {"file", "module", "statement_sha256", "imports", "level",
                                       "kind", "points", "commit", "unit_id"}
    assert "HOME" in pack.source.env and "HOME" in pack.publish.env and "HOME" in pack.check_env
    assert "GH_TOKEN" in pack.source.env and "GH_TOKEN" in pack.publish.env


# ---- precondition ------------------------------------------------------------
def test_the_precondition_refuses_a_token_without_the_workflow_scope(world):
    code, answer = desk(world, "precondition")
    assert code == 0 and answer["ok"] is True, answer
    (world.home / ".config" / "gh" / "scopes").write_text("gist, read:org, repo")
    code, answer = desk(world, "precondition")
    assert code == 1 and any("not workflow" in p for p in answer["problems"]), answer


# ---- next --------------------------------------------------------------------
def test_any_asks_each_level_in_turn_and_takes_the_first_unit(world):
    world.desk(next=[{"status": 200, "body": {"gap": None, "retry_after_s": 90}}, gap(level="hard")])
    code, answer = desk(world, "next", "--level", "solid,hard,warmup")
    assert code == 0 and answer["unit"]["params"]["level"] == "hard", answer
    asked = [c["query"]["level"] for c in world.script_calls("next")]
    assert asked == ["solid", "hard"]


def test_next_takes_nothing_when_the_pinned_packages_are_not_installed(world):
    world.commit_upstream("move Mathlib", {"lean/lake-manifest.json": json.dumps({
        "version": "1.1.0", "packages": [{"name": "mathlib", "type": "git", "rev": "f" * 40}]})})
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 1 and "mathlib" in answer["problem"] and "tools/pnp.sh setup" in answer["problem"]
    assert world.script_calls("next") == []


def test_a_stop_notice_answers_stop_naming_it(world):
    world.commit_upstream("stop", {"STOP": "Paused for maintenance\n"})
    world.desk(next=[gap()])
    code, answer = desk(world, "next", "--level", "solid")
    assert code == 0 and answer["unit"] is None, answer
    assert answer["stop"].startswith("STOPPED") and "Paused for maintenance" in answer["stop"]
    assert not (world.ws / ".pnp" / f"{UNIT}.json").exists()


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


def test_publish_again_finds_the_open_pull_request(world):
    take(world)
    assert publish(world, proof())[1]["reference"] == PULL_1
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] == PULL_1
    assert len(world.prs()) == 1
    creates = [c for c in world.calls("gh-calls.jsonl") if c["argv"][:2] == ["pr", "create"]]
    assert len(creates) == 1
    assert len(world.script_calls("submit")) == 1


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


def test_a_push_refused_for_the_workflow_scope_names_the_fix(world):
    take(world)
    (world.control / "push-refused").write_text("")
    code, answer = publish(world, proof())
    assert code == 1 and answer["reference"] is None, answer
    assert "workflow scope" in answer["detail"] and "Sync fork" in answer["detail"], answer
    assert world.prs() == [] and world.git("rev-parse", "--abbrev-ref", "HEAD") == "main"


def test_a_unit_no_longer_open_is_settled(world):
    take(world)
    world.desk(step=[{"status": 200, "body": {"state": "withdrawn", "say": "stood down"}}])
    code, answer = publish(world, proof())
    assert code == 0 and answer["reference"] is None and "no longer open" in answer["settled"]
    assert world.status() == []


# ---- checker -----------------------------------------------------------------


def test_a_theorem_with_another_statement_is_malformed(world):
    unit = take(world)
    code, answer = check(world, unit, proof(statement="∀ n : ℕ, 0 + n = n"))
    assert code == 3 and answer["verdict"] == "malformed"
    code, answer = check(world, unit, proof(module="PEqualNP.Outside.L_meta_99"))
    assert code == 3 and answer["verdict"] == "malformed"
    two = proof() + f"\ntheorem {MODULE} : ({STATEMENT}) := fun n => Nat.add_zero n\n"
    code, answer = check(world, unit, two)  # a build that refuses a second declaration
    assert code == 1 and answer["verdict"] == "unmet", answer


def git_subcommand(argv):
    i = 0
    while i < len(argv) and argv[i].startswith("-"):
        i += 2 if argv[i] in ("-C", "-c", "--git-dir", "--work-tree") else 1
    return argv[i] if i < len(argv) else None


def test_no_command_works_file_by_file_over_the_clone(big_world):
    """In a clone of thousands of tracked files, taking a unit, checking it
    and publishing it run no git once per file and never hash the tree's
    files: each walks the tree only through a few `git status` (the clone of
    the proofs repository holds over 100,000 files)."""
    w = big_world
    assert w.git("ls-files").count("\n") > BULK
    log = w.control / "git-calls.jsonl"

    def calls():
        made = [json.loads(l)["argv"] for l in log.read_text().splitlines()]
        log.write_text("")
        return made

    calls()
    unit = take(w)
    taken = calls()
    code, answer = check(w, unit, proof())
    assert code == 0, answer
    checked = calls()
    code, answer = publish(w, proof())
    assert code == 0 and answer["reference"] == PULL_1, answer
    published = calls()
    for made in (taken, checked, published):
        commands = [git_subcommand(argv) for argv in made]
        assert "hash-object" not in commands and "ls-files" not in commands, commands
        assert commands.count("status") <= 3 and len(commands) < 100, commands


# ---- limits ------------------------------------------------------------------
def test_inner_limits_add_up_to_less_than_each_commands_limit():
    manifest = tomllib.loads((PACK / "pack.toml").read_text())
    loader = importlib.machinery.SourceFileLoader("pequalnp_checker", str(PACK / "checker"))
    c = importlib.util.module_from_spec(importlib.util.spec_from_loader("pequalnp_checker", loader))
    loader.exec_module(c)
    spec = importlib.util.spec_from_file_location("pequalnp_desk", PACK / "desk.py")
    driver = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(driver)
    checker_sum = (c.GIT_S * c.GIT_CALLS + c.PROBE_S + c.TIDY_S + c.BUILD_MAX_S + c.CHECK_MARGIN_S
                   + 2 * c.LEAN_S)
    assert checker_sum == c.WORST_S < manifest["checker"]["timeout_s"]
    d = driver
    publish_sum = (d.FETCH_S + d.BUILD_MAX_S + d.CHECK_MARGIN_S + d.SUBMIT_S + 3 * d.GH_S
                   + d.GIT_CALLS_PUBLISH * d.GIT_S + d.GIT_TREE_CALLS_PUBLISH * d.GIT_TREE_S)
    assert d.RESERVE_S > 0  # kept for bringing the workspace back to main
    assert publish_sum + d.RESERVE_S <= d.BUDGET_S["publish"] < manifest["publish"]["timeout_s"]
    levels = 3  # the most a tier asks at (any)
    next_sum = (d.FETCH_S + d.PROBE_S + levels * d.NEXT_S + (levels - 1) * d.PAUSE_S + d.RELEASE_S
                + d.GIT_CALLS_NEXT * d.GIT_S + d.GIT_TREE_CALLS_NEXT * d.GIT_TREE_S)
    assert next_sum + d.RESERVE_S <= d.BUDGET_S["next"] < manifest["source"]["timeout_s"]
    beat_sum = d.BEAT_S + 2 * (d.PAUSE_S + d.READ_TIMEOUT_S)
    assert beat_sum <= d.BUDGET_S["beat"] < manifest["source"]["timeout_s"]
    assert d.RELEASE_S + d.GIT_S + d.GIT_TREE_S <= d.BUDGET_S["release"] < manifest["source"]["timeout_s"]
    assert d.BUDGET_S["precondition"] < 120  # the service's limit on a precondition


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


