"""Materialize host-follow slots from the main app's model configuration.

Credentials stay in core_config.json; nothing is copied into plugin storage.
Each call resolves a fresh snapshot, so main-app provider/key changes apply to
the next plugin request without any notification hook.
"""
from __future__ import annotations

import copy
from typing import Any

from plugin.server.domain.model_config import HOST_API_MODEL_TYPES, ModelSlot, wire_protocol
from plugin.server.model_gateway.errors import ModelGatewayError


def _host_model_type(slot: ModelSlot) -> str:
    # The domain validator guarantees host_api is one of the followable tiers.
    return HOST_API_MODEL_TYPES[slot.host_api or "agent"]


def host_protocol(config: dict[str, Any]) -> str:
    """Pick the wire protocol exactly as the main app's client factory does.

    The main app speaks the Messages API for a tier whose provider type or
    request dialect (``api_protocol``: Claude, Kimi Code, the custom
    ``anthropic`` protocol) says so; diverging here would send OpenAI JSON to an
    endpoint that only speaks Anthropic.
    """
    from utils.llm_client.anthropic_client import _is_anthropic_endpoint

    from config.providers import API_PROTOCOL_CHAT_TEMPLATE

    if _is_anthropic_endpoint(provider_type=config.get("provider_type"), dialect=config.get("api_protocol")):
        return "anthropic_messages"
    if str(config.get("api_protocol") or "").strip().lower() == API_PROTOCOL_CHAT_TEMPLATE:
        # The tier's custom slot picked the chat_template interface protocol.
        return "chat_template"
    return "openai_chat"


def _is_kimi_code_url(base_url: str) -> bool:
    """Kimi Code's coding endpoint (api.kimi.com / api.kimi.ai, path /coding).

    Address check kept only for manual slots: their protocol list has no
    Kimi Code entry, and Kimi Code answers only the coding client's
    User-Agent. Host-follow slots use the followed tier's dialect.
    """
    from urllib.parse import urlparse

    raw = str(base_url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    return (parsed.hostname or "").lower() in ("api.kimi.com", "api.kimi.ai") and parsed.path.rstrip("/") == "/coding"


def _is_official_anthropic_url(base_url: str) -> bool:
    """Anthropic's own host; kept for manual ``anthropic_messages`` slots as for Kimi Code above."""
    from urllib.parse import urlparse

    raw = str(base_url or "").strip()
    if not raw:
        return False
    parsed = urlparse(raw if "://" in raw else f"//{raw}")
    return (parsed.hostname or "").lower() == "api.anthropic.com"


def manual_slot_dialect(protocol: str, base_url: str) -> str:
    """Request dialect of a manual slot, from its protocol.

    ``chat_template`` and ``dashscope`` are dialects of their own. A manual
    ``anthropic_messages`` slot keeps what it was before dialects existed:
    Kimi Code and Anthropic's own host by address, any other gateway nothing
    provider-specific. ``openai_chat`` adds nothing provider-specific.
    """
    from config.providers import API_PROTOCOL_ANTHROPIC, API_PROTOCOL_CHAT_TEMPLATE, API_PROTOCOL_DASHSCOPE

    if protocol in (API_PROTOCOL_CHAT_TEMPLATE, API_PROTOCOL_DASHSCOPE):
        return protocol
    if protocol == "anthropic_messages":
        if _is_kimi_code_url(base_url):
            return "kimi_code"
        if _is_official_anthropic_url(base_url):
            return API_PROTOCOL_ANTHROPIC
    return ""


def slot_dialect(slot: ModelSlot) -> str:
    """Request dialect of a slot: the followed tier's for host-follow, else from its protocol."""
    if slot.source == "host_follow":
        return slot.api_dialect
    return manual_slot_dialect(slot.protocol, slot.base_url)


def resolve_host_slot(slot: ModelSlot, *, config_manager: Any = None, for_task_agents: bool = False) -> ModelSlot:
    """Return an executable manual-shaped snapshot of a host-follow slot.

    ``for_task_agents``: resolved for the in-process task agents (NekoPower),
    which call a followed tier with its own provider type and so can use one
    behind the ChatGPT subscription; the plugin HTTP gateway cannot.
    """
    if slot.source != "host_follow":
        return slot
    if config_manager is None:
        from utils.config_manager import get_config_manager

        config_manager = get_config_manager()
    try:
        config = config_manager.get_model_api_config(_host_model_type(slot))
    except Exception as exc:
        raise ModelGatewayError(
            "host_api_not_configured", "The main app API configuration could not be read", 409, "model",
        ) from exc
    return materialize_host_slot(slot, config, for_task_agents=for_task_agents)


def materialize_host_slot(slot: ModelSlot, config: dict[str, Any], *, for_task_agents: bool = False) -> ModelSlot:
    base_url = str(config.get("base_url") or "").strip()
    model = str(config.get("model") or "").strip()
    if not base_url or not model:
        raise ModelGatewayError(
            "host_api_not_configured", "Configure the main app API before using this slot", 409, "model",
        )
    if not base_url.lower().startswith(("http://", "https://")):
        raise ModelGatewayError(
            "host_api_unsupported",
            "The followed main app model is not an HTTP chat endpoint (e.g. a WebSocket address)",
            409, "model",
        )
    if not for_task_agents and str(config.get("provider_type") or "").strip().lower() == "chatgpt":
        # Sign in with ChatGPT is a Responses API with an OAuth token held by
        # the main app; the plugin gateway speaks Chat Completions with a key.
        raise ModelGatewayError(
            "host_api_unsupported",
            "The followed main app model uses the ChatGPT subscription, which plugin model slots cannot call",
            409, "model",
        )
    from config.providers import normalize_api_dialect

    protocol = host_protocol(config)
    return slot.model_copy(update={
        "protocol": protocol,
        "base_url": base_url,
        "model": model,
        "api_key": str(config.get("api_key") or ""),
        "api_dialect": normalize_api_dialect(config.get("api_protocol")),
    })


def client_headers(protocol: str, dialect: str) -> dict[str, str]:
    """Extra request headers an endpoint requires of every client.

    Kimi Code serves its Messages API only to the coding client's User-Agent;
    the main app's client factory (utils/llm_client/factory.py) sends the
    same value.
    """
    from config.providers import is_kimi_code_dialect

    if protocol == "anthropic_messages" and is_kimi_code_dialect(dialect):
        return {"User-Agent": "claude-code/0.1.0"}
    return {}


# Request fields a provider extra_body must never inject into plugin calls:
# tool use and the streaming shape are the plugin's (and gateway's) decision.
_PLUGIN_OWNED_FIELDS = frozenset({
    "tools", "tool_choice", "parallel_tool_calls", "functions", "function_call",
    "stream", "stream_options", "n",
})
# Never merged from provider settings either: plugin model requests carry no
# temperature (scripts/check_no_temperature.py).
_NEVER_MERGED_FIELDS = frozenset({"temperature"})


def adapt_host_follow_request(slot: ModelSlot, request: dict[str, Any]) -> tuple[dict[str, Any], dict[str, str]]:
    """Shape a host-follow OpenAI request the way the main app sends it.

    The main app adapts every task agent call per provider/model; a slot that
    follows the same model must send the same request or plugin calls run with
    thinking on, ignore their output cap and miss the prompt cache. Mirrors
    ``nekopower/dsh/forward.py:prepare_request`` (itself a mirror of
    ``utils.llm_client.ChatOpenAI``):

    - provider behaviour is looked up by the followed tier's request dialect
      (``slot.api_dialect``), as the main app does;
    - the output budget moves to the field the endpoint honours
      (``get_token_limit_field``), value unchanged;
    - the task agent extra_body (``get_agent_extra_body`` +
      ``rewrite_router_reasoning``) is merged in, never overriding a field the
      request already carries and never adding tools;
    - provider cache headers (``get_cache_kwargs``) are returned for the send.

    Manual slots and the Messages protocol pass through unchanged. The result
    is deterministic, so the stream_options retry re-derives the same request.
    """
    if slot.source != "host_follow" or wire_protocol(slot.protocol) != "openai_chat":
        return request, {}
    from config.providers import (
        get_agent_extra_body,
        get_cache_kwargs,
        get_token_limit_field,
        rewrite_router_reasoning,
    )

    dialect = slot.api_dialect
    adapted = dict(request)
    budget_field = get_token_limit_field(dialect)
    for field in ("max_completion_tokens", "max_tokens"):
        # prepare_chat_request guarantees at most one budget field is present.
        if field in adapted and field != budget_field:
            adapted[budget_field] = adapted.pop(field)
    extra = get_agent_extra_body(slot.model, dialect) or None
    extra, effort = rewrite_router_reasoning(dialect, slot.model, extra)
    if effort is not None:
        adapted.setdefault("reasoning_effort", effort)
    for key, value in (extra or {}).items():
        # Only model settings (e.g. thinking controls) are merged. Tools stay
        # under the plugin's control: a provider default such as step-2-mini's
        # built-in web_search would otherwise bypass the tool_calling
        # capability check done in prepare_chat_request. Explicit plugin
        # parameters (and validated core fields) win.
        if key in _PLUGIN_OWNED_FIELDS or key in _NEVER_MERGED_FIELDS:
            continue
        # Deliberately unlike forward.py's body.update(extra) (provider wins):
        # here the plugin's explicit request wins over provider defaults.
        if key not in adapted:
            adapted[key] = copy.deepcopy(value)
    headers = {
        str(name): str(value)
        for name, value in (get_cache_kwargs(dialect).get("default_headers") or {}).items()
    }
    return adapted, headers


def is_free_host_key(api_key: str) -> bool:
    """Built-in free-tier credentials are metered; user-supplied keys are not."""
    return str(api_key or "").strip() == "free-access"


def is_free_host_config(config: dict[str, Any]) -> bool:
    return is_free_host_key(str(config.get("api_key") or ""))


def host_slot_status(slot: ModelSlot) -> dict[str, Any]:
    """Read-only display summary for the management UI; never includes credentials."""
    if slot.source != "host_follow":
        return {}
    from utils.config_manager import get_config_manager

    try:
        config = get_config_manager().get_model_api_config(_host_model_type(slot))
        materialize_host_slot(slot, config)
    except ModelGatewayError as exc:
        return {"configured": False, "error_code": exc.code, "message": exc.message}
    except Exception:
        return {"configured": False, "error_code": "host_api_not_configured"}
    return {
        "configured": True,
        "model": str(config.get("model") or ""),
        "protocol": host_protocol(config),
        "free": is_free_host_config(config),
    }