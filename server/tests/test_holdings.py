import shutil

import pytest

from arf import holdings
from arf.ledger.interface import KINDS
from helpers import (COORD, OWNER, TOY, add_pack, decided, desk_run, even_drafts, frozen_run,
                     open_branch, review_run, submitted, take, toy_run)

OTHER = "other-pack"


def work_on_two_packs(svc, packs_root):
    """Interleaved work on two packs: a finished toy run, an open run on the other pack
    with an attempt and a branch target with drafts, then a second toy run."""
    add_pack(svc, packs_root, OTHER)
    toy_run(svc)
    review_run(svc)
    review_run(svc, OTHER)
    other = frozen_run(svc, pack=OTHER)
    submitted(svc, other)
    branch = open_branch(svc, other)
    even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, even_drafts(svc, branch)[0]["draft_id"], decided("freeze"))
    svc.record_usage(other["run_id"], "worker-1", "worker", {"input": 3}, 1.0)
    svc.log_message(other["run_id"], "owner", "main-session", b"hello")
    submitted(svc, frozen_run(svc), b"8")
    return other, branch


@pytest.fixture(scope="module")
def two_packs_kept(service_in, tmp_path_factory):
    """`work_on_two_packs` done once for the module: the directory it is kept
    in, the service on it, and what the work returned. Shared read-only."""
    root = tmp_path_factory.mktemp("two-packs") / "kept"
    svc = service_in(root)
    return root, svc, work_on_two_packs(svc, root / "project" / "packs")


@pytest.fixture
def two_packs(two_packs_kept):
    """The shared work on two packs, to read: the service and what the work returned."""
    _, svc, made = two_packs_kept
    return svc, made


@pytest.fixture
def two_packs_own(two_packs_kept, service_in, tmp_path):
    """A private copy of the work on two packs, which the test may change: the
    service on it and what the work returned."""
    root, _, made = two_packs_kept
    shutil.copytree(root, tmp_path / "own")
    return service_in(tmp_path / "own"), made


def ids(rows):
    return sorted(r["id"] for r in rows)


def test_pack_names_lists_each_pack_once(svc, two_packs):
    assert holdings.pack_names(svc.ledger) == []
    assert holdings.pack_names(two_packs[0].ledger) == [OTHER, TOY]


def test_a_packs_records_are_its_runs_targets_and_what_hangs_from_them(two_packs):
    svc, (other, branch) = two_packs
    ledger = svc.ledger
    mine = holdings.pack_records(ledger, TOY)
    theirs = holdings.pack_records(ledger, OTHER)
    assert set(mine) == set(KINDS)
    toy_runs = {r["id"] for r in mine["Run"]}
    toy_targets = {t["id"] for t in mine["Target"]}
    assert toy_runs and other["run_id"] not in toy_runs and branch not in toy_targets
    assert all(a["run_id"] in toy_runs for a in mine["Attempt"])
    assert {a["id"] for a in mine["Attempt"]} == {a["id"] for r in toy_runs for a in
                                                  ledger.query("Attempt", run_id=r)}
    assert all(d["target_id"] in toy_targets for d in mine["Checker"] + mine["CheckerDraft"])
    assert all(m["run_id"] in toy_runs for m in mine["Message"] + mine["Usage"])
    assert branch in {t["id"] for t in theirs["Target"]} and theirs["Usage"] and theirs["Message"]
    for kind in KINDS:
        # No kind is left empty on either side, but units: a toy pack's tiers list instances.
        assert (mine[kind] and theirs[kind]) or kind == "Unit", kind
        assert not set(ids(mine[kind])) & set(ids(theirs[kind]))
        assert sorted(ids(mine[kind]) + ids(theirs[kind])) == ids(ledger.query(kind)), kind


def test_a_decision_without_a_run_follows_its_subject(two_packs_own):
    svc, (other, _) = two_packs_own
    target = other["target_id"]
    made = svc.ledger.create("Decision", {
        "run_id": None, "action": "freeze_checker", "question": "q", "answer": "a",
        "subject": target}, OWNER)
    stray = svc.ledger.create("Decision", {
        "run_id": None, "action": "freeze_checker", "question": "q", "answer": "a",
        "subject": "nothing-000001"}, OWNER)
    mine = {d["id"] for d in holdings.pack_records(svc.ledger, TOY)["Decision"]}
    theirs = {d["id"] for d in holdings.pack_records(svc.ledger, OTHER)["Decision"]}
    assert made in theirs and made not in mine and stray not in theirs | mine


def test_pack_events_are_the_events_on_those_records(two_packs):
    svc, _ = two_packs
    events = svc.ledger.export()
    mine = holdings.pack_events(events, holdings.pack_records(svc.ledger, TOY))
    theirs = holdings.pack_events(events, holdings.pack_records(svc.ledger, OTHER))
    assert len(mine) + len(theirs) == len(events)
    for part in (mine, theirs):
        assert [e["seq"] for e in part] == sorted(e["seq"] for e in part)
    assert {e["seq"] for e in mine} | {e["seq"] for e in theirs} == {e["seq"] for e in events}


def test_named_hashes_match_what_an_export_copies(svc, tmp_path):
    run_id = toy_run(svc)
    svc.export(COORD, run_id, tmp_path / "out")
    copied = {p.name for p in (tmp_path / "out" / "artifacts").glob("*/*")}
    named = holdings.named_hashes(holdings.pack_records(svc.ledger, TOY))
    assert copied and named == copied


def test_an_unknown_pack_has_no_records(svc):
    toy_run(svc)
    records = holdings.pack_records(svc.ledger, "nothing")
    assert set(records) == set(KINDS) and all(rows == [] for rows in records.values())
    assert holdings.pack_events(svc.ledger.export(), records) == []


def test_the_partition_gives_each_pack_its_records(two_packs_own):
    svc, (other, _) = two_packs_own
    svc.ledger.create("Decision", {
        "run_id": None, "action": "freeze_checker", "question": "q", "answer": "a",
        "subject": other["target_id"]}, OWNER)
    parts = holdings.partition(svc.ledger)
    assert sorted(parts) == holdings.pack_names(svc.ledger)
    for name in holdings.pack_names(svc.ledger):
        assert parts[name] == holdings.pack_records(svc.ledger, name), name


def test_only_hashes_are_named(svc):
    sha = "ab" * 32
    record = {"sha256": sha, "candidate_sha256": "/etc/hosts"}
    assert holdings.artifact_hashes("Artifact", record) == [sha]
    target = {"checker_hash": "../x", "definition_files": {"a": "AB" * 32, "b": sha, "c": 7}}
    assert holdings.artifact_hashes("Target", target) == [sha]
    assert holdings.named_hashes({"Artifact": [record], "Target": [target]}) == {sha}


def test_an_artifact_path_needs_a_hash(tmp_path):
    sha = "0f" * 32
    assert holdings.artifact_path(tmp_path, sha) == tmp_path / "artifacts" / "0f" / sha
    for bad in ("/etc/hosts", "../x", "..", "", None, sha.upper(), sha + "0"):
        assert holdings.artifact_path(tmp_path, bad) is None, bad


def test_paths_are_built_from_valid_names_only(tmp_path):
    got = holdings.paths(tmp_path, TOY, ["run-000001", "../packs", "run-1/..", "x", None])
    assert got == {"source": tmp_path / "packs" / TOY,
                   "copies": tmp_path / ".arf" / "packs" / TOY,
                   "runs": {"run-000001": tmp_path / "runs" / "run-000001"}}
    for bad in ("..", ".", "a/b", "/etc", "", None):
        refused = holdings.paths(tmp_path, bad, [])
        assert refused == {"source": None, "copies": None, "runs": {}}, bad


def test_a_packs_units_belong_to_it(svc_desk):
    toy_run(svc_desk)
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1")
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "other")
    take(svc_desk, run, "u-2")
    mine = holdings.pack_records(svc_desk.ledger, "desk-pack")
    assert [u["unit"] for u in mine["Unit"]] == ["u-1", "u-2"]
    assert holdings.pack_records(svc_desk.ledger, TOY)["Unit"] == []
    events = holdings.pack_events(svc_desk.ledger.export(), mine)
    assert [e["op"] for e in events if e["kind"] == "Unit"] == ["create", "update", "create"]
