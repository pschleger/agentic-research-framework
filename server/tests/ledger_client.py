"""A client that calls a ledger server as Claude Code does: the PreToolUse
hook report first, then the MCP tool call with the same tool-use ID. Requests
come from the test process, which is the registered session's process."""
import json
import socket
import uuid

import httpx

from arf.reports import TOOL_PREFIX

MCP_HEADERS = {"Accept": "application/json, text/event-stream",
               "MCP-Protocol-Version": "2025-06-18"}


class ToolError(Exception):
    """The server answered a tool call with a tool error; the message is its text."""


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


class Client:
    """Requests from the test process to the server at `url`."""

    ToolError = ToolError

    def __init__(self, url: str) -> None:
        self.http = httpx.Client(base_url=url, timeout=30)
        self._ids = 0

    def hook(self, payload: dict) -> httpx.Response:
        return self.http.post("/hook", json={"session_id": "claude-session", **payload})

    def report(self, tool: str, args: dict, tool_use_id: str, agent=None) -> httpx.Response:
        payload = {"hook_event_name": "PreToolUse", "tool_name": TOOL_PREFIX + tool,
                   "tool_input": args, "tool_use_id": tool_use_id}
        if agent is not None:
            payload["agent_id"], payload["agent_type"] = agent
        return self.hook(payload)

    def mcp(self, method: str, params: dict) -> dict:
        self._ids += 1
        response = self.http.post("/mcp", headers=MCP_HEADERS, json={
            "jsonrpc": "2.0", "id": self._ids, "method": method, "params": params})
        assert response.status_code == 200, response.text
        return response.json()

    def tools(self) -> list[dict]:
        return self.mcp("tools/list", {})["result"]["tools"]

    def call(self, tool: str, args: dict, agent=None, report=True, tool_use_id=None):
        """Call `tool` as the main session (`agent` None) or as the subagent
        `(agent_id, agent_type)`. Return the parsed result; raise ToolError on
        a tool error."""
        tool_use_id = tool_use_id or f"toolu_{uuid.uuid4().hex}"
        if report:
            assert self.report(tool, args, tool_use_id, agent).status_code == 200
        reply = self.mcp("tools/call", {"name": tool, "arguments": args,
                                        "_meta": {"claudecode/toolUseId": tool_use_id}})
        assert "result" in reply, reply
        result = reply["result"]
        text = result["content"][0]["text"]
        if result.get("isError"):
            raise ToolError(text)
        return json.loads(text)

    def close(self) -> None:
        self.http.close()
