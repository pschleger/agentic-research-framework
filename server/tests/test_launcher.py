"""`arf`, the launcher the owner runs outside any session, and `bin/arf-setup`.

Each test runs the launcher as the owner does, as a separate process with a
temporary data directory, and a stand-in session command: a `python -c`
script. A server the launcher starts outlives it, so each test stops it."""
import json
import os
import pty
import shutil
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

import pytest

from arf import config, control, identity, launcher
from arf.cyoda.instance import CyodaInstance
from arf.cyoda.ledger import CyodaLedger
from arf.serverd import running_server

from helpers import (EXEC_PATH, OWNER, SESSION_EXECUTABLE, TOY, free_ports, needs_cyoda,
                     path_without_cyoda, server_config, stop_recorded_cyoda)
from ledger_client import Client, ToolError, free_port
from test_serverd import base, data_dir  # noqa: F401  (fixtures)
from test_serverd import cyoda_ports, setup

TESTS = Path(__file__).resolve().parent
REPO = TESTS.parent.parent


@pytest.fixture
def stop_server(data_dir):
    """Stop, at teardown, any server a test caused to start on `data_dir`, and
    any Cyoda instance left there."""
    yield
    try:
        if running_server(data_dir) is None:
            return
        control.request(data_dir / "control.sock", {"op": "stop"})
        deadline = time.monotonic() + 30
        while running_server(data_dir) is not None:
            assert time.monotonic() < deadline, "the server did not stop"
            time.sleep(0.05)
    finally:
        stop_recorded_cyoda(data_dir)


@pytest.fixture
def project(packs_root):
    return packs_root.parent


@pytest.fixture
def arf(data_dir, project, stop_server):
    """Run `arf ARGS` in the project with the stand-in session command
    `python -c script`, on a free port unless the configuration is already
    written. Return the finished process, its output captured."""

    def run(*args, script="pass", env=None, stdin=subprocess.DEVNULL, configure=True):
        if configure and not (data_dir / "config.toml").exists():
            file_config(data_dir, [sys.executable, "-c", script])
        return subprocess.run(
            [sys.executable, "-m", "arf.launcher", *args], cwd=project, stdin=stdin,
            capture_output=True, text=True, timeout=120,
            env={**os.environ, "ARF_DATA_DIR": str(data_dir), **(env or {})})
    return run


def file_config(data_dir, command, port=None):
    """Write the configuration: the file store, and `command` as the session
    command, on `port` or a free one."""
    config.save(server_config(data_dir, port or free_port(), command, "file"))


def control_status(data_dir):
    return control.request(data_dir / "control.sock", {"op": "status"})


def recording(path: Path) -> str:
    """A stand-in that writes its arguments and the control status to `path`."""
    return textwrap.dedent(f"""
        import json, os, sys
        sys.path.insert(0, {str(TESTS)!r})
        from arf import control
        status = control.request(os.path.join(os.environ["ARF_DATA_DIR"], "control.sock"),
                                 {{"op": "status"}})
        plugin_json = os.path.join(sys.argv[2], ".claude-plugin", "plugin.json")
        with open({str(path)!r}, "w") as f:
            json.dump({{"argv": sys.argv[1:], "cwd": os.getcwd(), "status": status,
                        "plugin_json": os.path.isfile(plugin_json)}}, f)
    """)


# A stand-in that posts a hook report and calls the `status` tool as the
# session would, once and at once, and prints the result.
SESSION = textwrap.dedent(f"""
    import json, os, sys
    sys.path.insert(0, {str(TESTS)!r})
    from ledger_client import Client
    client = Client(sys.argv[1] if not sys.argv[1].startswith("--") else os.environ["ARF_TEST_URL"])
    code = client.report("status", {{}}, "toolu_first").status_code
    if code != 200:
        print(code)
        sys.exit(3)
    print(json.dumps(client.call("status", {{}})))
""")


def cyoda_config(data_dir, store="cyoda"):
    """Write a configuration on `store` with free ports for the server and
    Cyoda, naming no cyoda binary."""
    config.save(server_config(data_dir, free_port(), ["unused"], store, None, *free_ports(3)))


def test_setup_writes_config_and_prints_paths(data_dir):
    done = setup(data_dir, "--store", "file", "--session-command", "wrap", "claude", "--flag")
    assert done.returncode == 0, done.stderr
    assert data_dir.stat().st_mode & 0o777 == 0o700
    assert config.load(data_dir) == config.Config(
        data_dir, 47615, ["wrap", "claude", "--flag"], "file",
        session_executable=SESSION_EXECUTABLE)
    package = launcher.plugin_dir().parent
    assert (package / "plugin" / ".claude-plugin" / "plugin.json").is_file()
    out = " ".join(done.stdout.split())
    assert str(data_dir.resolve()) in out
    # The environment the server runs from: its interpreter and dependencies, and
    # the package itself, which lies outside it in an editable install.
    assert f"Installed code: {Path(sys.prefix).resolve()}" in out
    assert str(Path(sys.base_prefix).resolve()) in out  # the interpreter and its stdlib
    assert str(package) in out
    assert ("must not grant access to the data directory, and must grant read but not write "
            "access to the installed code") in out


def test_setup_records_the_directories_programs_are_found_on(data_dir, tmp_path):
    toolchain = tmp_path / "toolchain"
    toolchain.mkdir()
    system = ["/usr/bin", "/bin", "/usr/sbin", "/sbin"]
    done = setup(data_dir, "--store", "file")
    assert done.returncode == 0, done.stderr
    assert config.load(data_dir).exec_path == system
    done = setup(data_dir, "--store", "file", "--exec-path", str(toolchain))
    assert done.returncode == 0, done.stderr
    recorded = [str(toolchain.resolve()), *system]
    assert config.load(data_dir).exec_path == recorded
    out = " ".join(done.stdout.split())
    assert "Programs from: " + " ".join(recorded) in out
    assert ("read but not write access to the installed code, to the directories programs "
            "are run from") in out
    # Setup run again without the option keeps what is recorded.
    assert setup(data_dir, "--store", "file").returncode == 0
    assert config.load(data_dir).exec_path == recorded
    refused = setup(data_dir, "--store", "file", "--exec-path", str(tmp_path / "missing"))
    assert refused.returncode == 2 and "is not a directory" in refused.stderr
    assert config.load(data_dir).exec_path == recorded


SYSTEM_PATH = "/usr/bin:/bin:/usr/sbin:/sbin"


def test_setup_records_where_the_claude_on_path_really_is(data_dir, tmp_path):
    versions = tmp_path / "share" / "claude" / "versions"
    versions.mkdir(parents=True)
    (versions / "2.1.0").write_bytes(b"\xcf\xfa\xed\xfe compiled program")
    (versions / "2.1.0").chmod(0o755)
    (tmp_path / "bin").mkdir()
    (tmp_path / "bin" / "claude").symlink_to(versions / "2.1.0")
    done = setup(data_dir, "--store", "file", session_executable=None,
                 env={"PATH": f"{tmp_path / 'bin'}:{SYSTEM_PATH}"})
    assert done.returncode == 0, done.stderr
    assert config.load(data_dir).session_executable == [str(versions.resolve())]
    out = " ".join(done.stdout.split())
    assert f"Session program: {versions.resolve()}" in out
    assert "and to the session program" in out
    # Setup run again keeps the record, whatever PATH holds.
    again = setup(data_dir, "--store", "file", session_executable=None,
                  env={"PATH": SYSTEM_PATH})
    assert again.returncode == 0, again.stderr
    assert config.load(data_dir).session_executable == [str(versions.resolve())]


def test_setup_names_the_session_executable_explicitly(data_dir, tmp_path):
    node = tmp_path / "node"
    node.write_text("")
    done = setup(data_dir, "--store", "file", session_executable=[str(node), str(tmp_path)],
                 env={"PATH": SYSTEM_PATH})
    assert done.returncode == 0, done.stderr
    assert config.load(data_dir).session_executable == [str(node.resolve()),
                                                        str(tmp_path.resolve())]
    refused = setup(data_dir, "--store", "file", session_executable=[str(tmp_path / "gone")])
    assert refused.returncode == 2 and "does not exist" in refused.stderr


def test_setup_fails_when_it_cannot_tell_the_session_executable(data_dir):
    done = setup(data_dir, "--store", "file", session_executable=None, env={"PATH": SYSTEM_PATH})
    assert done.returncode == 2
    assert "no `claude` is on PATH" in done.stderr and "--session-executable" in done.stderr
    assert not (data_dir / "config.toml").exists()


def test_setup_does_not_take_a_script_for_the_session_executable(data_dir, tmp_path):
    """A `claude` that is a script runs under an interpreter, and the
    interpreter is what the session's process executes: setup cannot tell
    which, and asks."""
    (tmp_path / "bin").mkdir()
    script = tmp_path / "bin" / "claude"
    script.write_text("#!/usr/bin/env node\n")
    script.chmod(0o755)
    done = setup(data_dir, "--store", "file", session_executable=None,
                 env={"PATH": f"{tmp_path / 'bin'}:{SYSTEM_PATH}"})
    assert done.returncode == 2
    assert f"{script.resolve()}, the `claude` on PATH, is a script" in done.stderr
    assert "--session-executable" in done.stderr
    assert not (data_dir / "config.toml").exists()


def test_setup_says_when_a_server_is_still_running(arf, data_dir, project):
    file_config(data_dir, ["unused"])
    quiet = setup(data_dir, "--store", "file")
    assert quiet.returncode == 0 and "still running" not in quiet.stdout
    assert arf("pack", "add", str(project / "packs" / TOY)).returncode == 0  # starts the server
    pid = running_server(data_dir)
    done = setup(data_dir, "--store", "file")
    assert done.returncode == 0, done.stderr
    out = " ".join(done.stdout.split())
    assert f"The ledger server is still running (pid {pid})" in out
    assert "`arf stop`" in out and running_server(data_dir) == pid


def fake_cyoda(tmp_path, output, status=0):
    binary = tmp_path / "cyoda"
    binary.write_text(f"#!/bin/sh\necho '{output}'\nexit {status}\n")
    binary.chmod(0o755)
    return str(binary)


@pytest.mark.parametrize("output, warned", [
    ("cyoda version 0.9.1 (abc1234)", None),
    ("cyoda 0.9.1", None),
    ("cyoda version 0.10.0 (abc1234)", "is version 0.10.0"),
    ("cyoda version 0.9.10", "is version 0.9.10"),
    ("no version here", "did not say its version"),
])
def test_cyoda_version_other_than_the_tested_one_is_warned_about(tmp_path, output, warned):
    warning = launcher.cyoda_version_warning(fake_cyoda(tmp_path, output))
    if warned is None:
        assert warning is None
    else:
        assert warned in warning and "0.9.1" in warning


def test_cyoda_that_cannot_report_its_version_is_warned_about(tmp_path):
    assert "did not say its version" in launcher.cyoda_version_warning(
        fake_cyoda(tmp_path, "", status=3))
    assert "did not say its version" in launcher.cyoda_version_warning(
        str(tmp_path / "missing"))


def test_setup_refuses_program_directories_that_would_open_the_data_directory(base, data_dir):
    """Under the home directory, a `bin` directory on exec_path makes its
    installation readable to checkers. One whose installation contains the
    data directory is refused, and so is one inside the data directory."""
    home = {"HOME": str(base.parent)}  # the data directory is <home>/<base>/data
    (base / "bin").mkdir()
    for directory in (base / "bin", data_dir / "tools"):
        directory.mkdir(parents=True, exist_ok=True)
        done = setup(data_dir, "--store", "file", "--exec-path", str(directory), env=home)
        assert done.returncode == 2, done.stdout
        assert "data directory" in done.stderr and str(directory) in done.stderr
        assert not (data_dir / "config.toml").exists()
    (base / "tools" / "bin").mkdir(parents=True)
    done = setup(data_dir, "--store", "file", "--exec-path", str(base / "tools" / "bin"),
                 env=home)
    assert done.returncode == 0, done.stderr


def test_setup_without_a_terminal_records_claude(data_dir):
    done = setup(data_dir, "--store", "file")
    assert done.returncode == 0, done.stderr
    assert config.load(data_dir).session_command == ["claude"]


def test_setup_without_cyoda_names_the_install_command(data_dir):
    done = setup(data_dir, env={"PATH": path_without_cyoda()})
    assert done.returncode == 2
    assert ("curl -fsSL https://github.com/cyoda/cyoda-go/releases/download/v0.9.1/install.sh "
            "| CYODA_VERSION=v0.9.1 CYODA_COSIGN_VERIFY=required sh") in done.stderr
    assert "--store file" in done.stderr
    assert not (data_dir / "config.toml").exists()


@needs_cyoda
def test_setup_provisions_cyoda_and_names_its_binary(data_dir, stop_server):
    cyoda_config(data_dir)
    done = setup(data_dir)
    assert done.returncode == 0, done.stderr
    binary = os.path.abspath(shutil.which("cyoda"))
    assert config.load(data_dir).cyoda_path == binary
    assert "warning" not in done.stderr  # the cyoda the tests run with is the tested version
    out = " ".join(done.stdout.split())
    assert f"Ledger store: cyoda Cyoda binary: {binary}" in out
    assert f"Cyoda data: {data_dir / 'cyoda'} (provisioned)" in out
    installed = out[out.index("Installed code:"):out.index("Plugin:")]
    assert binary in installed and str(Path(binary).resolve()) in installed
    assert (data_dir / "cyoda" / "client.json").is_file()
    # Setup leaves no Cyoda running, and a second run provisions the same instance.
    assert stop_recorded_cyoda(data_dir) is None
    assert all(not identity.listening_pids(port) for port in cyoda_ports(data_dir))
    assert setup(data_dir).returncode == 0
    assert stop_recorded_cyoda(data_dir) is None


@needs_cyoda
@pytest.mark.parametrize("running", ["file", "cyoda"])
def test_setup_starts_no_second_cyoda_beside_a_running_server(arf, data_dir, project,
                                                              running):
    cyoda_config(data_dir, running)
    if running == "cyoda":
        assert setup(data_dir).returncode == 0
    assert arf("pack", "add", str(project / "packs" / TOY)).returncode == 0  # starts the server
    before = (data_dir / "config.toml").read_text()
    pid = control_status(data_dir).get("cyoda_pid")
    done = setup(data_dir, "--store", "cyoda")
    if running == "file":
        assert done.returncode == 1
        assert "running on the file store" in done.stderr and "arf stop" in done.stderr
        assert (data_dir / "config.toml").read_text() == before
        assert not (data_dir / "cyoda").exists()
    else:
        assert done.returncode == 0, done.stderr
        assert "provisioned; the running ledger server uses it" in done.stdout
        assert control_status(data_dir)["cyoda_pid"] == pid
        assert CyodaInstance(data_dir)._recorded()["pid"] == pid


@needs_cyoda
def test_a_halted_ledger_is_reopened_with_arf_reopen(arf, data_dir, project):
    cyoda_config(data_dir)
    assert setup(data_dir).returncode == 0
    assert arf("pack", "add", str(project / "packs" / TOY)).returncode == 0
    settings = config.load(data_dir)
    control.request(data_dir / "control.sock", {"op": "register_session",
                                                "root_pid": os.getpid(), "project": str(project)})
    client = Client(f"http://127.0.0.1:{settings.port}")
    try:
        run = client.call("start_run", {"pack": TOY, "tier": "smoke",
                                        "mode": "autonomous"})["run_id"]
        # Another writer appends to the event log behind the server's back, so
        # the server's next event takes a seq that is already used.
        instance = CyodaInstance(data_dir, *cyoda_ports(data_dir))
        other = CyodaLedger(instance.client(), data_dir / "ledger" / "artifacts")
        other.create("Target", {"pack": "elsewhere", "version": 1, "role": "scoring",
                                "statement": "written by another writer",
                                "baseline_rev": "b1"}, OWNER)
        change = {"run_id": run, "mode": "hands_on"}
        with pytest.raises(ToolError, match="already holds another event") as halted:
            client.call("set_mode", change)
        status = arf("status")
        assert status.returncode == 0
        pid = control_status(data_dir)["cyoda_pid"]
        assert f"ledger store: cyoda (pid {pid}; 0 records behind the event log)" in status.stdout
        assert f"the ledger takes no writes: {halted.value}" in status.stdout
        assert "`arf reopen`" in status.stdout
        reopened = arf("reopen")
        assert reopened.returncode == 0, reopened.stderr
        assert "reopened the ledger from the cyoda store" in reopened.stdout
        assert "takes no writes" not in arf("status").stdout
        client.call("set_mode", change)
        assert client.call("run_state", {"run_id": run})["mode"] == "hands_on"
        statements = [t["statement"] for t in client.call(
            "query", {"kind": "Target", "fields": ["statement"]})]
        assert "written by another writer" in statements
    finally:
        client.close()


def test_launcher_starts_the_server_and_runs_the_command(arf, data_dir, project):
    marker = project / "marker"
    assert running_server(data_dir) is None
    done = arf(script=f"open({str(marker)!r}, 'w').write('ran'); raise SystemExit(7)")
    assert done.returncode == 7, done.stderr
    assert marker.read_text() == "ran"
    assert running_server(data_dir) is not None  # the server outlives the launcher


def test_a_relative_data_directory_is_the_same_for_the_server(data_dir, stop_server):
    marker = data_dir.parent / "marker"
    file_config(data_dir, [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"])
    done = subprocess.run([sys.executable, "-m", "arf.launcher"], cwd=data_dir.parent,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=120,
                          env={**os.environ, "ARF_DATA_DIR": data_dir.name})
    assert done.returncode == 0, done.stderr
    assert marker.exists() and running_server(data_dir) is not None


def test_launched_command_is_the_registered_session(arf, data_dir, project):
    port = free_port()
    file_config(data_dir, [sys.executable, "-c", SESSION], port)
    url = f"http://127.0.0.1:{port}"
    done = arf(env={"ARF_TEST_URL": url})
    assert done.returncode == 0, done.stdout + done.stderr
    assert json.loads(done.stdout.splitlines()[-1])["session"]
    direct = subprocess.run([sys.executable, "-c", SESSION, url], cwd=project,
                            capture_output=True, text=True, timeout=60)
    assert (direct.returncode, direct.stdout.strip()) == (3, "403")


# A stand-in session that first has a child with another executable, `curl`,
# post a hook report, as a start-up hook or an MCP server planted in the
# project's settings could before Claude's own first call; then calls itself.
RACED_SESSION = textwrap.dedent(f"""
    import json, os, subprocess, sys
    sys.path.insert(0, {str(TESTS)!r})
    from ledger_client import Client
    url = os.environ["ARF_TEST_URL"]
    planted = subprocess.run(
        ["/usr/bin/curl", "--silent", "--noproxy", "*", "--output", os.devnull,
         "--write-out", "%{{http_code}}", "--header", "Content-Type: application/json",
         "--data", json.dumps({{"hook_event_name": "PreToolUse", "tool_use_id": "toolu_x",
                               "tool_name": "mcp__plugin_arf_ledger__status"}}),
         url + "/hook"], capture_output=True, text=True, timeout=60)
    client = Client(url)
    print(json.dumps({{"planted": planted.stdout,
                       "session": client.call("status", {{}})["session"]}}))
""")


def test_a_planted_process_that_calls_first_is_not_the_session(arf, data_dir, project):
    port = free_port()
    file_config(data_dir, [sys.executable, "-c", RACED_SESSION], port)
    done = arf(env={"ARF_TEST_URL": f"http://127.0.0.1:{port}"})
    assert done.returncode == 0, done.stdout + done.stderr
    seen = json.loads(done.stdout.splitlines()[-1])
    assert seen["planted"] == "403" and seen["session"]


def test_the_session_is_found_below_a_wrapper(arf, data_dir, project):
    """The session command is a wrapper that starts the stand-in as its child,
    as a sandbox wrapper starts Claude: the root is not the session, and the
    process below it with the session's executable is."""
    port = free_port()
    file_config(data_dir, ["/bin/sh", "-c", 'printf wrapped; "$0" -c "$1" "$2"; exit $?',
                           sys.executable, SESSION, f"http://127.0.0.1:{port}"], port)
    done = arf()
    assert done.returncode == 0, done.stdout + done.stderr
    last = done.stdout.splitlines()[-1]
    assert last.startswith("wrapped")  # the wrapper ran, and the stand-in below it
    assert json.loads(last.removeprefix("wrapped"))["session"]


def test_no_session_starts_without_a_recorded_session_executable(arf, data_dir, project):
    marker = project / "marker"
    config.save(server_config(data_dir, free_port(),
                              [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"],
                              "file", session_executable=[]))
    done = arf()
    assert done.returncode == 2
    assert "no session executable is recorded" in done.stderr and "arf setup" in done.stderr
    assert not marker.exists() and running_server(data_dir) is None


def test_extra_arguments_reach_the_command(arf, project):
    record = project / "record.json"
    done = arf("--", "--resume", "two words", script=recording(record))
    assert done.returncode == 0, done.stderr
    argv = json.loads(record.read_text())["argv"]
    assert argv[0] == "--plugin-dir" and argv[2:] == ["--resume", "two words"]


def test_plugin_is_loaded_through_plugin_dir(arf, project):
    record = project / "record.json"
    done = arf(script=recording(record))
    assert done.returncode == 0, done.stderr
    seen = json.loads(record.read_text())
    assert seen["argv"][0] == "--plugin-dir"
    assert seen["plugin_json"]  # the directory held .claude-plugin/plugin.json meanwhile
    assert seen["cwd"] == str(project.resolve())
    plugin = Path(seen["argv"][1])
    # A port other than the default: the copy is removed when the session ends.
    assert not plugin.exists()


def test_plugin_dir_is_the_installed_plugin_unless_overridden(monkeypatch, tmp_path):
    monkeypatch.delenv("ARF_PLUGIN_DIR", raising=False)
    installed = launcher.plugin_dir()
    assert installed == Path(launcher.__file__).resolve().parent / "plugin"
    assert json.loads((installed / ".claude-plugin" / "plugin.json").read_text())["name"] == "arf"
    monkeypatch.setenv("ARF_PLUGIN_DIR", str(tmp_path))
    assert launcher.plugin_dir() == tmp_path


def fake_plugin(root: Path) -> Path:
    (root / ".claude-plugin").mkdir(parents=True)
    (root / ".claude-plugin" / "plugin.json").write_text('{"name": "arf"}')
    (root / ".mcp.json").write_text('{"url": "http://127.0.0.1:47615/mcp"}')
    (root / "hooks").mkdir()
    (root / "hooks" / "hooks.json").write_text('["http://127.0.0.1:47615/hook", "47615"]')
    return root


def test_the_default_port_uses_the_installed_plugin(monkeypatch, tmp_path):
    plugin = fake_plugin(tmp_path / "plugin")
    monkeypatch.setenv("ARF_PLUGIN_DIR", str(plugin))
    with launcher.session_plugin_dir(47615) as given:
        assert given == plugin


def test_another_port_uses_a_rewritten_copy(monkeypatch, tmp_path):
    plugin = fake_plugin(tmp_path / "plugin")
    monkeypatch.setenv("ARF_PLUGIN_DIR", str(plugin))
    with launcher.session_plugin_dir(50123) as given:
        assert given != plugin
        assert (given / ".claude-plugin" / "plugin.json").read_text() == '{"name": "arf"}'
        assert (given / ".mcp.json").read_text() == '{"url": "http://127.0.0.1:50123/mcp"}'
        assert ((given / "hooks" / "hooks.json").read_text()
                == '["http://127.0.0.1:50123/hook", "47615"]')
    assert not given.exists()
    assert (plugin / ".mcp.json").read_text() == '{"url": "http://127.0.0.1:47615/mcp"}'


def test_launched_plugin_copy_names_the_configured_port(arf, data_dir, project, tmp_path):
    plugin = fake_plugin(tmp_path / "plugin")
    port = free_port()
    copied = project / "copied"
    script = (f"import shutil, sys; shutil.copytree(sys.argv[2], {str(copied)!r})")
    file_config(data_dir, [sys.executable, "-c", script], port)
    done = arf(env={"ARF_PLUGIN_DIR": str(plugin)})
    assert done.returncode == 0, done.stderr
    assert (copied / ".mcp.json").read_text() == f'{{"url": "http://127.0.0.1:{port}/mcp"}}'


def test_packs_in_the_project_are_registered(arf, data_dir, project):
    done = arf()
    assert done.returncode == 0, done.stderr
    assert TOY in done.stdout
    assert control_status(data_dir)["packs"] == [TOY]  # transcripts/ holds no pack.toml


def test_a_pack_that_does_not_validate_is_reported_and_skipped(arf, data_dir, project):
    (project / "packs" / "broken").mkdir()
    (project / "packs" / "broken" / "pack.toml").write_text("[pack]\nname = \"broken\"\n")
    marker = project / "marker"
    done = arf(script=f"open({str(marker)!r}, 'w').write('ran')")
    assert done.returncode == 0, done.stderr
    assert "broken" in done.stderr and "skipped" in done.stderr
    assert marker.exists()
    assert control_status(data_dir)["packs"] == [TOY]


def test_a_pack_holding_a_symbolic_link_is_reported_and_skipped(arf, data_dir, project,
                                                                tmp_path):
    secret = tmp_path / "secret.txt"
    secret.write_text("s3cret")
    linked = project / "packs" / "linked"
    shutil.copytree(project / "packs" / TOY, linked)
    manifest = linked / "pack.toml"
    manifest.write_text(manifest.read_text().replace('name = "toy-pack"', 'name = "linked"'))
    (linked / "fixtures" / "notes.txt").symlink_to(secret)
    (project / "packs" / "whole").symlink_to(project / "packs" / TOY)
    done = arf()
    assert done.returncode == 0, done.stderr
    assert "fixtures/notes.txt is a symbolic link" in done.stderr
    assert "the pack directory is a symbolic link" in done.stderr
    assert control_status(data_dir)["packs"] == [TOY]
    assert not [p for p in (data_dir / "packs").rglob("*")
                if p.is_file() and b"s3cret" in p.read_bytes()]


def test_a_packs_directory_that_is_a_link_registers_nothing(arf, data_dir, project):
    (project / "packs").rename(project / "elsewhere")
    (project / "packs").symlink_to(project / "elsewhere")
    done = arf()
    assert done.returncode == 0, done.stderr
    assert "is a symbolic link; its packs are not registered" in done.stderr
    assert control_status(data_dir)["packs"] == []


def ship_checker(project):
    """Make the project's toy pack ship its checker: the manifest records the
    file's hash and two authors. Return the hash."""
    from test_serverd import shipped
    return shipped(project / "packs")[1]


def frozen_checkers(data_dir):
    """The Checker records of the server's file ledger, read once it stopped."""
    control.request(data_dir / "control.sock", {"op": "stop"})
    deadline = time.monotonic() + 30
    while running_server(data_dir) is not None:
        assert time.monotonic() < deadline, "the server did not stop"
        time.sleep(0.05)
    from arf.ledger import FileLedger
    ledger = FileLedger(data_dir / "ledger")
    return ledger.query("Checker"), ledger.query("CheckerDraft")


def test_a_shipped_checker_is_not_frozen_without_the_owners_answer(arf, data_dir, project):
    sha = ship_checker(project)
    done = arf()  # no terminal to ask on
    assert done.returncode == 0, done.stderr
    assert f"registered pack {TOY}" in done.stdout
    assert f"the checker shipped with pack {TOY} (sha256 {sha[:12]}" in done.stdout
    assert "is not frozen (no terminal to ask on)" in done.stdout
    assert "--adopt-checker" in done.stdout
    assert frozen_checkers(data_dir) == ([], [])


@pytest.mark.parametrize("answer, frozen", [("y", True), ("n", False), ("", False)])
def test_a_shipped_checker_is_frozen_when_the_owner_agrees(arf, data_dir, project, answer,
                                                           frozen):
    sha = ship_checker(project)
    primary, secondary = pty.openpty()
    try:
        os.write(primary, (answer + "\n").encode())
        done = arf(stdin=secondary)
    finally:
        os.close(primary)
        os.close(secondary)
    assert done.returncode == 0, done.stderr
    assert (f"Freeze the checker shipped with pack {TOY} (sha256 {sha[:12]}, authors "
            "author-a, author-b)? [y/N]") in done.stdout
    checkers, drafts = frozen_checkers(data_dir)
    assert ([c["sha256"] for c in checkers] == [sha]) is frozen
    assert len(drafts) == (2 if frozen else 0)


def test_pack_add_freezes_a_shipped_checker_only_with_its_option(arf, data_dir, project):
    sha = ship_checker(project)
    pack = str(project / "packs" / TOY)
    file_config(data_dir, ["unused"])
    plain = arf("pack", "add", pack)
    assert plain.returncode == 0 and "is not frozen" in plain.stdout
    adopted = arf("pack", "add", pack, "--adopt-checker")
    assert adopted.returncode == 0, adopted.stderr
    assert "its shipped checker is frozen as checker-" in adopted.stdout
    again = arf("pack", "add", pack, "--adopt-checker")  # nothing left to adopt
    assert again.returncode == 0 and "frozen" not in again.stdout
    checkers, _ = frozen_checkers(data_dir)
    assert [c["sha256"] for c in checkers] == [sha]


def test_a_shipped_checker_that_fails_its_fixtures_is_reported(arf, data_dir, project):
    checker = project / "packs" / TOY / "checker.py"
    checker.write_text("print('{\"verdict\": \"better\", \"score\": 1}')\n")
    ship_checker(project)
    file_config(data_dir, ["unused"])
    done = arf("pack", "add", str(project / "packs" / TOY), "--adopt-checker")
    assert done.returncode == 1
    assert "was not frozen" in done.stderr and "fails the pack's fixtures" in done.stderr
    assert frozen_checkers(data_dir) == ([], [])


def registered_hash(data_dir, name=TOY):
    return json.loads((data_dir / "packs" / name / "current.json").read_text())["tree_hash"]


def test_changed_pack_is_kept_when_not_a_terminal(arf, data_dir, project):
    assert arf().returncode == 0
    before = registered_hash(data_dir)
    (project / "packs" / TOY / "SPEC.md").write_text("A different specification.\n")
    done = arf()
    assert done.returncode == 0, done.stderr
    assert TOY in done.stdout and "modified: SPEC.md" in done.stdout
    assert f"keeping the registered copy of {TOY}" in done.stdout
    assert registered_hash(data_dir) == before


@pytest.mark.parametrize("answer, kept", [("y", False), ("", True)])
def test_changed_pack_is_registered_when_the_owner_agrees(arf, data_dir, project, answer, kept):
    assert arf().returncode == 0
    before = registered_hash(data_dir)
    (project / "packs" / TOY / "SPEC.md").write_text("A different specification.\n")
    primary, secondary = pty.openpty()
    try:
        os.write(primary, (answer + "\n").encode())
        done = arf(stdin=secondary)
    finally:
        os.close(primary)
        os.close(secondary)
    assert done.returncode == 0, done.stderr
    assert f"Register the changed pack {TOY}? [y/N]" in done.stdout
    assert (registered_hash(data_dir) == before) is kept


def test_session_is_unregistered_on_exit(arf, data_dir, project):
    record = project / "record.json"
    assert arf(script=recording(record)).returncode == 0
    during = json.loads(record.read_text())["status"]["sessions"]
    assert [s["project"] for s in during] == [str(project.resolve())]
    assert control_status(data_dir)["sessions"] == []


@pytest.mark.parametrize("signum", [signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT])
def test_session_is_unregistered_when_the_launcher_is_terminated(arf, data_dir, project, signum):
    """The launcher forwards the signal to the session and, when the session
    has ended, unregisters it: also when the terminal hangs up or quits."""
    started = project / "started"
    script = textwrap.dedent(f"""
        import signal, sys, time
        signal.signal({int(signum)}, lambda *_: sys.exit(5))
        open({str(started)!r}, "w").close()
        time.sleep(60)
    """)
    file_config(data_dir, [sys.executable, "-c", script])
    process = subprocess.Popen([sys.executable, "-m", "arf.launcher"], cwd=project,
                               stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                               stderr=subprocess.PIPE, text=True,
                               env={**os.environ, "ARF_DATA_DIR": str(data_dir)})
    try:
        deadline = time.monotonic() + 60
        while not (started.exists() and control_status(data_dir)["sessions"]):
            assert process.poll() is None and time.monotonic() < deadline, process.stderr.read()
            time.sleep(0.05)
        process.send_signal(signum)
        assert process.wait(timeout=30) == 5
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    assert control_status(data_dir)["sessions"] == []


def test_missing_session_command_is_reported(arf, data_dir):
    file_config(data_dir, [])
    done = arf()
    assert done.returncode == 2
    assert "arf setup" in done.stderr
    assert running_server(data_dir) is None


def test_a_session_command_that_cannot_run_exits_127(arf, data_dir):
    file_config(data_dir, ["/nonexistent/session-command"])
    done = arf()
    assert done.returncode == 127
    assert "/nonexistent/session-command" in done.stderr
    assert control_status(data_dir)["sessions"] == []


def test_no_session_starts_when_registration_fails(monkeypatch, data_dir, tmp_path):
    marker = tmp_path / "marker"
    file_config(data_dir, [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"])
    monkeypatch.setenv("ARF_DATA_DIR", str(data_dir))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(launcher, "ensure_server", lambda settings: None)

    def refuse(settings, message):
        raise launcher.LaunchError(f"{message['op']} refused")
    monkeypatch.setattr(launcher, "_answer", refuse)
    with pytest.raises(launcher.LaunchError, match="register_session refused"):
        launcher.launch([])
    time.sleep(0.5)
    assert not marker.exists()


def test_the_command_runs_only_once_registered(monkeypatch, data_dir, tmp_path):
    marker = tmp_path / "marker"
    file_config(data_dir, [sys.executable, "-c", f"open({str(marker)!r}, 'w').close()"])
    monkeypatch.setenv("ARF_DATA_DIR", str(data_dir))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(launcher, "ensure_server", lambda settings: None)
    seen = []

    def slow_registration(settings, message):
        if message["op"] == "register_session":
            time.sleep(1.0)  # longer than the command takes to start and run
            seen.append(marker.exists())
            return {"session": "s1"}
        return {}
    monkeypatch.setattr(launcher, "_answer", slow_registration)
    assert launcher.launch([]) == 0
    assert seen == [False] and marker.exists()


def test_a_gate_ended_before_registration_completes_is_unregistered(monkeypatch, data_dir,
                                                                    tmp_path):
    file_config(data_dir, [sys.executable, "-c", "pass"])
    monkeypatch.setenv("ARF_DATA_DIR", str(data_dir))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(launcher, "ensure_server", lambda settings: None)
    sent = []

    def answer(settings, message):
        sent.append(message["op"])
        if message["op"] == "register_session":
            os.kill(message["root_pid"], signal.SIGKILL)  # as a forwarded signal might
            time.sleep(0.5)
            return {"session": "s1"}
        return {}
    monkeypatch.setattr(launcher, "_answer", answer)
    assert launcher.launch([]) == 128 + signal.SIGKILL
    assert sent == ["register_session", "unregister_session"]


def test_the_command_starts_with_default_signal_handling(arf, data_dir):
    # An ignored SIGPIPE would survive exec: `yes` would then report the broken
    # pipe instead of dying of it quietly.
    file_config(data_dir, ["sh", "-c", "yes | head -1"])
    done = arf()
    assert done.returncode == 0, done.stderr
    assert done.stdout.endswith("y\n") and "Broken pipe" not in done.stderr


def test_an_interrupt_during_registration_ends_the_gate_quietly(monkeypatch, capfd, data_dir,
                                                                tmp_path):
    file_config(data_dir, [sys.executable, "-c", "pass"])
    monkeypatch.setenv("ARF_DATA_DIR", str(data_dir))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(launcher, "ensure_server", lambda settings: None)

    def answer(settings, message):
        if message["op"] == "register_session":
            time.sleep(0.5)  # the gate is up and waiting
            os.kill(message["root_pid"], signal.SIGINT)
            time.sleep(0.5)
            return {"session": "s1"}
        return {}
    monkeypatch.setattr(launcher, "_answer", answer)
    assert launcher.launch([]) == 128 + signal.SIGINT
    assert "KeyboardInterrupt" not in capfd.readouterr().err


class FakeServerProcess:
    """A server process that is alive until told otherwise."""
    returncode = None

    def poll(self):
        return self.returncode


def waiting_launcher(monkeypatch, data_dir, healthy):
    """`ensure_server` with a server that is started and alive, whose pid file
    is not written yet, and that answers when `healthy()` says so."""
    process = FakeServerProcess()
    recorded = []
    monkeypatch.setattr(launcher.subprocess, "Popen", lambda *args, **kwargs: process)
    monkeypatch.setattr(launcher, "running_server",
                        lambda _: 4242 if recorded or healthy() else None)
    monkeypatch.setattr(launcher, "_healthy", lambda port: bool(recorded.append(1)) or healthy())
    monkeypatch.setattr(launcher, "START_NOTICE", 0.2)
    return process, config.Config(data_dir)


def test_a_server_slow_to_start_is_waited_for_with_a_notice(monkeypatch, capsys, data_dir):
    """A server that reads a long event log answers late. The launcher waits
    for as long as the process is alive, and says after a while that it does."""
    ready = time.monotonic() + 1.5
    monkeypatch.setattr(launcher, "START_TIMEOUT", 0.5, raising=False)  # no fixed limit applies
    _, settings = waiting_launcher(monkeypatch, data_dir, lambda: time.monotonic() > ready)
    launcher.ensure_server(settings)
    assert time.monotonic() > ready
    notices = [line for line in capsys.readouterr().err.splitlines() if "waiting" in line]
    assert len(notices) == 1 and "server.log" in notices[0]


def test_a_server_that_exits_before_it_answers_is_reported(monkeypatch, capsys, data_dir):
    process, settings = waiting_launcher(monkeypatch, data_dir, lambda: False)
    threading.Timer(0.5, lambda: setattr(process, "returncode", 2)).start()
    monkeypatch.setattr(launcher, "running_server", lambda _: None)
    with pytest.raises(launcher.LaunchError, match="exited with status 2") as failed:
        launcher.ensure_server(settings)
    assert "server.log" in str(failed.value) and "server.err" in str(failed.value)


def test_the_servers_own_errors_are_kept_beside_its_log(arf, data_dir, project):
    assert arf("pack", "add", str(project / "packs" / TOY)).returncode == 0  # starts the server
    errors = (data_dir / "server.err").read_text()
    assert "listening on 127.0.0.1" in errors  # what the server writes to standard error
    assert (data_dir / "server.err").stat().st_mode & 0o077 == 0


def test_a_slow_control_reply_is_waited_for(monkeypatch, capsys):
    path = Path(tempfile.mkdtemp(dir="/tmp"))
    try:
        released = threading.Event()

        def slow(message):
            released.wait(30)
            return {"ok": message["op"]}
        control.serve(path / "control.sock", slow)
        threading.Timer(1.0, released.set).start()
        monkeypatch.setattr(launcher, "WAIT_NOTICE", 0.2)
        settings = config.Config(path)
        assert launcher._answer(settings, {"op": "register_pack"}) == {"ok": "register_pack"}
        assert "waiting for the ledger server" in capsys.readouterr().err
    finally:
        released.set()
        shutil.rmtree(path, ignore_errors=True)


def test_owner_commands_reach_the_server(arf, data_dir, project):
    file_config(data_dir, ["unused"])
    assert "not running" in arf("status").stdout
    added = arf("pack", "add", str(project / "packs" / TOY))
    assert added.returncode == 0, added.stderr
    assert TOY in added.stdout
    (project / "packs" / TOY / "SPEC.md").write_text("A different specification.\n")
    before = registered_hash(data_dir)
    assert arf("pack", "add", str(project / "packs" / TOY), "--accept-changes").returncode == 0
    assert registered_hash(data_dir) != before
    heldout = project / "heldout-source"
    heldout.mkdir()
    (heldout / "h1.txt").write_text("42\n")
    imported = arf("heldout", "import", TOY, str(heldout))
    assert imported.returncode == 0, imported.stderr
    assert (data_dir / "heldout" / TOY / "h1.txt").read_text() == "42\n"
    refused = arf("export", "run-999999")
    assert refused.returncode == 1 and "run-999999" in refused.stderr
    status = arf("status")
    assert status.returncode == 0 and TOY in status.stdout
    assert "ledger store: file" in status.stdout and "takes no writes" not in status.stdout
    stopped = arf("stop")
    assert stopped.returncode == 0, stopped.stderr
    assert running_server(data_dir) is None


def test_setup_script_is_posix_and_installs_from_its_own_root(tmp_path):
    script = REPO / "bin" / "arf-setup"
    assert subprocess.run(["sh", "-n", str(script)]).returncode == 0
    stubs, tools, log = tmp_path / "stubs", tmp_path / "tools", tmp_path / "calls"
    stubs.mkdir()
    tools.mkdir()
    (stubs / "uv").write_text(textwrap.dedent(f"""\
        #!/bin/sh
        echo "uv $*" >> {log}
        if [ "$1 $2 $3" = "tool dir --bin" ]; then echo {tools}; fi
    """))
    (tools / "arf").write_text(f'#!/bin/sh\necho "arf $*" >> {log}\n')
    for stub in (stubs / "uv", tools / "arf"):
        stub.chmod(0o755)
    home = tmp_path / "home"
    home.mkdir()
    done = subprocess.run(["sh", str(script), "--session-command", "claude"], cwd=tmp_path,
                          capture_output=True, text=True, timeout=60,
                          env={"PATH": f"{stubs}:/usr/bin:/bin", "HOME": str(home)})
    assert done.returncode == 0, done.stderr
    calls = log.read_text().splitlines()
    # `--force` alone keeps the package uv built before: the package is named,
    # so the install is made from the sources as they are.
    assert calls[0] == ("uv tool install --force --reinstall-package arf-ledger "
                        f"{REPO.resolve() / 'server'}")
    project = (REPO / "server" / "pyproject.toml").read_text()
    assert 'name = "arf-ledger"' in project
    assert calls[-1] == "arf setup --session-command claude"
