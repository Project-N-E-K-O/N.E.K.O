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
"""Anthropic-compatible chat client and wire-format conversion helpers."""

from __future__ import annotations
import base64
import copy
import hashlib
import json as _json
import os
import threading
import weakref
from collections import OrderedDict
from typing import TYPE_CHECKING, Any, AsyncIterator, Awaitable, Callable
from urllib.parse import urlparse

if TYPE_CHECKING:
    pass

from .cache_control import (
    _apply_anthropic_cache_control,
    _extract_full_cache_hints,
    _has_anthropic_cache_control,
    _has_anthropic_cache_scope,
    _is_cache_control_rejection,
    _is_cache_scope_rejection,
    _select_static_system_breakpoints,
    _split_system_prefix_blocks_with_static,
    _strip_anthropic_cache_control,
    _strip_anthropic_cache_scope,
)
from .lifecycle import (
    _active_character, _dialog_slop_lang, _close_async_openai_client_from_sync_best_effort,
    _close_chat_clients_best_effort, _substitute_character_placeholders,
)
from .messages import LLMResponse, LLMStreamChunk, _normalize_messages, _usage_with_openai_aliases
from .thinking import strip_thinking_segments

Anthropic: Any = None

AsyncAnthropic: Any = None

# Anthropic requires thinking / redacted_thinking blocks in a tool turn to be returned unchanged (Sonnet 5.5's
# between_tools also returns progress notes as thinking blocks between tool calls). The caller stores
# history in OpenAI format, which cannot hold these blocks, so keep the original assistant
# content keyed by tool_use id and restore it unchanged when returning the current tool turn. Both constraints prevent conflicts with preserved-thinking prefix
# validation (a block is valid only while system / tools / earlier messages remain unchanged; new accounts default to 400):
#   - Replay only tool turns after the last real user message (the API allows earlier turns to be omitted);
#   - Replay only when this request's system + tools + all messages before that turn exactly match the values used to create the block
#     (for example, do not replay if tools were removed to force a final response at the tool-turn limit, or if the caller rewrote earlier history).
#
# If these conditions are not met, use the old behavior: omit thinking blocks.
_TOOL_TURN_REPLAY_MAX = 1024
_tool_turn_replay: "OrderedDict[str, tuple[str, list[dict]]]" = OrderedDict()
_tool_turn_replay_lock = threading.Lock()
_REPLAY_BLOCK_FIELDS = {
    "thinking": ("thinking", "signature"),
    "redacted_thinking": ("data",),
    "text": ("text",),
    "tool_use": ("id", "name", "input"),
}


def _replay_context_key(payload: dict[str, Any], prior_messages: Any) -> str:
    """Digest of everything a thinking block is bound to: system, tools and earlier messages.

    Strips ephemeral ``cache_control`` markers before hashing so rolling
    prompt-cache breakpoints moving across turns never invalidate preserved
    thinking-block replay keys.
    """
    # Store only a digest: history may contain base64 screenshots, and keeping them verbatim as cache keys would exhaust memory.
    cleaned = _strip_anthropic_cache_control(
        {
            "system": payload.get("system"),
            "tools": payload.get("tools"),
            "messages": prior_messages,
        }
    )
    raw = _json.dumps(
        {
            "system": cleaned.get("system"),
            "tools": cleaned.get("tools"),
            "messages": cleaned.get("messages"),
        },
        sort_keys=True,
        ensure_ascii=False,
        default=str,
    )
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def _replay_block_from_sdk(block: Any) -> dict | None:
    """Copy one response content block into a request-shaped dict, or None if unsupported."""
    block_type = getattr(block, "type", None)
    if isinstance(block, dict):
        block_type = block.get("type")
    fields = _REPLAY_BLOCK_FIELDS.get(block_type)
    if fields is None:
        return None
    out: dict[str, Any] = {"type": block_type}
    for field in fields:
        value = block.get(field) if isinstance(block, dict) else getattr(block, field, None)
        if value is None:
            if field == "input":
                value = {}
            elif field in ("thinking", "text", "signature"):
                value = ""
            else:
                return None
        out[field] = value
    return out


def _remember_tool_turn(blocks: list[dict], context_key: str) -> None:
    """Remember a tool-calling assistant turn that carries thinking blocks."""
    if not any(b.get("type") in ("thinking", "redacted_thinking") for b in blocks):
        return
    ids = [str(b.get("id") or "") for b in blocks if b.get("type") == "tool_use"]
    if not ids or not all(ids):
        return
    entry = (context_key, copy.deepcopy(blocks))
    with _tool_turn_replay_lock:
        for tool_use_id in ids:
            _tool_turn_replay[tool_use_id] = entry
            _tool_turn_replay.move_to_end(tool_use_id)
        while len(_tool_turn_replay) > _TOOL_TURN_REPLAY_MAX:
            _tool_turn_replay.popitem(last=False)


def _remember_tool_turn_from_response(resp: Any, context_key: str) -> None:
    if getattr(resp, "stop_reason", None) != "tool_use":
        return
    blocks = []
    for block in getattr(resp, "content", None) or []:
        converted = _replay_block_from_sdk(block)
        if converted is None:
            return
        blocks.append(converted)
    _remember_tool_turn(blocks, context_key)


def _remember_streamed_tool_turn(
    blocks: dict[int, dict], tool_json: dict[int, str], context_key: str
) -> None:
    ordered = []
    for index in sorted(blocks):
        block = blocks[index]
        if block.get("type") == "tool_use" and tool_json.get(index):
            try:
                block["input"] = _json.loads(tool_json[index])
            except ValueError:
                return
        ordered.append(block)
    _remember_tool_turn(ordered, context_key)


def _replay_tool_turn(blocks: Any, context_key: str) -> list[dict] | None:
    """Return the original content of this tool turn when its ids and request context match."""
    if not isinstance(blocks, list):
        return None
    ids = [b.get("id") for b in blocks if isinstance(b, dict) and b.get("type") == "tool_use"]
    if not ids:
        return None
    with _tool_turn_replay_lock:
        entry = _tool_turn_replay.get(str(ids[0]))
        if entry is not None:
            # Refresh on a cache hit so another session cannot evict an active tool turn.
            for tool_use_id in ids:
                if tool_use_id in _tool_turn_replay:
                    _tool_turn_replay.move_to_end(tool_use_id)
    if entry is None:
        return None
    cached_key, cached = entry
    if cached_key != context_key:
        return None
    # Tool calls (id / name / input) must match the current history; otherwise the restored parameters would be stale
    # and would not match the following tool_result. Ignore text: the caller sanitizes assistant text, and replaying
    # exactly what the model produced is more accurate.
    def _calls(content: list) -> list:
        return [
            (b.get("id"), b.get("name"), b.get("input"))
            for b in content
            if isinstance(b, dict) and b.get("type") == "tool_use"
        ]
    if _calls(cached) != _calls(blocks):
        return None
    return copy.deepcopy(cached)


def _apply_tool_turn_replay(payload: dict[str, Any]) -> None:
    """Restore thinking blocks of the current tool round in a finished request payload."""
    messages = payload.get("messages")
    if not isinstance(messages, list):
        return
    # A user message containing tool_result continues the tool turn (images in tool results are merged into adjacent user
    # messages, so the whole message need not consist only of tool_result).
    last_user_index = -1
    for index, msg in enumerate(messages):
        if msg.get("role") != "user":
            continue
        content = msg.get("content")
        if not isinstance(content, list) or not any(
            isinstance(b, dict) and b.get("type") == "tool_result" for b in content
        ):
            last_user_index = index
    for index in range(last_user_index + 1, len(messages)):
        msg = messages[index]
        if msg.get("role") != "assistant":
            continue
        context_key = _replay_context_key(payload, messages[:index])
        replayed = _replay_tool_turn(msg.get("content"), context_key)
        if replayed is not None:
            messages[index] = {**msg, "content": replayed}


def _parse_base_url(base_url: str | None):
    if not base_url:
        return None
    raw = str(base_url).strip()
    if not raw:
        return None
    if "://" not in raw:
        raw = f"//{raw}"
    try:
        return urlparse(raw)
    except ValueError:
        # A malformed hand-entered address (e.g. an unclosed IPv6 bracket) is
        # passed to the SDK as typed instead of failing client construction.
        return None

def _normalize_anthropic_sdk_base_url(base_url: str | None, dialect: str | None = None) -> str | None:
    """Drop a bare ``/v1`` path in Anthropic's own dialect: the SDK appends ``/v1/messages``."""
    from config.providers import is_anthropic_official_dialect

    if not is_anthropic_official_dialect(dialect):
        return base_url
    parsed = _parse_base_url(base_url)
    if parsed is None:
        return base_url
    if parsed.path.rstrip("/") == "/v1":
        scheme = parsed.scheme or "https"
        # The query (if any) goes out as request query parameters:
        # _anthropic_sdk_base_url_query. Left on the base URL, the SDK would
        # append /v1/messages after it.
        return f"{scheme}://{parsed.netloc}"
    return base_url


def _anthropic_sdk_base_url_query(base_url: str | None, dialect: str | None = None) -> dict[str, str]:
    """Query parameters of a ``/v1`` URL that ``_normalize_anthropic_sdk_base_url`` drops.

    A gateway may route on them (e.g. a tenant); they are sent with every
    request through the SDK's ``default_query``."""
    from urllib.parse import parse_qsl

    if _normalize_anthropic_sdk_base_url(base_url, dialect) == base_url:
        return {}
    parsed = _parse_base_url(base_url)
    # A mapping, as the SDK's default_query takes; a repeated key keeps its last
    # value (the SDK would send a list value as ``key[]=``).
    return dict(parse_qsl(parsed.query, keep_blank_values=True)) if parsed is not None else {}

def _is_anthropic_endpoint(*, provider_type: str | None = None, dialect: str | None = None) -> bool:
    """Whether a slot speaks the Anthropic Messages API format.

    Decided by the slot's provider type and request dialect (the chosen
    provider or protocol), never by the address."""
    from config.providers import is_anthropic_messages_dialect

    if provider_type and str(provider_type).lower() == "anthropic":
        return True
    return is_anthropic_messages_dialect(dialect)

def _detect_image_media_type(image_bytes: bytes) -> str:
    """Guess image media type from magic bytes."""
    if image_bytes[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if image_bytes[:3] == b"GIF":
        return "image/gif"
    if image_bytes[:2] == b"BM":
        return "image/bmp"
    if image_bytes[:4] == b"RIFF" and len(image_bytes) >= 12 and image_bytes[8:12] == b"WEBP":
        return "image/webp"
    if image_bytes[:2] == b"\xff\xd8":
        return "image/jpeg"
    return "image/jpeg"

def _coerce_anthropic_max_tokens(value: Any, *, default: int = 2048) -> int:
    if value is None:
        return default
    try:
        parsed = int(value)
    except (TypeError, ValueError):
        return default
    return max(1, parsed)

def _anthropic_usage_to_dict(usage: Any) -> dict[str, Any]:
    if usage is None:
        return {}
    if isinstance(usage, dict):
        data = dict(usage)
    elif hasattr(usage, "model_dump"):
        data = usage.model_dump()
    else:
        data = {
            key: getattr(usage, key)
            for key in (
                "input_tokens",
                "output_tokens",
                "cache_creation_input_tokens",
                "cache_read_input_tokens",
                "cache_creation",
            )
            if hasattr(usage, key)
        }
    out = {str(k): v for k, v in data.items() if v is not None}
    creation = out.get("cache_creation")
    if creation is not None and not isinstance(creation, dict):
        if hasattr(creation, "model_dump"):
            out["cache_creation"] = creation.model_dump()
        else:
            sub = {
                key: getattr(creation, key)
                for key in ("ephemeral_5m_input_tokens", "ephemeral_1h_input_tokens")
                if getattr(creation, key, None) is not None
            }
            if sub:
                out["cache_creation"] = sub
    return out

def _merge_anthropic_usage(target: dict[str, Any], usage: Any) -> None:
    target.update(_anthropic_usage_to_dict(usage))

def _anthropic_usage_with_openai_aliases(usage: dict[str, Any]) -> dict[str, Any]:
    """Expose Anthropic usage under both native and shared token field names."""
    return _usage_with_openai_aliases(usage, add_cache=True)

def _record_anthropic_token_usage(model: str, usage_dict: dict[str, Any]) -> None:
    if not usage_dict:
        return
    try:
        from utils.token_tracker import record_anthropic_usage
        record_anthropic_usage(model=model, usage=usage_dict)
    except Exception:
        # Usage telemetry must never make an otherwise valid response fail.
        pass

def _anthropic_stop_reason_to_finish_reason(stop_reason: Any) -> str | None:
    if not stop_reason:
        return None
    reason = str(stop_reason)
    return {
        "end_turn": "stop",
        "stop_sequence": "stop",
        "max_tokens": "length",
        "tool_use": "tool_calls",
        "refusal": "content_filter",
    }.get(reason, reason)

def _convert_openai_content_to_anthropic(content: Any) -> list[dict]:
    """Convert an OpenAI message content value to Anthropic content blocks."""
    blocks: list[dict] = []
    if content is None:
        return blocks
    if isinstance(content, str):
        if content:
            blocks.append({"type": "text", "text": content})
        return blocks
    if not isinstance(content, list):
        blocks.append({"type": "text", "text": str(content)})
        return blocks

    for part in content:
        if part is None:
            continue
        if not isinstance(part, dict):
            blocks.append({"type": "text", "text": str(part)})
            continue
        part_type = part.get("type", "")
        if part_type == "text":
            text = part.get("text", "")
            if text:
                block: dict[str, Any] = {"type": "text", "text": text}
                if isinstance(part.get("cache_control"), dict):
                    block["cache_control"] = dict(part["cache_control"])
                blocks.append(block)
        elif part_type == "image_url":
            image_url_data = part.get("image_url", {}) or {}
            url = image_url_data.get("url", "") if isinstance(image_url_data, dict) else str(image_url_data)
            if url.startswith("data:"):
                try:
                    _, base64_data = url.split(",", 1)
                    image_bytes = base64.b64decode(base64_data)
                    blocks.append({
                        "type": "image",
                        "source": {
                            "type": "base64",
                            "media_type": _detect_image_media_type(image_bytes),
                            "data": base64_data,
                        },
                    })
                except Exception:
                    blocks.append({"type": "text", "text": "[图片解析失败]"})
            elif url:
                blocks.append({"type": "text", "text": f"[图片: {url}]"})
        else:
            blocks.append(part)
    return blocks

def _anthropic_text_from_blocks(blocks: list[dict]) -> str:
    text_parts: list[str] = []
    for block in blocks:
        if not isinstance(block, dict):
            continue
        if block.get("type") == "text":
            text = str(block.get("text") or "")
            if text:
                text_parts.append(text)
        elif block:
            text_parts.append(_json.dumps(block, ensure_ascii=False))
    return "\n".join(text_parts)

def _drop_unanswered_anthropic_tool_uses(messages: list[dict], tool_use_ids: set[str]) -> None:
    """Remove tool_use blocks that have no matching tool_result in history."""
    if not tool_use_ids:
        return
    for message in messages:
        if message.get("role") != "assistant":
            continue
        content = message.get("content")
        if not isinstance(content, list):
            continue
        message["content"] = [
            block
            for block in content
            if not (
                isinstance(block, dict)
                and block.get("type") == "tool_use"
                and str(block.get("id") or "") in tool_use_ids
            )
        ] or [{"type": "text", "text": "..."}]

def _convert_openai_tool_call_to_anthropic(
    tool_call: Any,
    *,
    fallback_id: str | None = None,
) -> dict[str, Any] | None:
    if not isinstance(tool_call, dict):
        tool_call = {
            "id": getattr(tool_call, "id", ""),
            "type": getattr(tool_call, "type", ""),
            "function": getattr(tool_call, "function", None),
        }
    fn = tool_call.get("function")
    if fn is not None and not isinstance(fn, dict):
        fn = {
            "name": getattr(fn, "name", ""),
            "arguments": getattr(fn, "arguments", ""),
        }
    fn = fn if isinstance(fn, dict) else {}
    name = str(fn.get("name") or tool_call.get("name") or "").strip()
    if not name:
        return None
    raw_args = fn.get("arguments", {})
    if isinstance(raw_args, str):
        try:
            parsed_args = _json.loads(raw_args) if raw_args.strip() else {}
        except Exception:
            parsed_args = {"arguments": raw_args}
    elif isinstance(raw_args, dict):
        parsed_args = raw_args
    else:
        parsed_args = {}
    tool_use_id = str(tool_call.get("id") or fallback_id or name)
    return {
        "type": "tool_use",
        "id": tool_use_id,
        "name": name,
        "input": parsed_args,
    }

def _convert_openai_tool_schema_to_anthropic(tool: Any) -> dict[str, Any] | None:
    """Convert an OpenAI Chat Completions tool definition to Anthropic schema."""
    if tool is None:
        return None
    if not isinstance(tool, dict):
        if hasattr(tool, "model_dump"):
            tool = tool.model_dump()
        else:
            tool = {
                "name": getattr(tool, "name", ""),
                "description": getattr(tool, "description", ""),
                "input_schema": getattr(tool, "input_schema", None) or getattr(tool, "parameters", None),
            }

    fn = tool.get("function") if isinstance(tool, dict) else None
    if fn is not None and not isinstance(fn, dict):
        fn = {
            "name": getattr(fn, "name", ""),
            "description": getattr(fn, "description", ""),
            "parameters": getattr(fn, "parameters", None),
        }
    fn = fn if isinstance(fn, dict) else {}

    name = str(fn.get("name") or tool.get("name") or "").strip()
    if not name:
        return None

    input_schema = fn.get("parameters") or tool.get("input_schema") or tool.get("parameters")
    if not isinstance(input_schema, dict):
        input_schema = {"type": "object", "properties": {}}
    input_schema = dict(input_schema)
    input_schema.setdefault("type", "object")

    converted: dict[str, Any] = {
        "name": name,
        "input_schema": input_schema,
    }
    description = fn.get("description") or tool.get("description")
    if description:
        converted["description"] = str(description)
    return converted

def _convert_openai_tools_to_anthropic(tools: Any) -> list[dict[str, Any]]:
    if not tools:
        return []
    if isinstance(tools, dict):
        tools = [tools]
    converted = []
    for tool in tools:
        anthropic_tool = _convert_openai_tool_schema_to_anthropic(tool)
        if anthropic_tool:
            converted.append(anthropic_tool)
    return converted

def _convert_openai_tool_choice_to_anthropic(tool_choice: Any) -> dict[str, Any] | None:
    if tool_choice is None:
        return None
    if isinstance(tool_choice, str):
        choice = tool_choice.strip().lower()
        if choice in {"auto", "any", "none"}:
            return {"type": choice}
        if choice in {"required", "required_auto"}:
            return {"type": "any"}
        return None
    if not isinstance(tool_choice, dict):
        return None

    if isinstance(tool_choice.get("type"), str):
        choice_type = tool_choice["type"].strip().lower()
        if choice_type in {"auto", "any", "none"}:
            return {"type": choice_type}
        if choice_type == "tool" and tool_choice.get("name"):
            return {"type": "tool", "name": str(tool_choice["name"])}
        if choice_type == "function":
            fn = tool_choice.get("function")
            if isinstance(fn, dict) and fn.get("name"):
                return {"type": "tool", "name": str(fn["name"])}
    return None

def _convert_openai_tool_result_to_anthropic(
    msg: dict,
    *,
    tool_use_id: str | None = None,
) -> dict[str, Any]:
    blocks = _convert_openai_content_to_anthropic(msg.get("content"))
    resolved_tool_use_id = str(
        tool_use_id
        or msg.get("tool_call_id")
        or msg.get("id")
        or msg.get("name")
        or "tool_result"
    )
    content: str | list[dict] = _anthropic_text_from_blocks(blocks)
    if any(isinstance(block, dict) and block.get("type") != "text" for block in blocks):
        content = blocks
    return {
        "type": "tool_result",
        "tool_use_id": resolved_tool_use_id,
        "content": content,
    }

def _convert_orphan_tool_result_to_user_blocks(msg: dict) -> list[dict]:
    blocks = _convert_openai_content_to_anthropic(msg.get("content"))
    text = _anthropic_text_from_blocks(blocks)
    if text:
        return [{"type": "text", "text": f"[tool result] {text}"}]
    return [{"type": "text", "text": "[tool result]"}]

def _convert_normalized_to_anthropic_with_hints(
    normalized: list[dict],
    *,
    split_system_indices: set[int] | None = None,
    static_system_indices: set[int] | None = None,
    ephemeral_indices: set[int] | None = None,
) -> tuple[str | list[dict], list[dict], int, list[int] | None, bool, tuple[int, int] | None]:
    """Convert already-normalized OpenAI-format dicts to Anthropic wire structures.

    Returns ``(system, fixed_messages, tail_block_count, system_bp_indices,
    mark_system_tail, first_ephemeral_boundary)``.
    """
    leading_system_end: int | None = None
    for idx, msg in enumerate(normalized):
        if isinstance(msg, dict) and msg.get("role") == "system":
            leading_system_end = idx
        else:
            break

    ephemeral = ephemeral_indices or set()
    split_in_lead = (
        {i for i in (split_system_indices or ()) if 0 <= i <= leading_system_end}
        if leading_system_end is not None
        else set()
    )
    static_in_lead = (
        {i for i in (static_system_indices or ()) if 0 <= i <= leading_system_end}
        if leading_system_end is not None
        else set()
    )
    ephem_in_lead = (
        {i for i in ephemeral if 0 <= i <= leading_system_end}
        if leading_system_end is not None
        else set()
    )
    has_explicit_sys_hints = bool(split_in_lead or static_in_lead or ephem_in_lead)

    system_parts: list[str] = []
    system_blocks: list[dict] = []
    system_has_blocks = False
    leading_sys_last_block: dict[int, int] = {}
    anthropic_messages: list[dict] = []
    anthropic_msg_ephemeral: list[bool] = []
    pending_tool_use_ids: set[str] = set()
    pending_source_tool_use_ids: dict[str, list[str]] = {}
    pending_fallback_tool_uses: list[tuple[str, str]] = []
    emitted_tool_use_ids: set[str] = set()
    fallback_tool_use_seq = 0

    for msg_idx, msg in enumerate(normalized):
        role = msg.get("role", "")
        content = msg.get("content", None)
        is_ephem = msg_idx in ephemeral
        if role == "system":
            if content is None:
                continue
            start_blk = len(system_blocks)
            if isinstance(content, str):
                if content.strip():
                    system_parts.append(content)
                    system_blocks.append({"type": "text", "text": content})
            else:
                converted = [
                    blk
                    for blk in _convert_openai_content_to_anthropic(content)
                    if isinstance(blk, dict) and blk.get("type") == "text" and blk.get("text")
                ]
                if converted:
                    system_has_blocks = True
                    system_blocks.extend(converted)
            end_blk = len(system_blocks)
            if (
                leading_system_end is not None
                and msg_idx <= leading_system_end
                and end_blk > start_blk
            ):
                leading_sys_last_block[msg_idx] = end_blk - 1
            continue
        if role == "tool":
            explicit_tool_use_id = msg.get("tool_call_id") or msg.get("id")
            if explicit_tool_use_id:
                source_tool_use_id = str(explicit_tool_use_id)
                effective_ids = pending_source_tool_use_ids.get(source_tool_use_id) or []
                tool_use_id = effective_ids.pop(0) if effective_ids else source_tool_use_id
                if not effective_ids:
                    pending_source_tool_use_ids.pop(source_tool_use_id, None)
            else:
                result_name = str(msg.get("name") or "")
                fallback_match = next(
                    (
                        item
                        for item in pending_fallback_tool_uses
                        if not result_name or item[1] == result_name
                    ),
                    None,
                )
                tool_use_id = (
                    fallback_match[0]
                    if fallback_match
                    else str(msg.get("name") or "tool_result")
                )
            if tool_use_id not in pending_tool_use_ids:
                anthropic_messages.append({
                    "role": "user",
                    "content": _convert_orphan_tool_result_to_user_blocks(msg),
                })
                anthropic_msg_ephemeral.append(is_ephem)
                continue
            pending_tool_use_ids.discard(tool_use_id)
            pending_fallback_tool_uses = [
                item for item in pending_fallback_tool_uses if item[0] != tool_use_id
            ]
            anthropic_messages.append({
                "role": "user",
                "content": [
                    _convert_openai_tool_result_to_anthropic(
                        msg,
                        tool_use_id=tool_use_id,
                    )
                ],
            })
            anthropic_msg_ephemeral.append(is_ephem)
            continue
        if role not in ("user", "assistant"):
            role = "user"
        blocks = _convert_openai_content_to_anthropic(content)
        if role == "assistant":
            seen_tool_use_ids: set[str] = set()
            deduped_blocks: list[dict] = []
            for block in blocks:
                if isinstance(block, dict) and block.get("type") == "tool_use":
                    source_tool_use_id = str(block.get("id") or "")
                    tool_use_id = source_tool_use_id
                    if not tool_use_id:
                        fallback_tool_use_seq += 1
                        tool_use_id = f"toolu_fallback_{fallback_tool_use_seq}"
                        block = {**block, "id": tool_use_id}
                        pending_fallback_tool_uses.append(
                            (tool_use_id, str(block.get("name") or ""))
                        )
                    if tool_use_id in emitted_tool_use_ids:
                        fallback_tool_use_seq += 1
                        tool_use_id = f"toolu_fallback_{fallback_tool_use_seq}"
                        block = {**block, "id": tool_use_id}
                    if source_tool_use_id:
                        pending_source_tool_use_ids.setdefault(
                            source_tool_use_id,
                            [],
                        ).append(tool_use_id)
                    emitted_tool_use_ids.add(tool_use_id)
                    seen_tool_use_ids.add(tool_use_id)
                deduped_blocks.append(block)
            blocks = deduped_blocks
            for tool_call in msg.get("tool_calls") or []:
                raw_tool_call_id = (
                    tool_call.get("id")
                    if isinstance(tool_call, dict)
                    else getattr(tool_call, "id", "")
                )
                fallback_id = None
                if not raw_tool_call_id:
                    fallback_tool_use_seq += 1
                    fallback_id = f"toolu_fallback_{fallback_tool_use_seq}"
                converted = _convert_openai_tool_call_to_anthropic(
                    tool_call,
                    fallback_id=fallback_id,
                )
                converted_id = str(converted.get("id") or "") if converted else ""
                if converted and converted_id:
                    source_tool_use_id = str(raw_tool_call_id or "")
                    if converted_id in emitted_tool_use_ids:
                        fallback_tool_use_seq += 1
                        converted_id = f"toolu_fallback_{fallback_tool_use_seq}"
                        converted = {**converted, "id": converted_id}
                    blocks.append(converted)
                    emitted_tool_use_ids.add(converted_id)
                    seen_tool_use_ids.add(converted_id)
                    if source_tool_use_id:
                        pending_source_tool_use_ids.setdefault(
                            source_tool_use_id,
                            [],
                        ).append(converted_id)
                    else:
                        pending_fallback_tool_uses.append(
                            (converted_id, str(converted.get("name") or ""))
                        )
            pending_tool_use_ids |= seen_tool_use_ids
        elif role == "user":
            _drop_unanswered_anthropic_tool_uses(anthropic_messages, pending_tool_use_ids)
            pending_tool_use_ids.clear()
            pending_source_tool_use_ids.clear()
            pending_fallback_tool_uses.clear()
        anthropic_messages.append({"role": role, "content": blocks or [{"type": "text", "text": "..."}]})
        anthropic_msg_ephemeral.append(is_ephem)

    _drop_unanswered_anthropic_tool_uses(anthropic_messages, pending_tool_use_ids)

    # Enforce strict user/assistant alternation while tracking the earliest
    # ephemeral message/block boundary across consecutive same-role merges.
    fixed: list[dict] = []
    tail_block_count = 0
    first_ephemeral_boundary: tuple[int, int] | None = None
    for msg, is_ephem in zip(anthropic_messages, anthropic_msg_ephemeral):
        blocks_count = len(msg["content"])
        if not fixed:
            if msg["role"] != "user":
                fixed.append({"role": "user", "content": [{"type": "text", "text": "..."}]})
            if is_ephem and first_ephemeral_boundary is None:
                first_ephemeral_boundary = (len(fixed), 0)
            fixed.append(msg)
            tail_block_count = blocks_count
            continue
        if msg["role"] == fixed[-1]["role"]:
            # Merge consecutive same-role turns into one content list.
            prev_len = len(fixed[-1]["content"])
            if is_ephem and first_ephemeral_boundary is None:
                first_ephemeral_boundary = (len(fixed) - 1, prev_len)
            fixed[-1]["content"] = list(fixed[-1]["content"]) + list(msg["content"])
            tail_block_count = blocks_count
        else:
            if is_ephem and first_ephemeral_boundary is None:
                first_ephemeral_boundary = (len(fixed), 0)
            fixed.append(msg)
            tail_block_count = blocks_count

    if not fixed:
        fixed.append({"role": "user", "content": [{"type": "text", "text": "..."}]})
        tail_block_count = 1

    system_bp_indices: list[int] | None = None
    mark_system_tail = True
    if has_explicit_sys_hints and leading_system_end is not None:
        bp_msg_indices = _select_static_system_breakpoints(
            leading_system_end,
            split_system_indices=split_in_lead,
            static_system_indices=static_in_lead,
            ephemeral_indices=ephem_in_lead,
        )
        system_bp_indices = [
            leading_sys_last_block[i]
            for i in bp_msg_indices
            if i in leading_sys_last_block
        ]
        mark_system_tail = False
        system: str | list[dict] = system_blocks
    else:
        system = system_blocks if system_has_blocks else "\n".join(system_parts).strip()

    return (
        system,
        fixed,
        tail_block_count,
        system_bp_indices,
        mark_system_tail,
        first_ephemeral_boundary,
    )


def _normalize_messages_to_anthropic_with_tail(messages: Any) -> tuple[str | list[dict], list[dict], int]:
    """Convert OpenAI-format messages to Anthropic ``(system, messages, tail_block_count)``.

    ``tail_block_count`` records how many content blocks in ``messages[-1]``
    came from the final pre-merge turn so ``skip_cache_write`` can still cache
    everything preceding a disposable same-role suffix.
    """
    normalized = _normalize_messages(messages)
    system, fixed, tail_block_count, _bp, _mark_tail, _ephem = (
        _convert_normalized_to_anthropic_with_hints(normalized)
    )
    return system, fixed, tail_block_count


def _normalize_messages_to_anthropic(messages: Any) -> tuple[str | list[dict], list[dict]]:
    """Convert OpenAI-format messages to Anthropic (system, messages).

    Anthropic requires:
      - ``system`` as a top-level string (not a message).
      - ``messages`` alternating user/assistant only.
    """
    system, fixed, _tail_blocks = _normalize_messages_to_anthropic_with_tail(messages)
    return system, fixed

_ANTHROPIC_BODY_OVERRIDE_KEYS = {
    "metadata",
    "stop_sequences",
    "system",
    "thinking",
    "top_k",
    "top_p",
    "service_tier",
}

_ANTHROPIC_REQUEST_OPTION_KEYS = {"timeout", "extra_headers", "extra_query"}

def _sanitize_anthropic_metadata(metadata: Any) -> dict[str, str] | None:
    if not isinstance(metadata, dict):
        return None
    user_id = metadata.get("user_id")
    if user_id is None or user_id == "":
        return None
    return {"user_id": str(user_id)}

def _apply_anthropic_body_fields(payload: dict[str, Any], fields: Any) -> None:
    if not isinstance(fields, dict):
        return
    for key, value in fields.items():
        if value is None:
            continue
        if key == "max_tokens":
            payload["max_tokens"] = _coerce_anthropic_max_tokens(
                value, default=int(payload.get("max_tokens") or 2048)
            )
        elif key == "max_completion_tokens":
            payload["max_tokens"] = _coerce_anthropic_max_tokens(
                value, default=int(payload.get("max_tokens") or 2048)
            )
        elif key == "metadata":
            metadata = _sanitize_anthropic_metadata(value)
            if metadata:
                payload["metadata"] = metadata
        elif key in _ANTHROPIC_BODY_OVERRIDE_KEYS:
            payload[key] = value

class ChatAnthropic:
    """Anthropic Messages API client with a ChatOpenAI-compatible surface.

    Used for Kimi Code (``https://api.kimi.com/coding``) and native Anthropic
    endpoints. Text chat, streaming, and OpenAI-style tool calling are adapted
    to the Anthropic Messages API schema.
    """

    def __init__(
        self,
        model: str = "",
        base_url: str | None = None,
        api_key: str | None = None,
        # Keyword-only from here: removing ``temperature`` (once the fourth
        # parameter) must not let an old positional call shift into ``streaming``.
        *,
        streaming: bool = False,
        max_retries: int = 2,
        extra_body: dict | None = None,
        max_completion_tokens: int | None = None,
        max_tokens: int | None = None,
        timeout: float | Any | None = None,
        request_timeout: float | Any | None = None,
        default_headers: dict | None = None,
        enable_cache_control: bool = False,
        cache_conversation: bool = True,
        tools: list[dict] | None = None,
        tool_choice: str | dict | None = None,
        keepalive_expiry: float | None = None,
        use_shared_http_pool: bool = True,
        api_protocol: str | None = None,
        normalize_sdk_base_url: bool = False,
        **_kwargs: Any,
    ):
        """``keepalive_expiry`` keeps idle connections open that many seconds
        (httpx closes them after 5 s by default), for a client kept and reused
        across calls that come further apart than that.

        ``api_protocol`` is the slot's request dialect
        (``config.providers.normalize_api_dialect``): Anthropic's own dialect
        and Kimi Code are told apart by it, not by the address.

        ``normalize_sdk_base_url`` applies the SDK's usual ``/v1`` and query
        handling to existing Messages configurations with no explicit dialect.
        """
        anthropic_cls, async_anthropic_cls = Anthropic, AsyncAnthropic
        if anthropic_cls is None or async_anthropic_cls is None:
            try:
                from anthropic import Anthropic as anthropic_cls, AsyncAnthropic as async_anthropic_cls
            except Exception as exc:
                raise RuntimeError("anthropic package is required for Anthropic-compatible providers") from exc
        from config.providers import API_PROTOCOL_ANTHROPIC, normalize_api_dialect

        self.model = model
        self.api_protocol = normalize_api_dialect(api_protocol)
        url_dialect = API_PROTOCOL_ANTHROPIC if normalize_sdk_base_url else self.api_protocol
        self.base_url = _normalize_anthropic_sdk_base_url(base_url, url_dialect)
        _base_url_query = _anthropic_sdk_base_url_query(base_url, url_dialect)
        self.extra_body = dict(extra_body) if extra_body else {}
        self._max_tokens = _coerce_anthropic_max_tokens(
            max_tokens if max_tokens is not None else max_completion_tokens
        )
        self.enable_cache_control = enable_cache_control
        self.cache_conversation = cache_conversation
        self._cache_control_rejected = False
        self._cache_scope_rejected = False
        self._cache_control_probed = False
        self.tools = list(tools) if tools else None
        self.tool_choice = tool_choice

        from utils.http.pool_utils import (
            build_async_proxy_mounts,
            build_split_http_timeout,
            install_stale_connection_retry,
            make_stateless_cookie_jar,
        )
        from .http_pool import (
            SHARED_LLM_HTTP_POOL_KEEPALIVE_SECONDS,
            acquire_shared_async_http_client,
            get_active_shared_http_pool_context,
        )

        _api_key = api_key or "sk-placeholder"
        effective_base_url = (
            self.base_url
            if self.base_url
            else os.environ.get("ANTHROPIC_BASE_URL", "https://api.anthropic.com")
        )
        _timeout = build_split_http_timeout(timeout)
        if _timeout is None:
            _timeout = build_split_http_timeout(request_timeout)
        client_kw: dict[str, Any] = dict(
            api_key=_api_key,
            base_url=effective_base_url,
            max_retries=max_retries,
        )
        if _timeout is not None:
            client_kw["timeout"] = _timeout
        if _base_url_query:
            client_kw["default_query"] = _base_url_query
        # Set the neko/<version> User-Agent to override the SDK's built-in UA (AsyncAnthropic/Python x.y.z),
        # preventing Cloudflare "Manage AI bots" rules from blocking custom API endpoints. Do not override a UA already
        # explicitly set in default_headers by the caller (for example, Kimi Code's claude-code/0.1.0).
        from utils.http_client import ensure_user_agent
        client_kw["default_headers"] = ensure_user_agent(default_headers)

        self._borrowed_async_http = False
        self._borrowed_http_release: Any = None
        self._closed = False
        borrowed = False
        release_borrowed: Any = None
        async_http = None
        sync_http = None
        sync_kw = dict(client_kw)
        async_kw = dict(client_kw)
        try:
            from anthropic import DefaultAsyncHttpxClient, DefaultHttpxClient
        except ImportError:
            pass
        else:
            if DefaultAsyncHttpxClient is not None and DefaultHttpxClient is not None:
                from .lifecycle import _get_default_ssl_context

                ssl_context = _get_default_ssl_context()
                http_kw: dict[str, Any] = {"verify": ssl_context}
                if keepalive_expiry is not None:
                    try:
                        from anthropic import DEFAULT_CONNECTION_LIMITS
                    except ImportError:
                        pass
                    else:
                        if DEFAULT_CONNECTION_LIMITS is not None:
                            import httpx2 as httpx

                            http_kw["limits"] = httpx.Limits(
                                max_connections=DEFAULT_CONNECTION_LIMITS.max_connections,
                                max_keepalive_connections=DEFAULT_CONNECTION_LIMITS.max_keepalive_connections,
                                keepalive_expiry=keepalive_expiry,
                            )

                pool_ctx = (
                    get_active_shared_http_pool_context()
                    if (keepalive_expiry is None and use_shared_http_pool)
                    else None
                )
                if pool_ctx is not None:
                    pool_loop, pool_epoch = pool_ctx

                    def _make_shared_async_http(proxy_mount_map: dict[str, str | None]):
                        shared_http_kw: dict[str, Any] = {
                            "verify": ssl_context,
                            "cookies": make_stateless_cookie_jar(),
                            "trust_env": False,
                        }
                        limits = None
                        try:
                            from anthropic import DEFAULT_CONNECTION_LIMITS
                        except ImportError:
                            pass
                        else:
                            if DEFAULT_CONNECTION_LIMITS is not None:
                                import httpx2 as httpx

                                limits = httpx.Limits(
                                    max_connections=DEFAULT_CONNECTION_LIMITS.max_connections,
                                    max_keepalive_connections=DEFAULT_CONNECTION_LIMITS.max_keepalive_connections,
                                    keepalive_expiry=SHARED_LLM_HTTP_POOL_KEEPALIVE_SECONDS,
                                )
                                shared_http_kw["limits"] = limits
                        shared_http_kw["mounts"] = build_async_proxy_mounts(
                            proxy_mount_map,
                            verify=ssl_context,
                            limits=limits,
                        )
                        return DefaultAsyncHttpxClient(**shared_http_kw)

                    async_http, release_borrowed = acquire_shared_async_http_client(
                        pool_loop,
                        family="anthropic",
                        base_url=effective_base_url,
                        api_key=_api_key,
                        default_headers=client_kw["default_headers"],
                        ssl_context=ssl_context,
                        make_client=_make_shared_async_http,
                        label="Anthropic HTTP",
                        expected_epoch=pool_epoch,
                        extra_credential=os.environ.get("ANTHROPIC_AUTH_TOKEN"),
                    )
                    if async_http is not None:
                        borrowed = True

                if async_http is None:
                    async_http = DefaultAsyncHttpxClient(**http_kw)
                    # Only opt pooled/warm clients (explicit keepalive_expiry) into
                    # stale-connection retry; one-shot cold clients keep pre-PR semantics.
                    if keepalive_expiry is not None:
                        async_http = install_stale_connection_retry(async_http, label="Anthropic HTTP")

                try:
                    sync_http = DefaultHttpxClient(**http_kw)
                    if keepalive_expiry is not None:
                        sync_http = install_stale_connection_retry(sync_http, label="Anthropic HTTP")
                except BaseException:
                    if release_borrowed is not None:
                        release_borrowed()
                    elif not borrowed and async_http is not None:
                        _close_async_openai_client_from_sync_best_effort(async_http)
                    raise

                sync_kw["http_client"] = sync_http
                async_kw["http_client"] = async_http

        created_client = None
        try:
            created_client = anthropic_cls(**sync_kw)
            created_aclient = async_anthropic_cls(**async_kw)
        except BaseException:
            if release_borrowed is not None:
                release_borrowed()
            elif not borrowed and async_http is not None:
                _close_async_openai_client_from_sync_best_effort(async_http)
            if created_client is not None:
                try:
                    created_client.close()
                except Exception:
                    # Best-effort cleanup when constructor fails midway.
                    pass
            elif sync_http is not None:
                try:
                    sync_http.close()
                except Exception:
                    # Best-effort cleanup when constructor fails midway.
                    pass
            raise

        self._borrowed_async_http = borrowed
        self._borrowed_http_release = release_borrowed
        self._client = created_client
        self._aclient = created_aclient
        self._client_finalizer = weakref.finalize(
            self,
            _close_chat_clients_best_effort,
            self._client,
            None if self._borrowed_async_http else self._aclient,
            self._borrowed_http_release,
        )

    @property
    def max_tokens(self) -> int:
        return self._max_tokens

    @max_tokens.setter
    def max_tokens(self, value: Any) -> None:
        self._max_tokens = _coerce_anthropic_max_tokens(value)

    @property
    def max_completion_tokens(self) -> int:
        return self._max_tokens

    @max_completion_tokens.setter
    def max_completion_tokens(self, value: Any) -> None:
        self._max_tokens = _coerce_anthropic_max_tokens(value)

    def _build_payload_with_cache_hints(
        self,
        messages: Any,
        *,
        include_default_extra_body: bool = True,
        extract_cache_hints: bool = False,
    ) -> tuple[dict, int, list[int] | None, bool, tuple[int, int] | None]:
        raw_messages = (
            messages if isinstance(messages, (list, tuple, str))
            else list(messages)
        )
        prefix_splits: dict[int, int] = {}
        static_system_indices: set[int] = set()
        ephemeral_indices: set[int] = set()
        if extract_cache_hints:
            prefix_splits, static_system_indices, ephemeral_indices = _extract_full_cache_hints(
                raw_messages
            )

        normalized = _normalize_messages(raw_messages)
        split_system_indices: set[int] = set()
        if prefix_splits:
            (
                normalized,
                split_system_indices,
                static_system_indices,
                ephemeral_indices,
            ) = _split_system_prefix_blocks_with_static(
                normalized, prefix_splits, ephemeral_indices, static_system_indices
            )

        # Substitute character placeholders and apply repeat-aware slop
        # reduction BEFORE consecutive-role Anthropic merging so each turn keeps
        # its true tool_calls classification (matching ChatOpenAI._params and
        # keeping earlier assistant prefix text stable across tool turns).
        active = _active_character.get()
        if active is not None and (active[0] or active[1]):
            normalized = _substitute_character_placeholders(normalized, active[0], active[1])

        slop_lang = _dialog_slop_lang.get()
        if slop_lang:
            try:
                from utils.slop_filter import apply_slop_reduction
                normalized = apply_slop_reduction(normalized, slop_lang)
            except Exception:
                # Prompt-only rewriting is best effort and must not break an LLM call.
                pass

        (
            system,
            anthropic_messages,
            tail_block_count,
            system_bp_indices,
            mark_system_tail,
            first_ephemeral_boundary,
        ) = _convert_normalized_to_anthropic_with_hints(
            normalized,
            split_system_indices=split_system_indices,
            static_system_indices=static_system_indices,
            ephemeral_indices=ephemeral_indices,
        )
        payload: dict[str, Any] = {
            "model": self.model,
            "messages": anthropic_messages,
        }
        if system:
            payload["system"] = system
        payload["max_tokens"] = int(self.max_tokens)
        if include_default_extra_body and self.extra_body:
            pre_extra_system = payload.get("system")
            _apply_anthropic_body_fields(payload, self.extra_body)
            if payload.get("system") is not pre_extra_system:
                system_bp_indices = None
                mark_system_tail = True
                if active is not None and (active[0] or active[1]) and payload.get("system"):
                    payload["system"] = _substitute_character_placeholders(
                        [{"role": "system", "content": payload["system"]}],
                        active[0],
                        active[1],
                    )[0]["content"]
        anthropic_tools = _convert_openai_tools_to_anthropic(self.tools)
        if anthropic_tools:
            payload["tools"] = anthropic_tools
            anthropic_tool_choice = _convert_openai_tool_choice_to_anthropic(self.tool_choice)
            if anthropic_tool_choice:
                payload["tool_choice"] = anthropic_tool_choice
        return (
            payload,
            tail_block_count,
            system_bp_indices,
            mark_system_tail,
            first_ephemeral_boundary,
        )

    def _build_payload_with_tail(
        self, messages: Any, *, include_default_extra_body: bool = True
    ) -> tuple[dict, int]:
        payload, tail_block_count, _bp, _mark_tail, _ephem = (
            self._build_payload_with_cache_hints(
                messages,
                include_default_extra_body=include_default_extra_body,
                extract_cache_hints=False,
            )
        )
        return payload, tail_block_count

    def _build_payload(self, messages: Any, *, include_default_extra_body: bool = True) -> dict:
        payload, _tail_block_count = self._build_payload_with_tail(
            messages, include_default_extra_body=include_default_extra_body
        )
        return payload

    def _apply_overrides(self, payload: dict[str, Any], overrides: dict[str, Any]) -> dict[str, Any]:
        overrides = dict(overrides)
        max_tokens = overrides.pop("max_tokens", None)
        if max_tokens is None:
            max_tokens = overrides.pop("max_completion_tokens", None)
        else:
            overrides.pop("max_completion_tokens", None)
        if max_tokens is not None:
            payload["max_tokens"] = _coerce_anthropic_max_tokens(
                max_tokens, default=int(payload.get("max_tokens") or self.max_tokens)
            )
        overrides.pop("stream", None)
        overrides.pop("skip_cache_write", None)
        overrides.pop("explicit_cache", None)
        overrides.pop("cache_conversation", None)
        overrides.pop("rolling_tail", None)
        # Focus-turn marker for the OpenAI-side chat_template protocol; the
        # thinking knob of this API already travels in the Focus extra_body.
        overrides.pop("thinking_on", None)
        extra_body = overrides.pop("extra_body", _SENTINEL)
        if extra_body:
            _apply_anthropic_body_fields(payload, extra_body)
        tools = overrides.pop("tools", _SENTINEL)
        if tools is not _SENTINEL:
            anthropic_tools = _convert_openai_tools_to_anthropic(tools)
            if anthropic_tools:
                payload["tools"] = anthropic_tools
            else:
                payload.pop("tools", None)
                payload.pop("tool_choice", None)
        tool_choice = overrides.pop("tool_choice", _SENTINEL)
        if tool_choice is not _SENTINEL:
            anthropic_tool_choice = _convert_openai_tool_choice_to_anthropic(tool_choice)
            if anthropic_tool_choice and payload.get("tools"):
                payload["tool_choice"] = anthropic_tool_choice
            else:
                payload.pop("tool_choice", None)
        for key, value in overrides.items():
            if key == "timeout":
                if value is None:
                    payload["timeout"] = None
                    continue
                from utils.http.pool_utils import build_split_http_timeout

                split_timeout = build_split_http_timeout(value)
                if split_timeout is not None:
                    payload["timeout"] = split_timeout
                continue
            if value is None:
                continue
            if key in _ANTHROPIC_REQUEST_OPTION_KEYS:
                payload[key] = value
            elif key in _ANTHROPIC_BODY_OVERRIDE_KEYS:
                _apply_anthropic_body_fields(payload, {key: value})
        return payload

    def _resolve_wanted_cache_flags(self, overrides: dict[str, Any]) -> tuple[bool, bool]:
        """Resolve caller-intended ``(enable_cache_control, cache_conversation)`` before downgrade state."""
        explicit_override = overrides.get("explicit_cache", _SENTINEL)
        conv_override = overrides.get("cache_conversation", _SENTINEL)
        instance_enable = bool(getattr(self, "enable_cache_control", False))
        instance_conv = bool(getattr(self, "cache_conversation", True))
        if explicit_override is _SENTINEL and conv_override is _SENTINEL:
            return instance_enable, bool(instance_conv and instance_enable)
        from config.providers import is_kimi_code_dialect

        if (
            is_kimi_code_dialect(getattr(self, "api_protocol", ""))
            and not instance_enable
        ):
            return False, False
        if explicit_override is not _SENTINEL and conv_override is _SENTINEL:
            eff_enable = bool(explicit_override)
            # Passing explicit_cache=True alone requests BP1-only, matching create_chat_llm.
            return eff_enable, False
        req_explicit = instance_enable if explicit_override is _SENTINEL else bool(explicit_override)
        req_conv = False if conv_override is _SENTINEL else bool(conv_override)
        eff_enable = bool(req_explicit or req_conv)
        return eff_enable, bool(req_conv and eff_enable)

    def _build_payload_for_call(self, messages: Any, overrides: dict[str, Any]) -> dict[str, Any]:
        include_default_extra_body = "extra_body" not in overrides
        skip_cache_write = bool(overrides.get("skip_cache_write", False))
        wanted_enable_cache, wanted_cache_conv = self._resolve_wanted_cache_flags(overrides)
        cache_rejected = bool(getattr(self, "_cache_control_rejected", False))
        effective_enable_cache = wanted_enable_cache and not cache_rejected
        effective_cache_conv = wanted_cache_conv and effective_enable_cache
        (
            payload,
            tail_block_count,
            system_bp_indices,
            mark_system_tail,
            first_ephemeral_boundary,
        ) = self._build_payload_with_cache_hints(
            messages,
            include_default_extra_body=include_default_extra_body,
            # Keep system block representation stable across cache-control 400
            # downgrade so preserved thinking-block replay keys remain identical
            # between the stripped retry and subsequent tool-result turns.
            extract_cache_hints=wanted_enable_cache,
        )
        orig_system = payload.get("system")
        payload = self._apply_overrides(payload, overrides)
        if payload.get("system") is not orig_system:
            system_bp_indices = None
            mark_system_tail = True
            active = _active_character.get()
            if active is not None and (active[0] or active[1]) and payload.get("system"):
                payload["system"] = _substitute_character_placeholders(
                    [{"role": "system", "content": payload["system"]}],
                    active[0],
                    active[1],
                )[0]["content"]
        payload_messages = payload.get("messages")
        ephem_msg_before = (
            payload_messages[first_ephemeral_boundary[0]]
            if (
                first_ephemeral_boundary is not None
                and first_ephemeral_boundary[1] > 0
                and isinstance(payload_messages, list)
                and 0 <= first_ephemeral_boundary[0] < len(payload_messages)
            )
            else None
        )
        tail_msg_before = (
            payload_messages[-1]
            if (
                skip_cache_write
                and tail_block_count > 0
                and isinstance(payload_messages, list)
                and payload_messages
            )
            else None
        )
        _apply_tool_turn_replay(payload)
        if (
            ephem_msg_before is not None
            and first_ephemeral_boundary is not None
            and isinstance(payload_messages, list)
            and payload_messages[first_ephemeral_boundary[0]] is not ephem_msg_before
        ):
            # Replay replaced this assistant message's block list; shift the
            # ephemeral boundary to the message start so BP2 never lands inside
            # replayed blocks.
            first_ephemeral_boundary = (first_ephemeral_boundary[0], 0)
        if (
            tail_msg_before is not None
            and isinstance(payload_messages, list)
            and payload_messages[-1] is not tail_msg_before
        ):
            tail_block_count = 0
        if effective_enable_cache:
            if getattr(self, "_cache_scope_rejected", False) and _has_anthropic_cache_scope(payload):
                payload = _strip_anthropic_cache_scope(payload)
            payload = _apply_anthropic_cache_control(
                payload,
                skip_cache_write=skip_cache_write,
                skip_tail_blocks=tail_block_count if skip_cache_write else 0,
                cache_conversation=effective_cache_conv,
                system_bp_indices=system_bp_indices,
                mark_system_tail=mark_system_tail,
                first_ephemeral_boundary=first_ephemeral_boundary,
            )
        elif _has_anthropic_cache_control(payload) or cache_rejected:
            payload = _strip_anthropic_cache_control(payload)

        if payload.get("system"):
            try:
                from utils import llm_prompt_leak_check

                llm_prompt_leak_check.check_messages_for_leaks(
                    [{"role": "system", "content": payload["system"]}],
                    context=f"ChatAnthropic._build_payload_for_call model={self.model}",
                )
            except AssertionError:
                raise
            except Exception:
                # Detector bugs must never break the LLM call itself.
                pass
        return payload

    def _can_retry_without_cache_control(
        self,
        payload: dict[str, Any],
        exc: BaseException,
        *,
        claim_probe: bool = True,
    ) -> bool:
        # Decide from the actual sent payload rather than the instance flag so
        # concurrent in-flight requests carrying cache_control all recover cleanly.
        if not _has_anthropic_cache_control(payload):
            return False
        if _is_cache_control_rejection(exc):
            return True
        if not self._eligible_for_generic_cache_probe(exc):
            return False
        if claim_probe:
            self._cache_control_probed = True
        return True

    def _eligible_for_generic_cache_probe(self, exc: BaseException) -> bool:
        # Third-party Anthropic-protocol gateways may reject cache_control with a
        # generic 400/422 body (e.g. "invalid request body") without naming the
        # field. Allow a single probe retry on non-official endpoints; if the
        # stripped retry succeeds, the caller marks _cache_control_rejected=True.
        status = getattr(exc, "status_code", None)
        if status not in (400, 422):
            return False
        if getattr(self, "_cache_control_probed", False):
            return False
        from config.providers import normalize_api_dialect

        parsed = _parse_base_url(getattr(self, "base_url", None))
        host = (parsed.hostname or "").lower() if parsed is not None else ""
        # The named Claude provider is Anthropic's own endpoint, which names the
        # field it rejects. A custom slot with the ``anthropic`` protocol may be
        # any gateway speaking that protocol, so it keeps the probe.
        if not host or normalize_api_dialect(getattr(self, "api_protocol", "")) == "claude":
            return False
        low = str(exc).lower()
        if any(
            marker in low
            for marker in (
                "context length",
                "too long",
                "maximum context",
                "token limit",
                "exceed",
                "input_schema",
                "api key",
                "unauthorized",
                "rate limit",
                "data_inspection_failed",
                "content_filter",
                "content management policy",
                "inappropriate content",
                "content filtering",
                "moderation",
            )
        ):
            return False
        return True

    def _plan_cache_fallback_retry(
        self,
        payload: dict[str, Any],
        exc: BaseException,
        *,
        claim_probe: bool = True,
    ) -> tuple[dict[str, Any], str, bool] | None:
        """Plan a cache downgrade retry and report whether it needs the one generic-400 probe."""
        if _has_anthropic_cache_scope(payload) and _is_cache_scope_rejection(exc):
            return _strip_anthropic_cache_scope(payload), "scope", False
        if not _has_anthropic_cache_control(payload):
            return None
        if _is_cache_control_rejection(exc):
            return _strip_anthropic_cache_control(payload), "all", False
        if self._eligible_for_generic_cache_probe(exc):
            if claim_probe:
                self._cache_control_probed = True
            return _strip_anthropic_cache_control(payload), "all", True
        return None

    def _cache_fallback_retry(self, payload: dict[str, Any], exc: BaseException) -> tuple[dict[str, Any], str] | None:
        """Downgrade ``cache_control.scope`` first on scope-only 400s, else strip all markers."""
        planned = self._plan_cache_fallback_retry(payload, exc, claim_probe=True)
        if planned is None:
            return None
        return planned[0], planned[1]

    def _record_cache_downgrade(self, mode: str) -> None:
        if mode == "scope":
            self._cache_scope_rejected = True
        elif mode == "all":
            self._cache_control_rejected = True

    def _ensure_not_closed(self) -> None:
        if getattr(self, "_closed", False):
            raise RuntimeError("Cannot send a request, as the client has been closed.")

    async def _acreate_with_cache_fallback(self, payload: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        downgrade_mode: str | None = None
        for _attempt in range(3):
            try:
                resp = await self._aclient.messages.create(**payload)
                if downgrade_mode is not None:
                    self._record_cache_downgrade(downgrade_mode)
                return resp, payload
            except Exception as exc:
                fallback = self._cache_fallback_retry(payload, exc)
                if fallback is None:
                    raise
                payload, downgrade_mode = fallback
        raise RuntimeError("unreachable cache fallback retry state")

    def _create_with_cache_fallback(self, payload: dict[str, Any]) -> tuple[Any, dict[str, Any]]:
        downgrade_mode: str | None = None
        for _attempt in range(3):
            try:
                resp = self._client.messages.create(**payload)
                if downgrade_mode is not None:
                    self._record_cache_downgrade(downgrade_mode)
                return resp, payload
            except Exception as exc:
                fallback = self._cache_fallback_retry(payload, exc)
                if fallback is None:
                    raise
                payload, downgrade_mode = fallback
        raise RuntimeError("unreachable cache fallback retry state")

    async def ainvoke(self, messages: Any, **overrides: Any) -> LLMResponse:
        self._ensure_not_closed()
        payload = self._build_payload_for_call(messages, overrides)
        resp, payload = await self._acreate_with_cache_fallback(payload)
        text_parts = []
        for block in resp.content:
            if getattr(block, "type", None) == "text":
                text_parts.append(getattr(block, "text", ""))
        content = strip_thinking_segments("".join(text_parts))
        usage = getattr(resp, "usage", None)
        usage_dict = _anthropic_usage_to_dict(usage)
        _record_anthropic_token_usage(self.model, usage_dict)
        # Preserve only the signal if a gateway omits the finish reason.
        has_tools = any(getattr(block, "type", None) == "tool_use" for block in resp.content)
        return LLMResponse(
            content=content,
            response_metadata={
                **({"has_tool_calls": True} if has_tools else {}),
                "token_usage": usage_dict,
                "finish_reason": _anthropic_stop_reason_to_finish_reason(
                    getattr(resp, "stop_reason", None)
                ),
            },
        )

    def invoke(self, messages: Any, **overrides: Any) -> LLMResponse:
        payload = self._build_payload_for_call(messages, overrides)
        resp, payload = self._create_with_cache_fallback(payload)
        text_parts = []
        for block in resp.content:
            if getattr(block, "type", None) == "text":
                text_parts.append(getattr(block, "text", ""))
        content = strip_thinking_segments("".join(text_parts))
        usage = getattr(resp, "usage", None)
        usage_dict = _anthropic_usage_to_dict(usage)
        _record_anthropic_token_usage(self.model, usage_dict)
        # Preserve only the signal if a gateway omits the finish reason.
        has_tools = any(getattr(block, "type", None) == "tool_use" for block in resp.content)
        return LLMResponse(
            content=content,
            response_metadata={
                **({"has_tool_calls": True} if has_tools else {}),
                "token_usage": usage_dict,
                "finish_reason": _anthropic_stop_reason_to_finish_reason(
                    getattr(resp, "stop_reason", None)
                ),
            },
        )

    async def astream(
        self,
        messages: Any,
        *,
        before_cache_retry: Callable[[], Awaitable[bool]] | None = None,
        **overrides: Any,
    ) -> AsyncIterator[LLMStreamChunk]:
        """``before_cache_retry`` may veto the cache-downgrade resend of the
        already built payload (see ``ChatOpenAI.astream``); the error stands."""
        self._ensure_not_closed()
        payload = self._build_payload_for_call(messages, overrides)
        replay_context_key = _replay_context_key(payload, payload.get("messages"))
        usage_dict: dict[str, Any] = {}
        # Accumulate the complete content for this turn by index; when it contains thinking + tool_use, save it at message_delta
        # (after all content blocks have ended) for replay, so consumers that stop at the end signal do not lose it.
        replay_blocks: dict[int, dict] = {}
        replay_json: dict[int, str] = {}
        replay_ok = True
        yielded_any = False
        downgrade_mode: str | None = None
        try:
            for _attempt in range(3):
                # Map Anthropic content-block indices (which span thinking/text/tool_use)
                # to contiguous 0-based tool_call_deltas indices while keeping replay_* on
                # raw content-block indices.
                tool_block_indices: dict[int, int] = {}
                emitted_finish_reason = False
                stream = self._aclient.messages.stream(**payload)
                try:
                    async with stream as response_stream:
                        async for event in response_stream:
                            event_type = getattr(event, "type", "")
                            if event_type == "message_start":
                                message = getattr(event, "message", None)
                                _merge_anthropic_usage(usage_dict, getattr(message, "usage", None))
                            elif event_type == "content_block_start":
                                block = getattr(event, "content_block", None)
                                if block is not None:
                                    replay_block = _replay_block_from_sdk(block)
                                    if replay_block is None:
                                        replay_ok = False
                                    else:
                                        replay_blocks[int(getattr(event, "index", 0) or 0)] = replay_block
                                if block and getattr(block, "type", "") == "tool_use":
                                    block_index = int(getattr(event, "index", 0) or 0)
                                    tool_index = tool_block_indices.setdefault(block_index, len(tool_block_indices))
                                    raw_input = getattr(block, "input", None)
                                    arguments = ""
                                    if raw_input:
                                        arguments = _json.dumps(raw_input, ensure_ascii=False)
                                    yielded_any = True
                                    yield LLMStreamChunk(
                                        content="",
                                        tool_call_deltas=[{
                                            "index": tool_index,
                                            "id": getattr(block, "id", "") or "",
                                            "type": "function",
                                            "function": {
                                                "name": getattr(block, "name", "") or "",
                                                "arguments": arguments,
                                            },
                                        }],
                                    )
                            elif event_type == "ping":
                                # Surface provider keepalive pings so downstream stream
                                # idle watchdogs refresh their activity timer.
                                yield LLMStreamChunk(content="")
                            elif event_type == "content_block_delta":
                                delta = getattr(event, "delta", None)
                                delta_type = getattr(delta, "type", "") if delta else ""
                                replay_block = replay_blocks.get(int(getattr(event, "index", 0) or 0))
                                if replay_block is not None:
                                    if delta_type == "text_delta":
                                        replay_block["text"] += getattr(delta, "text", "") or ""
                                    elif delta_type == "thinking_delta":
                                        replay_block["thinking"] += getattr(delta, "thinking", "") or ""
                                    elif delta_type == "signature_delta":
                                        replay_block["signature"] = getattr(delta, "signature", "") or ""
                                if delta and delta_type in ("thinking_delta", "signature_delta"):
                                    # Emit an activity-only chunk so long extended-thinking
                                    # streams refresh the downstream idle watchdog.
                                    yielded_any = True
                                    yield LLMStreamChunk(content="")
                                elif delta and delta_type == "text_delta":
                                    text = getattr(delta, "text", "") or ""
                                    if text:
                                        yielded_any = True
                                        yield LLMStreamChunk(content=text)
                                elif delta and delta_type == "input_json_delta":
                                    partial_json = getattr(delta, "partial_json", "") or ""
                                    block_index = int(getattr(event, "index", 0) or 0)
                                    replay_json[block_index] = replay_json.get(block_index, "") + partial_json
                                    if partial_json:
                                        tool_index = tool_block_indices.setdefault(block_index, len(tool_block_indices))
                                        yielded_any = True
                                        yield LLMStreamChunk(
                                            content="",
                                            tool_call_deltas=[{
                                                "index": tool_index,
                                                "id": "",
                                                "type": "function",
                                                "function": {"name": "", "arguments": partial_json},
                                            }],
                                        )
                            elif event_type == "message_delta":
                                finish_reason = None
                                delta = getattr(event, "delta", None)
                                if delta:
                                    finish_reason = getattr(delta, "stop_reason", None)
                                _merge_anthropic_usage(usage_dict, getattr(delta, "usage", None))
                                _merge_anthropic_usage(usage_dict, getattr(event, "usage", None))
                                if replay_ok and replay_blocks and finish_reason == "tool_use":
                                    _remember_streamed_tool_turn(replay_blocks, replay_json, replay_context_key)
                                    replay_blocks = {}
                                if finish_reason:
                                    emitted_finish_reason = True
                                    mapped_reason = _anthropic_stop_reason_to_finish_reason(finish_reason)
                                    yielded_any = True
                                    yield LLMStreamChunk(content="", finish_reason=mapped_reason)
                            elif event_type == "message_stop":
                                message = getattr(event, "message", None)
                                _merge_anthropic_usage(usage_dict, getattr(message, "usage", None))
                                stop_reason = getattr(message, "stop_reason", None)
                                if stop_reason and not emitted_finish_reason:
                                    emitted_finish_reason = True
                                    yielded_any = True
                                    yield LLMStreamChunk(
                                        content="",
                                        finish_reason=_anthropic_stop_reason_to_finish_reason(stop_reason),
                                    )
                    if downgrade_mode is not None:
                        self._record_cache_downgrade(downgrade_mode)
                    break
                except Exception as exc:
                    planned = (
                        self._plan_cache_fallback_retry(
                            payload, exc, claim_probe=(before_cache_retry is None),
                        )
                        if not yielded_any else None
                    )
                    fallback = None
                    if planned is not None:
                        next_payload, next_mode, needs_probe = planned
                        if before_cache_retry is None:
                            fallback = (next_payload, next_mode)
                        elif await before_cache_retry():
                            # Claim the single generic-400 probe only after the
                            # await succeeds, with no await between check and
                            # claim, so cancellations/vetoes never touch it and
                            # an overlapping request cannot see a tentative claim.
                            if needs_probe:
                                if (
                                    getattr(self, "_cache_control_rejected", False)
                                    or not getattr(self, "_cache_control_probed", False)
                                ):
                                    self._cache_control_probed = True
                                    fallback = (next_payload, next_mode)
                            else:
                                fallback = (next_payload, next_mode)
                    if fallback is not None:
                        payload, downgrade_mode = fallback
                        usage_dict.clear()
                        replay_blocks.clear()
                        replay_json.clear()
                        replay_ok = True
                        continue
                    raise
        finally:
            if usage_dict:
                _record_anthropic_token_usage(self.model, usage_dict)
        if usage_dict:
            shared_usage = _anthropic_usage_with_openai_aliases(usage_dict)
            yield LLMStreamChunk(
                content="",
                usage_metadata=shared_usage,
                response_metadata={"token_usage": shared_usage},
            )

    async def ainvoke_raw(self, messages: Any, **overrides: Any):
        """Return the raw Anthropic Message object."""
        self._ensure_not_closed()
        payload = self._build_payload_for_call(messages, overrides)
        resp, payload = await self._acreate_with_cache_fallback(payload)
        _record_anthropic_token_usage(self.model, _anthropic_usage_to_dict(getattr(resp, "usage", None)))
        _remember_tool_turn_from_response(resp, _replay_context_key(payload, payload.get("messages")))
        return resp

    def invoke_raw(self, messages: Any, **overrides: Any):
        """Return the raw Anthropic Message object (sync)."""
        payload = self._build_payload_for_call(messages, overrides)
        resp, payload = self._create_with_cache_fallback(payload)
        _record_anthropic_token_usage(self.model, _anthropic_usage_to_dict(getattr(resp, "usage", None)))
        _remember_tool_turn_from_response(resp, _replay_context_key(payload, payload.get("messages")))
        return resp

    async def alist_models(self, *, limit: int) -> list[dict[str, str]]:
        """List the endpoint's models via ``GET /v1/models``, at most ``limit`` entries.

        Each entry carries ``id`` and, when the endpoint reports one, ``name``.
        """
        self._ensure_not_closed()
        models: list[dict[str, str]] = []
        # Anthropic limits each page to 1000; the SDK's async for paginates automatically, and limit only controls page size.
        async for item in self._aclient.models.list(limit=max(1, min(limit, 1000))):
            models.append({
                "id": str(getattr(item, "id", "") or ""),
                "name": str(getattr(item, "display_name", "") or ""),
            })
            if len(models) >= limit:
                break
        return models

    @property
    def is_closed(self) -> bool:
        """Whether the underlying async SDK client has been closed."""
        if getattr(self, "_closed", False):
            return True
        checker = getattr(self._aclient, "is_closed", None)
        if callable(checker):
            return bool(checker())
        return bool(checker) if isinstance(checker, bool) else False

    async def aclose(self) -> None:
        import asyncio

        self._closed = True
        if getattr(self, "_borrowed_async_http", False):
            release = getattr(self, "_borrowed_http_release", None)
            self._borrowed_http_release = None
            close_task = None
            try:
                self._client.close()
            finally:
                if release is not None:
                    close_task = release(defer_close=True)
            self._client_finalizer.detach()
            if close_task is not None:
                await asyncio.shield(close_task)
        else:
            try:
                await self._aclient.close()
            finally:
                self._client.close()
            self._client_finalizer.detach()

    def close(self) -> None:
        self._closed = True
        self._client.close()
        release = getattr(self, "_borrowed_http_release", None)
        self._borrowed_http_release = None
        if getattr(self, "_borrowed_async_http", False):
            if release is not None:
                release()
        else:
            _close_async_openai_client_from_sync_best_effort(self._aclient)
        self._client_finalizer.detach()

    async def __aenter__(self):
        return self

    async def __aexit__(self, exc_type, exc, tb):
        await self.aclose()

_SENTINEL = object()
