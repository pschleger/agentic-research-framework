"""The role-facing ledger service.

One public method per tool in the design's tool table. Every method takes an
already-established Actor first and refuses, with GuardError, a role the tool
is not for. The service holds the only write path to the ledger: it runs the
checker itself, and acts as `SERVICE` for the steps no agent may take.
"""
from __future__ import annotations

import functools
import threading
from pathlib import Path
from typing import Any, Callable

from .ledger.interface import KINDS, MODES, Actor, GuardError
from .pack import Pack, PackError, load_pack

SERVICE = Actor("ledger-service", "service")

# Tool name -> roles it is for.
ENTITLED: dict[str, tuple[str, ...]] = {}


def tool(*roles: str) -> Callable:
    """Mark a method as a tool for `roles`. The call is refused for any other
    role, and runs under the service lock so guards and writes are atomic."""
    def decorate(method: Callable) -> Callable:
        ENTITLED[method.__name__] = roles

        @functools.wraps(method)
        def guarded(self: "LedgerService", actor: Actor, *args: Any, **kwargs: Any) -> Any:
            if not isinstance(actor, Actor) or actor.role not in roles:
                role = getattr(actor, "role", None)
                raise GuardError(f"{method.__name__} is not a tool for role {role!r}")
            with self._lock:
                return method(self, actor, *args, **kwargs)
        return guarded
    return decorate


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GuardError(message)


class LedgerService:
    def __init__(self, ledger, packs_root: str | Path) -> None:
        self.ledger = ledger
        self.packs_root = Path(packs_root)
        self._lock = threading.RLock()

    # ---- lookups ------------------------------------------------------
    def pack(self, name: str) -> Pack:
        _require(isinstance(name, str) and name not in ("", ".", "..")
                 and Path(name).name == name, f"{name!r} is not a pack name")
        try:
            return load_pack(self.packs_root / name)
        except PackError as exc:
            raise GuardError(f"pack {name!r} cannot be used: {exc}") from exc

    def _get(self, kind: str, entity_id: str) -> dict[str, Any]:
        try:
            return self.ledger.get(kind, entity_id)
        except KeyError as exc:
            raise GuardError(str(exc.args[0])) from exc

    def _run_pack(self, run: dict[str, Any]) -> Pack:
        return self.pack(run["pack"])

    def _held_attempt(self, actor: Actor, attempt_id: str) -> dict[str, Any]:
        """The attempt, if `actor` is the worker that holds it."""
        att = self._get("Attempt", attempt_id)
        _require(att["claimed_by"] == actor.id,
                 f"attempt {attempt_id} is not claimed by {actor.id}; call my_brief first")
        return att

    def _candidate(self, att: dict[str, Any]) -> dict[str, Any] | None:
        arts = self.ledger.query("Artifact", attempt_id=att["id"],
                                 attempt_revision=att["revision"], kind="candidate")
        return arts[-1] if arts else None

    # ---- human owner --------------------------------------------------
    @tool("human_owner")
    def start_run(self, actor: Actor, pack: str, tier: str, mode: str,
                  budget: dict | None = None, mode_locked: bool = False) -> dict:
        p = self.pack(pack)
        _require(tier in p.tiers(), f"pack {pack} has no tier {tier!r}")
        _require(mode in MODES, f"unknown mode {mode!r}; one of {', '.join(MODES)}")
        targets = self.ledger.query("Target", pack=p.name, version=p.target_version,
                                    role="scoring")
        if targets:
            target = targets[0]
        else:
            target_id = self.ledger.create("Target", {
                "pack": p.name, "version": p.target_version, "role": "scoring",
                "statement": p.statement, "claim_format": p.claim_format,
                "baseline_rev": p.baseline_rev}, actor)
            target = self.ledger.get("Target", target_id)
        run_id = self.ledger.create("Run", {
            "scoring_target_id": target["id"], "scoring_target_version": target["version"],
            "baseline_rev": target["baseline_rev"], "fixture_rev": p.fixture_rev(),
            "required_reviews": p.required_reviews_for(tier), "pack": p.name,
            "pack_hash": p.content_hash(), "tier": tier, "mode": mode,
            "mode_locked": bool(mode_locked), "budget": budget,
            "mode_history": [{"mode": mode, "by": actor.id}]}, actor)
        return {"run_id": run_id, "target_id": target["id"],
                "checker_frozen": bool(target["checker_hash"])}

    @tool("human_owner")
    def set_mode(self, actor: Actor, run_id: str, mode: str) -> None:
        run = self._get("Run", run_id)
        _require(mode in MODES, f"unknown mode {mode!r}; one of {', '.join(MODES)}")
        history = run["mode_history"] + [{"mode": mode, "by": actor.id}]
        self.ledger.update("Run", run_id, {"mode": mode, "mode_history": history}, actor)

    # ---- coordinator --------------------------------------------------
    @tool("coordinator")
    def run_state(self, actor: Actor, run_id: str) -> dict:
        run = self._get("Run", run_id)
        targets = [self.ledger.get("Target", run["scoring_target_id"])]
        targets += self.ledger.query("Target", run_id=run_id)
        attempts = self.ledger.query("Attempt", run_id=run_id)
        return {
            "run": run_id, "mode": run["mode"], "budget": run.get("budget"),
            "targets": [{"id": t["id"], "role": t["role"], "version": t["version"],
                         "state": t["state"], "statement": t["statement"],
                         "checker_frozen": bool(t["checker_hash"])} for t in targets],
            "attempts": [{"id": a["id"], "instance": a["instance"], "route": a["route"],
                          "state": a["state"], "revision": a["revision"]} for a in attempts],
            "best": self._best(run, attempts),
        }

    def _best(self, run: dict[str, Any], attempts: list[dict[str, Any]]) -> dict[str, dict]:
        return {}

    @tool("coordinator", "referee")
    def query(self, actor: Actor, kind: str, fields: list[str], **filters: Any) -> list[dict]:
        _require(kind in KINDS, f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
        rows = self.ledger.query(kind, **filters)
        return [{"id": row["id"], **{f: row.get(f) for f in fields}} for row in rows]

    @tool("coordinator")
    def open_attempt(self, actor: Actor, run_id: str, instance: str, route: str, brief: str,
                     target_id: str | None = None) -> str:
        run = self._get("Run", run_id)
        pack = self._run_pack(run)
        _require(instance in {i.id for i in pack.instances(run["tier"])},
                 f"instance {instance!r} is not in tier {run['tier']} of pack {pack.name}")
        target = self._get("Target", target_id or run["scoring_target_id"])
        _require(target["id"] == run["scoring_target_id"] or target.get("run_id") == run_id,
                 f"target {target['id']} does not belong to run {run_id}")
        attempt_id = self.ledger.create("Attempt", {
            "run_id": run_id, "target_id": target["id"], "target_version": target["version"],
            "instance": instance, "route": route, "claim": "", "brief": brief}, actor)
        self.log_message(run_id, actor.id, attempt_id, brief.encode("utf-8"))
        return attempt_id

    @tool("coordinator")
    def close_attempt(self, actor: Actor, attempt_id: str, to: str, evidence: dict) -> str:
        _require(to in ("closed", "known", "refuted"),
                 "close_attempt moves an attempt to closed, known or refuted")
        self._get("Attempt", attempt_id)
        return self.ledger.transition(attempt_id, to, evidence, actor)

    @tool("coordinator")
    def assign_revision(self, actor: Actor, attempt_id: str) -> None:
        self._get("Attempt", attempt_id)
        self.ledger.release_attempt(attempt_id, actor)

    @tool("coordinator", "human_owner")
    def usage(self, actor: Actor, run_id: str) -> dict:
        self._get("Run", run_id)
        tokens: dict[str, dict[str, int]] = {}
        wall: dict[str, float] = {}
        for u in self.ledger.query("Usage", run_id=run_id):
            by_type = tokens.setdefault(u["role"], {})
            for kind, count in u["tokens"].items():
                by_type[kind] = by_type.get(kind, 0) + count
            wall[u["role"]] = wall.get(u["role"], 0.0) + u.get("wall_clock_s", 0.0)
        return {"tokens": tokens, "wall_clock_s": wall}

    # ---- worker -------------------------------------------------------
    @tool("worker")
    def my_brief(self, actor: Actor, attempt_id: str) -> dict:
        att = self._get("Attempt", attempt_id)
        if att["claimed_by"] != actor.id:
            self.ledger.claim_attempt(attempt_id, actor)
            att = self.ledger.get("Attempt", attempt_id)
        inst = self._run_pack(self.ledger.get("Run", att["run_id"])).instance(att["instance"])
        return {"attempt_id": attempt_id, "instance": att["instance"], "params": inst.params,
                "starting": str(inst.starting) if inst.starting else None,
                "route": att["route"], "brief": att.get("brief", ""), "claim": att["claim"],
                "revision": att["revision"]}

    @tool("worker")
    def submit_candidate(self, actor: Actor, attempt_id: str, data: bytes, claim: str,
                         replay_command: str, notes: str = "") -> dict:
        att = self._held_attempt(actor, attempt_id)
        _require(att["state"] == "open",
                 f"attempt {attempt_id} is {att['state']}; only an open attempt takes a candidate")
        _require(isinstance(data, (bytes, bytearray)), "the candidate must be bytes")
        _require(bool(replay_command), "a candidate needs a replay command")
        text = {"claim": claim, "notes": notes}
        if self._candidate(att) is not None or att["author"] != actor.id:
            revision = self.ledger.revise(attempt_id, text, actor)
        else:
            self.ledger.update("Attempt", attempt_id, text, actor)
            revision = att["revision"]
        digest = self.ledger.put_artifact(bytes(data))
        self.ledger.create("Artifact", {
            "attempt_id": attempt_id, "attempt_revision": revision, "kind": "candidate",
            "sha256": digest, "size": len(data), "replay_command": replay_command}, actor)
        self.ledger.transition(attempt_id, "candidate", {}, actor)
        return {"revision": revision, "sha256": digest}

    @tool("worker")
    def close_route(self, actor: Actor, attempt_id: str, blocker: str,
                    artifact: bytes | None = None) -> str:
        att = self._held_attempt(actor, attempt_id)
        _require(att["state"] == "open",
                 f"attempt {attempt_id} is {att['state']}; only an open attempt can be closed")
        _require(bool(blocker), "closing a route needs the blocker stated")
        digest = self.ledger.put_artifact(
            bytes(artifact) if artifact is not None else blocker.encode("utf-8"))
        self.ledger.create("Artifact", {
            "attempt_id": attempt_id, "attempt_revision": att["revision"], "kind": "blocker",
            "sha256": digest}, actor)
        return self.ledger.transition(
            attempt_id, "closed", {"blocker": blocker, "blocker_artifact": digest}, actor)

    # ---- service internals --------------------------------------------
    def log_message(self, run_id: str, sender: str, recipient: str, content: bytes) -> str:
        with self._lock:
            digest = self.ledger.put_artifact(content)
            return self.ledger.create("Message", {
                "run_id": run_id, "sender": sender, "recipient": recipient,
                "content_sha256": digest}, SERVICE)

    def record_usage(self, run_id: str, agent_id: str, role: str, tokens: dict,
                     wall_clock_s: float, attempt_id: str | None = None) -> str:
        with self._lock:
            return self.ledger.create("Usage", {
                "run_id": run_id, "agent_id": agent_id, "role": role, "tokens": tokens,
                "wall_clock_s": wall_clock_s, "attempt_id": attempt_id}, SERVICE)
