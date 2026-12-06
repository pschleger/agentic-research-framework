"""Removing a pack: what it would take, the new log prepared before anything
changes, and the removal carried out through its journal."""
import json
import os
import shutil

import pytest

from arf import holdings, removal
from arf.ledger import FileLedger
from arf.ledger.eventstore import MemoryLedger, verify_chain
from arf.ledger.interface import KINDS, GuardError
from arf.project import Project
from arf.registry import PackRegistry
from arf.replay import main as replay_main
from arf.service import LedgerService
from arf.ui import areas
from arf.ui.record import Record
from arf.ui.source import UiProject
from helpers import COORD, OTHER, OWNER, TOY, W1, decided, end, review_run, toy_run, two_packs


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


def read_log(arf):
    with (arf / "ledger" / "events.jsonl").open(encoding="utf-8") as f:
        return [json.loads(line) for line in f]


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
