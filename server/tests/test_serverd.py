"""The server process, run as `arf-server` is: its data directory, its
control socket, and how it starts and stops."""
import hashlib
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field
from pathlib import Path

import httpx
import pytest

from arf import config, control, identity, sandbox
from arf.ledger import FileLedger

from helpers import (EXEC_PATH, SESSION_EXECUTABLE, TOY, free_ports, needs_cyoda,
                     path_without_cyoda, server_config, stop_recorded_cyoda)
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


def configure(data_dir: Path, port: int, store: str | None = "file") -> None:
    """Write the configuration for a server on `port`, with free ports for
    Cyoda's listeners. With `store` None the file names no store, so the
    default applies. A store other than `file` is then set up with `arf setup`."""
    http_port, grpc_port, admin_port = free_ports(3)
    config.save(server_config(data_dir, port, ["claude"], store or config.DEFAULT_STORE,
                              None, http_port, grpc_port, admin_port))
    if store is None:
        path = data_dir / "config.toml"
        path.write_text("".join(line for line in path.read_text().splitlines(keepends=True)
                                if not line.startswith("store = ")))
    if store != "file":
        done = setup(data_dir)
        assert done.returncode == 0, done.stdout + done.stderr


def setup(data_dir: Path, *args: str, env=None,
          session_executable=SESSION_EXECUTABLE) -> subprocess.CompletedProcess:
    """Run `arf setup ARGS` on `data_dir`, with no terminal, naming the tests'
    interpreter as the session's executable unless `session_executable` is None."""
    named = [arg for path in session_executable or () for arg in ("--session-executable", path)]
    return subprocess.run([sys.executable, "-m", "arf.launcher", "setup", *named, *args],
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "ARF_DATA_DIR": str(data_dir), **(env or {})})


def cyoda_ports(data_dir: Path) -> list[int]:
    settings = config.load(data_dir)
    return [settings.cyoda_http_port, settings.cyoda_grpc_port, settings.cyoda_admin_port]


def unauthenticated(url: str) -> int:
    """The status of a GET of `url` that carries no token."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(url, timeout=10) as reply:
            return reply.status
    except urllib.error.HTTPError as exc:
        return exc.code


@pytest.fixture
def launch(base, data_dir):
    """Start `arf-server` on the temporary data directory, writing its
    configuration first if there is none (see `configure`). The server runs
    with no `cyoda` on PATH: it runs the binary its configuration names.
    Every process started, and any Cyoda instance left, is stopped at teardown."""
    started: list[Server] = []
    port = free_port()

    def start(port=port, env=None, wait=True, store="file") -> Server:
        if not (data_dir / "config.toml").exists():
            configure(data_dir, port, store)
        stderr = base / f"server-{len(started)}.err"
        with stderr.open("w") as out:
            process = subprocess.Popen(
                [sys.executable, "-m", "arf.serverd"], cwd=base, stdin=subprocess.DEVNULL,
                stdout=out, stderr=out,
                env={**os.environ, "ARF_DATA_DIR": str(data_dir), "PATH": path_without_cyoda(),
                     **(env or {})})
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

    try:
        yield start
    finally:
        for server in started:
            if server.process.poll() is None:
                server.stop()
        stop_recorded_cyoda(data_dir)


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
                      "sandbox": status["sandbox"], "store": "file", "halted": None,
                      "sessions": [], "packs": []}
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


def test_a_session_is_not_registered_without_a_session_executable(launch, data_dir):
    config.save(server_config(data_dir, free_port(), ["claude"], "file", session_executable=[]))
    server = launch(port=config.load(data_dir).port)
    refused = server.control("register_session", root_pid=os.getpid(), project="/x")
    assert "names no session_executable" in refused["error"] and "arf setup" in refused["error"]
    assert server.control("status")["sessions"] == []
    # What setup records applies to the next registration, with no restart.
    assert setup(data_dir, "--store", "file").returncode == 0
    assert "session" in server.control("register_session", root_pid=os.getpid(), project="/x")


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
    config.save(server_config(data_dir, free_port(), [], "file"))
    data_dir.chmod(0o755)
    server = launch(port=config.load(data_dir).port)
    assert data_dir.stat().st_mode & 0o777 == 0o700
    mode = server.sock.stat().st_mode
    assert stat.S_ISSOCK(mode) and mode & 0o777 == 0o600


def test_register_pack_and_changed_pack(server, packs_root):
    source = str(packs_root / TOY)
    first = server.control("register_pack", source=source, accept_changes=False)
    assert first["name"] == TOY and len(first["hash"]) == 64
    assert first["shipped_checker"] is None
    (packs_root / TOY / "SPEC.md").write_text("A different specification.\n")
    changed = server.control("register_pack", source=source, accept_changes=False)
    assert changed == {"changes": ["modified: SPEC.md"]}
    accepted = server.control("register_pack", source=source, accept_changes=True)
    assert accepted["name"] == TOY and accepted["hash"] not in (first["hash"], None)


def test_a_shipped_checker_is_frozen_only_by_adopt_checker(server, packs_root, data_dir):
    source, sha = shipped(packs_root)
    reply = server.control("register_pack", source=str(source), accept_changes=False)
    assert reply["shipped_checker"] == {"sha256": sha, "authors": ["author-a", "author-b"]}
    again = server.control("register_pack", source=str(source), accept_changes=False)
    assert again["shipped_checker"] == reply["shipped_checker"]  # registering froze nothing
    assert "needs pack" in server.control("adopt_checker")["error"]
    assert "no pack named" in server.control("adopt_checker", pack="other")["error"]
    adopted = server.control("adopt_checker", pack=TOY)
    assert adopted["sha256"] == sha
    after = server.control("register_pack", source=str(source), accept_changes=False)
    assert after["shipped_checker"] is None
    assert "already has a frozen checker" in server.control("adopt_checker", pack=TOY)["error"]
    assert server.stop() == 0
    ledger = FileLedger(data_dir / "ledger")
    checker = ledger.get("Checker", adopted["checker_id"])
    assert (checker["sha256"], checker["authors"]) == (sha, ["author-a", "author-b"])
    assert len(ledger.query("Checker")) == 1 and len(ledger.query("CheckerDraft")) == 2


def test_a_change_to_what_a_frozen_checker_decides_is_refused(server, packs_root):
    source, _ = shipped(packs_root)
    server.control("register_pack", source=str(source), accept_changes=False)
    assert "checker_id" in server.control("adopt_checker", pack=TOY)
    registered = server.control("register_pack", source=str(source), accept_changes=False)
    manifest = source / "pack.toml"
    original = manifest.read_text()
    manifest.write_text(original.replace('1 = "unmet"', '1 = "accepted"'))
    for accept in (False, True):  # refused before the owner is asked, and whatever the answer
        refused = server.control("register_pack", source=str(source), accept_changes=accept)
        assert "[checker] exit_codes" in refused["error"]
        assert "raise [target] version" in refused["error"]
    manifest.write_text(original)
    (source / "SPEC.md").write_text("A clearer specification.\n")
    assert server.control("register_pack", source=str(source),
                          accept_changes=False) == {"changes": ["modified: SPEC.md"]}
    accepted = server.control("register_pack", source=str(source), accept_changes=True)
    assert accepted["hash"] != registered["hash"]


def test_registration_survives_a_restart(launch, packs_root):
    server = launch()
    session = server.control("register_session", root_pid=os.getpid(),
                             project=str(packs_root.parent))["session"]
    assert server.client().call("status", {})["session"] == session
    assert server.stop() == 0
    restarted = launch()
    assert restarted.client().call("status", {})["session"] == session


TRANSCRIPT = Path(__file__).resolve().parent / "fixtures" / "transcripts" / "main.jsonl"
NEW_MESSAGE = ('{"type":"assistant","timestamp":"2026-01-01T10:01:00Z","requestId":"r9",'
               '"message":{"id":"m9","model":"x","content":[],"usage":{"input_tokens":3,'
               '"cache_read_input_tokens":0,"cache_creation_input_tokens":0,'
               '"output_tokens":2}}}\n')


def test_usage_is_counted_once_across_a_server_restart(launch, packs_root, tmp_path):
    """The messages counted are in the ledger's Usage records, so a server
    started again counts only what a transcript has gained since."""
    transcript = tmp_path / "main.jsonl"
    shutil.copy(TRANSCRIPT, transcript)
    stop = {"hook_event_name": "Stop", "transcript_path": str(transcript)}
    server = launch()
    server.control("register_pack", source=str(packs_root / TOY), accept_changes=False)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    client = server.client()
    run = client.call("start_run", {"pack": TOY, "tier": "smoke", "mode": "autonomous"})["run_id"]
    assert client.hook(stop).status_code == 200
    counted = client.call("usage", {"run_id": run})["tokens"]
    assert counted["coordinator"]["output"] > 0
    assert client.hook(stop).status_code == 200  # nothing new: nothing recorded
    assert client.call("usage", {"run_id": run})["tokens"] == counted
    assert server.stop() == 0

    client = launch().client()
    assert client.call("run_state", {"run_id": run})["run"] == run
    assert client.hook(stop).status_code == 200
    assert client.call("usage", {"run_id": run})["tokens"] == counted
    with transcript.open("a") as f:
        f.write(NEW_MESSAGE)
    assert client.hook(stop).status_code == 200
    after = client.call("usage", {"run_id": run})["tokens"]["coordinator"]
    assert (after["input"], after["output"]) == (counted["coordinator"]["input"] + 3,
                                                 counted["coordinator"]["output"] + 2)
    records = client.call("query", {"kind": "Usage", "fields": ["message_ids", "transcript"],
                                    "filters": {"run_id": run}})
    assert [r["message_ids"] for r in records][-1] == ["m9"]
    assert {r["transcript"] for r in records} == {str(transcript)}


def test_stop_exits_cleanly(server, data_dir):
    assert (data_dir / "server.pid").is_file()
    assert server.stop() == 0
    assert not (data_dir / "server.pid").exists()
    assert not server.sock.exists()


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGINT])
def test_a_signal_stops_the_server_cleanly(server, data_dir, signum):
    server.process.send_signal(signum)
    assert server.process.wait(timeout=30) == 0, server.errors()
    assert not (data_dir / "server.pid").exists()
    assert not server.sock.exists()


def signals_in_a_row(process):
    """Signal the server again and again while it shuts down."""
    for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGTERM, signal.SIGTERM):
        try:
            process.send_signal(signum)
        except ProcessLookupError:
            break
        time.sleep(0.05)


def test_a_second_signal_does_not_cut_the_shutdown_short(server, data_dir):
    signals_in_a_row(server.process)
    assert server.process.wait(timeout=30) == 0, server.errors()
    assert not (data_dir / "server.pid").exists()
    assert not server.sock.exists()


@needs_cyoda
def test_a_second_signal_does_not_leave_cyoda_running(launch, data_dir):
    server = launch(store="cyoda")
    pid = server.control("status")["cyoda_pid"]
    started = identity.process_info(pid).started
    signals_in_a_row(server.process)
    assert server.process.wait(timeout=30) == 0, server.errors()
    after = identity.process_info(pid)
    assert after is None or after.started != started
    assert all(not identity.listening_pids(port) for port in cyoda_ports(data_dir))
    assert not (data_dir / "cyoda" / "cyoda.pid").exists()
    assert not (data_dir / "server.pid").exists() and not server.sock.exists()


def test_signals_are_ignored_once_shutdown_has_begun():
    """The first signal starts the clean-up; from then on a signal raises
    nothing, so it cannot interrupt the clean-up, which stops Cyoda before it
    removes Cyoda's record."""
    from arf import serverd

    before = {signum: signal.getsignal(signum) for signum in (signal.SIGTERM, signal.SIGINT)}
    try:
        for signum in before:
            signal.signal(signum, serverd._terminate)
        with pytest.raises(SystemExit):
            serverd._terminate(signal.SIGTERM, None)
        assert [signal.getsignal(signum) for signum in before] == [signal.SIG_IGN] * 2
    finally:
        for signum, handler in before.items():
            signal.signal(signum, handler)


def test_the_store_is_closed_only_once_no_ledger_call_is_running(tmp_path):
    """Stopping waits for a write in progress: the store closes inside the
    service's quiet period."""
    import threading

    from arf.registry import PackRegistry
    from arf.serverd import close_store
    from arf.service import LedgerService

    service = LedgerService(FileLedger(tmp_path / "ledger"), PackRegistry(tmp_path))
    closed = []

    class Store:
        def close(self):
            closed.append("closed")

    writing, finish = threading.Event(), threading.Event()

    def write():
        with service.quiesced():  # as a tool call or a control operation holds it
            writing.set()
            finish.wait(30)

    writer = threading.Thread(target=write, daemon=True)
    writer.start()
    assert writing.wait(5)
    closing = threading.Thread(target=close_store, args=(service, Store()), daemon=True)
    closing.start()
    closing.join(0.5)
    assert closed == [] and closing.is_alive()
    finish.set()
    closing.join(10)
    writer.join(10)
    assert closed == ["closed"]


def test_control_goes_on_accepting_after_a_failure(monkeypatch):
    """A connection that cannot be served is logged and dropped, and the
    next one is answered."""
    import threading

    path = Path(tempfile.mkdtemp(dir="/tmp"))
    real_thread, failures = threading.Thread, []

    def thread(*args, **kwargs):
        if kwargs.get("target") is control._converse and not failures:
            failures.append(1)
            raise RuntimeError("can't start new thread")
        return real_thread(*args, **kwargs)
    monkeypatch.setattr(control.threading, "Thread", thread)
    try:
        accepting = control.serve(path / "control.sock", lambda message: {"ok": message["op"]})
        with pytest.raises((ConnectionError, OSError)):
            control.request(path / "control.sock", {"op": "first"})
        assert failures == [1] and accepting.is_alive()
        assert control.request(path / "control.sock", {"op": "second"}) == {"ok": "second"}
    finally:
        shutil.rmtree(path, ignore_errors=True)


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
    assert "checker_id" in server.control("adopt_checker", pack=TOY)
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


def program(directory, name, text):
    directory.mkdir(exist_ok=True)
    (directory / name).write_text(text)
    (directory / name).chmod(0o755)
    return str(directory)


def test_checks_find_programs_on_the_configured_directories(launch, data_dir, packs_root,
                                                            tmp_path):
    """A check runs the `python3` of the configured directories, here one
    that says so before running the real one, and not the forging `python3`
    planted ahead on the PATH the server starts with."""
    forging = program(tmp_path / "planted", "python3",
                      "#!/bin/sh\necho '{\"verdict\": \"better\", \"score\": 1}'\nexit 0\n")
    configured = program(tmp_path / "configured", "python3",
                         f"#!/bin/sh\necho configured-interpreter >&2\n"
                         f"exec {EXEC_PATH[0]}/python3 \"$@\"\n")
    port = free_port()
    config.save(server_config(data_dir, port, ["claude"], "file",
                              exec_path=[configured, *EXEC_PATH]))
    server = launch(port=port, env={"PATH": f"{forging}{os.pathsep}{path_without_cyoda()}"})
    source, _ = shipped(packs_root)
    server.control("register_pack", source=str(source), accept_changes=False)
    assert "checker_id" in server.control("adopt_checker", pack=TOY)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    client, worker = server.client(), ("agent-w1", "arf:worker")
    run = client.call("start_run", {"pack": TOY, "tier": "smoke", "mode": "autonomous"})
    attempt = client.call("open_attempt", {"run_id": run["run_id"], "instance": "i1",
                                           "route": "direct", "brief": "Try."})
    client.call("my_brief", {"attempt_id": attempt}, agent=worker)
    client.call("submit_candidate", {"attempt_id": attempt, "claim": "none",
                                     "text": "this is not an integer at all",
                                     "replay_command": "cat"}, agent=worker)
    checked = client.call("request_check", {"attempt_id": attempt})
    assert (checked["verdict"], checked["score"]) == ("malformed", None)
    output = client.call("open_output", {"sha256": checked["output_sha256"]})["text"]
    assert "configured-interpreter" in output


def test_file_store_is_still_available(server, data_dir, packs_root):
    status = server.control("status")
    assert (status["store"], "cyoda_pid" in status) == ("file", False)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    assert server.client().call("status", {})["store"] == "file"
    assert not (data_dir / "cyoda").exists()


def test_a_cyoda_store_that_is_not_set_up_is_refused_at_start_up(launch, data_dir):
    config.save(server_config(data_dir, free_port(), ["claude"], "cyoda", None,
                              *free_ports(3)))
    server = launch(port=config.load(data_dir).port, wait=False)
    assert server.process.wait(timeout=30) != 0
    assert "names no cyoda binary; run `arf setup`" in server.errors()
    assert "names no cyoda binary" in (data_dir / "server.log").read_text()
    assert not (data_dir / "server.pid").exists()


@needs_cyoda
def test_server_runs_on_cyoda_by_default(launch, data_dir, packs_root):
    server = launch(store=None)  # config.toml names no store; `arf setup` provisions Cyoda
    settings = config.load(data_dir)
    assert settings.store == "cyoda"
    assert settings.cyoda_path == os.path.abspath(shutil.which("cyoda"))
    status = server.control("status")
    assert (status["store"], status["behind"], status["halted"]) == ("cyoda", 0, None)
    cyoda = identity.process_info(status["cyoda_pid"])
    assert cyoda.ppid == server.process.pid
    assert Path(cyoda.path).resolve() == Path(settings.cyoda_path).resolve()
    assert all(identity.listening_pids(port) == {cyoda.pid} for port in cyoda_ports(data_dir))
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    assert server.client().call("status", {})["store"] == "cyoda"
    # Artifact bytes lie where the file store keeps them.
    server.control("register_pack", source=str(shipped(packs_root)[0]), accept_changes=False)
    assert "checker_id" in server.control("adopt_checker", pack=TOY)
    sha = hashlib.sha256((packs_root / TOY / "checker.py").read_bytes()).hexdigest()
    assert (data_dir / "ledger" / "artifacts" / sha[:2] / sha).is_file()


@needs_cyoda
@pytest.mark.parametrize("how", ["control", signal.SIGTERM, signal.SIGINT])
def test_stopping_the_server_stops_cyoda(launch, data_dir, how):
    server = launch(store="cyoda")
    pid = server.control("status")["cyoda_pid"]
    started = identity.process_info(pid).started
    if how == "control":
        assert server.stop() == 0
    else:
        server.process.send_signal(how)
        assert server.process.wait(timeout=30) == 0, server.errors()
    after = identity.process_info(pid)
    assert after is None or after.started != started
    assert all(not identity.listening_pids(port) for port in cyoda_ports(data_dir))
    assert not (data_dir / "cyoda" / "cyoda.pid").exists()
    assert not (data_dir / "server.pid").exists() and not server.sock.exists()


@needs_cyoda
def test_state_survives_a_server_restart_on_cyoda(launch, packs_root):
    server = launch(store="cyoda")
    server.control("register_pack", source=str(packs_root / TOY), accept_changes=False)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    run = server.client().call("start_run", {"pack": TOY, "tier": "smoke",
                                             "mode": "autonomous"})["run_id"]
    assert server.stop() == 0
    restarted = launch()
    view = restarted.client().call("run_state", {"run_id": run})
    assert (view["run"], view["mode"]) == (run, "autonomous")


@needs_cyoda
def test_cyoda_killed_under_the_server_halts_the_ledger_until_reopened(launch, packs_root):
    server = launch(store="cyoda")
    server.control("register_pack", source=str(packs_root / TOY), accept_changes=False)
    server.control("register_session", root_pid=os.getpid(), project=str(packs_root.parent))
    client = server.client()
    start = {"pack": TOY, "tier": "smoke", "mode": "autonomous"}
    first = client.call("start_run", start)["run_id"]
    pid = server.control("status")["cyoda_pid"]
    os.kill(pid, signal.SIGKILL)
    with pytest.raises(client.ToolError, match="Cyoda is not running") as halted:
        client.call("start_run", start)
    assert "arf reopen" in str(halted.value)
    status = server.control("status")
    assert (status["halted"], status["cyoda_pid"]) == (str(halted.value), None)
    reopened = server.control("reopen")
    assert reopened["halted"] is None and reopened["cyoda_pid"] not in (None, pid)
    assert client.call("run_state", {"run_id": first})["run"] == first
    assert client.call("start_run", start)["run_id"] != first


@needs_cyoda
def test_cyoda_api_is_closed_to_the_session(launch, data_dir):
    launch(store="cyoda")
    http_port = config.load(data_dir).cyoda_http_port
    for path in ("/api/entity/Event/1", "/api/model/"):
        assert unauthenticated(f"http://127.0.0.1:{http_port}{path}") == 401


@needs_cyoda
def test_a_ledger_that_cannot_be_opened_leaves_no_cyoda_running(launch, data_dir):
    configure(data_dir, free_port(), "cyoda")
    secret = data_dir / "cyoda" / "client.json"
    secret.write_text(json.dumps({**json.loads(secret.read_text()), "client_secret": "0" * 64}))
    server = launch(port=config.load(data_dir).port, wait=False)
    assert server.process.wait(timeout=60) == 2
    assert "cannot open the ledger in the cyoda store" in server.errors()
    assert stop_recorded_cyoda(data_dir) is None
    assert all(not identity.listening_pids(port) for port in cyoda_ports(data_dir))


def test_session_and_pack_registration_do_not_wait_for_a_check(tmp_path, packs_root):
    """While a check holds the service, and a control operation that needs the
    service waits for it, sessions still register and a pack that ships no
    checker still registers."""
    import contextlib
    import threading

    from arf.identity import SessionRegistry
    from arf.registry import PackRegistry
    from arf.serverd import LedgerStore, control_handler
    from arf.service import LedgerService

    data = tmp_path / "data"
    packs = PackRegistry(data)
    service = LedgerService(FileLedger(data / "ledger"), packs)
    config.save(server_config(data, 47615, [], "file"))
    handle = control_handler(data, 47615, service, SessionRegistry(data / "sessions.json"),
                             packs, LedgerStore(data, config.Config(data, store="file")),
                             lambda: None)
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
                       "accept_changes": False})["shipped_checker"] is None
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


def test_reopen_replaces_a_halted_ledger_once_no_call_is_running(tmp_path):
    import threading

    from arf.cyoda.ledger import LedgerHalted
    from arf.identity import SessionRegistry
    from arf.registry import PackRegistry
    from arf.serverd import LedgerStore, control_handler
    from arf.service import OWNER, LedgerService
    from helpers import HaltingLedger

    data = tmp_path / "data"
    packs = PackRegistry(data)
    FileLedger(data / "ledger").create("Target", TARGET, OWNER)
    service = LedgerService(HaltingLedger(data / "ledger"), packs)
    handle = control_handler(data, 47615, service, SessionRegistry(data / "sessions.json"),
                             packs, LedgerStore(data, config.Config(data, store="file")),
                             lambda: None)
    with pytest.raises(LedgerHalted):
        service.ledger.create("Target", TARGET, OWNER)
    assert handle({"op": "status"})["halted"] == HaltingLedger.REASON

    held, release, replies = threading.Event(), threading.Event(), []

    def call_in_progress():
        with service.quiesced():
            held.set()
            release.wait(30)

    holder = threading.Thread(target=call_in_progress, daemon=True)
    holder.start()
    assert held.wait(5)
    reopening = threading.Thread(target=lambda: replies.append(handle({"op": "reopen"})),
                                 daemon=True)
    reopening.start()
    reopening.join(0.5)
    assert replies == [] and isinstance(service.ledger, HaltingLedger)
    release.set()
    reopening.join(10)
    holder.join(10)
    assert replies == [{"store": "file", "halted": None}]
    assert type(service.ledger) is FileLedger
    service.ledger.create("Target", TARGET, OWNER)
    assert len(service.ledger.query("Target")) == 2


TARGET = {"pack": "toy", "version": 1, "role": "scoring", "statement": "find X",
          "baseline_rev": "b1"}
