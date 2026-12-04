#!/usr/bin/env python3
"""Stand-in for a pack's source commands. `precondition --workspace DIR` answers
one JSON object and exits 0, unless DIR holds a file `broken` (it exits 1) or a
file `garbage` (it writes text that is not JSON)."""
import argparse
import json
import pathlib
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["precondition"])
    parser.add_argument("--workspace", required=True)
    opts = parser.parse_args()
    workspace = pathlib.Path(opts.workspace)
    if (workspace / "garbage").exists():
        print("not json")
        return 0
    if (workspace / "broken").exists():
        print(json.dumps({"ok": False, "why": "the workspace is broken"}))
        return 1
    print(json.dumps({"ok": True, "workspace": str(workspace)}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
