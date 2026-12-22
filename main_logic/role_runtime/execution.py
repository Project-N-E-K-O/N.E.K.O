"""Tool admission, short task queries and messenger drafts for the current dialogue."""

from __future__ import annotations

import asyncio
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal

from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
from main_logic.tool_calling import ToolResult

from . import actions
from .partitions import Partition
from .runtime import SessionScope, get_runtime, unavailable
from .sessions import SessionError


_log = logging.getLogger(__name__)
# The partition clock starts before the tool. Leave time for its localized
# timeout result to be returned and read, without extending the tool timeout.
_QUERY = Partition("task_query", priority=75, ttl=TASK_TOOL_TIMEOUT_SECONDS + 1, max_bytes=8192, concurrency=2)
_MESSENGER = Partition("messenger", priority=40, ttl=35, max_bytes=8192)


# Host-only. A registry handler gets just the model's arguments, never this
# identity. Pin it before the wait bubble and claim only at the actual effect.
tool_action: ContextVar[tuple[actions.Ticket, str | None] | None] = ContextVar("tool_action", default=None)


@dataclass
class DispatchReceipt:
    """Host-only verdict for one confirmation. The provider still receives the localized text."""

    outcome: Literal["not_taken", "pending", "applied", "unknown"] = "not_taken"


dispatch_receipt: ContextVar[DispatchReceipt | None] = ContextVar("dispatch_receipt", default=None)


def capture_tool_action(manager, call, capability, *, scope="turn"):
    ticket = actions.capture(manager, capability, scope=scope)
    call_id = call.call_id
    # Offline clients synthesize call_0, call_1, ... afresh in every round.
    # Those positions cannot distinguish two real actions in the same turn.
    key = None
    if isinstance(call_id, str) and call_id and not (
        call_id.startswith("call_") and call_id[5:].isdecimal()
    ):
        revision = ticket.owner.input_revision if ticket.owner else 0
        key = f"{revision}:{call_id}"
    return ticket, key


async def dispatch_task(manager, body):
    """Claim one provider invocation. The task ledger still owns the work itself."""
    action = tool_action.get()
    if action is None:
        return await manager._post_to_task_system("/nekopower/dispatch", body)
    ticket, key = action
    if not ticket.claim(key):
        # A replay may arrive while the original POST is in flight. Preserve
        # the existing "do not re-dispatch, query later" response in that case.
        pending = ticket.current()
        receipt = dispatch_receipt.get()
        if receipt is not None and pending:
            receipt.outcome = "unknown"
        return None, pending
    outcome = "failed"
    try:
        data, sent = await manager._post_to_task_system("/nekopower/dispatch", body)
        kind = (data or {}).get("kind")
        if kind in ("accepted", "received", "told", "answered", "duplicate"):
            outcome = "accepted"
        elif kind == "stopped":
            outcome = "done"
        elif data is None and sent:
            # The task may already be running. Keep the call ID briefly, but
            # return the original uncertain response so the caller can query it.
            outcome = "unknown"
        receipt = dispatch_receipt.get()
        if receipt is not None:
            # A duplicate keeps the replay guard but handed over no new work.
            # A failed stop can be partial. Never infer success from HTTP 200.
            if (data is None and not sent) or kind in (
                "duplicate", "no_capability", "ambiguous", "nothing_active", "unclear_answer",
            ):
                receipt.outcome = "not_taken"
            elif (outcome in ("accepted", "done") and data.get("success", True) is True
                  and isinstance(data.get("text"), str) and data["text"].strip()):
                # The task service owns the still-running first round. Its
                # interim receipt suppresses replay but cannot promise a job.
                receipt.outcome = "pending" if kind == "received" else "applied"
            else:
                receipt.outcome = "unknown"
        return data, sent
    except asyncio.CancelledError:
        # Once the POST starts, cancellation gives us no delivery verdict.
        # Keep the same short replay guard as a lost receipt.
        outcome = "unknown"
        raise
    finally:
        ticket.finish(outcome)


def _capture_current(host, current, *, allow_start=False, voice_tool=None):
    """Pin the role before a wait bubble or a partition can yield."""
    parent = host.root
    scope = SessionScope(host)
    revision, generation = host.input_revision, host.reload_generation

    def live():
        return (
            host.root is parent
            and scope.current(host, revision, generation, allow_start=allow_start, voice_tool=voice_tool)
            and current()
        )

    return live


async def _read_turn(host, slot, request, project, *, live, pending=None, preemptible=False):
    """Keep the original result local. Only the bounded view crosses the fork."""
    if not live():
        return None
    parent = host.root
    try:
        with slot.work(host, preemptible=preemptible) as branch:
            if not live():
                return None
            revision = 0
            if pending is not None:
                revision = host.kernel.publish(branch, pending, ttl=slot.ttl, expected_revision=0)
            result = await slot.wait_read(host, branch, request, current=live, revision=revision)
            if not live():
                return None
            if result is None:
                _log.info("%s partition read ended without a current result", slot.kind)
                return None
            view = project(result)
            receipt = host.kernel.publish(branch, view, ttl=slot.ttl, expected_revision=revision)
            if host.kernel.read(parent, branch, revision=receipt, max_bytes=slot.max_bytes) != view or not live():
                return None
            return result
    except SessionError:
        _log.info("%s partition unavailable or receipt invalid", slot.kind)
        return None


def _query_view(result):
    text = result.output
    if result.is_error or not isinstance(text, str):
        return {"ok": not result.is_error}
    return {"text": text} if len(text) <= 1024 else {"length": len(text)}


def _query_unavailable(call, *, delivery_check=None):
    return ToolResult(
        call_id=call.call_id, name=call.name, is_error=True,
        output={"error": "task_query_unavailable", "retry": False},
        delivery_check=delivery_check,
    )


def _query_input_check(owner, call):
    """Even a refusal can trigger speech. A new direct input retires it too."""
    revision = owner.direct_input_revision if owner is not None else None

    def check():
        if owner is not None and owner.direct_input_revision != revision:
            # A fresh replacement preserves mixed-batch pairing and lets
            # the transport recognize an entirely expired batch.
            return _query_unavailable(call)
        return None

    return check


def guard_native_query(manager, session, call):
    """Fence a legacy native lookup across the wait bubble and its one registry call."""
    scope = actions.capture(manager, call.name, scope="session")
    # A routed input can supersede the tool without a new speech start.
    # A late transcript alone cannot establish a new turn.
    check_input = _query_input_check(scope.owner, call)
    tool = manager.tool_registry.get(call.name)

    def check():
        if (getattr(manager, "session", None) is session
                and manager.tool_registry.get(call.name) is tool and scope.current()
                and check_input() is None):
            return None
        return _query_unavailable(call, delivery_check=check_input)

    return check


def capture_query(manager, session, call, *, native=False):
    """Pin the existing built-in lookup before lighting the wait bubble."""
    tool = manager.tool_registry.get(call.name)
    if tool is None or tool.handler is None:
        return None

    async def decline():
        return _query_unavailable(call)

    try:
        host = get_runtime(manager)
    except Exception:
        return decline
    if host is None:
        return decline if unavailable(manager) else None

    def current():
        return (
            getattr(manager, "session", None) is session
            and manager.tool_registry.get(call.name) is tool
        )

    capture = getattr(type(session), "capture_voice_tool", None)
    voice_tool = capture(session, call) if callable(capture) else None
    live = _capture_current(host, current, voice_tool=voice_tool)
    check_input = _query_input_check(host, call) if native else None

    async def invoke():
        result = await _read_turn(
            host, _QUERY, lambda _: manager.tool_registry.execute(call), _query_view,
            live=live,
            pending={"detail": isinstance(call.arguments, dict) and "id" in call.arguments},
        )
        if result is None:
            return _query_unavailable(call, delivery_check=check_input)
        if native:
            result.delivery_check = lambda: None if live() else _query_unavailable(call)
        return result

    return invoke


async def read_messenger(manager, request, *, preempted):
    """Return an existing draft or its original fallback status, never send it."""
    try:
        host = get_runtime(manager)
    except Exception:
        _log.warning("Messenger role runtime installation failed")
        return None
    if host is None:
        return None if unavailable(manager) else await request(lambda: not preempted())
    return await _read_turn(
        host, _MESSENGER, request,
        lambda outcome: {"text": outcome.text} if outcome.succeeded else {"fallback": True},
        live=_capture_current(host, lambda: not preempted(), allow_start=True), preemptible=True,
    )
