"""Who may do what in the attempt workflow, and when."""
import copy
import json

import pytest

from arf.cyoda.instance import DEFINITIONS
from arf.ledger import Actor, FileLedger, GuardError
from arf.ledger.eventstore import EventLedger
from arf.ledger.interface import KINDS, TARGET_STATES

from helpers import FileStores
from test_ledger import (CA_1, CA_2, COORD, OWNER, REF_A, SERVICE, WORKER, WORKER_2,
                         add_candidate, add_defect, add_review, build, checkrun_fields,
                         new_attempt, new_draft, new_run, new_target, to_review)


@pytest.fixture
def zero(ledgers):
    """A frozen scoring target and a run that requires no reviews."""
    return build(ledgers, required_reviews=0)


def in_review(led, att):
    rev, digest = add_candidate(led, att)
    led.transition(att, "candidate", {}, WORKER)
    led.transition(att, "in_review", {}, SERVICE)
    return rev, digest


def test_unmet_checkrun_cannot_verify(zero):
    led, _, _, att = zero
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest, verdict="unmet", exit_code=1),
               SERVICE)
    with pytest.raises(GuardError, match="no passing CheckRun"):
        led.transition(att, "verified", {}, SERVICE)


@pytest.mark.parametrize("actor", [WORKER, COORD, OWNER, REF_A, CA_1],
                         ids=lambda a: a.role)
def test_only_the_service_creates_checkruns(zero, actor):
    led, _, _, att = zero
    rev, digest = add_candidate(led, att)
    with pytest.raises(GuardError):
        led.create("CheckRun", checkrun_fields(att, rev, digest), actor)


def test_worker_cannot_create_checkrun(zero):
    led, _, _, att = zero
    rev, digest = add_candidate(led, att)
    with pytest.raises(GuardError):
        led.create("CheckRun", checkrun_fields(att, rev, digest), WORKER)


def test_coordinator_cannot_create_checkrun(zero):
    led, _, _, att = zero
    rev, digest = add_candidate(led, att)
    with pytest.raises(GuardError):
        led.create("CheckRun", checkrun_fields(att, rev, digest), COORD)


def test_service_reopens_after_unmet(zero):
    led, _, _, att = zero
    rev, digest = in_review(led, att)
    with pytest.raises(GuardError):  # nothing yet justifies reopening
        led.transition(att, "open", {}, SERVICE)
    led.create("CheckRun", checkrun_fields(att, rev, digest, verdict="unmet", exit_code=1),
               SERVICE)
    with pytest.raises(GuardError):
        led.transition(att, "open", {}, WORKER)
    assert led.transition(att, "open", {}, SERVICE) == "open"


def test_zero_review_path(ledgers):
    led, _, _, att = build(ledgers, required_reviews=0, name="zero")
    add_candidate(led, att)
    led.transition(att, "candidate", {}, WORKER)
    assert led.transition(att, "in_review", {}, SERVICE) == "in_review"

    led, _, _, att = build(ledgers, required_reviews=2, name="two")
    add_candidate(led, att)
    led.transition(att, "candidate", {}, WORKER)
    with pytest.raises(GuardError):
        led.transition(att, "in_review", {}, SERVICE)


def test_refute_needs_coordinator_and_reproduced_defect(zero):
    led, _, _, att = zero
    rev, _ = in_review(led, att)
    with pytest.raises(GuardError):
        led.transition(att, "refuted", {}, COORD)
    defect = add_defect(led, att, rev, reproduce=False)
    with pytest.raises(GuardError):
        led.transition(att, "refuted", {}, COORD)
    led.mark_reproduced(defect, SERVICE)
    with pytest.raises(GuardError):
        led.transition(att, "refuted", {}, SERVICE)
    assert led.transition(att, "refuted", {}, COORD) == "refuted"


def verified(led, att):
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    assert led.transition(att, "verified", {}, SERVICE) == "verified"
    return rev


def test_defect_reproduced_after_verification_stops_acceptance(zero):
    led, _, _, att = zero
    rev = verified(led, att)
    defect = add_defect(led, att, rev, reproduce=False)
    led.mark_reproduced(defect, SERVICE)
    with pytest.raises(GuardError, match="reproduced defect"):
        led.transition(att, "accepted", {}, OWNER)
    assert led.get("Attempt", att)["state"] == "verified"


def test_unreproduced_defect_does_not_stop_acceptance(zero):
    led, _, _, att = zero
    add_defect(led, att, verified(led, att), reproduce=False)
    assert led.transition(att, "accepted", {}, OWNER) == "accepted"


def test_verified_attempt_leaves_for_refuted_or_open_only_with_a_reproduced_defect(zero):
    led, _, _, att = zero
    rev = verified(led, att)
    for to, actor in (("refuted", COORD), ("open", SERVICE)):
        with pytest.raises(GuardError, match="reproduced defect"):
            led.transition(att, to, {}, actor)
    add_defect(led, att, rev)
    # The same actors as from in_review: the coordinator refutes, the service reopens.
    for to, actor in (("refuted", SERVICE), ("refuted", WORKER), ("open", COORD),
                      ("open", WORKER)):
        with pytest.raises(GuardError):
            led.transition(att, to, {}, actor)
    assert led.get("Attempt", att)["state"] == "verified"


def test_coordinator_refutes_a_verified_attempt_with_a_reproduced_defect(zero):
    led, _, _, att = zero
    add_defect(led, att, verified(led, att))
    assert led.transition(att, "refuted", {}, COORD) == "refuted"


def test_service_reopens_a_verified_attempt_with_a_reproduced_defect(ledgers):
    led, _, _, att = build(ledgers, required_reviews=0, name="reopened")
    add_defect(led, att, verified(led, att))
    assert led.transition(att, "open", {}, SERVICE) == "open"
    # The log replays, and on Cyoda the entity followed the workflow's edge.
    assert ledgers.reopen(led).get("Attempt", att)["state"] == "open"


def test_referee_cannot_mark_defect_reproduced(zero):
    led, _, _, att = zero
    rev, _ = in_review(led, att)
    defect = led.create("Defect", {"attempt_id": att, "attempt_revision": rev,
                                   "root_cause": "rc", "stage_caught": "review",
                                   "minimal_trace": "t", "reproduced": True}, REF_A)
    assert led.get("Defect", defect)["reproduced"] is False
    with pytest.raises(GuardError):
        led.mark_reproduced(defect, REF_A)
    led.mark_reproduced(defect, SERVICE)
    assert led.get("Defect", defect)["reproduced"] is True


@pytest.mark.parametrize("actor", [WORKER, WORKER_2, COORD, CA_1], ids=lambda a: a.id)
def test_worker_cannot_file_defect(zero, actor):
    led, _, _, att = zero
    rev, _ = in_review(led, att)
    with pytest.raises(GuardError):
        add_defect(led, att, rev, actor=actor, reproduce=False)


def test_attempt_author_cannot_file_defect_under_another_role(zero):
    led, _, _, att = zero
    rev, _ = in_review(led, att)
    with pytest.raises(GuardError, match="author"):
        add_defect(led, att, rev, actor=Actor(WORKER.id, "referee"), reproduce=False)


def test_freeze_refused_when_candidate_exists(ledgers):
    led, target, _, att = build(ledgers, freeze=False)
    draft = new_draft(led, target)
    add_candidate(led, att)
    with pytest.raises(GuardError, match="candidate"):
        led.freeze_checker(target, draft, OWNER)


def test_branch_freeze_refused_when_draft_author_authored_attempt(ledgers):
    led, target, run, att = build(ledgers, role="branch", freeze=False)
    add_candidate(led, att)  # candidates may exist on a branch target
    new_draft(led, target, CA_1)
    tainted = new_draft(led, target, Actor(WORKER.id, "checker_author"))
    with pytest.raises(GuardError, match="author"):
        led.freeze_checker(target, tainted, OWNER)

    led2, target2, _, att2 = build(ledgers, role="branch", freeze=False, name="clean")
    add_candidate(led2, att2)
    draft = new_draft(led2, target2, CA_1)
    new_draft(led2, target2, CA_2)
    checker = led2.freeze_checker(target2, draft, OWNER)
    assert led2.get("Checker", checker)["authors"] == ["author-1", "author-2"]


def test_freeze_twice_refused(ledgers):
    led, target, _, _ = build(ledgers)
    with pytest.raises(GuardError, match="already"):
        led.freeze_checker(target, new_draft(led, target, CA_2), OWNER)


def test_freeze_only_by_owner(ledgers):
    led, target, _, _ = build(ledgers, freeze=False)
    draft = new_draft(led, target)
    for actor in (COORD, WORKER, CA_1, SERVICE):
        with pytest.raises(GuardError):
            led.freeze_checker(target, draft, actor)


def test_freeze_records_checker_and_moves_target(ledgers):
    led, target, _, _ = build(ledgers, freeze=False)
    draft = new_draft(led, target, sha256="abc")
    checker_id = led.freeze_checker(target, draft, OWNER)
    checker = led.get("Checker", checker_id)
    assert checker["sha256"] == "abc" and checker["authors"] == ["author-1"]
    assert checker["target_id"] == target and checker["pack"] == "toy"
    t = led.get("Target", target)
    assert (t["state"], t["checker_hash"], t["checker_id"]) == ("checker_frozen", "abc", checker_id)


def test_draft_only_by_checker_author(ledgers):
    led, target, _, _ = build(ledgers, freeze=False)
    for actor in (WORKER, COORD, OWNER, REF_A, SERVICE):
        with pytest.raises(GuardError):
            new_draft(led, target, actor)
    draft = new_draft(led, target, CA_1)
    assert led.get("CheckerDraft", draft)["author"] == "author-1"


def test_checker_author_cannot_verify_own_attempt(ledgers):
    led = ledgers.open("l")
    target = new_target(led)
    # The agent that wrote the checker later produces an attempt.
    led.freeze_checker(target, new_draft(led, target, Actor(WORKER.id, "checker_author")), OWNER)
    run = new_run(led, target, required_reviews=0)
    att = new_attempt(led, run, target)
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    with pytest.raises(GuardError, match="acceptance rule 3"):
        led.transition(att, "verified", {}, SERVICE)


def test_revision_by_second_worker_records_author(ledgers):
    led = ledgers.open("l")
    target = new_target(led)
    # worker-2 wrote the checker; worker-1 opens the attempt, worker-2 revises it.
    led.freeze_checker(target, new_draft(led, target, Actor(WORKER_2.id, "checker_author")), OWNER)
    run = new_run(led, target, required_reviews=0)
    att = new_attempt(led, run, target)
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest, verdict="unmet", exit_code=1),
               SERVICE)
    led.transition(att, "open", {}, SERVICE)
    with pytest.raises(GuardError):  # worker-1 still holds the attempt
        led.revise(att, {"claim": "c2"}, WORKER_2)
    led.release_attempt(att, COORD)
    led.claim_attempt(att, WORKER_2)
    assert led.revise(att, {"claim": "c2"}, WORKER_2) == 2
    assert led.get("Attempt", att, 1)["author"] == "worker-1"
    assert led.get("Attempt", att, 2)["author"] == "worker-2"
    rev, digest = add_candidate(led, att, b"v2", WORKER_2)
    led.transition(att, "candidate", {}, WORKER_2)
    led.transition(att, "in_review", {}, SERVICE)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    with pytest.raises(GuardError, match="acceptance rule 3"):
        led.transition(att, "verified", {}, SERVICE)


def test_claim_is_exclusive(ledgers):
    led, target, run, _ = build(ledgers)
    att = new_attempt(led, run, target, COORD)
    assert led.get("Attempt", att)["author"] is None
    led.claim_attempt(att, WORKER)
    with pytest.raises(GuardError, match="claimed"):
        led.claim_attempt(att, WORKER_2)
    with pytest.raises(GuardError):
        led.claim_attempt(att, COORD)
    assert led.get("Attempt", att)["author"] == "worker-1"
    with pytest.raises(GuardError):  # only the holder submits
        add_candidate(led, att, actor=WORKER_2)


def test_target_states_move_forward_only(ledgers):
    led = ledgers.open("l")
    target = new_target(led, actor=COORD)
    assert led.get("Target", target)["state"] == "proposed"
    with pytest.raises(GuardError):
        led.set_target_state(target, "specified", WORKER)
    led.set_target_state(target, "specified", COORD)
    with pytest.raises(GuardError):
        led.set_target_state(target, "proposed", OWNER)
    with pytest.raises(GuardError):
        led.set_target_state(target, "active", COORD)
    with pytest.raises(GuardError, match="freeze"):
        led.set_target_state(target, "checker_frozen", OWNER)
    led.freeze_checker(target, new_draft(led, target), OWNER)
    led.set_target_state(target, "active", OWNER)
    with pytest.raises(GuardError):
        led.set_target_state(target, "specified", OWNER)
    led.set_target_state(target, "retired", OWNER)


def test_branch_result_needs_owner_approval(ledgers):
    led, target, _, att = build(ledgers, role="branch", required_reviews=0)
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    led.transition(att, "verified", {}, SERVICE)
    with pytest.raises(GuardError, match="approved"):
        led.transition(att, "accepted", {}, OWNER)
    with pytest.raises(GuardError):
        led.approve_target(target, COORD)
    led.approve_target(target, OWNER)
    assert led.get("Target", target)["state"] == "active"
    assert led.transition(att, "accepted", {}, OWNER) == "accepted"


def test_update_is_limited_by_field_and_role(ledgers):
    led, _, run, att = build(ledgers)
    led.update("Run", run, {"mode": "hands_on"}, OWNER)
    assert led.get("Run", run)["mode"] == "hands_on"
    with pytest.raises(GuardError):
        led.update("Run", run, {"mode": "checkpoint"}, COORD)
    with pytest.raises(GuardError):
        led.update("Run", run, {"required_reviews": 0}, OWNER)
    with pytest.raises(ValueError):
        led.update("Run", run, {"mode": "reckless"}, OWNER)
    led.update("Attempt", att, {"claim": "sharper claim"}, WORKER)
    with pytest.raises(GuardError):
        led.update("Attempt", att, {"claim": "x"}, WORKER_2)
    add_candidate(led, att)
    with pytest.raises(GuardError, match="immutable"):
        led.update("Attempt", att, {"claim": "after the fact"}, WORKER)


def test_every_operation_replays(ledgers, tmp_path):
    led, target, run, att = build(ledgers, role="branch", required_reviews=0, name="a")
    led.update("Run", run, {"mode": "checkpoint"}, OWNER)
    led.update("Attempt", att, {"review_slots": [{"id": "s1"}]}, COORD)
    rev, digest = in_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest, verdict="unmet", exit_code=1),
               SERVICE)
    defect = add_defect(led, att, rev)
    led.transition(att, "open", {}, SERVICE)
    led.release_attempt(att, SERVICE)
    led.claim_attempt(att, WORKER_2)
    led.revise(att, {"claim": "c2"}, WORKER_2)
    led.approve_target(target, OWNER)
    led.create("Message", {"run_id": run, "sender": "alice", "recipient": "coord-1",
                           "content_sha256": led.put_artifact(b"hello")}, SERVICE)
    led.create("Usage", {"run_id": run, "agent_id": "worker-1", "role": "worker",
                         "tokens": {"input": 5}}, SERVICE)
    fresh = FileLedger(tmp_path / "b")
    fresh.replay(led.export())
    for kind in KINDS:
        assert fresh.query(kind) == led.query(kind)
    assert fresh.get("Attempt", att, 1) == led.get("Attempt", att, 1)
    assert ledgers.reopen(led).export() == led.export()


def test_reproduced_defect_blocks_verification(ledgers):
    led, _, _, att = build(ledgers, required_reviews=2)
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    for ref in (REF_A, Actor("ref-b", "referee")):
        add_review(led, att, rev, digest, ref)
    defect = add_defect(led, att, rev, actor=Actor("ref-c", "referee"), reproduce=False)
    led.mark_reproduced(defect, SERVICE)
    with pytest.raises(GuardError, match="reproduced defect"):
        led.transition(att, "verified", {}, SERVICE)


def test_failed_append_leaves_no_state(tmp_path):
    led, target, run, att = build(FileStores(tmp_path))
    before = led.export()
    led.events_path.chmod(0o444)
    try:
        with pytest.raises(OSError):
            new_attempt(led, run, target)
        with pytest.raises(OSError):
            led.update("Run", run, {"mode": "hands_on"}, OWNER)
    finally:
        led.events_path.chmod(0o644)
    assert led.export() == before
    assert len(led.query("Attempt")) == 1 and led.get("Run", run)["mode"] == "autonomous"
    second = new_attempt(led, run, target)  # the ledger keeps working
    reopened = FileLedger(led.root)
    assert reopened.export() == led.export()
    assert reopened.get("Attempt", second) == led.get("Attempt", second)


def test_value_that_is_not_json_is_refused_cleanly(ledgers):
    led, _, _, att = build(ledgers)
    before = led.export()
    with pytest.raises(ValueError, match="JSON"):
        led.transition(att, "closed", {"blocker_artifact": b"raw bytes"}, WORKER)
    assert led.export() == before and led.get("Attempt", att)["state"] == "open"
    assert led.transition(att, "closed", {"blocker_artifact": "abc"}, WORKER) == "closed"
    assert ledgers.reopen(led).export() == led.export()


def test_freezing_an_active_target_keeps_it_active(ledgers):
    led = ledgers.open("l")
    target = new_target(led)
    led.set_target_state(target, "active", OWNER)
    checker = led.freeze_checker(target, new_draft(led, target), OWNER)
    frozen = led.get("Target", target)
    assert frozen["state"] == "active"
    assert frozen["checker_id"] == checker and frozen["checker_hash"] == "chk-hash"


def test_freezing_a_retired_target_is_refused(ledgers):
    led = ledgers.open("l")
    target = new_target(led)
    led.set_target_state(target, "retired", OWNER)
    draft = new_draft(led, target)
    before = led.export(), {kind: led.query(kind) for kind in KINDS}
    with pytest.raises(GuardError, match="retired"):
        led.freeze_checker(target, draft, OWNER)
    assert (led.export(), {kind: led.query(kind) for kind in KINDS}) == before


class MemoryLedger(EventLedger):
    """Events in a list, so a ledger can be copied to try each next step."""

    def __init__(self):
        self.stored = []
        super().__init__()

    def _load_events(self):
        return []

    def _append_event(self, event):
        self.stored.append(event)


@pytest.mark.parametrize("role", ["scoring", "branch"])
def test_every_target_state_change_is_an_edge_of_its_workflow(role):
    """From every reachable target, each step the ledger allows either keeps
    the state or moves along an edge of Target.json, so Cyoda can follow."""
    workflow = json.loads((DEFINITIONS / "workflows" / "Target.json").read_text())
    edges = {(state, t["next"]) for state, d in workflow["states"].items()
             for t in d["transitions"]}
    start = MemoryLedger()
    target = new_target(start, role)
    draft = new_draft(start, target)
    steps = [lambda led, s=s: led.set_target_state(target, s, OWNER) for s in TARGET_STATES]
    steps += [lambda led: led.freeze_checker(target, draft, OWNER),
              lambda led: led.approve_target(target, OWNER)]

    def config(led):
        t = led.get("Target", target)
        return t["state"], bool(t["checker_hash"]), t.get("approved_by")

    seen, frontier, moves = {config(start)}, [start], set()
    while frontier:
        led = frontier.pop()
        for step in steps:
            after = copy.deepcopy(led)
            try:
                step(after)
            except GuardError:
                continue
            moves.add((led.get("Target", target)["state"], after.get("Target", target)["state"]))
            if config(after) not in seen:
                seen.add(config(after))
                frontier.append(after)
    assert ("active", "active") in moves  # freezing an active target keeps it there
    assert {(a, b) for a, b in moves if a != b} <= edges
