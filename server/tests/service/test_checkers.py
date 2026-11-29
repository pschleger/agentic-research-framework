"""Checker authoring, cross-checking, freezing and branch targets."""
import hashlib

import pytest

from arf.crosscheck import cross_check
from arf.ledger import GuardError

from helpers import (CA1, CA2, COORD, EVEN_CHECKER, OWNER, R1, TOY_COMMAND, W1, decided,
                     even_drafts, frozen_run, open_branch, state, submitted, toy_checker)


@pytest.fixture
def unfrozen(svc):
    return svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))


def two_drafts(svc, target, second="copy"):
    a = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    b = svc.submit_checker(CA2, target, toy_checker(svc, second), TOY_COMMAND)
    return a, b


def test_checker_author_reads_only_target_spec(svc, unfrozen, packs_root):
    attempt = svc.open_attempt(COORD, unfrozen["run_id"], "i1", "direct", "brief")
    spec = svc.target_spec(CA1, unfrozen["target_id"])
    pack = svc.pack("toy-pack")
    assert spec == {"target_id": unfrozen["target_id"], "statement": pack.statement,
                    "claim_format": pack.claim_format,
                    "spec_path": str(packs_root / "toy-pack" / "SPEC.md"),
                    "fixtures_path": str(packs_root / "toy-pack" / "fixtures"),
                    "exit_codes": {"0": "accepted", "1": "unmet",
                                   "2": "rejected_with_counterexample", "3": "malformed",
                                   "4": "alarm"}}
    before = svc.ledger.export()
    for call in (lambda: svc.query(CA1, "Attempt", ["claim"]),
                 lambda: svc.query(CA1, "Artifact", ["sha256"]),
                 lambda: svc.run_state(CA1, unfrozen["run_id"]),
                 lambda: svc.my_brief(CA1, attempt),
                 lambda: svc.open_output(CA1, "0" * 64)):
        with pytest.raises(GuardError):
            call()
    assert svc.ledger.export() == before
    with pytest.raises(GuardError):
        svc.target_spec(W1, unfrozen["target_id"])


def test_submit_runs_self_test(svc, unfrozen):
    data = toy_checker(svc)
    out = svc.submit_checker(CA1, unfrozen["target_id"], data, TOY_COMMAND)
    assert out["sha256"] == hashlib.sha256(data).hexdigest()
    assert out["self_test"] == {"passed": 5, "failed": []}
    draft = svc.ledger.get("CheckerDraft", out["draft_id"])
    assert draft["author"] == "author-1" and draft["self_test"] == out["self_test"]
    assert svc.ledger.get_artifact(out["sha256"]) == data

    bad = svc.submit_checker(CA2, unfrozen["target_id"], toy_checker(svc, "wrong"), TOY_COMMAND)
    assert bad["self_test"] == {"passed": 4, "failed": ["T02"]}


def test_submit_checker_refuses_a_bad_command(svc, unfrozen):
    before = svc.ledger.export()
    for command in (["python3", "checker.py"], "python3 {checker} {candidate}",
                    ["python3", "{checker}", "{candidate}", "{nonsense}"], []):
        with pytest.raises(GuardError):
            svc.submit_checker(CA1, unfrozen["target_id"], toy_checker(svc), command)
    with pytest.raises(GuardError):
        svc.submit_checker(W1, unfrozen["target_id"], toy_checker(svc), TOY_COMMAND)
    assert svc.ledger.export() == before


def test_cross_check_reports_disagreement(svc, tmp_path):
    pack = svc.pack("toy-pack")
    good, wrong = tmp_path / "good.py", tmp_path / "wrong.py"
    good.write_bytes(toy_checker(svc))
    wrong.write_bytes(toy_checker(svc, "wrong"))
    (found,) = cross_check(pack, good, wrong)
    assert found.case == "T02"
    assert (found.a["exit_code"], found.b["exit_code"]) == (1, 0)
    assert found.a["output"]["verdict"] == "valid" and found.b["output"]["verdict"] == "better"


def test_cross_check_agreeing_drafts_empty(svc, tmp_path):
    pack = svc.pack("toy-pack")
    a, b = tmp_path / "a.py", tmp_path / "b.py"
    a.write_bytes(toy_checker(svc))
    b.write_bytes(toy_checker(svc, "copy"))
    assert cross_check(pack, a, b) == []


def test_cross_check_uses_extra_cases(svc, tmp_path):
    pack = svc.pack("toy-pack")
    good, subtle = tmp_path / "good.py", tmp_path / "subtle.py"
    good.write_bytes(toy_checker(svc))
    subtle.write_bytes(toy_checker(svc, "subtle"))
    # The fixtures do not tell them apart.
    assert cross_check(pack, good, subtle) == []
    extra = tmp_path / "G01"
    extra.mkdir()
    (extra / "case.toml").write_text(
        'args = ["--beat", "10", "--floor", "3", "--candidate", "{dir}/candidate.txt"]\n')
    (extra / "candidate.txt").write_text("11")
    (found,) = cross_check(pack, good, subtle, extra_cases=[extra])
    assert found.case == "G01"
    assert (found.a["exit_code"], found.b["exit_code"]) == (1, 0)


def test_compare_checkers_reports_drafts_and_disagreements(svc, unfrozen):
    a, b = two_drafts(svc, unfrozen["target_id"], second="wrong")
    report = svc.compare_checkers(COORD, unfrozen["target_id"])
    assert report["drafts"] == [
        {"draft_id": a["draft_id"], "author": "author-1", "sha256": a["sha256"],
         "command": TOY_COMMAND, "self_test": a["self_test"]},
        {"draft_id": b["draft_id"], "author": "author-2", "sha256": b["sha256"],
         "command": TOY_COMMAND, "self_test": b["self_test"]}]
    (found,) = report["disagreements"]
    assert found["case"] == "T02"
    assert found["a"]["draft_id"] == a["draft_id"] and found["b"]["draft_id"] == b["draft_id"]
    with pytest.raises(GuardError):
        svc.compare_checkers(CA1, unfrozen["target_id"])


def test_freeze_needs_two_authors(svc, unfrozen):
    target = unfrozen["target_id"]
    first = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    svc.submit_checker(CA1, target, toy_checker(svc, "copy"), TOY_COMMAND)
    with pytest.raises(GuardError, match="two"):
        svc.freeze_checker(OWNER, target, first["draft_id"], decided("freeze the draft"))
    svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    out = svc.freeze_checker(OWNER, target, first["draft_id"], decided("freeze the draft"))
    assert out["sha256"] == first["sha256"]
    checker = svc.ledger.get("Checker", out["checker_id"])
    assert checker["authors"] == ["author-1", "author-2"]
    assert svc.ledger.get("Target", target)["state"] == "checker_frozen"


def test_freeze_keeps_the_checker_in_the_store_and_checks_use_it(svc, unfrozen):
    target = unfrozen["target_id"]
    a, b = two_drafts(svc, target)
    shipped = svc.pack("toy-pack").checker_path.read_bytes()
    # The copy, not the shipped file.
    svc.freeze_checker(OWNER, target, b["draft_id"], decided("freeze the draft"))
    assert svc.pack("toy-pack").checker_path.read_bytes() == shipped
    attempt = submitted(svc, unfrozen, b"7")
    out = svc.request_check(COORD, attempt)
    assert out["state"] == "verified"
    checkrun = svc.ledger.get("CheckRun", out["checkrun_id"])
    assert checkrun["checker_hash"] == b["sha256"]
    assert checkrun["command"][1] == str(svc.ledger.artifact_path(b["sha256"]))


def test_freeze_refused_when_self_test_fails(svc, unfrozen):
    target = unfrozen["target_id"]
    _, wrong = two_drafts(svc, target, second="wrong")
    with pytest.raises(GuardError, match="self-test"):
        svc.freeze_checker(OWNER, target, wrong["draft_id"], decided("freeze the draft"))
    assert svc.ledger.get("Target", target)["checker_hash"] == ""


def test_freeze_only_by_owner(svc, unfrozen):
    target = unfrozen["target_id"]
    a, _ = two_drafts(svc, target)
    for actor in (COORD, W1, R1, CA1):
        with pytest.raises(GuardError):
            svc.freeze_checker(actor, target, a["draft_id"], decided("freeze the draft"))
    assert svc.ledger.get("Target", target)["checker_hash"] == ""


def test_freeze_refused_after_candidate_exists(svc, unfrozen):
    target = unfrozen["target_id"]
    _, b = two_drafts(svc, target)
    shipped = svc.pack("toy-pack").checker_path.read_bytes()
    submitted(svc, unfrozen, b"7")
    with pytest.raises(GuardError, match="candidate"):
        svc.freeze_checker(OWNER, target, b["draft_id"], decided("freeze the draft"))
    assert svc.pack("toy-pack").checker_path.read_bytes() == shipped


def test_freeze_twice_refused(svc, unfrozen):
    target = unfrozen["target_id"]
    a, b = two_drafts(svc, target)
    svc.freeze_checker(OWNER, target, a["draft_id"], decided("freeze the draft"))
    with pytest.raises(GuardError, match="already"):
        svc.freeze_checker(OWNER, target, b["draft_id"], decided("freeze the draft"))
    with pytest.raises(GuardError, match="already"):
        svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)


def test_branch_target_lineage_recorded(svc):
    run = frozen_run(svc)
    with pytest.raises(GuardError):
        svc.open_branch_target(COORD, run["run_id"], "s", "sideways", "why", "branches/even")
    with pytest.raises(GuardError):
        svc.open_branch_target(W1, run["run_id"], "s", "special_case", "why", "branches/even")
    branch = open_branch(svc, run)
    target = svc.ledger.get("Target", branch)
    assert target["role"] == "branch" and target["state"] == "proposed"
    assert (target["parent_id"], target["parent_version"]) == (run["target_id"], 1)
    assert target["relation"] == "special_case"
    assert target["reason"] == "Parity may make the search easier."
    assert target["created_by"]["role"] == "coordinator"
    listed = svc.run_state(COORD, run["run_id"])["targets"]
    assert [t["id"] for t in listed] == [run["target_id"], branch]
    assert svc.target_spec(CA1, branch)["statement"] == "An even integer below ten."


def branch_with_candidate(svc):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    attempt = submitted(svc, run, b"8", target_id=branch)
    return run, branch, attempt


def test_branch_attempt_stops_at_candidate_until_frozen(svc):
    run, branch, attempt = branch_with_candidate(svc)
    with pytest.raises(GuardError, match=f"no checker is frozen for target {branch}"):
        svc.request_check(COORD, attempt)
    assert state(svc, attempt) == "candidate"
    a, _ = even_drafts(svc, branch)  # candidates may exist when a branch checker is frozen
    out = svc.freeze_checker(OWNER, branch, a["draft_id"], decided("freeze the draft"))
    shipped = svc.pack("toy-pack").checker_path
    assert svc.ledger.get_artifact(out["sha256"]) == EVEN_CHECKER
    check = svc.request_check(COORD, attempt)
    assert check["state"] == "verified"
    command = svc.ledger.get("CheckRun", check["checkrun_id"])["command"]
    assert command[1] == str(svc.ledger.artifact_path(out["sha256"])) != str(shipped)
    # A branch result does not enter the run's score.
    assert svc.run_state(COORD, run["run_id"])["best"] == {}


def test_branch_result_needs_owner_approval(svc):
    run, branch, attempt = branch_with_candidate(svc)
    a, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, a["draft_id"], decided("freeze the draft"))
    svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="approved"):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    with pytest.raises(GuardError):
        svc.approve_branch(COORD, branch, decided("approve the branch"))
    svc.approve_branch(OWNER, branch, decided("approve the branch"))
    target = svc.ledger.get("Target", branch)
    assert (target["approved_by"], target["state"]) == ("owner", "active")
    assert svc.accept_result(OWNER, attempt, decided("accept it"))["state"] == "accepted"
    with pytest.raises(GuardError):
        svc.approve_branch(OWNER, run["target_id"], decided("approve it"))  # not a branch
