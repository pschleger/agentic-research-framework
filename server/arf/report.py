"""`arf-report`: the report of a run, written from its export alone.

The report is a compact digest of the run's record for agents: the
coordinator in a later session, or a reviewer's agent. It gives every fact
of the run once, in headed sections of key-value lines, lists and tables,
and cites each record by its ID and each artifact by its SHA-256, so that
anything can be looked up in the export. A person who wants an explanation
asks the coordinator, who works from the report.

Text a participant wrote that a record holds, such as a question, an
answer, a brief, a claim, notes, a root cause or a blocker, is quoted in
full as a JSON string. An artifact is named by its hash; where it is first
named, its text of up to 1,000 characters is quoted (as inline code when it
is one line, in a fenced block otherwise), and longer or binary content is
given by its size and a link to its file under `artifacts/`. Times are the
ones the events recorded; the report carries no time of its own, so two
renders of one export are identical. It is built only from an export (see
`LedgerService.export`), loaded and verified as `arf-replay` loads it
(`arf.replay.load_export`).

`write` puts a report in a file. An `## Account` section in the file it
replaces, which the coordinator writes after the run section, is kept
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

from . import DISTRIBUTION, figures, units
from .ledger import ChainError, guards
from .pack import PackError, aggregate, load_pack, placeholders
from .replay import (HASH, Export, ExportRefused, artifact_name, check_command, load_export,
                     pack_copy_name, target_label)

# An artifact longer than this is given by its size and its file, not quoted.
INLINE_CHARS = 1000

RUN = "## Run"
ACCOUNT = "## Account"
DECISIONS = "## Decisions"
MESSAGES = "## Owner messages"
CHECKERS = "## Checkers"
ATTEMPTS = "## Attempts"
UNITS = "## Units"
VERIFIED = "## Verified"
BRANCHES = "## Branch targets"
USAGE = "## Usage"
REPRODUCE = "## Reproduce"
GENERATED = (RUN, DECISIONS, MESSAGES, CHECKERS, ATTEMPTS, UNITS, VERIFIED, BRANCHES, USAGE,
             REPRODUCE)

VERDICTS = {"rejected_with_counterexample": "rejected with a counterexample"}
STATES = {"in_review": "in review"}
MODES = {"hands_on": "hands-on"}
ACTIONS = {"start_run": "start run", "freeze_checker": "freeze checker",
           "accept_result": "accept result", "approve_branch": "approve branch",
           "set_mode": "set mode", "end_run": "end run"}
RELATIONS = {"special_case": "special case", "weaker_claim": "weaker claim",
             "generalization": "generalisation", "related_question": "related question"}
ROLES = {"checker_author": "checker author", "human_owner": "owner"}
ROLE_ORDER = ("coordinator", "worker", "referee", "checker_author")
TOKEN_COLUMNS = ("input", "cache_read", "cache_creation", "output")

TIME_FORMAT = "%Y-%m-%dT%H:%M:%SZ"


class ReportError(Exception):
    """The export does not hold the run named to report on."""


def render(export_dir: Path, run_id: str | None = None, links_from: Path | None = None) -> str:
    """The report of run `run_id` (the run `export.json` names when None) as
    Markdown, built only from the export in `export_dir`. Links to the
    export's files are relative to `links_from`, the directory the report is
    read from (the export directory when None). Raise NotAnExport,
    ChainError or ExportRefused as `arf.replay.load_export` does, and
    ReportError when the export does not hold run `run_id`."""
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
    replaces is kept, after the run section."""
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
    return loaded.run


# ---- the Account section ---------------------------------------------------
def _lines_outside_fences(lines: list[str]) -> Iterator[tuple[int, str]]:
    """The numbered lines of Markdown that lie outside fenced code blocks."""
    fence = None
    for number, line in enumerate(lines):
        opening = re.match(r"(`{3,}|~{3,})", line)
        if fence is None and opening:
            fence = opening.group(1)
        elif fence is not None:
            closing = line.rstrip()
            if closing == fence[0] * len(closing) and len(closing) >= len(fence):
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
    """The report `text` with `account` placed after its run section."""
    lines = text.split("\n")
    for number, line in _lines_outside_fences(lines):
        if line == DECISIONS:
            return "\n".join(lines[:number] + account.split("\n") + lines[number:])
    return text.rstrip("\n") + "\n\n" + account


# ---- formatting ------------------------------------------------------------
def _name(names: dict[str, str], key: Any) -> str:
    """The readable name of a verdict, state, mode, action or role."""
    return names.get(key, str(key).replace("_", " "))


def _q(text: Any) -> str:
    """Text a record holds, quoted exactly, as a JSON string."""
    return json.dumps(text, ensure_ascii=False, sort_keys=True)


def _number(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    return str(value)


def _utc(seconds: float) -> str:
    return datetime.fromtimestamp(seconds, timezone.utc).strftime(TIME_FORMAT)


def _duration(seconds: float) -> str:
    seconds = round(seconds)
    if seconds < 60:
        return f"{seconds} s"
    minutes, seconds = divmod(seconds, 60)
    if minutes < 60:
        return f"{minutes} min {seconds} s"
    hours, minutes = divmod(minutes, 60)
    return f"{hours} h {minutes} min"


def _seconds(value: float) -> str:
    """A check's running time."""
    if value < 1:
        return f"{value:.3f} s"
    if value < 60:
        return f"{value:.1f} s"
    return _duration(value)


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


def _code(text: str) -> str | None:
    """`text` as inline code, when it is one line (a final newline aside)."""
    line = text[:-1] if text.endswith("\n") else text
    if "\n" in line or not line.strip():
        return None
    longest = max((len(run) for run in re.findall(r"`+", line)), default=0)
    tick = "`" * (longest + 1)
    pad = " " if line.startswith("`") or line.endswith("`") else ""
    return f"{tick}{pad}{line}{pad}{tick}"


def _cell(value: Any) -> str:
    return str(value).replace("|", "\\|")


def _who(actor: dict[str, Any]) -> str:
    """Who took a step: a role, with the agent's ID for an agent."""
    role = actor.get("role")
    if role in ("worker", "referee", "checker_author"):
        return f"{_name(ROLES, role)} {actor.get('id')}"
    return _name(ROLES, role)


class _Report:
    def __init__(self, loaded: Export, run: dict[str, Any], prefix: str) -> None:
        self.dir = loaded.directory
        self.index = loaded.index
        self.ledger = loaded.ledger
        self.events = self.ledger.export()
        self.run = run
        self.ended = run["state"] == "ended"
        self.prefix = prefix
        # The artifacts named so far: each is quoted where it is first named.
        self.named: set[str] = set()
        # When each record was created, from the event that created it.
        self.created_at: dict[str, str] = {}
        for event in self.events:
            if event["op"] == "create":
                self.created_at[event["id"]] = event["at"]
            elif event["op"] == "freeze_checker":
                self.created_at[event["checker_id"]] = event["at"]
        self.ended_at = next((e["at"] for e in self.events
                              if e["op"] == "update" and e["kind"] == "Run"
                              and e["id"] == run["id"]
                              and e.get("data", {}).get("state") == "ended"), None)
        self.scoring = self.ledger.get("Target", run["scoring_target_id"])
        self.branches = [t for t in self.ledger.query("Target", run_id=run["id"])
                         if t["role"] == "branch"]
        self.attempts = self.ledger.query("Attempt", run_id=run["id"])
        self.decisions = [d for d in self.ledger.query("Decision") if d["run_id"] == run["id"]]
        self.owner_messages = [m for m in self.ledger.query("Message", run_id=run["id"])
                               if m["sender"] == "owner"]
        self.pack, self.pack_problem = self._pack()
        self.units = self.ledger.query("Unit", run_id=run["id"])

    # ---- reading the export ---------------------------------------------
    def _pack(self) -> tuple[Any, str | None]:
        name = pack_copy_name(self.run["pack"], self.run["pack_hash"])
        try:
            return load_pack(self.dir / name), None
        except PackError as exc:
            return None, "; ".join(exc.problems)

    def _link(self, name: str) -> str:
        return f"[{name}]({self.prefix}{name})"

    def _art(self, sha: Any) -> tuple[str, list[str]]:
        """An artifact named by its hash, with its text where it is first
        named: the words for the line it is named on, and the lines of a
        block that follows it."""
        if not (isinstance(sha, str) and HASH.fullmatch(sha)):
            return "(no valid hash recorded)", []
        if sha in self.named:
            return sha, []
        self.named.add(sha)
        name = artifact_name(sha)
        try:
            data = (self.dir / name).read_bytes()
        except OSError:
            return f"{sha} (not in the export)", []
        if hashlib.sha256(data).hexdigest() != sha:
            return f"{sha} (its file in the export does not match the hash)", []
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            return f"{self._link(name)} ({len(data):,} bytes, not text)", []
        if len(text) > INLINE_CHARS:
            return f"{self._link(name)} ({len(text):,} chars)", []
        if text == "":
            return f"{sha} (empty)", []
        code = _code(text)
        return (f"{sha} {code}", []) if code else (sha, _fenced(text))

    def _with_arts(self, head: str, named: list[tuple[str, Any]],
                   first: str = "; ") -> list[str]:
        """`head` and the artifacts `named` as (label, hash): on one line when
        each is quoted inline, else one sub-item each, with its block."""
        parts = [(label, *self._art(sha)) for label, sha in named]
        if not any(block for _, _, block in parts):
            return [head + "".join(f"{first if n == 0 else '; '}{label} {words}"
                                   for n, (label, words, _) in enumerate(parts))]
        lines = [head]
        for label, words, block in parts:
            lines += [f"  - {label}: {words}", *block]
        return lines

    def _transitions(self, attempt_id: str) -> list[dict[str, Any]]:
        return [e for e in self.events if e["op"] == "transition" and e["id"] == attempt_id]

    def _accepted_check(self, att: dict[str, Any]) -> dict[str, Any] | None:
        """The accepted check of an attempt's current revision and candidate."""
        checks = [c for c in self.ledger.query("CheckRun", attempt_id=att["id"])
                  if c["verdict"] == "accepted" and guards.bound_to_current(self.ledger, att, c)]
        return checks[-1] if checks else None

    def _target_words(self, target_id: str) -> str:
        if target_id == self.scoring["id"]:
            return "scoring target"
        try:
            return target_label(self.ledger.get("Target", target_id))
        except KeyError:
            return target_id

    def _decision_on(self, action: str, subject: str) -> dict[str, Any] | None:
        return next((d for d in self.decisions
                     if d["action"] == action and d.get("subject") == subject), None)

    def _standing_decision(self) -> dict[str, Any] | None:
        """The owner's decision that started the run with its standing
        acceptance."""
        return next((d for d in self.decisions if d["action"] == "start_run"
                     and d.get("standing_acceptance") is True), None)

    def _standing_acceptance(self, att: dict[str, Any]) -> str | None:
        """The ID of the standing decision an attempt was accepted under, as
        its acceptance names it; None for an attempt not accepted so."""
        for move in self._transitions(att["id"]):
            if move["to"] == "accepted" and "standing_decision" in (move.get("evidence") or {}):
                return str(move["evidence"]["standing_decision"])
        return None

    def _checker_of(self, target_id: str) -> dict[str, Any] | None:
        checkers = self.ledger.query("Checker", target_id=target_id)
        return checkers[-1] if checkers else None

    def _defect_attempt(self, defect_id: str) -> str | None:
        try:
            return self.ledger.get("Defect", defect_id)["attempt_id"]
        except KeyError:
            return None

    # ---- the document -----------------------------------------------------
    def text(self) -> str:
        body = [*self._run_section(), *self._decisions(), *self._messages(), *self._checkers(),
                *self._attempts(), *self._units(), *self._verified(), *self._branch_targets(),
                *self._usage(), *self._reproduce()]
        return "\n".join(body).rstrip("\n") + "\n"

    def _run_section(self) -> list[str]:
        run, target, pack = self.run, self.scoring, self.pack
        copy = pack_copy_name(run["pack"], run["pack_hash"])
        version = f" {pack.version}" if pack else ""
        lines = [f"# Run {run['id']}", "", RUN, "",
                 f"- pack: {run['pack']}{version}, copy {self._link(copy)}"]
        if pack is None:
            lines.append(f"- pack copy unreadable: {self.pack_problem}")
        lines.append(f"- tier: {run['tier']}")
        if pack is not None and run["tier"] in pack.tiers():
            instances = ["".join([inst.id, *(f" {k}={json.dumps(v, ensure_ascii=False)}"
                                             for k, v in inst.params.items())])
                         for inst in units.instances(self.ledger, pack, run)]
            lines.append(f"- instances: {'; '.join(instances)}")
        lines += [f"- target: {target['id']}, version {target['version']}, scoring",
                  f"- statement: {_q(target['statement'])}"]
        if target.get("claim_format"):
            lines.append(f"- claim format: {_q(target['claim_format'])}")
        if pack is not None:
            score = pack.manifest["score"]
            lines.append(f"- score: per instance {_q(score['per_instance'])}, {pack.better} is "
                         f"better; run score: {pack.aggregate} of the best verified score per "
                         "instance")
        lines.append(f"- reviews required: {run['required_reviews']}")
        history = run["mode_history"]
        changes = iter(d["id"] for d in self.decisions if d["action"] == "set_mode")
        modes = [_name(MODES, history[0]["mode"])]
        for change in history[1:]:
            decision = next(changes, None)
            modes.append(_name(MODES, change["mode"]) + (f" ({decision})" if decision else ""))
        lines.append(f"- mode: {', then '.join(modes)}"
                     + ("; locked" if run["mode_locked"] else ""))
        budget = run["budget"]
        if isinstance(budget, dict):
            budget = "; ".join(f"{str(k).replace('_', ' ')} {_number(v)}"
                               for k, v in budget.items())
        else:
            budget = _q(budget) if budget else ""
        lines.append(f"- budget: {budget or 'none'}")
        if run.get("standing_acceptance"):
            standing = self._standing_decision()
            lines.append("- standing acceptance: yes"
                         + (f" ({standing['id']})" if standing else ", no decision recorded"))
        started = self._decision_on("start_run", run["id"])
        lines.append(f"- started: {self.created_at[run['id']]}"
                     + (f" ({started['id']})" if started else ""))
        if self.ended:
            ended = self._decision_on("end_run", run["id"])
            lines.append(f"- ended: {self.ended_at}" + (f" ({ended['id']})" if ended else ""))
        else:
            lines.append("- ended: open at export")
        if run.get("stopped") is not None:
            lines.append(f"- stopped: {_q(run['stopped'])}")
        if self.index.get("exported_at"):
            lines.append(f"- exported: {self.index['exported_at']}")
        return lines + [""]

    def _decisions(self) -> list[str]:
        lines = [DECISIONS, ""]
        if not self.decisions:
            lines += ["none", ""]
        for decision in self.decisions:
            lines += [f"### {decision['id']}", f"- question: {_q(decision['question'])}"]
            if decision.get("shown"):
                lines.append(f"- shown: {_q(decision['shown'])}")
            if "options" in decision:
                lines.append(f"- options: {_q(decision['options'])}")
            lines += [f"- answer: {_q(decision['answer'])}",
                      f"- action: {_name(ACTIONS, decision['action'])} "
                      f"({decision.get('subject')})",
                      f"- at: {self.created_at[decision['id']]}", ""]
        return lines

    def _messages(self) -> list[str]:
        lines = [MESSAGES, ""]
        if not self.owner_messages:
            lines.append("none")
        for message in self.owner_messages:
            words, block = self._art(message["content_sha256"])
            lines += [f"- {message['id']} {self.created_at[message['id']]}: {words}", *block]
        return lines + [""]

    # ---- checkers ---------------------------------------------------------
    def _freezing(self, target: dict[str, Any], checker: dict[str, Any]) -> str:
        """When and by which decision the checker was frozen."""
        at = self.created_at.get(checker["id"], "")
        for decision in self.ledger.query("Decision"):
            elsewhere = ("" if decision["run_id"] == self.run["id"]
                         else f" ({decision['run_id']})")
            if decision["action"] == "freeze_checker" and decision.get("subject") == target["id"]:
                return f"{at} by {decision['id']}{elsewhere}, from {checker.get('draft_id')}"
            if (decision["action"] == "start_run"
                    and decision.get("shipped_checker_adopted") == checker["id"]):
                return (f"{at}, shipped with the pack, adopted by {decision['id']}{elsewhere}; "
                        f"authors {', '.join(checker.get('authors') or [])}")
        return f"{at}, from {checker.get('draft_id')}; no decision recorded"

    def _checkers(self) -> list[str]:
        lines = [CHECKERS, ""]
        for target in [self.scoring, *self.branches]:
            label = self._target_words(target["id"])
            checker = self._checker_of(target["id"])
            if checker is not None and target.get("checker_hash"):
                name = artifact_name(checker["sha256"])
                self.named.add(checker["sha256"])
                lines += [f"### {checker['id']} · {label}", f"- file: {self._link(name)}",
                          f"- frozen: {self._freezing(target, checker)}"]
            else:
                lines += [f"### {target['id']} · {label}", "- frozen: no"]
            for draft in self.ledger.query("CheckerDraft", target_id=target["id"]):
                test = draft.get("self_test") or {}
                result = (f"{test.get('passed', 0)} passed"
                          + (f", failed {', '.join(test['failed'])}" if test.get("failed")
                             else "")) if test else "none"
                lines.append(f"- {draft['id']}: author {draft['author']}, "
                             f"{self.created_at[draft['id']]}, sha256 {draft['sha256']}, "
                             f"self-test {result}")
            lines.append("")
        return lines

    # ---- attempts ---------------------------------------------------------
    def _attempts(self) -> list[str]:
        lines = [ATTEMPTS, ""]
        if not self.attempts:
            lines += ["none", ""]
        for att in self.attempts:
            lines += self._attempt(att) + [""]
        return lines

    def _brief_message(self, att: dict[str, Any]) -> dict[str, Any] | None:
        messages = self.ledger.query("Message", run_id=self.run["id"], recipient=att["id"])
        return messages[0] if messages else None

    def _attempt(self, att: dict[str, Any]) -> list[str]:
        lines = [f"### {att['id']} · {att['instance']} · {_name(STATES, att['state'])}",
                 f"- target: {self._target_words(att['target_id'])}",
                 f"- route: {_q(att['route'])}"]
        message = self._brief_message(att)
        recorded = f" ({message['id']})" if message else ""
        lines.append(f"- brief{recorded}: {_q(att.get('brief', ''))}")
        if att.get("timebox_minutes") is not None:
            ends = (f", expires {_utc(att['expires_at'])}"
                    if att.get("expires_at") is not None else "")
            lines.append(f"- timebox: {_number(att['timebox_minutes'])} min{ends}")
        return lines + self._timeline(att)

    def _belongs(self, event: dict[str, Any], att: dict[str, Any]) -> bool:
        if event["op"] == "mark_reproduced":
            return self._defect_attempt(event["id"]) == att["id"]
        if event["kind"] == "Attempt":
            return event["id"] == att["id"]
        return (event["op"] == "create" and event["kind"] in ("CheckRun", "Review", "Defect",
                                                              "Artifact")
                and event["data"].get("attempt_id") == att["id"])

    def _timeline(self, att: dict[str, Any]) -> list[str]:
        """Every event of the attempt, in the order it happened."""
        lines: list[str] = []
        revision = 1
        slots: dict[str, dict[str, Any]] = {}
        for event in self.events:
            if not self._belongs(event, att):
                continue
            op, at, who = event["op"], event["at"], _who(event["actor"])
            if op == "create" and event["kind"] == "Attempt":
                lines.append(f"- {at} opened by {who}")
            elif op == "claim":
                lines.append(f"- {at} claimed by {who}")
            elif op == "release":
                lines.append(f"- {at} released by {who}")
            elif op == "revise" or (op == "update" and "claim" in event["data"]):
                revision += op == "revise"
                lines.append(f"- {at} revision {revision} by {who}")
                data = event["data"]
                lines.append(f"  - claim: {_q(data.get('claim', ''))}")
                if data.get("notes"):
                    lines.append(f"  - notes: {_q(data['notes'])}")
            elif op == "update" and "review_slots" in event["data"]:
                lines += self._slots(att, at, who, slots, event["data"]["review_slots"])
            elif op == "transition":
                lines += self._change(att, event, revision)
            elif op == "mark_reproduced":
                lines.append(f"- {at} {event['id']} reproduced by {who}")
            elif event["kind"] == "Artifact":
                lines += self._artifact_event(self.ledger.get("Artifact", event["id"]), at)
            elif event["kind"] == "CheckRun":
                lines += self._check(self.ledger.get("CheckRun", event["id"]), at)
            elif event["kind"] == "Review":
                lines += self._review(self.ledger.get("Review", event["id"]), at)
            elif event["kind"] == "Defect":
                lines += self._defect(self.ledger.get("Defect", event["id"]), at, who)
        return lines

    def _slots(self, att: dict[str, Any], at: str, who: str, known: dict[str, dict[str, Any]],
               slots: list[dict[str, Any]]) -> list[str]:
        """Review slots asked for, and slots a referee took and left without
        a review."""
        reviewed = {r.get("slot_id") for r in self.ledger.query("Review", attempt_id=att["id"])}
        asked = [s for s in slots if s["id"] not in known]
        lines = []
        if asked:
            lines.append(f"- {at} reviews asked by {who}: "
                         + ", ".join(_q(s["check"]) for s in asked))
        for slot in slots:
            before = known.get(slot["id"], {})
            if slot.get("referee") and not before.get("referee") and slot["id"] not in reviewed:
                lines.append(f"- {at} review slot {_q(slot['check'])} taken by referee "
                             f"{slot['referee']}, no review")
            known[slot["id"]] = slot
        return lines

    def _artifact_event(self, art: dict[str, Any], at: str) -> list[str]:
        if art["kind"] == "self_check_output":
            return self._with_arts(f"- {at} self-check", [("input", art["candidate_sha256"]),
                                                         ("output", art["sha256"])], first=": ")
        if art["kind"] == "candidate":
            replay = art.get("replay_command") or ""
            lines = self._with_arts(f"- {at}", [("candidate", art["sha256"])], first=" ")
            lines[0] += f"; replay {_code(replay) or _q(replay)}"
            return lines
        return []  # evidence, traces and outputs are given with the record that names them

    def _verdict(self, check: dict[str, Any]) -> str:
        if check.get("timed_out"):
            return f"timeout after {_number(check.get('timeout_s'))} s (error)"
        return _name(VERDICTS, check["verdict"])

    def _check(self, check: dict[str, Any], at: str) -> list[str]:
        head = f"- {at} {check['id']}: {self._verdict(check)}"
        if check.get("score") is not None:
            head += f", score {_number(check['score'])}"
        if check.get("exit_code") is not None:
            head += f", exit {check['exit_code']}"
        if isinstance(check.get("duration_s"), (int, float)):
            head += f", {_seconds(check['duration_s'])}"
        return self._with_arts(head, [("output", check.get("output_sha256"))])

    def _review(self, review: dict[str, Any], at: str) -> list[str]:
        head = (f"- {at} {review['id']} by referee {review['referee_id']}, check "
                f"{_q(review['assigned_check'])}: {review['result']}")
        if not review.get("evidence_artifact"):
            return [head]
        return self._with_arts(head, [("evidence", review["evidence_artifact"])])

    def _defect(self, defect: dict[str, Any], at: str, who: str) -> list[str]:
        reproduced = "" if defect.get("reproduced") else ", not reproduced"
        lines = [f"- {at} {defect['id']} by {who}, stage {_q(defect['stage_caught'])}{reproduced}",
                 f"  - root cause: {_q(defect['root_cause'])}"]
        for label, field in (("trace", "minimal_trace"), ("reproduce output",
                                                          "reproduce_output")):
            if defect.get(field):
                words, block = self._art(defect[field])
                lines += [f"  - {label}: {words}", *block]
        return lines

    def _change(self, att: dict[str, Any], move: dict[str, Any], revision: int) -> list[str]:
        """A change of the attempt's state, with what caused it."""
        to, evidence = move["to"], dict(move.get("evidence") or {})
        head = f"- {move['at']} → {_name(STATES, to)} by {_who(move['actor'])}"
        cause = ""
        arts: list[tuple[str, Any]] = []
        before = [e for e in self.events if e["seq"] < move["seq"]]
        if to == "in_review":
            evidence.pop("review_slots", None)
        elif to == "verified":
            checks = [c for c in self.ledger.query("CheckRun", attempt_id=att["id"],
                                                   attempt_revision=revision)
                      if c["verdict"] == "accepted" and self._seq(c["id"]) < move["seq"]]
            reviews = [r["id"] for r in self.ledger.query("Review", attempt_id=att["id"],
                                                          attempt_revision=revision)
                       if r["result"] == "pass" and self._seq(r["id"]) < move["seq"]]
            cause = f": {checks[-1]['id']} accepted" if checks else ""
            if reviews:
                cause += f"; reviews {', '.join(reviews)} passed"
        elif to == "open":
            cause = self._reopening(att, move, before)
        elif to == "refuted":
            reproduced = {e["id"] for e in before if e["op"] == "mark_reproduced"}
            defects = [d["id"] for d in self.ledger.query("Defect", attempt_id=att["id"],
                                                          attempt_revision=revision)
                       if d["id"] in reproduced]
            cause = f": {', '.join(defects)}" if defects else ""
        elif to == "accepted":
            decision = self._decision_on("accept_result", att["id"])
            standing = evidence.pop("standing_decision", None)
            cause = (f": {decision['id']}" if decision else
                     f": standing decision {standing}" if standing is not None else "")
        elif to == "closed":
            blocker = evidence.pop("blocker", None)
            artifact = evidence.pop("blocker_artifact", None)
            if blocker is not None:
                cause = f": blocker {_q(blocker)}"
            if artifact:
                if blocker is not None and self._content(artifact) == str(blocker).encode():
                    self.named.add(artifact)
                    cause += f"; evidence {artifact} (the blocker's text)"
                else:
                    arts.append(("evidence", artifact))
        elif to == "known":
            source = evidence.pop("source_ref", None)
            cause = f": source {_q(source)}" if source is not None else ""
        if evidence:
            cause += f"{'; ' if cause else ': '}evidence {_q(evidence)}"
        return self._with_arts(head + cause, arts)

    def _content(self, sha: str) -> bytes | None:
        try:
            return (self.dir / artifact_name(sha)).read_bytes()
        except (OSError, ValueError):
            return None

    def _seq(self, record_id: str) -> int:
        return next(e["seq"] for e in self.events if e["op"] == "create" and e["id"] == record_id)

    def _reopening(self, att: dict[str, Any], move: dict[str, Any],
                   before: list[dict[str, Any]]) -> str:
        """What sent an attempt back to open: a check that did not pass, or
        the defects reproduced against it since its previous change of state."""
        moves = self._transitions(att["id"])
        previous = max((t["seq"] for t in moves if t["seq"] < move["seq"]), default=0)
        last_check = next((e for e in reversed(before) if e["op"] == "create"
                           and e["kind"] == "CheckRun"
                           and e["data"].get("attempt_id") == att["id"]), None)
        if (last_check is not None and last_check["data"].get("verdict") != "accepted"
                and last_check["seq"] > previous):
            check = self.ledger.get("CheckRun", last_check["id"])
            return f": {check['id']} {self._verdict(check)}"
        defects = [e["id"] for e in before if e["op"] == "mark_reproduced"
                   and e["seq"] > previous and self._defect_attempt(e["id"]) == att["id"]]
        return f": {', '.join(defects)} reproduced" if defects else ""

    # ---- units ------------------------------------------------------------
    def _units(self) -> list[str]:
        """The units a run took from its pack's source, in the order taken:
        how each stands, the reason it settled with and who gave it, the
        attempts on it and its publication. Nothing for a run that took
        none."""
        if not self.units:
            return []
        lines = [UNITS, "", "| unit | taken | state | reason | attempts | publication |",
                 "| --- | --- | --- | --- | --- | --- |"]
        for unit in self.units:
            attempts = [a for a in self.attempts if a["instance"] == unit["unit"]]
            published = [self._published(a["publication"]) for a in attempts
                         if a.get("publication")]
            lines.append(f"| {_cell(unit['unit'])} | {unit['taken_at']} | "
                         f"{_name({}, unit['state'])} | {_cell(self._unit_reason(unit))} | "
                         f"{', '.join(a['id'] for a in attempts) or 'none'} | "
                         f"{_cell('; '.join(published) or 'none')} |")
        return lines + [""]

    @staticmethod
    def _unit_reason(unit: dict[str, Any]) -> str:
        """Why a unit settled as it did, and who said so; `none` for a unit
        held or published."""
        if unit.get("reason") is None:
            return "none"
        if unit["state"] == "handed_back":
            release = unit.get("release") or {}
            said = ("the source released it" if release.get("released")
                    else "the source did not release it")
            detail = release.get("detail")
            return (f"{_q(unit['reason'])} by the coordinator; {said}"
                    + (f", saying {_q(detail)}" if detail else ""))
        given = "the service" if unit.get("reason_from") == "service" else "the source"
        return f"{_q(unit['reason'])} by {given}"

    @staticmethod
    def _published(publication: dict[str, Any]) -> str:
        """A publication: its reference and time, or why nothing was sent."""
        at = publication.get("at")
        if publication.get("reference") is not None:
            return f"{_q(publication['reference'])} at {at}"
        if publication.get("settled") is not None:
            return f"not sent at {at}: {_q(publication['settled'])}"
        return (f"failed at {at} (exit {publication.get('exit')}): "
                f"{_q(publication.get('detail', ''))}")

    # ---- verified ---------------------------------------------------------
    def _verified_attempts(self) -> list[dict[str, Any]]:
        return [a for a in self.attempts if a["state"] in ("verified", "accepted")]

    def _best(self) -> tuple[dict[str, dict] | None, Any, dict[str, Any] | None]:
        """The best verified score per instance, the run's score and its
        coverage: as fixed at the end, for an ended run."""
        run = self.run
        if self.ended:
            return (run["final_best"], run["final_score"],
                    {"covered": run["covered"], "instances": run["instances"]})
        if self.pack is None:
            return None, None, None
        best = guards.best_verified(self.ledger, run, self.pack.better == "lower")
        scores = [held["score"] for held in best.values()]
        score = aggregate(self.pack.aggregate, scores) if scores else None
        return best, score, figures.coverage(self.ledger, self.pack, run, best)

    def _verified(self) -> list[str]:
        lines = [VERIFIED, ""]
        verified = self._verified_attempts()
        if verified:
            lines += ["| attempt | instance | target | revision | check | score | reviews | "
                      "accepted |", "| --- | --- | --- | --- | --- | --- | --- | --- |"]
        else:
            lines += ["none", ""]
        for att in verified:
            check = self._accepted_check(att)
            score = (_number(check["score"]) if check and check.get("score") is not None
                     else "none")
            reviews = [r["id"] for r in self.ledger.query("Review", attempt_id=att["id"],
                                                          attempt_revision=att["revision"])
                       if r["result"] == "pass"]
            decision = self._decision_on("accept_result", att["id"])
            standing = self._standing_acceptance(att)
            accepted = decision["id"] if decision else (
                f"standing {standing}" if standing is not None
                else "yes" if att["state"] == "accepted" else "no")
            lines.append(f"| {att['id']} | {_cell(att['instance'])} | "
                         f"{_cell(self._target_words(att['target_id']))} | {att['revision']} | "
                         f"{check['id'] if check else 'none'} | {score} | "
                         f"{', '.join(reviews) or 'none'} | {accepted} |")
        if verified:
            lines.append("")
        best, score, coverage = self._best()
        if best is None:
            return lines + ["- score: unknown, the pack copy is unreadable", ""]
        state = "final" if self.ended else "so far"
        lines.append(f"- score: {_number(score)}, {state}" if score is not None
                     else "- score: none")
        if best:
            lines.append("- best: " + "; ".join(f"{instance} {_number(held['score'])} "
                                                f"({held['attempt_id']})"
                                                for instance, held in best.items()))
        lines.append(f"- covered: {coverage['covered']} of {coverage['instances']}")
        uncovered = self._uncovered(best)
        if uncovered:
            lines.append(f"- uncovered: {'; '.join(uncovered)}")
        return lines + [""]

    def _uncovered(self, best: dict[str, Any]) -> list[str]:
        """Each instance of the tier with no verified result, with its attempts
        on the scoring target and their states."""
        if self.pack is None or self.run["tier"] not in self.pack.tiers():
            return []
        uncovered = []
        for inst in units.instances(self.ledger, self.pack, self.run):
            if inst.id in best:
                continue
            routes = [f"{a['id']} {_name(STATES, a['state'])}" for a in self.attempts
                      if a["instance"] == inst.id and a["target_id"] == self.scoring["id"]]
            uncovered.append(f"{inst.id} ({', '.join(routes) or 'no attempt'})")
        return uncovered

    # ---- branch targets ---------------------------------------------------
    def _branch_targets(self) -> list[str]:
        lines = [BRANCHES, ""]
        if not self.branches:
            return lines + ["none", ""]
        for target in self.branches:
            approval = self._decision_on("approve_branch", target["id"])
            approved = (approval["id"] if approval else
                        "yes" if target.get("approved_by") else "no")
            attempts = [a["id"] for a in self.attempts if a["target_id"] == target["id"]]
            definition = f"branches/{target.get('definition_hash')}"
            lines += [f"### {target_label(target)}",
                      f"- relation: {_name(RELATIONS, target.get('relation'))}",
                      f"- statement: {_q(target['statement'])}",
                      f"- reason: {_q(target.get('reason', ''))}",
                      f"- claim format: {_q(target.get('claim_format', ''))}",
                      f"- definition: {self._link(definition)}",
                      f"- opened: {self.created_at[target['id']]}",
                      f"- approved: {approved}",
                      f"- attempts: {', '.join(attempts) or 'none'}", ""]
        return lines

    # ---- usage ------------------------------------------------------------
    def _usage(self) -> list[str]:
        lines = [USAGE, ""]
        records = self.ledger.query("Usage", run_id=self.run["id"])
        if not records:
            return lines + ["none", ""]
        tokens: dict[str, dict[str, int]] = {}
        spans: dict[str, float] = {}
        for usage in records:
            by_type = tokens.setdefault(usage["role"], {})
            for kind, count in usage["tokens"].items():
                by_type[kind] = by_type.get(kind, 0) + count
            spans[usage["role"]] = spans.get(usage["role"], 0.0) + usage.get("wall_clock_s", 0.0)
        extra = sorted({k for by_type in tokens.values() for k in by_type} - set(TOKEN_COLUMNS))
        columns = [*TOKEN_COLUMNS, *extra]
        roles = [r for r in ROLE_ORDER if r in tokens] + sorted(set(tokens) - set(ROLE_ORDER))
        lines += ["| role | " + " | ".join(c.replace("_", " ") for c in columns)
                  + " | agent time |", "| --- |" + " --- |" * (len(columns) + 1)]
        for role in roles:
            counts = " | ".join(str(tokens[role].get(c, 0)) for c in columns)
            lines.append(f"| {_cell(_name(ROLES, role))} | {counts} | {_duration(spans[role])} |")
        totals = " | ".join(str(sum(t.get(c, 0) for t in tokens.values())) for c in columns)
        lines.append(f"| all | {totals} | {_duration(sum(spans.values()))} |")
        return lines + ["", "- agent time: per agent, first to last recorded message; summed "
                            "per role", ""]

    # ---- reproducing ------------------------------------------------------
    def _reproduce(self) -> list[str]:
        tool = "uvx --from <checkout>/server"
        lines = [REPRODUCE, "",
                 f"- package: {DISTRIBUTION} {self.index['arf_version']} wrote this export; "
                 "`<checkout>` is a checkout of the arf repository",
                 f"- replay every check: `{tool} arf-replay <export directory>`",
                 f"- write this report: `{tool} arf-report <export directory>`"]
        location = self.prefix.rstrip("/")
        if location:
            lines.append(f"- export directory: [{location}/]({location}/)")
        checks = [c for a in self.attempts for c in self.ledger.query("CheckRun",
                                                                      attempt_id=a["id"])]
        held = sorted({c["heldout_hash"] for c in checks if c.get("heldout_hash")})
        if held:
            lines.append(f"- held-out data: `{tool} arf-replay <export directory> --heldout "
                         f"<directory>`; tree hash {', '.join(held)}")
        verified = [(a, self._accepted_check(a)) for a in self._verified_attempts()]
        verified = [(a, c) for a, c in verified if c is not None]
        details = [self._by_hand(check) for _, check in verified]
        # What every check below shares is given once, before them.
        shared = [line for line in details[0][1] if all(line in d[1] for d in details[1:])] \
            if details else []
        if verified:
            lines.append("- by hand: run each command below from the export directory")
        lines += [*shared, ""]
        for (att, check), (command, facts) in zip(verified, details):
            lines += [f"### {check['id']} ({att['id']})", *command,
                      *[fact for fact in facts if fact not in shared], ""]
        return lines

    def _by_hand(self, check: dict[str, Any]) -> tuple[list[str], list[str]]:
        """The command that runs a check by hand, and what reading its
        result needs."""
        checker = artifact_name(check["checker_hash"])
        reads_heldout = "heldout" in placeholders(check["command_template"])
        uses_workspace = "workspace" in placeholders(check["command_template"])
        argv = check_command(check, artifact_name(check["candidate_sha256"]), checker,
                             pack_copy_name(check["pack"], check["pack_hash"]),
                             "HELDOUT_DIR" if reads_heldout else None,
                             "WORKSPACE_DIR" if uses_workspace else None)
        codes = check.get("exit_codes") or {}
        mapping = ", ".join(f"{code} {_name(VERDICTS, verdict)}"
                            for code, verdict in sorted(codes.items(),
                                                        key=lambda kv: (len(kv[0]), kv[0])))
        facts = [f"- exit codes: {mapping}; any other, or output that is not one JSON "
                 "object: error"]
        if check.get("score_field"):
            facts.append(f"- score field: {_q(check['score_field'])}")
        facts.append(f"- time limit: {_number(check.get('timeout_s'))} s")
        if "{checker}" in check["command_template"][0]:
            facts.append(f"- first: `chmod +x {checker}`")
        if reads_heldout:
            facts.append("- HELDOUT_DIR: the directory of the pack's held-out data")
        if uses_workspace:
            revision = check.get("workspace_rev")
            facts.append("- WORKSPACE_DIR: the pack's workspace, "
                         + (f"at revision {_q(revision)}" if revision else "revision unknown"))
        if check.get("definition_hash"):
            facts.append(f"- branch definition: "
                         f"{self._link('branches/' + str(check['definition_hash']))}")
        return _fenced(shlex.join(argv)), facts


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arf-report",
        description="Write the report of a research run from its export alone: a compact "
                    "digest of the record, with the IDs and hashes to look up each fact in the "
                    "export, and the commands that check the results again. The Markdown is "
                    "printed to standard output, or written to FILE. Exit status: 0 when the "
                    "report was written, 2 when the directory is not an export, its event log "
                    "does not verify, or it does not hold the run named.")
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
