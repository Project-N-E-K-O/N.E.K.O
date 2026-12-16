"""Keep a plugin's one-call result local and publish only its completion bit."""

from __future__ import annotations

from main_logic.tool_calling import ToolResult

from .partitions import Partition
from .runtime import SessionScope, get_runtime
from .sessions import SessionError


def unavailable(call, *, attempted=False):
    # A missing receipt cannot tell us whether the plugin performed its action.
    return ToolResult(
        call_id=call.call_id, name=call.name, is_error=True,
        output={"error": "plugin_outcome_unknown" if attempted else "plugin_unavailable", "retry": False},
    )


def capture(manager, session, call):
    """Keep the current plugin and dialogue through the existing wait bubble."""
    tool = manager.tool_registry.get(call.name)
    if tool is None or not str((tool.metadata or {}).get("source", "")).startswith("plugin:"):
        return None
    host = get_runtime(manager)
    if host is None:
        return None
    parent = host.root
    scope = SessionScope(host)
    input_revision, generation = host.input_revision, host.reload_generation

    def current():
        return (
            scope.current(host, input_revision, generation)
            and host.root is parent and getattr(manager, "session", None) is session
            and manager.tool_registry.get(call.name) is tool
        )

    async def invoke():
        attempted = False
        try:
            try:
                ttl = float(tool.metadata.get("timeout_seconds") or 30)
            except (ValueError, TypeError, OverflowError):
                return unavailable(call)
            slot = Partition("plugin_call", priority=65, ttl=ttl, max_bytes=64, concurrency=4)
            if not current():
                return unavailable(call)
            with slot.work(host) as branch:
                attempted = True
                result = await manager.tool_registry.execute(call)
                if not current():
                    return unavailable(call, attempted=True)
                receipt = {"ok": not result.is_error}
                revision = host.kernel.publish(branch, receipt, ttl=ttl, expected_revision=0)

                def abandoned():
                    try:
                        return not current() or host.kernel.read(parent, branch, revision=revision) != receipt
                    except SessionError:
                        return True

                if abandoned():
                    return unavailable(call, attempted=True)
                if result.images:
                    await manager._route_tool_images(result, invoking_session=session, abandon_if=abandoned)
                    if abandoned():
                        return unavailable(call, attempted=True)
                return result
        except SessionError:
            return unavailable(call, attempted=attempted)

    return invoke
