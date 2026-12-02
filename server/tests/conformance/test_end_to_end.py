"""Whole runs on the toy pack, driven through the service only, then replayed
from the export into a fresh ledger under the same guards."""
from arf.ledger import FileLedger
from arf.ledger.interface import KINDS

from helpers import review_run, toy_run


def assert_replays(svc, tmp_path):
    export = svc.ledger.export()
    fresh = FileLedger(tmp_path / "replayed")
    fresh.replay(export)
    for kind in KINDS:
        assert fresh.query(kind) == svc.ledger.query(kind), kind
    assert fresh.export() == export
    reopened = FileLedger(svc.ledger.root)  # and from the file on disk
    for kind in KINDS:
        assert reopened.query(kind) == svc.ledger.query(kind), kind


def test_toy_run_replays(svc, tmp_path):
    toy_run(svc)
    assert_replays(svc, tmp_path)


def test_review_run_replays(svc, tmp_path):
    review_run(svc)
    assert_replays(svc, tmp_path)
