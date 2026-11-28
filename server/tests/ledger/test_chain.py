"""The event log is hash-chained, and a damaged log is reported, never repaired silently."""
import hashlib
import json

import pytest

from arf.ledger import Actor, FileLedger
from arf.ledger.filestore import ChainError

OWNER = Actor("alice", "human_owner")


def event_hash(event):
    return hashlib.sha256(json.dumps(event, sort_keys=True).encode("utf-8")).hexdigest()


def three_targets(root):
    led = FileLedger(root)
    for n in range(3):
        led.create("Target", {"version": n + 1, "role": "scoring", "statement": "s",
                              "baseline_rev": "b1", "checker_hash": ""}, OWNER)
    return led


def test_events_are_chained(tmp_path):
    events = three_targets(tmp_path / "l").export()
    assert events[0]["prev"] == ""
    assert events[1]["prev"] == event_hash(events[0])
    assert events[2]["prev"] == event_hash(events[1])


def test_edited_event_fails_replay(tmp_path):
    events = three_targets(tmp_path / "l").export()
    events[1]["data"]["statement"] = "edited"
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit").replay(events)


def test_removed_event_fails_replay(tmp_path):
    events = three_targets(tmp_path / "l").export()
    del events[1]
    with pytest.raises(ChainError):
        FileLedger(tmp_path / "audit").replay(events)


def test_truncated_last_line_is_reported(tmp_path):
    led = three_targets(tmp_path / "l")
    with led.events_path.open("a", encoding="utf-8") as f:
        f.write('{"seq": 9, "op": "cre')
    with pytest.raises(ChainError, match=r"line \d+"):
        FileLedger(tmp_path / "l")
