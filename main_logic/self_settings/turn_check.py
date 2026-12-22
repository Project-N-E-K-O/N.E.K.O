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

"""Self-settings execution side of the unified turn-check sidecar (L2).

Consumes two isomorphic entry points:
- NekoPower ON: ``self_settings_turn_check`` handoffs delivered from
  ``agent_server`` via ZMQ ``:48962`` (with one-way ZMQ ``:48963`` external
  fallback strictly limited to ``no_setting_match`` when allowed).
- NekoPower OFF: in-process local turn checks started by ``cross_server``
  after the zero-token narrow settings gate hits (``allow_external_fallback=False``).

Both paths enforce late-sidecar supersession (live manager + active
``conversation_id`` + monotonic ``settings_write_generation`` barrier + 60s
wall-clock TTL) and never write raw user/reply text to ``logger``.
"""

from __future__ import annotations

from collections import OrderedDict
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
import asyncio
import hashlib
import inspect
import time
from typing import Any
import uuid

from config.nekopower_settings import (
    SELF_SETTINGS_CLAIMED_DONE_RECENT_SECONDS,
    SELF_SETTINGS_TURN_CHECK_TTL_SECONDS,
)
from config.prompts.prompts_self_settings import (
    RESULT_INVALID_REQUEST,
    SELF_SETTINGS_SOURCE_NAME,
    SELF_SETTINGS_TURN_CHECK_TEXTS,
    loc_self_settings,
    normalize_self_settings_lang,
)
from main_logic.agent_event_bus import publish_turn_check_fallback_reliably
from main_logic.role_runtime import actions
from main_logic.self_settings import cards, service
from main_logic.self_settings.extractor import (
    EXTRACTION_STATUS_MATCHED,
    EXTRACTION_STATUS_NO_SETTING_MATCH,
    EXTRACTION_STATUS_UNAVAILABLE,
    extract_turn_check_lookup_intent,
    extract_turn_check_promised_intent,
)
from main_logic.self_settings.ledger import SelfSettingsLedger, get_default_ledger
from main_logic.self_settings.registry import (
    PROACTIVE_PRESETS,
    effective_conversation_value,
    infer_proactive_mode,
    resolve_setting_spec,
    validate_and_coerce_value,
    value_matches,
)
from utils.logger_config import get_module_logger
from utils.turn_check import (
    get_turn_check_llm,
    has_external_subject_cue,
    judge_turn_with_llm,
    looks_like_strict_neko_setting,
)

logger = get_module_logger(__name__, "Main")

_SELF_SETTINGS_TURN_CHECKS_MAX = 256
_SELF_SETTINGS_TURN_CHECKS_SEEN: "OrderedDict[str, None]" = OrderedDict()
_TURN_CHECK_NOTICE_PRIORITY = 10
_turn_check_order_seq: int = 0


@dataclass(slots=True)
class SelfSettingsTurnCheckOutcome:
    """Structured result of handling one self-settings turn check."""

    verdict: str
    action: str = ""
    reason: str = ""
    setting_key: str = ""
    fallback_sent: bool = False
    aborted_stale: bool = False
    model_calls: int = 0


def reset_for_tests() -> None:
    """Clear the bounded event-id deduplication cache and turn-order sequence for isolated unit tests."""
    global _turn_check_order_seq
    _SELF_SETTINGS_TURN_CHECKS_SEEN.clear()
    _turn_check_order_seq = 0


def _next_turn_check_order(origin_created_at: float) -> tuple[float, int]:
    """Return a monotonic originating-turn order key ``(origin_created_at, seq)``."""
    global _turn_check_order_seq
    _turn_check_order_seq += 1
    return (float(origin_created_at), _turn_check_order_seq)


def _remember_event_id(event_id: str) -> bool:
    """Record ``event_id``; return False if this event was already handled."""
    if not event_id:
        return True
    if event_id in _SELF_SETTINGS_TURN_CHECKS_SEEN:
        return False
    _SELF_SETTINGS_TURN_CHECKS_SEEN[event_id] = None
    while len(_SELF_SETTINGS_TURN_CHECKS_SEEN) > _SELF_SETTINGS_TURN_CHECKS_MAX:
        _SELF_SETTINGS_TURN_CHECKS_SEEN.popitem(last=False)
    return True


def get_live_conversation_id(mgr: Any) -> str | None:
    """Return a stable opaque identifier for ``mgr``'s active conversation, or None if inactive."""
    if mgr is None:
        return None
    if getattr(mgr, "is_active", True) is False:
        return None
    explicit = getattr(mgr, "conversation_id", None)
    if isinstance(explicit, str) and explicit.strip():
        return explicit.strip()
    started = (
        getattr(mgr, "_turn_context_conversation_started_at", None)
        or getattr(mgr, "session_start_time", None)
    )
    if started is not None:
        stamp = started.isoformat() if hasattr(started, "isoformat") else str(started)
        cached = getattr(mgr, "_turn_check_conv_token", None)
        if (
            isinstance(cached, tuple)
            and len(cached) == 2
            and cached[0] == stamp
            and isinstance(cached[1], str)
        ):
            return cached[1]
        token = f"conv:{uuid.uuid4().hex}"
        try:
            setattr(mgr, "_turn_check_conv_token", (stamp, token))
            return token
        except Exception:
            # Read-only / slotted manager without attribute storage: deterministic token without memory address.
            owner = str(getattr(mgr, "lanlan_name", "") or "")
            digest = hashlib.sha256(f"{type(mgr).__qualname__}:{owner}:{stamp}".encode("utf-8")).hexdigest()[:24]
            return f"conv:ro:{digest}"
    return None


def _default_session_manager_getter(character_name: str) -> Any:
    mapping = service.resolve_session_manager(None)
    if mapping is None:
        return None
    return mapping.get(character_name)


def _is_same_live_conversation(
    character_name: str,
    expected_mgr: Any,
    expected_conversation_id: str | None,
    *,
    session_manager_getter: Callable[[str], Any],
) -> bool:
    """Verify ``character_name`` still maps to the live ``expected_mgr`` and active conversation."""
    current_mgr = session_manager_getter(character_name)
    if current_mgr is None or current_mgr is not expected_mgr:
        return False
    if getattr(current_mgr, "is_active", True) is False:
        return False
    expected_cid = str(expected_conversation_id or "").strip()
    live_cid = str(get_live_conversation_id(current_mgr) or "").strip()
    if expected_cid:
        if not live_cid or live_cid != expected_cid:
            return False
    elif live_cid:
        return False
    return True


class _PendingPromise:
    """Allow a host renewal only before dispatch. Writes and cards keep their own tickets."""

    def __init__(self, mgr: Any, conversation_id: str):
        self.mgr = mgr
        self.ticket = actions.capture(mgr, "self_settings", scope="session")
        self.conversation_id = conversation_id
        self.generation = getattr(mgr, "_session_generation", None) if self.ticket.owner and conversation_id else None
        swap = getattr(mgr, "final_swap_task", None)
        self.previous_swap = swap if swap is not None and swap.done() else None

    def current(self) -> bool:
        return (
            self.generation is None or self.generation == getattr(self.mgr, "_session_generation", None)
        ) and self.ticket.current()

    def _can_renew(self) -> bool:
        owner = self.ticket.owner
        return (
            owner is not None and owner.current() and owner.reload_generation == self.ticket.generation
            and self.generation is not None and self.generation == getattr(self.mgr, "_session_generation", None)
            and self.conversation_id == get_live_conversation_id(self.mgr)
        )

    async def ready(self, created_at: float, clock: Callable[[], float]) -> bool:
        if self.current():
            return True
        swap = getattr(self.mgr, "final_swap_task", None)
        client = getattr(self.mgr, "session", None)
        if (client is None or swap is None or swap is self.previous_swap
                or swap is asyncio.current_task() or not self._can_renew()):
            return False
        if not swap.done():
            # The host publishes the client before finishing TTS/ASR handoff.
            # asyncio.wait never cancels the host's task on timeout or caller cancellation.
            remaining = SELF_SETTINGS_TURN_CHECK_TTL_SECONDS - max(0.0, float(clock()) - created_at)
            if remaining <= 0:
                return False
            done, _ = await asyncio.wait({swap}, timeout=remaining)
            if (not done or getattr(self.mgr, "final_swap_task", None) is not swap
                    or getattr(self.mgr, "session", None) is not client or not self._can_renew()):
                return False
        if swap.cancelled() or swap.exception() is not None:
            return False
        # Consume this promotion once. A second replacement needs its own swap.
        self.previous_swap = swap
        self.ticket = actions.capture(self.mgr, "self_settings", scope="session")
        return self.current()


def _has_waiting_card_for_setting(character_name: str, setting_key: str) -> bool:
    """Return whether a non-expired pending confirmation card already exists for ``(character_name, setting_key)``."""
    target_name = character_name or ""
    for row in cards.waiting_rows():
        if row.get("lanlan_name") != target_name:
            continue
        question = row.get("question")
        if not isinstance(question, dict):
            continue
        detail = question.get("detail")
        if not isinstance(detail, dict):
            continue
        setting_change = detail.get("setting_change")
        if isinstance(setting_change, dict) and setting_change.get("setting_key") == setting_key:
            return True
    return False


def _deliver_notice(
    mgr: Any,
    *,
    character_name: str,
    lang: str,
    text: str,
    delivery_mode: str,
    reason: str,
    event_id: str,
) -> bool:
    """Deliver a passive or proactive self-settings turn-check notice to ``mgr``.

    Uses the dedicated ``self_settings:turn_check:{event_id}`` coalesce key so
    ``scope="both"`` notices never collide with ``nekopower:{kind}:{...}``.
    """
    clean_text = (text or "").strip()
    if mgr is None or not clean_text:
        return False
    coalesce_key = f"self_settings:turn_check:{event_id}"
    callback: dict[str, Any] = {
        "event": "agent_task_callback",
        "origin": "event",
        "task_id": coalesce_key,
        "channel": "self_settings",
        "status": "blocked" if delivery_mode == "proactive" else "completed",
        "success": delivery_mode != "proactive",
        "summary": clean_text,
        "detail": clean_text,
        "source_kind": "system",
        "source_name": loc_self_settings(SELF_SETTINGS_SOURCE_NAME, lang),
        "delivery_mode": delivery_mode,
        "priority": _TURN_CHECK_NOTICE_PRIORITY,
        "coalesce_key": coalesce_key,
        "timestamp": "",
        "metadata": {
            "context_type": "self_settings",
            "self_settings_turn_check_reason": reason,
            "lang": lang,
        },
        "context_type": "self_settings",
    }
    if delivery_mode == "passive":
        enqueue = getattr(mgr, "enqueue_agent_callback", None)
        if not callable(enqueue):
            return False
        try:
            enqueue(callback)
            return True
        except Exception as exc:
            logger.debug(
                "[SelfSettingsTurnCheck] passive enqueue failed lanlan=%s err=%s",
                character_name,
                type(exc).__name__,
            )
            return False

    submit = getattr(mgr, "submit_proactive_callback", None)
    if not callable(submit):
        return False
    try:
        sig = inspect.signature(submit)
        params = sig.parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {}
        if accepts_kwargs or "priority" in params:
            kwargs["priority"] = _TURN_CHECK_NOTICE_PRIORITY
        if accepts_kwargs or "coalesce_key" in params:
            kwargs["coalesce_key"] = coalesce_key
        submit(callback, **kwargs)
        return True
    except Exception as exc:
        logger.debug(
            "[SelfSettingsTurnCheck] proactive submit failed lanlan=%s err=%s",
            character_name,
            type(exc).__name__,
        )
        return False


def _log_route(
    *,
    path: str,
    character_name: str,
    verdict: str,
    raw_scope: str,
    effective_scope: str,
    promoted_by_guard: bool,
    outcome: SelfSettingsTurnCheckOutcome,
) -> None:
    """Emit a non-PII structured routing record (never logs raw utterances or task text)."""
    logger.info(
        "[SelfSettingsTurnCheck] path=%s lanlan=%s verdict=%s raw_scope=%s "
        "effective_scope=%s promoted_by_guard=%s setting_key=%s action=%s "
        "reason=%s fallback_to_external=%s aborted_stale=%s model_calls=%d",
        path,
        character_name,
        verdict,
        raw_scope or "-",
        effective_scope or "-",
        promoted_by_guard,
        outcome.setting_key or "-",
        outcome.action or "-",
        outcome.reason or "-",
        outcome.fallback_sent,
        outcome.aborted_stale,
        outcome.model_calls,
    )


async def _send_external_fallback(
    *,
    fallback_publisher: Callable[..., Awaitable[bool]],
    character_name: str,
    original_event_id: str,
    verdict: str,
    task: str,
    user_text: str,
    reply_text: str,
    conversation_id: str | None,
    source_message_ref: str | None,
    lang: str,
    dispatch_generation: int,
    looked_up_status: bool,
    created_at: float,
) -> bool:
    try:
        return bool(
            await fallback_publisher(
                character_name=character_name,
                original_event_id=original_event_id,
                verdict=verdict,
                task=task,
                user_text=user_text,
                reply_text=reply_text,
                conversation_id=conversation_id,
                source_message_ref=source_message_ref,
                language=lang,
                dispatch_generation=dispatch_generation,
                looked_up_status=looked_up_status,
                created_at=created_at,
            )
        )
    except Exception as exc:
        logger.debug(
            "[SelfSettingsTurnCheck] external fallback publish failed lanlan=%s err=%s",
            character_name,
            type(exc).__name__,
        )
        return False


def _resolve_watermark_target_value(
    spec: Any,
    extraction: Any,
    *,
    is_supported_restore_default: bool = False,
) -> Any:
    """Resolve the narrow ``proactive.mode`` preset target for watermark checks without IO or LLM calls."""
    if getattr(spec, "key", "") != "proactive.mode":
        return None
    if is_supported_restore_default:
        return "normal"
    if getattr(extraction, "claimed_value_provided", False) and getattr(extraction, "claimed_value", None) is not None:
        ok, coerced, _err = validate_and_coerce_value(spec, extraction.claimed_value)
        if ok:
            return coerced
    return None


def _setting_value_matches(
    spec: Any,
    current_val: Any,
    expected_val: Any,
    *,
    live_conversation_settings: Mapping[str, Any] | None = None,
) -> bool:
    """Compare a current setting value against a ledger ``new_value`` or coerced claimed target value."""
    if spec.key == "user.profile" and isinstance(expected_val, dict) and isinstance(current_val, dict):
        comparable = {k: current_val.get(k, "") for k in expected_val}
        return value_matches(comparable, expected_val)
    if spec.key == "proactive.mode" and isinstance(expected_val, dict):
        if isinstance(live_conversation_settings, Mapping):
            return bool(expected_val) and all(
                value_matches(effective_conversation_value(live_conversation_settings, k), v)
                for k, v in expected_val.items()
            )
        if isinstance(current_val, str) and "proactiveChatEnabled" in expected_val:
            return value_matches(current_val, infer_proactive_mode(expected_val))
    return value_matches(current_val, expected_val)


def should_allow_external_fallback(
    verdict_kind: str,
    *,
    allow_external_fallback: bool,
    promoted_by_guard: bool,
    user_text: str,
    task: str = "",
    raw_scope: str = "",
) -> bool:
    """Decide whether a ``no_setting_match`` turn check may fall back to external handling.

    When ``promoted_by_guard`` is True, the Stage-1 classifier originally labeled the turn
    ``external`` and the zero-token guard only tried self-settings speculatively; once the
    extractor confirms ``no_setting_match``, returning True lets external handling finish
    so external corrections are never swallowed. When ``promoted_by_guard`` is False and
    no external-subject cue is present, ``unable`` and ``claimed_done`` turns explicitly
    classified as ``raw_scope == "settings"`` or matching ``looks_like_strict_neko_setting``
    stay blocked from external fallback so DENIED/GUIDED N.E.K.O. settings never bounce into
    ``TaskBrain.probe()``. For ``promised``, permits external fallback whenever
    ``allow_external_fallback`` is True.
    """
    if not allow_external_fallback:
        return False
    if verdict_kind in ("unable", "claimed_done") and not has_external_subject_cue(user_text, task):
        if promoted_by_guard:
            return True
        if raw_scope == "settings" or looks_like_strict_neko_setting(user_text, task):
            return False
    return True


async def handle_self_settings_turn_check(
    *,
    character_name: str,
    verdict: str,
    task: str,
    user_text: str,
    reply_text: str = "",
    lang: str = "en",
    event_id: str = "",
    conversation_id: str | None = None,
    source_message_ref: str | None = None,
    dispatch_generation: int = 0,
    looked_up_status: bool = False,
    allow_external_fallback: bool = False,
    created_at: float | None = None,
    raw_scope: str = "",
    effective_scope: str = "settings",
    promoted_by_guard: bool = False,
    path: str = "nekopower_on",
    session_manager_getter: Callable[[str], Any] | None = None,
    ledger: SelfSettingsLedger | None = None,
    config_manager: Any = None,
    fallback_publisher: Callable[..., Awaitable[bool]] | None = None,
    clock: Callable[[], float] = time.time,
    initial_write_generation: int | None = None,
    bind_live_conversation_if_missing: bool = True,
) -> SelfSettingsTurnCheckOutcome:
    """Execute one self-settings turn check with full staleness and fallback safety."""
    norm_lang = normalize_self_settings_lang(lang)
    resolved_event_id = str(event_id or "").strip() or uuid.uuid4().hex
    resolved_task = (task or "").strip() or (user_text or "").strip()
    now_ts = float(clock())
    origin_created_at = float(created_at) if created_at is not None else now_ts

    if verdict not in ("promised", "unable", "claimed_done"):
        outcome = SelfSettingsTurnCheckOutcome(verdict=verdict, reason="ignored_verdict")
        _log_route(
            path=path,
            character_name=character_name,
            verdict=verdict,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    if not _remember_event_id(resolved_event_id):
        outcome = SelfSettingsTurnCheckOutcome(verdict=verdict, reason="duplicate")
        return outcome

    if created_at is not None and now_ts - origin_created_at > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
        outcome = SelfSettingsTurnCheckOutcome(verdict=verdict, reason="expired", aborted_stale=True)
        _log_route(
            path=path,
            character_name=character_name,
            verdict=verdict,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    resolve_mgr = session_manager_getter or _default_session_manager_getter
    mgr = resolve_mgr(character_name)
    explicit_cid = str(conversation_id or "").strip()
    effective_conversation_id = explicit_cid or (
        (get_live_conversation_id(mgr) or "") if bind_live_conversation_if_missing else ""
    )
    if mgr is None or not _is_same_live_conversation(
        character_name,
        mgr,
        effective_conversation_id,
        session_manager_getter=resolve_mgr,
    ):
        outcome = SelfSettingsTurnCheckOutcome(
            verdict=verdict,
            reason="superseded_conversation",
            aborted_stale=True,
        )
        _log_route(
            path=path,
            character_name=character_name,
            verdict=verdict,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    gen0 = (
        int(initial_write_generation)
        if initial_write_generation is not None
        else service.get_settings_write_generation(character_name)
    )
    if initial_write_generation is not None and service.get_settings_write_generation(character_name) != gen0:
        outcome = SelfSettingsTurnCheckOutcome(
            verdict=verdict,
            reason="stale",
            aborted_stale=True,
        )
        _log_route(
            path=path,
            character_name=character_name,
            verdict=verdict,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    promise = _PendingPromise(mgr, effective_conversation_id) if verdict == "promised" else None

    def _abort_if_stale() -> bool:
        if promise is not None and not promise.current():
            return True
        if float(clock()) - origin_created_at > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS:
            return True
        if service.get_settings_write_generation(character_name) != gen0:
            return True
        return not _is_same_live_conversation(
            character_name,
            mgr,
            effective_conversation_id,
            session_manager_getter=resolve_mgr,
        )

    texts = SELF_SETTINGS_TURN_CHECK_TEXTS.get(norm_lang) or SELF_SETTINGS_TURN_CHECK_TEXTS["en"]
    active_ledger = ledger or get_default_ledger()
    publisher = fallback_publisher or publish_turn_check_fallback_reliably
    turn_order = _next_turn_check_order(origin_created_at)

    async def _maybe_fallback() -> SelfSettingsTurnCheckOutcome:
        if _abort_if_stale():
            return SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                action="",
                reason="stale",
                aborted_stale=True,
                model_calls=1,
            )
        if not should_allow_external_fallback(
            verdict,
            allow_external_fallback=allow_external_fallback,
            promoted_by_guard=promoted_by_guard,
            user_text=user_text,
            task=resolved_task,
            raw_scope=raw_scope,
        ):
            return SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                action="",
                reason="no_setting_match",
                model_calls=1,
            )
        sent = await _send_external_fallback(
            fallback_publisher=publisher,
            character_name=character_name,
            original_event_id=resolved_event_id,
            verdict=verdict,
            task=resolved_task,
            user_text=user_text,
            reply_text=reply_text,
            conversation_id=effective_conversation_id or conversation_id,
            source_message_ref=source_message_ref,
            lang=norm_lang,
            dispatch_generation=dispatch_generation,
            looked_up_status=looked_up_status,
            created_at=origin_created_at,
        )
        return SelfSettingsTurnCheckOutcome(
            verdict=verdict,
            action="fallback_external" if sent else "",
            reason="no_setting_match",
            fallback_sent=sent,
            model_calls=1,
        )

    # --- PROMISED ---
    if verdict == "promised":
        voices_hint, presets_hint, voice_catalog = await service.collect_extractor_hints(
            norm_lang,
            config_manager=config_manager,
        )
        extraction = await extract_turn_check_promised_intent(
            request=resolved_task,
            raw_user_text=user_text,
            voices_hint=voices_hint,
            presets_hint=presets_hint,
            config_manager=config_manager,
        )
        calls = 1 if extraction.used_llm else 0

        if (promise is not None and not await promise.ready(origin_created_at, clock)) or _abort_if_stale():
            outcome = SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                reason="stale",
                setting_key=extraction.setting_key or "",
                aborted_stale=True,
                model_calls=calls,
            )
        elif extraction.status == EXTRACTION_STATUS_UNAVAILABLE:
            # Extractor failed/unconfigured/unparseable: emit promised_failed, NEVER fallback!
            receipt = loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)
            _deliver_notice(
                mgr,
                character_name=character_name,
                lang=norm_lang,
                text=texts["promised_failed"].format(receipt=receipt),
                delivery_mode="proactive",
                reason="promised_failed",
                event_id=resolved_event_id,
            )
            outcome = SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                action="corrected",
                reason=extraction.reason or "unavailable",
                model_calls=calls,
            )
        elif extraction.status == EXTRACTION_STATUS_NO_SETTING_MATCH:
            outcome = await _maybe_fallback()
            outcome.model_calls = calls
        elif extraction.status == EXTRACTION_STATUS_MATCHED and (
            extraction.intent is None or extraction.reason == "invalid_value"
        ):
            matched_key = extraction.setting_key or ""
            if matched_key and service.is_turn_check_superseded_by_order(
                character_name,
                setting_key=matched_key,
                order=turn_order,
            ):
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="",
                    reason="stale",
                    setting_key=matched_key,
                    aborted_stale=True,
                    model_calls=calls,
                )
            else:
                # Matched a real SettingSpec, but value was omitted/invalid: NEVER fallback!
                receipt = loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)
                _deliver_notice(
                    mgr,
                    character_name=character_name,
                    lang=norm_lang,
                    text=texts["promised_failed"].format(receipt=receipt),
                    delivery_mode="proactive",
                    reason="promised_failed",
                    event_id=resolved_event_id,
                )
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="corrected",
                    reason="invalid_value",
                    setting_key=matched_key,
                    model_calls=calls,
                )
        else:
            assert extraction.intent is not None
            res = await service.dispatch_settings_action(
                source_id=(source_message_ref if isinstance(source_message_ref, str) else None) or resolved_event_id,
                character_name=character_name,
                lang=norm_lang,
                action=extraction.intent.action,
                request=resolved_task,
                raw_user_text=user_text,
                via="turn_check",
                websocket=getattr(mgr, "websocket", None),
                session_manager={character_name: mgr},
                ledger=active_ledger,
                abort_if_stale=_abort_if_stale,
                pre_extracted=extraction.intent,
                cached_voice_catalog=voice_catalog,
                turn_check_order=turn_order,
            )
            status = str(res.get("status") or "")
            res_key = str(res.get("setting_key") or extraction.setting_key or "")
            res_text = str(res.get("text") or "").strip()
            if status in ("applied", "rolled_back"):
                if effective_conversation_id and _is_same_live_conversation(
                    character_name,
                    mgr,
                    effective_conversation_id,
                    session_manager_getter=resolve_mgr,
                ):
                    _deliver_notice(
                        mgr,
                        character_name=character_name,
                        lang=norm_lang,
                        text=texts["filed"].format(receipt=res_text),
                        delivery_mode="passive",
                        reason="filed",
                        event_id=resolved_event_id,
                    )
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="applied",
                    reason=status,
                    setting_key=res_key,
                    model_calls=calls,
                )
            elif status == "card_sent":
                if effective_conversation_id and _is_same_live_conversation(
                    character_name,
                    mgr,
                    effective_conversation_id,
                    session_manager_getter=resolve_mgr,
                ):
                    _deliver_notice(
                        mgr,
                        character_name=character_name,
                        lang=norm_lang,
                        text=texts["card_sent"].format(receipt=res_text),
                        delivery_mode="passive",
                        reason="card_sent",
                        event_id=resolved_event_id,
                    )
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="card_sent",
                    reason=status,
                    setting_key=res_key,
                    model_calls=calls,
                )
            elif status in ("unchanged", "stale"):
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="",
                    reason=status,
                    setting_key=res_key,
                    aborted_stale=(status == "stale"),
                    model_calls=calls,
                )
            elif status == "invalid" and res.get("reason") == "no_setting_match":
                outcome = await _maybe_fallback()
                outcome.model_calls = calls
            else:
                # denied / guided / blocked / unavailable / drifted / failed / nothing_to_undo / invalid_value
                if not _is_same_live_conversation(
                    character_name,
                    mgr,
                    effective_conversation_id,
                    session_manager_getter=resolve_mgr,
                ):
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        action="",
                        reason="superseded_conversation",
                        setting_key=res_key,
                        aborted_stale=True,
                        model_calls=calls,
                    )
                elif (
                    float(clock()) - origin_created_at > SELF_SETTINGS_TURN_CHECK_TTL_SECONDS
                    or service.get_settings_write_generation(character_name) != gen0
                    or (
                        bool(res_key)
                        and service.is_turn_check_superseded_by_order(
                            character_name,
                            setting_key=res_key,
                            order=turn_order,
                            target_value=res.get("target_value"),
                        )
                    )
                ):
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        action="",
                        reason="stale",
                        setting_key=res_key,
                        aborted_stale=True,
                        model_calls=calls,
                    )
                else:
                    receipt = res_text or loc_self_settings(RESULT_INVALID_REQUEST, norm_lang)
                    _deliver_notice(
                        mgr,
                        character_name=character_name,
                        lang=norm_lang,
                        text=texts["promised_failed"].format(receipt=receipt),
                        delivery_mode="proactive",
                        reason="promised_failed",
                        event_id=resolved_event_id,
                    )
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        action="corrected",
                        reason=str(res.get("reason") or status or "promised_failed"),
                        setting_key=res_key,
                        model_calls=calls,
                    )

    # --- UNABLE ---
    elif verdict == "unable":
        extraction = await extract_turn_check_lookup_intent(
            request=resolved_task,
            raw_user_text=user_text,
            config_manager=config_manager,
        )
        calls = 1 if extraction.used_llm else 0
        if _abort_if_stale():
            outcome = SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                reason="stale",
                setting_key=extraction.setting_key or "",
                aborted_stale=True,
                model_calls=calls,
            )
        elif extraction.status == EXTRACTION_STATUS_UNAVAILABLE:
            # Unavailable extractor ends silently; NEVER falls back to external.
            outcome = SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                reason=extraction.reason or "unavailable",
                model_calls=calls,
            )
        elif extraction.status == EXTRACTION_STATUS_NO_SETTING_MATCH:
            outcome = await _maybe_fallback()
            outcome.model_calls = calls
        else:
            spec = resolve_setting_spec(extraction.setting_key)
            if spec is None:
                outcome = await _maybe_fallback()
                outcome.model_calls = calls
            else:
                superseded_target = _resolve_watermark_target_value(spec, extraction)
                if service.is_turn_check_superseded_by_order(
                    character_name,
                    setting_key=spec.key,
                    order=turn_order,
                    target_value=superseded_target,
                ):
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        reason="stale",
                        setting_key=spec.key,
                        aborted_stale=True,
                        model_calls=calls,
                    )
                else:
                    is_blocked, _summary = await service.inspect_setting_for_unable(
                        spec,
                        character_name=character_name,
                        lang=norm_lang,
                        session_manager={character_name: mgr},
                        config_manager=config_manager,
                        requested_value=extraction.claimed_value,
                        requested_value_provided=extraction.claimed_value_provided,
                    )
                    if _abort_if_stale() or service.is_turn_check_superseded_by_order(
                        character_name,
                        setting_key=spec.key,
                        order=turn_order,
                        target_value=superseded_target,
                    ):
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            reason="stale",
                            setting_key=spec.key,
                            aborted_stale=True,
                            model_calls=calls,
                        )
                    elif is_blocked:
                        # Accept valid refusals (DENIED / GUIDED / remote / C4 / no voices) silently.
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            action="",
                            reason="blocked_refusal_accepted",
                            setting_key=spec.key,
                            model_calls=calls,
                        )
                    else:
                        _deliver_notice(
                            mgr,
                            character_name=character_name,
                            lang=norm_lang,
                            text=texts["can_do"].format(task=resolved_task),
                            delivery_mode="proactive",
                            reason="can_do",
                            event_id=resolved_event_id,
                        )
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            action="corrected",
                            reason="can_do",
                            setting_key=spec.key,
                            model_calls=calls,
                        )

    # --- CLAIMED_DONE ---
    else:
        extraction = await extract_turn_check_lookup_intent(
            request=resolved_task,
            raw_user_text=user_text,
            raw_reply_text=reply_text,
            classify_claim_operation=True,
            config_manager=config_manager,
        )
        calls = 1 if extraction.used_llm else 0
        if _abort_if_stale():
            outcome = SelfSettingsTurnCheckOutcome(
                verdict=verdict,
                reason="stale",
                setting_key=extraction.setting_key or "",
                aborted_stale=True,
                model_calls=calls,
            )
        elif extraction.status == EXTRACTION_STATUS_UNAVAILABLE:
            known_spec = resolve_setting_spec(extraction.setting_key) if extraction.setting_key else None
            if known_spec is not None and service.is_turn_check_superseded_by_order(
                character_name,
                setting_key=known_spec.key,
                order=turn_order,
                target_value=None,
            ):
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    reason="stale",
                    setting_key=known_spec.key,
                    aborted_stale=True,
                    model_calls=calls,
                )
            elif known_spec is not None and not known_spec.is_writable:
                block_text = service.inspect_non_writable_block(known_spec, lang=norm_lang)
                _deliver_notice(
                    mgr,
                    character_name=character_name,
                    lang=norm_lang,
                    text=texts["claimed_not_writable"].format(task=resolved_task, reason=block_text),
                    delivery_mode="proactive",
                    reason="claimed_not_writable",
                    event_id=resolved_event_id,
                )
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="corrected",
                    reason="claimed_not_writable",
                    setting_key=known_spec.key,
                    model_calls=calls,
                )
            elif known_spec is not None and _has_waiting_card_for_setting(character_name, known_spec.key):
                _deliver_notice(
                    mgr,
                    character_name=character_name,
                    lang=norm_lang,
                    text=texts["still_waiting"].format(task=resolved_task),
                    delivery_mode="proactive",
                    reason="still_waiting",
                    event_id=resolved_event_id,
                )
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    action="corrected",
                    reason="still_waiting",
                    setting_key=known_spec.key,
                    model_calls=calls,
                )
            else:
                outcome = SelfSettingsTurnCheckOutcome(
                    verdict=verdict,
                    reason=extraction.reason or "unavailable",
                    setting_key=known_spec.key if known_spec is not None else (extraction.setting_key or ""),
                    model_calls=calls,
                )
        elif extraction.status == EXTRACTION_STATUS_NO_SETTING_MATCH:
            outcome = await _maybe_fallback()
            outcome.model_calls = calls
        else:
            spec = resolve_setting_spec(extraction.setting_key)
            if spec is None:
                outcome = await _maybe_fallback()
                outcome.model_calls = calls
            else:
                op_kind = (getattr(extraction, "operation_kind", "set") or "set").strip().lower()
                is_strict_undo = op_kind == "undo"
                is_restore_default = op_kind == "restore_default"
                has_default_target, default_target = (
                    service.resolve_default_reset_value(spec) if is_restore_default else (False, None)
                )
                is_supported_restore_default = is_restore_default and has_default_target
                superseded_target = _resolve_watermark_target_value(
                    spec,
                    extraction,
                    is_supported_restore_default=is_supported_restore_default,
                )
                if service.is_turn_check_superseded_by_order(
                    character_name,
                    setting_key=spec.key,
                    order=turn_order,
                    target_value=superseded_target,
                ):
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        reason="stale",
                        setting_key=spec.key,
                        aborted_stale=True,
                        model_calls=calls,
                    )
                elif not spec.is_writable:
                    block_text = service.inspect_non_writable_block(spec, lang=norm_lang)
                    _deliver_notice(
                        mgr,
                        character_name=character_name,
                        lang=norm_lang,
                        text=texts["claimed_not_writable"].format(task=resolved_task, reason=block_text),
                        delivery_mode="proactive",
                        reason="claimed_not_writable",
                        event_id=resolved_event_id,
                    )
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        action="corrected",
                        reason="claimed_not_writable",
                        setting_key=spec.key,
                        model_calls=calls,
                    )
                elif _has_waiting_card_for_setting(character_name, spec.key):
                    _deliver_notice(
                        mgr,
                        character_name=character_name,
                        lang=norm_lang,
                        text=texts["still_waiting"].format(task=resolved_task),
                        delivery_mode="proactive",
                        reason="still_waiting",
                        event_id=resolved_event_id,
                    )
                    outcome = SelfSettingsTurnCheckOutcome(
                        verdict=verdict,
                        action="corrected",
                        reason="still_waiting",
                        setting_key=spec.key,
                        model_calls=calls,
                    )
                else:
                    is_undo_claim = is_strict_undo or (is_restore_default and not has_default_target)
                    latest_fn = getattr(active_ledger, "latest_recent_applied_change", None)
                    recent_record: dict[str, Any] | None = None
                    recent_matched = False
                    if callable(latest_fn):
                        recent_record = await latest_fn(
                            character_name,
                            spec.key,
                            within_seconds=SELF_SETTINGS_CLAIMED_DONE_RECENT_SECONDS,
                            include_rollbacks=(is_undo_claim or is_supported_restore_default),
                            now_ts=float(clock()),
                        )
                        recent_matched = isinstance(recent_record, dict)
                        if recent_matched and is_undo_claim:
                            if str(recent_record.get("via") or "").strip().lower() != "rollback":
                                recent_matched = False
                    elif not is_undo_claim:
                        recent_matched = bool(
                            await active_ledger.has_recent_applied_change(
                                character_name,
                                spec.key,
                                within_seconds=SELF_SETTINGS_CLAIMED_DONE_RECENT_SECONDS,
                            )
                        )
                    if recent_matched and (isinstance(recent_record, dict) or is_supported_restore_default):
                        live_conv_settings: dict[str, Any] | None = None
                        if (
                            spec.key == "proactive.mode"
                            and isinstance(recent_record, dict)
                            and isinstance(recent_record.get("new_value"), dict)
                        ):
                            ok, current_val, live_conv_settings = await service.read_current_proactive_mode_snapshot(
                                character_name,
                                session_manager={character_name: mgr},
                            )
                        else:
                            ok, current_val = await service.read_current_setting_value(
                                spec,
                                character_name,
                                session_manager={character_name: mgr},
                            )
                        if ok:
                            if isinstance(recent_record, dict) and not _setting_value_matches(
                                spec,
                                current_val,
                                recent_record.get("new_value"),
                                live_conversation_settings=live_conv_settings,
                            ):
                                recent_matched = False
                            else:
                                if extraction.claimed_value_provided and extraction.claimed_value is not None:
                                    val_ok, coerced = await service.resolve_claimed_setting_value(
                                        spec,
                                        extraction.claimed_value,
                                        character_name=character_name,
                                        lang=norm_lang,
                                        config_manager=config_manager,
                                    )
                                    if val_ok and not _setting_value_matches(
                                        spec,
                                        current_val,
                                        coerced,
                                        live_conversation_settings=live_conv_settings,
                                    ):
                                        recent_matched = False
                                if recent_matched and is_supported_restore_default:
                                    val_ok, coerced = await service.resolve_claimed_setting_value(
                                        spec,
                                        None,
                                        character_name=character_name,
                                        lang=norm_lang,
                                        config_manager=config_manager,
                                    )
                                    if val_ok and not _setting_value_matches(
                                        spec,
                                        current_val,
                                        coerced,
                                        live_conversation_settings=live_conv_settings,
                                    ):
                                        recent_matched = False
                        elif is_supported_restore_default:
                            if isinstance(recent_record, dict):
                                rec_val = recent_record.get("new_value")
                                if spec.key == "proactive.mode" and isinstance(rec_val, dict):
                                    preset = PROACTIVE_PRESETS.get(default_target)
                                    if not (
                                        isinstance(preset, dict)
                                        and all(
                                            k in rec_val and value_matches(rec_val[k], v)
                                            for k, v in preset.items()
                                        )
                                    ):
                                        recent_matched = False
                                elif not value_matches(rec_val, default_target):
                                    recent_matched = False
                            else:
                                recent_matched = False
                    if _abort_if_stale() or service.is_turn_check_superseded_by_order(
                        character_name,
                        setting_key=spec.key,
                        order=turn_order,
                        target_value=superseded_target,
                    ):
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            reason="stale",
                            setting_key=spec.key,
                            aborted_stale=True,
                            model_calls=calls,
                        )
                    elif recent_matched:
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            action="",
                            reason="recent_ledger_match",
                            setting_key=spec.key,
                            model_calls=calls,
                        )
                    else:
                        _deliver_notice(
                            mgr,
                            character_name=character_name,
                            lang=norm_lang,
                            text=texts["no_record"].format(task=resolved_task),
                            delivery_mode="proactive",
                            reason="no_record",
                            event_id=resolved_event_id,
                        )
                        outcome = SelfSettingsTurnCheckOutcome(
                            verdict=verdict,
                            action="corrected",
                            reason="no_record",
                            setting_key=spec.key,
                            model_calls=calls,
                        )

    _log_route(
        path=path,
        character_name=character_name,
        verdict=verdict,
        raw_scope=raw_scope,
        effective_scope=effective_scope,
        promoted_by_guard=promoted_by_guard,
        outcome=outcome,
    )
    return outcome


async def handle_self_settings_turn_check_event(
    event: dict[str, Any],
    *,
    session_manager_getter: Callable[[str], Any] | None = None,
    ledger: SelfSettingsLedger | None = None,
    config_manager: Any = None,
    fallback_publisher: Callable[..., Awaitable[bool]] | None = None,
    clock: Callable[[], float] = time.time,
) -> SelfSettingsTurnCheckOutcome | None:
    """Adapt a ZMQ ``self_settings_turn_check`` event dict to :func:`handle_self_settings_turn_check`."""
    if not isinstance(event, dict):
        return None
    character_name = str(event.get("lanlan_name") or "").strip()
    verdict = str(event.get("verdict") or "").strip()
    user_text = event.get("user_text")
    reply_text = event.get("reply_text")
    if not character_name or not verdict or not isinstance(user_text, str):
        return None
    raw_created = event.get("created_at")
    try:
        created_at = float(raw_created) if raw_created is not None else None
    except (TypeError, ValueError):
        created_at = None
    try:
        dispatch_generation = int(event.get("dispatch_generation") or 0)
    except (TypeError, ValueError):
        dispatch_generation = 0
    raw_init_gen = event.get("settings_write_generation")
    if raw_init_gen is None:
        raw_init_gen = event.get("initial_write_generation")
    initial_write_generation = (
        raw_init_gen
        if isinstance(raw_init_gen, int) and not isinstance(raw_init_gen, bool)
        else None
    )

    return await handle_self_settings_turn_check(
        character_name=character_name,
        verdict=verdict,
        task=str(event.get("task") or ""),
        user_text=user_text,
        reply_text=reply_text if isinstance(reply_text, str) else "",
        lang=str(event.get("lang") or event.get("language") or "en"),
        event_id=str(event.get("event_id") or ""),
        conversation_id=event.get("conversation_id"),
        source_message_ref=event.get("source_message_ref"),
        dispatch_generation=dispatch_generation,
        looked_up_status=bool(event.get("looked_up_status")),
        allow_external_fallback=bool(event.get("allow_external_fallback")),
        created_at=created_at,
        raw_scope=str(event.get("raw_scope") or ""),
        effective_scope=str(event.get("effective_scope") or "settings"),
        promoted_by_guard=bool(event.get("promoted_by_guard")),
        path="nekopower_on",
        session_manager_getter=session_manager_getter,
        ledger=ledger,
        config_manager=config_manager,
        fallback_publisher=fallback_publisher,
        clock=clock,
        initial_write_generation=initial_write_generation,
    )


async def run_local_self_settings_turn_check(
    *,
    character_name: str,
    user_text: str,
    reply_text: str,
    lang: str = "en",
    conversation_id: str | None = None,
    source_message_ref: str | None = None,
    llm: Any = None,
    session_manager_getter: Callable[[str], Any] | None = None,
    ledger: SelfSettingsLedger | None = None,
    config_manager: Any = None,
    clock: Callable[[], float] = time.time,
    initial_write_generation: int | None = None,
    builtin_turn_serial: int | None = None,
    settings_gate: bool = True,
) -> SelfSettingsTurnCheckOutcome:
    """In-process NekoPower-OFF turn check reusing ``utils.turn_check.judge_turn_with_llm``.

    Always sets ``allow_external_fallback=False`` because NekoPower is disabled.
    ``builtin_turn_serial`` is the user turn being checked when the builtin
    keyword gate let it in (she called no toolkit in it); a ``builtin``
    verdict is then followed up by ``main_logic.toolkit.turn_check``, and is
    left alone otherwise. ``settings_gate`` is False when only that builtin
    gate let the turn in: a settings verdict is then left alone, as before
    the builtin gate existed.
    """
    from config.nekopower_settings import (
        TURN_CHECK_ENABLED,
        TURN_CHECK_REPLY_MAX_TOKENS,
        TURN_CHECK_USER_TEXT_MAX_TOKENS,
    )
    from utils.tokenize import truncate_to_tokens

    if not TURN_CHECK_ENABLED:
        return SelfSettingsTurnCheckOutcome(verdict="skipped", reason="disabled")

    bounded_user = truncate_to_tokens(" ".join(str(user_text or "").split()), TURN_CHECK_USER_TEXT_MAX_TOKENS)
    bounded_reply = truncate_to_tokens(" ".join(str(reply_text or "").split()), TURN_CHECK_REPLY_MAX_TOKENS)
    if not bounded_user or not bounded_reply:
        return SelfSettingsTurnCheckOutcome(verdict="skipped", reason="empty")

    norm_lang = normalize_self_settings_lang(lang)
    started_at = float(clock())
    resolve_mgr = session_manager_getter or _default_session_manager_getter
    start_mgr = resolve_mgr(character_name)
    start_cid = str(conversation_id or "").strip() or (get_live_conversation_id(start_mgr) or "")
    promise = _PendingPromise(start_mgr, start_cid) if settings_gate else None
    has_initial_gen = (
        isinstance(initial_write_generation, int)
        and not isinstance(initial_write_generation, bool)
    )
    gen0 = (
        int(initial_write_generation)
        if has_initial_gen
        else service.get_settings_write_generation(character_name)
    )
    if has_initial_gen and service.get_settings_write_generation(character_name) != gen0:
        outcome = SelfSettingsTurnCheckOutcome(verdict="skipped", reason="stale", aborted_stale=True)
        _log_route(
            path="nekopower_off",
            character_name=character_name,
            verdict="skipped",
            raw_scope="",
            effective_scope="",
            promoted_by_guard=False,
            outcome=outcome,
        )
        return outcome
    active_llm = llm or get_turn_check_llm()
    verdict = await judge_turn_with_llm(active_llm, bounded_user, bounded_reply, norm_lang)
    if verdict.kind == "none":
        outcome = SelfSettingsTurnCheckOutcome(verdict="none", model_calls=verdict.model_calls)
        _log_route(
            path="nekopower_off",
            character_name=character_name,
            verdict="none",
            raw_scope="",
            effective_scope="",
            promoted_by_guard=False,
            outcome=outcome,
        )
        return outcome

    task = verdict.task or bounded_user
    raw_scope = verdict.raw_scope
    effective_scope = verdict.scope or "external"
    promoted_by_guard = False
    if effective_scope == "external" and looks_like_strict_neko_setting(bounded_user, task):
        effective_scope = "settings"
        promoted_by_guard = True

    if effective_scope == "builtin" and builtin_turn_serial is not None:
        from main_logic.toolkit.turn_check import deliver_builtin_followup

        followed = deliver_builtin_followup(
            resolve_mgr(character_name),
            verdict=verdict.kind,
            lang=norm_lang,
            user_turn_serial=builtin_turn_serial,
            created_at=started_at,
            clock=clock,
        )
        outcome = SelfSettingsTurnCheckOutcome(
            verdict=verdict.kind,
            reason=f"builtin_{followed}",
            model_calls=verdict.model_calls,
        )
        _log_route(
            path="nekopower_off",
            character_name=character_name,
            verdict=verdict.kind,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    if effective_scope not in ("settings", "both") or not settings_gate:
        if not settings_gate and effective_scope in ("settings", "both"):
            reason = "settings_not_gated"
        elif effective_scope == "builtin":
            reason = "builtin_ignored_off"
        else:
            reason = "external_ignored_off"
        outcome = SelfSettingsTurnCheckOutcome(
            verdict=verdict.kind,
            reason=reason,
            model_calls=verdict.model_calls,
        )
        _log_route(
            path="nekopower_off",
            character_name=character_name,
            verdict=verdict.kind,
            raw_scope=raw_scope,
            effective_scope=effective_scope,
            promoted_by_guard=promoted_by_guard,
            outcome=outcome,
        )
        return outcome

    if verdict.kind == "promised" and promise is not None and (
        not await promise.ready(started_at, clock) or resolve_mgr(character_name) is not start_mgr
    ):
        return SelfSettingsTurnCheckOutcome(
            verdict=verdict.kind, reason="stale", model_calls=verdict.model_calls, aborted_stale=True,
        )

    outcome = await handle_self_settings_turn_check(
        character_name=character_name,
        verdict=verdict.kind,
        task=task,
        user_text=bounded_user,
        reply_text=bounded_reply,
        lang=norm_lang,
        event_id=uuid.uuid4().hex,
        conversation_id=start_cid,
        source_message_ref=source_message_ref,
        dispatch_generation=0,
        looked_up_status=False,
        allow_external_fallback=False,
        created_at=started_at,
        raw_scope=raw_scope,
        effective_scope=effective_scope,
        promoted_by_guard=promoted_by_guard,
        path="nekopower_off",
        session_manager_getter=session_manager_getter,
        ledger=ledger,
        config_manager=config_manager,
        clock=clock,
        initial_write_generation=gen0,
        bind_live_conversation_if_missing=False,
    )
    outcome.model_calls += verdict.model_calls
    return outcome
