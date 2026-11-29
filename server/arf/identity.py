"""Which process is the session.

The server accepts requests only from the one Claude Code process that is the
session, identified by operating-system process identity. A launcher registers
the root process it started, and the server records with it where the
session's Claude executable lies. The process bound as the session is the one
in that tree that runs such an executable with no other such process between
it and the root: any other process the tree holds, such as a hook or an MCP
server that Claude starts, a shell command or a second Claude, is refused and
binds nothing. A process is the one recorded only while its start time
matches the recorded one, so a reused PID is a different process.
Start times are fixed for the life of a process and need not be comparable
across boots, so the registry records the boot it was written in and forgets
sessions from any other.

`process_info`, `peer_pid` and `listening_pids` read the operating system's
process and socket tables on macOS (libproc, sysctl and `lsof`) and on Linux (`/proc`).
"""
from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from dataclasses import asdict, dataclass, replace
from pathlib import Path
from typing import Callable, Sequence


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    ppid: int
    started: float
    path: str


@dataclass(frozen=True)
class Session:
    id: str
    root_pid: int
    root_started: float
    project: Path
    pid: int | None
    pid_started: float | None
    run_id: str | None
    # Path prefixes: the session's process runs an executable under one of them.
    executables: tuple[str, ...] = ()


# macOS: libproc.

_libproc = None


def _darwin_libproc():
    global _libproc
    if _libproc is None:
        import ctypes

        u32 = ctypes.c_uint32

        class BsdInfo(ctypes.Structure):
            """`struct proc_bsdinfo` from <sys/proc_info.h>."""
            _fields_ = [("pbi_flags", u32), ("pbi_status", u32), ("pbi_xstatus", u32),
                        ("pbi_pid", u32), ("pbi_ppid", u32), ("pbi_uid", u32), ("pbi_gid", u32),
                        ("pbi_ruid", u32), ("pbi_rgid", u32), ("pbi_svuid", u32),
                        ("pbi_svgid", u32), ("rfu_1", u32), ("pbi_comm", ctypes.c_char * 16),
                        ("pbi_name", ctypes.c_char * 32), ("pbi_nfiles", u32), ("pbi_pgid", u32),
                        ("pbi_pjobc", u32), ("e_tdev", u32), ("e_tpgid", u32),
                        ("pbi_nice", ctypes.c_int32), ("pbi_start_tvsec", ctypes.c_uint64),
                        ("pbi_start_tvusec", ctypes.c_uint64)]

        lib = ctypes.CDLL("/usr/lib/libproc.dylib", use_errno=True)
        lib.proc_pidinfo.argtypes = [ctypes.c_int, ctypes.c_int, ctypes.c_uint64,
                                     ctypes.c_void_p, ctypes.c_int]
        lib.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        _libproc = (ctypes, lib, BsdInfo)
    return _libproc


PROC_PIDTBSDINFO = 3
PROC_PIDPATHINFO_MAXSIZE = 4096


def _darwin_process_info(pid: int) -> ProcessInfo | None:
    ctypes, lib, BsdInfo = _darwin_libproc()
    info = BsdInfo()
    size = ctypes.sizeof(info)
    if lib.proc_pidinfo(pid, PROC_PIDTBSDINFO, 0, ctypes.byref(info), size) != size:
        return None
    buffer = ctypes.create_string_buffer(PROC_PIDPATHINFO_MAXSIZE)
    length = lib.proc_pidpath(pid, buffer, PROC_PIDPATHINFO_MAXSIZE)
    path = os.fsdecode(buffer.raw[:length]) if length > 0 else ""
    started = info.pbi_start_tvsec + info.pbi_start_tvusec / 1_000_000
    return ProcessInfo(info.pbi_pid, info.pbi_ppid, started, path)


def _port(address: str) -> int | None:
    port = address.rpartition(":")[2]
    return int(port) if port.isdigit() else None


# The absolute path, not a lookup on PATH: the server inherits the owner's
# PATH, whose directories an agent may be able to write to.
LSOF = "/usr/sbin/lsof"


def _darwin_boot_id() -> str:
    import ctypes

    libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
    buffer = ctypes.create_string_buffer(64)
    size = ctypes.c_size_t(ctypes.sizeof(buffer))
    if libc.sysctlbyname(b"kern.bootsessionuuid", buffer, ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), "sysctl kern.bootsessionuuid failed")
    return buffer.value.decode()


def _darwin_sockets(port: int, *selection: str) -> list[tuple[int, str]]:
    """(pid, name) for each TCP socket on `port` that lsof lists, narrowed by
    `selection`. `lsof -F` prints a `p<pid>` line for each process and an
    `n<name>` line for each of its sockets: `<local>-><remote>` when connected,
    `<local>` when listening."""
    try:
        listing = subprocess.run([LSOF, "-w", "-nP", f"-iTCP:{port}", *selection, "-Fpn"],
                                 capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return []
    sockets, pid = [], None
    for line in listing.splitlines():
        if line.startswith("p"):
            pid = int(line[1:])
        elif line.startswith("n") and pid is not None:
            sockets.append((pid, line[1:]))
    return sockets


def _darwin_peer_pids(client_port: int, server_port: int) -> set[int]:
    """PIDs holding a TCP socket whose local port is `client_port` and whose
    remote port is `server_port`."""
    pids = set()
    for pid, name in _darwin_sockets(client_port):
        local, arrow, remote = name.partition("->")
        if arrow and _port(local) == client_port and _port(remote) == server_port:
            pids.add(pid)
    return pids


def _darwin_listening_pids(port: int) -> set[int]:
    return {pid for pid, name in _darwin_sockets(port, "-sTCP:LISTEN")
            if "->" not in name and _port(name) == port}


# Linux: /proc.

def linux_process_info(pid: int, stat: str, clk_tck: int, path: str) -> ProcessInfo:
    """The process described by `stat`, the text of /proc/<pid>/stat. Its start
    time is in seconds since boot, from the start time in clock ticks, which
    stays fixed for the life of the process whatever the wall clock does."""
    # The command name sits in parentheses and may itself contain spaces or
    # parentheses; the fields after the last ")" start with the state.
    fields = stat.rpartition(")")[2].split()
    ppid, ticks = int(fields[1]), int(fields[19])
    return ProcessInfo(pid, ppid, ticks / clk_tck, path)


def _linux_process_info(pid: int) -> ProcessInfo | None:
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    try:
        path = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        path = ""
    return linux_process_info(pid, stat, os.sysconf("SC_CLK_TCK"), path)


TCP_ESTABLISHED = "01"
TCP_LISTEN = "0A"


def _linux_socket_inodes(state: str, local_port: int, remote_port: int | None) -> set[str]:
    """The inodes, as fd link targets, of TCP sockets in `state` from
    /proc/net/tcp{,6} with local port `local_port` and, unless None, remote
    port `remote_port`."""
    inodes = set()
    for table in ("/proc/net/tcp", "/proc/net/tcp6"):
        try:
            rows = Path(table).read_text().splitlines()[1:]
        except OSError:
            continue
        for row in rows:
            fields = row.split()
            local, remote, row_state, inode = fields[1], fields[2], fields[3], fields[9]
            if (row_state == state and int(local.rpartition(":")[2], 16) == local_port
                    and (remote_port is None
                         or int(remote.rpartition(":")[2], 16) == remote_port)):
                inodes.add(f"socket:[{inode}]")
    return inodes


def _linux_peer_pids(client_port: int, server_port: int) -> set[int]:
    """PIDs holding an established TCP socket from local port `client_port`
    to remote port `server_port`."""
    return _linux_pids_holding(_linux_socket_inodes(TCP_ESTABLISHED, client_port, server_port))


def _linux_listening_pids(port: int) -> set[int]:
    return _linux_pids_holding(_linux_socket_inodes(TCP_LISTEN, port, None))


def _linux_pids_holding(inodes: set[str]) -> set[int]:
    """The processes with a descriptor open on one of the socket `inodes`."""
    pids: set[int] = set()
    if not inodes:
        return pids
    for entry in Path("/proc").iterdir():
        if not entry.name.isdigit():
            continue
        try:
            fds = list((entry / "fd").iterdir())
        except OSError:
            continue
        for fd in fds:
            try:
                target = os.readlink(fd)
            except OSError:
                continue
            if target in inodes:
                pids.add(int(entry.name))
                break
    return pids


def boot_id() -> str:
    """An identifier of the current boot of the machine."""
    if sys.platform == "darwin":
        return _darwin_boot_id()
    if sys.platform.startswith("linux"):
        return Path("/proc/sys/kernel/random/boot_id").read_text().strip()
    raise NotImplementedError(f"process identity is not implemented on {sys.platform}")


def process_info(pid: int) -> ProcessInfo | None:
    """The process with `pid`, or None if there is none or it cannot be read."""
    if pid <= 0:
        return None
    if sys.platform == "darwin":
        return _darwin_process_info(pid)
    if sys.platform.startswith("linux"):
        return _linux_process_info(pid)
    raise NotImplementedError(f"process identity is not implemented on {sys.platform}")


def peer_pid(client_port: int, server_port: int) -> int | None:
    """The process owning the client end of an established localhost TCP
    connection from `client_port` to `server_port`: the one holding the socket
    whose local port is `client_port`. None when no process, or more than one,
    holds it."""
    if sys.platform == "darwin":
        pids = _darwin_peer_pids(client_port, server_port)
    elif sys.platform.startswith("linux"):
        pids = _linux_peer_pids(client_port, server_port)
    else:
        raise NotImplementedError(f"process identity is not implemented on {sys.platform}")
    return pids.pop() if len(pids) == 1 else None


def listening_pids(port: int) -> set[int]:
    """The processes holding a listening TCP socket on local port `port`."""
    if sys.platform == "darwin":
        return _darwin_listening_pids(port)
    if sys.platform.startswith("linux"):
        return _linux_listening_pids(port)
    raise NotImplementedError(f"process identity is not implemented on {sys.platform}")


class SessionRegistry:
    """Registered sessions, kept in `state_path` as JSON with the boot they
    were recorded in. Safe to use from several threads."""

    def __init__(self, state_path: str | Path,
                 info: Callable[[int], ProcessInfo | None] = process_info) -> None:
        self.state_path = Path(state_path)
        self._info = info
        self._boot = boot_id()
        self._lock = threading.Lock()
        self._sessions: dict[str, Session] = {}
        try:
            state = json.loads(self.state_path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            state = {"boot_id": self._boot, "sessions": []}
        records = state["sessions"] if state.get("boot_id") == self._boot else []
        loaded = [Session(**{**r, "project": Path(r["project"]),
                             "executables": tuple(r.get("executables", ()))})
                  for r in records]
        self._sessions = {s.id: s for s in loaded if self._is(s.root_pid, s.root_started)}
        if len(self._sessions) != len(state["sessions"]):
            self._save()

    def _is(self, pid: int, started: float) -> bool:
        """Whether `pid` is still the process recorded with `started`."""
        info = self._info(pid)
        return info is not None and info.started == started

    def _save(self) -> None:
        self.state_path.parent.mkdir(parents=True, exist_ok=True)
        records = [{**asdict(s), "project": str(s.project)} for s in self._sessions.values()]
        partial = self.state_path.with_name(self.state_path.name + ".partial")
        partial.write_text(json.dumps({"boot_id": self._boot, "sessions": records}),
                           encoding="utf-8")
        os.replace(partial, self.state_path)

    def register(self, root_pid: int, project: str | Path,
                 executables: Sequence[str]) -> Session:
        """Record the process the launcher started, and the path prefixes
        under which the session's executable lies. Raise LookupError if there
        is no such process."""
        root = self._info(root_pid)
        if root is None:
            raise LookupError(f"no process {root_pid}")
        session = Session(uuid.uuid4().hex, root_pid, root.started, Path(project), None, None,
                          None, tuple(str(e) for e in executables))
        with self._lock:
            self._sessions[session.id] = session
            self._save()
        return session

    def unregister(self, session_id: str) -> None:
        with self._lock:
            if self._sessions.pop(session_id, None) is not None:
                self._save()

    def all(self) -> list[Session]:
        """Every registered session."""
        with self._lock:
            return list(self._sessions.values())

    def attach(self, session_id: str, run_id: str) -> None:
        """Attach the session to a run. Raise KeyError if it is not registered."""
        with self._lock:
            self._sessions[session_id] = replace(self._sessions[session_id], run_id=run_id)
            self._save()

    def session_for(self, pid: int) -> Session | None:
        """The session whose bound process is `pid`. A session with no bound
        process yet binds `pid` when `pid` is its root or descends from it,
        runs the session's executable, and no process above it up to the root
        does. The nearest registered root above `pid` is the one it belongs
        to. Any other process is refused and binds nothing."""
        with self._lock:
            info = self._info(pid)
            if info is None:
                return None
            for session in self._sessions.values():
                if session.pid == pid:
                    return session if session.pid_started == info.started else None
            roots = {(s.root_pid, s.root_started): s for s in self._sessions.values()}
            chain: list[ProcessInfo] = []  # from `pid` up to the root, both included
            seen = set()
            ancestor: ProcessInfo | None = info
            while ancestor is not None and ancestor.pid not in seen:
                seen.add(ancestor.pid)
                chain.append(ancestor)
                session = roots.get((ancestor.pid, ancestor.started))
                if session is not None:
                    if session.pid is not None or not _is_session(chain, session.executables):
                        return None
                    bound = replace(session, pid=pid, pid_started=info.started)
                    self._sessions[session.id] = bound
                    self._save()
                    return bound
                if ancestor.ppid <= 0:
                    break
                ancestor = self._info(ancestor.ppid)
            return None


def _runs(process: ProcessInfo, executables: Sequence[str]) -> bool:
    """Whether the process's executable, by its real path, is one of
    `executables` or lies under one."""
    if not process.path:
        return False
    path = os.path.realpath(process.path)
    return any(path == prefix or path.startswith(prefix.rstrip(os.sep) + os.sep)
               for prefix in executables)


def _is_session(chain: list[ProcessInfo], executables: Sequence[str]) -> bool:
    """Whether the first process of `chain`, which leads from it up to the
    registered root, is the session's: it runs the session's executable and
    none of the others does."""
    return _runs(chain[0], executables) and not any(_runs(p, executables) for p in chain[1:])
