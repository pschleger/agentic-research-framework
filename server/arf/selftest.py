"""Run a pack's fixtures against a checker or oracle.

Usage:
    arf-selftest PACK_DIR [--only CASE ...] [--timeout SECONDS] -- COMMAND [ARGS ...]

Example:
    uv run --project server arf-selftest packs/covering-designs -- path/to/checker
    uv run --project server arf-selftest packs/event-totals -- python3 path/to/oracle.py

Each fixture folder holds a case.toml with `description`, `args` and
`expected_exit`, the input files, and an expected.json. In `args`, the
placeholder {dir} is replaced with the fixture folder's path. The program's
standard output must be one JSON object. Every key in expected.json must be
present with an equal value; other keys are ignored.

Exit status: 0 if every fixture passes, 1 if any fails, 2 on usage errors.
"""
from __future__ import annotations

import argparse
import json
import subprocess
import sys
import tempfile
import tomllib
from dataclasses import dataclass
from pathlib import Path
from typing import Sequence

from . import sandbox


@dataclass(frozen=True)
class CaseResult:
    name: str
    passed: bool
    detail: str
    exit_code: int | None
    output: dict | None


def case_dirs(fixtures_dir: Path, only: set[str] | None = None) -> list[Path]:
    cases = sorted(p for p in Path(fixtures_dir).iterdir() if (p / "case.toml").is_file())
    return [c for c in cases if only is None or c.name in only]


def run_program(case_dir: Path, command: list[str], timeout: float,
                isolated: bool = False, hidden: Sequence[Path] = (),
                readable: Sequence[Path] = (),
                exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH
                ) -> tuple[int | None, dict | None, list[str]]:
    """Run `command` with the case's arguments. Return the exit code, the parsed
    output object, and any problems that kept either from being obtained.
    `isolated` runs the program in an empty temporary directory with a minimal
    environment inside the execution sandbox, as the verifier runs a frozen
    checker, finding its programs on the directories of `exec_path`. The
    program cannot read under `hidden` except the case folder and `readable`."""
    case_dir = case_dir.resolve()
    spec = tomllib.loads((case_dir / "case.toml").read_text(encoding="utf-8"))
    args = [a.replace("{dir}", str(case_dir)) for a in spec["args"]]
    try:
        if isolated:
            with tempfile.TemporaryDirectory(prefix="arf-selftest-") as tmp:
                workdir = Path(tmp).resolve()
                argv = sandbox.wrap(command + args, workdir, [case_dir, *readable], hidden,
                                    exec_path)
                proc = subprocess.run(argv, capture_output=True, timeout=timeout,
                                      cwd=workdir,
                                      env=sandbox.environment(exec_path, workdir),
                                      stdin=subprocess.DEVNULL)
        else:
            proc = subprocess.run(command + args, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return None, None, [f"timed out after {timeout:g}s"]
    except OSError as exc:
        return None, None, [f"could not start program: {exc}"]
    try:
        output = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return proc.returncode, None, ["standard output is not one JSON object"]
    if not isinstance(output, dict):
        return proc.returncode, None, ["standard output is JSON but not an object"]
    return proc.returncode, output, []


def run_case(case_dir: Path, command: list[str], timeout: float, isolated: bool = False,
             hidden: Sequence[Path] = (), readable: Sequence[Path] = (),
             exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH) -> CaseResult:
    spec = tomllib.loads((case_dir / "case.toml").read_text(encoding="utf-8"))
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    exit_code, output, problems = run_program(case_dir, command, timeout, isolated,
                                              hidden, readable, exec_path)
    if exit_code is not None and exit_code != spec["expected_exit"]:
        problems.insert(0, f"exit code {exit_code}, expected {spec['expected_exit']}")
    if output is not None:
        for key, want in expected.items():
            if key not in output:
                problems.append(f"missing key {key!r}")
            elif output[key] != want:
                problems.append(f"{key}: got {json.dumps(output[key])}, "
                                f"expected {json.dumps(want)}")
    return CaseResult(case_dir.name, not problems, "; ".join(problems), exit_code, output)


def run_fixtures(fixtures_dir: Path, command: list[str], timeout: float = 60.0,
                 only: set[str] | None = None, isolated: bool = False,
                 hidden: Sequence[Path] = (), readable: Sequence[Path] = (),
                 exec_path: Sequence[str] = sandbox.DEFAULT_EXEC_PATH) -> list[CaseResult]:
    return [run_case(case, command, timeout, isolated, hidden, readable, exec_path)
            for case in case_dirs(fixtures_dir, only)]


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    if "--" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    split = argv.index("--")
    parser = argparse.ArgumentParser(prog="arf-selftest")
    parser.add_argument("pack_dir", type=Path)
    parser.add_argument("--only", nargs="*", default=None, help="run only these case names")
    parser.add_argument("--timeout", type=float, default=60.0)
    opts = parser.parse_args(argv[:split])
    command = argv[split + 1:]
    if not command:
        print("no command given after --", file=sys.stderr)
        return 2

    fixtures = opts.pack_dir / "fixtures"
    only = set(opts.only) if opts.only else None
    if not fixtures.is_dir() or not case_dirs(fixtures, only):
        print(f"no fixtures found in {fixtures}", file=sys.stderr)
        return 2

    results = run_fixtures(fixtures, command, opts.timeout, only)
    for result in results:
        spec = tomllib.loads((fixtures / result.name / "case.toml").read_text(encoding="utf-8"))
        desc = spec.get("description", "")
        if result.passed:
            print(f"PASS  {result.name}  {desc}")
        else:
            print(f"FAIL  {result.name}  {desc}\n      {result.detail}")
    passed = sum(r.passed for r in results)
    print(f"\n{passed} of {len(results)} fixtures passed")
    return 0 if passed == len(results) else 1


if __name__ == "__main__":
    sys.exit(main())
