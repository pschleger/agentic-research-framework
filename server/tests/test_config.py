"""The server's configuration file in the data directory."""
import os
from pathlib import Path

import pytest

from arf import config


def test_missing_file_gives_the_defaults(tmp_path):
    loaded = config.load(tmp_path)
    assert loaded == config.Config(tmp_path, 47615, [], "cyoda", None, 47616, 47617, 47618,
                                   ["/usr/bin", "/bin", "/usr/sbin", "/sbin"], [])


def test_round_trip_keeps_every_argument(tmp_path):
    command = ["sandbox wrapper", "--profile", 'my "strict" profile', "back\\slash",
               "tab\there", "line\nbreak", "\x7f\x01", "ünïcode", "", "claude"]
    saved = config.Config(tmp_path, 51234, command, "file", "/opt/cyoda \"bin\"/cyoda",
                          51235, 51236, 51237, ['/opt/tool "chain"/bin', "/usr/bin"],
                          ["/home/o/.local/share/claude/versions", "/opt/node/bin/node"])
    config.save(saved)
    assert config.load(tmp_path) == saved


def test_save_creates_a_private_data_directory(tmp_path):
    data_dir = tmp_path / "data"
    config.save(config.Config(data_dir, 47615, ["claude"]))
    assert data_dir.stat().st_mode & 0o777 == 0o700
    assert config.load(data_dir).session_command == ["claude"]


@pytest.mark.parametrize("text, problem", [
    ('port = "47615"\n', "port"),
    ('session_command = "claude"\n', "session_command"),
    ('store = "sqlite"\n', "store"),
    ('cyoda_path = "bin/cyoda"\n', "cyoda_path"),
    ("cyoda_admin_port = 0\n", "cyoda_admin_port"),
    ('exec_path = "/usr/bin"\n', "exec_path"),
    ('exec_path = ["bin"]\n', "exec_path"),
    ("exec_path = []\n", "exec_path"),
    ('session_executable = "/opt/claude"\n', "session_executable"),
    ('session_executable = ["claude"]\n', "session_executable"),
    ("port = \n", "config.toml"),
])
def test_a_bad_file_is_refused(tmp_path, text, problem):
    (tmp_path / "config.toml").write_text(text, encoding="utf-8")
    with pytest.raises(ValueError, match=problem):
        config.load(tmp_path)


def test_data_dir_comes_from_the_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ARF_DATA_DIR", str(tmp_path))
    assert config.data_dir() == tmp_path
    monkeypatch.delenv("ARF_DATA_DIR")
    assert config.data_dir() == Path(os.path.expanduser("~/.local/share/arf"))
