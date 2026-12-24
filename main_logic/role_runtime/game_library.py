"""Explicit bookmarks of the shipped, localized tutorial. No game history."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from uuid import uuid4
from weakref import ref

from utils.file_utils import atomic_write_text
from utils.locale_text import get_locale_text

from .game_hint import normalize
from .install_life import profile
from .runtime import SessionScope

# The first page is the same public charging instruction used by the game's
# existing guide. An explicit "study" or research request is a different task.
_COMMANDS = {
    "open": (
        "打开游戏手册", "打開遊戲手冊", "open the game handbook", "ゲーム手帳を開いて",
        "게임 수첩 열어 줘", "открой игровой справочник", "abra o manual do jogo", "abre el manual del juego",
    ),
    "save": (
        "收藏这条游戏教程", "收藏這條遊戲教學", "save this game tip", "このゲームのヒントを保存して",
        "이 게임 팁 저장해 줘", "сохрани эту подсказку", "salve esta dica do jogo", "guarda este consejo del juego",
    ),
    "read": (
        "看看你的游戏笔记", "看看你的遊戲筆記", "show me your game notes", "ゲームメモを見せて",
        "게임 노트 보여줘", "покажи свои игровые заметки", "mostre suas notas do jogo", "muéstrame tus notas del juego",
    ),
    "hint": (
        "只提示笔记的主题", "只提示筆記的主題", "hint from your game notes", "ゲームメモのヒント",
        "게임 노트 힌트", "подсказка из игровых заметок", "uma dica das notas do jogo", "una pista de tus notas del juego",
    ),
    "forget": (
        "取消收藏这条游戏教程", "取消收藏這條遊戲教學", "forget this game tip", "このゲームのヒントを削除して",
        "이 게임 팁 삭제해 줘", "удали сохранённую подсказку", "esqueça esta dica do jogo", "olvida este consejo del juego",
    ),
}
_ACTIONS = {normalize(line): action for action, lines in _COMMANDS.items() for line in lines}


def action(text: str) -> str | None:
    if not 0 < len(text) <= 96 or text.splitlines() != [text]:
        return None
    op = _ACTIONS.get(normalize(text))
    if op in ("save", "forget") and any(c in text for c in "?？¿"):
        return None
    return op


def _page(game, language):
    source = f"{game}.startTutorial.charge"
    text = get_locale_text(language, source, "")
    if not text or len(text) > 160 or "{{" in text:
        return None
    digest = sha256(f"{language}\n{text}".encode()).hexdigest()
    return text, f"{source}\n{digest}\n"


def _bookmark(where, game, op, mark):
    root, role = where
    path = root / "game_handbook" / sha256(role.encode()).hexdigest() / (game + ".txt")
    if op == "save":
        atomic_write_text(path, mark, encoding="ascii")
        return "saved"
    if op == "forget":
        path.unlink(missing_ok=True)
        return "forgotten"
    try:
        with path.open(encoding="ascii") as book:
            same = book.read(len(mark) + 1) == mark
    except FileNotFoundError:
        return "missing"
    return op if same else "missing"


# Cancelling a card cannot stop a disk write that has reached the worker.
# Keep only in-flight changes, keyed by the same profile and game as the file.
_WRITES: dict[tuple, asyncio.Task[str]] = {}


async def _ordered_bookmark(where, game, op, mark, current):
    key = where, game
    while (previous := _WRITES.get(key)) is not None:
        await asyncio.shield(previous)
        if not current():
            return "unavailable"
    if op not in ("save", "forget"):
        return await asyncio.to_thread(_bookmark, where, game, op, mark)

    async def write():
        try:
            if not current():
                return "unavailable"
            return await asyncio.to_thread(_bookmark, where, game, op, mark)
        except (OSError, ValueError):
            return "unavailable"
        finally:
            _WRITES.pop(key, None)

    pending = _WRITES[key] = asyncio.create_task(write())
    return await asyncio.shield(pending)


def _card(game, language, status, page):
    def label(key):
        return get_locale_text(language, "companionSession.gameHandbook." + key, "")

    if status == "open":
        text = page + "\n" + label("saveHelp")
    elif status == "read":
        text = page
    else:
        text = label(status)
    return [{"type": "text", "plain_text": True, "text": text}], label("source_" + game)


class Handbook:
    """One bookmark per role and game. The visible card is the only save target."""

    def __init__(self):
        self.shown = None
        self.last = None
        self.lock = asyncio.Lock()

    async def show(
        self, owner, state, op, language, current, *, confirm, interrupted, on_dispatch_attempted=None,
    ) -> bool:
        """Return False if a scene change prevents the card and its fallback notice."""
        revision = owner.input_revision
        async with self.lock:
            if self.last == revision:
                return True
            if not current():
                return False
            # Consume the queued command once, before changing the displayed
            # page or saving it. Rendering the result can be cancelled.
            if callable(on_dispatch_attempted):
                on_dispatch_attempted()
            self.last = revision
            previous, self.shown = self.shown, None
            game = state["game_type"]
            scope = game, state["_route_activation_id"], language, owner.reload_generation
            socket = getattr(owner.manager, "websocket", None)
            status, text, mark = "unavailable", "", None
            try:
                page = await asyncio.to_thread(_page, game, language)
                if not current():
                    return False
                if page:
                    text, mark = page
                where = profile(owner)
                if op == "open" and page:
                    status = "open"
                elif op == "save" and (not page or previous is None
                                       or previous[:3] != (revision - 1, scope, mark)
                                       or not previous[3].current(owner, revision, owner.reload_generation)
                                       or (previous[4]() if previous[4] else None) is not socket):
                    status = "needPage"
                elif where and op in ("save", "forget"):
                    async def change(valid):
                        # Reload the public page after the click. A revised
                        # tutorial cannot replace the one the player saw.
                        async with self.lock:
                            if not valid() or self.last != revision:
                                return False
                            updated = await asyncio.to_thread(_page, game, language)
                            if not valid():
                                return False
                            if updated != page:
                                result = "needPage"
                            else:
                                result = await _ordered_bookmark(where, game, op, mark, valid)
                            if not await self._render(owner, scope, result, text, mark, current):
                                await interrupted()
                            return result in ("saved", "forgotten")

                    return await confirm("bookSave" if op == "save" else "bookForget", change)
                elif where and page:
                    status = await _ordered_bookmark(where, game, op, mark, current)
            except (OSError, ValueError):
                status = "unavailable"

            return await self._render(owner, scope, status, text, mark, current)

    async def _render(self, owner, scope, status, text, mark, current):
        game, _, language, _ = scope
        revision = owner.input_revision
        socket = getattr(owner.manager, "websocket", None)
        if not current():
            return False
        parts, title = await asyncio.to_thread(_card, game, language, status, text)
        if current():
            sent = await owner.manager.render_chat_blocks(
                parts, request_id="handbook:" + uuid4().hex, source="system", source_name=title,
            )
            if sent is False:
                # Report a committed change without replaying it. A failed
                # display still cannot become a new bookmark target.
                if status in ("saved", "forgotten"):
                    notice = parts[0]["text"]
                else:
                    notice = await asyncio.to_thread(
                        get_locale_text, language, "companionSession.gameHandbook.unavailable", "",
                    )
                if not current():
                    # The card failed. Only the original chat can still report the interruption.
                    return False
                if notice:
                    await owner.manager.send_status(notice)
                return True
            if sent and status == "open" and current():
                self.shown = revision, scope, mark, SessionScope(owner), ref(socket) if socket is not None else None
            return True
        return False
