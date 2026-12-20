"""Keep a plugin's one-call result local and publish only its completion bit."""

from __future__ import annotations

from main_logic.tool_calling import ToolResult

from .execution import capture_tool_action
from .partitions import Partition
from .runtime import unavailable as runtime_unavailable
from .sessions import SessionError

# The host bounds the entire handoff, including images. A plugin's execution
# timeout does not expire its receipt. The branch closes on leaving work().
_PLUGIN_CALL = Partition("plugin_call", priority=65, ttl=3600, max_bytes=64, concurrency=4)


def unavailable(call, *, attempted=False):
    if not attempted:
        call.mark_never_ran()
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

    async def decline(*, on_attempt=None):
        return unavailable(call)

    try:
        ticket, key = capture_tool_action(manager, call, f"plugin:{call.name}")
        host = ticket.owner
    except Exception:
        # A failed installation must not dispatch the tool outside its role.
        return decline
    if host is None:
        return decline if runtime_unavailable(manager) else None
    parent = host.root

    def current():
        return (
            ticket.current()
            and host.root is parent and getattr(manager, "session", None) is session
            and manager.tool_registry.get(call.name) is tool
        )

    async def invoke(*, on_attempt=None):
        attempted = claimed = False
        outcome = "failed"
        try:
            if not current():
                return unavailable(call)
            with _PLUGIN_CALL.work(host) as branch:
                claimed = ticket.claim(key)
                if not claimed:
                    return unavailable(call)
                if on_attempt is not None:
                    on_attempt()
                attempted = True
                result = await manager.tool_registry.execute(call)
                # The plugin ran even if the reply or its image then expires.
                if not result.is_error:
                    outcome = "done"
                if not current():
                    return unavailable(call, attempted=True)
                receipt = {"ok": not result.is_error}
                revision = host.kernel.publish(branch, receipt, ttl=_PLUGIN_CALL.ttl, expected_revision=0)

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
        finally:
            if claimed:
                ticket.finish(outcome)

    return invoke
