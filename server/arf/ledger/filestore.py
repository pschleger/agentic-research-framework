"""File-based reference ledger.

An event-sourced ledger whose events are appended to events.jsonl, so a run
can be replayed and audited from that file alone. Artifact bytes go into a
content-addressed folder. Intended for pilots and tests, not concurrent writers.
"""
from __future__ import annotations

import contextlib
import hashlib
import json
import os
import pathlib
import tempfile
from typing import Any

from .eventstore import ChainError, EventLedger, event_hash, verify_chain

__all__ = ["ArtifactFiles", "ChainError", "FileLedger", "event_hash", "verify_chain"]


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
                 artifacts_root: str | pathlib.Path | None = None) -> None:
        self.root = pathlib.Path(root)
        self.root.mkdir(parents=True, exist_ok=True)
        self.artifacts_root = (pathlib.Path(artifacts_root) if artifacts_root is not None
                               else self.root / "artifacts")
        self.artifacts_root.mkdir(parents=True, exist_ok=True)
        self.events_path = self.root / "events.jsonl"
        super().__init__()

    # ---- events -------------------------------------------------------
    def _load_events(self) -> list[dict[str, Any]]:
        if not self.events_path.exists():
            return []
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
        line = (json.dumps(event, sort_keys=True) + "\n").encode("utf-8")
        with self.events_path.open("ab") as f:
            f.write(line)
            f.flush()
            os.fsync(f.fileno())
