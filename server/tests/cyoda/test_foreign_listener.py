"""(C) Cyoda's process gone and its port held by another program: the ledger
sends that program nothing and takes no more writes."""
import http.server
import os
import signal
import threading
import time

import pytest

from arf.cyoda.client import CyodaUnavailable
from arf.cyoda.ledger import CyodaLedger, LedgerHalted
from helpers import OWNER, needs_cyoda
from test_instance import fresh_instance, kill_recorded

pytestmark = needs_cyoda

TARGET = {"pack": "toy", "version": 1, "role": "scoring", "statement": "find X",
          "baseline_rev": "b1"}


class Listener:
    """An HTTP server on `port` that answers every request 401, as a program
    after the client's credentials would, and keeps the headers it is sent."""

    def __init__(self, port: int) -> None:
        self.headers: list[dict[str, str]] = []
        listener = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def answer(self) -> None:
                listener.headers.append(dict(self.headers))
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.send_response(401)
                self.send_header("Content-Length", "0")
                self.end_headers()

            do_GET = do_POST = do_PUT = do_DELETE = answer

            def log_message(self, *args) -> None:
                pass

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", port), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    def close(self) -> None:
        self.server.shutdown()
        self.server.server_close()


def kill(instance) -> None:
    """End the instance's process behind its back, as a program outside the
    server could."""
    process = instance._process
    os.kill(process.pid, signal.SIGKILL)
    process.wait(timeout=30)


def bind(port: int) -> Listener:
    deadline = time.monotonic() + 30
    while True:
        try:
            return Listener(port)
        except OSError:
            assert time.monotonic() < deadline, f"port {port} did not come free"
            time.sleep(0.05)


def test_a_foreign_listener_gets_no_credentials_and_the_ledger_halts(tmp_path):
    instance = fresh_instance(tmp_path)
    listener = None
    try:
        instance.provision()
        ledger = CyodaLedger(instance.client(), tmp_path / "artifacts")
        first = ledger.create("Target", TARGET, OWNER)  # the client holds a token
        kill(instance)
        listener = bind(instance.http_port)

        with pytest.raises(LedgerHalted, match="is not running") as halted:
            ledger.create("Target", TARGET, OWNER)
        assert "arf reopen" in str(halted.value)
        assert ledger.halted == str(halted.value)
        assert [h.get("Authorization") for h in listener.headers] == []
        assert [t["id"] for t in ledger.query("Target")] == [first]
        with pytest.raises(LedgerHalted):  # and it stays halted
            ledger.create("Target", TARGET, OWNER)
        assert listener.headers == []

        # Opened again once the port is free, the ledger is as it was and writes.
        listener.close()
        listener = None
        instance.start()
        reopened = CyodaLedger(instance.client(), tmp_path / "artifacts")
        assert [t["id"] for t in reopened.query("Target")] == [first]
        reopened.create("Target", TARGET, OWNER)
        assert len(reopened.query("Target")) == 2
    finally:
        if listener is not None:
            listener.close()
        instance.stop()
        kill_recorded(instance)


def test_credentials_are_not_sent_to_renew_a_token_unless_cyoda_holds_its_port(tmp_path,
                                                                               monkeypatch):
    """The client secret goes out only in a token request, and only after the
    instance has confirmed that its own process holds the listening port."""
    instance = fresh_instance(tmp_path)
    try:
        instance.provision()
        client = instance.client()
        client.list("Checker")
        monkeypatch.setattr(instance, "_owns_ports", lambda pid: False)
        client._expires_at = 0.0  # the token has run out: the next call renews it
        sent = []
        monkeypatch.setattr(client, "_renew", lambda: sent.append("credentials"))
        with pytest.raises(CyodaUnavailable, match="does not hold"):
            client.list("Checker")
        assert sent == []
    finally:
        instance.stop()
        kill_recorded(instance)
