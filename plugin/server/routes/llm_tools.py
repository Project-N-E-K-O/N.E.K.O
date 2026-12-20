"""HTTP route that receives LLM tool dispatches from ``main_server``
and forwards them into the right plugin process via IPC.

Lifecycle::

    LLM picks a tool ──► main_server (port 48911) tool_router
                          │
                          │ POST callback_url
                          ▼
    user_plugin_server (port 48916) /api/llm-tools/callback/{pid}/{tool}
                          │
                          │ host.trigger("__llm_tool__{tool}", args)
                          ▼
    plugin process — runs the @llm_tool-decorated method

The plugin's handler is stored as a *dynamic entry* on the plugin side
(see ``plugin/sdk/plugin/llm_tool.py``); we therefore reuse the
already-mature ``comm_manager.trigger`` IPC plumbing instead of
inventing a parallel command channel. The entry id namespace is
``__llm_tool__{name}`` to avoid colliding with regular plugin entries.

Security
--------
``main_server``'s tool_router refuses to register a non-loopback
``callback_url`` (see ``_validate_local_callback_url`` there), and
``user_plugin_server`` itself only binds 127.0.0.1. Together that means
any request reaching this route originated from ``main_server`` running
on the same machine. We do not double-check loopback origin here; if
that boundary were ever loosened we would need to.
"""
from __future__ import annotations

import re
from typing import Any, Dict

from fastapi import APIRouter, Body, HTTPException

from plugin.core.call_registry import CallLink, Origin, delivery_link
from plugin.core.state import state
from plugin.logging_config import get_logger
from plugin.server.messaging.llm_tool_registry import (
    get_plugin_tool_timeout,
    has_plugin_tool,
    confirmed_tool_binding,
    tool_host_instance_id,
)

logger = get_logger("server.routes.llm_tools")

router = APIRouter(prefix="/api/llm-tools", tags=["llm-tools"])

# Fallback when the per-tool timeout isn't tracked (shouldn't happen
# normally because ``has_plugin_tool`` guards entry, but kept as a safety
# net so a registry desync doesn't 5xx the dispatcher). Mirrors
# ``ToolRegisterRequest.timeout_seconds`` default in
# ``main_routers/tool_router.py``.
_DEFAULT_TOOL_TIMEOUT_SECONDS = 30.0


def _entry_id_for_tool(tool_name: str) -> str:
    """Namespace LLM tool entries so they don't collide with regular
    plugin entries that happen to share a name."""
    return f"__llm_tool__{tool_name}"


# Same character set main_server accepts for a reply-tail subscription's
# ``entry_id`` (``ReplyHookSubscription`` in ``main_routers/tool_router.py``).
_REPLY_HOOK_ENTRY_ID = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def _is_reply_hook_entry(plugin_id: str, entry_id: str) -> bool:
    """Whether ``entry_id`` names a public ``plugin_entry`` the host has
    registered for ``plugin_id``.

    Reply-tail subscriptions can only target plugin entries, so a callback
    is dispatched only to entries present in the host registry under the
    ``plugin_entry`` event type. Private names (including the reserved
    ``__llm_tool__`` namespace) and handlers of other event types such as
    lifecycle are never subscription targets.
    """
    if not _REPLY_HOOK_ENTRY_ID.fullmatch(entry_id) or entry_id.startswith("_"):
        return False
    with state.acquire_event_handlers_read_lock():
        handler = state.event_handlers.get(f"{plugin_id}:plugin_entry:{entry_id}")
    meta = getattr(handler, "meta", None)
    return handler is not None and (getattr(meta, "event_type", None) or "plugin_entry") == "plugin_entry"


@router.post("/reply-completed/{plugin_id}/{entry_id}")
async def reply_completed_callback(
    plugin_id: str, entry_id: str, body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Notify an explicitly subscribed entry without a model tool call."""
    context = body.get("host_reply")
    if (
        not isinstance(context, dict) or context.get("source") != "plugin:" + plugin_id
        or context.get("call_id") != "reply_completed:" + entry_id
        or not isinstance(body.get("text"), str) or not isinstance(body.get("user_text"), str)
    ):
        raise HTTPException(status_code=400, detail="invalid reply completion context")
    timeout = body.get("timeout_seconds", 15.0)
    if type(timeout) not in (int, float) or not 0 < timeout <= 15.0:
        raise HTTPException(status_code=400, detail="invalid reply completion timeout")
    with state.acquire_plugin_hosts_read_lock():
        host = state.plugin_hosts.get(plugin_id)
    if host is None or not host.is_alive():
        raise HTTPException(status_code=404, detail={"code": "PLUGIN_NOT_RUNNING"})
    # Dispatch only to a reply-tail target the plugin registered with the host.
    if not _is_reply_hook_entry(plugin_id, entry_id):
        raise HTTPException(status_code=404, detail={"code": "ENTRY_NOT_REGISTERED"})
    # Callback return values are deliberately not fed into the conversation.
    # Images go through reply_tail.register with the host-issued context.
    try:
        with delivery_link(CallLink(Origin.of("chat_hook", context.get("call_id")))):
            await host.trigger(entry_id, {
                "text": body["text"], "user_text": body["user_text"],
                "has_attachments": body.get("has_attachments") is True,
                "_ctx": {"host_reply": dict(context), "lanlan_name": context.get("role")},
            }, float(timeout))
    except Exception:
        if not host.is_alive():
            raise HTTPException(status_code=404, detail={"code": "PLUGIN_NOT_RUNNING"}) from None
        raise
    return {"ok": True}


@router.post("/callback/{plugin_id}/{tool_name}/confirmed")
async def confirmed_llm_tool_callback(
    plugin_id: str, tool_name: str, body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Require both identities before invoking the captured host."""
    instance = body.get("host_instance_id")
    registration = body.get("registration_id")
    if not instance or instance != tool_host_instance_id() or body.get("name") != tool_name:
        raise HTTPException(status_code=409, detail="Tool host changed")
    with state.acquire_plugin_hosts_read_lock():
        host = state.plugin_hosts.get(plugin_id)
        role = body.get("live_role")
        binding = confirmed_tool_binding(plugin_id, tool_name, role, registration, host)
        if binding is None:
            raise HTTPException(status_code=409, detail="Tool registration changed")
    result = await _invoke_tool(plugin_id, tool_name, body, host, binding=binding)
    return {**result, "host_instance_id": instance, "registration_id": registration, "live_role": role}


@router.post("/callback/{plugin_id}/{tool_name}")
async def llm_tool_callback(
    plugin_id: str,
    tool_name: str,
    body: Dict[str, Any] = Body(...),
) -> Dict[str, Any]:
    """Dispatch an LLM tool call into the plugin process.

    Request body shape (sent by ``main_server``)::

        {"name": str, "arguments": dict, "call_id": str, "raw_arguments": str,
         "registration_id": str}  # Optional timeout selector for ordinary calls.

    Response body shape::

        {"output": <any JSON>, "is_error": bool, "error": <optional str>}

    ``main_server``'s ``_remote_dispatch`` translates a non-2xx status or
    a JSON ``is_error: true`` into a ``ToolResult.is_error`` so the model
    sees the error inline. We follow that contract precisely: errors
    here always return HTTP 200 with ``is_error: true``, never 5xx,
    because a 5xx makes the model see a dispatcher failure rather than a
    tool-level failure.
    """
    return await _invoke_tool(plugin_id, tool_name, body)


async def _invoke_tool(plugin_id, tool_name, body, host_obj=None, *, binding=None):
    arguments = body.get("arguments")
    if not isinstance(arguments, dict):
        # Defensive: the LLM might emit an empty arguments object as a
        # JSON array or string; coerce or reject explicitly so the
        # plugin never receives a non-dict.
        arguments = {}
    host_reply = body.get("host_reply")
    if isinstance(host_reply, dict) and host_reply.get("source") == "plugin:" + plugin_id:
        arguments = dict(arguments)
        # This reserved context comes from the host, never from model arguments.
        arguments["_ctx"] = {
            "host_reply": dict(host_reply),
            "lanlan_name": host_reply.get("role"),
            "channel": "chat_tool",
        }
    elif "_ctx" in arguments:
        arguments = dict(arguments)
        # Reserved context is strictly host-owned; drop any model-supplied keys.
        arguments["_ctx"] = {"channel": "chat_tool"}
    call_id = body.get("call_id") or ""

    # First sanity check: do we even know about this tool? Without this,
    # a stale main_server registration after a plugin restart would
    # quietly hang on the IPC trigger until the timeout. Returning 404
    # cleanly is much friendlier.
    if not has_plugin_tool(plugin_id, tool_name):
        logger.warning(
            "llm_tool_callback: unknown tool plugin_id={}, tool={} (call_id={})",
            plugin_id, tool_name, call_id,
        )
        return {
            "output": {"error": f"tool '{tool_name}' is not registered for plugin '{plugin_id}'"},
            "is_error": True,
            "error": "TOOL_NOT_REGISTERED",
        }

    # Look up the live plugin host. If the plugin crashed or was stopped
    # without clearing its tools (e.g. process kill), main_server still
    # has the registration but we can't dispatch — surface that as a
    # tool-level error.
    if host_obj is None:
        with state.acquire_plugin_hosts_read_lock():
            host_obj = state.plugin_hosts.get(plugin_id)
    if host_obj is None:
        logger.warning(
            "llm_tool_callback: plugin not running plugin_id={}, tool={}",
            plugin_id, tool_name,
        )
        return {
            "output": {"error": f"plugin '{plugin_id}' is not running"},
            "is_error": True,
            "error": "PLUGIN_NOT_RUNNING",
        }

    trigger = getattr(host_obj, "trigger", None)
    if not callable(trigger):
        # Should not happen in practice; the host contract guarantees
        # ``trigger``. If it does, treat it as a structural bug, not a
        # tool error — bubble up as 500 so it's loud in logs.
        raise HTTPException(status_code=500, detail="plugin host has no trigger() method")

    entry_id = _entry_id_for_tool(tool_name)
    # Use the per-tool timeout that was recorded at registration time
    # so a long-running tool isn't cut off at 30s on the plugin side
    # while ``main_server`` is still waiting for the HTTP response.
    # ``main_server`` itself uses the same value as its httpx timeout
    # (see ``_remote_dispatch``), so the two sides line up — small
    # buffer not subtracted because a plugin-side timeout already
    # produces a clean error JSON before main_server's HTTP timeout
    # fires (the await on ``trigger`` raises ``TimeoutError`` which we
    # convert into ``is_error: True`` below).
    if binding is None:
        registered_timeout = get_plugin_tool_timeout(plugin_id, tool_name, body.get("registration_id"))
    else:
        registered_timeout, handler_id = binding
        # Reserved host context is removed by the executor before argument validation.
        arguments = {**arguments, "_ctx": {**arguments.get("_ctx", {}), "_live_handler_id": handler_id}}
    timeout_seconds = (
        float(registered_timeout)
        if registered_timeout is not None and registered_timeout > 0
        else _DEFAULT_TOOL_TIMEOUT_SECONDS
    )

    # The plugin handler is invoked with ``arguments`` as kwargs; the
    # plugin SDK's adapter wraps the registered handler so it receives
    # ``**arguments`` directly (see ``register_llm_tool`` in
    # ``plugin/sdk/plugin/llm_tool.py``).
    try:
        with delivery_link(CallLink(Origin.of("chat_tool", call_id))):
            result = await trigger(entry_id, arguments, timeout_seconds)
    except TimeoutError as exc:
        # comm_manager.trigger raises plain TimeoutError on no-response
        # within `timeout`; surface as a tool error so the LLM can retry
        # rather than the dispatcher 5xxing.
        logger.warning(
            "llm_tool_callback timeout: plugin_id={}, tool={}, err={}",
            plugin_id, tool_name, str(exc),
        )
        return {
            "output": {"error": f"tool '{tool_name}' timed out after {timeout_seconds}s"},
            "is_error": True,
            "error": "TOOL_TIMEOUT",
        }
    except Exception as exc:
        logger.exception(
            "llm_tool_callback exception: plugin_id={}, tool={}, err_type={}",
            plugin_id, tool_name, type(exc).__name__,
        )
        return {
            "output": {"error": f"{type(exc).__name__}: {exc}"},
            "is_error": True,
            "error": type(exc).__name__,
        }

    # The plugin's handler can return either:
    #  - A plain value (str/dict/list/...) → wrap in {"output": value}.
    #  - A dict already shaped {"output": ..., "is_error": ...} →
    #    pass through verbatim. This is the path used when a handler
    #    wraps its own error semantics, e.g. via the SDK's Result type.
    #
    # ``is_error`` explicitly marks an error envelope. A successful image
    # envelope must contain both ``output`` and ``images``: an ``images`` key
    # alone is common business data (for example search-result URLs) and must
    # remain inside the model-visible output. A bare dict carrying only
    # ``output`` also stays data for backward compatibility.
    #
    # Deliberately differs from looks_like_tool_envelope in main_routers/tool_router.py; do not
    # merge them. That path's documented wire shape is {"output": ..., "is_error": ...},
    # and output alone is an envelope. Here values come from plugin handlers,
    # where output alone is ordinary data.
    if isinstance(result, dict) and (
        "is_error" in result or ("output" in result and "images" in result)
    ):
        out = {"is_error": bool(result.get("is_error", False))}
        if "output" in result:
            out["output"] = result["output"]
        else:
            out.update({
                key: value
                for key, value in result.items()
                if key not in {"output", "is_error", "error", "images"}
            })
        if result.get("error"):
            out["error"] = str(result["error"])
        # Keep omitting an empty list for wire compatibility. Malformed values
        # must still reach main_server's shared validator so it can attach an
        # ``_image_warnings`` entry instead of silently losing the field.
        if "images" in result:
            images = result["images"]
            if not isinstance(images, list) or images:
                out["images"] = images
        return out
    return {"output": result, "is_error": False}
