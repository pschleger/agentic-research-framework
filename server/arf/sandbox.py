"""The execution sandbox for every program the server runs.

A program written by an agent must not be able to change or read what the
acceptance rules depend on. Wrapped in the sandbox, a program cannot use the
network, cannot signal a process outside the sandbox (the server and Cyoda
among them), can write only inside its working directory, and cannot read under
the owner's home directory or the hidden paths (the server's data directory)
except the paths it was given (the candidate, the checker, the pack copy and
held-out data), its working directory, and the toolchains that the
directories of `exec_path` name. It may read everything else, which is the
system and what is installed outside the home directory. This is not a
guarantee against a determined hostile program.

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
    """The whole environment the server gives a program it runs: the
    configured directories as its PATH, and its working directory for
    temporary files. Nothing of the server's own environment is passed on.
    A sandbox mechanism may add a variable of its own, as bubblewrap adds a
    PWD that names the working directory."""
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


def _private(home: Path | None) -> list[Path]:
    """The owner's home directory, which a program may not read: `home`, or
    the home directory of the user the server runs as. None where there is no
    home directory apart from the filesystem's root."""
    found = Path(home if home is not None else os.path.expanduser("~")).resolve()
    return [found] if found.is_absolute() and found != Path(found.anchor) else []


def _toolchains(exec_path: Sequence[str], private: Sequence[Path]) -> list[Path]:
    """What the directories of `exec_path` make readable under the home
    directory: each directory as named and as it really is, and, for a
    directory named `bin`, the installation it belongs to, since an
    interpreter there needs the libraries beside it."""
    found: list[Path] = []
    for directory in exec_path:
        named, real = Path(os.path.abspath(directory)), Path(directory).resolve()
        for path in (named, real, *([real.parent] if real.name == "bin" else [])):
            if _under(path, private) and path not in private and path not in found:
                found.append(path)
    return found


def toolchain_paths(exec_path: Sequence[str], home: Path | None = None) -> list[Path]:
    """What `exec_path` makes readable to a sandboxed program under the home
    directory (see `_toolchains`)."""
    return _toolchains(exec_path, _private(home))


def _links(exec_path: Sequence[str], private: Sequence[Path]) -> list[tuple[str, Path]]:
    """The symbolic links under the home directory through which a directory
    of `exec_path` is named, each as (its target as it stands, the link). A
    link whose target is reached through another link brings that one too."""
    found: dict[Path, str] = {}
    pending = [Path(os.path.abspath(directory)) for directory in exec_path]
    while pending and len(found) < 64:  # a loop of links ends here
        path = pending.pop()
        for step in (*reversed(path.parents), path):
            if (step not in found and _under(step, private) and step not in private
                    and step.is_symlink()):
                found[step] = os.readlink(step)
                through = os.path.join(step.parent, found[step], path.relative_to(step))
                pending.append(Path(os.path.normpath(through)))
                break
    return [(target, link) for link, target in found.items()]


def _lookups(readable: Sequence[Path], denied: Sequence[Path]) -> list[Path]:
    """The directories on the way to a readable path under a denied one: a
    program may look them up (stat) but not list or read them."""
    return sorted({parent for path in readable for parent in path.parents
                   if _under(parent, denied)})


def seatbelt_profile(workdir: Path, readable: Sequence[Path], hidden: Sequence[Path],
                     exec_path: Sequence[str] = (), home: Path | None = None) -> str:
    """The `sandbox-exec` profile for one execution. Later rules take
    precedence over earlier ones, so each allowance follows the denial it
    makes an exception to, and no other. Reads are denied under the home
    directory, except the toolchains of `exec_path`; then under the hidden
    paths, whatever a toolchain's allowance covers; and last the paths given
    as readable and the working directory are allowed. Everything else stays
    readable, which is the system and whatever is installed outside the home
    directory."""
    work = Path(workdir).resolve()
    private, secret = _private(home), _resolved(hidden)
    toolchains, given = _toolchains(exec_path, private), [*_resolved(readable), work]

    def deny(paths: Sequence[Path]) -> list[str]:
        return [f"(deny file-read* (subpath {_quote(path)}))" for path in paths]

    def allow(paths: Sequence[Path], under: Sequence[Path]) -> list[str]:
        return ([f"(allow file-read-metadata (literal {_quote(path)}))"
                 for path in _lookups(paths, under)]
                + [f"(allow file-read* (subpath {_quote(path)}))" for path in paths])

    rules = ["(version 1)",
             "(allow default)",
             "(deny network*)",
             "(deny signal (target others))",
             "(deny file-write*)",
             f"(allow file-write* (subpath {_quote(work)}))",
             '(allow file-write* (literal "/dev/null") (subpath "/dev/fd"))']
    rules += deny(private) + allow(toolchains, private)
    # The hidden paths are denied after the toolchains are allowed: a
    # toolchain whose installation contains a hidden path does not open it.
    rules += deny(secret) + allow(given, [*private, *secret])
    return "\n".join(rules) + "\n"


def bubblewrap_options(workdir: Path, readable: Sequence[Path], hidden: Sequence[Path],
                       exec_path: Sequence[str] = (), home: Path | None = None) -> list[str]:
    """The `bwrap` options for one execution: the filesystem read-only, new
    namespaces with a fresh /proc and no network, and the working directory
    writable. An empty tmpfs covers the home directory; the toolchains of
    `exec_path` are bound back read-only at their real places, and the links
    they are named through are made again. Then an empty tmpfs covers each
    hidden directory, also inside a toolchain that was bound back, and last
    the given paths under either are bound back read-only."""
    work = Path(workdir).resolve()
    private = [p for p in _private(home) if p.is_dir()]
    secret = [p for p in _resolved(hidden) if p.is_dir()]
    options = list(_BWRAP_BASE)
    for path in private:
        options += ["--tmpfs", str(path)]
    for target, link in _links(exec_path, private):
        options += ["--symlink", target, str(link)]
    for path in _toolchains(exec_path, private):
        if path == path.resolve():  # never at a path through a link made above
            options += ["--ro-bind-try", str(path), str(path)]
    for path in secret:
        options += ["--tmpfs", str(path)]
    for path in _resolved(readable):
        if _under(path, [*private, *secret]):
            options += ["--ro-bind-try", str(path), str(path)]
    options += ["--bind", str(work), str(work), "--chdir", str(work),
                "--die-with-parent", "--new-session"]
    return options


def wrap(argv: list[str], workdir: Path, readable: Sequence[Path], hidden: Sequence[Path],
         exec_path: Sequence[str] = DEFAULT_EXEC_PATH, home: Path | None = None) -> list[str]:
    """`argv` prefixed to run in the sandbox, or unchanged when there is none.
    `--` ends the mechanism's options, so nothing in `argv` is read as one.
    `exec_path` names the directories the program finds programs on, whose
    toolchains stay readable under the home directory; `home` stands in for
    the home directory of the user the server runs as."""
    mechanism = kind()
    if mechanism == "seatbelt":
        return [_executable(mechanism), "-p",
                seatbelt_profile(workdir, readable, hidden, exec_path, home), "--", *argv]
    if mechanism == "bubblewrap":
        return [_executable(mechanism),
                *bubblewrap_options(workdir, readable, hidden, exec_path, home), "--", *argv]
    return list(argv)
