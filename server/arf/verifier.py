"""The verifier: runs a frozen checker on the exact bytes of a candidate.

The checker runs as an argv list, never through a shell, in a fresh temporary
directory holding only the candidate, with a timeout and an environment of
`PATH` (the service's own) and `TMPDIR` (the working directory), and the
variables the pack names. The program and its children are killed together
when the time limit passes. `execute_check` is that run; `arf-replay` runs recorded checks through it too.
"""
from __future__ import annotations

import hashlib
import json
import platform
import subprocess
import sys
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Iterable, Mapping

from .command import program_environment, run_group
from .pack import Pack, verdict_for


# The most characters of a long output's beginning, and of its end, that
# its summary shows.
SUMMARY_PART = 2_000


class CheckerTampered(Exception):
    """The checker file's bytes do not match the frozen hash."""


@dataclass(frozen=True)
class CheckOutcome:
    verdict: str
    exit_code: int | None
    score: float | None
    output: bytes
    command: list[str]
    environment_digest: str
    duration_s: float
    # Standard output alone, which the summary is parsed from; empty when the
    # checker timed out or could not start, so the summary is made from the
    # whole output.
    summary_source: bytes
    timed_out: bool = False
    # Why the checker's program could not be started, naming it; None when it was.
    not_started: str | None = None

    @property
    def summary(self) -> dict | str:
        """The checker's JSON object when its standard output is one, and
        otherwise the stored output as text, compacted as `compact` does.
        The stored output is always whole."""
        parsed = json_object(self.summary_source)
        return parsed if parsed is not None else compact(
            self.output.decode("utf-8", errors="replace"))


def compact(text: str) -> str:
    """`text`, or when it is long, its first and last lines up to SUMMARY_PART
    characters each (cut inside a line only when a line is longer), with a
    line between them saying how much is left out and where it is."""
    if len(text) <= 3 * SUMMARY_PART:
        return text
    cut = text.rfind("\n", 0, SUMMARY_PART + 1)
    head, rest = (text[:cut], cut + 1) if cut > 0 else (text[:SUMMARY_PART], SUMMARY_PART)
    start = len(text) - SUMMARY_PART
    newline = text.find("\n", start, len(text) - 1)
    left_end, tail_from = (newline, newline + 1) if newline != -1 else (start, start)
    return (f"{head}\n\n[{left_end - rest:,} of the output's {len(text):,} characters are "
            "left out here. The full output is stored whole under its hash, output_sha256: "
            "open_output returns it, and the run's export holds it under artifacts/.]\n\n"
            f"{text[tail_from:]}")


def environment_digest(pack: Pack, frozen_sha256: str) -> str:
    parts = (platform.platform(), sys.version, pack.content_hash(), frozen_sha256)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _as_bytes(stream: bytes | None) -> bytes:
    return stream or b""


def run_check(pack: Pack, instance_id: str, candidate: bytes, frozen_sha256: str,
              timeout: float | None = None, checker_path: Path | None = None,
              command: list[str] | None = None, heldout: Path | None = None,
              workspace: Path | None = None,
              params: Mapping[str, object] | None = None) -> CheckOutcome:
    """Run the frozen checker on `candidate` for one instance, under the pack's
    time limit unless `timeout` is given and with the environment variables the
    pack names. `checker_path` and `command` name a checker held outside the
    pack directory. `heldout` is the held-out directory that fills `{heldout}`
    and `workspace` the workspace directory that fills `{workspace}`. `params`
    are the instance's parameters when the pack does not list it (see
    `Pack.check_argv`)."""
    checker = checker_path or pack.checker_path
    try:
        actual = hashlib.sha256(checker.read_bytes()).hexdigest()
    except OSError as exc:
        raise CheckerTampered(f"cannot read the checker at {checker}: {exc}") from exc
    if actual != frozen_sha256:
        raise CheckerTampered(f"the checker at {checker} has hash {actual}, "
                              f"not the frozen hash {frozen_sha256}")
    return execute_check(
        lambda candidate_path: pack.check_argv(instance_id, candidate_path, command=command,
                                               checker=checker, heldout=heldout,
                                               workspace=workspace, params=params),
        candidate, pack.exit_codes, pack.score_field,
        pack.check_timeout if timeout is None else timeout,
        environment_digest(pack, frozen_sha256), env_names=pack.check_env)


def execute_check(argv_for: Callable[[Path], list[str]], candidate: bytes,
                  exit_codes: Mapping[str, str], score_field: str | None, timeout: float,
                  digest: str = "", env_names: Iterable[str] = ()) -> CheckOutcome:
    """Run a check: `candidate` is written into a fresh temporary directory,
    `argv_for` gives the argv for that candidate file, the environment holds
    the variables in `env_names` besides `PATH` and `TMPDIR`, and the exit
    code is mapped through `exit_codes`. The stored output is standard output
    followed by standard error; the verdict's JSON and the summary are read
    from standard output alone."""
    with tempfile.TemporaryDirectory(prefix="arf-check-") as tmp:
        workdir = Path(tmp).resolve()
        candidate_path = workdir / "candidate"
        candidate_path.write_bytes(candidate)
        argv = argv_for(candidate_path)
        started = time.monotonic()
        try:
            proc = run_group(argv, workdir, program_environment(workdir, env_names), timeout)
        except subprocess.TimeoutExpired as exc:
            output = (_as_bytes(exc.stdout) + _as_bytes(exc.stderr)
                      + f"\nchecker timed out after {timeout:g}s\n".encode())
            return CheckOutcome("error", None, None, output, argv, digest,
                                time.monotonic() - started, b"", timed_out=True)
        except OSError as exc:
            reason = f"{argv[0]!r} could not be started: {exc.strerror or exc}"
            return CheckOutcome("error", None, None,
                                f"could not start the checker: {exc}\n".encode(),
                                argv, digest, time.monotonic() - started, b"",
                                not_started=reason)
        duration = time.monotonic() - started

    verdict = verdict_for(exit_codes, proc.returncode)
    score = None
    parsed = json_object(proc.stdout)
    if parsed is None:
        verdict = "error"
    elif score_field:
        value = parsed.get(score_field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            score = value
    return CheckOutcome(verdict, proc.returncode, score, proc.stdout + proc.stderr, argv,
                        digest, duration, proc.stdout)


def json_object(data: bytes) -> dict | None:
    """`data` parsed as one JSON object, or None when it is not one."""
    try:
        parsed = json.loads(data.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    return parsed if isinstance(parsed, dict) else None


def run_reproduce(pack: Pack, candidate: bytes, trace: bytes, timeout: float = 600.0,
                  checker_path: Path | None = None,
                  workspace: Path | None = None) -> tuple[bool, bytes] | None:
    """Run the pack's declared reproduce command on a candidate and a referee's
    trace, in a clean directory. Return whether the defect reproduced (a
    non-zero exit) and the complete output, or None when the pack declares no
    reproduce command. The trace is data: it is written to a file and never
    becomes part of the command. `checker_path` names a checker held outside
    the pack, for a command that uses `{checker}`; `workspace` is the directory
    that fills `{workspace}`. The environment is that of a check."""
    with tempfile.TemporaryDirectory(prefix="arf-reproduce-") as tmp:
        workdir = Path(tmp).resolve()
        candidate_path, trace_path = workdir / "candidate", workdir / "trace"
        argv = pack.reproduce_argv(candidate_path, trace_path, checker=checker_path,
                                   workspace=workspace)
        if argv is None:
            return None
        candidate_path.write_bytes(candidate)
        trace_path.write_bytes(trace)
        try:
            proc = run_group(argv, workdir, program_environment(workdir, pack.check_env),
                             timeout)
        except subprocess.TimeoutExpired as exc:
            return False, (_as_bytes(exc.stdout) + _as_bytes(exc.stderr)
                           + f"\nreproduce command timed out after {timeout:g}s\n".encode())
        except OSError as exc:
            return False, f"could not start the reproduce command: {exc}\n".encode()
    return proc.returncode != 0, proc.stdout + proc.stderr
