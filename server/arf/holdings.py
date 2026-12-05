"""What belongs to a pack: the records and events of its runs and targets, the
artifacts those records name, and where its files are. `ledger` is anything
with `.get(kind, id)` and `.query(kind, **filters)`. A path is built only from
a value that is a name: a pack name, a run ID or an artifact's hash; any
other value a record holds gives no path."""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Iterable, Mapping

from .ledger.interface import KINDS
from .registry import _is_name

HASH = re.compile(r"[0-9a-f]{64}")  # an artifact's name: its SHA-256 in lower-case hex
RUN_ID = re.compile(r"run-[0-9]+")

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
    return [sha for sha in named if is_hash(sha)]


def is_hash(value: object) -> bool:
    return isinstance(value, str) and HASH.fullmatch(value) is not None


def named_hashes(records: dict[str, list[dict]]) -> set[str]:
    """Every artifact hash the records name."""
    return {sha for kind, rows in records.items() for row in rows
            for sha in artifact_hashes(kind, row)}


def pack_names(ledger) -> list[str]:
    """The pack of every run and target, sorted, each once."""
    return sorted({r["pack"] for kind in ("Run", "Target") for r in ledger.query(kind)})


def _no_records() -> dict[str, list[dict]]:
    return {kind: [] for kind in KINDS}


def partition(ledger) -> dict[str, dict[str, list[dict]]]:
    """Every pack's records, by kind, each kind queried once: a pack's runs and
    targets, the attempts of those runs, what hangs from the attempts and the
    targets, what the runs recorded (messages, usage and the units they took),
    and the decisions with no run that are about one of these. A pack with
    neither run nor target has no entry."""
    parts: dict[str, dict[str, list[dict]]] = {}
    of: dict[str, dict[str, str]] = {"Run": {}, "Target": {}, "Attempt": {}}  # id -> pack

    def put(kind: str, record: dict, pack: str | None) -> None:
        if pack is not None:
            parts.setdefault(pack, _no_records())[kind].append(record)
            if kind in of:
                of[kind][record["id"]] = pack

    for kind in ("Run", "Target"):
        for record in ledger.query(kind):
            put(kind, record, record["pack"])
    for record in ledger.query("Attempt"):
        put("Attempt", record, of["Run"].get(record["run_id"]))
    for kind, field, owner in (("Artifact", "attempt_id", "Attempt"),
                               ("CheckRun", "attempt_id", "Attempt"),
                               ("Review", "attempt_id", "Attempt"),
                               ("Defect", "attempt_id", "Attempt"),
                               ("CheckerDraft", "target_id", "Target"),
                               ("Checker", "target_id", "Target"),
                               ("Message", "run_id", "Run"), ("Usage", "run_id", "Run"),
                               ("Unit", "run_id", "Run")):
        for record in ledger.query(kind):
            put(kind, record, of[owner].get(record[field]))
    held: dict[str, set[str]] = {}  # record id -> the packs holding it
    for pack, records in parts.items():
        for rows in records.values():
            for row in rows:
                held.setdefault(row["id"], set()).add(pack)
    for decision in ledger.query("Decision"):
        run_id = decision.get("run_id")
        if run_id is not None:
            put("Decision", decision, of["Run"].get(run_id))
        else:
            for pack in sorted(held.get(decision.get("subject"), ())):
                put("Decision", decision, pack)
    return parts


def pack_records(ledger, pack: str) -> dict[str, list[dict]]:
    """Every record of `pack`, by kind, as `partition` assigns them."""
    return partition(ledger).get(pack, _no_records())


def pack_events(events: list[dict], records: dict[str, list[dict]]) -> list[dict]:
    """The events on those records, in order."""
    held = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    return [e for e in events if (e["kind"], e["id"]) in held]


def paths(root: Path, pack: str, run_ids: Iterable[str]) -> dict:
    """Where a pack's files are in the project at `root`: its source
    (`packs/<pack>`), the service's copies of it (`.arf/packs/<pack>`) and each
    run's working files (`runs/<run id>`). A pack name that is not a name gives
    None for the first two; a run ID that is not the ledger's is left out."""
    root = Path(root)
    good = _is_name(pack)
    runs = {}
    for run_id in run_ids:
        path = _child(root / "runs", run_id) if (
            isinstance(run_id, str) and RUN_ID.fullmatch(run_id)) else None
        if path is not None:
            runs[run_id] = path
    return {"source": _child(root / "packs", pack) if good else None,
            "copies": _child(root / ".arf" / "packs", pack) if good else None,
            "runs": runs}


def artifact_path(arf: Path, sha: str) -> Path | None:
    """Where the artifact with hash `sha` is kept under `arf`; None if `sha` is
    not a hash."""
    if not is_hash(sha):
        return None
    return _child(Path(arf) / "artifacts" / sha[:2], sha)


def _child(parent: Path, name: str) -> Path | None:
    """`parent / name` if that is a path directly in `parent`, links not
    resolved."""
    path = parent / name
    return path if path.parent == parent else None
