"""(UI) The HTTP server: its routes, its refusals and the `arf-ui` command."""
import http.client
import json
import os
import re
import signal
import socket
import subprocess
import sys
import threading
from contextlib import contextmanager

import pytest

from arf.cyoda.client import CyodaError
from arf.ui import server
from arf.ui.source import UiProject
from helpers import needs_cyoda
from make_demo import make_demo


@contextmanager
def running(project):
    """`project` served on a free port: a `get(path, host=None, method="GET")`
    returning (status, headers, body)."""
    httpd = server.serve(project)
    thread = threading.Thread(target=httpd.serve_forever, daemon=True)
    thread.start()
    port = httpd.server_address[1]

    def get(path, host=None, method="GET"):
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        try:
            conn.request(method, path, headers={"Host": host or f"127.0.0.1:{port}"})
            response = conn.getresponse()
            return response.status, response.headers, response.read()
        finally:
            conn.close()

    get.project_port = port
    try:
        yield get
    finally:
        httpd.shutdown()
        httpd.server_close()
        thread.join()
        project.close()


@pytest.fixture
def ui(demo):
    root, runs = demo
    project = UiProject(root)
    with running(project) as get:
        get.project, get.runs, get.root = project, runs, root
        yield get


def as_json(body):
    return json.loads(body.decode("utf-8"))


def test_cases_lists_the_running_and_the_completed_case(ui):
    status, headers, body = ui("/api/cases")
    cases = as_json(body)
    assert status == 200
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert {c["id"] for c in cases["running"]} == {ui.runs["open"], ui.runs["review"]}
    assert [c["id"] for c in cases["completed"]] == [ui.runs["ended"]]


def test_the_record_epoch_is_told_with_the_project_and_the_events(ui):
    status, _, body = ui("/api/project")
    epoch = as_json(body)["record_epoch"]
    assert status == 200 and isinstance(epoch, int)
    assert as_json(ui("/api/events")[2])["record_epoch"] == epoch


def test_the_record_epoch_changes_when_the_record_is_rewritten(ui):
    log = ui.root / ".arf" / "ledger" / "events.jsonl"
    epoch = as_json(ui("/api/project")[2])["record_epoch"]
    lines = log.read_bytes().splitlines(keepends=True)
    log.write_bytes(b"".join(lines[:6]))
    ui.project._read_at = None  # the refresh is due
    page = as_json(ui("/api/events")[2])
    assert page["last_seq"] == 6 and page["record_epoch"] != epoch
    assert as_json(ui("/api/project")[2])["record_epoch"] == page["record_epoch"]


def test_the_project_is_described(ui):
    status, _, body = ui("/api/project")
    assert status == 200 and as_json(body)["name"] == ui.root.name


def test_a_case_and_an_unknown_case(ui):
    status, _, body = ui(f"/api/cases/{ui.runs['ended']}")
    assert status == 200 and "result" in as_json(body)
    status, _, body = ui("/api/cases/run-999999")
    assert status == 404 and as_json(body) == {"error": "no run run-999999"}


def test_events_after_a_seq_and_a_bad_number(ui):
    status, _, body = ui("/api/events?after=0")
    page = as_json(body)
    assert status == 200 and page["events"] and page["last_seq"] >= 1
    status, _, body = ui(f"/api/events?after={page['last_seq']}")
    assert status == 200 and as_json(body)["events"] == []
    status, _, body = ui(f"/api/events?run={ui.runs['ended']}&limit=1")
    assert status == 200 and len(as_json(body)["events"]) == 1
    for query in ("after=x", "limit=x", "before=1.5", "after=-1"):
        status, _, body = ui(f"/api/events?{query}")
        assert status == 400 and "error" in as_json(body)


def test_the_events_limit_is_capped(ui):
    status, _, body = ui("/api/events?after=0&limit=100000")
    assert status == 200 and len(as_json(body)["events"]) <= 200


def sha_of_an_artifact(ui):
    for case_id in (ui.runs["ended"], ui.runs["open"], ui.runs["review"]):
        for sha in re.findall(r"[0-9a-f]{64}", json.dumps(as_json(ui(f"/api/cases/{case_id}")[2]))):
            return sha
    raise AssertionError("the demo holds no artifact")


def test_an_artifact_whole_and_by_its_head(ui):
    sha = sha_of_an_artifact(ui)
    data = ui.project.artifact(sha)
    status, headers, body = ui(f"/api/artifacts/{sha}")
    assert status == 200 and body == data
    assert headers["Content-Type"] == "application/octet-stream"
    assert headers["Content-Disposition"].startswith("attachment")
    status, headers, body = ui(f"/api/artifacts/{sha}?head=2")
    head = as_json(body)
    assert status == 200 and head["size"] == len(data)
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert head["text"] == data.decode("utf-8")[:2]
    assert ui("/api/artifacts/" + "0" * 64)[0] == 404


def test_a_bad_head_is_refused(ui):
    sha = sha_of_an_artifact(ui)
    for head in ("x", "0", "-1", "1.5", "100001", ""):
        assert ui(f"/api/artifacts/{sha}?head={head}")[0] == 400
    assert ui(f"/api/artifacts/{sha}?head=100000")[0] == 200


def test_paths_outside_static_are_refused(ui):
    for p in ("/static/../server.py", "/static/%2e%2e/%2e%2e/pyproject.toml",
              "/api/artifacts/..%2f..%2fstore", "/static/%00", "/static/", "/nothing"):
        assert ui(p)[0] == 404


def test_static_files_have_a_type_by_suffix(ui, tmp_path, monkeypatch):
    STATIC = tmp_path / "static"
    STATIC.mkdir()
    monkeypatch.setattr(server, "STATIC", STATIC)
    for name, kind in (("a.css", "text/css"), ("a.js", "text/javascript"),
                       ("a.woff2", "font/woff2"), ("a.txt", "text/plain"),
                       ("a.html", "text/html")):
        (STATIC / name).write_bytes(b"x")
        try:
            status, headers, _ = ui(f"/static/{name}")
        finally:
            (STATIC / name).unlink()
        assert status == 200 and headers["Content-Type"].split(";")[0] == kind
    (STATIC / "a.json").write_bytes(b"{}")
    try:
        assert ui("/static/a.json")[0] == 404
    finally:
        (STATIC / "a.json").unlink()


def test_the_icon_is_served_as_svg_with_the_same_headers(ui):
    status, headers, body = ui("/static/favicon.svg")
    assert status == 200 and headers["Content-Type"] == "image/svg+xml"
    assert headers["Cache-Control"] == "no-store"
    assert headers["X-Content-Type-Options"] == "nosniff"
    text = body.decode("utf-8")
    assert text.lstrip().startswith("<svg") and "<script" not in text.lower()
    # No reference leaves the file: the only address in it is the SVG namespace's name.
    assert "href" not in text and "url(" not in text
    assert text.replace('xmlns="http://www.w3.org/2000/svg"', "").count("//") == 0


def test_a_foreign_host_is_refused(ui):
    assert ui("/api/cases", host="evil.example")[0] == 403
    assert ui("/api/cases", host="127.0.0.1.evil.example")[0] == 403
    for host in ("localhost:1", "localhost", "127.0.0.1:9", "[::1]:80", "[::1]"):
        assert ui("/api/cases", host=host)[0] == 200


def test_other_methods_are_refused(ui):
    for method in ("POST", "PUT", "DELETE", "PATCH", "HEAD"):
        assert ui("/api/cases", method=method)[0] == 405


def test_a_refusal_closes_the_connection(ui):
    """A refused request's body is never read, so nothing after it is taken
    for a request."""
    port = ui.project_port
    for request in (b"POST /api/cases HTTP/1.1\r\nHost: 127.0.0.1\r\nContent-Length: 34\r\n\r\n"
                    b"GET /api/cases HTTP/1.1\r\nHost: x\r\n\r\n",
                    b"GET /api/cases HTTP/1.1\r\nHost: evil.example\r\n\r\n"):
        with socket.create_connection(("127.0.0.1", port), timeout=10) as s:
            s.sendall(request)
            answer = b""
            while chunk := s.recv(65536):  # ends when the server closes
                answer += chunk
        assert answer.count(b"HTTP/1.1 ") == 1
        assert b"\r\nConnection: close\r\n" in answer
    status, headers, _ = ui("/api/cases")
    assert status == 200 and headers.get("Connection") is None


def test_every_response_says_not_to_store_or_sniff(ui):
    for path in ("/api/cases", "/api/cases/run-999999", "/nothing", "/"):
        _, headers, _ = ui(path)
        assert headers["Cache-Control"] == "no-store"
        assert headers["X-Content-Type-Options"] == "nosniff"
    assert ui("/api/cases", method="POST")[1]["Cache-Control"] == "no-store"


def test_pages_fall_back_to_the_index(ui):
    for path in ("/", f"/case/{ui.runs['ended']}", "/activity", "/statistics", "/instance"):
        status, headers, body = ui(path)
        assert status == 200 and headers["Content-Type"].startswith("text/html")
        assert headers["Content-Security-Policy"] == "default-src 'self'"
        assert b"app.js" in body
    assert ui("/api/cases")[1].get("Content-Security-Policy") is None


def test_a_record_that_cannot_be_read_answers_503_and_serving_goes_on(ui):
    def broken():
        raise RuntimeError("the record is unreadable")
    ui.project.record = broken
    status, headers, body = ui("/api/cases")
    assert status == 503 and as_json(body) == {"error": "the record is unreadable"}
    assert headers["Content-Type"] == "application/json; charset=utf-8"
    assert ui(f"/api/cases/{ui.runs['ended']}")[0] == 503
    assert ui("/api/events")[0] == 503
    del ui.project.record
    assert ui("/api/cases")[0] == 200


def test_cyodas_own_error_text_is_kept_out_of_a_response(ui):
    def broken():
        raise CyodaError(401, '{"detail": "secret-abc"}')
    ui.project.record = broken
    status, _, body = ui("/api/cases")
    assert status == 503 and b"secret-abc" not in body
    assert "401" in as_json(body)["error"] and "Cyoda" in as_json(body)["error"]
    ui.project.record = lambda: (_ for _ in ()).throw(CyodaError(0, "refused"))
    assert "could not be reached" in as_json(ui("/api/cases")[2])["error"]


def test_a_number_of_thousands_of_digits_is_refused(ui):
    assert ui("/api/events?after=" + "9" * 5000)[0] == 400
    assert ui("/api/events?limit=" + "1" * 19)[0] == 400


def test_an_unexpected_failure_answers_500_and_serving_goes_on(ui, capfd, monkeypatch):
    def raising(*a, **k):
        raise CyodaError(500, "secret-xyz")
    monkeypatch.setattr(server.views, "cases", raising)
    status, _, body = ui("/api/cases")
    assert status == 500 and "error" in as_json(body) and b"secret-xyz" not in body
    monkeypatch.setattr(server.case, "events", lambda *a, **k: 1 / 0)
    status, _, body = ui("/api/events")
    assert status == 500 and "error" in as_json(body)
    monkeypatch.undo()
    assert ui("/api/cases")[0] == 200
    assert capfd.readouterr().err == ""


def test_requests_are_answered_at_the_same_time(ui):
    results = []

    def fetch():
        results.append(ui("/api/cases")[0])
    threads = [threading.Thread(target=fetch) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert results == [200] * 8


@needs_cyoda
def test_no_response_holds_the_client_secret(tmp_path):
    root = tmp_path / "demo"
    make_demo(root, store="cyoda")
    secret = json.loads((root / ".arf" / "cyoda" / "client.json").read_text())["client_secret"]
    assert secret
    project = UiProject(root)
    with running(project) as get:  # closes the project, and with it the instance
        cases = as_json(get("/api/cases")[2])
        run = (cases["running"] + cases["completed"])[0]["id"]
        bodies = [get(p)[2] for p in ("/api/project", "/api/cases", f"/api/cases/{run}",
                                      "/api/events?after=0", "/api/events", "/", "/nothing")]
    assert as_json(bodies[1])["completed"] or as_json(bodies[1])["running"]
    assert all(secret.encode() not in body for body in bodies)


@needs_cyoda
def test_the_first_answer_about_the_project_says_its_instance_runs(tmp_path):
    root = tmp_path / "demo"
    make_demo(root, store="cyoda")
    with running(UiProject(root)) as get:
        first = as_json(get("/api/project")[2])
    assert first["instance"] == "running" and first["last_seq"] > 0


def test_a_project_without_a_record_answers(tmp_path):
    root = tmp_path / "empty"
    root.mkdir()
    with running(UiProject(root)) as get:
        assert as_json(get("/api/project")[2])["record"] is False
        assert as_json(get("/api/cases")[2]) == {"running": [], "completed": []}


class Watch:
    """Records what `main` does to the project and the browser."""
    def __init__(self, monkeypatch):
        self.closed, self.opened = [], []
        close = UiProject.close
        monkeypatch.setattr(UiProject, "close", lambda p: (self.closed.append(p), close(p))[1])
        monkeypatch.setattr(server.webbrowser, "open", lambda url: self.opened.append(url))


def test_main_prints_the_address_and_closes_the_project(demo, capsys, monkeypatch):
    root, _ = demo
    watch = Watch(monkeypatch)

    def interrupt(self, *a, **k):
        raise KeyboardInterrupt
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever", interrupt)
    assert server.main(["--project", str(root)]) == 0
    out = capsys.readouterr().out
    assert re.fullmatch(r"Case UI: http://127\.0\.0\.1:\d+/\n", out)
    assert len(watch.closed) == 1
    assert watch.opened == [out.split()[-1]]


def test_main_leaves_the_browser_alone_when_told(demo, monkeypatch):
    root, _ = demo
    watch = Watch(monkeypatch)
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever",
                        lambda self, *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
    assert server.main(["--project", str(root), "--no-open"]) == 0
    assert watch.opened == []


def test_main_closes_the_project_when_serving_fails(demo, monkeypatch):
    root, _ = demo
    watch = Watch(monkeypatch)

    def fail(self, *a, **k):
        raise RuntimeError("serving failed")
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever", fail)
    with pytest.raises(RuntimeError):
        server.main(["--project", str(root), "--no-open"])
    assert len(watch.closed) == 1


def test_main_names_a_port_that_is_taken(demo, capsys, monkeypatch):
    root, _ = demo
    watch = Watch(monkeypatch)
    with socket.socket() as taken:
        taken.bind(("127.0.0.1", 0))
        taken.listen()
        port = taken.getsockname()[1]
        assert server.main(["--project", str(root), "--port", str(port), "--no-open"]) == 2
    captured = capsys.readouterr()
    assert str(port) in captured.err and captured.err.count("\n") == 1
    assert captured.out == "" and len(watch.closed) == 1 and watch.opened == []


@pytest.mark.parametrize("port", ["70000", "-1", "65536"])
def test_main_names_a_port_that_is_no_port(demo, capsys, monkeypatch, port):
    root, _ = demo
    watch = Watch(monkeypatch)
    assert server.main(["--project", str(root), "--port", port, "--no-open"]) == 2
    captured = capsys.readouterr()
    assert port in captured.err and "65535" in captured.err and captured.err.count("\n") == 1
    assert captured.out == "" and watch.opened == []


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_a_signal_to_end_closes_the_project(demo, monkeypatch, sig):
    root, _ = demo
    watch = Watch(monkeypatch)
    before = signal.getsignal(sig)

    def signalled(self, *a, **k):
        signal.getsignal(sig)(sig, None)  # what the signal's arrival runs
        raise AssertionError("the signal did not end the serving")
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever", signalled)
    assert server.main(["--project", str(root), "--no-open"]) == 0
    assert len(watch.closed) == 1
    assert signal.getsignal(sig) is before


@pytest.mark.parametrize("sig", [signal.SIGTERM, signal.SIGHUP])
def test_the_command_exits_cleanly_on_a_signal_to_end(demo, sig):
    root, _ = demo
    command = [sys.executable, "-c", "import sys; from arf.ui.server import main; sys.exit(main())",
               "--project", str(root), "--no-open"]
    process = subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        url = process.stdout.readline().split()[-1]
        port = int(url.rstrip("/").rsplit(":", 1)[1])
        conn = http.client.HTTPConnection("127.0.0.1", port, timeout=10)
        conn.request("GET", "/api/cases")
        response = conn.getresponse()
        assert response.status == 200 and response.read()
        conn.close()
        process.send_signal(sig)
        out, err = process.communicate(timeout=20)
    finally:
        process.kill()
        process.wait()
    assert process.returncode == 0 and err == ""


class Served:
    """Keeps the server `main` makes, so a test can look at its lock."""
    def __init__(self, monkeypatch):
        self.httpd = None
        serve = server.serve

        def keeping(*args, **kwargs):
            self.httpd = serve(*args, **kwargs)
            return self.httpd
        monkeypatch.setattr(server, "serve", keeping)


def test_main_closes_the_project_under_the_servers_lock(demo, monkeypatch):
    root, _ = demo
    served = Served(monkeypatch)
    held = []
    monkeypatch.setattr(UiProject, "close", lambda p: held.append(served.httpd.lock.locked()))
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever",
                        lambda self, *a, **k: (_ for _ in ()).throw(KeyboardInterrupt))
    assert server.main(["--project", str(root), "--no-open"]) == 0
    assert held == [True]


def test_main_closes_the_project_anyway_when_the_lock_is_not_freed(demo, monkeypatch):
    root, _ = demo
    served = Served(monkeypatch)
    watch = Watch(monkeypatch)
    monkeypatch.setattr(server, "CLOSE_WAIT_S", 0.05)

    def interrupt(self, *a, **k):
        self.lock.acquire()  # a request is using the project and does not finish
        raise KeyboardInterrupt
    monkeypatch.setattr(server.ThreadingHTTPServer, "serve_forever", interrupt)
    assert server.main(["--project", str(root), "--no-open"]) == 0
    assert len(watch.closed) == 1 and served.httpd.lock.locked()


def test_events_name_their_runs_and_take_skip_hidden(ui):
    status, _, body = ui("/api/events?skip_hidden=1")
    assert status == 200 and isinstance(as_json(body)["runs"], dict)
    assert ui("/api/events?skip_hidden=0")[0] == 200
    status, _, body = ui("/api/events?skip_hidden=maybe")
    assert status == 400 and "skip_hidden" in as_json(body)["error"]
    assert ui("/api/events?skip_hidden=2")[0] == 400


def test_statistics_take_hidden(ui):
    for path in ("/api/statistics", "/api/statistics?hidden=1", "/api/statistics?hidden=0"):
        status, _, body = ui(path)
        assert status == 200
        assert set(as_json(body)) == {"packs", "total", "roles", "hidden"}
    status, _, body = ui("/api/statistics?hidden=2")
    assert status == 400 and "hidden" in as_json(body)["error"]


def test_instance_answers_the_project_and_its_packs(ui):
    status, _, body = ui("/api/instance")
    assert status == 200
    answer = as_json(body)
    assert set(answer) == {"project", "packs"} and answer["packs"]
    assert ui("/api/instance", method="POST")[0] == 405
