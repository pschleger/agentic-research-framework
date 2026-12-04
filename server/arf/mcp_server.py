"""`arf-mcp`: the ledger service as a stdio MCP server named `ledger`.

The plugin starts it with the session, in the project `CLAUDE_PROJECT_DIR`
(or the working directory), and it ends when its input does. Listing the
tools touches nothing, and neither does `status` in a project whose record
has not been created; any other tool call opens the project's record,
creating it if need be. Before each call the service reads the inbox and
expires attempts whose timebox has passed, and it reads the inbox once more
as it ends.

The caller is the `_actor` stamp the plugin's PreToolUse hook writes into
every call: the Claude Code session's ID, and a subagent's ID and type, or
neither for the main session, which is the coordinator and acts for the
owner on the owner's tools.

A session is attached to a run for as long as this process serves it, and
the owner's messages and the agents' usage in it are recorded for that run.
A new session starts attached to no run, and `status` names the run last
worked on in the project. `start_run`, and `run_state`, attach the session
to the run they start or name; what the owner wrote in the session before
that is read past, not recorded. A call that changes an open run's record
(through its `run_id`, or the attempt or branch target it names) attaches
a session that is attached to no run, before the inbox is read for the
call, and what the session sent while it waited is recorded with it: that
is a session carrying on with a run after its ledger server restarted.
Such a call by the main session on another open run than the attached one
moves the session to that run, except `end_run`; reads (`usage`, `export`,
`report`, `query`, `open_output` and the like) never attach or move it.
Once a pack is removed, every session attached to one of its runs is
attached to none.

`remove_pack` is prepared and carried out here under one hold of the
record: no other call opens the project or changes the record in between.
The project closes the record, carries the removal out, and the record is
opened again on the new log. A removal that stops part way once its journal
is in place is said to have stopped, with the reason, and the next call
completes it.

While the project has `.arf/`, the process marks it as served, so that the
plugin's hooks write to its inbox, and the last server to leave the project
empties the inbox (see arf.inbox).

While a session lives, a timer asks the service open at the time, every
BEAT_EVERY_S seconds, to beat the units whose beat is due (see
arf.units): the leases of the units runs hold are kept alive between calls.
The timer never opens the project's record; once the record is opened again
(after a pack's removal) it beats on the service opened then. It stops when
the session closes.
"""
from __future__ import annotations

import argparse
import json
import logging
import os
import signal
import threading
from pathlib import Path
from typing import Any, Callable

import anyio
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from . import inbox
from . import removal as removals
from .cyoda.client import CyodaError
from .cyoda.ledger import LedgerHalted
from .ledger import Actor, GuardError
from .project import Project, ProjectBusy, StoreUnavailable
from .removal import Removal
from .service import LedgerService
from .tools import (OWNER_TOOLS, ROLE_OF_AGENT_TYPE, TOOLS, CallContext, arguments,
                    status_before_record)

log = logging.getLogger(__name__)

OWNER = Actor("owner", "human_owner")
COORDINATOR = Actor("coordinator", "coordinator")
ACTOR = {"type": "object",
         "description": "Who is calling; the plugin's hook sets it, so leave it out"}
# The tools whose call attaches the session to the run it names, even when
# it is attached to another.
ATTACHING = ("start_run", "run_state")

# How often, in seconds, the session's timer asks for the beats that are due.
BEAT_EVERY_S = 30.0
# How long closing waits for a beat under way to answer.
BEAT_JOIN_S = 5.0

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

    def __init__(self, project: Project, beat_every: float = BEAT_EVERY_S) -> None:
        self.project = project
        self.attached: dict[str, str] = {}
        self._opening = threading.Lock()
        # The mark that this process serves the project, held from now when
        # the project has `.arf/`, or else from when the record is created.
        self._served = inbox.announce(project.arf)
        self._closing = threading.Event()
        self._beating = threading.Thread(target=self._beat, args=(beat_every,),
                                         name="arf-beat", daemon=True)
        self._beating.start()

    def _beat(self, every: float) -> None:
        """Every `every` seconds until the session closes, ask the service
        open at the time for the beats that are due. A project whose record
        is closed is left closed."""
        while not self._closing.wait(every):
            service = self.project.service
            if service is None:
                continue
            try:
                service.beat_due()
            except GuardError:
                pass  # the service closed under the beat; the next one finds the open one
            except Exception:
                log.exception("the beat of the units the project's runs hold failed")

    def _attach(self, session_id: str, run_id: str) -> None:
        self.attached[session_id] = run_id
        self.project.remember_run(run_id)

    def _service(self, name: str, session_id: str, actor: Actor, given: dict[str, Any]):
        """The open service, after the calling session's attachment follows
        the call (see the module's description), the inbox is read and due
        attempts expired. A ledger that has stopped taking writes is
        reopened."""
        with self._opening:
            service = self.project.open()
            if getattr(service.ledger, "halted", None):
                self._close_project()
                service = self.project.open()
            if self._served is None:
                self._served = inbox.announce(self.project.arf)
            attached = self.attached.get(session_id)
            caller: str | None = session_id
            if name in ATTACHING:
                if attached is None:
                    caller = None  # what the session wrote so far is read past
            else:
                run_id = service.open_run_changed(name, given)
                main = actor.role in ("coordinator", "human_owner")
                if run_id is not None and (attached is None or (
                        main and run_id != attached and name != "end_run")):
                    self._attach(session_id, run_id)
            inbox.drain(self.project, service, self.attached, caller=caller)
            service.expire_due()
            return service

    def _remove(self, prepare: Callable[[LedgerService], Removal]) -> tuple[Removal, list[str]]:
        """Prepare a removal with `prepare(service)` and carry it out on the
        project, holding first the opening of the record and then the
        service, so that no call opens the record or changes it in between;
        attach to no run every session attached to a removed run, and open
        the record again. Return the removal and the paths that remain. When
        the removal stops part way once its journal is in place, say so, and
        why; the next call completes it. When the record does not open again,
        say that the pack was removed and why the record did not open; the
        next call opens it."""
        with self._opening:
            self.project.open()
            prepared: list[Removal] = []

            def preparing(service: LedgerService) -> Removal:
                prepared.append(prepare(service))
                return prepared[-1]
            try:
                remaining = self.project.remove(preparing)
            except Exception as exc:
                journal = self.project.arf / removals.JOURNAL
                if not (prepared and self.project.service is None and os.path.lexists(journal)):
                    raise
                if _stopped(exc):
                    self._close_project()
                raise StoreUnavailable(
                    f"the removal of pack {prepared[-1].pack} stopped part way: {exc}. Nothing "
                    f"is lost: its journal ({journal}) holds the removal, and the next call "
                    "completes it") from exc
            finally:
                if prepared and self.project.service is None:  # it went ahead
                    gone = set(prepared[-1].removed.get("Run", ()))
                    for session_id in [s for s, run in self.attached.items() if run in gone]:
                        del self.attached[session_id]
            removal = prepared[-1]
            try:
                self.project.open()
            except Exception as exc:
                left = (f"; these paths could not be deleted and remain: {', '.join(remaining)}"
                        if remaining else "")
                raise StoreUnavailable(
                    f"pack {removal.pack} was removed{left}. The record could not be opened "
                    f"again afterwards: {exc}. The next call opens it again") from exc
            return removal, remaining

    def call(self, name: str, given: dict[str, Any]) -> Any:
        spec = TOOLS.get(name)
        if spec is None:
            raise GuardError(f"no tool named {name!r}")
        given = dict(given)
        if "_actor" not in given:
            raise Refused(NOT_STAMPED)
        session_id, actor = caller_of(name, given.pop("_actor"))
        if name == "status" and self.project.service is None and not self.project.created():
            arguments(spec, given, self.project.root)
            return status_before_record(self.project, actor)
        try:
            service = self._service(name, session_id, actor, given)
            args = arguments(spec, given, self.project.root)
            result = spec.call(service, actor, args,
                               CallContext(attached_run=self.attached.get(session_id),
                                           remove=self._remove))
        except (LedgerHalted, CyodaError) as exc:
            if not _stopped(exc):
                raise
            with self._opening:
                self._close_project()
            raise StoreStopped(
                f"the ledger's store stopped answering during this call ({exc}), so this step "
                "may or may not have been recorded. The ledger is closed, and the next call "
                "reopens it; call run_state then to see whether this step was recorded "
                "before repeating it") from exc
        if name in ATTACHING:
            self._attach(session_id, result["run_id"] if name == "start_run"
                         else args["run_id"])
        return result

    def _close_project(self) -> None:
        """Close the project, closing its service first: a call or a beat
        still under way on it then changes nothing once the project's lock is
        let go. Call holding `_opening`."""
        service = self.project.service
        if service is not None:
            service.close()
        self.project.close()

    def close(self) -> None:
        """Stop the timer, record what the inbox still holds, close the
        project, and stop marking it as served; the last server to leave
        empties the inbox."""
        self._closing.set()
        if self._beating is not threading.current_thread():
            self._beating.join(BEAT_JOIN_S)
        with self._opening:
            if self.project.service is not None:
                inbox.drain(self.project, self.project.service, self.attached)
            self._close_project()
            if self._served is not None:
                served, self._served = self._served, None
                inbox.leave(self.project.arf, served)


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
