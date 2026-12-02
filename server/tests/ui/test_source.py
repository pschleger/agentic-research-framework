"""(UI) A project as the UI holds it: its store, its Cyoda instance, its files."""
import hashlib
import json
import shutil

import pytest

from arf.cyoda import client as cyoda_client
from arf.cyoda.process import process_info
from arf.inbox import announce, leave
from arf.project import Project
from arf.ui.source import UiProject
from helpers import Clock, needs_cyoda, path_without_cyoda
from make_demo import make_demo


def test_a_file_store_project_is_read_without_taking_its_lock(demo):
    root, _ = demo
    project = Project(root)
    project.open()  # a session holds the ledger lock
    try:
        ui = UiProject(root)
        status = ui.status()
        assert status["store"] == "file" and status["record"] is True
        assert status["name"] == root.name and status["path"] == str(root)
        assert status["instance"] is None and status["problem"] is None
        assert ui.record().ledger.query("Run")
    finally:
        project.close()


def test_new_events_show_after_a_second(demo):
    root, ids = demo
    clock = Clock()
    ui = UiProject(root, clock)
    before = ui.record().last_seq
    svc = Project(root).open()
    svc.end_run(*_owner_end(ids["open"]))
    assert ui.record().last_seq == before  # copy younger than a second
    clock.now += 1.5
    assert ui.record().last_seq > before


def _owner_end(run_id):
    from helpers import OWNER, decided
    return OWNER, run_id, decided("end the run")


def test_a_project_without_a_record(tmp_path):
    s = UiProject(tmp_path).status()
    assert s["record"] is False and s["store"] is None and s["instance"] is None
    assert UiProject(tmp_path).record().last_seq == 0


def test_a_damaged_log_gives_the_earlier_record_and_names_the_fault(demo):
    root, _ = demo
    clock = Clock()
    ui = UiProject(root, clock)
    earlier = ui.record()
    assert ui.status()["read_problem"] is None
    log = root / ".arf" / "ledger" / "events.jsonl"
    with log.open("ab") as f:
        f.write(b"this is not json\n")
    clock.now += 2
    rec = ui.record()
    assert rec.last_seq == earlier.last_seq and rec.ledger.query("Run")
    assert "line" in ui.status()["read_problem"] and "JSON" in ui.status()["read_problem"]


def test_a_damaged_log_before_any_read_gives_an_empty_record(tmp_path):
    arf = tmp_path / ".arf"
    (arf / "ledger").mkdir(parents=True)
    (arf / "store").write_text("file\n")
    (arf / "ledger" / "events.jsonl").write_bytes(b"not json\n")
    ui = UiProject(tmp_path)
    assert ui.record().last_seq == 0 and ui.status()["read_problem"]


def test_the_read_problem_clears_when_the_log_reads_again(demo):
    root, _ = demo
    clock = Clock()
    ui = UiProject(root, clock)
    ui.record()
    log = root / ".arf" / "ledger" / "events.jsonl"
    good = log.read_bytes()
    log.write_bytes(good + b"not json\n")
    clock.now += 2
    ui.record()
    assert ui.status()["read_problem"]
    log.write_bytes(good)
    clock.now += 2
    ui.record()
    assert ui.status()["read_problem"] is None


def test_a_run_gives_its_pack_copy(demo):
    root, ids = demo
    ui = UiProject(root)
    run = ui.record().ledger.get("Run", ids["ended"])
    assert ui.pack(run).name == "toy-pack"


def test_a_missing_pack_copy_gives_none(demo):
    root, ids = demo
    ui = UiProject(root)
    run = ui.record().ledger.get("Run", ids["ended"])
    shutil.rmtree(root / ".arf" / "packs" / run["pack"] / run["pack_hash"])
    assert ui.pack(run) is None
    assert ui.pack({"pack": "toy-pack"}) is None


def test_an_artifact_is_read_by_its_hash(demo):
    root, _ = demo
    ui = UiProject(root)
    data = b"held by hash"
    sha = hashlib.sha256(data).hexdigest()
    path = root / ".arf" / "artifacts" / sha[:2] / sha
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    assert ui.artifact(sha) == data
    with pytest.raises(KeyError):
        ui.artifact(hashlib.sha256(b"unknown").hexdigest())


def test_artifact_refuses_what_is_not_a_hash(demo):
    root, _ = demo
    ui = UiProject(root)
    for bad in ("../store", "ab", "g" * 64, "A" * 64):
        with pytest.raises(KeyError):
            ui.artifact(bad)


def test_closing_a_file_store_project_is_harmless(demo):
    root, _ = demo
    ui = UiProject(root)
    ui.record()
    ui.close()


# ---- Cyoda ---------------------------------------------------------------

def cyoda_project(tmp_path):
    root = tmp_path / "demo"
    make_demo(root, store="cyoda")
    return root


def pid_of(root):
    return json.loads((root / ".arf" / "cyoda" / "cyoda.pid").read_text())["pid"]


@needs_cyoda
def test_it_starts_the_instance_and_stops_it_on_close(tmp_path):
    root = cyoda_project(tmp_path)
    assert not (root / ".arf" / "cyoda" / "cyoda.pid").exists()  # make_demo left none
    ui = UiProject(root)
    try:
        assert ui.status()["store"] == "cyoda"
        assert ui.record().ledger.query("Run")
        assert ui.status()["instance"] == "running"
        pid = pid_of(root)
    finally:
        ui.close()
    assert process_info(pid) is None


@needs_cyoda
def test_it_attaches_to_a_sessions_instance_and_leaves_it(tmp_path):
    root = cyoda_project(tmp_path)
    project = Project(root)
    project.open()
    fd = announce(root / ".arf")
    try:
        ui = UiProject(root)
        assert ui.record().ledger.query("Run")
        ui.close()
        assert project._cyoda.running()
    finally:
        leave(root / ".arf", fd)
        project.close()


@needs_cyoda
def test_it_leaves_an_instance_it_started_when_a_session_serves_the_project(tmp_path):
    root = cyoda_project(tmp_path)
    ui = UiProject(root)
    fd = None
    try:
        ui.record()
        pid = pid_of(root)
        fd = announce(root / ".arf")
        ui.close()
        assert process_info(pid) is not None
    finally:
        if fd is not None:
            leave(root / ".arf", fd)
        stopper = Project(root)
        stopper._cyoda = stopper._instance(shutil.which("cyoda"))
        stopper._cyoda.start()  # adopts the one left running
        stopper.close()


@needs_cyoda
def test_it_recovers_when_the_instance_is_stopped(tmp_path):
    root = cyoda_project(tmp_path)
    clock = Clock()
    ui = UiProject(root, clock)
    try:
        n = ui.record().last_seq
        ui._instance.stop()  # as a session ending would stop it
        clock.now += 2
        assert ui.record().last_seq == n and ui.status()["instance"] == "running"
        assert ui._instance.running()
    finally:
        ui.close()


@needs_cyoda
def test_it_sends_cyoda_no_write(tmp_path, monkeypatch):
    root = cyoda_project(tmp_path)
    calls = []
    real = cyoda_client.http

    def recording(method, url, *args, **kwargs):
        calls.append((method, url))
        return real(method, url, *args, **kwargs)

    monkeypatch.setattr(cyoda_client, "http", recording)
    ui = UiProject(root)
    try:
        assert ui.record().ledger.query("Run")
    finally:
        ui.close()
    assert calls
    assert all(m == "GET" or "/oauth/token" in u or "/search/direct/" in u for m, u in calls)


@needs_cyoda
def test_without_the_cyoda_binary_it_says_so(tmp_path, monkeypatch):
    root = cyoda_project(tmp_path)
    monkeypatch.setenv("PATH", path_without_cyoda(tmp_path))
    ui = UiProject(root)
    status = ui.status()
    assert "cyoda" in status["problem"] and status["instance"] == "unavailable"
    assert ui.record().last_seq == 0
    ui.close()


@needs_cyoda
def test_without_a_client_secret_it_says_so(tmp_path):
    root = cyoda_project(tmp_path)
    (root / ".arf" / "cyoda" / "client.json").unlink()
    ui = UiProject(root)
    status = ui.status()
    assert "client.json" in status["problem"] and status["instance"] == "unavailable"
    assert ui.record().last_seq == 0
    ui.close()
