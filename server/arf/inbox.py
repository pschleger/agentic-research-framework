"""The inbox: what the plugin's hooks hand to the ledger service.

The hooks do not talk to the service. They append lines to
`<project>/.arf/inbox.jsonl`, and only when `.arf/` exists, so a project
that never used the framework is left untouched. The service reads the new
lines before it handles each tool call. Each line is one JSON object:

    {"kind": "prompt", "prompt": <str>}
        a message the owner sent to the main session (UserPromptSubmit)

    {"kind": "usage", "agent_id": <str | null>, "agent_type": <str | null>,
     "transcript": <str>}
        an agent's transcript to read usage from: a subagent's ID, type and
        transcript (SubagentStop), or for the main session null, null and
        its transcript (Stop)

A line is appended in one write ending with a newline. The service keeps the
byte offset it has read up to in `.arf/inbox.offset`.
"""
from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

from .project import Project
from .service import LedgerService
from .tools import ROLE_OF_AGENT_TYPE
from .usage import record_transcript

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


def _handle(service: LedgerService, run_id: str, record: Any) -> bool:
    """Record one inbox record for the run. False for a record that is not
    well formed, or whose transcript cannot be read."""
    if not isinstance(record, dict):
        return False
    if record.get("kind") == "prompt" and isinstance(record.get("prompt"), str):
        # A prompt cut inside a surrogate pair is kept exactly as sent.
        service.log_message(run_id, "owner", MAIN_SESSION,
                            record["prompt"].encode("utf-8", errors="surrogatepass"))
        return True
    agent_id, agent_type = record.get("agent_id"), record.get("agent_type")
    transcript = record.get("transcript")
    if not (record.get("kind") == "usage" and isinstance(transcript, str)
            and _optional_text(agent_id) and _optional_text(agent_type)):
        return False
    if agent_id is None and agent_type is None:
        agent_id, role, attempt = MAIN_SESSION, "coordinator", None
    else:
        # Usage is recorded, not policed: an agent type the plugin does not
        # define is recorded under its own name.
        role = ROLE_OF_AGENT_TYPE.get(agent_type, agent_type)
        attempt = _held_attempt(service, run_id, agent_id) if agent_id is not None else None
    try:
        record_transcript(service, run_id, transcript, agent_id, role, attempt)
    except (OSError, ValueError):  # unreadable, or a path open() rejects
        return False
    return True


def drain(project: Project, service: LedgerService) -> int:
    """Record the inbox's new lines for the project's attached run and
    return how many were recorded. A line that is not a record, and every
    line read while no run is attached, is passed over; a line not yet
    ended by its newline is left for the next drain."""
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
    run_id = project.attached_run()
    handled = 0
    for line in data.split(b"\n")[:-1]:  # the last piece has no newline yet
        offset += len(line) + 1
        if run_id is not None:
            try:
                record = json.loads(line.decode("utf-8", errors="surrogatepass"))
            except ValueError:
                record = None
            handled += _handle(service, run_id, record)
        partial = offset_path.with_name(offset_path.name + ".partial")
        partial.write_text(str(offset), encoding="ascii")
        os.replace(partial, offset_path)
    return handled
