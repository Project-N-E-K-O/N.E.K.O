"""Keep a plugin's one-call result local and publish only its completion bit."""

from __future__ import annotations

from main_logic.tool_calling import ToolResult

from . import settings
from .execution import capture_tool_action
from .partitions import Partition
from .runtime import SessionScope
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


def capture(manager, session, call, *, native=False):
    """Keep the current plugin and dialogue through the existing wait bubble.

    A ``native`` voice client cancels its own tools on a new utterance, and the
    transcript of the utterance being answered can arrive while its tool runs.
    By default only input bypassing that client supersedes such a call.
    Explicit full mode keeps the stricter turn boundary.
    """
    tool = manager.tool_registry.get(call.name)
    if tool is None or not str((tool.metadata or {}).get("source", "")).startswith("plugin:"):
        return None

    async def decline(*, on_attempt=None):
        return unavailable(call)

    allow_transcript = native and not settings.full_enabled()
    try:
        ticket, key = capture_tool_action(
            manager, call, f"plugin:{call.name}", scope="session" if allow_transcript else "turn",
        )
        host = ticket.owner
    except Exception:
        return decline
    if host is None:
        # Only a live legacy ticket may bypass role dispatch.
        return None if ticket.current() else decline
    parent = host.root
    direct_input = host.direct_input_revision
    input_revision, generation = host.input_revision, host.reload_generation
    scope = SessionScope(host) if native else None

    def bound():
        return (
            host.direct_input_revision == direct_input
            and host.root is parent and getattr(manager, "session", None) is session
            and manager.tool_registry.get(call.name) is tool
        )

    def current():
        return ticket.current() and bound()

    def check_delivery():
        # The action and its branch are closed before the transport can write.
        # Recheck only delivery ownership, never claim or run the plugin again.
        expected = host.input_revision if allow_transcript else input_revision
        if scope is not None and scope.current(host, expected, generation) and bound():
            return None
        return unavailable(call, attempted=True)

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
                if native:
                    result.delivery_check = check_delivery
                return result
        except SessionError:
            return unavailable(call, attempted=attempted)
        finally:
            if claimed:
                ticket.finish(outcome)

    return invoke
