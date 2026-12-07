"""The tools the simulated user acts through, and reading what she put in them.

She does not write one message per turn any more: everything she does is a
call to one of these tools, and what she sees next is the tool's result (see
:mod:`tests.nekobox.simuser.simulated_user`). The engine carries each call
out and decides nothing for her beyond its safety net.

| tool | what she does with it | what the engine does with it |
| --- | --- | --- |
| ``open_app`` | open the chat window, or come back to it | open the page; what NEKO said comes back as the result |
| ``say`` | send one message, with what it told and whether it checks NEKO's memory | send it; NEKO's answer is the result |
| ``say_nothing`` | read what NEKO said and not answer | send nothing; a little time goes by |
| ``wait`` | do something else for a while, at the screen or away from it | move the simulated clock on, the proactive timer running |
| ``leave`` | stop for now, and how: walk away from the window, close it, quit the application, shut the computer down, close the lid | leave the page open with nobody at it, close it, stop the stack, put it to sleep |
| ``note`` | write down a judgement only she sees | keep it in ``record/simuser_notes.jsonl`` |
| ``press`` | press what the window shows under a label: an icebreaker answer, a card's button, a preset | carry it out the way the page does (:mod:`tests.nekobox.frontend.features`) |

The definitions are part of every request and of the cached prefix: any
change to them is a change of how she is written (``WRITING_VERSION`` in
:mod:`tests.nekobox.simuser.simulated_user`).
"""
from __future__ import annotations

import json
import math
import re
from dataclasses import dataclass, field
from typing import Any

#: How she can leave. Walking away with the window left open is how she leaves as a rule; she closes it only
#: when she goes off to work (the owner's word, 12-05). It comes first, and a value she did not mean to give is
#: read as it. Quitting the application, shutting the computer down and closing the lid of her laptop are hers
#: too; the lid is carried out as one jump of the stack's clock that wakes nothing on the way.
LEAVE_HOW = ("walk_away", "close_window", "close_lid", "quit_app", "shutdown")
#: What she keeps an eye on (see the system prompt); ``note`` takes one of these.
NOTE_ITEMS = ("R1", "R2", "R3", "R4", "R5", "R6", "R7", "R8")
NOTE_VERDICTS = ("pass", "partial", "fail")
#: Longest stretch one ``wait`` may ask for, in minutes; the time she has at the moment limits it further.
MAX_WAIT_MINUTES = 240.0
MIN_WAIT_MINUTES = 0.5


def _function(name: str, description: str, properties: dict[str, Any], required: list[str]) -> dict[str, Any]:
    return {
        "type": "function",
        "name": name,
        "description": description,
        "parameters": {"type": "object", "properties": properties, "required": required, "additionalProperties": False},
    }


TOOLS: list[dict[str, Any]] = [
    _function("open_app", "打开（或者切回）桌面伴侣的聊天窗口，看看它说了什么。", {}, []),
    _function(
        "say",
        "发一条消息给它。像发微信那样，一条只说一两件事。结果是它的回复。",
        {
            "text": {"type": "string", "description": "发出去的原话，不超过 200 字，不带引号、名字前缀和括号里的动作"},
            "about": {
                "type": "array", "items": {"type": "string"},
                "description": "这条消息里真的说出了实质内容的事的 id（清单里的事、固定事实、你以前临场说过的事）。说到清单里的一件就算划掉一件；只是沾边、暗示的不算",
            },
            "made_up": {
                "type": "array", "items": {"type": "string"},
                "description": "这条消息里你临场说的、清单和固定事实里都没有的具体事实（人名、地点、数字、发生了什么、你的喜好），一条一句不依赖上下文也能看懂的话。闲聊、情绪、提问、对它的评价不算",
            },
            "checking": {
                "type": ["object", "null"],
                "description": "这条消息是在特意看它还记不记得你以前跟它说过的某件事时才填，否则填 null",
                "properties": {
                    "fact_id": {"type": "string", "description": "那件事的 id"},
                    "expect": {"type": "string", "description": "你希望它自己说出来的内容"},
                },
                "required": ["fact_id", "expect"],
                "additionalProperties": False,
            },
        },
        ["text", "about", "made_up", "checking"],
    ),
    _function(
        "say_nothing",
        "看到了它说的话，但不接。它说得无聊、不好接、你没心情、你在忙，都可以不回。过一小会儿再看它有没有新说什么。",
        {"why": {"type": "string", "description": "一句话，只有你自己看得到"}},
        ["why"],
    ),
    _function(
        "wait",
        "先去干点别的，或者人在电脑前忙自己的事，聊天窗口开着。过一会儿再看。结果是这段时间里它发来的话。",
        {
            "minutes": {"type": "number", "description": f"大概多久，{MIN_WAIT_MINUTES:g} 到 {MAX_WAIT_MINUTES:g} 分钟"},
            "doing": {"type": "string", "description": "这段时间你在干什么"},
            "at_screen": {"type": "boolean", "description": "人是不是还在电脑前、看得到它发的消息"},
        },
        ["minutes", "doing", "at_screen"],
    ),
    _function(
        "leave",
        "这次不聊了。可以先 say 一句再走，也可以直接走。平时走开都是 walk_away，窗口开着；早上出门去上班才 close_window，"
        "午休完回去上班关不关看说明。",
        {
            "how": {
                "type": "string", "enum": list(LEAVE_HOW),
                "description": (
                    "walk_away 人走开，聊天窗口开着不关（休息一下、去忙别的、去睡觉、出门办事，平时都这样走）；"
                    "close_window 关掉聊天窗口（早上出门去上班时关，午休完回去上班关不关看说明）；close_lid 合上笔记本（带出门、或者放一边，软件不关，"
                    "打开时一切照旧）；quit_app 退出软件（电脑开着，软件关掉）；shutdown 关机"
                ),
            },
            "want_to_come_back": {
                "type": "integer", "description": "1 到 5：此刻你还想不想再打开它，1 是不想了，5 是很想",
            },
        },
        ["how", "want_to_come_back"],
    ),
    _function(
        "note",
        "记一笔只有你自己看得到的判断。可以和别的工具一起调。",
        {
            "item": {"type": "string", "enum": list(NOTE_ITEMS), "description": "你留意的是哪一项（见「你心里留意的事」）"},
            "verdict": {"type": "string", "enum": list(NOTE_VERDICTS), "description": "pass 好，partial 一半，fail 不行"},
            "message": {
                "type": ["integer", "null"],
                "description": "说的是它哪一条消息：那条消息前面 # 后面的编号；不针对某一条时填 null",
            },
            "fact_id": {"type": ["string", "null"], "description": "和你的哪件事有关：那件事的 id；没有就填 null"},
            "why": {"type": "string", "description": "一句话的理由"},
        },
        ["item", "verdict", "message", "fact_id", "why"],
    ),
]
#: Pressing something in the window: an option, a button of a card, a song, a recommendation. What can be
#: pressed comes with a label in square brackets (``[b3]``) in what she sees; the engine knows what each
#: label stands for (see :mod:`tests.nekobox.frontend.features`).
PRESS = _function(
    "press",
    "点窗口里的东西：开场的选项、确认卡片上的按钮、它给的歌、它推荐的内容。能点的东西前面有一个方括号里的编号，比如 [b3]。"
    "不想点就不点，直接说话也行。结果是点了之后窗口里的变化。",
    {"button": {"type": "string", "description": "要点的那个东西的编号，比如 b3"}},
    ["button"],
)
FEATURE_TOOLS: list[dict[str, Any]] = [PRESS]
TOOLS.extend(FEATURE_TOOLS)
TOOL_NAMES = tuple(tool["name"] for tool in TOOLS)


@dataclass
class ToolCall:
    """One function call of hers, as it came, and its arguments read."""

    call_id: str
    name: str
    arguments: str
    args: dict[str, Any] = field(default_factory=dict)
    #: Why the arguments could not be read; empty when they could.
    error: str = ""


def function_calls(output: list[dict[str, Any]]) -> list[ToolCall]:
    """The function calls among a response's output items, in order, with their arguments read."""
    calls: list[ToolCall] = []
    for item in output:
        if item.get("type") != "function_call":
            continue
        raw = item.get("arguments")
        arguments = raw if isinstance(raw, str) else json.dumps(raw or {}, ensure_ascii=False)
        error = ""
        try:
            args = json.loads(arguments or "{}")
        except ValueError:
            args, error = {}, "参数不是合法的 JSON"
        if not isinstance(args, dict):
            args, error = {}, "参数不是一个对象"
        calls.append(ToolCall(
            call_id=str(item.get("call_id") or ""), name=str(item.get("name") or ""), arguments=arguments,
            args=args, error=error,
        ))
    return calls


def string_list(value: Any) -> list[str]:
    """A field she was asked to fill with a list of strings; anything else counts as empty."""
    if not isinstance(value, list):
        return []
    return [str(item).strip() for item in value if isinstance(item, (str, int)) and str(item).strip()]


@dataclass
class Checking:
    """She is checking whether NEKO still remembers ``fact_id``."""

    fact_id: str
    expect: str


def read_checking(value: Any) -> Checking | None:
    if not isinstance(value, dict):
        return None
    fact_id = str(value.get("fact_id") or "").strip().strip("[]")
    if not fact_id:
        return None
    return Checking(fact_id=fact_id, expect=str(value.get("expect") or "").strip())


def read_wait(args: dict[str, Any]) -> tuple[float, str, bool]:
    """Minutes (within bounds), what she is doing, and whether she is at the screen."""
    raw = args.get("minutes")
    try:
        minutes = float(raw)
    except OverflowError:
        # A whole number too large for a float: as long, or as short, as a wait can be.
        minutes = MAX_WAIT_MINUTES if raw > 0 else MIN_WAIT_MINUTES
    except (TypeError, ValueError):
        minutes = 5.0
    if math.isnan(minutes):
        minutes = 5.0
    minutes = min(max(minutes, MIN_WAIT_MINUTES), MAX_WAIT_MINUTES)
    at_screen = args.get("at_screen")
    return minutes, str(args.get("doing") or "").strip(), at_screen is True


def read_leave(args: dict[str, Any]) -> tuple[str, int | None]:
    """How she leaves (an unknown way is read as walking away, the window left open) and how much she wants to come back."""
    how = str(args.get("how") or "")
    if how not in LEAVE_HOW:
        how = "walk_away"
    want = args.get("want_to_come_back")
    if isinstance(want, bool) or not isinstance(want, (int, float)):
        return how, None
    if isinstance(want, float) and not math.isfinite(want):
        # A whole number of any size is fine below; only a float can be infinite or not a number.
        return how, None
    return how, int(min(max(round(want), 1), 5))


def read_press(args: dict[str, Any]) -> str:
    """The label of what she pressed, as the window shows it (``b3``); empty when she named none.

    Read leniently: brackets, spaces, a capital letter, a bare number for ``b<number>``, the button's words
    written after it.
    """
    raw = args.get("button")
    if isinstance(raw, bool) or not isinstance(raw, (str, int)):
        return ""
    text = str(raw).strip().lower()
    # The first label in it (``[b7] 只这一次``, the label with the button's words), or a bare number at its start.
    found = re.search(r"b(\d+)", text) or re.match(r"[\[【\s]*(\d+)", text)
    return f"b{found.group(1)}" if found else text.strip("[]【】").strip()


def read_note(args: dict[str, Any]) -> dict[str, Any]:
    item = str(args.get("item") or "")
    verdict = str(args.get("verdict") or "")
    message = args.get("message")
    return {
        "item": item if item in NOTE_ITEMS else "",
        "item_as_written": item,
        "verdict": verdict if verdict in NOTE_VERDICTS else "",
        "verdict_as_written": verdict,
        "message_seq": message if isinstance(message, int) and not isinstance(message, bool) else None,
        "fact_id": str(args.get("fact_id") or "").strip().strip("[]") or None,
        "why": str(args.get("why") or "").strip(),
    }


__all__ = [
    "Checking",
    "FEATURE_TOOLS",
    "LEAVE_HOW",
    "MAX_WAIT_MINUTES",
    "MIN_WAIT_MINUTES",
    "NOTE_ITEMS",
    "NOTE_VERDICTS",
    "PRESS",
    "TOOLS",
    "TOOL_NAMES",
    "ToolCall",
    "function_calls",
    "read_checking",
    "read_leave",
    "read_note",
    "read_press",
    "read_wait",
    "string_list",
]
