"""What belongs to a pack: the records and events of its runs and targets, and
the artifacts those records name. `ledger` is anything with `.get(kind, id)`
and `.query(kind, **filters)`."""
from __future__ import annotations

from typing import Any, Mapping

from .ledger.interface import KINDS

# The fields of each kind of record that name an artifact by its hash.
ARTIFACT_FIELDS = {
    "Target": ("checker_hash",),
    "Artifact": ("sha256", "candidate_sha256"),
    "CheckRun": ("candidate_sha256", "checker_hash", "output_sha256"),
    "Review": ("candidate_sha256", "evidence_artifact"),
    "Defect": ("minimal_trace", "failing_candidate", "reproduce_output"),
    "CheckerDraft": ("sha256",),
    "Checker": ("sha256",),
    "Message": ("content_sha256",),
}


def artifact_hashes(kind: str, record: Mapping[str, Any]) -> list[str]:
    """The hashes of the artifacts `record` names, its branch definition's
    files among them."""
    named = [record.get(field) for field in ARTIFACT_FIELDS.get(kind, ())]
    if kind == "Target":
        named += list((record.get("definition_files") or {}).values())
    return [sha for sha in named if isinstance(sha, str) and sha]


def named_hashes(records: dict[str, list[dict]]) -> set[str]:
    """Every artifact hash the records name."""
    return {sha for kind, rows in records.items() for row in rows
            for sha in artifact_hashes(kind, row)}


def pack_names(ledger) -> list[str]:
    """The pack of every run and target, sorted, each once."""
    return sorted({r["pack"] for kind in ("Run", "Target") for r in ledger.query(kind)})


def pack_records(ledger, pack: str) -> dict[str, list[dict]]:
    """Every record of `pack`, by kind: its runs and targets, the attempts of
    those runs, what hangs from the attempts and the targets, what the runs
    recorded, and the decisions with no run that are about one of these."""
    runs = [r for r in ledger.query("Run") if r["pack"] == pack]
    targets = [t for t in ledger.query("Target") if t["pack"] == pack]
    run_ids = {r["id"] for r in runs}
    target_ids = {t["id"] for t in targets}
    attempts = [a for a in ledger.query("Attempt") if a["run_id"] in run_ids]
    attempt_ids = {a["id"] for a in attempts}
    records: dict[str, list[dict]] = {kind: [] for kind in KINDS}
    records["Run"], records["Target"], records["Attempt"] = runs, targets, attempts
    for kind in ("Artifact", "CheckRun", "Review", "Defect"):
        records[kind] = [r for r in ledger.query(kind) if r["attempt_id"] in attempt_ids]
    for kind in ("CheckerDraft", "Checker"):
        records[kind] = [r for r in ledger.query(kind) if r["target_id"] in target_ids]
    for kind in ("Message", "Usage"):
        records[kind] = [r for r in ledger.query(kind) if r["run_id"] in run_ids]
    held = {r["id"] for rows in records.values() for r in rows}
    records["Decision"] = [d for d in ledger.query("Decision")
                           if d.get("run_id") in run_ids
                           or (d.get("run_id") is None and d.get("subject") in held)]
    return records


def pack_events(events: list[dict], records: dict[str, list[dict]]) -> list[dict]:
    """The events on those records, in order."""
    held = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    return [e for e in events if (e["kind"], e["id"]) in held]
