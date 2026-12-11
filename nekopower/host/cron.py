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

"""Built-in periodic and one-shot Cron scheduler for task agents.

Jobs are persisted in ``ledger.db`` (``cron_jobs``) and scheduled strictly in
process memory without hardware sleep-wake timers:

* Standard 5-field local-timezone cron expressions (``minute hour dom month dow``)
  for recurring jobs, or ISO-8601 / epoch timestamps (or 5-field cron) for
  one-shot jobs.
* Deterministic per-job jitter derived from ``job_id`` to avoid thundering herds.
* Default 7-day expiry on recurring jobs unless explicitly configured otherwise.
* OS sleep-resume detection via wall-clock vs monotonic-clock drift, applying a
  60-second settling buffer after wake before firing due jobs.
* Offline / NekoPower-disabled defer without losing jobs, catching up at most
  one missed occurrence (``CRON_CATCHUP_MAX_RUNS``) rather than firing a storm.
* Default ``delivery="passive"`` so background schedules never proactively
  interrupt the user unless explicitly configured.
"""

from __future__ import annotations

import asyncio
import calendar
import contextlib
import ctypes
import hashlib
import logging
import math
import sys
import threading
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, tzinfo
from typing import Any

from nekopower.host.ledger import CronJob, CronRevisionConflict, Ledger

logger = logging.getLogger(__name__)


def _default_monotonic() -> float:
    """Return monotonic seconds excluding OS suspend time.

    On Windows, CPython's ``time.monotonic()`` wraps ``GetTickCount64()``, which
    advances during system sleep/hibernate and masks wall-vs-monotonic drift.
    ``QueryUnbiasedInterruptTime`` excludes suspend time (100ns units).
    """
    if sys.platform == "win32":
        try:
            ticks = ctypes.c_uint64(0)
            if ctypes.windll.kernel32.QueryUnbiasedInterruptTime(ctypes.byref(ticks)):
                return ticks.value * 1e-7
        except (AttributeError, OSError):
            # Fall back to time.monotonic when QueryUnbiasedInterruptTime is unavailable.
            pass
    return time.monotonic()

DELIVERIES: tuple[str, ...] = ("passive", "proactive", "silent")

_MONTH_NAMES: dict[str, int] = {
    "jan": 1,
    "feb": 2,
    "mar": 3,
    "apr": 4,
    "may": 5,
    "jun": 6,
    "jul": 7,
    "aug": 8,
    "sep": 9,
    "oct": 10,
    "nov": 11,
    "dec": 12,
}

_DOW_NAMES: dict[str, int] = {
    "sun": 0,
    "mon": 1,
    "tue": 2,
    "wed": 3,
    "thu": 4,
    "fri": 5,
    "sat": 6,
}

# Maximum years searched forward for the next matching cron date (covers leap years).
_MAX_SEARCH_YEARS = 5


class CronExpressionError(ValueError):
    """A cron or one-shot schedule string could not be parsed or never matches."""


@dataclass(frozen=True, slots=True)
class CronSchedule:
    """Parsed 5-field local-timezone cron expression."""

    expression: str
    minutes: frozenset[int]
    hours: frozenset[int]
    days: frozenset[int]
    months: frozenset[int]
    dows: frozenset[int]
    dom_wildcard: bool
    dow_wildcard: bool

    def matches_day(self, year: int, month: int, day: int) -> bool:
        """Return whether ``(year, month, day)`` satisfies standard Vixie DOM/DOW rules."""
        if month not in self.months:
            return False
        # Python weekday(): Monday=0..Sunday=6 -> Cron DOW: Sunday=0..Saturday=6.
        dow = (datetime(year, month, day).weekday() + 1) % 7
        dom_ok = day in self.days
        dow_ok = dow in self.dows
        if not self.dom_wildcard and not self.dow_wildcard:
            return dom_ok or dow_ok
        return dom_ok and dow_ok

    @staticmethod
    def _resolve_wall_time(
        year: int,
        month: int,
        day: int,
        hour: int,
        minute: int,
        *,
        after: float,
        tz: tzinfo | None,
    ) -> float | None:
        """Resolve local wall-clock ``(year, month, day, hour, minute)`` using date-appropriate DST rules.

        Returns the unix timestamp strictly after ``after`` for the primary
        occurrence (``fold=0``) when it round-trips cleanly. Nonexistent
        spring-forward gap minutes return ``None``, and ambiguous fall-back
        minutes run only once at ``fold=0`` instead of firing a second time at
        ``fold=1``.
        """
        if tz is None:
            dt = datetime(year, month, day, hour, minute, 0, fold=0)
            ts = dt.timestamp()
            roundtrip = datetime.fromtimestamp(ts)
        else:
            dt = datetime(year, month, day, hour, minute, 0, tzinfo=tz, fold=0)
            ts = dt.timestamp()
            roundtrip = datetime.fromtimestamp(ts, tz=tz)
        if (
            roundtrip.year == year
            and roundtrip.month == month
            and roundtrip.day == day
            and roundtrip.hour == hour
            and roundtrip.minute == minute
            and roundtrip.fold == 0
            and ts > after
        ):
            return ts
        return None

    def next_after(self, after: float, *, tz: tzinfo | None = None) -> float:
        """Return the earliest local unix timestamp strictly after ``after`` matching this schedule.

        Uses date-specific local OS timezone (or ``tz`` when supplied) for every
        candidate date so daylight-saving transitions keep wall-clock schedules
        aligned instead of drifting by an hour.
        """
        after_f = float(after)
        # Start from the next whole epoch minute strictly after ``after`` so
        # DST fall-back and spring-forward transitions start at the exact next
        # real wall-clock minute.
        next_minute_ts = (int(math.floor(after_f)) // 60 + 1) * 60
        candidate = (
            datetime.fromtimestamp(next_minute_ts)
            if tz is None
            else datetime.fromtimestamp(next_minute_ts, tz=tz)
        )
        max_year = candidate.year + _MAX_SEARCH_YEARS
        min_minute = min(self.minutes)
        min_hour = min(self.hours)

        year, month, day, hour, minute = (
            candidate.year,
            candidate.month,
            candidate.day,
            candidate.hour,
            candidate.minute,
        )

        while year <= max_year:
            if month not in self.months:
                higher_months = [m for m in self.months if m > month]
                if higher_months:
                    month = min(higher_months)
                else:
                    year += 1
                    month = min(self.months)
                day, hour, minute = 1, min_hour, min_minute
                continue

            days_in_month = calendar.monthrange(year, month)[1]
            if day > days_in_month:
                month += 1
                if month > 12:
                    year += 1
                    month = 1
                day, hour, minute = 1, min_hour, min_minute
                continue

            if not self.matches_day(year, month, day):
                day += 1
                hour, minute = min_hour, min_minute
                continue

            if hour not in self.hours:
                higher_hours = [h for h in self.hours if h > hour]
                if higher_hours:
                    hour = min(higher_hours)
                    minute = min_minute
                else:
                    day += 1
                    hour, minute = min_hour, min_minute
                continue

            if minute not in self.minutes:
                higher_minutes = [m for m in self.minutes if m > minute]
                if higher_minutes:
                    minute = min(higher_minutes)
                else:
                    hour += 1
                    minute = min_minute
                    if hour > 23:
                        day += 1
                        hour = min_hour
                continue

            ts = self._resolve_wall_time(year, month, day, hour, minute, after=after_f, tz=tz)
            if ts is not None:
                return ts
            # Nonexistent spring-forward minute or already-passed fall-back fold: advance one minute.
            next_dt = datetime(year, month, day, hour, minute) + timedelta(minutes=1)
            year, month, day, hour, minute = (
                next_dt.year,
                next_dt.month,
                next_dt.day,
                next_dt.hour,
                next_dt.minute,
            )

        raise CronExpressionError(f"cron expression {self.expression!r} has no upcoming match")


def _parse_value(token: str, low: int, high: int, names: dict[str, int] | None, *, normalize_sunday: bool) -> int:
    cleaned = token.strip().lower()
    if not cleaned:
        raise CronExpressionError("empty cron field token")
    if names and cleaned in names:
        val = names[cleaned]
    else:
        if not (cleaned.isascii() and cleaned.isdigit()):
            raise CronExpressionError(f"invalid cron value {token!r}")
        val = int(cleaned)
    if normalize_sunday and val == 7:
        return 0
    if val < low or val > high:
        raise CronExpressionError(f"cron value {token!r} out of range {low}..{high}")
    return val


def _parse_field(
    raw: str, low: int, high: int, names: dict[str, int] | None = None, *, normalize_sunday: bool = False
) -> tuple[frozenset[int], bool]:
    text = raw.strip()
    if not text:
        raise CronExpressionError("empty cron field")
    wildcard = text.startswith("*")
    result: set[int] = set()
    for part in text.split(","):
        part = part.strip()
        if not part:
            raise CronExpressionError(f"empty item in cron field {raw!r}")
        step = 1
        had_step = "/" in part
        if had_step:
            pieces = part.split("/")
            step_str = pieces[1].strip() if len(pieces) == 2 else ""
            if len(pieces) != 2 or not (step_str.isascii() and step_str.isdigit()):
                raise CronExpressionError(f"invalid step in cron field {raw!r}")
            step = int(step_str)
            if step <= 0:
                raise CronExpressionError(f"cron step must be positive in {raw!r}")
            part = pieces[0].strip()

        if part == "*":
            start, end = low, high
        elif "-" in part:
            bounds = part.split("-")
            if len(bounds) != 2:
                raise CronExpressionError(f"invalid range in cron field {raw!r}")
            start = _parse_value(bounds[0], low, high, names, normalize_sunday=False)
            end = _parse_value(bounds[1], low, high, names, normalize_sunday=False)
            if normalize_sunday and end == 0 and start > 0:
                end = 7
            if start > end:
                raise CronExpressionError(f"inverted range {part!r} in cron field {raw!r}")
        else:
            single = _parse_value(part, low, high, names, normalize_sunday=normalize_sunday)
            if had_step:
                start, end = single, high
            else:
                result.add(single)
                continue

        for val in range(start, end + 1, step):
            result.add(0 if (normalize_sunday and val == 7) else val)

    if not result:
        raise CronExpressionError(f"cron field {raw!r} matched no values")
    return frozenset(result), wildcard


def parse_cron(expression: str) -> CronSchedule:
    """Parse and validate a standard 5-field cron expression."""
    if not isinstance(expression, str):
        raise CronExpressionError("cron expression must be a string")
    fields = expression.strip().split()
    if len(fields) != 5:
        raise CronExpressionError(f"cron expression must have 5 fields, got {len(fields)}: {expression!r}")
    minutes, _ = _parse_field(fields[0], 0, 59)
    hours, _ = _parse_field(fields[1], 0, 23)
    days, dom_wildcard = _parse_field(fields[2], 1, 31)
    months, _ = _parse_field(fields[3], 1, 12, _MONTH_NAMES)
    dows, dow_wildcard = _parse_field(fields[4], 0, 7, _DOW_NAMES, normalize_sunday=True)
    schedule = CronSchedule(
        expression=" ".join(fields),
        minutes=minutes,
        hours=hours,
        days=days,
        months=months,
        dows=dows,
        dom_wildcard=dom_wildcard,
        dow_wildcard=dow_wildcard,
    )
    # Verify at least one real calendar date matches (rejects impossible dates like Feb 31).
    schedule.next_after(time.time())
    return schedule


def parse_one_shot_timestamp(schedule: str) -> float | None:
    """Parse a one-shot ISO-8601 datetime or numeric timestamp into a unix epoch float, or None."""
    text = schedule.strip()
    if not text:
        return None
    try:
        numeric = float(text)
    except ValueError:
        numeric = None
    if numeric is not None:
        return numeric if math.isfinite(numeric) else None
    iso = text[:-1] + "+00:00" if text.endswith(("Z", "z")) else text
    try:
        dt = datetime.fromisoformat(iso)
    except ValueError:
        return None
    if dt.tzinfo is None:
        return dt.timestamp()
    return dt.timestamp()


def validate_schedule(schedule: str, *, recurring: bool) -> str:
    """Validate and normalize a cron or one-shot schedule string."""
    if not isinstance(schedule, str) or not schedule.strip():
        raise CronExpressionError("schedule must not be empty")
    text = schedule.strip()
    if recurring:
        return parse_cron(text).expression
    ts = parse_one_shot_timestamp(text)
    if ts is not None:
        return text
    return parse_cron(text).expression


def deterministic_jitter(job_id: str, max_jitter_seconds: float) -> float:
    """Return a stable pseudo-random jitter in ``[0.0, max_jitter_seconds]`` for ``job_id``."""
    cap = max(0.0, float(max_jitter_seconds))
    if cap <= 0.0:
        return 0.0
    digest = hashlib.sha256(str(job_id).encode("utf-8")).digest()
    fraction = int.from_bytes(digest[:8], "big") / float(1 << 64)
    return round(fraction * cap, 1)


def next_fire_time(
    schedule: str,
    after: float,
    *,
    recurring: bool = True,
    jitter_seconds: float = 0.0,
    tz: tzinfo | None = None,
) -> float | None:
    """Return the next unix timestamp strictly after ``after`` when ``schedule`` fires."""
    jitter = max(0.0, float(jitter_seconds)) if recurring else 0.0
    if not recurring:
        ts = parse_one_shot_timestamp(schedule)
        if ts is not None:
            return ts if ts > after else None
    parsed = parse_cron(schedule)
    # Advance base occurrence until base + jitter is strictly after ``after``.
    cursor = float(after) - jitter
    for _ in range(4):
        base = parsed.next_after(cursor, tz=tz)
        fire = base + jitter
        if fire > after:
            return fire
        cursor = base
    return parsed.next_after(float(after), tz=tz) + jitter


def count_missed_runs(
    schedule: str,
    first_due: float,
    now: float,
    *,
    recurring: bool = True,
    jitter_seconds: float = 0.0,
    limit: int = 100,
    tz: tzinfo | None = None,
) -> int:
    """Count how many scheduled fires fell in ``[first_due, now]`` (capped at ``limit``)."""
    if first_due > now:
        return 0
    if not recurring:
        return 1
    parsed = parse_cron(schedule)
    jitter = max(0.0, float(jitter_seconds))
    count = 1
    cursor = first_due - jitter
    while count < limit:
        nxt = parsed.next_after(cursor, tz=tz)
        if nxt + jitter > now:
            break
        count += 1
        cursor = nxt
    return count


CronDispatcher = Callable[[CronJob, int, bool, Callable[[], bool]], Awaitable["str | None"]]


class _DispatchGuard:
    """Callable ``still_wanted`` predicate that coordinates handoff and shielded launch outcomes."""

    __slots__ = (
        "_check",
        "handed_over",
        "cancelled_after_handoff",
        "launch_result",
        "launch_commission_id",
        "retryable_unstarted",
        "_on_launch_done",
        "_finalized",
    )

    def __init__(
        self,
        check: Callable[[], bool],
        *,
        on_launch_done: Callable[[bool, str | None, bool], Awaitable[None]] | None = None,
    ) -> None:
        self._check = check
        self.handed_over = False
        self.cancelled_after_handoff = False
        self.launch_result: bool | None = None
        self.launch_commission_id: str | None = None
        self.retryable_unstarted = False
        self._on_launch_done = on_launch_done
        self._finalized = False

    def __call__(self) -> bool:
        return self._check()

    def mark_handed_over(self) -> None:
        """Record that the commission has been queued or handed to a shielded launch."""
        self.handed_over = True

    async def report_launch_result(
        self,
        started: bool,
        commission_id: str | None,
        *,
        retryable: bool = False,
    ) -> None:
        """Finalize a claimed job when a shielded launch finishes after caller cancellation."""
        self.launch_result = started
        self.launch_commission_id = commission_id
        self.retryable_unstarted = (not started) and bool(retryable)
        if self.cancelled_after_handoff and not self._finalized and self._on_launch_done is not None:
            self._finalized = True
            await self._on_launch_done(started, commission_id, self.retryable_unstarted)

    async def on_caller_cancelled(self) -> None:
        """Record caller cancellation after handoff and finalize if launch already finished."""
        self.cancelled_after_handoff = True
        if self.launch_result is not None and not self._finalized and self._on_launch_done is not None:
            self._finalized = True
            await self._on_launch_done(self.launch_result, self.launch_commission_id, self.retryable_unstarted)


class CronScheduler:
    """In-process software scheduler for persisted ``cron_jobs`` rows.

    Starts lazily on first ``kick()`` (never at application startup), detects OS
    sleep-resume jumps via wall-vs-monotonic clock drift and waits a 60-second
    settling buffer, defers cleanly while NekoPower is switched off or held, and
    catches up at most ``CRON_CATCHUP_MAX_RUNS`` missed occurrence per job.
    """

    def __init__(
        self,
        ledger: Ledger,
        dispatch: CronDispatcher,
        *,
        enabled: Callable[[], bool] | None = None,
        clock: Callable[[], float] | None = None,
        monotonic: Callable[[], float] | None = None,
        sleep_detect_seconds: float | None = None,
        resume_buffer_seconds: float | None = None,
        poll_fallback_seconds: float | None = None,
        on_active: Callable[[], None] | None = None,
        has_queued: Callable[[], bool] | None = None,
        admit: Callable[[CronJob], Awaitable[bool]] | None = None,
    ) -> None:
        self._ledger = ledger
        self._dispatch = dispatch
        self._enabled = enabled if enabled is not None else (lambda: True)
        self._clock = clock if clock is not None else ledger._clock
        self._mono = monotonic if monotonic is not None else _default_monotonic
        self._sleep_detect = sleep_detect_seconds
        self._resume_buffer = resume_buffer_seconds
        self._poll_fallback = poll_fallback_seconds
        self._on_active = on_active
        self._has_queued = has_queued if has_queued is not None else (lambda: False)
        # Whether there is room for a job to run now. One that is due and has
        # none stays due, untouched, and is asked about again.
        self._admit = admit
        self._wake = asyncio.Event()
        self._tick_lock = asyncio.Lock()
        self._task: asyncio.Task[None] | None = None
        self._closed = False
        self._holds = 0
        self._generation = 0
        self._last_wall: float | None = None
        self._last_mono: float | None = None
        self._resume_not_before: float = 0.0
        self._sleep_jumps_detected = 0
        self._clock_lock = threading.Lock()

    @property
    def holding(self) -> bool:
        """Whether firing is currently paused by one or more active holds."""
        return self._holds > 0

    @property
    def generation(self) -> int:
        """Current stop-all generation counter."""
        return self._generation

    def is_stopped_since(self, gen: int) -> bool:
        """Return whether the scheduler closed, is held, or passed a stop-all since ``gen``."""
        return self._closed or self._holds > 0 or self._generation != gen

    def is_enabled(self) -> bool:
        """Return whether the scheduler's enabled predicate currently permits firing."""
        return bool(self._enabled())

    def _sleep_detect_threshold(self) -> float:
        if self._sleep_detect is not None:
            return self._sleep_detect
        from config.nekopower_settings import CRON_SLEEP_DETECT_SECONDS

        return CRON_SLEEP_DETECT_SECONDS

    def _resume_buffer_duration(self) -> float:
        if self._resume_buffer is not None:
            return self._resume_buffer
        from config.nekopower_settings import CRON_SLEEP_RESUME_BUFFER_SECONDS

        return CRON_SLEEP_RESUME_BUFFER_SECONDS

    def _poll_interval(self) -> float:
        if self._poll_fallback is not None:
            return self._poll_fallback
        from config.nekopower_settings import CRON_POLL_FALLBACK_SECONDS

        return CRON_POLL_FALLBACK_SECONDS

    def hold(self) -> None:
        """Pause firing while a stop-all is in progress and invalidate in-flight dispatches."""
        self._holds += 1
        self._generation += 1

    def release(self) -> None:
        """Resume scheduling once all holds are released."""
        self._holds = max(0, self._holds - 1)
        if not self._holds:
            self.kick()

    def kick(self) -> None:
        """Wake the scheduler loop and start it lazily if needed."""
        if self._closed:
            return
        self._wake.set()
        if self._task is None or self._task.done():
            try:
                asyncio.get_running_loop()
            except RuntimeError:
                return
            self._task = asyncio.ensure_future(self._run())

    def ensure_running(self) -> None:
        """Start the scheduler loop if idle without disrupting an active backoff wait."""
        if self._closed:
            return
        if self._task is None or self._task.done():
            self.kick()

    async def close(self) -> None:
        """Stop the background loop without dropping persisted jobs."""
        self._closed = True
        self._wake.set()
        task, self._task = self._task, None
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    # -- CRUD operations --------------------------------------------------

    async def list_jobs(self, *, lanlan_name: str | None = None, enabled_only: bool = False) -> list[CronJob]:
        """Return persisted cron jobs, newest first."""
        return await self._ledger.cron_list(lanlan_name=lanlan_name, enabled_only=enabled_only)

    async def get_job(self, job_id: str) -> CronJob | None:
        """Return one persisted cron job by id."""
        return await self._ledger.cron_get(job_id)

    async def create_job(
        self,
        *,
        name: str,
        schedule: str,
        prompt: str,
        lanlan_name: str,
        recurring: bool = True,
        project: str | None = None,
        session_id: str | None = None,
        delivery: str = "passive",
        enabled: bool = True,
        expires_at: float | None = None,
        no_expiry: bool = False,
        catch_up: bool = True,
        jitter_seconds: float | None = None,
    ) -> CronJob:
        """Validate and persist a new cron job, waking the scheduler."""
        from config.nekopower_settings import (
            CRON_DEFAULT_EXPIRES_SECONDS,
            CRON_MAX_JITTER_SECONDS,
            CRON_MAX_JOBS,
            CRON_PROMPT_MAX_TOKENS,
        )
        from utils.tokenize import truncate_to_tokens

        if await self._ledger.cron_count() >= CRON_MAX_JOBS:
            raise ValueError("too_many_jobs")
        clean_name = " ".join(str(name or "").split())[:120]
        if not clean_name:
            raise ValueError("bad_name")
        clean_prompt = truncate_to_tokens(str(prompt or "").strip(), CRON_PROMPT_MAX_TOKENS)
        if not clean_prompt:
            raise ValueError("bad_prompt")
        if delivery not in DELIVERIES:
            raise ValueError("bad_delivery")
        clean_schedule = validate_schedule(schedule, recurring=recurring)
        resolved_project = await self._resolve_session_project(session_id or None, project or None)

        now = float(self._clock())
        job_id = await self._new_job_id()
        jitter = (
            max(0.0, min(float(jitter_seconds), CRON_MAX_JITTER_SECONDS))
            if jitter_seconds is not None
            else (deterministic_jitter(job_id, CRON_MAX_JITTER_SECONDS) if recurring else 0.0)
        )
        if expires_at is not None:
            resolved_expires: float | None = float(expires_at)
        elif recurring and not no_expiry:
            resolved_expires = now + CRON_DEFAULT_EXPIRES_SECONDS
        else:
            resolved_expires = None

        next_run = next_fire_time(clean_schedule, now, recurring=recurring, jitter_seconds=jitter) if enabled else None
        if enabled and next_run is None:
            raise CronExpressionError("schedule has no upcoming run time")
        if resolved_expires is not None and next_run is not None and next_run >= resolved_expires:
            raise ValueError("expires_before_next_run")

        job = await self._ledger.cron_create(
            max_jobs=CRON_MAX_JOBS,
            id=job_id,
            name=clean_name,
            schedule=clean_schedule,
            recurring=recurring,
            prompt=clean_prompt,
            project=resolved_project,
            session_id=session_id or None,
            lanlan_name=str(lanlan_name or ""),
            delivery=delivery,
            jitter_seconds=jitter,
            enabled=enabled,
            expires_at=resolved_expires,
            next_run_at=next_run,
            catch_up=catch_up,
        )
        if job.enabled:
            self.kick()
        return job

    async def _resolve_session_project(self, session_id: str | None, project: str | None) -> str | None:
        """Ensure cron ``project`` and ``session_id`` agree on scope, deriving project from the session when unset."""
        if not session_id:
            return project
        session = await self._ledger.get_session(session_id)
        if session is None:
            return project
        if session.project is not None:
            if project is not None and project != session.project:
                raise ValueError("session_project_mismatch")
            return session.project
        if project is not None:
            raise ValueError("session_project_mismatch")
        return None

    async def _new_job_id(self) -> str:
        from nekopower.host.ledger import new_cron_job_id

        return new_cron_job_id()

    async def update_job(self, job_id: str, **changes: Any) -> CronJob | None:
        """Update an existing cron job, recomputing ``next_run_at`` when schedule or enabled changes."""
        from config.nekopower_settings import CRON_MAX_JITTER_SECONDS, CRON_PROMPT_MAX_TOKENS
        from utils.tokenize import truncate_to_tokens

        for _attempt in range(8):
            existing = await self._ledger.cron_get(job_id)
            if existing is None:
                return None

            updates: dict[str, Any] = {}
            if "name" in changes:
                clean_name = " ".join(str(changes["name"] or "").split())[:120]
                if not clean_name:
                    raise ValueError("bad_name")
                updates["name"] = clean_name
            if "prompt" in changes:
                clean_prompt = truncate_to_tokens(str(changes["prompt"] or "").strip(), CRON_PROMPT_MAX_TOKENS)
                if not clean_prompt:
                    raise ValueError("bad_prompt")
                updates["prompt"] = clean_prompt
            if "delivery" in changes:
                if changes["delivery"] not in DELIVERIES:
                    raise ValueError("bad_delivery")
                updates["delivery"] = changes["delivery"]
            if "project" in changes:
                updates["project"] = changes["project"] or None
            if "session_id" in changes:
                updates["session_id"] = changes["session_id"] or None
            if "session_id" in changes or "project" in changes:
                eff_session = updates.get("session_id", existing.session_id)
                eff_project = updates.get("project", existing.project)
                resolved_project = await self._resolve_session_project(eff_session, eff_project)
                if "project" in updates or resolved_project != existing.project:
                    updates["project"] = resolved_project
            if "catch_up" in changes:
                updates["catch_up"] = bool(changes["catch_up"])
            recurring = bool(changes.get("recurring", existing.recurring))
            if "recurring" in changes:
                updates["recurring"] = recurring
            if "expires_at" in changes:
                raw_expires = changes["expires_at"]
                if raw_expires is not None:
                    exp_val = float(raw_expires)
                    if not math.isfinite(exp_val):
                        raise ValueError("bad_number")
                    updates["expires_at"] = exp_val
                else:
                    updates["expires_at"] = None
            elif "no_expiry" in changes or ("recurring" in changes and recurring != existing.recurring):
                from config.nekopower_settings import CRON_DEFAULT_EXPIRES_SECONDS

                no_expiry_val = bool(changes.get("no_expiry", False))
                updates["expires_at"] = (
                    None
                    if (no_expiry_val or not recurring)
                    else (float(self._clock()) + CRON_DEFAULT_EXPIRES_SECONDS)
                )
            schedule = existing.schedule
            if "schedule" in changes or "recurring" in changes:
                schedule = validate_schedule(str(changes.get("schedule", existing.schedule)), recurring=recurring)
                updates["schedule"] = schedule
            jitter = existing.jitter_seconds
            if "jitter_seconds" in changes:
                raw_jitter = changes["jitter_seconds"]
                if raw_jitter is None:
                    jitter = deterministic_jitter(job_id, CRON_MAX_JITTER_SECONDS) if recurring else 0.0
                else:
                    jitter_val = float(raw_jitter)
                    if not math.isfinite(jitter_val):
                        raise ValueError("bad_number")
                    jitter = max(0.0, min(jitter_val, CRON_MAX_JITTER_SECONDS))
                updates["jitter_seconds"] = jitter
            # Claims can temporarily set enabled=False, next_run_at=None (one-shot
            # jobs, or recurring jobs whose next run fell past the previous expiry)
            # while awaiting handoff. Explicit schedule/enabled edits clear
            # claim_token in Ledger.cron_update(), so an explicit user disable is
            # never mistaken for a transient claim disable.
            transient_claim_disable = (
                "enabled" not in changes
                and not existing.enabled
                and existing.claim_token is not None
            )
            explicit_disable = ("enabled" in changes) and (not bool(changes["enabled"]))
            effective_jitter_change = "jitter_seconds" in changes and (recurring or existing.recurring)
            schedule_only_keys = any(k in changes for k in ("schedule", "recurring")) or effective_jitter_change
            enabled = True if (transient_claim_disable and schedule_only_keys) else bool(changes.get("enabled", existing.enabled))
            if "enabled" in changes or (transient_claim_disable and schedule_only_keys):
                updates["enabled"] = enabled

            schedule_changed = schedule_only_keys or "enabled" in changes
            expires_only = "expires_at" in updates and not schedule_changed
            preserve_claim = False
            if schedule_changed or expires_only:
                now = float(self._clock())
                expires = updates.get("expires_at", existing.expires_at)
                if enabled:
                    if expires_only and existing.next_run_at is not None:
                        # Evaluate current claim validity separately from subsequent next_run_at:
                        # if already expired now, cancel both; if only next_run_at falls past the
                        # shortened expiry, keep any active claim alive while disabling future runs.
                        if expires is not None and now >= expires:
                            updates["enabled"] = False
                            updates["next_run_at"] = None
                        elif expires is not None and existing.next_run_at >= expires:
                            updates["enabled"] = False
                            updates["next_run_at"] = None
                            preserve_claim = True
                    else:
                        nxt = next_fire_time(schedule, now, recurring=recurring, jitter_seconds=jitter)
                        if nxt is None or (expires is not None and nxt >= expires):
                            updates["enabled"] = False
                            updates["next_run_at"] = None
                        else:
                            updates["next_run_at"] = nxt
                elif expires_only and transient_claim_disable:
                    # Updating expiry on a transiently claim-disabled job: cancel if already
                    # expired now; if recurring and extended, restore future scheduling while
                    # preserving the active claim.
                    if expires is not None and now >= expires:
                        updates["enabled"] = False
                        updates["next_run_at"] = None
                    elif existing.recurring:
                        anchor = max(now, existing.last_run_at) if existing.last_run_at is not None else now
                        nxt = next_fire_time(schedule, anchor, recurring=True, jitter_seconds=jitter)
                        if nxt is not None and (expires is None or nxt < expires):
                            updates["enabled"] = True
                            updates["next_run_at"] = nxt
                            preserve_claim = True
                else:
                    updates["next_run_at"] = None

            try:
                updated = await self._ledger.cron_update(
                    job_id,
                    preserve_claim=preserve_claim,
                    expected_revision=existing.revision,
                    explicit_disable=explicit_disable,
                    **updates,
                )
            except CronRevisionConflict:
                continue
            if updated is not None and updated.enabled:
                self.kick()
            if updated is not None and self._on_active is not None and self._has_queued():
                self._on_active()
            return updated
        raise RuntimeError("cron_update_conflict")

    async def delete_job(self, job_id: str) -> bool:
        """Delete a cron job by id."""
        removed = await self._ledger.cron_delete(job_id)
        if removed and self._on_active is not None and self._has_queued():
            self._on_active()
        return removed

    async def run_now(self, job_id: str) -> dict[str, Any] | None:
        """Manually trigger a job right away without altering its regular cadence."""
        job = await self._ledger.cron_get(job_id)
        if job is None:
            return None
        gen = self._generation

        def still_wanted() -> bool:
            return not self._closed and self._holds == 0 and self._generation == gen and self._enabled()

        now = float(self._clock())
        if still_wanted() and not await self._admitted(job):
            return {"job": job.to_json(), "commission_id": None, "status": "low_disk"}
        commission_id = await self._dispatch(job, 0, True, still_wanted) if still_wanted() else None
        status = "dispatched" if commission_id else "skipped"
        updated: CronJob | None = job
        if commission_id is not None:
            # Record manual dispatch without disturbing any active automatic claim_token or schedule_revision.
            updated = await self._ledger.cron_update(
                job.id,
                last_run_at=now,
                last_commission_id=commission_id,
                last_status=status,
            )
        return {
            "job": (updated or job).to_json(),
            "commission_id": commission_id,
            "status": status,
        }

    async def _admitted(self, job: CronJob) -> bool:
        """Return whether there is room for ``job`` to run now; a check that fails lets it run."""
        if self._admit is None:
            return True
        try:
            return await self._admit(job)
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - a check that fails holds nothing up
            logger.warning("whether cron job %s may run could not be told", job.id, exc_info=True)
            return True

    # -- Loop & sleep-resume detection ------------------------------------

    def _observe_clocks(self) -> tuple[float, float, float]:
        """Sample wall and monotonic clocks and detect OS sleep-resume jumps.

        Returns ``(wall_now, mono_now, remaining_buffer_seconds)``.
        Thread-safe so dispatch predicates running inside ledger transactions
        can check the recovery buffer without racing the scheduler loop.
        """
        with self._clock_lock:
            wall_now = float(self._clock())
            mono_now = float(self._mono())
            if self._last_wall is not None and self._last_mono is not None:
                wall_delta = wall_now - self._last_wall
                mono_delta = mono_now - self._last_mono
                jump = wall_delta - mono_delta
                if jump > self._sleep_detect_threshold():
                    self._sleep_jumps_detected += 1
                    buf = self._resume_buffer_duration()
                    self._resume_not_before = max(self._resume_not_before, mono_now + buf)
                    logger.info(
                        "cron detected system sleep/resume jump (%.1fs); deferring execution for %.0fs",
                        jump,
                        buf,
                    )
            self._last_wall = wall_now
            self._last_mono = mono_now
            remaining = max(0.0, self._resume_not_before - mono_now)
            return wall_now, mono_now, remaining

    def in_resume_buffer(self) -> bool:
        """Return whether the scheduler is currently inside a post-sleep settling buffer."""
        return self._observe_clocks()[2] > 0.0

    def notify_system_resume(self, *, buffer_seconds: float | None = None) -> float:
        """Explicitly activate the post-resume settling buffer (e.g. from OS powerMonitor resume)."""
        buf = self._resume_buffer_duration() if buffer_seconds is None else max(0.0, float(buffer_seconds))
        with self._clock_lock:
            wall_now = float(self._clock())
            mono_now = float(self._mono())
            self._last_wall = wall_now
            self._last_mono = mono_now
            self._sleep_jumps_detected += 1
            self._resume_not_before = max(self._resume_not_before, mono_now + buf)
            remaining = max(0.0, self._resume_not_before - mono_now)
        if not self._closed and self._task is not None and not self._task.done():
            self._wake.set()
        return remaining

    async def tick(self) -> float | None:
        """Run one scheduling pass. Returns seconds until next check, or None when idle."""
        async with self._tick_lock:
            return await self._tick_locked()

    async def _tick_locked(self) -> float | None:
        from config.nekopower_settings import CRON_CATCHUP_MAX_RUNS

        wall_now, _mono_now, remaining_buffer = self._observe_clocks()
        if self._closed:
            return None
        if remaining_buffer > 0.0:
            return remaining_buffer
        if self._holds > 0 or not self._enabled():
            if self._has_queued():
                # Retry pending cancellations of invalidated queued commissions
                # even while paused; valid paused runs stay gated by queued_ready.
                if self._on_active is not None:
                    self._on_active()
                return self._poll_interval()
            next_due = await self._ledger.cron_next_due()
            if next_due is None:
                return None
            return self._poll_interval()

        if self._on_active is not None and self._has_queued():
            self._on_active()

        due_jobs = await self._ledger.cron_due(wall_now)
        # All at once: one after another, disks slow to answer would add up,
        # and make a job that comes due meanwhile late enough to be skipped.
        live = [job for job in due_jobs if job.expires_at is None or wall_now < job.expires_at]
        room = await asyncio.gather(*(self._admitted(job) for job in live))
        held_back = {job.id for job, has_room in zip(live, room) if not has_room}
        for job in due_jobs:
            if self._closed or self._holds > 0 or not self._enabled():
                return self._poll_interval()
            job_now, _job_mono, rem = self._observe_clocks()
            if rem > 0.0:
                return rem
            if job.id in held_back:
                continue
            await self._process_due_job(
                job, job_now, max_catchup=CRON_CATCHUP_MAX_RUNS, tick_wall_now=wall_now
            )
            rem_after = max(0.0, self._resume_not_before - float(self._mono()))
            if rem_after > 0.0:
                return rem_after

        if held_back:
            # Those held back stay due, and are asked about again after the
            # poll interval, not at once over and over. The others are run on
            # time, one that came due during this pass included.
            now = float(self._clock())
            others = [
                max(0.0, job.next_run_at - now)
                for job in await self._ledger.cron_list(enabled_only=True)
                if job.next_run_at is not None and job.id not in held_back
            ]
            return min([self._poll_interval(), *others])
        next_due = await self._ledger.cron_next_due()
        if next_due is None:
            return self._poll_interval() if self._has_queued() else None
        wait = max(0.0, next_due - float(self._clock()))
        return min(wait, self._poll_interval())

    async def _process_due_job(
        self,
        job: CronJob,
        wall_now: float,
        *,
        max_catchup: int,
        tick_wall_now: float | None = None,
    ) -> None:
        gen = self._generation

        def still_wanted() -> bool:
            return not self._closed and self._holds == 0 and self._generation == gen and self._enabled()

        if not still_wanted():
            return
        if job.next_run_at is not None and job.next_run_at > wall_now:
            return
        if job.expires_at is not None and wall_now >= job.expires_at:
            await self._ledger.cron_claim(
                job.id,
                expected_next_run_at=job.next_run_at,
                expected_updated_at=job.updated_at,
                expected_revision=job.revision,
                enabled=False,
                next_run_at=None,
                last_status="expired",
            )
            return

        first_due = job.next_run_at if job.next_run_at is not None else wall_now
        # Measure catch-up eligibility against tick start so a slow earlier job
        # in the same tick never flips a due-on-time peer into catch-up.
        catchup_ref = tick_wall_now if tick_wall_now is not None else wall_now
        eligible_missed_total = count_missed_runs(
            job.schedule,
            first_due,
            catchup_ref,
            recurring=job.recurring,
            jitter_seconds=job.jitter_seconds,
        )
        eligible_missed_earlier = max(0, eligible_missed_total - 1)
        overdue_seconds = max(0.0, catchup_ref - first_due)
        is_catchup = eligible_missed_earlier > 0 or overdue_seconds > 60.0

        # Separately count occurrences actually skipped when advancing next_run_at
        # past wall_now (e.g. if an earlier peer in the same tick took >60s).
        if wall_now > catchup_ref:
            missed_total = count_missed_runs(
                job.schedule,
                first_due,
                wall_now,
                recurring=job.recurring,
                jitter_seconds=job.jitter_seconds,
            )
        else:
            missed_total = eligible_missed_total
        missed_earlier = max(0, missed_total - 1)

        # Compute next strictly future run before firing so a single dispatch never loops.
        next_run: float | None = None
        still_enabled = False
        if job.recurring:
            candidate = next_fire_time(
                job.schedule,
                wall_now,
                recurring=True,
                jitter_seconds=job.jitter_seconds,
            )
            if candidate is not None and (job.expires_at is None or candidate < job.expires_at):
                next_run = candidate
                still_enabled = True

        should_fire = (not is_catchup) or (job.catch_up and max_catchup >= 1)
        if not should_fire:
            if not still_wanted():
                return
            await self._ledger.cron_claim(
                job.id,
                expected_next_run_at=job.next_run_at,
                expected_updated_at=job.updated_at,
                expected_revision=job.revision,
                enabled=still_enabled,
                next_run_at=next_run,
                last_status="missed_skipped",
                missed_count=job.missed_count + missed_total,
            )
            return

        claimed_schedule_revision = job.schedule_revision + 1
        claim_token = uuid.uuid4().hex

        async def _restore_interrupted() -> None:
            await self._ledger.cron_restore_claim(
                job.id,
                claim_token=claim_token,
                claimed_schedule_revision=claimed_schedule_revision,
                enabled=job.enabled,
                next_run_at=job.next_run_at,
                last_run_at=job.last_run_at,
                last_status=job.last_status,
                missed_count=job.missed_count,
            )

        async def _mark_expired_claim() -> bool:
            # Finalize an expired claim only if the authoritative ledger row is still expired.
            return await self._ledger.cron_restore_claim(
                job.id,
                claim_token=claim_token,
                claimed_schedule_revision=claimed_schedule_revision,
                enabled=False,
                next_run_at=None,
                last_run_at=job.last_run_at,
                last_status="expired",
                missed_count=job.missed_count,
                only_if_expired_at=float(self._clock()),
            )

        async def _finalize_unstarted() -> None:
            try:
                live = await self._ledger.cron_get(job.id)
                if live is not None and live.expires_at is not None and float(self._clock()) >= live.expires_at:
                    if await _mark_expired_claim():
                        return
                await _restore_interrupted()
            except Exception:  # noqa: BLE001 - shield claim restore if expiry lookup hits a ledger error
                logger.warning(
                    "finalizing unstarted cron job %s failed; attempting shielded claim restore",
                    job.id,
                    exc_info=True,
                )
                with contextlib.suppress(Exception):
                    await asyncio.shield(_restore_interrupted())

        async def _finalize_failed(status_text: str, cid: str | None = None) -> None:
            try:
                await self._ledger.cron_update(
                    job.id,
                    clear_claim_token=claim_token,
                    only_if_dispatching_status=True,
                    last_status=status_text,
                    **({"last_commission_id": cid} if cid is not None else {}),
                )
            except Exception:  # noqa: BLE001 - keep advanced schedule rather than spinning retries
                logger.warning("marking failed cron job %s failed", job.id, exc_info=True)

        async def _on_launch_done(started: bool, cid: str | None, retryable: bool) -> None:
            if started:
                if cid is not None:
                    await self._ledger.cron_update(
                        job.id,
                        clear_claim_token=claim_token,
                        last_run_at=max(wall_now, float(self._clock())),
                        last_commission_id=cid,
                        last_status="dispatched",
                    )
            elif retryable:
                await _finalize_unstarted()
            else:
                await _finalize_failed("failed", cid)

        if not still_wanted():
            return
        guard = _DispatchGuard(still_wanted, on_launch_done=_on_launch_done)
        claim_attempted = False
        dispatch_failed = False
        try:
            # Atomically claim the job only if it still exists, is enabled, and
            # matches the due schedule we selected; persist next_run_at before
            # dispatch so a crash mid-dispatch cannot trigger a storm on restart.
            claim_attempted = True
            claimed = await self._ledger.cron_claim(
                job.id,
                expected_next_run_at=job.next_run_at,
                expected_updated_at=job.updated_at,
                expected_revision=job.revision,
                claim_token=claim_token,
                enabled=still_enabled,
                next_run_at=next_run,
                last_run_at=wall_now,
                last_status="dispatching",
                missed_count=job.missed_count + missed_earlier,
            )
            if claimed is None:
                return
            if not still_wanted():
                await _restore_interrupted()
                return
            _, _, rem_after_claim = self._observe_clocks()
            if rem_after_claim > 0.0:
                await _restore_interrupted()
                return
            try:
                # Pass only pre-tick missed runs into the catch-up prompt so
                # in-tick queueing behind a slow peer is not blamed on sleep/offline.
                commission_id = await self._dispatch(claimed, eligible_missed_earlier, False, guard)
                status = "dispatched" if commission_id else "skipped"
                if commission_id is not None:
                    guard.mark_handed_over()
            except Exception as exc:  # noqa: BLE001 - one bad job never stops the scheduler
                logger.warning("dispatching cron job %s failed (%s)", job.id, type(exc).__name__, exc_info=True)
                commission_id = None
                status = f"failed:{type(exc).__name__}"
                dispatch_failed = True
            if commission_id is None and guard.launch_result is True:
                # Opening prompt was already delivered to the runtime; settle
                # the dispatch and never restore the schedule for re-execution.
                commission_id = guard.launch_commission_id
                status = "dispatched"
                if commission_id is None:
                    await _finalize_failed("dispatched")
                    return
            if commission_id is None:
                should_restore = guard.retryable_unstarted or (
                    (not dispatch_failed) and (not guard.handed_over and guard.launch_result is None)
                )
                if should_restore:
                    await _finalize_unstarted()
                else:
                    fail_status = status if dispatch_failed else ("failed" if guard.launch_result is False else status)
                    await _finalize_failed(fail_status, guard.launch_commission_id)
                return
            await self._ledger.cron_update(
                job.id,
                clear_claim_token=claim_token,
                last_run_at=max(wall_now, float(self._clock())),
                last_commission_id=commission_id,
                last_status=status,
            )
        except asyncio.CancelledError:
            # Restore only if cancellation struck before handoff (including
            # mid-claim on the SQLite worker thread or during post-dispatch
            # unhanded-over finalization). If cancellation struck after handoff
            # to a shielded launch, mark the guard so the launch finalizer
            # restores iff the launch explicitly aborted before prompt delivery.
            if not guard.handed_over:
                if claim_attempted and not dispatch_failed and guard.launch_result is None:
                    await asyncio.shield(_restore_interrupted())
            else:
                await asyncio.shield(guard.on_caller_cancelled())
            raise

    async def _run(self) -> None:
        while not self._closed:
            self._wake.clear()
            try:
                delay = await self.tick()
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - back off and keep scheduler resilient
                logger.warning("cron scheduler tick failed", exc_info=True)
                delay = self._poll_interval()
            if self._closed:
                return
            if delay is None:
                # No enabled jobs remain; stop the task until the next kick().
                if not self._wake.is_set():
                    return
                continue
            if delay <= 0.0:
                await asyncio.sleep(0)
                continue
            with contextlib.suppress(asyncio.TimeoutError):
                await asyncio.wait_for(self._wake.wait(), timeout=delay)
