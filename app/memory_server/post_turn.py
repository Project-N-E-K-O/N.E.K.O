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

"""Per-turn signals: the outbox op registration + the post-turn background
task (signal-loop counter bump, repetition sniffing, check_feedback and the
OFF-mode Stage-1 fallback). Registers the ``OP_POST_TURN_SIGNALS`` outbox
handler at import time.
"""

import asyncio
import math
import time
from datetime import datetime
from functools import wraps

from config import (
    IGNORED_REINFORCEMENT_DELTA,
    USER_CONFIRM_DELTA,
    USER_ENGAGED_DELTA,
    USER_REBUT_DELTA,
)
from memory.event_log import (
    EVIDENCE_SOURCE_USER_CONFIRM,
    EVIDENCE_SOURCE_USER_ENGAGE,
    EVIDENCE_SOURCE_USER_IGNORE,
    EVIDENCE_SOURCE_USER_REBUT,
)
from memory.reflection.surfacing import REFLECTION_FEEDBACK_KINDS
from memory.outbox import OP_POST_TURN_SIGNALS
from memory.message_sources import is_theater_memory_message, is_platform_owner_memory_message

from . import gates, locale_state, outbox_infra, runtime, signal_extraction
from ._shared import logger
from .rows import _extract_ai_response, _extract_user_messages


_character_post_turn_tasks: dict[str, set[asyncio.Task]] = {}


def _track_character_post_turn_task(
    lanlan_name: str,
    task: asyncio.Task,
) -> asyncio.Task:
    tasks = _character_post_turn_tasks.setdefault(lanlan_name, set())
    tasks.add(task)

    def _discard(done_task: asyncio.Task) -> None:
        tasks.discard(done_task)
        if not tasks and _character_post_turn_tasks.get(lanlan_name) is tasks:
            _character_post_turn_tasks.pop(lanlan_name, None)

    task.add_done_callback(_discard)
    return task


async def cancel_character_post_turn_tasks(lanlan_name: str) -> int:
    try:
        from memory.directive_extraction import forget_recent_lines
        forget_recent_lines(lanlan_name)
    except Exception:  # pragma: no cover - defensive
        pass
    tasks = [
        task
        for task in _character_post_turn_tasks.get(lanlan_name, ())
        if not task.done()
    ]
    for task in tasks:
        task.cancel()
    for task in tasks:
        try:
            await task
        except asyncio.CancelledError:
            pass
        except Exception as exc:
            logger.warning(
                "取消角色 %s 的 post-turn 任务时出现异常: %s",
                lanlan_name,
                exc,
            )
    return len(tasks)


def _with_language_context(func):
    """Run one post-turn operation with its persisted task-local locale."""

    @wraps(func)
    async def wrapped(
        *args,
        language: str | None = None,
        render_language: str | None = None,
        **kwargs,
    ):
        from utils.language_utils import is_supported_language_code, language_context

        if is_supported_language_code(language):
            # Persist first, then render under the locale that actually won the
            # causal-order check. A stale outbox item may carry a valid older
            # language even though record_character_prompt_locale correctly
            # refuses to replace a newer session locale.
            effective_language = await _wait_for_signal_locale_persistence(
                args[1],
                language=language,
                locale_order=kwargs.get("locale_order"),
            )
            with language_context(effective_language):
                return await func(*args, language=language, **kwargs)

        # A render locale is request-local replay context, not durable evidence.
        # Keep ``language`` missing so no signal-side locale write is attempted;
        # a newer durable character preference still wins over the recorded
        # fallback when replay runs after a restart.
        lanlan_name = args[1]
        selected = await asyncio.to_thread(
            locale_state.get_character_prompt_locale,
            lanlan_name,
        )
        if not is_supported_language_code(selected):
            selected = render_language
        with language_context(selected):
            return await func(*args, language=language, **kwargs)

    return wrapped


async def _spawn_outbox_post_turn_signals(
    lanlan_name: str,
    messages: list,
    *,
    language: str | None = None,
    render_language: str | None = None,
    locale_admission_order: int | None = None,
) -> asyncio.Task:
    """Register the per-turn signals background task in the outbox and spawn it.

    "per-turn signals" = counter bump (for the batch loop's counting) + repetition
    sniffing + check_feedback + OFF-mode Stage-1 fallback; see
    ``_run_post_turn_signals``. The registered payload contains the whole turn's
    conversation serialized via messages_to_dict, replayable at restart.
    """
    # Before the first await: this is where a character's turns are seen in
    # the order they were accepted. The ban-topic extraction later runs
    # concurrently with other turns, so its context is captured now.
    try:
        from memory.directive_extraction import snapshot_directive_context

        directive_context = snapshot_directive_context(lanlan_name, messages)
    except Exception as e:  # pragma: no cover - defensive: never block the turn's signals
        logger.debug(f"[MemoryServer] 话题禁令上下文快照失败: {type(e).__name__}")
        directive_context = []
    from .locale_state import (
        PromptLocalePersistenceError,
        allocate_character_prompt_locale_order,
        reserve_character_prompt_locale_order,
    )
    from utils.cloudsave_runtime import MaintenanceModeError
    from utils.language_utils import (
        is_supported_language_code,
        normalize_language_code,
    )
    from utils.llm_client import messages_to_dict

    has_explicit_language = is_supported_language_code(language)
    locale_order = None
    if has_explicit_language:
        if not isinstance(locale_admission_order, int) or isinstance(
            locale_admission_order,
            bool,
        ):
            locale_admission_order = allocate_character_prompt_locale_order(
                lanlan_name,
            )
        try:
            locale_order = await asyncio.to_thread(
                reserve_character_prompt_locale_order,
                lanlan_name,
                order=locale_admission_order,
            )
        except (MaintenanceModeError, PromptLocalePersistenceError) as exc:
            # The conversation rows may already be durable when a cloud operation
            # closes the write fence or its sidecar commit is invalidated. Locale
            # ordering is auxiliary metadata, so a late failure must not report the
            # whole turn as failed and make the main server resend it. The durable
            # outbox marker retries the reservation before any locale-bearing
            # maintenance signal is allowed to complete.
            logger.info(
                "[PromptLocale] %s: reservation deferred while cloudsave is fenced: %s",
                lanlan_name,
                exc,
            )
    payload = {
        'messages': messages_to_dict(messages),
        # When the turn happened: a replay after a restart can run much
        # later, and the pinned-fact section dates its entries by the turn.
        'turn_at': time.time(),
        # Lines from the turns before this one, for the ban-topic extraction
        # (see snapshot_directive_context).
        'directive_context': directive_context,
    }
    if has_explicit_language:
        if locale_order is not None:
            payload['locale_order'] = locale_order
        else:
            payload['locale_order_deferred'] = True
            payload['locale_admission_order'] = locale_admission_order
        # Persist the locale with the work item: after a memory_server restart,
        # replay must not re-resolve from a neutral process locale and switch
        # the same conversation window back to English.
        #
        # Callers must pass the locale the client actually declared, NOT the
        # value resolved for the in-flight request. Persisting a locale this
        # process merely *guessed* would freeze that guess into outbox.ndjson:
        # replay would keep reusing it even after the detection itself is fixed,
        # whereas omitting the key lets replay re-resolve against the then-current
        # process language (the pre-outbox behaviour).
        payload['language'] = language
    elif is_supported_language_code(render_language):
        # Unlike the process-global fallback, this is explicit request context
        # for the queued turn. Persist it separately so restart replay can render
        # the same work without declaring or writing a character preference.
        payload['render_language'] = normalize_language_code(
            render_language,
            format='full',
        )
    async with outbox_infra._outbox_enqueue(lanlan_name):
        try:
            op_id = await runtime.outbox.aappend_pending(lanlan_name, OP_POST_TURN_SIGNALS, payload)
        except Exception as e:
            # Preserve the one-shot fallback when the durable write fails.
            logger.warning(
                f"[Outbox] {lanlan_name}: append_pending 失败，降级为内存任务: "
                f"{type(e).__name__}: {e}"
            )
        else:
            op = {'op_id': op_id, 'type': OP_POST_TURN_SIGNALS, 'payload': payload}
            return outbox_infra._spawn_outbox_op(
                lanlan_name, op_id, outbox_infra._run_outbox_op(lanlan_name, op),
            )
    if has_explicit_language and locale_order is None:
        operation = _run_post_turn_signals_after_locale_reservation(
            messages,
            lanlan_name,
            language=language,
            admission_order=locale_admission_order,
            locale_only=not messages,
            directive_context=directive_context,
        )
    else:
        operation = _run_post_turn_signals(
            messages,
            lanlan_name,
            language=language,
            render_language=payload.get('render_language'),
            locale_order=locale_order,
            locale_only=not messages,
            directive_context=directive_context,
        )
    return _track_character_post_turn_task(
        lanlan_name,
        runtime._spawn_background_task(operation),
    )


async def _wait_for_character_prompt_locale_order(
    lanlan_name: str,
    *,
    admission_order: int | None,
) -> int:
    """Wait until the deferred locale reservation is durably committed."""
    from .locale_state import (
        PromptLocaleInvalidatedError,
        reserve_character_prompt_locale_order,
    )
    from utils.cloudsave_runtime import MaintenanceModeError

    if not isinstance(admission_order, int) or isinstance(admission_order, bool):
        # Legacy outbox rows predate admission-order persistence, so they must
        # sort before every ordered turn. Allocating here would put a replayed
        # old locale above the durable high-water mark and let it overwrite a
        # newer session locale.
        admission_order = 0
    while True:
        try:
            return await asyncio.to_thread(
                reserve_character_prompt_locale_order,
                lanlan_name,
                order=admission_order,
            )
        except (MaintenanceModeError, PromptLocaleInvalidatedError):
            await asyncio.sleep(0.25)


async def _run_post_turn_signals_after_locale_reservation(
    messages: list,
    lanlan_name: str,
    *,
    language: str | None = None,
    admission_order: int | None,
    locale_only: bool = False,
    conversation_at: datetime | None = None,
    activity_op_id: str | None = None,
    directive_context: list | None = None,
):
    locale_order = await _wait_for_character_prompt_locale_order(
        lanlan_name,
        admission_order=admission_order,
    )
    return await _run_post_turn_signals(
        messages,
        lanlan_name,
        language=language,
        locale_order=locale_order,
        locale_only=locale_only,
        conversation_at=conversation_at,
        activity_op_id=activity_op_id,
        directive_context=directive_context,
    )


async def _wait_for_signal_locale_persistence(
    lanlan_name: str,
    *,
    language: str | None,
    locale_order: int | None,
) -> str | None:
    """Return the effective locale after this ordered write is durable."""
    from .locale_state import PromptLocaleInvalidatedError
    from utils.cloudsave_runtime import MaintenanceModeError

    while True:
        try:
            return await asyncio.to_thread(
                signal_extraction._signal_check_persist_locale,
                lanlan_name,
                language=language,
                locale_order=locale_order,
            )
        except (MaintenanceModeError, PromptLocaleInvalidatedError):
            await asyncio.sleep(0.25)


async def _resolve_corrections_with_subject_locale(lanlan_name: str) -> int:
    return await runtime.persona_manager.resolve_corrections(
        lanlan_name,
        prompt_locale_resolver=lambda subject: (
            locale_state.aget_subject_prompt_locale(lanlan_name, subject)
        ),
    )


async def _record_pinned_mentions(
    lanlan_name: str,
    ai_response: str,
    *,
    conversation_at: datetime | None = None,
) -> None:
    """Start the mention cooldown of the pinned entries a reply of hers brought up."""
    store = runtime.pinned_fact_store
    if store is None or not ai_response:
        return
    now = None
    if conversation_at is not None:
        try:
            now = min(conversation_at.timestamp(), time.time())
        except (OSError, OverflowError, ValueError):
            now = None
    await store.arecord_mentions(lanlan_name, ai_response, now=now)


async def _record_user_profile_activity(
    lanlan_name: str,
    *,
    conversation_at: datetime | None = None,
    op_id: str | None = None,
) -> None:
    """Record one private-chat user utterance timestamp into the 0-LLM rhythm buckets."""
    store = getattr(runtime, "user_profile_store", None)
    if store is None:
        return
    at_ts = None
    if conversation_at is not None:
        try:
            at_ts = min(conversation_at.timestamp(), time.time())
        except (OSError, OverflowError, ValueError):
            at_ts = None
    try:
        await store.arecord_user_activity(lanlan_name, at=at_ts, op_id=op_id)
    except Exception as exc:
        logger.debug(f"[MemoryServer] user_profile 活跃节律更新失败: {type(exc).__name__}")


@_with_language_context
async def _run_post_turn_signals(
    messages: list,
    lanlan_name: str,
    *,
    language: str | None = None,
    locale_order: int | None = None,
    locale_only: bool = False,
    conversation_at: datetime | None = None,
    activity_op_id: str | None = None,
    directive_context: list | None = None,
):
    """Background async: per-turn signals at every turn end. Failures are skipped silently.

    Responsibilities (in step order):
      0. counter bump — +1 to ``_periodic_signal_extraction_loop``'s turn counter,
         so the batch loop triggers Stage-1+Stage-2 at 10 accumulated turns
      1. OFF-mode Stage-1 fallback — when powerful_memory is off the batch loop is
         fully stopped, and per-turn ``fact_store.extract_facts`` is the only
         fallback for fact extraction (not run in ON-mode; left to the batch loop)
      2. repetition sniffing — local BM25, §2.6 5h-window suppress; 2b. the
         same for the pinned section (its mention cooldown)
      3. check_feedback — detects user feedback on surfaced reflections (LLM runs
         only when surfaced has pending entries) + NEGATIVE_KEYWORDS hits trigger
         the LLM target check
      3.4 ban-topic directives — explicit-cue prefilter, one small model call
         on a hit (runs with powerful_memory off too)

    Naming history — this function was introduced in PR-1 (RFC #928) as
    ``_extract_facts_and_check_feedback``, when step 1 still unconditionally ran
    ``fact_store.extract_facts`` (Stage-1) every turn. RFC §3.4.3 verbatim: "do
    **not** run extract_facts every turn on the conversation hot path — too
    expensive. Move to background scheduling" — PR #1346 split ON-mode Stage-1 out
    into ``_periodic_signal_extraction_loop``, step 1 degraded to the OFF-mode
    fallback, and this follow-up renamed the symbols (including the outbox spawn
    helper / handler / op constant) to ``post_turn_signals`` to match the actual
    semantics. The **string value** of ``OP_POST_TURN_SIGNALS`` remains
    ``"extract_facts"`` (the outbox.ndjson wire format is immutable).
    """
    # Theater originals enter recent/time-index memory, but must not impersonate real-chat participation facts, feedback
    # judgments, or neko disclosure statistics; mixed batches pass only normal messages to those downstream paths.
    # The live Core copy is kept in history, but the platform consolidator
    # owns owner-DM fact extraction. Do not extract that same turn twice.
    ordinary_messages = [
        message for message in messages
        if not is_theater_memory_message(message)
    ]
    extractable_messages = [
        message for message in ordinary_messages
        if not is_platform_owner_memory_message(message)
    ]
    fact_user_msgs = _extract_user_messages(extractable_messages)
    user_msgs = _extract_user_messages(ordinary_messages)

    # Count this turn toward signal-extraction trigger (RFC §3.4.3); batch loop
    # triggers _signal_check_one after accumulating N turns via this counter.
    # Bump only if user spoke, deliberately excluding AI-only/proactive turns:
    # path A extracts user_observation, yielding nothing without user input;
    # path B piggybacks A triggers rather than scheduling independently, so likewise runs
    # only in user-engaged windows. Product thesis: "90% carefree";
    # AI monologues ignored by users belong to inexpensive layer, never automatically become facts polluting
    # memory; only user-confirmed material upgrades to the divine-intervention layer.
    if locale_only:
        return
    if user_msgs:
        try:
            signal_extraction._signal_check_record_turn(lanlan_name)
        except Exception as e:
            # Best-effort counter bump; a failure here only delays the next
            # signal-extraction cycle — not worth interrupting conversation flow.
            logger.debug(f"[MemoryServer] signal-check turn counter 更新失败: {e}")
        await _record_user_profile_activity(
            lanlan_name,
            conversation_at=conversation_at,
            op_id=activity_op_id,
        )

    # Strong-memory switch gates this turn's evidence-related paths (promote/negative-keyword/
    # corrections). check_feedback still runs; proactive-chat responses are a core channel.
    powerful_enabled = await gates._ais_powerful_memory_enabled()

    # Step 1: per-turn Stage-1 extraction runs only with powerful_memory disabled
    # (OFF-mode baseline fallback). ON mode delegates all extraction to
    # ``_periodic_signal_extraction_loop`` for batch Stage-1+Stage-2 (RFC §3.4.3:
    # avoid costly per-turn extract_facts on conversation path; schedule background batches
    # with context, improving quality and lowering cost).
    #
    # OFF mode stops the entire batch loop (see _periodic_signal_extraction_loop's
    # `if not powerful_enabled: continue`); skipping here too leaves facts.json
    # with no update path, regression caught by chatgpt-codex-connector on PR #1346.
    # OFF mode retains legacy per-turn Stage-1 for basic fact accumulation.
    # Only the user's own messages go in, like ON mode's path A: the basic
    # prompt has no source field, so every fact it returns is stored as the
    # user's (user_observation), and the AI's lines would turn its own words
    # into "the user said". A batch with no user message (unanswered proactive
    # speech, pure theater) extracts nothing: what the user never engaged with
    # does not become memory.
    if not powerful_enabled and fact_user_msgs:
        user_messages = [
            message for message in extractable_messages
            if getattr(message, 'type', '') == 'human'
        ]
        try:
            await runtime.fact_store.extract_facts(
                user_messages, lanlan_name, conversation_at=conversation_at,
            )
        except Exception as e:
            logger.warning(f"[MemoryServer] OFF-mode 事实提取失败: {e}")

    ai_response = ""
    try:
        # 2. Global repetition sniffing: scan AI responses for repeated persona entries +
        #    confirmed reflections (§2.6 five-hour suppression window, orthogonal mechanisms).
        #    Local BM25, no LLM; per-turn processing necessary because five-hour window
        #    depends on immediate updates.
        ai_response = _extract_ai_response(ordinary_messages)
        if ai_response:
            await runtime.persona_manager.arecord_mentions(lanlan_name, ai_response)
            await runtime.reflection_engine.arecord_mentions(lanlan_name, ai_response)
    except Exception as e:
        logger.warning(f"[MemoryServer] 复读嗅探失败: {e}")

    try:
        # 2b. The same sniffing for the pinned section (private chat only, like
        #     this whole flow): what she just brought up enters its mention
        #     cooldown, so a resident fact or promise is not raised every turn.
        await _record_pinned_mentions(
            lanlan_name,
            ai_response or _extract_ai_response(ordinary_messages),
            conversation_at=conversation_at,
        )
    except Exception as e:
        logger.warning(f"[MemoryServer] 常驻区复读嗅探失败: {type(e).__name__}")

    try:
        # 3. Check user feedback on previously surfaced reflections and dispatch evidence signals.
        surfaced = await runtime.reflection_engine.aload_surfaced(lanlan_name)
        pending_surfaced = [s for s in surfaced if s.get('feedback') is None]
        if pending_surfaced and user_msgs:
            feedbacks = await runtime.reflection_engine.check_feedback(lanlan_name, user_msgs)
            if feedbacks is not None:
                # Build id→feedback map for quick lookup
                fb_map: dict[str, str] = {}
                for fb in feedbacks:
                    if not isinstance(fb, dict):
                        continue
                    rid = fb.get('reflection_id')
                    kind = fb.get('feedback')
                    if rid and kind in REFLECTION_FEEDBACK_KINDS:
                        fb_map[rid] = kind

                # RFC §3.1.5: confirmed → reinforcement += 1; denied →
                # disputation += 1; ignored → reinforcement += -0.2;
                # engaged (chatted on without a yes) → reinforcement += 0.3,
                # which is not the user's backing (awaits_user_signal).
                # pending→confirmed/denied state transitions happen in the
                # score-driven auto_promote_stale path (not here).
                #
                # Retry semantics caveat: `check_feedback` above already
                # persisted the feedback decision into `surfaced.json`, so
                # a downstream aapply_signal / areject_promotion failure
                # here won't be re-tried next cycle (surfaced.feedback !=
                # None skips the row). PR-1 accepts best-effort with WARN
                # logs; a follow-up would move these side-effects behind an
                # outbox op so they survive transient failures. Tracked for
                # PR-2+ decay/archive work.
                for rid, kind in fb_map.items():
                    if kind == 'confirmed':
                        delta = {'reinforcement': USER_CONFIRM_DELTA}
                        source = EVIDENCE_SOURCE_USER_CONFIRM
                    elif kind == 'engaged':
                        delta = {'reinforcement': USER_ENGAGED_DELTA}
                        source = EVIDENCE_SOURCE_USER_ENGAGE
                    elif kind == 'denied':
                        delta = {'disputation': USER_REBUT_DELTA}
                        source = EVIDENCE_SOURCE_USER_REBUT
                    else:  # ignored
                        delta = {'reinforcement': IGNORED_REINFORCEMENT_DELTA}
                        source = EVIDENCE_SOURCE_USER_IGNORE
                    try:
                        await runtime.reflection_engine.aapply_signal(
                            lanlan_name, rid, delta, source=source,
                        )
                    except Exception as e:
                        # Signal lost this turn (see caveat above). Warn so
                        # operators can spot transient LLM / disk issues.
                        logger.warning(
                            f"[MemoryServer] {lanlan_name}: aapply_signal "
                            f"({rid}, {kind}) 失败，此次反馈 signal 已丢失: {e}"
                        )

                # denied still calls areject_promotion for status transition, retaining
                # existing surfaced registration + reflection status='denied' behavior.
                for rid, kind in fb_map.items():
                    if kind == 'denied':
                        try:
                            await runtime.reflection_engine.areject_promotion(lanlan_name, rid)
                        except Exception as e:
                            logger.warning(
                                f"[MemoryServer] areject_promotion 失败 "
                                f"{rid}，此次 denial 未转入 status: {e}"
                            )

                # Let later scans advance pending→confirmed. Strong-memory setting selects path:
                #   Enabled → score-driven + merge LLM.
                #   Disabled → time-driven (14-day confirm + 14-day promote, no LLM).
                try:
                    if powerful_enabled:
                        await runtime.reflection_engine.aauto_promote_stale(lanlan_name)
                    else:
                        await runtime.reflection_engine.aauto_promote_time_driven(lanlan_name)
                except Exception as e:
                    logger.debug(
                        f"[MemoryServer] {lanlan_name}: auto_promote 失败: {e}"
                    )
    except Exception as e:
        logger.warning(f"[MemoryServer] 反馈检查失败: {e}")

    try:
        # 3.4 Ban-topic directives: model-free prefilter over this turn's
        # ordinary user lines, and one small background call only on a hit
        # (memory.directive_extraction). Deliberately outside the
        # powerful-memory switch, unlike 3.5 below and the habitual-phrase
        # review: "stop bringing X up" is a basic conversation boundary the
        # user stated outright, not a memory-quality feature. Theater lines
        # are already out of ordinary_messages, so acted lines never count.
        # Context comes from the snapshot taken when the turn was accepted
        # (``directive_context``), not from whatever earlier turns have
        # finished by now.
        if user_msgs:
            from memory.directive_extraction import aextract_and_record_directives
            from utils.language_utils import get_global_language_full
            _track_character_post_turn_task(
                lanlan_name,
                runtime._spawn_background_task(
                    aextract_and_record_directives(
                        lanlan_name, ordinary_messages, get_global_language_full(),
                        context=directive_context,
                        conversation_at=conversation_at,
                        turn_id=activity_op_id,
                    ),
                ),
            )
    except Exception as e:
        logger.debug(f"[MemoryServer] 话题禁令抽取派发失败: {type(e).__name__}")

    if powerful_enabled:
        try:
            # 3.5 Negative-keyword hook (§3.4.5): matches dispatch asynchronous small-LLM tasks.
            # Strong memory disabled → skip entirely (extra LLM path introduced by evidence RFC).
            if user_msgs:
                from utils.language_utils import get_global_language_full
                # Post-turn-derived child tasks register per character too:
                # cancelling only parent on release lets children keep writing old-name
                # disputation/reflection state after hold.
                _track_character_post_turn_task(
                    lanlan_name,
                    runtime._spawn_background_task(
                        signal_extraction._amaybe_trigger_negative_keyword_hook(
                            lanlan_name, user_msgs, get_global_language_full(),
                        ),
                    ),
                )
        except Exception as e:
            logger.debug(f"[MemoryServer] 负面关键词 hook 派发失败: {e}")

        try:
            # 4. Review conflict queue if corrections are pending.
            # Strong memory disabled → no batch LLM review (queue accumulates until reenabled).
            resolved = await _resolve_corrections_with_subject_locale(lanlan_name)
            if resolved:
                logger.info(f"[MemoryServer] {lanlan_name}: 审视了 {resolved} 条 persona 矛盾")
        except Exception as e:
            logger.warning(f"[MemoryServer] 矛盾审视失败: {e}")


def _payload_turn_time(payload: dict) -> datetime | None:
    """The turn time a post-turn payload recorded; None for payloads that predate it."""
    raw = payload.get('turn_at')
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    if not math.isfinite(raw) or raw <= 0:
        return None
    try:
        return datetime.fromtimestamp(raw)
    except (OverflowError, OSError, ValueError):
        return None


async def _outbox_post_turn_signals_handler(lanlan_name: str, payload: dict) -> None:
    """Outbox handler for OP_POST_TURN_SIGNALS: restore messages from the payload and run
    ``_run_post_turn_signals``.

    Sources of idempotency:
      - fact_store.extract_facts (OFF-mode fallback) dedups facts internally via
        SHA-256; repeated extraction produces no duplicate facts.
      - arecord_mentions is a monotonically accumulating counter; replay slightly
        inflates mention counts (acceptable at-least-once semantics).
      - check_feedback naturally catches up next time — a reflection's
        surfaced/feedback lists are persisted.
      - resolve_corrections protects idempotency internally via processed_indices.
    """
    from utils.llm_client import messages_from_dict

    from utils.language_utils import is_supported_language_code

    raw = payload.get('messages') or []
    messages = messages_from_dict(raw) if raw else []
    language = payload.get('language')
    render_language = (
        payload.get('render_language')
        if not is_supported_language_code(language)
        else None
    )
    if not is_supported_language_code(render_language):
        render_language = None
    if not messages and not is_supported_language_code(language):
        return
    # Only payloads that recorded their turn time pass it on; older ones
    # carry no such information and are extracted as "now", as before.
    turn_time = _payload_turn_time(payload)
    dated = {'conversation_at': turn_time} if turn_time is not None else {}
    op_id = outbox_infra.get_current_outbox_op_id()
    if op_id:
        dated['activity_op_id'] = op_id
    if isinstance(payload.get('directive_context'), list):
        dated['directive_context'] = payload['directive_context']
    if payload.get('locale_order_deferred'):
        kwargs = {
            'language': language,
            'admission_order': payload.get('locale_admission_order'),
            **dated,
        }
        if not messages:
            kwargs['locale_only'] = True
        await _run_post_turn_signals_after_locale_reservation(
            messages,
            lanlan_name,
            **kwargs,
        )
        return
    kwargs = {
        'language': language,
        'locale_order': payload.get('locale_order'),
        **dated,
    }
    if render_language is not None:
        kwargs['render_language'] = render_language
    if not messages:
        kwargs['locale_only'] = True
    await _run_post_turn_signals(messages, lanlan_name, **kwargs)


outbox_infra.register_outbox_handler(OP_POST_TURN_SIGNALS, _outbox_post_turn_signals_handler)
