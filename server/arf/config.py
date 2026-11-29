"""The server's configuration, `config.toml` in the data directory.

The data directory is the owner's alone (mode 0700): it holds the ledger,
the registered pack copies, held-out data, the session registry and the
control socket. The configuration file in it names the port the server
listens on, the owner's session command that the launcher runs, and the
ledger store (`file` or `cyoda`).
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 47615
DEFAULT_DATA_DIR = "~/.local/share/arf"
STORES = ("file", "cyoda")
FILE_NAME = "config.toml"


@dataclass
class Config:
    data_dir: Path
    port: int = DEFAULT_PORT
    session_command: list[str] = field(default_factory=list)
    store: str = "file"


def data_dir() -> Path:
    """The data directory: `ARF_DATA_DIR` if set, else `~/.local/share/arf`."""
    return Path(os.environ.get("ARF_DATA_DIR") or os.path.expanduser(DEFAULT_DATA_DIR))


def make_private(path: Path) -> None:
    """Create the data directory if needed, readable by the owner only."""
    path.mkdir(mode=0o700, parents=True, exist_ok=True)
    path.chmod(0o700)


def load(data_dir: Path) -> Config:
    """The configuration in `data_dir`; the defaults, with an empty session
    command, when there is no file. Raise ValueError if the file is not valid."""
    path = Path(data_dir) / FILE_NAME
    try:
        values = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return Config(Path(data_dir))
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"{path} is not valid TOML: {exc}") from exc
    port = values.get("port", DEFAULT_PORT)
    if not (isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536):
        raise ValueError(f"{path}: port must be a port number, not {port!r}")
    command = values.get("session_command", [])
    if not (isinstance(command, list) and all(isinstance(arg, str) for arg in command)):
        raise ValueError(f"{path}: session_command must be a list of strings")
    store = values.get("store", "file")
    if store not in STORES:
        raise ValueError(f"{path}: store must be one of {', '.join(STORES)}, not {store!r}")
    return Config(Path(data_dir), port, command, store)


_ESCAPES = {'"': '\\"', "\\": "\\\\", "\b": "\\b", "\t": "\\t", "\n": "\\n",
            "\f": "\\f", "\r": "\\r"}


def _string(value: str) -> str:
    """`value` as a TOML basic string."""
    out = []
    for char in value:
        if char in _ESCAPES:
            out.append(_ESCAPES[char])
        elif ord(char) < 0x20 or ord(char) == 0x7F:
            out.append(f"\\u{ord(char):04X}")
        else:
            out.append(char)
    return '"' + "".join(out) + '"'


def save(config: Config) -> None:
    """Write `config` to `<data_dir>/config.toml`, creating the data directory."""
    make_private(config.data_dir)
    text = (f"port = {int(config.port)}\n"
            f"session_command = [{', '.join(_string(arg) for arg in config.session_command)}]\n"
            f"store = {_string(config.store)}\n")
    path = config.data_dir / FILE_NAME
    partial = path.with_name(FILE_NAME + ".partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)
