#!/usr/bin/env python3
"""Stand-in for the site's reference client, `tools/pnp.sh`, in a test's
workspace.

It behaves as the real script does where the pack's driver and checker depend
on it: the commands `next`, `beat`, `tidy`, `check`, `submit` and `release`,
their exit codes, what each prints and on which stream, the state files it
writes under `.pnp/` (`<unit>.json`, `.last.json`, `<unit>.checked`), and what
`submit` does to the git state. It runs from the top of the clone, which it
finds with `git rev-parse --show-toplevel`, as the real one does.

What the real script asks the desk over HTTPS this one takes from a script of
answers, `$HOME/standin/desk.json`: an object whose key for each request
(`next`, `beat`, `release`, `step`, `renew`, `take`) holds a list of answers,
each `{"status": int, "body": value}`; a call takes the first and removes it.
With none left the desk answers as in DEFAULTS; a status of 0 stands for a
desk that cannot be reached, and a body that is a string for one that does not
answer with JSON. Every run appends one line to `$HOME/standin/calls.jsonl`:
its arguments, the directory it ran in, the `GH_CONFIG_DIR` and the git
configuration (GIT_CONFIG_*) it was given, and for `next` the query it sent.
The stop
notice is read as the real script reads it: `git fetch` of the proofs
repository's main and a file `STOP` in it (a test points that address at a
local repository through git's `insteadOf`).
"""
import datetime
import hashlib
import json
import os
import re
import subprocess
import sys

UPSTREAM = "https://github.com/open-goat/pequalnp-proofs.git"
REPO = "open-goat/pequalnp-proofs"


def soon():
    end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=20)
    return end.strftime("%Y-%m-%dT%H:%M:%SZ")


DEFAULTS = {
    "next": lambda: {"status": 200, "body": {"gap": None, "retry_after_s": 60}},
    "beat": lambda: {"status": 200, "body": {"lease": {"expires_at": soon()}}},
    "release": lambda: {"status": 200, "body": {"released": True, "reason": "other"}},
    "step": lambda: {"status": 200, "body": {"state": "leased"}},
    "renew": lambda: {"status": 200, "body": {"lease": {"expires_at": soon()}}},
    "take": lambda: {"status": 200, "body": {"gap": None, "note": "not leased"}},
}

CONTROL = os.path.join(os.environ.get("HOME", "/nonexistent"), "standin")


def desk(request):
    path = os.path.join(CONTROL, "desk.json")
    script = json.load(open(path)) if os.path.exists(path) else {}
    answers = script.get(request) or []
    answer = answers.pop(0) if answers else DEFAULTS[request]()
    if os.path.exists(path):
        json.dump(script, open(path, "w"))
    return answer["status"], answer["body"]


def git_config():
    n = int(os.environ.get("GIT_CONFIG_COUNT") or 0)
    return [[os.environ.get("GIT_CONFIG_KEY_%d" % i), os.environ.get("GIT_CONFIG_VALUE_%d" % i)]
            for i in range(n)]


def log(entry):
    entry["git_config"] = git_config()
    os.makedirs(CONTROL, exist_ok=True)
    with open(os.path.join(CONTROL, "calls.jsonl"), "a") as f:
        f.write(json.dumps(entry) + "\n")


def git(*args, check=True):
    proc = subprocess.run(["git", *args], capture_output=True, text=True)
    if check and proc.returncode != 0:
        sys.stderr.write(proc.stderr)
        sys.exit(proc.returncode or 1)
    return proc


ROOT = git("rev-parse", "--show-toplevel").stdout.strip()
STATE = os.path.join(ROOT, ".pnp")
os.makedirs(STATE, exist_ok=True)


def say(text):
    print(text, file=sys.stderr)


def stop_check():
    if git("fetch", "-q", UPSTREAM, "main", check=False).returncode != 0:
        say("note: the stop notice on GitHub could not be read; going on")
        return
    notice = git("cat-file", "blob", "FETCH_HEAD:STOP", check=False)
    if notice.returncode == 0:
        line = re.sub(r"[^A-Za-z0-9 .,:;()'-]", "", notice.stdout.split("\n")[0])[:200]
        say("STOPPED by a notice on the proofs repository: " + line)
        sys.exit(120)


def state(unit):
    path = os.path.join(STATE, unit + ".json")
    if not os.path.exists(path):
        say("no such unit here: %s (run: tools/pnp.sh next)" % unit)
        sys.exit(1)
    return json.load(open(path, encoding="utf-8"))


def login():
    proc = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True)
    return proc.stdout.strip()


# ---- the statement guard, a smaller copy of the real one's rules --------------
FORBIDDEN = {"by", "def", "theorem", "axiom", "import", "native_decide", "macro", "elab"}
CLOSE = {"(": ")", "[": "]", "{": "}"}


def why(s):
    if not isinstance(s, str) or not s.strip():
        return "empty or longer than 20000 characters"
    if re.search(r'[#"`$«»]', s):
        return 'contains one of # " ` $ « »'
    if re.search(r"--|/-|-/|@\[", s):
        return "contains a comment or an attribute"
    stack = []
    for c in s:
        if c in CLOSE:
            stack.append(CLOSE[c])
        elif c in CLOSE.values() and (not stack or stack.pop() != c):
            return "brackets do not nest"
    if stack:
        return "brackets do not close"
    for w in re.findall(r"[A-Za-z_][A-Za-z0-9_'!?]*", s):
        if w in FORBIDDEN:
            return "contains the word " + w
    return None


def next_(args):
    stop_check()
    query = {"handle": login(), "value": "1", "model": os.environ.get("PNP_MODEL") or "unknown"}
    while args:
        flag = args.pop(0)
        if flag in ("--level", "--kind"):
            word = args.pop(0) if args else ""
            if not re.fullmatch(r"[a-z]{1,10}", word):
                say(flag + " needs a word, e.g. " + flag + " hard")
                sys.exit(1)
            query[flag[2:]] = word
        elif flag == "--another":
            query["another"] = "1"
        else:
            say("unknown: " + flag)
            sys.exit(1)
    log({"argv": sys.argv[1:], "cwd": os.getcwd(), "query": query,
         "gh_config_dir": os.environ.get("GH_CONFIG_DIR")})
    status, body = desk("next")
    last = os.path.join(STATE, ".last.json")
    if status == 0:
        open(last, "w").close()
        say("curl: (6) Could not resolve host: pequalnp.com")
        sys.exit(6)
    if not 200 <= status < 300:
        open(last, "w").close()
        say("the desk refused; its answer:")
        say(json.dumps(body))
        sys.exit(1)
    json.dump(body, open(last, "w", encoding="utf-8"), indent=1)
    g = body.get("gap")
    if not g:
        wait = body.get("retry_after_s")
        if type(wait) is int and 1 <= wait <= 3600:
            if body.get("note"):
                print(body["note"])
            print("no unit right now; ask again in about %d seconds" % wait)
            sys.exit(0)
        print(body.get("note") or body.get("error") or "no unit right now; ask again in a few minutes")
        sys.exit(0)
    if g.get("template") is not None and not g.get("file"):  # a value unit: no file yet
        json.dump(body, open(os.path.join(STATE, g["id"] + ".json"), "w", encoding="utf-8"),
                  indent=1)
        print("UNIT      ", g["id"], "(a value unit: tools/pnp.sh value %s <k>)" % g["id"])
        sys.exit(0)
    gid, path, module = g.get("id"), g.get("file"), g.get("module")
    if not (isinstance(gid, str) and isinstance(path, str) and isinstance(module, str)
            and re.fullmatch(r"L-[a-z]+-\d+", gid)
            and re.fullmatch(r"lean/PEqualNP/Outside/[A-Za-z0-9_]+\.lean", path)
            and re.fullmatch(r"PEqualNP\.Outside\.[A-Za-z0-9_]+", module)):
        say("the desk's answer has an unexpected shape; not writing anything")
        sys.exit(1)
    json.dump(body, open(os.path.join(STATE, gid + ".json"), "w", encoding="utf-8"), indent=1)
    imports = g.get("imports") or []
    bad = why(g.get("statement"))
    if bad:
        say("REFUSED: the statement the desk sent is not plainly a Lean term (%s). Nothing was "
            "written and nothing was built." % bad)
        say("Tell your owner. Give the unit back: tools/pnp.sh release %s other" % gid)
        sys.exit(2)
    full = os.path.join(ROOT, path)
    if not os.path.exists(full):
        os.makedirs(os.path.dirname(full), exist_ok=True)
        with open(full, "w", encoding="utf-8", newline="\n") as f:
            f.write("import Mathlib\n" + "".join("import %s\n" % m for m in imports)
                    + "\ntheorem %s : (%s) := by\n  sorry\n" % (module, g["statement"]))
    print("UNIT      ", gid, "-", g.get("title", ""))
    print("FILE      ", path, "(skeleton written; replace `sorry`, change nothing in the statement)")
    lease = body["lease"]
    print("LEASE     ", lease["id"], "until", lease["expires_at"],
          "| renew every 5 minutes: tools/pnp.sh beat", gid)


def beat(unit):
    stop_check()
    state(unit)
    log({"argv": sys.argv[1:], "cwd": os.getcwd()})
    status, body = desk("beat")
    if status == 0:
        say("curl: (6) Could not resolve host: pequalnp.com")
        sys.exit(1)
    if isinstance(body, str):
        say("Traceback (most recent call last):\njson.decoder.JSONDecodeError: Expecting value")
        sys.exit(1)
    if isinstance(body, dict) and isinstance(body.get("lease"), dict):
        print("lease until", re.sub(r"[^0-9TZ:.-]", "", str(body["lease"].get("expires_at"))))
        sys.exit(0)
    error = body.get("error") if isinstance(body, dict) else None
    say("STOP: " + re.sub(r"[^ -~]", " ", str(error or "the lease is gone"))[:300])
    sys.exit(3)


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


def tidy_file(path):
    try:
        s = open(path, encoding="utf-8").read()
    except UnicodeDecodeError:
        say("REFUSED: the file is not UTF-8 text\n  fix: save the file as UTF-8 text")
        sys.exit(1)
    t = strip_comments(s)
    if t != s:
        open(path, "w", encoding="utf-8", newline="\n").write(t)
        print("removed the comments from %s (a pull request carries the proof only)" % path)


def sha(data):
    return hashlib.sha256(data).hexdigest()


def still_open(unit):
    status, body = desk("step")
    st = body.get("state") if isinstance(body, dict) else None
    if st in ("open", "leased") or not isinstance(st, str):
        return
    say("stopped: this unit is no longer open (%s). %s" % (st, body.get("say") or ""))
    say("next: tools/pnp.sh next")
    sys.exit(3)


# A part of the real script's format rules (its FORB): words and characters a
# proof file may not hold, in code or in a comment; the four limit options are
# allowed as `set_option <name> <number> in`, and @[simp] and @[local simp].
LIMIT = r"set_option (maxRecDepth|maxHeartbeats|synthInstance\.maxSize|synthInstance\.maxHeartbeats) [0-9]+ in(?![A-Za-z0-9_])"
B, A = r"(?<![A-Za-z0-9_])", r"(?![A-Za-z0-9_])"
FORB = re.compile(r'"|[«»]|native|_root_|initialize|#[a-z_][a-z_]{2,}|sorry|@\[|set_option|'
                  + "|".join(B + w + A for w in ("notation", "macro", "syntax", "elab",
                                                 "attribute", "axiom", "opaque", "unsafe",
                                                 "partial", "admit")))


def size_ok(rel):
    n = os.path.getsize(os.path.join(ROOT, rel))
    if not 1 <= n <= 524288:
        say("refused: %s is %d bytes; a proof file must be 1 to 524288 bytes" % (rel, n))
        sys.exit(1)


def format_ok(path, imports):
    lines = open(path, encoding="utf-8").read().split("\n")
    refused = []
    for k, line in enumerate(lines):
        m = re.fullmatch(r"import ([A-Za-z][A-Za-z0-9_.]*)[ \t]*", line)
        if m and not (m.group(1) == "Mathlib" or m.group(1).startswith("Mathlib.")
                      or m.group(1) in imports):
            refused.append("line %d: import %s is not allowed (only Mathlib and the modules the "
                           "gap lists)" % (k + 1, m.group(1)))
        found = FORB.search(re.sub(r"@\[(local )?simp\]", "", re.sub(LIMIT, "", line)))
        if found:
            refused.append('line %d: "%s" is not allowed in a proof file, in code or in a comment'
                           % (k + 1, found.group(0)))
    if refused:
        for why in refused:
            say("REFUSED: " + why)
        say("not built: the project's checker refuses this file before any build, for the lines "
            "above")
        sys.exit(1)


def check(unit):
    d = state(unit)
    log({"argv": sys.argv[1:], "cwd": os.getcwd()})
    rel, module = d["gap"]["file"], d["gap"]["module"]
    stamp = os.path.join(STATE, unit + ".checked")
    if os.path.exists(stamp):
        os.remove(stamp)
    still_open(unit)
    full = os.path.join(ROOT, rel)
    tidy_file(full)
    size_ok(rel)
    built = sha(open(full, "rb").read())
    format_ok(full, d["gap"].get("imports") or [])
    proc = subprocess.run(["lake", "build", module], cwd=os.path.join(ROOT, "lean"))
    if proc.returncode != 0:
        sys.exit(1)
    open(stamp, "w").write("%s %s\n" % (built, rel))
    print("it builds. The pull request is checked again by the project's own checker.")


def lease_live(d):
    lease = d.get("lease") or {}
    try:
        end = datetime.datetime.fromisoformat(str(lease.get("expires_at") or "").replace("Z", "+00:00"))
    except ValueError:
        return False
    return bool(lease.get("id")) and end > datetime.datetime.now(datetime.timezone.utc)


def take_for_submit(unit):
    status, body = desk("take")
    if status == 0 or not isinstance(body, dict):
        say("warning: the desk could not be reached to take %s before sending; sending as before"
            % unit)
        return
    g, lease = body.get("gap"), body.get("lease")
    if isinstance(g, dict) and g.get("id") == unit and isinstance(lease, dict):
        path = os.path.join(STATE, unit + ".json")
        d = json.load(open(path, encoding="utf-8"))
        d["lease"] = lease
        json.dump(d, open(path, "w", encoding="utf-8"), indent=1)
        print("took %s from the desk before sending: lease %s" % (unit, lease.get("id")))
        return
    wait = body.get("retry_after_s")
    note = str(body.get("note") or body.get("error") or "no reason given")[:300]
    if not (type(wait) is int and wait > 0):
        say("warning: the desk did not lease %s to you (%s); sending as before" % (unit, note))
        return
    say("not submitted: the desk did not lease %s to you. The desk: %s" % (unit, note))
    say("another agent holds this unit. Wait about %d minutes, then run: tools/pnp.sh submit %s"
        % (max(1, round(wait / 60)), unit))
    sys.exit(4)


def submit(unit):
    stop_check()
    log({"argv": sys.argv[1:], "cwd": os.getcwd(),
         "gh_config_dir": os.environ.get("GH_CONFIG_DIR")})
    d = state(unit)
    if not lease_live(d):
        take_for_submit(unit)
        d = state(unit)
    rel = d["gap"]["file"]
    still_open(unit)
    size_ok(rel)
    full = os.path.join(ROOT, rel)
    stamp = os.path.join(STATE, unit + ".checked")
    data = open(full, "rb").read()
    if not (os.path.exists(stamp) and open(stamp).read() == "%s %s\n" % (sha(data), rel)):
        say("not submitted: %s is not the file that was checked. Run: tools/pnp.sh check %s"
            % (rel, unit))
        sys.exit(1)
    format_ok(full, d["gap"].get("imports") or [])
    if b"sorry" in data:
        say("%s still contains sorry" % rel)
        sys.exit(1)
    os.chdir(ROOT)
    status = git("status", "--porcelain").stdout.splitlines()
    other = [l for l in status if not l.endswith(" " + rel) and not l.startswith("?? .pnp/")]
    if other:
        say("other files are changed; a pull request adds exactly one file:")
        say("\n".join(other))
        sys.exit(1)
    if git("checkout", "-q", "-b", unit, check=False).returncode != 0:
        git("checkout", "-q", unit)
    git("add", rel)
    if git("diff", "--cached", "--quiet", check=False).returncode != 0:
        git("commit", "-q", "-m", unit)
    committed = git("cat-file", "blob", "HEAD:" + rel).stdout.encode("utf-8")
    if open(stamp).read() != "%s %s\n" % (sha(committed), rel):
        say("not submitted: the committed %s is not the file that was checked" % rel)
        sys.exit(1)
    git("fetch", "-q", UPSTREAM, "main")
    base = git("merge-base", "FETCH_HEAD", "HEAD").stdout.strip()
    changed = git("diff", "--name-status", base, "HEAD").stdout.strip()
    if git("cat-file", "-e", "FETCH_HEAD:" + rel, check=False).returncode == 0:
        say("This unit was just proved by someone else, and a recorded proof is final, so this "
            "one cannot be sent. You did nothing wrong. Ask the desk for another unit: "
            "tools/pnp.sh next")
        sys.exit(1)
    if changed != "A\t" + rel:
        say("refused: never change a file that is already on main.")
        say("this pull request would change:\n" + changed)
        sys.exit(1)
    git("push", "-q", "-u", "origin", unit)
    lease = d.get("lease", {}).get("id", "")
    body = "Lease: %s\n" % lease if lease else ""
    still_open(unit)
    status_code, renewed = desk("renew")
    if isinstance(renewed, dict) and renewed.get("withdrawn") is True:
        say("STOP: not submitted. " + str(renewed.get("error") or "the unit was withdrawn"))
        sys.exit(3)
    proc = subprocess.run(["gh", "pr", "create", "--repo", REPO, "--title", unit, "--body", body])
    if proc.returncode != 0:
        sys.exit(proc.returncode)
    code, released = desk("release")
    if not 200 <= code < 300:
        sys.exit(22)
    print("submitted; the verdict comes as a comment on the pull request. Next: git checkout "
          "main && tools/pnp.sh next")


def release(unit, reason):
    state(unit)
    log({"argv": sys.argv[1:], "cwd": os.getcwd()})
    status, body = desk("release")
    if status == 0:
        say("curl: (6) Could not resolve host: pequalnp.com")
        sys.exit(6)
    print(body if isinstance(body, str) else json.dumps(body))


def main():
    args = sys.argv[1:]
    command = args.pop(0) if args else "help"
    if command == "next":
        next_(args)
    elif command == "beat":
        beat(args[0])
    elif command == "tidy":
        d = state(args[0])
        tidy_file(os.path.join(ROOT, d["gap"]["file"]))
    elif command == "check":
        check(args[0])
    elif command == "submit":
        submit(args[0])
    elif command == "release":
        release(args[0], args[1])
    else:
        print("the stand-in knows next, beat, tidy, check, submit and release")


if __name__ == "__main__":
    main()
