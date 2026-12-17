"""One explicit match estimate and a time constraint. Never save an appointment here."""

from __future__ import annotations

import re
from dataclasses import dataclass
from datetime import datetime, time, timedelta, timezone
# A relative departure or a personal clock constraint must precede the
# same complete question. No partial match on a quote, action or calendar.
_PATTERNS = (
    (r"我?(?:还有|再过)@分钟(?:后)?(?:就)?(?:得|要)(?:走|出门|赴约|开会)了?",
     r"我(?:今天)? *# *(?:得|要)(?:等队友|走|出门|赴约|开会)",
     r"[,，。 ]+(?:再)?(?:打|开)?一局(?:大概|大约|约)?(?:要|得)?@分钟[,，。 ]+(?:还)?(?:来得及吗|够时间吗)"),
    (r"我?(?:還有|再過)@分鐘(?:後)?(?:就)?(?:得|要)(?:走|出門|赴約|開會)了?",
     r"我(?:今天)? *# *(?:得|要)(?:等隊友|走|出門|赴約|開會)",
     r"[,，。 ]+(?:再)?(?:打|開)?一局(?:大概|大約|約)?(?:要|得)?@分鐘[,，。 ]+(?:還)?(?:來得及嗎|夠時間嗎)"),
    (r"i (?:have to )?leave in @ minutes?",
     r"i (?:have to )?(?:meet my team(?:mates)?|leave) at #",
     r"[., ]+(?:do i have time for|can i fit in) a @[- ]minute (?:game|match|round)"),
    (r"あと@分で(?:出かける|出る)(?:けど|んだけど)?",
     r"#に(?:仲間と待ち合わせだけど|出かけるけど)",
     r"[、。 ]+@分の(?:試合|ゲーム)(?:は|に)?間に合う"),
    (r"@분 뒤에 나가야 하는데",
     r"#에 (?:팀원을 만나야|나가야) 하는데",
     r"[, ]+@분짜리 (?:경기|게임) 할 시간 있어"),
    (r"мне (?:надо )?уходить через @ минут[уы]?",
     r"мне (?:к команде|надо уходить) в #",
     r"[., ]+успею сыграть (?:партию|матч) на @ минут[уы]?"),
    (r"(?:tengo que salir|salgo) en @ minutos?",
     r"(?:he quedado con mi equipo|salgo) a las #",
     r"[., ]+¿?me da tiempo (?:a|para) (?:jugar )?una partida de @ minutos?"),
    (r"(?:tenho que sair|saio) em @ minutos?",
     r"(?:tenho (?:de|que) encontrar (?:a equipe|a equipa)|saio) às #",
     r"[., ]+dá tempo (?:de|para) (?:jogar )?uma partida de @ minutos?"),
)
_DATED = re.compile(r"/neko compare (\S+) ([0-9]{1,4})")
_ZONED_MINUTE = re.compile(
    r"[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-5][0-9]"
    r"(?:Z|[+-](?:0[0-9]|1[0-3]):[0-5][0-9]|[+-]14:00)"
)
_MINUTES = r" *([1-9][0-9]{0,3}) *"
_CLOCK = r"((?:[01][0-9]|2[0-3])[:：][0-5][0-9])"
_RULES = tuple(
    (re.compile(prefix.replace("@", _MINUTES).replace("#", _CLOCK)), re.compile(question.replace("@", _MINUTES)))
    for relative, clock, question in _PATTERNS
    for prefix in (relative, clock)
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
    """Only a complete question mentioning both times. Never create a reminder."""
    if type(text) is not str or len(text) > 512 or not re.search("[0-9钟鐘]", text):
        return None
    if match := _DATED.fullmatch(text):
        try:
            return Estimate(_zoned_minute(match[1]), int(match[2]))
        except ValueError:
            return None
    raw = text.strip(" ").casefold()
    body = raw.rstrip("?？")
    for prefix, question in _RULES:
        match = prefix.match(body)
        if not match:
            continue
        tail = body[match.end():]
        if len(text) <= 144 and (duration := question.fullmatch(tail)):
            minutes = int(duration[1])
            if minutes > 1440:
                return None
        else:
            continue
        if match[1].isdigit():
            return Estimate(timedelta(minutes=int(match[1])), minutes)
        if raw.endswith(("?", "？")):
            return Estimate(time.fromisoformat(match[1].replace("：", ":")), minutes)
    return None
