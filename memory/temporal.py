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

"""Temporal helpers for fact / reflection time decay + the stale block.

Schema v2 contract (shared by fact + reflection; see config.MEMORY_SCHEMA_VERSION_CURRENT):

- ``event_when_raw``: dict | None
    Raw LLM output (relative time, not ISO), shaped::

        {"start": {"offset": <int>, "unit": "minute|hour|day|week|month|year"},
         "end":   {"offset": <int>, "unit": "..."} | None}

    offset is relative to ``added_at`` (i.e. ``created_at``); negative = the
    past, positive = the future, 0 = "now". The LLM always outputs relative
    times, never ISO.
- ``event_start_at`` / ``event_end_at``: ISO str | None
    Computed by the system from ``event_when_raw`` + ``added_at`` and
    persisted, so consumers need not re-parse. For ``state`` / ``episode`` the
    caller falls back to ``added_at`` when missing; ``pattern`` may leave both
    None.

Reflection-specific field:

- ``temporal_scope``: 'pattern' | 'state' | 'episode' | 'past'
    - pattern: ongoing pattern / personality trait / long-term preference, never stale
    - state:   current ongoing situation (e.g. "stressed lately"), stale after STATE_PAST_DAYS
    - episode: one concrete event (e.g. "pulled an all-nighter today"), stale after EPISODE_PAST_DAYS
    - past:    legacy compatibility value (old data may carry it); rendered straight into the stale block

Legacy fallback: when ``schema_version < 2`` or missing, ``temporal_scope`` is
treated as ``pattern`` (conservative, no fade-out) until the slow recheck loop
upgrades the schema version.
"""
from __future__ import annotations

import math
import random
from datetime import date, datetime, timedelta


ALLOWED_UNITS = frozenset({'minute', 'hour', 'day', 'week', 'month', 'year'})

# Approximate months/years using average days; reflection scope needs no calendar-level precision, so hours of error do not matter
_UNIT_TO_SECONDS = {
    'minute': 60,
    'hour':   3600,
    'day':    86400,
    'week':   86400 * 7,
    'month':  86400 * 30,
    'year':   86400 * 365,
}

# Max magnitude accepted by offset specs: 200 years in seconds. Guards against
# LLM mistakes like {"offset": -2026, "unit": "year"} (passing a calendar year
# as a relative offset) and avoids timedelta / datetime overflow downstream.
_MAX_OFFSET_SECONDS = 200 * _UNIT_TO_SECONDS['year']

# Schema v1 legacy temporal_scope values; rendering falls back by pattern.
LEGACY_TEMPORAL_SCOPES = frozenset({'current', 'ongoing'})
# Schema v2 active labels that the LLM may emit explicitly
ACTIVE_TEMPORAL_SCOPES = frozenset({'pattern', 'state', 'episode'})
# All valid temporal_scope values, including derived past / legacy / new + None
ALL_TEMPORAL_SCOPES = (
    ACTIVE_TEMPORAL_SCOPES | LEGACY_TEMPORAL_SCOPES | {'past'}
)


def cooldown_elapsed(
    last_at_iso: str | None,
    cooldown_seconds: float,
    now: datetime | None = None,
) -> bool:
    """Dead-letter time-based self-healing check: has ``cooldown_seconds`` passed since the last failure?

    For the "frozen after N attempts" dead-letters — reflection synth / schema
    recheck / refine: once frozen, let one probe through per cooldown window so
    that a one-off persistent failure (model down / maintenance mode /
    read-only FS) self-heals after recovery. memory_review does **not** use
    this mechanism (it resets via fingerprint changes and should stay stopped
    while idle).

    Returns True = cooldown elapsed / no time basis; the probe may pass.

    Empty or unparsable ``last_at_iso`` → True: a missing timestamp is usually
    legacy data or pre-first-freeze leftovers; granting one probe is safer
    than freezing forever (a failed probe writes the timestamp back, and the
    next round follows the normal cooldown).
    """
    if not last_at_iso:
        return True
    try:
        last = datetime.fromisoformat(last_at_iso)
    except (ValueError, TypeError):
        return True
    if now is None:
        now = datetime.now()
    # Normalize aware/naive times: writes use naive datetime.now(), but migration/import
    # may provide aware ISO values with +00:00 / Z; subtracting naive now directly raises
    # TypeError and interrupts cooldown checks. Reuse project-wide to_naive_local normalization, preserving the instant.
    last = to_naive_local(last)
    now = to_naive_local(now)
    return (now - last).total_seconds() >= cooldown_seconds


# ── Offset-spec parsing ──────────────────────────────────────────────────

def _validate_offset_spec(spec: object) -> dict | None:
    """Validate ``{'offset': int, 'unit': str}``. Returns canonical dict or None.

    Tolerant to ``offset=0`` (= now) and negative offsets (= the past).
    Rejects booleans and offsets whose magnitude exceeds ``_MAX_OFFSET_SECONDS``
    so LLM mistakes like ``{"offset": -2026, "unit": "year"}`` degrade cleanly
    to ``None`` instead of overflowing ``datetime`` / ``timedelta``.
    """
    if not isinstance(spec, dict):
        return None
    raw_unit = spec.get('unit')
    if not isinstance(raw_unit, str) or raw_unit not in ALLOWED_UNITS:
        return None
    raw_offset = spec.get('offset')
    if isinstance(raw_offset, bool):
        return None
    try:
        offset = int(raw_offset)
    except (TypeError, ValueError, OverflowError):
        return None
    secs = _UNIT_TO_SECONDS[raw_unit]
    if abs(secs * offset) > _MAX_OFFSET_SECONDS:
        return None
    return {'offset': offset, 'unit': raw_unit}


def normalize_event_when(raw: object) -> dict | None:
    """Validate LLM-provided ``event_when`` payload.

    Returns canonical ``{'start': spec|None, 'end': spec|None}`` where at
    least one of start/end is non-None. Returns None if both invalid.

    Also reads the flattened shape models often write,
    ``{"start": -1, "unit": "day", "end": null}``: a bare offset under the
    key with its unit beside it means ``{"offset": -1, "unit": "day"}``.
    Dropping it used to store the fact with no event time at all.
    """
    if not isinstance(raw, dict):
        return None
    start = _event_bound(raw, 'start')
    end = _event_bound(raw, 'end')
    if start is None and end is None:
        return None
    return {'start': start, 'end': end}


def _event_bound(raw: dict, key: str) -> dict | None:
    value = raw.get(key)
    spec = _validate_offset_spec(value)
    offset = _whole_number(value) if spec is None else None
    if offset is not None:
        spec = _validate_offset_spec({'offset': offset, 'unit': raw.get('unit')})
    return spec


def _whole_number(value: object) -> int | None:
    """A flattened offset: a whole number, written as one or as text. A
    fraction ("-0.5 day") is refused rather than cut down to a different day."""
    if isinstance(value, bool):
        return None
    if isinstance(value, int):
        return value
    if isinstance(value, str):
        # Exact decimal: float() would round "-0.99999999999999999" to -1.0.
        from decimal import Decimal, DecimalException
        try:
            number = Decimal(value.strip())
            # Bounded by exponent alone (no arithmetic, which can overflow the
            # context) before int(): "1e1000000000" would build a billion-digit int.
            if not number.is_finite() or number.adjusted() > 12:
                return None
            if number != number.to_integral_value():
                return None
            return int(number)
        except DecimalException:
            return None
    if isinstance(value, float) and value.is_integer():
        return int(value)
    return None


def _offset_to_iso(anchor_iso: str, spec: dict | None) -> str | None:
    """Apply ``{offset, unit}`` to ``anchor_iso``. Returns ISO or None."""
    if not isinstance(spec, dict):
        return None
    try:
        anchor = datetime.fromisoformat(anchor_iso)
    except (TypeError, ValueError):
        return None
    raw_unit = spec.get('unit')
    secs = _UNIT_TO_SECONDS.get(raw_unit) if isinstance(raw_unit, str) else None
    if secs is None:
        return None
    raw_offset = spec.get('offset')
    if isinstance(raw_offset, bool) or not isinstance(raw_offset, (int, float)):
        return None
    try:
        return (anchor + timedelta(seconds=secs * raw_offset)).isoformat()
    except (OverflowError, ValueError, OSError):
        return None


def compute_event_timestamps(
    event_when_raw: dict | None,
    added_at_iso: str,
    *,
    fallback_start: bool = True,
    fallback_end: bool = False,
) -> tuple[str | None, str | None]:
    """Compute ``(event_start_at, event_end_at)`` from raw + anchor.

    Fallback semantics (specified by the caller at write time):

    - ``pattern``: fallback_start=True, fallback_end=False
        (an ongoing pattern may lack an end; a missing start still falls back
        to added_at for uniform time labels)
    - ``state`` / ``episode``: fallback_start=True, fallback_end=True
        (the TTL judgment needs an end; a missing end takes the start value =
        "the event ends right then")
    - ``fact``: usually fallback_start=True, fallback_end=False
        (facts have no temporal_scope; the event end is optional)
    """
    norm = normalize_event_when(event_when_raw)
    start_iso = _offset_to_iso(added_at_iso, norm['start']) if norm else None
    end_iso = _offset_to_iso(added_at_iso, norm['end']) if norm else None
    if start_iso is None and fallback_start:
        start_iso = added_at_iso
    if end_iso is None and fallback_end:
        # For end fallback, prefer start, then added_at
        end_iso = start_iso or added_at_iso
    return start_iso, end_iso


# ── Derived-past evaluation ─────────────────────────────────────────────────────

def _parse_iso_safe(iso: str | None) -> datetime | None:
    if not iso:
        return None
    try:
        return datetime.fromisoformat(iso)
    except (TypeError, ValueError):
        return None


def to_naive_local(dt: datetime | None) -> datetime | None:
    """aware datetime → local naive (astimezone to local first, then strip tz —
    preserving the instant rather than the wall clock); naive / None returned
    as-is.

    Project-wide tz normalization: this repo persists timestamps as naive
    local-clock values, but import / migration paths may inject aware values
    with ``+00:00`` / ``Z``. A bare ``replace(tzinfo=None)`` would treat the
    UTC wall clock as local, shifting everything by an offset on non-UTC
    machines and mis-bucketing day-level windows/sorts at day boundaries
    (Codex). Convert uniformly here.
    """
    if dt is not None and dt.tzinfo is not None:
        try:
            return dt.astimezone().replace(tzinfo=None)
        except (OverflowError, OSError, ValueError):
            # With boundary aware values (such as 0001-01-01+14:00 / 9999-12-31-14:00), astimezone's
            # offset arithmetic can exceed datetime.min/max and raise OverflowError; do not propagate into
            # parse_time_window or rendering (Codex). Fall back to stripping timezone while preserving wall-clock time.
            return dt.replace(tzinfo=None)
    return dt


def explicit_event_window(entry: dict) -> tuple[str | None, str | None]:
    """Return persisted event bounds, excluding synthesis-time fallbacks.

    Reflection synthesis fills missing bounds from ``created_at`` so render
    and expiry code always has an anchor.  Those ingestion timestamps are not
    an explicit event window and must not become one merely because a derived
    row receives a newer ``created_at``.
    """
    if not isinstance(entry, dict):
        return None, None
    raw_start = entry.get('event_start_at')
    raw_end = entry.get('event_end_at')
    start = to_naive_local(_parse_iso_safe(raw_start))
    end = to_naive_local(_parse_iso_safe(raw_end))
    created = to_naive_local(_parse_iso_safe(entry.get('created_at')))
    if (
        not entry.get('event_when_raw')
        and start == created
        and (end is None or end == created)
    ):
        return None, None
    return (
        raw_start if start is not None else None,
        raw_end if end is not None else None,
    )


def _past_anchor(entry: dict) -> datetime | None:
    """Time anchor for past judgment (end > start > added > created).

    The priority matches ``time_since_label`` — past is "how long since the
    anchor", and rendering computes "how long ago" with the same anchor,
    keeping the two consistent.
    """
    return (
        _parse_iso_safe(entry.get('event_end_at'))
        or _parse_iso_safe(entry.get('event_start_at'))
        or _parse_iso_safe(entry.get('added_at'))
        or _parse_iso_safe(entry.get('created_at'))
    )


def is_past_for_render(entry: dict, now: datetime | None = None) -> bool:
    """Derive from temporal_scope + event timestamps whether the entry goes into the stale block.

    Rules:

    - ``stored temporal_scope == 'past'`` (legacy or newly written) → True
    - ``state``    + (event_end_at or event_start_at) older than STATE_PAST_DAYS → True
    - ``episode``  + same, older than EPISODE_PAST_DAYS → True
    - ``pattern``  → False (ongoing patterns never go stale unless explicitly stored as past)
    - ``current`` / ``ongoing`` / None (legacy v1) → False (falls back to
      pattern until the slow loop re-judges)
    """
    from config import MEMORY_STATE_PAST_DAYS, MEMORY_EPISODE_PAST_DAYS
    if now is None:
        now = datetime.now()
    now = to_naive_local(now)
    ts = entry.get('temporal_scope')
    if ts == 'past':
        return True
    ttl_by_scope = {
        'state':   MEMORY_STATE_PAST_DAYS,
        'episode': MEMORY_EPISODE_PAST_DAYS,
    }
    ttl_days = ttl_by_scope.get(ts)
    if ttl_days is None:
        return False
    # to_naive_local: anchors may be aware values from imports/migrations; subtracting naive
    # now raises TypeError, interrupting staleness evaluation/rendering (CodeRabbit).
    anchor = to_naive_local(_past_anchor(entry))
    if anchor is None:
        return False
    return (now - anchor).total_seconds() > ttl_days * 86400


# ── Time-since labels (Q-α: 0–6d days / 7–29d weeks / 30d+ months) ──────────

def days_since(anchor_iso: str | None, now: datetime | None = None) -> int | None:
    """Return integer days from anchor to now (floored; 0 days is valid).

    anchor may be tz-aware (import / migration paths write ``...+00:00`` /
    ``...Z``) while ``now`` is the naive local clock — subtracting directly
    would ``TypeError``. Convert an aware anchor to local then strip tz, leave
    naive ones alone, so both sides are naive and subtractable (Codex).
    """
    if now is None:
        now = datetime.now()
    anchor = to_naive_local(_parse_iso_safe(anchor_iso))
    if anchor is None:
        return None
    now = to_naive_local(now)
    return max(0, int((now - anchor).total_seconds() // 86400))


# Mixed key forms are intentional: other locales use short codes, traditional Chinese uses full 'zh-TW'. Both callers
# (get_global_language_full() in memory/persona/rendering.py and _normalize_memory_prompt_lang
# (keep_traditional=True) in main_logic/core/tool_calling.py) supply
# 'zh-TW'; shortening to 'zh' makes traditional entries unreachable. Do not unify these into short codes.
# Regional tags like 'zh-CN', 'en-US', 'ja-JP', and 'zh-Hant' are mapped via _normalize_time_label_lang.
_TIME_LABELS = {
    'zh': {
        'now': '当下',
        'day': '{n} 天前', 'week': '{n} 周前', 'month': '{n} 月前',
        'future_day': '{n} 天后', 'future_week': '{n} 周后', 'future_month': '{n} 月后',
    },
    'zh-TW': {
        'now': '當下',
        'day': '{n} 天前', 'week': '{n} 週前', 'month': '{n} 個月前',
        'future_day': '{n} 天後', 'future_week': '{n} 週後', 'future_month': '{n} 個月後',
    },
    'en': {
        'now': 'now',
        'day': '{n}d ago', 'week': '{n}w ago', 'month': '{n}mo ago',
        'future_day': 'in {n}d', 'future_week': 'in {n}w', 'future_month': 'in {n}mo',
    },
    'ja': {
        'now': '今',
        'day': '{n} 日前', 'week': '{n} 週間前', 'month': '{n} ヶ月前',
        'future_day': '{n} 日後', 'future_week': '{n} 週間後', 'future_month': '{n} ヶ月後',
    },
    'ko': {
        'now': '지금',
        'day': '{n}일 전', 'week': '{n}주 전', 'month': '{n}개월 전',
        'future_day': '{n}일 후', 'future_week': '{n}주 후', 'future_month': '{n}개월 후',
    },
    'ru': {
        'now': 'сейчас',
        'day': '{n} дн назад', 'week': '{n} нед назад', 'month': '{n} мес назад',
        'future_day': 'через {n} дн', 'future_week': 'через {n} нед', 'future_month': 'через {n} мес',
    },
    'es': {
        'now': 'ahora',
        'day': 'hace {n}d', 'week': 'hace {n}sem', 'month': 'hace {n}mes',
        'future_day': 'en {n}d', 'future_week': 'en {n}sem', 'future_month': 'en {n}mes',
    },
    'pt': {
        'now': 'agora',
        'day': 'há {n}d', 'week': 'há {n}sem', 'month': 'há {n}mês',
        'future_day': 'em {n}d', 'future_week': 'em {n}sem', 'future_month': 'em {n}mês',
    },
}

_TRADITIONAL_ZH_SUBTAGS = frozenset({'tw', 'hk', 'mo', 'hant'})


def _normalize_time_label_lang(lang: object) -> str:
    """Normalize a locale string to a ``_TIME_LABELS`` key, preserving ``'zh-TW'``.

    Maps regional tags such as ``'en-US'`` -> ``'en'``, ``'ja-JP'`` -> ``'ja'``,
    ``'pt_BR'`` -> ``'pt'``, and ``'zh-CN'`` -> ``'zh'``, while keeping
    Traditional Chinese variants (``'zh-TW'``, ``'zh-HK'``, ``'zh-Hant'``) on
    ``'zh-TW'``. Unknown or empty inputs fall back to ``'zh'``.
    """
    if not isinstance(lang, str):
        return 'zh'
    norm = lang.strip().replace('_', '-')
    if not norm:
        return 'zh'
    if norm in _TIME_LABELS:
        return norm
    parts = norm.lower().split('-')
    primary = parts[0]
    if primary == 'zh':
        if any(sub in _TRADITIONAL_ZH_SUBTAGS for sub in parts[1:]):
            return 'zh-TW'
        return 'zh'
    if primary in _TIME_LABELS:
        return primary
    return 'zh'


def time_since_label(
    anchor_iso: str | None,
    *,
    now: datetime | None = None,
    lang: str = 'zh',
) -> str:
    """Format the relative time label (semantics decided in Q-alpha).

    Past / present (``anchor <= now`` or later on the same calendar day):
    - 0 days    -> localized "now"
    - 1-6 days  -> localized "{n}d ago"
    - 7-29 days -> localized "{n // 7}w ago"
    - 30+ days  -> localized "{n // 30}mo ago"

    Future calendar dates (``anchor.date() > now.date()``):
    - 1-6 days  -> localized "in {n}d"
    - 7-29 days -> localized "in {n // 7}w"
    - 30+ days  -> localized "in {n // 30}mo"

    Returns an empty string when the anchor cannot be parsed.
    """
    if now is None:
        now = datetime.now()
    anchor = to_naive_local(_parse_iso_safe(anchor_iso))
    if anchor is None:
        return ""
    now = to_naive_local(now)
    table = _TIME_LABELS[_normalize_time_label_lang(lang)]
    if anchor > now:
        if anchor.date() > now.date():
            future_days = (anchor.date() - now.date()).days
            if future_days < 7:
                return table['future_day'].format(n=future_days)
            if future_days < 30:
                return table['future_week'].format(n=future_days // 7)
            return table['future_month'].format(n=future_days // 30)
        return table['now']
    days = int((now - anchor).total_seconds() // 86400)
    if days == 0:
        return table['now']
    if days < 7:
        return table['day'].format(n=days)
    if days < 30:
        return table['week'].format(n=days // 7)
    return table['month'].format(n=days // 30)


# ── Dates printed into model prompts ──────────────────────────────────────────

def prompt_date(at: datetime, *, today: date) -> str:
    """``MM-DD`` for a day in ``today``'s year, ``YYYY-MM-DD`` otherwise.

    The short form keeps the per-line cost low; the prompt states today's full
    date, which supplies the year.
    """
    return at.strftime('%m-%d') if at.year == today.year else at.strftime('%Y-%m-%d')


def prompt_clock(at: datetime, *, today: date) -> str:
    """``prompt_date`` followed by ``HH:MM``."""
    return f"{prompt_date(at, today=today)} {at.strftime('%H:%M')}"


# A merge that lost its facts' time is dated by its event start only this close
# to the merge. Weekly review merges lines of the past week or two; the recorded
# runs' merges with relative words were 12 days apart, older starts were events.
MERGED_WORDING_MAX_DAYS = 14


def entry_written_at(entry: dict) -> datetime | None:
    """When a memory line's wording dates from, or None when nothing parses.

    Relative words in a line ("yesterday", "next Wednesday") were said when
    the facts behind it were noted, so ``source_facts_oldest_at`` comes first.
    Without it, a line is dated by its own ``created_at`` (``added_at`` on
    legacy rows) -- not by its event start: a line written on the 3rd about
    "yesterday" has its event on the 2nd. The one exception is a merge result
    that lost that provenance: its ``created_at`` is the merge time, while its
    wording was copied from older lines, so it takes its event start when that
    is earlier -- but by at most ``MERGED_WORDING_MAX_DAYS``. An older start is
    the event itself (a course begun in January), not the day the words were
    said, and dating the line by it would make the review read it as long over.
    """
    if not isinstance(entry, dict):
        return None

    def _at(key: str) -> datetime | None:
        value = entry.get(key)
        return to_naive_local(_parse_iso_safe(value)) if isinstance(value, str) else None

    oldest_fact = _at('source_facts_oldest_at')
    if oldest_fact is not None:
        return oldest_fact
    written = _at('created_at') or _at('added_at')
    start = _at('event_start_at')
    merged = bool(entry.get('merged_from_ids')) or any(
        isinstance(change, dict) and change.get('merged_from_id')
        for change in entry.get('modification_history') or ()
    )
    if merged and start is not None and (
        written is None or written - timedelta(days=MERGED_WORDING_MAX_DAYS) <= start < written
    ):
        return start
    return written or start


# ── Time-window parsing (recall_memory time parameter / historical reflection lookup) ────────

def _token_window(token: str) -> tuple[datetime, datetime] | None:
    """Parse a single time token into a [start, end) half-open interval (naive local clock).

    Granularity follows the token shape (fine to coarse):
      - ``YYYY-MM-DDTHH`` / ``YYYY-MM-DD HH`` → the whole hour [HH:00, HH+1:00)
      - ISO with minutes/seconds (``2026-05-01T14:30:00``) → floored to its hour
      - ``YYYY-MM-DD`` → that day [d 00:00, next day 00:00)
      - ``YYYY-MM``    → the whole month [month start, next month start)
      - ``YYYY``       → the whole year [year start, next year start)

    Returns None when unparsable.
    """
    token = (token or "").strip()
    if not token:
        return None

    def _next_month(x: datetime) -> datetime:
        return x.replace(year=x.year + 1, month=1) if x.month == 12 \
            else x.replace(month=x.month + 1)

    def _commit(start: datetime, end_fn) -> tuple[datetime, datetime] | None:
        # Once strptime matches a format, lock its granularity: if right-bound arithmetic (+1 hour/day /
        # month/year carry) exceeds datetime.max and raises OverflowError/ValueError, return None,
        # without falling back to finer granularity (which would incorrectly rescue 9999-12-31 as a one-hour
        # window through the hourly fallback below), and without propagating exceptions (Codex).
        try:
            return (start, end_fn(start))
        except (ValueError, OverflowError):
            return None

    # Try exact formats from coarse to fine; a strptime match locks granularity via _commit.
    for fmt, end_fn in (
        ('%Y-%m-%d',     lambda x: x + timedelta(days=1)),    # Full day
        ('%Y-%m-%dT%H',  lambda x: x + timedelta(hours=1)),   # Whole hour (T separator)
        ('%Y-%m-%d %H',  lambda x: x + timedelta(hours=1)),   # Whole hour (space separator)
        ('%Y-%m',        _next_month),                        # Full month
        ('%Y',           lambda x: x.replace(year=x.year + 1)),  # Full year
    ):
        try:
            start = datetime.strptime(token, fmt)
        except ValueError:
            continue
        return _commit(start, end_fn)

    # Fallback: complete ISO with minutes/seconds and timezone → floor to its hour, yielding hourly precision.
    parsed = to_naive_local(_parse_iso_safe(token))
    if parsed is not None:
        hour = parsed.replace(minute=0, second=0, microsecond=0)
        return _commit(hour, lambda x: x + timedelta(hours=1))
    return None


def parse_time_window(spec: str | None) -> tuple[datetime, datetime] | None:
    """Parse recall's ``time`` argument into a [start, end) half-open interval.

    Supports a single token (see ``_token_window``; granularity down to the
    hour, e.g. ``2026-05-01T14``) or a range — two tokens separated by ``/`` or
    ``..``, the window being the union of both ends [min(start), max(end)), so
    ``2026-05-01/2026-05-07`` is the full week including both ends,
    ``2026-05/2026-06`` is two whole months, ``2026-05-01T09/2026-05-01T18`` is
    9:00 to 19:00 that day. If either end fails to parse, the whole call
    returns None (callers then fall back to semantic recall).
    """
    if not isinstance(spec, str):
        return None
    s = spec.strip()
    if not s:
        return None
    sep = '/' if '/' in s else ('..' if '..' in s else None)
    if sep:
        left, _, right = s.partition(sep)
        lw = _token_window(left)
        rw = _token_window(right)
        if lw is None or rw is None:
            return None
        return (min(lw[0], rw[0]), max(lw[1], rw[1]))
    return _token_window(s)


# ── weighted followup sampling (Q1) ───────────────────────────────────

def weighted_sample_no_replace(
    items: list,
    weights: list[float],
    k: int,
    *,
    rng: random.Random | None = None,
) -> list:
    """Weighted sampling of k items without replacement.

    Uses the Efraimidis–Spirakis reservoir algorithm (compute
    ``random ** (1/w)`` as the key per item, take the k largest) — O(n), no
    repeated weight renormalization.

    - Items with ``weights[i] <= 0`` are forcibly excluded (avoiding
      ZeroDivision / negative weights).
    - ``k >= len(items)`` returns directly (still sorted by key, so callers
      get the same ordering as a weighted pick-1).
    """
    if not items:
        return []
    if rng is None:
        rng = random.Random()
    filtered = [(it, w) for it, w in zip(items, weights) if w > 0]
    if not filtered:
        return []
    keyed = []
    for it, w in filtered:
        u = rng.random()
        # u can be 0 with vanishingly small probability; clamp to epsilon to
        # avoid log(0).
        if u <= 0:
            u = 1e-12
        key = math.log(u) / w  # equiv to u ** (1/w) sort key (monotonic)
        keyed.append((key, it))
    keyed.sort(key=lambda kv: kv[0], reverse=True)
    return [it for _, it in keyed[:k]]
