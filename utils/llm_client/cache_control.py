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
"""Message-level cache-control injection helpers."""

from __future__ import annotations
import re
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    pass

from .messages import _TYPE_TO_ROLE, message_metadata

_CACHE_CONTROL_EPHEMERAL = {"type": "ephemeral"}
_DEFAULT_EPHEMERAL_TTL_SECONDS = 300
_TTL_DURATION_RE = re.compile(r"^\s*(\d+)\s*([smhd])\s*$", re.IGNORECASE)
_SCHEMA_CACHE_CONTROL_RE = re.compile(
    r"(?:input_schema|parameters)[^\n]{0,160}cache[_-]control",
    re.IGNORECASE,
)

_TEXT_PART_TYPES = ("text", "input_text", "output_text")
_ANTHROPIC_CACHEABLE_BLOCK_TYPES = frozenset({"text", "tool_result", "tool_use", "image", "document"})
_ANTHROPIC_MAX_CACHE_BREAKPOINTS = 4


CACHE_STATIC_PREFIX_LEN_KEY = "cache_static_prefix_len"
CACHE_STATIC_SYSTEM_KEY = "cache_static_system"
CACHE_EPHEMERAL_KEY = "cache_ephemeral"
_MAX_STATIC_SYSTEM_BREAKPOINTS = 2


class StaticPrefixText(str):
    """A prompt string that knows where its cacheable head ends.

    For a system prompt assembled by one party and turned into a message by
    another: the assembler says where the part that stays the same from one
    session to the next ends (``static_prefix_len``, a character offset), and
    whoever builds the message passes that on as ``CACHE_STATIC_PREFIX_LEN_KEY``
    instead of guessing it from the text. Otherwise an ordinary ``str``: any
    operation that makes a new string returns a plain ``str`` without the
    offset, so it only survives being passed along unchanged.
    ``static_prefix_len`` is None when no offset inside the text was given.
    """

    static_prefix_len: int | None

    def __new__(cls, text: str, static_prefix_len: int | None = None) -> "StaticPrefixText":
        obj = super().__new__(cls, text)
        valid = (
            isinstance(static_prefix_len, int)
            and not isinstance(static_prefix_len, bool)
            and 0 < static_prefix_len < len(obj)
        )
        obj.static_prefix_len = static_prefix_len if valid else None
        return obj


def _message_role(msg: Any) -> str:
    if isinstance(msg, dict):
        if "role" in msg:
            return str(msg.get("role") or "")
        if "type" in msg and "data" in msg:
            t = str(msg.get("type") or "")
            return _TYPE_TO_ROLE.get(t, t)
        return ""
    role = getattr(msg, "role", None)
    if role is not None:
        return str(role)
    t = getattr(msg, "type", None)
    if t is not None:
        return _TYPE_TO_ROLE.get(str(t), str(t))
    return ""


def _extract_full_cache_hints(messages: Any) -> tuple[dict[int, int], set[int], set[int]]:
    """Extract prefix-split offsets, static-system markers, and ephemeral indices.

    Returns ``(prefix_splits, static_system_indices, ephemeral_indices)`` before
    ``_normalize_messages`` strips internal ``metadata`` fields. ``prefix_splits``
    and ``static_system_indices`` only record entries inside the leading
    contiguous ``system`` run; ``ephemeral_indices`` records messages marked
    ``cache_ephemeral`` or ``turn_context == "ephemeral"``.
    """
    if isinstance(messages, str):
        return {}, set(), set()
    prefix_splits: dict[int, int] = {}
    static_system_indices: set[int] = set()
    ephemeral_indices: set[int] = set()
    in_leading_system = True
    try:
        iterator = enumerate(messages)
    except TypeError:
        return {}, set(), set()
    for i, msg in iterator:
        role = _message_role(msg)
        if role != "system":
            in_leading_system = False
        meta = message_metadata(msg)
        if not meta:
            continue
        if in_leading_system:
            if CACHE_STATIC_PREFIX_LEN_KEY in meta:
                val = meta.get(CACHE_STATIC_PREFIX_LEN_KEY)
                if isinstance(val, int) and not isinstance(val, bool) and val > 0:
                    prefix_splits[i] = val
            if bool(meta.get(CACHE_STATIC_SYSTEM_KEY)):
                static_system_indices.add(i)
        if meta.get(CACHE_EPHEMERAL_KEY) or meta.get("turn_context") == "ephemeral":
            ephemeral_indices.add(i)
    return prefix_splits, static_system_indices, ephemeral_indices


def _extract_cache_hints(messages: Any) -> tuple[dict[int, int], set[int]]:
    """Extract prefix-split offsets and ephemeral indices from message metadata.

    Returns ``(prefix_splits, ephemeral_indices)`` before ``_normalize_messages``
    strips internal ``metadata`` fields. ``prefix_splits`` only records entries
    inside the leading contiguous ``system`` run; ``ephemeral_indices`` records
    messages marked ``cache_ephemeral`` or ``turn_context == "ephemeral"``.
    """
    prefix_splits, _static_system_indices, ephemeral_indices = _extract_full_cache_hints(messages)
    return prefix_splits, ephemeral_indices


def _split_system_prefix_blocks_with_static(
    messages: list,
    prefix_splits: dict[int, int],
    ephemeral_indices: set[int] | None = None,
    static_system_indices: set[int] | None = None,
) -> tuple[list, set[int], set[int], set[int]]:
    """Split marked leading system strings into consecutive static/dynamic messages.

    DashScope applies ``cache_control`` at message boundaries rather than between
    intra-message content parts, so splitting a marked ``system`` message into
    ``[static_system, dynamic_system]`` allows BP1 to isolate the stable prefix.

    Returns ``(messages_or_copy, split_static_indices, remapped_static_system_indices,
    remapped_ephemeral_indices)``. Leaves the input untouched when no valid split applies.
    """
    orig_ephemeral = set(ephemeral_indices or ())
    orig_static = set(static_system_indices or ())
    if not messages or not prefix_splits:
        return messages, set(), orig_static, orig_ephemeral
    out: list = []
    split_static_indices: set[int] = set()
    new_static: set[int] = set()
    new_ephemeral: set[int] = set()
    for idx, msg in enumerate(messages):
        split_pos = prefix_splits.get(idx)
        content = msg.get("content") if isinstance(msg, dict) else None
        if (
            split_pos is not None
            and isinstance(msg, dict)
            and msg.get("role") == "system"
            and isinstance(content, str)
            and 0 < split_pos < len(content)
        ):
            static_text = content[:split_pos]
            dynamic_text = content[split_pos:]
            if static_text and dynamic_text:
                static_idx = len(out)
                out.append({**msg, "content": static_text})
                out.append({**msg, "content": dynamic_text})
                split_static_indices.add(static_idx)
                if idx in orig_static:
                    new_static.add(static_idx)
                if idx in orig_ephemeral:
                    # An ephemeral-marked message must not allow either split half to be cached.
                    new_ephemeral.add(static_idx)
                    new_ephemeral.add(static_idx + 1)
                continue
        out_idx = len(out)
        out.append(msg)
        if idx in orig_static:
            new_static.add(out_idx)
        if idx in orig_ephemeral:
            new_ephemeral.add(out_idx)
    if not split_static_indices:
        return messages, set(), orig_static, orig_ephemeral
    return out, split_static_indices, new_static, new_ephemeral


def _split_system_prefix_blocks(
    messages: list,
    prefix_splits: dict[int, int],
    ephemeral_indices: set[int] | None = None,
) -> tuple[list, set[int], set[int]]:
    """Split marked leading system strings into two consecutive ``system`` messages.

    Returns ``(messages_or_copy, split_static_indices, remapped_ephemeral_indices)``.
    Leaves the input untouched when no valid split applies.
    """
    out, split_static_indices, _new_static, new_ephemeral = _split_system_prefix_blocks_with_static(
        messages,
        prefix_splits,
        ephemeral_indices=ephemeral_indices,
    )
    return out, split_static_indices, new_ephemeral


def _has_cache_control_at_target(message: dict) -> bool:
    """Return True when the message's last text part already carries a cache marker."""
    content = message.get("content")
    if not isinstance(content, list):
        return False
    idx = next(
        (
            i
            for i in range(len(content) - 1, -1, -1)
            if isinstance(content[i], dict)
            and content[i].get("type") in _TEXT_PART_TYPES
            and bool(content[i].get("text"))
        ),
        None,
    )
    if idx is None:
        return False
    return "cache_control" in content[idx]


def _attach_cache_control(message: dict) -> dict | None:
    """Return a NEW message dict with ``cache_control: {"type": "ephemeral"}``
    attached to its last non-empty text content block, or ``None`` if there's
    nothing markable.

    Anthropic (and Anthropic-compat / DashScope gateways speaking OpenAI wire
    format) carry the cache breakpoint on a content *block*, not on the message
    itself. A plain-string ``content`` is promoted to a single text part so the
    marker has somewhere to live; an existing parts list gets the marker on its
    last non-empty text part. Defensive copy throughout — never mutates the
    input.

    Caveat for whoever flips a provider on: this promotes a string ``system``
    message into a content-parts array. Native Anthropic and most compat
    gateways accept that, but a few stricter OpenAI-compatible endpoints only
    allow array content on the ``user`` role — verify the target gateway, and
    if needed steer the breakpoint to the last user message for that provider.
    """
    content = message.get("content")
    if isinstance(content, str):
        if not content:
            return None
        part = {"type": "text", "text": content, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
        return {**message, "content": [part]}
    if isinstance(content, list):
        idx = next(
            (
                i
                for i in range(len(content) - 1, -1, -1)
                if isinstance(content[i], dict)
                and content[i].get("type") in _TEXT_PART_TYPES
                and bool(content[i].get("text"))
            ),
            None,
        )
        if idx is None:
            return None
        # Idempotent: if the breakpoint part already carries a marker, leave it
        # (and any richer TTL it may hold) untouched rather than clobbering it.
        if "cache_control" in content[idx]:
            return None
        new_parts = list(content)
        new_parts[idx] = {**new_parts[idx], "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
        return {**message, "content": new_parts}
    return None


def _message_has_any_cache_control(message: Any) -> bool:
    """Return True when any content block in ``message`` already carries ``cache_control``."""
    if not isinstance(message, dict):
        return False
    content = message.get("content")
    if not isinstance(content, list):
        return False
    return any(isinstance(part, dict) and "cache_control" in part for part in content)


def _has_openai_cache_control(messages: Any) -> bool:
    """Return whether an OpenAI-format messages list currently carries any ``cache_control``."""
    if not isinstance(messages, list):
        return False
    return any(_message_has_any_cache_control(msg) for msg in messages)


def _strip_openai_cache_control(messages: list) -> list:
    """Return a copy of OpenAI-format ``messages`` with all ``cache_control`` keys removed.

    When removing ``cache_control`` leaves a single-element plain text block that
    was promoted solely to host ``cache_control``, collapses it back to a plain
    string so endpoints that reject array content on ``system`` recover cleanly.
    """
    if not isinstance(messages, list):
        return messages
    out: list = []
    for msg in messages:
        if not isinstance(msg, dict):
            out.append(msg)
            continue
        content = msg.get("content")
        if not isinstance(content, list):
            out.append(msg)
            continue
        if (
            len(content) == 1
            and isinstance(content[0], dict)
            and set(content[0].keys()) == {"type", "text", "cache_control"}
            and content[0].get("type") == "text"
            and isinstance(content[0].get("text"), str)
        ):
            out.append({**msg, "content": content[0]["text"]})
            continue
        changed = False
        cleaned_parts: list = []
        for part in content:
            if isinstance(part, dict) and "cache_control" in part:
                cleaned_parts.append({k: v for k, v in part.items() if k != "cache_control"})
                changed = True
            else:
                cleaned_parts.append(part)
        out.append({**msg, "content": cleaned_parts} if changed else msg)
    return out


def _select_static_system_breakpoints(
    system_end: int,
    *,
    split_system_indices: set[int] | None = None,
    static_system_indices: set[int] | None = None,
    ephemeral_indices: set[int] | None = None,
) -> list[int]:
    """Select up to ``_MAX_STATIC_SYSTEM_BREAKPOINTS`` leading system breakpoint indices.

    When explicit static boundaries are given via ``split_system_indices`` or
    ``static_system_indices``, walks strictly from index 0 and stops at the
    first unmarked, ephemeral, or dynamic-after-split message so dynamic system
    text never enters a cached prefix. Callers using explicit static boundaries
    must place static messages starting at index 0 (supporting 2-tier
    ``[static, dynamic]`` and 3-tier ``[tier0_global, tier1_char, dynamic]``
    prefixes).
    """
    ephemeral = ephemeral_indices or set()
    split_sys = {i for i in (split_system_indices or ()) if 0 <= i <= system_end}
    static_sys = {i for i in (static_system_indices or ()) if 0 <= i <= system_end}
    explicit_static = split_sys | static_sys
    if explicit_static:
        dynamic_after_split = {i + 1 for i in split_sys if i + 1 <= system_end}
        targets: list[int] = []
        for i in range(system_end + 1):
            if i in ephemeral or i in dynamic_after_split or i not in explicit_static:
                break
            targets.append(i)
            if i in split_sys:
                break
        if len(targets) > _MAX_STATIC_SYSTEM_BREAKPOINTS:
            return [targets[0], targets[-1]]
        return targets

    sys_ephemeral = [i for i in ephemeral if 0 <= i <= system_end]
    bp1_limit = min(sys_ephemeral) - 1 if sys_ephemeral else system_end
    return [bp1_limit] if bp1_limit >= 0 else []


def _inject_cache_control(
    messages: list,
    *,
    cache_conversation: bool = False,
    rolling_tail: bool = False,
    skip_cache_write: bool = False,
    system_only: bool = False,
    split_system_indices: set[int] | None = None,
    static_system_indices: set[int] | None = None,
    ephemeral_indices: set[int] | None = None,
) -> list:
    """Return a NEW messages list with body-level ``cache_control`` breakpoints.

    Breakpoint 1 anchors on the most stable prefix — either the contiguous
    explicit static ``system`` message(s) recorded in ``split_system_indices`` /
    ``static_system_indices`` (up to two tiers for global + character static
    prefixes, leaving trailing dynamic ``system`` messages unmarked) or the END
    of the leading non-ephemeral contiguous run of ``system`` messages (unless
    a leading system message already carries a caller-provided marker). When
    ``cache_conversation`` is True, breakpoint 2 marks the newest non-ephemeral
    ``user`` message after the leading system prefix (never promoting ``tool``
    or ``assistant`` messages); when ``rolling_tail`` is True (and
    ``cache_conversation`` is False), breakpoint 2 marks the newest
    non-ephemeral non-system message. When ``skip_cache_write`` is True, the
    disposable trailing message is skipped for breakpoint 2 so one-shot
    requests read the warm prefix without writing a throwaway entry.

    Used only when ``ChatOpenAI.enable_cache_control`` is True. Defensive copy
    — never mutates inputs, idempotent on already-marked messages, and returns
    ``messages`` itself when no modifications are needed.
    """
    if not messages:
        return messages
    system_end: int | None = None
    for i, m in enumerate(messages):
        if isinstance(m, dict) and m.get("role") == "system":
            system_end = i
        else:
            break

    ephemeral = ephemeral_indices or set()
    split_sys = split_system_indices or set()
    static_sys = static_system_indices or set()
    conv_end = len(messages) - 1 if skip_cache_write else len(messages)
    out: list | None = None

    if system_end is not None:
        explicit_in_run = any(0 <= i <= system_end for i in (split_sys | static_sys))
        has_preexisting_sys_marker = any(
            _message_has_any_cache_control(messages[i]) for i in range(system_end + 1)
        )
        if explicit_in_run or not has_preexisting_sys_marker:
            bp1_targets = _select_static_system_breakpoints(
                system_end,
                split_system_indices=split_sys,
                static_system_indices=static_sys,
                ephemeral_indices=ephemeral,
            )
            for bp1_idx in bp1_targets:
                chosen = messages[bp1_idx]
                if isinstance(chosen, dict):
                    marked = _attach_cache_control(chosen)
                    if marked is not None:
                        if out is None:
                            out = list(messages)
                        out[bp1_idx] = marked
        conv_ephemeral = [i for i in ephemeral if system_end < i < conv_end]
        bp2_end = min(conv_ephemeral) if conv_ephemeral else conv_end
        if cache_conversation:
            user_indices = [
                i
                for i in range(system_end + 1, bp2_end)
                if i not in ephemeral
                and isinstance(messages[i], dict)
                and messages[i].get("role") == "user"
            ]
            for idx in reversed(user_indices):
                msg = messages[idx]
                if _has_cache_control_at_target(msg):
                    break
                marked = _attach_cache_control(msg)
                if marked is not None:
                    if out is None:
                        out = list(messages)
                    out[idx] = marked
                    break
        elif rolling_tail:
            non_system = [
                i
                for i in range(system_end + 1, bp2_end)
                if i not in ephemeral
                and isinstance(messages[i], dict)
                and messages[i].get("role") != "system"
            ]
            for idx in reversed(non_system):
                base = out if out is not None else messages
                marked_tail = _attach_cache_control(base[idx])
                if marked_tail is not None:
                    if out is None:
                        out = list(messages)
                    out[idx] = marked_tail
                    break
                content = base[idx].get("content")
                if isinstance(content, list) and any(
                    isinstance(part, dict) and "cache_control" in part for part in content
                ):
                    break
        return messages if out is None else out

    if system_only:
        return messages

    leading_ephemeral = [i for i in ephemeral if 0 <= i < conv_end]
    bp2_end = min(leading_ephemeral) if leading_ephemeral else conv_end
    eligible = [i for i in range(bp2_end) if i not in ephemeral]
    if not eligible:
        return messages

    if cache_conversation:
        marked_conv = False
        user_candidates = [
            i
            for i in eligible
            if isinstance(messages[i], dict) and messages[i].get("role") == "user"
        ]
        for idx in reversed(user_candidates):
            msg = messages[idx]
            if _has_cache_control_at_target(msg):
                marked_conv = True
                break
            marked = _attach_cache_control(msg)
            if marked is not None:
                out = list(messages)
                out[idx] = marked
                marked_conv = True
                break
        if not marked_conv:
            for idx in reversed(eligible):
                msg = messages[idx]
                if not isinstance(msg, dict) or msg.get("role") in ("assistant", "tool"):
                    continue
                if _has_cache_control_at_target(msg):
                    break
                marked = _attach_cache_control(msg)
                if marked is not None:
                    out = list(messages)
                    out[idx] = marked
                    break
        return messages if out is None else out

    if rolling_tail:
        fallback_idx = eligible[-1]
        chosen = messages[fallback_idx]
        if not isinstance(chosen, dict):
            return messages
        marked = _attach_cache_control(chosen)
        if marked is None:
            return messages
        out = list(messages)
        out[fallback_idx] = marked
        return out

    for idx in reversed(eligible):
        chosen = messages[idx]
        if not isinstance(chosen, dict):
            return messages
        if chosen.get("role") == "tool":
            continue
        if _has_cache_control_at_target(chosen):
            return messages
        marked = _attach_cache_control(chosen)
        if marked is None:
            return messages
        out = list(messages)
        out[idx] = marked
        return out
    return messages


def _count_anthropic_breakpoints(payload: dict) -> int:
    """Count existing ``cache_control`` markers in an Anthropic Messages payload."""
    count = 0
    system = payload.get("system")
    if isinstance(system, list):
        count += sum(1 for blk in system if isinstance(blk, dict) and "cache_control" in blk)
    tools = payload.get("tools")
    if isinstance(tools, list):
        count += sum(1 for tool in tools if isinstance(tool, dict) and "cache_control" in tool)
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list):
                count += sum(1 for blk in content if isinstance(blk, dict) and "cache_control" in blk)
    return count


def _has_anthropic_cache_control(payload: dict) -> bool:
    """Return whether an Anthropic Messages payload currently carries any ``cache_control`` marker."""
    return _count_anthropic_breakpoints(payload) > 0


def _cache_control_ttl_seconds(marker: object) -> int:
    """Return the TTL in seconds represented by a ``cache_control`` dict (0 if absent)."""
    if not isinstance(marker, dict):
        return 0
    ttl = marker.get("ttl")
    if ttl is None:
        return _DEFAULT_EPHEMERAL_TTL_SECONDS
    if isinstance(ttl, (int, float)) and not isinstance(ttl, bool):
        return max(0, int(ttl))
    if isinstance(ttl, str):
        match = _TTL_DURATION_RE.match(ttl)
        if match is not None:
            amount = int(match.group(1))
            unit = match.group(2).lower()
            scale = {"s": 1, "m": 60, "h": 3600, "d": 86400}[unit]
            return amount * scale
    # Unknown explicit TTL string: treat conservatively as longer than 5m so we
    # never inject a shorter default breakpoint before it.
    return 3600


def _max_ttl_in_blocks(blocks: object) -> int:
    if not isinstance(blocks, list):
        return 0
    return max(
        (_cache_control_ttl_seconds(blk.get("cache_control")) for blk in blocks if isinstance(blk, dict) and "cache_control" in blk),
        default=0,
    )


def _max_ttl_in_messages(messages: object, start: int = 0) -> int:
    if not isinstance(messages, list):
        return 0
    best = 0
    for msg in messages[start:]:
        if not isinstance(msg, dict):
            continue
        content = msg.get("content")
        if isinstance(content, list):
            best = max(best, _max_ttl_in_blocks(content))
    return best


def _is_anthropic_cacheable_block(block: object) -> bool:
    """Return whether an Anthropic content block can carry ``cache_control``.

    Thinking blocks (``thinking``, ``redacted_thinking``) and empty text blocks
    are rejected by the Messages API when stamped with ``cache_control``.
    """
    if not isinstance(block, dict):
        return False
    block_type = block.get("type")
    if block_type not in _ANTHROPIC_CACHEABLE_BLOCK_TYPES:
        return False
    if block_type == "text":
        return bool(block.get("text"))
    return True


def _has_anthropic_cache_scope(payload: dict) -> bool:
    """Return whether any ``cache_control`` marker in ``payload`` carries a ``scope`` field."""
    system = payload.get("system")
    if isinstance(system, list) and any(
        isinstance(blk, dict) and isinstance(blk.get("cache_control"), dict) and "scope" in blk["cache_control"]
        for blk in system
    ):
        return True
    tools = payload.get("tools")
    if isinstance(tools, list) and any(
        isinstance(tool, dict) and isinstance(tool.get("cache_control"), dict) and "scope" in tool["cache_control"]
        for tool in tools
    ):
        return True
    messages = payload.get("messages")
    if isinstance(messages, list):
        for msg in messages:
            if not isinstance(msg, dict):
                continue
            content = msg.get("content")
            if isinstance(content, list) and any(
                isinstance(blk, dict) and isinstance(blk.get("cache_control"), dict) and "scope" in blk["cache_control"]
                for blk in content
            ):
                return True
    return False


def _strip_scope_from_block(block: object) -> object:
    if not isinstance(block, dict):
        return block
    cc = block.get("cache_control")
    if not isinstance(cc, dict) or "scope" not in cc:
        return block
    new_cc = {k: v for k, v in cc.items() if k != "scope"}
    return {**block, "cache_control": new_cc}


def _strip_anthropic_cache_scope(payload: dict) -> dict:
    """Return a copy of an Anthropic payload with ``cache_control.scope`` removed."""
    out = dict(payload)
    system = out.get("system")
    if isinstance(system, list):
        out["system"] = [_strip_scope_from_block(blk) for blk in system]
    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [_strip_scope_from_block(tool) for tool in tools]
    messages = out.get("messages")
    if isinstance(messages, list):
        cleaned_msgs = []
        for msg in messages:
            if isinstance(msg, dict) and isinstance(msg.get("content"), list):
                cleaned_msgs.append({**msg, "content": [_strip_scope_from_block(blk) for blk in msg["content"]]})
            else:
                cleaned_msgs.append(msg)
        out["messages"] = cleaned_msgs
    return out


def _apply_anthropic_cache_control(
    payload: dict,
    *,
    skip_cache_write: bool = False,
    skip_tail_blocks: int = 0,
    cache_conversation: bool = True,
    system_bp_indices: list[int] | None = None,
    mark_system_tail: bool = True,
    first_ephemeral_boundary: tuple[int, int] | None = None,
) -> dict:
    """Return a NEW Anthropic Messages payload with up to 4 ephemeral cache breakpoints.

    Places breakpoints at:
      1. ``system`` — either the explicit static system block indices in
         ``system_bp_indices`` (leaving trailing dynamic system blocks unmarked
         when ``mark_system_tail`` is False), or the final un-marked cacheable
         system block when ``mark_system_tail`` is True (preserving any
         pre-marked global-static prefix block),
      2. ``tools[-1]`` (stable tool definitions),
      3. Rolling conversation tail (when ``cache_conversation`` is True) — the
         last cacheable content block strictly before ``first_ephemeral_boundary``
         and before the disposable tail when ``skip_cache_write`` is True so
         one-shot turns read the warm prefix without paying cache-creation cost
         for their tail.

    Respects Anthropic's 4-breakpoint limit, preserves caller-specified TTL
    ordering (``tools -> system -> messages`` requires longer TTLs before
    shorter ones), and never mutates the caller's dicts or lists.
    """
    budget = _ANTHROPIC_MAX_CACHE_BREAKPOINTS - _count_anthropic_breakpoints(payload)
    if budget <= 0:
        return payload

    out = dict(payload)
    max_sys_ttl = _max_ttl_in_blocks(out.get("system"))
    max_msg_ttl = _max_ttl_in_messages(out.get("messages"))

    # 1) System breakpoint(s).
    system = out.get("system")
    if max_msg_ttl <= _DEFAULT_EPHEMERAL_TTL_SECONDS:
        if system_bp_indices is not None:
            if isinstance(system, list) and system:
                new_sys: list | None = None
                for raw_idx in system_bp_indices:
                    if budget <= 0:
                        break
                    if not (0 <= raw_idx < len(system)):
                        continue
                    blk = system[raw_idx]
                    if not _is_anthropic_cacheable_block(blk):
                        continue
                    if isinstance(blk, dict) and "cache_control" in blk:
                        continue
                    if _max_ttl_in_blocks(system[raw_idx + 1 :]) > _DEFAULT_EPHEMERAL_TTL_SECONDS:
                        continue
                    if new_sys is None:
                        new_sys = list(system)
                    new_sys[raw_idx] = {**blk, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
                    budget -= 1
                if new_sys is not None:
                    out["system"] = new_sys
        elif mark_system_tail:
            # Final un-marked cacheable system block (so a static block with
            # scope="global" keeps its own breakpoint while the dynamic tail
            # gets a session-scoped ephemeral breakpoint too).
            if isinstance(system, str) and system:
                out["system"] = [{"type": "text", "text": system, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}]
                budget -= 1
            elif isinstance(system, list) and system:
                sys_idx = next(
                    (i for i in range(len(system) - 1, -1, -1) if _is_anthropic_cacheable_block(system[i])),
                    None,
                )
                if sys_idx is not None and not (isinstance(system[sys_idx], dict) and "cache_control" in system[sys_idx]):
                    new_sys = list(system)
                    new_sys[sys_idx] = {**new_sys[sys_idx], "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
                    out["system"] = new_sys
                    budget -= 1

    # 2) Tools tail breakpoint (wire order: tools precede system and messages).
    tools = out.get("tools")
    if budget > 0 and isinstance(tools, list) and tools and max(max_sys_ttl, max_msg_ttl) <= _DEFAULT_EPHEMERAL_TTL_SECONDS:
        if not any(isinstance(tool, dict) and "cache_control" in tool for tool in tools):
            last_tool = tools[-1]
            if isinstance(last_tool, dict):
                new_tools = list(tools)
                new_tools[-1] = {**last_tool, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
                out["tools"] = new_tools
                budget -= 1

    # 3) Rolling message tail breakpoint.
    messages = out.get("messages")
    if cache_conversation and budget > 0 and isinstance(messages, list) and messages:
        bound_msg = len(messages)
        bound_blk = 0
        if skip_cache_write:
            if skip_tail_blocks > 0:
                last_msg = messages[-1]
                if isinstance(last_msg, dict) and isinstance(last_msg.get("content"), list):
                    prefix_end = len(last_msg["content"]) - skip_tail_blocks
                    if prefix_end > 0:
                        bound_msg = len(messages) - 1
                        bound_blk = prefix_end
                    else:
                        bound_msg = len(messages) - 1
                        bound_blk = 0
                else:
                    bound_msg = len(messages) - 1
                    bound_blk = 0
            else:
                bound_msg = len(messages) - 1
                bound_blk = 0
        if first_ephemeral_boundary is not None:
            e_msg, e_blk = first_ephemeral_boundary
            e_msg = max(0, min(int(e_msg), len(messages)))
            e_blk = max(0, int(e_blk))
            if (e_msg, e_blk) < (bound_msg, bound_blk):
                bound_msg, bound_blk = e_msg, e_blk

        placed = False
        # When skip_cache_write or an ephemeral boundary splits a merged
        # same-role message at bound_blk > 0, place BP2 on the last cacheable
        # block before the boundary inside that message.
        if 0 <= bound_msg < len(messages) and bound_blk > 0:
            target_msg = messages[bound_msg]
            if isinstance(target_msg, dict) and isinstance(target_msg.get("content"), list):
                content = target_msg["content"]
                prefix_end = min(bound_blk, len(content))
                if prefix_end > 0:
                    suffix_ttl = max(
                        _max_ttl_in_blocks(content[prefix_end:]),
                        _max_ttl_in_messages(messages, start=bound_msg + 1),
                    )
                    if suffix_ttl <= _DEFAULT_EPHEMERAL_TTL_SECONDS:
                        if any(isinstance(blk, dict) and "cache_control" in blk for blk in content[:prefix_end]):
                            placed = True
                        else:
                            blk_idx = next(
                                (i for i in range(prefix_end - 1, -1, -1) if _is_anthropic_cacheable_block(content[i])),
                                None,
                            )
                            if blk_idx is not None:
                                new_blocks = list(content)
                                new_blocks[blk_idx] = {
                                    **new_blocks[blk_idx],
                                    "cache_control": dict(_CACHE_CONTROL_EPHEMERAL),
                                }
                                new_msgs = list(messages)
                                new_msgs[bound_msg] = {**target_msg, "content": new_blocks}
                                out["messages"] = new_msgs
                                placed = True
        if not placed:
            search_end = min(bound_msg, len(messages))
            for msg_idx in range(search_end - 1, -1, -1):
                if _max_ttl_in_messages(messages, start=msg_idx + 1) > _DEFAULT_EPHEMERAL_TTL_SECONDS:
                    break
                msg = messages[msg_idx]
                if not isinstance(msg, dict):
                    continue
                content = msg.get("content")
                if isinstance(content, str) and content:
                    new_msgs = list(messages)
                    new_msgs[msg_idx] = {
                        **msg,
                        "content": [{"type": "text", "text": content, "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}],
                    }
                    out["messages"] = new_msgs
                    break
                if isinstance(content, list) and content:
                    if any(isinstance(blk, dict) and "cache_control" in blk for blk in content):
                        break
                    blk_idx = next(
                        (i for i in range(len(content) - 1, -1, -1) if _is_anthropic_cacheable_block(content[i])),
                        None,
                    )
                    if blk_idx is not None:
                        new_blocks = list(content)
                        new_blocks[blk_idx] = {**new_blocks[blk_idx], "cache_control": dict(_CACHE_CONTROL_EPHEMERAL)}
                        new_msgs = list(messages)
                        new_msgs[msg_idx] = {**msg, "content": new_blocks}
                        out["messages"] = new_msgs
                        break

    return out


def _strip_anthropic_cache_control(payload: dict) -> dict:
    """Return a copy of an Anthropic Messages payload with all ``cache_control`` keys removed."""
    out = dict(payload)

    system = out.get("system")
    if isinstance(system, list):
        cleaned_sys = [
            ({k: v for k, v in blk.items() if k != "cache_control"} if isinstance(blk, dict) else blk)
            for blk in system
        ]
        if cleaned_sys and all(
            isinstance(blk, dict)
            and set(blk.keys()) == {"type", "text"}
            and blk.get("type") == "text"
            and isinstance(blk.get("text"), str)
            for blk in cleaned_sys
        ):
            # Collapse pure-text system blocks back to a plain string so
            # third-party Anthropic-compatible gateways that reject array-form
            # system recover cleanly and keep thinking-replay keys consistent.
            out["system"] = "\n".join(blk["text"] for blk in cleaned_sys)
        else:
            out["system"] = cleaned_sys

    tools = out.get("tools")
    if isinstance(tools, list):
        out["tools"] = [
            ({k: v for k, v in tool.items() if k != "cache_control"} if isinstance(tool, dict) else tool)
            for tool in tools
        ]

    messages = out.get("messages")
    if isinstance(messages, list):
        cleaned_msgs = []
        for msg in messages:
            if not isinstance(msg, dict):
                cleaned_msgs.append(msg)
                continue
            content = msg.get("content")
            if isinstance(content, list):
                cleaned_blocks = [
                    ({k: v for k, v in blk.items() if k != "cache_control"} if isinstance(blk, dict) else blk)
                    for blk in content
                ]
                cleaned_msgs.append({**msg, "content": cleaned_blocks})
            else:
                cleaned_msgs.append(msg)
        out["messages"] = cleaned_msgs

    return out


def _error_rejection_text(exc: BaseException) -> str | None:
    status = getattr(exc, "status_code", None)
    if status is not None and status not in (400, 422):
        return None
    parts: list[str] = []
    body = getattr(exc, "body", None)
    if isinstance(body, dict):
        err = body.get("error")
        if isinstance(err, dict):
            for key in ("message", "param", "type"):
                val = err.get(key)
                if isinstance(val, str) and val:
                    parts.append(val)
        elif isinstance(body.get("message"), str):
            parts.append(body["message"])
    if not parts:
        parts.append(str(exc))
    return "\n".join(parts)


def _is_cache_scope_rejection(exc: BaseException) -> bool:
    """Return True when an upstream 400/422 error rejects ``cache_control.scope``."""
    text = _error_rejection_text(exc)
    if not text:
        return False
    stripped = _SCHEMA_CACHE_CONTROL_RE.sub("", text).lower()
    if "scope" not in stripped:
        return False
    return (
        "cache_control" in stripped
        or "cache-control" in stripped
        or "extra inputs" in stripped
        or "unknown field" in stripped
        or "unrecognized" in stripped
        or "unexpected" in stripped
        or "invalid" in stripped
        or "system." in stripped
    )


def _is_cache_control_rejection(exc: BaseException) -> bool:
    """Return True when an upstream 400/422 error rejects protocol-level ``cache_control``.

    Inspects structured error fields when available and avoids treating tool
    schema validation errors (e.g. ``input_schema.properties.cache_control``)
    as a cache-control capability rejection.
    """
    text = _error_rejection_text(exc)
    if not text:
        return False
    low = text.lower()
    if "cache_control" not in low and "cache-control" not in low:
        return False
    stripped = _SCHEMA_CACHE_CONTROL_RE.sub("", text).lower()
    return "cache_control" in stripped or "cache-control" in stripped
