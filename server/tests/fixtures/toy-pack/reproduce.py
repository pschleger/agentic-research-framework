#!/usr/bin/env python3
"""Toy reproduction: exits 1 when the trace names the candidate's integer."""
import sys


def main():
    with open(sys.argv[1], "rb") as f:
        candidate = f.read().strip()
    with open(sys.argv[2], "rb") as f:
        trace = f.read().strip()
    try:
        return 1 if int(candidate) == int(trace) else 0
    except ValueError:
        return 0


if __name__ == "__main__":
    sys.exit(main())
