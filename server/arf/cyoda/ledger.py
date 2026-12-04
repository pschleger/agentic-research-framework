"""The ledger kept in a cyoda-go instance. See docs/ledger-cyoda.md.

The event log is one `Event` entity per event, and it is the record the
ledger's state is rebuilt from. Besides it, every ledger record has one entity
of its kind, kept in step with the log, so that Cyoda's own history and
workflow states show the run: an Attempt's or a Target's state change fires
the workflow transition `to_<state>`. The entities are derived from the log.
An operation whose event is stored has happened, even if its entity could not
be written; such an entity is counted as behind and `resync()` brings it up to
date. When it is unknown whether an event was stored, the ledger takes no
more writes until it is opened again (LedgerHalted). A closed ledger takes
no more writes either: a pack's removal replaces the log under it (see
arf.cyoda.removal).

An event or record is written as JSON text with every non-ASCII character
escaped, so that Cyoda keeps it exactly. Text too large for one write is kept
in edge messages, in chunks, and the entity names them. Artifact bytes stay on
disk under `artifacts_root`.
"""
from __future__ import annotations

import hashlib
import json
import logging
import pathlib
import time
from typing import Any, Callable

from ..ledger.eventstore import ChainError, EventLedger, MemoryLedger, event_hash
from ..ledger.filestore import CLOSED, ArtifactFiles
from ..ledger.interface import KINDS, GuardError
from .client import CyodaClient, CyodaError
from .instance import DEFINITIONS

DEFAULT_CHUNK_THRESHOLD = 4 * 1024 * 1024  # bytes of escaped content in one write

# Kinds whose state is a Cyoda workflow, and the state each entity starts in.
INITIAL_STATES = {kind: json.loads((DEFINITIONS / "workflows" / f"{kind}.json").read_text())
                  ["initialState"] for kind in ("Attempt", "Target")}

# The fields that tell whether an entity holds a given version of its record.
_VERSION_FIELDS = ("ledger_id", "kind", "state", "seq", "actor", "length", "sha256")

log = logging.getLogger(__name__)

Key = tuple[str, str]  # (kind, ledger ID)


class LedgerHalted(RuntimeError):
    """The ledger no longer knows whether the event log holds what it holds
    in memory, so it takes no writes until it is opened again."""


def changed_records(event: dict[str, Any]) -> list[Key]:
    """The records an event changes. A pack's removal changes none."""
    if event["op"] == "remove_pack":
        return []
    keys = [(event["kind"], event["id"])]
    if event["op"] == "freeze_checker":
        keys.append(("Checker", event["checker_id"]))
    return keys


def _sha256(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8")).hexdigest()


def read_content(client: CyodaClient, data: dict[str, Any]) -> str:
    """The text an entity holds, inline or reassembled from its chunks.
    Raises ChainError if a chunk is missing or the text is not the one the
    entity describes."""
    chunks = data.get("chunks") or []
    if len(chunks) != data.get("chunk_count", 0):
        raise ChainError(f"{data.get('ledger_id')}: names {len(chunks)} chunks, "
                         f"not {data.get('chunk_count')}")
    if not chunks:
        text = data.get("record", "")
    else:
        pieces = []
        for number, message in enumerate(chunks):
            try:
                pieces.append(client.get_message(message)["content"])
            except CyodaError as exc:
                if exc.status != 404:
                    raise
                raise ChainError(f"{data.get('ledger_id')}: chunk {number} ({message}) "
                                 "is missing") from exc
        text = "".join(pieces)
    if len(text) != data.get("length") or _sha256(text) != data.get("sha256"):
        raise ChainError(f"{data.get('ledger_id')}: the text held is not the text described "
                         "by its length and hash")
    return text


def store_content(client: CyodaClient, text: str, subject: str, metadata: dict[str, Any],
                  chunk_threshold: int) -> dict[str, Any]:
    """The content fields of an entity that holds `text`. Text whose JSON
    would carry more than `chunk_threshold` bytes is stored first, in edge
    messages no larger than that, and the fields name them in order."""
    fields = {"record": text, "chunks": [], "chunk_count": 0, "length": len(text),
              "sha256": _sha256(text)}
    if len(json.dumps(text)) <= chunk_threshold:
        return fields
    size = max(1, chunk_threshold // 2)  # escaping at most doubles a piece
    chunks = [client.create_message(subject, text[start:start + size],
                                    {**metadata, "chunk": number})
              for number, start in enumerate(range(0, len(text), size))]
    return {**fields, "record": "", "chunks": chunks, "chunk_count": len(chunks)}


def event_data(client: CyodaClient, event: dict[str, Any], chunk_threshold: int) -> dict[str, Any]:
    """The data of the Event entity that holds `event`, its chunks stored
    first if it needs any."""
    return {"seq": event["seq"], "prev": event["prev"], "kind": event["kind"],
            "ledger_id": event["id"],
            **store_content(client, json.dumps(event, sort_keys=True), "arf.Event",
                            {"seq": event["seq"]}, chunk_threshold)}


def stored_event(client: CyodaClient, entity: dict[str, Any]) -> dict[str, Any]:
    """The event an Event entity holds. Raises ChainError if it cannot be
    read, or is not the event of the entity's seq."""
    data = entity["data"]
    try:
        event = json.loads(read_content(client, data))
    except ValueError as exc:
        raise ChainError(f"Event entity {entity['meta']['id']} does not hold JSON "
                         f"({exc})") from exc
    if not isinstance(event, dict) or event.get("seq") != data.get("seq"):
        raise ChainError(f"Event entity {entity['meta']['id']} does not hold "
                         f"event {data.get('seq')}")
    return event


def resync_entities(client: CyodaClient, events: list[dict[str, Any]],
                    chunk_threshold: int = DEFAULT_CHUNK_THRESHOLD) -> tuple[int, int]:
    """Bring every record's entity up to date with the event log `events`,
    as a ledger opened on that log does (see `CyodaLedger.resync`), without
    reading the log from Cyoda. Returns how many entities it changed and how
    many it left behind."""
    given = _GivenLog(client, events, chunk_threshold)
    return given.resynced, given.behind()


class CyodaLedger(ArtifactFiles, EventLedger):
    def __init__(self, client: CyodaClient, artifacts_root: str | pathlib.Path,
                 chunk_threshold: int = DEFAULT_CHUNK_THRESHOLD,
                 clock: Callable[[], float] = time.time) -> None:
        self.artifacts_root = pathlib.Path(artifacts_root)
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self._open(client, chunk_threshold, clock)

    def _open(self, client: CyodaClient, chunk_threshold: int,
              clock: Callable[[], float]) -> None:
        """Load and replay the event log, then resync the record entities."""
        self.client = client
        self.chunk_threshold = chunk_threshold
        self._mirror: dict[Key, dict[str, Any]] = {}  # each record's entity, as last seen
        self._behind: set[Key] = set()
        self._unlisted: set[str] = set()  # kinds whose entities could not be listed
        self._halted: str | None = None  # why the ledger takes no more writes
        self._closed = False
        EventLedger.__init__(self, clock)
        self.resynced = self.resync()  # how many entities loading brought up to date

    def close(self) -> None:
        """Take no more writes: every later write is refused with
        GuardError and changes nothing."""
        self._closed = True

    def put_artifact(self, data: bytes) -> str:
        if self._closed:
            raise GuardError(CLOSED)
        return super().put_artifact(data)

    # ---- content ------------------------------------------------------
    def _content(self, text: str, subject: str, metadata: dict[str, Any]) -> dict[str, Any]:
        """The content fields that hold `text` (see `store_content`)."""
        return store_content(self.client, text, subject, metadata, self.chunk_threshold)

    # ---- events -------------------------------------------------------
    def _load_events(self) -> list[dict[str, Any]]:
        events = [stored_event(self.client, entity) for entity in self.client.list("Event")]
        events.sort(key=lambda e: e["seq"])
        for position, event in enumerate(events, start=1):
            if event["seq"] != position:
                problem = "is stored twice" if event["seq"] < position else "is missing"
                raise ChainError(f"event {min(event['seq'], position)} {problem}")
        return events

    def _append_event(self, event: dict[str, Any]) -> None:
        """Store the event's chunks, if it needs any, then its Event entity,
        which commits it. A create whose answer was lost, or that cyoda-go
        refused because the seq is taken, is settled by reading back what the
        log holds at that seq."""
        if self._closed:
            raise GuardError(CLOSED)
        if self._halted is not None:
            raise LedgerHalted(self._halted)
        try:
            self.client.create("Event", event_data(self.client, event, self.chunk_threshold))
        except CyodaError as exc:
            if exc.status != 0 and exc.code != "UNIQUE_VIOLATION":
                raise  # refused, and nothing was stored
            self._settle(event, exc)

    def _settle(self, event: dict[str, Any], failure: CyodaError) -> None:
        """Return if the log holds this event, so the operation happened.
        Re-raise the failure if the log holds no event at its seq. Otherwise
        the log and memory may disagree, and the ledger takes no more writes."""
        seq = event["seq"]
        try:
            stored = self._load_events_at(seq)
        except Exception as exc:
            problem = (f"event {seq} may or may not be in the event log ({failure}), and the "
                       f"log could not be read back ({exc})")
        else:
            if stored and event_hash(stored[0]) == event_hash(event):
                return
            if not stored and failure.status == 0:
                raise failure
            if stored:
                problem = (f"event {seq} was not stored: the event log already holds another "
                           f"event {seq}, so this ledger is behind the log")
            else:
                problem = (f"event {seq} may or may not be in the event log: cyoda-go refused "
                           f"it ({failure}) but holds no event {seq}")
        self._halted = f"{problem}. The ledger takes no writes until it is reopened"
        log.error("%s", self._halted)
        raise LedgerHalted(self._halted) from failure

    def _load_events_at(self, seq: int) -> list[dict[str, Any]]:
        """The events the log holds at `seq`."""
        return [json.loads(read_content(self.client, e["data"]))
                for e in self.client.list("Event") if e["data"].get("seq") == seq]

    @property
    def halted(self) -> str | None:
        """Why the ledger takes no more writes, or None while it takes them."""
        return self._halted

    # ---- entities -----------------------------------------------------
    def behind(self) -> int:
        """How many records' entities are known to be behind the event log."""
        return len(self._behind)

    def _project(self, event: dict[str, Any]) -> None:
        for key in changed_records(event):
            changes = [e for e in self._events if key in changed_records(e)]
            self._sync_logged(key, changes)

    def resync(self) -> int:
        """Bring every record's entity up to date with the event log, from
        what Cyoda holds now. Returns how many entities it changed. Entities
        that cannot be read stay behind and are logged; they never stop the
        ledger opening."""
        self._mirror, self._unlisted = self._list_entities()
        history: dict[Key, list[dict[str, Any]]] = {}
        for event in self._events:
            for key in changed_records(event):
                history.setdefault(key, []).append(event)
        self._behind = set()
        return sum(self._sync_logged(key, changes) for key, changes in history.items())

    def _list_entities(self) -> tuple[dict[Key, dict[str, Any]], set[str]]:
        """Each record's entity, and the kinds that could not be listed."""
        mirror: dict[Key, dict[str, Any]] = {}
        unlisted: set[str] = set()
        for kind in KINDS:
            try:
                entities = self.client.list(kind)
            except Exception as exc:
                unlisted.add(kind)
                log.warning("the Cyoda entities of kind %s could not be listed: %s", kind, exc)
                continue
            for entity in entities:
                try:
                    data = entity["data"]
                    ledger_id, seq = data["ledger_id"], data.get("seq", 0)
                    if not isinstance(ledger_id, str) or type(seq) is not int:
                        raise TypeError("ledger_id is not a string or seq is not an integer")
                    found = {"id": entity["meta"]["id"], "state": entity["meta"]["state"],
                             "data": data}
                    seen = mirror.get((kind, ledger_id))
                    if seen is None or seq > seen["data"].get("seq", 0):
                        mirror[(kind, ledger_id)] = found
                except (KeyError, TypeError, AttributeError) as exc:
                    log.warning("a Cyoda %s entity is not the entity of a ledger record "
                                "(%s: %s): %s", kind, type(exc).__name__, exc,
                                (entity.get("meta") or {}).get("id")
                                if isinstance(entity, dict) else None)
        return mirror, unlisted

    def _sync_logged(self, key: Key, changes: list[dict[str, Any]]) -> bool:
        """Sync one entity. A failure leaves it behind, with a warning, and
        never fails the operation whose event is already stored."""
        try:
            changed = self._sync(key, changes)
        except Exception as exc:  # the event is stored: the operation has happened
            self._behind.add(key)
            log.warning("the Cyoda entity of %s %s is behind the event log: %s", *key, exc)
            return False
        self._behind.discard(key)
        return changed

    def _version(self, key: Key, record: dict[str, Any], event: dict[str, Any]) -> dict[str, Any]:
        """The entity data for `record` as `event` left it, without its content."""
        kind, ledger_id = key
        data = {"ledger_id": ledger_id, "kind": kind}
        if kind in INITIAL_STATES:
            data["state"] = record["state"]
        return {**data, "seq": event["seq"], "actor": event["actor"]}

    def _holds(self, key: Key, record: dict[str, Any], event: dict[str, Any]) -> bool:
        entity = self._mirror.get(key)
        if entity is None:
            return False
        text = json.dumps(record, sort_keys=True)
        expected = {**self._version(key, record, event), "length": len(text),
                    "sha256": _sha256(text)}
        held = {field: entity["data"].get(field) for field in _VERSION_FIELDS if field in expected}
        return held == expected and ("state" not in expected
                                     or entity["state"] == expected["state"])

    def _sync(self, key: Key, changes: list[dict[str, Any]]) -> bool:
        """Write each version of the record the entity has not seen, in order,
        so Cyoda's history and transitions follow the event log. Returns
        whether anything was written."""
        kind, ledger_id = key
        if kind in self._unlisted:
            raise CyodaError(0, f"the {kind} entities could not be listed at the last resync")
        current = self._entities[kind][ledger_id]
        if self._holds(key, current, changes[-1]):
            return False
        entity = self._mirror.get(key)
        seen = entity["data"].get("seq", 0) if entity is not None else 0
        missing = [e for e in changes if e["seq"] > seen] or changes[-1:]
        for event in missing:
            record = (current if event is changes[-1]
                      else MemoryLedger(self._events[:event["seq"]]).get(kind, ledger_id))
            self._write(key, record, event)
        return True

    def _write(self, key: Key, record: dict[str, Any], event: dict[str, Any]) -> None:
        kind, ledger_id = key
        data = {**self._version(key, record, event),
                **self._content(json.dumps(record, sort_keys=True), f"arf.{kind}",
                                {"ledger_id": ledger_id, "seq": event["seq"]})}
        entity = self._mirror.get(key)
        if entity is None:
            entity_id = self.client.create(kind, data)
            entity = self._mirror[key] = {"id": entity_id, "state": INITIAL_STATES.get(kind),
                                          "data": data}
            if kind not in INITIAL_STATES or record["state"] == entity["state"]:
                return
        transition = None
        if kind in INITIAL_STATES and record["state"] != entity["state"]:
            transition = f"to_{record['state']}"
        self.client.update(entity["id"], data, transition)
        self._mirror[key] = {"id": entity["id"],
                             "state": record["state"] if transition else entity["state"],
                             "data": data}


class _GivenLog(CyodaLedger):
    """The record entities of a given event log: the log is replayed from
    memory, not read from Cyoda, and nothing is written but entities."""

    def __init__(self, client: CyodaClient, events: list[dict[str, Any]],
                 chunk_threshold: int) -> None:
        self._given = events
        self._open(client, chunk_threshold, time.time)

    def _load_events(self) -> list[dict[str, Any]]:
        return self._given
