"""Which process a recorded PID names: its start time and executable, read
from the operating system's process table on macOS (libproc, sysctl) and on
Linux (`/proc`), and the boot it runs in.

A start time is fixed for the life of a process, so a PID reused by another
process after the first one exited is told apart from it. Start times need
not be comparable across boots, so a record also names the boot.
"""
from __future__ import annotations

import os
import sys
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True)
class ProcessInfo:
    pid: int
    started: float
    path: str


_libproc = None
PROC_PIDTBSDINFO = 3
PROC_PIDPATHINFO_MAXSIZE = 4096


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
    return ProcessInfo(info.pbi_pid, started, path)


def _darwin_boot_id() -> str:
    import ctypes

    libc = ctypes.CDLL("/usr/lib/libc.dylib", use_errno=True)
    buffer = ctypes.create_string_buffer(64)
    size = ctypes.c_size_t(ctypes.sizeof(buffer))
    if libc.sysctlbyname(b"kern.bootsessionuuid", buffer, ctypes.byref(size), None, 0) != 0:
        raise OSError(ctypes.get_errno(), "sysctl kern.bootsessionuuid failed")
    return buffer.value.decode()


def _linux_process_info(pid: int) -> ProcessInfo | None:
    """The start time is in seconds since boot, from the start time in clock
    ticks in /proc/<pid>/stat."""
    try:
        stat = Path(f"/proc/{pid}/stat").read_text()
    except OSError:
        return None
    try:
        path = os.readlink(f"/proc/{pid}/exe")
    except OSError:
        path = ""
    # The command name sits in parentheses and may itself contain spaces or
    # parentheses; the fields after the last ")" start with the state.
    fields = stat.rpartition(")")[2].split()
    return ProcessInfo(pid, int(fields[19]) / os.sysconf("SC_CLK_TCK"), path)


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
