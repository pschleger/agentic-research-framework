"""The plugin's two hook scripts, run as the Claude Code runs them: a JSON
payload on standard input."""
import fcntl
import json
import os

import pytest

from arf import inbox

from helpers import run_hook

SESSION = "session-1"


def pre_tool_use(tool_input, **who):
    return {"session_id": SESSION, "hook_event_name": "PreToolUse",
            "tool_name": "mcp__plugin_arf_ledger__status", "tool_input": tool_input, **who}


def stamped(payload):
    """The `hookSpecificOutput` stamp.py answers with."""
    done = run_hook("stamp.py", payload)
    assert done.returncode == 0 and done.stderr == b""
    return json.loads(done.stdout)["hookSpecificOutput"]


def test_stamp_for_a_subagent():
    out = stamped(pre_tool_use({"attempt_id": "a1"}, agent_id="agent-w1", agent_type="arf:worker"))
    assert out["hookEventName"] == "PreToolUse"
    assert out["permissionDecision"] == "allow"
    assert out["updatedInput"]["_actor"] == {
        "session_id": SESSION, "agent_id": "agent-w1", "agent_type": "arf:worker"}


def test_stamp_for_the_main_session():
    out = stamped(pre_tool_use({}))
    assert out["updatedInput"]["_actor"] == {
        "session_id": SESSION, "agent_id": None, "agent_type": None}


def test_stamp_replaces_a_supplied_actor():
    forged = {"session_id": "x", "agent_id": None, "agent_type": None}
    out = stamped(pre_tool_use({"_actor": forged}, agent_id="agent-w1", agent_type="arf:worker"))
    assert out["updatedInput"]["_actor"]["agent_type"] == "arf:worker"


def test_stamp_keeps_the_other_arguments():
    arguments = {"attempt_id": "a1", "claim": "café – 7", "nested": {"k": [1, None]}}
    out = stamped(pre_tool_use(dict(arguments)))
    assert {k: v for k, v in out["updatedInput"].items() if k != "_actor"} == arguments


@pytest.mark.parametrize("raw", ["", "not json", "[]", '{"session_id": "s"}',
                                 '{"session_id": "s", "tool_input": 3}'])
def test_stamp_prints_nothing_for_a_payload_it_cannot_use(raw):
    done = run_hook("stamp.py", None, raw=raw)
    assert (done.returncode, done.stdout) == (0, b"")


# Whatever the process's locale decodes standard input as, a payload is UTF-8.
LATIN_1 = {"LC_ALL": "en_US.ISO8859-1", "LANG": "en_US.ISO8859-1",
           "PYTHONIOENCODING": "latin-1", "PYTHONUTF8": "0"}


def test_stamp_reads_utf8_whatever_the_locale():
    done = run_hook("stamp.py", pre_tool_use({"claim": "caf\u00e9 \u2013 7"}), **LATIN_1)
    out = json.loads(done.stdout)["hookSpecificOutput"]["updatedInput"]
    assert out["claim"] == "caf\u00e9 \u2013 7"


@pytest.mark.parametrize("raw", [json.dumps({"session_id": "s", "tool_input": {}})[:-1],
                                 json.dumps({"tool_input": {"a": 1}})])
def test_stamp_prints_nothing_without_a_session(raw):
    done = run_hook("stamp.py", None, raw=raw)
    assert (done.returncode, done.stdout) == (0, b"")


@pytest.fixture
def project(tmp_path):
    """A project with a record that an `arf-mcp` serves: the test holds the
    mark a running server holds."""
    (tmp_path / ".arf").mkdir()
    held = inbox.announce(tmp_path / ".arf")
    yield tmp_path
    os.close(held)


def inbox_lines(project):
    path = project / ".arf" / "inbox.jsonl"
    return [json.loads(line) for line in path.read_text().splitlines()]


def test_inbox_writes_nothing_without_a_record(tmp_path):
    done = run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                                 "prompt": "hello"}, tmp_path)
    assert (done.returncode, done.stdout) == (0, b"")
    assert list(tmp_path.iterdir()) == []


def test_inbox_writes_nothing_when_no_server_serves_the_project(tmp_path):
    """A session in the project that is not running the plugin's server, or
    whose server has ended, leaves no prompts behind."""
    (tmp_path / ".arf").mkdir()
    payload = {"session_id": SESSION, "hook_event_name": "UserPromptSubmit", "prompt": "hi"}
    done = run_hook("inbox.py", payload, tmp_path)
    assert (done.returncode, done.stdout) == (0, b"")
    held = inbox.announce(tmp_path / ".arf")
    os.close(held)  # the server ended
    run_hook("inbox.py", payload, tmp_path)
    assert not (tmp_path / ".arf" / "inbox.jsonl").exists()


def test_inbox_appends_while_the_service_holds_the_inbox(project):
    """The hook appends even when the service holds the inbox's lock for the
    whole of the hook's run."""
    path = project / ".arf" / "inbox.jsonl"
    with path.open("ab") as service:
        fcntl.flock(service.fileno(), fcntl.LOCK_EX)
        done = run_hook("inbox.py", {"session_id": SESSION,
                                     "hook_event_name": "UserPromptSubmit",
                                     "prompt": "hi"}, project)
    assert done.returncode == 0
    assert [r["prompt"] for r in inbox_lines(project)] == ["hi"]


def test_inbox_appends_a_prompt(project):
    prompt = "Try “small” numbers.\n" + "x" * 100_000
    done = run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                                 "prompt": prompt}, project)
    assert (done.returncode, done.stdout) == (0, b"")
    assert inbox_lines(project) == [{"kind": "prompt", "session_id": SESSION, "prompt": prompt}]
    assert (project / ".arf" / "inbox.jsonl").read_bytes().endswith(b"\n")


def test_inbox_leaves_out_what_the_owner_did_not_write(project):
    """Claude Code delivers a finished background agent's notification as a user turn;
    it is not the owner's message."""
    notice = ("<task-notification>\n<task-id>a1</task-id>\n<status>completed</status>\n"
              "<result>done</result>\n</task-notification>")
    for prompt in (notice, "\n  " + notice):
        done = run_hook("inbox.py", {"session_id": SESSION,
                                     "hook_event_name": "UserPromptSubmit",
                                     "prompt": prompt}, project)
        assert (done.returncode, done.stdout) == (0, b"")
    run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                          "prompt": "What does <task-notification> mean?"}, project)
    assert [r["prompt"] for r in inbox_lines(project)] == ["What does <task-notification> mean?"]


def test_inbox_reads_utf8_whatever_the_locale(project):
    prompt = "caf\u00e9 \u2013 7"
    run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                          "prompt": prompt}, project, **LATIN_1)
    assert [r["prompt"] for r in inbox_lines(project)] == [prompt]


def test_inbox_keeps_a_prompt_of_several_megabytes_whole(project):
    prompt = ("Zeile \u00fcber \u2013 " * 300_000) + "end"
    assert len(prompt) > 3_000_000
    done = run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                                 "prompt": prompt}, project)
    assert done.returncode == 0
    assert [r["prompt"] for r in inbox_lines(project)] == [prompt]


@pytest.mark.parametrize("payload", [
    {"session_id": SESSION, "hook_event_name": "Notification"},
    {"session_id": SESSION, "hook_event_name": "Stop"},
    {"session_id": SESSION, "hook_event_name": "SubagentStop", "agent_id": "a", "agent_type": "t"},
])
def test_inbox_writes_nothing_for_an_event_it_has_no_line_for(project, payload):
    done = run_hook("inbox.py", payload, project)
    assert (done.returncode, done.stdout) == (0, b"")
    assert not (project / ".arf" / "inbox.jsonl").exists()


def test_inbox_takes_the_project_from_the_payload_when_the_environment_has_none(project):
    done = run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                                 "prompt": "hi", "cwd": str(project)})
    assert done.returncode == 0
    assert [r["prompt"] for r in inbox_lines(project)] == ["hi"]


def test_inbox_appends_usage_for_a_subagent(project):
    run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "SubagentStop",
                          "agent_id": "agent-w1", "agent_type": "arf:worker",
                          "agent_transcript_path": "/t/agent-w1.jsonl",
                          "transcript_path": "/t/main.jsonl"}, project)
    assert inbox_lines(project) == [{"kind": "usage", "session_id": SESSION,
                                     "agent_id": "agent-w1", "agent_type": "arf:worker",
                                     "transcript": "/t/agent-w1.jsonl"}]


def test_inbox_appends_usage_for_the_main_session(project):
    run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "Stop",
                          "transcript_path": "/t/main.jsonl"}, project)
    assert inbox_lines(project) == [{"kind": "usage", "session_id": SESSION, "agent_id": None,
                                     "agent_type": None, "transcript": "/t/main.jsonl"}]


def test_inbox_appends_each_event_as_a_line_of_its_own(project):
    for prompt in ("one", "two"):
        run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                              "prompt": prompt}, project)
    assert [r["prompt"] for r in inbox_lines(project)] == ["one", "two"]


def test_inbox_never_fails(project, tmp_path):
    for raw in ("", "not json", "[]", '{"hook_event_name": "Stop"}'):
        done = run_hook("inbox.py", None, project, raw=raw)
        assert (done.returncode, done.stdout) == (0, b"")
    assert not (project / ".arf" / "inbox.jsonl").exists()
    locked = tmp_path / "locked"
    (locked / ".arf").mkdir(parents=True)
    (locked / ".arf").chmod(0o500)
    try:
        done = run_hook("inbox.py", {"session_id": SESSION, "hook_event_name": "UserPromptSubmit",
                                     "prompt": "hi"}, locked)
    finally:
        (locked / ".arf").chmod(0o700)
    assert (done.returncode, done.stdout) == (0, b"")
