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

"""
This module forwards the character's messages to all related servers, including:
1. Bullet Server: listens to real-time content and interacts with live-stream chat (danmaku).
2. Memory Server: summarizes and analyzes conversation history and converts it into persistent memory.
Note that the cross server is a one-way forwarder and never sends anything back to the main process. If a backchannel is needed, a dedicated bidirectional connection still has to be established.
"""

import ssl
import uuid
import inspect
import functools
from collections import deque
from typing import Any, Callable, NamedTuple
from urllib.parse import quote

import asyncio
import threading
import time
import pickle
import aiohttp
from config import (
    MEMORY_SERVER_PORT,
    COMMENTER_SERVER_PORT,
    AVATAR_INTERACTION_DEDUPE_WINDOW_MS,
    PENDING_USER_IMAGES_MAX,
)
from datetime import datetime
import json
import re
import httpx2 as httpx
from config.prompts._gender import prompt_character
from config.ws_events import WsEventType
from utils.frontend_utils import replace_blank, is_only_punctuation
from utils.internal_http_client import get_internal_http_client
from utils.language_utils import is_supported_language_code
from utils.llm_tool_leak_filter import strip_tool_call_leaks
from utils.logger_config import get_module_logger
from utils.recent_file import next_recent_context, queue_recent_context
from main_logic.agent_event_bus import publish_turn_check_reliably
from main_logic.memory_transport import memory_history_transport
from services.chat_sync.source import LATE_TEXT_GRACE_SECONDS, AssistantOriginalBuffer

# Setup logger for this module
logger = get_module_logger(__name__, "Main")
_session_close_tasks: set[asyncio.Task[Any]] = set()
_SUMMARY_ALERT_SEND_TIMEOUT_S = 2.0
_summary_alert_send_tasks: set[asyncio.Task[Any]] = set()
_split_process_alert_state_lock = threading.Lock()
_split_process_alert_seq_by_instance: dict[str, int] = {}
_split_process_enqueued_recoverable_epoch: dict[str, int] = {}
_split_process_max_clear_epoch_by_instance: dict[str, int] = {}


def reset_split_process_summary_alert_state() -> None:
    """Reset shared split-process summary alert watermarks and clear-epoch state (for tests)."""
    with _split_process_alert_state_lock:
        _split_process_alert_seq_by_instance.clear()
        _split_process_enqueued_recoverable_epoch.clear()
        _split_process_max_clear_epoch_by_instance.clear()


def _record_split_process_clear_epoch_locked(inst: str, epoch: int) -> None:
    prev_max = _split_process_max_clear_epoch_by_instance.get(inst)
    if prev_max is None or epoch > prev_max:
        _split_process_max_clear_epoch_by_instance[inst] = epoch
        while len(_split_process_max_clear_epoch_by_instance) > 16:
            oldest_key = next(iter(_split_process_max_clear_epoch_by_instance))
            del _split_process_max_clear_epoch_by_instance[oldest_key]


def reconcile_split_process_recoverable_notices(
    resp_inst: str,
    resp_epoch: int | None,
    *,
    force_if_untracked: bool = False,
) -> bool:
    """Withdraw stale split-process recoverable prominent notices using monotonic clear_epoch."""
    from main_logic.core.notices import remove_prominent_notices_by_codes
    from utils.memory_summary_alerts import RECOVERABLE_PROMINENT_NOTICE_CODES

    inst = str(resp_inst or "").strip()
    epoch = resp_epoch if (isinstance(resp_epoch, int) and not isinstance(resp_epoch, bool) and resp_epoch >= 0) else None
    should_clear = False
    with _split_process_alert_state_lock:
        if epoch is not None:
            _record_split_process_clear_epoch_locked(inst, epoch)
        if _split_process_enqueued_recoverable_epoch:
            expired_keys: list[str] = []
            for tracked_inst, tracked_epoch in _split_process_enqueued_recoverable_epoch.items():
                if epoch is not None:
                    if inst and tracked_inst and inst != tracked_inst:
                        expired_keys.append(tracked_inst)
                    elif epoch > tracked_epoch:
                        expired_keys.append(tracked_inst)
                elif tracked_epoch < 0:
                    expired_keys.append(tracked_inst)
            for key in expired_keys:
                _split_process_enqueued_recoverable_epoch.pop(key, None)
            if expired_keys and not _split_process_enqueued_recoverable_epoch:
                should_clear = True
        elif force_if_untracked:
            should_clear = True
        if should_clear:
            # Perform removal while holding _split_process_alert_state_lock (notices lock
            # is a pure leaf lock) so concurrent fallback enqueues cannot interleave.
            remove_prominent_notices_by_codes(RECOVERABLE_PROMINENT_NOTICE_CODES)
    return should_clear


def _on_summary_alert_send_done(task: asyncio.Task[Any]) -> None:
    _summary_alert_send_tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
    except Exception:
        return
    if exc is not None:
        logger.debug("summary alert status_callback failed: %s", exc)
AVATAR_INTERACTION_MEMORY_DEDUPE_WINDOW_MS = AVATAR_INTERACTION_DEDUPE_WINDOW_MS
MEMORY_CACHE_SCOPE_AVATAR = "avatar interaction cache"
MEMORY_CACHE_SCOPE_TURN_END = "turn end cache"
_MEMORY_PRE_SEND_ERRORS = (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout, ConnectionRefusedError)
_MEMORY_GUARD_CODES = ("character_publication_fenced", "storage_startup_blocked")
_MEMORY_PRE_ADMISSION_CODES = (
    "recent_pending_full", "recent_write_fenced", "recent_lock_unavailable", "recent_context_unavailable",
    *_MEMORY_GUARD_CODES,
)
emoji_pattern = re.compile(r'[^\w\u4e00-\u9fff\s>][^\w\u4e00-\u9fff\s]{2,}[^\w\u4e00-\u9fff\s<]', flags=re.UNICODE)
emoji_pattern2 = re.compile("["
        u"\U0001F600-\U0001F64F"  # emoticons
        u"\U0001F300-\U0001F5FF"  # symbols & pictographs
        u"\U0001F680-\U0001F6FF"  # transport & map symbols
        u"\U0001F1E0-\U0001F1FF"  # flags (iOS)
                           "]+", flags=re.UNICODE)
emotion_pattern = re.compile('<(.*?)>')


def _turn_to_check(messages: list[dict]) -> tuple[str, str, bool, str | None] | None:
    """Return the latest exchange, attachment flag and optional archived input reference.

    The latest user message and everything she said after it. None when there
    is no user message or she said nothing in reply: there is nothing to
    compare then.
    """
    last_user = None
    for index in range(len(messages) - 1, -1, -1):
        item = messages[index]
        if isinstance(item, dict) and item.get("role") == "user":
            last_user = index
            break
    if last_user is None:
        return None
    user_message = messages[last_user]
    user_text = str(user_message.get("content") or user_message.get("text") or "")
    reply_text = "\n".join(
        str(item.get("content") or "")
        for item in messages[last_user + 1:]
        if isinstance(item, dict) and item.get("role") == "assistant" and item.get("content")
    )
    if not reply_text.strip():
        return None
    metadata = user_message.get("metadata")
    source_ref = None
    if isinstance(metadata, dict):
        proof = metadata.get("chat_original_source")
        record_id = proof.get("recordId") if isinstance(proof, dict) else None
        if record_id:
            source_ref = f"chat_original:{record_id}"
        elif metadata.get(MEMORY_MESSAGE_ID_KEY):
            source_ref = f"memory_message:{metadata[MEMORY_MESSAGE_ID_KEY]}"
    return user_text, reply_text, bool(user_message.get("attachments")), source_ref


def _line_before_turn(messages: list[dict]) -> str:
    """What she said last before the latest user message; "" when the user spoke before that too."""
    last_user = max(
        (index for index, item in enumerate(messages) if isinstance(item, dict) and item.get("role") == "user"),
        default=0,
    )
    before = messages[last_user - 1] if last_user else None
    if not isinstance(before, dict) or before.get("role") != "assistant":
        return ""
    return str(before.get("content") or "").strip()


def _snapshot_settings_write_generation(character_name: str | None = None) -> int | None:
    """Snapshot the monotonic self-settings write generation for staleness fencing."""
    try:
        from main_logic.self_settings.service import get_settings_write_generation

        return int(get_settings_write_generation(character_name))
    except Exception:
        return None


def _builtin_toolkit_available(character_name: str) -> bool:
    """Whether her toolkit is the built-in one (not disabled, no plugin holding the name).

    Unknown (no live session manager, or a lookup failure) counts as available.
    """
    try:
        from main_logic.self_settings.service import resolve_session_manager

        mapping = resolve_session_manager(None)
        mgr = mapping.get(character_name) if mapping is not None else None
        is_builtin = getattr(mgr, "_toolkit_is_builtin", None) if mgr is not None else None
        return bool(is_builtin()) if callable(is_builtin) else True
    except Exception:
        return True


async def _publish_turn_check_with_fallback(
    character_name: str,
    trigger: str,
    messages: list[dict],
    *,
    conversation_id: str | None = None,
    language: str | None = None,
    settings_write_generation: int | None = None,
    user_turn_serial: int | None = None,
) -> bool:
    """Ask the agent process to check the turn that just ended, via EventBus with ack/retry.

    Sent only for a turn the user started and in which she called no tool
    that acts (the caller decides that). What she said is compared with what
    was done: a promise is dispatched for her, a wrong "cannot" or "done" is
    put right by herself after a notice. Whether the turn is worth a model
    call is decided on the other side.

    ``language`` is the live session locale, taken from the same
    ``_current_user_language()`` provider that already feeds the memory-server
    calls and the task-result rendering. The agent process cannot read the
    session's ``user_language`` on its own, so what it writes for her would
    otherwise follow the machine's Steam/system locale instead of the UI language.
    """
    try:
        turn = _turn_to_check(messages)
        if turn is None:
            return False
        user_text, reply_text, has_attachments, source_ref = turn
        if not user_text.strip():
            # A turn of images only: nothing in words to hold her reply against.
            return False
        # Optional optimization hint: the cheap pre-gate signal the master-emotion
        # call produced at input-time, matched to THIS turn's latest user message.
        # It must NEVER block or abort the publish — wrapped in its own try so any
        # lazy-import/read failure degrades to None (the gate on the other side
        # then lets the turn through). turn_end also never blocks on the emotion
        # call, so this only reads an already-cached value. Cache miss / disabled /
        # stale (different turn) / no-signal → None.
        external_intent = None
        # Skip the gate hint when the latest user turn carries attachments:
        # the actionable intent may live in the image, which the text-only
        # signal never saw → leave external_intent None.
        if not has_attachments:
            try:
                from main_logic.activity.master_emotion import gate_signal_for
                external_intent = gate_signal_for(character_name, user_text)
            except Exception:
                external_intent = None
        builtin_toolkit = _builtin_toolkit_available(character_name)
        resolved_write_gen = (
            settings_write_generation
            if isinstance(settings_write_generation, int) and not isinstance(settings_write_generation, bool)
            else _snapshot_settings_write_generation(character_name)
        )
        sent = await publish_turn_check_reliably(
            character_name=character_name,
            user_text=user_text,
            reply_text=reply_text,
            ack_timeout_s=0.8,
            retries=1,
            conversation_id=conversation_id,
            external_intent=external_intent,
            language=language,
            **({} if builtin_toolkit else {"builtin_toolkit": False}),
            **({"before_text": before_text} if (before_text := _line_before_turn(messages)) else {}),
            **({"source_message_ref": source_ref} if source_ref else {}),
            **({"settings_write_generation": resolved_write_gen} if resolved_write_gen is not None else {}),
            **({"user_turn_serial": user_turn_serial} if _is_plain_int(user_turn_serial) else {}),
        )
        if sent:
            logger.debug("[%s] turn check forwarded with ack: trigger=%s", character_name, trigger)
            return True
    except Exception as e:
        logger.info(
            "[%s] turn check forwarding exception: trigger=%s error=%s",
            character_name,
            trigger,
            e,
        )
        return False
    return False


def _is_plain_int(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


async def _run_local_self_settings_turn_check(
    character_name: str,
    *,
    user_text: str,
    reply_text: str,
    conversation_id: str | None = None,
    language: str | None = None,
    source_message_ref: str | None = None,
    initial_write_generation: int | None = None,
    builtin_turn_serial: int | None = None,
    settings_gate: bool = True,
):
    """Run the NekoPower-OFF in-process turn check (self settings, and builtin when gated in)."""
    from main_logic.self_settings.turn_check import run_local_self_settings_turn_check

    return await run_local_self_settings_turn_check(
        character_name=character_name,
        user_text=user_text,
        reply_text=reply_text,
        lang=language or "en",
        conversation_id=conversation_id,
        source_message_ref=source_message_ref,
        initial_write_generation=initial_write_generation,
        **({"builtin_turn_serial": builtin_turn_serial} if _is_plain_int(builtin_turn_serial) else {}),
        # Only when the builtin gate alone let the turn in.
        **({} if settings_gate else {"settings_gate": False}),
    )


def normalize_text(text):  # Perform basic text preprocessing.
    text = text.strip()
    text = replace_blank(text)

    text = emoji_pattern2.sub('', text)
    text = emoji_pattern.sub('', text)
    text = emotion_pattern.sub("", text)
    if is_only_punctuation(text):
        return ""
    return text


# The time stamp ``run_sync_connector`` starts every reply buffer with
# (``strftime('[%Y%m%d %a %H:%M] ')``; the weekday may be localized).
_REPLY_STAMP_RE = re.compile(r"\[\d{8} [^\]\s]+ \d{2}:\d{2}\] ")


def normalize_assistant_text(text, tool_names=None):
    """``normalize_text`` for a reply, with any tool call it spoke as text cut.

    A model that stops calling a tool natively writes the call into its reply
    (``asynccall:name{...}``, ``name(param=...)``). Stored, that line is shown
    to every later session as an example to copy, so it is cut before memory
    sees it. ``tool_names`` are the registered tools, which also lets a bare
    ``name(param=...)`` count. A reply that was nothing but such a call comes
    back empty rather than as its bare time stamp.
    """
    stamp = _REPLY_STAMP_RE.match(text)
    head = stamp.group(0) if stamp else ""
    body = text[len(head):]
    stripped = strip_tool_call_leaks(body, tool_names=tool_names)
    if stripped != body and not normalize_text(stripped):
        return ""
    return normalize_text(head + stripped)


# Mirror schema + detection lives in utils.mirror_meta (re-exported by main_logic.mirror_meta);
# cross_server only consumes those helpers — does not own the schema.
from main_logic.mirror_meta import (
    MIRROR_USER_INPUT_TYPES,
    is_mirror_assistant_message,
    is_mirror_turn_end_meta,
)

_USER_IMAGE_INPUT_TYPES = frozenset({"screen", "camera", "avatar_drop_image", "user_image"})
AVATAR_DROP_SOURCE = "avatar-drop"
_MAX_MERGED_PROACTIVE_HISTORY_CHARS = 2000
_PROACTIVE_HISTORY_PARTS = "_proactive_history_parts"


def _merge_proactive_history_message(items: list[tuple[dict, str]]) -> dict:
    """Coalesce a recent run while keeping original message boundaries for the next merge."""
    recent_parts = (
        part
        for message, text in reversed(items)
        for part in reversed(message.get(_PROACTIVE_HISTORY_PARTS, (text,)))
    )
    newest = next(recent_parts)
    parts = [newest]
    remaining = _MAX_MERGED_PROACTIVE_HISTORY_CHARS - len(newest)
    for text in recent_parts:
        if text == parts[-1]:
            continue
        cost = len(text) + 1  # Newline separator.
        if cost > remaining:
            break
        parts.append(text)
        remaining -= cost
    parts.reverse()
    merged = {**items[-1][0], 'content': [{'type': 'text', 'text': "\n".join(parts)}]}
    if len(parts) > 1:
        merged[_PROACTIVE_HISTORY_PARTS] = tuple(parts)
    else:
        merged.pop(_PROACTIVE_HISTORY_PARTS, None)
    return merged


def merge_unsynced_tail_assistants(chat_history, last_synced_index):
    """Merge the trailing run of consecutive assistant messages after last_synced_index into one.

    Only touches proactive-chat messages not yet synced to memory; synced normal replies
    are unaffected. Returns the number of messages eliminated (0 means nothing to merge).
    """
    tail = chat_history[last_synced_index:]
    if len(tail) < 2:
        return 0

    consecutive = 0
    for msg in reversed(tail):
        if msg.get('role') == 'assistant':
            consecutive += 1
        else:
            break

    if consecutive < 2:
        return 0

    first_idx = len(chat_history) - consecutive
    tail_items = chat_history[first_idx:]
    non_empty_items = []
    for msg in tail_items:
        text = _extract_chat_item_text(msg)
        if text:
            non_empty_items.append((msg, text))

    if not non_empty_items:
        return 0

    def _is_agent_callback_msg(msg: dict) -> bool:
        meta = msg.get('metadata')
        return isinstance(meta, dict) and meta.get('proactive_kind') == 'agent_callback'

    has_agent_callback = any(_is_agent_callback_msg(msg) for msg, _ in non_empty_items)
    if not has_agent_callback:
        removed = consecutive - 1
        chat_history[first_idx:] = [_merge_proactive_history_message(non_empty_items)]
        logger.info(f"[cleanup] 合并了 {consecutive} 条未同步的连续主动搭话消息")
        return removed

    # Preserve distinct plugin/task-agent callback replies (capped to latest 2)
    # alongside the latest run of plain idle proactive messages in chronological
    # order so an idle proactive comment never wipes out an unsynced report.
    callback_indices = [
        idx for idx, (msg, _) in enumerate(non_empty_items) if _is_agent_callback_msg(msg)
    ][-2:]
    plain_indices = [
        idx for idx, (msg, _) in enumerate(non_empty_items) if not _is_agent_callback_msg(msg)
    ][-1:]
    retained_by_index = {
        idx: {**non_empty_items[idx][0], 'content': [{'type': 'text', 'text': non_empty_items[idx][1]}]}
        for idx in callback_indices
    }
    if plain_indices:
        latest_plain = plain_indices[0]
        first_plain = latest_plain
        while first_plain > 0 and not _is_agent_callback_msg(non_empty_items[first_plain - 1][0]):
            first_plain -= 1
        retained_by_index[latest_plain] = _merge_proactive_history_message(non_empty_items[first_plain:latest_plain + 1])
    retained = [retained_by_index[idx] for idx in sorted(retained_by_index)]
    removed = consecutive - len(retained)
    if removed <= 0:
        return 0
    chat_history[first_idx:] = retained
    logger.info(
        f"[cleanup] 精简了 {consecutive} 条未同步连续助手消息，保留 {len(retained)} 条"
    )
    return removed


def _extract_chat_item_text(item: dict) -> str:
    try:
        content = item.get('content') or []
        if not content:
            return ''
        first = content[0]
        if isinstance(first, dict):
            return str(first.get('text', '') or '')
        return str(first or '')
    except Exception:
        return ''


def _should_persist_avatar_interaction_memory(
    cache: dict[str, dict[str, int | str]],
    memory_note: str,
    dedupe_key: str = '',
    dedupe_rank: int = 1,
) -> bool:
    note = str(memory_note or '').strip()
    if not note:
        return False

    key = str(dedupe_key or note).strip() or note
    try:
        rank = max(1, int(dedupe_rank))
    except (TypeError, ValueError):
        rank = 1

    now_ms = int(time.time() * 1000)
    expired_keys = [
        cache_key
        for cache_key, entry in cache.items()
        if now_ms - int((entry or {}).get('ts', 0) or 0) >= AVATAR_INTERACTION_MEMORY_DEDUPE_WINDOW_MS
    ]
    for cache_key in expired_keys:
        cache.pop(cache_key, None)

    previous = cache.get(key)
    if previous:
        previous_ts = int(previous.get('ts', 0) or 0)
        previous_rank = int(previous.get('rank', 1) or 1)
        if now_ms - previous_ts < AVATAR_INTERACTION_MEMORY_DEDUPE_WINDOW_MS and rank <= previous_rank:
            return False

    cache[key] = {
        'ts': now_ms,
        'rank': rank,
        'note': note,
    }
    return True


def _iter_source_values(value: object) -> list[str]:
    if isinstance(value, str):
        source = value.strip()
        return [source] if source else []
    if isinstance(value, (list, tuple, set, frozenset)):
        values: list[str] = []
        for item in value:
            values.extend(_iter_source_values(item))
        return values
    return []


def _message_has_source(message: dict, source: str) -> bool:
    if not isinstance(message, dict):
        return False
    expected = str(source or "").strip()
    if not expected:
        return False

    if expected in _iter_source_values(message.get("source")):
        return True

    for metadata_key in ("metadata", "meta"):
        metadata = message.get(metadata_key)
        if not isinstance(metadata, dict):
            continue
        if expected in _iter_source_values(metadata.get("source")):
            return True
        if expected in _iter_source_values(metadata.get("sources")):
            return True

    attachments = message.get("attachments")
    if isinstance(attachments, list):
        for attachment in attachments:
            if not isinstance(attachment, dict):
                continue
            if expected in _iter_source_values(attachment.get("source")):
                return True
            if expected == AVATAR_DROP_SOURCE and str(attachment.get("input_type") or "") == "avatar_drop_image":
                return True

    return False


def _latest_user_message_has_source(messages: list[dict], source: str) -> bool:
    for message in reversed(messages or []):
        if isinstance(message, dict) and message.get("role") == "user":
            return _message_has_source(message, source)
    return False


# A spoken line has no chat-original proof. This identity is written once, so the
# recent-memory file and the time index still know the message by one name.
MEMORY_MESSAGE_ID_KEY = 'memory_message_id'


def _new_memory_message_id() -> str:
    from uuid import uuid4
    return uuid4().hex


# Where a line was said, for memory's fact extraction (memory/message_sources.py
# reads these; the literals are repeated here so this module keeps its imports).
_LINE_CONTEXT_KEY = "line_context"
_LINE_CONTEXT_LIVE_VISION = "live_vision"
_LINE_CONTEXT_SYSTEM_PUSH = "system_push"
_PLAYING_GAME_KEY = "playing_game"


def _normalize_playing_game_stamp(value: object) -> dict[str, str] | None:
    """Normalize a serialized catalog-game stamp for user-message metadata."""
    if not isinstance(value, dict):
        return None
    canonical = value.get("canonical")
    if not isinstance(canonical, str):
        return None
    canonical = canonical.strip()
    if not canonical:
        return None
    raw_alias = value.get("alias")
    alias = raw_alias.strip() if isinstance(raw_alias, str) else ""
    return {"canonical": canonical, "alias": alias or canonical}


def _append_user_input_cache_to_history(
    chat_history: list,
    text: object,
    sources: set[str],
    proof=None,
    *,
    live_vision: bool = False,
    playing_game: dict[str, str] | None = None,
) -> bool:
    user_text = str(text or "")
    if not user_text:
        sources.clear()
        return False

    item = {'role': 'user', 'content': [{"type": "text", "text": user_text}]}
    normalized_sources = sorted({source for source in sources if source})
    if normalized_sources:
        item["metadata"] = {"sources": normalized_sources}
        if len(normalized_sources) == 1:
            item["source"] = normalized_sources[0]
    if live_vision:
        item.setdefault("metadata", {})[_LINE_CONTEXT_KEY] = _LINE_CONTEXT_LIVE_VISION
    normalized_game = _normalize_playing_game_stamp(playing_game)
    if normalized_game is not None:
        item.setdefault("metadata", {})[_PLAYING_GAME_KEY] = normalized_game
    if proof:
        item.setdefault("metadata", {})["chat_original_source"] = dict(proof)
    else:
        item.setdefault("metadata", {})[MEMORY_MESSAGE_ID_KEY] = _new_memory_message_id()
    chat_history.append(item)
    sources.clear()
    return True


# A screen or camera frame marks the user lines that arrive within this long
# after it (the same span main_logic.core uses for a live share).
_LIVE_FRAME_MARKS_LINES_FOR_SECONDS = 30.0


def _live_frame_recent(frame_at: float, now: float) -> bool:
    """Whether a frame seen at ``frame_at`` still marks a line that arrives at ``now``.

    The frame says what was on screen when it came. A line typed minutes
    later, after the share ended, has nothing to do with it.
    """
    return frame_at > 0.0 and 0.0 <= now - frame_at <= _LIVE_FRAME_MARKS_LINES_FOR_SECONDS


def _live_vision_mark_after_turn_end(marked: bool, pending_user_text: str) -> bool:
    """Whether the "said while sharing" mark outlives the end of a turn.

    A frame seen during a turn does not carry over to the next user line, so
    the mark normally ends with the turn. A line the user already said and
    that is still waiting to be written (they spoke while the reply was
    running) keeps it until it is written: the turn that ended was the
    previous one, not theirs.
    """
    return bool(marked and pending_user_text)


def _playing_game_mark_after_turn_end(
    marked: dict[str, str] | None, pending_user_text: str,
) -> dict[str, str] | None:
    """Keep a pending turn's catalog-game stamp only while user text stays un-flushed."""
    return marked if (marked is not None and pending_user_text) else None


def _assistant_history_message(
    text, proof, *, system_push: bool = False, proactive_kind: str | None = None,
):
    """Preserve producer identity in the original archive, outside model context.

    ``system_push``: the reply closes an agent-callback turn, where the
    character relays something the system handed it (a plugin push, a task
    result) rather than answering the user.
    ``proactive_kind``: optional classifier (e.g. ``'agent_callback'``) used
    by ``merge_unsynced_tail_assistants`` to preserve unread task/plugin
    callback reports beneath subsequent idle proactive comments.
    """
    item = {'role': 'assistant', 'content': [{'type': 'text', 'text': text}]}
    metadata = (
        {'chat_original_source': dict(proof)}
        if proof
        else {MEMORY_MESSAGE_ID_KEY: _new_memory_message_id()}
    )
    if system_push:
        metadata[_LINE_CONTEXT_KEY] = _LINE_CONTEXT_SYSTEM_PUSH
    if proactive_kind:
        metadata['proactive_kind'] = proactive_kind
    item['metadata'] = metadata
    return item


def _classify_proactive_kind_from_turn_end_msg(message: dict) -> str | None:
    """Return ``'agent_callback'`` only for turn-end events explicitly tagged
    by genuine task/plugin callback producers.

    Other proactive paths (greetings, voice proactive nudges, interrupted-reply
    closes, user-preempted ordinary proactive turns) also reuse
    ``turn end agent_callback`` to skip bystander checks, so leaving them
    untagged keeps them from occupying callback report slots during tail merges.
    """
    if (
        isinstance(message, dict)
        and message.get('data') == 'turn end agent_callback'
        and message.get('proactive_kind') == 'agent_callback'
    ):
        return 'agent_callback'
    return None


def _normalize_pending_user_attachments(pending_user_images: list) -> list[dict]:
    attachments = []
    for raw in pending_user_images or []:
        input_type = ""
        source = ""
        if isinstance(raw, dict):
            url = str(raw.get("data") or raw.get("url") or "").strip()
            input_type = str(raw.get("input_type") or "").strip()
            source = str(raw.get("source") or "").strip()
        else:
            url = str(raw or "").strip()
        if not url:
            continue
        attachment = {
            "type": "image_url",
            "url": url,
        }
        if input_type:
            attachment["input_type"] = input_type
        if source:
            attachment["source"] = source
        attachments.append(attachment)
    return attachments


def _append_pending_user_image(
    pending_user_images: list,
    data: object,
    request_id: object,
    input_type: object = None,
    *,
    source: object = None,
) -> bool:
    """Append a real user image entry and return whether one was queued.

    Empty data means the caller only sent metadata, so the placeholder is skipped.
    """
    image_data = str(data or "").strip()
    if not image_data:
        return False
    entry = {
        "data": image_data,
        "request_id": request_id or "",
    }
    if input_type:
        entry["input_type"] = input_type
    source_value = str(source or "").strip()
    if source_value:
        entry["source"] = source_value
    pending_user_images.append(entry)
    if len(pending_user_images) > PENDING_USER_IMAGES_MAX:
        del pending_user_images[:-PENDING_USER_IMAGES_MAX]
    return True


def _select_pending_user_images_for_turn(pending_user_images: list, request_id: object) -> list:
    turn_request_id = str(request_id or "")
    selected = []
    for raw in pending_user_images or []:
        if not isinstance(raw, dict):
            if turn_request_id:
                continue
            selected.append(raw)
            continue
        image_request_id = str(raw.get("request_id") or "")
        if image_request_id and image_request_id != turn_request_id:
            continue
        selected.append(raw)
    return selected


def _partition_pending_user_images_for_turn(
    pending_user_images: list,
    request_id: object,
    *,
    consume_untagged: bool = True,
) -> tuple[list, list]:
    turn_request_id = str(request_id or "")
    selected = []
    remaining = []
    for raw in pending_user_images or []:
        if not isinstance(raw, dict):
            if not consume_untagged:
                remaining.append(raw)
                continue
            if not turn_request_id:
                selected.append(raw)
            continue
        image_request_id = str(raw.get("request_id") or "")
        if image_request_id and image_request_id != turn_request_id:
            remaining.append(raw)
            continue
        if not image_request_id and not consume_untagged:
            remaining.append(raw)
            continue
        selected.append(raw)
    return selected, remaining


def _select_pending_user_images_for_session_end(pending_user_images: list, request_id: object) -> list:
    session_request_id = str(request_id or "")
    if not session_request_id:
        for raw in reversed(pending_user_images or []):
            if isinstance(raw, dict) and str(raw.get("request_id") or ""):
                session_request_id = str(raw.get("request_id") or "")
                break
    return _select_pending_user_images_for_turn(pending_user_images, session_request_id)


def _build_recent_analyze_messages(
    chat_history: list,
    pending_user_images: list,
    limit: int = 6,
    *,
    allow_attach_to_last_user: bool = False,
) -> list[dict]:
    recent: list[dict] = []
    last_user_idx: int | None = None
    last_user_source_idx: int | None = None
    slice_start = max(0, len(chat_history) - limit)

    for source_idx, item in enumerate(chat_history[-limit:], start=slice_start):
        if item.get('role') not in ['user', 'assistant']:
            continue
        try:
            txt = item['content'][0]['text'] if item.get('content') else ''
        except Exception:
            txt = ''
        txt = str(txt or '')
        if txt == '':
            continue
        recent_item = {'role': item.get('role'), 'content': txt}
        if item.get("source"):
            recent_item["source"] = item.get("source")
        if isinstance(item.get("metadata"), dict) and item.get("metadata"):
            recent_item["metadata"] = item.get("metadata").copy()
        recent.append(recent_item)
        if item.get('role') == 'user':
            last_user_idx = len(recent) - 1
            last_user_source_idx = source_idx

    attachments = _normalize_pending_user_attachments(pending_user_images)
    if attachments:
        if (
            not allow_attach_to_last_user
            or last_user_idx is None
            or last_user_source_idx is None
            or last_user_source_idx < slice_start
        ):
            recent.append({
                'role': 'user',
                'content': '',
                'attachments': attachments,
            })
        else:
            recent[last_user_idx]['attachments'] = attachments

    return [msg for msg in recent if msg.get('content') or msg.get('attachments')]


def _continue_held_turn(held: list[dict], recent: list[dict]) -> tuple[list[dict], list[dict]]:
    """Add what she went on to say to a turn whose check is held back.

    Returns the exchange to hold from now on and the messages to check. Images
    only come with the first part, so its user message stays. A session
    renewal clears the history: her words since then follow the held exchange,
    which itself stays as it was, since later parts repeat them.
    """
    def after_user(messages):
        return next((i for i in range(len(messages), 0, -1) if messages[i - 1].get("role") == "user"), 0)

    said_from = after_user(recent)
    if not said_from:
        return held, held + recent
    held = held[:after_user(held)] + recent[said_from:]
    return held, held


async def _safe_close(target) -> None:
    """Unified fallback for closing ws / session. We are already in the cleanup phase, so a failed close must not affect the rest of the flow."""
    if target is None:
        return
    try:
        await target.close()
    except Exception as e:
        logger.debug(f"_safe_close: ignored exception during close: {e}")


class _WSSlot:
    """Shared state for a single ws endpoint. Read/written by the main loop, reader, and maintainer.

    The main loop only reads ``ws`` / ``dead_event`` and marks them dead; it never calls
    ws_connect / close. The entire lifecycle is managed by :func:`_slot_maintainer` in a
    separate task.
    """
    __slots__ = ("name", "url", "lanlan_name", "ws_kwargs",
                 "ws", "session", "reader", "maintainer", "dead_event")

    def __init__(self, name: str, url: str, character_name: str, *, ws_kwargs=None):
        self.name = name
        self.url = url
        self.lanlan_name = character_name
        self.ws_kwargs = ws_kwargs or {}
        self.ws: aiohttp.ClientWebSocketResponse | None = None
        self.session: aiohttp.ClientSession | None = None
        self.reader: asyncio.Task | None = None
        self.maintainer: asyncio.Task | None = None
        self.dead_event = asyncio.Event()
        self.dead_event.set()  # Initially dead -> maintainer's first wait returns immediately, triggering initial connection.


def _mark_dead(slot: _WSSlot) -> None:
    """Mark the slot as disconnected. Idempotent. Called both when the main loop's send fails and when the reader detects a close."""
    slot.ws = None
    slot.dead_event.set()


async def _slot_reader(slot: _WSSlot, ws: aiohttp.ClientWebSocketResponse) -> None:
    """Read loop bound to a specific ws instance. Detects close → mark_dead wakes the maintainer.

    The ws is passed as a parameter instead of read from the slot, so that an old reader
    cannot mistakenly mark a new ws dead after the maintainer has already replaced
    slot.ws. Does not call mark_dead when actively cancelled by the maintainer.
    """
    try:
        while True:
            try:
                msg = await ws.receive(timeout=30)
                if msg.type in (aiohttp.WSMsgType.CLOSED, aiohttp.WSMsgType.ERROR):
                    break
            except asyncio.TimeoutError:
                pass
            except asyncio.CancelledError:
                return
    except Exception:
        pass
    # Mark dead only if slot.ws still references this socket, avoiding overwriting the maintainer's replacement.
    if slot.ws is ws:
        _mark_dead(slot)


async def _slot_maintainer(
    slot: _WSSlot,
    *,
    backoff_min: float = 0.25,
    backoff_max: float = 1.5,
) -> None:
    """Per-slot reconnect loop, event-driven + exponential backoff.

    Optional downstream sockets silently retry at the backoff_max cadence when
    absent, and the main sync loop is completely unaware.

    Cycle guarantee: each attempt = ``wait_for(ws_connect, timeout=backoff)``, so the
    cycle duration is clamped by backoff on both sides —
    - upper bound: connect hangs until timeout before failing, cycle ≈ backoff
    - lower bound: connect fails instantly (refused), sleep pads up to backoff, cycle = backoff

    backoff_max=1.5s means "worst case 1.5s polling". On Windows a bare ws_connect
    failure can take ~4s (TCP SYN timeout); without wait_for this guarantee would break.
    """
    backoff = backoff_min
    while True:
        await slot.dead_event.wait()

        # Clean old readers/sessions asynchronously without blocking reconnection.
        old_reader = slot.reader
        old_session = slot.session
        slot.reader = None
        slot.session = None
        if old_reader is not None:
            old_reader.cancel()
        if old_session is not None:
            close_task = asyncio.create_task(_safe_close(old_session))
            _session_close_tasks.add(close_task)
            close_task.add_done_callback(_session_close_tasks.discard)

        new_session = aiohttp.ClientSession()
        slot.session = new_session
        cycle_start = time.monotonic()
        try:
            new_ws = await asyncio.wait_for(
                new_session.ws_connect(slot.url, **slot.ws_kwargs),
                timeout=backoff,
            )
        except asyncio.CancelledError:
            raise
        except Exception as e:
            # Reap failed sessions in the background immediately to prevent lingering.
            close_task = asyncio.create_task(_safe_close(new_session))
            _session_close_tasks.add(close_task)
            close_task.add_done_callback(_session_close_tasks.discard)
            slot.session = None
            logger.debug(
                f"[{slot.lanlan_name}] {slot.name} ws_connect 失败: "
                f"{type(e).__name__}: {e} (backoff {backoff:.2f}s)"
            )
            # Maintain the backoff period: add sleep after millisecond-scale refused fast failures;
            # deadline timeouts need little/no sleep before retry.
            elapsed = time.monotonic() - cycle_start
            if elapsed < backoff:
                await asyncio.sleep(backoff - elapsed)
            backoff = min(backoff * 2, backoff_max)
            continue  # dead_event remains set, triggering immediate retry next round.

        # Ordering matters: install ws and clear dead_event before creating its reader;
        # otherwise reader mark_dead may occur before clear(), which erases the signal.
        slot.ws = new_ws
        slot.dead_event.clear()
        slot.reader = asyncio.create_task(
            _slot_reader(slot, new_ws),
            name=f"WSReader-{slot.name}-{slot.lanlan_name}",
        )
        backoff = backoff_min


async def _try_send_bytes(slot: _WSSlot | None, payload: bytes) -> bool:
    if slot is None:
        return False
    ws = slot.ws
    if ws is None:
        return False
    try:
        await ws.send_bytes(payload)
        return True
    except Exception:
        _mark_dead(slot)
        return False


async def _post_memory_server(
    endpoint: str,
    character_name: str,
    payload: list[dict],
    *,
    timeout_s: float,
    language: str | None = None,
    render_language: str | None = None,
    detailed: bool | None = None,
    summary_in_background: bool = False,
    boundary_id: str | None = None,
    recent_context: str | None = None,
) -> tuple[bool, str, dict]:
    """Post history payload to memory_server and treat only 2xx+valid JSON as success."""
    encoded_name = quote(character_name, safe="")
    url = f"http://127.0.0.1:{MEMORY_SERVER_PORT}/{endpoint}/{encoded_name}"

    client = memory_history_transport(endpoint, MEMORY_SERVER_PORT, get_internal_http_client)
    history = []
    for message in payload:
        if _PROACTIVE_HISTORY_PARTS in message:
            # Merge state belongs to the unsynced buffer, not the persisted history.
            message = message.copy()
            del message[_PROACTIVE_HISTORY_PARTS]
        history.append(message)
    request_payload = {
        "input_history": json.dumps(history, indent=2, ensure_ascii=False),
    }
    if detailed is not None:
        request_payload["detailed"] = detailed
    if summary_in_background:
        request_payload["summary_in_background"] = True
    if boundary_id:
        request_payload["boundary_id"] = boundary_id
    if recent_context:
        request_payload["recent_context"] = recent_context
    # Only a live explicit frontend/session locale is durable provenance.
    # A renderer locale is a request-local fallback, never a substitute for the
    # durable ``language`` field.  Keep the two wire fields mutually exclusive
    # so downstream persistence cannot mistake UI evidence for a preference.
    if is_supported_language_code(language):
        request_payload["language"] = language
    elif is_supported_language_code(render_language):
        request_payload["render_language"] = render_language
    response = await client.post(
        url,
        json=request_payload,
        timeout=timeout_s,
    )
    raw_body = response.text
    status_code = response.status_code

    if status_code < 200 or status_code >= 300:
        failure: dict = {"http_status": status_code}
        if status_code == 409:
            # Storage and publication guards run before the endpoint. Other conflicts
            # may follow an append, so never forward arbitrary rejection codes.
            try:
                refusal = json.loads(raw_body)
            except json.JSONDecodeError:
                refusal = None
            if isinstance(refusal, dict) and refusal.get("error_code") in _MEMORY_GUARD_CODES:
                failure["error_code"] = refusal["error_code"]
        return False, f"HTTP {status_code} (body_len={len(raw_body)})", failure

    try:
        result = json.loads(raw_body) if raw_body else {}
    except json.JSONDecodeError:
        return False, f"non-JSON response (body_len={len(raw_body)})", {}

    if not isinstance(result, dict):
        return False, f"unexpected response type: {type(result).__name__}", {}

    if result.get("status") == "error":
        return False, str(result.get("message", "unknown_error")), result

    return True, "", result


def _is_expected_memory_write_exception(exc: Exception) -> bool:
    return isinstance(exc, (asyncio.TimeoutError, aiohttp.ClientError, httpx.HTTPError, ConnectionError, OSError))


class _DeferredMemoryWrite(NamedTuple):
    endpoint: str
    payload: list
    options: dict
    on_failure: Callable[[str], None] | None = None


class _DeferredAvatarCache(NamedTuple):
    messages: list
    language: str | None
    render_language: str | None
    dedupe_key: str
    written_entry: dict | None
    prior_entry: dict | None


def _memory_write_failure_code(result: dict | Exception) -> str:
    # Request validation and routing refusals precede the append. A generic
    # error (including a late 409 or an index failure) can follow it.
    if isinstance(result, _MEMORY_PRE_SEND_ERRORS):
        return "MEMORY_WRITE_FAILED"
    if isinstance(result, dict) and (
        result.get("error_code") in _MEMORY_PRE_ADMISSION_CODES
        or result.get("http_status") in (400, 401, 403, 404, 405, 413, 415, 422)
    ):
        return "MEMORY_WRITE_FAILED"
    return "MEMORY_WRITE_UNKNOWN"


def _mark_memory_cache_success(character_name: str, scope: str, health_state: dict[str, bool]) -> None:
    if health_state.get(scope, False):
        logger.info(f"[{character_name}] {scope} 已恢复")
    health_state[scope] = False


def _mark_memory_cache_business_failure(
    character_name: str,
    scope: str,
    detail: str,
    health_state: dict[str, bool],
) -> None:
    was_unhealthy = health_state.get(scope, False)
    health_state[scope] = True
    if was_unhealthy:
        logger.debug(f"[{character_name}] {scope} 失败（持续）: {detail}")
    else:
        logger.debug(f"[{character_name}] {scope} 失败（进入失败状态）: {detail}")


def _mark_memory_cache_exception(
    character_name: str,
    scope: str,
    exc: Exception,
    health_state: dict[str, bool],
) -> None:
    was_unhealthy = health_state.get(scope, False)
    health_state[scope] = True
    reason = "网络层" if _is_expected_memory_write_exception(exc) else "未知类型"
    msg = f"[{character_name}] {scope} 异常（{reason}{'，持续' if was_unhealthy else '，进入异常状态'}）: {type(exc).__name__}: {exc}"
    if was_unhealthy:
        logger.debug(msg)
    elif reason == "未知类型":
        logger.warning(msg, exc_info=True)
    else:
        logger.warning(msg)


async def _complete_session_end_memory_barrier(message: dict, character_name: str) -> None:
    """Run an optional post-settlement callback and resolve its in-process ack.

    Language-preference changes attach this private control data to the ordinary
    ``session end`` queue item.  Running the callback here keeps it ordered after
    every older chat message and after the terminal memory-server write, while the
    future lets the caller avoid returning before the isolation step completes.
    """
    callback = message.get("_after_memory_settlement")
    completion = message.get("_memory_settlement_done")
    if not callable(callback):
        if isinstance(completion, asyncio.Future) and not completion.done():
            completion.set_result(None)
        return

    try:
        callback_result = callback()
        if inspect.isawaitable(callback_result):
            await callback_result
    except Exception as exc:
        logger.warning(
            "[%s] session-end post-settlement callback failed: %s: %s",
            character_name,
            type(exc).__name__,
            exc,
            exc_info=True,
        )
        if isinstance(completion, asyncio.Future) and not completion.done():
            completion.set_exception(exc)
    else:
        if isinstance(completion, asyncio.Future) and not completion.done():
            completion.set_result(None)


# How long a stopping connector waits for its queued memory writes (see run_sync_connector).
MEMORY_LANE_DRAIN_TIMEOUT_S = 1.5
# Bounded teardown budget for cancelled NekoPower-OFF local turn checks so they never
# crowd out memory_lane.join() inside the 3 s character-stop budget.
LOCAL_TURN_CHECK_DRAIN_TIMEOUT_S = 0.25
# Queued memory writes at which (and at each further multiple of which) a backlog warning is logged.
MEMORY_LANE_BACKLOG_WARN = 50


async def run_sync_connector(
    message_queue: asyncio.Queue,
    character_name,
    config=None,
    status_callback=None,
    user_language_provider=None,
    render_language_provider=None,
    tool_names_provider=None,
    agent_enabled_provider=None,
    conversation_id_provider=None,
    summary_alert_callback=None,
):
    """Async-native sync connector, running on the caller's main event loop.

    Architecture:
    - Main loop: blocks on ``await message_queue.get()`` for messages, updates
      in-memory conversation history, dispatches memory writes / turn checks,
      and forwards optional bullet-server snapshots via ``_try_send_bytes``.
      **The main loop never calls ws_connect / session.close / ws.close**, so
      an absent or disconnected external endpoint never blocks memory writes.
    - One :func:`_slot_maintainer` background task per enabled optional ws:
      woken by ``dead_event`` + exponential-backoff reconnect (0.25s → capped
      at 1.5s). Retries silently on failure without disturbing the main loop.
    - One :func:`_slot_reader` background task per live ws: detects server close →
      ``_mark_dead`` → wakes the maintainer.
    - The application-level heartbeat has been removed: aiohttp's underlying
      ``heartbeat=10`` ping/pong turns a dead connection into a ``CLOSED`` the reader
      can see within ~10s.

    Args:
        status_callback: optional ``Callable[[str], None]``. Runs on the main loop, so it
            may call ``asyncio.create_task(...)`` directly without
            ``run_coroutine_threadsafe``.
        user_language_provider: optional callable returning the live session locale.
        render_language_provider: optional callable returning the current renderer
            locale when the session has no explicit language preference.
        tool_names_provider: optional callable returning the session's registered
            tool names, used to cut tool calls a reply spoke as text
            (``normalize_assistant_text``) before it is stored.
    """
    chat_history: list = []
    default_config = {'bullet': True}
    if config is None:
        config = {}
    config = default_config | config

    def _current_user_language() -> str | None:
        if not callable(user_language_provider):
            return None
        try:
            selected = user_language_provider()
        except Exception as exc:
            logger.debug("[%s] session language provider failed: %s", character_name, exc)
            return None
        return selected if is_supported_language_code(selected) else None

    def _current_render_language() -> str | None:
        if not callable(render_language_provider):
            return None
        try:
            selected = render_language_provider()
        except Exception as exc:
            logger.debug("[%s] render language provider failed: %s", character_name, exc)
            return None
        return selected if is_supported_language_code(selected) else None

    def _is_agent_enabled() -> bool:
        if not callable(agent_enabled_provider):
            # Default True preserves legacy unit tests that run cross_server without a session manager.
            return True
        try:
            return bool(agent_enabled_provider())
        except Exception as exc:
            logger.debug("[%s] agent_enabled provider failed: %s", character_name, exc)
            return False

    def _current_conversation_id() -> str | None:
        if not callable(conversation_id_provider):
            return None
        try:
            cid = conversation_id_provider()
        except Exception as exc:
            logger.debug("[%s] conversation_id provider failed: %s", character_name, exc)
            return None
        return cid.strip() if isinstance(cid, str) and cid.strip() else None

    local_turn_check_task: asyncio.Task[Any] | None = None
    # Whether the in-flight local check was let in by the settings gate.
    local_turn_check_is_settings = False
    draining_local_turn_check_tasks: set[asyncio.Task[Any]] = set()

    def _cancel_local_turn_check() -> None:
        nonlocal local_turn_check_task
        task, local_turn_check_task = local_turn_check_task, None
        if task is not None and not task.done():
            draining_local_turn_check_tasks.add(task)
            task.cancel()

    def _start_local_self_settings_turn_check(
        messages: list[dict],
        *,
        conversation_id: str | None,
        language: str | None,
        settings_write_generation: int | None = None,
        user_turn_serial: int | None = None,
        toolkit_called: bool = False,
    ) -> bool:
        nonlocal local_turn_check_task, local_turn_check_is_settings
        turn = _turn_to_check(messages)
        if turn is None:
            return False
        user_text, reply_text, _has_attachments, source_ref = turn
        if not user_text.strip():
            return False
        from utils.turn_check import looks_like_builtin_request, looks_like_settings_request

        # The builtin side is looked at only when she did not call the
        # toolkit this turn: a call's own result already told her what happened.
        # Nor when her toolkit is not the built-in one: nothing would run it.
        builtin_serial = (
            user_turn_serial
            if _is_plain_int(user_turn_serial)
            and not toolkit_called
            and looks_like_builtin_request(user_text, reply_text)
            and _builtin_toolkit_available(character_name)
            else None
        )
        settings_candidate = looks_like_settings_request(user_text, reply_text)
        if builtin_serial is None and not settings_candidate:
            return False
        if (
            not settings_candidate
            and local_turn_check_is_settings
            and local_turn_check_task is not None
            and not local_turn_check_task.done()
        ):
            # A turn that only looks like something she can do herself does not
            # cut short an earlier settings check; its own check is skipped. An
            # earlier builtin-only check is superseded as usual (its follow-up
            # would be stale anyway once the user spoke again).
            return False
        # Only cancel an older in-flight local check when a new settings-like turn supersedes it
        # so polite chitchat turns ("thanks") never interrupt an in-flight settings check.
        _cancel_local_turn_check()

        resolved_write_gen = (
            settings_write_generation
            if isinstance(settings_write_generation, int) and not isinstance(settings_write_generation, bool)
            else _snapshot_settings_write_generation(character_name)
        )

        async def _runner() -> None:
            try:
                await _run_local_self_settings_turn_check(
                    character_name,
                    user_text=user_text,
                    reply_text=reply_text,
                    conversation_id=conversation_id,
                    language=language,
                    source_message_ref=source_ref,
                    initial_write_generation=resolved_write_gen,
                    builtin_turn_serial=builtin_serial,
                    # Only when the builtin gate alone let the turn in.
                    **({} if settings_candidate else {"settings_gate": False}),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("[%s] local self_settings turn check failed: %s", character_name, type(exc).__name__)

        with prompt_character(character_name):
            task = asyncio.create_task(_runner(), name=f"LocalSelfSettingsTurnCheck-{character_name}")
        local_turn_check_task = task
        local_turn_check_is_settings = settings_candidate

        def _clear_slot(done_task: asyncio.Task[Any]) -> None:
            nonlocal local_turn_check_task
            draining_local_turn_check_tasks.discard(done_task)
            if local_turn_check_task is done_task:
                local_turn_check_task = None
            if done_task.cancelled():
                return
            exc = done_task.exception()
            if exc is not None:
                logger.debug("[%s] local self_settings turn check raised: %s", character_name, type(exc).__name__)

        task.add_done_callback(_clear_slot)
        return True

    async def _check_ended_turn(
        messages: list[dict],
        *,
        conversation_id: str | None,
        language: str | None,
        settings_write_generation: int | None,
        user_turn_serial: int | None,
        toolkit_called: bool,
    ) -> None:
        if not _is_agent_enabled():
            _start_local_self_settings_turn_check(
                messages,
                conversation_id=conversation_id,
                language=language,
                settings_write_generation=settings_write_generation,
                user_turn_serial=user_turn_serial,
                toolkit_called=toolkit_called,
            )
            return
        _cancel_local_turn_check()
        sent = await _publish_turn_check_with_fallback(
            character_name=character_name,
            trigger="turn_end",
            messages=messages,
            conversation_id=conversation_id or uuid.uuid4().hex,
            language=language,
            settings_write_generation=settings_write_generation,
            # Only a turn without a toolkit call may get a builtin follow-up,
            # or a task filed for her put back into it.
            user_turn_serial=None if toolkit_called else user_turn_serial,
        )
        if sent:
            logger.debug(f"[{character_name}] turn check sent (turn_end), messages={len(messages)}")

    # The latest ended turn whose check was skipped because she acted. GPT-Live
    # may report afterwards that no action was offered ('turn check').
    skipped_turn_check: dict[str, Any] | None = None
    held_turn: list[dict] = []

    def _normalized_reply(text: str) -> str:
        tool_names = None
        if callable(tool_names_provider):
            try:
                tool_names = tool_names_provider()
            except Exception as exc:
                logger.debug("[%s] tool names provider failed: %s", character_name, exc)
        return normalize_assistant_text(text, tool_names)

    def _current_memory_languages() -> tuple[str | None, str | None]:
        """Snapshot mutually exclusive durable and render-only memory hints."""
        language = _current_user_language()
        if language is not None:
            return language, None
        return None, _current_render_language()

    def _current_analyze_language() -> str | None:
        """Use the visible locale for one analyzer request without persisting it."""
        language, render_language = _current_memory_languages()
        return language or render_language

    # Historical preservation: threaded code used ``if shutdown_event.is_set(): break`` to skip HTTP calls
    # to a shutting-down memory_server in subprocess mode. Async cancellation now raises
    # CancelledError naturally at awaits, making guards redundant. Replace uniformly with
    # always-False stubs to avoid mass reindentation. They are now dead code but retain correct
    # semantics by allowing normal paths; a later cleanup PR may remove them together.
    class _NeverShutdown:
        @staticmethod
        def is_set() -> bool:
            return False
    shutdown_event = _NeverShutdown()

    # WS slots: disabled config endpoints create no maintainer and cost nothing.
    bullet_slot: _WSSlot | None = None
    if config['bullet']:
        bullet_slot = _WSSlot(
            'bullet',
            f"wss://127.0.0.1:{COMMENTER_SERVER_PORT}/sync/{character_name}",
            character_name,
            ws_kwargs={'ssl': ssl._create_unverified_context()},
        )
    slots: list[_WSSlot] = [s for s in (bullet_slot,) if s is not None]
    for s in slots:
        s.maintainer = asyncio.create_task(
            _slot_maintainer(s),
            name=f"WSMaint-{s.name}-{character_name}",
        )

    user_input_cache = ''
    user_input_proof = None
    user_input_sources: set[str] = set()
    text_output_cache = ''  # character's current message.
    text_output_request_id = None
    text_output_proof = None
    # Raw originals use server-created identities and never normalized memory text.
    original_output = AssistantOriginalBuffer(tail_grace=LATE_TEXT_GRACE_SECONDS)
    current_turn = 'user'
    had_user_input_this_turn = False  # Whether the current turn has user input; False means proactive chat.
    # How much of chat_history had been through a turn end already. A session
    # that ends with a user message past this point was cut off mid-turn.
    turn_checked_history_len = 0
    current_turn_start_index = 0
    last_screen = None
    # A live screen / camera frame arrived, or the transcript said so, since
    # the last user line was recorded: that line is marked as said while sharing.
    user_input_live_vision = False
    # First non-empty static-catalog game seen while assembling the current user line.
    user_input_playing_game: dict[str, str] | None = None
    # When the last screen / camera frame came in (monotonic; 0.0 = none yet).
    user_input_live_frame_at = 0.0
    pending_user_images: list = []
    last_synced_index = 0  # Sync only new messages to memory at turn end so memory_browser updates correctly.
    avatar_interaction_memory_cache: dict[str, dict[str, int | str]] = {}
    memory_cache_health_state = {
        MEMORY_CACHE_SCOPE_AVATAR: False,
        MEMORY_CACHE_SCOPE_TURN_END: False,
    }

    # Memory-server writes run one at a time on this lane, in the order the loop produced them,
    # and the loop never waits for them (#3601): a hot-reset /settle or a slow /cache must
    # not hold up analyzer requests, bullet forwarding, or the next turn of a live conversation.
    memory_lane: asyncio.Queue = asyncio.Queue()
    recent_context = queue_recent_context(message_queue)
    # Undelivered caches, refused settlements and the turns held behind them
    # drain in delivery order with their original language and boundary.
    deferred_writes: deque[_DeferredMemoryWrite | _DeferredAvatarCache] = deque()
    # Avatar dedupe entries whose /cache failed while a later interaction already held the slot,
    # keyed by id (the tuple keeps the entry alive): {id(entry): (entry, its prior entry)}.
    avatar_unsaved_dedupe_entries: dict[int, tuple] = {}

    memory_lane_running: list = []  # The job the lane is executing, if any.

    async def _run_memory_lane():
        while True:
            job = await memory_lane.get()
            memory_lane_running[:] = [job]
            try:
                await job()
            except asyncio.CancelledError:
                raise
            except Exception as e:
                logger.error(f"[{character_name}] 记忆写入任务异常: {type(e).__name__}: {e}", exc_info=True)
            finally:
                memory_lane_running.clear()
                memory_lane.task_done()

    def _enqueue_memory_write(job) -> None:
        memory_lane.put_nowait(job)
        # The loop no longer slows down when the memory server does; say so once the backlog grows.
        backlog = memory_lane.qsize()
        if backlog >= MEMORY_LANE_BACKLOG_WARN and backlog % MEMORY_LANE_BACKLOG_WARN == 0:
            logger.warning(f"[{character_name}] 记忆写入积压 {backlog} 个，记忆服务可能响应缓慢")

    async def _resolve_memory_flush(done) -> None:
        await _drain_memory_writes()
        if isinstance(done, asyncio.Future) and not done.done():
            # A refused head stays queued even though this flush job finished.
            done.set_result(not deferred_writes)

    def _notify_session_write(code: str) -> None:
        if status_callback:
            try:
                status_callback(json.dumps({"code": code}))
            except Exception:
                pass  # A failed status push must not disrupt ordered writes.

    async def _forward_summary_alert(result: object) -> None:
        if not isinstance(result, dict):
            return
        raw_alerts = result.get("summary_alerts")
        if isinstance(raw_alerts, list):
            alerts = [item for item in raw_alerts if isinstance(item, dict)]
        else:
            single = result.get("summary_alert")
            alerts = [single] if isinstance(single, dict) else []

        raw_epoch = result.get("summary_alert_clear_epoch")
        resp_epoch = raw_epoch if (_is_plain_int(raw_epoch) and raw_epoch >= 0) else None
        resp_inst_raw = result.get("summary_alert_instance_id")
        resp_inst = str(resp_inst_raw).strip() if isinstance(resp_inst_raw, str) else ""

        from utils.memory_summary_alerts import RECOVERABLE_ALERT_CODES

        has_recoverable = any(
            isinstance(a.get("code"), str) and a["code"].strip() in RECOVERABLE_ALERT_CODES
            for a in alerts
        )
        if not has_recoverable:
            try:
                reconcile_split_process_recoverable_notices(resp_inst, resp_epoch)
            except Exception as clear_exc:
                # Best-effort withdrawal of stale prominent notices must not disrupt ordered writes.
                logger.debug("summary notice cleanup skipped: %s", clear_exc)
        elif resp_epoch is not None:
            try:
                # Even when a response carries recoverable alerts at a newer epoch,
                # advance max_clear_epoch and withdraw any older-epoch stranded notices
                # first so they are never trapped behind the bumped epoch tracker.
                if resp_inst:
                    reconcile_split_process_recoverable_notices(resp_inst, resp_epoch)
                else:
                    seen_insts = {
                        str(a.get("instance_id") or "").strip()
                        for a in alerts
                        if isinstance(a.get("instance_id"), str)
                    } or {""}
                    for a_inst in seen_insts:
                        reconcile_split_process_recoverable_notices(a_inst, resp_epoch)
            except Exception as clear_exc:
                logger.debug("summary notice pre-enqueue reconcile skipped: %s", clear_exc)

        failed_instances: set[str] = set()
        for alert in alerts:
            seq = alert.get("seq")
            code = alert.get("code")
            if not _is_plain_int(seq) or seq <= 0:
                continue
            if not isinstance(code, str) or not code.strip():
                continue
            code_str = code.strip()
            inst_raw = alert.get("instance_id")
            inst_key = str(inst_raw).strip() if isinstance(inst_raw, str) else ""
            if inst_key in failed_instances:
                continue
            is_recoverable = code_str in RECOVERABLE_ALERT_CODES
            epoch_lookup_key = inst_key or resp_inst
            with _split_process_alert_state_lock:
                max_seen_epoch = _split_process_max_clear_epoch_by_instance.get(epoch_lookup_key)
                seen_seq = _split_process_alert_seq_by_instance.get(inst_key, 0)
            if (
                is_recoverable
                and resp_epoch is not None
                and max_seen_epoch is not None
                and resp_epoch < max_seen_epoch
            ):
                # A newer clear_epoch already superseded this delayed recoverable alert;
                # skip it while still allowing historical hard-cap trim alerts through.
                continue
            if seq <= seen_seq:
                continue

            payload: dict[str, Any] = {"code": code_str}
            details = alert.get("details")
            details_dict = dict(details) if isinstance(details, dict) else {}
            if details_dict:
                payload["details"] = details_dict
            payload_str = json.dumps(payload, ensure_ascii=False)

            alert_cb = summary_alert_callback or status_callback
            delivered = False
            if alert_cb:
                try:
                    cb_result = alert_cb(payload_str)
                    if inspect.isawaitable(cb_result):
                        if isinstance(cb_result, asyncio.Future):
                            send_future: asyncio.Future[Any] = cb_result
                        elif inspect.iscoroutine(cb_result):
                            send_future = asyncio.ensure_future(cb_result)
                        else:
                            async def _await_cb(awaitable: Any) -> Any:
                                return await awaitable

                            send_future = asyncio.ensure_future(_await_cb(cb_result))
                        if isinstance(send_future, asyncio.Task):
                            _summary_alert_send_tasks.add(send_future)
                            send_future.add_done_callback(_on_summary_alert_send_done)
                        # Shield the in-flight send so a deadline miss never cancels a mid-frame
                        # WebSocket write, while bounding how long the memory lane can stall.
                        async with asyncio.timeout(_SUMMARY_ALERT_SEND_TIMEOUT_S):
                            cb_result = await asyncio.shield(send_future)
                    # A callback returning explicit False signals a disconnected socket / failed send.
                    delivered = cb_result is not False
                except asyncio.CancelledError:
                    raise
                except Exception:
                    delivered = False

            dropped_stale = False
            watermark_recorded = False
            if not delivered:
                try:
                    from main_logic.core.notices import (
                        enqueue_prominent_notice,
                        remove_prominent_notices_by_codes,
                    )
                    from utils.memory_summary_alerts import (
                        ALERT_FALLBACK_MESSAGES,
                        RECOVERABLE_PROMINENT_NOTICE_CODES,
                    )

                    with _split_process_alert_state_lock:
                        if is_recoverable and resp_epoch is not None:
                            latest_max_epoch = _split_process_max_clear_epoch_by_instance.get(
                                epoch_lookup_key
                            )
                            if latest_max_epoch is not None and resp_epoch < latest_max_epoch:
                                # Recovery or config-save reconciliation advanced clear_epoch
                                # while awaiting status_callback; drop this stale recoverable
                                # alert without enqueueing or advancing the watermark.
                                dropped_stale = True
                        if not dropped_stale and seq <= _split_process_alert_seq_by_instance.get(inst_key, 0):
                            # Another connector already delivered or enqueued this seq while
                            # we were awaiting status_callback; skip duplicate prominent enqueue.
                            delivered = True
                            watermark_recorded = True
                        elif not dropped_stale:
                            if is_recoverable:
                                enqueued_epoch = resp_epoch if resp_epoch is not None else -1
                                superseded_keys: list[str] = []
                                for tracked_inst, tracked_epoch in _split_process_enqueued_recoverable_epoch.items():
                                    if enqueued_epoch >= 0:
                                        if inst_key and tracked_inst and inst_key != tracked_inst:
                                            superseded_keys.append(tracked_inst)
                                        elif enqueued_epoch > tracked_epoch:
                                            superseded_keys.append(tracked_inst)
                                if superseded_keys:
                                    for key in superseded_keys:
                                        _split_process_enqueued_recoverable_epoch.pop(key, None)
                                    if not _split_process_enqueued_recoverable_epoch:
                                        remove_prominent_notices_by_codes(
                                            RECOVERABLE_PROMINENT_NOTICE_CODES
                                        )
                            enqueue_prominent_notice(
                                {
                                    "code": f"errors.{code_str}",
                                    "message": ALERT_FALLBACK_MESSAGES.get(code_str, ""),
                                    "details": details_dict,
                                },
                                deduplicate_by_code=True,
                            )
                            if is_recoverable:
                                enqueued_epoch = resp_epoch if resp_epoch is not None else -1
                                prev_epoch = _split_process_enqueued_recoverable_epoch.get(inst_key)
                                if prev_epoch is None or enqueued_epoch >= prev_epoch:
                                    _split_process_enqueued_recoverable_epoch[inst_key] = enqueued_epoch
                            if seq > _split_process_alert_seq_by_instance.get(inst_key, 0):
                                _split_process_alert_seq_by_instance[inst_key] = seq
                                while len(_split_process_alert_seq_by_instance) > 16:
                                    oldest_key = next(iter(_split_process_alert_seq_by_instance))
                                    del _split_process_alert_seq_by_instance[oldest_key]
                            delivered = True
                            watermark_recorded = True
                except Exception:
                    delivered = False

            if dropped_stale:
                continue

            if delivered:
                if not watermark_recorded:
                    with _split_process_alert_state_lock:
                        if seq > _split_process_alert_seq_by_instance.get(inst_key, 0):
                            _split_process_alert_seq_by_instance[inst_key] = seq
                            while len(_split_process_alert_seq_by_instance) > 16:
                                oldest_key = next(iter(_split_process_alert_seq_by_instance))
                                del _split_process_alert_seq_by_instance[oldest_key]
            else:
                # Stop processing later alerts for this instance in this batch so a subsequent
                # success cannot advance the single watermark past an undelivered seq.
                failed_instances.add(inst_key)

    def _discard_unsent_writes() -> None:
        while deferred_writes:
            write = deferred_writes.popleft()
            if isinstance(write, _DeferredAvatarCache):
                _finish_avatar_cache(write, failed=True)
            elif write.on_failure:
                write.on_failure("MEMORY_WRITE_FAILED")

    async def _finish_memory_barrier(message, successor: str | None) -> None:
        nonlocal recent_context
        if successor:
            # Even if preparing the terminal write raised, never carry the old
            # context across a reset. Retry old requests only before this job.
            _discard_unsent_writes()
            recent_context = successor
        await _complete_session_end_memory_barrier(message, character_name)

    def _take_memory_carry(messages, language, render_language) -> list:
        # Only a compatible trailing cache can join this write. Older turns
        # keep their own options and cannot jump across a settlement.
        if deferred_writes:
            previous = deferred_writes[-1]
            if (
                isinstance(previous, _DeferredMemoryWrite)
                and previous.endpoint == "cache"
                and previous.options["language"] == language
                and previous.options["render_language"] == render_language
            ):
                deferred_writes.pop()
                return previous.payload + messages
        return messages

    async def _drain_memory_writes() -> None:
        # Only the ordered memory lane calls this. Stop at the first refusal
        # instead of spinning while recent.json is still unavailable.
        while deferred_writes:
            write = deferred_writes[0]
            if isinstance(write, _DeferredAvatarCache):
                # A refused context read leaves this interaction unadmitted.
                # Keep it isolated and ahead of later turns until a retry.
                deferred_writes.popleft()
                if await _send_avatar_cache(write, defer_context_refusal=True):
                    deferred_writes.appendleft(write)
                    return
                continue
            endpoint, payload, options, on_failure = write
            if endpoint == "cache":
                retry = await _send_turn_cache(payload, **options)
                if retry:
                    return
                deferred_writes.popleft()
                continue
            try:
                ok, detail, result = await _post_memory_server(
                    endpoint, character_name, payload, recent_context=recent_context, **options,
                )
            except _MEMORY_PRE_SEND_ERRORS:
                return  # No request reached the server.
            except asyncio.CancelledError:
                # Shutdown interrupted an in-flight retry. Only subsequent
                # entries are known to be unsent when the lane is discarded.
                deferred_writes.popleft()
                if on_failure:
                    on_failure("MEMORY_WRITE_UNKNOWN")
                raise
            except Exception as exc:
                ok, detail, result = False, type(exc).__name__, {}
            if not ok and result.get("error_code") in _MEMORY_PRE_ADMISSION_CODES:
                return
            # Pending, a late index error or an ambiguous timeout may all
            # follow admission. A second append would duplicate the turn.
            deferred_writes.popleft()
            if ok:
                await _forward_summary_alert(result)
            else:
                logger.warning(f"[{character_name}] 记忆结算重试失败 ({endpoint}): {detail}")
                if on_failure:
                    on_failure(_memory_write_failure_code(result))

    async def _send_initial_settlement(endpoint, payload, options, on_failure):
        try:
            return await _post_memory_server(
                endpoint, character_name, payload, recent_context=recent_context, **options,
            )
        except asyncio.CancelledError:
            # Even a terminal /cache may have reached the server before shutdown.
            if on_failure:
                on_failure("MEMORY_WRITE_UNKNOWN")
            raise

    async def _post_settlement(endpoint, payload, *, on_failure=None, **options):
        if endpoint == "cache":  # The context-reset barrier forbids later replays.
            return await _send_initial_settlement(endpoint, payload, options, on_failure)
        try:
            await _drain_memory_writes()
        except asyncio.CancelledError:
            # The drain owns the earlier requests. This settlement has neither
            # started its own HTTP request nor joined the queue for cleanup.
            if on_failure:
                on_failure("MEMORY_WRITE_FAILED")
            raise
        if not deferred_writes:
            try:
                ok, detail, result = await _send_initial_settlement(endpoint, payload, options, on_failure)
            except _MEMORY_PRE_SEND_ERRORS:
                # No request reached the server. Even an empty /settle
                # must retain the language for the session's summary check.
                pass
            else:
                if ok or result.get("error_code") not in _MEMORY_PRE_ADMISSION_CODES:
                    if ok:
                        await _forward_summary_alert(result)
                    return ok, detail, result
        # An empty /settle still carries the session's language and summary check.
        deferred_writes.append(_DeferredMemoryWrite(endpoint, payload, options, on_failure))
        has_dialogue = any(isinstance(write, _DeferredMemoryWrite) and write.payload for write in deferred_writes)
        steps = ["recent"] if has_dialogue else ["settle"]
        return True, "", {"status": "pending", "pending_steps": steps}

    async def _cache_avatar_turn(messages, language, render_language, dedupe_key, written_entry, prior_entry):
        deferred_writes.append(_DeferredAvatarCache(
            messages, language, render_language, dedupe_key, written_entry, prior_entry,
        ))
        await _drain_memory_writes()

    async def _send_avatar_cache(write: _DeferredAvatarCache, *, defer_context_refusal: bool = False) -> bool:
        ok = False
        retry = False
        try:
            ok, err_detail, result = await _post_memory_server(
                "cache",
                character_name,
                write.messages,
                recent_context=recent_context,
                timeout_s=10.0,
                language=write.language,
                render_language=write.render_language,
            )
            if ok:
                _mark_memory_cache_success(
                    character_name,
                    MEMORY_CACHE_SCOPE_AVATAR,
                    memory_cache_health_state,
                )
            else:
                _mark_memory_cache_business_failure(
                    character_name,
                    MEMORY_CACHE_SCOPE_AVATAR,
                    err_detail,
                    memory_cache_health_state,
                )
                # Never replay an ambiguous write or carry it across a reset.
                retry = defer_context_refusal and result.get("error_code") == "recent_context_unavailable"
        except Exception as e:
            _mark_memory_cache_exception(
                character_name,
                MEMORY_CACHE_SCOPE_AVATAR,
                e,
                memory_cache_health_state,
            )
        finally:
            if not retry:
                _finish_avatar_cache(write, failed=not ok)
        return retry

    def _finish_avatar_cache(write: _DeferredAvatarCache, *, failed: bool):
        dedupe_key, written_entry, prior_entry = write.dedupe_key, write.written_entry, write.prior_entry
        if not dedupe_key or written_entry is None:
            return
        # The next interaction on this key captured written_entry as its prior; once this
        # write is final, nothing else can restore prior_entry through it.
        if not failed:
            avatar_unsaved_dedupe_entries.pop(id(prior_entry), None)
            return
        if avatar_interaction_memory_cache.get(dedupe_key) is not written_entry:
            # A later interaction owns the slot; if its write fails too, its rollback must
            # skip this unsaved entry rather than restore it. Records past the dedupe window
            # can no longer suppress anything and are dropped.
            now_ms = int(time.time() * 1000)
            for entry_id, (entry, _) in list(avatar_unsaved_dedupe_entries.items()):
                if now_ms - int(entry.get('ts', 0) or 0) >= AVATAR_INTERACTION_MEMORY_DEDUPE_WINDOW_MS:
                    del avatar_unsaved_dedupe_entries[entry_id]
            avatar_unsaved_dedupe_entries[id(written_entry)] = (written_entry, prior_entry)
            return
        restored = prior_entry
        while restored is not None and id(restored) in avatar_unsaved_dedupe_entries:
            restored = avatar_unsaved_dedupe_entries.pop(id(restored))[1]
        if restored is not None:
            avatar_interaction_memory_cache[dedupe_key] = restored
        else:
            avatar_interaction_memory_cache.pop(dedupe_key, None)

    async def _cache_turn_end(messages, language, render_language):
        # Combine an undelivered cache write with the next compatible
        # turn. Keep held turns separate while an older settlement is blocked.
        if len(deferred_writes) == 1:
            messages = _take_memory_carry(messages, language, render_language)
        deferred_writes.append(_DeferredMemoryWrite("cache", messages, {
            "language": language, "render_language": render_language,
        }))
        await _drain_memory_writes()

    async def _send_turn_cache(payload, language, render_language) -> bool:
        """Return whether the whole batch is safe to retry."""
        try:
            ok, err_detail, result = await _post_memory_server(
                "cache",
                character_name,
                payload,
                recent_context=recent_context,
                timeout_s=10.0,
                language=language,
                render_language=render_language,
            )
        except Exception as e:
            _mark_memory_cache_exception(
                character_name,
                MEMORY_CACHE_SCOPE_TURN_END,
                e,
                memory_cache_health_state,
            )
            # Reading the reply can fail after /cache has already appended the
            # turn. A replay, even on flush or shutdown, would assign a new UID.
            return isinstance(e, _MEMORY_PRE_SEND_ERRORS)
        if ok:
            _mark_memory_cache_success(
                character_name,
                MEMORY_CACHE_SCOPE_TURN_END,
                memory_cache_health_state,
            )
            return False
        _mark_memory_cache_business_failure(
            character_name,
            MEMORY_CACHE_SCOPE_TURN_END,
            err_detail,
            memory_cache_health_state,
        )
        # Only pre-admission refusals of this unkeyed, local endpoint are
        # replayable. Malformed replies and late errors are ambiguous too.
        return result.get("error_code") in _MEMORY_PRE_ADMISSION_CODES or result.get("http_status") in (409, 503)

    async def _settle_hot_reset(messages, language, render_language, boundary_id):
        # Hot-reset failures are logged without interrupting the live session.
        payload = _take_memory_carry(messages, language, render_language)
        # Unified /settle handles both non-empty and empty payloads; detailed=True keeps the 800-char hot-reset summary.
        endpoint = "settle"
        try:
            ok, err_detail, result = await _post_settlement(
                endpoint,
                payload,
                timeout_s=10.0,
                language=language,
                render_language=render_language,
                detailed=True,
                summary_in_background=True,
                boundary_id=boundary_id,
            )
            if not ok:
                logger.error(f"[{character_name}] 热重置记忆处理失败 ({endpoint}): {err_detail}")
            elif result.get("status") == "pending":
                logger.warning(f"[{character_name}] 热重置记忆等待补写 ({endpoint})")
            else:
                logger.info(f"[{character_name}] 热重置记忆已成功上传到 memory_server ({endpoint})")
        except RuntimeError as e:
            if "shutdown" in str(e).lower() or "closed" in str(e).lower():
                logger.info(f"[{character_name}] 进程正在关闭，{endpoint}请求已取消")
            else:
                logger.exception(f"[{character_name}] 调用 /{endpoint} API 失败: {type(e).__name__}: {e}")
        except Exception as e:
            logger.exception(f"[{character_name}] 调用 /{endpoint} API 失败: {type(e).__name__}: {e}")

    async def _settle_session_end(messages, is_context_reset_barrier, language, render_language):
        payload = _take_memory_carry(messages, language, render_language)
        # Ordinary session end always settles through unified /settle with detailed=False (500-char prompt).
        # The language-switch barrier authoritatively clears recent.json afterward, so skip
        # summaries destined for deletion; write only unsynced tails through lightweight /cache into
        # the time index/outbox. Without a tail, proceed directly to cleanup callbacks.
        if is_context_reset_barrier:
            # This is the last permitted write of the old context. Never
            # resurrect a refused turn after the isolation callback.
            if payload:
                # Let shutdown report this tail as unsent if an earlier batch
                # is cancelled. Once dequeued, the HTTP call owns its status.
                deferred_writes.append(_DeferredMemoryWrite("cache", payload, {
                    "language": language, "render_language": render_language,
                }, _notify_session_write))
            held = []
            while deferred_writes:
                write = deferred_writes[0]
                if isinstance(write, _DeferredAvatarCache):
                    # Avatars must keep their own cache and rollback semantics
                    # even when all earlier settlements become terminal writes.
                    if held:
                        await _send_session_end("cache", held, language, render_language)
                        held = []
                    deferred_writes.popleft()
                    await _send_avatar_cache(write)
                else:
                    deferred_writes.popleft()
                    held.extend(write.payload)
            payload = held
            endpoint = "cache" if payload else None
        else:
            endpoint = "settle"
        if endpoint is None:
            return
        await _send_session_end(endpoint, payload, language, render_language)

    async def _send_session_end(endpoint, payload, language, render_language):
        # Decide after folding in undelivered turns. An empty settlement
        # cannot fail to save text already accepted by a previous /cache.
        on_failure = _notify_session_write if payload else None
        options: dict = {
            "timeout_s": 10.0,
            "language": language,
            "render_language": render_language,
            "summary_in_background": endpoint != "cache",
        }
        if endpoint != "cache":
            options["detailed"] = False
        try:
            ok, err_detail, result = await _post_settlement(
                endpoint,
                payload,
                on_failure=on_failure,
                **options,
            )
        except Exception as e:
            ok, err_detail, result = False, f"{type(e).__name__}: {e}", e
        if not ok:
            logger.warning(f"[{character_name}] session end 记忆写入失败 ({endpoint}): {err_detail}")
            if on_failure:
                on_failure(_memory_write_failure_code(result))
        elif result.get("status") == "pending":
            steps = result.get("pending_steps")
            logger.warning(f"[{character_name}] session end 记忆等待补写 ({endpoint}): {steps}")
            # An earlier turn may still be pending even on an empty settlement.
            if isinstance(steps, list) and "recent" in steps:
                _notify_session_write("MEMORY_WRITE_PENDING")
        else:
            logger.info(f"[{character_name}] session end 记忆结算完成（{endpoint}），{len(payload)} 条消息")

    memory_lane_task = asyncio.create_task(
        _run_memory_lane(),
        name=f"MemoryLane-{character_name}",
    )

    try:
        while True:
            # Block awaiting messages. With none, the main loop stays silent because WS maintenance lives in _slot_maintainer,
            # eliminating periodic reconnect/heartbeat inspection wakeups.
            message = await message_queue.get()  # noqa: ASYNC_BLOCK — asyncio.Queue, not queue.Queue

            if message is not None:
                try:
                    if message["type"] == "json":
                        # Only treat assistant turn when it's an assistant reply frame
                        if message["data"].get("type") == WsEventType.ASSISTANT_RESPONSE:
                            if is_mirror_assistant_message(message["data"]):
                                logger.debug(
                                    "[%s] mirror assistant line skipped for ordinary memory: source=%s",
                                    character_name,
                                    (message["data"].get("metadata") or {}).get("source"),
                                )
                                continue
                            original_output.append(message["data"])
                            if current_turn == 'user':  # assistant new message starts
                                had_user_input_this_turn = bool(user_input_cache)
                                if user_input_cache:
                                    _append_user_input_cache_to_history(
                                        chat_history, user_input_cache, user_input_sources, user_input_proof,
                                        live_vision=user_input_live_vision,
                                        playing_game=user_input_playing_game,
                                    )
                                    user_input_cache = ''
                                user_input_live_vision = False
                                user_input_playing_game = None
                                current_turn = 'assistant'
                                text_output_request_id = message["data"].get("request_id")
                                current_turn_start_index = len(chat_history)
                                text_output_cache = datetime.now().strftime('[%Y%m%d %a %H:%M] ')
                                text_output_proof = message['data'].get('chat_original_source')
                                text_output_proof = dict(text_output_proof) if isinstance(text_output_proof, dict) else None

                                if bullet_slot is not None and bullet_slot.ws is not None:
                                    try:
                                        last_user = last_ai = None
                                        for i in chat_history[::-1]:
                                            if i["role"] == "user":
                                                last_user = i['content'][0]['text']
                                                break
                                        for i in chat_history[::-1]:
                                            if i["role"] == "assistant":
                                                last_ai = i['content'][0]['text']
                                                break

                                        message_data = {
                                            "user": last_user,
                                            "ai": last_ai,
                                            "screen": last_screen
                                        }
                                        binary_message = pickle.dumps(message_data)
                                        await _try_send_bytes(bullet_slot, binary_message)
                                    except Exception as e:
                                        logger.error(f"[{character_name}] Error when sending to commenter: {e}")

                            # Append assistant streaming text
                            try:
                                text_output_cache += message["data"].get("text", "")
                            except Exception:
                                pass

                    elif message["type"] == "user":  # Prepare transcription.
                        data = message["data"].get("data")
                        input_type = message["data"].get("input_type")
                        if input_type == "transcript": # Handle only audio for now; images still need recording later.
                            for source_value in _iter_source_values(message["data"].get("source")):
                                user_input_sources.add(source_value)
                            transcript_metadata = message["data"].get("metadata")
                            if isinstance(transcript_metadata, dict):
                                for source_value in _iter_source_values(transcript_metadata.get("source")):
                                    user_input_sources.add(source_value)
                                for source_value in _iter_source_values(transcript_metadata.get("sources")):
                                    user_input_sources.add(source_value)
                            if message["data"].get("live_vision") is True or _live_frame_recent(
                                user_input_live_frame_at, time.monotonic(),
                            ):
                                user_input_live_vision = True
                            if user_input_playing_game is None:
                                incoming_game = _normalize_playing_game_stamp(
                                    message["data"].get("playing_game"),
                                )
                                if incoming_game is not None:
                                    user_input_playing_game = incoming_game
                            if user_input_cache == '':
                                user_input_proof = message['data'].get('chat_original_source')
                            user_input_cache += data
                        elif input_type in MIRROR_USER_INPUT_TYPES:
                            # Mirror channel user inputs (e.g. text/voice that
                            # was hijacked into an external controller) are
                            # intentionally **never** flushed into chat_history
                            # as a UserMessage — the chat LLM did not "hear"
                            # them; they belong to the external controller's
                            # transcript log.
                            pass
                        elif input_type in _USER_IMAGE_INPUT_TYPES:
                            if input_type in {"screen", "camera"}:
                                last_screen = data
                                # Marks the lines said soon after it, not every
                                # later line until a reply happens to start.
                                user_input_live_frame_at = time.monotonic()
                            _append_pending_user_image(
                                pending_user_images,
                                data,
                                message["data"].get("request_id") or "",
                                input_type,
                                source=message["data"].get("source"),
                            )

                    elif message["type"] == "system":
                        try:
                            if message["data"] == "google disconnected":
                                original_output.discard()
                                if len(text_output_cache) > 0:
                                    chat_history.append({'role': 'system', 'content': [
                                        {'type': 'text', 'text': "网络错误，您已断开连接！"}]})
                                text_output_cache = ''
                                text_output_request_id = None
                                text_output_proof = None
                            
                            elif message["data"] == "response_discarded_clear":
                                original_output.discard()
                                logger.debug(f"[{character_name}] 收到 response_discarded_clear，清空当前输出缓存")
                                text_output_cache = ''
                                text_output_request_id = None
                                text_output_proof = None
                            
                            if message["data"] == "memory flush":
                                # A starting session waits until the writes queued before it are sent,
                                # so its /new_dialog reads them (#3601); see LifecycleMixin.
                                _enqueue_memory_write(functools.partial(
                                    _resolve_memory_flush, message.get("_memory_flush_done"),
                                ))

                            if message["data"] == "renew session":
                                # Check shutdown state.
                                if shutdown_event.is_set():
                                    logger.info(f"[{character_name}] 进程正在关闭，跳过renew session处理")
                                    break
                                # The existing reset persists completed/partial output at this boundary.
                                await original_output.finish(character_name)
                                
                                # First process unfinished user-input buffers, if any.
                                if user_input_cache:
                                    _append_user_input_cache_to_history(
                                        chat_history, user_input_cache, user_input_sources, user_input_proof,
                                        live_vision=user_input_live_vision,
                                        playing_game=user_input_playing_game,
                                    )
                                    user_input_cache = ''
                                user_input_live_vision = False
                                user_input_playing_game = None
                                
                                # Then process unfinished output buffers, if any.
                                current_turn = 'user'
                                text_output_cache = _normalized_reply(text_output_cache)
                                if len(text_output_cache) > 0:
                                    chat_history.append(
                                            _assistant_history_message(text_output_cache, text_output_proof))
                                text_output_cache = ''
                                text_output_request_id = None
                                text_output_proof = None
                                current_turn_start_index = len(chat_history)
                                # Merge unsynced consecutive proactive-chat messages.
                                merge_unsynced_tail_assistants(chat_history, last_synced_index)

                                # Recheck shutdown state.
                                if shutdown_event.is_set():
                                    logger.info(f"[{character_name}] 进程正在关闭，跳过memory_server请求")
                                    chat_history.clear()
                                    turn_checked_history_len = 0
                                    break
                                
                                # Settle only remaining messages, handing any summary off to the memory server.
                                remaining = chat_history[last_synced_index:]
                                logger.info(f"[{character_name}] 热重置：聊天历史 {len(chat_history)} 条，增量 {len(remaining)} 条")
                                _enqueue_memory_write(functools.partial(
                                    _settle_hot_reset, remaining, *_current_memory_languages(),
                                    boundary_id=message.get("boundary_id"),
                                ))
                                chat_history.clear()
                                turn_checked_history_len = 0
                                last_synced_index = 0

                            if message["data"] in ('turn end', 'turn end agent_callback'): # character's message ended.
                                is_agent_callback_turn_end = (message["data"] == 'turn end agent_callback')
                                # Backend labeling atomically binds meta to turn-end events, removing reliance on separate-channel
                                # pending_* state. Truncate game-only soccer dialogue here before
                                # unlabeled compatibility mirror text can enter ordinary chat_history.
                                turn_end_meta = message.get("meta") if isinstance(message, dict) else None
                                if not isinstance(turn_end_meta, dict):
                                    turn_end_meta = None
                                turn_request_id = message.get("request_id") if isinstance(message, dict) else None
                                was_assistant_turn = current_turn == 'assistant'
                                if is_mirror_turn_end_meta(turn_end_meta):
                                    # Mirror turn-end: mirror assistant messages
                                    # never enter ``text_output_cache`` (they
                                    # ``continue`` at line ~595), and mirror user
                                    # inputs never enter ``user_input_cache``
                                    # (policy A at line ~660), so we must NOT
                                    # touch user-side state — a pre-takeover real
                                    # user utterance is still legitimate and must
                                    # be flushed when the post-takeover assistant
                                    # turn arrives.
                                    #
                                    # BUT if takeover started mid-ordinary-
                                    # assistant turn, that turn becomes orphaned:
                                    # ``current_turn`` stays ``'assistant'`` and
                                    # ``text_output_cache`` holds partial text
                                    # from a turn that never completes.  Without
                                    # cleanup the next post-takeover real
                                    # ``assistant_response`` is treated as a
                                    # continuation, skipping the ``current_turn
                                    # == 'user'`` block that flushes
                                    # ``user_input_cache`` into chat_history → the
                                    # user's input is silently dropped.
                                    # So reset assistant-side state when the
                                    # current ordinary turn was in flight, leave
                                    # user-side alone.
                                    if was_assistant_turn:
                                        original_output.discard()
                                        text_output_cache = ''
                                        text_output_request_id = None
                                        text_output_proof = None
                                        current_turn = 'user'
                                        current_turn_start_index = len(chat_history)
                                        had_user_input_this_turn = False
                                    logger.debug("[%s] mirror turn end skipped for ordinary memory/analyzer", character_name)
                                    continue
                                # Snapshot write generation and conversation_id BEFORE awaiting original_output.finish()
                                # so concurrent writes or session switches during finish() never misbind the turn.
                                turn_settings_write_generation = _snapshot_settings_write_generation(character_name)
                                turn_conversation_id = _current_conversation_id()
                                # Terminal metadata excludes avatar/tool output before raw persistence.
                                await original_output.finish(
                                    character_name, message.get('chat_original_id'),
                                    excluded=bool(turn_end_meta and turn_end_meta.get('kind') == 'avatar_interaction'),
                                )
                                current_turn = 'user'
                                text_output_cache = _normalized_reply(text_output_cache)
                                if len(text_output_cache) > 0:
                                    chat_history.append(
                                        _assistant_history_message(
                                            text_output_cache,
                                            text_output_proof,
                                            system_push=is_agent_callback_turn_end,
                                            proactive_kind=_classify_proactive_kind_from_turn_end_msg(
                                                message
                                            ),
                                        )
                                    )
                                text_output_cache = ''
                                text_output_request_id = None
                                text_output_proof = None
                                user_input_live_vision = _live_vision_mark_after_turn_end(
                                    user_input_live_vision, user_input_cache,
                                )
                                user_input_playing_game = _playing_game_mark_after_turn_end(
                                    user_input_playing_game, user_input_cache,
                                )
                                # Only kind == 'avatar_interaction' enters isolation; otherwise process as
                                # proactive / normal.
                                # Core labels turn-end meta atomically and clears it if user input takes over avatar
                                # interactions. No had_user_input fallback is needed here, avoiding ordinary-path
                                # misclassification when user audio buffers happen to enqueue first.
                                is_avatar_interaction_turn = (
                                    turn_end_meta is not None
                                    and turn_end_meta.get("kind") == "avatar_interaction"
                                )
                                avatar_turn_start_index = min(current_turn_start_index, len(chat_history))
                                avatar_turn_slice = chat_history[avatar_turn_start_index:] if is_avatar_interaction_turn else []
                                avatar_turn_assistant_text = ''
                                if is_avatar_interaction_turn and avatar_turn_slice:
                                    avatar_turn_assistant_text = _extract_chat_item_text(avatar_turn_slice[-1]).strip()
                                # For proactive turns without user input, merge unsynced consecutive assistant messages without /cache writes.
                                if not had_user_input_this_turn and not is_avatar_interaction_turn:
                                    merge_unsynced_tail_assistants(chat_history, last_synced_index)
                                if is_avatar_interaction_turn:
                                    # Avatar tool turns are handled in an isolated
                                    # memory path so they never leak into analyzer
                                    # requests or later session-end bulk syncs.
                                    memory_note = str(turn_end_meta.get('memory_note') or '').strip()
                                    memory_dedupe_key = str(turn_end_meta.get('memory_dedupe_key') or '').strip()
                                    memory_dedupe_rank = turn_end_meta.get('memory_dedupe_rank', 1)
                                    # Snapshot dedupe slots first and roll back on /cache failure, preventing real interactions
                                    # in the next 8 s from being dropped as already recorded.
                                    dedupe_rollback_key = (memory_dedupe_key or memory_note).strip()
                                    dedupe_prior_entry = avatar_interaction_memory_cache.get(dedupe_rollback_key)
                                    should_persist_avatar_turn = (
                                        bool(avatar_turn_assistant_text)
                                        and _should_persist_avatar_interaction_memory(
                                            avatar_interaction_memory_cache,
                                            memory_note,
                                            memory_dedupe_key,
                                            memory_dedupe_rank,
                                        )
                                    )
                                    if should_persist_avatar_turn:
                                        avatar_memory_messages = [
                                            {'role': 'user', 'metadata': {'source': 'avatar_interaction'},
                                             'content': [{'type': 'text', 'text': memory_note}]},
                                            {'role': 'assistant', 'content': [{'type': 'text', 'text': avatar_turn_assistant_text}]},
                                        ]
                                        _enqueue_memory_write(functools.partial(
                                            _cache_avatar_turn,
                                            avatar_memory_messages,
                                            *_current_memory_languages(),
                                            dedupe_rollback_key,
                                            avatar_interaction_memory_cache.get(dedupe_rollback_key),
                                            dedupe_prior_entry,
                                        ))

                                    if avatar_turn_slice:
                                        del chat_history[avatar_turn_start_index:]
                                        if last_synced_index > len(chat_history):
                                            last_synced_index = len(chat_history)

                                    current_turn_start_index = len(chat_history)
                                    # The avatar branch's continue skips ordinary finally cleanup of pending_user_images;
                                    # leftover screenshots/camera frames would contaminate the next analyzer turn.
                                    pending_user_images = []
                                    continue
                                # Ask the agent process to check this turn: what she said against what was done.
                                # Not for a turn she started herself, not for the dedicated agent-callback
                                # channel (her words there are about a result she was just given), and not
                                # for a turn in which she called a tool that acts: then that tool's result
                                # is the one judgement of the turn.
                                acted_through_tools = bool(message.get("acted_through_tools")) if isinstance(message, dict) else False
                                # Which user turn this was, and whether she called the toolkit in it
                                # (main_logic.toolkit.turn_check holds a builtin verdict against them).
                                turn_user_serial = message.get("user_turn_serial") if isinstance(message, dict) else None
                                turn_toolkit_called = bool(message.get("toolkit_called")) if isinstance(message, dict) else False
                                if (
                                    skipped_turn_check is not None and message.get("check_held") is True
                                    and turn_user_serial == skipped_turn_check["user_turn_serial"]
                                ):
                                    # Still the reply whose check waits for a card. Only its next
                                    # caption clears this mark, and a breath or a laugh has none.
                                    had_user_input_this_turn = False
                                # The same reply can go on after a pause and end again. Only
                                # new input or an action settles the check held for it.
                                if not is_agent_callback_turn_end and (
                                    had_user_input_this_turn or acted_through_tools
                                ):
                                    skipped_turn_check = None
                                if not shutdown_event.is_set():
                                    selected_pending_user_images, remaining_pending_user_images = (
                                        _partition_pending_user_images_for_turn(
                                            pending_user_images,
                                            turn_request_id,
                                            consume_untagged=had_user_input_this_turn,
                                        )
                                    )
                                    try:
                                        # Build recent-message summaries and retain this turn's latest image attachments.
                                        recent = _build_recent_analyze_messages(
                                            chat_history,
                                            selected_pending_user_images,
                                            allow_attach_to_last_user=had_user_input_this_turn,
                                        )
                                        has_user = any(m.get('role') == 'user' for m in recent)
                                        latest_user_is_avatar_drop = _latest_user_message_has_source(
                                            recent,
                                            AVATAR_DROP_SOURCE,
                                        )
                                        logger.info(
                                            f"[{character_name}] turn_end analyze check: "
                                            f"history={len(chat_history)} recent={len(recent)} "
                                            f"has_user={has_user} had_input={had_user_input_this_turn} "
                                            f"agent_callback_turn={is_agent_callback_turn_end} "
                                            f"avatar_drop_turn={latest_user_is_avatar_drop}"
                                        )
                                        turn_check = {
                                            "messages": recent,
                                            "conversation_id": turn_conversation_id,
                                            "language": _current_analyze_language(),
                                            "settings_write_generation": turn_settings_write_generation,
                                            "user_turn_serial": turn_user_serial,
                                            "toolkit_called": turn_toolkit_called,
                                        }
                                        checkable = (
                                            recent
                                            and has_user
                                            and had_user_input_this_turn
                                            and not is_agent_callback_turn_end
                                        )
                                        if recent and has_user and latest_user_is_avatar_drop:
                                            logger.info(f"[{character_name}] turn check skipped (avatar_drop turn_end), messages={len(recent)}")
                                        elif checkable and not acted_through_tools:
                                            await _check_ended_turn(**turn_check)
                                        elif acted_through_tools:
                                            _cancel_local_turn_check()
                                            if checkable:
                                                skipped_turn_check, held_turn = turn_check, recent
                                        elif (
                                            skipped_turn_check is not None and recent
                                            and not is_agent_callback_turn_end
                                            and turn_user_serial == skipped_turn_check["user_turn_serial"]
                                        ):
                                            held_turn, skipped_turn_check["messages"] = (
                                                _continue_held_turn(held_turn, recent)
                                            )
                                            skipped_turn_check["toolkit_called"] |= turn_toolkit_called
                                    except asyncio.TimeoutError:
                                        logger.debug(f"[{character_name}] 发送轮次核对请求超时")
                                    except RuntimeError as e:
                                        if "shutdown" in str(e).lower() or "closed" in str(e).lower():
                                            logger.info(f"[{character_name}] 进程正在关闭，跳过轮次核对请求")
                                        else:
                                            logger.debug(f"[{character_name}] 发送轮次核对请求失败: {e}")
                                    except Exception as e:
                                        logger.debug(f"[{character_name}] 发送轮次核对请求失败: {e}")
                                    finally:
                                        pending_user_images = remaining_pending_user_images
                                turn_checked_history_len = len(chat_history)

                                # Lightweight turn-end cache: write recent history only, without LLM summarization/organization.
                                # Do not cache proactive chat; persist with the next ordinary turn after the user's response.
                                if had_user_input_this_turn and not shutdown_event.is_set() and last_synced_index < len(chat_history):
                                    # The memory lane retains undelivered turns in order.
                                    new_messages = chat_history[last_synced_index:]
                                    last_synced_index = len(chat_history)
                                    _enqueue_memory_write(functools.partial(
                                        _cache_turn_end, new_messages, *_current_memory_languages(),
                                    ))

                            elif message["data"] == 'turn check':
                                # The choice that held back this turn's check ended without a card.
                                skipped, skipped_turn_check = skipped_turn_check, None
                                if (
                                    skipped is not None
                                    and skipped["user_turn_serial"] == message.get("user_turn_serial")
                                    and not shutdown_event.is_set()
                                ):
                                    # Checked now. That reply may still end again without a caption.
                                    had_user_input_this_turn = False
                                    await _check_ended_turn(**skipped)

                            elif message["data"] == 'session end': # Current session ended.
                                skipped_turn_check = None
                                is_context_reset_barrier = callable(
                                    message.get("_after_memory_settlement")
                                )
                                # Skip network operations during shutdown.
                                if shutdown_event.is_set():
                                    logger.info(f"[{character_name}] 进程正在关闭，跳过session end处理")
                                    break
                                session_settings_write_generation = _snapshot_settings_write_generation(character_name)
                                session_conversation_id = _current_conversation_id()
                                await original_output.finish(character_name)
                                
                                # First process any unfinished user-input buffers.
                                if user_input_cache:
                                    _append_user_input_cache_to_history(
                                        chat_history, user_input_cache, user_input_sources, user_input_proof,
                                        live_vision=user_input_live_vision,
                                        playing_game=user_input_playing_game,
                                    )
                                    user_input_cache = ''
                                user_input_live_vision = False
                                user_input_playing_game = None
                                
                                # Then process any unfinished output buffers.
                                current_turn = 'user'
                                text_output_cache = _normalized_reply(text_output_cache)
                                if len(text_output_cache) > 0:
                                    chat_history.append(
                                        _assistant_history_message(text_output_cache, text_output_proof))
                                text_output_cache = ''
                                text_output_request_id = None
                                text_output_proof = None
                                current_turn_start_index = len(chat_history)
                                # Merge unsynced consecutive proactive-chat messages.
                                merge_unsynced_tail_assistants(chat_history, last_synced_index)

                                # A session that ends in the middle of a turn never gets that turn's
                                # turn end. If the user said something since the last one, the turn is
                                # checked here, as a turn end would have had it checked.
                                # Recheck shutdown state.
                                cut_off_start = min(turn_checked_history_len, len(chat_history))
                                cut_off_mid_turn = any(
                                    isinstance(item, dict) and item.get('role') == 'user'
                                    for item in chat_history[cut_off_start:]
                                )
                                turn_checked_history_len = len(chat_history)
                                if not shutdown_event.is_set():
                                    try:
                                        # Build recent-message summaries and retain this turn's latest image attachments.
                                        recent = _build_recent_analyze_messages(
                                            chat_history,
                                            _select_pending_user_images_for_session_end(
                                                pending_user_images,
                                                message.get("request_id"),
                                            ),
                                            allow_attach_to_last_user=had_user_input_this_turn,
                                        )
                                        has_user = any(m.get('role') == 'user' for m in recent)
                                        latest_user_is_avatar_drop = _latest_user_message_has_source(
                                            recent,
                                            AVATAR_DROP_SOURCE,
                                        )
                                        if recent and has_user and latest_user_is_avatar_drop:
                                            logger.info(f"[{character_name}] turn check skipped (avatar_drop session_end), messages={len(recent)}")
                                        elif message.get("acted_through_tools"):
                                            # She called a tool that acts in the turn that was cut
                                            # off. Its result was the judgement of that turn; checking
                                            # her words now could dispatch the same task again.
                                            _cancel_local_turn_check()
                                            logger.debug(f"[{character_name}] turn check skipped (acted through a tool before session end)")
                                        elif recent and has_user and cut_off_mid_turn:
                                            if _is_agent_enabled():
                                                _cancel_local_turn_check()
                                                sent = await _publish_turn_check_with_fallback(
                                                    character_name=character_name,
                                                    trigger="session_end",
                                                    messages=recent,
                                                    conversation_id=session_conversation_id or uuid.uuid4().hex,
                                                    language=_current_analyze_language(),
                                                    settings_write_generation=session_settings_write_generation,
                                                    user_turn_serial=(
                                                        None if message.get("toolkit_called") else message.get("user_turn_serial")
                                                    ),
                                                )
                                                if sent:
                                                    logger.debug(f"[{character_name}] turn check sent (session_end), messages={len(recent)}")
                                            else:
                                                _start_local_self_settings_turn_check(
                                                    recent,
                                                    conversation_id=session_conversation_id,
                                                    language=_current_analyze_language(),
                                                    settings_write_generation=session_settings_write_generation,
                                                    user_turn_serial=message.get("user_turn_serial"),
                                                    toolkit_called=bool(message.get("toolkit_called")),
                                                )
                                    except asyncio.TimeoutError:
                                        logger.debug(f"[{character_name}] 发送轮次核对请求超时 (session end)")
                                    except RuntimeError as e:
                                        if "shutdown" in str(e).lower() or "closed" in str(e).lower():
                                            logger.info(f"[{character_name}] 进程正在关闭，跳过轮次核对请求")
                                        else:
                                            logger.debug(f"[{character_name}] 发送轮次核对请求失败: {e} (session end)")
                                    except Exception as e:
                                        logger.debug(f"[{character_name}] 发送轮次核对请求失败: {e} (session end)")
                                    finally:
                                        pending_user_images = []
                                
                                # Recheck shutdown state.
                                if shutdown_event.is_set():
                                    logger.info(f"[{character_name}] 进程正在关闭，跳过 session end 收尾")
                                    chat_history.clear()
                                    turn_checked_history_len = 0
                                    last_synced_index = 0
                                    break
                                
                                remaining = chat_history[last_synced_index:]
                                logger.info(f"[{character_name}] 会话结束：聊天历史 {len(chat_history)} 条，增量 {len(remaining)} 条")
                                _enqueue_memory_write(functools.partial(
                                    _settle_session_end,
                                    remaining,
                                    is_context_reset_barrier,
                                    *_current_memory_languages(),
                                ))
                                chat_history.clear()
                                turn_checked_history_len = 0
                                last_synced_index = 0
                        except Exception as e:
                            logger.error(f"[{character_name}] System message error: {e}", exc_info=True)
                except Exception as e:
                    logger.error(f"[{character_name}] Message processing error: {e}", exc_info=True)
                finally:
                    is_memory_barrier = (
                        isinstance(message, dict)
                        and message.get("type") == "system"
                        and message.get("data") == "session end"
                        and (
                            callable(message.get("_after_memory_settlement"))
                            or isinstance(
                                message.get("_memory_settlement_done"),
                                asyncio.Future,
                            )
                        )
                    )
                    if is_memory_barrier:
                        # Even when terminal persistence failed unexpectedly, the
                        # old connector-local tail must not survive the isolation
                        # callback and leak into a later session.  Normal session
                        # ends already clear these fields in their success path;
                        # repeating the reset here makes the barrier fail closed.
                        chat_history.clear()
                        turn_checked_history_len = 0
                        last_synced_index = 0
                        user_input_cache = ''
                        user_input_playing_game = None
                        user_input_sources.clear()
                        text_output_cache = ''
                        text_output_request_id = None
                        text_output_proof = None
                        current_turn = 'user'
                        had_user_input_this_turn = False
                        current_turn_start_index = 0
                        pending_user_images = []
                        # The input queue has consumed the barrier. A restarted
                        # connector must inherit the next context even if this
                        # lane is cancelled before its terminal write finishes.
                        successor = None
                        if callable(message.get("_after_memory_settlement")):
                            successor = message.get("_next_recent_context") or next_recent_context()
                            message_queue._recent_context = successor
                        # Advance the running lane only behind the terminal write.
                        _enqueue_memory_write(functools.partial(_finish_memory_barrier, message, successor))

            # WS maintenance lives in independent _slot_maintainer tasks; the main loop no longer inspects it.

    except asyncio.CancelledError:
        raise
    finally:
        # Cancel any in-flight NekoPower-OFF local turn checks (active and draining) before tearing down.
        _cancel_local_turn_check()
        pending_local = [t for t in list(draining_local_turn_check_tasks) if not t.done()]
        if pending_local:
            _done_local, still_pending_local = await asyncio.wait(
                pending_local,
                timeout=LOCAL_TURN_CHECK_DRAIN_TIMEOUT_S,
            )
            if still_pending_local:
                logger.debug(
                    "[%s] %d local self_settings turn check task(s) did not finish within %.2fs drain budget",
                    character_name,
                    len(still_pending_local),
                    LOCAL_TURN_CHECK_DRAIN_TIMEOUT_S,
                )
        # Give queued writes (a session-end settlement, say) a bounded chance to go out. The
        # character stop path waits 3 s for this task, so leave room for the cleanup below; what
        # is still queued after that is dropped, and a pending barrier falls back to its caller's
        # timeout (_wait_for_session_end_memory_barrier).
        try:
            async with asyncio.timeout(MEMORY_LANE_DRAIN_TIMEOUT_S):
                await memory_lane.join()
                # Give refused settlements and every turn held behind them
                # one last attempt within the same bounded drain budget.
                await _drain_memory_writes()
        except asyncio.TimeoutError:
            logger.warning(
                f"[{character_name}] 连接器退出时记忆写入未完成，已放弃："
                f"执行中 {len(memory_lane_running)} 个，排队中 {memory_lane.qsize()} 个，"
                f"待补写 {len(deferred_writes)} 批"
            )
        finally:
            memory_lane_task.cancel()
            await asyncio.gather(memory_lane_task, return_exceptions=True)
            _discard_unsent_writes()
        # Completed replies may still wait out their late-transcript grace.
        try:
            await original_output.flush_terminated()
        except Exception:
            print("[chat-sync] original_save_failed")
        # Cleanup ordering: cancel maintainers/readers first to stop new connections/read loops,
        # then close existing sockets/sessions. Maintainers own session references; after cancellation,
        # retrieve them from slots and close together.
        for s in slots:
            if s.maintainer is not None:
                s.maintainer.cancel()
            if s.reader is not None:
                s.reader.cancel()

        bg_tasks = [t for s in slots for t in (s.maintainer, s.reader) if t is not None]
        if bg_tasks:
            await asyncio.gather(*bg_tasks, return_exceptions=True)

        await asyncio.gather(
            *(_safe_close(s.ws) for s in slots),
            *(_safe_close(s.session) for s in slots),
            return_exceptions=True,
        )
        # Do not call aclose_internal_http_client_current_loop() here.
        # Old subprocesses/dedicated threads owned their loops and per-loop cached HTTP clients,
        # requiring closure on exit. Now merged into the main loop, clients are shared with main code;
        # we do not own them and must not close them.
