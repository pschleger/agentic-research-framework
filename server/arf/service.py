"""The role-facing ledger service.

One public method per tool in the design's tool table. Every method takes an
already-established Actor first and refuses, with GuardError, a role the tool
is not for. The service holds the only write path to the ledger: it runs the
checker itself, and acts as `SERVICE` for the steps no agent may take.
"""
from __future__ import annotations

import contextlib
import functools
import hashlib
import inspect
import json
import logging
import math
import shutil
import tempfile
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterator, Mapping, Sequence

from . import command, figures, publish, removal, units
from .holdings import artifact_hashes
from . import version as arf_version
from .ledger.interface import KINDS, MODES, Actor, GuardError
from .crosscheck import cross_check
from .ledger import guards
from .pack import (Branch, Pack, PackError, load_branch, load_pack, placeholders,
                   tree_hash)
from .report import write as write_report
from .selftest import run_fixtures
from .verifier import CheckerTampered, CheckOutcome, run_check, run_reproduce

SERVICE = Actor("ledger-service", "service")

log = logging.getLogger(__name__)

# What a referee may query. Reviews, defects and review slots would reveal a
# peer's verdict or identity.
REFEREE_KINDS = ("Attempt", "Artifact", "CheckRun", "Target")
REFEREE_ARTIFACT_KINDS = ("candidate", "check_output")

# What the worker of an attempt may open: its own work, the checker's output,
# and the trace and reproduction of a defect filed against it.
WORKER_ARTIFACT_KINDS = ("candidate", "check_output", "self_check_output", "blocker",
                         "defect_trace", "reproduce_output")

# Why a call on a closed service is refused.
CLOSED = ("the record this call reached has been closed and is opened again for the next call; "
          "nothing was changed. Call again")

RELATIONS = ("special_case", "weaker_claim", "generalization", "related_question")

# Tool name -> roles it is for.
ENTITLED: dict[str, tuple[str, ...]] = {}
# Tool name -> the argument naming what it changes, for a tool that changes
# a run's record.
CHANGES: dict[str, str] = {}

# The argument that names what a changing tool works on, and its kind.
CONCERNS = {"run_id": "Run", "attempt_id": "Attempt", "target_id": "Target"}


def tool(*roles: str, changes: str | None = None, waits: bool = False) -> Callable:
    """Mark a method as a tool for `roles`. The call is refused for any other
    role, and runs under the service lock so guards and writes are atomic.
    `changes` names the argument (`run_id`, `attempt_id` or `target_id`) of
    a tool that changes a run's record: the call is refused once that run
    has ended. A tool that `waits` on a program outside the service runs
    without the lock once these checks are made, and takes the lock itself
    around what it reads and writes, so other calls go on while it waits."""
    def decorate(method: Callable) -> Callable:
        ENTITLED[method.__name__] = roles
        if changes is not None:
            CHANGES[method.__name__] = changes
        signature = inspect.signature(method)

        @functools.wraps(method)
        def guarded(self: "LedgerService", actor: Actor, *args: Any, **kwargs: Any) -> Any:
            if not isinstance(actor, Actor) or actor.role not in roles:
                role = getattr(actor, "role", None)
                raise GuardError(f"{method.__name__} is not a tool for role {role!r}")
            with self._lock:
                self._still_serving()
                if changes is not None:
                    try:
                        named = signature.bind_partial(self, actor, *args, **kwargs).arguments
                    except TypeError:
                        named = {}
                    run = self._run_concerned(changes, named.get(changes))
                    if run is not None:
                        _still_open(run)
                if not waits:
                    return method(self, actor, *args, **kwargs)
            return method(self, actor, *args, **kwargs)
        return guarded
    return decorate


def _require(condition: bool, message: str) -> None:
    if not condition:
        raise GuardError(message)


def _unmet(outcome: command.Outcome) -> str | None:
    """Why a precondition's outcome does not meet it (it must exit 0 with one
    JSON object); None when it does."""
    if outcome.exit != 0 or outcome.problem:
        return outcome.problem or f"it exited {outcome.exit}"
    return None


def ask_the_owner(action: str) -> str:
    """Why an owner action without the owner's decision is refused, and what
    to do instead."""
    return (f"{action} is the owner's to decide: ask the owner first. Put the question to "
            "them in plain language, with what they need to decide it, and pass it as "
            "decision: question, answer (their reply exactly as given: the option they "
            "chose, or their own words), shown (what they were shown) and, when you offered "
            "choices, options (each choice as a string, in the order offered)")


def _decision_given(action: str, decision: Any) -> None:
    """Refuse an owner action that does not carry the owner's decision: the
    question put to them and their reply, with the options offered, if any,
    as a list of strings."""
    _require(isinstance(decision, Mapping)
             and all(isinstance(decision.get(key), str) and decision[key]
                     for key in ("question", "answer")),
             ask_the_owner(action))
    _require(isinstance(decision.get("shown", ""), str),
             "a decision's shown is the text the owner was shown")
    options = decision.get("options", [])
    _require(isinstance(options, list) and all(isinstance(o, str) for o in options),
             ask_the_owner(action))


def _still_open(run: dict[str, Any]) -> None:
    _require(run["state"] == "open",
             f"run {run['id']} has ended; its record can still be read, and further work "
             "belongs to a new run")


@dataclass(frozen=True)
class _Check:
    """A check about to run outside the lock: what it is (`check`, for
    request_check, or `self_check`, by the worker `by`), what it is about (the
    attempt, its run, state, revision and candidate, the target and its
    frozen checker), and what running it needs."""
    kind: str
    by: str | None
    attempt_id: str
    run_id: str
    state: str
    revision: int
    candidate_sha256: str | None
    candidate: bytes
    target_id: str
    checker_id: str | None
    checker_hash: str | None
    pack: Pack
    checker: dict[str, Any]
    path: Path
    params: dict[str, Any]
    heldout: Path | None
    workspace: Path | None
    timeout: float
    instance: str


class LedgerService:
    """`packs` is the service's PackRegistry. `project_dir` is the directory a
    relative branch definition path is taken from."""

    def __init__(self, ledger, packs, clock: Callable[[], float] = time.time,
                 project_dir: Path | None = None) -> None:
        self.ledger = ledger
        self.clock = clock
        self.packs = packs
        self.project_dir = project_dir
        self.check_timeout = 600.0
        self._lock = threading.RLock()
        self._closed = False
        # The runs whose source or publish step is running a command, and what
        # it is doing (see arf.units): one command at a time runs for a run.
        # The runs a check is running for, and the attempt it checks (see
        # `_claim_check`): one check at a time runs in the service, beside a
        # beat but beside no other command of its run's source or publish
        # step. `_source_free` is notified each time a command or a check ends.
        self._unit_calls: dict[str, str] = {}
        self._checking: dict[str, str] = {}
        self._source_free = threading.Condition(self._lock)
        # When this service last beat each held unit (by record ID), the
        # lease's end the unit's last beat gave, and how many of its beats in
        # a row failed, with why the last did. None of it is recorded.
        self._beaten: dict[str, float] = {}
        self._lease_ends: dict[str, str] = {}
        self._beat_failures: dict[str, tuple[int, str]] = {}

    # ---- closing ------------------------------------------------------
    @contextlib.contextmanager
    def held(self) -> Iterator[None]:
        """Hold the service: no call runs on it until the block ends, and a
        call under way ends first. Not a tool."""
        with self._lock:
            yield

    @contextlib.contextmanager
    def _serving(self) -> Iterator[None]:
        """Hold the lock, for a service that is not closed."""
        with self._lock:
            self._still_serving()
            yield

    def close(self) -> None:
        """Close the service for good: every later call is refused with
        GuardError and changes nothing. The project closes it when the record
        is replaced under it. Not a tool."""
        with self._lock:
            self._closed = True

    def _still_serving(self) -> None:
        _require(not self._closed, CLOSED)

    def _forget(self, unit_record_id: str) -> None:
        """Drop what this service keeps in memory of a unit that has settled."""
        self._beaten.pop(unit_record_id, None)
        self._lease_ends.pop(unit_record_id, None)
        self._beat_failures.pop(unit_record_id, None)

    def _source_done(self, run_id: str) -> None:
        """Mark the command a run's source or publish step was running as
        ended, and wake any call waiting to run one."""
        with self._lock:
            self._unit_calls.pop(run_id, None)
            self._source_free.notify_all()

    def _claim_check(self, run_id: str, attempt_id: str) -> None:
        """Hold the service's check for a check of `attempt_id` in run
        `run_id`, once no other check runs and no command of the run's source
        but a beat, and no publish step of the run, is running. Refused at once
        while a check of the same attempt runs. Call under the lock, which
        waiting lets go of."""
        while True:
            _require(self._checking.get(run_id) != attempt_id,
                     f"a check of attempt {attempt_id} is running; its answer says how the "
                     "attempt stands")
            if not self._checking and self._unit_calls.get(run_id) in (None, units.KEEPING):
                break
            self._source_free.wait(1.0)
            self._still_serving()
        self._checking[run_id] = attempt_id

    def _check_done(self, run_id: str) -> None:
        """Let go of the check `_claim_check` held, and wake any call waiting
        for it."""
        with self._lock:
            self._checking.pop(run_id, None)
            self._source_free.notify_all()

    def _still_open_for(self, argument: str, entity_id: Any) -> None:
        """Refuse, as the tool decorator does, a change to a run that has
        ended, for a tool that took the lock itself (`waits`)."""
        run = self._run_concerned(argument, entity_id)
        if run is not None:
            _still_open(run)

    # ---- lookups ------------------------------------------------------
    def pack(self, name: str) -> Pack:
        """The current registered copy of a pack."""
        _require(isinstance(name, str) and name not in ("", ".", "..")
                 and Path(name).name == name, f"{name!r} is not a pack name")
        try:
            return self.packs.current(name)
        except KeyError as exc:
            raise GuardError(f"no pack named {name!r} is registered") from exc
        except PackError as exc:
            raise GuardError(f"pack {name!r} cannot be used: {exc}") from exc

    def _in_project(self, name: str, pack: Pack, path: Path) -> Path:
        """Where a file of the pack copy lies in the project the pack was
        registered from. Agents read the specification and fixtures there."""
        return self.packs.source(name) / path.relative_to(pack.root)

    def _run_concerned(self, argument: str, entity_id: Any) -> dict[str, Any] | None:
        """The run whose record a call changes, from the ID it is given: the
        run, an attempt's run, or a branch target's run. None for a scoring
        target, which belongs to no run, and for an ID that names nothing."""
        try:
            record = self.ledger.get(CONCERNS[argument], entity_id)
            run_id = record["id"] if argument == "run_id" else record.get("run_id")
            return self.ledger.get("Run", run_id) if run_id is not None else None
        except (KeyError, TypeError):
            return None

    def open_run_changed(self, tool: str, args: Mapping[str, Any]) -> str | None:
        """The open run whose record a call of `tool` with `args` would
        change: the run it names, or the run of the attempt or branch target
        it names. None for a tool that changes no run's record, and when the
        arguments name no open run."""
        with self._lock:
            self._still_serving()
            argument = CHANGES.get(tool)
            if argument is None or not isinstance(args.get(argument), str):
                return None
            run = self._run_concerned(argument, args[argument])
        return run["id"] if run is not None and run["state"] == "open" else None

    def _get(self, kind: str, entity_id: str) -> dict[str, Any]:
        try:
            return self.ledger.get(kind, entity_id)
        except KeyError as exc:
            raise GuardError(str(exc.args[0])) from exc

    def _run_pack(self, run: dict[str, Any]) -> Pack:
        """The pack copy the run started with."""
        try:
            return self.packs.at(run["pack"], run["pack_hash"])
        except (KeyError, PackError) as exc:
            raise GuardError(f"the pack copy {run['pack_hash']} that run {run['id']} started "
                             f"with cannot be used: {exc}") from exc

    def _frozen_pack(self, run: dict[str, Any]) -> Pack:
        """The run's pack copy, for executing anything that decides a verdict.
        Every file of it must be as it was when the run started: the exit-code
        map, instance parameters and commands are part of the check as much as
        the checker file is."""
        pack = self._run_pack(run)
        actual = pack.tree_hash()
        _require(actual == run["pack_hash"],
                 f"the pack copy for run {run['id']} has changed since the run started: "
                 f"its tree hash is {actual}, not the recorded {run['pack_hash']}")
        return pack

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
    def _record_decision(self, actor: Actor, action: str, decision: Mapping[str, Any],
                         run_id: str | None, subject: str, **taken: Any) -> str:
        """Record the owner's decision on which `action` was taken on `subject`,
        with anything else the action did (`taken`). It is written once the
        action has succeeded, in the same call, so a refused action leaves no
        decision behind."""
        return self.ledger.create("Decision", {
            "run_id": run_id, "action": action, "question": decision["question"],
            "answer": decision["answer"], "shown": decision.get("shown", ""),
            **({"options": list(decision["options"])} if "options" in decision else {}),
            "subject": subject, **taken}, actor)

    def _run_of(self, target: dict[str, Any]) -> str | None:
        """The run a decision on `target` is taken in: a branch target's own
        run, or the latest open run on a scoring target."""
        if target["role"] == "branch":
            return target["run_id"]
        runs = self.ledger.query("Run", scoring_target_id=target["id"])
        open_runs = [r for r in runs if r["state"] == "open"]
        return (open_runs or runs or [{"id": None}])[-1]["id"]

    @tool("human_owner", waits=True)
    def start_run(self, actor: Actor, pack: str, tier: str, mode: str, decision: dict,
                  budget: dict | None = None, mode_locked: bool = False,
                  standing_acceptance: bool = False) -> dict:
        """Start a run on the pack as it now is in the project. Its current copy
        is registered and the run checks against that copy. A checker the pack
        ships is adopted when its fixtures pass. With `standing_acceptance`,
        for a pack that permits it, the owner's decision to start the run also
        accepts each result the service's check verifies on the run's scoring
        target: the Run and the Decision carry `standing_acceptance: true`.
        The pack's precondition runs outside the lock; nothing is recorded
        when it is not met, or when the pack changed while it ran."""
        _decision_given("start_run", decision)
        _require(type(standing_acceptance) is bool, "standing_acceptance is true or false")
        with self._serving():
            checked = self._startable(pack, tier, mode, standing_acceptance)
            before = checked.tree_hash()
        precondition = self._precondition(checked)
        with self._serving():
            p = self._startable(pack, tier, mode, standing_acceptance)
            _require(p.tree_hash() == before,
                     f"pack {pack} changed while its precondition ran; nothing was recorded. "
                     "Start the run again")
            return self._start(actor, p, tier, mode, decision, budget, mode_locked,
                               standing_acceptance, precondition)

    def _startable(self, pack: str, tier: str, mode: str, standing_acceptance: bool) -> Pack:
        """The project's copy of the pack, once a run of it may start at the
        tier and mode. Call under the lock."""
        p = self._project_pack(pack)
        _require(not standing_acceptance or p.standing_acceptance,
                 f"pack {pack} does not permit a standing acceptance ([acceptance] standing = "
                 "true); the owner accepts each result of its runs")
        _require(tier in p.tiers(), f"pack {pack} has no tier {tier!r}")
        _require(mode in MODES, f"unknown mode {mode!r}; one of {', '.join(MODES)}")
        changed = self._frozen_meaning_changes(p)
        _require(changed is None, str(changed))
        return p

    def _start(self, actor: Actor, p: Pack, tier: str, mode: str, decision: dict,
               budget: dict | None, mode_locked: bool, standing_acceptance: bool,
               precondition: dict | None) -> dict:
        """Register the pack's copy and record the run and the decision. Call
        under the lock."""
        standing = {"standing_acceptance": True} if standing_acceptance else {}
        p = self._register(p)
        target = self._scoring_target(p, actor)
        adopted, problem = self._adopt_shipped(p, target, actor)
        target = self.ledger.get("Target", target["id"])
        run_id = self.ledger.create("Run", {
            "scoring_target_id": target["id"], "scoring_target_version": target["version"],
            "baseline_rev": target["baseline_rev"], "fixture_rev": p.fixture_rev(),
            "required_reviews": p.required_reviews_for(tier), "pack": p.name,
            "pack_hash": p.tree_hash(), "tier": tier, "mode": mode, "state": "open",
            "mode_locked": bool(mode_locked), "budget": budget,
            "mode_history": [{"mode": mode, "by": actor.id}],
            **({} if precondition is None else {"precondition": precondition}),
            **standing}, actor)
        out = {"run_id": run_id, "target_id": target["id"],
               "checker_frozen": bool(target["checker_hash"]),
               "shipped_checker_adopted": adopted is not None}
        if problem:
            out["shipped_checker_problem"] = problem
        # The record names the checker this decision froze, when it froze one.
        froze = {"shipped_checker_adopted": adopted} if adopted is not None else {}
        out["decision_id"] = self._record_decision(actor, "start_run", decision, run_id, run_id,
                                                   **froze, **standing)
        return {**out, **standing}

    def workspace_of(self, pack: Pack) -> Path | None:
        """The directory of the pack's workspace under the project directory,
        or None for a pack without one. A path that resolves outside the
        project directory, through a symbolic link, is refused."""
        if pack.workspace is None:
            return None
        _require(self.project_dir is not None,
                 f"pack {pack.name} has a workspace, which needs a project directory")
        project = Path(self.project_dir).resolve()
        path = (project / pack.workspace.path).resolve()
        _require(path.is_relative_to(project),
                 f"the workspace of pack {pack.name}, {project / pack.workspace.path}, "
                 f"resolves to {path}, which is outside the project directory {project}")
        return path

    def _precondition(self, pack: Pack) -> dict | None:
        """Run the pack's precondition and return its answer; None for a pack
        without one. A precondition that does not exit 0 with one JSON object
        refuses with its output."""
        outcome = self._run_precondition(pack)
        if outcome is None:
            return None
        why = _unmet(outcome)
        if why is not None:
            raise GuardError(f"the precondition of pack {pack.name} is not met ({why}); "
                             f"its output: {outcome.output}")
        return outcome.answer

    def _run_precondition(self, pack: Pack) -> command.Outcome | None:
        """Run the pack's precondition, in a directory of its own, with
        `{workspace}` filled and the environment names of the pack's [source]
        table; None for a pack without one. Call outside the lock."""
        if pack.precondition is None:
            return None
        workspace = self.workspace_of(pack)
        values = {} if workspace is None else {"workspace": workspace}
        with tempfile.TemporaryDirectory(prefix="arf-precondition-") as tmp:
            return command.run(pack.fill_command(pack.precondition, **values),
                               Path(tmp).resolve(), pack.source_env)

    @tool("coordinator", waits=True)
    def check_setup(self, actor: Actor, pack: str, tier: str | None = None) -> dict:
        """What the pack's precondition reports now, run as `start_run` runs
        it (outside the lock), so that the owner's start decision can rest on
        it; nothing is recorded. `ok` is whether it is met (exit 0 with one
        JSON object), `answer` the object it printed (None when it printed
        none), `output` what it wrote. A pack without a precondition answers
        `ok: true, answer: None`. `tier`, when given, must be one of the
        pack's."""
        with self._serving():
            p = self._project_pack(pack)
            _require(tier is None or tier in p.tiers(), f"pack {pack} has no tier {tier!r}")
        outcome = self._run_precondition(p)
        if outcome is None:
            return {"pack": p.name, "ok": True, "answer": None, "output": ""}
        return {"pack": p.name, "ok": _unmet(outcome) is None, "answer": outcome.answer,
                "output": outcome.output}

    def _workspace_revision(self, pack: Pack, workspace: Path) -> str | None:
        """The stripped output of the workspace's revision command, None when
        the pack names none or it gives nothing."""
        if pack.workspace.revision is None:
            return None
        with tempfile.TemporaryDirectory(prefix="arf-revision-") as tmp:
            outcome = command.run(pack.fill_command(pack.workspace.revision,
                                                    workspace=workspace),
                                  Path(tmp).resolve(), pack.check_env)
        return outcome.stdout.strip() or None if outcome.exit == 0 else None

    def _check_limit(self, pack: Pack) -> float:
        """The time a check may take: the limit the pack's [checker] table
        sets, and otherwise the service's."""
        return pack.check_timeout if "timeout_s" in pack.manifest["checker"] \
            else self.check_timeout

    def _project_pack(self, name: str) -> Pack:
        """The pack as it now is in the project: the registry's source for it."""
        _require(isinstance(name, str) and name not in ("", ".", "..")
                 and Path(name).name == name, f"{name!r} is not a pack name")
        try:
            source = self.packs.source(name)
            if not (source / "pack.toml").is_file():
                raise GuardError(self._no_such_pack(name))
            return load_pack(source)
        except KeyError as exc:
            raise GuardError(f"no pack named {name!r} is registered") from exc
        except PackError as exc:
            raise GuardError(f"pack {name!r} cannot be used: {exc}") from exc

    def _no_such_pack(self, name: str) -> str:
        """Why `name` names no pack in the project's packs directory, with
        the packs it holds."""
        sources = self.packs.sources
        try:
            where = f"{sources.relative_to(self.project_dir)}/"
        except (TypeError, ValueError):
            where = f"{sources}/"
        found = sorted(p.name for p in sources.iterdir()
                       if (p / "pack.toml").is_file()) if sources.is_dir() else []
        if not found:
            return f"no pack named {name!r} under {where}, which holds none"
        return f"no pack named {name!r} under {where}; the packs there are: {', '.join(found)}"

    def _register(self, pack: Pack) -> Pack:
        """The service's copy of `pack`, registered as the current one."""
        try:
            return self.packs.register(pack.root)
        except PackError as exc:
            raise GuardError(f"pack {pack.name!r} cannot be used: {exc}") from exc

    @tool("human_owner", changes="target_id")
    def freeze_checker(self, actor: Actor, target_id: str, draft_id: str,
                       decision: dict) -> dict:
        _decision_given("freeze_checker", decision)
        target = self._get("Target", target_id)
        draft = self._get("CheckerDraft", draft_id)
        _require(draft["target_id"] == target_id, "the draft was written for a different target")
        test = draft.get("self_test") or {}
        _require(bool(test.get("passed")) and not test.get("failed"),
                 f"draft {draft_id} does not pass its self-test: {test}")
        authors = {d["author"] for d in self.ledger.query("CheckerDraft", target_id=target_id)}
        _require(len(authors) >= 2, "freezing needs drafts by two distinct checker authors; "
                                    f"this target has {len(authors)}")
        checker_id = self.ledger.freeze_checker(target_id, draft_id, actor)
        self.ledger.artifact_path(draft["sha256"]).chmod(0o755)
        return {"checker_id": checker_id, "sha256": draft["sha256"],
                "decision_id": self._record_decision(actor, "freeze_checker", decision,
                                                     self._run_of(target), target_id)}

    def _scoring_target(self, pack: Pack, actor: Actor) -> dict[str, Any]:
        """The pack's scoring target at its current version, created if absent."""
        targets = self.ledger.query("Target", pack=pack.name, version=pack.target_version,
                                    role="scoring")
        if targets:
            return targets[0]
        target_id = self.ledger.create("Target", {
            "pack": pack.name, "version": pack.target_version, "role": "scoring",
            "statement": pack.statement, "claim_format": pack.claim_format,
            "baseline_rev": pack.baseline_rev}, actor)
        return self.ledger.get("Target", target_id)

    def _frozen_meaning_changes(self, new: Pack) -> str | None:
        """Why a run cannot start on `new`: the scoring target of its version
        has a frozen checker, and `new` alters what that checker decides. The
        Checker record binds the checker's bytes, not the manifest's command,
        exit-code map, score field, target, scoring or instance parameters, so
        a change to any of them needs a new target version. The copy compared
        with is the one the target's latest run used. Fixtures, the
        specification, new instances and new tiers change freely."""
        targets = self.ledger.query("Target", pack=new.name, version=new.target_version,
                                    role="scoring")
        if not (targets and targets[0]["checker_hash"]):
            return None
        runs = self.ledger.query("Run", scoring_target_id=targets[0]["id"])
        old = self._run_pack(runs[-1]) if runs else self.pack(new.name)
        changed = [f"[checker] {key}" for key in ("command", "exit_codes", "score_field", "path")
                   if old.manifest["checker"].get(key) != new.manifest["checker"].get(key)]
        changed += [f"[{table}]" for table in ("target", "score")
                    if old.manifest[table] != new.manifest[table]]
        before = {i.id: i.params for tier in old.tiers() for i in old.instances(tier)}
        after = {i.id: i.params for tier in new.tiers() for i in new.instances(tier)}
        changed += [f"the parameters of instance {name}" for name in before
                    if name in after and after[name] != before[name]]
        if not changed:
            return None
        return (f"version {new.target_version} of pack {new.name}'s target has a frozen "
                f"checker, and the pack in the project alters what it decides "
                f"({', '.join(changed)}); raise the target version ([target] version) to start "
                "a run on it, and a checker is then frozen for the new version")

    def _shipped(self, pack: Pack) -> tuple[bytes | None, str | None]:
        """The bytes of the checker the pack ships, or why they cannot be adopted."""
        try:
            data = pack.checker_path.read_bytes()
        except OSError as exc:
            return None, f"the checker pack {pack.name} ships cannot be read: {exc.strerror}"
        if hashlib.sha256(data).hexdigest() != pack.checker_sha256:
            return None, (f"the checker file of pack {pack.name} does not have the hash its "
                          f"manifest records, {pack.checker_sha256}")
        return data, None

    def _adopt_shipped(self, pack: Pack, target: dict[str, Any],
                       actor: Actor) -> tuple[str | None, str | None]:
        """Freeze the checker `pack` ships for its scoring target, with the
        authors its manifest names, when the target has none frozen. The
        checker must pass the pack's fixtures, and the freeze guards are
        checked before any draft is written. Return the Checker's ID when it
        was adopted, and why not when the pack ships one that was not."""
        if target["checker_hash"] or not pack.checker_sha256:
            return None, None
        data, problem = self._shipped(pack)
        if data is None:
            return None, problem
        with self._checker_file(data) as path:
            results = run_fixtures(pack.fixtures_path, pack.selftest_argv(checker=path),
                                   timeout=self.check_timeout, isolated=True)
        failed = [f"{r.name} ({r.detail})" for r in results if not r.passed]
        if failed:
            return None, (f"the checker pack {pack.name} ships fails the pack's fixtures: "
                           f"{'; '.join(failed)}")
        try:
            self.ledger.check_freeze(target["id"], pack.checker_authors, actor)
        except GuardError as exc:
            return None, f"the checker pack {pack.name} ships cannot be frozen: {exc}"
        digest = self.ledger.put_artifact(data)
        self_test = {"passed": len(results), "failed": []}
        drafts = [self.ledger.create("CheckerDraft", {
            "target_id": target["id"], "sha256": digest, "command": pack.command,
            "self_test": self_test}, Actor(author, "checker_author"))
            for author in pack.checker_authors]
        checker_id = self.ledger.freeze_checker(target["id"], drafts[0], actor)
        self.ledger.artifact_path(digest).chmod(0o755)
        return checker_id, None

    @tool("human_owner", changes="target_id")
    def approve_branch(self, actor: Actor, target_id: str, decision: dict) -> dict:
        _decision_given("approve_branch", decision)
        target = self._get("Target", target_id)
        self.ledger.approve_target(target_id, actor)
        return {"target_id": target_id, "state": self.ledger.get("Target", target_id)["state"],
                "decision_id": self._record_decision(actor, "approve_branch", decision,
                                                     self._run_of(target), target_id)}

    @tool("human_owner", changes="run_id")
    def set_mode(self, actor: Actor, run_id: str, mode: str, decision: dict) -> dict:
        _decision_given("set_mode", decision)
        run = self._get("Run", run_id)
        _require(mode in MODES, f"unknown mode {mode!r}; one of {', '.join(MODES)}")
        history = run["mode_history"] + [{"mode": mode, "by": actor.id}]
        self.ledger.update("Run", run_id, {"mode": mode, "mode_history": history}, actor)
        return {"run_id": run_id, "mode": mode,
                "decision_id": self._record_decision(actor, "set_mode", decision, run_id, run_id)}

    @tool("human_owner", changes="run_id")
    def end_run(self, actor: Actor, run_id: str, decision: dict) -> dict:
        """End a run. Its best verified score per instance, and the pack's
        aggregate over them, are fixed from this point. Refused while a
        command of the run's source, its publish step or a check of it is
        running, and while the run holds a unit: it is handed back first, or,
        when it has an accepted result, published (publish_again) or handed
        back, which gives its publication up."""
        _decision_given("end_run", decision)
        run = self._get("Run", run_id)
        units.not_busy(self, run_id)
        holding = units.held(self.ledger, run_id)
        if holding is not None:
            accepted = guards.accepted_on_unit(self.ledger, run_id, holding["unit"])
            if accepted is not None:
                raise GuardError(
                    f"run {run_id} holds unit {holding['unit']}, whose accepted result (attempt "
                    f"{accepted['id']}) is not published; publish it (publish_again), or hand "
                    "the unit back (release_unit), which gives the publication up; then end "
                    "the run")
            raise GuardError(f"run {run_id} holds unit {holding['unit']}; hand it back first "
                             "(release_unit), then end the run")
        best = self._best(run)
        score, coverage = self._score(run, best), self._coverage(run, best)
        self.ledger.update("Run", run_id, {"state": "ended", "final_best": best,
                                           "final_score": score, **coverage}, actor)
        return {"run_id": run_id, "final_score": score, **coverage, "final_best": best,
                "decision_id": self._record_decision(actor, "end_run", decision, run_id, run_id)}

    @tool("human_owner")
    def set_hidden(self, actor: Actor, run_id: str, hidden: bool, decision: dict) -> dict:
        """Hide an ended run from the case UI's views, or show it again. The
        one change allowed on an ended run."""
        _decision_given("set_hidden", decision)
        _require(type(hidden) is bool, "hidden must be true or false")
        run = self._get("Run", run_id)
        _require(run["state"] == "ended", f"run {run_id} is open; end the run first, then hide it")
        _require(not (hidden and run.get("hidden", False)), f"run {run_id} is already hidden")
        _require(hidden or run.get("hidden", False), f"run {run_id} is not hidden")
        self.ledger.update("Run", run_id, {"hidden": hidden}, actor)
        return {"run_id": run_id, "hidden": hidden,
                "decision_id": self._record_decision(
                    actor, "hide_run" if hidden else "show_run", decision, run_id, run_id)}

    @tool("coordinator", "human_owner")
    def removal_plan(self, actor: Actor, pack: str) -> dict:
        """What removing `pack` from the project would take, and the reasons
        it would be refused now (see arf.removal.plan)."""
        return removal.plan(self.ledger, self.project_dir, pack)

    @tool("human_owner")
    def remove_pack(self, actor: Actor, pack: str, also: list[str],
                    decision: dict) -> removal.Removal:
        """The removal of `pack`, with the candidate working directories
        `also` the owner confirmed, prepared in full; the owner's decision is
        recorded in its event, not in a Decision record, which would go with
        the pack. Nothing changes: the project carries the removal out."""
        _decision_given("remove_pack", decision)
        _require(isinstance(also, list) and all(isinstance(entry, str) for entry in also),
                 "also is a list of the candidate working directories' paths")
        given = {key: decision[key] for key in ("question", "answer", "shown", "options")
                 if key in decision}
        return removal.prepare(self.ledger, self.project_dir, pack, also, given, actor,
                               self.clock)

    def open_runs(self) -> list[dict]:
        """The runs the owner has not ended. Not a tool."""
        with self._lock:
            self._still_serving()
            return [{"id": r["id"], "pack": r["pack"], "tier": r["tier"], "mode": r["mode"]}
                    for r in self.ledger.query("Run") if r["state"] == "open"]

    # ---- coordinator --------------------------------------------------
    @tool("coordinator", waits=True)
    def run_state(self, actor: Actor, run_id: str) -> dict:
        """The run's targets and attempts, its best verified score per
        instance, the pack's aggregate over them, and how many of the tier's
        instances that covers: as fixed at its end, for a run that has ended.
        For a run whose tier takes its instances from the pack's source, also
        the unit it holds (`unit`, None when it holds none, with `beat_failed`:
        None, or how many of its beats in a row failed and why the last did),
        how many units it took and how they stand (`units`), what the source
        reported as each one's `revision`, in the order taken
        (`unit_revisions`, as arf.units.revision_shown gives it; quoted
        material, as the held unit's `revision` is), and what its
        source said when it told the run to stop (`stopped`, None until then).
        A unit this service has not beaten is beaten first, outside the lock
        (see arf.units.reach). A run under the owner's standing acceptance
        carries `standing_acceptance: true`; a run whose pack has a
        precondition carries what it reported at the start (`precondition`);
        for a pack that names a publish step, each attempt carries its
        `publication` (see arf.publish.shown)."""
        try:
            units.reach(self, run_id)
        except GuardError:
            pass  # a run whose record is closed is answered by the next call
        with self._serving():
            return self._run_state(run_id)

    def _run_state(self, run_id: str) -> dict:
        run = self._get("Run", run_id)
        targets = [self.ledger.get("Target", run["scoring_target_id"])]
        targets += self.ledger.query("Target", run_id=run_id)
        attempts = self.ledger.query("Attempt", run_id=run_id)
        state = run["state"]
        if state == "ended":
            best, score = run["final_best"], run["final_score"]
            coverage = {"covered": run["covered"], "instances": run["instances"]}
        else:
            best = self._best(run)
            score, coverage = self._score(run, best), self._coverage(run, best)
        taken = {}
        try:
            pack = self._run_pack(run)
        except GuardError:  # an ended run's figures need no pack copy
            pack = None
        if units.sourced(pack, run):
            holding = units.held(self.ledger, run_id)
            shown = None
            if holding is not None:
                failed = self._beat_failures.get(holding["id"])
                shown = {**units.described(holding),
                         "revision": units.quoted(units.revision_shown(holding.get("revision"))),
                         "beat_failed": None if failed is None
                         else {"times": failed[0], "why": failed[1]}}
            taken = {"unit": shown, "units": units.counts(self.ledger, run),
                     "unit_revisions": units.quoted(units.revisions(self.ledger, run_id)),
                     "stopped": run.get("stopped")}
        published = pack is not None and pack.publish is not None
        return {
            "run": run_id, "state": state, "mode": run["mode"], "budget": run["budget"],
            **({"standing_acceptance": True} if run.get("standing_acceptance") else {}),
            **({"precondition": run["precondition"]} if "precondition" in run else {}),
            "targets": [{"id": t["id"], "role": t["role"], "version": t["version"],
                         "state": t["state"], "statement": t["statement"],
                         "checker_frozen": bool(t["checker_hash"])} for t in targets],
            "attempts": [{"id": a["id"], "instance": a["instance"], "route": a["route"],
                          "state": a["state"], "revision": a["revision"],
                          **({"publication": publish.shown(a.get("publication"))}
                             if published else {})} for a in attempts],
            "best": best,
            "score": score,
            **coverage,
            **taken,
        }

    def _score(self, run: dict[str, Any], best: dict[str, dict]) -> float | None:
        return figures.score(self._run_pack(run), best)

    def _coverage(self, run: dict[str, Any], best: dict[str, dict]) -> dict[str, int]:
        return figures.coverage(self.ledger, self._run_pack(run), run, best)

    def _best(self, run: dict[str, Any]) -> dict[str, dict]:
        return figures.best(self.ledger, run, self._run_pack(run))

    @tool("coordinator", "referee")
    def query(self, actor: Actor, kind: str, fields: list[str],
              filters: Mapping[str, Any] | None = None) -> list[dict]:
        """The named fields of the records of `kind` whose fields equal every
        value in `filters`. A filter may name any field of the records, one
        called `kind` or `fields` included."""
        filters = {} if filters is None else filters
        _require(isinstance(filters, Mapping)
                 and all(isinstance(name, str) for name in filters),
                 "query takes its filters as an object of field names and values")
        _require(kind in KINDS, f"unknown kind {kind!r}; one of {', '.join(KINDS)}")
        hidden: set[str] = set()
        if actor.role == "referee":
            _require(kind in REFEREE_KINDS,
                     f"a referee queries only {', '.join(REFEREE_KINDS)}")
            _require("review_slots" not in filters, "a referee does not query review slots")
            hidden = {"review_slots"}
        rows = self.ledger.query(kind, **filters)
        if actor.role == "referee" and kind == "Artifact":
            rows = [r for r in rows if r["kind"] in REFEREE_ARTIFACT_KINDS]
        return [{"id": row["id"],
                 **{f: None if f in hidden else row.get(f) for f in fields}} for row in rows]

    @tool("coordinator", changes="run_id")
    def open_attempt(self, actor: Actor, run_id: str, instance: str, route: str, brief: str,
                     target_id: str | None = None,
                     timebox_minutes: float | None = None) -> str:
        run = self._get("Run", run_id)
        pack = self._run_pack(run)
        _require(instance in {i.id for i in units.instances(self.ledger, pack, run)},
                 f"instance {instance!r} is not in tier {run['tier']} of pack {pack.name}")
        if units.sourced(pack, run):
            self._unit_takes_an_attempt(run_id, instance)
        target = self._get("Target", target_id or run["scoring_target_id"])
        _require(target["id"] == run["scoring_target_id"] or target.get("run_id") == run_id,
                 f"target {target['id']} does not belong to run {run_id}")
        _require(timebox_minutes is None
                 or (isinstance(timebox_minutes, (int, float))
                     and not isinstance(timebox_minutes, bool)
                     and timebox_minutes > 0 and math.isfinite(timebox_minutes)),
                 "timebox_minutes is a positive number")
        attempt_id = self.ledger.create("Attempt", {
            "run_id": run_id, "target_id": target["id"], "target_version": target["version"],
            "instance": instance, "route": route, "claim": "", "brief": brief,
            "timebox_minutes": timebox_minutes,
            "expires_at": (self.clock() + timebox_minutes * 60
                           if timebox_minutes is not None else None)}, actor)
        self.log_message(run_id, actor.id, attempt_id, brief.encode("utf-8"))
        return attempt_id

    def _unit_takes_an_attempt(self, run_id: str, unit_id: str) -> None:
        """Refuse an attempt on a unit the run no longer holds, or is handing
        back, or that has an accepted result, or on which another attempt is
        at work: one attempt at a time works a unit."""
        unit = units.unit_of(self.ledger, run_id, unit_id)
        _require(unit["state"] == "held",
                 f"unit {unit_id} is {unit['state']}{self._settled_why(unit)}; an attempt is "
                 "opened only on the unit the run holds")
        _require(self._unit_calls.get(run_id) != units.HANDING_BACK,
                 f"unit {unit_id} is being handed back; an attempt is opened only on the unit "
                 "the run holds")
        self._no_accepted_result(run_id, unit_id)
        self._one_at_work(run_id, unit_id)

    def _no_accepted_result(self, run_id: str, unit_id: str) -> None:
        """Refuse further work on a unit that has an accepted result: a unit
        takes one, which is published, or published again with
        publish_again."""
        accepted = guards.accepted_on_unit(self.ledger, run_id, unit_id)
        if accepted is not None:
            raise GuardError(f"attempt {accepted['id']} on unit {unit_id} is accepted; a unit "
                             "takes one accepted result and no further attempt. Its publication "
                             "is run again with publish_again")

    def _one_at_work(self, run_id: str, unit_id: str, attempt_id: str | None = None) -> None:
        """Refuse a step that sets an attempt (other than `attempt_id`) to
        work on a unit while another attempt is at work on it."""
        busy = units.at_work(self.ledger, run_id, unit_id)
        if busy is not None and busy["id"] != attempt_id:
            raise GuardError(f"attempt {busy['id']} on unit {unit_id} is {busy['state']}; one "
                             "attempt at a time works a unit")

    @staticmethod
    def _settled_why(unit: dict[str, Any]) -> str:
        """Why a unit was withdrawn or lapsed, as a refusal gives it: the
        source's reason as quoted material, or the service's own; empty for a
        unit in another state."""
        if unit["state"] not in ("withdrawn", "lapsed"):
            return ""
        if unit.get("reason_from") == "service":
            return f" (the service's reason: {unit['reason']})"
        return f" (the source's reason, {units.quoted_in(unit['reason'])})"

    def _not_withdrawn(self, att: dict[str, Any]) -> None:
        """Refuse work on an attempt whose unit is withdrawn."""
        found = self.ledger.query("Unit", run_id=att["run_id"], unit=att["instance"])
        if found and found[0]["state"] == "withdrawn":
            raise GuardError(f"unit {att['instance']} is withdrawn{self._settled_why(found[0])}; "
                             f"attempt {att['id']} on it takes no further work: no candidate, "
                             "no check and no revision")

    @tool("coordinator", changes="run_id")
    def open_branch_target(self, actor: Actor, run_id: str, statement: str, relation: str,
                           reason: str, definition: str) -> str:
        """Open a branch target with its definition: the directory
        `definition` (relative paths are taken from the project) holding
        `branch.toml` and `fixtures/`. Its files are kept in the artifact
        store, so the branch's checks need nothing from the project."""
        run = self._get("Run", run_id)
        _require(relation in RELATIONS, f"relation is one of {', '.join(RELATIONS)}")
        _require(bool(statement), "a branch target needs a statement")
        _require(isinstance(definition, str) and bool(definition),
                 "a branch target needs its definition: a directory holding branch.toml "
                 "and fixtures/")
        source = Path(self.project_dir or ".") / definition
        _require(source.is_dir(), f"the branch definition {definition!r} is not a directory")
        try:
            files = {path.relative_to(source).as_posix(): path.read_bytes()
                     for path in sorted(source.rglob("*")) if path.is_file()}
        except OSError as exc:
            raise GuardError(f"the branch definition {definition!r} cannot be read: "
                             f"{exc}") from exc
        with self._definition_dir(files) as root:
            try:
                branch = load_branch(root, self._run_pack(run))
            except PackError as exc:
                raise GuardError(f"the branch definition {definition!r} cannot be used: "
                                 + "; ".join(exc.problems)) from exc
            digest = tree_hash(root)
        stored = {name: self.ledger.put_artifact(data) for name, data in files.items()}
        parent = self.ledger.get("Target", run["scoring_target_id"])
        return self.ledger.create("Target", {
            "pack": run["pack"], "version": 1, "role": "branch", "statement": statement,
            "claim_format": branch.claim_format, "baseline_rev": run["baseline_rev"],
            "run_id": run_id, "parent_id": parent["id"], "parent_version": parent["version"],
            "relation": relation, "reason": reason,
            "definition_path": str(source.resolve()), "definition_hash": digest,
            "definition_files": stored, "command": branch.command,
            "exit_codes": branch.exit_codes, "score_field": branch.score_field}, actor)

    @contextlib.contextmanager
    def _definition_dir(self, files: Mapping[str, bytes]):
        """A branch definition's files in a directory of their own."""
        with tempfile.TemporaryDirectory(prefix="arf-branch-") as tmp:
            root = Path(tmp).resolve() / "definition"
            for name, data in files.items():
                path = root / name
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_bytes(data)
            root.mkdir(exist_ok=True)
            yield root

    def _branch(self, target: dict[str, Any]) -> Branch | None:
        """What a branch target's definition changes about its pack; None for
        a scoring target."""
        if target["role"] != "branch":
            return None
        return Branch(target["claim_format"], target["command"], target["exit_codes"],
                      target.get("score_field"))

    @contextlib.contextmanager
    def _with_fixtures(self, target: dict[str, Any], pack: Pack):
        """`pack` as drafts for `target` are tested against: for a branch
        target, with the branch's definition applied and its stored fixtures
        on disk."""
        branch = self._branch(target)
        if branch is None:
            yield pack
            return
        files = {name: self.ledger.get_artifact(sha)
                 for name, sha in target["definition_files"].items()}
        with self._definition_dir(files) as root:
            yield branch.applied_to(pack, root / "fixtures")

    @tool("coordinator")
    def compare_checkers(self, actor: Actor, target_id: str) -> dict:
        """Each draft's self-test, and the cases where the latest drafts of two
        different authors disagree."""
        target = self._get("Target", target_id)
        drafts = self.ledger.query("CheckerDraft", target_id=target_id)
        latest = list({d["author"]: d for d in drafts}.values())
        disagreements = []
        with self._with_fixtures(target, self.pack(target["pack"])) as pack:
            for i, a in enumerate(latest):
                for b in latest[i + 1:]:
                    with self._draft_file(a["sha256"]) as path_a, \
                            self._draft_file(b["sha256"]) as path_b:
                        found = cross_check(pack, path_a, path_b, command_a=a["command"],
                                            command_b=b["command"], timeout=self.check_timeout)
                    disagreements += [{"case": d.case, "a": {"draft_id": a["id"], **d.a},
                                       "b": {"draft_id": b["id"], **d.b}} for d in found]
        return {"drafts": [{"draft_id": d["id"], "author": d["author"], "sha256": d["sha256"],
                            "command": d["command"], "self_test": d.get("self_test")}
                           for d in drafts],
                "disagreements": disagreements}

    @tool("coordinator", changes="attempt_id")
    def close_attempt(self, actor: Actor, attempt_id: str, to: str, evidence: dict) -> str:
        _require(to in ("closed", "known", "refuted"),
                 "close_attempt moves an attempt to closed, known or refuted")
        self._get("Attempt", attempt_id)
        return self.ledger.transition(attempt_id, to, evidence, actor)

    @tool("coordinator", changes="attempt_id")
    def assign_revision(self, actor: Actor, attempt_id: str) -> None:
        """Free an attempt for a new worker to revise. An attempt in review or
        verified is reopened first, which needs a reproduced defect or a
        failed check. Refused on an attempt whose unit is withdrawn, and on
        one it would reopen on a unit that has an accepted result."""
        att = self._get("Attempt", attempt_id)
        self._not_withdrawn(att)
        if att["state"] in ("in_review", "verified"):
            if self.ledger.query("Unit", run_id=att["run_id"], unit=att["instance"]):
                self._no_accepted_result(att["run_id"], att["instance"])
                self._one_at_work(att["run_id"], att["instance"], attempt_id)
            self.ledger.transition(attempt_id, "open", {}, SERVICE)
        self.ledger.release_attempt(attempt_id, actor)

    @tool("coordinator", "human_owner")
    def usage(self, actor: Actor, run_id: str) -> dict:
        self._get("Run", run_id)
        return figures.usage(self.ledger, run_id)

    @tool("coordinator", changes="run_id", waits=True)
    def next_unit(self, actor: Actor, run_id: str) -> dict:
        """Take the next unit for a run whose tier takes its instances from
        the pack's source, and record it as an instance of the run (see
        arf.units.take). The source is asked without holding the service."""
        with self._serving():
            run = self._get("Run", run_id)
        return units.take(self, run)

    @tool("coordinator", changes="run_id", waits=True)
    def release_unit(self, actor: Actor, run_id: str, unit: str, reason: str) -> dict:
        """Hand the run's held unit `unit` back to the source with one of the
        pack's reasons, and record it (see arf.units.hand_back)."""
        with self._serving():
            run = self._get("Run", run_id)
            units.sourced_pack(self, run)
            record = units.unit_of(self.ledger, run_id, unit)
        return units.hand_back(self, record, reason)

    # ---- worker -------------------------------------------------------
    @tool("worker", changes="attempt_id")
    def my_brief(self, actor: Actor, attempt_id: str) -> dict:
        att = self._get("Attempt", attempt_id)
        if att["claimed_by"] != actor.id:
            self.ledger.claim_attempt(attempt_id, actor)
            att = self.ledger.get("Attempt", attempt_id)
        run = self.ledger.get("Run", att["run_id"])
        pack = self._run_pack(run)
        inst = units.instance(self.ledger, pack, run, att["instance"])
        starting = self._in_project(run["pack"], pack, inst.starting) if inst.starting else None
        brief = {"attempt_id": attempt_id, "instance": att["instance"], "params": inst.params,
                 "starting": str(starting) if starting else None,
                 "route": att["route"], "brief": att.get("brief", ""), "claim": att["claim"],
                 "revision": att["revision"], "timebox_minutes": att.get("timebox_minutes"),
                 "expires_at": att.get("expires_at")}
        if units.sourced(pack, run):
            unit = units.unit_of(self.ledger, run["id"], att["instance"])
            brief["source_text"] = units.quoted(unit["text"])
        return brief

    def beat_due(self) -> None:
        """Beat every unit an open run holds whose beat is due (see
        arf.units.due), each outside the lock, and apply what its source says
        (arf.units.beat). A project without a held unit costs one query; a
        closed service does nothing. A unit whose beat could not be applied is
        logged, and the others are beaten. Not a tool: the session's timer
        calls it."""
        with self._lock:
            if self._closed:
                return
            holding = units.due(self)
        for unit in holding:
            try:
                units.beat(self, unit)
            except Exception:
                if self._closed:
                    return
                log.exception("the beat of unit %s of run %s could not be applied",
                              unit["unit"], unit["run_id"])

    def expire_due(self) -> list[str]:
        """Expire every open attempt whose time has passed; return their IDs.
        An expired attempt takes no candidate. Not a tool: the entry point that
        serves the tools calls it."""
        with self._lock:
            self._still_serving()
            now = self.clock()
            due = [a["id"] for a in self.ledger.query("Attempt", state="open")
                   if a.get("expires_at") is not None and a["expires_at"] <= now]
            for attempt_id in due:
                self.ledger.transition(attempt_id, "expired", {}, SERVICE)
            return due

    @tool("worker", changes="attempt_id")
    def submit_candidate(self, actor: Actor, attempt_id: str, data: bytes, claim: str,
                         replay_command: str, notes: str = "") -> dict:
        att = self._held_attempt(actor, attempt_id)
        self._not_withdrawn(att)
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

    @tool("worker", changes="attempt_id")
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

    @tool("worker", changes="attempt_id", waits=True)
    def self_check(self, actor: Actor, attempt_id: str, data: bytes) -> dict:
        """Run the frozen checker on `data` for the worker's own attempt and
        store its output; nothing is verified by it. Refused on an attempt
        whose unit is withdrawn. The checker runs outside the lock, as
        `request_check` runs it, and its output is stored only when what the
        check was about still stands."""
        with self._serving():
            att = self._held_attempt(actor, attempt_id)
            _require(isinstance(data, (bytes, bytearray)), "the candidate must be bytes")
            self._claim_check(att["run_id"], attempt_id)
            try:
                self._still_open_for("attempt_id", attempt_id)
                att = self._held_attempt(actor, attempt_id)
                self._not_withdrawn(att)
                check = self._check_to_run(att, bytes(data), "self_check", actor.id)
            except BaseException:
                self._check_done(att["run_id"])
                raise
        try:
            outcome = self._execute_check(check)
            with self._serving():
                att = self._check_stands(check)
                candidate_sha = self.ledger.put_artifact(check.candidate)
                digest = self._store_output(att, outcome, "self_check_output",
                                            candidate_sha256=candidate_sha)
        finally:
            self._check_done(check.run_id)
        return {"verdict": outcome.verdict, "score": outcome.score,
                "summary": outcome.summary, "candidate_sha256": candidate_sha,
                "output_sha256": digest}

    # ---- checker author -----------------------------------------------
    @contextlib.contextmanager
    def _checker_file(self, data: bytes):
        """A checker's bytes as an executable file in a directory of its own."""
        with tempfile.TemporaryDirectory(prefix="arf-draft-") as tmp:
            path = Path(tmp).resolve() / "checker"
            path.write_bytes(data)
            path.chmod(0o755)
            yield path

    def _draft_file(self, sha256: str):
        """A stored checker draft as an executable file in a directory of its own."""
        return self._checker_file(self.ledger.get_artifact(sha256))

    @tool("checker_author")
    def target_spec(self, actor: Actor, target_id: str) -> dict:
        target = self._get("Target", target_id)
        if target["role"] == "branch":
            definition = Path(target["definition_path"])
            return {"target_id": target_id, "statement": target["statement"],
                    "claim_format": target["claim_format"],
                    "spec_path": str(definition / "branch.toml"),
                    "fixtures_path": str(definition / "fixtures"),
                    "exit_codes": dict(target["exit_codes"])}
        pack = self.pack(target["pack"])
        return {"target_id": target_id, "statement": target["statement"],
                "claim_format": target.get("claim_format") or pack.claim_format,
                "spec_path": str(self._in_project(pack.name, pack, pack.spec_path)),
                "fixtures_path": str(self._in_project(pack.name, pack, pack.fixtures_path)),
                "exit_codes": dict(pack.exit_codes)}

    @tool("checker_author", changes="target_id")
    def submit_checker(self, actor: Actor, target_id: str, data: bytes,
                       command: list[str]) -> dict:
        target = self._get("Target", target_id)
        _require(not target["checker_hash"],
                 f"target {target_id} already has a frozen checker")
        _require(isinstance(data, (bytes, bytearray)) and bool(data),
                 "the checker must be non-empty bytes")
        pack = self.pack(target["pack"])
        problems = pack.command_problems(command)
        _require(not problems, "the checker command cannot be used: " + "; ".join(problems))
        # A target's checker runs under the command its pack or branch declares,
        # so the frozen hash covers everything the check executes.
        branch = self._branch(target)
        if branch is None:
            _require(list(command) == pack.command,
                     "a scoring target's checker runs under the manifest's [checker] command: "
                     f"{pack.command}")
        else:
            _require(list(command) == branch.command,
                     "a branch target's checker runs under the branch's [checker] command: "
                     f"{branch.command}")
        digest = self.ledger.put_artifact(bytes(data))
        with self._with_fixtures(target, pack) as tested, self._draft_file(digest) as path:
            results = run_fixtures(tested.fixtures_path,
                                   tested.selftest_argv(command, checker=path),
                                   timeout=self.check_timeout, isolated=True)
        self_test = {"passed": sum(r.passed for r in results),
                     "failed": [r.name for r in results if not r.passed]}
        draft_id = self.ledger.create("CheckerDraft", {
            "target_id": target_id, "sha256": digest, "command": list(command),
            "self_test": self_test,
            "self_test_detail": {r.name: r.detail for r in results if not r.passed}}, actor)
        return {"draft_id": draft_id, "sha256": digest, "self_test": self_test}

    # ---- referee ------------------------------------------------------
    def _slots(self, att: dict[str, Any]) -> list[dict[str, Any]]:
        """The review slots opened for the attempt's current revision."""
        return [slot for slot in att.get("review_slots") or []
                if slot["revision"] == att["revision"]]

    def _my_slot(self, actor: Actor, att: dict[str, Any]) -> dict[str, Any]:
        for slot in self._slots(att):
            if slot["referee"] == actor.id:
                return slot
        raise GuardError(f"{actor.id} holds no review slot on revision {att['revision']} "
                         f"of attempt {att['id']}; call my_assignment first")

    @tool("coordinator", changes="attempt_id")
    def assign_review(self, actor: Actor, attempt_id: str, checks: list[str]) -> list[str]:
        att = self._get("Attempt", attempt_id)
        _require(att["state"] in ("candidate", "in_review"),
                 f"attempt {attempt_id} is {att['state']}; a review needs a candidate")
        _require(bool(checks) and all(isinstance(c, str) and c for c in checks),
                 "assign_review needs at least one check to assign")
        existing = att.get("review_slots") or []
        new = [{"id": f"{attempt_id}-r{att['revision']}-s{len(existing) + n}",
                "revision": att["revision"], "check": check, "referee": None}
               for n, check in enumerate(checks, start=1)]
        self.ledger.update("Attempt", attempt_id, {"review_slots": existing + new}, actor)
        ids = [slot["id"] for slot in new]
        if att["state"] == "candidate":
            self.ledger.transition(attempt_id, "in_review", {"review_slots": ids}, actor)
        return ids

    @tool("referee", changes="attempt_id")
    def my_assignment(self, actor: Actor, attempt_id: str) -> dict:
        att = self._get("Attempt", attempt_id)
        _require(actor.id not in guards.attempt_authors(self.ledger, att),
                 "an author of the attempt does not review it")
        slots = self._slots(att)
        mine = next((s for s in slots if s["referee"] == actor.id), None)
        if mine is None:
            mine = next((s for s in slots if s["referee"] is None), None)
            _require(mine is not None,
                     f"no free review slot on revision {att['revision']} of attempt {attempt_id}")
            updated = [{**s, "referee": actor.id} if s["id"] == mine["id"] else s
                       for s in att["review_slots"]]
            self.ledger.update("Attempt", attempt_id, {"review_slots": updated}, SERVICE)
        candidate = self._candidate(att)
        run = self.ledger.get("Run", att["run_id"])
        inst = units.instance(self.ledger, self._run_pack(run), run, att["instance"])
        return {"attempt_id": attempt_id, "revision": att["revision"],
                "candidate_sha256": candidate["sha256"], "assigned_check": mine["check"],
                "claim": att["claim"], "instance": att["instance"], "params": inst.params}

    @tool("referee", changes="attempt_id", waits=True)
    def submit_review(self, actor: Actor, attempt_id: str, result: str,
                      evidence: bytes | None = None) -> str:
        """Record a referee's review and return its ID: the referee learns
        nothing of the attempt's outcome from its own call. A review that
        completes the binding rule verifies the attempt, which is then
        settled outside the lock (see `_settle`); the coordinator sees the
        attempt's state and `publication` in `run_state`, and a reason the
        settling gave for not accepting or not publishing it
        (`not_accepted`, `not_published`) is written to the service's log
        only."""
        with self._serving():
            self._still_open_for("attempt_id", attempt_id)
            review_id, state = self._submit_review(actor, attempt_id, result, evidence)
        if state == "verified":
            settled = self._settle(attempt_id)
            for key in ("not_accepted", "not_published"):
                if key in settled:
                    log.info("attempt %s, verified by a review, %s: %s", attempt_id, key,
                             settled[key])
        return review_id

    def _submit_review(self, actor: Actor, attempt_id: str, result: str,
                       evidence: bytes | None) -> tuple[str, str]:
        att = self._get("Attempt", attempt_id)
        slot = self._my_slot(actor, att)
        _require(result in ("pass", "fail"), "a review's result is pass or fail")
        _require(not self.ledger.query("Review", attempt_id=attempt_id, referee_id=actor.id,
                                       attempt_revision=att["revision"]),
                 f"{actor.id} has already reviewed revision {att['revision']}")
        fields = {"attempt_id": attempt_id, "attempt_revision": att["revision"],
                  "candidate_sha256": self._candidate(att)["sha256"], "referee_id": actor.id,
                  "assigned_check": slot["check"], "result": result, "slot_id": slot["id"]}
        if evidence is not None:
            fields["evidence_artifact"] = self.ledger.put_artifact(bytes(evidence))
            self.ledger.create("Artifact", {
                "attempt_id": attempt_id, "attempt_revision": att["revision"],
                "kind": "review_evidence", "sha256": fields["evidence_artifact"]}, actor)
        review_id = self.ledger.create("Review", fields, actor)
        if att["state"] == "in_review":
            return review_id, self._try_verify(attempt_id)[0]
        return review_id, att["state"]

    @tool("referee", changes="attempt_id")
    def file_defect(self, actor: Actor, attempt_id: str, root_cause: str,
                    minimal_trace: bytes, stage: str = "review") -> dict:
        att = self._get("Attempt", attempt_id)
        self._my_slot(actor, att)
        _require(isinstance(minimal_trace, (bytes, bytearray)) and bool(minimal_trace),
                 "a defect needs a minimal trace")
        candidate = self._candidate(att)
        pack = self._frozen_pack(self.ledger.get("Run", att["run_id"]))
        target = self.ledger.get("Target", att["target_id"])
        checker = (self.ledger.artifact_path(target["checker_hash"])
                   if target["checker_hash"] else None)
        outcome = run_reproduce(pack, self.ledger.get_artifact(candidate["sha256"]),
                                bytes(minimal_trace), timeout=self.check_timeout,
                                checker_path=checker, workspace=self.workspace_of(pack))

        def keep(data: bytes, kind: str, by: Actor) -> str:
            digest = self.ledger.put_artifact(data)
            self.ledger.create("Artifact", {
                "attempt_id": attempt_id, "attempt_revision": att["revision"], "kind": kind,
                "sha256": digest, "size": len(data)}, by)
            return digest

        fields = {"attempt_id": attempt_id, "attempt_revision": att["revision"],
                  "root_cause": root_cause, "stage_caught": stage,
                  "minimal_trace": keep(bytes(minimal_trace), "defect_trace", actor),
                  "failing_candidate": candidate["sha256"]}
        if outcome is not None:
            fields["reproduce_output"] = keep(outcome[1], "reproduce_output", SERVICE)
        defect_id = self.ledger.create("Defect", fields, actor)
        reproduced = bool(outcome and outcome[0])
        if reproduced:
            self.ledger.mark_reproduced(defect_id, SERVICE)
        return {"defect_id": defect_id, "reproduced": reproduced}

    # ---- checks -------------------------------------------------------
    def _frozen_checker(self, att: dict[str, Any]) -> tuple[Pack, dict[str, Any], Path]:
        """The run's pack copy, the frozen Checker record and the checker file
        for an attempt. The file is the frozen bytes in the artifact store. For
        an attempt on a branch target, the pack copy has the branch's command,
        verdicts and score field."""
        target = self.ledger.get("Target", att["target_id"])
        _require(bool(target["checker_hash"]),
                 f"no checker is frozen for target {target['id']} version {target['version']}")
        checker = self.ledger.get("Checker", target["checker_id"])
        pack = self._frozen_pack(self.ledger.get("Run", att["run_id"]))
        branch = self._branch(target)
        if branch is not None:
            pack = branch.applied_to(pack)
        return pack, checker, self.ledger.artifact_path(checker["sha256"])

    def _heldout(self, pack: Pack) -> Path | None:
        """The held-out directory a pack's [heldout] table names. A relative
        path is taken from the project's pack directory."""
        if pack.heldout is None:
            return None
        return self.packs.source(pack.name) / pack.heldout

    def _heldout_hash(self, pack: Pack, command: list[str]) -> dict[str, str]:
        """`heldout_hash`, the tree hash of the held-out directory as a check
        under `command` reads it, for a command that uses `{heldout}`."""
        if "heldout" not in placeholders(command):
            return {}
        return {"heldout_hash": tree_hash(self._heldout(pack))}

    def _check_to_run(self, att: dict[str, Any], candidate: bytes, kind: str,
                      by: str | None = None) -> "_Check":
        """What a check of `candidate` for the attempt needs, read under the
        lock: the pack as the check sees it, the frozen Checker record and
        its file, the instance's parameters, the held-out directory and the
        workspace; and what the check is about, which `_check_stands`
        confirms before its result is recorded."""
        pack, checker, path = self._frozen_checker(att)
        target = self.ledger.get("Target", att["target_id"])
        found = self._candidate(att)
        return _Check(
            kind=kind, by=by, attempt_id=att["id"], run_id=att["run_id"], state=att["state"],
            revision=att["revision"], candidate_sha256=found["sha256"] if found else None,
            candidate=candidate, target_id=target["id"], checker_id=target["checker_id"],
            checker_hash=target["checker_hash"], pack=pack, checker=checker, path=path,
            params=self._instance_params(att), heldout=self._heldout(pack),
            workspace=self.workspace_of(pack), timeout=self._check_limit(pack),
            instance=att["instance"])

    @staticmethod
    def _execute_check(check: "_Check") -> CheckOutcome:
        """The outcome of the frozen checker on the check's candidate. Call
        outside the lock."""
        try:
            return run_check(check.pack, check.instance, check.candidate,
                             check.checker["sha256"], timeout=check.timeout,
                             checker_path=check.path, command=check.checker["command"],
                             heldout=check.heldout, workspace=check.workspace,
                             params=check.params)
        except CheckerTampered as exc:
            raise GuardError(str(exc)) from exc

    def _check_stands(self, check: "_Check") -> dict[str, Any]:
        """The attempt, once what the check was about still stands: its run
        open, the attempt at the revision and in the state it was checked in
        (and, for a self-check, still the worker's), with the candidate it was
        checked with, its target's frozen checker the one that ran, and its
        unit, if any, not withdrawn. Otherwise GuardError, saying that
        nothing of the check was recorded. Call under the lock."""
        att = self._get("Attempt", check.attempt_id)
        run = self.ledger.get("Run", check.run_id)
        target = self.ledger.get("Target", check.target_id)
        found = self._candidate(att)
        why = None
        if run["state"] != "open":
            why = f"run {run['id']} has ended"
        elif check.kind == "check" and (att["state"], att["revision"]) != (check.state,
                                                                           check.revision):
            why = (f"attempt {att['id']} is {att['state']} at revision {att['revision']}, not "
                   f"{check.state} at revision {check.revision} as when its check started")
        elif check.kind == "self_check" and (att["claimed_by"], att["revision"]) != (
                check.by, check.revision):
            why = (f"attempt {att['id']} is no longer {check.by}'s at revision "
                   f"{check.revision}")
        elif check.kind == "check" and (found or {}).get("sha256") != check.candidate_sha256:
            why = f"attempt {att['id']}'s candidate is not the one checked"
        elif (target["checker_id"], target["checker_hash"]) != (check.checker_id,
                                                                check.checker_hash):
            why = f"the checker frozen for target {target['id']} is not the one that ran"
        else:
            unit = self.ledger.query("Unit", run_id=att["run_id"], unit=att["instance"])
            if unit and unit[0]["state"] == "withdrawn":
                why = (f"unit {att['instance']} is withdrawn{self._settled_why(unit[0])}, so "
                       f"attempt {att['id']} on it takes no further work")
        _require(why is None, f"the check of attempt {att['id']} ran, but what it was about "
                              f"changed while it ran: {why}. Its result is not recorded, and "
                              "nothing of the check was")
        return att

    def _workspace_record(self, check: "_Check") -> dict[str, Any]:
        """`workspace_rev`, for a pack with a workspace: what its revision
        command reports just after the check ran (None when it names none or
        reports nothing). Call outside the lock."""
        if check.workspace is None:
            return {}
        return {"workspace_rev": self._workspace_revision(check.pack, check.workspace)}

    def _instance_params(self, att: dict[str, Any]) -> dict[str, Any]:
        """The parameters of the instance an attempt works on: the run's
        unit's, or the pack's instance's."""
        run = self.ledger.get("Run", att["run_id"])
        return units.instance(self.ledger, self._run_pack(run), run, att["instance"]).params

    def _store_output(self, att: dict[str, Any], outcome: CheckOutcome, kind: str,
                      **fields: Any) -> str:
        """Store a check's output as an Artifact of `kind`, with `fields`."""
        digest = self.ledger.put_artifact(outcome.output)
        self.ledger.create("Artifact", {
            "attempt_id": att["id"], "attempt_revision": att["revision"], "kind": kind,
            "sha256": digest, "size": len(outcome.output), **fields}, SERVICE)
        return digest

    def _try_verify(self, attempt_id: str) -> tuple[str, str | None]:
        """Promote to verified if the binding rule holds. Return the state and,
        when the attempt stays in review, what is still missing."""
        try:
            return self.ledger.transition(attempt_id, "verified", {}, SERVICE), None
        except GuardError as exc:
            return self.ledger.get("Attempt", attempt_id)["state"], str(exc)

    @tool("coordinator", changes="attempt_id", waits=True)
    def request_check(self, actor: Actor, attempt_id: str) -> dict:
        """Run the frozen checker on the attempt's candidate and record its
        verdict. What the check needs is read under the lock; the checker,
        and then the workspace's revision command, run outside it, so that
        other calls, and a held unit's beat, go on meanwhile; the verdict is
        recorded under the lock once `_check_stands` finds that what the check
        was about still stands, and otherwise the call is refused and nothing
        of the check is recorded. One check at a time runs, and none while a
        command of the run's source other than a beat, or its publish step,
        runs (see `_claim_check`). A result it verifies is then settled
        outside the lock (see `_settle`): the answer's `state` is the
        attempt's state after that, and it carries the `publication` when one
        was made."""
        with self._serving():
            run_id = self._get("Attempt", attempt_id)["run_id"]
            self._claim_check(run_id, attempt_id)
            try:
                self._still_open_for("attempt_id", attempt_id)
                check = self._check_requested(attempt_id)
            except BaseException:
                self._check_done(run_id)
                raise
        try:
            outcome = self._execute_check(check)
            workspace = self._workspace_record(check)
            with self._serving():
                result = self._record_check(check, outcome, workspace)
        finally:
            self._check_done(run_id)
        if result["state"] == "verified":
            result.update(self._settle(attempt_id))
        return result

    def _check_requested(self, attempt_id: str) -> "_Check":
        """The check `request_check` runs, once the attempt may be checked.
        Call under the lock."""
        att = self._get("Attempt", attempt_id)
        self._not_withdrawn(att)
        _require(att["state"] in ("candidate", "in_review"),
                 f"attempt {attempt_id} is {att['state']}; a check needs a candidate "
                 "or an attempt in review")
        run = self.ledger.get("Run", att["run_id"])
        _require(att["state"] == "in_review" or run["required_reviews"] == 0,
                 "this run requires reviews; call assign_review before request_check")
        candidate = self._candidate(att)
        return self._check_to_run(att, self.ledger.get_artifact(candidate["sha256"]), "check")

    def _record_check(self, check: "_Check", outcome: CheckOutcome,
                      workspace: dict[str, Any]) -> dict:
        """Record what a check of `request_check` found, once what it was about
        still stands (see `_check_stands`). Call under the lock."""
        att = self._check_stands(check)
        attempt_id = att["id"]
        run = self.ledger.get("Run", att["run_id"])
        target = self.ledger.get("Target", att["target_id"])
        candidate = self._candidate(att)
        checked, checker = check.pack, check.checker

        if att["state"] == "candidate":
            self.ledger.transition(attempt_id, "in_review", {}, SERVICE)
        output_sha = self._store_output(att, outcome, "check_output")
        pack = self._run_pack(run)
        params = check.params
        checkrun_id = self.ledger.create("CheckRun", {
            "attempt_id": attempt_id, "attempt_revision": att["revision"],
            "candidate_sha256": candidate["sha256"], "target_version": att["target_version"],
            # The baseline and fixtures as found now; the binding rule compares
            # them with the run's frozen values.
            "checker_hash": target["checker_hash"], "baseline_rev": pack.baseline_rev,
            "fixture_rev": pack.fixture_rev(), "command": outcome.command,
            "exit_code": outcome.exit_code, "verdict": outcome.verdict,
            "scope": f"{target['statement']} Instance {att['instance']}: "
                     f"{json.dumps(params, sort_keys=True)}",
            "environment_digest": outcome.environment_digest, "score": outcome.score,
            "output_sha256": output_sha, "duration_s": outcome.duration_s,
            # What running the check again needs, without the ledger.
            "command_template": list(checker["command"]), "params": params,
            "pack": run["pack"], "pack_hash": run["pack_hash"],
            "definition_hash": target.get("definition_hash"),
            "exit_codes": dict(checked.exit_codes), "score_field": checked.score_field,
            "timeout_s": self._check_limit(checked), "timed_out": outcome.timed_out,
            **self._heldout_hash(checked, checker["command"]), **workspace}, SERVICE)

        result = {"verdict": outcome.verdict, "score": outcome.score, "state": None,
                  "checkrun_id": checkrun_id, "summary": outcome.summary,
                  "output_sha256": output_sha}
        if outcome.verdict == "accepted":
            result["state"], pending = self._try_verify(attempt_id)
            if pending:
                result["pending"] = pending
            return result
        if outcome.verdict == "rejected_with_counterexample":
            defect_id = self.ledger.create("Defect", {
                "attempt_id": attempt_id, "attempt_revision": att["revision"],
                "root_cause": "the checker found a counterexample", "stage_caught": "check",
                "minimal_trace": output_sha, "failing_candidate": candidate["sha256"]}, SERVICE)
            self.ledger.mark_reproduced(defect_id, SERVICE)
        result["state"] = self.ledger.transition(attempt_id, "open", {}, SERVICE)
        self.ledger.release_attempt(attempt_id, SERVICE)
        return result

    @tool("human_owner", changes="attempt_id", waits=True)
    def accept_result(self, actor: Actor, attempt_id: str, decision: dict) -> dict:
        """Accept a verified result by the owner's decision; under a standing
        acceptance too, for a result the service did not accept. For a pack
        that names a publish step, the result is then published outside the
        lock (see `_settle`), and the answer carries the `publication`, or
        `not_published` with the reason the result is not published (a
        branch target's, or one whose unit is neither held nor lapsed)."""
        with self._serving():
            self._still_open_for("attempt_id", attempt_id)
            _decision_given("accept_result", decision)
            att = self._get("Attempt", attempt_id)
            state = self.ledger.transition(attempt_id, "accepted", {}, actor)
            out = {"attempt_id": attempt_id, "state": state,
                   "decision_id": self._record_decision(actor, "accept_result", decision,
                                                        att["run_id"], attempt_id)}
        return {**out, **self._settle(attempt_id)}

    def _settle(self, attempt_id: str) -> dict:
        """Accept a verified result under its run's standing acceptance, and
        publish an accepted one when its pack names a publish step, outside
        the lock (see arf.publish.settle). Return the attempt's `state` and
        its `publication`, when it was published; nothing for a run whose
        pack has neither. It never raises: the call's own work is recorded
        by then, so a failure is answered as a `publication` with
        `recorded: false` (see arf.publish.unrecorded)."""
        try:
            return publish.settle(self, attempt_id)
        except Exception as exc:
            log.exception("attempt %s could not be settled", attempt_id)
            out = {"publication": publish.unrecorded(exc)}
            with self._lock:
                if not self._closed:
                    try:
                        out["state"] = self.ledger.get("Attempt", attempt_id)["state"]
                    except Exception:
                        pass
            return out

    def _standing_decision(self, run_id: str) -> str | None:
        """The ID of the owner's decision that started the run with a
        standing acceptance; None for a run without one. Call under the lock."""
        found = [d for d in self.ledger.query("Decision", run_id=run_id, action="start_run")
                 if d.get("standing_acceptance") is True]
        return found[0]["id"] if found else None

    @tool("coordinator", changes="attempt_id", waits=True)
    def publish_again(self, actor: Actor, attempt_id: str) -> dict:
        """Run the pack's publish step again for an accepted result whose
        publication holds no reference, or that has none (see
        arf.publish.run)."""
        return {"attempt_id": attempt_id,
                "publication": publish.shown(publish.run(self, attempt_id))}

    @tool("coordinator", "human_owner", "worker", "referee")
    def open_output(self, actor: Actor, sha256: str) -> bytes:
        """The full bytes of a stored artifact the caller may read: for a
        worker or referee, those of an attempt it works on; for the coordinator
        and the owner, also logged messages and checker drafts."""
        for art in self.ledger.query("Artifact", sha256=sha256):
            if self._may_read(actor, art):
                return self.ledger.get_artifact(sha256)
        if actor.role in ("coordinator", "human_owner") and (
                self.ledger.query("Message", content_sha256=sha256)
                or self.ledger.query("CheckerDraft", sha256=sha256)):
            return self.ledger.get_artifact(sha256)
        raise GuardError(f"no output with hash {sha256!r} that {actor.id} may read")

    def _may_read(self, actor: Actor, art: dict[str, Any]) -> bool:
        if actor.role in ("coordinator", "human_owner"):
            return True
        att = self.ledger.get("Attempt", art["attempt_id"])
        if actor.role == "worker":
            return (art["kind"] in WORKER_ARTIFACT_KINDS
                    and (att["claimed_by"] == actor.id
                         or actor.id in guards.attempt_authors(self.ledger, att)))
        if actor.role == "referee":
            return (art["kind"] in REFEREE_ARTIFACT_KINDS
                    and any(slot["referee"] == actor.id
                            for slot in att.get("review_slots") or []))
        return False

    # ---- service internals --------------------------------------------
    def log_message(self, run_id: str, sender: str, recipient: str, content: bytes) -> str:
        with self._lock:
            self._still_serving()
            digest = self.ledger.put_artifact(content)
            return self.ledger.create("Message", {
                "run_id": run_id, "sender": sender, "recipient": recipient,
                "content_sha256": digest}, SERVICE)

    def record_usage(self, run_id: str, agent_id: str, role: str, tokens: dict,
                     wall_clock_s: float, attempt_id: str | None = None,
                     message_ids: Sequence[str] = (), transcript: str | None = None) -> str:
        """Record usage read from a transcript: the tokens of the API messages
        `message_ids`, which the record names so that none is counted again."""
        with self._lock:
            self._still_serving()
            return self.ledger.create("Usage", {
                "run_id": run_id, "agent_id": agent_id, "role": role, "tokens": tokens,
                "wall_clock_s": wall_clock_s, "attempt_id": attempt_id,
                "message_ids": list(message_ids), "transcript": transcript}, SERVICE)

    def counted_messages(self, transcript: str, run_id: str | None = None) -> set[str]:
        """The IDs of the transcript's messages whose usage is recorded: in
        any run, or in `run_id` when it is given. Without `run_id` the answer
        also holds the messages that removed packs had counted."""
        filters = {"transcript": transcript} if run_id is None else {
            "transcript": transcript, "run_id": run_id}
        with self._lock:
            self._still_serving()
            counted = {message for usage in self.ledger.query("Usage", **filters)
                       for message in usage.get("message_ids") or ()}
            return counted | self.ledger.counted(transcript) if run_id is None else counted

    def run_is_open(self, run_id: str) -> bool:
        """Whether `run_id` names a run the owner has not ended. Not a tool."""
        with self._lock:
            self._still_serving()
            try:
                return self.ledger.get("Run", run_id)["state"] == "open"
            except KeyError:
                return False

    @tool("coordinator")
    def export(self, actor: Actor, run_id: str, dest: Path) -> dict:
        """Write an export of run `run_id` into the directory `dest`, replacing
        whatever an earlier export left there: the ledger's whole event log
        (`events.jsonl`), every artifact the run's records name (`artifacts/`,
        in the store's layout), each pack copy the run's checks used
        (`packs/<name>/<hash>/`), each branch definition of the run
        (`branches/<hash>/`), and `export.json`, which names the run and the
        version of the framework's package that wrote the export."""
        run = self._get("Run", run_id)
        events = self.ledger.export()
        records = self._records_of(run)
        hashes = sorted({sha for kind, rows in records.items() for row in rows
                         for sha in artifact_hashes(kind, row)})
        packs = {(run["pack"], run["pack_hash"])} | {
            (c["pack"], c["pack_hash"]) for c in records["CheckRun"]}
        dest = Path(dest)
        dest.parent.mkdir(parents=True, exist_ok=True)
        staging = Path(tempfile.mkdtemp(prefix=f".{dest.name}.", dir=dest.parent))
        try:
            with (staging / "events.jsonl").open("w", encoding="utf-8") as f:
                for event in events:
                    f.write(json.dumps(event, sort_keys=True) + "\n")
            for sha in hashes:
                source = self.ledger.artifact_path(sha)
                _require(source.is_file(), f"the artifact {sha} that run {run_id}'s records "
                                           "name is not in the artifact store")
                copy = staging / "artifacts" / sha[:2] / sha
                copy.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(source, copy)
            for name, digest in sorted(packs):
                try:
                    source = self.packs.at(name, digest).root
                except (KeyError, PackError) as exc:
                    raise GuardError(f"the pack copy {name} {digest} that run {run_id}'s checks "
                                     f"used cannot be exported: {exc}") from exc
                shutil.copytree(source, staging / "packs" / name / digest)
            for target in records["Target"]:
                if target["role"] != "branch":
                    continue
                root = staging / "branches" / target["definition_hash"]
                for name, sha in target["definition_files"].items():
                    (root / name).parent.mkdir(parents=True, exist_ok=True)
                    shutil.copyfile(self.ledger.artifact_path(sha), root / name)
            exported_at = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(self.clock()))
            (staging / "export.json").write_text(json.dumps(
                {"run_id": run_id, "exported_at": exported_at, "events": len(events),
                 "artifacts": len(hashes), "format": 1, "arf_version": arf_version()},
                indent=2) + "\n", encoding="utf-8")
            _replace_directory(staging, dest)
        finally:
            shutil.rmtree(staging, ignore_errors=True)
        return {"path": str(dest), "events": len(events), "artifacts": len(hashes)}

    @tool("coordinator")
    def report(self, actor: Actor, run_id: str, folder: Path) -> dict:
        """Export run `run_id` into `folder/export`, replacing an earlier
        export, and write its report, `folder/REPORT.md`, from that export
        alone. An `## Account` section in an earlier REPORT.md is kept."""
        folder = Path(folder)
        self.export(actor, run_id, folder / "export")
        return {"path": str(write_report(folder / "export", folder / "REPORT.md", run_id))}

    def _records_of(self, run: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
        """The records of a run, by kind: the run, its targets (the scoring
        target among them), their checker drafts and checkers, its attempts
        with their artifacts, checks, reviews and defects, its messages and
        the units it took."""
        targets = [self.ledger.get("Target", run["scoring_target_id"])]
        targets += self.ledger.query("Target", run_id=run["id"])
        target_ids = {t["id"] for t in targets}
        attempts = self.ledger.query("Attempt", run_id=run["id"])
        attempt_ids = {a["id"] for a in attempts}
        records: dict[str, list[dict[str, Any]]] = {
            "Run": [run], "Target": targets, "Attempt": attempts,
            "Message": self.ledger.query("Message", run_id=run["id"]),
            "Unit": self.ledger.query("Unit", run_id=run["id"])}
        for kind in ("CheckerDraft", "Checker"):
            records[kind] = [r for r in self.ledger.query(kind) if r["target_id"] in target_ids]
        for kind in ("Artifact", "CheckRun", "Review", "Defect"):
            records[kind] = [r for r in self.ledger.query(kind)
                             if r["attempt_id"] in attempt_ids]
        return records


def _replace_directory(new: Path, dest: Path) -> None:
    """Put the directory `new` at `dest`, removing what was there."""
    old = None
    if dest.exists():
        old = Path(tempfile.mkdtemp(prefix=f".{dest.name}.old.", dir=dest.parent))
        dest.rename(old / dest.name)
    new.rename(dest)
    if old is not None:
        shutil.rmtree(old, ignore_errors=True)
