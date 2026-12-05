"""(UI) The statistics over the project's cases."""
import itertools
import shutil
from pathlib import Path

from arf import figures, holdings
from arf.ui import areas, views
from arf.ui.record import Record
from arf.ui.source import UiProject
from arf.ledger.interface import ATTEMPT_STATES
from arf.service import SERVICE
from arf.ui import case
from helpers import (COORD, OWNER, W1, add_pack, claimed, desk_run, frozen_run, proved,
                     review_run, standing_run, take, toy_run)
from make_demo import PUBLISHED, hidden_run, make_demo, verified_run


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
    expected = figures.joined_coverage(record.ledger, triples)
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


def test_agent_time_is_none_without_usage_and_summed_with_it(svc):
    run = frozen_run(svc)
    claimed(svc, run)
    result = stats(svc)
    assert row(result)["agent_time_s"] is None and result["total"]["agent_time_s"] is None
    svc.record_usage(run["run_id"], "worker-1", "worker", {"input": 1}, 2.5)
    result = stats(svc)
    assert row(result)["agent_time_s"] == 2.5 and result["total"]["agent_time_s"] == 2.5
    svc.record_usage(run["run_id"], "worker-1", "worker", {"input": 1}, 0.0)
    assert row(stats(svc))["agent_time_s"] == 2.5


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


def test_a_decision_with_no_run_counts_in_its_packs_activity(svc, packs_root):
    svc.ledger.clock = itertools.count(1_800_000_000).__next__  # one second per event
    run = frozen_run(svc)
    claimed(svc, run)
    made = svc.ledger.create("Decision", {
        "run_id": None, "action": "freeze_checker", "question": "q", "answer": "a",
        "subject": run["target_id"]}, OWNER)
    record = record_of(svc)
    last = record.events[-1]
    assert (last["kind"], last["id"]) == ("Decision", made)
    assert case.run_ids(record.ledger, last) == set()
    got = row(areas.statistics(record, svc._run_pack))
    held = only_pack(areas.instance(record, UiProject(packs_root.parent)))
    assert got["last_at"] == held["last_at"] == last["at"]
    assert got["first_at"] == record.events[0]["at"]


def test_no_runs_gives_no_rows_and_a_zero_total():
    result = areas.statistics(Record.from_events([]), lambda run: None)
    assert result["packs"] == [] and result["roles"] == [] and result["hidden"] == 0
    assert result["total"] == {
        "pack": None, "cases": 0, "running": 0, "covered": 0, "instances": 0, "accepted": 0,
        "dead_ends": 0, "defects": 0, "tokens": None, "agent_time_s": None,
        "first_at": None, "last_at": None, "units": None}


def test_dead_ends_are_attempt_states():
    assert set(areas.DEAD_ENDS) <= set(ATTEMPT_STATES)


def test_two_packs_have_their_own_rows_and_a_total_over_them(svc, packs_root):
    svc.ledger.clock = itertools.count(1_800_000_000).__next__  # one second per event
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
    assert other["agent_time_s"] is None and total["agent_time_s"] == toy["agent_time_s"] > 0
    assert (total["first_at"], total["last_at"]) == (toy["first_at"], other["last_at"])

    # A pack copy missing for one pack's run leaves only that row's coverage None, and the total's.
    lost = areas.statistics(record, lambda run: None if run["pack"] == "other-pack"
                            else svc._run_pack(run))
    lost_other, lost_toy = lost["packs"]
    assert lost_other["covered"] is None and lost_toy["covered"] == toy["covered"]
    assert lost["total"]["covered"] is None and lost["total"]["instances"] is None
    assert lost["total"]["tokens"] == toy["tokens"]


# ---- the instance ------------------------------------------------------------
def held(root):
    project = UiProject(root)
    return project, areas.instance(project.record(), project)


def only_pack(result, name="toy-pack"):
    return next(p for p in result["packs"] if p["pack"] == name)


def test_instance_lists_each_pack_with_its_cases(demo):
    root, runs = demo
    project, result = held(root)
    assert set(result) == {"project", "packs"}
    assert result["project"]["store"] == "file" and result["project"]["problem"] is None
    assert result["project"]["last_seq"] == project.record().last_seq
    assert result["project"]["ports"] is None and result["project"]["instance"] is None
    (pack,) = result["packs"]
    assert pack["pack"] == "toy-pack" and pack["source"] is True and pack["cases"] == 3
    assert pack["running"] == 2 and pack["hidden"] == 0
    assert {r["id"] for r in pack["runs"]} == set(runs.values())
    ended = next(r for r in pack["runs"] if r["id"] == runs["ended"])
    assert ended["state"] == "ended" and ended["ended_at"] and ended["hidden"] is False
    assert ended["events"] > 0 and ended["tier"]
    assert pack["last_at"] == project.record().events[-1]["at"]


def test_a_packs_event_count_matches_its_events(demo):
    root, _ = demo
    project, result = held(root)
    record = project.record()
    pack = only_pack(result)
    records = holdings.pack_records(record.ledger, "toy-pack")
    assert pack["events"] == len(holdings.pack_events(record.events, records))


def test_record_counts_by_kind_match_pack_records(demo):
    root, _ = demo
    project, result = held(root)
    records = holdings.pack_records(project.record().ledger, "toy-pack")
    got = only_pack(result)["records"]
    assert got == {k: len(v) for k, v in records.items() if v}
    assert all(n > 0 for n in got.values()) and "Run" in got


def test_hidden_cases_are_always_listed_and_marked(tmp_path):
    root = tmp_path / "demo"
    runs = make_demo(root, hidden=True)
    _, result = held(root)
    pack = only_pack(result)
    by_id = {r["id"]: r for r in pack["runs"]}
    assert pack["cases"] == 4 and pack["hidden"] == 1
    assert by_id[runs["hidden"]]["hidden"] is True
    assert all(not r["hidden"] for i, r in by_id.items() if i != runs["hidden"])


def test_artifacts_named_by_two_packs_are_counted_as_shared(svc, packs_root):
    add_pack(svc, packs_root, "other-pack")
    toy_run(svc)
    review_run(svc, "other-pack")
    root = packs_root.parent
    record = record_of(svc)
    named = {n: holdings.named_hashes(holdings.pack_records(record.ledger, n))
             for n in ("toy-pack", "other-pack")}
    common = named["toy-pack"] & named["other-pack"]
    assert common, "the two packs hold the same checker bytes"
    for sha in named["toy-pack"] | named["other-pack"]:
        path = root / ".arf" / "artifacts" / sha[:2] / sha
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 10)
    result = areas.instance(record, UiProject(root))
    for name in named:
        got = only_pack(result, name)
        assert got["artifacts"] == len(named[name])
        assert got["shared_artifacts"] == len(common)
        assert got["artifacts_bytes"] == 10 * len(named[name])
    # a named hash without a file is not counted
    sha = next(iter(common))
    (root / ".arf" / "artifacts" / sha[:2] / sha).unlink()
    again = areas.instance(record, UiProject(root))
    assert only_pack(again)["artifacts"] == len(named["toy-pack"]) - 1
    assert only_pack(again)["shared_artifacts"] == len(common) - 1


def test_a_missing_pack_source_is_reported(demo):
    root, _ = demo
    shutil.rmtree(root / "packs" / "toy-pack")
    _, result = held(root)
    pack = only_pack(result)
    assert pack["source"] is False and pack["source_bytes"] is None and pack["cases"] == 3


def test_sizes_cover_the_record_the_artifacts_and_the_pack_copies(demo):
    root, runs = demo
    run_dir = root / "runs" / runs["ended"]
    run_dir.mkdir(parents=True)
    (run_dir / "report.md").write_bytes(b"12345")
    _, result = held(root)
    head, pack = result["project"], only_pack(result)
    assert head["record_bytes"] > 0 and head["artifacts_bytes"] > 0 and head["packs_bytes"] > 0
    assert pack["source_bytes"] > 0 and pack["artifacts"] > 0 and pack["artifacts_bytes"] > 0
    assert pack["runs_bytes"] == 5
    by_id = {r["id"]: r for r in pack["runs"]}
    assert by_id[runs["ended"]]["runs_bytes"] == 5 and by_id[runs["open"]]["runs_bytes"] is None


def test_a_project_without_a_record_has_no_packs(tmp_path):
    _, result = held(tmp_path)
    assert result["packs"] == [] and result["project"]["store"] is None
    assert result["project"]["last_seq"] == 0 and result["project"]["record_bytes"] is None


def test_instance_does_not_summarise_each_case(demo, monkeypatch):
    root, runs = demo

    def refuse(*args, **kwargs):
        raise AssertionError("case_summary is not needed here")
    monkeypatch.setattr(views, "case_summary", refuse)
    _, result = held(root)
    by_id = {r["id"]: r for r in only_pack(result)["runs"]}
    assert by_id[runs["ended"]]["ended_at"] and by_id[runs["open"]]["ended_at"] is None


def test_a_linked_artifact_is_not_counted(svc, packs_root):
    toy_run(svc)
    root = packs_root.parent
    record = record_of(svc)
    shas = sorted(holdings.named_hashes(holdings.pack_records(record.ledger, "toy-pack")))
    assert len(shas) >= 2
    for sha in shas:
        path = root / ".arf" / "artifacts" / sha[:2] / sha
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 4)
    first = root / ".arf" / "artifacts" / shas[0][:2] / shas[0]
    target = root / "elsewhere"
    target.write_bytes(b"y")
    first.unlink()
    first.symlink_to(target)
    got = only_pack(areas.instance(record, UiProject(root)))
    assert got["artifacts"] == len(shas) - 1
    assert got["artifacts_bytes"] == 4 * (len(shas) - 1)


# ---- values a sound record would not hold --------------------------------------
def watched(root):
    """A project whose `disk` notes every path it is asked to measure."""
    project, seen = UiProject(root), []
    real = project.disk
    project.disk = lambda path: seen.append(Path(path)) or real(path)
    return project, seen


def sound(root, path):
    """Whether `path` is one the instance may measure: the record, the
    artifacts and the pack copies, one pack's source, one case's files, or one
    artifact under its hash."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    if parts in {(".arf", "ledger"), (".arf", "artifacts"), (".arf", "packs")}:
        return True
    if len(parts) == 2 and parts[0] in ("packs", "runs"):
        return parts[1] not in ("", ".", "..")
    return (len(parts) == 4 and parts[:2] == (".arf", "artifacts")
            and holdings.HASH.fullmatch(parts[3]) is not None and parts[2] == parts[3][:2])


def test_a_run_id_that_is_not_a_name_gives_no_path(svc, packs_root):
    root = packs_root.parent
    run_id = toy_run(svc)
    record = record_of(svc)
    runs = record.ledger._entities["Run"]  # a damaged record: the ledger would refuse this ID
    runs["../packs"] = {**runs.pop(run_id), "id": "../packs"}
    project, seen = watched(root)
    pack = only_pack(areas.instance(record, project))
    (got,) = pack["runs"]
    assert got["id"] == "../packs" and got["runs_bytes"] is None and pack["runs_bytes"] is None
    assert seen and all(sound(root, p) for p in seen), seen


def test_a_pack_name_that_is_not_a_name_gives_no_path(svc, packs_root):
    root = packs_root.parent
    (root / "packs" / "a" / "b").mkdir(parents=True)
    toy_run(svc)
    for bad in ("..", "a/b"):
        record = record_of(svc)
        for kind in ("Run", "Target"):
            for stored in record.ledger._entities[kind].values():
                stored["pack"] = bad
        project, seen = watched(root)
        pack = only_pack(areas.instance(record, project), bad)
        assert pack["source"] is False and pack["source_bytes"] is None, bad
        assert pack["cases"] == 1 and pack["records"]["Run"] == 1, bad
        assert all(sound(root, p) for p in seen), (bad, seen)


def test_a_hash_that_is_not_a_hash_is_neither_measured_nor_counted(svc, packs_root):
    root = packs_root.parent
    toy_run(svc)
    record = record_of(svc)
    shas = sorted(holdings.named_hashes(holdings.pack_records(record.ledger, "toy-pack")))
    for sha in shas:
        path = root / ".arf" / "artifacts" / sha[:2] / sha
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(b"x" * 3)
    (root / "x").write_bytes(b"y")
    artifacts = list(record.ledger._entities["Artifact"].values())
    artifacts[0]["sha256"] = "/etc/hosts"
    artifacts[1]["sha256"] = "../x"
    named = holdings.named_hashes(holdings.pack_records(record.ledger, "toy-pack"))
    assert "/etc/hosts" not in named and "../x" not in named
    project, seen = watched(root)
    pack = only_pack(areas.instance(record, project))
    assert pack["artifacts"] == len(named) and pack["artifacts_bytes"] == 3 * len(named)
    assert all(sound(root, p) for p in seen), seen


def test_a_record_holding_a_removal_event_reads_without_a_problem(svc, packs_root):
    toy_run(svc)
    svc.ledger.pack_removed("gone", {"runs": [], "targets": [], "events": 0, "records": {}},
                            {"question": "q", "answer": "a"}, 900, {"t": ["m"]}, OWNER)
    events = svc.ledger.export()
    record = Record.from_events(events)
    assert record.problem is None and record.last_seq == len(events)
    page = case.events(record)
    first = page["events"][0]
    assert first["op"] == "remove_pack" and page["runs"][str(first["seq"])] == []
    assert case.run_ids(record.ledger, first) == set()
    assert row(areas.statistics(record, svc._run_pack))["pack"] == "toy-pack"
    result = areas.instance(record, UiProject(packs_root.parent))
    assert only_pack(result)["pack"] == "toy-pack"


# ---- units -------------------------------------------------------------------
def test_a_pack_whose_cases_take_units_counts_units_verified_of_units_taken(unit_demo):
    project, _ = unit_demo
    result = areas.statistics(project.record(), project.pack)
    desk = row(result, "desk-pack")
    assert desk["units"] == {"verified": 1, "taken": 6}
    assert (desk["covered"], desk["instances"]) == (1, 6)
    assert row(result)["units"] is None
    assert result["total"]["units"] is None


def test_the_total_counts_units_when_every_pack_counts_them(svc_desk):
    run = standing_run(svc_desk)
    proved(svc_desk, run, "u-1", b"7",
           publish=[{"print": {"reference": PUBLISHED, "detail": "opened"}}])
    take(svc_desk, run, "u-2")
    result = areas.statistics(record_of(svc_desk), svc_desk._run_pack)
    (desk,) = result["packs"]
    assert desk["units"] == {"verified": 1, "taken": 2}
    assert result["total"] == {**desk, "pack": None}


def test_a_pack_with_a_case_that_lists_its_instances_counts_no_units(svc_desk):
    sourced = standing_run(svc_desk)
    take(svc_desk, sourced, "u-1")
    desk_run(svc_desk, tier="plain")
    (desk,) = stats(svc_desk)["packs"]
    assert desk["units"] is None and desk["instances"] == 2
