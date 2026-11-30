"""The report: one Markdown document, written from a run's export alone, that
someone who took no part in the run can read from top to bottom."""
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from arf.ledger import FileLedger
from arf.report import ReportError, main, render
from arf.service import LedgerService
from arf.tools import TOOLS, arguments

from helpers import (COORD, OWNER, W1, W2, claimed, decided, even_drafts, freeze_toy,
                     frozen_run, open_branch, review_run, submitted, toy_run, work)
from test_replay import held_pack

GENERATED = {"## The question", "## The owner's decisions", "## Routes tried",
             "## What was verified", "## What did not work", "## Branch targets",
             "## Usage by role", "## How to reproduce", "## Appendix: full texts"}


def exported(svc, run_id, dest):
    svc.export(COORD, run_id, dest)
    return dest


def service(tmp_path, registry, packs_root, name):
    """A service with a ledger of its own, `name`, on the project."""
    return LedgerService(FileLedger(tmp_path / name), registry, project_dir=packs_root.parent)


@pytest.fixture
def toy(tmp_path, registry, packs_root):
    """The toy run, ended, and its export."""
    svc = service(tmp_path, registry, packs_root, "toy-ledger")
    run_id = toy_run(svc)
    return svc, run_id, exported(svc, run_id, tmp_path / "toy-export")


@pytest.fixture
def review(tmp_path, registry, packs_root):
    """The review run, still open, and its export."""
    svc = service(tmp_path, registry, packs_root, "review-ledger")
    run_id = review_run(svc)
    return svc, run_id, exported(svc, run_id, tmp_path / "review-export")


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
    """The section of a report under the `## heading`, up to the next `## `."""
    lines = text.split("\n")
    start = lines.index(f"## {heading}")
    end = next((n for n in range(start + 1, len(lines)) if lines[n] in GENERATED),
               len(lines))
    return "\n".join(lines[start:end])


def artifact(sha):
    return f"artifacts/{sha[:2]}/{sha}"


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
        routes, decisions = section(text, "Routes tried"), section(text, "The owner's decisions")
        attempts = svc.ledger.query("Attempt", run_id=run_id)
        assert attempts
        for att in attempts:
            assert f"### Attempt {att['id']}:" in routes
        recorded = svc.ledger.query("Decision", run_id=run_id)
        assert len(recorded) >= 3
        for decision in recorded:
            assert f"> {decision['question']}" in decisions
            assert f"> {decision['answer']}" in decisions
            assert f"(decision {decision['id']})" in decisions


def test_verified_results_carry_their_reproduction(toy, review):
    for svc, run_id, dest in (toy, review):
        text = render(dest)
        reproduce, verified = section(text, "How to reproduce"), section(text, "What was verified")
        results = list(verified_checks(svc, run_id))
        assert results
        for att, check in results:
            checker, candidate = check["checker_hash"], check["candidate_sha256"]
            assert (f"python3 {artifact(checker)} --beat 10 --floor 3 --candidate "
                    f"{artifact(candidate)}") in reproduce
            assert f"check {check['id']}" in reproduce
            assert checker in verified and f"attempt {att['id']}" in verified
        assert "arf-replay <export directory>" in reproduce


def test_failures_are_reported_with_their_evidence(toy, review):
    svc, run_id, dest = toy
    failed = section(render(dest), "What did not work")
    unmet = svc.ledger.query("CheckRun", verdict="unmet")
    assert len(unmet) == 1
    output = (dest / artifact(unmet[0]["output_sha256"])).read_text()
    assert output.strip() == '{"verdict": "valid", "score": 12}'
    assert output.strip() in failed and f"Check {unmet[0]['id']}" in failed

    svc, run_id, dest = review
    failed = section(render(dest), "What did not work")
    (refuted,) = svc.ledger.query("Attempt", run_id=run_id, state="refuted")
    (defect,) = svc.ledger.query("Defect", attempt_id=refuted["id"])
    assert f"Attempt {refuted['id']}" in failed and "refuted" in failed
    assert f"> {defect['root_cause']}" in failed and f"defect {defect['id']}" in failed


def test_nothing_is_shortened(svc, tmp_path):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    claim = "".join(f"Step {n}: the integer stays below the bound.\n" for n in range(2000))
    claim = claim[:50_000]
    candidate = ("7" + " " * 49_999).encode()
    svc.submit_candidate(W1, attempt, candidate, claim, "cat candidate")
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert len(claim) == 50_000 and claim in text
    sha = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate")[0]["sha256"]
    assert candidate.decode() in text
    appendix = section(text, "Appendix: full texts")
    assert f"### Artifact {sha}" in appendix and f"]({artifact(sha)})" in appendix
    routes = section(text, "Routes tried")
    assert f"(#artifact-{sha})" in routes and candidate.decode() not in routes


def test_content_with_fences_stays_in_its_block(svc, tmp_path):
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    svc.submit_candidate(W1, attempt, b"````\n## Not a heading\n```\n",
                         "Two lines.\n## Also not a heading", "cat candidate")
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    headings = [line for line in top_level(text) if line.startswith("## ")]
    assert set(headings) <= GENERATED
    assert "`````\n````\n## Not a heading\n```\n`````" in text
    assert "> Two lines.\n> ## Also not a heading" in text


def test_report_is_the_same_twice(toy, review, tmp_path):
    for svc, run_id, dest in (toy, review):
        first = render(dest)
        assert render(dest) == first
        elsewhere = tmp_path / "elsewhere" / dest.name
        shutil.copytree(dest, elsewhere)
        assert render(elsewhere) == first


def test_report_needs_only_the_export(toy, tmp_path):
    svc, run_id, dest = toy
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
    check = svc.ledger.query("CheckRun")[0]
    assert f"](export/{artifact(check['output_sha256'])})" in text

    # The coordinator's account, after the question, stays where it is.
    account = ("## Account\n\nIn my reading, the second route was the better one "
               "(attempt attempt-000001).\n\n### What was learned\n\nSmall integers suffice.\n")
    question_end = text.index("## The owner's decisions")
    (folder / "REPORT.md").write_text(text[:question_end] + account + "\n" + text[question_end:],
                                      encoding="utf-8")
    (folder / "export" / "stale.txt").write_text("from the export before")
    spec.call(svc, COORD, arguments(spec, {"run_id": run_id}, svc.project_dir))
    again = (folder / "REPORT.md").read_text(encoding="utf-8")
    assert not (folder / "export" / "stale.txt").exists()
    assert account in again
    assert again.index("## The question") < again.index("## Account") < again.index(
        "## The owner's decisions")
    assert again.replace(account + "\n", "") == text


def test_an_open_run_says_so_first(review):
    _, run_id, dest = review
    text = render(dest)
    first = text.split("\n\n")[1]
    assert first.startswith(f"This report explains research run {run_id}")
    assert "had not ended when the export was taken" in first


def test_an_ended_run_gives_its_score_and_what_it_covers(toy):
    svc, run_id, dest = toy
    text = render(dest)
    assert "The owner ended the run" in text.split("\n\n")[1]
    verified = section(text, "What was verified")
    assert "The run's score is 6" in verified and "1 of the 2 instances" in verified
    assert "| Instance | Attempt | Revision | Score |" in verified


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

    assert "No result was verified in this run." in text.split("\n\n")[1]
    assert "No result was verified in this run." in section(text, "What was verified")
    assert "No result was verified" in section(text, "How to reproduce")
    failed = section(text, "What did not work")
    assert "> No integer in the range has the property." in failed
    assert "> Smith 1990, table 2" in failed
    ended = datetime.fromtimestamp(1_800_000_060, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    assert ended == "2027-01-15T08:01:00Z" and ended in failed
    for attempt in (closed, known, late):
        assert f"Attempt {attempt}" in failed


def test_a_decision_is_quoted_with_what_was_shown_and_what_was_done(toy, svc, tmp_path):
    _, run_id, dest = toy
    decisions = section(render(dest), "The owner's decisions")
    messages = decisions.index("### Messages from the owner")
    assert decisions.index("> Yes, end the run.") < messages
    assert "> Find a small integer." in decisions[messages:]

    run = frozen_run(svc)
    shown = "The best result on each instance.\nNothing is verified yet."
    svc.end_run(OWNER, run["run_id"], {"question": "Shall we stop here?",
                                       "answer": "Yes, we stop.", "shown": shown})
    decisions = section(render(exported(svc, run["run_id"], tmp_path / "second")),
                        "The owner's decisions")
    ending = decisions[decisions.index("Ending the run"):]
    order = [ending.index(part) for part in (
        "> Shall we stop here?", "> The best result on each instance.\n> Nothing is verified yet.",
        "> Yes, we stop.", "What was done: the run was ended.")]
    assert order == sorted(order)


def test_branch_targets_are_reported_beside_the_score(svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, draft["draft_id"], decided("freeze the branch's draft"))
    svc.approve_branch(OWNER, branch, decided("approve the branch"))
    even = submitted(svc, run, b"8", target_id=branch)
    assert svc.request_check(COORD, even)["state"] == "verified"
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    branches = section(text, "Branch targets")
    assert f"### Branch target {branch}" in branches
    assert "> Parity may make the search easier." in branches
    assert "> An even integer below ten." in branches and "a special case of" in branches
    assert f"attempt {even}" in branches and "score 8" in branches
    target = svc.ledger.get("Target", branch)
    assert f"branches/{target['definition_hash']}" in branches
    verified = section(text, "What was verified")
    assert f"attempt {even}" in verified and "No result on the scoring target" in verified
    assert "--candidate" in section(text, "How to reproduce")


def test_usage_is_given_by_role(toy):
    _, _, dest = toy
    usage = section(render(dest), "Usage by role")
    assert "| Role | Input tokens |" in usage
    assert re.search(r"\| workers \| 10 \|.*\| 2 \| 1 s \|", usage)
    assert "tokens: 1000" in section(render(dest), "The question")


def test_heldout_checks_say_how_to_supply_the_data(svc, packs_root, tmp_path):
    held_pack(packs_root, tmp_path / "heldout")
    svc.packs.register(packs_root / "held-pack")
    run = svc.start_run(OWNER, "held-pack", "smoke", "autonomous", decided("start the run"))
    freeze_toy(svc, run["target_id"], "held-pack")
    assert svc.request_check(COORD, work(svc, run, "i1", W1, b"8"))["state"] == "verified"
    reproduce = section(render(exported(svc, run["run_id"], tmp_path / "export")),
                        "How to reproduce")
    assert "--heldout" in reproduce and "--heldout HELDOUT_DIR" in reproduce


def test_render_names_the_runs_when_the_export_does_not(svc, tmp_path):
    first = frozen_run(svc)["run_id"]
    svc.end_run(OWNER, first, decided("end the run"))
    second = frozen_run(svc)["run_id"]
    dest = exported(svc, second, tmp_path / "export")
    (dest / "export.json").unlink()
    with pytest.raises(ReportError, match=f"{first}, {second}"):
        render(dest)
    assert render(dest, first).startswith(f"# Report on research run {first}\n")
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
