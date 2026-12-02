"""The inbox: what the plugin's hooks hand to the ledger service.

The hooks do not talk to the service. They append lines to
`<project>/.arf/inbox.jsonl`, and only while an `arf-mcp` serves the
project: every server holds a shared lock on `.arf/live` for as long as it
runs, from its start when `.arf/` exists then, or else from the moment it
creates the record. A hook that can take an exclusive lock on `.arf/live`
at once finds no server, and writes nothing; so does a hook in a project
with no `.arf/`. A session in the project that is not running the plugin's
server leaves nothing behind.

Each line is one JSON object, carrying the Claude Code session it comes from:

    {"kind": "prompt", "session_id": <str>, "prompt": <str>}
        a message the owner sent to the main session (UserPromptSubmit)

    {"kind": "usage", "session_id": <str>, "agent_id": <str | null>,
     "agent_type": <str | null>, "transcript": <str>}
        an agent's transcript to read usage from: a subagent's ID, type and
        transcript (SubagentStop), or for the main session null, null and
        its transcript (Stop)

A hook appends its line in writes ending with a newline, holding an
exclusive lock on the inbox file; if it cannot have the lock within a
second it appends without it. The service reads the new lines before it
handles each tool call, and once more as it ends, keeping the byte offset it
has read up to in `.arf/inbox.offset`. When it has read the inbox to its
end, it empties the file and resets the offset, under the same lock taken
without waiting, and only if the file holds no more than it read; when the
lock is held, it leaves the file for a later drain. A server leaving the
project, whether or not it opened the record, drops its shared lock on
`.arf/live` and then tries an exclusive one without waiting: holding it
means no server is running, so no running session has a line to lose, and
it empties the inbox and resets the offset under the inbox's lock.

A line is recorded for the run its session is attached to, while that run
is open. Once the run has ended, only usage from a transcript the run
already counts is recorded, so the session's last turn is kept. How a
session is attached is described in arf.mcp_server. Until it is attached,
the lines of the session making a call wait in the inbox, with every line
after them. A call that attaches the session by changing an open run's
record records them for that run, so that a session carrying on after its
server restarted loses nothing; `start_run` and `run_state` read past them,
so the owner's messages are recorded from the moment the session starts or
resumes a run. As the server ends they are read with the rest. Every other
line is read and passed over.
"""
from __future__ import annotations

import errno
import fcntl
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

# The file every server serving the project holds a shared lock on.
LIVE = "live"


def announce(arf: Path) -> int | None:
    """Mark the project as served by this process, for as long as it runs or
    until the returned descriptor is closed: a shared lock on `.arf/live`.
    None when the project has no `.arf/`, or the mark cannot be made."""
    if not arf.is_dir():
        return None
    try:
        fd = os.open(arf / LIVE, os.O_RDWR | os.O_CREAT, 0o644)
    except OSError as exc:
        log.warning("the project cannot be marked as served, so the hooks will not write "
                    "to its inbox: %s", exc)
        return None
    try:
        # A hook holds its exclusive lock for a moment only.
        fcntl.flock(fd, fcntl.LOCK_SH)
    except OSError as exc:
        os.close(fd)
        log.warning("the project cannot be marked as served, so the hooks will not write "
                    "to its inbox: %s", exc)
        return None
    return fd


def served(arf: Path) -> bool:
    """Whether a process holds the shared lock on `.arf/live`: a session
    serves the project. Takes no lock that outlasts the call and never
    creates the file."""
    try:
        fd = os.open(arf / LIVE, os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError as exc:
        return exc.errno in (errno.EAGAIN, errno.EWOULDBLOCK)
    finally:
        os.close(fd)
    return False


def leave(arf: Path, served: int) -> None:
    """Stop marking the project as served by this process (`served` is what
    `announce` returned). If no other server serves it now, empty the inbox:
    no running session has a line in it that a server could still record."""
    os.close(served)
    try:
        fd = os.open(arf / LIVE, os.O_RDONLY)
    except OSError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:  # another server serves the project
            return
        _empty(arf / "inbox.jsonl", arf / "inbox.offset")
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


def _waits(record: Any, attached: Mapping[str, str], caller: str | None) -> bool:
    """Whether `record` is a line of the calling session while it is attached
    to no run."""
    return (caller is not None and caller not in attached and isinstance(record, dict)
            and record.get("session_id") == caller)


def _write_offset(offset_path: Path, offset: int) -> None:
    partial = offset_path.with_name(offset_path.name + ".partial")
    partial.write_text(str(offset), encoding="ascii")
    os.replace(partial, offset_path)


def _empty(inbox: Path, offset_path: Path, offset: int | None = None) -> None:
    """Empty the inbox if no hook holds it and, when `offset` is given, it
    holds nothing beyond `offset`, the point it was read to. The offset is
    reset first: a failure between the two steps reads lines again rather
    than losing any."""
    try:
        fd = os.open(inbox, os.O_WRONLY)
    except OSError:
        return
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return
        if offset is not None and os.fstat(fd).st_size != offset:
            return
        _write_offset(offset_path, 0)
        os.ftruncate(fd, 0)
    except OSError as exc:
        log.warning("the inbox was read but not emptied: %s", exc)
    finally:
        os.close(fd)


def drain(project: Project, service: LedgerService, attached: Mapping[str, str],
          caller: str | None = None) -> int:
    """Record the inbox's new lines for the runs their sessions are attached
    to (`attached` maps a session ID to its run) and return how many were
    recorded. `caller` is the session making the tool call the drain comes
    before: while it is attached to no run, its first line and every line
    after it wait for a later drain. Lines that are not records, or that are
    not to be recorded, are passed over. A line not yet ended by its
    newline, and a line the store fails to record, are left for the next
    drain. An inbox read to its end is emptied."""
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
    handled, end = 0, offset + len(data)
    for line in data.split(b"\n")[:-1]:  # the last piece has no newline yet
        try:
            record = json.loads(line.decode("utf-8", errors="surrogatepass"))
        except ValueError:
            record = None
        if _waits(record, attached, caller):
            break
        try:
            handled += _handle(service, attached, record)
            offset += len(line) + 1
            _write_offset(offset_path, offset)
        except STORE_FAILURES as exc:
            log.warning("an inbox line was not recorded, or not marked read, and is left for "
                        "the next drain: %s", exc)
            break
    if offset == end and end > 0:
        _empty(inbox, offset_path, offset)
    return handled
