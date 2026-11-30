"""Official checks, self-checks, verification and acceptance."""
import hashlib
import json

import pytest

from arf.ledger import GuardError
from arf.service import SERVICE

from helpers import (CA1, COORD, OWNER, R1, W1, W2, claimed, decided, frozen_checker_file,
                     frozen_run, reregister, state, submitted)


def test_check_accepted_verifies_with_zero_reviews(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"7")
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["score"], out["state"]) == ("accepted", 7, "verified")
    assert out["summary"] == {"verdict": "better", "score": 7}
    checkrun = svc.ledger.get("CheckRun", out["checkrun_id"])
    assert checkrun["created_by"]["role"] == "service"
    assert checkrun["exit_code"] == 0 and checkrun["score"] == 7
    assert checkrun["candidate_sha256"] == hashlib.sha256(b"7").hexdigest()
    assert "i1" in checkrun["scope"] and svc.pack("toy-pack").statement in checkrun["scope"]
    assert checkrun["output_sha256"] == out["output_sha256"]
    assert svc.run_state(COORD, run["run_id"])["best"] == {
        "i1": {"attempt_id": attempt, "score": 7}}


def test_check_unmet_reopens(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("unmet", "open")
    stored = svc.ledger.get("Attempt", attempt)
    assert stored["state"] == "open" and stored["claimed_by"] is None
    assert svc.ledger.query("Defect") == []
    assert svc.run_state(COORD, run["run_id"])["best"] == {}


def test_counterexample_creates_reproduced_defect(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"-4")
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("rejected_with_counterexample", "open")
    assert out["summary"] == {"verdict": "wrong", "counterexample": -4}
    (defect,) = svc.ledger.query("Defect", attempt_id=attempt)
    assert defect["reproduced"] is True and defect["created_by"]["role"] == "service"
    assert defect["minimal_trace"] == out["output_sha256"]
    assert defect["failing_candidate"] == hashlib.sha256(b"-4").hexdigest()


@pytest.mark.parametrize("data", [b"", b"\xff\xfe"])
def test_empty_and_binary_candidates_are_checked(svc, data):
    run = frozen_run(svc)
    attempt = submitted(svc, run, data)
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("malformed", "open")


def test_check_refused_without_frozen_checker(svc):
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    attempt = submitted(svc, run)
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="frozen"):
        svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="frozen"):
        svc.self_check(W1, attempt, b"7")
    assert svc.ledger.export() == before


def test_check_refused_for_an_open_attempt(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    with pytest.raises(GuardError, match="candidate"):
        svc.request_check(COORD, attempt)


def test_check_only_by_coordinator(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    for actor in (W1, OWNER, R1, CA1):
        with pytest.raises(GuardError):
            svc.request_check(actor, attempt)
    assert state(svc, attempt) == "candidate"


def test_tampered_checker_records_nothing(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    frozen_checker_file(svc, run).write_text("import sys\nprint('{\"verdict\": \"better\", \"score\": 1}')\n")
    before = svc.ledger.export()
    with pytest.raises(GuardError, match="frozen hash"):
        svc.request_check(COORD, attempt)
    with pytest.raises(GuardError, match="frozen hash"):
        svc.self_check(W1, attempt, b"12")
    assert svc.ledger.export() == before
    assert state(svc, attempt) == "candidate"


def test_hanging_checker_gives_error_and_service_continues(svc, packs_root):
    checker = packs_root / "toy-pack" / "checker.py"
    checker.write_text("import time\ntime.sleep(30)\n")
    reregister(svc, packs_root)
    run = frozen_run(svc)
    svc.check_timeout = 0.3
    attempt = submitted(svc, run)
    out = svc.request_check(COORD, attempt)
    assert (out["verdict"], out["state"]) == ("error", "open")
    assert b"timed out" in svc.open_output(COORD, out["output_sha256"])
    assert svc.run_state(COORD, run["run_id"])["attempts"][0]["state"] == "open"


def test_self_check_creates_no_checkrun(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    out = svc.self_check(W1, attempt, b"7")
    assert out["verdict"] == "accepted" and out["score"] == 7
    assert out["summary"] == {"verdict": "better", "score": 7}
    assert svc.ledger.query("CheckRun") == []
    assert state(svc, attempt) == "open"
    assert svc.open_output(W1, out["output_sha256"]).startswith(b"{")
    with pytest.raises(GuardError):
        svc.self_check(W2, attempt, b"7")


def test_self_check_records_what_it_checked(svc):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    first = svc.self_check(W1, attempt, b"3")
    second = svc.self_check(W1, attempt, b"2")
    outputs = svc.ledger.query("Artifact", attempt_id=attempt, kind="self_check_output")
    assert [o["candidate_sha256"] for o in outputs] == [
        hashlib.sha256(b"3").hexdigest(), hashlib.sha256(b"2").hexdigest()]
    assert [first["candidate_sha256"], second["candidate_sha256"]] == [
        o["candidate_sha256"] for o in outputs]
    assert [svc.ledger.get_artifact(o["candidate_sha256"]) for o in outputs] == [b"3", b"2"]


def test_revision_two_needs_its_own_check(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    assert svc.request_check(COORD, attempt)["verdict"] == "unmet"
    svc.my_brief(W1, attempt)
    assert svc.submit_candidate(W1, attempt, b"7", "second", "cat candidate")["revision"] == 2
    assert state(svc, attempt) == "candidate"
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))
    # Even in review, revision 1's check does not carry over to revision 2.
    svc.ledger.transition(attempt, "in_review", {}, SERVICE)
    with pytest.raises(GuardError, match="no passing CheckRun"):
        svc.ledger.transition(attempt, "verified", {}, SERVICE)
    assert svc.request_check(COORD, attempt)["state"] == "verified"


def test_accept_only_by_owner(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    svc.request_check(COORD, attempt)
    for actor in (COORD, W1, R1, CA1):
        with pytest.raises(GuardError):
            svc.accept_result(actor, attempt, decided("accept it"))
    assert svc.accept_result(OWNER, attempt, decided("accept it"))["state"] == "accepted"


def test_accept_refused_before_verification(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    with pytest.raises(GuardError):
        svc.accept_result(OWNER, attempt, decided("accept it"))


def test_best_score_respects_direction(svc):
    run = frozen_run(svc)
    for data, worker in ((b"8", W1), (b"5", W2)):
        svc.request_check(COORD, submitted(svc, run, data, worker=worker))
    best = svc.run_state(COORD, run["run_id"])["best"]["i1"]
    assert best["score"] == 5  # the toy pack declares better = "lower"

    manifest = svc.pack("toy-pack").root / "pack.toml"  # the run's registered copy
    manifest.write_text(manifest.read_text().replace('better = "lower"', 'better = "higher"'))
    assert svc.run_state(COORD, run["run_id"])["best"]["i1"]["score"] == 8


def test_full_output_retrievable(svc, packs_root):
    noise = "x" * 300_000
    checker = packs_root / "toy-pack" / "checker.py"
    checker.write_text(f"import sys\nprint({noise!r})\nsys.exit(2)\n")
    reregister(svc, packs_root)
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    out = svc.request_check(COORD, attempt)
    assert out["verdict"] == "error"  # the output is not JSON
    head, note, tail = out["summary"].split("\n\n")
    assert noise.startswith(head) and noise.endswith(tail.rstrip("\n"))
    assert 0 < len(head) <= 2_000 and 0 < len(tail) <= 2_000
    assert "stored whole under its hash, output_sha256" in note
    full = svc.open_output(COORD, out["output_sha256"])
    assert full == noise.encode() + b"\n"
    assert hashlib.sha256(full).hexdigest() == out["output_sha256"]


def test_open_output_respects_roles(svc):
    run = frozen_run(svc)
    attempt = submitted(svc, run, b"12")
    sha = svc.request_check(COORD, attempt)["output_sha256"]
    assert json.loads(svc.open_output(W1, sha))["verdict"] == "valid"
    assert svc.open_output(OWNER, sha) == svc.open_output(COORD, sha)
    for actor in (W2, CA1, R1):
        with pytest.raises(GuardError):
            svc.open_output(actor, sha)
    with pytest.raises(GuardError):
        svc.open_output(COORD, "0" * 64)


HELDOUT_CHECKER = """import json, pathlib, sys
args = sys.argv[1:]
secret = pathlib.Path(args[args.index("--heldout") + 1], "secret").read_text()
print(json.dumps({"verdict": "better", "score": 1, "secret": secret}))
"""


def test_heldout_directory_is_given_to_the_checker(svc, packs_root):
    """`[heldout] path` names the held-out data; a relative path is taken from
    the project's pack directory."""
    (packs_root / "held" / "toy-pack").mkdir(parents=True)
    (packs_root / "held" / "toy-pack" / "secret").write_text("forty-two")
    source = packs_root / "toy-pack"
    (source / "checker.py").write_text(HELDOUT_CHECKER)
    manifest = source / "pack.toml"
    manifest.write_text(manifest.read_text().replace(
        '"--beat", "{beat}", "--floor", "{floor}",', '"--heldout", "{heldout}",')
        + '\n[heldout]\npath = "../held/toy-pack"\n')
    reregister(svc, packs_root)
    run = frozen_run(svc)
    out = svc.request_check(COORD, submitted(svc, run, b"7"))
    assert out["summary"]["secret"] == "forty-two"
