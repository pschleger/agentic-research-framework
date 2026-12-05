"""The report: a compact digest of a run, written from its export alone, that
gives every fact of the run once, with the IDs and hashes to look it up."""
import json
import re
import shutil
import subprocess
import sys
from importlib.metadata import version
from pathlib import Path

import pytest

from arf.ledger import FileLedger
from arf.registry import PackRegistry
from arf.report import ReportError, main, render
from arf.service import LedgerService
from arf.tools import TOOLS, arguments

from helpers import (COORD, OWNER, R1, R2, W1, W2, CA1, CA2, TOY_COMMAND, Clock,
                     author_and_freeze, claimed, decided, even_drafts, freeze_toy, frozen_run,
                     held_pack, open_branch, reregister, review_run, state, submitted,
                     toy_checker, toy_run, work)

GENERATED = {"## Run", "## Decisions", "## Owner messages", "## Checkers", "## Attempts",
             "## Units", "## Verified", "## Branch targets", "## Usage", "## Reproduce"}


def exported(svc, run_id, dest):
    svc.export(COORD, run_id, dest)
    return dest


def service(tmp_path, registry, packs_root, name, clock=None):
    """A service with a ledger of its own, `name`, on the project. The
    service and its ledger share `clock`, a fixed one unless given."""
    clock = clock or Clock()
    return LedgerService(FileLedger(tmp_path / name, clock=clock), registry, clock=clock,
                         project_dir=packs_root.parent)


def kept(tmp_path_factory, service_in, name, make):
    """`make` run once for the module on a service whose ledger is `name`,
    laid out as `service` lays it out, and the run exported: the directory
    it is kept in, the time on the service's clock afterwards, and what
    `make` returned, whose first item is the run's ID."""
    root = tmp_path_factory.mktemp(name) / "kept"
    service_in(root)  # the project's packs and the registry, as `svc` has them
    clock = Clock()
    packs = PackRegistry(root / "data", sources=root / "project" / "packs")
    svc = LedgerService(FileLedger(root / f"{name}-ledger", clock=clock), packs, clock=clock,
                        project_dir=root / "project")
    made = make(svc)
    exported(svc, made[0], root / f"{name}-export")
    return root, clock.now, made


def copied(kept, name, tmp_path, registry, packs_root):
    """The test's own copy of a kept run: its ledger and export, and what it
    wrote in the project, put where `service` and `exported` put them in
    `tmp_path`. Return the service on the copy, with its clock where the
    kept one stopped, and the export."""
    root, now, _ = kept
    shutil.copytree(root / f"{name}-ledger", tmp_path / f"{name}-ledger")
    shutil.copytree(root / f"{name}-export", tmp_path / f"{name}-export")
    shutil.copytree(root / "project", packs_root.parent, dirs_exist_ok=True,
                    ignore=lambda directory, names: ["packs"] if directory == str(root / "project")
                    else [])
    svc = service(tmp_path, registry, packs_root, f"{name}-ledger", Clock(now))
    return svc, tmp_path / f"{name}-export"


@pytest.fixture(scope="module")
def toy_kept(tmp_path_factory, service_in):
    """The toy run, ended, and its export, made once for the module and
    shared read-only: tests take a copy (`toy`)."""
    return kept(tmp_path_factory, service_in, "toy", lambda svc: (toy_run(svc),))


@pytest.fixture
def toy(toy_kept, tmp_path, registry, packs_root):
    """The toy run, ended, and its export: the test's own copy."""
    svc, dest = copied(toy_kept, "toy", tmp_path, registry, packs_root)
    return svc, toy_kept[2][0], dest


@pytest.fixture
def toy_made_here(tmp_path, registry, packs_root):
    """The toy run, ended, and its export, made in this test's directory, so
    that nothing it records points outside it."""
    svc = service(tmp_path, registry, packs_root, "toy-ledger")
    run_id = toy_run(svc)
    return svc, run_id, exported(svc, run_id, tmp_path / "toy-export")


@pytest.fixture(scope="module")
def review_kept(tmp_path_factory, service_in):
    """The review run, still open, and its export, made once for the module
    and shared read-only: tests take a copy (`review`)."""
    return kept(tmp_path_factory, service_in, "review", lambda svc: (review_run(svc),))


@pytest.fixture
def review(review_kept, tmp_path, registry, packs_root):
    """The review run, still open, and its export: the test's own copy."""
    svc, dest = copied(review_kept, "review", tmp_path, registry, packs_root)
    return svc, review_kept[2][0], dest


def top_level(text):
    """The lines of a Markdown text outside fenced code blocks."""
    fence = None
    for line in text.split("\n"):
        run = re.match(r"(`{3,})", line)
        if fence is None and run:
            fence = run.group(1)
        elif fence is not None and re.fullmatch(r"`{3,}", line) and len(line) >= len(fence):
            fence = None
        elif fence is None:
            yield line


def section(text, heading):
    """The section of a report under the `## heading`, up to the next one."""
    lines = text.split("\n")
    start = lines.index(f"## {heading}")
    end = next((n for n in range(start + 1, len(lines)) if lines[n] in GENERATED),
               len(lines))
    return "\n".join(lines[start:end])


def attempt_part(text, attempt_id):
    """The lines of the Attempts section about one attempt."""
    attempts = section(text, "Attempts")
    start = attempts.index(f"### {attempt_id} ")
    end = attempts.find("\n### ", start)
    return attempts[start:end if end != -1 else len(attempts)]


def artifact(sha):
    return f"artifacts/{sha[:2]}/{sha}"


def q(text):
    """Record text as the report quotes it."""
    return json.dumps(text, ensure_ascii=False)


def verified_checks(svc, run_id):
    """Each verified or accepted attempt of the run with the accepted check of
    its current revision."""
    for att in svc.ledger.query("Attempt", run_id=run_id):
        if att["state"] in ("verified", "accepted"):
            yield att, [c for c in svc.ledger.query("CheckRun", attempt_id=att["id"],
                                                    attempt_revision=att["revision"])
                        if c["verdict"] == "accepted"][-1]


def test_report_names_every_attempt_and_decision(toy, review):
    for svc, run_id, dest in (toy, review):
        text = render(dest)
        attempts, decisions = section(text, "Attempts"), section(text, "Decisions")
        recorded = svc.ledger.query("Attempt", run_id=run_id)
        assert recorded
        for att in recorded:
            assert f"### {att['id']} · {att['instance']} · " in attempts
        recorded = svc.ledger.query("Decision", run_id=run_id)
        assert len(recorded) >= 3
        for decision in recorded:
            part = decisions[decisions.index(f"### {decision['id']}\n"):]
            assert part.index(f"- question: {q(decision['question'])}") < part.index(
                f"- answer: {q(decision['answer'])}")


def test_verified_results_carry_their_reproduction(toy, review):
    for svc, run_id, dest in (toy, review):
        text = render(dest)
        reproduce, verified = section(text, "Reproduce"), section(text, "Verified")
        results = list(verified_checks(svc, run_id))
        assert results
        for att, check in results:
            checker, candidate = check["checker_hash"], check["candidate_sha256"]
            assert (f"python3 {artifact(checker)} --beat 10 --floor 3 --candidate "
                    f"{artifact(candidate)}") in reproduce
            assert f"### {check['id']} ({att['id']})" in reproduce
            assert re.search(rf"\| {att['id']} \|.*\| {check['id']} \|", verified)
            assert checker in section(text, "Checkers")
        assert reproduce.count("- exit codes: 0 accepted, 1 unmet, 2 rejected with a "
                               "counterexample") == 1
        assert reproduce.count("- time limit: 600 s") == 1
        assert "`uvx --from <checkout>/server arf-replay <export directory>`" in reproduce
        assert "`uvx --from <checkout>/server arf-report <export directory>`" in reproduce
        assert f"arf-ledger {version('arf-ledger')}" in reproduce


def test_failures_are_reported_with_their_evidence(toy, review):
    svc, run_id, dest = toy
    text = render(dest)
    (unmet,) = svc.ledger.query("CheckRun", verdict="unmet")
    output = (dest / artifact(unmet["output_sha256"])).read_text()
    assert output.strip() == '{"verdict": "valid", "score": 12}'
    part = attempt_part(text, unmet["attempt_id"])
    assert f"{unmet['id']}: unmet, score 12, exit 1" in part
    assert f"output {unmet['output_sha256']} `{output.strip()}`" in part

    svc, run_id, dest = review
    text = render(dest)
    (refuted,) = svc.ledger.query("Attempt", run_id=run_id, state="refuted")
    (defect,) = svc.ledger.query("Defect", attempt_id=refuted["id"])
    part = attempt_part(text, refuted["id"])
    assert part.startswith(f"### {refuted['id']} · r1 · refuted")
    assert f"{defect['id']} by referee referee-2" in part
    assert f"  - root cause: {q(defect['root_cause'])}" in part
    assert f"→ refuted by coordinator: {defect['id']}" in part
    assert text.count(q(defect["root_cause"])) == 1


def test_a_defect_the_service_did_not_reproduce_says_so(tmp_path, registry, packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run = svc.start_run(OWNER, "toy-pack", "review", "autonomous", decided("start the run"))
    author_and_freeze(svc, run)
    att = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, att, ["arithmetic"])
    svc.my_assignment(R1, att)
    defect = svc.file_defect(R1, att, "eight breaks it", b"8")
    assert defect["reproduced"] is False
    part = attempt_part(render(exported(svc, run["run_id"], tmp_path / "export")), att)
    assert f'{defect["defect_id"]} by referee referee-1, stage "review", not reproduced' in part
    assert "reproduced by service" not in part


def test_a_counterexample_from_a_check_is_a_defect_by_the_service(counter):
    svc, _, dest, _, bad = counter
    (defect,) = svc.ledger.query("Defect", attempt_id=bad)
    text = render(dest)
    part = attempt_part(text, bad)
    assert f"{defect['id']} by service" in part
    assert text.count(q(defect["root_cause"])) == 1


def test_record_text_is_given_in_full_and_a_long_artifact_by_size_hash_and_link(svc, tmp_path):
    """A record's text, which has no file, is given in full whatever its
    length; an artifact over 1,000 characters is given by its size and its
    file in the export, which is named by its hash."""
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    claim = "".join(f"Step {n}: the integer stays below the bound.\n" for n in range(4000))
    claim = claim[:150_000]
    candidate = ("7" + " " * 1_000).encode()
    svc.submit_candidate(W1, attempt, candidate, claim, "cat candidate")
    dest = exported(svc, run["run_id"], tmp_path / "export")
    text = render(dest)
    assert len(claim) == 150_000 and f"  - claim: {q(claim)}" in text
    sha = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate")[0]["sha256"]
    assert f"candidate [{artifact(sha)}]({artifact(sha)}) (1,001 chars)" in text
    assert candidate.decode() not in text


def test_a_very_long_output_is_not_inlined(svc, packs_root, tmp_path):
    noise = "".join(f"line {n:06d} of the checker's output\n" for n in range(10_000))
    checker = packs_root / "toy-pack" / "checker.py"
    checker.write_text(f"import sys\nsys.stdout.write({noise!r})\nsys.exit(2)\n")
    reregister(svc, packs_root)
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    sha = svc.request_check(COORD, attempt)["output_sha256"]
    dest = exported(svc, run["run_id"], tmp_path / "export")
    text = render(dest)
    assert f"output [{artifact(sha)}]({artifact(sha)}) ({len(noise):,} chars)" in text
    assert "line 000000" not in text and len(text) < 10_000
    assert (dest / artifact(sha)).read_text() == noise


def test_content_with_fences_stays_in_its_block(svc, tmp_path):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    svc.submit_candidate(W1, attempt, b"````\n## Not a heading\n```\n",
                         "Two lines.\n## Also not a heading", "cat candidate")
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    headings = [line for line in top_level(text) if line.startswith("## ")]
    assert set(headings) <= GENERATED
    assert "`````\n````\n## Not a heading\n```\n`````" in text
    assert q("Two lines.\n## Also not a heading") in text


def test_report_is_the_same_twice(toy, review, tmp_path):
    for svc, run_id, dest in (toy, review):
        first = render(dest)
        assert render(dest) == first
        elsewhere = tmp_path / "elsewhere" / dest.name
        shutil.copytree(dest, elsewhere)
        assert render(elsewhere) == first


def test_report_needs_only_the_export(toy_made_here, tmp_path):
    svc, run_id, dest = toy_made_here
    before = render(dest)
    copy = tmp_path / "archive" / "export"
    shutil.copytree(dest, copy)
    for directory in (tmp_path / "project", tmp_path / "toy-ledger", tmp_path / "data", dest):
        shutil.rmtree(directory)
    assert render(copy) == before


def test_report_tool_writes_into_the_run_folder(toy):
    svc, run_id, _ = toy
    svc.clock = lambda: 1_800_000_000.0  # both exports are taken at one time
    spec = TOOLS["report"]
    out = spec.call(svc, COORD, arguments(spec, {"run_id": run_id}, svc.project_dir))
    folder = svc.project_dir / "runs" / run_id
    assert out == {"path": str(folder / "REPORT.md")}
    assert json.loads((folder / "export" / "export.json").read_text())["run_id"] == run_id
    text = (folder / "REPORT.md").read_text(encoding="utf-8")
    assert text == render(folder / "export", run_id, links_from=folder)
    checker = svc.ledger.query("Checker")[0]["sha256"]
    assert f"](export/{artifact(checker)})" in text
    assert "[export/](export/)" in section(text, "Reproduce")

    # The coordinator's account, after the run section, stays where it is.
    account = ("## Account\n\n- In my reading, the second route was the better one "
               "(attempt-000001).\n\n### What was learned\n\n- Small integers suffice.\n")
    run_end = text.index("## Decisions")
    (folder / "REPORT.md").write_text(text[:run_end] + account + "\n" + text[run_end:],
                                      encoding="utf-8")
    (folder / "export" / "stale.txt").write_text("from the export before")
    spec.call(svc, COORD, arguments(spec, {"run_id": run_id}, svc.project_dir))
    again = (folder / "REPORT.md").read_text(encoding="utf-8")
    assert not (folder / "export" / "stale.txt").exists()
    assert account in again
    assert again.index("## Run") < again.index("## Account") < again.index("## Decisions")
    assert again.replace(account + "\n", "") == text


def test_the_run_section_gives_the_run_s_identity_and_terms(toy, review):
    svc, run_id, dest = toy
    run = section(render(dest), "Run")
    target = svc.ledger.get("Target", svc.ledger.get("Run", run_id)["scoring_target_id"])
    pack = svc.ledger.get("Run", run_id)["pack_hash"]
    for line in (f"- pack: toy-pack 0.1.0, copy [packs/toy-pack/{pack}](packs/toy-pack/{pack})",
                 "- tier: smoke",
                 "- instances: i1 beat=10 floor=3; i3 beat=20 floor=5",
                 f"- target: {target['id']}, version 1, scoring",
                 f"- statement: {q(target['statement'])}",
                 "- reviews required: 0",
                 "- budget: tokens 1000"):
        assert line in run, line
    assert "- score: per instance " in run and "lower is better" in run
    decisions = svc.ledger.query("Decision", run_id=run_id)
    assert f"- mode: checkpoint, then autonomous ({decisions[2]['id']})" in run
    assert f"- ended: 2027-01-15T08:00:00Z ({decisions[-1]['id']})" in run

    _, _, dest = review
    assert "- ended: open at export" in section(render(dest), "Run")


def test_an_ended_run_gives_its_score_and_what_it_covers(toy):
    svc, run_id, dest = toy
    verified = section(render(dest), "Verified")
    second = svc.ledger.query("Attempt", run_id=run_id)[1]["id"]
    assert "| attempt | instance | target | revision | check | score | reviews | accepted |" \
        in verified
    assert "- score: 6, final" in verified
    assert f"- best: i1 6 ({second})" in verified
    assert "- covered: 1 of 2" in verified


def test_a_run_that_verified_nothing_says_so(svc, tmp_path):
    svc.clock = lambda: 1_800_000_000.0
    run = frozen_run(svc)
    closed = claimed(svc, run)
    svc.close_route(W1, closed, "No integer in the range has the property.")
    known = claimed(svc, run, worker=W2)
    svc.close_attempt(COORD, known, "known", {"source_ref": "Smith 1990, table 2"})
    late = svc.open_attempt(COORD, run["run_id"], "i3", "slow route", "Take your time.",
                            timebox_minutes=1)
    svc.clock = lambda: 1_900_000_000.0
    assert svc.expire_due() == [late]
    text = render(exported(svc, run["run_id"], tmp_path / "export"))

    verified = section(text, "Verified")
    assert "none\n" in verified and "- score: none" in verified
    assert "### " not in section(text, "Reproduce")
    assert (f"→ closed by worker worker-1: blocker "
            f"{q('No integer in the range has the property.')}") in attempt_part(text, closed)
    assert f"→ known by coordinator: source {q('Smith 1990, table 2')}" in attempt_part(
        text, known)
    late_part = attempt_part(text, late)
    assert "- timebox: 1 min, expires 2027-01-15T08:01:00Z" in late_part
    assert "→ expired by service" in late_part


def test_a_decision_gives_question_shown_options_answer_action_and_time(toy, svc, tmp_path):
    _, _, dest = toy
    messages = section(render(dest), "Owner messages")
    assert re.search(r"- message-\d+ 2027-01-15T08:00:00Z: [0-9a-f]{64} `Find a small "
                     r"integer\.`", messages)

    run = frozen_run(svc)
    shown = "The best result on each instance.\nNothing is verified yet."
    options = ["Yes, we stop (Recommended)", "Not yet"]
    out = svc.end_run(OWNER, run["run_id"], {"question": "Shall we stop here?",
                                             "answer": "Yes, we stop (Recommended)",
                                             "shown": shown, "options": options})
    decisions = section(render(exported(svc, run["run_id"], tmp_path / "second")), "Decisions")
    part = decisions[decisions.index(f"### {out['decision_id']}\n"):]
    order = [part.index(line) for line in (
        f"- question: {q('Shall we stop here?')}", f"- shown: {q(shown)}",
        f"- options: {json.dumps(options)}", f"- answer: {q('Yes, we stop (Recommended)')}",
        f"- action: end run ({run['run_id']})", "- at: ")]
    assert order == sorted(order)
    started = decisions[:decisions.index(f"### {out['decision_id']}\n")]
    assert "- options:" not in started and "- shown:" not in started


def test_branch_targets_are_reported_beside_the_score(svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    freeze = svc.freeze_checker(OWNER, branch, draft["draft_id"],
                                decided("freeze the branch's draft"))
    approval = svc.approve_branch(OWNER, branch, decided("approve the branch"))
    even = submitted(svc, run, b"8", target_id=branch)
    assert svc.request_check(COORD, even)["state"] == "verified"
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    branches = section(text, "Branch targets")
    target = svc.ledger.get("Target", branch)
    for line in (f"### branch target even ({branch})", "- relation: special case",
                 f"- statement: {q('An even integer below ten.')}",
                 f"- reason: {q('Parity may make the search easier.')}",
                 f"- definition: [branches/{target['definition_hash']}]"
                 f"(branches/{target['definition_hash']})",
                 f"- approved: {approval['decision_id']}", f"- attempts: {even}"):
        assert line in branches, line
    checkers = section(text, "Checkers")
    assert f"### {target['checker_id']} · branch target even ({branch})" in checkers
    assert f"- frozen: " in checkers and f"by {freeze['decision_id']}, from" in checkers
    verified = section(text, "Verified")
    assert re.search(rf"\| {even} \| i1 \| branch target even \({branch}\) \| 1 \| .* \| 8 \|",
                     verified)
    assert "- score: none" in verified
    assert "--candidate" in section(text, "Reproduce")


def test_usage_is_given_by_role(toy):
    usage = section(render(toy[2]), "Usage")
    assert "| role | input | cache read | cache creation | output | agent time |" in usage
    assert "| worker | 10 | 0 | 0 | 2 | 1 s |" in usage


def test_heldout_checks_say_how_to_supply_the_data(svc, packs_root, tmp_path):
    held_pack(packs_root, tmp_path / "heldout")
    svc.packs.register(packs_root / "held-pack")
    run = svc.start_run(OWNER, "held-pack", "smoke", "autonomous", decided("start the run"))
    freeze_toy(svc, run["target_id"], "held-pack")
    assert svc.request_check(COORD, work(svc, run, "i1", W1, b"8"))["state"] == "verified"
    reproduce = section(render(exported(svc, run["run_id"], tmp_path / "export")), "Reproduce")
    assert "--heldout HELDOUT_DIR" in reproduce
    assert ("`uvx --from <checkout>/server arf-replay <export directory> --heldout "
            "<directory>`") in reproduce


def test_render_reports_the_run_it_is_given(svc, tmp_path):
    first = frozen_run(svc)["run_id"]
    svc.end_run(OWNER, first, decided("end the run"))
    second = frozen_run(svc)["run_id"]
    dest = exported(svc, second, tmp_path / "export")
    assert render(dest).startswith(f"# Run {second}\n")
    assert render(dest, first).startswith(f"# Run {first}\n")
    with pytest.raises(ReportError, match="run-999999"):
        render(dest, "run-999999")


def test_cli_prints_writes_and_refuses(toy, tmp_path, capsys):
    _, run_id, dest = toy
    assert main([str(dest)]) == 0
    assert capsys.readouterr().out == render(dest)
    out = tmp_path / "out" / "REPORT.md"
    out.parent.mkdir()
    assert main([str(dest), "--run", run_id, "-o", str(out)]) == 0
    assert out.read_text(encoding="utf-8") == render(dest, links_from=out.parent)
    assert "](../toy-export/artifacts/" in out.read_text(encoding="utf-8")

    assert main([str(tmp_path)]) == 2
    err = capsys.readouterr().err.strip()
    assert "not an export" in err and len(err.splitlines()) == 1

    altered = tmp_path / "altered"
    shutil.copytree(dest, altered)
    lines = (altered / "events.jsonl").read_text().splitlines()
    event = json.loads(lines[3])
    event["actor"]["id"] = "someone else"
    lines[3] = json.dumps(event, sort_keys=True)
    (altered / "events.jsonl").write_text("\n".join(lines) + "\n")
    assert main([str(altered)]) == 2
    err = capsys.readouterr().err.strip()
    assert err.startswith(f"arf-report: the event log in {altered} has been altered")
    assert len(err.splitlines()) == 1


def test_installed_command_and_help(toy):
    _, _, dest = toy
    out = subprocess.run([sys.executable, "-m", "arf.report", "--help"], capture_output=True,
                         text=True, timeout=60)
    assert out.returncode == 0 and "arf-report" in out.stdout
    command = Path(sys.executable).with_name("arf-report")
    out = subprocess.run([str(command), str(dest)], capture_output=True, timeout=60)
    assert out.returncode == 0, out.stderr
    assert out.stdout.decode("utf-8") == render(dest)


def outside_fences(text):
    return "\n".join(top_level(text))


def test_a_reopened_attempt_names_what_reopened_it(tmp_path, registry, packs_root):
    """An accepted check, then a reproduced defect and the coordinator's
    reassignment: the defect sent it back, not the check."""
    svc = service(tmp_path, registry, packs_root, "ledger")
    run = svc.start_run(OWNER, "toy-pack", "review", "hands_on", decided("start the run"))
    author_and_freeze(svc, run)
    att = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, att, ["assumptions", "arithmetic"])
    assert svc.request_check(COORD, att)["verdict"] == "accepted"
    svc.my_assignment(R2, att)
    defect = svc.file_defect(R2, att, "the integer is the trace", b"7")["defect_id"]
    svc.assign_revision(COORD, att)
    part = attempt_part(render(exported(svc, run["run_id"], tmp_path / "export")), att)
    reopened = [line for line in part.split("\n") if "→ open" in line]
    assert reopened == [f"- 2027-01-15T08:00:00Z → open by service: {defect} reproduced"]
    assert "released by coordinator" in part[part.index(reopened[0]):]
    assert 'reviews asked by coordinator: "assumptions", "arithmetic"' in part
    assert 'review slot "assumptions" taken by referee referee-2, no review' in part


def test_an_attempt_sent_back_by_its_check_names_the_check(toy):
    svc, run_id, dest = toy
    (unmet,) = svc.ledger.query("CheckRun", verdict="unmet")
    part = attempt_part(render(dest), unmet["attempt_id"])
    assert f"→ open by service: {unmet['id']} unmet" in part


def counterexample_run(svc):
    """A run in which a check finds a counterexample, the owner then writes,
    and the owner ends the run with that attempt left open."""
    run = svc.start_run(OWNER, "toy-pack", "smoke", "checkpoint", decided("start the run"))
    author_and_freeze(svc, run)
    good = work(svc, run, "i1", W1, b"7")
    svc.request_check(COORD, good)
    svc.clock.now += 125
    counter = work(svc, run, "i3", W2, b"-1")
    assert svc.request_check(COORD, counter)["verdict"] == "rejected_with_counterexample"
    svc.log_message(run["run_id"], "owner", "main-session",
                    b"Negative numbers are not what I meant.")
    svc.set_mode(OWNER, run["run_id"], "hands_on", decided("talk more"))
    svc.clock.now += 3600
    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    return run["run_id"], good, counter


@pytest.fixture(scope="module")
def counter_kept(tmp_path_factory, service_in):
    """The counterexample run and its export, made once for the module and
    shared read-only: tests take a copy (`counter`)."""
    return kept(tmp_path_factory, service_in, "counter", counterexample_run)


@pytest.fixture
def counter(counter_kept, tmp_path, registry, packs_root):
    """The counterexample run and its export: the test's own copy."""
    svc, dest = copied(counter_kept, "counter", tmp_path, registry, packs_root)
    run_id, good, bad = counter_kept[2]
    return svc, run_id, dest, good, bad


def test_records_are_given_in_the_order_they_happened(review, counter):
    svc, run_id, dest = review
    text = render(dest)
    (refuted,) = svc.ledger.query("Attempt", run_id=run_id, state="refuted")
    records = sorted([(int(r["id"].rsplit("-", 1)[1]), r["id"])
                      for kind in ("Review", "Defect", "CheckRun")
                      for r in svc.ledger.query(kind, attempt_id=refuted["id"])])
    assert len(records) == 4
    part = attempt_part(text, refuted["id"])
    places = [part.index(f" {record_id}") for _, record_id in records]
    assert places == sorted(places)

    svc, run_id, dest, _, bad = counter
    text = render(dest)
    assert attempt_part(text, bad).startswith(f"### {bad} · i3 · open")
    assert re.search(r"- message-\d+ 2027-01-15T08:02:05Z: [0-9a-f]{64} `Negative numbers are "
                     r"not what I meant\.`", section(text, "Owner messages"))


def test_the_checkers_drafts_and_self_tests_are_given(tmp_path, registry, packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    target = run["target_id"]
    wrong = svc.submit_checker(CA1, target, toy_checker(svc, "wrong"), TOY_COMMAND)
    assert wrong["self_test"]["failed"] == ["T02"]
    good = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    frozen = svc.freeze_checker(OWNER, target, good["draft_id"], decided("freeze the good one"))
    assert svc.request_check(COORD, work(svc, run, "i1", W1, b"7"))["state"] == "verified"
    checkers = section(render(exported(svc, run["run_id"], tmp_path / "export")), "Checkers")
    (checker,) = svc.ledger.query("Checker")
    assert f"### {checker['id']} · scoring target" in checkers
    assert (f"- frozen: 2027-01-15T08:00:00Z by {frozen['decision_id']}, from "
            f"{good['draft_id']}") in checkers
    assert (f"- {wrong['draft_id']}: author author-1, 2027-01-15T08:00:00Z, sha256 "
            f"{wrong['sha256']}, self-test 4 passed, failed T02") in checkers
    assert f"- {good['draft_id']}: author author-1, " in checkers
    assert "self-test 5 passed\n" in checkers


def test_times_come_from_the_record(counter):
    svc, run_id, dest, good, bad = counter
    text = render(dest)
    run = section(text, "Run")
    assert "- started: 2027-01-15T08:00:00Z" in run
    assert "- ended: 2027-01-15T09:02:05Z" in run
    assert "- at: 2027-01-15T09:02:05Z" in section(text, "Decisions")
    (check,) = svc.ledger.query("CheckRun", attempt_id=good)
    part = attempt_part(text, good)
    assert re.search(rf"- 2027-01-15T08:00:00Z {check['id']}: accepted, score 7, exit 0, "
                     r"[0-9.]+ s; output", part)
    assert "- 2027-01-15T08:00:00Z opened by coordinator" in part


def test_no_internal_name_reaches_the_report(toy, review, counter, svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, draft["draft_id"], decided("freeze the branch's draft"))
    even = submitted(svc, run, b"8", target_id=branch)
    svc.assign_review(COORD, even, ["parity"])
    branched = exported(svc, run["run_id"], tmp_path / "branched")
    for dest in (toy[2], review[2], counter[2], branched):
        text = outside_fences(render(dest))
        assert not re.findall(r"\b[a-z]+_[a-z_]+\b", text), dest


def test_coverage_names_the_uncovered_instances(toy, counter):
    verified = section(render(toy[2]), "Verified")
    assert "- uncovered: i3 (no attempt)" in verified
    _, _, dest, _, bad = counter
    verified = section(render(dest), "Verified")
    assert f"- uncovered: i3 ({bad} open)" in verified


def test_a_branch_target_is_named_as_replay_names_it(svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert f"### branch target even ({branch})" in section(text, "Branch targets")


def test_a_timed_out_check_says_so(svc, tmp_path):
    run = frozen_run(svc)
    slow = submitted(svc, run, b"5")
    svc.check_timeout = 0.001
    check = svc.request_check(COORD, slow)
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert f"{check['checkrun_id']}: timeout after 0.001 s (error)" in attempt_part(text, slow)


def test_each_self_check_gives_what_it_checked(svc, tmp_path):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    better = svc.self_check(W1, attempt, b"3")
    lower = svc.self_check(W1, attempt, b"2")
    svc.submit_candidate(W1, attempt, b"3", "3 is the least that passes", "cat candidate")
    again = svc.self_check(W1, attempt, b"3")
    part = attempt_part(render(exported(svc, run["run_id"], tmp_path / "export")), attempt)
    lines = [line.split(" ", 2)[2] for line in part.split("\n") if "self-check" in line]
    three, two = better["candidate_sha256"], lower["candidate_sha256"]
    assert lines == [
        f"self-check: input {three} `3`; output {better['output_sha256']} "
        f"`{json.dumps(better['summary'])}`",
        f"self-check: input {two} `2`; output {lower['output_sha256']} "
        f"`{json.dumps(lower['summary'])}`",
        f"self-check: input {three}; output {again['output_sha256']}"]
    assert f"candidate {three}; replay `cat candidate`" in part


def verified_twice(svc):
    """An attempt verified, then reopened by a reproduced defect and the
    coordinator, then revised and verified again, a minute between steps."""
    def tick(seconds=60):
        svc.clock.now += seconds
    run = svc.start_run(OWNER, "toy-pack", "review", "hands_on", decided("start the run"))
    author_and_freeze(svc, run)
    tick()
    att = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, att, ["assumptions", "arithmetic"])
    svc.request_check(COORD, att)
    tick()
    for referee in (R1, R2):
        svc.my_assignment(referee, att)
        svc.submit_review(referee, att, "pass")
    assert state(svc, att) == "verified"
    tick(300)
    defect = svc.file_defect(R1, att, "the integer is the trace", b"7")["defect_id"]
    tick()
    svc.assign_revision(COORD, att)
    tick(600)
    svc.my_brief(W2, att)
    svc.submit_candidate(W2, att, b"6", "revised", "cat candidate")
    svc.assign_review(COORD, att, ["assumptions", "arithmetic"])
    svc.request_check(COORD, att)
    tick()
    for referee in (R1, R2):
        svc.my_assignment(referee, att)
        svc.submit_review(referee, att, "pass")
    assert state(svc, att) == "verified"
    return run, att, defect


def verified_at(svc, att):
    return [e["at"] for e in svc.ledger.export()
            if e["op"] == "transition" and e["id"] == att and e["to"] == "verified"]


def test_state_changes_are_told_in_order_with_their_cause(tmp_path, registry, packs_root, toy):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run, att, defect = verified_twice(svc)
    first, last = verified_at(svc, att)
    svc.clock.now += 60
    accepted = svc.accept_result(OWNER, att, decided("accept it"))["decision_id"]
    part = attempt_part(render(exported(svc, run["run_id"], tmp_path / "export")), att)
    reviews = [r["id"] for r in svc.ledger.query("Review", attempt_id=att)]
    checks = [c["id"] for c in svc.ledger.query("CheckRun", attempt_id=att)]
    order = [part.index(line) for line in (
        f"- {first} → verified by service: {checks[0]} accepted; reviews "
        f"{reviews[0]}, {reviews[1]} passed",
        f"{defect} by referee referee-1",
        f"→ open by service: {defect} reproduced",
        "revision 2 by worker worker-2",
        f"- {last} → verified by service: {checks[1]} accepted; reviews "
        f"{reviews[2]}, {reviews[3]} passed",
        f"→ accepted by owner: {accepted}")]
    assert order == sorted(order)

    svc, run_id, dest = toy
    (unmet,) = svc.ledger.query("CheckRun", verdict="unmet")
    part = attempt_part(render(dest), unmet["attempt_id"])
    assert part.index(f"{unmet['id']}: unmet") < part.index("→ open by service") < part.index(
        "revision 2 by worker worker-3")


def test_a_reopening_names_only_the_defects_since_the_last_change(tmp_path, registry,
                                                                  packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run, att, first_defect = verified_twice(svc)
    svc.clock.now += 60
    second_defect = svc.file_defect(R1, att, "the integer is the trace", b"6")["defect_id"]
    svc.assign_revision(COORD, att)
    part = attempt_part(render(exported(svc, run["run_id"], tmp_path / "export")), att)
    reopened = [line for line in part.split("\n") if "→ open" in line]
    assert reopened[-1].endswith(f"→ open by service: {second_defect} reproduced")


def test_no_text_artifact_is_quoted_more_than_once(toy, review, counter, tmp_path, svc):
    run = frozen_run(svc)
    closed = claimed(svc, run)
    svc.self_check(W1, closed, b"12")
    svc.self_check(W1, closed, b"12")
    svc.close_route(W1, closed, "Twelve is not below ten, whatever the route.")
    closing = exported(svc, run["run_id"], tmp_path / "closing")
    for dest in (toy[2], review[2], counter[2], closing):
        text = render(dest)
        quoted = 0
        for path in sorted((dest / "artifacts").glob("*/*")):
            try:
                content = path.read_text(encoding="utf-8").strip()
            except UnicodeDecodeError:
                continue
            if len(content) >= 20:
                assert text.count(content) <= 1, (dest.name, path.name, content)
                quoted += text.count(content)
        assert quoted, dest.name


def test_a_sourced_runs_instances_are_the_units_it_took(svc_desk, tmp_path):
    from helpers import desk_run, take
    run = desk_run(svc_desk, tier="solid")
    take(svc_desk, run, "u-1", n="8")
    attempt = work(svc_desk, run, "u-1", W1, b"7")
    assert svc_desk.request_check(COORD, attempt)["state"] == "verified"
    svc_desk.release_unit(COORD, run["run_id"], "u-1", "other")
    take(svc_desk, run, "u-2", n="12")
    text = render(exported(svc_desk, run["run_id"], tmp_path / "export"))
    assert '- instances: u-1 n="8"; u-2 n="12"' in section(text, "Run")
    verified = section(text, "Verified")
    assert "- covered: 1 of 2" in verified and "- uncovered: u-2 (no attempt)" in verified
    reproduce = section(text, "Reproduce")
    assert "WORKSPACE_DIR" in reproduce and '- WORKSPACE_DIR: the pack\'s workspace, at revision' \
        in reproduce


def test_a_sourced_run_reports_its_units_standing_acceptance_and_stop(svc_desk, tmp_path):
    from helpers import desk_says, standing_run, take, unit
    clock = Clock()
    svc_desk.clock = clock
    pr = "https://example.invalid/pull/7"
    run = standing_run(svc_desk)
    take(svc_desk, run, "u-1")
    attempt = work(svc_desk, run, "u-1", W1, b"7")
    desk_says(svc_desk, publish=[{"print": {"reference": pr, "detail": "opened"}}])
    assert svc_desk.request_check(COORD, attempt)["state"] == "accepted"
    take(svc_desk, run, "u-2")
    svc_desk.release_unit(COORD, run["run_id"], "u-2", "too_hard")
    take(svc_desk, run, "u-3")
    desk_says(svc_desk, beat=[{"print": {"lease": "stop", "reason": "the desk | is closing"}}])
    clock.now += 300
    svc_desk.beat_due()
    text = render(exported(svc_desk, run["run_id"], tmp_path / "export"))

    run_part = section(text, "Run")
    assert f"- standing acceptance: yes ({run['decision_id']})" in run_part
    assert '- stopped: "the desk | is closing"' in run_part
    units_part = section(text, "Units")
    assert "| unit | taken | state | reason | attempts | publication |" in units_part
    rows = [line for line in units_part.split("\n") if line.startswith("| u-")]
    assert len(rows) == 3
    assert rows[0].startswith("| u-1 |") and "| published |" in rows[0]
    assert f"| {attempt} |" in rows[0] and pr in rows[0]
    assert rows[1].startswith("| u-2 |") and "| handed back |" in rows[1]
    assert '\\"too_hard\\"' not in rows[1] and '"too_hard" by the coordinator' in rows[1]
    assert rows[2].startswith("| u-3 |") and "| withdrawn |" in rows[2]
    assert '"the desk \\| is closing" by the source' in rows[2]
    verified = section(text, "Verified")
    assert f"| standing {run['decision_id']} |" in verified
    assert f"→ accepted by service: standing decision {run['decision_id']}" in \
        attempt_part(text, attempt)


def test_a_run_with_listed_instances_reports_no_units(toy, review):
    for _, _, dest in (toy, review):
        text = render(dest)
        assert "## Units" not in text and "standing" not in text and "- stopped" not in text

