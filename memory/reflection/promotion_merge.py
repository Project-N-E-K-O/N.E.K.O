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
"""Promotion merge methods for the memory manager."""

from __future__ import annotations


import asyncio


from datetime import datetime
import inspect


from config import (
    EVIDENCE_PROMOTE_MAX_RETRIES,
    EVIDENCE_PROMOTE_RETRY_BACKOFF_MINUTES,
    EVIDENCE_PROMOTED_THRESHOLD,
    EVIDENCE_PROMOTION_MERGE_MODEL_TIER,
)

from memory.evidence import evidence_score
from memory.introspection import is_permanently_suppressed

from utils.cloudsave_runtime import assert_cloudsave_writable


from utils.file_utils import (
    atomic_write_json,
    robust_json_loads,
)


from utils.token_tracker import set_call_type







from memory._reflection.transitions import (
    compute_merged_evidence,
)

from ._shared import (
    logger,
)
from .similarity import ascore_against_queries


def _fit_pool_lines(lines: list[str], max_tokens: int) -> list[str]:
    """Best-ranked whole lines of the merge pool that fit ``max_tokens``.

    A line that alone exceeds the budget is dropped wherever it ranks: first,
    take_lines_within_token_budget would keep it past the budget; further
    down, its prefix cut would stop there and hide every smaller line behind
    it. Dropped rather than truncated, because merge_into rewrites its target
    from the text shown in the pool and a cut-off copy would lose the rest.
    """
    from utils.tokenize import count_tokens, take_lines_within_token_budget
    lines = [line for line in lines if count_tokens(line) <= max_tokens]
    return take_lines_within_token_budget(lines, max_tokens)[0]


def _detect_promotion_prompt_language(text: str) -> str:
    from utils.language_utils import (
        detect_prompt_language_with_ascii_fallback,
        get_global_language_full,
    )

    return detect_prompt_language_with_ascii_fallback(
        text,
        ui_language=get_global_language_full(),
    )

class PromotionMergeMixin:
    @staticmethod
    def _promotion_locale_text(
        reflection: dict,
    ) -> str:
        """Use the promoted reflection as locale evidence, not the old pool."""
        return str(reflection.get('text', '') or '')

    @staticmethod
    def _compute_merged_evidence(
        target: dict, reflection: dict,
    ) -> tuple[float, float]:
        """Conservative max-rule for merging two evidence pairs (RFC §3.9.5).

        Why max not sum: sum would inflate evidence whenever the reflection
        and the target persona entry were independently reinforced from the
        same underlying user signals (Stage-2 + check_feedback dual-pickup
        is the canonical case). max represents "the strongest user assertion
        across either witness" — never invents evidence the user never gave.
        """
        return compute_merged_evidence(target, reflection)

    @staticmethod
    def _within_backoff(reflection: dict, now: datetime | None = None) -> bool:
        """Throttle gate (RFC §3.9.2): True if last attempt was within
        EVIDENCE_PROMOTE_RETRY_BACKOFF_MINUTES of `now`."""
        last = reflection.get('last_promote_attempt_at')
        if not last:
            return False
        if now is None:
            now = datetime.now()
        try:
            last_ts = datetime.fromisoformat(last)
        except (ValueError, TypeError):
            return False
        elapsed_min = (now - last_ts).total_seconds() / 60.0
        return elapsed_min < EVIDENCE_PROMOTE_RETRY_BACKOFF_MINUTES

    @staticmethod
    def _promote_blocked_reason(reflection: dict) -> str:
        """Dead-letter reason: the last attempt's recorded cause, else the model."""
        cause = reflection.get('last_promote_failure')
        return cause if isinstance(cause, str) and cause else 'llm_unavailable'

    @staticmethod
    def _exceeds_max_retries(reflection: dict) -> bool:
        return (
            int(reflection.get('promote_attempt_count', 0) or 0)
            >= EVIDENCE_PROMOTE_MAX_RETRIES
        )

    async def _arecord_promote_attempt(
        self, name: str, reflection_id: str, now_iso: str,
    ) -> None:
        """Public wrapper: acquires the per-character lock then delegates
        to `_arecord_promote_attempt_locked`. See that method for details.
        """
        async with self._get_alock(name):
            await self._arecord_promote_attempt_locked(
                name, reflection_id, now_iso,
            )

    async def _arecord_promote_attempt_locked(
        self, name: str, reflection_id: str, now_iso: str,
    ) -> None:
        """Increment `promote_attempt_count` and stamp
        `last_promote_attempt_at` via EVT_REFLECTION_EVIDENCE_UPDATED.

        Caller MUST hold `self._get_alock(name)`. This locked variant
        exists so `_apromote_with_merge` can fuse throttle-check +
        attempt-record into a single critical section (CodeRabbit PR
        #936 round-5 Major #3) — otherwise two concurrent invocations
        could both pass the pre-lock backoff check and both record
        attempts, defeating the throttle.

        Why an evidence event for a counter (not a state change): the
        throttle counters live alongside evidence on each reflection and
        must be event-sourced so reconciler replay restores them after
        crash. Reusing the existing evidence handler avoids inventing a
        third event type — the handler whitelists keys it copies, and
        `promote_attempt_count` / `last_promote_attempt_at` are now on the
        whitelist (see evidence_handlers._EVIDENCE_SNAPSHOT_KEYS).
        """
        await self._arecord_promote_throttle_locked(
            name, reflection_id, 'promote_attempt',
            lambda entry: {
                'last_promote_attempt_at': now_iso,
                'promote_attempt_count':
                    int(entry.get('promote_attempt_count', 0) or 0) + 1,
                # A new attempt starts without a known cause; the attempt
                # itself records one if it fails for a non-model reason.
                'last_promote_failure': None,
            },
        )

    async def _arecord_promote_failure(
        self, name: str, reflection_id: str, cause: str, attempt_at: str,
    ) -> None:
        """Remember why the current attempt failed, for the dead-letter reason.

        Only causes other than the model itself are recorded; an attempt
        that ends without one is reported as ``llm_unavailable`` when the
        retries run out. ``attempt_at`` is the stamp this attempt recorded:
        if a later attempt has started since (a model wait outlasting the
        backoff), the cause belongs to an older attempt and is dropped.
        """
        async with self._get_alock(name):
            await self._arecord_promote_throttle_locked(
                name, reflection_id, 'promote_failure',
                lambda entry: (
                    {'last_promote_failure': cause}
                    if entry.get('last_promote_attempt_at') == attempt_at
                    else None
                ),
            )

    async def _arecord_promote_throttle_locked(
        self, name: str, reflection_id: str, source: str, fields_for,
    ) -> None:
        """Write throttle fields through EVT_REFLECTION_EVIDENCE_UPDATED.

        Caller MUST hold `self._get_alock(name)`. ``fields_for(entry)``
        returns the throttle fields to set, or None to write nothing; every
        key must be whitelisted in
        ``evidence_handlers._REFLECTION_EVIDENCE_SNAPSHOT_KEYS`` or replay
        drops it.
        """
        from memory.event_log import EVT_REFLECTION_EVIDENCE_UPDATED
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection._arecord_promote_attempt] event_log 未注入"
            )

        reflections_full = await self._aload_reflections_full(name)
        entry = self._find_reflection_in_list(reflections_full, reflection_id)
        if entry is None:
            logger.warning(
                f"[Reflection] {name}: _arecord_promote_attempt 找不到 "
                f"reflection_id={reflection_id}"
            )
            return

        fields = fields_for(entry)
        if not fields:
            return
        payload = {
            'reflection_id': reflection_id,
            # Full-snapshot evidence values (unchanged by this event,
            # but present so the handler+replay see the consistent view).
            'reinforcement': float(entry.get('reinforcement', 0.0) or 0.0),
            'disputation': float(entry.get('disputation', 0.0) or 0.0),
            'rein_last_signal_at': entry.get('rein_last_signal_at'),
            'disp_last_signal_at': entry.get('disp_last_signal_at'),
            'sub_zero_days': int(entry.get('sub_zero_days', 0) or 0),
            'user_fact_reinforce_count':
                int(entry.get('user_fact_reinforce_count', 0) or 0),
            # Throttle fields — whitelisted in the handler.
            **fields,
            'source': source,
        }

        def _sync_load(_n: str):
            return reflections_full

        def _sync_mutate(_view):
            entry.update(fields)

        def _sync_save(n: str, view):
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{n}/reflections.json",
            )
            atomic_write_json(
                self._reflections_path(n), view,
                indent=2, ensure_ascii=False,
            )

        await self._event_log.arecord_and_save(
            name, EVT_REFLECTION_EVIDENCE_UPDATED, payload,
            sync_load_view=_sync_load,
            sync_mutate_view=_sync_mutate,
            sync_save_view=_sync_save,
        )

    async def _arecord_state_change(
        self, name: str, reflection_id: str, from_status: str, to_status: str,
        *, absorbed_into: str | None = None, reason: str | None = None,
        reject_explanation: str | None = None,
    ) -> None:
        """Mutate a reflection's `status` and emit
        EVT_REFLECTION_STATE_CHANGED for audit + reconciler replay.

        Replay path: `make_reflection_state_changed_composite` in
        `memory/evidence_handlers.py` dispatches on the `to` field —
        `'archived'` routes to the archive handler (PR-2, RFC §3.5),
        any other status routes to `make_reflection_state_changed_handler`
        which re-applies `status`, `<status>_at` timestamp,
        `absorbed_into`, `promote_blocked_reason` (when to='promote_blocked'),
        `denied_reason` (when to='denied'), and `reject_reason` onto the
        reflection entry keyed by `reflection_id`. The persisted view
        updated in this same record_and_save call is therefore
        redundant with the replay path — both paths are kept (view for
        live reads, event for crash recovery). See RFC §3.9.6.
        """
        from memory.event_log import EVT_REFLECTION_STATE_CHANGED
        if self._event_log is None:
            raise RuntimeError(
                "[Reflection._arecord_state_change] event_log 未注入"
            )

        async with self._get_alock(name):
            reflections_full = await self._aload_reflections_full(name)
            entry = self._find_reflection_in_list(reflections_full, reflection_id)
            if entry is None:
                logger.warning(
                    f"[Reflection] {name}: _arecord_state_change 找不到 "
                    f"reflection_id={reflection_id}"
                )
                return

            # Compare-and-swap on `from_status`. _apromote_with_merge runs
            # the LLM call OUTSIDE the per-character lock (LLM is slow); a
            # concurrent rebuttal / archive / parallel promote can flip the
            # status during that window. Without this guard the late writer
            # silently overwrites a newer terminal status (e.g. promote
            # clobbers a freshly-set `denied` from rebuttal), losing the
            # newer signal AND emitting a misleading state-change event
            # whose `from` no longer matches the on-disk view.
            current_status = entry.get('status')
            if current_status != from_status:
                logger.warning(
                    f"[Reflection] {name}/{reflection_id}: "
                    f"_arecord_state_change CAS miss — expected from={from_status!r} "
                    f"but current status is {current_status!r}; dropping "
                    f"transition to {to_status!r} (newer signal wins)"
                )
                return

            now_iso = datetime.now().isoformat()
            payload: dict = {
                'reflection_id': reflection_id,
                'from': from_status,
                'to': to_status,
                'ts': now_iso,
            }
            if absorbed_into is not None:
                payload['absorbed_into'] = absorbed_into
            if reason is not None:
                payload['reason'] = reason
            if reject_explanation is not None:
                payload['reject_explanation'] = reject_explanation

            def _sync_load(_n: str):
                return reflections_full

            def _sync_mutate(_view):
                entry['status'] = to_status
                entry[f'{to_status}_at'] = now_iso
                if absorbed_into is not None:
                    entry['absorbed_into'] = absorbed_into
                if reason is not None:
                    # Route the `reason` audit string into a status-specific
                    # field so the semantics of each terminal-state field
                    # stay clean (RFC §3.9.2 / §3.9.7):
                    #   - promote_blocked → `promote_blocked_reason` (the
                    #     throttle/dead-letter cause; audit only, nothing
                    #     reads it to unblock the entry).
                    #   - denied → `denied_reason` (the rejection category;
                    #     audit only, no recovery path).
                    #   - merged → `absorbed_into` already captures
                    #     provenance; no separate reason needed and the
                    #     callers don't pass one.
                    # Without this gate any non-None reason on a denied/
                    # merged transition would pollute promote_blocked_reason,
                    # making dead-letter scans see false-positive blocks.
                    # Mirror of the reconciler handler in
                    # `make_reflection_state_changed_handler`, which already
                    # gates the same way on replay.
                    if to_status == 'promote_blocked':
                        entry['promote_blocked_reason'] = reason
                    elif to_status == 'denied':
                        entry['denied_reason'] = reason
                if reject_explanation is not None:
                    # Keep audit trail off the throttle field — separate key
                    # so promote_blocked vs llm_merge_rejected stays distinct.
                    entry['reject_reason'] = reject_explanation

            def _sync_save(n: str, view):
                # Save via _prepare_save_reflections so terminal entries
                # (merged / promote_blocked) round-trip correctly.
                # asave_reflections handles the merge with on-disk state.
                # We're already inside the per-character lock, so call the
                # raw save path (`asave_reflections` re-acquires no lock).
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{n}/reflections.json",
                )
                atomic_write_json(
                    self._reflections_path(n), view,
                    indent=2, ensure_ascii=False,
                )

            await self._event_log.arecord_and_save(
                name, EVT_REFLECTION_STATE_CHANGED, payload,
                sync_load_view=_sync_load,
                sync_mutate_view=_sync_mutate,
                sync_save_view=_sync_save,
            )

    async def _amark_promote_blocked(
        self, name: str, reflection: dict, reason: str,
    ) -> None:
        """Move reflection to promote_blocked dead-letter (RFC §3.9.2).

        Distinct from `_arecord_state_change` to keep the throttle-vs-merge
        decision points readable in `_apromote_with_merge`.
        """
        await self._arecord_state_change(
            name, reflection['id'], 'confirmed', 'promote_blocked',
            reason=reason,
        )

    @staticmethod
    async def _arank_promotion_pool(
        R: dict, pool_rows: list[tuple[str, dict]], now: datetime,
    ) -> list[tuple[str, dict]]:
        """Order the merge pool so the token cut keeps the rows that matter.

        Primary key is vector similarity to ``R``; rows without a usable
        vector follow, by evidence_score DESC. When vectors are unusable the
        whole pool is ordered by evidence_score DESC. Ties keep pool order.
        """
        scores = await ascore_against_queries([R], [e for _, e in pool_rows])
        if scores is None:
            scores = [None] * len(pool_rows)
        evidence = [evidence_score(e, now) for _, e in pool_rows]
        order = sorted(
            range(len(pool_rows)),
            key=lambda i: (
                scores[i] is not None,
                scores[i] if scores[i] is not None else 0.0,
                evidence[i],
            ),
            reverse=True,
        )
        return [pool_rows[i] for i in order]

    async def _allm_call_promotion_merge(
        self, R: dict, persona_pool: list[tuple[str, dict]],
        reflection_pool: list[dict], character_name: str, master_name: str,
    ) -> dict:
        """LLM call producing the merge decision JSON (RFC §3.9.7 prompt).

        Returns the parsed dict on success. Raises on any LLM / parse
        failure — caller (`_apromote_with_merge`) catches and treats as
        skip_retry_pending per §3.9.4.
        """
        from config.prompts.prompts_memory import (
            get_promotion_merge_prompt,
            get_promotion_merge_subject_label,
        )
        from memory.scopes import subject_from_entry
        from utils.prompt_fence import fence_safe

        now = datetime.now()
        pool_rows: list[tuple[str, dict]] = []
        for ek, e in persona_pool:
            pool_rows.append((f"persona.{ek}.{e.get('id')}", e))
        for r in reflection_pool:
            pool_rows.append((f"reflection.{r.get('id')}", r))
        pool_lines = [
            f"[{key}] \"{str(e.get('text', '') or '')}\""
            f" (evidence_score={evidence_score(e, now):.2f})"
            for key, e in await self._arank_promotion_pool(R, pool_rows, now)
        ]
        # A long-lived entity's pool grows far past PERSONA_MERGE_POOL_MAX_TOKENS
        # (protected entries are already excluded upstream). Keep the
        # best-ranked whole lines: aadd_fact appends, so a head cut in file
        # order would only ever show the oldest entries and hide the recent
        # near-duplicates that merge_into exists to catch.
        from config import PERSONA_MERGE_POOL_MAX_TOKENS
        # Counting tokens for a pool of thousands of rows would stall the
        # event loop, so the fit runs on a worker thread.
        pool_lines = await asyncio.to_thread(
            _fit_pool_lines, pool_lines, PERSONA_MERGE_POOL_MAX_TOKENS,
        )
        pool_text = "\n".join(pool_lines) if pool_lines else "(印象池为空)"

        prompt_lang = _detect_promotion_prompt_language(
            self._promotion_locale_text(R)
        )
        r_subject = subject_from_entry(R)
        subject_label = get_promotion_merge_subject_label(
            R.get('entity'),
            prompt_lang,
            ai_name=character_name,
            master_name="" if r_subject is not None else master_name,
            subject_key=(r_subject.key if r_subject is not None else None),
        )
        prompt = get_promotion_merge_prompt(prompt_lang).format(
            AI_NAME=character_name,
            SUBJECT_LABEL=fence_safe(subject_label),
            R_TEXT=fence_safe(R.get('text', '')),
            R_SCORE=f"{evidence_score(R, now):.2f}",
            IMPRESSION_POOL=fence_safe(pool_text),
        )

        set_call_type("memory_promote_merge")
        api_config = await self._config_manager.aget_model_api_config(
            EVIDENCE_PROMOTION_MERGE_MODEL_TIER,
        )
        # timeout=90: with thinking enabled, promote-merge decisions (merge_into / promote_fresh /
        # reject, target_id selection, and merged_text rewriting) deserve reasoning because persona pollution
        # is irreversible. Existing throttle/backoff/dead-letter protection makes thinking beneficial.
        # The LLM call runs outside locks; short pre/post critical sections acquire the reflection
        # lock for stamping and CAS, so 90 s does not block other reflection writes for the character.
        # Disable SDK automatic retries and rely on throttle/dead-letter; enable thinking explicitly,
        # with budgets and fallback in memory.thinking_llm.
        from memory.thinking_llm import ainvoke_thinking
        resp, _ = await ainvoke_thinking(
            api_config, prompt, timeout=90,
            call_label=f"{character_name} memory_promote_merge",
        )
        raw = resp.content.strip()
        if raw.startswith("```"):
            raw = raw.replace("```json", "").replace("```", "").strip()
        decision = robust_json_loads(raw)
        if not isinstance(decision, dict):
            raise ValueError(
                f"LLM merge decision is not a dict: {type(decision).__name__}"
            )
        return decision

    async def _apromote_with_merge(
        self, character_name: str, R: dict,
    ) -> str:
        """Score-driven confirmed → promoted via LLM merge decision
        (RFC §3.9.3).

        Returns one of:
          'promote_fresh' | 'merge_into' | 'reject' | 'reject_by_persona'
          | 'queued_correction' | 'skip_retry_pending' | 'blocked'
          | 'invalid_target' | 'noop' | 'no_longer_eligible'

        Throttling: backoff window before retry, max retries → dead-letter.
        The dead-letter reason is ``target_changed`` when the last attempt's
        merge target text was edited concurrently (``amerge_into`` returned
        ``stale_target``), otherwise ``llm_unavailable``; a deleted or retired
        target still ends as ``invalid_target`` and is not covered. Nothing
        reads the reason to unblock an entry.
        LLM failures → skip_retry_pending (NOT promote_fresh — RFC §3.9.4
        explicitly forbids silent fresh-fallback because that breaks
        dedup semantics during outages).
        """
        # Pre-lock advisory throttle check — cheap early-exit when the
        # reflection is obviously inside its backoff window. The
        # authoritative throttle + attempt-record fuse happens under
        # the lock below (CodeRabbit PR #936 round-5 Major #3); this
        # pre-check just saves a lock acquisition in the common case.
        now = datetime.now()
        if self._within_backoff(R, now):
            return 'skip_retry_pending'

        # Revalidate snapshot + idempotency + throttle gate + record attempt —
        # ALL inside the same lock section. CodeRabbit PR #936 round-5
        # Major #3: without this fusion, two concurrent invocations
        # can both pass the pre-lock backoff check, both take the lock
        # serially, and both record attempts — defeating the throttle
        # and double-bumping promote_attempt_count toward the
        # max-retries dead-letter.
        #
        # The caller (`_aauto_promote_score_driven`) iterates a stale
        # snapshot collected outside the per-character lock; by the
        # time we reach this point another coroutine may have demoted,
        # denied, merged or otherwise disqualified `R`. Bumping
        # `promote_attempt_count` for an already-merged reflection
        # both wastes a retry slot and emits a misleading evidence
        # event. Re-read the on-disk view, find the same id, and
        # short-circuit if it's no longer eligible or already applied.
        from memory.scopes import subject_from_entry
        break_for_already_applied = False
        break_for_blocked = False
        async with self._get_alock(character_name):
            current_list = await self._aload_reflections_full(character_name)
            current = self._find_reflection_in_list(current_list, R['id'])
            if current is None or current.get('status') != 'confirmed':
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: no longer eligible "
                    f"(current status={current.get('status') if current else 'gone'!r}); "
                    f"skip"
                )
                return 'no_longer_eligible'
            if (await self._aretired_from_promotion(character_name))(current):
                # Promoting it would write its text back into persona as a
                # fresh, unflagged entry — undoing the suppression.
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: retired by "
                    f"introspection (itself or its persona line); skip"
                )
                return 'no_longer_eligible'
            current_subject = subject_from_entry(current)
            if (
                current_subject is not None
                and self._subject_forget_is_active(character_name, current_subject)
            ):
                return 'no_longer_eligible'
            current_rid = current.get('id')
            if (
                current_rid
                and await self._ascoped_promotion_already_applied(
                    character_name, current_rid, current_subject,
                )
            ):
                # Persona entry already persisted on an earlier attempt whose
                # reflection status save failed (even if that was the final
                # allowed attempt); recover status before checking retry caps.
                R = current
                break_for_already_applied = True
            elif evidence_score(current, now) < EVIDENCE_PROMOTED_THRESHOLD:
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: evidence_score "
                    f"dropped below threshold under lock; skip"
                )
                return 'no_longer_eligible'
            else:
                if self._within_backoff(current, now):
                    # Re-check throttle against the freshly-read entry before
                    # reading clarification files so reflections still inside
                    # backoff skip without extra disk IO.
                    logger.info(
                        f"[Promote] {character_name}/{R['id']}: another attempt "
                        f"recorded during lock wait; skip_retry_pending"
                    )
                    return 'skip_retry_pending'
                clarification_check = getattr(
                    self._persona_manager,
                    'ahas_pending_clarification_for_source',
                    None,
                )
                awaiting_clarification = False
                if current_rid and inspect.iscoroutinefunction(clarification_check):
                    awaiting_clarification = (
                        await clarification_check(
                            character_name,
                            source='reflection',
                            source_id=current_rid,
                            initial_evidence=current,
                            subject=current_subject,
                        )
                    ) is True
                if awaiting_clarification:
                    logger.debug(
                        f"[Promote] {character_name}/{R['id']}: awaiting user "
                        f"clarification with no new positive evidence; "
                        f"pausing retry without consuming attempt budget"
                    )
                    return 'skip_retry_pending'
                if self._exceeds_max_retries(current):
                    # Must release lock before calling _amark_promote_blocked
                    # (it re-acquires the same lock via _arecord_state_change).
                    R = current
                    break_for_blocked = True
                else:
                    # Use the freshly-read entry from here on so downstream
                    # merge math sees the latest evidence values.
                    R = current
                    # Record the attempt INSIDE the lock so the throttle
                    # stamp lands atomically with the eligibility decision.
                    # `_arecord_promote_attempt_locked` expects the caller
                    # to hold the lock — we do.
                    now_iso = datetime.now().isoformat()
                    await self._arecord_promote_attempt_locked(
                        character_name, R['id'], now_iso,
                    )

        if break_for_already_applied:
            await self._arecord_state_change(
                character_name, R['id'], 'confirmed', 'promoted',
            )
            return 'promote_fresh'

        if break_for_blocked:
            await self._amark_promote_blocked(
                character_name, R, self._promote_blocked_reason(R),
            )
            return 'blocked'

        # Build candidate pool (RFC §3.9.3 step 1) — outside the lock
        # because same_entity_persona / same_entity_reflections are
        # advisory inputs to the LLM; stale reads cost at most a
        # suboptimal merge decision, not correctness.
        persona_view = await self._persona_manager.aget_persona(character_name)
        target_entity = R.get('entity')
        from memory.scopes import entry_matches_subject, subject_from_entry
        memory_subject = subject_from_entry(R)
        promotion_forget_epoch = (
            self._subject_forget_epoch(character_name, memory_subject)
            if memory_subject is not None else None
        )
        target_section = (
            memory_subject.persona_section_key
            if memory_subject is not None else target_entity
        )
        same_entity_persona: list[tuple[str, dict]] = []
        prompt_persona_markers: dict[str, tuple[str, int, str]] = {}
        if target_section and isinstance(persona_view, dict):
            section = persona_view.get(target_section)
            if isinstance(section, dict):
                for e in section.get('facts', []):
                    if (
                        isinstance(e, dict)
                        and not e.get('protected')
                        and not is_permanently_suppressed(e)
                        and entry_matches_subject(e, memory_subject)
                    ):
                        # A section can contain entries from multiple scopes (section keys omit
                        # scope); select candidates only within this subject's domain, excluding cross-domain entries
                        # from the merge prompt. Legacy memory_subject=None matches only
                        # unstamped legacy entries, failing closed in both directions.
                        same_entity_persona.append((target_section, e))
                        eid = e.get('id')
                        if eid is not None:
                            vh = e.get('version_history')
                            last_ts = (
                                str(vh[-1].get('replaced_at') or '')
                                if isinstance(vh, list) and vh and isinstance(vh[-1], dict)
                                else ''
                            )
                            prompt_persona_markers[str(eid)] = (
                                str(e.get('text') or ''),
                                len(vh) if isinstance(vh, list) else 0,
                                last_ts,
                            )
        all_reflections = await self._aload_reflections_full(character_name)
        same_entity_reflections = [
            r for r in all_reflections
            if r.get('entity') == target_entity
            and entry_matches_subject(r, memory_subject)
            and r.get('status') in ('confirmed', 'promoted')
            and r.get('id') != R.get('id')
            # Retired entries are neither merge targets nor evidence that
            # R is already covered.
            and not is_permanently_suppressed(r)
        ]

        try:
            if memory_subject is not None:
                master_name = ""
            else:
                _, _, _, _, name_mapping, _, _, _, _ = (
                    await self._config_manager.aget_character_data()
                )
                master_name = str((name_mapping or {}).get('human') or '').strip()
            decision = await self._allm_call_promotion_merge(
                R, same_entity_persona, same_entity_reflections,
                character_name, master_name,
            )
        except Exception as e:  # noqa: BLE001
            # RFC §3.9.4: LLM failure does NOT downgrade to promote_fresh.
            # Reflection stays confirmed; throttle state was already bumped
            # above. Next cycle (after backoff) will retry; max-retries
            # tips the reflection into promote_blocked dead-letter.
            logger.warning(
                f"[Promote] {character_name}/{R['id']}: LLM merge call failed: "
                f"{e}; reflection stays confirmed for retry"
            )
            return 'skip_retry_pending'

        action = decision.get('action')

        # Post-LLM revalidation (round-2 review). The pre-LLM check above
        # only fences the snapshot up to the LLM await; the LLM call itself
        # is multi-second. During that window another coroutine (rebuttal,
        # parallel promote of a duplicate signal, archive sweep) can flip
        # status to denied / merged / promote_blocked. Without re-checking
        # here, the post-LLM `aadd_fact` / `amerge_into` will write to
        # persona FIRST, and only then will `_arecord_state_change`'s CAS
        # guard refuse the status flip — leaving persona polluted with a
        # fact whose source reflection is no longer eligible. Re-read the
        # status under the lock; bail out cleanly if the gate has closed.
        async with self._get_alock(character_name):
            current_list2 = await self._aload_reflections_full(character_name)
            current2 = self._find_reflection_in_list(current_list2, R['id'])
            if current2 is None or current2.get('status') != 'confirmed':
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: status changed "
                    f"during LLM await (now "
                    f"{current2.get('status') if current2 else 'gone'!r}); "
                    f"discarding LLM decision={action!r} without persona write"
                )
                return 'no_longer_eligible'
            if (await self._aretired_from_promotion(character_name))(current2):
                # Introspection retired it (or its persona line) during the
                # LLM await; suppression changes neither status nor score,
                # so the checks around this one cannot see it.
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: retired by "
                    f"introspection during LLM await; discarding LLM "
                    f"decision={action!r}"
                )
                return 'no_longer_eligible'
            if (
                memory_subject is not None
                and (
                    self._subject_forget_is_active(
                        character_name, memory_subject,
                    )
                    or self._subject_forget_epoch(
                        character_name, memory_subject,
                    ) != promotion_forget_epoch
                )
            ):
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: scoped forget "
                    "overlapped promotion; discarding LLM decision"
                )
                return 'no_longer_eligible'
            if evidence_score(current2, datetime.now()) < EVIDENCE_PROMOTED_THRESHOLD:
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: evidence_score "
                    f"dropped below threshold during LLM await; "
                    f"discarding LLM decision={action!r}"
                )
                return 'no_longer_eligible'
            # Refresh R from the freshly-read view so any merge-evidence
            # math below sees current values, not the pre-LLM snapshot.
            R = current2

        if action == 'promote_fresh':
            from memory.scopes import subject_from_entry
            promote_subject = subject_from_entry(R)
            promote_kwargs = (
                {'subject': promote_subject}
                if promote_subject is not None else {}
            )
            # Keep the reflection lock through the persona mutation. The
            # scoped-forget route opens its tombstone under this same lock, so
            # it either deletes this write afterwards or makes us reject it;
            # there is no gap in which the route can return before a stale
            # promotion recreates persona data.
            async with self._get_alock(character_name):
                current_list3 = await self._aload_reflections_full(character_name)
                current3 = self._find_reflection_in_list(current_list3, R['id'])
                if (
                    current3 is None
                    or current3.get('status') != 'confirmed'
                    # Introspection may retire it (or its persona line) while
                    # the LLM was thinking; neither status nor score changes.
                    or (await self._aretired_from_promotion(character_name))(current3)
                    or (
                        memory_subject is not None
                        and (
                            self._subject_forget_is_active(
                                character_name, memory_subject,
                            )
                            or self._subject_forget_epoch(
                                character_name, memory_subject,
                            ) != promotion_forget_epoch
                        )
                    )
                ):
                    return 'no_longer_eligible'
                rid = current3.get('id')
                clarification_check = getattr(
                    self._persona_manager,
                    'ahas_pending_clarification_for_source',
                    None,
                )
                if rid and inspect.iscoroutinefunction(clarification_check):
                    if (
                        await clarification_check(
                            character_name,
                            source='reflection',
                            source_id=rid,
                            initial_evidence=current3,
                            subject=promote_subject,
                        )
                    ) is True:
                        logger.debug(
                            f"[Promote] {character_name}/{R['id']}: clarification became "
                            f"pending during LLM await; skipping promote_fresh write "
                            f"(attempt already recorded)"
                        )
                        return 'skip_retry_pending'
                already_applied = bool(
                    rid
                    and await self._ascoped_promotion_already_applied(
                        character_name, rid, promote_subject,
                    )
                )
                if already_applied:
                    result = self._persona_manager.FACT_ADDED
                else:
                    counts_kwargs = (
                        {'fact_source_counts': current3['fact_source_counts']}
                        if isinstance(current3.get('fact_source_counts'), dict)
                        else {}
                    )
                    result = await self._persona_manager.aadd_fact(
                        character_name, current3.get('text', ''),
                        entity=target_entity or 'master',
                        source='reflection', source_id=current3['id'],
                        speaker_provenance=current3,
                        initial_evidence=current3,
                        **promote_kwargs,
                        **counts_kwargs,
                    )
                    if (
                        result == self._persona_manager.FACT_QUEUED_CORRECTION
                        and rid
                        and await self._ascoped_promotion_already_applied(
                            character_name, rid, promote_subject,
                        )
                    ):
                        result = self._persona_manager.FACT_ADDED
            if result == self._persona_manager.FACT_ADDED:
                await self._arecord_state_change(
                    character_name, R['id'], 'confirmed', 'promoted',
                )
                return 'promote_fresh'
            # FACT_REJECTED_CARD: contradicts character_card → reflection
            # is permanently denied (no recovery path; the card is fixed).
            if result == self._persona_manager.FACT_REJECTED_CARD:
                await self._arecord_state_change(
                    character_name, R['id'], 'confirmed', 'denied',
                    reason=f'rejected_by_persona_add:{result}',
                )
                return 'reject_by_persona'
            # FACT_QUEUED_CORRECTION: contradicts an EXISTING non-card fact;
            # PersonaManager has queued an async LLM correction. The user's
            # confirming intent (which got the reflection to confirmed) is
            # NOT denied — the correction queue may resolve in either
            # direction once the LLM weighs in. Keep the reflection in
            # `confirmed` so a future promote cycle can revisit it after
            # backoff (or after the correction queue has resolved); the
            # throttle counter we already bumped this round prevents a
            # tight retry loop.
            logger.info(
                f"[Promote] {character_name}/{R['id']}: aadd_fact returned "
                f"{result} (correction queued); reflection stays confirmed "
                f"for retry after correction resolves"
            )
            return 'queued_correction'

        if action == 'merge_into':
            target_id = decision.get('target_id')
            merged_text = decision.get('merged_text')
            if (not isinstance(target_id, str)
                    or not target_id.startswith('persona.')
                    or not isinstance(merged_text, str)
                    or not merged_text.strip()):
                # LLM returned malformed merge_into — RFC §3.9.7 constrains
                # target_id to persona.* prefix; reject silently as parse fail.
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: invalid merge_into "
                    f"target_id={target_id!r} merged_text empty/non-str; "
                    f"treating as skip_retry_pending"
                )
                return 'invalid_target'
            # `target_id` is fully-qualified (persona.<entity>.<entry_id>);
            # PersonaManager keys entries by entry_id alone so strip the
            # prefix here. Format: persona.<entity_key>.<entry_id_with_dots_ok>
            #   "persona.master.card_master_abc" -> "card_master_abc"
            #   "persona.master.prom_ref_xyz" -> "prom_ref_xyz"
            parts = target_id.split('.', 2)
            if len(parts) < 3:
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: target_id "
                    f"{target_id!r} missing entity/entry segments"
                )
                return 'invalid_target'
            target_entry_id = parts[2]

            # Pre-flight existence check (under PersonaManager's read
            # path). Note: the canonical re-lookup AND the conservative
            # max-rule evidence aggregation now both happen INSIDE
            # `amerge_into` under the per-character lock — see CodeRabbit
            # PR #936 round-6 Major #2. We pass the reflection's own
            # evidence values; `amerge_into` does the max() against the
            # locked target entry's current evidence so a concurrent
            # `aapply_signal` (or another merge) cannot be rolled back
            # by a stale snapshot computed up here.
            persona_view2 = await self._persona_manager.aget_persona(character_name)
            target_entity_key, target_entry = (
                self._persona_manager._find_entry_with_section(
                    persona_view2, target_entry_id,
                )
            )
            if target_entry is None:
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: merge target "
                    f"{target_entry_id} not found in persona; skip"
                )
                return 'invalid_target'
            if is_permanently_suppressed(target_entry):
                # Merging into a retired entry would hide R's content with it.
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: merge target "
                    f"{target_entry_id} is permanently suppressed; refuse"
                )
                return 'invalid_target'
            if not entry_matches_subject(target_entry, memory_subject):
                # The LLM may hallucinate an entry ID in another domain because global lookup is unbounded; merging
                # would overwrite that entry with this domain's text across isolation boundaries, so revalidate and reject it.
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: merge target "
                    f"{target_entry_id} belongs to a different isolation "
                    f"domain; refuse"
                )
                return 'invalid_target'

            async with self._get_alock(character_name):
                current_list3 = await self._aload_reflections_full(character_name)
                current3 = self._find_reflection_in_list(current_list3, R['id'])
                if (
                    current3 is None
                    or current3.get('status') != 'confirmed'
                    # Introspection may retire it (or its persona line) while
                    # the LLM was thinking; neither status nor score changes.
                    or (await self._aretired_from_promotion(character_name))(current3)
                    or (
                        memory_subject is not None
                        and (
                            self._subject_forget_is_active(
                                character_name, memory_subject,
                            )
                            or self._subject_forget_epoch(
                                character_name, memory_subject,
                            ) != promotion_forget_epoch
                        )
                    )
                ):
                    return 'no_longer_eligible'
                clarification_check = getattr(
                    self._persona_manager,
                    'ahas_pending_clarification_for_source',
                    None,
                )
                if current3.get('id') and inspect.iscoroutinefunction(clarification_check):
                    if (
                        await clarification_check(
                            character_name,
                            source='reflection',
                            source_id=current3['id'],
                            initial_evidence=current3,
                            subject=memory_subject,
                        )
                    ) is True:
                        logger.debug(
                            f"[Promote] {character_name}/{R['id']}: clarification became "
                            f"pending during LLM await; skipping merge_into write "
                            f"(attempt already recorded)"
                        )
                        return 'skip_retry_pending'
                expected_marker = prompt_persona_markers.get(
                    str(target_entry.get('id') or target_entry_id)
                )
                merge_outcome = await self._persona_manager.amerge_into(
                    character_name, target_entry_id, merged_text,
                    reflection_evidence={
                        'reinforcement': float(
                            current3.get('reinforcement', 0.0) or 0.0
                        ),
                        'disputation': float(
                            current3.get('disputation', 0.0) or 0.0
                        ),
                        'rein_last_signal_at': current3.get('rein_last_signal_at'),
                        'disp_last_signal_at': current3.get('disp_last_signal_at'),
                    },
                    source_reflection_id=current3['id'],
                    merged_from_ids=[current3['id']],
                    source_provenance=current3,
                    expected_target_text=(
                        expected_marker[0] if expected_marker is not None else None
                    ),
                    expected_target_version=(
                        (expected_marker[1], expected_marker[2])
                        if expected_marker is not None else None
                    ),
                )
            if merge_outcome == 'stale_target':
                # Keep the retry timing unchanged; only remember the cause so
                # that, if this was the last allowed attempt, the dead-letter
                # reason does not blame the model. The cause is audit only, so
                # failing to write it must not fail the cycle.
                try:
                    await self._arecord_promote_failure(
                        character_name, R['id'], 'target_changed',
                        attempt_at=now_iso,
                    )
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        f"[Promote] {character_name}/{R['id']}: could not record "
                        f"target_changed cause: {exc}"
                    )
                logger.info(
                    f"[Promote] {character_name}/{R['id']}: merge target "
                    f"{target_entry_id} changed during LLM await; discarding "
                    f"stale merge_into for retry"
                )
                return 'skip_retry_pending'
            if merge_outcome == 'not_found':
                logger.warning(
                    f"[Promote] {character_name}/{R['id']}: amerge_into reported "
                    f"not_found mid-flight; treating as invalid_target"
                )
                return 'invalid_target'
            # 'merged' or 'noop' → both leave the persona in the desired
            # post-merge state, so reflection should flip to merged either way.
            await self._arecord_state_change(
                character_name, R['id'], 'confirmed', 'merged',
                absorbed_into=target_entry_id,
            )
            # Surface tracking: treat merge as a confirm-equivalent terminal
            async with self._get_alock(character_name):
                await self._abatch_mark_surfaced_handled(
                    character_name, [R['id']], 'confirmed',
                )
            return 'merge_into'

        if action == 'reject':
            await self._arecord_state_change(
                character_name, R['id'], 'confirmed', 'denied',
                reason='llm_merge_rejected',
                reject_explanation=decision.get('reason'),
            )
            return 'reject'

        # Unknown action — treat as parse failure per §3.9.4 (do NOT
        # downgrade to promote_fresh). Throttle counter already bumped.
        logger.warning(
            f"[Promote] {character_name}/{R['id']}: LLM returned unknown action "
            f"{action!r}; skip_retry_pending"
        )
        return 'skip_retry_pending'
