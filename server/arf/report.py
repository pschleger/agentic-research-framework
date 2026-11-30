"""`arf-report`: the report of a run, written from its export alone.

The report is one Markdown document for a person who took no part in the
run: what was asked, what the owner decided, every route tried and how it
ended, what was verified and with which check, what did not work, the branch
targets, the usage by role, and how to run the checks again. It is built only
from an export (see `LedgerService.export`), loaded and verified as
`arf-replay` loads it (`arf.replay.load_export`), so it can be written at any
time, long after the run, by anyone who holds the export.

Nothing is shortened. Text up to a modest length is quoted where it is
mentioned: prose as a block quote, files and outputs verbatim in a fenced
block. Longer text is given in full in an appendix at the end, one entry per
artifact (by hash) or per record, and the body links to the entry and to the
artifact's file under `artifacts/`. The report carries no time of its own,
so two renders of one export are identical.

`write` puts a report in a file. An `## Account` section in the file it
replaces, which the coordinator writes after the question section, is kept
there; the generator writes everything else.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shlex
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

from .ledger import ChainError, guards
from .pack import PackError, aggregate, load_pack, placeholders
from .replay import (EARLIER_VERSION, HASH, REPLAYABLE, Export, ExportRefused, artifact_name,
                     check_command, load_export, pack_copy_name)

# Text longer than this is given in the appendix rather than where it is mentioned.
INLINE_CHARS = 2000
INLINE_LINES = 40

QUESTION = "## The question"
ACCOUNT = "## Account"
DECISIONS = "## The owner's decisions"
ROUTES = "## Routes tried"
VERIFIED = "## What was verified"
FAILED = "## What did not work"
BRANCHES = "## Branch targets"
USAGE = "## Usage by role"
REPRODUCE = "## How to reproduce"
APPENDIX = "## Appendix: full texts"
GENERATED = (QUESTION, DECISIONS, ROUTES, VERIFIED, FAILED, BRANCHES, USAGE, REPRODUCE,
             APPENDIX)

VERDICT_NAMES = {"accepted": "accepted", "unmet": "unmet",
                 "rejected_with_counterexample": "rejected with a counterexample",
                 "malformed": "malformed", "alarm": "alarm", "error": "error"}

VERDICT_MEANINGS = (
    ("accepted", "the candidate is well formed and meets the target's claim. Only this "
                 "verdict can make a result verified."),
    ("unmet", "the candidate is well formed and valid, but it does not meet the target's "
              "claim."),
    ("rejected with a counterexample", "the checker found a case that shows the claim is "
                                       "false."),
    ("malformed", "the candidate is not in the form a claim must take."),
    ("alarm", "the checker met a case it is written to flag for a person rather than judge."),
    ("error", "the checker failed: it exited with a code its verdict map does not name, "
              "printed no result, or could not be started."),
    ("timeout", "the check did not finish within its time limit; it counts as an error."),
)

# Each attempt state: its name in prose, and what it means.
STATES = {
    "open": ("open", "work on it had not finished when the export was taken"),
    "candidate": ("candidate", "its worker submitted a candidate that had not been checked yet"),
    "in_review": ("in review", "its candidate was being checked or reviewed"),
    "verified": ("verified", "a check accepted its current revision and every required review "
                             "passed"),
    "accepted": ("accepted", "it was verified, and the owner accepted it as a result"),
    "refuted": ("refuted", "a reproduced defect showed it to be wrong"),
    "known": ("known", "its result turned out to be known already"),
    "closed": ("closed", "the route was given up, with what blocked it"),
    "expired": ("expired", "its time ran out before it produced a candidate"),
}

MODE_MEANINGS = {
    "hands_on": "hands-on, in which the coordinator stops for the owner often, to show what "
                "was learned and decide together what to try next",
    "checkpoint": "checkpoint, in which the coordinator stops for the owner at moments it "
                  "judges worth a conversation, such as a pivot or a result ready to accept",
    "autonomous": "autonomous, in which the coordinator stops for the owner only for the "
                  "owner's decisions",
}

ROLE_NAMES = {"coordinator": "coordinator", "worker": "workers", "referee": "referees",
              "checker_author": "checker authors"}
ROLE_ORDER = ("coordinator", "worker", "referee", "checker_author")

TOKEN_COLUMNS = (("input", "Input tokens"), ("cache_read", "Cache-read tokens"),
                 ("cache_creation", "Cache-creation tokens"), ("output", "Output tokens"))

RELATIONS = {"special_case": "a special case of", "weaker_claim": "a weaker claim than",
             "generalization": "a generalisation of",
             "related_question": "a question related to"}

ACTIONS = {"start_run": "Starting the run", "freeze_checker": "Freezing a checker",
           "accept_result": "Accepting a result", "approve_branch": "Approving a branch target",
           "set_mode": "Changing how involved the owner is", "end_run": "Ending the run"}

ENDED_WITHOUT_RESULT = ("closed", "refuted", "known", "expired")


class ReportError(Exception):
    """The export does not say which run to report on, or does not hold it."""


def render(export_dir: Path, run_id: str | None = None, links_from: Path | None = None) -> str:
    """The report of run `run_id` (the run `export.json` names when None) as
    Markdown, built only from the export in `export_dir`. Links to the
    export's files are relative to `links_from`, the directory the report is
    read from (the export directory when None). Raise NotAnExport,
    ChainError or ExportRefused as `arf.replay.load_export` does, and
    ReportError when the run cannot be chosen."""
    export_dir = Path(export_dir)
    loaded = load_export(export_dir)
    run = _chosen_run(loaded, run_id)
    prefix = ""
    if links_from is not None:
        relative = Path(os.path.relpath(export_dir.resolve(), Path(links_from).resolve()))
        prefix = "" if relative == Path(".") else relative.as_posix() + "/"
    return _Report(loaded, run, prefix).text()


def write(export_dir: Path, path: Path, run_id: str | None = None) -> Path:
    """Write the report of a run in the export `export_dir` to `path`, with
    links relative to the file. An `## Account` section in the file it
    replaces is kept, after the question section."""
    path = Path(path)
    text = render(export_dir, run_id, links_from=path.parent)
    try:
        account = _account(path.read_text(encoding="utf-8"))
    except (FileNotFoundError, UnicodeDecodeError):
        account = None
    if account is not None:
        text = _with_account(text, account)
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, partial = tempfile.mkstemp(dir=path.parent, prefix=f".{path.name}.")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="\n") as f:
            f.write(text)
        os.replace(partial, path)
    except BaseException:
        Path(partial).unlink(missing_ok=True)
        raise
    return path


def _chosen_run(loaded: Export, run_id: str | None) -> dict[str, Any]:
    if run_id is not None:
        try:
            return loaded.ledger.get("Run", run_id)
        except KeyError:
            raise ReportError(f"the event log in {loaded.directory} holds no run "
                              f"{run_id}") from None
    if loaded.run is not None:
        return loaded.run
    runs = loaded.ledger.query("Run")
    if len(runs) == 1:
        return runs[0]
    if not runs:
        raise ReportError(f"the event log in {loaded.directory} holds no run")
    raise ReportError(f"{loaded.directory} does not name the run it exports, and its event log "
                      f"holds several: {', '.join(r['id'] for r in runs)}; name the run to "
                      "report on")


# ---- the Account section ---------------------------------------------------
def _lines_outside_fences(lines: list[str]) -> Iterator[tuple[int, str]]:
    """The numbered lines of Markdown that lie outside fenced code blocks."""
    fence = None
    for number, line in enumerate(lines):
        opening = re.match(r"(`{3,}|~{3,})", line)
        if fence is None and opening:
            fence = opening.group(1)
        elif fence is not None:
            if line.rstrip() == fence[0] * len(line.rstrip()) and len(line.rstrip()) >= len(fence):
                fence = None
        else:
            yield number, line


def _account(text: str) -> str | None:
    """The `## Account` section of a report: from its heading to the next
    heading the generator writes."""
    lines = text.split("\n")
    start = end = None
    for number, line in _lines_outside_fences(lines):
        if start is None and line.rstrip() == ACCOUNT:
            start = number
        elif start is not None and line.rstrip() in GENERATED:
            end = number
            break
    if start is None:
        return None
    return "\n".join(lines[start:end]).rstrip("\n") + "\n"


def _with_account(text: str, account: str) -> str:
    """The report `text` with `account` placed after its question section."""
    lines = text.split("\n")
    for number, line in _lines_outside_fences(lines):
        if line == DECISIONS:
            return "\n".join(lines[:number] + account.split("\n") + lines[number:])
    return text.rstrip("\n") + "\n\n" + account


# ---- formatting ------------------------------------------------------------
def _number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def _duration(seconds: float) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {seconds} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


def _fits(text: str) -> bool:
    return len(text) <= INLINE_CHARS and text.count("\n") < INLINE_LINES


def _text_lines(text: str) -> list[str]:
    lines = text.split("\n")
    if len(lines) > 1 and lines[-1] == "":
        lines.pop()
    return lines


def _fenced(text: str) -> list[str]:
    """`text` verbatim in a fenced block whose fence is longer than any run of
    backticks in it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    fence = "`" * max(3, longest + 1)
    return [fence, *_text_lines(text), fence]


def _quoted(text: str) -> list[str]:
    return [f"> {line}" if line else ">" for line in _text_lines(text)]


def _code(text: str) -> str | None:
    """`text` as inline code, when it is one short line."""
    if "\n" in text or len(text) > 200 or not text.strip():
        return None
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    tick = "`" * (longest + 1)
    pad = " " if text.startswith("`") or text.endswith("`") else ""
    return f"{tick}{pad}{text}{pad}{tick}"


def _state(state: str) -> str:
    """An attempt state with what it means."""
    name, meaning = STATES.get(state, (state, "a state this report does not know"))
    return f"{name}: {meaning}"


def _covering(covered: Any, instances: Any) -> str:
    """How many of the tier's instances a score covers, in words."""
    if instances == 1 and covered == 1:
        return "the one instance in the tier"
    if covered == instances:
        return f"all {instances} instances in the tier"
    return f"{covered} of the {instances} instances in the tier"


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|")


def _anchor(heading: str) -> str:
    """The anchor a Markdown renderer gives a heading."""
    return re.sub(r"[^\w\- ]", "", heading.lstrip("#").strip().lower()).replace(" ", "-")


def _and(items: list[str]) -> str:
    if len(items) <= 2:
        return " and ".join(items)
    return ", ".join(items[:-1]) + " and " + items[-1]


def _plural(count: int, one: str, many: str | None = None) -> str:
    return f"{count} {one if count == 1 else (many or one + 's')}"


class _Report:
    def __init__(self, loaded: Export, run: dict[str, Any], prefix: str) -> None:
        self.dir = loaded.directory
        self.index = loaded.index if loaded.run is not None and loaded.run["id"] == run["id"] \
            else None
        self.ledger = loaded.ledger
        self.events = self.ledger.export()
        self.run = run
        self.prefix = prefix
        # Texts too long to quote where they are mentioned: heading -> lines.
        self.appendix: dict[str, list[str]] = {}
        self.scoring = self.ledger.get("Target", run["scoring_target_id"])
        self.branches = [t for t in self.ledger.query("Target", run_id=run["id"])
                         if t["role"] == "branch"]
        self.attempts = self.ledger.query("Attempt", run_id=run["id"])
        self.decisions = [d for d in self.ledger.query("Decision") if d["run_id"] == run["id"]]
        self.pack, self.pack_problem = self._pack()

    # ---- reading the export ---------------------------------------------
    def _pack(self) -> tuple[Any, str | None]:
        name = pack_copy_name(self.run["pack"], self.run["pack_hash"])
        try:
            return load_pack(self.dir / name), None
        except PackError as exc:
            return None, (f"The copy of the pack the run started with, {name}, cannot be read "
                          f"from the export ({'; '.join(exc.problems)}), so the report gives "
                          "what the ledger recorded without it.")

    def _link(self, name: str) -> str:
        return f"[{name}]({self.prefix}{name})"

    def _bytes(self, sha: Any) -> tuple[bytes | None, str]:
        """The bytes of an exported artifact, or why there are none."""
        if not (isinstance(sha, str) and HASH.fullmatch(sha)):
            return None, "The record names no valid artifact hash for it."
        name = artifact_name(sha)
        try:
            data = (self.dir / name).read_bytes()
        except FileNotFoundError:
            return None, f"Its file, {name}, is not in the export."
        except OSError as exc:
            return None, f"Its file, {name}, cannot be read: {exc.strerror}."
        if hashlib.sha256(data).hexdigest() != sha:
            return None, (f"Its file in the export, {self._link(name)}, does not match the hash "
                          "recorded for it, so it is not quoted.")
        return data, ""

    def _transitions(self, attempt_id: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["op"] == "transition" and e["id"] == attempt_id]

    def _candidate(self, attempt_id: str, revision: int) -> dict[str, Any] | None:
        arts = self.ledger.query("Artifact", attempt_id=attempt_id, attempt_revision=revision,
                                 kind="candidate")
        return arts[-1] if arts else None

    def _accepted_check(self, att: dict[str, Any]) -> dict[str, Any] | None:
        """The accepted check of an attempt's current revision and candidate."""
        checks = [c for c in self.ledger.query("CheckRun", attempt_id=att["id"])
                  if c["verdict"] == "accepted" and guards.bound_to_current(self.ledger, att, c)]
        return checks[-1] if checks else None

    def _target_words(self, target_id: str) -> str:
        if target_id == self.scoring["id"]:
            return "the scoring target"
        return f"branch target {target_id}"

    # ---- quoting ----------------------------------------------------------
    def _text(self, text: str, heading: str, prose: bool, what: str,
              file: str | None = None) -> list[str]:
        """Lines that quote `text`, or, when it is too long, say where in the
        appendix (under `heading`) it is given in full."""
        if text == "":
            return ["It is empty."]
        if _fits(text):
            return _quoted(text) if prose else _fenced(text)
        if heading not in self.appendix:
            where = f" Its file is {self._link(file)}." if file else ""
            self.appendix[heading] = [f"{what[0].upper()}{what[1:]}.{where}", "",
                                      *_fenced(text)]
        place = f" and in the file {self._link(file)}" if file else ""
        return [f"It is {len(text):,} characters long, so it is given in full in "
                f"[the appendix](#{_anchor(heading)}){place}."]

    def _artifact(self, sha: Any, what: str, prose: bool = False) -> list[str]:
        """Lines that quote the artifact `sha`, which is `what`."""
        data, problem = self._bytes(sha)
        if data is None:
            return [problem]
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return [f"Its {len(data):,} bytes are not text; they are in the file "
                    f"{self._link(artifact_name(sha))}."]
        return self._text(text, f"### Artifact {sha}", prose, what, artifact_name(sha))

    def _record_text(self, text: Any, heading: str, what: str) -> list[str]:
        """Lines that quote prose a record holds, such as a claim."""
        if not isinstance(text, str):
            text = json.dumps(text, indent=2, sort_keys=True, ensure_ascii=False)
            return self._text(text, f"### {heading}", False, what)
        return self._text(text, f"### {heading}", True, what)

    # ---- the document -----------------------------------------------------
    def text(self) -> str:
        body = [*self._introduction(), *self._question(), *self._decisions(), *self._routes(),
                *self._verified(), *self._failed(), *self._branch_targets(), *self._usage(),
                *self._reproduce()]
        if self.appendix:
            body += [APPENDIX, "",
                     "This section holds, in full, every text too long to quote where it is "
                     "mentioned. Each entry is named by the hash of its artifact, or by the "
                     "record it belongs to.", ""]
            for heading, lines in self.appendix.items():
                body += [heading, "", *lines, ""]
        return "\n".join(body).rstrip("\n") + "\n"

    def _verified_attempts(self) -> list[dict[str, Any]]:
        return [a for a in self.attempts if a["state"] in ("verified", "accepted")]

    def _best(self) -> tuple[dict[str, dict] | None, Any, dict[str, Any] | None]:
        """The best verified score per instance, the run's score and its
        coverage: as fixed at the end, for an ended run."""
        run = self.run
        if run.get("state") == "ended":
            return (run.get("final_best") or {}, run.get("final_score"),
                    {"covered": run.get("covered"), "instances": run.get("instances")})
        if self.pack is None:
            return None, None, None
        best = guards.best_verified(self.ledger, run, self.pack.better == "lower")
        scores = [held["score"] for held in best.values()]
        score = aggregate(self.pack.aggregate, scores) if scores else None
        return best, score, {"covered": len(best),
                             "instances": len(self.pack.instances(run["tier"]))}

    def _introduction(self) -> list[str]:
        run = self.run
        taken = (f", taken at {self.index['exported_at']}"
                 if self.index and self.index.get("exported_at") else "")
        verified = self._verified_attempts()
        first = (f"This report explains research run {run['id']}, which worked on the problem "
                 f"pack {run['pack']} at its tier {run['tier']}. It is written from the run's "
                 f"export alone{taken}, so anyone who holds the export can read it, and check "
                 "it again, without the project, the ledger or the people who did the work. ")
        best, score, coverage = self._best()
        if run.get("state") == "ended":
            first += "The owner ended the run, which fixed its score: "
            first += (f"{_number(score)}, from verified results on "
                      f"{_covering(coverage['covered'], coverage['instances'])}. "
                      if score is not None
                      else "no result on the scoring target was verified, so it has none. ")
        else:
            first += ("The run had not ended when the export was taken, so this report "
                      "describes it as it stood then, and its results could still change. ")
        if not verified:
            first += "No result was verified in this run."
        else:
            first += (f"{_plural(len(verified), 'result was', 'results were')} verified; "
                      f"{'it is' if len(verified) == 1 else 'they are'} listed under What was "
                      "verified.")
        counts = {state: sum(a["state"] == state for a in self.attempts)
                  for state in STATES}
        failed = sum(counts[s] for s in ENDED_WITHOUT_RESULT)
        going = sum(counts[s] for s in ("open", "candidate", "in_review"))
        branches = (_plural(len(self.branches), "branch target") if self.branches
                    else "no branch target")
        second = (f"The run tried {_plural(len(self.attempts), 'route')}: "
                  f"{len(verified)} ended verified or accepted, {failed} ended without a "
                  f"result, and {going} {'was' if going == 1 else 'were'} still in progress. "
                  f"The owner made {_plural(len(self.decisions), 'decision')} and the run "
                  f"opened {branches}.")
        lines = [f"# Report on research run {run['id']}", "", first.rstrip(), "", second, ""]
        lines += ["**How to read it.** Every record of the run has an identifier, such as "
                  "attempt-000013, which the report gives beside what it names so that it can "
                  "be found in the export. An attempt is one route, a line of inquiry, tried "
                  "on one instance of the problem; a worker submits a candidate for it, and "
                  "the run's frozen checker checks it. A check gives one of these verdicts:",
                  ""]
        lines += [f"- **{name}**: {meaning}" for name, meaning in VERDICT_MEANINGS]
        lines += ["", "An attempt ends in one of these states, or was still under way:", ""]
        lines += [f"- **{name}**: {meaning}." for name, meaning in STATES.values()]
        return lines + [""]

    def _question(self) -> list[str]:
        run, target, pack = self.run, self.scoring, self.pack
        lines = [QUESTION, "", "This section states what the run set out to establish, and on "
                               "what terms.", ""]
        version = f" (pack version {pack.version})" if pack else ""
        lines += [f"The run worked on version {target['version']} of the target of the pack "
                  f"{run['pack']}{version}. The target, as recorded when the run started:", ""]
        lines += self._record_text(target["statement"], "The target's statement",
                                   "the statement of the run's target")
        claim_format = target.get("claim_format")
        if claim_format:
            lines += ["", "A claim takes this form:", ""]
            lines += self._record_text(claim_format, "The form of a claim",
                                       "the form a claim on the target takes")
        lines.append("")
        if pack is None:
            lines += [self.pack_problem, ""]
        else:
            instances = pack.instances(run["tier"]) if run["tier"] in pack.tiers() else []
            lines += [f"The tier {run['tier']} holds {_plural(len(instances), 'instance')}, each "
                      "a separate case of the problem with its own parameters, which the "
                      "checker is given:", ""]
            for inst in instances:
                params = ", ".join(f"{k} = {json.dumps(v, ensure_ascii=False)}"
                                   for k, v in inst.params.items())
                lines.append(f"- instance {inst.id}: {params or 'no parameters'}")
            score = pack.manifest["score"]
            lines += ["", f"Each instance's result is scored by {score['per_instance']}, and "
                          f"{pack.better} is better. The run's score is the {pack.aggregate} of "
                          "the best verified score on each instance.", ""]
        reviews = run["required_reviews"]
        lines += [("A result needed no review by an independent referee before it could be "
                   "verified." if reviews == 0 else
                   f"A result needed passing reviews from {reviews} independent referees "
                   "before it could be verified."), ""]
        history = run.get("mode_history") or [{"mode": run["mode"]}]
        start = history[0]["mode"]
        mode = f"The run started in the mode {MODE_MEANINGS.get(start, start)}."
        changes = [h["mode"] for h in history[1:]]
        if changes:
            mode += (" The mode later changed to " + _and(changes) + ", as the owner's "
                     "decisions below record.")
        if run.get("mode_locked"):
            mode += (" The mode was locked, because the run belongs to a preregistered "
                     "comparison.")
        lines += [mode, ""]
        budget = run.get("budget")
        if budget:
            parts = ([f"{str(k).replace('_', ' ')}: {_number(v)}" for k, v in budget.items()]
                     if isinstance(budget, dict) else [json.dumps(budget)])
            lines += [f"The owner set a budget ({'; '.join(parts)}). It is information for "
                      "the coordinator and the owner; nothing enforced it.", ""]
        else:
            lines += ["The owner set no budget.", ""]
        copy = pack_copy_name(run["pack"], run["pack_hash"])
        lines += [f"Every check of the run used the copy of the pack recorded when it started, "
                  f"which is in the export at {self._link(copy)}.", ""]
        return lines

    # ---- decisions --------------------------------------------------------
    def _checker_of(self, target_id: str) -> dict[str, Any] | None:
        checkers = self.ledger.query("Checker", target_id=target_id)
        return checkers[-1] if checkers else None

    def _freezing_decision(self, target: dict[str, Any],
                           checker: dict[str, Any]) -> dict[str, Any] | None:
        for decision in self.ledger.query("Decision"):
            if decision["action"] == "freeze_checker" and decision.get("subject") == target["id"]:
                return decision
            if (decision["action"] == "start_run"
                    and decision.get("shipped_checker_adopted") == checker["id"]):
                return decision
        return None

    def _done(self, decision: dict[str, Any], mode_changes: Iterator[str]) -> str:
        action, subject, run = decision["action"], decision.get("subject"), self.run
        if action == "start_run":
            done = (f"run {subject} was started on the pack {run['pack']} at its tier "
                    f"{run['tier']}, in the mode {run['mode_history'][0]['mode']}"
                    if subject == run["id"] and run.get("mode_history")
                    else f"run {subject} was started")
            adopted = decision.get("shipped_checker_adopted")
            if adopted:
                done += (f", and the checker the pack ships was adopted as the target's frozen "
                         f"checker, checker {adopted}")
            return done + "."
        if action == "freeze_checker":
            checker = self._checker_of(subject)
            if checker is None:
                return f"a checker was frozen for target {subject}."
            draft = self._draft(checker.get("draft_id"))
            by = f", written by checker author {draft['author']}," if draft else ""
            return (f"checker draft {checker.get('draft_id')}{by} was frozen as checker "
                    f"{checker['id']} (hash {checker['sha256']}) for "
                    f"{self._target_words(subject)}. From then on, every check of a candidate "
                    "for that target ran this checker.")
        if action == "accept_result":
            try:
                att = self.ledger.get("Attempt", subject)
                return (f"attempt {subject}, on instance {att['instance']}, was accepted as a "
                        "result.")
            except KeyError:
                return f"attempt {subject} was accepted as a result."
        if action == "approve_branch":
            return (f"branch target {subject} was approved, so its verified results could be "
                    "accepted and reported.")
        if action == "set_mode":
            mode = next(mode_changes, None)
            return f"the run's mode was changed to {mode}." if mode else \
                "the run's mode was changed."
        if action == "end_run":
            if run.get("state") == "ended" and subject == run["id"]:
                score = run.get("final_score")
                if score is None:
                    return ("the run was ended. No result on the scoring target was verified, "
                            "so it has no score.")
                return (f"the run was ended. Its score was fixed at {_number(score)}, "
                        f"covering {_covering(run.get('covered'), run.get('instances'))}.")
            return "the run was ended."
        return f"the action {action} was taken on {subject}."

    def _draft(self, draft_id: Any) -> dict[str, Any] | None:
        try:
            return self.ledger.get("CheckerDraft", draft_id)
        except (KeyError, TypeError):
            return None

    def _decisions(self) -> list[str]:
        lines = [DECISIONS, "",
                 "This section gives, in the order they were made, the decisions that were the "
                 "owner's to make. Each is quoted exactly as recorded: the question as it was "
                 "put to the owner, what the owner was shown, the owner's answer in their own "
                 "words, and then what was done as a result.", ""]
        if not self.decisions:
            lines += ["No decision of the owner's is recorded for this run.", ""]
        modes = iter(h["mode"] for h in (self.run.get("mode_history") or [])[1:])
        for number, decision in enumerate(self.decisions, start=1):
            heading = f"{ACTIONS.get(decision['action'], decision['action'])}"
            lines += [f"### {number}. {heading} (decision {decision['id']})", "",
                      "The question put to the owner:", ""]
            lines += self._record_text(decision["question"],
                                       f"The question of decision {decision['id']}",
                                       f"the question of decision {decision['id']}")
            lines += ["", "What the owner was shown:", ""]
            if decision.get("shown"):
                lines += self._record_text(decision["shown"],
                                           f"What was shown for decision {decision['id']}",
                                           f"what the owner was shown for decision "
                                           f"{decision['id']}")
            else:
                lines.append("Nothing beyond the question was recorded as shown.")
            lines += ["", "The owner's answer:", ""]
            lines += self._record_text(decision["answer"],
                                       f"The answer of decision {decision['id']}",
                                       f"the owner's answer in decision {decision['id']}")
            done = self._done(decision, modes)
            lines += ["", f"What was done: {done[0].lower()}{done[1:]}", ""]
        lines += ["### Messages from the owner", "",
                  "This lists what the owner wrote to the coordinator during the run, in the "
                  "order it was received.", ""]
        messages = [m for m in self.ledger.query("Message", run_id=self.run["id"])
                    if m["sender"] == "owner"]
        if not messages:
            lines += ["No message from the owner was recorded during the run.", ""]
        for message in messages:
            lines += [f"Message {message['id']}:", ""]
            lines += self._artifact(message["content_sha256"],
                                    f"message {message['id']}, from the owner", prose=True)
            lines.append("")
        return lines

    # ---- routes -----------------------------------------------------------
    def _routes(self) -> list[str]:
        lines = [ROUTES, "",
                 "This section gives every attempt of the run, in the order it was opened: the "
                 "instance it addressed, its route, the brief its worker was given, each "
                 "revision's claim and who wrote it, the checks, reviews and defects of each "
                 "revision, and how the attempt ended.", ""]
        if not self.attempts:
            lines += ["The run opened no attempts.", ""]
        for att in self.attempts:
            lines += self._attempt(att)
        return lines

    def _brief_message(self, att: dict[str, Any]) -> dict[str, Any] | None:
        for message in self.ledger.query("Message", run_id=self.run["id"], recipient=att["id"]):
            return message
        return None

    def _attempt(self, att: dict[str, Any]) -> list[str]:
        route = f'"{att["route"]}"' if "\n" not in att["route"] else "given below"
        lines = [f"### Attempt {att['id']}: instance {att['instance']}, route {route}", ""]
        if "\n" in att["route"]:
            lines += self._record_text(att["route"], f"Route of attempt {att['id']}",
                                       f"the route of attempt {att['id']}") + [""]
        lines += [f"It worked on {self._target_words(att['target_id'])}.", ""]
        message = self._brief_message(att)
        recorded = f" (recorded as message {message['id']})" if message else ""
        lines += [f"The brief its worker was given{recorded}:", ""]
        lines += self._record_text(att.get("brief", ""), f"Brief of attempt {att['id']}",
                                   f"the brief of attempt {att['id']}")
        lines.append("")
        if att.get("timebox_minutes") is not None:
            ends = (f", ending at {_utc(att['expires_at'])}"
                    if att.get("expires_at") is not None else "")
            minutes = att["timebox_minutes"]
            lines += [f"It had a timebox of {_number(minutes)} "
                      f"minute{'' if minutes == 1 else 's'}{ends}.", ""]
        lines += [f"Its state is {_state(att['state'])}.", ""]
        for revision in range(1, att["revision"] + 1):
            lines += self._revision(att, revision)
        lines += ["#### How it ended", "", *self._ending(att), ""]
        return lines

    def _revision(self, att: dict[str, Any], revision: int) -> list[str]:
        rev = self.ledger.get("Attempt", att["id"], revision)
        author = f"by worker {rev['author']}" if rev.get("author") else \
            "not taken up by a worker"
        lines = [f"#### Revision {revision}, {author}", ""]
        candidate = self._candidate(att["id"], revision)
        if rev.get("claim") or candidate is not None:
            lines += ["The claim:", ""]
            lines += self._record_text(rev.get("claim", ""),
                                       f"Claim of attempt {att['id']}, revision {revision}",
                                       f"the claim of attempt {att['id']}, revision {revision}")
            lines.append("")
        if rev.get("notes"):
            lines += ["The worker's notes:", ""]
            lines += self._record_text(rev["notes"],
                                       f"Notes of attempt {att['id']}, revision {revision}",
                                       f"the notes of attempt {att['id']}, revision {revision}")
            lines.append("")
        if candidate is None:
            lines += ["No candidate was submitted for this revision.", ""]
        else:
            replay = candidate.get("replay_command") or ""
            code = _code(replay)
            given = f", with the command its worker gave for replaying it, {code}" if code else ""
            lines += [f"The candidate, artifact {candidate['sha256']}{given}:", ""]
            lines += self._artifact(candidate["sha256"],
                                    f"the candidate of attempt {att['id']}, revision {revision}")
            lines.append("")
            if replay and code is None:
                lines += ["The command its worker gave for replaying it:", ""]
                lines += self._record_text(replay, f"Replay command of attempt {att['id']}, "
                                                   f"revision {revision}",
                                           f"the replay command of attempt {att['id']}, "
                                           f"revision {revision}")
                lines.append("")
        self_checks = self.ledger.query("Artifact", attempt_id=att["id"],
                                        attempt_revision=revision, kind="self_check_output")
        if self_checks:
            outputs = _and([self._link(artifact_name(a["sha256"])) for a in self_checks])
            times = {1: "once", 2: "twice"}.get(len(self_checks), f"{len(self_checks)} times")
            their = "Its output is" if len(self_checks) == 1 else "Their outputs are"
            lines += [f"Its worker tried its work on the frozen checker {times} before "
                      "submitting. Such a self-check is for the worker's own use and verifies "
                      f"nothing. {their} {outputs}.", ""]
        for check in self.ledger.query("CheckRun", attempt_id=att["id"],
                                       attempt_revision=revision):
            lines += [f"Check {check['id']} of this revision: {self._verdict(check)}. "
                      "Its output:", ""]
            lines += self._artifact(check.get("output_sha256"),
                                    f"the output of check {check['id']}")
            lines.append("")
        lines += self._reviews(att, revision)
        for defect in self.ledger.query("Defect", attempt_id=att["id"],
                                        attempt_revision=revision):
            lines += self._defect(defect)
        return lines

    def _verdict(self, check: dict[str, Any]) -> str:
        words = VERDICT_NAMES.get(check["verdict"], check["verdict"])
        if check.get("timed_out"):
            limit = check.get("timeout_s")
            words = (f"timeout, after {_number(limit)} s, which counts as an error"
                     if limit else "timeout, which counts as an error")
        if check.get("score") is not None:
            words += f", score {_number(check['score'])}"
        return words

    def _reviews(self, att: dict[str, Any], revision: int) -> list[str]:
        lines = []
        reviews = self.ledger.query("Review", attempt_id=att["id"], attempt_revision=revision)
        for review in reviews:
            lines += [f"Review {review['id']} by referee {review['referee_id']}, who was asked to "
                      f"check {self._quoted_inline(review['assigned_check'])}: "
                      f"{review['result']}.", ""]
            if review.get("evidence_artifact"):
                lines += ["The referee's evidence:", ""]
                lines += self._artifact(review["evidence_artifact"],
                                        f"the evidence of review {review['id']}", prose=True)
                lines.append("")
        reviewed = {r.get("slot_id") for r in reviews}
        for slot in att.get("review_slots") or []:
            if slot["revision"] == revision and slot["id"] not in reviewed:
                who = (f"taken by referee {slot['referee']}" if slot.get("referee")
                       else "not taken by any referee")
                lines += [f"A review of {self._quoted_inline(slot['check'])} was asked for and "
                          f"{who}; no review was submitted.", ""]
        return lines

    def _quoted_inline(self, text: str) -> str:
        return f'"{text}"' if "\n" not in text else json.dumps(text, ensure_ascii=False)

    def _defect(self, defect: dict[str, Any], named: bool = True) -> list[str]:
        by = defect["created_by"]
        who = ("the ledger service, when the check found a counterexample"
               if by["role"] == "service" else f"referee {by['id']}")
        reproduced = ("The ledger service reproduced it." if defect.get("reproduced")
                      else "The ledger service did not reproduce it.")
        subject = f"Defect {defect['id']} was" if named else "It was"
        stage = self._quoted_inline(str(defect["stage_caught"]))
        lines = [f"{subject} filed by {who}, at the stage {stage}. {reproduced} Its root cause, "
                 "as filed:", ""]
        lines += self._record_text(defect["root_cause"], f"Root cause of defect {defect['id']}",
                                   f"the root cause of defect {defect['id']}")
        lines += ["", "Its minimal trace:", ""]
        lines += self._artifact(defect["minimal_trace"],
                                f"the minimal trace of defect {defect['id']}")
        lines.append("")
        if defect.get("reproduce_output"):
            lines += ["The output of the reproduction:", ""]
            lines += self._artifact(defect["reproduce_output"],
                                    f"the output of reproducing defect {defect['id']}")
            lines.append("")
        return lines

    def _ending(self, att: dict[str, Any]) -> list[str]:
        state = att["state"]
        moves = [t for t in self._transitions(att["id"]) if t["to"] == state]
        evidence = dict(moves[-1]["evidence"]) if moves else {}
        if state in ("verified", "accepted"):
            check = self._accepted_check(att)
            lines = [(f"Check {check['id']} accepted revision {check['attempt_revision']}"
                      + (f" with score {_number(check['score'])}"
                         if check.get("score") is not None else "")
                      + ", and every rule for verification held, so the attempt was verified.")
                     if check else "It was verified."]
            if state == "accepted":
                decision = next((d for d in self.decisions if d["action"] == "accept_result"
                                 and d.get("subject") == att["id"]), None)
                lines.append(f"The owner accepted it as a result in decision {decision['id']}."
                             if decision else "The owner accepted it as a result.")
            stands = [d for d in self.ledger.query("Defect", attempt_id=att["id"],
                                                   attempt_revision=att["revision"])
                      if d.get("reproduced")]
            if stands:
                lines.append("A reproduced defect stands against it: "
                             + _and([f"defect {d['id']}" for d in stands]) + ".")
            return [" ".join(lines)]
        if state == "closed":
            lines = ["Its route was given up."]
            blocker = evidence.pop("blocker", None)
            artifact = evidence.pop("blocker_artifact", None)
            if blocker:
                lines += ["What blocked it, as stated:", "",
                          *self._record_text(blocker, f"Blocker of attempt {att['id']}",
                                             f"the blocker of attempt {att['id']}")]
            if artifact:
                data, _ = self._bytes(artifact)
                if blocker and data == str(blocker).encode("utf-8"):
                    lines += ["", "The blocker is kept in the file "
                                  f"{self._link(artifact_name(artifact))}."]
                else:
                    lines += ["", f"The evidence of the blocker, artifact {artifact}:", "",
                              *self._artifact(artifact, f"the blocker of attempt {att['id']}")]
            return lines + self._more_evidence(evidence)
        if state == "known":
            source = evidence.pop("source_ref", None)
            lines = ["Its result turned out to be known already. The source of the prior "
                     "result, as recorded:", ""]
            lines += self._record_text(source or "", f"Prior art of attempt {att['id']}",
                                       f"the prior-art reference of attempt {att['id']}")
            return lines + self._more_evidence(evidence)
        if state == "refuted":
            defects = [d for d in self.ledger.query("Defect", attempt_id=att["id"],
                                                    attempt_revision=att["revision"])
                       if d.get("reproduced")]
            named = _and([f"defect {d['id']}" for d in defects]) or "a reproduced defect"
            lines = [f"It was refuted by {named}, which the ledger service reproduced against "
                     f"revision {att['revision']}. Its root cause, as filed:"]
            for defect in defects:
                lines += ["", *self._record_text(defect["root_cause"],
                                                 f"Root cause of defect {defect['id']}",
                                                 f"the root cause of defect {defect['id']}")]
            return lines + self._more_evidence(evidence)
        if state == "expired":
            when = (f" at {_utc(att['expires_at'])}" if att.get("expires_at") is not None
                    else "")
            minutes = att.get("timebox_minutes")
            box = f"{_number(minutes)}-minute " if minutes is not None else ""
            return [f"Its {box}timebox ran out{when} before it produced a candidate, and the "
                    "ledger service expired it."]
        checks = self.ledger.query("CheckRun", attempt_id=att["id"])
        if state == "open" and checks:
            last = checks[-1]
            return [f"It had not ended. Its last check, check {last['id']} of revision "
                    f"{last['attempt_revision']}, gave the verdict {self._verdict(last)}, "
                    "which sent it "
                    "back to open; no later revision had been checked when the export was "
                    "taken."]
        return [f"It had not ended. Its state was {_state(state)}."]

    def _more_evidence(self, evidence: dict[str, Any]) -> list[str]:
        if not evidence:
            return []
        return ["", "Further evidence recorded with it:", "",
                *_fenced(json.dumps(evidence, indent=2, sort_keys=True, ensure_ascii=False))]

    # ---- verified ---------------------------------------------------------
    def _checker_lines(self, target: dict[str, Any]) -> list[str]:
        checker = self._checker_of(target["id"])
        if checker is None or not target.get("checker_hash"):
            return ["No checker was frozen for it, so no claim on it could be verified."]
        drafts = [d for d in self.ledger.query("CheckerDraft", target_id=target["id"])]
        written = _and([f"draft {d['id']} by checker author {d['author']}" for d in drafts])
        frozen = self._freezing_decision(target, checker)
        if frozen is None:
            by = "No decision of the owner's that froze it is recorded."
        else:
            where = ("" if frozen["run_id"] == self.run["id"]
                     else f", made during run {frozen['run_id']}")
            by = f"The owner froze it in decision {frozen['id']}{where}, answering:"
        lines = [f"Its checker is checker {checker['id']}, with hash {checker['sha256']} (the "
                 f"file {self._link(artifact_name(checker['sha256']))}). Its drafts were "
                 f"{written or 'not recorded'}; the frozen one is draft "
                 f"{checker.get('draft_id')}. {by}"]
        if frozen is not None:
            lines += ["", *self._record_text(frozen["answer"],
                                             f"The answer of decision {frozen['id']}",
                                             f"the owner's answer in decision {frozen['id']}")]
        return lines

    def _verified(self) -> list[str]:
        lines = [VERIFIED, "",
                 "This section lists the results the run verified: for each, a check by the "
                 "frozen checker accepted the exact revision, and every review the run required "
                 "passed. Only these results count.", ""]
        verified = self._verified_attempts()
        if not verified:
            lines += ["No result was verified in this run. No check accepted a revision that "
                      "also met every other rule for verification, so the run has no score."
                      + (" Its routes and what stopped them are given under Routes tried and "
                         "What did not work." if self.attempts else ""), ""]
            return lines
        lines += ["| Instance | Attempt | Revision | Score | Target | Check | Accepted by the "
                  "owner |", "| --- | --- | --- | --- | --- | --- | --- |"]
        for att in verified:
            check = self._accepted_check(att)
            decision = next((d for d in self.decisions if d["action"] == "accept_result"
                             and d.get("subject") == att["id"]), None)
            accepted = (f"yes, decision {decision['id']}" if decision
                        else "yes" if att["state"] == "accepted" else "no")
            score = _number(check["score"]) if check and check.get("score") is not None else "none"
            target = ("scoring target" if att["target_id"] == self.scoring["id"]
                      else f"branch target {att['target_id']}")
            lines.append(f"| {_cell(att['instance'])} | {att['id']} | {att['revision']} | "
                         f"{score} | {target} | {check['id'] if check else 'none'} | "
                         f"{accepted} |")
        lines.append("")
        lines += [self._score_sentence(), ""]
        for att in verified:
            lines += self._verified_detail(att)
        return lines

    def _score_sentence(self) -> str:
        best, score, coverage = self._best()
        if best is None:
            return ("The run's score cannot be given, because the pack copy is not in the "
                    "export.")
        if score is None:
            return ("No result on the scoring target was verified, so the run has no score. "
                    "Results on branch targets are reported beside the score, never in it.")
        holders = _and([f"attempt {held['attempt_id']} on instance {instance} "
                        f"({_number(held['score'])})" for instance, held in best.items()])
        how = (f"the {self.pack.aggregate} of the best verified score on each instance, where "
               f"{self.pack.better} is better" if self.pack else "the pack's aggregate of the "
               "best verified score on each instance")
        fixed = ("It was fixed when the owner ended the run." if self.run.get("state") == "ended"
                 else "The run had not ended, so this is its score so far.")
        return (f"The run's score is {_number(score)}: {how}, from {holders}. It covers "
                f"{_covering(coverage['covered'], coverage['instances'])} {self.run['tier']}. "
                f"{fixed} Results on branch targets are reported beside the score, never in "
                "it.")

    def _verified_detail(self, att: dict[str, Any]) -> list[str]:
        check = self._accepted_check(att)
        lines = [f"### Attempt {att['id']} on instance {att['instance']}", ""]
        rev = self.ledger.get("Attempt", att["id"], att["revision"])
        scored = (f", scored {_number(check['score'])}" if check and check.get("score")
                  is not None else "")
        lines += [f"Revision {att['revision']} of attempt {att['id']}, by worker "
                  f"{rev.get('author')}, on {self._target_words(att['target_id'])}{scored} in "
                  f"check {check['id'] if check else 'none'}. Its claim and candidate are "
                  "given under Routes tried.", ""]
        target = self.ledger.get("Target", att["target_id"])
        lines += [*self._checker_lines(target), ""]
        reviews = [r for r in self.ledger.query("Review", attempt_id=att["id"],
                                                attempt_revision=att["revision"])]
        if reviews:
            results = _and([f"referee {r['referee_id']} for "
                            f"{self._quoted_inline(r['assigned_check'])}: {r['result']}"
                            for r in reviews])
            lines += [f"It was reviewed by independent referees: {results}.", ""]
        else:
            lines += ["No referee reviewed it; the run required no review.", ""]
        return lines

    # ---- failures ---------------------------------------------------------
    def _failed(self) -> list[str]:
        lines = [FAILED, "",
                 "This section gathers what did not work, with the evidence recorded for it: "
                 "the routes that ended without a result, the checks that did not pass, the "
                 "defects found in candidates, and the reviews that failed. A failure on "
                 "record tells the next person what was tried and why it did not hold.", ""]
        ended = [a for a in self.attempts if a["state"] in ENDED_WITHOUT_RESULT]
        checks = [c for a in self.attempts for c in self.ledger.query("CheckRun",
                                                                      attempt_id=a["id"])
                  if c["verdict"] != "accepted"]
        defects = [d for a in self.attempts for d in self.ledger.query("Defect",
                                                                       attempt_id=a["id"])]
        reviews = [r for a in self.attempts for r in self.ledger.query("Review",
                                                                       attempt_id=a["id"])
                   if r["result"] != "pass"]
        if not (ended or checks or defects or reviews):
            return lines + ["Nothing is recorded as having failed: no route ended without a "
                            "result, every check passed, and no defect or failing review was "
                            "filed.", ""]
        if ended:
            lines += ["### Routes that ended without a result", ""]
            for att in ended:
                lines += [f"#### Attempt {att['id']}: instance {att['instance']}, "
                          f"{att['state']}", "",
                          f"Its route was {self._quoted_inline(att['route'])}, on "
                          f"{self._target_words(att['target_id'])}.", "", *self._ending(att), ""]
        if checks:
            lines += ["### Checks that did not pass", ""]
            for check in checks:
                att = self.ledger.get("Attempt", check["attempt_id"])
                lines += [f"#### Check {check['id']}: {self._verdict(check)}", "",
                          f"It checked revision {check['attempt_revision']} of attempt "
                          f"{att['id']} (instance {att['instance']}), and sent the attempt "
                          f"back to open. The attempt's state is now "
                          f"{STATES.get(att['state'], (att['state'],))[0]}. The check's "
                          "output:", ""]
                lines += self._artifact(check.get("output_sha256"),
                                        f"the output of check {check['id']}")
                lines.append("")
        if defects:
            lines += ["### Defects found", ""]
            for defect in defects:
                lines += [f"#### Defect {defect['id']}, against revision "
                          f"{defect['attempt_revision']} of attempt {defect['attempt_id']}", ""]
                lines += self._defect(defect, named=False)
        if reviews:
            lines += ["### Reviews that failed", ""]
            for review in reviews:
                lines += [f"#### Review {review['id']}, of revision {review['attempt_revision']} "
                          f"of attempt {review['attempt_id']}", "",
                          f"Referee {review['referee_id']} was asked to check "
                          f"{self._quoted_inline(review['assigned_check'])}, and found that it "
                          "does not hold.", ""]
                if review.get("evidence_artifact"):
                    lines += ["The referee's evidence:", ""]
                    lines += self._artifact(review["evidence_artifact"],
                                            f"the evidence of review {review['id']}", prose=True)
                    lines.append("")
        return lines

    # ---- branch targets ---------------------------------------------------
    def _branch_targets(self) -> list[str]:
        lines = [BRANCHES, "",
                 "This section lists the questions the run opened beside its scoring target, "
                 "why it opened them, and what came of them. A branch target's results are "
                 "reported here and beside the run's score, never in it.", ""]
        if not self.branches:
            return lines + ["The run opened no branch targets.", ""]
        for target in self.branches:
            relation = RELATIONS.get(target.get("relation"), "related to")
            lines += [f"### Branch target {target['id']}", "", "Its question:", ""]
            lines += self._record_text(target["statement"],
                                       f"Statement of branch target {target['id']}",
                                       f"the statement of branch target {target['id']}")
            lines += ["", f"It is {relation} the scoring target. The reason recorded for "
                          "opening it:", ""]
            lines += self._record_text(target.get("reason", ""),
                                       f"Reason for branch target {target['id']}",
                                       f"the reason for branch target {target['id']}")
            lines += ["", "A claim on it takes this form:", ""]
            lines += self._record_text(target.get("claim_format", ""),
                                       f"Claim form of branch target {target['id']}",
                                       f"the form of a claim on branch target {target['id']}")
            definition = f"branches/{target.get('definition_hash')}"
            lines += ["", f"Its definition, with its specification, its checker's command and "
                          f"exit codes, and its fixtures, is in the export at "
                          f"{self._link(definition)}.", ""]
            lines += [*self._checker_lines(target), ""]
            approval = next((d for d in self.decisions if d["action"] == "approve_branch"
                             and d.get("subject") == target["id"]), None)
            if approval:
                lines += [f"The owner approved it in decision {approval['id']}, so its verified "
                          "results could be accepted.", ""]
            elif target.get("approved_by"):
                lines += ["The owner approved it.", ""]
            else:
                lines += ["The owner had not approved it, so none of its results could be "
                          "accepted.", ""]
            attempts = [a for a in self.attempts if a["target_id"] == target["id"]]
            if not attempts:
                lines += ["No attempt worked on it.", ""]
                continue
            lines += ["The attempts on it:", ""]
            for att in attempts:
                check = (self._accepted_check(att) if att["state"] in ("verified", "accepted")
                         else None)
                score = (f", score {_number(check['score'])}"
                         if check and check.get("score") is not None else "")
                lines.append(f"- attempt {att['id']}, instance {att['instance']}: "
                             f"{att['state']}{score}")
            lines.append("")
        return lines

    # ---- usage ------------------------------------------------------------
    def _usage(self) -> list[str]:
        lines = [USAGE, "",
                 "This section shows the tokens and the time the run's agents used, by role, as "
                 "read from their transcripts. An agent's time is the span between the first "
                 "and the last of its recorded messages.", ""]
        records = self.ledger.query("Usage", run_id=self.run["id"])
        if not records:
            return lines + ["No usage was recorded for this run.", ""]
        tokens: dict[str, dict[str, int]] = {}
        wall: dict[str, float] = {}
        for usage in records:
            by_type = tokens.setdefault(usage["role"], {})
            for kind, count in usage["tokens"].items():
                by_type[kind] = by_type.get(kind, 0) + count
            wall[usage["role"]] = wall.get(usage["role"], 0.0) + usage.get("wall_clock_s", 0.0)
        known = [kind for kind, _ in TOKEN_COLUMNS]
        extra = sorted({kind for by_type in tokens.values() for kind in by_type} - set(known))
        columns = [*TOKEN_COLUMNS, *((kind, f"{kind.replace('_', ' ').capitalize()} tokens")
                                    for kind in extra)]
        roles = [r for r in ROLE_ORDER if r in tokens] + sorted(set(tokens) - set(ROLE_ORDER))
        lines += ["| Role | " + " | ".join(name for _, name in columns) + " | Wall-clock time |",
                  "| --- |" + " --- |" * (len(columns) + 1)]
        for role in roles:
            counts = " | ".join(f"{tokens[role].get(kind, 0):,}" for kind, _ in columns)
            lines.append(f"| {_cell(ROLE_NAMES.get(role, role))} | {counts} | "
                         f"{_duration(wall[role])} |")
        totals = " | ".join(f"{sum(t.get(kind, 0) for t in tokens.values()):,}"
                            for kind, _ in columns)
        lines.append(f"| all roles | {totals} | {_duration(sum(wall.values()))} |")
        return lines + [""]

    # ---- reproducing ------------------------------------------------------
    def _reproduce(self) -> list[str]:
        location = self.prefix.rstrip("/")
        where = (f" The export directory of this report is {self._link(location + '/')}."
                 if location else "")
        lines = [REPRODUCE, "",
                 "This section says how to run the run's checks again from the export alone, "
                 "with no ledger, no plugin and no Claude: only the arf package and the "
                 "programs the checkers' commands run.", "",
                 "To run every check the run recorded again:", "",
                 *_fenced("arf-replay <export directory>"), "",
                 "It reports each check as reproduced (it gave the recorded verdict and score "
                 "again), different (it ran and gave another verdict or score), or could not be "
                 f"run (with the reason, such as a missing program or file).{where}", ""]
        checks = [c for a in self.attempts for c in self.ledger.query("CheckRun",
                                                                      attempt_id=a["id"])]
        held = [c for c in checks if c.get("heldout_hash")]
        if held:
            digests = _and(sorted({c["heldout_hash"] for c in held}))
            lines += ["Some checks read the pack's held-out data, which an export does not "
                      "carry. Whoever holds that data names its directory with "
                      "`arf-replay <export directory> --heldout <directory>`, and replay uses "
                      f"it only if its tree hash is {digests}.", ""]
        verified = self._verified_attempts()
        if not verified:
            return lines + ["No result was verified, so there is no check of a result to run "
                            "by hand; arf-replay still runs every check the run recorded.", ""]
        lines += ["To run the check of a verified result by hand, run its command below from "
                  "inside the export directory. The commands name the files as they sit in "
                  "the export: the candidate and the checker under artifacts/, the pack copy "
                  "under packs/. arf-replay runs the same command in a fresh temporary "
                  "directory, on copies of these files.", ""]
        for att in verified:
            check = self._accepted_check(att)
            if check is None:
                continue
            lines += [f"### The check of attempt {att['id']}, revision "
                      f"{check['attempt_revision']} (check {check['id']})", ""]
            lines += self._by_hand(check)
        return lines

    def _by_hand(self, check: dict[str, Any]) -> list[str]:
        if any(field not in check for field in REPLAYABLE):
            return [EARLIER_VERSION[0].upper() + EARLIER_VERSION[1:] + ".", ""]
        checker = artifact_name(check["checker_hash"])
        reads_heldout = "heldout" in placeholders(check["command_template"])
        argv = check_command(check, artifact_name(check["candidate_sha256"]), checker,
                             pack_copy_name(check["pack"], check["pack_hash"]),
                             "HELDOUT_DIR" if reads_heldout else None)
        lines = [*_fenced(shlex.join(argv)), ""]
        if reads_heldout:
            lines += ["Replace HELDOUT_DIR with the directory that holds the pack's held-out "
                      "data.", ""]
        if "{checker}" in check["command_template"][0]:
            lines += [f"The command runs the checker file itself, so make it executable first: "
                      f"`chmod +x {checker}`.", ""]
        codes = check.get("exit_codes") or {}
        mapping = ", ".join(f"{code} {VERDICT_NAMES.get(verdict, verdict)}"
                            for code, verdict in sorted(codes.items(),
                                                        key=lambda kv: (len(kv[0]), kv[0])))
        score = (f", and it printed the score {_number(check['score'])} in the field "
                 f'"{check["score_field"]}" of its JSON result'
                 if check.get("score") is not None and check.get("score_field") else "")
        branch = (f" This check's command and verdicts come from the branch definition in "
                  f"{self._link('branches/' + str(check['definition_hash']))}."
                  if check.get("definition_hash") else "")
        lines += [f"When it was recorded, the check exited with code {check['exit_code']}, "
                  f"which the checker's verdict map reads as "
                  f"{VERDICT_NAMES.get(check['verdict'], check['verdict'])}{score}. The map "
                  f"reads exit codes as {mapping}; any other code, or output that is not one "
                  f"JSON object, is an error. The check was given "
                  f"{_number(check.get('timeout_s'))} s to finish."
                  f"{branch}", ""]
        return lines


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arf-report",
        description="Write the report of a research run from its export alone: what was "
                    "asked, what the owner decided, what was tried, what was verified, what "
                    "did not work, and how to check it all again. The Markdown is printed to "
                    "standard output, or written to FILE. Exit status: 0 when the report was "
                    "written, 2 when the directory is not an export, its event log does not "
                    "verify, or the run cannot be chosen.")
    parser.add_argument("export", metavar="DIR", help="the export directory")
    parser.add_argument("--run", metavar="RUN",
                        help="the run to report on (the one the export names, by default)")
    parser.add_argument("-o", "--output", metavar="FILE", type=Path,
                        help="write the report to FILE, keeping an Account section already in "
                             "it, instead of printing it")
    args = parser.parse_args(argv)
    try:
        if args.output is not None:
            write(Path(args.export), args.output, args.run)
        else:
            text = render(Path(args.export), args.run)
            sys.stdout.flush()
            sys.stdout.buffer.write(text.encode("utf-8"))
            sys.stdout.buffer.flush()
    except ChainError as exc:
        print(f"arf-report: the event log in {args.export} has been altered, so no report was "
              f"written: {exc}", file=sys.stderr)
        return 2
    except ExportRefused as exc:
        print(f"arf-report: {exc}; no report was written", file=sys.stderr)
        return 2
    except ReportError as exc:
        print(f"arf-report: {exc}", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
