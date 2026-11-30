"""The event log is hash-chained, and a damaged log is reported, never repaired silently."""
import hashlib
import json
import os

import pytest

from arf.ledger import Actor, FileLedger
from arf.ledger.filestore import ChainError

OWNER = Actor("alice", "human_owner")


def event_hash(event):
    return hashlib.sha256(json.dumps(event, sort_keys=True).encode("utf-8")).hexdigest()


def three_targets(root):
    led = FileLedger(root)
    for n in range(3):
        led.create("Target", {"pack": "toy", "version": n + 1, "role": "scoring",
                              "statement": "s", "baseline_rev": "b1"}, OWNER)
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


def test_unterminated_last_line_is_set_aside(tmp_path, caplog):
    """An append whose call never returned leaves an unterminated last line.
    The ledger opens with the events before it and keeps the bytes beside the log."""
    led = three_targets(tmp_path / "l")
    before = led.export()
    with led.events_path.open("a", encoding="utf-8") as f:
        f.write('{"seq": 4, "op": "cre')
    again = FileLedger(tmp_path / "l")
    assert again.export() == before
    assert (tmp_path / "l" / "events.jsonl.partial-1").read_text() == '{"seq": 4, "op": "cre'
    assert "events.jsonl.partial-1" in caplog.text
    # The log takes new events after the cut, and a second cut is kept apart.
    again.create("Target", {"pack": "toy", "version": 4, "role": "scoring",
                            "statement": "s", "baseline_rev": "b1"}, OWNER)
    with again.events_path.open("a", encoding="utf-8") as f:
        f.write('{"seq": 5')
    assert len(FileLedger(tmp_path / "l").export()) == 4
    assert (tmp_path / "l" / "events.jsonl.partial-2").read_text() == '{"seq": 5'


def test_complete_line_that_is_not_json_is_reported(tmp_path):
    led = three_targets(tmp_path / "l")
    with led.events_path.open("a", encoding="utf-8") as f:
        f.write('{"seq": 9, "op": "cre\n')
    with pytest.raises(ChainError, match=r"line 4"):
        FileLedger(tmp_path / "l")


def test_failed_append_leaves_no_partial_bytes(tmp_path, monkeypatch):
    """An append that fails part way is cut back, so the next append starts a
    line of its own."""
    led = three_targets(tmp_path / "l")
    size = led.events_path.stat().st_size
    real_fsync = os.fsync

    def failing(fd):
        raise OSError(28, "No space left on device")
    monkeypatch.setattr(os, "fsync", failing)
    with pytest.raises(OSError):
        led.create("Target", {"pack": "toy", "version": 4, "role": "scoring",
                              "statement": "s", "baseline_rev": "b1"}, OWNER)
    monkeypatch.setattr(os, "fsync", real_fsync)
    assert led.events_path.stat().st_size == size
    led.create("Target", {"pack": "toy", "version": 5, "role": "scoring",
                          "statement": "s", "baseline_rev": "b1"}, OWNER)
    assert [e["data"]["version"] for e in FileLedger(tmp_path / "l").export()] == [1, 2, 3, 5]


def test_a_log_recorded_without_times_still_opens(tmp_path):
    """Events recorded before events carried their time have no `at`; the
    log opens and verifies as it did, and new events carry their time."""
    old, prev = [], ""
    for event in three_targets(tmp_path / "l").export():
        event = {k: v for k, v in event.items() if k != "at"}
        event["prev"] = prev
        prev = event_hash(event)
        old.append(event)
    root = tmp_path / "earlier"
    root.mkdir()
    (root / "events.jsonl").write_text("".join(json.dumps(e, sort_keys=True) + "\n"
                                               for e in old))
    led = FileLedger(root, clock=lambda: 1_800_000_000.0)
    assert led.export() == old
    led.create("Target", {"pack": "toy", "version": 4, "role": "scoring", "statement": "s",
                          "baseline_rev": "b1"}, OWNER)
    events = FileLedger(root).export()
    assert events[:3] == old and events[3]["at"] == "2027-01-15T08:00:00Z"
    assert events[3]["prev"] == event_hash(old[2])
