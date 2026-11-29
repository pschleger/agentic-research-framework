"""Who may reach the server, who a call acts as, and what hook reports record."""
import json
import os
import socket
from pathlib import Path

import httpx
import pytest

from arf.identity import Session
from arf.ledger import GuardError
from arf.reports import TOOL_PREFIX
from arf.tools import resolve_input

from helpers import TOY, freeze_toy
from ledger_client import MCP_HEADERS

TRANSCRIPTS = Path(__file__).resolve().parent.parent / "fixtures" / "transcripts"
WORKER = ("agent-w1", "arf:worker")


def start(client):
    return client.call("start_run", {"pack": TOY, "tier": "smoke", "mode": "autonomous"})


def open_attempt(client, server):
    run = start(client)
    freeze_toy(server.service, run["target_id"])
    attempt = client.call("open_attempt", {"run_id": run["run_id"], "instance": "i1",
                                           "route": "direct", "brief": "Try small numbers."})
    return run, attempt


def report_body(tool, tool_use_id, agent=None):
    body = {"session_id": "claude-session", "hook_event_name": "PreToolUse",
            "tool_name": TOOL_PREFIX + tool, "tool_input": {}, "tool_use_id": tool_use_id}
    if agent is not None:
        body["agent_id"], body["agent_type"] = agent
    return body


def call_body(tool, args, tool_use_id):
    return {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": tool, "arguments": args,
                       "_meta": {"claudecode/toolUseId": tool_use_id}}}


def test_call_from_another_process_is_refused(client, server, another_process):
    events = server.ledger.export()
    args = {"pack": TOY, "tier": "smoke", "mode": "autonomous"}
    codes = another_process([("POST", "/hook", report_body("start_run", "toolu_forged")),
                             ("POST", "/mcp", call_body("start_run", args, "toolu_forged"))])
    assert codes == [403, 403]
    assert server.ledger.export() == events
    assert server.ledger.query("Run") == []


def test_forged_report_from_another_process_does_not_authorise_a_call(client, server,
                                                                       another_process):
    _, attempt = open_attempt(client, server)
    forged = report_body("my_assignment", "toolu_forged", ("agent-r9", "arf:referee"))
    assert another_process([("POST", "/hook", forged)]) == [403]
    with pytest.raises(client.ToolError, match="no hook report"):
        client.call("my_assignment", {"attempt_id": attempt}, report=False,
                    tool_use_id="toolu_forged")


FORWARDING_HEADERS = ("X-Forwarded-For", "X-Real-IP", "Forwarded")


def test_forwarded_address_naming_the_session_connection_is_refused(client, server,
                                                                    another_process):
    # A connection the session process holds open; a header naming its port
    # must not make another process pass for the session.
    with socket.create_connection(("127.0.0.1", server.port)) as held:
        address = f"127.0.0.1:{held.getsockname()[1]}"
        forged = report_body("status", "toolu_forged")
        call = call_body("status", {}, "toolu_forged")
        codes = another_process([("POST", "/hook", forged), ("POST", "/mcp", call)],
                                headers={"X-Forwarded-For": address})
    assert codes == [403, 403]


@pytest.mark.parametrize("header", FORWARDING_HEADERS)
def test_a_request_with_a_forwarding_header_is_refused(client, server, header):
    # Refused by the application itself, whatever the server runner does with
    # the header.
    value = "for=127.0.0.1" if header == "Forwarded" else "127.0.0.1"
    reply = client.http.post("/hook", headers={header: value},
                             json=report_body("status", "toolu_forwarded"))
    assert reply.status_code == 403
    reply = client.http.post("/mcp", headers={**MCP_HEADERS, header: value},
                             json=call_body("status", {}, "toolu_forwarded"))
    assert reply.status_code == 403


def test_call_without_a_report_is_refused(client, server):
    with pytest.raises(client.ToolError, match="no hook report"):
        client.call("start_run", {"pack": TOY, "tier": "smoke", "mode": "autonomous"},
                    report=False)
    assert server.ledger.query("Run") == []


def test_role_comes_from_the_report_not_the_arguments(client, server):
    _, attempt = open_attempt(client, server)
    claimed = {"attempt_id": attempt, "_actor": "owner", "actor": "owner",
               "role": "human_owner"}
    with pytest.raises(client.ToolError, match="_actor"):
        client.call("my_brief", claimed, agent=WORKER)
    with pytest.raises(client.ToolError, match="not a tool for role 'worker'"):
        client.call("request_check", {"attempt_id": attempt},
                    agent=WORKER)
    assert server.ledger.get("Attempt", attempt)["claimed_by"] is None
    assert server.ledger.get("Attempt", attempt)["state"] == "open"


def test_subagent_calling_accept_result_is_refused(client, server):
    _, attempt = open_attempt(client, server)
    with pytest.raises(client.ToolError, match="a subagent cannot call accept_result"):
        client.call("accept_result", {"attempt_id": attempt}, agent=WORKER)
    assert server.ledger.get("Attempt", attempt)["state"] == "open"


def submit_by_path(client, attempt, path):
    client.call("submit_candidate", {"attempt_id": attempt, "path": str(path), "claim": "seven",
                                     "replay_command": "cat"}, agent=WORKER)


def test_path_outside_the_project_is_refused(client, server, tmp_path):
    _, attempt = open_attempt(client, server)
    client.call("my_brief", {"attempt_id": attempt}, agent=WORKER)
    outside = tmp_path / "outside.txt"
    outside.write_text("7")
    with pytest.raises(client.ToolError, match="inside the project"):
        submit_by_path(client, attempt, outside)
    assert server.ledger.query("Artifact", attempt_id=attempt) == []
    assert server.ledger.get("Attempt", attempt)["state"] == "open"


def test_symlink_into_the_data_directory_is_refused(client, server):
    _, attempt = open_attempt(client, server)
    client.call("my_brief", {"attempt_id": attempt}, agent=WORKER)
    secret = server.data_dir / "secret.txt"
    secret.write_text("7")
    link = server.project / "candidate.txt"
    os.symlink(secret, link)
    with pytest.raises(client.ToolError, match="symbolic link candidate.txt"):
        submit_by_path(client, attempt, link)
    assert server.ledger.query("Artifact", attempt_id=attempt) == []


def test_path_differing_in_case_from_the_data_directory_is_refused(tmp_path):
    project = tmp_path.resolve()
    data_dir = project / "data"
    data_dir.mkdir()
    (data_dir / "secret.txt").write_text("7")
    variant = project / "DATA"
    if not (variant.exists() and os.path.samefile(variant, data_dir)):
        pytest.skip("the filesystem here is case-sensitive")
    session = Session("s", os.getpid(), 0.0, project, None, None, None)
    with pytest.raises(GuardError, match="data directory"):
        resolve_input(session, {"path": str(variant / "secret.txt")}, data_dir)


def post_raw(client, payload):
    """A hook report sent as ASCII-escaped JSON, which can carry a lone surrogate."""
    body = json.dumps({"session_id": "claude-session", **payload}).encode("ascii")
    return client.http.post("/hook", content=body,
                            headers={"Content-Type": "application/json"})


def test_prompt_with_a_lone_surrogate_is_logged_exactly(client, server):
    run = start(client)
    reply = post_raw(client, {"hook_event_name": "UserPromptSubmit", "prompt": "cut \ud83d"})
    assert (reply.status_code, reply.json()) == (200, {})
    (message,) = server.ledger.query("Message", run_id=run["run_id"], sender="owner")
    stored = server.ledger.get_artifact(message["content_sha256"])
    assert stored == "cut \ud83d".encode("utf-8", errors="surrogatepass")


@pytest.mark.parametrize("event, key", [("SubagentStop", "agent_transcript_path"),
                                        ("Stop", "transcript_path")])
def test_transcript_path_with_a_nul_byte_records_nothing(client, server, event, key):
    run = start(client)
    reply = client.hook({"hook_event_name": event, "agent_id": WORKER[0],
                         "agent_type": WORKER[1], key: "transcript\x00.jsonl"})
    assert (reply.status_code, reply.json()) == (200, {})
    assert server.ledger.query("Usage", run_id=run["run_id"]) == []


def test_prompt_is_logged_for_the_attached_run(client, server):
    run = start(client)
    reply = client.hook({"hook_event_name": "UserPromptSubmit", "prompt": "Find a small integer."})
    assert (reply.status_code, reply.json()) == (200, {})
    (message,) = server.ledger.query("Message", run_id=run["run_id"], sender="owner")
    assert message["recipient"] == "main-session"
    assert server.ledger.get_artifact(message["content_sha256"]) == b"Find a small integer."


def test_prompt_before_any_run_is_dropped(client, server):
    reply = client.hook({"hook_event_name": "UserPromptSubmit", "prompt": "Hello."})
    assert (reply.status_code, reply.json()) == (200, {})
    assert server.ledger.query("Message") == []


def test_subagent_stop_records_usage_for_its_attempt(client, server):
    run, attempt = open_attempt(client, server)
    client.call("my_brief", {"attempt_id": attempt}, agent=WORKER)
    reply = client.hook({"hook_event_name": "SubagentStop", "agent_id": WORKER[0],
                         "agent_type": WORKER[1],
                         "transcript_path": str(TRANSCRIPTS / "main.jsonl"),
                         "agent_transcript_path": str(TRANSCRIPTS / "agent.jsonl")})
    assert (reply.status_code, reply.json()) == (200, {})
    (usage,) = server.ledger.query("Usage", run_id=run["run_id"])
    assert (usage["agent_id"], usage["role"], usage["attempt_id"]) == (WORKER[0], "worker",
                                                                       attempt)
    tokens = {"input": 4, "cache_read": 110, "cache_creation": 5, "output": 10}
    shown = client.call("usage", {"run_id": run["run_id"]})
    assert shown["tokens"] == {"worker": tokens}
    assert shown["wall_clock_s"] == {"worker": 4.0}


def test_usage_is_not_marked_counted_when_it_could_not_be_recorded(client, server, monkeypatch,
                                                                   tmp_path):
    """A report whose usage the ledger refused is counted by the next one."""
    run = start(client)
    stop = {"hook_event_name": "Stop", "transcript_path": str(TRANSCRIPTS / "main.jsonl")}
    real = server.service.record_usage
    calls = []

    def failing(*args, **kwargs):
        calls.append(args)
        raise GuardError("the ledger takes no writes")
    monkeypatch.setattr(server.service, "record_usage", failing)
    assert client.hook(stop).status_code == 200
    assert len(calls) == 1 and server.ledger.query("Usage", run_id=run["run_id"]) == []
    monkeypatch.setattr(server.service, "record_usage", real)
    assert client.hook(stop).status_code == 200
    (usage,) = server.ledger.query("Usage", run_id=run["run_id"])
    assert usage["tokens"]["output"] > 0 and usage["message_ids"] == ["m1", "m2", "m3"]


def test_reading_one_transcript_does_not_hold_up_another(client, server, monkeypatch, tmp_path):
    """A report waits only for another report on the same transcript."""
    import threading
    import arf.app
    run = start(client)
    slow, quick = tmp_path / "slow.jsonl", tmp_path / "quick.jsonl"
    for copy in (slow, quick):
        copy.write_bytes((TRANSCRIPTS / "main.jsonl").read_bytes())
    reading, release = threading.Event(), threading.Event()
    real = arf.app.read_usage

    def read(path, seen):
        if path == slow:
            reading.set()
            assert release.wait(30)
        return real(path, seen)
    monkeypatch.setattr(arf.app, "read_usage", read)
    held = threading.Thread(target=lambda: stop_report(server, slow), daemon=True)
    held.start()
    try:
        assert reading.wait(10)
        reply = client.hook({"hook_event_name": "Stop", "transcript_path": str(quick)})
        assert reply.status_code == 200
        assert len(server.ledger.query("Usage", run_id=run["run_id"])) == 1
    finally:
        release.set()
        held.join(30)
    assert len(server.ledger.query("Usage", run_id=run["run_id"])) == 2


def stop_report(server, transcript):
    """A Stop report for `transcript` on a connection of its own."""
    from ledger_client import Client
    other = Client(server.url)
    try:
        other.hook({"hook_event_name": "Stop", "transcript_path": str(transcript)})
    finally:
        other.close()


def test_health_needs_no_session(server, another_process):
    assert another_process([("GET", "/health", None)]) == [200]
    reply = httpx.get(server.url + "/health")
    assert (reply.status_code, reply.json()) == (200, {"ok": True})
