"""Short-lived choices from an explicit command or a structured decision."""

from dataclasses import dataclass

from main_logic.companion_feedback import PACE_WINDOW_SECONDS, valid_decision


@dataclass(frozen=True, slots=True)
class _Choice:
    value: str
    source: str
    start: float
    end: float

    def current(self, now: float) -> bool:
        return self.start <= now < self.end


class Feedback:
    """Keep independent expiry and user precedence for each axis."""

    def __init__(self):
        self.level: _Choice | None = None
        self.length: _Choice | None = None

    @property
    def contextual_pace(self) -> bool:
        return self.level is not None and self.level.source == "context"

    def clear_level(self):
        self.level = None

    def clear_length(self):
        self.length = None

    def current(self, now):
        return (
            self.level.value if self.level and self.level.current(now) else None,
            self.length.value if self.length and self.length.current(now) else None,
        )

    def apply(
        self, decision: dict, start: float, now: float, *,
        manual_level=False, manual_length=False,
    ) -> bool:
        if not valid_decision(decision):
            return False
        source = decision["source"]
        end = start + decision.get("duration_s", PACE_WINDOW_SECONDS)
        if not start <= now < end:
            return False

        def update(current, value, manual):
            if not value:
                return current
            if current and current.current(now):
                if source == "context" and (current.source == "request" or current.value == "quiet"):
                    return current
                # Declining an increase cannot end an existing quiet period.
                if current.value == "quiet" and value == "steady":
                    return current
            if value == "resume":
                return None
            if manual and not (source == "request" and value == "quiet"):
                # An explicit invitation may lift a temporary stop, but the
                # manual setting still determines the effective pace.
                if source == "request" and value == "active":
                    return None
                return current
            return _Choice(value, source, start, end)

        level = update(self.level, decision.get("initiative"), manual_level)
        length = update(self.length, decision.get("length"), manual_length)
        if (level, length) == (self.level, self.length):
            return False
        self.level, self.length = level, length
        return True
