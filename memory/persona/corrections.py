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
"""Corrections methods for the memory manager."""

from __future__ import annotations

import asyncio
from copy import deepcopy
import hashlib
import uuid


import json
import math
import os
import time




from datetime import datetime



from memory.facts import safe_int_field
from memory.introspection import (
    is_permanently_suppressed,
    retirement_blocks_restatement,
)


from utils.asyncio_retirement import await_retirement
from utils.cloudsave_runtime import MaintenanceModeError, assert_cloudsave_writable


from utils.file_utils import (
    atomic_write_json,
    atomic_write_json_async,
    read_json_async,
    robust_json_loads,
)
from utils.tokenize import (
    count_tokens,
    take_lines_within_token_budget,
    truncate_to_tokens,
)



from ._shared import (
    logger,
)

_CORRECTION_STATUS_NEEDS_CONFIRM = 'needs_confirm'
_CORRECTION_STATUS_PENDING_SETTLE_SYNC = 'pending_settle_sync'
_CLARIFICATION_ALLOWED_ENTITIES = frozenset({'master', 'relationship'})
_CLARIFICATION_COOLDOWN_FIELDS = frozenset({'last_surfaced_at', 'last_pass_at'})

_VALID_CORRECTION_ACTIONS = frozenset({
    'merge', 'keep_new', 'keep_old', 'keep_both', 'needs_confirm',
})


def is_clarification_pending(item: object) -> bool:
    """Return True when a queued correction row is awaiting user clarification."""
    return (
        isinstance(item, dict)
        and item.get('status') == _CORRECTION_STATUS_NEEDS_CONFIRM
    )


def is_pending_settle_sync(item: object) -> bool:
    """Return True when an already-applied reopened row is only awaiting sidecar persistence."""
    return (
        isinstance(item, dict)
        and item.get('status') == _CORRECTION_STATUS_PENDING_SETTLE_SYNC
    )


def _may_have_in_flight_clarification_receipt(item: object) -> bool:
    """Return True when a row may still receive a late clarification-surfaced receipt."""
    return (
        is_clarification_pending(item)
        or (isinstance(item, dict) and bool(item.get('clarification_reopened')))
    )


_MAX_CLARIFICATION_RECEIPT_IDS = 16


def _row_clarification_receipt_ids(item: object) -> list[str]:
    """Return deduplicated unambiguous in-flight clarification receipt alias IDs."""
    if not isinstance(item, dict):
        return []
    aliases: list[str] = []
    raw_single = item.get('clarification_receipt_id')
    if isinstance(raw_single, str) and raw_single.strip():
        aliases.append(raw_single.strip())
    raw_many = item.get('clarification_receipt_ids')
    if isinstance(raw_many, list):
        for entry in raw_many:
            if isinstance(entry, str) and entry.strip():
                tok = entry.strip()
                if tok not in aliases:
                    aliases.append(tok)
    return aliases


def _row_ambiguous_clarification_receipt_ids(item: object) -> list[str]:
    """Return deduplicated cooldown-only ambiguous receipt alias IDs carried by a row."""
    if not isinstance(item, dict):
        return []
    raw_many = item.get('ambiguous_clarification_receipt_ids')
    if not isinstance(raw_many, list):
        return []
    aliases: list[str] = []
    for entry in raw_many:
        if isinstance(entry, str) and entry.strip():
            tok = entry.strip()
            if tok not in aliases:
                aliases.append(tok)
    return aliases


def _add_clarification_receipt_id(
    row: dict, receipt_cid: str, *, ambiguous: bool = False,
) -> None:
    """Append a clarification receipt alias without discarding prior aliases.

    Tokens shared across multiple clarification/reopened rows are recorded in
    ``ambiguous_clarification_receipt_ids`` so late receipts stay cooldown-only
    even if sibling rows are later pruned.
    """
    tok = str(receipt_cid or '').strip()
    if not tok:
        return
    if ambiguous:
        ambiguous_aliases = _row_ambiguous_clarification_receipt_ids(row)
        if tok not in ambiguous_aliases:
            ambiguous_aliases.append(tok)
        if len(ambiguous_aliases) > _MAX_CLARIFICATION_RECEIPT_IDS:
            ambiguous_aliases = ambiguous_aliases[-_MAX_CLARIFICATION_RECEIPT_IDS:]
        row['ambiguous_clarification_receipt_ids'] = ambiguous_aliases
        return
    aliases = _row_clarification_receipt_ids(row)
    if tok not in aliases:
        aliases.append(tok)
    if len(aliases) > _MAX_CLARIFICATION_RECEIPT_IDS:
        aliases = aliases[-_MAX_CLARIFICATION_RECEIPT_IDS:]
    if not str(row.get('clarification_receipt_id') or '').strip():
        row['clarification_receipt_id'] = aliases[0]
    if len(aliases) > 1 or 'clarification_receipt_ids' in row:
        row['clarification_receipt_ids'] = aliases


def _clarification_id(item: object) -> str:
    """Extract the stable identifier of a clarification row, or '' when absent."""
    if not isinstance(item, dict):
        return ''
    for key in ('correction_id', 'id'):
        raw = item.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return ''


def _parse_clarification_ts(raw: object) -> float | None:
    """Parse an epoch float/int or ISO-8601 timestamp into finite positive seconds."""
    if isinstance(raw, bool) or raw is None:
        return None
    if isinstance(raw, (int, float)):
        value = float(raw)
        return value if math.isfinite(value) and value > 0 else None
    if isinstance(raw, str):
        text = raw.strip()
        if not text:
            return None
        try:
            value = float(text)
            return value if math.isfinite(value) and value > 0 else None
        except ValueError:
            pass
        try:
            dt = datetime.fromisoformat(text)
            value = dt.timestamp()
            return value if math.isfinite(value) and value > 0 else None
        except ValueError:
            return None
    return None


def _row_clarification_counted_at(item: object) -> float | None:
    """Return the last actual-ask timestamp recorded on a correction row."""
    if not isinstance(item, dict):
        return None
    counted_ts = _parse_clarification_ts(item.get('clarification_last_counted_at'))
    if counted_ts is not None:
        return counted_ts
    # Backward compatibility for rows written before clarification_last_counted_at existed.
    if safe_int_field(item, 'clarification_ask_count') > 0:
        return _parse_clarification_ts(item.get('clarification_last_surfaced_at'))
    return None


def _row_clarification_pass_at(
    item: object, *, max_valid: float | None = None,
) -> float | None:
    """Return the last ``[PASS]`` offer timestamp on a row when not superseded by an ask."""
    if not isinstance(item, dict):
        return None
    surfaced_ts = _parse_clarification_ts(item.get('clarification_last_surfaced_at'))
    if surfaced_ts is None:
        return None
    if max_valid is not None and surfaced_ts > max_valid:
        return None
    counted_ts = _row_clarification_counted_at(item)
    if counted_ts is not None and (max_valid is None or counted_ts <= max_valid):
        if surfaced_ts <= counted_ts:
            return None
    return surfaced_ts


def _collect_prior_clarification_cooldowns(
    corrections: list, *, max_valid: float,
) -> tuple[float | None, float | None]:
    """Extract the latest valid asked and ``[PASS]`` timestamps across queue rows."""
    prior_asked: list[float] = []
    prior_pass: list[float] = []
    for item in corrections:
        if not isinstance(item, dict):
            continue
        asked_ts = _row_clarification_counted_at(item)
        if asked_ts is not None and asked_ts <= max_valid:
            prior_asked.append(asked_ts)
        pass_ts = _row_clarification_pass_at(item, max_valid=max_valid)
        if pass_ts is not None:
            prior_pass.append(pass_ts)
    return (
        max(prior_asked) if prior_asked else None,
        max(prior_pass) if prior_pass else None,
    )


def _apply_reopen_cooldown_fallback(
    updated: list[dict],
    *,
    latest_asked: float | None,
    latest_pass: float | None,
    max_valid: float | None = None,
) -> None:
    """Stamp prior cooldown timestamps onto reopened rows when sidecar persistence fails."""
    if latest_asked is None and latest_pass is None:
        return
    for row in updated:
        if not isinstance(row, dict) or not row.get('clarification_reopened'):
            continue
        if latest_asked is not None:
            existing_counted = _parse_clarification_ts(
                row.get('clarification_last_counted_at')
            )
            if (
                existing_counted is None
                or (max_valid is not None and existing_counted > max_valid)
                or existing_counted < latest_asked
            ):
                row['clarification_last_counted_at'] = latest_asked
            existing_surfaced = _parse_clarification_ts(
                row.get('clarification_last_surfaced_at')
            )
            if (
                existing_surfaced is None
                or (max_valid is not None and existing_surfaced > max_valid)
                or existing_surfaced < latest_asked
            ):
                row['clarification_last_surfaced_at'] = latest_asked
        if latest_pass is not None:
            existing_surfaced = _parse_clarification_ts(
                row.get('clarification_last_surfaced_at')
            )
            if (
                existing_surfaced is None
                or (max_valid is not None and existing_surfaced > max_valid)
                or existing_surfaced < latest_pass
            ):
                row['clarification_last_surfaced_at'] = latest_pass


def _is_legacy_private_clarification_row(item: dict) -> bool:
    """Return True when a correction row belongs strictly to legacy private chat."""
    from memory.scopes import SCOPED_PERSONA_PREFIX, is_legacy_private_entry

    entity_raw = item.get('entity')
    entity = entity_raw.strip() if isinstance(entity_raw, str) else ''
    if not entity or entity.startswith(SCOPED_PERSONA_PREFIX):
        return False
    if entity not in _CLARIFICATION_ALLOWED_ENTITIES:
        return False
    if not is_legacy_private_entry(item):
        return False
    return True


def _clarification_marker_key(
    entity: str,
    scope: str | None,
    old_text: str,
    new_text: str,
    event_fields: dict | None = None,
) -> str:
    """Build an unambiguous, whitespace- and event-window-normalized sidecar key."""
    parts: list[str] = [
        str(entity or '').strip(),
        str(scope or '').strip(),
        str(old_text or '').strip(),
        str(new_text or '').strip(),
    ]
    if isinstance(event_fields, dict):
        when_raw = str(event_fields.get('new_event_when_raw') or '').strip()
        start_at = str(event_fields.get('new_event_start_at') or '').strip()
        end_at = str(event_fields.get('new_event_end_at') or '').strip()
        if when_raw or start_at or end_at:
            parts.extend([when_raw, start_at, end_at])
    return json.dumps(parts, ensure_ascii=False, separators=(',', ':'))


def _legacy_clarification_marker_key(
    entity: str,
    scope: str | None,
    old_text: str,
    new_text: str,
    event_fields: dict | None = None,
) -> str:
    """Legacy pipe-delimited sidecar key format for backwards-compatible lookups."""
    base = (
        f"{str(entity or '').strip()}|{str(scope or '').strip()}"
        f"|{str(old_text or '').strip().casefold()}"
        f"|{str(new_text or '').strip().casefold()}"
    )
    if not isinstance(event_fields, dict):
        return base
    when_raw = str(event_fields.get('new_event_when_raw') or '').strip()
    start_at = str(event_fields.get('new_event_start_at') or '').strip()
    end_at = str(event_fields.get('new_event_end_at') or '').strip()
    if not (when_raw or start_at or end_at):
        return base
    return f"{base}|w={when_raw}|s={start_at}|e={end_at}"


def _marker_matches_conflict(
    marker: dict,
    entity: str,
    scope: str | None,
    old_text: str,
    new_text: str,
    event_fields: dict | None = None,
) -> bool:
    """Verify stored marker fields match the exact conflict to prevent legacy delimiter/case collisions."""
    if str(marker.get('entity') or '').strip() != str(entity or '').strip():
        return False
    if str(marker.get('scope') or '').strip() != str(scope or '').strip():
        return False
    if str(marker.get('old_text') or '').strip() != str(old_text or '').strip():
        return False
    if str(marker.get('new_text') or '').strip() != str(new_text or '').strip():
        return False
    ev = event_fields if isinstance(event_fields, dict) else {}
    for ev_key in ('new_event_when_raw', 'new_event_start_at', 'new_event_end_at'):
        if str(marker.get(ev_key) or '').strip() != str(ev.get(ev_key) or '').strip():
            return False
    return True


def _find_settled_marker(
    settled: dict,
    entity: str,
    scope: str | None,
    old_text: str,
    new_text: str,
    event_fields: dict | None = None,
) -> tuple[str, dict | None]:
    """Return ``(matched_or_canonical_key, marker_or_None)`` supporting verified legacy pipe keys."""
    canon_key = _clarification_marker_key(
        entity, scope, old_text, new_text, event_fields=event_fields,
    )
    marker = settled.get(canon_key)
    if isinstance(marker, dict):
        return canon_key, marker
    legacy_key = _legacy_clarification_marker_key(
        entity, scope, old_text, new_text, event_fields=event_fields,
    )
    legacy_marker = settled.get(legacy_key)
    if isinstance(legacy_marker, dict) and _marker_matches_conflict(
        legacy_marker, entity, scope, old_text, new_text, event_fields=event_fields,
    ):
        return legacy_key, legacy_marker
    return canon_key, None


def _live_private_section_state(
    persona: dict | None,
    entity: str,
    text: str,
    *,
    allow_restatement: bool = False,
) -> tuple[bool, bool]:
    """Inspect whether ``text`` is currently live or blocked by retirement in private persona.

    Returns ``(is_live, is_blocked)``. When ``allow_restatement`` is True (used
    for ``new_text``), entries retired solely for staleness whose restatement is
    permitted do not mark ``is_blocked``, matching ``_apply_correction_results``.
    """
    target = str(text or '').strip()
    if not isinstance(persona, dict) or not target:
        return False, False
    section = persona.get(entity)
    facts = section.get('facts', []) if isinstance(section, dict) else []
    if not isinstance(facts, list):
        return False, False
    from memory.scopes import is_legacy_private_entry

    is_live = False
    is_blocked = False
    for entry in facts:
        if isinstance(entry, dict):
            if not is_legacy_private_entry(entry):
                continue
            if str(entry.get('text') or '').strip() != target:
                continue
            if is_permanently_suppressed(entry):
                if not allow_restatement or retirement_blocks_restatement(entry):
                    is_blocked = True
            else:
                if not allow_restatement and bool(entry.get('protected')):
                    is_blocked = True
                is_live = True
        elif isinstance(entry, str) and entry.strip() == target:
            is_live = True
    return is_live, is_blocked


def _renderable_clarification_pair(item: dict) -> tuple[str, str] | None:
    """Return token-capped ``(old_text, new_text)`` when they render distinctly."""
    from config import PERSONA_CLARIFICATION_TEXT_MAX_TOKENS

    old_text = truncate_to_tokens(
        " ".join(str(item.get('old_text') or '').split()),
        PERSONA_CLARIFICATION_TEXT_MAX_TOKENS,
    )
    new_text = truncate_to_tokens(
        " ".join(str(item.get('new_text') or '').split()),
        PERSONA_CLARIFICATION_TEXT_MAX_TOKENS,
    )
    if not old_text or not new_text or old_text == new_text:
        return None
    return old_text, new_text


def _is_clarification_row_settled(
    item: dict,
    persona: dict | None,
    ts: float,
    *,
    max_asks: int,
    ttl_seconds: float,
) -> bool:
    """Return True when a ``needs_confirm`` row no longer needs to be asked."""
    if not _is_legacy_private_clarification_row(item):
        return True
    old_text = str(item.get('old_text') or '').strip()
    new_text = str(item.get('new_text') or '').strip()
    if not old_text or not new_text or old_text == new_text:
        return True
    if _renderable_clarification_pair(item) is None:
        return True
    ask_count = safe_int_field(item, 'clarification_ask_count')
    if ask_count >= max_asks:
        return True
    marked_at = _parse_clarification_ts(
        item.get('clarification_marked_at') or item.get('queued_at') or item.get('created_at')
    )
    if marked_at is not None and ts - marked_at >= ttl_seconds:
        return True
    if not isinstance(persona, dict):
        return False
    entity = str(item.get('entity') or '').strip()
    old_live, old_blocked = _live_private_section_state(persona, entity, old_text)
    if not old_live or old_blocked:
        return True
    new_live, new_blocked = _live_private_section_state(
        persona, entity, new_text, allow_restatement=True,
    )
    if new_live or new_blocked:
        return True
    return False


def _format_correction_pair_line(
    index: int,
    item: dict,
    old_text: str,
    new_text: str,
    old_label: str,
    new_label: str,
) -> str:
    """Format a single correction pair line for the arbitration prompt."""
    return (
        f"[{index}] {old_label}: {old_text} | "
        f"{new_label}: {new_text} | old trust="
        f"{_correction_prompt_trust_band(item, 'old')} | new trust="
        f"{_correction_prompt_trust_band(item, 'new')}"
    )


def _pack_correction_pair_lines(
    pairs: list[tuple[int, dict]],
    *,
    old_label: str,
    new_label: str,
    max_tokens: int,
) -> tuple[list[tuple[int, dict]], list[str], set[int]]:
    """Pack full-text correction pairs into ``max_tokens`` without per-side capping.

    Normal pairs are sent completely untruncated so tail differences stay
    visible; tail pairs beyond ``max_tokens`` remain queued for the next batch.
    Only when the very first single pair alone exceeds ``max_tokens`` is it
    truncated to fit, and its global index is recorded in ``truncated_indices``
    so the apply phase refuses lossy ``keep_old`` / ``merge`` verdicts.
    """
    if not pairs:
        return [], [], set()

    first_idx, first_item = pairs[0]
    first_old = str(first_item['old_text'])
    first_new = str(first_item['new_text'])
    first_line = _format_correction_pair_line(
        first_idx, first_item, first_old, first_new, old_label, new_label,
    )
    if count_tokens(first_line) > max_tokens:
        wrapper_overhead = count_tokens(
            _format_correction_pair_line(
                first_idx, first_item, "", "", old_label, new_label,
            )
        )
        available = max(2, max_tokens - wrapper_overhead)
        old_tokens = count_tokens(first_old)
        new_tokens = count_tokens(first_new)
        half = available // 2
        if old_tokens <= half:
            old_budget = old_tokens
            new_budget = max(1, available - old_budget)
        elif new_tokens <= available - half:
            new_budget = new_tokens
            old_budget = max(1, available - new_budget)
        else:
            old_budget = max(1, half)
            new_budget = max(1, available - old_budget)
        capped_old = truncate_to_tokens(first_old, old_budget)
        capped_new = truncate_to_tokens(first_new, new_budget)
        fallback_line = _format_correction_pair_line(
            first_idx, first_item, capped_old, capped_new, old_label, new_label,
        )
        while count_tokens(fallback_line) > max_tokens and (
            old_budget > 1 or new_budget > 1
        ):
            over = count_tokens(fallback_line) - max_tokens
            step = max(1, (over + 1) // 2)
            if old_budget >= new_budget and old_budget > 1:
                old_budget = max(1, old_budget - step)
            elif new_budget > 1:
                new_budget = max(1, new_budget - step)
            else:
                break
            capped_old = truncate_to_tokens(first_old, old_budget)
            capped_new = truncate_to_tokens(first_new, new_budget)
            fallback_line = _format_correction_pair_line(
                first_idx, first_item, capped_old, capped_new, old_label, new_label,
            )
        return [pairs[0]], [fallback_line], {first_idx}

    pair_lines = [first_line]
    for i, item in pairs[1:]:
        pair_lines.append(
            _format_correction_pair_line(
                i,
                item,
                str(item['old_text']),
                str(item['new_text']),
                old_label,
                new_label,
            )
        )
    kept_lines, dropped_count = take_lines_within_token_budget(
        pair_lines, max_tokens,
    )
    if dropped_count:
        pairs = pairs[:len(kept_lines)]
    return pairs, kept_lines, set()


def _has_applied_cid(entry_obj: object, target_cid: str) -> bool:
    if not isinstance(entry_obj, dict) or not target_cid:
        return False
    if entry_obj.get("applied_correction_id") == target_cid:
        return True
    applied_list = entry_obj.get("applied_correction_ids")
    return isinstance(applied_list, list) and target_cid in applied_list


def _applied_cids(entry_obj: object) -> list[str]:
    if not isinstance(entry_obj, dict):
        return []
    ids: list[str] = []
    for raw in entry_obj.get("applied_correction_ids") or []:
        if isinstance(raw, str) and raw and raw not in ids:
            ids.append(raw)
    single = entry_obj.get("applied_correction_id")
    if isinstance(single, str) and single and single not in ids:
        ids.append(single)
    return ids


_MAX_APPLIED_CORRECTION_IDS = 32
_SECTION_HANDLED_CORRECTION_IDS_KEY = '_handled_correction_ids'
_LEGACY_PRIVATE_HANDLED_SCOPE_KEY = '__legacy__'
_MAX_SECTION_HANDLED_CORRECTION_IDS = 64


def _resolve_correction_item_scope(item: object) -> tuple[str, object | None] | None:
    """Resolve ``(entity, item_subject)`` for a queued correction row, or None when invalid."""
    if not isinstance(item, dict):
        return None
    from memory.scopes import (
        SCOPED_PERSONA_PREFIX,
        MemoryScopeError,
        MemorySubject,
        subject_from_entry,
    )

    entity_raw = item.get('entity')
    entity = entity_raw.strip() if isinstance(entity_raw, str) else ''
    if not entity:
        return None
    item_subject = None
    if entity.startswith(SCOPED_PERSONA_PREFIX):
        item_subject = subject_from_entry(item)
        if item_subject is None:
            section_key_body = entity[len(SCOPED_PERSONA_PREFIX):]
            kind, _, subject_id = section_key_body.partition(':')
            try:
                item_subject = MemorySubject.create(
                    kind,
                    subject_id,
                    scope=item.get('scope') or section_key_body,
                )
            except MemoryScopeError:
                return None
    return entity, item_subject


def _entry_matches_correction_scope(entry: object, item_subject) -> bool:
    """Return True when a persona entry belongs to the correction item's scope."""
    from memory.scopes import entry_matches_subject, is_legacy_private_entry

    if item_subject is None:
        if isinstance(entry, dict):
            return is_legacy_private_entry(entry)
        return isinstance(entry, str)
    return isinstance(entry, dict) and entry_matches_subject(entry, item_subject)


def _handled_scope_bucket_key(item_subject) -> str:
    """Return the per-scope bucket key used under ``section['_handled_correction_ids']``."""
    if item_subject is not None:
        return item_subject.scope
    return _LEGACY_PRIVATE_HANDLED_SCOPE_KEY


def _has_section_handled_cid(section: object, item_subject, target_cid: str) -> bool:
    """Return True when ``target_cid`` was recorded as a section-level no-landing marker."""
    if not target_cid or not isinstance(section, dict):
        return False
    handled_map = section.get(_SECTION_HANDLED_CORRECTION_IDS_KEY)
    if not isinstance(handled_map, dict):
        return False
    bucket = handled_map.get(_handled_scope_bucket_key(item_subject))
    return isinstance(bucket, list) and target_cid in bucket


def _record_section_handled_cid(
    persona: dict,
    entity: str,
    item_subject,
    target_cid: str,
    *,
    protected_cids: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Persist a bounded, scope-isolated handled marker on ``persona[entity]`` for no-landing actions."""
    if not target_cid or not isinstance(persona, dict) or not entity:
        return
    section = persona.setdefault(entity, {})
    if not isinstance(section, dict):
        return
    section.setdefault('facts', [])
    handled_map = section.get(_SECTION_HANDLED_CORRECTION_IDS_KEY)
    if not isinstance(handled_map, dict):
        handled_map = {}
        section[_SECTION_HANDLED_CORRECTION_IDS_KEY] = handled_map
    bucket_key = _handled_scope_bucket_key(item_subject)
    raw_existing = handled_map.get(bucket_key)
    existing = [
        str(x) for x in raw_existing
        if isinstance(x, str) and x
    ] if isinstance(raw_existing, list) else []

    combined: list[str] = []
    for cid in (*existing, target_cid):
        if cid in combined:
            combined.remove(cid)
        combined.append(cid)

    protected = set(protected_cids)
    protected.add(target_cid)
    history_ids = [c for c in combined if c not in protected]
    protected_order = [c for c in combined if c in protected]
    history_budget = max(0, _MAX_SECTION_HANDLED_CORRECTION_IDS - len(protected_order))
    combined = (
        history_ids[-history_budget:] if history_budget else []
    ) + protected_order
    handled_map[bucket_key] = combined


def _is_correction_already_applied(
    persona: object,
    entity: str,
    item_subject,
    target_cid: str,
) -> bool:
    """Read-only check whether ``target_cid`` is already stamped in ``persona`` for this scope."""
    if not target_cid or not isinstance(persona, dict) or not entity:
        return False
    section = persona.get(entity)
    if not isinstance(section, dict):
        return False
    if _has_section_handled_cid(section, item_subject, target_cid):
        return True
    facts = section.get('facts')
    if not isinstance(facts, list):
        return False
    return any(
        _entry_matches_correction_scope(entry, item_subject)
        and _has_applied_cid(entry, target_cid)
        for entry in facts
    )


def _find_ambiguous_correction_identities(
    corrections: list[dict],
) -> set[tuple[str, ...]]:
    """Return all queue identities that occur more than once or carry an unresolved ambiguity flag."""
    seen: set[tuple[str, ...]] = set()
    ambiguous: set[tuple[str, ...]] = set()
    for item in corrections:
        identity = _correction_queue_identity(item)
        if identity is None:
            continue
        if isinstance(item, dict) and item.get('ambiguous_replay_id') is True:
            ambiguous.add(identity)
        if identity in seen:
            ambiguous.add(identity)
        else:
            seen.add(identity)
    return ambiguous


def _has_target_ambiguous_identities(
    corrections: list[dict],
    target_indices: set[int],
) -> bool:
    """Return True when any row in ``target_indices`` has a duplicated queue identity."""
    if not corrections or not target_indices:
        return False
    ambiguous_all = _find_ambiguous_correction_identities(corrections)
    if not ambiguous_all:
        return False
    return any(
        0 <= idx < len(corrections)
        and (identity := _correction_queue_identity(corrections[idx])) is not None
        and identity in ambiguous_all
        for idx in target_indices
    )


def _preserve_pruned_clarification_ambiguity(
    pruned_rows: list[dict],
    surviving_rows: list[dict],
) -> None:
    """Persist ambiguity onto surviving clarification rows before dropping pruned siblings.

    When a pruned clarification/reopened row shares a clarification token (live ID
    or receipt alias) with a surviving clarification/reopened row, record that
    token in ``ambiguous_clarification_receipt_ids`` on the survivor. Only rotate
    colliding live IDs on ``needs_confirm`` rows (which can still issue future
    clarifications); already-reopened rows keep their ``correction_id`` intact so
    committed replay tokens continue to match during pre-LLM replay checks.
    """
    if not pruned_rows or not surviving_rows:
        return
    pruned_tokens = {
        tok
        for row in pruned_rows
        if isinstance(row, dict)
        for tok in (
            _clarification_id(row),
            *_row_clarification_receipt_ids(row),
            *_row_ambiguous_clarification_receipt_ids(row),
        )
        if tok
    }
    if not pruned_tokens:
        return
    used_cids = {
        tok
        for row in (*pruned_rows, *surviving_rows)
        if isinstance(row, dict)
        for tok in (
            str(row.get('correction_id') or '').strip(),
            str(row.get('id') or '').strip(),
            *_row_clarification_receipt_ids(row),
            *_row_ambiguous_clarification_receipt_ids(row),
        )
        if tok
    }
    for idx, item in enumerate(surviving_rows):
        if not _may_have_in_flight_clarification_receipt(item):
            continue
        live_cid = _clarification_id(item)
        item_tokens = {
            tok
            for tok in (
                live_cid,
                *_row_clarification_receipt_ids(item),
                *_row_ambiguous_clarification_receipt_ids(item),
            )
            if tok
        }
        shared_tokens = item_tokens & pruned_tokens
        if not shared_tokens:
            continue
        updated_item = dict(item)
        for tok in sorted(shared_tokens):
            _add_clarification_receipt_id(updated_item, tok, ambiguous=True)
        if is_clarification_pending(updated_item) and live_cid and live_cid in shared_tokens:
            while True:
                fresh = uuid.uuid4().hex
                if fresh not in used_cids:
                    used_cids.add(fresh)
                    updated_item['correction_id'] = fresh
                    break
        surviving_rows[idx] = updated_item


def _backfill_ambiguous_correction_ids(
    corrections: list[dict],
    target_indices: set[int],
    *,
    persona: object = None,
) -> bool:
    """Assign unique ``correction_id`` values to ambiguous rows affecting ``target_indices``.

    Unambiguous legacy rows (identity count == 1) are left untouched so they
    continue using their deterministic ``legacy_cid_*`` replay token without
    extra queue writes. Duplicate legacy rows (and accidentally duplicated
    explicit IDs) get durable unique IDs before LLM invocation so every row
    can be unambiguously matched, stamped, and replayed without extra LLM calls.
    When an explicit ID is duplicated and already committed in ``persona``, the
    committed row retains its original replay ID only when its owner can be
    uniquely distinguished (including ``pending_settle_sync`` rows that already
    stamped ``persona``); otherwise the ambiguous explicit-ID group is left
    untouched rather than guessing by queue order. Any reassigned
    ``needs_confirm`` or ``clarification_reopened`` row preserves the original
    ID in ``clarification_receipt_id`` so an in-flight
    ``amark_clarification_surfaced`` receipt still maps to the asked row.
    """
    if not corrections or not target_indices:
        return False
    ambiguous_all = _find_ambiguous_correction_identities(corrections)
    if not ambiguous_all:
        return False
    target_ambiguous = {
        identity
        for idx in target_indices
        if 0 <= idx < len(corrections)
        and (identity := _correction_queue_identity(corrections[idx])) is not None
        and identity in ambiguous_all
    }
    if not target_ambiguous:
        return False

    used_cid_row_counts: dict[str, int] = {}
    for row in corrections:
        if not isinstance(row, dict):
            continue
        row_used = {
            tok
            for tok in (
                str(row.get('correction_id') or '').strip(),
                str(row.get('id') or '').strip(),
                *_row_clarification_receipt_ids(row),
                *_row_ambiguous_clarification_receipt_ids(row),
            )
            if tok
        }
        for tok in row_used:
            used_cid_row_counts[tok] = used_cid_row_counts.get(tok, 0) + 1
    clarification_token_counts: dict[str, int] = {}
    known_ambiguous_receipt_tokens: set[str] = set()
    for row in corrections:
        if not _may_have_in_flight_clarification_receipt(row):
            continue
        ambig_tokens = _row_ambiguous_clarification_receipt_ids(row)
        known_ambiguous_receipt_tokens.update(ambig_tokens)
        row_tokens = {
            tok
            for tok in (
                _clarification_id(row),
                *_row_clarification_receipt_ids(row),
                *ambig_tokens,
            )
            if tok
        }
        for tok in row_tokens:
            clarification_token_counts[tok] = clarification_token_counts.get(tok, 0) + 1
    explicit_keeper_idx: dict[str, int] = {}
    unresolved_explicit_indices: set[int] = set()
    for ident in target_ambiguous:
        if ident[0] != 'id':
            continue
        cid = ident[1]
        matching_indices = [
            idx for idx, row in enumerate(corrections)
            if isinstance(row, dict) and _correction_queue_identity(row) == ident
        ]
        flagged_ambiguous_indices = {
            idx for idx in matching_indices
            if corrections[idx].get('ambiguous_replay_id') is True
        }
        applied_entries: list[tuple[int, str, object | None]] = []
        if isinstance(persona, dict):
            for idx in matching_indices:
                row = corrections[idx]
                if is_clarification_pending(row):
                    continue
                scope_info = _resolve_correction_item_scope(row)
                if (
                    scope_info is not None
                    and _is_correction_already_applied(
                        persona, scope_info[0], scope_info[1], cid,
                    )
                ):
                    applied_entries.append((idx, scope_info[0], scope_info[1]))
        clarification_candidates: list[tuple[float, int]] = []
        for idx in matching_indices:
            row = corrections[idx]
            if is_clarification_pending(row):
                marked_ts = _parse_clarification_ts(
                    row.get('clarification_marked_at')
                    or row.get('queued_at')
                    or row.get('created_at')
                )
                clarification_candidates.append(
                    (marked_ts if marked_ts is not None else 0.0, idx)
                )
        if flagged_ambiguous_indices:
            # Protect only rows already flagged as ambiguous or whose own
            # (section, scope) actually carries cid in persona; rows in other
            # sections/scopes that cannot match the old marker still receive a
            # fresh unique ID so they are never permanently blocked.
            unresolved_explicit_indices.update(flagged_ambiguous_indices)
            unresolved_explicit_indices.update(idx for idx, _, _ in applied_entries)
        elif len(applied_entries) == 1:
            # Exactly one non-clarification row's scope carries this committed
            # ID (whether normal or pending_settle_sync): keep it on that row
            # while any reassigned clarification sibling preserves the old ID
            # in clarification_receipt_id.
            explicit_keeper_idx[cid] = applied_entries[0][0]
        elif len(applied_entries) > 1:
            # Multiple non-clarification rows match a committed marker in
            # persona: wording in persona or version_history cannot reliably
            # prove ownership across rewrites or inherited IDs. Fail closed on
            # the colliding applied rows while siblings in unaffected
            # sections/scopes still receive fresh unique IDs.
            unresolved_explicit_indices.update(idx for idx, _, _ in applied_entries)
        elif (
            clarification_token_counts.get(cid, 0) > 1
            or cid in known_ambiguous_receipt_tokens
        ):
            # Multiple clarification/reopened rows share this token (live ID or
            # receipt alias): rotate every colliding row to a fresh unique ID
            # while keeping the shared old ID only in
            # ambiguous_clarification_receipt_ids so future issuances match a
            # single row and late receipts remain cooldown-only even after prunes.
            pass
        elif clarification_candidates:
            # Exactly one needs_confirm row claims this token across the whole
            # queue: keep the original ID on it so both in-flight and future
            # receipts map uniquely.
            clarification_candidates.sort()
            explicit_keeper_idx[cid] = clarification_candidates[0][1]
        elif matching_indices:
            explicit_keeper_idx[cid] = matching_indices[0]
    changed = False

    def _mint_unique_cid(
        preferred: str = '', *, allow_self_owned: bool = False,
    ) -> str:
        candidate = preferred.strip()
        if candidate and (
            candidate not in used_cid_row_counts
            or (allow_self_owned and used_cid_row_counts.get(candidate, 0) == 1)
        ):
            used_cid_row_counts[candidate] = used_cid_row_counts.get(candidate, 0) + 1
            return candidate
        while True:
            fresh = uuid.uuid4().hex
            if fresh not in used_cid_row_counts:
                used_cid_row_counts[fresh] = 1
                return fresh

    for idx, row in enumerate(corrections):
        if not isinstance(row, dict):
            continue
        identity = _correction_queue_identity(row)
        if (
            identity not in target_ambiguous
            or idx in unresolved_explicit_indices
            or row.get('ambiguous_replay_id') is True
        ):
            continue
        if identity[0] == 'legacy':
            receipt_candidate = (
                str(row.get('id') or '').strip()
                if _may_have_in_flight_clarification_receipt(row) else ''
            )
            receipt_is_ambiguous = bool(
                receipt_candidate
                and (
                    clarification_token_counts.get(receipt_candidate, 0) > 1
                    or receipt_candidate in known_ambiguous_receipt_tokens
                )
            )
            scope_info = (
                _resolve_correction_item_scope(row)
                if receipt_candidate and isinstance(persona, dict) else None
            )
            receipt_marked = bool(
                scope_info is not None
                and _is_correction_already_applied(
                    persona, scope_info[0], scope_info[1], receipt_candidate,
                )
            )
            preferred_legacy = (
                receipt_candidate
                if receipt_candidate and not receipt_is_ambiguous and not receipt_marked
                else ''
            )
            minted_cid = _mint_unique_cid(
                preferred_legacy, allow_self_owned=bool(preferred_legacy),
            )
            if receipt_candidate and minted_cid != receipt_candidate:
                _add_clarification_receipt_id(
                    row, receipt_candidate, ambiguous=receipt_is_ambiguous,
                )
            row['correction_id'] = minted_cid
            changed = True
        else:
            existing_cid = identity[1]
            if idx != explicit_keeper_idx.get(existing_cid):
                if _may_have_in_flight_clarification_receipt(row):
                    existing_is_ambiguous = (
                        clarification_token_counts.get(existing_cid, 0) > 1
                        or existing_cid in known_ambiguous_receipt_tokens
                    )
                    _add_clarification_receipt_id(
                        row, existing_cid, ambiguous=existing_is_ambiguous,
                    )
                row['correction_id'] = _mint_unique_cid()
                changed = True
    # Also persist ambiguity onto any sibling clarification/reopened row that
    # matches a colliding token via its live ID (including legacy ``id`` without
    # ``correction_id``) or via a receipt alias. Only rotate live IDs on
    # ``needs_confirm`` rows so future clarification issuances match uniquely
    # without breaking committed replay IDs on already-reopened rows.
    for row in corrections:
        if not _may_have_in_flight_clarification_receipt(row):
            continue
        existing_ambig = set(_row_ambiguous_clarification_receipt_ids(row))
        live_cid = _clarification_id(row)
        if (
            live_cid
            and (
                clarification_token_counts.get(live_cid, 0) > 1
                or live_cid in known_ambiguous_receipt_tokens
            )
        ):
            if live_cid not in existing_ambig:
                _add_clarification_receipt_id(row, live_cid, ambiguous=True)
                existing_ambig.add(live_cid)
                changed = True
            if is_clarification_pending(row):
                row['correction_id'] = _mint_unique_cid()
                changed = True
        for alias in _row_clarification_receipt_ids(row):
            if (
                (
                    clarification_token_counts.get(alias, 0) > 1
                    or alias in known_ambiguous_receipt_tokens
                )
                and alias not in existing_ambig
            ):
                _add_clarification_receipt_id(row, alias, ambiguous=True)
                existing_ambig.add(alias)
                changed = True
    return changed


def _record_applied_cid(
    entry_obj: dict,
    target_cid: str,
    *,
    inherited_cids: list[str] | tuple[str, ...] = (),
    protected_cids: set[str] | frozenset[str] = frozenset(),
) -> None:
    """Record target and inherited correction IDs without evicting protected tokens."""
    existing_ids = _applied_cids(entry_obj)
    inherited = [
        str(x) for x in inherited_cids
        if isinstance(x, str) and x
    ]
    if not target_cid and not inherited:
        return

    # Place inherited history from superseded entries ahead of the survivor's
    # own IDs, keeping each deduplicated ID at its newest position.
    combined: list[str] = []
    tail = [target_cid] if target_cid else []
    for cid in (*inherited, *existing_ids, *tail):
        if not cid:
            continue
        if cid in combined:
            combined.remove(cid)
        combined.append(cid)

    protected = set(protected_cids)
    if target_cid:
        protected.add(target_cid)
    if protected:
        history_ids = [c for c in combined if c not in protected]
        protected_order = [c for c in combined if c in protected]
        history_budget = max(0, _MAX_APPLIED_CORRECTION_IDS - len(protected_order))
        combined = (
            history_ids[-history_budget:] if history_budget else []
        ) + protected_order
    elif len(combined) > _MAX_APPLIED_CORRECTION_IDS:
        combined = combined[-_MAX_APPLIED_CORRECTION_IDS:]

    entry_obj["applied_correction_ids"] = combined
    if target_cid:
        entry_obj["applied_correction_id"] = target_cid
    elif not entry_obj.get("applied_correction_id") and combined:
        entry_obj["applied_correction_id"] = combined[-1]

_LEGACY_CORRECTION_IDENTITY_FIELDS = (
    'created_at', 'entity', 'old_text', 'new_text',
    'subject_kind', 'subject_id', 'scope',
    'old_speaker_id', 'old_speaker_trust',
    'old_speaker_provenance_mixed',
    'new_speaker_id', 'new_speaker_trust',
    'new_speaker_provenance_mixed',
    'new_event_when_raw', 'new_event_start_at', 'new_event_end_at',
)


def _correction_queue_identity(item: dict) -> tuple[str, ...] | None:
    """Return a stable row identity, including a legacy-schema fallback."""
    if not isinstance(item, dict):
        return None
    correction_id = str(item.get('correction_id') or '').strip()
    if correction_id:
        return ('id', correction_id)
    return ('legacy', *(
        repr(item.get(field)) for field in _LEGACY_CORRECTION_IDENTITY_FIELDS
    ))


def _correction_replay_token(
    item: dict,
    ambiguous_identities: set[tuple[str, ...]],
) -> str:
    """Return a stable replay marker for a correction row, including unambiguous legacy rows."""
    identity = _correction_queue_identity(item)
    if identity is None or identity in ambiguous_identities:
        return ''
    cid = str(item.get('correction_id') or '').strip()
    if cid:
        return cid
    digest = hashlib.sha256(
        '\x1f'.join(identity).encode('utf-8')
    ).hexdigest()[:24]
    return f'legacy_cid_{digest}'


def _correction_prompt_trust_band(item: dict, side: str) -> str:
    """Return exactly the provenance band exposed to the summary (memory) model."""
    from memory.speaker_trust import trust_band

    if item.get(f'{side}_speaker_provenance_mixed') is True:
        return 'unknown'
    return trust_band(item.get(f'{side}_speaker_trust'))


def _correction_prompt_trust_signature(item: dict) -> tuple[str, str]:
    """Capture the prompt-visible provenance used to choose an action."""
    return (
        _correction_prompt_trust_band(item, 'old'),
        _correction_prompt_trust_band(item, 'new'),
    )


def _normalized_correction_trust(value) -> float | None:
    """Normalize finite numeric provenance without inventing unknown trust."""
    from memory.speaker_trust import finite_trust_score, normalize_trust

    score = finite_trust_score(value)
    return normalize_trust(score) if score is not None else None


def _queued_new_event_fields(provenance: dict | None) -> dict:
    """Keep an explicit new-observation window through deferred resolution."""
    if not isinstance(provenance, dict):
        return {}
    from memory.temporal import explicit_event_window

    start, end = explicit_event_window(provenance)
    if start is None and end is None:
        return {}
    return {
        'new_event_when_raw': deepcopy(provenance.get('event_when_raw')),
        'new_event_start_at': start,
        'new_event_end_at': end,
    }


def _queued_event_entry(item: dict) -> dict:
    """Expose a queued observation using the persisted temporal schema."""
    return {
        'event_when_raw': item.get('new_event_when_raw'),
        'event_start_at': item.get('new_event_start_at'),
        'event_end_at': item.get('new_event_end_at'),
    }


def _has_distinct_correction_event_windows(old_entry: dict, item: dict) -> bool:
    """Return True when trust would collapse different event contexts."""
    from memory.temporal import explicit_event_window

    old_window = explicit_event_window(old_entry)
    new_window = explicit_event_window(_queued_event_entry(item))
    return old_window != new_window and any((*old_window, *new_window))


def _merged_correction_event_fields(existing: dict, item: dict) -> dict:
    """Union explicit old/new windows for a model-selected correction merge."""
    from memory.temporal import explicit_event_window, to_naive_local

    queued_entry = _queued_event_entry(item)
    old_window = explicit_event_window(existing)
    new_window = explicit_event_window(queued_entry)
    explicit_windows = [
        window for window in (old_window, new_window)
        if any(boundary is not None for boundary in window)
    ]
    if not explicit_windows:
        return {}

    def _boundary_key(value: str) -> datetime:
        parsed = datetime.fromisoformat(value.replace('Z', '+00:00'))
        return to_naive_local(parsed)

    starts = [start for start, _end in explicit_windows if start]
    ends = [end for _start, end in explicit_windows]
    return {
        'event_when_raw': deepcopy(
            queued_entry.get('event_when_raw')
            if any(new_window) else existing.get('event_when_raw')
        ),
        'event_start_at': min(starts, key=_boundary_key) if starts else None,
        'event_end_at': (
            None
            if any(end is None for end in ends)
            else max(ends, key=_boundary_key)
        ),
    }


def _detect_correction_prompt_language(
    pairs: list[tuple[int, dict]],
    *,
    ui_language: str | None = None,
) -> str:
    """Detect the prompt locale from correction values, excluding UI labels."""
    from utils.language_utils import (
        detect_prompt_language_with_ascii_fallback,
        get_global_language_full,
    )

    raw_text = "\n".join(str(item.get('new_text') or '') for _, item in pairs)
    return detect_prompt_language_with_ascii_fallback(
        raw_text,
        ui_language=ui_language or get_global_language_full(),
    )


_REFLECTION_SOURCE_ALIASES = frozenset({'reflection', 'reflection_time_driven'})


def _canonical_source_name(source: str | None) -> str:
    src = str(source or '').strip() or 'unknown'
    if src in _REFLECTION_SOURCE_ALIASES:
        return 'reflection'
    return src


def _source_key_lookup_candidates(source_key: str) -> tuple[str, ...]:
    """Return canonical source key plus legacy reflection source-label aliases for the same ID."""
    if ':' not in source_key:
        return (source_key,)
    src, sid = source_key.split(':', 1)
    if src in _REFLECTION_SOURCE_ALIASES and sid:
        return tuple(
            dict.fromkeys(
                [f"reflection:{sid}", source_key, *(f"{alias}:{sid}" for alias in sorted(_REFLECTION_SOURCE_ALIASES))]
            )
        )
    return (source_key,)


def _confirmed_at_is_newer(candidate: str, baseline: str) -> bool:
    """Return True only when ``candidate`` represents a strictly newer confirmation time."""
    cand = str(candidate or '').strip()
    base = str(baseline or '').strip()
    if not cand or cand == base:
        return False
    if not base:
        return True
    cand_ts = _parse_clarification_ts(cand)
    base_ts = _parse_clarification_ts(base)
    if cand_ts is not None and base_ts is not None:
        return cand_ts > base_ts
    return cand > base


def _merge_watermark_dict(base: dict | None, incoming: dict | None) -> dict:
    prev = base if isinstance(base, dict) else {}
    inc = incoming if isinstance(incoming, dict) else {}
    prev_c = str(prev.get('confirmed_at') or '').strip()
    inc_c = str(inc.get('confirmed_at') or '').strip()
    return {
        'ufr': max(safe_int_field(prev, 'ufr'), safe_int_field(inc, 'ufr')),
        'uc': max(safe_int_field(prev, 'uc'), safe_int_field(inc, 'uc')),
        'ufc': max(safe_int_field(prev, 'ufc'), safe_int_field(inc, 'ufc')),
        'confirmed_at': inc_c if _confirmed_at_is_newer(inc_c, prev_c) else prev_c,
    }


def _positive_evidence_state(
    source: str | None,
    source_id: str | None,
    initial_evidence: dict | None,
) -> tuple[str, dict] | None:
    """Extract monotonically positive, user-backed confirmation state for a source.

    Tracks only persisted fields that advance on genuine user confirmation or
    user-authored supporting facts (``user_fact_reinforce_count``,
    ``user_confirm_count``, ``fact_source_counts['user']``, and
    ``confirmed_at``). Deliberately excludes ``reinforcement`` /
    ``rein_last_signal_at`` (mutated by ``ignored`` feedback) and raw
    ``source_fact_ids`` / ``counted_fact_ids`` (which also record
    ``ai_disclosure`` restatements authored by the character itself).
    Reflection source aliases (``reflection`` / ``reflection_time_driven``)
    normalize to ``reflection`` so alternating labels share one watermark.
    """
    sid = str(source_id or '').strip()
    if not sid:
        return None
    src = _canonical_source_name(source)
    source_key = f"{src}:{sid}"
    if not isinstance(initial_evidence, dict):
        return source_key, {
            'ufr': 0,
            'uc': 0,
            'ufc': 0,
            'confirmed_at': '',
        }
    ufr = safe_int_field(initial_evidence, 'user_fact_reinforce_count')
    uc = safe_int_field(initial_evidence, 'user_confirm_count')
    raw_counts = initial_evidence.get('fact_source_counts')
    ufc = safe_int_field(raw_counts, 'user') if isinstance(raw_counts, dict) else 0
    confirmed_at = str(initial_evidence.get('confirmed_at') or '').strip()
    return source_key, {
        'ufr': ufr,
        'uc': uc,
        'ufc': ufc,
        'confirmed_at': confirmed_at,
    }


def _correction_evidence_token(
    source: str | None,
    source_id: str | None,
    initial_evidence: dict | None,
) -> str | None:
    """Build a stable version token from persisted user-backed confirmation fields.

    Distinguishes an idempotent retry, non-confirming signal (such as
    ``ignored`` feedback), or AI-only ``ai_disclosure`` restatement from
    genuine fresh user confirmation/reinforcement. Returns None when the
    caller did not supply an identifiable upstream ``source_id``.
    """
    extracted = _positive_evidence_state(source, source_id, initial_evidence)
    if extracted is None:
        return None
    source_key, state = extracted
    if not isinstance(initial_evidence, dict):
        return source_key
    return (
        f"{source_key}|ufr={state['ufr']}|uc={state['uc']}"
        f"|ufc={state['ufc']}|c={state['confirmed_at']}"
    )


def _row_seen_evidence_tokens(row: dict) -> list[str]:
    raw_seen = row.get('seen_evidence_tokens')
    seen_tokens = [
        str(tok) for tok in raw_seen
        if isinstance(tok, str) and tok
    ] if isinstance(raw_seen, list) else []
    prev_tok = row.get('new_evidence_token')
    if isinstance(prev_tok, str) and prev_tok and prev_tok not in seen_tokens:
        seen_tokens.append(prev_tok)
    return seen_tokens


def _source_has_new_positive_evidence(
    existing: dict,
    source: str | None,
    source_id: str | None,
    initial_evidence: dict | None,
) -> bool:
    """Return True only when the incoming source adds unseen user-backed confirmation."""
    extracted = _positive_evidence_state(source, source_id, initial_evidence)
    incoming_token = _correction_evidence_token(source, source_id, initial_evidence)
    if extracted is None or incoming_token is None:
        return True
    source_key, state = extracted
    if _canonical_source_name(source) == 'external_import' and not isinstance(initial_evidence, dict):
        # Batch/fingerprint changes on an external import file without explicit
        # positive user confirmation evidence must never reopen a waiting or
        # settled clarification into forced keep_new.
        return False
    seen_tokens = _row_seen_evidence_tokens(existing)
    if incoming_token in seen_tokens:
        return False
    watermarks = existing.get('seen_source_watermarks')
    if isinstance(watermarks, dict):
        merged_prev: dict | None = None
        for cand_key in _source_key_lookup_candidates(source_key):
            wm = watermarks.get(cand_key)
            if isinstance(wm, dict):
                merged_prev = _merge_watermark_dict(merged_prev, wm)
        if merged_prev is not None:
            prev_ufr = safe_int_field(merged_prev, 'ufr')
            prev_uc = safe_int_field(merged_prev, 'uc')
            prev_ufc = safe_int_field(merged_prev, 'ufc')
            prev_confirmed = str(merged_prev.get('confirmed_at') or '').strip()
            return bool(
                state['ufr'] > prev_ufr
                or state['uc'] > prev_uc
                or state['ufc'] > prev_ufc
                or _confirmed_at_is_newer(state['confirmed_at'], prev_confirmed)
            )
    if isinstance(initial_evidence, dict):
        return bool(
            state['ufr'] > 0
            or state['uc'] > 0
            or state['ufc'] > 0
            or state['confirmed_at']
        )
    return True


def _record_seen_positive_evidence(
    target: dict,
    source: str | None,
    source_id: str | None,
    initial_evidence: dict | None,
) -> bool:
    """Merge a source's user-backed confirmation token and monotonic watermark onto ``target``."""
    extracted = _positive_evidence_state(source, source_id, initial_evidence)
    incoming_token = _correction_evidence_token(source, source_id, initial_evidence)
    if extracted is None or incoming_token is None:
        return False
    source_key, state = extracted
    changed = False
    seen_tokens = _row_seen_evidence_tokens(target)
    if incoming_token not in seen_tokens:
        seen_tokens.append(incoming_token)
        target['seen_evidence_tokens'] = seen_tokens
        target['new_evidence_token'] = incoming_token
        changed = True
    elif target.get('seen_evidence_tokens') != seen_tokens:
        target['seen_evidence_tokens'] = seen_tokens
        changed = True

    watermarks = target.get('seen_source_watermarks')
    if not isinstance(watermarks, dict):
        watermarks = {}
    prev: dict = {}
    for cand_key in _source_key_lookup_candidates(source_key):
        wm = watermarks.get(cand_key)
        if isinstance(wm, dict):
            prev = _merge_watermark_dict(prev, wm)
    merged = _merge_watermark_dict(prev, state)
    existing_canon = watermarks.get(source_key) if isinstance(watermarks.get(source_key), dict) else None
    if existing_canon != merged or 'seen_source_watermarks' not in target:
        watermarks[source_key] = merged
        target['seen_source_watermarks'] = watermarks
        changed = True
    return changed


class CorrectionsMixin:
    @staticmethod
    def _build_correction_list(
        corrections: list[dict], old_text: str, new_text: str, entity: str,
        subject_fields: dict | None = None,
        old_speaker_provenance: dict | None = None,
        new_speaker_provenance: dict | None = None,
        new_source: str | None = None,
        new_source_id: str | None = None,
        new_initial_evidence: dict | None = None,
    ) -> list[dict] | None:
        """Returns the modified list or None if duplicate (no change needed)."""
        new_event_fields = _queued_new_event_fields(new_speaker_provenance)
        incoming_token = _correction_evidence_token(
            new_source, new_source_id, new_initial_evidence,
        )
        for existing in corrections:
            if (existing.get('old_text') == old_text
                    and existing.get('new_text') == new_text
                    and existing.get('entity') == entity
                    and existing.get('scope') == (subject_fields or {}).get('scope')
                    and all(
                        existing.get(key) == new_event_fields.get(key)
                        for key in (
                            'new_event_when_raw',
                            'new_event_start_at',
                            'new_event_end_at',
                        )
                    )):
                from memory.speaker_trust import stable_speaker_id
                changed = False
                for prefix, provenance in (
                    ('old', old_speaker_provenance),
                    ('new', new_speaker_provenance),
                ):
                    if not isinstance(provenance, dict):
                        continue
                    mixed_key = f'{prefix}_speaker_provenance_mixed'
                    if provenance.get('speaker_provenance_mixed') is True:
                        # ``speaker_entity_id`` belongs in this residual set:
                        # ``same_provenance_source`` compares entity equality
                        # BEFORE anything else, so a stale id left beside the
                        # mixed marker reads the item back as "same person".
                        for residual_key in (
                            f'{prefix}_speaker_id',
                            f'{prefix}_speaker_trust',
                            f'{prefix}_speaker_entity_id',
                        ):
                            if residual_key in existing:
                                existing.pop(residual_key)
                                changed = True
                        if existing.get(mixed_key) is not True:
                            existing[mixed_key] = True
                            changed = True
                        continue
                    speaker_id = stable_speaker_id(provenance.get('speaker_id'))
                    if speaker_id is None:
                        continue
                    if existing.get(mixed_key) is True:
                        continue
                    raw_trust = provenance.get('speaker_trust')
                    trust = _normalized_correction_trust(raw_trust)
                    current_id = existing.get(f'{prefix}_speaker_id')
                    raw_current_trust = existing.get(f'{prefix}_speaker_trust')
                    current_trust = _normalized_correction_trust(
                        raw_current_trust
                    )
                    queued_entity = str(
                        provenance.get('speaker_entity_id') or ''
                    ).strip()
                    if (
                        queued_entity
                        and not existing.get(f'{prefix}_speaker_entity_id')
                    ):
                        # Backfill on a repeat hit: a queue row outlives many
                        # retries, and without this an item first queued before
                        # the account was registered never gains the offline
                        # same-person evidence.
                        existing[f'{prefix}_speaker_entity_id'] = queued_entity
                        changed = True
                    if current_id is None:
                        existing[f'{prefix}_speaker_id'] = speaker_id
                        changed = True
                    elif stable_speaker_id(current_id) != speaker_id:
                        # Same rule as the branch above — clearing two of the
                        # three provenance keys is what leaves the stale
                        # entity id behind.
                        existing.pop(f'{prefix}_speaker_id', None)
                        existing.pop(f'{prefix}_speaker_trust', None)
                        existing.pop(f'{prefix}_speaker_entity_id', None)
                        existing[mixed_key] = True
                        changed = True
                        continue
                    if current_trust is None and trust is not None:
                        existing[f'{prefix}_speaker_trust'] = trust
                        changed = True
                    elif trust is not None and current_trust is not None:
                        conservative = min(current_trust, trust)
                        if conservative != current_trust:
                            existing[f'{prefix}_speaker_trust'] = conservative
                            changed = True
                was_pending_settle_sync = is_pending_settle_sync(existing)
                if is_clarification_pending(existing) or was_pending_settle_sync:
                    # An idempotent background retry or non-confirming signal
                    # (such as ``ignored`` feedback lowering reinforcement) must
                    # NOT reopen a pending clarification or settle-sync row into forced keep_new.
                    if not _source_has_new_positive_evidence(
                        existing, new_source, new_source_id, new_initial_evidence,
                    ):
                        return corrections if changed else None
                    # Genuine fresh positive confirmation arrived for this queued
                    # pair: advance its watermark, reopen for arbitration so the
                    # user's answer can apply, and flag it so arbitration does
                    # not bounce it straight back into needs_confirm.
                    _record_seen_positive_evidence(
                        existing, new_source, new_source_id, new_initial_evidence,
                    )
                    if was_pending_settle_sync:
                        # The prior correction_id was already stamped onto the
                        # kept persona entry before sidecar sync failed. Before
                        # minting a fresh replay identity for this reopened row,
                        # mark any same-scope non-clarification sibling sharing
                        # that old ID as ambiguous so it cannot later appear as
                        # the sole owner of the stamp during pre-LLM replay.
                        old_settle_cid = str(existing.get('correction_id') or '').strip()
                        old_legacy_ident = (
                            None if old_settle_cid else _correction_queue_identity(existing)
                        )
                        existing_scope = _resolve_correction_item_scope(existing)
                        if (old_settle_cid or old_legacy_ident is not None) and existing_scope is not None:
                            existing_bucket = (
                                existing_scope[0],
                                _handled_scope_bucket_key(existing_scope[1]),
                            )
                            for sibling in corrections:
                                if (
                                    sibling is existing
                                    or not isinstance(sibling, dict)
                                    or is_clarification_pending(sibling)
                                ):
                                    continue
                                if old_settle_cid:
                                    if str(sibling.get('correction_id') or '').strip() != old_settle_cid:
                                        continue
                                elif _correction_queue_identity(sibling) != old_legacy_ident:
                                    continue
                                sib_scope = _resolve_correction_item_scope(sibling)
                                if (
                                    sib_scope is not None
                                    and (sib_scope[0], _handled_scope_bucket_key(sib_scope[1])) == existing_bucket
                                ):
                                    sibling['ambiguous_replay_id'] = True
                        if _may_have_in_flight_clarification_receipt(existing):
                            old_clr_cid = _clarification_id(existing)
                            other_indices = [
                                sib_idx for sib_idx, sib in enumerate(corrections)
                                if sib is not existing
                            ]
                            other_rows = [corrections[sib_idx] for sib_idx in other_indices]
                            if other_rows:
                                _preserve_pruned_clarification_ambiguity([existing], other_rows)
                                for sib_idx, updated_sib in zip(other_indices, other_rows):
                                    corrections[sib_idx] = updated_sib
                            if old_clr_cid:
                                old_shared = (
                                    old_clr_cid in _row_ambiguous_clarification_receipt_ids(existing)
                                    or any(
                                        _may_have_in_flight_clarification_receipt(sib)
                                        and old_clr_cid in (
                                            _clarification_id(sib),
                                            *_row_clarification_receipt_ids(sib),
                                            *_row_ambiguous_clarification_receipt_ids(sib),
                                        )
                                        for sib in other_rows
                                    )
                                )
                                _add_clarification_receipt_id(
                                    existing, old_clr_cid, ambiguous=old_shared,
                                )
                        used_cids = {
                            tok
                            for row in corrections
                            if isinstance(row, dict)
                            for tok in (
                                str(row.get('correction_id') or '').strip(),
                                str(row.get('id') or '').strip(),
                                *_row_clarification_receipt_ids(row),
                                *_row_ambiguous_clarification_receipt_ids(row),
                            )
                            if tok
                        }
                        while True:
                            fresh_cid = uuid.uuid4().hex
                            if fresh_cid not in used_cids:
                                existing['correction_id'] = fresh_cid
                                break
                        # The fresh UUID is distinct from old_settle_cid, so any
                        # prior ambiguous_replay_id flag belonged solely to the
                        # rotated-out ID; siblings still holding old_settle_cid
                        # retain their own ambiguous_replay_id protection.
                        existing.pop('ambiguous_replay_id', None)
                    for clr_key in (
                        'status',
                        'clarification_marked_at',
                        'clarification_ask_count',
                        'clarification_last_surfaced_at',
                        'clarification_last_counted_at',
                    ):
                        existing.pop(clr_key, None)
                    existing['resolve_attempts'] = 0
                    existing['clarification_reopened'] = True
                    existing['reopened_at'] = datetime.now().isoformat()
                    changed = True
                elif incoming_token is not None:
                    has_fresh_positive = _source_has_new_positive_evidence(
                        existing, new_source, new_source_id, new_initial_evidence,
                    )
                    if _record_seen_positive_evidence(
                        existing, new_source, new_source_id, new_initial_evidence,
                    ):
                        changed = True
                    if has_fresh_positive:
                        existing['clarification_evidence_rev'] = (
                            safe_int_field(existing, 'clarification_evidence_rev') + 1
                        )
                        changed = True
                return corrections if changed else None
        item = {
            'old_text': old_text,
            'new_text': new_text,
            'entity': entity,
            'created_at': datetime.now().isoformat(),
            'correction_id': uuid.uuid4().hex,
        }
        if incoming_token is not None:
            _record_seen_positive_evidence(
                item, new_source, new_source_id, new_initial_evidence,
            )
        if subject_fields:
            # scoped correction includes the full subject stamp: the section key does not include scope,
            # and both domain-specific resolution and apply-boundary checks need it.
            item.update(subject_fields)
        item.update(new_event_fields)
        from memory.speaker_trust import stable_speaker_id
        for prefix, provenance in (
            ('old', old_speaker_provenance),
            ('new', new_speaker_provenance),
        ):
            if not isinstance(provenance, dict):
                continue
            if provenance.get('speaker_provenance_mixed') is True:
                item[f'{prefix}_speaker_provenance_mixed'] = True
                continue
            speaker_id = stable_speaker_id(provenance.get('speaker_id'))
            if speaker_id is not None:
                item[f'{prefix}_speaker_id'] = speaker_id
                # Carried so the same-person guard below still works when the
                # pool cannot answer (unreadable file), where a live lookup
                # returns "unknown" and would let one person's two accounts
                # arbitrate against each other. NOT part of
                # `_LEGACY_CORRECTION_IDENTITY_FIELDS`, so queue-row identity
                # and dedup are unchanged.
                entity_id = str(
                    provenance.get('speaker_entity_id') or ''
                ).strip()
                if entity_id:
                    item[f'{prefix}_speaker_entity_id'] = entity_id
                raw_trust = provenance.get('speaker_trust')
                trust = _normalized_correction_trust(raw_trust)
                if trust is not None:
                    item[f'{prefix}_speaker_trust'] = trust
        corrections.append(item)
        return corrections

    def _queue_correction(
        self, name: str, old_text: str, new_text: str, entity: str,
        subject_fields: dict | None = None,
        old_speaker_provenance: dict | None = None,
        new_speaker_provenance: dict | None = None,
        new_source: str | None = None,
        new_source_id: str | None = None,
        new_initial_evidence: dict | None = None,
    ) -> None:
        scope_key = (subject_fields or {}).get('scope')
        new_event_fields = _queued_new_event_fields(new_speaker_provenance)
        settled_state = self._check_settled_clarification_source(
            name,
            entity=entity,
            scope=scope_key,
            old_text=old_text,
            new_text=new_text,
            source=new_source,
            source_id=new_source_id,
            initial_evidence=new_initial_evidence,
            event_fields=new_event_fields,
        )
        if settled_state == 'skip':
            return
        corrections = self.load_pending_corrections(name)
        max_valid_prior = time.time() + 60.0
        latest_prior_asked, latest_prior_pass = _collect_prior_clarification_cooldowns(
            corrections, max_valid=max_valid_prior,
        )
        updated = self._build_correction_list(
            corrections, old_text, new_text, entity, subject_fields,
            old_speaker_provenance, new_speaker_provenance,
            new_source=new_source,
            new_source_id=new_source_id,
            new_initial_evidence=new_initial_evidence,
        )
        if updated is None:
            return
        if settled_state == 'reopened':
            for row in updated:
                if (
                    row.get('old_text') == old_text
                    and row.get('new_text') == new_text
                    and row.get('entity') == entity
                    and row.get('scope') == scope_key
                    and all(
                        row.get(key) == new_event_fields.get(key)
                        for key in (
                            'new_event_when_raw',
                            'new_event_start_at',
                            'new_event_end_at',
                        )
                    )
                    and not is_clarification_pending(row)
                    and not is_pending_settle_sync(row)
                ):
                    row['clarification_reopened'] = True
                    row['reopened_at'] = datetime.now().isoformat()
        fallback_asked: float | None = None
        if latest_prior_asked is not None and not self._write_clarification_cooldown_at_sync(
            name, latest_prior_asked, field='last_surfaced_at',
        ):
            fallback_asked = latest_prior_asked
        fallback_pass: float | None = None
        if latest_prior_pass is not None and not self._write_clarification_cooldown_at_sync(
            name, latest_prior_pass, field='last_pass_at',
        ):
            fallback_pass = latest_prior_pass
        _apply_reopen_cooldown_fallback(
            updated,
            latest_asked=fallback_asked,
            latest_pass=fallback_pass,
            max_valid=max_valid_prior,
        )
        assert_cloudsave_writable(
            self._config_manager,
            operation="save",
            target=f"memory/{name}/persona_corrections.json",
        )
        atomic_write_json(self._corrections_path(name), updated, indent=2, ensure_ascii=False)
        if settled_state == 'reopened':
            self._advance_settled_clarification_source_sync(
                name,
                entity=entity,
                scope=scope_key,
                old_text=old_text,
                new_text=new_text,
                source=new_source,
                source_id=new_source_id,
                initial_evidence=new_initial_evidence,
                event_fields=new_event_fields,
            )
        logger.info(f"[Persona] {name}: 发现潜在矛盾，加入审视队列")

    async def _aqueue_correction(
        self, name: str, old_text: str, new_text: str, entity: str,
        subject_fields: dict | None = None,
        old_speaker_provenance: dict | None = None,
        new_speaker_provenance: dict | None = None,
        new_source: str | None = None,
        new_source_id: str | None = None,
        new_initial_evidence: dict | None = None,
    ) -> None:
        """Public async entry — acquires the per-character lock.
        Callers already holding the lock must use _aqueue_correction_locked."""
        async with self._get_alock(name):
            await self._aqueue_correction_locked(
                name, old_text, new_text, entity, subject_fields,
                old_speaker_provenance, new_speaker_provenance,
                new_source=new_source,
                new_source_id=new_source_id,
                new_initial_evidence=new_initial_evidence,
            )

    async def _aqueue_correction_locked(
        self, name: str, old_text: str, new_text: str, entity: str,
        subject_fields: dict | None = None,
        old_speaker_provenance: dict | None = None,
        new_speaker_provenance: dict | None = None,
        new_source: str | None = None,
        new_source_id: str | None = None,
        new_initial_evidence: dict | None = None,
    ) -> None:
        """Inner body. Caller must hold self._get_alock(name).
        Used by aadd_fact which already has the lock."""
        scope_key = (subject_fields or {}).get('scope')
        new_event_fields = _queued_new_event_fields(new_speaker_provenance)
        settled_state = await asyncio.to_thread(
            self._check_settled_clarification_source,
            name,
            entity=entity,
            scope=scope_key,
            old_text=old_text,
            new_text=new_text,
            source=new_source,
            source_id=new_source_id,
            initial_evidence=new_initial_evidence,
            event_fields=new_event_fields,
        )
        if settled_state == 'skip':
            return
        corrections = await self.aload_pending_corrections(name)
        max_valid_prior = time.time() + 60.0
        latest_prior_asked, latest_prior_pass = _collect_prior_clarification_cooldowns(
            corrections, max_valid=max_valid_prior,
        )
        updated = self._build_correction_list(
            corrections, old_text, new_text, entity, subject_fields,
            old_speaker_provenance, new_speaker_provenance,
            new_source=new_source,
            new_source_id=new_source_id,
            new_initial_evidence=new_initial_evidence,
        )
        if updated is None:
            return
        if settled_state == 'reopened':
            for row in updated:
                if (
                    row.get('old_text') == old_text
                    and row.get('new_text') == new_text
                    and row.get('entity') == entity
                    and row.get('scope') == scope_key
                    and all(
                        row.get(key) == new_event_fields.get(key)
                        for key in (
                            'new_event_when_raw',
                            'new_event_start_at',
                            'new_event_end_at',
                        )
                    )
                    and not is_clarification_pending(row)
                    and not is_pending_settle_sync(row)
                ):
                    row['clarification_reopened'] = True
                    row['reopened_at'] = datetime.now().isoformat()
        fallback_asked: float | None = None
        if latest_prior_asked is not None and not await self._awrite_clarification_cooldown_at(
            name, latest_prior_asked, field='last_surfaced_at',
        ):
            fallback_asked = latest_prior_asked
        fallback_pass: float | None = None
        if latest_prior_pass is not None and not await self._awrite_clarification_cooldown_at(
            name, latest_prior_pass, field='last_pass_at',
        ):
            fallback_pass = latest_prior_pass
        _apply_reopen_cooldown_fallback(
            updated,
            latest_asked=fallback_asked,
            latest_pass=fallback_pass,
            max_valid=max_valid_prior,
        )
        assert_cloudsave_writable(
            self._config_manager,
            operation="save",
            target=f"memory/{name}/persona_corrections.json",
        )
        await atomic_write_json_async(self._corrections_path(name), updated, indent=2, ensure_ascii=False)
        if settled_state == 'reopened':
            await asyncio.to_thread(
                self._advance_settled_clarification_source_sync,
                name,
                entity=entity,
                scope=scope_key,
                old_text=old_text,
                new_text=new_text,
                source=new_source,
                source_id=new_source_id,
                initial_evidence=new_initial_evidence,
                event_fields=new_event_fields,
            )
        logger.info(f"[Persona] {name}: 发现潜在矛盾，加入审视队列")

    def load_pending_corrections(self, name: str) -> list[dict]:
        path = self._corrections_path(name)
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
                if isinstance(data, list):
                    return data
            except (json.JSONDecodeError, OSError):
                # Corrupt or concurrently replaced files are treated as an empty queue.
                return []
        return []

    async def aload_pending_corrections(self, name: str) -> list[dict]:
        path = self._corrections_path(name)
        if not await asyncio.to_thread(os.path.exists, path):
            return []
        try:
            data = await read_json_async(path)
            if isinstance(data, list):
                return data
        except (json.JSONDecodeError, OSError):
            # Corrupt or concurrently replaced files are treated as an empty queue.
            return []
        return []

    def _load_corrections_under_fence_sync(self, name: str) -> list[dict] | None:
        """Read ``persona_corrections.json`` inside the snapshot recovery fence off the event loop.

        Returns ``None`` when the queue file does not exist on disk so callers
        that mocked ``aload_pending_corrections`` are unaffected; raises
        ``LongTermMemoryRecoveryRequired`` whenever recovery is pending or the
        snapshot generation advances mid-read.
        """
        from memory.long_term_sync import consistent_view_read, require_consistent_views

        path = self._corrections_path_readonly(name)
        if not path or not os.path.exists(path):
            return None
        char_dir = os.path.dirname(path)
        require_consistent_views(char_dir)
        with consistent_view_read(path):
            return self.load_pending_corrections(name)

    async def resolve_corrections(
        self,
        name: str,
        *,
        prompt_locale_resolver=None,
    ) -> int:
        """Batch-review the contradiction queue with the summary model (single LLM call).

        Merges all pending corrections into one prompt for the summary model;
        returns the number of contradictions processed.

        C4 refactor + thinking: the LLM call runs outside the data lock. The
        data lock is only borrowed briefly before/after the LLM (load
        corrections / load persona + apply + save). The separate _resolve_alock
        serializes same-character resolve_corrections calls, preventing multiple
        entry points (IdleMaint subtask 2 and _run_post_turn_signals) from
        concurrently processing the same batch of corrections twice (especially
        keep_new, which without dedup would append duplicates).

        Why this is safe:
        - During the LLM call, aadd_fact / arecord_mentions / aapply_signal /
          aensure_persona can still take the data lock and make progress; the
          /process path no longer stalls
        - resolves are mutually exclusive (resolve_alock), preventing duplicate
          processing of the same correction batch
        - The apply phase reads a fresh persona, naturally merging with persona
          state written concurrently during the LLM call
        - The final "re-read corrections file → filter processed_keys → save"
          already protects corrections newly added during the LLM call
        """
        from config.prompts.prompts_memory import get_persona_correction_prompt

        # ── Serialized resolution (independent lock; does not contend with the data lock) ──
        async with self._get_resolve_alock(name):
            # Merge all contradictions into one prompt. PERSONA_CORRECTION_BATCH_LIMIT
            # limits the batch: the corrections queue may build up, so process only the first N entries per call
            # and handle the remainder on the next trigger.
            #
            # Liveness: filter dead-letter entries that have reached ``MEMORY_LIVENESS_MAX_ATTEMPTS``
            # (defensive — below, _abump_correction_attempts_and_dead_letter
            # removes entries from the queue when they reach the threshold, so the normal path will not leave entries with attempts ≥ MAX
            # in the queue. This is only race-condition defense + schema compatibility.)
            from config import (
                MEMORY_LIVENESS_MAX_ATTEMPTS,
                PERSONA_CORRECTION_BATCH_LIMIT,
            )
            from memory.scopes import SCOPED_PERSONA_PREFIX

            # ── Short critical section 1: fetch queue, disambiguate duplicate legacy rows, pre-check replay tokens ──
            corrections: list[dict] = []
            pairs: list[tuple[int, dict]] = []
            batch_domain = None
            pre_applied_pairs: list[tuple[int, dict]] = []
            llm_pairs: list[tuple[int, dict]] = []

            from memory.long_term_sync import (
                LongTermMemoryRecoveryRequired,
                require_consistent_views,
            )

            def _select_batch_pairs(
                rows: list[dict],
                excluded_identities: set[tuple[str, ...]] | None = None,
            ) -> tuple[list[tuple[int, dict]], object]:
                # Keep each batch within one isolation domain: all legacy private chats count as one domain (byte-for-byte compatible with
                # pre-upgrade behavior); each @subject / scoped section is a separate domain.
                # Without domain separation, memory text from different groups/private chats would appear together in one correction
                # prompt, and irreversible keep/merge decisions could be influenced by neighboring domains'
                # context (rewriting merged text could even mix up their wording). Entries outside this domain stay in
                # the queue; the next resolve trigger processes whichever domain reaches the FIFO head.
                selected: list[tuple[int, dict]] = []
                domain_selected = None
                for i, item in enumerate(rows):
                    if is_clarification_pending(item) or is_pending_settle_sync(item):
                        continue
                    if safe_int_field(item, 'resolve_attempts') >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                        continue
                    if excluded_identities:
                        item_ident = _correction_queue_identity(item)
                        if item_ident is not None and item_ident in excluded_identities:
                            continue
                    old_text = item.get('old_text', '')
                    new_text = item.get('new_text', '')
                    if old_text and new_text:
                        entity_raw = item.get('entity')
                        entity = (
                            entity_raw.strip()
                            if isinstance(entity_raw, str) else ''
                        )
                        if not entity:
                            # A malformed correction with missing/empty/non-string entity is neither legacy
                            # nor scoped: skip it for this batch and leave it queued (fail-closed,
                            # matching how scopes.py read paths handle corrupt descriptors).
                            continue
                        if entity.startswith(SCOPED_PERSONA_PREFIX):
                            # Domain = (section key, scope): custom
                            # scopes for the same kind/id are separate isolation domains and must not share a batch. Old queue entries without a
                            # scope field belong to the default scope (=key).
                            domain = (
                                entity,
                                item.get('scope')
                                or entity[len(SCOPED_PERSONA_PREFIX):],
                            )
                        else:
                            domain = '__legacy__'
                        if domain_selected is None:
                            domain_selected = domain
                        elif domain != domain_selected:
                            continue
                        selected.append((i, item))
                    if len(selected) >= PERSONA_CORRECTION_BATCH_LIMIT:
                        break
                return selected, domain_selected

            for _attempt in range(2):
                needs_settle_prune = False
                async with self._get_alock(name):
                    corrections = await self.aload_pending_corrections(name)
                    if not corrections:
                        return 0
                    if _attempt == 0 and any(is_pending_settle_sync(c) for c in corrections):
                        needs_settle_prune = True
                    else:
                        char_dir = os.path.join(str(self._config_manager.memory_dir), name)
                        excluded_identities: set[tuple[str, ...]] = set()
                        reloaded_under_fence = False
                        backfill_changed = False
                        persona_view = None
                        pre_applied_pairs = []
                        llm_pairs = []
                        while True:
                            pairs, batch_domain = _select_batch_pairs(
                                corrections, excluded_identities,
                            )
                            if not pairs:
                                break
                            # Before writing backfilled IDs, re-read the queue inside the
                            # snapshot consistency fence off the event loop so a half-recovered
                            # view is never written back to disk.
                            if not reloaded_under_fence and _has_target_ambiguous_identities(
                                corrections, {i for i, _ in pairs},
                            ):
                                reloaded_under_fence = True
                                fenced_corrections = await asyncio.to_thread(
                                    self._load_corrections_under_fence_sync, name,
                                )
                                if fenced_corrections is not None:
                                    corrections = fenced_corrections
                                    if not corrections:
                                        return 0
                                    pairs, batch_domain = _select_batch_pairs(
                                        corrections, excluded_identities,
                                    )
                                    if not pairs:
                                        break
                            # Read persona strictly under the snapshot consistency
                            # fence BEFORE any queue backfill write so a pending
                            # recovery or transient read/parse failure aborts
                            # without mutating persona_corrections.json.
                            if persona_view is None:
                                persona_view = await self._apeek_persona_strict_locked(name)
                                if persona_view is None:
                                    logger.warning(
                                        "[Persona] %s: persona unreadable; skipping correction backfill and pre-check this tick",
                                        name,
                                    )
                                    return 0
                            # Assign durable correction_id values to ambiguous duplicate
                            # rows before calling the LLM so every row in the batch
                            # carries a non-empty, unambiguous replay token.
                            if _backfill_ambiguous_correction_ids(
                                corrections,
                                {i for i, _ in pairs},
                                persona=persona_view,
                            ):
                                backfill_changed = True
                            # Pre-check replay tokens against persona before invoking
                            # the LLM so rows already committed prior to a queue-write
                            # crash are drained without a redundant model call.
                            ambiguous_precheck = _find_ambiguous_correction_identities(
                                corrections
                            )
                            newly_excluded = {
                                item_ident
                                for _, item in pairs
                                if (item_ident := _correction_queue_identity(item)) is not None
                                and item_ident in ambiguous_precheck
                            }
                            if newly_excluded:
                                # Unresolvably ambiguous duplicate explicit IDs
                                # cannot safely be mapped by queue order; exclude
                                # them and re-select so they stay untouched without
                                # starving same-scope or later-scope rows.
                                excluded_identities.update(newly_excluded)
                                continue
                            pre_applied_pairs = []
                            llm_pairs = []
                            for idx, item in pairs:
                                replay_cid = _correction_replay_token(
                                    item, ambiguous_precheck,
                                )
                                scope_info = (
                                    _resolve_correction_item_scope(item)
                                    if replay_cid else None
                                )
                                if (
                                    replay_cid
                                    and scope_info is not None
                                    and _is_correction_already_applied(
                                        persona_view, scope_info[0], scope_info[1], replay_cid,
                                    )
                                ):
                                    pre_applied_pairs.append((idx, item))
                                else:
                                    llm_pairs.append((idx, item))
                            break
                        if backfill_changed:
                            await asyncio.to_thread(require_consistent_views, char_dir)
                            assert_cloudsave_writable(
                                self._config_manager,
                                operation="save",
                                target=f"memory/{name}/persona_corrections.json",
                            )
                            await await_retirement(
                                atomic_write_json_async(
                                    self._corrections_path(name),
                                    corrections,
                                    indent=2,
                                    ensure_ascii=False,
                                )
                            )
                        if not pre_applied_pairs and not llm_pairs:
                            return 0
                if needs_settle_prune:
                    await self.aprune_settled_clarifications(name)
                    continue
                break

            if not pre_applied_pairs and not llm_pairs:
                return 0
            pre_applied_indices = {i for i, _ in pre_applied_pairs}
            if not llm_pairs:
                return await self._apply_correction_results(
                    name,
                    corrections,
                    set(),
                    [],
                    refresh_pending=True,
                    pre_applied_indices=pre_applied_indices,
                )

            prompt_ui_language = None
            if prompt_locale_resolver is not None and batch_domain != '__legacy__':
                from memory.scopes import MemoryScopeError, MemorySubject

                section_key, subject_scope = batch_domain
                subject_key = section_key[len(SCOPED_PERSONA_PREFIX):]
                subject_kind, separator, subject_id = subject_key.partition(':')
                if separator:
                    try:
                        batch_subject = MemorySubject.create(
                            subject_kind,
                            subject_id,
                            scope=subject_scope,
                        )
                    except MemoryScopeError:
                        batch_subject = None
                    if batch_subject is not None:
                        try:
                            prompt_ui_language = await prompt_locale_resolver(
                                batch_subject
                            )
                        except Exception as exc:  # noqa: BLE001
                            logger.warning(
                                "[PersonaCorrection] %s: scoped prompt locale "
                                "解析失败，回退到当前 locale: %s",
                                name,
                                exc,
                            )
            # Only consume global indexes that were "sent in this batch's prompt" — the LLM may occasionally return a valid global index
            # that was not in this batch's prompt (e.g. hallucinating an index from a future batch); without this guard, it would wrongly modify
            # corrections that were not reviewed and consume queue data
            # incorrectly.
            from config import (
                MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                PERSONA_MERGE_POOL_MAX_TOKENS,
            )
            from config.prompts.prompts_memory import (
                get_persona_correction_pair_labels,
            )

            prompt_language = _detect_correction_prompt_language(
                llm_pairs,
                ui_language=prompt_ui_language,
            )
            old_label, new_label = get_persona_correction_pair_labels(
                prompt_language
            )
            llm_pairs, kept_lines, truncated_indices = await asyncio.to_thread(
                _pack_correction_pair_lines,
                llm_pairs,
                old_label=old_label,
                new_label=new_label,
                max_tokens=PERSONA_MERGE_POOL_MAX_TOKENS,
            )
            allowed_indices = {i for i, _ in llm_pairs}
            from utils.prompt_fence import fence_safe

            batch_text = fence_safe("\n".join(kept_lines))
            prompt = get_persona_correction_prompt(prompt_language).format(
                pairs=batch_text,
                count=len(llm_pairs),
            )

            # ── LLM (unlocked) ──
            try:
                from utils.token_tracker import set_call_type
                from memory.thinking_llm import ainvoke_thinking
                set_call_type("memory_correction")
                api_config = await self._config_manager.aget_model_api_config('memory')
                # timeout: see MEMORY_LLM_HARD_TIMEOUT_SECONDS (upstream forwarding
                # hard cap is 120s, so this must be ≤110). Batch decisions (keep_old /
                # keep_new / keep_both / merge + rewrite merged_text) deserve full
                # thinking because the outcome is irreversible (persona pollution). The LLM runs outside the data
                # lock, avoiding blocking arecord_mentions / on the /process path.
                # aapply_signal。
                # There is no business retry here; one attempt is terminal. Explicitly enable thinking; budget and fallback are in
                # memory.thinking_llm。
                resp, _ = await ainvoke_thinking(
                    api_config, prompt,
                    timeout=MEMORY_LLM_HARD_TIMEOUT_SECONDS,
                    call_label=f"{name} memory_correction",
                )
                raw = resp.content
                if raw.startswith("```"):
                    raw = raw.replace("```json", "").replace("```", "").strip()
                results = robust_json_loads(raw)
                if not isinstance(results, list):
                    results = [results]
            except Exception as e:
                logger.warning(f"[Persona] {name}: summary model 调用失败: {e}")
                # Liveness fallback: bump resolve_attempts for this batch's corrections;
                # move entries that reach MEMORY_LIVENESS_MAX_ATTEMPTS to the dead-letter queue.
                # Otherwise the same queue-head entry with (old_text, new_text) is sent into the same prompt on every resolve
                # tick, and the LLM keeps failing, permanently blocking later corrections
                # (e.g. safety filter, oversized prompt token limit, or payload that can never be parsed,
                # etc.).
                await self._abump_correction_attempts_and_dead_letter(
                    name, [item for _, item in llm_pairs],
                )
                if pre_applied_indices:
                    try:
                        return await self._apply_correction_results(
                            name,
                            corrections,
                            set(),
                            [],
                            refresh_pending=True,
                            pre_applied_indices=pre_applied_indices,
                        )
                    except LongTermMemoryRecoveryRequired:
                        raise
                    except Exception as drain_exc:  # noqa: BLE001
                        logger.warning(
                            "[Persona] %s: pre-applied correction drain skipped after LLM error: %s",
                            name, type(drain_exc).__name__,
                        )
                return 0

            # ── Short critical section 2: load fresh persona + apply + save ──
            stale_prompt_indices: set[int] = set()
            llm_resolved_indices: set[int] = set()
            resolved = await self._apply_correction_results(
                name, corrections, allowed_indices, results,
                refresh_pending=True,
                stale_prompt_indices=stale_prompt_indices,
                truncated_indices=truncated_indices,
                pre_applied_indices=pre_applied_indices,
                llm_resolved_indices=llm_resolved_indices,
            )
            # Symmetric with fact_dedup: the LLM returned a list, but ``_apply_correction_results_locked``
            # consumed no LLM-reviewed corrections (all invalid indexes / all unknown actions),
            # leaving them unchanged → the same N queue-head entries feed the same prompt next tick
            # → still 0 resolved → permanent deadlock. Count one attempt.
            if not llm_resolved_indices:
                attempted_items = [
                    item for idx, item in llm_pairs
                    if idx not in stale_prompt_indices
                ]
                if not attempted_items:
                    logger.info(
                        f"[Persona] {name}: correction provenance changed "
                        f"while the model was running; left batch queued"
                    )
                    return resolved
                logger.warning(
                    f"[Persona] {name}: summary model 输出 {len(results)} "
                    f"条 action 全部无效（invalid index / unknown action），"
                    f"batch 0 条 correction 消费，按 attempt 失败计"
                )
                await self._abump_correction_attempts_and_dead_letter(
                    name, attempted_items,
                )
            return resolved

    async def _apply_correction_results(
        self,
        name: str,
        corrections: list[dict],
        allowed_indices: set,
        results: list,
        *,
        refresh_pending: bool = False,
        stale_prompt_indices: set[int] | None = None,
        truncated_indices: set[int] | None = None,
        pre_applied_indices: set[int] | None = None,
        llm_resolved_indices: set[int] | None = None,
    ) -> int:
        """The post-LLM apply phase of resolve_corrections. Runs inside the data lock."""
        async with self._get_alock(name):
            persona = await self._aensure_persona_locked(name)
            fresh_corrections = (
                await self.aload_pending_corrections(name)
                if refresh_pending else None
            )
            return await self._apply_correction_results_locked(
                name, persona, corrections, allowed_indices, results,
                fresh_corrections=fresh_corrections,
                stale_prompt_indices=stale_prompt_indices,
                truncated_indices=truncated_indices,
                pre_applied_indices=pre_applied_indices,
                llm_resolved_indices=llm_resolved_indices,
            )

    async def _apply_correction_results_locked(
        self,
        name: str,
        persona: dict,
        corrections: list[dict],
        allowed_indices: set,
        results: list,
        *,
        fresh_corrections: list[dict] | None = None,
        stale_prompt_indices: set[int] | None = None,
        truncated_indices: set[int] | None = None,
        pre_applied_indices: set[int] | None = None,
        llm_resolved_indices: set[int] | None = None,
    ) -> int:
        """Apply implementation for when the data lock is already held."""
        resolved = 0
        resolved_indices: set[int] = set()
        clarification_indices: set[int] = set()
        concurrently_reopened_indices: set[int] = set()
        prompt_evidence_rev_by_idx: dict[int, int] = {}
        persona_mutated = False
        replaced_old_entries: dict[
            tuple[str, tuple[str, str, str] | None, str], dict
        ] = {}

        def _redirect_replaced_entries(old_ids: set[int], new_entry: object) -> None:
            if not isinstance(new_entry, dict) or not old_ids:
                return
            for key, tracked in list(replaced_old_entries.items()):
                if id(tracked) in old_ids:
                    replaced_old_entries[key] = new_entry

        batch_recorded_cids: set[str] = set()

        def _stamp_applied_cid(
            entry_obj: dict,
            cid: str,
            *,
            inherited: list[str] | tuple[str, ...] = (),
        ) -> None:
            if cid:
                batch_recorded_cids.add(cid)
            _record_applied_cid(
                entry_obj,
                cid,
                inherited_cids=inherited,
                protected_cids=batch_recorded_cids,
            )
        fresh_by_identity = None
        ambiguous_fresh_identities: set[tuple[str, ...]] = set()
        if fresh_corrections is not None:
            fresh_by_identity = {}
            for fresh_item in fresh_corrections:
                identity = _correction_queue_identity(fresh_item)
                if identity is None:
                    continue
                if identity in fresh_by_identity:
                    ambiguous_fresh_identities.add(identity)
                    continue
                fresh_by_identity[identity] = fresh_item
        ambiguous_batch_identities = _find_ambiguous_correction_identities(
            corrections,
        )
        ambiguous_replay_identities = (
            ambiguous_fresh_identities | ambiguous_batch_identities
        )
        # Protect every still-pending queue token up front so an out-of-order
        # retry cannot evict an inherited token from a prior failed save
        # before its own queued result is revisited later in the same batch.
        for pending_item in corrections:
            pending_cid = _correction_replay_token(
                pending_item, ambiguous_replay_identities,
            )
            if pending_cid:
                batch_recorded_cids.add(pending_cid)
        if fresh_corrections is not None:
            for fresh_item in fresh_corrections:
                fresh_cid = _correction_replay_token(
                    fresh_item, ambiguous_replay_identities,
                )
                if fresh_cid:
                    batch_recorded_cids.add(fresh_cid)
        for idx in sorted(pre_applied_indices or ()):
            if idx < 0 or idx >= len(corrections) or idx in resolved_indices:
                continue
            item = corrections[idx]
            if fresh_by_identity is not None:
                identity = _correction_queue_identity(item)
                if identity in ambiguous_fresh_identities:
                    continue
                fresh_item = fresh_by_identity.get(identity)
                if fresh_item is None:
                    continue
                item = fresh_item
            if is_clarification_pending(item) or is_pending_settle_sync(item):
                continue
            scope_info = _resolve_correction_item_scope(item)
            if scope_info is None:
                continue
            entity, item_subject = scope_info
            item_cid = _correction_replay_token(
                item, ambiguous_replay_identities,
            )
            if not _is_correction_already_applied(
                persona, entity, item_subject, item_cid,
            ):
                continue
            batch_recorded_cids.add(item_cid)
            resolved += 1
            resolved_indices.add(idx)
        for result in results:
            if not isinstance(result, dict):
                continue
            try:
                idx = int(result.get('index', -1))
                if idx < 0 or idx >= len(corrections) or idx not in allowed_indices:
                    continue
                if idx in resolved_indices:
                    continue
                item = corrections[idx]
                prompt_evidence_rev = safe_int_field(item, 'clarification_evidence_rev')
                prompt_evidence_rev_by_idx[idx] = prompt_evidence_rev
                concurrent_evidence_advanced = False
                if fresh_by_identity is not None:
                    prompt_trust = _correction_prompt_trust_signature(item)
                    identity = _correction_queue_identity(item)
                    if identity in ambiguous_fresh_identities:
                        # Exact duplicate legacy rows cannot be safely mapped
                        # back to one model index. Leave them queued.
                        continue
                    fresh_item = fresh_by_identity.get(identity)
                    if fresh_item is None:
                        # Removed while the model was running: its stale
                        # snapshot must not be applied or trusted.
                        continue
                    if (
                        _correction_prompt_trust_signature(fresh_item)
                        != prompt_trust
                    ):
                        # The action was chosen from different prompt-visible
                        # provenance. Requeue without charging a liveness
                        # attempt; a later pass will ask the model again.
                        if stale_prompt_indices is not None:
                            stale_prompt_indices.add(idx)
                        continue
                    item = fresh_item
                    concurrent_evidence_advanced = (
                        not bool(item.get('clarification_reopened'))
                        and safe_int_field(item, 'clarification_evidence_rev')
                        > prompt_evidence_rev
                    )
                if is_clarification_pending(item) or is_pending_settle_sync(item):
                    continue
            except (ValueError, TypeError):
                continue

            raw_action = result.get('action')
            action = (
                raw_action.strip().lower()
                if isinstance(raw_action, str) else None
            )
            # Trust may choose between valid model alternatives, but it must
            # never turn malformed model output into a destructive decision.
            # Invalid/missing actions remain queued for the existing liveness
            # retry/dead-letter path.
            if action not in _VALID_CORRECTION_ACTIONS:
                continue
            merged_text = result.get('text', item.get('new_text', ''))
            scope_info = _resolve_correction_item_scope(item)
            if scope_info is None:
                # Malformed-entity or unbuildable-subject guard, symmetric with
                # batch construction: never default-write into master or create
                # an empty scoped section. Skip and leave queued.
                continue
            entity, item_subject = scope_info
            old_text = item.get('old_text', '')
            new_text = item.get('new_text', '')
            from memory.speaker_trust import (
                deterministic_relation,
                preferred_by_trust,
                same_provenance_source,
                stable_speaker_id,
            )
            old_speaker_id = item.get('old_speaker_id')
            new_speaker_id = item.get('new_speaker_id')
            stable_old_speaker_id = stable_speaker_id(old_speaker_id)
            stable_new_speaker_id = stable_speaker_id(new_speaker_id)
            preference = None
            old_trust = item.get('old_speaker_trust')
            new_trust = item.get('new_speaker_trust')
            if (
                stable_old_speaker_id is not None
                and stable_new_speaker_id is not None
                and stable_old_speaker_id != stable_new_speaker_id
                # Same discipline as fact_dedup / scoped_refine: one person's
                # two accounts must not arbitrate against each other.
                and same_provenance_source(
                    {
                        'speaker_id': stable_old_speaker_id,
                        'speaker_entity_id': item.get('old_speaker_entity_id'),
                    },
                    {
                        'speaker_id': stable_new_speaker_id,
                        'speaker_entity_id': item.get('new_speaker_entity_id'),
                    },
                ) is not True
                and item.get('old_speaker_provenance_mixed') is not True
                and item.get('new_speaker_provenance_mixed') is not True
                and isinstance(old_trust, (int, float))
                and not isinstance(old_trust, bool)
                and isinstance(new_trust, (int, float))
                and not isinstance(new_trust, bool)
                and deterministic_relation(old_text, new_text) == 'correction'
            ):
                preference = preferred_by_trust(
                    old_trust, new_trust,
                )
            section_facts = self._get_section_facts(persona, entity)

            # All matching/removal/creation for a scoped correction is limited to the item's own
            # subject domain: section keys omit scope, so entries with the same kind/id in different scopes
            # coexist in one section; editing by bare text across scopes would leak data.
            item_scope_key = (
                (item_subject.kind, item_subject.subject_id, item_subject.scope)
                if item_subject is not None else None
            )

            def _entry_in_scope(entry, _subj=item_subject) -> bool:
                return _entry_matches_correction_scope(entry, _subj)

            if preference is not None:
                old_stripped = str(old_text or '').strip()
                current_old_entries = [
                    entry for entry in section_facts
                    if isinstance(entry, dict)
                    and str(entry.get('text') or '').strip() == old_stripped
                    and _entry_in_scope(entry)
                    and not is_permanently_suppressed(entry)
                ]
                current_old = (
                    current_old_entries[0]
                    if len(current_old_entries) == 1 else None
                )
                current_old_trust = (
                    _normalized_correction_trust(
                        current_old.get('speaker_trust')
                    )
                    if current_old is not None else None
                )
                queued_old_trust = _normalized_correction_trust(old_trust)
                if (
                    current_old is None
                    or current_old.get('speaker_provenance_mixed') is True
                    or stable_speaker_id(current_old.get('speaker_id'))
                    != stable_old_speaker_id
                    or current_old_trust is None
                    or queued_old_trust is None
                    or current_old_trust != queued_old_trust
                ):
                    preference = None
                elif _has_distinct_correction_event_windows(current_old, item):
                    # Trust scores cannot choose between claims anchored to
                    # different periods (including dated versus undated).
                    preference = None
            if preference is not None and action != 'keep_both':
                forced = 'keep_old' if preference == 'old' else 'keep_new'
                if action != forced:
                    logger.info(
                        f"[Persona] {name}: trust 仲裁覆盖模型动作 "
                        f"entity={entity} old_speaker={old_speaker_id} "
                        f"new_speaker={new_speaker_id} action={action!r}->{forced}"
                    )
                action = forced
            is_truncated = bool(truncated_indices and idx in truncated_indices)
            if (
                is_truncated
                and action not in ('keep_both', 'needs_confirm')
            ):
                logger.warning(
                    f"[Persona] {name}: 截断矛盾条目的 {action!r} 决策降级为 'keep_both' "
                    f"(index={idx}, entity={entity})，保留完整新旧原文且避免阻塞队列"
                )
                action = 'keep_both'
            if action == 'merge':
                if not isinstance(merged_text, str) or not merged_text.strip():
                    continue
                merged_text = merged_text.strip()

            def _ensure_entry_id(entry: dict, _subj=item_subject) -> None:
                if entry.get('id'):
                    return
                # A newly created or migrated correction entry must have an ID (with a scope salt,
                # matching _build_fact_entry): an empty ID causes ID-indexed refine/
                # signal/archive operations to skip it, and multiple entries would collide on the empty string.
                salt = (
                    f"{_subj.key}|{_subj.scope}|" if _subj is not None else ""
                )
                digest = hashlib.sha256(
                    (salt + str(entry.get('text', ''))).encode()
                ).hexdigest()[:8]
                entry['id'] = (
                    f"corr_{datetime.now().strftime('%Y%m%d%H%M%S')}_{digest}"
                )

            def _stamped_new_entry(text_value, _subj=item_subject) -> dict:
                new_entry = self._normalize_entry_for_section(
                    persona, entity, text_value,
                )
                if _subj is not None:
                    new_entry.update(_subj.as_entry_fields())
                _ensure_entry_id(new_entry, _subj)
                if item.get('new_speaker_provenance_mixed') is True:
                    new_entry['speaker_provenance_mixed'] = True
                elif item.get('new_speaker_id'):
                    new_entry['speaker_id'] = item['new_speaker_id']
                    # Carry the entity evidence onto the DURABLE row too: the
                    # queue item is deleted once resolved, and this field is the
                    # only same-person evidence that survives a pool the process
                    # cannot read. Losing it here would let refine/dedup
                    # arbitrate one person's two accounts against each other —
                    # exactly what queueing it was for.
                    entity_id = str(
                        item.get('new_speaker_entity_id') or ''
                    ).strip()
                    if entity_id:
                        new_entry['speaker_entity_id'] = entity_id
                    trust = _normalized_correction_trust(
                        item.get('new_speaker_trust')
                    )
                    if trust is not None:
                        new_entry['speaker_trust'] = trust
                for queued_key, entry_key in (
                    ('new_event_when_raw', 'event_when_raw'),
                    ('new_event_start_at', 'event_start_at'),
                    ('new_event_end_at', 'event_end_at'),
                ):
                    if queued_key in item:
                        new_entry[entry_key] = deepcopy(item[queued_key])
                return new_entry

            def _queued_source(prefix: str) -> dict:
                src: dict = {
                    'speaker_id': item.get(f'{prefix}_speaker_id'),
                    'speaker_trust': item.get(f'{prefix}_speaker_trust'),
                }
                ent = str(item.get(f'{prefix}_speaker_entity_id') or '').strip()
                if ent:
                    src['speaker_entity_id'] = ent
                if item.get(f'{prefix}_speaker_provenance_mixed') is True:
                    src['speaker_provenance_mixed'] = True
                return src

            def _is_blocked_by_retirement(text_value: str) -> bool:
                target = str(text_value or '').strip()
                old_stripped = str(old_text or '').strip()
                return any(
                    isinstance(e, dict)
                    and str(e.get('text') or '').strip() == target
                    and _entry_in_scope(e)
                    and is_permanently_suppressed(e)
                    and (
                        target == old_stripped
                        or retirement_blocks_restatement(e)
                    )
                    for e in section_facts
                )

            def _find_live_entry(target_text: str):
                target = str(target_text or '').strip()
                legacy_match = None
                for j, e in enumerate(section_facts):
                    if (
                        (str(e.get('text') or '') if isinstance(e, dict) else str(e)).strip() == target
                        and _entry_in_scope(e)
                        and not is_permanently_suppressed(e)
                    ):
                        if isinstance(e, dict):
                            return (j, e)
                        if legacy_match is None:
                            legacy_match = (j, e)
                return legacy_match

            def _fold_into_live_entry(
                live_idx: int,
                live_entry,
                *,
                include_old_source: bool = False,
                inherited_cids: list[str] | None = None,
            ) -> dict:
                prev_live_id = id(live_entry)
                if not isinstance(live_entry, dict):
                    live_entry = self._normalize_entry_for_section(
                        persona, entity, live_entry,
                    )
                    if item_subject is not None:
                        live_entry.update(item_subject.as_entry_fields())
                live_entry.update(
                    _merged_correction_event_fields(live_entry, item)
                )
                sources_to_fold: list[dict] = []
                if include_old_source:
                    sources_to_fold.append(_queued_source('old'))
                sources_to_fold.append(_queued_source('new'))
                from memory.speaker_trust import provenance_of_entries
                folded_provenance = provenance_of_entries([
                    live_entry, *sources_to_fold,
                ])
                for key in (
                    'speaker_id', 'speaker_trust', 'speaker_label',
                    'speaker_entity_id',
                ):
                    live_entry.pop(key, None)
                live_entry.update(folded_provenance)
                if any(
                    src.get('speaker_provenance_mixed') is True
                    for src in sources_to_fold
                ):
                    live_entry['speaker_provenance_mixed'] = True
                live_entry = self._normalize_entry(live_entry)
                if isinstance(live_entry, dict):
                    _ensure_entry_id(live_entry)
                    _stamp_applied_cid(
                        live_entry,
                        item_cid,
                        inherited=inherited_cids or (),
                    )
                section_facts[live_idx] = live_entry
                _redirect_replaced_entries({prev_live_id}, live_entry)
                return live_entry

            def _history_snapshot(text_value: str, prefix: str, reason: str) -> dict:
                snapshot = {
                    'text': text_value,
                    'replaced_at': datetime.now().isoformat(),
                    'reason': reason,
                    'source_fact_id': None,
                }
                if item.get(f'{prefix}_speaker_provenance_mixed') is True:
                    snapshot['speaker_provenance_mixed'] = True
                    return snapshot
                speaker_id = item.get(f'{prefix}_speaker_id')
                if speaker_id:
                    snapshot['speaker_id'] = speaker_id
                    trust = _normalized_correction_trust(
                        item.get(f'{prefix}_speaker_trust')
                    )
                    if trust is not None:
                        snapshot['speaker_trust'] = trust
                return snapshot

            item_cid = _correction_replay_token(
                item, ambiguous_replay_identities,
            )
            already_applied = _is_correction_already_applied(
                persona, entity, item_subject, item_cid,
            )
            if not already_applied and action == 'needs_confirm':
                live_old = _find_live_entry(old_text)
                old_retired = _is_blocked_by_retirement(old_text)
                old_stripped = str(old_text or '').strip()
                old_is_protected = any(
                    isinstance(e, dict)
                    and str(e.get('text') or '').strip() == old_stripped
                    and _entry_in_scope(e)
                    and not is_permanently_suppressed(e)
                    and bool(e.get('protected'))
                    for e in section_facts
                )
                is_eligible_domain = (
                    item_subject is None
                    and not is_truncated
                    and _is_legacy_private_clarification_row(item)
                )
                if concurrent_evidence_advanced and is_eligible_domain:
                    # Fresh user-backed confirmation arrived while the initial
                    # arbitration LLM call was in flight: do not park the
                    # updated watermark inside needs_confirm; treat as reopened
                    # so eligible conflicts converge cleanly.
                    item = dict(item)
                    item['clarification_reopened'] = True
                    concurrently_reopened_indices.add(idx)
                can_clarify = (
                    is_eligible_domain
                    and not item.get('clarification_reopened')
                    and _renderable_clarification_pair(item) is not None
                    and not old_retired
                    and not old_is_protected
                    and live_old is not None
                    and _find_live_entry(new_text) is None
                    and not _is_blocked_by_retirement(new_text)
                )
                if not can_clarify:
                    if not is_eligible_domain:
                        # Scoped / non-master / truncated rows are outside the
                        # clarification domain: never write new_text over a live
                        # old claim, but do not drop it when the old claim is gone.
                        action = 'keep_old' if live_old is not None else 'keep_both'
                        logger.info(
                            "[Persona] %s: ineligible-domain needs_confirm degraded to %s (index=%d entity=%s)",
                            name, action, idx, entity,
                        )
                    elif item.get('clarification_reopened') and not old_is_protected:
                        # Reopened rows already received fresh confirming
                        # evidence for new_text; converge cleanly instead of
                        # keeping contradictory claims live side-by-side.
                        action = 'keep_new'
                        logger.info(
                            "[Persona] %s: reopened needs_confirm converged to keep_new (index=%d entity=%s)",
                            name, idx, entity,
                        )
                    elif live_old is None:
                        # Eligible private row with no live contradicting old
                        # claim remaining: safe to add new.
                        action = 'keep_both'
                        logger.info(
                            "[Persona] %s: needs_confirm with missing old degraded to keep_both (index=%d entity=%s)",
                            name, idx, entity,
                        )
                    else:
                        # Disallowed state (unrenderable / protected /
                        # retired-duplicate old) with a live old claim: match
                        # the prompt's promise to leave existing memory untouched.
                        action = 'keep_old'
                        logger.info(
                            "[Persona] %s: needs_confirm degraded to keep_old (index=%d entity=%s)",
                            name, idx, entity,
                        )

            if already_applied:
                if item_cid:
                    batch_recorded_cids.add(item_cid)
            elif action == 'needs_confirm':
                clarification_indices.add(idx)
            elif action == 'merge':
                # `replace` means "new observation is an update/correction to
                # the old memory" — semantically an in-place edit, not a
                # fresh insertion. We update `text` + extend the version
                # chain but **preserve** id / source / source_id / evidence
                # counters (reinforcement, disputation, sub_zero_days) /
                # recent_mentions / merged_from_ids so confirm/dispute state
                # and provenance survive the rewrite. Rebuilding via
                # `_normalize_entry(merged_text)` would wipe all of that,
                # reducing a confirmed persona entry to a blank slate.
                history_entry = _history_snapshot(
                    old_text, 'old', 'correction',
                )
                matched = False
                for j, existing in enumerate(section_facts):
                    et = (str(existing.get('text') or '') if isinstance(existing, dict) else str(existing)).strip()
                    if et == str(old_text or '').strip() and _entry_in_scope(existing) and not is_permanently_suppressed(existing):
                        matched = True
                        prev_existing_id = id(existing)
                        if merged_text != old_text and _is_blocked_by_retirement(merged_text):
                            if not isinstance(existing, dict):
                                existing = self._normalize_entry_for_section(
                                    persona, entity, existing,
                                )
                                if item_subject is not None:
                                    existing.update(item_subject.as_entry_fields())
                                existing = self._normalize_entry(existing)
                                if isinstance(existing, dict):
                                    _ensure_entry_id(existing)
                                section_facts[j] = existing
                                _redirect_replaced_entries(
                                    {prev_existing_id}, existing,
                                )
                            if isinstance(existing, dict):
                                _stamp_applied_cid(existing, item_cid)
                            live_new = _find_live_entry(new_text)
                            if live_new is not None:
                                _fold_into_live_entry(
                                    live_new[0],
                                    live_new[1],
                                    include_old_source=False,
                                )
                            elif not _is_blocked_by_retirement(new_text):
                                new_entry = _stamped_new_entry(new_text)
                                _stamp_applied_cid(new_entry, item_cid)
                                section_facts.append(new_entry)
                            break
                        if isinstance(existing, dict):
                            from config import PERSONA_VERSION_HISTORY_MAX as _VH_MAX
                            from memory.speaker_trust import provenance_of_entries
                            text_changed = merged_text != old_text
                            prior_history = existing.get('version_history', []) or []
                            new_source = {
                                'speaker_id': new_speaker_id,
                                'speaker_trust': item.get('new_speaker_trust'),
                            }
                            # Same reason as the fresh-entry path above: the
                            # queue row is about to disappear, so the folded
                            # provenance has to inherit its entity evidence.
                            _queued_entity = str(
                                item.get('new_speaker_entity_id') or ''
                            ).strip()
                            if _queued_entity:
                                new_source['speaker_entity_id'] = _queued_entity
                            if item.get(
                                'new_speaker_provenance_mixed'
                            ) is True:
                                new_source['speaker_provenance_mixed'] = True
                            folded_provenance = provenance_of_entries([
                                existing, new_source,
                            ])
                            mixed_speakers = not folded_provenance.get(
                                'speaker_id'
                            )
                            merged_history = list(prior_history)
                            if text_changed:
                                merged_history.append(history_entry)
                            if text_changed and mixed_speakers and new_speaker_id:
                                merged_history.append(_history_snapshot(
                                    new_text, 'new', 'correction_merge_source',
                                ))
                            if text_changed:
                                existing['text'] = merged_text
                            if len(merged_history) > len(prior_history):
                                existing['version_history'] = merged_history[-_VH_MAX:]
                            existing.update(
                                _merged_correction_event_fields(existing, item)
                            )
                            # Replace provenance even for the same speaker:
                            # the merged text must carry the conservative
                            # minimum of both authored snapshots, never borrow
                            # the older stronger score. Mixed/unknown sources
                            # yield an empty fold and clear single-speaker
                            # provenance entirely.
                            for key in (
                                'speaker_id', 'speaker_trust', 'speaker_label',
                                'speaker_entity_id',
                            ):
                                existing.pop(key, None)
                            existing.update(folded_provenance)
                            if new_source.get(
                                'speaker_provenance_mixed'
                            ) is True:
                                existing['speaker_provenance_mixed'] = True
                            if text_changed:
                                # Text changed → invalidate the derived
                                # caches so the next render recomputes
                                # against the new text instead of serving
                                # stale counts/vectors tied to old_text.
                                self._invalidate_token_count_cache(existing)
                                self._invalidate_embedding_cache(existing)
                            _stamp_applied_cid(existing, item_cid)
                            section_facts[j] = self._normalize_entry(existing)
                        else:
                            # Legacy str entry — no metadata to preserve;
                            # migrate to dict form and seed the chain.
                            new_entry = _stamped_new_entry(merged_text)
                            if merged_text != old_text:
                                new_entry['version_history'] = [history_entry]
                            _stamp_applied_cid(new_entry, item_cid)
                            section_facts[j] = new_entry
                        updated_entry = section_facts[j]
                        _redirect_replaced_entries({prev_existing_id}, updated_entry)
                        if merged_text != old_text and isinstance(updated_entry, dict):
                            replaced_old_entries[
                                (entity, item_scope_key, old_text)
                            ] = updated_entry
                        break
                if not matched:
                    live_merged = _find_live_entry(merged_text)
                    if live_merged is not None:
                        _fold_into_live_entry(
                            live_merged[0],
                            live_merged[1],
                            include_old_source=True,
                        )
                    elif not _is_blocked_by_retirement(merged_text):
                        from memory.speaker_trust import provenance_of_entries
                        new_entry = _stamped_new_entry(merged_text)
                        old_source = _queued_source('old')
                        new_source = _queued_source('new')
                        folded_provenance = provenance_of_entries([
                            old_source, new_source,
                        ])
                        for key in (
                            'speaker_id', 'speaker_trust', 'speaker_label',
                            'speaker_entity_id',
                        ):
                            new_entry.pop(key, None)
                        new_entry.update(folded_provenance)
                        if (
                            old_source.get('speaker_provenance_mixed') is True
                            or new_source.get('speaker_provenance_mixed') is True
                        ):
                            new_entry['speaker_provenance_mixed'] = True
                        if merged_text != old_text:
                            new_entry['version_history'] = [history_entry]
                        _stamp_applied_cid(new_entry, item_cid)
                        section_facts.append(new_entry)
                    else:
                        live_new = _find_live_entry(new_text)
                        if live_new is not None:
                            _fold_into_live_entry(
                                live_new[0],
                                live_new[1],
                                include_old_source=False,
                            )
                        elif not _is_blocked_by_retirement(new_text):
                            new_entry = _stamped_new_entry(new_text)
                            _stamp_applied_cid(new_entry, item_cid)
                            section_facts.append(new_entry)
            elif action == 'keep_new':
                old_stripped = str(old_text or '').strip()
                new_stripped = str(new_text or '').strip()
                old_matches = [
                    (j, e) for j, e in enumerate(section_facts)
                    if (str(e.get('text') or '') if isinstance(e, dict) else str(e)).strip() == old_stripped
                    and _entry_in_scope(e)
                    and not is_permanently_suppressed(e)
                ]
                old_entries = [e for _, e in old_matches]
                inherited_cids: list[str] = []
                for old_entry in old_entries:
                    for cid in _applied_cids(old_entry):
                        if cid not in inherited_cids:
                            inherited_cids.append(cid)
                has_other_live_new = (
                    new_stripped != old_stripped and _find_live_entry(new_text) is not None
                )
                if not has_other_live_new and _is_blocked_by_retirement(new_text):
                    # Replacement wording is blocked by permanent suppression:
                    # retain old_entries in place instead of deleting them, and
                    # stamp item_cid / inherited_cids so replay dedup stays intact
                    # (aligned with the merge branch above).
                    if old_matches:
                        first_idx, retained = old_matches[0]
                        prev_retained_id = id(retained)
                        if not isinstance(retained, dict):
                            retained = self._normalize_entry_for_section(
                                persona, entity, retained,
                            )
                            if item_subject is not None:
                                retained.update(item_subject.as_entry_fields())
                            retained = self._normalize_entry(retained)
                            if isinstance(retained, dict):
                                _ensure_entry_id(retained)
                            section_facts[first_idx] = retained
                            _redirect_replaced_entries(
                                {prev_retained_id}, retained,
                            )
                        if isinstance(retained, dict):
                            _stamp_applied_cid(
                                retained,
                                item_cid,
                                inherited=inherited_cids,
                            )
                else:
                    section_facts[:] = [
                        e for e in section_facts
                        if (str(e.get('text') or '') if isinstance(e, dict) else str(e)).strip() != old_stripped
                        or not _entry_in_scope(e)
                        or is_permanently_suppressed(e)
                    ]
                    live_new_match = _find_live_entry(new_text)
                    if live_new_match is None:
                        replacement = _stamped_new_entry(new_text)
                        from config import PERSONA_VERSION_HISTORY_MAX as _VH_MAX
                        if preference == 'new':
                            prior_history = (
                                list(old_entries[0].get('version_history') or [])
                                if old_entries and isinstance(old_entries[0], dict)
                                else []
                            )
                            replacement['version_history'] = (
                                prior_history
                                + list(replacement.get('version_history') or [])
                                + [
                                    _history_snapshot(
                                        old_text, 'old', 'trust_superseded',
                                    )
                                    for _ in old_entries[:1]
                                ]
                            )[-_VH_MAX:]
                        _stamp_applied_cid(
                            replacement,
                            item_cid,
                            inherited=inherited_cids,
                        )
                        section_facts.append(replacement)
                        target_entry = replacement
                    else:
                        existing_idx, existing = live_new_match
                        if not isinstance(existing, dict):
                            existing = self._normalize_entry_for_section(
                                persona, entity, existing,
                            )
                            if item_subject is not None:
                                existing.update(item_subject.as_entry_fields())
                        if old_entries and preference == 'new':
                            from config import PERSONA_VERSION_HISTORY_MAX as _VH_MAX
                            prior_history = (
                                list(old_entries[0].get('version_history') or [])
                                if isinstance(old_entries[0], dict)
                                else []
                            )
                            existing['version_history'] = (
                                list(existing.get('version_history') or [])
                                + prior_history
                                + [
                                    _history_snapshot(
                                        old_text, 'old', 'trust_superseded',
                                    )
                                ]
                            )[-_VH_MAX:]
                        target_entry = _fold_into_live_entry(
                            existing_idx,
                            existing,
                            include_old_source=False,
                            inherited_cids=inherited_cids,
                        )
                    redirected_ids = {id(e) for e in old_entries}
                    if live_new_match is not None:
                        redirected_ids.add(id(live_new_match[1]))
                    _redirect_replaced_entries(redirected_ids, target_entry)
                    if (
                        old_entries
                        and new_text != old_text
                        and isinstance(target_entry, dict)
                    ):
                        replaced_old_entries[
                            (entity, item_scope_key, old_text)
                        ] = target_entry
            elif action == 'keep_old':
                # When trust arbitration selects the old observation, the new observation must not silently disappear: embed it in the winner's
                # version_history, preserving full text, speaker, and trust so it can be manually restored.
                matched = False
                for j, existing in enumerate(section_facts):
                    et = (str(existing.get('text') or '') if isinstance(existing, dict) else str(existing)).strip()
                    if et == str(old_text or '').strip() and _entry_in_scope(existing) and not is_permanently_suppressed(existing):
                        matched = True
                        if not isinstance(existing, dict):
                            existing = self._normalize_entry_for_section(
                                persona, entity, existing,
                            )
                            if item_subject is not None:
                                existing.update(item_subject.as_entry_fields())
                            existing = self._normalize_entry(existing)
                            if isinstance(existing, dict):
                                _ensure_entry_id(existing)
                            section_facts[j] = existing
                        if preference == 'old':
                            from config import PERSONA_VERSION_HISTORY_MAX as _VH_MAX
                            history = list(existing.get('version_history') or [])
                            correction_identity = hashlib.sha256('|'.join((
                                str(item.get('created_at') or ''),
                                entity,
                                old_text,
                                new_text,
                                str(item.get('subject_kind') or ''),
                                str(item.get('subject_id') or ''),
                                str(item.get('scope') or ''),
                            )).encode('utf-8')).hexdigest()[:24]
                            already_recorded = any(
                                isinstance(snapshot, dict)
                                and snapshot.get('reason') == (
                                    'trust_rejected_observation'
                                )
                                and snapshot.get('correction_id') == (
                                    correction_identity
                                )
                                for snapshot in history
                            )
                            if not already_recorded:
                                rejected = _history_snapshot(
                                    new_text, 'new',
                                    'trust_rejected_observation',
                                )
                                rejected['correction_id'] = correction_identity
                                existing['version_history'] = (
                                    history + [rejected]
                                )[-_VH_MAX:]
                        _stamp_applied_cid(existing, item_cid)
                        break
                if not matched:
                    replaced_target = replaced_old_entries.get(
                        (entity, item_scope_key, old_text)
                    )
                    if replaced_target is not None:
                        _stamp_applied_cid(replaced_target, item_cid)
                    elif _is_blocked_by_retirement(old_text):
                        live_new = _find_live_entry(new_text)
                        if live_new is not None:
                            _fold_into_live_entry(
                                live_new[0],
                                live_new[1],
                                include_old_source=False,
                            )
                        elif not _is_blocked_by_retirement(new_text):
                            new_entry = _stamped_new_entry(new_text)
                            _stamp_applied_cid(new_entry, item_cid)
                            section_facts.append(new_entry)
            else:  # keep_both
                live_new = _find_live_entry(new_text)
                if live_new is None:
                    if not _is_blocked_by_retirement(new_text):
                        new_entry = _stamped_new_entry(new_text)
                        _stamp_applied_cid(new_entry, item_cid)
                        section_facts.append(new_entry)
                elif item_cid:
                    live_idx, live_entry = live_new
                    if not isinstance(live_entry, dict):
                        live_entry = self._normalize_entry_for_section(
                            persona, entity, live_entry,
                        )
                        if item_subject is not None:
                            live_entry.update(item_subject.as_entry_fields())
                        live_entry = self._normalize_entry(live_entry)
                        if isinstance(live_entry, dict):
                            _ensure_entry_id(live_entry)
                        section_facts[live_idx] = live_entry
                    if isinstance(live_entry, dict):
                        _stamp_applied_cid(live_entry, item_cid)

            if not already_applied and action != 'needs_confirm':
                persona_mutated = True
                if item_cid and not _is_correction_already_applied(
                    persona, entity, item_subject, item_cid,
                ):
                    _record_section_handled_cid(
                        persona,
                        entity,
                        item_subject,
                        item_cid,
                        protected_cids=batch_recorded_cids,
                    )
                    batch_recorded_cids.add(item_cid)

            resolved += 1
            resolved_indices.add(idx)
            if llm_resolved_indices is not None:
                llm_resolved_indices.add(idx)

        if resolved:
            consumed_indices = resolved_indices - clarification_indices
            try:
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{name}/persona_corrections.json",
                )
                if consumed_indices and persona_mutated:
                    await self.asave_persona(name, persona)
            except Exception:
                self._personas.pop(name, None)
                raise
            # New rows carry a generated id. Legacy rows use their complete
            # immutable payload, so equal timestamps cannot cross-apply.
            consumed_identities = [
                _correction_queue_identity(corrections[idx])
                for idx in consumed_indices
            ]
            concurrently_reopened_identities = {
                ident for ident in (
                    _correction_queue_identity(corrections[idx])
                    for idx in (consumed_indices & concurrently_reopened_indices)
                )
                if ident is not None
            }
            clarification_entries = [
                (
                    _correction_queue_identity(corrections[idx]),
                    prompt_evidence_rev_by_idx.get(idx, 0),
                )
                for idx in clarification_indices
            ]
            # Reread the file and delete only consumed entries, preserving additions made while the LLM was running
            # (prevents concurrent _aqueue_correction additions from being overwritten and lost)
            current = await self.aload_pending_corrections(name)
            remaining = list(current)
            max_valid_consumed = time.time() + 60.0
            consumed_asked: list[float] = []
            consumed_pass: list[float] = []
            consumed_reopened: list[dict] = []
            for identity in consumed_identities:
                if identity is None:
                    continue
                for position, correction in enumerate(remaining):
                    if _correction_queue_identity(correction) == identity:
                        popped = remaining.pop(position)
                        if (
                            popped.get('clarification_reopened')
                            or identity in concurrently_reopened_identities
                        ):
                            reopened_copy = dict(popped)
                            reopened_copy['clarification_reopened'] = True
                            consumed_reopened.append(reopened_copy)
                        popped_asked = _row_clarification_counted_at(popped)
                        if popped_asked is not None and popped_asked <= max_valid_consumed:
                            consumed_asked.append(popped_asked)
                        popped_pass = _row_clarification_pass_at(
                            popped, max_valid=max_valid_consumed,
                        )
                        if popped_pass is not None:
                            consumed_pass.append(popped_pass)
                        break
            if consumed_reopened:
                synced_reopened = await asyncio.to_thread(
                    self._sync_reopened_settled_markers_sync,
                    name,
                    consumed_reopened,
                    persona,
                    ts=time.time(),
                )
                if not synced_reopened:
                    # Do not delete consumed reopened rows before their advanced
                    # settled watermark is durably persisted to the sidecar,
                    # otherwise retrying the same confirmation could reopen and
                    # overturn a keep_old decision after a transient OSError.
                    # Mark them pending_settle_sync so retries flush the sidecar
                    # directly without invoking the LLM or hitting dead-letter.
                    for row in consumed_reopened:
                        retry_row = dict(row)
                        retry_row['status'] = _CORRECTION_STATUS_PENDING_SETTLE_SYNC
                        remaining.append(retry_row)
                else:
                    _preserve_pruned_clarification_ambiguity(consumed_reopened, remaining)
            if consumed_asked:
                await self._awrite_clarification_cooldown_at(
                    name, max(consumed_asked), field='last_surfaced_at',
                )
            if consumed_pass:
                await self._awrite_clarification_cooldown_at(
                    name, max(consumed_pass), field='last_pass_at',
                )
            if clarification_entries:
                marked_ts = time.time()
                for identity, prompt_rev in clarification_entries:
                    if identity is None:
                        continue
                    for position, correction in enumerate(remaining):
                        if _correction_queue_identity(correction) == identity:
                            updated_row = dict(correction)
                            if (
                                safe_int_field(updated_row, 'clarification_evidence_rev')
                                > prompt_rev
                            ):
                                updated_row['clarification_reopened'] = True
                                updated_row['reopened_at'] = datetime.now().isoformat()
                                remaining[position] = updated_row
                                break
                            if not _clarification_id(updated_row):
                                updated_row['correction_id'] = uuid.uuid4().hex
                            updated_row['status'] = _CORRECTION_STATUS_NEEDS_CONFIRM
                            updated_row['clarification_marked_at'] = marked_ts
                            updated_row['clarification_ask_count'] = 0
                            updated_row['clarification_last_surfaced_at'] = None
                            updated_row.pop('clarification_last_counted_at', None)
                            remaining[position] = updated_row
                            break
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/persona_corrections.json",
            )
            await atomic_write_json_async(self._corrections_path(name), remaining,
                                          indent=2, ensure_ascii=False)
            logger.info(
                f"[Persona] {name}: 批量审视完成 {resolved} 条矛盾"
                f"（其中待确认 {len(clarification_indices)} 条），剩余 {len(remaining)} 条"
            )
        return resolved

    async def _abump_correction_attempts_and_dead_letter(
        self, name: str, batch_items: list[dict],
    ) -> None:
        """Liveness fallback when the resolve_corrections LLM fails.

        Bumps the ``resolve_attempts`` field on every entry of this batch's
        corrections; entries reaching ``MEMORY_LIVENESS_MAX_ATTEMPTS`` are
        removed from the queue with a WARN.

        Why: if the queue head is a poison payload (safety filter / oversized
        prompt / never parsable), resolve_corrections takes the same first N
        FIFO entries into the prompt every tick and the LLM fails the same way →
        the whole corrections pipeline deadlocks forever. Same root cause as the
        poison window in signal extraction — stuck cursor + no counter.
        """
        from config import MEMORY_LIVENESS_MAX_ATTEMPTS
        if not batch_items:
            return
        bumped_keys = {
            identity for it in batch_items
            if (identity := _correction_queue_identity(it)) is not None
        }
        if not bumped_keys:
            return
        async with self._get_alock(name):
            current = await self.aload_pending_corrections(name)
            kept: list[dict] = []
            dropped = 0
            dropped_clarification_rows: list[dict] = []
            for c in current:
                key = _correction_queue_identity(c)
                if key in bumped_keys:
                    new_attempts = safe_int_field(c, 'resolve_attempts') + 1
                    if new_attempts >= MEMORY_LIVENESS_MAX_ATTEMPTS:
                        dropped += 1
                        if _may_have_in_flight_clarification_receipt(c):
                            dropped_clarification_rows.append(c)
                        if (
                            c.get('subject_kind')
                            or c.get('subject_id')
                            or c.get('scope')
                        ):
                            # Do not put scoped (member/group-derived) content in logs: record only domain identity
                            # and length, matching the policy that scoped reflection text never goes to stdout.
                            detail = (
                                f"(scoped {c.get('subject_kind', '')!s}"
                                f"/{c.get('subject_id', '')!s}"
                                f" old_len={len(c.get('old_text', '') or '')}"
                                f" new_len={len(c.get('new_text', '') or '')})"
                            )
                        else:
                            detail = (
                                f"(old={(c.get('old_text', '') or '')[:30]!r} "
                                f"new={(c.get('new_text', '') or '')[:30]!r})"
                            )
                        logger.warning(
                            f"[Persona] {name}: correction dead-letter "
                            f"{detail} "
                            f"resolve {new_attempts} 次失败 ≥ "
                            f"{MEMORY_LIVENESS_MAX_ATTEMPTS}，丢弃"
                        )
                        continue
                    c['resolve_attempts'] = new_attempts
                kept.append(c)
            if dropped_clarification_rows:
                _preserve_pruned_clarification_ambiguity(dropped_clarification_rows, kept)
            try:
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{name}/persona_corrections.json",
                )
                await atomic_write_json_async(
                    self._corrections_path(name), kept,
                    indent=2, ensure_ascii=False,
                )
            except MaintenanceModeError as e:
                logger.debug(
                    f"[Persona] {name}: 维护态跳过 correction attempts 写盘: {e}"
                )
            except OSError as e:
                logger.warning(
                    f"[Persona] {name}: correction attempts 写盘失败: {e}"
                )
            if dropped:
                logger.info(
                    f"[Persona] {name}: dead-letter 丢弃 {dropped} 条 correction，"
                    f"剩余 {len(kept)} 条"
                )

    async def aresolve_correction_manual(
        self,
        name: str,
        correction_index: int | None,
        action: str,
        *,
        merged_text: str | None = None,
        correction_id: str | None = None,
        expected_old_text: str | None = None,
        expected_new_text: str | None = None,
        expected_entity: str | None = None,
        expected_scope: str | None = None,
        expected_queued_at: str | None = None,
    ) -> dict:
        """Manually resolve one pending persona correction from the UI.

        Supported actions: ``keep_new``, ``keep_old``, ``merge``, ``keep_both``.
        Matches by ``correction_id`` when provided so concurrent queue removals
        never apply the user's decision to a shifted index.
        """
        from config import PERSONA_VERSION_HISTORY_MAX
        from memory.scopes import (
            SCOPED_PERSONA_PREFIX,
            MemoryScopeError,
            MemorySubject,
            entry_matches_subject,
            is_legacy_private_entry,
            subject_from_entry,
        )

        if action not in ("keep_new", "keep_old", "merge", "keep_both"):
            raise ValueError(f"Unsupported correction action: {action}")

        def _legacy_matches(cand: object) -> bool:
            if not isinstance(cand, dict):
                return False
            if (
                expected_old_text is not None
                and str(cand.get("old_text") or "").strip() != str(expected_old_text).strip()
            ):
                return False
            if (
                expected_new_text is not None
                and str(cand.get("new_text") or "").strip() != str(expected_new_text).strip()
            ):
                return False
            if expected_entity is not None:
                cand_entity = str(cand.get("entity") or "master").strip() or "master"
                if cand_entity != str(expected_entity).strip():
                    return False
            if expected_scope is not None:
                cand_scope = str(cand.get("scope") or "").strip()
                if cand_scope != str(expected_scope).strip():
                    return False
            if expected_queued_at is not None:
                cand_ts = str(cand.get("queued_at") or cand.get("created_at") or "").strip()
                if cand_ts != str(expected_queued_at).strip():
                    return False
            return True

        async with self._get_resolve_alock(name):
            async with self._get_alock(name):
                corrections = await self.aload_pending_corrections(name)
                resolved_idx: int | None = None
                cid = str(correction_id or "").strip()
                if cid:
                    cid_matches = [
                        idx for idx, cand in enumerate(corrections)
                        if isinstance(cand, dict)
                        and str(cand.get("correction_id") or "").strip() == cid
                    ]
                    if not cid_matches:
                        raise LookupError(f"Correction already resolved or removed: {cid}")
                    if len(cid_matches) == 1:
                        only_idx = cid_matches[0]
                        if (
                            (expected_old_text is not None or expected_new_text is not None)
                            and not _legacy_matches(corrections[only_idx])
                        ):
                            raise LookupError(
                                f"Correction already resolved or modified: {cid}"
                            )
                        resolved_idx = only_idx
                    elif expected_old_text is not None or expected_new_text is not None:
                        if (
                            correction_index is not None
                            and correction_index in cid_matches
                            and _legacy_matches(corrections[correction_index])
                        ):
                            resolved_idx = correction_index
                        else:
                            narrowed = [
                                idx for idx in cid_matches
                                if _legacy_matches(corrections[idx])
                            ]
                            if not narrowed:
                                raise LookupError(
                                    f"Correction already resolved or modified: {cid}"
                                )
                            resolved_idx = narrowed[0]
                    else:
                        raise LookupError(
                            "Ambiguous duplicate correction identity cannot be resolved manually"
                        )
                elif expected_old_text is not None or expected_new_text is not None:
                    if (
                        correction_index is not None
                        and 0 <= correction_index < len(corrections)
                        and _legacy_matches(corrections[correction_index])
                    ):
                        resolved_idx = correction_index
                    else:
                        for idx, cand in enumerate(corrections):
                            if _legacy_matches(cand):
                                resolved_idx = idx
                                break
                    if resolved_idx is None:
                        raise LookupError("Correction already resolved or modified")
                else:
                    if correction_index is None or not (0 <= correction_index < len(corrections)):
                        raise IndexError("Correction index out of range")
                    resolved_idx = correction_index

                item = corrections[resolved_idx]
                correction_index = resolved_idx
                ambiguous_identities = _find_ambiguous_correction_identities(corrections)
                item_identity = _correction_queue_identity(item)
                item_is_ambiguous = (
                    item_identity is not None and item_identity in ambiguous_identities
                )
                # Mutating actions stay fail-closed on ambiguous rows to avoid
                # double-applying or overwriting an already-committed fact, while
                # ``keep_old`` (pure dismissal that never modifies persona.json)
                # provides a safe manual escape hatch so stuck rows can be cleared.
                if item_is_ambiguous and action != "keep_old":
                    raise LookupError(
                        "Ambiguous duplicate correction identity cannot be resolved manually"
                    )
                raw_entity = item.get("entity")
                if raw_entity is None or (isinstance(raw_entity, str) and not raw_entity.strip()):
                    # Legacy queue entries without entity default to "master" to match overview rendering.
                    entity = "master"
                elif isinstance(raw_entity, str):
                    entity = raw_entity.strip()
                else:
                    raise ValueError("Correction item has invalid entity")

                item_subject = subject_from_entry(item)
                if item_subject is None and entity.startswith(SCOPED_PERSONA_PREFIX):
                    section_key_body = entity[len(SCOPED_PERSONA_PREFIX):]
                    kind, sep, subject_id = section_key_body.partition(":")
                    if not sep or not kind or not subject_id:
                        raise ValueError("Scoped correction item has invalid subject entity")
                    try:
                        item_subject = MemorySubject.create(
                            kind,
                            subject_id,
                            scope=item.get("scope") or section_key_body,
                        )
                    except MemoryScopeError as exc:
                        raise ValueError(f"Scoped correction subject invalid: {exc}") from exc
                elif item_subject is None and entity not in ("master", "neko", "relationship"):
                    raise ValueError(f"Correction item has unsupported entity: {entity}")

                item_cid = str(item.get("correction_id") or "").strip()
                old_text = str(item.get("old_text") or "").strip()
                new_text = str(item.get("new_text") or "").strip()
                final_text = str(merged_text or "").strip()

                persona = await self._aensure_persona_locked(name)
                section_facts = self._get_section_facts(persona, entity, subject=item_subject)
                now_iso = datetime.now().isoformat()
                persona_changed = False

                def _matches_scope(entry_obj: object) -> bool:
                    if item_subject is None:
                        if isinstance(entry_obj, dict):
                            return is_legacy_private_entry(entry_obj)
                        return isinstance(entry_obj, str)
                    return isinstance(entry_obj, dict) and entry_matches_subject(entry_obj, item_subject)

                _SPEAKER_PROVENANCE_KEYS = (
                    "speaker_id",
                    "speaker_trust",
                    "speaker_label",
                    "speaker_entity_id",
                    "speaker_provenance_mixed",
                )

                def _build_new_speaker_source() -> dict:
                    src: dict = {}
                    raw_sid = item.get("new_speaker_id")
                    if raw_sid is not None and str(raw_sid).strip():
                        src["speaker_id"] = str(raw_sid).strip()
                    raw_trust = item.get("new_speaker_trust")
                    if isinstance(raw_trust, (int, float)) and not isinstance(raw_trust, bool):
                        src["speaker_trust"] = float(raw_trust)
                    raw_label = item.get("new_speaker_label")
                    if raw_label is not None and str(raw_label).strip():
                        src["speaker_label"] = str(raw_label).strip()
                    raw_ent = item.get("new_speaker_entity_id")
                    if raw_ent is not None and str(raw_ent).strip():
                        src["speaker_entity_id"] = str(raw_ent).strip()
                    if item.get("new_speaker_provenance_mixed") is True:
                        src["speaker_provenance_mixed"] = True
                    return src

                new_speaker_source = _build_new_speaker_source()

                def _replaced_speaker(old_entry: object) -> dict:
                    """Whose wording a history snapshot holds, stated even when
                    nobody is known (``speaker_id: None``).

                    The entry's own provenance is about to become the new
                    speaker's. Whoever reads the history later (recall shows a
                    corrected wording under the entry that replaced it,
                    ``memory.recall_prior``) has to tell the same speaker's
                    earlier wording from something another speaker said, and
                    a snapshot that says nothing cannot be told either way.
                    """
                    if not isinstance(old_entry, dict):
                        return {"speaker_id": None}
                    if old_entry.get("speaker_provenance_mixed") is True:
                        return {"speaker_provenance_mixed": True}
                    raw_sid = old_entry.get("speaker_id")
                    sid = str(raw_sid).strip() if raw_sid is not None else ""
                    return {"speaker_id": sid or None}

                def _apply_provenance_on_replace(target_entry: dict, mode: str) -> None:
                    if mode == "keep_new":
                        for key in _SPEAKER_PROVENANCE_KEYS:
                            target_entry.pop(key, None)
                        target_entry.update(new_speaker_source)
                        return
                    from memory.speaker_trust import provenance_of_entries

                    folded = provenance_of_entries([target_entry, new_speaker_source])
                    for key in _SPEAKER_PROVENANCE_KEYS:
                        target_entry.pop(key, None)
                    target_entry.update(folded)
                    if new_speaker_source.get("speaker_provenance_mixed") is True:
                        target_entry["speaker_provenance_mixed"] = True

                _EVENT_WINDOW_KEYS = (
                    "event_when_raw",
                    "event_start_at",
                    "event_end_at",
                )
                _QUEUED_EVENT_KEY_MAP = (
                    ("new_event_when_raw", "event_when_raw"),
                    ("new_event_start_at", "event_start_at"),
                    ("new_event_end_at", "event_end_at"),
                )

                def _apply_event_window_on_replace(target_entry: dict, mode: str) -> None:
                    if mode == "keep_new":
                        for key in _EVENT_WINDOW_KEYS:
                            target_entry.pop(key, None)
                        for queued_key, entry_key in _QUEUED_EVENT_KEY_MAP:
                            if queued_key in item:
                                target_entry[entry_key] = deepcopy(item[queued_key])
                        return
                    merged_events = _merged_correction_event_fields(target_entry, item)
                    if merged_events:
                        target_entry.update(merged_events)

                def _make_entry(text_val: str) -> dict:
                    raw = {
                        "id": f"manual_{uuid.uuid4().hex[:8]}",
                        "text": text_val,
                        "source": "manual",
                        "created_at": now_iso,
                    }
                    if item_cid:
                        _record_applied_cid(raw, item_cid)
                    if item_subject is not None:
                        raw.update(item_subject.as_entry_fields())
                    if new_speaker_source:
                        raw.update(new_speaker_source)
                    for queued_key, entry_key in _QUEUED_EVENT_KEY_MAP:
                        if queued_key in item:
                            raw[entry_key] = deepcopy(item[queued_key])
                    return self._normalize_entry(raw)

                replay_cid = _correction_replay_token(
                    item,
                    ambiguous_identities,
                )
                already_applied = _is_correction_already_applied(
                    persona, entity, item_subject, replay_cid,
                )

                # Unlike automated batch resolution, manual UI resolution
                # (keep_both / keep_new / merge) intentionally does not apply
                # _is_blocked_by_retirement so an explicit user decision can
                # override an automated introspection retirement while leaving
                # existing tombstones untouched.
                if already_applied:
                    logger.info(
                        "[Persona] %s: manual correction skipped as already applied (action=%s entity=%s)",
                        name, action, entity,
                    )
                elif action == "keep_old":
                    pass
                elif action == "keep_both":
                    text_to_add = final_text or new_text
                    target_add = str(text_to_add or "").strip()
                    if target_add and not any(
                        _matches_scope(e)
                        and not is_permanently_suppressed(e)
                        and (str(e.get("text") or "") if isinstance(e, dict) else str(e)).strip() == target_add
                        for e in section_facts
                    ):
                        section_facts.append(_make_entry(text_to_add))
                        persona_changed = True
                elif action in ("keep_new", "merge"):
                    replacement_text = (
                        final_text if action == "merge" and final_text
                        else (final_text or new_text or old_text)
                    )
                    if not replacement_text:
                        raise ValueError("Resolved text cannot be empty")
                    old_stripped = str(old_text or "").strip()
                    rep_stripped = str(replacement_text or "").strip()
                    replaced = False
                    for idx, existing in enumerate(section_facts):
                        if not _matches_scope(existing) or is_permanently_suppressed(existing):
                            continue
                        et = (
                            str(existing.get("text") or "")
                            if isinstance(existing, dict)
                            else str(existing)
                        ).strip()
                        if et == old_stripped and not (
                            isinstance(existing, dict) and existing.get("protected")
                        ):
                            if isinstance(existing, dict):
                                prior = list(existing.get("version_history") or [])
                                prior.append({
                                    "text": old_text,
                                    "replaced_at": now_iso,
                                    "reason": f"manual_correction_{action}",
                                    **_replaced_speaker(existing),
                                })
                                existing["text"] = replacement_text
                                existing["version_history"] = prior[-PERSONA_VERSION_HISTORY_MAX:]
                                _apply_provenance_on_replace(existing, action)
                                _apply_event_window_on_replace(existing, action)
                                if item_cid:
                                    _record_applied_cid(existing, item_cid)
                                self._invalidate_token_count_cache(existing)
                                self._invalidate_embedding_cache(existing)
                                section_facts[idx] = self._normalize_entry(existing)
                            else:
                                entry_obj = _make_entry(replacement_text)
                                entry_obj["version_history"] = [{
                                    "text": old_text,
                                    "replaced_at": now_iso,
                                    "reason": f"manual_correction_{action}",
                                    **_replaced_speaker(existing),
                                }]
                                section_facts[idx] = entry_obj
                            replaced = True
                            persona_changed = True
                            break
                    if not replaced and not any(
                        _matches_scope(e)
                        and not is_permanently_suppressed(e)
                        and (str(e.get("text") or "") if isinstance(e, dict) else str(e)).strip() == rep_stripped
                        for e in section_facts
                    ):
                        section_facts.append(_make_entry(replacement_text))
                        persona_changed = True

                if persona_changed:
                    await self.asave_persona(name, persona)

                remaining = [
                    c for i, c in enumerate(corrections) if i != correction_index
                ]
                removed_item = corrections[correction_index]
                removed_asked = _row_clarification_counted_at(removed_item)
                removed_pass = _row_clarification_pass_at(
                    removed_item, max_valid=time.time() + 60.0,
                )
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{name}/persona_corrections.json",
                )
                if action == "keep_old" and (
                    is_clarification_pending(removed_item)
                    or removed_item.get("clarification_reopened")
                ):
                    synced = await asyncio.to_thread(
                        self._sync_reopened_settled_markers_sync,
                        name,
                        [removed_item],
                        persona,
                        ts=time.time(),
                    )
                    if not synced:
                        raise OSError("Failed to persist settled clarification watermark")
                if removed_asked is not None:
                    await self._awrite_clarification_cooldown_at(
                        name, removed_asked, field='last_surfaced_at',
                    )
                if removed_pass is not None:
                    await self._awrite_clarification_cooldown_at(
                        name, removed_pass, field='last_pass_at',
                    )
                if _may_have_in_flight_clarification_receipt(removed_item):
                    _preserve_pruned_clarification_ambiguity([removed_item], remaining)
                if item_is_ambiguous and item_identity is not None:
                    removed_replay_cid = _correction_replay_token(removed_item, set())
                    removed_bucket = (entity, _handled_scope_bucket_key(item_subject))
                    if (
                        removed_replay_cid
                        and _is_correction_already_applied(
                            persona, entity, item_subject, removed_replay_cid,
                        )
                    ):
                        used_cids = {
                            tok
                            for row in (*remaining, removed_item)
                            if isinstance(row, dict)
                            for tok in (
                                str(row.get('correction_id') or '').strip(),
                                str(row.get('id') or '').strip(),
                                *_row_clarification_receipt_ids(row),
                                *_row_ambiguous_clarification_receipt_ids(row),
                            )
                            if tok
                        }
                        clarification_token_counts: dict[str, int] = {}
                        known_ambiguous_receipt_tokens: set[str] = set()
                        for row in (*remaining, removed_item):
                            if not _may_have_in_flight_clarification_receipt(row):
                                continue
                            ambig_tokens = _row_ambiguous_clarification_receipt_ids(row)
                            known_ambiguous_receipt_tokens.update(ambig_tokens)
                            for tok in {
                                t
                                for t in (
                                    _clarification_id(row),
                                    *_row_clarification_receipt_ids(row),
                                    *ambig_tokens,
                                )
                                if t
                            }:
                                clarification_token_counts[tok] = (
                                    clarification_token_counts.get(tok, 0) + 1
                                )
                        for sib_idx, sib in enumerate(remaining):
                            if (
                                not isinstance(sib, dict)
                                or _correction_queue_identity(sib) != item_identity
                            ):
                                continue
                            sib_scope = _resolve_correction_item_scope(sib)
                            if (
                                sib_scope is None
                                or (
                                    sib_scope[0],
                                    _handled_scope_bucket_key(sib_scope[1]),
                                ) != removed_bucket
                            ):
                                continue
                            updated_sib = dict(sib)
                            if is_clarification_pending(updated_sib):
                                old_sib_clr_cid = _clarification_id(updated_sib)
                                if old_sib_clr_cid:
                                    old_is_ambig = (
                                        clarification_token_counts.get(old_sib_clr_cid, 0) > 1
                                        or old_sib_clr_cid in known_ambiguous_receipt_tokens
                                    )
                                    _add_clarification_receipt_id(
                                        updated_sib, old_sib_clr_cid, ambiguous=old_is_ambig,
                                    )
                                while True:
                                    fresh_cid = uuid.uuid4().hex
                                    if fresh_cid not in used_cids:
                                        used_cids.add(fresh_cid)
                                        updated_sib['correction_id'] = fresh_cid
                                        break
                            elif not is_clarification_pending(removed_item):
                                updated_sib["ambiguous_replay_id"] = True
                            else:
                                continue
                            remaining[sib_idx] = updated_sib
                await await_retirement(
                    atomic_write_json_async(
                        self._corrections_path(name),
                        remaining,
                        indent=2,
                        ensure_ascii=False,
                    )
                )
                return {
                    "action": action,
                    "entity": entity,
                    "remaining_corrections": len(remaining),
                }

    def _read_persona_readonly(self, name: str) -> dict | None:
        """Read ``persona.json`` without creating directories or mutating caches.

        Honors the long-term snapshot consistency fence: returns None whenever
        recovery is pending so clarification selection and pruning never act on
        a partially applied persona view.
        """
        from memory.long_term_sync import (
            LongTermMemoryRecoveryRequired,
            consistent_view_read,
            require_consistent_views,
        )

        path = self._persona_path_readonly(name)
        if not path:
            return None
        char_dir = os.path.dirname(path)
        try:
            require_consistent_views(char_dir)
        except LongTermMemoryRecoveryRequired:
            return None
        if os.path.exists(path):
            try:
                with consistent_view_read(path):
                    with open(path, encoding='utf-8') as f:
                        data = json.load(f)
                if isinstance(data, dict):
                    return data
            except (LongTermMemoryRecoveryRequired, json.JSONDecodeError, OSError):
                return None
            return None
        cached = self._personas.get(name)
        return cached if isinstance(cached, dict) else None

    def _read_corrections_readonly(self, name: str) -> list[dict] | None:
        """Read ``persona_corrections.json`` without creating directories."""
        from memory.long_term_sync import (
            LongTermMemoryRecoveryRequired,
            consistent_view_read,
            require_consistent_views,
        )

        path = self._corrections_path_readonly(name)
        if not path:
            return None
        try:
            require_consistent_views(os.path.dirname(path))
        except LongTermMemoryRecoveryRequired:
            return None
        if not os.path.exists(path):
            return None
        try:
            with consistent_view_read(path):
                with open(path, encoding='utf-8') as f:
                    data = json.load(f)
            if isinstance(data, list):
                return data
        except (LongTermMemoryRecoveryRequired, json.JSONDecodeError, OSError):
            return None
        return None

    @staticmethod
    def _clarification_conflict_still_live(row: dict, persona: dict | None) -> bool:
        """Return True when the underlying old-vs-new conflict still stands in persona."""
        if not isinstance(persona, dict):
            return True
        entity = str(row.get('entity') or '').strip()
        old_text = str(row.get('old_text') or '').strip()
        new_text = str(row.get('new_text') or '').strip()
        if not entity or not old_text or not new_text or old_text == new_text:
            return False
        old_live, old_blocked = _live_private_section_state(persona, entity, old_text)
        if not old_live or old_blocked:
            return False
        new_live, new_blocked = _live_private_section_state(
            persona, entity, new_text, allow_restatement=True,
        )
        if new_live or new_blocked:
            return False
        return True

    @staticmethod
    def _row_tracks_source_key(row: dict, source_key: str) -> bool:
        candidates = _source_key_lookup_candidates(source_key)
        watermarks = row.get('seen_source_watermarks')
        if isinstance(watermarks, dict) and any(k in watermarks for k in candidates):
            return True
        seen_tokens = _row_seen_evidence_tokens(row)
        if any(
            tok == cand or tok.startswith(f"{cand}|")
            for cand in candidates
            for tok in seen_tokens
        ):
            return True
        # External import fusion keys include a batch fingerprint suffix
        # (``external_import:<format>:fusion:<entity>:<fp>``). Match any batch
        # from the same external import source prefix so editing an unrelated
        # entry in the imported file does not recreate a settled conflict.
        if source_key.startswith('external_import:') and source_key.count(':') >= 2:
            batch_prefix = source_key.rsplit(':', 1)[0] + ':'
            if isinstance(watermarks, dict) and any(
                isinstance(k, str) and k.startswith(batch_prefix)
                for k in watermarks
            ):
                return True
            if any(tok.startswith(batch_prefix) for tok in seen_tokens):
                return True
        return False

    def _read_clarification_state_dict(self, name: str) -> dict:
        path = self._clarification_state_path_readonly(name)
        if not path or not os.path.exists(path):
            return {}
        try:
            with open(path, encoding='utf-8-sig') as f:
                data = json.load(f)
            return data if isinstance(data, dict) else {}
        except (json.JSONDecodeError, OSError, UnicodeDecodeError):
            return {}

    def _read_clarification_state_dict_strict(self, name: str) -> dict | None:
        """Read clarification sidecar for writers, self-healing corrupt content.

        - Transient ``OSError`` returns ``None`` so callers defer writing and
          never clobber an unreadable/locked sidecar.
        - Confirmed corrupt content (invalid UTF-8, invalid JSON, or non-dict
          top-level payload) is quarantined to
          ``clarification_state.json.corrupt-<ts>-<hex>`` and reset to ``{}`` so
          clarification pruning and watermark syncing cannot get permanently wedged.
        """
        path = self._clarification_state_path_readonly(name)
        if not path:
            return None
        if not os.path.exists(path):
            return {}
        corrupt_reason: str | None = None
        try:
            with open(path, encoding='utf-8-sig') as f:
                data = json.load(f)
            if isinstance(data, dict):
                return data
            corrupt_reason = f"top-level {type(data).__name__}"
        except OSError:
            return None
        except (json.JSONDecodeError, UnicodeDecodeError) as exc:
            corrupt_reason = type(exc).__name__

        # Confirmed corrupt content: quarantine and reset to {} so writers can
        # self-heal instead of wedging pending_settle_sync / TTL pruning forever.
        quarantine = f"{path}.corrupt-{int(time.time())}-{uuid.uuid4().hex[:8]}"
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/clarification_state.json",
            )
            os.replace(path, quarantine)
        except (MaintenanceModeError, OSError):
            return None
        logger.warning(
            "[Persona] %s: clarification state sidecar corrupt (%s); quarantined to %s and resetting",
            name, corrupt_reason, os.path.basename(quarantine),
        )
        return {}

    def _check_settled_clarification_source(
        self,
        name: str,
        *,
        entity: str,
        scope: str | None,
        old_text: str,
        new_text: str,
        source: str | None,
        source_id: str | None,
        initial_evidence: dict | None,
        event_fields: dict | None = None,
    ) -> str:
        """Check settled clarification sidecar before recreating a pruned conflict row.

        Returns ``'skip'`` when the exact conflict already settled quietly for
        this unchanged source, ``'reopened'`` when genuine fresh positive
        confirmation arrived after quiet settlement, or ``'normal'`` otherwise.
        """
        extracted = _positive_evidence_state(source, source_id, initial_evidence)
        if extracted is None:
            return 'normal'
        source_key, _ = extracted
        state = self._read_clarification_state_dict(name)
        settled = state.get('settled_sources')
        if not isinstance(settled, dict) or not settled:
            return 'normal'
        _, marker = _find_settled_marker(
            settled, entity, scope, old_text, new_text, event_fields=event_fields,
        )
        if not isinstance(marker, dict):
            return 'normal'
        if not self._row_tracks_source_key(marker, source_key):
            return 'normal'
        if not _source_has_new_positive_evidence(
            marker, source, source_id, initial_evidence,
        ):
            return 'skip'
        return 'reopened'

    def _advance_settled_clarification_source_sync(
        self,
        name: str,
        *,
        entity: str,
        scope: str | None,
        old_text: str,
        new_text: str,
        source: str | None,
        source_id: str | None,
        initial_evidence: dict | None,
        event_fields: dict | None = None,
    ) -> None:
        """Merge reopened positive evidence into the settled sidecar marker.

        Prevents the same evidence from reopening a conflict a second time if
        arbitration resolves the reopened row as ``keep_old``.
        """
        path = self._clarification_state_path_readonly(name)
        if not path or not os.path.exists(path):
            return
        state = self._read_clarification_state_dict_strict(name)
        if state is None:
            return
        settled = state.get('settled_sources')
        if not isinstance(settled, dict):
            return
        _, marker = _find_settled_marker(
            settled, entity, scope, old_text, new_text, event_fields=event_fields,
        )
        if not isinstance(marker, dict):
            return
        if not _record_seen_positive_evidence(marker, source, source_id, initial_evidence):
            return
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/clarification_state.json",
            )
            atomic_write_json(path, state, indent=2, ensure_ascii=False)
        except (MaintenanceModeError, OSError) as exc:
            logger.debug(
                "[Persona] %s: advance settled_sources write skipped: %s",
                name, type(exc).__name__,
            )

    def _sync_reopened_settled_markers_sync(
        self,
        name: str,
        reopened_rows: list[dict],
        persona: dict | None = None,
        *,
        ts: float | None = None,
    ) -> bool:
        """Ensure settled sidecar markers reflect all watermarks from consumed reopened rows.

        Updates any pre-existing settled marker AND creates a new marker when an
        actively reopened clarification row (never pruned by TTL yet) is consumed
        while its underlying conflict remains live in ``persona`` (for example,
        ``keep_old``). Returns True when no settled marker required persistence
        or the sidecar write succeeded; False on write failure so callers retain
        the reopened row for a clean retry instead of dropping unpersisted
        watermarks.
        """
        path = self._clarification_state_path_readonly(name)
        if not path:
            return True
        state = self._read_clarification_state_dict_strict(name)
        if state is None:
            return False
        raw_settled = state.get('settled_sources')
        settled: dict = dict(raw_settled) if isinstance(raw_settled, dict) else {}
        now_ts = float(ts if ts is not None else time.time())
        changed = False
        for row in reopened_rows:
            if not isinstance(row, dict):
                continue
            row_tokens = _row_seen_evidence_tokens(row)
            row_wms = row.get('seen_source_watermarks')
            has_watermarks = isinstance(row_wms, dict) and bool(row_wms)
            if not row_tokens and not has_watermarks:
                continue
            entity = str(row.get('entity') or '').strip()
            scope = row.get('scope')
            old_text = str(row.get('old_text') or '').strip()
            new_text = str(row.get('new_text') or '').strip()
            if not entity or not old_text or not new_text:
                continue
            marker_key, marker = _find_settled_marker(
                settled, entity, scope, old_text, new_text, event_fields=row,
            )
            if not isinstance(marker, dict):
                if not _is_legacy_private_clarification_row(row):
                    continue
                if persona is None or not self._clarification_conflict_still_live(row, persona):
                    continue
                marker = {
                    'entity': entity,
                    'scope': scope,
                    'old_text': old_text,
                    'new_text': new_text,
                    'seen_evidence_tokens': [],
                    'seen_source_watermarks': {},
                    'settled_at': now_ts,
                }
                for ev_key in ('new_event_when_raw', 'new_event_start_at', 'new_event_end_at'):
                    if row.get(ev_key):
                        marker[ev_key] = row[ev_key]
                settled[marker_key] = marker
                changed = True
            prev_tokens = _row_seen_evidence_tokens(marker)
            merged_tokens = list(dict.fromkeys(prev_tokens + row_tokens))
            if merged_tokens != prev_tokens:
                marker['seen_evidence_tokens'] = merged_tokens
                changed = True
            if has_watermarks:
                marker_wms = marker.get('seen_source_watermarks')
                if not isinstance(marker_wms, dict):
                    marker_wms = {}
                    marker['seen_source_watermarks'] = marker_wms
                for raw_sk, raw_wm in row_wms.items():
                    if not isinstance(raw_sk, str) or not isinstance(raw_wm, dict):
                        continue
                    canon_sk = (
                        f"{_canonical_source_name(raw_sk.split(':', 1)[0])}:{raw_sk.split(':', 1)[1]}"
                        if ':' in raw_sk
                        else raw_sk
                    )
                    prev_merged: dict = {}
                    for cand_key in _source_key_lookup_candidates(canon_sk):
                        cand_wm = marker_wms.get(cand_key)
                        if isinstance(cand_wm, dict):
                            prev_merged = _merge_watermark_dict(prev_merged, cand_wm)
                    merged = _merge_watermark_dict(prev_merged, raw_wm)
                    if marker_wms.get(canon_sk) != merged:
                        marker_wms[canon_sk] = merged
                        changed = True
        if not changed:
            return True
        state['settled_sources'] = settled
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/clarification_state.json",
            )
            atomic_write_json(path, state, indent=2, ensure_ascii=False)
            return True
        except (MaintenanceModeError, OSError) as exc:
            logger.debug(
                "[Persona] %s: sync reopened settled_sources failed: %s",
                name, type(exc).__name__,
            )
            return False

    def _record_settled_clarification_rows_sync(
        self,
        name: str,
        settled_rows: list[dict],
        persona: dict | None,
        *,
        ts: float,
    ) -> bool:
        """Persist evidence watermarks of quietly-settled pruned rows into sidecar state.

        Preserves settlement history across pruning so unchanged reflection
        evidence cannot recreate a pruned ``needs_confirm`` row with reset TTL
        and ask count. Returns True if no markers needed writing or write
        succeeded; False on write failure so callers defer pruning instead of
        dropping settlement state.
        """
        candidates: list[tuple[str, dict]] = []
        for row in settled_rows:
            if not isinstance(row, dict) or not _is_legacy_private_clarification_row(row):
                continue
            if not self._clarification_conflict_still_live(row, persona):
                continue
            watermarks = row.get('seen_source_watermarks')
            seen_tokens = _row_seen_evidence_tokens(row)
            if not (isinstance(watermarks, dict) and watermarks) and not seen_tokens:
                continue
            entity = str(row.get('entity') or '').strip()
            scope = row.get('scope')
            old_text = str(row.get('old_text') or '').strip()
            new_text = str(row.get('new_text') or '').strip()
            marker_key = _clarification_marker_key(
                entity, scope, old_text, new_text, event_fields=row,
            )
            entry = {
                'entity': entity,
                'scope': scope,
                'old_text': old_text,
                'new_text': new_text,
                'seen_evidence_tokens': seen_tokens,
                'seen_source_watermarks': (
                    dict(watermarks) if isinstance(watermarks, dict) else {}
                ),
                'settled_at': ts,
            }
            for ev_key in ('new_event_when_raw', 'new_event_start_at', 'new_event_end_at'):
                if row.get(ev_key):
                    entry[ev_key] = row[ev_key]
            candidates.append((marker_key, entry))
        if not candidates:
            return True
        path = self._clarification_state_path_readonly(name)
        if not path:
            return False
        state = self._read_clarification_state_dict_strict(name)
        if state is None:
            return False
        settled_map = state.get('settled_sources')
        if not isinstance(settled_map, dict):
            settled_map = {}
        else:
            # Prune stale markers whose conflict is no longer live in persona.
            settled_map = {
                k: v for k, v in settled_map.items()
                if isinstance(v, dict) and self._clarification_conflict_still_live(v, persona)
            }
        for marker_key, incoming in candidates:
            matched_key, prev = _find_settled_marker(
                settled_map,
                incoming['entity'],
                incoming['scope'],
                incoming['old_text'],
                incoming['new_text'],
                event_fields=incoming,
            )
            if isinstance(prev, dict):
                merged_tokens = list(dict.fromkeys(
                    _row_seen_evidence_tokens(prev) + incoming['seen_evidence_tokens']
                ))
                merged_wm = (
                    dict(prev.get('seen_source_watermarks'))
                    if isinstance(prev.get('seen_source_watermarks'), dict)
                    else {}
                )
                for sk, wm in incoming['seen_source_watermarks'].items():
                    if not isinstance(wm, dict):
                        continue
                    canon_sk = (
                        f"{_canonical_source_name(sk.split(':', 1)[0])}:{sk.split(':', 1)[1]}"
                        if ':' in sk
                        else sk
                    )
                    old_wm: dict = {}
                    for cand_key in _source_key_lookup_candidates(canon_sk):
                        cand_wm = merged_wm.get(cand_key)
                        if isinstance(cand_wm, dict):
                            old_wm = _merge_watermark_dict(old_wm, cand_wm)
                    merged_wm[canon_sk] = _merge_watermark_dict(old_wm, wm)
                incoming['seen_evidence_tokens'] = merged_tokens
                incoming['seen_source_watermarks'] = merged_wm
                if matched_key != marker_key:
                    settled_map.pop(matched_key, None)
            settled_map[marker_key] = incoming
        state['settled_sources'] = settled_map
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/clarification_state.json",
            )
            atomic_write_json(path, state, indent=2, ensure_ascii=False)
            return True
        except (MaintenanceModeError, OSError) as exc:
            logger.debug(
                "[Persona] %s: clarification settled_sources write skipped: %s",
                name, type(exc).__name__,
            )
            return False

    def has_pending_clarification_for_source(
        self,
        name: str,
        *,
        source: str,
        source_id: str,
        initial_evidence: dict | None = None,
        subject: MemorySubject | None = None,
        now: float | None = None,
    ) -> bool:
        """Return True when ``source_id`` already backs a pending or quietly-settled
        clarification whose conflict still stands and carries no unseen positive
        confirmation evidence.

        Read-only: never creates character directories or writes disk. Used by
        score-driven reflection promotion to pause retries while awaiting user
        clarification (and after quiet 2-ask/14-day settlement) so unchanged
        evidence neither burns ``promote_attempt_count`` into ``promote_blocked``
        nor recreates a pruned clarification row.
        """
        extracted = _positive_evidence_state(source, source_id, initial_evidence)
        if extracted is None:
            return False
        source_key, _ = extracted
        scope_key = subject.scope if subject is not None else None
        incoming_text = (
            str(initial_evidence.get('text') or '').strip()
            if isinstance(initial_evidence, dict)
            else ''
        )
        incoming_entity = (
            str(initial_evidence.get('entity') or '').strip()
            if isinstance(initial_evidence, dict)
            else ''
        )
        incoming_event_fields = _queued_new_event_fields(initial_evidence)
        persona = self._read_persona_readonly(name)

        def _matches_claim(row: dict) -> bool:
            if incoming_text and incoming_text != str(row.get('new_text') or '').strip():
                return False
            if incoming_entity and incoming_entity != str(row.get('entity') or '').strip():
                return False
            for ev_key in ('new_event_when_raw', 'new_event_start_at', 'new_event_end_at'):
                if str(row.get(ev_key) or '').strip() != str(incoming_event_fields.get(ev_key) or '').strip():
                    return False
            return True

        corrections = self._read_corrections_readonly(name) or []
        for row in corrections:
            if not isinstance(row, dict) or not (
                is_clarification_pending(row) or is_pending_settle_sync(row)
            ):
                continue
            if row.get('scope') != scope_key:
                continue
            if not _matches_claim(row):
                continue
            if not self._clarification_conflict_still_live(row, persona):
                continue
            if not self._row_tracks_source_key(row, source_key):
                continue
            if not _source_has_new_positive_evidence(
                row, source, source_id, initial_evidence,
            ):
                return True

        state = self._read_clarification_state_dict(name)
        settled = state.get('settled_sources')
        if isinstance(settled, dict):
            for marker in settled.values():
                if not isinstance(marker, dict):
                    continue
                if marker.get('scope') != scope_key:
                    continue
                if not _matches_claim(marker):
                    continue
                if not self._clarification_conflict_still_live(marker, persona):
                    continue
                if not self._row_tracks_source_key(marker, source_key):
                    continue
                if not _source_has_new_positive_evidence(
                    marker, source, source_id, initial_evidence,
                ):
                    return True
        return False

    async def ahas_pending_clarification_for_source(
        self,
        name: str,
        *,
        source: str,
        source_id: str,
        initial_evidence: dict | None = None,
        subject: MemorySubject | None = None,
        now: float | None = None,
    ) -> bool:
        return await asyncio.to_thread(
            self.has_pending_clarification_for_source,
            name,
            source=source,
            source_id=source_id,
            initial_evidence=initial_evidence,
            subject=subject,
            now=now,
        )

    def _clarification_mem_cache(self) -> dict[str, float]:
        cache = getattr(self, '_clarification_last_surfaced_mem', None)
        if not isinstance(cache, dict):
            cache = {}
            self._clarification_last_surfaced_mem = cache
        return cache

    def _read_clarification_cooldowns(
        self, name: str, *, now: float | None = None,
    ) -> tuple[float | None, float | None]:
        """Read character-wide asked and ``[PASS]`` cooldown timestamps without creating directories.

        Filters out future-skewed timestamps (> ``now + 60s``) independently for
        the in-memory fallback and on-disk sidecar before taking ``max`` so an
        externally skewed sidecar value never shadows a valid in-memory cooldown.
        """
        path = self._clarification_state_path_readonly(name)
        if not path:
            return (None, None)
        cache_base = os.path.normcase(os.path.abspath(path))
        mem_cache = self._clarification_mem_cache()
        disk_data: dict = {}
        if os.path.exists(path):
            try:
                with open(path, encoding='utf-8-sig') as f:
                    loaded = json.load(f)
                if isinstance(loaded, dict):
                    disk_data = loaded
            except (json.JSONDecodeError, OSError, UnicodeDecodeError):
                disk_data = {}
        max_valid = (float(now) if now is not None else time.time()) + 60.0

        def _resolve(field: str) -> float | None:
            mem_ts = mem_cache.get(f"{cache_base}:{field}")
            disk_ts = _parse_clarification_ts(disk_data.get(field))
            valid_candidates = [
                v for v in (mem_ts, disk_ts)
                if v is not None and v <= max_valid
            ]
            return max(valid_candidates) if valid_candidates else None

        return (_resolve('last_surfaced_at'), _resolve('last_pass_at'))

    def _read_clarification_cooldown_at(
        self,
        name: str,
        *,
        field: str = 'last_surfaced_at',
        now: float | None = None,
    ) -> float | None:
        """Read a single character-wide clarification cooldown field."""
        if field not in _CLARIFICATION_COOLDOWN_FIELDS:
            raise ValueError(f"Unsupported clarification cooldown field: {field!r}")
        latest_asked, latest_pass = self._read_clarification_cooldowns(name, now=now)
        return latest_asked if field == 'last_surfaced_at' else latest_pass

    def _write_clarification_cooldown_at_sync(
        self,
        name: str,
        ts: float,
        *,
        field: str = 'last_surfaced_at',
        now: float | None = None,
    ) -> bool:
        """Synchronously persist a character-wide clarification cooldown timestamp."""
        if field not in _CLARIFICATION_COOLDOWN_FIELDS:
            raise ValueError(f"Unsupported clarification cooldown field: {field!r}")
        path = self._clarification_state_path_readonly(name)
        if not path:
            return False
        ref_now = float(now) if now is not None else time.time()
        max_valid = ref_now + 60.0
        existing = self._read_clarification_cooldown_at(name, field=field, now=ref_now)
        # Filter both existing and incoming timestamps against current clock
        # rather than incoming ts, so historical backfills never mistake a newer
        # valid cooldown for future skew and shorten it.
        valid_values = [
            v for v in (existing, ts)
            if v is not None and v <= max_valid
        ]
        if not valid_values:
            return False
        effective_ts = max(valid_values)
        cache_base = os.path.normcase(os.path.abspath(path))
        self._clarification_mem_cache()[f"{cache_base}:{field}"] = effective_ts
        try:
            assert_cloudsave_writable(
                self._config_manager,
                operation="save",
                target=f"memory/{name}/clarification_state.json",
            )
            state = self._read_clarification_state_dict_strict(name)
            if state is None:
                logger.debug(
                    "[Persona] %s: clarification state sidecar unreadable; refusing to clobber",
                    name,
                )
                return False
            state[field] = effective_ts
            atomic_write_json(
                path, state, indent=2, ensure_ascii=False,
            )
            return True
        except (MaintenanceModeError, OSError) as exc:
            logger.debug(
                "[Persona] %s: clarification state sidecar write skipped: %s",
                name, type(exc).__name__,
            )
            return False

    async def _awrite_clarification_cooldown_at(
        self,
        name: str,
        ts: float,
        *,
        field: str = 'last_surfaced_at',
        now: float | None = None,
    ) -> bool:
        """Persist a character-wide clarification cooldown timestamp independently of queue rows.

        Stored in ``memory/{name}/clarification_state.json`` (non-cloudsave
        sidecar, moves/deletes with the character directory) with an in-memory
        fallback so reopening or consuming an offered clarification row never
        resets the pacing cap even when the sidecar write raises ``OSError``.
        """
        return await asyncio.to_thread(
            self._write_clarification_cooldown_at_sync,
            name,
            ts,
            field=field,
            now=now,
        )

    def _read_clarification_last_surfaced_at(
        self, name: str, *, now: float | None = None,
    ) -> float | None:
        """Read character-wide last actual clarification ask timestamp."""
        return self._read_clarification_cooldown_at(
            name, field='last_surfaced_at', now=now,
        )

    def _write_clarification_last_surfaced_at_sync(
        self, name: str, ts: float, *, now: float | None = None,
    ) -> bool:
        """Synchronously persist character-wide last actual clarification ask timestamp."""
        return self._write_clarification_cooldown_at_sync(
            name, ts, field='last_surfaced_at', now=now,
        )

    async def _awrite_clarification_last_surfaced_at(
        self, name: str, ts: float, *, now: float | None = None,
    ) -> bool:
        """Persist character-wide last actual clarification ask timestamp."""
        return await self._awrite_clarification_cooldown_at(
            name, ts, field='last_surfaced_at', now=now,
        )

    def get_due_clarification(
        self, name: str, *, now: float | None = None,
    ) -> dict | None:
        """Return at most one private-chat ``needs_confirm`` conflict for proactive chat.

        Read-only: never creates character directories or mutates disk state.
        Enforces three-tier pacing (character-wide ask cooldown, character-wide
        short ``[PASS]`` cooldown, and per-item re-ask cooldown), per-item max
        asks, TTL expiry, snapshot recovery fence, and live-persona freshness so
        resolved or retired entries are never asked about.
        """
        from config import (
            PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_MAX_ASKS,
            PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_TTL_DAYS,
        )

        corrections = self._read_corrections_readonly(name)
        if not corrections:
            return None

        ts = float(now if now is not None else time.time())
        char_cooldown_seconds = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * 3600.0
        item_cooldown_seconds = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * 3600.0
        pass_cooldown_seconds = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * 3600.0
        ttl_seconds = PERSONA_CLARIFICATION_TTL_DAYS * 86400.0

        # Character-wide cooldowns across the independent sidecar timestamps AND
        # all queue rows (including reopened rows if a sidecar write failed),
        # ignoring future-skewed timestamps (> now + 60s) so clock rollback or
        # cross-device skew never permanently suppresses clarifications.
        max_valid_ts = ts + 60.0
        latest_asked, latest_pass = self._read_clarification_cooldowns(
            name, now=ts,
        )
        for item in corrections:
            if not isinstance(item, dict):
                continue
            asked_ts = _row_clarification_counted_at(item)
            if (
                asked_ts is not None
                and asked_ts <= max_valid_ts
                and (latest_asked is None or asked_ts > latest_asked)
            ):
                latest_asked = asked_ts
            pass_ts = _row_clarification_pass_at(item, max_valid=max_valid_ts)
            if pass_ts is not None and (latest_pass is None or pass_ts > latest_pass):
                latest_pass = pass_ts
        if latest_asked is not None and ts - latest_asked < char_cooldown_seconds:
            return None
        if latest_pass is not None and ts - latest_pass < pass_cooldown_seconds:
            return None

        persona = self._read_persona_readonly(name)
        if persona is None:
            return None

        candidates: list[tuple[float, int, dict]] = []
        for idx, item in enumerate(corrections):
            if not is_clarification_pending(item):
                continue
            cid = _clarification_id(item)
            if not cid:
                continue
            if _is_clarification_row_settled(
                item,
                persona,
                ts,
                max_asks=PERSONA_CLARIFICATION_MAX_ASKS,
                ttl_seconds=ttl_seconds,
            ):
                continue
            counted_ts = _row_clarification_counted_at(item)
            if (
                counted_ts is not None
                and counted_ts <= max_valid_ts
                and ts - counted_ts < item_cooldown_seconds
            ):
                continue
            marked_ts = _parse_clarification_ts(
                item.get('clarification_marked_at')
                or item.get('queued_at')
                or item.get('created_at')
            )
            candidates.append((marked_ts if marked_ts is not None else 0.0, idx, item))

        if not candidates:
            return None

        candidates.sort(key=lambda entry: (entry[0], entry[1]))
        for _, _, chosen in candidates:
            rendered = _renderable_clarification_pair(chosen)
            if rendered is None:
                continue
            old_text, new_text = rendered
            return {
                "id": _clarification_id(chosen),
                "old_text": old_text,
                "new_text": new_text,
                "entity": str(chosen.get('entity') or '').strip(),
            }
        return None

    async def aget_due_clarification(
        self, name: str, *, now: float | None = None,
    ) -> dict | None:
        """Async wrapper around ``get_due_clarification``."""
        return await asyncio.to_thread(self.get_due_clarification, name, now=now)

    async def amark_clarification_surfaced(
        self,
        name: str,
        clarification_ids: list[str],
        *,
        count_ask: bool = True,
        now: float | None = None,
    ) -> list[str]:
        """Record that proactive chat offered or delivered these clarifications.

        ``count_ask=False`` starts the short character-wide ``[PASS]`` cooldown
        (``PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS``) without consuming one of
        the ``PERSONA_CLARIFICATION_MAX_ASKS`` attempts (used when the proactive
        model replied ``[PASS]`` or before delivery commits).
        ``count_ask=True`` (default, called when a proactive message is
        delivered) starts both the character-wide ask cooldown
        (``PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS``) and the per-item
        re-ask cooldown (``PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS``),
        incrementing ``clarification_ask_count`` at most once per item cooldown
        window using ``clarification_last_counted_at`` for retry idempotency.
        Rows reaching max asks stay on disk until their character-wide cooldown
        elapses, and rows reopened between ``/followup_topics`` and
        ``/record_surfaced`` still persist the corresponding sidecar cooldown.
        """
        from config import (
            PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_MAX_ASKS,
            PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_TTL_DAYS,
        )

        wanted = {
            item.strip() for item in (clarification_ids or [])
            if isinstance(item, str) and item.strip()
        }
        if not name or not wanted:
            return []
        ts = float(now if now is not None else time.time())
        char_cooldown_seconds = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * 3600.0
        item_cooldown_seconds = PERSONA_CLARIFICATION_ITEM_COOLDOWN_HOURS * 3600.0
        pass_cooldown_seconds = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * 3600.0
        ttl_seconds = PERSONA_CLARIFICATION_TTL_DAYS * 86400.0
        cooldown_field = 'last_surfaced_at' if count_ask else 'last_pass_at'

        async with self._get_alock(name):
            path = self._corrections_path_readonly(name)
            if not path:
                return []
            # Honor the long-term snapshot recovery fence before mutating
            # persona_corrections.json so a partial recovery view is never
            # rewritten back to disk.
            raw = await asyncio.to_thread(self._read_corrections_readonly, name)
            if not isinstance(raw, list):
                return []

            matched_ids: list[str] = []
            already_recorded_ids: list[str] = []
            reopened_race_ids: list[str] = []
            ambiguous_receipt_ids: list[str] = []
            updated: list[dict] = []
            pruned_settled_rows: list[dict] = []
            receipt_candidate_counts: dict[str, int] = {}
            ambiguous_wanted_ids: set[str] = set()
            for item in raw:
                if not _may_have_in_flight_clarification_receipt(item):
                    continue
                cid = _clarification_id(item)
                ambig_aliases = _row_ambiguous_clarification_receipt_ids(item)
                for tok in ambig_aliases:
                    if tok in wanted:
                        ambiguous_wanted_ids.add(tok)
                for tok in {
                    t for t in (cid, *_row_clarification_receipt_ids(item), *ambig_aliases)
                    if t and t in wanted
                }:
                    receipt_candidate_counts[tok] = receipt_candidate_counts.get(tok, 0) + 1
            ambiguous_wanted_ids.update(
                tok for tok, count in receipt_candidate_counts.items() if count > 1
            )
            used_clarification_cids: set[str] = set()
            if ambiguous_wanted_ids:
                used_clarification_cids = {
                    tok
                    for row in raw
                    if isinstance(row, dict)
                    for tok in (
                        str(row.get('correction_id') or '').strip(),
                        str(row.get('id') or '').strip(),
                        *_row_clarification_receipt_ids(row),
                        *_row_ambiguous_clarification_receipt_ids(row),
                    )
                    if tok
                }

            def _mint_fresh_clarification_cid() -> str:
                while True:
                    fresh = uuid.uuid4().hex
                    if fresh not in used_clarification_cids:
                        used_clarification_cids.add(fresh)
                        return fresh

            ambiguous_reassigned = False
            unpersisted_ambiguous_ids: set[str] = set()
            persona = await asyncio.to_thread(self._read_persona_readonly, name)
            for item in raw:
                cid = _clarification_id(item)
                row_matched_tokens = list(dict.fromkeys(
                    tok
                    for tok in (
                        cid,
                        *_row_clarification_receipt_ids(item),
                        *_row_ambiguous_clarification_receipt_ids(item),
                    )
                    if tok and tok in wanted
                ))
                if not is_clarification_pending(item):
                    if row_matched_tokens:
                        reopened_race_ids.extend(row_matched_tokens)
                    updated.append(item)
                    continue
                row_ambiguous_tokens = [
                    tok for tok in row_matched_tokens if tok in ambiguous_wanted_ids
                ]
                row_unique_tokens = [
                    tok for tok in row_matched_tokens if tok not in ambiguous_wanted_ids
                ]
                working_item = item
                if row_ambiguous_tokens:
                    # Multiple clarification rows share these receipt tokens (or
                    # did before a sibling was pruned): never increment per-item
                    # ask counts for them, persist every ambiguous matched token
                    # on every matching row (whether matched via live ID or alias)
                    # so pruning a sibling cannot later re-enable per-item counting,
                    # and rotate any colliding live ID to a fresh unique ID.
                    ambiguous_receipt_ids.extend(row_ambiguous_tokens)
                    existing_ambig_aliases = set(
                        _row_ambiguous_clarification_receipt_ids(working_item)
                    )
                    missing_ambig_tokens = [
                        tok for tok in row_ambiguous_tokens
                        if tok not in existing_ambig_aliases
                    ]
                    needs_live_rotation = bool(cid and cid in row_ambiguous_tokens)
                    if missing_ambig_tokens or needs_live_rotation:
                        working_item = dict(working_item)
                        for tok in missing_ambig_tokens:
                            _add_clarification_receipt_id(
                                working_item, tok, ambiguous=True,
                            )
                            unpersisted_ambiguous_ids.add(tok)
                        if needs_live_rotation:
                            working_item['correction_id'] = _mint_fresh_clarification_cid()
                            unpersisted_ambiguous_ids.add(cid)
                        ambiguous_reassigned = True
                    if not row_unique_tokens:
                        updated.append(working_item)
                        continue
                ask_count = safe_int_field(working_item, 'clarification_ask_count')
                surfaced_ts = _parse_clarification_ts(
                    working_item.get('clarification_last_surfaced_at')
                )
                counted_ts = _row_clarification_counted_at(working_item)
                pass_ts = _row_clarification_pass_at(working_item, max_valid=ts + 60.0)
                pass_in_cooldown = (
                    surfaced_ts is not None
                    and surfaced_ts <= ts + 60.0
                    and ts - surfaced_ts < pass_cooldown_seconds
                )
                asked_in_char_cooldown = (
                    counted_ts is not None
                    and counted_ts <= ts + 60.0
                    and ts - counted_ts < char_cooldown_seconds
                )
                counted_in_item_cooldown = (
                    counted_ts is not None
                    and counted_ts <= ts + 60.0
                    and ts - counted_ts < item_cooldown_seconds
                )
                in_prune_hold = asked_in_char_cooldown or (
                    pass_ts is not None and ts - pass_ts < pass_cooldown_seconds
                )
                if row_unique_tokens:
                    if not count_ask:
                        if pass_in_cooldown or counted_in_item_cooldown:
                            already_recorded_ids.extend(row_unique_tokens)
                            updated.append(working_item)
                            continue
                        row = dict(working_item)
                        # Migrate legacy row's prior counted timestamp before
                        # overwriting clarification_last_surfaced_at so a
                        # committed delivery moments later still increments
                        # ask_count instead of mistaking ts for counted_ts.
                        if (
                            ask_count > 0
                            and _parse_clarification_ts(row.get('clarification_last_counted_at')) is None
                            and surfaced_ts is not None
                        ):
                            row['clarification_last_counted_at'] = surfaced_ts
                        row['clarification_last_surfaced_at'] = ts
                        matched_ids.extend(row_unique_tokens)
                        updated.append(row)
                        continue
                    if counted_in_item_cooldown:
                        # Retry of an already-counted delivery inside the active
                        # per-item cooldown window: acknowledge without double-counting.
                        already_recorded_ids.extend(row_unique_tokens)
                        updated.append(working_item)
                        continue
                    if ask_count < PERSONA_CLARIFICATION_MAX_ASKS:
                        row = dict(working_item)
                        row['clarification_ask_count'] = ask_count + 1
                        row['clarification_last_surfaced_at'] = ts
                        row['clarification_last_counted_at'] = ts
                        matched_ids.extend(row_unique_tokens)
                        updated.append(row)
                        continue
                # Only prune unrelated settled rows when a consistent persona
                # snapshot is readable (never prune during snapshot recovery).
                if (
                    persona is not None
                    and not in_prune_hold
                    and not row_ambiguous_tokens
                    and _is_clarification_row_settled(
                        working_item,
                        persona,
                        ts,
                        max_asks=PERSONA_CLARIFICATION_MAX_ASKS,
                        ttl_seconds=ttl_seconds,
                    )
                ):
                    pruned_settled_rows.append(working_item)
                    continue
                updated.append(working_item)

            matched_ids = list(dict.fromkeys(matched_ids))
            already_recorded_ids = list(dict.fromkeys(already_recorded_ids))
            ambiguous_receipt_ids = list(dict.fromkeys(ambiguous_receipt_ids))
            handled_surfaced = (
                set(matched_ids)
                | set(already_recorded_ids)
                | set(ambiguous_receipt_ids)
            )
            reopened_race_ids = list(dict.fromkeys(
                r for r in reopened_race_ids if r not in handled_surfaced
            ))
            if ambiguous_receipt_ids:
                logger.warning(
                    "[Persona] %s: ambiguous clarification receipt matched multiple rows; "
                    "recording character cooldown only ids=%s",
                    name, ambiguous_receipt_ids,
                )

            if not matched_ids and not ambiguous_reassigned:
                if reopened_race_ids or ambiguous_receipt_ids:
                    await self._awrite_clarification_cooldown_at(
                        name, ts, field=cooldown_field, now=ts,
                    )
                return already_recorded_ids + reopened_race_ids + ambiguous_receipt_ids
            if pruned_settled_rows:
                saved_settled = await asyncio.to_thread(
                    self._record_settled_clarification_rows_sync,
                    name,
                    pruned_settled_rows,
                    persona,
                    ts=ts,
                )
                if not saved_settled:
                    updated.extend(pruned_settled_rows)
                else:
                    _preserve_pruned_clarification_ambiguity(
                        pruned_settled_rows, updated,
                    )
            try:
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{name}/persona_corrections.json",
                )
                await await_retirement(
                    atomic_write_json_async(
                        path, updated, indent=2, ensure_ascii=False,
                    )
                )
            except (MaintenanceModeError, OSError) as exc:
                logger.warning(
                    "[Persona] %s: clarification surfaced write failed: %s",
                    name, type(exc).__name__,
                )
                persisted_ambiguous_ids = [
                    tok for tok in ambiguous_receipt_ids
                    if tok not in unpersisted_ambiguous_ids
                ]
                if not matched_ids and (reopened_race_ids or ambiguous_receipt_ids):
                    await self._awrite_clarification_cooldown_at(
                        name, ts, field=cooldown_field, now=ts,
                    )
                    return already_recorded_ids + reopened_race_ids + persisted_ambiguous_ids
                return already_recorded_ids
            await self._awrite_clarification_cooldown_at(
                name, ts, field=cooldown_field, now=ts,
            )
            logger.info(
                "[Persona] %s: recorded clarification surfaced count=%d count_ask=%s ids=%s",
                name, len(matched_ids), count_ask, matched_ids,
            )
            return matched_ids + already_recorded_ids + reopened_race_ids + ambiguous_receipt_ids

    async def aprune_settled_clarifications(
        self, name: str, *, now: float | None = None,
    ) -> int:
        """Prune settled ``needs_confirm`` rows whose character-wide cooldown has elapsed."""
        from config import (
            PERSONA_CLARIFICATION_MAX_ASKS,
            PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS,
            PERSONA_CLARIFICATION_TTL_DAYS,
        )

        if not name:
            return 0
        ts = float(now if now is not None else time.time())
        char_cooldown_seconds = PERSONA_CLARIFICATION_SURFACE_COOLDOWN_HOURS * 3600.0
        pass_cooldown_seconds = PERSONA_CLARIFICATION_PASS_COOLDOWN_HOURS * 3600.0
        ttl_seconds = PERSONA_CLARIFICATION_TTL_DAYS * 86400.0

        async with self._get_alock(name):
            path = self._corrections_path_readonly(name)
            if not path or not await asyncio.to_thread(os.path.exists, path):
                return 0
            # Honor the snapshot recovery fence: abort pruning whenever a
            # consistent persona view cannot be read.
            persona = await asyncio.to_thread(self._read_persona_readonly, name)
            if persona is None:
                return 0
            raw = await asyncio.to_thread(self._read_corrections_readonly, name)
            if not isinstance(raw, list) or not any(
                is_clarification_pending(item) or is_pending_settle_sync(item)
                for item in raw
            ):
                return 0
            pruned_entries: list[tuple[int, dict]] = []
            pending_sync_entries: list[tuple[int, dict]] = []
            for idx, item in enumerate(raw):
                if is_pending_settle_sync(item):
                    pending_sync_entries.append((idx, item))
                    continue
                if not is_clarification_pending(item):
                    continue
                counted_ts = _row_clarification_counted_at(item)
                pass_ts = _row_clarification_pass_at(item, max_valid=ts + 60.0)
                in_prune_hold = (
                    (
                        counted_ts is not None
                        and counted_ts <= ts + 60.0
                        and ts - counted_ts < char_cooldown_seconds
                    )
                    or (pass_ts is not None and ts - pass_ts < pass_cooldown_seconds)
                )
                if not in_prune_hold and _is_clarification_row_settled(
                    item,
                    persona,
                    ts,
                    max_asks=PERSONA_CLARIFICATION_MAX_ASKS,
                    ttl_seconds=ttl_seconds,
                ):
                    pruned_entries.append((idx, item))
            if not pruned_entries and not pending_sync_entries:
                return 0
            remove_positions: set[int] = set()
            if pending_sync_entries:
                synced_pending = await asyncio.to_thread(
                    self._sync_reopened_settled_markers_sync,
                    name,
                    [row for _, row in pending_sync_entries],
                    persona,
                    ts=ts,
                )
                if synced_pending:
                    remove_positions.update(idx for idx, _ in pending_sync_entries)
            if pruned_entries:
                # Persist settled watermarks into clarification_state.json BEFORE
                # removing the pruned rows so unchanged reflection evidence cannot
                # recreate the expired conflict with reset TTL/ask_count.
                saved_settled = await asyncio.to_thread(
                    self._record_settled_clarification_rows_sync,
                    name,
                    [row for _, row in pruned_entries],
                    persona,
                    ts=ts,
                )
                if saved_settled:
                    remove_positions.update(idx for idx, _ in pruned_entries)
            if not remove_positions:
                return 0
            pending_remove_indices = {
                idx for idx, _ in pending_sync_entries if idx in remove_positions
            }
            if pending_remove_indices and _has_target_ambiguous_identities(
                raw, pending_remove_indices,
            ):
                # Disambiguate any duplicate explicit IDs shared with a pruned
                # pending_settle_sync row BEFORE dropping that row so its
                # already-committed persona marker cannot later match an
                # unapplied sibling.
                _backfill_ambiguous_correction_ids(
                    raw, pending_remove_indices, persona=persona,
                )
                remaining_ambiguous = _find_ambiguous_correction_identities(raw)
                unresolved_pruned_identities = {
                    ident
                    for idx in pending_remove_indices
                    if (ident := _correction_queue_identity(raw[idx])) is not None
                    and ident in remaining_ambiguous
                }
                if unresolved_pruned_identities:
                    for idx, item in enumerate(raw):
                        if idx in remove_positions or not isinstance(item, dict):
                            continue
                        item_ident = _correction_queue_identity(item)
                        if item_ident not in unresolved_pruned_identities:
                            continue
                        if is_clarification_pending(item):
                            continue
                        scope_info = _resolve_correction_item_scope(item)
                        item_cid = item_ident[1] if item_ident[0] == 'id' else ''
                        if (
                            item_cid
                            and scope_info is not None
                            and _is_correction_already_applied(
                                persona, scope_info[0], scope_info[1], item_cid,
                            )
                        ):
                            item['ambiguous_replay_id'] = True
            kept = [item for idx, item in enumerate(raw) if idx not in remove_positions]
            removed_clr_rows = [
                raw[idx] for idx in sorted(remove_positions)
                if _may_have_in_flight_clarification_receipt(raw[idx])
            ]
            if removed_clr_rows:
                _preserve_pruned_clarification_ambiguity(removed_clr_rows, kept)
            removed = len(remove_positions)
            try:
                assert_cloudsave_writable(
                    self._config_manager,
                    operation="save",
                    target=f"memory/{name}/persona_corrections.json",
                )
                await await_retirement(
                    atomic_write_json_async(
                        path, kept, indent=2, ensure_ascii=False,
                    )
                )
            except (MaintenanceModeError, OSError) as exc:
                logger.debug(
                    "[Persona] %s: prune settled clarifications skipped: %s",
                    name, type(exc).__name__,
                )
                return 0
            logger.info(
                "[Persona] %s: pruned %d settled clarification rows, remaining=%d",
                name, removed, len(kept),
            )
            return removed
