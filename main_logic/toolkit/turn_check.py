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

A turn she tried the toolkit in is left alone for the first two: the tool's
result already told her what happened. Nothing follows once the user said
something new (``_user_turn_serial`` moved on) or the check is older than
``TOOLKIT_TURN_CHECK_TTL_SECONDS``.

The follow-up wakes her in a turn she starts herself, where the toolkit
normally refuses calls. Queuing one issues a grant that is bound to the turn
that delivers the notice (``bind_grant``): only that turn may use the
toolkit, once it acts, while the user has said nothing new and within the
same TTL (``grant_allows``). Another turn she starts (a greeting, an
unrelated report) is still refused, and the grant ends with the turn it was
bound to (``release_grant_after_turn``).

Nothing here writes what she or the user said to the log; the notice carries
no words of the turn either, as she has the conversation in front of her.
"""

from __future__ import annotations

import inspect
import time
from typing import Any, Callable, Optional

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

FOLLOWUP_VERDICTS = ("unable", "promised", "claimed_done")
_NOTICE_PRIORITY = 10
# Outcomes with which an acting action reached a final answer.
_DEFINITIVE_ACTING = frozenset({"handed_to_player", "not_found", "stopped", "nothing_playing"})


def _ttl() -> float:
    from config.nekopower_settings import TOOLKIT_TURN_CHECK_TTL_SECONDS

    return float(TOOLKIT_TURN_CHECK_TTL_SECONDS)


def followup_reason(verdict: str, outcomes: tuple) -> Optional[str]:
    """The follow-up a ``builtin`` verdict calls for, given the turn's toolkit calls.

    ``outcomes`` holds ``("component.action", status)`` pairs of the judged turn.
    """
    from main_logic.toolkit import registry

    called = bool(outcomes)
    acted = any(
        status in _DEFINITIVE_ACTING and registry.action_acts(*choice.split(".", 1))
        for choice, status in outcomes
        if isinstance(choice, str) and "." in choice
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


def bind_grant(mgr: Any, callbacks: Any, turn: str) -> bool:
    """Bind a pending grant to ``turn`` when it delivers a follow-up notice.

    ``turn`` is the speech id of the turn that delivers ``callbacks``, or
    ``REALTIME_INJECT`` for a realtime proactive inject.
    """
    grant = _grant(mgr)
    if grant is None or grant[2] is not None or not turn:
        return False
    if not any(
        isinstance(cb, dict) and cb.get("context_type") == "toolkit"
        for cb in (callbacks or ())
    ):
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


def consume_grant(mgr: Any) -> None:
    mgr._toolkit_followup_grant = None


def release_grant_after_turn(mgr: Any, closing_turn_ids: tuple) -> None:
    """End a grant whose turn just closed (a realtime inject's grant ends with any turn)."""
    grant = _grant(mgr)
    if grant is None or grant[2] is None:
        return
    if grant[2] == REALTIME_INJECT or grant[2] in closing_turn_ids:
        mgr._toolkit_followup_grant = None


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
    if created_at is not None and clock() - float(created_at) > _ttl():
        return "expired"
    reason = followup_reason(verdict, judged_turn_outcomes(mgr, user_turn_serial))
    if reason is None:
        return "nothing_to_do"
    locale = toolkit_prompt_locale(lang)
    text = TOOLKIT_FOLLOWUP_TEXTS[locale][reason]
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
        "metadata": {"context_type": "toolkit", "toolkit_turn_check_reason": reason, "lang": lang},
        "context_type": "toolkit",
    }
    # Issued before the wake-up is queued; bound when a turn delivers it.
    mgr._toolkit_followup_grant = (user_turn_serial, time.monotonic() + _ttl(), None)
    if not _submit(mgr, callback, coalesce_key):
        mgr._toolkit_followup_grant = None
        return "not_delivered"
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
    lanlan_name = str(event.get("lanlan_name") or "")
    mgr = session_manager_getter(lanlan_name) if lanlan_name else None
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
    logger.info("[ToolkitTurnCheck] handoff lanlan=%s outcome=%s", lanlan_name, outcome)
    return outcome
