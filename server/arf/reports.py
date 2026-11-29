"""Hook reports: who is calling a tool, from Claude Code's own PreToolUse report."""
import threading
import time

from arf.ledger import Actor

ROLE_OF_AGENT_TYPE = {
    "arf:worker": "worker",
    "arf:referee": "referee",
    "arf:checker-author": "checker_author",
}
OWNER_TOOLS = frozenset({"start_run", "freeze_checker", "accept_result", "approve_branch", "set_mode"})
TOOL_PREFIX = "mcp__plugin_arf_ledger__"


class Refused(Exception):
    """A tool call has no acceptable caller."""


class ReportStore:
    """PreToolUse reports keyed by (session, tool_use_id), each used once."""

    def __init__(self, wait_s: float = 2.0, keep_s: float = 300.0, clock=time.monotonic):
        self._wait_s = wait_s
        self._keep_s = keep_s
        self._clock = clock
        self._cond = threading.Condition()
        self._entries: dict[tuple[str, str], tuple[float, dict]] = {}

    def _drop_old(self) -> None:
        cutoff = self._clock() - self._keep_s
        for key in [k for k, (t, _) in self._entries.items() if t < cutoff]:
            del self._entries[key]

    def add(self, session_id: str, payload: dict) -> None:
        with self._cond:
            self._drop_old()
            self._entries[(session_id, payload["tool_use_id"])] = (self._clock(), payload)
            self._cond.notify_all()

    def caller(self, session_id: str, tool_use_id: str, tool: str) -> Actor:
        key = (session_id, tool_use_id)
        deadline = time.monotonic() + self._wait_s
        with self._cond:
            while key not in self._entries:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise Refused(f"no hook report for tool call {tool_use_id}")
                self._cond.wait(remaining)
            _, payload = self._entries.pop(key)
        if payload.get("tool_name") != TOOL_PREFIX + tool:
            raise Refused(f"hook report is for {payload.get('tool_name')!r}, not {tool!r}")
        agent_id = payload.get("agent_id")
        agent_type = payload.get("agent_type")
        if agent_id is None and agent_type is None:
            if tool in OWNER_TOOLS:
                return Actor("owner", "human_owner")
            return Actor(f"main:{session_id}", "coordinator")
        if agent_id is None or agent_type not in ROLE_OF_AGENT_TYPE:
            raise Refused(f"unknown agent type {agent_type!r}")
        if tool in OWNER_TOOLS:
            raise Refused(f"a subagent cannot call {tool}")
        return Actor(agent_id, ROLE_OF_AGENT_TYPE[agent_type])
