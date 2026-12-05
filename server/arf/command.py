"""Running a program for the service: without a shell, with a small
environment, and with its whole process group gone once it has timed out.

`run_group` is the process handling the verifier's checks and `run` share.
`run` is what a pack's own commands (a precondition, a workspace's revision)
use: it reads the command's answer, one JSON object on standard output.
"""
from __future__ import annotations

import json
import os
import signal
import subprocess
from dataclasses import dataclass
from pathlib import Path
from typing import Iterable

# The most characters of a command's output an `Outcome` keeps.
OUTPUT_LIMIT = 8_000

# How long to wait for the output pipes to close once the process group has
# been killed, which a process that left the group could hold open.
DRAIN_S = 5.0


def program_environment(workdir: Path, names: Iterable[str] = ()) -> dict[str, str]:
    """The whole environment of a program the service runs in `workdir`: the
    service's `PATH`, `TMPDIR` as `workdir`, and each variable in `names` that
    the service's own environment holds."""
    env = {"PATH": os.environ.get("PATH", os.defpath), "TMPDIR": str(workdir)}
    for name in names:
        if name in os.environ:
            env[name] = os.environ[name]
    return env


def run_group(argv: list[str], cwd: Path, env: dict[str, str],
              timeout: float) -> subprocess.CompletedProcess:
    """Run `argv` without a shell, in its own process group, with no standard
    input, capturing standard output and standard error as bytes. Raise
    `subprocess.TimeoutExpired`, carrying what was written so far, once
    `timeout` seconds have passed, after killing the whole group; raise
    `OSError` when the program cannot be started."""
    proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                            stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                            start_new_session=True)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            stdout, stderr = proc.communicate(timeout=DRAIN_S)
        except subprocess.TimeoutExpired as late:
            stdout, stderr = late.stdout, late.stderr
            proc.stdout.close()
            proc.stderr.close()
            proc.wait()
        raise subprocess.TimeoutExpired(argv, timeout, stdout, stderr) from None
    return subprocess.CompletedProcess(argv, proc.returncode, stdout, stderr)


@dataclass(frozen=True)
class Outcome:
    """What a command did. `exit` is its exit code, None when it timed out or
    did not start. `answer` is its standard output parsed as exactly one JSON
    object, None otherwise. `output` is standard output followed by standard
    error and `stdout` standard output alone, each cut to `OUTPUT_LIMIT`
    characters. `problem` names a timeout, a program that could not be
    started, or output that is not one JSON object; None when there is none."""
    exit: int | None
    answer: dict | None
    output: str
    problem: str | None
    stdout: str = ""


def _text(data: bytes | None) -> str:
    return (data or b"").decode("utf-8", errors="replace")


def _cut(text: str) -> str:
    return text if len(text) <= OUTPUT_LIMIT else text[:OUTPUT_LIMIT]


def run(argv: list[str], cwd: Path, env_names: Iterable[str] = (),
        timeout: float = 120) -> Outcome:
    """Run `argv` in `cwd` with `PATH`, `TMPDIR` (as `cwd`) and the variables
    named in `env_names` as its environment."""
    cwd = Path(cwd)
    try:
        proc = run_group(argv, cwd, program_environment(cwd, env_names), timeout)
    except subprocess.TimeoutExpired as exc:
        stdout, stderr = _text(exc.stdout), _text(exc.stderr)
        return Outcome(None, None, _cut(stdout + stderr),
                       f"{argv[0]!r} timed out after {timeout:g}s", _cut(stdout))
    except OSError as exc:
        return Outcome(None, None, "", f"{argv[0]!r} could not be started: "
                                       f"{exc.strerror or exc}")
    stdout, stderr = _text(proc.stdout), _text(proc.stderr)
    answer, problem = None, None
    try:
        parsed = json.loads(stdout)
    except ValueError:
        problem = ("its output is not one JSON object: "
                   + ("it wrote nothing" if not stdout.strip() else "it is not JSON, or "
                      "holds more than one value"))
    else:
        if isinstance(parsed, dict):
            answer = parsed
        else:
            problem = "its output is not one JSON object"
    return Outcome(proc.returncode, answer, _cut(stdout + stderr), problem, _cut(stdout))
