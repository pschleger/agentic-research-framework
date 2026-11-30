"""Conformance, service layer: each acceptance rule holds against a caller that
tries to break it. Every case asserts the refusal and that the ledger gained
no state from it."""
import hashlib
import inspect

import pytest

from arf.ledger import Actor, ChainError, FileLedger, GuardError
from arf.ledger.interface import ROLES
from arf.service import ENTITLED, SERVICE, LedgerService

from helpers import (CA1, CA2, COORD, EVEN_CHECKER, OWNER, R1, R2, TOY_COMMAND, W1, W2, claimed,
                     decided, even_drafts, frozen_checker_file, frozen_run, open_branch, state,
                     submitted, toy_checker)

# The design's tool table: which roles each tool is for.
TOOL_TABLE = {
    "run_state": {"coordinator"}, "query": {"coordinator", "referee"},
    "open_attempt": {"coordinator"}, "open_branch_target": {"coordinator"},
    "assign_review": {"coordinator"}, "close_attempt": {"coordinator"},
    "request_check": {"coordinator"}, "usage": {"coordinator", "human_owner"},
    "assign_revision": {"coordinator"}, "compare_checkers": {"coordinator"},
    "my_brief": {"worker"}, "submit_candidate": {"worker"}, "self_check": {"worker"},
    "close_route": {"worker"},
    "my_assignment": {"referee"}, "submit_review": {"referee"}, "file_defect": {"referee"},
    "target_spec": {"checker_author"}, "submit_checker": {"checker_author"},
    "start_run": {"human_owner"}, "freeze_checker": {"human_owner"},
    "accept_result": {"human_owner"}, "approve_branch": {"human_owner"},
    "set_mode": {"human_owner"}, "end_run": {"human_owner"},
    "open_output": {"coordinator", "human_owner", "worker", "referee"},
    "export": {"coordinator"}, "report": {"coordinator"},
}


def test_tool_table_matches_the_service():
    assert {name: set(roles) for name, roles in ENTITLED.items()} == TOOL_TABLE
    public = {name for name, member in inspect.getmembers(LedgerService, inspect.isfunction)
              if not name.startswith("_")}
    # Everything else public takes no actor: lookups and the service's own writes.
    assert public - set(ENTITLED) == {"pack", "log_message", "record_usage",
                                      "counted_messages", "open_runs", "expire_due",
                                      "run_is_open"}


@pytest.fixture
def scene(svc):
    """A run with one attempt in review, one open and claimed, and a branch target."""
    run = frozen_run(svc, tier="review")
    reviewed = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, reviewed, ["assumptions", "arithmetic"])
    held = claimed(svc, run, instance="r1", worker=W2)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    (candidate,) = svc.ledger.query("Artifact", attempt_id=reviewed, kind="candidate")
    return {"svc": svc, "run": run["run_id"], "target": run["target_id"], "reviewed": reviewed,
            "held": held, "branch": branch, "draft": draft["draft_id"],
            "candidate": candidate["sha256"]}


# Plausible arguments for every tool, so a refusal is the role's and nothing else's.
CALLS = {
    "run_state": lambda s: (s["run"],),
    "query": lambda s: ("Attempt", ["state"]),
    "open_attempt": lambda s: (s["run"], "r1", "route", "brief"),
    "open_branch_target": lambda s: (s["run"], "statement", "special_case", "why",
                                     "branches/even"),
    "assign_review": lambda s: (s["reviewed"], ["a check"]),
    "close_attempt": lambda s: (s["held"], "known", {"source_ref": "doi"}),
    "request_check": lambda s: (s["reviewed"],),
    "usage": lambda s: (s["run"],),
    "assign_revision": lambda s: (s["held"],),
    "compare_checkers": lambda s: (s["branch"],),
    "my_brief": lambda s: (s["held"],),
    "submit_candidate": lambda s: (s["held"], b"7", "claim", "cat candidate"),
    "self_check": lambda s: (s["held"], b"7"),
    "close_route": lambda s: (s["held"], "blocked"),
    "my_assignment": lambda s: (s["reviewed"],),
    "submit_review": lambda s: (s["reviewed"], "pass"),
    "file_defect": lambda s: (s["reviewed"], "cause", b"7"),
    "target_spec": lambda s: (s["branch"],),
    "submit_checker": lambda s: (s["branch"], b"print(1)", TOY_COMMAND),
    "start_run": lambda s: ("toy-pack", "smoke", "autonomous", decided("start the run")),
    "freeze_checker": lambda s: (s["branch"], s["draft"], decided("freeze the draft")),
    "accept_result": lambda s: (s["reviewed"], decided("accept it")),
    "approve_branch": lambda s: (s["branch"], decided("approve the branch")),
    "set_mode": lambda s: (s["run"], "hands_on", decided("change the mode")),
    "end_run": lambda s: (s["run"], decided("end the run")),
    "open_output": lambda s: (s["candidate"],),
    "export": lambda s: (s["run"], s["svc"].project_dir / "export"),
    "report": lambda s: (s["run"], s["svc"].project_dir / "runs" / s["run"]),
}

# The agent that holds the work, under each role it does not have: identity
# alone must not open another role's tool.
INTRUDERS = [(tool_name, role) for tool_name, allowed in sorted(TOOL_TABLE.items())
             for role in (*ROLES, "verifier", "") if role not in allowed]


@pytest.mark.parametrize("tool_name,role", INTRUDERS)
def test_role_cannot_call_another_roles_method(scene, tool_name, role):
    svc = scene["svc"]
    before = svc.ledger.export()
    for agent_id in ("intruder", W2.id, R1.id, OWNER.id):
        with pytest.raises(GuardError, match="not a tool for role"):
            getattr(svc, tool_name)(Actor(agent_id, role), *CALLS[tool_name](scene))
    assert svc.ledger.export() == before


def test_actor_must_be_an_actor(scene):
    svc = scene["svc"]
    for forged in (None, "coordinator", {"id": "x", "role": "coordinator"}):
        with pytest.raises(GuardError):
            svc.run_state(forged, scene["run"])


def reviewed_and_checked(svc):
    """Revision 1 on the review tier with an accepted check and two passing reviews
    still to come."""
    run = frozen_run(svc, tier="review")
    attempt = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    assert svc.request_check(COORD, attempt)["verdict"] == "accepted"
    return run, attempt


def test_revision_two_cannot_use_revision_one_pass(svc):
    run, attempt = reviewed_and_checked(svc)
    svc.my_assignment(R1, attempt)
    svc.submit_review(R1, attempt, "pass")
    svc.my_assignment(R2, attempt)
    assert svc.file_defect(R2, attempt, "the integer is the trace", b"7")["reproduced"]
    svc.assign_revision(COORD, attempt)
    svc.my_brief(W2, attempt)
    assert svc.submit_candidate(W2, attempt, b"12", "revised", "cat candidate")["revision"] == 2
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    for referee in (R1, R2):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    # Revision 2 holds two passing reviews; only revision 1 was ever checked.
    assert state(svc, attempt) == "in_review"
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="no passing CheckRun"):
        svc.ledger.transition(attempt, "verified", {}, SERVICE)
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    assert svc.ledger.export() == before
    assert svc.request_check(COORD, attempt)["verdict"] == "unmet"  # 12 does not beat 10


def forged_checkrun(svc, attempt, **overrides):
    """The CheckRun the service would write for a pass, with fields overridden."""
    att = svc.ledger.get("Attempt", attempt)
    run = svc.ledger.get("Run", att["run_id"])
    target = svc.ledger.get("Target", att["target_id"])
    (art,) = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate",
                              attempt_revision=att["revision"])
    fields = {"attempt_id": attempt, "attempt_revision": att["revision"],
              "candidate_sha256": art["sha256"], "target_version": att["target_version"],
              "checker_hash": target["checker_hash"], "baseline_rev": run["baseline_rev"],
              "fixture_rev": run["fixture_rev"], "command": ["checker"], "exit_code": 0,
              "verdict": "accepted", "scope": "forged", "environment_digest": "env"}
    fields.update(overrides)
    return fields


@pytest.mark.parametrize("override", [
    {"candidate_sha256": hashlib.sha256(b"an earlier upload").hexdigest()},
    {"attempt_revision": 0},
    {"checker_hash": "0" * 64},
    {"baseline_rev": "another-baseline"},
    {"fixture_rev": "other-fixtures"},
    {"target_version": 2},
    {"verdict": "unmet"},
], ids=lambda o: next(iter(o)))
def test_each_binding_clause(svc, override):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")  # a candidate the real checker would not accept
    svc.ledger.transition(attempt, "in_review", {}, SERVICE)
    # Even a CheckRun written with the service's own identity must match the
    # attempt as it stands on every bound field.
    svc.ledger.create("CheckRun", forged_checkrun(svc, attempt, **override), SERVICE)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="no passing CheckRun"):
        svc.ledger.transition(attempt, "verified", {}, SERVICE)
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    assert svc.ledger.export() == before
    assert state(svc, attempt) == "in_review"


@pytest.mark.parametrize("actor", [COORD, W1, R1, CA1, OWNER], ids=lambda a: a.role)
def test_checkrun_not_created_by_the_service_is_refused(svc, actor):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    svc.ledger.transition(attempt, "in_review", {}, SERVICE)
    before = svc.ledger.export()
    with pytest.raises(GuardError):
        svc.ledger.create("CheckRun", forged_checkrun(svc, attempt), actor)
    assert svc.ledger.export() == before
    assert svc.ledger.query("CheckRun") == []


def test_checker_author_among_attempt_authors_blocks_verification(svc):
    run = frozen_run(svc)  # author-1 and author-2 wrote the checker
    moonlighter = Actor(CA1.id, "worker")
    attempt = submitted(svc, run, b"7", worker=moonlighter)
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("accepted", "in_review")
    assert "acceptance rule 3" in out["pending"]
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))


def test_freeze_by_attempt_author_refused(svc):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    submitted(svc, run, b"8", target_id=branch)  # worker-1 authors an attempt
    svc.submit_checker(CA1, branch, EVEN_CHECKER, TOY_COMMAND)
    tainted = svc.submit_checker(Actor(W1.id, "checker_author"), branch,
                                 EVEN_CHECKER + b"# a copy\n", TOY_COMMAND)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="also authored an attempt"):
        svc.freeze_checker(OWNER, branch, tainted["draft_id"], decided("freeze the draft"))
    assert svc.ledger.export() == before
    assert svc.ledger.get("Target", branch)["checker_hash"] == ""


def test_freeze_twice_refused(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    target = run["target_id"]
    a = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    b = svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    svc.freeze_checker(OWNER, target, a["draft_id"], decided("freeze the draft"))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="already has a frozen checker"):
        svc.freeze_checker(OWNER, target, b["draft_id"], decided("freeze the draft"))
    assert svc.ledger.export() == before
    assert svc.ledger.get("Target", target)["checker_hash"] == a["sha256"]


def test_worker_cannot_file_defect_on_own_attempt(svc):
    run, attempt = reviewed_and_checked(svc)
    before = svc.ledger.export()
    with pytest.raises(GuardError):
        svc.file_defect(W1, attempt, "self-serving", b"7")
    with pytest.raises(GuardError, match="author"):
        svc.my_assignment(Actor(W1.id, "referee"), attempt)
    with pytest.raises(GuardError, match="author"):
        svc.ledger.create("Defect", {
            "attempt_id": attempt, "attempt_revision": 1, "root_cause": "x",
            "stage_caught": "review", "minimal_trace": "t"}, Actor(W1.id, "referee"))
    assert svc.ledger.export() == before
    assert svc.ledger.query("Defect") == []


def test_referee_cannot_mark_reproduced(svc):
    run, attempt = reviewed_and_checked(svc)
    svc.my_assignment(R1, attempt)
    out = svc.file_defect(R1, attempt, "a trace that does not reproduce", b"8")
    assert out["reproduced"] is False
    before = svc.ledger.export()
    with pytest.raises(GuardError):
        svc.ledger.mark_reproduced(out["defect_id"], R1)
    with pytest.raises(GuardError):  # an unreproduced defect refutes nothing
        svc.close_attempt(COORD, attempt, "refuted", {})
    assert svc.ledger.export() == before
    # Whatever a referee passes at creation, the stored flag is the service's.
    forged = svc.ledger.create("Defect", {
        "attempt_id": attempt, "attempt_revision": 1, "root_cause": "x",
        "stage_caught": "review", "minimal_trace": "t", "reproduced": True}, R1)
    assert svc.ledger.get("Defect", forged)["reproduced"] is False


def test_check_with_altered_checker_bytes_refused(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    checker = frozen_checker_file(svc, run)
    checker.write_bytes(checker.read_bytes().replace(b"if n >= opts.beat:", b"if False:"))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="frozen hash"):
        svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="frozen hash"):
        svc.self_check(W1, attempt, b"12")
    assert svc.ledger.export() == before
    assert state(svc, attempt) == "candidate"


def test_unmet_cannot_promote(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("unmet", "open")
    before = svc.ledger.export()
    with pytest.raises(GuardError):
        svc.ledger.transition(attempt, "verified", {}, SERVICE)
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    assert svc.ledger.export() == before


def test_tampered_export_fails_replay(svc, tmp_path):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    svc.request_check(COORD, attempt)
    events = svc.ledger.export()
    FileLedger(tmp_path / "honest").replay(events)

    upgraded = [dict(e) for e in events]
    for e in upgraded:
        if e["op"] == "create" and e["kind"] == "CheckRun":
            e["data"] = {**e["data"], "verdict": "accepted"}
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "edited").replay(upgraded)
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "dropped").replay(events[:3] + events[4:])
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "reordered").replay(events[:2] + [events[3], events[2]] + events[4:])


def test_truncated_log_is_set_aside_not_dropped(svc):
    """A last event cut off before its newline is an append that never
    returned: the record opens without it, and its bytes are kept aside."""
    run = frozen_run(svc)
    submitted(svc, run, b"7")
    before = svc.ledger.export()
    with svc.ledger.events_path.open("ab") as f:
        f.write(b'{"seq": 99, "op": "trans')
    assert FileLedger(svc.ledger.root).export() == before
    kept = svc.ledger.root / "events.jsonl.partial-1"
    assert kept.read_bytes() == b'{"seq": 99, "op": "trans'
