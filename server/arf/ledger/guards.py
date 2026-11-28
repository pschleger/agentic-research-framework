"""Attempt workflow: allowed transitions and their guards.

The guards depend only on the Ledger read operations (get, query), so any
backing store can reuse them. See docs/BRIEF.md, section 4.
"""
from __future__ import annotations

from typing import Any, Callable

from .interface import Actor, GuardError

# (from_state, to_state) -> guard name
TRANSITIONS: dict[tuple[str, str], str] = {
    ("open", "candidate"): "has_candidate_artifact",
    ("candidate", "in_review"): "referees_assigned",
    ("in_review", "open"): "reproduced_defect",
    ("in_review", "refuted"): "reproduced_defect",
    ("in_review", "verified"): "binding_rule",
    ("open", "known"): "prior_art_reference",
    ("open", "closed"): "reproducible_blocker",
    ("open", "expired"): "timebox_elapsed",
    ("verified", "accepted"): "human_owner_only",
}

# Signature verification hook: (checkrun_dict) -> bool. None means signatures
# are not required. A store that requires them passes a verifier function.
SignatureCheck = Callable[[dict[str, Any]], bool]


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GuardError(message)


def current_candidate(view, attempt: dict[str, Any]) -> dict[str, Any] | None:
    arts = view.query("Artifact", attempt_id=attempt["id"],
                      attempt_revision=attempt["revision"], kind="candidate")
    return arts[-1] if arts else None


def check(view, attempt: dict[str, Any], to_state: str, evidence: dict[str, Any],
          actor: Actor, signature_check: SignatureCheck | None = None) -> None:
    key = (attempt["state"], to_state)
    _require(key in TRANSITIONS, f"no transition {key[0]} -> {key[1]}")
    guard = TRANSITIONS[key]

    if guard == "has_candidate_artifact":
        art = current_candidate(view, attempt)
        _require(art is not None, "no candidate artifact for the current revision")
        _require(bool(art.get("replay_command")), "candidate artifact has no replay command")

    elif guard == "referees_assigned":
        _require(actor.role == "coordinator", "only the coordinator assigns referees")
        _require(bool(evidence.get("referees")), "no referees assigned")

    elif guard == "reproduced_defect":
        defects = view.query("Defect", attempt_id=attempt["id"],
                             attempt_revision=attempt["revision"])
        _require(any(d.get("reproduced") and d.get("minimal_trace") for d in defects),
                 "no reproduced defect with a minimal trace for the current revision")

    elif guard == "binding_rule":
        binding_rule(view, attempt, signature_check)

    elif guard == "prior_art_reference":
        _require(bool(evidence.get("source_ref")), "no prior-art source reference")

    elif guard == "reproducible_blocker":
        _require(bool(evidence.get("blocker_artifact")), "no reproducible blocker artifact")

    elif guard == "timebox_elapsed":
        _require(actor.role == "scheduler", "only the scheduler expires attempts")

    elif guard == "human_owner_only":
        _require(actor.role == "human_owner", "only the human owner accepts")


def binding_rule(view, attempt: dict[str, Any],
                 signature_check: SignatureCheck | None = None) -> None:
    """A passing CheckRun and the required Reviews must match the attempt as it
    stands now: revision, candidate digest, frozen checker, frozen baseline and
    fixtures, and a registered verifier."""
    run = view.get("Run", attempt["run_id"])
    target = view.get("Target", attempt["target_id"])
    _require(target["version"] == attempt["target_version"],
             "attempt refers to a target version that is not current")
    _require(bool(target.get("checker_hash")), "no checker frozen for this target version")
    authors = {view.get("Attempt", attempt["id"], r)["author"]
               for r in range(1, attempt["revision"] + 1)}
    _require(target.get("checker_author") not in authors,
             "the checker's author also produced this attempt (acceptance rule 3)")

    art = current_candidate(view, attempt)
    _require(art is not None, "no candidate artifact for the current revision")
    digest = art["sha256"]

    def bound(entity: dict[str, Any]) -> bool:
        return (entity["attempt_revision"] == attempt["revision"]
                and entity["candidate_sha256"] == digest)

    passing = [
        c for c in view.query("CheckRun", attempt_id=attempt["id"])
        if bound(c)
        and c["verdict"] == "accepted"
        and c["target_version"] == attempt["target_version"]
        and c["checker_hash"] == target["checker_hash"]
        and c["baseline_rev"] == run["baseline_rev"]
        and c["fixture_rev"] == run["fixture_rev"]
        and c["verifier_id"] in run["verifiers"]
        and (signature_check is None or signature_check(c))
    ]
    _require(bool(passing), "no passing CheckRun bound to the current revision, "
                            "candidate, frozen checker, baseline, fixtures and a registered verifier")

    reviews = [r for r in view.query("Review", attempt_id=attempt["id"])
               if bound(r) and r["result"] == "pass"]
    referees = {r["referee_id"] for r in reviews}
    _require(len(referees) >= run["required_reviews"],
             f"{len(referees)} passing reviews from distinct referees bound to the current "
             f"revision; {run['required_reviews']} required")
