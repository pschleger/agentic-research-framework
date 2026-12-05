"""Removing a pack: what it would take, the new log prepared before anything
changes, and the removal carried out through its journal."""
import hashlib
import json
import os
import shutil
import stat

import pytest

from arf import holdings, removal
from arf.ledger import FileLedger
from arf.ledger.eventstore import MemoryLedger, verify_chain
from arf.ledger.interface import KINDS, GuardError
from arf.project import Project, StoreUnavailable
from arf.registry import PackRegistry
from arf.replay import main as replay_main
from arf.service import LedgerService
from arf.ui import areas
from arf.ui.record import Record
from arf.ui.source import UiProject
from helpers import (COORD, OTHER, OWNER, TOY, W1, W2, add_pack, decided, desk_run, end,
                     frozen_run, reregister, review_run, submitted, take, toy_run, two_packs,
                     work)

SEVEN = hashlib.sha256(b"7").hexdigest()


def service_on(root):
    """The service on the project at `root`, laid out as `Project` lays it
    out: the record, the artifacts and the pack copies under `<root>/.arf`."""
    arf = root / ".arf"
    packs = PackRegistry(arf, sources=root / "packs")
    ledger = FileLedger(arf / "ledger", artifacts_root=arf / "artifacts")
    return LedgerService(ledger, packs, project_dir=root)


@pytest.fixture
def svc(packs_root):
    """The service on a project laid out as `Project` lays it out, with the
    toy pack registered."""
    service = service_on(packs_root.parent)
    service.packs.register(packs_root / TOY)
    return service


@pytest.fixture(scope="module")
def two_packs_kept(service_in, tmp_path_factory):
    """Two packs' interleaved work (see `two_packs`) in a project opened
    through `Project` on the file store, each run of the toy pack with a
    report in `runs/<run id>`: made once for the module and shared
    read-only, as the project's root and the other pack's open run's ID.
    Tests take a copy (`two_packs_svc`, `project_with_two_packs`)."""
    base = tmp_path_factory.mktemp("two-packs") / "kept"
    service_in(base)  # the fixture packs, in `<base>/project/packs`
    root = base / "project"
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("ARF_STORE", "file")
        project = Project(root)
        try:
            other = two_packs(project.open())
            for run in holdings.pack_records(project.service.ledger, TOY)["Run"]:
                (root / "runs" / run["id"]).mkdir(parents=True)
                (root / "runs" / run["id"] / "REPORT.md").write_text("a report")
        finally:
            project.close()
    return root, other


def copy_of(kept, packs_root, reports):
    """Lay the kept project out at the test's project root, with the toy
    runs' reports or without them. Return the other pack's open run's ID."""
    root, other = kept
    skip = set() if reports else {"runs"}
    shutil.copytree(root, packs_root.parent, symlinks=True, dirs_exist_ok=True,
                    ignore=lambda directory, names: skip if directory == str(root) else set())
    return other


@pytest.fixture
def two_packs_svc(two_packs_kept, packs_root):
    """The service on the test's own copy of the two packs' work, without
    the runs' reports, and the other pack's open run's ID."""
    other = copy_of(two_packs_kept, packs_root, reports=False)
    return service_on(packs_root.parent), other


def CLOCK():
    """The time a removal event records: 2030-03-17T17:46:40Z."""
    return 1_900_000_000


def root_of(svc):
    return svc.project_dir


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


def test_the_plan_lists_what_a_removal_takes(two_packs_svc):
    svc, _ = two_packs_svc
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


def test_the_new_log_verifies_and_holds_no_event_of_the_pack(two_packs_svc):
    svc, _ = two_packs_svc
    records = holdings.pack_records(svc.ledger, TOY)
    done = prepare(svc)
    verify_chain(done.events)
    held = {(kind, r["id"]) for kind, rows in records.items() for r in rows}
    assert not [e for e in done.events if (e["kind"], e["id"]) in held]
    assert done.removed == {kind: ids(rows) for kind, rows in records.items() if rows}
    assert MemoryLedger(done.events).export() == done.events
    assert holdings.pack_names(MemoryLedger(done.events)) == [OTHER]


def test_the_other_packs_records_are_unchanged(two_packs_svc):
    svc, _ = two_packs_svc
    before = holdings.pack_records(svc.ledger, OTHER)
    after = holdings.pack_records(MemoryLedger(prepare(svc).events), OTHER)
    for kind in KINDS:
        assert by_id(after[kind]) == by_id(before[kind]), kind
    assert all(before[kind] for kind in ("Run", "Attempt", "Artifact", "Review", "Defect"))


def test_remaining_events_keep_their_content_and_times(two_packs_svc):
    svc, _ = two_packs_svc
    old = svc.ledger.export()
    gone = holdings.pack_events(old, holdings.pack_records(svc.ledger, TOY))
    kept = [e for e in old if e not in gone]
    done = prepare(svc)
    assert [bare(e) for e in done.events[:-1]] == [bare(e) for e in kept]
    assert [e["seq"] for e in done.events] == list(range(1, len(kept) + 2))
    verify_chain(done.events)
    assert done.first_changed == min(e["seq"] for e in gone)
    assert done.events[:done.first_changed - 1] == old[:done.first_changed - 1]


def test_the_last_event_says_what_was_removed(two_packs_svc):
    svc, _ = two_packs_svc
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


def test_counted_messages_of_the_removed_runs_are_kept(svc):
    run_id = toy_run(svc)
    add_pack(svc, root_of(svc) / "packs", OTHER)
    other = review_run(svc, OTHER)
    svc.record_usage(run_id, "worker-1", "worker", {"input": 4}, 1.0,
                     message_ids=["m1", "m2"], transcript="t1")
    svc.record_usage(run_id, "worker-2", "worker", {"input": 4}, 1.0,
                     message_ids=["m3"], transcript="t2")
    # A remaining run's usage on the same transcript stays its own.
    svc.record_usage(other, "worker-1", "worker", {"input": 4}, 1.0,
                     message_ids=["m9"], transcript="t1")
    done = prepare(svc)
    assert {t: sorted(m) for t, m in done.events[-1]["counted"].items()} == {
        "t1": ["m1", "m2"], "t2": ["m3"]}
    again = MemoryLedger(done.events)
    assert again.counted("t1") == {"m1", "m2"} and again.counted("t2") == {"m3"}
    (kept,) = again.query("Usage", transcript="t1")
    assert (kept["run_id"], kept["message_ids"]) == (other, ["m9"])


def test_shared_artifacts_stay(two_packs_svc):
    svc, _ = two_packs_svc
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
    # Another pack's source named like an ID is never offered.
    for made in (f"checkers/{target}", f"probes/{target}", run_id, f"runs/{run_id}",
                 f".arf/x/{target}", f"deep/er/{target}", "checkers/other",
                 f"packs/{run_id}", f"packs/{target}"):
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


def renamed_by_case(svc):
    """A pack `Other-pack` that ran and ended, then renamed by the case of its
    letters to `other-pack` and run again; on a file system that ignores
    case, the two names reach the same directories."""
    packs = root_of(svc) / "packs"
    add_pack(svc, packs, "Other-pack")
    end(svc, frozen_run(svc, pack="Other-pack")["run_id"])
    os.rename(packs / "Other-pack", packs / "renaming")
    os.rename(packs / "renaming", packs / "other-pack")
    manifest = packs / "other-pack" / "pack.toml"
    manifest.write_text(manifest.read_text().replace('name = "Other-pack"',
                                                     'name = "other-pack"'))
    reregister(svc, packs, "other-pack")
    run = frozen_run(svc, pack="other-pack")
    submitted(svc, run, b"7")
    end(svc, run["run_id"])
    return run["run_id"]


def test_a_pack_differing_from_another_only_in_case_is_refused(svc):
    renamed_by_case(svc)
    root = root_of(svc)
    listing = sorted(str(p) for p in root.rglob("*"))
    got = removal.plan(svc.ledger, root, "Other-pack")
    by_name = ("pack 'other-pack' differs from 'Other-pack' only in the case of its letters, "
               "so on a file system that ignores case they have the same directories")
    assert by_name in got["refusals"]
    if (root / "packs" / "OTHER-PACK").is_dir():  # this file system ignores case
        assert ("packs/Other-pack is the same directory as packs/other-pack, of pack "
                "'other-pack', which stays") in got["refusals"]
        assert ".arf/packs/Other-pack is the same directory as .arf/packs/other-pack, of pack "\
               "'other-pack', which stays" in got["refusals"]
    with pytest.raises(GuardError) as refused:
        prepare(svc, pack="Other-pack")
    assert str(refused.value) == "; ".join(got["refusals"])
    # The other way round, the same.
    assert ("pack 'Other-pack' differs from 'other-pack' only in the case of its letters, so on "
            "a file system that ignores case they have the same directories"
            in removal.plan(svc.ledger, root, "other-pack")["refusals"])
    assert sorted(str(p) for p in root.rglob("*")) == listing
    assert (root / "packs" / "other-pack" / "pack.toml").is_file()
    assert (root / ".arf" / "packs" / "other-pack").is_dir()


def test_a_path_that_is_the_same_directory_as_one_that_stays_is_refused(two_packs_svc,
                                                                       monkeypatch):
    """Compared by what the file system holds, not by name: here a file
    system that gives one directory under two names is stood in for."""
    svc, other = two_packs_svc
    root = root_of(svc)
    toy = holdings.pack_records(svc.ledger, TOY)
    run_id, target = toy["Run"][0]["id"], toy["Target"][0]["id"]
    (root / "checkers" / target).mkdir(parents=True)
    for run in (run_id, other):
        (root / "runs" / run).mkdir(parents=True)
    aliases = {root / "packs" / TOY: root / "packs" / OTHER,
               root / "runs" / run_id: root / "runs" / other,
               root / "checkers" / target: root / ".arf" / "packs" / OTHER}
    real = removal._identity
    monkeypatch.setattr(removal, "_identity", lambda path: real(aliases.get(path, path)))
    got = removal.plan(svc.ledger, root, TOY)
    assert got["refusals"] == [
        f"packs/{TOY} is the same directory as packs/{OTHER}, of pack {OTHER!r}, which stays",
        f"runs/{run_id} is the same directory as runs/{other}, of run {other}, which stays"]
    assert f"checkers/{target}" in got["candidates"]
    with pytest.raises(GuardError) as refused:
        prepare(svc, also=[f"checkers/{target}"])
    assert str(refused.value) == "; ".join(got["refusals"] + [
        f"checkers/{target} is the same directory as .arf/packs/{OTHER}, of pack {OTHER!r}, "
        "which stays"])


def test_the_top_level_directories_not_searched_are_named_in_any_case(two_packs_svc):
    svc, _ = two_packs_svc
    root = root_of(svc)
    toy = holdings.pack_records(svc.ledger, TOY)
    run_id, target = toy["Run"][0]["id"], toy["Target"][0]["id"]
    # Another pack named like a removed run, and `packs/` stored as `Packs/`.
    add_pack(svc, root / "packs", run_id)
    os.rename(root / "packs", root / "Packs")
    for made in (f"Runs/{run_id}", f".ARF/{target}", f"RUNS/{target}", f"checkers/{target}"):
        (root / made).mkdir(parents=True)
    got = removal.plan(svc.ledger, root, TOY)
    assert got["candidates"] == [f"checkers/{target}"]
    with pytest.raises(GuardError, match="not one of the candidate"):
        prepare(svc, also=[f"Packs/{run_id}"])
    # Nor does a journal that names them have them deleted.
    named = [f"Packs/{run_id}", f"Runs/{run_id}", f".ARF/{target}", f"RUNS/{target}"]
    journal = {"pack": TOY, "removed": {"Run": [run_id], "Target": [target]}, "paths": named,
               "artifacts": []}
    assert removal.delete_files(root, journal) == named
    assert (root / "Packs" / run_id / "pack.toml").is_file()
    for made in named[1:]:
        assert (root / made).is_dir(), made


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


def test_a_second_removal_keeps_the_first_removal_event(two_packs_svc):
    svc, _ = two_packs_svc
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


def test_removing_one_pack_while_another_has_an_open_run(two_packs_svc):
    svc, other = two_packs_svc
    before = {kind: by_id(svc.ledger.query(kind, run_id=other))
              for kind in ("Attempt", "Message", "Usage", "Decision")}
    after = MemoryLedger(prepare(svc).events)
    assert after.get("Run", other) == svc.ledger.get("Run", other)
    assert after.get("Run", other)["state"] == "open"
    for kind, rows in before.items():
        assert by_id(after.query(kind, run_id=other)) == rows, kind


def test_removing_a_pack_takes_its_units(svc_desk):
    toy_run(svc_desk)
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1")
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "too_hard")
    take(svc_desk, run, "u-2")
    svc_desk.release_unit(COORD, run["run_id"], "u-2", "other")
    end(svc_desk, run["run_id"])
    taken = ids(svc_desk.ledger.query("Unit"))
    done = removal.prepare(svc_desk.ledger, svc_desk.project_dir, "desk-pack", [],
                           decided("remove the pack"), OWNER, CLOCK)
    assert done.removed["Unit"] == taken and done.summary["records"]["Unit"] == 2
    after = MemoryLedger(done.events)
    assert after.query("Unit") == []
    assert not [e for e in done.events if e["kind"] == "Unit"]
    assert holdings.pack_names(after) == [TOY]


def test_events_that_do_not_replay_without_the_pack_are_refused(two_packs_svc, monkeypatch):
    svc, _ = two_packs_svc

    def refuse(self, events):
        raise GuardError("the log does not justify itself")
    monkeypatch.setattr(MemoryLedger, "replay", refuse)
    (reason,) = removal.plan(svc.ledger, root_of(svc), TOY)["refusals"]
    assert "the log does not justify itself" in reason
    with pytest.raises(GuardError) as refused:
        prepare(svc)
    assert str(refused.value) == reason


def test_a_missing_record_in_the_replay_is_named_once_quoted(two_packs_svc, monkeypatch):
    svc, _ = two_packs_svc

    def missing(self, events):
        raise KeyError("no Run with id 'run-000001'")
    monkeypatch.setattr(MemoryLedger, "replay", missing)
    (reason,) = removal.plan(svc.ledger, root_of(svc), TOY)["refusals"]
    assert reason == f"the events that remain without {TOY} do not replay: no Run with id 'run-000001'"


def test_preparing_changes_nothing(two_packs_svc):
    svc, _ = two_packs_svc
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


def test_a_pending_removal_refuses_another(two_packs_svc):
    svc, _ = two_packs_svc
    root = root_of(svc)
    (root / ".arf" / "removal").mkdir(parents=True)
    (reason,) = removal.plan(svc.ledger, root, TOY)["refusals"]
    assert "earlier removal" in reason
    with pytest.raises(GuardError) as refused:
        prepare(svc)
    assert str(refused.value) == reason


# ---- the service's two tools -------------------------------------------------

def test_the_coordinator_and_the_owner_read_the_plan(svc):
    toy_run(svc)
    root = root_of(svc)
    assert svc.removal_plan(COORD, TOY) == removal.plan(svc.ledger, root, TOY)
    assert svc.removal_plan(OWNER, TOY) == removal.plan(svc.ledger, root, TOY)
    with pytest.raises(GuardError, match="removal_plan is not a tool for role 'worker'"):
        svc.removal_plan(W1, TOY)


def test_the_service_prepares_a_removal_and_changes_nothing(two_packs_svc):
    svc, _ = two_packs_svc
    root = root_of(svc)
    old = svc.ledger.export()
    listing = sorted(str(p) for p in root.rglob("*"))
    decision = {**decided("remove the pack"), "shown": "the plan", "options": ["yes", "no"]}
    done = svc.remove_pack(OWNER, TOY, [], decision)
    assert isinstance(done, removal.Removal) and done.pack == TOY
    assert done.events[-1]["decision"] == decision
    assert svc.ledger.export() == old  # no Decision record: the decision is in the event
    assert sorted(str(p) for p in root.rglob("*")) == listing
    with pytest.raises(GuardError, match="ask the owner"):
        svc.remove_pack(OWNER, TOY, [], {"question": "Remove it?"})
    with pytest.raises(GuardError, match="remove_pack is not a tool for role 'coordinator'"):
        svc.remove_pack(COORD, TOY, [], decided("remove the pack"))
    with pytest.raises(GuardError, match="also"):
        svc.remove_pack(OWNER, TOY, "checkers", decided("remove the pack"))
    assert svc.ledger.export() == old


# ---- carrying a removal out ----------------------------------------------------

@pytest.fixture
def opened(packs_root, monkeypatch):
    """The project's record on the file store, opened through `Project`."""
    monkeypatch.setenv("ARF_STORE", "file")
    project = Project(packs_root.parent)
    project.open()
    yield project
    project.close()


@pytest.fixture
def project_with_two_packs(two_packs_kept, packs_root, monkeypatch):
    """The test's own copy of the two packs' work, each run of the toy pack
    with a report in `runs/<run id>`, opened through `Project` on the file
    store. Return the project and the other pack's open run's ID."""
    other = copy_of(two_packs_kept, packs_root, reports=True)
    monkeypatch.setenv("ARF_STORE", "file")
    project = Project(packs_root.parent)
    project.open()
    yield project, other
    project.close()


def prepared(project, pack=TOY, also=()):
    return project.service.remove_pack(OWNER, pack, list(also), decided("remove the pack"))


def preparing(pack=TOY, also=()):
    """How the removal of `pack` is prepared on the service the project holds."""
    return lambda service: service.remove_pack(OWNER, pack, list(also), decided("remove the pack"))


def replace_file(arf):
    return lambda journal, events: removal.replace_file_log(arf)


def read_log(arf):
    with (arf / "ledger" / "events.jsonl").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


def tree(root):
    """Every path under `root` with the bytes of each regular file."""
    return {p.relative_to(root).as_posix(): p.read_bytes() if p.is_file() else None
            for p in sorted(root.rglob("*"))}


def assert_done(project, done):
    """The record opens as the removal's new log, and the removal's files
    and journal are gone."""
    reopened = Project(project.root)
    try:
        assert reopened.open().ledger.export() == done.events
    finally:
        reopened.close()
    for path in done.paths:
        assert not os.path.lexists(project.root / path), path
    for sha in done.artifacts:
        assert not os.path.lexists(holdings.artifact_path(project.arf, sha)), sha
    assert not os.path.lexists(project.arf / "removal")


def test_a_removal_leaves_a_record_without_the_pack(project_with_two_packs):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    ledger = project.service.ledger
    toy = holdings.pack_records(ledger, TOY)
    before = holdings.pack_records(ledger, OTHER)
    mine, theirs = holdings.named_hashes(toy), holdings.named_hashes(before)
    assert mine - theirs and mine & theirs
    done = prepared(project)
    assert project.remove(lambda service: done) == []
    assert project.service is None
    svc = project.open()
    events = svc.ledger.export()
    assert events == done.events
    verify_chain(events)
    after = holdings.pack_records(svc.ledger, OTHER)
    for kind in KINDS:
        assert by_id(after[kind]) == by_id(before[kind]), kind
    held = {(kind, r["id"]) for kind, rows in toy.items() for r in rows}
    assert not [e for e in events if (e["kind"], e["id"]) in held]
    assert not os.path.lexists(root / "packs" / TOY)
    assert not os.path.lexists(arf / "packs" / TOY)
    for run in toy["Run"]:
        assert not os.path.lexists(root / "runs" / run["id"])
    assert (root / "packs" / OTHER).is_dir() and (arf / "packs" / OTHER).is_dir()
    for sha in mine - theirs:
        path = holdings.artifact_path(arf, sha)
        assert not os.path.lexists(path)
        assert not path.parent.exists() or any(path.parent.iterdir())
    for sha in mine & theirs:
        assert holdings.artifact_path(arf, sha).is_file()
    assert not os.path.lexists(arf / "removal")
    project.close()
    assert_done(project, done)


def test_confirmed_working_directories_go_and_others_stay(project_with_two_packs):
    project, _ = project_with_two_packs
    root = project.root
    toy = holdings.pack_records(project.service.ledger, TOY)
    target, run_id = toy["Target"][0]["id"], toy["Run"][0]["id"]
    for made in (f"checkers/{target}", f"probes/{target}", f"{run_id}/{target}"):
        (root / made).mkdir(parents=True)
        (root / made / "notes.txt").write_text("work")
    plan = project.service.removal_plan(COORD, TOY)
    assert set(plan["candidates"]) == {f"checkers/{target}", f"probes/{target}", run_id,
                                       f"{run_id}/{target}"}
    # Both nested candidates confirmed: the inner one is gone with the outer.
    done = prepared(project, also=[run_id, f"{run_id}/{target}", f"checkers/{target}"])
    assert project.remove(lambda service: done) == []
    assert not os.path.lexists(root / "checkers" / target) and (root / "checkers").is_dir()
    assert not os.path.lexists(root / run_id)
    assert (root / "probes" / target / "notes.txt").read_text() == "work"


def test_an_interruption_after_the_journal_is_completed_on_open(project_with_two_packs):
    project, _ = project_with_two_packs
    arf = project.arf
    old = read_log(arf)
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    journal = removal.pending(arf)
    assert journal == {"format": 1, "pack": TOY, "store": "file",
                       "first_changed": done.first_changed, "removed": done.removed,
                       "paths": done.paths, "artifacts": done.artifacts}
    with (arf / "removal" / "events.jsonl").open(encoding="utf-8") as f:
        assert [json.loads(line) for line in f] == done.events
    project.close()  # the process stops here
    assert read_log(arf) == old and (project.root / "packs" / TOY).is_dir()
    assert_done(project, done)


def test_an_interruption_after_the_log_is_replaced_is_completed_on_open(project_with_two_packs):
    project, _ = project_with_two_packs
    arf = project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    removal.replace_file_log(arf)
    assert read_log(arf) == done.events
    assert (project.root / "packs" / TOY).is_dir()
    project.close()
    assert_done(project, done)


def test_an_interruption_while_deleting_files_is_completed_on_open(project_with_two_packs,
                                                                     monkeypatch):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    real, calls = shutil.rmtree, []

    def stops(path, *args, **kwargs):
        calls.append(path)
        if len(calls) == 2:
            raise RuntimeError("the machine stopped")
        real(path, *args, **kwargs)
    monkeypatch.setattr(shutil, "rmtree", stops)
    with pytest.raises(RuntimeError, match="the machine stopped"):
        project.remove(lambda service: done)
    monkeypatch.setattr(shutil, "rmtree", real)
    assert not os.path.lexists(root / done.paths[0])
    assert os.path.lexists(root / done.paths[1])
    assert removal.pending(arf) is not None and read_log(arf) == done.events
    project.close()
    assert_done(project, done)


def test_completing_twice_changes_nothing(project_with_two_packs):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    journal = removal.pending(arf)
    for _ in range(2):
        removal.replace_file_log(arf)
        assert removal.delete_files(root, journal) == []
    assert read_log(arf) == done.events
    before = tree(root)
    assert removal.complete(root, arf, replace_file(arf)) == []
    assert tree(root) == {k: v for k, v in before.items()
                          if k != ".arf/removal" and not k.startswith(".arf/removal/")}
    assert removal.complete(root, arf, replace_file(arf)) is None
    assert read_log(arf) == done.events
    assert_done(project, done)


def test_a_file_that_cannot_be_deleted_is_reported_and_the_removal_stands(
        project_with_two_packs, monkeypatch):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    stuck = root / "packs" / TOY
    done = prepared(project)
    real = shutil.rmtree

    def refuses(path, *args, **kwargs):
        if os.fspath(path) == os.fspath(stuck):
            raise PermissionError(13, "Permission denied", os.fspath(path))
        real(path, *args, **kwargs)
    monkeypatch.setattr(shutil, "rmtree", refuses)
    assert project.remove(lambda service: done) == [f"packs/{TOY}"]
    monkeypatch.setattr(shutil, "rmtree", real)
    assert stuck.is_dir() and not os.path.lexists(arf / "packs" / TOY)
    assert not os.path.lexists(arf / "removal")
    assert project.open().ledger.export() == done.events


def test_a_directory_that_cannot_be_synced_after_deleting_does_not_stop_the_removal(
        project_with_two_packs, monkeypatch, caplog):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    real = removal._sync_directory

    def fails(path):
        if os.fspath(path) == os.fspath(root / "packs"):
            raise OSError(5, "Input/output error")
        real(path)
    monkeypatch.setattr(removal, "_sync_directory", fails)
    assert project.remove(lambda service: done) == []
    assert not os.path.lexists(root / "packs" / TOY) and not os.path.lexists(arf / "removal")
    assert f"{root / 'packs'}" in caplog.text and "Input/output error" in caplog.text
    assert project.open().ledger.export() == done.events


def test_the_new_log_keeps_the_mode_of_the_log(project_with_two_packs):
    project, _ = project_with_two_packs
    arf = project.arf
    log = arf / "ledger" / "events.jsonl"
    log.chmod(0o640)
    removal.write_journal(arf, prepared(project), "file")
    project.close()
    removal.replace_file_log(arf)
    assert stat.S_IMODE(log.stat().st_mode) == 0o640


def test_a_new_log_where_there_was_none_is_readable_as_the_ledger_writes_it(opened):
    arf = opened.arf
    removal.write_journal(arf, prepared(opened), "file")  # a pack with no run: one event
    opened.close()
    log = arf / "ledger" / "events.jsonl"
    log.unlink(missing_ok=True)
    removal.replace_file_log(arf)
    assert stat.S_IMODE(log.stat().st_mode) == 0o644
    assert len(read_log(arf)) == 1


def test_a_path_swapped_for_a_symlink_after_the_journal_is_not_followed(project_with_two_packs,
                                                                          tmp_path):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    run_id = holdings.pack_records(project.service.ledger, TOY)["Run"][0]["id"]
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "keep.txt").write_text("keep")
    (outside / "artifact").write_text("an artifact elsewhere")
    shutil.rmtree(root / "runs" / run_id)
    (root / "runs" / run_id).symlink_to(outside)
    artifact = holdings.artifact_path(arf, done.artifacts[0])
    artifact.unlink()
    artifact.symlink_to(outside / "artifact")
    remaining = removal.complete(root, arf, replace_file(arf))
    assert sorted(remaining) == sorted([f"runs/{run_id}", artifact.relative_to(root).as_posix()])
    assert (root / "runs" / run_id).is_symlink() and artifact.is_symlink()
    assert (outside / "keep.txt").read_text() == "keep"
    assert (outside / "artifact").read_text() == "an artifact elsewhere"
    assert not os.path.lexists(arf / "removal")
    assert read_log(arf) == done.events


def test_a_journal_path_of_another_shape_is_not_deleted(project_with_two_packs, tmp_path):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    target = holdings.pack_records(project.service.ledger, TOY)["Target"][0]["id"]
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    victim = tmp_path / "victim"
    victim.mkdir()
    (victim / "keep.txt").write_text("keep")
    (victim / target).mkdir()
    (victim / target / "keep.txt").write_text("keep")
    for made in (f"runs/{other}", "checkers", f"a/b/{target}"):
        (root / made).mkdir(parents=True, exist_ok=True)
    (root / "linked").symlink_to(victim)  # a parent that is a link
    hostile = [str(victim), "../victim", f"packs/{OTHER}", f"runs/{other}", "checkers",
               f"packs/{TOY}/../{OTHER}", f"a/b/{target}", ".arf/ledger", f"packs/{target}",
               f"runs/{target}", "", ".", ".arf", "runs", "packs", f"linked/{target}"]
    journal_path = arf / "removal" / "journal.json"
    journal = json.loads(journal_path.read_text())
    journal["paths"] += hostile
    journal["artifacts"] += ["../../x", SEVEN]  # SEVEN: a remaining record names it
    journal_path.write_text(json.dumps(journal))
    remaining = removal.complete(root, arf, replace_file(arf))
    assert sorted(remaining) == sorted(hostile + ["../../x"])
    assert (victim / "keep.txt").read_text() == "keep"
    assert (victim / target / "keep.txt").read_text() == "keep"
    for kept in (f"packs/{OTHER}", f"runs/{other}", "checkers", f"a/b/{target}", ".arf/ledger",
                 ".arf", "runs", "packs"):
        assert (root / kept).is_dir(), kept
    assert (root / "linked").is_symlink()
    assert holdings.artifact_path(arf, SEVEN).is_file()
    assert not os.path.lexists(root / "packs" / TOY)


def test_a_journal_naming_a_remaining_record_is_not_carried_out(project_with_two_packs):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    old = read_log(arf)
    journal_path = arf / "removal" / "journal.json"
    journal = json.loads(journal_path.read_text())
    journal["removed"]["Run"].append(other)
    journal["paths"].append(f"runs/{other}")
    journal_path.write_text(json.dumps(journal))
    (root / "runs" / other).mkdir(parents=True)
    with pytest.raises(ValueError, match=other):
        removal.complete(root, arf, replace_file(arf))
    assert read_log(arf) == old and (root / "runs" / other).is_dir()
    assert (root / "packs" / TOY).is_dir() and removal.pending(arf) is not None


def test_a_record_that_changed_after_the_removal_was_prepared_is_left_as_it_is(
        project_with_two_packs):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    project.service.log_message(other, "owner", "coordinator", b"one more thing")
    before = read_log(arf)
    with pytest.raises(GuardError, match="prepare"):
        project.remove(lambda service: done)
    assert read_log(arf) == before and not os.path.lexists(arf / "removal")
    assert (root / "packs" / TOY).is_dir() and project.service is not None


def test_a_removal_pending_when_it_is_carried_out_is_refused(project_with_two_packs):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    (arf / "removal").mkdir()
    before = read_log(arf)
    with pytest.raises(GuardError, match="earlier removal"):
        project.remove(lambda service: done)
    assert read_log(arf) == before and (root / "packs" / TOY).is_dir()


def test_a_pack_whose_source_and_copies_are_gone_is_removed_and_the_rest_replays(opened):
    project = opened
    svc = project.service
    other = two_packs(svc)
    toy = holdings.pack_records(svc.ledger, TOY)
    shutil.rmtree(project.root / "packs" / TOY)
    shutil.rmtree(project.arf / "packs" / TOY)
    plan = svc.removal_plan(COORD, TOY)
    assert plan["known"] is True and plan["refusals"] == [] and plan["paths"] == []
    assert [r["id"] for r in plan["runs"]] == ids(toy["Run"])
    done = prepared(project)
    assert done.paths == [] and done.removed == {k: ids(v) for k, v in toy.items() if v}
    assert project.remove(lambda service: done) == []
    svc = project.open()
    assert svc.ledger.export() == done.events and holdings.pack_names(svc.ledger) == [OTHER]
    end(svc, other)
    folder = project.root / "runs" / other
    svc.report(COORD, other, folder)
    assert replay_main([str(folder / "export")]) == 0


def test_ids_after_a_removal_are_new(project_with_two_packs):
    project, other = project_with_two_packs
    ledger = project.service.ledger
    toy = holdings.pack_records(ledger, TOY)
    held = {(kind, r["id"]) for kind, rows in toy.items() for r in rows}
    removed = max(id_number(record_id) for _, record_id in held)
    kept = {r["id"] for kind in KINDS for r in ledger.query(kind) if (kind, r["id"]) not in held}
    assert removed > max(id_number(record_id) for record_id in kept)
    project.remove(preparing())
    svc = project.open()
    svc.start_run(OWNER, OTHER, "smoke", "autonomous", decided("start the run"))
    svc.log_message(other, "owner", "coordinator", b"carry on")
    new = {r["id"] for kind in KINDS for r in svc.ledger.query(kind)} - kept
    assert len(new) >= 3
    assert min(id_number(record_id) for record_id in new) > removed


def test_the_open_run_of_another_pack_goes_on(project_with_two_packs):
    project, other = project_with_two_packs
    project.remove(preparing())
    svc = project.open()
    assert svc.ledger.get("Run", other)["state"] == "open"
    attempt = work(svc, {"run_id": other}, "r1", W2, b"6")
    assert svc.ledger.get("Attempt", attempt)["state"] == "candidate"


def test_a_call_still_holding_the_closed_ledger_changes_nothing(project_with_two_packs):
    project, other = project_with_two_packs
    stale = project.service
    done = prepared(project)
    project.remove(lambda service: done)
    with pytest.raises(GuardError, match="closed"):
        stale.log_message(other, "owner", "coordinator", b"too late")
    assert read_log(project.arf) == done.events


def test_a_journal_moved_aside_is_a_removal_done(project_with_two_packs):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    removal.replace_file_log(arf)
    assert removal.delete_files(root, removal.pending(arf)) == []
    os.rename(arf / "removal", arf / ".removal-done")  # the process stops before deleting it
    assert removal.pending(arf) is None
    assert_done(project, done)
    svc = project.open()
    for run in svc.ledger.query("Run", pack=OTHER, state="open"):
        end(svc, run["id"])
    removal.write_journal(arf, prepared(project, OTHER), "file")
    assert not os.path.lexists(arf / ".removal-done")
    assert sorted(p.name for p in arf.iterdir() if p.name.startswith(".removal")) == []



# ---- once the journal exists ---------------------------------------------------

def failing_once(monkeypatch, arf):
    """Make the next sync of `arf` itself fail, as a disk might."""
    real, failed = removal._sync_directory, []

    def sync(path):
        if os.fspath(path) == os.fspath(arf) and not failed:
            failed.append(path)
            raise OSError(5, "Input/output error")
        real(path)
    monkeypatch.setattr(removal, "_sync_directory", sync)
    return failed


def test_a_failure_after_the_journal_is_in_place_closes_the_record_and_completes(
        project_with_two_packs, monkeypatch):
    project, other = project_with_two_packs
    arf = project.arf
    stale = project.service
    before = holdings.pack_records(stale.ledger, OTHER)
    done = prepared(project)
    failed = failing_once(monkeypatch, arf)
    assert project.remove(lambda service: done) == []
    assert failed and project.service is None
    with pytest.raises(GuardError, match="Call again"):
        stale.log_message(other, "owner", "coordinator", b"after the failure")
    assert read_log(arf) == done.events
    svc = project.open()
    for kind in KINDS:
        assert by_id(holdings.pack_records(svc.ledger, OTHER)[kind]) == by_id(before[kind])
    project.close()
    assert_done(project, done)


def test_a_completion_that_fails_leaves_the_record_closed_until_it_is_opened(
        project_with_two_packs, monkeypatch):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    stale = project.service
    done = prepared(project)
    real = removal.delete_files

    def fails(*args, **kwargs):
        raise OSError(5, "Input/output error")
    monkeypatch.setattr(removal, "delete_files", fails)
    with pytest.raises(OSError):
        project.remove(lambda service: done)
    monkeypatch.setattr(removal, "delete_files", real)
    assert project.service is None and removal.pending(arf) is not None
    with pytest.raises(GuardError, match="Call again"):
        stale.log_message(other, "owner", "coordinator", b"after the failure")
    assert (root / "packs" / TOY).is_dir()
    project.close()
    assert_done(project, done)


def test_a_stale_service_is_refused_and_creates_nothing(project_with_two_packs):
    project, other = project_with_two_packs
    root = project.root
    stale = project.service
    run_id = holdings.pack_records(stale.ledger, TOY)["Run"][0]["id"]
    done = prepared(project)
    project.remove(lambda service: done)
    listing = sorted(str(p) for p in root.rglob("*"))
    for call in (lambda: stale.export(COORD, run_id, root / "runs" / run_id / "export"),
                 lambda: stale.run_state(COORD, other),
                 lambda: stale.log_message(other, "owner", "coordinator", b"too late"),
                 lambda: stale.record_usage(other, "worker-1", "worker", {"input": 1}, 1.0),
                 lambda: stale.counted_messages("t1"), stale.open_runs, stale.expire_due,
                 lambda: stale.run_is_open(other),
                 lambda: stale.open_run_changed("open_attempt", {"run_id": other})):
        with pytest.raises(GuardError, match="Call again"):
            call()
    assert sorted(str(p) for p in root.rglob("*")) == listing
    assert not os.path.lexists(root / "runs" / run_id)
    assert read_log(project.arf) == done.events


def test_leftovers_of_any_kind_do_not_stop_a_removal(project_with_two_packs, tmp_path):
    project, _ = project_with_two_packs
    arf = project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    (tmp_path / "elsewhere").write_text("keep")
    (arf / ".removal-done").write_text("a file")
    (arf / ".removal-link").symlink_to(tmp_path / "elsewhere")
    assert_done(project, done)
    assert not os.path.lexists(arf / ".removal-done")
    assert not os.path.lexists(arf / ".removal-link")
    assert (tmp_path / "elsewhere").read_text() == "keep"


def test_an_interruption_before_the_journal_is_in_place_leaves_the_record(
        project_with_two_packs):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    old = read_log(arf)
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    # The process stopped before the journal's directory was moved into place.
    os.rename(arf / "removal", arf / ".removal-k3x9q1")
    project.close()
    reopened = Project(root)
    try:
        assert reopened.open().ledger.export() == old
        assert removal.plan(reopened.service.ledger, root, TOY)["refusals"] == []
        again = reopened.service.remove_pack(OWNER, TOY, [], decided("remove the pack"))
        assert reopened.remove(lambda service: again) == []
    finally:
        reopened.close()
    assert not [p for p in arf.iterdir() if p.name.startswith(".removal")]
    assert (root / "packs" / OTHER).is_dir() and not os.path.lexists(root / "packs" / TOY)


def test_a_new_log_left_beside_the_log_is_cleared(project_with_two_packs):
    project, _ = project_with_two_packs
    arf = project.arf
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    # The process stopped after writing the new log beside the old, before the move.
    beside = arf / "ledger" / ".events.jsonl.q8w2e5"
    beside.write_bytes((arf / "removal" / "events.jsonl").read_bytes())
    assert_done(project, done)
    assert not os.path.lexists(beside)
    assert sorted(p.name for p in (arf / "ledger").iterdir()) == ["events.jsonl"]


def rewrite_journal_events(arf, change):
    """Change the journal's new log with `change(events)` and chain it again."""
    path = arf / "removal" / "events.jsonl"
    events = [json.loads(line) for line in path.read_text().splitlines()]
    change(events)
    path.write_text("".join(json.dumps(e, sort_keys=True) + "\n"
                            for e in removal._chained(events)))


@pytest.mark.parametrize("where", ["before", "after"])
def test_a_journal_whose_kept_event_differs_from_the_log_is_refused(project_with_two_packs,
                                                                     where):
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    # The other pack's first event comes after the toy pack's first.
    for run in project.service.ledger.query("Run", pack=OTHER, state="open"):
        end(project.service, run["id"])
    done = prepared(project, OTHER)
    assert done.first_changed > 2 and len(done.events) > done.first_changed + 1
    removal.write_journal(arf, done, "file")
    project.close()
    old = read_log(arf)
    # The last event kept as it was, or a later kept event, made to differ.
    position = done.first_changed - 2 if where == "before" else done.first_changed

    def alter(events):
        events[position]["at"] = "2001-01-01T00:00:00Z"
    rewrite_journal_events(arf, alter)
    listing = sorted(str(p) for p in root.rglob("*"))
    with pytest.raises(ValueError, match="removal"):
        removal.complete(root, arf, replace_file(arf))
    assert read_log(arf) == old
    assert sorted(str(p) for p in root.rglob("*")) == listing
    with pytest.raises(StoreUnavailable, match="does not match"):
        Project(root).open()


def test_a_journal_that_drops_a_kept_event_is_refused(project_with_two_packs):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    usage = project.service.record_usage(other, "worker-9", "worker", {"input": 1}, 1.0,
                                         message_ids=["m9"], transcript="t9")
    done = prepared(project)
    removal.write_journal(arf, done, "file")
    project.close()
    old = read_log(arf)

    def drop(events):
        events[:] = [e for e in events if (e["kind"], e["id"]) != ("Usage", usage)]
    rewrite_journal_events(arf, drop)
    listing = sorted(str(p) for p in root.rglob("*"))
    with pytest.raises(ValueError, match="removal"):
        removal.complete(root, arf, replace_file(arf))
    assert read_log(arf) == old
    assert sorted(str(p) for p in root.rglob("*")) == listing
    with pytest.raises(StoreUnavailable, match="does not match"):
        Project(root).open()


def test_removals_interrupted_one_after_another_complete(project_with_two_packs):
    """A second removal after a first, and a pack that has only a source,
    each completed on open from its journal."""
    project, _ = project_with_two_packs
    root, arf = project.root, project.arf
    third = root / "packs" / "third"
    shutil.copytree(root / "packs" / TOY, third)
    (third / "pack.toml").write_text((third / "pack.toml").read_text().replace(
        'name = "toy-pack"', 'name = "third"'))
    first = prepared(project)
    removal.write_journal(arf, first, "file")
    project.close()
    assert_done(project, first)
    svc = project.open()
    for run in svc.ledger.query("Run", pack=OTHER, state="open"):
        end(svc, run["id"])
    second = prepared(project, OTHER)
    removal.write_journal(arf, second, "file")
    project.close()
    assert_done(project, second)
    project.open()
    only_source = prepared(project, "third")
    assert only_source.removed == {} and only_source.paths == ["packs/third"]
    removal.write_journal(arf, only_source, "file")
    project.close()
    removal.replace_file_log(arf)
    assert_done(project, only_source)
    assert [e["id"] for e in only_source.events if e["op"] == "remove_pack"] == [
        TOY, OTHER, "third"]


def test_a_journal_not_yet_durable_stops_the_completion_before_anything_changes(
        project_with_two_packs, monkeypatch):
    project, other = project_with_two_packs
    root, arf = project.root, project.arf
    stale = project.service
    old = read_log(arf)
    done = prepared(project)
    real = removal._sync_directory

    def fails(path):
        if os.fspath(path) in (os.fspath(arf), os.fspath(arf / "removal")):
            raise OSError(5, "Input/output error")
        real(path)
    monkeypatch.setattr(removal, "_sync_directory", fails)
    with pytest.raises(OSError):
        project.remove(lambda service: done)
    monkeypatch.setattr(removal, "_sync_directory", real)
    assert project.service is None and removal.pending(arf) is not None
    assert read_log(arf) == old
    for path in done.paths:
        assert os.path.lexists(root / path), path
    with pytest.raises(GuardError, match="Call again"):
        stale.log_message(other, "owner", "coordinator", b"too late")
    project.close()
    assert_done(project, done)
