# -*- coding: utf-8 -*-
# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Asking the user to let her switch NekoPower on: the card, its answer, the refusal cooldown.

With the NekoPower master switch off she has the ``enable_nekopower`` tool
(``main_logic/core/tool_calling.py``). Calling it puts a NekoPower question card
in the chat: the same card a task agent asks with, so the compact chat and the
badge of the minimized ball show it as they show those. Its task id starts with
``TASK_ID_PREFIX``; the main server's ``/api/agent/questions`` and
``/api/agent/commissions/{id}/answer`` handle such ids here instead of passing
them to the agent process.

Rules (owner, 2026-11-27):
- Only a click on "no" counts as a refusal. Two in a row and she may not ask
  again for ``COOLDOWN_SECONDS``: the tool fails at once meanwhile. An accepted
  "yes" starts the count again, even if the switch itself later fails.
- A declined card cannot be offered again on that same registered user input,
  including tool continuations. A fallback serial alone identifies no input.
- A displayed card belongs to the conversation. Reconnecting the same client
  neither withdraws it nor extends its deadline.
- A card nobody answers is withdrawn after ``CARD_SECONDS``; that is no refusal.
- Words typed instead of a click are no refusal either; she is told them.
- While a card waits, the tool fails at once instead of putting up another.

Kept in memory, per character: a restart forgets it all.
"""

from __future__ import annotations

import asyncio
import time
import uuid
from contextvars import ContextVar
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Dict, List, Optional, Tuple

from config.prompts.prompts_nekopower_enable import NEKOPOWER_NAME
from config.prompts.prompts_sys import _loc
from config.ws_events import WsEventType
from main_logic.role_runtime import actions

if TYPE_CHECKING:
    from main_logic.core.session_records import SessionIdentity
    from main_logic.tool_calling import ToolInputKey
    from main_logic.toolkit.turn_check import RegisteredUserTurn

_ENABLE_CARD_TITLE_KEY = "agent.ask.enableNekoPowerTitle"
_ENABLE_CARD_QUESTION_KEY = "agent.ask.enableNekoPowerQuestion"
_ENABLE_CARD_TITLE_FALLBACK = "Switch NekoPower on"
_ENABLE_CARD_QUESTION_FALLBACK = "{name} wants to switch NekoPower on to do things on the computer for you. Do you agree?"

TASK_ID_PREFIX = "nekopower-enable:"
REFUSALS_TO_COOL_DOWN = 2
COOLDOWN_SECONDS = 5 * 60
CARD_SECONDS = 2 * 60
# How long the report waits for the session renewal (renew_session_now waits 60 s itself).
RENEWAL_WAIT_SECONDS = 90

# What a card's answer comes to.
ACCEPTED = "accepted"
DECLINED = "declined"
# Internal result for an applied refusal whose note could not be passed on.
DECLINED_NOTE_LOST = "declined_note_lost"
WORDS = "words"
STALE = "stale"
EXPIRED = "expired"

# What asking comes to.
ASKED = "asked"
WAITING = "waiting"
COOLING_DOWN = "cooling_down"


def _role(manager, action: actions.Ticket) -> tuple[str | None, str | None]:
    # An attached role already checks its UID through the action. Legacy
    # managers still need that check when a character is replaced in place.
    from main_logic.role_runtime.window import unique_uid

    name = getattr(manager, "lanlan_name", None)
    uid = unique_uid(getattr(manager, "character_basic_config", None), name) if action.owner is None else None
    return name, uid


def _enable_turn(manager, speech_id=None) -> RegisteredUserTurn | None:
    from main_logic.toolkit.turn_check import registered_user_turn

    turn = registered_user_turn(manager, speech_id)
    # A native tool may precede the new transcript's admission and speech
    # ID rotation. The old input still owns that ID for transcript handoff,
    # but its refusal does not belong to the new tool scope.
    if turn is not None and turn.voice_scope is not None:
        pending = getattr(manager.session, "has_pending_voice_input_after", None)
        if pending is not None and pending(turn.voice_scope):
            return None
    return turn


@dataclass(frozen=True, slots=True)
class _EnableCall:
    """The connection owns the offer. Once displayed, the conversation owns the card."""

    manager: object
    role: tuple[str | None, str | None]
    session: SessionIdentity
    action: actions.Ticket
    turn: RegisteredUserTurn | None
    tool_key: ToolInputKey | None

    def _same_target(self, *, first_display: bool = False) -> bool:
        matches = self.session.is_current if first_display else self.session.same_session
        return matches(self.manager) and self.role == _role(self.manager, self.action)

    def can_offer(self, manager) -> bool:
        """Only first display requires the original connection and input."""
        return (
            manager is self.manager and self._same_target(first_display=True) and self.action.allowed()
            and (self.turn is None or _enable_turn(manager) is self.turn)
        )

    def current(self) -> bool:
        return self._same_target() and self.action.current()

    def claim(self, key: str) -> bool:
        """Commit the yes only after the router rechecks the manager and card revision."""
        if not self._same_target() or not self.action.claim(key):
            return False
        _state(self.role[0] or "").refusals = 0
        return True

    def finish(self, outcome: str) -> None:
        self.action.finish(outcome)


enable_call: ContextVar[_EnableCall | None] = ContextVar("enable_call", default=None)


def capture_call(manager, session, call) -> _EnableCall:
    """Capture before dispatch yields. Direct, unowned requests have no turn evidence."""
    from main_logic.core.session_records import SessionIdentity

    turn = key = None
    if call is not None:
        sid = (
            getattr(call.reply_owner, "speech_id", "") if call.reply_owner is not None
            else call.provider_meta.get("submitted_speech_id")
        )
        turn = _enable_turn(manager, sid)
        if turn is not None:
            key = turn.tool_key
        elif sid is None and call.reply_owner is None and session is getattr(manager, "session", None):
            from main_logic.omni_realtime_client import TranscriptRotation
            from main_logic.toolkit.turn_check import tool_input_key

            # Before the transcript is admitted we can veto a duplicate,
            # but have no proof of acceptance or permission to execute.
            pending = TranscriptRotation.pending(session)
            if pending is not None and manager._toolkit_turn_owner(manager.current_speech_id) == "user":
                key = tool_input_key(manager, pending)
    identity = SessionIdentity.capture(manager, session)
    action = actions.capture(manager, "enable_nekopower", scope="session")
    return _EnableCall(manager, _role(manager, action), identity, action, turn, key)


@dataclass
class _Card:
    lanlan_name: str
    revision: int
    question_id: str
    title: str
    title_key: str
    question: Dict[str, Any]
    at: float
    ticket: _EnableCall | None
    done: asyncio.Event = field(default_factory=asyncio.Event)
    expiry: str | None = None

    def frame(self) -> Dict[str, Any]:
        return WsEventType.NEKOPOWER_QUESTION.frame(
            task_id=task_id_for(self.lanlan_name),
            title=self.title,
            title_key=self.title_key,
            route=None,
            lanlan_name=self.lanlan_name,
            question=dict(self.question),
            question_id=self.question_id,
        )

    async def wait_for_expiry(self) -> bool:
        """The original timer also owns dismissal when a lookup notices expiry first."""
        try:
            async with asyncio.timeout(self.at + CARD_SECONDS - time.time()):
                await self.done.wait()
        except TimeoutError:
            state = _state(self.lanlan_name)
            if state.card is self:
                state.remove(expiry=EXPIRED)
        return self.expiry is not None

    def can_report_expiry(self) -> bool:
        return (self.expiry == EXPIRED and self.ticket is not None and self.ticket.current()
                and self.revision == revision(self.lanlan_name))


@dataclass
class _State:
    refusals: int = 0
    cooldown_until: float = 0.0
    card: Optional[_Card] = None
    revision: int = 0

    def remove(self, *, expiry: str | None = None) -> None:
        """Detach once. A click or panel switch closes its own display without the timer."""
        card, self.card = self.card, None
        if card is not None:
            card.expiry = expiry
            card.done.set()


_states: Dict[str, _State] = {}


def _now(now: Optional[float]) -> float:
    return time.time() if now is None else float(now)


def _state(character_name: str) -> _State:
    return _states.setdefault(character_name or "", _State())


def task_id_for(character_name: str) -> str:
    """The task id of a character's card."""
    return TASK_ID_PREFIX + (character_name or "")


def is_task_id(task_id: Any) -> bool:
    return isinstance(task_id, str) and task_id.startswith(TASK_ID_PREFIX)


def character_of(task_id: str) -> str:
    return task_id[len(TASK_ID_PREFIX):] if is_task_id(task_id) else ""


def cooling_down(character_name: str, *, now: Optional[float] = None) -> bool:
    state = _state(character_name)
    if state.cooldown_until and _now(now) >= state.cooldown_until:
        state.cooldown_until = 0.0
    return bool(state.cooldown_until)


def cooldown_minutes_left(character_name: str, *, now: Optional[float] = None) -> int:
    """Whole minutes, rounded up, until she may ask again (0 when she may)."""
    if not cooling_down(character_name, now=now):
        return 0
    left = _state(character_name).cooldown_until - _now(now)
    return max(1, int(-(-left // 60)))


def _waiting(character_name: str, *, now: Optional[float] = None) -> _Card | None:
    state = _state(character_name)
    card = state.card
    if card and card.ticket and not card.ticket.current():
        state.remove(expiry=STALE)
    elif card and _now(now) >= card.at + CARD_SECONDS:
        state.remove(expiry=EXPIRED)
    return state.card


def revision(character_name: str) -> int:
    return _state(character_name).revision


def supersede(character_name: str | None = None) -> list[tuple[str, str]]:
    """Invalidate even a yes whose card is already closing on the page.

    The agent process has one master switch. Local flag sync affects only its
    own manager. Neither counts as a refusal or resets a character's cooldown.
    """
    closed = []
    for name, state in _states.items():
        if character_name is None or name == character_name:
            state.revision += 1
            if state.card:
                closed.append((name, state.card.question_id))
                state.remove()
    return closed


def waiting_card(character_name: str) -> Optional[str]:
    """The question id of the card that waits for the user, if one does."""
    card = _waiting(character_name)
    return card.question_id if card else None


def ask(
    character_name: str, *, lang: str, name: str, now: Optional[float] = None, manager=None,
) -> Tuple[str, Optional[str]]:
    """Offer at most one card to the current session, without enabling anything."""
    if cooling_down(character_name, now=now):
        return COOLING_DOWN, None
    state = _state(character_name)
    card = _waiting(character_name, now=now)
    if card and (card.ticket is None or card.ticket.manager is manager):
        return WAITING, None
    ticket = None
    if manager is not None:
        ticket = enable_call.get() or capture_call(manager, None, None)
        if not ticket.can_offer(manager):
            return STALE, None
        if ticket.tool_key is not None and ticket.tool_key.enable_declined:
            return DECLINED, None
    if card is not None:
        # A replacement manager must also retire the old manager's display.
        state.remove(expiry=STALE)
    state.revision += 1
    del lang
    question_id = "enable-" + uuid.uuid4().hex[:12]
    safe_name = name or ""
    state.card = _Card(
        lanlan_name=character_name,
        revision=state.revision,
        question_id=question_id,
        title=_ENABLE_CARD_TITLE_FALLBACK,
        title_key=_ENABLE_CARD_TITLE_KEY,
        question={
            "id": question_id,
            "kind": "confirmation",
            "title_key": _ENABLE_CARD_TITLE_KEY,
            "question": _ENABLE_CARD_QUESTION_FALLBACK.format(name=safe_name),
            "question_key": _ENABLE_CARD_QUESTION_KEY,
            "question_params": {"name": safe_name},
        },
        at=_now(now),
        ticket=ticket,
    )
    return ASKED, question_id


def answer(
    character_name: str,
    question_id: str,
    *,
    choice: str = "",
    text: str = "",
    now: Optional[float] = None,
    manager=None,
) -> str:
    """Take the user's answer to the card ``question_id``: ACCEPTED, DECLINED, WORDS or STALE.

    The id must be the card's own: an answer that names no card answers none.
    """
    state = _state(character_name)
    card = _waiting(character_name, now=now)
    if not card or question_id != card.question_id or (card.ticket is not None and card.ticket.manager is not manager):
        return STALE
    if choice == "yes":
        outcome = ACCEPTED
        # Unbound cards have no later claim. A bound card can still be
        # superseded during the await that closes it on the page.
        if card.ticket is None:
            state.refusals = 0
    elif choice == "no":
        outcome = DECLINED
        # A second call can arrive while the page is closing. Mark the
        # input that asked, even if the user has since started a new one.
        if card.ticket is not None and card.ticket.tool_key is not None:
            card.ticket.tool_key.enable_declined = True
        state.refusals += 1
        if state.refusals >= REFUSALS_TO_COOL_DOWN:
            state.cooldown_until = _now(now) + COOLDOWN_SECONDS
            state.refusals = 0
    elif (text or "").strip():
        outcome = WORDS
    else:
        return STALE
    state.remove()
    return outcome


def confirmation(character_name: str, question_id: str) -> _Card | None:
    """Capture the original card before yielding to the page."""
    card = _waiting(character_name)
    return card if card and card.question_id == question_id else None


def confirmation_ticket(character_name: str, question_id: str) -> _EnableCall | None:
    """Hold the original ticket across the await that removes a clicked card."""
    card = confirmation(character_name, question_id)
    return card.ticket if card else None


def withdraw(character_name: str, question_id: Optional[str] = None) -> Optional[str]:
    """Take the card down after a send failure or switch change, returning its question id."""
    state = _state(character_name)
    card = state.card
    if card is None or (question_id and question_id != card.question_id):
        return None
    state.remove()
    return card.question_id


def card_frame(character_name: str) -> Optional[Dict[str, Any]]:
    """The ``nekopower_question`` frame that shows the waiting card on the page."""
    card = _waiting(character_name)
    if card is None:
        return None
    return card.frame()


def closed_frame(character_name: str, question_id: str) -> Dict[str, Any]:
    """The frame that takes a card down on the page."""
    return WsEventType.NEKOPOWER_QUESTION.frame(
        task_id=task_id_for(character_name),
        title="",
        route=None,
        lanlan_name=character_name,
        question=None,
        question_id=question_id,
    )


def waiting_rows() -> List[Dict[str, Any]]:
    """The cards that wait, as ``/api/agent/questions`` lists questions."""
    rows = []
    for character_name, state in _states.items():
        if _waiting(character_name) is None:
            continue
        rows.append({
            "task_id": task_id_for(character_name),
            "title": state.card.title,
            "title_key": state.card.title_key,
            "lanlan_name": character_name,
            "route": None,
            "question": dict(state.card.question),
        })
    return rows


def report(character_name: str, text: str, *, lang: str) -> Dict[str, Any]:
    """A report she is to answer, as a proactive callback (``submit_proactive_callback``)."""
    return {
        "event": "agent_task_callback",
        "origin": "event",
        "task_id": task_id_for(character_name),
        "channel": "nekopower_enable",
        "status": "completed",
        "success": True,
        "summary": text,
        "detail": "",
        "source_kind": "unknown",
        "source_name": _loc(NEKOPOWER_NAME, lang),
        "delivery_mode": "proactive",
        "coalesce_key": task_id_for(character_name),
        "timestamp": "",
        "metadata": {"context_type": "nekopower_enable", "lang": lang},
        "context_type": "nekopower_enable",
    }


def reset_for_tests() -> None:
    _states.clear()
