"""The project's run record, in `<project>/.arf/`.

Nothing is created until the record is first opened. Then `.arf/` holds:

    .gitignore      `*`, so the record is not committed with the project
    lock            held by the process that has the record open
    live            held, shared, by every ledger server serving the project (see arf.inbox)
    store           `cyoda` or `file`: the store the record was created on, written
                    once the record first opens on it
    session.json    the run last worked on, a hint for the next session
    inbox.jsonl     what the plugin's hooks hand over (see arf.inbox)
    inbox.offset    how much of the inbox has been read
    packs/          the service's copies of the packs runs started with
    artifacts/      artifact bytes by content hash, for either store
    ledger/         the file store's event log, events.jsonl
    cyoda/          the Cyoda instance's files, with the ports it uses in ports.json

The record stays on the store it was created on. A new record goes to
Cyoda when the `cyoda` binary is on PATH and to a plain file otherwise; the
environment variable ARF_STORE (`cyoda` or `file`) chooses instead, and is
ignored once the record exists. Packs are read from `<project>/packs/<name>`.
"""
from __future__ import annotations

import fcntl
import json
import os
import shutil
import socket
import subprocess
import tempfile
import time
from pathlib import Path
from typing import Callable

from .cyoda.client import CyodaError
from .cyoda.instance import CyodaInstance
from .cyoda.ledger import CyodaLedger
from .ledger import FileLedger
from .pack import PackError, load_pack
from .registry import PackRegistry
from .service import LedgerService

STORES = ("cyoda", "file")


class ProjectBusy(Exception):
    """Another process has the project's record open."""


class StoreUnavailable(Exception):
    """The store the project's record is kept on cannot be opened."""


def _free_ports(count: int) -> list[int]:
    """Distinct ports that were free on 127.0.0.1 a moment ago."""
    sockets = [socket.socket() for _ in range(count)]
    try:
        for s in sockets:
            s.bind(("127.0.0.1", 0))
        return [s.getsockname()[1] for s in sockets]
    finally:
        for s in sockets:
            s.close()


def _write(path: Path, text: str) -> None:
    """Write `path` in one step."""
    fd, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(partial, path)
    except BaseException:
        os.unlink(partial)
        raise


class Project:
    def __init__(self, root: str | Path, clock: Callable[[], float] = time.time) -> None:
        self.root = Path(root)
        # The time the record's events and the service's own steps are taken at.
        self.clock = clock
        self.arf = self.root / ".arf"
        self.service: LedgerService | None = None
        self._lock: int | None = None
        self._cyoda: CyodaInstance | None = None

    def exists(self) -> bool:
        """Whether the project has a record."""
        return self.arf.is_dir()

    def created(self) -> bool:
        """Whether the record has been created: it has opened on its store."""
        return (self.arf / "store").exists()

    @property
    def store(self) -> str:
        """The store the record is kept on: the one it was created on, or for
        a record not yet created, the one ARF_STORE names, else Cyoda when its
        binary is on PATH."""
        try:
            return (self.arf / "store").read_text(encoding="utf-8").strip()
        except FileNotFoundError:
            chosen = os.environ.get("ARF_STORE")
            if chosen:
                return chosen
            return "cyoda" if shutil.which("cyoda") else "file"

    # ---- opening ------------------------------------------------------
    def open(self) -> LedgerService:
        """The service on the project's record, creating the record on first
        use. Raise ProjectBusy if another process has it open, and
        StoreUnavailable if its store cannot be opened."""
        if self.service is not None:
            return self.service
        self.arf.mkdir(parents=True, exist_ok=True)
        if not (self.arf / ".gitignore").exists():
            _write(self.arf / ".gitignore", "*\n")
        self._take_lock()
        try:
            store = self.store
            if store not in STORES:
                named = (self.arf / "store") if self.created() else "ARF_STORE"
                raise StoreUnavailable(f"{named} names the store {store!r}, which is not one "
                                       f"of {', '.join(STORES)}")
            ledger = self._cyoda_ledger() if store == "cyoda" else FileLedger(
                self.arf / "ledger", artifacts_root=self.arf / "artifacts", clock=self.clock)
            # The record exists once it has opened on its store.
            if not self.created():
                _write(self.arf / "store", store + "\n")
            packs = PackRegistry(self.arf, sources=self.root / "packs")
            self.service = LedgerService(ledger, packs, clock=self.clock, project_dir=self.root)
        except BaseException:
            self.close()
            raise
        return self.service

    def _take_lock(self) -> None:
        """Hold the record's lock for as long as this process has it open. It
        is an advisory lock on an open file, so it ends with the process."""
        fd = os.open(self.arf / "lock", os.O_RDWR | os.O_CREAT, 0o644)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            raise ProjectBusy(f"another session holds this project's ledger ({self.root}); "
                              "work in that session, or end it and call again") from None
        self._lock = fd

    def _cyoda_ledger(self) -> CyodaLedger:
        created = self.created()
        binary = shutil.which("cyoda")
        if binary is None:
            if created:
                raise StoreUnavailable(
                    f"this project's record is kept in Cyoda ({self.arf / 'store'} says "
                    "cyoda), and the cyoda binary is not on PATH: install cyoda or put it on "
                    "PATH, then call again. Nothing was changed")
            raise StoreUnavailable(
                "ARF_STORE asks for a Cyoda record, and the cyoda binary is not on PATH: put "
                "cyoda on PATH, or set ARF_STORE=file for the session to keep the record in a "
                "plain file")
        instance = self._instance(binary)
        try:
            instance.provision()
            self._cyoda = instance
            return CyodaLedger(instance.client(), self.arf / "artifacts", clock=self.clock)
        except (OSError, RuntimeError, ValueError, CyodaError,
                subprocess.SubprocessError) as exc:
            cause = str(exc)
            if created:
                raise StoreUnavailable(
                    f"this project's record is in Cyoda, and its Cyoda instance cannot be "
                    f"opened: {cause}. Cyoda's log is {instance.log_path}. Nothing was "
                    "changed") from exc
            raise StoreUnavailable(
                f"Cyoda could not be started for this project's new record: {cause}. Cyoda's "
                f"log is {instance.log_path}. To keep the record in a plain file instead, set "
                "ARF_STORE=file for the session (for example, start Claude Code with "
                "ARF_STORE=file)") from exc

    def _instance(self, binary: str) -> CyodaInstance:
        """The project's Cyoda instance, on the ports kept for it. Ports are
        chosen free when there are none, or when one of them is held by
        anything but the instance itself."""
        (self.arf / "cyoda").mkdir(mode=0o700, exist_ok=True)
        kept = self.arf / "cyoda" / "ports.json"
        try:
            ports = json.loads(kept.read_text(encoding="utf-8"))
            if not (isinstance(ports, list) and len(ports) == 3
                    and all(type(p) is int for p in ports)):
                ports = None
        except (FileNotFoundError, ValueError):
            ports = None
        if ports is not None:
            instance = CyodaInstance(self.arf, binary, *ports)
            if not instance.ports_held_elsewhere():
                return instance
        ports = _free_ports(3)
        _write(kept, json.dumps(ports) + "\n")
        return CyodaInstance(self.arf, binary, *ports)

    def close(self) -> None:
        """Stop the Cyoda instance this process runs, and release the lock."""
        self.service = None
        instance, self._cyoda = self._cyoda, None
        try:
            if instance is not None:
                instance.stop()
        finally:
            if self._lock is not None:
                fd, self._lock = self._lock, None
                fcntl.flock(fd, fcntl.LOCK_UN)
                os.close(fd)

    # ---- the last run worked on -----------------------------------------
    def last_run(self) -> str | None:
        """The run a session in the project last worked on, if any: a hint
        for a new session, which is attached to no run until it says which."""
        try:
            recorded = json.loads((self.arf / "session.json").read_text(encoding="utf-8"))
        except (FileNotFoundError, ValueError):
            return None
        run_id = recorded.get("run_id") if isinstance(recorded, dict) else None
        return run_id if isinstance(run_id, str) else None

    def remember_run(self, run_id: str) -> None:
        """Note `run_id` as the run last worked on."""
        _write(self.arf / "session.json", json.dumps({"run_id": run_id}) + "\n")

    # ---- packs ----------------------------------------------------------
    def packs(self) -> list[dict]:
        """Each pack under `<project>/packs`, by directory name, with the
        problems of one that cannot be used."""
        found = []
        root = self.root / "packs"
        candidates = sorted(root.iterdir()) if root.is_dir() else []
        for directory in candidates:
            if not (directory / "pack.toml").is_file():
                continue
            entry: dict = {"name": directory.name}
            try:
                pack = load_pack(directory)
                if pack.name != directory.name:
                    entry["problems"] = [f"[pack] name is {pack.name!r}, not the name of its "
                                         f"directory, {directory.name!r}"]
            except PackError as exc:
                entry["problems"] = exc.problems
            found.append(entry)
        return found
