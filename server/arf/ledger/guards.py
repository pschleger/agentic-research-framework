"""Attempt workflow: allowed transitions and their guards; and what a run's
units may do.

The guards depend only on the Ledger read operations (get, query), so any
backing store can reuse them. See docs/BRIEF.md, section 4.
"""
from __future__ import annotations

from typing import Any

from .interface import UNIT_STATES, Actor, GuardError

# (from_state, to_state) -> guard name
TRANSITIONS: dict[tuple[str, str], str] = {
    ("open", "candidate"): "has_candidate_artifact",
    ("candidate", "in_review"): "review_started",
    ("in_review", "open"): "check_failed_or_defect",
    ("in_review", "refuted"): "refuted_by_coordinator",
    ("in_review", "verified"): "binding_rule",
    ("open", "known"): "prior_art_reference",
    ("open", "closed"): "reproducible_blocker",
    ("open", "expired"): "timebox_elapsed",
    # A defect reproduced after verification: the attempt leaves verified as
    # it could have left review.
    ("verified", "open"): "check_failed_or_defect",
    ("verified", "refuted"): "refuted_by_coordinator",
    # The owner accepts a result by their decision, or the service under the
    # owner's standing decision for the run (see `standing_decision`).
    ("verified", "accepted"): "owner_or_standing_decision",
}


# A unit's state changes: (from, to). A held unit settles; a lapsed unit's
# verified result may still be published, or its publish step may say that
# the unit was settled elsewhere, which withdraws it.
UNIT_CHANGES = {("held", state) for state in UNIT_STATES if state != "held"} | {
    ("lapsed", "published"), ("lapsed", "withdrawn")}


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GuardError(message)


def check_new_unit(view, fields: dict[str, Any]) -> None:
    """A unit is taken held, by a run that holds no other unit and has not
    taken this one before."""
    _require(fields["state"] == "held", "a unit is recorded held when it is taken")
    for other in view.query("Unit", run_id=fields["run_id"]):
        _require(other["state"] != "held",
                 f"run {fields['run_id']} holds unit {other['unit']}; a run holds one unit "
                 "at a time")
        _require(other["unit"] != fields["unit"],
                 f"run {fields['run_id']} already took unit {fields['unit']}")


def check_unit_change(unit: dict[str, Any], changes: dict[str, Any]) -> None:
    """A unit's state moves only as UNIT_CHANGES allow."""
    if "state" not in changes:
        return
    if changes["state"] not in UNIT_STATES:
        raise ValueError(f"unknown unit state {changes['state']!r}")
    _require((unit["state"], changes["state"]) in UNIT_CHANGES,
             f"unit {unit['unit']} is {unit['state']}; it does not become {changes['state']}")


def current_candidate(view, attempt: dict[str, Any]) -> dict[str, Any] | None:
    arts = view.query("Artifact", attempt_id=attempt["id"],
                      attempt_revision=attempt["revision"], kind="candidate")
    return arts[-1] if arts else None


def attempt_authors(view, attempt: dict[str, Any]) -> set[str]:
    """The author of every revision of an attempt."""
    authors = {view.get("Attempt", attempt["id"], r)["author"]
               for r in range(1, attempt["revision"] + 1)}
    return authors - {None}


def has_reproduced_defect(view, attempt: dict[str, Any]) -> bool:
    defects = view.query("Defect", attempt_id=attempt["id"],
                         attempt_revision=attempt["revision"])
    return any(d.get("reproduced") and d.get("minimal_trace") for d in defects)


def bound_to_current(view, attempt: dict[str, Any], entity: dict[str, Any]) -> bool:
    """Whether a CheckRun or Review refers to the attempt's current revision
    and the digest of its current candidate."""
    art = current_candidate(view, attempt)
    return (art is not None
            and entity["attempt_revision"] == attempt["revision"]
            and entity["candidate_sha256"] == art["sha256"])


def best_verified(view, run: dict[str, Any], lower: bool) -> dict[str, dict]:
    """The best verified score per instance on the run's scoring target: for
    each instance, the attempt (verified or accepted) whose accepted check of
    its current revision scored best, lower scores being better when `lower`
    and higher ones otherwise."""
    best: dict[str, dict] = {}
    for att in view.query("Attempt", run_id=run["id"]):
        if (att["state"] not in ("verified", "accepted")
                or att["target_id"] != run["scoring_target_id"]):
            continue
        scores = [c["score"] for c in view.query("CheckRun", attempt_id=att["id"])
                  if c["verdict"] == "accepted" and c.get("score") is not None
                  and bound_to_current(view, att, c)]
        if not scores:
            continue
        score = min(scores) if lower else max(scores)
        held = best.get(att["instance"])
        if held is None or (score < held["score"] if lower else score > held["score"]):
            best[att["instance"]] = {"attempt_id": att["id"], "score": score}
    return best


def _holds_or_coordinates(attempt: dict[str, Any], actor: Actor) -> bool:
    return actor.role == "coordinator" or (
        actor.role == "worker" and actor.id == attempt.get("claimed_by"))


def check(view, attempt: dict[str, Any], to_state: str, evidence: dict[str, Any],
          actor: Actor) -> None:
    key = (attempt["state"], to_state)
    _require(key in TRANSITIONS, f"no transition {key[0]} -> {key[1]}")
    guard = TRANSITIONS[key]

    if guard == "has_candidate_artifact":
        _require(actor.role == "worker" and actor.id == attempt.get("claimed_by"),
                 "only the worker that holds the attempt submits it")
        art = current_candidate(view, attempt)
        _require(art is not None, "no candidate artifact for the current revision")
        _require(bool(art.get("replay_command")), "candidate artifact has no replay command")

    elif guard == "review_started":
        if actor.role == "service":
            run = view.get("Run", attempt["run_id"])
            _require(run["required_reviews"] == 0,
                     "this run requires reviews; the coordinator assigns referees")
        else:
            _require(actor.role == "coordinator", "only the coordinator assigns referees")
            _require(bool(evidence.get("referees") or evidence.get("review_slots")),
                     "no referees assigned")

    elif guard == "check_failed_or_defect":
        _require(actor.role == "service",
                 "only the ledger service reopens an attempt in review or verified")
        failed = any(bound_to_current(view, attempt, c) and c["verdict"] != "accepted"
                     for c in view.query("CheckRun", attempt_id=attempt["id"]))
        _require(failed or has_reproduced_defect(view, attempt),
                 "no failed check and no reproduced defect for the current revision")

    elif guard == "refuted_by_coordinator":
        _require(actor.role == "coordinator", "only the coordinator refutes an attempt")
        _require(has_reproduced_defect(view, attempt),
                 "no reproduced defect with a minimal trace for the current revision")

    elif guard == "binding_rule":
        binding_rule(view, attempt)

    elif guard == "prior_art_reference":
        _require(_holds_or_coordinates(attempt, actor),
                 "only the coordinator or the worker that holds the attempt closes it")
        _require(bool(evidence.get("source_ref")), "no prior-art source reference")

    elif guard == "reproducible_blocker":
        _require(_holds_or_coordinates(attempt, actor),
                 "only the coordinator or the worker that holds the attempt closes it")
        _require(bool(evidence.get("blocker_artifact")), "no reproducible blocker artifact")

    elif guard == "timebox_elapsed":
        _require(actor.role == "service", "only the ledger service expires attempts")

    elif guard == "owner_or_standing_decision":
        if actor.role == "service":
            standing_decision(view, attempt, evidence)
        else:
            _require(actor.role == "human_owner", "only the human owner accepts, or the ledger "
                                                  "service under the owner's standing decision")
        one_result_per_unit(view, attempt)
        target = view.get("Target", attempt["target_id"])
        _require(target["role"] != "branch" or bool(target.get("approved_by")),
                 "the branch target has not been approved by the human owner")
        _require(not has_reproduced_defect(view, attempt),
                 "a reproduced defect stands against the current revision; the coordinator "
                 "refutes the attempt or frees it for revision")


def standing_decision(view, attempt: dict[str, Any], evidence: dict[str, Any]) -> None:
    """The service accepts a result only under the owner's standing decision:
    its run carries a standing acceptance, the result is on the run's scoring
    target, the evidence names the decision that started the run with it,
    and the unit the attempt works on, if any, is held or lapsed."""
    run = view.get("Run", attempt["run_id"])
    _require(run.get("standing_acceptance") is True,
             f"run {run['id']} has no standing acceptance; the owner accepts each result")
    _require(attempt["target_id"] == run["scoring_target_id"],
             "a standing acceptance covers results on the run's scoring target only; a branch "
             "target's result is the owner's to accept")
    decision_id = evidence.get("standing_decision")
    try:
        decision = view.get("Decision", decision_id)
    except (KeyError, TypeError):
        decision = None
    _require(decision is not None and decision["action"] == "start_run"
             and decision["run_id"] == run["id"] and decision.get("standing_acceptance") is True
             and decision["created_by"]["role"] == "human_owner",
             f"the evidence does not name the decision that started run {run['id']} with its "
             "standing acceptance")
    for unit in view.query("Unit", run_id=run["id"], unit=attempt["instance"]):
        _require(unit["state"] in ("held", "lapsed"),
                 f"unit {unit['unit']} is {unit['state']}; a result is accepted under the "
                 "standing acceptance only on a held or lapsed unit")


def accepted_on_unit(view, run_id: str, unit_id: str) -> dict[str, Any] | None:
    """The attempt of the run accepted on its scoring target for `unit_id`,
    for a unit the run took from its source; None when there is none."""
    if not view.query("Unit", run_id=run_id, unit=unit_id):
        return None
    run = view.get("Run", run_id)
    for att in view.query("Attempt", run_id=run_id, instance=unit_id, state="accepted"):
        if att["target_id"] == run["scoring_target_id"]:
            return att
    return None


def one_result_per_unit(view, attempt: dict[str, Any]) -> None:
    """A unit a run took has one accepted result on the run's scoring target,
    whoever accepts it."""
    run = view.get("Run", attempt["run_id"])
    if attempt["target_id"] != run["scoring_target_id"]:
        return
    other = accepted_on_unit(view, run["id"], attempt["instance"])
    _require(other is None or other["id"] == attempt["id"],
             f"unit {attempt['instance']} has an accepted result (attempt {other and other['id']}); "
             "a unit takes one accepted result")


def binding_rule(view, attempt: dict[str, Any]) -> None:
    """A passing CheckRun and the required Reviews must match the attempt as it
    stands now: revision, candidate digest, frozen checker, frozen baseline and
    fixtures. The CheckRun must be the ledger service's own, and no reproduced
    defect may stand against the current revision."""
    run = view.get("Run", attempt["run_id"])
    target = view.get("Target", attempt["target_id"])
    _require(target["version"] == attempt["target_version"],
             "attempt refers to a target version that is not current")
    _require(bool(target.get("checker_hash")), "no checker frozen for this target version")
    checker = view.get("Checker", target["checker_id"])
    _require(not (attempt_authors(view, attempt) & set(checker["authors"])),
             "an author of the checker also produced this attempt (acceptance rule 3)")
    _require(current_candidate(view, attempt) is not None,
             "no candidate artifact for the current revision")
    _require(not has_reproduced_defect(view, attempt),
             "a reproduced defect stands against the current revision")

    passing = [
        c for c in view.query("CheckRun", attempt_id=attempt["id"])
        if bound_to_current(view, attempt, c)
        and c["verdict"] == "accepted"
        and c["created_by"]["role"] == "service"
        and c["target_version"] == attempt["target_version"]
        and c["checker_hash"] == target["checker_hash"]
        and c["baseline_rev"] == run["baseline_rev"]
        and c["fixture_rev"] == run["fixture_rev"]
    ]
    _require(bool(passing), "no passing CheckRun by the ledger service bound to the current "
                            "revision, candidate, frozen checker, baseline and fixtures")

    referees = {r["referee_id"] for r in view.query("Review", attempt_id=attempt["id"])
                if bound_to_current(view, attempt, r) and r["result"] == "pass"}
    _require(len(referees) >= run["required_reviews"],
             f"{len(referees)} passing reviews from distinct referees bound to the current "
             f"revision; {run['required_reviews']} required")
