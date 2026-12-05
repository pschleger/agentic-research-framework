#!/usr/bin/env python3
"""Stand-in for the site's script, tools/pnp.sh, for the pack's fixtures:
the two commands the checker runs, run from the top of the workspace.

    tidy <unit>    removes `--` line comments and `/- -/` blocks (nested) from
                   the unit's file, and, when it removed any, strips the ends
                   of lines, keeps at most one empty line in a row, drops
                   empty lines at the start and ends the file with a line
                   break, as the real script's tidy does.
    check <unit>   tidies, then runs `lake build <module>` in lean/, and exits
                   1 when the build fails. Unlike the real script it does not
                   ask the desk whether the unit is open and writes no
                   `.pnp/<unit>.checked`: a fixture's files stay as they are.

The unit's file and module are read from `.pnp/<unit>.json`, as the real
script reads them.
"""
import json
import os
import re
import subprocess
import sys


def strip_comments(s):
    out, i, n, cut = [], 0, len(s), False
    while i < n:
        if s.startswith("/-", i):
            start, depth, i = i, 1, i + 2
            while i < n and depth:
                if s.startswith("/-", i):
                    depth, i = depth + 1, i + 2
                elif s.startswith("-/", i):
                    depth, i = depth - 1, i + 2
                else:
                    i += 1
            out.append(re.sub(r"[^\n]", " ", s[start:i]))
            cut = True
            continue
        if s.startswith("--", i):
            while i < n and s[i] != "\n":
                i += 1
            cut = True
            continue
        out.append(s[i])
        i += 1
    if not cut:
        return s
    t = re.sub(r"\n{3,}", "\n\n", "\n".join(l.rstrip() for l in "".join(out).split("\n")))
    t = t.lstrip("\n")
    return t if t.endswith("\n") else t + "\n"


def main(args):
    if len(args) != 2 or args[0] not in ("tidy", "check"):
        print("the stand-in script knows tidy <unit> and check <unit>", file=sys.stderr)
        return 1
    root = os.getcwd()
    gap = json.load(open(os.path.join(root, ".pnp", args[1] + ".json"), encoding="utf-8"))["gap"]
    path = os.path.join(root, gap["file"])
    text = open(path, encoding="utf-8").read()
    tidied = strip_comments(text)
    if tidied != text:
        open(path, "w", encoding="utf-8", newline="\n").write(tidied)
        print("removed the comments from %s (a pull request carries the proof only)" % path)
    if args[0] == "tidy":
        return 0
    if subprocess.run(["lake", "build", gap["module"]], cwd=os.path.join(root, "lean")).returncode:
        return 1
    print("it builds.")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
