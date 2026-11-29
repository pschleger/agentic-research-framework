"""The server's copies of registered packs.

Registering a pack copies its directory into the data directory under its name
and tree hash. Checks run from these copies, so nothing an agent edits in the
project's pack directory changes a verdict. A pack holds files and directories
only: a symbolic link anywhere in it is refused and never followed, so no
copy takes in a file from outside the pack. Each copy stays in place once
written: a run keeps the copy whose hash it recorded, whatever is registered
later.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path
from typing import Callable

from . import nofollow
from .pack import LINK_PROBLEM, Pack, PackError, load_pack, tree_hash

HASH = re.compile(r"[0-9a-f]{64}")
_LINK = re.compile(r"is a symbolic link$")


class PackChanged(Exception):
    """A pack's files differ from its registered copy. `changes` lists each
    differing file as `modified: <path>`, `added: <path>` or `removed: <path>`."""

    def __init__(self, name: str, changes: list[str]) -> None:
        self.name = name
        self.changes = changes
        super().__init__(f"pack {name} differs from its registered copy: " + "; ".join(changes))


def _is_name(name: object) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..") and Path(name).name == name


def _files(root: Path) -> dict[str, Path]:
    return {p.relative_to(root).as_posix(): p for p in root.rglob("*") if p.is_file()}


def changes_between(old: Path, new: Path) -> list[str]:
    """The files that differ between two pack directories, in path order."""
    before, after = _files(old), _files(new)
    found = []
    for name in sorted(before.keys() | after.keys()):
        if name not in before:
            found.append(f"added: {name}")
        elif name not in after:
            found.append(f"removed: {name}")
        elif before[name].read_bytes() != after[name].read_bytes():
            found.append(f"modified: {name}")
    return found


class PackRegistry:
    """Registered packs under `<data_dir>/packs/<name>/<tree_hash>/`, with
    `<data_dir>/packs/<name>/current.json` naming the source directory and the
    hash of the current copy."""

    def __init__(self, data_dir: str | Path) -> None:
        self.root = Path(data_dir) / "packs"

    def _home(self, name: str) -> Path:
        if not _is_name(name):
            raise KeyError(f"{name!r} is not a pack name")
        return self.root / name

    def _record(self, name: str) -> dict[str, str]:
        try:
            return json.loads((self._home(name) / "current.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(f"no pack named {name!r} is registered") from None

    def register(self, source: str | Path, accept_changes: bool = False,
                 check: Callable[[Pack, Pack], list[str]] | None = None) -> Pack:
        """Validate the pack at `source`, copy it and make the copy current.
        Raise PackError if it does not conform or holds a symbolic link, and
        PackChanged if a different version of it is registered and
        `accept_changes` is false. When a different version is registered,
        `check` is given the registered copy and the new one and returns the
        reasons the change cannot be registered at all; any reason is raised
        as PackError, before the owner is asked anything."""
        if Path(source).is_symlink():
            raise PackError(Path(source), ["the pack directory is a symbolic link"])
        source = Path(source).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        # The source is in the project, where it can change at any moment. It
        # is copied once, entry by entry from open descriptors and never
        # through a link; only the copy is then validated and hashed, so what
        # is registered is what was checked.
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            staged = staging / "pack"
            try:
                problems = nofollow.copy_tree(source, staged)
            except OSError as exc:
                problems = [f"the pack directory cannot be read: {exc.strerror}"]
            if problems:
                raise PackError(source, [_LINK.sub(LINK_PROBLEM, p) for p in problems])
            pack = load_pack(staged)
            if not _is_name(pack.name):
                raise PackError(source, [f"[pack] name {pack.name!r} cannot name a directory"])
            digest = tree_hash(staged)
            home = self.root / pack.name
            try:
                held = self._record(pack.name)["tree_hash"]
            except KeyError:
                held = None
            if held is not None and held != digest:
                problems = check(load_pack(home / held), pack) if check is not None else []
                if problems:
                    raise PackError(source, problems)
                if not accept_changes:
                    raise PackChanged(pack.name, changes_between(home / held, staged))
            copy = home / digest
            if not copy.is_dir():
                home.mkdir(exist_ok=True)
                staged.rename(copy)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        record = home / "current.json"
        partial = home / "current.json.partial"
        partial.write_text(json.dumps({"source": str(source), "tree_hash": digest}),
                           encoding="utf-8")
        os.replace(partial, record)
        return load_pack(copy)

    def current(self, name: str) -> Pack:
        return self.at(name, self._record(name)["tree_hash"])

    def at(self, name: str, tree_hash: str) -> Pack:
        """The copy of `name` registered with `tree_hash`, as it now is on disk."""
        copy = self._home(name) / tree_hash
        if not (isinstance(tree_hash, str) and HASH.fullmatch(tree_hash) and copy.is_dir()):
            raise KeyError(f"no copy of pack {name!r} has hash {tree_hash!r}")
        return load_pack(copy)

    def source(self, name: str) -> Path:
        """The project directory the current copy was registered from."""
        return Path(self._record(name)["source"])

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if (p / "current.json").is_file())


class DirectoryPacks:
    """Packs read directly from a directory of pack directories, with no copies.
    `at` returns the pack as it is on disk, whatever hash is asked for."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root)

    def _dir(self, name: str) -> Path:
        path = self.root / name
        if not (_is_name(name) and (path / "pack.toml").is_file()):
            raise KeyError(f"no pack named {name!r} in {self.root}")
        return path

    def current(self, name: str) -> Pack:
        return load_pack(self._dir(name))

    def at(self, name: str, tree_hash: str) -> Pack:
        return load_pack(self._dir(name))

    def source(self, name: str) -> Path:
        return self._dir(name)

    def names(self) -> list[str]:
        if not self.root.is_dir():
            return []
        return sorted(p.name for p in self.root.iterdir() if (p / "pack.toml").is_file())
