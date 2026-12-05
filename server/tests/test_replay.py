"""Export and `arf-replay`: a run's export stands on its own, and every check
recorded in it runs again from the export alone, each reported as
reproduced, different or not run."""
import hashlib
import json
import shutil
import subprocess
import sys
from importlib.metadata import version

import pytest

from arf.ledger import ChainError, GuardError
from arf.ledger.eventstore import event_hash
from arf.project import Project
from arf.replay import ExportRefused, load_export, main, replay

from helpers import (COORD, OWNER, W1, W2, W3, decided, desk_run, even_drafts, freeze_toy, frozen_run,
                     held_pack, install_desk, needs_cyoda, open_branch, submitted, work)


# The time the project's clock gives every event.
AT = "2027-01-15T08:00:00Z"


def recorded_run(svc):
    """A run on the toy pack: one attempt accepted, one unmet and then revised
    to accepted, one rejected with a counterexample."""
    run = frozen_run(svc)
    accepted = work(svc, run, "i1", W1, b"7")
    assert svc.request_check(COORD, accepted)["verdict"] == "accepted"
    revised = work(svc, run, "i1", W2, b"12")
    assert svc.request_check(COORD, revised)["verdict"] == "unmet"
    svc.my_brief(W3, revised)
    svc.self_check(W3, revised, b"5")
    svc.submit_candidate(W3, revised, b"6", "revised", "cat candidate")
    assert svc.request_check(COORD, revised)["verdict"] == "accepted"
    wrong = work(svc, run, "i3", W1, b"-1")
    assert svc.request_check(COORD, wrong)["verdict"] == "rejected_with_counterexample"
    return run["run_id"]


@pytest.fixture
def project(packs_root, monkeypatch):
    """The service on a project's own record, kept in a plain file."""
    monkeypatch.setenv("ARF_STORE", "file")
    p = Project(packs_root.parent, clock=lambda: 1_800_000_000.0)
    yield p
    p.close()


def export_recorded(project):
    """Open `project`, record the run in it and export it where the export
    tool writes it. Return the export's path."""
    svc = project.open()
    run_id = recorded_run(svc)
    dest = project.root / "runs" / run_id / "export"
    out = svc.export(COORD, run_id, dest)
    assert out["path"] == str(dest)
    return dest


@pytest.fixture(scope="module")
def exported_kept(service_in, tmp_path_factory):
    """A project as `exported` leaves it, made once for the module and
    shared read-only: its root, and its export's path from there."""
    base = tmp_path_factory.mktemp("exported") / "kept"
    service_in(base)  # the fixture packs, in `<base>/project/packs`
    root = base / "project"
    with pytest.MonkeyPatch.context() as patched:
        patched.setenv("ARF_STORE", "file")
        kept = Project(root, clock=lambda: 1_800_000_000.0)
        try:
            dest = export_recorded(kept)
        finally:
            kept.close()
    return root, dest.relative_to(root)


@pytest.fixture
def exported(project, exported_kept):
    """The export of the recorded run, where the export tool writes it, in
    the test's own copy of the project, which is open."""
    root, path = exported_kept
    shutil.copytree(root, project.root, symlinks=True, dirs_exist_ok=True)
    project.open()
    return project.root / path


@pytest.fixture
def exported_here(project):
    """The export of the recorded run made in this test's project, so that
    nothing it records points outside it."""
    return export_recorded(project)


def rechained(events):
    """`events` with every event's `prev` made the hash of the event before it."""
    prev = ""
    for event in events:
        event["prev"] = prev
        prev = event_hash(event)
    return events


def read_events(directory):
    return [json.loads(line) for line in (directory / "events.jsonl").read_text().splitlines()]


def write_events(directory, events):
    (directory / "events.jsonl").write_text(
        "".join(json.dumps(e, sort_keys=True) + "\n" for e in events))


def outcomes(results):
    return [r.outcome for r in results]


def shown(verdict, score):
    return verdict if score is None else f"{verdict} (score {score})"


def test_an_export_with_a_removal_event_loads(project, tmp_path):
    svc = project.open()
    run_id = recorded_run(svc)
    svc.ledger.pack_removed("gone", {"runs": [], "targets": [], "events": 0, "records": {}},
                            decided("remove the pack"), 900, {"t": ["m"]}, OWNER)
    dest = tmp_path / "export"
    svc.export(COORD, run_id, dest)
    loaded = load_export(dest)
    assert loaded.ledger.export() == svc.ledger.export()
    assert loaded.ledger.export()[-1]["op"] == "remove_pack"
    with pytest.raises(GuardError):
        loaded.ledger.pack_removed("x", {}, {}, 0, {}, OWNER)


def test_every_check_is_reproduced(exported, project, capsys):
    results = replay(exported)
    assert outcomes(results) == ["reproduced"] * 4
    assert [r.verdict_then for r in results] == [
        "accepted", "unmet", "accepted", "rejected_with_counterexample"]
    assert [r.verdict_now for r in results] == [r.verdict_then for r in results]
    assert [(r.instance, r.revision, r.target) for r in results] == [
        ("i1", 1, "scoring target"), ("i1", 1, "scoring target"),
        ("i1", 2, "scoring target"), ("i3", 1, "scoring target")]
    assert [r.score_then for r in results] == [7, 12, 6, None]
    assert [r.score_now for r in results] == [r.score_then for r in results]

    index = json.loads((exported / "export.json").read_text())
    events = read_events(exported)
    assert index["run_id"] == exported.parent.name
    assert index["format"] == 1 and index["events"] == len(events)
    assert index["arf_version"] == version("arf-ledger")
    assert events == project.service.ledger.export()  # the whole log
    stored = [p for p in (exported / "artifacts").rglob("*") if p.is_file()]
    assert index["artifacts"] == len(stored)
    assert all(p.parent.name == p.name[:2] for p in stored)
    ledger = project.service.ledger
    named = ({m["content_sha256"] for m in ledger.query("Message")}  # the briefs
             | {c["output_sha256"] for c in ledger.query("CheckRun")}
             | {a["sha256"] for a in ledger.query("Artifact")}
             | {a["candidate_sha256"]
                for a in ledger.query("Artifact", kind="self_check_output")})
    assert hashlib.sha256(b"5").hexdigest() in named
    assert named <= {p.name for p in stored}
    run = project.service.ledger.get("Run", index["run_id"])
    assert (exported / "packs" / run["pack"] / run["pack_hash"] / "pack.toml").is_file()

    assert main([str(exported)]) == 0
    out = capsys.readouterr().out.splitlines()
    lines = [f"{r.attempt_id} revision {r.revision}, instance {r.instance}, scoring target: "
             f"{shown(r.verdict_then, r.score_then)} when recorded at {AT}, "
             f"{shown(r.verdict_now, r.score_now)} now \u2014 reproduced [{r.checkrun_id}]"
             for r in results]
    assert out == [f"Run {index['run_id']}, pack toy-pack, tier smoke: open", *lines,
                   "4 reproduced, 0 different, 0 could not be run"]
    assert main([str(exported), "--json"]) == 0
    listed = json.loads(capsys.readouterr().out)
    assert [r["outcome"] for r in listed] == ["reproduced"] * 4
    assert list(listed[0]) == ["checkrun_id", "attempt_id", "verdict_then", "verdict_now",
                               "outcome", "detail", "instance", "revision", "target",
                               "score_then", "score_now", "recorded_at"]
    assert listed[0]["recorded_at"] == AT
    assert listed[0]["score_now"] == 7


def test_header_names_an_ended_run_with_its_score(project, tmp_path, capsys):
    svc = project.open()
    run_id = recorded_run(svc)
    svc.end_run(OWNER, run_id, decided("end the run"))
    svc.export(COORD, run_id, tmp_path / "export")
    assert main([str(tmp_path / "export")]) == 0
    assert capsys.readouterr().out.splitlines()[0] == (
        f"Run {run_id}, pack toy-pack, tier smoke: ended, final score 6 covering 1 of 2 "
        "instances")


def test_a_hidden_run_replays_as_hidden(project, tmp_path):
    svc = project.open()
    run_id = recorded_run(svc)
    svc.end_run(OWNER, run_id, decided("end the run"))
    svc.set_hidden(OWNER, run_id, True, decided("hide the run"))
    svc.export(COORD, run_id, tmp_path / "export")
    assert load_export(tmp_path / "export").run["hidden"] is True


def test_run_without_checks_says_so(project, tmp_path, capsys):
    svc = project.open()
    run_id = frozen_run(svc)["run_id"]
    svc.export(COORD, run_id, tmp_path / "export")
    assert replay(tmp_path / "export") == []
    assert main([str(tmp_path / "export")]) == 0
    out = capsys.readouterr().out.splitlines()
    assert out[1:] == [f"Run {run_id} records no checks, so there is nothing to run again."]


def test_truncated_event_log_is_refused(exported, tmp_path, capsys):
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    events = read_events(copy)
    last = max(n for n, e in enumerate(events) if e["kind"] == "CheckRun")
    write_events(copy, events[:last])
    with pytest.raises(ExportRefused, match=f"{last} events.*records {len(events)}"):
        replay(copy)
    assert main([str(copy)]) == 2
    assert capsys.readouterr().out == ""


def test_export_naming_a_run_not_in_the_log_is_refused(exported, tmp_path):
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    events = read_events(copy)
    first_run = next(n for n, e in enumerate(events) if e["kind"] == "Run")
    write_events(copy, events[:first_run])
    index = json.loads((copy / "export.json").read_text())
    (copy / "export.json").write_text(json.dumps({**index, "events": first_run}))
    with pytest.raises(ExportRefused, match=f"{index['run_id']}.*not in the event log"):
        replay(copy)
    assert main([str(copy)]) == 2


def test_log_that_breaks_the_ledger_rules_is_refused(exported, tmp_path, capsys):
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    events = read_events(copy)
    next(e for e in events if e["kind"] == "CheckRun")["actor"]["role"] = "worker"
    write_events(copy, rechained(events))
    with pytest.raises(ExportRefused, match="ledger's rules"):
        replay(copy)
    assert main([str(copy)]) == 2
    assert len(capsys.readouterr().err.strip().splitlines()) == 1


def test_export_replaces_an_earlier_one(exported, project):
    (exported / "stale.txt").write_text("from an earlier export")
    run_id = json.loads((exported / "export.json").read_text())["run_id"]
    project.service.export(COORD, run_id, exported)
    assert not (exported / "stale.txt").exists()
    assert outcomes(replay(exported)) == ["reproduced"] * 4


def test_replay_needs_no_ledger(exported_here, project, tmp_path):
    elsewhere = tmp_path / "elsewhere"
    shutil.copytree(exported_here, elsewhere)
    project.close()
    shutil.rmtree(project.root)
    assert not project.arf.exists()
    assert outcomes(replay(elsewhere)) == ["reproduced"] * 4


def test_replay_writes_nothing_in_the_export(exported):
    before = sorted((p.relative_to(exported), p.stat().st_mtime_ns)
                    for p in exported.rglob("*"))
    replay(exported)
    assert sorted((p.relative_to(exported), p.stat().st_mtime_ns)
                  for p in exported.rglob("*")) == before


def test_altered_candidate_is_reported(exported, project):
    first = project.service.ledger.query("CheckRun")[0]
    sha = first["candidate_sha256"]
    (exported / "artifacts" / sha[:2] / sha).write_bytes(b"8")
    results = replay(exported)
    assert outcomes(results) == ["could_not_run", "reproduced", "reproduced", "reproduced"]
    assert results[0].checkrun_id == first["id"] and results[0].verdict_now is None
    assert results[0].detail == (f"the candidate file in the export, artifacts/{sha[:2]}/{sha}, "
                                 "does not match the hash recorded for it")


def test_altered_checker_is_reported(exported, project):
    sha = project.service.ledger.query("CheckRun")[0]["checker_hash"]
    path = exported / "artifacts" / sha[:2] / sha
    path.write_bytes(path.read_bytes() + b"# edited\n")
    results = replay(exported)
    assert outcomes(results) == ["could_not_run"] * 4
    assert results[0].detail == (f"the checker file in the export, artifacts/{sha[:2]}/{sha}, "
                                 "does not match the hash recorded for it")


def test_missing_pack_copy_is_named(exported, project):
    run = project.service.ledger.query("Run")[0]
    shutil.rmtree(exported / "packs")
    results = replay(exported)
    assert outcomes(results) == ["could_not_run"] * 4
    assert results[0].detail == (
        f"the pack copy {run['pack']} {run['pack_hash']} is not in the export: "
        f"packs/{run['pack']}/{run['pack_hash']} does not exist")


def test_missing_candidate_says_it_does_not_exist(exported, project):
    sha = project.service.ledger.query("CheckRun")[0]["candidate_sha256"]
    (exported / "artifacts" / sha[:2] / sha).unlink()
    assert replay(exported)[0].detail == (
        f"the candidate file is not in the export: artifacts/{sha[:2]}/{sha} does not exist")


def edited_first_check(exported, tmp_path, edit):
    """A copy of the export with the first CheckRun's recorded fields changed
    by `edit` and the chain rebuilt."""
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    events = read_events(copy)
    edit(next(e for e in events if e["kind"] == "CheckRun")["data"])
    write_events(copy, rechained(events))
    return copy


def test_checker_that_now_disagrees_is_different(exported, tmp_path, capsys):
    copy = edited_first_check(exported, tmp_path,
                              lambda data: data["exit_codes"].update({"0": "unmet"}))
    results = replay(copy)
    assert outcomes(results) == ["different", "reproduced", "reproduced", "reproduced"]
    assert (results[0].verdict_then, results[0].verdict_now) == ("accepted", "unmet")
    assert main([str(copy)]) == 1
    out = capsys.readouterr().out.splitlines()
    assert out[1].endswith(f"accepted (score 7) when recorded at {AT}, unmet (score 7) now "
                           f"\u2014 different [{results[0].checkrun_id}]")


def test_changed_score_with_the_same_verdict_is_different(exported, tmp_path):
    results = replay(edited_first_check(exported, tmp_path, lambda data: data.update(score=8)))
    assert outcomes(results) == ["different", "reproduced", "reproduced", "reproduced"]
    assert (results[0].score_then, results[0].score_now) == (8, 7)
    assert results[0].detail == "accepted with score 8 when recorded, accepted with score 7 now"


def test_check_without_a_recorded_score_compares_verdicts(exported, tmp_path):
    results = replay(edited_first_check(exported, tmp_path,
                                        lambda data: data.update(score=None)))
    assert outcomes(results) == ["reproduced"] * 4


def test_error_in_one_check_is_reported_for_that_check(exported, tmp_path):
    results = replay(edited_first_check(exported, tmp_path,
                                        lambda data: data.update(params=["beat", 10])))
    assert outcomes(results) == ["could_not_run", "reproduced", "reproduced", "reproduced"]
    assert results[0].detail.startswith("this check could not be run again: ")


def test_check_that_timed_out_and_now_completes_is_different(exported, tmp_path):
    results = replay(edited_first_check(exported, tmp_path,
                                        lambda data: data.update(timed_out=True)))
    assert outcomes(results) == ["different", "reproduced", "reproduced", "reproduced"]
    assert "timed out" in results[0].detail and " when recorded (took " in results[0].detail


def test_check_that_timed_out_and_times_out_again_is_reproduced(exported, tmp_path):
    slow = ["python3", "-c", "import time; time.sleep(30)"]
    results = replay(edited_first_check(exported, tmp_path, lambda data: data.update(
        timed_out=True, timeout_s=0.5, command_template=slow)))
    assert results[0].outcome == "reproduced" and "timed out" in results[0].detail


def test_missing_interpreter_could_not_be_run(exported, tmp_path, monkeypatch):
    empty = tmp_path / "no-programs"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    results = replay(exported)
    assert outcomes(results) == ["could_not_run"] * 4
    assert all("python3" in r.detail and "could not be started" in r.detail for r in results)
    assert main([str(exported)]) == 2


def test_tampered_event_log_is_refused(exported, tmp_path, monkeypatch):
    events = read_events(exported)
    checkrun = next(e for e in events if e["kind"] == "CheckRun")
    checkrun["data"]["verdict"] = "unmet"
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    write_events(copy, events)
    ran = []
    monkeypatch.setattr("arf.verifier.subprocess.run", lambda *a, **k: ran.append(a))
    with pytest.raises(ChainError):
        replay(copy)
    assert ran == []
    assert main([str(copy)]) == 2


def test_an_export_without_its_index_is_not_an_export(exported, tmp_path, capsys):
    copy = tmp_path / "copy"
    shutil.copytree(exported, copy)
    (copy / "export.json").unlink()
    assert main([str(copy)]) == 2
    err = capsys.readouterr().err.strip()
    assert "not an export" in err and len(err.splitlines()) == 1


def test_branch_check_is_replayed(project, tmp_path):
    svc = project.open()
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, draft["draft_id"], decided("freeze the branch's draft"))
    assert svc.request_check(COORD, submitted(svc, run, b"8", target_id=branch))[
        "verdict"] == "accepted"
    assert svc.request_check(COORD, submitted(svc, run, b"7", target_id=branch, worker=W2))[
        "verdict"] == "unmet"
    dest = tmp_path / "export"
    svc.export(COORD, run["run_id"], dest)
    target = svc.ledger.get("Target", branch)
    definition = dest / "branches" / target["definition_hash"]
    assert sorted(p.relative_to(definition).as_posix() for p in definition.rglob("*")
                  if p.is_file()) == sorted(target["definition_files"])
    results = replay(dest)
    assert outcomes(results) == ["reproduced", "reproduced"]
    assert [r.verdict_now for r in results] == ["accepted", "unmet"]


def test_cli_help_and_a_directory_that_is_not_an_export(tmp_path, capsys):
    out = subprocess.run([sys.executable, "-m", "arf.replay", "--help"], capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0 and "arf-replay" in out.stdout
    assert main([str(tmp_path)]) == 2
    err = capsys.readouterr().err.strip()
    assert "not an export" in err and len(err.splitlines()) == 1


@needs_cyoda
def test_check_that_reads_heldout_data(project, packs_root, tmp_path, capsys):
    heldout = tmp_path / "heldout"
    held_pack(packs_root, heldout)
    svc = project.open()
    run = svc.start_run(OWNER, "held-pack", "smoke", "autonomous", decided("start the run"))
    freeze_toy(svc, run["target_id"], "held-pack")
    assert svc.request_check(COORD, work(svc, run, "i1", W1, b"8"))["verdict"] == "accepted"
    assert svc.request_check(COORD, work(svc, run, "i1", W2, b"9"))["verdict"] == "unmet"
    dest = tmp_path / "export"
    svc.export(COORD, run["run_id"], dest)
    recorded = svc.ledger.query("CheckRun")[0]["heldout_hash"]

    assert outcomes(replay(dest, heldout=heldout)) == ["reproduced", "reproduced"]
    assert main([str(dest), "--heldout", str(heldout)]) == 0

    without = replay(dest)
    assert outcomes(without) == ["could_not_run"] * 2
    assert without[0].detail == (
        "this check reads the pack's held-out data, which an export does not carry; run again "
        f"with --heldout DIR pointing at that data (tree hash {recorded})")

    wrong = tmp_path / "other"
    wrong.mkdir()
    (wrong / "limit.txt").write_text("100\n")
    results = replay(dest, heldout=wrong)
    assert outcomes(results) == ["could_not_run"] * 2
    assert "does not match" in results[0].detail and str(wrong) in results[0].detail
    missing = replay(dest, heldout=tmp_path / "nowhere")
    assert "does not exist" in missing[0].detail


@pytest.fixture
def desk_exported(project, packs_root, tmp_path):
    """The export of a run on the desk pack, whose check used a workspace."""
    install_desk(packs_root)
    svc = project.open()
    run = desk_run(svc)
    attempt = work(svc, run, "p1", W1, b"7")
    assert svc.request_check(COORD, attempt)["verdict"] == "accepted"
    dest = tmp_path / "export"
    svc.export(COORD, run["run_id"], dest)
    assert svc.ledger.query("CheckRun")[0]["workspace_rev"] == "r-1"
    return dest


def test_a_check_that_used_a_workspace_is_not_replayed_without_one(desk_exported, capsys):
    results = replay(desk_exported)
    assert outcomes(results) == ["could_not_run"]
    assert results[0].detail.startswith("not replayed: needs a workspace")
    assert main([str(desk_exported)]) == 2
    assert "not replayed: needs a workspace" in capsys.readouterr().out


def test_it_is_replayed_with_one(desk_exported, tmp_path, capsys):
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    assert outcomes(replay(desk_exported, workspace=elsewhere)) == ["reproduced"]
    assert main([str(desk_exported), "--workspace", str(elsewhere)]) == 0
    missing = replay(desk_exported, workspace=tmp_path / "nowhere")
    assert outcomes(missing) == ["could_not_run"] and "does not exist" in missing[0].detail


def test_a_pack_copy_that_does_not_load_is_a_problem_of_the_replay(desk_exported, tmp_path,
                                                                  monkeypatch):
    from arf.pack import PackError

    def broken(root):
        raise PackError(root, ["the manifest is broken"])
    monkeypatch.setattr("arf.replay.load_pack", broken)
    elsewhere = tmp_path / "elsewhere"
    elsewhere.mkdir()
    results = replay(desk_exported, workspace=elsewhere)
    assert outcomes(results) == ["could_not_run"]
    assert "cannot be loaded" in results[0].detail
    assert "the manifest is broken" in results[0].detail
