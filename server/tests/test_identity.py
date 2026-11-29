"""Session identity: which process is the session, by operating-system process identity."""
import os
import socket
import subprocess
import sys
import time

import pytest

import arf.identity
from arf.identity import (ProcessInfo, SessionRegistry, linux_process_info, listening_pids,
                          peer_pid, process_info)

ROOT, WRAPPER, CLAUDE, SHELL, SECOND_CLAUDE, STRANGER = 100, 101, 102, 103, 104, 200


@pytest.fixture
def tree():
    """root -> wrapper -> claude -> shell -> second claude, and a process outside the tree."""
    return {
        ROOT: ProcessInfo(ROOT, 1, 1000.0, "/usr/local/bin/arf-launch"),
        WRAPPER: ProcessInfo(WRAPPER, ROOT, 1001.0, "/usr/local/bin/safehouse"),
        CLAUDE: ProcessInfo(CLAUDE, WRAPPER, 1002.0, "/usr/local/bin/claude"),
        SHELL: ProcessInfo(SHELL, CLAUDE, 1003.0, "/bin/zsh"),
        SECOND_CLAUDE: ProcessInfo(SECOND_CLAUDE, SHELL, 1004.0, "/usr/local/bin/claude"),
        STRANGER: ProcessInfo(STRANGER, 1, 1005.0, "/usr/bin/curl"),
    }


@pytest.fixture
def state_path(tmp_path):
    return tmp_path / "data" / "sessions.json"


@pytest.fixture
def registry(state_path, tree):
    return SessionRegistry(state_path, info=tree.get)


def test_first_descendant_binds(registry, tmp_path):
    session = registry.register(ROOT, tmp_path / "project")
    assert session.pid is None
    bound = registry.session_for(CLAUDE)
    assert bound.id == session.id
    assert (bound.root_pid, bound.root_started, bound.project) == (ROOT, 1000.0, tmp_path / "project")
    assert (bound.pid, bound.pid_started) == (CLAUDE, 1002.0)
    assert registry.session_for(CLAUDE) == bound


def test_later_descendant_is_refused(registry, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    registry.session_for(CLAUDE)
    assert registry.session_for(SHELL) is None


def test_second_claude_started_by_an_agent_is_refused(registry, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    bound = registry.session_for(CLAUDE)
    assert registry.session_for(SECOND_CLAUDE) is None
    assert registry.session_for(CLAUDE) == bound


def test_process_outside_the_tree_is_refused(registry, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    assert registry.session_for(STRANGER) is None
    assert registry.session_for(CLAUDE).pid == CLAUDE


def test_reused_pid_is_refused(registry, tree, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    registry.session_for(CLAUDE)
    tree[CLAUDE] = ProcessInfo(CLAUDE, WRAPPER, 2000.0, "/usr/local/bin/claude")
    assert registry.session_for(CLAUDE) is None


def test_a_root_whose_pid_was_reused_binds_nothing(registry, tree, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    tree[ROOT] = ProcessInfo(ROOT, 1, 3000.0, "/usr/local/bin/arf-launch")
    assert registry.session_for(CLAUDE) is None


def test_registration_survives_reload(registry, state_path, tree, tmp_path):
    session = registry.register(ROOT, tmp_path / "project")
    registry.attach(session.id, "run-1")
    bound = registry.session_for(CLAUDE)
    reloaded = SessionRegistry(state_path, info=tree.get)
    assert reloaded.session_for(CLAUDE) == bound
    assert bound.run_id == "run-1"


def test_dead_root_is_dropped_on_reload(registry, state_path, tree, tmp_path):
    registry.register(ROOT, tmp_path / "project")
    registry.session_for(CLAUDE)
    del tree[ROOT]
    assert SessionRegistry(state_path, info=tree.get).session_for(CLAUDE) is None


def test_sessions_from_another_boot_are_dropped_on_reload(state_path, tree, tmp_path, monkeypatch):
    monkeypatch.setattr(arf.identity, "boot_id", lambda: "boot-a")
    registry = SessionRegistry(state_path, info=tree.get)
    registry.register(ROOT, tmp_path / "project")
    registry.session_for(CLAUDE)
    monkeypatch.setattr(arf.identity, "boot_id", lambda: "boot-b")
    assert SessionRegistry(state_path, info=tree.get).session_for(CLAUDE) is None


def test_attach_and_unregister(registry, tmp_path):
    session = registry.register(ROOT, tmp_path / "project")
    registry.attach(session.id, "run-7")
    assert registry.session_for(CLAUDE).run_id == "run-7"
    registry.unregister(session.id)
    assert registry.session_for(CLAUDE) is None


def test_process_info_reads_this_process():
    me = process_info(os.getpid())
    assert (me.pid, me.ppid) == (os.getpid(), os.getppid())
    assert os.path.isfile(me.path)
    assert me.started <= time.time()
    assert process_info(os.getpid()) == me


def test_process_info_of_an_exited_process_is_none():
    child = subprocess.Popen([sys.executable, "-c", "pass"])
    child.wait(timeout=10)
    assert process_info(child.pid) is None


def test_a_real_child_of_the_root_binds(state_path, tmp_path):
    registry = SessionRegistry(state_path)
    session = registry.register(os.getpid(), tmp_path / "project")
    child = subprocess.Popen([sys.executable, "-c", "import sys; sys.stdin.read()"],
                             stdin=subprocess.PIPE)
    try:
        assert registry.session_for(child.pid).id == session.id
        assert registry.session_for(os.getpid()) is None
    finally:
        child.stdin.close()
        child.wait(timeout=10)


# /proc/<pid>/stat for a process whose command name holds spaces and a ")".
STAT = ("4242 (tmux: a) b) S 4200 4242 4242 0 -1 4194560 3000 0 0 0 12 5 0 0 20 0 1 0 "
        "987654 9000000 400 18446744073709551615 1 1 0 0 0 0 0 4096 0 0 0 0 17 3 0 0 0 0 0\n")


def test_linux_process_info_reads_parent_and_start_from_stat():
    info = linux_process_info(4242, STAT, 100, "/usr/bin/tmux")
    assert info == ProcessInfo(4242, 4200, 9876.54, "/usr/bin/tmux")


def test_peer_pid_ignores_an_lsof_on_path(tmp_path, monkeypatch):
    with listening() as server:
        server_port = server.getsockname()[1]
        fake = tmp_path / "lsof"
        fake.write_text(f"#!/bin/sh\necho p1\necho 'n127.0.0.1:1->127.0.0.1:{server_port}'\n")
        fake.chmod(0o755)
        monkeypatch.setenv("PATH", f"{tmp_path}{os.pathsep}{os.environ['PATH']}")
        assert peer_pid(1, server_port) is None


def listening():
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen()
    return server


def test_peer_pid_finds_this_process():
    with listening() as server:
        with socket.create_connection(server.getsockname()) as client:
            accepted, _ = server.accept()
            with accepted:
                client_port, server_port = client.getsockname()[1], server.getsockname()[1]
                assert peer_pid(client_port, server_port) == os.getpid()


CONNECT_AND_HOLD = """
import socket, sys
client = socket.create_connection(("127.0.0.1", int(sys.argv[1])))
print(client.getsockname()[1], flush=True)
sys.stdin.read()
"""


def test_peer_pid_finds_a_child_process():
    with listening() as server:
        server_port = server.getsockname()[1]
        child = subprocess.Popen([sys.executable, "-c", CONNECT_AND_HOLD, str(server_port)],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            accepted, _ = server.accept()
            with accepted:
                client_port = int(child.stdout.readline())
                assert peer_pid(client_port, server_port) == child.pid
        finally:
            child.stdin.close()
            child.wait(timeout=10)
            child.stdout.close()


def test_peer_pid_of_no_connection_is_none():
    with listening() as server:
        assert peer_pid(1, server.getsockname()[1]) is None


def test_listening_pids_finds_this_process():
    with listening() as server:
        assert listening_pids(server.getsockname()[1]) == {os.getpid()}


def test_listening_pids_ignores_connected_sockets():
    with listening() as server:
        with socket.create_connection(server.getsockname()) as client:
            accepted, _ = server.accept()
            with accepted:
                assert listening_pids(client.getsockname()[1]) == set()
                assert listening_pids(server.getsockname()[1]) == {os.getpid()}


def test_listening_pids_of_a_free_port_is_empty():
    with listening() as server:
        port = server.getsockname()[1]
    assert listening_pids(port) == set()
