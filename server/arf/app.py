"""The ledger server's HTTP application.

`/mcp` serves the ledger's tools over MCP (streamable HTTP, stateless, JSON
responses) and `/hook` takes Claude Code's HTTP hook reports. Both accept a
request only from a registered session's process, found from the operating
system's socket table; any other process gets 403. A tool call acts as the
caller named in the PreToolUse report that shares its tool-use ID. `/health`
answers anyone.
"""
from __future__ import annotations

import contextlib
import json
import logging
import sys
import threading
from pathlib import Path
from typing import Any

import anyio
import uvicorn
from mcp import types
from mcp.server.lowlevel import Server
from mcp.server.streamable_http_manager import StreamableHTTPSessionManager
from starlette.applications import Starlette
from starlette.requests import Request
from starlette.responses import JSONResponse
from starlette.routing import Route
from starlette.types import Receive, Scope, Send

from .cyoda.ledger import LedgerHalted
from .identity import Session, SessionRegistry, peer_pid
from .ledger import GuardError
from .reports import ROLE_OF_AGENT_TYPE, Refused, ReportStore
from .service import LedgerService
from .tools import TOOLS, arguments, attached_run
from .usage import read_usage

TOOL_USE_ID = "claudecode/toolUseId"
REQUIRES_USER = {"anthropic/requiresUserInteraction": True}
_SESSION = "arf.session"  # the scope key the gate puts the caller's session under
FORWARDING_HEADERS = frozenset({b"x-forwarded-for", b"x-real-ip", b"forwarded"})

log = logging.getLogger("arf.server")


def uvicorn_config(app: Starlette, port: int, **options: Any) -> uvicorn.Config:
    """How the server process runs the application: on localhost only, and
    with the client address taken from the connection, never from a header."""
    return uvicorn.Config(app, host="127.0.0.1", port=port, proxy_headers=False, **options)


def _refused() -> JSONResponse:
    return JSONResponse({"error": "only a registered session's process may call the server"},
                        status_code=403)


def _tool_result(text: str, error: bool = False) -> types.CallToolResult:
    return types.CallToolResult(content=[types.TextContent(text=text)], is_error=error)


def build_app(service: LedgerService, sessions: SessionRegistry, reports: ReportStore,
              port: int, data_dir: Path) -> Starlette:
    # Message IDs already counted, per transcript path: a transcript grows
    # across turns, and each report records only what is new. The IDs are
    # kept in the ledger's Usage records; a transcript's set is read from
    # them when it is first needed, so it outlives the server process.
    counted: dict[str, set[str]] = {}
    # One report at a time reads a given transcript. `counted_lock` guards
    # the two tables only and is never held while a transcript is read.
    transcript_locks: dict[str, threading.Lock] = {}
    counted_lock = threading.Lock()

    async def session_of(scope: Scope) -> Session | None:
        # A runner that honours forwarding headers rewrites the client address
        # from them, and the address is what names the calling process.
        if any(name.lower() in FORWARDING_HEADERS for name, _ in scope["headers"]):
            return None
        client = scope.get("client")
        if not client:
            return None

        def lookup() -> Session | None:
            pid = peer_pid(client[1], port)
            return sessions.session_for(pid) if pid is not None else None
        return await anyio.to_thread.run_sync(lookup)

    # ---- MCP ----------------------------------------------------------
    tool_list = [types.Tool(name=spec.name, description=spec.description,
                            input_schema=spec.input_schema,
                            meta=dict(REQUIRES_USER) if spec.owner else None)
                 for spec in TOOLS.values()]

    async def list_tools(ctx, params) -> types.ListToolsResult:
        return types.ListToolsResult(tools=tool_list)

    async def call_tool(ctx, params: types.CallToolRequestParams) -> types.CallToolResult:
        session: Session = ctx.request.scope[_SESSION]
        tool_use_id = (params.meta or {}).get(TOOL_USE_ID)

        def run() -> Any:
            spec = TOOLS.get(params.name)
            if spec is None:
                raise GuardError(f"no tool named {params.name!r}")
            if not isinstance(tool_use_id, str):
                raise Refused("the call carries no tool-use ID")
            actor = reports.caller(session.id, tool_use_id, spec.name)
            args = arguments(spec, session, params.arguments or {}, data_dir)
            result = spec.call(service, actor, args, session)
            run_id = attached_run(spec.name, args, result)
            if run_id is not None:
                sessions.attach(session.id, run_id)
            return result

        try:
            result = await anyio.to_thread.run_sync(run)
        except (GuardError, Refused, LedgerHalted) as exc:
            return _tool_result(str(exc), error=True)
        return _tool_result(json.dumps(result))

    mcp = Server("ledger", on_list_tools=list_tools, on_call_tool=call_tool)
    # The gate admits only the session's process, so the body size is not
    # limited here: a ledger field has no length limit.
    manager = StreamableHTTPSessionManager(app=mcp, stateless=True, json_response=True,
                                           max_request_body_size=sys.maxsize)

    class Gate:
        """Pass a request on to the MCP transport only from a session's process."""

        async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
            session = await session_of(scope)
            if session is None:
                await _refused()(scope, receive, send)
                return
            scope[_SESSION] = session
            await manager.handle_request(scope, receive, send)

    # ---- hooks --------------------------------------------------------
    def held_attempt(run_id: str, agent_id: str) -> str | None:
        """The attempt of the run on which the agent holds the claim or a review slot."""
        with service._lock:
            attempts = service.ledger.query("Attempt", run_id=run_id)
        for att in attempts:
            if att["claimed_by"] == agent_id or any(
                    slot["referee"] == agent_id for slot in att.get("review_slots") or []):
                return att["id"]
        return None

    def record_usage(run_id: str, transcript: Any, agent_id: str, role: str,
                     attempt_id: str | None) -> None:
        if not isinstance(transcript, str):
            return
        with counted_lock:
            reading = transcript_locks.setdefault(transcript, threading.Lock())
        with reading:
            with counted_lock:
                seen = counted.get(transcript)
            if seen is None:
                seen = service.counted_messages(transcript)
            try:
                tokens, seconds, new = read_usage(Path(transcript), seen)
            except (OSError, ValueError):  # unreadable, or a path open() rejects
                return
            if new:
                try:
                    service.record_usage(run_id, agent_id, role, tokens, seconds, attempt_id,
                                         message_ids=sorted(new), transcript=transcript)
                except (GuardError, LedgerHalted) as exc:
                    # Not counted: the next report on the transcript records them.
                    log.warning("usage of %s was not recorded: %s", agent_id, exc)
                    return
            # Only once the record is written are its messages counted.
            with counted_lock:
                counted[transcript] = seen | new

    def take_report(session: Session, payload: dict) -> None:
        event = payload.get("hook_event_name")
        if event == "PreToolUse":
            # A report without a usable tool-use ID authorises nothing.
            if isinstance(payload.get("tool_use_id"), str):
                reports.add(session.id, payload)
            return
        run_id = session.run_id
        if run_id is None:
            return
        if event == "UserPromptSubmit" and isinstance(payload.get("prompt"), str):
            # A prompt cut inside a surrogate pair is kept exactly as sent.
            service.log_message(run_id, "owner", "main-session",
                                payload["prompt"].encode("utf-8", errors="surrogatepass"))
        elif event == "SubagentStop":
            agent_id, agent_type = payload.get("agent_id"), payload.get("agent_type")
            if isinstance(agent_id, str) and isinstance(agent_type, str):
                # Usage is recorded, not policed: an agent type the plugin does
                # not define is recorded under its own name.
                record_usage(run_id, payload.get("agent_transcript_path"), agent_id,
                             ROLE_OF_AGENT_TYPE.get(agent_type, agent_type),
                             held_attempt(run_id, agent_id))
        elif event == "Stop":
            record_usage(run_id, payload.get("transcript_path"), f"main:{session.id}",
                         "coordinator", None)

    async def hook(request: Request) -> JSONResponse:
        session = await session_of(request.scope)
        if session is None:
            return _refused()
        try:
            payload = await request.json()
        except ValueError:
            payload = None
        if isinstance(payload, dict):
            await anyio.to_thread.run_sync(take_report, session, payload)
        return JSONResponse({})

    async def health(request: Request) -> JSONResponse:
        return JSONResponse({"ok": True})

    @contextlib.asynccontextmanager
    async def lifespan(app: Starlette):
        async with manager.run():
            yield

    return Starlette(routes=[Route("/mcp", Gate(), methods=["POST"]),
                             Route("/hook", hook, methods=["POST"]),
                             Route("/health", health, methods=["GET"])],
                     lifespan=lifespan)
