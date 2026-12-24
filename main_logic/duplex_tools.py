"""Gate delayed Gemini Duplex actions at the existing role confirmation card."""

from __future__ import annotations

from dataclasses import replace
import json
import unicodedata

from config.prompts.prompts_task_tools import DISPATCH_TOOL_NAME
from main_logic import live_plugin
from main_logic.role_runtime import action_confirm, runtime, settings
from main_logic.tool_calling import ToolResult


def _visible(text: str) -> str:
    """Expose formatting controls while keeping readable Unicode and JSON escapes."""
    return "".join(
        json.dumps(ch, ensure_ascii=True)[1:-1]
        if unicodedata.category(ch) in {"Cf", "Cc", "Cs", "Zl", "Zp"} else ch
        for ch in text
    )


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

    def declined(reason="tool unavailable"):
        call.mark_never_ran()
        return ToolResult(call.call_id, call.name, {"error": reason, "retry": False}, is_error=True)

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
    if not settings.full_enabled():
        return declined()
    if call.name == DISPATCH_TOOL_NAME and tool.metadata.get("source") == "builtin":
        # Held after an external chat answered: say so now instead of asking
        # the user to confirm what the handler would then refuse.
        held = host._dispatch_held_reply()
        if held is not None:
            return ToolResult(call.call_id, call.name, held)
    owner = runtime.get_runtime(host)
    if owner is None:
        return declined()
    if action_confirm.offered_this_turn(owner):
        return declined("one_confirmation_per_turn")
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
    # JSON quoting distinguishes a literal backslash from an escaped
    # character. Check the *displayed* length in the shared card service.
    label = " / ".join(json.dumps(s, ensure_ascii=False)[1:-1] for s in (source, tool.name))
    question = f"{_visible(label)}\n{_visible(encoded)}"
    result = None

    def current():
        return (valid() and settings.full_enabled() and owner.current() and owner.input_revision == revision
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
        if source == "builtin" and call.name == DISPATCH_TOOL_NAME:
            from main_logic.role_runtime.execution import DispatchReceipt, dispatch_receipt

            receipt = DispatchReceipt()
            token = dispatch_receipt.set(receipt)
            try:
                result = await host._on_tool_call(approved, invoking_session=session)
            finally:
                dispatch_receipt.reset(token)
            if result.is_error or receipt.outcome == "unknown":
                raise RuntimeError("Duplex task outcome unknown")
            if receipt.outcome == "pending":
                return "pending"
            return receipt.outcome == "applied"
        result = await host._on_tool_call(approved, invoking_session=session)
        if result.is_error:
            raise RuntimeError("Duplex action outcome unknown")
        return True

    shown = await action_confirm.offer_and_wait(owner, question, execute, current=current, controller=controller)
    if result is not None:
        return result
    return declined("action_not_confirmed") if shown else declined()
