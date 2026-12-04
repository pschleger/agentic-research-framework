"""A pack may name a publish step: after an attempt is accepted, under the
owner's standing decision or by a decision of theirs, the service runs it
once, outside its lock, and records the publication on the attempt. A
publication is decided by the reference the command reports."""
import threading

import pytest

from arf.ledger import FileLedger, GuardError
from arf.publish import QUOTED, REFERENCE_LIMIT
from arf.service import SERVICE
from arf.units import DETAIL_LIMIT

from helpers import (COORD, OWNER, candidate, decided, desk_calls, desk_run, desk_says,
                     desk_workspace, frozen_run, proved, publishes, standing_run, submitted, take,
                     waited)

PR = "https://example.invalid/pull/7"


def says(reference=None, detail="", **more):
    return {"print": {"reference": reference, "detail": detail, **more}}


def unit_state(svc, unit_id="u-1"):
    (found,) = svc.ledger.query("Unit", unit=unit_id)
    return found["state"]


def publication(svc, attempt):
    return svc.ledger.get("Attempt", attempt).get("publication")


def test_an_accepted_result_is_published_once(svc_desk):
    run = standing_run(svc_desk)
    attempt, checked = proved(svc_desk, run, data=b"7", publish=[says(PR, "opened the pull request")])
    assert checked["state"] == "accepted"
    recorded = publication(svc_desk, attempt)
    assert recorded == {"at": recorded["at"], "reference": PR, "detail": "opened the pull request",
                        "exit": 0, "settled": None}
    assert recorded["at"].endswith("Z")
    assert checked["publication"] == {**recorded, "quoted": QUOTED}
    (call,) = publishes(svc_desk)
    assert (call["unit"], call["content"]) == ("u-1", "7")
    assert unit_state(svc_desk) == "published"
    state = svc_desk.run_state(COORD, run["run_id"])
    (shown,) = state["attempts"]
    assert shown["state"] == "accepted" and shown["publication"] == {**recorded, "quoted": QUOTED}
    assert state["unit"] is None and state["units"]["published"] == 1
    take(svc_desk, run, "u-2")  # the unit is settled: the next is taken
    assert len(publishes(svc_desk)) == 1


@pytest.mark.parametrize("answer, exit_code", [
    ({"print": {"reference": PR, "detail": "opened, then the cleanup failed"}, "exit": 1}, 1),
    (says(PR), 0),
])
def test_a_reference_decides_whatever_the_exit(svc_desk, answer, exit_code):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run, publish=[answer])
    recorded = publication(svc_desk, attempt)
    assert (recorded["reference"], recorded["exit"]) == (PR, exit_code)
    assert unit_state(svc_desk) == "published"


@pytest.mark.parametrize("answer, why", [
    (says(None, "nothing published"), "nothing published"),
    ({"print": "the desk is down", "exit": 2}, "failed"),
    ({"print": {"reference": 7, "detail": ""}}, "reference"),
    (says("x" * (REFERENCE_LIMIT + 1)), "reference"),
])
def test_a_publish_that_reports_no_reference_is_recorded_as_failed(svc_desk, answer, why):
    run = standing_run(svc_desk)
    attempt, checked = proved(svc_desk, run, publish=[answer])
    assert checked["state"] == "accepted"
    recorded = publication(svc_desk, attempt)
    assert recorded["reference"] is None and recorded["settled"] is None
    assert why in recorded["detail"] and len(recorded["detail"]) <= DETAIL_LIMIT
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "accepted"
    assert unit_state(svc_desk) == "held"
    assert len(publishes(svc_desk)) == 1


def test_what_a_publish_says_is_cut(svc_desk):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run, publish=[says(None, "d" * 5000)])
    detail = publication(svc_desk, attempt)["detail"]
    assert len(detail) <= DETAIL_LIMIT and detail.endswith("[cut]")


def test_publishing_again_runs_the_command_and_records_the_reference(svc_desk):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run)
    assert publication(svc_desk, attempt)["reference"] is None
    desk_says(svc_desk, publish=[says(PR, "found it")])
    out = svc_desk.publish_again(COORD, attempt)
    assert out["attempt_id"] == attempt
    assert out["publication"]["reference"] == PR and out["publication"]["quoted"] == QUOTED
    assert publication(svc_desk, attempt)["reference"] == PR
    assert unit_state(svc_desk) == "published" and len(publishes(svc_desk)) == 2


def test_an_accepted_result_without_a_publication_is_published_again(svc_desk, monkeypatch):
    """As when the service stops between the acceptance and the publication."""
    run = standing_run(svc_desk)
    with monkeypatch.context() as patched:
        patched.setattr(svc_desk, "_settle", lambda attempt_id: {})
        attempt, _ = proved(svc_desk, run)
    svc_desk.ledger.transition(attempt, "accepted", {"standing_decision": run["decision_id"]},
                               SERVICE)
    assert publication(svc_desk, attempt) is None
    desk_says(svc_desk, publish=[says(PR)])
    assert svc_desk.publish_again(COORD, attempt)["publication"]["reference"] == PR
    assert unit_state(svc_desk) == "published"


def test_publishing_again_is_refused_once_a_reference_is_held(svc_desk, svc):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run, publish=[says(PR)])
    before = svc_desk.ledger.export()
    with pytest.raises(GuardError, match="holds a reference"):
        svc_desk.publish_again(COORD, attempt)
    assert svc_desk.ledger.export() == before and len(publishes(svc_desk)) == 1
    with pytest.raises(GuardError, match="not a tool for role 'human_owner'"):
        svc_desk.publish_again(OWNER, attempt)


def test_publishing_again_is_refused_for_a_result_not_accepted(svc_desk, svc):
    plain = desk_run(svc_desk, tier="solid")
    attempt, checked = proved(svc_desk, plain)
    assert checked["state"] == "verified"
    with pytest.raises(GuardError, match="is verified; only an accepted result is published"):
        svc_desk.publish_again(COORD, attempt)
    toy = frozen_run(svc)
    accepted = submitted(svc, toy)
    svc.request_check(COORD, accepted)
    out = svc.accept_result(OWNER, accepted, decided("accept it"))
    assert "publication" not in out
    with pytest.raises(GuardError, match="names no publish step"):
        svc.publish_again(COORD, accepted)
    assert publishes(svc_desk) == []


def test_a_result_settled_elsewhere_withdraws_the_unit(svc_desk):
    run = standing_run(svc_desk)
    elsewhere = says(None, "proved by someone else", settled="proved_elsewhere")
    attempt, checked = proved(svc_desk, run, publish=[elsewhere])
    recorded = publication(svc_desk, attempt)
    assert (recorded["reference"], recorded["settled"]) == (None, "proved_elsewhere")
    (record,) = svc_desk.ledger.query("Unit")
    assert (record["state"], record["reason"]) == ("withdrawn", "proved_elsewhere")
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "accepted"
    with pytest.raises(GuardError, match="withdrawn"):
        svc_desk.publish_again(COORD, attempt)
    take(svc_desk, run, "u-2")


def test_a_settled_answer_with_a_failed_exit_settles_nothing(svc_desk):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run, publish=[{**says(None, "?", settled="proved_elsewhere"), "exit": 1}])
    assert publication(svc_desk, attempt)["settled"] is None
    assert unit_state(svc_desk) == "held"


def test_a_pack_with_a_publish_step_and_no_standing_acceptance_publishes_when_the_owner_accepts(
        svc_desk):
    run = desk_run(svc_desk, tier="solid")
    attempt, checked = proved(svc_desk, run)
    assert checked["state"] == "verified" and publishes(svc_desk) == []
    desk_says(svc_desk, publish=[says(PR)])
    out = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert out["state"] == "accepted" and out["publication"]["reference"] == PR
    assert unit_state(svc_desk) == "published" and len(publishes(svc_desk)) == 1


def test_a_listed_instances_result_is_published_under_its_id(svc_desk):
    run = desk_run(svc_desk)
    attempt = submitted(svc_desk, run, b"7", instance="p1")
    svc_desk.request_check(COORD, attempt)
    desk_says(svc_desk, publish=[says(PR)])
    out = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert out["publication"]["reference"] == PR
    assert publishes(svc_desk)[0]["unit"] == "p1"


def test_a_slow_publish_does_not_hold_the_service(svc_desk):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, publish=[{**says(PR), "wait_for": "go"}])
    answers = []
    checking = threading.Thread(
        target=lambda: answers.append(svc_desk.request_check(COORD, attempt)))
    checking.start()
    try:
        assert waited(lambda: publishes(svc_desk)), "the publish step did not run"
        state = svc_desk.run_state(COORD, run["run_id"])
        assert state["attempts"][0]["state"] == "accepted" and checking.is_alive()
        with pytest.raises(GuardError, match="being published"):
            svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
        with pytest.raises(GuardError, match="being published"):
            svc_desk.publish_again(COORD, attempt)
        svc_desk.clock = lambda: 4_000_000_000.0
        svc_desk.beat_due()  # the run's source is busy: no beat runs
        assert [c["command"] for c in desk_calls(svc_desk)] == ["next", "publish"]
    finally:
        (desk_workspace(svc_desk) / "go").touch()
        checking.join(20)
    assert answers[0]["publication"]["reference"] == PR
    assert unit_state(svc_desk) == "published"


def test_a_publication_replays(svc_desk, tmp_path):
    run = standing_run(svc_desk)
    proved(svc_desk, run, publish=[says(PR)])
    replayed = FileLedger(tmp_path / "replayed")
    replayed.replay(svc_desk.ledger.export())
    for kind in ("Attempt", "Unit", "Decision", "Run"):
        assert replayed.query(kind) == svc_desk.ledger.query(kind)
