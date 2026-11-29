"""Content given to a tool as a path: the file is opened once, from the
project's root, and what was opened is what is checked and read."""
import os
import subprocess
import sys
import textwrap
import threading

import pytest

from arf.identity import Session
from arf.ledger import GuardError
from arf.tools import resolve_input

RACE_CALLS = 4000


@pytest.fixture
def places(tmp_path):
    """A project and a data directory beside it, each holding `d/f`."""
    root = tmp_path.resolve()
    project, data_dir = root / "project", root / "data"
    (project / "d").mkdir(parents=True)
    (project / "d" / "f").write_bytes(b"project")
    (data_dir / "cyoda").mkdir(parents=True)
    (data_dir / "cyoda" / "f").write_bytes(b"secret")
    return project, data_dir


def read(project, data_dir, path):
    session = Session("s", os.getpid(), 0.0, project, None, None, None)
    return resolve_input(session, {"path": str(path)}, data_dir)


def test_file_in_the_project_is_read_by_relative_and_absolute_path(places):
    project, data_dir = places
    assert read(project, data_dir, "d/f") == b"project"
    assert read(project, data_dir, "./d/../d/f") == b"project"
    assert read(project, data_dir, project / "d" / "f") == b"project"


def test_symlinked_directory_in_the_path_is_refused(places):
    project, data_dir = places
    os.symlink(data_dir / "cyoda", project / "link")
    for path in ("link/f", project / "link" / "f"):
        with pytest.raises(GuardError, match="symbolic link"):
            read(project, data_dir, path)


def test_symlinked_file_is_refused_even_inside_the_project(places):
    project, data_dir = places
    os.symlink(project / "d" / "f", project / "inside")
    os.symlink(data_dir / "cyoda" / "f", project / "outside")
    for name in ("inside", "outside"):
        with pytest.raises(GuardError, match="symbolic link"):
            read(project, data_dir, name)


def test_path_leaving_the_project_is_refused(places):
    project, data_dir = places
    for path in ("../data/cyoda/f", data_dir / "cyoda" / "f", "/etc/hosts"):
        with pytest.raises(GuardError, match="not a file inside the project"):
            read(project, data_dir, path)


def test_data_directory_inside_the_project_is_refused(tmp_path):
    project = tmp_path.resolve()
    data_dir = project / "data"
    data_dir.mkdir()
    (data_dir / "secret.txt").write_text("7")
    with pytest.raises(GuardError, match="data directory"):
        read(project, data_dir, "data/secret.txt")


def test_fifo_is_refused_without_waiting_for_a_writer(places):
    project, data_dir = places
    os.mkfifo(project / "pipe")
    found = []

    def call():
        try:
            read(project, data_dir, "pipe")
        except GuardError as exc:
            found.append(str(exc))

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    thread.join(timeout=5)
    assert not thread.is_alive(), "the read is waiting for a writer on the FIFO"
    assert len(found) == 1 and "not a regular file" in found[0]


@pytest.mark.parametrize("path, problem", [
    ("d", "not a regular file"),
    ("missing", "cannot be read"),
    ("d/f/under-a-file", "cannot be read"),
    ("nul\x00byte", "cannot be read"),
    ("lone\ud83dsurrogate", "cannot be read"),
])
def test_every_unreadable_path_is_a_tool_error(places, path, problem):
    project, data_dir = places
    with pytest.raises(GuardError, match=problem):
        read(project, data_dir, path)


FLIPPER = textwrap.dedent("""
    import os, sys
    directory, link, parked_directory, parked_link = sys.argv[1:5]
    print("flipping", flush=True)
    while True:
        os.rename(directory, parked_directory)
        os.rename(parked_link, directory)
        os.rename(directory, parked_link)
        os.rename(parked_directory, directory)
""")


def test_swapping_a_directory_for_a_symlink_never_yields_data_directory_bytes(places):
    """Another process keeps replacing `project/d` by a symlink into the data
    directory and back while the path is read."""
    project, data_dir = places
    parked_link = project / "parked-link"
    os.symlink(data_dir / "cyoda", parked_link)
    flipper = subprocess.Popen(
        [sys.executable, "-c", FLIPPER, str(project / "d"), str(parked_link),
         str(project / "parked-directory"), str(parked_link)], stdout=subprocess.PIPE)
    try:
        assert flipper.stdout.readline() == b"flipping\n"
        read_bytes, other_errors = set(), []
        for _ in range(RACE_CALLS):
            try:
                read_bytes.add(read(project, data_dir, "d/f"))
            except GuardError:
                pass
            except Exception as exc:  # anything else would reach the caller as an internal error
                other_errors.append(repr(exc))
    finally:
        flipper.kill()
        flipper.wait()
    assert read_bytes <= {b"project"}, "bytes of the data directory were returned"
    assert other_errors == []
