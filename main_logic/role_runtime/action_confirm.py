"""One local, short-lived confirmation for a role action. No model or agent task."""

from __future__ import annotations

import asyncio
import re
from collections.abc import Awaitable, Callable, Mapping
from contextlib import nullcontext, suppress
from dataclasses import dataclass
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


@dataclass(frozen=True, slots=True, eq=False)
class _OverviewKey:
    request_id: str


@dataclass(frozen=True, slots=True)
class WindowTarget:
    """Only the originating controller can resolve this reference to a local title."""

    overview_request_id: str
    window_id: str
    window_number: int

    def matches(self, key: _OverviewKey) -> bool:
        return (
            self.overview_request_id == key.request_id
            and isinstance(self.window_id, str)
            and re.fullmatch(r"window:[0-9]{1,20}(?::[0-9]{1,20})?", self.window_id) is not None
            and type(self.window_number) is int and 1 <= self.window_number <= 80
        )


class _Overview:
    """One chance to *ask* about a window from an approved overview."""

    def __init__(self, card):
        self.key = _OverviewKey(uuid4().hex)
        self.ticket = card.ticket
        self.identity = card.identity
        self.controller = card.controller
        self.name, self.language = card.name, card.language
        self.deadline = card.deadline
        self.turn = getattr(card.manager, "_user_turn_serial", None)
        self.generation = getattr(self.identity.session, "_active_response_generation", None)

    def current(self, manager):
        return (
            self.ticket.current() and self.identity.is_current(manager) and self.controller.current(manager)
            and self.name == manager.lanlan_name and self.language == getattr(manager, "user_language", None)
            and self.turn == getattr(manager, "_user_turn_serial", None)
            and self.generation == getattr(self.identity.session, "_active_response_generation", None)
            and asyncio.get_running_loop().time() < self.deadline
        )


class _Inbox:
    """Role lifecycle hooks withdraw only the original question."""

    pending = None
    revision = -1
    overview: _Overview | None = None

    def interrupt(self):
        self.overview = None
        if self.pending is not None:
            self.pending.withdraw()

    revoke = interrupt

    def session_ended(self, session):
        if self.overview is not None and self.overview.identity.session is session:
            self.overview = None
        if self.pending is not None and self.pending.identity.session is session:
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
        from main_logic.core.session_records import SessionIdentity

        self.manager = manager = owner.manager
        self.ticket = capture(manager, "confirmation")
        self.name = manager.lanlan_name
        self.language = getattr(manager, "user_language", None)
        self.controller = controller
        self.identity = SessionIdentity.capture(manager)
        self.task_id = _PREFIX + uuid4().hex
        self.id = uuid4().hex
        self.question = question
        self.tool_arguments = tool_arguments
        self.callback = callback
        self.current = current
        self.overview: _Overview | None = None
        self.window: WindowTarget | None = None
        self.loop = asyncio.get_running_loop()
        self.deadline = self.loop.time() + CARD_SECONDS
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
                and self.identity.is_current(mgr) and mgr.lanlan_name == self.name
                and getattr(mgr, "user_language", None) == self.language
                and (self.overview is None or self.overview.current(mgr))
                and self.current() is True
            )
        except Exception:
            return False

    def valid(self) -> bool:
        """Recheck target and deadline after the UI closed. This does not imply consent."""
        return self.loop.time() < self.deadline and self.same_target()

    def frame(self, *, closed=False, direct=False):
        frame = WsEventType.NEKOPOWER_QUESTION.frame(
            task_id=self.task_id,
            question_id=self.id,
            title=self.name,
            lanlan_name=self.name,
            question=None if closed or self.window is not None else {
                "id": self.id, "kind": "confirmation", "title_key": "common.confirm",
                "question": self.question,
                **({"category": "tool_arguments"} if self.tool_arguments else {}),
            },
        )
        if direct:
            frame["action_scope"] = self.controller.scope
            if self.window is not None:
                # Old clients see only a dismissal. No title or replayable
                # prompt goes to the ordinary card list, history or mirrors.
                frame["window_confirmation"] = {
                    "question": self.question,
                    "overview_request_id": self.window.overview_request_id,
                    "window_id": self.window.window_id,
                    "window_number": self.window.window_number,
                    "expires_in_ms": max(0, int((self.deadline - self.loop.time()) * 1000)),
                }
        return frame

    def close(self):
        _open.pop(self.task_id, None)
        self.closed.set()

    def withdraw(self):
        # A cancelled send may never enter display() or run its finally.
        if self.inbox.pending is self:
            self.inbox.pending = None
        self.ticket.finish("withdrawn")
        self.close()
        if self.approval is not None and not self.approval.done():
            self.approval.set_result(False)
        if not self.delivered:
            self.job.cancel()

    async def display(self, on_unavailable):
        # A stalled event loop can first run this task after the deadline.
        # timeout_at alone only cancels on the next yield, after a possible send.
        attempted = _pending(self)
        try:
            if not attempted:
                return
            async with asyncio.timeout_at(self.deadline):
                # Only a direct frame can seed a desktop view. List results,
                # history and close events never carry a grant.
                await self.controller.socket.send_json(self.frame(direct=True))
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
            if attempted:
                with suppress(Exception):
                    async with asyncio.timeout(1):
                        await self.controller.socket.send_json(self.frame(closed=True))
            if self.inbox.pending is self:
                self.inbox.pending = None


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
    _window: tuple[_OverviewKey, WindowTarget] | None = None,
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
    if _window is not None:
        key, target = _window
        inbox = owner.component("action_confirmation")
        source = inbox.overview if inbox else None
        if tool_arguments or source is None or source.key is not key or not target.matches(key):
            return False
        card.overview = source
        card.window = target
        card.deadline = min(card.deadline, source.deadline)
    elif offered_this_turn(owner):
        return False
    if card.ticket.owner is not owner or not card.same_target():
        return False
    inbox = owner.component("action_confirmation") or owner.attach("action_confirmation", _Inbox())
    inbox.interrupt()
    card.inbox = inbox
    inbox.pending, inbox.revision = card, owner.input_revision
    _open[card.task_id] = card
    card.job = asyncio.create_task(card.display(on_unavailable))
    return True


async def offer_and_wait(
    owner, question, callback, *, current, controller, tool_arguments=True,
    on_overview_approved: Callable[[_OverviewKey], None] | None = None,
    window_after: _OverviewKey | None = None, window_target: WindowTarget | None = None,
    on_card_ready: Callable[[Callable[[], bool]], None] | None = None,
) -> bool:
    """Return whether a confirmation was delivered, never whether it ran.

    The caller owns both execution and its receipt. Closing the card does
    not imply consent: only answer() can release the original task to run.
    Only screen inspection can carry a one-use key on a successful overview
    snapshot. A window from that snapshot needs its own independent click.
    """
    if on_overview_approved is not None and (tool_arguments or window_after is not None):
        return False
    window = None
    if window_after is not None or window_target is not None:
        if window_after is None or not isinstance(window_target, WindowTarget):
            return False
        window = (window_after, window_target)
    if not offer(owner, question, callback, current=current, controller=controller,
                 tool_arguments=tool_arguments, _window=window):
        return False
    card = owner.component("action_confirmation").pending
    overview = _Overview(card) if on_overview_approved is not None else None
    outcome = card.outcome = card.loop.create_future()
    try:
        if on_card_ready is not None:
            on_card_ready(card.valid)
        # Offline cancellation retires a generation but deliberately leaves its
        # task alive to finish history. Realtime already cancels the tool task.
        watch = getattr(card.identity.session, "watch_tool_wait", None)
        with watch(card.withdraw) if watch is not None else nullcontext():
            await card.closed.wait()
            if card.approval is None or not await card.approval:
                return card.delivered
        # Execute in the original tool task, never in the answer route.
        if not card.valid():
            outcome.set_result("not_taken")
            return card.delivered
        result = await _execute(card)
        if (result == "pending" and overview is not None and on_overview_approved is not None and card.valid()
                and overview.current(card.manager)):
            card.inbox.overview = overview
            on_overview_approved(overview.key)
        outcome.set_result(result)
        return card.delivered
    finally:
        if not card.closed.is_set():
            card.withdraw()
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
    return not card.closed.is_set() and card.valid()


def pending(owner) -> bool:
    """Is the original question still awaiting an answer on this turn?"""
    inbox = owner.component("action_confirmation")
    card = inbox.pending if inbox else None
    return card is not None and _pending(card)


def _waiting(card: _Question, managers) -> bool:
    if not isinstance(managers, Mapping) or managers.get(card.name) is not card.manager or not _pending(card):
        card.withdraw()
        return False
    return not card.closed.is_set()


def waiting_rows(managers, *, action_scope: str) -> list[dict]:
    # Include a frame still being written. Otherwise reconnect sync closes a
    # question already visible to the page before its write completes.
    return [card.frame() for card in list(_open.values())
            if card.controller.scope == action_scope and _waiting(card, managers) and card.window is None]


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
    allowed = {"question_id", "choice", "text", "note"}
    if card.window is not None:
        if payload.get("window_id") != card.window.window_id:
            return "not_taken"
        allowed.add("window_id")
    if (payload.keys() - allowed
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
        if managers.get(card.name) is not card.manager or not card.valid():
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
