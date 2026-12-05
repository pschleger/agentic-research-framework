"""The client the Cyoda ledger uses, against a stand-in for cyoda-go's
answers: no instance runs."""
import json
import threading
import time

from arf.cyoda.client import CyodaClient


def test_token_is_renewed_once_for_concurrent_callers(monkeypatch):
    """Threads that find no token wait for one renewal instead of each
    making their own."""
    client = CyodaClient("http://127.0.0.1:1/api", "arf", "id", "secret")
    renewals = []
    gate = threading.Barrier(8)

    def renew():
        renewals.append(threading.get_ident())
        time.sleep(0.2)
        client._token, client._expires_at = f"token-{len(renewals)}", time.monotonic() + 3600

    monkeypatch.setattr(client, "_renew", renew)

    def call():
        gate.wait()
        return client._bearer()

    threads = [threading.Thread(target=lambda: tokens.append(call())) for _ in range(8)]
    tokens = []
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert len(renewals) == 1 and tokens == ["token-1"] * 8


def test_a_search_answer_is_split_on_newlines_only():
    text = "a\u0085b c\x0bd\x1ce"
    body = (json.dumps({"data": {"t": text}}, ensure_ascii=False) + "\n"
            + json.dumps({"data": {"t": "x"}}, ensure_ascii=False) + "\n").encode("utf-8")
    client = CyodaClient("http://127.0.0.1:1", "t", "id", "secret")
    client._exchange = lambda *args: body
    assert [e["data"]["t"] for e in client.search("Event", {})] == [text, "x"]
