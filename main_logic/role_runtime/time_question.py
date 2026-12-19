"""One explicit match estimate and a time constraint. Never save an appointment here."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone

_DATED = re.compile(r"/neko compare (\S+) ([0-9]{1,4})")
_ZONED_MINUTE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-5][0-9]"
    r"(?:Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)"
)


def _zoned_minute(stamp: str) -> datetime:
    """Accept the same known offset for a one-off estimate and an explicit plan."""
    # fromisoformat normalizes invalid offset minutes and treats -00:00 as UTC.
    if not _ZONED_MINUTE.fullmatch(stamp) or stamp.endswith("-00:00"):
        raise ValueError("invalid or unknown offset")
    return datetime.fromisoformat(stamp)


def _local_deadline(arrived: datetime, clock: time, *, tomorrow: bool = False) -> datetime | None:
    """Refuse a missing or ambiguous local wall time. Never assume tomorrow."""
    day = arrived.astimezone().date()
    if tomorrow:
        day += timedelta(days=1)
    local = datetime.combine(day, clock)
    deadline = local.astimezone()
    if (deadline != local.replace(fold=1).astimezone()
            or deadline.astimezone(timezone.utc).astimezone().replace(tzinfo=None) != local):
        return None
    return deadline


@dataclass(frozen=True, slots=True, repr=False)
class Estimate:
    limit: datetime | time | timedelta
    minutes: int

    @property
    def fixed(self) -> bool:
        return not isinstance(self.limit, timedelta)

    def window(self, arrived: datetime, now: datetime, *, ordered=False) -> tuple[datetime, int] | None:
        try:
            if isinstance(self.limit, datetime):
                return self.limit, self.minutes
            if not 0 <= (now - arrived).total_seconds() < 30:
                return None
            if isinstance(self.limit, time):
                deadline = _local_deadline(arrived, self.limit)
                if deadline is None or now >= deadline:
                    return None
            else:
                if not ordered and self.limit >= timedelta(minutes=self.minutes):
                    return None
                deadline = arrived + self.limit
            return deadline, self.minutes
        except (ValueError, OverflowError, OSError):
            return None


def estimate(text: str) -> Estimate | None:
    """Fast path for the explicit, zoned command only."""
    if type(text) is str and len(text) <= 512 and (match := _DATED.fullmatch(text)):
        try:
            minutes = int(match[2])
            if 1 <= minutes <= 1440:
                return Estimate(_zoned_minute(match[1]), minutes)
        except ValueError:
            pass
    return None


def from_decision(args: dict) -> Estimate | None:
    """Use exactly one stated bound. Never assume a date, duration or appointment."""
    if type(args) is not dict:
        return None
    minutes = args.get("minutes")
    if type(minutes) is not int or not 1 <= minutes <= 1440:
        return None
    if args.keys() == {"minutes", "leave_in"}:
        left = args["leave_in"]
        if type(left) is int and 1 <= left <= 1440:
            return Estimate(timedelta(minutes=left), minutes)
    if args.keys() == {"minutes", "clock"}:
        clock = args["clock"]
        if type(clock) is str and re.fullmatch(r"(?:[01][0-9]|2[0-3]):[0-5][0-9]", clock):
            return Estimate(time.fromisoformat(clock), minutes)
    return None
