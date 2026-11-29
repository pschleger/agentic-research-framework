"""The ledger's MCP tools: one per service tool, plus `status`.

Each tool's input schema lists its arguments and allows no others, so no
argument can say who is calling. Content the service takes as bytes crosses
the boundary as a `path` to a file in the session's project or as `text`; a
tool returns the bytes of a stored output as text when they are UTF-8 and as
base64 otherwise.
"""
from __future__ import annotations

import base64
import os
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from . import sandbox
from .cyoda.ledger import CyodaLedger
from .identity import Session
from .ledger import Actor, GuardError
from .reports import OWNER_TOOLS
from .service import LedgerService

STRING = {"type": "string"}
NUMBER = {"type": "number"}
BOOLEAN = {"type": "boolean"}
OBJECT = {"type": "object"}
STRINGS = {"type": "array", "items": STRING}
CONTENT = {"path": {"type": "string", "description": "A file in the project holding the content"},
           "text": {"type": "string", "description": "The content as text"}}

_JSON_TYPES = {"string": str, "number": (int, float), "boolean": bool, "object": dict,
               "array": list}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    input_schema: dict
    owner: bool
    call: Callable[[LedgerService, Actor, dict, Session], Any]


def _schema(required: dict, optional: dict | None = None) -> dict:
    return {"type": "object", "properties": {**required, **(optional or {})},
            "required": list(required), "additionalProperties": False}


def _identity(found: os.stat_result) -> tuple[int, int]:
    return found.st_dev, found.st_ino


def _within(path: Path, root: Path) -> bool:
    """Whether `path` is `root` or lies under it. Directories are compared by
    file identity, not by name, so a spelling that differs in case or Unicode
    normalisation on a filesystem that ignores the difference is still found."""
    try:
        target = _identity(os.stat(root))
    except OSError:
        return False
    for candidate in (path, *path.parents):
        try:
            found = os.stat(candidate)
        except OSError:
            continue
        if _identity(found) == target:
            return True
    return False


class _Refused(Exception):
    """Why a path is not taken, as the rest of a sentence about it."""


def _inside_project(given: str, project: Path) -> list[str]:
    """The components of `given` below the project's root, read as text: `.`
    and `..` are resolved by name. An absolute path is one of the project when
    one of its leading directories is the project's root."""
    if not os.path.isabs(given):
        parts = os.path.normpath(given).split(os.sep)
        return [] if parts == ["."] else parts
    path = Path(os.path.normpath(given))
    root = _identity(os.stat(project))
    # The outermost match, so that a link inside the project back to its root
    # stays in the part that is walked.
    for prefix in reversed((path, *path.parents)):
        try:
            if _identity(os.stat(prefix)) == root:
                return list(path.relative_to(prefix).parts)
        except OSError:
            break
    return [".."]


def _read_inside(project: Path, parts: list[str], data_dir: Path) -> bytes:
    """The bytes of the regular file at `parts` below `project`. Each
    component is opened from the descriptor of the one before it and never
    through a symbolic link, so the file checked is the file read."""
    try:
        hidden = _identity(os.stat(data_dir))
    except OSError:
        hidden = None
    flags = os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC
    current = os.open(project, os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC)
    try:
        for position, name in enumerate(parts):
            last = position == len(parts) - 1
            try:
                opened = os.open(name, flags | (os.O_NONBLOCK if last else os.O_DIRECTORY),
                                 dir_fd=current)
            except OSError:
                try:
                    link = stat.S_ISLNK(os.lstat(name, dir_fd=current).st_mode)
                except OSError:
                    link = False
                if link:
                    raise _Refused(f"passes through the symbolic link "
                                   f"{os.path.join(*parts[:position + 1])}") from None
                raise
            os.close(current)
            current = opened
            found = os.fstat(current)
            if _identity(found) == hidden:
                raise _Refused("lies in the server's data directory")
        if not stat.S_ISREG(os.fstat(current).st_mode):
            raise _Refused("is not a regular file")
        with os.fdopen(os.dup(current), "rb") as stream:
            return stream.read()
    finally:
        os.close(current)


def resolve_input(session: Session, args: dict, data_dir: Path) -> bytes:
    """The content given as exactly one of `path` and `text`. A path names a
    regular file inside the session's project and outside the server's data
    directory, reached without passing through a symbolic link."""
    if ("path" in args) == ("text" in args):
        raise GuardError("give the content as exactly one of path or text")
    if "text" in args:
        try:
            return args["text"].encode("utf-8")
        except UnicodeEncodeError as exc:
            raise GuardError(f"the text is not valid Unicode: {exc.reason}") from exc
    given, project = args["path"], Path(session.project)
    try:
        if _within(project, Path(data_dir)):
            raise _Refused("lies in the server's data directory")
        parts = _inside_project(given, project)
        if not parts or parts[0] == "..":
            raise _Refused(f"is not a file inside the project {project}")
        return _read_inside(project, parts, Path(data_dir))
    except _Refused as exc:
        raise GuardError(f"{given!r} {exc}") from None
    except OSError as exc:
        raise GuardError(f"{given!r} cannot be read: {exc.strerror}") from exc
    except ValueError as exc:  # a NUL, or text that is not a file name
        raise GuardError(f"{given!r} cannot be read: {exc}") from exc


def _takes_content(spec: ToolSpec) -> bool:
    return "path" in spec.input_schema["properties"]


def arguments(spec: ToolSpec, session: Session, args: dict, data_dir: Path) -> dict:
    """`args` checked against the tool's schema, with the content of a tool
    that takes some resolved into `content` (None when it is optional and
    not given)."""
    schema = spec.input_schema
    unknown = sorted(set(args) - set(schema["properties"]))
    if unknown:
        raise GuardError(f"{spec.name} takes no argument {', '.join(unknown)}")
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
    content = resolve_input(session, args, data_dir) if given else None
    rest = {k: v for k, v in args.items() if k not in CONTENT}
    return {**rest, "content": content}


def _content(args: dict) -> bytes:
    if args["content"] is None:
        raise GuardError("give the content as exactly one of path or text")
    return args["content"]


def _optional(args: dict, **defaults: Any) -> dict:
    return {k: args.get(k, v) for k, v in defaults.items()}


def _query(svc: LedgerService, actor: Actor, args: dict) -> list:
    filters = args.get("filters", {})
    clash = sorted({"actor", "kind", "fields"} & set(filters))
    if clash:
        raise GuardError(f"query cannot filter on {', '.join(clash)}")
    return svc.query(actor, args["kind"], args["fields"], **filters)


def _open_output(svc: LedgerService, actor: Actor, args: dict, _: Session) -> dict:
    data = svc.open_output(actor, args["sha256"])
    try:
        return {"text": data.decode("utf-8")}
    except UnicodeDecodeError:
        return {"base64": base64.b64encode(data).decode("ascii")}


def _status(svc: LedgerService, actor: Actor, args: dict, session: Session) -> dict:
    if actor.role != "coordinator":
        raise GuardError(f"status is not a tool for role {actor.role!r}")
    return {"session": session.id, "run": session.run_id, "sandbox": sandbox.kind(),
            "store": "cyoda" if isinstance(svc.ledger, CyodaLedger) else "file",
            "packs": svc.packs.names()}


_DEFINITIONS: list[tuple[str, str, dict, Callable]] = [
    # human owner
    ("start_run", "Start a run of a registered pack at a tier and mode.",
     _schema({"pack": STRING, "tier": STRING, "mode": STRING},
             {"budget": OBJECT, "mode_locked": BOOLEAN}),
     lambda s, a, x, _: s.start_run(a, x["pack"], x["tier"], x["mode"],
                                    **_optional(x, budget=None, mode_locked=False))),
    ("freeze_checker", "Freeze a self-tested checker draft as the target's checker.",
     _schema({"target_id": STRING, "draft_id": STRING}),
     lambda s, a, x, _: s.freeze_checker(a, x["target_id"], x["draft_id"])),
    ("approve_branch", "Approve a branch target so that attempts on it can be accepted.",
     _schema({"target_id": STRING}),
     lambda s, a, x, _: s.approve_branch(a, x["target_id"])),
    ("set_mode", "Change the mode of a run.",
     _schema({"run_id": STRING, "mode": STRING}),
     lambda s, a, x, _: s.set_mode(a, x["run_id"], x["mode"])),
    ("accept_result", "Accept a verified attempt as a result.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, _: s.accept_result(a, x["attempt_id"])),
    # coordinator
    ("run_state", "Show a run's targets, attempts and best scores, and attach this session to it.",
     _schema({"run_id": STRING}),
     lambda s, a, x, _: s.run_state(a, x["run_id"])),
    ("query", "Return the named fields of the ledger records of a kind that match the filters.",
     _schema({"kind": STRING, "fields": STRINGS}, {"filters": OBJECT}),
     lambda s, a, x, _: _query(s, a, x)),
    ("open_attempt", "Open an attempt on an instance of the run with a route and a brief.",
     _schema({"run_id": STRING, "instance": STRING, "route": STRING, "brief": STRING},
             {"target_id": STRING, "timebox_minutes": NUMBER}),
     lambda s, a, x, _: s.open_attempt(a, x["run_id"], x["instance"], x["route"], x["brief"],
                                       **_optional(x, target_id=None, timebox_minutes=None))),
    ("open_branch_target", "Open a branch target related to the run's scoring target.",
     _schema({"run_id": STRING, "statement": STRING, "relation": STRING, "reason": STRING}),
     lambda s, a, x, _: s.open_branch_target(a, x["run_id"], x["statement"], x["relation"],
                                             x["reason"])),
    ("compare_checkers", "Show each checker draft's self-test and where drafts by different "
                         "authors disagree.",
     _schema({"target_id": STRING}),
     lambda s, a, x, _: s.compare_checkers(a, x["target_id"])),
    ("close_attempt", "Move an open attempt to closed or known with evidence, or an attempt "
                      "in review or verified to refuted on a reproduced defect.",
     _schema({"attempt_id": STRING, "to": STRING, "evidence": OBJECT}),
     lambda s, a, x, _: s.close_attempt(a, x["attempt_id"], x["to"], x["evidence"])),
    ("assign_revision", "Free an attempt for a new worker to revise; one in review or "
                        "verified is reopened on a reproduced defect.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, _: s.assign_revision(a, x["attempt_id"])),
    ("usage", "Show a run's token usage and wall-clock time by role.",
     _schema({"run_id": STRING}),
     lambda s, a, x, _: s.usage(a, x["run_id"])),
    ("assign_review", "Open review slots on an attempt's candidate, one per check.",
     _schema({"attempt_id": STRING, "checks": STRINGS}),
     lambda s, a, x, _: s.assign_review(a, x["attempt_id"], x["checks"])),
    ("request_check", "Run the frozen checker on an attempt's candidate and record the verdict.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, _: s.request_check(a, x["attempt_id"])),
    # worker
    ("my_brief", "Claim an attempt and return its brief, instance and current claim.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, _: s.my_brief(a, x["attempt_id"])),
    ("submit_candidate", "Submit a candidate for the attempt you hold, given by path or as text.",
     _schema({"attempt_id": STRING, "claim": STRING, "replay_command": STRING},
             {**CONTENT, "notes": STRING}),
     lambda s, a, x, _: s.submit_candidate(a, x["attempt_id"], _content(x), x["claim"],
                                           x["replay_command"], **_optional(x, notes=""))),
    ("close_route", "Close the attempt you hold, stating the blocker, with an optional artifact.",
     _schema({"attempt_id": STRING, "blocker": STRING}, CONTENT),
     lambda s, a, x, _: s.close_route(a, x["attempt_id"], x["blocker"], x["content"])),
    ("self_check", "Run the frozen checker on a candidate, given by path or as text, without "
                   "submitting it.",
     _schema({"attempt_id": STRING}, CONTENT),
     lambda s, a, x, _: s.self_check(a, x["attempt_id"], _content(x))),
    # checker author
    ("target_spec", "Return a target's statement, claim format, specification and fixtures.",
     _schema({"target_id": STRING}),
     lambda s, a, x, _: s.target_spec(a, x["target_id"])),
    ("submit_checker", "Submit a checker draft, given by path or as text, with its command, "
                       "and run its self-test.",
     _schema({"target_id": STRING, "command": STRINGS}, CONTENT),
     lambda s, a, x, _: s.submit_checker(a, x["target_id"], _content(x), x["command"])),
    # referee
    ("my_assignment", "Take a review slot on an attempt and return the check assigned to you.",
     _schema({"attempt_id": STRING}),
     lambda s, a, x, _: s.my_assignment(a, x["attempt_id"])),
    ("submit_review", "Record your pass or fail review, with optional evidence by path or as "
                      "text.",
     _schema({"attempt_id": STRING, "result": STRING}, CONTENT),
     lambda s, a, x, _: s.submit_review(a, x["attempt_id"], x["result"], x["content"])),
    ("file_defect", "File a defect with its root cause and a minimal trace, given by path or "
                    "as text.",
     _schema({"attempt_id": STRING, "root_cause": STRING}, {**CONTENT, "stage": STRING}),
     lambda s, a, x, _: s.file_defect(a, x["attempt_id"], x["root_cause"], _content(x),
                                      **_optional(x, stage="review"))),
    # several roles
    ("open_output", "Return the full content of a stored output you may read.",
     _schema({"sha256": STRING}),
     _open_output),
    ("status", "Show this session, its run, the execution sandbox, the ledger store and the "
               "registered packs.",
     _schema({}),
     _status),
]

TOOLS: dict[str, ToolSpec] = {
    name: ToolSpec(name, description, schema, name in OWNER_TOOLS, call)
    for name, description, schema, call in _DEFINITIONS
}


def attached_run(name: str, args: dict, result: Any) -> str | None:
    """The run a call attaches the session to: the new run for `start_run`,
    the named run for `run_state`, and none for every other tool."""
    if name == "start_run":
        return result["run_id"]
    if name == "run_state":
        return args["run_id"]
    return None
