"""Short-lived adjustments. Only explicit stop/resume has a local fast path."""

from dataclasses import dataclass

from main_logic.companion_feedback import PACE_WINDOW_SECONDS, valid_decision


# Complete instructions only. No settings inference from partial quotes,
# reported speech, questions or complaints when the background reader is off.
_DIRECT = {
    "先别打扰我": "quiet", "先别主动找我": "quiet", "先别出声": "quiet",
    "先別打擾我": "quiet", "先別主動找我": "quiet", "先別出聲": "quiet",
    "可以主动找我了": "resume", "恢复主动聊天": "resume",
    "可以主動找我了": "resume", "恢復主動聊天": "resume",
    "please don't interrupt me for now": "quiet", "please stay quiet for now": "quiet",
    "you can talk to me again": "resume", "you can start chatting again": "resume",
    "今は話しかけないで": "quiet", "今は静かにして": "quiet",
    "もう話しかけていいよ": "resume", "また話しかけていいよ": "resume",
    "지금은 말 걸지 마": "quiet", "지금은 조용히 해 줘": "quiet",
    "이제 말 걸어도 돼": "resume", "다시 먼저 말 걸어도 돼": "resume",
    "пока не отвлекай меня": "quiet", "пока помолчи": "quiet",
    "можешь снова заговаривать со мной": "resume", "можешь снова начинать разговор": "resume",
    "por enquanto não me interrompa": "quiet", "fique em silêncio por enquanto": "quiet",
    "já pode puxar conversa de novo": "resume", "pode voltar a puxar conversa": "resume",
    "por ahora no me interrumpas": "quiet", "guarda silencio por ahora": "quiet",
    "ya puedes volver a hablarme": "resume", "puedes volver a iniciar la conversación": "resume",
}


def direct_request(text: str) -> str | None:
    if type(text) is not str or not 0 < len(text) <= 48:
        return None
    line = text.strip()
    return _DIRECT.get(line.rstrip("。.!！").casefold())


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

    def apply(self, decision: dict, start: float, now: float, *, manual_level=False, manual_length=False) -> bool:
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
                # A ceiling cannot raise quiet or renew its expiry. A second
                # request can extend a local stop, never silently shorten it.
                if current.value == "quiet" and (value == "steady" or (
                    value == "quiet" and end <= current.end and current.source == "request"
                )):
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
