"""Explicit bookmarks of the shipped, localized tutorial. No game history."""

from __future__ import annotations

import asyncio
from hashlib import sha256
from uuid import uuid4
from weakref import ref

from utils.file_utils import atomic_write_text
from utils.locale_text import get_locale_text

from .install_life import profile
from .runtime import SessionScope

COMMANDS = frozenset({"open", "save", "read", "hint", "forget"})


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

    def target(self, owner, state, language):
        """Only a card actually delivered on this connection can ground a deictic request."""
        shown = self.shown
        scope = state["game_type"], state["_route_activation_id"], language, owner.reload_generation
        if (shown and shown[:2] == (owner.input_revision - 1, scope)
                and shown[3].current(owner, owner.input_revision, owner.reload_generation)
                and (shown[4]() if shown[4] else None) is getattr(owner.manager, "websocket", None)):
            return shown
        return None

    async def show(self, owner, state, op, language, current, *, on_dispatch_attempted=None,
                   target=None) -> bool:
        """Return False if a scene change prevents the card and its fallback notice."""
        revision = owner.input_revision
        async with self.lock:
            if self.last == revision:
                return True
            if not current() or (target is not None and self.target(owner, state, language) is not target):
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
                elif target is not None and target[2] != mark:
                    status = "needPage"
                elif op == "save" and (not page or previous is None
                                       or previous[:3] != (revision - 1, scope, mark)
                                       or not previous[3].current(owner, revision, owner.reload_generation)
                                       or (previous[4]() if previous[4] else None) is not socket):
                    status = "needPage"
                elif where and (page or op == "forget"):
                    status = await _ordered_bookmark(where, game, op, mark, current)
            except (OSError, ValueError):
                status = "unavailable"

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
                if sent and status in ("open", "read", "saved") and current():
                    self.shown = (revision, scope, mark, SessionScope(owner),
                                  ref(socket) if socket is not None else None, status)
                return True
            return False
