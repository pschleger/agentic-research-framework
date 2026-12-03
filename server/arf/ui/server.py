"""The case UI's HTTP server: read-only JSON about a project's record, the
page's static files, and the `arf-ui` command that runs it.

The server binds 127.0.0.1 and answers only a request whose Host is a loopback
name. One lock guards every use of the project, since its record is shared
between request threads.
"""
from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, unquote, urlsplit

from arf.cyoda.client import CyodaError
from arf.ui import areas, case, views
from arf.ui.source import UiProject

STATIC = Path(__file__).resolve().parent / "static"
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
         ".js": "text/javascript; charset=utf-8", ".woff2": "font/woff2",
         ".txt": "text/plain; charset=utf-8", ".svg": "image/svg+xml"}
PAGES = ("/", "/activity", "/statistics", "/instance")
LOOPBACK = re.compile(r"(127\.0\.0\.1|localhost|\[::1\])(:[0-9]+)?", re.I)
JSON = "application/json; charset=utf-8"
EVENTS_LIMIT = 200
HEAD_LIMIT = 100000
NUMBER = re.compile(r"[0-9]{1,18}")
CLOSE_WAIT_S = 5.0  # how long ending waits for a request that is using the project


class Refused(Exception):
    """A request the server answers with `status` and `message`."""

    def __init__(self, status: int, message: str) -> None:
        super().__init__(message)
        self.status = status
        self.message = message


def _host_ok(host: str | None) -> bool:
    return bool(host and LOOPBACK.fullmatch(host))


def _number(query: dict, name: str, default: int | None = None) -> int | None:
    values = query.get(name)
    if not values:
        return default
    if not NUMBER.fullmatch(values[-1]):
        raise Refused(400, f"{name} must be a whole number of at most 18 digits, not {values[-1]!r}")
    return int(values[-1])


def _said(exc: Exception) -> str:
    """What a response says of `exc`. Cyoda's own text is left out, since nothing
    guarantees it holds no token or secret."""
    if isinstance(exc, CyodaError):
        reached = ("could not be reached" if exc.status == 0
                   else f"answered with HTTP status {exc.status}")
        return f"The project's Cyoda instance could not be read: it {reached}."
    return str(exc) or type(exc).__name__


def _encode(data: dict) -> bytes:
    return json.dumps(data).encode("utf-8")


def _json(data: dict, status: int = 200) -> tuple[int, str, bytes, dict]:
    return status, JSON, _encode(data), {}


class Handler(BaseHTTPRequestHandler):
    server: "CaseServer"
    protocol_version = "HTTP/1.1"

    def log_message(self, format, *args) -> None:  # the command prints only its address and problems
        pass

    # ---- answering -------------------------------------------------------------
    def _send(self, status: int, kind: str, body: bytes, extra: dict | None = None) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if kind.startswith("text/html"):
            self.send_header("Content-Security-Policy", "default-src 'self'")
        for name, value in (extra or {}).items():
            self.send_header(name, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, status: int, data: dict) -> None:
        self._send(status, JSON, _encode(data))

    def _handle(self) -> None:
        # A refused request's body is not read, so its connection is not used again.
        if not _host_ok(self.headers.get("Host")):
            self.close_connection = True
            return self._send(403, JSON, _encode(
                {"error": "this server answers only requests addressed to 127.0.0.1, "
                          "localhost or [::1]"}), {"Connection": "close"})
        if self.command != "GET":
            self.close_connection = True
            return self._send(405, JSON, _encode(
                {"error": f"{self.command} is not allowed: this server only reads"}),
                {"Allow": "GET", "Connection": "close"})
        url = urlsplit(self.path)
        path, query = unquote(url.path), parse_qs(url.query, keep_blank_values=True)
        try:
            if path.startswith("/api/"):
                self._send(*self._api(path, query))
            elif path.startswith("/case/") or path in PAGES:
                self._file(STATIC / "index.html")
            elif path.startswith("/static/"):
                self._static(path[len("/static/"):])
            else:
                raise Refused(404, f"there is nothing at {path}")
        except Refused as exc:
            self._json(exc.status, {"error": exc.message})
        except ConnectionError:
            pass  # the client has gone
        except Exception as exc:
            self._json(500, {"error": _said(exc)})

    do_GET = do_POST = do_PUT = do_DELETE = do_PATCH = do_HEAD = do_OPTIONS = _handle

    # ---- files -------------------------------------------------------------------
    def _file(self, target: Path) -> None:
        self._send(200, TYPES[target.suffix], target.read_bytes())

    def _static(self, name: str) -> None:
        try:
            target = (STATIC / name).resolve()
            ok = target.is_relative_to(STATIC.resolve()) and target.is_file()
        except (OSError, ValueError):
            ok = False
        if not ok or target.suffix not in TYPES:
            raise Refused(404, f"there is no static file {name}")
        self._file(target)

    # ---- the api -----------------------------------------------------------------
    def _api(self, path: str, query: dict) -> tuple[int, str, bytes, dict]:
        """The arguments of `_send` for `path`. The project is used, and the JSON
        built from its record, under the lock."""
        project = self.server.project
        with self.server.lock:
            if path == "/api/project":
                record = self._record(project)  # the status tells how this read went
                return _json(views.project(project.status(), record))
            if path == "/api/cases":
                return _json(views.cases(self._record(project), project.pack))
            if path == "/api/statistics":
                hidden = _number(query, "hidden", 0)
                if hidden not in (0, 1):
                    raise Refused(400, "hidden must be 0 or 1")
                return _json(areas.statistics(self._record(project), project.pack, bool(hidden)))
            if path == "/api/instance":
                return _json(areas.instance(self._record(project), project))
            if path.startswith("/api/cases/"):
                run_id = path[len("/api/cases/"):]
                record = self._record(project)
                try:
                    run = record.ledger.get("Run", run_id)
                except KeyError:
                    raise Refused(404, f"no run {run_id}") from None
                return _json(case.case(record, run_id, project.pack(run), project.artifact))
            if path == "/api/events":
                after, before = _number(query, "after", 0), _number(query, "before")
                limit = min(_number(query, "limit", EVENTS_LIMIT), EVENTS_LIMIT)
                run_id = (query.get("run") or [None])[-1]
                skip_hidden = _number(query, "skip_hidden", 0)
                if skip_hidden not in (0, 1):
                    raise Refused(400, "skip_hidden must be 0 or 1")
                page = case.events(self._record(project), after, run_id, before, limit,
                                   bool(skip_hidden))
                return _json({**page, "record_epoch": project.record_epoch})
            if path.startswith("/api/artifacts/"):
                return self._artifact(project, path[len("/api/artifacts/"):], query)
        raise Refused(404, f"there is nothing at {path}")

    @staticmethod
    def _record(project: UiProject):
        try:
            return project.record()
        except Exception as exc:
            raise Refused(503, _said(exc)) from None

    @staticmethod
    def _artifact(project: UiProject, sha256: str, query: dict) -> tuple[int, str, bytes, dict]:
        head = _number(query, "head")
        if head is not None and not 1 <= head <= HEAD_LIMIT:
            raise Refused(400, f"head must be between 1 and {HEAD_LIMIT}")
        try:
            data = project.artifact(sha256)
        except KeyError:
            raise Refused(404, f"no artifact has hash {sha256}") from None
        if head is not None:
            return _json(case.artifact_head(data, head))
        return (200, "application/octet-stream", data,
                {"Content-Disposition": f'attachment; filename="{sha256}"'})


class CaseServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, address, project: UiProject) -> None:
        super().__init__(address, Handler)
        self.project = project
        self.lock = threading.Lock()


def serve(project: UiProject, port: int = 0) -> ThreadingHTTPServer:
    """A server for `project` bound to 127.0.0.1:`port`, not yet serving. Port 0
    takes a free port."""
    return CaseServer(("127.0.0.1", port), project)


def _interrupt(signum, frame) -> None:
    """End the serving as Ctrl-C does, so that the project is closed."""
    raise KeyboardInterrupt


def _close(project: UiProject, lock: threading.Lock | None) -> None:
    """Close the project once no request is using it, so that an instance a
    request is starting at this moment is stopped too. A request that does not
    finish in `CLOSE_WAIT_S` is not waited for. The lock is kept: no request
    uses the project after it is closed."""
    if lock is not None:
        lock.acquire(timeout=CLOSE_WAIT_S)
    project.close()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arf-ui", description="Show a project's cases in the browser, read-only.")
    parser.add_argument("--project", default=".", help="the project directory (default: here)")
    parser.add_argument("--port", type=int, default=0, help="the port (default: a free one)")
    parser.add_argument("--no-open", action="store_true", help="do not open the browser")
    args = parser.parse_args(argv)
    if not 0 <= args.port <= 65535:
        print(f"{args.port} is not a port: pick one from 1 to 65535 with --port, or leave "
              "--port out to take a free one.", file=sys.stderr)
        return 2
    project = UiProject(Path(args.project))
    httpd = None
    ending = (signal.SIGTERM, signal.SIGHUP)
    before = [signal.signal(sig, _interrupt) for sig in ending]
    try:
        try:
            httpd = serve(project, args.port)
        except OSError:
            print(f"Port {args.port} is not free: stop what uses it or pick another with --port.",
                  file=sys.stderr)
            return 2
        url = f"http://127.0.0.1:{httpd.server_address[1]}/"
        print(f"Case UI: {url}", flush=True)
        if not args.no_open:
            webbrowser.open(url)
        try:
            httpd.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            httpd.server_close()
        return 0
    except KeyboardInterrupt:  # a signal to end before or after the serving
        return 0
    finally:
        # A second signal must not cut the closing short and leave the instance.
        interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        for sig in ending:
            signal.signal(sig, signal.SIG_IGN)
        try:
            _close(project, httpd.lock if httpd is not None else None)
        finally:
            signal.signal(signal.SIGINT, interrupt)
            for sig, handler in zip(ending, before):
                signal.signal(sig, handler)
