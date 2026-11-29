"""`arf`: the command the owner runs, outside any sandbox, to start a research
session and to manage the ledger server.

    arf [-- ARGS...]                  start a session in the current directory
    arf setup [--session-command CMD...]
    arf status | arf stop
    arf pack add PATH [--accept-changes]
    arf heldout import PACK PATH
    arf export RUN

Starting a session makes sure the ledger server is running (starting
`arf-server` detached when it is not), offers each pack under `./packs` to it,
runs the owner's session command with `--plugin-dir` naming the plugin and any
ARGS after it, and tells the server over the control socket which process it
started, so that process's Claude is the session. The plugin reaches a session
only this way; it is never enabled in Claude Code's settings.
"""
from __future__ import annotations

import argparse
import contextlib
import json
import os
import shlex
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import urllib.request
from pathlib import Path
from typing import Iterator

from . import config, control
from .serverd import SOCKET, running_server

# The server's address as the plugin's files carry it.
PLUGIN_ADDRESS = f"127.0.0.1:{config.DEFAULT_PORT}"
START_TIMEOUT = 30.0
STOP_TIMEOUT = 30.0
DEFAULT_SESSION_COMMAND = ["claude"]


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
    wait until it answers on its port. It runs in its own session, detached
    from this terminal, and outlives the launcher."""
    data_dir = settings.data_dir
    log = data_dir / "server.log"
    process = None
    if running_server(data_dir) is None:
        config.make_private(data_dir)
        with open(os.devnull, "r+b") as null:
            process = subprocess.Popen([sys.executable, "-m", "arf.serverd"], cwd=data_dir,
                                       stdin=null, stdout=null, stderr=null,
                                       start_new_session=True,
                                       env={**os.environ, "ARF_DATA_DIR": str(data_dir)})
    deadline = time.monotonic() + START_TIMEOUT
    while not (running_server(data_dir) is not None and _healthy(settings.port)):
        if process is not None and process.poll() is not None and running_server(data_dir) is None:
            raise LaunchError(f"the ledger server exited with status {process.returncode}; "
                              f"see {log}")
        if time.monotonic() > deadline:
            raise LaunchError(f"the ledger server did not answer on 127.0.0.1:{settings.port} "
                              f"within {START_TIMEOUT:.0f} seconds; see {log}")
        time.sleep(0.1)


def _control(settings: config.Config, message: dict) -> dict:
    try:
        return control.request(settings.data_dir / SOCKET, message)
    except (OSError, ValueError) as exc:
        raise LaunchError(f"cannot reach the ledger server's control socket "
                          f"{settings.data_dir / SOCKET}: {exc}") from None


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


def offer_pack(settings: config.Config, source: Path, accept_changes: bool = False) -> bool:
    """Register the pack at `source` with the server and say what happened.
    A pack whose files differ from its registered copy is registered only when
    `accept_changes` is set or the owner agrees at the terminal. Return False
    when the server refused the pack."""
    message = {"op": "register_pack", "source": str(source.resolve()),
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
    if reply.get("adopted_checker"):
        print(f"  its shipped checker is frozen as {reply['adopted_checker']}")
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
    ensure_server(settings)
    project = Path.cwd()
    packs = project / "packs"
    if packs.is_dir():
        for source in sorted(packs.iterdir()):
            if (source / "pack.toml").is_file():
                offer_pack(settings, source)
    with session_plugin_dir(settings.port) as plugin:
        argv = settings.session_command + ["--plugin-dir", str(plugin)] + extra
        sys.stdout.flush()  # what the launcher printed comes before the session's output
        try:
            child = subprocess.Popen(argv, cwd=project)
        except OSError as exc:
            raise LaunchError(f"cannot run the session command {argv[0]!r}: {exc}") from None
        previous = {signum: signal.signal(signum, lambda signum, _: child.send_signal(signum))
                    for signum in (signal.SIGINT, signal.SIGTERM)}
        session = None
        try:
            try:
                session = _answer(settings, {"op": "register_session", "root_pid": child.pid,
                                             "project": str(project)})["session"]
            except LaunchError as exc:
                print(f"arf: the session is not registered, so the server will refuse it: "
                      f"{exc}", file=sys.stderr)
            returncode = child.wait()
        finally:
            for signum, handler in previous.items():
                signal.signal(signum, handler)
    if session is not None:
        try:
            _answer(settings, {"op": "unregister_session", "session": session})
        except LaunchError as exc:
            print(f"arf: the session was not unregistered: {exc}", file=sys.stderr)
    return _exit_status(returncode)


def setup(command: list[str] | None) -> int:
    """Create the data directory and record the session command."""
    settings = _settings()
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
    config.save(config.Config(settings.data_dir, settings.port, command, settings.store))
    data_dir = settings.data_dir
    installed = Path(__file__).resolve().parent
    print(f"Data directory:  {data_dir}")
    print(f"Configuration:   {data_dir / config.FILE_NAME}")
    print(f"Session command: {shlex.join(command)}")
    print(f"Installed code:  {installed} (holds the plugin, {installed / 'plugin'})")
    print("A session's sandbox must not grant access to the data directory, and must grant "
          "read but not write access to the installed code.")
    return 0


def _status(args: argparse.Namespace) -> int:
    settings = _settings()
    if running_server(settings.data_dir) is None:
        print(f"the ledger server is not running on {settings.data_dir}")
        return 1
    status = _answer(settings, {"op": "status"})
    print(f"ledger server: pid {status['pid']}, 127.0.0.1:{status['port']}, "
          f"execution sandbox: {status['sandbox']}")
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


def _pack_add(args: argparse.Namespace) -> int:
    settings = _settings()
    ensure_server(settings)
    return 0 if offer_pack(settings, Path(args.path), args.accept_changes) else 1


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
    p = commands.add_parser("setup", help="create the data directory and record the "
                                          "session command")
    p.add_argument("--session-command", nargs=argparse.REMAINDER, metavar="CMD",
                   help="the command that starts Claude, with its arguments (last option)")
    p.set_defaults(handler=lambda a: setup(a.session_command))
    commands.add_parser("status", help="show the ledger server's state").set_defaults(
        handler=_status)
    commands.add_parser("stop", help="stop the ledger server").set_defaults(handler=_stop)
    pack = commands.add_parser("pack", help="manage packs").add_subparsers(
        dest="action", required=True, metavar="ACTION")
    p = pack.add_parser("add", help="register a pack with the server")
    p.add_argument("path")
    p.add_argument("--accept-changes", action="store_true",
                   help="replace a registered copy whose files differ")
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


if __name__ == "__main__":
    sys.exit(main())
