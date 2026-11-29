"""Checks run from the server's own copies of packs and checkers, never from
files in the project."""
import hashlib

import pytest

from arf.ledger import GuardError
from arf.pack import PackError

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


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def test_registering_a_pack_that_ships_a_checker_freezes_nothing(svc, packs_root):
    sha = file_hash(packs_root / TOY / "checker.py")
    assert svc.shipped_checker(TOY) is None  # the toy pack ships none
    ship(svc, packs_root, sha)
    assert svc.shipped_checker(TOY) == {"sha256": sha, "authors": ["a", "b"]}
    assert svc.ledger.export() == []
    assert svc.start_run(OWNER, TOY, "smoke", "autonomous")["checker_frozen"] is False


def test_shipped_checker_is_adopted_when_asked(svc, packs_root):
    sha = file_hash(packs_root / TOY / "checker.py")
    ship(svc, packs_root, sha)
    adopted = svc.adopt_shipped_checker(TOY)
    assert adopted["sha256"] == sha
    checker = svc.ledger.get("Checker", adopted["checker_id"])
    assert (checker["sha256"], checker["authors"]) == (sha, ["a", "b"])
    (target,) = svc.ledger.query("Target", pack=TOY, role="scoring")
    assert (target["checker_id"], target["state"]) == (adopted["checker_id"], "checker_frozen")
    assert svc.ledger.get_artifact(sha) == (packs_root / TOY / "checker.py").read_bytes()
    # Once frozen there is nothing left to adopt.
    assert svc.shipped_checker(TOY) is None
    with pytest.raises(GuardError, match="already has a frozen checker"):
        svc.adopt_shipped_checker(TOY)

    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")
    assert run["checker_frozen"] is True
    assert svc.request_check(COORD, submitted(svc, run, b"7"))["state"] == "verified"


def test_shipped_checker_with_wrong_hash_is_not_adopted(svc, packs_root):
    ship(svc, packs_root, "0" * 64)
    assert svc.shipped_checker(TOY) is None
    with pytest.raises(GuardError, match="does not have the hash"):
        svc.adopt_shipped_checker(TOY)
    assert svc.ledger.export() == []


def test_pack_without_a_shipped_checker_has_none_to_adopt(svc):
    with pytest.raises(GuardError, match="ships no checker"):
        svc.adopt_shipped_checker(TOY)
    assert svc.ledger.export() == []


def test_shipped_checker_that_fails_the_fixtures_is_not_adopted(svc, packs_root):
    """A lenient checker shipped with its own hash and authors is run on the
    pack's fixtures before it is frozen, as a submitted draft is."""
    checker = packs_root / TOY / "checker.py"
    checker.write_text(ACCEPT_ALL)
    ship(svc, packs_root, file_hash(checker))
    assert svc.shipped_checker(TOY) is not None
    with pytest.raises(GuardError, match="fails the pack's fixtures") as refused:
        svc.adopt_shipped_checker(TOY)
    assert "T02" in str(refused.value)
    assert svc.ledger.query("CheckerDraft") == [] and svc.ledger.query("Checker") == []
    assert svc.start_run(OWNER, TOY, "smoke", "autonomous")["checker_frozen"] is False


def test_a_refused_freeze_leaves_no_drafts(svc, packs_root):
    """The freeze guards are checked before any draft is written: a
    candidate already exists for the target version, so nothing is adopted
    and no draft is left behind."""
    run = svc.start_run(OWNER, TOY, "smoke", "autonomous")
    submitted(svc, run, b"7")
    ship(svc, packs_root, file_hash(packs_root / TOY / "checker.py"))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="a candidate already exists"):
        svc.adopt_shipped_checker(TOY)
    assert svc.ledger.export() == before
    assert svc.ledger.query("CheckerDraft") == []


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


def edit_manifest(packs_root, old, new):
    manifest = packs_root / TOY / "pack.toml"
    text = manifest.read_text()
    assert old in text
    manifest.write_text(text.replace(old, new))


def offer(svc, packs_root):
    """Register the project's edited pack as the server does: with the
    owner's agreement to the change, and the service's say on it."""
    return svc.packs.register(packs_root / TOY, accept_changes=True,
                              check=svc.frozen_pack_changes)


MEANING_CHANGES = {
    "[checker] exit_codes": ('1 = "unmet"', '1 = "accepted"'),
    "[checker] command": ('"--beat", "{beat}", "--floor", "{floor}"',
                          '"--floor", "{floor}", "--beat", "{beat}"'),
    "[checker] score_field": ('score_field = "score"', 'score_field = "floor"'),
    "[checker] path": ('path = "checker.py"', 'path = "reproduce.py"'),
    "[target]": ("An integer at or above the floor", "An integer above the floor"),
    "[score]": ('better = "lower"', 'better = "higher"'),
    "the parameters of instance i1": ("{ beat = 10, floor = 3 } },\n  { id = \"i2\"",
                                      "{ beat = 100, floor = 3 } },\n  { id = \"i2\""),
}


@pytest.mark.parametrize("what", MEANING_CHANGES)
def test_change_to_what_a_frozen_checker_decides_is_refused(svc, packs_root, what):
    """The Checker record binds the checker's bytes and command, not the
    manifest's exit-code map, score field or instance parameters, so a
    change to those under a frozen checker needs a new target version."""
    frozen_run(svc)
    registered = svc.pack(TOY).tree_hash()
    edit_manifest(packs_root, *MEANING_CHANGES[what])
    with pytest.raises(PackError) as refused:
        offer(svc, packs_root)
    (problem,) = refused.value.problems
    assert what in problem and "raise [target] version" in problem
    assert svc.pack(TOY).tree_hash() == registered


def test_the_same_change_is_registered_under_a_new_target_version(svc, packs_root):
    frozen_run(svc)
    edit_manifest(packs_root, '1 = "unmet"', '1 = "accepted"')
    edit_manifest(packs_root, "[target]\nversion = 1", "[target]\nversion = 2")
    assert offer(svc, packs_root).verdict_for(1) == "accepted"
    assert svc.start_run(OWNER, TOY, "smoke", "autonomous")["checker_frozen"] is False


def test_the_same_change_is_registered_while_no_checker_is_frozen(svc, packs_root):
    svc.start_run(OWNER, TOY, "smoke", "autonomous")
    edit_manifest(packs_root, '1 = "unmet"', '1 = "accepted"')
    assert offer(svc, packs_root).verdict_for(1) == "accepted"


def test_other_changes_are_registered_under_a_frozen_checker(svc, packs_root):
    frozen_run(svc)
    source = packs_root / TOY
    (source / "SPEC.md").write_text("A clearer specification.\n")
    (source / "fixtures" / "T01" / "candidate.txt").write_text("8\n")
    edit_manifest(packs_root, '  { id = "i2", params = { beat = "5 ; rm", floor = 1 } },',
                  '  { id = "i2", params = { beat = "5 ; rm", floor = 1 } },\n'
                  '  { id = "i3", params = { beat = 20, floor = 2 } },')
    edit_manifest(packs_root, "[score]", '[tiers.full]\ninstances = [\n'
                  '  { id = "f1", params = { beat = 50, floor = 5 } },\n]\n\n[score]')
    sha = file_hash(source / "checker.py")
    edit_manifest(packs_root, 'sha256 = ""', f'sha256 = "{sha}"\nauthors = ["a", "b"]')
    pack = offer(svc, packs_root)
    assert [i.id for i in pack.instances("smoke")] == ["i1", "i2", "i3"]
    assert pack.tiers() == ["smoke", "review", "full"] and pack.checker_sha256 == sha
