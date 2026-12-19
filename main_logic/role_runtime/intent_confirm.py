"""A single role-local question before a confirmed intent can reach its original offer."""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from typing import TYPE_CHECKING
from uuid import uuid4
from weakref import WeakValueDictionary

from main_logic.activity.system_signals import is_remote_backend_deployment

from . import settings

if TYPE_CHECKING:
    from .expression import Turn

_PREFIX = "role-intent:"
_TITLE_KEY = "companionSession.intentConfirm.title"
CARD_SECONDS = 60.0


def is_task_id(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_PREFIX)


def _available() -> bool:
    # The existing answer route does not accept role cards on a remote backend.
    return settings.intent_enabled() and not is_remote_backend_deployment()


class _Question:
    def __init__(self, turn: Turn, question: str):
        manager = turn.owner.manager
        self.turn = turn
        self.name = manager.lanlan_name
        self.language = getattr(manager, "user_language", None)
        self.controller = manager.websocket
        self.session = manager.session
        self.task_id = _PREFIX + uuid4().hex
        self.id = uuid4().hex
        self.question = question
        loop = asyncio.get_running_loop()
        self.deadline = loop.time() + CARD_SECONDS
        self.choice = loop.create_future()
        self.delivered = False
        self.observe = None

    def same_target(self):
        manager = self.turn.owner.manager
        return (
            _available() and self.turn.current()
            and getattr(manager, "websocket", None) is self.controller
            and getattr(manager, "session", None) is self.session and manager.lanlan_name == self.name
            and getattr(manager, "user_language", None) == self.language
        )

    def frame(self, *, closed=False):
        # Keep the question separate from the main conversation, memory and agent tasks.
        return {
            "type": "nekopower_question",
            "task_id": self.task_id,
            "question_id": self.id,
            "title": self.name,
            "title_key": _TITLE_KEY,
            "route": None,
            "lanlan_name": self.name,
            "question": None if closed else {
                "id": self.id, "kind": "confirmation", "question": self.question,
            },
        }


# Look up only an outstanding card by its opaque id. A retired role can no
# longer expose its components but its stale click must still end the wait.
_open: WeakValueDictionary[str, _Question] = WeakValueDictionary()


class _Inbox:
    """Owned by the role. Never carry a pending choice to another turn."""

    def __init__(self):
        self.pending: _Question | None = None
        self.revision = -1

    def interrupt(self):
        question, self.pending = self.pending, None
        if question is not None and not question.choice.done():
            question.choice.set_result(False)

    revoke = interrupt

    def session_ended(self, session):
        if self.pending is not None and self.pending.session is session:
            self.interrupt()


async def ask(turn: Turn, question: str, *, observe=None) -> bool:
    """Wait in the existing background task. A click is not an execution receipt."""
    owner = turn.owner
    manager = owner.manager
    if (not _available() or not turn.current() or not isinstance(question, str)
            or not question.strip() or len(question) > 512
            or getattr(manager, "websocket", None) is None or getattr(manager, "session", None) is None):
        return False

    inbox = owner.component("intent_confirmation") or owner.attach("intent_confirmation", _Inbox())
    if inbox.revision >= turn.revision:
        return False
    inbox.interrupt()
    card = _Question(turn, question)
    inbox.pending, inbox.revision = card, turn.revision
    # A client may see its frame before send_json finishes. Keep the same
    # question visible to sync; only answer() requires completed delivery.
    _open[card.task_id] = card
    try:
        async with asyncio.timeout_at(card.deadline):
            await card.controller.send_json(card.frame())
        remaining = card.deadline - asyncio.get_running_loop().time()
        if remaining <= 0 or inbox.pending is not card or not card.same_target():
            return False
        card.delivered = True
        card.observe = observe
        if observe is not None:
            observe("sent", card.deadline)
        await asyncio.wait((card.choice,), timeout=remaining)
        choice = card.choice.result() if card.choice.done() and inbox.pending is card else None
    except Exception:
        # An unsent or expired question cannot grant permission.
        return False
    finally:
        _open.pop(card.task_id, None)
        # Only an immediately following input can interrupt a sent question
        # and still refer to it. Do not erase the next turn's own notice.
        if (card.observe is not None and turn.revision == owner.input_revision
                and (not card.choice.done() or card.choice.result() is False)):
            card.observe(None, card.deadline)
        card.observe = None
        if inbox.pending is card:
            inbox.interrupt()
        # A delayed close names only this question, never the next one.
        with suppress(Exception):
            async with asyncio.timeout(1):
                await card.controller.send_json(card.frame(closed=True))
    if not card.same_target():
        return False
    return choice == "yes"


def _waiting(card: _Question, managers) -> bool:
    if card.choice.done() or not isinstance(managers, Mapping):
        return False
    if managers.get(card.name) is not card.turn.owner.manager:
        return False
    if not card.same_target() or card.choice.get_loop().time() >= card.deadline:
        card.choice.set_result(False)
        return False
    return True


def waiting_rows(managers) -> list[dict]:
    return [card.frame() for card in list(_open.values()) if _waiting(card, managers)]


def answer(task_id: str, payload: dict, managers) -> bool | None:
    """Consume one exact question. None means this card is still being delivered."""
    if not is_task_id(task_id) or not isinstance(payload, dict):
        return False
    card = _open.get(task_id)
    if card is None or payload.get("question_id") != card.id or not _waiting(card, managers):
        return False
    if not card.delivered:
        return None
    choice = payload.get("choice")
    extra = payload.keys() - {"question_id", "choice", "text", "note"}
    plain = all(isinstance(payload.get(k, ""), str) and not payload.get(k, "").strip()
                for k in ("text", "note"))
    affirmative = choice == "yes" and plain and not extra
    # A declined, delivered question can focus the next input. Cancellation,
    # timeout and malformed responses are never evidence of an interaction.
    decision = choice if plain and not extra and choice in ("yes", "no") else None
    card.choice.set_result(decision)
    # The next input can interrupt the close frame. Record the actual answer
    # synchronously, and never carry an affirmative or invalid answer forward.
    if card.observe is not None:
        card.observe("declined" if decision == "no" else None, card.deadline)
    # Never show a qualified or malformed Yes as accepted.
    return affirmative or choice == "no"
