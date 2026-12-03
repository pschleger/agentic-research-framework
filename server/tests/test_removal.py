"""Preparing a pack's removal: what it would take, and the new log, before
anything changes."""
import hashlib
import os

import pytest

from arf import holdings, removal
from arf.ledger import FileLedger
from arf.ledger.eventstore import MemoryLedger, verify_chain
from arf.ledger.interface import KINDS, GuardError
from arf.registry import PackRegistry
from arf.service import LedgerService
from arf.ui import areas
from arf.ui.record import Record
from arf.ui.source import UiProject
from helpers import (COORD, OWNER, TOY, W1, add_pack, decided, frozen_run, review_run, submitted,
                     toy_run)

OTHER = "other-pack"
SEVEN = hashlib.sha256(b"7").hexdigest()


@pytest.fixture
def svc(packs_root):
    """The service on a project laid out as `Project` lays it out: the record,
    the artifacts and the pack copies under `<project>/.arf`."""
    root = packs_root.parent
    arf = root / ".arf"
    packs = PackRegistry(arf, sources=packs_root)
    packs.register(packs_root / TOY)
    ledger = FileLedger(arf / "ledger", artifacts_root=arf / "artifacts")
    return LedgerService(ledger, packs, project_dir=root)


def CLOCK():
    """The time a removal event records: 2030-03-17T17:46:40Z."""
    return 1_900_000_000


def root_of(svc):
    return svc.project_dir


def end(svc, run_id):
    svc.end_run(OWNER, run_id, decided("end the run"))


def two_packs(svc):
    """Interleaved work on two packs: the toy pack's runs ended, the other
    pack's review run left open. Return the other pack's open run's ID."""
    add_pack(svc, root_of(svc) / "packs", OTHER)
    toy_run(svc)
    toy_review = review_run(svc)
    other = review_run(svc, OTHER)
    end(svc, toy_review)
    toy = frozen_run(svc)
    submitted(svc, frozen_run(svc, pack=OTHER), b"7", worker=W1)
    submitted(svc, toy, b"8", instance="i3")
    end(svc, toy["run_id"])
    return other


def prepare(svc, pack=TOY, also=(), decision=None, actor=OWNER):
    return removal.prepare(svc.ledger, root_of(svc), pack, list(also),
                           decision or decided("remove the pack"), actor, CLOCK)


def ids(rows):
    return sorted(r["id"] for r in rows)


def by_id(rows):
    return sorted(rows, key=lambda r: r["id"])


def id_number(record_id):
    return int(record_id.rsplit("-", 1)[1])


def bare(event):
    return {k: v for k, v in event.items() if k not in ("seq", "prev")}


def test_the_plan_lists_what_a_removal_takes(svc):
    two_packs(svc)
    root = root_of(svc)
    records = holdings.pack_records(svc.ledger, TOY)
    for run in records["Run"]:
        (root / "runs" / run["id"]).mkdir(parents=True)
    got = removal.plan(svc.ledger, root, TOY)
    assert got["pack"] == TOY and got["known"] is True and got["refusals"] == []
    assert got["events"] == len(holdings.pack_events(svc.ledger.export(), records))
    assert got["records"] == {k: len(v) for k, v in records.items() if v}
    assert [r["id"] for r in got["runs"]] == ids(records["Run"])
    for run in got["runs"]:
        assert set(run) == {"id", "tier", "state", "hidden", "ended_at"}
        assert run["state"] == "ended" and run["ended_at"] and run["hidden"] is False
    kinds = [p["kind"] for p in got["paths"]]
    assert kinds == ["source", "copies"] + ["run"] * len(records["Run"])
    assert [p["path"] for p in got["paths"]][:2] == [f"packs/{TOY}", f".arf/packs/{TOY}"]
    for entry in got["paths"]:
        assert (root / entry["path"]).is_dir() and entry["bytes"] is not None
    assert got["paths"][0]["bytes"] == sum(
        p.stat().st_size for p in (root / "packs" / TOY).rglob("*") if p.is_file())
    # The counts agree with the Instance page's for the same project.
    page = next(p for p in areas.instance(Record.from_events(svc.ledger.export()),
                                          UiProject(root))["packs"] if p["pack"] == TOY)
    assert got["artifacts"] + got["kept_artifacts"] == page["artifacts"] > 0
    assert got["kept_artifacts"] == page["shared_artifacts"] > 0
    assert got["candidates"] == []


def test_an_open_run_of_the_pack_is_a_refusal(svc):
    run_id = review_run(svc)
    got = removal.plan(svc.ledger, root_of(svc), TOY)
    (reason,) = got["refusals"]
    assert run_id in reason
    with pytest.raises(GuardError) as refused:
        prepare(svc)
    assert str(refused.value) == reason


def test_the_new_log_verifies_and_holds_no_event_of_the_pack(svc):
    two_packs(svc)
    records = holdings.pack_records(svc.ledger, TOY)
    done = prepare(svc)
    verify_chain(done.events)
    held = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    assert not [e for e in done.events if (e["kind"], e["id"]) in held]
    assert done.removed == {kind: ids(rows) for kind, rows in records.items() if rows}
    assert MemoryLedger(done.events).export() == done.events
    assert holdings.pack_names(MemoryLedger(done.events)) == [OTHER]


def test_the_other_packs_records_are_unchanged(svc):
    two_packs(svc)
    before = holdings.pack_records(svc.ledger, OTHER)
    after = holdings.pack_records(MemoryLedger(prepare(svc).events), OTHER)
    for kind in KINDS:
        assert by_id(after[kind]) == by_id(before[kind]), kind
    assert all(before[kind] for kind in ("Run", "Attempt", "Artifact", "Review", "Defect"))


def test_remaining_events_keep_their_content_and_times(svc):
    two_packs(svc)
    old = svc.ledger.export()
    gone = holdings.pack_events(old, holdings.pack_records(svc.ledger, TOY))
    kept = [e for e in old if e not in gone]
    done = prepare(svc)
    assert [bare(e) for e in done.events[:-1]] == [bare(e) for e in kept]
    assert [e["seq"] for e in done.events] == list(range(1, len(kept) + 2))
    verify_chain(done.events)
    assert done.first_changed == min(e["seq"] for e in gone)
    assert done.events[:done.first_changed - 1] == old[:done.first_changed - 1]


def test_the_last_event_says_what_was_removed(svc):
    two_packs(svc)
    records = holdings.pack_records(svc.ledger, TOY)
    decision = {**decided("remove the pack"), "shown": "the plan", "options": ["yes", "no"]}
    done = prepare(svc, decision=decision)
    last = done.events[-1]
    assert (last["op"], last["kind"], last["id"]) == ("remove_pack", "Pack", TOY)
    assert last["removed"] == done.summary and last["decision"] == decision
    assert last["actor"] == {"id": OWNER.id, "role": OWNER.role}
    assert last["at"] == "2030-03-17T17:46:40Z"
    assert done.summary == {
        "runs": ids(records["Run"]), "targets": ids(records["Target"]),
        "events": len(holdings.pack_events(svc.ledger.export(), records)),
        "records": {k: len(v) for k, v in records.items() if v}}
    highest = max(id_number(r["id"]) for kind in KINDS for r in svc.ledger.query(kind))
    assert last["counter"] == highest


def test_only_the_owner_prepares_a_removal(svc):
    toy_run(svc)
    with pytest.raises(GuardError):
        prepare(svc, actor=COORD)


def test_counted_messages_of_the_removed_runs_are_kept(svc):
    run_id = toy_run(svc)
    svc.record_usage(run_id, "worker-1", "worker", {"input": 4}, 1.0,
                     message_ids=["m1", "m2"], transcript="t1")
    svc.record_usage(run_id, "worker-2", "worker", {"input": 4}, 1.0,
                     message_ids=["m3"], transcript="t2")
    done = prepare(svc)
    assert {t: sorted(m) for t, m in done.events[-1]["counted"].items()} == {
        "t1": ["m1", "m2"], "t2": ["m3"]}
    again = MemoryLedger(done.events)
    assert again.counted("t1") == {"m1", "m2"} and again.counted("t2") == {"m3"}


def test_shared_artifacts_stay(svc):
    two_packs(svc)
    mine = holdings.named_hashes(holdings.pack_records(svc.ledger, TOY))
    theirs = holdings.named_hashes(holdings.pack_records(svc.ledger, OTHER))
    assert SEVEN in mine & theirs
    done = prepare(svc)
    assert SEVEN not in done.artifacts
    assert set(done.artifacts) == mine - theirs and done.artifacts
    got = removal.plan(svc.ledger, root_of(svc), TOY)
    arf = root_of(svc) / ".arf"
    on_disk = {sha for sha in mine if holdings.artifact_path(arf, sha).is_file()}
    assert got["kept_artifacts"] == len(on_disk & theirs) >= 1
    assert got["artifacts"] == len(on_disk - theirs) >= 1


def test_candidates_are_id_named_directories_only(svc, tmp_path):
    run_id = toy_run(svc)
    root = root_of(svc)
    target = holdings.pack_records(svc.ledger, TOY)["Target"][0]["id"]
    for made in (f"checkers/{target}", f"probes/{target}", run_id, f"runs/{run_id}",
                 f".arf/x/{target}", f"deep/er/{target}", "checkers/other"):
        (root / made).mkdir(parents=True)
    (root / "plain").mkdir()
    (root / "plain" / target).write_text("a file, not a directory")
    outside = tmp_path / "elsewhere"
    (outside / target).mkdir(parents=True)
    (root / "linked").symlink_to(outside)
    (root / "probes" / run_id).symlink_to(outside / target)
    got = removal.plan(svc.ledger, root, TOY)
    assert got["candidates"] == sorted([f"checkers/{target}", f"probes/{target}", run_id])
    assert f"runs/{run_id}" in [p["path"] for p in got["paths"]]
    assert got["refusals"] == []
    done = prepare(svc, also=[f"probes/{target}", run_id])
    assert done.paths == [p["path"] for p in got["paths"]] + [f"probes/{target}", run_id]


def test_also_must_be_a_candidate(svc):
    run_id = toy_run(svc)
    root = root_of(svc)
    target = holdings.pack_records(svc.ledger, TOY)["Target"][0]["id"]
    (root / "checkers" / target).mkdir(parents=True)
    for wrong in ("checkers", "../x", f"runs/{run_id}", f"checkers/{target}/"):
        with pytest.raises(GuardError) as refused:
            prepare(svc, also=[wrong])
        assert repr(wrong) in str(refused.value)
    assert prepare(svc, also=[f"checkers/{target}"]).paths[-1] == f"checkers/{target}"


def test_a_symlinked_path_is_refused(svc, tmp_path):
    toy_run(svc)
    root = root_of(svc)
    outside = tmp_path / "moved"
    (root / "packs" / TOY).rename(outside)
    (root / "packs" / TOY).symlink_to(outside)
    got = removal.plan(svc.ledger, root, TOY)
    (reason,) = got["refusals"]
    assert f"packs/{TOY}" in reason and "symbolic link" in reason
    assert {"path": f"packs/{TOY}", "kind": "source", "bytes": None} in got["paths"]
    with pytest.raises(GuardError) as refused:
        prepare(svc)
    assert str(refused.value) == reason


def test_a_path_reached_through_a_link_is_refused(svc, tmp_path):
    run_id = toy_run(svc)
    root = root_of(svc)
    outside = tmp_path / "runs-elsewhere"
    (outside / run_id).mkdir(parents=True)
    (root / "runs").symlink_to(outside)
    (reason,) = removal.plan(svc.ledger, root, TOY)["refusals"]
    assert reason == f"runs/{run_id} resolves outside the project"
    with pytest.raises(GuardError):
        prepare(svc)
    # A link to a place inside the project is not followed either.
    (root / "runs").unlink()
    (root / "kept" / run_id).mkdir(parents=True)
    (root / "runs").symlink_to(root / "kept")
    (reason,) = removal.plan(svc.ledger, root, TOY)["refusals"]
    assert reason == f"runs/{run_id} is reached through a symbolic link"


def test_an_unknown_pack_is_refused(svc):
    toy_run(svc)
    got = removal.plan(svc.ledger, root_of(svc), "nothing")
    assert got["known"] is False and got["runs"] == [] and got["paths"] == []
    (reason,) = got["refusals"]
    assert "nothing" in reason
    with pytest.raises(GuardError) as refused:
        prepare(svc, pack="nothing")
    assert str(refused.value) == reason
    for bad in ("..", "../packs", ""):
        assert removal.plan(svc.ledger, root_of(svc), bad)["known"] is False


def test_a_pack_with_no_run_can_go(svc):
    toy_run(svc)
    add_pack(svc, root_of(svc) / "packs", OTHER)
    got = removal.plan(svc.ledger, root_of(svc), OTHER)
    assert got["known"] is True and got["refusals"] == [] and got["runs"] == []
    assert got["events"] == 0 and got["records"] == {} and got["artifacts"] == 0
    assert [(p["path"], p["kind"]) for p in got["paths"]] == [
        (f"packs/{OTHER}", "source"), (f".arf/packs/{OTHER}", "copies")]
    old = svc.ledger.export()
    done = prepare(svc, pack=OTHER)
    assert done.events[:-1] == old and done.first_changed == len(old) + 1
    assert done.removed == {} and done.artifacts == []
    assert done.summary == {"runs": [], "targets": [], "events": 0, "records": {}}
    assert done.paths == [f"packs/{OTHER}", f".arf/packs/{OTHER}"]


def test_a_second_removal_keeps_the_first_removal_event(svc):
    two_packs(svc)
    root = root_of(svc)
    first = prepare(svc)
    after = MemoryLedger(first.events)
    for run in after.query("Run", state="open"):
        after.update("Run", run["id"], {"state": "ended"}, OWNER)
    second = removal.prepare(after, root, OTHER, [], decided("remove it too"), OWNER, CLOCK)
    removals = [e for e in second.events if e["op"] == "remove_pack"]
    assert [e["id"] for e in removals] == [TOY, OTHER]
    assert bare(removals[0]) == bare(first.events[-1])
    assert removals[1]["counter"] >= first.events[-1]["counter"]
    verify_chain(second.events)
    assert holdings.pack_names(MemoryLedger(second.events)) == []


def test_a_counter_of_an_earlier_removal_is_kept(svc):
    toy_run(svc)
    add_pack(svc, root_of(svc) / "packs", OTHER)
    svc.ledger.pack_removed("gone", {"runs": [], "targets": [], "events": 0, "records": {}},
                            decided("remove it"), 900, {}, OWNER)
    assert prepare(svc).events[-1]["counter"] == 900


def test_removing_one_pack_while_another_has_an_open_run(svc):
    other = two_packs(svc)
    before = {kind: by_id(svc.ledger.query(kind, run_id=other))
              for kind in ("Attempt", "Message", "Usage", "Decision")}
    after = MemoryLedger(prepare(svc).events)
    assert after.get("Run", other) == svc.ledger.get("Run", other)
    assert after.get("Run", other)["state"] == "open"
    for kind, rows in before.items():
        assert by_id(after.query(kind, run_id=other)) == rows, kind


def test_events_that_do_not_replay_without_the_pack_are_refused(svc, monkeypatch):
    two_packs(svc)

    def refuse(self, events):
        raise GuardError("the log does not justify itself")
    monkeypatch.setattr(MemoryLedger, "replay", refuse)
    (reason,) = removal.plan(svc.ledger, root_of(svc), TOY)["refusals"]
    assert "the log does not justify itself" in reason
    with pytest.raises(GuardError) as refused:
        prepare(svc)
    assert str(refused.value) == reason


def test_preparing_changes_nothing(svc):
    two_packs(svc)
    root = root_of(svc)
    old = svc.ledger.export()
    listing = sorted(str(p) for p in root.rglob("*"))
    prepare(svc)
    removal.plan(svc.ledger, root, TOY)
    assert sorted(str(p) for p in root.rglob("*")) == listing
    assert svc.ledger.export() == old
    assert FileLedger(root / ".arf" / "ledger", artifacts_root=root / ".arf" / "artifacts"
                      ).export() == old
    assert os.path.isdir(root / "packs" / TOY)
