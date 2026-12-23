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
"""Surfacing methods for the memory manager."""

from __future__ import annotations





import asyncio
from datetime import datetime, timedelta



from memory.evidence import evidence_score
from memory.introspection import is_permanently_suppressed


from utils.file_utils import (
    robust_json_loads,
)


from utils.token_tracker import set_call_type
from utils.tokenize import (
    count_tokens,
    truncate_to_tokens,
)

from memory.persona import (
    SUPPRESS_COOLDOWN_HOURS,
    SUPPRESS_MENTION_LIMIT,
    SUPPRESS_WINDOW_HOURS,
    _is_mentioned,
)

from memory.stop_names import acollect_stop_names, collect_stop_names




from memory._reflection.selection import (
    filter_active_confirmed,
    filter_followup_candidates,
    followup_render_key,
    in_window,
    record_mentions,
    update_suppressions,
)

from memory._reflection.transitions import (
    apply_batch_mark,
    apply_mark_surfaced_handled,
    apply_promotion_status,
)

from ._shared import (
    logger,
    REFLECTION_TERMINAL_STATUSES,
    REFLECTION_COOLDOWN_MINUTES,
)

# Verdicts REFLECTION_FEEDBACK_PROMPT asks for, and the only ones written to
# surfaced.json or turned into evidence (app/memory_server/post_turn.py).
# "engaged" = went on with the topic or let it stand, without saying yes.
REFLECTION_FEEDBACK_KINDS = frozenset({'confirmed', 'engaged', 'denied', 'ignored'})
# Verdicts accepted by periodic confirmed-reflection rebuttal checks.
_REBUTTAL_FEEDBACK_KINDS = frozenset({'denied', 'ignored'})
# Total token cap for user messages fed to feedback/rebuttal checks (each
# message is first capped individually at RECENT_PER_MESSAGE_MAX_TOKENS).
_FEEDBACK_MESSAGES_MAX_TOKENS = 4000


def _build_reflection_chunks_within_token_budget(
    items: list[dict],
    *,
    id_key: str,
    text_max_tokens: int,
    render_max_tokens: int,
) -> list[tuple[list[str], list[str]]]:
    """Build bounded reflection chunks sequentially within ``render_max_tokens``.

    Each item is truncated and token-counted once; every chunk advances by at
    least one item for forward progress and keeps its rendered lines within
    ``render_max_tokens``.
    """
    separator_cost = count_tokens("\n")
    chunks: list[tuple[list[str], list[str]]] = []
    current_ids: list[str] = []
    current_lines: list[str] = []
    used = 0
    for item in items:
        rid = item[id_key]
        prefix = f"- [{rid}] "
        per_text_budget = text_max_tokens
        if render_max_tokens > 0:
            max_body = max(1, render_max_tokens - count_tokens(prefix))
            per_text_budget = min(text_max_tokens, max_body)
        line = (
            f"{prefix}"
            f"{truncate_to_tokens(str(item.get('text') or ''), per_text_budget)}"
        )
        line_cost = count_tokens(line)
        added_cost = line_cost + (separator_cost if current_lines else 0)
        if current_lines and used + added_cost > render_max_tokens:
            chunks.append((current_ids, current_lines))
            current_ids = [rid]
            current_lines = [line]
            used = line_cost
        else:
            current_ids.append(rid)
            current_lines.append(line)
            used += added_cost
    if current_lines:
        chunks.append((current_ids, current_lines))
    return chunks


def _select_latest_messages_within_token_budget(
    user_messages: list[str],
    *,
    per_message_max_tokens: int,
    messages_max_tokens: int,
) -> str:
    """Keep the newest user messages fitting within ``messages_max_tokens``.

    Scans from the end so recent user turns are prioritized, stops encoding
    older messages as soon as the budget boundary is reached, and restores
    original chronological order.
    """
    separator_cost = count_tokens("\n")
    effective_per_msg = (
        min(per_message_max_tokens, messages_max_tokens)
        if messages_max_tokens > 0 else per_message_max_tokens
    )
    kept_reversed: list[str] = []
    used = 0
    for raw_msg in reversed(user_messages):
        capped = truncate_to_tokens(str(raw_msg or ''), effective_per_msg)
        cost = count_tokens(capped) + (separator_cost if kept_reversed else 0)
        if kept_reversed and used + cost > messages_max_tokens:
            break
        kept_reversed.append(capped)
        used += cost
    kept_reversed.reverse()
    return "\n".join(kept_reversed)


def _build_message_chunks_within_token_budget(
    user_messages: list[str],
    *,
    per_message_max_tokens: int,
    messages_max_tokens: int,
) -> list[list[str]]:
    """Partition all user messages into bounded chunks in a single pass."""
    separator_cost = count_tokens("\n")
    effective_per_msg = (
        min(per_message_max_tokens, messages_max_tokens)
        if messages_max_tokens > 0 else per_message_max_tokens
    )
    chunks: list[list[str]] = []
    current: list[str] = []
    used = 0
    for raw_msg in user_messages:
        capped = truncate_to_tokens(str(raw_msg or ''), effective_per_msg)
        cost = count_tokens(capped)
        added_cost = cost + (separator_cost if current else 0)
        if current and used + added_cost > messages_max_tokens:
            chunks.append(current)
            current = [capped]
            used = cost
        else:
            current.append(capped)
            used += added_cost
    if current:
        chunks.append(current)
    return chunks


def _prepare_feedback_check_inputs(
    pending_surfaced: list[dict],
    user_messages: list[str],
    *,
    reflection_text_max_tokens: int,
    reflection_render_max_tokens: int,
    per_message_max_tokens: int,
    messages_max_tokens: int,
) -> tuple[list[tuple[list[str], list[str]]], str]:
    """Prepare token-bounded reflection chunks and newest user messages."""
    reflection_chunks = _build_reflection_chunks_within_token_budget(
        pending_surfaced,
        id_key='reflection_id',
        text_max_tokens=reflection_text_max_tokens,
        render_max_tokens=reflection_render_max_tokens,
    )
    messages_text = _select_latest_messages_within_token_budget(
        user_messages,
        per_message_max_tokens=per_message_max_tokens,
        messages_max_tokens=messages_max_tokens,
    )
    return reflection_chunks, messages_text


def _prepare_rebuttal_check_inputs(
    eligible: list[dict],
    user_messages: list[str],
    *,
    reflection_text_max_tokens: int,
    reflection_render_max_tokens: int,
    per_message_max_tokens: int,
    messages_max_tokens: int,
) -> tuple[list[tuple[list[str], list[str]]], list[list[str]]]:
    """Prepare token-bounded reflection chunks and message chunks for rebuttal."""
    reflection_chunks = _build_reflection_chunks_within_token_budget(
        eligible,
        id_key='id',
        text_max_tokens=reflection_text_max_tokens,
        render_max_tokens=reflection_render_max_tokens,
    )
    message_chunks = _build_message_chunks_within_token_budget(
        user_messages,
        per_message_max_tokens=per_message_max_tokens,
        messages_max_tokens=messages_max_tokens,
    )
    return reflection_chunks, message_chunks


class SurfacingMixin:
    @staticmethod
    def _in_window(ts_str: str, cutoff: datetime) -> bool:
        return in_window(ts_str, cutoff)

    @classmethod
    def _apply_record_reflection_mentions(
        cls,
        reflections: list[dict],
        response_text: str,
        stop_names: list[str] | None = None,
    ) -> bool:
        """When the AI response mentions any **confirmed** reflection's text →
        increment recent_mentions. Pending reflections are by design "the AI
        probing proactively"; suppressing them would break the mechanism — so
        only confirmed ones are scanned. Semantics aligned with
        persona._apply_record_mentions.

        ``stop_names`` are stripped before ``_is_mentioned``, so the
        ever-present master/character + nicknames don't get unrelated reflections
        judged as mentioned.
        """
        return record_mentions(
            reflections,
            response_text,
            stop_names=stop_names,
            now=datetime.now(),
            window_hours=SUPPRESS_WINDOW_HOURS,
            mention_limit=SUPPRESS_MENTION_LIMIT,
            is_mentioned=_is_mentioned,
            is_in_window=cls._in_window,
        )

    @classmethod
    def _apply_update_reflection_suppressions(
        cls, reflections: list[dict],
    ) -> bool:
        def _log_bad_timestamp(value: str, error: Exception) -> None:
            logger.debug(
                f"[Reflection] suppressed_at 解析失败 ({value!r}): {error}"
            )

        return update_suppressions(
            reflections,
            now=datetime.now(),
            window_hours=SUPPRESS_WINDOW_HOURS,
            cooldown_hours=SUPPRESS_COOLDOWN_HOURS,
            on_bad_timestamp=_log_bad_timestamp,
            is_in_window=cls._in_window,
        )

    async def arecord_mentions(
        self, character_name: str, response_text: str, *, subjects=None,
        include_legacy_private: bool | None = None,
    ) -> None:
        """After the AI finishes a reply, scan confirmed reflections and accumulate
        mentions within the 5h window. Mentioned more than
        SUPPRESS_MENTION_LIMIT (=2) times in a row → stamp suppress=True.
        """
        if not response_text:
            return
        stop_names = await acollect_stop_names(self._config_manager, character_name)
        async with self._get_alock(character_name):
            reflections = await self._aload_reflections_full(character_name)
            from memory.scopes import filter_entries_for_subjects
            mention_candidates = filter_entries_for_subjects(
                reflections,
                subjects,
                include_legacy_private=include_legacy_private,
            )
            if self._apply_record_reflection_mentions(
                mention_candidates, response_text, stop_names=stop_names,
            ):
                active = [
                    r for r in reflections
                    if r.get('status') not in REFLECTION_TERMINAL_STATUSES
                ]
                await self.asave_reflections(character_name, active)

    async def aupdate_suppressions(self, character_name: str) -> None:
        """Refresh suppress states before render: cooldown elapsed → lift; prune recent_mentions outside the window."""
        from memory.render_writes import await_render_io, render_write

        async with self._get_alock(character_name):
            with render_write(character_name) as admitted:
                if not admitted:
                    return
                # Drain a cancelled load without starting a new save. Once
                # saving starts, retire the archive and active file together.
                reflections = await await_render_io(self._aload_reflections_full(character_name))
                if self._apply_update_reflection_suppressions(reflections):
                    active = [
                        r for r in reflections
                        if r.get('status') not in REFLECTION_TERMINAL_STATUSES
                    ]
                    await await_render_io(self.asave_reflections(character_name, active))

    def get_pending_reflections(
        self, character_name: str, *, subjects=None,
        include_legacy_private: bool | None = None,
    ) -> list[dict]:
        """Get all pending (unconfirmed) reflections."""
        reflections = self.load_reflections(character_name)
        from memory.scopes import filter_entries_for_subjects
        return filter_entries_for_subjects(
            [r for r in reflections if r.get('status') == 'pending'],
            subjects,
            include_legacy_private=include_legacy_private,
        )

    async def aget_pending_reflections(
        self, character_name: str, *, subjects=None,
        include_legacy_private: bool | None = None,
    ) -> list[dict]:
        reflections = await self.aload_reflections(character_name)
        from memory.scopes import filter_entries_for_subjects
        return filter_entries_for_subjects(
            [r for r in reflections if r.get('status') == 'pending'],
            subjects,
            include_legacy_private=include_legacy_private,
        )

    @staticmethod
    def _filter_active_confirmed(
        reflections: list[dict], now: datetime | None = None,
    ) -> list[dict]:
        """Active confirmed = status='confirmed' AND score > 0 AND not suppressed.

        score <= 0: the user denied it repeatedly or it nets out to zero; it
        should neither enter the render's "fairly certain impressions" section
        (semantic drift), and it also ticks the background loop's archive
        counter (§3.5).
        suppress=True: the AI just mentioned this too often within the 5h
        window; silenced by persona's same mechanism (§2.6, orthogonal).
        """
        return filter_active_confirmed(
            reflections,
            now=now or datetime.now(),
            score=evidence_score,
        )

    def get_confirmed_reflections(
        self, character_name: str, *, subjects=None,
        include_legacy_private: bool | None = None,
    ) -> list[dict]:
        """Get all confirmed (soft persona) reflections that are still
        active — status='confirmed' AND score > 0 AND not mention-suppressed."""
        from memory.scopes import filter_entries_for_subjects
        return filter_entries_for_subjects(
            self._filter_active_confirmed(self.load_reflections(character_name)),
            subjects,
            include_legacy_private=include_legacy_private,
        )

    async def aget_confirmed_reflections(
        self, character_name: str, *, subjects=None,
        include_legacy_private: bool | None = None,
    ) -> list[dict]:
        from memory.scopes import filter_entries_for_subjects
        return filter_entries_for_subjects(
            self._filter_active_confirmed(
                await self.aload_reflections(character_name),
            ),
            subjects,
            include_legacy_private=include_legacy_private,
        )

    @staticmethod
    def _followup_render_key(value) -> str:
        """Return the text key used when deciding whether a followup can render.

        Keep this local instead of importing main_logic.topic.common.clean_text:
        memory is a lower layer and should not depend on prompt-rendering code.
        """
        return followup_render_key(value)

    @staticmethod
    def _filter_followup_candidates(pending: list[dict]) -> list[dict]:
        """Filter pending reflections for proactive chat candidacy.

        RFC §3.8.6 adds an `evidence_score >= 0` gate on top of the existing
        `next_eligible_at` cooldown. A reflection with score < 0 is
        "coldshouldered" by user signals but not yet archived — it stays in
        `reflections.json` but is skipped from active selection.

        Note: we intentionally DO NOT gate on the CONFIRMED_THRESHOLD upper
        bound — a pending reflection whose score has crossed into the
        derived-confirmed range is still a valid followup candidate. AI
        picking it up gives user a natural chance to re-affirm (or push
        back) before the periodic loop finally flips the stored status.

        Sampling: when the candidate pool > TOP_K, draw a weighted random sample
        without replacement by `evidence_score + WEIGHT_BASE`
        (Efraimidis-Spirakis), avoiding always picking the same top-K batch and
        making proactive chats repetitive. WEIGHT_BASE gives the "fresh,
        unsignaled" score=0 entries a minimum weight; otherwise an
        all-zero-score pool would degenerate into an empty set.
        `REFLECTION_FOLLOWUP_WEIGHTED=False` reverts to the old "first K in
        list order" behavior (for tests / debugging).
        """
        from config import (
            REFLECTION_SURFACE_TOP_K,
            REFLECTION_FOLLOWUP_WEIGHTED,
            REFLECTION_FOLLOWUP_WEIGHT_BASE,
        )
        from memory.temporal import weighted_sample_no_replace

        return filter_followup_candidates(
            pending,
            now=datetime.now(),
            score=evidence_score,
            render_key=SurfacingMixin._followup_render_key,
            weighted=REFLECTION_FOLLOWUP_WEIGHTED,
            top_k=REFLECTION_SURFACE_TOP_K,
            weight_base=REFLECTION_FOLLOWUP_WEIGHT_BASE,
            sample=weighted_sample_no_replace,
        )

    def get_followup_topics(self, character_name: str) -> list[dict]:
        """Get pending reflections suitable for natural mention in proactive chat.

        Returns candidates that have passed their cooldown period.
        Does NOT persist anything — call record_surfaced() after reply is sent.
        """
        return self._filter_followup_candidates(self.get_pending_reflections(character_name))

    async def aget_followup_topics(self, character_name: str) -> list[dict]:
        pending = await self.aget_pending_reflections(character_name)
        return self._filter_followup_candidates(pending)

    @staticmethod
    def _spoken_reflection_ids(
        reflection_ids: list[str],
        reflections: list[dict],
        spoken_text: str | None,
        stop_names: list[str] | None,
    ) -> set[str] | None:
        """The offered reflections the delivered line actually brought up.

        ``None`` when the caller sent no line: every offered id then counts as
        said, as before ``spoken_text`` existed. Uses the same mention rule as
        the repetition sniffing of confirmed reflections (``_is_mentioned``).
        """
        if spoken_text is None:
            return None
        id_to_text = {
            r.get('id'): r.get('text', '')
            for r in reflections
            if isinstance(r, dict) and r.get('id')
        }
        return {
            rid for rid in reflection_ids
            if _is_mentioned(id_to_text.get(rid, ''), spoken_text, stop_names)
        }

    def _apply_record_surfaced(
        self, reflection_ids: list[str], reflections: list[dict], surfaced: list[dict],
        *, spoken_ids: set[str] | None = None,
    ) -> tuple[bool, list[dict]]:
        """Start the cooldown of every offered reflection; open a feedback row
        only for the ones she said.

        The feedback check reads the user's next lines as an answer to the
        rows in surfaced.json. A reflection that sat in her prompt but never
        reached her line was not put to the user, so it gets no row: only its
        cooldown starts, so it is not offered again at once. ``spoken_ids``
        ``None`` treats every offered id as said.
        """
        now = datetime.now()
        now_str = now.isoformat()
        next_eligible = (now + timedelta(minutes=REFLECTION_COOLDOWN_MINUTES)).isoformat()

        id_to_text = {r['id']: r.get('text', '') for r in reflections}
        cooldown_changed = False
        for r in reflections:
            if r.get('id') in reflection_ids:
                r['next_eligible_at'] = next_eligible
                cooldown_changed = True

        for rid in reflection_ids:
            if spoken_ids is not None and rid not in spoken_ids:
                continue
            found = False
            for s in surfaced:
                if s.get('reflection_id') == rid:
                    s['surfaced_at'] = now_str
                    s['text'] = id_to_text.get(rid, s.get('text', ''))
                    s['feedback'] = None
                    found = True
                    break
            if not found:
                surfaced.append({
                    'reflection_id': rid,
                    'text': id_to_text.get(rid, ''),
                    'surfaced_at': now_str,
                    'feedback': None,
                })
        return cooldown_changed, surfaced

    def record_surfaced(
        self, character_name: str, reflection_ids: list[str],
        *, spoken_text: str | None = None,
    ) -> None:
        """Record the reflections a delivered proactive line was offered.

        Called AFTER the reply is sent, not during candidate selection.
        Every offered reflection starts its cooldown; only the ones
        ``spoken_text`` (the delivered line) brings up wait for the user's
        feedback (see ``_apply_record_surfaced``).
        """
        if not reflection_ids:
            return
        stop_names = (
            collect_stop_names(self._config_manager, character_name)
            if spoken_text is not None else None
        )
        surfaced = self.load_surfaced(character_name)
        reflections = self.load_reflections(character_name)
        cooldown_changed, surfaced = self._apply_record_surfaced(
            reflection_ids, reflections, surfaced,
            spoken_ids=self._spoken_reflection_ids(
                reflection_ids, reflections, spoken_text, stop_names,
            ),
        )
        if cooldown_changed:
            self.save_reflections(character_name, reflections)
        self.save_surfaced(character_name, surfaced)

    async def arecord_surfaced(
        self, character_name: str, reflection_ids: list[str],
        *, spoken_text: str | None = None,
    ) -> None:
        """P2.a.2: per-character asyncio.Lock serializes reflections.json /
        surfaced.json writes, avoiding races with synth / promote."""
        if not reflection_ids:
            return
        stop_names = (
            await acollect_stop_names(self._config_manager, character_name)
            if spoken_text is not None else None
        )
        async with self._get_alock(character_name):
            surfaced = await self.aload_surfaced(character_name)
            reflections = await self.aload_reflections(character_name)
            cooldown_changed, surfaced = self._apply_record_surfaced(
                reflection_ids, reflections, surfaced,
                spoken_ids=self._spoken_reflection_ids(
                    reflection_ids, reflections, spoken_text, stop_names,
                ),
            )
            if cooldown_changed:
                await self.asave_reflections(character_name, reflections)
            await self.asave_surfaced(character_name, surfaced)

    async def _snapshot_pending_surfaced_locked(
        self, character_name: str,
    ) -> tuple[list[dict], dict[str, object]]:
        """Snapshot pending surfaced rows while holding the character lock."""
        surfaced = await self.aload_surfaced(character_name)
        pending_surfaced = [
            dict(s) for s in surfaced
            if isinstance(s, dict)
            and s.get('feedback') is None
            and isinstance(s.get('reflection_id'), str)
            and s.get('reflection_id')
        ]
        snapshot_surfaced_at = {
            s['reflection_id']: s.get('surfaced_at')
            for s in pending_surfaced
        }
        return pending_surfaced, snapshot_surfaced_at

    async def _run_feedback_check_llm(
        self, pending_surfaced: list[dict], user_messages: list[str],
    ) -> list[dict] | None:
        """Invoke the feedback classification LLM with token-bounded prompt inputs.

        Token counting and truncation run in a worker thread. Keeps the newest
        user messages fitting within ``_FEEDBACK_MESSAGES_MAX_TOKENS`` (in
        chronological order) and partitions oversized ``pending_surfaced``
        pools into bounded chunks so tail records are never starved. Normal
        batches fit in a single chunk (1 LLM call).
        """
        from config import (
            LLM_OUTPUT_GUARD_MAX_TOKENS,
            RECENT_PER_MESSAGE_MAX_TOKENS,
            REFLECTION_RENDER_MAX_TOKENS,
            REFLECTION_TEXT_MAX_TOKENS,
        )
        from config.prompts.prompts_memory import get_reflection_feedback_prompt
        from utils.language_utils import (
            detect_prompt_language_with_ascii_fallback,
            get_global_language_full,
        )
        from utils.llm_client import create_chat_llm_async

        reflection_chunks, messages_text = await asyncio.to_thread(
            _prepare_feedback_check_inputs,
            pending_surfaced,
            user_messages,
            reflection_text_max_tokens=REFLECTION_TEXT_MAX_TOKENS,
            reflection_render_max_tokens=REFLECTION_RENDER_MAX_TOKENS,
            per_message_max_tokens=RECENT_PER_MESSAGE_MAX_TOKENS,
            messages_max_tokens=_FEEDBACK_MESSAGES_MAX_TOKENS,
        )
        if not reflection_chunks:
            return []

        prompt_template = get_reflection_feedback_prompt(
            detect_prompt_language_with_ascii_fallback(
                messages_text,
                ui_language=get_global_language_full(),
            )
        )

        try:
            set_call_type("memory_feedback_check")
            api_config = await self._config_manager.aget_model_api_config('memory')
            # timeout=60: called within a background task; binary-classification prompts and output are small.
            # max_retries=0: disable SDK automatic retries.
            llm = await create_chat_llm_async(
                api_config['model'],
                api_config['base_url'], api_config['api_key'],
                timeout=60, max_retries=0,
                max_completion_tokens=LLM_OUTPUT_GUARD_MAX_TOKENS,  # runaway guard; generous so variable-length JSON isn't truncated
                provider_type=api_config.get('provider_type'),
                api_protocol=api_config.get('api_protocol'),
            )
            from utils.prompt_fence import fence_safe

            verdicts: dict[str, str] = {}
            safe_messages_text = fence_safe(messages_text)
            try:
                for chunk_ids, chunk_lines in reflection_chunks:
                    sent_ids = set(chunk_ids)
                    reflections_text = fence_safe("\n".join(chunk_lines))
                    prompt = prompt_template.format(
                        reflections=reflections_text,
                        messages=safe_messages_text,
                    )
                    resp = await llm.ainvoke(prompt)
                    raw = resp.content.strip()
                    if raw.startswith("```"):
                        raw = raw.replace("```json", "").replace("```", "").strip()
                    feedbacks = robust_json_loads(raw)
                    if not isinstance(feedbacks, list):
                        feedbacks = [feedbacks]
                    for fb in feedbacks:
                        if not isinstance(fb, dict):
                            continue
                        rid = fb.get('reflection_id')
                        feedback = fb.get('feedback')
                        if (
                            isinstance(rid, str)
                            and isinstance(feedback, str)
                            and rid in sent_ids
                            and feedback in REFLECTION_FEEDBACK_KINDS
                            and rid not in verdicts
                        ):
                            verdicts[rid] = feedback
            finally:
                await llm.aclose()
            return [
                {'reflection_id': rid, 'feedback': feedback}
                for rid, feedback in verdicts.items()
            ]
        except Exception as e:
            logger.warning(f"[Reflection] 反馈检查失败: {e}")
            return None  # Unlike [] (no feedback), None means the call failed.

    async def _apply_check_feedback_locked(
        self,
        character_name: str,
        snapshot_surfaced_at: dict[str, object],
        feedbacks: list[dict],
    ) -> list[dict]:
        """Reload surfaced rows under lock and apply verdicts only to unchanged pending entries."""
        surfaced = await self.aload_surfaced(character_name)
        applied: list[dict] = []
        changed = False
        for fb in feedbacks:
            if not isinstance(fb, dict):
                continue
            rid = fb.get('reflection_id')
            feedback = fb.get('feedback')
            if (
                not isinstance(rid, str)
                or not rid
                or not isinstance(feedback, str)
                or feedback not in REFLECTION_FEEDBACK_KINDS
            ):
                continue
            if rid not in snapshot_surfaced_at:
                continue
            expected_surfaced_at = snapshot_surfaced_at[rid]
            matched = False
            for s in surfaced:
                if (
                    isinstance(s, dict)
                    and s.get('reflection_id') == rid
                    and s.get('feedback') is None
                    and s.get('surfaced_at') == expected_surfaced_at
                ):
                    s['feedback'] = feedback
                    changed = True
                    matched = True
            if matched:
                applied.append({'reflection_id': rid, 'feedback': feedback})
        if changed:
            await self.asave_surfaced(character_name, surfaced)
        return applied

    async def check_feedback(self, character_name: str, user_messages: list[str]) -> list[dict] | None:
        """Check if user's recent messages confirm/deny surfaced reflections.

        Returns list of applied {reflection_id, feedback} dicts, or None on
        LLM/processing failure.

        Three-phase lock discipline:
          1. Under per-character lock: snapshot pending surfaced rows.
          2. Outside lock: run the 60s LLM classification call so concurrent
             arecord_surfaced / aconfirm_promotion / areject_promotion calls
             are never blocked behind network I/O.
          3. Under per-character lock: reload surfaced.json and apply valid
             verdicts only when the entry is still pending with matching
             ``surfaced_at`` (CAS against concurrent updates).
        """
        if not user_messages:
            return []
        async with self._get_alock(character_name):
            pending_surfaced, snapshot_surfaced_at = (
                await self._snapshot_pending_surfaced_locked(character_name)
            )
        if not pending_surfaced:
            return []

        feedbacks = await self._run_feedback_check_llm(pending_surfaced, user_messages)
        if feedbacks is None:
            return None

        async with self._get_alock(character_name):
            return await self._apply_check_feedback_locked(
                character_name, snapshot_surfaced_at, feedbacks,
            )

    async def _check_feedback_locked(self, character_name: str, user_messages: list[str]) -> list[dict] | None:
        """Backwards-compatible inner helper for direct test callers without a lock."""
        if not user_messages:
            return []
        pending_surfaced, snapshot_surfaced_at = (
            await self._snapshot_pending_surfaced_locked(character_name)
        )
        if not pending_surfaced:
            return []
        feedbacks = await self._run_feedback_check_llm(pending_surfaced, user_messages)
        if feedbacks is None:
            return None
        return await self._apply_check_feedback_locked(
            character_name, snapshot_surfaced_at, feedbacks,
        )

    async def check_feedback_for_confirmed(
        self, character_name: str, confirmed: list[dict], user_messages: list[str],
    ) -> list[dict] | None:
        """Check if recent user messages rebut any confirmed reflections.

        Used by periodic rebuttal check (every 3 min). Caps each reflection
        line and user message individually and partitions oversized pools into
        bounded chunks so every confirmed reflection and every user message in
        the drain batch is checked without exceeding prompt budgets. Normal
        batches fit in one chunk (1 LLM call). Filters results strictly to
        whitelisted reflection IDs present in each chunk and feedback in
        ``('denied', 'ignored')`` (with ``'denied'`` taking precedence).
        Returns None if any chunk fails so callers do not advance the cursor.
        """
        from config import (
            RECENT_PER_MESSAGE_MAX_TOKENS,
            REFLECTION_RENDER_MAX_TOKENS,
            REFLECTION_TEXT_MAX_TOKENS,
        )
        from config.prompts.prompts_memory import get_reflection_feedback_prompt
        from utils.language_utils import (
            detect_prompt_language_with_ascii_fallback,
            get_global_language_full,
        )

        if not confirmed or not user_messages:
            return []

        eligible = [
            r for r in confirmed
            if isinstance(r, dict)
            and isinstance(r.get('id'), str)
            and r.get('id')
        ]
        if not eligible:
            return []

        reflection_chunks, message_chunks = await asyncio.to_thread(
            _prepare_rebuttal_check_inputs,
            eligible,
            user_messages,
            reflection_text_max_tokens=REFLECTION_TEXT_MAX_TOKENS,
            reflection_render_max_tokens=REFLECTION_RENDER_MAX_TOKENS,
            per_message_max_tokens=RECENT_PER_MESSAGE_MAX_TOKENS,
            messages_max_tokens=_FEEDBACK_MESSAGES_MAX_TOKENS,
        )
        if not reflection_chunks or not message_chunks:
            return []

        try:
            set_call_type("memory_rebuttal_check")
            api_config = await self._config_manager.aget_model_api_config('memory')
            # timeout=90: thinking determines which confirmed reflection the user's recent messages contradict;
            # drain mode handles up to 20 user messages per batch against multiple
            # confirmed reflections. Thinking reduces false negatives from sarcasm /
            # contextual changes. This is entirely background work without locks or waiting callers, so thinking is safe.
            # No SDK retries: failures keep cursor unchanged for the next round. Enable thinking explicitly;
            # see memory.thinking_llm for budgets and fallbacks.
            from memory.thinking_llm import ainvoke_thinking

            verdicts: dict[str, str] = {}
            for chunk_ids, chunk_refl_lines in reflection_chunks:
                active_pairs = list(zip(chunk_ids, chunk_refl_lines))
                for msg_chunk in message_chunks:
                    remaining_pairs = [
                        (rid, line) for rid, line in active_pairs
                        if verdicts.get(rid) != 'denied'
                    ]
                    if not remaining_pairs:
                        break
                    chunk_allowed_ids = {rid for rid, _ in remaining_pairs}
                    from utils.prompt_fence import fence_safe

                    reflections_text = fence_safe("\n".join(line for _, line in remaining_pairs))
                    messages_text = "\n".join(msg_chunk)
                    prompt = get_reflection_feedback_prompt(
                        detect_prompt_language_with_ascii_fallback(
                            messages_text,
                            ui_language=get_global_language_full(),
                        )
                    ).format(
                        reflections=reflections_text,
                        messages=fence_safe(messages_text),
                    )
                    resp, _ = await ainvoke_thinking(
                        api_config, prompt, timeout=90,
                        call_label="memory_rebuttal_check",
                    )
                    raw = resp.content.strip()
                    if raw.startswith("```"):
                        raw = raw.replace("```json", "").replace("```", "").strip()
                    chunk_feedbacks = robust_json_loads(raw)
                    if not isinstance(chunk_feedbacks, list):
                        chunk_feedbacks = [chunk_feedbacks]
                    for fb in chunk_feedbacks:
                        if not isinstance(fb, dict):
                            continue
                        rid = fb.get('reflection_id')
                        feedback = fb.get('feedback')
                        if (
                            isinstance(rid, str)
                            and isinstance(feedback, str)
                            and rid in chunk_allowed_ids
                            and feedback in _REBUTTAL_FEEDBACK_KINDS
                            and verdicts.get(rid) != 'denied'
                        ):
                            verdicts[rid] = feedback
            return [
                {'reflection_id': rid, 'feedback': feedback}
                for rid, feedback in verdicts.items()
            ]
        except Exception as e:
            logger.warning(f"[Reflection] 反驳检查失败: {e}")
            return None

    @staticmethod
    def _apply_promotion_status(
        reflections: list[dict], reflection_id: str, status: str,
    ) -> str | None:
        return apply_promotion_status(
            reflections, reflection_id, status, now=datetime.now(),
        )

    def confirm_promotion(self, character_name: str, reflection_id: str) -> None:
        """Mark reflection as confirmed (soft persona). Does NOT write to persona yet.

        Confirmed reflections exist independently for AUTO_PROMOTE_DAYS days,
        during which they can still be rebutted. After that, auto_promote_stale()
        upgrades them to real persona entries.
        """
        reflections = self.load_reflections(character_name)
        text = self._apply_promotion_status(reflections, reflection_id, 'confirmed')
        if text is not None:
            logger.info(f"[Reflection] {character_name}: 反思已确认(软persona) id={reflection_id} len={len(text)}")
            print(f"[Reflection] {character_name}: 反思已确认(软persona): {text[:50]}...")
        self.save_reflections(character_name, reflections)
        self._mark_surfaced_handled(character_name, reflection_id, 'confirmed')

    async def aconfirm_promotion(self, character_name: str, reflection_id: str) -> None:
        async with self._get_alock(character_name):
            reflections = await self.aload_reflections(character_name)
            text = self._apply_promotion_status(reflections, reflection_id, 'confirmed')
            if text is not None:
                logger.info(f"[Reflection] {character_name}: 反思已确认(软persona) id={reflection_id} len={len(text)}")
                print(f"[Reflection] {character_name}: 反思已确认(软persona): {text[:50]}...")
            await self.asave_reflections(character_name, reflections)
            await self._amark_surfaced_handled(character_name, reflection_id, 'confirmed')

    def reject_promotion(self, character_name: str, reflection_id: str) -> None:
        """Mark a reflection as denied — won't be promoted."""
        reflections = self.load_reflections(character_name)
        text = self._apply_promotion_status(reflections, reflection_id, 'denied')
        if text is not None:
            logger.info(f"[Reflection] {character_name}: 反思被否定 id={reflection_id} len={len(text)}")
            print(f"[Reflection] {character_name}: 反思被否定: {text[:50]}...")
        self.save_reflections(character_name, reflections)
        self._mark_surfaced_handled(character_name, reflection_id, 'denied')

    async def areject_promotion(self, character_name: str, reflection_id: str) -> bool:
        """Mark a reflection as denied under lock, skipping missing, protected, or retired rows.

        Returns True when the reflection's status was actually transitioned to
        ``'denied'`` and saved, or False when skipped.
        """
        async with self._get_alock(character_name):
            reflections = await self.aload_reflections(character_name)
            target = next(
                (
                    r for r in reflections
                    if isinstance(r, dict) and r.get('id') == reflection_id
                ),
                None,
            )
            if target is None:
                logger.debug(
                    f"[Reflection] {character_name}: 跳过不存在的反思拒绝 id={reflection_id}"
                )
                return False
            if target.get('protected') or is_permanently_suppressed(target):
                logger.debug(
                    f"[Reflection] {character_name}: 跳过受保护/已永久压制的反思拒绝 id={reflection_id}"
                )
                return False
            text = self._apply_promotion_status(reflections, reflection_id, 'denied')
            if text is None:
                return False
            logger.info(f"[Reflection] {character_name}: 反思被否定 id={reflection_id} len={len(text)}")
            print(f"[Reflection] {character_name}: 反思被否定: {text[:50]}...")
            await self.asave_reflections(character_name, reflections)
            await self._amark_surfaced_handled(character_name, reflection_id, 'denied')
            return True

    @staticmethod
    def _apply_mark_surfaced_handled(
        surfaced: list[dict], reflection_id: str, feedback: str,
    ) -> bool:
        return apply_mark_surfaced_handled(
            surfaced, reflection_id, feedback, now=datetime.now(),
        )

    def _mark_surfaced_handled(self, character_name: str, reflection_id: str, feedback: str) -> None:
        """Mark surfaced record as handled so check_feedback won't reprocess it."""
        surfaced = self.load_surfaced(character_name)
        if self._apply_mark_surfaced_handled(surfaced, reflection_id, feedback):
            self.save_surfaced(character_name, surfaced)

    async def _amark_surfaced_handled(
        self, character_name: str, reflection_id: str, feedback: str,
    ) -> None:
        surfaced = await self.aload_surfaced(character_name)
        if self._apply_mark_surfaced_handled(surfaced, reflection_id, feedback):
            await self.asave_surfaced(character_name, surfaced)

    def _apply_batch_mark(
        self, surfaced: list[dict], reflection_ids: list[str], feedback: str,
    ) -> bool:
        return apply_batch_mark(
            surfaced,
            reflection_ids,
            feedback,
            upgradable_feedback=self._UPGRADABLE_FEEDBACK,
            now=datetime.now(),
        )

    def _batch_mark_surfaced_handled(
        self, character_name: str, reflection_ids: list[str], feedback: str,
    ) -> None:
        """Mark multiple surfaced records as handled in a single I/O round-trip.

        Allows transitions from None/confirmed/auto_confirmed to the new feedback value,
        so that promoted can overwrite confirmed/auto_confirmed.
        """
        if not reflection_ids:
            return
        surfaced = self.load_surfaced(character_name)
        if self._apply_batch_mark(surfaced, reflection_ids, feedback):
            self.save_surfaced(character_name, surfaced)

    async def _abatch_mark_surfaced_handled(
        self, character_name: str, reflection_ids: list[str], feedback: str,
    ) -> None:
        if not reflection_ids:
            return
        surfaced = await self.aload_surfaced(character_name)
        if self._apply_batch_mark(surfaced, reflection_ids, feedback):
            await self.asave_surfaced(character_name, surfaced)
