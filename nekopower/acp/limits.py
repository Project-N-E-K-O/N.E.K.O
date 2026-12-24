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
when a commission begins.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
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

    @classmethod
    def from_settings(cls, chosen: object = None) -> "WorkMeter":
        """A meter for a commission that begins now, with what the settings allow; 0 sets no limit.

        ``chosen`` is what the user set instead (``seconds``, ``messages``;
        either may be missing), as the host says it when the commission begins.
        """
        from config.nekopower_settings import ACP_WORK_LIMIT_MESSAGES, ACP_WORK_LIMIT_SECONDS

        def allowed(name: str, usual: float) -> float:
            given = chosen.get(name) if isinstance(chosen, Mapping) else None
            return given if isinstance(given, (int, float)) and not isinstance(given, bool) and given > 0 else usual

        seconds = max(0.0, float(allowed("seconds", ACP_WORK_LIMIT_SECONDS or 0)))
        messages = max(0, int(allowed("messages", ACP_WORK_LIMIT_MESSAGES or 0)))
        return cls(seconds_allowed=seconds, messages_allowed=messages, seconds_step=seconds, messages_step=messages)

    def to_json(self, now: float) -> dict[str, float]:
        """What is kept of it in a session's note, for the commission to go on with in another process."""
        return {
            "seconds": round(self.worked(now), 3),
            "messages": self.messages,
            "seconds_allowed": self.seconds_allowed,
            "messages_allowed": self.messages_allowed,
            "seconds_step": self.seconds_step,
            "messages_step": self.messages_step,
        }

    @classmethod
    def from_json(cls, kept: object) -> "WorkMeter":
        """A meter as a note kept it; one as the settings allow where nothing readable was kept."""
        fresh = cls.from_settings()
        if not isinstance(kept, dict):
            return fresh
        try:
            return cls(
                seconds_allowed=float(kept["seconds_allowed"]),
                messages_allowed=int(kept["messages_allowed"]),
                seconds_step=float(kept["seconds_step"]),
                messages_step=int(kept["messages_step"]),
                seconds=max(0.0, float(kept["seconds"])),
                messages=max(0, int(kept["messages"])),
            )
        except (KeyError, TypeError, ValueError):
            return fresh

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
        """Allow ``more`` (by default as much again as at first) from what was used when the user said so."""
        more = self.step(measure) if more is None else more
        if measure == "time":
            self.seconds_allowed = self.worked(now) + more
        else:
            self.messages_allowed = self.messages + int(more)
