"""File-based reference ledger.

State lives in memory and every operation is appended to events.jsonl, so a
run can be replayed and audited from that file alone. Each event carries the
hash of the one before it. Artifact bytes go into a content-addressed folder.
Intended for pilots and tests, not concurrent writers.
"""
from __future__ import annotations

import copy
import hashlib
import json
import os
import pathlib
from typing import Any, Iterable

from . import guards
from .interface import KINDS, REQUIRED_FIELDS, Actor, GuardError

CREATE_ROLES = {
    "CheckRun": {"verifier"},
    "Review": {"referee"},
    "Run": {"human_owner"},
    "Target": {"human_owner", "coordinator"},
}


class ChainError(Exception):
    """The event log is damaged: a line is not valid JSON, or an event does not
    carry the hash of the event before it."""


def event_hash(event: dict[str, Any]) -> str:
    return hashlib.sha256(json.dumps(event, sort_keys=True).encode("utf-8")).hexdigest()


def verify_chain(events: list[dict[str, Any]]) -> None:
    """Raise ChainError unless every event's `prev` is the hash of the event
    before it, and the first event's `prev` is empty."""
    prev = ""
    for position, event in enumerate(events, start=1):
        if event.get("prev") != prev:
            raise ChainError(f"event {position} does not follow the event before it")
        prev = event_hash(event)


class FileLedger:
    def __init__(self, root: str | pathlib.Path,
                 signature_check: guards.SignatureCheck | None = None) -> None:
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "artifacts").mkdir(exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self.signature_check = signature_check
        self._entities: dict[str, dict[str, dict[str, Any]]] = {k: {} for k in KINDS}
        self._revisions: dict[str, list[dict[str, Any]]] = {}
        self._events: list[dict[str, Any]] = []
        self._counter = 0
        self._replaying = False
        if self.events_path.exists():
            self.replay(self._read_events(self.events_path))

    # ---- events -------------------------------------------------------
    @staticmethod
    def _read_events(path: pathlib.Path) -> list[dict[str, Any]]:
        events = []
        with path.open("rb") as f:
            for number, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    events.append(json.loads(line.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ChainError(f"{path}: line {number} is not valid JSON ({exc})") from exc
        return events

    def _log(self, event: dict[str, Any]) -> None:
        prev = event_hash(self._events[-1]) if self._events else ""
        event = {"seq": len(self._events) + 1, "prev": prev, **event}
        self._events.append(event)
        if not self._replaying:
            line = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
            with self.events_path.open("ab") as f:
                f.write(line)
                f.flush()
                os.fsync(f.fileno())

    def replay(self, events: Iterable[dict[str, Any]]) -> None:
        """Re-apply events through the same guarded operations. A replay that
        raises GuardError means the event log does not justify its own state, and
        ChainError means the log itself was altered."""
        events = list(events)
        verify_chain(events)
        self._replaying = True
        try:
            for e in events:
                actor = Actor(**e["actor"])
                if e["op"] == "create":
                    self.create(e["kind"], e["data"], actor, _id=e["id"])
                elif e["op"] == "revise":
                    self.revise(e["id"], e["data"], actor)
                elif e["op"] == "transition":
                    self.transition(e["id"], e["to"], e["evidence"], actor)
                elif e["op"] == "freeze_checker":
                    self.freeze_checker(e["id"], e["data"]["checker_hash"],
                                        e["data"]["checker_author"], actor)
                else:
                    raise ValueError(f"unknown op {e['op']!r}")
        finally:
            self._replaying = False

    def export(self) -> Iterable[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self._events]

    # ---- writes -------------------------------------------------------
    def _new_id(self, kind: str) -> str:
        self._counter += 1
        return f"{kind.lower()}-{self._counter:06d}"

    def create(self, kind: str, fields: dict[str, Any], actor: Actor,
               _id: str | None = None) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        missing = [f for f in REQUIRED_FIELDS[kind] if f not in fields]
        if missing:
            raise ValueError(f"{kind} is missing fields: {', '.join(missing)}")
        allowed = CREATE_ROLES.get(kind)
        if allowed and actor.role not in allowed:
            raise GuardError(f"role {actor.role!r} may not create {kind}")
        if kind == "CheckRun":
            run = self._attempt_run(fields["attempt_id"])
            if actor.id != fields["verifier_id"] or actor.id not in run["verifiers"]:
                raise GuardError("CheckRun must be created by the registered verifier it names")
        if kind == "Review" and actor.id != fields["referee_id"]:
            raise GuardError("Review must be created by the referee it names")
        if kind in ("Artifact", "CheckRun", "Review", "Defect"):
            att = self.get("Attempt", fields["attempt_id"])
            if fields["attempt_revision"] > att["revision"]:
                raise ValueError("attempt_revision does not exist yet")

        entity_id = _id or self._new_id(kind)
        if _id:  # keep the counter ahead of replayed IDs
            self._counter = max(self._counter, int(_id.rsplit("-", 1)[1]))
        record = {"id": entity_id, **copy.deepcopy(fields)}
        if kind == "Attempt":
            record.update(revision=1, state="open", author=actor.id)
            self._revisions[entity_id] = [copy.deepcopy(record)]
        self._entities[kind][entity_id] = record
        self._log({"op": "create", "kind": kind, "id": entity_id,
                   "data": copy.deepcopy(fields), "actor": vars(actor)})
        return entity_id

    def revise(self, attempt_id: str, changes: dict[str, Any], actor: Actor) -> int:
        att = self._entities["Attempt"][attempt_id]
        if att["state"] != "open":
            raise GuardError("only an open attempt can be revised")
        forbidden = {"id", "revision", "state", "author", "run_id"} & set(changes)
        if forbidden:
            raise ValueError(f"cannot change {', '.join(sorted(forbidden))}")
        new = {**copy.deepcopy(att), **copy.deepcopy(changes),
               "revision": att["revision"] + 1, "author": actor.id}
        self._entities["Attempt"][attempt_id] = new
        self._revisions[attempt_id].append(copy.deepcopy(new))
        self._log({"op": "revise", "kind": "Attempt", "id": attempt_id,
                   "data": copy.deepcopy(changes), "actor": vars(actor)})
        return new["revision"]

    def transition(self, attempt_id: str, name: str, evidence: dict[str, Any],
                   actor: Actor) -> str:
        att = self._entities["Attempt"][attempt_id]
        guards.check(self, att, name, evidence, actor, self.signature_check)
        att["state"] = name
        self._revisions[attempt_id][-1]["state"] = name
        self._log({"op": "transition", "kind": "Attempt", "id": attempt_id,
                   "to": name, "evidence": copy.deepcopy(evidence), "actor": vars(actor)})
        return name

    def freeze_checker(self, target_id: str, checker_hash: str, checker_author: str,
                       actor: Actor) -> None:
        """Record the frozen checker for a target version. Allowed once, by the
        human owner. Until then, claims on the target cannot reach verified."""
        target = self._entities["Target"][target_id]
        if actor.role != "human_owner":
            raise GuardError("only the human owner freezes a checker")
        if target.get("checker_hash"):
            raise GuardError("this target version already has a frozen checker")
        if not checker_hash:
            raise ValueError("checker_hash is empty")
        target.update(checker_hash=checker_hash, checker_author=checker_author)
        self._log({"op": "freeze_checker", "kind": "Target", "id": target_id,
                   "data": {"checker_hash": checker_hash, "checker_author": checker_author},
                   "actor": vars(actor)})

    def put_artifact(self, data: bytes) -> str:
        digest = hashlib.sha256(data).hexdigest()
        path = self.root / "artifacts" / digest[:2] / digest
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return digest

    # ---- reads --------------------------------------------------------
    def _attempt_run(self, attempt_id: str) -> dict[str, Any]:
        return self.get("Run", self.get("Attempt", attempt_id)["run_id"])

    def get(self, kind: str, entity_id: str, revision: int | None = None) -> dict[str, Any]:
        if kind == "Attempt" and revision is not None:
            return copy.deepcopy(self._revisions[entity_id][revision - 1])
        return copy.deepcopy(self._entities[kind][entity_id])

    def query(self, kind: str, /, **filters: Any) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self._entities[kind].values()
                if all(e.get(k) == v for k, v in filters.items())]

    def history(self, kind: str, entity_id: str) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self._events
                if e["id"] == entity_id
                or (kind == "Attempt" and e.get("data", {}).get("attempt_id") == entity_id)]
