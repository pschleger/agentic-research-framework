"""`arf-mcp`: the ledger service as a stdio MCP server named `ledger`.

The plugin starts it with the session, in the project `CLAUDE_PROJECT_DIR`
(or the working directory), and it ends when its input does. Listing the
tools touches nothing; the first tool call opens the project's record,
creating it if need be. Before each call the service reads the inbox and
expires attempts whose timebox has passed.

The caller is the `_actor` stamp the plugin's PreToolUse hook writes into
every call: neither an agent ID nor a type for the main session, which is
the coordinator and acts for the owner on the owner's tools, and a
subagent's ID and type otherwise.
"""
from __future__ import annotations

import argparse
import json
import os
import signal
import threading
from pathlib import Path
from typing import Any

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import inbox
from .ledger import Actor, GuardError
from .project import Project, ProjectBusy, StoreUnavailable
from .tools import OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOLS, arguments

OWNER = Actor("owner", "human_owner")
COORDINATOR = Actor("coordinator", "coordinator")
ACTOR = {"type": "object",
         "description": "Who is calling; the plugin's hook sets it, so leave it out"}
# The tools whose call attaches the session to the run it names.
ATTACHING = ("start_run", "run_state")

NOT_STAMPED = ("the call was not stamped with its caller, which means the arf plugin's hooks "
               "are not loaded in this session: enable the plugin for the project, or start "
               "the session with --plugin-dir pointing at the plugin")


def _agent_types() -> str:
    names = list(ROLE_OF_AGENT_TYPE)
    return ", ".join(names[:-1]) + " and " + names[-1]


def actor_of(tool: str, stamp: Any) -> Actor:
    """The caller of `tool` named by the `_actor` stamp."""
    if isinstance(stamp, dict):
        agent_id, agent_type = stamp.get("agent_id"), stamp.get("agent_type")
        if agent_id is None and agent_type is None:
            return OWNER if tool in OWNER_TOOLS else COORDINATOR
        if isinstance(agent_id, str) and agent_id and agent_type in ROLE_OF_AGENT_TYPE:
            return Actor(agent_id, ROLE_OF_AGENT_TYPE[agent_type])
    raise GuardError(f"the call's stamp {stamp!r} names no caller the ledger serves: a "
                     "subagent's stamp gives its agent_id and one of the plugin's agent types, "
                     f"{_agent_types()}, and the main session's gives neither")


class Session:
    """The project's ledger for one server process, opened on first use."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self._opening = threading.Lock()

    def _service(self):
        """The open service, after the inbox is read and due attempts expired."""
        with self._opening:
            service = self.project.open()
            inbox.drain(self.project, service)
            service.expire_due()
            return service

    def call(self, name: str, given: dict[str, Any]) -> Any:
        spec = TOOLS.get(name)
        if spec is None:
            raise GuardError(f"no tool named {name!r}")
        given = dict(given)
        if "_actor" not in given:
            raise GuardError(NOT_STAMPED)
        actor = actor_of(name, given.pop("_actor"))
        service = self._service()
        args = arguments(spec, given, self.project.root)
        result = spec.call(service, actor, args)
        if name in ATTACHING:
            self.project.attach(result["run_id"] if name == "start_run" else args["run_id"])
        return result

    def close(self) -> None:
        with self._opening:
            self.project.close()


def _text(text: str, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=error)


def build_server(session: Session) -> Server:
    tool_list = [types.Tool(name=spec.name, description=spec.description,
                            input_schema={**spec.input_schema,
                                          "properties": {**spec.input_schema["properties"],
                                                         "_actor": ACTOR}})
                 for spec in TOOLS.values()]

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tool_list)

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        try:
            result = await anyio.to_thread.run_sync(session.call, params.name,
                                                    params.arguments or {})
        except (GuardError, ProjectBusy, StoreUnavailable) as exc:
            return _text(str(exc), error=True)
        return _text(json.dumps(result))

    return Server("ledger", on_list_tools=list_tools, on_call_tool=call_tool)


async def serve(project: Project) -> None:
    """Serve the project's ledger over stdin and stdout until input ends,
    then close the project. Asked to terminate, the process closes the
    project and exits at once: the read of its input cannot be interrupted."""
    session = Session(project)
    server = build_server(session)

    async def on_terminate() -> None:
        with anyio.open_signal_receiver(signal.SIGTERM, signal.SIGHUP) as signals:
            async for _ in signals:
                await anyio.to_thread.run_sync(session.close)
                os._exit(0)

    try:
        async with stdio_server() as (read, write):
            async with anyio.create_task_group() as group:
                group.start_soon(on_terminate)
                await server.run(read, write, server.create_initialization_options())
                group.cancel_scope.cancel()
    finally:
        await anyio.to_thread.run_sync(session.close)


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(
        prog="arf-mcp",
        description="The arf ledger service as a stdio MCP server. The arf plugin starts it "
                    "with each Claude Code session; it keeps the run record in the project's "
                    ".arf/ directory, the project being CLAUDE_PROJECT_DIR or the working "
                    "directory.")
    parser.parse_args(argv)
    project = Project(Path(os.environ.get("CLAUDE_PROJECT_DIR") or os.getcwd()))
    anyio.run(serve, project)


if __name__ == "__main__":
    main()
