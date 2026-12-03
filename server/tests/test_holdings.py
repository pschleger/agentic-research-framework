import shutil

from arf import holdings
from arf.ledger.interface import KINDS
from helpers import (COORD, OWNER, TOY, decided, even_drafts, frozen_run, open_branch, reregister,
                     submitted, toy_run)

OTHER = "other-pack"


def add_other_pack(svc, packs_root):
    pack = packs_root / OTHER
    shutil.copytree(packs_root / TOY, pack)
    manifest = pack / "pack.toml"
    manifest.write_text(manifest.read_text().replace('name = "toy-pack"', f'name = "{OTHER}"'))
    reregister(svc, packs_root, OTHER)


def two_packs(svc, packs_root):
    """Interleaved work on two packs: a finished toy run, an open run on the other pack
    with an attempt and a branch target with drafts, then a second toy run."""
    add_other_pack(svc, packs_root)
    toy_run(svc)
    other = frozen_run(svc, pack=OTHER)
    submitted(svc, other)
    branch = open_branch(svc, other)
    even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, even_drafts(svc, branch)[0]["draft_id"], decided("freeze"))
    svc.record_usage(other["run_id"], "worker-1", "worker", {"input": 3}, 1.0)
    svc.log_message(other["run_id"], "owner", "main-session", b"hello")
    submitted(svc, frozen_run(svc), b"8")
    return other, branch


def ids(rows):
    return sorted(r["id"] for r in rows)


def test_pack_names_lists_each_pack_once(svc, packs_root):
    assert holdings.pack_names(svc.ledger) == []
    two_packs(svc, packs_root)
    assert holdings.pack_names(svc.ledger) == [OTHER, TOY]


def test_a_packs_records_are_its_runs_targets_and_what_hangs_from_them(svc, packs_root):
    other, branch = two_packs(svc, packs_root)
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
        assert not set(ids(mine[kind])) & set(ids(theirs[kind]))
        assert sorted(ids(mine[kind]) + ids(theirs[kind])) == ids(ledger.query(kind)), kind


def test_a_decision_without_a_run_follows_its_subject(svc, packs_root):
    other, _ = two_packs(svc, packs_root)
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


def test_pack_events_are_the_events_on_those_records(svc, packs_root):
    two_packs(svc, packs_root)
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
