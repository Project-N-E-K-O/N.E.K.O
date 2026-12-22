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





import hashlib
from contextlib import nullcontext
from datetime import datetime, timedelta
from pathlib import Path

from memory import cold_store
from memory.synthesis_identity import synthesis_batch_digest, synthesis_origin



from memory.evidence import (
    awaits_user_signal,
    count_fact_sources,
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
    incomplete_synthesis_topics,
    mobile_batch_id,
    mobile_batch_sources,
    synthesis_scoring_inputs,
    synthesis_sources,
    recovered_synthesis_evidence,
    synthesis_seed,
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
    REFLECTION_TERMINAL_STATUSES,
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
    once.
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


def _from_batch(reflection, batch_id: str, mobile_id: str, sources: list) -> bool:
    """A stored full-batch receipt survives a crash between saving and marking facts."""
    if not isinstance(reflection, dict) or reflection.get('voided_at') or is_permanently_suppressed(reflection):
        return False
    meta = reflection.get('_sync_metadata')
    marker = meta.get('synthesisBatchId') if isinstance(meta, dict) else None
    if marker == 'invalidated':
        return False
    native_batch = reflection.get('id') == batch_id or reflection.get('synthesis_batch_id') == batch_id
    if native_batch and '_synthesis_sources' in reflection:
        return reflection['_synthesis_sources'] == sources
    # A partial receipt covers only its verified citations, even when the primary ID matches the whole batch.
    if isinstance(marker, str) and marker.startswith('partial:'):
        return False
    if not isinstance(marker, str) or not marker.startswith('local-reflection-'):
        return native_batch
    # Later votes can extend the citations, but only the original stamped facts can be absorbed.
    batch_ids = {source[1] for source in sources}
    cited = set(reflection.get('source_fact_ids') or [])
    return (marker == mobile_id
            and meta.get('evidenceReview') == 'supported'
            and reflection.get('_mobile_batch_sources') == sources
            and bool(cited & batch_ids)
            and (cited - batch_ids).issubset(meta.get('signalFactIds', [])))


def _saved_receipts(rows, pending_sources):
    pending_ids = {fid for _, fid in pending_sources}
    for row in rows:
        if row.get('status') in REFLECTION_TERMINAL_STATUSES and row.get('status') != 'promoted':
            continue
        meta = row.get('_sync_metadata') or {}
        marker = meta.get('synthesisBatchId') if isinstance(meta, dict) else None
        if '_synthesis_sources' not in row and isinstance(marker, str) and marker.startswith('partial:v2:'):
            ids = row.get('source_fact_ids') or []
            if meta.get('evidenceReview') == 'supported' and not row.get('voided_at') and not is_permanently_suppressed(row):
                if 0 < len(ids) <= 20 and pending_ids.intersection(ids):
                    yield row, ids, marker, None
                # A partial digest may predate the votes that extended this impression's citations.
                signals = set(meta.get('signalFactIds', []))
                original = [fid for fid in ids if fid not in signals]
                if 0 < len(original) <= 20 and len(original) < len(ids) and pending_ids.intersection(original):
                    yield row, original, marker, None
            continue
        proof = row.get('_synthesis_sources') or row.get('_mobile_batch_sources')
        if proof:
            ids = [source[1] for source in proof]
            if not any((owner, fid) in pending_sources for owner, fid, _ in proof):
                continue
            if _from_batch(row, _reflection_id_from_facts(sorted(ids)), mobile_batch_id(ids), proof):
                yield row, ids, None, proof


class SynthesisMixin:
    @staticmethod
    def _synthesis_locale_text(facts: list[dict]) -> str:
        """Return raw fact text without importance labels or block delimiters."""
        return "\n".join(
            str(fact.get('text', ''))
            for fact in facts
            if fact.get('text')
        )

    async def synthesize_scoped_reflections(
        self,
        character_name: str,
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

        facts = await self._fact_store.aload_facts(character_name)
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

        ready = [bucket for bucket in grouped.values() if _fresh_fact_count(bucket['facts']) >= MIN_FACTS_FOR_REFLECTION]
        small = {key: {(f.get('entity') or '', f['id']) for f in bucket['facts']} for key, bucket in grouped.items()
                 if _fresh_fact_count(bucket['facts']) < MIN_FACTS_FOR_REFLECTION}
        if small:
            for row in await self.aload_reflections(character_name, include_archived=True):
                owner = subject_from_entry(row) if isinstance(row, dict) else None
                if owner and (key := (owner.key, owner.scope)) in small:
                    if next(_saved_receipts([row], small[key]), None):
                        ready.append(grouped[key])
                        del small[key]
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
        last_served = cursors.get(character_name)
        start = 0
        if last_served is not None:
            for i, bucket in enumerate(ready):
                if (bucket['subject'].key, bucket['subject'].scope) > last_served:
                    start = i
                    break
        created: list[dict] = []
        for offset in range(min(max_subjects, len(ready))):
            bucket = ready[(start + offset) % len(ready)]
            cursors[character_name] = (
                bucket['subject'].key, bucket['subject'].scope,
            )
            selected_locale = None
            if subject_locale_resolver is not None:
                try:
                    selected_locale = await subject_locale_resolver(
                        character_name,
                        bucket['subject'],
                    )
                except Exception as locale_error:  # noqa: BLE001
                    logger.warning(
                        f"[ReflectionSynth] {character_name}/"
                        f"{bucket['subject'].key}: scoped prompt locale "
                        f"解析失败，使用角色 locale: {locale_error}"
                    )
            from config.prompts._gender import prompt_character
            from utils.language_utils import language_context
            with language_context(selected_locale), prompt_character(character_name):
                created.extend(await self.synthesize_reflections(
                    character_name, subject=bucket['subject'],
                ))
        return created

    async def synthesize_reflections(
        self, character_name: str, *, subject=None,
    ) -> list[dict]:
        """Synthesize pending reflections from accumulated unabsorbed facts.

        Called during proactive chat. Returns newly created reflections.

        The model runs outside the write locks. Before committing its answer,
        acquire the fact and reflection locks in the same order as sync. Check
        that every source still has its original wording and awaits synthesis.
        A saved receipt can finish a batch after an interruption. Its sources
        are checked again under the fact lock, even when newer facts arrived.
        """
        from memory import organizer
        if not organizer.allowed(character_name, subject):
            # Every caller reaches synthesis through here, so one check covers the
            # background loop and the reflect endpoint alike.
            return []
        from config.prompts.prompts_memory import get_reflection_prompt

        from memory.scopes import coerce_subject, entry_matches_subject
        memory_subject = coerce_subject(subject)
        forget_epoch = (
            self._subject_forget_epoch(character_name, memory_subject)
            if memory_subject is not None else None
        )
        if memory_subject is None:
            unabsorbed = await self._fact_store.aget_unabsorbed_facts(character_name)
        else:
            unabsorbed = await self._fact_store.aget_unabsorbed_facts(
                character_name, subject=memory_subject,
            )
        if not unabsorbed:
            return []
        # Promotion keeps its verified receipt. Cold archive stubs have no portable source proof.
        stored = await self.aload_reflections(character_name, include_archived=True)
        existing_reflections = [row for row in stored if row.get('status') not in REFLECTION_TERMINAL_STATUSES]
        pending_sources = {(f.get('entity') or '', f['id']) for f in unabsorbed}

        def scoped_receipts(rows):
            return [row for row in rows if entry_matches_subject(row, memory_subject)]

        async def recover_saved_locked(rows):
            scoped = scoped_receipts(rows)
            incomplete = incomplete_synthesis_topics(scoped)
            for row, ids, marker, proof in _saved_receipts(scoped, pending_sources):
                if marker:
                    if await self._fact_store.amark_partial_synthesis_locked(character_name, ids, marker, memory_subject):
                        return True
                    continue
                coverage = row.get('_synthesis_coverage')
                async with self._persona_manager._get_alock(character_name) if coverage else nullcontext():
                    # Older native receipts do not distinguish covered topics from generated ones.
                    # With missing or revoked coverage only this surviving line's citations are proven.
                    missing_coverage = '_synthesis_sources' in row and (coverage is None or
                        (coverage and not await self._acoverage_valid_locked(character_name, coverage, memory_subject)))
                    used = row.get('_synthesis_used_ids')
                    batch_id = _reflection_id_from_facts(ids)
                    if (row.get('entity'), row['id']) in incomplete or missing_coverage:
                        used = None
                        cited = set(row.get('source_fact_ids') or [])
                        proof = [source for source in proof if source[1] in cited]
                    if not any((owner, fid) in pending_sources for owner, fid, _ in proof):
                        continue
                    if not await self._fact_store.acheck_synthesis_sources_locked(character_name, proof, memory_subject):
                        continue
                    owners = {fid: owner for owner, fid, _ in proof}
                    facts = {f['id']: f for f in await self._fact_store.aload_facts(character_name)
                             if isinstance(f, dict) and f.get('id') and owners.get(f['id']) == (f.get('entity') or '')
                             and entry_matches_subject(f, memory_subject)}
                    # A leftover already carried by this batch must not block newer batches.
                    if not any(
                        (fact := facts.get(fid)) and not fact.get('absorbed')
                        and (used is None or fid in used or not fact.get(SYNTHESIS_CARRIED_KEY))
                        for _, fid, _ in proof
                    ):
                        continue
                    changed = False
                    for sibling in scoped:
                        if (synthesis_sources(sibling) != synthesis_sources(row)
                                or sibling.get('voided_at') or is_permanently_suppressed(sibling)
                                or sibling.get('status') not in ('pending', 'confirmed', 'promoted')):
                            continue
                        patch = recovered_synthesis_evidence(sibling, facts)
                        if patch:
                            sibling.update(patch)
                            changed = True
                    if changed and not await self.asave_reflections(character_name, rows):
                        # Stop this attempt before consuming facts. The next pass retries the saved receipt.
                        return True
                    if await self._fact_store.acheck_synthesis_sources_locked(
                            character_name, proof, memory_subject, mark=True, used=used, batch_id=batch_id):
                        return True
            return False

        # The first read is advisory. Hold both stores in sync order for the live receipt and fact check.
        if any(_saved_receipts(scoped_receipts(stored), pending_sources)):
            async with self._fact_store._get_persist_alock(character_name), self._get_alock(character_name):
                if await recover_saved_locked(await self.aload_reflections(character_name, include_archived=True)):
                    return []
        distinct = {}
        for fact in unabsorbed:
            previous = distinct.get(fact['id'])
            if previous is None or previous.get(SYNTHESIS_CARRIED_KEY) and not fact.get(SYNTHESIS_CARRIED_KEY):
                distinct[fact['id']] = fact
        unabsorbed = list(distinct.values())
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
            def priority(fact):
                return bool(fact.get(SYNTHESIS_CARRIED_KEY)), -safe_importance(fact), str(fact.get('created_at') or '')

            ranked = sorted(unabsorbed, key=priority)
            limit = REFLECTION_SYNTHESIS_FACTS_MAX
            unabsorbed = ranked[:limit]
            if priority(ranked[limit]) == priority(ranked[limit - 1]):
                # Desktop batches saved before source proofs used insertion order for ties.
                legacy_id = _reflection_id_from_facts([f['id'] for f in unabsorbed])
                if not any(isinstance(r, dict) and legacy_id in (r.get('id'), r.get('synthesis_batch_id'))
                           for r in scoped_receipts(existing_reflections)):
                    unabsorbed = sorted(ranked, key=lambda f: (*priority(f), f['id']))[:limit]
        # Sort once, aligning disk fields with _reflection_id_from_facts' sorted input,
        # eliminating sorted-hash/unsorted-storage asymmetry.
        source_fact_ids = sorted(f['id'] for f in unabsorbed)
        rid = _reflection_id_from_facts(source_fact_ids)
        mobile_id = mobile_batch_id(source_fact_ids)
        sources = mobile_batch_sources((f.get('entity') or '', f['id'], f['text'])
                                      for f in unabsorbed if isinstance(f.get('text'), str))

        # Idempotent short circuit: reflection already persisted for these facts;
        # skip LLM, complete mark_absorbed only, restart recovery for fatal point 3.
        # Unlocked advisory checks avoid unnecessary inference; final
        # locked dedup repeats against concurrent writes during LLM calls.
        def saved_batch_rows(reflections):
            reflections = scoped_receipts(reflections)
            incomplete = incomplete_synthesis_topics(reflections)
            return [r for r in reflections if '_synthesis_sources' not in r and '_mobile_batch_sources' not in r
                    and (r.get('entity'), r['id']) not in incomplete and _from_batch(r, rid, mobile_id, sources)]

        scoring_inputs = synthesis_scoring_inputs(unabsorbed)

        async def batch_still_pending():
            return len(sources) == len(source_fact_ids) and await self._fact_store.acheck_synthesis_sources_locked(
                character_name, sources, memory_subject, require_unabsorbed=True, scoring_inputs=scoring_inputs)

        async def finish_unchanged_batch():
            async with self._fact_store._get_persist_alock(character_name), self._get_alock(character_name):
                saved = saved_batch_rows(await self.aload_reflections(character_name))
                if not saved:
                    return False
                used = {fid for row in saved for fid in (row.get('source_fact_ids') or source_fact_ids)}
                used.update(f['id'] for f in unabsorbed if f.get(SYNTHESIS_CARRIED_KEY) not in (None, rid))
                return await self._fact_store.acheck_synthesis_sources_locked(
                    character_name, sources, memory_subject, mark=True, used=used, batch_id=rid)

        if saved_batch_rows(existing_reflections):
            if not await finish_unchanged_batch():
                return []
            logger.info(
                f"[Reflection] {character_name}: 检测到同批 facts 已合成过 reflection "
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
        synth_entry = (await self._aload_synth_backoff(character_name)).get(backoff_key, {})
        synth_attempts = synth_entry.get("n", 0)
        if synth_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS and not cooldown_elapsed(
            synth_entry.get("at"), MEMORY_DEAD_LETTER_SELF_HEAL_SECONDS,
        ):
            logger.debug(
                f"[Reflection] {character_name}: backoff_key {backoff_key} 合成连续失败 "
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
            '{LANLAN_NAME}', character_name,
        )
        facts_text = "\n".join(
            fence_safe(_synthesis_fact_line(f, ai_mark, number))
            for number, f in enumerate(unabsorbed, 1)
        )
        related_block = await self._build_related_context_block(
            character_name,
            unabsorbed,
            subject=memory_subject,
            prompt_lang=prompt_lang,
        )
        impressions_block, impression_candidates = (
            await self._build_existing_impressions_block(
                character_name,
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
                'LANLAN_NAME': character_name,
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
                call_label=f"{character_name} memory_reflection",
            )
            raw = resp.content.strip()
            if raw.startswith("```"):
                raw = raw.replace("```json", "").replace("```", "").strip()
            result = robust_json_loads(raw)
            items = _synthesis_items(result, REFLECTION_SYNTHESIS_MAX_PER_BATCH)
            if not items:
                logger.warning(f"[Reflection] LLM 返回里没有记忆对象: {type(result)}")
                await self._abump_synth_backoff(character_name, backoff_key, "non-dict response")
                return []
            drafts = [
                draft for draft in (
                    self._parse_synthesis_draft(
                        character_name, item, unabsorbed, impression_candidates,
                        memory_subject,
                    )
                    for item in items
                )
                if draft is not None
            ]
        except Exception as e:
            logger.warning(f"[Reflection] 合成失败: {e}")
            await self._abump_synth_backoff(character_name, backoff_key, f"LLM/parse exception: {e}")
            return []

        # A memory that restates an existing impression: point that impression
        # at the facts it rests on, but create nothing and add no evidence
        # (re-scoring restated lines is what let hollow relationship sentences
        # crowd the render budget). Recorded in its own lock section before the
        # new lines, which reload the view.
        coverage = []
        reobserved: list[str] = []
        skips = [draft for draft in drafts if draft['skip_key'] is not None]
        if skips:
            async with self._fact_store._get_persist_alock(character_name), self._get_alock(character_name):
                if not await batch_still_pending():
                    return []
                if self._subject_forget_overlapped(
                    character_name, memory_subject, forget_epoch,
                ):
                    logger.info(
                        f"[Reflection] {character_name}: subject forget overlapped "
                        f"synthesis for {memory_subject.key}/"
                        f"{memory_subject.scope}; dropping late skip"
                    )
                    return []
                current = await self.aload_reflections(character_name)
                if await recover_saved_locked(current):
                    return []
                received = saved_batch_rows(current)
                if not received:
                    for draft in skips:
                        draft['covered'] = await self._arecord_covered_facts_locked(
                            character_name, impression_candidates[draft['skip_key']],
                            sorted(f['id'] for f in draft['supporting']),
                            subject=memory_subject,
                            facts=draft['supporting'],
                            reobserved=reobserved,
                        )
                        if draft['covered']:
                            target = impression_candidates[draft['skip_key']].copy()
                            # A surviving topic needs the target's identity, not a second copy of its retired wording.
                            target['text_hash'] = hashlib.sha256(target.pop('text').encode()).hexdigest()
                            coverage.append((target, [f['id'] for f in draft['supporting']]))
            if received:
                return []
        for reflection_id in dict.fromkeys(reobserved):
            await self._areinforce_reobserved(character_name, reflection_id)
        new_drafts: list[dict] = []
        seen_texts: set[str] = set()
        for draft in drafts:
            if draft.get('covered'):
                logger.info(
                    f"[Reflection] {character_name}: {len(draft['supporting'])} 条事实已被 "
                    f"{draft['skip_key']} 覆盖，不新增反思"
                )
                continue
            if draft['skip_key'] is not None:
                logger.info(
                    f"[Reflection] {character_name}: skip 目标 {draft['skip_key']} "
                    f"已不再有效，按正常新增处理"
                )
            # Two objects with the same line are one memory.
            if draft['text'] and draft['text'] not in seen_texts:
                seen_texts.add(draft['text'])
                new_drafts.append(draft)

        landed = _landed_fact_ids(drafts)
        used_ids = landed | {f['id'] for f in unabsorbed if f.get(SYNTHESIS_CARRIED_KEY) not in (None, rid)}

        async def commit_batch_locked(updated_reflections=None):
            # The fact and reflection locks are held by the caller. Persona edits also
            # affect whether an impression remains visible, so retain its lock through the write.
            manager = self._persona_manager
            async with manager._get_alock(character_name) if coverage else nullcontext():
                if not await batch_still_pending():
                    return False
                if coverage and not await self._acoverage_valid_locked(character_name, coverage, memory_subject, updated_reflections):
                    return False
                if updated_reflections is not None and not await self.asave_reflections(character_name, updated_reflections):
                    return False
                return await self._fact_store.acheck_synthesis_sources_locked(
                    character_name, sources, memory_subject, mark=True, scoring_inputs=scoring_inputs,
                    used=used_ids, batch_id=rid)

        if not new_drafts:
            if coverage:
                await self._aclear_synth_backoff(character_name, backoff_key)
                async with self._fact_store._get_persist_alock(character_name), self._get_alock(character_name):
                    if not self._subject_forget_overlapped(character_name, memory_subject, forget_epoch):
                        await commit_batch_locked()
                return []
            await self._abump_synth_backoff(character_name, backoff_key, "empty reflection text")
            return []

        now = datetime.now()
        now_iso = now.isoformat()
        built = []
        batch_digest = synthesis_batch_digest(unabsorbed) if memory_subject is None else None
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
            if batch_digest and not reflection.get('source_sync_id'):
                reflection['source_sync_id'] = synthesis_origin(batch_digest, index, reflection['entity'],
                                                              reflection['text'], reflection['source_fact_ids'])
            reflection['_synthesis_sources'] = sources
            reflection['_synthesis_coverage'] = coverage
            if len(landed) < len(source_fact_ids):
                reflection['_synthesis_used_ids'] = sorted(used_ids)
            # A restatement of a line introspection retired is stored already
            # retired: it would otherwise sit in the prompt until next week's run.
            # Checked before the lock -- it may embed the new text; the save
            # rechecks only entries retired since.
            restated, restatement_seen = await self._afind_retired_restatement(
                character_name, draft['text'], subject=memory_subject,
            )
            if restated is not None:
                self._store_as_restatement(character_name, reflection, restated, now_iso)
            built.append((
                reflection, draft['text'], restated, restatement_seen,
                draft.get('supersedes') or [],
            ))

        # ── Lock only reload + deduplicated append + save ──
        created: list[dict] = []
        async with self._fact_store._get_persist_alock(character_name), self._get_alock(character_name):
            # The model may have read older words, or the peer may already have finished the facts.
            if not await batch_still_pending():
                return []
            if self._subject_forget_overlapped(
                character_name, memory_subject, forget_epoch,
            ):
                # The source facts were erased while the LLM was in flight.
                # A late result must not recreate an immediately recallable
                # scoped reflection after the forget response.
                logger.info(
                    f"[Reflection] {character_name}: subject forget overlapped "
                    f"synthesis for {memory_subject.key}/"
                    f"{memory_subject.scope}; dropping late result"
                )
                return []
            # Reload against concurrent synthesis during inference, deduplicating IDs/appending current lists.
            reflections = await self.aload_reflections(character_name)
            if await recover_saved_locked(reflections):
                return []
            if saved_batch_rows(reflections):
                logger.info(
                    f"[Reflection] {character_name}: 批次 {rid} 已被并发 synth 写入，跳过重复 append"
                )
            else:
                # Terminal and cold records still own their IDs, although the active list omits them.
                occupied = {row['id'] for row in await self._aload_reflections_full(character_name) if isinstance(row.get('id'), str)}
                try:
                    cold = await cold_store.astatus(str(Path(self._reflections_path(character_name)).parent), kind='reflection')
                except cold_store.ColdStoreUnreadable:
                    cold = None
                    logger.warning('[Reflection] Cold reflection index unreadable during synthesis; allocating fresh IDs')
                else:
                    occupied.update(row['id'] for row in cold if isinstance(row.get('id'), str))
                retired_ids = set()
                for reflection, text, restated, restatement_seen, supersedes in built:
                    # A revoked or imported primary still owns its ID even without a local source proof.
                    if cold is None:
                        from uuid import uuid4
                        reflection['id'] = 'ref_fallback_' + uuid4().hex
                    while reflection['id'] in occupied:
                        reflection['id'] = _reflection_id_from_facts([reflection['id'], *(row[2] for row in sources)])
                    occupied.add(reflection['id'])
                    if restated is None:
                        # Introspection may have retired a matching line after the
                        # unlocked check; reflections are retired under this lock.
                        restated = await self._arecheck_retired_restatement(
                            character_name, text, reflections, restatement_seen,
                            subject=memory_subject,
                        )
                        if restated is not None:
                            self._store_as_restatement(
                                character_name, reflection, restated, now_iso,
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
                        retired_ids.update(self._retire_superseded_locked(
                            character_name, reflection, supersedes, reflections,
                            now_iso, subject=memory_subject,
                        ))
                if retired_ids and coverage:
                    invalid = {fid for target, cited in coverage if target['kind'] == 'reflection'
                               and target['id'] in retired_ids for fid in cited}
                    coverage[:] = [(target, cited) for target, cited in coverage
                                   if target['kind'] != 'reflection' or target['id'] not in retired_ids]
                    supported = {fid for row in created for fid in row['source_fact_ids']}
                    supported.update(fid for _, cited in coverage for fid in cited)
                    used_ids.difference_update(invalid - supported)
                    for row in created:
                        row['_synthesis_used_ids'] = sorted(used_ids)
                if len(created) > 1:
                    siblings = [[r['entity'], r['id']] for r in created]
                    for r in created:
                        r['_synthesis_siblings'] = siblings
                if not await commit_batch_locked(reflections):
                    return []

        # Reflection persisted by us or another writer: clear the full-set synthesis
        # backoff outside locks; _aclear_synth_backoff acquires its own, avoiding
        # reentrant deadlock.
        await self._aclear_synth_backoff(character_name, backoff_key)

        # A receipt arriving during inference is evidence for the original wording only.
        if not created:
            return []

        for reflection in created:
            # Never logger-log reflection text (privacy); local print fallback only. Scoped
            # group/member text never even enters stdout, often collected as application
            # logs and thus exporting scoped private data.
            logger.info(
                f"[Reflection] {character_name}: 合成了新反思 {reflection['id']} "
                f"(len={len(reflection['text'])} chars)"
            )
            if memory_subject is None:
                print(f"[Reflection] {character_name}: 新反思 {reflection['id']}: {reflection['text'][:50]}...")
        return created

    def _parse_synthesis_draft(
        self, character_name: str, item: dict, unabsorbed: list[dict],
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
                f"[Reflection] {character_name}: skip 指向的 id 不在候选集合里，"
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
        now_iso = now.isoformat()
        supporting = draft['supporting']
        # Importance-based reinforcement seeds give key-event reflections positive
        # starting scores without many user confirmations before CONFIRMED thresholds.
        # Bypass aapply_signal: synthesis has no event log. Initialize dictionaries
        # directly; synthesis is not event-sourced and initial values are ground truth.
        # Only the user's facts among those the reflection rests on earn a head
        # start: the AI's own statements are no evidence, and an unrelated
        # user fact elsewhere in the batch is no evidence for this line.
        initial_rein = synthesis_seed(supporting, scoped=memory_subject is not None)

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
            '_synthesis_seed': {'ids': supporting_ids, 'points': initial_rein},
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
        return reflection

    async def _build_related_context_block(
        self,
        character_name: str,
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
            all_facts = await self._fact_store.aload_facts_full(character_name)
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
            '{LANLAN_NAME}', character_name,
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
        character_name: str,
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
            reflections = await self._aload_reflections_full(character_name)
            persona = await self._persona_manager.aget_persona(character_name)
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
        character_name: str, reflection: dict, targets: list[dict],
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
                f"[Reflection] {character_name}: 新反思 {reflection['id']} 推翻了 "
                f"{len(retired)} 条旧反思，已退役: {retired}"
            )
        return retired

    @staticmethod
    def _store_as_restatement(
        character_name: str, reflection: dict, restated: str, now_iso: str,
    ) -> None:
        reflection[PERMANENT_SUPPRESSION_KEY] = build_permanent_suppression(
            'restates a retired impression', now_iso, restates=restated,
        )
        logger.info(
            f"[Reflection] {character_name}: 新反思 {reflection.get('id')} 复述了已压制的 "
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
        self, character_name: str, text: str, *, subject=None,
    ) -> tuple[str | None, set[str]]:
        """Key of a permanently suppressed impression ``text`` restates (or
        None), and the keys of every candidate checked.

        Candidates come from ``_retired_restatement_pool``; the save rechecks
        only the ones retired after this check. A match is an identical text,
        or a cosine of at least ``REFLECTION_RETIRED_RESTATEMENT_MIN_COSINE``
        when vectors are usable.
        """
        try:
            reflections = await self._aload_reflections_full(character_name)
            persona = await self._persona_manager.aget_persona(character_name)
        except Exception as e:
            logger.warning(f"[Reflection] 已压制条目加载失败，跳过复述检查: {e}")
            return None, set()
        pool = self._retired_restatement_pool(reflections, persona, subject)
        return await self._amatch_restatement(text, pool), {key for key, _ in pool}

    async def _arecheck_retired_restatement(
        self, character_name: str, text: str, reflections: list[dict],
        seen: set[str], *, subject=None,
    ) -> str | None:
        """Caller holds the reflection lock. Matches ``text`` against the
        candidates retired since ``_afind_retired_restatement`` looked
        (``seen``) -- usually none, so the save rarely embeds under the lock.
        """
        try:
            persona = await self._persona_manager.aget_persona(character_name)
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

    async def _acoverage_valid_locked(self, character_name, coverage, memory_subject, live=None):
        from memory.scopes import entry_matches_subject
        persona = await self._persona_manager._aensure_persona_locked(character_name)
        hidden = self._persona_manager.retired_persona_hides(persona)
        if live is None:
            live = await self.aload_reflections(character_name)
        for target, cited in coverage:
            if target['kind'] == 'persona':
                section = persona.get(target['section']) or {}
                entry = self._persona_manager._find_entry_in_section(section.get('facts') or [], target['id'])
                if not entry or entry.get('protected'):
                    return False
            else:
                entry = self._find_reflection_in_list(live, target['id'])
                if not entry or entry.get('status') not in _IMPRESSION_REFLECTION_STATUSES or hidden(entry):
                    return False
            if (hashlib.sha256((entry.get('text') or '').encode()).hexdigest() != target['text_hash']
                    or entry.get('voided_at') or is_permanently_suppressed(entry) or not entry_matches_subject(entry, memory_subject)
                    or not set(cited).issubset(entry.get('covered_fact_ids') or [])):
                return False
        return True

    async def _arecord_covered_facts_locked(
        self, character_name: str, target: dict, fact_ids: list[str], *, subject=None,
        facts: list[dict] | tuple = (),
        reobserved: list[str] | None = None,
    ) -> bool:
        """Attach a skipped fact batch to the impression that covers it.

        Caller MUST hold ``self._get_alock(character_name)``. A persona target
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
                character_name, target['section'], target['id'], fact_ids,
                expected_text=target['text'], subject=subject,
            )
        from memory.scopes import entry_matches_subject
        reflections = await self._aload_reflections_full(character_name)
        entry = self._find_reflection_in_list(reflections, target['id'])
        try:
            persona = await self._persona_manager.aget_persona(character_name)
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
                target=f"memory/{character_name}/reflections.json",
            )
            await atomic_write_json_async(
                self._reflections_path(character_name), reflections,
                indent=2, ensure_ascii=False,
            )
        return True

    async def _areinforce_reobserved(self, character_name: str, reflection_id: str) -> None:
        """Reinforce a scoped reflection others' words restated again.

        Through the evidence signal path (event logged, decay clock restarts,
        capped like every reinforcement); best-effort like every signal.
        """
        from config import SCOPED_REOBSERVED_REINFORCEMENT
        from memory.event_log import EVIDENCE_SOURCE_SCOPED_REOBSERVED
        try:
            await self.aapply_signal(
                character_name, reflection_id,
                {'reinforcement': SCOPED_REOBSERVED_REINFORCEMENT},
                EVIDENCE_SOURCE_SCOPED_REOBSERVED,
            )
        except Exception as e:  # noqa: BLE001
            logger.warning(
                f"[Reflection] {character_name}/{reflection_id}: 重新看到后加分失败: {e}"
            )

    def _subject_forget_overlapped(
        self, character_name: str, memory_subject, forget_epoch,
    ) -> bool:
        """True when a scoped forget began or finished since synthesis started."""
        return memory_subject is not None and (
            self._subject_forget_is_active(character_name, memory_subject)
            or self._subject_forget_epoch(character_name, memory_subject) != forget_epoch
        )

    async def reflect(self, character_name: str, *, subject=None) -> dict | None:
        """Alias for synthesize_reflections. Returns first reflection or None."""
        results = await self.synthesize_reflections(character_name, subject=subject)
        return results[0] if results else None
