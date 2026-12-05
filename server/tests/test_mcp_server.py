"""`arf-mcp`, the stdio MCP server a session starts, talked to through the
SDK's stdio client as Claude Code talks to it, with calls stamped as the
plugin's hook stamps them."""
import hashlib
import json
import os
import shutil
import signal
import subprocess
import sys
import threading
import time

import pytest

from pathlib import Path

from arf import mcp_server
from arf.cyoda.ledger import LedgerHalted
from arf.cyoda.process import process_info
from arf.mcp_server import Session, StoreStopped
from arf.ledger import GuardError
from arf.project import Project, StoreUnavailable
from arf.tools import TOOLS

from helpers import (MAIN, Clock, StdioServer, arf_mcp, decided, desk_beats, desk_says,
                     desk_workspace, install_desk, needs_cyoda, path_without_cyoda, stamp, unit,
                     waited)

pytestmark = pytest.mark.anyio

WORKER = stamp("arf:worker", "agent-w1")
AUTHOR_A = stamp("arf:checker-author", "agent-ca1")
AUTHOR_B = stamp("arf:checker-author", "agent-ca2")
TOY_COMMAND = ["python3", "{checker}", "--beat", "{beat}", "--floor", "{floor}",
               "--candidate", "{candidate}"]


@pytest.fixture
def anyio_backend():
    return "asyncio"


@pytest.fixture
def project(packs_root):
    return packs_root.parent


@pytest.fixture
def path(tmp_path):
    return path_without_cyoda(tmp_path)


async def started(ledger):
    return await ledger.ok("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                           decision=decided("start the run"))


async def test_tool_list_matches_the_service(project, path):
    async with arf_mcp(project, path) as ledger:
        listed = {tool.name: tool for tool in (await ledger.session.list_tools()).tools}
    assert set(listed) == set(TOOLS)
    for name, tool in listed.items():
        schema = tool.input_schema
        assert tool.description == TOOLS[name].description
        assert schema["properties"]["_actor"]["type"] == "object"
        assert "_actor" not in schema["required"]
        assert {k: v for k, v in schema["properties"].items() if k != "_actor"} == (
            TOOLS[name].input_schema["properties"])


def tree(directory):
    """Every path under `directory`, with the bytes of each file."""
    return {str(p.relative_to(directory)): p.read_bytes() if p.is_file() else None
            for p in sorted(directory.rglob("*"))}


async def test_status_before_any_run_creates_nothing(project, path):
    """status in a project that has never had a run answers from the
    project's packs, and the first start_run creates the record."""
    before = tree(project)
    async with arf_mcp(project, path) as ledger:
        await ledger.session.list_tools()
        status = await ledger.ok("status")
        assert "not a tool for role 'worker'" in await ledger.refused("status", actor=WORKER)
        assert tree(project) == before
        run = await started(ledger)
        assert (project / ".arf" / "store").read_text().strip() == "file"
        again = await ledger.ok("status")
    assert status == {"project": str(project), "store": None, "store_if_started": "file",
                      "attached_run": None, "last_run": None, "open_runs": [],
                      "packs": [{"name": "toy-pack"}]}
    assert again == {"project": str(project), "store": "file",
                     "attached_run": {"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                      "mode": "autonomous", "state": "open"},
                     "last_run": {"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                  "mode": "autonomous", "state": "open"},
                     "open_runs": [{"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                    "mode": "autonomous"}],
                     "packs": [{"name": "toy-pack"}]}


async def test_status_names_a_pack_with_problems(project, path):
    broken = project / "packs" / "broken"
    broken.mkdir()
    (broken / "pack.toml").write_text('[pack]\nname = "broken"\n')
    async with arf_mcp(project, path) as ledger:
        packs = (await ledger.ok("status"))["packs"]
    assert packs[1] == {"name": "toy-pack"}
    assert packs[0]["name"] == "broken" and packs[0]["problems"]
    assert all(isinstance(problem, str) for problem in packs[0]["problems"])


async def test_call_without_a_stamp_is_a_tool_error(project, path):
    async with arf_mcp(project, path) as ledger:
        text = await ledger.refused("status", actor=None)
        assert "PreToolUse hook" in text and "/hooks" in text
        text = await ledger.refused("status", actor={"agent_id": None, "agent_type": None})
        assert "session_id" in text and "/hooks" in text
    assert not (project / ".arf").exists()


async def test_unknown_agent_type_is_a_tool_error(project, path):
    async with arf_mcp(project, path) as ledger:
        for actor in (stamp("general-purpose", "agent-x"), stamp("arf:worker", None),
                      stamp(None, "agent-x")):
            text = await ledger.refused("my_brief", actor=actor, attempt_id="attempt-000001")
            assert text.startswith("Only the main session and the plugin's agents (arf:worker, "
                                   "arf:referee, arf:checker-author) can call the ledger")
            assert "dispatch one of those" in text


async def test_roles_come_from_the_stamp(project, path):
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
        attempt = await ledger.ok("open_attempt", run_id=run["run_id"], instance="i1",
                                  route="direct", brief="Try small numbers.")
        text = await ledger.refused("request_check", actor=WORKER, attempt_id=attempt)
        assert "not a tool for role 'worker'" in text
        # The main session is the coordinator; the refusal is the ledger's own.
        text = await ledger.refused("request_check", attempt_id=attempt)
        assert "not a tool for role" not in text


async def test_main_session_carries_out_an_owner_decision(project, path):
    async with arf_mcp(project, path) as ledger:
        text = await ledger.refused("start_run", actor=WORKER, pack="toy-pack", tier="smoke",
                                    mode="autonomous", decision=decided())
        assert "not a tool for role 'worker'" in text
        run = await started(ledger)
        (decision,) = await ledger.ok("query", kind="Decision", fields=["action", "created_by"])
    assert decision["action"] == "start_run"
    assert decision["created_by"] == {"id": "owner", "role": "human_owner"}
    assert run["run_id"]


async def full_run(ledger, project):
    run = await started(ledger)
    target = run["target_id"]
    checker = (project / "packs" / "toy-pack" / "checker.py").read_text()
    assert (await ledger.ok("target_spec", actor=AUTHOR_A, target_id=target))["statement"]
    draft = await ledger.ok("submit_checker", actor=AUTHOR_A, target_id=target, text=checker,
                            command=TOY_COMMAND)
    await ledger.ok("submit_checker", actor=AUTHOR_B, target_id=target,
                    text=checker + "# an independent copy\n", command=TOY_COMMAND)
    await ledger.ok("freeze_checker", target_id=target, draft_id=draft["draft_id"],
                    decision=decided("freeze draft A"))
    attempt = await ledger.ok("open_attempt", run_id=run["run_id"], instance="i1",
                              route="direct", brief="Try small numbers.")
    await ledger.ok("my_brief", actor=WORKER, attempt_id=attempt)
    (project / "work").mkdir()
    (project / "work" / "candidate.txt").write_text("7")
    await ledger.ok("submit_candidate", actor=WORKER, attempt_id=attempt,
                    path="work/candidate.txt", claim="seven", replay_command="cat candidate")
    return run, attempt


async def test_full_run_over_stdio(project, path):
    async with arf_mcp(project, path) as ledger:
        run, attempt = await full_run(ledger, project)
        check = await ledger.ok("request_check", attempt_id=attempt)
        assert (check["verdict"], check["state"]) == ("accepted", "verified")
        accepted = await ledger.ok("accept_result", attempt_id=attempt,
                                   decision=decided("accept it"))
        assert accepted["state"] == "accepted"
        ended = await ledger.ok("end_run", run_id=run["run_id"], decision=decided("end it"))
        assert ended["final_score"] == 7
        status = await ledger.ok("status")
    assert status["attached_run"] == {"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                      "mode": "autonomous", "state": "ended"}
    assert status["open_runs"] == []


async def test_hiding_an_ended_run_does_not_move_the_session(project, path):
    async with arf_mcp(project, path) as ledger:
        ended = await started(ledger)
        await ledger.ok("end_run", run_id=ended["run_id"], decision=decided("end it"))
        open_run = await started(ledger)
        await ledger.ok("set_hidden", run_id=ended["run_id"], hidden=True,
                        decision=decided("hide it"))
        status = await ledger.ok("status")
    assert status["attached_run"]["id"] == open_run["run_id"]


async def test_a_new_server_resumes_the_run(project, path):
    """A new session is attached to no run. It is told the last run worked
    on, and run_state attaches it."""
    async with arf_mcp(project, path) as ledger:
        run, attempt = await full_run(ledger, project)
    later = stamp(None, None, session_id="session-2")
    async with arf_mcp(project, path) as ledger:
        status = await ledger.ok("status", actor=later)
        assert status["attached_run"] is None
        assert status["last_run"] == {"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                      "mode": "autonomous", "state": "open"}
        assert status["open_runs"] == [{"id": run["run_id"], "pack": "toy-pack",
                                        "tier": "smoke", "mode": "autonomous"}]
        state = await ledger.ok("run_state", actor=later, run_id=run["run_id"])
        assert (await ledger.ok("status", actor=later))["attached_run"]["id"] == run["run_id"]
    assert [(a["id"], a["state"]) for a in state["attempts"]] == [(attempt, "candidate")]


def inbox_line(project, record):
    with (project / ".arf" / "inbox.jsonl").open("a") as f:
        f.write(json.dumps(record) + "\n")


async def test_a_later_session_is_recorded_into_a_run_once_it_resumes_it(project, path):
    """status attaches no run, and resuming the run with run_state records
    the owner's messages from then on, not what they wrote before."""
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
    later = stamp(None, None, session_id="session-2")
    async with arf_mcp(project, path) as ledger:
        inbox_line(project, {"kind": "prompt", "session_id": "session-2",
                             "prompt": "Where did the run get to?"})
        await ledger.ok("status", actor=later)
        assert await ledger.ok("query", actor=later, kind="Message", fields=["id"]) == []
        await ledger.ok("run_state", actor=later, run_id=run["run_id"])
        inbox_line(project, {"kind": "prompt", "session_id": "session-2",
                             "prompt": "Carry on with the run."})
        messages = await ledger.ok("query", actor=later, kind="Message",
                                   fields=["run_id", "sender"])
    assert [(m["run_id"], m["sender"]) for m in messages] == [(run["run_id"], "owner")]


async def test_a_call_naming_an_attempt_attaches_the_session_to_its_run(project, path):
    """A worker dispatched before the server restarted carries on with its
    attempt; that call attaches the session to the attempt's run. An ended
    run attaches nothing."""
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
        attempt = await ledger.ok("open_attempt", run_id=run["run_id"], instance="i1",
                                  route="direct", brief="Try small numbers.")
        ended = await started(ledger)
        await ledger.ok("end_run", run_id=ended["run_id"], decision=decided("end it"))
    later = stamp(None, None, session_id="session-2")
    worker = stamp("arf:worker", "agent-w1", session_id="session-2")
    async with arf_mcp(project, path) as ledger:
        # Reads attach nothing, and an ended run attaches nothing.
        for tool in ("usage", "export"):
            await ledger.ok(tool, actor=later, run_id=run["run_id"])
        await ledger.ok("usage", actor=later, run_id=ended["run_id"])
        assert (await ledger.ok("status", actor=later))["attached_run"] is None
        await ledger.ok("my_brief", actor=worker, attempt_id=attempt)
        assert (await ledger.ok("status", actor=later))["attached_run"]["id"] == run["run_id"]


async def test_the_main_sessions_work_on_another_run_moves_the_session_there(project, path):
    """With two runs open, the first changing call attaches the session; a
    changing call of the main session on the other run moves it there, and
    neither reads nor an agent's calls move it."""
    async with arf_mcp(project, path) as ledger:
        a, b = (await started(ledger))["run_id"], (await started(ledger))["run_id"]
    later = stamp(None, None, session_id="session-2")
    worker = stamp("arf:worker", "agent-w1", session_id="session-2")

    async def attached():
        return (await ledger.ok("status", actor=later))["attached_run"]["id"]

    async with arf_mcp(project, path) as ledger:
        on_a = await ledger.ok("open_attempt", actor=later, run_id=a, instance="i1",
                               route="direct", brief="Try small numbers.")
        assert await attached() == a
        await ledger.ok("usage", actor=later, run_id=b)
        await ledger.ok("query", actor=later, kind="Run", fields=["id"], filters={"id": b})
        assert await attached() == a
        await ledger.ok("open_attempt", actor=later, run_id=b, instance="i1",
                        route="direct", brief="Try small numbers.")
        assert await attached() == b
        await ledger.ok("my_brief", actor=worker, attempt_id=on_a)
        assert await attached() == b


async def test_the_last_turns_usage_is_recorded_as_the_server_ends(project, path, tmp_path):
    transcript = tmp_path / "main.jsonl"
    transcript.write_text((Path(__file__).parent / "fixtures" / "transcripts" /
                           "main.jsonl").read_text())
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
        inbox_line(project, {"kind": "usage", "session_id": MAIN["session_id"],
                             "agent_id": None, "agent_type": None,
                             "transcript": str(transcript)})
    p = Project(project)
    try:
        (usage,) = p.open().ledger.query("Usage")
    finally:
        p.close()
    assert (usage["run_id"], usage["role"]) == (run["run_id"], "coordinator")


def run_started(server):
    error, text = server.call_tool("start_run", {
        "pack": "toy-pack", "tier": "smoke", "mode": "autonomous", "decision": decided(),
        "_actor": MAIN})
    assert not error, text
    return json.loads(text)["run_id"]


async def test_a_server_that_ended_abruptly_is_recovered_from(project, path):
    """A server killed mid-session leaves its lock file and record behind;
    the next one opens the project with no action from the person."""
    killed = StdioServer(project, path)
    try:
        run_id = run_started(killed)
    finally:
        killed.kill()
    async with arf_mcp(project, path) as ledger:
        status = await ledger.ok("status")
    assert status["last_run"]["id"] == run_id


async def test_a_server_asked_to_terminate_closes_the_project(project, path):
    """Asked to terminate while its input is still open, the server closes
    the project and exits."""
    server = StdioServer(project, path)
    try:
        run_started(server)
        server.process.send_signal(signal.SIGTERM)
        assert server.process.wait(timeout=30) == 0
    finally:
        server.kill()
    p = Project(project)
    try:
        p.open()  # not busy
    finally:
        p.close()


async def test_second_server_on_the_project_reports_it_busy(project, path):
    async with arf_mcp(project, path) as first:
        await started(first)
        async with arf_mcp(project, path) as second:
            text = await second.refused("status")
            assert "another session" in text
        await first.ok("status")


async def test_export_writes_into_the_run_folder(project, path):
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
        out = await ledger.ok("export", run_id=run["run_id"])
        assert "no Run" in await ledger.refused("export", run_id="run-999999")
    directory = project / "runs" / run["run_id"] / "export"
    events = [json.loads(line) for line in
              (directory / "events.jsonl").read_text().splitlines()]
    assert out == {"path": str(directory), "events": len(events), "artifacts": 0}
    assert json.loads((directory / "export.json").read_text())["run_id"] == run["run_id"]
    assert events[0]["seq"] == 1
    assert any(e["op"] == "create" and e["kind"] == "Run" for e in events)
    events_in_record = (project / ".arf" / "ledger" / "events.jsonl").read_text().splitlines()
    assert [json.loads(line) for line in events_in_record] == events


async def test_remove_pack_through_the_session(project, path):
    async with arf_mcp(project, path) as ledger:
        run = await started(ledger)
        text = await ledger.refused("remove_pack", pack="toy-pack", also=[],
                                    decision=decided("remove the pack"))
        assert f"run {run['run_id']} of toy-pack is open; end it first" in text
        await ledger.ok("end_run", run_id=run["run_id"], decision=decided("end it"))
        plan = await ledger.ok("removal_plan", pack="toy-pack")
        assert plan["refusals"] == [] and [r["id"] for r in plan["runs"]] == [run["run_id"]]
        for tool, args in (("removal_plan", {}), ("remove_pack", {"also": [],
                                                                 "decision": decided()})):
            text = await ledger.refused(tool, actor=WORKER, pack="toy-pack", **args)
            assert f"{tool} is not a tool for role 'worker'" in text
        out = await ledger.ok("remove_pack", pack="toy-pack", also=[],
                              decision=decided("remove the pack"))
        status = await ledger.ok("status")
        runs = await ledger.ok("query", kind="Run", fields=["id"])
        decisions = await ledger.ok("query", kind="Decision", fields=["id"])
    log = [json.loads(line) for line in
           (project / ".arf" / "ledger" / "events.jsonl").read_text().splitlines()]
    assert out == {"pack": "toy-pack", "removed": log[-1]["removed"], "remaining_paths": [],
                   "events": len(log)}
    assert out["removed"]["runs"] == [run["run_id"]] and log[-1]["op"] == "remove_pack"
    assert status["open_runs"] == [] and status["packs"] == []
    assert status["attached_run"] is None and status["last_run"] is None
    assert runs == [] and not (project / "packs" / "toy-pack").exists()
    assert decisions == []  # the decision is in the removal event, not in a record


def test_a_session_attached_to_a_removed_run_is_attached_to_none(project, monkeypatch):
    """Every session attached to a removed run is attached to none, and
    nothing a session sends is recorded against a removed run, even for a
    session that still names it."""
    monkeypatch.setenv("ARF_STORE", "file")
    transcript = Path(__file__).parent / "fixtures" / "transcripts" / "main.jsonl"
    session = Session(Project(project))
    later = stamp(None, None, session_id="session-2")
    caller = stamp(None, None, session_id="session-4")
    try:
        run_id = session.call("start_run", {"pack": "toy-pack", "tier": "smoke",
                                            "mode": "autonomous", "decision": decided(),
                                            "_actor": MAIN})["run_id"]
        session.call("run_state", {"run_id": run_id, "_actor": later})
        assert session.attached == {MAIN["session_id"]: run_id, "session-2": run_id}
        session.call("end_run", {"run_id": run_id, "decision": decided("end it"),
                                 "_actor": MAIN})
        session.call("remove_pack", {"pack": "toy-pack", "also": [],
                                     "decision": decided("remove the pack"), "_actor": MAIN})
        assert session.attached == {}
        session.attached["session-3"] = run_id
        for session_id in (MAIN["session_id"], "session-2", "session-3"):
            inbox_line(project, {"kind": "prompt", "session_id": session_id,
                                 "prompt": "Are you still there?"})
            inbox_line(project, {"kind": "usage", "session_id": session_id, "agent_id": None,
                                 "agent_type": None, "transcript": str(transcript)})
        assert session.call("status", {"_actor": caller})["attached_run"] is None
        for kind in ("Message", "Usage"):
            assert session.call("query", {"kind": kind, "fields": ["id"],
                                          "_actor": caller}) == []
    finally:
        session.close()
    p = Project(project)
    try:
        ledger = p.open().ledger
        assert ledger.query("Message") == [] and ledger.query("Usage") == []
    finally:
        p.close()


def test_a_session_on_another_run_is_recorded_after_a_removal(project, monkeypatch):
    """The record opens again after a removal, so a session at work on
    another pack's run goes on being recorded, its last turn included."""
    monkeypatch.setenv("ARF_STORE", "file")
    other = project / "packs" / "other-pack"
    shutil.copytree(project / "packs" / "toy-pack", other)
    (other / "pack.toml").write_text((other / "pack.toml").read_text().replace(
        'name = "toy-pack"', 'name = "other-pack"'))
    session = Session(Project(project))
    later = stamp(None, None, session_id="session-2")
    try:
        removed = session.call("start_run", {"pack": "toy-pack", "tier": "smoke",
                                             "mode": "autonomous", "decision": decided(),
                                             "_actor": MAIN})["run_id"]
        session.call("end_run", {"run_id": removed, "decision": decided("end it"),
                                 "_actor": MAIN})
        kept = session.call("start_run", {"pack": "other-pack", "tier": "smoke",
                                          "mode": "autonomous", "decision": decided(),
                                          "_actor": later})["run_id"]
        session.call("remove_pack", {"pack": "toy-pack", "also": [],
                                     "decision": decided("remove the pack"), "_actor": MAIN})
        assert session.attached == {"session-2": kept}
        assert session.project.service is not None
        inbox_line(project, {"kind": "prompt", "session_id": "session-2",
                             "prompt": "Carry on with the other pack."})
    finally:
        session.close()
    p = Project(project)
    try:
        (message,) = p.open().ledger.query("Message")
    finally:
        p.close()
    assert message["run_id"] == kept


def ended_toy_run(session):
    run_id = session.call("start_run", {"pack": "toy-pack", "tier": "smoke",
                                        "mode": "autonomous", "decision": decided(),
                                        "_actor": MAIN})["run_id"]
    session.call("end_run", {"run_id": run_id, "decision": decided("end it"), "_actor": MAIN})
    return run_id


REMOVE_TOY = {"pack": "toy-pack", "also": [], "decision": decided("remove the pack"),
              "_actor": MAIN}


def test_a_removal_that_fails_once_its_journal_exists_detaches_the_sessions(project,
                                                                            monkeypatch):
    """The journal is in place when the call fails: the record is closed, the
    sessions on the removed run are attached to none, and the next call
    completes the removal."""
    from arf import removal
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    try:
        run_id = ended_toy_run(session)
        stale = session.project.service
        real = removal.delete_files

        def fails(*args, **kwargs):
            raise OSError(5, "Input/output error")
        monkeypatch.setattr(removal, "delete_files", fails)
        with pytest.raises(StoreUnavailable) as stopped:
            session.call("remove_pack", dict(REMOVE_TOY))
        monkeypatch.setattr(removal, "delete_files", real)
        assert str(stopped.value) == (
            "the removal of pack toy-pack stopped part way: [Errno 5] Input/output error. "
            f"Nothing is lost: its journal ({project / '.arf' / 'removal'}) holds the removal, "
            "and the next call completes it")
        assert session.attached == {} and session.project.service is None
        with pytest.raises(GuardError, match="Call again"):
            stale.log_message(run_id, "owner", "coordinator", b"too late")
        assert session.call("status", {"_actor": MAIN})["open_runs"] == []
        assert session.call("query", {"kind": "Run", "fields": ["id"], "_actor": MAIN}) == []
    finally:
        session.close()
    assert not (project / "packs" / "toy-pack").exists()
    assert not (project / ".arf" / "removal").exists()


@pytest.mark.parametrize("status", [500, 0])
def test_a_store_error_once_the_journal_exists_says_the_removal_stopped(project, monkeypatch,
                                                                        status):
    """A store's error after the journal is in place is the removal's: it
    says the removal stopped part way and the next call completes it, not
    that the step may not have been recorded."""
    from arf import removal
    from arf.cyoda.client import CyodaError
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    try:
        ended_toy_run(session)
        real = removal.replace_file_log

        def fails(arf):
            raise CyodaError(status, "no answer")
        monkeypatch.setattr(removal, "replace_file_log", fails)
        with pytest.raises(StoreUnavailable) as stopped:
            session.call("remove_pack", dict(REMOVE_TOY))
        monkeypatch.setattr(removal, "replace_file_log", real)
        text = str(stopped.value)
        assert text.startswith("the removal of pack toy-pack stopped part way: "
                               f"cyoda answered {status}: no answer. Nothing is lost")
        assert "the next call completes it" in text and "run_state" not in text
        assert session.call("query", {"kind": "Run", "fields": ["id"], "_actor": MAIN}) == []
    finally:
        session.close()
    assert not (project / "packs" / "toy-pack").exists()
    assert not (project / ".arf" / "removal").exists()


def other_pack(project):
    """A second pack in the project, a renamed copy of the toy pack."""
    other = project / "packs" / "other-pack"
    shutil.copytree(project / "packs" / "toy-pack", other)
    (other / "pack.toml").write_text((other / "pack.toml").read_text().replace(
        'name = "toy-pack"', 'name = "other-pack"'))


WRITER = stamp(None, None, session_id="session-2")


def at_work(session):
    """The toy pack's run ended, and another session at work on an open run
    of the other pack. Return that run's ID."""
    other_pack(session.project.root)
    ended_toy_run(session)
    return session.call("start_run", {"pack": "other-pack", "tier": "smoke",
                                      "mode": "autonomous", "decision": decided(),
                                      "_actor": WRITER})["run_id"]


def open_attempt(session, run_id):
    """Another session's write on the run: an attempt opened, its ID returned."""
    return session.call("open_attempt", {"run_id": run_id, "instance": "i1", "route": "r",
                                         "brief": "Try small numbers.", "_actor": WRITER})


def held_ids(project):
    p = Project(project)
    try:
        return {r["id"] for r in p.open().ledger.query("Attempt")}
    finally:
        p.close()


def test_a_call_that_comes_in_as_a_removal_begins_is_kept_and_does_not_stop_it(
        project, monkeypatch):
    """Another session's call that reaches the record after the removal's
    call began and before the removal holds the record: the removal is
    prepared on the record with it, and goes ahead."""
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    try:
        kept = at_work(session)
        real, written = session._remove, []

        def after_another_call(*args):
            writer = threading.Thread(target=lambda: written.append(open_attempt(session, kept)))
            writer.start()
            writer.join()
            return real(*args)
        monkeypatch.setattr(session, "_remove", after_another_call)
        out = session.call("remove_pack", dict(REMOVE_TOY))
        assert out["pack"] == "toy-pack" and out["remaining_paths"] == []
    finally:
        session.close()
    assert len(written) == 1 and written[0] in held_ids(project)


def test_calls_that_come_in_while_a_removal_holds_the_record_wait_or_are_refused(
        project, monkeypatch):
    """A call that comes in while the removal is prepared and carried out
    waits: through the server it is served by the record opened again
    afterwards; on the service it reached, which the removal closes, it is
    refused and changes nothing."""
    from arf.service import LedgerService
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    results: dict[str, object] = {}
    threads = []
    try:
        kept = at_work(session)
        real = LedgerService.remove_pack

        def outcome(name, call):
            try:
                results[name] = call()
            except GuardError as exc:
                results[name] = exc

        def with_calls_coming_in(self, *args, **kwargs):
            threads.extend([
                threading.Thread(target=outcome, args=(
                    "server", lambda: open_attempt(session, kept))),
                threading.Thread(target=outcome, args=(
                    "service", lambda: self.log_message(kept, "owner", "coordinator",
                                                        b"one more thing")))])
            for thread in threads:
                thread.start()
            return real(self, *args, **kwargs)
        monkeypatch.setattr(LedgerService, "remove_pack", with_calls_coming_in)
        out = session.call("remove_pack", dict(REMOVE_TOY))
        assert out["remaining_paths"] == []
        for thread in threads:
            thread.join(timeout=30)
        assert not any(thread.is_alive() for thread in threads)
        assert isinstance(results["service"], GuardError)
        assert "Call again" in str(results["service"])
        log = session.project.service.ledger.export()
        created = {e["id"]: e["seq"] for e in log if e["op"] == "create"}
        removed_at = next(e["seq"] for e in log if e["op"] == "remove_pack")
        assert created[results["server"]] > removed_at
        assert hashlib.sha256(b"one more thing").hexdigest() not in json.dumps(log)
    finally:
        session.close()


def test_a_removal_goes_ahead_while_another_session_writes_on_its_run(project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    written, refused, failed, stop = [], [], [], threading.Event()
    try:
        kept = at_work(session)

        def writes():
            while not stop.is_set() or len(written) < 6:
                try:
                    written.append(open_attempt(session, kept))
                except GuardError as exc:
                    refused.append(str(exc))
                except Exception as exc:
                    failed.append(exc)
                    return
        writer = threading.Thread(target=writes)
        writer.start()
        deadline = time.monotonic() + 60
        while len(written) < 3 and not failed and time.monotonic() < deadline:
            time.sleep(0.01)
        try:
            out = session.call("remove_pack", dict(REMOVE_TOY))
        finally:
            stop.set()
            writer.join(timeout=60)
        assert out["pack"] == "toy-pack" and out["remaining_paths"] == []
    finally:
        session.close()
    assert not writer.is_alive() and failed == []
    assert all("Call again" in reason for reason in refused), refused
    assert set(written) <= held_ids(project) and len(written) >= 6
    assert not (project / "packs" / "toy-pack").exists()


def test_counted_messages_are_kept_through_two_removals(project, monkeypatch, tmp_path):
    """The messages a removed run's usage counted stay counted, through the
    session, after a first removal and after a second."""
    monkeypatch.setenv("ARF_STORE", "file")
    transcript = tmp_path / "main.jsonl"
    shutil.copyfile(Path(__file__).parent / "fixtures" / "transcripts" / "main.jsonl",
                    transcript)
    usage = {"kind": "usage", "session_id": MAIN["session_id"], "agent_id": None,
             "agent_type": None, "transcript": str(transcript)}
    other_pack(project)
    session = Session(Project(project))
    try:
        removed = session.call("start_run", {"pack": "toy-pack", "tier": "smoke",
                                             "mode": "autonomous", "decision": decided(),
                                             "_actor": MAIN})["run_id"]
        inbox_line(project, usage)
        (counted,) = session.call("query", {"kind": "Usage", "fields": ["message_ids"],
                                            "_actor": MAIN})
        assert counted["message_ids"]
        session.call("end_run", {"run_id": removed, "decision": decided("end it"),
                                 "_actor": MAIN})
        kept = session.call("start_run", {"pack": "other-pack", "tier": "smoke",
                                          "mode": "autonomous", "decision": decided(),
                                          "_actor": MAIN})["run_id"]
        session.call("remove_pack", dict(REMOVE_TOY))
        inbox_line(project, usage)
        after = session.call("query", {"kind": "Usage", "fields": ["run_id", "message_ids"],
                                       "_actor": MAIN})
        assert all(u["run_id"] == kept and not u["message_ids"] for u in after), after
        session.call("end_run", {"run_id": kept, "decision": decided("end it"), "_actor": MAIN})
        session.call("remove_pack", {**REMOVE_TOY, "pack": "other-pack"})
        assert session.project.service.counted_messages(str(transcript)) == set(
            counted["message_ids"])
        inbox_line(project, usage)
        assert session.call("query", {"kind": "Usage", "fields": ["id"], "_actor": MAIN}) == []
    finally:
        session.close()


def test_a_record_that_does_not_reopen_after_a_removal_says_the_pack_was_removed(
        project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project))
    try:
        ended_toy_run(session)
        real, failed = Project.open, []

        def fails_once(self):
            if self.service is None and not failed:
                failed.append(True)
                raise StoreUnavailable("the disk is not answering")
            return real(self)
        monkeypatch.setattr(Project, "open", fails_once)
        with pytest.raises(StoreUnavailable) as refused:
            session.call("remove_pack", dict(REMOVE_TOY))
        text = str(refused.value)
        assert "toy-pack was removed" in text and "could not be opened again" in text
        assert "the disk is not answering" in text
        status = session.call("status", {"_actor": MAIN})
        assert status["open_runs"] == [] and status["packs"] == []
    finally:
        session.close()


def holding_a_unit(session):
    """A run of the desk pack holding unit u-1, taken through the session;
    return the run's ID."""
    run_id = session.call("start_run", {"pack": "desk-pack", "tier": "solid",
                                        "mode": "autonomous", "decision": decided(),
                                        "_actor": MAIN})["run_id"]
    desk_says(session.project.service, next=[unit("u-1")])
    session.call("next_unit", {"run_id": run_id, "_actor": MAIN})
    return run_id


def test_the_session_beats_while_it_lives_and_stops_when_it_closes(project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    install_desk(project / "packs")
    clock = Clock()
    session = Session(Project(project, clock=clock), beat_every=0.01)
    try:
        holding_a_unit(session)
        service = session.project.service
        assert desk_beats(service) == []
        clock.now += 300  # the desk pack's beat_interval_s
        assert waited(lambda: desk_beats(service)), "the session's timer ran no beat"
    finally:
        session.close()
    assert not session._beating.is_alive()
    assert len(desk_beats(service)) == 1


class LookedAt(Project):
    """A project that counts the looks at its service; the timer looks once
    each time it runs."""

    def __init__(self, *args, **kwargs):
        self.looks = 0
        super().__init__(*args, **kwargs)

    @property
    def service(self):
        self.looks += 1
        return self._service

    @service.setter
    def service(self, value):
        self._service = value


def test_the_timer_never_opens_the_project(project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    opened = []
    real = Project.open

    def opening(self):
        opened.append(True)
        return real(self)
    monkeypatch.setattr(Project, "open", opening)
    watched = LookedAt(project)
    session = Session(watched, beat_every=0.01)
    try:
        assert waited(lambda: watched.looks >= 3), "the timer did not run"
        assert opened == [] and watched._service is None
    finally:
        session.close()


def test_the_timer_survives_a_reopened_record(project, monkeypatch):
    """After a pack's removal the record is opened again on a new service:
    the timer beats on that one, which beats at once the unit it has not
    beaten."""
    monkeypatch.setenv("ARF_STORE", "file")
    install_desk(project / "packs")
    session = Session(Project(project, clock=Clock()), beat_every=0.01)
    try:
        holding_a_unit(session)
        before = session.project.service
        ended_toy_run(session)
        session.call("remove_pack", dict(REMOVE_TOY))
        after = session.project.service
        assert after is not before
        assert waited(lambda: desk_beats(after)), "the timer did not beat on the reopened record"
        assert session._beating.is_alive()
    finally:
        session.close()
    assert not session._beating.is_alive()


def test_closing_the_session_closes_its_service_before_the_project(project, monkeypatch):
    """A beat still under way when the session closes writes nothing to the
    record it reached once the project is let go."""
    monkeypatch.setenv("ARF_STORE", "file")
    monkeypatch.setattr(mcp_server, "BEAT_JOIN_S", 0.05)
    install_desk(project / "packs")
    clock = Clock()
    session = Session(Project(project, clock=clock), beat_every=0.01)
    try:
        holding_a_unit(session)
        service = session.project.service
        desk_says(service, beat=[{"print": {"lease": "withdrawn", "reason": "gone"},
                                  "wait_for": "go"}])
        clock.now += 300
        assert waited(lambda: desk_beats(service)), "the session's timer ran no beat"
    finally:
        session.close()
    assert service._closed
    (desk_workspace(service) / "go").touch()
    session._beating.join(20)
    assert not session._beating.is_alive()
    reopened = Project(project)
    try:
        assert reopened.open().ledger.query("Unit")[0]["state"] == "held"
    finally:
        reopened.close()


def test_a_halted_ledger_is_reopened_on_a_new_service_and_the_old_one_closed(project,
                                                                             monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project), beat_every=3600)
    try:
        session.call("start_run", {"pack": "toy-pack", "tier": "smoke", "mode": "autonomous",
                                   "decision": decided(), "_actor": MAIN})
        old = session.project.service
        old.ledger.halted = "the store stopped"
        session.call("status", {"_actor": MAIN})
        assert session.project.service is not old and old._closed
    finally:
        session.close()


def test_a_store_that_stops_during_a_call_closes_the_service(project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project), beat_every=3600)
    try:
        run_id = session.call("start_run", {"pack": "toy-pack", "tier": "smoke",
                                            "mode": "autonomous", "decision": decided(),
                                            "_actor": MAIN})["run_id"]
        old = session.project.service

        def stops(actor, run_id):
            raise LedgerHalted("the store stopped")
        monkeypatch.setattr(old, "run_state", stops)
        with pytest.raises(StoreStopped):
            session.call("run_state", {"run_id": run_id, "_actor": MAIN})
        assert old._closed and session.project.service is None
    finally:
        session.close()


def test_the_timer_survives_an_unexpected_failure(project, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(project), beat_every=0.01)
    try:
        session.call("start_run", {"pack": "toy-pack", "tier": "smoke", "mode": "autonomous",
                                   "decision": decided(), "_actor": MAIN})
        calls = []

        def flaky():
            calls.append(True)
            if len(calls) == 1:
                raise RuntimeError("an unexpected failure")
        monkeypatch.setattr(session.project.service, "beat_due", flaky)
        assert waited(lambda: len(calls) >= 2), "the timer stopped after a failure"
        assert session._beating.is_alive()
    finally:
        session.close()


def test_help_starts_no_server(project):
    out = subprocess.run([sys.executable, "-m", "arf.mcp_server", "--help"], text=True,
                         capture_output=True, timeout=30)
    assert out.returncode == 0 and "arf-mcp" in out.stdout


@needs_cyoda
async def test_a_store_that_stops_is_reopened_by_the_next_call(project):
    """Cyoda stops mid-session. The call that meets it says so and what to
    check; the next call reopens the ledger, with the run."""
    async with arf_mcp(project, os.environ["PATH"]) as ledger:
        run = await started(ledger)
        pid = json.loads((project / ".arf" / "cyoda" / "cyoda.pid").read_text())["pid"]
        os.kill(pid, signal.SIGKILL)
        text = await ledger.refused("open_attempt", run_id=run["run_id"], instance="i1",
                                    route="direct", brief="Try small numbers.")
        assert "next call reopens" in text and "run_state" in text
        state = await ledger.ok("run_state", run_id=run["run_id"])
        assert state["state"] == "open"
        attempt = await ledger.ok("open_attempt", run_id=run["run_id"], instance="i1",
                                  route="direct", brief="Try small numbers.")
        assert attempt
        again = json.loads((project / ".arf" / "cyoda" / "cyoda.pid").read_text())["pid"]
    assert again != pid and process_info(again) is None
