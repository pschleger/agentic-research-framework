"""Checks run from the server's own copies of packs and checkers, never from
files in the project."""
import hashlib

import pytest

from arf.ledger import GuardError

from helpers import (CA1, CA2, COORD, OWNER, R1, TOY, TOY_COMMAND, W1, W2, claimed, frozen_run,
                     reregister, submitted)

ACCEPT_ALL = "import sys\nprint('{\"verdict\": \"better\", \"score\": 1}')\n"


def test_project_edits_after_run_start_do_not_change_a_verdict(svc, packs_root):
    run = frozen_run(svc)
    manifest = packs_root / TOY / "pack.toml"
    manifest.write_text(manifest.read_text().replace('1 = "unmet"', '1 = "accepted"'))
    assert svc.request_check(COORD, submitted(svc, run, b"12"))["verdict"] == "unmet"
    # A new version registered while the run is under way leaves the run's copy in use.
    svc.packs.register(packs_root / TOY, accept_changes=True)
    assert svc.pack(TOY).verdict_for(1) == "accepted"
    attempt = submitted(svc, run, b"12", worker=W2)
    assert svc.request_check(COORD, attempt)["verdict"] == "unmet"


def test_check_refused_when_the_copy_is_altered(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    manifest = svc.pack(TOY).root / "pack.toml"
    manifest.write_text(manifest.read_text().replace('1 = "unmet"', '1 = "accepted"'))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="pack copy"):
        svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="pack copy"):
        svc.self_check(W1, attempt, b"12")
    assert svc.ledger.export() == before


def test_checker_runs_from_the_store(svc, packs_root):
    run = frozen_run(svc)
    (packs_root / TOY / "checker.py").write_text(ACCEPT_ALL)
    assert svc.request_check(COORD, submitted(svc, run, b"12"))["verdict"] == "unmet"

    frozen = svc.ledger.get("Target", run["target_id"])["checker_hash"]
    svc.ledger.artifact_path(frozen).write_text(ACCEPT_ALL)
    attempt = submitted(svc, run, b"12", worker=W2)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="frozen hash"):
        svc.request_check(COORD, attempt)
    assert svc.ledger.export() == before


def test_brief_points_at_the_project(svc, packs_root):
    source = packs_root / TOY
    manifest = source / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        '{ id = "i1", params = { beat = 10, floor = 3 } }',
        '{ id = "i1", params = { beat = 10, floor = 3 }, starting = "fixtures/T01/candidate.txt" }'))
    svc.packs.register(source, accept_changes=True)
    run = frozen_run(svc)
    starting = svc.my_brief(W1, claimed(svc, run))["starting"]
    assert starting == str(source / "fixtures" / "T01" / "candidate.txt")
    spec = svc.target_spec(CA1, run["target_id"])
    assert spec["spec_path"] == str(source / "SPEC.md")
    assert spec["fixtures_path"] == str(source / "fixtures")


def ship(svc, packs_root, sha256, authors='["a", "b"]'):
    """Register a version of the toy pack whose manifest records a frozen checker."""
    manifest = packs_root / TOY / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        'sha256 = ""', f'sha256 = "{sha256}"\nauthors = {authors}'))
    svc.packs.register(packs_root / TOY, accept_changes=True)


def test_shipped_checker_is_adopted(svc, packs_root):
    sha = hashlib.sha256((packs_root / TOY / "checker.py").read_bytes()).hexdigest()
    ship(svc, packs_root, sha)
    checker_id = svc.adopt_shipped_checker(TOY)
    checker = svc.ledger.get("Checker", checker_id)
    assert (checker["sha256"], checker["authors"]) == (sha, ["a", "b"])
    (target,) = svc.ledger.query("Target", pack=TOY, role="scoring")
    assert (target["checker_id"], target["state"]) == (checker_id, "checker_frozen")
    assert svc.ledger.get_artifact(sha) == (packs_root / TOY / "checker.py").read_bytes()
    assert svc.adopt_shipped_checker(TOY) is None

    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")
    assert run["checker_frozen"] is True
    assert svc.request_check(COORD, submitted(svc, run, b"7"))["state"] == "verified"


def test_shipped_checker_with_wrong_hash_is_ignored(svc, packs_root):
    ship(svc, packs_root, "0" * 64)
    assert svc.adopt_shipped_checker(TOY) is None
    assert svc.ledger.export() == []


def test_reproduction_runs_the_frozen_checker(svc, packs_root):
    source = packs_root / TOY
    real = (source / "checker.py").read_bytes()
    manifest = source / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        '["python3", "{pack}/reproduce.py", "{candidate}", "{trace}"]',
        '["python3", "{checker}", "--beat", "10", "--floor", "3", "--candidate", "{candidate}"]'))
    (source / "checker.py").write_text(ACCEPT_ALL)  # the pack's own file exits 0
    reregister(svc, packs_root)
    run = svc.start_run(OWNER, TOY, "review", "autonomous")
    draft = svc.submit_checker(CA1, run["target_id"], real, TOY_COMMAND)
    svc.submit_checker(CA2, run["target_id"], real + b"# a copy\n", TOY_COMMAND)
    svc.freeze_checker(OWNER, run["target_id"], draft["draft_id"])
    attempt = submitted(svc, run, b"12", instance="r1")
    svc.assign_review(COORD, attempt, ["the bound"])
    svc.my_assignment(R1, attempt)
    # The frozen checker finds 12 unmet and exits non-zero: the defect reproduces.
    assert svc.file_defect(R1, attempt, "not below ten", b"12")["reproduced"] is True
