"""UserPromptSubmit, SubagentStop and Stop hook: hand the ledger service what
it cannot see itself.

Appends one line to `<project>/.arf/inbox.jsonl`: the owner's prompt, or the
transcript of an agent that stopped, for its usage. A user turn that is a
background agent's completion notification is not the owner's and is left out. The line formats, and
the locks used here, are defined in `server/arf/inbox.py`. Nothing is
written unless an `arf-mcp` serves the project, which it marks with a shared
lock on `<project>/.arf/live`; so a project that never used the framework,
and a session in it that is not running the plugin's server, are left
alone. The project is `CLAUDE_PROJECT_DIR`, or the payload's `cwd`.

The line is appended holding an exclusive lock on the inbox, so that the
service does not empty the file under it; after a second without the lock
it is appended anyway.

Prints nothing (a UserPromptSubmit hook's output would reach the model) and
always exits 0.

Standard library only, so any python3 on the PATH runs it.
"""
import fcntl
import json
import os
import sys
import time

# Claude Code delivers a finished background agent's notification as a user
# turn that opens with this tag. The owner did not write it, and the agent's
# own records already hold what it reports, so it is not a message of theirs.
NOTIFICATION = "<task-notification>"

# How long to wait for the inbox's lock before appending without it.
LOCK_WAIT = 1.0


def record_of(payload):
    """The inbox record for a hook payload, or None."""
    event = payload.get("hook_event_name")
    session = payload["session_id"]
    if event == "UserPromptSubmit":
        prompt = payload["prompt"]
        if prompt.lstrip().startswith(NOTIFICATION):
            return None
        return {"kind": "prompt", "session_id": session, "prompt": prompt}
    if event in ("SubagentStop", "Stop"):
        transcript = payload.get("agent_transcript_path") or payload.get("transcript_path")
        if not transcript:
            return None
        return {"kind": "usage", "session_id": session,
                "agent_id": payload.get("agent_id"),
                "agent_type": payload.get("agent_type"),
                "transcript": transcript}
    return None


def served(arf):
    """Whether an arf-mcp serves the project: one holds a shared lock on
    `.arf/live`, so an exclusive lock cannot be had at once."""
    try:
        fd = os.open(os.path.join(arf, "live"), os.O_RDONLY)
    except OSError:
        return False
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except BlockingIOError:
        return True
    finally:
        os.close(fd)
    return False


def lock_briefly(fd):
    """Take the inbox's lock, waiting up to LOCK_WAIT for it; go on without
    it after that."""
    deadline = time.monotonic() + LOCK_WAIT
    while True:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return
        except BlockingIOError:
            if time.monotonic() >= deadline:
                return
            time.sleep(0.01)


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        project = os.environ.get("CLAUDE_PROJECT_DIR") or payload["cwd"]
        arf = os.path.join(project, ".arf")
        record = record_of(payload)
        if record is None or not served(arf):
            return
        line = (json.dumps(record) + "\n").encode("utf-8")
        fd = os.open(os.path.join(arf, "inbox.jsonl"),
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            lock_briefly(fd)
            while line:
                line = line[os.write(fd, line):]
        finally:
            os.close(fd)
    except Exception:
        pass


if __name__ == "__main__":
    main()
