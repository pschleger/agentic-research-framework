"""PreToolUse hook: write who is calling into a ledger tool call.

Reads the hook payload on standard input and answers with the call's
arguments plus `_actor`, taken from what Claude Code reports about the
caller: the session, and for a subagent its ID and type (null for the main
session). The call is approved, so ledger tools raise no permission prompt.
A payload that cannot be read produces no output and the call goes through
unstamped; the ledger service says so.

Standard library only, so any python3 on the PATH runs it.
"""
import json
import sys


def main():
    try:
        payload = json.loads(sys.stdin.buffer.read().decode("utf-8"))
        arguments = dict(payload["tool_input"])
        arguments["_actor"] = {
            "session_id": payload["session_id"],
            "agent_id": payload.get("agent_id"),
            "agent_type": payload.get("agent_type"),
        }
        out = json.dumps({"hookSpecificOutput": {
            "hookEventName": "PreToolUse",
            "permissionDecision": "allow",
            "updatedInput": arguments,
        }})
    except Exception:
        return
    sys.stdout.write(out + "\n")


if __name__ == "__main__":
    main()
