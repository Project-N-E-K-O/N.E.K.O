# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""The host's own tools, served to dsh sessions as tools of an MCP service.

In the built-in runtime ``report``, ``note_lesson``, ``web_search`` and the
subagent tools are tools of the runtime that call back into the host
(``nekopower.runtime.tools.host_tools``). dsh has no place for them, but it
calls the tools of any service a session is handed, so the driver serves
them: the same definitions and the same implementations, each call going to
the same host callback. dsh shows them to the model as ``mcp__host__<name>``.

``web_fetch`` is served the same way, though it calls nothing of the host
and dsh has a tool of that name: dsh's reaches every address, the loopback
interface and private networks included, where the built-in runtime's
(``nekopower.runtime.tools.web``) reaches public addresses only. dsh's is
switched off (``profile.build_patch``) and the built-in runtime's is the one
a task agent has, in either runtime.

What differs from the built-in runtime, and why:

* ``ask_user_question`` is not offered. dsh ends a call of such a tool after
  a minute and cannot be told otherwise, and a person answers when they
  answer. A question is a ``waiting`` report here; the host hands the answer
  to the session as its next work.
* The goal tools are not among those reached through ``more_tools``: dsh
  has goal tools of its own.
* A call that takes longer than dsh allows is given up and reported as
  failed.

No tool waits for a subagent, here as in the built-in runtime: dsh takes no
text in the middle of a turn, so what a subagent hands back waits for the
turn to end and is the session's next work, and a session that only waits
ends its turn.

Transport as in the host's gateway: HTTP POST with JSON answers,
``initialize``, ``ping``, ``tools/list`` and ``tools/call``.
"""

from __future__ import annotations

import asyncio
import contextvars
import logging
import sys
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from nekopower.runtime.host import HostBridge
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.tools.base import SessionInbox, SpillStore, ToolContext, ToolError

logger = logging.getLogger(__name__)

SERVER_NAME = "nekopower-host-tools"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-06-18", "2025-03-26", "2024-11-05")
# Left out on dsh; see the module docstring.
NOT_OFFERED = frozenset({"ask_user_question"})


class _Cancelled:
    """Cancellation token of one call: set when dsh gives the call up."""

    def __init__(self) -> None:
        self.cancelled = False

    def is_cancelled(self) -> bool:
        return self.cancelled


@dataclass(slots=True)
class _Offer:
    """What one session is offered, and its calls under way."""

    tools: dict[str, AgentTool] = field(default_factory=dict)
    output_context: ToolContext | None = None
    readers: dict[str, AgentTool] = field(default_factory=dict)
    prepared_fetches: dict[str, tuple[str, str]] = field(default_factory=dict)
    preparing_fetches: dict[str, object] = field(default_factory=dict)
    running: dict[asyncio.Task[Any], _Cancelled] = field(default_factory=dict)
    # Of those, the ones its caller was told go on (``on_late``): their results are still to be sent.
    # By the call, the tool it is of and where it was made (``stamp``).
    late: dict[asyncio.Future[Any], tuple[str, Any]] = field(default_factory=dict)
    # The tasks that wait for the host on behalf of its calls; see ``_SessionHost``.
    asking: set[asyncio.Task[Any]] = field(default_factory=set)
    closed: bool = False


_FETCH_CALL = contextvars.ContextVar("prepared_fetch_call", default="")


class _SessionHost:
    """The host as one session's tools reach it: what they ask of it is stopped with the session.

    A tool's call of the host runs in a task of its own (``run_cancellable``),
    which the call's own cancellation reaches only on its way out. One
    woken already (its answer in) would take a step more meanwhile, after
    the session closed: ``HostTools.close`` cancels these tasks themselves.
    """

    def __init__(self, host: HostBridge, offer: _Offer) -> None:
        self._host = host
        self._offer = offer

    @property
    def capabilities(self) -> frozenset[str]:
        return self._host.capabilities

    async def call(self, session_id: str, name: str, payload: dict[str, Any]) -> dict[str, Any]:
        if self._offer.closed:
            raise ToolError("the session that made this call was closed")
        task = asyncio.current_task()
        if task is not None:
            self._offer.asking.add(task)
        try:
            if (name == "execution_action" and payload.get("phase") == "begin" and payload.get("tool") == "web_fetch"
                    and "native_execution_action" in self.capabilities):
                # Only this offer's registered MCP implementation can consume its preflight.
                call_id = _FETCH_CALL.get()
                prepared = self._offer.prepared_fetches.get(call_id)
                if not prepared or prepared[0] != payload.get("scope_ref"):
                    return {"allow": False}
                receipt = prepared[1]
                check = await self._host.call(session_id, name, {"phase": "check", "receipt": receipt})
                if check.get("allow") is not True or self._offer.prepared_fetches.pop(call_id, None) != prepared:
                    return {"allow": False}
                return {"allow": True, "receipt": receipt}
            return await self._host.call(session_id, name, payload)
        finally:
            if task is not None:
                self._offer.asking.discard(task)


# ``handle``/``call`` without an offer: what the session is offered when they run.
_NOW: Any = object()


def _definition(tool: AgentTool) -> dict[str, Any]:
    return {"name": tool.name, "description": tool.description, "inputSchema": dict(tool.parameters)}


def _result(text: str, *, error: bool = False) -> dict[str, Any]:
    return {"content": [{"type": "text", "text": text}], "isError": error}


def _late_text(name: str, done: asyncio.Future[Any]) -> str:
    """Return what a call of the tool ``name`` that is done came to, as its caller is told of it later."""
    error = done.exception()
    if isinstance(error, ToolError):
        return f"Error: {error}"
    if error is not None:
        return f"Error: {name} failed: {type(error).__name__}: {error}"
    return "".join(str(getattr(part, "text", "") or "") for part in done.result().content) or "(empty result)"


class HostTools:
    """Builds and carries out the host's tools for the sessions of a dsh driver, or of any ACP agent.

    ``offered``: only these of the host's tools are offered (every one, for
    dsh). ``call_seconds``: how long a call may take (``DSH_HOST_TOOL_SECONDS``
    for dsh). ``stamp``: what is noted of the session when a call is answered
    that it goes on (which turn it was made in), handed to ``on_late`` with its
    result. ``on_late``: where it is given, a call that takes longer is not
    given up: it is answered that it goes on (``ACP_TOOL_STILL_RUNNING``), and
    once it is done its result goes there, with the session and the tool's
    name. Without it such a call is given up, as for dsh. ``in_flight``: which
    of the calls the agent told of (by the id it told it under) one that comes
    in is, by the tool and what it is given; a request says nothing of that.
    """

    def __init__(
        self,
        host: HostBridge,
        *,
        offered: Collection[str] | None = None,
        call_seconds: Callable[[], float] | None = None,
        stamp: Callable[[str], Any] | None = None,
        on_late: Callable[[str, str, str, Any], None] | None = None,
        in_flight: Callable[[str, str, dict[str, Any]], str | None] | None = None,
    ) -> None:
        self._host = host
        self._offers: dict[str, _Offer] = {}
        self._offered = frozenset(offered) if offered is not None else None
        self._call_seconds = call_seconds
        self._stamp = stamp
        self._on_late = on_late
        self._in_flight = in_flight

    def open(
        self,
        session_id: str,
        *,
        workdir: str,
        session_dir: str,
        top_level: bool,
        disabled: tuple[str, ...],
        emit_report: Callable[[dict[str, Any]], None],
        knows: Callable[[], int] | None = None,
        partners: bool = False,
    ) -> list[str]:
        """Build a session's tools and return their names, as the built-in runtime names them.

        ``partners``: with those it asks in the partners registered for it with, offered or not.
        """
        from config.prompts.prompts_nekopower_partners import PARTNER_TOOL_SCHEMAS
        from nekopower.runtime.protocol import RuntimeLimits
        from nekopower.runtime.tools import tool_schemas
        from nekopower.runtime.tools.host_tools import build_host_tools
        from nekopower.runtime.tools.web import build_web_tools

        schemas = tool_schemas()
        offer = _Offer()
        context = ToolContext(
            session_id=session_id,
            workdir=Path(workdir),
            spill=SpillStore(Path(session_dir) / "outputs"),
            host=_SessionHost(self._host, offer),
            limits=RuntimeLimits(),
            supports_images=False,
            platform=sys.platform,
            # None of the tools built here reads it.
            inbox=SessionInbox(),
            jobs=None,  # type: ignore[arg-type]  # the tools built here use none of the three
            todos=None,  # type: ignore[arg-type]
            goals=None,  # type: ignore[arg-type]
            emit_report=emit_report,
            knows=knows,
            top_level=top_level,
        )
        from nekopower.runtime.execution import managed_tool
        from nekopower.runtime.tools.fs import build_fs_tools
        from nekopower.runtime.tools.search import build_search_tools

        offer.output_context = context
        offer.readers = {tool.name: tool for tool in (*build_fs_tools(context, schemas), *build_search_tools(context, schemas))
                         if tool.name in {"read", "grep"}}

        web = [managed_tool(tool, context.host, session_id, context.workdir, spill=context.spill)
               for tool in build_web_tools(context, schemas)]
        hidden = NOT_OFFERED | set(disabled)
        # (What is reached through ``more_tools`` is left out by the same names, there.)
        built = [*build_host_tools(context, schemas, disabled=hidden, partners=partners), *web]
        tools = {tool.name: tool for tool in built}

        offer.tools = {
            name: tool for name, tool in sorted(tools.items())
            if name not in hidden and (self._offered is None or name in self._offered or name in PARTNER_TOOL_SCHEMAS)
        }
        self._offers[session_id] = offer
        return list(offer.tools)

    def parameters(self, session_id: str) -> dict[str, frozenset[str]]:
        """Return each tool a session is offered, by name, with the names of what it takes."""
        offer = self._offers.get(session_id)
        if offer is None:
            return {}
        return {
            name: frozenset((tool.parameters or {}).get("properties", {}) or {})
            for name, tool in offer.tools.items()
        }

    def late(self, session_id: str) -> list[asyncio.Task[Any]]:
        """Return the calls of a session that its caller was told go on, and that are not done."""
        offer = self._offers.get(session_id)
        return [work for work in offer.late if not work.done()] if offer is not None else []

    def take_late(self, session_id: str) -> tuple[list[tuple[str, str, Any]], list[str]]:
        """Return what those calls (``late``) came to that is not handed on yet, and the tools of the ones still under way.

        For a session about to be closed. A call can be done and its result
        not handed on (``on_late``) for a moment: each such result is a
        ``(tool, text, origin)`` here, and is not handed on any more.
        """
        offer = self._offers.get(session_id)
        results: list[tuple[str, str, Any]] = []
        under_way: list[str] = []
        for work, (name, origin) in list(offer.late.items()) if offer is not None else []:
            if not work.done():
                under_way.append(name)
                continue
            del offer.late[work]
            if not work.cancelled():
                results.append((name, _late_text(name, work), origin))
        return results, under_way

    def close(self, session_id: str) -> None:
        """Take a session's tools back, and stop its calls under way (with what they asked of the host)."""
        offer = self._offers.pop(session_id, None)
        if offer is None:
            return
        offer.closed = True
        if offer.output_context is not None:
            offer.output_context.spill.close()
        for work, token in list(offer.running.items()):
            token.cancelled = True
            work.cancel()
        for asking in list(offer.asking):
            asking.cancel()

    async def prepare_fetch(self, session_id: str, call_id: str, arguments: dict[str, Any]) -> bool:
        from nekopower.runtime.execution import resource_ref
        from nekopower.runtime.permissions import classify

        offer = self._offers.get(session_id)
        if (not offer or not offer.output_context or "web_fetch" not in offer.tools or not call_id
                or call_id in offer.prepared_fetches or call_id in offer.preparing_fetches
                or not isinstance(arguments.get("url"), str)):
            return False
        request = classify("web_fetch", arguments, offer.output_context.workdir)
        scope = resource_ref(request, arguments)
        pending = offer.preparing_fetches[call_id] = object()
        try:
            decision = await self._host.call(session_id, "execution_action", {
                **request.to_json(), "phase": "begin", "scope_ref": scope,
            })
        finally:
            active = offer.preparing_fetches.get(call_id) is pending
            if active:
                del offer.preparing_fetches[call_id]
        receipt = decision.get("receipt")
        if decision.get("allow") is not True or not isinstance(receipt, str) or not receipt:
            return False
        if not active or self._offers.get(session_id) is not offer:
            await self._host.call(session_id, "execution_action", {"phase": "finish", "receipt": receipt, "status": "cancelled"})
            return False
        offer.prepared_fetches[call_id] = scope, receipt
        return True

    async def fetch(self, session_id: str, call_id: str, arguments: dict[str, Any], offer: _Offer) -> dict[str, Any]:
        # Only the process-authenticated guard supplies an ACP call id. A
        # JSON-RPC request id, even on the same URL, cannot claim its receipt.
        if not {"execution_action", "native_execution_action"} <= self._host.capabilities or call_id not in offer.prepared_fetches:
            return _result("No authorized web fetch.", error=True)
        binding = _FETCH_CALL.set(call_id)
        try:
            return await self.call(session_id, "web_fetch", arguments, call_id=call_id, offer=offer)
        finally:
            _FETCH_CALL.reset(binding)

    def names(self, session_id: str) -> list[str]:
        offer = self._offers.get(session_id)
        return list(offer.tools) if offer is not None else []

    def offer(self, session_id: str) -> _Offer | None:
        """Return what a session is offered right now, for ``handle`` to keep to; see there."""
        return self._offers.get(session_id)

    # -- JSON-RPC ---------------------------------------------------------

    async def handle(self, session_id: str, payload: Any, *, offer: _Offer | None = _NOW) -> Any:
        """Answer one JSON-RPC message of a session, or a list of them. None for notifications.

        ``offer`` is what the session was offered when its token was looked
        at (``offer()``), by default what it is offered now. Its tools are
        carried out only while they are still the session's: one closed
        meanwhile, and opened again under the same id, is another session.
        """
        if offer is _NOW:
            offer = self._offers.get(session_id)
        if isinstance(payload, list):
            answers = [
                answer for answer in [await self._handle_one(session_id, offer, item) for item in payload] if answer
            ]
            return answers or None
        return await self._handle_one(session_id, offer, payload)

    async def _handle_one(self, session_id: str, offer: _Offer | None, message: Any) -> dict[str, Any] | None:
        if not isinstance(message, dict) or message.get("jsonrpc") != "2.0" or not isinstance(message.get("method"), str):
            return {"jsonrpc": "2.0", "id": None, "error": {"code": -32600, "message": "invalid request"}}
        is_notification = "id" not in message
        request_id = message.get("id")
        params = message.get("params")
        params = params if isinstance(params, dict) else {}
        method = message["method"]
        if method.startswith("notifications/"):
            return None
        if method == "initialize":
            requested = params.get("protocolVersion")
            version = requested if requested in SUPPORTED_PROTOCOL_VERSIONS else SUPPORTED_PROTOCOL_VERSIONS[0]
            result: Any = {
                "protocolVersion": version,
                "capabilities": {"tools": {"listChanged": False}},
                "serverInfo": {"name": SERVER_NAME, "version": "1"},
            }
        elif method == "ping":
            result = {}
        elif method == "tools/list":
            result = {"tools": [_definition(tool) for tool in offer.tools.values()] if offer is not None else []}
        elif method == "tools/call":
            name = params.get("name")
            arguments = params.get("arguments")
            result = await self.call(
                session_id,
                str(name or ""),
                arguments if isinstance(arguments, dict) else {},
                call_id=str(request_id),
                offer=offer,
            )
        else:
            if is_notification:
                return None
            # Also what dsh's client gets for the probe of a newer protocol
            # it sends first; it then goes on with ``initialize``.
            return {"jsonrpc": "2.0", "id": request_id, "error": {"code": -32601, "message": f"unknown method {method}"}}
        if is_notification:
            return None
        return {"jsonrpc": "2.0", "id": request_id, "result": result}

    async def call(
        self, session_id: str, name: str, arguments: dict[str, Any], *, call_id: str = "", offer: _Offer | None = _NOW
    ) -> dict[str, Any]:
        """Carry out one tool call and return its MCP result; see ``handle`` for ``offer``."""
        from config.nekopower_settings import DSH_HOST_TOOL_SECONDS
        from config.prompts.prompts_nekopower_dsh import DSH_TOOL_TOOK_TOO_LONG

        current = self._offers.get(session_id)
        if offer is _NOW:
            offer = current
        elif offer is not current:
            return _result("the session that made this call was closed", error=True)
        tool = offer.tools.get(name) if offer is not None else None
        if tool is None:
            return _result(f"no tool named {name}", error=True)
        token = _Cancelled()
        known_as = self._in_flight(session_id, name, arguments) if self._in_flight is not None else None

        async def carried_out() -> Any:
            # Looked at again where the tool starts, nothing awaited in between:
            # the session may have been closed and opened again since.
            if offer is not None and self._offers.get(session_id) is not offer:
                raise ToolError("the session that made this call was closed")
            return await tool.execute(known_as or call_id or name, arguments, token, None)

        # The turn it was made in, taken now: by the time it is late, another may be under way.
        origin = self._stamp(session_id) if self._stamp is not None and self._on_late is not None else None
        work = asyncio.ensure_future(carried_out())
        if offer is not None:
            offer.running[work] = token
        work.add_done_callback(lambda done: offer.running.pop(done, None) if offer is not None else None)
        seconds = self._call_seconds() if self._call_seconds is not None else DSH_HOST_TOOL_SECONDS
        try:
            # Shielded: when the wait is given up below, the work is told to
            # stop through its token and then cancelled, in that order.
            outcome = await asyncio.wait_for(asyncio.shield(work), seconds)
        except asyncio.TimeoutError:
            if self._on_late is not None:
                from config.prompts.prompts_nekopower_acp import ACP_TOOL_STILL_RUNNING

                # It goes on; what comes of it is sent once it is done.
                # Handed on before it is let go of: whoever waits for it (``late``) finds the result sent.
                work.add_done_callback(lambda done: self._deliver_late(session_id, name, offer, done, origin))
                if offer is not None:
                    offer.late[work] = (name, origin)
                    work.add_done_callback(lambda done: offer.late.pop(done, None))
                return _result(ACP_TOOL_STILL_RUNNING)
            token.cancelled = True
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            return _result(DSH_TOOL_TOOK_TOO_LONG, error=True)
        except asyncio.CancelledError:
            token.cancelled = True
            work.cancel()
            await asyncio.gather(work, return_exceptions=True)
            current_task = asyncio.current_task()
            if current_task is not None and current_task.cancelling():
                # dsh gave the call up (its turn was stopped): so does the host.
                raise
            # The session was closed under it (``close``).
            return _result("the session that made this call was closed", error=True)
        except ToolError as exc:
            return _result(str(exc), error=True)
        except Exception as exc:  # noqa: BLE001 - reported to the model, never raised into the listener
            logger.exception("the host tool %s failed", name)
            return _result(f"{name} failed: {type(exc).__name__}: {exc}", error=True)
        text = "".join(str(getattr(part, "text", "") or "") for part in outcome.content)
        return _result(text or "(empty result)")

    def _deliver_late(
        self, session_id: str, name: str, offer: _Offer | None, done: asyncio.Future[Any], origin: Any = None,
    ) -> None:
        """Hand the result of a call that outlasted its answer to ``on_late``, while its session is still the one that made it."""
        if self._on_late is None or done.cancelled():
            return
        if offer is not None and done not in offer.late:
            # Taken by whoever closes the session (``take_late``).
            return
        if offer is not None and self._offers.get(session_id) is not offer:
            # Closed (and maybe opened again) since: not for the session there now.
            logger.info("session %s was closed: what came of %s late is not sent", session_id, name)
            return
        try:
            self._on_late(session_id, name, _late_text(name, done), origin)
        except Exception:  # noqa: BLE001 - a result that cannot be sent is not to break the listener
            logger.exception("sending the late result of %s failed", name)
