"""Event-sourced ledger.

State lives in memory and is rebuilt by replaying the ledger's events through
the same guarded operations. Every operation appends an event after its checks
pass and before it changes state, so an event the store refuses leaves the
ledger as it was. Each event carries the hash of the one before it and `at`,
the time it was recorded (UTC, ISO 8601), which the chain covers like every
other field. Subclasses decide where events are kept and where artifact
bytes live.
"""
from __future__ import annotations

import abc
import copy
import functools
import hashlib
import json
import time
from typing import Any, Callable, Iterable

from . import guards
from .interface import KINDS, MODES, REQUIRED_FIELDS, RUN_STATES, VERDICTS, Actor, GuardError

CREATE_ROLES: dict[str, set[str]] = {
    "Run": {"human_owner"},
    "Target": {"human_owner", "coordinator"},
    "Attempt": {"coordinator", "worker"},
    "Artifact": {"worker", "referee", "service"},
    "CheckRun": {"service"},
    "Review": {"referee"},
    "Defect": {"referee", "service"},
    "CheckerDraft": {"checker_author"},
    "Checker": {"service"},
    "Message": {"service"},
    "Usage": {"service"},
    "Decision": {"human_owner"},
    "Unit": {"service"},
}

# (kind, field) -> roles that may change it through update().
UPDATABLE: dict[tuple[str, str], set[str]] = {
    ("Run", "mode"): {"human_owner"},
    ("Run", "mode_history"): {"human_owner"},
    ("Run", "state"): {"human_owner"},
    ("Run", "final_best"): {"human_owner"},
    ("Run", "final_score"): {"human_owner"},
    ("Run", "covered"): {"human_owner"},
    ("Run", "instances"): {"human_owner"},
    ("Run", "hidden"): {"human_owner"},
    # What a run's source said when it told the run to take no more units.
    ("Run", "stopped"): {"service"},
    ("Attempt", "review_slots"): {"coordinator", "service"},
    ("Attempt", "claim"): {"worker"},
    ("Attempt", "notes"): {"worker"},
    # What the pack's publish step did with an accepted result.
    ("Attempt", "publication"): {"service"},
    ("Unit", "state"): {"service"},
    ("Unit", "reason"): {"service"},
    ("Unit", "settled_at"): {"service"},
    ("Unit", "release"): {"service"},
    # Who gave a settled unit's reason: its source, or the service itself.
    ("Unit", "reason_from"): {"service"},
}

REVISION_FIXED = {"id", "revision", "state", "author", "claimed_by", "review_slots",
                  "run_id", "target_id", "target_version", "created_by"}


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


def _refuse(message: str) -> None:
    raise GuardError(message)


def _operation(method: Callable[..., Any]) -> Callable[..., Any]:
    """Project the event an operation logged once the operation has applied it.
    Replayed events are not projected."""
    @functools.wraps(method)
    def run(self: "EventLedger", *args: Any, **kwargs: Any) -> Any:
        start = len(self._events)
        result = method(self, *args, **kwargs)
        if not self._replaying:
            for event in self._events[start:]:
                self._project(copy.deepcopy(event))
        return result
    return run


def recorded_at(seconds: float) -> str:
    """A time as events carry it: UTC, ISO 8601, to the second."""
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(seconds))


class EventLedger(abc.ABC):
    """`clock` gives the time, in seconds since the epoch, that each new
    event records."""

    def __init__(self, clock: Callable[[], float] = time.time) -> None:
        self.clock = clock
        self._entities: dict[str, dict[str, dict[str, Any]]] = {k: {} for k in KINDS}
        self._revisions: dict[str, list[dict[str, Any]]] = {}
        self._events: list[dict[str, Any]] = []
        self._counter = 0
        self._counted: dict[str, set[str]] = {}  # transcript -> messages removal events kept
        self._replaying = False
        # The time of the event being replayed, which its operation logs again.
        self._replayed_at: str | None = None
        self.replay(self._load_events())

    # ---- store --------------------------------------------------------
    @abc.abstractmethod
    def _load_events(self) -> list[dict[str, Any]]:
        """The stored events, in order. Raise ChainError if they cannot be read."""

    @abc.abstractmethod
    def _append_event(self, event: dict[str, Any]) -> None:
        """Store one new event. Raising refuses the operation."""

    def _project(self, event: dict[str, Any]) -> None:
        """Called after a new event is stored and applied."""

    # ---- events -------------------------------------------------------
    def _log(self, op: str, kind: str, entity_id: str, actor: Actor, **payload: Any) -> None:
        """Append an event. Every operation logs after its checks pass and
        before it changes state, so an event the store refuses leaves the
        ledger as it was. Replayed events are not stored again."""
        prev = event_hash(self._events[-1]) if self._events else ""
        event = {"seq": len(self._events) + 1, "prev": prev, "op": op, "kind": kind,
                 "id": entity_id, "actor": {"id": actor.id, "role": actor.role},
                 **copy.deepcopy(payload)}
        event["at"] = self._replayed_at if self._replaying else recorded_at(self.clock())
        try:
            json.dumps(event, sort_keys=True)
        except TypeError as exc:
            raise ValueError(f"a ledger value cannot be written as JSON: {exc}") from exc
        if not self._replaying:
            self._append_event(copy.deepcopy(event))
        self._events.append(event)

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
                op = e["op"]
                self._replayed_at = e["at"]
                if op == "create":
                    self.create(e["kind"], e["data"], actor, _id=e["id"])
                elif op == "revise":
                    self.revise(e["id"], e["data"], actor)
                elif op == "transition":
                    self.transition(e["id"], e["to"], e["evidence"], actor)
                elif op == "claim":
                    self.claim_attempt(e["id"], actor)
                elif op == "release":
                    self.release_attempt(e["id"], actor)
                elif op == "update":
                    self.update(e["kind"], e["id"], e["data"], actor)
                elif op == "freeze_checker":
                    self.freeze_checker(e["id"], e["draft_id"], actor, _checker_id=e["checker_id"])
                elif op == "approve_target":
                    self.approve_target(e["id"], actor)
                elif op == "mark_reproduced":
                    self.mark_reproduced(e["id"], actor)
                elif op == "remove_pack":
                    self.pack_removed(e["id"], e["removed"], e["decision"], e["counter"],
                                      e["counted"], actor)
                else:
                    raise ValueError(f"unknown op {op!r}")
        finally:
            self._replaying = False
            self._replayed_at = None

    def export(self) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self._events]

    # ---- writes -------------------------------------------------------
    def _next_id(self, kind: str) -> str:
        """The ID the next new entity takes. The counter moves when it is stored."""
        return f"{kind.lower()}-{self._counter + 1:06d}"

    def _stored(self, kind: str, entity_id: str) -> dict[str, Any]:
        try:
            return self._entities[kind][entity_id]
        except KeyError:
            raise KeyError(f"no {kind} with id {entity_id!r}") from None

    def _store(self, kind: str, entity_id: str, fields: dict[str, Any],
               actor: Actor) -> dict[str, Any]:
        self._counter = max(self._counter, int(entity_id.rsplit("-", 1)[1]))
        record = {"id": entity_id, **copy.deepcopy(fields),
                  "created_by": {"id": actor.id, "role": actor.role}}
        self._entities[kind][entity_id] = record
        return record

    @_operation
    def create(self, kind: str, fields: dict[str, Any], actor: Actor,
               _id: str | None = None) -> str:
        if kind not in KINDS:
            raise ValueError(f"unknown kind {kind!r}")
        missing = [f for f in REQUIRED_FIELDS[kind] if f not in fields]
        if missing:
            raise ValueError(f"{kind} is missing fields: {', '.join(missing)}")
        if actor.role not in CREATE_ROLES[kind]:
            _refuse(f"role {actor.role!r} may not create {kind}")

        extra: dict[str, Any] = {}
        if kind in ("Artifact", "CheckRun", "Review", "Defect"):
            att = self.get("Attempt", fields["attempt_id"])
            if fields["attempt_revision"] > att["revision"]:
                raise ValueError("attempt_revision does not exist yet")
        if kind == "Artifact" and fields["kind"] == "candidate":
            if actor.role != "worker" or actor.id != att.get("claimed_by"):
                _refuse("only the worker that holds the attempt adds a candidate")
            if att["state"] != "open":
                _refuse("a candidate is added only to an open attempt")
            if fields["attempt_revision"] != att["revision"]:
                _refuse("a candidate is added only to the current revision")
        if kind == "CheckRun" and fields["verdict"] not in VERDICTS:
            raise ValueError(f"unknown verdict {fields['verdict']!r}")
        if kind == "Review" and actor.id != fields["referee_id"]:
            _refuse("Review must be created by the referee it names")
        if kind == "Defect":
            if actor.id in guards.attempt_authors(self, att):
                _refuse("a Defect is never filed by an author of the attempt")
            extra["reproduced"] = False
        if kind == "Unit":
            self._stored("Run", fields["run_id"])
            guards.check_new_unit(self, fields)
            extra.update(reason=fields.get("reason"), settled_at=fields.get("settled_at"))
        if kind == "CheckerDraft":
            self._stored("Target", fields["target_id"])
            extra["author"] = actor.id
        if kind == "Target":
            extra.update(state="proposed", checker_hash="", checker_id=None)
        if kind == "Attempt":
            holder = actor.id if actor.role == "worker" else None
            extra.update(revision=1, state="open", author=holder, claimed_by=holder)

        entity_id = _id or self._next_id(kind)
        self._log("create", kind, entity_id, actor, data=fields)
        record = self._store(kind, entity_id, {**fields, **extra}, actor)
        if kind == "Attempt":
            self._revisions[entity_id] = [copy.deepcopy(record)]
        return entity_id

    def _set_attempt(self, attempt_id: str, **changes: Any) -> None:
        """Change bookkeeping fields on an attempt and its current revision."""
        self._entities["Attempt"][attempt_id].update(copy.deepcopy(changes))
        self._revisions[attempt_id][-1].update(copy.deepcopy(changes))

    @_operation
    def revise(self, attempt_id: str, changes: dict[str, Any], actor: Actor) -> int:
        att = self._stored("Attempt", attempt_id)
        if att["state"] != "open":
            _refuse("only an open attempt can be revised")
        if actor.role != "worker" or actor.id != att["claimed_by"]:
            _refuse("only the worker that holds the attempt revises it")
        forbidden = REVISION_FIXED & set(changes)
        if forbidden:
            raise ValueError(f"cannot change {', '.join(sorted(forbidden))}")
        self._log("revise", "Attempt", attempt_id, actor, data=changes)
        new = {**copy.deepcopy(att), **copy.deepcopy(changes),
               "revision": att["revision"] + 1, "author": actor.id}
        self._entities["Attempt"][attempt_id] = new
        self._revisions[attempt_id].append(copy.deepcopy(new))
        return new["revision"]

    @_operation
    def claim_attempt(self, attempt_id: str, actor: Actor) -> None:
        att = self._stored("Attempt", attempt_id)
        if actor.role != "worker":
            _refuse("only a worker claims an attempt")
        if att["state"] != "open":
            _refuse("only an open attempt can be claimed")
        if att["claimed_by"] is not None:
            _refuse(f"attempt {attempt_id} is already claimed")
        changes = {"claimed_by": actor.id}
        if att["author"] is None:
            changes["author"] = actor.id
        self._log("claim", "Attempt", attempt_id, actor)
        self._set_attempt(attempt_id, **changes)

    @_operation
    def release_attempt(self, attempt_id: str, actor: Actor) -> None:
        att = self._stored("Attempt", attempt_id)
        if actor.role not in ("coordinator", "service"):
            _refuse("only the coordinator or the ledger service releases an attempt")
        if att["state"] != "open":
            _refuse("only an open attempt can be released")
        self._log("release", "Attempt", attempt_id, actor)
        self._set_attempt(attempt_id, claimed_by=None)

    @_operation
    def update(self, kind: str, entity_id: str, changes: dict[str, Any], actor: Actor) -> None:
        record = self._stored(kind, entity_id)
        for field in changes:
            roles = UPDATABLE.get((kind, field))
            if roles is None:
                _refuse(f"{kind}.{field} cannot be changed")
            if actor.role not in roles:
                _refuse(f"role {actor.role!r} may not change {kind}.{field}")
        if kind == "Run" and "mode" in changes:
            if changes["mode"] not in MODES:
                raise ValueError(f"unknown mode {changes['mode']!r}")
            if record.get("mode_locked"):
                _refuse("this run's mode is locked")
        if kind == "Run" and "state" in changes and changes["state"] not in RUN_STATES:
            raise ValueError(f"unknown run state {changes['state']!r}")
        if kind == "Unit":
            guards.check_unit_change(record, changes)
        if kind == "Attempt" and {"claim", "notes"} & set(changes):
            if actor.id != record["claimed_by"]:
                _refuse("only the worker that holds the attempt changes its claim")
            if guards.current_candidate(self, record) is not None:
                _refuse("a revision with a candidate is immutable; revise the attempt")
        self._log("update", kind, entity_id, actor, data=changes)
        if kind == "Attempt":
            self._set_attempt(entity_id, **changes)
        else:
            record.update(copy.deepcopy(changes))

    @_operation
    def transition(self, attempt_id: str, name: str, evidence: dict[str, Any],
                   actor: Actor) -> str:
        att = self._stored("Attempt", attempt_id)
        guards.check(self, att, name, evidence, actor)
        self._log("transition", "Attempt", attempt_id, actor, to=name, evidence=evidence)
        self._set_attempt(attempt_id, state=name)
        return name

    @_operation
    def freeze_checker(self, target_id: str, draft_id: str, actor: Actor,
                       _checker_id: str | None = None) -> str:
        """Freeze a draft as the target's checker. Allowed once per target
        version, by the human owner. Until then, claims on the target cannot
        reach verified. The Checker's authors are the authors of every draft
        written for the target. The target becomes active if it is
        approved, and checker_frozen otherwise."""
        target = self._stored("Target", target_id)
        draft = self._stored("CheckerDraft", draft_id)
        drafts = self.query("CheckerDraft", target_id=target_id)
        authors = sorted({d["author"] for d in drafts})
        self.check_freeze(target_id, authors, actor)
        if draft["target_id"] != target_id:
            _refuse("the draft was written for a different target")
        if not draft["sha256"]:
            raise ValueError("the draft has no hash")
        checker_id = _checker_id or self._next_id("Checker")
        self._log("freeze_checker", "Target", target_id, actor, draft_id=draft_id,
                  checker_id=checker_id)
        # A branch target's checker belongs to the run that opened the branch.
        belongs = {"run_id": target.get("run_id")} if target["role"] == "branch" else {}
        self._store("Checker", checker_id, {
            "pack": target["pack"], "target_id": target_id,
            "target_version": target["version"], "sha256": draft["sha256"],
            "command": draft["command"], "authors": authors, "draft_id": draft_id,
            **belongs}, actor)
        target.update(checker_hash=draft["sha256"], checker_id=checker_id)
        target["state"] = "active" if target.get("approved_by") else "checker_frozen"
        return checker_id

    def check_freeze(self, target_id: str, authors: Iterable[str], actor: Actor) -> None:
        """Raise GuardError unless `actor` may freeze, for the target, a
        checker whose drafts are written by `authors`. Writes nothing, so a
        caller can ask before it creates the drafts."""
        target = self._stored("Target", target_id)
        if actor.role != "human_owner":
            _refuse("only the human owner freezes a checker")
        if target["checker_hash"]:
            _refuse("this target version already has a frozen checker")
        if target["role"] == "branch":
            attempt_authors = set()
            for att in self._entities["Attempt"].values():
                attempt_authors |= guards.attempt_authors(self, att)
            if attempt_authors & set(authors):
                _refuse("an author of a checker draft for this target also authored an attempt")
        else:
            for att in self.query("Attempt", target_id=target_id,
                                  target_version=target["version"]):
                if self.query("Artifact", attempt_id=att["id"], kind="candidate"):
                    _refuse("a candidate already exists for this target version")

    @_operation
    def approve_target(self, target_id: str, actor: Actor) -> None:
        """Record the human owner's approval of a branch target. An approved
        target with a frozen checker is active."""
        target = self._stored("Target", target_id)
        if actor.role != "human_owner":
            _refuse("only the human owner approves a branch target")
        if target["role"] != "branch":
            _refuse("only a branch target is approved")
        self._log("approve_target", "Target", target_id, actor)
        target["approved_by"] = actor.id
        if target["state"] == "checker_frozen":
            target["state"] = "active"

    @_operation
    def mark_reproduced(self, defect_id: str, actor: Actor) -> None:
        defect = self._stored("Defect", defect_id)
        if actor.role != "service":
            _refuse("only the ledger service marks a Defect reproduced")
        self._log("mark_reproduced", "Defect", defect_id, actor)
        defect["reproduced"] = True

    @_operation
    def pack_removed(self, pack: str, removed: dict[str, Any], decision: dict[str, Any],
                     counter: int, counted: dict[str, list[str]], actor: Actor) -> None:
        """Record that the owner removed `pack` and what went with it:
        `removed` holds `runs` and `targets` (IDs), `events` (how many) and
        `records` (a count per kind). The event changes no record. It keeps
        the ID counter at `counter` or above, so no removed ID is issued
        again, and `counted`, the IDs of the messages each transcript had
        counted, so they are not counted again."""
        if actor.role != "human_owner":
            _refuse("only the human owner removes a pack")
        if not (isinstance(pack, str) and pack):
            _refuse("a removed pack is named by a non-empty string")
        if not (isinstance(removed, dict) and isinstance(decision, dict)):
            _refuse("a removal holds `removed` and `decision` as objects")
        if not (isinstance(counter, int) and not isinstance(counter, bool) and counter >= 0):
            _refuse("a removal's counter is an integer, zero or more")
        if not (isinstance(counted, dict) and all(
                isinstance(t, str) and isinstance(ids, list)
                and all(isinstance(i, str) for i in ids) for t, ids in counted.items())):
            _refuse("a removal's counted messages are lists of IDs by transcript")
        self._log("remove_pack", "Pack", pack, actor, removed=removed, decision=decision,
                  counter=counter, counted=counted)
        self._counter = max(self._counter, counter)
        for transcript, ids in counted.items():
            self._counted.setdefault(transcript, set()).update(ids)

    def counted(self, transcript: str) -> set[str]:
        """The IDs of the transcript's messages that removal events kept as
        counted."""
        return set(self._counted.get(transcript, ()))

    # ---- reads --------------------------------------------------------
    def get(self, kind: str, entity_id: str, revision: int | None = None) -> dict[str, Any]:
        if kind == "Attempt" and revision is not None:
            self._stored(kind, entity_id)
            return copy.deepcopy(self._revisions[entity_id][revision - 1])
        return copy.deepcopy(self._stored(kind, entity_id))

    def query(self, kind: str, /, **filters: Any) -> list[dict[str, Any]]:
        return [copy.deepcopy(e) for e in self._entities[kind].values()
                if all(e.get(k) == v for k, v in filters.items())]


class MemoryLedger(EventLedger):
    """A ledger over the given events that keeps new events in memory only."""

    def __init__(self, events: Iterable[dict[str, Any]] = (),
                 clock: Callable[[], float] = time.time) -> None:
        self._given = list(events)
        super().__init__(clock)

    def _load_events(self) -> list[dict[str, Any]]:
        return self._given

    def _append_event(self, event: dict[str, Any]) -> None:
        """Nothing is stored beyond the ledger's own list of events."""
