"""(C) Replay parity: a run recorded in cyoda-go, exported, replays through
the file ledger under the same guards to the same state."""
import hashlib
import json

import pytest

from arf.cyoda.ledger import CyodaLedger
from arf.ledger import FileLedger
from arf.ledger.eventstore import ChainError, recorded_at
from arf.ledger.interface import KINDS
from arf.service import LedgerService
from helpers import (COORD, OWNER, W1, Clock, decided, desk_run, desk_says, desk_workspace,
                     install_desk, needs_cyoda, proved, review_run, standing_run, take, toy_run)

pytestmark = needs_cyoda


@pytest.fixture
def svc(new_tenant, registry, tmp_path):
    """The service over a ledger kept in cyoda-go."""
    return LedgerService(CyodaLedger(new_tenant(), tmp_path / "artifacts"), registry)


@pytest.fixture
def svc_desk(new_tenant, registry, packs_root, tmp_path):
    """The service over a ledger kept in cyoda-go, with the desk pack and its workspace."""
    install_desk(packs_root)
    registry.register(packs_root / "desk-pack")
    return LedgerService(CyodaLedger(new_tenant(), tmp_path / "artifacts"), registry,
                         project_dir=packs_root.parent)


def assert_replays_through_the_file_ledger(svc, tmp_path):
    export = svc.ledger.export()
    audit = FileLedger(tmp_path / "audit")
    audit.replay(export)
    for kind in KINDS:
        assert audit.query(kind) == svc.ledger.query(kind), kind
    assert audit.export() == export
    reopened = CyodaLedger(svc.ledger.client, svc.ledger.artifacts_root)  # and from cyoda-go
    for kind in KINDS:
        assert reopened.query(kind) == svc.ledger.query(kind), kind
    assert reopened.export() == export


def test_toy_run_on_cyoda_replays_through_the_file_ledger(svc, tmp_path):
    toy_run(svc)
    assert_replays_through_the_file_ledger(svc, tmp_path)


def test_review_run_on_cyoda_replays_through_the_file_ledger(svc, tmp_path):
    review_run(svc)
    assert_replays_through_the_file_ledger(svc, tmp_path)


def test_hidden_run_on_cyoda_replays_through_the_file_ledger(svc, tmp_path):
    run_id = toy_run(svc)
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    assert_replays_through_the_file_ledger(svc, tmp_path)
    assert svc.ledger.get("Run", run_id)["hidden"] is True


def test_a_removal_event_in_cyoda_replays_through_the_file_ledger(svc, tmp_path):
    toy_run(svc)
    svc.ledger.pack_removed("gone", {"runs": [], "targets": [], "events": 0, "records": {}},
                            decided("remove the pack"), 900, {"t": ["m"]}, OWNER)
    assert_replays_through_the_file_ledger(svc, tmp_path)
    assert svc.ledger.counted("t") == {"m"}


def checked(svc, run, instance, data=b"7"):
    attempt = svc.open_attempt(COORD, run["run_id"], instance, "direct", "Do it.")
    svc.my_brief(W1, attempt)
    svc.submit_candidate(W1, attempt, data, "the integer", "cat candidate")
    return svc.ledger.get("CheckRun", svc.request_check(COORD, attempt)["checkrun_id"])


def test_units_in_cyoda_replay_through_the_file_ledger(svc_desk, tmp_path):
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1", revision={"script": "abc"})
    checked(svc_desk, run, "u-1")
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
    take(svc_desk, run, "u-2")
    assert [u["state"] for u in svc_desk.ledger.query("Unit")] == ["handed_back", "held"]
    assert_replays_through_the_file_ledger(svc_desk, tmp_path)


def test_units_settled_by_beats_in_cyoda_replay_through_the_file_ledger(svc_desk, tmp_path):
    clock = Clock()
    svc_desk.clock = clock
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1", lease={"id": "l-1", "expires_at": recorded_at(clock.now + 100)})
    desk_says(svc_desk, beat=[{"print": {"lease": "not_renewed", "reason": "full"}}])
    clock.now += 300
    svc_desk.beat_due()
    take(svc_desk, run, "u-2")
    desk_says(svc_desk, beat=[{"print": {"lease": "stop", "reason": "closing"}}])
    clock.now += 300
    svc_desk.beat_due()
    assert [(u["state"], u["reason"]) for u in svc_desk.ledger.query("Unit")] == [
        ("lapsed", "full"), ("withdrawn", "closing")]
    assert svc_desk.ledger.get("Run", run["run_id"])["stopped"] == "closing"
    assert_replays_through_the_file_ledger(svc_desk, tmp_path)


def test_a_standing_acceptance_and_a_publication_replay_through_the_file_ledger(svc_desk,
                                                                               tmp_path):
    run = standing_run(svc_desk)
    first, checked = proved(svc_desk, run, "u-1",
                            publish=[{"print": {"reference": None, "detail": "not yet"}}])
    assert checked["state"] == "accepted" and checked["publication"]["reference"] is None
    desk_says(svc_desk, publish=[{"print": {"reference": "https://example.invalid/pr/1",
                                            "detail": "opened"}}])
    svc_desk.publish_again(COORD, first)
    proved(svc_desk, run, "u-2", publish=[{"print": {
        "reference": None, "detail": "done elsewhere", "settled": "proved_elsewhere"}}])
    assert [u["state"] for u in svc_desk.ledger.query("Unit")] == ["published", "withdrawn"]
    assert svc_desk.ledger.get("Attempt", first)["publication"]["reference"] == \
        "https://example.invalid/pr/1"
    assert svc_desk.ledger.get("Decision", run["decision_id"])["standing_acceptance"] is True
    assert_replays_through_the_file_ledger(svc_desk, tmp_path)


def test_a_precondition_and_a_workspace_revision_replay_through_the_file_ledger(svc_desk,
                                                                                tmp_path):
    run = desk_run(svc_desk)
    assert svc_desk.ledger.get("Run", run["run_id"])["precondition"]["ok"] is True
    seen = checked(svc_desk, run, "p1")
    (desk_workspace(svc_desk) / "REVISION").unlink()
    unseen = checked(svc_desk, run, "p1", b"6")
    assert (seen["workspace_rev"], unseen["workspace_rev"]) == ("r-1", None)
    assert_replays_through_the_file_ledger(svc_desk, tmp_path)


def test_tampered_cyoda_export_fails_replay(svc, tmp_path):
    toy_run(svc)
    export = svc.ledger.export()
    without_checkruns = [e for e in export if e.get("kind") != "CheckRun"]
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit-1").replay(without_checkruns)
    edited = json.loads(json.dumps(export))
    edited[0]["data"]["statement"] = "an easier target"
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit-2").replay(edited)

    # The same edit made in cyoda-go, with the entity's own hash and length
    # made to match, is found when the ledger is opened.
    client = svc.ledger.client
    (first,) = [e for e in client.list("Event") if e["data"]["seq"] == 1]
    text = json.dumps(edited[0], sort_keys=True)
    client.update(first["meta"]["id"], {**first["data"], "record": text, "length": len(text),
                                        "sha256": hashlib.sha256(text.encode()).hexdigest()})
    with pytest.raises(ChainError):
        CyodaLedger(client, svc.ledger.artifacts_root)
