"""One character's optional work timer. No scheduler, playback or model I/O."""

from __future__ import annotations

import math
import time
from collections.abc import Callable
from dataclasses import dataclass, replace
from typing import Literal

from main_logic.activity_session import SessionSlot

Timer = Literal["focus", "rest"]
_DEFAULT_SECONDS = {"focus": 25 * 60.0, "rest": 5 * 60.0}
_REMINDER_WINDOW = 30.0


@dataclass(frozen=True, slots=True)
class WorkState:
    phase: Literal["seated", "focus", "rest"] = "seated"
    remaining_s: float | None = None
    paused: bool = False
    focus_s: float = 0.0
    deadline: float | None = None


@dataclass(frozen=True, slots=True)
class Interval:
    revision: int
    remaining_s: float
    phase: Timer
    deadline: float


class WorkSession:
    """Project a single optional interval from its last transition.

    Keep one instance per role. Ordinary reads do not checkpoint elapsed time.
    The host can wake at a deadline or simply read when it next needs state.
    """

    def __init__(self, *, clock: Callable[[], float] = time.monotonic):
        self._clock = clock
        self._slot = SessionSlot[WorkState]()
        self._owner = self._slot.fork("work")
        self._remind = False
        self._pending: Timer | None = None
        self._expires = 0.0
        self._save(WorkState())
        self.bookmark = None

    def replace_bookmark(self, replacement) -> None:
        # Publish the replacement before closing its predecessor. A shared
        # work parent stays alive, but no old alarm or timer can own the note.
        old, self.bookmark = self.bookmark, replacement
        if old is not None:
            old.close()

    def clear_bookmark(self) -> None:
        self.replace_bookmark(None)

    def rest_window(self) -> Interval | None:
        """Observe only an explicitly timed break. Never settle or arm a reminder."""
        interval = self.interval()
        return interval if interval is not None and interval.phase == "rest" else None

    def interval(self) -> Interval | None:
        """Read a running, explicitly bounded interval without advancing the clock."""
        state = self._slot.read(self._owner)
        revision = self._slot.revision
        if (state is None or revision is None or state.phase not in ("focus", "rest") or state.paused
                or state.deadline is None or state.remaining_s is None):
            return None
        now = self._clock()
        # Match start/resume's forward addition. Subtracting the same start
        # from a rounded deadline can exceed the duration by one ulp.
        if not math.isfinite(state.deadline) or not now < state.deadline <= now + state.remaining_s:
            return None
        left = min(state.remaining_s, state.deadline - now)
        return Interval(revision, left, state.phase, state.deadline)

    def _save(self, state: WorkState) -> WorkState:
        self._slot.publish(self._owner, state)
        return state

    def _at(self, now: float) -> WorkState:
        state = self._slot.read(self._owner)
        assert state is not None
        if self._pending and now >= self._expires:
            self._pending = None
        if state.deadline is None:
            return state

        assert state.remaining_s is not None and state.phase != "seated"
        left = min(state.remaining_s, max(0.0, state.deadline - now))
        focus = state.focus_s
        if state.phase == "focus":
            focus += state.remaining_s - left
        if left > 0:
            return replace(state, remaining_s=left, focus_s=focus)

        # A late observation settles just this interval. Never simulate a
        # backlog of focus/rest cycles or start a new timer without a request.
        self._expires = state.deadline + _REMINDER_WINDOW
        if self._remind and now < self._expires:
            self._pending = state.phase
        self._remind = False
        phase = "rest" if state.phase == "focus" else "seated"
        return self._save(WorkState(phase=phase, focus_s=focus))

    def read(self) -> WorkState:
        return self._at(self._clock())

    def timer_in_use(self) -> bool:
        """Include paused intervals and an earned alert until taken or expired."""
        return self.read().remaining_s is not None or self._pending is not None

    def sit(self) -> WorkState:
        """End the timer and withdraw any notice. Keep earned focus time."""
        state = self.read()
        self._pending = None
        self._remind = False
        return self._save(WorkState(focus_s=state.focus_s))

    def start(
        self,
        phase: Timer = "focus",
        duration_s: float | None = None,
        *,
        remind: bool = False,
    ) -> WorkState:
        if phase not in _DEFAULT_SECONDS:
            raise ValueError("unknown work timer")
        seconds = _DEFAULT_SECONDS[phase] if duration_s is None else duration_s
        if (
            type(seconds) not in (int, float)
            or not math.isfinite(seconds)
            or seconds <= 0
        ):
            raise ValueError("expected positive finite seconds")
        now = self._clock()
        deadline = now + seconds
        if not math.isfinite(deadline) or deadline <= now:
            raise ValueError("unrepresentable deadline")
        state = self._at(now)
        self._pending = None
        self._remind = remind is True
        return self._save(
            WorkState(phase, seconds, focus_s=state.focus_s, deadline=deadline)
        )

    def pause(self) -> WorkState:
        state = self.read()
        if state.deadline is None:
            return state
        return self._save(replace(state, paused=True, deadline=None))

    def resume(self) -> WorkState:
        now = self._clock()
        state = self._at(now)
        if not state.paused:
            return state
        assert state.remaining_s is not None
        return self._save(
            replace(state, paused=False, deadline=now + state.remaining_s)
        )

    @property
    def remind(self) -> bool:
        """Whether the current interval has an outstanding requested alert."""
        return self._remind

    def withdraw_break_alert(self) -> None:
        """Revoke only the notice, even if the clock settled before its wake."""
        if self.read().phase == "rest":
            self._remind = False
        if self._pending == "rest":
            self._pending = None

    def take_reminder(self) -> Timer | None:
        """Offer the agreed notice once. The host still owns actual delivery."""
        self.read()
        result, self._pending = self._pending, None
        return result

    def claim_alert(self) -> tuple[Timer, Callable[[], bool]] | None:
        """Keep the settled timer and its delivery window across translation."""
        phase = self.take_reminder()
        if phase is None:
            return None
        revision = self._slot.revision
        return phase, lambda: self._slot.revision == revision and self._clock() < self._expires
