"""The event-sourced base: a store decides where events go, and the base keeps
the ledger's state, guards and ordering the same for every store."""
import hashlib
import os
import pathlib

import pytest

from arf.ledger import Actor, FileLedger, GuardError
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
        lambda: led.set_target_state(target, "specified", OWNER),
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
    led.set_target_state(target, "specified", OWNER)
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
    assert records[6]["state"] == "specified"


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
