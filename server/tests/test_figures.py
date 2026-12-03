from arf import figures
from tests.helpers import COORD, review_run, toy_run


def test_figures_agree_with_run_state(svc):
    run_id = review_run(svc)  # still open
    run = svc.ledger.get("Run", run_id)
    pack = svc.packs.at(run["pack"], run["pack_hash"])
    state = svc.run_state(COORD, run_id)
    best = figures.best(svc.ledger, run, pack)
    assert best == state["best"]
    assert figures.score(pack, best) == state["score"]
    assert figures.coverage(pack, run, best) == {"covered": state["covered"],
                                                 "instances": state["instances"]}


def test_total_tokens_sum_every_role_and_kind_and_are_none_without_usage(svc):
    run_id = toy_run(svc)
    used = figures.usage(svc.ledger, run_id)
    assert figures.total_tokens(used) == sum(
        n for kinds in used["tokens"].values() for n in kinds.values()) > 0
    assert figures.total_tokens({"tokens": {"worker": {"input": 3}, "referee": {
        "input": 1, "output": 2}}, "wall_clock_s": {}}) == 6
    assert figures.total_tokens({"tokens": {"worker": {}}, "wall_clock_s": {"worker": 1.0}}) == 0
    assert figures.total_tokens({"tokens": {}, "wall_clock_s": {}}) is None


def test_score_is_none_without_a_verified_result(svc):
    run_id = toy_run(svc)
    run = svc.ledger.get("Run", run_id)
    pack = svc.packs.at(run["pack"], run["pack_hash"])
    assert figures.score(pack, {}) is None
    assert figures.coverage(pack, run, {})["covered"] == 0


def test_usage_agrees_with_the_service(svc):
    run_id = toy_run(svc)
    assert figures.usage(svc.ledger, run_id) == svc.usage(COORD, run_id)


def test_pack_names_its_score(registry):
    assert registry.current("toy-pack").per_instance == "the integer"


def test_joined_coverage_counts_each_instance_once(svc):
    first = toy_run(svc)
    second = review_run(svc)
    cases = []
    for run_id in (first, first, second):
        run = svc.ledger.get("Run", run_id)
        pack = svc.packs.at(run["pack"], run["pack_hash"])
        cases.append((pack, run, figures.best(svc.ledger, run, pack)))
    assert figures.joined_coverage(cases[:2]) == {"covered": 1, "instances": 2}
    assert figures.joined_coverage(cases) == {"covered": 2, "instances": 3}  # smoke i1, i3; review r1


def test_joined_coverage_over_no_cases_is_zero():
    assert figures.joined_coverage([]) == {"covered": 0, "instances": 0}
