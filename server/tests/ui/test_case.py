"""(UI) The content of one case: result, evidence, path, decisions, cost and
record."""
import copy

import pytest

from arf import units
from arf.ledger import FileLedger
from arf.service import LedgerService
from arf.ui import areas, case
from arf.ui.record import Record
from helpers import (COORD, OWNER, W1, Clock, claimed, decided, desk_run, desk_says, even_drafts,
                     frozen_run,
                     open_branch, proved, review_run, standing_run, submitted, take, toy_run)
from make_demo import (HANDED_BACK, LAPSED, PUBLISHED, STOPPED, WITHDRAWN, hidden_run,
                       verified_run)


@pytest.fixture(scope="module")
def reviewed(service_in, tmp_path_factory):
    """A review run (`review_run`), made once for the module and shared
    read-only: the service and the run's ID."""
    svc = service_in(tmp_path_factory.mktemp("reviewed") / "kept")
    return svc, review_run(svc)


def record_of(svc):
    return Record.from_events(svc.ledger.export())


def case_of(svc, run_id, pack="same", artifact="store"):
    record = record_of(svc)
    run = record.ledger.get("Run", run_id)
    use = svc._run_pack(run) if pack == "same" else pack
    read = svc.ledger.get_artifact if artifact == "store" else artifact
    return case.case(record, run_id, use, read), use


def attempt_entry(c, attempt_id):
    return next(a for p in c["path"] for a in p["attempts"] if a["id"] == attempt_id)


def test_result_has_a_row_for_every_instance_of_the_tier(reviewed):
    svc, run_id = reviewed
    state = svc.run_state(COORD, run_id)
    c, pack = case_of(svc, run_id)
    run = svc.ledger.get("Run", run_id)
    rows = c["result"]["rows"]
    assert [r["instance"] for r in rows] == [i.id for i in pack.instances(run["tier"])]
    assert c["result"]["score_name"] == pack.per_instance
    assert (c["result"]["better"], c["result"]["aggregate"]) == (pack.better, pack.aggregate)
    verified_row = next(r for r in rows if r["instance"] in state["best"])
    inst = verified_row["instance"]
    assert verified_row["score"] == state["best"][inst]["score"]
    assert verified_row["attempt_id"] == state["best"][inst]["attempt_id"]
    assert verified_row["state"] == "accepted" and verified_row["route"] == "route of worker-2"
    assert verified_row["attempt_states"] == {"refuted": 1, "accepted": 1}


def test_instances_nothing_verified_have_no_score_attempt_state_or_route(svc):
    run_id, _ = verified_run(svc)
    c, pack = case_of(svc, run_id)
    rows = c["result"]["rows"]
    assert len(rows) > 1 and [r["instance"] for r in rows][0] == "i1"
    assert rows[0]["state"] == "verified" and rows[0]["score"] == 7
    for row in rows[1:]:
        assert (row["score"], row["attempt_id"], row["state"], row["route"]) == (
            None, None, None, None)
        assert row["attempt_states"] == {}


def test_an_instance_nothing_verified_lists_the_states_of_its_attempts(svc):
    run = frozen_run(svc)
    submitted(svc, run, b"7")
    c, _ = case_of(svc, run["run_id"])
    row = next(r for r in c["result"]["rows"] if r["instance"] == "i1")
    assert row["attempt_id"] is None and row["attempt_states"] == {"candidate": 1}


def test_parameters_are_the_packs_own(reviewed):
    svc, run_id = reviewed
    c, pack = case_of(svc, run_id)
    for row in c["result"]["rows"]:
        assert row["params"] == pack.instance(row["instance"]).params
    assert c["result"]["rows"][0]["params"]


def test_without_the_pack_rows_follow_the_attempts(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id, pack=None)
    assert [r["instance"] for r in c["result"]["rows"]] == ["r1"]
    row = c["result"]["rows"][0]
    assert row["params"] == {} and row["attempt_states"] == {"refuted": 1, "accepted": 1}
    assert c["result"]["score_name"] is None and c["summary"]["pack_missing"] is True


def test_an_ended_run_shows_the_best_it_recorded(svc):
    run_id = toy_run(svc)
    c, _ = case_of(svc, run_id)
    row = next(r for r in c["result"]["rows"] if r["instance"] == "i1")
    assert row["score"] == 6 and row["state"] == "accepted"
    assert c["ready"] == [] and c["summary"]["required_reviews"] == 0


def test_summary_is_the_overviews_with_the_reviews_required(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id)
    assert c["summary"]["id"] == run_id and c["summary"]["required_reviews"] == 2
    assert c["ready"] == c["summary"]["ready"]


def test_evidence_gives_the_chain_behind_a_verified_attempt(reviewed):
    svc, run_id = reviewed
    run = svc.ledger.get("Run", run_id)
    c, _ = case_of(svc, run_id)
    (e,) = c["evidence"]
    assert e["state"] == "accepted" and e["instance"] == "r1" and e["revision"] == 1
    assert e["claim"] == "the integer in the file" and e["author"] == "worker-2"
    assert e["checks"][-1]["verdict"] == "accepted" and e["checks"][-1]["score"] == 6
    assert e["checks"][-1]["exit_code"] == 0 and e["checks"][-1]["at"]
    assert len(e["reviews"]) == run["required_reviews"]
    assert {r["referee_id"] for r in e["reviews"]} == {"referee-1", "referee-2"}
    assert {r["result"] for r in e["reviews"]} == {"pass"}
    assert e["checker"]["sha256"] and e["checker"]["authors"] == ["author-1", "author-2"]
    assert e["checker"]["frozen_at"] and e["checker"]["id"].startswith("checker-")
    assert e["acceptance"]["decision_id"].startswith("decision-") and e["acceptance"]["at"]
    assert e["acceptance"]["standing"] is False
    assert e["candidate"] == {"sha256": e["candidate"]["sha256"], "size": 1, "text": "6",
                              "truncated": False}


def test_a_verified_attempt_has_no_acceptance_yet(svc):
    run_id, attempt_id = verified_run(svc)
    c, _ = case_of(svc, run_id)
    (e,) = c["evidence"]
    assert e["attempt_id"] == attempt_id and e["state"] == "verified"
    assert e["acceptance"] is None and e["checks"][-1]["verdict"] == "accepted"


def test_defects_are_given_on_any_revision(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id)
    refuted = next(a for p in c["path"] for a in p["attempts"] if a["state"] == "refuted")
    assert refuted["why"].startswith("the integer is the trace")
    # the defect belongs to the refuted attempt, which has no evidence entry
    assert [e["attempt_id"] for e in c["evidence"]] == [
        a["id"] for p in c["path"] for a in p["attempts"] if a["state"] == "accepted"]
    flawed_defect = svc.ledger.query("Defect")[0]
    assert flawed_defect["reproduced"] is True


def test_a_checkers_authors_and_a_revised_attempts_defects(svc):
    run = frozen_run(svc)
    first = submitted(svc, run, b"12")
    assert svc.request_check(COORD, first)["verdict"] == "unmet"
    svc.my_brief(W1, first)
    svc.submit_candidate(W1, first, b"6", "revised", "cat candidate")
    assert svc.request_check(COORD, first)["state"] == "verified"
    c, _ = case_of(svc, run["run_id"])
    (e,) = c["evidence"]
    assert e["revision"] == 2 and e["claim"] == "revised"
    assert [k["verdict"] for k in e["checks"]] == ["accepted"]  # the checks of this revision
    timeline = [t["what"] for t in attempt_entry(c, first)["timeline"]]
    assert "revision 2" in timeline and "check: unmet" in timeline


def test_a_long_candidate_is_cut_at_a_thousand_characters(svc):
    run_id, _ = verified_run(svc)
    c, _ = case_of(svc, run_id, artifact=lambda sha: b"7" * 1500)
    cand = c["evidence"][0]["candidate"]
    assert (cand["size"], cand["text"], cand["truncated"]) == (1500, "7" * 1000, True)


def test_candidate_bytes_that_are_not_text_have_no_text(svc):
    run_id, attempt_id = verified_run(svc)
    c, _ = case_of(svc, run_id, artifact=lambda sha: b"\xff\xfe\x00")
    assert c["evidence"][0]["candidate"] == {
        "sha256": c["evidence"][0]["candidate"]["sha256"], "size": 3, "text": None,
        "truncated": False}


def test_candidate_bytes_missing_from_the_store_do_not_fail_the_case(svc):
    run_id, _ = verified_run(svc)

    def gone(sha):
        raise KeyError(sha)

    c, _ = case_of(svc, run_id, artifact=gone)
    cand = c["evidence"][0]["candidate"]
    assert cand == {"sha256": cand["sha256"], "size": None, "text": None, "truncated": False}
    assert cand["sha256"]


def test_path_lists_dead_ends_with_why(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    svc.close_route(W1, attempt, "no progress")
    c, _ = case_of(svc, run["run_id"])
    (group,) = c["path"]
    (closed,) = group["attempts"]
    assert closed["id"] == attempt and closed["state"] == "closed"
    assert closed["why"] == "no progress" and closed["timeline"][0]["what"]
    assert closed["holder"] == "worker-1" and closed["route"] == "direct"
    assert closed["started_at"] and closed["ended_at"] >= closed["started_at"]
    moves = [t for t in closed["timeline"] if t["what"] == "moved to closed"]
    assert moves[0]["detail"] == "no progress"


def test_a_running_attempt_has_no_end_and_no_why(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    c, _ = case_of(svc, run["run_id"])
    entry = attempt_entry(c, attempt)
    assert entry["ended_at"] is None and entry["why"] is None and entry["tokens"] == 0
    assert [t["what"] for t in entry["timeline"]] == ["opened", "claimed by worker-1"]
    assert entry["timeline"][0]["actor"] == {"id": "main-session", "role": "coordinator"}


def test_an_expired_attempt_says_its_timebox_ran_out(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run, timebox_minutes=5)
    svc.clock = lambda: 4e9
    assert svc.expire_due() == [attempt]
    c, _ = case_of(svc, run["run_id"])
    entry = attempt_entry(c, attempt)
    assert entry["state"] == "expired" and entry["ended_at"]
    assert entry["why"] == "the timebox of 5 minutes ran out"


def test_a_refuted_attempt_says_why_and_the_timeline_is_in_order(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id)
    flawed = next(a for p in c["path"] for a in p["attempts"] if a["state"] == "refuted")
    whats = [t["what"] for t in flawed["timeline"]]
    assert whats[:4] == ["opened", "claimed by worker-1", "self-check run", "revision 1"]
    assert "candidate submitted" in whats
    assert "review by referee-1: pass" in whats and "review by referee-2: fail" in whats
    assert "defect filed" in whats and "check: accepted" in whats
    assert whats[-1] == "moved to refuted" and "moved to in review" in whats
    seqs = [t["seq"] for t in flawed["timeline"]]
    assert seqs == sorted(seqs)
    defect = next(t for t in flawed["timeline"] if t["what"] == "defect filed")
    assert defect["detail"] == "the integer is the trace" and defect["record_id"].startswith(
        "defect-")
    assert flawed["ended_at"] and flawed["tokens"] == 0


def test_tokens_of_an_attempt_sum_its_usage(svc):
    run_id = toy_run(svc)
    c, _ = case_of(svc, run_id)
    assert sorted(a["tokens"] for p in c["path"] for a in p["attempts"]) == [0, 12]


def test_a_branch_target_follows_the_scoring_target(svc):
    run = frozen_run(svc)
    target = open_branch(svc, run)
    even_drafts(svc, target)
    c, _ = case_of(svc, run["run_id"])
    assert [p["target"]["role"] for p in c["path"]] == ["scoring", "branch"]
    branch = c["path"][1]["target"]
    assert branch["id"] == target and branch["relation"] == "special_case"
    assert branch["statement"] and branch["state"] and branch["version"]
    assert c["path"][0]["target"]["relation"] is None
    assert c["path"][0]["target"]["state"] == "checker_frozen"
    assert {r["kind"] for r in c["ready"]} == {"checker", "branch"}


def test_decisions_are_given_as_written(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint",
                        {"question": "Shall I <start> it & go?", "answer": "go ahead",
                         "options": ["go ahead", "wait"], "shown": "the plan"})
    c, _ = case_of(svc, run["run_id"])
    first = c["decisions"][0]
    assert first["answer"] == "go ahead" and first["question"] == "Shall I <start> it & go?"
    assert first["options"] == ["go ahead", "wait"] and first["shown"] == "the plan"
    assert first["action"] == "start_run" and first["subject"] == run["run_id"]
    assert first["id"].startswith("decision-") and first["at"]


def test_a_decision_names_the_event_that_recorded_it(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id)
    events = {e["seq"]: e for e in record_of(svc).events}
    for d in c["decisions"]:
        event = events[d["seq"]]
        assert (event["kind"], event["op"], event["id"]) == ("Decision", "create", d["id"])


def test_the_wall_clock_runs_from_the_cases_own_start(tmp_path, registry, packs_root):
    """The scoring target the case shares was made by an earlier case, and
    that does not lengthen it."""
    clock = Clock()
    svc = LedgerService(FileLedger(tmp_path / "timed", clock=clock), registry,
                        project_dir=packs_root.parent)
    first = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start the run"))
    clock.now += 1000
    second = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start another"))
    assert second["target_id"] == first["target_id"]
    clock.now += 5
    svc.log_message(second["run_id"], "owner", "main-session", b"Find a small integer.")
    clock.now += 60
    svc.log_message(first["run_id"], "owner", "main-session", b"And here.")
    c, _ = case_of(svc, second["run_id"])
    assert c["cost"]["wall_clock_s"] == 5
    assert case_of(svc, first["run_id"])[0]["cost"]["wall_clock_s"] == 1065


def test_decisions_come_in_order_and_belong_to_the_run(svc):
    first = review_run(svc)
    other = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start another"))
    c, _ = case_of(svc, first)
    assert [d["action"] for d in c["decisions"]] == ["start_run", "freeze_checker",
                                                     "accept_result"]
    assert [d["id"] for d in c["decisions"]] == sorted(d["id"] for d in c["decisions"])
    assert all(d["subject"] != other["run_id"] for d in c["decisions"])


def test_cost_agrees_with_usage(svc):
    run_id = toy_run(svc)
    c, _ = case_of(svc, run_id)
    assert {r: {k: v for k, v in t.items() if k != "wall_clock_s"}
            for r, t in c["cost"]["by_role"].items()} == svc.usage(COORD, run_id)["tokens"]
    assert c["cost"]["by_role"]["worker"]["wall_clock_s"] == 1.0
    made = [{"id": e["id"], "seq": e["seq"]} for e in record_of(svc).events
            if e["kind"] == "Usage" and e["op"] == "create"]
    assert len(made) == 1
    assert c["cost"]["by_agent"] == [{"agent_id": "worker-1", "role": "worker",
                                      "tokens": {"input": 10, "output": 2},
                                      "wall_clock_s": 1.0, "usage": made}]
    assert c["cost"]["agent_time_s"] == 1.0
    assert isinstance(c["cost"]["wall_clock_s"], int) and c["cost"]["wall_clock_s"] >= 0


def test_an_agents_cost_names_the_usage_records_it_sums_in_record_order(svc):
    run_id = toy_run(svc)
    svc.record_usage(run_id, "worker-1", "worker", {"input": 5}, 2.0)
    c, _ = case_of(svc, run_id)
    events = {e["seq"]: e for e in record_of(svc).events}
    (agent,) = c["cost"]["by_agent"]
    assert agent["tokens"] == {"input": 15, "output": 2}
    assert len(agent["usage"]) == 2
    assert [u["seq"] for u in agent["usage"]] == sorted(u["seq"] for u in agent["usage"])
    for u in agent["usage"]:
        event = events[u["seq"]]
        assert (event["kind"], event["op"], event["id"]) == ("Usage", "create", u["id"])


def test_cost_of_a_run_without_usage_is_empty(svc):
    run_id, _ = verified_run(svc)
    c, _ = case_of(svc, run_id)
    assert c["cost"]["by_role"] == {} and c["cost"]["by_agent"] == []
    assert c["cost"]["agent_time_s"] == 0


def test_an_unknown_run_is_a_key_error(reviewed):
    svc, _ = reviewed
    with pytest.raises(KeyError):
        case.case(record_of(svc), "run-999999", None, svc.ledger.get_artifact)


def test_text_is_given_as_written(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    svc.submit_candidate(W1, attempt, b"7", "<b>19</b> & more", "cat candidate",
                         notes="<i>why</i>")
    svc.request_check(COORD, attempt)
    c, _ = case_of(svc, run["run_id"])
    assert c["evidence"][0]["claim"] == "<b>19</b> & more"
    revision = next(t for t in attempt_entry(c, attempt)["timeline"]
                    if t["what"] == "revision 1")
    assert "<b>19</b> & more" in revision["detail"] and "<i>why</i>" in revision["detail"]


def test_the_record_section_gives_the_first_page_of_events(reviewed):
    svc, run_id = reviewed
    c, _ = case_of(svc, run_id)
    rec = record_of(svc)
    assert c["record"]["last_seq"] == rec.last_seq and c["record"]["problem"] is None
    assert c["record"]["events"] == case.events(rec, run_id=run_id)


def test_a_damaged_log_still_gives_the_case(reviewed):
    svc, run_id = reviewed
    events = svc.ledger.export()
    events[30] = {**events[30], "at": "tampered"}  # event 32 no longer chains to 33
    rec = Record.from_events(events)
    assert rec.problem and rec.last_seq < len(events)
    c = case.case(rec, run_id, svc._run_pack(rec.ledger.get("Run", run_id)),
                  svc.ledger.get_artifact)
    assert c["record"]["problem"] and c["summary"]["id"] == run_id
    assert c["record"]["last_seq"] == rec.last_seq


def test_events_are_paged(reviewed):
    svc, _ = reviewed
    rec = record_of(svc)
    page = case.events(rec, limit=3)
    assert len(page["events"]) == 3 and page["more"] and page["events"][0]["seq"] == rec.last_seq
    assert page["last_seq"] == rec.last_seq
    older = case.events(rec, before=page["events"][-1]["seq"], limit=3)
    assert older["events"][0]["seq"] == rec.last_seq - 3
    assert [e["seq"] for e in case.events(rec, after=rec.last_seq - 2)["events"]] == [
        rec.last_seq - 1, rec.last_seq]
    assert case.events(rec, after=rec.last_seq) == {"events": [], "last_seq": rec.last_seq,
                                                    "more": False, "runs": {}}


def test_a_page_ends_at_the_oldest_event(reviewed):
    svc, _ = reviewed
    rec = record_of(svc)
    last = case.events(rec, before=4, limit=10)
    assert [e["seq"] for e in last["events"]] == [3, 2, 1] and last["more"] is False
    assert case.events(rec, before=1) == {"events": [], "last_seq": rec.last_seq,
                                          "more": False, "runs": {}}


def test_events_are_never_unbounded(reviewed):
    svc, _ = reviewed
    rec = record_of(svc)
    big = Record(rec.events * 5, rec.ledger, None)  # 5 x the log, to pass 200
    assert len(case.events(big)["events"]) == 200 and case.events(big)["more"] is True
    assert len(case.events(big, after=1)["events"]) == 200


def test_an_event_is_given_whole(reviewed):
    svc, _ = reviewed
    rec = record_of(svc)
    page = case.events(rec, limit=rec.last_seq)
    assert page["events"] == list(reversed(rec.events))


def test_events_of_one_run_only(svc):
    first = review_run(svc)
    second, _ = verified_run(svc)
    rec = record_of(svc)
    mine = case.events(rec, run_id=second, limit=1000)["events"]
    theirs = case.events(rec, run_id=first, limit=1000)["events"]
    assert mine and theirs
    assert all(second in case.run_ids(rec.ledger, e) for e in mine)
    assert all(first in case.run_ids(rec.ledger, e) for e in theirs)
    attempts_first = {a["id"] for a in rec.ledger.query("Attempt", run_id=first)}
    assert attempts_first <= {e["id"] for e in theirs}
    assert not attempts_first & {e["id"] for e in mine}
    shared = {e["seq"] for e in mine} & {e["seq"] for e in theirs}
    assert 1 in shared  # the scoring target is named by both runs
    assert [e["seq"] for e in mine] == sorted((e["seq"] for e in mine), reverse=True)


def test_run_ids_follow_the_record_an_event_changed(svc):
    first = review_run(svc)
    second, attempt = verified_run(svc)
    svc.record_usage(second, "worker-1", "worker", {"input": 10, "output": 2}, 1.0, attempt)
    rec = record_of(svc)
    ledger = rec.ledger
    target = ledger.get("Run", first)["scoring_target_id"]
    first_event = {}
    for e in rec.events:
        first_event.setdefault((e["kind"], e["id"]), e)
    assert case.run_ids(ledger, first_event[("Run", first)]) == {first}
    assert case.run_ids(ledger, first_event[("Attempt", attempt)]) == {second}
    assert case.run_ids(ledger, first_event[("Target", target)]) == {first, second}
    draft = next(e for e in rec.events if e["kind"] == "CheckerDraft")
    assert case.run_ids(ledger, draft) == {first, second}
    freeze = next(e for e in rec.events if e["op"] == "freeze_checker")
    assert case.run_ids(ledger, freeze) == {first, second}
    usage = next(e for e in rec.events if e["kind"] == "Usage")
    assert case.run_ids(ledger, usage) == {second}
    for kind in ("Artifact", "CheckRun", "Review", "Message", "Decision"):
        event = next(e for e in reversed(rec.events) if e["kind"] == kind)
        owner = ledger.get(kind, event["id"])
        run = owner.get("run_id") or ledger.get("Attempt", owner["attempt_id"])["run_id"]
        assert case.run_ids(ledger, event) == {run}


def test_a_branch_target_and_its_records_belong_to_its_run_alone(svc):
    run = frozen_run(svc)
    other = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start another"))
    target = open_branch(svc, run)
    even_drafts(svc, target)
    rec = record_of(svc)
    for e in rec.events:
        if e["id"] == target or e.get("data", {}).get("target_id") == target:
            assert case.run_ids(rec.ledger, e) == {run["run_id"]}
    assert other["run_id"] not in {r for e in rec.events if e["id"] == target
                                   for r in case.run_ids(rec.ledger, e)}


def test_a_record_the_ledger_does_not_hold_belongs_to_no_run(reviewed):
    svc, _ = reviewed
    rec = record_of(svc)
    assert case.run_ids(rec.ledger, {"kind": "Attempt", "id": "attempt-999999", "seq": 1}) == set()


def test_artifact_head():
    assert case.artifact_head(b"x" * 5000, 1000) == {"size": 5000, "text": "x" * 1000,
                                                     "truncated": True}
    assert case.artifact_head(b"\xff\xfe\x00", 1000) == {"size": 3, "text": None,
                                                         "truncated": False}


def test_an_artifact_head_cuts_between_characters_and_decodes_no_binary():
    text = "é" * 600  # 1200 bytes
    assert case.artifact_head(text.encode(), 1000) == {"size": 1200, "text": "é" * 600,
                                                      "truncated": False}
    four = "𝄞" * 1001  # a four-byte character each
    head = case.artifact_head(four.encode(), 1000)
    assert head == {"size": 4004, "text": "𝄞" * 1000, "truncated": True}
    assert case.artifact_head(b"abc", 1000) == {"size": 3, "text": "abc", "truncated": False}
    assert case.artifact_head(b"", 10) == {"size": 0, "text": "", "truncated": False}
    assert case.artifact_head(b"ab\x00cd", 10)["text"] is None
    assert case.artifact_head(b"\x89PNG\r\n\x1a\n" + b"\xff" * 20, 10)["text"] is None
    assert case.artifact_head(b"abcdef", None) == {"size": 6, "text": "abcdef",
                                                   "truncated": False}
    assert case.artifact_head(b"abcdef", 3) == {"size": 6, "text": "abc", "truncated": True}


def test_the_case_does_not_change_the_record(reviewed):
    svc, run_id = reviewed
    rec = record_of(svc)
    before = copy.deepcopy(rec.events)
    case.case(rec, run_id, svc._run_pack(rec.ledger.get("Run", run_id)), svc.ledger.get_artifact)
    assert rec.events == before


def _two_runs(svc):
    first, _ = verified_run(svc)
    second, _ = verified_run(svc)
    return first, second


def test_events_name_the_runs_they_belong_to(svc):
    first, second = _two_runs(svc)
    page = case.events(record_of(svc))
    assert page["events"]
    assert all(str(e["seq"]) in page["runs"] for e in page["events"])
    target = svc.ledger.get("Run", first)["scoring_target_id"]
    create = next(e for e in page["events"] if e["kind"] == "Target" and e["id"] == target)
    assert page["runs"][str(create["seq"])] == sorted([first, second])
    run_create = next(e for e in page["events"] if e["kind"] == "Run" and e["id"] == first)
    assert page["runs"][str(run_create["seq"])] == [first]


def test_skip_hidden_leaves_out_events_of_hidden_runs_only(svc):
    shown, _ = verified_run(svc)
    hidden = hidden_run(svc)
    orphan = svc.ledger.create("Decision", {  # a record of no case
        "run_id": None, "action": "freeze_checker", "question": "q", "answer": "a",
        "subject": "nothing-000001"}, OWNER)
    page = case.events(record_of(svc), skip_hidden=True, limit=10000)
    full = case.events(record_of(svc), limit=10000)
    assert len(page["events"]) < len(full["events"])
    for e in page["events"]:
        runs = page["runs"][str(e["seq"])]
        assert not runs or shown in runs or hidden not in runs
        assert runs != [hidden]
    assert [e["id"] for e in page["events"] if page["runs"][str(e["seq"])] == []] == [orphan]
    assert any(e["kind"] == "Target" and len(page["runs"][str(e["seq"])]) == 2 for e in page["events"])
    assert not any(e["kind"] == "Run" and e["id"] == hidden for e in page["events"])


def test_skip_hidden_pages_like_the_run_filter(svc):
    verified_run(svc)
    hidden_run(svc)
    record = record_of(svc)
    everything = case.events(record, skip_hidden=True, limit=10000)["events"]
    assert len(everything) > 4
    seen, before, page = [], None, None
    while True:
        page = case.events(record, before=before, limit=2, skip_hidden=True)
        seen += [e["seq"] for e in page["events"]]
        if not page["more"]:
            break
        assert len(page["events"]) == 2
        before = page["events"][-1]["seq"]
    assert seen == [e["seq"] for e in everything]


def test_skip_hidden_with_run_id_of_a_hidden_run_returns_its_events(svc):
    hidden = hidden_run(svc)
    page = case.events(record_of(svc), run_id=hidden, skip_hidden=True)
    assert page["events"] and all(hidden in page["runs"][str(e["seq"])] for e in page["events"])


def test_a_sourced_runs_result_rows_are_its_units(svc_desk):
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1", n="8")
    attempt = svc_desk.open_attempt(COORD, run["run_id"], "u-1", "direct", "Prove it.")
    svc_desk.my_brief(W1, attempt)
    svc_desk.submit_candidate(W1, attempt, b"7", "seven", "cat candidate")
    assert svc_desk.request_check(COORD, attempt)["state"] == "verified"
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "other")
    take(svc_desk, run, "u-2", n="12")
    c, _ = case_of(svc_desk, run["run_id"])
    rows = c["result"]["rows"]
    assert [(r["instance"], r["params"]) for r in rows] == [("u-1", {"n": "8"}),
                                                           ("u-2", {"n": "12"})]
    assert (rows[0]["score"], rows[0]["attempt_id"], rows[0]["state"]) == (7, attempt, "verified")
    assert rows[1]["score"] is None and rows[1]["attempt_states"] == {}
    assert (c["summary"]["covered"], c["summary"]["instances"]) == (1, 2)
    record = record_of(svc_desk)
    stats = areas.statistics(record, svc_desk._run_pack)
    (desk,) = [r for r in stats["packs"] if r["pack"] == "desk-pack"]
    assert (desk["covered"], desk["instances"]) == (1, 2)


def demo_case(project, run_id):
    record = project.record()
    run = record.ledger.get("Run", run_id)
    return case.case(record, run_id, project.pack(run), project.artifact), record


def test_a_sourced_runs_rows_carry_their_units_state_reason_and_publication(unit_demo):
    project, runs = unit_demo
    c, record = demo_case(project, runs["units"])
    rows = c["result"]["rows"]
    assert [(r["instance"], r["unit_state"], r["reason"]) for r in rows] == [
        ("u-1", "published", None), ("u-2", "handed_back", HANDED_BACK),
        ("u-3", "withdrawn", WITHDRAWN), ("u-4", "lapsed", LAPSED), ("u-5", "held", None)]
    published = record.ledger.get("Attempt", rows[0]["attempt_id"])["publication"]
    assert rows[0]["publication"] == {"reference": PUBLISHED, "at": published["at"]}
    assert rows[0]["state"] == "accepted"
    assert [r["publication"] for r in rows[1:]] == [None] * 4
    assert rows[4]["attempt_states"] == {"open": 1}


def test_a_sourced_runs_summary_carries_its_unit_counts_and_whether_it_stopped(unit_demo):
    project, runs = unit_demo
    c, _ = demo_case(project, runs["units"])
    assert c["summary"]["units"] == {"taken": 5, "verified": 1, "published": 1,
                                     "handed_back": 1, "withdrawn": 1, "lapsed": 1}
    assert c["summary"]["stopped"] is None
    stopped, _ = demo_case(project, runs["stopped"])
    assert stopped["summary"]["stopped"] == STOPPED
    assert stopped["summary"]["units"]["withdrawn"] == stopped["summary"]["units"]["taken"] == 1
    (row,) = stopped["result"]["rows"]
    assert (row["unit_state"], row["reason"]) == ("withdrawn", STOPPED)


def test_a_runs_summary_names_the_decision_that_carries_its_standing_acceptance(unit_demo):
    project, runs = unit_demo
    c, record = demo_case(project, runs["units"])
    (decision,) = record.ledger.query("Decision", run_id=runs["units"], action="start_run")
    assert c["summary"]["standing_acceptance"] == decision["id"]
    listed, _ = demo_case(project, runs["review"])
    assert listed["summary"]["standing_acceptance"] is None


def test_a_listed_runs_rows_and_summary_carry_no_units(unit_demo):
    project, runs = unit_demo
    c, _ = demo_case(project, runs["review"])
    assert c["summary"]["units"] is None and c["summary"]["stopped"] is None
    for row in c["result"]["rows"]:
        assert not {"unit_state", "reason", "publication"} & set(row)


def test_a_publication_without_a_reference_is_given_without_one(svc_desk):
    run = standing_run(svc_desk)
    attempt, checked = proved(svc_desk, run, "u-1", b"7")
    assert checked["state"] == "accepted"
    c, _ = case_of(svc_desk, run["run_id"])
    (row,) = c["result"]["rows"]
    at = svc_desk.ledger.get("Attempt", attempt)["publication"]["at"]
    assert (row["unit_state"], row["publication"]) == ("held", {"reference": None, "at": at})


def test_a_result_accepted_under_the_standing_decision_names_that_decision(unit_demo):
    project, runs = unit_demo
    c, record = demo_case(project, runs["units"])
    (e,) = c["evidence"]
    (standing,) = record.ledger.query("Decision", run_id=runs["units"], action="start_run")
    accepted = next(ev for ev in record.events
                    if ev["id"] == e["attempt_id"] and ev.get("to") == "accepted")
    assert e["acceptance"] == {"decision_id": standing["id"], "at": accepted["at"],
                               "standing": True}


def test_a_run_stopped_without_a_reason_is_still_given_as_stopped(svc_desk):
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    desk_says(svc_desk, beat=[{"print": {"lease": "stop", "reason": ""}}])
    units.beat(svc_desk, units.held(svc_desk.ledger, run["run_id"]))
    c, _ = case_of(svc_desk, run["run_id"])
    assert c["summary"]["stopped"] == ""
