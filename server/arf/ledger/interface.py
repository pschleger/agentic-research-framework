"""The ledger interface the core uses. Any backing store (the file-based
reference in filestore.py, or cyoda-go) implements this Protocol.

Entities are plain dicts. Field names follow docs/BRIEF.md, section 4.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Iterable, Protocol

KINDS = ("Run", "Target", "Attempt", "Artifact", "CheckRun", "Review", "Defect")

REQUIRED_FIELDS: dict[str, tuple[str, ...]] = {
    "Run": ("scoring_target_id", "scoring_target_version", "baseline_rev", "fixture_rev",
            "verifiers", "required_reviews"),
    "Target": ("version", "role", "statement", "baseline_rev", "checker_hash"),
    "Attempt": ("run_id", "target_id", "target_version", "route", "claim"),
    "Artifact": ("attempt_id", "attempt_revision", "kind", "sha256"),
    "CheckRun": ("attempt_id", "attempt_revision", "candidate_sha256", "target_version",
                 "checker_hash", "baseline_rev", "fixture_rev", "verifier_id", "command",
                 "verdict", "scope"),
    "Review": ("attempt_id", "attempt_revision", "candidate_sha256", "referee_id",
               "assigned_check", "result"),
    "Defect": ("attempt_id", "attempt_revision", "root_cause", "stage_caught", "minimal_trace"),
}

VERDICTS = ("accepted", "unmet", "rejected_with_counterexample", "malformed", "alarm", "error")

ATTEMPT_STATES = ("open", "candidate", "in_review", "verified", "accepted",
                  "refuted", "known", "closed", "expired")


@dataclass(frozen=True)
class Actor:
    """Who performs an operation. role is one of: human_owner, coordinator,
    worker, referee, verifier, scheduler."""
    id: str
    role: str


class GuardError(Exception):
    """A transition or write was refused by a guard."""


class Ledger(Protocol):
    def create(self, kind: str, fields: dict[str, Any], actor: Actor) -> str:
        """Create an entity and return its ID. CheckRun may be created only by a
        registered verifier, and Review only by a referee."""

    def revise(self, attempt_id: str, changes: dict[str, Any], actor: Actor) -> int:
        """Create a new revision of an open Attempt and return its number."""

    def get(self, kind: str, entity_id: str, revision: int | None = None) -> dict[str, Any]:
        """Return an entity. For Attempts, revision None means the current one."""

    def query(self, kind: str, /, **filters: Any) -> list[dict[str, Any]]:
        """Return entities whose fields equal every filter value."""

    def transition(self, attempt_id: str, name: str, evidence: dict[str, Any],
                   actor: Actor) -> str:
        """Move an Attempt to state `name` if its guard passes; return the new state.
        Raise GuardError otherwise."""

    def freeze_checker(self, target_id: str, checker_hash: str, checker_author: str,
                       actor: Actor) -> None:
        """Record the frozen checker for a target version (human owner, once)."""

    def history(self, kind: str, entity_id: str) -> list[dict[str, Any]]:
        """Return every event that touched an entity, oldest first."""

    def export(self) -> Iterable[dict[str, Any]]:
        """Yield every event in order. Replaying them must rebuild the same state."""

    def put_artifact(self, data: bytes) -> str:
        """Store bytes in the content-addressed store and return their SHA-256."""
