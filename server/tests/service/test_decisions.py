"""The owner's decisions, ending a run, and starting one from the project's pack."""
import hashlib

import pytest

from arf.ledger import FileLedger, GuardError

from helpers import (CA1, CA2, COORD, EVEN, EVEN_CHECKER, OWNER, R1, R2, R3, TOY, TOY_COMMAND,
                     W1, W2, claimed, decided, even_drafts, frozen_run, open_branch, submitted,
                     toy_checker, toy_run)

ACCEPT_ALL = "import sys\nprint('{\"verdict\": \"better\", \"score\": 1}')\n"


def verified(svc, run, data=b"7", instance="i1", worker=W1):
    attempt = submitted(svc, run, data, instance=instance, worker=worker)
    assert svc.request_check(COORD, attempt)["state"] == "verified"
    return attempt


def test_owner_action_records_the_decision(svc):
    run = frozen_run(svc)
    attempt = verified(svc, run)
    decision = {"question": "Accept 7 as the result for i1?",
                "answer": "Yes. Seven is below ten and the check passed; accept it.",
                "shown": "The claim, the check's verdict and its output."}
    out = svc.accept_result(OWNER, attempt, decision)
    assert out["state"] == "accepted"
    record = svc.ledger.get("Decision", out["decision_id"])
    assert (record["question"], record["answer"], record["shown"]) == (
        decision["question"], decision["answer"], decision["shown"])
    assert (record["action"], record["subject"], record["run_id"]) == (
        "accept_result", attempt, run["run_id"])
    assert record["created_by"] == {"id": "owner", "role": "human_owner"}


def test_a_decision_records_the_options_offered(svc):
    run = frozen_run(svc)
    attempt = verified(svc, run)
    options = ["Accept (Recommended)", "Not yet", "Show me the candidate first"]
    out = svc.accept_result(OWNER, attempt, {"question": "Accept 7 on i1?",
                                             "answer": "Accept (Recommended)",
                                             "options": options})
    record = svc.ledger.get("Decision", out["decision_id"])
    assert record["options"] == options and record["answer"] == "Accept (Recommended)"


def test_a_decision_without_options_records_none(svc):
    run = frozen_run(svc)
    out = svc.end_run(OWNER, run["run_id"], decided("end the run"))
    assert "options" not in svc.ledger.get("Decision", out["decision_id"])


@pytest.mark.parametrize("options", ["Accept", ["Accept", 2], [None], {"a": "Accept"}],
                         ids=repr)
def test_options_that_are_not_a_list_of_strings_are_refused(svc, options):
    run = frozen_run(svc)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="ask the owner") as refused:
        svc.end_run(OWNER, run["run_id"], {"question": "End?", "answer": "Yes",
                                           "options": options})
    assert "options" in str(refused.value)
    assert svc.ledger.export() == before


@pytest.fixture
def scene(svc):
    """Plausible arguments for every owner tool: a run with a verified
    attempt, and a branch target with two drafts that pass its fixtures."""
    run = frozen_run(svc)
    attempt = verified(svc, run)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    return {"start_run": (TOY, "smoke", "autonomous"),
            "freeze_checker": (branch, draft["draft_id"]),
            "accept_result": (attempt,),
            "approve_branch": (branch,),
            "set_mode": (run["run_id"], "hands_on"),
            "end_run": (run["run_id"],)}


OWNER_TOOLS = ("start_run", "freeze_checker", "accept_result", "approve_branch", "set_mode",
               "end_run")
NO_DECISION = [None, {}, {"question": "q"}, {"question": "q", "answer": ""}, "yes"]


@pytest.mark.parametrize("decision", NO_DECISION, ids=repr)
@pytest.mark.parametrize("tool", OWNER_TOOLS)
def test_owner_action_without_a_decision_is_refused(svc, scene, tool, decision):
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="ask the owner"):
        getattr(svc, tool)(OWNER, *scene[tool], decision)
    assert svc.ledger.export() == before
    # With the owner's decision the same call goes through.
    out = getattr(svc, tool)(OWNER, *scene[tool], decided())
    assert svc.ledger.get("Decision", out["decision_id"])["action"] == tool


def test_refused_owner_action_records_no_decision(svc):
    run = frozen_run(svc)
    candidate = submitted(svc, run, b"7")
    locked = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided(), mode_locked=True)
    before = svc.ledger.export()
    decisions = len(svc.ledger.query("Decision"))
    refused = [
        lambda: svc.start_run(OWNER, TOY, "huge", "autonomous", decided()),
        lambda: svc.start_run(OWNER, TOY, "smoke", "autonomous", decided(),
                              standing_acceptance=True),  # the pack does not permit it
        lambda: svc.accept_result(OWNER, candidate, decided()),  # not verified
        lambda: svc.set_mode(OWNER, locked["run_id"], "hands_on", decided()),
        lambda: svc.approve_branch(OWNER, run["target_id"], decided()),  # not a branch
        lambda: svc.freeze_checker(OWNER, run["target_id"], "checkerdraft-000999", decided()),
    ]
    for call in refused:
        with pytest.raises(GuardError):
            call()
    assert svc.ledger.export() == before
    assert len(svc.ledger.query("Decision")) == decisions

    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="has ended"):
        svc.end_run(OWNER, run["run_id"], decided("end the run"))
    assert svc.ledger.export() == before


def test_a_standing_acceptance_is_the_owners_decision(svc_desk):
    before = svc_desk.ledger.export()
    for decision in (None, {}):
        with pytest.raises(GuardError, match="the owner's to decide"):
            svc_desk.start_run(OWNER, "desk-pack", "solid", "autonomous", decision,
                               standing_acceptance=True)
    assert svc_desk.ledger.export() == before


def test_long_decision_text_is_kept(svc):
    run = frozen_run(svc)
    shown = "".join(chr(0x41 + i % 26) for i in range(200_000))
    answer = "Yes, " + "and " * 50_000 + "go."
    out = svc.set_mode(OWNER, run["run_id"], "hands_on",
                       {"question": "Work with me step by step?", "answer": answer,
                        "shown": shown})
    record = svc.ledger.get("Decision", out["decision_id"])
    assert record["shown"] == shown and record["answer"] == answer
    reopened = FileLedger(svc.ledger.root).get("Decision", out["decision_id"])
    assert reopened["shown"] == shown and reopened["answer"] == answer


def test_end_run_fixes_the_score(svc):
    run = frozen_run(svc)
    first = verified(svc, run, b"7", instance="i1")
    second = verified(svc, run, b"12", instance="i3", worker=W2)
    late = submitted(svc, run, b"6", instance="i1", worker=W1)

    out = svc.end_run(OWNER, run["run_id"], decided("end the run"))
    best = {"i1": {"attempt_id": first, "score": 7}, "i3": {"attempt_id": second, "score": 12}}
    assert out == {"run_id": run["run_id"], "final_score": 19, "covered": 2, "instances": 2,
                   "final_best": best, "decision_id": out["decision_id"]}
    record = svc.ledger.get("Run", run["run_id"])
    assert (record["state"], record["final_score"], record["final_best"]) == ("ended", 19, best)
    assert (record["covered"], record["instances"]) == (2, 2)
    decision = svc.ledger.get("Decision", out["decision_id"])
    assert (decision["action"], decision["subject"]) == ("end_run", run["run_id"])

    before = svc.ledger.export()
    for call in (lambda: svc.request_check(COORD, late),
                 lambda: svc.open_attempt(COORD, run["run_id"], "i1", "late", "brief"),
                 lambda: svc.accept_result(OWNER, first, decided("accept it"))):
        with pytest.raises(GuardError, match="has ended"):
            call()
    assert svc.ledger.export() == before

    view = svc.run_state(COORD, run["run_id"])
    assert (view["state"], view["score"], view["best"]) == ("ended", 19, best)
    assert (view["covered"], view["instances"]) == (2, 2)
    assert svc.usage(COORD, run["run_id"]) == {"tokens": {}, "wall_clock_s": {}}
    assert svc.query(COORD, "Decision", ["action"], {"run_id": run["run_id"]})[-1] == {
        "id": out["decision_id"], "action": "end_run"}


@pytest.fixture
def ended(svc):
    """An ended review-tier run: an attempt in review with its slots taken,
    one claimed and open, one verified, and a branch target with drafts."""
    run = frozen_run(svc, tier="review")
    reviewed = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, reviewed, ["assumptions", "arithmetic"])
    svc.my_assignment(R1, reviewed)
    svc.submit_review(R1, reviewed, "pass")
    svc.my_assignment(R2, reviewed)
    held = claimed(svc, run, instance="r1", worker=W2)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    return {"run": run["run_id"], "reviewed": reviewed, "held": held, "branch": branch,
            "draft": draft["draft_id"]}


# Every tool that would change an ended run's attempts, reviews, defects,
# targets or mode, with plausible arguments.
CHANGES = {
    "set_mode": lambda s: (OWNER, s["run"], "hands_on", decided("change the mode")),
    "end_run": lambda s: (OWNER, s["run"], decided("end the run")),
    "accept_result": lambda s: (OWNER, s["reviewed"], decided("accept it")),
    "approve_branch": lambda s: (OWNER, s["branch"], decided("approve the branch")),
    "freeze_checker": lambda s: (OWNER, s["branch"], s["draft"], decided("freeze it")),
    "open_attempt": lambda s: (COORD, s["run"], "r1", "late", "brief"),
    "open_branch_target": lambda s: (COORD, s["run"], "s", "special_case", "why",
                                     "branches/even"),
    "assign_review": lambda s: (COORD, s["reviewed"], ["another check"]),
    "request_check": lambda s: (COORD, s["reviewed"]),
    "close_attempt": lambda s: (COORD, s["held"], "known", {"source_ref": "doi"}),
    "assign_revision": lambda s: (COORD, s["held"]),
    "my_brief": lambda s: (W1, s["held"]),
    "submit_candidate": lambda s: (W2, s["held"], b"6", "claim", "cat candidate"),
    "self_check": lambda s: (W2, s["held"], b"6"),
    "close_route": lambda s: (W2, s["held"], "blocked"),
    "submit_checker": lambda s: (CA1, s["branch"], EVEN_CHECKER, TOY_COMMAND),
    "my_assignment": lambda s: (R3, s["reviewed"]),
    "submit_review": lambda s: (R2, s["reviewed"], "pass"),
    "file_defect": lambda s: (R2, s["reviewed"], "cause", b"7"),
}


@pytest.mark.parametrize("tool", CHANGES)
def test_an_ended_run_does_not_change(svc, ended, tool):
    before = svc.ledger.export()
    with pytest.raises(GuardError, match=f"run {ended['run']} has ended"):
        getattr(svc, tool)(*CHANGES[tool](ended))
    assert svc.ledger.export() == before


def test_an_ended_run_can_still_be_read(svc, ended):
    before = svc.ledger.export()
    assert svc.run_state(COORD, ended["run"])["state"] == "ended"
    assert svc.query(COORD, "Attempt", ["state"], {"run_id": ended["run"]})
    assert svc.usage(COORD, ended["run"]) == {"tokens": {}, "wall_clock_s": {}}
    assert svc.target_spec(CA1, ended["branch"])["statement"] == EVEN
    assert len(svc.compare_checkers(COORD, ended["branch"])["drafts"]) == 2
    (candidate,) = svc.ledger.query("Artifact", attempt_id=ended["reviewed"], kind="candidate")
    assert svc.open_output(COORD, candidate["sha256"]) == b"7"
    assert svc.ledger.export() == before


def test_run_state_scores_the_run(svc):
    run = frozen_run(svc)
    view = svc.run_state(COORD, run["run_id"])
    assert (view["state"], view["score"], view["covered"], view["instances"]) == (
        "open", None, 0, 2)
    verified(svc, run, b"7", instance="i1")
    view = svc.run_state(COORD, run["run_id"])
    # A sum over fewer instances reads better under `lower`; the coverage says so.
    assert (view["score"], view["covered"], view["instances"]) == (7, 1, 2)
    verified(svc, run, b"12", instance="i3", worker=W2)
    view = svc.run_state(COORD, run["run_id"])
    assert (view["score"], view["covered"], view["instances"]) == (19, 2, 2)
    out = svc.end_run(OWNER, run["run_id"], decided("end the run"))
    assert (out["final_score"], out["covered"], out["instances"]) == (19, 2, 2)


def test_open_runs_lists_only_open_runs(svc):
    first = frozen_run(svc)
    second = svc.start_run(OWNER, TOY, "review", "hands_on", decided("start a second run"))
    assert [r["id"] for r in svc.open_runs()] == [first["run_id"], second["run_id"]]
    svc.end_run(OWNER, first["run_id"], decided("end the run"))
    assert svc.open_runs() == [{"id": second["run_id"], "pack": TOY, "tier": "review",
                                "mode": "hands_on"}]


def ship(packs_root, checker_text=None):
    """Make the project's toy pack ship its checker file, with its hash and
    two authors in the manifest."""
    source = packs_root / TOY
    if checker_text is not None:
        (source / "checker.py").write_text(checker_text)
    sha = hashlib.sha256((source / "checker.py").read_bytes()).hexdigest()
    manifest = source / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'sha256 = ""', f'sha256 = "{sha}"\nauthors = ["shipper-1", "shipper-2"]'))
    return sha


def test_start_run_adopts_a_shipped_checker_whose_fixtures_pass(svc, packs_root):
    sha = ship(packs_root)
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))
    assert (run["checker_frozen"], run["shipped_checker_adopted"]) == (True, True)
    (checker,) = svc.ledger.query("Checker")
    assert (checker["sha256"], checker["authors"]) == (sha, ["shipper-1", "shipper-2"])
    # The record says which decision led to the freeze.
    decision = svc.ledger.get("Decision", run["decision_id"])
    assert decision["shipped_checker_adopted"] == checker["id"]
    # The run uses the copy just registered from the project.
    assert svc.ledger.get("Run", run["run_id"])["pack_hash"] == svc.pack(TOY).tree_hash()
    assert svc.pack(TOY).checker_sha256 == sha
    assert svc.request_check(COORD, submitted(svc, run, b"7"))["state"] == "verified"
    again = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start another run"))
    assert (again["checker_frozen"], again["shipped_checker_adopted"]) == (True, False)
    assert len(svc.ledger.query("Checker")) == 1


def test_start_run_does_not_adopt_one_that_fails_a_fixture(svc, packs_root):
    ship(packs_root, ACCEPT_ALL)
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))
    assert (run["checker_frozen"], run["shipped_checker_adopted"]) == (False, False)
    assert "T02" in run["shipped_checker_problem"]
    assert svc.ledger.query("CheckerDraft") == [] and svc.ledger.query("Checker") == []
    assert "shipped_checker_adopted" not in svc.ledger.get("Decision", run["decision_id"])


def test_start_run_refused_when_the_frozen_meaning_changed(svc, packs_root):
    frozen_run(svc)
    registered = svc.pack(TOY).tree_hash()
    manifest = packs_root / TOY / "pack.toml"
    original = manifest.read_text()
    manifest.write_text(original.replace('1 = "unmet"', '1 = "accepted"'))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="raise the target version") as refused:
        svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))
    assert "[checker] exit_codes" in str(refused.value)
    assert svc.ledger.export() == before
    assert svc.pack(TOY).tree_hash() == registered  # the edited copy was not registered

    manifest.write_text(original)
    (packs_root / TOY / "fixtures" / "T01" / "case.toml").write_text(
        'description = "Below the number to beat, described anew"\n'
        'args = ["--beat", "10", "--floor", "3", "--candidate", "{dir}/candidate.txt"]\n'
        "expected_exit = 0\n")
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))
    assert run["checker_frozen"] is True
    stored = svc.ledger.get("Run", run["run_id"])
    assert stored["pack_hash"] == svc.pack(TOY).tree_hash() != registered


def test_start_run_records_its_decision_with_the_run(svc):
    run = svc.start_run(OWNER, TOY, "smoke", "checkpoint", decided("start the run"))
    decision = svc.ledger.get("Decision", run["decision_id"])
    assert (decision["action"], decision["subject"], decision["run_id"]) == (
        "start_run", run["run_id"], run["run_id"])
    assert svc.ledger.get("Run", run["run_id"])["state"] == "open"


def test_each_owner_action_names_its_subject(svc):
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))
    a = svc.submit_checker(CA1, run["target_id"], toy_checker(svc), TOY_COMMAND)
    svc.submit_checker(CA2, run["target_id"], toy_checker(svc, "copy"), TOY_COMMAND)
    frozen = svc.freeze_checker(OWNER, run["target_id"], a["draft_id"], decided("freeze A"))
    branch = open_branch(svc, run)
    approved = svc.approve_branch(OWNER, branch, decided("approve the branch"))
    mode = svc.set_mode(OWNER, run["run_id"], "hands_on", decided("work step by step"))
    subjects = {svc.ledger.get("Decision", out["decision_id"])["action"]:
                svc.ledger.get("Decision", out["decision_id"])["subject"]
                for out in (frozen, approved, mode)}
    assert subjects == {"freeze_checker": run["target_id"], "approve_branch": branch,
                        "set_mode": run["run_id"]}
    assert {d["run_id"] for d in svc.ledger.query("Decision")} == {run["run_id"]}


def test_decisions_replay(svc, tmp_path):
    toy_run(svc)
    decisions = svc.ledger.query("Decision")
    assert [d["action"] for d in decisions] == ["start_run", "freeze_checker", "set_mode",
                                                "accept_result", "accept_result", "end_run"]
    fresh = FileLedger(tmp_path / "audit")
    fresh.replay(svc.ledger.export())
    assert fresh.query("Decision") == decisions
    assert fresh.query("Run") == svc.ledger.query("Run")
