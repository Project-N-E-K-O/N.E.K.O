"""Short, read-only task queries and messenger drafts for the current dialogue."""

from __future__ import annotations

import logging

from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
from main_logic.tool_calling import ToolResult

from .partitions import Partition
from .runtime import SessionScope, get_runtime, unavailable
from .sessions import SessionError


_log = logging.getLogger(__name__)
# The partition clock starts before the tool. Leave time for its localized
# timeout result to be returned and read, without extending the tool timeout.
_QUERY = Partition("task_query", priority=75, ttl=TASK_TOOL_TIMEOUT_SECONDS + 1, max_bytes=8192, concurrency=2)
_MESSENGER = Partition("messenger", priority=40, ttl=35, max_bytes=8192)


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


def capture_query(manager, session, call):
    """Pin the existing built-in lookup before lighting the wait bubble."""
    tool = manager.tool_registry.get(call.name)
    if tool is None or tool.handler is None:
        return None

    async def decline():
        return ToolResult(
            call_id=call.call_id, name=call.name, is_error=True,
            output={"error": "task_query_unavailable", "retry": False},
        )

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

    async def invoke():
        result = await _read_turn(
            host, _QUERY, lambda _: manager.tool_registry.execute(call), _query_view,
            live=live,
            pending={"detail": isinstance(call.arguments, dict) and "id" in call.arguments},
        )
        return await decline() if result is None else result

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
