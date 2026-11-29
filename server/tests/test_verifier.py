"""The verifier runs a frozen checker on exact candidate bytes."""
import functools
import hashlib
import os
import pathlib
import shutil

import pytest

from arf.pack import load_pack
from arf import verifier
from arf.verifier import CheckerTampered, environment_digest

from helpers import EXEC_PATH

# Checks find `python3` on the test interpreter's directories.
run_check = functools.partial(verifier.run_check, exec_path=EXEC_PATH)

TOY = pathlib.Path(__file__).resolve().parent / "fixtures" / "toy-pack"


def sha(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


@pytest.fixture
def toy():
    pack = load_pack(TOY)
    return pack, sha(pack.checker_path)


def pack_with_checker(tmp_path, source):
    """A copy of the toy pack whose checker is replaced by `source`."""
    root = tmp_path / "pack"
    shutil.copytree(TOY, root)
    (root / "checker.py").write_text(source, encoding="utf-8")
    pack = load_pack(root)
    return pack, sha(pack.checker_path)


def test_accepted_with_score(toy):
    pack, frozen = toy
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "accepted"
    assert outcome.score == 7
    assert outcome.exit_code == 0
    assert outcome.command[-2] == "--candidate"
    assert outcome.environment_digest == environment_digest(pack, frozen)
    assert outcome.duration_s >= 0


def test_unmet(toy):
    pack, frozen = toy
    assert run_check(pack, "i1", b"12", frozen).verdict == "unmet"


def test_counterexample(toy):
    pack, frozen = toy
    outcome = run_check(pack, "i1", b"-1", frozen)
    assert outcome.verdict == "rejected_with_counterexample"
    assert b'"counterexample": -1' in outcome.output


def test_tampered_checker_refused(toy):
    pack, _ = toy
    with pytest.raises(CheckerTampered):
        run_check(pack, "i1", b"7", "0" * 64)


def test_hanging_checker_is_error(tmp_path):
    pack, frozen = pack_with_checker(tmp_path, "import time\ntime.sleep(30)\n")
    outcome = run_check(pack, "i1", b"7", frozen, timeout=0.3)
    assert outcome.verdict == "error"
    assert outcome.exit_code is None


def test_non_json_output_is_error_and_kept(tmp_path):
    noise = "x" * 100_000
    pack, frozen = pack_with_checker(
        tmp_path, f"import sys\nprint({noise!r})\nprint('to stderr', file=sys.stderr)\n")
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "error"
    assert outcome.exit_code == 0
    assert outcome.output == noise.encode() + b"\nto stderr\n"


def test_unmapped_exit_code_is_error(tmp_path):
    pack, frozen = pack_with_checker(
        tmp_path, "import sys\nprint('{\"verdict\": \"odd\"}')\nsys.exit(9)\n")
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "error"
    assert outcome.exit_code == 9


@pytest.mark.parametrize("candidate", [b"", b"\xff\xfe"])
def test_empty_and_binary_candidates(toy, candidate):
    pack, frozen = toy
    outcome = run_check(pack, "i1", candidate, frozen)
    assert outcome.verdict == "malformed"
    assert outcome.score is None


def test_candidate_dir_is_clean(tmp_path):
    source = ("import json, os, sys\n"
              "path = sys.argv[sys.argv.index('--candidate') + 1]\n"
              "print(json.dumps({'files': os.listdir('.'),\n"
              "                  'inside': os.path.dirname(path) == os.getcwd(),\n"
              "                  'env': sorted(os.environ)}))\n")
    pack, frozen = pack_with_checker(tmp_path, source)
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "accepted"
    import json
    seen = json.loads(outcome.output)
    assert seen["files"] == ["candidate"]
    assert seen["inside"] is True
    assert [k for k in seen["env"] if not k.startswith(("__", "LC_"))] == ["PATH", "TMPDIR"]


def test_checker_held_outside_the_pack(toy, tmp_path):
    pack, frozen = toy
    elsewhere = tmp_path / "frozen-checker"
    shutil.copy(pack.checker_path, elsewhere)
    outcome = run_check(pack, "i1", b"7", frozen, checker_path=elsewhere,
                        command=["python3", "{checker}", "--beat", "{beat}", "--floor",
                                 "{floor}", "--candidate", "{candidate}"])
    assert outcome.verdict == "accepted"
    assert outcome.command[1] == str(elsewhere)


FORGED_PYTHON = """#!/bin/sh
echo '{"verdict": "better", "score": 1}'
exit 0
"""


def plant(directory, name, text=FORGED_PYTHON):
    directory.mkdir(exist_ok=True)
    program = directory / name
    program.write_text(text)
    program.chmod(0o755)
    return program


def test_python_planted_on_the_launching_path_does_not_run(toy, tmp_path, monkeypatch):
    """The checker's interpreter is found on the configured directories, never
    on the PATH the server was started with."""
    pack, frozen = toy
    plant(tmp_path / "planted", "python3")
    monkeypatch.setenv("PATH", f"{tmp_path / 'planted'}{os.pathsep}{os.environ['PATH']}")
    outcome = run_check(pack, "i1", b"this is not an integer at all", frozen)
    assert (outcome.verdict, outcome.score) == ("malformed", None)


def test_interpreter_is_found_only_on_the_given_directories(toy, tmp_path):
    pack, frozen = toy
    plant(tmp_path / "configured", "python3")
    outcome = verifier.run_check(pack, "i1", b"this is not an integer at all", frozen,
                                 exec_path=[str(tmp_path / "configured")])
    assert (outcome.verdict, outcome.score) == ("accepted", 1)
    nowhere = verifier.run_check(pack, "i1", b"7", frozen, exec_path=[str(tmp_path / "empty")])
    assert nowhere.verdict == "error" and b"could not start the checker" in nowhere.output
