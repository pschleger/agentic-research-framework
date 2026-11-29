"""The tool table: argument checks and content given by path or as text."""
import pytest

from arf.ledger import GuardError
from arf.service import ENTITLED
from arf.tools import OWNER_TOOLS, TOOLS, arguments, resolve_input

from helpers import COORD, W1, claimed, frozen_run


def test_every_service_tool_has_a_tool_spec():
    assert set(ENTITLED) <= set(TOOLS)
    assert {name for name, spec in TOOLS.items() if spec.owner} == OWNER_TOOLS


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
    assert status == {"store": "file", "packs": ["toy-pack"]}
