"""Actors and steps shared by the service and conformance tests, the ledger
stores the ledger tests run on, and the plugin's hook scripts and ledger
server run as a session runs them."""
import contextlib
import copy
import itertools
import json
import os
import pathlib
import select
import shutil
import signal
import socket
import subprocess
import sys
import time
import urllib.parse

import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client

from arf.cyoda.client import MODEL_VERSION
from arf.cyoda.instance import MODELS
from arf.cyoda.ledger import CyodaLedger
from arf.ledger import Actor, FileLedger

# (C): tests that run a local cyoda-go instance.
needs_cyoda = pytest.mark.skipif(shutil.which("cyoda") is None, reason="cyoda is not on PATH")

# The prefix of the ledger's tool names as Claude Code's hooks see them.
TOOL_PREFIX = "mcp__plugin_arf_ledger__"


def cyoda_audit(client, entity_id):
    """Every audit event cyoda-go holds for the entity, newest first."""
    events, params = [], {"limit": 1000}
    while True:
        answer = client.request("GET", f"/audit/entity/{urllib.parse.quote(entity_id, safe='')}",
                                params=params)
        events.extend(answer["items"])
        pagination = answer.get("pagination") or {}
        if not pagination.get("hasNext"):
            return events
        params["cursor"] = pagination["nextCursor"]


def delete_message(client, message_id):
    """Delete an edge message from cyoda-go."""
    client.request("DELETE", f"/message/{urllib.parse.quote(message_id, safe='')}")


def free_ports(count: int) -> list[int]:
    """Distinct ports that were free on 127.0.0.1 a moment ago."""
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


class TenantPool:
    """Tenants on one running cyoda-go instance, each with its own M2M client,
    models and workflows. A tenant is lent to one test at a time and is
    emptied of entities before each loan."""

    def __init__(self, instance, directory: pathlib.Path) -> None:
        self.instance = instance
        self.directory = directory
        self.free = []
        self.made = 0

    def take(self):
        if self.free:
            client = self.free.pop()
            for model in MODELS:
                client.request("DELETE", f"/entity/{model}/{MODEL_VERSION}")
            return client
        self.made += 1
        tenant = copy.copy(self.instance)
        tenant.tenant = f"test-{self.made}"
        tenant.client_path = self.directory / f"{tenant.tenant}.json"
        tenant._provision_client()
        tenant._import_definitions()
        return tenant.client()


class FileStores:
    """Ledgers kept in files under `root`, one directory per name."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def open(self, name="ledger", clock=time.time):
        return FileLedger(self.root / name, clock=clock)

    def reopen(self, ledger):
        """A new ledger object on the same store."""
        return FileLedger(ledger.root)


class CyodaStores:
    """Ledgers kept in cyoda-go, one tenant per name, taken with `new_tenant`."""

    def __init__(self, new_tenant, root: pathlib.Path) -> None:
        self.new_tenant = new_tenant
        self.root = root
        self.clients = {}

    def open(self, name="ledger", clock=time.time):
        if name not in self.clients:
            self.clients[name] = self.new_tenant()
        return CyodaLedger(self.clients[name], self.root / name / "artifacts", clock=clock)

    def reopen(self, ledger):
        return CyodaLedger(ledger.client, ledger.artifacts_root)


OWNER = Actor("owner", "human_owner")
COORD = Actor("main-session", "coordinator")
W1 = Actor("worker-1", "worker")
W2 = Actor("worker-2", "worker")
R1 = Actor("referee-1", "referee")
R2 = Actor("referee-2", "referee")
R3 = Actor("referee-3", "referee")
CA1 = Actor("author-1", "checker_author")
CA2 = Actor("author-2", "checker_author")
EVERYONE = (OWNER, COORD, W1, R1, CA1)

TOY = "toy-pack"


def decided(what="go ahead"):
    """The owner's decision to `what`, as the coordinator passes it to an owner tool."""
    return {"question": f"Shall I {what}?", "answer": f"Yes, {what}."}


def freeze_toy(svc, target_id, pack=TOY):
    """Freeze the registered pack's own checker file through the ledger, with
    two authors. Its bytes go into the artifact store, where checks run it from."""
    p = svc.pack(pack)
    sha = svc.ledger.put_artifact(p.checker_path.read_bytes())
    for author in (CA1, CA2):
        draft = svc.ledger.create("CheckerDraft", {"target_id": target_id, "sha256": sha,
                                                   "command": p.command}, author)
    return svc.ledger.freeze_checker(target_id, draft, OWNER)


DESK_FIXTURE = pathlib.Path(__file__).resolve().parent / "fixtures" / "desk-pack"


def install_desk(packs_root):
    """Put the desk pack into the project's packs, with a tier of instances of
    its own (`plain`, instance `p1`) and a revision command that reads the file
    `REVISION` of the workspace, and make the workspace directory the pack names,
    holding `REVISION`. Return the workspace."""
    pack = packs_root / "desk-pack"
    shutil.copytree(DESK_FIXTURE, pack)
    manifest = (pack / "pack.toml").read_text()
    manifest = manifest.replace('["git", "-C", "{workspace}", "rev-parse", "HEAD"]',
                                '["cat", "{workspace}/REVISION"]')
    manifest += '\n[tiers.plain]\ninstances = [{ id = "p1", params = { n = 10 } }]\n'
    (pack / "pack.toml").write_text(manifest)
    workspace = packs_root.parent / "workspace" / "desk"
    workspace.mkdir(parents=True)
    (workspace / "REVISION").write_text("r-1\n")
    return workspace


def desk_run(svc, tier="plain"):
    """A run on the desk pack with its checker frozen."""
    return frozen_run(svc, tier=tier, pack="desk-pack")


def desk_workspace(svc):
    """The desk pack's workspace in the service's project."""
    return pathlib.Path(svc.project_dir) / "workspace" / "desk"


def desk_says(svc, **answers):
    """Script the desk pack's stand-in source: for each subcommand, the
    answers its next calls give, in order (see the fixture's desk.py)."""
    (desk_workspace(svc) / "script.json").write_text(json.dumps(answers))


def desk_calls(svc):
    """The calls the stand-in source has had, oldest first."""
    log = desk_workspace(svc) / "calls.jsonl"
    if not log.exists():
        return []
    return [json.loads(line) for line in log.read_text().splitlines()]


def desk_env(svc, command):
    """The names of the environment variables the stand-in source's last
    `command` ran with."""
    return json.loads((desk_workspace(svc) / f"env-{command}.json").read_text())


def desk_beats(svc):
    """The beats the stand-in source has had, oldest first."""
    return [call for call in desk_calls(svc) if call["command"] == "beat"]


def waited(condition, seconds=10.0):
    """Whether `condition()` holds within `seconds`, asked every 10 ms."""
    deadline = time.monotonic() + seconds
    while not condition():
        if time.monotonic() > deadline:
            return False
        time.sleep(0.01)
    return True


def unit(unit_id="u-1", n="10", text=None, lease=True, revision=None, **more):
    """An answer of the stand-in source's `next` that hands out a unit. `lease`
    is True for a lease that ends in 2030, False for none, or the lease itself."""
    if lease is True:
        lease = {"id": f"lease-{unit_id}", "expires_at": "2030-01-01T00:00:00Z"}
    return {"print": {"unit": {
        "id": unit_id, "params": {"n": n} if n is not None else {},
        "text": {"title": f"Unit {unit_id}"} if text is None else text,
        "lease": lease or None,
        "revision": revision, **more}}}


def take(svc, run, unit_id="u-1", n="10", **kwargs):
    """Take a unit for the run from the stand-in source; return the answer."""
    desk_says(svc, next=[unit(unit_id, n, **kwargs)])
    return svc.next_unit(COORD, run["run_id"])


def standing_run(svc, tier="solid"):
    """A run of the desk pack under the owner's standing acceptance, with its
    checker frozen."""
    run = svc.start_run(OWNER, "desk-pack", tier, "autonomous", decided("start the run"),
                        standing_acceptance=True)
    if not run["checker_frozen"]:
        freeze_toy(svc, run["target_id"], "desk-pack")
    return run


def candidate(svc, run, unit_id="u-1", data=b"7", **opened):
    """An attempt on the unit with a candidate submitted."""
    attempt = svc.open_attempt(COORD, run["run_id"], unit_id, "direct", "Prove it.", **opened)
    svc.my_brief(W1, attempt)
    svc.submit_candidate(W1, attempt, data, "the integer", "cat candidate")
    return attempt


def proved(svc, run, unit_id="u-1", data=b"7", **answers):
    """Take the unit, prove it and request the check; the attempt and the
    check's answer. `answers` script the stand-in source's other commands
    (see `desk_says`)."""
    desk_says(svc, next=[unit(unit_id)], **answers)
    svc.next_unit(COORD, run["run_id"])
    attempt = candidate(svc, run, unit_id, data)
    return attempt, svc.request_check(COORD, attempt)


def timing_out(monkeypatch, step, times=None):
    """Make `command.run` answer, for the pack command whose arguments name
    `step` (`next`, `beat`, `publish`), as it answers a command that ran past
    its limit, without running it: for the first `times` such runs, or every
    one. Other commands run. Return the limits those runs were given."""
    from arf import command
    real = command.run
    limits = []

    def run(argv, cwd, env_names=(), timeout=120):
        if step not in argv or (times is not None and len(limits) >= times):
            return real(argv, cwd, env_names, timeout)
        limits.append(timeout)
        return command.Outcome(None, None, "", f"{argv[0]!r} timed out after {timeout:g}s")
    monkeypatch.setattr(command, "run", run)
    return limits


def publishes(svc):
    """The publish steps the stand-in source has run, oldest first."""
    return [call for call in desk_calls(svc) if call["command"] == "publish"]


def reregister(svc, packs_root, pack=TOY):
    """Register the project's edited pack as the service's current copy."""
    return svc.packs.register(packs_root / pack)


def frozen_checker_file(svc, run):
    """The scoring checker file in the artifact store that the run's checks execute."""
    return svc.ledger.artifact_path(svc.ledger.get("Target", run["target_id"])["checker_hash"])


def frozen_run(svc, tier="smoke", mode="autonomous", pack=TOY):
    run = svc.start_run(OWNER, pack, tier, mode, decided("start the run"))
    if not run["checker_frozen"]:
        freeze_toy(svc, run["target_id"], pack)
    return run


def claimed(svc, run, instance="i1", worker=W1, **kwargs):
    attempt = svc.open_attempt(COORD, run["run_id"], instance, "direct", "Try small numbers.",
                               **kwargs)
    svc.my_brief(worker, attempt)
    return attempt


def submitted(svc, run, data=b"7", instance="i1", worker=W1, **kwargs):
    attempt = claimed(svc, run, instance, worker, **kwargs)
    svc.submit_candidate(worker, attempt, data, "the integer in the file", "cat candidate")
    return attempt


def state(svc, attempt):
    return svc.ledger.get("Attempt", attempt)["state"]


def checkrun_unmet(svc, attempt):
    """Record a failed check through the ledger, as the service does, and reopen."""
    from arf.service import SERVICE
    led = svc.ledger
    att = led.get("Attempt", attempt)
    run = led.get("Run", att["run_id"])
    target = led.get("Target", att["target_id"])
    (art,) = led.query("Artifact", attempt_id=attempt, attempt_revision=att["revision"],
                       kind="candidate")
    if att["state"] == "candidate":
        led.transition(attempt, "in_review", {}, SERVICE)
    led.create("CheckRun", {
        "attempt_id": attempt, "attempt_revision": att["revision"],
        "candidate_sha256": art["sha256"], "target_version": att["target_version"],
        "checker_hash": target["checker_hash"], "baseline_rev": run["baseline_rev"],
        "fixture_rev": run["fixture_rev"], "command": ["checker"], "exit_code": 1,
        "verdict": "unmet", "scope": "test", "environment_digest": "env"}, SERVICE)
    led.transition(attempt, "open", {}, SERVICE)


TOY_COMMAND = ["python3", "{checker}", "--beat", "{beat}", "--floor", "{floor}",
               "--candidate", "{candidate}"]


def toy_checker(svc, variant="good"):
    """The toy checker's source: `good`, `wrong` (fails fixture T02) or `subtle`
    (passes every fixture, wrong when the candidate is 11)."""
    source = svc.pack(TOY).checker_path.read_text(encoding="utf-8")
    if variant == "wrong":
        return source.replace("if n >= opts.beat:", "if n > opts.beat:").encode()
    if variant == "subtle":
        return source.replace("if n >= opts.beat:", "if n >= opts.beat and n != 11:").encode()
    return (source + "# an independent copy\n" if variant == "copy" else source).encode()


W3 = Actor("worker-3", "worker")


def author_and_freeze(svc, run):
    """Freeze the run's checker through the service, unless an earlier run on
    the same target has."""
    if run["checker_frozen"]:
        return
    target = run["target_id"]
    assert svc.target_spec(CA1, target)["statement"]
    a = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    b = svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    assert a["self_test"]["failed"] == b["self_test"]["failed"] == []
    report = svc.compare_checkers(COORD, target)
    assert len(report["drafts"]) == 2 and report["disagreements"] == []
    svc.freeze_checker(OWNER, target, a["draft_id"], decided("freeze draft A"))


def work(svc, run, instance, worker, data):
    attempt = svc.open_attempt(COORD, run["run_id"], instance, f"route of {worker.id}", "brief")
    svc.my_brief(worker, attempt)
    svc.self_check(worker, attempt, data)
    svc.submit_candidate(worker, attempt, data, "the integer in the file", "cat candidate")
    return attempt


def toy_run(svc):
    """A whole run on the toy pack through the service: two attempts on one
    instance, one revised by a second worker after an unmet check, both
    accepted, and the run ended. Return the run's ID."""
    run = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start the run"),
                        budget={"tokens": 1000})
    assert run["checker_frozen"] is False
    svc.log_message(run["run_id"], "owner", "main-session", b"Find a small integer.")
    author_and_freeze(svc, run)

    first = work(svc, run, "i1", W1, b"7")
    assert svc.request_check(COORD, first)["state"] == "verified"

    second = work(svc, run, "i1", W2, b"12")
    assert svc.request_check(COORD, second)["verdict"] == "unmet"
    svc.my_brief(W3, second)  # the claim was released; a second worker revises
    assert svc.submit_candidate(W3, second, b"6", "revised", "cat candidate")["revision"] == 2
    assert svc.request_check(COORD, second)["state"] == "verified"

    svc.set_mode(OWNER, run["run_id"], "autonomous", decided("work on alone"))
    for attempt in (first, second):
        assert svc.accept_result(OWNER, attempt, decided("accept it"))["state"] == "accepted"
    svc.record_usage(run["run_id"], "worker-1", "worker", {"input": 10, "output": 2}, 1.0, first)

    view = svc.run_state(COORD, run["run_id"])
    assert view["best"] == {"i1": {"attempt_id": second, "score": 6}}
    assert [a["state"] for a in view["attempts"]] == ["accepted", "accepted"]
    assert svc.ledger.get("Attempt", second, 1)["author"] == "worker-2"
    assert svc.ledger.get("Attempt", second, 2)["author"] == "worker-3"
    ended = svc.end_run(OWNER, run["run_id"], decided("end the run"))
    assert ended["final_score"] == 6
    return run["run_id"]


def review_run(svc, pack="toy-pack"):
    """A run on the toy pack's review tier: one attempt refuted by a defect
    the service reproduces, another verified after two passing reviews and
    accepted. The run is left open. Return the run's ID."""
    run = svc.start_run(OWNER, pack, "review", "autonomous", decided("start the run"))
    author_and_freeze(svc, run)

    flawed = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, flawed, ["assumptions", "arithmetic"])
    assert svc.request_check(COORD, flawed)["state"] == "in_review"
    svc.my_assignment(R1, flawed)
    svc.submit_review(R1, flawed, "pass", b"the assumptions hold")
    svc.my_assignment(R2, flawed)
    assert svc.file_defect(R2, flawed, "the integer is the trace", b"7")["reproduced"] is True
    svc.submit_review(R2, flawed, "fail")
    assert svc.close_attempt(COORD, flawed, "refuted", {}) == "refuted"

    sound = work(svc, run, "r1", W2, b"6")
    svc.assign_review(COORD, sound, ["assumptions", "arithmetic"])
    for referee in (R1, R2):
        svc.my_assignment(referee, sound)
        svc.submit_review(referee, sound, "pass")
    assert state(svc, sound) == "in_review"
    assert svc.request_check(COORD, sound)["state"] == "verified"
    assert svc.accept_result(OWNER, sound, decided("accept it"))["state"] == "accepted"

    assert svc.run_state(COORD, run["run_id"])["best"] == {
        "r1": {"attempt_id": sound, "score": 6}}
    return run["run_id"]


# A branch target's definition: an even integer at or above the floor and
# below the number to beat, checked under the toy pack's command.
EVEN = "An even integer below ten."
EVEN_TOML = """claim_format = "A text file holding one even integer."

[checker]
command = ["python3", "{checker}", "--beat", "{beat}", "--floor", "{floor}", "--candidate", "{candidate}"]
score_field = "score"

[checker.exit_codes]
0 = "accepted"
1 = "unmet"
3 = "malformed"
"""
EVEN_CASES = {"E01": ("An even integer", "8", 0, '{"score": 8}'),
              "E02": ("An odd integer", "7", 1, "{}"),
              "E03": ("Not an integer", "eight", 3, "{}")}
EVEN_CHECKER = b"""import argparse, json, re, sys
parser = argparse.ArgumentParser()
parser.add_argument("--beat", type=int, required=True)
parser.add_argument("--floor", type=int, required=True)
parser.add_argument("--candidate", required=True)
opts = parser.parse_args()
raw = open(opts.candidate, "rb").read()
if not re.fullmatch(rb"-?[0-9]+\\n?", raw):
    print(json.dumps({"verdict": "malformed"}))
    sys.exit(3)
n = int(raw)
even = n % 2 == 0 and opts.floor <= n < opts.beat
print(json.dumps({"verdict": "even" if even else "unmet", "score": n}))
sys.exit(0 if even else 1)
"""


def branch_definition(root, toml=EVEN_TOML, cases=EVEN_CASES):
    """Write a branch definition into the directory `root` and return it."""
    root = pathlib.Path(root)
    root.mkdir(parents=True, exist_ok=True)
    if toml is not None:
        (root / "branch.toml").write_text(toml)
    for name, (description, candidate, exit_code, expected) in cases.items():
        case = root / "fixtures" / name
        case.mkdir(parents=True)
        (case / "case.toml").write_text(
            f'description = "{description}"\n'
            'args = ["--beat", "10", "--floor", "0", "--candidate", "{dir}/candidate.txt"]\n'
            f"expected_exit = {exit_code}\n")
        (case / "candidate.txt").write_text(candidate)
        (case / "expected.json").write_text(expected)
    return root


def open_branch(svc, run, statement=EVEN, name="even"):
    """Open a branch target whose definition is written into the project's
    `branches/<name>`, named by its path relative to the project."""
    branch_definition(svc.project_dir / "branches" / name)
    return svc.open_branch_target(COORD, run["run_id"], statement, "special_case",
                                  "Parity may make the search easier.", f"branches/{name}")


def even_drafts(svc, target):
    """Two drafts by distinct authors that implement the even-integer branch."""
    a = svc.submit_checker(CA1, target, EVEN_CHECKER, TOY_COMMAND)
    b = svc.submit_checker(CA2, target, EVEN_CHECKER + b"# an independent copy\n", TOY_COMMAND)
    return a, b


HELD_CHECKER = b"""import argparse, json, pathlib, re, sys
parser = argparse.ArgumentParser()
parser.add_argument("--beat", type=int, required=True)
parser.add_argument("--floor", type=int, required=True)
parser.add_argument("--heldout", required=True)
parser.add_argument("--candidate", required=True)
opts = parser.parse_args()
raw = open(opts.candidate, "rb").read()
if not re.fullmatch(rb"-?[0-9]+\\n?", raw):
    print(json.dumps({"verdict": "malformed"}))
    sys.exit(3)
n = int(raw)
limit = int((pathlib.Path(opts.heldout) / "limit.txt").read_text())
print(json.dumps({"score": n}))
sys.exit(0 if opts.floor <= n < min(opts.beat, limit) else 1)
"""


def held_pack(packs_root, heldout):
    """A copy of the toy pack whose checker also reads held-out data, kept in
    `heldout` outside the pack."""
    pack = packs_root / "held-pack"
    shutil.copytree(packs_root / "toy-pack", pack)
    manifest = (pack / "pack.toml").read_text()
    manifest = manifest.replace('name = "toy-pack"', 'name = "held-pack"').replace(
        '"--floor", "{floor}",', '"--floor", "{floor}", "--heldout", "{heldout}",')
    (pack / "pack.toml").write_text(manifest + f'\n[heldout]\npath = "{heldout}"\n')
    (pack / "checker.py").write_bytes(HELD_CHECKER)
    heldout.mkdir()
    (heldout / "limit.txt").write_text("9\n")


class Clock:
    """A clock a test moves by hand: `now` is the time it gives."""

    def __init__(self, now=1_800_000_000.0):
        self.now = now

    def __call__(self):
        return self.now


def path_without_cyoda(directory) -> str:
    """A PATH on which `python3` is found (the toy checker's command runs it)
    and `cyoda` is not, with its one directory of its own under `directory`."""
    bin_dir = pathlib.Path(directory) / "bin-without-cyoda"
    bin_dir.mkdir(parents=True, exist_ok=True)
    python = bin_dir / "python3"
    if not python.exists():
        python.symlink_to(sys.executable)
    return os.pathsep.join([str(bin_dir), "/usr/bin", "/bin"])


# The stamps the plugin's PreToolUse hook writes into a ledger call's input:
# the Claude Code session, and the subagent, if a subagent calls.
SESSION = "session-1"
MAIN = {"session_id": SESSION, "agent_id": None, "agent_type": None}


def stamp(agent_type, agent_id, session_id=SESSION):
    """The stamp of a subagent's call."""
    return {"session_id": session_id, "agent_id": agent_id, "agent_type": agent_type}


class LedgerCalls:
    """Calls to an `arf-mcp` server, stamped as the hook stamps them: `actor`
    is the `_actor` stamp, or None for a call the hook did not stamp."""

    def __init__(self, session: ClientSession) -> None:
        self.session = session

    async def call(self, tool, actor=MAIN, **args):
        if actor is not None:
            args["_actor"] = actor
        return await self.session.call_tool(tool, args)

    async def ok(self, tool, actor=MAIN, **args):
        """The tool's result, decoded from its JSON text."""
        result = await self.call(tool, actor, **args)
        text = result.content[0].text
        assert not result.is_error, text
        return json.loads(text)

    async def refused(self, tool, actor=MAIN, **args) -> str:
        """The text of the tool error the call gets."""
        result = await self.call(tool, actor, **args)
        assert result.is_error, result.content
        return result.content[0].text


@contextlib.asynccontextmanager
async def arf_mcp(project, path):
    """An `arf-mcp` server on `project`, run as a subprocess with `path` as
    its PATH and talked to over stdio. Leaving the block closes its input and
    waits for it to exit."""
    params = StdioServerParameters(command=sys.executable, args=["-m", "arf.mcp_server"],
                                   env={"CLAUDE_PROJECT_DIR": str(project), "PATH": path})
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            yield LedgerCalls(session)


# The plugin's hook scripts, run as Claude Code runs them.
HOOKS = pathlib.Path(__file__).resolve().parents[2] / "hooks"


def run_hook(script, payload, project=None, raw=None, **extra_env):
    """The completed process of `hooks/<script>` given `payload` (or the raw
    text `raw`) on standard input; `project` becomes CLAUDE_PROJECT_DIR."""
    env = {k: v for k, v in os.environ.items() if k != "CLAUDE_PROJECT_DIR"}
    if project is not None:
        env["CLAUDE_PROJECT_DIR"] = str(project)
    env.update(extra_env)
    text = raw if raw is not None else json.dumps(payload, ensure_ascii=False)
    return subprocess.run([sys.executable, str(HOOKS / script)], env=env, capture_output=True,
                          input=text.encode("utf-8"))


def append_to_inbox(project_root, record):
    """Append `record` to the project's inbox as a hook appends it: one JSON
    line, in the format `arf.inbox` defines."""
    with (pathlib.Path(project_root) / ".arf" / "inbox.jsonl").open("ab") as f:
        f.write((json.dumps(record) + "\n").encode("utf-8"))


class StdioServer:
    """An `arf-mcp` process on `project`, with `path` as its PATH and `env`
    added to its environment, driven by hand over its standard input and
    output so that a test can end it as a session might: `stop` closes its
    input and waits, `kill` sends SIGKILL. Leaving a `with` block stops a
    server still running."""

    def __init__(self, project, path, timeout=120.0, **env):
        environment = {"CLAUDE_PROJECT_DIR": str(project), "PATH": path, **env}
        if "HOME" in os.environ:
            environment.setdefault("HOME", os.environ["HOME"])
        self.timeout = timeout
        self.ids = itertools.count(1)
        self.process = subprocess.Popen([sys.executable, "-m", "arf.mcp_server"],
                                        env=environment, stdin=subprocess.PIPE,
                                        stdout=subprocess.PIPE)
        try:
            self.request("initialize", {"protocolVersion": "2025-06-18", "capabilities": {},
                                        "clientInfo": {"name": "test", "version": "0"}})
            self.notify("notifications/initialized")
        except BaseException:
            self.kill()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        if self.process.poll() is None:
            self.stop()

    def _send(self, message):
        self.process.stdin.write(json.dumps({"jsonrpc": "2.0", **message}).encode() + b"\n")
        self.process.stdin.flush()

    def notify(self, method, params=None):
        self._send({"method": method, **({"params": params} if params is not None else {})})

    def request(self, method, params):
        """The result of a request, passing over anything else the server sends."""
        number = next(self.ids)
        self._send({"id": number, "method": method, "params": params})
        while True:
            ready, _, _ = select.select([self.process.stdout], [], [], self.timeout)
            assert ready, f"arf-mcp sent no reply to {method} in {self.timeout} s"
            line = self.process.stdout.readline()
            assert line, f"arf-mcp ended before it replied to {method}"
            reply = json.loads(line)
            if reply.get("id") == number:
                assert "error" not in reply, reply
                return reply["result"]

    def call_tool(self, name, arguments):
        """Whether the call is a tool error, and the tool's text."""
        result = self.request("tools/call", {"name": name, "arguments": arguments})
        return bool(result.get("isError")), result["content"][0]["text"]

    def stop(self):
        """Close the server's input, as a session that ends does, and wait for it to exit."""
        self.process.stdin.close()
        try:
            return self.process.wait(timeout=self.timeout)
        finally:
            self.kill()

    def kill(self):
        """End the server at once, as a session that is killed does."""
        if self.process.poll() is None:
            self.process.send_signal(signal.SIGKILL)
        self.process.wait()
        for stream in (self.process.stdin, self.process.stdout):
            stream.close()


def add_pack(svc, packs_root, name="other-pack"):
    """Register a renamed copy of the toy pack as a second pack."""
    pack = packs_root / name
    shutil.copytree(packs_root / TOY, pack)
    manifest = pack / "pack.toml"
    manifest.write_text(manifest.read_text().replace('name = "toy-pack"', f'name = "{name}"'))
    reregister(svc, packs_root, name)


OTHER = "other-pack"


def end(svc, run_id):
    svc.end_run(OWNER, run_id, decided("end the run"))


def two_packs(svc):
    """Interleaved work on two packs in the project at `svc.project_dir`: the
    toy pack's runs ended, the other pack's review run left open. Return the
    other pack's open run's ID."""
    add_pack(svc, svc.project_dir / "packs", OTHER)
    toy_run(svc)
    toy_review = review_run(svc)
    other = review_run(svc, OTHER)
    end(svc, toy_review)
    toy = frozen_run(svc)
    submitted(svc, frozen_run(svc, pack=OTHER), b"7", worker=W1)
    submitted(svc, toy, b"8", instance="i3")
    end(svc, toy["run_id"])
    return other
