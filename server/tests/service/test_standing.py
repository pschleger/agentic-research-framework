"""A run whose pack permits it may carry the owner's standing acceptance,
chosen at start_run: the service then accepts each result its check verifies
on the run's scoring target, and records which decision the acceptance rests
on. Everything else the owner decides stays a decision of its own."""
import json
import threading

import pytest

from arf.ledger import GuardError
from arf.ledger.eventstore import recorded_at
from arf.service import SERVICE

from helpers import (CA1, CA2, COORD, OWNER, Clock, candidate, decided, desk_calls, desk_run,
                     desk_says, desk_workspace, frozen_run, proved, publishes, standing_run,
                     submitted, take, waited)

DESK_COMMAND = ["python3", "{checker}", "--n", "{n}", "--candidate", "{candidate}"]

# A branch of the desk pack's target: an even integer below n.
EVEN_TOML = f"""claim_format = "A text file holding one even integer."

[checker]
command = {json.dumps(DESK_COMMAND)}
score_field = "score"

[checker.exit_codes]
0 = "accepted"
1 = "unmet"
3 = "malformed"
"""
EVEN_CHECKER = b"""import argparse, json, re, sys
parser = argparse.ArgumentParser()
parser.add_argument("--n", type=int, required=True)
parser.add_argument("--candidate", required=True)
opts = parser.parse_args()
raw = open(opts.candidate, "rb").read()
if not re.fullmatch(rb"-?[0-9]+\\n?", raw):
    print(json.dumps({"verdict": "malformed"}))
    sys.exit(3)
n = int(raw)
even = n % 2 == 0 and 0 <= n < opts.n
print(json.dumps({"verdict": "even" if even else "unmet", "score": n}))
sys.exit(0 if even else 1)
"""
EVEN_CASES = {"E01": ("8", 0, '{"score": 8}'), "E02": ("7", 1, "{}"), "E03": ("eight", 3, "{}")}


def acceptances(svc, attempt):
    return [e for e in svc.ledger.export()
            if e["op"] == "transition" and e["id"] == attempt and e["to"] == "accepted"]


def start_decision(svc, run):
    (decision,) = svc.ledger.query("Decision", run_id=run["run_id"], action="start_run")
    return decision


def test_a_pack_must_permit_a_standing_acceptance(svc):
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="does not permit a standing acceptance"):
        svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"),
                      standing_acceptance=True)
    assert svc.ledger.export() == before
    with pytest.raises(GuardError, match="standing_acceptance is true or false"):
        svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"),
                      standing_acceptance="yes")
    assert svc.ledger.export() == before


def test_the_start_decision_records_it(svc_desk):
    run = standing_run(svc_desk)
    assert run["standing_acceptance"] is True
    assert svc_desk.ledger.get("Run", run["run_id"])["standing_acceptance"] is True
    decision = start_decision(svc_desk, run)
    assert decision["id"] == run["decision_id"] and decision["standing_acceptance"] is True
    assert svc_desk.run_state(COORD, run["run_id"])["standing_acceptance"] is True

    plain = desk_run(svc_desk, tier="solid")
    assert "standing_acceptance" not in plain
    assert "standing_acceptance" not in svc_desk.ledger.get("Run", plain["run_id"])
    assert "standing_acceptance" not in start_decision(svc_desk, plain)
    assert "standing_acceptance" not in svc_desk.run_state(COORD, plain["run_id"])


def test_a_verified_result_is_accepted_with_the_decision_it_rests_on(svc_desk):
    run = standing_run(svc_desk)
    attempt, checked = proved(svc_desk, run)
    assert checked["verdict"] == "accepted" and checked["state"] == "accepted"
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "accepted"
    (event,) = acceptances(svc_desk, attempt)
    assert event["evidence"] == {"standing_decision": run["decision_id"]}
    assert event["actor"] == {"id": SERVICE.id, "role": "service"}
    assert [d["action"] for d in svc_desk.ledger.query("Decision")] == ["start_run"]
    assert svc_desk.run_state(COORD, run["run_id"])["units"]["verified"] == 1


def test_without_the_owners_choice_accepting_stays_a_decision(svc_desk):
    run = desk_run(svc_desk, tier="solid")
    attempt, checked = proved(svc_desk, run)
    assert checked["state"] == "verified"
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "verified"
    with pytest.raises(GuardError, match="no standing acceptance"):
        svc_desk.ledger.transition(attempt, "accepted",
                                   {"standing_decision": run["decision_id"]}, SERVICE)
    out = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert out["state"] == "accepted"
    assert svc_desk.ledger.get("Decision", out["decision_id"])["action"] == "accept_result"


def branch_definition(root):
    root.mkdir(parents=True)
    (root / "branch.toml").write_text(EVEN_TOML)
    for name, (data, exit_code, expected) in EVEN_CASES.items():
        case = root / "fixtures" / name
        case.mkdir(parents=True)
        (case / "case.toml").write_text(
            'description = "a case"\n'
            'args = ["--n", "10", "--candidate", "{dir}/candidate.txt"]\n'
            f"expected_exit = {exit_code}\n")
        (case / "candidate.txt").write_text(data)
        (case / "expected.json").write_text(expected)


def test_a_branch_targets_result_is_not_accepted_under_it(svc_desk):
    run = standing_run(svc_desk)
    branch_definition(svc_desk.project_dir / "branches" / "even")
    branch = svc_desk.open_branch_target(COORD, run["run_id"], "An even integer below n.",
                                         "special_case", "Parity may help.", "branches/even")
    draft = svc_desk.submit_checker(CA1, branch, EVEN_CHECKER, DESK_COMMAND)
    svc_desk.submit_checker(CA2, branch, EVEN_CHECKER + b"# a copy\n", DESK_COMMAND)
    svc_desk.freeze_checker(OWNER, branch, draft["draft_id"], decided("freeze the branch"))
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run, "u-1", b"8", target_id=branch)
    assert svc_desk.request_check(COORD, attempt)["state"] == "verified"
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "verified"
    assert publishes(svc_desk) == []
    with pytest.raises(GuardError, match="scoring target"):
        svc_desk.ledger.transition(attempt, "accepted",
                                   {"standing_decision": run["decision_id"]}, SERVICE)
    svc_desk.approve_branch(OWNER, branch, decided("approve the branch"))
    out = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert out["state"] == "accepted" and "publication" not in out
    assert f"branch target {branch}" in out["not_published"]
    assert publishes(svc_desk) == []


def test_a_withdrawn_units_verified_result_is_not_accepted(svc_desk):
    """The source withdraws the unit while its check runs: the service waits
    for the beat's answer, and accepts nothing on a withdrawn unit. The owner
    may still accept the result by a decision of their own; it is not
    published."""
    clock = Clock()
    svc_desk.clock = clock
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, beat=[{"print": {"lease": "withdrawn", "reason": "proved elsewhere"},
                               "wait_for": "go"}])
    clock.now += 300
    beating = threading.Thread(target=svc_desk.beat_due)
    checking = threading.Thread(target=svc_desk.request_check, args=(COORD, attempt))
    beating.start()
    try:
        assert waited(lambda: any(c["command"] == "beat" for c in desk_calls(svc_desk)))
        checking.start()
        assert waited(lambda: svc_desk.ledger.get("Attempt", attempt)["state"] == "verified")
        assert checking.is_alive()  # it waits for the beat's answer
    finally:
        (desk_workspace(svc_desk) / "go").touch()
        beating.join(20)
        checking.join(20)
    assert svc_desk.ledger.query("Unit")[0]["state"] == "withdrawn"
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "verified"
    with pytest.raises(GuardError, match="withdrawn"):
        svc_desk.ledger.transition(attempt, "accepted",
                                   {"standing_decision": run["decision_id"]}, SERVICE)
    out = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert out["state"] == "accepted" and out.get("publication") is None
    assert "unit u-1 is withdrawn" in out["not_published"]
    assert publishes(svc_desk) == []
    assert "publication" not in svc_desk.ledger.get("Attempt", attempt)


def test_a_lapsed_units_verified_result_is_accepted_and_published(svc_desk):
    clock = Clock()
    svc_desk.clock = clock
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1", lease={"id": "l-1", "expires_at": recorded_at(clock.now + 100)})
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, beat=[{"print": {"lease": "not_renewed", "reason": "too old"}}],
              publish=[{"print": {"reference": "https://example.invalid/pr/1",
                                  "detail": "opened"}}])
    clock.now += 300
    svc_desk.beat_due()
    assert svc_desk.ledger.query("Unit")[0]["state"] == "lapsed"
    out = svc_desk.request_check(COORD, attempt)
    assert out["state"] == "accepted"
    assert out["publication"]["reference"] == "https://example.invalid/pr/1"
    assert svc_desk.ledger.query("Unit")[0]["state"] == "published"
    assert len(publishes(svc_desk)) == 1


@pytest.mark.parametrize("tool, args", [
    ("end_run", lambda run: (run["run_id"],)),
    ("set_mode", lambda run: (run["run_id"], "hands_on")),
])
def test_other_owner_decisions_still_need_a_decision(svc_desk, tool, args):
    run = standing_run(svc_desk)
    before = svc_desk.ledger.export()
    for decision in (None, {}, {"question": "", "answer": ""}):
        with pytest.raises(GuardError, match="the owner's to decide"):
            getattr(svc_desk, tool)(OWNER, *args(run), decision)
    with pytest.raises(GuardError, match="not a tool for role 'service'"):
        getattr(svc_desk, tool)(SERVICE, *args(run), decided())
    assert svc_desk.ledger.export() == before


def test_the_service_cannot_accept_in_any_other_run(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    before = svc.ledger.export()
    for evidence in ({"standing_decision": run["decision_id"]}, {}, {"standing_decision": 7}):
        with pytest.raises(GuardError, match="standing acceptance"):
            svc.ledger.transition(attempt, "accepted", evidence, SERVICE)
    assert svc.ledger.export() == before
    assert svc.ledger.get("Attempt", attempt)["state"] == "verified"


def test_a_decision_of_another_run_does_not_carry_the_acceptance(svc_desk, monkeypatch):
    first = standing_run(svc_desk)
    second = standing_run(svc_desk)
    # As when the service stops between the check and the acceptance.
    monkeypatch.setattr(svc_desk, "_settle", lambda attempt_id: {})
    attempt, checked = proved(svc_desk, second)
    assert checked["state"] == "verified"
    with pytest.raises(GuardError, match="decision"):
        svc_desk.ledger.transition(attempt, "accepted",
                                   {"standing_decision": first["decision_id"]}, SERVICE)
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "verified"
    svc_desk.ledger.transition(attempt, "accepted",
                               {"standing_decision": second["decision_id"]}, SERVICE)
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "accepted"
