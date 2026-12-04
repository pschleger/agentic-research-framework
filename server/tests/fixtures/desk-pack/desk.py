#!/usr/bin/env python3
"""Stand-in for a pack's source commands, scripted by the test that runs it.

Every call appends one JSON line to `calls.jsonl` in the workspace: the
subcommand and its options, and the content of the file `--candidate` names
as `content`. `next`, `beat`, `release` and `publish` answer from
`script.json` in the workspace: an object whose key for each subcommand holds a
list of answers, the first of which a call takes (and removes). An answer is
an object with `print` (a JSON value to print, or a string printed as it is),
and optionally `exit` (the exit code, 0 unless given), `sleep` (seconds to
wait first) and `wait_for` (the name of a file in the workspace to wait for
first, for up to 30 seconds, so that a test decides when the call answers). With no answer left, `next` says no unit is available, `release`
that the unit was released, `beat` that the lease holds, and `publish` that
nothing was published.

Every call also writes the names of its environment variables, as a JSON
list, to `env-<subcommand>.json` in the workspace.

`precondition --workspace DIR` answers one JSON object and exits 0, unless
DIR holds a file `broken` (it exits 1) or a file `garbage` (it writes text that
is not JSON). When DIR holds a file `hold`, it first waits for a file `go`
there, for up to 30 seconds."""
import argparse
import json
import os
import pathlib
import sys
import time

DEFAULTS = {
    "next": {"print": {"unit": None, "retry_after_s": 30}},
    "release": {"print": {"released": True, "detail": "released"}},
    "beat": {"print": {"lease": "held", "reason": ""}},
    "publish": {"print": {"reference": None, "detail": "nothing published"}},
}


def precondition(workspace):
    if (workspace / "hold").exists():
        deadline = time.monotonic() + 30
        while not (workspace / "go").exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    if (workspace / "garbage").exists():
        print("not json")
        return 0
    if (workspace / "broken").exists():
        print(json.dumps({"ok": False, "why": "the workspace is broken"}))
        return 1
    print(json.dumps({"ok": True, "workspace": str(workspace)}))
    return 0


def scripted(workspace, command):
    path = workspace / "script.json"
    script = json.loads(path.read_text()) if path.exists() else {}
    answers = script.get(command) or []
    answer = answers.pop(0) if answers else DEFAULTS[command]
    if path.exists():
        path.write_text(json.dumps(script))
    time.sleep(answer.get("sleep", 0))
    if "wait_for" in answer:
        deadline = time.monotonic() + 30
        while not (workspace / answer["wait_for"]).exists() and time.monotonic() < deadline:
            time.sleep(0.01)
    printed = answer.get("print")
    if printed is not None:
        print(printed if isinstance(printed, str) else json.dumps(printed), end="")
    return answer.get("exit", 0)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["precondition", *DEFAULTS])
    parser.add_argument("--workspace", required=True)
    for option in ("--level", "--unit", "--reason", "--candidate"):
        parser.add_argument(option)
    opts = parser.parse_args()
    workspace = pathlib.Path(opts.workspace)
    (workspace / f"env-{opts.command}.json").write_text(json.dumps(sorted(os.environ)))
    if opts.command == "precondition":
        return precondition(workspace)
    call = {"command": opts.command, **{k: v for k, v in vars(opts).items()
                                         if k not in ("command", "workspace") and v is not None}}
    if opts.candidate is not None:
        call["content"] = pathlib.Path(opts.candidate).read_text()
    with (workspace / "calls.jsonl").open("a") as log:
        log.write(json.dumps(call) + "\n")
    return scripted(workspace, opts.command)


if __name__ == "__main__":
    sys.exit(main())
