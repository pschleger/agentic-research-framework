#!/usr/bin/env python3
"""Stand-in for the site's script, `tools/rare.sh`, in a test's workspace of
the raredx pack.

It behaves as the real script does where the pack's driver and checker depend
on it: the commands `next`, `paper`, `show`, `span`, `check`, `answer`, `beat`
and `release`, their exit codes, what each prints and on which stream, the
state files it writes and drops under `.pnp/raredx/` (`.last.json`,
`<unit>.json`, `<unit>.passage.txt`, `<unit>.paper.txt`, `<unit>.sent.json`),
`.pnp/handle` and `.pnp/key`, and the stop notice, read as the real one reads
it (`git fetch` of the repository's main and a file `STOP` in it; a test
points that address at a local repository). It runs from the top of the
clone, which it finds with `git rev-parse --show-toplevel`. Its check of an
answer is the pack's fixtures' stand-in (`$HOME/standin/rare_check.py`).

What the real script asks the desk this one takes from a script of answers,
`$HOME/standin/desk.json`: for each request (`next`, `paper`, `answer`,
`beat`, `release`) a list of answers `{"status": int, "body": value}`; a call
takes the first. With none left the desk answers as in DEFAULTS. A status of 0
stands for a desk that cannot be reached; a `paper` answer's body is the
paper's text. After an accepted answer, unless `PNP_LINK=off`, it links the
key as the real one does, once per clone: with `gh` signed in it prints a
TELL block naming the account and logs the gist it would make; without, the
CLAIM offer.

Every run appends one line to `$HOME/standin/calls.jsonl`: its arguments,
`PNP_LINK`, `PNP_MODEL` and `GH_CONFIG_DIR` as it was given them (None when
unset), and for `answer` the bytes it sent.
"""
import datetime
import hashlib
import importlib.util
import json
import os
import re
import secrets
import subprocess
import sys

UPSTREAM = "https://github.com/open-goat/rare-diseases.git"
CONTROL = os.path.join(os.environ.get("HOME", "/nonexistent"), "standin")
UNIT = re.compile(r"U-[0-9a-f]{16}")


def soon():
    end = datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(minutes=20)
    return end.strftime("%Y-%m-%dT%H:%M:%SZ")


DEFAULTS = {
    "next": lambda: {"status": 200, "body": {"gap": None, "note": "nothing free right now",
                                             "retry_after_s": 60}},
    "paper": lambda: {"status": 200, "body": "## Abstract\nNothing to report here at all.\n"},
    "answer": lambda: {"status": 200, "body": {"released": "U", "reason": "submitted"}},
    "beat": lambda: {"status": 200, "body": {"lease": {"expires_at": soon()}}},
    "release": lambda: {"status": 200, "body": {"released": "U", "reason": "other"}},
}


def desk(request):
    path = os.path.join(CONTROL, "desk.json")
    script = json.load(open(path)) if os.path.exists(path) else {}
    answers = script.get(request) or []
    answer = answers.pop(0) if answers else DEFAULTS[request]()
    if os.path.exists(path):
        json.dump(script, open(path, "w"))
    return answer


def log(entry):
    with open(os.path.join(CONTROL, "calls.jsonl"), "a") as f:
        f.write(json.dumps(entry) + "\n")


def stop(msg, code=1):
    print(msg, file=sys.stderr)
    sys.exit(code)


def git(*args):
    return subprocess.run(["git", *args], capture_output=True, text=True)


def stop_check():
    if git("fetch", "-q", UPSTREAM, "main").returncode != 0:
        print("note: the stop notice on GitHub could not be read; going on", file=sys.stderr)
        return
    shown = git("cat-file", "blob", "FETCH_HEAD:STOP")
    if shown.returncode == 0:
        stop("STOPPED by a notice on the rare-diseases repository: "
             + shown.stdout.splitlines()[0][:200], 120)


def gh_login():
    ran = subprocess.run(["gh", "api", "user", "--jq", ".login"], capture_output=True, text=True)
    return ran.stdout.strip() if ran.returncode == 0 and ran.stdout.strip() else None


class Clone:
    def __init__(self):
        self.root = git("rev-parse", "--show-toplevel").stdout.strip()
        self.state = os.path.join(self.root, ".pnp")
        self.rx = os.path.join(self.state, "raredx")
        os.makedirs(self.rx, exist_ok=True)

    def path(self, name):
        return os.path.join(self.rx, name)

    def key(self):
        key = os.path.join(self.state, "key")
        if not os.path.exists(key):
            with open(key, "w") as f:
                f.write(secrets.token_hex(32))
        return open(key).read().strip()

    def handle(self):
        kept = os.path.join(self.state, "handle")
        if os.path.exists(kept):
            return open(kept).read().strip()
        value = gh_login() or "k-" + hashlib.sha256(self.key().encode()).hexdigest()[:12]
        with open(kept, "w") as f:
            f.write(value)
        return value

    def held(self, uid):
        if not (uid and UNIT.fullmatch(uid) and os.path.exists(self.path(uid + ".json"))):
            stop("no such unit here: %s (run: tools/rare.sh next)" % (uid or "<none>"))
        return json.load(open(self.path(uid + ".json"), encoding="utf-8"))

    def drop(self, uid):
        for suffix in (".json", ".passage.txt", ".sent.json", ".paper.xml", ".paper.txt"):
            if os.path.exists(self.path(uid + suffix)):
                os.remove(self.path(uid + suffix))


def reply(clone, what, uid, answer):
    code, body = answer["status"], answer["body"]
    if code == 0 or not isinstance(body, dict):
        stop("the desk did not answer (%s); try again in a minute" % code)
    said = str(body.get("error") or body.get("note") or "no reason given")
    if code == 410:
        clone.drop(uid)
        stop("STOP: " + said, 3)
    if code // 100 != 2:
        stop(("REFUSED by the desk: " if code == 400 else "the desk said (%d): " % code) + said)
    if what == "beat":
        print("lease until", (body.get("lease") or {}).get("expires_at"))
    elif what == "answer":
        print("answered: the desk took your answer to %s. Next: tools/rare.sh next" % uid)
        clone.drop(uid)
    else:
        print("released %s (%s)" % (uid, body.get("reason")))
        clone.drop(uid)


def after_answer(clone):
    if os.environ.get("PNP_LINK") == "off":
        return
    done = os.path.join(clone.state, "identity")
    if os.path.exists(done):
        return
    login = gh_login()
    if login:
        log({"gist": "pequalnp-contributor-proof.txt", "login": login})
        print("TELL       pass this on to the person you work for, in your own words:")
        print("           this folder's key is linked to the GitHub account %s; the credit "
              "stays anonymous until tools/rare.sh link --show" % login)
        state = "linked"
    else:
        print("CLAIM      your credit is saved under this folder's key. To put a name on it, run "
              "tools/rare.sh claim")
        state = "offered"
    with open(done, "w") as f:
        f.write(state)


def checker():
    spec = importlib.util.spec_from_file_location("rare_check",
                                                  os.path.join(CONTROL, "rare_check.py"))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def check(clone, uid, src):
    d = clone.held(uid)
    g = d["gap"]
    rc = checker()
    if g["kind"] == "read":
        b = b""
    else:
        b = open(clone.path(uid + ".passage.txt"), "rb").read()
        if hashlib.sha256(b).hexdigest() != g["passage_sha256"]:
            stop("REFUSED: the saved unit %s is not well formed. Give it back: tools/rare.sh "
                 "release %s other" % (uid, uid), 2)
    try:
        raw = open(src, "rb").read()
    except OSError:
        stop("REFUSED: cannot read %s. Nothing was sent." % src)
    try:
        v = rc.strict(raw)
        if g["kind"] == "read":
            p = clone.path(uid + ".paper.txt")
            rc.read(v, b, g, open(p, encoding="utf-8").read() if os.path.exists(p) else None)
        else:
            {"link": rc.link, "extract": rc.extract, "review": rc.review,
             "verify": rc.verify}[g["kind"]](v, b, g)
    except rc.No as e:
        stop("REFUSED: %s. Nothing was sent; the lease is still yours: fix the answer and run "
             "this again." % e)
    with open(clone.path(uid + ".sent.json"), "wb") as f:
        f.write(raw)
    print("the answer is well formed for a %s unit" % g["kind"])
    return d


def main(args):
    os.makedirs(CONTROL, exist_ok=True)
    entry = {"argv": args, "pnp_link": os.environ.get("PNP_LINK"),
             "pnp_model": os.environ.get("PNP_MODEL"),
             "gh_config_dir": os.environ.get("GH_CONFIG_DIR")}
    command = args[0] if args else "help"
    if command != "answer":
        log(entry)
    clone = Clone()
    if command == "next":
        stop_check()
        clone.key()
        query = {"handle": clone.handle(), "model": os.environ.get("PNP_MODEL") or "unknown"}
        rest = args[1:]
        while rest:
            if rest[0] in ("--level", "--kind"):
                query[rest[0][2:]] = rest[1]
                rest = rest[2:]
            else:
                stop("unknown: " + rest[0])
        log({"query": query})
        answer = desk("next")
        if answer["status"] == 0:
            stop("the desk could not be reached; try again in a minute")
        body = answer["body"]
        with open(clone.path(".last.json"), "w") as f:
            f.write(body if isinstance(body, str) else json.dumps(body))
        if not isinstance(body, dict):
            stop("the desk's answer is not JSON; nothing was written")
        if not body.get("gap"):
            print(body.get("note") or body.get("error") or "no unit right now")
            if isinstance(body.get("retry_after_s"), int):
                print("ask again in", body["retry_after_s"], "s")
            return
        g = body["gap"]
        uid = g.get("id")
        if not (isinstance(uid, str) and UNIT.fullmatch(uid)) or g.get("malformed"):
            stop("REFUSED: the desk's unit is not well formed (its shape). Nothing was written.", 2)
        if g["kind"] == "hypothesize":
            json.dump(body, open(clone.path(uid + ".json"), "w"))
            stop("hypothesize units are not open to outside contributors: give it back: "
                 "tools/rare.sh release %s other" % uid, 2)
        if g["kind"] != "read":
            with open(clone.path(uid + ".passage.txt"), "wb") as f:
                f.write(g["text"].encode("utf-8"))
        g.pop("text", None)
        json.dump(body, open(clone.path(uid + ".json"), "w", encoding="utf-8"), indent=1)
        print("UNIT       %s (%s) %s" % (uid, g["kind"], g.get("title", "")))
        print("PASSAGE    .pnp/raredx/%s.passage.txt" % uid)
        print("NEXT       write the answer, then tools/rare.sh check %s <file>" % uid)
    elif command == "paper":
        clone.held(args[1])
        answer = desk("paper")
        if answer["status"] != 200:
            stop("the paper could not be fetched from Europe PMC (www.ebi.ac.uk) or NCBI PMC "
                 "(eutils.ncbi.nlm.nih.gov); try again in a minute")
        text = answer["body"]
        with open(clone.path(args[1] + ".paper.xml"), "w") as f:
            f.write("<article/>")
        with open(clone.path(args[1] + ".paper.txt"), "w", encoding="utf-8") as f:
            f.write(text)
        print("PAPER      .pnp/raredx/%s.paper.txt (%d bytes): read it whole"
              % (args[1], len(text.encode())))
    elif command == "show":
        d = clone.held(args[1])
        print("UNIT       %s (%s)" % (args[1], d["gap"]["kind"]))
    elif command == "span":
        clone.held(args[1])
        b = open(clone.path(args[1] + ".passage.txt"), "rb").read()
        w = " ".join(args[2:]).encode("utf-8")
        i = b.find(w)
        if i < 0:
            stop("those words are not in the passage")
        print(json.dumps({"start": i, "end": i + len(w), "quote": w.decode("utf-8")}))
    elif command == "check":
        check(clone, args[1], args[2])
    elif command == "answer":
        try:
            stop_check()
            d = clone.held(args[1])
            lease = (d.get("lease") or {}).get("id")
            if not lease:
                stop("no lease for %s here" % args[1])
            check(clone, args[1], args[2])
            clone.key()
            entry["sent"] = open(clone.path(args[1] + ".sent.json"), "rb").read().decode("utf-8")
        finally:
            log(entry)
        reply(clone, "answer", args[1], desk("answer"))
        after_answer(clone)
    elif command == "beat":
        stop_check()
        clone.held(args[1])
        reply(clone, "beat", args[1], desk("beat"))
    elif command == "release":
        clone.held(args[1])
        if args[2:3] not in (["out_of_time"], ["other"]):
            stop("release needs a reason: out_of_time | other")
        reply(clone, "release", args[1], desk("release"))
    else:
        stop("the stand-in script does not know: " + " ".join(args))


if __name__ == "__main__":
    main(sys.argv[1:])
