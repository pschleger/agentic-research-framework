"""The ledger interface the core uses. Any backing store (the file-based
reference in filestore.py, or cyoda-go) implements this Protocol.

Entities are plain dicts. Field names follow docs/BRIEF.md, section 4. Every
stored record carries `created_by`, the id and role of the actor that made it.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol

ROLES = ("human_owner", "coordinator", "worker", "referee", "checker_author", "service")

VERDICTS = ("accepted", "unmet", "rejected_with_counterexample", "malformed", "alarm", "error")

MODES = ("hands_on", "checkpoint", "autonomous")

# A run is open until the owner ends it.
RUN_STATES = ("open", "ended")

KINDS = ("Run", "Target", "Attempt", "Artifact", "CheckRun", "Review", "Defect",
         "Checker", "CheckerDraft", "Message", "Usage", "Decision", "Unit")

REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "Run": ("scoring_target_id", "scoring_target_version", "baseline_rev", "fixture_rev",
            "required_reviews", "pack", "pack_hash", "tier", "mode"),
    "Target": ("pack", "version", "role", "statement", "baseline_rev"),
    "Attempt": ("run_id", "target_id", "target_version", "instance", "route", "claim"),
    "Artifact": ("attempt_id", "attempt_revision", "kind", "sha256"),
    "CheckRun": ("attempt_id", "attempt_revision", "candidate_sha256", "target_version",
                 "checker_hash", "baseline_rev", "fixture_rev", "command", "exit_code",
                 "verdict", "scope", "environment_digest"),
    "Review": ("attempt_id", "attempt_revision", "candidate_sha256", "referee_id",
               "assigned_check", "result"),
    "Defect": ("attempt_id", "attempt_revision", "root_cause", "stage_caught", "minimal_trace"),
    "CheckerDraft": ("target_id", "sha256", "command"),
    "Checker": ("pack", "target_id", "target_version", "sha256", "command", "authors"),
    "Message": ("run_id", "sender", "recipient", "content_sha256"),
    "Usage": ("run_id", "agent_id", "role", "tokens"),
    # A decision of the owner's: the question put to them, their answer in
    # their own words, and the action taken on it.
    "Decision": ("run_id", "action", "question", "answer"),
    # A unit of work a run took from its pack's source: the source's ID for
    # it (`unit`), its parameters, its text for the agents, its lease and the
    # source's revision, and how it stands.
    "Unit": ("run_id", "unit", "params", "text", "lease", "revision", "state", "taken_at"),
}

# A unit is held from when it is taken until it settles in one of the other
# states. Only a held unit is handed back or kept by a beat; a lapsed unit
# may still be published.
UNIT_STATES = ("held", "published", "handed_back", "withdrawn", "lapsed")

ATTEMPT_STATES = ("open", "candidate", "in_review", "verified", "accepted",
                  "refuted", "known", "closed", "expired")

# A target is proposed until its checker is frozen. A branch target is active
# once its checker is frozen and the human owner has approved it.
TARGET_STATES = ("proposed", "checker_frozen", "active")


@dataclass(frozen=True)
class Actor:
    """Who performs an operation. role is one of ROLES; `service` is the ledger
    service acting for itself."""
    id: str
    role: str


class GuardError(Exception):
    """A transition or write was refused by a guard."""


class Ledger(Protocol):
    def create(self, kind: str, fields: dict[str, Any], actor: Actor) -> str:
        """Create an entity and return its ID. Each kind names the roles that
        may create it; CheckRun is created only by the service, and Review only
        by the referee it names."""

    def revise(self, attempt_id: str, changes: dict[str, Any], actor: Actor) -> int:
        """Create a new revision of an open Attempt, authored by the worker
        that holds it, and return its number."""

    def claim_attempt(self, attempt_id: str, actor: Actor) -> None:
        """Make a worker the holder of an open, unheld Attempt."""

    def release_attempt(self, attempt_id: str, actor: Actor) -> None:
        """Clear the holder of an open Attempt (coordinator or service)."""

    def update(self, kind: str, entity_id: str, changes: dict[str, Any], actor: Actor) -> None:
        """Change fields that are not part of the acceptance evidence: a Run's
        mode, and its state and final score when it ends; an Attempt's review
        slots; and the claim text of a revision that has no candidate yet."""

    def get(self, kind: str, entity_id: str, revision: int | None = None) -> dict[str, Any]:
        """Return an entity. For Attempts, revision None means the current one."""

    def query(self, kind: str, /, **filters: Any) -> list[dict[str, Any]]:
        """Return entities whose fields equal every filter value."""

    def transition(self, attempt_id: str, name: str, evidence: dict[str, Any],
                   actor: Actor) -> str:
        """Move an Attempt to state `name` if its guard passes; return the new state.
        Raise GuardError otherwise."""

    def freeze_checker(self, target_id: str, draft_id: str, actor: Actor) -> str:
        """Freeze a CheckerDraft as the target's checker (human owner, once per
        target version) and return the Checker ID."""

    def check_freeze(self, target_id: str, authors: Iterable[str], actor: Actor) -> None:
        """Raise GuardError unless `actor` may freeze, for the target, a
        checker whose drafts are written by `authors`. Writes nothing."""

    def approve_target(self, target_id: str, actor: Actor) -> None:
        """Record the human owner's approval of a branch target."""

    def mark_reproduced(self, defect_id: str, actor: Actor) -> None:
        """Mark a Defect reproduced (service only)."""

    def pack_removed(self, pack: str, removed: dict[str, Any], decision: dict[str, Any],
                     counter: int, counted: dict[str, list[str]], actor: Actor) -> None:
        """Record the owner's removal of a pack; no record changes. IDs stay
        above `counter` and `counted` message IDs stay counted."""

    def counted(self, transcript: str) -> set[str]:
        """The message IDs of `transcript` that removal events kept as counted."""

    def export(self) -> Iterable[dict[str, Any]]:
        """Yield every event in order. Replaying them must rebuild the same state."""

    def put_artifact(self, data: bytes) -> str:
        """Store bytes in the content-addressed store and return their SHA-256."""

    def get_artifact(self, sha256: str) -> bytes:
        """Return the stored bytes for a SHA-256."""
