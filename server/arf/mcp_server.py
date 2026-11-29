"""`arf-mcp`: the ledger service as a stdio MCP server named `ledger`.

The plugin starts it with the session, in the project `CLAUDE_PROJECT_DIR`
(or the working directory), and it ends when its input does. Listing the
tools touches nothing; the first tool call opens the project's record,
creating it if need be. Before each call the service reads the inbox and
expires attempts whose timebox has passed, and it reads the inbox once more
as it ends.

The caller is the `_actor` stamp the plugin's PreToolUse hook writes into
every call: the Claude Code session's ID, and a subagent's ID and type, or
neither for the main session, which is the coordinator and acts for the
owner on the owner's tools.

A session is attached to the run it starts or last asked `run_state` about,
for as long as this process serves it; a new session starts attached to no
run, and `status` names the run last worked on in the project.
"""
from __future__ import annotations

import argparse
import json
import logging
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
from .cyoda.client import CyodaError
from .cyoda.ledger import LedgerHalted
from .ledger import Actor, GuardError
from .project import Project, ProjectBusy, StoreUnavailable
from .tools import OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOLS, CallContext, arguments

log = logging.getLogger(__name__)

OWNER = Actor("owner", "human_owner")
COORDINATOR = Actor("coordinator", "coordinator")
ACTOR = {"type": "object",
         "description": "Who is calling; the plugin's hook sets it, so leave it out"}
# The tools whose call attaches the session to the run it names.
ATTACHING = ("start_run", "run_state")

NOT_STAMPED = ("the call reached the ledger without the stamp that names its caller. The arf "
               "plugin's PreToolUse hook writes it into every ledger call, so in this session "
               "that hook did not run or it failed; /hooks shows whether it is registered")
NO_SESSION = ("the call's stamp names no session_id. The arf plugin's PreToolUse hook writes "
              "it into every ledger call, so the hook that ran is not the plugin's; /hooks "
              "shows which hook is registered")


class Refused(Exception):
    """A call the server refuses; its message says why and what to do."""


class StoreStopped(Exception):
    """The ledger's store stopped answering during a call."""


def _agent_types() -> str:
    return ", ".join(ROLE_OF_AGENT_TYPE)


def caller_of(tool: str, stamp: Any) -> tuple[str, Actor]:
    """The session and the caller of `tool` named by the `_actor` stamp."""
    if not isinstance(stamp, dict):
        raise Refused(NOT_STAMPED)
    session_id = stamp.get("session_id")
    if not (isinstance(session_id, str) and session_id):
        raise Refused(NO_SESSION)
    agent_id, agent_type = stamp.get("agent_id"), stamp.get("agent_type")
    if agent_id is None and agent_type is None:
        return session_id, OWNER if tool in OWNER_TOOLS else COORDINATOR
    if isinstance(agent_id, str) and agent_id and agent_type in ROLE_OF_AGENT_TYPE:
        return session_id, Actor(agent_id, ROLE_OF_AGENT_TYPE[agent_type])
    raise Refused(f"Only the main session and the plugin's agents ({_agent_types()}) can call "
                  f"the ledger: dispatch one of those for this work. This call came from agent "
                  f"type {agent_type!r} with agent ID {agent_id!r}")


def _stopped(exc: Exception) -> bool:
    """Whether `exc` means the ledger's store stopped answering."""
    return isinstance(exc, LedgerHalted) or (isinstance(exc, CyodaError) and exc.status == 0)


class Session:
    """The project's ledger for one server process, opened on first use,
    and the run each Claude Code session it serves is attached to."""

    def __init__(self, project: Project) -> None:
        self.project = project
        self.attached: dict[str, str] = {}
        self._opening = threading.Lock()

    def _service(self):
        """The open service, after the inbox is read and due attempts
        expired. A ledger that has stopped taking writes is reopened."""
        with self._opening:
            service = self.project.open()
            if getattr(service.ledger, "halted", None):
                self.project.close()
                service = self.project.open()
            inbox.drain(self.project, service, self.attached)
            service.expire_due()
            return service

    def call(self, name: str, given: dict[str, Any]) -> Any:
        spec = TOOLS.get(name)
        if spec is None:
            raise GuardError(f"no tool named {name!r}")
        given = dict(given)
        if "_actor" not in given:
            raise Refused(NOT_STAMPED)
        session_id, actor = caller_of(name, given.pop("_actor"))
        try:
            service = self._service()
            args = arguments(spec, given, self.project.root)
            result = spec.call(service, actor, args,
                               CallContext(attached_run=self.attached.get(session_id)))
        except (LedgerHalted, CyodaError) as exc:
            if not _stopped(exc):
                raise
            with self._opening:
                self.project.close()
            raise StoreStopped(
                f"the ledger's store stopped answering during this call ({exc}), so this step "
                "may or may not have been recorded. The ledger is closed, and the next call "
                "reopens it; call run_state then to see whether this step was recorded "
                "before repeating it") from exc
        if name in ATTACHING:
            run_id = result["run_id"] if name == "start_run" else args["run_id"]
            self.attached[session_id] = run_id
            self.project.remember_run(run_id)
        return result

    def close(self) -> None:
        """Record what the inbox still holds, then close the project."""
        with self._opening:
            if self.project.service is not None:
                inbox.drain(self.project, self.project.service, self.attached)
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
        except (GuardError, Refused, ProjectBusy, StoreUnavailable, StoreStopped,
                LedgerHalted) as exc:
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
