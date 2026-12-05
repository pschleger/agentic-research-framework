"""(C) A pack's removal carried out on Cyoda: the Event entities from the
first changed seq on replaced by the new log's, the removed records'
entities and their chunks deleted, the remaining records' entities in line
with the new numbering, and a removal interrupted anywhere completed by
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
from arf.ledger.eventstore import ChainError
from arf.ledger.interface import KINDS
from arf.project import Project
from arf.registry import PackRegistry
from arf.service import LedgerService
from helpers import (COORD, OTHER, OWNER, TOY, W2, decided, desk_says, end, install_desk,
                     needs_cyoda, proved, standing_run, two_packs, unit, work)
from test_parity import assert_replays_through_the_file_ledger

pytestmark = needs_cyoda

SMALL = 400  # a chunk threshold that some events and records of `two_packs` exceed

# The client calls that change what Cyoda holds.
WRITES = ("create", "update", "delete", "delete_where", "create_message", "delete_messages")


DESK = "desk-pack"


def kept_record(tmp_path_factory, service_in, units):
    """Two packs' work (`two_packs`), done on the file store in a project
    laid out as `Project` lays it out: the project's root and the record's
    events. With `units`, an ended run of the desk pack that took its units
    from the pack's source comes first: `u-1` proved and handed back with its
    result accepted, `u-2` handed back."""
    base = tmp_path_factory.mktemp("units" if units else "two-packs") / "kept"
    service_in(base)  # the fixture packs, in `<base>/project/packs`
    root = base / "project"
    arf = root / ".arf"
    packs = PackRegistry(arf, sources=root / "packs")
    packs.register(root / "packs" / TOY)
    svc = LedgerService(FileLedger(arf / "ledger", artifacts_root=arf / "artifacts"), packs,
                        project_dir=root)
    if units:
        install_desk(root / "packs")
        packs.register(root / "packs" / DESK)
        run = standing_run(svc)
        proved(svc, run, "u-1", b"7")
        svc.release_unit(COORD, run["run_id"], "u-1", "too_hard")
        desk_says(svc, next=[unit("u-2", n="12")])
        svc.next_unit(COORD, run["run_id"])
        svc.release_unit(COORD, run["run_id"], "u-2", "other")
        end(svc, run["run_id"])
    assert two_packs(svc) == other_run(svc)
    return root, svc.ledger.export()


@pytest.fixture(scope="module")
def two_packs_kept(tmp_path_factory, service_in):
    """`kept_record` without units, made once for the module and shared
    read-only: tests put it in a tenant of their own (`seed`)."""
    return kept_record(tmp_path_factory, service_in, units=False)


@pytest.fixture(scope="module")
def units_kept(tmp_path_factory, service_in):
    """`kept_record` with units, made once for the module and shared
    read-only: tests put it in a tenant of their own (`seed`)."""
    return kept_record(tmp_path_factory, service_in, units=True)


def seed(client, kept, project_dir, chunk_threshold):
    """Put a kept record in an empty tenant, its files (the pack sources and
    copies, the artifacts, the desk's workspace) in the project at
    `project_dir`: its events as Event entities, and its records' entities
    as a ledger opened on that log brings them up to date."""
    root, events = kept
    shutil.copytree(root, project_dir, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda directory, names: {"ledger"} if directory == str(root / ".arf")
                    else set())
    for event in events:
        client.create("Event", event_data(client, event, chunk_threshold))
    assert resync_entities(client, events, chunk_threshold)[1] == 0


@pytest.fixture
def make(new_tenant, packs_root, request):
    """The service on a ledger kept in a new tenant, for a project laid out
    as `Project` lays it out, holding a kept record: two packs' work, and
    with `units` the desk pack's run first (see `kept_record`)."""
    def service(chunk_threshold=DEFAULT_CHUNK_THRESHOLD, units=False):
        root = packs_root.parent
        arf = root / ".arf"
        packs = PackRegistry(arf, sources=packs_root)
        packs.register(packs_root / TOY)
        client = new_tenant()
        seed(client, request.getfixturevalue("units_kept" if units else "two_packs_kept"), root,
             chunk_threshold)
        ledger = CyodaLedger(client, arf / "artifacts", chunk_threshold=chunk_threshold)
        assert ledger.resynced == 0
        return LedgerService(ledger, packs, project_dir=root)
    return service


def other_run(svc):
    """The other pack's review run, which `two_packs` leaves open."""
    return min(r["id"] for r in svc.ledger.query("Run", pack=OTHER))


def journaled(svc, pack=TOY):
    """The removal of `pack` from the service's two packs' work (the toy
    pack's runs are ended; the other pack's are ended for it) prepared and
    its journal written. Return what the test needs to know of the record
    before."""
    other = other_run(svc)
    if pack == OTHER:
        for run in svc.ledger.query("Run", pack=OTHER, state="open"):
            end(svc, run["id"])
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


def snapshot(client):
    """Every entity Cyoda holds for the tenant, by the transaction that last saved it."""
    return {model: sorted((e["meta"]["id"], e["meta"]["transactionId"])
                          for e in client.list(model)) for model in MODELS}


def watch_writes(client, monkeypatch):
    """Record every call that changes what Cyoda holds."""
    calls = []
    for name in WRITES:
        real = getattr(client, name)

        def call(*args, _name=name, _real=real):
            calls.append((_name, args))
            return _real(*args)
        monkeypatch.setattr(client, name, call)
    return calls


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


def test_replace_log_twice_changes_nothing(make, monkeypatch):
    record = journaled(make(SMALL))
    replace = replacer(record.client, record.arf, SMALL)
    replace(record.journal, record.done.events)
    before = snapshot(record.client)
    calls = watch_writes(record.client, monkeypatch)
    replace(record.journal, record.done.events)
    assert calls == []
    assert snapshot(record.client) == before
    monkeypatch.undo()
    assert_removed(record, SMALL)


def event_creates(history):
    return sum(1 for name, args in history if name == "create" and args[0] == "Event")


# Where a replacement stops: before the call for which `when(name, args,
# earlier calls)` holds.
STOPS = {
    "event_chunks_deleted": lambda name, args, history: (
        name == "delete_where" and args[0] == "Event"),
    "events_deleted": lambda name, args, history: (
        name == "create" and args[0] == "Event"),
    "some_events_created": lambda name, args, history: (
        name == "create" and args[0] == "Event" and event_creates(history) == 2),
    "all_events_created": lambda name, args, history: (
        name in ("delete_messages", "delete_where") and event_creates(history) > 0),
    "some_records_deleted": lambda name, args, history: (
        name == "delete_where" and args[0] != "Event"
        and any(n == "delete_where" and a[0] != "Event" for n, a in history)),
    "records_deleted": lambda name, args, history: name == "update",
    "some_entities_updated": lambda name, args, history: (
        name == "update" and any(n == "update" for n, _ in history)),
}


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


@pytest.mark.parametrize("stop_after", sorted(STOPS))
def test_an_interrupted_replacement_is_completed_by_running_it_again(make, monkeypatch,
                                                                      stop_after):
    record = journaled(make(SMALL))
    fresh = copy.copy(record.client)  # the next process's own client
    history = stopping(record.client, monkeypatch, STOPS[stop_after])
    with pytest.raises(Stopped):
        removal.complete(record.root, record.arf, replacer(record.client, record.arf, SMALL))
    assert removal.pending(record.arf) is not None
    assert (record.arf / "removal" / "begun").is_file()  # marked before the first change
    if stop_after == "event_chunks_deleted":
        assert [name for name, _ in history] == ["delete_messages"]
    monkeypatch.undo()
    assert removal.complete(record.root, record.arf, replacer(fresh, record.arf, SMALL)) == []
    record.client = fresh
    assert_removed(record, SMALL)


def journaled_with_units(svc, pack):
    """`journaled`, on a service made with the desk pack's run among the work."""
    assert len(svc.ledger.query("Unit")) == 2
    return journaled(svc, pack)


@pytest.mark.parametrize("pack, stop_after", [
    (DESK, "some_records_deleted"), (DESK, "records_deleted"),
    (TOY, "records_deleted"), (TOY, "some_entities_updated")])
def test_a_removal_stopped_part_way_with_units_is_completed(make, monkeypatch, pack,
                                                            stop_after):
    """Units of the removed pack go with it; units of a pack that stays are
    numbered again with the rest. Either way a removal stopped part way is
    completed by running it again."""
    record = journaled_with_units(make(SMALL, units=True), pack)
    gone_units = {record_id for kind, record_id in record.gone if kind == "Unit"}
    assert len(gone_units) == (2 if pack == DESK else 0)
    assert len(record.remaining["Unit"]) == (0 if pack == DESK else 2)
    fresh = copy.copy(record.client)
    stopping(record.client, monkeypatch, STOPS[stop_after])
    with pytest.raises(Stopped):
        removal.complete(record.root, record.arf, replacer(record.client, record.arf, SMALL))
    monkeypatch.undo()
    assert removal.complete(record.root, record.arf, replacer(fresh, record.arf, SMALL)) == []
    record.client = fresh
    again = assert_removed(record, SMALL)
    assert by_id(again.query("Unit")) == by_id(record.remaining["Unit"])


def test_large_events_and_records_lose_their_chunks(make):
    record = journaled(make(SMALL))
    client, done = record.client, record.done
    event_chunks = [c for e in client.list("Event") if e["data"]["seq"] >= done.first_changed
                    for c in e["data"]["chunks"]]
    record_chunks = [c for kind, ids in done.removed.items() for e in client.list(kind)
                     if e["data"]["ledger_id"] in ids for c in e["data"]["chunks"]]
    assert event_chunks and record_chunks
    removal.complete(record.root, record.arf, replacer(client, record.arf, SMALL))
    for message in event_chunks + record_chunks:
        with pytest.raises(CyodaError) as missing:
            client.get_message(message)
        assert missing.value.status == 404
    assert_removed(record, SMALL)
    assert any(e["data"]["chunk_count"] for e in client.list("Event")
               if e["data"]["seq"] >= done.first_changed)  # the new events have their own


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


def test_a_second_removal_in_cyoda_keeps_the_first(make):
    svc = make()
    first = journaled(svc)
    client = first.client
    removal.complete(first.root, first.arf, replacer(client, first.arf))
    again = LedgerService(CyodaLedger(client, first.arf / "artifacts"), svc.packs,
                          project_dir=first.root)
    for run in again.ledger.query("Run", pack=OTHER, state="open"):
        end(again, run["id"])
    records = holdings.pack_records(again.ledger, OTHER)
    gone = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    second = again.remove_pack(OWNER, OTHER, [], decided("remove it too"))
    assert second.first_changed < len(second.events)
    removal.write_journal(first.arf, second, "cyoda")
    assert removal.complete(first.root, first.arf, replacer(client, first.arf)) == []
    after = assert_removed(SimpleNamespace(
        client=client, done=second, arf=first.arf, gone=first.gone | gone,
        remaining={kind: [] for kind in KINDS}))
    assert [e["id"] for e in after.export() if e["op"] == "remove_pack"] == [TOY, OTHER]
    assert not os.path.lexists(first.root / "packs" / OTHER)


def test_an_entity_left_behind_by_a_removal_is_brought_up_to_date_on_open(make, monkeypatch):
    """A remaining record's entity that cannot be written as the removal
    ends is behind, as after any write: the removal is complete, and a
    ledger opened on the tenant brings the entity up to date."""
    record = journaled(make())
    client = record.client
    real, failed = client.update, []

    def fails_once(*args):
        if not failed:
            failed.append(args)
            raise CyodaError(500, "not now")
        return real(*args)
    monkeypatch.setattr(client, "update", fails_once)
    assert removal.complete(record.root, record.arf, replacer(client, record.arf)) == []
    monkeypatch.undo()
    assert failed and removal.pending(record.arf) is None
    opened = CyodaLedger(client, record.arf / "artifacts")
    assert opened.resynced >= 1 and opened.behind() == 0
    assert_removed(record)


def altered(events, position):
    """The events with the one at `position` changed, chained again."""
    events = copy.deepcopy(events)
    events[position]["at"] = "2001-01-01T00:00:00Z"
    return removal._chained(events)


def test_a_journal_not_made_from_the_stored_log_is_refused(make, monkeypatch):
    record = journaled(make(), OTHER)  # the other pack's first event is not the log's first
    client, done = record.client, record.done
    first = done.first_changed
    assert first > 2
    before = snapshot(client)
    calls = watch_writes(client, monkeypatch)
    replace = replacer(client, record.arf)
    # A kept event before the first change, or a kept event after it, differs.
    for position in (first - 2, first):
        with pytest.raises(ValueError, match="does not match the record's log"):
            replace(record.journal, altered(done.events, position))
    # A first change later than the one the log was changed at.
    with pytest.raises(ValueError, match="does not match the record's log"):
        replace({**record.journal, "first_changed": first + 1}, done.events)
    assert calls == [] and snapshot(client) == before


@pytest.mark.parametrize("stop_after", ["events_deleted", "some_events_created"])
def test_a_replacement_under_way_refuses_a_journal_not_made_from_the_log(make, monkeypatch,
                                                                        stop_after):
    record = journaled(make(), OTHER)
    client, done = record.client, record.done
    assert done.first_changed > 2
    stopping(client, monkeypatch, STOPS[stop_after])
    with pytest.raises(Stopped):
        replacer(client, record.arf)(record.journal, done.events)
    monkeypatch.undo()
    before = snapshot(client)
    with pytest.raises(ValueError, match="does not match the record's log: its events before"):
        replacer(client, record.arf)(record.journal, altered(done.events, done.first_changed - 2))
    assert snapshot(client) == before
    replacer(client, record.arf)(record.journal, done.events)
    assert_removed(record)


def test_old_and_new_events_together_are_refused(make):
    record = journaled(make())
    client, done = record.client, record.done
    first = done.first_changed
    (held,) = [e for e in client.list("Event") if e["data"]["seq"] == first]
    client.delete(held["meta"]["id"])
    client.create("Event", event_data(client, done.events[first - 1], DEFAULT_CHUNK_THRESHOLD))
    before = snapshot(client)
    with pytest.raises(ValueError, match="holds both events of the removal's new log and others"):
        replacer(client, record.arf)(record.journal, done.events)
    assert snapshot(client) == before


def test_an_unreadable_old_event_before_the_replacement_has_begun_is_refused(make,
                                                                             monkeypatch):
    record = journaled(make(SMALL), OTHER)
    client, done = record.client, record.done
    first = done.first_changed
    chunked = [e for e in client.list("Event") if e["data"]["seq"] >= first
               and e["data"]["chunks"]]
    assert chunked
    client.delete_messages([chunked[-1]["data"]["chunks"][0]])  # lost, not by a removal
    before = snapshot(client)
    calls = watch_writes(client, monkeypatch)
    # Neither a journal not made from the log nor the right one is carried out.
    for events in (altered(done.events, first + 1), done.events):
        with pytest.raises(ValueError, match="cannot be checked against the record's log"):
            replacer(client, record.arf, SMALL)(record.journal, events)
    assert calls == [] and snapshot(client) == before
    assert not os.path.lexists(record.arf / "removal" / "begun")


def test_new_events_on_a_replacement_not_marked_as_begun_are_refused(make, monkeypatch):
    record = journaled(make())
    client, done = record.client, record.done
    stopping(client, monkeypatch, STOPS["some_events_created"])
    with pytest.raises(Stopped):
        replacer(client, record.arf)(record.journal, done.events)
    monkeypatch.undo()
    (record.arf / "removal" / "begun").unlink()
    before = snapshot(client)
    with pytest.raises(ValueError, match="has not begun"):
        replacer(client, record.arf)(record.journal, done.events)
    assert snapshot(client) == before


def test_a_replacement_marked_as_begun_before_anything_changed_completes(make):
    record = journaled(make(SMALL))
    (record.arf / "removal" / "begun").write_bytes(b"")  # the process stopped right after
    assert removal.complete(record.root, record.arf,
                            replacer(record.client, record.arf, SMALL)) == []
    assert_removed(record, SMALL)
    assert not os.path.lexists(record.arf / "removal")


def test_a_stale_duplicate_entity_of_a_remaining_record_goes(make):
    record = journaled(make())
    client, done = record.client, record.done
    # A remaining record changed by an event that comes after its new last seq.
    chosen = next((kind, r["id"], seq) for kind, rows in record.remaining.items() for r in rows
                  for seq in [e["seq"] for e in record.old
                              if (kind, r["id"]) in changed_records(e)][:-1]
                  if seq > last_seq(done.events, (kind, r["id"])))
    kind, record_id, seq = chosen
    (entity,) = [e for e in client.list(kind) if e["data"]["ledger_id"] == record_id]
    client.create(kind, {**entity["data"], "seq": seq})  # as a create whose answer was lost
    assert removal.complete(record.root, record.arf, replacer(client, record.arf)) == []
    assert_removed(record)  # one entity per record, and nothing behind
    (kept,) = [e for e in client.list(kind) if e["data"]["ledger_id"] == record_id]
    assert kept["data"]["seq"] == last_seq(done.events, (kind, record_id))


@pytest.mark.parametrize("seq", [None, "late"])
def test_an_event_entity_without_an_integer_seq_is_a_broken_log(make, monkeypatch, seq):
    record = journaled(make())
    client = record.client
    before = snapshot(client)
    listing = client.list

    def damaged(model):
        found = listing(model)
        if model == "Event":
            stray = copy.deepcopy(found[0])
            if seq is None:
                del stray["data"]["seq"]
            else:
                stray["data"]["seq"] = seq
            found = found + [stray]
        return found

    monkeypatch.setattr(client, "list", damaged)
    with pytest.raises(ChainError, match="integer seq"):
        replacer(client, record.arf)(record.journal, record.done.events)
    monkeypatch.undo()
    assert snapshot(client) == before
    assert not os.path.lexists(record.arf / "removal" / "begun")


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
