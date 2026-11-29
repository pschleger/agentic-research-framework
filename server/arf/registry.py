"""The service's copies of packs.

Registering a pack copies its directory under its name and tree hash. Checks
run from these copies, so an edit in the project's pack directory changes no
verdict of a run under way. Each copy stays in place once written: a run keeps
the copy whose hash it recorded, and a changed pack is simply a new copy.
"""
from __future__ import annotations

import json
import os
import re
import shutil
import tempfile
from pathlib import Path

from .pack import Pack, PackError, load_pack, tree_hash

HASH = re.compile(r"[0-9a-f]{64}")


def _is_name(name: object) -> bool:
    return isinstance(name, str) and name not in ("", ".", "..") and Path(name).name == name


class PackRegistry:
    """Registered packs under `<data_dir>/packs/<name>/<tree_hash>/`, with
    `<data_dir>/packs/<name>/current.json` naming the source directory and the
    hash of the current copy. With `sources`, the directory packs are read
    from, the source of a pack is `<sources>/<name>` whether or not it has
    been registered."""

    def __init__(self, data_dir: str | Path, sources: str | Path | None = None) -> None:
        self.root = Path(data_dir) / "packs"
        self.sources = Path(sources) if sources is not None else None

    def _home(self, name: str) -> Path:
        if not _is_name(name):
            raise KeyError(f"{name!r} is not a pack name")
        return self.root / name

    def _record(self, name: str) -> dict[str, str]:
        try:
            return json.loads((self._home(name) / "current.json").read_text(encoding="utf-8"))
        except FileNotFoundError:
            raise KeyError(f"no pack named {name!r} is registered") from None

    def register(self, source: str | Path) -> Pack:
        """Validate the pack at `source`, copy it and make the copy current.
        Raise PackError if it does not conform or cannot be copied."""
        source = Path(source).resolve()
        self.root.mkdir(parents=True, exist_ok=True)
        # The copy is validated and hashed, so what is registered is what was
        # checked even if the source changes meanwhile.
        staging = Path(tempfile.mkdtemp(prefix=".staging-", dir=self.root))
        try:
            staged = staging / "pack"
            try:
                shutil.copytree(source, staged)
            except (shutil.Error, OSError) as exc:
                raise PackError(source, [f"the pack directory cannot be copied: {exc}"]) from exc
            pack = load_pack(staged)
            if not _is_name(pack.name):
                raise PackError(source, [f"[pack] name {pack.name!r} cannot name a directory"])
            digest = tree_hash(staged)
            home = self.root / pack.name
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
        """The project directory of the pack: under `sources`, or the one its
        current copy was registered from."""
        if self.sources is not None:
            if not _is_name(name):
                raise KeyError(f"{name!r} is not a pack name")
            return self.sources / name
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
