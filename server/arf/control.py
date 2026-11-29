"""The control channel: a Unix socket in the data directory, through which
the launcher registers sessions and packs and asks the server to stop.

Each request and each reply is one JSON object on one line. Only the owner
can connect: the socket has mode 0600 from the moment it exists, inside the
owner's private data directory.
"""
from __future__ import annotations

import json
import logging
import os
import socket
import stat
import threading
import time
from pathlib import Path
from typing import Callable

CONNECTION_TIMEOUT = 30.0

log = logging.getLogger("arf.server")


def _reply(handler: Callable[[dict], dict], line: bytes) -> dict:
    try:
        message = json.loads(line.decode("utf-8"))
        if not isinstance(message, dict):
            raise ValueError("a request must be a JSON object")
        return handler(message)
    except Exception as exc:  # every failure is a reply, never a dropped connection
        # A KeyError's text is its key quoted; the message is the key itself.
        text = exc.args[0] if isinstance(exc, KeyError) and exc.args else str(exc)
        return {"error": str(text) or type(exc).__name__}


def _converse(conn: socket.socket, handler: Callable[[dict], dict]) -> None:
    with conn, conn.makefile("rwb") as stream:
        try:
            for line in stream:
                stream.write((json.dumps(_reply(handler, line)) + "\n").encode("utf-8"))
                stream.flush()
        except OSError:  # the client went away or stopped talking
            pass


def serve(sock_path: Path, handler: Callable[[dict], dict]) -> threading.Thread:
    """Listen on `sock_path` and answer each request line with `handler`'s
    reply; an exception the handler raises is replied as `{"error": message}`.
    Return the started thread that accepts connections."""
    sock_path = Path(sock_path)
    try:
        if stat.S_ISSOCK(os.lstat(sock_path).st_mode):
            sock_path.unlink()  # left by a server that did not stop cleanly
    except FileNotFoundError:
        pass
    listener = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
    previous = os.umask(0o177)
    try:
        listener.bind(str(sock_path))
    finally:
        os.umask(previous)
    os.chmod(sock_path, 0o600)
    listener.listen()

    def accept() -> None:
        # A connection that cannot be accepted or served is logged and
        # dropped; the channel goes on accepting the next one.
        while True:
            conn = None
            try:
                conn, _ = listener.accept()
                conn.settimeout(CONNECTION_TIMEOUT)
                # Not daemon threads: a reply being written finishes before the
                # process exits, the reply to a stop request among them.
                threading.Thread(target=_converse, args=(conn, handler)).start()
            except Exception:
                log.exception("the control channel could not serve a connection")
                if conn is not None:
                    conn.close()
                if listener.fileno() == -1:  # the listening socket is closed
                    return
                time.sleep(0.1)

    thread = threading.Thread(target=accept, name="arf-control", daemon=True)
    thread.start()
    return thread


def request(sock_path: Path, message: dict, timeout: float = 10.0) -> dict:
    """Send `message` to the server listening on `sock_path` and return its reply."""
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as conn:
        conn.settimeout(timeout)
        conn.connect(str(sock_path))
        with conn.makefile("rwb") as stream:
            stream.write((json.dumps(message) + "\n").encode("utf-8"))
            stream.flush()
            line = stream.readline()
    if not line:
        raise ConnectionError(f"no reply from {sock_path}")
    return json.loads(line.decode("utf-8"))
