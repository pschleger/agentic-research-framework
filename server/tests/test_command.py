"""`command.run`: a pack's own command, run without a shell in a small
environment, whose answer is one JSON object."""
import os
import sys
import time

import pytest

from arf import command


def py(tmp_path, source):
    script = tmp_path / "prog.py"
    script.write_text(source, encoding="utf-8")
    return [sys.executable, str(script)]


def test_one_json_object_is_the_answer(tmp_path):
    outcome = command.run(py(tmp_path, "print('{\"ok\": true}')"), tmp_path)
    assert (outcome.exit, outcome.answer, outcome.problem) == (0, {"ok": True}, None)


def test_a_nonzero_exit_still_gives_its_answer(tmp_path):
    outcome = command.run(py(tmp_path, "print('{\"ok\": false}')\nraise SystemExit(3)"), tmp_path)
    assert (outcome.exit, outcome.answer, outcome.problem) == (3, {"ok": False}, None)


def test_two_objects_are_a_problem(tmp_path):
    outcome = command.run(py(tmp_path, "print('{}')\nprint('{}')"), tmp_path)
    assert outcome.answer is None and "one JSON object" in outcome.problem
    assert outcome.exit == 0


def test_a_json_value_that_is_not_an_object_is_a_problem(tmp_path):
    outcome = command.run(py(tmp_path, "print('[1]')"), tmp_path)
    assert outcome.answer is None and "one JSON object" in outcome.problem


@pytest.mark.parametrize("printed", ["{} x", "{}x", "3", "3.5", '"text"'])
def test_trailing_text_or_a_bare_value_is_a_problem(tmp_path, printed):
    outcome = command.run(py(tmp_path, f"print({printed!r})"), tmp_path)
    assert outcome.answer is None and "one JSON object" in outcome.problem


def test_output_larger_than_a_pipe_holds_is_read_whole_and_cut(tmp_path):
    source = ("import sys\nsys.stdout.write('o' * 150000)\nsys.stderr.write('e' * 150000)\n"
              "sys.stdout.flush()")
    started = time.monotonic()
    outcome = command.run(py(tmp_path, source), tmp_path, timeout=20)
    assert outcome.exit == 0 and outcome.problem is not None  # not JSON, and not cut short
    assert outcome.output == "o" * 8000 and outcome.stdout == "o" * 8000
    assert time.monotonic() - started < 10


def test_no_output_is_a_problem(tmp_path):
    outcome = command.run(py(tmp_path, "pass"), tmp_path)
    assert outcome.answer is None and "one JSON object" in outcome.problem


def test_output_is_standard_output_then_standard_error_and_is_cut(tmp_path):
    source = "import sys\nprint('x' * 20000)\nprint('to stderr', file=sys.stderr)"
    outcome = command.run(py(tmp_path, source), tmp_path)
    assert len(outcome.output) == 8000 and outcome.output == "x" * 8000
    short = command.run(py(tmp_path, "import sys\nprint('out')\nprint('err', file=sys.stderr)"),
                        tmp_path)
    assert short.output == "out\nerr\n" and short.stdout == "out\n"


def test_a_program_that_cannot_start_is_a_problem(tmp_path):
    outcome = command.run([str(tmp_path / "missing")], tmp_path)
    assert outcome.exit is None and "could not be started" in outcome.problem


def test_a_timeout_is_a_problem_and_the_process_is_gone(tmp_path):
    pids = tmp_path / "pids"
    source = (
        "import os, subprocess, sys, time\n"
        "child = subprocess.Popen(['sleep', '60'])\n"
        f"open({str(pids)!r}, 'w').write(f'{{os.getpid()}} {{child.pid}}')\n"
        "time.sleep(60)\n")
    started = time.monotonic()
    outcome = command.run(py(tmp_path, source), tmp_path, timeout=1)
    assert time.monotonic() - started < 10
    assert outcome.exit is None and "timed out after 1s" in outcome.problem
    for pid in map(int, pids.read_text().split()):
        for _ in range(50):
            try:
                os.kill(pid, 0)
            except ProcessLookupError:
                break
            time.sleep(0.1)
        else:
            pytest.fail(f"process {pid} is still running after the timeout")


def test_only_the_named_environment_reaches_the_command(tmp_path, monkeypatch):
    monkeypatch.setenv("ARF_SECRET", "hunter2")
    source = ("import json, os\n"
              "print(json.dumps({k: os.environ.get(k) for k in "
              "['HOME', 'ARF_SECRET', 'PATH', 'TMPDIR', 'NOT_SET']}))")
    plain = command.run(py(tmp_path, source), tmp_path).answer
    assert plain["HOME"] is None and plain["ARF_SECRET"] is None
    assert plain["PATH"] == os.environ["PATH"] and plain["TMPDIR"] == str(tmp_path)
    named = command.run(py(tmp_path, source), tmp_path, env_names=["HOME", "NOT_SET"]).answer
    assert named["HOME"] == os.environ["HOME"]
    assert named["ARF_SECRET"] is None and named["NOT_SET"] is None
