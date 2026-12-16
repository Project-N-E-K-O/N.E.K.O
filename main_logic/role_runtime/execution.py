"""Short, read-only task queries and messenger drafts for the current dialogue."""

from __future__ import annotations

from config.nekopower_settings import TASK_TOOL_TIMEOUT_SECONDS
from main_logic.tool_calling import ToolResult

from .partitions import Partition
from .runtime import get_runtime
from .sessions import SessionError


_QUERY = Partition("task_query", priority=75, ttl=TASK_TOOL_TIMEOUT_SECONDS, max_bytes=8192, concurrency=2)
_MESSENGER = Partition("messenger", priority=40, ttl=35, max_bytes=8192)


async def _read_turn(host, slot, request, project, *, version, current, pending=None, preemptible=False):
    """Keep the original result local. Only the bounded view crosses the fork."""
    parent = host.root

    def live():
        return host.current() and host.root is parent and host.input_revision == version and current()

    try:
        with slot.work(host, preemptible=preemptible) as branch:
            if not live():
                return None
            revision = 0
            if pending is not None:
                revision = host.kernel.publish(branch, pending, ttl=slot.ttl, expected_revision=0)
            result = await slot.wait_read(host, branch, lambda _: request(), current=live, revision=revision)
            if result is None or not live():
                return None
            view = project(result)
            receipt = host.kernel.publish(branch, view, ttl=slot.ttl, expected_revision=revision)
            if host.kernel.read(parent, branch, revision=receipt, max_bytes=slot.max_bytes) != view or not live():
                return None
            return result
    except SessionError:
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
    host = get_runtime(manager)
    if host is None:
        return None
    version = host.input_revision

    def current():
        return (
            getattr(manager, "session", None) is session
            and manager.tool_registry.get(call.name) is tool
        )

    async def invoke():
        result = await _read_turn(
            host, _QUERY, lambda: manager.tool_registry.execute(call), _query_view,
            version=version, current=current,
            pending={"detail": isinstance(call.arguments, dict) and "id" in call.arguments},
        )
        if result is None:
            return ToolResult(
                call_id=call.call_id, name=call.name, is_error=True,
                output={"error": "task_query_unavailable", "retry": False},
            )
        return result

    return invoke


async def read_messenger(manager, request, *, preempted):
    """Return an existing draft or its original fallback status, never send it."""
    host = get_runtime(manager)
    if host is None:
        return await request()
    return await _read_turn(
        host, _MESSENGER, request,
        lambda outcome: {"text": outcome.text} if outcome.succeeded else {"fallback": True},
        version=host.input_revision, current=lambda: not preempted(), preemptible=True,
    )
