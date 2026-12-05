"""The ledger's tools: one per service tool, plus `status`.

`remove_pack` is prepared by the service and carried out by the server,
which holds the project, both under one hold of the record; called without
the server, it is refused.

Each tool's input schema lists its arguments and allows no others, so no
argument can say who is calling. Content the service takes as bytes is given
as a `path` to a file or as `text`; a tool returns the bytes of a stored
output as text when they are UTF-8 and as base64 otherwise.
"""
from __future__ import annotations

import base64
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from .cyoda.ledger import CyodaLedger
from .ledger import Actor, GuardError
from .project import Project
from .removal import Removal
from .service import LedgerService, ask_the_owner

# The plugin's agent types and the role each acts in.
ROLE_OF_AGENT_TYPE = {
    "arf:worker": "worker",
    "arf:referee": "referee",
    "arf:checker-author": "checker_author",
}
# The tools that carry out a decision of the owner's.
OWNER_TOOLS = frozenset({"start_run", "freeze_checker", "accept_result", "approve_branch",
                         "set_mode", "end_run", "set_hidden", "remove_pack"})

STRING = {"type": "string"}
NUMBER = {"type": "number"}
BOOLEAN = {"type": "boolean"}
OBJECT = {"type": "object"}
STRINGS = {"type": "array", "items": STRING}
CONTENT = {"path": {"type": "string", "description": "A file holding the content; a relative "
                                                     "path is taken from the project"},
           "text": {"type": "string", "description": "The content as text"}}
# The owner's decision that an owner tool carries out.
DECISION = {"type": "object",
            "description": "The question put to the owner, their reply exactly as given, what "
                           "they were shown, and the options offered, in order, if any",
            "properties": {"question": STRING, "answer": STRING, "shown": STRING,
                           "options": STRINGS},
            "required": ["question", "answer"], "additionalProperties": False}

_JSON_TYPES = {"string": str, "number": (int, float), "boolean": bool, "object": dict,
               "array": list}


@dataclass(frozen=True)
class CallContext:
    """What the server knows about a call beyond its arguments: the run the
    calling session is attached to, and how the server prepares a removal
    with a given function of the service and carries it out on the project,
    returning the removal and the paths that remain."""
    attached_run: str | None = None
    remove: Callable[[Callable[[LedgerService], Removal]],
                     tuple[Removal, list[str]]] | None = None


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    owner: bool
    run: Callable[[LedgerService, Actor, dict, CallContext], Any]

    def call(self, svc: LedgerService, actor: Actor, args: dict,
             context: CallContext | None = None) -> Any:
        return self.run(svc, actor, args, context or CallContext())


def _schema(required: dict, optional: dict | None = None) -> dict:
    return {"type": "object", "properties": {**required, **(optional or {})},
            "required": list(required), "additionalProperties": False}


def resolve_input(args: dict, project: Path) -> bytes:
    """The content given as exactly one of `path` and `text`. A path is read
    as given; a relative one is taken from the `project` directory."""
    if ("path" in args) == ("text" in args):
        raise GuardError("give the content as exactly one of path or text")
    if "text" in args:
        try:
            return args["text"].encode("utf-8")
        except UnicodeEncodeError as exc:
            raise GuardError(f"the text is not valid Unicode: {exc.reason}") from exc
    given = args["path"]
    try:
        return (Path(project) / given).read_bytes()
    except OSError as exc:
        raise GuardError(f"{given!r} cannot be read: {exc.strerror}") from exc
    except ValueError as exc:  # a NUL in the path
        raise GuardError(f"{given!r} cannot be read: {exc}") from exc


def _takes_content(spec: ToolSpec) -> bool:
    return "path" in spec.input_schema["properties"]


def arguments(spec: ToolSpec, args: dict, project: Path) -> dict:
    """`args` checked against the tool's schema, with the content of a tool
    that takes some resolved into `content` (None when it is optional and
    not given). A relative `path` is taken from the `project` directory."""
    schema = spec.input_schema
    unknown = sorted(set(args) - set(schema["properties"]))
    if unknown:
        raise GuardError(f"{spec.name} takes no argument {', '.join(unknown)}")
    # The coordinator reads this refusal: the action is the owner's to decide.
    if spec.owner and not isinstance(args.get("decision"), dict):
        raise GuardError(ask_the_owner(spec.name))
    missing = [name for name in schema["required"] if name not in args]
    if missing:
        raise GuardError(f"{spec.name} needs {', '.join(missing)}")
    for name, value in args.items():
        expected = schema["properties"][name]["type"]
        if not isinstance(value, _JSON_TYPES[expected]) or (
                expected == "number" and isinstance(value, bool)):
            raise GuardError(f"{spec.name}: {name} must be a JSON {expected}")
        if expected == "array" and not all(isinstance(v, str) for v in value):
            raise GuardError(f"{spec.name}: {name} must be a list of strings")
    if not _takes_content(spec):
        return dict(args)
    given = "path" in args or "text" in args
    content = resolve_input(args, project) if given else None
    rest = {k: v for k, v in args.items() if k not in CONTENT}
    return {**rest, "content": content}


def _content(args: dict) -> bytes:
    if args["content"] is None:
        raise GuardError("give the content as exactly one of path or text")
    return args["content"]


def _optional(args: dict, **defaults: Any) -> dict:
    return {k: args.get(k, v) for k, v in defaults.items()}


def _open_output(svc: LedgerService, actor: Actor, args: dict, context: CallContext) -> dict:
    data = svc.open_output(actor, args["sha256"])
    try:
        return {"text": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(data).decode("ascii")}


def _for_the_coordinator(tool: str, actor: Actor) -> None:
    if actor.role != "coordinator":
        raise GuardError(f"{tool} is not a tool for role {actor.role!r}")


def _run_summary(svc: LedgerService, run_id: str | None) -> dict | None:
    if run_id is None:
        return None
    try:
        run = svc.ledger.get("Run", run_id)
    except KeyError:
        return None
    return {"id": run_id, "pack": run["pack"], "tier": run["tier"], "mode": run["mode"],
            "state": run["state"]}


def _status(svc: LedgerService, actor: Actor, args: dict, context: CallContext) -> dict:
    """The project, its store, the run the calling session is attached to,
    the run last worked on in the project, the runs not ended, and the packs
    in the project with the problems of any that cannot be used."""
    _for_the_coordinator("status", actor)
    project = Project(svc.project_dir)
    return {"project": str(project.root),
            "store": "cyoda" if isinstance(svc.ledger, CyodaLedger) else "file",
            "attached_run": _run_summary(svc, context.attached_run),
            "last_run": _run_summary(svc, project.last_run()),
            "open_runs": svc.open_runs(), "packs": project.packs()}


def status_before_record(project: Project, actor: Actor) -> dict:
    """`status` in a project whose record has not been created, answered
    without creating it: the store a new record would be kept on, and the
    packs in the project with the problems of any that cannot be used."""
    _for_the_coordinator("status", actor)
    return {"project": str(project.root), "store": None, "store_if_started": project.store,
            "attached_run": None, "last_run": None, "open_runs": [], "packs": project.packs()}


def _remove_pack(svc: LedgerService, actor: Actor, args: dict, context: CallContext) -> dict:
    """Prepare the removal through the service and carry it out through the
    server, under one hold of the record: the record without the pack, and
    its files deleted."""
    def prepare(service: LedgerService) -> Removal:
        return service.remove_pack(actor, args["pack"], args["also"], args["decision"])
    if context.remove is None:
        prepare(svc)  # what the service refuses is refused first
        raise GuardError("remove_pack is carried out by the ledger server, which holds the "
                         "project; nothing was changed")
    prepared, remaining = context.remove(prepare)
    return {"pack": prepared.pack, "removed": prepared.summary, "remaining_paths": remaining,
            "events": len(prepared.events)}


def _export(svc: LedgerService, actor: Actor, args: dict, context: CallContext) -> dict:
    """Write the run's export into `<project>/runs/<run_id>/export/`."""
    run_id = args["run_id"]
    return svc.export(actor, run_id, Path(svc.project_dir) / "runs" / run_id / "export")


def _report(svc: LedgerService, actor: Actor, args: dict, context: CallContext) -> dict:
    """Export the run into `<project>/runs/<run_id>/export/` and write its
    report, `<project>/runs/<run_id>/REPORT.md`."""
    run_id = args["run_id"]
    return svc.report(actor, run_id, Path(svc.project_dir) / "runs" / run_id)


_DEFINITIONS: list[tuple[str, str, dict, Callable]] = [
    # human owner
    ("start_run", "Start a run of a pack in the project at a tier and mode.",
     _schema({"pack": STRING, "tier": STRING, "mode": STRING, "decision": DECISION},
             {"budget": OBJECT, "mode_locked": BOOLEAN,
              "standing_acceptance": {"type": "boolean",
                                      "description": "Whether the owner's decision to start the "
                                                     "run also accepts, and so publishes, each "
                                                     "result the service's check verifies on "
                                                     "the run's scoring target; only for a pack "
                                                     "that permits it. Pass true only when the "
                                                     "owner's decision named it: the question "
                                                     "put to them asked for it and they agreed"}}),
     lambda s, a, x, c: s.start_run(a, x["pack"], x["tier"], x["mode"], x["decision"],
                                 **_optional(x, budget=None, mode_locked=False,
                                             standing_acceptance=False))),
    ("freeze_checker", "Freeze a self-tested checker draft as the target's checker.",
     _schema({"target_id": STRING, "draft_id": STRING, "decision": DECISION}),
     lambda s, a, x, c: s.freeze_checker(a, x["target_id"], x["draft_id"], x["decision"])),
    ("approve_branch", "Approve a branch target so that attempts on it can be accepted.",
     _schema({"target_id": STRING, "decision": DECISION}),
     lambda s, a, x, c: s.approve_branch(a, x["target_id"], x["decision"])),
    ("set_mode", "Change the mode of a run.",
     _schema({"run_id": STRING, "mode": STRING, "decision": DECISION}),
     lambda s, a, x, c: s.set_mode(a, x["run_id"], x["mode"], x["decision"])),
    ("accept_result", "Accept a verified attempt as a result.",
     _schema({"attempt_id": STRING, "decision": DECISION}),
     lambda s, a, x, c: s.accept_result(a, x["attempt_id"], x["decision"])),
    ("end_run", "End a run, which fixes its score.",
     _schema({"run_id": STRING, "decision": DECISION}),
     lambda s, a, x, c: s.end_run(a, x["run_id"], x["decision"])),
    ("set_hidden", "Hide an ended run from the case UI's views, or show it again.",
     _schema({"run_id": STRING, "hidden": BOOLEAN, "decision": DECISION}),
     lambda s, a, x, c: s.set_hidden(a, x["run_id"], x["hidden"], x["decision"])),
    ("remove_pack", "Remove a pack from the project for good: its records and events from "
                    "the ledger, its files and the confirmed working directories from disk.",
     _schema({"pack": STRING,
              "also": {**STRINGS, "description": "The candidate working directories the owner "
                                                 "confirmed, each by its path as "
                                                 "removal_plan lists it"},
              "decision": DECISION}),
     _remove_pack),
    # coordinator
    ("run_state", "Show a run's state, targets, attempts, best scores and score.",
     _schema({"run_id": STRING}),
     lambda s, a, x, c: s.run_state(a, x["run_id"])),
    ("removal_plan", "Show what removing a pack would delete and what stands in its way.",
     _schema({"pack": STRING}),
     lambda s, a, x, c: s.removal_plan(a, x["pack"])),
    ("query", "Return the named fields of the ledger records of a kind that match the filters.",
     _schema({"kind": STRING, "fields": STRINGS}, {"filters": OBJECT}),
     lambda s, a, x, c: s.query(a, x["kind"], x["fields"], x.get("filters"))),
    ("open_attempt", "Open an attempt on an instance of the run with a route and a brief.",
     _schema({"run_id": STRING, "instance": STRING, "route": STRING, "brief": STRING},
             {"target_id": STRING, "timebox_minutes": NUMBER}),
     lambda s, a, x, c: s.open_attempt(a, x["run_id"], x["instance"], x["route"], x["brief"],
                                       **_optional(x, target_id=None, timebox_minutes=None))),
    ("open_branch_target", "Open a branch target related to the run's scoring target, with "
                           "its definition.",
     _schema({"run_id": STRING, "statement": STRING, "relation": STRING, "reason": STRING,
              "definition": {"type": "string",
                             "description": "A directory holding branch.toml and fixtures/; a "
                                            "relative path is taken from the project"}}),
     lambda s, a, x, c: s.open_branch_target(a, x["run_id"], x["statement"], x["relation"],
                                          x["reason"], x["definition"])),
    ("compare_checkers", "Show each checker draft's self-test and where drafts by different "
                         "authors disagree.",
     _schema({"target_id": STRING}),
     lambda s, a, x, c: s.compare_checkers(a, x["target_id"])),
    ("close_attempt", "Move an open attempt to closed or known with evidence, or an attempt "
                      "in review or verified to refuted on a reproduced defect.",
     _schema({"attempt_id": STRING, "to": STRING, "evidence": OBJECT}),
     lambda s, a, x, c: s.close_attempt(a, x["attempt_id"], x["to"], x["evidence"])),
    ("assign_revision", "Free an attempt for a new worker to revise; one in review or "
                        "verified is reopened on a reproduced defect.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, c: s.assign_revision(a, x["attempt_id"])),
    ("next_unit", "Take the next unit of work for a run whose tier takes its instances from "
                  "the pack's source, and record it as an instance of the run; or learn when "
                  "to ask again.",
     _schema({"run_id": STRING}),
     lambda s, a, x, c: s.next_unit(a, x["run_id"])),
    ("release_unit", "Hand the unit a run holds back to the pack's source with one of the "
                     "pack's reasons.",
     _schema({"run_id": STRING, "unit": {"type": "string", "description": "The unit's ID"},
              "reason": STRING}),
     lambda s, a, x, c: s.release_unit(a, x["run_id"], x["unit"], x["reason"])),
    ("check_setup", "Run a pack's precondition as start_run would and see what it reports, "
                    "recording nothing.",
     _schema({"pack": STRING}, {"tier": STRING}),
     lambda s, a, x, c: s.check_setup(a, x["pack"], x.get("tier"))),
    ("publish_again", "Run the pack's publish step again for an accepted result whose "
                      "publication holds no reference; a step that already published it reports "
                      "that reference instead of publishing again.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, c: s.publish_again(a, x["attempt_id"])),
    ("usage", "Show a run's token usage and wall-clock time by role.",
     _schema({"run_id": STRING}),
     lambda s, a, x, c: s.usage(a, x["run_id"])),
    ("assign_review", "Open review slots on an attempt's candidate, one per check.",
     _schema({"attempt_id": STRING, "checks": STRINGS}),
     lambda s, a, x, c: s.assign_review(a, x["attempt_id"], x["checks"])),
    ("request_check", "Run the frozen checker on an attempt's candidate and record the verdict.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, c: s.request_check(a, x["attempt_id"])),
    # worker
    ("my_brief", "Claim an attempt and return its brief, instance and current claim.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, c: s.my_brief(a, x["attempt_id"])),
    ("submit_candidate", "Submit a candidate for the attempt you hold, given by path or as text.",
     _schema({"attempt_id": STRING, "claim": STRING, "replay_command": STRING},
             {**CONTENT, "notes": STRING}),
     lambda s, a, x, c: s.submit_candidate(a, x["attempt_id"], _content(x), x["claim"],
                                           x["replay_command"], **_optional(x, notes=""))),
    ("close_route", "Close the attempt you hold, stating the blocker, with an optional artifact.",
     _schema({"attempt_id": STRING, "blocker": STRING}, CONTENT),
     lambda s, a, x, c: s.close_route(a, x["attempt_id"], x["blocker"], x["content"])),
    ("self_check", "Run the frozen checker on a candidate, given by path or as text, without "
                   "submitting it.",
     _schema({"attempt_id": STRING}, CONTENT),
     lambda s, a, x, c: s.self_check(a, x["attempt_id"], _content(x))),
    # checker author
    ("target_spec", "Return a target's statement, claim format, specification and fixtures.",
     _schema({"target_id": STRING}),
     lambda s, a, x, c: s.target_spec(a, x["target_id"])),
    ("submit_checker", "Submit a checker draft, given by path or as text, with its command, "
                       "and run its self-test.",
     _schema({"target_id": STRING, "command": STRINGS}, CONTENT),
     lambda s, a, x, c: s.submit_checker(a, x["target_id"], _content(x), x["command"])),
    # referee
    ("my_assignment", "Take a review slot on an attempt and return the check assigned to you.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, c: s.my_assignment(a, x["attempt_id"])),
    ("submit_review", "Record your pass or fail review, with optional evidence by path or as "
                      "text.",
     _schema({"attempt_id": STRING, "result": STRING}, CONTENT),
     lambda s, a, x, c: s.submit_review(a, x["attempt_id"], x["result"], x["content"])),
    ("file_defect", "File a defect with its root cause and a minimal trace, given by path or "
                    "as text.",
     _schema({"attempt_id": STRING, "root_cause": STRING}, {**CONTENT, "stage": STRING}),
     lambda s, a, x, c: s.file_defect(a, x["attempt_id"], x["root_cause"], _content(x),
                                      **_optional(x, stage="review"))),
    # several roles
    ("open_output", "Return the full content of a stored output you may read.",
     _schema({"sha256": STRING}),
     _open_output),
    ("status", "Show the project, its ledger store, the attached and last runs, the open runs "
               "and the project's packs.",
     _schema({}),
     _status),
    ("export", "Write a run's export, its event log with the artifacts, pack copies and "
               "branch definitions its checks need, into the run's export folder in the "
               "project.",
     _schema({"run_id": STRING}),
     _export),
    ("report", "Export a run and write its report from the export into the run's folder in "
               "the project.",
     _schema({"run_id": STRING}),
     _report),
]

TOOLS: dict[str, ToolSpec] = {
    name: ToolSpec(name, description, schema, name in OWNER_TOOLS, call)
    for name, description, schema, call in _DEFINITIONS
}
