"""Hiding an ended run from the case UI's views, and showing it again."""
import pytest

from arf.ledger import GuardError
from arf.ledger.eventstore import verify_chain

from helpers import COORD, OWNER, decided, end, frozen_run, toy_run


def ended_run(svc):
    """A run with a frozen checker, ended with no attempt."""
    run_id = frozen_run(svc)["run_id"]
    end(svc, run_id)
    return run_id


def test_hiding_an_ended_run_sets_the_field_and_records_the_decision(svc):
    run_id = ended_run(svc)
    events = len(svc.ledger.export())
    out = svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    assert out["run_id"] == run_id and out["hidden"] is True
    assert svc.ledger.get("Run", run_id)["hidden"] is True
    record = svc.ledger.get("Decision", out["decision_id"])
    assert (record["action"], record["subject"], record["run_id"]) == ("hide_run", run_id, run_id)
    new = svc.ledger.export()[events:]
    assert [(e["op"], e["kind"]) for e in new] == [("update", "Run"), ("create", "Decision")]
    assert new[0]["data"] == {"hidden": True}


def test_showing_a_hidden_run_again(svc):
    run_id = ended_run(svc)
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    out = svc.set_hidden(OWNER, run_id, False, decided("show the run"))
    assert out["hidden"] is False
    assert svc.ledger.get("Run", run_id)["hidden"] is False
    assert svc.ledger.get("Decision", out["decision_id"])["action"] == "show_run"


def test_an_open_run_is_not_hidden(svc):
    run_id = frozen_run(svc)["run_id"]
    with pytest.raises(GuardError, match="end the run first"):
        svc.set_hidden(OWNER, run_id, True, decided("hide the run"))


def test_hiding_twice_is_refused_and_records_nothing(svc):
    run_id = ended_run(svc)
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    events = len(svc.ledger.export())
    with pytest.raises(GuardError, match="already hidden"):
        svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    assert len(svc.ledger.export()) == events


def test_showing_a_run_that_is_not_hidden_is_refused(svc):
    run_id = ended_run(svc)
    assert "hidden" not in svc.ledger.get("Run", run_id)
    with pytest.raises(GuardError, match="is not hidden"):
        svc.set_hidden(OWNER, run_id, False, decided("show the run"))
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    svc.set_hidden(OWNER, run_id, False, decided("show the run"))
    with pytest.raises(GuardError, match="is not hidden"):
        svc.set_hidden(OWNER, run_id, False, decided("show the run"))


def test_hiding_needs_the_owner_and_a_decision(svc):
    run_id = ended_run(svc)
    with pytest.raises(GuardError):
        svc.set_hidden(COORD, run_id, True, decided("hide the run"))
    with pytest.raises(GuardError):
        svc.set_hidden(OWNER, run_id, True, {})
    assert "hidden" not in svc.ledger.get("Run", run_id)


def test_an_unknown_run_is_refused(svc):
    with pytest.raises(GuardError, match="no-such-run"):
        svc.set_hidden(OWNER, "no-such-run", True, decided("hide the run"))


def test_hidden_must_be_true_or_false(svc):
    run_id = ended_run(svc)
    with pytest.raises(GuardError):
        svc.set_hidden(OWNER, run_id, "yes", decided("hide the run"))


def test_the_chain_still_verifies_and_the_run_keeps_its_state(svc):
    run_id = toy_run(svc)  # ended with a final score
    before = svc.ledger.get("Run", run_id)
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    verify_chain(svc.ledger.export())
    after = svc.ledger.get("Run", run_id)
    assert after["state"] == "ended"
    assert after["final_score"] == before["final_score"]
