"""One optional GPT-Live tool proposal. Only a click can dispatch a plugin."""

from __future__ import annotations

import asyncio
import json
import os
from uuid import uuid4

from config.prompts.prompts_live_intent import PLUGIN_INSTRUCTIONS as _INSTRUCTIONS
from main_logic.tool_calling import ToolCall

MAX_TOOLS = 8
PLUGIN_INPUT_MAX_TOKENS = 1500
OUTPUT_TOKENS = 300
_ENVELOPE = 96


def enabled():
    from config.session_settings import role_runtime_explicitly_enabled

    return os.getenv("NEKO_OPENAI_LIVE_PLUGINS") == "1" and role_runtime_explicitly_enabled()


def _json(value):
    return json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def _binding(tool):
    meta = tool.metadata
    if meta.get("live_confirmation") and meta.get("host_instance_id") and meta.get("registration_id"):
        return meta["host_instance_id"], meta["registration_id"]
    return None


def _eligible(tool):
    return (str(tool.metadata.get("source", "")).startswith("plugin:")
            and not tool.metadata.get("offline_only") and not tool.metadata.get("reply_tail")
            and (tool.handler is not None or _binding(tool) is not None))


def _shortlist(text, tools, *, input_budget):
    from utils.tokenize import count_tokens, truncate_to_tokens

    # Lexical overlap ranks candidates only. Unmatched names remain eligible.
    def pairs(value):
        value = value.casefold()
        return set(zip(value, value[1:]))

    words = pairs(text)

    def rank(tool):
        return len(words & pairs(tool.name + " " + tool.description[:512]))

    selected = []
    data = {"request": text, "candidates": []}
    available = input_budget - _ENVELOPE - count_tokens(_INSTRUCTIONS)
    for tool in sorted(tools, key=rank, reverse=True):
        row = {"index": len(selected), "name": tool.name, "description": tool.description,
               "parameters": tool.parameters}
        data["candidates"].append(row)
        message = _json(data)
        if len(message) > input_budget * 6 or count_tokens(message) > available:
            data["candidates"].pop()
            continue
        selected.append(tool)
        if len(selected) == MAX_TOOLS:
            break
    message = _json(data)
    # Check the full schema on this worker, including the constant prompt.
    if selected and truncate_to_tokens(message, available) != message:
        return [], ""
    return selected, message


def _decode(raw, tools):
    from utils.tokenize import count_tokens

    if not isinstance(raw, str) or len(raw) > OUTPUT_TOKENS * 8 or count_tokens(raw) > OUTPUT_TOKENS:
        return None
    try:
        value = json.loads(raw)
        if not isinstance(value, dict) or set(value) != {"index", "arguments"}:
            return None
        index, args = value["index"], value["arguments"]
        if type(index) is not int or not 0 <= index < len(tools) or not isinstance(args, dict):
            return None
        tool = tools[index]
        props = tool.parameters.get("properties", {})
        if not set(tool.parameters.get("required", ())).issubset(args) or not set(args).issubset(props):
            return None
        types = {
            "string": (str,), "boolean": (bool,), "number": (int, float),
            "integer": (int,), "array": (list,), "object": (dict,), "null": (type(None),),
        }
        for key, arg in args.items():
            spec = props[key]
            if not isinstance(spec, dict):
                return None
            if "type" in spec:
                kind = spec["type"]
                allowed = kind if isinstance(kind, list) else [kind]
                if (any(not isinstance(k, str) or k not in types for k in allowed)
                        or not any(type(arg) in types[k] for k in allowed)):
                    return None
            if "enum" in spec:
                values = spec["enum"]
                if not isinstance(values, list) or not any(
                    isinstance(arg, bool) == isinstance(value, bool) and arg == value for value in values
                ):
                    return None
        # Keep the displayed arguments identical to the ones dispatched.
        encoded = _json(args)
        question = f'{tool.metadata["source"]} / {tool.name}\n{encoded}'
        if len(question) > 512:
            return None
        return tool, encoded, question
    except (TypeError, ValueError, RecursionError):
        return None


async def _select(text, tools, current):
    from utils.config_manager import get_config_manager
    from utils.llm_client import HumanMessage, SystemMessage, create_chat_llm_async

    selected, message = await asyncio.to_thread(
        _shortlist, text, tools, input_budget=PLUGIN_INPUT_MAX_TOKENS,
    )
    if not selected or not current() or os.getenv("NEKO_OFFLINE_REVIEW") == "1":
        return None
    manager = get_config_manager(migrate=False)
    cfg = await manager.aget_model_api_config("agent")
    if not (cfg or {}).get("model") or not current():
        return None
    llm = await create_chat_llm_async(
        cfg["model"], cfg.get("base_url"), cfg.get("api_key"),
        provider_type=cfg.get("provider_type"), api_protocol=cfg.get("api_protocol"),
        max_completion_tokens=OUTPUT_TOKENS, timeout=5, max_retries=0,
    )
    async with llm:
        if not current():
            return None
        ok, _ = await manager.aconsume_agent_daily_quota(source="live.plugin", units=1)
        if not ok or not current():
            return None
        response = await llm.ainvoke([
            SystemMessage(content=_INSTRUCTIONS), HumanMessage(content=message),
        ])
    return await asyncio.to_thread(_decode, response.content, selected)


def bind_live_plugin(host, session):
    """Pin the initiating turn before classification, including its post-turn check."""
    from main_logic.role_runtime import action_confirm

    def capture():
        owner = getattr(host, "_role_runtime", None)
        if not enabled():
            return None
        controller = action_confirm.Controller(host)
        serial = getattr(host, "_user_turn_serial", None)
        marks = getattr(host, "_turn_provisional_acts", None)
        if (owner is None or not owner.current() or type(serial) is not int
                or not controller.current(host) or action_confirm.is_remote_backend_deployment()):
            return None
        revision, generation = owner.input_revision, owner.reload_generation
        role = host.lanlan_name
        connection = session.ws
        registry = host.tool_registry
        tools = [tool for tool in registry.all() if _eligible(tool)]
        if not tools:
            return None

        async def propose(text, current):
            def valid():
                return (
                    current() and enabled() and controller.current(host)
                    and host.session is session and session.ws is connection
                    and host._user_turn_serial == serial
                    and host.lanlan_name == role and host.tool_registry is registry and owner.current()
                    and owner.input_revision == revision and owner.reload_generation == generation
                )

            # The input can outlive a short acknowledgment. Its old provisional
            # set may no longer be installed. Never mark a later reply's set.
            if (not text.strip() or len(text) > 500 or not valid()
                    or getattr(host, "_last_live_action_serial", None) == serial
                    or getattr(host, "_live_plugin_proposal_serial", None) == serial
                    or not isinstance(marks, set) or marks or host._turn_acted_through_tools
                    or host._turn_provisional_acts
                    or action_confirm.pending(owner)):
                return False
            # A user interruption can start a new turn without closing the
            # previous reply. Reserve this input serial, not a shared mark.
            host._live_plugin_proposal_serial = serial
            words = connection.dialogue.worded_revision
            offered = False

            def without_card():
                if host._live_plugin_proposal_serial == serial:
                    host._live_plugin_proposal_serial = None
                if getattr(host, "_live_plugin_unchecked_serial", None) == serial:
                    # The reply ended first and its check was held back for a
                    # card. The user may be taking the request back in newer
                    # words, which then belong to that turn's own check. Noise,
                    # a blank caption and a renewed session bring no such check.
                    host._live_plugin_unchecked_serial = None
                    if connection.dialogue.worded_revision == words and host._user_turn_serial == serial:
                        host.sync_message_queue.put({
                            "type": "system", "data": "turn check", "user_turn_serial": serial,
                        })

            async def undelivered():
                without_card()

            try:
                async with asyncio.timeout(6):
                    proposal = await _select(text, tools, valid)
                if proposal is None or not valid():
                    return False
                tool, arguments, question = proposal
                binding = _binding(tool)

                def same_tool():
                    return (valid() and registry.get(tool.name) is tool and _eligible(tool)
                            and _binding(tool) == binding)

                async def dispatch():
                    if not same_tool():
                        return False
                    call = ToolCall(
                        name=tool.name, call_id=uuid4().hex, arguments=json.loads(arguments),
                        may_run=lambda name: name == tool.name and same_tool(),
                        provider_meta={"live_confirmation": binding, "live_role": role},
                    )
                    result = await session._execute_tool_call(call)
                    # The execution receipt belongs to the original request.
                    # A lost voice reply must never lead to another dispatch.
                    if same_tool():
                        await _report(connection, result, same_tool)
                    if result.is_error:
                        # A remote failure is not proof that nothing happened.
                        raise RuntimeError("Plugin execution not confirmed")
                    return True

                offered = action_confirm.offer(
                    owner, question, dispatch, current=same_tool, on_unavailable=undelivered,
                    controller=controller,
                )
                return offered
            finally:
                if not offered:
                    without_card()

        return propose

    return capture


async def _report(connection, result, current):
    from .omni_realtime_client._live_updates import MAX_UPDATE_TOKENS
    from utils.tokenize import count_tokens

    payload = {"tool": result.name, "ok": not result.is_error}
    try:
        if not result.is_error and not result.images:
            body = _json({**payload, "result": result.output})
            if len(body) <= 4096 and await asyncio.to_thread(count_tokens, body) <= MAX_UPDATE_TOKENS:
                payload["result"] = result.output
        async with asyncio.timeout(3):
            if await connection.updates.submit(_json(payload), guard=current, announce=True) and current():
                connection.client._note_live_result_sent()
    except Exception:
        # Execution is already settled. Do not convert a failed announcement
        # into a failed tool or log arbitrary plugin output.
        return
