"""Actors and steps shared by the service and conformance tests."""
import shutil
import socket

import pytest

from arf.ledger import Actor

# (C): tests that run a local cyoda-go instance.
needs_cyoda = pytest.mark.skipif(shutil.which("cyoda") is None, reason="cyoda is not on PATH")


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
