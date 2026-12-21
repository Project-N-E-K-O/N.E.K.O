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

"""Per-route dialogue logs, context snapshots, and organizer task ownership."""

from __future__ import annotations

import asyncio
import logging
import re
import time
from collections.abc import (
    Awaitable,
    Callable,
    Coroutine,
)
from typing import Any

from ..common import _normalize_short_text
from ..context import (
    _GAME_CONTEXT_FAILURE_FALLBACK_KEEP_COUNT,
    _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT,
    _GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT,
    _GAME_CONTEXT_RECENT_KEEP_COUNT,
    _GAME_CONTEXT_RECENT_WINDOW_MAX_COUNT,
    _dialog_id_index,
    _merge_game_context_signals,
    _normalize_game_context_organizer_state,
)


def _next_game_dialog_id(state: dict) -> str:
    try:
        seq = int(state.get("game_dialog_seq") or 0)
    except (TypeError, ValueError):
        seq = 0
    seq += 1
    state["game_dialog_seq"] = seq
    return f"glog_{seq:04d}"


def _sync_game_dialog_seq_from_id(state: dict, dialog_id: str) -> None:
    match = re.search(r"(\d+)$", str(dialog_id or ""))
    if not match:
        return
    try:
        seq = int(match.group(1))
        current = int(state.get("game_dialog_seq") or 0)
    except (TypeError, ValueError):
        current = 0
        seq = 0
    if seq > current:
        state["game_dialog_seq"] = seq


def _game_context_pending_dialogues(state: dict) -> list[dict]:
    dialog = [item for item in state.get("game_dialog_log") or [] if isinstance(item, dict)]
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    last_idx = _dialog_id_index(dialog, str(organizer.get("last_organized_id") or ""))
    return dialog[last_idx + 1 :]


def _game_context_recent_id_limit(state: dict, pending_count: int) -> int:
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    if (
        pending_count > _GAME_CONTEXT_RECENT_WINDOW_MAX_COUNT
        or organizer.get("running")
        or int(organizer.get("failure_count") or 0) > 0
    ):
        return _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT
    return _GAME_CONTEXT_RECENT_WINDOW_MAX_COUNT


def _apply_game_context_failure_fallback(
    state: dict, pending: list[dict], *, reason: str, log: logging.Logger
) -> bool:
    if len(pending) < _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT:
        return False
    keep_count = _GAME_CONTEXT_FAILURE_FALLBACK_KEEP_COUNT
    discarded = pending[:-keep_count]
    kept = pending[-keep_count:]
    if not discarded:
        return False
    last_discarded_id = str(discarded[-1].get("id") or "")
    if not last_discarded_id:
        return False

    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    organizer["last_organized_id"] = last_discarded_id
    organizer["degraded"] = False
    organizer["error"] = f"fallback_{reason}_after_{len(pending)}_pending_items"
    state["game_context_organizer"] = organizer
    state["game_context_recent_ids"] = [
        str(item.get("id") or "") for item in kept if isinstance(item, dict) and item.get("id")
    ]
    log.warning(
        "🎮 局内上下文整理失败兜底丢弃: game=%s session=%s reason=%s discarded=%s kept=%s last=%s",
        state.get("game_type"),
        state.get("session_id"),
        reason,
        len(discarded),
        len(kept),
        last_discarded_id,
    )
    return True


def _set_game_context_recent_ids(
    state: dict, dialogues: list[dict] | None = None, *, log: logging.Logger
) -> None:
    source = dialogues if dialogues is not None else _game_context_pending_dialogues(state)
    if dialogues is None and len(source) >= _GAME_CONTEXT_FAILURE_VISIBLE_WINDOW_MAX_COUNT:
        if _apply_game_context_failure_fallback(state, source, reason="overflow", log=log):
            return
        source = _game_context_pending_dialogues(state)
    ids = [str(item.get("id") or "") for item in source if isinstance(item, dict) and item.get("id")]
    limit = _game_context_recent_id_limit(state, len(ids))
    state["game_context_recent_ids"] = ids[-limit:]


def _should_schedule_game_context_organizer(state: dict) -> bool:
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    state["game_context_organizer"] = organizer
    if state.get("_exit_flow_started") or state.get("game_route_active") is False:
        return False
    if organizer.get("running") or organizer.get("degraded"):
        return False
    return len(_game_context_pending_dialogues(state)) >= _GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT


def _maybe_schedule_game_context_organizer(
    state: dict, *, run_task_fn: Callable[[dict, list[dict]], Coroutine[Any, Any, None]]
) -> None:
    """Spawn the per-state organizer task at most once at any given time.

    B4: ``running`` is a dict flag the audit flagged as racy. In practice,
    on CPython this scheduler is invoked from sync code paths only — the
    enclosing ``_append_game_dialog`` body has no ``await`` so two
    coroutines on the same event loop cannot interleave inside it. Still,
    we add a defensive previous-task done-check so an in-flight organizer
    is never silently overwritten if a future change introduces an
    ``await`` boundary in the call chain.
    """
    if not _should_schedule_game_context_organizer(state):
        return
    prev = state.get("_game_context_organizer_task")
    if prev is not None and hasattr(prev, "done") and not prev.done():
        return
    snapshot = [dict(item) for item in _game_context_pending_dialogues(state)]
    if len(snapshot) < _GAME_CONTEXT_ORGANIZE_TRIGGER_COUNT:
        return
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    organizer["running"] = True
    organizer["error"] = ""
    state["game_context_organizer"] = organizer
    try:
        task = asyncio.get_running_loop().create_task(run_task_fn(state, snapshot))
        state["_game_context_organizer_task"] = task
    except RuntimeError:
        organizer["running"] = False
        state["game_context_organizer"] = organizer


def _append_game_dialog(
    state: dict, item: dict, *, log: logging.Logger, schedule_fn: Callable[[dict], None]
) -> None:
    # B2: once finalize has started archiving, the snapshot of
    # ``game_dialog_log`` has already been captured. Mutating it after
    # that point produces entries that never reach the archive — they
    # silently disappear when ``_game_route_states`` is eventually
    # popped by the cleanup sweep. Drop late writes instead.
    if state.get("_exit_flow_started"):
        return
    item = dict(item)
    item.setdefault("ts", time.time())
    if item.get("id"):
        _sync_game_dialog_seq_from_id(state, str(item.get("id") or ""))
    else:
        item["id"] = _next_game_dialog_id(state)
    state.setdefault("game_dialog_log", []).append(item)
    state["last_activity"] = item["ts"]
    _set_game_context_recent_ids(state, log=log)
    schedule_fn(state)


def _apply_game_context_organizer_success(
    state: dict, snapshot: list[dict], result: dict, *, log: logging.Logger
) -> None:
    organize_dialogues = snapshot[:-_GAME_CONTEXT_RECENT_KEEP_COUNT]
    if not organize_dialogues:
        return
    target_last_id = str(organize_dialogues[-1].get("id") or "")
    dialog = [item for item in state.get("game_dialog_log") or [] if isinstance(item, dict)]
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    current_last_id = str(organizer.get("last_organized_id") or "")
    current_idx = _dialog_id_index(dialog, current_last_id)
    target_idx = _dialog_id_index(dialog, target_last_id)
    if current_idx > target_idx >= 0:
        organizer["running"] = False
        organizer["error"] = "stale_organizer_result_ignored"
        state["game_context_organizer"] = organizer
        _set_game_context_recent_ids(state, log=log)
        return

    summary = _normalize_short_text(
        result.get("rollingSummary") or result.get("rolling_summary") or result.get("summary"),
        max_chars=900,
    )
    if summary:
        state["game_context_summary"] = summary
    state["game_context_signals"] = _merge_game_context_signals(
        state.get("game_context_signals"),
        result.get("signals") if isinstance(result.get("signals"), dict) else {},
    )
    organizer.update(
        {
            "running": False,
            "degraded": False,
            "failure_count": 0,
            "last_organized_id": target_last_id,
            "source": result.get("source")
            if isinstance(result.get("source"), dict)
            else result.get("source"),
            "error": "",
        }
    )
    state["game_context_organizer"] = organizer
    _set_game_context_recent_ids(state, log=log)


def _apply_game_context_organizer_failure(
    state: dict, snapshot: list[dict], error: Exception, *, log: logging.Logger
) -> None:
    organize_dialogues = snapshot[:-_GAME_CONTEXT_RECENT_KEEP_COUNT]
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    if organize_dialogues:
        target_last_id = str(organize_dialogues[-1].get("id") or "")
        dialog = [item for item in state.get("game_dialog_log") or [] if isinstance(item, dict)]
        current_last_id = str(organizer.get("last_organized_id") or "")
        current_idx = _dialog_id_index(dialog, current_last_id)
        target_idx = _dialog_id_index(dialog, target_last_id)
        if current_idx > target_idx >= 0:
            organizer["running"] = False
            organizer["error"] = organizer.get("error") or "stale_organizer_failure_ignored"
            state["game_context_organizer"] = organizer
            _set_game_context_recent_ids(state, log=log)
            return
    organizer["running"] = False
    organizer["failure_count"] = int(organizer.get("failure_count") or 0) + 1
    organizer["error"] = type(error).__name__
    state["game_context_organizer"] = organizer
    pending = _game_context_pending_dialogues(state)
    fallback_reason = f"organizer_failure_{type(error).__name__}"
    if _apply_game_context_failure_fallback(state, pending, reason=fallback_reason, log=log):
        return
    _set_game_context_recent_ids(state, log=log)


async def _run_game_context_organizer_task(
    state: dict,
    snapshot: list[dict],
    *,
    log: logging.Logger,
    organize_fn: Callable[[dict, list[dict]], Awaitable[dict]],
    schedule_fn: Callable[[dict], None],
) -> None:
    succeeded = False
    try:
        result = await organize_fn(state, snapshot)
        _apply_game_context_organizer_success(state, snapshot, result, log=log)
        succeeded = True
    except Exception as exc:
        _apply_game_context_organizer_failure(state, snapshot, exc, log=log)
    finally:
        organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
        if organizer.get("running"):
            organizer["running"] = False
            state["game_context_organizer"] = organizer
        if succeeded and not organizer.get("degraded"):
            schedule_fn(state)


async def _settle_game_context_organizer_before_archive(
    state: dict, *, log: logging.Logger, wait_seconds: float
) -> None:
    task = state.get("_game_context_organizer_task")
    if task is None or not hasattr(task, "done"):
        return

    if task.done():
        if task.cancelled():
            organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
            organizer["running"] = False
            organizer["error"] = organizer.get("error") or "cancelled"
            state["game_context_organizer"] = organizer
            return
        try:
            await task
        except Exception as exc:
            organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
            organizer["running"] = False
            organizer["error"] = type(exc).__name__
            state["game_context_organizer"] = organizer
            log.warning(
                "🎮 退出前收敛局内上下文整理失败: game=%s session=%s err=%s",
                state.get("game_type"),
                state.get("session_id"),
                type(exc).__name__,
            )
        return

    try:
        await asyncio.wait_for(task, timeout=wait_seconds)
    except asyncio.TimeoutError:
        organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
        organizer["running"] = False
        organizer["error"] = "finalize_timeout"
        state["game_context_organizer"] = organizer
        log.warning(
            "🎮 退出前等待局内上下文整理超时，使用已有信息归档: game=%s session=%s timeout=%.1fs",
            state.get("game_type"),
            state.get("session_id"),
            wait_seconds,
        )
    except Exception as exc:
        organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
        organizer["running"] = False
        organizer["error"] = type(exc).__name__
        state["game_context_organizer"] = organizer
        log.warning(
            "🎮 退出前等待局内上下文整理失败，使用已有信息归档: game=%s session=%s err=%s",
            state.get("game_type"),
            state.get("session_id"),
            type(exc).__name__,
        )


async def _cancel_game_context_organizer_before_disabled_archive(state: dict, *, log: logging.Logger) -> None:
    task = state.get("_game_context_organizer_task")
    organizer = _normalize_game_context_organizer_state(state.get("game_context_organizer"))
    organizer["running"] = False
    organizer["error"] = "archive_disabled"
    state["game_context_organizer"] = organizer

    if task is None or not hasattr(task, "done") or task.done():
        return
    task.cancel()
    try:
        await task
    except asyncio.CancelledError:
        pass
    except Exception as exc:
        log.debug(
            "🎮 关闭游戏记忆后取消局内上下文整理失败: game=%s session=%s err=%s",
            state.get("game_type"),
            state.get("session_id"),
            type(exc).__name__,
        )
