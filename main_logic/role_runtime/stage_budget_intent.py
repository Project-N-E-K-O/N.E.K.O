"""Recognize an explicit project-stage work allowance, without acting on it."""

from __future__ import annotations

import re

# Normalize only spelling variants found in these commands. In particular,
# never strip quotation marks, newlines, conditionals or text before a verb.
_SPELLING = str.maketrans(
    "這階給時預標設為僅銷還鐘兩個達麼捨與該餘０１２３４５６７８９",
    "这阶给时预标设为仅销还钟两个达么舍与该余0123456789",
)
_STAGE = r"这件作品的(?:阶段目标|下一阶段)"
_BUDGET = r"这件作品的(?:下一阶段|阶段目标|阶段)(?:有效)?工时预算"
_CN_SET = (
    re.compile(rf"(?:请)?(?:给|为){_STAGE}分配 ?(.{{1,16}}?) ?(?:有效)?工时"),
    re.compile(rf"(?:请)?把{_BUDGET}(?:设为|设成|重设为|重新设为|重置为|改为|改成) ?(.{{1,16}})"),
    re.compile(rf"{_STAGE}(?:只|仅)?给你 ?(.{{1,16}}?) ?(?:有效)?工时"),
)
_CN_ACTIONS = (
    ("clear", re.compile(rf"(?:请)?(?:撤销|撤回|取消|清除){_BUDGET}")),
    ("read", re.compile(rf"{_BUDGET}还剩(?:多久|多少|多少分钟|多少工时)")),
    ("compare", re.compile(r"这件作品的阶段目标(?:和|与)(?:工时预算|剩余工时)该?(?:怎么|如何)(?:取舍|安排)")),
    ("compare", re.compile(r"这件作品剩下的工时(?:怎么|如何)安排才能达到阶段目标")),
)

# One complete set/reset pattern per language, followed by literal commands
# for clear, read and compare. The unit is part of each language's grammar.
_OTHER = (
    (r"(?:set|reset) the work time budget for this project's next stage to # (minutes?|hours?)",
     "clear the work time budget for this project's next stage",
     "how much work time is left for this project's next stage",
     "how should we balance this project's stage goal and work time budget"),
    (r"この作品の次の段階の作業時間を#(分|時間)に(?:再)?設定して",
     "この作品の次の段階の作業時間の上限を取り消して",
     "この作品の次の段階の作業時間はあとどれくらい",
     "この作品の段階目標と作業時間の兼ね合いをどう考えればいい"),
    (r"이 작품의 다음 단계 작업 시간을 #(분|시간)으로 (?:다시 )?설정해 줘",
     "이 작품의 다음 단계 작업 시간 제한을 취소해 줘",
     "이 작품의 다음 단계 작업 시간이 얼마나 남았어",
     "이 작품의 단계 목표와 작업 시간을 어떻게 조율할까"),
    (r"(?:выдели|заново выдели) на следующий этап этой работы # (минуту|минуты|минут|час|часа|часов) рабочего времени",
     "отмени лимит рабочего времени на следующий этап этой работы",
     "сколько рабочего времени осталось на следующий этап этой работы",
     "как согласовать цель этапа этой работы с бюджетом рабочего времени"),
    (r"(?:asigna|reasigna) # (minutos?|horas?) de trabajo a la siguiente etapa de esta obra",
     "cancela el presupuesto de tiempo de trabajo para la siguiente etapa de esta obra",
     "cuánto tiempo de trabajo queda para la siguiente etapa de esta obra",
     "cómo equilibramos la meta de esta etapa y el tiempo de trabajo disponible para esta obra"),
    (r"(?:reserve|realoque) # (minutos?|horas?) de trabalho para a próxima etapa desta obra",
     "cancele o limite de tempo de trabalho da próxima etapa desta obra",
     "quanto tempo de trabalho resta para a próxima etapa desta obra",
     "como conciliar a meta desta etapa com o tempo de trabalho disponível para esta obra"),
)
_SET = tuple(re.compile(pattern.replace("#", "([1-9][0-9]{0,3})")) for pattern, *_ in _OTHER)
_ACTIONS = {
    line: action
    for _, *lines in _OTHER
    for action, line in zip(("clear", "read", "compare"), lines, strict=True)
}
_HOURS = {"hour", "hours", "時間", "시간", "час", "часа", "часов", "hora", "horas"}

_DIGITS = ("", *"一二三四五六七八九")
_SPOKEN = {digit: value for value, digit in enumerate(_DIGITS) if value}
_SPOKEN["两"] = 2
for _tens in range(1, 10):
    _prefix = ("" if _tens == 1 else _DIGITS[_tens]) + "十"
    _SPOKEN.update({_prefix + digit: 10 * _tens + value for value, digit in enumerate(_DIGITS)})
_NUMBER = r"([1-9][0-9]{0,3}|[一二三四五六七八九十两]{1,3})"


def _value(token: str) -> int:
    return int(token) if token.isascii() else _SPOKEN.get(token, 0)


_SPOKEN_MINUTES = re.compile(r"(?<![0-9一二三四五六七八九十两兩])[一二三四五六七八九十两兩]+(?= *分[钟鐘])")


def normalize_spoken_minutes(text: str) -> str:
    """Only whole, unambiguous minute counts in the existing number vocabulary."""
    def number(match):
        token = match[0]
        return str(_SPOKEN.get(token.replace("兩", "两"), token))

    return _SPOKEN_MINUTES.sub(number, text)


def _duration(text: str) -> int:
    if text in ("半小时", "半个小时"):
        return 30
    if match := re.fullmatch(_NUMBER + r" ?分钟", text):
        return _value(match[1])
    if match := re.fullmatch(_NUMBER + r" ?个半小时", text):
        hours = _value(match[1])
        return hours * 60 + 30 if hours else 0
    match = re.fullmatch(_NUMBER + rf" ?个?小时(?: ?{_NUMBER} ?分钟)?", text)
    if not match or not (hours := _value(match[1])):
        return 0
    if not match[2]:
        return hours * 60
    minutes = _value(match[2])
    return hours * 60 + minutes if 0 < minutes < 60 else 0


def parse(text: str) -> tuple[str, int | None] | None:
    """Return a proposed action only. Ownership and the confirmed goal belong to the host."""
    if type(text) is not str or not 1 <= len(text) <= 180:
        return None
    phrase = text.strip(" ").lower()
    if "這件作品" in phrase or "这件作品" in phrase:
        phrase = phrase.translate(_SPELLING)
    question = phrase.endswith(("?", "？"))
    if phrase.endswith(("?", "？", "。", ".", "!", "！")):
        phrase = phrase[:-1]
    if phrase.startswith(("¿cuánto ", "¿cómo ")) and question:
        phrase = phrase[1:]
    action = _ACTIONS.get(phrase)
    if not action:
        action = next((name for name, pattern in _CN_ACTIONS if pattern.fullmatch(phrase)), None)
    if action:
        return None if question and action == "clear" else (action, None)
    if question:
        return None
    for pattern in _CN_SET:
        if match := pattern.fullmatch(phrase):
            minutes = _duration(match[1])
            return ("set", minutes) if 1 <= minutes <= 1440 else None
    for pattern in _SET:
        if match := pattern.fullmatch(phrase):
            minutes = int(match[1]) * (60 if match[2] in _HOURS else 1)
            return ("set", minutes) if 1 <= minutes <= 1440 else None
    return None
