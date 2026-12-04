"""The verifier runs a frozen checker on exact candidate bytes."""
import hashlib
import json
import os
import pathlib
import shutil
import time

import pytest

from arf.pack import load_pack
from helpers import COORD, W1, desk_run, frozen_run, work
from arf.verifier import SUMMARY_PART, CheckerTampered, environment_digest, run_check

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


def test_summary_of_a_check_that_timed_out_says_so(tmp_path):
    """A checker that prints its JSON and then hangs is an error whose summary
    is the whole output, timeout message included."""
    pack, frozen = pack_with_checker(
        tmp_path, "import time\nprint('{\"verdict\": \"better\", \"score\": 7}', flush=True)\n"
                  "time.sleep(30)\n")
    outcome = run_check(pack, "i1", b"7", frozen, timeout=1)
    assert outcome.verdict == "error"
    assert outcome.summary == ('{"verdict": "better", "score": 7}\n'
                               "\nchecker timed out after 1s\n")


def test_non_json_output_is_error_and_kept(tmp_path):
    noise = "x" * 100_000
    pack, frozen = pack_with_checker(
        tmp_path, f"import sys\nprint({noise!r})\nprint('to stderr', file=sys.stderr)\n")
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "error"
    assert outcome.exit_code == 0
    assert outcome.output == noise.encode() + b"\nto stderr\n"


def test_check_summary_ignores_standard_error(tmp_path):
    """An interpreter's warning on standard error after a valid JSON line
    leaves the summary parseable, and is kept in the stored output."""
    warning = "python3: error: couldn't create cache file"
    pack, frozen = pack_with_checker(
        tmp_path, "import sys\nprint('{\"verdict\": \"better\", \"score\": 7}')\n"
                  f"print({warning!r}, file=sys.stderr)\n")
    outcome = run_check(pack, "i1", b"7", frozen)
    assert (outcome.verdict, outcome.score) == ("accepted", 7)
    assert outcome.summary == {"verdict": "better", "score": 7}
    assert outcome.output.endswith(warning.encode() + b"\n")


def test_summary_of_output_that_is_not_json_is_the_whole_output(tmp_path):
    pack, frozen = pack_with_checker(
        tmp_path, "import sys\nprint('no json')\nprint('Traceback', file=sys.stderr)\n")
    assert run_check(pack, "i1", b"7", frozen).summary == "no json\nTraceback\n"


def test_summary_of_long_output_that_is_not_json_is_its_beginning_and_end(tmp_path):
    """A compact view: the first and last lines, and between them how much
    was left out and where the whole output is."""
    pack, frozen = pack_with_checker(
        tmp_path, "for n in range(100_000):\n    print(f'line {n}')\n")
    outcome = run_check(pack, "i1", b"7", frozen)
    text = outcome.output.decode()
    head, note, tail = outcome.summary.split("\n\n")
    assert text.startswith(head + "\n") and head.startswith("line 0\nline 1\n")
    assert text.endswith("\n" + tail) and tail.endswith("line 99999\n")
    assert len(head) <= SUMMARY_PART and len(tail) <= SUMMARY_PART
    left_out = len(text) - len(head) - len(tail) - 2
    assert note == (f"[{left_out:,} of the output's {len(text):,} characters are left out "
                    "here. The full output is stored whole under its hash, output_sha256: "
                    "open_output returns it, and the run's export holds it under artifacts/.]")
    assert outcome.output == "".join(f"line {n}\n" for n in range(100_000)).encode()


def test_summary_of_one_long_line_is_cut_within_it(tmp_path):
    pack, frozen = pack_with_checker(tmp_path, "print('x' * 1_000_000, end='')\n")
    summary = run_check(pack, "i1", b"7", frozen).summary
    head, note, tail = summary.split("\n\n")
    assert head == tail == "x" * SUMMARY_PART
    assert note.startswith(f"[{1_000_000 - 2 * SUMMARY_PART:,} of the output's 1,000,000 ")


def test_summary_of_a_long_check_that_timed_out_ends_with_the_timeout(tmp_path):
    pack, frozen = pack_with_checker(
        tmp_path, "import time\nprint('y' * 500_000, flush=True)\ntime.sleep(30)\n")
    outcome = run_check(pack, "i1", b"7", frozen, timeout=1)
    assert len(outcome.summary) < 3 * SUMMARY_PART
    assert outcome.summary.endswith("\nchecker timed out after 1s\n")
    assert len(outcome.output) > 500_000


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


def test_candidate_dir_is_clean(tmp_path, monkeypatch):
    """The checker runs in a directory holding only the candidate, with an
    environment of the service's PATH and a TMPDIR naming that directory."""
    monkeypatch.setenv("ARF_TEST_MARKER", "from the service's environment")
    source = ("import json, os, sys\n"
              "path = sys.argv[sys.argv.index('--candidate') + 1]\n"
              "print(json.dumps({'files': os.listdir('.'), 'cwd': os.getcwd(),\n"
              "                  'inside': os.path.dirname(path) == os.getcwd(),\n"
              "                  'env': dict(os.environ)}))\n")
    pack, frozen = pack_with_checker(tmp_path, source)
    outcome = run_check(pack, "i1", b"7", frozen)
    assert outcome.verdict == "accepted"
    seen = json.loads(outcome.output)
    assert seen["files"] == ["candidate"]
    assert seen["inside"] is True
    # Besides what the operating system and the interpreter add to every
    # process of their own accord (`__CF…` on macOS, `LC_CTYPE`).
    env = {k: v for k, v in seen["env"].items() if not k.startswith(("__", "LC_"))}
    assert env == {"PATH": os.environ["PATH"], "TMPDIR": seen["cwd"]}


def test_checker_held_outside_the_pack(toy, tmp_path):
    pack, frozen = toy
    elsewhere = tmp_path / "frozen-checker"
    shutil.copy(pack.checker_path, elsewhere)
    outcome = run_check(pack, "i1", b"7", frozen, checker_path=elsewhere,
                        command=["python3", "{checker}", "--beat", "{beat}", "--floor",
                                 "{floor}", "--candidate", "{candidate}"])
    assert outcome.verdict == "accepted"
    assert outcome.command[1] == str(elsewhere)


def test_interpreter_found_nowhere_is_an_error(toy, tmp_path, monkeypatch):
    """With no `python3` on PATH the check is an error and no checker ran."""
    (tmp_path / "empty").mkdir()
    monkeypatch.setenv("PATH", str(tmp_path / "empty"))
    pack, frozen = toy
    nowhere = run_check(pack, "i1", b"7", frozen)
    assert (nowhere.verdict, nowhere.score, nowhere.exit_code) == ("error", None, None)
    assert b"could not start the checker" in nowhere.output and b"python3" in nowhere.output


# ---- what a check may use: a workspace, a time limit, named variables ----

def _desk_workspace(svc):
    return (svc.project_dir / "workspace" / "desk").resolve()


def _desk_check(svc, data=b"7"):
    run = desk_run(svc)
    attempt = work(svc, run, "p1", W1, data)
    return attempt, svc.request_check(COORD, attempt)


def test_a_check_receives_the_workspace_and_the_named_environment(svc_desk, monkeypatch):
    monkeypatch.setenv("ARF_SECRET", "hunter2")
    _, result = _desk_check(svc_desk)
    assert result["verdict"] == "accepted"
    assert result["summary"]["workspace"] == str(_desk_workspace(svc_desk))
    assert result["summary"]["home"] == os.environ["HOME"]
    assert result["summary"]["secret"] is None


def test_a_packs_time_limit_replaces_ten_minutes(svc_desk):
    manifest = svc_desk.project_dir / "packs" / "desk-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace("timeout_s = 600\nenv", "timeout_s = 1\nenv"))
    (_desk_workspace(svc_desk) / "sleep").write_text("")
    started = time.monotonic()
    _, result = _desk_check(svc_desk)
    assert time.monotonic() - started < 30
    assert result["verdict"] == "error" and "timed out after 1s" in result["summary"]
    checkrun = svc_desk.ledger.get("CheckRun", result["checkrun_id"])
    assert checkrun["timeout_s"] == 1 and checkrun["timed_out"] is True


def test_the_check_run_carries_the_workspaces_revision(svc_desk):
    _, result = _desk_check(svc_desk)
    assert svc_desk.ledger.get("CheckRun", result["checkrun_id"])["workspace_rev"] == "r-1"


def test_the_revision_is_none_when_the_workspace_names_none(svc_desk):
    (_desk_workspace(svc_desk) / "REVISION").unlink()
    _, result = _desk_check(svc_desk)
    checkrun = svc_desk.ledger.get("CheckRun", result["checkrun_id"])
    assert "workspace_rev" in checkrun and checkrun["workspace_rev"] is None


def test_a_pack_without_a_workspace_records_none_and_has_no_extra_environment(svc, monkeypatch):
    monkeypatch.setenv("ARF_SECRET", "hunter2")
    monkeypatch.setenv("HOME", "/home/someone")
    import arf.verifier
    given, real = [], arf.verifier.run_group

    def seen(argv, cwd, env, timeout):
        given.append(env)
        return real(argv, cwd, env, timeout)
    monkeypatch.setattr(arf.verifier, "run_group", seen)
    run = frozen_run(svc)
    result = svc.request_check(COORD, work(svc, run, "i1", W1, b"7"))
    assert "workspace_rev" not in svc.ledger.get("CheckRun", result["checkrun_id"])
    assert given and all(set(env) == {"PATH", "TMPDIR"} for env in given)


def test_a_hanging_checkers_children_are_gone_after_the_timeout(tmp_path):
    pids = tmp_path / "pids"
    pack, frozen = pack_with_checker(
        tmp_path, "import os, subprocess, time\n"
                  "child = subprocess.Popen(['sleep', '60'])\n"
                  f"open({str(pids)!r}, 'w').write(str(child.pid))\n"
                  "time.sleep(60)\n")
    assert run_check(pack, "i1", b"7", frozen, timeout=1).verdict == "error"
    pid = int(pids.read_text())
    for _ in range(50):
        try:
            os.kill(pid, 0)
        except ProcessLookupError:
            return
        time.sleep(0.1)
    pytest.fail("the checker's child is still running")
