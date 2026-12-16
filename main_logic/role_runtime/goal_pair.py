"""Recognize only complete read-only questions about named work in this role."""

from __future__ import annotations

import re

from main_logic.hobby_ledger import StageBudget


_STORY = r"(?:短篇(?:小[说說])?|小?故事)"
_COVER = r"(?:歌[单單])?封面"
_EN_STORY, _EN_COVER = r"(?:the )?(?:short )?story", r"(?:the )?cover"
_JA_STORY, _JA_COVER = "短編", "表紙"

# Replace only the draft noun phrase. The existing readers still match the whole question.
_DRAFTS = tuple(
    (re.compile(rf"(?P<journal>{story})|(?P<cover>{cover})"), project)
    for story, cover, project in (
        (_STORY, _COVER, "这件作品"),
        (_EN_STORY, _EN_COVER, "this project"),
        (_JA_STORY, _JA_COVER, "この作品"),
        ("단편", "표지", "이 작품"),
        ("рассказа", "обложки", "этой работы"),
        ("del cuento", "de la portada", "de esta obra"),
        ("do conto", "da capa", "desta obra"),
    )
)


def _orders(story, connector, cover):
    """Both different projects are required, in either order."""
    return rf"(?:{story}{connector}{cover}|{cover}{connector}{story})"


_PAIR = _orders(_STORY, r"(?:和|[与與]|跟|[还還]是)", _COVER)
_ACTIONS = _orders(rf"[写寫]{_STORY}", r",?[还還]是先?", rf"[画畫]{_COVER}")
_EN = _orders(_EN_STORY, " or ", _EN_COVER)
_JA = _orders(_JA_STORY, "と", _JA_COVER)
_KO = r"(?:단편(?:과|이랑) 표지|표지(?:와|랑) 단편)"
_RU = _orders("с рассказа", " или ", "с обложки")
_ES = _orders("el cuento", " o ", "la portada")
_PT = _orders("o conto", " ou ", "a capa")
_ASK = re.compile(
    rf"(?:按已[结結]算的?工[时時],?)?{_PAIR}(?:的?(?:[两兩][个個])?(?:[阶階]段)?目[标標])?,?"
    r"(?:按已[结結]算的?工[时時],?)?(?:你[觉覺]得)?(?:(?:咱|我)[们們])?(?:先做哪[个個](?:目[标標])?|"
    r"哪[个個](?:目[标標])?(?:[该該]|[应應][该該])?(?:先做|更?[优優]先|[离離]目[标標]更近))(?:比[较較]好|好|呢)?"
    rf"|(?:你[觉覺]得)?(?:(?:咱|我)[们們])?先{_ACTIONS}(?:比[较較]好|好|呢)?"
    rf"|which (?:goal (?:comes|should come) first|should we (?:prioritize|(?:do|work on) first))[:,]? {_EN}"
    rf"|should we (?:do|work on) {_EN} first"
    rf"|{_JA}(?:の目標)?[、,]?(?:どちら|どっち)(?:を優先すべき|から始めようか)"
    rf"|{_KO}(?: 목표)? 중(?:에)? (?:어느 쪽이 먼저야|뭐부터 할까)"
    rf"|какая цель важнее[:,]? (?:рассказ или обложка|обложка или рассказ)|с чего начн[её]м[:,]? {_RU}"
    rf"|¿?qué (?:objetivo priorizamos|hacemos primero)[:,]? {_ES}"
    rf"|(?:qual meta priorizar|o que fazemos primeiro)[:,]? {_PT}"
)
# Requiring both clauses keeps a time question from opening a comparison.
_ZH_WORK = r"(?:各自?|分[别別])?[还還](?:差|要|需(?:要)?)(?:多久|多少(?:工[时時]|[时時][间間]|分[钟鐘]))"
_ZH_FIRST = r"(?:你[觉覺]得)?(?:先做哪[个個件]|哪[个個件]先做)(?:更合[适適]|比[较較]好|好|呢)?"
_ZH_BOTH = _orders(_ZH_WORK, r"[,?？] *", _ZH_FIRST)
_EN_BOTH = _orders(_EN_STORY, " and ", _EN_COVER)
_RU_BOTH = _orders("рассказом", " и ", "обложкой")
_ES_BOTH = _orders("el cuento", " y ", "la portada")
_PT_BOTH = _orders("o conto", " e ", "a capa")
_EFFORT = re.compile(
    rf"{_PAIR},? *{_ZH_BOTH}"
    rf"|how much (?:work|time) is left (?:on|for) {_EN_BOTH}[,?] (?:and )?which should we (?:do|work on) first"
    rf"|{_JA}[、,]?(?:それぞれ)?あと(?:何分|どれくらい)かかる[?？、] *(?:どっち|どちら)を先にする"
    rf"|{_KO}(?:는|은)? (?:각각 )?얼마나 더 걸려[,?？] (?:뭐|어느 쪽)부터 할까"
    rf"|сколько работы осталось над {_RU_BOTH}[,?] с чего начн[её]м"
    rf"|¿?cuánto (?:trabajo|tiempo) queda para {_ES_BOTH}[,?] ¿?qué hacemos primero"
    rf"|quanto (?:trabalho|tempo) falta para {_PT_BOTH}[,?] o que fazemos primeiro"
)


_FOLLOW = re.compile(
    rf"[刚剛]才{_PAIR}的?(?:目[标標])?(?:取[舍捨]|[优優]先[顺順]序)想好了[吗嗎]"
    rf"|{_PAIR},?(?:你)?(?:想好先做哪[个個]|先做哪[个個]想好)了[吗嗎]"
    r"|have you decided between the (?:(?:short )?story and the cover|cover and the (?:short )?story)"
    rf"|have you decided which comes first[:,]? {_EN}"
    rf"|{_JA}(?:の|[、,])?(?:どちら|どっち)を(?:優先|先に)するか決めた"
    rf"|{_KO} 중(?:에)? (?:어느 쪽을 먼저 할지|뭐부터 할지) 정했어"
    rf"|ты решила, что важнее, (?:рассказ или обложка|обложка или рассказ)|уже решила, с чего начать[:,]? {_RU}"
    rf"|¿?ya decidiste (?:entre (?:el cuento y la portada|la portada y el cuento)|qué hacer primero[:,]? {_ES})"
    rf"|já decidiu (?:entre (?:o conto e a capa|a capa e o conto)|o que fazer primeiro[:,]? {_PT})"
)


def named_read(text: str) -> tuple[str, str] | None:
    """Read one named draft's adopted goal or remaining budget, never an edit."""
    if type(text) is not str or not 0 < len(text) <= 180:
        return None
    phrase = text.strip(" ").casefold().replace("’", "'")
    for names, project in _DRAFTS:
        match = names.search(phrase)
        if not match:
            continue
        from . import stage_budget_intent, stage_goal

        question = phrase[:match.start()] + project + phrase[match.end():]
        if project == "这件作品":
            question = question.translate(stage_budget_intent._SPELLING)
        if stage_goal.action(question) == "read":
            return match.lastgroup, "stage_goal"
        if stage_budget_intent.parse(question) == ("read", None):
            return match.lastgroup, "stage_budget"
        return None
    return None


def classify(text: str) -> str | None:
    if not isinstance(text, str) or not 0 < len(text) <= 512:
        return None
    view = text.casefold().strip().rstrip("？?。.!！").replace("，", ",").replace("：", ":")
    view = re.sub(r"[ 　]+", " ", view)
    if _FOLLOW.fullmatch(view):
        return "follow"
    if _ASK.fullmatch(view) or _EFFORT.fullmatch(view):
        return "ask"
    return None


def _stage(stage) -> dict | None:
    budget = stage if isinstance(stage, StageBudget) else None
    goal = budget.goal if budget else stage
    if not goal or not goal.target:
        return None
    if not goal.pending:
        return {"reached": goal.target, "next_goal": "not_adopted"}
    if not budget:
        return None
    result = {"target": goal.target, "work_needed_s": budget.needed_s}
    if budget.remaining_s is not None:
        result["budget_remaining_s"] = budget.remaining_s
        result["shortfall_s"] = max(0, budget.needed_s - budget.remaining_s)
    return result


def describe(work, *, kind: str | None = None) -> dict:
    """One transaction's settled figures. Never project a receipt as another target."""
    drafts = {work.kind: work.budget or work.goal} if not work.complete else {}
    if work.other_stage:
        other, stage = work.other_stage
        drafts[other] = stage
    settled = {name: facts for name, stage in drafts.items() if (facts := _stage(stage))}
    basis = "credited work at last settlement"
    if kind:
        return {"basis": basis, kind: settled.get(kind, {"status": "no_verified_target"})}
    if set(settled) != {"journal", "cover"}:
        return {"stage_comparison": "need_two_adopted_drafts", **settled, "basis": basis}
    facts = {"stage_comparison": "ready", "basis": basis, **settled}
    needed = {name: item["work_needed_s"] for name, item in settled.items() if "work_needed_s" in item}
    if needed:
        closest = min(needed, key=needed.get)
        facts["least_work_to_next_target"] = "tie" if len(set(needed.values())) < len(needed) else closest
    return facts
