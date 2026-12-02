"""Tests for the ledger: the binding rule, role checks and replay. Each runs on
every store (the `ledgers` fixture); an export is audited by the file ledger."""
import pytest

from arf.ledger import Actor, FileLedger, GuardError
from arf.ledger.filestore import ChainError, event_hash
from arf.ledger.interface import KINDS

from helpers import Clock

OWNER = Actor("alice", "human_owner")
COORD = Actor("coord-1", "coordinator")
WORKER = Actor("worker-1", "worker")
WORKER_2 = Actor("worker-2", "worker")
REF_A = Actor("ref-a", "referee")
REF_B = Actor("ref-b", "referee")
CA_1 = Actor("author-1", "checker_author")
CA_2 = Actor("author-2", "checker_author")
SERVICE = Actor("ledger-service", "service")


def new_target(led, role="scoring", actor=OWNER):
    return led.create("Target", {"pack": "toy", "version": 1, "role": role,
                                 "statement": "find X", "baseline_rev": "b1"}, actor)


def new_draft(led, target, author=CA_1, sha256="chk-hash"):
    return led.create("CheckerDraft", {"target_id": target, "sha256": sha256,
                                       "command": ["checker", "{candidate}"]}, author)


def new_run(led, target, required_reviews=2):
    return led.create("Run", {"scoring_target_id": target, "scoring_target_version": 1,
                              "baseline_rev": "b1", "fixture_rev": "f1",
                              "required_reviews": required_reviews, "pack": "toy",
                              "pack_hash": "p1", "tier": "smoke", "mode": "autonomous"}, OWNER)


def new_attempt(led, run, target, actor=WORKER):
    return led.create("Attempt", {"run_id": run, "target_id": target, "target_version": 1,
                                  "instance": "i1", "route": "local-search",
                                  "claim": "design of size 40"}, actor)


def build(ledgers, role="scoring", required_reviews=2, freeze=True, name="ledger"):
    led = ledgers.open(name)
    target = new_target(led, role)
    if freeze:
        led.freeze_checker(target, new_draft(led, target), OWNER)
    run = new_run(led, target, required_reviews)
    att = new_attempt(led, run, target)
    return led, target, run, att


@pytest.fixture
def setup(ledgers):
    return build(ledgers)


def add_candidate(led, att, data=b"candidate v1", actor=WORKER):
    rev = led.get("Attempt", att)["revision"]
    digest = led.put_artifact(data)
    led.create("Artifact", {"attempt_id": att, "attempt_revision": rev, "kind": "candidate",
                            "sha256": digest, "replay_command": "make replay"}, actor)
    return rev, digest


def checkrun_fields(att, rev, digest, **overrides):
    fields = {"attempt_id": att, "attempt_revision": rev, "candidate_sha256": digest,
              "target_version": 1, "checker_hash": "chk-hash", "baseline_rev": "b1",
              "fixture_rev": "f1", "command": ["checker", "..."], "exit_code": 0,
              "verdict": "accepted", "scope": "full coverage check",
              "environment_digest": "env-1"}
    fields.update(overrides)
    return fields


def add_review(led, att, rev, digest, ref, result="pass"):
    return led.create("Review", {"attempt_id": att, "attempt_revision": rev,
                                 "candidate_sha256": digest, "referee_id": ref.id,
                                 "assigned_check": "assumptions", "result": result}, ref)


def pass_checks(led, att, rev, digest, **overrides):
    led.create("CheckRun", checkrun_fields(att, rev, digest, **overrides), SERVICE)
    for ref in (REF_A, REF_B):
        add_review(led, att, rev, digest, ref)


def to_review(led, att, actor=WORKER):
    led.transition(att, "candidate", {}, actor)
    led.transition(att, "in_review", {"referees": ["ref-a", "ref-b"]}, COORD)


def add_defect(led, att, rev, actor=REF_A, reproduce=True):
    defect = led.create("Defect", {"attempt_id": att, "attempt_revision": rev,
                                   "root_cause": "rc1", "stage_caught": "review",
                                   "minimal_trace": "t1"}, actor)
    if reproduce:
        led.mark_reproduced(defect, SERVICE)
    return defect


def test_happy_path_to_accepted(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest)
    assert led.transition(att, "verified", {}, COORD) == "verified"
    with pytest.raises(GuardError):
        led.transition(att, "accepted", {}, COORD)
    assert led.transition(att, "accepted", {}, OWNER) == "accepted"


def test_records_carry_their_creator(setup):
    led, target, run, att = setup
    assert led.get("Target", target)["created_by"] == {"id": "alice", "role": "human_owner"}
    assert led.get("Attempt", att)["created_by"] == {"id": "worker-1", "role": "worker"}


def test_revision_two_cannot_use_revision_one_pass(setup):
    led, _, _, att = setup
    rev1, digest1 = add_candidate(led, att, b"v1")
    to_review(led, att)
    pass_checks(led, att, rev1, digest1)
    # A defect is found and reproduced; the worker revises.
    add_defect(led, att, rev1)
    led.transition(att, "open", {}, SERVICE)
    led.revise(att, {"claim": "design of size 40, fixed"}, WORKER)
    add_candidate(led, att, b"v2")
    to_review(led, att)
    with pytest.raises(GuardError, match="no passing CheckRun"):
        led.transition(att, "verified", {}, COORD)


@pytest.mark.parametrize("override", [
    {"checker_hash": "some-other-checker"},
    {"baseline_rev": "b2"},
    {"fixture_rev": "f2"},
    {"target_version": 2},
])
def test_checkrun_not_matching_the_frozen_values_is_refused(setup, override):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest, **override)
    with pytest.raises(GuardError, match="no passing CheckRun"):
        led.transition(att, "verified", {}, COORD)


def test_stale_candidate_digest_is_refused(setup):
    led, _, _, att = setup
    rev, _ = add_candidate(led, att, b"first upload")
    _, digest2 = add_candidate(led, att, b"second upload, same revision")
    to_review(led, att)
    first = led.query("Artifact", attempt_id=att)[0]["sha256"]
    pass_checks(led, att, rev, first)
    with pytest.raises(GuardError):
        led.transition(att, "verified", {}, COORD)
    led.create("CheckRun", checkrun_fields(att, rev, digest2), SERVICE)
    for ref in (REF_A, REF_B):
        add_review(led, att, rev, digest2, ref)
    assert led.transition(att, "verified", {}, COORD) == "verified"


def test_too_few_reviews_is_refused(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    led.create("CheckRun", checkrun_fields(att, rev, digest), SERVICE)
    add_review(led, att, rev, digest, REF_A)
    with pytest.raises(GuardError, match="passing reviews"):
        led.transition(att, "verified", {}, COORD)


def test_review_only_by_the_referee_it_names(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    fields = {"attempt_id": att, "attempt_revision": rev, "candidate_sha256": digest,
              "referee_id": "ref-a", "assigned_check": "a", "result": "pass"}
    with pytest.raises(GuardError):
        led.create("Review", fields, REF_B)
    with pytest.raises(GuardError):
        led.create("Review", fields, Actor("ref-a", "worker"))


def test_unfrozen_branch_checker_blocks_verified(ledgers):
    led, _, _, a = build(ledgers, role="branch", required_reviews=0, freeze=False)
    rev, digest = add_candidate(led, a)
    to_review(led, a)
    with pytest.raises(GuardError, match="no checker frozen"):
        led.transition(a, "verified", {}, COORD)


def test_expiry_only_by_service(setup):
    led, _, _, att = setup
    with pytest.raises(GuardError):
        led.transition(att, "expired", {}, WORKER)
    assert led.transition(att, "expired", {}, SERVICE) == "expired"


def test_unknown_verdict_is_not_stored(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    with pytest.raises(ValueError):
        led.create("CheckRun", checkrun_fields(att, rev, digest, verdict="fine"), SERVICE)


def verified_ledger(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest)
    led.transition(att, "verified", {}, COORD)
    return led, att


def test_export_replays_to_the_same_state(setup, ledgers, tmp_path):
    led, att = verified_ledger(setup)
    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(led.export())
    for kind in KINDS:
        assert fresh.query(kind) == led.query(kind)
    assert fresh.export() == led.export()

    reopened = ledgers.reopen(led)  # reload from the store
    assert reopened.get("Attempt", att)["state"] == "verified"


def test_tampered_export_fails_replay(setup, tmp_path):
    # Remove the CheckRun from the log: the chain no longer holds.
    led, _ = verified_ledger(setup)
    tampered = [e for e in led.export() if e.get("kind") != "CheckRun"]
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit").replay(tampered)


def test_guards_still_checked_on_replay(setup, tmp_path):
    # A forger who rebuilds the chain after removing the CheckRun still fails:
    # the verified transition is no longer justified.
    led, _ = verified_ledger(setup)
    rebuilt, prev = [], ""
    for e in led.export():
        if e.get("kind") == "CheckRun":
            continue
        e = {**e, "seq": len(rebuilt) + 1, "prev": prev}
        rebuilt.append(e)
        prev = event_hash(e)
    with pytest.raises(GuardError):
        FileLedger(tmp_path / "audit").replay(rebuilt)


def test_every_event_carries_the_time_it_was_recorded(ledgers, tmp_path):
    clock = Clock(1_800_000_000.0)
    led = ledgers.open(clock=clock)
    target = new_target(led)
    clock.now += 61.5
    led.freeze_checker(target, new_draft(led, target), OWNER)
    events = led.export()
    assert [e["at"] for e in events] == ["2027-01-15T08:00:00Z", "2027-01-15T08:01:01Z",
                                         "2027-01-15T08:01:01Z"]
    assert ledgers.reopen(led).export() == events  # the store keeps it
    audit = FileLedger(tmp_path / "audit")
    audit.replay(events)
    assert audit.export() == events  # replay keeps the recorded times, not its own
    edited = [dict(e) for e in events]
    edited[0]["at"] = "2027-01-15T07:00:00Z"
    with pytest.raises(ChainError):  # the time is part of what the chain covers
        FileLedger(tmp_path / "edited").replay(edited)


def test_a_decision_keeps_the_options_offered(ledgers, registry, packs_root):
    """The choices put to the owner are kept with the decision, in order, on
    every store, and read back the same from a reopened ledger."""
    from arf.service import LedgerService
    led = ledgers.open()
    svc = LedgerService(led, registry, project_dir=packs_root.parent)
    options = ["Catch-all draft (Recommended)", "Draft without the catch-all", "Neither yet"]
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous",
                        {"question": "Start the run?", "answer": options[0],
                         "options": options})
    assert led.get("Decision", run["decision_id"])["options"] == options
    assert ledgers.reopen(led).get("Decision", run["decision_id"])["options"] == options
