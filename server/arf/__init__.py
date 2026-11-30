"""Agentic research framework: ledger service core."""
from __future__ import annotations

from pathlib import Path

# The framework's Python package, as it is distributed.
DISTRIBUTION = "arf-ledger"


def version() -> str | None:
    """The version of the framework's package: as installed, or else as the
    `pyproject.toml` of the checkout this module is in gives it. None when
    neither says."""
    import importlib.metadata
    import tomllib

    try:
        return importlib.metadata.version(DISTRIBUTION)
    except importlib.metadata.PackageNotFoundError:
        pass
    try:
        with open(Path(__file__).resolve().parents[1] / "pyproject.toml", "rb") as f:
            project = tomllib.load(f)["project"]
    except (OSError, KeyError, tomllib.TOMLDecodeError):
        return None
    return project.get("version") if project.get("name") == DISTRIBUTION else None
