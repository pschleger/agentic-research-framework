"""The content of one case page from a replayed record: result, evidence, path,
decisions, cost and the record's events. Pure functions over a `Record`; the
only I/O is the `artifact` callable that gives the bytes of a stored artifact."""
from __future__ import annotations

import codecs
from datetime import datetime
from typing import Callable

from arf import figures, units
from arf.ledger import guards
from arf.pack import Pack
from arf.ui import views
from arf.ui.record import Record

HEAD = 1000  # characters of a candidate the page shows inline
PAGE = 200  # events in a page
ENDS = ("accepted", "refuted", "known", "closed", "expired")  # states with no way out
Artifact = Callable[[str], bytes]


# ---- artifacts ---------------------------------------------------------------
def artifact_head(data: bytes, head: int | None) -> dict:
    """The size of `data` and its first `head` characters (all of it when
    `head` is None). The text is None for bytes that are not UTF-8 text."""
    size = len(data)
    cut = size if head is None else head * 4  # a character takes at most four bytes
    decoder = codecs.getincrementaldecoder("utf-8")()
    try:
        text = decoder.decode(data[:cut], final=cut >= size)
    except UnicodeDecodeError:
        return {"size": size, "text": None, "truncated": False}
    if "\x00" in text:
        return {"size": size, "text": None, "truncated": False}
    truncated = size > cut or (head is not None and len(text) > head)
    return {"size": size, "text": text if head is None else text[:head], "truncated": truncated}


def _candidate(art: dict | None, artifact: Artifact) -> dict:
    sha = art["sha256"] if art else None
    try:
        return {"sha256": sha, **artifact_head(artifact(sha), HEAD)}
    except KeyError:
        return {"sha256": sha, "size": None, "text": None, "truncated": False}


# ---- which run an event belongs to -------------------------------------------
def run_ids(ledger, event: dict) -> set[str]:
    """The runs an event belongs to, through the record it changed. The scoring
    target, its checker and its drafts belong to every run that names it."""
    try:
        record = ledger.get(event["kind"], event["id"])
        kind = event["kind"]
        if kind == "Run":
            return {record["id"]}
        if kind in ("Artifact", "CheckRun", "Review", "Defect"):
            record, kind = ledger.get("Attempt", record["attempt_id"]), "Attempt"
        if kind in ("CheckerDraft", "Checker"):
            record, kind = ledger.get("Target", record["target_id"]), "Target"
        if kind == "Target" and not record.get("run_id"):
            return {r["id"] for r in ledger.query("Run", scoring_target_id=record["id"])}
        return {record["run_id"]} - {None}
    except KeyError:
        return set()


def belonging(ledger) -> Callable[[dict], set[str]]:
    seen: dict[tuple[str, str], set[str]] = {}

    def of(event: dict) -> set[str]:
        key = (event["kind"], event["id"])
        if key not in seen:
            seen[key] = run_ids(ledger, event)
        return seen[key]
    return of


def events(record: Record, after: int = 0, run_id: str | None = None,
           before: int | None = None, limit: int = PAGE, skip_hidden: bool = False) -> dict:
    """A page of the record's events, each whole. With `after`, the events
    after that `seq`, oldest first; otherwise the newest events before
    `before`, newest first. `more` says whether the page stopped short. `runs`
    names, by `seq`, the runs each returned event belongs to. With `skip_hidden`,
    events whose runs are all hidden are left out, unless `run_id` is given."""
    belongs = belonging(record.ledger)
    hidden = ({r["id"] for r in record.ledger.query("Run") if r.get("hidden") is True}
              if skip_hidden and run_id is None else set())
    limit = max(limit, 1)
    if after:
        source = record.events[after:]
    else:
        source = reversed(record.events[:before - 1] if before else record.events)
    page, more = [], False
    for event in source:
        runs = belongs(event)
        if run_id is not None and run_id not in runs:
            continue
        if runs and runs <= hidden:
            continue
        if len(page) == limit:
            more = True
            break
        page.append(event)
    return {"events": page, "last_seq": record.last_seq, "more": more,
            "runs": {str(e["seq"]): sorted(belongs(e)) for e in page}}


# ---- the case ------------------------------------------------------------------
def case(record: Record, run_id: str, pack: Pack | None, artifact: Artifact) -> dict:
    """The page of one case. Raise KeyError for a run the record does not hold."""
    ledger = record.ledger
    run = ledger.get("Run", run_id)
    summary = views.case_summary(record, run, pack)
    best = views.best_of(ledger, run, pack)
    attempts = ledger.query("Attempt", run_id=run_id)
    facts = _Facts(record, run, attempts, artifact)
    return {
        "summary": {**summary, "required_reviews": run["required_reviews"]},
        "result": _result(ledger, run, pack, attempts, best),
        "evidence": [facts.evidence(a) for a in attempts if a["state"] in ("verified", "accepted")],
        "path": facts.path(),
        "decisions": [{"id": d["id"], "action": d["action"], "question": d["question"],
                       "options": d.get("options", []), "answer": d["answer"],
                       "shown": d.get("shown", ""), "subject": d["subject"],
                       "at": facts.created[d["id"]]["at"],
                       "seq": facts.created[d["id"]]["seq"]}
                      for d in ledger.query("Decision", run_id=run_id)],
        "ready": summary["ready"],
        "cost": _cost(record, run, facts),
        "record": {"last_seq": record.last_seq, "problem": record.problem,
                   "events": events(record, run_id=run_id)},
    }


def _result(ledger, run: dict, pack: Pack | None, attempts: list[dict], best: dict) -> dict:
    """A row per instance of the run (for a tier that names a source, per unit
    the run took); without the pack, per instance its attempts name. A unit's
    row also gives how the unit stands (`unit_state`), why it was handed back,
    withdrawn or lapsed (`reason`, None otherwise), and the publication of its
    result (`publication`: its `reference` and `at`, None when no result of it
    was published)."""
    scoring = [a for a in attempts if a["target_id"] == run["scoring_target_id"]]
    if pack is not None and run["tier"] in pack.tiers():
        instances = [(i.id, i.params) for i in units.instances(ledger, pack, run)]
    else:
        names = dict.fromkeys(a["instance"] for a in attempts)
        instances = [(name, _params(pack, name)) for name in names]
    taken = ({u["unit"]: u for u in ledger.query("Unit", run_id=run["id"])}
             if units.sourced(pack, run) else None)
    by_id = {a["id"]: a for a in attempts}
    rows = []
    for instance, params in instances:
        held = best.get(instance)
        holder = by_id.get(held["attempt_id"]) if held else None
        mine = [att for att in scoring if att["instance"] == instance]
        states: dict[str, int] = {}
        for att in mine:
            states[att["state"]] = states.get(att["state"], 0) + 1
        row = {"instance": instance, "params": params,
               "score": held["score"] if held else None,
               "attempt_id": held["attempt_id"] if held else None,
               "state": holder["state"] if holder else None,
               "route": holder["route"] if holder else None,
               "attempt_states": states}
        if taken is not None:
            row.update(_unit(taken[instance], mine))
        rows.append(row)
    return {"score_name": pack.per_instance if pack else None,
            "better": pack.better if pack else None,
            "aggregate": pack.aggregate if pack else None, "rows": rows}


# The states of a unit that ended without a publication, each with its reason.
ENDED_UNPUBLISHED = ("handed_back", "withdrawn", "lapsed")


def _unit(unit: dict, attempts: list[dict]) -> dict:
    """How a unit stands, why it ended without a publication, and the
    publication of its result: the one that holds a reference, else the last
    the publish step left."""
    published = [a["publication"] for a in attempts if a.get("publication")]
    publication = next((p for p in published if p.get("reference")),
                       published[-1] if published else None)
    return {"unit_state": unit["state"],
            "reason": unit.get("reason") if unit["state"] in ENDED_UNPUBLISHED else None,
            "publication": ({"reference": publication.get("reference"), "at": publication["at"]}
                            if publication else None)}


def _params(pack: Pack | None, instance: str) -> dict:
    try:
        return pack.instance(instance).params if pack else {}
    except KeyError:
        return {}


def _cost(record: Record, run: dict, facts: "_Facts") -> dict:
    figs = figures.usage(record.ledger, run["id"])
    agents: dict[tuple[str, str], dict] = {}
    for u in sorted(facts.usage, key=lambda u: facts.created[u["id"]]["seq"]):
        agent = agents.setdefault((u["agent_id"], u["role"]), {
            "agent_id": u["agent_id"], "role": u["role"], "tokens": {}, "wall_clock_s": 0.0,
            "usage": []})
        agent["usage"].append({"id": u["id"], "seq": facts.created[u["id"]]["seq"]})
        for kind, count in u["tokens"].items():
            agent["tokens"][kind] = agent["tokens"].get(kind, 0) + count
        agent["wall_clock_s"] += u.get("wall_clock_s", 0.0)
    # From the run's own start: a scoring target it shares was created before.
    belongs = belonging(record.ledger)
    started = _seconds(facts.at(run["id"]))
    last = max(_seconds(e["at"]) for e in record.events if run["id"] in belongs(e))
    return {"by_role": {role: {**by_type, "wall_clock_s": figs["wall_clock_s"][role]}
                        for role, by_type in figs["tokens"].items()},
            "by_agent": list(agents.values()),
            "agent_time_s": sum(figs["wall_clock_s"].values()),
            "wall_clock_s": round(last - started)}


def _seconds(at: str) -> float:
    return datetime.fromisoformat(at.replace("Z", "+00:00")).timestamp()


class _Facts:
    """What one run's attempts, evidence and timelines are made of, looked up
    in the record's events and records."""

    def __init__(self, record: Record, run: dict, attempts: list[dict],
                 artifact: Artifact) -> None:
        self.ledger, self.run, self.attempts, self.artifact = (
            record.ledger, run, attempts, artifact)
        self.created: dict[str, dict] = {}  # the event that made each record
        self.frozen: dict[str, str] = {}  # checker ID -> when it was frozen
        self.by_attempt: dict[str, list[dict]] = {}
        defects: dict[str, str] = {}
        for e in record.events:
            if e["op"] == "create":
                self.created[e["id"]] = e
                if e["kind"] == "Defect":
                    defects[e["id"]] = e["data"]["attempt_id"]
            elif e["op"] == "freeze_checker":
                self.frozen[e["checker_id"]] = e["at"]
            owner = (e["id"] if e["kind"] == "Attempt" else
                     e["data"].get("attempt_id") if e["op"] == "create" else
                     defects.get(e["id"]) if e["op"] == "mark_reproduced" else None)
            if owner is not None:
                self.by_attempt.setdefault(owner, []).append(e)
        self.usage = self.ledger.query("Usage", run_id=run["id"])

    def at(self, record_id: str) -> str:
        return self.created[record_id]["at"]

    # ---- evidence
    def evidence(self, att: dict) -> dict:
        ledger, rev = self.ledger, att["revision"]
        mine = {"attempt_id": att["id"]}
        decision = [d for d in ledger.query("Decision", run_id=self.run["id"],
                                            action="accept_result", subject=att["id"])]
        return {
            "attempt_id": att["id"], "instance": att["instance"], "state": att["state"],
            "claim": att["claim"], "revision": rev, "author": att["author"],
            "candidate": _candidate(guards.current_candidate(ledger, att), self.artifact),
            "checker": self._checker(att),
            "checks": [{"id": c["id"], "verdict": c["verdict"], "exit_code": c["exit_code"],
                        "scope": c["scope"], "score": c.get("score"), "at": self.at(c["id"])}
                       for c in ledger.query("CheckRun", attempt_revision=rev, **mine)],
            "reviews": [{"id": r["id"], "referee_id": r["referee_id"],
                         "assigned_check": r["assigned_check"], "result": r["result"],
                         "at": self.at(r["id"])}
                        for r in ledger.query("Review", attempt_revision=rev, **mine)],
            "defects": [{"id": d["id"], "attempt_revision": d["attempt_revision"],
                         "root_cause": d["root_cause"], "stage_caught": d["stage_caught"],
                         "reproduced": d.get("reproduced", False), "at": self.at(d["id"])}
                        for d in ledger.query("Defect", **mine)],
            "acceptance": ({"decision_id": decision[-1]["id"], "at": self.at(decision[-1]["id"]),
                            "standing": False}
                           if decision else self._standing(att)),
        }

    def _standing(self, att: dict) -> dict | None:
        """The acceptance of an attempt the service accepted under the owner's
        standing decision: that decision, and when the attempt was accepted."""
        for e in self.by_attempt.get(att["id"], []):
            standing = (e.get("evidence") or {}).get("standing_decision")
            if e["op"] == "transition" and e["to"] == "accepted" and standing:
                return {"decision_id": standing, "at": e["at"], "standing": True}
        return None

    def _checker(self, att: dict) -> dict | None:
        checker_id = self.ledger.get("Target", att["target_id"]).get("checker_id")
        if checker_id is None:
            return None
        checker = self.ledger.get("Checker", checker_id)
        return {"id": checker_id, "sha256": checker["sha256"], "authors": checker["authors"],
                "frozen_at": self.frozen.get(checker_id)}

    # ---- path
    def path(self) -> list[dict]:
        ledger = self.ledger
        targets = [ledger.get("Target", self.run["scoring_target_id"])]
        targets += ledger.query("Target", run_id=self.run["id"])
        return [{"target": {"id": t["id"], "role": t["role"], "statement": t["statement"],
                            "relation": t.get("relation"), "state": t["state"],
                            "version": t["version"]},
                 "attempts": [self._attempt(a) for a in self.attempts
                              if a["target_id"] == t["id"]]}
                for t in targets]

    def _attempt(self, att: dict) -> dict:
        timeline = self._timeline(att)
        end = next((e for e in self.by_attempt.get(att["id"], [])
                    if e["op"] == "transition" and e["to"] in ENDS), None)
        return {"id": att["id"], "instance": att["instance"], "route": att["route"],
                "state": att["state"], "holder": att.get("claimed_by"),
                "revision": att["revision"], "started_at": self.at(att["id"]),
                "ended_at": end["at"] if end else None,
                "tokens": sum(sum(u["tokens"].values()) for u in self.usage
                              if u.get("attempt_id") == att["id"]),
                "why": self._why(att, end), "timeline": timeline}

    def _why(self, att: dict, end: dict | None) -> str | None:
        if end is None:
            return None
        if att["state"] == "closed":
            return (end.get("evidence") or {}).get("blocker")
        if att["state"] == "expired":
            minutes = att.get("timebox_minutes")
            return f"the timebox of {minutes:g} minutes ran out"
        if att["state"] == "refuted":
            defects = [d for d in self.ledger.query("Defect", attempt_id=att["id"])
                       if d.get("reproduced")]
            if not defects:
                return None
            defect = defects[-1]
            trace = self._text(defect.get("minimal_trace"))
            return defect["root_cause"] + (f"\n{trace}" if trace else "")
        return None

    def _text(self, sha: str | None) -> str | None:
        try:
            return artifact_head(self.artifact(sha), HEAD)["text"] if sha else None
        except KeyError:
            return None

    def _timeline(self, att: dict) -> list[dict]:
        steps, revision, slots = [], 1, {}
        for e in self.by_attempt.get(att["id"], []):
            for what, detail in self._steps(e, revision, slots):
                steps.append({"seq": e["seq"], "at": e["at"], "actor": dict(e["actor"]),
                              "what": what, "record_id": e["id"], "detail": detail})
            revision += e["op"] == "revise"
        return steps

    def _steps(self, e: dict, revision: int, slots: dict) -> list[tuple[str, str | None]]:
        op, kind, who, data = e["op"], e["kind"], e["actor"]["id"], e.get("data", {})
        if op == "create" and kind == "Attempt":
            return [("opened", None)]
        if op in ("claim", "release"):
            return [(f"{'claimed' if op == 'claim' else 'released'} by {who}", None)]
        if op == "revise" or (op == "update" and "claim" in data):
            number = revision + (op == "revise")
            notes = f"\n\nnotes: {data['notes']}" if data.get("notes") else ""
            return [(f"revision {number}", data.get("claim", "") + notes)]
        if op == "update" and "review_slots" in data:
            return self._slots(data["review_slots"], slots)
        if op == "transition":
            evidence = e.get("evidence") or {}
            detail = evidence.get("blocker", evidence.get("source_ref"))
            return [(f"moved to {e['to'].replace('_', ' ')}", detail)]
        if op == "mark_reproduced":
            return [("defect reproduced", None)]
        if kind == "Artifact":
            return self._artifact_step(data)
        if kind == "CheckRun":
            check = self.ledger.get("CheckRun", e["id"])
            verdict = "error (timed out)" if check.get("timed_out") else check["verdict"]
            return [(f"check: {verdict}", None)]
        if kind == "Review":
            return [(f"review by {data['referee_id']}: {data['result']}", None)]
        if kind == "Defect":
            return [("defect filed", data["root_cause"])]
        return []

    def _artifact_step(self, data: dict) -> list[tuple[str, str | None]]:
        if data["kind"] == "candidate":
            return [("candidate submitted", None)]
        if data["kind"] == "self_check_output":
            return [("self-check run", None)]  # its verdict is not in the record
        return []  # outputs and evidence are given with the record that names them

    @staticmethod
    def _slots(now: list[dict], known: dict) -> list[tuple[str, str | None]]:
        steps = []
        asked = [s["check"] for s in now if s["id"] not in known]
        if asked:
            steps.append(("reviews asked: " + ", ".join(asked), None))
        for slot in now:
            if slot.get("referee") and not known.get(slot["id"], {}).get("referee"):
                steps.append((f"{slot['referee']} took the review of {slot['check']}", None))
            known[slot["id"]] = slot
        return steps

