"""Conformance, service layer: each rule that guards against ordinary
failure holds, and a call it refuses leaves the ledger as it was. Each role's
stamp reaches only its own tools."""
import hashlib
import inspect

import pytest

from arf.ledger import ChainError, FileLedger, GuardError
from arf.mcp_server import Refused, Session
from arf.project import Project
from arf.service import ENTITLED, SERVICE, LedgerService
from arf.tools import OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOLS

from helpers import (CA1, CA2, COORD, MAIN, OWNER, R1, R2, TOY_COMMAND, W2, decided, frozen_run,
                     stamp, state, submitted, toy_checker)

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
    "set_hidden": {"human_owner"}, "remove_pack": {"human_owner"},
    "removal_plan": {"coordinator", "human_owner"},
    "open_output": {"coordinator", "human_owner", "worker", "referee"},
    "export": {"coordinator"}, "report": {"coordinator"},
    "next_unit": {"coordinator"}, "release_unit": {"coordinator"},
    "publish_again": {"coordinator"}, "check_setup": {"coordinator"},
}


def test_tool_table_matches_the_service():
    assert {name: set(roles) for name, roles in ENTITLED.items()} == TOOL_TABLE
    assert set(TOOLS) - set(ENTITLED) == {"status"}
    public = {name for name, member in inspect.getmembers(LedgerService, inspect.isfunction)
              if not name.startswith("_")}
    # Everything else public takes no actor: lookups and the service's own writes.
    assert public - set(ENTITLED) == {"pack", "log_message", "record_usage",
                                      "counted_messages", "open_runs", "expire_due",
                                      "run_is_open", "open_run_changed", "held", "close", "workspace_of",
                                      "beat_due"}


# The main session's stamp and a stamp for each of the plugin's agent types.
STAMPS = [MAIN, *(stamp(agent_type, f"agent-{n}")
                  for n, agent_type in enumerate(ROLE_OF_AGENT_TYPE, start=1))]


def role_of(tool_name, given):
    """The role the server takes a call stamped `given` to come from."""
    if given["agent_type"] is None:
        return "human_owner" if tool_name in OWNER_TOOLS else "coordinator"
    return ROLE_OF_AGENT_TYPE[given["agent_type"]]


def entitled(tool_name):
    """The roles the tool is for. `status` is the server's own, for the
    coordinator; every other tool is the service's."""
    return ENTITLED.get(tool_name, ("coordinator",))


# Values for the arguments that are not identifiers, and a value of each type.
GIVEN = {"decision": decided(), "pack": "toy-pack", "tier": "smoke", "mode": "autonomous"}
OF_TYPE = {"string": "x", "array": ["x"], "object": {}, "boolean": True}


def well_formed(spec):
    """Arguments that the tool's schema takes, so that a refusal is the
    role's or the ledger's, never the schema's."""
    properties = spec.input_schema["properties"]
    args = {name: GIVEN.get(name, OF_TYPE[properties[name]["type"]])
            for name in spec.input_schema["required"]}
    return {**args, "text": "7"} if "text" in properties else args


@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_each_roles_stamp_reaches_only_its_own_tools(tool_name, packs_root, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")
    session = Session(Project(packs_root.parent))
    try:
        for given in STAMPS:
            role = role_of(tool_name, given)
            before = session.project.open().ledger.export()
            try:
                session.call(tool_name, {**well_formed(TOOLS[tool_name]), "_actor": given})
                refusal = None
            except (GuardError, Refused) as exc:
                refusal = str(exc)
            if role in entitled(tool_name):
                assert refusal is None or "not a tool for role" not in refusal, (role, refusal)
            else:
                assert refusal == f"{tool_name} is not a tool for role {role!r}"
                assert session.project.open().ledger.export() == before
    finally:
        session.close()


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
