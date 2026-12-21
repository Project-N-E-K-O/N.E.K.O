"""Local, advisory-only comparison of an offered game phase and an agreed break."""

from __future__ import annotations

import math
from collections.abc import Callable
from dataclasses import dataclass, field


@dataclass(frozen=True, slots=True, kw_only=True)
class GameConflict:
    """The guess allowance may extend past the break. Neither duration is a prediction.

    Host-only monotonic times and evidence identifiers stay out of the model.
    Revalidate current() on the owner loop before using any asynchronous result.
    """

    scene_id: str
    timer_revision: int
    deadline: float
    phase_started: float
    phase_limit_s: int
    current: Callable[[], bool] = field(repr=False, compare=False)

    @property
    def evidence_key(self) -> tuple[str, int, float, float, int]:
        return (self.scene_id, self.timer_revision, self.deadline, self.phase_started, self.phase_limit_s)

    def remaining(self, now: float) -> tuple[float, float] | None:
        """Seconds until break end and remaining nominal guess budget, only on overlap."""
        if not overlaps(self.phase_started, self.phase_limit_s, self.deadline, now):
            return None
        return self.deadline - now, self.phase_started + self.phase_limit_s - now


def overlaps(phase_started: float, phase_limit_s: int, deadline: float, now: float) -> bool:
    """Apply the same clock bounds on first observation and every later read."""
    return (
        type(phase_limit_s) is int and 0 < phase_limit_s <= 86400
        and all(type(t) in (float, int) and math.isfinite(t) for t in (phase_started, deadline, now))
        and phase_started <= now < deadline < phase_started + phase_limit_s
    )
