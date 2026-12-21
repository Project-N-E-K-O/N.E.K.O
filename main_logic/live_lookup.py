"""Read-only Live lookups use the host registry, never a provider-supplied tool name."""

from __future__ import annotations

import asyncio
import json
from uuid import uuid4

from main_logic.tool_calling import ToolCall
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

_READS = {
    "memory": ("recall_memory", "query"),
    "knowledge": ("query_public_knowledge", "query"),
    "progress": ("query_tasks", "question"),
}


def _project(name, value):
    from main_logic.omni_realtime_client._live_updates import MAX_UPDATE_TOKENS
    from utils.tokenize import count_tokens

    if not isinstance(value, str) or not value.strip():
        return None
    # The shared memory renderer selects whole entries and their prior
    # wordings. Do not cut a long result in half at the transport boundary.
    if len(value) > 4096:
        logger.info("[live-lookup] %s result dropped: %d chars", name, len(value))
        return None
    body = json.dumps(
        {"tool": name, "result": value.strip(), "action_confirmed": False},
        ensure_ascii=False, separators=(",", ":"),
    )
    tokens = count_tokens(body)
    if tokens > MAX_UPDATE_TOKENS:
        logger.info(
            "[live-lookup] %s result dropped: %d tokens over the %d limit", name, tokens, MAX_UPDATE_TOKENS,
        )
        return None
    return body


def bind_live_lookup(host, session):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    async def lookup(route, text, current):
        spec = _READS.get(route)
        if not spec or not text.strip() or len(text) > 500 or not current():
            return None
        name, field = spec
        registry = getattr(host, "tool_registry", None)
        tool = registry.get(name) if registry is not None else None
        if tool is None or tool.handler is None or tool.metadata.get("source") != "builtin":
            return None
        owner = getattr(host, "_role_runtime", None)
        generation = getattr(owner, "reload_generation", None)
        serial = getattr(host, "_user_turn_serial", None)
        connection = session.ws

        def valid():
            return (
                host.session is session and session.ws is connection
                and connection is not None and connection.current()
                and getattr(host, "_reload_pending", False) is not True
                and getattr(host, "_user_turn_serial", None) == serial
                and getattr(host, "_role_runtime", None) is owner
                and (owner is None or (
                    owner.current() and getattr(owner, "reload_generation", None) == generation
                ))
                and host.tool_registry is registry and registry.get(name) is tool
                and host._only_looks_up(name) and not tool.metadata.get("offline_only")
            )

        if not valid() or session.on_tool_call is None:
            return None
        call = ToolCall(
            name=name, arguments={field: text}, call_id=uuid4().hex,
            may_run=lambda candidate: candidate == name and current() and valid(),
        )
        result = await session._execute_tool_call(call)
        if result.is_error or result.images or not valid():
            return None
        content = await asyncio.to_thread(_project, name, result.output)
        return LiveResult(content, announce=True, valid=valid) if content and valid() else None

    return lookup
