"""Runs, attempts and the worker's tools."""
import hashlib

import pytest

from arf.ledger import FileLedger, GuardError
from arf.registry import PackRegistry
from arf.service import SERVICE, LedgerService

from helpers import (CA1, COORD, OWNER, R1, W1, W2, checkrun_unmet, claimed, decided, frozen_run,
                     state, submitted)


def test_start_run_records_pack_and_mode(svc):
    out = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start the run"),
                        budget={"tokens": 10})
    assert out["checker_frozen"] is False
    run = svc.ledger.get("Run", out["run_id"])
    pack = svc.pack("toy-pack")
    assert (run["pack"], run["tier"], run["mode"]) == ("toy-pack", "smoke", "checkpoint")
    assert run["pack_hash"] == pack.tree_hash()
    assert run["fixture_rev"] == pack.fixture_rev()
    assert run["required_reviews"] == 0
    assert run["budget"] == {"tokens": 10}
    assert run["scoring_target_id"] == out["target_id"]
    target = svc.ledger.get("Target", out["target_id"])
    assert (target["pack"], target["version"], target["role"]) == ("toy-pack", 1, "scoring")
    assert target["statement"] == pack.statement


def test_review_tier_sets_required_reviews(svc):
    out = svc.start_run(OWNER, "toy-pack", "review", "autonomous", decided("start the run"))
    assert svc.ledger.get("Run", out["run_id"])["required_reviews"] == 2


@pytest.mark.parametrize("actor", [COORD, W1, R1, CA1, SERVICE], ids=lambda a: a.role)
def test_start_run_only_by_owner(svc, actor):
    with pytest.raises(GuardError):
        svc.start_run(actor, "toy-pack", "smoke", "autonomous", decided("start the run"))
    assert svc.ledger.export() == []


def test_start_run_refuses_unknown_pack_tier_and_mode(svc):
    for args in (("no-such-pack", "smoke", "autonomous"), ("toy-pack", "huge", "autonomous"),
                 ("toy-pack", "smoke", "reckless"), ("../toy-pack", "smoke", "autonomous")):
        with pytest.raises(GuardError):
            svc.start_run(OWNER, *args, decided("start the run"))
    assert svc.ledger.export() == []


def test_a_mistyped_pack_name_is_told_the_packs_there(tmp_path, packs_root):
    def service(sources):
        return LedgerService(FileLedger(tmp_path / "ledger"),
                             PackRegistry(tmp_path / "data", sources=sources),
                             project_dir=sources.parent)
    (packs_root / "notes").mkdir()  # a directory with no pack.toml is not a pack
    with pytest.raises(GuardError) as refused:
        service(packs_root).start_run(OWNER, "toy", "smoke", "autonomous", decided())
    assert str(refused.value) == ("no pack named 'toy' under packs/; the packs there are: "
                                  "toy-pack")
    empty = tmp_path / "other" / "packs"
    empty.mkdir(parents=True)
    with pytest.raises(GuardError) as refused:
        service(empty).start_run(OWNER, "toy", "smoke", "autonomous", decided())
    assert str(refused.value) == "no pack named 'toy' under packs/, which holds none"


def test_start_run_reuses_frozen_target(svc):
    first = frozen_run(svc)
    second = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    assert second["target_id"] == first["target_id"]
    assert second["checker_frozen"] is True
    assert second["run_id"] != first["run_id"]


def test_set_mode_logged_and_lock_respected(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "hands_on", decided("start the run"))["run_id"]
    svc.set_mode(OWNER, run, "autonomous", decided("change the mode"))
    stored = svc.ledger.get("Run", run)
    assert stored["mode"] == "autonomous"
    assert [h["mode"] for h in stored["mode_history"]] == ["hands_on", "autonomous"]
    with pytest.raises(GuardError):
        svc.set_mode(COORD, run, "hands_on", decided("change the mode"))

    locked = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"),
                           mode_locked=True)["run_id"]
    with pytest.raises(GuardError, match="locked"):
        svc.set_mode(OWNER, locked, "hands_on", decided("change the mode"))
    assert svc.ledger.get("Run", locked)["mode"] == "autonomous"


def test_open_attempt_unknown_instance_refused(svc):
    run = frozen_run(svc)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="instance"):
        svc.open_attempt(COORD, run["run_id"], "i9", "route", "brief")
    with pytest.raises(GuardError, match="instance"):  # an instance of another tier
        svc.open_attempt(COORD, run["run_id"], "r1", "route", "brief")
    assert svc.ledger.export() == before


def test_my_brief_returns_the_work(svc):
    run = frozen_run(svc)
    attempt = svc.open_attempt(COORD, run["run_id"], "i1", "direct", "Try small numbers.")
    brief = svc.my_brief(W1, attempt)
    assert brief == {"attempt_id": attempt, "instance": "i1", "params": {"beat": 10, "floor": 3},
                     "starting": None, "route": "direct", "brief": "Try small numbers.",
                     "claim": "", "revision": 1, "timebox_minutes": None,
                     "expires_at": None}
    assert svc.my_brief(W1, attempt) == brief  # asking again changes nothing


def test_first_worker_claims_second_refused(svc):
    run = frozen_run(svc)
    attempt = svc.open_attempt(COORD, run["run_id"], "i1", "direct", "brief")
    svc.my_brief(W1, attempt)
    with pytest.raises(GuardError, match="claimed"):
        svc.my_brief(W2, attempt)
    assert svc.ledger.get("Attempt", attempt)["claimed_by"] == "worker-1"
    assert svc.my_brief(W1, attempt)["attempt_id"] == attempt


def test_assign_revision_lets_a_new_agent_claim(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    with pytest.raises(GuardError):
        svc.assign_revision(W2, attempt)
    svc.assign_revision(COORD, attempt)
    svc.my_brief(W2, attempt)
    out = svc.submit_candidate(W2, attempt, b"7", "claim", "cat candidate")
    # worker-1 authored revision 1, so worker-2's submission is a revision of its own.
    assert out["revision"] == 2
    assert svc.ledger.get("Attempt", attempt, 1)["author"] == "worker-1"
    assert svc.ledger.get("Attempt", attempt, 2)["author"] == "worker-2"


def test_worker_cannot_touch_unclaimed_attempt(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run, worker=W1)
    unclaimed = svc.open_attempt(COORD, run["run_id"], "i1", "other", "brief")
    before = svc.ledger.export()
    for target in (attempt, unclaimed):
        with pytest.raises(GuardError):
            svc.submit_candidate(W2, target, b"7", "claim", "cat candidate")
        with pytest.raises(GuardError):
            svc.close_route(W2, target, "stuck")
    assert svc.ledger.export() == before


def test_submit_candidate_is_one_call(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    before = len(svc.ledger.export())
    out = svc.submit_candidate(W1, attempt, b"7", "seven beats ten", "cat candidate", "notes")
    assert out == {"revision": 1, "sha256": hashlib.sha256(b"7").hexdigest()}
    stored = svc.ledger.get("Attempt", attempt)
    assert (stored["state"], stored["claim"], stored["notes"]) == ("candidate", "seven beats ten",
                                                                   "notes")
    (artifact,) = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate")
    assert artifact["sha256"] == out["sha256"] and artifact["replay_command"] == "cat candidate"
    gained = [(e["op"], e["kind"]) for e in svc.ledger.export()[before:]]
    assert gained == [("update", "Attempt"), ("create", "Artifact"), ("transition", "Attempt")]


def test_submit_without_replay_command_changes_nothing(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="replay"):
        svc.submit_candidate(W1, attempt, b"7", "claim", "")
    assert svc.ledger.export() == before


@pytest.mark.parametrize("data", [b"", b"\xff\xfe", b"7\r\n"])
def test_empty_and_binary_candidate_stored_exactly(svc, data):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    out = svc.submit_candidate(W1, attempt, data, "claim", "cat candidate")
    assert svc.ledger.get_artifact(out["sha256"]) == data
    assert out["sha256"] == hashlib.sha256(data).hexdigest()


def test_resubmit_creates_revision_two(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    with pytest.raises(GuardError):  # not open: nothing to resubmit to
        svc.submit_candidate(W1, attempt, b"7", "claim", "cat candidate")
    checkrun_unmet(svc, attempt)  # the service reopens the attempt after a failed check
    out = svc.submit_candidate(W1, attempt, b"7", "second try", "cat candidate")
    assert out["revision"] == 2
    assert svc.ledger.get("Attempt", attempt, 1)["claim"] == "the integer in the file"
    assert svc.ledger.get("Attempt", attempt, 2)["claim"] == "second try"
    assert state(svc, attempt) == "candidate"


def test_long_fields_stored_in_full(svc):
    run = frozen_run(svc)
    long_claim = "c" * 200_000
    long_brief = "b" * 200_000
    attempt = svc.open_attempt(COORD, run["run_id"], "i1", "direct", long_brief)
    assert svc.my_brief(W1, attempt)["brief"] == long_brief
    svc.submit_candidate(W1, attempt, b"7", long_claim, "cat candidate", notes=long_claim)
    assert svc.ledger.get("Attempt", attempt)["claim"] == long_claim
    (row,) = svc.query(COORD, "Attempt", ["claim", "notes"], {"id": attempt})
    assert row["claim"] == long_claim and row["notes"] == long_claim


def test_close_route_records_the_blocker(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    assert svc.close_route(W1, attempt, "the search space is empty", b"proof bytes") == "closed"
    (artifact,) = svc.ledger.query("Artifact", attempt_id=attempt, kind="blocker")
    assert svc.ledger.get_artifact(artifact["sha256"]) == b"proof bytes"
    assert svc.ledger.get("Attempt", attempt)["state"] == "closed"


def test_coordinator_closes_with_evidence(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    with pytest.raises(GuardError):
        svc.close_attempt(COORD, attempt, "known", {})
    with pytest.raises(GuardError):
        svc.close_attempt(COORD, attempt, "verified", {})
    assert svc.close_attempt(COORD, attempt, "known", {"source_ref": "doi:10/x"}) == "known"


def test_query_returns_only_requested_fields(svc):
    run = frozen_run(svc)
    a1 = submitted(svc, run)
    a2 = claimed(svc, run, worker=W2)
    rows = svc.query(COORD, "Attempt", ["state", "route"], {"run_id": run["run_id"]})
    assert rows == [{"id": a1, "state": "candidate", "route": "direct"},
                    {"id": a2, "state": "open", "route": "direct"}]
    assert svc.query(COORD, "Attempt", [], {"state": "open"}) == [{"id": a2}]
    # A record's own field named `kind`, `fields` or `actor` filters like any other.
    svc.submit_candidate(W2, a2, b"7", "the integer", "cat candidate")
    kinds = svc.query(COORD, "Artifact", ["kind"], {"attempt_id": a2, "kind": "candidate"})
    assert [row["kind"] for row in kinds] == ["candidate"]
    assert svc.query(COORD, "Artifact", ["kind"], {"attempt_id": a2, "kind": "blocker"}) == []
    with pytest.raises(GuardError, match="filters"):
        svc.query(COORD, "Attempt", [], ["state"])
    with pytest.raises(GuardError):
        svc.query(COORD, "Secrets", ["x"])
    with pytest.raises(GuardError):
        svc.query(W1, "Attempt", ["state"])


def test_run_state_lists_attempts(svc):
    run = frozen_run(svc)
    a1 = submitted(svc, run)
    view = svc.run_state(COORD, run["run_id"])
    assert view["run"] == run["run_id"] and view["mode"] == "autonomous"
    assert view["budget"] is None
    assert view["attempts"] == [{"id": a1, "instance": "i1", "route": "direct",
                                 "state": "candidate", "revision": 1}]
    assert view["targets"][0]["id"] == run["target_id"]
    assert view["targets"][0]["checker_frozen"] is True
    assert view["best"] == {}


def test_usage_totals_by_role(svc):
    run = frozen_run(svc)["run_id"]
    svc.record_usage(run, "worker-1", "worker", {"input": 100, "output": 20}, 3.5)
    svc.record_usage(run, "worker-2", "worker", {"input": 50, "cache_read": 7}, 1.5,
                     attempt_id=None)
    svc.record_usage(run, "main-session", "coordinator", {"output": 9}, 10.0)
    assert svc.usage(COORD, run) == {
        "tokens": {"worker": {"input": 150, "output": 20, "cache_read": 7},
                   "coordinator": {"output": 9}},
        "wall_clock_s": {"worker": 5.0, "coordinator": 10.0}}
    assert svc.usage(OWNER, run) == svc.usage(COORD, run)
    with pytest.raises(GuardError):
        svc.usage(W1, run)


def test_message_logged_with_hash(svc):
    run = frozen_run(svc)["run_id"]
    content = "Please try a bolder route. ☃".encode("utf-8")
    message_id = svc.log_message(run, "owner", "main-session", content)
    message = svc.ledger.get("Message", message_id)
    assert message["content_sha256"] == hashlib.sha256(content).hexdigest()
    assert (message["sender"], message["recipient"]) == ("owner", "main-session")
    assert svc.ledger.get_artifact(message["content_sha256"]) == content


def test_brief_is_logged_as_a_message(svc):
    run = frozen_run(svc)
    attempt = svc.open_attempt(COORD, run["run_id"], "i1", "direct", "Try small numbers.")
    (message,) = svc.ledger.query("Message", recipient=attempt)
    assert svc.ledger.get_artifact(message["content_sha256"]) == b"Try small numbers."
    assert message["sender"] == "main-session"
