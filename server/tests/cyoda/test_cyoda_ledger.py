"""(C) The ledger kept in cyoda-go: the event log as Event entities, and one
entity per ledger record kept in step with it. The ledger suites in
tests/ledger also run on this store, through their `ledgers` fixture."""
import json
import logging

import pytest

from arf.cyoda.client import CyodaError
from arf.cyoda.instance import MODELS
from arf.cyoda.ledger import CyodaLedger, LedgerHalted, read_content
from arf.ledger import GuardError
from arf.ledger.eventstore import ChainError
from arf.ledger.interface import KINDS
from arf.service import SERVICE, LedgerService
from helpers import (CA1, COORD, OWNER, W1, cyoda_audit, delete_message, needs_cyoda,
                     toy_run)

pytestmark = needs_cyoda

UNUSUAL = "quotes \" ' \\ newline\n tab\t nul \u0000 é 中文 🎉 lone \ud800"


@pytest.fixture
def client(new_tenant):
    return new_tenant()


def open_ledger(client, tmp_path, **kwargs):
    return CyodaLedger(client, tmp_path / "artifacts", **kwargs)


def populate(led, claim="design of size 40"):
    target = led.create("Target", {"pack": "toy", "version": 1, "role": "scoring",
                                   "statement": "find X", "baseline_rev": "b1"}, OWNER)
    run = led.create("Run", {"scoring_target_id": target, "scoring_target_version": 1,
                             "baseline_rev": "b1", "fixture_rev": "f1", "required_reviews": 0,
                             "pack": "toy", "pack_hash": "p1", "tier": "smoke",
                             "mode": "autonomous"}, OWNER)
    att = led.create("Attempt", {"run_id": run, "target_id": target, "target_version": 1,
                                 "instance": "i1", "route": "r", "claim": claim}, W1)
    return target, run, att


def draft_for(led, target):
    """A checker draft for the target, which the owner can freeze."""
    return led.create("CheckerDraft", {"target_id": target, "sha256": "chk-hash",
                                       "command": ["python3", "{checker}", "{candidate}"]}, CA1)


def snapshot(led):
    return led.export(), {kind: led.query(kind) for kind in KINDS}


def counts(client):
    return {model: len(client.list(model)) for model in MODELS}


def saved(entity):
    """An entity's data and the transaction that last saved it."""
    return entity["data"], entity["meta"]["transactionId"]


def entity_of(client, kind, ledger_id):
    (found,) = [e for e in client.list(kind) if e["data"]["ledger_id"] == ledger_id]
    return found


def event_entity(client, seq):
    (found,) = [e for e in client.list("Event") if e["data"]["seq"] == seq]
    return found


def assert_follows(client, led, kind, ledger_id):
    """The record's entity holds the record, and an Attempt's or Target's
    workflow state is the record's state."""
    entity = entity_of(client, kind, ledger_id)
    record = led.get(kind, ledger_id)
    assert json.loads(read_content(client, entity["data"])) == record
    if kind in ("Attempt", "Target"):
        assert entity["meta"]["state"] == entity["data"]["state"] == record["state"]
    return entity


def made_transitions(client, entity):
    return [e["data"]["transition"] for e in reversed(cyoda_audit(client, entity["meta"]["id"]))
            if e.get("eventType") == "TRANSITION_MAKE"]


def test_state_survives_a_new_ledger_object(registry, client, tmp_path):
    svc = LedgerService(open_ledger(client, tmp_path), registry)
    toy_run(svc)
    again = open_ledger(client, tmp_path)
    for kind in KINDS:
        assert again.query(kind) == svc.ledger.query(kind), kind
    assert again.export() == svc.ledger.export()
    assert again.resynced == 0 and again.behind() == 0


def test_cyoda_entities_follow_the_ledger(registry, client, tmp_path):
    svc = LedgerService(open_ledger(client, tmp_path), registry)
    toy_run(svc)
    led = svc.ledger
    events = led.export()
    for kind in KINDS:
        assert len(client.list(kind)) == len(led.query(kind)), kind
        for record in led.query(kind):
            entity = assert_follows(client, led, kind, record["id"])
            last = [e for e in events if e["id"] == record["id"]
                    or e.get("checker_id") == record["id"]][-1]
            assert entity["data"]["actor"] == last["actor"]
            assert entity["data"]["seq"] == last["seq"]
    for attempt in led.query("Attempt"):
        entity = entity_of(client, "Attempt", attempt["id"])
        moves = [f"to_{e['to']}" for e in events
                 if e["op"] == "transition" and e["id"] == attempt["id"]]
        assert made_transitions(client, entity) == moves
    assert len(client.list("Event")) == len(events)


def test_refused_operation_writes_nothing_to_cyoda(client, tmp_path):
    led = open_ledger(client, tmp_path)
    target, run, att = populate(led)
    before = counts(client), saved(entity_of(client, "Attempt", att))
    with pytest.raises(GuardError):
        led.create("Run", {"scoring_target_id": target, "scoring_target_version": 1,
                           "baseline_rev": "b1", "fixture_rev": "f1", "required_reviews": 0,
                           "pack": "toy", "pack_hash": "p1", "tier": "smoke",
                           "mode": "autonomous"}, W1)
    with pytest.raises(GuardError):
        led.transition(att, "verified", {}, W1)
    assert (counts(client), saved(entity_of(client, "Attempt", att))) == before


def test_resync_repairs_a_projection_that_fell_behind(client, tmp_path, monkeypatch, caplog):
    led = open_ledger(client, tmp_path)
    target, _, _ = populate(led)
    draft = draft_for(led, target)
    update, failed = client.update, []

    def fail_once(*args, **kwargs):
        if not failed:
            failed.append(args)
            raise CyodaError(0, "the instance could not be reached")
        return update(*args, **kwargs)

    monkeypatch.setattr(client, "update", fail_once)
    with caplog.at_level(logging.WARNING, logger="arf.cyoda.ledger"):
        led.freeze_checker(target, draft, OWNER)  # the operation happened
    assert failed and led.get("Target", target)["state"] == "checker_frozen"
    assert led.behind() == 1 and target in caplog.text
    assert entity_of(client, "Target", target)["meta"]["state"] == "proposed"

    again = open_ledger(client, tmp_path)
    assert again.resynced == 1 and again.behind() == 0
    assert_follows(client, again, "Target", target)
    assert again.export() == led.export()
    assert led.resync() == 0 and led.behind() == 0  # nothing is left behind


def test_resync_replays_every_missed_change_in_order(client, tmp_path, monkeypatch):
    led = open_ledger(client, tmp_path)
    _, _, att = populate(led)
    digest = led.put_artifact(b"7")
    led.create("Artifact", {"attempt_id": att, "attempt_revision": 1, "kind": "candidate",
                            "sha256": digest, "replay_command": "cat candidate"}, W1)

    def unreachable(*args, **kwargs):
        raise CyodaError(0, "the instance could not be reached")

    monkeypatch.setattr(client, "update", unreachable)
    led.transition(att, "candidate", {}, W1)
    led.transition(att, "in_review", {}, SERVICE)
    assert led.behind() == 1
    monkeypatch.undo()

    again = open_ledger(client, tmp_path)
    assert again.resynced == 1
    entity = assert_follows(client, again, "Attempt", att)
    assert made_transitions(client, entity) == ["to_candidate", "to_in_review"]


def test_long_and_unusual_text_round_trips(client, tmp_path):
    led = open_ledger(client, tmp_path)
    _, _, att = populate(led, claim="x" * 200_000)
    led.update("Attempt", att, {"notes": UNUSUAL, "claim": "c" * 200_000 + UNUSUAL}, W1)
    again = open_ledger(client, tmp_path)
    assert again.get("Attempt", att)["notes"] == UNUSUAL
    assert again.get("Attempt", att)["claim"] == "c" * 200_000 + UNUSUAL
    assert again.export() == led.export()
    assert_follows(client, again, "Attempt", att)


def test_missing_event_is_reported(client, tmp_path):
    populate(open_ledger(client, tmp_path))
    client.request("DELETE", f"/entity/{event_entity(client, 2)['meta']['id']}")
    with pytest.raises(ChainError, match="event 2 is missing"):
        open_ledger(client, tmp_path)


def test_a_second_event_with_the_same_seq_is_refused(client, tmp_path):
    populate(open_ledger(client, tmp_path))
    with pytest.raises(CyodaError) as refused:
        client.create("Event", event_entity(client, 2)["data"])
    assert refused.value.code == "UNIQUE_VIOLATION"


def test_duplicate_event_is_reported(client, tmp_path, monkeypatch):
    """Cyoda refuses a second seq, but a listing that holds one is still
    reported rather than replayed."""
    populate(open_ledger(client, tmp_path))
    listing = client.list

    def repeated(model):
        found = listing(model)
        return found + [e for e in found if e["data"].get("seq") == 2] if model == "Event" else found

    monkeypatch.setattr(client, "list", repeated)
    with pytest.raises(ChainError, match="event 2 is stored twice"):
        open_ledger(client, tmp_path)


def committed_then_lost(client, monkeypatch):
    """Event creates that commit and then lose their response."""
    create = client.create

    def lost(model, data):
        entity = create(model, data)
        if model == "Event":
            raise CyodaError(0, "timed out")
        return entity

    monkeypatch.setattr(client, "create", lost)


def test_an_event_committed_before_its_response_was_lost_is_written(client, tmp_path,
                                                                     monkeypatch):
    led = open_ledger(client, tmp_path)
    target, _, _ = populate(led)
    committed_then_lost(client, monkeypatch)
    draft = draft_for(led, target)  # found stored: the operation happened
    led.freeze_checker(target, draft, OWNER)
    monkeypatch.undo()
    assert led.get("Target", target)["state"] == "checker_frozen" and led.behind() == 0
    again = open_ledger(client, tmp_path)
    assert snapshot(again) == snapshot(led)
    assert_follows(client, again, "Target", target)


def test_an_event_whose_fate_is_unknown_stops_writes_until_reopened(client, tmp_path,
                                                                     monkeypatch):
    led = open_ledger(client, tmp_path)
    target, run, att = populate(led)
    draft = draft_for(led, target)
    before = snapshot(led)
    committed_then_lost(client, monkeypatch)

    def unreachable(model):
        raise CyodaError(0, "the instance could not be reached")

    monkeypatch.setattr(client, "list", unreachable)
    with pytest.raises(LedgerHalted, match="event 5"):
        led.freeze_checker(target, draft, OWNER)
    monkeypatch.undo()
    for operation in (lambda: led.freeze_checker(target, draft, OWNER),
                      lambda: led.update("Attempt", att, {"notes": "n"}, W1)):
        with pytest.raises(LedgerHalted, match="reopened"):
            operation()
    assert snapshot(led) == before  # reads still work, and nothing moved ahead
    again = open_ledger(client, tmp_path)  # the committed event is part of the log
    assert again.get("Target", target)["state"] == "checker_frozen"
    again.update("Attempt", att, {"notes": "n"}, W1)


def test_a_conflicting_event_stops_writes_until_reopened(client, tmp_path):
    first = open_ledger(client, tmp_path)
    _, _, att = populate(first)
    stale = open_ledger(client, tmp_path)
    first.update("Attempt", att, {"notes": "from the first ledger"}, W1)
    with pytest.raises(LedgerHalted, match="already holds another event 4") as halted:
        stale.update("Attempt", att, {"notes": "from the stale ledger"}, W1)
    assert "may or may not" not in str(halted.value)
    with pytest.raises(LedgerHalted, match="reopened"):
        stale.update("Attempt", att, {"notes": "again"}, W1)
    assert "notes" not in stale.get("Attempt", att)
    assert open_ledger(client, tmp_path).export() == first.export()


def test_damaged_entities_do_not_stop_a_sound_log_opening(client, tmp_path, monkeypatch,
                                                          caplog):
    led = open_ledger(client, tmp_path)
    populate(led)
    client.create("Run", {"kind": "Run", "record": "{}"})  # names no ledger record
    listing = client.list

    def no_attempts(model):
        if model == "Attempt":
            raise CyodaError(500, "the listing failed")
        found = listing(model)
        if model == "Run":  # entities no schema would admit, as a listing might hold them
            stray = found[0]
            found += [{**stray, "data": {**stray["data"], "ledger_id": ["run-000002"]}},
                      {**stray, "data": {**stray["data"], "seq": "late"}}]
        return found

    monkeypatch.setattr(client, "list", no_attempts)
    with caplog.at_level(logging.WARNING, logger="arf.cyoda.ledger"):
        again = open_ledger(client, tmp_path)
    assert snapshot(again) == snapshot(led)
    assert again.behind() == 1  # the attempt, whose entity could not be read
    assert "ledger_id" in caplog.text and "Attempt" in caplog.text
    monkeypatch.undo()
    assert again.resync() == 0 and again.behind() == 0


def test_large_event_is_held_in_chunks(client, tmp_path):
    led = open_ledger(client, tmp_path, chunk_threshold=1000)
    claim = "y" * 5000 + UNUSUAL
    _, _, att = populate(led, claim=claim)
    created = event_entity(client, 3)["data"]
    assert created["record"] == "" and created["chunk_count"] == len(created["chunks"]) > 1
    assert created["length"] == len(json.dumps(led.export()[2], sort_keys=True))
    for message in created["chunks"]:
        assert len(json.dumps(client.get_message(message)["content"])) <= 1000
    small = event_entity(client, 1)["data"]
    assert small["chunks"] == [] and small["chunk_count"] == 0 and small["record"]

    again = open_ledger(client, tmp_path)
    assert again.export() == led.export()
    assert again.get("Attempt", att)["claim"] == claim
    entity = assert_follows(client, again, "Attempt", att)
    assert entity["data"]["chunk_count"] > 1


@pytest.mark.slow
def test_12_mib_claim_round_trips(client, tmp_path):
    led = open_ledger(client, tmp_path)
    claim = "z" * (12 * 1024 * 1024)
    _, _, att = populate(led, claim=claim)
    assert event_entity(client, 3)["data"]["chunk_count"] > 1
    again = open_ledger(client, tmp_path)
    assert again.get("Attempt", att)["claim"] == claim
    assert json.loads(read_content(client, entity_of(client, "Attempt", att)["data"]))[
        "claim"] == claim


def test_missing_chunk_is_reported(client, tmp_path):
    populate(open_ledger(client, tmp_path, chunk_threshold=1000), claim="y" * 5000)
    delete_message(client, event_entity(client, 3)["data"]["chunks"][1])
    with pytest.raises(ChainError, match="chunk"):
        open_ledger(client, tmp_path)


def test_failed_event_write_changes_nothing(client, tmp_path, monkeypatch):
    led = open_ledger(client, tmp_path, chunk_threshold=1000)
    _, _, att = populate(led)
    before = snapshot(led), counts(client)
    create_message, written = client.create_message, []

    def second_chunk_fails(*args):
        if written:
            raise CyodaError(0, "the instance could not be reached")
        written.append(create_message(*args))
        return written[-1]

    monkeypatch.setattr(client, "create_message", second_chunk_fails)
    with pytest.raises(CyodaError):
        led.update("Attempt", att, {"notes": "n" * 5000}, W1)
    assert written  # a chunk was stored, and nothing names it
    monkeypatch.undo()

    create = client.create

    def no_events(model, data):
        if model == "Event":
            raise CyodaError(0, "the instance could not be reached")
        return create(model, data)

    monkeypatch.setattr(client, "create", no_events)
    with pytest.raises(CyodaError):
        led.release_attempt(att, COORD)
    monkeypatch.undo()

    assert (snapshot(led), counts(client)) == before and led.behind() == 0
    led.update("Attempt", att, {"notes": "n" * 5000}, W1)  # the ledger keeps working
    again = open_ledger(client, tmp_path)
    assert snapshot(again) == snapshot(led)
    assert_follows(client, again, "Attempt", att)
