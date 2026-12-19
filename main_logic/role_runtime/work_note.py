"""Session-local work bookmarks and explicit requests for the next step."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from uuid import uuid4

from . import resources, settings
from .runtime import SessionScope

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


# Explicit, localized field names in a local note. A colon is mandatory.
_STEP_FIELDS = frozenset({
    "下一步", "接下来", "接下來", "next step", "next",
    "次は", "다음 단계", "дальше", "próximo passo", "siguiente paso",
})
_ROW_ENDS = str.maketrans({
    **dict.fromkeys("。;；", "\n"),
    **{mark: mark + "\n" for mark in "!?！？"},
})


@dataclass(frozen=True, slots=True)
class Command:
    op: str
    body: str = field(default="", repr=False)
    allow_replace: bool = False


def parse(text, *, working: bool) -> Command | None:
    """Only local syntax. Natural requests are handled by intent_bookmark."""
    if type(text) is not str:
        return None
    text = text.strip()
    head = text[:80].lower()
    prefix = "/neko bookmark"
    if head.startswith(prefix):
        tail = text[len(prefix):]
        if not tail or not tail[0].isspace():
            return Command("invalid")
        tail = tail.strip()
        if tail.lower() in ("read", "hint", "clear", "dismiss", "remind", "cancel", "on-stuck", "cancel-stuck"):
            return Command(tail.lower())
        if tail.lower().startswith("save "):
            return Command("save", tail[5:].strip(), allow_replace=True)
        return Command("invalid")
    if working:
        for start in _SAVE:
            if head.startswith(start):
                tail = text[len(start):].lstrip()
                if tail and tail[0] in ":：,，":
                    return Command("save", tail[1:].strip())
    return None


def valid_text(body: str) -> bool:
    return (
        0 < len(body) <= _MAX_LENGTH and any(not c.isspace() for c in body)
        and all(c.isprintable() or c == "\n" for c in body)
    )


def _hint(body: str) -> tuple[str, str]:
    """Read a single labeled value, without interpreting the rest of the note."""
    steps = []
    for row in body.translate(_ROW_ENDS).replace(". ", "\n").splitlines():
        # A comma starts a new field only when followed by a label and colon.
        # Keep literal commas, file names, drive letters and times inside a value.
        label_start = 0
        value_start = None
        for index, char in enumerate(row):
            if char in ",，":
                label_start = index + 1
            elif char in ":：":
                if value_start is not None and label_start > value_start:
                    steps.append(row[value_start:label_start - 1].strip())
                    value_start = None
                if row[label_start:index].strip().casefold() in _STEP_FIELDS:
                    value_start = index + 1
        if value_start is not None:
            steps.append(row[value_start:].strip())
    if len(steps) == 1 and steps[0]:
        return "next", steps[0]
    return "noClue", ""


class Bookmark:
    """One transient note. Do not project its body into the conversation."""

    def __init__(self, desk, text):
        self.body = text
        self.identity = object()
        self.session = getattr(desk.owner.manager, "session", None)
        self._expires = desk.clock() + _LIFETIME
        self._expiry = asyncio.get_running_loop().call_later(_LIFETIME, self.close)
        self.stuck_id: str | None = None
        self.dismissed = False
        self.reminder = None
        self.last_hint = None

    @property
    def on_stuck(self) -> bool:
        return self.stuck_id is not None

    def close(self):
        self._expiry.cancel()
        self.body = ""
        self.stuck_id = None
        self.session = self.reminder = None

    def current(self, desk):
        return (bool(self.body) and desk.mode == "work" and self._expires > desk.clock()
                and getattr(desk.owner.manager, "session", None) is self.session)

    def answer(self, desk, op):
        if op == "read":
            return "savedText", self.body
        if op in ("cancel", "cancel-stuck", "dismiss"):
            self.stuck_id = None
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
            # Only semantic decisions can trigger this reminder. A temporarily
            # busy model may recover, but a disabled route cannot accept a turn.
            if not settings.intent_enabled() or resources.inference_budget.snapshot()["intent"]["limit"] == 0:
                return "stuckUnavailable", ""
            if key != "next":
                return "needNext", ""
            # A repeat of the same subscription does not create another opportunity.
            if not self.on_stuck:
                self.stuck_id = uuid4().hex
            return ("stuckCooling" if cooling else "stuckReserved"), ""
        if op == "stuck":
            self.stuck_id = None
        if cooling:
            return "cooldown", ""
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
    command = parse(text, working=desk.mode == "work")
    if command is None:
        return False
    scope = SessionScope(owner)
    revision, generation = owner.input_revision, owner.reload_generation
    target, mode = desk.timer.bookmark, desk.mode

    def current():
        return scope.current(owner, revision, generation) and desk.mode == mode

    local = await enabled("focus")
    # From here the command is consumed synchronously. Cancellation while
    # localizing its result must not put the command back into the input queue.
    if callable(on_dispatch_attempted):
        on_dispatch_attempted()
    if not current() or desk.timer.bookmark is not target:
        return True
    await execute(desk, command, local=local, current=current)
    return True


async def execute(desk, command, *, local, current):
    """Commit once and show the result only on the local chat surface."""
    manager = desk.owner.manager
    item = _active(desk)
    key, detail = "empty", ""
    if command.op == "clear":
        if item is not None:
            desk.timer.clear_bookmark()
            key = "cleared"
    elif not local or desk.mode != "work":
        key = "unavailable"
    elif command.op == "save" and valid_text(command.body):
        # Local clipping precedes intent dispatch. Do not submit either
        # passage for confirmation or silently replace a live bookmark.
        if item is not None and not command.allow_replace:
            key = "replaceExplicitly"
        else:
            desk.timer.replace_bookmark(Bookmark(desk, command.body))
            key = "saved"
    elif command.op in ("save", "invalid"):
        key = "invalid"
    elif item is not None:
        key, detail = item.answer(desk, command.op)
    target = desk.timer.bookmark
    line = await asyncio.to_thread(_reply, manager, key, detail)
    if (line and current() and desk.timer.bookmark is target
            and (target is None or target.current(desk))):
        await manager.render_chat_blocks(
            [{"type": "text", "plain_text": True, "text": line}],
            request_id="work-note:" + uuid4().hex, source="system", source_name="N.E.K.O.",
        )
