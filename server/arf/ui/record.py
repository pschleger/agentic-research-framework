"""Reading a project's event log, from either store, without writing to it.

`file_events` and `cyoda_events` fetch events (only reads: a file opened for
reading, GET and direct-search requests). `Record` replays them into a
read-only in-memory ledger and keeps the sound part of a damaged log: the
events before the first one that is out of sequence, does not carry the hash
of the one before it, or that the ledger's rules refuse.
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from arf.cyoda.client import CyodaClient, CyodaError
from arf.cyoda.ledger import read_content
from arf.ledger import ChainError, GuardError
from arf.ledger.eventstore import event_hash
from arf.replay import ExportLedger

REFUSED = (GuardError, KeyError, ValueError, TypeError, IndexError)


def file_events(arf: Path, after: int = 0) -> list[dict[str, Any]]:
    """The events with `seq` above `after` in `<arf>/ledger/events.jsonl`, in
    order. The file is only read: an unterminated last line (an append in
    progress) is ignored, and a missing file gives no events."""
    path = Path(arf) / "ledger" / "events.jsonl"
    try:
        data = path.read_bytes()
    except FileNotFoundError:
        return []
    lines = data.split(b"\n")[:-1]  # what follows the last newline is unfinished
    events = []
    for number, line in enumerate(lines, start=1):
        if not line.strip():
            continue
        try:
            event = json.loads(line.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError) as exc:
            raise ChainError(f"{path}: line {number} is not valid JSON ({exc})") from exc
        if not isinstance(event, dict):
            raise ChainError(f"{path}: line {number} is not an event")
        events.append(event)
    return [e for e in events if e.get("seq", 0) > after]


def cyoda_events(client: CyodaClient, after: int = 0) -> list[dict[str, Any]]:
    """The events with `seq` above `after` held in cyoda-go, sorted by `seq`."""
    if after == 0:
        entities = client.list("Event")
    else:
        try:
            entities = client.search("Event", {"type": "simple", "jsonPath": "$.seq",
                                               "operatorType": "GREATER_THAN", "value": after})
        except CyodaError as exc:
            if exc.code != "SEARCH_RESULT_LIMIT":
                raise
            entities = [e for e in client.list("Event") if e["data"].get("seq", 0) > after]
    events = []
    for entity in entities:
        try:
            event = json.loads(read_content(client, entity["data"]))
        except ValueError as exc:
            raise ChainError(f"Event entity {entity['meta']['id']} does not hold JSON "
                             f"({exc})") from exc
        if not isinstance(event, dict) or event.get("seq") != entity["data"].get("seq"):
            raise ChainError(f"Event entity {entity['meta']['id']} does not hold event "
                             f"{entity['data'].get('seq')}")
        events.append(event)
    events.sort(key=lambda e: e["seq"])
    return events


def _chained(events: list[dict[str, Any]]) -> tuple[int, str | None]:
    """How many leading events are in sequence and chained (the last of them
    confirmed by its successor, unless it is the final event), and why the
    next one is not."""
    prev = ""
    for position, event in enumerate(events, start=1):
        if not isinstance(event, dict) or event.get("seq") != position:
            seen = event.get("seq") if isinstance(event, dict) else None
            return position - 1, (f"event {position} is missing or out of sequence "
                                  f"(the log has seq {seen!r} where {position} belongs)")
        if event.get("prev") != prev:
            # Either the event before was altered or this one's `prev` was; the log
            # cannot say which, so the event before is not trusted either.
            if position == 1:
                return 0, "event 1 does not start the chain"
            return position - 2, (f"event {position - 1} or event {position} was altered: "
                                  f"event {position} does not follow the event before it")
        prev = event_hash(event)
    return len(events), None


class Record:
    """The sound prefix of an event log and the read-only ledger it replays to."""

    def __init__(self, events: list[dict[str, Any]], ledger: ExportLedger,
                 problem: str | None) -> None:
        self.events = events
        self.ledger = ledger
        self.problem = problem
        self.last_seq = len(events)

    @classmethod
    def from_events(cls, events: list[dict[str, Any]]) -> "Record":
        count, problem = _chained(events)
        good, ledger = 0, ExportLedger([])
        low, high = 0, count  # the longest prefix the ledger accepts lies in [low, high]
        try:
            ledger = ExportLedger(events[:count])
            good = count
        except REFUSED:
            # Replaying is all-or-nothing, and a prefix of an accepted prefix
            # is accepted, so the longest accepted prefix is found by halving.
            while low < high:
                middle = (low + high + 1) // 2
                try:
                    ledger = ExportLedger(events[:middle])
                    low = middle
                except REFUSED:
                    high = middle - 1
            good = low
            ledger = ExportLedger(events[:good])
            try:
                ExportLedger(events[:good + 1])
            except REFUSED as exc:
                problem = f"event {good + 1} is refused by the ledger's rules: {exc}"
        return cls(events[:good], ledger, problem)

    def extended(self, new: list[dict[str, Any]]) -> "Record":
        """The record over these events and `new` after them."""
        if not new:
            return self
        return Record.from_events(self.events + new)
