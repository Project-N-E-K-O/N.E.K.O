# -*- coding: utf-8 -*-
"""What follows a "builtin" post-turn verdict (#4504 A2): the follow-up rules,
the one-turn toolkit grant, the turn bookkeeping, the 8-locale keyword gate
and the NekoPower-off route."""

from __future__ import annotations

import asyncio
import copy
import time
from typing import Any

import pytest

from config.prompts.prompts_toolkit import (
    TOOLKIT_FOLLOWUP_TEXTS,
    TOOLKIT_SOURCE_NAME,
    TOOLKIT_TOOL_NAME,
    TOOLKIT_TURN_CHECK_CUES,
)
from main_logic.toolkit import turn_check as tc
from main_logic.tool_calling import ToolCall
from tests.unit.test_toolkit import _manager, _resolved

pytestmark = pytest.mark.unit

LOCALES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


class _Mgr:
    def __init__(self, serial: int = 5) -> None:
        self.lanlan_name = "Lan"
        self._user_turn_serial = serial
        self._last_closed_turn_toolkit = None
        self._toolkit_followup_grant = None
        self.proactive: list[tuple[dict, dict]] = []

    def submit_proactive_callback(self, callback: dict, **kwargs: Any) -> None:
        self.proactive.append((copy.deepcopy(callback), kwargs))


# ---------------------------------------------------------------- the rules


@pytest.mark.parametrize("verdict, outcomes, reason", [
    ("unable", (), "can_do"),
    ("unable", (("music.play", "unavailable"),), None),
    ("promised", (), "not_called"),
    ("promised", (("music.status", "observation"),), None),
    ("claimed_done", (), "not_done"),
    ("claimed_done", (("music.play", "no_player"),), "not_done"),
    ("claimed_done", (("music.status", "observation"),), "not_done"),
    ("claimed_done", (("music.play", "handed_to_player"),), None),
    ("none", (), None),
])
def test_the_follow_up_depends_on_what_the_turn_called(verdict, outcomes, reason):
    assert tc.followup_reason(verdict, outcomes) == reason


def test_a_follow_up_wakes_her_and_grants_the_toolkit_once():
    mgr = _Mgr()
    assert tc.deliver_builtin_followup(mgr, verdict="promised", lang="zh-CN", user_turn_serial=5) == "not_called"
    (callback, kwargs), = mgr.proactive
    assert callback["delivery_mode"] == "proactive"
    assert callback["summary"] == TOOLKIT_FOLLOWUP_TEXTS["zh"]["not_called"]
    assert callback["source_name"] == TOOLKIT_SOURCE_NAME["zh"]
    assert kwargs["coalesce_key"] == "toolkit:turn_check:5"
    # Issued, but no turn may use it until one delivers the notice.
    assert not tc.grant_allows(mgr, "greeting-1")
    assert not tc.bind_grant(mgr, [{"context_type": "self_settings"}], "report-1")
    assert not tc.grant_allows(mgr, "report-1")
    assert tc.bind_grant(mgr, [{"context_type": "self_settings"}, callback], "callback-1")
    assert tc.grant_allows(mgr, "callback-1")
    # Another turn she starts is still refused.
    assert not tc.grant_allows(mgr, "greeting-2")
    # A retry of the same notice (the first attempt failed) moves the unused grant to it.
    assert tc.bind_grant(mgr, [callback], "callback-2")
    assert tc.grant_allows(mgr, "callback-2") and not tc.grant_allows(mgr, "callback-1")
    # Judged again for the same turn: no second notice, the bound grant stays.
    assert tc.deliver_builtin_followup(mgr, verdict="promised", lang="zh-CN", user_turn_serial=5) == "duplicate"
    assert len(mgr.proactive) == 1 and tc.grant_allows(mgr, "callback-2")
    tc.consume_grant(mgr)
    assert not tc.grant_allows(mgr, "callback-2")
    # A notice of another turn does not bind this grant.
    mgr._toolkit_followup_grant = (5, float("inf"), None)
    other = copy.deepcopy(callback)
    other["metadata"]["user_turn_serial"] = 4
    assert not tc.bind_grant(mgr, [other], "callback-3")


def test_a_queued_notice_is_dropped_once_stale_or_past_its_window():
    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY, callback_is_expired

    mgr = _Mgr()
    now = 1000.0
    assert tc.deliver_builtin_followup(
        mgr, verdict="unable", lang="en", user_turn_serial=5, created_at=now - 50.0, clock=lambda: now,
    ) == "can_do"
    (callback, _), = mgr.proactive
    # The deadline counts from when the check started, not from the queueing.
    assert callback[CALLBACK_EXPIRES_AT_KEY] - time.monotonic() <= 10.0 + 0.5
    assert not callback_is_expired(callback) and tc.notice_is_current(mgr, callback)
    assert callback_is_expired(callback, now=time.monotonic() + 11.0)
    # The user spoke again while it waited.
    mgr._user_turn_serial = 6
    assert not tc.notice_is_current(mgr, callback)
    # A plugin took the toolkit name meanwhile.
    mgr._user_turn_serial = 5
    mgr._toolkit_is_builtin = lambda: False
    assert not tc.notice_is_current(mgr, callback)
    # Other callbacks are not this module's to judge.
    assert tc.notice_is_current(mgr, {"context_type": "self_settings"})


def test_no_notice_when_the_toolkit_stopped_being_the_builtin_one():
    mgr = _Mgr()
    mgr._toolkit_is_builtin = lambda: False
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "not_builtin"
    assert mgr.proactive == [] and mgr._toolkit_followup_grant is None


def test_a_grant_ends_with_the_turn_it_was_bound_to():
    mgr = _Mgr()
    mgr._toolkit_followup_grant = (5, float("inf"), "callback-1")
    tc.release_grant_after_turn(mgr, ("user-turn-7", ""))
    assert tc.grant_allows(mgr, "callback-1")
    tc.release_grant_after_turn(mgr, ("callback-1", "callback-1"))
    # Unbound: no turn may use it, only a retry of the notice can bind it again.
    assert mgr._toolkit_followup_grant == (5, float("inf"), None)
    assert not tc.grant_allows(mgr, "callback-1")
    # Not yet bound: a turn closing before delivery leaves it alone.
    mgr._toolkit_followup_grant = (5, float("inf"), None)
    tc.release_grant_after_turn(mgr, ("callback-1", "callback-1"))
    assert mgr._toolkit_followup_grant is not None


def test_a_retry_after_an_attempt_that_produced_nothing_gets_the_grant_back():
    mgr = _Mgr()
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "can_do"
    (callback, _), = mgr.proactive
    assert tc.bind_grant(mgr, [callback], "callback-1")
    # The first prompt_ephemeral said nothing; its turn closes, the notice is queued again.
    tc.release_grant_after_turn(mgr, ("callback-1",))
    assert tc.bind_grant(mgr, [callback], "callback-2")
    assert tc.grant_allows(mgr, "callback-2")
    # A used grant does not come back.
    tc.consume_grant(mgr)
    assert not tc.bind_grant(mgr, [callback], "callback-3")


def test_no_grant_when_the_notice_was_cut_from_the_instruction():
    mgr = _Mgr()
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "can_do"
    (callback, _), = mgr.proactive
    assert not tc.bind_grant(mgr, [{"summary": "a long report"}, callback], "callback-1", instruction="a long report …")
    assert not tc.grant_allows(mgr, "callback-1")
    assert tc.bind_grant(mgr, [callback], "callback-1", instruction="notice: " + callback["summary"])
    assert tc.grant_allows(mgr, "callback-1")


def test_a_voice_nudge_ends_an_inject_grant():
    mgr = _Mgr()
    mgr._toolkit_followup_grant = (5, float("inf"), tc.REALTIME_INJECT)
    tc.end_inject_grant(mgr)
    assert mgr._toolkit_followup_grant is None
    # A text-bound or unbound grant is not an inject's.
    mgr._toolkit_followup_grant = (5, float("inf"), "callback-1")
    tc.end_inject_grant(mgr)
    assert mgr._toolkit_followup_grant is not None


@pytest.mark.asyncio
async def test_the_nudge_ends_the_inject_grant_before_it_speaks():
    from tests.unit.test_proactive_sm_integration import _make_mgr, _make_voice_sess

    session = _make_voice_sess()
    mgr = _make_mgr(session=session)
    mgr.is_active = True
    mgr.input_mode = "microphone"
    mgr.is_hot_swap_imminent = False
    mgr._user_turn_serial = 5
    mgr._toolkit_followup_grant = (5, float("inf"), tc.REALTIME_INJECT)
    grants_at_prompt = []

    async def prompt(**kwargs):
        grants_at_prompt.append(mgr._toolkit_followup_grant)
        assert not tc.grant_allows(mgr, "nudge", realtime_inject=True)
        return True

    session.prompt_ephemeral = prompt
    assert tc.grant_allows(mgr, "prior", realtime_inject=True)
    assert not await mgr.trigger_voice_proactive_nudge(still_allowed=lambda: False)
    assert grants_at_prompt == []
    assert tc.grant_allows(mgr, "prior", realtime_inject=True)

    assert await mgr.trigger_voice_proactive_nudge()
    assert grants_at_prompt == [None]


def test_a_realtime_inject_grant_outlives_the_responses_of_its_inject():
    mgr = _Mgr()
    mgr._toolkit_followup_grant = (5, float("inf"), None)
    notice = {"context_type": "toolkit", "metadata": {"user_turn_serial": 5}}
    assert tc.bind_grant(mgr, [notice], tc.REALTIME_INJECT)
    assert tc.grant_allows(mgr, "user-turn-5", realtime_inject=True)
    assert not tc.grant_allows(mgr, "user-turn-5")
    # The response.done of a music.status call closes a turn; the
    # continuation that answers it may still use the grant.
    tc.release_grant_after_turn(mgr, ("anything", ""))
    assert tc.grant_allows(mgr, "continuation", realtime_inject=True)
    # It ends when used, or when the user speaks.
    mgr._user_turn_serial = 6
    assert not tc.grant_allows(mgr, "continuation", realtime_inject=True)
    assert mgr._toolkit_followup_grant is None


def test_a_newer_inject_ends_the_unused_grant_of_the_one_before():
    mgr = _Mgr()
    mgr._toolkit_followup_grant = (5, float("inf"), None)
    notice = {"context_type": "toolkit", "metadata": {"user_turn_serial": 5}}
    assert tc.bind_grant(mgr, [notice], tc.REALTIME_INJECT)
    # She only answered in words; an unrelated report is injected next.
    assert not tc.bind_grant(mgr, [{"context_type": "task_result"}], tc.REALTIME_INJECT)
    assert mgr._toolkit_followup_grant is None
    assert not tc.grant_allows(mgr, "report", realtime_inject=True)
    # A text turn without the notice leaves a text-bound grant alone.
    mgr._toolkit_followup_grant = (5, float("inf"), "callback-1")
    assert not tc.bind_grant(mgr, [{"context_type": "task_result"}], "report-2")
    assert tc.grant_allows(mgr, "callback-1")


def test_one_notice_per_user_turn_also_after_its_grant_ended():
    mgr = _Mgr()
    assert tc.deliver_builtin_followup(mgr, verdict="promised", lang="en", user_turn_serial=5) == "not_called"
    (callback, _), = mgr.proactive
    assert tc.bind_grant(mgr, [callback], "callback-1")
    # Used by the follow-up turn: the grant is gone.
    tc.consume_grant(mgr)
    assert mgr._toolkit_followup_grant is None
    # The session end judges the same turn again.
    assert tc.deliver_builtin_followup(mgr, verdict="promised", lang="en", user_turn_serial=5) == "duplicate"
    assert len(mgr.proactive) == 1
    # The next user turn gets its own.
    mgr._user_turn_serial = 6
    assert tc.deliver_builtin_followup(mgr, verdict="promised", lang="en", user_turn_serial=6) == "not_called"


@pytest.mark.parametrize("serial, created_offset, expected", [
    (4, 0.0, "stale"),          # the user said something since
    ("5", 0.0, "stale"),        # not a serial
    (True, 0.0, "stale"),
    (5, 61.0, "expired"),
])
def test_old_checks_wake_nobody(serial, created_offset, expected):
    mgr = _Mgr()
    now = 1000.0
    outcome = tc.deliver_builtin_followup(
        mgr, verdict="unable", lang="en", user_turn_serial=serial,
        created_at=now - created_offset, clock=lambda: now,
    )
    assert outcome == expected
    assert mgr.proactive == [] and mgr._toolkit_followup_grant is None


def test_a_turn_she_tried_the_toolkit_in_is_left_alone():
    mgr = _Mgr()
    mgr._last_closed_turn_toolkit = (5, (("music.play", "unavailable"),))
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "nothing_to_do"
    # The record of another turn does not count for this one.
    mgr._last_closed_turn_toolkit = (4, (("music.play", "unavailable"),))
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "can_do"


def test_a_follow_up_that_cannot_be_queued_grants_nothing():
    mgr = _Mgr()
    mgr.submit_proactive_callback = None
    assert tc.deliver_builtin_followup(mgr, verdict="unable", lang="en", user_turn_serial=5) == "not_delivered"
    assert mgr._toolkit_followup_grant is None


def test_the_grant_ends_when_the_user_speaks_or_it_expires():
    mgr = _Mgr()
    mgr._toolkit_followup_grant = (5, 100.0, "callback-1")
    assert tc.grant_allows(mgr, "callback-1", now=99.0)
    assert not tc.grant_allows(mgr, "callback-1", now=101.0)
    assert mgr._toolkit_followup_grant is None
    mgr._toolkit_followup_grant = (5, 100.0, "callback-1")
    mgr._user_turn_serial = 6
    assert not tc.grant_allows(mgr, "callback-1", now=1.0)


def test_the_handoff_event_is_followed_up_for_its_character():
    mgr = _Mgr(serial=9)
    import time

    event = {"lanlan_name": "Lan", "verdict": "claimed_done", "lang": "ja", "user_turn_serial": 9, "created_at": time.time()}
    outcome = asyncio.run(tc.handle_builtin_turn_check_event(event, session_manager_getter=lambda name: mgr if name == "Lan" else None))
    assert outcome == "not_done"
    assert mgr.proactive[0][0]["summary"] == TOOLKIT_FOLLOWUP_TEXTS["ja"]["not_done"]
    assert asyncio.run(tc.handle_builtin_turn_check_event({**event, "lanlan_name": "Other"}, session_manager_getter=lambda name: None)) == "no_manager"


@pytest.mark.parametrize("lang", LOCALES)
def test_every_locale_has_the_follow_up_texts(lang):
    assert set(TOOLKIT_FOLLOWUP_TEXTS[lang]) == {"can_do", "not_called", "not_done"}
    for text in TOOLKIT_FOLLOWUP_TEXTS[lang].values():
        assert "toolkit" in text
    assert TOOLKIT_SOURCE_NAME[lang]


# ---------------------------------------------------------------- the grant in the dispatcher


def _call(mgr, arguments, owner=None):
    return asyncio.run(mgr._on_tool_call(ToolCall(name=TOOLKIT_TOOL_NAME, arguments=arguments, call_id="c1", reply_owner=owner)))


def test_a_woken_turn_may_use_the_toolkit_once(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "callback-1"
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "not_user_turn"
    # A grant bound to another turn she started does not count here.
    mgr._toolkit_followup_grant = (mgr._user_turn_serial, float("inf"), "callback-0")
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "not_user_turn"
    mgr._toolkit_followup_grant = (mgr._user_turn_serial, float("inf"), "callback-1")
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"
    # Spent by the play: a second call in her own turn is refused again.
    assert mgr._toolkit_followup_grant is None
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"


def test_a_grant_does_not_outlive_a_new_user_turn(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "callback-1"
    mgr._toolkit_followup_grant = (mgr._user_turn_serial, float("inf"), "callback-1")
    mgr._user_turn_serial += 1
    assert _call(mgr, {"component": "music", "action": "stop"}).output["status"] == "not_user_turn"


def test_every_call_of_the_turn_is_noted_for_its_check(monkeypatch):
    _resolved(monkeypatch, status="unavailable")
    mgr = _manager()
    mgr._register_toolkit_tool()
    _call(mgr, {"component": "music", "action": "status"})
    _call(mgr, {"component": "music", "action": "play", "song": "晴天"})
    assert tc.counted_calls(mgr._turn_toolkit_outcomes) == [["music.status", "unavailable"], ["music.play", "unavailable"]]
    # An invalid call still counts as a call of the turn.
    _call(mgr, {"component": "music", "action": "dance"})
    assert tc.counted_calls(mgr._turn_toolkit_outcomes)[-1] == ["toolkit", "invalid_request"]
    # A call refused because it came from a turn she started is no call of the user's turn.
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "p"
    _call(mgr, {"component": "music", "action": "stop"})
    assert len(tc.counted_calls(mgr._turn_toolkit_outcomes)) == 3
    # Nor is an invalid one from such a turn.
    _call(mgr, {"component": "music", "action": "dance"})
    assert len(tc.counted_calls(mgr._turn_toolkit_outcomes)) == 3


# ---------------------------------------------------------------- turn bookkeeping


class _Turn:
    """The bits of TurnMixin the bookkeeping touches."""

    def __init__(self):
        from main_logic.core.turn import TurnMixin

        self.mixin = TurnMixin
        self._user_turn_serial = 0
        self._turn_toolkit_outcomes = []
        self._last_closed_turn_toolkit = None
        self._turn_acted_through_tools = False
        self._turn_has_spoken = False
        self._latest_user_utterance = ""
        self._tool_wait_bubble = False

    def note(self, message, speech_id=None):
        self.mixin._note_turn_toolkit_state(self, message, speech_id=speech_id)

    def close(self):
        return self.mixin._close_turn_tool_state(self)

    def _drop_tool_wait_bubble(self):
        pass


def test_the_turn_end_names_its_user_turn_and_keeps_its_calls():
    turn = _Turn()
    turn._user_turn_serial = 3
    turn._turn_toolkit_outcomes = [("music.play", "no_player")]
    message: dict = {}
    turn.note(message)
    turn.close()
    assert message == {"user_turn_serial": 3, "toolkit_called": True}
    assert turn._last_closed_turn_toolkit == (3, (("music.play", "no_player"),))
    # A turn she starts herself (no user input, no toolkit) keeps that record.
    turn.close()
    assert turn._last_closed_turn_toolkit == (3, (("music.play", "no_player"),))
    # The next user turn without calls replaces it.
    turn._user_turn_serial = 4
    message = {}
    turn.note(message)
    turn.close()
    assert message == {"user_turn_serial": 4}
    assert turn._last_closed_turn_toolkit == (4, ())


def test_a_toolkit_call_counts_for_every_response_of_its_user_turn():
    # Realtime: the first response only read the music state and closed; the
    # continuation of the same user turn ends without a call of its own.
    turn = _Turn()
    turn._user_turn_serial = 3
    turn._turn_toolkit_outcomes = [["music.status", "observation"]]
    first: dict = {}
    turn.note(first)
    turn.close()
    continuation: dict = {}
    turn.note(continuation)
    turn.close()
    assert continuation == {"user_turn_serial": 3, "toolkit_called": True}
    # Calls of both responses add up.
    turn._turn_toolkit_outcomes = [["music.play", "handed_to_player"]]
    turn.note({})
    turn.close()
    assert turn._last_closed_turn_toolkit == (3, (["music.status", "observation"], ["music.play", "handed_to_player"]))
    # A new user turn starts from nothing.
    turn._user_turn_serial = 4
    message: dict = {}
    turn.note(message)
    assert message == {"user_turn_serial": 4}


def test_a_carried_reply_keeps_its_user_turn_serial():
    # Hot swap / truncation recovery moves reply A to a new id; then the user
    # starts B; A ends last under its new id.
    from main_logic.core.turn import TurnMixin

    turn = _Turn()
    turn._user_turn_serial = 1
    turn._user_turn_serial_by_speech_id = {"a": 1}
    turn._open_reply_turn = None
    turn._assistant_turn_speech_id = None
    turn.current_speech_id = "a2"
    TurnMixin._carry_reply_turn(turn, "a")
    turn._user_turn_serial = 2
    turn._user_turn_serial_by_speech_id["b"] = 2
    message: dict = {}
    turn.note(message, speech_id="a2")
    assert message["user_turn_serial"] == 1


def test_a_late_turn_end_carries_the_serial_of_its_own_user_turn():
    turn = _Turn()
    # What _note_user_turn records for two text inputs, A then B.
    turn._user_turn_serial = 1
    turn._user_turn_serial_by_speech_id = {"sid-a": 1}
    turn._user_turn_serial = 2
    turn._user_turn_serial_by_speech_id["sid-b"] = 2
    # Reply A, overtaken by B's input, ends late: it names A's user turn.
    message: dict = {}
    turn.note(message, speech_id="sid-a")
    turn.close()
    assert message["user_turn_serial"] == 1
    assert turn._last_closed_turn_toolkit == (1, ())
    # An id it does not know falls back to the latest user turn.
    message = {}
    turn.note(message, speech_id="sid-x")
    assert message["user_turn_serial"] == 2


def test_the_user_turn_serial_is_bound_to_the_reply_speech_id():
    from main_logic.core.turn import TurnMixin

    turn = _Turn()
    turn._master_emotion = None
    turn._turn_dispatcher = type("_Dispatcher", (), {"note_user_message": lambda self, **kw: None})()
    turn.current_speech_id = "sid-a"
    TurnMixin._note_user_turn(turn, text="")
    assert turn._user_turn_serial_by_speech_id == {"sid-a": 1}
    # Gemini voice: the transcript of the next words arrives before the id
    # rotates. The previous reply keeps its own turn's serial; the new reply
    # (no entry yet) falls back to the latest one.
    TurnMixin._note_user_turn(turn, text="")
    assert turn._user_turn_serial == 2
    assert turn._user_turn_serial_by_speech_id == {"sid-a": 1}
    message: dict = {}
    turn.note(message, speech_id="sid-b")
    assert message["user_turn_serial"] == 2


def test_an_overtaken_reply_closing_late_leaves_the_newer_turns_calls():
    # Reply A (turn 1) is still open when the user starts turn 2, whose reply
    # B calls the toolkit; A ends first.
    turn = _Turn()
    turn._user_turn_serial = 2
    turn._user_turn_serial_by_speech_id = {"sid-a": 1, "sid-b": 2}
    turn._turn_toolkit_outcomes = [tc.ToolkitCall("music.play", "handed_to_player", 2)]
    late: dict = {}
    turn.note(late, speech_id="sid-a")
    turn.close()
    assert late == {"user_turn_serial": 1}
    assert turn._turn_toolkit_outcomes == [["music.play", "handed_to_player"]]
    assert [tc.call_serial(entry) for entry in turn._turn_toolkit_outcomes] == [2]
    # B's turn end still sees its own call.
    message: dict = {}
    turn.note(message, speech_id="sid-b")
    turn.close()
    assert message == {"user_turn_serial": 2, "toolkit_called": True}
    assert turn._last_closed_turn_toolkit == (2, (["music.play", "handed_to_player"],))
    assert turn._turn_toolkit_outcomes == []


def test_an_older_turn_closing_after_a_newer_one_keeps_both_records_apart():
    turn = _Turn()
    turn._user_turn_serial = 2
    turn._user_turn_serial_by_speech_id = {"sid-a": 1, "sid-b": 2}
    turn._turn_toolkit_outcomes = [
        tc.ToolkitCall("music.status", "observation", 1),
        tc.ToolkitCall("music.play", "handed_to_player", 2),
    ]
    newer: dict = {}
    turn.note(newer, speech_id="sid-b")
    turn.close()
    assert newer == {"user_turn_serial": 2, "toolkit_called": True}
    # A's call waits for A's own turn end.
    assert turn._turn_toolkit_outcomes == [["music.status", "observation"]]
    assert [tc.call_serial(entry) for entry in turn._turn_toolkit_outcomes] == [1]
    older: dict = {}
    turn.note(older, speech_id="sid-a")
    turn.close()
    assert older == {"user_turn_serial": 1, "toolkit_called": True}
    # The newer turn's record is not replaced by the older one's.
    assert turn._last_closed_turn_toolkit == (2, (["music.play", "handed_to_player"],))
    assert turn._turn_toolkit_outcomes == []


def test_a_turn_end_that_does_not_know_its_user_turn_counts_and_closes_every_call():
    # Turn ends sent without the reply's id (or with one never noted) name the
    # latest user turn by default; they see and close every call, as before.
    turn = _Turn()
    turn._user_turn_serial = 2
    turn._turn_toolkit_outcomes = [tc.ToolkitCall("music.play", "handed_to_player", 1)]
    message: dict = {}
    turn.note(message)
    turn.close()
    assert message == {"user_turn_serial": 2, "toolkit_called": True}
    assert turn._last_closed_turn_toolkit == (2, (["music.play", "handed_to_player"],))
    assert turn._turn_toolkit_outcomes == []
    # A close no turn end named (a session end) clears the record too.
    turn._turn_toolkit_outcomes = [tc.ToolkitCall("music.stop", "stopped", 1)]
    turn.close()
    assert turn._turn_toolkit_outcomes == []


def test_a_gemini_reply_calling_before_the_next_words_keeps_its_call(monkeypatch):
    # Gemini voice: reply B runs under an id never noted (it rotated after
    # the transcript of turn 1). B calls the toolkit; the user speaks again
    # (turn 2) before B ends, noted under B's id as the id rotates only later.
    from main_logic.core.turn import TurnMixin

    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._user_turn_serial = 1
    mgr._user_turn_serial_by_speech_id = {}
    mgr.current_speech_id = "sid-b"
    _call(mgr, {"component": "music", "action": "stop"})
    mgr._master_emotion = None
    mgr._turn_dispatcher = type("_Dispatcher", (), {"note_user_message": lambda self, **kw: None})()
    TurnMixin._note_user_turn(mgr, text="")
    assert mgr._user_turn_serial == 2
    message: dict = {}
    TurnMixin._note_turn_toolkit_state(mgr, message, speech_id="sid-b")
    assert message == {"user_turn_serial": 1, "toolkit_called": True}


def test_a_continuation_after_a_tool_call_keeps_its_user_turn_serial():
    # Realtime without server VAD rotates the id at the response.done of a
    # response that called a tool; its continuation answers the same turn.
    mgr = _manager()
    mgr._tool_call_turn_ids = {"r1": "user"}
    mgr._user_turn_serial_by_speech_id = {"r1": 1}
    mgr._link_tool_continuation("r1", "r2")
    mgr._user_turn_serial = 2
    assert tc.user_turn_serial_of(mgr, "r2") == 1


def test_a_continuation_of_an_unnoted_reply_keeps_its_user_turn(monkeypatch):
    # Gemini voice: the reply that called the tool has no entry yet (its id
    # rotated after the transcript); the user speaks again before the
    # continuation ends, while the continuation's id is current.
    from main_logic.core.turn import TurnMixin

    mgr = _manager()
    mgr._user_turn_serial = 1
    mgr._user_turn_serial_by_speech_id = {}
    mgr._tool_call_turn_ids = {"r1": "user"}
    mgr._link_tool_continuation("r1", "r2")
    mgr.current_speech_id = "r2"
    mgr._master_emotion = None
    mgr._turn_dispatcher = type("_Dispatcher", (), {"note_user_message": lambda self, **kw: None})()
    TurnMixin._note_user_turn(mgr, text="")
    assert mgr._user_turn_serial == 2
    assert tc.user_turn_serial_of(mgr, "r2") == 1
    # The continuation of a call of a turn she started is not pinned.
    mgr._tool_call_turn_ids["h1"] = "her"
    mgr._link_tool_continuation("h1", "h2")
    assert not tc.user_turn_serial_is_noted(mgr, "h2")


def test_a_carried_unnoted_reply_keeps_its_user_turn():
    from main_logic.core.turn import TurnMixin, _ReplyTurn

    turn = _Turn()
    turn._user_turn_serial = 1
    turn._user_turn_serial_by_speech_id = {}
    turn._assistant_turn_speech_id = None
    # A truncation recovery re-speaks the reply under a new id.
    turn._open_reply_turn = None
    turn.current_speech_id = "a2"
    TurnMixin._carry_reply_turn(turn, "a", reply_in_progress=True)
    # A hot swap moves the open reply.
    turn._open_reply_turn = _ReplyTurn(speech_id="b")
    turn.current_speech_id = "b2"
    TurnMixin._carry_reply_turn(turn, "b")
    turn._user_turn_serial = 2
    assert tc.user_turn_serial_of(turn, "a2") == 1
    assert tc.user_turn_serial_of(turn, "b2") == 1
    # A turn she started is not pinned.
    turn._open_reply_turn = None
    turn._assistant_turn_speech_id = "h"
    turn.current_speech_id = "h2"
    TurnMixin._carry_reply_turn(turn, "h", reply_in_progress=True)
    assert not tc.user_turn_serial_is_noted(turn, "h2")


def test_an_idle_hot_swap_leaves_the_next_user_turn_its_own_serial():
    # Native transcription without server VAD: the id current after a
    # response.done was never noted; an idle hot swap rotates it.
    from main_logic.core.turn import TurnMixin

    turn = _Turn()
    turn._user_turn_serial = 1
    turn._user_turn_serial_by_speech_id = {}
    turn._open_reply_turn = None
    turn._assistant_turn_speech_id = None
    turn.current_speech_id = "idle-2"
    TurnMixin._carry_reply_turn(turn, "idle-1")
    assert not tc.user_turn_serial_is_noted(turn, "idle-2")
    turn._master_emotion = None
    turn._turn_dispatcher = type("_Dispatcher", (), {"note_user_message": lambda self, **kw: None})()
    TurnMixin._note_user_turn(turn, text="")
    message: dict = {}
    turn.note(message, speech_id="idle-2")
    assert message["user_turn_serial"] == 2


def test_a_toolkit_call_notes_its_user_turn_on_arrival(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._user_turn_serial = 2
    mgr._user_turn_serial_by_speech_id = {"user-1": 2}
    _call(mgr, {"component": "music", "action": "stop"})
    assert [tc.call_serial(entry) for entry in mgr._turn_toolkit_outcomes] == [2]


def test_a_turn_closing_while_its_toolkit_call_runs_counts_the_call(monkeypatch):
    # Realtime: response.done can close the turn before the tool call returns.
    gate = asyncio.Event()

    async def resolve(song, artist):
        await gate.wait()
        return "ok", {"name": "晴天", "artist": "周杰伦", "url": "/api/music/play/netease/186016", "cover": "c.jpg"}

    from main_logic.toolkit import music as toolkit_music

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    mgr = _manager()
    mgr._register_toolkit_tool()
    from main_logic.core.turn import TurnMixin

    async def run():
        call = asyncio.ensure_future(mgr._on_tool_call(
            ToolCall(name=TOOLKIT_TOOL_NAME, arguments={"component": "music", "action": "play", "song": "晴天"}, call_id="c1"),
        ))
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        message: dict = {}
        TurnMixin._note_turn_toolkit_state(mgr, message)
        at_close = [list(entry) for entry in mgr._turn_toolkit_outcomes]
        gate.set()
        await call
        return message, at_close

    message, at_close = asyncio.run(run())
    assert message.get("toolkit_called") is True
    assert at_close == [[TOOLKIT_TOOL_NAME, tc.PENDING]]
    # The entry is filled in once the call returns.
    assert mgr._turn_toolkit_outcomes == [["music.play", "handed_to_player"]]
    # A call still running is not held as "not done" either.
    assert tc.followup_reason("claimed_done", ((TOOLKIT_TOOL_NAME, tc.PENDING),)) is None
    assert tc.followup_reason("promised", ((TOOLKIT_TOOL_NAME, tc.PENDING),)) is None


def test_a_call_cancelled_before_it_finished_counts_as_called_not_acted(monkeypatch):
    gate = asyncio.Event()

    async def resolve(song, artist):
        await gate.wait()

    from main_logic.toolkit import music as toolkit_music

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    mgr = _manager()
    mgr._register_toolkit_tool()

    async def run():
        call = asyncio.ensure_future(mgr._on_tool_call(
            ToolCall(name=TOOLKIT_TOOL_NAME, arguments={"component": "music", "action": "play", "song": "晴天"}, call_id="c1"),
        ))
        await asyncio.sleep(0.01)
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(run())
    assert mgr._turn_toolkit_outcomes == [[TOOLKIT_TOOL_NAME, tc.INTERRUPTED]]
    assert tc.followup_reason("promised", ((TOOLKIT_TOOL_NAME, tc.INTERRUPTED),)) is None
    assert tc.followup_reason("claimed_done", ((TOOLKIT_TOOL_NAME, tc.INTERRUPTED),)) == "not_done"


def test_a_call_cancelled_while_the_wait_bubble_lights_counts_as_called_not_acted():
    started = asyncio.Event()

    async def bubble(on):
        started.set()
        await asyncio.Event().wait()

    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._push_focus_thinking = bubble
    mgr._turn_has_spoken = False

    async def run():
        call = asyncio.ensure_future(mgr._on_tool_call(
            ToolCall(name=TOOLKIT_TOOL_NAME, arguments={"component": "music", "action": "stop"}, call_id="c1"),
        ))
        await started.wait()
        call.cancel()
        with pytest.raises(asyncio.CancelledError):
            await call

    asyncio.run(run())
    assert mgr._turn_toolkit_outcomes == [[TOOLKIT_TOOL_NAME, tc.INTERRUPTED]]
    # Nor is the turn marked as acted by it.
    assert not getattr(mgr, "_turn_provisional_acts", set())


def test_the_voice_mirror_of_a_notice_is_checked_like_the_notice():
    import inspect

    from main_logic.core.proactive import ProactiveMixin

    src = inspect.getsource(ProactiveMixin.enqueue_agent_callback)
    assert 'extra_entry["context_type"] = "toolkit"' in src
    mirror = {"context_type": "toolkit", "metadata": {"user_turn_serial": 5}}
    mgr = _Mgr(serial=6)
    assert not tc.notice_is_current(mgr, mirror)
    mgr._user_turn_serial = 5
    assert tc.notice_is_current(mgr, mirror)


def test_a_call_another_source_ran_is_no_toolkit_call_of_the_turn():
    assert tc.counted_calls([[TOOLKIT_TOOL_NAME, tc.NOT_COUNTED], ["music.play", "handed_to_player"]]) == [
        ["music.play", "handed_to_player"],
    ]


def test_two_calls_of_one_follow_up_reply_use_the_grant_once(monkeypatch):
    # Realtime runs the calls of one response side by side.
    gate = asyncio.Event()

    async def resolve(song, artist):
        await gate.wait()
        return "ok", {"name": song, "artist": "a", "url": "/api/music/play/netease/1", "cover": ""}

    from main_logic.toolkit import music as toolkit_music

    monkeypatch.setattr(toolkit_music, "_resolve_track", resolve)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "callback-1"
    mgr._toolkit_followup_grant = (mgr._user_turn_serial, float("inf"), "callback-1")

    async def run():
        calls = [
            asyncio.ensure_future(mgr._on_tool_call(ToolCall(
                name=TOOLKIT_TOOL_NAME, arguments={"component": "music", "action": "play", "song": song}, call_id=song,
            )))
            for song in ("晴天", "七里香")
        ]
        await asyncio.sleep(0.01)
        gate.set()
        return [(await c).output["status"] for c in calls]

    assert sorted(asyncio.run(run())) == ["handed_to_player", "not_user_turn"]


def test_every_user_input_moves_the_serial():
    from types import SimpleNamespace

    from main_logic.core.turn import TurnMixin

    # Check the ordering seen by downstream consumers, including inputs
    # without a speech ID and a new utterance under a previously used ID.
    mgr = _Mgr(serial=0)
    observed = []

    def on_input(**kwargs):
        observed.append((mgr._user_turn_serial, tc.grant_allows(mgr, "follow-up")))

    mgr._turn_dispatcher = SimpleNamespace(note_user_message=on_input)
    for sid in (None, "reply", "reply", "next"):
        mgr.current_speech_id = sid
        mgr._toolkit_followup_grant = (mgr._user_turn_serial, float("inf"), "follow-up")
        assert tc.grant_allows(mgr, "follow-up")
        TurnMixin._note_user_turn(mgr, text="Synthetic input")

    assert observed == [(1, False), (2, False), (3, False), (4, False)]
    assert tc.user_turn_serial_of(mgr, "reply") == 2
    assert tc.user_turn_serial_of(mgr, "next") == 4


# ---------------------------------------------------------------- the keyword gate


@pytest.mark.parametrize("lang, hit, miss", [
    ("zh", "放一首周杰伦的晴天", "今天晚饭吃什么好"),
    ("zh-TW", "播一首晴天給我聽", "今天晚餐吃什麼好"),
    ("en", "Play Shape of You by Ed Sheeran, put the song on", "What should I cook tonight?"),
    ("ja", "夜に駆けるを流して", "今日の晩ご飯何にしよう"),
    ("ko", "BTS의 Dynamite 틀어줘", "오늘 저녁 뭐 먹을까"),
    ("ru", "Включи «Группа крови»", "Что приготовить на ужин?"),
    ("es", "Pon Despacito de Luis Fonsi", "¿Qué hago de cena hoy?"),
    ("pt", "Toca Garota de Ipanema", "O que eu faço de jantar hoje?"),
])
def test_the_gate_lets_music_requests_in_and_dinner_out(lang, hit, miss):
    from utils.turn_check import looks_like_builtin_request

    assert lang in TOOLKIT_TURN_CHECK_CUES
    assert looks_like_builtin_request(hit)
    assert not looks_like_builtin_request(miss, "")
    # Her reply counts too.
    assert looks_like_builtin_request("好呀", "我放不了歌") if lang == "zh" else True


def test_the_gate_covers_every_locale():
    assert set(TOOLKIT_TURN_CHECK_CUES) == set(LOCALES)


def test_a_bound_grant_covers_the_turns_tool_continuation(monkeypatch):
    _resolved(monkeypatch)
    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr.current_speech_id = mgr._assistant_turn_speech_id = "callback-1"
    mgr._toolkit_followup_grant = (getattr(mgr, "_user_turn_serial", 0), float("inf"), "callback-1")
    # Realtime without server VAD: the response that called a tool ends and
    # the follow-up response runs under a new id continuing it.
    mgr._tool_call_turn_ids = {"callback-1": True}
    mgr._link_tool_continuation("callback-1", "callback-1-cont")
    mgr.current_speech_id = "callback-1-cont"
    assert tc.grant_allows(mgr, mgr._toolkit_turn_lineage("callback-1-cont"))
    assert _call(mgr, {"component": "music", "action": "play", "song": "晴天"}).output["status"] == "handed_to_player"


def test_only_a_reply_under_way_pins_an_unnoted_id_when_carried():
    # The truncation recovery re-speaks a reply under way; the hot swap may
    # be idle and relies on the open reply it moves.
    import inspect

    from main_logic.core.lifecycle import LifecycleMixin
    from main_logic.core.turn import TurnMixin

    calls = [
        line.strip() for line in inspect.getsource(TurnMixin).splitlines()
        if "self._carry_reply_turn(" in line
    ]
    assert calls == ["self._carry_reply_turn(replaced_speech_id, reply_in_progress=True)"]
    calls = [
        line.strip() for line in inspect.getsource(LifecycleMixin).splitlines()
        if "self._carry_reply_turn(" in line
    ]
    assert calls == ["self._carry_reply_turn(replaced_speech_id)"]


def test_screen_only_turn_does_not_suppress_builtin_turn_check(monkeypatch):
    from main_logic import screen_inspection
    from main_logic.core.turn import TurnMixin

    assert tc.counted_calls([("screen.overview", "captured")]) == []
    assert tc.followup_reason("promised", (("screen.overview", "captured"),)) == "not_called"
    assert tc.followup_reason("unable", (("screen.overview", "captured"),)) == "can_do"
    assert tc.followup_reason("claimed_done", (("screen.overview", "captured"),)) == "not_done"
    assert tc.counted_calls([("screen.overview", "captured"), ("music.status", "observation")]) == [
        ("music.status", "observation"),
    ]

    async def fake_read_screen(manager, arguments):
        return {
            "output": {"status": "captured", "snapshot_id": "snap-1", "kind": "overview"},
            "images": [],
            "is_error": False,
        }

    monkeypatch.setattr(screen_inspection, "read_screen", fake_read_screen)
    monkeypatch.setattr("main_logic.toolkit.screen.read_screen", fake_read_screen)

    mgr = _manager()
    mgr._register_toolkit_tool()
    mgr._user_turn_serial = 5

    # Successful screen read must not mark toolkit_called or acted_through_tools.
    ok = _call(mgr, {"component": "screen", "action": "overview"})
    assert ok.output["status"] == "captured"
    # Invalid screen arguments must not mark toolkit_called either.
    bad = _call(mgr, {"component": "screen", "action": "overview", "snapshot_id": "s1", "region": [0, 0, 1, 1]})
    assert bad.is_error is True and bad.output["reason"] == "invalid_request"

    assert mgr._turn_toolkit_outcomes == []
    assert mgr._turn_acted_through_tools is False
    message: dict = {}
    TurnMixin._note_turn_toolkit_state(mgr, message)
    assert message == {"user_turn_serial": 5}
    assert "toolkit_called" not in message
