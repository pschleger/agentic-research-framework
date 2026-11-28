#!/usr/bin/env python3
"""Run a pack's fixtures against a checker or oracle.

Usage:
    python3 tools/run_fixtures.py PACK_DIR [--only CASE ...] [--timeout SECONDS] -- COMMAND [ARGS ...]

Example:
    python3 tools/run_fixtures.py packs/event-totals -- python3 my_oracle.py
    python3 tools/run_fixtures.py packs/covering-designs -- ./checker

Each fixture folder holds a case.toml with `description`, `args` and
`expected_exit`, the input files, and an expected.json. In `args`, the
placeholder {dir} is replaced with the fixture folder's path. The program's
standard output must be one JSON object. Every key in expected.json must be
present with an equal value; other keys are ignored.

Exit status: 0 if every fixture passes, 1 if any fails, 2 on usage errors.
Requires Python 3.11 or later (tomllib).
"""
import argparse
import json
import pathlib
import subprocess
import sys
import tomllib


def run_case(case_dir: pathlib.Path, command: list[str], timeout: float) -> tuple[bool, str]:
    spec = tomllib.loads((case_dir / "case.toml").read_text(encoding="utf-8"))
    expected = json.loads((case_dir / "expected.json").read_text(encoding="utf-8"))
    args = [a.replace("{dir}", str(case_dir)) for a in spec["args"]]
    try:
        proc = subprocess.run(command + args, capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return False, f"timed out after {timeout:g}s"
    except OSError as exc:
        return False, f"could not start program: {exc}"

    problems = []
    if proc.returncode != spec["expected_exit"]:
        problems.append(f"exit code {proc.returncode}, expected {spec['expected_exit']}")
    try:
        actual = json.loads(proc.stdout.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        problems.append("standard output is not one JSON object")
        actual = None
    if isinstance(actual, dict):
        for key, want in expected.items():
            if key not in actual:
                problems.append(f"missing key {key!r}")
            elif actual[key] != want:
                problems.append(f"{key}: got {json.dumps(actual[key])}, expected {json.dumps(want)}")
    elif actual is not None:
        problems.append("standard output is JSON but not an object")
    return (not problems), "; ".join(problems)


def main() -> int:
    argv = sys.argv[1:]
    if "--" not in argv:
        print(__doc__, file=sys.stderr)
        return 2
    split = argv.index("--")
    parser = argparse.ArgumentParser(add_help=True)
    parser.add_argument("pack_dir", type=pathlib.Path)
    parser.add_argument("--only", nargs="*", default=None, help="run only these case names")
    parser.add_argument("--timeout", type=float, default=60.0)
    opts = parser.parse_args(argv[:split])
    command = argv[split + 1:]
    if not command:
        print("no command given after --", file=sys.stderr)
        return 2

    fixtures = opts.pack_dir / "fixtures"
    cases = sorted(p for p in fixtures.iterdir() if (p / "case.toml").is_file())
    if opts.only:
        cases = [c for c in cases if c.name in set(opts.only)]
    if not cases:
        print(f"no fixtures found in {fixtures}", file=sys.stderr)
        return 2

    failures = 0
    for case in cases:
        passed, detail = run_case(case.resolve(), command, opts.timeout)
        desc = tomllib.loads((case / "case.toml").read_text(encoding="utf-8")).get("description", "")
        if passed:
            print(f"PASS  {case.name}  {desc}")
        else:
            failures += 1
            print(f"FAIL  {case.name}  {desc}\n      {detail}")
    print(f"\n{len(cases) - failures} of {len(cases)} fixtures passed")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
