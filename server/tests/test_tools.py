"""The tool table: argument checks and content given by path or as text."""
import base64
import re

import pytest

from arf.ledger import GuardError
from arf.service import ENTITLED
from arf.tools import OWNER_TOOLS, TOOLS, arguments, resolve_input

from helpers import COORD, OWNER, W1, claimed, decided, frozen_run


def test_every_service_tool_has_a_tool_spec():
    assert set(ENTITLED) <= set(TOOLS)
    assert {name for name, spec in TOOLS.items() if spec.owner} == OWNER_TOOLS


def test_owner_tools_take_the_owner_decision(svc, tmp_path):
    for name in OWNER_TOOLS:
        assert "decision" in TOOLS[name].input_schema["required"], name
        assert TOOLS[name].input_schema["properties"]["decision"]["properties"]["options"] == {
            "type": "array", "items": {"type": "string"}}
    run = frozen_run(svc)
    spec = TOOLS["end_run"]
    decision = {"question": "End the run here?", "answer": "Yes, we are done.",
                "shown": "The best result per instance.",
                "options": ["Yes, we are done.", "Not yet"]}
    out = spec.call(svc, OWNER, arguments(spec, {"run_id": run["run_id"],
                                                 "decision": decision}, tmp_path))
    record = svc.ledger.get("Decision", out["decision_id"])
    assert {k: record[k] for k in decision} == decision


@pytest.mark.parametrize("given", [{}, {"decision": "yes"}, {"decision": None}],
                         ids=["missing", "a string", "null"])
@pytest.mark.parametrize("name", sorted(OWNER_TOOLS))
def test_an_owner_tool_without_a_decision_says_to_ask_the_owner(name, given, tmp_path):
    """On the tool path the refusal is the one that steers the coordinator:
    the action is the owner's, so the question goes to the owner and their
    reply, exactly as given, goes in `decision`."""
    spec = TOOLS[name]
    others = {arg: [] if prop["type"] == "array" else {} if prop["type"] == "object" else "x"
              for arg, prop in spec.input_schema["properties"].items()
              if arg in spec.input_schema["required"] and arg != "decision"}
    with pytest.raises(GuardError, match="ask the owner") as refused:
        arguments(spec, {**others, **given}, tmp_path)
    message = str(refused.value)
    assert f"{name} is the owner's to decide" in message
    assert "plain language" in message and "exactly as given" in message
    assert "options" in message


def test_every_tool_has_a_schema_and_a_short_description():
    for name, spec in TOOLS.items():
        schema = spec.input_schema
        assert schema["type"] == "object" and schema["additionalProperties"] is False
        assert set(schema["required"]) <= set(schema["properties"])
        assert re.fullmatch(r"[A-Z][^.!?]*\.", spec.description), name
        assert len(spec.description) <= 200, name


def test_open_output_returns_text_or_base64(svc):
    run = frozen_run(svc)
    open_output = TOOLS["open_output"].call
    text = svc.submit_candidate(W1, claimed(svc, run), b"7", "seven", "cat candidate")["sha256"]
    assert open_output(svc, COORD, {"sha256": text}) == {"text": "7"}
    other = claimed(svc, run, instance="i3")
    binary = svc.submit_candidate(W1, other, b"\xff\xfe", "bytes", "cat candidate")["sha256"]
    assert open_output(svc, W1, {"sha256": binary}) == {
        "base64": base64.b64encode(b"\xff\xfe").decode()}


def test_text_is_taken_as_utf8():
    assert resolve_input({"text": "7 ünïcode"}, None) == "7 ünïcode".encode()


def test_relative_path_is_read_from_the_project(tmp_path):
    (tmp_path / "work").mkdir()
    (tmp_path / "work" / "candidate.txt").write_bytes(b"\x00\xff7")
    assert resolve_input({"path": "work/candidate.txt"}, tmp_path) == b"\x00\xff7"


def test_absolute_path_is_read_as_given(tmp_path):
    elsewhere = tmp_path / "elsewhere.txt"
    elsewhere.write_text("8")
    assert resolve_input({"path": str(elsewhere)}, tmp_path / "project") == b"8"


@pytest.mark.parametrize("args", [{}, {"path": "a", "text": "b"}])
def test_content_is_exactly_one_of_path_and_text(args, tmp_path):
    with pytest.raises(GuardError, match="exactly one of path or text"):
        resolve_input(args, tmp_path)


def test_missing_or_unreadable_file_is_refused(tmp_path):
    with pytest.raises(GuardError, match=r"'missing.txt' cannot be read: .*No such file"):
        resolve_input({"path": "missing.txt"}, tmp_path)
    (tmp_path / "a-directory").mkdir()
    with pytest.raises(GuardError, match="'a-directory' cannot be read"):
        resolve_input({"path": "a-directory"}, tmp_path)


def test_arguments_are_checked_against_the_schema(tmp_path):
    spec = TOOLS["open_attempt"]
    with pytest.raises(GuardError, match="takes no argument actor"):
        arguments(spec, {"run_id": "r", "instance": "i", "route": "x", "brief": "b",
                         "actor": "owner"}, tmp_path)
    with pytest.raises(GuardError, match="needs brief"):
        arguments(spec, {"run_id": "r", "instance": "i", "route": "x"}, tmp_path)
    with pytest.raises(GuardError, match="timebox_minutes must be a JSON number"):
        arguments(spec, {"run_id": "r", "instance": "i", "route": "x", "brief": "b",
                         "timebox_minutes": True}, tmp_path)


def test_a_tool_call_reads_its_content_from_the_project(svc, tmp_path):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    (tmp_path / "candidate.txt").write_text("7")
    spec = TOOLS["self_check"]
    result = spec.call(svc, W1, arguments(spec, {"attempt_id": attempt,
                                                 "path": "candidate.txt"}, tmp_path))
    assert (result["verdict"], result["score"]) == ("accepted", 7)
    status = TOOLS["status"].call(svc, COORD, {})
    assert status == {"project": str(svc.project_dir), "store": "file", "attached_run": None,
                      "last_run": None, "open_runs": [{"id": run["run_id"], "pack": "toy-pack", "tier": "smoke",
                                     "mode": "autonomous"}],
                      "packs": [{"name": "toy-pack"}]}


def test_remove_pack_is_carried_out_only_by_the_server(svc, tmp_path):
    """The service prepares a removal; carrying it out takes the project,
    which only the server holds. Without it the call changes nothing."""
    run = frozen_run(svc)
    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    before = svc.ledger.export()
    spec = TOOLS["remove_pack"]
    args = arguments(spec, {"pack": "toy-pack", "also": [],
                            "decision": decided("remove the pack")}, tmp_path)
    with pytest.raises(GuardError, match="ledger server"):
        spec.call(svc, OWNER, args)
    assert svc.ledger.export() == before
    assert (svc.project_dir / "packs" / "toy-pack").is_dir()
