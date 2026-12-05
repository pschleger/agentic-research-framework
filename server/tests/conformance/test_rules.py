"""Conformance, service layer: each role's stamp reaches only its own tools,
and each clause of the binding rule holds, leaving the ledger as it was when
it refuses."""
import hashlib
import inspect

import pytest

from arf.ledger import GuardError
from arf.mcp_server import Refused, Session
from arf.project import Project
from arf.service import ENTITLED, SERVICE, LedgerService
from arf.tools import OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOLS

from helpers import MAIN, OWNER, decided, frozen_run, stamp, state, submitted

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


@pytest.fixture(scope="module")
def role_session(service_in, tmp_path_factory):
    """One server session on one project, for every tool's walk, made once
    for the module and shared. What an entitled call leaves in the record
    changes no later walk: a walk looks only at whether each role's stamp
    reaches the tool, which is decided before the record is read."""
    base = tmp_path_factory.mktemp("roles") / "kept"
    service_in(base)  # the fixture packs, in `<base>/project/packs`
    session = Session(Project(base / "project"))
    yield session
    session.close()


@pytest.mark.parametrize("tool_name", sorted(TOOLS))
def test_each_roles_stamp_reaches_only_its_own_tools(tool_name, role_session, monkeypatch):
    monkeypatch.setenv("ARF_STORE", "file")  # the store the record is made on, at the first call
    session = role_session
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
