"""File-based reference ledger.

An event-sourced ledger whose events are appended to events.jsonl, so a run
can be replayed and audited from that file alone. Artifact bytes go into a
content-addressed folder. Intended for pilots and tests, not concurrent writers.

A last line with no newline is an append whose call never returned (the
process or machine stopped part way). Opening the ledger moves those bytes
to `events.jsonl.partial-<n>` beside the log, with a warning, and opens with
the events before them. A complete line that is not an event, or a broken
chain, is an error.

A closed ledger takes no more writes: the log may be replaced under it (see
arf.removal), and a call still holding it is refused and changes nothing.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import logging
import os
import pathlib
import tempfile
import time
from typing import Any, Callable

from .eventstore import ChainError, EventLedger, event_hash, verify_chain
from .interface import GuardError

__all__ = ["ArtifactFiles", "ChainError", "FileLedger", "event_hash", "event_line",
           "verify_chain"]

log = logging.getLogger(__name__)

CLOSED = ("the ledger this call was given has been closed and takes no more writes; nothing "
          "was changed. Call again")


def event_line(event: dict[str, Any]) -> bytes:
    """An event as one line of events.jsonl."""
    return (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")


class ArtifactFiles:
    """Artifact bytes in a content-addressed folder, `artifacts_root`."""

    artifacts_root: pathlib.Path

    def artifact_path(self, sha256: str) -> pathlib.Path:
        return self.artifacts_root / sha256[:2] / sha256

    def put_artifact(self, data: bytes) -> str:
        """Store `data` under its SHA-256. The bytes are written to a file
        beside the address, synced, and moved there in one step, so a file
        under a content address always holds all of its bytes."""
        digest = hashlib.sha256(data).hexdigest()
        path = self.artifact_path(digest)
        if not path.exists():
            path.parent.mkdir(parents=True, exist_ok=True)
            fd, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{digest}.")
            try:
                with os.fdopen(fd, "wb") as f:
                    f.write(data)
                    f.flush()
                    os.fsync(f.fileno())
                os.replace(partial, path)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.unlink(partial)
                raise
        return digest

    def get_artifact(self, sha256: str) -> bytes:
        try:
            return self.artifact_path(sha256).read_bytes()
        except OSError:
            raise KeyError(f"no artifact with hash {sha256!r}") from None


class FileLedger(ArtifactFiles, EventLedger):
    """The event log in `<root>/events.jsonl`; artifacts in `artifacts_root`,
    `<root>/artifacts` unless given."""

    def __init__(self, root: str | pathlib.Path,
                 artifacts_root: str | pathlib.Path | None = None,
                 clock: Callable[[], float] = time.time) -> None:
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.artifacts_root = (pathlib.Path(artifacts_root) if artifacts_root is not None
                               else self.root / "artifacts")
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        self._closed = False
        super().__init__(clock)

    def close(self) -> None:
        """Take no more writes: every later write is refused with
        GuardError and changes nothing."""
        self._closed = True

    def put_artifact(self, data: bytes) -> str:
        if self._closed:
            raise GuardError(CLOSED)
        return super().put_artifact(data)

    # ---- events -------------------------------------------------------
    def _set_aside_partial_line(self) -> None:
        """Move an unterminated last line out of the log, into the first free
        `events.jsonl.partial-<n>`."""
        with self.events_path.open("rb+") as f:
            data = f.read()
            if not data or data.endswith(b"\n"):
                return
            cut = data.rfind(b"\n") + 1
            n = 1
            while self.events_path.with_name(f"{self.events_path.name}.partial-{n}").exists():
                n += 1
            kept = self.events_path.with_name(f"{self.events_path.name}.partial-{n}")
            kept.write_bytes(data[cut:])
            f.truncate(cut)
            f.flush()
            os.fsync(f.fileno())
        log.warning("%s ended in an event that was never completely written; its %d bytes "
                    "are kept in %s and the ledger opens with the events before it",
                    self.events_path, len(data) - cut, kept)

    def _load_events(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
        self._set_aside_partial_line()
        events = []
        with self.events_path.open("rb") as f:
            for number, line in enumerate(f, start=1):
                if not line.strip():
                    continue
                try:
                    events.append(json.loads(line.decode("utf-8")))
                except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                    raise ChainError(f"{self.events_path}: line {number} is not valid JSON "
                                     f"({exc})") from exc
        return events

    def _append_event(self, event: dict[str, Any]) -> None:
        """Append one line. An append that fails part way is cut back to the
        log's size before it, so no later event is joined to partial bytes."""
        if self._closed:
            raise GuardError(CLOSED)
        line = event_line(event)
        fd = os.open(self.events_path, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            size = os.fstat(fd).st_size
            try:
                written = 0
                while written < len(line):
                    written += os.write(fd, line[written:])
                os.fsync(fd)
            except BaseException:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, size)
                raise
        finally:
            os.close(fd)
