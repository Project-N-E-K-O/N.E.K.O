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

"""What follows a turn the post-turn judge put in the ``builtin`` scope.

``builtin`` means something she can do herself through the toolkit. Such a
verdict is never dispatched to an agent; it comes back here, from the agent
process (NekoPower on, ``builtin_turn_check`` event) or from the in-process
check (NekoPower off, behind the zero-token keyword gate), and is held
against the toolkit calls of the turn it judged:

* ``unable`` (she said she cannot) and no toolkit call: she is reminded that
  she can, and woken to do it (``can_do``);
* ``promised`` (she agreed) and no toolkit call: she is woken to call it now
  (``not_called``);
* ``claimed_done`` (she said it is done) and no call of that turn acted:
  she is woken to do it or to say it was not done (``not_done``).

A turn she called the toolkit in is not handed over at all: main_server
sends the user turn's serial only for a turn without any toolkit call (one
refused, invalid or still running when the turn closed counts as a call,
as each is recorded when it arrives), and nothing is followed up without
the serial. So in practice the follow-up follows the verdict alone; the
turn's calls are checked again here only as a guard. Nothing follows once
the user said something new (``_user_turn_serial`` moved on) or the check
is older than ``TOOLKIT_TURN_CHECK_TTL_SECONDS``; a notice still queued
then is dropped at delivery (``notice_is_current``, and its own deadline).

The follow-up wakes her in a turn she starts herself, where the toolkit
normally refuses calls. Queuing one issues a grant that is bound to the turn
that delivers the notice (``bind_grant``): only that turn may use the
toolkit, once it acts, while the user has said nothing new and within the
same TTL (``grant_allows``). Another turn she starts (a greeting, an
unrelated report) is still refused, and so is a turn whose text lost the
notice to the length cap. A text turn's grant is unbound when that turn
closes (a retry of the same notice may bind it again); a realtime inject's
lasts across the continuation that answers a tool call
(``release_grant_after_turn``) and ends when another proactive turn is sent
in voice (``end_inject_grant``). A notice carried into a new session by
a hot swap (``prime_context``) is not bound to any turn: she is told, and a
call from that turn is refused as any other turn she starts.

Nothing here writes what she or the user said to the log; the notice carries
no words of the turn either, as she has the conversation in front of her.
"""

from __future__ import annotations

import inspect
import time
from typing import Any, Callable, Optional
from weakref import ref

from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY
from main_logic.tool_calling import ToolInputKey
from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

FOLLOWUP_VERDICTS = ("unable", "promised", "claimed_done")
_NOTICE_PRIORITY = 10
# Outcomes with which an acting action reached a final answer.
_DEFINITIVE_ACTING = frozenset({"handed_to_player", "not_found", "stopped", "nothing_playing"})
# Status of a call recorded on arrival that had not finished when its turn
# closed (a realtime turn may close while its tool call still runs).
PENDING = "pending"
# Status of a call refused because it came from a turn she started without a
# grant: it is no call of the user's turn and is left out of its record.
NOT_COUNTED = "not_user_turn"
# Status of a call cancelled (or failed) before its handler recorded what it
# did: called, but it did not act.
INTERRUPTED = "interrupted"


class ToolkitCall(list):
    """``[choice, status]`` of one toolkit call, with the user turn it belongs to.

    Replies of different user turns share one record while they overlap (an
    overtaken reply ending after the newer one started calling), so each
    call keeps the serial of its own user turn from its arrival on.
    """

    __slots__ = ("user_turn_serial",)

    def __init__(self, choice: str, status: str, user_turn_serial: Any = None):
        super().__init__((choice, status))
        self.user_turn_serial = user_turn_serial


def call_serial(entry: Any) -> Any:
    """The user turn serial a recorded call belongs to (None when it was not noted)."""
    return getattr(entry, "user_turn_serial", None)


def _counts_choice(choice: Any) -> bool:
    """Whether a recorded toolkit choice counts for the builtin post-turn check."""
    if not isinstance(choice, str) or "." not in choice:
        return True
    from main_logic.toolkit import registry

    return registry.component_counts_for_turn_check(choice.split(".", 1)[0])


def counted_calls(outcomes: Any, user_turn_serial: Any = None) -> list:
    """The calls of a turn's record that count for its post-turn check.

    With ``user_turn_serial``, only the calls of that user turn (and calls
    recorded without a serial). Pure lookup components whose
    ``counts_for_turn_check`` is False (such as ``screen``) are excluded so
    reading the screen never suppresses follow-up checks for acting toolkit
    capabilities.
    """
    return [
        entry for entry in (outcomes or ())
        if isinstance(entry, (list, tuple)) and len(entry) == 2 and entry[1] != NOT_COUNTED
        and _counts_choice(entry[0])
        and (user_turn_serial is None or call_serial(entry) in (None, user_turn_serial))
    ]


def _input_scope(mgr: Any) -> tuple:
    from utils.config_manager.reserved_schema import get_character_uid

    name = getattr(mgr, "lanlan_name", None)
    profiles = getattr(mgr, "character_basic_config", None)
    profile = profiles.get(name) if isinstance(profiles, dict) else None
    return (
        name, get_character_uid(profile) if isinstance(profile, dict) else None,
        getattr(mgr, "_reload_generation", 0),
    )


def tool_input_key(mgr: Any, rotation) -> ToolInputKey:
    """Share an early receipt only within one role and provider lifetime."""
    if rotation is None:
        return ToolInputKey()
    client = rotation.client
    owner = (
        _input_scope(mgr), getattr(mgr, "_session_generation", None),
        getattr(client, "_connection_generation", None),
    )
    key = rotation.tool_key
    if key.owner is None:
        key.owner = owner
    elif key.owner != owner:
        key = rotation.tool_key = ToolInputKey(owner)
    return key


class RegisteredUserTurn:
    """One real input, never manufactured by the accounting fallback below."""

    def __init__(self, mgr: Any, sid: str, rotation=None):
        from main_logic.core.session_records import SessionIdentity

        # As for AttachmentRequest, do not retain the previous provider.
        identity = SessionIdentity.capture(mgr)
        try:
            self.session = ref(identity.session)
        except TypeError:
            self.session = lambda: identity.session
        self.generation = identity.generation
        self.connection_generation = identity.connection_generation
        self.scope = _input_scope(mgr)
        self.serial = mgr._user_turn_serial
        self.voice_scope = None
        self.ids = {sid}
        self.tool_key = tool_input_key(mgr, rotation)

    @property
    def enable_declined(self) -> bool:
        return self.tool_key.enable_declined

    @enable_declined.setter
    def enable_declined(self, value: bool) -> None:
        self.tool_key.enable_declined = value

    def _current(self, mgr: Any, sid: str) -> bool:
        from main_logic.core.session_records import SessionIdentity

        identity = SessionIdentity(self.session(), self.generation, self.connection_generation)
        return (
            identity.session is not None and identity.is_current(mgr) and self.scope == _input_scope(mgr)
            and self.serial == mgr._user_turn_serial and sid in self.ids
        )

    def owns(self, mgr: Any, sid: str) -> bool:
        table = getattr(mgr, "_user_turn_serial_by_speech_id", None)
        owner = getattr(mgr, "_toolkit_turn_owner", None)
        return (
            isinstance(table, dict) and table.get(sid) == self.serial and self._current(mgr, sid)
            and callable(owner) and owner(sid) == "user"
        )

    def bind_reply(self, mgr: Any, previous: str, current: str, *, voice_scope: int) -> None:
        """Bind this callback's registration without relabeling an earlier reply."""
        if not self._current(mgr, previous) or mgr._toolkit_turn_owner(current) != "user":
            return
        self.voice_scope = voice_scope
        if mgr._registered_user_turn is self:
            carry_user_turn_serial(mgr, previous, current)
        elif mgr._registered_user_turn is None:
            # A previous reply (including a greeting) keeps its owner.
            # Only the new ID may receive this registration.
            table = mgr._user_turn_serial_by_speech_id
            table[current] = self.serial
            while len(table) > 32:
                table.pop(next(iter(table)))
            self.ids = {current}
            mgr._registered_user_turn = self


def input_for_reply(mgr: Any, sid: str) -> RegisteredUserTurn | None:
    """Resolve the same accepted utterance whether a tool or speech arrives first."""
    turn = getattr(mgr, "_registered_user_turn", None)
    if not isinstance(turn, RegisteredUserTurn):
        return None
    if turn.owns(mgr, sid):
        return turn
    # A pending ASR send can retire its predecessor's connection. Only the
    # actual submission can attest that the input crossed that wait. Never
    # transfer the old connection's cards, refusals or continuation IDs.
    client = getattr(mgr, "session", None)
    reconnected = getattr(client, "submitted_after_reconnect", None)
    if (
        client is None or turn.session() is not client or sid not in turn.ids
        or not callable(reconnected) or reconnected(sid, turn.connection_generation) is not True
    ):
        return None
    fresh = RegisteredUserTurn(mgr, sid)
    if (turn.generation != fresh.generation or turn.scope != fresh.scope
            or turn.serial != fresh.serial or not fresh.owns(mgr, sid)):
        return None
    mgr._registered_user_turn = fresh
    return fresh


def registered_user_turn(mgr: Any, speech_id: Any = None) -> RegisteredUserTurn | None:
    """A host-local identity for this input only. Unknown IDs retain ordinary behavior."""
    current = str(getattr(mgr, "current_speech_id", "") or "")
    turn = input_for_reply(mgr, current)
    if turn is None:
        return None
    if speech_id is not None and str(speech_id) != current and not turn.owns(mgr, str(speech_id)):
        return None
    return turn


def register_user_input(mgr: Any, rotation=None) -> None:
    """Record an accepted input once, even if more words precede its reply."""
    sid = str(getattr(mgr, "current_speech_id", "") or "")
    if rotation is not None and rotation.registration is not None:
        if rotation.registration._current(mgr, sid):
            return
        rotation.registration = None

    previous = registered_user_turn(mgr) if rotation is not None else None
    if rotation is not None and rotation.previous_admission is not None:
        # A completed tool-only input can be admitted without ever owning
        # the previous reply's speech ID. Validate it before advancing the serial.
        prior, rotation.previous_admission = rotation.previous_admission, None
        if previous is None and prior._current(mgr, sid):
            previous = prior
    mgr._user_turn_serial = getattr(mgr, "_user_turn_serial", 0) + 1
    mgr._registered_user_turn = None
    if not sid:
        return
    table = getattr(mgr, "_user_turn_serial_by_speech_id", None)
    if not isinstance(table, dict):
        table = mgr._user_turn_serial_by_speech_id = {}
    # Native Gemini delivers words under the previous reply's ID. Do not
    # relabel that reply. Wait for the paired callback to supply a fresh ID.
    greeting = rotation is not None and mgr._toolkit_turn_owner(sid) == "her"
    fresh = not greeting and sid not in table
    if fresh:
        table[sid] = mgr._user_turn_serial
        while len(table) > 32:
            table.pop(next(iter(table)))
    elif not greeting:
        if rotation is None:
            return
        if previous is None:
            if not rotation.first_on_connection:
                return
        elif previous.voice_scope is None or not rotation.follows(previous.voice_scope):
            return
    if getattr(mgr, "session", None) is None:
        return
    turn = RegisteredUserTurn(mgr, sid, rotation)
    if fresh:
        mgr._registered_user_turn = turn
    if rotation is not None:
        turn.voice_scope = rotation.scope
        rotation.registration = turn
        _bind_provisional_calls(mgr, turn)


def _bind_provisional_calls(mgr: Any, turn: RegisteredUserTurn) -> None:
    """Settle this transcript's own tool receipts, even after a tool-only close."""
    marker = turn.tool_key.provisional_serial
    active = getattr(mgr, "_turn_toolkit_outcomes", None) or []
    closed = getattr(mgr, "_last_closed_turn_toolkit", None)
    if isinstance(closed, tuple) and len(closed) == 2:
        # Until the first transcript is admitted, the host has no numbered
        # input and a turn end moves all receipts to the last closed record.
        # Move only exact marker matches, never calls of another input.
        serial, entries = closed
        matching = [entry for entry in entries if call_serial(entry) is marker]
        if matching:
            mgr._last_closed_turn_toolkit = (serial, tuple(e for e in entries if call_serial(e) is not marker))
            active = mgr._turn_toolkit_outcomes = matching + active
    for entry in active:
        if call_serial(entry) is marker:
            entry.user_turn_serial = turn.serial


def user_turn_serial_of(mgr: Any, speech_id: Any, *, pin: bool = False) -> Any:
    """The serial of the user turn the reply under ``speech_id`` answers.

    Noted when the user spoke (``_note_user_turn``) and carried across id
    swaps of the same reply; the latest serial when not known. With ``pin``
    an unknown id is noted with that serial, so the reply's turn end names
    the same turn even if the user speaks again before it ends (Gemini voice
    notes the next words before it rotates the id).
    """
    serial = getattr(mgr, "_user_turn_serial", 0)
    if not speech_id:
        return serial
    table = getattr(mgr, "_user_turn_serial_by_speech_id", None)
    if isinstance(table, dict) and str(speech_id) in table:
        return table[str(speech_id)]
    if pin:
        if not isinstance(table, dict):
            table = {}
            mgr._user_turn_serial_by_speech_id = table
        table[str(speech_id)] = serial
        while len(table) > 32:
            table.pop(next(iter(table)))
        turn = getattr(mgr, "_registered_user_turn", None)
        if isinstance(turn, RegisteredUserTurn):
            turn.ids.discard(str(speech_id))
            turn.ids.intersection_update(table)
    return serial


def user_turn_serial_is_noted(mgr: Any, speech_id: Any) -> bool:
    """Whether the user turn of the reply under ``speech_id`` is known, not the latest by default."""
    table = getattr(mgr, "_user_turn_serial_by_speech_id", None)
    return bool(speech_id) and isinstance(table, dict) and str(speech_id) in table


def carry_user_turn_serial(mgr: Any, previous_speech_id: Any, speech_id: Any, *, pin_unknown: bool = False) -> None:
    """The reply now under ``speech_id`` answers the same user turn as under ``previous_speech_id``.

    With ``pin_unknown`` (a reply of the user's), an old id never noted
    (Gemini voice notes the user's words before it rotates the id) is taken
    as the latest user turn now, under both ids: words the user says before
    the carried reply ends do not re-map it (``_note_user_turn``).
    """
    if not (previous_speech_id and speech_id):
        return
    table = getattr(mgr, "_user_turn_serial_by_speech_id", None)
    serial = table.get(str(previous_speech_id)) if isinstance(table, dict) else None
    if serial is None:
        if not pin_unknown:
            return
        serial = user_turn_serial_of(mgr, previous_speech_id, pin=True)
        table = mgr._user_turn_serial_by_speech_id
    # Copy proven membership separately: pin_unknown may just have filled
    # both accounting slots with the latest serial without observing input.
    turn = getattr(mgr, "_registered_user_turn", None)
    if isinstance(turn, RegisteredUserTurn):
        # A closed inject can leave its original ID available to the user.
        # Its child must remain unproven even after the owner map evicts it.
        if turn.owns(mgr, str(previous_speech_id)) and mgr._toolkit_turn_owner(str(speech_id)) == "user":
            turn.ids.add(str(speech_id))
        else:
            turn.ids.discard(str(speech_id))
    table.pop(str(speech_id), None)
    table[str(speech_id)] = serial
    while len(table) > 32:
        table.pop(next(iter(table)))
    if isinstance(turn, RegisteredUserTurn):
        turn.ids.intersection_update(table)


def _ttl() -> float:
    from config.nekopower_settings import TOOLKIT_TURN_CHECK_TTL_SECONDS

    return float(TOOLKIT_TURN_CHECK_TTL_SECONDS)


def followup_reason(verdict: str, outcomes: tuple) -> Optional[str]:
    """The follow-up a ``builtin`` verdict calls for, given the turn's toolkit calls.

    ``outcomes`` holds ``("component.action", status)`` pairs of the judged turn.
    """
    from main_logic.toolkit import registry

    # Every call that arrived counts as called, also one refused or still
    # running; one still running may yet act, so it is not held as "not done".
    outcomes = counted_calls(outcomes)
    called = bool(outcomes)
    acted = any(
        status == PENDING
        or (
            status in _DEFINITIVE_ACTING
            and isinstance(choice, str)
            and "." in choice
            and registry.action_acts(*choice.split(".", 1))
        )
        for choice, status in outcomes
    )
    if verdict == "unable":
        return None if called else "can_do"
    if verdict == "promised":
        return None if called else "not_called"
    if verdict == "claimed_done":
        return None if acted else "not_done"
    return None


def judged_turn_outcomes(mgr: Any, user_turn_serial: int) -> tuple:
    """The toolkit outcomes of the closed turn ``user_turn_serial`` named (empty if unknown)."""
    closed = getattr(mgr, "_last_closed_turn_toolkit", None)
    if isinstance(closed, tuple) and len(closed) == 2 and closed[0] == user_turn_serial:
        return tuple(closed[1])
    return ()


# The grant is bound to a realtime proactive inject rather than to a turn id:
# such an inject speaks without rotating the speech id.
REALTIME_INJECT = "realtime-inject"


def _grant(mgr: Any) -> Optional[tuple]:
    grant = getattr(mgr, "_toolkit_followup_grant", None)
    if isinstance(grant, tuple) and len(grant) == 3:
        return grant
    return None


def _notice_serial(callback: Any) -> Any:
    if not isinstance(callback, dict) or callback.get("context_type") != "toolkit":
        return None
    metadata = callback.get("metadata")
    return metadata.get("user_turn_serial") if isinstance(metadata, dict) else None


def notice_is_current(mgr: Any, callback: Any) -> bool:
    """Whether a queued follow-up notice may still be delivered.

    Not once the user said something new since the judged turn, nor once
    the toolkit is no longer the built-in one (a plugin took its name). Its
    deadline is the callback's own (``CALLBACK_EXPIRES_AT_KEY``).
    """
    serial = _notice_serial(callback)
    if serial is None:
        return True
    if serial != getattr(mgr, "_user_turn_serial", None):
        return False
    return _toolkit_still_builtin(mgr)


def _toolkit_still_builtin(mgr: Any) -> bool:
    is_builtin = getattr(mgr, "_toolkit_is_builtin", None)
    if not callable(is_builtin):
        return True
    try:
        return bool(is_builtin())
    except Exception:
        # No tool registry to read (a manager torn down): nothing to say against it.
        return True


def bind_grant(mgr: Any, callbacks: Any, turn: str, *, instruction: Optional[str] = None) -> bool:
    """Bind the grant to ``turn`` when it delivers the follow-up notice.

    ``turn`` is the speech id of the turn that delivers ``callbacks``, or
    ``REALTIME_INJECT`` for a realtime proactive inject. Called with the
    batch actually handed to the model; ``instruction`` is the text it got,
    which must still hold the notice (a long batch is cut at its end). A
    notice delivered again (a retry after a failed attempt) moves the unused
    grant to the turn now delivering it.
    """
    grant = _grant(mgr)
    if grant is None or not turn:
        return False
    notices = [cb for cb in (callbacks or ()) if _notice_serial(cb) == grant[0]]
    if instruction is not None:
        notices = [cb for cb in notices if _notice_text_in(cb, instruction)]
    if not notices:
        if turn == REALTIME_INJECT:
            # A newer inject speaks now: the one that carried the notice is
            # over, and its unused grant ends with it.
            end_inject_grant(mgr)
        return False
    mgr._toolkit_followup_grant = (grant[0], grant[1], str(turn))
    return True


def grant_allows(
    mgr: Any,
    origin_turn: Any,
    *,
    realtime_inject: bool = False,
    now: Optional[float] = None,
) -> bool:
    """Whether the turn she started may use the toolkit for a follow-up.

    ``origin_turn`` is the call's turn id, or its lineage (the id first, then
    the turns it continues after tool calls).
    """
    lineage = [origin_turn] if isinstance(origin_turn, str) else [str(t) for t in (origin_turn or ())]
    grant = _grant(mgr)
    if grant is None:
        return False
    serial, expires_at, bound = grant
    current = time.monotonic() if now is None else now
    if serial != getattr(mgr, "_user_turn_serial", None) or current > expires_at:
        mgr._toolkit_followup_grant = None
        return False
    if bound is None:
        # Not delivered yet: whatever turn this is, it is not the follow-up.
        return False
    if bound == REALTIME_INJECT:
        return realtime_inject
    return bound in [turn for turn in lineage if turn]


def _notice_text_in(callback: dict, instruction: str) -> bool:
    text = str(callback.get("summary") or "").strip()
    return bool(text) and text in str(instruction or "")


def end_inject_grant(mgr: Any) -> None:
    """End a grant bound to a realtime inject: another proactive turn is sent."""
    grant = _grant(mgr)
    if grant is not None and grant[2] == REALTIME_INJECT:
        mgr._toolkit_followup_grant = None


def consume_grant(mgr: Any) -> None:
    mgr._toolkit_followup_grant = None


def release_grant_after_turn(mgr: Any, closing_turn_ids: tuple) -> None:
    """End a grant whose turn just closed.

    A realtime inject's grant is left alone: a response.done also closes the
    turn before the continuation that answers a tool call (music.status,
    then music.play), which still speaks for the inject. It ends when used,
    at its deadline, when the user speaks, or when another proactive turn
    is sent in voice (a newer inject, a voice nudge). A text turn's grant is
    unbound when its turn closes, so only a retry of the same notice can
    bind it again.
    """
    grant = _grant(mgr)
    if grant is None or grant[2] is None or grant[2] == REALTIME_INJECT:
        return
    if grant[2] in closing_turn_ids:
        # Unbound, not ended: no turn may use it until the notice is handed
        # to the model again (a retry after an attempt that produced
        # nothing); a notice already delivered is not queued again.
        mgr._toolkit_followup_grant = (grant[0], grant[1], None)


def _submit(mgr: Any, callback: dict, coalesce_key: str) -> bool:
    submit = getattr(mgr, "submit_proactive_callback", None)
    if not callable(submit):
        return False
    try:
        params = inspect.signature(submit).parameters
        accepts_kwargs = any(p.kind == inspect.Parameter.VAR_KEYWORD for p in params.values())
        kwargs: dict[str, Any] = {}
        if accepts_kwargs or "priority" in params:
            kwargs["priority"] = _NOTICE_PRIORITY
        if accepts_kwargs or "coalesce_key" in params:
            kwargs["coalesce_key"] = coalesce_key
        submit(callback, **kwargs)
        return True
    except Exception as exc:
        logger.debug("[ToolkitTurnCheck] proactive submit failed: %s", type(exc).__name__)
        return False


def deliver_builtin_followup(
    mgr: Any,
    *,
    verdict: str,
    lang: str,
    user_turn_serial: Any,
    created_at: Optional[float] = None,
    clock: Callable[[], float] = time.time,
) -> str:
    """Wake her about a ``builtin`` verdict when the turn calls for it. Returns what happened.

    ``created_at`` is when the check started (wall clock, as ``clock``).
    """
    from config.prompts.prompts_sys import _loc
    from config.prompts.prompts_toolkit import (
        TOOLKIT_FOLLOWUP_TEXTS,
        TOOLKIT_SOURCE_NAME,
        toolkit_prompt_locale,
    )

    if mgr is None:
        return "no_manager"
    if verdict not in FOLLOWUP_VERDICTS:
        return "nothing_to_do"
    if (
        not isinstance(user_turn_serial, int)
        or isinstance(user_turn_serial, bool)
        or user_turn_serial != getattr(mgr, "_user_turn_serial", None)
    ):
        return "stale"
    remaining = _ttl() if created_at is None else _ttl() - (clock() - float(created_at))
    if remaining <= 0:
        return "expired"
    if not _toolkit_still_builtin(mgr):
        # A plugin took the toolkit name while the turn was judged.
        return "not_builtin"
    existing = _grant(mgr)
    if (
        existing is not None and existing[0] == user_turn_serial
    ) or getattr(mgr, "_toolkit_followup_serial", None) == user_turn_serial:
        # The same turn judged again (a session end after its turn end):
        # one notice per user turn, and a grant already bound to it stays,
        # also once it was used or ended.
        return "duplicate"
    reason = followup_reason(verdict, judged_turn_outcomes(mgr, user_turn_serial))
    if reason is None:
        return "nothing_to_do"
    locale = toolkit_prompt_locale(lang)
    text = _loc(TOOLKIT_FOLLOWUP_TEXTS, locale)[reason]
    coalesce_key = f"toolkit:turn_check:{user_turn_serial}"
    callback = {
        "event": "agent_task_callback",
        "origin": "event",
        "task_id": coalesce_key,
        "channel": "toolkit",
        "status": "blocked",
        "success": False,
        "summary": text,
        "detail": text,
        "source_kind": "system",
        "source_name": TOOLKIT_SOURCE_NAME[locale],
        "delivery_mode": "proactive",
        "priority": _NOTICE_PRIORITY,
        "coalesce_key": coalesce_key,
        "timestamp": "",
        "metadata": {
            "context_type": "toolkit",
            "toolkit_turn_check_reason": reason,
            "lang": lang,
            "user_turn_serial": user_turn_serial,
        },
        "context_type": "toolkit",
        # Not delivered past the window that started with the check.
        CALLBACK_EXPIRES_AT_KEY: time.monotonic() + remaining,
    }
    # Issued before the wake-up is queued; bound when a turn delivers it.
    mgr._toolkit_followup_grant = (user_turn_serial, time.monotonic() + remaining, None)
    if not _submit(mgr, callback, coalesce_key):
        mgr._toolkit_followup_grant = None
        return "not_delivered"
    mgr._toolkit_followup_serial = user_turn_serial
    logger.info(
        "[ToolkitTurnCheck] lanlan=%s verdict=%s follow-up=%s",
        getattr(mgr, "lanlan_name", ""), verdict, reason,
    )
    return reason


async def handle_builtin_turn_check_event(
    event: dict,
    *,
    session_manager_getter: Callable[[str], Any],
) -> str:
    """A ``builtin`` verdict the agent process handed back (NekoPower on)."""
    character_name = str(event.get("lanlan_name") or "")
    mgr = session_manager_getter(character_name) if character_name else None
    raw_created = event.get("created_at")
    try:
        created_at = float(raw_created) if raw_created is not None else None
    except (TypeError, ValueError):
        created_at = None
    outcome = deliver_builtin_followup(
        mgr,
        verdict=str(event.get("verdict") or ""),
        lang=str(event.get("lang") or "en"),
        user_turn_serial=event.get("user_turn_serial"),
        created_at=created_at,
    )
    logger.info("[ToolkitTurnCheck] handoff lanlan=%s outcome=%s", character_name, outcome)
    return outcome
