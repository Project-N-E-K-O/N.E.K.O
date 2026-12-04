"""The frontend's proactive-chat timer, without the frontend.

In the application the *page* decides when NEKO may speak first: a timer in
``static/app/app-proactive.js`` calls ``POST /api/proactive_chat`` and backs
off the longer the user stays silent. The backend only answers the call. A
headless run therefore has to keep that timer itself; this module is the
timer's arithmetic (text mode), kept free of I/O so it can be unit-tested.

What is reproduced, with the page's constants:

- delay ``base * M1**level`` up to the level where it reaches about 120 s,
  then ``* M2`` per level, capped at one hour, with +/-12 % jitter and six
  extra seconds on the first firing after (re)scheduling from scratch;
- the level rises only when a request was really sent and counted: by one per
  request below the first cap, with 9 % probability per request in the four
  slow levels after it, by one per request beyond;
- a user message resets the level to zero; NEKO finishing a turn only
  restarts the countdown;
- when the backend answers ``next_schedule_fixed_mode: true`` (it does while
  it judges the user to be gaming or working with focus, and then only looks
  at the screen) the next firing comes after exactly the base interval, with
  no jitter, and the level goes back to zero; the mode stays until an answer
  says ``false``.

The page puts no limit on how many requests one idle window sends.

What is an approximation, and why it is acceptable for a text-only sandbox:

- The page has gates this model treats as always open: tutorial and
  ice-breaker periods, the goodbye state, a game route being active, another
  window being the leader, the system having just woken from sleep.
- "The input box is focused or the user is typing" delays the page's timer by
  at least 30 s; here the simulated user never has a half-typed message while
  idle, so only the rule "no request within 20 s of a user message" is kept.
- Music modes need a player; the headless frontend always reports that
  nothing is playing.
- The page skips a firing while NEKO is still speaking; speech is off here.
"""
from __future__ import annotations

import math
import random

TARGET_SECONDS = 120.0
M1 = 1.09167
M2 = 1.55
SLOW_LEVELS = 4
SLOW_LEVEL_UP_PROBABILITY = 0.09
HARD_CAP_SECONDS = 3600.0
JITTER = 0.12
FIRST_FIRE_EXTRA_SECONDS = 6.0
#: The page drops a firing that comes within this long after a user message.
MIN_SECONDS_AFTER_USER_INPUT = 20.0
#: Outcomes that do not advance the back-off level.
UNCOUNTED_STATUS = frozenset({403, 409})
UNCOUNTED_REASON = "PASS_SYSTEM_INACTIVE"


class ProactiveTimer:
    """Back-off state of the proactive-chat timer of one open window."""

    def __init__(self, base_interval_seconds: float, rng: random.Random) -> None:
        if base_interval_seconds <= 0:
            raise ValueError("base interval must be positive")
        self.base = float(base_interval_seconds)
        self._rng = rng
        self.level = 0
        self._first = True
        #: The backend asked for a fixed interval (see the module docstring).
        self.fixed_mode = False
        if self.base >= TARGET_SECONDS:
            self.cap1 = 0
        else:
            self.cap1 = math.ceil(math.log(TARGET_SECONDS / self.base) / math.log(M1))
        self.cap2 = self.cap1 + SLOW_LEVELS

    def reset(self) -> None:
        """The user sent a message: back to the shortest interval."""
        self.level = 0
        self._first = True

    def raw_delay(self) -> float:
        """The delay of the current level before jitter."""
        if self.level < self.cap1:
            return self.base * M1**self.level
        return min(self.base * M1**self.cap1 * M2 ** (self.level - self.cap1), HARD_CAP_SECONDS)

    def next_delay(self) -> float:
        """Seconds until the next firing, counted from now."""
        if self.fixed_mode:
            self.level = 0
            delay = self.base
        else:
            delay = self.raw_delay() * self._rng.uniform(1.0 - JITTER, 1.0 + JITTER)
        if self._first:
            delay += FIRST_FIRE_EXTRA_SECONDS
            self._first = False
        return delay

    def request_sent(
        self, *, status: int | None, reason_code: str = "", next_schedule_fixed_mode: object = None
    ) -> bool:
        """Account for one request. Returns whether it advanced the level.

        ``next_schedule_fixed_mode`` is the field of that name in the answer;
        only a real boolean changes the mode, as on the page.
        """
        if isinstance(next_schedule_fixed_mode, bool):
            self.fixed_mode = next_schedule_fixed_mode
        if status in UNCOUNTED_STATUS or reason_code == UNCOUNTED_REASON or status is None:
            return False
        if self.fixed_mode:
            return False
        if self.level < self.cap1:
            self.level += 1
            return True
        if self.level < self.cap2:
            if self._rng.random() < SLOW_LEVEL_UP_PROBABILITY:
                self.level += 1
                return True
            return False
        self.level += 1
        return True


__all__ = [
    "FIRST_FIRE_EXTRA_SECONDS",
    "HARD_CAP_SECONDS",
    "MIN_SECONDS_AFTER_USER_INPUT",
    "ProactiveTimer",
    "TARGET_SECONDS",
]
