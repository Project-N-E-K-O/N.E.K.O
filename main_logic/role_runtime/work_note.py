"""Session-local work bookmarks and explicit requests for the next step."""

from __future__ import annotations

import asyncio
import re
from dataclasses import dataclass, field
from uuid import uuid4

_LIFETIME = 8 * 3600
_COOLDOWN = 60
_MAX_LENGTH = 400

# Commands are whole utterances. A save requires an explicit separator;
# the fragment is never case-folded or interpreted as another command.
_SAVE = (
    "帮我记住现在卡在哪", "帮我夹一下", "记个思路书签",
    "幫我記住現在卡在哪", "幫我夾一下", "記個思路書籤",
    "bookmark my progress", "作業メモを残して", "작업 메모 남겨줘",
    "запомни, где я остановился", "marque onde parei", "guarda dónde me quedé",
)
_COMMANDS = {
    "on-stuck": (
        "下次我说卡住就提醒我", "下次我說卡住就提醒我",
        "remind me next time i say i'm stuck",
        "次に詰まったと言ったら教えて", "다음에 내가 막혔다고 하면 알려 줘",
        "напомни мне, когда я в следующий раз скажу, что застрял",
        "me lembre da próxima vez que eu disser que travei",
        "recuérdamelo la próxima vez que diga que me atasqué",
    ),
    "cancel-stuck": (
        "取消卡点提醒", "取消卡點提醒",
        "cancel my stuck reminder",
        "詰まったときのリマインダーを取り消して", "막혔을 때 알림 취소해 줘",
        "отмени напоминание на случай затруднений",
        "cancele o lembrete para quando eu travar",
        "cancela el recordatorio para cuando me atasque",
    ),
    "remind": (
        "这轮专注结束提醒我看书签",
        "這輪專注結束提醒我看書籤",
        "remind me to check my bookmark when this focus session ends",
        "今回の集中時間が終わったら作業メモを思い出させて",
        "이번 집중 시간이 끝나면 작업 메모를 확인하라고 알려 줘",
        "напомни про рабочую закладку в конце этого сеанса концентрации",
        "me lembre do marcador no fim desta sessão de foco",
        "recuérdame el marcador al terminar esta sesión de concentración",
    ),
    "cancel": (
        "取消这次书签提醒",
        "取消這次書籤提醒",
        "cancel this bookmark reminder",
        "今回の作業メモのリマインダーを取り消して",
        "이번 작업 메모 알림 취소해 줘",
        "отмени это напоминание о рабочей закладке",
        "cancele este lembrete do marcador",
        "cancela este recordatorio del marcador",
    ),
    "read": (
        "刚才做到哪了", "刚才做到哪儿了", "剛才做到哪了", "where did i leave off",
        "さっきどこまでやった", "아까 어디까지 했지", "на чём мы остановились", "onde parei", "¿dónde me quedé",
        "刚才卡在哪", "我刚才卡在哪", "剛才卡在哪", "我剛才卡在哪", "where was i stuck",
        "さっきどこで詰まった", "아까 어디서 막혔지", "на чём я застрял", "на чём я застряла",
        "onde eu travei", "¿dónde me atasqué",
    ),
    "hint": ("给我一点提示", "給我一點提示", "give me a hint", "ヒントをちょうだい",
             "힌트 좀 줘", "дай подсказку", "me dá uma dica", "dame una pista"),
    "dismiss": ("先别提示了", "先別提示了", "stop giving hints", "ヒントはもういい",
                "힌트 그만 줘", "больше не подсказывай", "pare de dar dicas", "no me des más pistas"),
    "clear": ("清除思路书签", "删除思路书签", "清除思路書籤", "刪除思路書籤", "clear my work bookmark",
              "作業メモを消して", "작업 메모 지워줘", "удали рабочую закладку",
              "apague o marcador de trabalho", "borra mi marcador de trabajo"),
}
_INTENTS = {word: op for op, words in _COMMANDS.items() for word in words}
# Without a bookmark this is an open conversation about the user's work.
_RESUME_THOUGHT = frozenset({
    "帮我接着理思路", "幫我接著理思路", "help me pick up my train of thought",
    "さっきの考えを整理するのを手伝って", "생각을 이어 가게 도와줘", "помоги мне вернуться к ходу мыслей",
    "me ajude a retomar o raciocínio", "ayúdame a retomar el hilo",
})
_CANCEL_REMINDER = frozenset({
    "先别提醒我看书签", "先别提醒我看书签了",
    "不用提醒我看书签", "不用提醒我看书签了",
    "先別提醒我看書籤", "先別提醒我看書籤了",
    "不用提醒我看書籤", "不用提醒我看書籤了",
    "don't remind me about my bookmark",
    "作業メモのリマインダーはもういらない",
    "작업 메모 알림은 이제 필요 없어",
    "не напоминай мне о рабочей закладке",
    "não precisa me lembrar do marcador",
    "no me recuerdes el marcador",
})
# Requests for space and task updates. They never become private commands,
# authorize reading the bookmark or change future hint preferences.
_PAUSE = frozenset({
    "先别帮忙", "先別幫忙", "don't help me for now", "今は手伝わないで", "지금은 도와주지 마",
    "пока не помогай", "não me ajude por enquanto", "por ahora no me ayudes",
    "我先想一想", "我先想想", "我先自己想想", "让我先想一想", "我换个任务了", "我换任务了",
    "我先自己想一想", "讓我先想一想", "我換個任務了", "我換任務了",
    "let me think first", "i'll think about it myself", "i switched tasks",
    "まず自分で考えてみる", "別の作業に切り替えた",
    "먼저 혼자 생각해 볼게", "다른 작업으로 바꿨어",
    "дай мне сначала подумать", "я переключился на другую задачу", "я переключилась на другую задачу",
    "deixa eu pensar primeiro", "mudei de tarefa",
    "déjame pensar primero", "cambié de tarea",
    # The current task must be explicit. "Done" might refer to just one step.
    "这条任务已经完成了", "这项任务已经完成了", "这个任务已经完成了", "当前任务已完成",
    "这条任务完成了", "这项任务完成了", "这个任务完成了", "我已经完成了这项任务",
    "這條任務已經完成了", "這項任務已經完成了", "這個任務已經完成了", "目前的任務已完成",
    "這條任務完成了", "這項任務完成了", "這個任務完成了", "我已經完成了這項任務",
    "i finished this task", "i've finished this task", "i completed this task", "this task is done",
    "この作業は終わりました", "この作業は終わった", "このタスクは完了しました",
    "이 작업은 끝났어요", "이 작업은 끝났어", "이 작업을 완료했어요",
    "эта задача выполнена", "я закончил эту задачу", "я закончила эту задачу",
    "terminei esta tarefa", "já terminei esta tarefa", "concluí esta tarefa",
    "terminé esta tarea", "ya terminé esta tarea", "he terminado esta tarea",
})


def pauses_reminder(text) -> bool:
    return type(text) is str and len(text) <= 80 and text.strip().lower().rstrip("。.!！") in _PAUSE


# A standalone statement is not a command. Only a previously authorized
# one-shot reminder can make it a private request instead of ordinary chat.
_STUCK = frozenset({
    "我卡住了", "我又卡住了", "我卡在这里了", "我卡在這裡了",
    "这一步我卡住了", "這一步我卡住了",
    "i'm stuck", "i’m stuck", "i am stuck", "i'm stuck again", "i’m stuck again", "i am stuck again",
    "詰まった", "また詰まった", "나 막혔어", "나 또 막혔어",
    "я застрял", "я застряла", "я опять застрял", "я опять застряла",
    "travei", "travei de novo", "me atasqué", "me atasqué otra vez",
    "我又卡在上次那个点了", "这里还是没想明白", "我在这里卡住了",
    "我又卡在上次那個點了", "這裡還是沒想明白", "我在這裡卡住了",
    "i'm stuck on the same thing again", "i still don't understand this part",
    "また同じところで詰まった", "ここがまだわからない",
    "또 같은 곳에서 막혔어", "여기가 아직 이해가 안 돼",
    "я опять застрял на том же месте", "я опять застряла на том же месте", "я всё ещё не понимаю этот момент",
    "travei no mesmo ponto de novo", "ainda não entendi esta parte",
    "me atasqué otra vez en el mismo punto", "todavía no entiendo esta parte",
})
# These conversational forms are deliberately not commands on their own.
_HINT_AFTER_STUCK = frozenset(_COMMANDS["hint"]) | {
    "能给我一点提示吗", "能給我一點提示嗎", "can i have a hint", "ヒントをくれる",
    "힌트 줘", "можно подсказку", "pode me dar uma dica", "¿me das una pista",
}
_NEXT_REQUEST = frozenset({
    "我刚才写的下一步是什么", "书签里的下一步是什么",
    "我剛才寫的下一步是什麼", "書籤裡的下一步是什麼",
    "what next step did i write down", "what's the next step in my bookmark",
    "作業メモに書いた次の手順は何", "작업 메모에 적은 다음 단계가 뭐야",
    "какой следующий шаг в моей рабочей закладке",
    "qual é o próximo passo no meu marcador", "¿cuál es el siguiente paso de mi marcador",
})


def states_difficulty(text) -> bool:
    return (
        type(text) is str and len(text) <= 80 and text.isprintable()
        and text.strip().lower().rstrip("。.!！") in _STUCK
    )


def _help_request(phrase: str) -> str | None:
    if phrase in _NEXT_REQUEST:
        return "next_step"
    parts = re.split(r"[，,。.!！、]", phrase, maxsplit=1)
    if len(parts) == 2 and parts[0].rstrip() in _STUCK:
        request = parts[1].lstrip()
        if request in _NEXT_REQUEST:
            return "next_step"
        if request in _HINT_AFTER_STUCK:
            return "hint"
    return None


# Locate the label first. Never span a newline after an empty label, or
# mistake a file extension, a decimal point or "next Friday" for a field.
_NEXT = re.compile(
    r"(?:^|[\n，,。;；]|\.(?=\s)) *(?:接下来|接下來|下一步|next step|next(?= *[:：])|"
    r"次は|다음 단계|дальше|próximo passo|siguiente paso)"
    r"(?:[ :：]+|(?=[\u3400-\u9fff]))", re.I,
)
_NEXT_END = re.compile(r"[\n。;；!?！？]|\.(?=\s|$)|[,，](?=[^,，;；。\n]{1,40}[:：])")
_PAIR = re.compile(
    r"(?:^|[，,；;\n])\s*([^，,；;\n]{1,40}?)(通过|通過|失败|失敗| passed| failed)"
    r"\s*[，,；;\n]\s*([^，,；;\n]{1,40}?)(通过|通過|失败|失敗| passed| failed)[。.!！]?\s*$", re.I,
)


@dataclass(frozen=True, slots=True)
class Command:
    op: str
    body: str = field(default="", repr=False)
    explicit: bool = False


def parse(text, *, working: bool, bookmarked: bool = False) -> Command | None:
    if type(text) is not str:
        return None
    text = text.strip()
    head = text[:80].lower()
    prefix = "/neko bookmark"
    if head.startswith(prefix):
        tail = text[len(prefix):].strip()
        if tail.lower() in ("read", "hint", "clear", "dismiss", "remind", "cancel", "on-stuck", "cancel-stuck"):
            return Command(tail.lower(), explicit=True)
        if tail.lower().startswith("save "):
            return Command("save", tail[5:].strip(), explicit=True)
        return Command("invalid", explicit=True)
    if working:
        for start in _SAVE:
            if head.startswith(start):
                tail = text[len(start):].lstrip()
                if tail and tail[0] in ":：,，":
                    return Command("save", tail[1:].strip())
                return Command("invalid")
    if len(text) <= 80:
        if head.rstrip("。.!！") in _CANCEL_REMINDER:
            return Command("cancel")
        phrase = head.rstrip("。.!！?？")
        if working and bookmarked and phrase in _RESUME_THOUGHT:
            return Command("hint")
        op = _INTENTS.get(phrase)
        if op in ("on-stuck", "cancel-stuck"):
            return None if "?" in head or "？" in head else Command(op)
        if op and (working or op in ("clear", "remind", "cancel")):
            return Command(op)
    if working and len(text) <= 128 and text.isprintable():
        request = _help_request(text.lower().rstrip("。.!！?？"))
        if request:
            return Command(request)
    return None


def valid_text(body: str) -> bool:
    return (
        0 < len(body) <= _MAX_LENGTH and any(not c.isspace() for c in body)
        and all(c.isprintable() or c == "\n" for c in body)
    )


def _hint(body: str) -> tuple[str, str]:
    labels = list(_NEXT.finditer(body))
    if labels:
        if len(labels) != 1:
            return "noClue", ""
        start = labels[0].end()
        end = _NEXT_END.search(body, start)
        detail = body[start:end.start() if end else None].strip()
        if not detail or (end and end[0] in "?？"):
            return "noClue", ""
        return "next", detail
    pair = _PAIR.search(body)
    if pair:
        def passed(value):
            return value.strip().lower() in ("通过", "通過", "passed")

        if (passed(pair[2]) != passed(pair[4])
                and pair[1].strip().casefold() != pair[3].strip().casefold()
                and not any(word in body for word in ("没", "未", "不", "沒有", "?", "？", " not "))):
            return "compare", ""
    return "noClue", ""


class Bookmark:
    """One transient note. Do not project its body into the conversation."""

    def __init__(self, desk, text):
        self.body = text
        self.session = getattr(desk.owner.manager, "session", None)
        self._expires = desk.clock() + _LIFETIME
        self._expiry = asyncio.get_running_loop().call_later(_LIFETIME, self.close)
        self.on_stuck = self.dismissed = False
        self.reminder = None
        self.last_hint = None

    def close(self):
        self._expiry.cancel()
        self.body = ""
        self.on_stuck = False
        self.session = self.reminder = None

    def current(self, desk):
        return (bool(self.body) and desk.mode == "work" and self._expires > desk.clock()
                and getattr(desk.owner.manager, "session", None) is self.session)

    def answer(self, desk, op):
        if op == "read":
            return "savedText", self.body
        if op in ("cancel", "cancel-stuck", "dismiss"):
            self.on_stuck = False
            if op == "cancel-stuck":
                return "stuckCancelled", ""
            self.reminder = None
            if op == "dismiss":
                self.dismissed = True
                return "dismissed", ""
            return "cancelled", ""
        if self.dismissed:
            return "dismissed", ""
        if op == "remind":
            interval = desk.timer.interval()
            if not interval or interval.phase != "focus" or not desk.timer.remind:
                return "needFocus", ""
            self.reminder = interval.revision
            return "reserved", ""
        key, detail = _hint(self.body)
        now = desk.clock()
        cooling = self.last_hint is not None and now - self.last_hint < _COOLDOWN
        if op == "on-stuck":
            if key != "next":
                return "needNext", ""
            self.on_stuck = True
            return ("stuckCooling" if cooling else "stuckReserved"), ""
        if op == "stuck":
            self.on_stuck = False
        if cooling:
            return "cooldown", ""
        if op == "next_step" and key != "next":
            return "noClue", ""
        if key != "noClue":
            self.last_hint = now
        return key, detail


def _reply(manager, key, detail=""):
    from utils.locale_text import get_locale_text

    line = get_locale_text(getattr(manager, "user_language", None), "workNote." + key, "")
    return line + ("\n" + detail if detail else "")


def _active(desk):
    item = desk.timer.bookmark
    if item is not None and not item.current(desk):
        desk.timer.clear_bookmark()
        return None
    return item


def reminder(desk, interval):
    item = _active(desk)
    if item is not None and interval is not None and item.reminder == interval.revision:
        # Keep this reservation cancellable until both translations are ready.
        return item, interval.revision
    return None


async def consume(desk, text, enabled, *, on_dispatch_attempted=None):
    owner = desk.owner
    manager = owner.manager
    working = desk.mode == "work"
    item = _active(desk)
    command = parse(text, working=working, bookmarked=item is not None)
    if command is None:
        if item is not None and pauses_reminder(text):
            item.on_stuck = False
            item.reminder = None
        if item is None or not item.on_stuck or not states_difficulty(text):
            return False
        command = Command("stuck")
    if not command.explicit and (
        command.op == "invalid" or (not item and command.op in ("read", "hint", "dismiss"))
    ):
        return False
    session, revision = getattr(manager, "session", None), owner.input_revision

    def current():
        return (owner.current() and owner.input_revision == revision
                and getattr(manager, "session", None) is session)

    local = await enabled("focus")
    # From here the command is consumed synchronously. Cancellation while
    # localizing its result must not put the command back into the input queue.
    if callable(on_dispatch_attempted):
        on_dispatch_attempted()
    if not current():
        return True
    item = _active(desk)
    key, detail = "empty", ""
    if command.op == "clear":
        desk.timer.clear_bookmark()
        key = "cleared"
    elif not local or desk.mode != "work":
        key = "unavailable"
    elif command.op == "save" and valid_text(command.body):
        desk.timer.replace_bookmark(Bookmark(desk, command.body))
        key = "saved"
    elif command.op in ("save", "invalid"):
        key = "invalid"
    elif item is not None:
        key, detail = item.answer(desk, command.op)
    line = await asyncio.to_thread(_reply, manager, key, detail)
    if current() and line:
        await manager.render_chat_blocks(
            [{"type": "text", "plain_text": True, "text": line}],
            request_id="work-note:" + uuid4().hex, source="system", source_name="N.E.K.O.",
        )
    return True
