#!/usr/bin/env python3
"""Toy checker. See SPEC.md."""
import argparse
import json
import re
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--beat", type=int, required=True)
    parser.add_argument("--floor", type=int, required=True)
    parser.add_argument("--candidate", required=True)
    opts = parser.parse_args()
    with open(opts.candidate, "rb") as f:
        raw = f.read()
    if not re.fullmatch(rb"-?[0-9]+\n?", raw):
        print(json.dumps({"verdict": "malformed"}))
        return 3
    n = int(raw)
    if n < 0:
        print(json.dumps({"verdict": "wrong", "counterexample": n}))
        return 2
    if n < opts.floor:
        print(json.dumps({"verdict": "alarm"}))
        return 4
    if n >= opts.beat:
        print(json.dumps({"verdict": "valid", "score": n}))
        return 1
    print(json.dumps({"verdict": "better", "score": n}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
