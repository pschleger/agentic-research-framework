"""(C) A pack's removal carried out on Cyoda: the Event entities from the
first changed seq on replaced by the new log's, the removed records'
entities and their chunks deleted, the remaining records' entities in line
with the new numbering, and a removal interrupted part way completed by
running it again."""
import copy
import json
import os
import shutil
from types import SimpleNamespace

import pytest

from arf import holdings, removal
from arf.cyoda import removal as cyoda_removal
from arf.cyoda.client import CyodaError
from arf.cyoda.instance import MODELS
from arf.cyoda.ledger import (DEFAULT_CHUNK_THRESHOLD, CyodaLedger, changed_records, event_data,
                              read_content, resync_entities)
from arf.ledger import FileLedger, GuardError
from arf.ledger.interface import KINDS
from arf.project import Project
from arf.registry import PackRegistry
from arf.service import LedgerService
from helpers import OTHER, OWNER, TOY, W2, decided, needs_cyoda, two_packs, work
from test_parity import assert_replays_through_the_file_ledger

pytestmark = needs_cyoda

SMALL = 400  # a chunk threshold that some events and records of `two_packs` exceed

# The client calls that change what Cyoda holds.
WRITES = ("create", "update", "delete", "delete_where", "create_message", "delete_messages")

@pytest.fixture(scope="module")
def two_packs_kept(tmp_path_factory, service_in):
    """Two packs' work (`two_packs`), done on the file store in a project
    laid out as `Project` lays it out: the project's root and the record's
    events. Made once for the module and shared read-only: tests put it in a
    tenant of their own (`seed`)."""
    base = tmp_path_factory.mktemp("two-packs") / "kept"
    service_in(base)  # the fixture packs, in `<base>/project/packs`
    root = base / "project"
    arf = root / ".arf"
    packs = PackRegistry(arf, sources=root / "packs")
    packs.register(root / "packs" / TOY)
    svc = LedgerService(FileLedger(arf / "ledger", artifacts_root=arf / "artifacts"), packs,
                        project_dir=root)
    assert two_packs(svc) == other_run(svc)
    return root, svc.ledger.export()


def seed(client, kept, project_dir, chunk_threshold):
    """Put a kept record in an empty tenant, its files (the pack sources and
    copies, the artifacts) in the project at `project_dir`: its events as
    Event entities, and its records' entities as a ledger opened on that log
    brings them up to date."""
    root, events = kept
    shutil.copytree(root, project_dir, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda directory, names: {"ledger"} if directory == str(root / ".arf")
                    else set())
    for event in events:
        client.create("Event", event_data(client, event, chunk_threshold))
    assert resync_entities(client, events, chunk_threshold)[1] == 0


@pytest.fixture
def make(new_tenant, packs_root, two_packs_kept):
    """The service on a ledger kept in a new tenant, for a project laid out
    as `Project` lays it out, holding two packs' work (`two_packs_kept`)."""
    def service(chunk_threshold=DEFAULT_CHUNK_THRESHOLD):
        root = packs_root.parent
        arf = root / ".arf"
        packs = PackRegistry(arf, sources=packs_root)
        packs.register(packs_root / TOY)
        client = new_tenant()
        seed(client, two_packs_kept, root, chunk_threshold)
        ledger = CyodaLedger(client, arf / "artifacts", chunk_threshold=chunk_threshold)
        assert ledger.resynced == 0
        return LedgerService(ledger, packs, project_dir=root)
    return service


def other_run(svc):
    """The other pack's review run, which `two_packs` leaves open."""
    return min(r["id"] for r in svc.ledger.query("Run", pack=OTHER))


def journaled(svc, pack=TOY):
    """The removal of `pack` from the service's two packs' work prepared and
    its journal written. Return what the test needs to know of the record
    before."""
    other = other_run(svc)
    old = svc.ledger.export()
    records = holdings.pack_records(svc.ledger, pack)
    gone = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    remaining = {kind: [r for r in svc.ledger.query(kind) if (kind, r["id"]) not in gone]
                 for kind in KINDS}
    done = svc.remove_pack(OWNER, pack, [], decided("remove the pack"))
    arf = svc.project_dir / ".arf"
    removal.write_journal(arf, done, "cyoda")
    return SimpleNamespace(done=done, journal=removal.pending(arf), old=old, gone=gone,
                           remaining=remaining, other=other, root=svc.project_dir, arf=arf,
                           client=svc.ledger.client)


def replacer(client, arf, chunk_threshold=DEFAULT_CHUNK_THRESHOLD):
    return lambda journal, events: cyoda_removal.replace_log(
        client, journal, events, chunk_threshold, arf=arf)


def by_id(rows):
    return sorted(rows, key=lambda r: r["id"])


def last_seq(events, key):
    return max(e["seq"] for e in events if key in changed_records(e))


def assert_removed(record, chunk_threshold=DEFAULT_CHUNK_THRESHOLD):
    """A ledger opened on the tenant reads the removal's new log, every
    remaining record as it was, and finds nothing behind; Cyoda holds the
    new log's events as seq 1..n, one entity per remaining record at its new
    seq, and nothing of a removed record."""
    client, done = record.client, record.done
    again = CyodaLedger(client, record.arf / "artifacts", chunk_threshold=chunk_threshold)
    assert again.export() == done.events
    assert again.resynced == 0 and again.behind() == 0
    for kind in KINDS:
        assert by_id(again.query(kind)) == by_id(record.remaining[kind]), kind
    assert sorted(e["data"]["seq"] for e in client.list("Event")) == list(
        range(1, len(done.events) + 1))
    removed_ids = {record_id for _, record_id in record.gone}
    for model in MODELS:
        assert not [e for e in client.list(model) if e["data"].get("ledger_id") in removed_ids], model
    for kind in KINDS:
        entities = client.list(kind)
        assert sorted(e["data"]["ledger_id"] for e in entities) == sorted(
            r["id"] for r in again.query(kind)), kind
        for entity in entities:
            record_now = again.get(kind, entity["data"]["ledger_id"])
            assert json.loads(read_content(client, entity["data"])) == record_now
            assert entity["data"]["seq"] == last_seq(done.events, (kind, record_now["id"]))
            if kind in ("Attempt", "Target"):
                assert entity["meta"]["state"] == record_now["state"]
    return again


def test_a_removal_in_cyoda_leaves_a_record_without_the_pack(make, tmp_path):
    record = journaled(make())
    done = record.done
    assert done.first_changed < len(done.events) - 1  # kept events are numbered again
    # A remaining record whose last event moves to a new seq.
    assert any(last_seq(record.old, (kind, r["id"])) != last_seq(done.events, (kind, r["id"]))
               for kind, rows in record.remaining.items() for r in rows)
    assert removal.complete(record.root, record.arf, replacer(record.client, record.arf)) == []
    again = assert_removed(record)
    assert removal.pending(record.arf) is None
    assert not os.path.lexists(record.root / "packs" / TOY)
    assert (record.root / "packs" / OTHER).is_dir()
    assert_replays_through_the_file_ledger(SimpleNamespace(ledger=again), tmp_path)


def event_creates(history):
    return sum(1 for name, args in history if name == "create" and args[0] == "Event")


def some_events_created(name, args, history):
    """Where a replacement stops: before its third new Event, the old events
    from the first changed seq on deleted."""
    return name == "create" and args[0] == "Event" and event_creates(history) == 2


class Stopped(BaseException):
    """The process stopped: nothing it was doing goes on, and nothing catches it."""


def stopping(client, monkeypatch, when):
    """Make the client stop, as a process stopped there would, at the first
    write `when` names. Return the writes made before it."""
    history = []
    for name in WRITES:
        real = getattr(client, name)

        def call(*args, _name=name, _real=real):
            if when(_name, args, history):
                raise Stopped()
            history.append((_name, args))
            return _real(*args)
        monkeypatch.setattr(client, name, call)
    return history


def test_an_interrupted_replacement_is_completed_by_running_it_again(make, monkeypatch):
    record = journaled(make(SMALL))
    fresh = copy.copy(record.client)  # the next process's own client
    stopping(record.client, monkeypatch, some_events_created)
    with pytest.raises(Stopped):
        removal.complete(record.root, record.arf, replacer(record.client, record.arf, SMALL))
    assert removal.pending(record.arf) is not None
    assert (record.arf / "removal" / "begun").is_file()  # marked before the first change
    monkeypatch.undo()
    assert removal.complete(record.root, record.arf, replacer(fresh, record.arf, SMALL)) == []
    record.client = fresh
    assert_removed(record, SMALL)


def id_number(record_id):
    return int(record_id.rsplit("-", 1)[1])


def test_the_ledger_goes_on_after_a_removal(make):
    svc = make()
    record = journaled(svc)
    client, n = record.client, len(record.done.events)
    removal.complete(record.root, record.arf, replacer(client, record.arf))
    again = LedgerService(CyodaLedger(client, record.arf / "artifacts"), svc.packs,
                          project_dir=record.root)
    again.log_message(record.other, "owner", "coordinator", b"carry on")
    attempt = work(again, {"run_id": record.other}, "r1", W2, b"6")
    events = again.ledger.export()
    assert events[n]["seq"] == n + 1 and events[:n] == record.done.events
    assert sorted(e["data"]["seq"] for e in client.list("Event")) == list(range(1, len(events) + 1))
    (last,) = [e for e in client.list("Event") if e["data"]["seq"] == n + 1]
    with pytest.raises(CyodaError) as refused:
        client.create("Event", last["data"])
    assert refused.value.code == "UNIQUE_VIOLATION"
    removed = max(id_number(record_id) for _, record_id in record.gone)
    assert id_number(attempt) > removed
    assert CyodaLedger(client, record.arf / "artifacts").export() == events


# ---- through Project, on an instance of its own --------------------------------

@pytest.fixture
def cyoda_project(packs_root, monkeypatch):
    """A project whose record is kept in Cyoda, opened through `Project`,
    which runs the project's own instance."""
    monkeypatch.setenv("ARF_STORE", "cyoda")
    project = Project(packs_root.parent)
    project.open()
    yield project
    project.close()


def test_project_open_completes_a_pending_removal_in_cyoda(cyoda_project):
    project = cyoda_project
    svc = project.service
    two_packs(svc)
    done = svc.remove_pack(OWNER, TOY, [], decided("remove the pack"))
    removal.write_journal(project.arf, done, "cyoda")
    project.close()  # the process stops here
    svc = project.open()
    assert svc.ledger.export() == done.events
    assert svc.ledger.resynced == 0 and svc.ledger.behind() == 0
    assert removal.pending(project.arf) is None
    assert not os.path.lexists(project.root / "packs" / TOY)


def test_a_pack_is_removed_from_a_cyoda_record(cyoda_project):
    project = cyoda_project
    stale = project.service
    other = two_packs(stale)
    done = stale.remove_pack(OWNER, TOY, [], decided("remove the pack"))
    assert project.remove(lambda service: done) == []
    with pytest.raises(GuardError, match="Call again"):
        stale.log_message(other, "owner", "coordinator", b"too late")
    svc = project.open()
    assert svc.ledger.export() == done.events
    assert svc.ledger.resynced == 0 and svc.ledger.behind() == 0
    svc.log_message(other, "owner", "coordinator", b"carry on")
    assert len(svc.ledger.export()) == len(done.events) + 1
    assert not os.path.lexists(project.root / "packs" / TOY)
