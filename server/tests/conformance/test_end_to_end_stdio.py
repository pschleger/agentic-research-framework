"""Whole runs through the plugin's own pieces, with the test in the part of
Claude Code: every ledger call goes through `hooks/stamp.py` as the
PreToolUse hook runs it, and the input it answers with goes to a real
`arf-mcp` over stdio; the owner's prompts and the agents' stops go through
`hooks/inbox.py`. Each run is then reported, exported and replayed with
`arf-replay`."""
import hashlib
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

from arf.tools import TOOL_PREFIX

from helpers import (EVEN, EVEN_CHECKER, TOY_COMMAND, StdioServer, branch_definition,
                     needs_cyoda, path_without_cyoda, run_hook)

TRANSCRIPTS = Path(__file__).resolve().parents[1] / "fixtures" / "transcripts"
# The usage in the fixture transcripts, as the service reads it.
AGENT_TOKENS = {"input": 4, "cache_read": 110, "cache_creation": 5, "output": 10}
MAIN_TOKENS = {"input": 13, "cache_read": 600, "cache_creation": 1020, "output": 21}


class Session:
    """A Claude Code session in `project` with the arf plugin, served by
    `server`. `call` and `refused` are the main session's ledger calls, and
    `as_agent` gives a subagent's; `prompt`, `agent_stops` and `stops` are
    the hook events that reach the inbox."""

    def __init__(self, server, project, session_id):
        self.server, self.project, self.session_id = server, project, session_id

    def _payload(self, event, **fields):
        return {"session_id": self.session_id, "cwd": str(self.project),
                "transcript_path": str(self.project.parent / f"{self.session_id}.jsonl"),
                "hook_event_name": event, **fields}

    def send(self, tool, args, who):
        """Whether the server refuses the call, and its text: the call's
        arguments as stamp.py answers for them, as Claude Code sends them."""
        done = run_hook("stamp.py", self._payload(
            "PreToolUse", tool_name=TOOL_PREFIX + tool, tool_input=args, **who), self.project)
        assert done.returncode == 0 and done.stderr == b"", done.stderr
        out = json.loads(done.stdout)["hookSpecificOutput"]
        assert out["permissionDecision"] == "allow"
        return self.server.call_tool(tool, out["updatedInput"])

    def call(self, tool, **args):
        """The main session's call, its result decoded."""
        return _ok(*self.send(tool, args, {}))

    def refused(self, tool, **args):
        """The text of the refusal of the main session's call."""
        return _refusal(*self.send(tool, args, {}))

    def as_agent(self, agent_type, agent_id):
        return Agent(self, agent_type, agent_id)

    def _inbox(self, payload):
        done = run_hook("inbox.py", payload, self.project)
        assert (done.returncode, done.stdout, done.stderr) == (0, b"", b"")

    def prompt(self, text):
        """The owner sends `text` to the main session."""
        self._inbox(self._payload("UserPromptSubmit", prompt=text))

    def agent_stops(self, agent, transcript):
        self._inbox(self._payload("SubagentStop", agent_id=agent.agent_id,
                                  agent_type=agent.agent_type,
                                  agent_transcript_path=str(transcript)))

    def stops(self, transcript):
        """The main session's turn ends; `transcript` is its transcript."""
        self._inbox(self._payload("Stop", transcript_path=str(transcript)))


class Agent:
    """A subagent of a session, as the hook payloads name it."""

    def __init__(self, session, agent_type, agent_id):
        self.session, self.agent_type, self.agent_id = session, agent_type, agent_id

    def call(self, tool, **args):
        return _ok(*self.session.send(tool, args, self._who()))

    def refused(self, tool, **args):
        return _refusal(*self.session.send(tool, args, self._who()))

    def _who(self):
        return {"agent_id": self.agent_id, "agent_type": self.agent_type}


def _ok(error, text):
    assert not error, text
    return json.loads(text)


def _refusal(error, text):
    assert error, text
    return text


@pytest.fixture
def project(packs_root):
    return packs_root.parent


@pytest.fixture(params=["file", pytest.param("cyoda", marks=needs_cyoda)])
def store(request, tmp_path):
    """The environment that puts a new record on a store: a plain file, with
    no cyoda on PATH, or Cyoda."""
    if request.param == "file":
        return {"ARF_STORE": "file", "PATH": path_without_cyoda(tmp_path)}
    return {"ARF_STORE": "cyoda", "PATH": os.environ["PATH"]}


@pytest.fixture
def file_store(tmp_path):
    return {"ARF_STORE": "file", "PATH": path_without_cyoda(tmp_path)}


def starter(project, environment):
    servers = []

    def start(session_id="session-1"):
        """A new session in the project, with its own `arf-mcp`."""
        servers.append(StdioServer(project, environment["PATH"],
                                   ARF_STORE=environment["ARF_STORE"]))
        return Session(servers[-1], project, session_id)

    return start, servers


@pytest.fixture
def start(project, store):
    start, servers = starter(project, store)
    yield start
    for server in servers:
        server.__exit__()


@pytest.fixture
def start_on_file(project, file_store):
    start, servers = starter(project, file_store)
    yield start
    for server in servers:
        server.__exit__()


def transcript(tmp_path, agent_id, fixture="agent.jsonl"):
    """A transcript of the agent's own, copied from a fixture."""
    path = tmp_path / "transcripts" / f"{agent_id}.jsonl"
    path.parent.mkdir(exist_ok=True)
    shutil.copy(TRANSCRIPTS / fixture, path)
    return path


def section(text, heading):
    """The section of a report under `## heading`, up to the next one."""
    start = text.index(f"\n## {heading}\n")
    end = text.find("\n## ", start + 1)
    return text[start:end if end != -1 else len(text)]


def replayed(export, store):
    """`arf-replay`, the installed command, run on the export."""
    command = Path(sys.executable).with_name("arf-replay")
    return subprocess.run([str(command), str(export)], capture_output=True, text=True,
                          timeout=300, env={**os.environ, "PATH": store["PATH"]})


def assert_replays(export, store, checks):
    done = replayed(export, store)
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-1] == (
        f"{checks} reproduced, 0 different, 0 could not be run")
    return done.stdout


# The owner's decisions, as the coordinator puts them and records the answers.
START = {"question": "The toy pack asks for an integer at or above the floor and below the "
                     "number to beat, on two instances, i1 and i3. Shall I start a run on its "
                     "smoke tier, stopping for you at the moments worth a conversation?",
         "shown": "The pack's statement, its two smoke instances with their bounds, and the "
                  "three collaboration modes.",
         "answer": "Yes, start it, and check in with me when you have a result."}
FREEZE = {"question": "Two checker authors wrote a checker each from the target statement "
                      "alone. Both pass all five fixtures, and on every case I compared them "
                      "they agree. Shall I freeze the first author's draft as the run's "
                      "checker?",
          "shown": "Both drafts in full: Python, about thirty lines each, parsing the file as "
                   "one integer and comparing it with the floor and the number to beat. The "
                   "self-test of each (5 of 5 fixtures) and the comparison (no "
                   "disagreement).",
          "answer": "Freeze the first one; they are the same apart from a comment."}
ACCEPT = {"question": "Attempt two on i1 now holds 6, which the frozen checker accepts: it is "
                      "at least the floor 3 and below 10. It is lower than the 7 found first, "
                      "and lower is better. Shall I accept it as the run's result on i1?",
          "shown": "The claim, the candidate file holding 6, the check's verdict and output, "
                   "and the first attempt's 7 for comparison.",
          "answer": "Yes, accept the 6."}
END = {"question": "The run has a verified result on i1 and nothing on i3. Shall I end it "
                   "here, which fixes its score at 6 over one of the two instances?",
       "shown": "The best verified result on each instance, and the attempts still open.",
       "answer": "End it there; i3 can wait for another run."}


def frozen(session, project, target):
    """Two checker authors each write the toy pack's checker for `target`,
    the coordinator compares their drafts, and the owner freezes the first."""
    checker = (project / "packs" / "toy-pack" / "checker.py").read_text()
    drafts = []
    for n, agent_id in enumerate(("agent-ca1", "agent-ca2")):
        author = session.as_agent("arf:checker-author", agent_id)
        assert author.call("target_spec", target_id=target)["statement"]
        draft = author.call("submit_checker", target_id=target,
                            text=checker + "# an independent copy\n" * n, command=TOY_COMMAND)
        assert draft["self_test"]["failed"] == []
        drafts.append(draft["draft_id"])
    compared = session.call("compare_checkers", target_id=target)
    assert len(compared["drafts"]) == 2 and compared["disagreements"] == []
    session.call("freeze_checker", target_id=target, draft_id=drafts[0], decision=FREEZE)


def worked(session, worker, attempt, candidate, claim):
    """The worker claims the attempt and submits `candidate`, written to a
    file in a directory of its own in the project."""
    worker.call("my_brief", attempt_id=attempt)
    directory = Path("work") / attempt / worker.agent_id
    (session.project / directory).mkdir(parents=True, exist_ok=True)
    (session.project / directory / "candidate.txt").write_text(candidate)
    return worker.call("submit_candidate", attempt_id=attempt,
                       path=str(directory / "candidate.txt"), claim=claim,
                       replay_command="cat candidate.txt")


def test_toy_run_end_to_end(start, store, project, tmp_path):
    session = start()
    status = session.call("status")
    assert (status["store"], status["store_if_started"]) == (None, store["ARF_STORE"])
    assert not (project / ".arf").exists()
    run = session.call("start_run", pack="toy-pack", tier="smoke", mode="checkpoint",
                       decision=START)
    run_id = run["run_id"]
    assert run["checker_frozen"] is False
    frozen(session, project, run["target_id"])

    first = session.call("open_attempt", run_id=run_id, instance="i1",
                         route="upward from the floor",
                         brief="Try the smallest integers at or above the floor.")
    w1 = session.as_agent("arf:worker", "agent-w1")
    worked(session, w1, first, "7", "7 is at least the floor 3 and below 10.")
    session.agent_stops(w1, transcript(tmp_path, "agent-w1"))
    # A worker's stamp does not reach the coordinator's tools, and an owner
    # tool needs the owner's decision.
    assert w1.refused("request_check", attempt_id=first) == (
        "request_check is not a tool for role 'worker'")
    assert session.refused("accept_result", attempt_id=first).startswith(
        "accept_result is the owner's to decide: ask the owner first")
    assert session.call("request_check", attempt_id=first)["state"] == "verified"

    prompt = "Seven passes; see whether something below seven passes on i1 as well."
    session.prompt(prompt)
    second = session.call("open_attempt", run_id=run_id, instance="i1", route="a second guess",
                          brief="Try twelve, then whatever the check suggests.")
    w2 = session.as_agent("arf:worker", "agent-w2")
    worked(session, w2, second, "12", "12 is at least the floor 3.")
    session.agent_stops(w2, transcript(tmp_path, "agent-w2"))
    check = session.call("request_check", attempt_id=second)
    assert (check["verdict"], check["state"]) == ("unmet", "open")
    w3 = session.as_agent("arf:worker", "agent-w3")  # revises the released attempt
    assert worked(session, w3, second, "6", "6 is at least 3 and below 10.")["revision"] == 2
    session.agent_stops(w3, transcript(tmp_path, "agent-w3"))
    assert session.call("request_check", attempt_id=second)["state"] == "verified"
    assert session.call("accept_result", attempt_id=second, decision=ACCEPT)["state"] == (
        "accepted")
    session.stops(transcript(tmp_path, "main", "main.jsonl"))

    usage = session.call("usage", run_id=run_id)
    assert usage["tokens"] == {"worker": {k: 3 * n for k, n in AGENT_TOKENS.items()},
                               "coordinator": MAIN_TOKENS}
    ended = session.call("end_run", run_id=run_id, decision=END)
    assert (ended["final_score"], ended["covered"], ended["instances"]) == (6, 1, 2)
    assert session.call("status")["store"] == store["ARF_STORE"]
    export = Path(session.call("export", run_id=run_id)["path"])
    report = Path(session.call("report", run_id=run_id)["path"]).read_text(encoding="utf-8")
    decisions = session.call("query", kind="Decision", fields=["action", "question", "answer"],
                             filters={"run_id": run_id})
    (message,) = session.call("query", kind="Message", fields=["content_sha256"],
                              filters={"run_id": run_id, "sender": "owner"})
    assert session.server.stop() == 0

    assert [d["action"] for d in decisions] == ["start_run", "freeze_checker", "accept_result",
                                                "end_run"]
    assert message["content_sha256"] == hashlib.sha256(prompt.encode()).hexdigest()
    assert ("The owner ended the run" in report.split("\n\n")[1]
            and "That fixed its score at 6, from verified results on 1 of the 2 instances in "
                "the tier." in report.split("\n\n")[1])
    owner = section(report, "The owner's decisions")
    for decision in decisions:
        assert f"> {decision['question']}" in owner and f"> {decision['answer']}" in owner
    assert f"> {FREEZE['shown']}" in owner
    assert prompt in owner[owner.index("### Messages from the owner"):]
    routes = section(report, "Routes tried")
    # The owner's message is told where it came: after the first attempt's check.
    assert (routes.index(f"### Attempt {first}:") < routes.index(prompt)
            < routes.index(f"### Attempt {second}:"))
    assert "| workers | 12 |" in section(report, "Usage by role")

    replay = assert_replays(export, store, 3)
    shutil.rmtree(project / ".arf")
    assert assert_replays(export, store, 3) == replay


ROOT_CAUSE = "The candidate is the integer the trace names, so the claim fails on it."


def test_review_run_end_to_end(start, store, project):
    session = start()
    run = session.call("start_run", pack="toy-pack", tier="review", mode="autonomous",
                       decision=START)
    run_id = run["run_id"]
    frozen(session, project, run["target_id"])
    checks = ["the assumptions", "the arithmetic"]
    r1 = session.as_agent("arf:referee", "agent-r1")
    r2 = session.as_agent("arf:referee", "agent-r2")

    flawed = session.call("open_attempt", run_id=run_id, instance="r1", route="seven",
                          brief="Try seven.")
    worked(session, session.as_agent("arf:worker", "agent-w1"), flawed, "7", "7 holds.")
    session.call("assign_review", attempt_id=flawed, checks=checks)
    assert session.call("request_check", attempt_id=flawed)["state"] == "in_review"
    first = r1.call("my_assignment", attempt_id=flawed)
    r1.call("submit_review", attempt_id=flawed, result="pass",
            text="The assumptions hold: the claim uses only the stated bounds.")
    second = r2.call("my_assignment", attempt_id=flawed)
    # Each referee sees the candidate and its own check, never a peer's verdict.
    assert {first["assigned_check"], second["assigned_check"]} == set(checks)
    assert set(second) == {"attempt_id", "revision", "candidate_sha256", "assigned_check",
                           "claim", "instance", "params"}
    assert "a referee queries only" in r2.refused("query", kind="Review", fields=["result"])
    defect = r2.call("file_defect", attempt_id=flawed, root_cause=ROOT_CAUSE, text="7")
    assert defect["reproduced"] is True
    r2.call("submit_review", attempt_id=flawed, result="fail")
    assert session.call("close_attempt", attempt_id=flawed, to="refuted",
                        evidence={}) == "refuted"

    sound = session.call("open_attempt", run_id=run_id, instance="r1", route="six",
                         brief="Try six.")
    worked(session, session.as_agent("arf:worker", "agent-w2"), sound, "6", "6 holds.")
    session.call("assign_review", attempt_id=sound, checks=checks)
    for referee in (r1, r2):
        referee.call("my_assignment", attempt_id=sound)
        referee.call("submit_review", attempt_id=sound, result="pass")
    assert session.call("request_check", attempt_id=sound)["state"] == "verified"
    session.call("accept_result", attempt_id=sound, decision={
        "question": "Two referees passed the 6 on r1, each on its own check, and the frozen "
                    "checker accepts it; the 7 tried first was refuted by a reproduced defect. "
                    "Shall I accept the 6?",
        "shown": "The claim, the candidate, both reviews and the check's output.",
        "answer": "Accept it."})
    report = Path(session.call("report", run_id=run_id)["path"]).read_text(encoding="utf-8")
    assert session.server.stop() == 0

    failed = section(report, "What did not work")
    assert f"Attempt {flawed}" in failed and "refuted" in failed
    assert f"> {ROOT_CAUSE}" in failed and f"defect {defect['defect_id']}" in failed
    assert_replays(project / "runs" / run_id / "export", store, 2)


FREEZE_BRANCH = {"question": "Two new checker authors wrote the branch's checker from its "
                             "definition alone. Both pass its three fixtures, the odd one "
                             "failing as it must, and they agree everywhere I compared them. "
                             "Shall I freeze the first?",
                 "shown": "Both drafts in full, their self-tests (3 of 3) and the comparison.",
                 "answer": "Yes, freeze the first."}
ACCEPT_BRANCH = {"question": "On the branch, the candidate 8 is even and below ten, and the "
                             "branch's frozen checker accepts it. Shall I accept it as the "
                             "branch's result?",
                 "shown": "The claim, the candidate file holding 8 and the check's output.",
                 "answer": "Accept it."}
END_BRANCH = {"question": "The run's score would be 7, from i1 alone, with the branch's 8 "
                          "reported beside it. Shall I end the run?",
              "shown": "The best verified result on each instance and on the branch.",
              "answer": "Yes, end it."}
BRANCH_REASON = "If an even integer is easy to find, parity may narrow the search."
APPROVE = {"question": "I would like to open a side question: is there an even integer below "
                       "ten? It is a special case of the run's target, with its own checker "
                       "and three fixtures, one of which must fail. Its results are reported "
                       "beside the run's score, not in it. Shall I approve it?",
           "shown": "The branch's statement, its claim format, its checker command and exit "
                    "codes, and its three fixtures.",
           "answer": "Approve it."}


def test_branch_end_to_end(start, store, project):
    session = start()
    run = session.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                       decision=START)
    run_id = run["run_id"]
    frozen(session, project, run["target_id"])
    scoring = session.call("open_attempt", run_id=run_id, instance="i1", route="seven",
                           brief="Try seven.")
    worked(session, session.as_agent("arf:worker", "agent-w1"), scoring, "7", "7 holds.")
    assert session.call("request_check", attempt_id=scoring)["state"] == "verified"

    definition = Path("runs") / run_id / "branches" / "even"
    branch_definition(project / definition)
    branch = session.call("open_branch_target", run_id=run_id, statement=EVEN,
                          relation="special_case", reason=BRANCH_REASON,
                          definition=str(definition))
    drafts = []
    for n, agent_id in enumerate(("agent-ca3", "agent-ca4")):
        author = session.as_agent("arf:checker-author", agent_id)
        assert author.call("target_spec", target_id=branch)["statement"] == EVEN
        drafts.append(author.call("submit_checker", target_id=branch,
                                  text=(EVEN_CHECKER + b"# a copy\n" * n).decode(),
                                  command=TOY_COMMAND)["draft_id"])
    assert session.call("compare_checkers", target_id=branch)["disagreements"] == []
    session.call("freeze_checker", target_id=branch, draft_id=drafts[0],
                 decision=FREEZE_BRANCH)
    session.call("approve_branch", target_id=branch, decision=APPROVE)
    even = session.call("open_attempt", run_id=run_id, instance="i1", route="eight",
                        brief="Try eight.", target_id=branch)
    worked(session, session.as_agent("arf:worker", "agent-w2"), even, "8", "8 is even.")
    assert session.call("request_check", attempt_id=even)["state"] == "verified"
    session.call("accept_result", attempt_id=even, decision=ACCEPT_BRANCH)
    ended = session.call("end_run", run_id=run_id, decision=END_BRANCH)
    report = Path(session.call("report", run_id=run_id)["path"]).read_text(encoding="utf-8")
    assert session.server.stop() == 0

    assert ended["final_score"] == 7  # the branch's 8 is beside the score, not in it
    assert "That fixed its score at 7" in report.split("\n\n")[1]
    branches = section(report, "Branch targets")
    assert f"### Branch target even ({branch})" in branches
    assert f"> {BRANCH_REASON}" in branches and f"attempt {even}" in branches
    assert "score 8" in branches
    verified = section(report, "What was verified")
    assert "The run's score is 7" in verified and f"attempt {even}" in verified
    replay = assert_replays(project / "runs" / run_id / "export", store, 2)
    assert f"branch target even ({branch}): accepted (score 8)" in replay


ACCEPT_SEVEN = {"question": "The candidate 7 on i1 is at least the floor 3 and below 10, and "
                            "the frozen checker accepts it. Shall I accept it?",
                "shown": "The claim, the candidate file holding 7 and the check's output.",
                "answer": "Yes."}
END_SEVEN = {"question": "Shall I end the run with its score at 7, from i1 alone?",
             "shown": "The best verified result on each instance.",
             "answer": "Yes, end it."}


@pytest.mark.parametrize("ending", ["stop", "kill"])
def test_run_continues_in_a_new_session(start_on_file, project, ending):
    first = start_on_file("session-1")
    run = first.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                     decision=START)
    run_id = run["run_id"]
    frozen(first, project, run["target_id"])
    if ending == "stop":
        assert first.server.stop() == 0
    else:
        first.server.kill()

    later = start_on_file("session-2")
    # The owner's messages are recorded from the moment the session resumes
    # the run; what they wrote before is not part of it.
    before = "Fix the typo in the README first."
    later.prompt(before)
    status = later.call("status")
    assert status["attached_run"] is None
    assert status["last_run"]["id"] == run_id
    assert [r["id"] for r in status["open_runs"]] == [run_id]
    assert later.call("run_state", run_id=run_id)["state"] == "open"
    after = "Carry on with the run on i1."
    later.prompt(after)
    attempt = later.call("open_attempt", run_id=run_id, instance="i1", route="seven",
                         brief="Try seven.")
    worked(later, later.as_agent("arf:worker", "agent-w1"), attempt, "7", "7 holds.")
    assert later.call("request_check", attempt_id=attempt)["state"] == "verified"
    later.call("accept_result", attempt_id=attempt, decision=ACCEPT_SEVEN)
    assert later.call("end_run", run_id=run_id, decision=END_SEVEN)["final_score"] == 7
    messages = later.call("query", kind="Message", fields=["content_sha256"],
                          filters={"run_id": run_id, "sender": "owner"})
    assert later.server.stop() == 0
    assert [m["content_sha256"] for m in messages] == [hashlib.sha256(after.encode()).hexdigest()]


def owner_messages(session, run_id):
    return [m["content_sha256"] for m in session.call(
        "query", kind="Message", fields=["content_sha256"],
        filters={"run_id": run_id, "sender": "owner"})]


@pytest.mark.parametrize("ending", ["stop", "kill"])
def test_a_new_server_records_the_run_it_is_called_on(start_on_file, project, tmp_path,
                                                      ending):
    """After the ledger server restarts mid-run, the coordinator carries on
    from its context without asking for run_state. The owner's prompt and
    the worker's usage are recorded for the run its calls name."""
    first = start_on_file("session-1")
    run = first.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                     decision=START)
    run_id = run["run_id"]
    frozen(first, project, run["target_id"])
    if ending == "stop":
        assert first.server.stop() == 0
    else:
        first.server.kill()

    later = start_on_file("session-2")
    prompt = "Carry on with i1; seven looks worth a try."
    later.prompt(prompt)
    attempt = later.call("open_attempt", run_id=run_id, instance="i1", route="seven",
                         brief="Try seven.")
    worker = later.as_agent("arf:worker", "agent-w1")
    worked(later, worker, attempt, "7", "7 holds.")
    later.agent_stops(worker, transcript(tmp_path, "agent-w1"))
    assert later.call("request_check", attempt_id=attempt)["state"] == "verified"
    assert later.call("status")["attached_run"]["id"] == run_id
    assert owner_messages(later, run_id) == [hashlib.sha256(prompt.encode()).hexdigest()]
    assert later.call("usage", run_id=run_id)["tokens"] == {"worker": AGENT_TOKENS}
    # Everything in the inbox has been read, so the inbox is empty.
    assert (project / ".arf" / "inbox.jsonl").read_bytes() == b""
    assert later.server.stop() == 0


def test_a_session_that_only_asks_for_status_records_nothing(start_on_file, project):
    first = start_on_file("session-1")
    run_id = first.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                        decision=START)["run_id"]
    assert first.server.stop() == 0
    aside = "What else is in this project?"
    looking = start_on_file("session-2")
    looking.prompt(aside)
    assert looking.call("status")["attached_run"] is None
    assert looking.server.stop() == 0
    later = start_on_file("session-3")
    assert later.call("run_state", run_id=run_id)["state"] == "open"
    assert owner_messages(later, run_id) == []
    assert later.server.stop() == 0


def test_prompts_before_a_new_run_are_not_part_of_it(start_on_file, project):
    """In a project that already has a record, what the owner wrote before
    starting a run belongs to no run; what they write after it does."""
    first = start_on_file("session-1")
    earlier = first.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                         decision=START)["run_id"]
    assert first.server.stop() == 0
    later = start_on_file("session-2")
    unrelated = "Fix the typo in the README."
    later.prompt(unrelated)
    later.call("status")
    run_id = later.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous",
                        decision=START)["run_id"]
    after = "Start with i1."
    later.prompt(after)
    assert owner_messages(later, run_id) == [hashlib.sha256(after.encode()).hexdigest()]
    assert owner_messages(later, earlier) == []
    assert later.server.stop() == 0


def inbox_size(project):
    path = project / ".arf" / "inbox.jsonl"
    return path.stat().st_size if path.exists() else 0


def test_the_last_server_to_leave_empties_the_inbox(start_on_file, project, tmp_path):
    """Sessions that never call the ledger leave nothing in the inbox once
    their servers have ended, and a server still running keeps its
    session's lines."""
    first = start_on_file("session-1")
    first.call("start_run", pack="toy-pack", tier="smoke", mode="autonomous", decision=START)
    assert first.server.stop() == 0
    main = transcript(tmp_path, "main", "main.jsonl")
    for n in range(3):
        idle = start_on_file(f"session-idle-{n}")
        idle.prompt("Fix the typo in the README.")
        idle.stops(main)
        assert inbox_size(project) > 0
        assert idle.server.stop() == 0
        assert inbox_size(project) == 0
    one, other = start_on_file("session-a"), start_on_file("session-b")
    one.prompt("one")
    other.prompt("other")
    assert one.server.stop() == 0
    assert inbox_size(project) > 0
    other.server.kill()  # an abrupt end is cleaned up by the next to leave
    last = start_on_file("session-c")
    assert last.server.stop() == 0
    assert inbox_size(project) == 0


def tree(directory):
    """Every path under `directory`, with the bytes of each file."""
    return {str(p.relative_to(directory)): p.read_bytes() if p.is_file() else None
            for p in sorted(directory.rglob("*"))}


def test_a_session_that_never_calls_the_ledger_leaves_no_trace(project, file_store):
    before = tree(project)
    server = StdioServer(project, file_store["PATH"], ARF_STORE="file")
    with server:
        tools = server.request("tools/list", {})["tools"]
        assert {t["name"] for t in tools} >= {"status", "start_run"}
        session = Session(server, project, "session-1")
        session.prompt("Fix the typo in the README.")
        session.stops(TRANSCRIPTS / "main.jsonl")
        assert server.stop() == 0
    assert tree(project) == before
