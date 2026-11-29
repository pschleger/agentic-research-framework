"""The inbox: the owner's messages and agents' usage, handed over by the
plugin's hooks and recorded for the attached run."""
import json
import shutil
from pathlib import Path

import pytest

from arf import inbox
from arf.ledger import Actor
from arf.project import Project

from helpers import COORD, OWNER, decided, path_without_cyoda

TRANSCRIPTS = Path(__file__).parent / "fixtures" / "transcripts"


@pytest.fixture
def project(packs_root, tmp_path, monkeypatch):
    monkeypatch.setenv("PATH", path_without_cyoda(tmp_path))
    p = Project(packs_root.parent)
    yield p
    p.close()


@pytest.fixture
def run_id(project):
    svc = project.open()
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
    project.attach(run["run_id"])
    return run["run_id"]


def messages(svc, run_id):
    return [(m["sender"], m["recipient"], svc.ledger.get_artifact(m["content_sha256"]))
            for m in svc.ledger.query("Message", run_id=run_id)]


def test_append_does_nothing_without_a_record(project):
    inbox.append(project.root, {"kind": "prompt", "prompt": "hello"})
    assert not project.exists()
    assert not (project.root / ".arf").exists()


def test_prompt_is_logged_for_the_attached_run(project, run_id):
    svc = project.open()
    inbox.append(project.root, {"kind": "prompt", "prompt": "Try the small cells first.\nThen"})
    assert inbox.drain(project, svc) == 1
    assert messages(svc, run_id) == [("owner", "coordinator",
                                      "Try the small cells first.\nThen".encode())]
    assert inbox.drain(project, svc) == 0
    assert len(messages(svc, run_id)) == 1


def test_records_with_no_attached_run_are_consumed_not_logged(project, tmp_path):
    svc = project.open()
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
    transcript = tmp_path / "main.jsonl"
    shutil.copy(TRANSCRIPTS / "main.jsonl", transcript)
    inbox.append(project.root, {"kind": "prompt", "prompt": "hello"})
    inbox.append(project.root, {"kind": "usage", "agent_id": None, "agent_type": None,
                                "transcript": str(transcript)})
    assert inbox.drain(project, svc) == 0
    project.attach(run["run_id"])
    assert inbox.drain(project, svc) == 0
    assert svc.ledger.query("Message") == [] and svc.ledger.query("Usage") == []


def usage_record(transcript, agent_id="agent-a1", agent_type="arf:worker"):
    return {"kind": "usage", "agent_id": agent_id, "agent_type": agent_type,
            "transcript": str(transcript)}


def test_usage_is_counted_once_across_drains(project, run_id, tmp_path):
    svc = project.open()
    attempt = svc.open_attempt(COORD, run_id, "i1", "direct", "Try small numbers.")
    svc.my_brief(Actor("agent-a1", "worker"), attempt)
    transcript = tmp_path / "agent.jsonl"
    shutil.copy(TRANSCRIPTS / "agent.jsonl", transcript)
    inbox.append(project.root, usage_record(transcript))
    inbox.append(project.root, usage_record(transcript))
    assert inbox.drain(project, svc) == 2
    (usage,) = svc.ledger.query("Usage")
    assert (usage["agent_id"], usage["role"], usage["attempt_id"]) == (
        "agent-a1", "worker", attempt)
    assert usage["tokens"] == {"input": 4, "cache_read": 110, "cache_creation": 5, "output": 10}

    # A new process counts nothing again, and records what the transcript gained.
    project.close()
    again = Project(project.root)
    try:
        svc = again.open()
        inbox.append(project.root, usage_record(transcript))
        with transcript.open("a") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T10:02:00Z",
                                "message": {"id": "n3", "usage": {"input_tokens": 2,
                                                                  "output_tokens": 3}}}) + "\n")
        inbox.append(project.root, usage_record(transcript))
        assert inbox.drain(again, svc) == 2
        first, second = svc.ledger.query("Usage")
        assert first == usage
        assert second["tokens"] == {"input": 2, "cache_read": 0, "cache_creation": 0,
                                    "output": 3}
        assert second["message_ids"] == ["n3"]
    finally:
        again.close()


def test_usage_of_the_main_session_and_of_other_agents(project, run_id, tmp_path):
    svc = project.open()
    transcript = tmp_path / "main.jsonl"
    shutil.copy(TRANSCRIPTS / "main.jsonl", transcript)
    inbox.append(project.root, usage_record(transcript, None, None))
    inbox.append(project.root, usage_record(TRANSCRIPTS / "agent.jsonl", "x1", "general"))
    assert inbox.drain(project, svc) == 2
    main, other = svc.ledger.query("Usage")
    assert (main["agent_id"], main["role"], main["attempt_id"]) == (
        "coordinator", "coordinator", None)
    assert (other["agent_id"], other["role"]) == ("x1", "general")


def test_malformed_line_is_skipped(project, run_id, tmp_path):
    svc = project.open()
    path = project.root / ".arf" / "inbox.jsonl"
    with path.open("ab") as f:
        f.write(b'{"kind": "prompt", "prompt": \n')
        f.write(b'["not", "a", "record"]\n')
        f.write(b'{"kind": "prompt", "prompt": 7}\n')
        f.write(b'{"kind": "usage", "agent_id": 1, "agent_type": null, "transcript": "t"}\n')
    inbox.append(project.root, usage_record(tmp_path / "missing.jsonl"))
    inbox.append(project.root, {"kind": "prompt", "prompt": "still read"})
    assert inbox.drain(project, svc) == 1
    assert messages(svc, run_id) == [("owner", "coordinator", b"still read")]
    assert svc.ledger.query("Usage") == []
    assert inbox.drain(project, svc) == 0


def test_a_line_still_being_written_waits(project, run_id):
    svc = project.open()
    path = project.root / ".arf" / "inbox.jsonl"
    line = json.dumps({"kind": "prompt", "prompt": "whole"}).encode()
    path.write_bytes(line[:10])
    assert inbox.drain(project, svc) == 0
    with path.open("ab") as f:
        f.write(line[10:] + b"\n")
    assert inbox.drain(project, svc) == 1
    assert messages(svc, run_id) == [("owner", "coordinator", b"whole")]
