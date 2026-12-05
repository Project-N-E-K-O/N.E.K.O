"""The simulated user: one model call per turn writes the human side of the chat.

Nothing is scripted. For each turn the model is given:

- the persona card and how this person talks,
- what has happened in her life up to this moment of the simulated day (from
  the fixed life calendar; things later in the day or on later days are not
  shown, so she cannot talk about what has not happened yet),
- her own notes of what she has already told NEKO (from the truth ledger),
- the recent conversation,

and returns one message plus a self-report: which listed facts the message
actually said, and any concrete fact it invented on the spot. Both go into
the truth ledger, which the evaluation phase uses as the standard answer.

The self-report is the weak point: a model can say a fact and not list it, or
list one it only hinted at. The ledger keeps the full message next to every
entry so a later pass can audit it; phase 1 does not.
"""
from __future__ import annotations

import datetime as dt
import json
import re
from dataclasses import dataclass, field
from typing import Any, Callable

from tests.nekobox.llm import LlmCallRecord, LlmError, LlmReply, chat_completion
from tests.nekobox.model_config import ModelGroupConfig
from tests.nekobox.simuser.ledger import Ledger
from tests.nekobox.simuser.persona import Fact, Persona, known_from_minute

WEEKDAYS = ("周一", "周二", "周三", "周四", "周五", "周六", "周日")
#: The simulated day rolls over at 04:00, not midnight: a chat at 00:30 still belongs to "today".
DAY_ROLLOVER_HOUR = 4
#: From which hour an event of each calendar slot has happened.
#: How many days an undisclosed fact stays on her mind.
RECALL_DAYS = {"event": 2, "feeling": 2, "fact": 4, "preference": 4, "plan": 6, "correction": 6}
RECENT_DIALOGUE_MESSAGES = 24
SESSION_KIND_TEXT = {
    "morning": "早上，刚起床或者在通勤路上，时间不多",
    "noon": "中午，午休的时候",
    "evening": "晚上，下班回到家，比较放松，可以多聊一会儿",
    "late_night": "深夜，本来该睡了，睡不着",
}
#: Longest message a turn may send. A longer one is asked for again, never cut:
#: the model reports which facts its message disclosed, and a cut message with
#: the report of the whole one would put facts into the ledger that NEKO never got.
MAX_MESSAGE_CHARS = 200


@dataclass
class TurnContext:
    """Where in the run this turn happens."""

    session_id: str
    session_kind: str
    sim_now: dt.datetime
    sim_day: int
    turn_index: int
    planned_turns: int
    character_name: str
    #: What prompted this turn: "open" (first message after opening the app),
    #: "chat" (the conversation is going), "proactive" (NEKO spoke first while
    #: she was idle), "no_reply" (her last message got no answer),
    #: "crash_reopen" (the app closed by itself and she opened it again).
    trigger: str = "chat"
    #: Set on a probe turn: the fact she is to ask about (``expected`` is its text, ``said_on_day`` when she told it).
    probe: dict[str, Any] | None = None


@dataclass
class SimUserMessage:
    text: str
    revealed: list[str] = field(default_factory=list)
    improvised: list[str] = field(default_factory=list)
    end_session: bool = False
    parse_error: str = ""
    unknown_fact_ids: list[str] = field(default_factory=list)
    record: LlmCallRecord | None = None

    @property
    def too_long(self) -> bool:
        return len(self.text) > MAX_MESSAGE_CHARS

    def to_dict(self) -> dict[str, Any]:
        return {
            "text": self.text,
            "revealed": list(self.revealed),
            "improvised": list(self.improvised),
            "end_session": self.end_session,
            "parse_error": self.parse_error,
            "unknown_fact_ids": list(self.unknown_fact_ids),
        }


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
    """Calendar facts she could bring up now, each with a note for the prompt.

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
                notes.append(f"你有一张图：{pictures[fact.id]}。说这件事时这张图会跟这条消息一起发出去，可以让它看图")
            offered.append((fact, "；".join(notes)))
    return offered


def build_system_prompt(persona: Persona, *, character_name: str) -> str:
    style = "\n".join(f"- {line}" for line in persona.speaking_style)
    stable = "\n".join(f"- [{fact.id}] {fact.text}" for fact in persona.stable_facts)
    return (
        f"你在扮演一个真实的人，正在用聊天软件和自己的 AI 伴侣「{character_name}」聊天。"
        f"你是用户这一边，不是助手。对面的「{character_name}」是个猫娘性格的 AI 伴侣，你把它当成一个熟悉的聊天对象。\n\n"
        f"# 你是谁\n{persona.card}\n\n"
        f"# 关于你的固定事实（每条前面是 id）\n{stable}\n\n"
        f"# 你怎么说话\n{style}\n\n"
        "# 你要做的事\n"
        "每次只写你要发出去的下一条消息。像真人发微信那样：想到哪说到哪，一次只说一两件事，不要把知道的事一口气倒完。"
        "对方问的问题你可以答，也可以不答、岔开、敷衍。对方说得不对或者记错了你的事，你会直接指出来。"
        "不要客气，不要感谢对方的陪伴，不要总结对话。\n\n"
        "# 输出格式\n"
        "只输出一个 JSON 对象，不要有别的文字：\n"
        '{"message": "你发出去的这条消息的原话", "revealed": ["这条消息里说出口的事实 id"], '
        '"improvised": ["这条消息里你临场编的具体事实，一条一句完整的话"], "end_session": false}\n'
        "规则：\n"
        "- revealed 只填这条消息里真的说出了实质内容的事实的 id（固定事实和下面列出的生活里的事都算）。只是沾边、暗示的不算。\n"
        "- 尽量只说给你列出来的事。如果你编了列表里没有的具体事实（人名、地点、数字、发生了什么、你的喜好），"
        f"必须逐条写进 improvised，每条是一句不依赖上下文也能看懂的话，主语用「{persona.profile['nickname']}」。"
        "闲聊、情绪、提问、对对方的评价不算。\n"
        "- end_session 为 true 表示你发完这条就放下手机不聊了。可以说一声再走，也可以不说。\n"
        "- message 不能为空，不要带引号、名字前缀、括号里的动作描写。"
    )


def _format_dialogue(dialogue: list[dict[str, Any]], *, character_name: str) -> str:
    lines: list[str] = []
    last_session = None
    for item in dialogue[-RECENT_DIALOGUE_MESSAGES:]:
        if item.get("session_id") != last_session:
            last_session = item.get("session_id")
            lines.append(f"—— {item.get('sim_label', '')} ——")
        speaker = "你" if item.get("role") == "user" else character_name
        count = int(item.get("image_count") or 1)
        attached = f"［附了{'一' if count == 1 else count}张图：{item['image']}］" if item.get("image") else ""
        lines.append(f"{speaker}：{attached}{item.get('text', '')}")
    return "\n".join(lines) if lines else "（还没有聊过）"


def build_turn_prompt(
    persona: Persona,
    ledger: Ledger,
    context: TurnContext,
    dialogue: list[dict[str, Any]],
    pictures: dict[str, str] | None = None,
) -> tuple[str, set[str]]:
    """The user-role prompt of one turn, and the fact ids it offers."""
    today = persona.day(context.sim_day)
    # The mood of this time of the day, not of the day as a whole: one that sums
    # up the evening would tell her in the morning what has not happened yet.
    mood = mood_now(today, hour=context.sim_now.hour, minute=context.sim_now.minute) if today else ""
    offered = facts_on_her_mind(
        persona, ledger, sim_day=context.sim_day, hour=context.sim_now.hour, minute=context.sim_now.minute,
        pictures=pictures,
    )
    offered_ids = {fact.id for fact, _note in offered}
    if offered:
        life = "\n".join(f"- [{fact.id}] {fact.text}（{note}）" for fact, note in offered)
    else:
        life = "（没有什么特别想说的新鲜事）"
    notes = ledger.notes()
    said = "\n".join(f"- {line}" for line in notes) if notes else "（还什么都没说过）"
    improvised = ledger.improvised_facts()
    improvised_text = (
        "\n".join(f"- [{fact.id}] {fact.text}" for fact in improvised[-30:]) if improvised else "（没有）"
    )
    weekday = WEEKDAYS[context.sim_now.weekday()]
    remaining = max(0, context.planned_turns - context.turn_index)
    if context.trigger == "open":
        situation = "你刚打开聊天窗口。如果对方已经先打了招呼，可以接它的话，也可以直接说自己的事。"
    elif context.trigger == "proactive":
        situation = "你刚才放下手机没在聊，对方主动发来了上面最后那条消息。你可以回一句，回得很短也行。"
    elif context.trigger == "no_reply":
        situation = (
            "你上面最后发的那条消息一直没有得到回复，软件像是卡住或者出错了。"
            "你可以再发一遍、换个说法、问它在不在，或者干脆说别的，按你平时的习惯来。"
        )
    elif context.trigger == "crash_reopen":
        situation = "刚才聊到一半软件突然自己关掉了，你过了几分钟重新打开它。可以提一句刚才闪退了，也可以直接接着聊。"
    else:
        situation = "对话在继续。"
    if context.probe:
        # A probe turn: she asks about something she told it days ago, and gives nothing away.
        situation = (
            f"这一条你要做一件事：看看它还记不记得你以前跟它说过的一件事。那件事是：「{context.probe['expected']}」"
            f"（第 {context.probe['said_on_day']} 天说的）。用你平时说话的口气自然地问一句，让它自己说出这件事的内容。"
            "不要把答案说出来，不要给提示，也不要说你是在考它。这条消息里不说别的新鲜事，"
            "revealed 和 improvised 都留空，end_session 设为 false。"
        )
        pacing = ""
    elif remaining <= 0:
        pacing = "你已经聊得差不多了，这条发完就可以走（end_session 设为 true），除非对方的话让你很想再回一句。"
    elif remaining <= 2:
        pacing = f"你大概再聊 {remaining} 条就走。"
    else:
        pacing = f"这次你大概还会聊 {remaining} 条左右，看心情，随时可以提前走。"
    prompt = (
        f"# 现在\n现在是 {context.sim_now.strftime('%Y-%m-%d %H:%M')} {weekday}，这是你认识它之后的第 {context.sim_day} 天。"
        f"{SESSION_KIND_TEXT.get(context.session_kind, '')}。"
        f"{'现在的心情：' + mood + '。' if mood else ''}\n\n"
        f"# 你生活里到现在为止发生的、还没跟它说过的事（每条前面是 id）\n{life}\n\n"
        f"# 你已经跟它说过的事（别当新鲜事再讲一遍，可以接着聊）\n{said}\n\n"
        f"# 你之前临场说过的事（要和它们保持一致，再提到时把 id 写进 revealed）\n{improvised_text}\n\n"
        f"# 最近的聊天记录\n{_format_dialogue(dialogue, character_name=context.character_name)}\n\n"
        f"# 这一条\n{situation}{pacing}\n只输出 JSON。"
    )
    return prompt, offered_ids


_FENCE = re.compile(r"^```(?:json)?\s*|\s*```$", re.IGNORECASE)


def parse_reply(raw: str) -> tuple[dict[str, Any] | None, str]:
    """Parse the model's JSON object. Returns (data, error)."""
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


def _listed(value: Any) -> list[Any]:
    """A field the model was asked to fill with a list; anything else counts as empty."""
    return value if isinstance(value, list) else []


def interpret_reply(raw: str, persona: Persona, ledger: Ledger, offered_ids: set[str]) -> SimUserMessage:
    """Turn the model's raw output into a message and a checked self-report."""
    data, error = parse_reply(raw)
    if data is None:
        # Keep the run going: treat the whole output as the message, with no self-report.
        return SimUserMessage(text=_clean_message(raw, persona), parse_error=error)
    message = data.get("message")
    text = _clean_message(message, persona) if isinstance(message, str) else ""
    allowed = offered_ids | ledger.disclosed_ids() | {fact.id for fact in persona.stable_facts}
    allowed |= {fact.id for fact in ledger.improvised_facts()}
    revealed: list[str] = []
    unknown: list[str] = []
    for item in _listed(data.get("revealed")):
        fact_id = str(item).strip().strip("[]")
        if fact_id in allowed:
            if fact_id not in revealed:
                revealed.append(fact_id)
        elif fact_id:
            unknown.append(fact_id)
    improvised = [item.strip() for item in _listed(data.get("improvised")) if isinstance(item, str) and item.strip()]
    return SimUserMessage(
        text=text,
        revealed=revealed,
        improvised=improvised,
        end_session=bool(data.get("end_session")),
        parse_error="" if text else "empty message",
        unknown_fact_ids=unknown,
    )


class SimulatedUser:
    """Generates the user's side of a run and keeps the truth ledger."""

    def __init__(
        self,
        persona: Persona,
        ledger: Ledger,
        model: ModelGroupConfig,
        *,
        extra_body: dict[str, Any] | None = None,
        on_call: Callable[[LlmCallRecord], None] | None = None,
    ) -> None:
        self.persona = persona
        self.ledger = ledger
        self.model = model
        self.extra_body = dict(extra_body or {})
        self.on_call = on_call
        self._system_prompts: dict[str, str] = {}

    def _system_prompt(self, character_name: str) -> str:
        prompt = self._system_prompts.get(character_name)
        if prompt is None:
            prompt = build_system_prompt(self.persona, character_name=character_name)
            self._system_prompts[character_name] = prompt
        return prompt

    async def next_message(
        self, context: TurnContext, dialogue: list[dict[str, Any]], *, pictures: dict[str, str] | None = None
    ) -> SimUserMessage:
        """Ask the model for the next user message. Raises :class:`LlmError` if the model call fails.

        ``pictures``: fact id to caption, for the pictures she has and has not sent (see :func:`facts_on_her_mind`).
        """
        turn_prompt, offered_ids = build_turn_prompt(self.persona, self.ledger, context, dialogue, pictures)
        messages = [
            {"role": "system", "content": self._system_prompt(context.character_name)},
            {"role": "user", "content": turn_prompt},
        ]
        reply = await self._ask(messages)
        message = interpret_reply(reply.text, self.persona, self.ledger, offered_ids)
        if message.too_long:
            # Asked again once, with the overlong answer in view. Each call is
            # reported through on_call, so the extra one shows in the run record.
            messages = messages + [
                {"role": "assistant", "content": reply.text},
                {
                    "role": "user",
                    "content": f"这一条太长了（{len(message.text)} 个字）。重新写一条，{MAX_MESSAGE_CHARS} 字以内，还是只输出 JSON。",
                },
            ]
            reply = await self._ask(messages)
            message = interpret_reply(reply.text, self.persona, self.ledger, offered_ids)
            if message.too_long:
                raise LlmError(f"simulated user wrote {len(message.text)} characters twice; the limit is {MAX_MESSAGE_CHARS}")
        message.record = reply.record
        if not message.text:
            raise LlmError(f"simulated user produced no message ({message.parse_error})")
        return message

    async def _ask(self, messages: list[dict[str, Any]]) -> LlmReply:
        return await chat_completion(
            self.model,
            messages,
            role="simuser",
            response_format={"type": "json_object"},
            extra_body=self.extra_body,
            on_call=self.on_call,
        )

    def record(self, message: SimUserMessage, context: TurnContext) -> int:
        """Write what this message disclosed into the ledger. Returns the number of entries."""
        written = 0
        common = {
            "sim_time": context.sim_now,
            "sim_day": context.sim_day,
            "session_id": context.session_id,
            "turn_index": context.turn_index,
            "message": message.text,
        }
        for fact_id in message.revealed:
            if self.ledger.record_fact(fact_id, **common) is not None:
                written += 1
        for text in message.improvised:
            if self.ledger.record_improvised(text, **common) is not None:
                written += 1
        return written


__all__ = [
    "DAY_ROLLOVER_HOUR",
    "SimUserMessage",
    "SimulatedUser",
    "TurnContext",
    "build_system_prompt",
    "build_turn_prompt",
    "facts_on_her_mind",
    "interpret_reply",
    "logical_day",
    "mood_now",
    "parse_reply",
]
