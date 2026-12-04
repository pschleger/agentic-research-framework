"""A project as the UI holds it: which store its record is in, the Cyoda
instance that store needs, the record read from it, and the files in `.arf/`.

Nothing here writes to the record or takes the ledger lock. The Cyoda instance
is only started, never provisioned, and is stopped on close only when this
object started it and no session serves the project. A process recorded as the
project's instance is never signalled here, and while one lives nothing is
launched beside it: two processes must not run on one data directory.
"""
from __future__ import annotations

import json
import os
import shutil
import time
from pathlib import Path
from typing import Callable

from arf.cyoda.client import CyodaClient, CyodaError
from arf.cyoda.instance import CyodaInstance
from arf.holdings import HASH
from arf.inbox import served
from arf.ledger import ChainError
from arf.pack import Pack, PackError
from arf.registry import PackRegistry
from arf.ui.record import Record, cyoda_events, file_events

REFRESH_S = 1.0
DISK_REFRESH_S = 10.0


class UiProject:
    def __init__(self, root: Path, clock: Callable[[], float] = time.time) -> None:
        self.root = Path(root)
        self.arf = self.root / ".arf"
        self.clock = clock
        self._record = Record.from_events([])
        self._read_at: float | None = None
        self._read_problem: str | None = None
        self._reading: str | None = None  # how the last read from Cyoda went
        self._instance: CyodaInstance | None = None
        self._client: CyodaClient | None = None
        self._disk: dict[Path, tuple[float, int | None]] = {}
        # Counts the times the record was read again from the start, from a
        # value that differs between processes (microseconds, which a page
        # reads exactly) so that a page loaded before a restart can tell.
        self._epoch = time.time_ns() // 1000

    # ---- what the project is -----------------------------------------------
    def _store(self) -> str | None:
        try:
            return (self.arf / "store").read_text(encoding="utf-8").strip() or None
        except OSError:
            return None

    def _missing(self, store: str | None) -> str | None:
        """What a record in Cyoda needs and does not have, and what to do."""
        if store != "cyoda":
            return None
        if shutil.which("cyoda") is None:
            return ("this project's record is kept in Cyoda and the cyoda binary is not on "
                    "PATH: install cyoda or put it on PATH, then reload")
        if not (self.arf / "cyoda" / "client.json").is_file():
            return (f"there is no client secret in {self.arf / 'cyoda' / 'client.json'}: "
                    "open the project in a Claude Code session once, so that its Cyoda "
                    "instance is set up, then reload")
        if self._ports() is None:
            return (f"{self.arf / 'cyoda' / 'ports.json'} does not name the instance's ports: "
                    "open the project in a Claude Code session once, then reload")
        return None

    def status(self) -> dict:
        store = self._store()
        problem = self._missing(store)
        instance = None
        if store == "cyoda":
            instance = "unavailable" if problem is not None else self._reading
        return {"name": self.root.name, "path": str(self.root),
                "record": (self.arf / "store").exists(), "store": store,
                "instance": instance, "problem": problem, "read_problem": self._read_problem,
                "record_epoch": self.record_epoch}

    # ---- the record ----------------------------------------------------------
    @property
    def record_epoch(self) -> int:
        """A number that changes by one each time the record is read again
        from the start because it was no longer an extension of the one held,
        and that starts at a value that differs between processes. A page that keeps events
        across reads drops them when this changes."""
        return self._epoch

    def ports(self) -> list[int] | None:
        return self._ports()

    def _ports(self) -> list[int] | None:
        try:
            ports = json.loads((self.arf / "cyoda" / "ports.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        ok = isinstance(ports, list) and len(ports) == 3 and all(type(p) is int for p in ports)
        return ports if ok else None

    def _cyoda_client(self) -> CyodaClient:
        if self._instance is None:
            self._instance = CyodaInstance(self.arf, shutil.which("cyoda"), *self._ports(),
                                           detached=True)
        if self._client is None:
            self._client = self._instance.client()
        return self._client

    def _fetch(self, store: str, after: int) -> list[dict]:
        if store == "file":
            return file_events(self.arf, after)
        self._reading = None
        try:
            events = cyoda_events(self._cyoda_client(), after)
        except ChainError:
            self._reading = "running"  # it answered; what it holds is damaged
            raise
        except CyodaError as exc:
            if exc.status != 0:
                raise
            events = self._fetch_after_start(after)
        self._reading = "running"
        return events

    def _fetch_after_start(self, after: int) -> list[dict]:
        """The instance does not answer: start it on the ports kept now, or
        attach to the process recorded for the project, and read once more.
        Raise RuntimeError with the reason if that fails."""
        try:
            held = self._instance
            ours = held.running() and (held.launched or self._ports() == [
                held.http_port, held.grpc_port, held.admin_port])
            if not ours:
                # A process this object launched and still runs stays its own,
                # so that closing stops it. Anything else is forgotten,
                # unsignalled: the ports may have been chosen anew, and the
                # process may be a session's by now.
                held.release()
                self._instance = None
            self._client = None
            self._cyoda_client()
            self._instance.start(replace=False)
            return cyoda_events(self._cyoda_client(), after)
        except (CyodaError, RuntimeError, OSError) as exc:
            self._reading = "unavailable"
            if isinstance(exc, CyodaError):  # Cyoda's own text may hold a token
                cause = ("it could not be reached" if exc.status == 0
                         else f"it answered with HTTP status {exc.status}")
            else:
                cause = str(exc) or type(exc).__name__
            raise RuntimeError(
                f"The project's Cyoda instance cannot be read: {cause}. Cyoda's log is "
                f"{self.arf / 'cyoda' / 'cyoda.log'}.") from exc

    def record(self) -> Record:
        """The record as of at most a second ago. Raise if the project's Cyoda
        instance cannot be read; the next call tries again.

        The held record is extended by the events stored after it. The fetch
        starts at the held record's last event, which must come back as it is
        held: if it is missing or differs, the stored record is no longer an
        extension of the held one (it was rewritten, as when a pack is
        removed) and is read again from the start, and `record_epoch` counts
        that. A damaged record is held as its sound prefix; the damaged rest
        comes back with the same last event, so it is not read in full each
        time."""
        now = self.clock()
        if self._read_at is not None and now - self._read_at < REFRESH_S:
            return self._record
        store = self._store()
        if store not in ("file", "cyoda") or self._missing(store) is not None:
            return self._record
        try:
            self._record = self._read(store)
            self._read_problem = None
        except ChainError as exc:
            self._read_problem = str(exc)
        self._read_at = now
        return self._record

    def _read(self, store: str) -> Record:
        held = self._record
        last = held.last_seq
        if last == 0:
            return held.extended(self._fetch(store, 0))
        new = self._fetch(store, last - 1)
        if new and new[0] == held.events[-1]:
            return held.extended(new[1:])
        stored = self._fetch(store, 0)
        if not stored:
            # A stored log is never empty while a record is held (a removal
            # leaves its own event): the store is read at a bad moment.
            raise ChainError("the record could not be read: the store holds no event; "
                             "it is read again on the next call")
        record = Record.from_events(stored)
        self._epoch += 1
        self._disk.clear()
        return record

    # ---- files ---------------------------------------------------------------
    def pack(self, run: dict) -> Pack | None:
        """The copy of the pack the run started with, or None if it is missing
        or cannot be loaded."""
        try:
            return PackRegistry(self.arf, sources=self.root / "packs").at(
                run["pack"], run["pack_hash"])
        except (KeyError, PackError, OSError, ValueError):
            return None

    def disk(self, path: Path) -> int | None:
        """The bytes of the regular files under `path` (or of the file), not
        following symbolic links; None if there is no such path, it is a
        symbolic link, it lies outside the project or it cannot be read. Kept
        for DISK_REFRESH_S seconds."""
        path = Path(path)
        now = self.clock()
        kept = self._disk.get(path)
        if kept is not None and now - kept[0] < DISK_REFRESH_S:
            return kept[1]
        size = self._measure(path)
        self._disk[path] = (now, size)
        return size

    def _measure(self, path: Path) -> int | None:
        try:
            if path.is_symlink():
                return None
            path.resolve().relative_to(self.root.resolve())
            if path.is_file():
                return path.lstat().st_size
            if not path.is_dir():
                return None
            total = 0
            stack = [str(path)]
            while stack:
                with os.scandir(stack.pop()) as entries:
                    for entry in entries:
                        try:
                            if entry.is_symlink():
                                continue
                            if entry.is_dir(follow_symlinks=False):
                                stack.append(entry.path)
                            elif entry.is_file(follow_symlinks=False):
                                total += entry.stat(follow_symlinks=False).st_size
                        except FileNotFoundError:
                            continue  # it went while we walked
            return total
        except (OSError, ValueError, RuntimeError):
            return None

    def artifact(self, sha256: str) -> bytes:
        """The bytes held under `sha256`. Raise KeyError if there are none or
        the string is not a hash."""
        if not (isinstance(sha256, str) and HASH.fullmatch(sha256)):
            raise KeyError(f"{sha256!r} is not a SHA-256 hash")
        try:
            return (self.arf / "artifacts" / sha256[:2] / sha256).read_bytes()
        except OSError:
            raise KeyError(f"no artifact has hash {sha256}") from None

    # ---- ending --------------------------------------------------------------
    def close(self) -> None:
        """Stop the instance if this object started it and no session serves
        the project; otherwise leave it running."""
        instance, self._instance, self._client = self._instance, None, None
        if instance is None:
            return
        if instance.launched and not served(self.arf):
            instance.stop()
        else:
            instance.release()
