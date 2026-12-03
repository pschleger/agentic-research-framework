"""(UI) Reading the record: events from either store, replayed read-only into
a ledger that keeps the sound part of a damaged log."""
import copy
import hashlib
import json

import pytest

from arf.cyoda.client import CyodaClient, CyodaError
from arf.cyoda.ledger import CyodaLedger
from arf.ledger.eventstore import event_hash
from arf.service import LedgerService
from arf.ui.record import Record, cyoda_events, file_events
from helpers import needs_cyoda, toy_run


def exported(svc):
    toy_run(svc)
    return svc.ledger.export()


def test_a_sound_log_replays_to_the_ledgers_state(svc):
    events = exported(svc)
    rec = Record.from_events(events)
    assert rec.problem is None and rec.last_seq == len(events)
    assert rec.events == events
    assert rec.ledger.query("Attempt") == svc.ledger.query("Attempt")
    assert rec.ledger.query("Run") == svc.ledger.query("Run")


def test_an_empty_log_is_a_sound_empty_record():
    rec = Record.from_events([])
    assert rec.problem is None and rec.last_seq == 0 and rec.ledger.query("Run") == []


def test_a_gap_stops_the_record_and_keeps_what_came_before(svc):
    events = exported(svc)
    rec = Record.from_events(events[:5] + events[6:])
    assert rec.last_seq == 5 and "6" in rec.problem and rec.ledger.query("Run")


def test_a_repeated_event_stops_the_record(svc):
    events = exported(svc)
    rec = Record.from_events(events[:5] + [events[4]] + events[5:])
    assert rec.last_seq == 5 and "6" in rec.problem


def test_an_altered_event_stops_the_record_at_it(svc):
    events = copy.deepcopy(exported(svc))
    events[7]["actor"]["id"] = "someone-else"
    rec = Record.from_events(events)
    assert rec.last_seq == 7 and "8" in rec.problem and rec.ledger.query("Run")


def test_an_event_the_ledger_refuses_stops_the_record_at_it(svc):
    events = copy.deepcopy(exported(svc))
    # Event 5, well chained and in sequence, but an operation the ledger does not know.
    bad = {**events[4], "op": "vanish", "prev": event_hash(events[3])}
    events[4:] = [bad]
    rec = Record.from_events(events)
    assert rec.last_seq == 4 and "5" in rec.problem and "vanish" in rec.problem


def test_a_created_record_whose_id_has_no_number_stops_the_record_at_it(svc):
    events = copy.deepcopy(exported(svc))
    position = next(i for i, e in enumerate(events) if e["op"] == "create" and i > 0)
    bad = {**events[position], "id": "../packs", "prev": event_hash(events[position - 1])}
    events[position:] = [bad]
    rec = Record.from_events(events)
    assert rec.last_seq == position and str(position + 1) in rec.problem


def test_extending_adds_new_events_only(svc):
    events = exported(svc)
    rec = Record.from_events(events[:4])
    assert rec.extended([]) is rec
    more = rec.extended(events[4:])
    assert more.last_seq == len(events) and more.problem is None
    assert rec.last_seq == 4


def test_file_events_ignores_an_unfinished_last_line_and_changes_nothing(tmp_path, svc):
    events = exported(svc)
    n = len(events)
    arf = tmp_path / "arf"
    path = arf / "ledger" / "events.jsonl"
    path.parent.mkdir(parents=True)
    path.write_bytes("".join(json.dumps(e, sort_keys=True) + "\n" for e in events).encode()
                     + b'{"seq": 99, "pre')
    before = path.read_bytes()
    assert [e["seq"] for e in file_events(arf)] == list(range(1, n + 1))
    assert file_events(arf, after=n - 2) == events[-2:]
    assert path.read_bytes() == before and not list(path.parent.glob("*.partial-*"))


def test_file_events_of_a_project_without_a_log_is_empty(tmp_path):
    assert file_events(tmp_path / "arf") == []


@needs_cyoda
def test_cyoda_events_reads_all_and_reads_after_a_seq(new_tenant, registry, tmp_path):
    svc = LedgerService(CyodaLedger(new_tenant(), tmp_path / "artifacts"), registry)
    toy_run(svc)
    client = svc.ledger.client
    n = len(svc.ledger.export())
    assert cyoda_events(client) == svc.ledger.export()
    assert [e["seq"] for e in cyoda_events(client, after=3)] == list(range(4, n + 1))
    assert cyoda_events(client, after=n) == []
    assert Record.from_events(cyoda_events(client)).problem is None


def an_event_entity(event):
    text = json.dumps(event)
    return {"meta": {"id": f"e{event['seq']}"},
            "data": {"seq": event["seq"], "record": text, "chunks": [], "chunk_count": 0,
                     "length": len(text), "sha256": hashlib.sha256(text.encode()).hexdigest()}}


class StubClient:
    """A client whose search is refused and whose list holds `events`."""

    def __init__(self, events, error):
        self.events, self.error = events, error

    def search(self, model, condition, limit=10000):
        raise self.error

    def list(self, model):
        return [an_event_entity(e) for e in self.events]


def refused(code):
    return CyodaError(400, json.dumps({"properties": {"errorCode": code}}))


def test_cyoda_events_lists_and_filters_when_a_search_has_too_many_matches(svc):
    events = exported(svc)
    n = len(events)
    client = StubClient(events, refused("SEARCH_RESULT_LIMIT"))
    assert cyoda_events(client, after=n - 3) == events[-3:]
    assert cyoda_events(client, after=n) == []


def test_cyoda_events_raises_any_other_search_refusal(svc):
    client = StubClient(exported(svc), refused("BAD_REQUEST"))
    with pytest.raises(CyodaError):
        cyoda_events(client, after=3)


def test_a_search_answer_is_split_on_newlines_only():
    text = "a\u0085b c\x0bd\x1ce"
    body = (json.dumps({"data": {"t": text}}, ensure_ascii=False) + "\n"
            + json.dumps({"data": {"t": "x"}}, ensure_ascii=False) + "\n").encode("utf-8")
    client = CyodaClient("http://127.0.0.1:1", "t", "id", "secret")
    client._exchange = lambda *args: body
    assert [e["data"]["t"] for e in client.search("Event", {})] == [text, "x"]
