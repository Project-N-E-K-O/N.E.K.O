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

"""How much work one commission takes in an agent that does not say what each of its model requests used.

Design document ``02``, section 8, as the owner settled it (overview 8.1,
item 12). The token limit of a commission cannot be kept there: the agent
makes its requests on its own account and tells at most how full its
context is. Two things are measured instead, both from what the driver
sees:

* how long the commission was at work: a turn was under way and nobody was
  being asked anything. A turn waiting for the user to answer a question of
  permission is not at work; neither is a session between two turns.
* how many messages the host sent it: one for each ``session/prompt``.

When either reaches what is allowed, the user is asked whether it is to go
on, as when a commission has used its tokens; allowed, it gets as much
again from there. The numbers are settings (``ACP_WORK_LIMIT_SECONDS``,
``ACP_WORK_LIMIT_MESSAGES``) and what the user set in their place, read
when a session begins to work on a commission.

Both are of the commission, whatever session it is worked on in and however
often it is taken up again: what it took is told to the host after each turn
(``told``), which keeps it with the commission, and hands it back when the
commission is gone on with (``from_settings``).
"""

from __future__ import annotations

import math
from collections.abc import Mapping
from dataclasses import dataclass, field
from typing import Literal

Measure = Literal["time", "messages"]


@dataclass(slots=True)
class WorkMeter:
    """What one commission of a session took so far, and what it may take before the user is asked."""

    seconds_allowed: float
    messages_allowed: int
    # How much more is allowed each time the user says it may go on: what the settings allowed at first.
    seconds_step: float = 0.0
    messages_step: int = 0
    seconds: float = 0.0
    messages: int = 0
    # When the stretch at work under way began (a monotonic time); None while not at work.
    since: float | None = None
    # Up to where the user let it go on when asked, by what is measured; what it was given to hand over in is not that.
    let: dict[Measure, float] = field(default_factory=dict)

    @classmethod
    def from_settings(cls, chosen: object = None, took: object = None) -> "WorkMeter":
        """A meter for a commission that is worked on from now on, with what the settings allow; 0 sets no limit.

        ``chosen`` is what the user set instead (``seconds``, ``messages``;
        either may be missing). ``took`` is what the commission took before,
        as ``told`` said it last: it goes on from there, and up to where the
        user let it (or to what is set now, where that is more). The host
        says both when a session begins to work on a commission.
        """
        from config.nekopower_settings import ACP_WORK_LIMIT_MESSAGES, ACP_WORK_LIMIT_SECONDS

        def given(told: object, name: str) -> float:
            value = told.get(name) if isinstance(told, Mapping) else None
            number = isinstance(value, (int, float)) and not isinstance(value, bool)
            return float(value) if number and math.isfinite(value) and value > 0 else 0.0

        seconds = given(chosen, "seconds") or max(0.0, float(ACP_WORK_LIMIT_SECONDS or 0))
        messages = int(given(chosen, "messages") or max(0, int(ACP_WORK_LIMIT_MESSAGES or 0)))
        meter = cls(
            seconds_allowed=seconds, messages_allowed=messages, seconds_step=seconds, messages_step=messages,
            seconds=given(took, "seconds"), messages=int(given(took, "messages")),
        )
        # Kept, and told on, also while that is not limited: it holds once it is again.
        if upto := given(took, "seconds_allowed"):
            meter.let["time"] = upto
            meter.seconds_allowed = max(seconds, upto) if meter.limits_time else 0.0
        if upto := given(took, "messages_allowed"):
            meter.let["messages"] = upto
            meter.messages_allowed = max(messages, int(upto)) if meter.limits_messages else 0
        return meter

    def told(self, now: float) -> dict[str, float]:
        """What the commission took so far, all of it, and up to where the user let it go on, where they were asked."""
        return {
            "seconds": round(self.worked(now), 3),
            "messages": self.messages,
            **({"seconds_allowed": self.let["time"]} if "time" in self.let else {}),
            **({"messages_allowed": int(self.let["messages"])} if "messages" in self.let else {}),
        }

    @property
    def limits_time(self) -> bool:
        return self.seconds_allowed > 0

    @property
    def limits_messages(self) -> bool:
        return self.messages_allowed > 0

    def work(self, now: float) -> None:
        """At work from now on (a turn is under way, and nobody is being asked)."""
        if self.since is None:
            self.since = now

    def rest(self, now: float) -> None:
        """Not at work from now on: what was worked until now is counted."""
        if self.since is not None:
            self.seconds += max(0.0, now - self.since)
            self.since = None

    def worked(self, now: float) -> float:
        """Seconds at work so far, the stretch under way included."""
        return self.seconds + (max(0.0, now - self.since) if self.since is not None else 0.0)

    def left(self, now: float) -> float | None:
        """Seconds of work left before the user is asked; None where time is not limited."""
        if not self.limits_time:
            return None
        return self.seconds_allowed - self.worked(now)

    def over(self, now: float, *, sending: bool) -> Measure | None:
        """Which limit is reached: of time, or of messages with one more to be sent (``sending``); None for neither."""
        if self.limits_time and self.worked(now) >= self.seconds_allowed:
            return "time"
        if sending and self.limits_messages and self.messages + 1 > self.messages_allowed:
            return "messages"
        return None

    def used(self, measure: Measure, now: float) -> float:
        return self.worked(now) if measure == "time" else float(self.messages)

    def allowed(self, measure: Measure) -> float:
        return self.seconds_allowed if measure == "time" else float(self.messages_allowed)

    def step(self, measure: Measure) -> float:
        """How much more one allowance of the user gives."""
        return self.seconds_step if measure == "time" else float(self.messages_step)

    def allow_more(self, measure: Measure, now: float, more: float | None = None) -> None:
        """Allow ``more`` than was used by now; without it, as much again as at first, which is the user's word."""
        upto = self.used(measure, now) + (self.step(measure) if more is None else more)
        if measure == "time":
            self.seconds_allowed = upto
        else:
            self.messages_allowed = int(upto)
        if more is None:
            self.let[measure] = upto
