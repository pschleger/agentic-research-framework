"""The event-sourced base: a store decides where events go, and the base keeps
the ledger's state, guards and ordering the same for every store."""
import hashlib
import os
import pathlib

import pytest

from arf.ledger import Actor, FileLedger, GuardError
from arf.ledger import eventstore
from arf.ledger.eventstore import EventLedger
from arf.ledger.interface import KINDS

OWNER = Actor("alice", "human_owner")
WORKER = Actor("worker-1", "worker")
WORKER_2 = Actor("worker-2", "worker")
COORD = Actor("coord-1", "coordinator")


class MemoryLedger(EventLedger):
    """Keeps its events in a list, and can be told to refuse every append."""

    def __init__(self, stored=None):
        self.stored = stored if stored is not None else []
        self.refuse = False
        self.projected = []
        super().__init__()

    def _load_events(self):
        return list(self.stored)

    def _append_event(self, event):
        if self.refuse:
            raise OSError("the store refused the event")
        self.stored.append(event)

    def _project(self, event):
        # What the store and the ledger hold at the moment of projection.
        self.projected.append((event, list(self.stored), self.export(),
                               self.get(event["kind"], event["id"])))


def populate(led):
    target = led.create("Target", {"pack": "toy", "version": 1, "role": "scoring",
                                   "statement": "find X", "baseline_rev": "b1"}, OWNER)
    run = led.create("Run", {"scoring_target_id": target, "scoring_target_version": 1,
                             "baseline_rev": "b1", "fixture_rev": "f1", "required_reviews": 0,
                             "pack": "toy", "pack_hash": "p1", "tier": "smoke",
                             "mode": "autonomous"}, OWNER)
    att = led.create("Attempt", {"run_id": run, "target_id": target, "target_version": 1,
                                 "instance": "i1", "route": "r", "claim": "c"}, COORD)
    return target, run, att


def snapshot(led):
    return led.export(), {kind: led.query(kind) for kind in KINDS}


def test_refused_append_changes_nothing():
    led = MemoryLedger()
    target, run, att = populate(led)
    before = snapshot(led)
    led.refuse = True
    operations = [
        lambda: led.create("Target", {"pack": "toy", "version": 2, "role": "scoring",
                                      "statement": "s", "baseline_rev": "b1"}, OWNER),
        lambda: led.claim_attempt(att, WORKER),
        lambda: led.update("Run", run, {"mode": "hands_on"}, OWNER),
        lambda: led.transition(att, "closed", {"blocker_artifact": "abc"}, COORD),
    ]
    for operation in operations:
        with pytest.raises(OSError):
            operation()
    assert snapshot(led) == before
    led.refuse = False
    led.claim_attempt(att, WORKER)  # the ledger keeps working
    assert led.get("Attempt", att)["claimed_by"] == "worker-1"


def test_project_is_called_once_per_event_in_order():
    led = MemoryLedger()
    target, run, att = populate(led)
    led.claim_attempt(att, WORKER)
    led.update("Attempt", att, {"claim": "a better claim"}, WORKER)
    led.release_attempt(att, COORD)
    led.transition(att, "closed", {"blocker_artifact": "abc"}, COORD)
    with pytest.raises(GuardError):
        led.claim_attempt(att, COORD)  # refused by a guard: nothing to project
    events = led.export()
    assert [event for event, _, _, _ in led.projected] == events
    for position, (_, stored, ledger_events, _) in enumerate(led.projected, start=1):
        assert stored == events[:position]  # projected after it was stored
        assert ledger_events == events[:position]
    # Each projection already sees the change its event made.
    records = [record for _, _, _, record in led.projected]
    assert [r["id"] for r in records[:3]] == [target, run, att]
    assert records[3]["claimed_by"] == "worker-1"
    assert records[4]["claim"] == "a better claim"
    assert records[5]["claimed_by"] is None
    assert records[6]["state"] == "closed"


def test_loading_stored_events_projects_nothing():
    first = MemoryLedger()
    populate(first)
    reopened = MemoryLedger(stored=list(first.stored))
    assert reopened.export() == first.export()
    assert reopened.projected == []
    assert {k: reopened.query(k) for k in KINDS} == {k: first.query(k) for k in KINDS}


def test_artifact_appears_under_its_address_only_whole(tmp_path, monkeypatch):
    """The bytes are written beside the address and moved there in one step,
    so a crash part-way leaves nothing under a content address."""
    import arf.ledger.filestore as filestore

    led = FileLedger(tmp_path / "ledger")
    data = b"x" * 100_000
    digest = hashlib.sha256(data).hexdigest()
    moves = []
    real_replace = os.replace

    def replace(source, target):
        # At the moment of the move the address holds nothing, and the file
        # moved there holds every byte.
        moves.append((pathlib.Path(source).read_bytes() == data,
                      pathlib.Path(target).exists()))
        raise OSError("the machine stopped here")
    monkeypatch.setattr(filestore.os, "replace", replace)
    with pytest.raises(OSError, match="stopped here"):
        led.put_artifact(data)
    assert moves == [(True, False)]
    assert not led.artifact_path(digest).exists()
    assert list(led.artifact_path(digest).parent.iterdir()) == []  # no partial file is left
    with pytest.raises(KeyError):
        led.get_artifact(digest)

    monkeypatch.setattr(filestore.os, "replace", real_replace)
    assert led.put_artifact(data) == digest and led.get_artifact(digest) == data
    assert [p.name for p in led.artifact_path(digest).parent.iterdir()] == [digest]


REMOVED = {"runs": ["run-000002"], "targets": ["target-000001"], "events": 9,
           "records": {"Run": 1, "Target": 1}}
DECISION = {"question": "Remove the pack?", "answer": "Yes, remove it."}


def all_records(led):
    return {kind: led.query(kind) for kind in KINDS}


def test_a_removal_event_changes_no_record_and_replays_as_itself(both_stores):
    led = both_stores.open()
    populate(led)
    records, events = all_records(led), led.export()
    led.pack_removed("toy", REMOVED, DECISION, 7, {"t1": ["a"]}, OWNER)
    assert all_records(led) == records
    after = led.export()
    assert after[:-1] == events
    assert after[-1]["op"] == "remove_pack" and after[-1]["kind"] == "Pack"
    assert after[-1]["id"] == "toy" and after[-1]["counter"] == 7
    assert after[-1]["removed"] == REMOVED and after[-1]["decision"] == DECISION
    assert after[-1]["counted"] == {"t1": ["a"]}
    again = both_stores.reopen(led)
    assert again.export() == after
    assert all_records(again) == records


def test_ids_issued_after_a_removal_event_are_above_its_counter(ledgers):
    fields = {"pack": "toy", "version": 1, "role": "scoring", "statement": "s",
              "baseline_rev": "b1"}
    led = ledgers.open()
    led.pack_removed("toy", REMOVED, DECISION, 500, {}, OWNER)
    assert led.create("Target", fields, OWNER).endswith("000501")
    other = ledgers.open("other")
    other.pack_removed("toy", REMOVED, DECISION, 500, {}, OWNER)
    again = ledgers.reopen(other)  # no record after the event
    assert again.create("Target", fields, OWNER).endswith("000501")


@pytest.mark.parametrize("args", [
    ("", REMOVED, DECISION, 1, {}), (None, REMOVED, DECISION, 1, {}),
    ("p", None, DECISION, 1, {}), ("p", REMOVED, None, 1, {}),
    ("p", REMOVED, DECISION, "x", {}), ("p", REMOVED, DECISION, True, {}),
    ("p", REMOVED, DECISION, -1, {}), ("p", REMOVED, DECISION, 1, None),
    ("p", REMOVED, DECISION, 1, {"t": "ab"}), ("p", REMOVED, DECISION, 1, {"t": [1]}),
    ("p", REMOVED, DECISION, 1, {1: ["a"]}),
])
def test_a_removal_event_with_a_bad_field_is_refused_before_it_is_logged(ledgers, args):
    led = ledgers.open()
    populate(led)
    before = led.export()
    with pytest.raises(GuardError):
        led.pack_removed(*args, OWNER)
    assert led.export() == before
    assert ledgers.reopen(led).export() == before


def test_the_counted_messages_of_removal_events_add_up(ledgers):
    led = ledgers.open()
    led.pack_removed("one", REMOVED, DECISION, 0, {"t1": ["a", "b"]}, OWNER)
    led.pack_removed("two", REMOVED, DECISION, 0, {"t1": ["c"], "t2": ["d"]}, OWNER)
    assert led.counted("t1") == {"a", "b", "c"}
    assert led.counted("t2") == {"d"}
    assert led.counted("t3") == set()
    assert ledgers.reopen(led).counted("t1") == {"a", "b", "c"}


def test_only_the_owner_removes_a_pack(ledgers):
    led = ledgers.open()
    for actor in (COORD, WORKER):
        with pytest.raises(GuardError):
            led.pack_removed("toy", REMOVED, DECISION, 1, {}, actor)
    assert led.export() == []


def test_a_memory_ledger_replays_and_keeps_new_events_in_memory(tmp_path):
    source = FileLedger(tmp_path / "ledger")
    populate(source)
    source.pack_removed("toy", REMOVED, DECISION, 40, {"t1": ["a"]}, OWNER)
    events = source.export()
    mem = eventstore.MemoryLedger(events, clock=lambda: 1_800_000_000.0)
    assert mem.export() == events
    assert all_records(mem) == all_records(source)
    mem.create("Target", {"pack": "toy", "version": 9, "role": "scoring", "statement": "s",
                          "baseline_rev": "b1"}, OWNER)
    assert len(mem.export()) == len(events) + 1
    assert mem.export()[-1]["at"] == "2027-01-15T08:00:00Z"
    assert source.export() == events
    assert eventstore.MemoryLedger().export() == []


def test_counted_answers_with_a_copy(ledgers):
    led = ledgers.open()
    led.pack_removed("one", REMOVED, DECISION, 0, {"t1": ["a"]}, OWNER)
    led.counted("t1").add("zzz")
    assert led.counted("t1") == {"a"}


SERVICE = Actor("ledger-service", "service")


def unit_fields(run, unit="u-1", **changes):
    return {"run_id": run, "unit": unit, "params": {"n": "10"}, "text": {"title": "a unit"},
            "lease": {"id": "l-1", "expires_at": "2027-01-15T09:00:00Z"}, "revision": None,
            "state": "held", "reason": None, "taken_at": "2027-01-15T08:00:00Z",
            "settled_at": None, **changes}


def test_a_unit_replays_in_both_stores(both_stores):
    led = both_stores.open()
    _, run, _ = populate(led)
    first = led.create("Unit", unit_fields(run), SERVICE)
    assert first.startswith("unit-")
    led.update("Unit", first, {"state": "handed_back", "reason": "too_hard",
                               "settled_at": "2027-01-15T08:30:00Z",
                               "release": {"released": True, "detail": "ok"}}, SERVICE)
    second = led.create("Unit", unit_fields(run, "u-2"), SERVICE)
    assert [u["unit"] for u in led.query("Unit", run_id=run)] == ["u-1", "u-2"]
    again = both_stores.reopen(led)
    assert all_records(again) == all_records(led)
    assert again.export() == led.export()
    assert again.get("Unit", first)["state"] == "handed_back"
    assert again.get("Unit", second)["created_by"] == {"id": "ledger-service", "role": "service"}


def test_only_the_service_creates_and_changes_a_unit(ledgers):
    led = ledgers.open()
    _, run, _ = populate(led)
    for actor in (OWNER, COORD, WORKER):
        with pytest.raises(GuardError):
            led.create("Unit", unit_fields(run), actor)
    unit = led.create("Unit", unit_fields(run), SERVICE)
    for actor in (OWNER, COORD, WORKER):
        with pytest.raises(GuardError):
            led.update("Unit", unit, {"state": "handed_back"}, actor)
    with pytest.raises(GuardError):
        led.update("Unit", unit, {"params": {"n": "1"}}, SERVICE)


def test_a_run_holds_one_unit_at_a_time_and_takes_a_unit_once(ledgers):
    led = ledgers.open()
    _, run, _ = populate(led)
    unit = led.create("Unit", unit_fields(run), SERVICE)
    with pytest.raises(GuardError, match="holds unit u-1"):
        led.create("Unit", unit_fields(run, "u-2"), SERVICE)
    led.update("Unit", unit, {"state": "handed_back", "reason": "other"}, SERVICE)
    with pytest.raises(GuardError, match="already took unit u-1"):
        led.create("Unit", unit_fields(run), SERVICE)
    with pytest.raises(GuardError, match="held"):
        led.create("Unit", unit_fields(run, "u-3", state="published"), SERVICE)


def test_a_settled_unit_does_not_change_state_again(ledgers):
    led = ledgers.open()
    _, run, _ = populate(led)
    unit = led.create("Unit", unit_fields(run), SERVICE)
    with pytest.raises(ValueError, match="unknown unit state"):
        led.update("Unit", unit, {"state": "gone"}, SERVICE)
    led.update("Unit", unit, {"state": "handed_back", "reason": "other"}, SERVICE)
    for state in ("held", "withdrawn", "published", "lapsed"):
        with pytest.raises(GuardError, match="handed_back"):
            led.update("Unit", unit, {"state": state}, SERVICE)
    lapsed = led.create("Unit", unit_fields(run, "u-2"), SERVICE)
    led.update("Unit", lapsed, {"state": "lapsed"}, SERVICE)
    # A lapsed unit's verified result is still published.
    led.update("Unit", lapsed, {"state": "published"}, SERVICE)
    assert ledgers.reopen(led).get("Unit", lapsed)["state"] == "published"


def test_only_the_service_says_a_run_was_told_to_stop_and_it_replays(ledgers):
    led = ledgers.open()
    _, run, _ = populate(led)
    unit = led.create("Unit", unit_fields(run), SERVICE)
    for actor in (OWNER, COORD, WORKER):
        with pytest.raises(GuardError, match="Run.stopped"):
            led.update("Run", run, {"stopped": "closing"}, actor)
    led.update("Unit", unit, {"state": "withdrawn", "reason": "closing",
                              "settled_at": "2027-01-15T08:30:00Z"}, SERVICE)
    led.update("Run", run, {"stopped": "closing"}, SERVICE)
    again = ledgers.reopen(led)
    assert again.get("Run", run)["stopped"] == "closing"
    assert again.get("Unit", unit)["state"] == "withdrawn"
    assert again.export() == led.export()
