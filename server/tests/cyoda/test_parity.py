"""(C) Replay parity: a run recorded in cyoda-go, exported, replays through
the file ledger under the same guards to the same state."""
import hashlib
import json

import pytest

from arf.cyoda.ledger import CyodaLedger
from arf.ledger import FileLedger
from arf.ledger.eventstore import ChainError
from arf.ledger.interface import KINDS
from arf.service import LedgerService
from helpers import OWNER, decided, needs_cyoda, review_run, toy_run

pytestmark = needs_cyoda


@pytest.fixture
def svc(new_tenant, registry, tmp_path):
    """The service over a ledger kept in cyoda-go."""
    return LedgerService(CyodaLedger(new_tenant(), tmp_path / "artifacts"), registry)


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
