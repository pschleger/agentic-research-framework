"""Checks run from the service's own copies of packs and checkers, never from
files in the project."""
import hashlib

import pytest

from arf.ledger import GuardError

from helpers import (CA1, CA2, COORD, EVEN_CHECKER, EVEN_TOML, OWNER, R1, TOY, TOY_COMMAND, W1,
                     W2, branch_definition, claimed, decided, frozen_run, reregister, state,
                     submitted, toy_checker)

ACCEPT_ALL = "import sys\nprint('{\"verdict\": \"better\", \"score\": 1}')\n"


def test_project_edits_after_run_start_do_not_change_a_verdict(svc, packs_root):
    run = frozen_run(svc)
    manifest = packs_root / TOY / "pack.toml"
    manifest.write_text(manifest.read_text().replace('1 = "unmet"', '1 = "accepted"'))
    assert svc.request_check(COORD, submitted(svc, run, b"12"))["verdict"] == "unmet"
    # A new version registered while the run is under way leaves the run's copy in use.
    svc.packs.register(packs_root / TOY)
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
    svc.packs.register(source)
    run = frozen_run(svc)
    starting = svc.my_brief(W1, claimed(svc, run))["starting"]
    assert starting == str(source / "fixtures" / "T01" / "candidate.txt")
    spec = svc.target_spec(CA1, run["target_id"])
    assert spec["spec_path"] == str(source / "SPEC.md")
    assert spec["fixtures_path"] == str(source / "fixtures")


def ship(packs_root, sha256, authors='["a", "b"]'):
    """Make the project's toy pack record a frozen checker in its manifest."""
    edit_manifest(packs_root, 'sha256 = ""', f'sha256 = "{sha256}"\nauthors = {authors}')


def file_hash(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def start(svc):
    return svc.start_run(OWNER, TOY, "smoke", "autonomous", decided("start the run"))


def test_registering_a_pack_that_ships_a_checker_freezes_nothing(svc, packs_root):
    ship(packs_root, file_hash(packs_root / TOY / "checker.py"))
    svc.packs.register(packs_root / TOY)
    assert svc.ledger.export() == []


def test_a_shipped_checker_is_adopted_once(svc, packs_root):
    sha = file_hash(packs_root / TOY / "checker.py")
    ship(packs_root, sha)
    run = start(svc)
    assert (run["checker_frozen"], run["shipped_checker_adopted"]) == (True, True)
    (target,) = svc.ledger.query("Target", pack=TOY, role="scoring")
    checker = svc.ledger.get("Checker", target["checker_id"])
    assert (checker["sha256"], checker["authors"]) == (sha, ["a", "b"])
    assert target["state"] == "checker_frozen"
    assert svc.ledger.get_artifact(sha) == (packs_root / TOY / "checker.py").read_bytes()
    # The record says which decision led to the freeze.
    decision = svc.ledger.get("Decision", run["decision_id"])
    assert decision["shipped_checker_adopted"] == checker["id"]
    # Once frozen there is nothing left to adopt.
    again = start(svc)
    assert (again["checker_frozen"], again["shipped_checker_adopted"]) == (True, False)
    assert "shipped_checker_problem" not in again
    assert svc.request_check(COORD, submitted(svc, again, b"7"))["state"] == "verified"


def test_shipped_checker_with_wrong_hash_is_not_adopted(svc, packs_root):
    ship(packs_root, "0" * 64)
    run = start(svc)
    assert (run["checker_frozen"], run["shipped_checker_adopted"]) == (False, False)
    assert "does not have the hash" in run["shipped_checker_problem"]
    assert svc.ledger.query("CheckerDraft") == []


def test_pack_without_a_shipped_checker_has_none_to_adopt(svc):
    run = start(svc)
    assert (run["checker_frozen"], run["shipped_checker_adopted"]) == (False, False)
    assert "shipped_checker_problem" not in run


def test_a_refused_freeze_leaves_no_drafts(svc, packs_root):
    """The freeze guards are checked before any draft is written: a
    candidate already exists for the target version, so nothing is adopted
    and no draft is left behind."""
    run = start(svc)
    submitted(svc, run, b"7")
    ship(packs_root, file_hash(packs_root / TOY / "checker.py"))
    again = start(svc)
    assert (again["checker_frozen"], again["shipped_checker_adopted"]) == (False, False)
    assert "a candidate already exists" in again["shipped_checker_problem"]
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
    run = svc.start_run(OWNER, TOY, "review", "autonomous", decided("start the run"))
    draft = svc.submit_checker(CA1, run["target_id"], real, TOY_COMMAND)
    svc.submit_checker(CA2, run["target_id"], real + b"# a copy\n", TOY_COMMAND)
    svc.freeze_checker(OWNER, run["target_id"], draft["draft_id"], decided("freeze the draft"))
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


MEANING_CHANGES = {
    "[checker] exit_codes": ('1 = "unmet"', '1 = "accepted"'),
    "[checker] command": ('"--beat", "{beat}", "--floor", "{floor}"',
                          '"--floor", "{floor}", "--beat", "{beat}"'),
    "[checker] score_field": ('score_field = "score"', 'score_field = "floor"'),
    "[checker] path": ('path = "checker.py"', 'path = "reproduce.py"'),
    "[target]": ("An integer at or above the floor", "An integer above the floor"),
    "[score]": ('better = "lower"', 'better = "higher"'),
    "the parameters of instance i1": ("{ beat = 10, floor = 3 } },\n  { id = \"i3\"",
                                      "{ beat = 100, floor = 3 } },\n  { id = \"i3\""),
}


@pytest.mark.parametrize("what", MEANING_CHANGES)
def test_change_to_what_a_frozen_checker_decides_needs_a_new_target_version(svc, packs_root, what):
    """The Checker record binds the checker's bytes and command, not the
    manifest's exit-code map, score field or instance parameters, so a run
    on a pack that changes those under a frozen checker needs a new target
    version."""
    frozen_run(svc)
    registered = svc.pack(TOY).tree_hash()
    edit_manifest(packs_root, *MEANING_CHANGES[what])
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="raise the target version") as refused:
        start(svc)
    assert what in str(refused.value)
    assert svc.ledger.export() == before
    assert svc.pack(TOY).tree_hash() == registered  # the edited copy was not registered


def test_the_same_change_is_registered_under_a_new_target_version(svc, packs_root):
    frozen_run(svc)
    edit_manifest(packs_root, '1 = "unmet"', '1 = "accepted"')
    edit_manifest(packs_root, "[target]\nversion = 1", "[target]\nversion = 2")
    assert start(svc)["checker_frozen"] is False
    assert svc.pack(TOY).verdict_for(1) == "accepted"


def test_the_same_change_is_allowed_while_no_checker_is_frozen(svc, packs_root):
    start(svc)
    edit_manifest(packs_root, '1 = "unmet"', '1 = "accepted"')
    start(svc)
    assert svc.pack(TOY).verdict_for(1) == "accepted"


def test_other_changes_are_allowed_under_a_frozen_checker(svc, packs_root):
    frozen_run(svc)
    registered = svc.pack(TOY).tree_hash()
    source = packs_root / TOY
    (source / "SPEC.md").write_text("A clearer specification.\n")
    (source / "fixtures" / "T01" / "candidate.txt").write_text("8\n")
    edit_manifest(packs_root, '  { id = "i3", params = { beat = 20, floor = 5 } },',
                  '  { id = "i3", params = { beat = 20, floor = 5 } },\n'
                  '  { id = "i4", params = { beat = 20, floor = 2 } },')
    edit_manifest(packs_root, "[score]", '[tiers.full]\ninstances = [\n'
                  '  { id = "f1", params = { beat = 50, floor = 5 } },\n]\n\n[score]')
    sha = file_hash(source / "checker.py")
    edit_manifest(packs_root, 'sha256 = ""', f'sha256 = "{sha}"\nauthors = ["a", "b"]')
    run = start(svc)
    assert run["checker_frozen"] is True
    # The run uses the copy just registered from the project.
    stored = svc.ledger.get("Run", run["run_id"])
    assert stored["pack_hash"] == svc.pack(TOY).tree_hash() != registered
    pack = svc.pack(TOY)
    assert [i.id for i in pack.instances("smoke")] == ["i1", "i3", "i4"]
    assert pack.tiers() == ["smoke", "argv", "review", "full"] and pack.checker_sha256 == sha


@pytest.mark.parametrize("edit", [
    lambda text: text.replace('1 = "unmet"', '1 = "accepted"'),
    lambda text: text.replace("beat = 10, floor = 3 } },\n  { id = \"i3\"",
                              "beat = 100, floor = 3 } },\n  { id = \"i3\""),
    lambda text: text.replace('score_field = "score"', 'score_field = "verdict"'),
], ids=["exit-code map", "instance parameter", "score field"])
def test_check_refused_when_the_pack_changed_after_the_run_started(svc, edit):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")  # unmet under the pack as frozen
    manifest = svc.pack("toy-pack").root / "pack.toml"  # the run's registered copy
    edited = edit(manifest.read_text())
    assert edited != manifest.read_text()
    manifest.write_text(edited)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="pack copy"):
        svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="pack copy"):
        svc.self_check(W1, attempt, b"12")
    assert svc.ledger.export() == before
    assert state(svc, attempt) == "candidate"


def test_reproduce_refused_when_the_pack_changed(svc):
    run = frozen_run(svc, tier="review")
    attempt = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    svc.my_assignment(R1, attempt)
    manifest = svc.pack("toy-pack").root / "pack.toml"
    manifest.write_text(manifest.read_text().replace("reproduce.py", "other.py"))
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="pack copy"):
        svc.file_defect(R1, attempt, "cause", b"7")
    assert svc.ledger.export() == before


def test_check_refused_when_the_copy_fixtures_changed(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"7")
    (svc.pack("toy-pack").fixtures_path / "T01" / "expected.json").write_text("{}")
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="pack copy"):
        svc.request_check(COORD, attempt)
    assert svc.ledger.export() == before
    assert state(svc, attempt) == "candidate"


def test_scoring_checker_runs_under_the_manifest_command_only(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    sidecar = ["sh", "-c", 'exec python3 /somewhere/else.py "$@"', "{checker}", "--beat",
               "{beat}", "--floor", "{floor}", "--candidate", "{candidate}"]
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="manifest"):
        svc.submit_checker(CA1, run["target_id"], toy_checker(svc), sidecar)
    assert svc.ledger.export() == before
    svc.submit_checker(CA1, run["target_id"], toy_checker(svc), TOY_COMMAND)


def test_compare_checkers_shows_each_command_and_hash(svc):
    run = frozen_run(svc)
    custom = ["python3", "-B", "{checker}", "--beat", "{beat}", "--floor", "{floor}",
              "--candidate", "{candidate}"]
    definition = branch_definition(svc.project_dir / "branches" / "custom", toml=EVEN_TOML.replace(
        '["python3", "{checker}"', '["python3", "-B", "{checker}"'))
    branch = svc.open_branch_target(COORD, run["run_id"], "s", "special_case", "why",
                                    str(definition))
    a = svc.submit_checker(CA1, branch, EVEN_CHECKER, custom)
    b = svc.submit_checker(CA2, branch, EVEN_CHECKER + b"# a copy\n", custom)
    drafts = svc.compare_checkers(COORD, branch)["drafts"]
    assert [(d["command"], d["sha256"]) for d in drafts] == [(custom, a["sha256"]),
                                                             (custom, b["sha256"])]
    # The owner can read the draft itself before freezing it.
    assert svc.open_output(OWNER, a["sha256"]) == EVEN_CHECKER
    assert svc.open_output(COORD, a["sha256"]) == EVEN_CHECKER


def test_draft_runs_in_a_clean_directory_and_environment(svc, monkeypatch):
    monkeypatch.setenv("ARF_LEDGER_SECRET", "do-not-leak")
    probe = toy_checker(svc).decode().replace(
        "def main():",
        "def main():\n"
        "    import os\n"
        "    if 'ARF_LEDGER_SECRET' in os.environ or os.listdir('.'):\n"
        "        print('{}')\n"
        "        return 9\n", 1).encode()
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    a = svc.submit_checker(CA1, run["target_id"], probe, TOY_COMMAND)
    assert a["self_test"] == {"passed": 5, "failed": []}
    svc.submit_checker(CA2, run["target_id"], probe + b"# copy\n", TOY_COMMAND)
    assert svc.compare_checkers(COORD, run["target_id"])["disagreements"] == []
