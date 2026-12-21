"""Gate delayed Gemini Duplex actions at the existing role confirmation card."""

from __future__ import annotations

from dataclasses import replace
import json

from main_logic import live_plugin
from main_logic.role_runtime import action_confirm, runtime, settings
from main_logic.tool_calling import ToolResult


def _direct(host, tool, args):
    from main_logic.core.tool_calling import ENABLE_NEKOPOWER_TOOL_NAME, TOOLKIT_TOOL_NAME

    if tool.metadata.get("source") != "builtin":
        return False
    # Enabling NekoPower already requires its own local question.
    if host._only_looks_up(tool.name) or tool.name == ENABLE_NEKOPOWER_TOOL_NAME:
        return True
    if tool.name == host._self_settings_tool_name():
        return str(args.get("action") or "").strip().lower() in ("list", "get")
    if tool.name == TOOLKIT_TOOL_NAME:
        from main_logic.toolkit.registry import clean_arguments, resolve_call

        _, action, _ = resolve_call(clean_arguments(args), host, include_offline_only=False)
        return action is not None and not action.acts
    return False


async def dispatch(host, session, call):
    """No inference. Pin the handler and the arguments shown for this click."""
    registry = host.tool_registry
    tool = registry.get(call.name)
    connection = session.ws

    def declined():
        call.mark_never_ran()
        return ToolResult(call.call_id, call.name, {"error": "action_not_confirmed", "retry": False}, is_error=True)

    def valid():
        return (connection is not None and connection.current() and host.session is session
                and getattr(host, "_reload_pending", False) is not True
                and session.ws is connection and not connection.tools_paused
                and host.tool_registry is registry and registry.get(call.name) is tool
                and (call.matches_definition is None or call.matches_definition(tool))
                and (call.may_run is None or call.may_run(call.name)))

    if tool is None or not valid() or not isinstance(call.arguments, dict):
        return declined()
    if _direct(host, tool, call.arguments):
        return await host._on_tool_call(call, invoking_session=session)

    # Do not let post-turn recovery file a second task for this same input,
    # including when the user declines or no local controller is available.
    host._live_plugin_proposal_serial = getattr(host, "_user_turn_serial", None)
    if not settings.enabled():
        return declined()
    owner = runtime.get_runtime(host)
    if owner is None or action_confirm.pending(owner):
        return declined()
    source = str(tool.metadata.get("source") or "")
    plugin = source.startswith("plugin:")
    if plugin and not live_plugin._eligible(tool):
        return declined()
    binding = live_plugin._binding(tool)
    controller = action_confirm.Controller(host)
    revision = owner.input_revision
    generation = owner.reload_generation
    role = host.lanlan_name
    try:
        encoded = json.dumps(call.arguments, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
    except (TypeError, ValueError, RecursionError):
        return declined()
    question = f"{source} / {tool.name}\n{encoded}"
    result = None

    def current():
        return (valid() and settings.enabled() and owner.current() and owner.input_revision == revision
                and owner.reload_generation == generation and host.lanlan_name == role
                and controller.current(host) and live_plugin._binding(tool) == binding)

    async def execute():
        nonlocal result
        if not current():
            return False
        metadata = dict(call.provider_meta)
        if plugin:
            metadata.update(live_confirmation=binding, live_role=role)
        approved = replace(call, arguments=json.loads(encoded), provider_meta=metadata,
                           may_run=lambda name: name == call.name and current())
        result = await host._on_tool_call(approved, invoking_session=session)
        if result.is_error:
            raise RuntimeError("Duplex action outcome unknown")
        return True

    await action_confirm.offer_and_wait(owner, question, execute, current=current, controller=controller)
    return result if result is not None else declined()
