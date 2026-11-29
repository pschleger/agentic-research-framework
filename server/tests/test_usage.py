"""Usage read from transcript files."""
import json
import shutil
from pathlib import Path

from arf.usage import read_usage

FIXTURES = Path(__file__).parent / "fixtures" / "transcripts"


def test_usage_counts_each_message_once():
    # m1 appears in two records. m1 + m2 + m3 counted once each.
    tokens, seconds, ids = read_usage(FIXTURES / "main.jsonl", set())
    assert tokens == {
        "input": 10 + 1 + 2,
        "cache_read": 100 + 200 + 300,
        "cache_creation": 1000 + 0 + 20,
        "output": 5 + 7 + 9,
    }
    assert ids == {"m1", "m2", "m3"}
    assert seconds == 10.0  # 10:00:01Z to 10:00:11Z


def test_usage_of_a_subagent_transcript():
    tokens, seconds, ids = read_usage(FIXTURES / "agent.jsonl", set())
    assert tokens == {"input": 4, "cache_read": 110, "cache_creation": 5, "output": 10}
    assert seconds == 4.0
    assert ids == {"n1", "n2"}


def test_usage_reports_only_the_delta(tmp_path):
    path = tmp_path / "t.jsonl"
    shutil.copy(FIXTURES / "main.jsonl", path)
    _, _, seen = read_usage(path, set())
    tokens, seconds, new = read_usage(path, seen)
    assert tokens == {"input": 0, "cache_read": 0, "cache_creation": 0, "output": 0}
    assert (seconds, new) == (0.0, set())
    record = {"type": "assistant", "timestamp": "2026-01-01T10:05:00Z",
              "message": {"id": "m4", "usage": {"input_tokens": 4, "cache_read_input_tokens": 40,
                                                "cache_creation_input_tokens": 400, "output_tokens": 4}}}
    with open(path, "a") as f:
        f.write(json.dumps(record) + "\n")
    tokens, seconds, new = read_usage(path, seen)
    assert tokens == {"input": 4, "cache_read": 40, "cache_creation": 400, "output": 4}
    assert (seconds, new) == (0.0, {"m4"})


def test_usage_ignores_malformed_lines(tmp_path):
    path = tmp_path / "t.jsonl"
    text = (FIXTURES / "agent.jsonl").read_text()
    path.write_text(text + '{"type":"assistant","message":{"id":"n3","usa')
    tokens, _, ids = read_usage(path, set())
    assert ids == {"n1", "n2"}
    assert tokens["output"] == 10


def test_usage_ignores_a_line_cut_inside_a_multibyte_character(tmp_path):
    path = tmp_path / "t.jsonl"
    complete = (FIXTURES / "agent.jsonl").read_bytes()
    path.write_bytes(complete + '{"type":"assistant","note":"café'.encode()[:-1])
    tokens, _, ids = read_usage(path, set())
    assert ids == {"n1", "n2"}
    assert tokens["output"] == 10
