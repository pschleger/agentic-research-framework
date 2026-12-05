"""Review slots, referee isolation and defects."""
import hashlib

import pytest

from arf.ledger import Actor, GuardError

from helpers import (CA1, COORD, OWNER, R1, R2, R3, W1, W2, decided, frozen_run, reregister, state,
                     submitted)


@pytest.fixture
def review_run(svc):
    return frozen_run(svc, tier="review")


def in_review(svc, run, data=b"7", checks=("assumptions", "arithmetic")):
    attempt = submitted(svc, run, data, instance="r1")
    slots = svc.assign_review(COORD, attempt, list(checks))
    return attempt, slots


def test_assign_review_opens_slots_and_starts_review(svc, review_run):
    attempt = submitted(svc, review_run, instance="r1")
    with pytest.raises(GuardError):
        svc.assign_review(W1, attempt, ["assumptions"])
    with pytest.raises(GuardError):
        svc.assign_review(COORD, attempt, [])
    slots = svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    assert len(set(slots)) == 2
    assert state(svc, attempt) == "in_review"


def test_two_referees_claim_two_slots_third_refused(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    first = svc.my_assignment(R1, attempt)
    second = svc.my_assignment(R2, attempt)
    assert {first["assigned_check"], second["assigned_check"]} == {"assumptions", "arithmetic"}
    with pytest.raises(GuardError, match="no free review slot"):
        svc.my_assignment(R3, attempt)
    assert svc.my_assignment(R1, attempt) == first  # asking again keeps the same slot


def test_my_assignment_names_the_exact_candidate(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    assignment = svc.my_assignment(R1, attempt)
    (candidate,) = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate")
    assert assignment == {"attempt_id": attempt, "revision": 1,
                          "candidate_sha256": candidate["sha256"],
                          "assigned_check": "assumptions",
                          "claim": "the integer in the file", "instance": "r1",
                          "params": {"beat": 10, "floor": 3}}
    assert svc.open_output(R1, candidate["sha256"]) == b"7"
    with pytest.raises(GuardError):  # not a referee of this attempt
        svc.open_output(R3, candidate["sha256"])


def test_referee_sees_no_peer_verdict(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.my_assignment(R1, attempt)
    review_id = svc.submit_review(R1, attempt, "fail", b"the claim overlooks the floor")
    svc.file_defect(R1, attempt, "overlooks the floor", b"7")
    evidence_sha = svc.ledger.get("Review", review_id)["evidence_artifact"]

    assignment = svc.my_assignment(R2, attempt)
    assert set(assignment) == {"attempt_id", "revision", "candidate_sha256", "assigned_check",
                               "claim", "instance", "params"}
    assert "referee-1" not in repr(assignment)
    for kind in ("Review", "Defect", "Message", "Usage"):
        with pytest.raises(GuardError):
            svc.query(R2, kind, ["result", "referee_id", "root_cause"])
    rows = svc.query(R2, "Attempt", ["review_slots", "state"], {"id": attempt})
    assert rows == [{"id": attempt, "review_slots": None, "state": "in_review"}]
    kinds = {row["kind"] for row in svc.query(R2, "Artifact", ["kind"], {"attempt_id": attempt})}
    assert kinds == {"candidate"}
    with pytest.raises(GuardError):
        svc.open_output(R2, evidence_sha)


def test_submit_review_needs_a_slot_and_a_valid_result(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    with pytest.raises(GuardError, match="slot"):
        svc.submit_review(R1, attempt, "pass")
    svc.my_assignment(R1, attempt)
    with pytest.raises(GuardError):
        svc.submit_review(R1, attempt, "maybe")
    review_id = svc.submit_review(R1, attempt, "pass")
    review = svc.ledger.get("Review", review_id)
    assert (review["referee_id"], review["result"], review["assigned_check"]) == (
        "referee-1", "pass", "assumptions")
    with pytest.raises(GuardError, match="already"):
        svc.submit_review(R1, attempt, "fail")
    with pytest.raises(GuardError):
        svc.submit_review(W1, attempt, "pass")


def test_verified_needs_required_reviews_and_check(svc, review_run):
    attempt = submitted(svc, review_run, instance="r1")
    with pytest.raises(GuardError, match="assign_review"):
        svc.request_check(COORD, attempt)
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("accepted", "in_review")
    assert "passing reviews" in out["pending"]
    svc.my_assignment(R1, attempt)
    svc.submit_review(R1, attempt, "pass")
    assert state(svc, attempt) == "in_review"
    svc.my_assignment(R2, attempt)
    svc.submit_review(R2, attempt, "pass")
    assert state(svc, attempt) == "verified"


def test_reviews_first_then_check_verifies(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    for referee in (R1, R2):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    assert state(svc, attempt) == "in_review"
    assert svc.request_check(COORD, attempt)["state"] == "verified"


def test_failing_review_does_not_count(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.request_check(COORD, attempt)
    svc.my_assignment(R1, attempt)
    svc.submit_review(R1, attempt, "pass")
    svc.my_assignment(R2, attempt)
    svc.submit_review(R2, attempt, "fail")
    assert state(svc, attempt) == "in_review"


def test_review_bound_to_current_revision(svc, review_run):
    attempt, _ = in_review(svc, review_run, b"12")
    for referee in (R1, R2):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    assert svc.request_check(COORD, attempt)["state"] == "open"  # unmet
    svc.my_brief(W1, attempt)
    svc.submit_candidate(W1, attempt, b"7", "second", "cat candidate")
    with pytest.raises(GuardError, match="slot"):  # revision 1's slot is spent
        svc.submit_review(R1, attempt, "pass")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("accepted", "in_review")
    assert svc.my_assignment(R1, attempt)["revision"] == 2
    svc.submit_review(R1, attempt, "pass")
    svc.my_assignment(R2, attempt)
    svc.submit_review(R2, attempt, "pass")
    assert state(svc, attempt) == "verified"


def test_defect_reproduced_by_service(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.my_assignment(R1, attempt)
    with pytest.raises(GuardError):
        svc.close_attempt(COORD, attempt, "refuted", {})
    out = svc.file_defect(R1, attempt, "the integer is the trace", b"7")
    assert out["reproduced"] is True
    defect = svc.ledger.get("Defect", out["defect_id"])
    assert defect["created_by"] == {"id": "referee-1", "role": "referee"}
    assert svc.ledger.get_artifact(defect["minimal_trace"]) == b"7"
    assert svc.close_attempt(COORD, attempt, "refuted", {}) == "refuted"


def test_defect_not_reproduced_stays_open(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.my_assignment(R1, attempt)
    out = svc.file_defect(R1, attempt, "a guess", b"8")
    assert out["reproduced"] is False
    assert svc.ledger.get("Defect", out["defect_id"])["reproduced"] is False
    with pytest.raises(GuardError):
        svc.close_attempt(COORD, attempt, "refuted", {})
    assert state(svc, attempt) == "in_review"


def test_no_reproduce_command_means_unreproduced(svc, packs_root):
    manifest = packs_root / "toy-pack" / "pack.toml"
    lines = [l for l in manifest.read_text().splitlines() if not l.startswith("reproduce")]
    manifest.write_text("\n".join(lines) + "\n")
    reregister(svc, packs_root)
    attempt, _ = in_review(svc, frozen_run(svc, tier="review"))
    svc.my_assignment(R1, attempt)
    assert svc.file_defect(R1, attempt, "matching trace", b"7")["reproduced"] is False


def test_trace_with_metacharacters_is_data(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.my_assignment(R1, attempt)
    out = svc.file_defect(R1, attempt, "shell", b"7; touch /tmp/arf-should-not-exist\n\xff")
    assert out["reproduced"] is False


def test_worker_cannot_file_defect_on_own_attempt(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    before = svc.ledger.export()
    for actor in (W1, W2, COORD, OWNER, CA1):
        with pytest.raises(GuardError):
            svc.file_defect(actor, attempt, "self-serving", b"7")
    # The same agent under a referee role is still the attempt's author.
    with pytest.raises(GuardError, match="author"):
        svc.my_assignment(Actor(W1.id, "referee"), attempt)
    assert svc.ledger.export() == before


def test_defect_needs_a_slot(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    with pytest.raises(GuardError, match="slot"):
        svc.file_defect(R1, attempt, "drive-by", b"7")


def test_assign_revision_reopens_after_reproduced_defect(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    svc.my_assignment(R1, attempt)
    with pytest.raises(GuardError):  # nothing yet justifies sending it back
        svc.assign_revision(COORD, attempt)
    assert state(svc, attempt) == "in_review"
    svc.file_defect(R1, attempt, "the integer is the trace", b"7")
    svc.assign_revision(COORD, attempt)
    stored = svc.ledger.get("Attempt", attempt)
    assert stored["state"] == "open" and stored["claimed_by"] is None
    svc.my_brief(W2, attempt)
    assert svc.submit_candidate(W2, attempt, b"6", "revised", "cat candidate")["revision"] == 2


def verified_with_defect(svc, run):
    """An attempt verified on two passing reviews and a check, against which
    a referee then files a defect that the service reproduces."""
    attempt, _ = in_review(svc, run)
    for referee in (R1, R2):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    assert svc.file_defect(R1, attempt, "the integer is the trace", b"7")["reproduced"] is True
    return attempt


def test_defect_reproduced_after_verification_stops_acceptance(svc, review_run):
    attempt = verified_with_defect(svc, review_run)
    with pytest.raises(GuardError, match="reproduced defect"):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    assert state(svc, attempt) == "verified"
    assert svc.close_attempt(COORD, attempt, "refuted", {}) == "refuted"


def test_verified_attempt_with_a_reproduced_defect_is_freed_for_revision(svc, review_run):
    attempt = verified_with_defect(svc, review_run)
    svc.assign_revision(COORD, attempt)
    stored = svc.ledger.get("Attempt", attempt)
    assert stored["state"] == "open" and stored["claimed_by"] is None
    svc.my_brief(W2, attempt)
    assert svc.submit_candidate(W2, attempt, b"6", "revised", "cat candidate")["revision"] == 2


def test_verified_attempt_without_a_defect_is_neither_refuted_nor_reopened(svc, review_run):
    attempt, _ = in_review(svc, review_run)
    for referee in (R1, R2):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    with pytest.raises(GuardError, match="reproduced defect"):
        svc.close_attempt(COORD, attempt, "refuted", {})
    with pytest.raises(GuardError):
        svc.assign_revision(COORD, attempt)
    assert state(svc, attempt) == "verified"
    assert svc.accept_result(OWNER, attempt, decided("accept it"))["state"] == "accepted"


def test_optional_review_defect_stops_a_zero_review_run(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"7")
    svc.assign_review(COORD, attempt, ["assumptions"])
    svc.my_assignment(R1, attempt)
    assert svc.file_defect(R1, attempt, "the integer is the trace", b"7")["reproduced"] is True
    assert svc.request_check(COORD, attempt)["state"] == "in_review"


def test_traces_and_messages_can_be_read_back(svc):
    run = frozen_run(svc, tier="review")
    attempt = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    svc.my_assignment(R1, attempt)
    svc.my_assignment(R2, attempt)
    trace = b"7\n# the integer equals the trace"
    out = svc.file_defect(R1, attempt, "the integer is the trace", trace)
    defect = svc.ledger.get("Defect", out["defect_id"])
    assert hashlib.sha256(trace).hexdigest() == defect["minimal_trace"]
    for reader in (COORD, OWNER, W1):  # the worker whose attempt it is can see what broke
        assert svc.open_output(reader, defect["minimal_trace"]) == trace
        svc.open_output(reader, defect["reproduce_output"])
    for stranger in (W2, R2):  # another worker, and a peer referee
        with pytest.raises(GuardError):
            svc.open_output(stranger, defect["minimal_trace"])
    (message,) = svc.ledger.query("Message", recipient=attempt)
    assert svc.open_output(COORD, message["content_sha256"]) == b"Try small numbers."
    with pytest.raises(GuardError):
        svc.open_output(W2, message["content_sha256"])
