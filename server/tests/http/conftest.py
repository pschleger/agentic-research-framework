"""A running ledger server, and a client that calls it as Claude Code does
(see `ledger_client`). The test process is the registered session's process."""
import json
import os
import subprocess
import sys
import textwrap
import threading
import time
from dataclasses import dataclass
from pathlib import Path

import pytest
import uvicorn

from arf.app import build_app, uvicorn_config
from arf.identity import SessionRegistry
from arf.ledger import FileLedger
from arf.reports import ReportStore
from arf.service import LedgerService

from helpers import EXEC_PATH, SESSION_EXECUTABLE
from ledger_client import Client, free_port


@dataclass
class Running:
    url: str
    port: int
    service: LedgerService
    sessions: SessionRegistry
    session_id: str
    project: Path
    data_dir: Path

    @property
    def ledger(self):
        return self.service.ledger


@pytest.fixture
def server(tmp_path, registry):
    data_dir = (tmp_path / "data").resolve()
    project = (tmp_path / "project").resolve()
    service = LedgerService(FileLedger(data_dir / "ledger"), registry, hidden=[data_dir],
                            exec_path=EXEC_PATH)
    sessions = SessionRegistry(data_dir / "sessions.json")
    session = sessions.register(os.getpid(), project, SESSION_EXECUTABLE)
    port = free_port()
    app = build_app(service, sessions, ReportStore(wait_s=0.5), port, data_dir)
    runner = uvicorn.Server(uvicorn_config(app, port, log_level="warning"))
    thread = threading.Thread(target=runner.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not runner.started:
        assert thread.is_alive() and time.monotonic() < deadline, "the server did not start"
        time.sleep(0.02)
    running = Running(f"http://127.0.0.1:{port}", port, service, sessions, session.id, project,
                      data_dir)
    try:
        yield running
    finally:
        runner.should_exit = True
        thread.join(timeout=10)


@pytest.fixture
def client(server):
    c = Client(server.url)
    c.call("status", {})  # binds the test process as the session's process
    yield c
    c.close()


@pytest.fixture
def another_process(server):
    """Send `(method, path, json body)` requests, with any extra `headers`,
    from a child of the test process, which descends from the registered root
    and runs the same executable below it, so it is not the session's process,
    and return the status codes."""
    return lambda requests, headers=None: _from_another_process(server.url, requests,
                                                                headers or {})


def _from_another_process(url: str, requests: list[tuple[str, str, dict | None]],
                          extra: dict[str, str]) -> list[int]:
    script = textwrap.dedent("""
        import json, sys, urllib.error, urllib.request
        url, requests, extra = sys.argv[1], json.loads(sys.argv[2]), json.loads(sys.argv[3])
        headers = {"Content-Type": "application/json",
                   "Accept": "application/json, text/event-stream",
                   "MCP-Protocol-Version": "2025-06-18", **extra}
        codes = []
        for method, path, body in requests:
            data = None if body is None else json.dumps(body).encode()
            request = urllib.request.Request(url + path, data=data, method=method, headers=headers)
            try:
                with urllib.request.urlopen(request) as response:
                    codes.append(response.status)
            except urllib.error.HTTPError as error:
                codes.append(error.code)
        print(json.dumps(codes))
    """)
    done = subprocess.run([sys.executable, "-c", script, url, json.dumps(requests),
                           json.dumps(extra)],
                          capture_output=True, text=True, timeout=60, check=True)
    return json.loads(done.stdout)
