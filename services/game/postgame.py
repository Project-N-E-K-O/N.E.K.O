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

"""Framework-free game postgame delivery and route-finalize domain service.

Sunk out of ``main_routers/game_router/postgame.py`` (Slice 2). Owns postgame
option normalization, postgame prompt/event builders, voice-lease release
predicates, delivery-guard serialization, speech cancellation, realtime/text
delivery orchestration, and route-exit finalization with injected runtime hooks.
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import re
import time
from typing import Any, Callable, Dict, Optional

from config.prompts.prompts_minigame_route import (
    get_game_postgame_context_labels,
    get_game_postgame_event_texts,
    get_game_postgame_realtime_nudge_labels,
)
from utils.game_log import (
    mark_game_session_debug_log_ended as _mark_game_session_debug_log_ended,
)
from utils.game_route_state import _game_route_states, _get_supersede_lock
from utils.language_utils import get_global_language_full, normalize_language_code
from utils.logger_config import get_module_logger

from .badminton_scores import _normalize_badminton_mode
from .common import (
    _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
    _log_game_debug_material,
    _normalize_short_text,
)
from .context import (
    _build_game_context_prompt_payload,
    _dialog_id_index,
    _dialog_memory_line,
    _extract_score_text,
    _format_ts,
    _game_context_signals_text,
    _game_dialog_item_allowed_for_memory,
    _normalize_game_context_organizer_state,
)

logger = get_module_logger(__name__, "Game")

_POSTGAME_SKIP_REASONS = {
    "heartbeat_timeout",
    "session_cleanup",
    "cleanup",
    "manual_return_to_start",
}

_POSTGAME_REALTIME_NUDGE_DELAYS = (1.5, 5.0, 9.0)
_POSTGAME_REALTIME_UNORGANIZED_LIMIT = 12
_postgame_nudge_tasks: set[asyncio.Task[Any]] = set()
_POSTGAME_REALTIME_UNORGANIZED_MAX_TOKENS = 1500

_GAME_SPEECH_CANCEL_SETTLE_SECONDS = 2.0
_POSTGAME_DELIVERY_LOCK_TIMEOUT_SECONDS = 5.0
# Covers one postgame LLM reply plus its TTS feed. Only a wedged provider
# should ever reach it; a healthy delivery finishes well inside this.
_POSTGAME_DELIVERY_BODY_TIMEOUT_SECONDS = 45.0


def _default_archive_prompt_language(archive: dict) -> str:
    """Resolve an archive's full prompt locale without router session state."""
    language = str(archive.get("user_language") or "").strip()
    if language:
        return normalize_language_code(language, format="full") or language
    return get_global_language_full()


def _default_archive_game_context_degraded(archive: dict) -> bool:
    """Return whether the archive's rolling context organizer is degraded."""
    organizer = _normalize_game_context_organizer_state(
        archive.get("game_context_organizer")
    )
    return archive.get("game_context_degraded") is True or organizer.get("degraded") is True


def _default_archive_score_text(archive: dict) -> str:
    """Format the archive's canonical result summary text."""
    return _extract_score_text({
        "finalScore": (
            archive.get("finalScore")
            if isinstance(archive.get("finalScore"), dict)
            else {}
        ),
        "last_state": (
            archive.get("last_state")
            if isinstance(archive.get("last_state"), dict)
            else {}
        ),
        "lanlan_name": archive.get("lanlan_name"),
    })


def _default_archive_last_user_text(archive: dict) -> str:
    """Return the latest memory-eligible user line from an archive."""
    dialogues = (
        archive.get("last_full_dialogues")
        if isinstance(archive.get("last_full_dialogues"), list)
        else []
    )
    for item in reversed(dialogues):
        if not isinstance(item, dict):
            continue
        if not _game_dialog_item_allowed_for_memory(item, archive):
            continue
        if item.get("type") == "user":
            text = str(item.get("text") or "").strip()
            if text:
                return text
    return ""


def _default_archive_last_assistant_line(archive: dict) -> str:
    """Return the latest memory-eligible assistant line from an archive."""
    dialogues = (
        archive.get("last_full_dialogues")
        if isinstance(archive.get("last_full_dialogues"), list)
        else []
    )
    for item in reversed(dialogues):
        if not isinstance(item, dict):
            continue
        if not _game_dialog_item_allowed_for_memory(item, archive):
            continue
        line = str(item.get("line") or item.get("result_line") or "").strip()
        if line:
            return line
    return ""


def _default_normalize_highlight_text(value: Any) -> str:
    text = str(value or "").strip()
    text = re.sub(r"\s+", " ", text)
    text = text.lstrip("-*•0123456789.、)） ").strip()
    return text


def _default_normalize_highlights(value: Any) -> dict:
    """Normalize a memory highlights payload into its canonical five keys."""
    if not isinstance(value, dict):
        return {
            "important_records": [],
            "important_game_events": [],
            "state_carryback": "",
            "postgame_tone": "",
            "memory_summary": "",
        }

    def collect(*keys: str) -> list[str]:
        raw = None
        for key in keys:
            if key in value:
                raw = value.get(key)
                break
        if isinstance(raw, str):
            raw_items = [raw]
        elif isinstance(raw, list):
            raw_items = raw
        else:
            raw_items = []
        items: list[str] = []
        seen: set[str] = set()
        for item in raw_items:
            text = _default_normalize_highlight_text(item)
            if not text or text in seen:
                continue
            seen.add(text)
            items.append(text)
            if len(items) >= 3:
                break
        return items

    def pick_text(*keys: str, max_chars: int = 180) -> str:
        for key in keys:
            if key not in value:
                continue
            text = _default_normalize_highlight_text(value.get(key))
            if text:
                return text[:max_chars]
        return ""

    return {
        "important_records": collect(
            "important_records",
            "important_interactions",
            "important_dialogues",
            "relationship_records",
        ),
        "important_game_events": collect(
            "important_game_events",
            "game_events",
            "character_game_events",
            "neko_game_events",
        ),
        "state_carryback": pick_text("state_carryback", "carryback", "postgame_carryback"),
        "postgame_tone": pick_text("postgame_tone", "tone", max_chars=80),
        "memory_summary": pick_text("memory_summary", "summary", max_chars=220),
    }


def _default_fallback_highlights(archive: dict) -> dict:
    """Build deterministic fallback highlights from recent archive records."""
    records: list[str] = []
    last_user = _default_archive_last_user_text(archive)
    last_assistant = _default_archive_last_assistant_line(archive)
    if last_user and last_assistant:
        records.append(f"{last_user} / {last_assistant}")
    elif last_user:
        records.append(last_user)
    elif last_assistant:
        records.append(last_assistant)
    return _default_normalize_highlights({"important_records": records})


def _postgame_replacement_route_active(
    source_state: Optional[dict],
    *,
    route_states: Optional[dict[Any, Any]] = None,
) -> bool:
    """Return whether another active game route now owns the same character."""
    if not isinstance(source_state, dict):
        return False
    if source_state.get("_sdk_route_superseded") is True:
        return True
    character_name = str(source_state.get("lanlan_name") or "")
    if not character_name:
        return False
    states_map = _game_route_states if route_states is None else route_states
    return any(
        candidate is not source_state
        and candidate.get("game_route_active") is True
        and str(candidate.get("lanlan_name") or "") == character_name
        for candidate in list(states_map.values())
    )


@asynccontextmanager
async def _postgame_delivery_guard(
    source_state: Optional[dict],
    *,
    lock_timeout_seconds: float = _POSTGAME_DELIVERY_LOCK_TIMEOUT_SECONDS,
    body_timeout_seconds: float = _POSTGAME_DELIVERY_BODY_TIMEOUT_SECONDS,
    get_supersede_lock_fn: Callable[[str], Any] = _get_supersede_lock,
    replacement_route_active_fn: Optional[Callable[[Optional[dict]], bool]] = None,
):
    """Serialize an irreversible postgame publish against route takeover."""
    if not isinstance(source_state, dict):
        yield True
        return
    character_name = str(source_state.get("lanlan_name") or "")
    if not character_name:
        yield True
        return
    # Two separate budgets on purpose. The short one bounds ACQUISITION: if a
    # peer already holds the character lock we give up quickly rather than
    # queueing. The long one bounds the caller's delivery body so a wedged
    # provider cannot pin the OUTER supersede lock (and therefore every
    # ``/route/start`` for this character) forever. Running the body under the
    # acquisition budget instead would kill an ordinary slow-but-healthy
    # postgame line — one LLM reply plus a TTS feed routinely exceeds 5s.
    is_replaced = replacement_route_active_fn or _postgame_replacement_route_active
    lock = get_supersede_lock_fn(character_name)
    async with asyncio.timeout(lock_timeout_seconds):
        await lock.acquire()
    try:
        async with asyncio.timeout(body_timeout_seconds):
            yield not is_replaced(source_state)
    finally:
        lock.release()


async def _cancel_route_game_speech_preloads(
    state: dict,
    *,
    settle_seconds: float = _GAME_SPEECH_CANCEL_SETTLE_SECONDS,
    log: Optional[logging.Logger] = None,
) -> None:
    """Cancel and drain the bounded preload tasks owned by this route."""
    active_log = log or logger
    raw_tasks = state.pop("_sdk_active_speech_preload_tasks", None)
    if not isinstance(raw_tasks, set):
        return
    current = asyncio.current_task()
    tasks = {
        task
        for task in raw_tasks
        if isinstance(task, asyncio.Task) and task is not current and not task.done()
    }
    raw_tasks.clear()
    if not tasks:
        return
    for task in tasks:
        task.cancel()
    done, pending = await asyncio.wait(
        tasks,
        timeout=settle_seconds,
    )
    for task in done:
        try:
            task.result()
        except (asyncio.CancelledError, Exception):
            pass
    if pending:
        active_log.warning(
            "⚠️ 游戏路由退出时有 %d 个语音预载任务未在上限内结束",
            len(pending),
        )


async def _cancel_route_game_speech(
    state: dict,
    mgr: Any,
    *,
    push_speech_cancel_fn: Optional[Callable[..., Any]] = None,
    settle_seconds: float = _GAME_SPEECH_CANCEL_SETTLE_SECONDS,
    log: Optional[logging.Logger] = None,
) -> None:
    """Cancel backend and browser audio owned by this route's latest speech."""
    active_log = log or logger
    task = state.pop("_sdk_active_speech_task", None)
    raw_correlations = state.pop("_sdk_active_speech_correlation_ids", None)
    correlation_ids = [
        cleaned
        for cleaned in (
            str(value or "").strip()[:128]
            for value in (raw_correlations if isinstance(raw_correlations, list) else [])
        )
        if cleaned
    ]
    if (
        isinstance(task, asyncio.Task)
        and not task.done()
        and task is not asyncio.current_task()
    ):
        task.cancel()
        done, _ = await asyncio.wait(
            {task},
            timeout=settle_seconds,
        )
        if task in done:
            try:
                task.result()
            except (asyncio.CancelledError, Exception):
                pass
        else:
            clear_pipeline = getattr(mgr, "_clear_tts_pipeline", None)
            if callable(clear_pipeline):
                try:
                    async with asyncio.timeout(settle_seconds):
                        await clear_pipeline()
                except (TimeoutError, asyncio.CancelledError, Exception) as exc:
                    active_log.warning("⚠️ 游戏路由退出时清理超时语音失败: %s", exc)
            active_log.warning("⚠️ 游戏路由退出时语音任务未在上限内结束")

    # Cancel every correlation this route handed out, newest first. A cache hit
    # resolves before its audio finishes playing, so more than one can still be
    # live in the browser; a cancel that does not match what is playing is
    # simply ignored there, so the extra sends are harmless.
    if callable(push_speech_cancel_fn):
        for correlation_id in reversed(correlation_ids):
            await push_speech_cancel_fn(
                mgr,
                character_name=str(state.get("lanlan_name") or ""),
                game_type=str(state.get("game_type") or ""),
                session_id=str(state.get("session_id") or ""),
                route_instance_id=str(state.get("_sdk_route_instance_id") or ""),
                speech_correlation_id=correlation_id,
            )


def _normalize_postgame_options(raw: Any, *, reason: str) -> dict:
    """Normalize one-shot postgame delivery options from the game-end request."""
    reason_text = str(reason or "").strip().lower()
    options = {
        "enabled": reason_text not in _POSTGAME_SKIP_REASONS,
        "mode": "auto",
        "trigger_voice": True,
        "include_last_dialogues": _DEFAULT_LAST_FULL_DIALOGUE_COUNT,
        "max_chars": 60,
        "min_idle_secs": 0.0,
        "force_on_skip_reason": False,
    }
    if raw is False:
        options["enabled"] = False
    elif isinstance(raw, dict):
        if "enabled" in raw:
            options["enabled"] = bool(raw.get("enabled"))
        mode = str(raw.get("mode") or "").strip().lower()
        if mode in {"auto", "realtime", "text", "off"}:
            options["mode"] = mode
        if options["mode"] == "off":
            options["enabled"] = False
        if "triggerVoice" in raw:
            options["trigger_voice"] = bool(raw.get("triggerVoice"))
        elif "trigger_voice" in raw:
            options["trigger_voice"] = bool(raw.get("trigger_voice"))
        if "forceOnSkipReason" in raw:
            options["force_on_skip_reason"] = bool(raw.get("forceOnSkipReason"))
        for source_key, target_key, low, high in (
            ("includeLastDialogues", "include_last_dialogues", 1, 50),
            ("maxChars", "max_chars", 20, 160),
        ):
            if source_key in raw:
                try:
                    options[target_key] = max(low, min(int(raw.get(source_key)), high))
                except (TypeError, ValueError):
                    pass
        if "minIdleSecs" in raw:
            try:
                options["min_idle_secs"] = max(0.0, min(float(raw.get("minIdleSecs")), 30.0))
            except (TypeError, ValueError):
                pass

    if reason_text in _POSTGAME_SKIP_REASONS and not options["force_on_skip_reason"]:
        options["enabled"] = False
    return options


def _postgame_last_signals(archive: dict) -> dict:
    """Extract the most recent user/assistant lines and control tags from an archive."""
    dialogues = (
        archive.get("last_full_dialogues")
        if isinstance(archive.get("last_full_dialogues"), list)
        else []
    )
    signals = {
        "last_user_text": "",
        "last_assistant_line": "",
        "final_mood": "",
        "final_difficulty": "",
    }
    for item in reversed(dialogues):
        if not isinstance(item, dict):
            continue
        if not signals["last_user_text"] and item.get("type") == "user":
            signals["last_user_text"] = str(item.get("text") or "").strip()
        if not signals["last_assistant_line"]:
            signals["last_assistant_line"] = str(
                item.get("line") or item.get("result_line") or ""
            ).strip()
        control = item.get("control") if isinstance(item.get("control"), dict) else {}
        if not signals["final_mood"] and control.get("mood"):
            signals["final_mood"] = str(control.get("mood") or "").strip()
        if not signals["final_difficulty"] and control.get("difficulty"):
            signals["final_difficulty"] = str(control.get("difficulty") or "").strip()
        if all(signals.values()):
            break
    return signals


def _archive_unorganized_dialogues(
    archive: dict,
    *,
    limit: int = _POSTGAME_REALTIME_UNORGANIZED_LIMIT,
) -> list[dict]:
    """Return the bounded tail of dialogues not yet rolled into organizer summaries."""
    dialogues = (
        archive.get("full_dialogues")
        if isinstance(archive.get("full_dialogues"), list)
        else []
    )
    dialogues = [item for item in dialogues if isinstance(item, dict)]
    if not dialogues:
        last_dialogues = (
            archive.get("last_full_dialogues")
            if isinstance(archive.get("last_full_dialogues"), list)
            else []
        )
        dialogues = [item for item in last_dialogues if isinstance(item, dict)]
    organizer = _normalize_game_context_organizer_state(
        archive.get("game_context_organizer")
    )
    last_idx = _dialog_id_index(dialogues, str(organizer.get("last_organized_id") or ""))
    pending = dialogues[last_idx + 1:] if last_idx >= 0 else dialogues
    return pending[-max(1, limit):]


def _append_token_limited_lines(
    lines: list[str],
    header: str,
    raw_lines: list[str],
    *,
    max_tokens: int,
) -> None:
    """Append the newest lines that fit inside ``max_tokens`` under ``header``."""
    from utils.tokenize import count_tokens, truncate_to_tokens

    if max_tokens <= 0:
        return

    kept: list[str] = []
    total_tokens = 0
    for raw in reversed(raw_lines):
        line = str(raw or "").strip()
        if not line:
            continue
        line_tokens = count_tokens(line)
        next_total = total_tokens + line_tokens
        if next_total > max_tokens:
            # Even the first (newest) line must respect the budget — a single
            # pasted/long dialogue entry would otherwise bypass the cap.
            if not kept:
                clipped = truncate_to_tokens(line, max_tokens)
                if clipped:
                    kept.insert(0, clipped)
            break
        kept.insert(0, line)
        total_tokens = next_total
    if kept:
        lines.append(header)
        lines.extend(kept)


def _build_game_postgame_context_text(
    archive: dict,
    *,
    archive_prompt_language_fn: Optional[Callable[[dict], str]] = None,
    archive_game_context_degraded_fn: Optional[Callable[[dict], bool]] = None,
    archive_score_text_fn: Optional[Callable[[dict], str]] = None,
    normalize_highlights_fn: Optional[Callable[[Any], dict]] = None,
    fallback_highlights_fn: Optional[Callable[[dict], dict]] = None,
    archive_last_user_text_fn: Optional[Callable[[dict], str]] = None,
    archive_last_assistant_line_fn: Optional[Callable[[dict], str]] = None,
) -> str:
    """Build compact postgame context for an active Realtime session.

    Reuses already-built game archive material only without triggering another
    LLM pass. All labels stay game-agnostic via ``prompts_minigame_route``.
    """
    _archive_prompt_language_resolver = (
        archive_prompt_language_fn or _default_archive_prompt_language
    )
    degraded_fn = archive_game_context_degraded_fn or _default_archive_game_context_degraded
    score_text_fn = archive_score_text_fn or _default_archive_score_text
    normalize_hl = normalize_highlights_fn or _default_normalize_highlights
    fallback_hl = fallback_highlights_fn or _default_fallback_highlights
    last_user_fn = archive_last_user_text_fn or _default_archive_last_user_text
    last_assistant_fn = archive_last_assistant_line_fn or _default_archive_last_assistant_line

    language = _archive_prompt_language_resolver(archive)
    labels = get_game_postgame_context_labels(language)
    degraded = degraded_fn(archive)
    score_text = score_text_fn(archive)
    highlights = normalize_hl(archive.get("memory_highlights"))
    if not any(
        (
            highlights["important_records"],
            highlights["important_game_events"],
            highlights["state_carryback"],
            highlights["postgame_tone"],
            highlights["memory_summary"],
        )
    ):
        highlights = normalize_hl(fallback_hl(archive))

    lines = [
        labels["header"],
        labels["description"],
        labels["usage"],
        labels["game"].format(game_type=archive.get("game_type") or "game"),
        labels["session"].format(session_id=archive.get("session_id") or "default"),
        labels["time"].format(
            start=_format_ts(archive.get("created_at")),
            end=_format_ts(archive.get("ended_at")),
        ),
    ]
    if score_text:
        lines.append(labels["official_result"].format(score_text=score_text))
    summary = str(archive.get("summary") or "").strip()
    if summary:
        lines.append(labels["summary"].format(summary=summary))
    lines.append(labels["result_rule"])

    if degraded:
        lines.append(labels["degraded"])
    else:
        if highlights["memory_summary"]:
            lines.append(labels["memory_summary"].format(value=highlights["memory_summary"]))
        if highlights["important_records"]:
            lines.append(labels["important_records"])
            lines.extend(f"- {item}" for item in highlights["important_records"])
        if highlights["important_game_events"]:
            lines.append(labels["important_game_events"])
            lines.extend(f"- {item}" for item in highlights["important_game_events"])
        if highlights["state_carryback"]:
            lines.append(labels["state_carryback"].format(value=highlights["state_carryback"]))
        if highlights["postgame_tone"]:
            lines.append(labels["postgame_tone"].format(value=highlights["postgame_tone"]))

        context_summary = _normalize_short_text(
            archive.get("game_context_summary"), max_chars=900
        )
        signals_text = _game_context_signals_text(archive.get("game_context_signals"))
        if context_summary:
            lines.append(labels["rolling_summary"].format(summary=context_summary))
        if signals_text:
            lines.append(labels["signals"])
            lines.append(signals_text)

    unorganized_lines = [
        f"- {_dialog_memory_line(item, language)}"
        for item in _archive_unorganized_dialogues(archive)
        if isinstance(item, dict)
    ]
    _append_token_limited_lines(
        lines,
        labels["unorganized_window"],
        unorganized_lines,
        max_tokens=_POSTGAME_REALTIME_UNORGANIZED_MAX_TOKENS,
    )

    last_user = last_user_fn(archive)
    last_assistant = last_assistant_fn(archive)
    if last_user:
        lines.append(labels["last_user"].format(text=last_user))
    if last_assistant:
        lines.append(labels["last_assistant"].format(text=last_assistant))

    lines.append(labels["reply_rule"])
    return "\n".join(line for line in lines if line is not None)


def _build_game_postgame_realtime_nudge_instruction(
    archive: dict,
    options: dict,
    *,
    archive_prompt_language_fn: Optional[Callable[[dict], str]] = None,
    archive_game_context_degraded_fn: Optional[Callable[[dict], bool]] = None,
    archive_score_text_fn: Optional[Callable[[dict], str]] = None,
    normalize_highlights_fn: Optional[Callable[[Any], dict]] = None,
) -> str:
    """Build the game-agnostic postgame Realtime nudge instruction."""
    _archive_prompt_language_resolver = (
        archive_prompt_language_fn or _default_archive_prompt_language
    )
    degraded_fn = archive_game_context_degraded_fn or _default_archive_game_context_degraded
    score_text_fn = archive_score_text_fn or _default_archive_score_text
    normalize_hl = normalize_highlights_fn or _default_normalize_highlights

    language = _archive_prompt_language_resolver(archive)
    labels = get_game_postgame_realtime_nudge_labels(language)
    signals = _postgame_last_signals(archive)
    max_chars = int(options.get("max_chars") or 60)
    degraded = degraded_fn(archive)
    lines = [
        labels["header"],
        labels["ended"],
        labels["no_ingame"],
    ]
    summary = str(archive.get("summary") or "").strip()
    if summary:
        lines.append(labels["summary"].format(summary=summary))
    score_text = score_text_fn(archive)
    if score_text:
        lines.append(labels["score"].format(score_text=score_text))
        lines.append(labels["score_rule"])
    if degraded:
        lines.append(labels["degraded"])
    if signals["last_user_text"]:
        lines.append(labels["last_user"].format(text=signals["last_user_text"]))
    if signals["last_assistant_line"]:
        lines.append(labels["last_assistant"].format(text=signals["last_assistant_line"]))
    highlights = normalize_hl(archive.get("memory_highlights"))
    if highlights["state_carryback"] and not degraded:
        lines.append(labels["state_carryback"].format(value=highlights["state_carryback"]))
    if highlights["postgame_tone"] and not degraded:
        lines.append(labels["postgame_tone"].format(value=highlights["postgame_tone"]))
    lines.append(labels["request"].format(max_chars=max_chars))
    return "\n".join(lines)


def _build_game_postgame_event(
    game_type: str,
    archive: dict,
    options: dict,
    *,
    archive_prompt_language_fn: Optional[Callable[[dict], str]] = None,
    archive_score_text_fn: Optional[Callable[[dict], str]] = None,
    normalize_highlights_fn: Optional[Callable[[Any], dict]] = None,
) -> dict:
    """Build the structured postgame chat event payload for text-bubble delivery."""
    _archive_prompt_language_resolver = (
        archive_prompt_language_fn or _default_archive_prompt_language
    )
    score_text_fn = archive_score_text_fn or _default_archive_score_text
    normalize_hl = normalize_highlights_fn or _default_normalize_highlights

    language = _archive_prompt_language_resolver(archive)
    texts = get_game_postgame_event_texts(language)
    dialogues = (
        archive.get("last_full_dialogues")
        if isinstance(archive.get("last_full_dialogues"), list)
        else []
    )
    include_count = int(
        options.get("include_last_dialogues") or _DEFAULT_LAST_FULL_DIALOGUE_COUNT
    )
    formatted_dialogues = [
        _dialog_memory_line(item, language)
        for item in dialogues[-include_count:]
        if isinstance(item, dict)
    ]
    signals = _postgame_last_signals(archive)
    current_state = (
        dict(archive.get("last_state") or {})
        if isinstance(archive.get("last_state"), dict)
        else {}
    )
    final_score = (
        archive.get("finalScore") if isinstance(archive.get("finalScore"), dict) else {}
    )
    if final_score:
        current_state["score"] = dict(final_score)
    return {
        "kind": "postgame",
        "lanlan_name": archive.get("lanlan_name") or "",
        "label": texts["label"],
        "gameType": game_type,
        "summary": archive.get("summary") or "",
        "scoreText": score_text_fn(archive),
        "finalScore": final_score,
        "lastDialogues": formatted_dialogues,
        "lastUserText": signals["last_user_text"],
        "lastAssistantLine": signals["last_assistant_line"],
        "finalMood": signals["final_mood"],
        "finalDifficulty": signals["final_difficulty"],
        "currentState": current_state,
        "preGameContext": (
            archive.get("preGameContext")
            if isinstance(archive.get("preGameContext"), dict)
            else {}
        ),
        "memoryHighlights": normalize_hl(archive.get("memory_highlights")),
        "request": texts["request"].format(max_chars=int(options.get("max_chars") or 60)),
    }


def _is_gemini_realtime_session(session: Any) -> bool:
    """Return whether ``session`` represents a Gemini Live realtime session."""
    return bool(getattr(session, "_is_gemini", False))


def _wake_summary_text(archive: dict) -> str:
    """Keep chat excerpts and instructions to speak out of the next handshake."""
    labels = get_game_postgame_context_labels(_default_archive_prompt_language(archive))
    game = _normalize_short_text(archive.get("game_type") or "game", max_chars=80)
    score = _normalize_short_text(_default_archive_score_text(archive), max_chars=120)
    summary = _normalize_short_text(archive.get("summary"), max_chars=320)
    lines = [labels["header"], labels["game"].format(game_type=game)]
    if score:
        lines.append(labels["official_result"].format(score_text=score))
    if summary:
        lines.append(labels["summary"].format(summary=summary))
    return "\n".join(lines)


def _postgame_context_request_id(archive: dict) -> Optional[str]:
    """Build the idempotency request ID for postgame realtime context injection."""
    game_type = str(archive.get("game_type") or "game").strip() or "game"
    session_id = str(archive.get("session_id") or "default").strip() or "default"
    ended_at = str(archive.get("ended_at") or "").strip()
    if not ended_at:
        return None
    return f"{game_type}:{session_id}:{ended_at}"


async def _run_postgame_realtime_nudge_task(
    mgr: Any,
    archive: dict,
    options: dict,
    delays: tuple[float, ...],
    *,
    expected_session: Any | None = None,
    source_state: Optional[dict] = None,
    build_nudge_instruction_fn: Optional[Callable[[dict, dict], str]] = None,
    delivery_guard_fn: Optional[Callable[[Optional[dict]], Any]] = None,
    active_realtime_session_fn: Optional[Callable[[Any], Any | None]] = None,
    log: Optional[logging.Logger] = None,
) -> None:
    """Retry triggering a postgame Realtime voice nudge over bounded delays."""
    active_log = log or logger
    build_instruction = (
        build_nudge_instruction_fn or _build_game_postgame_realtime_nudge_instruction
    )
    delivery_guard = delivery_guard_fn or _postgame_delivery_guard
    get_realtime_session = active_realtime_session_fn or (lambda _mgr: None)

    character_name = str(archive.get("lanlan_name") or "")
    instruction = build_instruction(archive, options)
    _log_game_debug_material(
        "postgame_realtime_nudge_instruction",
        instruction,
        game_type=str(archive.get("game_type") or ""),
        session_id=str(archive.get("session_id") or ""),
        character_name=character_name,
        source="game_end",
        log=active_log,
    )
    for attempt, delay in enumerate(delays, start=1):
        try:
            await asyncio.sleep(delay)
            async with delivery_guard(source_state) as may_deliver:
                if not may_deliver:
                    active_log.info(
                        "🎮 赛后 Realtime 主动搭话跳过: game=%s session=%s lanlan=%s attempt=%d reason=route_superseded",
                        archive.get("game_type"),
                        archive.get("session_id"),
                        character_name,
                        attempt,
                    )
                    return
                active_session = get_realtime_session(mgr)
                if not active_session:
                    active_log.info(
                        "🎮 赛后 Realtime 主动搭话跳过: game=%s session=%s lanlan=%s attempt=%d reason=no_active_realtime_session",
                        archive.get("game_type"),
                        archive.get("session_id"),
                        character_name,
                        attempt,
                    )
                    return
                if expected_session is not None and active_session is not expected_session:
                    active_log.info(
                        "🎮 赛后 Realtime 主动搭话跳过: game=%s session=%s lanlan=%s attempt=%d reason=realtime_session_changed",
                        archive.get("game_type"),
                        archive.get("session_id"),
                        character_name,
                        attempt,
                    )
                    return

                trigger = getattr(mgr, "trigger_voice_proactive_nudge", None)
                if not callable(trigger):
                    active_log.info(
                        "🎮 赛后 Realtime 主动搭话跳过: game=%s session=%s lanlan=%s attempt=%d reason=trigger_unavailable",
                        archive.get("game_type"),
                        archive.get("session_id"),
                        character_name,
                        attempt,
                    )
                    return

                delivered = bool(await trigger())
            active_log.info(
                "🎮 赛后 Realtime 主动搭话尝试: game=%s session=%s lanlan=%s attempt=%d delay=%.1fs delivered=%s",
                archive.get("game_type"),
                archive.get("session_id"),
                character_name,
                attempt,
                delay,
                delivered,
            )
            if delivered:
                return
        except asyncio.CancelledError:
            raise
        except TimeoutError:
            active_log.warning(
                "🎮 赛后 Realtime 主动搭话超时: game=%s session=%s lanlan=%s attempt=%d",
                archive.get("game_type"),
                archive.get("session_id"),
                character_name,
                attempt,
            )
            return
        except Exception as exc:
            active_log.warning(
                "🎮 赛后 Realtime 主动搭话异常: game=%s session=%s lanlan=%s attempt=%d err=%s",
                archive.get("game_type"),
                archive.get("session_id"),
                character_name,
                attempt,
                exc,
            )
    active_log.info(
        "🎮 赛后 Realtime 主动搭话放弃: game=%s session=%s lanlan=%s attempts=%d",
        archive.get("game_type"),
        archive.get("session_id"),
        character_name,
        len(delays),
    )


async def _deliver_postgame_to_realtime(
    mgr: Any,
    archive: dict,
    options: dict,
    *,
    source_state: Optional[dict] = None,
    active_realtime_session_fn: Optional[Callable[[Any], Any | None]] = None,
    is_gemini_realtime_session_fn: Optional[Callable[[Any], bool]] = None,
    build_context_text_fn: Optional[Callable[[dict], str]] = None,
    build_nudge_instruction_fn: Optional[Callable[[dict, dict], str]] = None,
    delivery_guard_fn: Optional[Callable[[Optional[dict]], Any]] = None,
    run_nudge_task_fn: Optional[Callable[..., Any]] = None,
    nudge_delays: Optional[tuple[float, ...]] = None,
    nudge_tasks: Optional[set[asyncio.Task[Any]]] = None,
    log: Optional[logging.Logger] = None,
) -> dict:
    """Deliver postgame continuity and optional voice nudge to an active Realtime session."""
    active_log = log or logger
    get_realtime_session = active_realtime_session_fn or (lambda _mgr: None)
    is_gemini_session = is_gemini_realtime_session_fn or _is_gemini_realtime_session
    build_context_text = build_context_text_fn or _build_game_postgame_context_text
    build_nudge_instruction = (
        build_nudge_instruction_fn or _build_game_postgame_realtime_nudge_instruction
    )
    delivery_guard = delivery_guard_fn or _postgame_delivery_guard
    effective_delays = (
        _POSTGAME_REALTIME_NUDGE_DELAYS if nudge_delays is None else nudge_delays
    )
    task_registry = _postgame_nudge_tasks if nudge_tasks is None else nudge_tasks

    session = get_realtime_session(mgr)
    if not session:
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "no_active_realtime_session",
        }

    text = build_context_text(archive)
    _log_game_debug_material(
        "postgame_realtime_context",
        text,
        game_type=str(archive.get("game_type") or ""),
        session_id=str(archive.get("session_id") or ""),
        character_name=str(archive.get("lanlan_name") or ""),
        source="game_end",
        log=active_log,
    )
    if get_realtime_session(mgr) is not session:
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "realtime_session_changed",
        }

    def deferred_guard():
        return delivery_guard(source_state)

    if is_gemini_session(session):
        # A parked Gemini connection cannot receive a silent update. Recheck
        # the source both when saving and when consuming this one-shot fact.
        if (getattr(session, "supports_activation_standby", False) is True
                and getattr(session, "waiting_for_voice_activation", False) is True):
            try:
                async with deferred_guard() as allowed:
                    if not allowed or get_realtime_session(mgr) is not session:
                        return {"ok": False, "mode": "realtime", "action": "skip",
                                "reason": "route_superseded" if not allowed else "realtime_session_changed"}
                    if session.waiting_for_voice_activation:
                        key = _postgame_context_request_id(archive)
                        if key and key == getattr(session, "last_wake_summary_id", None):
                            return {"ok": True, "mode": "realtime", "action": "skip",
                                    "reason": "context_deduped", "nudge_scheduled": False}
                        brief = _wake_summary_text(archive)
                        session.pending_wake_summary = (key, brief, deferred_guard)
                        return {"ok": True, "mode": "realtime", "action": "context",
                                "context_injected": False, "context_queued": True,
                                "nudge_scheduled": False, "reason": "pending_ready", "bytes": len(brief)}
            except TimeoutError:
                return {"ok": False, "mode": "realtime", "action": "skip",
                        "reason": "postgame_delivery_timeout"}
        instruction = build_nudge_instruction(archive, options)
        _log_game_debug_material(
            "postgame_realtime_nudge_instruction",
            instruction,
            game_type=str(archive.get("game_type") or ""),
            session_id=str(archive.get("session_id") or ""),
            character_name=str(archive.get("lanlan_name") or ""),
            source="game_end",
            log=active_log,
        )
        if not options.get("trigger_voice", True):
            return {
                "ok": True,
                "mode": "realtime",
                "action": "skip",
                "reason": "gemini_direct_response_disabled",
                "context_injected": False,
                "nudge_scheduled": False,
            }
        create_response = getattr(session, "create_response", None)
        if not callable(create_response):
            return {
                "ok": False,
                "mode": "realtime",
                "action": "skip",
                "reason": "gemini_create_response_unavailable",
            }
        try:
            async with delivery_guard(source_state) as may_deliver:
                if not may_deliver:
                    return {
                        "ok": True,
                        "mode": "realtime",
                        "action": "skip",
                        "reason": "route_superseded",
                    }
                if get_realtime_session(mgr) is not session:
                    return {
                        "ok": False,
                        "mode": "realtime",
                        "action": "skip",
                        "reason": "realtime_session_changed",
                    }
                await create_response(text + "\n\n" + instruction)
        except TimeoutError:
            active_log.warning(
                "🎮 赛后 Gemini Realtime 直接触发超时: game=%s session=%s lanlan=%s",
                archive.get("game_type"),
                archive.get("session_id"),
                archive.get("lanlan_name"),
            )
            return {
                "ok": False,
                "mode": "realtime",
                "action": "skip",
                "reason": "postgame_delivery_timeout",
            }
        except Exception as exc:
            active_log.warning(
                "🎮 赛后 Gemini Realtime 直接触发失败: game=%s session=%s lanlan=%s err=%s",
                archive.get("game_type"),
                archive.get("session_id"),
                archive.get("lanlan_name"),
                exc,
            )
            return {
                "ok": False,
                "mode": "realtime",
                "action": "skip",
                "reason": "gemini_direct_response_failed",
            }
        active_log.info(
            "🎮 赛后 Gemini Realtime 已直接触发: game=%s session=%s lanlan=%s bytes=%d",
            archive.get("game_type"),
            archive.get("session_id"),
            archive.get("lanlan_name"),
            len(text) + len(instruction),
        )
        return {
            "ok": True,
            "mode": "realtime",
            "action": "direct_response",
            "context_injected": True,
            "nudge_scheduled": False,
            "reason": "gemini_direct_response",
        }

    append_context = getattr(mgr, "append_context", None)
    if not callable(append_context):
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "context_method_unavailable",
        }
    postgame_request_id = _postgame_context_request_id(archive)
    try:
        async with delivery_guard(source_state) as may_deliver:
            if not may_deliver:
                return {
                    "ok": True,
                    "mode": "realtime",
                    "action": "skip",
                    "reason": "route_superseded",
                }
            if get_realtime_session(mgr) is not session:
                return {
                    "ok": False,
                    "mode": "realtime",
                    "action": "skip",
                    "reason": "realtime_session_changed",
                }
            append_result = await append_context(
                source="game.postgame",
                role="system",
                text=text,
                audience="model",
                timing="now",
                lifetime="current_session",
                request_id=postgame_request_id,
                ordering_key=postgame_request_id,
                deferred_guard=deferred_guard,
                metadata={
                    "game_route_activation_id": (source_state or {}).get("_route_activation_id"),
                    "game_type": archive.get("game_type"),
                    "lanlan_name": archive.get("lanlan_name"),
                    "kind": "postgame",
                },
            )
    except TimeoutError:
        active_log.warning(
            "🎮 赛后 Realtime 上下文注入超时: game=%s session=%s lanlan=%s",
            archive.get("game_type"),
            archive.get("session_id"),
            archive.get("lanlan_name"),
        )
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "postgame_delivery_timeout",
        }
    except Exception as exc:
        active_log.warning(
            "🎮 赛后 Realtime 上下文注入失败: game=%s session=%s lanlan=%s err=%s",
            archive.get("game_type"),
            archive.get("session_id"),
            archive.get("lanlan_name"),
            exc,
        )
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "context_inject_failed",
        }
    if not getattr(append_result, "appended", False) and not getattr(
        append_result, "deduped", False
    ):
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": getattr(append_result, "reason", None) or "context_inject_failed",
        }

    if getattr(append_result, "reason", None) == "context_superseded":
        return {
            "ok": True,
            "action": "skip",
            "mode": "realtime",
            "nudge_scheduled": False,
            "context_injected": False,
            "context_queued": False,
            "reason": "context_superseded",
        }

    if "pending_ready" in getattr(append_result, "targets", ()):
        return {
            "ok": True,
            "mode": "realtime",
            "action": "context",
            "context_injected": False,
            "context_queued": True,
            "nudge_scheduled": False,
            "reason": "pending_ready",
            "bytes": len(text),
        }

    active_log.info(
        "🎮 赛后 Realtime 上下文已注入: game=%s session=%s lanlan=%s bytes=%d",
        archive.get("game_type"),
        archive.get("session_id"),
        archive.get("lanlan_name"),
        len(text),
    )

    if get_realtime_session(mgr) is not session:
        return {
            "ok": True,
            "mode": "realtime",
            "action": "context",
            "context_injected": True,
            "nudge_scheduled": False,
            "nudge_reason": "realtime_session_changed",
            "reason": "realtime_session_changed",
            "bytes": len(text),
        }

    if getattr(append_result, "deduped", False):
        return {
            "ok": True,
            "mode": "realtime",
            "action": "context",
            "context_injected": True,
            "nudge_scheduled": False,
            "reason": "context_deduped",
        }

    nudge_scheduled = False
    nudge_reason = "disabled"
    if options.get("trigger_voice", True):
        trigger = getattr(mgr, "trigger_voice_proactive_nudge", None)
        if callable(trigger):
            if run_nudge_task_fn is not None:
                nudge_coro = run_nudge_task_fn(
                    mgr,
                    dict(archive),
                    dict(options),
                    effective_delays,
                    expected_session=session,
                    source_state=source_state,
                )
            else:
                nudge_coro = _run_postgame_realtime_nudge_task(
                    mgr,
                    dict(archive),
                    dict(options),
                    effective_delays,
                    expected_session=session,
                    source_state=source_state,
                    build_nudge_instruction_fn=build_nudge_instruction,
                    delivery_guard_fn=delivery_guard,
                    active_realtime_session_fn=get_realtime_session,
                    log=active_log,
                )
            nudge_task = asyncio.create_task(nudge_coro)
            task_registry.add(nudge_task)
            nudge_task.add_done_callback(task_registry.discard)
            nudge_scheduled = True
            nudge_reason = "scheduled"
            active_log.info(
                "🎮 赛后 Realtime 主动搭话已安排: game=%s session=%s lanlan=%s delays=%s",
                archive.get("game_type"),
                archive.get("session_id"),
                archive.get("lanlan_name"),
                ",".join(f"{d:.1f}s" for d in effective_delays),
            )
        else:
            nudge_reason = "trigger_unavailable"

    return {
        "ok": True,
        "mode": "realtime",
        "action": "nudge_scheduled" if nudge_scheduled else "context_only",
        "context_injected": True,
        "nudge_scheduled": nudge_scheduled,
        "nudge_reason": nudge_reason,
        "bytes": len(text),
    }


async def _deliver_postgame_text_bubble(
    game_type: str,
    session_id: str,
    mgr: Any,
    archive: dict,
    options: dict,
    *,
    postgame_snapshot: Optional[dict] = None,
    source_state: Optional[dict] = None,
    active_realtime_session_fn: Optional[Callable[[Any], Any | None]] = None,
    build_postgame_event_fn: Optional[Callable[[str, dict, dict], dict]] = None,
    delivery_guard_fn: Optional[Callable[[Optional[dict]], Any]] = None,
    run_game_chat_fn: Optional[Callable[..., Any]] = None,
    archive_prompt_language_fn: Optional[Callable[[dict], str]] = None,
    fire_proactive_phase2_fn: Optional[Callable[[Any], Any]] = None,
    fire_proactive_done_fn: Optional[Callable[[Any], Any]] = None,
    game_session_key_fn: Optional[Callable[[str, str, str], Any]] = None,
    game_sessions: Optional[dict[Any, Any]] = None,
    game_session_create_locks: Optional[dict[Any, Any]] = None,
    log: Optional[logging.Logger] = None,
) -> dict:
    """Deliver a one-shot postgame remark via the text-chat proactive bubble path."""
    active_log = log or logger
    get_realtime_session = active_realtime_session_fn or (lambda _mgr: None)
    build_event = build_postgame_event_fn or _build_game_postgame_event
    delivery_guard = delivery_guard_fn or _postgame_delivery_guard
    _archive_prompt_language_resolver = (
        archive_prompt_language_fn or _default_archive_prompt_language
    )

    if not mgr:
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "no_session_manager",
        }
    if get_realtime_session(mgr):
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "active_realtime_session",
        }

    prepare = getattr(mgr, "prepare_proactive_delivery", None)
    finish = getattr(mgr, "finish_proactive_delivery", None)
    if not callable(prepare) or not callable(finish):
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "text_delivery_unavailable",
        }
    if not callable(run_game_chat_fn):
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "deliver_failed",
        }

    try:
        prepared = await prepare(min_idle_secs=float(options.get("min_idle_secs") or 0.0))
    except TimeoutError:
        active_log.warning(
            "🎮 赛后文本气泡投递超时: game=%s session=%s lanlan=%s",
            game_type,
            session_id,
            archive.get("lanlan_name"),
        )
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "postgame_delivery_timeout",
        }
    except Exception as exc:
        active_log.warning(
            "🎮 赛后文本气泡准备失败: game=%s session=%s lanlan=%s err=%s",
            game_type,
            session_id,
            archive.get("lanlan_name"),
            exc,
        )
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "prepare_failed",
        }
    if not prepared:
        return {
            "ok": True,
            "mode": "text",
            "action": "pass",
            "reason": "condition_not_met",
        }

    proactive_sid = getattr(mgr, "current_speech_id", None)
    state_machine = getattr(mgr, "state", None)
    # Pre-allocated out-dict captures the postgame entry/cache key as soon as
    # ``run_game_chat_fn`` builds the entry so the ``finally`` block closes it
    # on every termination path, including ``asyncio.CancelledError``.
    postgame_meta: Dict[str, Any] = {}
    postgame_entry: Optional[dict] = None
    postgame_cache_session_id: Optional[str] = None
    try:
        if callable(fire_proactive_phase2_fn):
            await fire_proactive_phase2_fn(state_machine)

        event = build_event(game_type, archive, options)
        _log_game_debug_material(
            "postgame_text_event",
            event,
            game_type=game_type,
            session_id=session_id,
            character_name=str(archive.get("lanlan_name") or ""),
            source="game_end",
            log=active_log,
        )
        llm_result = await run_game_chat_fn(
            game_type,
            session_id,
            event,
            allow_postgame=True,
            postgame_snapshot=postgame_snapshot,
            postgame_meta_out=postgame_meta,
            prompt_locale=_archive_prompt_language_resolver(archive),
        )
        if isinstance(llm_result, dict):
            postgame_entry = llm_result.get("_postgame_entry")
            postgame_cache_session_id = llm_result.get("_postgame_cache_session_id")
        line = str(llm_result.get("line") or "").strip()
        if not line:
            return {
                "ok": True,
                "mode": "text",
                "action": "pass",
                "reason": llm_result.get("error") or "empty_line",
                "llm_source": llm_result.get("llm_source") or {},
            }

        async with delivery_guard(source_state) as may_deliver:
            if not may_deliver:
                return {
                    "ok": True,
                    "mode": "text",
                    "action": "skip",
                    "reason": "route_superseded",
                    "llm_source": llm_result.get("llm_source") or {},
                }
            tts_fed = False
            feed_tts = getattr(mgr, "feed_tts_chunk", None)
            if callable(feed_tts):
                try:
                    await feed_tts(line, expected_speech_id=proactive_sid)
                    tts_fed = True
                except Exception as exc:
                    active_log.warning(
                        "🎮 赛后文本气泡 TTS 投喂失败: game=%s session=%s lanlan=%s err=%s",
                        game_type,
                        session_id,
                        archive.get("lanlan_name"),
                        exc,
                    )

            committed = bool(await finish(line, expected_speech_id=proactive_sid))
            return {
                "ok": committed,
                "mode": "text",
                "action": "chat" if committed else "pass",
                "reason": "delivered" if committed else "user_took_over",
                "line": line,
                "turn_id": proactive_sid,
                "tts_fed": tts_fed,
                "llm_source": llm_result.get("llm_source") or {},
            }
    except TimeoutError:
        active_log.warning(
            "🎮 赛后文本气泡投递超时: game=%s session=%s lanlan=%s",
            game_type,
            session_id,
            archive.get("lanlan_name"),
        )
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "postgame_delivery_timeout",
        }
    except Exception as exc:
        active_log.warning(
            "🎮 赛后文本气泡投递失败: game=%s session=%s lanlan=%s err=%s",
            game_type,
            session_id,
            archive.get("lanlan_name"),
            exc,
        )
        return {
            "ok": False,
            "mode": "text",
            "action": "skip",
            "reason": "deliver_failed",
        }
    finally:
        try:
            if callable(fire_proactive_done_fn):
                await fire_proactive_done_fn(state_machine)
        except Exception as exc:
            active_log.debug("🎮 赛后文本气泡状态机收尾失败: %s", exc, exc_info=True)
        if postgame_entry is None:
            postgame_entry = postgame_meta.get("_postgame_entry")
            postgame_cache_session_id = postgame_meta.get("_postgame_cache_session_id")
        if postgame_entry is not None:
            postgame_character = str(
                postgame_entry.get("lanlan_name") or archive.get("lanlan_name") or ""
            )
            cache_session_id = postgame_cache_session_id or session_id
            if callable(game_session_key_fn) and game_sessions is not None:
                try:
                    key = game_session_key_fn(
                        postgame_character, game_type, cache_session_id
                    )
                    cached = game_sessions.get(key)
                    if cached is postgame_entry:
                        game_sessions.pop(key, None)
                        if game_session_create_locks is not None:
                            game_session_create_locks.pop(key, None)
                except Exception as exc:
                    active_log.debug(
                        "🎮 赛后文本气泡 cache 清理失败: game=%s session=%s err=%s",
                        game_type,
                        session_id,
                        exc,
                        exc_info=True,
                    )
            postgame_session = postgame_entry.get("session")
            if postgame_session is not None:
                try:
                    await postgame_session.close()
                except Exception as exc:
                    active_log.debug(
                        "🎮 赛后文本气泡 session 清理失败: game=%s session=%s err=%s",
                        game_type,
                        session_id,
                        exc,
                        exc_info=True,
                    )


async def _deliver_game_postgame(
    game_type: str,
    session_id: str,
    character_name: str,
    archive: dict,
    options: dict,
    *,
    postgame_snapshot: Optional[dict] = None,
    source_state: Optional[dict] = None,
    session_manager_getter: Optional[Callable[[], Any]] = None,
    active_realtime_session_fn: Optional[Callable[[Any], Any | None]] = None,
    deliver_realtime_fn: Optional[Callable[..., Any]] = None,
    deliver_text_bubble_fn: Optional[Callable[..., Any]] = None,
) -> dict:
    """Route one-shot postgame delivery to either the Realtime or text-bubble path."""
    if not options.get("enabled", True):
        return {"ok": True, "action": "skip", "reason": "disabled"}
    session_managers = session_manager_getter() if callable(session_manager_getter) else {}
    mgr = session_managers.get(character_name) if character_name and hasattr(session_managers, "get") else None
    get_realtime_session = active_realtime_session_fn or (lambda _mgr: None)
    deliver_realtime = deliver_realtime_fn or _deliver_postgame_to_realtime
    deliver_text_bubble = deliver_text_bubble_fn or _deliver_postgame_text_bubble

    mode = str(options.get("mode") or "auto").lower()
    if mode in {"auto", "realtime"} and get_realtime_session(mgr):
        return await deliver_realtime(
            mgr,
            archive,
            options,
            source_state=source_state,
        )
    if mode == "realtime":
        return {
            "ok": False,
            "mode": "realtime",
            "action": "skip",
            "reason": "no_active_realtime_session",
        }
    return await deliver_text_bubble(
        game_type,
        session_id,
        mgr,
        archive,
        options,
        postgame_snapshot=postgame_snapshot,
        source_state=source_state,
    )


async def _finalize_game_route_state(
    state: dict,
    *,
    reason: str,
    close_game_session: bool = False,
    close_debug_log: bool = True,
    finalize_inner_fn: Optional[Callable[..., Any]] = None,
    close_and_remove_session_fn: Optional[Callable[[str, str, str], Any]] = None,
    mark_debug_log_ended_fn: Callable[..., Any] = _mark_game_session_debug_log_ended,
) -> dict:
    """Run the game route exit flow once with shielded OR-merge concurrency semantics."""
    if close_game_session:
        state["_exit_close_session_request"] = True
    elif "_exit_close_session_request" not in state:
        state["_exit_close_session_request"] = False
    if close_debug_log:
        state["_exit_close_debug_log_request"] = True
    else:
        state["_exit_defer_debug_log_close"] = True
        if "_exit_close_debug_log_request" not in state:
            state["_exit_close_debug_log_request"] = False

    existing_task = state.get("_exit_task")
    if existing_task:
        result = await asyncio.shield(existing_task)
        if state.get("_exit_close_session_request") and not result.get("game_session_closed"):
            closed_now = False
            if callable(close_and_remove_session_fn):
                closed_now = await close_and_remove_session_fn(
                    str(state.get("game_type") or ""),
                    str(state.get("session_id") or "default"),
                    str(state.get("lanlan_name") or ""),
                )
            if closed_now:
                result["game_session_closed"] = True
        if (
            state.get("_exit_close_debug_log_request")
            and not state.get("_exit_defer_debug_log_close")
            and not result.get("debug_log_ended")
        ):
            mark_debug_log_ended_fn(
                str(state.get("game_type") or ""),
                str(state.get("session_id") or "default"),
                character_name=str(state.get("lanlan_name") or ""),
                reason=reason,
            )
            result["debug_log_ended"] = True
        return result

    run_inner = finalize_inner_fn or _finalize_game_route_state_inner
    task = asyncio.create_task(run_inner(state, reason=reason))
    state["_exit_task"] = task
    return await asyncio.shield(task)


def _build_postgame_context_snapshot(state: dict) -> dict:
    """Freeze pre-game/in-game prompt context and mode at route-finalize time."""
    pre_game_context = (
        state.get("preGameContext")
        if isinstance(state.get("preGameContext"), dict)
        else None
    )
    return {
        "pre_game_context": pre_game_context,
        "game_context": _build_game_context_prompt_payload(state, include_recent=False),
        "mode": _normalize_badminton_mode(state.get("mode")),
    }


def _game_voice_lease_release_needed(mgr: Any) -> bool:
    """Decide whether game exit must release the microphone lease back to Core.

    Realtime-STT games never take the microphone lease away from Core, so an
    unconditional release would bump transition generation and drop in-flight
    PCM. Release is required only when the lease left Core or the ASR lifecycle
    remains suspended.
    """
    owner = getattr(mgr, "_voice_lease_owner", None)
    if owner is None:
        return True
    if owner != "core":
        return True
    lifecycle = getattr(getattr(mgr, "_asr_runtime", None), "_asr_lifecycle", None)
    lifecycle_state = getattr(getattr(lifecycle, "snapshot", None), "state", None)
    return getattr(lifecycle_state, "value", None) == "suspended"


async def _finalize_game_route_state_inner(
    state: dict,
    *,
    reason: str,
    session_manager_getter: Optional[Callable[[], Any]] = None,
    build_postgame_context_snapshot_fn: Optional[Callable[[dict], dict]] = None,
    clear_route_activity_flags_fn: Optional[Callable[[dict], Any]] = None,
    cancel_route_speech_preloads_fn: Optional[Callable[[dict], Any]] = None,
    cancel_route_speech_fn: Optional[Callable[[dict, Any], Any]] = None,
    push_window_state_change_fn: Optional[Callable[..., Any]] = None,
    release_route_takeover_fn: Optional[Callable[[dict, Any], Any]] = None,
    game_voice_lease_release_needed_fn: Optional[Callable[[Any], bool]] = None,
    archive_memory_skip_reason_fn: Optional[Callable[[dict, str], str]] = None,
    cancel_organizer_fn: Optional[Callable[[dict], Any]] = None,
    settle_organizer_fn: Optional[Callable[[dict], Any]] = None,
    build_game_archive_fn: Optional[Callable[[dict], dict]] = None,
    build_archive_memory_skipped_result_fn: Optional[Callable[[str], dict]] = None,
    submit_archive_to_memory_fn: Optional[Callable[[dict], Any]] = None,
    close_and_remove_session_fn: Optional[Callable[[str, str, str], Any]] = None,
    mark_debug_log_ended_fn: Callable[..., Any] = _mark_game_session_debug_log_ended,
    now_fn: Callable[[], float] = time.time,
    log: Optional[logging.Logger] = None,
) -> dict:
    """Execute the single-run game-route teardown, archive, and cleanup sequence."""
    active_log = log or logger
    snapshot_fn = build_postgame_context_snapshot_fn or _build_postgame_context_snapshot
    cancel_preloads = cancel_route_speech_preloads_fn or _cancel_route_game_speech_preloads
    cancel_speech = cancel_route_speech_fn or _cancel_route_game_speech
    lease_needed_fn = game_voice_lease_release_needed_fn or _game_voice_lease_release_needed

    state["_exit_flow_started"] = True
    state["exit_reason"] = reason
    state["exit_started_at"] = now_fn()
    character_name = str(state.get("lanlan_name") or "")
    mgr = None
    try:
        session_managers = (
            session_manager_getter() if callable(session_manager_getter) else {}
        )
        mgr = (
            session_managers.get(character_name)
            if character_name and hasattr(session_managers, "get")
            else None
        )
        try:
            postgame_context_snapshot = snapshot_fn(state)
        except Exception as exc:
            active_log.warning(
                "⚠️ 游戏路由退出时构造 postgame 上下文快照失败: %s",
                exc,
                exc_info=True,
            )
            postgame_context_snapshot = {
                "pre_game_context": None,
                "game_context": None,
                "mode": None,
            }
        if callable(clear_route_activity_flags_fn):
            clear_route_activity_flags_fn(state)
        else:
            state["game_route_active"] = False
            state["game_input_active"] = False
        await cancel_preloads(state)
        await cancel_speech(state, mgr)
        if callable(push_window_state_change_fn):
            await push_window_state_change_fn(
                mgr,
                action="closed",
                character_name=character_name,
                game_type=str(state.get("game_type") or ""),
                session_id=str(state.get("session_id") or ""),
                route_instance_id=str(state.get("_sdk_route_instance_id") or ""),
            )
    finally:
        if callable(release_route_takeover_fn):
            handoff = release_route_takeover_fn(state, mgr)
        else:
            handoff = True

    realtime_restore = {
        "attempted": False,
        "ok": True,
        "reason": "takeover_released",
    }
    state["realtime_restore"] = realtime_restore
    resume_voice = getattr(
        mgr,
        "_resume_independent_voice_input_after_game",
        None,
    )
    if not handoff:
        realtime_restore["reason"] = "takeover_held_by_newer_route"
    elif callable(resume_voice) and not lease_needed_fn(mgr):
        realtime_restore["reason"] = "voice_lease_not_taken"
    elif callable(resume_voice):
        realtime_restore["attempted"] = True
        try:
            await resume_voice()
            realtime_restore["reason"] = "voice_input_resumed"
        except Exception as exc:
            realtime_restore["ok"] = False
            realtime_restore["reason"] = "voice_input_resume_failed"
            active_log.warning("⚠️ 游戏路由退出时恢复语音输入失败: %s", exc)

    if mgr and hasattr(mgr, "send_status"):
        try:
            await mgr.send_status(json.dumps({
                "code": "GAME_ROUTE_ENDED",
                "details": {
                    "game_type": str(state.get("game_type") or ""),
                    "session_id": str(state.get("session_id") or ""),
                    "lanlan_name": character_name,
                    **({
                        "sdk_route_instance_id": str(state.get("_sdk_route_instance_id")),
                    } if state.get("_sdk_route_instance_id") else {}),
                    "reason": reason,
                    "before_game_external_mode": state.get("before_game_external_mode"),
                    "before_game_external_active": bool(
                        state.get("before_game_external_active")
                    ),
                    "should_resume_external_on_exit": bool(
                        state.get("should_resume_external_on_exit")
                    ),
                    "realtime_restore": realtime_restore,
                },
            }))
        except Exception as exc:
            active_log.warning("⚠️ 游戏路由退出状态通知失败: %s", exc)

    skip_memory_reason = (
        archive_memory_skip_reason_fn(state, reason)
        if callable(archive_memory_skip_reason_fn)
        else ""
    )
    if skip_memory_reason in {
        "game_memory_archive_disabled",
        "game_memory_archive_owned_by_feature",
    }:
        if callable(cancel_organizer_fn):
            await cancel_organizer_fn(state)
    elif callable(settle_organizer_fn):
        await settle_organizer_fn(state)

    archive = state.get("archive") if isinstance(state.get("archive"), dict) else None
    if archive is None:
        if callable(build_game_archive_fn):
            archive = build_game_archive_fn(state)
        else:
            archive = {
                "game_type": state.get("game_type"),
                "session_id": state.get("session_id"),
                "lanlan_name": state.get("lanlan_name"),
            }
    archive["exit_reason"] = reason
    state["archive"] = archive

    memory_result = state.get("archive_memory_result")
    if not isinstance(memory_result, dict):
        if skip_memory_reason:
            archive["memory_skipped"] = True
            archive["memory_skip_reason"] = skip_memory_reason
            if callable(build_archive_memory_skipped_result_fn):
                memory_result = build_archive_memory_skipped_result_fn(skip_memory_reason)
            else:
                memory_result = {
                    "ok": True,
                    "status": "skipped",
                    "reason": skip_memory_reason,
                }
        elif callable(submit_archive_to_memory_fn):
            memory_result = await submit_archive_to_memory_fn(archive)
        else:
            memory_result = {"ok": True, "status": "skipped", "reason": "no_submitter"}
        state["archive_memory_result"] = memory_result

    session_closed = False
    if state.get("_exit_close_session_request") and callable(close_and_remove_session_fn):
        session_closed = await close_and_remove_session_fn(
            str(state.get("game_type") or ""),
            str(state.get("session_id") or "default"),
            str(state.get("lanlan_name") or ""),
        )
    debug_log_ended = False
    if (
        state.get("_exit_close_debug_log_request")
        and not state.get("_exit_defer_debug_log_close")
    ):
        mark_debug_log_ended_fn(
            str(state.get("game_type") or ""),
            str(state.get("session_id") or "default"),
            character_name=str(state.get("lanlan_name") or ""),
            reason=reason,
        )
        debug_log_ended = True

    return {
        "archive": archive,
        "archive_memory": memory_result,
        "game_session_closed": session_closed,
        "debug_log_ended": debug_log_ended,
        "exit_reason": reason,
        "realtime_restore": realtime_restore,
        "postgame_context_snapshot": postgame_context_snapshot,
    }


normalize_postgame_options = _normalize_postgame_options
build_game_postgame_context_text = _build_game_postgame_context_text
build_game_postgame_realtime_nudge_instruction = _build_game_postgame_realtime_nudge_instruction
build_game_postgame_event = _build_game_postgame_event
build_postgame_context_snapshot = _build_postgame_context_snapshot
game_voice_lease_release_needed = _game_voice_lease_release_needed
