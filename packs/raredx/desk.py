#!/usr/bin/env python3
"""The raredx pack's source of units, publish step and precondition: a driver
for the site's own client, `tools/rare.sh`, in the owner's clone of
open-goat/rare-diseases (the workspace). See SPEC.md.

    desk.py precondition --workspace W
    desk.py next         --workspace W --level warmup|solid|hard|open --kind any|link|...
    desk.py beat         --workspace W --unit U
    desk.py release      --workspace W --unit U --reason out_of_time|other
    desk.py publish      --workspace W --unit U --candidate FILE

Each command prints exactly one JSON object on standard output, in the form
the framework's protocol for that command takes, and nothing else; what the
programs it runs print is captured and quoted in that object.

The script is run, never sourced, as an argv list without a shell, from the
top of the clone, with `PNP_LINK=off` unless the clone's own configuration
holds `arf.raredx.link = on`. Every program runs in this program's process
group, with a time limit cut to what is left of the command's BUDGET_S; a
program over its limit is sent SIGTERM with its whole group, which this
program ignores for that moment, and is killed STOP_WAIT_S later. A call of
the script that reaches the desk starts at least PAUSE_S after the last one
any command of the pack made (`pace`). The only text from the desk that
reaches a command line is a unit's ID, after it matches the pack's pattern.

The pack's own records are kept under `.pnp/arf-raredx/` in the clone (which
git ignores): when the last call to the desk was made, and for each unit
whose answer was sent, or whose sending had an unknown outcome, the SHA-256
of the bytes, so that an answer is sent at most once.
"""
import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import signal
import subprocess
import sys
import time
import unicodedata

UPSTREAM_REPO = "open-goat/rare-diseases"
UPSTREAM_URL = "https://github.com/open-goat/rare-diseases.git"
LINK_KEY = "arf.raredx.link"
PAUSE_S = 3            # between two calls that reach the desk: one request every three seconds

# Time limits, in seconds: each program's, and each command's in all. Every
# program's limit is cut to what is left of its command's BUDGET_S, which is
# below the limit pack.toml gives the command. The clone measured 7 MB and 35
# tracked files (a shallow clone in 1 s, git status in 0.07 s); the script's
# own limits are named beside each.
GIT_S = 15             # a git command that reads refs, configuration or a few objects
GIT_TREE_S = 30        # one that walks the tracked files: status, checkout, a fast-forward
FETCH_S = 180          # git fetch of the repository's main: the id tables (MBs) change daily
GH_S = 30              # gh api user
NEXT_S = 180           # the script's next: stop notice 15 + gh + desk 30 + pins 15 + python
PAPER_S = 300          # the script's paper: Europe PMC 60 + NCBI PMC 60 + parsing up to 20 MB
BEAT_S = 120           # the script's beat: stop notice 15 + desk 30
RELEASE_S = 90         # the script's release: desk 30
ANSWER_S = 400         # the script's answer: stop notice 15 + check + desk 30, and with the
                       # link on, four calls of the identity door (30 each) and gh gist create
GIT_CALLS_NEXT = 6     # git commands of each kind next runs at most, the fetch aside
GIT_TREE_CALLS_NEXT = 3
GIT_CALLS_PRECONDITION = 4
GIT_CALLS_RELEASE = 2
GIT_CALLS_PUBLISH = 2
STOP_WAIT_S = 3        # between SIGTERM and the kill of a program over its limit
BUDGET_S = {"precondition": 100, "next": 1100, "beat": 160, "release": 160, "publish": 480}
DEADLINE = None        # time.monotonic() by which the command's programs have ended
LINK = None            # the owner's choice on linking, read by `environment`

LEVELS = ("warmup", "solid", "hard", "open")
KINDS = ("link", "extract", "review", "verify", "read")
REASONS = ("out_of_time", "other")

# The forms the pack declares in pack.toml, [source] id and [source.params].
UNIT = re.compile(r"U-[0-9a-f]{16}")
LEVEL = re.compile(r"[a-z_]{1,20}")
POINTS = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,6})?")
LEASE = re.compile(r"[A-Za-z0-9-]{1,64}")
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,9})?)?"
                       r"(?:Z|[+-][0-9]{2}:[0-9]{2})")
ORIGIN = (re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?"),
          re.compile(r"git@github\.com:([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?"),
          re.compile(r"ssh://git@github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?"))

TOOLS = (("git", "install git: https://git-scm.com"),
         ("curl", "install curl with the system's package manager"),
         ("python3", "install Python 3: https://www.python.org"),
         ("bash", "install bash with the system's package manager"))
TAIL = 3000  # the most characters of a program's output an answer quotes


class Problem(Exception):
    """A command cannot do what it was asked; its answer names why."""


# ---- running programs --------------------------------------------------------
class Ran:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err

    def text(self):
        return tail((self.out + "\n" + self.err).strip())


def left(limit):
    """`limit`, cut to what is left of the command's budget."""
    return limit if DEADLINE is None else min(limit, DEADLINE - time.monotonic())


def kill_tree(proc):
    """Stop a program over its limit and every process it started. They are
    all in this program's process group; when this program leads that group,
    as it does when the service runs it, the group is sent SIGTERM, which this
    program ignores for that moment. The program is killed STOP_WAIT_S later
    if it has not ended."""
    if os.getpgrp() == os.getpid():
        before = signal.signal(signal.SIGTERM, signal.SIG_IGN)
        try:
            os.killpg(os.getpgrp(), signal.SIGTERM)
        except OSError:
            pass
        finally:
            signal.signal(signal.SIGTERM, before)
    try:
        proc.wait(timeout=STOP_WAIT_S)
    except subprocess.TimeoutExpired:
        pass
    try:
        proc.kill()
    except OSError:
        pass


def run(argv, cwd, env, timeout):
    """Run `argv` without a shell, in this program's process group, with no
    standard input. Its exit code is None when it could not be started or did
    not finish within `timeout` seconds or the command's budget; it is then
    stopped with every process it started."""
    timeout = left(timeout)
    if timeout <= 0:
        return Ran(None, "", "%s was not started: the command's time is up" % argv[0])
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        return Ran(None, "", "%s could not be started: %s" % (argv[0], exc))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        kill_tree(proc)
        try:
            out, err = proc.communicate(timeout=5)
        except (subprocess.TimeoutExpired, ValueError):
            out, err = b"", b""
        return Ran(None, out.decode("utf-8", "replace"),
                   err.decode("utf-8", "replace") + "\n%s did not finish within %d s"
                   % (os.path.basename(argv[0]), timeout))
    return Ran(proc.returncode, out.decode("utf-8", "replace"), err.decode("utf-8", "replace"))


def clean(value, limit=TAIL):
    """Text from the desk or a program, without control or format characters
    other than line breaks, cut to `limit` characters."""
    value = value if isinstance(value, str) else json.dumps(value)
    kept = "".join(c for c in value if c == "\n"
                   or unicodedata.category(c) not in ("Cc", "Cf", "Zl", "Zp", "Co"))
    return kept[:limit]


def tail(text, limit=TAIL):
    text = clean(text, len(text))
    return text if len(text) <= limit else "[...] " + text[-limit:]


# git's configuration for every program, given through the environment, which
# git reads after the system's, the global and the clone's: no hooks, no
# file-system monitor or untracked cache, no automatic maintenance, and no
# credential helper (the repository is public: every fetch is anonymous).
GIT_CONFIG = (("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"),
              ("core.untrackedCache", "false"), ("gc.auto", "0"),
              ("maintenance.auto", "false"), ("credential.helper", ""))


def environment(ws):
    """The environment of every program this driver runs: PNP_LINK=off unless
    the clone's own configuration holds `arf.raredx.link = on`, which leaves
    it unset."""
    env = dict(os.environ)
    gh = os.path.join(os.path.dirname(ws), "gh")
    if os.path.isdir(gh):
        env["GH_CONFIG_DIR"] = gh
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = str(len(GIT_CONFIG))
    for i, (key, value) in enumerate(GIT_CONFIG):
        env["GIT_CONFIG_KEY_%d" % i], env["GIT_CONFIG_VALUE_%d" % i] = key, value
    env.pop("PNP_LINK", None)
    global LINK
    LINK = link_setting(ws, env)
    if LINK != "on":
        env["PNP_LINK"] = "off"
    return env


def link_setting(ws, env):
    """The owner's choice on linking, from the clone's own configuration:
    "on", "off", or None when it is not chosen."""
    ran = git(ws, env, "config", "--local", "--get", LINK_KEY)
    value = ran.out.strip() if ran.code == 0 else ""
    return value if value in ("on", "off") else (None if not value else "off")


def git(ws, env, *args, timeout=GIT_S):
    return run(["git", "-C", ws, *args], ws, env, timeout)


def sha256_bytes(data):
    return hashlib.sha256(data).hexdigest()


def sha256_file(path):
    with open(path, "rb") as f:
        return sha256_bytes(f.read())


def now():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# ---- the workspace -----------------------------------------------------------
def clone(ws, env):
    """Refuse unless `ws` is the top of a git clone."""
    if not os.path.isdir(ws):
        raise Problem("there is no workspace at %s: clone the repository there (git clone "
                      "https://github.com/%s %s)" % (ws, UPSTREAM_REPO, ws))
    top = git(ws, env, "rev-parse", "--show-toplevel")
    if top.code != 0 or os.path.realpath(top.out.strip()) != os.path.realpath(ws):
        raise Problem("the workspace %s is not the top of a git clone: %s" % (ws, top.text()))


def origin_problem(ws, env):
    """Why `origin` is not open-goat/rare-diseases on GitHub; None when it is."""
    ran = git(ws, env, "remote", "get-url", "origin")
    url = ran.out.strip()
    for form in ORIGIN:
        m = form.fullmatch(url)
        if m and ("%s/%s" % (m.group(1), m.group(2))).lower() == UPSTREAM_REPO:
            return None
    return ("the clone's origin is %r, not https://github.com/%s; the workspace is a plain clone "
            "of that repository (git clone https://github.com/%s)"
            % (clean(url, 200) or "not set", UPSTREAM_REPO, UPSTREAM_REPO))


def differing(ws, env):
    """The paths in which the working tree differs from HEAD, untracked files
    included, `.pnp/` aside."""
    ran = git(ws, env, "status", "--porcelain=v1", "-z", "--untracked-files=all",
              timeout=GIT_TREE_S)
    if ran.code != 0:
        raise Problem("git status failed in the workspace: " + ran.text())
    fields, paths, i = ran.out.split("\0"), set(), 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if len(field) < 4:
            continue
        paths.add(field[3:])
        if "R" in field[:2] or "C" in field[:2]:
            paths.add(fields[i])
            i += 1
    return sorted(p for p in paths if not p.startswith(".pnp/"))


def script(ws):
    path = os.path.join(ws, "tools", "rare.sh")
    if not os.path.isfile(path):
        raise Problem("the workspace has no tools/rare.sh; is it a clone of %s?" % UPSTREAM_REPO)
    return path


def state_dir(ws):
    return os.path.join(ws, ".pnp", "raredx")


def own_dir(ws):
    folder = os.path.join(ws, ".pnp", "arf-raredx")
    os.makedirs(folder, exist_ok=True)
    return folder


def read_state(ws, unit):
    """The script's state file for a unit, `.pnp/raredx/<unit>.json`; None
    when there is none or it holds no unit."""
    try:
        with open(os.path.join(state_dir(ws), unit + ".json"), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) and isinstance(d.get("gap"), dict) else None


def commit(ws, env):
    ran = git(ws, env, "rev-parse", "HEAD")
    if ran.code != 0:
        raise Problem("the workspace's commit cannot be read: " + ran.text())
    return ran.out.strip()


def gh_login(ws, env):
    """The login gh is signed in as, or None (gh is optional for the script)."""
    if shutil.which("gh", path=env.get("PATH", os.defpath)) is None:
        return None
    ran = run(["gh", "api", "user", "--jq", ".login"], ws if os.path.isdir(ws) else None,
              env, GH_S)
    login = ran.out.strip()
    return login if ran.code == 0 and LOGIN.fullmatch(login) else None


def handle_of(ws):
    """The handle the script has kept in `.pnp/handle`, or None."""
    try:
        with open(os.path.join(ws, ".pnp", "handle"), encoding="utf-8") as f:
            value = f.read(64).strip()
    except OSError:
        return None
    return value if LOGIN.fullmatch(value) else None


def account(ws, env):
    """The handle the desk sees and the login gh acts as, and why they do not
    agree (None when they do). The script keeps the handle it first used in
    `.pnp/handle` and sends it with every next; without that file it uses the
    gh login, and without gh one made from the key (`k-...`)."""
    login, kept = gh_login(ws, env), handle_of(ws)
    if kept is None:
        handle = login or "made by the script from the clone's key (k-...)"
    else:
        handle = kept
    problem = None
    if kept is not None and login is not None and not kept.startswith("k-") \
            and kept.lower() != login.lower():
        problem = ("the clone answers as %s (.pnp/handle), and gh acts as %s; one handle a "
                   "clone: move .pnp/handle away for the script to take %s, or sign gh in as %s"
                   % (kept, login, login, kept))
    return handle, login, problem


# ---- pacing the desk ---------------------------------------------------------
def pace(ws):
    """Wait until PAUSE_S has passed since the last call to the desk any
    command of the pack made."""
    try:
        with open(os.path.join(own_dir(ws), "desk-at"), encoding="ascii") as f:
            last = float(f.read().strip())
    except (OSError, ValueError):
        return
    wait = PAUSE_S - (time.time() - last)
    if wait > 0:
        time.sleep(min(wait, PAUSE_S))


def paced(ws):
    """Record that a call to the desk was made now."""
    with open(os.path.join(own_dir(ws), "desk-at"), "w", encoding="ascii") as f:
        f.write("%.3f" % time.time())


def to_desk(ws, env, args, timeout):
    """Run the script for a call that reaches the desk, paced."""
    pace(ws)
    try:
        return run([script(ws), *args], ws, env, timeout)
    finally:
        paced(ws)


def stop_line(ran):
    return next((l for l in ran.err.splitlines() if l.startswith("STOP")), ran.text())


# ---- precondition ------------------------------------------------------------
AGREE = (
    "Model usage: the run uses the owner's own model usage, which may cost them money; "
    "pequalnp.com charges nothing and pays nothing. The run takes unit after unit until the "
    "owner ends it.",
    "What is sent to pequalnp.com: the handle (%(handle)s), the model name `unknown` (the pack "
    "gives none), each answer, the reason of each unit handed back, and the contributor key "
    "from .pnp/key as the x-rd-key header with each next and answer (the site keeps only its "
    "sha256). The desk sees the IP address the requests come from and keeps a daily hash of "
    "it. The script also reads the stop notice on github.com and the desk's id-table status on "
    "data.pequalnp.com, and for a READ unit fetches the paper from Europe PMC or NCBI PMC "
    "(nothing sent but the request).",
    "What becomes public: the work, under an anonymous name made from the key (such as Amber "
    "Heron), never under the handle until the owner links the key and chooses to show a name; "
    "never the key; answers are never shown raw.",
    "Licence: the answers are contributed under CC BY-SA 4.0, like the public map they build.",
    "Not medical advice: the map holds unproven research leads, for researchers.",
    "What is written on the machine: the clone at %(workspace)s and the script's files under "
    ".pnp/ in it, the key in .pnp/key among them. To have the handle or answers removed, or to "
    "report a problem: hello@opengoat.com.",
)

LINK_CHOICE = {
    "name": "link",
    "question": "Shall the site's script link this clone's contributor key to the GitHub "
                "account gh is signed in as?",
    "values": {
        "off": "No gist is made. Credit accrues under the key and shows under an anonymous name "
               "made from it; the owner can link later with tools/rare.sh link in the clone.",
        "on": "After the first accepted answer the script makes one secret gist on the account "
              "gh is signed in as (%(login)s), holding a one-time code, and pequalnp.com reads it "
              "once to link the key to that account. The credit still shows under the anonymous "
              "name until the owner runs tools/rare.sh link --show.",
    },
    "record": ["git", "-C", "%(workspace)s", "config", "--local", LINK_KEY, "<off|on>"],
    "default": "off",
}


def link_choice(ws, login):
    """The open choice on linking, as the precondition names it."""
    values = {k: v % {"login": login or "no account: gh is not signed in"}
              for k, v in LINK_CHOICE["values"].items()}
    return dict(LINK_CHOICE, values=values,
                record=[part % {"workspace": ws} for part in LINK_CHOICE["record"]])


def precondition(ws):
    env = environment(ws)
    problems, notes = [], []
    answer = {"workspace": ws, "gh_config_dir": env.get("GH_CONFIG_DIR"), "notes": notes}
    missing = [{"tool": name, "how": how} for name, how in TOOLS
               if shutil.which(name, path=env.get("PATH", os.defpath)) is None]
    answer["missing_tools"] = missing
    if missing:
        problems.append("missing: " + "; ".join("%s (%s)" % (m["tool"], m["how"])
                                                for m in missing))
    try:
        clone(ws, env)
    except Problem as exc:
        problems.append(str(exc))
        answer["login"] = gh_login(ws, env)
        return answer, problems
    problem = origin_problem(ws, env)
    if problem:
        problems.append(problem)
    handle, login, problem = account(ws, env)
    answer["login"], answer["handle"] = login, handle
    if problem:
        problems.append(problem)
    if login is None:
        notes.append("gh is not installed or not signed in%s: the desk sees a handle made from "
                     "the key, and nothing can be linked"
                     % (" with the configuration in " + env["GH_CONFIG_DIR"]
                        if "GH_CONFIG_DIR" in env else ""))
    elif handle_of(ws) and handle_of(ws).startswith("k-"):
        notes.append("the clone answers under the key's handle %s (.pnp/handle), not as %s"
                     % (handle_of(ws), login))
    try:
        answer["script_sha256"] = sha256_file(script(ws))
    except (Problem, OSError) as exc:
        problems.append(str(exc))
    try:
        answer["commit"] = commit(ws, env)
    except Problem as exc:
        problems.append(str(exc))
    answer["key"] = ("present in .pnp/key" if os.path.exists(os.path.join(ws, ".pnp", "key"))
                     else "made by the script on the first next, in .pnp/key")
    answer["model"] = "unknown"
    link = LINK
    answer["link"] = link or "not chosen"
    answer["open_choices"] = [] if link else [link_choice(ws, login)]
    if not link:
        notes.append("linking is not chosen: until it is, the pack runs the script with "
                     "PNP_LINK=off")
    answer["agree"] = [a % {"handle": handle, "workspace": ws} for a in AGREE]
    return answer, problems


# ---- next --------------------------------------------------------------------
def release_unit(ws, env, unit, reason):
    """Run the script's release; return whether the desk released the unit
    and what was said."""
    ran = to_desk(ws, env, ["release", unit, reason], RELEASE_S)
    if ran.code == 0:
        return True, clean(ran.text(), TAIL)
    if ran.code == 3:
        return False, "the desk says the lease is gone or the unit was withdrawn (410): " \
                      + ran.text()
    return False, "the script's release failed (exit %s): %s" % (ran.code, ran.text())


def handed_back(ws, env, unit, why):
    """Give a unit `next` will not answer with back to the desk, with reason
    `other`, and refuse with `why`."""
    released, said = release_unit(ws, env, unit, "other")
    raise Problem("%s. It was handed back with reason other: %s (the script said: %s)"
                  % (why, "the desk released it" if released
                     else "the desk did not release it, and its lease runs out there", said))


def retry_after(last, said):
    wait = last.get("retry_after_s") if isinstance(last, dict) else None
    if type(wait) is int and 0 <= wait <= 86400:
        return wait
    m = re.search(r"ask again in ([0-9]{1,5}) s", said)
    return int(m.group(1)) if m else 300


def unrecorded(last):
    """What to say of a lease the desk granted in an answer no record holds."""
    lease = last.get("lease") if isinstance(last, dict) else None
    found = lease.get("id") if isinstance(lease, dict) else None
    if isinstance(found, str) and LEASE.fullmatch(found):
        return (" The desk's answer grants lease %s, which no record holds and nothing here can "
                "hand back; it runs out at the desk." % found)
    return ""


def unit_answer(ws, env, unit, level, shown, script_sha, head):
    d = read_state(ws, unit)
    if d is None:
        raise Problem("the script's next exited 0 but left no state file for unit %s" % unit)
    g, lease = d["gap"], d.get("lease")
    terms = lease.get("terms") if isinstance(lease, dict) else None
    terms = terms if isinstance(terms, dict) else {}
    kind = g.get("kind")
    if kind not in KINDS:
        handed_back(ws, env, unit, "the desk handed out unit %s of kind %s, which the pack does "
                    "not take" % (unit, clean(str(kind), 40)))
    if not (isinstance(lease, dict) and isinstance(lease.get("id"), str)
            and LEASE.fullmatch(lease["id"])):
        handed_back(ws, env, unit, "the desk's unit %s has no lease the pack reads" % unit)
    text = {"kind": kind, "title": clean(g.get("title") or "", 400), "shown": clean(shown, 20000)}
    if kind == "read":
        ran = run([script(ws), "paper", unit], ws, env, PAPER_S)
        path = os.path.join(state_dir(ws), unit + ".paper.txt")
        if ran.code != 0 or not os.path.isfile(path):
            handed_back(ws, env, unit, "the paper of READ unit %s could not be fetched (exit %s): "
                        "%s" % (unit, ran.code, ran.text()))
        text["paper_shown"] = clean(ran.out, 4000)
        passage = ".pnp/raredx/%s.paper.txt" % unit
    else:
        passage = ".pnp/raredx/%s.passage.txt" % unit
    try:
        passage_sha = sha256_file(os.path.join(ws, passage))
    except OSError as exc:
        handed_back(ws, env, unit, "the passage of unit %s cannot be read: %s" % (unit, exc))
    given_level = terms.get("level")
    points = terms.get("points")
    points = str(points) if type(points) in (int, float) else ""
    params = {
        "unit_id": unit,
        "kind": kind,
        "level": given_level if isinstance(given_level, str) and LEVEL.fullmatch(given_level)
        else level,
        "points": points if POINTS.fullmatch(points) else "",
        "passage": passage,
        "passage_sha256": passage_sha,
        "commit": head,
    }
    end = lease.get("expires_at")
    held = ({"id": lease["id"], "expires_at": end}
            if isinstance(end, str) and TIMESTAMP.fullmatch(end) else None)
    return {"unit": {"id": unit, "params": params, "text": text, "lease": held,
                     "revision": {"script_sha256": script_sha, "commit": head}}}


def next_(ws, level, kind):
    env = environment(ws)
    clone(ws, env)
    problem = origin_problem(ws, env)
    if problem:
        raise Problem(problem + "; nothing was taken")
    _, _, problem = account(ws, env)
    if problem:
        raise Problem(problem + "; nothing was taken")
    dirty = differing(ws, env)
    if dirty:
        raise Problem("the workspace differs from its commit in %s; nothing was taken. Move or "
                      "remove those changes, then ask again" % ", ".join(clean(p, 200)
                                                                        for p in dirty[:20]))
    on = git(ws, env, "symbolic-ref", "--short", "-q", "HEAD")
    if on.code != 0 or on.out.strip() != "main":
        ran = git(ws, env, "checkout", "-q", "main", timeout=GIT_TREE_S)
        if ran.code != 0:
            raise Problem("the workspace cannot be brought to main: " + ran.text())
    ran = git(ws, env, "fetch", "-q", UPSTREAM_URL, "main", timeout=FETCH_S)
    if ran.code != 0:
        raise Problem("main cannot be brought up to date with %s: %s"
                      % (UPSTREAM_REPO, ran.text()))
    ran = git(ws, env, "merge", "-q", "--ff-only", "FETCH_HEAD", timeout=GIT_TREE_S)
    if ran.code != 0:
        raise Problem("main cannot be fast-forwarded to %s's main (has it commits of its "
                      "own?); nothing was taken: %s" % (UPSTREAM_REPO, ran.text()))
    head = commit(ws, env)
    fetched = git(ws, env, "rev-parse", "--verify", "-q", "FETCH_HEAD^{commit}").out.strip()
    if head != fetched:
        raise Problem("main is not %s's main once brought up to date: it holds commits of its "
                      "own; nothing was taken" % UPSTREAM_REPO)
    rare = script(ws)
    script_sha = sha256_file(rare)
    last_path = os.path.join(state_dir(ws), ".last.json")
    if os.path.exists(last_path):
        os.remove(last_path)
    args = ["next", "--level", level] + ([] if kind == "any" else ["--kind", kind])
    ran = to_desk(ws, env, args, NEXT_S)
    if ran.code == 120:
        return {"unit": None,
                "stop": "STOPPED: the rare-diseases repository carries a stop notice; no unit is "
                        "taken, and none should be until the owner has read it. The script said: "
                        + clean(stop_line(ran), 400)}
    if ran.code is None:
        raise Problem("the script's next did not finish; nothing was recorded, and a lease the "
                      "desk granted meanwhile runs out at the desk: " + ran.text())
    try:
        with open(last_path, encoding="utf-8") as f:
            last = json.load(f)
    except (OSError, ValueError):
        last = None
    gap = last.get("gap") if isinstance(last, dict) else None
    unit = gap.get("id") if isinstance(gap, dict) else None
    unit = unit if isinstance(unit, str) and UNIT.fullmatch(unit) else None
    if ran.code == 2 and unit is not None and read_state(ws, unit) is not None:
        handed_back(ws, env, unit, "the script refused unit %s: %s" % (unit, ran.text()))
    if ran.code != 0:
        raise Problem("the script's next failed (exit %s); nothing was taken: %s%s"
                      % (ran.code, ran.text(), unrecorded(last)))
    if not gap:
        refused = last.get("error") if isinstance(last, dict) else None
        if refused and not isinstance(last.get("retry_after_s"), int):
            raise Problem("the desk gave no unit and said: %s" % clean(str(refused), 400))
        return {"unit": None, "retry_after_s": retry_after(last, ran.out),
                "detail": ran.text()}
    if unit is None:
        raise Problem("the script's next exited 0 but left no unit the pack can read: %s%s"
                      % (ran.text(), unrecorded(last)))
    return unit_answer(ws, env, unit, level, ran.out, script_sha, head)


# ---- beat --------------------------------------------------------------------
def beat(ws, unit):
    env = environment(ws)
    try:
        ran = to_desk(ws, env, ["beat", unit], BEAT_S)
    except Problem as exc:
        return {"lease": "not_renewed", "reason": str(exc)}
    if ran.code == 0:
        m = re.search(r"lease until ([0-9TZ:.+-]+)", ran.out)
        answer = {"lease": "held", "reason": ""}
        if m and TIMESTAMP.fullmatch(m.group(1)):
            answer["expires_at"] = m.group(1)
        return answer
    if ran.code == 120:
        return {"lease": "stop", "reason": clean(stop_line(ran), 400)}
    if ran.code == 3:
        return {"lease": "withdrawn",
                "reason": "the desk says the lease is gone or the unit was withdrawn (410): "
                          + clean(stop_line(ran), 400)}
    return {"lease": "not_renewed",
            "reason": "the script's beat failed (exit %s): %s" % (ran.code, ran.text())}


# ---- release -----------------------------------------------------------------
def release(ws, unit, reason):
    env = environment(ws)
    clone(ws, env)
    released, said = release_unit(ws, env, unit, reason)
    return {"released": released, "detail": said}


# ---- publish -----------------------------------------------------------------
def record_path(ws, unit, what):
    return os.path.join(own_dir(ws), "%s.%s" % (unit, what))


def read_record(ws, unit, what):
    try:
        with open(record_path(ws, unit, what), encoding="utf-8") as f:
            d = json.load(f)
    except (OSError, ValueError):
        return None
    return d if isinstance(d, dict) else None


def write_record(ws, unit, what, value):
    with open(record_path(ws, unit, what), "w", encoding="utf-8") as f:
        json.dump(value, f)


def drop_record(ws, unit, what):
    try:
        os.remove(record_path(ws, unit, what))
    except FileNotFoundError:
        pass


def reference(unit, digest):
    return "pequalnp.com/desk/raredx answer to %s, sha256 %s" % (unit, digest)


def after_answer(ran):
    """What the script printed after the desk took the answer: its account of
    linking the key (on standard output: IDENTITY, TELL or CLAIM lines) and
    what failed while linking (on standard error), when there is any."""
    lines = ran.out.splitlines()
    for i, line in enumerate(lines):
        if line.startswith("answered:"):
            lines = lines[i + 1:]
            break
    said = "\n".join(lines).strip()
    noted = "\n".join(l for l in ran.err.splitlines() if not l.startswith("note: the stop notice"))
    return clean((said + "\n" + noted.strip()).strip(), 1500)


def sent(ws, unit, digest, said, linking=""):
    """Record the answer as sent and answer with its reference."""
    found = reference(unit, digest)
    write_record(ws, unit, "sent", {"sha256": digest, "reference": found, "at": now()})
    drop_record(ws, unit, "sending")
    detail = ("linking: %s; " % linking if linking else "") + said
    return {"reference": found, "detail": detail, **({"linking": linking} if linking else {})}, 0


def publish(ws, unit, candidate_path):
    env = environment(ws)
    with open(candidate_path, "rb") as f:
        candidate = f.read()
    digest = sha256_bytes(candidate)
    done = read_record(ws, unit, "sent")
    if done is not None:
        if done.get("sha256") == digest:
            return {"reference": reference(unit, digest),
                    "detail": "the desk took this answer to %s already (%s); nothing was sent "
                              "again" % (unit, done.get("at"))}, 0
        return {"reference": None,
                "detail": "an answer with other bytes (sha256 %s) was sent for unit %s; nothing "
                          "was sent; the owner decides" % (done.get("sha256"), unit)}, 1
    clone(ws, env)
    earlier = read_record(ws, unit, "sending")
    ours = earlier is not None and earlier.get("sha256") == digest
    if earlier is not None and not ours:
        return {"reference": None,
                "detail": "an answer with other bytes (sha256 %s) was being sent for unit %s and "
                          "its outcome is not known; nothing was sent; the owner decides"
                          % (earlier.get("sha256"), unit)}, 1
    if read_state(ws, unit) is None:
        return {"reference": None,
                "detail": "the script holds no unit %s here (.pnp/raredx/%s.json); nothing was "
                          "sent%s" % (unit, unit, "; an earlier sending of these bytes had an "
                                      "unknown outcome: the desk took it, or the lease ended; the "
                                      "owner decides" if ours else "")}, 1
    write_record(ws, unit, "sending", {"sha256": digest, "at": now()})
    ran = to_desk(ws, env, ["answer", unit, candidate_path], ANSWER_S)
    said = ran.text()
    if ran.code == 0 and "answered:" in ran.out:
        return sent(ws, unit, digest, said, after_answer(ran))
    known = ran.code not in (None, 0) and "the desk did not answer" not in ran.err
    if known:
        drop_record(ws, unit, "sending")
    if ran.code == 120:
        return {"reference": None, "detail": said,
                "settled": "STOPPED: the rare-diseases repository carries a stop notice, so the "
                           "answer to %s was not sent: %s" % (unit, clean(stop_line(ran), 400))}, 0
    if ran.code == 3:
        return {"reference": None, "detail": said,
                "settled": "the desk says the lease of %s is gone or the unit was withdrawn "
                           "(410); the answer was not taken" % unit}, 0
    if ran.code == 1 and "(409)" in ran.err:
        if ours or re.search(r"your answer", ran.err, re.I):
            return sent(ws, unit, digest, "the desk already holds this answer (409): " + said)
        return {"reference": None, "detail": said,
                "settled": "the desk takes no more answers to %s (409): %s" % (unit, said)}, 0
    if ran.code == 1 and "REFUSED by the desk" in ran.err:
        why = "the desk refused the answer (400); the lease is still held"
    elif ran.code == 1 and "REFUSED:" in ran.err:
        why = "the script's check refused the answer; nothing was sent"
    elif ran.code == 1 and "(429)" in ran.err:
        why = "the desk asks to wait (429); nothing was taken"
    elif not known:
        why = ("the outcome is not known (the desk did not answer, or the script did not finish); "
               "a later try that the desk answers 409 counts as sent")
    else:
        why = "the script's answer failed (exit %s)" % ran.code
    return {"reference": None, "detail": "%s: %s" % (why, said)}, 1


# ---- the command line --------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(prog="desk.py")
    parser.add_argument("command", choices=("precondition", "next", "beat", "release",
                                            "publish"))
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--level", choices=LEVELS)
    parser.add_argument("--kind", choices=("any",) + KINDS, default="any")
    parser.add_argument("--unit")
    parser.add_argument("--reason", choices=REASONS)
    parser.add_argument("--candidate")
    opts = parser.parse_args(argv)
    global DEADLINE
    DEADLINE = time.monotonic() + BUDGET_S[opts.command]
    ws = os.path.realpath(opts.workspace)
    needs = {"next": ("level",), "beat": ("unit",), "release": ("unit", "reason"),
             "publish": ("unit", "candidate")}.get(opts.command, ())
    lacking = [n for n in needs if getattr(opts, n) is None]
    if lacking:
        return answer({"problem": "%s needs --%s" % (opts.command, ", --".join(lacking))}, 2)
    if opts.unit is not None and not UNIT.fullmatch(opts.unit):
        return answer({"problem": "%r is not a unit ID" % opts.unit}, 2)
    try:
        if opts.command == "precondition":
            found, problems = precondition(ws)
            found["ok"], found["problems"] = not problems, problems
            return answer(found, 0 if not problems else 1)
        if opts.command == "next":
            return answer(next_(ws, opts.level, opts.kind), 0)
        if opts.command == "beat":
            return answer(beat(ws, opts.unit), 0)
        if opts.command == "release":
            return answer(release(ws, opts.unit, opts.reason), 0)
        published, code = publish(ws, opts.unit, opts.candidate)
        return answer(published, code)
    except Exception as exc:  # a Problem, or a fault of this program's own
        why = str(exc) if isinstance(exc, Problem) else "desk.py failed: %r" % exc
        if opts.command == "publish":
            return answer({"reference": None, "detail": why}, 1)
        if opts.command == "beat":
            return answer({"lease": "not_renewed", "reason": why}, 0)
        if opts.command == "release":
            return answer({"released": False, "detail": why}, 0)
        return answer({"problem": why}, 1)


def answer(obj, code):
    sys.stdout.write(json.dumps(obj) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
