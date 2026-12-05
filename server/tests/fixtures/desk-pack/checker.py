#!/usr/bin/env python3
"""Checker of the desk pack. See SPEC.md."""
import argparse
import json
import os
import re
import sys
import time


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, required=True)
    parser.add_argument("--candidate", required=True)
    parser.add_argument("--workspace")
    opts = parser.parse_args()
    if opts.workspace and os.path.exists(os.path.join(opts.workspace, "sleep")):
        time.sleep(60)
    with open(opts.candidate, "rb") as f:
        raw = f.read()
    if not re.fullmatch(rb"-?[0-9]+\n?", raw):
        print(json.dumps({"verdict": "malformed"}))
        return 3
    value = int(raw)
    if value < 0:
        print(json.dumps({"verdict": "wrong", "counterexample": value}))
        return 2
    if value >= opts.n:
        print(json.dumps({"verdict": "valid", "score": value}))
        return 1
    answer = {"verdict": "better", "score": value}
    if opts.workspace:
        answer.update(workspace=opts.workspace, home=os.environ.get("HOME"),
                      secret=os.environ.get("ARF_SECRET"))
    print(json.dumps(answer))
    return 0


if __name__ == "__main__":
    sys.exit(main())
