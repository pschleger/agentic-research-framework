"""Whole runs on the toy pack, driven through the service only, then replayed
from the export into a fresh ledger under the same guards."""
from arf.ledger import Actor, FileLedger
from arf.ledger.interface import KINDS

from helpers import (CA1, CA2, COORD, OWNER, R1, R2, TOY_COMMAND, W1, W2, state, toy_checker)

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


def assert_replays(svc, tmp_path):
    export = svc.ledger.export()
    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(export)
    for kind in KINDS:
        assert fresh.query(kind) == svc.ledger.query(kind), kind
    assert fresh.export() == export
    reopened = FileLedger(svc.ledger.root)  # and from the file on disk
    for kind in KINDS:
        assert reopened.query(kind) == svc.ledger.query(kind), kind


def test_toy_run_replays(svc, tmp_path):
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
    assert_replays(svc, tmp_path)


def test_review_run_replays(svc, tmp_path):
    run = svc.start_run(OWNER, "toy-pack", "review", "autonomous")
    author_and_freeze(svc, run)

    # One attempt is refuted by a defect the service reproduces.
    flawed = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, flawed, ["assumptions", "arithmetic"])
    assert svc.request_check(COORD, flawed)["state"] == "in_review"
    svc.my_assignment(R1, flawed)
    svc.submit_review(R1, flawed, "pass", b"the assumptions hold")
    svc.my_assignment(R2, flawed)
    assert svc.file_defect(R2, flawed, "the integer is the trace", b"7")["reproduced"] is True
    svc.submit_review(R2, flawed, "fail")
    assert svc.close_attempt(COORD, flawed, "refuted", {}) == "refuted"

    # Another passes its check and both reviews.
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
    assert_replays(svc, tmp_path)
