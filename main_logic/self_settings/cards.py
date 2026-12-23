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

"""In-memory ask-user confirmation card store for self-settings.

Mirrors ``main_logic/nekopower_enable.py`` so cards travel through the same
``nekopower_question`` WebSocket frame, ``/api/agent/questions`` listing, and
``/api/agent/commissions/{id}/answer`` endpoint without touching ``agent_server``.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from dataclasses import dataclass, field
import time
from typing import Any
import uuid

from config.prompts._gender import current_prompt_gender, prompt_character
from config.prompts.prompts_self_settings import (
    CARD_REPORT_ACCEPTED,
    CARD_REPORT_DECLINED,
    CARD_REPORT_EXPIRED,
    CARD_REPORT_FAILED,
    CARD_REPORT_NOTE,
    CARD_REPORT_RUNTIME_SYNC_WARNING,
    CARD_REPORT_WORDS,
    CONFLICT_DRIFT,
    SELF_SETTINGS_SOURCE_NAME,
    loc_self_settings,
    setting_human_label,
)
from config.ws_events import WsEventType
from main_logic.role_runtime.actions import Ticket
from main_logic.self_settings.registry import value_matches
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

TASK_ID_PREFIX = "self-settings:"
CARD_TITLE_KEY = "agent.ask.settings.title"
CARD_TITLE_FALLBACK = "Confirm setting change"
CARD_SECONDS = 2 * 60

# Card creation outcomes.
ASKED = "asked"
WAITING = "waiting"

# Card answer outcomes.
ACCEPTED = "accepted"
DECLINED = "declined"
WORDS = "words"
STALE = "stale"
DRIFTED = "drifted"
FAILED = "failed"

# Only explicit single-use approval or denial is ever offered; never "always".
ALLOWED_CARD_OPTIONS: tuple[str, str] = ("once", "deny")


@dataclass
class PendingSettingCard:
    """One pending self-settings confirmation card waiting for user action."""

    task_id: str
    question_id: str
    lanlan_name: str
    lang: str
    setting_key: str
    risk: str
    via: str
    target_name: str
    target_value: Any
    old_value: Any
    restarts_session: bool
    clears_recent_history: bool
    conflict_warnings: list[dict[str, Any]]
    diffs: list[dict[str, Any]]
    short_summary: str
    cas_revision: int | None = None
    cas_hash: str | None = None
    character_uid: str | None = None
    rollback_change_id: str | None = None
    ledger: Any = field(default=None, repr=False)
    created_at: float = field(default_factory=time.time)
    expires_at: float = 0.0
    expiry_task: asyncio.Task[None] | None = field(default=None, repr=False)
    question: dict[str, Any] = field(default_factory=dict)
    superseded_question_ids: list[str] = field(default_factory=list, repr=False)
    approval: Ticket | None = field(default=None, repr=False)


_cards: dict[str, PendingSettingCard] = {}
_bg_close_tasks: set[asyncio.Task[Any]] = set()
_CLOSE_FRAME_SEND_TIMEOUT_SECONDS = 5.0
_CLOSE_FRAME_INLINE_GRACE_SECONDS = 0.05


def _now(now: float | None) -> float:
    return time.time() if now is None else float(now)


def _is_expired(card: PendingSettingCard, current_time: float) -> bool:
    return card.expires_at <= current_time or (card.approval is not None and not card.approval.current())


def make_task_id(character_name: str, question_id: str) -> str:
    """Build the canonical ``self-settings:<character_name>:<question_id>`` identifier."""
    return f"{TASK_ID_PREFIX}{character_name or ''}:{question_id}"


def is_task_id(task_id: Any) -> bool:
    """Return True if ``task_id`` belongs to the self-settings card store."""
    return isinstance(task_id, str) and task_id.startswith(TASK_ID_PREFIX)


def parse_task_id(task_id: str) -> tuple[str, str]:
    """Split a self-settings task id into ``(character_name, question_id)``."""
    if not is_task_id(task_id):
        return "", ""
    rest = task_id[len(TASK_ID_PREFIX):]
    if ":" not in rest:
        return rest, ""
    character_name, question_id = rest.rsplit(":", 1)
    return character_name, question_id


def character_of(task_id: str) -> str:
    """Extract the character name from a self-settings task id."""
    return parse_task_id(task_id)[0]


def target_gender_of(character_name: str) -> str:
    """Return the gender kind of the character's card, which picks between the two names of a preset."""
    with prompt_character(character_name):
        return current_prompt_gender()


def _build_question_payload(
    *,
    question_id: str,
    setting_key: str,
    risk: str,
    via: str,
    target_name: str,
    target_gender: str,
    restarts_session: bool,
    clears_recent_history: bool,
    conflict_warnings: list[dict[str, Any]],
    diffs: list[dict[str, Any]],
    short_summary: str,
) -> dict[str, Any]:
    category = "self_persona" if risk == "persona" else "self_setting"
    options = list(ALLOWED_CARD_OPTIONS)
    return {
        "id": question_id,
        "kind": "permission",
        "category": category,
        "options": options,
        "choices": list(options),
        "title_key": CARD_TITLE_KEY,
        "line": short_summary,
        "question": short_summary,
        "detail": {
            "setting_change": {
                "setting_key": setting_key,
                "risk": risk,
                "via": via,
                "target_name": target_name,
                "target_gender": target_gender,
                "restarts_session": bool(restarts_session),
                "clears_recent_history": bool(clears_recent_history),
                "conflict_warnings": [dict(w) for w in conflict_warnings],
                "diffs": [dict(d) for d in diffs],
            }
        },
    }


def create_card(
    *,
    character_name: str,
    lang: str,
    setting_key: str,
    risk: str,
    via: str,
    target_name: str,
    target_value: Any,
    old_value: Any,
    restarts_session: bool,
    clears_recent_history: bool,
    conflict_warnings: list[dict[str, Any]],
    diffs: list[dict[str, Any]],
    short_summary: str,
    cas_revision: int | None = None,
    cas_hash: str | None = None,
    character_uid: str | None = None,
    rollback_change_id: str | None = None,
    ledger: Any = None,
    approval: Ticket | None = None,
    now: float | None = None,
) -> tuple[str, PendingSettingCard]:
    """Create and store a pending confirmation card, superseding any different pending target for the same key."""
    current_time = _now(now)
    withdraw_expired(now=now)

    if risk == "persona" and not diffs:
        raise ValueError("Persona confirmation cards require non-empty diffs")

    superseded_qids: list[str] = []
    for existing_task_id, existing in list(_cards.items()):
        if existing.lanlan_name == (character_name or "") and existing.setting_key == setting_key:
            if _is_expired(existing, current_time):
                continue
            if (
                value_matches(existing.target_value, target_value)
                and existing.cas_revision == cas_revision
                and existing.cas_hash == cas_hash
                and existing.character_uid == character_uid
                and existing.rollback_change_id == rollback_change_id
                and existing.ledger is ledger
            ):
                return WAITING, existing
            removed = _cards.pop(existing_task_id, None)
            if removed is not None:
                _cancel_expiry_task(removed)
                superseded_qids.append(removed.question_id)

    question_id = "ss-" + uuid.uuid4().hex[:12]
    task_id = make_task_id(character_name or "", question_id)
    question = _build_question_payload(
        question_id=question_id,
        setting_key=setting_key,
        risk=risk,
        via=via,
        target_name=target_name,
        target_gender=target_gender_of(character_name),
        restarts_session=restarts_session,
        clears_recent_history=clears_recent_history,
        conflict_warnings=conflict_warnings,
        diffs=diffs,
        short_summary=short_summary,
    )
    card = PendingSettingCard(
        task_id=task_id,
        question_id=question_id,
        lanlan_name=character_name or "",
        lang=lang or "zh",
        setting_key=setting_key,
        risk=risk,
        via=via,
        target_name=target_name,
        target_value=target_value,
        old_value=old_value,
        restarts_session=bool(restarts_session),
        clears_recent_history=bool(clears_recent_history),
        conflict_warnings=[dict(w) for w in conflict_warnings],
        diffs=[dict(d) for d in diffs],
        short_summary=short_summary,
        cas_revision=cas_revision,
        cas_hash=cas_hash,
        character_uid=character_uid,
        rollback_change_id=rollback_change_id,
        ledger=ledger,
        approval=approval,
        created_at=current_time,
        expires_at=current_time + CARD_SECONDS,
        question=question,
        superseded_question_ids=superseded_qids,
    )
    _cards[task_id] = card
    return ASKED, card


def get_card(task_id: str) -> PendingSettingCard | None:
    """Look up a waiting card by task id."""
    return _cards.get(task_id)


def card_frame(card: PendingSettingCard) -> dict[str, Any]:
    """Build the ``nekopower_question`` WebSocket frame for a waiting card."""
    return WsEventType.NEKOPOWER_QUESTION.frame(
        task_id=card.task_id,
        title=CARD_TITLE_FALLBACK,
        title_key=CARD_TITLE_KEY,
        route=None,
        lanlan_name=card.lanlan_name,
        question=dict(card.question),
        question_id=card.question_id,
    )


def card_frames_for(character_name: str, *, now: float | None = None) -> list[dict[str, Any]]:
    """Return WebSocket frames for every waiting card belonging to ``character_name``."""
    current_time = _now(now)
    withdraw_expired(now=now)
    target = character_name or ""
    return [
        card_frame(card)
        for card in _cards.values()
        if card.lanlan_name == target and not _is_expired(card, current_time)
    ]


def closed_frame(character_name: str, question_id: str) -> dict[str, Any]:
    """Build the WebSocket frame that withdraws a card from every open page."""
    return WsEventType.NEKOPOWER_QUESTION.frame(
        task_id=make_task_id(character_name or "", question_id),
        title="",
        route=None,
        lanlan_name=character_name or "",
        question=None,
        question_id=question_id,
    )


def waiting_rows(*, now: float | None = None) -> list[dict[str, Any]]:
    """Return waiting cards in the exact shape expected by ``/api/agent/questions``."""
    current_time = _now(now)
    withdraw_expired(now=now)
    return [
        {
            "task_id": card.task_id,
            "title": CARD_TITLE_FALLBACK,
            "title_key": CARD_TITLE_KEY,
            "lanlan_name": card.lanlan_name,
            "route": None,
            "question": dict(card.question),
        }
        for card in _cards.values()
        if not _is_expired(card, current_time)
    ]


def _cancel_expiry_task(card: PendingSettingCard) -> None:
    task = card.expiry_task
    card.expiry_task = None
    if task is not None and not task.done():
        try:
            current = asyncio.current_task()
        except RuntimeError:
            current = None
        if task is not current:
            task.cancel()


def withdraw(character_name: str, question_id: str) -> PendingSettingCard | None:
    """Remove a specific waiting card and cancel its expiry timer."""
    task_id = make_task_id(character_name or "", question_id)
    card = _cards.pop(task_id, None)
    if card is not None:
        _cancel_expiry_task(card)
    return card


def withdraw_for_setting(character_name: str, setting_key: str) -> list[PendingSettingCard]:
    """Remove all waiting cards for ``(character_name, setting_key)`` and cancel their expiry timers."""
    target_char = character_name or ""
    removed: list[PendingSettingCard] = []
    for task_id, existing in list(_cards.items()):
        if existing.lanlan_name == target_char and existing.setting_key == setting_key:
            popped = _cards.pop(task_id, None)
            if popped is not None:
                _cancel_expiry_task(popped)
                removed.append(popped)
    return removed


def withdraw_expired(*, now: float | None = None) -> list[PendingSettingCard]:
    """Remove and return expired cards that are not owned by an active expiry task."""
    current_time = _now(now)
    expired_ids = [
        task_id
        for task_id, card in _cards.items()
        if _is_expired(card, current_time)
        and (now is not None or card.expiry_task is None or card.expiry_task.done())
    ]
    removed: list[PendingSettingCard] = []
    for task_id in expired_ids:
        card = _cards.pop(task_id, None)
        if card is not None:
            _cancel_expiry_task(card)
            removed.append(card)
    return removed


def report(character_name: str, text: str, *, lang: str, task_id: str = "") -> dict[str, Any]:
    """Build a proactive callback payload for ``submit_proactive_callback``."""
    resolved_task_id = task_id or f"{TASK_ID_PREFIX}{character_name or ''}"
    return {
        "event": "agent_task_callback",
        "origin": "event",
        "task_id": resolved_task_id,
        "channel": "self_settings",
        "status": "completed",
        "success": True,
        "summary": text,
        "detail": "",
        "source_kind": "unknown",
        "source_name": loc_self_settings(SELF_SETTINGS_SOURCE_NAME, lang),
        "delivery_mode": "proactive",
        "coalesce_key": resolved_task_id,
        "timestamp": "",
        "metadata": {"context_type": "self_settings", "lang": lang},
        "context_type": "self_settings",
    }


def _resolve_manager(character_name: str, session_manager: Mapping[str, Any] | None) -> Any:
    if isinstance(session_manager, Mapping):
        mgr = session_manager.get(character_name)
        if mgr is not None:
            return mgr
    from main_logic.self_settings import service as _service

    host_sm = _service.resolve_session_manager(session_manager)
    if isinstance(host_sm, Mapping):
        return host_sm.get(character_name)
    return None


async def _send_ws_frame(websocket: Any, frame: dict[str, Any]) -> bool:
    if websocket is None:
        return False
    send_json = getattr(websocket, "send_json", None)
    if callable(send_json):
        try:
            await send_json(frame)
            return True
        except Exception as exc:
            logger.debug("self_settings card ws send_json failed: %s", type(exc).__name__)
            return False
    return False


def _deliver_callback(
    character_name: str,
    text: str,
    *,
    lang: str,
    task_id: str,
    session_manager: dict | None,
    note: str = "",
) -> None:
    mgr = _resolve_manager(character_name, session_manager)
    submit = getattr(mgr, "submit_proactive_callback", None) if mgr is not None else None
    if not callable(submit):
        return
    final_text = text
    clean_note = (note or "").strip()
    if clean_note:
        final_text = final_text + " " + loc_self_settings(CARD_REPORT_NOTE, lang).format(text=clean_note)
    try:
        submit(report(character_name, final_text, lang=lang, task_id=task_id))
    except Exception as exc:
        logger.debug("[%s] self_settings proactive callback failed: %s", character_name, type(exc).__name__)


def schedule_expiry(
    card: PendingSettingCard,
    *,
    session_manager: dict | None = None,
    websocket: Any = None,
) -> asyncio.Task[None] | None:
    """Schedule automatic card withdrawal after ``CARD_SECONDS``."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return None

    async def _expire() -> None:
        delay = max(0.0, card.expires_at - time.time())
        try:
            await asyncio.sleep(delay)
        except asyncio.CancelledError:
            return
        removed = withdraw(card.lanlan_name, card.question_id)
        if removed is None:
            return
        from main_logic.self_settings import service as _service

        host_sm = _service.resolve_session_manager(None)
        live_mgr = host_sm.get(card.lanlan_name) if isinstance(host_sm, Mapping) else None
        mgr = live_mgr if live_mgr is not None else _resolve_manager(card.lanlan_name, session_manager)
        live_ws = getattr(mgr, "websocket", None) if mgr is not None else None
        ws = live_ws if live_ws is not None else websocket
        await _send_ws_frame(ws, closed_frame(card.lanlan_name, card.question_id))
        if card.approval is not None and not card.approval.current():
            return
        label = setting_human_label(card.setting_key, card.lang)
        msg = loc_self_settings(CARD_REPORT_EXPIRED, card.lang).format(label=label)
        _deliver_callback(
            card.lanlan_name,
            msg,
            lang=card.lang,
            task_id=card.task_id,
            session_manager=host_sm if live_mgr is not None else session_manager,
        )

    task = loop.create_task(_expire(), name=f"self-settings-expire-{card.question_id}")
    card.expiry_task = task
    return task


def _consume_bg_task_exception(task: asyncio.Task[Any]) -> None:
    _bg_close_tasks.discard(task)
    if task.cancelled():
        return
    try:
        exc = task.exception()
        if exc is not None:
            logger.debug("self_settings background closed-frame send failed: %s", type(exc).__name__)
    except Exception as exc:
        logger.debug("self_settings background closed-frame inspect failed: %s", type(exc).__name__)


async def _send_closed_frame_bounded(websocket: Any, payload: dict[str, Any]) -> None:
    """Best-effort bounded send of a card closed frame for slow WebSocket links."""
    try:
        await asyncio.wait_for(
            _send_ws_frame(websocket, payload),
            timeout=_CLOSE_FRAME_SEND_TIMEOUT_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.warning(
            "self_settings closed-frame send timed out after %.1fs (question_id=%s)",
            _CLOSE_FRAME_SEND_TIMEOUT_SECONDS,
            payload.get("question_id"),
        )
    except Exception as exc:
        logger.debug("self_settings bounded closed-frame send failed: %s", type(exc).__name__)


def _schedule_closed_frame(websocket: Any, character_name: str, question_id: str) -> asyncio.Task[Any]:
    """Start a tracked bounded background task sending a card closed frame."""
    close_task = asyncio.create_task(
        _send_closed_frame_bounded(websocket, closed_frame(character_name, question_id))
    )
    _bg_close_tasks.add(close_task)
    close_task.add_done_callback(_consume_bg_task_exception)
    return close_task


async def _await_close_frame_grace(close_task: asyncio.Task[Any], question_id: str) -> None:
    """Wait briefly for a closed-frame send while allowing slow links to finish in background."""
    if close_task.done():
        return
    try:
        await asyncio.wait_for(
            asyncio.shield(close_task),
            timeout=_CLOSE_FRAME_INLINE_GRACE_SECONDS,
        )
    except asyncio.TimeoutError:
        logger.debug(
            "self_settings closed-frame send continuing in background (question_id=%s)",
            question_id,
        )
    except Exception as exc:
        logger.debug("self_settings closed-frame await failed: %s", type(exc).__name__)


async def _run_shielded_card_settlement(coro: Any) -> Any:
    """Shield claimed approval settlement so caller cancellation never drops an approved mutation."""
    task = asyncio.ensure_future(coro)
    cancelled = False
    while True:
        try:
            result = await asyncio.shield(task)
            break
        except asyncio.CancelledError:
            cancelled = True
            if task.done():
                break
    if cancelled:
        if task.done() and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("self_settings shielded card settlement failed during cancellation: %s", exc)
        raise asyncio.CancelledError
    return result


async def _settle_accepted_card(
    claimed: PendingSettingCard,
    *,
    label: str,
    note_text: str,
    session_manager: dict | None,
    close_task: asyncio.Task[Any],
) -> dict[str, Any]:
    """Apply a claimed approved card and deliver its callback, independent of closed-frame send."""
    from main_logic.self_settings import service as _service

    async def _finish_close_frame_best_effort() -> None:
        await _await_close_frame_grace(close_task, claimed.question_id)

    try:
        apply_res = await _service.apply_approved_card(
            claimed,
            session_manager=session_manager,
            ledger=claimed.ledger,
        )
    except Exception as exc:
        logger.warning(
            "[%s] self_settings apply_approved_card raised %s: %s",
            claimed.lanlan_name,
            type(exc).__name__,
            exc,
        )
        reason = type(exc).__name__
        msg = loc_self_settings(CARD_REPORT_FAILED, claimed.lang).format(
            label=label,
            reason=reason,
        )
        _deliver_callback(
            claimed.lanlan_name,
            msg,
            lang=claimed.lang,
            task_id=claimed.task_id,
            session_manager=session_manager,
            note=note_text,
        )
        await _finish_close_frame_best_effort()
        return {
            "success": True,
            "status_code": 200,
            "outcome": FAILED,
            "error": reason,
        }
    if apply_res.get("stale"):
        await _finish_close_frame_best_effort()
        return {
            "success": False,
            "status_code": 409,
            "outcome": STALE,
            "detail": {"code": "not_taken"},
        }
    if apply_res.get("drifted"):
        msg = loc_self_settings(CONFLICT_DRIFT, claimed.lang)
        _deliver_callback(
            claimed.lanlan_name,
            msg,
            lang=claimed.lang,
            task_id=claimed.task_id,
            session_manager=session_manager,
        )
        await _finish_close_frame_best_effort()
        return {
            "success": False,
            "status_code": 409,
            "outcome": DRIFTED,
            "detail": {"code": "setting_drifted"},
        }

    if not apply_res.get("success"):
        reason = str(apply_res.get("error_summary") or apply_res.get("error") or "failed")
        msg = loc_self_settings(CARD_REPORT_FAILED, claimed.lang).format(
            label=label,
            reason=reason,
        )
        _deliver_callback(
            claimed.lanlan_name,
            msg,
            lang=claimed.lang,
            task_id=claimed.task_id,
            session_manager=session_manager,
            note=note_text,
        )
        await _finish_close_frame_best_effort()
        return {
            "success": True,
            "status_code": 200,
            "outcome": FAILED,
            "error": reason,
        }

    runtime_sync_failed = bool(apply_res.get("runtime_sync_failed"))
    summary = str(apply_res.get("summary") or claimed.short_summary)
    notes = str(apply_res.get("notes") or "").strip()
    if runtime_sync_failed:
        sync_warn = loc_self_settings(CARD_REPORT_RUNTIME_SYNC_WARNING, claimed.lang)
        notes = f"{notes} {sync_warn}".strip() if notes else sync_warn
    msg = loc_self_settings(CARD_REPORT_ACCEPTED, claimed.lang).format(
        label=label,
        summary=summary,
        notes=notes,
    ).strip()
    # Re-resolve manager AFTER apply: persona_preset replaces session_manager[character_name]
    # with a fresh manager holding reload_pending=True.
    _deliver_callback(
        claimed.lanlan_name,
        msg,
        lang=claimed.lang,
        task_id=claimed.task_id,
        session_manager=session_manager,
        note=note_text,
    )
    await _finish_close_frame_best_effort()
    accepted_resp: dict[str, Any] = {
        "success": True,
        "status_code": 200,
        "outcome": ACCEPTED,
        "change": apply_res.get("change"),
    }
    accepted_resp.update(_service.mutation_warning_flags(apply_res))
    return accepted_resp


async def answer_card(
    task_id: str,
    *,
    question_id: str = "",
    choice: str = "",
    text: str = "",
    session_manager: dict | None = None,
) -> dict[str, Any]:
    """Process a user's answer to a waiting self-settings ask-user card."""
    current_time = _now(None)
    withdraw_expired()
    card = _cards.get(task_id)
    if card is None or _is_expired(card, current_time):
        return {
            "success": False,
            "status_code": 409,
            "outcome": STALE,
            "detail": {"code": "not_taken"},
        }
    if question_id and question_id != card.question_id:
        return {
            "success": False,
            "status_code": 409,
            "outcome": STALE,
            "detail": {"code": "not_taken"},
        }

    choice_norm = (choice or "").strip().lower()
    note_text = (text or "").strip()

    # Never allow "always" or "session" for self_setting or self_persona cards.
    if choice_norm in ("once", "yes"):
        outcome = ACCEPTED
    elif choice_norm in ("deny", "no"):
        outcome = DECLINED
    elif not choice_norm and note_text:
        outcome = WORDS
    else:
        return {
            "success": False,
            "status_code": 409,
            "outcome": STALE,
            "detail": {"code": "not_taken"},
        }

    # Atomically claim the card before awaiting anything.
    claimed = _cards.pop(task_id, None)
    if claimed is None:
        return {
            "success": False,
            "status_code": 409,
            "outcome": STALE,
            "detail": {"code": "not_taken"},
        }
    _cancel_expiry_task(claimed)

    mgr_before = _resolve_manager(claimed.lanlan_name, session_manager)
    ws_before = getattr(mgr_before, "websocket", None) if mgr_before is not None else None
    label = setting_human_label(claimed.setting_key, claimed.lang)

    if outcome == DECLINED:
        # Deliver the claimed decline callback BEFORE awaiting WS closed frame so
        # caller cancellation during WS send never loses the user's answer.
        msg = loc_self_settings(CARD_REPORT_DECLINED, claimed.lang).format(label=label)
        _deliver_callback(
            claimed.lanlan_name,
            msg,
            lang=claimed.lang,
            task_id=claimed.task_id,
            session_manager=session_manager,
            note=note_text,
        )
        close_task = _schedule_closed_frame(ws_before, claimed.lanlan_name, claimed.question_id)
        await _await_close_frame_grace(close_task, claimed.question_id)
        return {"success": True, "status_code": 200, "outcome": DECLINED}

    if outcome == WORDS:
        # Deliver the claimed free-text reply BEFORE awaiting WS closed frame so
        # caller cancellation during WS send never loses the user's text reply.
        msg = loc_self_settings(CARD_REPORT_WORDS, claimed.lang).format(
            label=label,
            text=note_text,
        )
        _deliver_callback(
            claimed.lanlan_name,
            msg,
            lang=claimed.lang,
            task_id=claimed.task_id,
            session_manager=session_manager,
        )
        close_task = _schedule_closed_frame(ws_before, claimed.lanlan_name, claimed.question_id)
        await _await_close_frame_grace(close_task, claimed.question_id)
        return {"success": True, "status_code": 200, "outcome": WORDS}

    # Approved ("once" / "yes"): decouple best-effort closed-frame send from claimed
    # approval settlement so cancelling or failing during WS send never drops approval.
    close_task = _schedule_closed_frame(ws_before, claimed.lanlan_name, claimed.question_id)
    return await _run_shielded_card_settlement(
        _settle_accepted_card(
            claimed,
            label=label,
            note_text=note_text,
            session_manager=session_manager,
            close_task=close_task,
        )
    )


def reset_for_tests() -> None:
    """Clear all pending cards and cancel background expiry/closed-frame timers."""
    for card in list(_cards.values()):
        _cancel_expiry_task(card)
    _cards.clear()
    for bg_task in list(_bg_close_tasks):
        if not bg_task.done():
            bg_task.cancel()
    _bg_close_tasks.clear()
