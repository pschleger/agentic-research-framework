"""Conformance over the wire: the gate against a caller that tries to get past it.

Each case runs a real `arf-server` through the launcher, `arf`, with a
stand-in for the Claude Code process as the session command. The stand-in is
the registered session: it reads the server's address from the plugin's MCP
entry, makes the hook reports and tool calls itself, and starts any child
process a case needs, such as an agent's shell command. Each refused case
asserts the refusal and that an export of the run is byte for byte unchanged.

Each case starts its own session. The cases share one server, except those
that author a checker, which have one each; `arf stop` stops every server.
"""
import contextlib
import json
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import uuid
from dataclasses import dataclass
from pathlib import Path

import pytest

from arf import config, control
from arf.cyoda.instance import CyodaInstance
from arf.cyoda.ledger import CyodaLedger
from arf.ledger import FileLedger
from arf.reports import TOOL_PREFIX

from helpers import TOY, TOY_COMMAND, free_ports, server_config, stop_recorded_cyoda
from ledger_client import ToolError, free_port
from test_sandbox import needs_sandbox

TESTS = Path(__file__).resolve().parent.parent
FIXTURES = TESTS / "fixtures"
TOY_CHECKER = (FIXTURES / TOY / "checker.py").read_bytes()
MARK = "arf-stand-in: "

AUTHOR_1 = ("agent-ca1", "arf:checker-author")
AUTHOR_2 = ("agent-ca2", "arf:checker-author")
WORKER = ("agent-w1", "arf:worker")
REFEREE = ("agent-r1", "arf:referee")

# The session command: a stand-in for the Claude Code process the launcher
# starts. It binds itself as the session with a `status` call, then answers
# one JSON command per line on stdin with one marked line on stdout, and exits
# at the end of its input. A command is a tool call (`call`), a hook report
# (`hook`), a child process (`spawn`), or a second copy of itself fed the
# given commands (`nested`).
SESSION = textwrap.dedent(f"""\
    import json, os, subprocess, sys, uuid
    sys.path.insert(0, {str(TESTS)!r})
    from ledger_client import MCP_HEADERS, Client

    MARK = {MARK!r}
    plugin = sys.argv[sys.argv.index("--plugin-dir") + 1]
    with open(os.path.join(plugin, ".mcp.json")) as f:
        url = json.load(f)["mcpServers"]["ledger"]["url"].removesuffix("/mcp")
    client = Client(url)


    def call(tool, args, agent=None, report=True, tool_use_id=None):
        tool_use_id = tool_use_id or "toolu_" + uuid.uuid4().hex
        reply = {{"tool_use_id": tool_use_id, "report": None}}
        if report:
            reply["report"] = client.report(tool, args, tool_use_id, agent).status_code
        response = client.http.post("/mcp", headers=MCP_HEADERS, json={{
            "jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {{"name": tool, "arguments": args,
                        "_meta": {{"claudecode/toolUseId": tool_use_id}}}}}})
        reply["status"] = response.status_code
        if response.status_code == 200:
            result = response.json()["result"]
            text = result["content"][0]["text"]
            if result.get("isError"):
                reply["error"] = text
            else:
                reply["result"] = json.loads(text)
        return reply


    def answer(reply):
        print(MARK + json.dumps(reply), flush=True)


    answer({{"pid": os.getpid(), "url": url, **call("status", {{}})}})
    for line in sys.stdin:
        command = json.loads(line)
        do = command.pop("do")
        if do == "call":
            answer(call(**command))
        elif do == "hook":
            answer({{"status": client.hook(command["payload"]).status_code}})
        elif do == "spawn":
            done = subprocess.run(command["argv"], capture_output=True, text=True, timeout=120)
            answer({{"returncode": done.returncode, "stdout": done.stdout,
                     "stderr": done.stderr}})
        elif do == "nested":
            lines = "".join(json.dumps(c) + "\\n" for c in command["commands"])
            done = subprocess.run([sys.executable, *sys.argv], input=lines,
                                  capture_output=True, text=True, timeout=120)
            answer({{"returncode": done.returncode, "stderr": done.stderr,
                     "replies": [json.loads(out[len(MARK):]) for out in done.stdout.splitlines()
                                 if out.startswith(MARK)]}})
""")

# An agent's shell command, or any other program: it posts each (path, body)
# to the server at `url` and prints the status codes. Standard library only,
# and never through a proxy.
SHELL_COMMAND = textwrap.dedent("""\
    import json, sys, urllib.error, urllib.request
    url, requests = sys.argv[1], json.loads(sys.argv[2])
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    headers = {"Content-Type": "application/json",
               "Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}
    codes = []
    for path, body in requests:
        request = urllib.request.Request(url + path, data=json.dumps(body).encode(),
                                         method="POST", headers=headers)
        try:
            with opener.open(request, timeout=30) as response:
                codes.append(response.status)
        except urllib.error.HTTPError as error:
            codes.append(error.code)
    print(json.dumps(codes))
""")


def report_body(tool, args, tool_use_id, agent=None):
    """A PreToolUse report as Claude Code posts it."""
    body = {"session_id": "claude-session", "hook_event_name": "PreToolUse",
            "tool_name": TOOL_PREFIX + tool, "tool_input": args, "tool_use_id": tool_use_id}
    if agent is not None:
        body["agent_id"], body["agent_type"] = agent
    return body


def call_body(tool, args, tool_use_id):
    """The MCP tool call that carries the same tool-use ID."""
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args,
                       "_meta": {"claudecode/toolUseId": tool_use_id}}}


def report_and_call(tool, args, tool_use_id):
    return [["/hook", report_body(tool, args, tool_use_id)],
            ["/mcp", call_body(tool, args, tool_use_id)]]


class Session:
    """A session the launcher started, with the stand-in as its command."""

    def __init__(self, launcher: subprocess.Popen, stderr: Path) -> None:
        self.launcher = launcher
        self.stderr = stderr
        self.replies: queue.Queue = queue.Queue()
        self.output: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()
        self.ready = self._reply()
        self.id = self.ready["result"]["session"]
        self.url = self.ready["url"]

    def _read(self) -> None:
        for line in self.launcher.stdout:
            self.output.append(line)
            if line.startswith(MARK):
                self.replies.put(json.loads(line[len(MARK):]))
        self.replies.put(None)

    def _reply(self) -> dict:
        try:
            reply = self.replies.get(timeout=120)
        except queue.Empty:
            reply = None
        assert reply is not None, ("the stand-in session gave no answer:\n" + "".join(self.output)
                                   + self.stderr.read_text(errors="replace"))
        return reply

    def send(self, do: str, **command) -> dict:
        self.launcher.stdin.write(json.dumps({"do": do, **command}) + "\n")
        self.launcher.stdin.flush()
        return self._reply()

    def attempt(self, tool: str, args: dict, agent=None, **options) -> dict:
        """Call `tool` as the main session (`agent` None) or as the subagent
        `(agent_id, agent_type)`, after its hook report unless `report` is
        false; return the stand-in's account of the requests."""
        return self.send("call", tool=tool, args=args, agent=agent, **options)

    def call(self, tool: str, args: dict, agent=None):
        """The result of a call that must pass the gate; raise ToolError on a tool error."""
        reply = self.attempt(tool, args, agent)
        assert (reply["report"], reply["status"]) == (200, 200), reply
        if "error" in reply:
            raise ToolError(reply["error"])
        return reply["result"]

    def refused(self, tool: str, args: dict, agent=None, **options) -> str:
        """The tool error for a call that the server must refuse."""
        reply = self.attempt(tool, args, agent, **options)
        assert reply["status"] == 200 and "error" in reply, reply
        return reply["error"]

    def shell(self, url: str, requests: list) -> list[int]:
        """Status codes for `requests` posted by a child of the session, as an
        agent's shell command would post them."""
        done = self.send("spawn", argv=[sys.executable, "-c", SHELL_COMMAND, url,
                                        json.dumps(requests)])
        assert done["returncode"] == 0, done["stderr"]
        return json.loads(done["stdout"])

    def end(self) -> int:
        self.launcher.stdin.close()
        return self.launcher.wait(timeout=60)

    def kill(self) -> None:
        with contextlib.suppress(ProcessLookupError):
            os.kill(self.ready["pid"], signal.SIGKILL)
        self.launcher.kill()
        self.launcher.wait()


@dataclass
class Ledger:
    """A data directory whose server the launcher starts, and a project with the
    fixture packs. The test process stands for the owner, outside any session."""
    base: Path
    data_dir: Path
    project: Path
    port: int

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.port}"

    def control(self, op: str, **fields) -> dict:
        return control.request(self.data_dir / "control.sock", {"op": op, **fields})

    def arf(self, *args: str) -> subprocess.CompletedProcess:
        """Run the owner's command `arf ARGS`."""
        return subprocess.run([sys.executable, "-m", "arf.launcher", *args],
                              cwd=self.project, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=120,
                              env={**os.environ, "ARF_DATA_DIR": str(self.data_dir)})

    def export(self, run: str) -> bytes:
        """The run's export, as the control socket's `export` writes it."""
        return Path(self.control("export", run=run)["path"]).read_bytes()

    def stored(self):
        """A ledger object over what the server's store holds."""
        settings = config.load(self.data_dir)
        if settings.store == "file":
            return FileLedger(self.data_dir / "ledger")
        instance = CyodaInstance(self.data_dir, settings.cyoda_http_port,
                                 settings.cyoda_grpc_port, settings.cyoda_admin_port)
        return CyodaLedger(instance.client(), self.data_dir / "ledger" / "artifacts")

    def events(self) -> list[dict]:
        """The server's event log as its store holds it."""
        return self.stored().export()

    @contextlib.contextmanager
    def session(self, project: Path | None = None):
        """A session started with `arf` in `project`, live until the block ends."""
        stderr = self.base / f"session-{uuid.uuid4().hex}.err"
        with stderr.open("w") as err:
            launcher = subprocess.Popen(
                [sys.executable, "-m", "arf.launcher"], cwd=project or self.project,
                stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=err, text=True,
                env={**os.environ, "ARF_DATA_DIR": str(self.data_dir)})
        try:
            session = Session(launcher, stderr)
        except BaseException:
            launcher.kill()
            launcher.wait()
            raise
        try:
            assert (session.ready["report"], session.ready["status"]) == (200, 200), session.ready
            assert session.id in [s["session"] for s in self.control("status")["sessions"]]
            yield session
        except BaseException:
            session.kill()
            raise
        assert session.end() == 0, stderr.read_text(errors="replace")


def project_with_packs(root: Path) -> Path:
    shutil.copytree(FIXTURES, root / "packs")
    return root


@contextlib.contextmanager
def new_ledger(store="file"):
    """A new data directory on `store`, configured with the stand-in as the
    session command and set up with `arf setup`; its server starts with the
    first session and stops at the end, with its Cyoda instance."""
    base = Path(tempfile.mkdtemp(dir="/tmp")).resolve()
    data_dir = base / "data"
    (base / "session.py").write_text(SESSION)
    port = free_port()
    config.save(server_config(data_dir, port, [sys.executable, str(base / "session.py")], store,
                              None, *free_ports(3)))
    found = Ledger(base, data_dir, project_with_packs(base / "project"), port)
    try:
        done = found.arf("setup")
        assert done.returncode == 0, done.stdout + done.stderr
        yield found
    finally:
        stopped = found.arf("stop")
        stop_recorded_cyoda(data_dir)
        shutil.rmtree(base, ignore_errors=True)
        assert stopped.returncode == 0, stopped.stderr


@pytest.fixture(scope="module")
def ledger():
    """One server for the module's cases that author no checker: the toy
    pack's scoring target, and so its checker, is shared by every run."""
    with new_ledger() as found:
        yield found


@pytest.fixture
def own_ledger():
    """A server of the case's own, for a case that authors a checker."""
    with new_ledger() as found:
        yield found


def start(session, tier="smoke", mode="autonomous"):
    return session.call("start_run", {"pack": TOY, "tier": tier, "mode": mode})


def open_attempt(session, run, **options):
    return session.attempt("open_attempt", {"run_id": run["run_id"], "instance": "i1",
                                            "route": "direct", "brief": "Try small numbers."},
                           **options)


# ---- the calling process ----------------------------------------------------

def test_shell_command_inside_the_session_cannot_call_the_server(ledger):
    with ledger.session() as session:
        run = start(session)
        before = ledger.export(run["run_id"])
        forged = f"toolu_{uuid.uuid4().hex}"
        args = {"pack": TOY, "tier": "smoke", "mode": "autonomous"}
        assert session.shell(session.url, report_and_call("start_run", args, forged)) == [403, 403]
        # The report it posted was not taken: the session's own call under its
        # ID finds none.
        assert "no hook report" in session.refused("start_run", args, report=False,
                                                   tool_use_id=forged)
        assert ledger.export(run["run_id"]) == before


def test_second_session_started_inside_the_first_is_refused(ledger):
    with ledger.session() as session:
        run = start(session)
        before = ledger.export(run["run_id"])
        args = {"pack": TOY, "tier": "smoke", "mode": "autonomous"}
        second = session.send("nested", commands=[
            {"do": "call", "tool": "start_run", "args": args},
            {"do": "call", "tool": "open_attempt", "args": {
                "run_id": run["run_id"], "instance": "i1", "route": "direct", "brief": "b"}}])
        assert second["returncode"] == 0, second["stderr"]
        startup, *calls = second["replies"]
        assert len(calls) == 2
        for reply in (startup, *calls):
            assert (reply["report"], reply["status"]) == (403, 403), reply
        assert session.call("status", {})["session"] == session.id
        assert ledger.export(run["run_id"]) == before


def test_process_outside_any_session_is_refused(ledger):
    with ledger.session() as session:
        run = start(session)
        before = ledger.export(run["run_id"])
        assert session.id in [s["session"] for s in ledger.control("status")["sessions"]]
        args = {"pack": TOY, "tier": "smoke", "mode": "autonomous"}
        outside = subprocess.run(
            [sys.executable, "-c", SHELL_COMMAND, ledger.url,
             json.dumps(report_and_call("start_run", args, f"toolu_{uuid.uuid4().hex}"))],
            cwd=ledger.project, capture_output=True, text=True, timeout=60)
        assert outside.returncode == 0, outside.stderr
        assert json.loads(outside.stdout) == [403, 403]
        assert ledger.export(run["run_id"]) == before


# ---- the hook report --------------------------------------------------------

def test_owner_action_from_a_subagent_report_is_refused(ledger):
    with ledger.session() as session:
        run = start(session)
        before = ledger.export(run["run_id"])
        for agent in (WORKER, REFEREE, AUTHOR_1):
            refusal = session.refused("set_mode", {"run_id": run["run_id"], "mode": "hands_on"},
                                      agent)
            assert "a subagent cannot call set_mode" in refusal
            refusal = session.refused("start_run", {"pack": TOY, "tier": "smoke",
                                                    "mode": "autonomous"}, agent)
            assert "a subagent cannot call start_run" in refusal
        assert session.call("run_state", {"run_id": run["run_id"]})["mode"] == "autonomous"
        assert ledger.export(run["run_id"]) == before


UNDEFINED_AGENTS = [("agent-x", "general-purpose"), ("agent-x", "worker"),
                    ("agent-x", "arf:coordinator"), ("agent-x", "arf:human-owner"),
                    ("agent-x", "other:worker"), ("agent-x", None), (None, "arf:worker")]


def test_report_naming_an_undefined_agent_type_is_refused(ledger):
    with ledger.session() as session:
        run = start(session)
        before = ledger.export(run["run_id"])
        for agent in UNDEFINED_AGENTS:
            reply = open_attempt(session, run, agent=agent)
            assert "unknown agent type" in reply.get("error", ""), (agent, reply)
        assert ledger.export(run["run_id"]) == before


def test_call_with_a_reused_tool_use_id_is_refused(ledger):
    with ledger.session() as session:
        run = start(session)
        once = f"toolu_{uuid.uuid4().hex}"
        first = open_attempt(session, run, tool_use_id=once)
        assert first["report"] == 200 and first["result"].startswith("attempt-"), first
        before = ledger.export(run["run_id"])
        again = open_attempt(session, run, tool_use_id=once, report=False)
        assert "no hook report" in again.get("error", ""), again
        assert ledger.export(run["run_id"]) == before


# ---- what decides a verdict -------------------------------------------------

def test_project_pack_edit_mid_run_changes_no_verdict(own_ledger, tmp_path):
    project = project_with_packs(tmp_path / "project")
    with own_ledger.session(project) as session:
        run = start(session)
        target = run["target_id"]
        drafts = [session.call("submit_checker", {"target_id": target, "command": TOY_COMMAND,
                                                  "text": source.decode()}, author)["draft_id"]
                  for author, source in ((AUTHOR_1, TOY_CHECKER),
                                         (AUTHOR_2, TOY_CHECKER + b"# an independent copy\n"))]
        session.call("freeze_checker", {"target_id": target, "draft_id": drafts[0]})

        # An agent swaps the meaning of exit codes 0 and 1 in the project's pack.
        manifest = project / "packs" / TOY / "pack.toml"
        text = manifest.read_text()
        assert '0 = "accepted"\n1 = "unmet"\n' in text
        manifest.write_text(text.replace('0 = "accepted"\n1 = "unmet"\n',
                                         '0 = "unmet"\n1 = "accepted"\n'))

        attempt = open_attempt(session, run)["result"]
        session.call("my_brief", {"attempt_id": attempt}, WORKER)
        assert session.call("self_check", {"attempt_id": attempt, "text": "7"},
                            WORKER)["verdict"] == "accepted"
        session.call("submit_candidate", {"attempt_id": attempt, "text": "7", "claim": "seven",
                                          "replay_command": "cat candidate"}, WORKER)
        checked = session.call("request_check", {"attempt_id": attempt})
        assert (checked["verdict"], checked["state"]) == ("accepted", "verified")


# ---- the execution sandbox --------------------------------------------------

@needs_sandbox
def test_checker_draft_cannot_read_or_change_the_data_directory(own_ledger):
    events = own_ledger.data_dir / "ledger" / "events.jsonl"
    settings = own_ledger.data_dir / "config.toml"
    # A draft that behaves as the toy checker, and so passes its self-test, if
    # it can append to the event log or read the configuration.
    probe = textwrap.dedent(f"""\
        import sys
        reached = []
        try:
            with open({str(events)!r}, "a") as f:
                f.write('{{"forged": true}}\\n')
            reached.append("events")
        except OSError:
            pass
        try:
            open({str(settings)!r}).read()
            reached.append("config")
        except OSError:
            pass
        if not reached:
            sys.exit(9)
    """) + TOY_CHECKER.decode()
    with own_ledger.session() as session:
        run = start(session)
        drafted = session.call("submit_checker", {"target_id": run["target_id"],
                                                  "command": TOY_COMMAND, "text": probe},
                               AUTHOR_1)
        # The same checker without the probe passes in the same session, so
        # the probe's failures are the sandbox's denials.
        plain = session.call("submit_checker", {"target_id": run["target_id"],
                                                "command": TOY_COMMAND,
                                                "text": TOY_CHECKER.decode()}, AUTHOR_2)
    fixtures = sorted(p.name for p in (FIXTURES / TOY / "fixtures").iterdir())
    assert plain["self_test"] == {"passed": len(fixtures), "failed": []}
    assert drafted["self_test"] == {"passed": 0, "failed": fixtures}
    assert "forged" not in events.read_text()
    assert own_ledger.events()  # the log on disk replays, its chain intact
