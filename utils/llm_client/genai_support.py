# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Shared google-genai SDK loading, message conversion, proxy routing, and usage helpers.

This module is the canonical L1 owner of mutable google-genai SDK state
(``_genai``, ``_genai_types``, ``_GENAI_AVAILABLE``) and protocol helpers shared
by higher-level clients. ``google.genai`` itself is imported lazily inside
:func:`_ensure_genai` so importing ``utils.llm_client`` never pulls heavy SDK
dependencies onto the startup critical path.
"""

from __future__ import annotations

import base64
import json
import re
import sys
from types import ModuleType
from typing import Any, Optional
from urllib.parse import urlsplit

from utils.logger_config import get_module_logger

from .messages import AIMessage, HumanMessage, SystemMessage

logger = get_module_logger(__name__)

_genai = None
_genai_types = None
_GENAI_AVAILABLE: bool | None = None  # None = import not yet attempted

_GENAI_STATE_ATTRS = frozenset({"_GENAI_AVAILABLE", "_genai", "_genai_types"})


def _genai_reason_str(value: Any) -> Optional[str]:
    """Extract readable enum value/name from google-genai FinishReason/BlockedReason."""
    if value is None:
        return None
    enum_val = getattr(value, "value", None)
    if isinstance(enum_val, str) and enum_val.strip():
        return enum_val.strip()
    return str(value)


def _ensure_genai() -> bool:
    """Import google-genai on first call and cache the result (success or failure).

    Returns whether the SDK is available. Under a concurrent race the worst case is one
    duplicate import; Python's module cache makes it idempotent with no side effects.
    """
    global _genai, _genai_types, _GENAI_AVAILABLE
    # Explicit unavailability outranks even injected globals, serving as tests' forced-fallback switch.
    if _GENAI_AVAILABLE is False:
        return False
    # An existing object (real import or test-injected mock) is trusted directly without reimporting.
    if _genai is not None and _genai_types is not None:
        _GENAI_AVAILABLE = True
        return True
    try:
        from google import genai as genai_mod
        from google.genai import types as genai_types_mod

        # Fill only missing components, preserving injected _genai mocks.
        if _genai is None:
            _genai = genai_mod
        if _genai_types is None:
            _genai_types = genai_types_mod
        _GENAI_AVAILABLE = True
    except Exception:  # pragma: no cover — environment-specific
        # Never overwrite externally forced availability or clear test-injected _genai/_genai_types;
        # failed imports retain partial mocks under the fill-missing-only rule.
        if _GENAI_AVAILABLE is None:
            _GENAI_AVAILABLE = False
    # Available requires both a true flag and present objects, avoiding forced True plus failed imports
    # falsely advertising availability and dereferencing absent _genai_types.
    return bool(_GENAI_AVAILABLE) and _genai is not None and _genai_types is not None


class _GenaiToolsUnsupported(Exception):
    """Raised by the genai SDK path when tool support is unavailable
    (SDK missing, model rejected, etc.) so the caller can fall back to
    the OpenAI-compat path with tools silently disabled."""


# Gemini thought_signature differs by route: native SDK exposes raw bytes through Part
# .thought_signature, while OpenAI-compatible APIs expose base64 strings through
# tool_calls[].extra_content.google.thought_signature.
# Store shared tool-history dicts in the latter JSON-serializable form, suitable for disk
# persistence and unchanged replay when switching routes mid-history.
_EXTRA_CONTENT_VENDOR_KEY = "google"
_THOUGHT_SIGNATURE_KEY = "thought_signature"


def _extra_content_from_thought_signature(signature: Any) -> Optional[dict]:
    """Wrap a native ``Part.thought_signature`` into the shared history shape.

    Returns ``None`` when the part carries no signature, so ordinary
    non-thinking turns never grow an ``extra_content`` key."""
    if not signature:
        return None
    if isinstance(signature, str):
        encoded = signature  # Already base64; some SDK versions return str directly.
    else:
        try:
            encoded = base64.b64encode(bytes(signature)).decode("ascii")
        except (TypeError, ValueError) as e:
            logger.debug("genai: unusable thought_signature dropped: %s", e)
            return None
    return {_EXTRA_CONTENT_VENDOR_KEY: {_THOUGHT_SIGNATURE_KEY: encoded}}


# What Google documents to send as the signature of a function call the API did
# not produce itself (Gemini API docs, "Thought signatures", FAQ): the call is
# then taken as it stands instead of being held against a signature.
_COMPOSED_CALL_SIGNATURE = b"skip_thought_signature_validator"


def composed_tool_call_extra_content(
    model: str | None, base_url: str | None, *, provider_type: str | None, dialect: str | None,
) -> Optional[dict]:
    """``extra_content`` for a tool call the host puts into the history itself.

    Gemini signs its calls and wants each one back with its signature. One
    without any is refused, or (the overseas free route) handed to the model
    as a line of text in her own words, which teaches her to write such lines
    instead of calling. ``None`` for every other model: they sign nothing, and
    a strict endpoint may refuse a field it does not know.
    """
    from utils.free_route import is_free_overseas_route
    from utils.genai_route import is_native_genai_route

    if (
        is_native_genai_route(model, base_url, dialect=dialect)
        or "gemini" in str(model or "").lower()
        or is_free_overseas_route("free" in (provider_type, dialect), base_url)
    ):
        return _extra_content_from_thought_signature(_COMPOSED_CALL_SIGNATURE)
    return None


def _thought_signature_from_extra_content(extra_content: Any) -> Optional[bytes]:
    """Inverse of ``_extra_content_from_thought_signature``: pull the base64
    signature out of a history entry and decode it back to the bytes the
    native SDK wants. ``None`` when absent or unparseable."""
    if not isinstance(extra_content, dict):
        return None
    vendor = extra_content.get(_EXTRA_CONTENT_VENDOR_KEY)
    if not isinstance(vendor, dict):
        return None
    encoded = vendor.get(_THOUGHT_SIGNATURE_KEY)
    if not encoded or not isinstance(encoded, str):
        return None
    # Only locally written signatures guarantee standard alphabets/padding; compatibility
    # endpoint strings inherit Google's choices. Accept both alphabets and restore
    # missing padding instead of silently losing signatures over encoding conventions,
    # reintroducing the very 400 being fixed. validate=True still rejects genuine garbage.
    normalized = encoded.replace("-", "+").replace("_", "/")
    normalized += "=" * (-len(normalized) % 4)
    try:
        return base64.b64decode(normalized, validate=True)
    except (ValueError, TypeError) as e:
        logger.warning("genai: malformed thought_signature in history dropped: %s", e)
        return None


def _genai_function_call_part(types, *, call_id: str, name: str, args: dict, signature: Optional[bytes]):
    """Build the ``Part(function_call=...)`` for a replayed tool call, carrying
    ``thought_signature`` when history has one.

    Gemini rejects a follow-up request whose function-call history lost the
    signature (400 INVALID_ARGUMENT), so this is what makes multi-round tool
    calling work at all on thinking models. Falls back to a signature-less
    part if the installed SDK's ``Part`` doesn't accept the field — an old
    SDK is better served by the pre-existing (broken-for-Gemini-3) behaviour
    than by a hard crash."""
    fc = types.FunctionCall(id=call_id, name=name, args=args)
    if signature:
        try:
            return types.Part(function_call=fc, thought_signature=signature)
        except Exception as e:  # pragma: no cover — old google-genai only
            logger.warning(
                "genai: Part rejected thought_signature (%s); replaying without it",
                e,
            )
    return types.Part(function_call=fc)


def _genai_messages_to_contents(
    messages: list,
) -> tuple[Optional[str], list]:
    """Translate a conversation history list into the
    ``(system_instruction, contents)`` tuple expected by google-genai
    ``generate_content_stream``.

    - SystemMessage -> goes to ``system_instruction`` (genai keeps it
      out of ``contents``; first-system-message wins).
    - HumanMessage / AIMessage / dicts (assistant w/ tool_calls, tool
      role) -> ``Content`` entries.

    Plain dicts with role=assistant + tool_calls are translated to
    ``Content(role="model", parts=[Part(function_call=...)])``; role=tool
    becomes ``Content(role="user", parts=[Part(function_response=...)])``.
    """
    if not _ensure_genai():
        raise _GenaiToolsUnsupported("google-genai SDK not importable")
    types = _genai_types
    system_instruction: Optional[str] = None
    contents: list = []

    for msg in messages:
        # ---- BaseMessage objects (existing path) --------------------
        if isinstance(msg, SystemMessage):
            if system_instruction is None:
                system_instruction = msg.content if isinstance(msg.content, str) else str(msg.content)
            else:
                system_instruction += "\n" + (msg.content if isinstance(msg.content, str) else str(msg.content))
            continue
        if isinstance(msg, HumanMessage):
            parts = _genai_parts_from_content(msg.content)
            contents.append(types.Content(role="user", parts=parts))
            continue
        if isinstance(msg, AIMessage):
            parts = _genai_parts_from_content(msg.content)
            contents.append(types.Content(role="model", parts=parts))
            continue
        # ---- Plain dict path (tool-calling history) -----------------
        if isinstance(msg, dict):
            role = msg.get("role")
            if role == "system":
                txt = msg.get("content", "")
                if isinstance(txt, str):
                    system_instruction = (system_instruction + "\n" + txt) if system_instruction else txt
                continue
            if role == "assistant":
                tool_calls = msg.get("tool_calls") or []
                if tool_calls:
                    # Mixed same-turn text/function_call: content holds
                    # streamed pre-tool text already shown to the user. Replay
                    # this text alongside function_call parts so next-turn
                    # generate_content_stream does not repeat or reverse it.
                    parts = []
                    text_content = msg.get("content")
                    if isinstance(text_content, str) and text_content.strip():
                        parts.append(types.Part(text=text_content))
                    for tc in tool_calls:
                        fn = tc.get("function") or {}
                        try:
                            args = (
                                json.loads(fn.get("arguments") or "{}")
                                if isinstance(fn.get("arguments"), str)
                                else (fn.get("arguments") or {})
                            )
                        except json.JSONDecodeError:
                            args = {"_raw": fn.get("arguments") or ""}
                        parts.append(
                            _genai_function_call_part(
                                types,
                                call_id=tc.get("id") or "",
                                name=fn.get("name") or "",
                                args=args,
                                # Replay thought_signature with its own function_call,
                                # or Gemini thinking models return 400 next turn.
                                signature=_thought_signature_from_extra_content(
                                    tc.get("extra_content")
                                ),
                            )
                        )
                    contents.append(types.Content(role="model", parts=parts))
                else:
                    parts = _genai_parts_from_content(msg.get("content", ""))
                    contents.append(types.Content(role="model", parts=parts))
                continue
            if role == "tool":
                # Best-effort: parse the JSON content back into a dict for
                # ``response`` since genai expects a structured response.
                raw_out = msg.get("content", "")
                try:
                    parsed = json.loads(raw_out) if isinstance(raw_out, str) else raw_out
                except json.JSONDecodeError:
                    parsed = {"result": raw_out}
                if not isinstance(parsed, dict):
                    parsed = {"result": parsed}
                # Gemini FunctionResponse.name must exactly match the original function_call.name,
                # or servers discard results as ownerless messages.
                # Older/external history may omit it; search earlier assistant tool_calls for matching
                # tool_call_id and never substitute the ID itself.
                fn_name = msg.get("name") or ""
                if not fn_name:
                    tcid = msg.get("tool_call_id") or ""
                    if tcid:
                        # Search preceding assistant tool_calls backward.
                        for prev in reversed(messages[: messages.index(msg)] if msg in messages else []):
                            prev_calls = (prev.get("tool_calls") or []) if isinstance(prev, dict) else []
                            for tc in prev_calls:
                                if tc.get("id") == tcid:
                                    fn_name = (tc.get("function") or {}).get("name") or ""
                                    break
                            if fn_name:
                                break
                if not fn_name:
                    # No match: placeholder names such as unknown_tool cannot match
                    # original function calls and create permanently orphaned
                    # tool results, wasting tokens. Skip malformed messages directly.
                    logger.warning(
                        "genai message conversion: dropping tool message with no "
                        "resolvable function name, tool_call_id=%s",
                        msg.get("tool_call_id"),
                    )
                    continue
                contents.append(
                    types.Content(
                        role="user",
                        parts=[types.Part.from_function_response(name=fn_name, response=parsed)],
                    )
                )
                continue
            if role == "user":
                parts = _genai_parts_from_content(msg.get("content", ""))
                contents.append(types.Content(role="user", parts=parts))
                continue
        # Fallback: stringify
        contents.append(
            types.Content(
                role="user",
                parts=[types.Part(text=str(getattr(msg, "content", msg)))],
            )
        )
    return system_instruction, contents


def _genai_parts_from_content(content: Any) -> list:
    """Render a ``BaseMessage.content`` value as a list of
    ``types.Part``. Strings become ``Part(text=...)``; multimodal lists
    (the ``[{type:image_url, image_url:{url:"data:image/jpeg;base64,..."}}, {type:text, text:...}]``
    shape built for vision turns) become a mix of
    ``inline_data`` parts and ``text`` parts."""
    types = _genai_types
    if isinstance(content, str):
        return [types.Part(text=content)]
    if isinstance(content, list):
        parts: list = []
        for entry in content:
            if not isinstance(entry, dict):
                parts.append(types.Part(text=str(entry)))
                continue
            etype = entry.get("type")
            if etype == "text":
                parts.append(types.Part(text=entry.get("text") or ""))
            elif etype == "image_url":
                url = (entry.get("image_url") or {}).get("url") or ""
                if url.startswith("data:image/"):
                    try:
                        header, b64 = url.split(",", 1)
                        mime = header.split(";")[0].split(":", 1)[-1] or "image/jpeg"
                        parts.append(
                            types.Part.from_bytes(
                                data=base64.b64decode(b64),
                                mime_type=mime,
                            )
                        )
                    except Exception:
                        parts.append(types.Part(text=f"[image dropped: {entry.get('image_url')}]"))
                else:
                    parts.append(types.Part(text=f"[image url unsupported: {url}]"))
            else:
                parts.append(types.Part(text=json.dumps(entry, ensure_ascii=False)))
        return parts or [types.Part(text="")]
    return [types.Part(text=str(content))]


def _should_use_genai_sdk(model: str, base_url: str | None, *, dialect: str | None) -> bool:
    """Decide whether to route this Gemini-flavoured call through
    the native google-genai SDK instead of the OpenAI-compat endpoint.

    Returns True only when:
      1. ``google-genai`` is importable in the running env, AND
      2. the slot's request dialect is Google's own Gemini one (the named
         provider or the custom ``gemini`` protocol).

    This is a transport choice, not a capability one: both paths carry
    ``tools`` to the model, so callers never have to ask which one they
    landed on before handing over a tool definition. lanlan's free proxy
    exposes only the OpenAI-compat surface and therefore stays on the
    OpenAI path — it forwards tools like any other compat endpoint.
    """
    # Cheap route-string checks precede native Gemini SDK import,
    # keeping ordinary OpenAI-compatible/greeting client construction off heavyweight genai
    # imports; actual native users need it immediately afterward anyway.
    from utils.genai_route import is_native_genai_route

    if not is_native_genai_route(model, base_url, dialect=dialect):
        return False
    # Route checks need only availability booleans; respect known/forced flags, including tests
    # forcing _GENAI_AVAILABLE without google-genai, and import lazily only when unknown.
    if _GENAI_AVAILABLE is None:
        return _ensure_genai()
    return bool(_GENAI_AVAILABLE)


def _extract_genai_thinking_config(types: Any, extra_body: Any) -> Any:
    """Translate provider extra_body thinking config into google-genai ThinkingConfig."""
    if not isinstance(extra_body, dict) or not extra_body:
        return None
    inner = extra_body.get("extra_body")
    google_cfg = inner.get("google") if isinstance(inner, dict) else extra_body.get("google")
    tc = google_cfg.get("thinking_config") if isinstance(google_cfg, dict) else extra_body.get("thinking_config")
    if not isinstance(tc, dict) or not tc:
        return None
    thinking_cls = getattr(types, "ThinkingConfig", None)
    if thinking_cls is None:
        return None
    kwargs: dict[str, Any] = {}
    if tc.get("thinking_budget") is not None:
        kwargs["thinking_budget"] = int(tc["thinking_budget"])
    if tc.get("thinking_level") is not None:
        kwargs["thinking_level"] = tc["thinking_level"]
    if tc.get("include_thoughts") is not None:
        kwargs["include_thoughts"] = bool(tc["include_thoughts"])
    if not kwargs:
        return None
    try:
        return thinking_cls(**kwargs)
    except Exception as exc:
        logger.debug("genai ThinkingConfig build skipped: %s", exc)
        return None


def _resolve_genai_extra_body(
    client: Any,
    *,
    has_override: bool,
    override_extra_body: Any,
) -> Any:
    """Resolve effective extra_body for a google-genai call iteration."""
    if has_override:
        return override_extra_body
    llm = getattr(client, "llm", None)
    if llm is not None and hasattr(llm, "extra_body"):
        llm_eb = llm.extra_body
        if isinstance(llm_eb, (dict, type(None))):
            return llm_eb
    from config.providers import get_extra_body

    return get_extra_body(
        getattr(client, "model", "") or "",
        getattr(client, "api_protocol", None),
    )


def _extract_genai_usage_dict(usage_meta: Any) -> dict[str, int]:
    """Extract normalized token counts from a google-genai usage_metadata object."""
    if usage_meta is None:
        return {
            "prompt_tokens": 0,
            "completion_tokens": 0,
            "total_tokens": 0,
            "cached_tokens": 0,
        }
    prompt_tokens = int(getattr(usage_meta, "prompt_token_count", 0) or 0)
    candidates_tokens = int(getattr(usage_meta, "candidates_token_count", 0) or 0)
    thoughts_tokens = int(getattr(usage_meta, "thoughts_token_count", 0) or 0)
    completion_tokens = candidates_tokens + thoughts_tokens
    total_tokens = int(getattr(usage_meta, "total_token_count", 0) or (prompt_tokens + completion_tokens))
    cached_tokens = int(getattr(usage_meta, "cached_content_token_count", 0) or 0)
    return {
        "prompt_tokens": prompt_tokens,
        "completion_tokens": completion_tokens,
        "total_tokens": total_tokens,
        "cached_tokens": cached_tokens,
    }


def _record_genai_usage(
    model: str,
    usage_meta: Any,
    *,
    success: bool = True,
    source: str = "utils/llm_client",
) -> None:
    """Record one native google-genai API call into TokenTracker."""
    try:
        from utils.token_tracker import TokenTracker, _current_call_type

        counts = _extract_genai_usage_dict(usage_meta)
        TokenTracker.get_instance().record(
            model=model or "unknown",
            prompt_tokens=counts["prompt_tokens"],
            completion_tokens=counts["completion_tokens"],
            total_tokens=counts["total_tokens"],
            cached_tokens=counts["cached_tokens"],
            call_type=_current_call_type.get("unknown"),
            source=source,
            success=success,
        )
    except Exception as exc:
        logger.debug("genai TokenTracker record skipped: %s", exc)


# Google's own Gemini API hosts. The genai SDK talks to its default endpoint on
# its own; a slot URL on these hosts names that service, which is why it was
# never passed before. Any other host is a proxy the user set up for the
# Gemini API, and requests must go there.
_GENAI_SDK_HOSTS = frozenset({"generativelanguage.googleapis.com"})
# Vertex AI regional hosts: <region>-aiplatform.googleapis.com.
_GENAI_SDK_HOST_SUFFIX = "aiplatform.googleapis.com"


# Trailing API path the slot URL may end with (the OpenAI-compatible route the
# other calls of the slot use, or a bare API version): the SDK appends its own
# ``/v1beta/...``, so these are dropped and anything before them is kept.
_GENAI_TRAILING_API_PATH = re.compile(r"(?:/v\d+(?:alpha|beta)?\d*)?(?:/openai)?/*$", re.IGNORECASE)
# Sent to a proxy when the slot has no key, as the OpenAI-compatible path does:
# with no key the SDK would read GOOGLE_API_KEY / GEMINI_API_KEY from the
# environment and send it to the proxy.
_GENAI_PROXY_PLACEHOLDER_KEY = "sk-placeholder"


def _genai_client_base_url(base_url: str | None) -> str:
    """Base URL for the SDK on a Gemini-API proxy, or '' for Google's own hosts / no URL.

    The proxy's path prefix is kept (``https://gw.example/tenant/google``);
    only a trailing API version / ``/openai`` route is dropped, and so are
    credentials in the authority part."""
    raw = str(base_url or "").strip()
    if not raw:
        return ""
    try:
        parts = urlsplit(raw)
        host = (parts.hostname or "").lower()
    except ValueError:
        return ""
    if not parts.scheme or not host:
        return ""
    if host in _GENAI_SDK_HOSTS or host.endswith(_GENAI_SDK_HOST_SUFFIX):
        return ""
    prefix = _GENAI_TRAILING_API_PATH.sub("", parts.path or "")
    return f"{parts.scheme}://{parts.netloc.rsplit('@', 1)[-1]}{prefix}"


def _build_genai_client(
    *,
    api_key: str | None,
    base_url: str | None = None,
) -> Any:
    """Build a google-genai Client, passing proxy base_url when not on Google's hosts."""
    try:
        # A proxy URL (custom ``gemini`` protocol) receives the requests; on
        # Google's own hosts the SDK default endpoint is used as before.
        proxy = _genai_client_base_url(base_url)
        if proxy:
            return _genai.Client(
                api_key=api_key or _GENAI_PROXY_PLACEHOLDER_KEY,
                http_options=_genai_types.HttpOptions(base_url=proxy),
            )
        return _genai.Client(api_key=api_key or None)
    except Exception as e:
        raise _GenaiToolsUnsupported(f"genai.Client init failed: {e}") from e


class _OwnerAttrDescriptor:
    """Data descriptor forwarding attribute read/write/delete to the canonical owner module.

    Using a real data descriptor (instead of ``__getattribute__``/``__setattr__`` alone)
    satisfies pytest's ``_is_data_descriptor`` check so ``monkeypatch.setattr`` snapshots
    and restores the live owner value rather than reading ``target.__dict__`` (which would
    either restore a stale import-time value or delete the attribute on undo).
    """

    __slots__ = ("_owner", "_attr")

    def __init__(self, owner: ModuleType, attr: str) -> None:
        self._owner = owner
        self._attr = attr

    def __get__(self, obj: Any, objtype: type | None = None) -> Any:
        if obj is None:
            return self
        return getattr(self._owner, self._attr)

    def __set__(self, obj: Any, value: Any) -> None:
        setattr(self._owner, self._attr, value)

    def __delete__(self, obj: Any) -> None:
        delattr(self._owner, self._attr)


def _install_genai_state_proxy(module_name: str) -> None:
    """Forward mutable google-genai SDK state access on ``module_name`` to this module.

    Note on ``unittest.mock.patch(..., create=True)``: because proxied state
    attributes are exposed through class-level data descriptors (and intentionally
    excluded from ``target.__dict__`` so regular ``patch`` never restores stale
    import-time snapshots), ``unittest.mock.patch(..., create=True)`` treats them
    as non-local and calls ``delattr`` on exit. Callers requiring ``create=True``
    must patch the canonical owner ``utils.llm_client.genai_support`` directly.
    """
    target = sys.modules[module_name]
    owner = sys.modules[__name__]
    if target is owner:
        return
    proxied = _GENAI_STATE_ATTRS
    # Always remove import-time/reload snapshots from target.__dict__ (including on
    # importlib.reload when proxy_cls is already installed) so unittest.mock.patch
    # never snapshots stale module-dict values instead of live owner state.
    for attr in proxied:
        target.__dict__.pop(attr, None)

    base_cls = type(target)
    if getattr(base_cls, "_genai_state_proxy_owner", None) is owner:
        return
    if not issubclass(base_cls, ModuleType):
        base_cls = ModuleType

    namespace: dict[str, Any] = {
        "_genai_state_proxy_owner": owner,
    }
    for attr in proxied:
        namespace[attr] = _OwnerAttrDescriptor(owner, attr)

    proxy_cls: type[ModuleType]

    def __dir__(self) -> list[str]:
        names = set(super(proxy_cls, self).__dir__())
        for attr in proxied:
            if hasattr(owner, attr):
                names.add(attr)
            else:
                names.discard(attr)
        return sorted(names)

    namespace["__dir__"] = __dir__
    proxy_cls = type("_GenaiStateProxyModule", (base_cls,), namespace)
    target.__class__ = proxy_cls
