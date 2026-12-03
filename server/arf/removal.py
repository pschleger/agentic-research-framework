"""Removing a pack from a project: what a removal would take, and the removal
prepared in full. Nothing here writes or deletes.

What belongs to a pack, and where its files are, is `holdings`' to say. A
removal also offers, as candidates the owner may confirm, the working
directories named exactly after one of the pack's run or target IDs, one or
two levels below the project root, outside `runs/` and `.arf/`; a symbolic
link is neither a candidate nor followed to find one."""
from __future__ import annotations

import copy
import os
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable

from . import holdings
from .ledger.eventstore import MemoryLedger, event_hash
from .ledger.interface import KINDS, Actor, GuardError

# The top-level directories no candidate is looked for in.
NOT_SEARCHED = (".arf", "runs")


@dataclass
class Removal:
    """A removal ready to carry out. `events` is the complete new log, its
    `remove_pack` event last; `first_changed` is the first `seq` of the old
    log that is not kept as it is (the old length + 1 when only the new event
    is added); `removed` holds the removed records' IDs by kind; `paths` the
    paths to delete, relative to the project root; `artifacts` the hashes of
    the artifact files to delete; `summary` the event's `removed`."""
    pack: str
    events: list[dict]
    first_changed: int
    removed: dict[str, list[str]]
    paths: list[str]
    artifacts: list[str]
    summary: dict


def plan(ledger, root: Path, pack: str) -> dict:
    """What removing `pack` from the project at `root` would take, and the
    reasons it would be refused now (none when it can go). `artifacts` counts
    the files that would be deleted; `kept_artifacts` the files this pack
    names that a remaining record names too. `paths` lists the existing ones,
    with their bytes (None for a symbolic link or what cannot be read)."""
    return _assess(ledger, Path(root), pack, [])["plan"]


def prepare(ledger, root: Path, pack: str, also: Iterable[str], decision: dict,
            actor: Actor, clock: Callable[[], float]) -> Removal:
    """The removal of `pack`, with the candidate working directories `also`
    confirmed, the owner's `decision` recorded in its event at `clock`'s
    time. Raise GuardError with every reason it is refused."""
    found = _assess(ledger, Path(root), pack, list(also), clock)
    if found["plan"]["refusals"]:
        raise GuardError("; ".join(found["plan"]["refusals"]))
    new: MemoryLedger = found["ledger"]
    new.pack_removed(pack, found["summary"], decision, found["counter"], found["counted"], actor)
    events = new.export()
    old = found["events"]
    first_changed = next((seq for seq, (was, now) in enumerate(zip(old, events), start=1)
                          if was != now), len(old) + 1)
    return Removal(pack=pack, events=events, first_changed=first_changed,
                   removed=found["removed"], paths=found["paths"],
                   artifacts=found["artifacts"], summary=found["summary"])


def _assess(ledger, root: Path, pack: str, also: list,
            clock: Callable[[], float] | None = None) -> dict:
    """Everything a plan and a removal are made of, and the one list of
    reasons both give for refusing it."""
    events = ledger.export()
    records = holdings.pack_records(ledger, pack)
    removed = {kind: sorted(r["id"] for r in rows) for kind, rows in records.items() if rows}
    gone = {(kind, record_id) for kind, ids in removed.items() for record_id in ids}
    remaining = {kind: [r for r in ledger.query(kind) if (kind, r["id"]) not in gone]
                 for kind in KINDS}
    pack_events = holdings.pack_events(events, records)
    runs = sorted(records["Run"], key=lambda r: r["id"])

    where = holdings.paths(root, pack, [r["id"] for r in runs])
    listed = [(where["source"], "source"), (where["copies"], "copies")] + [
        (where["runs"][run_id], "run") for run_id in sorted(where["runs"])]
    on_disk = [(path, kind) for path, kind in listed
               if path is not None and os.path.lexists(path)]
    known = bool(records["Run"] or records["Target"]) or any(
        kind in ("source", "copies") for _, kind in on_disk)
    candidates = _candidates(root, {r["id"] for r in runs + records["Target"]})

    arf = root / ".arf"
    named = holdings.named_hashes(records)
    still_named = holdings.named_hashes(remaining)
    artifacts = sorted(sha for sha in named - still_named
                       if holdings.artifact_path(arf, sha) is not None)
    artifact_files = [holdings.artifact_path(arf, sha) for sha in artifacts]

    reasons = []
    if not known:
        reasons.append(f"no pack named {pack!r} is in the record or in the project")
    for run in runs:
        if run["state"] == "open":
            reasons.append(f"run {run['id']} of {pack} is open; end it first")
    confirmed = []
    for entry in also:
        if entry in candidates:
            confirmed.append(entry)
        else:
            reasons.append(f"{entry!r} is not one of the candidate working directories")
    to_delete = ([path for path, _ in on_disk] + [root / entry for entry in confirmed]
                 + [path for path in artifact_files if os.path.lexists(path)])
    for path in to_delete:
        reason = _unsafe(root, path)
        if reason:
            reasons.append(reason)
    new = None
    if known:
        taken = {e["seq"] for e in pack_events}
        try:
            new = MemoryLedger(_chained([e for e in events if e["seq"] not in taken]),
                               clock=clock or time.time)
        except (GuardError, KeyError, ValueError) as exc:
            reasons.append(f"the events that remain without {pack} do not replay: {exc}")

    counted: dict[str, set[str]] = {}
    for usage in records["Usage"]:
        transcript = usage.get("transcript")
        if isinstance(transcript, str) and usage.get("message_ids"):
            counted.setdefault(transcript, set()).update(usage["message_ids"])
    counts = {kind: len(ids) for kind, ids in removed.items()}
    ended = _ended(events)
    return {
        "plan": {
            "pack": pack, "known": known,
            "runs": [{"id": r["id"], "tier": r["tier"], "state": r["state"],
                      "hidden": r.get("hidden") is True, "ended_at": ended.get(r["id"])}
                     for r in runs],
            "events": len(pack_events), "records": counts,
            "artifacts": sum(1 for path in artifact_files if _regular_file(path)),
            "kept_artifacts": sum(1 for sha in named & still_named
                                  if _regular_file(holdings.artifact_path(arf, sha))),
            "paths": [{"path": _relative(root, path), "kind": kind, "bytes": _bytes(path)}
                      for path, kind in on_disk],
            "candidates": candidates, "refusals": reasons},
        "events": events, "ledger": new, "removed": removed, "artifacts": artifacts,
        "paths": list(dict.fromkeys(
            [_relative(root, path) for path, _ in on_disk] + confirmed)),
        "summary": {"runs": removed.get("Run", []), "targets": removed.get("Target", []),
                    "events": len(pack_events), "records": counts},
        "counter": _counter(ledger, events),
        "counted": {t: sorted(ids) for t, ids in sorted(counted.items())},
    }


def _chained(events: list[dict]) -> list[dict]:
    """The events numbered from 1 and chained again, each otherwise as it was."""
    chained, prev = [], ""
    for seq, event in enumerate(events, start=1):
        event = {**copy.deepcopy(event), "seq": seq, "prev": prev}
        prev = event_hash(event)
        chained.append(event)
    return chained


def _counter(ledger, events: list[dict]) -> int:
    """The highest ID number the record has issued: of its records, and the
    counters of earlier removals."""
    numbers = [int(r["id"].rsplit("-", 1)[1]) for kind in KINDS for r in ledger.query(kind)]
    numbers += [e["counter"] for e in events if e["op"] == "remove_pack"]
    return max(numbers, default=0)


def _ended(events: list[dict]) -> dict[str, str]:
    """When each run was ended: the time of the update that set its state to
    ended."""
    return {e["id"]: e["at"] for e in events
            if e["kind"] == "Run" and e["op"] == "update"
            and (e.get("data") or {}).get("state") == "ended"}


def _candidates(root: Path, ids: set[str]) -> list[str]:
    """The working directories named after one of `ids`, relative to `root`."""
    found = []
    if not ids:
        return found
    for first in _directories(root):
        if first.name in NOT_SEARCHED:
            continue
        if first.name in ids:
            found.append(first.name)
        found += [f"{first.name}/{second.name}" for second in _directories(Path(first.path))
                  if second.name in ids]
    return sorted(found)


def _directories(path: Path) -> list[os.DirEntry]:
    """The directories directly in `path`, symbolic links left out."""
    try:
        with os.scandir(path) as entries:
            return [e for e in entries if e.is_dir(follow_symlinks=False)]
    except OSError:
        return []


def _unsafe(root: Path, path: Path) -> str | None:
    """Why deleting `path` would follow a symbolic link or leave the
    project; None if it would not."""
    shown = _relative(root, path)
    if path.is_symlink():
        return f"{shown} is a symbolic link"
    try:
        base, real = root.resolve(), path.resolve()
    except (OSError, RuntimeError):
        return f"{shown} cannot be resolved"
    if not real.is_relative_to(base):
        return f"{shown} resolves outside the project"
    if real != base / path.relative_to(root):
        return f"{shown} is reached through a symbolic link"
    return None


def _relative(root: Path, path: Path) -> str:
    return path.relative_to(root).as_posix()


def _regular_file(path: Path | None) -> bool:
    return path is not None and not path.is_symlink() and path.is_file()


def _bytes(path: Path) -> int | None:
    """The bytes of the regular files under `path`, or of the file, following
    no symbolic link; None for a link or what cannot be read."""
    try:
        if path.is_symlink():
            return None
        if path.is_file():
            return path.lstat().st_size
        total, stack = 0, [path]
        while stack:
            with os.scandir(stack.pop()) as entries:
                for entry in entries:
                    if entry.is_dir(follow_symlinks=False):
                        stack.append(Path(entry.path))
                    elif entry.is_file(follow_symlinks=False):
                        total += entry.stat(follow_symlinks=False).st_size
        return total
    except OSError:
        return None
