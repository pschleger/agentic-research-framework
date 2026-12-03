"""The project's run record in `.arf/`: created on first use, locked to one
process, kept on the store it was created on."""
import json
import os
import signal
import socket
import subprocess
import sys

import pytest

from arf import removal
from arf.cyoda.instance import CyodaInstance
from arf.cyoda.ledger import CyodaLedger
from arf.cyoda.process import boot_id, process_info
from arf.ledger import FileLedger, GuardError
from arf.project import Project, ProjectBusy, StoreUnavailable

from helpers import OWNER, add_pack, decided, needs_cyoda, path_without_cyoda


@pytest.fixture
def project(packs_root):
    return packs_root.parent


@pytest.fixture
def no_cyoda(tmp_path, monkeypatch):
    path = path_without_cyoda(tmp_path)
    monkeypatch.setenv("PATH", path)
    return path


def in_process(code, project, path, **kwargs):
    """A Python process running `code` with `project` as `root`."""
    env = {**os.environ, "PATH": path}
    return subprocess.Popen([sys.executable, "-c", code, str(project)], env=env, text=True,
                            stdin=subprocess.PIPE, stdout=subprocess.PIPE, **kwargs)


def test_nothing_is_created_until_opened(project, no_cyoda):
    p = Project(project)
    assert p.exists() is False
    assert p.store == "file"
    assert p.last_run() is None
    assert not (project / ".arf").exists()


def test_store_is_file_without_cyoda(project, no_cyoda):
    p = Project(project)
    try:
        svc = p.open()
        assert p.exists()
        assert isinstance(svc.ledger, FileLedger)
        assert (project / ".arf" / "store").read_text().strip() == "file"
        run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
        assert (project / ".arf" / "ledger" / "events.jsonl").is_file()
        assert (project / ".arf" / "packs" / "toy-pack").is_dir()
        assert svc.packs.source("toy-pack") == project / "packs" / "toy-pack"
        sha = svc.ledger.put_artifact(b"7")
        assert (project / ".arf" / "artifacts" / sha[:2] / sha).read_bytes() == b"7"
        assert svc.ledger.get("Run", run["run_id"])["pack"] == "toy-pack"
    finally:
        p.close()


@pytest.mark.parametrize("store", ["file", pytest.param("cyoda", marks=needs_cyoda)])
def test_the_project_clock_times_the_record(project, store, monkeypatch):
    """The record's events and the service's own times come from one clock."""
    monkeypatch.setenv("ARF_STORE", store)
    p = Project(project, clock=lambda: 1_800_000_000.0)
    try:
        svc = p.open()
        assert svc.clock() == 1_800_000_000.0
        svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
        assert {e["at"] for e in svc.ledger.export()} == {"2027-01-15T08:00:00Z"}
    finally:
        p.close()


@needs_cyoda
def test_store_is_cyoda_when_installed(project):
    p = Project(project)
    try:
        svc = p.open()
        assert p.store == "cyoda"
        assert isinstance(svc.ledger, CyodaLedger)
        assert (project / ".arf" / "store").read_text().strip() == "cyoda"
        ports = json.loads((project / ".arf" / "cyoda" / "ports.json").read_text())
        assert len(set(ports)) == 3
        sha = svc.ledger.put_artifact(b"7")
        assert (project / ".arf" / "artifacts" / sha[:2] / sha).read_bytes() == b"7"
        pid = json.loads((project / ".arf" / "cyoda" / "cyoda.pid").read_text())["pid"]
    finally:
        p.close()
    assert process_info(pid) is None


def test_record_keeps_its_store(project, tmp_path, no_cyoda, monkeypatch):
    p = Project(project)
    run = p.open().start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
    p.close()
    # A cyoda binary appears on PATH later; running it would leave a mark.
    fake = tmp_path / "fake-bin"
    fake.mkdir()
    (fake / "cyoda").write_text(f"#!/bin/sh\ntouch {tmp_path / 'cyoda-ran'}\n")
    (fake / "cyoda").chmod(0o755)
    monkeypatch.setenv("PATH", f"{fake}{os.pathsep}{no_cyoda}")
    again = Project(project)
    assert again.store == "file"
    try:
        svc = again.open()
        assert isinstance(svc.ledger, FileLedger)
        assert svc.ledger.get("Run", run["run_id"])["state"] == "open"
    finally:
        again.close()
    assert not (tmp_path / "cyoda-ran").exists()


def broken_cyoda(tmp_path, no_cyoda, monkeypatch):
    """Put a `cyoda` that exits at once on PATH."""
    bin_dir = tmp_path / "broken-bin"
    bin_dir.mkdir()
    (bin_dir / "cyoda").write_text("#!/bin/sh\nexit 1\n")
    (bin_dir / "cyoda").chmod(0o755)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{no_cyoda}")


def test_a_new_record_whose_cyoda_fails_is_not_pinned_to_it(project, tmp_path, no_cyoda,
                                                            monkeypatch):
    broken_cyoda(tmp_path, no_cyoda, monkeypatch)
    p = Project(project)
    with pytest.raises(StoreUnavailable) as refused:
        p.open()
    message = str(refused.value)
    log = str(project / ".arf" / "cyoda" / "cyoda.log")
    assert message.count(log) == 1
    assert "ARF_STORE=file" in message
    assert not (project / ".arf" / "store").exists()
    monkeypatch.setenv("ARF_STORE", "file")
    try:
        assert isinstance(p.open().ledger, FileLedger)
    finally:
        p.close()
    assert (project / ".arf" / "store").read_text().strip() == "file"


def test_a_cyoda_record_that_cannot_start_is_left_as_it_is(project, tmp_path, no_cyoda,
                                                          monkeypatch):
    (project / ".arf").mkdir()
    (project / ".arf" / "store").write_text("cyoda\n")
    broken_cyoda(tmp_path, no_cyoda, monkeypatch)
    monkeypatch.setenv("ARF_STORE", "file")  # ignored: the record exists
    with pytest.raises(StoreUnavailable) as refused:
        Project(project).open()
    message = str(refused.value)
    assert "record is in Cyoda" in message and "Nothing was changed" in message
    assert message.count(str(project / ".arf" / "cyoda" / "cyoda.log")) == 1
    assert (project / ".arf" / "store").read_text().strip() == "cyoda"


def test_arf_store_chooses_the_store_of_a_new_record(project, tmp_path, no_cyoda,
                                                     monkeypatch):
    broken_cyoda(tmp_path, no_cyoda, monkeypatch)
    monkeypatch.setenv("ARF_STORE", "file")
    assert Project(project).store == "file"
    monkeypatch.setenv("ARF_STORE", "sqlite")
    with pytest.raises(StoreUnavailable, match="ARF_STORE"):
        Project(project).open()
    monkeypatch.setenv("ARF_STORE", "cyoda")
    monkeypatch.setenv("PATH", no_cyoda)
    with pytest.raises(StoreUnavailable, match="ARF_STORE"):
        Project(project).open()
    assert not (project / ".arf" / "store").exists()


def test_the_record_is_kept_out_of_git(project, no_cyoda):
    p = Project(project)
    try:
        p.open()
    finally:
        p.close()
    assert (project / ".arf" / ".gitignore").read_text() == "*\n"


def test_kept_ports_of_a_dead_instance_that_are_taken_are_not_used(tmp_path):
    """A recorded process on the kept ports counts only while it runs."""
    listener = socket.socket()
    listener.bind(("127.0.0.1", 0))
    listener.listen()
    try:
        taken = listener.getsockname()[1]
        instance = CyodaInstance(tmp_path, "/bin/false", taken, taken + 1, taken + 2)
        instance._prepare_dir()
        me = process_info(os.getpid())
        record = {"pid": os.getpid(), "started": me.started, "path": me.path,
                  "boot": boot_id(), "ports": [taken, taken + 1, taken + 2]}
        instance.pid_path.write_text(json.dumps(record))
        assert instance.ports_held_elsewhere() is False  # its own, running
        instance.pid_path.write_text(json.dumps({**record, "started": me.started + 1}))
        assert instance.ports_held_elsewhere() is True  # recorded, but not running
    finally:
        listener.close()


def test_cyoda_record_without_the_binary_says_so(project, no_cyoda):
    (project / ".arf").mkdir()
    (project / ".arf" / "store").write_text("cyoda\n")
    p = Project(project)
    for _ in range(2):  # the refusal leaves the project unlocked
        with pytest.raises(StoreUnavailable, match="cyoda"):
            p.open()
    assert not (project / ".arf" / "ledger").exists()


HOLD = """import sys
from arf.project import Project
p = Project(sys.argv[1])
p.open()
print("open", flush=True)
sys.stdin.read()
p.close()
"""


def test_second_opener_is_told_the_project_is_busy(project, no_cyoda):
    holder = in_process(HOLD, project, no_cyoda)
    try:
        assert holder.stdout.readline() == "open\n"
        with pytest.raises(ProjectBusy, match="another session"):
            Project(project).open()
    finally:
        holder.communicate("")
    p = Project(project)
    try:
        p.open()
    finally:
        p.close()


READ_LAST_RUN = """import sys
from arf.project import Project
print(Project(sys.argv[1]).last_run())
"""


def test_last_run_survives_a_new_process(project, no_cyoda):
    p = Project(project)
    assert p.last_run() is None
    try:
        run = p.open().start_run(OWNER, "toy-pack", "smoke", "autonomous", decided())
        p.remember_run(run["run_id"])
    finally:
        p.close()
    reader = in_process(READ_LAST_RUN, project, no_cyoda)
    out, _ = reader.communicate("")
    assert out.strip() == run["run_id"]


START_AND_WAIT = """import sys
from arf.ledger import Actor
from arf.project import Project
svc = Project(sys.argv[1]).open()
run = svc.start_run(Actor("owner", "human_owner"), "toy-pack", "smoke", "autonomous",
                    {"question": "Start?", "answer": "Yes."})
print(run["run_id"], flush=True)
sys.stdin.read()
"""


@needs_cyoda
def test_cyoda_left_running_is_taken_over(project):
    """A process that opened the project is killed, leaving its Cyoda
    instance running; the next opener uses that instance, with the run."""
    starter = in_process(START_AND_WAIT, project, os.environ["PATH"])
    try:
        run_id = starter.stdout.readline().strip()
        assert run_id
    finally:
        starter.send_signal(signal.SIGKILL)
        starter.communicate()
    record = json.loads((project / ".arf" / "cyoda" / "cyoda.pid").read_text())
    p = Project(project)
    try:
        svc = p.open()
        assert svc.ledger.get("Run", run_id)["state"] == "open"
        # The same process: taken over, not replaced.
        assert json.loads((project / ".arf" / "cyoda" / "cyoda.pid").read_text()) == record
    finally:
        p.close()
    assert process_info(record["pid"]) is None


def ended_run(svc, pack="toy-pack"):
    run_id = svc.start_run(OWNER, pack, "smoke", "autonomous", decided("start the run"))["run_id"]
    svc.end_run(OWNER, run_id, decided("end the run"))
    return run_id


def prepared(svc, pack):
    return svc.remove_pack(OWNER, pack, [], decided("remove the pack"))


def test_session_json_forgets_a_removed_run(project, no_cyoda):
    p = Project(project)
    try:
        svc = p.open()
        ended_run(svc)
        add_pack(svc, project / "packs", "other-pack")
        other = ended_run(svc, "other-pack")
        # The run last worked on is of a pack that stays: it is remembered still.
        p.remember_run(other)
        p.remove(lambda service: prepared(service, "toy-pack"))
        assert p.last_run() == other
        svc = p.open()
        p.remove(lambda service: prepared(service, "other-pack"))
        assert p.last_run() is None
        assert not (project / ".arf" / "session.json").exists()
    finally:
        p.close()


def log_of(project):
    return (project / ".arf" / "ledger" / "events.jsonl").read_bytes()


def test_a_removal_on_a_store_this_process_has_not_open_is_refused_before_anything_is_written(
        project, no_cyoda):
    p = Project(project)
    try:
        svc = p.open()
        ended_run(svc)
        done = prepared(svc, "toy-pack")
        # The record says Cyoda, and this process runs no Cyoda instance for it.
        (project / ".arf" / "store").write_text("cyoda\n")
        before = log_of(project)
        with pytest.raises(GuardError, match="not open in this process. Nothing was changed"):
            p.remove(lambda service: done)
        assert log_of(project) == before
        assert not os.path.lexists(project / ".arf" / "removal")
        assert (project / "packs" / "toy-pack").is_dir() and p.service is svc
    finally:
        p.close()


def test_an_interrupted_removal_on_cyoda_without_cyoda_changes_nothing(project, no_cyoda):
    p = Project(project)
    try:
        svc = p.open()
        ended_run(svc)
        removal.write_journal(p.arf, prepared(svc, "toy-pack"), "cyoda")
    finally:
        p.close()
    (project / ".arf" / "store").write_text("cyoda\n")
    before = log_of(project)
    with pytest.raises(StoreUnavailable, match="not on PATH"):
        Project(project).open()
    assert log_of(project) == before and removal.pending(project / ".arf") is not None
    assert (project / "packs" / "toy-pack").is_dir()


def test_an_interrupted_removal_for_another_store_stops_opening(project, no_cyoda):
    p = Project(project)
    try:
        svc = p.open()
        ended_run(svc)
        removal.write_journal(p.arf, prepared(svc, "toy-pack"), "cyoda")
    finally:
        p.close()
    before = log_of(project)
    with pytest.raises(StoreUnavailable, match="cyoda"):
        Project(project).open()
    assert log_of(project) == before and (project / "packs" / "toy-pack").is_dir()


def test_a_journal_that_cannot_be_read_stops_opening(project, no_cyoda):
    p = Project(project)
    try:
        p.open()
    finally:
        p.close()
    (project / ".arf" / "removal").mkdir()
    (project / ".arf" / "removal" / "journal.json").write_text("{not json")
    with pytest.raises(StoreUnavailable, match="removal"):
        Project(project).open()
