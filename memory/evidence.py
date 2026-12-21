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
Evidence math and derived-status helpers (docs/design/memory-evidence-rfc.md).

This module holds pure functions + background helpers only — **no constants**
(all constants live in `config/__init__.py`, RFC §3.8.2 and the §7 global
constraints).

Core design (RFC §3.1.1 / §3.5.1):
- Decay is **computed at read time**, not a state transition; each time a
  caller reads an entry it obtains effective values via `evidence_score()` /
  `effective_*()`.
- rein and disp have independent timestamps `rein_last_signal_at` /
  `disp_last_signal_at`; a signal on one side does not affect the other
  side's decay clock (scenario described at the end of §3.1.1).
- Entries with `protected=True` (character_card source) get `float('inf')`
  from evidence_score — never evicted / archived / squeezed out by budget.
"""
from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import re
from datetime import datetime

from config import (
    EVIDENCE_ARCHIVE_THRESHOLD,
    EVIDENCE_CONFIRMED_THRESHOLD,
    EVIDENCE_DISP_HALF_LIFE_DAYS,
    EVIDENCE_PROMOTED_THRESHOLD,
    EVIDENCE_REIN_HALF_LIFE_DAYS,
    EVIDENCE_REINFORCEMENT_CAP,
    SCOPED_OBSERVED_DAYS_MAX,
    SCOPED_PROMOTION_MIN_AGE_DAYS,
    SCOPED_PROMOTION_MIN_OBSERVED_DAYS,
    USER_FACT_REINFORCE_COMBO_BONUS,
    USER_FACT_REINFORCE_COMBO_THRESHOLD,
)

__all__ = [
    "effective_reinforcement",
    "effective_disputation",
    "evidence_score",
    "derive_status",
    "maybe_mark_sub_zero",
    "initial_reinforcement_from_importance",
    "compute_evidence_snapshot",
    "is_ai_disclosure",
    "count_fact_sources",
    "merge_fact_source_counts",
    "counted_fact_ids",
    "is_withdrawn_fact",
    "current_fact_source_counts",
    "awaits_user_signal",
    "others_fact_days",
    "merge_observed_days",
    "observed_days",
    "has_others_backing",
    "scoped_promotion_ready",
]

# Note: RFC §3.10 funnel analytics (`funnel_counts`) lives in the sibling
# module `memory.evidence_analytics`, NOT here.  It does file IO and pulls
# in `utils.config_manager`; per RFC §3.8.2 / §7 this module must stay
# pure-function with no stateful imports, so callers must
#   from memory.evidence_analytics import funnel_counts
# directly.


# Source value shared by `aapply_signal` dispatchers to trigger combo logic.
# Kept as a string to avoid circular import with memory/event_log.py
# where EVIDENCE_SOURCE_USER_FACT is defined (evidence.py is loaded earlier
# in the memory package graph).
_SOURCE_USER_FACT = "user_fact"
# check_feedback "confirmed" (EVIDENCE_SOURCE_USER_CONFIRM), same reason.
_SOURCE_USER_CONFIRM = "user_confirm"
MANUAL_REFLECTION_CONFIRM_POINTS = 1.5

# Fact ``source`` of the AI's own statements (memory.facts.FactStore._SOURCE_VALUES).
_FACT_SOURCE_AI = "ai_disclosure"


def is_ai_disclosure(fact: dict) -> bool:
    """Whether a fact records the AI's own words rather than the user's.

    A fact without ``source`` predates the field and counts as the user's,
    the same default the fact store applies.
    """
    return isinstance(fact, dict) and fact.get("source") == _FACT_SOURCE_AI


def count_fact_sources(facts) -> dict:
    """``{'user': n, 'ai': m}`` for the facts a reflection is built on."""
    ai = sum(1 for f in facts or () if is_ai_disclosure(f))
    total = sum(1 for f in facts or () if isinstance(f, dict))
    return {"user": total - ai, "ai": ai}


def counted_fact_ids(entry: dict) -> set[str]:
    """Ids of the facts already in ``entry``'s ``fact_source_counts``.

    Synthesis counts only the facts a reflection rests on (``based_on``)
    while ``source_fact_ids`` keeps the whole absorbed batch, so a later
    refine that absorbs another fact of that batch must dedupe against this,
    not against ``source_fact_ids``. Entries without the record counted the
    whole of ``source_fact_ids``.
    """
    if not isinstance(entry, dict):
        return set()
    ids = entry.get("counted_fact_ids")
    if not isinstance(ids, list):
        ids = entry.get("source_fact_ids") or []
    return {fid for fid in ids if isinstance(fid, str)}


def merge_fact_source_counts(entries, extra_facts=()) -> dict | None:
    """Source counts of an entry built from ``entries`` plus ``extra_facts``.

    None when any entry has no counts (it predates them): a partial sum
    would claim a mix nobody counted, and no counts means no gate.
    """
    total = {"user": 0, "ai": 0}
    for entry in entries or ():
        counts = entry.get("fact_source_counts") if isinstance(entry, dict) else None
        if not isinstance(counts, dict):
            return None
        for key in total:
            try:
                total[key] += max(int(counts.get(key, 0) or 0), 0)
            except (TypeError, ValueError):
                return None
    extra = count_fact_sources(extra_facts)
    for key in total:
        total[key] += extra[key]
    return total


def is_withdrawn_fact(fact: dict) -> bool:
    """Whether dedup arbitration took the fact back without another fact replacing it.

    The same rows a learned-memory snapshot publishes as ``retracted``.
    """
    return (
        isinstance(fact, dict)
        and bool(fact.get("arbitration_archived_at"))
        and not fact.get("superseded_by")
    )


def current_fact_source_counts(entry: dict, facts_by_id) -> dict | None:
    """``entry``'s source counts by the facts as they stand now.

    A fact withdrawn since the counts were saved no longer counts, and one
    since recognized as the user's own words counts as the user's. The
    saved counts are used when any counted fact is not in ``facts_by_id``,
    or when it is None: a partial recount would claim a mix nobody counted.
    None when the entry has no counts at all (it predates them).
    """
    counts = entry.get("fact_source_counts") if isinstance(entry, dict) else None
    if not isinstance(counts, dict) or not facts_by_id:
        return counts if isinstance(counts, dict) else None
    ids = counted_fact_ids(entry)
    if not ids or any(fid not in facts_by_id for fid in ids):
        return counts
    return count_fact_sources(
        [facts_by_id[fid] for fid in ids if not is_withdrawn_fact(facts_by_id[fid])]
    )


def awaits_user_signal(entry: dict, facts_by_id=None) -> bool:
    """Whether a reflection rests only on the AI's own words and the user has
    not backed it yet.

    Such a reflection is not confirmed or promoted by score and is not shown
    in the chat prompt while pending; the AI may still bring it up, which is
    how the user gets to confirm it. Backing means an explicit confirmation
    (``user_confirm_count``) or a reinforcement from the user's own words
    (``user_fact_reinforce_count``); an "engaged" reply does not count.
    Entries without ``fact_source_counts`` predate the accounting and are
    never held back.

    With ``facts_by_id`` (every fact of the character by id, archived ones
    included) the sources are counted as the facts stand now
    (``current_fact_source_counts``); without it, as they were saved.
    """
    if not isinstance(entry, dict):
        return False
    counts = current_fact_source_counts(entry, facts_by_id)
    if not isinstance(counts, dict):
        return False
    try:
        user = int(counts.get("user", 0) or 0)
        ai = int(counts.get("ai", 0) or 0)
        confirms = int(entry.get("user_confirm_count", 0) or 0)
        reinforces = int(entry.get("user_fact_reinforce_count", 0) or 0)
    except (TypeError, ValueError):
        return False
    if user > 0 or ai <= 0:
        return False
    return confirms <= 0 and reinforces <= 0


def _record_day(ts) -> str | None:
    """Local calendar day (``YYYY-MM-DD``) of an ISO timestamp; None if unusable."""
    if not isinstance(ts, str) or not ts:
        return None
    try:
        parsed = datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return None
    if parsed.tzinfo is not None:
        parsed = parsed.astimezone().replace(tzinfo=None)
    return parsed.date().isoformat()


def others_fact_days(facts) -> list[str]:
    """Record days of the facts that are not the character's own words.

    A scoped reflection is "seen" on the day a fact behind it was recorded;
    the character restating itself is no sighting (``is_ai_disclosure``).
    Sorted, unique.
    """
    days = {
        day for day in (
            _record_day(f.get("created_at")) for f in facts or ()
            if isinstance(f, dict) and not is_ai_disclosure(f)
        ) if day
    }
    return sorted(days)


def merge_observed_days(*day_lists) -> list[str]:
    """Union of observation-day lists, sorted.

    Bounded by ``SCOPED_OBSERVED_DAYS_MAX``: the first day and the latest
    ones are kept, which is all the promotion gate reads (how many, and the
    first).
    """
    days = sorted({
        day for days in day_lists for day in days or ()
        if isinstance(day, str) and day
    })
    limit = max(int(SCOPED_OBSERVED_DAYS_MAX), 2)
    if len(days) > limit:
        days = days[:1] + days[-(limit - 1):]
    return days


def observed_days(entry: dict) -> list[str]:
    """The days a scoped reflection was seen in others' words.

    Recorded as ``observed_days`` since the promotion gate exists. Older
    lines count their creation day once, unless their source counts say
    they rest only on the character's own words.
    """
    if not isinstance(entry, dict):
        return []
    days = entry.get("observed_days")
    if isinstance(days, list):
        return merge_observed_days(days)
    if not has_others_backing(entry):
        return []
    day = _record_day(entry.get("created_at"))
    return [day] if day else []


def has_others_backing(entry: dict) -> bool:
    """Whether at least one fact behind ``entry`` is not the character's own
    words. Entries without ``fact_source_counts`` predate the accounting and
    count as backed, the same default ``awaits_user_signal`` applies.
    """
    if not isinstance(entry, dict):
        return False
    counts = entry.get("fact_source_counts")
    if not isinstance(counts, dict):
        return True
    try:
        return int(counts.get("user", 0) or 0) > 0
    except (TypeError, ValueError):
        return True


def scoped_promotion_ready(entry: dict, now: datetime) -> bool:
    """Whether a scoped reflection was seen often enough, long enough, to be
    written into its subject's persona: on ``SCOPED_PROMOTION_MIN_OBSERVED_DAYS``
    distinct days, the first of them ``SCOPED_PROMOTION_MIN_AGE_DAYS`` ago.
    """
    days = observed_days(entry)
    if len(days) < SCOPED_PROMOTION_MIN_OBSERVED_DAYS:
        return False
    try:
        first = datetime.fromisoformat(days[0]).date()
    except (ValueError, TypeError):
        return False
    return (now.date() - first).days >= SCOPED_PROMOTION_MIN_AGE_DAYS


# Compact tuple-based tiers avoid an if chain: [(importance_threshold, rein), ...].
# importance >= threshold yields that initial reinforcement seed;
# use the first descending match and skip the rest.
# RFC section 3.1.2 originally started all reflections at score=0; this exception
# uses fact importance to encourage pivotal reflections (nicknames/identity/explicit remember requests)
# so fewer user_fact reinforcements are needed to cross CONFIRMED/PROMOTED thresholds.
# User-specified thresholds: 10->0.8, 9->0.6, 8->0.4, 7->0.2, <=6->0.0.
_IMPORTANCE_TO_INITIAL_REIN: tuple[tuple[int, float], ...] = (
    (10, 0.8),
    (9, 0.6),
    (8, 0.4),
    (7, 0.2),
)


def initial_reinforcement_from_importance(max_importance: int) -> float:
    """Map the MAX importance among a reflection's source facts to an
    initial `reinforcement` seed.

    Rationale: high-importance facts (nicknames, IDs, critical relationship
    markers, or user-flagged "请记住 X" / "remember X") should fast-track through
    the pending→confirmed→promoted pipeline without waiting for multiple
    natural reinforcement cycles. Low-importance noise still starts at 0.

    Thresholds are MAX-based (not avg / sum) because one high-importance
    fact in the batch is enough to mark the synthesized reflection as
    important; averaging would dilute that signal.
    """  # noqa: DOCSTRING_CJK
    try:
        imp = int(max_importance)
    except (ValueError, TypeError):
        return 0.0
    for threshold, seed in _IMPORTANCE_TO_INITIAL_REIN:
        if imp >= threshold:
            return seed
    return 0.0


def _age_days(ts: str | None, now: datetime) -> float:
    """Return age in days for an ISO8601 timestamp; 0 if ts is falsy/invalid."""
    if not ts:
        return 0.0
    try:
        parsed = datetime.fromisoformat(ts)
    except (ValueError, TypeError):
        return 0.0
    delta = (now - parsed).total_seconds()
    if delta <= 0:
        # Clock rollback or future timestamps (migration/tests): age=0, without decay.
        return 0.0
    return delta / 86400


def effective_reinforcement(entry: dict, now: datetime) -> float:
    """Compute decayed reinforcement value at `now`.

    Independent timestamps: `rein_last_signal_at` is only reset when the
    reinforcement side is touched; `disp` events do not affect this
    computation (§3.1.1).

    Stored values above ``EVIDENCE_REINFORCEMENT_CAP`` (written before the
    cap existed) count as the cap.
    """
    r = min(float(entry.get("reinforcement", 0.0) or 0.0), EVIDENCE_REINFORCEMENT_CAP)
    if r == 0.0:
        return r
    age = _age_days(entry.get("rein_last_signal_at"), now)
    if age == 0.0:
        return r
    return r * (0.5 ** (age / EVIDENCE_REIN_HALF_LIFE_DAYS))


def effective_disputation(entry: dict, now: datetime) -> float:
    """Compute decayed disputation value at `now`. Symmetric to rein."""
    d = float(entry.get("disputation", 0.0) or 0.0)
    if d == 0.0:
        return d
    age = _age_days(entry.get("disp_last_signal_at"), now)
    if age == 0.0:
        return d
    return d * (0.5 ** (age / EVIDENCE_DISP_HALF_LIFE_DAYS))


def evidence_score(entry: dict, now: datetime) -> float:
    """Net evidence strength (+rein -disp) at `now`.

    Entries with `protected=True` return `float('inf')` — character_card
    entries are never archived / budget-evicted; semantics in §3.5.7.
    """
    if entry.get("protected"):
        return float("inf")
    return effective_reinforcement(entry, now) - effective_disputation(entry, now)


def derive_status(entry: dict, now: datetime) -> str:
    """Map evidence_score to derived status tier (§3.1.4 table).

    Returns one of: 'archive_candidate' | 'pending' | 'confirmed' | 'promoted'.
    Note: 'archive_candidate' is a DERIVED semantic label, not a storage
    field; actual archival requires `sub_zero_days >= EVIDENCE_ARCHIVE_DAYS`
    (§3.5.3), which is orthogonal.
    """
    s = evidence_score(entry, now)
    if s >= EVIDENCE_PROMOTED_THRESHOLD:
        return "promoted"
    if s >= EVIDENCE_CONFIRMED_THRESHOLD:
        return "confirmed"
    if s <= EVIDENCE_ARCHIVE_THRESHOLD:
        return "archive_candidate"
    return "pending"


def fact_vote_key(fact_id, subject):
    return f"{subject or ''}:{fact_id}" if fact_id else None


# A settings restore can precede rebuilding the mobile chat index.
_MOBILE_VOTE_MESSAGE = re.compile(
    r'(?:recent:|chat-sync-(?:[0-9a-f]{32}|[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12})-[0-9a-f]{32}-)([0-9a-f]{32})'
)


def vote_message_identity(mid):
    if isinstance(mid, str) and (match := _MOBILE_VOTE_MESSAGE.fullmatch(mid)):
        return 'sync:' + match[1]
    return mid


def vote_message_ids(messages):
    """Compare original chats without rewriting the evidence frozen in a receipt."""
    return {vote_message_identity(mid) for mid in messages}


def legacy_single_chat_votes(facts, cold_ids=()):
    """Recover a vote only when a sender's fact ID names one judged private chat."""
    votes = {}
    seen = set(cold_ids)
    for fid, subject, meta in facts:
        messages = meta.get('sourceMessageIds', [])
        if fid in seen:
            votes.pop(fid, None)
        elif len(vote_message_ids(messages)) == 1 and meta.get('signalJudged', True) and meta.get('source') != 'ai_disclosure':
            votes[fid] = {'subject': subject, 'factId': fid, 'sourceMessageIds': list(messages)}
        seen.add(fid)
    return votes


def recorded_fact_votes(entry):
    """Only frozen vote receipts can establish which chats a target already judged."""
    fact_ids, messages = set(), set()
    for row in (entry.get('_local_fact_votes') or {}).values():
        fact_ids.add((row.get('subject'), row['id']))
        messages.update(row.get('sourceMessageIds') or [])
    for row in (entry.get('_sync_metadata') or {}).get('signalVotes', []):
        fact_ids.add((row['subject'], row['factId']))
        messages.update(row['sourceMessageIds'])
    return fact_ids, vote_message_ids(messages)


def fact_vote_covered(recorded, subject, fact_id, messages):
    ids, seen = recorded
    return (subject, fact_id) in ids or bool(messages) and seen.issuperset(vote_message_ids(messages))


def fact_combo_bonus(start, count):
    before = max(0, start - USER_FACT_REINFORCE_COMBO_THRESHOLD)
    after = max(0, start + count - USER_FACT_REINFORCE_COMBO_THRESHOLD)
    return (after - before) * USER_FACT_REINFORCE_COMBO_BONUS


def remember_fact_vote(entry, vote):
    """Replay a single attributed vote alongside its evidence snapshot."""
    if not vote:
        return False
    votes = entry.setdefault('_local_fact_votes', {})
    key = fact_vote_key(vote['id'], vote.get('subject'))
    if votes.get(key) == vote:
        return False
    votes[key] = vote
    return True


@asynccontextmanager
async def signal_target_lock(lock, *, defer_if_busy):
    """Never queue a background fact vote behind a busy view while settling."""
    if not defer_if_busy:
        async with lock:
            yield
        return
    # An unlocked asyncio.Lock can still have a FIFO waiter ahead of us.
    async with asyncio.timeout(0):
        await lock.acquire()
    try:
        yield
    finally:
        lock.release()


async def capture_fact_vote_sources(delta, directory):
    """Older direct callers pass only a fact ID. Snapshot its private proof before committing the vote."""
    import asyncio
    import json
    from pathlib import Path
    from memory.scopes import is_legacy_private_entry

    def read():
        try:
            facts = json.loads((Path(directory) / 'facts.json').read_text(encoding='utf-8'))
        except FileNotFoundError:
            return delta
        matching = [row for row in facts if isinstance(row, dict) and row.get('id') == delta['source_fact_id']
                    and row.get('entity') == delta.get('source_fact_subject') and is_legacy_private_entry(row)]
        return {**delta, 'source_message_ids': list(matching[0].get('source_message_ids') or [])} if len(matching) == 1 else delta

    return await asyncio.to_thread(read)


def reinforcement_change(previous, current):
    """Count changes from the writer's actual scale, including a debit after adopting the cap."""
    return current - (min(previous, EVIDENCE_REINFORCEMENT_CAP) if current <= EVIDENCE_REINFORCEMENT_CAP else previous)


def fact_vote_receipt(entry, snapshot, delta, now):
    fact_id = delta.get('source_fact_id')
    if not fact_id:
        return None
    field = 'reinforcement' if delta.get('reinforcement') else 'disputation'
    votes = entry.get('_local_fact_votes') or {}
    order = max((vote.get('order', 0) for vote in votes.values()), default=0) + 1
    previous = float(entry.get(field) or 0)
    amount = reinforcement_change(previous, snapshot[field]) if field == 'reinforcement' else snapshot[field] - previous
    return {'id': fact_id, 'subject': delta.get('source_fact_subject'), 'field': field, 'at': now, 'order': order,
            'amount': amount,
            **({'sourceMessageIds': list(delta['source_message_ids'])} if 'source_message_ids' in delta else {})}


def compute_evidence_snapshot(
    entry: dict, delta: dict, now_iso: str, source: str,
) -> dict:
    """Apply a delta to an entry's evidence and return the full-snapshot
    payload for the outgoing event.

    Shared by `PersonaManager.aapply_signal` and
    `ReflectionEngine.aapply_signal` — both need identical semantics and
    the same combo logic for user_fact reinforces.

    Independent clocks (RFC §3.1.1):
      only the touched side's last_signal_at is reset.
    Disputation is non-negative:
      per §3.1.5 only reinforcement may go negative; disputation is always >= 0.
    User_fact combo bonus (RFC §3.1.8):
      base rein delta 0.5; once the cumulative user_fact reinforce count
      exceeds USER_FACT_REINFORCE_COMBO_THRESHOLD (default 2), each new
      signal adds an extra USER_FACT_REINFORCE_COMBO_BONUS (default 0.5).
      Triggers only for `source='user_fact'` + `delta.reinforcement > 0`.
      The count is never reset (the combo accumulates for life, symmetric
      with §3.5.3's "archive more aggressively" idea: positive accumulation
      is also lifelong, while decay still follows rein_last_signal_at).
    Cap:
      the stored value is clamped to EVIDENCE_REINFORCEMENT_CAP before the
      delta applies, and the result again, so any write also brings an
      over-cap legacy value down and a negative delta still counts.
    Explicit confirmations:
      ``user_confirm_count`` counts ``source='user_confirm'`` reinforces;
      with ``user_fact_reinforce_count`` it tells ``awaits_user_signal``
      whether the user ever backed the entry. Reflection-only in practice.

    Returns a dict containing:
      reinforcement, disputation, rein_last_signal_at, disp_last_signal_at,
      sub_zero_days, user_fact_reinforce_count, user_confirm_count
    """
    rein_delta = float(delta.get("reinforcement", 0.0) or 0.0)
    disp_delta = float(delta.get("disputation", 0.0) or 0.0)
    # Clamp the stored value first: an over-cap legacy value (written before
    # the cap) would otherwise swallow a negative delta (160 - 0.2 -> cap).
    new_rein = min(
        float(entry.get("reinforcement", 0.0) or 0.0), EVIDENCE_REINFORCEMENT_CAP,
    ) + rein_delta
    new_disp = float(entry.get("disputation", 0.0) or 0.0) + disp_delta
    if new_disp < 0:
        new_disp = 0.0

    # Combo logic: only on user_fact reinforces (indirect positive signal).
    # Counter increments BEFORE threshold check so the threshold reads as
    # "This is the N-th signal"; count > 2 begins with the third signal.
    new_count = int(entry.get("user_fact_reinforce_count", 0) or 0)
    if source == _SOURCE_USER_FACT and rein_delta > 0:
        new_rein += fact_combo_bonus(new_count, 1)
        new_count += 1
    new_rein = min(new_rein, EVIDENCE_REINFORCEMENT_CAP)

    confirm_count = int(entry.get("user_confirm_count", 0) or 0)
    if source == _SOURCE_USER_CONFIRM and rein_delta > 0:
        confirm_count += 1

    return {
        "reinforcement": new_rein,
        "disputation": new_disp,
        "rein_last_signal_at": now_iso if rein_delta != 0.0
            else entry.get("rein_last_signal_at"),
        "disp_last_signal_at": now_iso if disp_delta != 0.0
            else entry.get("disp_last_signal_at"),
        "sub_zero_days": int(entry.get("sub_zero_days", 0) or 0),
        "user_fact_reinforce_count": new_count,
        "user_confirm_count": confirm_count,
    }


def merged_evidence_state(sources: list[dict]) -> dict:
    """Evidence for one entry that replaces ``sources`` by merge.

    Counters take the maximum and the signal / archive clocks the latest
    (ISO timestamps compare chronologically), so a merge keeps every
    source's counter-evidence instead of resetting it to defaults
    (CodeRabbit Major #1392). The archive countdown ``sub_zero_days`` takes
    the minimum instead: the merged entry carries every source's text, so it
    is as alive as its liveliest source; the maximum let one source a day
    short of ``EVIDENCE_ARCHIVE_DAYS`` archive a fresh merge the next day.
    Shared by the persona merge (refine and introspection) and the
    introspection reflection merge.
    """
    rein_values = [
        float(src.get("reinforcement", 0) or 0) for src in sources
    ]
    state = {
        "reinforcement": (
            min(max(rein_values), float(EVIDENCE_REINFORCEMENT_CAP))
            if rein_values else 0.0
        ),
        "disputation": 0.0,
        "user_fact_reinforce_count": 0,
        "sub_zero_days": min(
            (int(src.get("sub_zero_days", 0) or 0) for src in sources),
            default=0,
        ),
        "rein_last_signal_at": None,
        "disp_last_signal_at": None,
        "sub_zero_last_increment_date": None,
    }
    for src in sources:
        state["disputation"] = max(
            state["disputation"], float(src.get("disputation", 0) or 0),
        )
        state["user_fact_reinforce_count"] = max(
            state["user_fact_reinforce_count"],
            int(src.get("user_fact_reinforce_count", 0) or 0),
        )
        for key in ("rein_last_signal_at", "disp_last_signal_at"):
            value = src.get(key)
            if value and (state[key] is None or value > state[key]):
                state[key] = value
        # The countdown's debounce date comes from the source(s) the count
        # came from: another source's later date would skip today's step.
        value = src.get("sub_zero_last_increment_date")
        if (
            value
            and int(src.get("sub_zero_days", 0) or 0) == state["sub_zero_days"]
            and (
                state["sub_zero_last_increment_date"] is None
                or value > state["sub_zero_last_increment_date"]
            )
        ):
            state["sub_zero_last_increment_date"] = value
    # Reflection-only counter: carried when a source has it, so a merge
    # keeps the user's confirmation; persona entries never get the key.
    if any("user_confirm_count" in src for src in sources):
        state["user_confirm_count"] = max(
            int(src.get("user_confirm_count", 0) or 0) for src in sources
        )
    return state


def maybe_mark_sub_zero(entry: dict, now: datetime) -> bool:
    """Background-loop helper; called by `_periodic_archive_sweep_loop`.

    PR-1 SCAFFOLD: the signature is frozen here for forward-compat; the real
    archive-trigger logic (§3.5.3) lands in PR-2 along with wiring into the
    background loop. The current implementation only does:
    - `score >= 0` → untouched (the tally never rolls back; "archive more
      aggressively" — §3.5.3)
    - `score < 0` and not yet counted today → `sub_zero_days += 1` +
      `sub_zero_last_increment_date = today`

    Returns True if `sub_zero_days` was incremented this call.

    Protected entries: always return False without incrementing
    (evidence_score returns inf).
    """
    if entry.get("protected"):
        return False
    score = evidence_score(entry, now)
    if score >= 0:
        return False
    last_incr = entry.get("sub_zero_last_increment_date")
    today = now.date().isoformat()
    if last_incr == today:
        return False
    entry["sub_zero_days"] = int(entry.get("sub_zero_days", 0) or 0) + 1
    entry["sub_zero_last_increment_date"] = today
    return True
