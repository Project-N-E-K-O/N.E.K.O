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

"""What a recalled entry replaced: its earlier wording and when it was replaced.

After the user changes their mind every layer keeps the new wording only, so
the model cannot tell what was said before or when it changed. The layers do
record who replaced whom; this module reads that record for the entries a
recall is about to return and stamps the result on them (``_prior``), for
``memory.recall_render`` to show as a line under the entry.

Two layers keep the earlier wording where a recall already holds it:

* a reflection that overturned older ones lists them in ``supersedes``; each
  of those stays in ``reflections.json``, retired, with
  ``permanent_suppression.superseded_by`` naming the new one
  (``ReflectionSynthesisMixin._retire_superseded_locked``). Recall loads the
  whole file to build its pools, so the retired rows are in memory;
* a persona entry carries its own ``version_history``.

Facts are not covered: the loser of a fact dedup goes to cold storage
(``FactStore.aarchive_arbitrated_facts``), whose wording only restore, export
and erasure may read, and the survivor keeps its id alone.

Nothing here reads a file, calls a model or follows a chain: only what the
recalled entry itself replaced is looked at, newest first.

What is never offered as a prior:

* an entry retired for any other reason (merged, hollow, stale ...) or one
  that was denied or archived since, and a row that is gone - a subject that
  was forgotten has its reflections and persona entries deleted, retired ones
  included, so nothing is left to show;
* a row outside the scope this recall may read: a prior must belong to the
  very subject (or to the private corpus) of the entry it hangs under. That
  entry is in the pool only because ``filter_entries_for_subjects`` let it
  through, and the filter decides by subject alone, so the same call lets the
  prior through too; a row with a partial subject descriptor belongs nowhere;
* a persona wording replaced for a reason other than a correction (refine or
  introspection rewording, merges, the user's own edits in the memory
  browser), or anything older than a manual edit: once the user rewrote the
  entry by hand its earlier history is theirs to bring up. The stored
  ``reason`` only selects; it is an internal code or a model's free text and
  is never shown;
* a persona wording that is not known to be the same speaker's as the entry
  it hangs under (``_same_speaker``): one another speaker said, one of mixed
  provenance, and one whose snapshot does not say who said it while the
  write path that made it does not vouch for that either - which includes
  every history row of an entry read back from a long-term sync snapshot,
  since the snapshot carries no speaker.
"""

from __future__ import annotations

from collections.abc import Iterable, Sequence
from datetime import datetime

# Persona ``version_history`` reasons that mean "what this entry said was
# replaced by a newer statement": the automatic correction and the two ways
# the user settles a pending one in favour of the new wording.
PERSONA_REPLACED_REASONS = frozenset({
    'correction',
    'manual_correction_keep_new',
    'manual_correction_merge',
})
# The user rewrote or restored the entry by hand in the memory browser.
PERSONA_MANUAL_REASONS = frozenset({'manual_edit', 'manual_merge', 'manual_restore'})
# Snapshots of these reasons name their speaker only when there is one
# (``_history_snapshot`` in ``memory.persona.corrections``), so a missing
# ``speaker_id`` means "no speaker known". Every other accepted reason must
# carry the key, ``None`` included: ``aresolve_correction_manual`` used to
# write no speaker at all while handing the entry to the new speaker, and such
# a snapshot may hold anybody's wording.
PERSONA_SPEAKER_IMPLIED_REASONS = frozenset({'correction'})
# An entry read back from a long-term sync snapshot carries the sender's
# metadata under this key. The snapshot has no field for who said a history
# row (or the entry), so on such an entry a row that names no speaker says
# nothing about who said it, whatever its reason.
SYNC_METADATA_KEY = '_sync_metadata'

PRIOR_KEY = '_prior'


def _replaced_at(value) -> datetime | None:
    from memory.temporal import _parse_iso_safe, to_naive_local

    return to_naive_local(_parse_iso_safe(value))


def _wording(value) -> str:
    """The text on one line; empty for anything that is not a non-blank string."""
    return " ".join(value.split()) if isinstance(value, str) else ""


def _subject_key(entry: dict) -> tuple[str, str] | None:
    """``(key, scope)`` of a scoped row, ``('', 'legacy_private')`` for a
    private one (no subject has an empty key or that scope), None for a row
    whose subject fields are partial or malformed (it belongs nowhere)."""
    from memory.scopes import (
        LEGACY_PRIVATE_SCOPE,
        is_legacy_private_entry,
        subject_from_entry,
    )

    subject = subject_from_entry(entry)
    if subject is not None:
        return (subject.key, subject.scope)
    return ('', LEGACY_PRIVATE_SCOPE) if is_legacy_private_entry(entry) else None


def _newest(found: list[tuple[datetime, str, str]], max_lines: int) -> list[dict]:
    # Stable: equal times keep the order they were recorded in.
    found.sort(key=lambda item: item[0], reverse=True)
    return [
        {'text': text, 'replaced_at': stamp}
        for _when, text, stamp in found[:max_lines]
    ]


def _reflection_priors(hit: dict, by_subject_and_id: dict, max_lines: int) -> list[dict]:
    from memory.introspection import PERMANENT_SUPPRESSION_KEY
    from memory.recall import MemoryRecallReranker

    hit_id = hit.get('id')
    listed = hit.get('supersedes')
    owner = _subject_key(hit)
    if not hit_id or not isinstance(listed, list) or owner is None:
        return []
    current = _wording(hit.get('text'))
    found: list[tuple[datetime, str, str]] = []
    for old_id in listed:
        old = by_subject_and_id.get((owner, old_id)) if isinstance(old_id, str) else None
        if old is None or old_id == hit_id:
            continue
        marker = old.get(PERMANENT_SUPPRESSION_KEY)
        # Still retired, and retired by this very entry: a marker that was
        # lifted (the line is active again) or rewritten for another reason
        # no longer says "replaced by the entry above".
        if not isinstance(marker, dict) or marker.get('superseded_by') != hit_id:
            continue
        if old.get('status') in MemoryRecallReranker._REFLECTION_DROP_STATUSES:
            continue
        text = _wording(old.get('text'))
        stamp = marker.get('at')
        when = _replaced_at(stamp)
        if not text or text == current or when is None:
            continue
        found.append((when, text, stamp))
    return _newest(found, max_lines)


def _history_reason(row: dict):
    """The reason a snapshot was written with.

    A long-term sync snapshot has a short vocabulary of reasons and carries
    every other one as ``refine_modify`` with the original in ``detail``
    (``memory.long_term_sync``); an entry read back from a snapshot keeps
    that form. The reasons this module tells apart are read through it, so a
    manual edit still stops the walk on the device that received it. A plain
    ``refine_modify`` stays what it is.
    """
    reason = row.get('reason')
    detail = row.get('detail')
    if (
        reason == 'refine_modify'
        and isinstance(detail, str)
        and (detail in PERSONA_MANUAL_REASONS or detail in PERSONA_REPLACED_REASONS)
    ):
        return detail
    return reason


def _same_speaker(row: dict, hit: dict, reason) -> bool:
    """Whether a history snapshot is known to be the entry's own speaker's.

    "Nobody known" on both sides counts (the single-user case): no speaker
    was ever recorded, so there is no second speaker to confuse. A snapshot
    that does not state its speaker counts as "nobody" only for the reasons
    whose writer omits the key exactly then, and only on an entry that never
    went through a sync snapshot: the snapshot drops the speaker of every
    history row, another speaker's and a mixed one's included.
    """
    if row.get('speaker_provenance_mixed') or hit.get('speaker_provenance_mixed'):
        return False
    if 'speaker_id' not in row and (
        reason not in PERSONA_SPEAKER_IMPLIED_REASONS or SYNC_METADATA_KEY in hit
    ):
        return False
    return (row.get('speaker_id') or None) == (hit.get('speaker_id') or None)


def _persona_priors(hit: dict, max_lines: int) -> list[dict]:
    history = hit.get('version_history')
    if not isinstance(history, list):
        return []
    current = _wording(hit.get('text'))
    found: list[tuple[datetime, str, str]] = []
    # Newest first, so the walk can stop at the user's own edit.
    for row in reversed(history):
        if not isinstance(row, dict):
            continue
        reason = _history_reason(row)
        if reason in PERSONA_MANUAL_REASONS:
            break
        if reason not in PERSONA_REPLACED_REASONS:
            continue
        # A wording someone else said is not this entry's earlier version.
        if not _same_speaker(row, hit, reason):
            continue
        text = _wording(row.get('text'))
        stamp = row.get('replaced_at')
        when = _replaced_at(stamp)
        if not text or text == current or when is None:
            continue
        if any(text == seen for _when, seen, _stamp in found):
            continue
        found.append((when, text, stamp))
    return _newest(found, max_lines)


def attach_priors(
    hits: Iterable[dict],
    reflections: Sequence[dict] | None,
    *,
    max_lines: int,
) -> None:
    """Stamp ``_prior`` on the tier-tagged ``hits`` that replaced something.

    ``hits`` are recall's private copies (``_tag_tier``), already through the
    scope filter; the stores' rows are not touched. ``reflections`` is the
    list recall already loaded, retired rows included.

    An entry that replaced nothing costs two dict lookups; the reflection
    index is built only once a hit lists something it superseded.
    """
    if max_lines <= 0:
        return
    by_subject_and_id: dict | None = None
    for hit in hits:
        tier = hit.get('_tier')
        if tier == 'reflection':
            if not hit.get('supersedes'):
                continue
            if by_subject_and_id is None:
                by_subject_and_id = {
                    (_subject_key(row), row['id']): row for row in reflections or ()
                    if isinstance(row, dict) and isinstance(row.get('id'), str)
                }
            prior = _reflection_priors(hit, by_subject_and_id, max_lines)
        elif tier == 'persona':
            if not hit.get('version_history'):
                continue
            prior = _persona_priors(hit, max_lines)
        else:
            continue
        if prior:
            hit[PRIOR_KEY] = prior
