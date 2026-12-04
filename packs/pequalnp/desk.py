#!/usr/bin/env python3
"""The pequalnp pack's source of units, publish step and precondition: a
driver for the site's own client, `tools/pnp.sh`, in the owner's clone of
their fork of open-goat/pequalnp-proofs (the workspace). See SPEC.md.

    desk.py precondition --workspace W
    desk.py next         --workspace W --level warmup|solid|hard|open
    desk.py beat         --workspace W --unit U
    desk.py release      --workspace W --unit U --reason R
    desk.py publish      --workspace W --unit U --candidate FILE

Each command prints exactly one JSON object on standard output, in the form
the framework's protocol for that command takes, and nothing else; what the
programs it runs print is captured and quoted in that object.

The script is run, never sourced, as an argv list without a shell, from the
top of the clone, with a time limit on every program. The only text from the
desk that reaches a command line is a unit's ID, after it matches the pattern
the pack declares for it. The programs are given the environment this program
was given, and `GH_CONFIG_DIR` set to the directory `gh` beside the clone when
it exists, so that `gh`, `git` and the script act as the GitHub account signed
in there. Nothing here changes the owner's global git or gh configuration.

`beat` reads two pages of the desk itself (`desk_read`) to tell a unit
withdrawn by the desk from a lease that only ran out: plain GET requests with
the `User-Agent` arf-pequalnp, carrying only the unit's ID and its lease's ID,
three seconds apart. `_open` is the one place a request is made.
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
import urllib.error
import urllib.parse
import urllib.request

UPSTREAM_REPO = "open-goat/pequalnp-proofs"
UPSTREAM_URL = "https://github.com/open-goat/pequalnp-proofs.git"
DESK = "https://pequalnp.com/desk"
USER_AGENT = "arf-pequalnp"
PAUSE_S = 3            # between two requests to the desk
READ_TIMEOUT_S = 15    # for one request to the desk
READ_LIMIT = 65536     # the most bytes of a desk page read

LEVELS = ("warmup", "solid", "hard", "open")
REASONS = ("hypothesis_too_weak", "missing_lemma", "statement_seems_false",
           "does_not_elaborate", "out_of_time", "other")

# The forms the pack declares in pack.toml, [source] id and [source.params].
UNIT = re.compile(r"L-[a-z]+-[0-9]+")
FILE = re.compile(r"lean/PEqualNP/Outside/[A-Za-z0-9_]+\.lean")
MODULE = re.compile(r"PEqualNP\.Outside\.[A-Za-z0-9_]+")
IMPORT = re.compile(r"(?:PEqualNP|Mathlib)(?:\.[A-Za-z0-9_]+)*")
LEVEL = re.compile(r"[a-z_]{1,20}")
POINTS = re.compile(r"[0-9]{1,9}(?:\.[0-9]{1,6})?")
LEASE = re.compile(r"[A-Za-z0-9-]{1,64}")
LOGIN = re.compile(r"[A-Za-z0-9-]{1,39}")
PULL = re.compile(r"https://github\.com/open-goat/pequalnp-proofs/pull/[0-9]{1,9}")
ORIGIN = (re.compile(r"https://github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?"),
          re.compile(r"git@github\.com:([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?"),
          re.compile(r"ssh://git@github\.com/([A-Za-z0-9-]+)/([A-Za-z0-9._-]+?)(?:\.git)?/?"))

TOOLS = (("git", "install git: https://git-scm.com"),
         ("gh", "install the GitHub CLI, https://cli.github.com, then sign in: gh auth login"),
         ("elan", "install elan: https://github.com/leanprover/elan"),
         ("lake", "comes with elan: https://github.com/leanprover/elan"),
         ("curl", "install curl with the system's package manager"),
         ("python3", "install Python 3: https://www.python.org"),
         ("bash", "install bash with the system's package manager"))

NO_REPLY = "@users.noreply.github.com"
PUBLIC_EMAIL = "arf.pequalnp.publicEmail"
TAIL = 3000  # the most characters of a program's output an answer quotes


class Problem(Exception):
    """A command cannot do what it was asked; its answer names why."""


class Unreadable(Exception):
    """A page of the desk could not be read."""


# ---- running programs --------------------------------------------------------
class Ran:
    def __init__(self, code, out, err):
        self.code, self.out, self.err = code, out, err

    def text(self):
        return tail((self.out + "\n" + self.err).strip())


def run(argv, cwd, env, timeout):
    """Run `argv` without a shell, in its own process group, with no standard
    input. Its exit code is None when it did not finish within `timeout`
    seconds (its whole group is then killed) or could not be started."""
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                start_new_session=True)
    except OSError as exc:
        return Ran(None, "", "%s could not be started: %s" % (argv[0], exc))
    try:
        out, err = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        try:
            os.killpg(proc.pid, signal.SIGKILL)
        except ProcessLookupError:
            pass
        try:
            out, err = proc.communicate(timeout=5)
        except subprocess.TimeoutExpired:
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


def environment(ws):
    """The environment of every program this driver runs."""
    env = dict(os.environ)
    gh = os.path.join(os.path.dirname(ws), "gh")
    if os.path.isdir(gh):
        env["GH_CONFIG_DIR"] = gh
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    return env


def git(ws, env, *args, timeout=60):
    return run(["git", "-C", ws, *args], ws, env, timeout)


def sha256_file(path):
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def normalised(statement):
    """A statement with every run of spaces, tabs and line breaks made one
    space, and none at either end (SPEC.md, "The statement's hash")."""
    return re.sub(r"[ \t\r\n]+", " ", statement).strip()


def statement_sha256(statement):
    return hashlib.sha256(normalised(statement).encode("utf-8")).hexdigest()


# ---- the workspace -----------------------------------------------------------
def clone(ws, env):
    """Refuse unless `ws` is the top of a git clone."""
    if not os.path.isdir(ws):
        raise Problem("there is no workspace at %s: clone your fork there (gh repo fork "
                      "%s --clone) and run tools/pnp.sh setup in it" % (ws, UPSTREAM_REPO))
    top = git(ws, env, "rev-parse", "--show-toplevel")
    if top.code != 0 or os.path.realpath(top.out.strip()) != os.path.realpath(ws):
        raise Problem("the workspace %s is not the top of a git clone: %s" % (ws, top.text()))


def status(ws, env):
    """The paths in which the working tree differs from HEAD, untracked files
    included, each with git's two-letter status."""
    ran = git(ws, env, "status", "--porcelain=v1", "-z", "--untracked-files=all")
    if ran.code != 0:
        raise Problem("git status failed in the workspace: " + ran.text())
    fields, entries = ran.out.split("\0"), []
    i = 0
    while i < len(fields):
        field = fields[i]
        i += 1
        if len(field) < 4:
            continue
        xy, path = field[:2], field[3:]
        entries.append((xy, path))
        if "R" in xy or "C" in xy:  # a rename or copy names its source next
            entries.append((xy, fields[i]))
            i += 1
    return entries


def branch(ws, env):
    ran = git(ws, env, "symbolic-ref", "--short", "-q", "HEAD")
    return ran.out.strip() if ran.code == 0 else None


def unit_files(ws):
    """The unit file each state file of the script under `.pnp/` names."""
    state, found = os.path.join(ws, ".pnp"), {}
    if not os.path.isdir(state):
        return found
    for name in sorted(os.listdir(state)):
        unit = name[:-len(".json")]
        if not (name.endswith(".json") and UNIT.fullmatch(unit)):
            continue
        try:
            path = json.load(open(os.path.join(state, name), encoding="utf-8"))["gap"]["file"]
        except (OSError, ValueError, KeyError, TypeError):
            continue
        if isinstance(path, str) and FILE.fullmatch(path):
            found[path] = unit
    return found


def set_aside(ws, env, only=None):
    """Move each untracked unit file that a state file names (only unit
    `only`'s, when given) out of the tree, to `.pnp/set-aside/`, keeping its
    content. Return the paths moved."""
    files, moved = unit_files(ws), []
    for xy, path in status(ws, env):
        unit = files.get(path)
        full = os.path.join(ws, path)
        if (xy != "??" or unit is None or (only is not None and unit != only)
                or os.path.islink(full) or not os.path.isfile(full)):
            continue
        aside = os.path.join(ws, ".pnp", "set-aside")
        os.makedirs(aside, exist_ok=True)
        stamp = datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")
        os.replace(full, os.path.join(aside, "%s-%s.lean" % (unit, stamp)))
        moved.append(path)
    return moved


def script(ws):
    path = os.path.join(ws, "tools", "pnp.sh")
    if not os.path.isfile(path):
        raise Problem("the workspace has no tools/pnp.sh; is it a clone of %s?" % UPSTREAM_REPO)
    return path


def read_state(ws, unit):
    """The script's state file for a unit, `.pnp/<unit>.json`."""
    try:
        d = json.load(open(os.path.join(ws, ".pnp", unit + ".json"), encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise Problem("the script's state file for unit %s cannot be read: %s" % (unit, exc))
    if not (isinstance(d, dict) and isinstance(d.get("gap"), dict)):
        raise Problem("the script's state file for unit %s holds no unit" % unit)
    return d


def lease_id(d):
    lease = d.get("lease")
    found = lease.get("id") if isinstance(lease, dict) else None
    return found if isinstance(found, str) and LEASE.fullmatch(found) else None


def commit(ws, env):
    ran = git(ws, env, "rev-parse", "HEAD")
    if ran.code != 0:
        raise Problem("the workspace's commit cannot be read: " + ran.text())
    return ran.out.strip()


# ---- the desk's own pages ----------------------------------------------------
def _open(request, timeout):
    """Send one request to the desk; the tests replace this."""
    return urllib.request.urlopen(request, timeout=timeout)


def desk_read(path, query):
    """GET a page of the desk, `path` with `query`, and return its JSON object.
    An answer with an HTTP error status that holds a JSON object is returned
    as well. Raise Unreadable when there is none."""
    url = DESK + path + "?" + urllib.parse.urlencode(query)
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT,
                                                   "Accept": "application/json"})
    try:
        with _open(request, READ_TIMEOUT_S) as answer:
            body = answer.read(READ_LIMIT)
    except urllib.error.HTTPError as exc:
        body = exc.read(READ_LIMIT) if exc.fp is not None else b""
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise Unreadable("%s could not be read: %s" % (DESK + path, exc))
    try:
        page = json.loads(body.decode("utf-8"))
    except (UnicodeDecodeError, ValueError):
        raise Unreadable("%s did not answer with JSON" % (DESK + path))
    if not isinstance(page, dict):
        raise Unreadable("%s did not answer with a JSON object" % (DESK + path))
    return page


# ---- precondition ------------------------------------------------------------
def gh_login(ws, env):
    ran = run(["gh", "api", "user", "--jq", ".login"], ws if os.path.isdir(ws) else None,
              env, 30)
    login = ran.out.strip()
    if ran.code != 0 or not LOGIN.fullmatch(login):
        where = (" with the configuration in " + env["GH_CONFIG_DIR"]
                 if "GH_CONFIG_DIR" in env else "")
        raise Problem("gh is not signed in%s (gh api user: %s); sign in with gh auth login%s"
                      % (where, ran.text() or "no login",
                         " and GH_CONFIG_DIR=" + env["GH_CONFIG_DIR"]
                         if "GH_CONFIG_DIR" in env else ""))
    return login


def origin_of(ws, env):
    """The owner and name of the GitHub repository `origin` points at, as the
    clone's configuration writes it."""
    ran = git(ws, env, "config", "--get", "remote.origin.url")
    url = ran.out.strip()
    for form in ORIGIN:
        m = form.fullmatch(url)
        if m:
            return m.group(1), m.group(2), url
    raise Problem("the clone's origin is not a GitHub repository's address: %r" % clean(url, 200))


def precondition(ws):
    env = environment(ws)
    problems, answer = [], {"workspace": ws, "gh_config_dir": env.get("GH_CONFIG_DIR")}
    missing = [{"tool": name, "how": how} for name, how in TOOLS
               if shutil.which(name, path=env.get("PATH", os.defpath)) is None]
    answer["missing_tools"] = missing
    if missing:
        problems.append("missing: " + "; ".join("%s (%s)" % (m["tool"], m["how"])
                                                for m in missing))
    login = None
    if not any(m["tool"] == "gh" for m in missing):
        try:
            login = gh_login(ws, env)
        except Problem as exc:
            problems.append(str(exc))
    answer["login"] = login
    try:
        clone(ws, env)
    except Problem as exc:
        problems.append(str(exc))
        return answer, problems
    notes = answer["notes"] = []
    try:
        owner, name, url = origin_of(ws, env)
        answer["origin"] = "%s/%s" % (owner, name)
        if url.startswith("https://"):
            helper = git(ws, env, "config", "--get-urlmatch", "credential.helper",
                         "https://github.com").out.strip()
            if "gh auth git-credential" not in helper:
                notes.append("git's credential helper for github.com is %s, not gh's (gh auth "
                             "git-credential): git pushes to origin as the account that helper "
                             "holds, which may not be the one gh acts as"
                             % (repr(clean(helper, 200)) if helper else "not set"))
        else:
            notes.append("origin is an SSH address: git pushes with the SSH key offered, as the "
                         "account that key belongs to")
        if ("%s/%s" % (owner, name)).lower() == UPSTREAM_REPO:
            problems.append("origin is the upstream repository %s; it must be your fork "
                            "(gh repo fork %s --clone)" % (UPSTREAM_REPO, UPSTREAM_REPO))
        elif login is not None and owner.lower() != login.lower():
            problems.append("origin is %s/%s, a repository of %s, and gh acts as %s; pull "
                            "requests are sent from the fork of the account gh acts as"
                            % (owner, name, owner, login))
    except Problem as exc:
        problems.append(str(exc))
    email = git(ws, env, "config", "--get", "user.email").out.strip()
    public = git(ws, env, "config", "--local", "--type=bool", "--get", PUBLIC_EMAIL)
    if email.lower().endswith(NO_REPLY):
        answer["email"] = "a GitHub no-reply address"
    elif email and public.out.strip() == "true":
        answer["email"] = "an address the owner chose to make public (%s)" % PUBLIC_EMAIL
    else:
        answer["email"] = "not a GitHub no-reply address" if email else "not set"
        problems.append(
            "the clone's user.email is %s; the commit of every pull request shows it. Set "
            "the account's no-reply address in the clone (git -C %s config user.email "
            "ID+LOGIN%s), or say that the address may be public (git -C %s config --local "
            "%s true)" % ("not a GitHub no-reply address" if email else "not set", ws,
                          NO_REPLY, ws, PUBLIC_EMAIL))
    try:
        answer["script_sha256"] = sha256_file(script(ws))
    except (Problem, OSError) as exc:
        problems.append(str(exc))
    try:
        answer["commit"] = commit(ws, env)
    except Problem as exc:
        problems.append(str(exc))
    mathlib = os.path.join(ws, "lean", ".lake", "packages", "mathlib", ".lake", "build")
    answer["mathlib_build"] = ("found" if os.path.isdir(mathlib) else
                               "not found at lean/.lake/packages/mathlib/.lake/build; run "
                               "lake exe cache get in lean/ (several gigabytes)")
    return answer, problems


# ---- next --------------------------------------------------------------------
def release_unit(ws, env, unit, reason):
    """Run the script's release; return whether the desk released the unit
    and what it said."""
    ran = run([script(ws), "release", unit, reason], ws, env, 60)
    if ran.code != 0:
        return False, "the script's release failed (exit %s): %s" % (ran.code, ran.text())
    printed = ran.out.strip()
    try:
        page = json.loads(printed)
    except ValueError:
        try:  # the desk's answer, then a line of the script's own
            page = json.loads(printed.split("\n")[0])
        except ValueError:
            return False, "the desk's answer to the release is not JSON: " + ran.text()
    if not isinstance(page, dict):
        return False, "the desk's answer to the release is not an object: " + ran.text()
    refused = page.get("error") or page.get("released") is False or page.get("ok") is False
    return not refused, clean(json.dumps(page), TAIL)


def handed_back(ws, env, unit, why):
    """Give a unit `next` will not answer with back to the desk, with reason
    `other`, set its file aside, and refuse with `why`."""
    released, said = release_unit(ws, env, unit, "other")
    set_aside(ws, env, only=unit)
    raise Problem("%s. It was handed back with reason other: %s (the desk said: %s)"
                  % (why, "the desk released it" if released
                     else "the desk did not release it, and its lease runs out there", said))


def retry_after(last, said):
    wait = last.get("retry_after_s") if isinstance(last, dict) else None
    if type(wait) is int and 1 <= wait <= 3600:
        return wait
    m = re.search(r"ask again in about ([0-9]{1,4}) seconds", said)
    return int(m.group(1)) if m else 300


def unit_answer(ws, env, unit, level, script_sha, head):
    d = read_state(ws, unit)
    g, lease = d["gap"], d.get("lease")
    terms = lease.get("terms") if isinstance(lease, dict) else None
    terms = terms if isinstance(terms, dict) else {}
    kinds = {str(k) for k in (g.get("kind"), terms.get("kind")) if k is not None}
    if kinds - {"prove"}:
        handed_back(ws, env, unit, "the desk handed out unit %s of kind %s; the pack takes prove "
                    "units only" % (unit, clean(sorted(kinds - {"prove"})[0], 40)))
    imports = g.get("imports") or []
    statement = g.get("statement")
    if not (isinstance(g.get("file"), str) and FILE.fullmatch(g["file"])
            and isinstance(g.get("module"), str) and MODULE.fullmatch(g["module"])
            and isinstance(imports, list)
            and all(isinstance(m, str) and IMPORT.fullmatch(m) for m in imports)
            and isinstance(statement, str) and statement.strip()
            and isinstance(lease, dict) and lease_id(d)
            and isinstance(lease.get("expires_at"), str)):
        handed_back(ws, env, unit, "the desk's unit %s does not have the shape the pack reads "
                    "(file, module, imports, statement and lease)" % unit)
    given_level = terms.get("level")
    points = terms.get("points")
    points = str(points) if type(points) in (int, float) else ""
    params = {
        "unit_id": unit,
        "file": g["file"],
        "module": g["module"],
        "imports": ",".join(imports),
        "statement_sha256": statement_sha256(statement),
        "level": given_level if isinstance(given_level, str) and LEVEL.fullmatch(given_level)
        else level,
        "kind": "prove",
        "points": points if POINTS.fullmatch(points) else "",
        "commit": head,
    }
    dead = g.get("dead") or []
    text = {
        "title": clean(g.get("title") or ""),
        "statement": clean(statement, 20000),
        "why": clean(g.get("unlocks") or ""),
        "context": clean(g.get("context") or ""),
        "sketch": clean(g.get("sketch") or ""),
        "failed": [clean(x) for x in dead] if isinstance(dead, list) else [clean(dead)],
    }
    return {"unit": {"id": unit, "params": params, "text": text,
                     "lease": {"id": lease["id"], "expires_at": lease["expires_at"]},
                     "revision": {"script_sha256": script_sha, "commit": head}}}


def next_(ws, level):
    env = environment(ws)
    clone(ws, env)
    moved = set_aside(ws, env)
    dirty = [path for xy, path in status(ws, env) if not path.startswith(".pnp/")]
    if dirty:
        raise Problem("the workspace differs from its commit in %s; nothing was taken. Commit, "
                      "move or remove those changes, then ask again"
                      % ", ".join(clean(p, 200) for p in dirty[:20]))
    if branch(ws, env) != "main":
        ran = git(ws, env, "checkout", "-q", "main")
        if ran.code != 0:
            raise Problem("the workspace cannot be brought to main: " + ran.text())
    ran = git(ws, env, "fetch", "-q", UPSTREAM_URL, "main", timeout=120)
    if ran.code != 0:
        raise Problem("main cannot be brought up to date with %s: %s" % (UPSTREAM_REPO,
                                                                         ran.text()))
    ran = git(ws, env, "merge", "-q", "--ff-only", "FETCH_HEAD")
    if ran.code != 0:
        raise Problem("main cannot be fast-forwarded to %s's main (has it commits of its "
                      "own?): %s" % (UPSTREAM_REPO, ran.text()))
    head = commit(ws, env)
    pnp = script(ws)
    script_sha = sha256_file(pnp)
    last_path = os.path.join(ws, ".pnp", ".last.json")
    if os.path.exists(last_path):
        os.remove(last_path)
    ran = run([pnp, "next", "--level", level, "--kind", "prove"], ws, env, 150)
    if ran.code == 120:
        notice = next((l for l in ran.err.splitlines() if l.startswith("STOPPED")),
                      ran.text())
        raise Problem("STOPPED: the proofs repository carries a stop notice; no unit is taken "
                      "and none should be until the owner has read it. The script said: "
                      + clean(notice, 400))
    try:
        last = json.load(open(last_path, encoding="utf-8"))
    except (OSError, ValueError):
        last = None
    gap = last.get("gap") if isinstance(last, dict) else None
    unit = gap.get("id") if isinstance(gap, dict) else None
    unit = unit if isinstance(unit, str) and UNIT.fullmatch(unit) else None
    if ran.code == 2 and unit is not None:
        handed_back(ws, env, unit, "the script's guard refused the statement of unit %s: %s"
                    % (unit, ran.text()))
    if ran.code != 0:
        raise Problem("the script's next failed (exit %s); nothing was taken: %s"
                      % (ran.code, ran.text()))
    if not gap:
        return {"unit": None, "retry_after_s": retry_after(last, ran.out), "detail": ran.text(),
                "set_aside": moved}
    if unit is None or not os.path.exists(os.path.join(ws, ".pnp", unit + ".json")):
        raise Problem("the script's next exited 0 but left no unit the pack can read: "
                      + ran.text())
    answer = unit_answer(ws, env, unit, level, script_sha, head)
    answer["set_aside"] = moved
    return answer


# ---- beat --------------------------------------------------------------------
def beat(ws, unit):
    env = environment(ws)
    try:
        d = read_state(ws, unit)
        pnp = script(ws)
    except Problem as exc:
        return {"lease": "not_renewed", "reason": str(exc)}
    ran = run([pnp, "beat", unit], ws, env, 90)
    if ran.code == 0:
        m = re.search(r"lease until ([0-9TZ:.+-]+)", ran.out)
        answer = {"lease": "held", "reason": ""}
        if m:
            answer["expires_at"] = m.group(1)
        return answer
    if ran.code == 120:
        notice = next((l for l in ran.err.splitlines() if l.startswith("STOPPED")), ran.text())
        return {"lease": "stop", "reason": clean(notice, 400)}
    if ran.code != 3:
        return {"lease": "not_renewed",
                "reason": "the script's beat failed (exit %s): %s" % (ran.code, ran.text())}
    said = next((l for l in ran.err.splitlines() if l.startswith("STOP")), ran.text())
    said = clean(said, 400)
    try:
        step = desk_read("/step", {"gap": unit})
    except Unreadable as exc:
        return {"lease": "not_renewed",
                "reason": "%s; whether the desk withdrew the unit could not be read: %s"
                          % (said, exc)}
    state = step.get("state")
    if isinstance(state, str) and state not in ("open", "leased"):
        return {"lease": "withdrawn",
                "reason": "the desk says unit %s is %s: %s (the script said: %s)"
                          % (unit, clean(re.sub(r"[^a-z_]", "", state), 20),
                             clean(step.get("say") or "", 300), said)}
    lease = lease_id(d)
    if lease is None:
        return {"lease": "not_renewed",
                "reason": "%s; the unit's state file names no lease to read" % said}
    time.sleep(PAUSE_S)
    try:
        page = desk_read("/lease", {"id": lease})
    except Unreadable as exc:
        return {"lease": "not_renewed",
                "reason": "%s; the lease could not be read: %s" % (said, exc)}
    answer = {"lease": "not_renewed"}
    if page.get("live") is False:
        answer["reason"] = "%s; the desk says lease %s has ended" % (said, lease)
    else:
        answer["reason"] = "%s; the desk did not renew lease %s" % (said, lease)
        if isinstance(page.get("expires_at"), str):
            answer["expires_at"] = clean(page["expires_at"], 40)
    return answer


# ---- release -----------------------------------------------------------------
def release(ws, unit, reason):
    env = environment(ws)
    clone(ws, env)
    released, said = release_unit(ws, env, unit, reason)
    moved = set_aside(ws, env, only=unit)
    return {"released": released, "detail": said, "set_aside": moved}


# ---- publish -----------------------------------------------------------------
def find_pull(ws, env, login, unit):
    """The address of the pull request from `login`'s fork whose head branch
    is the unit's, None when there is none. Raise Problem when GitHub cannot
    be asked."""
    ran = run(["gh", "pr", "list", "--repo", UPSTREAM_REPO, "--head", unit, "--state", "all",
               "--json", "url,headRefName,headRepositoryOwner,state", "--limit", "100"],
              ws, env, 60)
    try:
        found = json.loads(ran.out) if ran.code == 0 else None
    except ValueError:
        found = None
    if not isinstance(found, list):
        raise Problem("the pull requests of %s cannot be listed (gh pr list: %s)"
                      % (UPSTREAM_REPO, ran.text()))
    mine = [p for p in found if isinstance(p, dict) and p.get("headRefName") == unit
            and isinstance(p.get("headRepositoryOwner"), dict)
            and str(p["headRepositoryOwner"].get("login", "")).lower() == login.lower()
            and isinstance(p.get("url"), str) and PULL.fullmatch(p["url"])]
    mine.sort(key=lambda p: {"OPEN": 0, "MERGED": 1}.get(p.get("state"), 2))
    return mine[0]["url"] if mine else None


def build_limit_s(candidate):
    """The project's limit on checking a file: twenty minutes, four more for
    each module it imports that is not Mathlib's, forty-five at most."""
    outside = 0
    for line in candidate.decode("utf-8", "replace").splitlines():
        m = re.match(r"import[ \t]+(\S+)", line)
        if m and m.group(1) != "Mathlib" and not m.group(1).startswith("Mathlib."):
            outside += 1
    return min(20 + 4 * outside, 45) * 60


def to_main(ws, env, unit):
    """Bring the workspace back to main and set the unit's untracked file
    aside; return what went wrong, if anything."""
    notes = []
    if branch(ws, env) != "main":
        ran = git(ws, env, "checkout", "-q", "main")
        if ran.code != 0:
            notes.append("the workspace could not be brought back to main: " + ran.text())
    try:
        set_aside(ws, env, only=unit)
    except (Problem, OSError) as exc:
        notes.append("the unit's file could not be set aside: %s" % exc)
    return notes


def submitted(ws, env, unit, path, candidate):
    """Write the candidate to the unit's file, run the script's check and
    submit; return the outcome of each that ran."""
    ours = [p for xy, p in status(ws, env) if p != path and not p.startswith(".pnp/")]
    if ours:
        raise Problem("the workspace differs from its commit in %s besides the unit's file; "
                      "a pull request adds exactly one file" % ", ".join(ours[:20]))
    has_branch = git(ws, env, "rev-parse", "--verify", "-q", "refs/heads/" + unit).code == 0
    if has_branch:  # an earlier try committed the file there: go on from it
        set_aside(ws, env, only=unit)
        ran = git(ws, env, "checkout", "-q", unit)
        if ran.code != 0:
            raise Problem("the unit's branch %s cannot be checked out: %s" % (unit, ran.text()))
    elif branch(ws, env) != "main":
        ran = git(ws, env, "checkout", "-q", "main")
        if ran.code != 0:
            raise Problem("the workspace cannot be brought to main: " + ran.text())
    full = os.path.join(ws, path)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    with open(full, "wb") as f:
        f.write(candidate)
    pnp = script(ws)
    checked = run([pnp, "check", unit], ws, env, build_limit_s(candidate) + 120)
    if checked.code != 0:
        return checked, None
    return checked, run([pnp, "submit", unit], ws, env, 900)


def publish(ws, unit, candidate_path):
    env = environment(ws)
    with open(candidate_path, "rb") as f:
        candidate = f.read()
    clone(ws, env)
    d = read_state(ws, unit)
    path = d["gap"].get("file")
    if not (isinstance(path, str) and FILE.fullmatch(path)):
        raise Problem("the script's state file for unit %s names no unit file" % unit)
    login = gh_login(ws, env)
    found = find_pull(ws, env, login, unit)
    if found is not None:
        notes = to_main(ws, env, unit)
        return {"reference": found,
                "detail": " ".join(["a pull request from %s:%s exists already" % (login, unit)]
                                   + notes)}, 0
    try:
        checked, sent = submitted(ws, env, unit, path, candidate)
    except Problem as exc:
        notes = to_main(ws, env, unit)
        return {"reference": None, "detail": " ".join([str(exc)] + notes)}, 1
    except BaseException:
        to_main(ws, env, unit)
        raise
    notes = to_main(ws, env, unit)
    said = (sent or checked).text()
    try:
        found = find_pull(ws, env, login, unit)
    except Problem as exc:
        notes.append(str(exc))
        found = None
        if sent is not None:  # what gh pr create printed, when GitHub cannot be asked
            m = PULL.search(sent.out)
            found = m.group(0) if m else None
    detail = " ".join([said] + notes).strip()
    if found is not None:
        return {"reference": found, "detail": detail}, 0
    if sent is None:
        if checked.code == 3:
            return {"reference": None, "detail": detail,
                    "settled": "the desk says unit %s is no longer open: %s" % (unit, said)}, 0
        return {"reference": None,
                "detail": "the script's check failed (exit %s), so nothing was sent: %s"
                          % (checked.code, detail)}, 1
    if sent.code == 1 and "just proved by someone else" in sent.err:
        return {"reference": None, "detail": detail,
                "settled": "unit %s was proved by someone else first, and a recorded proof is "
                           "final; nothing was sent" % unit}, 0
    if sent.code == 3:
        return {"reference": None, "detail": detail,
                "settled": "the desk withdrew unit %s or it is no longer open; nothing was "
                           "sent: %s" % (unit, said)}, 0
    return {"reference": None,
            "detail": "the script's submit failed (exit %s) and no pull request from %s:%s "
                      "was found: %s" % (sent.code, login, unit, detail)}, 1


# ---- the command line --------------------------------------------------------
def main(argv=None):
    parser = argparse.ArgumentParser(prog="desk.py")
    parser.add_argument("command", choices=("precondition", "next", "beat", "release",
                                            "publish"))
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--level", choices=LEVELS)
    parser.add_argument("--unit")
    parser.add_argument("--reason", choices=REASONS)
    parser.add_argument("--candidate")
    opts = parser.parse_args(argv)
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
            return answer(next_(ws, opts.level), 0)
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
        return answer({"problem": why}, 1)


def answer(obj, code):
    sys.stdout.write(json.dumps(obj) + "\n")
    return code


if __name__ == "__main__":
    sys.exit(main())
