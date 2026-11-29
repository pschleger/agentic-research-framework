"""The ledger's tools over MCP: definitions, content by path or text, and a whole run."""
import base64
import re

import pytest

from arf.reports import OWNER_TOOLS
from arf.service import ENTITLED

from helpers import OWNER, TOY, HaltingLedger, freeze_toy, toy_checker

WORKER = ("agent-w1", "arf:worker")
AUTHOR_1 = ("agent-ca1", "arf:checker-author")
AUTHOR_2 = ("agent-ca2", "arf:checker-author")
CHECKER_COMMAND = ["python3", "{checker}", "--beat", "{beat}", "--floor", "{floor}",
                   "--candidate", "{candidate}"]


def start(client, tier="smoke"):
    return client.call("start_run", {"pack": TOY, "tier": tier, "mode": "autonomous"})


def claimed_attempt(client, server):
    run = start(client)
    freeze_toy(server.service, run["target_id"])
    attempt = client.call("open_attempt", {"run_id": run["run_id"], "instance": "i1",
                                           "route": "direct", "brief": "Try small numbers."})
    client.call("my_brief", {"attempt_id": attempt}, agent=WORKER)
    return run, attempt


def candidate_bytes(server, attempt):
    (art,) = server.ledger.query("Artifact", attempt_id=attempt, kind="candidate")
    return server.ledger.get_artifact(art["sha256"])


def test_tool_list_matches_the_service(client):
    tools = client.tools()
    assert {t["name"] for t in tools} == set(ENTITLED) | {"status"}
    gated = {t["name"] for t in tools
             if (t.get("_meta") or {}).get("anthropic/requiresUserInteraction") is True}
    assert gated == OWNER_TOOLS


def test_every_tool_has_a_schema_and_a_short_description(client):
    for tool in client.tools():
        schema = tool["inputSchema"]
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema.get("required", [])) <= set(schema["properties"])
        assert re.fullmatch(r"[A-Z][^.!?]*\.", tool["description"]), tool["name"]
        assert len(tool["description"]) <= 200, tool["name"]


def test_full_run_over_http(client, server):
    run = start(client)
    assert run["checker_frozen"] is False
    target = run["target_id"]
    drafts = []
    for author, variant in ((AUTHOR_1, "good"), (AUTHOR_2, "copy")):
        path = server.project / f"checker-{author[0]}.py"
        path.write_bytes(toy_checker(server.service, variant))
        draft = client.call("submit_checker", {"target_id": target, "path": str(path),
                                               "command": CHECKER_COMMAND}, agent=author)
        assert draft["self_test"]["failed"] == []
        drafts.append(draft["draft_id"])
    report = client.call("compare_checkers", {"target_id": target})
    assert len(report["drafts"]) == 2 and report["disagreements"] == []
    client.call("freeze_checker", {"target_id": target, "draft_id": drafts[0]})

    attempt = client.call("open_attempt", {"run_id": run["run_id"], "instance": "i1",
                                           "route": "direct", "brief": "Try small numbers."})
    brief = client.call("my_brief", {"attempt_id": attempt}, agent=WORKER)
    assert brief["brief"] == "Try small numbers."
    candidate = server.project / "candidate.txt"
    candidate.write_text("7")
    client.call("submit_candidate", {"attempt_id": attempt, "path": str(candidate),
                                     "claim": "the integer in the file",
                                     "replay_command": "cat candidate.txt"}, agent=WORKER)
    assert client.call("request_check", {"attempt_id": attempt})["state"] == "verified"
    assert client.call("accept_result", {"attempt_id": attempt}) == "accepted"
    assert server.ledger.get("Attempt", attempt)["state"] == "accepted"
    assert server.ledger.get("Attempt", attempt)["claimed_by"] == "agent-w1"


def test_candidate_as_text(client, server):
    _, attempt = claimed_attempt(client, server)
    client.call("submit_candidate", {"attempt_id": attempt, "text": "7", "claim": "seven",
                                     "replay_command": "cat"}, agent=WORKER)
    assert candidate_bytes(server, attempt) == b"7"


def test_binary_candidate_by_path_is_stored_exactly(client, server):
    _, attempt = claimed_attempt(client, server)
    path = server.project / "candidate.bin"
    path.write_bytes(b"\xff\xfe")
    client.call("submit_candidate", {"attempt_id": attempt, "path": str(path), "claim": "bytes",
                                     "replay_command": "cat"}, agent=WORKER)
    assert candidate_bytes(server, attempt) == b"\xff\xfe"


def test_both_path_and_text_is_refused(client, server):
    _, attempt = claimed_attempt(client, server)
    path = server.project / "candidate.txt"
    path.write_text("7")
    with pytest.raises(client.ToolError, match="path or text"):
        client.call("submit_candidate", {"attempt_id": attempt, "path": str(path), "text": "7",
                                         "claim": "seven", "replay_command": "cat"},
                    agent=WORKER)
    assert server.ledger.query("Artifact", attempt_id=attempt) == []


def test_open_output_text_and_base64(client, server):
    run, attempt = claimed_attempt(client, server)
    text = client.call("submit_candidate", {"attempt_id": attempt, "text": "7", "claim": "seven",
                                            "replay_command": "cat"}, agent=WORKER)
    assert client.call("open_output", {"sha256": text["sha256"]}) == {"text": "7"}

    other = client.call("open_attempt", {"run_id": run["run_id"], "instance": "i2",
                                         "route": "direct", "brief": "Try bytes."})
    client.call("my_brief", {"attempt_id": other}, agent=WORKER)
    path = server.project / "candidate.bin"
    path.write_bytes(b"\xff\xfe")
    binary = client.call("submit_candidate", {"attempt_id": other, "path": str(path),
                                              "claim": "bytes", "replay_command": "cat"},
                         agent=WORKER)
    assert client.call("open_output", {"sha256": binary["sha256"]}, agent=WORKER) == {
        "base64": base64.b64encode(b"\xff\xfe").decode()}


def test_start_run_attaches_the_session(client, server):
    assert client.call("status", {})["run"] is None
    run = start(client)
    status = client.call("status", {})
    assert status["run"] == run["run_id"]
    assert status["session"] == server.session_id
    assert status["packs"] == [TOY]
    assert status["sandbox"] in ("seatbelt", "bubblewrap", "none")
    assert status["store"] == "file"


def test_run_state_attaches_an_existing_run(client, server):
    run = server.service.start_run(OWNER, TOY, "smoke", "autonomous")
    assert client.call("status", {})["run"] is None
    assert client.call("run_state", {"run_id": run["run_id"]})["run"] == run["run_id"]
    assert client.call("status", {})["run"] == run["run_id"]


def test_guard_error_is_a_tool_error_with_the_message(client, server):
    with pytest.raises(client.ToolError) as refused:
        client.call("start_run", {"pack": "no-such-pack", "tier": "smoke", "mode": "autonomous"})
    assert str(refused.value) == "no pack named 'no-such-pack' is registered"
    assert server.ledger.query("Run") == []


def test_a_halted_ledger_is_a_tool_error_with_the_halt(client, server):
    server.service.ledger = HaltingLedger(server.data_dir / "ledger")
    with pytest.raises(client.ToolError) as refused:
        start(client)
    assert str(refused.value) == HaltingLedger.REASON
    assert client.call("status", {})["run"] is None  # reads go on working


def test_long_text_round_trips(client, server):
    _, attempt = claimed_attempt(client, server)
    claim = "".join(chr(ord("a") + i % 26) for i in range(200_000))
    client.call("submit_candidate", {"attempt_id": attempt, "text": "7", "claim": claim,
                                     "replay_command": "cat"}, agent=WORKER)
    (row,) = client.call("query", {"kind": "Attempt", "fields": ["claim"],
                                   "filters": {"id": attempt}})
    assert row["claim"] == claim


def test_query_filters_artifacts_by_their_kind(client, server):
    """A filter names a field of the records, and `kind` is one of an
    Artifact's fields as well as the name of the tool's own argument."""
    _, attempt = claimed_attempt(client, server)
    client.call("submit_candidate", {"attempt_id": attempt, "text": "7", "claim": "seven",
                                     "replay_command": "cat"}, agent=WORKER)
    client.call("request_check", {"attempt_id": attempt})
    every = client.call("query", {"kind": "Artifact", "fields": ["kind"],
                                  "filters": {"attempt_id": attempt}})
    assert sorted(row["kind"] for row in every) == ["candidate", "check_output"]
    for kind in ("candidate", "check_output"):
        rows = client.call("query", {"kind": "Artifact", "fields": ["kind"],
                                     "filters": {"attempt_id": attempt, "kind": kind}})
        assert [row["kind"] for row in rows] == [kind]
    with pytest.raises(client.ToolError, match="must be a JSON object"):
        client.call("query", {"kind": "Artifact", "fields": [], "filters": ["kind"]})
