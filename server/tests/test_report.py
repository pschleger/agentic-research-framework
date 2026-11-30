"""The report: one Markdown document, written from a run's export alone, that
someone who took no part in the run can read from top to bottom."""
import json
import re
import shutil
import subprocess
import sys
from datetime import datetime, timezone
from importlib.metadata import version
from pathlib import Path

import pytest

from arf.ledger import FileLedger
from arf.report import ReportError, main, render
from arf.service import LedgerService
from arf.tools import TOOLS, arguments

from helpers import (COORD, OWNER, R1, R2, W1, W2, W3, CA1, CA2, TOY_COMMAND, Clock,
                     author_and_freeze, claimed, decided, even_drafts, freeze_toy, frozen_run,
                     held_pack, open_branch, reregister, review_run, state, submitted,
                     toy_checker, toy_run, work)

GENERATED = {"## The question", "## The owner's decisions", "## Routes tried",
             "## What was verified", "## What did not work", "## Branch targets",
             "## Usage by role", "## How to reproduce", "## Appendix: full texts"}


def exported(svc, run_id, dest):
    svc.export(COORD, run_id, dest)
    return dest


def service(tmp_path, registry, packs_root, name, clock=None):
    """A service with a ledger of its own, `name`, on the project. The
    service and its ledger share `clock`, a fixed one unless given."""
    clock = clock or Clock()
    return LedgerService(FileLedger(tmp_path / name, clock=clock), registry, clock=clock,
                         project_dir=packs_root.parent)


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
        assert "uvx --from <checkout>/server arf-replay <export directory>" in reproduce
        assert "uvx --from <checkout>/server arf-report <export directory>" in reproduce
        assert (f"This export was written by version {version('arf-ledger')} of the "
                "framework's package, arf-ledger.") in reproduce


def test_an_export_that_names_no_version_is_reported(toy, tmp_path):
    _, run_id, dest = toy
    copy = tmp_path / "unversioned"
    shutil.copytree(dest, copy)
    index = json.loads((copy / "export.json").read_text())
    del index["arf_version"]
    (copy / "export.json").write_text(json.dumps(index))
    reproduce = section(render(copy), "How to reproduce")
    assert "The export does not record which version of the framework's package wrote it." in (
        reproduce)
    assert render(copy) == render(copy)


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
    # Quoted where the defect is first described, and once where its failure
    # is explained; Defects found refers back.
    assert section(render(dest), "Routes tried").count(f"> {defect['root_cause']}") == 1
    assert failed.count(f"> {defect['root_cause']}") == 1
    defects_found = failed[failed.index("### Defects found"):]
    assert f"> {defect['root_cause']}" not in defects_found


def test_a_defect_that_refuted_nothing_is_explained_under_defects_found(counter):
    svc, _, dest, _, bad = counter
    (defect,) = svc.ledger.query("Defect", attempt_id=bad)
    failed = section(render(dest), "What did not work")
    defects_found = failed[failed.index("### Defects found"):]
    assert defects_found.count(f"> {defect['root_cause']}") == 1


def test_nothing_is_shortened(svc, tmp_path):
    """A record's text is given in full whatever its length, and an artifact
    up to 100,000 characters is too."""
    run = frozen_run(svc)
    attempt = claimed(svc, run)
    claim = "".join(f"Step {n}: the integer stays below the bound.\n" for n in range(4000))
    claim = claim[:150_000]
    candidate = ("7" + " " * 49_999).encode()
    svc.submit_candidate(W1, attempt, candidate, claim, "cat candidate")
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert len(claim) == 150_000 and claim in text
    sha = svc.ledger.query("Artifact", attempt_id=attempt, kind="candidate")[0]["sha256"]
    assert candidate.decode() in text
    appendix = section(text, "Appendix: full texts")
    assert f"### Artifact {sha}" in appendix and f"]({artifact(sha)})" in appendix
    routes = section(text, "Routes tried")
    assert f"(#artifact-{sha})" in routes and candidate.decode() not in routes


def test_a_very_long_artifact_is_given_by_its_beginning_end_and_file(svc, packs_root,
                                                                       tmp_path):
    """Above 100,000 characters an artifact's appendix entry gives its
    beginning and end, its size and hash, and links its file in the export,
    which holds it whole."""
    noise = "".join(f"line {n:06d} of the checker's output\n" for n in range(10_000))
    assert len(noise) > 300_000
    checker = packs_root / "toy-pack" / "checker.py"
    checker.write_text(f"import sys\nsys.stdout.write({noise!r})\nsys.exit(2)\n")
    reregister(svc, packs_root)
    run = frozen_run(svc)
    attempt = submitted(svc, run)
    out = svc.request_check(COORD, attempt)
    sha = out["output_sha256"]
    dest = exported(svc, run["run_id"], tmp_path / "export")
    text = render(dest)
    appendix = section(text, "Appendix: full texts")
    entry = appendix[appendix.index(f"### Artifact {sha}"):]
    assert noise not in text and len(text) < 100_000
    assert noise[:2_000] in entry and noise[-2_000:] in entry
    assert f"{len(noise):,} characters" in entry and sha in entry
    assert f"]({artifact(sha)})" in entry
    assert "The whole content is in that file." in entry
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
    checker = svc.ledger.query("Checker")[0]["sha256"]
    assert f"](export/{artifact(checker)})" in text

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
        "> Yes, we stop.", "the run was ended.")]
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
    assert f"### Branch target even ({branch})" in branches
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
    assert ("`uvx --from <checkout>/server arf-replay <export directory> --heldout "
            "<directory>`") in reproduce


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


def outside_fences(text):
    return "\n".join(top_level(text))


def test_a_reopened_attempt_names_what_reopened_it(tmp_path, registry, packs_root):
    """An accepted check, then a reproduced defect and the coordinator's
    reassignment: the defect and the reassignment sent it back, not the check."""
    svc = service(tmp_path, registry, packs_root, "ledger")
    run = svc.start_run(OWNER, "toy-pack", "review", "hands_on", decided("start the run"))
    author_and_freeze(svc, run)
    att = work(svc, run, "r1", W1, b"7")
    svc.assign_review(COORD, att, ["assumptions", "arithmetic"])
    assert svc.request_check(COORD, att)["verdict"] == "accepted"
    svc.my_assignment(R2, att)
    defect = svc.file_defect(R2, att, "the integer is the trace", b"7")["defect_id"]
    svc.assign_revision(COORD, att)
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    ending = section(text, "Routes tried").split("#### How it ended")[-1]
    assert "gave the verdict accepted" not in ending
    assert f"defect {defect}" in ending and "the coordinator freed it" in ending


def test_an_attempt_sent_back_by_its_check_names_the_check(toy):
    svc, run_id, dest = toy
    (unmet,) = svc.ledger.query("CheckRun", verdict="unmet")
    failed = section(render(dest), "What did not work")
    assert f"check {unmet['id']}" in failed or f"Check {unmet['id']}" in failed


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


@pytest.fixture
def counter(tmp_path, registry, packs_root):
    svc = service(tmp_path, registry, packs_root, "counter-ledger")
    run_id, good, bad = counterexample_run(svc)
    return svc, run_id, exported(svc, run_id, tmp_path / "counter-export"), good, bad


def test_an_ended_run_calls_nothing_in_progress(counter):
    _, _, dest, _, bad = counter
    text = render(dest)
    assert "still in progress" not in text
    assert "when the export was taken" not in text
    assert "left open when the owner ended the run" in section(text, "Routes tried")
    assert "1 was left open when the owner ended the run" in text.split("\n\n")[2]


def test_records_are_given_in_the_order_they_happened(review, counter):
    svc, run_id, dest = review
    text = render(dest)
    assert "a lower number always came earlier" in text.split("## The question")[0]
    (refuted,) = svc.ledger.query("Attempt", run_id=run_id, state="refuted")
    labels = {"Review": "Review", "Defect": "Defect", "CheckRun": "Check"}
    records = sorted([(int(r["id"].rsplit("-", 1)[1]), f"{labels[kind]} {r['id']}")
                      for kind in labels
                      for r in svc.ledger.query(kind, attempt_id=refuted["id"])])
    assert len(records) == 4
    routes = section(text, "Routes tried")
    attempt = routes[routes.index(f"### Attempt {refuted['id']}"):]
    places = [attempt.index(label) for _, label in records]
    assert places == sorted(places)

    svc, run_id, dest, _, bad = counter
    routes = section(render(dest), "Routes tried")
    (check,) = svc.ledger.query("CheckRun", attempt_id=bad)
    wrote = routes.index("The owner then wrote")
    assert routes.index(f"Check {check['id']}") < wrote
    assert routes[wrote:].split("\n\n")[1] == "> Negative numbers are not what I meant."


def test_the_checker_s_self_test_and_what_a_checker_is_are_given(tmp_path, registry,
                                                                  packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run = svc.start_run(OWNER, "toy-pack", "smoke", "autonomous", decided("start the run"))
    target = run["target_id"]
    wrong = svc.submit_checker(CA1, target, toy_checker(svc, "wrong"), TOY_COMMAND)
    assert wrong["self_test"]["failed"] == ["T02"]
    good = svc.submit_checker(CA1, target, toy_checker(svc), TOY_COMMAND)
    svc.submit_checker(CA2, target, toy_checker(svc, "copy"), TOY_COMMAND)
    svc.freeze_checker(OWNER, target, good["draft_id"], decided("freeze the good draft"))
    assert svc.request_check(COORD, work(svc, run, "i1", W1, b"7"))["state"] == "verified"
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    reading = text.split("## The question")[0]
    assert "written without sight of any candidate" in reading
    assert "The ledger service is the program that keeps this record and runs the checks" \
        in reading
    verified = section(text, "What was verified")
    assert f"draft {wrong['draft_id']}" in verified and "failed T02" in verified
    assert f"draft {good['draft_id']}" in verified and "passed all 5" in verified


def test_times_come_from_the_record(counter, tmp_path):
    svc, run_id, dest, good, bad = counter
    text = render(dest)
    first = text.split("\n\n")[1]
    assert "started at 2027-01-15T08:00:00Z" in first
    assert "ended the run at 2027-01-15T09:02:05Z" in first
    decisions = section(text, "The owner's decisions")
    assert "recorded at 2027-01-15T09:02:05Z" in decisions  # the end of the run
    assert "received at 2027-01-15T08:02:05Z" in decisions  # the owner's message
    routes = section(text, "Routes tried")
    (check,) = svc.ledger.query("CheckRun", attempt_id=good)
    assert re.search(rf"Check {check['id']} of this revision, at 2027-01-15T08:00:00Z, took "
                     r"[0-9.]+ s", routes)
    assert "It was opened at 2027-01-15T08:00:00Z" in routes

    # A record whose events carry no time reads the same, without times.
    copy = tmp_path / "untimed"
    shutil.copytree(dest, copy)
    events = [json.loads(line) for line in (copy / "events.jsonl").read_text().splitlines()]
    prev = ""
    from arf.ledger.eventstore import event_hash
    for event in events:
        event.pop("at", None)
        event["prev"] = prev
        prev = event_hash(event)
    (copy / "events.jsonl").write_text("".join(json.dumps(e, sort_keys=True) + "\n"
                                               for e in events))
    untimed = render(copy)
    assert "None" not in untimed and " at 2027-01-15T08:00:00Z" not in untimed.replace(
        "taken at 2027-01-15T09:02:05Z", "")


def test_the_report_tool_links_its_export_directory(toy):
    svc, run_id, _ = toy
    spec = TOOLS["report"]
    out = spec.call(svc, COORD, arguments(spec, {"run_id": run_id}, svc.project_dir))
    text = Path(out["path"]).read_text(encoding="utf-8")
    assert "[export/](export/)" in section(text, "How to reproduce")


def test_no_internal_name_reaches_the_prose(toy, review, counter, svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    draft, _ = even_drafts(svc, branch)
    svc.freeze_checker(OWNER, branch, draft["draft_id"], decided("freeze the branch's draft"))
    even = submitted(svc, run, b"8", target_id=branch)
    svc.assign_review(COORD, even, ["parity"])
    branched = exported(svc, run["run_id"], tmp_path / "branched")
    for dest in (toy[2], review[2], counter[2], branched):
        prose = outside_fences(render(dest))
        assert not re.findall(r"\b[a-z]+_[a-z_]+\b", prose), dest


def test_partial_coverage_says_what_became_of_the_other_instances(toy, counter):
    verified = section(render(toy[2]), "What was verified")
    assert "Instance i3 has no verified result: no route was opened on it." in verified
    _, _, dest, _, bad = counter
    verified = section(render(dest), "What was verified")
    assert f"Instance i3 has no verified result: its route, attempt {bad}," in verified


def test_who_ended_each_route_and_what_reproduced_means(svc, tmp_path):
    svc.clock = Clock()
    run = frozen_run(svc)
    closed = claimed(svc, run)
    svc.close_route(W1, closed, "No integer in the range has the property.")
    known = claimed(svc, run, worker=W2)
    svc.close_attempt(COORD, known, "known", {"source_ref": "Smith 1990, table 2"})
    late = svc.open_attempt(COORD, run["run_id"], "i3", "slow route", "Take your time.",
                            timebox_minutes=1)
    svc.clock.now += 3600
    assert svc.expire_due() == [late]
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    failed = section(text, "What did not work")
    assert "Its worker, worker-1, gave up the route" in failed
    assert "The coordinator closed it as known" in failed
    assert "the ledger service expired it" in failed
    assert "reproduced when the ledger service ran the pack's reproduce command" in \
        text.split("## The question")[0]


def test_usage_is_agent_time(toy):
    usage = section(render(toy[2]), "Usage by role")
    assert "| Agent time |" in usage and "overlaps when agents work in parallel" in usage
    assert "Wall-clock" not in usage


def test_a_branch_target_is_named_as_replay_names_it(svc, tmp_path):
    run = frozen_run(svc)
    branch = open_branch(svc, run)
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert f"### Branch target even ({branch})" in section(text, "Branch targets")


def test_the_checker_and_each_defect_are_described_once(toy, review):
    svc, run_id, dest = toy
    verified = section(render(dest), "What was verified")
    checker = svc.ledger.query("Checker")[0]["sha256"]
    assert verified.count(f"with hash {checker}") == 1
    text = render(review[2])
    assert text.count("Its minimal trace:") == 1


def test_prose_slips(svc, tmp_path, review):
    run = frozen_run(svc)
    svc.end_run(OWNER, run["run_id"], decided("end the run"))
    first = render(exported(svc, run["run_id"], tmp_path / "export")).split("\n\n")[1]
    assert first.count("verified") == 1
    question = section(render(review[2]), "The question")
    assert "holds 1 instance, a separate case" in question

    svc2, run_id, _ = review
    slow = work(svc2, {"run_id": run_id}, "r1", W3, b"5")
    svc2.assign_review(COORD, slow, ["assumptions"])
    svc2.check_timeout = 0.001
    svc2.request_check(COORD, slow)
    text = render(exported(svc2, run_id, tmp_path / "timed-out"))
    assert "an error, which" not in text and "timeout" in text


def test_short_self_check_outputs_are_quoted(toy):
    routes = section(render(toy[2]), "Routes tried")
    after = routes[routes.index("Self-check by its worker"):]
    assert after.split("\n\n")[1] == '```\n{"verdict": "better", "score": 7}\n```'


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


def test_a_re_verified_attempt_gives_its_last_verification_time(tmp_path, registry,
                                                                packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run, att, _ = verified_twice(svc)
    first, last = verified_at(svc, att)
    ending = section(render(exported(svc, run["run_id"], tmp_path / "once")),
                     "Routes tried").split("#### How it ended")[-1]
    assert f"verified it at {last}" in ending and first not in ending

    svc.clock.now += 60
    svc.accept_result(OWNER, att, decided("accept it"))
    ending = section(render(exported(svc, run["run_id"], tmp_path / "accepted")),
                     "Routes tried").split("#### How it ended")[-1]
    opened = next(e["at"] for e in svc.ledger.export() if e["op"] == "create" and e["id"] == att)
    ran = (datetime.strptime(last, "%Y-%m-%dT%H:%M:%SZ")
           - datetime.strptime(opened, "%Y-%m-%dT%H:%M:%SZ")).total_seconds()
    assert ran == 1080  # to the second verification, not the first
    assert "It ran for 18 min 0 s, from its opening to its end." in ending


def test_state_changes_are_told_where_they_happen(tmp_path, registry, packs_root, toy):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run, att, defect = verified_twice(svc)
    first, _ = verified_at(svc, att)
    routes = section(render(exported(svc, run["run_id"], tmp_path / "export")), "Routes tried")
    attempt = routes[routes.index(f"### Attempt {att}"):]
    revision_1 = attempt[:attempt.index("#### Revision 2")]
    told = revision_1.index(f"The ledger service verified this revision at {first}")
    reopened = revision_1.index("back to open")
    assert told < revision_1.index(f"Defect {defect}") < reopened
    assert f"defect {defect}" in revision_1[reopened - 200:]

    svc, run_id, dest = toy
    (unmet,) = svc.ledger.query("CheckRun", verdict="unmet")
    routes = section(render(dest), "Routes tried")
    attempt = routes[routes.index(f"### Attempt {unmet['attempt_id']}"):]
    revision_1 = attempt[:attempt.index("#### Revision 2")]
    assert revision_1.index(f"Check {unmet['id']}") < revision_1.index("back to open")


def test_a_reopening_names_only_the_defects_since_the_last_change(tmp_path, registry,
                                                                  packs_root):
    svc = service(tmp_path, registry, packs_root, "ledger")
    run, att, first_defect = verified_twice(svc)
    svc.clock.now += 60
    second_defect = svc.file_defect(R1, att, "the integer is the trace", b"6")["defect_id"]
    svc.assign_revision(COORD, att)
    routes = section(render(exported(svc, run["run_id"], tmp_path / "export")), "Routes tried")
    ending = routes.split("#### How it ended")[-1]
    assert f"defect {second_defect}" in ending and f"defect {first_defect}" not in ending
    revision_2 = routes[routes.index("#### Revision 2"):routes.index("#### How it ended")]
    reopening = revision_2[revision_2.rindex("After "):]
    assert f"defect {first_defect}" not in reopening.split("\n")[0]


def test_the_message_list_says_which_messages_appear_in_the_routes(toy):
    decisions = section(render(toy[2]), "The owner's decisions")
    assert "where it fell among a route's records" in decisions


def test_a_clock_that_goes_back_gives_no_negative_span(tmp_path, registry, packs_root):
    clock = Clock()
    svc = service(tmp_path, registry, packs_root, "ledger", clock)
    run = frozen_run(svc)
    att = claimed(svc, run)
    clock.now -= 30
    svc.close_route(W1, att, "No integer in the range has the property.")
    text = render(exported(svc, run["run_id"], tmp_path / "export"))
    assert "-30 s" not in text and "It ran for" not in text


def test_what_did_not_work_uses_the_ended_run_wording(counter):
    failed = section(render(counter[2]), "What did not work")
    assert "state is now open" not in failed
    assert "It was left open when the owner ended the run." in failed
