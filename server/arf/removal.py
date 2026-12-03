"""Removing a pack from a project: what a removal would take, the removal
prepared in full, and carrying it out.

What belongs to a pack, and where its files are, is `holdings`' to say. A
removal also offers, as candidates the owner may confirm, the working
directories named exactly after one of the pack's run or target IDs, one or
two levels below the project root, outside `runs/`, `packs/` and `.arf/`
(whatever the case of their letters); a symbolic link is neither a candidate
nor followed to find one. A removal is refused when a directory it would
delete is the same file-system object as the source or the copies of
another pack or the directory of a remaining run, compared by device and
inode, not by name; and when another pack's name differs from the pack's
only in the case of its letters.

A removal is carried out through its journal, `.arf/removal/`:

    journal.json    {"format": 1, "pack", "store", "first_changed", "removed",
                    "paths", "artifacts"}: the pack, the store the record is
                    kept on, and `Removal`'s fields of the same names
    events.jsonl    the new log, one event per line as the file store keeps it
    begun           present once a replacement of the log that is not one step
                    (Cyoda's, see arf.cyoda.removal) has begun changing it

The journal is written in full, beside its place, and moved there in one
step before anything changes. Then the stored log is replaced by the new one,
the files are deleted, and last the journal is moved aside in one step and
deleted. Each step can be taken again with the same result, so a removal
that was interrupted is completed by taking every step again (`complete`);
until the journal is moved aside, the removal is not done, and the project's
record does not open without completing it.

Deleting takes nothing on trust from the journal, which is a file on disk:
each path is checked again to be one a removal of the journal's pack can
name, and to be inside the project and reached through no symbolic link, at
the moment it is deleted. A link is never followed, inside a directory being
deleted or above it. An artifact file a record of the new log names is not
deleted."""
from __future__ import annotations

import contextlib
import copy
import json
import logging
import os
import shutil
import stat
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path, PurePosixPath
from typing import Callable, Iterable

from . import holdings
from .ledger.eventstore import MemoryLedger, event_hash, verify_chain
from .ledger.filestore import event_line
from .ledger.interface import KINDS, Actor, GuardError

log = logging.getLogger(__name__)

# The top-level directories no candidate is looked for in.
NOT_SEARCHED = (".arf", "runs", "packs")

# The mode of the file store's log as the ledger creates it.
LOG_MODE = 0o644

# The journal's directory under `.arf/`, and its files.
JOURNAL = "removal"
JOURNAL_FILE = "journal.json"
EVENTS_FILE = "events.jsonl"
FORMAT = 1
# The mark, in the journal's directory, that a store's replacement of its
# log has begun.
BEGUN = "begun"
# The prefix of the directories under `.arf/` that a journal is written in
# before it is moved into place, and moved aside to once it is complete.
LEFTOVER = f".{JOURNAL}-"

# Why a removal is refused while an earlier one is not complete.
PENDING = ("an earlier removal is not complete: its journal is in .arf/removal/. Opening the "
           "project's record again completes it")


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
    if os.path.lexists(arf / JOURNAL):
        reasons.append(PENDING)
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
    others = sorted((set(holdings.pack_names(ledger)) | _names(root / "packs")
                     | _names(arf / "packs")) - {pack})
    for other in others:
        if other.casefold() == pack.casefold():
            reasons.append(f"pack {other!r} differs from {pack!r} only in the case of its "
                           "letters, so on a file system that ignores case they have the same "
                           "directories")
    stays = _staying(root, others, remaining["Run"])
    for path in [path for path, _ in on_disk] + [root / entry for entry in confirmed]:
        same = stays.get(_identity(path))
        if same is not None:
            reasons.append(f"{_relative(root, path)} is the same directory as {same}, "
                           "which stays")
    new = None
    if known:
        taken = {e["seq"] for e in pack_events}
        try:
            new = MemoryLedger(_chained([e for e in events if e["seq"] not in taken]),
                               clock=clock or time.time)
        except (GuardError, KeyError, ValueError) as exc:
            reasons.append(f"the events that remain without {pack} do not replay: "
                           f"{_message(exc)}")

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


def _message(exc: Exception) -> str:
    """What `exc` says: a KeyError's message as it was given, not quoted again."""
    if isinstance(exc, KeyError) and exc.args:
        return str(exc.args[0])
    return str(exc)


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


def _names(path: Path) -> set[str]:
    """The names of the directories directly in `path`, links left out."""
    return {entry.name for entry in _directories(path)}


def _identity(path: Path) -> tuple[int, int] | None:
    """The file-system object at `path`, a link itself and not what it points
    to, by its device and inode; None when nothing is there."""
    try:
        found = os.lstat(path)
    except OSError:
        return None
    return found.st_dev, found.st_ino


def _staying(root: Path, others: list[str], runs: list[dict]) -> dict[tuple[int, int], str]:
    """What stays on disk, by file-system object: the source and the copies
    of each pack of `others`, and the directory of each run of `runs`, each
    named with what it belongs to."""
    stays: dict[tuple[int, int], str] = {}
    for other in others:
        where = holdings.paths(root, other, [])
        for path in (where["source"], where["copies"]):
            if path is not None:
                stays.setdefault(_identity(path), f"{_relative(root, path)}, of pack {other!r}")
    for run in runs:
        path = holdings.paths(root, run["pack"], [run["id"]])["runs"].get(run["id"])
        if path is not None:
            stays.setdefault(_identity(path), f"{_relative(root, path)}, of run {run['id']}")
    stays.pop(None, None)
    return stays


def _not_searched(name: str) -> bool:
    """Whether `name` is a top-level directory no candidate is looked for in,
    in the case of any of its letters."""
    return name.casefold() in {kept.casefold() for kept in NOT_SEARCHED}


def _candidates(root: Path, ids: set[str]) -> list[str]:
    """The working directories named after one of `ids`, relative to `root`."""
    found = []
    if not ids:
        return found
    for first in _directories(root):
        if _not_searched(first.name):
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


# ---- carrying a removal out ------------------------------------------------

def write_journal(arf: Path, removal: Removal, store: str) -> None:
    """Write `removal`'s journal, for a record kept on `store`, into
    `arf/removal/`: both files into a new directory beside it, each synced,
    then the directory moved into place in one step. Raise GuardError when
    a journal is there already."""
    arf = Path(arf)
    target = arf / JOURNAL
    if os.path.lexists(target):
        raise GuardError(PENDING)
    journal = {"format": FORMAT, "pack": removal.pack, "store": store,
               "first_changed": removal.first_changed, "removed": removal.removed,
               "paths": removal.paths, "artifacts": removal.artifacts}
    _clear_leftovers(arf)
    partial = Path(tempfile.mkdtemp(dir=arf, prefix=LEFTOVER))
    try:
        _write_synced(partial / EVENTS_FILE, b"".join(event_line(e) for e in removal.events))
        _write_synced(partial / JOURNAL_FILE,
                      (json.dumps(journal, sort_keys=True) + "\n").encode("utf-8"))
        _sync_directory(partial)
        os.rename(partial, target)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise
    _sync_directory(arf)


def pending(arf: Path) -> dict | None:
    """The journal of a removal not yet complete, or None when there is
    none. Raise ValueError when the journal cannot be read or is not one."""
    directory = Path(arf) / JOURNAL
    if not os.path.lexists(directory):
        return None
    if directory.is_symlink() or not directory.is_dir():
        raise ValueError(f"{directory} is not a directory")
    try:
        journal = json.loads((directory / JOURNAL_FILE).read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"the removal's journal {directory / JOURNAL_FILE} cannot be read: "
                         f"{exc}") from exc
    if not _is_journal(journal):
        raise ValueError(f"{directory / JOURNAL_FILE} is not a removal's journal")
    return journal


def _is_journal(journal: object) -> bool:
    def strings(value: object) -> bool:
        return isinstance(value, list) and all(isinstance(v, str) for v in value)
    return (isinstance(journal, dict)
            and journal.get("format") == FORMAT
            and isinstance(journal.get("pack"), str)
            and isinstance(journal.get("store"), str)
            and type(journal.get("first_changed")) is int
            and isinstance(journal.get("removed"), dict)
            and all(isinstance(k, str) and strings(v) for k, v in journal["removed"].items())
            and strings(journal.get("paths")) and strings(journal.get("artifacts")))


def journal_events(arf: Path) -> list[dict]:
    """The new log the journal holds. Raise ValueError when it cannot be
    read, and ChainError when its chain is broken."""
    path = Path(arf) / JOURNAL / EVENTS_FILE
    try:
        with path.open("rb") as f:
            events = [json.loads(line.decode("utf-8")) for line in f if line.strip()]
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"the removal's new log {path} cannot be read: {exc}") from exc
    if not all(isinstance(event, dict) for event in events):
        raise ValueError(f"the removal's new log {path} holds a line that is not an event")
    verify_chain(events)
    return events


def replace_file_log(arf: Path) -> None:
    """Put the journal's new log in the place of the file store's log,
    `arf/ledger/events.jsonl`: written beside it with the log's mode (0644
    where there is no log) and synced, moved into place in one step, and the
    directory synced. A new log an interruption left beside it is deleted
    first. When the log already is the new one, nothing more is done;
    otherwise the journal is checked against it first (see
    `check_against_log`)."""
    arf = Path(arf)
    log_path = arf / "ledger" / "events.jsonl"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    beside = f".{log_path.name}."
    with os.scandir(log_path.parent) as entries:
        left = [Path(e.path) for e in entries if e.name.startswith(beside)
                and not e.is_dir(follow_symlinks=False)]
    for path in left:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(path)
    journal = pending(arf)
    if journal is None:
        raise ValueError(f"no removal's journal is in {arf / JOURNAL}")
    events = journal_events(arf)
    stored = _stored_events(log_path)
    if stored == events:
        return
    check_against_log(arf, journal, events, stored)
    try:
        mode = stat.S_IMODE(os.stat(log_path).st_mode)
    except FileNotFoundError:
        mode = LOG_MODE
    fd, partial = tempfile.mkstemp(dir=log_path.parent, prefix=beside)
    try:
        os.fchmod(fd, mode)
        with os.fdopen(fd, "wb") as f:
            f.write(b"".join(event_line(e) for e in events))
            f.flush()
            os.fsync(f.fileno())
        os.replace(partial, log_path)
    except BaseException:
        with contextlib.suppress(OSError):
            os.unlink(partial)
        raise
    _sync_directory(log_path.parent)


def mark_begun(arf: Path) -> None:
    """Mark, in the journal's directory under `arf`, that the replacement of
    the stored log has begun: the mark is synced, and the directory."""
    directory = Path(arf) / JOURNAL
    _write_synced(directory / BEGUN, b"")
    _sync_directory(directory)


def has_begun(arf: Path) -> bool:
    """Whether the replacement of the stored log is marked as begun."""
    return os.path.lexists(Path(arf) / JOURNAL / BEGUN)


def _stored_events(log_path: Path) -> list[dict]:
    """The events of the file store's log, complete lines only."""
    try:
        data = log_path.read_bytes()
    except FileNotFoundError:
        return []
    try:
        return [json.loads(line) for line in data.split(b"\n")[:-1] if line.strip()]
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise ValueError(f"the record's log {log_path} cannot be read: {exc}") from exc


def check_against_log(arf: Path, journal: dict, events: list[dict], stored: list[dict]) -> None:
    """Raise ValueError, naming the journal, unless the journal's new log
    `events` was made from the stored log `stored`: its events before
    `first_changed` are the stored ones, every later event but the last is a
    stored event, apart from `seq` and `prev`, in the stored order, and every
    stored event it leaves out is on a record the journal names as removed."""
    def bare(event: dict) -> dict:
        return {k: v for k, v in event.items() if k not in ("seq", "prev")}

    where = Path(arf) / JOURNAL
    mismatch = f"the removal's journal in {where} does not match the record's log"
    first = journal["first_changed"]
    if not 1 <= first <= len(events) or first - 1 > len(stored) or (
            events[:first - 1] != stored[:first - 1]):
        raise ValueError(f"{mismatch}: its events before seq {first} are not the log's")
    removed = {(kind, record_id) for kind, ids in journal["removed"].items()
               for record_id in ids}

    def left_out(event: dict) -> None:
        if (event.get("kind"), event.get("id")) not in removed:
            raise ValueError(f"{mismatch}: it leaves out the log's event {event.get('seq')}, "
                             "which is on no removed record")

    rest, at = stored[first - 1:], 0
    for event in events[first - 1:-1]:
        wanted = bare(event)
        while at < len(rest) and bare(rest[at]) != wanted:
            left_out(rest[at])
            at += 1
        if at == len(rest):
            raise ValueError(f"{mismatch}: its event {event.get('seq')} is not one of the "
                             "log's, in the log's order")
        at += 1
    for event in rest[at:]:
        left_out(event)


def delete_files(root: Path, journal: dict, keep: Iterable[str] = ()) -> list[str]:
    """Delete the journal's paths and artifact files from the project at
    `root`, and return those that remain, as the journal gives them. A path
    already gone is done. A path is not deleted, and remains, when it is not
    one a removal of the journal's pack names (its source, its copies, its
    runs' directories, or a working directory named after one of its run or
    target IDs), when it is or is reached through a symbolic link or lies
    outside the project, or when deleting it fails. An artifact whose hash
    is in `keep` is not deleted; an artifact directory it empties goes. The
    directories deleted from are synced; one that cannot be is logged."""
    root = Path(root)
    arf = root / ".arf"
    remaining, parents = [], {}
    for given in journal["paths"]:
        if not _named_by(journal, given) or not _delete(root, root / given):
            remaining.append(given)
        else:
            parents[(root / given).parent] = None
    keep = set(keep)
    for sha in journal["artifacts"]:
        if sha in keep:
            continue
        path = holdings.artifact_path(arf, sha)
        if path is None or not _delete(root, path, directory=False):
            remaining.append(path.relative_to(root).as_posix() if path is not None else sha)
            continue
        folder = path.parent
        parents[folder] = parents[folder.parent] = None
        if _unsafe(root, folder) is None:
            with contextlib.suppress(OSError):
                os.rmdir(folder)  # only when it is empty
    # What was deleted stays deleted before the journal goes, as far as the
    # directories can be synced: one that cannot is logged, and the removal
    # is done all the same.
    for parent in parents:
        if parent.is_dir() and _unsafe(root, parent) is None:
            try:
                _sync_directory(parent)
            except OSError as exc:
                log.warning("after deleting what the removal of pack %r names in %s, the "
                            "directory could not be synced: %s", journal["pack"], parent, exc)
    return remaining


def complete(root: Path, arf: Path,
             replace_log: Callable[[dict, list[dict]], None]) -> list[str] | None:
    """Complete the removal whose journal is in `arf`, for the project at
    `root`: check the journal's new log, make the journal durable, put the
    new log in the place of the stored one with `replace_log(journal,
    events)`, delete the files, and remove the journal. Return the paths that remain (see `delete_files`), or None when
    no removal is pending. Raise ValueError or ChainError, having changed
    nothing, when the new log does not verify, does not end in the removal
    of the journal's pack, does not replay, or holds a record the journal
    names as removed; and OSError, having changed nothing, when the journal
    cannot be made durable. `replace_log` refuses, the same way, a new log
    that was not made from the stored one (see `check_against_log`)."""
    root, arf = Path(root), Path(arf)
    journal = pending(arf)
    if journal is None:
        return None
    events = journal_events(arf)
    after = _checked(journal, events)
    # The journal is durable before anything changes.
    _sync_directory(arf / JOURNAL)
    _sync_directory(arf)
    replace_log(journal, events)
    remaining = delete_files(root, journal, keep=holdings.named_hashes(
        {kind: after.query(kind) for kind in KINDS}))
    # Moved aside in one step, the journal is gone at once; then deleted.
    _clear_leftovers(arf)
    os.rename(arf / JOURNAL, arf / f"{LEFTOVER}done")
    _sync_directory(arf)
    _clear_leftovers(arf)
    return remaining


def _clear_leftovers(arf: Path) -> None:
    """Delete what an interruption left behind under `arf/.removal-*`: the
    directories a journal was written in or moved aside to, and anything
    else by that name, a link itself and never what it points to."""
    with os.scandir(arf) as entries:
        leftovers = [(Path(e.path), e.is_dir(follow_symlinks=False)) for e in entries
                     if e.name.startswith(LEFTOVER)]
    for leftover, directory in leftovers:
        if directory:
            shutil.rmtree(leftover, ignore_errors=True)
        else:
            with contextlib.suppress(FileNotFoundError):
                os.unlink(leftover)


def _checked(journal: dict, events: list[dict]) -> MemoryLedger:
    """The new log replayed, once it is shown to be the journal's."""
    pack = journal["pack"]
    last = events[-1] if events else {}
    if (last.get("op"), last.get("kind"), last.get("id")) != ("remove_pack", "Pack", pack):
        raise ValueError(f"the removal's new log does not end in the removal of {pack}")
    try:
        after = MemoryLedger(events)
    except (GuardError, KeyError, ValueError) as exc:
        raise ValueError(f"the removal's new log does not replay: {_message(exc)}") from exc
    for kind, ids in journal["removed"].items():
        if kind not in KINDS:
            raise ValueError(f"the removal's journal names records of no kind {kind!r}")
        for record_id in ids:
            if not _is_id(kind, record_id):
                raise ValueError(f"the removal's journal names {record_id!r}, which is not "
                                 f"an ID of a {kind}")
            with contextlib.suppress(KeyError):
                after.get(kind, record_id)
                raise ValueError(f"the removal's journal names {kind} {record_id} as removed, "
                                 "and its new log holds it")
    summary = last["removed"]
    for kind, field in (("Run", "runs"), ("Target", "targets")):
        named = summary.get(field)
        if not isinstance(named, list) or sorted(journal["removed"].get(kind, [])) != sorted(
                str(i) for i in named):
            raise ValueError(f"the removal's journal and its new log name different "
                             f"{field} as removed")
    return after


def _named_by(journal: dict, given: str) -> bool:
    """Whether `given` is a path a removal of the journal's pack names: its
    source, its copies, a run's directory, or a working directory named after
    one of its run or target IDs, relative and without `..`."""
    parts = given.split("/")
    if not given or "\0" in given or PurePosixPath(given).is_absolute() or any(
            part in ("", ".", "..") for part in parts):
        return False
    runs = journal["removed"].get("Run", [])
    where = holdings.paths(Path("."), journal["pack"], runs)
    fixed = {path.as_posix() for path in
             [where["source"], where["copies"], *where["runs"].values()] if path is not None}
    if given in fixed:
        return True
    ids = set(runs) | set(journal["removed"].get("Target", []))
    return len(parts) <= 2 and not _not_searched(parts[0]) and parts[-1] in ids


def _is_id(kind: str, record_id: str) -> bool:
    """Whether `record_id` has the form of a ledger ID of a `kind` record."""
    prefix, _, number = record_id.rpartition("-")
    return prefix == kind.lower() and number.isascii() and number.isdigit()


def _delete(root: Path, path: Path, directory: bool = True) -> bool:
    """Delete `path`, a directory (only if `directory`) or a regular file,
    following no symbolic link; whether it is gone. It is checked as it is
    just before it is deleted."""
    try:
        if not os.path.lexists(path):
            return True
        if _unsafe(root, path) is not None:
            return False
        mode = os.lstat(path).st_mode
        if directory and stat.S_ISDIR(mode):
            shutil.rmtree(path)
        elif stat.S_ISREG(mode):
            os.unlink(path)
        else:
            return False
    except OSError:
        pass
    return not os.path.lexists(path)


def _write_synced(path: Path, data: bytes) -> None:
    with open(path, "wb") as f:
        f.write(data)
        f.flush()
        os.fsync(f.fileno())


def _sync_directory(path: Path) -> None:
    """Make the entries of directory `path` durable."""
    fd = os.open(path, os.O_RDONLY)
    try:
        os.fsync(fd)
    finally:
        os.close(fd)
