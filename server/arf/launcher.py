"""`arf`: the command the owner runs, outside any sandbox, to start a research
session and to manage the ledger server.

    arf [-- ARGS...]                  start a session in the current directory
    arf setup [--store cyoda|file] [--exec-path DIR]... [--session-executable PATH]...
              [--session-command CMD...]
    arf status | arf stop | arf reopen
    arf pack add PATH [--accept-changes] [--adopt-checker]
    arf heldout import PACK PATH
    arf export RUN

Starting a session makes sure the ledger server is running (starting
`arf-server` detached when it is not), offers each pack under `./packs` to it,
runs the owner's session command with `--plugin-dir` naming the plugin and any
ARGS after it, and tells the server over the control socket which process it
started, so that process's Claude is the session: the process in that tree
whose executable lies where `arf setup` recorded the session's to be. The plugin reaches a session
only this way; it is never enabled in Claude Code's settings.
"""
from __future__ import annotations

import argparse
import contextlib
import dataclasses
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import tomllib
import urllib.request
from pathlib import Path
from typing import Iterator

from . import config, control, sandbox
from .cyoda.instance import CyodaInstance
from .serverd import SOCKET, running_server

# The server's address as the plugin's files carry it.
PLUGIN_ADDRESS = f"127.0.0.1:{config.DEFAULT_PORT}"
# Seconds the launcher waits for a starting server before it says so.
START_NOTICE = 5.0
STOP_TIMEOUT = 30.0
# Seconds a control request may take before the launcher says it is waiting.
# The server answers some requests only once a running check is done.
WAIT_NOTICE = 2.0
DEFAULT_SESSION_COMMAND = ["claude"]
# The cyoda-go release the ledger's store is written and tested against.
CYODA_VERSION = "0.9.1"
# The pinned install of the `cyoda` binary, as `cyoda help install` gives it.
CYODA_INSTALL = ("curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/"
                 "install.sh | CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh")

# Started in place of the session command, the gate waits for one byte on the
# pipe named by its first argument, then execs the command, which keeps the
# gate's PID and start time: the process the server has registered. It runs
# isolated (-I -S), so it imports nothing from the project or site-packages.
# Python ignores SIGPIPE and SIGXFSZ, which an exec keeps, and handles SIGINT
# with a traceback; the gate gives all three their default handling.
GATE = """\
import os, signal, sys
for name in ("SIGINT", "SIGPIPE", "SIGXFSZ"):
    if hasattr(signal, name):
        signal.signal(getattr(signal, name), signal.SIG_DFL)
wait = int(sys.argv[1])
if os.read(wait, 1) != b"g":
    os._exit(1)
os.close(wait)
try:
    os.execvp(sys.argv[2], sys.argv[2:])
except OSError as exc:
    sys.stderr.write(f"arf: cannot run the session command {sys.argv[2]!r}: {exc}\\n")
    os._exit(127)
"""


class LaunchError(Exception):
    """A failure to report to the owner, with the exit status to end with."""

    def __init__(self, message: str, status: int = 1) -> None:
        super().__init__(message)
        self.status = status


def plugin_dir() -> Path:
    """The plugin the launcher loads: `ARF_PLUGIN_DIR` if set, else the
    `plugin/` folder of the installed package."""
    override = os.environ.get("ARF_PLUGIN_DIR")
    return Path(override) if override else Path(__file__).resolve().parent / "plugin"


@contextlib.contextmanager
def session_plugin_dir(port: int) -> Iterator[Path]:
    """The plugin directory to give a session whose server listens on `port`.
    On the default port it is the installed plugin itself. On another, it is
    a copy in a new temporary directory, removed afterwards, in which every
    `127.0.0.1:47615` names `port` instead."""
    source = plugin_dir()
    if port == config.DEFAULT_PORT:
        yield source
        return
    temp = Path(tempfile.mkdtemp(prefix="arf-plugin-"))
    try:
        copy = temp / "arf"
        shutil.copytree(source, copy)
        old, new = PLUGIN_ADDRESS.encode(), f"127.0.0.1:{port}".encode()
        for path in copy.rglob("*"):
            if path.is_file():
                data = path.read_bytes()
                if old in data:
                    path.write_bytes(data.replace(old, new))
        yield copy
    finally:
        shutil.rmtree(temp, ignore_errors=True)


def _settings() -> config.Config:
    try:
        return config.load(config.data_dir().resolve())
    except ValueError as exc:
        raise LaunchError(str(exc), 2) from None


# Never through a proxy: the server is on this machine.
_local = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def _healthy(port: int) -> bool:
    try:
        with _local.open(f"http://127.0.0.1:{port}/health", timeout=1) as reply:
            return reply.status == 200 and json.loads(reply.read()) == {"ok": True}
    except (OSError, ValueError):
        return False


def ensure_server(settings: config.Config) -> None:
    """Start the ledger server on the data directory unless it is running, and
    wait until it answers on its port, for as long as its process is alive:
    it reads the whole ledger before it answers. It runs in its own session,
    detached from this terminal, and outlives the launcher. What it writes to
    standard error goes to `server.err` beside its log."""
    data_dir = settings.data_dir
    log, errors = data_dir / "server.log", data_dir / "server.err"
    process = None
    if running_server(data_dir) is None:
        config.make_private(data_dir)
        with open(os.devnull, "r+b") as null, open(
                os.open(errors, os.O_WRONLY | os.O_CREAT | os.O_APPEND, 0o600), "ab") as err:
            process = subprocess.Popen([sys.executable, "-m", "arf.serverd"], cwd=data_dir,
                                       stdin=null, stdout=null, stderr=err,
                                       start_new_session=True,
                                       env={**os.environ, "ARF_DATA_DIR": str(data_dir)})
    began, noticed = time.monotonic(), False
    while not (running_server(data_dir) is not None and _healthy(settings.port)):
        if running_server(data_dir) is None and (process is None or process.poll() is not None):
            how = (f"exited with status {process.returncode}" if process is not None
                   else "stopped before it answered")
            raise LaunchError(f"the ledger server {how}; see {log} and {errors}")
        if not noticed and time.monotonic() - began > START_NOTICE:
            noticed = True
            print(f"arf: waiting for the ledger server to answer on 127.0.0.1:{settings.port} "
                  f"(it reads the whole ledger first); its log is {log}",
                  file=sys.stderr, flush=True)
        time.sleep(0.1)


def _control(settings: config.Config, message: dict) -> dict:
    """The server's reply to `message`, however long it takes; after
    WAIT_NOTICE seconds the owner is told the launcher is waiting."""
    notice = threading.Timer(WAIT_NOTICE, lambda: print(
        f"arf: waiting for the ledger server to answer {message.get('op')} "
        f"(it waits for a running check to finish)", file=sys.stderr, flush=True))
    notice.daemon = True
    notice.start()
    try:
        return control.request(settings.data_dir / SOCKET, message, timeout=None)
    except (OSError, ValueError) as exc:
        raise LaunchError(f"cannot reach the ledger server's control socket "
                          f"{settings.data_dir / SOCKET}: {exc}") from None
    finally:
        notice.cancel()


def _answer(settings: config.Config, message: dict) -> dict:
    """The server's reply to `message`; a reply that is an error is raised."""
    reply = _control(settings, message)
    if "error" in reply:
        raise LaunchError(reply["error"])
    return reply


def _ask(prompt: str) -> str:
    try:
        return input(prompt)
    except EOFError:
        return ""


def _pack_name(source: Path) -> str:
    try:
        return str(tomllib.loads((source / "pack.toml").read_text(encoding="utf-8"))
                   ["pack"]["name"])
    except (OSError, ValueError, KeyError, TypeError):
        return source.name


def offer_pack(settings: config.Config, source: Path, accept_changes: bool = False,
               adopt_checker: bool = False) -> bool:
    """Register the pack at `source` with the server and say what happened.
    A pack whose files differ from its registered copy is registered only when
    `accept_changes` is set or the owner agrees at the terminal, and a checker
    the pack ships is frozen only when `adopt_checker` is set or the owner
    agrees there. Return False when the server refused the pack or the
    freeze."""
    # The path as given, made absolute: the server refuses a pack directory
    # that is a symbolic link, which resolving here would hide from it.
    message = {"op": "register_pack", "source": os.path.abspath(source),
               "accept_changes": accept_changes}
    reply = _control(settings, message)
    if "changes" in reply:
        name = _pack_name(source)
        print(f"pack {name} differs from its registered copy:")
        for change in reply["changes"]:
            print(f"  {change}")
        if not sys.stdin.isatty():
            print(f"keeping the registered copy of {name} (no terminal to ask on)")
            return True
        if _ask(f"Register the changed pack {name}? [y/N] ").strip().lower() not in ("y", "yes"):
            print(f"keeping the registered copy of {name}")
            return True
        reply = _control(settings, {**message, "accept_changes": True})
    if "error" in reply:
        print(f"arf: pack {source} skipped: {reply['error']}", file=sys.stderr)
        return False
    print(f"registered pack {reply['name']} ({reply['hash'][:12]})")
    shipped = reply.get("shipped_checker")
    if shipped is None:
        return True
    name = reply["name"]
    described = (f"the checker shipped with pack {name} (sha256 {shipped['sha256'][:12]}, "
                 f"authors {', '.join(shipped['authors'])})")
    if not adopt_checker:
        if not sys.stdin.isatty():
            print(f"  {described} is not frozen (no terminal to ask on); "
                  f"`arf pack add {shlex.quote(str(source))} --adopt-checker` freezes it")
            return True
        answer = _ask(f"Freeze {described}? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            print(f"  the checker shipped with pack {name} is not frozen")
            return True
    adopted = _control(settings, {"op": "adopt_checker", "pack": name})
    if "error" in adopted:
        print(f"arf: the checker shipped with pack {name} was not frozen: {adopted['error']}",
              file=sys.stderr)
        return False
    print(f"  its shipped checker is frozen as {adopted['checker_id']}")
    return True


def _exit_status(returncode: int) -> int:
    """A child's exit status as a shell reports it: 128 + N for signal N."""
    return returncode if returncode >= 0 else 128 - returncode


def launch(extra: list[str]) -> int:
    """Start a session in the current directory; return its exit status."""
    settings = _settings()
    if not settings.session_command:
        raise LaunchError(f"no session command is configured in "
                          f"{settings.data_dir / config.FILE_NAME}; run `arf setup`", 2)
    if not settings.session_executable:
        raise LaunchError(f"no session executable is recorded in "
                          f"{settings.data_dir / config.FILE_NAME}; run `arf setup`", 2)
    ensure_server(settings)
    project = Path.cwd()
    packs = project / "packs"
    if packs.is_symlink():
        print(f"arf: {packs} is a symbolic link; its packs are not registered", file=sys.stderr)
    elif packs.is_dir():
        for source in sorted(packs.iterdir()):
            if (source / "pack.toml").is_file():
                offer_pack(settings, source)
    with session_plugin_dir(settings.port) as plugin:
        argv = settings.session_command + ["--plugin-dir", str(plugin)] + extra
        sys.stdout.flush()  # what the launcher printed comes before the session's output
        go, gate = _gated(argv, project)
        # Each signal that would end the launcher goes to the session instead;
        # the launcher then unregisters the session and cleans up as usual.
        previous = {signum: signal.signal(signum, lambda signum, _: gate.send_signal(signum))
                    for signum in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP,
                                   signal.SIGQUIT)}
        try:
            try:
                session = _answer(settings, {"op": "register_session", "root_pid": gate.pid,
                                             "project": str(project)})["session"]
            except BaseException:
                os.close(go)
                gate.kill()
                gate.wait()
                raise
            try:
                os.write(go, b"g")
            except BrokenPipeError:  # a forwarded signal ended the gate first
                pass
            os.close(go)
            returncode = gate.wait()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    try:
        _answer(settings, {"op": "unregister_session", "session": session})
    except LaunchError as exc:
        print(f"arf: the session was not unregistered: {exc}", file=sys.stderr)
    return _exit_status(returncode)


def _gated(argv: list[str], cwd: Path) -> tuple[int, subprocess.Popen]:
    """Start the gate for `argv` in `cwd`; return the pipe's write end, on
    which one byte lets the command run, and the gate's process."""
    wait, go = os.pipe()
    try:
        gate = subprocess.Popen([sys.executable, "-I", "-S", "-c", GATE, str(wait), *argv],
                                cwd=cwd, pass_fds=(wait,))
    except BaseException:
        os.close(go)
        raise
    finally:
        os.close(wait)
    return go, gate


def installed_code(cyoda: str | None = None) -> list[Path]:
    """What the server and the launcher run: the Python environment they are
    installed in (its dependencies and, when installed, the `arf` package with
    its plugin), the Python installation it is made from (the interpreter and
    its standard library), the `arf` package where it lies outside both, and
    the `cyoda` binary at `cyoda`, with the file it links to."""
    places = [Path(sys.prefix).resolve()]
    base = Path(sys.base_prefix).resolve()
    if base not in places:
        places.append(base)
    package = Path(__file__).resolve().parent
    if not any(package.is_relative_to(place) for place in places):
        places.append(package)
    if cyoda is not None:
        for path in (Path(cyoda), Path(cyoda).resolve()):
            if path not in places:
                places.append(path)
    return places


def _find_cyoda() -> str:
    """The absolute path of the `cyoda` on PATH."""
    found = shutil.which("cyoda")
    if found is None:
        raise LaunchError(
            "the cyoda store needs the cyoda binary, and none is on PATH. Install it with\n\n"
            f"    {CYODA_INSTALL}\n\n"
            "(it installs to ~/.local/bin and needs cosign on PATH), then run `arf setup` "
            "again; or keep the ledger in a file with `arf setup --store file`", 2)
    return os.path.abspath(found)


def cyoda_version_warning(binary: str) -> str | None:
    """What to tell the owner when the `cyoda` at `binary` is not the tested
    version, or None when it is."""
    try:
        said = subprocess.run([binary, "--version"], capture_output=True, text=True,
                              stdin=subprocess.DEVNULL, timeout=30).stdout
    except (OSError, subprocess.SubprocessError):
        said = ""
    found = re.search(r"\d+\.\d+\.\d+", said)
    if found is None:
        return (f"{binary} did not say its version; the framework is tested with cyoda "
                f"{CYODA_VERSION}")
    if found.group() != CYODA_VERSION:
        return (f"{binary} is version {found.group()}; the framework is tested with cyoda "
                f"{CYODA_VERSION}, which this installs:\n\n    {CYODA_INSTALL}\n")
    return None


def _instance(settings: config.Config) -> CyodaInstance:
    return CyodaInstance(settings.data_dir, settings.cyoda_http_port, settings.cyoda_grpc_port,
                         settings.cyoda_admin_port, binary=settings.cyoda_path)


def _provisioned_for_server(settings: config.Config) -> str:
    """What a running server says of Cyoda. Its data directory gets no second
    instance: Cyoda is provisioned when the server runs on it, and can be
    provisioned only with the server stopped when it does not."""
    status = _answer(settings, {"op": "status"})
    if status.get("store") != "cyoda":
        raise LaunchError(f"the ledger server is running on the {status.get('store')} store, "
                          "and Cyoda can be provisioned only with the server stopped: run "
                          "`arf stop`, then `arf setup` again")
    return (f"{_instance(settings).cyoda_dir} (provisioned; the running ledger server "
            f"uses it, pid {status.get('cyoda_pid')})")


def _provision(settings: config.Config) -> str:
    """Provision the Cyoda instance in the data directory and leave it stopped."""
    instance = _instance(settings)
    try:
        instance.provision()
    except Exception as exc:
        raise LaunchError(f"cannot provision Cyoda in {instance.cyoda_dir}: {exc}; "
                          f"see {instance.log_path}") from None
    finally:
        instance.stop()
    return f"{instance.cyoda_dir} (provisioned)"


def _exec_path(given: list[str] | None, configured: list[str], data_dir: Path) -> list[str]:
    """The directories to record as `exec_path`: the configured ones when
    none is given, and otherwise the given ones ahead of the system's. A
    directory is refused when what it makes readable to checkers under the
    home directory (itself and, for a `bin` directory, its installation)
    contains the data directory or lies in it."""
    found = []
    for directory in given or ():
        if not os.path.isdir(directory):
            raise LaunchError(f"--exec-path {directory} is not a directory", 2)
        found.append(os.path.realpath(directory))
    exec_path = list(dict.fromkeys([*found, *sandbox.DEFAULT_EXEC_PATH])) if found else configured
    data = data_dir.resolve()
    for directory in exec_path:
        for readable in sandbox.toolchain_paths([directory]):
            if readable == data or readable in data.parents or data in readable.parents:
                raise LaunchError(
                    f"the program directory {directory} cannot be used: checkers could then "
                    f"read {readable}, and the data directory {data} must stay out of their "
                    "reach. Name a directory whose installation does not hold the data "
                    "directory, or move the data directory with ARF_DATA_DIR", 2)
    return exec_path


def _session_executable(given: list[str] | None, configured: list[str]) -> list[str]:
    """The path prefixes to record as `session_executable`: the given ones;
    else the configured ones; else the directory of the file that `claude` on
    PATH really is. For a native install that directory holds every version,
    so the record stays right when Claude updates itself. A `claude` that is
    a script says nothing of the executable its process runs, so the owner
    is asked to name it."""
    if given:
        missing = [path for path in given if not os.path.exists(path)]
        if missing:
            raise LaunchError(f"--session-executable {missing[0]} does not exist", 2)
        return list(dict.fromkeys(os.path.realpath(path) for path in given))
    if configured:
        return configured
    claude = shutil.which("claude")
    if claude is None:
        raise LaunchError(
            "cannot tell where the session's Claude executable lies: no `claude` is on PATH. "
            "Name the executable the session's Claude process runs, or a directory that "
            "holds it, with `arf setup --session-executable PATH`", 2)
    real = os.path.realpath(claude)
    try:
        with open(real, "rb") as f:
            script = f.read(2) == b"#!"
    except OSError as exc:
        raise LaunchError(f"cannot read {real}, the `claude` on PATH: {exc.strerror}", 2) from None
    if script:
        raise LaunchError(
            f"cannot tell where the session's Claude executable lies: {real}, the `claude` on "
            "PATH, is a script, so its process runs an interpreter. Name that interpreter, or "
            "a directory that holds it, with `arf setup --session-executable PATH`", 2)
    return [os.path.dirname(real)]


def setup(command: list[str] | None, store: str | None = None,
          exec_path: list[str] | None = None,
          session_executable: list[str] | None = None) -> int:
    """Create the data directory, record the session command, the ledger
    store, the directories programs are found on and where the session's
    executable lies, and provision Cyoda when the store is `cyoda`."""
    settings = _settings()
    store = store or settings.store
    exec_path = _exec_path(exec_path, settings.exec_path, settings.data_dir)
    session_executable = _session_executable(session_executable, settings.session_executable)
    cyoda = _find_cyoda() if store == "cyoda" else settings.cyoda_path
    if store == "cyoda":
        warning = cyoda_version_warning(cyoda)
        if warning is not None:
            print(f"arf: warning: {warning}", file=sys.stderr)
    if command is None:
        default = settings.session_command or DEFAULT_SESSION_COMMAND
        command = default
        if sys.stdin.isatty():
            answer = _ask(f"Session command [{shlex.join(default)}]: ").strip()
            try:
                command = shlex.split(answer) if answer else default
            except ValueError as exc:
                raise LaunchError(f"cannot read that command: {exc}", 2) from None
    if not command:
        raise LaunchError("--session-command needs a command", 2)
    settings = dataclasses.replace(settings, session_command=command, store=store,
                                   cyoda_path=cyoda, exec_path=exec_path,
                                   session_executable=session_executable)
    provisioned = None
    if store == "cyoda" and running_server(settings.data_dir) is not None:
        provisioned = _provisioned_for_server(settings)  # before anything is written
    config.save(settings)
    if store == "cyoda" and provisioned is None:
        provisioned = _provision(settings)
    data_dir = settings.data_dir
    print(f"Data directory:  {data_dir}")
    print(f"Configuration:   {data_dir / config.FILE_NAME}")
    print(f"Session command: {shlex.join(command)}")
    print(f"Ledger store:    {store}")
    if provisioned is not None:
        print(f"Cyoda binary:    {cyoda}")
        print(f"Cyoda data:      {provisioned}")
    code = installed_code(cyoda if store == "cyoda" else None)
    print("Installed code:  " + "\n                 ".join(str(p) for p in code))
    print(f"Plugin:          {plugin_dir()}")
    print("Programs from:   " + "\n                 ".join(exec_path))
    print("Session program: " + "\n                 ".join(session_executable))
    server = running_server(data_dir)
    if server is not None:
        print(f"The ledger server is still running (pid {server}). It runs the code it was "
              "started from and the settings it read then, except the session program, until "
              "`arf stop`; the next `arf` starts it again from this install.")
    print("A session's sandbox must not grant access to the data directory, and must grant "
          "read but not write access to the installed code, to the directories programs "
          "are run from (the server finds a checker's interpreter there) and to the session "
          "program (the server takes a process that runs it for the session).")
    return 0


def _status(args: argparse.Namespace) -> int:
    settings = _settings()
    if running_server(settings.data_dir) is None:
        print(f"the ledger server is not running on {settings.data_dir}")
        return 1
    status = _answer(settings, {"op": "status"})
    print(f"ledger server: pid {status['pid']}, 127.0.0.1:{status['port']}, "
          f"execution sandbox: {status['sandbox']}")
    if status["store"] == "cyoda":
        cyoda = (f"pid {status['cyoda_pid']}" if status["cyoda_pid"] is not None
                 else "not running")
        print(f"ledger store: cyoda ({cyoda}; {status['behind']} records behind the event log)")
    else:
        print(f"ledger store: {status['store']}")
    if status["halted"] is not None:
        print(f"the ledger takes no writes: {status['halted']}")
        print("  `arf reopen` opens it again from the store")
    print(f"data directory: {settings.data_dir}")
    print(f"packs: {', '.join(status['packs']) or 'none'}")
    print(f"sessions: {len(status['sessions']) or 'none'}")
    for s in status["sessions"]:
        print(f"  {s['session']}  {s['project']}  run {s['run'] or '-'}")
    return 0


def _stop(args: argparse.Namespace) -> int:
    settings = _settings()
    if running_server(settings.data_dir) is None:
        print("the ledger server is not running")
        return 0
    _answer(settings, {"op": "stop"})
    deadline = time.monotonic() + STOP_TIMEOUT
    while running_server(settings.data_dir) is not None:
        if time.monotonic() > deadline:
            raise LaunchError(f"the ledger server did not stop within {STOP_TIMEOUT:.0f} "
                              f"seconds; see {settings.data_dir / 'server.log'}")
        time.sleep(0.05)
    print("stopped the ledger server")
    return 0


def _reopen(args: argparse.Namespace) -> int:
    settings = _settings()
    if running_server(settings.data_dir) is None:
        print(f"the ledger server is not running on {settings.data_dir}")
        return 1
    reply = _answer(settings, {"op": "reopen"})
    behind = f"; {reply['behind']} records behind the event log" if "behind" in reply else ""
    print(f"reopened the ledger from the {reply['store']} store{behind}")
    return 0


def _pack_add(args: argparse.Namespace) -> int:
    settings = _settings()
    ensure_server(settings)
    return 0 if offer_pack(settings, Path(args.path), args.accept_changes,
                           args.adopt_checker) else 1


def _heldout_import(args: argparse.Namespace) -> int:
    settings = _settings()
    ensure_server(settings)
    reply = _answer(settings, {"op": "import_heldout", "pack": args.pack,
                               "source": str(Path(args.path).resolve())})
    print(f"imported held-out data for {args.pack} into {reply['path']}")
    return 0


def _export(args: argparse.Namespace) -> int:
    settings = _settings()
    ensure_server(settings)
    reply = _answer(settings, {"op": "export", "run": args.run})
    print(f"exported the event log to {reply['path']}")
    return 0


def _parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="arf", description=(
        "Start a research session in the current directory with `arf [-- ARGS...]`, "
        "where ARGS are passed on to the session command; or manage the ledger server."))
    commands = parser.add_subparsers(dest="command", required=True, metavar="COMMAND")
    p = commands.add_parser("setup", help="create the data directory, record the session "
                                          "command and set up the ledger store")
    p.add_argument("--store", choices=config.STORES,
                   help="where the ledger is kept (default: as configured, else cyoda)")
    p.add_argument("--exec-path", action="append", metavar="DIR",
                   help="a directory holding programs a pack's checker needs, found ahead of "
                        "the system's (repeatable)")
    p.add_argument("--session-executable", action="append", metavar="PATH",
                   help="the executable the session's Claude process runs, or a directory "
                        "that holds it (repeatable; default: where `claude` on PATH lies)")
    p.add_argument("--session-command", nargs=argparse.REMAINDER, metavar="CMD",
                   help="the command that starts Claude, with its arguments (last option)")
    p.set_defaults(handler=lambda a: setup(a.session_command, a.store, a.exec_path,
                                           a.session_executable))
    commands.add_parser("status", help="show the ledger server's state").set_defaults(
        handler=_status)
    commands.add_parser("stop", help="stop the ledger server").set_defaults(handler=_stop)
    commands.add_parser("reopen", help="open the ledger again from its store, as after a "
                                       "halt").set_defaults(handler=_reopen)
    pack = commands.add_parser("pack", help="manage packs").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    p = pack.add_parser("add", help="register a pack with the server")
    p.add_argument("path")
    p.add_argument("--accept-changes", action="store_true",
                   help="replace a registered copy whose files differ")
    p.add_argument("--adopt-checker", action="store_true",
                   help="freeze the checker the pack ships, without being asked")
    p.set_defaults(handler=_pack_add)
    heldout = commands.add_parser("heldout", help="manage held-out data").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    p = heldout.add_parser("import", help="copy a pack's held-out data into the data directory")
    p.add_argument("pack")
    p.add_argument("path")
    p.set_defaults(handler=_heldout_import)
    p = commands.add_parser("export", help="write a run's event log to the data directory")
    p.add_argument("run")
    p.set_defaults(handler=_export)
    return parser


def main(argv: list[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    try:
        if not argv or argv[0] == "--":
            return launch(argv[1:])
        args = _parser().parse_args(argv)
        return args.handler(args)
    except LaunchError as exc:
        print(f"arf: {exc}", file=sys.stderr)
        return exc.status
    except KeyboardInterrupt:
        return 128 + signal.SIGINT


if __name__ == "__main__":
    sys.exit(main())
