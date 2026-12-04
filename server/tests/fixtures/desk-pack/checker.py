#!/usr/bin/env python3
"""Checker of the desk pack. See SPEC.md."""
import argparse
import json
import re
import sys


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--n", type=int, required=True)
    parser.add_argument("--candidate", required=True)
    opts = parser.parse_args()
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
    print(json.dumps({"verdict": "better", "score": value}))
    return 0


if __name__ == "__main__":
    sys.exit(main())
