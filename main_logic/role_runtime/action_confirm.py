"""One local, short-lived confirmation for a role action. No model or agent task."""

from __future__ import annotations

import asyncio
from collections.abc import Awaitable, Callable, Mapping
from contextlib import suppress
from typing import Literal
from uuid import uuid4
from weakref import WeakValueDictionary

from config.ws_events import WsEventType
from main_logic.activity.system_signals import is_remote_backend_deployment

from .actions import capture

_PREFIX = "role-action:"
CARD_SECONDS = 60.0
# Local rendering limits, including the source, tool name and complete JSON.
# Never show a prefix and execute a longer operation.
_TOOL_QUESTION_CHARS = 4096


def is_task_id(value: object) -> bool:
    return isinstance(value, str) and value.startswith(_PREFIX)


class _Inbox:
    """Role lifecycle hooks withdraw only the original question."""

    pending = None
    revision = -1

    def interrupt(self):
        card, self.pending = self.pending, None
        if card is not None:
            card.ticket.finish("withdrawn")
            card.close()
            if not card.delivered:
                card.job.cancel()

    revoke = interrupt

    def session_ended(self, session):
        if self.pending is not None and self.pending.session is session:
            self.interrupt()


def _scope(controller) -> str:
    value = getattr(controller, "_neko_action_scope", None)
    return value if isinstance(value, str) else ""


class Controller:
    """One grant shared by a question and its deferred writer, independent of the UI lifetime."""

    def __init__(self, manager):
        self.socket = getattr(manager, "websocket", None)
        self.scope = _scope(self.socket)

    def current(self, manager) -> bool:
        return (bool(self.scope) and getattr(manager, "websocket", None) is self.socket
                and self.scope == _scope(self.socket))


class _Question:
    def __init__(self, owner, question, callback, current, controller, tool_arguments):
        self.manager = manager = owner.manager
        self.ticket = capture(manager, "confirmation")
        self.name = manager.lanlan_name
        self.language = getattr(manager, "user_language", None)
        self.controller = controller
        self.session = manager.session
        self.task_id = _PREFIX + uuid4().hex
        self.id = uuid4().hex
        self.question = question
        self.tool_arguments = tool_arguments
        self.callback = callback
        self.current = current
        self.deadline = asyncio.get_running_loop().time() + CARD_SECONDS
        self.closed = asyncio.Event()
        # Only a tool with an existing background owner needs a rendezvous.
        self.approval: asyncio.Future[bool] | None = None
        self.outcome: asyncio.Future[str] | None = None
        self.delivered = False

    def same_target(self) -> bool:
        mgr = self.manager
        try:
            return (
                self.ticket.current() and not is_remote_backend_deployment()
                and self.controller.current(mgr)
                and getattr(mgr, "session", None) is self.session and mgr.lanlan_name == self.name
                and getattr(mgr, "user_language", None) == self.language
                and self.current() is True
            )
        except Exception:
            return False

    def frame(self, *, closed=False):
        return WsEventType.NEKOPOWER_QUESTION.frame(
            task_id=self.task_id,
            question_id=self.id,
            title=self.name,
            lanlan_name=self.name,
            question=None if closed else {
                "id": self.id, "kind": "confirmation", "title_key": "common.confirm",
                "question": self.question,
                **({"category": "tool_arguments"} if self.tool_arguments else {}),
            },
        )

    def close(self):
        _open.pop(self.task_id, None)
        self.closed.set()

    async def display(self, inbox, on_unavailable):
        try:
            if self.closed.is_set() or not self.same_target():
                return
            async with asyncio.timeout_at(self.deadline):
                # Only a direct frame can seed a desktop view. List results,
                # history and close events never carry a grant.
                await self.controller.socket.send_json({**self.frame(), "action_scope": self.controller.scope})
                if self.same_target():
                    self.delivered = True
                    await self.closed.wait()
        except Exception:
            # On initial send failure the caller may show local instructions,
            # never execute. An interrupted or expired offer stays silent.
            failed = not self.delivered and not self.closed.is_set()
            self.close()
            if (failed and on_unavailable and asyncio.get_running_loop().time() < self.deadline
                    and self.same_target()):
                with suppress(Exception):
                    await on_unavailable()
        finally:
            self.close()
            with suppress(Exception):
                async with asyncio.timeout(1):
                    await self.controller.socket.send_json(self.frame(closed=True))
            if inbox.pending is self:
                inbox.pending = None


_open: WeakValueDictionary[str, _Question] = WeakValueDictionary()


def offered_this_turn(owner) -> bool:
    """The role's single question slot stays used after a click or timeout."""
    inbox = owner.component("action_confirmation")
    return inbox is not None and inbox.revision >= owner.input_revision


def offer(
    owner, question: str, callback: Callable[[], Awaitable[bool | Literal["pending"]]], *, current: Callable[[], bool],
    on_unavailable: Callable[[], Awaitable[None]] | None = None,
    controller: Controller | None = None,
    tool_arguments: bool = False,
) -> bool:
    """Queue a localized question without waiting on the input path.

    Bind the exact operation and arguments in callback. The domain checks its
    target in current(), rechecks after any await before committing, and owns
    the execution receipt. True here means queued, never applied.
    """
    if (not owner.current() or not isinstance(question, str) or not question.strip()
            or len(question) > (_TOOL_QUESTION_CHARS if tool_arguments else 512)
            or getattr(owner.manager, "websocket", None) is None
            or getattr(owner.manager, "session", None) is None):
        return False
    card = _Question(owner, question, callback, current, controller or Controller(owner.manager), tool_arguments)
    if card.ticket.owner is not owner or not card.same_target():
        return False
    if offered_this_turn(owner):
        return False
    inbox = owner.component("action_confirmation") or owner.attach("action_confirmation", _Inbox())
    inbox.interrupt()
    inbox.pending, inbox.revision = card, owner.input_revision
    _open[card.task_id] = card
    card.job = asyncio.create_task(card.display(inbox, on_unavailable))
    return True


async def offer_and_wait(owner, question, callback, *, current, controller) -> bool:
    """Return whether a confirmation was delivered, never whether it ran.

    The caller owns both execution and its receipt. Closing the card does
    not imply consent: only answer() can release the original task to run.
    """
    if not offer(owner, question, callback, current=current, controller=controller, tool_arguments=True):
        return False
    card = owner.component("action_confirmation").pending
    outcome = card.outcome = asyncio.get_running_loop().create_future()
    try:
        await card.closed.wait()
        if card.approval is None or not await card.approval:
            return card.delivered
        # Run inside the original realtime tool task. A stop, new input or
        # disconnect cancels its await all the way into a cooperative handler.
        if outcome.get_loop().time() >= card.deadline or not card.same_target():
            outcome.set_result("not_taken")
            return card.delivered
        outcome.set_result(await _execute(card))
        return card.delivered
    finally:
        card.close()
        if not outcome.done():
            outcome.set_result("unknown")


async def _execute(card: _Question) -> str:
    try:
        result = await card.callback()
        if result == "pending":
            return "pending"
        return "applied" if result is True else "not_taken"
    except Exception:
        # An exception can follow a write. Never claim success or retry.
        return "unknown"


def _pending(card: _Question) -> bool:
    return (not card.closed.is_set() and card.job.get_loop().time() < card.deadline
            and card.same_target())


def pending(owner) -> bool:
    """Is the original question still awaiting an answer on this turn?"""
    inbox = owner.component("action_confirmation")
    card = inbox.pending if inbox else None
    return card is not None and _pending(card)


def _waiting(card: _Question, managers) -> bool:
    if not isinstance(managers, Mapping) or managers.get(card.name) is not card.manager or not _pending(card):
        card.close()
        return False
    return not card.closed.is_set()


def waiting_rows(managers, *, action_scope: str) -> list[dict]:
    # Include a frame still being written. Otherwise reconnect sync closes a
    # question already visible to the page before its write completes.
    return [card.frame() for card in list(_open.values())
            if card.controller.scope == action_scope and _waiting(card, managers)]


async def answer(task_id: str, payload: dict, managers, *, action_scope: str) -> str:
    """Take the exact click once. No request text, arguments or retargeting."""
    card = _open.get(task_id)
    if (card is None or card.controller.scope != action_scope
            or payload.get("question_id") != card.id or not _waiting(card, managers)):
        return "not_taken"
    if not card.delivered:
        return "approval_conflict"
    card.close()
    choice = payload.get("choice")
    if (payload.keys() - {"question_id", "choice", "text", "note"}
            or any(payload.get(key, "") != "" for key in ("text", "note"))
            or choice not in ("yes", "no")):
        return "not_taken"
    if choice == "no":
        return "declined"
    # Install the approval before yielding to the owner woken by close().
    if card.outcome is not None:
        card.approval = asyncio.get_running_loop().create_future()
    try:
        await card.job
        # The close frame may have taken the rest of the confirmation window.
        if (card.job.get_loop().time() >= card.deadline
                or managers.get(card.name) is not card.manager or not card.same_target()):
            return "not_taken"
        if card.approval is None:
            return await _execute(card)
        if card.approval.done() or card.outcome is None or card.outcome.done():
            return "not_taken"
        card.approval.set_result(True)
        return await asyncio.shield(card.outcome)
    finally:
        if card.approval is not None and not card.approval.done():
            card.approval.set_result(False)
