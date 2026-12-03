"""A pack's removal carried out on the ledger kept in Cyoda (see
arf.removal for the journal and the order of a removal's steps).

`replace_log` puts a removal's new log in the place of the stored one:

    1. the Event entities from the journal's `first_changed` on that do not
       hold the new log's event at their seq are deleted: first the chunk
       messages they name, then the entities, in one transaction;
    2. each event of the new log from `first_changed` on that no entity
       holds is created, in seq order, as the ledger stores an event;
    3. for each kind the journal names removed records of, the chunk
       messages of those records' entities are deleted, then the entities;
    4. each remaining record is left with one entity, the one a ledger
       opened on the tenant would write to, and the entities are brought up
       to date with the new log, as a ledger opened on it brings them
       (`resync_entities`): an entity whose seq is that of its record's last
       event before the removal is written again at the event's new seq.

Cyoda has no transaction that spans requests, so the steps run one after
another, and each reads what Cyoda holds and does only what is missing: run
again from the start after stopping anywhere, they leave the same end state.
A removal on Cyoda is complete when Cyoda holds the new log, no entity of a
removed record and one entity per remaining record. An entity that step 4
cannot write is behind, as an entity can be after any write: a warning is
logged, the removal is complete all the same, and a ledger opened on the
tenant brings the entity up to date (see arf.cyoda.ledger). An entity behind
is not the removal's to finish: a failure that recurs would otherwise stop
every opening of the record.

Before anything changes, the stored log is checked against the journal, and
once the check passes the replacement is marked as begun in the journal's
directory (`arf.removal.mark_begun`), synced, before the first change; the
mark goes with the journal. The events before `first_changed` must always
be the journal's, every one of them. Until the replacement is marked as
begun, nothing has changed: every stored event must be readable, none from
`first_changed` on may be the new log's, and the journal is checked against
the whole stored log as the file store checks it (`check_against_log`).
Once it is marked, Cyoda holds from `first_changed` on what a replacement
leaves at some point of its way: old events only (none deleted yet, or their
chunks deleted and the entities not), new events only, or nothing. Old
events that can all be read are checked against as before; otherwise the
old events are partly or wholly gone and cannot show what the journal left
out, and the journal, verified before the mark was made, is trusted. Old
and new events together are no state a replacement leaves, and are refused.

The chunk messages of earlier versions of a deleted entity, and the chunks
an interrupted run stored for an entity it did not create, stay in the
instance, reachable only by their IDs.
"""
from __future__ import annotations

from pathlib import Path

from .. import removal
from ..ledger.eventstore import ChainError, event_hash
from .client import CyodaClient
from .ledger import (DEFAULT_CHUNK_THRESHOLD, changed_records, event_data, resync_entities,
                     stored_event)

# The most records one conditional delete names; a condition is held to
# 10,000 clauses.
DELETE_BATCH = 1000


def replace_log(client: CyodaClient, journal: dict, events: list[dict],
                chunk_threshold: int = DEFAULT_CHUNK_THRESHOLD, *, arf: Path) -> None:
    """Put the removal's new log `events` in the place of the log Cyoda
    holds, delete the removed records' entities, and leave one entity per
    remaining record, brought up to date as far as it can be written (see
    the module's description). `arf` is the record's directory, which holds
    the journal. Raise ValueError, having changed nothing, when the stored
    log is not one the journal was made from, or a replacement of it left
    part way; and ChainError when an Event entity has no integer seq."""
    first = journal["first_changed"]
    held = [(entity, _readable(client, entity)) for entity in _event_entities(client)]
    held.sort(key=lambda pair: pair[0]["data"]["seq"])
    new = {entity["data"]["seq"] for entity, event in held
           if event is not None and entity["data"]["seq"] >= first
           and _is_new(event, events)}
    old = [(entity, event) for entity, event in held
           if entity["data"]["seq"] >= first and entity["data"]["seq"] not in new]
    begun = removal.has_begun(arf)
    _check(arf, journal, events, held, new, old, begun)
    if not begun:
        removal.mark_begun(arf)

    if old:  # 1. no new event is held, so every event from `first` on goes
        client.delete_messages([c for entity, _ in old for c in _chunks(entity)])
        client.delete_where("Event", {"type": "simple", "jsonPath": "$.seq",
                                      "operatorType": "GREATER_OR_EQUAL", "value": first})
    for event in events[first - 1:]:  # 2.
        if event["seq"] not in new:
            client.create("Event", event_data(client, event, chunk_threshold))
    for kind, ids in sorted(journal["removed"].items()):  # 3.
        _delete_records(client, kind, set(ids))
    _keep_one_entity_each(client, events)  # 4.
    resync_entities(client, events, chunk_threshold)


def _event_entities(client: CyodaClient) -> list[dict]:
    """Every Event entity. Raise ChainError for one with no integer seq."""
    entities = client.list("Event")
    for entity in entities:
        if type(entity["data"].get("seq")) is not int:
            raise ChainError(f"Event entity {entity['meta']['id']} has no integer seq")
    return entities


def _readable(client: CyodaClient, entity: dict) -> dict | None:
    """The event the entity holds, or None when it cannot be read: its
    chunks are deleted, or it is not an event."""
    try:
        return stored_event(client, entity)
    except ChainError:
        return None


def _is_new(event: dict, events: list[dict]) -> bool:
    """Whether `event` is the new log's event at its seq."""
    seq = event["seq"]
    return 1 <= seq <= len(events) and event_hash(event) == event_hash(events[seq - 1])


def _chunks(entity: dict) -> list[str]:
    return [c for c in entity["data"].get("chunks") or [] if isinstance(c, str)]


def _check(arf: Path, journal: dict, events: list[dict], held: list[tuple[dict, dict | None]],
           new: set[int], old: list[tuple[dict, dict | None]], begun: bool) -> None:
    """Raise ValueError unless the stored log is one the journal was made
    from, or, once the replacement is marked as begun, a replacement of it
    left part way (see the module's description)."""
    first = journal["first_changed"]
    where = Path(arf) / removal.JOURNAL
    mismatch = f"the removal's journal in {where} does not match the record's log"
    if not 1 <= first <= len(events):
        raise ValueError(f"{mismatch}: its first change, seq {first}, is not an event of its "
                         "new log")
    kept = [event for entity, event in held if entity["data"]["seq"] < first]
    if kept != events[:first - 1]:
        raise ValueError(f"{mismatch}: its events before seq {first} are not the log's")
    if new and old:
        raise ValueError(f"{mismatch}: from seq {first} on, the log holds both events of the "
                         "removal's new log and others")
    if not begun:
        if new:
            raise ValueError(f"{mismatch}: from seq {first} on, the log holds events of the "
                             "removal's new log, and its replacement has not begun")
        unreadable = [entity["data"]["seq"] for entity, event in old if event is None]
        if unreadable:
            raise ValueError(f"the removal's journal in {where} cannot be checked against the "
                             f"record's log: the log's event {unreadable[0]} cannot be read")
    if not begun or old and all(event is not None for _, event in old):
        stored = [event for _, event in held]
        for position, event in enumerate(stored, start=1):
            if event["seq"] != position:
                raise ValueError(f"{mismatch}: the log has no event {position}")
        removal.check_against_log(arf, journal, events, stored)


def _keep_one_entity_each(client: CyodaClient, events: list[dict]) -> None:
    """Delete every entity of a record of the log `events` but one: the
    first listed with the highest seq, the one a ledger opened on the tenant
    writes to."""
    records = {key for event in events for key in changed_records(event)}
    for kind in sorted({kind for kind, _ in records}):
        found: dict[str, list[dict]] = {}
        for entity in client.list(kind):
            ledger_id, seq = entity["data"].get("ledger_id"), entity["data"].get("seq", 0)
            if isinstance(ledger_id, str) and type(seq) is int and (kind, ledger_id) in records:
                found.setdefault(ledger_id, []).append(entity)
        for entities in found.values():
            kept = entities[0]
            for entity in entities[1:]:
                if entity["data"].get("seq", 0) > kept["data"].get("seq", 0):
                    kept = entity
            for entity in entities:
                if entity is not kept:
                    client.delete(entity["meta"]["id"])


def _delete_records(client: CyodaClient, kind: str, ids: set[str]) -> None:
    """Delete the entities of the `kind` records `ids`, the chunk messages
    they name first."""
    found = [entity for entity in client.list(kind)
             if isinstance(entity["data"].get("ledger_id"), str)
             and entity["data"]["ledger_id"] in ids]
    if not found:
        return
    client.delete_messages([c for entity in found for c in _chunks(entity)])
    named = sorted({entity["data"]["ledger_id"] for entity in found})
    for start in range(0, len(named), DELETE_BATCH):
        client.delete_where(kind, {"type": "group", "operator": "OR", "conditions": [
            {"type": "simple", "jsonPath": "$.ledger_id", "operatorType": "EQUALS",
             "value": ledger_id} for ledger_id in named[start:start + DELETE_BATCH]]})
