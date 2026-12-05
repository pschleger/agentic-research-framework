"""A unit a run holds is kept alive by its source's beat, which the service
runs outside its lock once the pack's interval has passed. The source may
withdraw the unit, tell the run to take no more units, or not renew the lease,
which then lapses at its end."""
import threading

import pytest

from arf.ledger import FileLedger, GuardError
from arf.ledger.eventstore import recorded_at
from arf.service import LedgerService
from arf.units import DETAIL_LIMIT, QUOTED

from helpers import (COORD, OWNER, W1, Clock, decided, desk_beats, desk_calls, desk_run,
                     desk_says, desk_workspace, take, timing_out, waited)

INTERVAL = 300  # the desk pack's beat_interval_s


@pytest.fixture
def clock(svc_desk):
    clock = Clock()
    svc_desk.clock = clock
    return clock


@pytest.fixture
def run(svc_desk, clock):
    return desk_run(svc_desk, tier="solid")


def lease_ending(clock, after_s):
    return {"id": "lease-u-1", "expires_at": recorded_at(clock.now + after_s)}


def says(lease, reason="", **more):
    return {"print": {"lease": lease, "reason": reason, **more}}


def record(svc, unit_id="u-1"):
    (found,) = svc.ledger.query("Unit", unit=unit_id)
    return found


def beat_after(svc, clock, seconds=INTERVAL):
    clock.now += seconds
    svc.beat_due()


def test_a_beat_runs_when_the_interval_has_passed_and_not_before(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    beat_after(svc_desk, clock, INTERVAL - 1)
    assert desk_beats(svc_desk) == []
    beat_after(svc_desk, clock, 1)
    assert desk_beats(svc_desk) == [{"command": "beat", "unit": "u-1"}]
    svc_desk.beat_due()
    beat_after(svc_desk, clock, INTERVAL - 1)
    assert len(desk_beats(svc_desk)) == 1
    beat_after(svc_desk, clock, 1)
    assert len(desk_beats(svc_desk)) == 2
    assert record(svc_desk)["state"] == "held"


def test_a_renewed_lease_records_nothing(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    before = svc_desk.ledger.export()
    desk_says(svc_desk, beat=[says("held", expires_at=recorded_at(clock.now + 3600)),
                              says("held")])
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock)
    assert len(desk_beats(svc_desk)) == 2
    assert svc_desk.ledger.export() == before


def test_no_held_unit_runs_no_beat(svc_desk, clock):
    plain = desk_run(svc_desk)
    svc_desk.open_attempt(COORD, plain["run_id"], "p1", "direct", "Find it.")
    beat_after(svc_desk, clock)
    assert desk_calls(svc_desk) == []


def test_a_withdrawn_unit_is_marked_and_refuses_further_work(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    attempt = svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
    svc_desk.my_brief(W1, attempt)
    svc_desk.submit_candidate(W1, attempt, b"7", "seven", "cat candidate")
    desk_says(svc_desk, beat=[says("withdrawn", "solved elsewhere " + "x" * 5000)])
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert unit["state"] == "withdrawn" and unit["settled_at"] == recorded_at(clock.now)
    assert unit["reason"].startswith("solved elsewhere") and unit["reason"].endswith("[cut]")
    assert len(unit["reason"]) <= DETAIL_LIMIT
    with pytest.raises(GuardError, match=r"unit u-1 is withdrawn.*solved elsewhere"):
        svc_desk.request_check(COORD, attempt)
    with pytest.raises(GuardError, match=r"unit u-1 is withdrawn.*solved elsewhere") as refused:
        svc_desk.submit_candidate(W1, attempt, b"6", "six", "cat candidate")
    assert QUOTED in str(refused.value)
    with pytest.raises(GuardError, match=r"unit u-1 is withdrawn.*solved elsewhere"):
        svc_desk.open_attempt(COORD, run["run_id"], "u-1", "again", "Prove it.")
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "candidate"
    state = svc_desk.run_state(COORD, run["run_id"])
    assert state["unit"] is None and state["units"]["withdrawn"] == 1
    beat_after(svc_desk, clock)
    assert len(desk_beats(svc_desk)) == 1
    svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))


def test_a_stop_for_everyone_marks_the_run_and_refuses_the_next_unit(svc_desk, clock, run,
                                                                    tmp_path):
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[says("stop", "the desk is closing")])
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert (unit["state"], unit["reason"]) == ("withdrawn", "the desk is closing")
    assert svc_desk.ledger.get("Run", run["run_id"])["stopped"] == "the desk is closing"
    desk_says(svc_desk, next=[{"print": {"unit": None, "retry_after_s": 1}}])
    with pytest.raises(GuardError, match="said to stop.*the desk is closing"):
        svc_desk.next_unit(COORD, run["run_id"])
    assert [c["command"] for c in desk_calls(svc_desk)] == ["next", "beat"]
    assert svc_desk.run_state(COORD, run["run_id"])["stopped"] == "the desk is closing"
    replayed = FileLedger(tmp_path / "replayed")
    replayed.replay(svc_desk.ledger.export())
    assert replayed.get("Run", run["run_id"])["stopped"] == "the desk is closing"
    assert replayed.query("Unit") == svc_desk.ledger.query("Unit")


def test_a_lease_not_renewed_lapses_only_after_its_end(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 400))
    desk_says(svc_desk, beat=[says("not_renewed", "the desk is full")] * 2)
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "held"
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert (unit["state"], unit["reason"]) == ("lapsed", "the desk is full")
    assert unit["settled_at"] == recorded_at(clock.now)
    assert len(desk_beats(svc_desk)) == 2


def test_a_lease_renewed_in_memory_lapses_at_its_renewed_end(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 400))
    desk_says(svc_desk, beat=[says("held", expires_at=recorded_at(clock.now + 1000)),
                              says("not_renewed", "full"), says("not_renewed", "full")])
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock)  # past the recorded end, before the renewed one
    assert record(svc_desk)["state"] == "held"
    assert record(svc_desk)["lease"]["expires_at"] == recorded_at(clock.now - 200)
    beat_after(svc_desk, clock, 400)
    assert record(svc_desk)["state"] == "lapsed"


@pytest.mark.parametrize("answer, why", [
    ({"print": "the desk is down", "exit": 1}, "exited 1"),
    ({"print": "not json"}, "not one JSON object"),
    ({"print": {"lease": "maybe", "reason": ""}}, "not {lease"),
    ({"print": {"lease": "held", "reason": 3}}, "not {lease"),
])
def test_a_beat_that_fails_to_run_counts_as_not_renewed(svc_desk, clock, run, answer, why):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 400))
    desk_says(svc_desk, beat=[answer, answer])
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "held"
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert unit["state"] == "lapsed" and why in unit["reason"]
    assert QUOTED in unit["reason"] and len(unit["reason"]) <= DETAIL_LIMIT


def test_a_unit_without_a_lease_lapses_when_it_is_not_renewed(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=False)
    desk_says(svc_desk, beat=[says("not_renewed", "gone")])
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "lapsed"


def test_a_lapsed_unit_lets_its_open_attempt_finish(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    attempt = svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
    svc_desk.my_brief(W1, attempt)
    desk_says(svc_desk, beat=[says("not_renewed", "the lease ran out")])
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "lapsed"
    svc_desk.submit_candidate(W1, attempt, b"7", "seven", "cat candidate")
    assert svc_desk.request_check(COORD, attempt)["state"] == "verified"
    with pytest.raises(GuardError, match=r"unit u-1 is lapsed.*the lease ran out"):
        svc_desk.open_attempt(COORD, run["run_id"], "u-1", "again", "Prove it.")


def test_the_next_unit_can_be_taken_after_a_lapse(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    desk_says(svc_desk, beat=[says("not_renewed")])
    beat_after(svc_desk, clock)
    take(svc_desk, run, "u-2")
    state = svc_desk.run_state(COORD, run["run_id"])
    assert state["unit"]["id"] == "u-2"
    assert state["units"]["lapsed"] == 1 and state["units"]["taken"] == 2


def test_a_slow_beat_does_not_hold_the_service(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[{**says("held"), "wait_for": "go"}])
    clock.now += INTERVAL
    beating = threading.Thread(target=svc_desk.beat_due)
    beating.start()
    try:
        assert waited(lambda: desk_beats(svc_desk)), "the source had no beat"
        state = svc_desk.run_state(COORD, run["run_id"])
        assert beating.is_alive() and state["unit"]["id"] == "u-1"
        svc_desk.beat_due()  # a beat under way is not run again
        with pytest.raises(GuardError, match="being kept alive"):
            svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
        attempt = svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
        assert attempt and beating.is_alive()
    finally:
        (desk_workspace(svc_desk) / "go").touch()
        beating.join(20)
    assert len(desk_beats(svc_desk)) == 1 and record(svc_desk)["state"] == "held"


def later(svc, clock):
    """A service on the same record, as a later session opens it."""
    return LedgerService(svc.ledger, svc.packs, clock=clock, project_dir=svc.project_dir)


def test_resuming_a_run_beats_at_once(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 400))
    desk_says(svc_desk, beat=[says("held", expires_at=recorded_at(clock.now + 2000)),
                              says("not_renewed", "full")])
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock, 400)  # past the recorded end: the renewed end holds it
    assert record(svc_desk)["state"] == "held" and len(desk_beats(svc_desk)) == 2

    resumed = later(svc_desk, clock)  # a live lease: the beat says held
    state = resumed.run_state(COORD, run["run_id"])
    assert len(desk_beats(svc_desk)) == 3 and state["unit"]["id"] == "u-1"
    resumed.run_state(COORD, run["run_id"])
    resumed.beat_due()
    assert len(desk_beats(svc_desk)) == 3

    desk_says(svc_desk, beat=[says("not_renewed", "full")])
    ended = later(svc_desk, clock)  # only the recorded end is known, and it has passed
    state = ended.run_state(COORD, run["run_id"])
    assert len(desk_beats(svc_desk)) == 4
    assert state["unit"] is None and state["units"]["lapsed"] == 1
    assert record(svc_desk)["state"] == "lapsed"


def test_the_timer_beats_a_unit_this_service_has_not_beaten(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    later(svc_desk, clock).beat_due()
    assert desk_beats(svc_desk) == [{"command": "beat", "unit": "u-1"}]


def test_a_run_holding_a_unit_does_not_end(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    with pytest.raises(GuardError, match="holds unit u-1; hand it back first"):
        svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
    svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))


FAILS = {"print": "the desk is down", "exit": 1}


def test_a_beat_that_cannot_start_counts_as_failed_and_says_why(svc_desk, clock, run,
                                                               monkeypatch):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 400))

    def refused(pack):
        raise GuardError("the workspace is refused")
    monkeypatch.setattr(svc_desk, "workspace_of", refused)
    beat_after(svc_desk, clock)
    assert desk_beats(svc_desk) == [] and record(svc_desk)["state"] == "held"
    failed = svc_desk.run_state(COORD, run["run_id"])["unit"]["beat_failed"]
    assert failed["times"] == 1 and "the workspace is refused" in failed["why"]
    beat_after(svc_desk, clock)  # the second failure in a row, past the lease's end
    unit = record(svc_desk)
    assert unit["state"] == "lapsed" and "the workspace is refused" in unit["reason"]


def test_a_beat_that_answers_clears_the_failures(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[FAILS, says("held")])
    beat_after(svc_desk, clock)
    assert svc_desk.run_state(COORD, run["run_id"])["unit"]["beat_failed"]["times"] == 1
    beat_after(svc_desk, clock)
    assert svc_desk.run_state(COORD, run["run_id"])["unit"]["beat_failed"] is None


def test_one_failed_beat_past_the_end_does_not_lapse_the_unit(svc_desk, clock, run):
    """A source that cannot be reached once, after the lease's recorded end,
    may still hold the lease: the unit lapses at the second failure in a
    row. An answer in between starts the count again."""
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    desk_says(svc_desk, beat=[FAILS, says("held"), FAILS, FAILS])
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "held"
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "held"
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "lapsed"


def test_a_lease_not_renewed_lapses_at_once_past_its_end(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    desk_says(svc_desk, beat=[says("not_renewed", "too old")])
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "lapsed"


def test_an_end_that_is_not_a_time_does_not_replace_the_leases_end(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 1000))
    desk_says(svc_desk, beat=[says("held", expires_at="soon"), says("not_renewed", "full")])
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock)  # before the recorded end
    assert record(svc_desk)["state"] == "held"


def test_a_reason_the_service_wrote_is_not_given_as_the_sources(svc_desk, clock, run):
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    desk_says(svc_desk, beat=[FAILS, FAILS])
    beat_after(svc_desk, clock)
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert unit["state"] == "lapsed" and unit["reason_from"] == "service"
    with pytest.raises(GuardError, match="the service's reason") as refused:
        svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
    message = str(refused.value)
    assert "the source's reason" not in message and "exited 1" in message
    assert QUOTED in message  # what the source printed is still quoted


def test_a_stop_is_kept_when_the_unit_cannot_be_withdrawn(svc_desk, clock, run, monkeypatch):
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[says("stop", "closing"), says("stop", "closing")])
    real = svc_desk.ledger.update

    def fails(kind, entity_id, changes, actor):
        if kind == "Unit":
            raise RuntimeError("the disk is full")
        return real(kind, entity_id, changes, actor)
    monkeypatch.setattr(svc_desk.ledger, "update", fails)
    beat_after(svc_desk, clock)
    assert svc_desk.ledger.get("Run", run["run_id"])["stopped"] == "closing"
    assert record(svc_desk)["state"] == "held"
    with pytest.raises(GuardError, match="said to stop"):
        svc_desk.next_unit(COORD, run["run_id"])
    monkeypatch.setattr(svc_desk.ledger, "update", real)
    beat_after(svc_desk, clock)
    assert (record(svc_desk)["state"], record(svc_desk)["reason"]) == ("withdrawn", "closing")
    assert svc_desk.ledger.get("Run", run["run_id"])["stopped"] == "closing"


def test_the_owner_ends_a_stopped_run(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[says("stop", "closing")])
    beat_after(svc_desk, clock)
    ended = svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))
    assert svc_desk.ledger.get("Run", run["run_id"])["state"] == "ended"
    assert ended["instances"] == 1


def test_a_closed_service_beats_nothing(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    before = svc_desk.ledger.export()
    svc_desk.close()
    clock.now += INTERVAL
    svc_desk.beat_due()
    assert desk_beats(svc_desk) == [] and svc_desk.ledger.export() == before


def test_no_revision_is_assigned_on_a_withdrawn_units_attempt(svc_desk, clock, run):
    take(svc_desk, run, "u-1")
    attempt = svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
    svc_desk.my_brief(W1, attempt)
    svc_desk.submit_candidate(W1, attempt, b"7", "seven", "cat candidate")
    assert svc_desk.request_check(COORD, attempt)["state"] == "verified"
    desk_says(svc_desk, beat=[says("withdrawn", "solved elsewhere")])
    beat_after(svc_desk, clock)
    before = svc_desk.ledger.export()
    with pytest.raises(GuardError, match="unit u-1 is withdrawn.*solved elsewhere"):
        svc_desk.assign_revision(COORD, attempt)
    assert svc_desk.ledger.export() == before


def test_a_beat_that_does_not_answer_in_time_counts_as_failed(svc_desk, packs_root, clock,
                                                              monkeypatch):
    """The pack's limit is the one the beat runs under, and a beat cut at it
    counts as failed."""
    manifest = packs_root / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace("timeout_s = 120\n", "timeout_s = 5\n"))
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1", lease=lease_ending(clock, 100))
    limits = timing_out(monkeypatch, "beat")
    beat_after(svc_desk, clock)
    assert record(svc_desk)["state"] == "held"
    failed = svc_desk.run_state(COORD, run["run_id"])["unit"]["beat_failed"]
    assert failed["times"] == 1 and "timed out after 5s" in failed["why"]
    assert svc_desk._unit_calls == {}
    beat_after(svc_desk, clock)
    unit = record(svc_desk)
    assert unit["state"] == "lapsed" and unit["reason_from"] == "service"
    assert "timed out after 5s" in unit["reason"]
    assert limits == [5, 5]

