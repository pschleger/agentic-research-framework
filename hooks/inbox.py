"""UserPromptSubmit, SubagentStop and Stop hook: hand the ledger service what
it cannot see itself.

Appends one line to `<project>/.arf/inbox.jsonl`: the owner's prompt, or the
transcript of an agent that stopped, for its usage. The line formats are
defined in `server/arf/inbox.py`. Nothing is written unless `<project>/.arf/`
already exists, so a project that never used the framework is left alone.
The project is `CLAUDE_PROJECT_DIR`, or the payload's `cwd`.

Prints nothing (a UserPromptSubmit hook's output would reach the model) and
always exits 0.

Standard library only, so any python3 on the PATH runs it.
"""
import json
import os
import sys


def record_of(payload):
    """The inbox record for a hook payload, or None."""
    event = payload.get("hook_event_name")
    session = payload["session_id"]
    if event == "UserPromptSubmit":
        return {"kind": "prompt", "session_id": session, "prompt": payload["prompt"]}
    if event in ("SubagentStop", "Stop"):
        transcript = payload.get("agent_transcript_path") or payload.get("transcript_path")
        if not transcript:
            return None
        return {"kind": "usage", "session_id": session,
                "agent_id": payload.get("agent_id"),
                "agent_type": payload.get("agent_type"),
                "transcript": transcript}
    return None


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        project = os.environ.get("CLAUDE_PROJECT_DIR") or payload["cwd"]
        arf = os.path.join(project, ".arf")
        if not os.path.isdir(arf):
            return
        record = record_of(payload)
        if record is None:
            return
        line = (json.dumps(record) + "\n").encode("utf-8")
        fd = os.open(os.path.join(arf, "inbox.jsonl"),
                     os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o644)
        try:
            while line:
                line = line[os.write(fd, line):]
        finally:
            os.close(fd)
    except Exception:
        pass


if __name__ == "__main__":
    main()
