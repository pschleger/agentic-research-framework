"""Opening files and copying trees without ever following a symbolic link.

A path that a session can write to may change between a check and a use: a
directory can be swapped for a link to somewhere else. Here nothing is
reached by path twice. Each component is opened from the descriptor of the
directory that holds it, with `O_NOFOLLOW`, and what the descriptor refers to
is what is checked (`fstat`) and read. A link is refused wherever it stands.
"""
from __future__ import annotations

import os
import stat
from pathlib import Path

_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC


class Refused(Exception):
    """An entry is not taken. `reason` reads as the rest of a sentence about
    it, and `link` says whether the entry is a symbolic link."""

    def __init__(self, reason: str, link: bool = False) -> None:
        super().__init__(reason)
        self.reason = reason
        self.link = link


def open_directory(path: str | Path) -> int:
    """A descriptor on the directory at `path`, the root of a walk. Links on
    the way to it are followed: it is the caller's own starting point."""
    return os.open(path, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)


def open_entry(directory: int, name: str, must_be_directory: bool = False) -> int:
    """A descriptor on the entry `name` of the open `directory`, never through
    a symbolic link and never waiting, as an open of a FIFO would. Raise
    Refused if the entry is a link, and OSError if it cannot be opened."""
    extra = os.O_DIRECTORY if must_be_directory else os.O_NONBLOCK
    try:
        return os.open(name, _FLAGS | extra, dir_fd=directory)
    except OSError:
        try:
            link = stat.S_ISLNK(os.lstat(name, dir_fd=directory).st_mode)
        except OSError:
            link = False
        if link:
            raise Refused("is a symbolic link", link=True) from None
        raise


def read_regular(descriptor: int) -> bytes:
    """The bytes of the regular file `descriptor` is open on. Raise Refused
    if it is open on anything else."""
    if not stat.S_ISREG(os.fstat(descriptor).st_mode):
        raise Refused("is not a regular file")
    with os.fdopen(os.dup(descriptor), "rb") as stream:
        return stream.read()


def copy_tree(source: str | Path, destination: str | Path) -> list[str]:
    """Copy the directory `source` to the new directory `destination`: its
    directories, and the bytes and executable bit of its regular files.
    Return a problem for every entry that was not copied, as `<relative
    path> <reason>`: a symbolic link, anything that is neither a regular
    file nor a directory, and anything that could not be read. Nothing is
    read through a link, whenever the link appears."""
    problems: list[str] = []
    root = os.open(source, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    try:
        _copy_directory(root, Path(destination), "", problems)
    finally:
        os.close(root)
    return sorted(problems)


def _copy_directory(directory: int, destination: Path, relative: str,
                    problems: list[str]) -> None:
    destination.mkdir()
    for name in sorted(os.listdir(directory)):
        path = f"{relative}{name}"
        try:
            entry = open_entry(directory, name)
        except Refused as exc:
            problems.append(f"{path} {exc.reason}")
            continue
        except OSError as exc:
            problems.append(f"{path} cannot be read: {exc.strerror}")
            continue
        try:
            mode = os.fstat(entry).st_mode
            if stat.S_ISDIR(mode):
                _copy_directory(entry, destination / name, f"{path}/", problems)
            elif stat.S_ISREG(mode):
                copy = destination / name
                copy.write_bytes(read_regular(entry))
                copy.chmod(0o755 if mode & stat.S_IXUSR else 0o644)
            else:
                problems.append(f"{path} is not a regular file or a directory")
        except OSError as exc:
            problems.append(f"{path} cannot be read: {exc.strerror}")
        finally:
            os.close(entry)
