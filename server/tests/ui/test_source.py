"""(UI) A project as the UI holds it: its store, its Cyoda instance, its files."""
import hashlib
import json
import os
import shutil
import subprocess

import pytest

from arf.cyoda import client as cyoda_client
from arf.cyoda import instance as instance_module
from arf.cyoda.instance import CyodaInstance
from arf.cyoda.process import boot_id, process_info
from arf.inbox import announce, leave
from arf.project import Project
from arf.ui.source import UiProject
from helpers import Clock, free_ports, needs_cyoda, path_without_cyoda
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
        assert os.getpgid(pid) != os.getpgrp()  # a Ctrl-C in the terminal does not reach it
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
        assert ui.status()["instance"] is None  # nothing was read yet
        assert ui.record().ledger.query("Run")
        assert ui.status()["instance"] == "running"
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


def record_as_the_instance(root, process, ports):
    """Record `process` as the project's Cyoda process on `ports`."""
    info = process_info(process.pid)
    (root / ".arf" / "cyoda" / "cyoda.pid").write_text(json.dumps(
        {"pid": process.pid, "started": info.started, "path": info.path, "boot": boot_id(),
         "ports": ports}))


def no_launch(monkeypatch):
    """Make launching a process fail, and return the list of launches tried."""
    tried = []

    def refuse(*args, **kwargs):
        tried.append(args)
        raise AssertionError("a second process was launched on the project's data directory")

    monkeypatch.setattr(instance_module.subprocess, "Popen", refuse)
    return tried


def kept_ports(root):
    return json.loads((root / ".arf" / "cyoda" / "ports.json").read_text())


@needs_cyoda
def test_a_recorded_process_on_other_ports_is_left_alive_and_nothing_is_launched(
        tmp_path, monkeypatch):
    root = cyoda_project(tmp_path)
    other = subprocess.Popen(["sleep", "60"])
    clock = Clock()
    ui = UiProject(root, clock)
    try:
        record_as_the_instance(root, other, free_ports(3))
        tried = no_launch(monkeypatch)
        with pytest.raises(RuntimeError) as failed:
            ui.record()  # the first start
        clock.now += 2
        with pytest.raises(RuntimeError):
            ui.record()  # and the start after it
        assert tried == []
        assert other.poll() is None and pid_of(root) == other.pid
        assert "left running" in str(failed.value) and "cyoda.log" in str(failed.value)
        assert ui.status()["instance"] == "unavailable"
    finally:
        ui.close()
        assert other.poll() is None  # closing does not stop it either
        other.kill()
        other.wait()


@needs_cyoda
def test_a_recorded_process_that_is_not_ready_in_time_is_left_alive(tmp_path, monkeypatch):
    monkeypatch.setattr(instance_module, "READY_TIMEOUT_S", 1.0)
    root = cyoda_project(tmp_path)
    other = subprocess.Popen(["sleep", "60"])
    ui = UiProject(root)
    try:
        record_as_the_instance(root, other, kept_ports(root))
        tried = no_launch(monkeypatch)
        with pytest.raises(RuntimeError, match="left running"):
            ui.record()
        assert tried == []
        assert other.poll() is None and pid_of(root) == other.pid
        assert ui.status()["instance"] == "unavailable"
    finally:
        ui.close()
        other.kill()
        other.wait()


@needs_cyoda
def test_it_attaches_to_an_instance_a_session_started_on_other_ports(tmp_path):
    root = cyoda_project(tmp_path)
    clock = Clock()
    ui = UiProject(root, clock)
    session = None
    try:
        n = ui.record().last_seq
        ui._instance.stop()  # the UI's instance is gone, and its ports are taken
        ports = free_ports(3)
        (root / ".arf" / "cyoda" / "ports.json").write_text(json.dumps(ports) + "\n")
        session = CyodaInstance(root / ".arf", shutil.which("cyoda"), *ports)
        session.start()
        pid = pid_of(root)
        clock.now += 2
        assert ui.record().last_seq == n and ui.status()["instance"] == "running"
        assert pid_of(root) == pid and session.running()
        ui.close()
        assert session.running()
    finally:
        ui.close()
        if session is not None:
            session.stop()


@needs_cyoda
def test_a_failed_restart_is_raised_and_the_next_read_tries_again(tmp_path, monkeypatch):
    root = cyoda_project(tmp_path)
    ui = UiProject(root)

    def refuse(self, **kwargs):
        raise RuntimeError("port 1 on 127.0.0.1 is already in use")

    try:
        with monkeypatch.context() as patched:
            patched.setattr(CyodaInstance, "start", refuse)
            with pytest.raises(RuntimeError) as failed:
                ui.record()
            message = str(failed.value)
            assert "port 1 on 127.0.0.1 is already in use" in message
            assert str(root / ".arf" / "cyoda" / "cyoda.log") in message
            assert ui.status()["instance"] == "unavailable"
        assert ui.record().ledger.query("Run")
        assert ui.status()["instance"] == "running"
    finally:
        ui.close()


@needs_cyoda
def test_it_sends_cyoda_no_write(tmp_path, monkeypatch):
    root = cyoda_project(tmp_path)
    calls = []
    watching = [False]
    real = cyoda_client.http

    def recording(method, url, *args, **kwargs):
        if watching[0]:
            calls.append((method, url))
        return real(method, url, *args, **kwargs)

    def read(ui):
        """What the UI reads, with every request it sends recorded."""
        watching[0] = True
        try:
            return ui.record()
        finally:
            watching[0] = False

    monkeypatch.setattr(cyoda_client, "http", recording)
    clock = Clock()
    ui = UiProject(root, clock)
    session = Project(root)
    try:
        first = read(ui)  # starts the instance and lists the events
        assert first.ledger.query("Run")
        svc = session.open()  # a session adopts the instance and writes
        svc.log_message(first.ledger.query("Run")[0]["id"], "owner", "main-session", b"One.")
        clock.now += 2
        second = read(ui)  # searches for the events after the last one read
        assert second.last_seq > first.last_seq
        svc.log_message(first.ledger.query("Run")[0]["id"], "owner", "main-session", b"Two.")
        session.close()  # the session ends and stops the instance
        clock.now += 2
        third = read(ui)  # starts the instance again, and searches
        assert third.last_seq > second.last_seq
    finally:
        session.close()
        ui.close()
    assert sum("/search/direct/" in u for _, u in calls) >= 2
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


def test_disk_sums_a_tree_and_names_what_it_cannot_measure(tmp_path):
    root = tmp_path / "project"
    (root / "a" / "b").mkdir(parents=True)
    (root / "a" / "one").write_bytes(b"123")
    (root / "a" / "b" / "two").write_bytes(b"45678")
    ui = UiProject(root)
    assert ui.disk(root / "a") == 8 and ui.disk(root / "a" / "one") == 3
    assert ui.disk(root / "missing") is None
    assert ui.disk(root.parent) is None
    (root / "link").symlink_to(root / "a")
    assert ui.disk(root / "link") is None


def test_disk_does_not_follow_a_link_inside_a_tree(tmp_path):
    root = tmp_path / "project"
    (root / "a").mkdir(parents=True)
    (root / "a" / "one").write_bytes(b"123")
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "big").write_bytes(b"x" * 1000)
    (root / "a" / "dir").symlink_to(outside)
    (root / "a" / "file").symlink_to(outside / "big")
    assert UiProject(root).disk(root / "a") == 3


def test_disk_is_kept_for_ten_seconds(tmp_path):
    root = tmp_path / "project"
    root.mkdir()
    (root / "f").write_bytes(b"12")
    clock = Clock()
    ui = UiProject(root, clock)
    assert ui.disk(root) == 2
    (root / "g").write_bytes(b"123")
    clock.now += 9
    assert ui.disk(root) == 2
    clock.now += 2
    assert ui.disk(root) == 5


def test_ports_are_the_ports_kept_for_the_instance(tmp_path):
    ui = UiProject(tmp_path)
    assert ui.ports() is None == ui._ports()
    (tmp_path / ".arf" / "cyoda").mkdir(parents=True)
    (tmp_path / ".arf" / "cyoda" / "ports.json").write_text("[1, 2, 3]")
    assert ui.ports() == [1, 2, 3] == ui._ports()


def test_an_entry_that_vanishes_while_walking_is_skipped(tmp_path, monkeypatch):
    root = tmp_path / "project"
    root.mkdir()
    (root / "a").write_bytes(b"123")
    (root / "b").write_bytes(b"45")
    import arf.ui.source as source

    real_scandir = os.scandir

    class Gone:
        def __init__(self, entry):
            self._entry, self.path = entry, entry.path

        def is_symlink(self):
            return self._entry.is_symlink()

        def is_dir(self, **kw):
            return self._entry.is_dir(**kw)

        def is_file(self, **kw):
            return self._entry.is_file(**kw)

        def stat(self, **kw):
            if self._entry.name == "a":
                raise FileNotFoundError(self.path)
            return self._entry.stat(**kw)

    class Scan:
        def __init__(self, path):
            self._scan = real_scandir(path)

        def __enter__(self):
            return (Gone(e) for e in self._scan.__enter__())

        def __exit__(self, *exc):
            return self._scan.__exit__(*exc)

    monkeypatch.setattr(source.os, "scandir", Scan)
    assert UiProject(root).disk(root) == 2
