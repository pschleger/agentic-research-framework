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
