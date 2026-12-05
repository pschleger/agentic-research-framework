"""A check runs its checker outside the service's lock: other calls answer
while it runs, and a held unit's beat goes on, so a long check does not cost
the lease. Checks run one at a time, and none runs beside a command of its
run's source other than a beat, or beside its run's publish step. What the
check was about is confirmed under the lock before its result is recorded."""
import threading

import pytest

from arf import service as service_module
from arf.ledger import GuardError
from arf.ledger.eventstore import recorded_at

from helpers import (COORD, OWNER, W1, W2, Clock, candidate, claimed, decided, desk_beats,
                     desk_calls, desk_says, frozen_run, publishes, standing_run, submitted,
                     take)

INTERVAL = 300  # the desk pack's beat_interval_s


class Gate:
    """Holds each check at its start until `go` is set, and counts the checks
    started and the most that ran at once."""

    def __init__(self, monkeypatch):
        self.started = threading.Event()
        self.go = threading.Event()
        self.calls = self.running = self.most = 0
        self._count = threading.Lock()
        real = service_module.run_check

        def held(*args, **kwargs):
            with self._count:
                self.calls += 1
                self.running += 1
                self.most = max(self.most, self.running)
            self.started.set()
            try:
                assert self.go.wait(20), "the test did not let the check go on"
                return real(*args, **kwargs)
            finally:
                with self._count:
                    self.running -= 1
        monkeypatch.setattr(service_module, "run_check", held)


class Watched(threading.Condition):
    """The service's condition, telling the test when a call waits on it."""

    def __init__(self, lock):
        super().__init__(lock)
        self.waiting = threading.Event()

    def wait(self, timeout=None):
        self.waiting.set()
        return super().wait(timeout)


class Call:
    """A call run in a thread of its own; `answer` or `error` once it ends."""

    def __init__(self, fn, *args):
        self.answer = self.error = None
        self.thread = threading.Thread(target=self._run, args=(fn, args))
        self.thread.start()

    def _run(self, fn, args):
        try:
            self.answer = fn(*args)
        except BaseException as exc:  # noqa: BLE001 - handed to the test
            self.error = exc

    def ended(self, seconds=20):
        self.thread.join(seconds)
        return not self.thread.is_alive()


def answered(fn, *args):
    """What `fn(*args)` answers, from a thread of its own that must end
    within ten seconds: a call held up by a running check fails the test
    instead of hanging it."""
    call = Call(fn, *args)
    assert call.ended(10), f"{getattr(fn, '__name__', fn)} did not answer while a check ran"
    if call.error is not None:
        raise call.error
    return call.answer


@pytest.fixture
def clock(svc_desk):
    clock = Clock()
    svc_desk.clock = clock
    return clock


@pytest.fixture
def gate(monkeypatch):
    return Gate(monkeypatch)


def says(lease, reason=""):
    return {"print": {"lease": lease, "reason": reason}}


def test_a_beat_runs_while_a_check_runs(svc_desk, clock, gate):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = candidate(svc_desk, run)
    check = Call(svc_desk.request_check, COORD, attempt)
    try:
        assert gate.started.wait(10)
        clock.now += INTERVAL
        answered(svc_desk.beat_due)
        assert len(desk_beats(svc_desk)) == 1
        assert svc_desk.ledger.query("Unit")[0]["state"] == "held"
    finally:
        gate.go.set()
        assert check.ended()
    assert check.error is None and check.answer["verdict"] == "accepted"
    assert check.answer["state"] == "accepted"


def test_other_calls_answer_while_a_check_runs(svc_desk, clock, gate):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1", lease={"id": "l-1", "expires_at": recorded_at(clock.now + 100)})
    attempt = candidate(svc_desk, run)
    desk_says(svc_desk, beat=[says("not_renewed", "the lease ran out")])
    clock.now += INTERVAL
    svc_desk.beat_due()
    assert svc_desk.ledger.query("Unit")[0]["state"] == "lapsed"
    check = Call(svc_desk.request_check, COORD, attempt)
    try:
        assert gate.started.wait(10)
        state = answered(svc_desk.run_state, COORD, run["run_id"])
        assert state["attempts"][0]["state"] == "candidate"
        assert answered(svc_desk.query, COORD, "Unit", ["state"])[0]["state"] == "lapsed"
        with pytest.raises(GuardError, match=f"attempt {attempt} is being checked"):
            answered(svc_desk.next_unit, COORD, run["run_id"])
        with pytest.raises(GuardError, match=f"attempt {attempt} is being checked"):
            answered(svc_desk.end_run, OWNER, run["run_id"], decided("end the run"))
        with pytest.raises(GuardError, match=f"a check of attempt {attempt} is running"):
            answered(svc_desk.request_check, COORD, attempt)
        assert gate.calls == 1
    finally:
        gate.go.set()
        assert check.ended()
    assert check.error is None and check.answer["state"] == "accepted"
    assert [c["command"] for c in desk_calls(svc_desk)] == ["next", "beat", "publish"]
    with pytest.raises(GuardError, match="a check needs a candidate"):
        svc_desk.request_check(COORD, attempt)


def test_ending_a_run_is_refused_while_a_check_runs(svc_desk, gate):
    run = standing_run(svc_desk, tier="plain")
    attempt = submitted(svc_desk, run, b"7", instance="p1")
    check = Call(svc_desk.request_check, COORD, attempt)
    try:
        assert gate.started.wait(10)
        with pytest.raises(GuardError, match="being checked"):
            answered(svc_desk.end_run, OWNER, run["run_id"], decided("end the run"))
        assert svc_desk.ledger.get("Run", run["run_id"])["state"] == "open"
    finally:
        gate.go.set()
        assert check.ended()
    assert check.error is None and check.answer["state"] == "accepted"
    svc_desk.end_run(OWNER, run["run_id"], decided("end the run"))


@pytest.mark.parametrize("kind", ["request_check", "self_check"])
def test_a_withdrawal_during_a_check_leaves_its_result_unrecorded(svc_desk, clock, gate, kind):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    if kind == "request_check":
        attempt = candidate(svc_desk, run)
        check = Call(svc_desk.request_check, COORD, attempt)
    else:
        attempt = claimed(svc_desk, run, "u-1")
        check = Call(svc_desk.self_check, W1, attempt, b"7")
    before = svc_desk.ledger.get("Attempt", attempt)
    try:
        assert gate.started.wait(10)
        desk_says(svc_desk, beat=[says("withdrawn", "proved elsewhere")])
        clock.now += INTERVAL
        answered(svc_desk.beat_due)
        assert svc_desk.ledger.query("Unit")[0]["state"] == "withdrawn"
    finally:
        gate.go.set()
        assert check.ended()
    assert isinstance(check.error, GuardError)
    assert "unit u-1 is withdrawn" in str(check.error) and "proved elsewhere" in str(check.error)
    assert "not recorded" in str(check.error)
    assert svc_desk.ledger.get("Attempt", attempt) == before
    assert svc_desk.ledger.query("CheckRun") == []
    assert svc_desk.ledger.query("Artifact", kind="check_output") == []
    assert svc_desk.ledger.query("Artifact", kind="self_check_output") == []
    assert publishes(svc_desk) == []
    assert not [e for e in svc_desk.ledger.export()
                if e["op"] == "transition" and e["to"] == "accepted"]


def test_a_run_ended_during_a_check_is_not_reached(svc_desk, gate, monkeypatch):
    """What a check confirms before it records: here the run, ended as the
    service's record would show it had the owner ended it meanwhile."""
    run = standing_run(svc_desk, tier="plain")
    attempt = submitted(svc_desk, run, b"7", instance="p1")
    check = Call(svc_desk.request_check, COORD, attempt)
    try:
        assert gate.started.wait(10)
        with svc_desk._lock:
            svc_desk.ledger.update("Run", run["run_id"], {"state": "ended"}, OWNER)
    finally:
        gate.go.set()
        assert check.ended()
    assert isinstance(check.error, GuardError)
    assert f"run {run['run_id']} has ended" in str(check.error)
    assert "not recorded" in str(check.error)
    assert svc_desk.ledger.query("CheckRun") == []
    assert svc_desk.ledger.get("Attempt", attempt)["state"] == "candidate"


def test_checks_run_one_at_a_time(svc, gate):
    watched = Watched(svc._lock)
    svc._source_free = watched
    run = frozen_run(svc)
    first = submitted(svc, run, b"7", instance="i1")
    second = claimed(svc, run, "i3", worker=W2)
    checking = Call(svc.request_check, COORD, first)
    try:
        assert gate.started.wait(10)
        self_checking = Call(svc.self_check, W2, second, b"6")
        assert watched.waiting.wait(10), "the second check did not wait for the first"
        assert gate.calls == 1
    finally:
        gate.go.set()
        assert checking.ended() and self_checking.ended()
    assert checking.error is None and checking.answer["state"] == "verified"
    assert self_checking.error is None and self_checking.answer["verdict"] == "accepted"
    assert (gate.calls, gate.most) == (2, 1)


def test_a_self_check_on_a_withdrawn_unit_is_refused(svc_desk, clock):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = claimed(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[says("withdrawn", "proved elsewhere")])
    clock.now += INTERVAL
    svc_desk.beat_due()
    with pytest.raises(GuardError, match=r"unit u-1 is withdrawn.*proved elsewhere"):
        svc_desk.self_check(W1, attempt, b"7")
    assert svc_desk.ledger.query("Artifact", kind="self_check_output") == []
