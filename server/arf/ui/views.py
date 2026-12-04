"""The overview's content from a replayed record: the project line, one
summary per case, and which cases await an owner's action. Pure functions
over a `Record`; the figures come from `arf.figures`."""
from __future__ import annotations

from typing import Any, Callable

from arf import figures, units
from arf.ledger.interface import ATTEMPT_STATES
from arf.pack import Pack
from arf.ui.record import Record


def project(status: dict, record: Record) -> dict:
    """The project's status with the record's last `seq` and the problem to show:
    the record's, else the one reading it met, else the project's."""
    problem = record.problem or status.get("read_problem") or status.get("problem")
    return {**status, "last_seq": record.last_seq, "problem": problem}


def ready(ledger, run: dict, best: dict[str, dict]) -> list[dict]:
    """What awaits the owner on an open run: verified attempts that hold their
    instance's best result, targets with checker drafts and no frozen checker,
    and branch targets not yet approved."""
    if run["state"] == "ended":
        return []
    marks = []
    for att in ledger.query("Attempt", run_id=run["id"]):
        if att["state"] == "verified" and best.get(att["instance"], {}).get("attempt_id") == att["id"]:
            marks.append({"kind": "attempt", "id": att["id"],
                          "text": f"{att['id']} is verified for {att['instance']}"})
    targets = [ledger.get("Target", run["scoring_target_id"])]
    targets += ledger.query("Target", run_id=run["id"])
    for target in targets:
        if not target["checker_hash"] and ledger.query("CheckerDraft", target_id=target["id"]):
            marks.append({"kind": "checker", "id": target["id"],
                          "text": f"{target['id']} has checker drafts and no frozen checker"})
    for target in targets:
        if target["role"] == "branch" and not target.get("approved_by"):
            marks.append({"kind": "branch", "id": target["id"],
                          "text": f"{target['id']} is a branch target not yet approved"})
    return marks


def _agents_at_work(ledger, attempts: list[dict]) -> int:
    agents = set()
    for att in attempts:
        if att["state"] == "open" and att.get("claimed_by"):
            agents.add(att["claimed_by"])
        if att["state"] in ("candidate", "in_review"):
            filled = {r.get("slot_id") for r in ledger.query("Review", attempt_id=att["id"])}
            for slot in att.get("review_slots") or []:
                if (slot["revision"] == att["revision"] and slot.get("referee")
                        and slot["id"] not in filled):
                    agents.add(slot["referee"])
    return len(agents)


def best_of(ledger, run: dict, pack: Pack | None) -> dict[str, dict]:
    """The best verified result per instance: as fixed at the end for an ended
    run, as the ledger stands for an open one, none without the pack."""
    if run["state"] == "ended":
        return run["final_best"]
    return figures.best(ledger, run, pack) if pack else {}


def run_moment(event: dict) -> str | None:
    """What an event on a Run marks in its life: "created", "ended", or None."""
    if event["kind"] != "Run":
        return None
    if event["op"] == "create":
        return "created"
    if event["op"] == "update" and event.get("data", {}).get("state") == "ended":
        return "ended"
    return None


def case_summary(record: Record, run: dict, pack: Pack | None) -> dict:
    """One case as the overview shows it. For a run whose tier takes its
    instances from the pack's source, `units` gives how many units it took
    and how they stand (see arf.units.counts) and `stopped` what its source
    said when it told the run to take no more units (None until then); both
    are None for any other run. `standing_acceptance` is the ID of the
    owner's decision that started the run with a standing acceptance, None
    for a run without one."""
    ledger = record.ledger
    ended = run["state"] == "ended"
    created = ended_at = None
    for event in record.events:
        if event["kind"] != "Run" or event["id"] != run["id"]:
            continue
        moment = run_moment(event)
        if moment == "created":
            created = event["at"]
        elif moment == "ended":
            ended_at = event["at"]
    attempts = ledger.query("Attempt", run_id=run["id"])
    counts = {s: sum(1 for a in attempts if a["state"] == s) for s in ATTEMPT_STATES}
    best = best_of(ledger, run, pack)
    if ended:
        score, covered, instances = run["final_score"], run["covered"], run["instances"]
    elif pack:
        score = figures.score(pack, best)
        reach = figures.coverage(ledger, pack, run, best)
        covered, instances = reach["covered"], reach["instances"]
    else:
        score = covered = instances = None
    tokens = figures.total_tokens(figures.usage(ledger, run["id"]))
    sourced = units.sourced(pack, run)
    return {
        "id": run["id"], "pack": run["pack"], "tier": run["tier"], "mode": run["mode"],
        "state": run["state"], "started_at": created, "ended_at": ended_at,
        "score": score, "score_name": pack.per_instance if pack else None,
        "better": pack.better if pack else None,
        "covered": covered, "instances": instances,
        "units": units.counts(ledger, run) if sourced else None,
        "stopped": run.get("stopped") if sourced else None,
        "standing_acceptance": _standing_decision(ledger, run),
        "tokens": tokens,
        "agents_at_work": 0 if ended else _agents_at_work(ledger, attempts),
        "attempts_by_state": {s: n for s, n in counts.items() if n},
        "attempt_states": [a["state"] for a in attempts],  # in the order they were opened
        "accepted": counts["accepted"],
        "defects": sum(len(ledger.query("Defect", attempt_id=a["id"])) for a in attempts),
        "ready": ready(ledger, run, best),
        "pack_missing": pack is None,
        "hidden": run.get("hidden") is True,  # a record without the field is not hidden
    }


def _standing_decision(ledger, run: dict) -> str | None:
    """The ID of the start decision that carries the run's standing
    acceptance; None for a run without one."""
    if run.get("standing_acceptance") is not True:
        return None
    found = [d["id"] for d in ledger.query("Decision", run_id=run["id"], action="start_run")
             if d.get("standing_acceptance") is True]
    return found[0] if found else None


def cases(record: Record, pack_of: Callable[[dict], Pack | None]) -> dict:
    """The project's cases, running and completed, each newest first."""
    summaries = {"open": [], "ended": []}
    for run in reversed(record.ledger.query("Run")):  # the ledger keeps runs in creation order
        summaries[run["state"]].append(case_summary(record, run, pack_of(run)))
    return {"running": summaries["open"], "completed": summaries["ended"]}
