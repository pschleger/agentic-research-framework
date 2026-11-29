"""A running ledger server, and a client that calls it as Claude Code does:
the PreToolUse hook report first, then the MCP tool call with the same
tool-use ID. The test process is the registered session's process."""
import json
import os
import socket
import subprocess
import sys
import textwrap
import threading
import time
import uuid
from dataclasses import dataclass
from pathlib import Path

import httpx
import pytest
import uvicorn

from arf.app import build_app, uvicorn_config
from arf.identity import SessionRegistry
from arf.ledger import FileLedger
from arf.reports import TOOL_PREFIX, ReportStore
from arf.service import LedgerService

MCP_HEADERS = {"Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}


class ToolError(Exception):
    """The server answered a tool call with a tool error; the message is its text."""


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


def _free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    """Requests from the test process, which is the session process."""

    ToolError = ToolError

    def __init__(self, server: Running) -> None:
        self.server = server
        self.http = httpx.Client(base_url=server.url, timeout=30)
        self._ids = 0

    def hook(self, payload: dict) -> httpx.Response:
        return self.http.post("/hook", json={"session_id": "claude-session", **payload})

    def report(self, tool: str, args: dict, tool_use_id: str, agent=None) -> httpx.Response:
        payload = {"hook_event_name": "PreToolUse", "tool_name": TOOL_PREFIX + tool,
                   "tool_input": args, "tool_use_id": tool_use_id}
        if agent is not None:
            payload["agent_id"], payload["agent_type"] = agent
        return self.hook(payload)

    def mcp(self, method: str, params: dict) -> dict:
        self._ids += 1
        response = self.http.post("/mcp", headers=MCP_HEADERS, json={
            "jsonrpc": "2.0", "id": self._ids, "method": method, "params": params})
        assert response.status_code == 200, response.text
        return response.json()

    def tools(self) -> list[dict]:
        return self.mcp("tools/list", {})["result"]["tools"]

    def call(self, tool: str, args: dict, agent=None, report=True, tool_use_id=None):
        """Call `tool` as the main session (`agent` None) or as the subagent
        `(agent_id, agent_type)`. Return the parsed result; raise ToolError on
        a tool error."""
        tool_use_id = tool_use_id or f"toolu_{uuid.uuid4().hex}"
        if report:
            assert self.report(tool, args, tool_use_id, agent).status_code == 200
        reply = self.mcp("tools/call", {"name": tool, "arguments": args,
                                        "_meta": {"claudecode/toolUseId": tool_use_id}})
        assert "result" in reply, reply
        result = reply["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise ToolError(text)
        return json.loads(text)


@pytest.fixture
def server(tmp_path, registry):
    data_dir = (tmp_path / "data").resolve()
    project = (tmp_path / "project").resolve()
    service = LedgerService(FileLedger(data_dir / "ledger"), registry, hidden=[data_dir])
    sessions = SessionRegistry(data_dir / "sessions.json")
    session = sessions.register(os.getpid(), project)
    port = _free_port()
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
    c = Client(server)
    c.call("status", {})  # binds the test process as the session's process
    yield c
    c.http.close()


@pytest.fixture
def another_process(server):
    """Send `(method, path, json body)` requests, with any extra `headers`,
    from a child of the test process, which descends from the registered root
    but is not the session's process, and return the status codes."""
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
