"""Timeboxes: an open attempt past its time expires."""
import pytest

from arf.ledger import FileLedger, GuardError
from arf.service import LedgerService

from helpers import COORD, EXEC_PATH, W1, claimed, frozen_run, state


class Clock:
    def __init__(self, now=1000.0):
        self.now = now

    def __call__(self):
        return self.now


@pytest.fixture
def clock():
    return Clock()


@pytest.fixture
def timed(tmp_path, registry, clock):
    return LedgerService(FileLedger(tmp_path / "timed-ledger"), registry, clock=clock,
                         exec_path=EXEC_PATH)


def test_open_attempt_stores_the_deadline_and_the_brief_returns_it(timed):
    run = frozen_run(timed)
    attempt = claimed(timed, run, timebox_minutes=10)
    assert timed.ledger.get("Attempt", attempt)["expires_at"] == 1600.0
    brief = timed.my_brief(W1, attempt)
    assert (brief["timebox_minutes"], brief["expires_at"]) == (10, 1600.0)


def test_open_attempt_past_its_timebox_expires(timed, clock):
    run = frozen_run(timed)
    attempt = claimed(timed, run, timebox_minutes=10)
    clock.now = 1601.0
    assert timed.expire_due() == [attempt]
    assert state(timed, attempt) == "expired"
    with pytest.raises(GuardError):
        timed.submit_candidate(W1, attempt, b"7", "the integer", "cat candidate")


def test_attempt_within_its_timebox_is_left(timed, clock):
    run = frozen_run(timed)
    attempt = claimed(timed, run, timebox_minutes=10)
    clock.now = 1599.0
    assert timed.expire_due() == []
    assert state(timed, attempt) == "open"


def test_submitted_attempt_does_not_expire(timed, clock):
    run = frozen_run(timed)
    attempt = claimed(timed, run, timebox_minutes=10)
    timed.submit_candidate(W1, attempt, b"7", "the integer", "cat candidate")
    clock.now = 99999.0
    assert timed.expire_due() == []
    assert state(timed, attempt) == "candidate"


def test_no_timebox_never_expires(timed, clock):
    run = frozen_run(timed)
    attempt = claimed(timed, run)
    assert timed.ledger.get("Attempt", attempt)["expires_at"] is None
    assert timed.my_brief(W1, attempt)["timebox_minutes"] is None
    clock.now = 10**9
    assert timed.expire_due() == []
    assert state(timed, attempt) == "open"


def test_expiry_replays(timed, clock, tmp_path):
    run = frozen_run(timed)
    attempt = claimed(timed, run, timebox_minutes=1)
    clock.now = 2000.0
    timed.expire_due()
    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(timed.ledger.export())
    assert fresh.get("Attempt", attempt)["state"] == "expired"
    assert fresh.export() == timed.ledger.export()



@pytest.mark.parametrize("bad", ["10", True, 0, -5, float("nan"), float("inf"), [1]],
                         ids=repr)
def test_bad_timebox_is_refused(timed, bad):
    run = frozen_run(timed)
    before = timed.ledger.export()
    with pytest.raises(GuardError, match="timebox_minutes"):
        timed.open_attempt(COORD, run["run_id"], "i1", "direct", "b", timebox_minutes=bad)
    assert timed.ledger.export() == before
