"""The execution sandbox for every program the server runs.

A program written by an agent must not be able to change or read what the
acceptance rules depend on. Wrapped in the sandbox, a program cannot use the
network, cannot signal a process outside the sandbox (the server and Cyoda
among them), can write only inside its working directory, and cannot read under
the hidden paths (the server's data directory) except the paths it was given:
the candidate, the checker, the pack copy and held-out data. It may read
everything else, so system, runtime and toolchain paths keep working. This is
not a guarantee against a determined hostile program.

On macOS the mechanism is `sandbox-exec` with a profile generated for each
call; on Linux it is `bubblewrap`. Where neither can start a sandbox, for
example when the server itself runs inside one, programs run unwrapped and
`kind()` says `none`. Setting the environment variable `ARF_SANDBOX=none`
forces that, to run the server without a sandbox deliberately.

Nothing here is looked up on `PATH`: the mechanisms are named by absolute path
in system directories, and the programs the server runs find theirs on the
directories of `exec_path`, which `arf setup` records.
"""
from __future__ import annotations

import functools
import os
import subprocess
from pathlib import Path
from typing import Sequence

KINDS = ("seatbelt", "bubblewrap", "none")
# Where each mechanism's program may be: the first that exists is used.
EXECUTABLES = {"seatbelt": ("/usr/bin/sandbox-exec",),
               "bubblewrap": ("/usr/bin/bwrap", "/bin/bwrap")}
# The command a probe runs.
TRUE = ("/usr/bin/true", "/bin/true")
# The directories a program the server runs finds programs on, unless the
# configuration names others.
DEFAULT_EXEC_PATH = ("/usr/bin", "/bin", "/usr/sbin", "/sbin")

_SEATBELT_PROBE = "(version 1)(allow default)"

# The host filesystem read-only, a fresh /dev, and a fresh /proc in new
# namespaces for everything bubblewrap can unshare, the network and process
# IDs among them. With the host's /proc a program could reach the server's
# own view of the hidden paths through /proc/<pid>/root, and signal it.
_BWRAP_BASE = ["--ro-bind", "/", "/", "--dev", "/dev", "--unshare-all", "--proc", "/proc"]


def _started(argv: list[str]) -> bool:
    try:
        return subprocess.run(argv, capture_output=True, stdin=subprocess.DEVNULL,
                              timeout=30).returncode == 0
    except (OSError, subprocess.SubprocessError):
        return False


def _first(candidates: Sequence[str]) -> str:
    """The first of `candidates` that is a file, or the first when none is."""
    return next((path for path in candidates if os.path.isfile(path)), candidates[0])


def _executable(mechanism: str) -> str:
    return _first(EXECUTABLES[mechanism])


def environment(exec_path: Sequence[str], workdir: Path) -> dict[str, str]:
    """The whole environment of a program the server runs: the configured
    directories as its PATH, and its working directory for temporary files."""
    return {"PATH": os.pathsep.join(str(d) for d in exec_path), "TMPDIR": str(workdir)}


@functools.cache
def _detect() -> str:
    """The mechanism that can start a trivial sandbox here. Probed once per process."""
    true = _first(TRUE)
    if _started([_executable("seatbelt"), "-p", _SEATBELT_PROBE, "--", true]):
        return "seatbelt"
    if _started([_executable("bubblewrap"), *_BWRAP_BASE, "--", true]):
        return "bubblewrap"
    return "none"


def kind() -> str:
    """`seatbelt`, `bubblewrap` or `none`: the sandbox programs run in."""
    if os.environ.get("ARF_SANDBOX") == "none":
        return "none"
    return _detect()


def _resolved(paths: Sequence[Path]) -> list[Path]:
    return [Path(p).resolve() for p in paths]


def _quote(path: Path) -> str:
    """A path as a string literal of the sandbox profile language."""
    return '"' + str(path).replace("\\", "\\\\").replace('"', '\\"') + '"'


def _under(path: Path, roots: Sequence[Path]) -> bool:
    return any(path == root or root in path.parents for root in roots)


def seatbelt_profile(workdir: Path, readable: Sequence[Path], hidden: Sequence[Path]) -> str:
    """The `sandbox-exec` profile for one execution. Later rules take
    precedence over earlier ones, so each allowance follows the denial it
    makes an exception to."""
    work = Path(workdir).resolve()
    given, secret = _resolved(readable), _resolved(hidden)
    # The directories on the way to a given path under a hidden one: a program
    # may look them up (stat) but not list or read them.
    lookups = sorted({parent for path in given for parent in path.parents
                      if _under(parent, secret)})
    rules = ["(version 1)",
             "(allow default)",
             "(deny network*)",
             "(deny signal (target others))",
             "(deny file-write*)",
             f"(allow file-write* (subpath {_quote(work)}))",
             '(allow file-write* (literal "/dev/null") (subpath "/dev/fd"))']
    rules += [f"(deny file-read* (subpath {_quote(path)}))" for path in secret]
    rules += [f"(allow file-read-metadata (literal {_quote(path)}))" for path in lookups]
    rules += [f"(allow file-read* (subpath {_quote(path)}))" for path in [*given, work]]
    return "\n".join(rules) + "\n"


def bubblewrap_options(workdir: Path, readable: Sequence[Path],
                       hidden: Sequence[Path]) -> list[str]:
    """The `bwrap` options for one execution: the filesystem read-only, new
    namespaces with a fresh /proc and no network, an empty tmpfs over each
    hidden directory, the given paths under them bound back read-only, and
    the working directory writable."""
    work = Path(workdir).resolve()
    secret = [p for p in _resolved(hidden) if p.is_dir()]
    options = list(_BWRAP_BASE)
    for path in secret:
        options += ["--tmpfs", str(path)]
    for path in _resolved(readable):
        if _under(path, secret):
            options += ["--ro-bind-try", str(path), str(path)]
    options += ["--bind", str(work), str(work), "--chdir", str(work),
                "--die-with-parent", "--new-session"]
    return options


def wrap(argv: list[str], workdir: Path, readable: Sequence[Path],
         hidden: Sequence[Path]) -> list[str]:
    """`argv` prefixed to run in the sandbox, or unchanged when there is none.
    `--` ends the mechanism's options, so nothing in `argv` is read as one."""
    mechanism = kind()
    if mechanism == "seatbelt":
        return [_executable(mechanism), "-p", seatbelt_profile(workdir, readable, hidden),
                "--", *argv]
    if mechanism == "bubblewrap":
        return [_executable(mechanism), *bubblewrap_options(workdir, readable, hidden),
                "--", *argv]
    return list(argv)
