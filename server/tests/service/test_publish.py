"""A pack may name a publish step: after an attempt is accepted, under the
owner's standing decision or by a decision of theirs, the service runs it
once, outside its lock, and records the publication on the attempt. A
publication is decided by the reference the command reports."""
import threading

import pytest

from arf.ledger import FileLedger, GuardError
from arf.ledger.eventstore import recorded_at
from arf.publish import QUOTED, REFERENCE_LIMIT
from arf.service import SERVICE
from arf.units import DETAIL_LIMIT

from arf.tools import TOOLS

from helpers import (COORD, OWNER, R1, W2, Clock, candidate, decided, desk_calls, desk_env,
                     desk_run, desk_says, desk_workspace, frozen_run, proved, publishes,
                     standing_run, submitted, take, timing_out, waited)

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
    (says(f"  {PR}\n"), 0),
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
    (says(" \n\t", "nothing published"), "nothing published"),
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


def test_a_lapsed_units_result_settled_elsewhere_withdraws_the_unit(svc_desk):
    clock = Clock()
    svc_desk.clock = clock
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1", lease={"id": "l-1", "expires_at": recorded_at(clock.now + 100)})
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, beat=[{"print": {"lease": "not_renewed", "reason": "too old"}}],
              publish=[says(None, "the desk says it is not open", settled="not_open")])
    clock.now += 300
    svc_desk.beat_due()
    assert unit_state(svc_desk) == "lapsed"
    out = svc_desk.request_check(COORD, attempt)
    assert out["publication"]["settled"] == "not_open"
    (record,) = svc_desk.ledger.query("Unit")
    assert (record["state"], record["reason"], record["reason_from"]) == (
        "withdrawn", "not_open", "source")
    with pytest.raises(GuardError, match="withdrawn"):
        svc_desk.publish_again(COORD, attempt)
    assert len(publishes(svc_desk)) == 1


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


def test_the_publish_step_is_told_it_may_run_again():
    description = TOOLS["publish_again"].description
    assert "already" in description and "reference" in description
    standing = TOOLS["start_run"].input_schema["properties"]["standing_acceptance"]
    assert "only when the owner's decision named it" in standing["description"]


def test_a_unit_takes_one_accepted_result(svc_desk):
    run = standing_run(svc_desk)
    first, checked = proved(svc_desk, run)  # the publication reports no reference
    assert checked["state"] == "accepted" and unit_state(svc_desk) == "held"
    with pytest.raises(GuardError, match=f"attempt {first} on unit u-1 is accepted.*publish_again"):
        svc_desk.open_attempt(COORD, run["run_id"], "u-1", "again", "Prove it.")
    assert len(svc_desk.ledger.query("Attempt")) == 1


def test_of_two_verified_results_on_a_unit_one_is_accepted(svc_desk, monkeypatch):
    run = standing_run(svc_desk)
    with monkeypatch.context() as patched:  # as when the service stops after each check
        patched.setattr(svc_desk, "_settle", lambda attempt_id: {})
        first, _ = proved(svc_desk, run)
        second = candidate(svc_desk, run, "u-1", b"5")
        assert svc_desk.request_check(COORD, second)["state"] == "verified"
    desk_says(svc_desk, publish=[says(None, "not yet")])
    assert svc_desk._settle(first)["state"] == "accepted"
    out = svc_desk._settle(second)
    assert out["state"] == "verified" and f"accepted result (attempt {first})" in out["not_accepted"]
    assert svc_desk.ledger.get("Attempt", second)["state"] == "verified"
    with pytest.raises(GuardError, match=f"accepted result \\(attempt {first}\\)"):
        svc_desk.accept_result(OWNER, second, decided("accept it"))
    with pytest.raises(GuardError, match="is accepted"):
        svc_desk.assign_revision(COORD, second)
    assert [c["content"] for c in publishes(svc_desk)] == ["7"]


def test_the_owner_accepts_one_result_per_unit(svc_desk):
    run = desk_run(svc_desk, tier="solid")
    first, _ = proved(svc_desk, run)
    second = candidate(svc_desk, run, "u-1", b"5")
    svc_desk.request_check(COORD, second)
    svc_desk.accept_result(OWNER, first, decided("accept it"))
    with pytest.raises(GuardError, match="accepted result"):
        svc_desk.accept_result(OWNER, second, decided("accept it"))


def test_a_failed_publication_is_not_run_again_by_the_service(svc_desk):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run)
    assert publication(svc_desk, attempt)["reference"] is None
    assert "publication" not in svc_desk._settle(attempt)
    assert len(publishes(svc_desk)) == 1


def test_a_result_verified_as_the_owner_ends_the_run_is_not_accepted(svc_desk, monkeypatch):
    """The owner ends the run between the check that verifies a result and
    its settling: nothing is accepted or published."""
    run = standing_run(svc_desk, tier="plain")
    attempt = submitted(svc_desk, run, b"7", instance="p1")
    settle = svc_desk._settle

    def ended_first(attempt_id):
        svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
        return settle(attempt_id)
    monkeypatch.setattr(svc_desk, "_settle", ended_first)
    out = svc_desk.request_check(COORD, attempt)
    assert out["state"] == "verified" and "has ended" in out["not_accepted"]
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "verified"
    assert publishes(svc_desk) == []


def test_a_check_waits_for_its_runs_publication(svc_desk):
    """A second result's check waits for the first one's publication, and
    the run does not end while that publication runs."""
    run = standing_run(svc_desk, tier="plain")
    desk_says(svc_desk, publish=[{**says(PR), "wait_for": "go"}])
    first = submitted(svc_desk, run, b"7", instance="p1")
    second = submitted(svc_desk, run, b"6", instance="p1", worker=W2)
    answers = {}
    checks = [threading.Thread(target=lambda a=a: answers.update({a: svc_desk.request_check(
        COORD, a)})) for a in (first, second)]
    checks[0].start()
    try:
        assert waited(lambda: publishes(svc_desk)), "the first publication did not start"
        checks[1].start()
        with pytest.raises(GuardError, match="being published"):
            svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
        assert svc_desk.ledger.get("Attempt", second)["state"] == "candidate"
        assert svc_desk.ledger.query("CheckRun", attempt_id=second) == []
    finally:
        (desk_workspace(svc_desk) / "go").touch()
        for check in checks:
            check.join(20)
    assert answers[first]["publication"]["reference"] == PR
    assert answers[second]["verdict"] == "accepted"
    assert len(publishes(svc_desk)) == 2


def test_a_run_does_not_end_while_a_lapsed_units_publication_runs(svc_desk):
    clock = Clock()
    svc_desk.clock = clock
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1", lease={"id": "l-1", "expires_at": recorded_at(clock.now + 100)})
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, beat=[{"print": {"lease": "not_renewed", "reason": "too old"}}],
              publish=[{**says(PR), "wait_for": "go"}])
    clock.now += 300
    svc_desk.beat_due()
    assert unit_state(svc_desk) == "lapsed"
    checking = threading.Thread(target=svc_desk.request_check, args=(COORD, attempt))
    checking.start()
    try:
        assert waited(lambda: publishes(svc_desk)), "the publish step did not run"
        with pytest.raises(GuardError, match="being published"):
            svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
        assert svc_desk.ledger.get("Run", run["run_id"])["state"] == "open"
    finally:
        (desk_workspace(svc_desk) / "go").touch()
        checking.join(20)
    assert unit_state(svc_desk) == "published"
    svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))


def test_a_handed_back_units_result_is_not_accepted_under_the_standing_decision(svc_desk,
                                                                               monkeypatch):
    run = standing_run(svc_desk)
    with monkeypatch.context() as patched:
        patched.setattr(svc_desk, "_settle", lambda attempt_id: {})
        attempt, _ = proved(svc_desk, run)
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
    out = svc_desk._settle(attempt)
    assert out["state"] == "verified" and "handed_back" in out["not_accepted"]
    with pytest.raises(GuardError, match="handed_back"):
        svc_desk.ledger.transition(attempt, "accepted", {"standing_decision": run["decision_id"]},
                                   SERVICE)
    accepted = svc_desk.accept_result(OWNER, attempt, decided("accept it"))
    assert accepted["state"] == "accepted" and "publication" not in accepted
    assert "unit u-1 is handed_back" in accepted["not_published"]
    assert publishes(svc_desk) == []


def test_a_publication_that_could_not_be_recorded_is_still_answered(svc_desk, monkeypatch):
    run = standing_run(svc_desk)
    real = svc_desk.ledger.update

    def fails(kind, entity_id, changes, actor):
        if "publication" in changes:
            raise RuntimeError("the disk is full")
        return real(kind, entity_id, changes, actor)
    monkeypatch.setattr(svc_desk.ledger, "update", fails)
    attempt, checked = proved(svc_desk, run, publish=[says(PR)])
    assert (checked["verdict"], checked["state"]) == ("accepted", "accepted")
    shown = checked["publication"]
    assert shown["recorded"] is False and shown["reference"] == PR
    assert "the disk is full" in shown["detail"] and "publish_again" in shown["detail"]
    assert publication(svc_desk, attempt) is None and unit_state(svc_desk) == "held"
    monkeypatch.setattr(svc_desk.ledger, "update", real)
    desk_says(svc_desk, publish=[says(PR, "found the one already published")])
    assert svc_desk.publish_again(COORD, attempt)["publication"]["reference"] == PR
    assert unit_state(svc_desk) == "published"


def test_a_publish_step_that_times_out_is_recorded_as_failed(svc_desk, packs_root,
                                                             monkeypatch):
    """The pack's limit is the one the publish step runs under, and a step cut
    at it is recorded as failed."""
    manifest = packs_root / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        "timeout_s = 600\n\n[workspace]", "timeout_s = 1\n\n[workspace]"))
    run = standing_run(svc_desk)
    limits = timing_out(monkeypatch, "publish")
    attempt, checked = proved(svc_desk, run)
    assert limits == [1]
    recorded = publication(svc_desk, attempt)
    assert (recorded["reference"], recorded["exit"]) == (None, None)
    assert "timed out" in recorded["detail"] and checked["state"] == "accepted"
    assert unit_state(svc_desk) == "held"


def test_source_and_publish_commands_run_with_their_own_environment(svc_desk, packs_root,
                                                                     monkeypatch):
    monkeypatch.setenv("ARF_SOURCE_TOKEN", "s")
    monkeypatch.setenv("ARF_PUBLISH_TOKEN", "p")
    manifest = packs_root / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'reasons = ["too_hard", "other"]', 'reasons = ["too_hard", "other"]\nenv = ["ARF_SOURCE_TOKEN"]')
        .replace("timeout_s = 600\n\n[workspace]",
                 'timeout_s = 600\nenv = ["ARF_PUBLISH_TOKEN"]\n\n[workspace]'))
    run = standing_run(svc_desk)
    proved(svc_desk, run, publish=[says(PR)])
    for command in ("precondition", "next"):
        names = desk_env(svc_desk, command)
        assert "ARF_SOURCE_TOKEN" in names
        assert not {"HOME", "ARF_PUBLISH_TOKEN"} & set(names), command
    names = desk_env(svc_desk, "publish")
    assert "ARF_PUBLISH_TOKEN" in names and not {"HOME", "ARF_SOURCE_TOKEN"} & set(names)


def test_publishing_again_is_refused_once_the_run_has_ended(svc_desk, monkeypatch):
    """The owner ends the run after the tool's own check that the run is open
    and before the publish step is decided under the lock."""
    run = standing_run(svc_desk, tier="plain")
    attempt = submitted(svc_desk, run, b"7", instance="p1")
    assert svc_desk.request_check(COORD, attempt)["publication"]["reference"] is None
    serving = svc_desk._serving

    def ended_first():
        monkeypatch.setattr(svc_desk, "_serving", serving)
        svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
        return serving()
    monkeypatch.setattr(svc_desk, "_serving", ended_first)
    desk_says(svc_desk, publish=[says(PR)])
    with pytest.raises(GuardError, match="has ended"):
        svc_desk.publish_again(COORD, attempt)
    assert svc_desk.ledger.get("Run", run["run_id"])["state"] == "ended"
    assert len(publishes(svc_desk)) == 1 and publication(svc_desk, attempt)["reference"] is None


def test_ending_a_run_that_holds_an_unpublished_accepted_result_names_both_ways_out(svc_desk):
    run = standing_run(svc_desk)
    attempt, _ = proved(svc_desk, run)  # the publication reports no reference
    with pytest.raises(GuardError) as refused:
        svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
    message = str(refused.value)
    assert f"attempt {attempt}" in message and "publish_again" in message
    assert "release_unit" in message and "gives the publication up" in message
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "other")
    svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))


def test_ending_a_run_that_holds_a_unit_names_release_unit(svc_desk):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    with pytest.raises(GuardError) as refused:
        svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
    assert "release_unit" in str(refused.value) and "publish_again" not in str(refused.value)


def test_a_referee_learns_nothing_of_the_settling_its_review_triggers(svc_desk, packs_root):
    manifest = packs_root / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace("required = 0", "required = 1"))
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run)
    svc_desk.assign_review(COORD, attempt, ["arithmetic"])
    assert svc_desk.request_check(COORD, attempt)["state"] == "in_review"
    desk_says(svc_desk, publish=[says(PR)])
    svc_desk.my_assignment(R1, attempt)
    review_id = svc_desk.submit_review(R1, attempt, "pass")
    assert isinstance(review_id, str)  # no state, no publication
    assert svc_desk.ledger.get("Review", review_id)["result"] == "pass"
    shown = svc_desk.run_state(COORD, run["run_id"])
    (row,) = [a for a in shown["attempts"] if a["id"] == attempt]
    assert row["state"] == "accepted" and row["publication"]["reference"] == PR
    assert unit_state(svc_desk) == "published"


def test_a_reason_from_a_settling_a_review_triggers_is_logged(svc_desk, packs_root, caplog):
    manifest = packs_root / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace("required = 0", "required = 1"))
    clock = Clock()
    svc_desk.clock = clock
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run)
    svc_desk.assign_review(COORD, attempt, ["arithmetic"])
    svc_desk.request_check(COORD, attempt)
    desk_says(svc_desk, beat=[{"print": {"lease": "withdrawn", "reason": "proved elsewhere"}}])
    clock.now += 300
    svc_desk.beat_due()  # the unit is withdrawn before the review completes
    assert unit_state(svc_desk) == "withdrawn"
    svc_desk.my_assignment(R1, attempt)
    with caplog.at_level("INFO", logger="arf.service"):
        review_id = svc_desk.submit_review(R1, attempt, "pass")
    assert isinstance(review_id, str)
    assert any(attempt in r.getMessage() and "not_accepted" in r.getMessage()
               for r in caplog.records)
