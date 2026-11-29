"""Whole runs on the toy pack over the wire: a real `arf-server` started by the
launcher, with the stand-in session making every hook report and tool call,
for the main session and for each subagent, on each ledger store. Each run is
then exported with `arf export` and replayed into a fresh file ledger, which
must hold what the server's `query` tool shows, and what its store holds, for
every kind."""
import json
from pathlib import Path

import pytest

from arf import config
from arf.ledger import FileLedger
from arf.ledger.interface import KINDS

from helpers import TOY, TOY_COMMAND, needs_cyoda
from test_process_gate import AUTHOR_1, AUTHOR_2, FIXTURES, TOY_CHECKER, new_ledger, start

W1 = ("agent-w1", "arf:worker")
W2 = ("agent-w2", "arf:worker")
W3 = ("agent-w3", "arf:worker")
R1 = ("agent-r1", "arf:referee")
R2 = ("agent-r2", "arf:referee")
TRANSCRIPTS = FIXTURES / "transcripts"


@pytest.fixture(params=["file", pytest.param("cyoda", marks=needs_cyoda)])
def own_ledger(request):
    """A server of the case's own on each store; the `cyoda` case is (C)."""
    with new_ledger(request.param) as found:
        yield found


def author_and_freeze(session, run):
    target = run["target_id"]
    assert session.call("target_spec", {"target_id": target}, AUTHOR_1)["statement"]
    a = session.call("submit_checker", {"target_id": target, "command": TOY_COMMAND,
                                        "text": TOY_CHECKER.decode()}, AUTHOR_1)
    b = session.call("submit_checker", {"target_id": target, "command": TOY_COMMAND,
                                        "text": TOY_CHECKER.decode() + "# an independent copy\n"},
                     AUTHOR_2)
    assert a["self_test"]["failed"] == b["self_test"]["failed"] == []
    report = session.call("compare_checkers", {"target_id": target})
    assert len(report["drafts"]) == 2 and report["disagreements"] == []
    session.call("freeze_checker", {"target_id": target, "draft_id": a["draft_id"]})


def work(session, run, instance, worker, text):
    attempt = session.call("open_attempt", {"run_id": run["run_id"], "instance": instance,
                                            "route": f"route of {worker[0]}", "brief": "brief"})
    session.call("my_brief", {"attempt_id": attempt}, worker)
    session.call("self_check", {"attempt_id": attempt, "text": text}, worker)
    session.call("submit_candidate", {"attempt_id": attempt, "text": text,
                                      "claim": "the integer in the file",
                                      "replay_command": "cat candidate"}, worker)
    return attempt


def assert_replays(ledger, session, run, tmp_path) -> FileLedger:
    """Export the run with `arf export`, replay it into a fresh ledger and
    compare that with the server, kind by kind; return the fresh ledger."""
    assert ledger.control("status")["store"] == config.load(ledger.data_dir).store
    exported = ledger.arf("export", run["run_id"])
    assert exported.returncode == 0, exported.stderr
    path = Path(exported.stdout.strip().removeprefix("exported the event log to "))
    events = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]
    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(events)
    assert fresh.export() == events
    for kind in KINDS:
        rows = fresh.query(kind)
        fields = sorted({name for row in rows for name in row} - {"id"})
        expected = [{"id": row["id"], **{f: row.get(f) for f in fields}} for row in rows]
        shown = session.call("query", {"kind": kind, "fields": fields})
        assert shown == json.loads(json.dumps(expected)), kind
    stored = ledger.stored()  # the server's own store
    assert stored.export() == events
    for kind in KINDS:
        assert fresh.query(kind) == stored.query(kind), kind
    return fresh


def test_toy_run_over_http_replays(own_ledger, tmp_path):
    with own_ledger.session() as session:
        run = session.call("start_run", {"pack": TOY, "tier": "smoke", "mode": "checkpoint",
                                         "budget": {"tokens": 1000}})
        assert run["checker_frozen"] is False
        assert session.send("hook", payload={"hook_event_name": "UserPromptSubmit",
                                             "prompt": "Find a small integer."})["status"] == 200
        author_and_freeze(session, run)

        first = work(session, run, "i1", W1, "7")
        assert session.call("request_check", {"attempt_id": first})["state"] == "verified"

        second = work(session, run, "i1", W2, "12")
        assert session.call("request_check", {"attempt_id": second})["verdict"] == "unmet"
        session.call("my_brief", {"attempt_id": second}, W3)  # a second worker revises
        assert session.call("submit_candidate", {"attempt_id": second, "text": "6",
                                                 "claim": "revised",
                                                 "replay_command": "cat candidate"},
                            W3)["revision"] == 2
        assert session.call("request_check", {"attempt_id": second})["state"] == "verified"

        session.call("set_mode", {"run_id": run["run_id"], "mode": "autonomous"})
        for attempt in (first, second):
            assert session.call("accept_result", {"attempt_id": attempt}) == "accepted"
        assert session.send("hook", payload={
            "hook_event_name": "SubagentStop", "agent_id": W1[0], "agent_type": W1[1],
            "agent_transcript_path": str(TRANSCRIPTS / "agent.jsonl")})["status"] == 200

        view = session.call("run_state", {"run_id": run["run_id"]})
        assert view["best"] == {"i1": {"attempt_id": second, "score": 6}}
        assert [a["state"] for a in view["attempts"]] == ["accepted", "accepted"]
        fresh = assert_replays(own_ledger, session, run, tmp_path)
    assert fresh.get("Attempt", second, 1)["author"] == W2[0]
    assert fresh.get("Attempt", second, 2)["author"] == W3[0]
    assert len(fresh.query("Message", run_id=run["run_id"], sender="owner")) == 1
    assert [u["agent_id"] for u in fresh.query("Usage", run_id=run["run_id"])] == [W1[0]]


def test_review_run_over_http_replays(own_ledger, tmp_path):
    with own_ledger.session() as session:
        run = start(session, tier="review")
        author_and_freeze(session, run)

        # One attempt is refuted by a defect the service reproduces.
        flawed = work(session, run, "r1", W1, "7")
        session.call("assign_review", {"attempt_id": flawed,
                                       "checks": ["assumptions", "arithmetic"]})
        assert session.call("request_check", {"attempt_id": flawed})["state"] == "in_review"
        session.call("my_assignment", {"attempt_id": flawed}, R1)
        session.call("submit_review", {"attempt_id": flawed, "result": "pass",
                                       "text": "the assumptions hold"}, R1)
        session.call("my_assignment", {"attempt_id": flawed}, R2)
        assert session.call("file_defect", {"attempt_id": flawed,
                                            "root_cause": "the integer is the trace",
                                            "text": "7"}, R2)["reproduced"] is True
        session.call("submit_review", {"attempt_id": flawed, "result": "fail"}, R2)
        assert session.call("close_attempt", {"attempt_id": flawed, "to": "refuted",
                                              "evidence": {}}) == "refuted"

        # Another passes its check and both reviews.
        sound = work(session, run, "r1", W2, "6")
        session.call("assign_review", {"attempt_id": sound,
                                       "checks": ["assumptions", "arithmetic"]})
        for referee in (R1, R2):
            session.call("my_assignment", {"attempt_id": sound}, referee)
            session.call("submit_review", {"attempt_id": sound, "result": "pass"}, referee)
        (shown,) = session.call("query", {"kind": "Attempt", "fields": ["state"],
                                          "filters": {"id": sound}})
        assert shown["state"] == "in_review"
        assert session.call("request_check", {"attempt_id": sound})["state"] == "verified"
        assert session.call("accept_result", {"attempt_id": sound}) == "accepted"

        assert session.call("run_state", {"run_id": run["run_id"]})["best"] == {
            "r1": {"attempt_id": sound, "score": 6}}
        fresh = assert_replays(own_ledger, session, run, tmp_path)
    (defect,) = fresh.query("Defect", attempt_id=flawed)
    assert defect["reproduced"] is True
