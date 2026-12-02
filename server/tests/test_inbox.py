"""The inbox: the owner's messages and agents' usage, handed over by the
plugin's hooks and recorded for the run their session is attached to."""
import fcntl
import json
import os
import shutil
from pathlib import Path

import pytest

from arf import inbox
from arf.ledger import Actor
from arf.project import Project

from helpers import COORD, OWNER, SESSION, append_to_inbox, decided, path_without_cyoda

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
    return svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())["run_id"]


def attached(run_id):
    """This session attached to `run_id`."""
    return {SESSION: run_id}


def prompt(text, session_id=SESSION):
    return {"kind": "prompt", "session_id": session_id, "prompt": text}


def usage_record(transcript, agent_id="agent-a1", agent_type="arf:worker",
                 session_id=SESSION):
    return {"kind": "usage", "session_id": session_id, "agent_id": agent_id,
            "agent_type": agent_type, "transcript": str(transcript)}


def messages(svc, run_id):
    return [(m["sender"], m["recipient"], svc.ledger.get_artifact(m["content_sha256"]))
            for m in svc.ledger.query("Message", run_id=run_id)]


def copied(tmp_path, name):
    transcript = tmp_path / name
    shutil.copy(TRANSCRIPTS / name, transcript)
    return transcript


def test_prompt_is_logged_for_the_attached_run(project, run_id):
    svc = project.open()
    append_to_inbox(project.root, prompt("Try the small cells first.\nThen"))
    assert inbox.drain(project, svc, attached(run_id)) == 1
    assert messages(svc, run_id) == [("owner", "coordinator",
                                      "Try the small cells first.\nThen".encode())]
    assert inbox.drain(project, svc, attached(run_id)) == 0
    assert len(messages(svc, run_id)) == 1


def test_records_with_no_attached_run_are_consumed_not_logged(project, run_id, tmp_path):
    svc = project.open()
    append_to_inbox(project.root, prompt("hello"))
    append_to_inbox(project.root, usage_record(copied(tmp_path, "main.jsonl"), None, None))
    assert inbox.drain(project, svc, {}) == 0
    assert inbox.drain(project, svc, attached(run_id)) == 0
    assert svc.ledger.query("Message") == [] and svc.ledger.query("Usage") == []


def test_records_of_another_session_are_consumed_not_logged(project, run_id, tmp_path):
    """A later session, or another window, in the same project leaves its
    prompts and usage out of this session's run."""
    svc = project.open()
    append_to_inbox(project.root, prompt("unrelated work", session_id="session-2"))
    append_to_inbox(project.root, usage_record(copied(tmp_path, "main.jsonl"), None, None,
                                            session_id="session-2"))
    append_to_inbox(project.root, {"kind": "prompt", "prompt": "no session"})
    append_to_inbox(project.root, prompt("this session's"))
    assert inbox.drain(project, svc, attached(run_id)) == 1
    assert messages(svc, run_id) == [("owner", "coordinator", b"this session's")]
    assert svc.ledger.query("Usage") == []


def test_an_ended_run_keeps_only_its_last_turns_usage(project, run_id, tmp_path):
    svc = project.open()
    main = copied(tmp_path, "main.jsonl")
    append_to_inbox(project.root, usage_record(main, None, None))
    assert inbox.drain(project, svc, attached(run_id)) == 1
    svc.end_run(OWNER, run_id, decided("end the run"))
    with main.open("a") as f:
        f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T10:09:00Z",
                            "message": {"id": "m9", "usage": {"output_tokens": 3}}}) + "\n")
    append_to_inbox(project.root, usage_record(main, None, None))
    append_to_inbox(project.root, usage_record(copied(tmp_path, "agent.jsonl")))
    append_to_inbox(project.root, prompt("thanks"))
    assert inbox.drain(project, svc, attached(run_id)) == 1
    assert messages(svc, run_id) == []
    first, last = svc.ledger.query("Usage", run_id=run_id)
    assert last["transcript"] == str(main) and last["message_ids"] == ["m9"]


def test_usage_is_counted_once_across_drains(project, run_id, tmp_path):
    svc = project.open()
    attempt = svc.open_attempt(COORD, run_id, "i1", "direct", "Try small numbers.")
    svc.my_brief(Actor("agent-a1", "worker"), attempt)
    transcript = copied(tmp_path, "agent.jsonl")
    append_to_inbox(project.root, usage_record(transcript))
    append_to_inbox(project.root, usage_record(transcript))
    assert inbox.drain(project, svc, attached(run_id)) == 2
    (usage,) = svc.ledger.query("Usage")
    assert (usage["agent_id"], usage["role"], usage["attempt_id"]) == (
        "agent-a1", "worker", attempt)
    assert usage["tokens"] == {"input": 4, "cache_read": 110, "cache_creation": 5, "output": 10}

    # A new process counts nothing again, and records what the transcript gained.
    project.close()
    again = Project(project.root)
    try:
        svc = again.open()
        append_to_inbox(project.root, usage_record(transcript))
        with transcript.open("a") as f:
            f.write(json.dumps({"type": "assistant", "timestamp": "2026-01-01T10:02:00Z",
                                "message": {"id": "n3", "usage": {"input_tokens": 2,
                                                                  "output_tokens": 3}}}) + "\n")
        append_to_inbox(project.root, usage_record(transcript))
        assert inbox.drain(again, svc, attached(run_id)) == 2
        first, second = svc.ledger.query("Usage")
        assert first == usage
        assert second["tokens"] == {"input": 2, "cache_read": 0, "cache_creation": 0,
                                    "output": 3}
        assert second["message_ids"] == ["n3"]
    finally:
        again.close()


def test_usage_of_the_main_session_and_of_other_agents(project, run_id, tmp_path):
    svc = project.open()
    append_to_inbox(project.root, usage_record(copied(tmp_path, "main.jsonl"), None, None))
    append_to_inbox(project.root, usage_record(TRANSCRIPTS / "agent.jsonl", "x1", "general"))
    assert inbox.drain(project, svc, attached(run_id)) == 2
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
        f.write(f'{{"kind": "prompt", "session_id": "{SESSION}", "prompt": 7}}\n'.encode())
        f.write(f'{{"kind": "usage", "session_id": "{SESSION}", "agent_id": 1, '
                f'"agent_type": null, "transcript": "t"}}\n'.encode())
    append_to_inbox(project.root, usage_record(tmp_path / "missing.jsonl"))
    append_to_inbox(project.root, prompt("still read"))
    assert inbox.drain(project, svc, attached(run_id)) == 1
    assert messages(svc, run_id) == [("owner", "coordinator", b"still read")]
    assert svc.ledger.query("Usage") == []
    assert inbox.drain(project, svc, attached(run_id)) == 0


def test_a_line_still_being_written_waits(project, run_id):
    svc = project.open()
    path = project.root / ".arf" / "inbox.jsonl"
    line = json.dumps(prompt("whole")).encode()
    path.write_bytes(line[:10])
    assert inbox.drain(project, svc, attached(run_id)) == 0
    with path.open("ab") as f:
        f.write(line[10:] + b"\n")
    assert inbox.drain(project, svc, attached(run_id)) == 1
    assert messages(svc, run_id) == [("owner", "coordinator", b"whole")]


def test_a_store_failure_leaves_the_line_for_the_next_drain(project, run_id, monkeypatch):
    svc = project.open()
    append_to_inbox(project.root, prompt("first"))
    append_to_inbox(project.root, prompt("second"))
    log_message = svc.log_message

    def full_disk(*args):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(svc, "log_message", full_disk)
    assert inbox.drain(project, svc, attached(run_id)) == 0
    monkeypatch.setattr(svc, "log_message", log_message)
    assert inbox.drain(project, svc, attached(run_id)) == 2
    assert [m[2] for m in messages(svc, run_id)] == [b"first", b"second"]


def test_the_calling_sessions_lines_wait_until_it_is_attached(project, run_id, tmp_path):
    """A session that has not yet named a run keeps its lines in the inbox,
    and they are recorded once it is attached; other sessions' lines are
    passed over meanwhile."""
    svc = project.open()
    append_to_inbox(project.root, prompt("unrelated work", session_id="session-2"))
    append_to_inbox(project.root, prompt("Carry on with the run."))
    append_to_inbox(project.root, usage_record(copied(tmp_path, "main.jsonl"), None, None))
    assert inbox.drain(project, svc, {}, caller=SESSION) == 0
    assert inbox.drain(project, svc, {}, caller=SESSION) == 0
    assert svc.ledger.query("Message") == [] and svc.ledger.query("Usage") == []
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 2
    assert messages(svc, run_id) == [("owner", "coordinator", b"Carry on with the run.")]
    (usage,) = svc.ledger.query("Usage")
    assert usage["run_id"] == run_id


def test_lines_of_a_session_that_never_attached_are_passed_over_at_the_end(project, run_id):
    svc = project.open()
    append_to_inbox(project.root, prompt("What is in this project?"))
    assert inbox.drain(project, svc, {}, caller=SESSION) == 0
    assert inbox.drain(project, svc, {}) == 0  # as the server ends
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 0
    assert svc.ledger.query("Message") == []


def inbox_bytes(project):
    return (project.root / ".arf" / "inbox.jsonl").read_bytes()


def test_a_drained_inbox_is_emptied(project, run_id):
    svc = project.open()
    append_to_inbox(project.root, prompt("first"))
    append_to_inbox(project.root, prompt("unrelated", session_id="session-2"))
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 1
    assert inbox_bytes(project) == b""
    append_to_inbox(project.root, prompt("second"))
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 1
    assert inbox_bytes(project) == b""
    assert [m[2] for m in messages(svc, run_id)] == [b"first", b"second"]


def test_an_inbox_with_waiting_lines_is_not_emptied(project, run_id):
    svc = project.open()
    append_to_inbox(project.root, prompt("waits"))
    assert inbox.drain(project, svc, {}, caller=SESSION) == 0
    assert inbox_bytes(project) != b""
    path = project.root / ".arf" / "inbox.jsonl"
    with path.open("ab") as f:
        f.write(json.dumps(prompt("being written"))[:10].encode())
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 1
    assert inbox_bytes(project).endswith(json.dumps(prompt("being written"))[:10].encode())


def test_the_inbox_is_not_emptied_while_a_hook_appends(project, run_id):
    """A hook holds the inbox's lock while it appends; the service then
    leaves the inbox as it is and empties it on a later drain."""
    svc = project.open()
    append_to_inbox(project.root, prompt("first"))
    path = project.root / ".arf" / "inbox.jsonl"
    with path.open("ab") as hook:
        fcntl.flock(hook.fileno(), fcntl.LOCK_EX)
        assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 1
        assert inbox_bytes(project) != b""
    assert inbox.drain(project, svc, attached(run_id), caller=SESSION) == 0
    assert inbox_bytes(project) == b""
    assert [m[2] for m in messages(svc, run_id)] == [b"first"]


def test_a_filesystem_without_locks_leaves_the_project_unmarked(tmp_path, monkeypatch):
    (tmp_path / ".arf").mkdir()
    open_fds = len(os.listdir("/dev/fd"))

    def no_locks(fd, operation):
        raise OSError(45, "Operation not supported")
    monkeypatch.setattr(fcntl, "flock", no_locks)
    assert inbox.announce(tmp_path / ".arf") is None
    assert len(os.listdir("/dev/fd")) == open_fds


def test_served_tells_whether_a_session_holds_the_project(tmp_path):
    arf = tmp_path / ".arf"
    arf.mkdir()
    assert inbox.served(arf) is False and not (arf / "live").exists()
    fd = inbox.announce(arf)
    assert inbox.served(arf) is True
    inbox.leave(arf, fd)
    assert inbox.served(arf) is False


def test_served_takes_no_lock_of_its_own_and_is_false_without_a_project(tmp_path):
    assert inbox.served(tmp_path / ".arf") is False
    arf = tmp_path / ".arf"
    arf.mkdir()
    (arf / "live").touch()
    assert inbox.served(arf) is False
    assert inbox.served(arf) is False  # asking twice leaves nothing held
    fd = inbox.announce(arf)  # a shared lock is still possible
    assert fd is not None
    inbox.leave(arf, fd)
