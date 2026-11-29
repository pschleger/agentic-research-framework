"""`arf-server`: the ledger server process the owner runs outside any session.

It serves the HTTP application on `127.0.0.1:<port>` and the control socket
in the data directory, and expires attempts past their timebox every 30
seconds. The data directory (`ARF_DATA_DIR`, or `~/.local/share/arf`) is the
owner's alone and holds:

    config.toml     port, session command, ledger store, the cyoda binary, the
                    directories programs are found on and where the session's
                    executable lies
    cyoda/          the local Cyoda instance: its database, keys, client secret and log
    ledger/         artifact bytes (artifacts/), and the file ledger's events.jsonl
    packs/          registered pack copies
    heldout/        held-out data, one directory per pack
    exports/        exported event logs
    sessions.json   registered sessions
    control.sock    the control socket
    server.log      the server's log
    server.err      what the server wrote to standard error, when the launcher started it
    server.pid      the running server's PID and start time

The ledger is kept in a Cyoda instance that the server starts as its child
and stops when it stops (store `cyoda`), or in a file (store `file`).

One server runs per data directory: `server.pid` is locked for the life of
the server. It stops on the control socket's `stop`, on SIGTERM and on
SIGINT, and each time removes `server.pid` and the control socket and stops
Cyoda, once no ledger call is in progress. A signal that comes while it is
stopping is ignored, so the clean-up always runs to its end. Programs the server runs go in an execution sandbox where one can
start; setting `ARF_SANDBOX=none` runs them without one deliberately, and the
log says so with a warning at start-up.
"""
from __future__ import annotations

import argparse
import fcntl
import json
import logging
import os
import shutil
import signal
import sys
import tempfile
import threading
from pathlib import Path
from typing import Any, Callable, ContextManager

import uvicorn

from . import config, control, sandbox
from .app import build_app, uvicorn_config
from .cyoda.instance import CyodaInstance
from .cyoda.ledger import CyodaLedger
from .identity import SessionRegistry, process_info
from .ledger import FileLedger
from .registry import PackChanged, PackRegistry
from .reports import ReportStore
from .service import LedgerService

EXPIRY_INTERVAL = 30.0
PID_FILE = "server.pid"
SOCKET = "control.sock"

log = logging.getLogger("arf.server")


def running_server(data_dir: Path) -> int | None:
    """The PID of the live server that `server.pid` names, or None. A PID is
    the server's only while the process's start time is the recorded one."""
    try:
        record = json.loads((Path(data_dir) / PID_FILE).read_text(encoding="utf-8"))
        pid, started = int(record["pid"]), float(record["started"])
    except (OSError, ValueError, KeyError, TypeError):
        return None
    info = process_info(pid)
    return pid if info is not None and info.started == started else None


def _claim(data_dir: Path) -> int | None:
    """Lock `server.pid` and record this process in it; return the open file
    descriptor, or None when a running server holds the lock. A file left by a
    server that is gone holds no lock, whatever it says."""
    path = data_dir / PID_FILE
    while True:
        fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o600)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            os.close(fd)
            return None
        try:
            same = os.fstat(fd).st_ino == os.stat(path).st_ino
        except FileNotFoundError:
            same = False
        if same:
            break
        os.close(fd)  # a stopping server removed the file after this one opened it
    me = process_info(os.getpid())
    os.ftruncate(fd, 0)
    os.write(fd, json.dumps({"pid": os.getpid(),
                             "started": me.started if me else None}).encode("utf-8"))
    return fd


def _release(data_dir: Path, fd: int) -> None:
    (data_dir / PID_FILE).unlink(missing_ok=True)
    os.close(fd)


class LedgerStore:
    """Where the server's ledger is kept, as `settings.store` names it. For
    `cyoda` it holds the Cyoda instance, which `open` starts (or adopts, when
    a verified recorded one runs) and `close` stops. Artifact bytes stay in
    `<data_dir>/ledger/artifacts` whatever the store."""

    def __init__(self, data_dir: Path, settings: config.Config) -> None:
        self.data_dir = data_dir
        self.name = settings.store
        self.cyoda_path = settings.cyoda_path
        self.cyoda: CyodaInstance | None = None
        if self.name == "cyoda":
            self.cyoda = CyodaInstance(data_dir, settings.cyoda_http_port,
                                       settings.cyoda_grpc_port, settings.cyoda_admin_port,
                                       binary=settings.cyoda_path)

    def open(self):
        """A new ledger object over what the store holds. Raises RuntimeError,
        with what to do, when the Cyoda instance is not set up."""
        if self.cyoda is None:
            return FileLedger(self.data_dir / "ledger")
        settings = self.data_dir / config.FILE_NAME
        if self.cyoda_path is None:
            raise RuntimeError(f"{settings} names no cyoda binary; run `arf setup`")
        if not os.access(self.cyoda_path, os.X_OK):
            raise RuntimeError(f"the cyoda binary {self.cyoda_path} named in {settings} "
                               "cannot be run; run `arf setup` again")
        if not self.cyoda.client_path.exists():
            raise RuntimeError(f"the Cyoda instance in {self.cyoda.cyoda_dir} is not "
                               "provisioned; run `arf setup`")
        self.cyoda.start()
        return CyodaLedger(self.cyoda.client(), self.data_dir / "ledger" / "artifacts")

    def close(self) -> None:
        if self.cyoda is not None:
            self.cyoda.stop()

    def status(self, ledger) -> dict:
        found: dict[str, Any] = {"store": self.name, "halted": getattr(ledger, "halted", None)}
        if self.cyoda is not None:
            found.update(cyoda_pid=self.cyoda.pid, behind=ledger.behind())
        return found


def _setup_logging(data_dir: Path) -> None:
    formatter = logging.Formatter("%(asctime)s %(levelname)s %(name)s: %(message)s")
    root = logging.getLogger()
    root.setLevel(logging.INFO)
    for handler in (logging.FileHandler(data_dir / "server.log", encoding="utf-8"),
                    logging.StreamHandler(sys.stderr)):
        handler.setFormatter(formatter)
        root.addHandler(handler)


def _absolute(message: dict, name: str) -> Path:
    value = message.get(name)
    if not (isinstance(value, str) and os.path.isabs(value)):
        raise ValueError(f"{message.get('op')} needs {name} as an absolute path")
    return Path(value)


def _text(message: dict, name: str) -> str:
    value = message.get(name)
    if not isinstance(value, str):
        raise ValueError(f"{message.get('op')} needs {name} as a string")
    return value


def _copy_in(source: Path, dest: Path, quiet: Callable[[], ContextManager]) -> None:
    """Replace `dest` with a copy of the directory `source`. The copy is made
    first; the swap, and the removal of the directory it replaces, happen
    inside `quiet()`, while no check can be reading either."""
    if not source.is_dir():
        raise ValueError(f"{source} is not a directory")
    dest.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=".import-", dir=dest.parent))
    try:
        shutil.copytree(source, staging / "new")
        with quiet():
            if dest.exists():
                dest.rename(staging / "old")
            (staging / "new").rename(dest)
            shutil.rmtree(staging / "old", ignore_errors=True)
    finally:
        shutil.rmtree(staging, ignore_errors=True)


def _write_events(path: Path, events: list[dict[str, Any]]) -> None:
    path.parent.mkdir(mode=0o700, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    with partial.open("w", encoding="utf-8") as f:
        for event in events:
            f.write(json.dumps(event, sort_keys=True) + "\n")
    os.replace(partial, path)


def control_handler(data_dir: Path, port: int, service: LedgerService,
                    sessions: SessionRegistry, packs: PackRegistry, store: LedgerStore,
                    stop: Callable[[], None]) -> Callable[[dict], dict]:
    """The server's answer to each control request."""

    def register_session(m: dict) -> dict:
        root_pid = m.get("root_pid")
        if not isinstance(root_pid, int) or isinstance(root_pid, bool):
            raise ValueError("register_session needs root_pid as an integer")
        # Read at each registration, so what `arf setup` records applies to
        # the next session without a restart.
        executables = config.load(data_dir).session_executable
        if not executables:
            raise ValueError(f"{data_dir / config.FILE_NAME} names no session_executable, so "
                             "no process can be told to be the session; run `arf setup`")
        return {"session": sessions.register(root_pid, _absolute(m, "project"),
                                             executables).id}

    def unregister_session(m: dict) -> dict:
        sessions.unregister(_text(m, "session"))
        return {}

    def register_pack(m: dict) -> dict:
        accept = m.get("accept_changes", False)
        if not isinstance(accept, bool):
            raise ValueError("register_pack needs accept_changes as true or false")
        try:
            pack = packs.register(_absolute(m, "source"), accept_changes=accept,
                                  check=service.frozen_pack_changes)
        except PackChanged as exc:
            return {"changes": exc.changes}
        # Registering freezes nothing. The reply says whether the pack ships a
        # checker the owner could have frozen with `adopt_checker`.
        return {"name": pack.name, "hash": pack.tree_hash(),
                "shipped_checker": service.shipped_checker(pack.name)}

    def adopt_checker(m: dict) -> dict:
        return service.adopt_shipped_checker(_text(m, "pack"))

    def import_heldout(m: dict) -> dict:
        pack, source = _text(m, "pack"), _absolute(m, "source")
        if pack not in packs.names():
            raise ValueError(f"pack {pack!r} is not registered")
        dest = data_dir / "heldout" / pack
        _copy_in(source, dest, service.quiesced)
        return {"path": str(dest)}

    def export(m: dict) -> dict:
        run = _text(m, "run")
        # The whole event log: a replay verifies the hash chain from the first
        # event, and a run's events depend on the targets and checkers before it.
        with service.quiesced():
            service.ledger.get("Run", run)
            events = service.ledger.export()
        path = data_dir / "exports" / f"{run}.jsonl"
        _write_events(path, events)
        return {"path": str(path)}

    def reopen(m: dict) -> dict:
        # A new ledger object takes up whatever the store holds, including an
        # event whose fate the halted one could not settle.
        with service.quiesced():
            service.ledger = store.open()
            log.info("reopened the ledger from the %s store", store.name)
            return store.status(service.ledger)

    def status(m: dict) -> dict:
        return {"pid": os.getpid(), "port": port, "sandbox": sandbox.kind(),
                **store.status(service.ledger),
                "sessions": [{"session": s.id, "project": str(s.project), "run": s.run_id}
                             for s in sessions.all()],
                "packs": packs.names()}

    def stop_server(m: dict) -> dict:
        stop()
        return {}

    # Operations on packs, held-out data, exports and the ledger take turns,
    # and may wait for a running check. Session operations, status and stop
    # never wait for them: the session registry has its own lock.
    serial = {"register_pack": register_pack, "adopt_checker": adopt_checker,
              "import_heldout": import_heldout, "export": export, "reopen": reopen}
    immediate = {"register_session": register_session, "unregister_session": unregister_session,
                 "status": status, "stop": stop_server}
    lock = threading.Lock()

    def handle(message: dict) -> dict:
        op = message.get("op")
        if op in immediate:
            return immediate[op](message)
        if op not in serial:
            raise ValueError(f"unknown operation {op!r}")
        with lock:
            return serial[op](message)
    return handle


def _expire_periodically(service: LedgerService, stopped: threading.Event) -> None:
    while not stopped.wait(EXPIRY_INTERVAL):
        try:
            expired = service.expire_due()
        except Exception:
            log.exception("expiring attempts failed")
            continue
        if expired:
            log.info("expired %s", ", ".join(expired))


SIGNALS = (signal.SIGTERM, signal.SIGINT)


def _ignore_signals() -> None:
    """Shutdown has begun: a further signal must not cut the clean-up short,
    for example between stopping Cyoda and removing its record."""
    if threading.current_thread() is threading.main_thread():
        for signum in SIGNALS:
            signal.signal(signum, signal.SIG_IGN)


def _terminate(signum: int, frame: Any) -> None:
    _ignore_signals()
    raise SystemExit(0)


def close_store(service: LedgerService, store: "LedgerStore") -> None:
    """Close the ledger's store once no ledger call is in progress, so that
    stopping never cuts a write short."""
    with service.quiesced():
        store.close()


def _serve(data_dir: Path, settings: config.Config) -> int:
    store = LedgerStore(data_dir, settings)
    try:
        try:
            ledger = store.open()
        except Exception as exc:
            log.error("cannot open the ledger in the %s store: %s", store.name, exc)
            return 2
        return _run(data_dir, settings, store, ledger)
    finally:
        store.close()


def _run(data_dir: Path, settings: config.Config, store: LedgerStore, ledger) -> int:
    packs = PackRegistry(data_dir)
    service = LedgerService(ledger, packs, hidden=[data_dir], heldout_root=data_dir / "heldout",
                            exec_path=settings.exec_path)
    sessions = SessionRegistry(data_dir / "sessions.json")
    app = build_app(service, sessions, ReportStore(), settings.port, data_dir)
    server = uvicorn.Server(uvicorn_config(app, settings.port, log_config=None,
                                           access_log=False))

    kind = sandbox.kind()
    log.info("sandbox: %s", kind)
    log.info("programs are found on: %s", os.pathsep.join(settings.exec_path))
    if kind == "none":
        log.warning("programs run without an execution sandbox: a checker or reproduction "
                    "can read and write %s", data_dir)
    status = store.status(ledger)
    if store.cyoda is not None:
        log.info("ledger store: cyoda (pid %s, %s records behind)", status["cyoda_pid"],
                 status["behind"])
    else:
        log.info("ledger store: file")

    def stop() -> None:
        server.should_exit = True

    control.serve(data_dir / SOCKET, control_handler(data_dir, settings.port, service,
                                                     sessions, packs, store, stop))
    stopped = threading.Event()
    threading.Thread(target=_expire_periodically, args=(service, stopped), name="arf-expiry",
                     daemon=True).start()
    log.info("listening on 127.0.0.1:%d, data directory %s", settings.port, data_dir)
    try:
        server.run()
    finally:
        _ignore_signals()
        stopped.set()
        (data_dir / SOCKET).unlink(missing_ok=True)
        close_store(service, store)
    return 0 if server.started else 1


def main(argv: list[str] | None = None) -> int:
    argparse.ArgumentParser(prog="arf-server", description=(
        "Run the ledger server on the data directory named by ARF_DATA_DIR "
        "(default ~/.local/share/arf).")).parse_args(argv)
    data_dir = config.data_dir()
    config.make_private(data_dir)
    data_dir = data_dir.resolve()
    _setup_logging(data_dir)
    try:
        settings = config.load(data_dir)
    except ValueError as exc:
        log.error("%s", exc)
        return 2
    # SIGTERM and SIGINT end the server through its clean-up, whenever they
    # come. While it serves, uvicorn takes both, shuts down, and raises the
    # signal again once it is done.
    for signum in SIGNALS:
        signal.signal(signum, _terminate)
    fd = _claim(data_dir)
    if fd is None:
        log.error("a server is already running on %s (pid %s)", data_dir,
                  running_server(data_dir))
        return 1
    try:
        return _serve(data_dir, settings)
    finally:
        _release(data_dir, fd)


if __name__ == "__main__":
    sys.exit(main())
