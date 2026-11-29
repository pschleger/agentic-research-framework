"""The verifier: runs a frozen checker on the exact bytes of a candidate.

The checker runs as an argv list, never through a shell, in a fresh temporary
directory holding only the candidate, with a minimal environment and a
timeout, inside the execution sandbox where one is available (see
`arf.sandbox`). Its programs are found on the directories of `exec_path`,
never on the PATH the server was started with. This does not contain a
determined hostile program.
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
from typing import Sequence

from . import sandbox
from .pack import Pack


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
    sandbox: str


def environment_digest(pack: Pack, frozen_sha256: str) -> str:
    parts = (platform.platform(), sys.version, pack.content_hash(), frozen_sha256)
    return hashlib.sha256("\n".join(parts).encode("utf-8")).hexdigest()


def _as_bytes(stream: bytes | None) -> bytes:
    return stream or b""


def run_check(pack: Pack, instance_id: str, candidate: bytes, frozen_sha256: str,
              timeout: float = 600.0, checker_path: Path | None = None,
              command: list[str] | None = None, hidden: Sequence[Path] = (),
              heldout: Path | None = None,
              exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH) -> CheckOutcome:
    """Run the frozen checker on `candidate` for one instance. `checker_path`
    and `command` name a checker held outside the pack directory. The checker
    cannot read under `hidden` except the checker, the pack and `heldout`, the
    held-out directory that fills `{heldout}`. Its programs are found on the
    directories of `exec_path`."""
    checker = checker_path or pack.checker_path
    try:
        actual = hashlib.sha256(checker.read_bytes()).hexdigest()
    except OSError as exc:
        raise CheckerTampered(f"cannot read the checker at {checker}: {exc}") from exc
    if actual != frozen_sha256:
        raise CheckerTampered(f"the checker at {checker} has hash {actual}, "
                              f"not the frozen hash {frozen_sha256}")

    digest = environment_digest(pack, frozen_sha256)
    mechanism = sandbox.kind()
    readable = [checker, pack.root] + ([heldout] if heldout is not None else [])
    with tempfile.TemporaryDirectory(prefix="arf-check-") as tmp:
        workdir = Path(tmp).resolve()
        candidate_path = workdir / "candidate"
        candidate_path.write_bytes(candidate)
        argv = pack.check_argv(instance_id, candidate_path, command=command, checker=checker,
                               heldout=heldout)
        started = time.monotonic()
        try:
            proc = subprocess.run(sandbox.wrap(argv, workdir, readable, hidden, exec_path),
                                  cwd=workdir, env=sandbox.environment(exec_path, workdir),
                                  capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            output = (_as_bytes(exc.stdout) + _as_bytes(exc.stderr)
                      + f"\nchecker timed out after {timeout:g}s\n".encode())
            return CheckOutcome("error", None, None, output, argv, digest,
                                time.monotonic() - started, mechanism)
        except OSError as exc:
            return CheckOutcome("error", None, None,
                                f"could not start the checker: {exc}\n".encode(),
                                argv, digest, time.monotonic() - started, mechanism)
        duration = time.monotonic() - started

    output = proc.stdout + proc.stderr
    verdict = pack.verdict_for(proc.returncode)
    score = None
    try:
        parsed = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        parsed = None
    if not isinstance(parsed, dict):
        verdict = "error"
    elif pack.score_field:
        value = parsed.get(pack.score_field)
        if isinstance(value, (int, float)) and not isinstance(value, bool):
            score = value
    return CheckOutcome(verdict, proc.returncode, score, output, argv, digest, duration,
                        mechanism)


def run_reproduce(pack: Pack, candidate: bytes, trace: bytes, timeout: float = 600.0,
                  checker_path: Path | None = None, hidden: Sequence[Path] = (),
                  exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH
                  ) -> tuple[bool, bytes] | None:
    """Run the pack's declared reproduce command on a candidate and a referee's
    trace, in a clean directory inside the execution sandbox. Return whether
    the defect reproduced (a non-zero exit) and the complete output, or None
    when the pack declares no reproduce command. The trace is data: it is
    written to a file and never becomes part of the command. `checker_path`
    names a checker held outside the pack, for a command that uses `{checker}`.
    The command cannot read under `hidden` except the checker and the pack,
    and finds its programs on the directories of `exec_path`."""
    with tempfile.TemporaryDirectory(prefix="arf-reproduce-") as tmp:
        workdir = Path(tmp).resolve()
        candidate_path, trace_path = workdir / "candidate", workdir / "trace"
        argv = pack.reproduce_argv(candidate_path, trace_path, checker=checker_path)
        if argv is None:
            return None
        candidate_path.write_bytes(candidate)
        trace_path.write_bytes(trace)
        readable = [checker_path or pack.checker_path, pack.root]
        try:
            proc = subprocess.run(sandbox.wrap(argv, workdir, readable, hidden, exec_path),
                                  cwd=workdir, env=sandbox.environment(exec_path, workdir),
                                  capture_output=True, stdin=subprocess.DEVNULL,
                                  timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            return False, (_as_bytes(exc.stdout) + _as_bytes(exc.stderr)
                           + f"\nreproduce command timed out after {timeout:g}s\n".encode())
        except OSError as exc:
            return False, f"could not start the reproduce command: {exc}\n".encode()
    return proc.returncode != 0, proc.stdout + proc.stderr
