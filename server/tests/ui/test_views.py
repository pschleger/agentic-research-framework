"""(UI) The overview's content: the project line, a summary per case, and
what awaits the owner."""
from arf.ui import views
from arf.ui.record import Record
from helpers import (CA1, COORD, OWNER, TOY_COMMAND, claimed, decided, even_drafts, frozen_run,
                     open_branch, review_run, toy_checker, toy_run)
from make_demo import hidden_run, verified_run


def record_of(svc):
    return Record.from_events(svc.ledger.export())


def summary_of(svc, run_id, pack="same"):
    record = record_of(svc)
    run = record.ledger.get("Run", run_id)
    use = svc._run_pack(run) if pack == "same" else pack
    return record, run, use, views.case_summary(record, run, use)


def test_project_adds_the_last_seq_and_the_problem_to_show():
    status = {"name": "p", "path": "/p", "problem": "instance down", "read_problem": None}
    clean = Record.from_events([])
    assert views.project(status, clean) == {**status, "last_seq": 0, "problem": "instance down"}
    status["read_problem"] = "read failed"
    assert views.project(status, clean)["problem"] == "read failed"
    damaged = Record.from_events([{"seq": 2}])
    assert views.project(status, damaged)["problem"] == damaged.problem


def test_summary_of_an_open_run_agrees_with_run_state(svc):
    run_id = review_run(svc)
    state = svc.run_state(COORD, run_id)
    _, _, pack, s = summary_of(svc, run_id)
    assert (s["score"], s["covered"], s["instances"]) == (
        state["score"], state["covered"], state["instances"])
    assert s["state"] == "open" and s["ended_at"] is None and s["score_name"] == pack.per_instance
    assert s["better"] == pack.better and s["pack_missing"] is False
    assert s["accepted"] == 1 and s["defects"] == 1
    assert s["attempts_by_state"] == {"accepted": 1, "refuted": 1}
    assert s["started_at"] and s["agents_at_work"] == 0


def test_summary_gives_the_attempts_states_in_record_order(svc):
    run_id = review_run(svc)
    _, _, _, s = summary_of(svc, run_id)
    assert s["attempt_states"] == ["refuted", "accepted"]  # as opened, not grouped by state
    claimed(svc, {"run_id": run_id}, "r1")
    _, _, _, s = summary_of(svc, run_id)
    assert s["attempt_states"] == ["refuted", "accepted", "open"]
    assert s["attempts_by_state"] == {"accepted": 1, "refuted": 1, "open": 1}


def test_summary_of_an_ended_run_shows_what_it_recorded(svc):
    run_id = toy_run(svc)
    _, run, _, s = summary_of(svc, run_id)
    assert s["score"] == run["final_score"] and s["ended_at"] and s["agents_at_work"] == 0
    assert (s["covered"], s["instances"]) == (run["covered"], run["instances"])
    assert s["state"] == "ended" and s["ready"] == [] and s["accepted"] == 2
    assert s["tokens"] > 0 and s["started_at"] <= s["ended_at"]


def test_a_verified_best_attempt_is_ready(svc):
    run_id, attempt_id = verified_run(svc)
    _, _, _, s = summary_of(svc, run_id)
    assert [r["kind"] for r in s["ready"]] == ["attempt"] and attempt_id in s["ready"][0]["text"]
    assert s["ready"][0]["id"] == attempt_id and s["attempts_by_state"] == {"verified": 1}


def test_a_draft_without_a_frozen_checker_is_ready(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    assert views.case_summary(record_of(svc), svc.ledger.get("Run", run["run_id"]),
                              None)["ready"] == []
    svc.target_spec(CA1, run["target_id"])
    svc.submit_checker(CA1, run["target_id"], toy_checker(svc), TOY_COMMAND)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert [(r["kind"], r["id"]) for r in s["ready"]] == [("checker", run["target_id"])]
    assert run["target_id"] in s["ready"][0]["text"]


def test_an_unapproved_branch_is_ready(svc):
    run = frozen_run(svc)
    target = open_branch(svc, run)
    even_drafts(svc, target)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert [(r["kind"], r["id"]) for r in s["ready"]] == [("checker", target), ("branch", target)]
    svc.freeze_checker(OWNER, target, svc.ledger.query("CheckerDraft", target_id=target)[0]["id"],
                       decided("freeze it"))
    svc.ledger.approve_target(target, OWNER)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert s["ready"] == []


def test_a_run_with_no_verified_result(svc):
    run = frozen_run(svc)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert s["score"] is None and s["covered"] == 0 and s["attempts_by_state"] == {}
    assert s["ready"] == [] and s["defects"] == 0


def test_a_run_without_usage_has_no_token_count(svc):
    run = frozen_run(svc)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert s["tokens"] is None


def test_a_claimed_attempt_puts_its_agent_at_work(svc):
    run = frozen_run(svc)
    claimed(svc, run)
    _, _, _, s = summary_of(svc, run["run_id"])
    assert s["agents_at_work"] == 1 and s["attempts_by_state"] == {"open": 1}


def test_a_missing_pack_copy_leaves_the_summary_readable(svc):
    run_id, _ = verified_run(svc)
    _, _, _, s = summary_of(svc, run_id, pack=None)
    assert s["pack_missing"] and s["score_name"] is None and s["id"] == run_id
    assert s["better"] is None and s["score"] is None and s["instances"] is None
    assert s["attempts_by_state"] == {"verified": 1}


def test_cases_puts_running_first_and_newest_first(svc):
    ended = toy_run(svc)
    review = review_run(svc)
    open_run, _ = verified_run(svc)
    record = record_of(svc)
    packs = []
    result = views.cases(record, lambda run: packs.append(run["id"]) or svc._run_pack(run))
    assert [c["id"] for c in result["running"]] == [open_run, review]
    assert [c["id"] for c in result["completed"]] == [ended]
    assert len(packs) == 3


def test_a_hidden_run_is_marked_in_its_summary(svc):
    run_id = toy_run(svc)
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    _, _, _, s = summary_of(svc, run_id)
    assert s["hidden"] is True


def test_a_run_without_the_field_is_not_hidden(svc):
    ended = toy_run(svc)
    run = frozen_run(svc)
    for run_id in (ended, run["run_id"]):
        _, record_run, _, s = summary_of(svc, run_id)
        assert "hidden" not in record_run and s["hidden"] is False


def test_cases_keeps_hidden_runs_in_the_list(svc):
    shown = toy_run(svc)
    hidden = hidden_run(svc)
    result = views.cases(record_of(svc), svc._run_pack)
    assert [(c["id"], c["hidden"]) for c in result["completed"]] == [(hidden, True), (shown, False)]


def test_no_runs_gives_empty_lists():
    assert views.cases(Record.from_events([]), lambda run: None) == {"running": [], "completed": []}
