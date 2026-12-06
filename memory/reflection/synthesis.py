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
"""Synthesis methods for the memory manager."""

from __future__ import annotations





from datetime import datetime, timedelta



from memory.evidence import (
    awaits_user_signal,
    count_fact_sources,
    initial_reinforcement_from_importance,
    is_ai_disclosure,
    merge_observed_days,
    observed_days,
    others_fact_days,
)



from utils.file_utils import (
    robust_json_loads,
)


from utils.token_tracker import set_call_type
from utils.language_utils import (
    detect_prompt_language_with_ascii_fallback,
    get_global_language_full,
)



from memory._reflection.ontology import (
    validate_reflection_ontology as _validate_reflection_ontology,
)

from memory._reflection.schema import (
    merge_covered_fact_ids,
    reflection_id_from_facts as _reflection_id_from_facts,
)
from memory.introspection import (
    PERMANENT_SUPPRESSION_KEY,
    build_permanent_suppression,
    is_permanently_suppressed,
    retirement_blocks_restatement,
)

from memory.facts.recheck_manual import SYNTHESIS_CARRIED_KEY
from utils.cloudsave_runtime import assert_cloudsave_writable
from utils.file_utils import atomic_write_json_async


from ._shared import (
    logger,
    MIN_FACTS_FOR_REFLECTION,
    REFLECTION_COOLDOWN_MINUTES,
)
from .similarity import ascore_against_queries, vectors_ready


# Reflection statuses that still count as an existing impression for the
# pre-synthesis duplicate check (and may receive covered_fact_ids). A promoted
# reflection is represented by its persona copy instead: every promotion path
# writes one through aadd_fact, and that copy is what renders. The reflection
# row is history; once the copy is rewritten or archived it must not absorb
# new facts.
_IMPRESSION_REFLECTION_STATUSES = ('pending', 'confirmed')


def _fresh_fact_count(facts: list[dict]) -> int:
    """How many of ``facts`` no synthesis batch has passed over yet.

    Only these start a batch (``MIN_FACTS_FOR_REFLECTION``); a fact carried
    over from an earlier batch rides along with the next one instead, so
    carrying adds no synthesis call.
    """
    return sum(
        1 for f in facts
        if isinstance(f, dict) and not f.get(SYNTHESIS_CARRIED_KEY)
    )


def _landed_fact_ids(drafts: list[dict]) -> set[str]:
    """Ids of the batch facts the landed drafts of an answer rest on.

    A draft landed if it restated an existing impression (``covered``) or
    has text (written, or the same text as one written). A draft without
    usable ``based_on`` rests on the whole batch, which then absorbs
    everything as before.
    """
    used: set[str] = set()
    for draft in drafts:
        if not (draft.get('covered') or draft.get('text')):
            continue
        used.update(
            f.get('id') for f in draft.get('supporting') or ()
            if isinstance(f, dict) and f.get('id')
        )
    return used


def _oldest_fact_time(facts: list[dict]) -> str | None:
    """When the oldest of ``facts`` was noted; None if any time is missing.

    Stored as ``source_facts_oldest_at``: the render lets a reflection repeat
    a persona line retired as stale only when every fact behind it postdates
    the retirement, and the reflection's own ``created_at`` is merely when
    synthesis ran.
    """
    from memory.temporal import _parse_iso_safe, to_naive_local

    oldest = None
    for fact in facts:
        at = to_naive_local(_parse_iso_safe(fact.get('created_at')))
        if at is None:
            return None
        if oldest is None or at < oldest:
            oldest = at
    return oldest.isoformat() if oldest is not None else None


def _recover_supporting_event_window(
    supporting: list[dict], *, needs_end: bool,
) -> tuple[str | None, str | None]:
    """Recover explicit event bounds from supporting facts when synthesis emits no event_when.

    Fact extraction keeps fact prose time-neutral and stores relative timing in
    each fact's resolved ``event_start_at`` / ``event_end_at``. When reflection
    synthesis omits ``event_when``, preserve the supporting facts' explicit
    event window instead of falling back to the later synthesis timestamp.
    """
    from memory._reflection.refine import _merged_event_window, _pick_temporal_boundary
    from memory.temporal import explicit_event_window

    start_iso, end_iso = _merged_event_window(supporting)
    if start_iso is None and end_iso is None:
        return None, None
    if needs_end and end_iso is None:
        bounds = [
            bound
            for fact in supporting
            if isinstance(fact, dict)
            for bound in explicit_event_window(fact)
            if bound is not None
        ]
        end_iso = _pick_temporal_boundary(bounds, latest=True) or start_iso
    return start_iso, end_iso


def _detect_synthesis_prompt_language(text: str) -> str:
    return detect_prompt_language_with_ascii_fallback(
        text,
        ui_language=get_global_language_full(),
    )


def _synthesis_fact_line(fact: dict, ai_mark: str, number: int | None = None) -> str:
    """One fact line of the synthesis prompt.

    The AI's own statements carry ``ai_mark`` so the model can tell them from
    what the user said; REFLECTION_PROMPT says they are no evidence of the
    user's traits or of how the two get along. Lines of the batch itself are
    numbered so the model can name the ones it used (``based_on``); related
    background lines are not.
    """
    mark = ai_mark if is_ai_disclosure(fact) else ''
    prefix = f"[{number}] " if number is not None else ''
    return f"- {prefix}{fact.get('text', '')}{mark} (importance: {fact.get('importance', 5)})"


def _supporting_facts(based_on, facts: list[dict]) -> list[dict]:
    """The facts a synthesized reflection rests on, by the model's ``based_on``.

    ``based_on`` holds 1-based numbers of the numbered fact list. Unusable
    entries are ignored; with none usable (field missing, older prompt, bad
    shape) the whole batch counts, as before the field existed. Besides the
    head-start score and ``fact_source_counts``, it decides which facts the
    batch absorbs: the ones no line rests on are carried to the next batch
    once (``ReflectionEngine._amark_synthesis_batch``).
    """
    if not isinstance(based_on, list):
        return list(facts)
    picked: list[dict] = []
    seen: set[int] = set()
    for item in based_on:
        if isinstance(item, bool) or (isinstance(item, float) and not item.is_integer()):
            continue
        try:
            n = int(item)
        except (TypeError, ValueError):
            continue
        if 1 <= n <= len(facts) and n not in seen:
            seen.add(n)
            picked.append(facts[n - 1])
    return picked or list(facts)


def _synthesis_items(result, limit: int) -> list[dict]:
    """The memory objects of a synthesis answer, at most ``limit``.

    REFLECTION_PROMPT asks for a JSON array; a single object (the older
    format) or ``{"reflections": [...]}`` is accepted too. Non-objects drop.
    """
    if isinstance(result, dict):
        inner = result.get('reflections')
        items = inner if isinstance(inner, list) else [result]
    elif isinstance(result, list):
        items = result
    else:
        return []
    return [item for item in items if isinstance(item, dict)][:max(int(limit), 1)]


def _from_batch(reflection, batch_id: str) -> bool:
    """Whether ``reflection`` was synthesized from the batch ``batch_id``.

    Lines written before a call could yield several carry the batch id as
    their own id; newer ones also record it as ``synthesis_batch_id``.
    """
    return isinstance(reflection, dict) and (
        reflection.get('id') == batch_id
        or reflection.get('synthesis_batch_id') == batch_id
    )


class SynthesisMixin:
    @staticmethod
    def _synthesis_locale_text(facts: list[dict]) -> str:
        """Return raw fact text without importance labels or watermarks."""
        return "\n".join(
            str(fact.get('text', ''))
            for fact in facts
            if fact.get('text')
        )

    async def synthesize_scoped_reflections(
        self,
        lanlan_name: str,
        *,
        max_subjects: int = 1,
        subject_locale_resolver=None,
    ) -> list[dict]:
        """Synthesize a bounded number of ready non-legacy subjects.

        Group traffic can create many independent subjects. Processing at most
        one ready subject per maintenance tick keeps the expensive reflection
        path proportional and prevents a busy group fleet from monopolizing the
        summary model.
        """
        if max_subjects <= 0:
            return []
        from memory.facts import safe_importance
        from memory.scopes import subject_from_entry

        facts = await self._fact_store.aload_facts(lanlan_name)
        grouped: dict[tuple[str, str], dict] = {}
        for fact in facts or []:
            if not isinstance(fact, dict):
                # load_facts preserves legacy/hand-edited non-dict rows; one
                # such row must not disable scoped synthesis for the whole
                # character (the maintenance tick retries and re-raises
                # forever). Recall and dedup already skip them.
                continue
            if fact.get('absorbed') or safe_importance(fact, 0) < 5:
                continue
            if not fact.get('id'):
                # Hand-edited rows without a stable id pass the dict guard
                # but synthesize_reflections sorts on f['id'] — one such row
                # would keep the whole character's scoped synthesis failing.
                continue
            subject = subject_from_entry(fact)
            if subject is None:
                continue
            bucket = grouped.setdefault(
                (subject.key, subject.scope),
                {'subject': subject, 'facts': []},
            )
            bucket['facts'].append(fact)

        ready = [
            bucket for bucket in grouped.values()
            if _fresh_fact_count(bucket['facts']) >= MIN_FACTS_FOR_REFLECTION
        ]
        if not ready:
            return []
        # Round-robin cursor, process-local and reset on restart: begin after the last served subject,
        # advancing regardless of success. Oldest-first lets one dead-letter or failing
        # bucket monopolize the sole slot each tick, starving other subjects;
        # synthesize_reflections backoff saves LLM calls but does not
        # release the slot.
        ready.sort(key=lambda bucket: (
            bucket['subject'].key, bucket['subject'].scope,
        ))
        cursors = getattr(self, '_scoped_synth_cursor', None)
        if cursors is None:
            cursors = {}
            self._scoped_synth_cursor = cursors
        last_served = cursors.get(lanlan_name)
        start = 0
        if last_served is not None:
            for i, bucket in enumerate(ready):
                if (bucket['subject'].key, bucket['subject'].scope) > last_served:
                    start = i
                    break
        created: list[dict] = []
        for offset in range(min(max_subjects, len(ready))):
            bucket = ready[(start + offset) % len(ready)]
            cursors[lanlan_name] = (
                bucket['subject'].key, bucket['subject'].scope,
            )
            selected_locale = None
            if subject_locale_resolver is not None:
                try:
                    selected_locale = await subject_locale_resolver(
                        lanlan_name,
                        bucket['subject'],
                    )
                except Exception as locale_error:  # noqa: BLE001
                    logger.warning(
                        f"[ReflectionSynth] {lanlan_name}/"
                        f"{bucket['subject'].key}: scoped prompt locale "
                        f"解析失败，使用角色 locale: {locale_error}"
                    )
            from utils.language_utils import language_context
            with language_context(selected_locale):
                created.extend(await self.synthesize_reflections(
                    lanlan_name, subject=bucket['subject'],
                ))
        return created

    async def synthesize_reflections(
        self, lanlan_name: str, *, subject=None,
    ) -> list[dict]:
        """Synthesize pending reflections from accumulated unabsorbed facts.

        Called during proactive chat. Returns newly created reflections.

        Idempotency (P1 fix for fatal issue #3):
          1. The reflection id is determined by source_fact_ids
             (_reflection_id_from_facts).
          2. Before the LLM call, check: if the id for this batch of unabsorbed
             facts already exists in reflections.json → skip the LLM and only
             replay the batch's accounting from the saved lines (idempotent).
          3. save_reflections also dedups by id, guarding against concurrent
             synth double-writes.
          4. Always account for the batch at the end (absorb the facts a
             landed line rests on, carry the rest once), so a restart re-run
             after "save succeeded but mark failed" still settles the facts.

        Concurrency (C3 refactor + thinking): the LLM call is outside the lock.
        The lock only guards the tens-of-milliseconds critical section of
        "reload → id dedup → append → save". Thus:
          - During the LLM (90-120s with thinking), other reflection writes for
            the same character aren't blocked (aapply_signal /
            aauto_promote_stale's pending→confirmed section / arecord_mentions /
            aget_followup_topics, etc.)
          - Double-write defense: rid is determined by source_fact_ids
            (deterministic); concurrent synths over the same fact batch compute
            the same rid, and the post-LLM in-lock dedup append catches it. The
            losing side returns [] without polluting the caller's view.
        """
        from memory import organizer
        if not organizer.allowed(lanlan_name, subject):
            # Every caller reaches synthesis through here, so one check covers the
            # background loop and the reflect endpoint alike.
            return []
        from config.prompts.prompts_memory import get_reflection_prompt

        from memory.scopes import coerce_subject
        memory_subject = coerce_subject(subject)
        forget_epoch = (
            self._subject_forget_epoch(lanlan_name, memory_subject)
            if memory_subject is not None else None
        )
        if memory_subject is None:
            unabsorbed = await self._fact_store.aget_unabsorbed_facts(lanlan_name)
        else:
            unabsorbed = await self._fact_store.aget_unabsorbed_facts(
                lanlan_name, subject=memory_subject,
            )
        if _fresh_fact_count(unabsorbed) < MIN_FACTS_FOR_REFLECTION:
            return []

        # Backoff keys cover **all** unabsorbed facts, computed before capping.
        # Never use rid, the capped top-N subset hash: poisoned
        # dead-letter top-N batches exclude new low-importance facts,
        # leaving rid unchanged and synthesis permanently skipped, starving the entire pool (Codex P2).
        # Full-set keys change for any new fact, resetting budgets for another attempt.
        all_unabsorbed_ids = sorted(f['id'] for f in unabsorbed)
        backoff_key = _reflection_id_from_facts(all_unabsorbed_ids)

        # Cap unabsorbed facts entering synthesis. Upstream
        # aget_unabsorbed_facts lacks limits and may accumulate hundreds
        # after long absences. Sort importance descending, creation ascending, take top N,
        # preventing huge prompts.
        from config import REFLECTION_SYNTHESIS_FACTS_MAX
        from memory.facts import safe_importance
        if len(unabsorbed) > REFLECTION_SYNTHESIS_FACTS_MAX:
            # Facts no batch has shown go first: they are what started this
            # one, and carried facts must not push them to another call.
            unabsorbed = sorted(
                unabsorbed,
                key=lambda f: (
                    bool(f.get(SYNTHESIS_CARRIED_KEY)),
                    -safe_importance(f),
                    str(f.get('created_at') or ''),
                ),
            )[:REFLECTION_SYNTHESIS_FACTS_MAX]

        # Sort once, aligning disk fields with _reflection_id_from_facts' sorted input,
        # eliminating sorted-hash/unsorted-storage asymmetry.
        source_fact_ids = sorted(f['id'] for f in unabsorbed)
        rid = _reflection_id_from_facts(source_fact_ids)

        # Idempotent short circuit: reflection already persisted for these facts;
        # skip LLM, complete mark_absorbed only, restart recovery for fatal point 3.
        # Unlocked advisory checks avoid unnecessary inference; final
        # locked dedup repeats against concurrent writes during LLM calls.
        existing_reflections = await self.aload_reflections(lanlan_name)
        persisted = [r for r in existing_reflections if _from_batch(r, rid)]
        if persisted:
            # Replay the batch's accounting from the lines it saved: a fact
            # only a covered skip used is carried once more instead of
            # absorbed, never the reverse. A line that lists no facts rests on
            # the whole batch, as before. Repeats of the same batch are no-ops.
            used: set[str] = set()
            for r in persisted:
                rested_on = [
                    fid for fid in r.get('source_fact_ids') or ()
                    if isinstance(fid, str)
                ]
                used.update(rested_on or source_fact_ids)
            await self._amark_synthesis_batch(
                lanlan_name, source_fact_ids, used, batch_id=rid,
            )
            logger.info(
                f"[Reflection] {lanlan_name}: 检测到同批 facts 已合成过 reflection "
                f"{rid}，跳过 LLM，按已保存的反思补记账"
            )
            return []

        # Dead-letter backoff: same unabsorbed set/backoff_key failed synthesis at least
        # MEMORY_LIVENESS_MAX_ATTEMPTS times, so stop identical empty LLM work every 180s.
        # Any fact addition/removal changes keys and naturally resets counts (user audit #2).
        # Time healing: unchanged idle pools allow a probe every MEMORY_DEAD_LETTER_SELF_HEAL_SECONDS,
        # recovering transient outages while limiting poisoned batches to once per five hours.
        from config import (
            MEMORY_LIVENESS_MAX_ATTEMPTS,
            MEMORY_DEAD_LETTER_SELF_HEAL_SECONDS,
        )
        from memory.temporal import cooldown_elapsed
        synth_entry = (await self._aload_synth_backoff(lanlan_name)).get(backoff_key, {})
        synth_attempts = synth_entry.get("n", 0)
        if synth_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS and not cooldown_elapsed(
            synth_entry.get("at"), MEMORY_DEAD_LETTER_SELF_HEAL_SECONDS,
        ):
            logger.debug(
                f"[Reflection] {lanlan_name}: backoff_key {backoff_key} 合成连续失败 "
                f"{synth_attempts} 次 ≥ {MEMORY_LIVENESS_MAX_ATTEMPTS}，dead-letter 跳过"
                f"（未到 {MEMORY_DEAD_LETTER_SELF_HEAL_SECONDS}s 自愈窗口）"
            )
            return []

        _, _, _, _, name_mapping, _, _, _, _ = await self._config_manager.aget_character_data()
        prompt_lang = _detect_synthesis_prompt_language(
            self._synthesis_locale_text(unabsorbed),
        )
        from config.prompts.prompts_memory import (
            get_neutral_human_label,
            get_reflection_ai_disclosure_mark,
        )
        from utils.prompt_fence import fence_safe, render_prompt_template

        if memory_subject is not None:
            # Scoped synthesis never injects private-chat master names: legacy reflection templates'
            # {MASTER_NAME} asks for insights about the master, rewriting correctly
            # owned member facts as private-owner reflections, mirroring extraction's
            # speaker_label fix. Use subject.key as a mechanical descriptor; fact text
            # already contains readable member labels, preserving model anchoring.
            master_name = memory_subject.key
        else:
            master_name = str((name_mapping or {}).get('human') or '').strip() or get_neutral_human_label(prompt_lang)

        ai_mark = get_reflection_ai_disclosure_mark(prompt_lang).replace(
            '{LANLAN_NAME}', lanlan_name,
        )
        facts_text = "\n".join(
            fence_safe(_synthesis_fact_line(f, ai_mark, number))
            for number, f in enumerate(unabsorbed, 1)
        )
        related_block = await self._build_related_context_block(
            lanlan_name,
            unabsorbed,
            subject=memory_subject,
            prompt_lang=prompt_lang,
        )
        impressions_block, impression_candidates = (
            await self._build_existing_impressions_block(
                lanlan_name,
                unabsorbed,
                subject=memory_subject,
                prompt_lang=prompt_lang,
            )
        )
        reflection_prompt = get_reflection_prompt(prompt_lang)
        prompt = render_prompt_template(
            reflection_prompt,
            {
                'RELATED_CONTEXT_BLOCK': related_block,
                'EXISTING_IMPRESSIONS_BLOCK': impressions_block,
                'FACTS': facts_text,
                'LANLAN_NAME': lanlan_name,
                'MASTER_NAME': master_name,
            },
        )

        try:
            set_call_type("memory_reflection")
            api_config = await self._config_manager.aget_model_api_config('memory')
            # Timeout: see MEMORY_LLM_HARD_TIMEOUT_SECONDS. Upstream forwarding
            # caps at 120s, clients at ≤110s. Thinking-enabled multi-field
            # JSON ontology is longer than classification, justifying 110s. LLM runs unlocked,
            # not blocking same-character reflection writes.
            # No business retries: one call terminal; outer try/except returns [].
            # Explicit thinking benefits creative/structured synthesis, ontology-field
            # consistency, and reflection quality. Budget/fallback: memory.thinking_llm.
            from config import (
                MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                REFLECTION_SYNTHESIS_MAX_PER_BATCH,
            )
            from memory.thinking_llm import ainvoke_thinking
            resp, _ = await ainvoke_thinking(  # noqa: LLM_INPUT_BUDGET  # prompt assembled from token-capped memory components (REFLECTION_*/RECALL_* budgets in the prompt builder).
                api_config, prompt,
                timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                call_label=f"{lanlan_name} memory_reflection",
            )
            raw = resp.content.strip()
            if raw.startswith("```"):
                raw = raw.replace("```json", "").replace("```", "").strip()
            result = robust_json_loads(raw)
            items = _synthesis_items(result, REFLECTION_SYNTHESIS_MAX_PER_BATCH)
            if not items:
                logger.warning(f"[Reflection] LLM 返回里没有记忆对象: {type(result)}")
                await self._abump_synth_backoff(lanlan_name, backoff_key, "non-dict response")
                return []
            drafts = [
                draft for draft in (
                    self._parse_synthesis_draft(
                        lanlan_name, item, unabsorbed, impression_candidates,
                        memory_subject,
                    )
                    for item in items
                )
                if draft is not None
            ]
        except Exception as e:
            logger.warning(f"[Reflection] 合成失败: {e}")
            await self._abump_synth_backoff(lanlan_name, backoff_key, f"LLM/parse exception: {e}")
            return []

        # A memory that restates an existing impression: point that impression
        # at the facts it rests on, but create nothing and add no evidence
        # (re-scoring restated lines is what let hollow relationship sentences
        # crowd the render budget). Recorded in its own lock section before the
        # new lines, which reload the view.
        covered_any = False
        reobserved: list[str] = []
        skips = [draft for draft in drafts if draft['skip_key'] is not None]
        if skips:
            async with self._get_alock(lanlan_name):
                if self._subject_forget_overlapped(
                    lanlan_name, memory_subject, forget_epoch,
                ):
                    logger.info(
                        f"[Reflection] {lanlan_name}: subject forget overlapped "
                        f"synthesis for {memory_subject.key}/"
                        f"{memory_subject.scope}; dropping late skip"
                    )
                    return []
                for draft in skips:
                    draft['covered'] = await self._arecord_covered_facts_locked(
                        lanlan_name, impression_candidates[draft['skip_key']],
                        sorted(f['id'] for f in draft['supporting']),
                        subject=memory_subject,
                        facts=draft['supporting'],
                        reobserved=reobserved,
                    )
                    covered_any = covered_any or draft['covered']
        for reflection_id in dict.fromkeys(reobserved):
            await self._areinforce_reobserved(lanlan_name, reflection_id)
        new_drafts: list[dict] = []
        seen_texts: set[str] = set()
        for draft in drafts:
            if draft.get('covered'):
                logger.info(
                    f"[Reflection] {lanlan_name}: {len(draft['supporting'])} 条事实已被 "
                    f"{draft['skip_key']} 覆盖，不新增反思"
                )
                continue
            if draft['skip_key'] is not None:
                logger.info(
                    f"[Reflection] {lanlan_name}: skip 目标 {draft['skip_key']} "
                    f"已不再有效，按正常新增处理"
                )
            # Two objects with the same line are one memory.
            if draft['text'] and draft['text'] not in seen_texts:
                seen_texts.add(draft['text'])
                new_drafts.append(draft)

        if not new_drafts:
            if covered_any:
                await self._aclear_synth_backoff(lanlan_name, backoff_key)
                await self._amark_synthesis_batch(
                    lanlan_name, source_fact_ids, _landed_fact_ids(drafts),
                    batch_id=rid,
                )
                return []
            await self._abump_synth_backoff(lanlan_name, backoff_key, "empty reflection text")
            return []

        now = datetime.now()
        now_iso = now.isoformat()
        built = []
        for index, draft in enumerate(new_drafts):
            # The first line keeps the batch id (what older code wrote, so
            # its idempotency check still recognizes the batch); the others
            # derive theirs from it. All carry synthesis_batch_id.
            reflection_id = (
                rid if index == 0
                else _reflection_id_from_facts(source_fact_ids + [f"#{index}"])
            )
            reflection = self._build_synthesized_reflection(
                draft, reflection_id, rid, now, memory_subject,
            )
            # A restatement of a line introspection retired is stored already
            # retired: it would otherwise sit in the prompt until next week's run.
            # Checked before the lock -- it may embed the new text; the save
            # rechecks only entries retired since.
            restated, restatement_seen = await self._afind_retired_restatement(
                lanlan_name, draft['text'], subject=memory_subject,
            )
            if restated is not None:
                self._store_as_restatement(lanlan_name, reflection, restated, now_iso)
            built.append((
                reflection, draft['text'], restated, restatement_seen,
                draft.get('supersedes') or [],
            ))

        # ── Lock only reload + deduplicated append + save ──
        created: list[dict] = []
        persisted_elsewhere = False
        async with self._get_alock(lanlan_name):
            if self._subject_forget_overlapped(
                lanlan_name, memory_subject, forget_epoch,
            ):
                # The source facts were erased while the LLM was in flight.
                # A late result must not recreate an immediately recallable
                # scoped reflection after the forget response.
                logger.info(
                    f"[Reflection] {lanlan_name}: subject forget overlapped "
                    f"synthesis for {memory_subject.key}/"
                    f"{memory_subject.scope}; dropping late result"
                )
                return []
            # Reload against concurrent synthesis during inference, deduplicating IDs/appending current lists.
            reflections = await self.aload_reflections(lanlan_name)
            if any(_from_batch(r, rid) for r in reflections):
                persisted_elsewhere = True
                logger.info(
                    f"[Reflection] {lanlan_name}: 批次 {rid} 已被并发 synth 写入，跳过重复 append"
                )
            else:
                for reflection, text, restated, restatement_seen, supersedes in built:
                    if restated is None:
                        # Introspection may have retired a matching line after the
                        # unlocked check; reflections are retired under this lock.
                        restated = await self._arecheck_retired_restatement(
                            lanlan_name, text, reflections, restatement_seen,
                            subject=memory_subject,
                        )
                        if restated is not None:
                            self._store_as_restatement(
                                lanlan_name, reflection, restated, now_iso,
                            )
                    reflections.append(reflection)
                    created.append(reflection)
                    # A line resting only on the AI's own words is held back
                    # from the chat prompt until the user backs it; it must not
                    # retire a line the prompt still shows.
                    if (
                        restated is None
                        and supersedes
                        and not awaits_user_signal(reflection)
                    ):
                        self._retire_superseded_locked(
                            lanlan_name, reflection, supersedes, reflections,
                            now_iso, subject=memory_subject,
                        )
                await self.asave_reflections(lanlan_name, reflections)

        # Reflection persisted by us or another writer: clear the full-set synthesis
        # backoff outside locks; _aclear_synth_backoff acquires its own, avoiding
        # reentrant deadlock.
        await self._aclear_synth_backoff(lanlan_name, backoff_key)

        # Always mark idempotently, covering crashes after save before this step.
        # Facts a landed line rests on are absorbed; the rest get one more batch.
        # A concurrent run that persisted this batch first accounts for it from
        # its own lines; ours were discarded, so they decide nothing.
        # fact_store owns locks; reflection locking unnecessary.
        if not persisted_elsewhere:
            await self._amark_synthesis_batch(
                lanlan_name, source_fact_ids, _landed_fact_ids(drafts),
                batch_id=rid,
            )

        # Concurrent branches persisted another object's version: return nothing
        # rather than unpersisted ghost reflections (returns are reflections
        # created by this call).
        for reflection in created:
            # Never logger-log reflection text (privacy); local print fallback only. Scoped
            # group/member text never even enters stdout, often collected as application
            # logs and thus exporting scoped private data.
            logger.info(
                f"[Reflection] {lanlan_name}: 合成了新反思 {reflection['id']} "
                f"(len={len(reflection['text'])} chars)"
            )
            if memory_subject is None:
                print(f"[Reflection] {lanlan_name}: 新反思 {reflection['id']}: {reflection['text'][:50]}...")
        return created

    async def _amark_synthesis_batch(
        self, lanlan_name: str, source_fact_ids: list[str], used: set[str],
        *, batch_id: str,
    ) -> None:
        """Absorb the batch facts a landed line rests on; carry the rest once.

        ``used`` comes from ``_landed_fact_ids``. A fact no landed line rests
        on -- say a correction the model did not pick up -- is not absorbed
        yet: ``FactStore.mark_synthesis_leftover`` keeps it for the next batch
        once, then absorbs it; ``batch_id`` makes a second accounting of the
        same batch (a concurrent run, or a replay) count once.
        """
        absorbed = [fid for fid in source_fact_ids if fid in used]
        leftover = [fid for fid in source_fact_ids if fid not in used]
        if absorbed:
            await self._fact_store.amark_absorbed(lanlan_name, absorbed)
        if leftover:
            await self._fact_store.amark_synthesis_leftover(
                lanlan_name, leftover, batch_id,
            )

    def _parse_synthesis_draft(
        self, lanlan_name: str, item: dict, unabsorbed: list[dict],
        impression_candidates: dict, memory_subject,
    ) -> dict | None:
        """One memory object of a synthesis answer, validated; None to drop it.

        ``supporting`` is the facts it rests on (``based_on``, else the whole
        batch); ``skip_key`` is the existing impression it restates, if any.
        """
        supporting = _supporting_facts(item.get('based_on'), unabsorbed)
        skip_key = self._synthesis_skip_key(item, impression_candidates)
        if skip_key is None and item.get('skip') is True:
            logger.info(
                f"[Reflection] {lanlan_name}: skip 指向的 id 不在候选集合里，"
                f"按正常新增处理"
            )
        reflection_text = item.get('reflection', '')
        if not isinstance(reflection_text, str):
            if skip_key is None:
                logger.warning(f"[Reflection] reflection 字段非 str: {type(reflection_text)}")
                return None
            # A valid skip needs no text; it only matters if the skip
            # target vanishes, and then an empty text is dropped.
            reflection_text = ''
        reflection_text = reflection_text.strip()
        semantic_entity = item.get('entity', 'relationship')
        if semantic_entity not in ('master', 'neko', 'relationship'):
            semantic_entity = 'relationship'
        reflection_entity = (
            memory_subject.kind if memory_subject is not None
            else semantic_entity
        )

        # Ontology fields (RFC §3). Missing fields are tolerated — we
        # only enforce consistency when the LLM does fill them in, so
        # older prompts stay compatible. Validation failure degrades
        # to null (soft fail) rather than dropping the whole reflection.
        rel_type = item.get('relation_type')
        if rel_type is not None and not isinstance(rel_type, str):
            rel_type = None
        temporal = item.get('temporal_scope')
        if temporal is not None and not isinstance(temporal, str):
            temporal = None
        subject_label = item.get('subject')
        if subject_label is not None and not isinstance(subject_label, str):
            subject_label = None
        # Schema v2: LLM outputs relative event_when_raw (offset+unit),
        # resolved against created_at. Missing whole/start/end sections are possible;
        # normalize_event_when converts malformed values to None.
        from memory.temporal import normalize_event_when as _norm_when
        event_when_raw = _norm_when(item.get('event_when'))

        ok, reason = _validate_reflection_ontology(
            semantic_entity, rel_type, temporal, reflection_text,
        )
        if not ok:
            logger.info(
                f"[Reflection] ontology 验证不通过({reason})，降级为 null: "
                f"entity={reflection_entity} rel_type={rel_type}"
            )
            # Strip the entire ontology tuple — keeping `subject` while
            # dropping the rest would leave a half-structured record
            # (no class but still a subject label), which downstream
            # grouping/filtering can't interpret consistently.
            rel_type = None
            temporal = None
            subject_label = None
        return {
            'skip_key': skip_key,
            # A restatement retires nothing: only a new line can overturn one.
            'supersedes': (
                [] if skip_key is not None
                else self._synthesis_supersedes(item, impression_candidates)
            ),
            'text': reflection_text,
            'entity': reflection_entity,
            'relation_type': rel_type,
            'temporal_scope': temporal,
            'subject': subject_label,
            'event_when_raw': event_when_raw,
            'supporting': supporting,
        }

    def _build_synthesized_reflection(
        self, draft: dict, reflection_id: str, batch_id: str, now: datetime,
        memory_subject,
    ) -> dict:
        """A new reflection from one parsed memory of a synthesis answer."""
        from memory.facts import safe_importance

        now_iso = now.isoformat()
        supporting = draft['supporting']
        # Importance-based reinforcement seeds give key-event reflections positive
        # starting scores without many user confirmations before CONFIRMED thresholds.
        # Bypass aapply_signal: synthesis has no event log. Initialize dictionaries
        # directly; synthesis is not event-sourced and initial values are ground truth.
        # Only the user's facts among those the reflection rests on earn a head
        # start: the AI's own statements are no evidence, and an unrelated
        # user fact elsewhere in the batch is no evidence for this line.
        user_facts = [f for f in supporting if not is_ai_disclosure(f)]
        initial_rein = (
            initial_reinforcement_from_importance(
                max(safe_importance(f) for f in user_facts),
            )
            if user_facts else 0.0
        )

        # Schema v2: event_start/end are ISO anchors shared by facts/reflections.
        # Fallbacks depend on temporal_scope:
        #   - state / episode need end for TTL, defaulting missing end to start
        #   - pattern permits end=None for ongoing patterns without endings
        #   - temporal=None/legacy follows pattern, conservatively avoiding fade-out
        from memory.temporal import (
            compute_event_timestamps as _compute_ts,
        )
        from config import MEMORY_SCHEMA_VERSION_CURRENT as _SCHEMA_V
        temporal = draft['temporal_scope']
        _needs_end = temporal in ('state', 'episode')
        if draft['event_when_raw'] is not None:
            event_start_at, event_end_at = _compute_ts(
                draft['event_when_raw'],
                now_iso,
                fallback_start=True,
                fallback_end=_needs_end,
            )
        else:
            rec_start, rec_end = _recover_supporting_event_window(
                supporting, needs_end=_needs_end,
            )
            if rec_start is not None or rec_end is not None:
                event_start_at = rec_start or now_iso
                event_end_at = rec_end
            else:
                event_start_at, event_end_at = _compute_ts(
                    None,
                    now_iso,
                    fallback_start=True,
                    fallback_end=_needs_end,
                )

        supporting_ids = sorted(f['id'] for f in supporting)
        reflection = self._normalize_reflection({
            'id': reflection_id,
            'text': draft['text'],
            'entity': draft['entity'],
            'status': 'pending',  # pending | confirmed | denied | promoted | archived
            # The facts this line rests on (``based_on``, else the whole
            # batch); the batch absorbs these, the rest are carried once.
            'source_fact_ids': supporting_ids,
            # The batch it was synthesized from: lines of one batch share it,
            # and the idempotency checks look for it.
            'synthesis_batch_id': batch_id,
            # How many of those facts are the user's and how many the AI's own
            # (memory.evidence.awaits_user_signal holds back a reflection
            # resting only on the latter), and which facts that covers
            # (refine dedupes against it, memory.evidence.counted_fact_ids).
            # On a new line it equals source_fact_ids; it is kept separate
            # because refine and merge grow the two differently, and lines
            # written while source_fact_ids was the whole batch rely on it.
            'fact_source_counts': count_fact_sources(supporting),
            'counted_fact_ids': supporting_ids,
            'source_facts_oldest_at': _oldest_fact_time(supporting),
            'created_at': now_iso,
            'feedback': None,
            'next_eligible_at': (now + timedelta(minutes=REFLECTION_COOLDOWN_MINUTES)).isoformat(),
            'reinforcement': initial_rein,
            'rein_last_signal_at': now_iso if initial_rein > 0 else None,
            # Ontology (RFC §3). May be None if the model omitted them or
            # validation demoted them. Callers that want to filter or group
            # by relation_type should treat None as "uncategorized".
            'relation_type': draft['relation_type'],
            'temporal_scope': temporal,
            'subject': draft['subject'],
            # Schema v2 event timing (memory/temporal.py)
            'event_when_raw': draft['event_when_raw'],
            'event_start_at': event_start_at,
            'event_end_at': event_end_at,
            'schema_version': _SCHEMA_V,
        })
        from memory.speaker_trust import provenance_of_entries
        reflection.update(provenance_of_entries(supporting))
        if memory_subject is not None:
            reflection.update(memory_subject.as_entry_fields())
            # Simplified group memory: scoped reflections bypass evidence confirmation. Group/member
            # subjects lack user confirmations (surfacing defaults legacy-only) and
            # stage-2 signals (scoped facts persist with signal_processed=True),
            # making pending permanent dead ends. Synthesis aggregates ≥MIN_FACTS_FOR_REFLECTION
            # facts as the quality gate, persisting confirmed directly. Lifecycle uses zero-LLM
            # time-driven aauto_promote_time_driven scoped
            # passes, promoting aged confirmed entries into scoped personas.
            reflection['status'] = 'confirmed'
            reflection['confirmed_at'] = now_iso
            reflection['auto_confirmed'] = True
            # The days it was seen in others' words, the scoped promotion
            # gate (memory.evidence.scoped_promotion_ready); empty when it
            # rests only on the character's own words.
            reflection['observed_days'] = others_fact_days(supporting)
            # Confirmed rendering (_filter_active_confirmed) requires evidence_score
            # strictly >0, but scoped reflections never receive evidence. Importance≤6
            # batches seed 0.0, hiding reflections from group /scoped_context until
            # time-driven persona promotion. Give minimal positive
            # seeds for immediate visibility; exponential decay never reaches zero.
            if float(reflection.get('reinforcement') or 0.0) <= 0.0:
                reflection['reinforcement'] = 0.1
                reflection['rein_last_signal_at'] = now_iso
        return reflection

    async def _build_related_context_block(
        self,
        lanlan_name: str,
        unabsorbed: list[dict],
        *,
        subject=None,
        prompt_lang: str = "zh",
    ) -> str:
        """When embeddings are available, recall absorbed facts as RELATED_CONTEXT;
        unavailable / empty recall → return an empty string (the
        {RELATED_CONTEXT_BLOCK} render disappears; the prompt is equivalent to
        the pre-change one). Distant facts are reference-only: they don't enter
        source_fact_ids and aren't mark_absorbed — idempotency is guaranteed by
        the rid hash of the unabsorbed set."""
        try:
            from memory.embeddings import (
                get_embedding_service,
                is_cached_embedding_valid,
            )
            # Check both sticky is_disabled and READY is_available:
            # INIT/LOADING has is_disabled=False but is_available=False.
            # Disabled-only checks let rerankers degrade to evidence-only ordering, injecting unrelated historical
            # facts as relevant context (Codex P2 #1392).
            service = get_embedding_service()
            if service.is_disabled() or not service.is_available():
                return ""
            model_id = service.model_id()
            if not model_id:
                return ""
        except Exception:
            return ""

        if not unabsorbed:
            return ""

        unabsorbed_ids = {f['id'] for f in unabsorbed if 'id' in f}
        try:
            # Phase C-2: full pools include archives, recalling old absorbed facts too.
            all_facts = await self._fact_store.aload_facts_full(lanlan_name)
        except Exception as e:
            logger.warning(f"[Reflection] related context load_facts 失败: {e}")
            return ""

        from memory.scopes import filter_entries_for_subjects
        all_facts = filter_entries_for_subjects(
            all_facts,
            [subject] if subject is not None else None,
        )

        # Codex P2 #1392: prefilter valid embeddings before reranking.
        # Facts lack evidence score; rerank=False coarse_rank with stale/missing
        # embeddings after model changes/before backfill falls back to
        # evidence_score=0, near-random ordering,
        # injecting arbitrary background facts. Filter first; empty pools return early,
        # preferring absent RELATED_CONTEXT to irrelevant history.
        absorbed_pool = [
            f for f in all_facts
            if f.get('absorbed')
            and f.get('id') not in unabsorbed_ids
            # Exclude subject_archived_at time-archived rows from synthesis
            # background. Already excluded from recall/rendering, they could otherwise enter revived
            # synthesis as RELATED_CONTEXT and be laundered into active reflections,
            # silently bypassing archival.
            and not f.get('subject_archived_at')
            and not f.get('arbitration_archived_at')
            and is_cached_embedding_valid(f, f.get('text', ''), model_id)
        ]
        if not absorbed_pool:
            return ""

        query_texts = [f.get('text', '') for f in unabsorbed if f.get('text')]
        if not query_texts:
            return ""

        try:
            from memory.recall import MemoryRecallReranker
            from config import (
                REFLECTION_RELATED_PER_QUERY_K,
                REFLECTION_RELATED_TOTAL_CAP,
            )
            reranker = MemoryRecallReranker()
            # Per-query top-K: every unabsorbed fact gets PER_QUERY_K, then union dedup
            # and TOTAL_CAP, never global max-pool budgets. See
            # aretrieve_per_query_topk docs and PR #1401: dispersed topics let max-pool
            # exclude rare themes from anchors; per-query quotas
            # give each fact its own nearest neighbors.
            related = await reranker.aretrieve_per_query_topk(
                absorbed_pool, query_texts,
                per_query_k=REFLECTION_RELATED_PER_QUERY_K,
                total_cap=REFLECTION_RELATED_TOTAL_CAP,
            )
        except Exception as e:
            logger.warning(f"[Reflection] related context 召回失败: {e}")
            return ""

        if not related:
            return ""

        from config.prompts.prompts_memory import (
            get_reflection_ai_disclosure_mark,
            get_reflection_related_context_note,
        )
        from utils.prompt_fence import fence_safe

        ai_mark = get_reflection_ai_disclosure_mark(prompt_lang).replace(
            '{LANLAN_NAME}', lanlan_name,
        )
        related_text = "\n".join(fence_safe(_synthesis_fact_line(f, ai_mark)) for f in related)
        return (
            "======以下为相关历史背景======\n"
            f"{related_text}\n"
            f"（{get_reflection_related_context_note(prompt_lang)}）\n"
            "======以上为相关历史背景======\n\n"
        )

    async def _build_existing_impressions_block(
        self,
        lanlan_name: str,
        unabsorbed: list[dict],
        *,
        subject=None,
        prompt_lang: str = "zh",
    ) -> tuple[str, dict[str, dict]]:
        """Show the batch's nearest existing impressions so the LLM can skip.

        Candidates are active reflections (pending / confirmed) and
        non-protected persona entries of the same subject, ranked by max
        cosine against the batch; entries introspection retired are left out,
        and so are reflections the render hides behind a retired persona line
        (``retired_persona_hides``), or a fresh fact could be swallowed as a
        repeat of a line that no longer reaches the model -- for a line
        retired as stale, the very facts that would bring it back. Returns ``(block, candidates)``, where
        ``candidates`` maps every id shown in the block to its target, which
        also records the text the model saw. Without usable vectors both are
        empty, so the prompt is unchanged.
        """
        from config import (
            REFLECTION_EXISTING_IMPRESSIONS_MAX_TOKENS,
            REFLECTION_EXISTING_IMPRESSIONS_TOP_K,
            REFLECTION_TEXT_MAX_TOKENS,
        )
        from memory.scopes import entry_matches_subject

        if not vectors_ready():
            return "", {}
        pool: list[tuple[str, dict, dict]] = []
        try:
            reflections = await self._aload_reflections_full(lanlan_name)
            persona = await self._persona_manager.aget_persona(lanlan_name)
        except Exception as e:
            logger.warning(f"[Reflection] existing impressions 加载失败: {e}")
            return "", {}
        hidden = self._persona_manager.retired_persona_hides(persona or {})
        for r in reflections:
            if (
                r.get('status') in _IMPRESSION_REFLECTION_STATUSES
                and str(r.get('text') or '').strip()
                and not is_permanently_suppressed(r)
                and not hidden(r)
                and entry_matches_subject(r, subject)
            ):
                pool.append((
                    f"reflection.{r['id']}",
                    {'kind': 'reflection', 'id': r['id'], 'text': r['text']},
                    r,
                ))
        for section_key, section in (persona or {}).items():
            if not isinstance(section, dict):
                continue
            for e in section.get('facts') or []:
                # Scoped sections share the persona file; the subject check
                # keeps group/member entries out of other domains' candidates.
                if (
                    isinstance(e, dict)
                    and e.get('id')
                    and not e.get('protected')
                    and not is_permanently_suppressed(e)
                    and str(e.get('text') or '').strip()
                    and entry_matches_subject(e, subject)
                ):
                    pool.append((
                        f"persona.{section_key}.{e['id']}",
                        {
                            'kind': 'persona', 'section': section_key,
                            'id': e['id'], 'text': e['text'],
                        },
                        e,
                    ))
        if not pool:
            return "", {}

        scores = await ascore_against_queries(unabsorbed, [e for _, _, e in pool])
        if scores is None:
            return "", {}
        ranked: list[int] = []
        seen_texts: set[str] = set()
        for i in sorted(
            (i for i, score in enumerate(scores) if score is not None),
            key=lambda i: scores[i],
            reverse=True,
        ):
            # Identical lines (e.g. one sentence in two persona sections) take
            # one slot; the rest go to other impressions.
            text = str(pool[i][2].get('text') or '').strip()
            if text in seen_texts:
                continue
            seen_texts.add(text)
            ranked.append(i)
            if len(ranked) >= REFLECTION_EXISTING_IMPRESSIONS_TOP_K:
                break
        if not ranked:
            return "", {}

        from utils.prompt_fence import fence_safe
        from utils.tokenize import take_lines_within_token_budget, truncate_to_tokens
        lines = []
        for i in ranked:
            full_text = str(pool[i][2].get('text') or '').strip()
            shown_text = truncate_to_tokens(full_text, REFLECTION_TEXT_MAX_TOKENS)
            # A line the model saw only part of cannot be superseded whole.
            pool[i][1]['shown_whole'] = shown_text == full_text
            lines.append(f"[{pool[i][0]}] " + fence_safe(shown_text))
        lines, _dropped = take_lines_within_token_budget(
            lines, REFLECTION_EXISTING_IMPRESSIONS_MAX_TOKENS,
        )
        candidates = {pool[i][0]: pool[i][1] for i in ranked[:len(lines)]}
        from config.prompts.prompts_memory import (
            get_reflection_existing_impressions_note,
        )
        block = (
            "======以下为已有印象======\n"
            + "\n".join(lines)
            + "\n======以上为已有印象======\n"
            + f"{get_reflection_existing_impressions_note(prompt_lang)}\n\n"
        )
        return block, candidates

    @staticmethod
    def _retire_superseded_locked(
        lanlan_name: str, reflection: dict, targets: list[dict],
        reflections: list[dict], now_iso: str, *, subject=None,
    ) -> list[str]:
        """Retire the reflections a new line overturns; call under the lock.

        A target is retired only while it is still the active line the model
        saw: same text, pending or confirmed, not retired yet, same subject.
        It stays on disk with the usual retirement marker (issue
        ``contradiction``, which does not block a later restatement) plus
        ``superseded_by``; dropping the marker brings it back. The new line
        records the ids in ``supersedes``. Returns the retired ids.
        """
        from memory.scopes import entry_matches_subject

        by_id = {
            r.get('id'): r for r in reflections
            if isinstance(r, dict) and r.get('id')
        }
        retired: list[str] = []
        for target in targets:
            entry = by_id.get(target['id'])
            if (
                entry is None
                or entry is reflection
                or entry.get('status') not in _IMPRESSION_REFLECTION_STATUSES
                or entry.get('text') != target['text']
                or is_permanently_suppressed(entry)
                or not entry_matches_subject(entry, subject)
            ):
                continue
            marker = build_permanent_suppression(
                'superseded by a newer reflection', now_iso,
                issue='contradiction',
            )
            marker['superseded_by'] = reflection['id']
            entry[PERMANENT_SUPPRESSION_KEY] = marker
            retired.append(entry['id'])
        if retired:
            reflection['supersedes'] = retired
            logger.info(
                f"[Reflection] {lanlan_name}: 新反思 {reflection['id']} 推翻了 "
                f"{len(retired)} 条旧反思，已退役: {retired}"
            )
        return retired

    @staticmethod
    def _store_as_restatement(
        lanlan_name: str, reflection: dict, restated: str, now_iso: str,
    ) -> None:
        reflection[PERMANENT_SUPPRESSION_KEY] = build_permanent_suppression(
            'restates a retired impression', now_iso, restates=restated,
        )
        logger.info(
            f"[Reflection] {lanlan_name}: 新反思 {reflection.get('id')} 复述了已压制的 "
            f"{restated}，直接以压制状态保存"
        )

    @staticmethod
    def _retired_restatement_pool(
        reflections: list[dict], persona: dict | None, subject,
    ) -> list[tuple[str, dict]]:
        """The subject's retired reflections and persona entries whose
        retirement says the wording itself is wrong
        (``retirement_blocks_restatement``): a line retired as stale or
        contradicted may be true again."""
        from memory.scopes import entry_matches_subject

        pool: list[tuple[str, dict]] = [
            (f"reflection.{r.get('id')}", r)
            for r in reflections
            if retirement_blocks_restatement(r) and entry_matches_subject(r, subject)
        ]
        for section_key, section in (persona or {}).items():
            if not isinstance(section, dict):
                continue
            pool.extend(
                (f"persona.{section_key}.{e.get('id')}", e)
                for e in section.get('facts') or []
                if retirement_blocks_restatement(e) and entry_matches_subject(e, subject)
            )
        return pool

    async def _afind_retired_restatement(
        self, lanlan_name: str, text: str, *, subject=None,
    ) -> tuple[str | None, set[str]]:
        """Key of a permanently suppressed impression ``text`` restates (or
        None), and the keys of every candidate checked.

        Candidates come from ``_retired_restatement_pool``; the save rechecks
        only the ones retired after this check. A match is an identical text,
        or a cosine of at least ``REFLECTION_RETIRED_RESTATEMENT_MIN_COSINE``
        when vectors are usable.
        """
        try:
            reflections = await self._aload_reflections_full(lanlan_name)
            persona = await self._persona_manager.aget_persona(lanlan_name)
        except Exception as e:
            logger.warning(f"[Reflection] 已压制条目加载失败，跳过复述检查: {e}")
            return None, set()
        pool = self._retired_restatement_pool(reflections, persona, subject)
        return await self._amatch_restatement(text, pool), {key for key, _ in pool}

    async def _arecheck_retired_restatement(
        self, lanlan_name: str, text: str, reflections: list[dict],
        seen: set[str], *, subject=None,
    ) -> str | None:
        """Caller holds the reflection lock. Matches ``text`` against the
        candidates retired since ``_afind_retired_restatement`` looked
        (``seen``) -- usually none, so the save rarely embeds under the lock.
        """
        try:
            persona = await self._persona_manager.aget_persona(lanlan_name)
        except Exception as e:
            logger.warning(f"[Reflection] 复述复查读取人格失败: {e}")
            return None
        fresh = [
            (key, entry)
            for key, entry in self._retired_restatement_pool(reflections, persona, subject)
            if key not in seen
        ]
        return await self._amatch_restatement(text, fresh)

    @staticmethod
    async def _amatch_restatement(text: str, pool: list[tuple[str, dict]]) -> str | None:
        from config import REFLECTION_RETIRED_RESTATEMENT_MIN_COSINE

        if not pool:
            return None
        wanted = text.strip()
        for key, entry in pool:
            if str(entry.get('text') or '').strip() == wanted:
                return key
        scores = await ascore_against_queries([{'text': text}], [e for _, e in pool])
        if scores is None:
            return None
        best_key, best_score = None, REFLECTION_RETIRED_RESTATEMENT_MIN_COSINE
        for (key, _entry), score in zip(pool, scores):
            if score is not None and score >= best_score:
                best_key, best_score = key, score
        return best_key

    @staticmethod
    def _synthesis_supersedes(result: dict, candidates: dict[str, dict]) -> list[dict]:
        """The shown reflections a new memory says it overturns.

        ``supersedes`` lists candidate ids copied from the existing-impressions
        block. Only reflections of this batch's candidate set shown whole
        count (the model cannot carry over what it did not see of a cut
        line); persona lines, unknown ids and malformed values are ignored,
        so a bad answer retires nothing. Each target keeps the text the model saw, which the
        save rechecks.
        """
        raw = result.get('supersedes')
        if not candidates or raw is None:
            return []
        if isinstance(raw, str):
            raw = [raw]
        if not isinstance(raw, list):
            return []
        targets: list[dict] = []
        seen: set[str] = set()
        for value in raw:
            if not isinstance(value, str):
                continue
            key = value.strip().strip('[]').strip()
            target = candidates.get(key)
            if (
                target is None
                or target.get('kind') != 'reflection'
                or not target.get('shown_whole', True)
                or target['id'] in seen
            ):
                continue
            seen.add(target['id'])
            targets.append(target)
        return targets

    @staticmethod
    def _synthesis_skip_key(result: dict, candidates: dict[str, dict]) -> str | None:
        """Return the candidate id a skip answer points at, or None.

        Only an id from this batch's candidate set counts; anything else is a
        failed skip and synthesis carries on as an ordinary new reflection.
        """
        if not candidates or result.get('skip') is not True:
            return None
        covered_by = result.get('covered_by')
        if not isinstance(covered_by, str):
            return None
        key = covered_by.strip().strip('[]').strip()
        return key if key in candidates else None

    async def _arecord_covered_facts_locked(
        self, lanlan_name: str, target: dict, fact_ids: list[str], *, subject=None,
        facts: list[dict] | tuple = (),
        reobserved: list[str] | None = None,
    ) -> bool:
        """Attach a skipped fact batch to the impression that covers it.

        Caller MUST hold ``self._get_alock(lanlan_name)``. A persona target
        also takes the persona lock (reflection -> persona, the order the
        promotion path already uses). Audit only: evidence is untouched.
        Returns False when the target is no longer an eligible impression,
        including when refinement or a correction rewrote its text while the
        LLM was judging the old wording.

        ``facts`` (the dicts behind ``fact_ids``) join a reflection target's
        ``fact_source_counts`` when not counted yet: the user restating an
        impression that rested only on the AI's words is the user's backing
        for it (``memory.evidence.awaits_user_signal``). Reinforcement stays
        untouched, as for any restatement -- except for a scoped reflection:
        new facts not in the character's own words add their record days to
        its ``observed_days`` (the promotion gate) and its id to
        ``reobserved``, and the caller then reinforces it
        (``_areinforce_reobserved``), so a line seen again keeps its place in
        the per-subject render budget. A group gives no feedback; being seen
        again is the only evidence it has.
        """
        if target['kind'] == 'persona':
            return await self._persona_manager.arecord_covered_facts(
                lanlan_name, target['section'], target['id'], fact_ids,
                expected_text=target['text'], subject=subject,
            )
        from memory.scopes import entry_matches_subject
        reflections = await self._aload_reflections_full(lanlan_name)
        entry = self._find_reflection_in_list(reflections, target['id'])
        try:
            persona = await self._persona_manager.aget_persona(lanlan_name)
        except Exception as e:
            logger.warning(f"[Reflection] covered_by 复查读取人格失败，按正常新增处理: {e}")
            return False
        if (
            entry is None
            or entry.get('status') not in _IMPRESSION_REFLECTION_STATUSES
            or entry.get('text') != target['text']
            # Retired by introspection while the LLM was judging (itself, or
            # the persona line it repeats): the batch is not covered by a
            # line the model no longer sees.
            or is_permanently_suppressed(entry)
            or self._persona_manager.retired_persona_hides(persona or {})(entry)
            or not entry_matches_subject(entry, subject)
        ):
            return False
        from memory.evidence import counted_fact_ids, merge_fact_source_counts
        # Facts this line already took in (counted, or covered by an earlier
        # skip of the same batch): a rerun after a crash is no new sighting.
        seen_before = counted_fact_ids(entry) | {
            fid for fid in entry.get('covered_fact_ids') or ()
            if isinstance(fid, str)
        }
        changed = merge_covered_fact_ids(entry, fact_ids)
        if subject is not None:
            new_days = others_fact_days([
                f for f in facts
                if isinstance(f, dict) and f.get('id')
                and f['id'] not in seen_before
            ])
            if new_days:
                days = merge_observed_days(observed_days(entry), new_days)
                if days != entry.get('observed_days'):
                    entry['observed_days'] = days
                    changed = True
                if reobserved is not None:
                    reobserved.append(entry['id'])
        if isinstance(entry.get('fact_source_counts'), dict):
            already = counted_fact_ids(entry)
            new_facts = [
                f for f in facts
                if isinstance(f, dict) and f.get('id') and f['id'] not in already
            ]
            counts = merge_fact_source_counts([entry], new_facts) if new_facts else None
            if counts is not None:
                entry['fact_source_counts'] = counts
                entry['counted_fact_ids'] = sorted(
                    already | {f['id'] for f in new_facts}
                )
                changed = True
        if changed:
            # Full-view write (promoted rows included) under the reflection
            # lock, same as the state-change path; asave_reflections only
            # takes the active list.
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{lanlan_name}/reflections.json",
            )
            await atomic_write_json_async(
                self._reflections_path(lanlan_name), reflections,
                indent=2, ensure_ascii=False,
            )
        return True

    async def _areinforce_reobserved(self, lanlan_name: str, reflection_id: str) -> None:
        """Reinforce a scoped reflection others' words restated again.

        Through the evidence signal path (event logged, decay clock restarts,
        capped like every reinforcement); best-effort like every signal.
        """
        from config import SCOPED_REOBSERVED_REINFORCEMENT
        from memory.event_log import EVIDENCE_SOURCE_SCOPED_REOBSERVED
        try:
            await self.aapply_signal(
                lanlan_name, reflection_id,
                {'reinforcement': SCOPED_REOBSERVED_REINFORCEMENT},
                EVIDENCE_SOURCE_SCOPED_REOBSERVED,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"[Reflection] {lanlan_name}/{reflection_id}: 重新看到后加分失败: {e}"
            )

    def _subject_forget_overlapped(
        self, lanlan_name: str, memory_subject, forget_epoch,
    ) -> bool:
        """True when a scoped forget began or finished since synthesis started."""
        return memory_subject is not None and (
            self._subject_forget_is_active(lanlan_name, memory_subject)
            or self._subject_forget_epoch(lanlan_name, memory_subject) != forget_epoch
        )

    async def reflect(self, lanlan_name: str, *, subject=None) -> dict | None:
        """Alias for synthesize_reflections. Returns first reflection or None."""
        results = await self.synthesize_reflections(lanlan_name, subject=subject)
        return results[0] if results else None
