"""Hook reports: caller identity from PreToolUse payloads."""
import threading
import time

import pytest

from arf.ledger import Actor
from arf.reports import TOOL_PREFIX, Refused, ReportStore


def payload(tool="submit_candidate", tool_use_id="t1", **extra):
    return {
        "hook_event_name": "PreToolUse",
        "tool_name": TOOL_PREFIX + tool,
        "tool_use_id": tool_use_id,
        "tool_input": {},
        "session_id": "claude-session",
        "transcript_path": "/x.jsonl",
        "cwd": "/",
        "permission_mode": "default",
        **extra,
    }


@pytest.fixture
def store():
    return ReportStore(wait_s=0.05)


def test_subagent_report_gives_its_role(store):
    store.add("s", payload(agent_id="a1", agent_type="arf:referee"))
    assert store.caller("s", "t1", "submit_candidate") == Actor("a1", "referee")


def test_main_session_is_coordinator(store):
    store.add("s", payload())
    assert store.caller("s", "t1", "submit_candidate") == Actor("main:s", "coordinator")


def test_main_session_on_an_owner_tool_is_the_owner(store):
    store.add("s", payload(tool="start_run"))
    assert store.caller("s", "t1", "start_run") == Actor("owner", "human_owner")


def test_subagent_cannot_call_an_owner_tool(store):
    store.add("s", payload(tool="accept_result", agent_id="a1", agent_type="arf:worker"))
    with pytest.raises(Refused):
        store.caller("s", "t1", "accept_result")


@pytest.mark.parametrize("extra", [
    {"agent_id": "a1", "agent_type": "worker"},
    {"agent_id": "a1", "agent_type": "general-purpose"},
    {"agent_id": "a1", "agent_type": "other:worker"},
    {"agent_id": "a1"},
    {"agent_type": "arf:worker"},
])
def test_unknown_agent_type_is_refused(store, extra):
    store.add("s", payload(**extra))
    with pytest.raises(Refused):
        store.caller("s", "t1", "submit_candidate")


def test_missing_report_is_refused_after_the_wait(store):
    start = time.monotonic()
    with pytest.raises(Refused):
        store.caller("s", "t1", "submit_candidate")
    assert time.monotonic() - start < 1


def test_report_arriving_during_the_wait_is_used():
    store = ReportStore(wait_s=2.0)
    timer = threading.Timer(0.02, store.add, ("s", payload(agent_id="a1", agent_type="arf:worker")))
    timer.start()
    assert store.caller("s", "t1", "submit_candidate") == Actor("a1", "worker")
    timer.join()


def test_report_for_another_tool_is_refused(store):
    store.add("s", payload(tool="start_run"))
    with pytest.raises(Refused):
        store.caller("s", "t1", "submit_candidate")


def test_report_is_used_once(store):
    store.add("s", payload())
    store.caller("s", "t1", "submit_candidate")
    with pytest.raises(Refused):
        store.caller("s", "t1", "submit_candidate")


def test_report_from_another_session_is_not_used(store):
    store.add("s1", payload())
    with pytest.raises(Refused):
        store.caller("s2", "t1", "submit_candidate")


def test_old_reports_are_dropped():
    now = [0.0]
    store = ReportStore(wait_s=0.01, keep_s=10.0, clock=lambda: now[0])
    store.add("s", payload())
    now[0] = 11.0
    store.add("s", payload(tool_use_id="t2"))
    with pytest.raises(Refused):
        store.caller("s", "t1", "submit_candidate")
    assert store.caller("s", "t2", "submit_candidate") == Actor("main:s", "coordinator")
