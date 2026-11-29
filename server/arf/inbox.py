"""The inbox: what the plugin's hooks hand to the ledger service.

The hooks do not talk to the service. They append lines to
`<project>/.arf/inbox.jsonl`, and only when `.arf/` exists, so a project
that never used the framework is left untouched. The service reads the new
lines before it handles each tool call, and once more as it ends. Each line
is one JSON object, carrying the Claude Code session it comes from:

    {"kind": "prompt", "session_id": <str>, "prompt": <str>}
        a message the owner sent to the main session (UserPromptSubmit)

    {"kind": "usage", "session_id": <str>, "agent_id": <str | null>,
     "agent_type": <str | null>, "transcript": <str>}
        an agent's transcript to read usage from: a subagent's ID, type and
        transcript (SubagentStop), or for the main session null, null and
        its transcript (Stop)

A line is appended in one write ending with a newline. The service keeps the
byte offset it has read up to in `.arf/inbox.offset`.

A line is recorded for the run its session is attached to, while that run is
open. Once the run has ended, only usage from a transcript the run already
counts is recorded, so the session's last turn is kept. Every other line is
read and passed over.
"""
from __future__ import annotations

import json
import logging
import os
from pathlib import Path
from typing import Any, Mapping

from .cyoda.client import CyodaError
from .cyoda.ledger import LedgerHalted
from .project import Project
from .service import LedgerService
from .tools import ROLE_OF_AGENT_TYPE
from .usage import new_usage

log = logging.getLogger(__name__)

# What a failing store raises when a line is recorded. The line is kept for
# the next drain.
STORE_FAILURES = (OSError, CyodaError, LedgerHalted)

# The main session's ID in the record: the coordinator.
MAIN_SESSION = "coordinator"


def append(project_root: str | Path, record: dict) -> None:
    """Append `record` to the project's inbox, if the project has a record."""
    arf = Path(project_root) / ".arf"
    if not arf.is_dir():
        return
    line = (json.dumps(record) + "\n").encode("utf-8", errors="surrogatepass")
    fd = os.open(arf / "inbox.jsonl", os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
    try:
        os.write(fd, line)
    finally:
        os.close(fd)


def _held_attempt(service: LedgerService, run_id: str, agent_id: str) -> str | None:
    """The attempt of the run that the agent claimed or holds a review slot on."""
    for att in service.ledger.query("Attempt", run_id=run_id):
        if att["claimed_by"] == agent_id or any(
                slot["referee"] == agent_id for slot in att.get("review_slots") or []):
            return att["id"]
    return None


def _optional_text(value: Any) -> bool:
    return value is None or isinstance(value, str)


def _handle(service: LedgerService, attached: Mapping[str, str], record: Any) -> bool:
    """Record one inbox record for the run its session is attached to. False
    for a record that is not well formed, that belongs to no attached run, or
    whose transcript cannot be read. A failing store raises."""
    if not isinstance(record, dict) or record.get("session_id") not in attached:
        return False
    run_id = attached[record["session_id"]]
    is_open = service.run_is_open(run_id)
    if record.get("kind") == "prompt" and isinstance(record.get("prompt"), str):
        if not is_open:
            return False
        # A prompt cut inside a surrogate pair is kept exactly as sent.
        service.log_message(run_id, "owner", MAIN_SESSION,
                            record["prompt"].encode("utf-8", errors="surrogatepass"))
        return True
    agent_id, agent_type = record.get("agent_id"), record.get("agent_type")
    transcript = record.get("transcript")
    if not (record.get("kind") == "usage" and isinstance(transcript, str)
            and _optional_text(agent_id) and _optional_text(agent_type)):
        return False
    if not (is_open or service.counted_messages(transcript, run_id)):
        return False
    if agent_id is None and agent_type is None:
        agent_id, role, attempt = MAIN_SESSION, "coordinator", None
    else:
        # Usage is recorded, not policed: an agent type the plugin does not
        # define is recorded under its own name.
        role = ROLE_OF_AGENT_TYPE.get(agent_type, agent_type)
        attempt = _held_attempt(service, run_id, agent_id) if agent_id is not None else None
    try:
        tokens, seconds, new = new_usage(service, transcript)
    except (OSError, ValueError):  # unreadable, or a path open() rejects
        return False
    if new:
        service.record_usage(run_id, agent_id, role, tokens, seconds, attempt,
                             message_ids=sorted(new), transcript=transcript)
    return True


def drain(project: Project, service: LedgerService, attached: Mapping[str, str]) -> int:
    """Record the inbox's new lines for the runs their sessions are attached
    to (`attached` maps a session ID to its run) and return how many were
    recorded. Lines that are not records, or that are not to be recorded,
    are passed over. A line not yet ended by its newline, and a line the
    store fails to record, are left for the next drain."""
    inbox, offset_path = project.arf / "inbox.jsonl", project.arf / "inbox.offset"
    try:
        offset = int(offset_path.read_text(encoding="ascii"))
    except (FileNotFoundError, ValueError):
        offset = 0
    try:
        with inbox.open("rb") as f:
            if offset > os.fstat(f.fileno()).st_size:  # the inbox was replaced
                offset = 0
            f.seek(offset)
            data = f.read()
    except FileNotFoundError:
        return 0
    except OSError as exc:
        log.warning("the inbox cannot be read, and is left for the next drain: %s", exc)
        return 0
    handled = 0
    partial = offset_path.with_name(offset_path.name + ".partial")
    for line in data.split(b"\n")[:-1]:  # the last piece has no newline yet
        try:
            record = json.loads(line.decode("utf-8", errors="surrogatepass"))
        except ValueError:
            record = None
        try:
            handled += _handle(service, attached, record)
            offset += len(line) + 1
            partial.write_text(str(offset), encoding="ascii")
            os.replace(partial, offset_path)
        except STORE_FAILURES as exc:
            log.warning("an inbox line was not recorded, or not marked read, and is left for "
                        "the next drain: %s", exc)
            break
    return handled
