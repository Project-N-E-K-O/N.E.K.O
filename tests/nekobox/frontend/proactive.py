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

What the sandbox adds on top, and the page does not do (``stop_when_unanswered``,
on unless the run configuration turns it off): nobody answering makes the
timer slow down and then stop. Every request the backend really spoke on
(``success`` and ``action == "chat"``) counts as one unanswered message until
the user sends one. From the fifth on, the next wait is doubled again each time
(x2, x4, x8 on top of the back-off, also in the fixed mode); at the eighth, or
when the next firing would come 30 minutes or more after the first unanswered
message, no more requests are sent. A user message clears the count and goes
back to the initial pace.

What is an approximation, and why it is acceptable for a text-only sandbox:

- The new-user icebreaker's hold (while it runs, and for two hours after
  one left unfinished) and the conversation settings (proactive chat off,
  its modes, its interval) are the page's features
  (:mod:`tests.nekobox.frontend.features`); the engine asks them before every
  firing. The tour itself is not played. The other gates of the page are
  treated as always open: the goodbye state, a game route being active,
  another window being the leader, the system having just woken from sleep.
- "The input box is focused or the user is typing" delays the page's timer by
  at least 30 s; here the simulated user never has a half-typed message while
  idle, so only the rule "no request within 20 s of a user message" is kept.
- Music modes need a player; the headless frontend always reports that
  nothing is playing. A song card waiting for a decision counts as music
  taken, as on the page; an accepted song is never played.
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
#: Nobody answering (the sandbox's own rule, see the module docstring): from
#: this many unanswered messages on, each further wait is doubled again ...
UNANSWERED_SLOWDOWN_AFTER = 5
#: ... and at this many the timer stops sending ...
UNANSWERED_STOP_COUNT = 8
#: ... as it does when the next firing would come this long or longer after
#: the first unanswered message.
UNANSWERED_STOP_SECONDS = 30 * 60.0


class ProactiveTimer:
    """Back-off state of the proactive-chat timer of one open window."""

    def __init__(
        self, base_interval_seconds: float, rng: random.Random, *, stop_when_unanswered: bool = True
    ) -> None:
        if base_interval_seconds <= 0:
            raise ValueError("base interval must be positive")
        self.base = float(base_interval_seconds)
        self._rng = rng
        #: Whether the sandbox's slow-down-and-stop rule applies (the page has none).
        self.stop_when_unanswered = stop_when_unanswered
        self.level = 0
        self._first = True
        #: The backend asked for a fixed interval (see the module docstring).
        self.fixed_mode = False
        #: Messages the backend spoke since the user last wrote, and when the first was.
        self.unanswered = 0
        self.unanswered_since: float | None = None
        #: Nobody answered for too long: nothing more is sent until the user writes.
        self.stopped = False
        if self.base >= TARGET_SECONDS:
            self.cap1 = 0
        else:
            self.cap1 = math.ceil(math.log(TARGET_SECONDS / self.base) / math.log(M1))
        self.cap2 = self.cap1 + SLOW_LEVELS

    def state(self) -> dict[str, object]:
        """Where the back-off stands, for a run's checkpoint: a resumed run goes on with the same window's timer."""
        return {
            "level": self.level, "first": self._first, "fixed_mode": self.fixed_mode, "unanswered": self.unanswered,
            "unanswered_since": self.unanswered_since, "stopped": self.stopped,
        }

    def restore(self, state: dict[str, object]) -> None:
        """Take up the back-off where :meth:`state` left it."""
        self.level = int(state.get("level") or 0)
        self._first = bool(state.get("first", True))
        self.fixed_mode = bool(state.get("fixed_mode"))
        self.unanswered = int(state.get("unanswered") or 0)
        since = state.get("unanswered_since")
        self.unanswered_since = float(since) if since is not None else None
        self.stopped = bool(state.get("stopped"))

    def reset(self) -> None:
        """The user sent a message: back to the shortest interval, nothing unanswered."""
        self.level = 0
        self._first = True
        self.unanswered = 0
        self.unanswered_since = None
        self.stopped = False

    def unanswered_multiplier(self) -> int:
        """How many times longer the next wait is because nobody answered."""
        if not self.stop_when_unanswered:
            return 1
        over = self.unanswered - UNANSWERED_SLOWDOWN_AFTER
        return 2 ** (over + 1) if over >= 0 else 1

    def stop_due(self, fire_at: float) -> bool:
        """Whether a firing at ``fire_at`` is not sent because nobody answered; stops the timer if so."""
        if (
            self.stop_when_unanswered
            and not self.stopped
            and self.unanswered_since is not None
            and fire_at - self.unanswered_since >= UNANSWERED_STOP_SECONDS
        ):
            self.stopped = True
        return self.stopped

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
        delay *= self.unanswered_multiplier()
        if self._first:
            delay += FIRST_FIRE_EXTRA_SECONDS
            self._first = False
        return delay

    def request_sent(
        self,
        *,
        status: int | None,
        reason_code: str = "",
        next_schedule_fixed_mode: object = None,
        action: str = "",
        success: object = None,
        now: float | None = None,
    ) -> bool:
        """Account for one request. Returns whether it advanced the level.

        ``next_schedule_fixed_mode``, ``action`` and ``success`` are the fields
        of those names in the answer; only a real boolean changes the mode, as
        on the page. ``now`` is when the answer came; a request the backend
        spoke on (``success`` and ``action == "chat"``) is one more unanswered
        message, and may stop the timer.
        """
        if isinstance(next_schedule_fixed_mode, bool):
            self.fixed_mode = next_schedule_fixed_mode
        if status in UNCOUNTED_STATUS or reason_code == UNCOUNTED_REASON or status is None:
            return False
        if success and action == "chat":
            self._note_unanswered(now)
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

    def _note_unanswered(self, now: float | None) -> None:
        if now is None:
            raise ValueError("a message the backend spoke needs the time it came")
        if not self.unanswered:
            self.unanswered_since = now
        self.unanswered += 1
        if self.stop_when_unanswered and self.unanswered >= UNANSWERED_STOP_COUNT:
            self.stopped = True


__all__ = [
    "FIRST_FIRE_EXTRA_SECONDS",
    "HARD_CAP_SECONDS",
    "MIN_SECONDS_AFTER_USER_INPUT",
    "ProactiveTimer",
    "TARGET_SECONDS",
    "UNANSWERED_SLOWDOWN_AFTER",
    "UNANSWERED_STOP_COUNT",
    "UNANSWERED_STOP_SECONDS",
]
