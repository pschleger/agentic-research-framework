"""The server process, run as `arf-server` is: its data directory, its
control socket, and how it starts and stops."""
import hashlib
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from arf import config, control, sandbox
from arf.ledger import FileLedger

from helpers import TOY
from ledger_client import Client, free_port


@dataclass
class Server:
    """An `arf-server` process on `data_dir` and `port`."""
    data_dir: Path
    port: int
    process: subprocess.Popen
    stderr: Path
    clients: list = field(default_factory=list)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    @property
    def sock(self) -> Path:
        return self.data_dir / "control.sock"

    def control(self, op: str, **fields) -> dict:
        return control.request(self.sock, {"op": op, **fields})

    def client(self) -> Client:
        c = Client(self.url)
        self.clients.append(c)
        return c

    def errors(self) -> str:
        return self.stderr.read_text(encoding="utf-8", errors="replace")

    def stop(self) -> int:
        """Stop the process: over the control socket, or by force when that fails."""
        for c in self.clients:
            c.close()
        if self.process.poll() is None:
            try:
                assert self.control("stop") == {}
                return self.process.wait(timeout=30)
            except Exception:
                self.process.kill()
                self.process.wait(timeout=30)
                raise
        return self.process.returncode


@pytest.fixture
def base():
    """A short directory under /tmp, so the control socket's path stays short."""
    path = Path(tempfile.mkdtemp(dir="/tmp")).resolve()
    yield path
    shutil.rmtree(path, ignore_errors=True)


@pytest.fixture
def data_dir(base):
    return base / "data"


@pytest.fixture
def launch(base, data_dir):
    """Start `arf-server` on the temporary data directory. Every process
    started is stopped at teardown."""
    started: list[Server] = []
    port = free_port()

    def start(port=port, env=None, wait=True, store="file") -> Server:
        if not (data_dir / "config.toml").exists():
            config.save(config.Config(data_dir, port, ["claude"], store))
        stderr = base / f"server-{len(started)}.err"
        with stderr.open("w") as out:
            process = subprocess.Popen(
                [sys.executable, "-m", "arf.serverd"], cwd=base, stdin=subprocess.DEVNULL,
                stdout=out, stderr=out,
                env={**os.environ, "ARF_DATA_DIR": str(data_dir), **(env or {})})
        server = Server(data_dir, port, process, stderr)
        started.append(server)
        if wait:
            deadline = time.monotonic() + 30
            while True:
                assert process.poll() is None, f"the server exited:\n{server.errors()}"
                assert time.monotonic() < deadline, f"the server did not start:\n{server.errors()}"
                try:
                    if httpx.get(server.url + "/health", timeout=1).status_code == 200:
                        break
                except httpx.HTTPError:
                    pass
                time.sleep(0.05)
        return server

    yield start
    for server in started:
        if server.process.poll() is None:
            server.stop()


@pytest.fixture
def server(launch):
    return launch()


def shipped(packs_root):
    """The toy pack, its manifest recording its checker as frozen by two authors."""
    source = packs_root / TOY
    sha = hashlib.sha256((source / "checker.py").read_bytes()).hexdigest()
    manifest = source / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'sha256 = ""', f'sha256 = "{sha}"\nauthors = ["author-a", "author-b"]'))
    return source, sha


def test_server_starts_and_answers_health(server):
    reply = httpx.get(server.url + "/health")
    assert (reply.status_code, reply.json()) == (200, {"ok": True})


def test_status_over_the_control_socket(server, packs_root):
    status = server.control("status")
    assert status == {"pid": server.process.pid, "port": server.port,
                      "sandbox": status["sandbox"], "sessions": [], "packs": []}
    assert status["sandbox"] in sandbox.KINDS
    server.control("register_pack", source=str(packs_root / TOY), accept_changes=False)
    session = server.control("register_session", root_pid=os.getpid(),
                             project=str(packs_root.parent))["session"]
    status = server.control("status")
    assert status["packs"] == [TOY]
    assert status["sessions"] == [{"session": session, "project": str(packs_root.parent),
                                   "run": None}]
    assert server.control("unregister_session", session=session) == {}
    assert server.control("status")["sessions"] == []


def test_control_errors_are_replies(server):
    assert "unknown operation" in server.control("launch")["error"]
    dead = subprocess.Popen([sys.executable, "-c", "pass"])
    dead.wait()
    assert "error" in server.control("register_session", root_pid=dead.pid, project="/x")
    assert "error" in server.control("register_pack", source="/nonexistent",
                                     accept_changes=False)
    assert "error" in server.control("export", run="run-999999")
    assert server.control("status")["pid"] == server.process.pid


def test_data_directory_is_private(launch, data_dir):
    config.save(config.Config(data_dir, free_port(), []))
    data_dir.chmod(0o755)
    server = launch(port=config.load(data_dir).port)
    assert data_dir.stat().st_mode & 0o777 == 0o700
    mode = server.sock.stat().st_mode
    assert stat.S_ISSOCK(mode) and mode & 0o777 == 0o600


def test_register_pack_and_changed_pack(server, packs_root):
    source = str(packs_root / TOY)
    first = server.control("register_pack", source=source, accept_changes=False)
    assert first["name"] == TOY and len(first["hash"]) == 64
    assert first["adopted_checker"] is None
    (packs_root / TOY / "SPEC.md").write_text("A different specification.\n")
    changed = server.control("register_pack", source=source, accept_changes=False)
    assert changed == {"changes": ["modified: SPEC.md"]}
    accepted = server.control("register_pack", source=source, accept_changes=True)
    assert accepted["name"] == TOY and accepted["hash"] not in (first["hash"], None)


def test_register_pack_adopts_a_shipped_checker(server, packs_root, data_dir):
    source, sha = shipped(packs_root)
    reply = server.control("register_pack", source=str(source), accept_changes=False)
    checker_id = reply["adopted_checker"]
    assert checker_id is not None
    again = server.control("register_pack", source=str(source), accept_changes=False)
    assert again["adopted_checker"] is None
    assert server.stop() == 0
    checker = FileLedger(data_dir / "ledger").get("Checker", checker_id)
    assert (checker["sha256"], checker["authors"]) == (sha, ["author-a", "author-b"])


def test_registration_survives_a_restart(launch, packs_root):
    server = launch()
    session = server.control("register_session", root_pid=os.getpid(),
                             project=str(packs_root.parent))["session"]
    assert server.client().call("status", {})["session"] == session
    assert server.stop() == 0
    restarted = launch()
    assert restarted.client().call("status", {})["session"] == session


def test_stop_exits_cleanly(server, data_dir):
    assert (data_dir / "server.pid").is_file()
    assert server.stop() == 0
    assert not (data_dir / "server.pid").exists()
    assert not server.sock.exists()


def test_second_server_refuses_to_start(server, launch):
    second = launch(port=free_port(), wait=False)
    assert second.process.wait(timeout=30) != 0
    assert "already running" in second.errors()
    assert server.control("status")["pid"] == server.process.pid
    assert httpx.get(server.url + "/health").status_code == 200


@pytest.mark.parametrize("record", ["gone", "reused", "garbled"])
def test_a_stale_pid_file_does_not_block_start_up(launch, data_dir, record):
    data_dir.mkdir(mode=0o700)
    if record == "gone":
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        text = json.dumps({"pid": dead.pid, "started": 1.0})
    elif record == "reused":  # a live process that is not the server
        text = json.dumps({"pid": os.getpid(), "started": 1.0})
    else:
        text = "not a record"
    (data_dir / "server.pid").write_text(text)
    server = launch()
    assert server.control("status")["pid"] == server.process.pid


def test_import_heldout_copies_outside_the_project(server, packs_root, data_dir):
    heldout = packs_root.parent / "heldout-source"
    (heldout / "cases").mkdir(parents=True)
    (heldout / "cases" / "h1.txt").write_text("42\n")
    refused = server.control("import_heldout", pack=TOY, source=str(heldout))
    assert "not registered" in refused["error"]
    server.control("register_pack", source=str(packs_root / TOY), accept_changes=False)
    path = Path(server.control("import_heldout", pack=TOY, source=str(heldout))["path"])
    assert path == data_dir / "heldout" / TOY
    assert (path / "cases" / "h1.txt").read_text() == "42\n"
    assert packs_root.parent not in path.parents
    (heldout / "cases" / "h1.txt").write_text("changed\n")
    assert (path / "cases" / "h1.txt").read_text() == "42\n"
    assert server.control("import_heldout", pack=TOY, source=str(heldout))["path"] == str(path)
    assert (path / "cases" / "h1.txt").read_text() == "changed\n"
    assert [p.name for p in path.parent.iterdir()] == [TOY]


def test_export_writes_a_replayable_file(server, packs_root, data_dir, tmp_path):
    source, _ = shipped(packs_root)
    server.control("register_pack", source=str(source), accept_changes=False)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    run = server.client().call("start_run", {"pack": TOY, "tier": "smoke",
                                             "mode": "autonomous"})["run_id"]
    path = Path(server.control("export", run=run)["path"])
    assert path == data_dir / "exports" / f"{run}.jsonl"
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    replayed = FileLedger(tmp_path / "replayed")
    replayed.replay(events)
    assert replayed.get("Run", run)["pack"] == TOY


def test_startup_warns_without_a_sandbox(launch, data_dir):
    launch(env={"ARF_SANDBOX": "none"})
    log = (data_dir / "server.log").read_text(encoding="utf-8")
    assert "sandbox: none" in log
    assert any("WARNING" in line and "without an execution sandbox" in line
               for line in log.splitlines())


def test_cyoda_store_is_refused_at_start_up(launch):
    server = launch(store="cyoda", wait=False)
    assert server.process.wait(timeout=30) != 0
    assert "cyoda" in server.errors()


def test_session_and_pack_registration_do_not_wait_for_a_check(tmp_path, packs_root):
    """While a check holds the service, and a control operation that needs the
    service waits for it, sessions still register and a pack that ships no
    checker still registers."""
    import contextlib
    import threading

    from arf.identity import SessionRegistry
    from arf.registry import PackRegistry
    from arf.serverd import control_handler
    from arf.service import LedgerService

    data = tmp_path / "data"
    packs = PackRegistry(data)
    service = LedgerService(FileLedger(data / "ledger"), packs)
    handle = control_handler(data, 47615, service, SessionRegistry(data / "sessions.json"),
                             packs, lambda: None)
    held, waiting, release = threading.Event(), threading.Event(), threading.Event()
    real_quiesced = service.quiesced

    @contextlib.contextmanager
    def quiesced():
        waiting.set()
        with real_quiesced():
            yield
    service.quiesced = quiesced

    def check():  # a check in progress holds the service
        with real_quiesced():
            held.set()
            release.wait(30)

    def prompt(message: dict) -> dict:
        replies = []
        caller = threading.Thread(target=lambda: replies.append(handle(message)), daemon=True)
        caller.start()
        caller.join(5)
        assert replies, f"{message['op']} waited for the check"
        return replies[0]

    threads = [threading.Thread(target=check, daemon=True)]
    try:
        threads[0].start()
        assert held.wait(5)
        assert prompt({"op": "register_pack", "source": str(packs_root / TOY),
                       "accept_changes": False})["adopted_checker"] is None
        export = {"op": "export", "run": "run-1"}  # no such run: refused once it gets the lock
        threads.append(threading.Thread(target=lambda: pytest.raises(KeyError, handle, export),
                                        daemon=True))
        threads[1].start()
        assert waiting.wait(5)  # the export holds the control socket's lock, waiting
        session = prompt({"op": "register_session", "root_pid": os.getpid(),
                          "project": str(packs_root.parent)})["session"]
        assert [s["session"] for s in prompt({"op": "status"})["sessions"]] == [session]
        assert prompt({"op": "unregister_session", "session": session}) == {}
    finally:
        release.set()
        for thread in threads:
            thread.join(10)
