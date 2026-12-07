#!/usr/bin/env python3
"""The pequalnp pack's source of units, publish step and precondition: a
driver for the site's own client, `tools/pnp.sh`, in the owner's clone of
their fork of open-goat/pequalnp-proofs (the workspace). See SPEC.md.

    desk.py precondition --workspace W
    desk.py next         --workspace W --level L[,L...]   (L: warmup|solid|hard|open)
    desk.py beat         --workspace W --unit U
    desk.py release      --workspace W --unit U --reason R
    desk.py publish      --workspace W --unit U --candidate FILE

Each command prints exactly one JSON object on standard output, in the form
the framework's protocol for that command takes, and nothing else; what the
programs it runs print is captured and quoted in that object.

The script is run, never sourced, as an argv list without a shell, from the
top of the clone. Every program runs in this program's process group, so that
the service's kill of the group reaches it, with a time limit. A program over
its limit is sent SIGTERM with its whole group, which this program ignores for
that moment, and is killed STOP_WAIT_S later. All of a command's programs end
within its BUDGET_S; the last RESERVE_S of it is kept for bringing the
workspace back to main. The only text from the desk that reaches a command
line is a unit's ID, after it matches the pattern the pack declares for it.

The programs are given the environment this program was given, with
`GH_CONFIG_DIR` set to the directory `gh` beside the clone when it exists, and
git's configuration through the environment (GIT_CONFIG): hooks read from
/dev/null, no file-system monitor, no untracked cache, no automatic
maintenance, and as the only credential helper `gh auth git-credential`, so
that `gh`, `git` and the script act as the one account `gh` is signed in as.
Nothing here changes any git or gh configuration.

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
PAUSE_S = 3            # before each request to the desk: one every three seconds at most
READ_TIMEOUT_S = 15    # for one request to the desk
READ_LIMIT = 65536     # the most bytes of a desk page read

# Time limits, in seconds: each program's, and each command's in all. Every
# program's limit is cut to what is left of its command's BUDGET_S, which is
# below the limit pack.toml gives the command.
# The proofs repository has over 100,000 tracked files, most in the one folder
# lean/PEqualNP/Outside, and takes thousands of commits a day, each with a new
# tree of that folder (about 5 MB).
GIT_S = 15             # a git command that reads refs, configuration or a few objects
GIT_TREE_S = 60        # one that walks or rewrites the tracked files: status, checkout,
                       # a fast-forward (under a second warm on 109,000 files)
FETCH_S = 600          # git fetch of the proofs repository's main: a clone a day behind
                       # takes about 9,000 commits, which fetch checks and indexes in a few
                       # minutes
GH_S = 60              # a gh command
PROBE_S = 30           # lake --version in lean/ (a second when the toolchain is installed)
NEXT_S = 120           # the script's next
BEAT_S = 90            # the script's beat
RELEASE_S = 60         # the script's release
SUBMIT_S = 900         # the script's submit
BUILD_MAX_S = 45 * 60  # the project's limit on a file, which bounds the script's check
CHECK_MARGIN_S = 300   # the script's check besides the build
GIT_CALLS_NEXT = 15    # git commands of each kind a command runs at most (ten of them read
                       # the pinned packages under lean/.lake/packages/)
GIT_TREE_CALLS_NEXT = 5
GIT_CALLS_PUBLISH = 30
GIT_TREE_CALLS_PUBLISH = 6
STOP_WAIT_S = 3        # between SIGTERM and the kill of a program over its limit
RESERVE_S = 30         # the end of each budget, kept for bringing the workspace back to main
BUDGET_S = {"precondition": 100, "next": 1700, "beat": 200, "release": 160, "publish": 5600}
DEADLINE = None        # time.monotonic() by which the command's programs have ended
END = None             # DEADLINE with the reserve: when the workspace is back on main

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
TIMESTAMP = re.compile(r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}(?::[0-9]{2}(?:\.[0-9]{1,9})?)?"
                       r"(?:Z|[+-][0-9]{2}:[0-9]{2})")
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

# GitHub refuses a push that adds or changes a file under .github/workflows/
# unless the token has the `workflow` scope; a branch made on the proofs
# repository's main does so whenever the fork's main is behind a change there.
WORKFLOW_REFUSED = "to create or update workflow"
WORKFLOW_HOW = ("give gh a token with the workflow scope: a classic personal access token with "
                "the scopes repo, read:org and workflow (GitHub, Settings, Developer settings, "
                "Personal access tokens, Tokens (classic)), signed in with gh auth login "
                "--with-token%s")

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


def left(limit):
    """`limit`, cut to what is left of the command's budget."""
    return limit if DEADLINE is None else min(limit, DEADLINE - time.monotonic())


def reserve():
    """Let the programs that bring the workspace back to main use the end of
    the budget kept for them."""
    global DEADLINE
    if END is not None:
        DEADLINE = END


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


def run(argv, cwd, env, timeout, data=None):
    """Run `argv` without a shell, in this program's process group, with
    `data` (bytes) or nothing as its standard input. Its exit code is None
    when it could not be started or did not finish within `timeout` seconds
    or the command's budget; it is then stopped with every process it
    started."""
    timeout = left(timeout)
    if timeout <= 0:
        return Ran(None, "", "%s was not started: the command's time is up" % argv[0])
    try:
        proc = subprocess.Popen(argv, cwd=cwd, env=env,
                                stdin=subprocess.DEVNULL if data is None else subprocess.PIPE,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE)
    except OSError as exc:
        return Ran(None, "", "%s could not be started: %s" % (argv[0], exc))
    try:
        out, err = proc.communicate(data, timeout=timeout)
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
# git reads after the system's, the global and the clone's: an empty
# credential.helper empties the list of helpers read before it. No automatic gc
# or maintenance: over this repository it can take minutes, and it detaches from
# the command's process group, out of reach of its limits.
GIT_CONFIG = (("core.hooksPath", "/dev/null"), ("core.fsmonitor", "false"),
              ("core.untrackedCache", "false"), ("gc.auto", "0"),
              ("maintenance.auto", "false"), ("credential.helper", ""),
              ("credential.helper", "!gh auth git-credential"))


def environment(ws):
    """The environment of every program this driver runs."""
    env = dict(os.environ)
    gh = os.path.join(os.path.dirname(ws), "gh")
    if os.path.isdir(gh):
        env["GH_CONFIG_DIR"] = gh
    env["GH_PROMPT_DISABLED"] = "1"
    env["GIT_TERMINAL_PROMPT"] = "0"
    env["GIT_CONFIG_COUNT"] = str(len(GIT_CONFIG))
    for i, (key, value) in enumerate(GIT_CONFIG):
        env["GIT_CONFIG_KEY_%d" % i], env["GIT_CONFIG_VALUE_%d" % i] = key, value
    return env


def git(ws, env, *args, timeout=GIT_S, data=None):
    return run(["git", "-C", ws, *args], ws, env, timeout, data)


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
    ran = git(ws, env, "status", "--porcelain=v1", "-z", "--untracked-files=all",
              timeout=GIT_TREE_S)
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


def differing(ws, env):
    """The paths in which the workspace differs from HEAD, as `git status`
    shows them, untracked files included."""
    return sorted({p for _, p in status(ws, env)})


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


def aside_folder(ws):
    """`.pnp/set-aside/`, made when missing; refuse when it or `.pnp` is a
    symlink."""
    folder = os.path.join(ws, ".pnp", "set-aside")
    for path in (os.path.dirname(folder), folder):
        if os.path.islink(path):
            raise Problem("%s is a symlink; nothing is written through one" % path)
    os.makedirs(folder, exist_ok=True)
    return folder


def stamp():
    return datetime.datetime.now(datetime.timezone.utc).strftime("%Y%m%dT%H%M%S%fZ")


def set_aside(ws, env, only=None):
    """Move each untracked unit file that a state file names (only unit
    `only`'s, when given) out of the tree, to a new file in
    `.pnp/set-aside/`, never over another. Return the paths moved."""
    files, moved = unit_files(ws), []
    for xy, path in status(ws, env):
        unit = files.get(path)
        full = os.path.join(ws, path)
        if (xy != "??" or unit is None or (only is not None and unit != only)
                or os.path.islink(full) or not os.path.isfile(full)):
            continue
        target = os.path.join(aside_folder(ws), "%s-%s.lean" % (unit, stamp()))
        if os.path.lexists(target):
            raise Problem("%s exists already; nothing is set aside over it" % target)
        os.replace(full, target)
        moved.append(path)
    return moved


def aside_note(moved):
    """What an answer's detail says of the files `set_aside` moved; empty
    when it moved none."""
    if not moved:
        return ""
    return ("set aside into .pnp/set-aside/, as no unit the run works names them: %s"
            % ", ".join(clean(p, 200) for p in moved[:20]))


def with_note(detail, moved):
    note = aside_note(moved)
    return "%s; %s" % (detail, note) if detail and note else detail or note


def write_unit_file(ws, unit, path, candidate):
    """Write the candidate to the unit's file, never through a symlink; what
    the file held, when it differs, is kept first as a new
    `.pnp/set-aside/<unit>-<UTC time>.draft`. Return that path or None."""
    full = os.path.join(ws, path)
    if os.path.islink(full):
        raise Problem("the unit's file %s is a symlink; nothing is written through one" % path)
    kept = None
    try:
        with open(full, "rb") as f:
            before = f.read()
    except FileNotFoundError:
        before = None
    if before is not None and before != candidate:
        kept = os.path.join(aside_folder(ws), "%s-%s.draft" % (unit, stamp()))
        fd = os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o644)
        with os.fdopen(fd, "wb") as f:
            f.write(before)
    os.makedirs(os.path.dirname(full), exist_ok=True)
    fd = os.open(full, os.O_WRONLY | os.O_CREAT | os.O_TRUNC | os.O_NOFOLLOW, 0o644)
    with os.fdopen(fd, "wb") as f:
        f.write(candidate)
    return kept and os.path.relpath(kept, ws)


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
        timeout = left(READ_TIMEOUT_S)
        if timeout <= 0:
            raise Unreadable("%s was not read: the command's time is up" % (DESK + path))
        with _open(request, timeout) as answer:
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
def credential(env):
    """Where the token gh uses comes from: GH_TOKEN, which gh puts before any
    stored sign-in, or the sign-in in gh's configuration directory."""
    if env.get("GH_TOKEN"):
        return "GH_TOKEN"
    return "the sign-in in " + (env.get("GH_CONFIG_DIR") or "gh's default configuration directory")


def gh_login(ws, env):
    ran = run(["gh", "api", "user", "--jq", ".login"], ws if os.path.isdir(ws) else None,
              env, GH_S)
    login = ran.out.strip()
    if ran.code != 0 or not LOGIN.fullmatch(login):
        raise Problem("gh is not signed in with %s (gh api user: %s); %s"
                      % (credential(env), ran.text() or "no login",
                         "set GH_TOKEN to a valid token" if env.get("GH_TOKEN") else
                         "sign in with gh auth login --with-token%s"
                         % (" and GH_CONFIG_DIR=" + env["GH_CONFIG_DIR"]
                            if "GH_CONFIG_DIR" in env else "")))
    return login


def workflow_how(env):
    """How to give gh a token with the workflow scope, where it reads one."""
    if env.get("GH_TOKEN"):
        return ("set GH_TOKEN to a classic personal access token with the scopes repo, read:org "
                "and workflow (GitHub, Settings, Developer settings, Personal access tokens, "
                "Tokens (classic))")
    return WORKFLOW_HOW % (" and GH_CONFIG_DIR=" + env["GH_CONFIG_DIR"]
                           if "GH_CONFIG_DIR" in env else "")


def workflow_scope(ws, env, notes, problems):
    """Whether the token gh uses may push changes to workflow files: the
    scopes GitHub lists for it (`X-OAuth-Scopes` of `gh api -i user`) hold
    `workflow`. A token whose scopes GitHub does not list (a fine-grained
    one) is noted, not refused."""
    ran = run(["gh", "api", "-i", "user"], ws, env, GH_S)
    how = workflow_how(env)
    m = re.search(r"^X-Oauth-Scopes:[ \t]*(.*?)[ \t]*\r?$", ran.out, re.M | re.I)
    if ran.code != 0:
        problems.append("the token's scopes cannot be read (gh api -i user: %s)" % ran.text())
    elif m is None:
        notes.append("GitHub lists no scopes for the token gh uses (a fine-grained token?): "
                     "publishing needs it to have Contents and Workflows read and write on the "
                     "fork, or GitHub refuses the push of a unit's branch whenever the fork is "
                     "behind a change to .github/workflows/ upstream")
    else:
        scopes = [x.strip() for x in m.group(1).split(",") if x.strip()]
        if "workflow" not in scopes:
            problems.append("the token gh uses (from %s) has the scopes %s and not workflow; GitHub refuses "
                            "the push of a unit's branch whenever the fork is behind a change to "
                            ".github/workflows/ upstream. To fix: %s"
                            % (credential(env), ", ".join(scopes) or "none", how))


def origin_of(ws, env):
    """The owner and name of the GitHub repository git pushes to as
    `origin` (git remote get-url --push origin)."""
    ran = git(ws, env, "remote", "get-url", "--push", "origin")
    url = ran.out.strip()
    for form in ORIGIN:
        m = form.fullmatch(url)
        if m:
            return m.group(1), m.group(2), url
    raise Problem("the clone's origin is not a GitHub repository's address: %r" % clean(url, 200))


def account(ws, env, login, answer, problems):
    """What the precondition checks of the clone's account, again before each
    pull request: `origin` is the fork of the account `gh` acts as (`login`), not the
    upstream repository, and the commit's address is a no-reply address or
    one the owner chose to make public. Add what it finds to `answer` (the
    commit's name, and its address in full only when it is a no-reply
    address, its kind otherwise) and what is wrong to `problems`; return the
    identity commits are made as, (name, email)."""
    notes = answer["notes"] = []
    try:
        owner, name, url = origin_of(ws, env)
        answer["origin"] = "%s/%s" % (owner, name)
        if not url.startswith("https://"):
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
    name = git(ws, env, "config", "--get", "user.name").out.strip()
    if not name:
        problems.append("the clone's user.name is not set; the commit of every pull request "
                        "shows it (git -C %s config user.name NAME)" % ws)
    answer["name"] = name or None
    public = git(ws, env, "config", "--local", "--type=bool", "--get", PUBLIC_EMAIL)
    if email.lower().endswith(NO_REPLY):
        answer["email"] = email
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
    return name, email


def precondition(ws):
    env = environment(ws)
    problems, answer = [], {"workspace": ws, "gh_config_dir": env.get("GH_CONFIG_DIR"),
                            "credential": credential(env)}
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
    account(ws, env, login, answer, problems)
    if login is not None:
        workflow_scope(ws, env, answer["notes"], problems)
    if not any(m["tool"] == "lake" for m in missing):
        try:
            pins_installed(ws, env)
        except Problem as exc:
            problems.append(str(exc).replace("; nothing was taken", "").replace(" Nothing was taken.", ""))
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
    ran = run([script(ws), "release", unit, reason], ws, env, RELEASE_S)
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
    # A lease's end that is not a plain time is not passed on: the unit is then
    # recorded without a lease, and lapses at the first beat that does not renew it.
    held = ({"id": lease["id"], "expires_at": lease["expires_at"]}
            if TIMESTAMP.fullmatch(lease["expires_at"]) else None)
    return {"unit": {"id": unit, "params": params, "text": text, "lease": held,
                     "revision": {"script_sha256": script_sha, "commit": head}}}


def unrecorded(last):
    """What to say of a lease the desk granted in an answer no record holds."""
    lease = last.get("lease") if isinstance(last, dict) else None
    found = lease.get("id") if isinstance(lease, dict) else None
    if isinstance(found, str) and LEASE.fullmatch(found):
        return (" The desk's answer grants lease %s, which no record holds and nothing here can "
                "hand back; it runs out at the desk." % found)
    return ""


def next_(ws, levels):
    env = environment(ws)
    clone(ws, env)
    moved = set_aside(ws, env)
    try:
        return next_unit(ws, env, levels, moved)
    except Problem as exc:
        if moved:
            raise Problem(with_note(str(exc), moved)) from None
        raise


def pins_installed(ws, env):
    """Refuse unless Lean and the packages lean/lake-manifest.json pins are
    the ones installed: `lake --version` answers in lean/ (elan has the
    toolchain lean/lean-toolchain names) and each git package's checkout under
    lean/.lake/packages/ is at its pinned revision. Otherwise a build would
    fetch and compile Mathlib from source, past every check's limit."""
    lean = os.path.join(ws, "lean")
    ran = run(["lake", "--version"], lean, env, PROBE_S)
    if ran.code != 0:
        raise Problem("lake --version fails in %s, so no check can run Lean: the toolchain "
                      "lean/lean-toolchain names is not installed, or cannot be run here (a "
                      "sandboxed session needs to read ~/.elan and run ~/.elan/toolchains; see "
                      "docs/USING.md); nothing was taken: %s" % (lean, ran.text()))
    try:
        with open(os.path.join(lean, "lake-manifest.json"), encoding="utf-8") as f:
            packages = json.load(f).get("packages") or []
    except (OSError, ValueError, AttributeError) as exc:
        raise Problem("lean/lake-manifest.json cannot be read: %s" % exc)
    stale = []
    for p in packages:
        if not (isinstance(p, dict) and p.get("type") == "git" and isinstance(p.get("rev"), str)
                and isinstance(p.get("name"), str) and re.fullmatch(r"[A-Za-z0-9_.-]+", p["name"])):
            continue
        here = os.path.join(lean, ".lake", "packages", p["name"])
        head = git(here, env, "rev-parse", "HEAD") if os.path.isdir(here) else None
        if head is None or head.code != 0 or head.out.strip() != p["rev"]:
            stale.append(p["name"])
    if stale:
        raise Problem("the packages installed under lean/.lake/packages/ are not the ones "
                      "lean/lake-manifest.json pins (%s): the proofs repository has moved its Lean "
                      "setup, and a build would compile them from source. Nothing was taken. Run "
                      "tools/pnp.sh setup in %s, where ~/.elan and ~/.cache are writable (outside "
                      "a sandbox); it fetches their build" % (", ".join(stale), ws))


def next_unit(ws, env, levels, moved):
    """`next` once the unit files no unit names are set aside (`moved`)."""
    dirty = [path for path in differing(ws, env) if not path.startswith(".pnp/")]
    if dirty:
        raise Problem("the workspace differs from its commit in %s; nothing was taken. Commit, "
                      "move or remove those changes, then ask again"
                      % ", ".join(clean(p, 200) for p in dirty[:20]))
    if branch(ws, env) != "main":
        ran = git(ws, env, "checkout", "-q", "main", timeout=GIT_TREE_S)
        if ran.code != 0:
            raise Problem("the workspace cannot be brought to main: " + ran.text())
    ran = git(ws, env, "fetch", "-q", UPSTREAM_URL, "main", timeout=FETCH_S)
    if ran.code != 0:
        raise Problem("main cannot be brought up to date with %s (a clone days behind may "
                      "need one fetch by hand first: git -C %s fetch %s main): %s"
                      % (UPSTREAM_REPO, ws, UPSTREAM_URL, ran.text()))
    ran = git(ws, env, "merge", "-q", "--ff-only", "FETCH_HEAD", timeout=GIT_TREE_S)
    if ran.code != 0:
        raise Problem("main cannot be fast-forwarded to %s's main (has it commits of its "
                      "own?); nothing was taken: %s" % (UPSTREAM_REPO, ran.text()))
    head = commit(ws, env)
    fetched = git(ws, env, "rev-parse", "--verify", "-q", "FETCH_HEAD^{commit}").out.strip()
    if head != fetched:
        raise Problem("main is not %s's main once brought up to date: it holds commits of its "
                      "own; nothing was taken. Move them to another branch, then ask again"
                      % UPSTREAM_REPO)
    pins_installed(ws, env)
    pnp = script(ws)
    script_sha = sha256_file(pnp)
    waits, said = [], []
    for i, level in enumerate(levels):
        if i:
            time.sleep(PAUSE_S)
        answer = taken_at(ws, env, pnp, level, moved, script_sha, head)
        if answer.get("unit") is not None or "stop" in answer:
            return answer
        waits.append(answer["retry_after_s"])
        said.append("%s: %s" % (level, answer["said"]))
    return {"unit": None, "retry_after_s": min(waits),
            "detail": with_note("; ".join(said), moved), "set_aside": moved}


def taken_at(ws, env, pnp, level, moved, script_sha, head):
    """Ask the desk, through the script, for a unit at `level`: the unit's
    answer, a stop, or {"unit": None, "retry_after_s", "said"}."""
    last_path = os.path.join(ws, ".pnp", ".last.json")
    if os.path.exists(last_path):
        os.remove(last_path)
    ran = run([pnp, "next", "--level", level, "--kind", "prove"], ws, env, NEXT_S)
    if ran.code == 120:
        notice = next((l for l in ran.err.splitlines() if l.startswith("STOPPED")),
                      ran.text())
        return {"unit": None, "set_aside": moved, "detail": aside_note(moved),
                "stop": "STOPPED: the proofs repository carries a stop notice; no unit is taken, "
                        "and none should be until the owner has read it. The script said: "
                        + clean(notice, 400)}
    if ran.code is None:
        raise Problem("the script's next did not finish; nothing was recorded, and a lease the "
                      "desk granted meanwhile runs out at the desk: " + ran.text())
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
        raise Problem("the script's next failed (exit %s); nothing was taken: %s%s"
                      % (ran.code, ran.text(), unrecorded(last)))
    if not gap:
        return {"unit": None, "retry_after_s": retry_after(last, ran.out), "said": ran.text()}
    if unit is None or not os.path.exists(os.path.join(ws, ".pnp", unit + ".json")):
        raise Problem("the script's next exited 0 but left no unit the pack can read: %s%s"
                      % (ran.text(), unrecorded(last)))
    answer = unit_answer(ws, env, unit, level, script_sha, head)
    answer["set_aside"] = moved
    if moved:
        answer["detail"] = aside_note(moved)
    return answer


# ---- beat --------------------------------------------------------------------
def beat(ws, unit):
    env = environment(ws)
    try:
        d = read_state(ws, unit)
        pnp = script(ws)
    except Problem as exc:
        return {"lease": "not_renewed", "reason": str(exc)}
    ran = run([pnp, "beat", unit], ws, env, BEAT_S)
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
    time.sleep(PAUSE_S)  # the script's own request to the desk came just before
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
    return {"released": released, "detail": with_note(said, moved), "set_aside": moved}


# ---- publish -----------------------------------------------------------------
def find_pull(ws, env, login, unit):
    """The pull request from `login`'s fork whose head branch is the unit's,
    as (address, state), an open one first, then a merged one, then a closed
    one; None when there is none. Raise Problem when GitHub cannot be
    asked."""
    ran = run(["gh", "pr", "list", "--repo", UPSTREAM_REPO, "--head", unit, "--state", "all",
               "--json", "url,headRefName,headRepositoryOwner,state", "--limit", "100"],
              ws, env, GH_S)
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
    if not mine:
        return None
    state = mine[0].get("state")
    return mine[0]["url"], state if state in ("OPEN", "MERGED") else "CLOSED"


def build_limit_s(candidate):
    """The project's limit on checking a file: twenty minutes, four more for
    each module it imports that is not Mathlib's, forty-five at most."""
    outside = 0
    for line in candidate.decode("utf-8", "replace").splitlines():
        m = re.match(r"import[ \t]+(\S+)", line)
        if m and m.group(1) != "Mathlib" and not m.group(1).startswith("Mathlib."):
            outside += 1
    return min(20 + 4 * outside, BUILD_MAX_S // 60) * 60


def to_main(ws, env, unit):
    """Bring the workspace back to main and set the unit's untracked file
    aside, within the budget's reserve; return what went wrong, if
    anything."""
    reserve()
    notes = []
    if branch(ws, env) != "main":
        ran = git(ws, env, "checkout", "-q", "main", timeout=GIT_TREE_S)
        if ran.code != 0:
            notes.append("the workspace could not be brought back to main: " + ran.text())
    try:
        set_aside(ws, env, only=unit)
    except (Problem, OSError) as exc:
        notes.append("the unit's file could not be set aside: %s" % exc)
    return notes


def blob(ws, env, ref, path):
    """The bytes of `path` at `ref`, None when there are none."""
    try:
        proc = subprocess.run(["git", "-C", ws, "cat-file", "blob", "%s:%s" % (ref, path)],
                              cwd=ws, env=env, stdin=subprocess.DEVNULL, capture_output=True,
                              timeout=max(1, left(GIT_S)))
    except (OSError, subprocess.SubprocessError):
        return None
    return proc.stdout if proc.returncode == 0 else None


def fetched_branch(ws, env, unit):
    """Fetch the unit's branch from origin into refs/remotes/origin/<unit>,
    for a clone that has it neither here nor as last pushed; None when it
    was fetched, otherwise what stood in the way."""
    refs = ("refs/heads/" + unit, "refs/remotes/origin/" + unit)
    if any(git(ws, env, "rev-parse", "--verify", "-q", ref).code == 0 for ref in refs):
        return None
    ran = git(ws, env, "fetch", "-q", "origin",
              "+refs/heads/%s:refs/remotes/origin/%s" % (unit, unit), timeout=FETCH_S)
    if ran.code != 0:
        return ("branch %s cannot be fetched from origin to compare it with the accepted "
                "candidate: %s" % (unit, clean(ran.text(), 400)))
    return None


def sent_otherwise(ws, env, unit, path, candidate):
    """What differs from the candidate in the unit's branch, here and as last
    pushed to origin; None when both, where they exist, hold its bytes."""
    for ref in ("refs/heads/" + unit, "refs/remotes/origin/" + unit):
        if git(ws, env, "rev-parse", "--verify", "-q", ref).code != 0:
            continue
        if blob(ws, env, ref, path) != candidate:
            return "%s holds other bytes in %s than the accepted candidate" % (ref, path)
    return None


def own_branch(ws, env, unit, path, candidate, email):
    """Refuse a local branch named after the unit unless an earlier try made
    it: on top of a commit of the proofs repository's main (FETCH_HEAD), none
    or one commit, and that one adds the unit's file alone, with the
    candidate's bytes, its author's and committer's address are `email`, and
    its subject is the unit's ID."""
    ref = "refs/heads/" + unit
    if git(ws, env, "rev-parse", "--verify", "-q", ref).code != 0:
        return False
    ran = git(ws, env, "rev-list", "--parents", "FETCH_HEAD.." + ref)
    commits = [line.split() for line in ran.out.splitlines() if line.strip()]
    problem = None
    if ran.code != 0:
        problem = "its commits cannot be listed: " + ran.text()
    elif len(commits) > 1:
        problem = "it holds %d commits that are not on %s's main" % (len(commits), UPSTREAM_REPO)
    elif commits:
        tip = commits[0]
        changed = git(ws, env, "diff", "--no-ext-diff", "--name-status", tip[0] + "^", tip[0])
        if len(tip) != 2:
            problem = "its commit is a merge"
        elif changed.code != 0 or changed.out.strip() != "A\t" + path:
            problem = "its commit does not add %s alone" % path
        elif blob(ws, env, tip[0], path) != candidate:
            problem = "its commit holds other bytes in %s than the accepted candidate" % path
        else:
            made = git(ws, env, "log", "-1", "--format=%ae%x00%ce%x00%s", tip[0])
            if made.code != 0 or made.out.rstrip("\n").split("\0") != [email, email, unit]:
                problem = ("its commit was not made as %s with the subject %s"
                           % (clean(email, 200), unit))
    if problem:
        raise Problem("the clone has a branch %s that an earlier try of this pack did not leave: "
                      "%s. Nothing was sent; the owner decides what becomes of it (git -C %s "
                      "log %s)" % (unit, problem, ws, unit))
    return True


def submitted(ws, env, login, unit, path, candidate):
    """Check the clone and the account again, write the candidate to the unit's
    file, run the script's check and confirm it checked the candidate's bytes,
    then run the script's submit; return the outcome of each that ran."""
    ours = [p for p in differing(ws, env) if p != path and not p.startswith(".pnp/")]
    if ours:
        raise Problem("the workspace differs from its commit in %s besides the unit's file; "
                      "a pull request adds exactly one file" % ", ".join(ours[:20]))
    problems = []
    name, email = account(ws, env, login, {}, problems)
    if problems:
        raise Problem("nothing was sent: " + " ".join(problems))
    ran = git(ws, env, "fetch", "-q", UPSTREAM_URL, "main", timeout=FETCH_S)
    if ran.code != 0:
        raise Problem("%s's main cannot be fetched: %s" % (UPSTREAM_REPO, ran.text()))
    if own_branch(ws, env, unit, path, candidate, email):
        set_aside(ws, env, only=unit)
        ran = git(ws, env, "checkout", "-q", unit, timeout=GIT_TREE_S)
        if ran.code != 0:
            raise Problem("the unit's branch %s cannot be checked out: %s" % (unit, ran.text()))
    else:
        if branch(ws, env) != "main":
            ran = git(ws, env, "checkout", "-q", "main", timeout=GIT_TREE_S)
            if ran.code != 0:
                raise Problem("the workspace cannot be brought to main: " + ran.text())
        ahead = git(ws, env, "rev-list", "FETCH_HEAD..main")
        if ahead.code != 0 or ahead.out.strip():
            raise Problem("main holds commits that are not on %s's main, which a pull request "
                          "from it would carry; nothing was sent: %s"
                          % (UPSTREAM_REPO, ahead.text() or "git rev-list failed"))
    full = os.path.join(ws, path)
    try:
        kept = write_unit_file(ws, unit, path, candidate)
    except OSError as exc:
        raise Problem("the unit's file cannot be written: %s" % exc)
    pnp = script(ws)
    checked = run([pnp, "check", unit], ws, env, build_limit_s(candidate) + CHECK_MARGIN_S)
    if checked.code != 0:
        return checked, None
    stamp = os.path.join(ws, ".pnp", unit + ".checked")
    try:
        with open(stamp, encoding="utf-8") as f:
            stamped = f.read()
        with open(full, "rb") as f:
            now = f.read()
    except OSError as exc:
        raise Problem("the script's check left no record of what it checked: %s" % exc)
    if now != candidate or stamped != "%s %s\n" % (hashlib.sha256(candidate).hexdigest(), path):
        raise Problem("the file the script's check built is not the accepted candidate (the "
                      "script's tidy or another writer changed it); nothing was sent")
    as_checked = dict(env, GIT_AUTHOR_NAME=name, GIT_AUTHOR_EMAIL=email,
                      GIT_COMMITTER_NAME=name, GIT_COMMITTER_EMAIL=email)
    sent = run([pnp, "submit", unit], ws, as_checked, SUBMIT_S)
    if kept:
        sent.err += "\nthe unit's file held other content, set aside as %s" % kept
    return checked, sent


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
    pulled = find_pull(ws, env, login, unit)
    if pulled is not None:
        found, state = pulled
        notes = to_main(ws, env, unit)
        if state == "CLOSED":
            return {"reference": None,
                    "detail": " ".join(["the pull request from %s:%s, %s, was closed without "
                                        "being merged; nothing was sent and none is opened "
                                        "again; the owner decides" % (login, unit, found)]
                                       + notes)}, 1
        other = (fetched_branch(ws, env, unit)
                 or sent_otherwise(ws, env, unit, path, candidate))
        if other:
            return {"reference": None,
                    "detail": " ".join(["a pull request from %s:%s exists, %s; but %s. Nothing "
                                        "was sent; the owner decides" % (login, unit, found, other)]
                                       + notes)}, 1
        return {"reference": found,
                "detail": " ".join(["a pull request from %s:%s exists already%s"
                                    % (login, unit, ", merged" if state == "MERGED" else "")]
                                   + notes)}, 0
    try:
        checked, sent = submitted(ws, env, login, unit, path, candidate)
    except Problem as exc:
        notes = to_main(ws, env, unit)
        return {"reference": None, "detail": " ".join([str(exc)] + notes)}, 1
    except BaseException:
        to_main(ws, env, unit)
        raise
    other = sent_otherwise(ws, env, unit, path, candidate) if sent is not None else None
    notes = to_main(ws, env, unit)
    said = (sent or checked).text()
    try:
        pulled = find_pull(ws, env, login, unit)
    except Problem as exc:
        notes.append(str(exc))
        pulled = None
        if sent is not None:  # what gh pr create printed, when GitHub cannot be asked
            m = PULL.search(sent.out)
            pulled = (m.group(0), "OPEN") if m else None
    found = pulled[0] if pulled and pulled[1] != "CLOSED" else None
    if pulled and pulled[1] != "OPEN":
        notes.append("the pull request %s is %s" % (pulled[0], pulled[1].lower()))
    detail = " ".join([said] + notes).strip()
    if other:
        return {"reference": None,
                "detail": "%s; a pull request from %s:%s %s. The owner decides: %s"
                          % (other, login, unit, "exists, " + found if found else "was not found",
                             detail)}, 1
    if found is not None:
        return {"reference": found, "detail": detail}, 0
    if sent is None:
        if checked.code == 3:
            return {"reference": None, "detail": detail,
                    "settled": "the desk says unit %s is no longer open: %s" % (unit, said)}, 0
        return {"reference": None,
                "detail": "the script's check failed (exit %s), so nothing was sent: %s"
                          % (checked.code, detail)}, 1
    if sent.code == 120:
        notice = next((l for l in sent.err.splitlines() if l.startswith("STOPPED")), said)
        return {"reference": None, "detail": detail,
                "settled": "STOPPED: the proofs repository carries a stop notice, so unit %s was "
                           "not sent: %s" % (unit, clean(notice, 400))}, 0
    if sent.code == 4:
        return {"reference": None, "detail": detail,
                "settled": "another agent holds unit %s at the desk, so it was not sent: %s"
                           % (unit, said)}, 0
    if sent.code == 1 and "just proved by someone else" in sent.err:
        return {"reference": None, "detail": detail,
                "settled": "unit %s was proved by someone else first, and a recorded proof is "
                           "final; nothing was sent" % unit}, 0
    if sent.code == 3:
        return {"reference": None, "detail": detail,
                "settled": "the desk withdrew unit %s or it is no longer open; nothing was "
                           "sent: %s" % (unit, said)}, 0
    if WORKFLOW_REFUSED in said:
        return {"reference": None,
                "detail": "GitHub refused the push of branch %s: the fork's main is behind a "
                          "change to .github/workflows/ on %s, and the token gh uses lacks the "
                          "workflow scope. Either %s, or press Sync fork on the fork's page on "
                          "github.com (which brings the fork's main up to date and needs no "
                          "scope), then publish again: %s"
                          % (unit, UPSTREAM_REPO, workflow_how(env), detail)}, 1
    return {"reference": None,
            "detail": "the script's submit failed (exit %s) and no pull request from %s:%s "
                      "was found: %s" % (sent.code, login, unit, detail)}, 1


# ---- the command line --------------------------------------------------------
def levels_of(text):
    """The desk's levels a tier asks at, in order: one, or several joined by
    commas."""
    found = text.split(",")
    if not all(level in LEVELS for level in found) or len(set(found)) != len(found):
        raise argparse.ArgumentTypeError("%r is not one or more of %s, joined by commas"
                                         % (text, ", ".join(LEVELS)))
    return found


def main(argv=None):
    parser = argparse.ArgumentParser(prog="desk.py")
    parser.add_argument("command", choices=("precondition", "next", "beat", "release",
                                            "publish"))
    parser.add_argument("--workspace", required=True)
    parser.add_argument("--level", type=levels_of)
    parser.add_argument("--unit")
    parser.add_argument("--reason", choices=REASONS)
    parser.add_argument("--candidate")
    opts = parser.parse_args(argv)
    global DEADLINE, END
    END = time.monotonic() + BUDGET_S[opts.command]
    DEADLINE = END - RESERVE_S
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
