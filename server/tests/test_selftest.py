"""The checker self-test: a pack's fixtures run against a checker or oracle."""
import json
import pathlib
import shutil
import sys

from arf.selftest import main, run_fixtures

TOY = pathlib.Path(__file__).resolve().parent / "fixtures" / "toy-pack"
CHECKER = [sys.executable, str(TOY / "checker.py")]


def one_case(tmp_path, **changes):
    """A fixtures folder holding only T01, with case.toml or expected.json edited."""
    fixtures = tmp_path / "fixtures"
    shutil.copytree(TOY / "fixtures" / "T01", fixtures / "T01")
    if "expected_exit" in changes:
        case = fixtures / "T01" / "case.toml"
        case.write_text(case.read_text().replace("expected_exit = 0",
                                                 f"expected_exit = {changes['expected_exit']}"))
    if "expected" in changes:
        (fixtures / "T01" / "expected.json").write_text(json.dumps(changes["expected"]))
    return fixtures


def test_passing_fixture():
    results = run_fixtures(TOY / "fixtures", CHECKER, only={"T01"})
    assert [r.name for r in results] == ["T01"]
    assert results[0].passed and results[0].exit_code == 0
    assert results[0].output == {"verdict": "better", "score": 7}


def test_all_toy_fixtures_pass():
    results = run_fixtures(TOY / "fixtures", CHECKER)
    assert len(results) == 5 and all(r.passed for r in results)


def test_wrong_exit_code_fails_with_detail(tmp_path):
    (result,) = run_fixtures(one_case(tmp_path, expected_exit=1), CHECKER)
    assert not result.passed
    assert "exit code 0, expected 1" in result.detail


def test_missing_key_fails(tmp_path):
    fixtures = one_case(tmp_path, expected={"verdict": "better", "blocks": 4})
    (result,) = run_fixtures(fixtures, CHECKER)
    assert not result.passed
    assert "missing key 'blocks'" in result.detail


def test_timeout_is_a_failure(tmp_path):
    sleeper = [sys.executable, "-c", "import time; time.sleep(5)"]
    (result,) = run_fixtures(one_case(tmp_path), sleeper, timeout=0.2)
    assert not result.passed
    assert "timed out" in result.detail
    assert result.exit_code is None


def test_non_json_output_is_a_failure(tmp_path):
    chatty = [sys.executable, "-c", "print('not json')"]
    (result,) = run_fixtures(one_case(tmp_path), chatty)
    assert not result.passed
    assert "not one JSON object" in result.detail
    assert result.output is None


def test_console_script_exit_statuses(tmp_path, capsys):
    assert main([str(TOY), "--", *CHECKER]) == 0
    assert "5 of 5 fixtures passed" in capsys.readouterr().out
    assert main([str(TOY), "--", sys.executable, "-c", "print(1)"]) == 1
    assert main([str(TOY)]) == 2
