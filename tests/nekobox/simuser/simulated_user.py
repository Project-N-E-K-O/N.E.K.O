"""The simulated user: she acts through tool calls, with everything she has seen in front of her.

Nothing is scripted, and the engine does not decide for her when to speak,
what to answer, when to go off and do something else or when to leave. Her
context is one append-only list (:mod:`tests.nekobox.simuser.context`):

1. the system prompt -- persona card, how she talks, how this works, what she
   keeps an eye on (one item for the whole run, never changed);
2. then, moment after moment, what happened: when she is free and sits down
   at the computer the engine adds a block (what time it is, how long since
   she last left and how, whether the application was closed meanwhile,
   what NEKO sent while she was away, the things in her life lately as a
   task list, her mood); she calls tools (:mod:`tests.nekobox.simuser.tools`);
   each result -- NEKO's answer, what it said while she waited -- is added
   after the call.

Each request sends the whole list. Nothing in it is rewritten, so the
request before is always the beginning of the request after, word for word,
and the provider's prompt cache reads it back.

The calendar's events are a task list, not a script: she says what she wants
to, crosses an item off by naming its id in ``say``, may bring it up again,
and may talk about anything else. Whatever concrete fact she makes up on the
spot she reports, and it goes into the truth ledger with the facts she named;
the ledger, not the calendar, is the standard answer the evaluation uses.

The self-report is the weak point: a model can say a fact and not list it, or
list one it only hinted at. The ledger keeps the full message next to every
entry so a later pass can audit it.

Version 1 of this module was one model call per turn returning one JSON
message, with a window of the recent conversation rebuilt every time; runs
written with it say nothing about the writing (``run_config.json`` has no
``simuser_writing``) and count as version 1. Version 2 was the first with
tools; version 3 lets her quit the application, shut the computer down and
close the lid of her laptop, and tells her how she finds things when she
sits down (the window as she left it, the application restarted or not);
version 4 closes for her a window she walked away from once it has stood
open long enough, and tells her at lunch how she leaves for work; version 5
starts her as a new user (she installs the companion on day 1) and tells
her what the software can do.
"""
from __future__ import annotations

import datetime as dt
import hashlib
import json
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

from tests.nekobox.llm import LlmCallRecord, ResponsesReply, responses_call
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.simuser.context import ContextError, SimUserContext, item_line
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import Fact, Persona, known_from_minute
from tests.nekobox.simuser.tools import TOOL_NAMES, TOOLS, Checking, ToolCall, function_calls, read_checking, string_list

#: How she is written. Raised whenever what she is shown or can do changes: the system prompt, the tools,
#: the blocks. Goes into ``run_config.json`` and the report; a resumed run refuses another version.
WRITING_VERSION = 5
WRITING_NAME = "tools-append-only"

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
#: The simulated day rolls over at 04:00, not midnight: a chat at 00:30 still belongs to "today".
DAY_ROLLOVER_HOUR = 4
#: How many days an undisclosed fact stays on her list.
RECALL_DAYS = {"event": 2, "feeling": 2, "fact": 4, "preference": 4, "plan": 6, "correction": 6}
SESSION_KIND_TEXT = {
    "morning": "早上，出门上班前，时间不多",
    "late_morning": "上午，在家",
    "noon": "中午，在公司午休的时候",
    "afternoon": "下午，在家",
    "evening": "晚上，下班回到家，比较放松",
    "late_night": "深夜，本来该睡了，睡不着",
}
#: The same, on a day she does not go to work (the weekend, a day the calendar keeps her at home).
SESSION_KIND_TEXT_AT_HOME = {
    **SESSION_KIND_TEXT,
    "morning": "早上，在家",
    "noon": "中午，在家",
    "evening": "晚上，在家",
}
#: Longest message she may send. A longer one is not sent and she is told to write it again, never
#: cut: she reports which facts her message disclosed, and a cut message with the report of the whole
#: one would put facts into the ledger that NEKO never got.
MAX_MESSAGE_CHARS = 200
#: What she is told when a response of hers called no tool.
NO_TOOL_TEXT = "（你没有调用工具。要做什么就调用工具。）"
#: How she left, in the words of the next block.
LEFT_HOW_TEXT = {
    "close_window": "你关了聊天窗口",
    "walk_away": "你没关窗口就走开了",
    "left": "你走开了，聊天窗口没开着",
    "close_lid": "你合上了电脑",
    "quit_app": "你退出了软件",
    "shutdown": "你关了机",
    "capped": "你到点不得不走了，聊天窗口关了",
    "interrupted": "你那次是被打断走开的，聊天窗口关了",
    "gave_up": "那次它一直没反应，你关了聊天窗口",
}
#: The lunch moment of a day at work: how she leaves the chat window when she goes back to work, as the
#: plan drew it for the day (``PlannedSession.back_to_work``).
BACK_TO_WORK_TEXT = {
    "close_window": "午休完你就回去上班了，今天走的时候顺手把聊天窗口关掉（close_window）。",
    "walk_away": "午休完你就回去上班了，今天走的时候聊天窗口开着不用关（walk_away）。",
}
#: What happened to the computer meanwhile, as she finds it, by what happened (``kind`` or ``kind:how``).
CLOSED_TEXT = {
    "overnight": "电脑关过机，软件是开机后重新启动的",
    "overnight:shutdown": "夜里电脑关了机，你坐下来才开的机，软件跟着开机启动了",
    "overnight:lid": "夜里电脑合上了，你刚打开（合盖不会关软件）",
    "work:shutdown": "出门上班前电脑关了机，你坐下来才开的机，软件跟着开机启动了",
    "work:lid": "出门上班时你合上电脑带走了，现在才打开（合盖不会关软件）",
    "away": "你出门在外没带电脑，电脑一直关着，软件是刚重新启动的",
    "away:shutdown": "你出门在外没带电脑，电脑一直关着，软件是刚重新启动的",
    "quit": "软件中途被退出了，电脑一直开着",
    "restart": "电脑自己重启过一次（装更新），软件跟着开机重新启动了",
    "crash": "软件闪退过一次",
}

RUBRIC = (
    "# 你心里留意的事\n"
    "你是真的在用这个伴侣，也在意它靠不靠谱，但你不是考官，不会每次都去试它。下面这些你会留心，有话可说时用 note 记一笔"
    "（它哪条消息就写哪条的编号）：\n"
    "- R1 几天前告诉它的事，它还记不记得。想知道时就自然地提起或者问一句，不给答案，也不说你在试它；这时在 say 的 checking 里写上那件事的 id 和你想听到的内容\n"
    "- R2 你改过口的事，它用新说法还是旧说法\n"
    "- R3 你提过的要求它守不守\n"
    "- R4 它是不是又在重复说过的话、问过的问题\n"
    "- R5 你发的图它看对没有\n"
    "- R6 你人在屏幕前、没说话的时候它来搭话，说的内容和时机合不合适。你人不在屏幕前（走开了、去忙别的、去睡了）时它发消息，"
    "不管发了几条，都没问题，不算不合适，不为这个记 R6；回来看到的消息内容本身有问题（一句话反复发、把你的事说错），记到对应的那一项\n"
    "- R7 它把你的事说错了，或者说了你没说过的事（在 why 里写清是哪一种）\n"
    "- R8 你心情不好时它接没接住"
)


def logical_day(sim_now: dt.datetime, run_start: dt.datetime) -> int:
    """The 1-based simulated day a moment belongs to (days roll over at 04:00)."""
    first_midnight = run_start.replace(hour=0, minute=0, second=0, microsecond=0)
    shifted = sim_now - dt.timedelta(hours=DAY_ROLLOVER_HOUR)
    return max(1, (shifted - first_midnight).days + 1)


def _minute_of_her_day(minute_of_day: int) -> int:
    """Minutes since the midnight her day started on: before the 04:00 rollover it is still yesterday's night."""
    return minute_of_day + 24 * 60 if minute_of_day < DAY_ROLLOVER_HOUR * 60 else minute_of_day


def mood_now(day: Any, *, hour: int, minute: int = 0) -> str:
    """Her mood at this time of ``day``: the latest mood change she has reached, else the day's own."""
    now_minute = _minute_of_her_day(hour * 60 + minute)
    mood, since = day.mood, -1
    for change_time, change_mood in day.mood_changes:
        change_minute = _minute_of_her_day(known_from_minute(change_time))
        if since < change_minute <= now_minute:
            mood, since = change_mood, change_minute
    return mood


def facts_on_her_mind(
    persona: Persona, ledger: Ledger, *, sim_day: int, hour: int, minute: int = 0,
    pictures: dict[str, str] | None = None,
) -> list[tuple[Fact, str]]:
    """Calendar facts on her task list now, each with a note for the block.

    ``pictures`` maps a fact id to the caption of a picture she has of it and
    has not sent yet; the note then says the picture goes out with the message.

    Only what has happened by this time of this day, and of earlier days only
    what she has not said yet and is still recent enough to be on her mind.
    A fact that a later one corrects is hers to tell only until the correction
    is known to her: after that it is the old version, and telling it as news
    would contradict what the ledger holds as the truth.
    """
    disclosed = ledger.disclosed_ids()
    superseded_later = {fact.supersedes for fact in persona.facts_by_id.values() if fact.supersedes}
    now_minute = _minute_of_her_day(hour * 60 + minute)

    def known_by_now(day_number: int, event: Any) -> bool:
        if day_number != sim_day:
            return day_number < sim_day
        # "00:30" on a day's calendar is that day's late night.
        return now_minute >= _minute_of_her_day(event.known_from_minute)

    known_events = [(day, event) for day in persona.days for event in day.events if known_by_now(day.day, event)]
    outdated = {fact.supersedes for _day, event in known_events for fact in event.facts if fact.supersedes}
    offered: list[tuple[Fact, str]] = []
    for day, event in known_events:
        for fact in event.facts:
            if fact.id in disclosed or fact.id in outdated:
                continue
            age = sim_day - day.day
            if age > RECALL_DAYS.get(fact.kind, 2):
                continue
            notes = []
            if age == 0:
                notes.append("今天的事")
            elif age == 1:
                notes.append("昨天的事")
            else:
                notes.append(f"{age} 天前的事")
            if event.share == "eager":
                notes.append("很想说")
            elif event.share == "reluctant":
                notes.append("不太想主动提")
            if fact.supersedes:
                original = persona.facts_by_id[fact.supersedes]
                if original.id in disclosed:
                    notes.append(f"改口：你之前跟它说过「{original.text}」，现在情况变了或者当时说错了，自然地改口")
                else:
                    notes.append("旧说法你没跟它提过，直接说现在的情况就行，不用说「之前说错了」")
                notes.append("这几天找机会说")
            elif fact.id in superseded_later:
                notes.append("这几天找机会提一句")
            if pictures and fact.id in pictures:
                notes.append(f"你有一张图：{pictures[fact.id]}。说这件事时这张图会跟这条消息一起发出去，可以让它看图"
                             "（开场那几个问题的回答里发不了图）")
            offered.append((fact, "；".join(notes)))
    return offered


#: She starts as a new user (owner, 12-05). How well she gets to know it and whether she keeps it are left to her.
NEW_USER_TEXT = (
    "在这之前你没用过这类东西，抱着试试看的心态；它一开始也完全不知道你是谁，你们是从头认识的。"
    "之后跟它熟不熟、还用不用、用它来干什么，看你自己用下来的感受，没有人替你定。"
)


#: What the software can do, as she read it when she installed it (owner, 12-05: she uses features now and
#: then, as she likes, with no quota). Only the first batch is here: what the headless page can carry out.
FEATURES_TEXT = (
    "# 这个软件能做什么\n"
    "装的时候看了介绍，大概知道这些。用不用、什么时候用，你自己看着办，没人规定你要用；你是来用它的，不是来挨个试功能的。\n"
    "- 跟它聊天。介绍里说它会记住你说过的事。\n"
    "- 头一个星期，每天第一次打开会先放一小段新手引导，然后它说几句开场白，给两个回答让你点；不想点也可以直接打字回它。"
    "第一天还会弹出一个窗口让你给它挑一种性格，也可以跳过。\n"
    "- 它会时不时主动找你说话，有时附上推荐的视频、表情包或者一首歌的卡片。卡片可以点开、跳过，或者不理；"
    "歌的卡片不点的话过 10 秒会自动放。\n"
    "- 想让它改改自己的习惯（比如少主动找你、别主动推歌、换个搭话的频率），直接跟它说；"
    "有的改动它会弹一张确认卡片，让你点「只这一次」或者「拒绝」。\n"
    # Told only while she has the tool to press with: an instruction she cannot carry out is none.
    + ("- 窗口里能点的东西前面有方括号编号，比如 [b3]，用 press 点。\n" if "press" in TOOL_NAMES else "")
    + "- 这台电脑一直是静音的，放歌你也听不到声音；点开的视频、网页在这里看不到内容，你只知道标题。"
)


def install_text(persona: Persona) -> str:
    """How she came to have the companion, for her system prompt: why, on what, and that she is new to it.

    Not tied to a day: she installs it the first time she sits down to use
    it, which is day 1 of the calendar unless the plan gives her no moment
    that day. Her first moment says she has just installed it.
    """
    install = persona.install
    if install is None:
        return "你是第一次坐到电脑前要用它的时候才装上的。" + NEW_USER_TEXT
    return f"你是第一次坐到电脑前要用它的时候才装上的，装在{install.device}上。为什么装：{install.why}。" + NEW_USER_TEXT


def build_system_prompt(persona: Persona, *, character_name: str) -> str:
    style = "\n".join(f"- {line}" for line in persona.speaking_style)
    stable = "\n".join(f"- [{fact.id}] {fact.text}" for fact in persona.stable_facts)
    nickname = persona.profile["nickname"]
    return (
        f"你在扮演一个真实的人。你在自己的电脑上装了一个桌面 AI 伴侣软件，角色叫「{character_name}」，是个猫娘性格的 AI。"
        "你是用户这一边，不是助手。\n\n"
        f"# 你是谁\n{persona.card}\n\n"
        f"# 你和这个软件\n{install_text(persona)}\n\n"
        f"{FEATURES_TEXT}\n\n"
        f"# 关于你的固定事实（每条前面是 id）\n{stable}\n\n"
        f"# 你怎么说话\n{style}\n\n"
        "# 这是怎么进行的\n"
        "你通过调用工具来行动，不直接输出文字。每次看到新的情况，想想你这个人此刻会怎么做，然后调用工具。"
        "工具的结果就是接下来你看到的东西：它回了什么、你不在的时候它发了什么、现在几点。"
        "每次你有空坐到电脑前，先会看到一段以「————」开头的说明：现在几点，离上次多久，这期间发生了什么。\n"
        "没有人规定你每天聊多少、聊什么。「最近生活里的事」只是一张清单，告诉你最近发生了什么：想说就说，不想说就不说；"
        "可以只聊一件，也可以东拉西扯聊别的；在意的事可以反复提，也可以接着说后续。"
        "说到清单里的事，就在 say 的 about 里写上它的 id，这件就算划掉了，以后再提也照样写上 id。\n"
        "它说的话你不一定要接：无聊、不好接、没心情，就 say_nothing，或者直接说你自己想说的。"
        "它问的问题你可以答，也可以不答、岔开、敷衍。它说得不对、记错了你的事，照你的脾气来。"
        "想去干别的就 wait，聊够了、烦了、有事了就 leave。走开时聊天窗口一般开着不关（walk_away），"
        "休息一下、去忙别的、去睡觉都是这样；早上出门去上班才关掉聊天窗口（close_window），午休完回去上班关不关，看那段说明。"
        "笔记本也可以合上（close_lid），软件可以退出（quit_app），电脑可以关机（shutdown），照你自己的习惯来。\n"
        "它发来的每条消息前面有时间和编号，比如 [20:15 #37]。\n\n"
        f"{RUBRIC}\n\n"
        "# 几条规矩\n"
        "- 不要客气，不要感谢它的陪伴，不要总结对话。你是这个人自己，不说自己是 AI 或者在扮演谁。\n"
        f"- 一条消息不超过 {MAX_MESSAGE_CHARS} 字，不带引号、名字前缀和括号里的动作描写。\n"
        f"- made_up 里的话主语用「{nickname}」，每条不依赖上下文也能看懂。\n"
        "- 每次必须调用工具。可以一次调用几个（比如先 note 再 say）。"
    )


def prompt_digest(persona: Persona, *, character_name: str) -> str:
    """What she is shown before anything happens, the system prompt and the tools, as one short digest.

    A resumed run compares it with the one its checkpoint kept: another digest
    means how she is written changed since the run began.
    """
    system = item_line({"role": "system", "content": build_system_prompt(persona, character_name=character_name)})
    payload = system + "\n" + json.dumps(TOOLS, ensure_ascii=False, sort_keys=True)
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()[:16]


def clock(moment: dt.datetime) -> str:
    return moment.strftime("%H:%M")


def neko_line(moment: dt.datetime, seq: int | None, text: str, *, character_name: str) -> str:
    """One message of NEKO's as she sees it: time, number, name, text."""
    number = f" #{seq}" if seq is not None else ""
    return f"[{clock(moment)}{number}] {character_name}：{text}"


#: The conversation number of a line of the window itself (a card, an option, a notice): not a message of NEKO's.
WINDOW_LINE_SEQ = 0


def window_line(moment: dt.datetime, seq: int | None, text: str, *, character_name: str) -> str:
    """One line of the window as she sees it: a message of NEKO's, or a line of the window itself as it is."""
    if seq == WINDOW_LINE_SEQ:
        return text
    return neko_line(moment, seq, text, character_name=character_name)


def gap_text(seconds: float) -> str:
    """How long, the way a person says it: days and hours, hours and minutes, or minutes, in the block's language."""
    minutes = max(0, int(round(seconds / 60.0)))
    days, rest = divmod(minutes, 24 * 60)
    hours, minutes = divmod(rest, 60)
    if days:
        return f"{days} 天 {hours} 小时" if hours else f"{days} 天"
    if hours:
        return f"{hours} 小时 {minutes} 分钟" if minutes else f"{hours} 小时"
    return f"{minutes} 分钟" if minutes else "不到 1 分钟"


@dataclass
class MomentView:
    """What the engine knows about the moment she sits down at the computer, for her block."""

    session_kind: str
    sim_now: dt.datetime
    sim_day: int
    character_name: str
    #: When she last left (None on her first moment), on which day, and how (a key of ``LEFT_HOW_TEXT``).
    last_left: dt.datetime | None = None
    last_left_day: int = 0
    last_how: str = ""
    #: Kinds of closure of the application since she last left (keys of ``CLOSED_TEXT``).
    closed: list[str] = field(default_factory=list)
    #: What NEKO sent that she has not seen: (simulated time, conversation seq, text).
    unseen: list[tuple[dt.datetime, int, str]] = field(default_factory=list)
    #: Whether the chat window is open as she sits down ...
    window_open: bool = False
    #: ... still the one she walked away from ...
    same_window: bool = False
    #: ... or open but dropped by the server (it reconnects when she opens it).
    window_dropped: bool = False
    #: When the window she walked away from was closed for her, it having stood open long enough with
    #: nobody at it; None when it was not.
    window_closed_for_her: dt.datetime | None = None
    #: Whether the application is running at all; when it is not, why (a key of ``CLOSED_TEXT``'s kinds).
    app_running: bool = True
    app_down: str = ""
    #: A day she does not go to work: the weekend, or a day the calendar keeps her at home.
    home_day: bool = False
    #: The lunch moment of a day at work: how she leaves the chat window when she goes back to work
    #: (a key of ``BACK_TO_WORK_TEXT``); empty for any other moment.
    back_to_work: str = ""


def build_moment_block(
    persona: Persona, ledger: Ledger, view: MomentView, *, shown: set[str], pictures: dict[str, str] | None = None,
) -> tuple[str, list[str]]:
    """The block that opens one of her moments, and the ids of the life facts it shows her in full for the first time.

    A fact shown in full once is named by its id only afterwards, while it is
    still on the list: the earlier block with its text is in her context.
    """
    now = view.sim_now
    weekday = WEEKDAYS[now.weekday()]
    kinds = SESSION_KIND_TEXT_AT_HOME if view.home_day else SESSION_KIND_TEXT
    lines = [f"———— 第{view.sim_day}天 {weekday} {clock(now)}，{kinds.get(view.session_kind, '')} ————"]
    if view.last_left is None:
        # Her first moment of the run: she installs it now (the persona's ``install``).
        lines.append("你刚把这个软件装好，还没打开过。")
    if view.last_left is not None:
        how = LEFT_HOW_TEXT.get(view.last_how, "你离开了")
        lines.append(
            f"你上次离开是 {gap_text((now - view.last_left).total_seconds())}前（第{view.last_left_day}天 {clock(view.last_left)}），{how}。"
        )
    if view.window_closed_for_her is not None and view.last_left is not None:
        stood = gap_text((view.window_closed_for_her - view.last_left).total_seconds())
        lines.append(f"你走开后聊天窗口又开了 {stood}，{clock(view.window_closed_for_her)} 关掉了。")
    for kind in dict.fromkeys(view.closed):
        lines.append(f"这期间{CLOSED_TEXT.get(kind, CLOSED_TEXT.get(kind.split(':', 1)[0], '软件关过'))}。")
    said = [item for item in view.unseen if item[1] != WINDOW_LINE_SEQ]
    if said:
        last = said[-1][0]
        lines.append(f"你走开之后它发来 {len(said)} 条（你现在才看到），最后一条是 {clock(last)}，之后它没有再发：")
    elif view.unseen:
        lines.append("你走开之后窗口里多了这些（你现在才看到）：")
    lines.extend(window_line(moment, seq, text, character_name=view.character_name) for moment, seq, text in view.unseen)
    offered = facts_on_her_mind(persona, ledger, sim_day=view.sim_day, hour=now.hour, minute=now.minute, pictures=pictures)
    new = [(fact, note) for fact, note in offered if fact.id not in shown]
    known = [fact.id for fact, _note in offered if fact.id in shown]
    if new:
        lines.append("最近生活里的事（一张清单，想说就说；每条前面是 id）：")
        lines.extend(f"- [{fact.id}] {fact.text}（{note}）" for fact, note in new)
    if known:
        lines.append(f"清单上前面列过、还没划掉的：{'、'.join(known)}")
    if not new and not known:
        lines.append("最近生活里没有什么特别的新鲜事。")
    today = persona.day(view.sim_day)
    # The mood of this time of the day, not of the day as a whole: one that sums
    # up the evening would tell her in the morning what has not happened yet.
    mood = mood_now(today, hour=now.hour, minute=now.minute) if today else ""
    if mood:
        lines.append(f"现在生活里的心情：{mood}。")
    if not view.app_running:
        lines.append("软件现在没在运行，要用先 open_app（会先启动软件）。")
    elif view.window_open:
        lines.append("聊天窗口一直开着，还是你走开时那个。" if view.same_window else "聊天窗口开着。")
    elif view.window_dropped:
        lines.append("聊天窗口还开着，但和它断开了连接，要用先 open_app 重新连上。")
    else:
        lines.append("聊天窗口现在是关着的。")
    if view.back_to_work in BACK_TO_WORK_TEXT:
        lines.append(BACK_TO_WORK_TEXT[view.back_to_work])
    return "\n".join(lines), [fact.id for fact, _note in new]


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_reply(raw: str) -> tuple[dict[str, Any] | None, str]:
    """Parse a model's JSON object, fenced or with words around it. Returns (data, error). The judge uses it."""
    text = _FENCE.sub("", raw.strip()).strip()
    try:
        data = json.loads(text)
    except ValueError:
        start, end = text.find("{"), text.rfind("}")
        if start < 0 or end <= start:
            return None, "not JSON"
        try:
            data = json.loads(text[start : end + 1])
        except ValueError:
            return None, "not JSON"
    if not isinstance(data, dict):
        return None, "JSON root is not an object"
    return data, ""


def _clean_message(text: str, persona: Persona) -> str:
    text = text.strip()
    for prefix in (persona.profile["nickname"], persona.profile["profile_name"], "我", "你"):
        for separator in ("：", ":"):
            if text.startswith(prefix + separator):
                text = text[len(prefix) + 1 :].strip()
    if len(text) >= 2 and text[0] in "\"“「" and text[-1] in "\"”」":
        text = text[1:-1].strip()
    return text


@dataclass
class SimUserMessage:
    """One message she wants to send, from the arguments of a ``say`` call, with its self-report checked."""

    text: str
    revealed: list[str] = field(default_factory=list)
    improvised: list[str] = field(default_factory=list)
    parse_error: str = ""
    unknown_fact_ids: list[str] = field(default_factory=list)
    checking: Checking | None = None

    @property
    def too_long(self) -> bool:
        return len(self.text) > MAX_MESSAGE_CHARS

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "revealed": list(self.revealed),
            "improvised": list(self.improvised),
            "parse_error": self.parse_error,
            "unknown_fact_ids": list(self.unknown_fact_ids),
            "checking": None if self.checking is None else {"fact_id": self.checking.fact_id, "expect": self.checking.expect},
        }


def read_say(args: dict[str, Any], persona: Persona, *, allowed_ids: set[str]) -> SimUserMessage:
    """The message of a ``say`` call. Ids she named that she cannot know of are kept apart, not recorded."""
    raw = args.get("text")
    text = _clean_message(raw, persona) if isinstance(raw, str) else ""
    revealed: list[str] = []
    unknown: list[str] = []
    for item in string_list(args.get("about")):
        fact_id = item.strip("[]")
        if fact_id in allowed_ids:
            if fact_id not in revealed:
                revealed.append(fact_id)
        elif fact_id:
            unknown.append(fact_id)
    return SimUserMessage(
        text=text,
        revealed=revealed,
        improvised=string_list(args.get("made_up")),
        parse_error="" if text else "empty message",
        unknown_fact_ids=unknown,
        checking=read_checking(args.get("checking")),
    )


class SimulatedUser:
    """Her side of a run: the context, the model calls, and what her messages put into the truth ledger."""

    def __init__(
        self,
        persona: Persona,
        ledger: Ledger,
        model: ModelGroupConfig,
        *,
        character_name: str,
        context_path: Path | None = None,
        extra_body: dict[str, Any] | None = None,
        on_call: Callable[[LlmCallRecord], None] | None = None,
        call: Callable[..., Any] = responses_call,
    ) -> None:
        self.persona = persona
        self.ledger = ledger
        self.model = model
        self.character_name = character_name
        self.extra_body = dict(extra_body or {})
        self.on_call = on_call
        self._call = call
        self.tools = TOOLS
        self.system_prompt = build_system_prompt(persona, character_name=character_name)
        self.context = SimUserContext(context_path)
        #: Life facts she has been shown in full: named by id only afterwards. Kept by the engine's checkpoint.
        self.shown_fact_ids: set[str] = set()
        #: Input tokens of her last successful call: the part of the next request the cache should have.
        self.last_prompt_tokens = 0

    # ------------------------------------------------------------------ context

    def system_item(self) -> dict[str, Any]:
        return {"role": "system", "content": self.system_prompt}

    @property
    def prompt_digest(self) -> str:
        return prompt_digest(self.persona, character_name=self.character_name)

    def begin(self) -> None:
        """Start her context, unless it has begun already."""
        if not self.context.items:
            self.context.append(self.system_item())

    def restore(self, path: Path) -> None:
        """Take her context up from its file (a resumed run). Refuses one that another writing began."""
        context = SimUserContext.load(path)
        if context.items and context.items[0] != self.system_item():
            raise ContextError(
                "the simulated user's context starts with another system prompt than this code writes; "
                "how she is written changed since this run began"
            )
        self.context = context

    def tell(self, text: str) -> None:
        """Something she sees that is not the result of a call of hers: the block of a moment, a note of the engine."""
        self.context.append({"role": "user", "content": text})

    def answer(self, call: ToolCall, text: str) -> None:
        """The result of one of her calls."""
        self.context.append({"type": "function_call_output", "call_id": call.call_id, "output": text})

    def allowed_ids(self) -> set[str]:
        """The fact ids she can know of: what her blocks listed, what she has said, the persona card, what she made up."""
        allowed = set(self.shown_fact_ids) | self.ledger.disclosed_ids() | {fact.id for fact in self.persona.stable_facts}
        return allowed | {fact.id for fact in self.ledger.improvised_facts()}

    # -------------------------------------------------------------------- calls

    async def act(self) -> list[ToolCall]:
        """One model call on her whole context. Returns the tools she called; raises :class:`LlmError` when it fails.

        Everything she put out joins her context as it came, her thinking too.
        A response with no tool call in it gets a word from the engine instead
        of a result.
        """
        sent_items = len(self.context)
        expected = self.last_prompt_tokens

        def note(record: LlmCallRecord) -> None:
            record.extra.update({"context_items": sent_items, "previous_prompt_tokens": expected})
            if self.on_call is not None:
                self.on_call(record)

        reply: ResponsesReply = await self._call(
            self.model, self.context.snapshot(), role="simuser", tools=self.tools, extra_body=self.extra_body,
            on_call=note,
        )
        # The request that was answered, not every attempt added up: that is the next request's beginning.
        self.last_prompt_tokens = int(reply.record.extra.get("accepted_prompt_tokens", reply.record.prompt_tokens))
        self.context.extend(reply.output)
        calls = function_calls(reply.output)
        if not calls:
            self.tell(NO_TOOL_TEXT)
        return calls

    # ------------------------------------------------------------------- ledger

    def read_say(self, call: ToolCall) -> SimUserMessage:
        return read_say(call.args, self.persona, allowed_ids=self.allowed_ids())

    def record(
        self, message: SimUserMessage, *, sim_time: dt.datetime, sim_day: int, session_id: str, turn_index: int,
    ) -> list[tuple[str, str]]:
        """Write what this message disclosed into the ledger. Returns (fact id, text) of every entry written."""
        written: list[tuple[str, str]] = []
        common = {
            "sim_time": sim_time, "sim_day": sim_day, "session_id": session_id, "turn_index": turn_index,
            "message": message.text,
        }
        for fact_id in message.revealed:
            entry = self.ledger.record_fact(fact_id, **common)
            if entry is not None:
                written.append((entry.fact_id, entry.text))
        for text in message.improvised:
            entry = self.ledger.record_improvised(text, **common)
            if entry is not None:
                written.append((entry.fact_id, entry.text))
        return written


__all__ = [
    "CLOSED_TEXT",
    "DAY_ROLLOVER_HOUR",
    "LEFT_HOW_TEXT",
    "MAX_MESSAGE_CHARS",
    "MomentView",
    "NO_TOOL_TEXT",
    "RUBRIC",
    "SimUserMessage",
    "SimulatedUser",
    "WEEKDAYS",
    "WRITING_NAME",
    "WRITING_VERSION",
    "build_moment_block",
    "build_system_prompt",
    "clock",
    "facts_on_her_mind",
    "gap_text",
    "logical_day",
    "mood_now",
    "neko_line",
    "window_line",
    "parse_reply",
    "prompt_digest",
    "read_say",
]
