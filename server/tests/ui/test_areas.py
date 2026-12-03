"""(UI) The statistics over the project's cases."""
from arf import figures
from arf.ui import areas, views
from arf.ui.record import Record
from arf.ledger.interface import ATTEMPT_STATES
from arf.service import SERVICE
from arf.ui import case
from helpers import COORD, W1, add_pack, claimed, frozen_run, review_run, toy_run
from make_demo import hidden_run, verified_run


def record_of(svc):
    return Record.from_events(svc.ledger.export())


def stats(svc, **kwargs):
    return areas.statistics(record_of(svc), svc._run_pack, **kwargs)


def row(result, pack="toy-pack"):
    return next(r for r in result["packs"] if r["pack"] == pack)


def test_statistics_has_one_row_per_pack_and_a_total(svc):
    toy_run(svc)
    review_run(svc)
    result = stats(svc)
    assert set(result) == {"packs", "total", "roles", "hidden"}
    (only,) = result["packs"]
    assert only["pack"] == "toy-pack" and only["cases"] == 2 and only["running"] == 1
    assert only["accepted"] == 3 and only["defects"] == 1 and only["dead_ends"] == 1
    assert result["total"] == {**only, "pack": None}


def test_a_packs_coverage_joins_its_cases(svc):
    first, second = toy_run(svc), review_run(svc)
    record = record_of(svc)
    triples = []
    for run_id in (first, second):
        run = record.ledger.get("Run", run_id)
        pack = svc._run_pack(run)
        triples.append((pack, run, views.best_of(record.ledger, run, pack)))
    expected = figures.joined_coverage(triples)
    got = row(stats(svc))
    assert (got["covered"], got["instances"]) == (expected["covered"], expected["instances"])
    assert expected == {"covered": 2, "instances": 3}


def test_dead_ends_count_refuted_closed_and_expired_attempts(svc):
    run = frozen_run(svc)
    kept, closed, expired, known = (claimed(svc, run, i) for i in ("i1", "i3", "i1", "i3"))
    assert row(stats(svc))["dead_ends"] == 0
    svc.close_route(W1, closed, "the search space is empty", b"proof bytes")
    svc.ledger.transition(expired, "expired", {}, SERVICE)
    svc.close_attempt(COORD, known, "known", {"source_ref": "a paper"})
    assert row(stats(svc))["dead_ends"] == 2  # known is no dead end
    review_run(svc)  # one refuted attempt, one accepted
    got = row(stats(svc))
    assert got["dead_ends"] == 3 and got["accepted"] == 1 and kept


def test_tokens_are_none_without_usage_and_summed_with_it(svc):
    run = frozen_run(svc)
    claimed(svc, run)
    assert row(stats(svc))["tokens"] is None
    svc.record_usage(run["run_id"], "worker-1", "worker", {"input": 10, "output": 2}, 1.0)
    assert row(stats(svc))["tokens"] == 12
    svc.record_usage(review_run(svc), "worker-2", "worker", {"input": 7}, 1.0)
    assert row(stats(svc))["tokens"] == 19


def test_roles_sum_usage_over_the_counted_runs(svc):
    first = toy_run(svc)
    second = review_run(svc)
    svc.record_usage(second, "worker-1", "worker", {"input": 5, "output": 1}, 2.5)
    want_tokens, want_wall = {}, {}
    for run_id in (first, second):
        used = figures.usage(svc.ledger, run_id)
        for role, kinds in used["tokens"].items():
            for kind, count in kinds.items():
                bucket = want_tokens.setdefault(role, {})
                bucket[kind] = bucket.get(kind, 0) + count
        for role, seconds in used["wall_clock_s"].items():
            want_wall[role] = want_wall.get(role, 0.0) + seconds
    result = stats(svc)
    assert [r["role"] for r in result["roles"]] == sorted(want_tokens)
    assert {r["role"]: r["tokens"] for r in result["roles"]} == want_tokens
    assert {r["role"]: r["wall_clock_s"] for r in result["roles"]} == want_wall
    assert row(result)["agent_time_s"] == sum(want_wall.values())


def test_hidden_runs_are_left_out_unless_asked(svc):
    hidden_run(svc)
    shown = stats(svc)
    assert shown["packs"] == [] and shown["hidden"] == 1 and shown["total"]["cases"] == 0
    brought = stats(svc, include_hidden=True)
    assert row(brought)["cases"] == 1 and brought["hidden"] == 1
    verified_run(svc)
    assert row(stats(svc))["cases"] == 1 and row(stats(svc, include_hidden=True))["cases"] == 2


def test_a_missing_pack_copy_leaves_coverage_none(svc):
    toy_run(svc)
    result = areas.statistics(record_of(svc), lambda run: None)
    got = row(result)
    assert got["covered"] is None and got["instances"] is None and got["cases"] == 1
    assert got["accepted"] == 2 and got["tokens"] > 0
    assert result["total"]["covered"] is None and result["total"]["instances"] is None


def test_first_and_last_activity_span_the_packs_events(svc):
    toy_run(svc)
    record = record_of(svc)
    got = row(stats(svc))
    assert got["first_at"] == record.events[0]["at"] and got["last_at"] == record.events[-1]["at"]
    assert got["first_at"] <= got["last_at"]
    assert stats(svc)["total"]["first_at"] == got["first_at"]


def test_no_runs_gives_no_rows_and_a_zero_total():
    result = areas.statistics(Record.from_events([]), lambda run: None)
    assert result["packs"] == [] and result["roles"] == [] and result["hidden"] == 0
    assert result["total"] == {
        "pack": None, "cases": 0, "running": 0, "covered": 0, "instances": 0, "accepted": 0,
        "dead_ends": 0, "defects": 0, "tokens": None, "agent_time_s": 0,
        "first_at": None, "last_at": None}


def test_dead_ends_are_attempt_states():
    assert set(areas.DEAD_ENDS) <= set(ATTEMPT_STATES)


def test_two_packs_have_their_own_rows_and_a_total_over_them(svc, packs_root):
    add_pack(svc, packs_root, "other-pack")
    toy_run(svc)  # ended, with usage
    review_run(svc, "other-pack")  # open, no usage
    hidden = hidden_run(svc)  # a toy-pack run, last
    record = record_of(svc)

    def span(run_ids):
        times = [e["at"] for e in record.events if case.run_ids(record.ledger, e) & run_ids]
        return min(times), max(times)

    toy_ids = {r["id"] for r in record.ledger.query("Run", pack="toy-pack")}
    other_ids = {r["id"] for r in record.ledger.query("Run", pack="other-pack")}
    result = stats(svc)
    assert [r["pack"] for r in result["packs"]] == ["other-pack", "toy-pack"]
    other, toy = result["packs"]
    assert (other["cases"], other["running"], toy["cases"], toy["running"]) == (1, 1, 1, 0)
    assert (other["first_at"], other["last_at"]) == span(other_ids)
    assert (toy["first_at"], toy["last_at"]) == span(toy_ids - {hidden})
    assert toy["first_at"] < other["first_at"] and toy["last_at"] < other["last_at"]
    with_hidden = row(stats(svc, include_hidden=True))
    assert (with_hidden["first_at"], with_hidden["last_at"]) == span(toy_ids)
    assert with_hidden["last_at"] > toy["last_at"]

    total = result["total"]
    for field in ("cases", "running", "covered", "instances", "accepted", "dead_ends", "defects"):
        assert total[field] == other[field] + toy[field], field
    assert other["tokens"] is None and toy["tokens"] > 0 and total["tokens"] == toy["tokens"]
    assert total["agent_time_s"] == other["agent_time_s"] + toy["agent_time_s"]
    assert (total["first_at"], total["last_at"]) == (toy["first_at"], other["last_at"])

    # A pack copy missing for one pack's run leaves only that row's coverage None, and the total's.
    lost = areas.statistics(record, lambda run: None if run["pack"] == "other-pack"
                            else svc._run_pack(run))
    lost_other, lost_toy = lost["packs"]
    assert lost_other["covered"] is None and lost_toy["covered"] == toy["covered"]
    assert lost["total"]["covered"] is None and lost["total"]["instances"] is None
    assert lost["total"]["tokens"] == toy["tokens"]
