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

"""
Reconciler apply-handlers for the three evidence event types
(memory-evidence-rfc §3.3.6).

Extracted from memory_server.py so unit tests can register the same
handler bodies the production reconciler runs — per CodeRabbit PR #929
review, duplicating handler logic inside a test fixture defeats the
idempotency assertion (if production drifts, the test stays green).

Handlers are pure sync functions matching `ApplyHandler` contract:
  (character_name: str, payload: dict) -> bool (True=view changed).
"""
from __future__ import annotations

import hashlib
import json
import os
from typing import Callable

from memory.event_log import (
    EVT_PERSONA_ENTRY_UPDATED,
    EVT_PERSONA_EVIDENCE_UPDATED,
    EVT_PERSONA_FACT_ADDED,
    EVT_PERSONA_SUPPRESSED,
    EVT_REFLECTION_EVIDENCE_UPDATED,
    EVT_REFLECTION_STATE_CHANGED,
    Reconciler,
)
from memory.evidence import remember_fact_vote
from utils.file_utils import atomic_write_json
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Memory")


_EVIDENCE_SNAPSHOT_KEYS = (
    'reinforcement', 'disputation',
    'rein_last_signal_at', 'disp_last_signal_at',
    'sub_zero_days',
    # Debounce fields written by archive sweep pair with sub_zero_days and must be
    # replayed together, or the view may increment again on the same day after replay.
    'sub_zero_last_increment_date',
    # user_fact combo counter (RFC section 3.1.8) must follow event-log replay
    # so the view's combo state remains consistent after reconstruction.
    'user_fact_reinforce_count',
)
# Reflection-side evidence events also carry promote throttle counters
# (RFC §3.9.2) — must replay so a crash between event-append and view-save
# preserves the backoff window / dead-letter logic.
_REFLECTION_EVIDENCE_SNAPSHOT_KEYS = _EVIDENCE_SNAPSHOT_KEYS + (
    'last_promote_attempt_at', 'promote_attempt_count',
    # Non-model cause of the latest failed attempt; becomes the dead-letter
    # reason when retries run out.
    'last_promote_failure',
    # Explicit user confirmations: lets a reflection resting only on the AI's
    # own words through the promotion gate (memory.evidence.awaits_user_signal),
    # so it must survive a crash between event append and view save.
    'user_confirm_count',
)
_PERSONA_ENTRY_SNAPSHOT_KEYS = _EVIDENCE_SNAPSHOT_KEYS + (
    'merged_from_ids',
    'event_when_raw', 'event_start_at', 'event_end_at',
)

# Where a text-rewrite event stands against the view (see _rewrite_state).
_REWRITE_NONE = 'none'                  # event carries no text hash
_REWRITE_APPLIED = 'applied'            # view holds the new text
_REWRITE_PENDING = 'pending'            # view holds the replaced text
_REWRITE_SUPERSEDED = 'superseded'      # view holds a later text
_REWRITE_UNVERIFIABLE = 'unverifiable'  # old event, hash mismatch, no text


def text_sha256(text) -> str:
    """Hash used by every text-rewrite event payload."""
    return hashlib.sha256((text or '').encode('utf-8')).hexdigest()


def _rewrite_state(
    current_text,
    payload: dict,
    expected_sha,
    *,
    text_key: str = 'rewrite_text',
    previous_key: str = 'previous_text_sha256',
) -> str:
    if not expected_sha:
        return _REWRITE_NONE
    current_sha = text_sha256(current_text)
    if current_sha == expected_sha:
        return _REWRITE_APPLIED
    new_text = payload.get(text_key)
    previous_sha = payload.get(previous_key)
    if not isinstance(new_text, str) or not previous_sha:
        return _REWRITE_UNVERIFIABLE
    if current_sha == previous_sha and text_sha256(new_text) == expected_sha:
        return _REWRITE_PENDING
    return _REWRITE_SUPERSEDED


def _persona_rewrite_landed(entry: dict, payload: dict) -> bool:
    """Whether the view shows this rewrite's save already landed.

    The text alone cannot tell: a later change can bring the replaced text
    back. What the same save wrote can: the entry's ``text_revision`` at or
    above the event's (a counter each event-driven rewrite bumps; never
    trimmed, unlike the version history, and unaffected by clock changes).
    Events without it fall back to the version-history row the save added
    (unique ``replaced_at``), or for a promotion merge its reflection id in
    ``merged_from_ids``.
    """
    revision = _as_revision(payload.get('text_revision'))
    if revision is not None:
        return (_as_revision(entry.get('text_revision')) or 0) >= revision
    reason = payload.get('history_reason')
    replaced_at = payload.get('replaced_at')
    if reason and replaced_at:
        return any(
            isinstance(row, dict)
            and row.get('replaced_at') == replaced_at
            and row.get('reason') == reason
            for row in entry.get('version_history') or []
        )
    merged = payload.get('merged_from_ids')
    if isinstance(merged, list) and merged:
        return set(merged) <= set(entry.get('merged_from_ids') or [])
    return False


def _as_revision(value) -> int | None:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        return None
    return value


def _status_change_landed(row: dict, payload: dict, to_status: str) -> bool:
    """Whether the save of a status change (and its rewrite) already landed."""
    ts = payload.get('ts')
    if ts:
        return row.get(f'{to_status}_at') == ts
    return row.get('status') == to_status


def _log_skipped_rewrite(name: str, event: str, entry_id, state: str) -> None:
    if state == _REWRITE_UNVERIFIABLE:
        logger.warning(
            f"[Reconciler] {name}/{event}: {entry_id} 文本哈希与视图不符且事件不带文本，"
            f"跳过该事件"
        )
    else:
        logger.info(
            f"[Reconciler] {name}/{event}: {entry_id} 之后又被改写过，跳过该事件"
        )


def _replay_persona_rewrite(persona_manager, entry: dict, payload: dict) -> None:
    """Write a lost persona rewrite back, as the live writer did."""
    from config import PERSONA_VERSION_HISTORY_MAX

    new_text = payload['rewrite_text']
    # Present only when the writer appended a history row; the view holds
    # the very text it replaced, so the row is rebuilt from it.
    reason = payload.get('history_reason')
    old_text = str(entry.get('text') or '').strip()
    if reason:
        history = list(entry.get('version_history') or [])
        history.append({
            'text': old_text,
            'replaced_at': payload.get('replaced_at') or '',
            'reason': reason,
        })
        entry['version_history'] = history[-PERSONA_VERSION_HISTORY_MAX:]
    entry['text'] = new_text
    revision = _as_revision(payload.get('text_revision'))
    if revision is not None:
        entry['text_revision'] = revision
    for hook, keys in (
        ('_invalidate_token_count_cache',
         ('token_count', 'token_count_text_sha256', 'token_count_tokenizer')),
        ('_invalidate_embedding_cache',
         ('embedding', 'embedding_text_sha256', 'embedding_model_id')),
    ):
        fn = getattr(persona_manager, hook, None)
        if callable(fn):
            fn(entry)
        else:
            for key in keys:
                entry[key] = None


def _replay_reflection_rewrite(entry: dict, new_text: str) -> None:
    """Write a lost reflection rewrite back, as the live writers did."""
    from memory._embeddings.schema import clear_embedding_fields

    entry['text'] = new_text
    clear_embedding_fields(entry)
    entry.pop('embedding_model', None)
    entry.pop('embedding_text_hash', None)


def make_reflection_evidence_handler(reflection_engine):
    """Build the `reflection.evidence_updated` apply handler bound to an
    engine instance (for file-path resolution)."""

    def _apply(name: str, payload: dict) -> bool:
        rid = payload.get('reflection_id')
        if not rid:
            return False
        path = reflection_engine._reflections_path(name)
        # File-not-exists is a normal state (e.g. first boot, new character)
        # → empty view, return False (no-op). But load FAILURES (corrupt
        # JSON, disk IO error) must propagate: swallowing them would let
        # `Reconciler.areconcile` advance the sentinel past this event,
        # permanently losing the mutation (CodeRabbit PR #929 critical).
        data: list[dict] = []
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        if not isinstance(data, list):
            # Top-level shape wrong — can't apply the event, but silently
            # coercing to empty + returning False would let the reconciler
            # advance the sentinel past this event and lose it forever.
            # Raise instead so replay pauses and operator can fix the file
            # (CodeRabbit PR #929 round-2 on round-11).
            raise RuntimeError(
                f"[EvidenceHandler] {path}: 期望 list，实际 "
                f"{type(data).__name__}；view 结构异常，暂停 replay"
            )
        changed = False
        for r in data:
            if not isinstance(r, dict) or r.get('id') != rid:
                continue
            changed = remember_fact_vote(r, payload.get('fact_vote')) or changed
            for k in _REFLECTION_EVIDENCE_SNAPSHOT_KEYS:
                if k in payload and r.get(k) != payload[k]:
                    r[k] = payload[k]
                    changed = True
            break
        if changed:
            atomic_write_json(path, data, indent=2, ensure_ascii=False)
        return changed

    return _apply


# Terminal / advanced reflection statuses that an older state-change replay
# must never downgrade back to an earlier active status.
_TERMINAL_REFLECTION_STATUSES = frozenset({
    'promoted', 'merged', 'denied', 'promote_blocked', 'archived',
})


def make_reflection_state_changed_handler(reflection_engine):
    """Build the `reflection.state_changed` apply handler.

    Replays the `to` status onto the reflection identified by
    `reflection_id`, plus any audit fields the producer recorded
    (`absorbed_into`, `promote_blocked_reason`, `denied_reason`,
    `reject_reason`, `<status>_at` timestamp). RFC §3.9.6 — without a
    handler, a crash after the event log append but before the view
    save would leak a "phantom unflipped" reflection on next boot.
    """

    def _apply(name: str, payload: dict) -> bool:
        rid = payload.get('reflection_id')
        to_status = payload.get('to')
        if not rid or not to_status:
            return False
        path = reflection_engine._reflections_path(name)
        data: list[dict] = []
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        if not isinstance(data, list):
            raise RuntimeError(
                f"[EvidenceHandler] {path}: 期望 list，实际 "
                f"{type(data).__name__}；view 结构异常，暂停 replay"
            )
        changed = False
        for r in data:
            if not isinstance(r, dict) or r.get('id') != rid:
                continue
            # Text first: a rewrite the view has moved past means the whole
            # event is stale, status included.
            text_state = _rewrite_state(
                r.get('text'), payload, payload.get('rewrite_text_sha256'),
            )
            if text_state == _REWRITE_PENDING and _status_change_landed(r, payload, to_status):
                text_state = _REWRITE_SUPERSEDED
            if text_state in (_REWRITE_SUPERSEDED, _REWRITE_UNVERIFIABLE):
                _log_skipped_rewrite(name, 'reflection.state_changed', rid, text_state)
                return False
            current_status = str(r.get('status') or 'pending')
            from_status = payload.get('from')
            # Guard against replaying an older state transition over an entry
            # that has already moved on (e.g. pending -> confirmed replayed
            # after the entry was promoted). Allow replay only when the view
            # still holds ``from`` (lost save) or already holds ``to``
            # (idempotent audit-field completion); for legacy events omitting
            # ``from``, still refuse to downgrade a terminal status.
            if isinstance(from_status, str) and from_status:
                if current_status not in (from_status, to_status):
                    logger.info(
                        f"[Reconciler] {name}/reflection.state_changed: {rid} "
                        f"当前状态为 {current_status!r}，与事件 from={from_status!r}→"
                        f"to={to_status!r} 不匹配，跳过陈旧状态回放"
                    )
                    return False
            elif (
                current_status in _TERMINAL_REFLECTION_STATUSES
                and current_status != to_status
                and to_status not in _TERMINAL_REFLECTION_STATUSES
            ):
                logger.info(
                    f"[Reconciler] {name}/reflection.state_changed: {rid} "
                    f"已处于终态 {current_status!r}，拒绝降级为 {to_status!r}"
                )
                return False
            if r.get('status') != to_status:
                r['status'] = to_status
                changed = True
            ts = payload.get('ts')
            if ts:
                ts_key = f'{to_status}_at'
                if r.get(ts_key) != ts:
                    r[ts_key] = ts
                    changed = True
            for k in ('absorbed_into',):
                if k in payload and r.get(k) != payload[k]:
                    r[k] = payload[k]
                    changed = True
            # Mirror of `_arecord_state_change._sync_mutate` — route the
            # audit `reason` to a status-specific field so denied / blocked
            # semantics don't bleed across. Without the `denied` branch
            # here, a crash-replay would silently drop the denied_reason
            # that the live writer recorded.
            if 'reason' in payload and to_status == 'promote_blocked':
                if r.get('promote_blocked_reason') != payload['reason']:
                    r['promote_blocked_reason'] = payload['reason']
                    changed = True
            if 'reason' in payload and to_status == 'denied':
                if r.get('denied_reason') != payload['reason']:
                    r['denied_reason'] = payload['reason']
                    changed = True
            if 'reject_explanation' in payload:
                if r.get('reject_reason') != payload['reject_explanation']:
                    r['reject_reason'] = payload['reject_explanation']
                    changed = True
            if text_state == _REWRITE_PENDING:
                _replay_reflection_rewrite(r, payload['rewrite_text'])
                changed = True
            break
        if changed:
            atomic_write_json(path, data, indent=2, ensure_ascii=False)
        return changed

    return _apply


def make_persona_evidence_handler(persona_manager):
    """Build the `persona.evidence_updated` apply handler."""

    def _apply(name: str, payload: dict) -> bool:
        entity_key = payload.get('entity_key')
        entry_id = payload.get('entry_id')
        if not entity_key or not entry_id:
            return False
        path = persona_manager._persona_path(name)
        # Let load failures propagate — see reflection handler above for
        # the full rationale.
        persona: dict = {}
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                persona = json.load(f)
        if not isinstance(persona, dict):
            # Same rationale as the reflection handler above: don't let
            # replay advance past an event we can't apply.
            raise RuntimeError(
                f"[EvidenceHandler] {path}: 期望 dict，实际 "
                f"{type(persona).__name__}；view 结构异常，暂停 replay"
            )
        section = persona.get(entity_key)
        if not isinstance(section, dict):
            return False
        facts = section.get('facts', [])
        changed = False
        for e in facts:
            if not isinstance(e, dict) or e.get('id') != entry_id:
                continue
            changed = remember_fact_vote(e, payload.get('fact_vote')) or changed
            for k in _EVIDENCE_SNAPSHOT_KEYS:
                if k in payload and e.get(k) != payload[k]:
                    e[k] = payload[k]
                    changed = True
            break
        if changed:
            persona_manager._personas[name] = persona
            atomic_write_json(path, persona, indent=2, ensure_ascii=False)
        return changed

    return _apply


def make_persona_suppressed_handler(persona_manager):
    """Build the `persona.suppressed` apply handler (weekly introspection).

    The payload carries the whole ``permanent_suppression`` marker, so
    replay is a plain idempotent assignment — same shape as the evidence
    handler above. Without a registered handler this event type would stop
    every later replay for the character (the reconciler pauses on unknown
    types), which is why it is registered alongside its first emitter.
    """
    from memory.introspection import PERMANENT_SUPPRESSION_KEY

    def _apply(name: str, payload: dict) -> bool:
        entity_key = payload.get('entity_key')
        entry_id = payload.get('entry_id')
        marker = payload.get(PERMANENT_SUPPRESSION_KEY)
        if not entity_key or not entry_id or not marker:
            return False
        path = persona_manager._persona_path(name)
        if not os.path.exists(path):
            return False
        # Load failures propagate, as in the evidence handler: a silent
        # fallback would advance the sentinel past an unapplied suppression.
        with open(path, encoding='utf-8') as f:
            persona = json.load(f)
        if not isinstance(persona, dict):
            raise RuntimeError(
                f"[EvidenceHandler] {path}: 期望 dict，实际 "
                f"{type(persona).__name__}；view 结构异常，暂停 replay"
            )
        section = persona.get(entity_key)
        if not isinstance(section, dict):
            return False
        for e in section.get('facts', []):
            if not isinstance(e, dict) or e.get('id') != entry_id:
                continue
            if e.get(PERMANENT_SUPPRESSION_KEY) == marker:
                return False
            e[PERMANENT_SUPPRESSION_KEY] = marker
            persona_manager._personas[name] = persona
            atomic_write_json(path, persona, indent=2, ensure_ascii=False)
            return True
        return False

    return _apply


def make_persona_entry_handler(persona_manager):
    """Build the `persona.entry_updated` apply handler.

    ``rewrite_text_sha256`` tells whether the view already holds the new
    wording. Events written since the Memory Browser follow-up also carry
    the new text (``rewrite_text``) and the hash of the text it replaced
    (``previous_text_sha256``), so the handler has three outcomes:

      - view already holds the new text: apply the snapshot fields only;
      - view still holds the replaced text and lacks the row the same save
        wrote (see _persona_rewrite_landed): the save was lost in a crash,
        so write the new text (and the version-history row the writer
        added) back along with the snapshot fields;
      - anything else: the entry was rewritten again afterwards; log and
        skip the event.

    Older events without the text skip on a mismatch with a warning. None
    of these raise, so one drifted entry cannot pause replay.
    """

    def _apply(name: str, payload: dict) -> bool:
        entity_key = payload.get('entity_key')
        entry_id = payload.get('entry_id')
        expected_sha = payload.get('rewrite_text_sha256')
        if not entity_key or not entry_id:
            return False
        path = persona_manager._persona_path(name)
        if not os.path.exists(path):
            return False
        # Let JSONDecodeError / OSError propagate — same rationale as the
        # evidence handlers above. A silent fallback would advance the
        # sentinel past a text-rewrite event while the view still holds
        # the old text; the sha256 mismatch check one level down would
        # then fire on the NEXT event pointing at this entry instead of
        # on this one, and the human chasing the bug would look at the
        # wrong event.
        with open(path, encoding='utf-8') as f:
            persona = json.load(f)
        if not isinstance(persona, dict):
            raise RuntimeError(
                f"[EvidenceHandler] {path}: 期望 dict，实际 "
                f"{type(persona).__name__}；view 结构异常，暂停 replay"
            )
        section = persona.get(entity_key)
        if not isinstance(section, dict):
            return False
        facts = section.get('facts', [])
        for e in facts:
            if not isinstance(e, dict) or e.get('id') != entry_id:
                continue
            state = _rewrite_state(e.get('text'), payload, expected_sha)
            if state == _REWRITE_PENDING and _persona_rewrite_landed(e, payload):
                # Back at the replaced text after this rewrite landed
                # (A -> B -> A): a later change, not a lost save.
                state = _REWRITE_SUPERSEDED
            if state in (_REWRITE_SUPERSEDED, _REWRITE_UNVERIFIABLE):
                _log_skipped_rewrite(name, 'persona.entry_updated', entry_id, state)
                return False
            changed = False
            for k in _PERSONA_ENTRY_SNAPSHOT_KEYS:
                if k in payload and e.get(k) != payload[k]:
                    e[k] = payload[k]
                    changed = True
            if state == _REWRITE_PENDING:
                _replay_persona_rewrite(persona_manager, e, payload)
                changed = True
            if 'speaker_provenance' in payload:
                provenance = payload.get('speaker_provenance')
                if not isinstance(provenance, dict):
                    provenance = {}
                provenance_keys = (
                    'speaker_id', 'speaker_trust', 'speaker_label',
                    'speaker_provenance_mixed',
                )
                before = {
                    key: e.get(key) for key in provenance_keys if key in e
                }
                for key in provenance_keys:
                    e.pop(key, None)
                e.update({
                    key: provenance[key]
                    for key in provenance_keys
                    if key in provenance
                })
                after = {
                    key: e.get(key) for key in provenance_keys if key in e
                }
                changed = changed or before != after
            if changed:
                persona_manager._personas[name] = persona
                atomic_write_json(path, persona, indent=2, ensure_ascii=False)
            return changed
        return False

    return _apply


def make_reflection_archive_handler(reflection_engine):
    """Build the `reflection.state_changed` apply handler.

    PR-2: only the archive transition (to='archived') is wired.
    Non-archive state_changed events remain view-writer-driven
    (confirm_promotion / reject_promotion write the view directly and
    currently do not emit state_changed events).

    Self-healing semantics (coderabbit PR #934 round-2 Major #3):
      The archive write path is `record_and_save` (event + active-view
      removal) FOLLOWED BY shard append. If the process dies between
      those two steps, the entry is gone from the active view but the
      shard never received it — pure data loss without a self-heal.
      So on every replay, this handler:
        1. Reads `archive_shard_path` + `entry_snapshot` from payload.
        2. Ensures the named shard contains the snapshot (idempotent;
           dedup by entry id).
        3. THEN removes the entry from the active view if still there.
      Both steps are individually idempotent → N replays leave the
      same state as one application. Older events lacking
      `entry_snapshot` (round-1 schema) skip step 2 and behave as the
      original "view-only" handler.
    """

    def _apply(name: str, payload: dict) -> bool:
        rid = payload.get('reflection_id')
        to_status = payload.get('to')
        if not rid or to_status != 'archived':
            # Forward-compat: unknown state transitions are a no-op in
            # this handler; PR-3 may add handlers for promoted/denied.
            return False

        # Step 0: if this archive is part of a reflection duplicate merge, decide
        # whether the merge's save landed (RFC §3.3.6). One atomic save both
        # rewrote the survivor and removed ``drop``, so ``drop`` gone from the
        # active view means it landed: whatever the survivor says now is later
        # than the merge, and only the shard self-heal below is left.
        # ``drop`` still there means it did not land. It is completed only
        # when both rows are exactly as the merge left them (survivor still at
        # the replaced text, ``drop`` still at its snapshot text and its
        # status before the merge); after any change to either the user has
        # moved on from the failed merge and the event is skipped whole, as
        # is an older event without the merged text.
        merged_keep_id = payload.get('merged_keep_id')
        merged_keep_sha = payload.get('merged_keep_text_sha256')
        path = reflection_engine._reflections_path(name)
        survivor_rewrite = None
        if merged_keep_id and merged_keep_sha and os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                pre_data = json.load(f)
            if not isinstance(pre_data, list):
                raise RuntimeError(
                    f"[ArchiveHandler] {path}: 期望 list，实际 "
                    f"{type(pre_data).__name__}；view 结构异常，暂停 replay"
                )
            by_id = {r.get('id'): r for r in pre_data if isinstance(r, dict)}
            drop = by_id.get(rid)
            if drop is not None:
                survivor = by_id.get(merged_keep_id)
                entry_snapshot = payload.get('entry_snapshot')
                snapshot_text = (
                    entry_snapshot.get('text') if isinstance(entry_snapshot, dict) else None
                )
                keep_state = _rewrite_state(
                    survivor.get('text') if survivor is not None else None,
                    payload, merged_keep_sha,
                    text_key='merged_keep_text',
                    previous_key='merged_keep_previous_text_sha256',
                )
                # A merge that kept the survivor's wording has equal before and
                # after hashes, so "already at the merged text" is its untouched state.
                unchanged_wording = (
                    keep_state == _REWRITE_APPLIED
                    and payload.get('merged_keep_previous_text_sha256') == merged_keep_sha
                )
                if survivor is None or not (keep_state == _REWRITE_PENDING or unchanged_wording):
                    _log_skipped_rewrite(
                        name, 'reflection.merge', merged_keep_id,
                        keep_state if keep_state == _REWRITE_UNVERIFIABLE else _REWRITE_SUPERSEDED,
                    )
                    return False
                drop_status = str(drop.get('status') or 'pending')
                keep_status = str(survivor.get('status') or 'pending')
                # Evidence signals that landed on drop after the failed merge
                # would be archived away with the old snapshot.
                # The snapshot was taken from the loaded, normalized row; the
                # raw file may lack the defaults it filled (rows written by
                # multi-device sync), so compare against the same normalization.
                normalize = getattr(reflection_engine, '_normalize_reflection', None)
                drop_view = normalize(dict(drop)) if callable(normalize) else drop
                evidence_changed = isinstance(entry_snapshot, dict) and any(
                    key in entry_snapshot and drop_view.get(key) != entry_snapshot[key]
                    for key in _REFLECTION_EVIDENCE_SNAPSHOT_KEYS
                )
                if (
                    (snapshot_text is not None and drop.get('text') != snapshot_text)
                    or evidence_changed
                    or ('from' in payload and drop_status != payload['from'])
                    or ('merged_keep_status' in payload and keep_status != payload['merged_keep_status'])
                ):
                    _log_skipped_rewrite(name, 'reflection.merge', rid, _REWRITE_SUPERSEDED)
                    return False
                survivor_rewrite = payload.get('merged_keep_text')

        # Step 1+2: shard self-heal (write entry into the named shard
        # if missing). Skipped if the event lacks the snapshot fields
        # — older logs from round-1 don't carry them.
        #
        # Coderabbit PR #934 round-3 Major: if the named shard exists
        # but is corrupt, ``ensure_entry_in_named_shard_sync`` raises
        # ``ShardCorruptError`` instead of silently returning False.
        # We MUST NOT proceed to Step 3 in that case — removing the
        # entry from the active view when we couldn't verify the shard
        # would lose a surviving copy. Skip Step 3 and return False so
        # trailing events E2..En continue replaying normally rather than
        # pausing and risking being orphaned by the next live
        # ``record_and_save`` (``memory/event_log.py:1157-1180``).
        #
        # Note on recovery boundaries (do not assume universal auto-heal):
        # 1. If the active view still holds the entry, skipping Step 3
        #    leaves it intact; ``_periodic_archive_sweep_loop`` will only
        #    re-archive entries matching its sweep criteria (legacy-private,
        #    ``sub_zero_days`` threshold, etc.) — manual merge archives
        #    carrying ``merged_keep_id`` are not retried by the sweep, so
        #    the merge does not take effect during this replay and both
        #    entries remain intact.
        # 2. If a crash occurred after ``record_and_save`` already wrote
        #    the mutated view and before advancing the sentinel, the entry
        #    is already gone from the active view and ``entry_snapshot`` in
        #    the event log is its only copy. While the shard remains
        #    corrupt, ``make_archive_copy_check`` cannot read the shard
        #    index (returns ``None``) and retains all archive events on
        #    that side across log compaction; once repaired, retention
        #    depends on fingerprint matching — matching the live path's
        #    already-accepted risk when shard append fails.
        from memory.archive_shards import (
            ShardCorruptError,
            ensure_entry_in_named_shard_sync,
        )
        shard_basename = payload.get('archive_shard_path')
        snapshot = payload.get('entry_snapshot')
        shard_changed = False
        if shard_basename and isinstance(snapshot, dict):
            archive_dir = reflection_engine._reflections_archive_dir(name)
            try:
                shard_changed = ensure_entry_in_named_shard_sync(
                    archive_dir, shard_basename, snapshot,
                )
            except ShardCorruptError as e:
                logger.warning(
                    f"[ArchiveHandler] {name}: 目标分片损坏，跳过 active view "
                    f"移除以保留 reflection_id={rid} 现存状态/日志快照: {e}"
                )
                return False

        # Step 3: remove from the active view (the original handler
        # behavior — still idempotent).
        path = reflection_engine._reflections_path(name)
        data: list[dict] = []
        if os.path.exists(path):
            with open(path, encoding='utf-8') as f:
                data = json.load(f)
        if not isinstance(data, list):
            raise RuntimeError(
                f"[ArchiveHandler] {path}: 期望 list，实际 "
                f"{type(data).__name__}；view 结构异常，暂停 replay"
            )
        before = len(data)
        data = [r for r in data if not (isinstance(r, dict) and r.get('id') == rid)]
        view_changed = len(data) != before
        if survivor_rewrite is not None:
            for r in data:
                if isinstance(r, dict) and r.get('id') == merged_keep_id:
                    if r.get('text') != survivor_rewrite:
                        _replay_reflection_rewrite(r, survivor_rewrite)
                        view_changed = True
                    break
        if view_changed:
            atomic_write_json(path, data, indent=2, ensure_ascii=False)
        return view_changed or shard_changed

    return _apply


def make_persona_archive_handler(persona_manager):
    """Build the `persona.fact_added` apply handler for archive events.

    RFC §3.5.6: persona archiving reuses the fact_added event; the
    `archive_shard_path` field in the payload distinguishes it from the
    main-path fact_added (that path may be emitted by PR-3 in the future, but
    current code doesn't use it). The PR-2 handler only archives payloads
    carrying archive_shard_path. Payloads without that field are currently a
    no-op — forward fact_added doesn't go through the event path yet.

    Self-healing semantics (coderabbit PR #934 round-2 Major #3 — twin
    of `make_reflection_archive_handler`):
      The archive write path is `record_and_save` (event + view
      mutation) FOLLOWED BY shard append. A crash between those two
      steps leaves the entry gone from the persona but never written
      to the shard. So on every replay, this handler:
        1. Reads `archive_shard_path` + `entry_snapshot` from payload.
        2. Ensures the named shard contains the snapshot (idempotent;
           dedup by entry id).
        3. THEN removes the entry from the persona main view if still
           there.
      Both steps are individually idempotent → N replays = 1 apply.
      Older events without `entry_snapshot` (round-1 schema) skip
      step 2 and behave as the original view-only handler.
    """

    def _apply(name: str, payload: dict) -> bool:
        shard_basename = payload.get('archive_shard_path')
        if not shard_basename:
            return False  # Not an archive event → no-op for PR-2
        entity_key = payload.get('entity_key')
        entry_id = payload.get('entry_id')
        if not entity_key or not entry_id:
            return False

        # Step 1+2: shard self-heal. Skipped if event predates
        # entry_snapshot (round-1 logs).
        #
        # Coderabbit PR #934 round-3 Major (twin of reflection handler):
        # corrupt target shard raises ``ShardCorruptError`` — skip Step 3
        # and return False so trailing events E2..En continue replaying
        # normally rather than pausing and risking being orphaned by the
        # next live ``record_and_save`` (``memory/event_log.py:1157-1180``).
        # As with the reflection handler, do not assume universal
        # auto-heal: if the persona view still holds the entry, only
        # entries matching ``_periodic_archive_sweep_loop`` criteria will
        # be re-archived automatically; if ``record_and_save`` already
        # wrote the mutated view before crashing prior to updating the
        # sentinel, ``entry_snapshot`` in the event log remains the only
        # copy: while the shard is corrupt, ``make_archive_copy_check``
        # cannot read the shard index (returns ``None``) and retains all
        # archive events on that side across log compaction; once
        # repaired, retention depends on fingerprint matching.
        from memory.archive_shards import (
            ShardCorruptError,
            ensure_entry_in_named_shard_sync,
        )
        snapshot = payload.get('entry_snapshot')
        shard_changed = False
        if isinstance(snapshot, dict):
            snapshot = {**snapshot, 'entity_key': entity_key}
            archive_dir = persona_manager._persona_archive_dir(name)
            try:
                shard_changed = ensure_entry_in_named_shard_sync(
                    archive_dir, shard_basename, snapshot,
                )
            except ShardCorruptError as e:
                logger.warning(
                    f"[ArchiveHandler] {name}: 目标分片损坏，跳过 persona 视图"
                    f"移除以保留 {entity_key}/{entry_id} 现存状态/日志快照: {e}"
                )
                return False

        # Step 3: persona main-view removal.
        path = persona_manager._persona_path(name)
        if not os.path.exists(path):
            return shard_changed
        with open(path, encoding='utf-8') as f:
            persona = json.load(f)
        if not isinstance(persona, dict):
            raise RuntimeError(
                f"[ArchiveHandler] {path}: 期望 dict，实际 "
                f"{type(persona).__name__}；view 结构异常，暂停 replay"
            )
        section = persona.get(entity_key)
        if not isinstance(section, dict):
            return shard_changed
        facts = section.get('facts', [])
        before = len(facts)
        section['facts'] = [
            e for e in facts
            if not (isinstance(e, dict) and e.get('id') == entry_id)
        ]
        view_changed = len(section['facts']) != before
        if view_changed:
            persona_manager._personas[name] = persona
            atomic_write_json(path, persona, indent=2, ensure_ascii=False)
        return view_changed or shard_changed

    return _apply


def _is_reflection_archive_payload(payload: dict) -> bool:
    """Same test as make_reflection_archive_handler: an archive transition."""
    return payload.get('to') == 'archived'


def _is_persona_archive_payload(payload: dict) -> bool:
    """Same test as make_persona_archive_handler: carries a shard basename."""
    return bool(payload.get('archive_shard_path'))


def make_archive_copy_check(character_dir: str) -> Callable[[dict], bool]:
    """Build the ``needs_journal_copy`` predicate for journal compaction.

    Returns a callable ``(record) -> bool``; True means "keep this journal
    line, it may be the only copy of an archived entry". Archival appends
    the shard AFTER the event has advanced the sentinel (and callers only
    log a failed append), so the replay self-heal in the two archive
    handlers above never runs for it: if the shard write was lost, the
    event's ``entry_snapshot`` is all that is left.

    Reflection and persona are handled by one table, symmetric by
    construction: an archive event (reflection.state_changed to
    'archived' / persona.fact_added with archive_shard_path) whose
    ``entry_snapshot`` is a dict and whose entry id is a non-empty string
    is droppable only if some shard of that side holds a record with the
    same id AND the same archive fingerprint (``archived_at``, else the
    whole entry). Same id alone is not enough: a restored entry archived a
    second time has the same id with a newer ``archived_at``, and only its
    newest copy may be missing from the shards. An unreadable shard keeps
    every archive event of that side. Anything that is not such an archive
    event returns False and follows the normal retention rules. Persona
    copies must also retain the payload's subject; older events without a
    snapshot remain pinned until their subject is durable in a shard.

    Paths are built from ``character_dir`` without calling the managers'
    getters, which would create directories. Each side's shards are read
    at most once per predicate, lazily, and never written.
    """
    from memory.archive_shards import (
        PERSONA_ARCHIVE_DIRNAME,
        REFLECTION_ARCHIVE_DIRNAME,
        _list_shard_files,
        archive_copy_fingerprint,
        shard_entry_index_sync,
    )

    sides: dict[str, tuple[str, str, Callable[[dict], bool]]] = {
        EVT_REFLECTION_STATE_CHANGED: (
            os.path.join(character_dir, REFLECTION_ARCHIVE_DIRNAME),
            'reflection_id',
            _is_reflection_archive_payload,
        ),
        EVT_PERSONA_FACT_ADDED: (
            os.path.join(character_dir, PERSONA_ARCHIVE_DIRNAME),
            'entry_id',
            _is_persona_archive_payload,
        ),
    }
    indexes = {}
    # Identity of each side's shard files as they were when its index was read.
    signatures: dict[str, tuple | None] = {}

    def _shard_signature(archive_dir: str) -> tuple | None:
        try:
            files = []
            for fn, _, _ in _list_shard_files(archive_dir):
                st = os.stat(os.path.join(archive_dir, fn))
                files.append((fn, st.st_ino, st.st_size, st.st_mtime_ns))
            return tuple(files)
        except OSError:
            return None

    def _sources_unchanged() -> bool:
        """True when every shard read so far is still the file that was indexed.

        Compaction calls this under the write fence before trusting an index
        built outside it: a restore that swapped the shards in between could
        otherwise make a missing archive copy look present. Stat only.
        """
        return all(sig is not None and _shard_signature(archive_dir) == sig
                   for archive_dir, sig in signatures.items())

    def _needs_journal_copy(record: dict) -> bool:
        side = sides.get(record.get('type'))
        if side is None:
            return False
        archive_dir, id_key, is_archive_payload = side
        payload = record.get('payload')
        if not isinstance(payload, dict) or not is_archive_payload(payload):
            return False
        snapshot = payload.get('entry_snapshot')
        persona = record.get('type') == EVT_PERSONA_FACT_ADDED
        subject = payload.get('entity_key') if persona else None
        if persona and (not isinstance(subject, str) or not subject):
            return True
        if not isinstance(snapshot, dict) and not persona:
            return False
        entry_id = payload.get(id_key)
        if not isinstance(entry_id, str) or not entry_id:
            return False
        if archive_dir not in indexes:
            signatures[archive_dir] = _shard_signature(archive_dir)
            indexes[archive_dir] = (shard_entry_index_sync(archive_dir, by_subject=True) if persona
                            else shard_entry_index_sync(archive_dir))
        index = indexes[archive_dir]
        if index is None:
            return True
        fingerprints = index.get((entry_id, subject) if persona else entry_id, frozenset())
        unknown = index.get((entry_id, None), frozenset()) if persona else frozenset()
        stamp = snapshot.get('archived_at') if isinstance(snapshot, dict) else payload.get('archived_at')
        if unknown and (not stamp or archive_copy_fingerprint({'archived_at': stamp}) in unknown):
            return True
        if not isinstance(snapshot, dict):
            return archive_copy_fingerprint({'archived_at': stamp}) not in fingerprints if stamp else not fingerprints
        if persona and not snapshot.get('archived_at'):
            snapshot = {**snapshot, 'entity_key': subject}
        return archive_copy_fingerprint(snapshot) not in fingerprints

    _needs_journal_copy.sources_unchanged = _sources_unchanged
    return _needs_journal_copy


def make_reflection_state_changed_composite(reflection_engine):
    """Composite handler for `EVT_REFLECTION_STATE_CHANGED`.

    The event is emitted by two disjoint paths that happen to share the
    same event type (RFC §3.5.6 deliberately reuses it to keep the event
    vocabulary compact):

      1. **Archive** (PR-2, RFC §3.5): `to='archived'` — remove from
         active view + self-heal the sharded archive file.
      2. **Merge-on-promote** (PR-3, RFC §3.9.6): `to` ∈ {confirmed,
         promoted, merged, denied, promote_blocked} — flip the status
         field + update audit fields on the existing entry.

    `Reconciler.register` replaces rather than chains, so we dispatch
    here rather than registering two handlers. The `to` value is the
    only source of truth needed to pick a branch — both producers must
    set it.
    """
    archive_handler = make_reflection_archive_handler(reflection_engine)
    status_handler = make_reflection_state_changed_handler(reflection_engine)

    def _apply(name: str, payload: dict) -> bool:
        to_status = payload.get('to')
        if to_status == 'archived':
            return archive_handler(name, payload)
        return status_handler(name, payload)

    return _apply


def register_evidence_handlers(
    reconciler: Reconciler,
    persona_manager,
    reflection_engine,
) -> None:
    """Register all evidence + state-change + archive handlers on a reconciler.

    Call once per boot (memory_server startup) and per hot-reload — the
    closures capture the current manager instances so reload-swapped
    instances see their own file paths.
    """
    reconciler.register(
        EVT_REFLECTION_EVIDENCE_UPDATED,
        make_reflection_evidence_handler(reflection_engine),
    )
    reconciler.register(
        EVT_PERSONA_EVIDENCE_UPDATED,
        make_persona_evidence_handler(persona_manager),
    )
    reconciler.register(
        EVT_PERSONA_ENTRY_UPDATED,
        make_persona_entry_handler(persona_manager),
    )
    reconciler.register(
        EVT_PERSONA_SUPPRESSED,
        make_persona_suppressed_handler(persona_manager),
    )
    # RFC §3.5.6 + §3.9.6: archive + merge-on-promote both emit
    # EVT_REFLECTION_STATE_CHANGED. Dispatch on `to` inside the composite.
    reconciler.register(
        EVT_REFLECTION_STATE_CHANGED,
        make_reflection_state_changed_composite(reflection_engine),
    )
    # RFC §3.5.6: persona archive reuses EVT_PERSONA_FACT_ADDED (payload
    # carries `archive_shard_path` to differentiate from a regular add).
    reconciler.register(
        EVT_PERSONA_FACT_ADDED,
        make_persona_archive_handler(persona_manager),
    )
