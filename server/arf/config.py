"""The server's configuration, `config.toml` in the data directory.

The data directory is the owner's alone (mode 0700): it holds the ledger,
the registered pack copies, held-out data, the session registry and the
control socket. The configuration file in it names the port the server
listens on, the owner's session command that the launcher runs, the ledger
store (`cyoda`, the default, or `file`), the `cyoda` binary that `arf setup`
found, the three ports of the local Cyoda instance, `exec_path`, the
directories on which the programs the server runs (checkers and reproduce
commands) find theirs, and `session_executable`, the path prefixes under
which the executable of a session's Claude process lies.
"""
from __future__ import annotations

import os
import tomllib
from dataclasses import dataclass, field
from pathlib import Path

from .sandbox import DEFAULT_EXEC_PATH

DEFAULT_PORT = 47615
DEFAULT_DATA_DIR = "~/.local/share/arf"
STORES = ("cyoda", "file")
DEFAULT_STORE = "cyoda"
CYODA_PORTS = {"cyoda_http_port": 47616, "cyoda_grpc_port": 47617, "cyoda_admin_port": 47618}
FILE_NAME = "config.toml"


@dataclass
class Config:
    data_dir: Path
    port: int = DEFAULT_PORT
    session_command: list[str] = field(default_factory=list)
    store: str = DEFAULT_STORE
    cyoda_path: str | None = None  # the absolute path of the `cyoda` binary
    cyoda_http_port: int = CYODA_PORTS["cyoda_http_port"]
    cyoda_grpc_port: int = CYODA_PORTS["cyoda_grpc_port"]
    cyoda_admin_port: int = CYODA_PORTS["cyoda_admin_port"]
    exec_path: list[str] = field(default_factory=lambda: list(DEFAULT_EXEC_PATH))
    session_executable: list[str] = field(default_factory=list)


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
    ports = {}
    for name, default in {"port": DEFAULT_PORT, **CYODA_PORTS}.items():
        port = values.get(name, default)
        if not (isinstance(port, int) and not isinstance(port, bool) and 0 < port < 65536):
            raise ValueError(f"{path}: {name} must be a port number, not {port!r}")
        ports[name] = port
    command = values.get("session_command", [])
    if not (isinstance(command, list) and all(isinstance(arg, str) for arg in command)):
        raise ValueError(f"{path}: session_command must be a list of strings")
    store = values.get("store", DEFAULT_STORE)
    if store not in STORES:
        raise ValueError(f"{path}: store must be one of {', '.join(STORES)}, not {store!r}")
    cyoda_path = values.get("cyoda_path")
    if cyoda_path is not None and not (isinstance(cyoda_path, str)
                                       and os.path.isabs(cyoda_path)):
        raise ValueError(f"{path}: cyoda_path must be an absolute path, not {cyoda_path!r}")
    exec_path = _directories(path, values, "exec_path", list(DEFAULT_EXEC_PATH))
    if not exec_path:
        raise ValueError(f"{path}: exec_path must name at least one directory")
    return Config(Path(data_dir), ports.pop("port"), command, store, cyoda_path, **ports,
                  exec_path=exec_path,
                  session_executable=_directories(path, values, "session_executable", []))


def _directories(path: Path, values: dict, name: str, default: list[str]) -> list[str]:
    """The list of absolute paths the file gives for `name`."""
    found = values.get(name, default)
    if not (isinstance(found, list)
            and all(isinstance(d, str) and os.path.isabs(d) for d in found)):
        raise ValueError(f"{path}: {name} must be a list of absolute paths, not {found!r}")
    return list(found)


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
    if config.cyoda_path is not None:
        text += f"cyoda_path = {_string(config.cyoda_path)}\n"
    for name in CYODA_PORTS:
        text += f"{name} = {int(getattr(config, name))}\n"
    text += f"exec_path = [{', '.join(_string(d) for d in config.exec_path)}]\n"
    text += ("session_executable = "
             f"[{', '.join(_string(e) for e in config.session_executable)}]\n")
    path = config.data_dir / FILE_NAME
    partial = path.with_name(FILE_NAME + ".partial")
    partial.write_text(text, encoding="utf-8")
    os.replace(partial, path)
