"""Branch targets: each carries its own definition, which its checker is
written and tested against and which its checks run under."""
import shutil

import pytest

from arf.ledger import GuardError

from helpers import (CA1, CA2, COORD, EVEN, EVEN_CASES, EVEN_TOML, OWNER, TOY_COMMAND, W2,
                     branch_definition, decided, even_drafts, frozen_run, open_branch, submitted,
                     toy_checker)


def frozen_branch(svc, run):
    branch = open_branch(svc, run)
    a, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, a["draft_id"], decided("freeze the branch's draft A"))
    return branch


@pytest.mark.parametrize("fault,toml,cases", [
    ("branch.toml", None, EVEN_CASES),
    ("unknown verdict", EVEN_TOML + '5 = "maybe"\n', EVEN_CASES),
    ("no fixtures", EVEN_TOML, {}),
], ids=["no branch.toml", "unknown verdict", "no fixtures"])
def test_branch_definition_is_validated(svc, tmp_path, fault, toml, cases):
    run = frozen_run(svc)
    definition = branch_definition(tmp_path / "definition", toml=toml, cases=cases)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match=fault):
        svc.open_branch_target(COORD, run["run_id"], EVEN, "special_case", "why",
                               str(definition))
    assert svc.ledger.export() == before


def test_branch_command_is_checked_against_the_instances(svc, tmp_path):
    run = frozen_run(svc)
    toml = EVEN_TOML.replace('"{floor}"', '"{ceiling}"')
    definition = branch_definition(tmp_path / "definition", toml=toml)
    with pytest.raises(GuardError, match="ceiling"):
        svc.open_branch_target(COORD, run["run_id"], EVEN, "special_case", "why",
                               str(definition))


def test_branch_target_records_its_definition(svc, packs_root):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    target = svc.ledger.get("Target", branch)
    assert target["claim_format"] == "A text file holding one even integer."
    assert target["command"] == TOY_COMMAND and target["score_field"] == "score"
    assert target["exit_codes"] == {"0": "accepted", "1": "unmet", "3": "malformed"}
    assert len(target["definition_hash"]) == 64
    assert sorted(target["definition_files"]) == [
        "branch.toml", *(f"fixtures/{case}/{name}" for case in sorted(EVEN_CASES)
                         for name in ("candidate.txt", "case.toml", "expected.json"))]
    spec = svc.target_spec(CA1, branch)
    assert spec == {"target_id": branch, "statement": EVEN,
                    "claim_format": "A text file holding one even integer.",
                    "spec_path": str(packs_root.parent / "branches" / "even" / "branch.toml"),
                    "fixtures_path": str(packs_root.parent / "branches" / "even" / "fixtures"),
                    "exit_codes": {"0": "accepted", "1": "unmet", "3": "malformed"}}


def test_branch_checker_is_tested_on_the_branch_fixtures(svc):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    a, b = even_drafts(svc, branch)
    assert a["self_test"] == b["self_test"] == {"passed": 3, "failed": []}
    # The pack's own checker accepts any integer below ten, odd ones included.
    pack_checker = svc.submit_checker(CA1, branch, toy_checker(svc), TOY_COMMAND)
    assert pack_checker["self_test"] == {"passed": 2, "failed": ["E02"]}
    report = svc.compare_checkers(COORD, branch)
    assert {d["case"] for d in report["disagreements"]} == {"E02"}
    with pytest.raises(GuardError, match="branch's .*command"):
        svc.submit_checker(CA2, branch, toy_checker(svc), list(reversed(TOY_COMMAND)))


def test_branch_attempt_is_checked_by_the_branch_checker(svc):
    run = frozen_run(svc)
    branch = frozen_branch(svc, run)
    even = submitted(svc, run, b"8", target_id=branch)
    odd = submitted(svc, run, b"7", target_id=branch, worker=W2)
    assert svc.request_check(COORD, even)["verdict"] == "accepted"
    assert svc.ledger.get("Attempt", even)["state"] == "verified"
    assert svc.request_check(COORD, odd)["verdict"] == "unmet"
    (checker,) = [c for c in svc.ledger.query("Checker") if c["target_id"] == branch]
    assert checker["run_id"] == run["run_id"]


def test_branch_result_is_not_in_the_run_score(svc):
    run = frozen_run(svc)
    branch = frozen_branch(svc, run)
    attempt = submitted(svc, run, b"8", target_id=branch)
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    svc.approve_branch(OWNER, branch, decided("approve the branch"))
    assert svc.accept_result(OWNER, attempt, decided("accept it"))["state"] == "accepted"
    view = svc.run_state(COORD, run["run_id"])
    assert (view["best"], view["score"]) == ({}, None)
    assert svc.end_run(OWNER, run["run_id"], decided("end the run"))["final_score"] is None


def test_branch_definition_is_kept_with_the_record(svc, packs_root):
    run = frozen_run(svc)
    branch = frozen_branch(svc, run)
    shutil.rmtree(packs_root.parent / "branches")
    assert svc.request_check(COORD, submitted(svc, run, b"8", target_id=branch))["state"] \
        == "verified"
    assert svc.request_check(COORD, submitted(svc, run, b"7", target_id=branch,
                                              worker=W2))["verdict"] == "unmet"
    report = svc.compare_checkers(COORD, branch)
    assert report["disagreements"] == []
