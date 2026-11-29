"""Conformance, service layer: the verdict cannot be changed by anything the
frozen hashes do not cover, and a reproduced defect stops a claim."""
import hashlib

import pytest

from arf.ledger import FileLedger, GuardError

from helpers import (CA1, CA2, COORD, EVEN_CHECKER, EVEN_TOML, OWNER, R1, R2, R3, TOY_COMMAND, W1,
                     W2, branch_definition, decided, frozen_run, state, submitted, toy_checker)


def test_reproduced_defect_stops_verification_and_acceptance(svc, tmp_path):
    run = frozen_run(svc, tier="review")
    attempt = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic", "edge cases"])
    svc.my_assignment(R1, attempt)
    assert svc.file_defect(R1, attempt, "the integer is the trace", b"7")["reproduced"] is True
    svc.submit_review(R1, attempt, "fail")
    for referee in (R2, R3):
        svc.my_assignment(referee, attempt)
        svc.submit_review(referee, attempt, "pass")
    out = svc.request_check(COORD, attempt)  # the check passes and two reviews pass
    assert (out["verdict"], out["state"]) == ("accepted", "in_review")
    assert "reproduced defect" in out["pending"]
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    # The claim goes back for revision or is closed; it cannot be promoted.
    assert svc.close_attempt(COORD, attempt, "refuted", {}) == "refuted"
    FileLedger(tmp_path / "replayed").replay(svc.ledger.export())


def test_optional_review_defect_stops_a_zero_review_run(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"7")
    svc.assign_review(COORD, attempt, ["assumptions"])
    svc.my_assignment(R1, attempt)
    assert svc.file_defect(R1, attempt, "the integer is the trace", b"7")["reproduced"] is True
    assert svc.request_check(COORD, attempt)["state"] == "in_review"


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


def test_traces_and_messages_can_be_read_back(svc):
    run = frozen_run(svc, tier="review")
    attempt = submitted(svc, run, b"7", instance="r1")
    svc.assign_review(COORD, attempt, ["assumptions", "arithmetic"])
    svc.my_assignment(R1, attempt)
    svc.my_assignment(R2, attempt)
    trace = b"7\n# the integer equals the trace"
    out = svc.file_defect(R1, attempt, "the integer is the trace", trace)
    defect = svc.ledger.get("Defect", out["defect_id"])
    assert hashlib.sha256(trace).hexdigest() == defect["minimal_trace"]
    for reader in (COORD, OWNER, W1):  # the worker whose attempt it is can see what broke
        assert svc.open_output(reader, defect["minimal_trace"]) == trace
        svc.open_output(reader, defect["reproduce_output"])
    for stranger in (W2, R2):  # another worker, and a peer referee
        with pytest.raises(GuardError):
            svc.open_output(stranger, defect["minimal_trace"])
    (message,) = svc.ledger.query("Message", recipient=attempt)
    assert svc.open_output(COORD, message["content_sha256"]) == b"Try small numbers."
    with pytest.raises(GuardError):
        svc.open_output(W2, message["content_sha256"])
