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
    4. the remaining records' entities are brought up to date with the new
       log, as a ledger opened on it brings them (`resync_entities`): an
       entity whose seq is that of its record's last event before the
       removal is written again at the event's new seq.

Cyoda has no transaction that spans requests, so the steps run one after
another, and each reads what Cyoda holds and does only what is missing: run
again from the start after stopping anywhere, they leave the same end state.
A removal on Cyoda is complete when a ledger opened on the tenant reads the
new log and finds no entity behind it.

Before anything changes, the stored log is checked against the journal.
The events before `first_changed` must be the journal's, every one of them.
After it, Cyoda holds what a replacement leaves at some point of its way:
old events only (it has not begun, or it stopped while their chunks were
being deleted), new events only, or nothing. When it holds old events that
can all be read and no new one, nothing has changed yet, and the journal is
checked against the whole stored log as the file store checks it
(`check_against_log`). Otherwise the old events at and after
`first_changed` are partly or wholly gone and cannot show what the journal
left out; the kept events before it are what is checked. Old and new events
together are no state a replacement leaves, and are refused.
"""
from __future__ import annotations

from pathlib import Path

from .. import removal
from ..ledger.eventstore import ChainError, event_hash
from .client import CyodaClient
from .ledger import DEFAULT_CHUNK_THRESHOLD, event_data, resync_entities, stored_event

# The most records one conditional delete names; a condition is held to
# 10,000 clauses.
DELETE_BATCH = 1000

# How a message names the journal: relative to the project root.
_JOURNAL = Path(".arf") / removal.JOURNAL


def replace_log(client: CyodaClient, journal: dict, events: list[dict],
                chunk_threshold: int = DEFAULT_CHUNK_THRESHOLD) -> None:
    """Put the removal's new log `events` in the place of the log Cyoda
    holds, delete the removed records' entities, and bring the remaining
    ones up to date (see the module's description). Raise ValueError,
    having changed nothing, when the stored log is not one the journal was
    made from, or a replacement of it left part way."""
    first = journal["first_changed"]
    held = [(entity, _readable(client, entity)) for entity in client.list("Event")]
    held.sort(key=lambda pair: pair[0]["data"].get("seq"))
    new = {entity["data"]["seq"] for entity, event in held
           if event is not None and entity["data"]["seq"] >= first
           and _is_new(event, events)}
    old = [(entity, event) for entity, event in held
           if entity["data"]["seq"] >= first and entity["data"]["seq"] not in new]
    _check(journal, events, held, new, old)

    if old:  # 1. no new event is held, so every event from `first` on goes
        client.delete_messages([c for entity, _ in old for c in _chunks(entity)])
        client.delete_where("Event", {"type": "simple", "jsonPath": "$.seq",
                                      "operatorType": "GREATER_OR_EQUAL", "value": first})
    for event in events[first - 1:]:  # 2.
        if event["seq"] not in new:
            client.create("Event", event_data(client, event, chunk_threshold))
    for kind, ids in sorted(journal["removed"].items()):  # 3.
        _delete_records(client, kind, set(ids))
    resync_entities(client, events, chunk_threshold)  # 4.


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


def _check(journal: dict, events: list[dict], held: list[tuple[dict, dict | None]],
           new: set[int], old: list[tuple[dict, dict | None]]) -> None:
    """Raise ValueError unless the stored log is one the journal was made
    from, or a replacement of it left part way (see the module's
    description)."""
    first = journal["first_changed"]
    mismatch = f"the removal's journal in {_JOURNAL} does not match the record's log"
    if not 1 <= first <= len(events):
        raise ValueError(f"{mismatch}: its first change, seq {first}, is not an event of its "
                         "new log")
    kept = [event for entity, event in held if entity["data"]["seq"] < first]
    if kept != events[:first - 1]:
        raise ValueError(f"{mismatch}: its events before seq {first} are not the log's")
    if new and old:
        raise ValueError(f"{mismatch}: from seq {first} on, the log holds both events of the "
                         "removal's new log and others")
    if old and all(event is not None for _, event in old):
        stored = [event for _, event in held]
        for position, event in enumerate(stored, start=1):
            if event["seq"] != position:
                raise ValueError(f"{mismatch}: the log has no event {position}")
        removal.check_against_log(_JOURNAL.parent, journal, events, stored)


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
