"""Actors and steps shared by the service and conformance tests, and the
ledger stores the ledger tests run on."""
import copy
import os
import pathlib
import shutil
import socket
import sys

import pytest

from arf import config, identity, sandbox
from arf.cyoda.client import MODEL_VERSION
from arf.cyoda.instance import MODELS, CyodaInstance
from arf.cyoda.ledger import CyodaLedger, LedgerHalted
from arf.ledger import Actor, FileLedger

def _python_directories() -> list[str]:
    """The directory of the interpreter the tests run under, and of the file
    it links to: both hold a real `python3`."""
    found = []
    for program in (sys.executable, os.path.realpath(sys.executable)):
        directory = os.path.dirname(os.path.abspath(program))
        if directory not in found:
            found.append(directory)
    return found


# The directories the tests' servers and services find programs on: where a
# real `python3` is, ahead of the system directories.
PYTHON_DIRECTORIES = _python_directories()
EXEC_PATH = PYTHON_DIRECTORIES + [d for d in sandbox.DEFAULT_EXEC_PATH
                                  if d not in PYTHON_DIRECTORIES]

# The executable of a stand-in session: stand-ins run under the tests'
# interpreter, whose process image the operating system names. The file
# itself is named, not its directory, which may be /usr/bin and hold every
# other program a test starts.
SESSION_EXECUTABLE = [os.path.realpath(identity.process_info(os.getpid()).path)]


def server_config(data_dir, *values, **named) -> config.Config:
    """A configuration for a server the tests start: `config.Config` with the
    tests' program directories, and the tests' interpreter as the session's
    executable."""
    return config.Config(data_dir, *values, **{
        "exec_path": list(EXEC_PATH), "session_executable": list(SESSION_EXECUTABLE), **named})


# (C): tests that run a local cyoda-go instance.
needs_cyoda = pytest.mark.skipif(shutil.which("cyoda") is None, reason="cyoda is not on PATH")


def path_without_cyoda() -> str:
    """PATH without the directories that hold a `cyoda`."""
    return os.pathsep.join(d for d in os.environ.get("PATH", "").split(os.pathsep)
                           if d and not os.path.exists(os.path.join(d, "cyoda")))


def stop_recorded_cyoda(data_dir) -> int | None:
    """Stop the Cyoda instance recorded in `data_dir`, if its process still
    runs; return its PID, or None when none ran."""
    instance = CyodaInstance(data_dir)
    record = instance._recorded()
    if record is None:
        return None
    instance._stop_recorded(record)
    return record["pid"]


class HaltingLedger(FileLedger):
    """A file ledger that halts at its next write, as a Cyoda ledger does when
    it cannot settle an event's fate."""

    REASON = "event 9 may or may not be in the event log. The ledger takes no writes " \
             "until it is reopened"
    halted = None

    def _append_event(self, event):
        self.halted = self.REASON
        raise LedgerHalted(self.REASON)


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
        client = tenant.client()
        # The tenant is a copy of the instance made now; the instance itself
        # knows its process, also after a test restarts it.
        client._serving = self.instance.serving
        return client


class FileStores:
    """Ledgers kept in files under `root`, one directory per name."""

    def __init__(self, root: pathlib.Path) -> None:
        self.root = root

    def open(self, name="ledger"):
        return FileLedger(self.root / name)

    def reopen(self, ledger):
        """A new ledger object on the same store."""
        return FileLedger(ledger.root)


class CyodaStores:
    """Ledgers kept in cyoda-go, one tenant per name, taken with `new_tenant`."""

    def __init__(self, new_tenant, root: pathlib.Path) -> None:
        self.new_tenant = new_tenant
        self.root = root
        self.clients = {}

    def open(self, name="ledger"):
        if name not in self.clients:
            self.clients[name] = self.new_tenant()
        return CyodaLedger(self.clients[name], self.root / name / "artifacts")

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


def freeze_toy(svc, target_id, pack=TOY):
    """Freeze the registered pack's own checker file through the ledger, with
    two authors. Its bytes go into the artifact store, where checks run it from."""
    p = svc.pack(pack)
    sha = svc.ledger.put_artifact(p.checker_path.read_bytes())
    for author in (CA1, CA2):
        draft = svc.ledger.create("CheckerDraft", {"target_id": target_id, "sha256": sha,
                                                   "command": p.command}, author)
    return svc.ledger.freeze_checker(target_id, draft, OWNER)


def reregister(svc, packs_root, pack=TOY):
    """Register the project's edited pack as the server's current copy."""
    return svc.packs.register(packs_root / pack, accept_changes=True)


def frozen_checker_file(svc, run):
    """The scoring checker file in the artifact store that the run's checks execute."""
    return svc.ledger.artifact_path(svc.ledger.get("Target", run["target_id"])["checker_hash"])


def frozen_run(svc, tier="smoke", mode="autonomous", pack=TOY):
    run = svc.start_run(OWNER, pack, tier, mode)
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
    target = run["target_id"]
    assert svc.target_spec(CA1, target)["statement"]
    a = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    b = svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    assert a["self_test"]["failed"] == b["self_test"]["failed"] == []
    report = svc.compare_checkers(COORD, target)
    assert len(report["drafts"]) == 2 and report["disagreements"] == []
    svc.freeze_checker(OWNER, target, a["draft_id"])


def work(svc, run, instance, worker, data):
    attempt = svc.open_attempt(COORD, run["run_id"], instance, f"route of {worker.id}", "brief")
    svc.my_brief(worker, attempt)
    svc.self_check(worker, attempt, data)
    svc.submit_candidate(worker, attempt, data, "the integer in the file", "cat candidate")
    return attempt


def toy_run(svc):
    """A whole run on the toy pack through the service: two attempts on one
    instance, one revised by a second worker after an unmet check, both
    accepted."""
    run = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", budget={"tokens": 1000})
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

    svc.set_mode(OWNER, run["run_id"], "autonomous")
    for attempt in (first, second):
        assert svc.accept_result(OWNER, attempt) == "accepted"
    svc.record_usage(run["run_id"], "worker-1", "worker", {"input": 10, "output": 2}, 1.0, first)

    view = svc.run_state(COORD, run["run_id"])
    assert view["best"] == {"i1": {"attempt_id": second, "score": 6}}
    assert [a["state"] for a in view["attempts"]] == ["accepted", "accepted"]
    assert svc.ledger.get("Attempt", second, 1)["author"] == "worker-2"
    assert svc.ledger.get("Attempt", second, 2)["author"] == "worker-3"


def review_run(svc):
    """A run on the toy pack's review tier: one attempt refuted by a defect
    the service reproduces, another verified after two passing reviews."""
    run = svc.start_run(OWNER, "toy-pack", "review", "autonomous")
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
    assert svc.accept_result(OWNER, sound) == "accepted"

    assert svc.run_state(COORD, run["run_id"])["best"] == {
        "r1": {"attempt_id": sound, "score": 6}}
