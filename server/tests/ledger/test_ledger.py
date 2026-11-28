"""Tests for the reference ledger: the binding rule, role checks and replay."""
import pytest

from arf.ledger import Actor, FileLedger, GuardError
from arf.ledger.filestore import ChainError, event_hash

OWNER = Actor("alice", "human_owner")
COORD = Actor("coord-1", "coordinator")
WORKER = Actor("worker-1", "worker")
REF_A = Actor("ref-a", "referee")
REF_B = Actor("ref-b", "referee")
VERIFIER = Actor("verifier-1", "verifier")
SCHED = Actor("sched", "scheduler")


@pytest.fixture
def setup(tmp_path):
    led = FileLedger(tmp_path / "ledger")
    target = led.create("Target", {"version": 1, "role": "scoring", "statement": "find X",
                                   "baseline_rev": "b1", "checker_hash": ""}, OWNER)
    led.freeze_checker(target, "chk-hash", "bob", OWNER)
    run = led.create("Run", {"scoring_target_id": target, "scoring_target_version": 1,
                             "baseline_rev": "b1", "fixture_rev": "f1",
                             "verifiers": ["verifier-1"], "required_reviews": 2}, OWNER)
    att = led.create("Attempt", {"run_id": run, "target_id": target, "target_version": 1,
                                 "route": "local-search", "claim": "design of size 40"}, WORKER)
    return led, target, run, att


def add_candidate(led, att, data=b"candidate v1"):
    rev = led.get("Attempt", att)["revision"]
    digest = led.put_artifact(data)
    led.create("Artifact", {"attempt_id": att, "attempt_revision": rev, "kind": "candidate",
                            "sha256": digest, "replay_command": "make replay"}, WORKER)
    return rev, digest


def pass_checks(led, att, rev, digest, **overrides):
    fields = {"attempt_id": att, "attempt_revision": rev, "candidate_sha256": digest,
              "target_version": 1, "checker_hash": "chk-hash", "baseline_rev": "b1",
              "fixture_rev": "f1", "verifier_id": "verifier-1", "command": "checker ...",
              "verdict": "accepted", "scope": "full coverage check"}
    fields.update(overrides)
    led.create("CheckRun", fields, VERIFIER)
    for ref in (REF_A, REF_B):
        led.create("Review", {"attempt_id": att, "attempt_revision": rev,
                              "candidate_sha256": digest, "referee_id": ref.id,
                              "assigned_check": "assumptions", "result": "pass"}, ref)


def to_review(led, att):
    led.transition(att, "candidate", {}, WORKER)
    led.transition(att, "in_review", {"referees": ["ref-a", "ref-b"]}, COORD)


def test_happy_path_to_accepted(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest)
    assert led.transition(att, "verified", {}, COORD) == "verified"
    with pytest.raises(GuardError):
        led.transition(att, "accepted", {}, COORD)
    assert led.transition(att, "accepted", {}, OWNER) == "accepted"


def test_revision_two_cannot_use_revision_one_pass(setup):
    led, _, _, att = setup
    rev1, digest1 = add_candidate(led, att, b"v1")
    to_review(led, att)
    pass_checks(led, att, rev1, digest1)
    # A defect is found; the worker revises.
    led.create("Defect", {"attempt_id": att, "attempt_revision": rev1, "root_cause": "rc1",
                          "stage_caught": "review", "minimal_trace": "t1",
                          "reproduced": True}, REF_A)
    led.transition(att, "open", {}, WORKER)
    led.revise(att, {"claim": "design of size 40, fixed"}, WORKER)
    add_candidate(led, att, b"v2")
    to_review(led, att)
    with pytest.raises(GuardError, match="no passing CheckRun"):
        led.transition(att, "verified", {}, COORD)


def test_wrong_checker_hash_is_refused(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest, checker_hash="some-other-checker")
    with pytest.raises(GuardError):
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
    pass_checks(led, att, rev, digest2)
    assert led.transition(att, "verified", {}, COORD) == "verified"


def test_agents_cannot_create_checkruns_or_impersonate(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    fields = {"attempt_id": att, "attempt_revision": rev, "candidate_sha256": digest,
              "target_version": 1, "checker_hash": "chk-hash", "baseline_rev": "b1",
              "fixture_rev": "f1", "verifier_id": "verifier-1", "command": "x",
              "verdict": "accepted", "scope": "x"}
    with pytest.raises(GuardError):
        led.create("CheckRun", fields, WORKER)
    with pytest.raises(GuardError):
        led.create("CheckRun", fields, Actor("verifier-2", "verifier"))


def test_too_few_reviews_is_refused(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    led.create("CheckRun", {"attempt_id": att, "attempt_revision": rev,
                            "candidate_sha256": digest, "target_version": 1,
                            "checker_hash": "chk-hash", "baseline_rev": "b1",
                            "fixture_rev": "f1", "verifier_id": "verifier-1",
                            "command": "x", "verdict": "accepted", "scope": "x"}, VERIFIER)
    led.create("Review", {"attempt_id": att, "attempt_revision": rev,
                          "candidate_sha256": digest, "referee_id": "ref-a",
                          "assigned_check": "a", "result": "pass"}, REF_A)
    with pytest.raises(GuardError, match="passing reviews"):
        led.transition(att, "verified", {}, COORD)


def test_checker_author_cannot_verify_own_attempt(tmp_path):
    led = FileLedger(tmp_path / "l")
    t = led.create("Target", {"version": 1, "role": "branch", "statement": "s",
                              "baseline_rev": "b1", "checker_hash": ""}, COORD)
    led.freeze_checker(t, "chk", "worker-1", OWNER)  # the worker wrote the checker
    r = led.create("Run", {"scoring_target_id": t, "scoring_target_version": 1,
                           "baseline_rev": "b1", "fixture_rev": "f1",
                           "verifiers": ["verifier-1"], "required_reviews": 0}, OWNER)
    a = led.create("Attempt", {"run_id": r, "target_id": t, "target_version": 1,
                               "route": "r", "claim": "c"}, WORKER)
    rev, digest = add_candidate(led, a)
    led.transition(a, "candidate", {}, WORKER)
    led.transition(a, "in_review", {"referees": ["ref-a"]}, COORD)
    led.create("CheckRun", {"attempt_id": a, "attempt_revision": rev, "candidate_sha256": digest,
                            "target_version": 1, "checker_hash": "chk", "baseline_rev": "b1",
                            "fixture_rev": "f1", "verifier_id": "verifier-1", "command": "x",
                            "verdict": "accepted", "scope": "x"}, VERIFIER)
    with pytest.raises(GuardError, match="acceptance rule 3"):
        led.transition(a, "verified", {}, COORD)


def test_unfrozen_branch_checker_blocks_verified(tmp_path):
    led = FileLedger(tmp_path / "l")
    t = led.create("Target", {"version": 1, "role": "branch", "statement": "s",
                              "baseline_rev": "b1", "checker_hash": ""}, COORD)
    r = led.create("Run", {"scoring_target_id": t, "scoring_target_version": 1,
                           "baseline_rev": "b1", "fixture_rev": "f1",
                           "verifiers": ["verifier-1"], "required_reviews": 0}, OWNER)
    a = led.create("Attempt", {"run_id": r, "target_id": t, "target_version": 1,
                               "route": "r", "claim": "c"}, WORKER)
    add_candidate(led, a)
    led.transition(a, "candidate", {}, WORKER)
    led.transition(a, "in_review", {"referees": ["ref-a"]}, COORD)
    with pytest.raises(GuardError, match="no checker frozen"):
        led.transition(a, "verified", {}, COORD)


def test_expiry_only_by_scheduler(setup):
    led, _, _, att = setup
    with pytest.raises(GuardError):
        led.transition(att, "expired", {}, WORKER)
    assert led.transition(att, "expired", {}, SCHED) == "expired"


def test_export_replays_to_the_same_state(setup, tmp_path):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest)
    led.transition(att, "verified", {}, COORD)

    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(led.export())
    for kind in ("Run", "Target", "Attempt", "Artifact", "CheckRun", "Review"):
        assert fresh.query(kind) == led.query(kind)

    reopened = FileLedger(led.root)  # reload from events.jsonl on disk
    assert reopened.get("Attempt", att)["state"] == "verified"


def verified_export(setup):
    led, _, _, att = setup
    rev, digest = add_candidate(led, att)
    to_review(led, att)
    pass_checks(led, att, rev, digest)
    led.transition(att, "verified", {}, COORD)
    return led.export()


def test_tampered_export_fails_replay(setup, tmp_path):
    # Remove the CheckRun from the log: the chain no longer holds.
    tampered = [e for e in verified_export(setup) if e.get("kind") != "CheckRun"]
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit").replay(tampered)


def test_guards_still_checked_on_replay(setup, tmp_path):
    # A forger who rebuilds the chain after removing the CheckRun still fails:
    # the verified transition is no longer justified.
    rebuilt, prev = [], ""
    for e in verified_export(setup):
        if e.get("kind") == "CheckRun":
            continue
        e = {**e, "seq": len(rebuilt) + 1, "prev": prev}
        rebuilt.append(e)
        prev = event_hash(e)
    with pytest.raises(GuardError):
        FileLedger(tmp_path / "audit").replay(rebuilt)
