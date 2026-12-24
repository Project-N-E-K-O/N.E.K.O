"""Boundary tests for the one-shot cat return episode transport."""

import asyncio
import json
import math

import pytest

import main_logic.core.lifecycle as lifecycle_module
import main_routers.websocket_router as websocket_router
from fastapi import WebSocketDisconnect

from main_logic.core.lifecycle import LifecycleMixin
from main_routers.websocket_router import _normalize_cat_greeting_check
from tests.fake_clock import patch_module_clock


def test_text_ingress_is_stamped_before_async_dispatch(monkeypatch):
    # The telemetry time.time() is read inside websocket_router._stamp_user_input_ingress.
    patch_module_clock(monkeypatch, websocket_router, time=lambda: 123.5)
    original = {"input_type": "text", "data": "hello"}

    stamped = websocket_router._stamp_user_input_ingress(original)

    assert stamped["_user_input_ingress_time"] == 123.5
    assert "_user_input_ingress_time" not in original
    already_stamped = {
        "input_type": "text",
        "_user_input_ingress_time": 999_999_999_999.0,
    }
    restamped = websocket_router._stamp_user_input_ingress(already_stamped)
    assert restamped["_user_input_ingress_time"] == 123.5
    assert already_stamped["_user_input_ingress_time"] == 999_999_999_999.0
    avatar = {"action": "avatar_interaction", "interactionId": "tap-1"}
    stamped_avatar = websocket_router._stamp_user_input_ingress(avatar)
    assert stamped_avatar["_user_input_ingress_time"] == 123.5
    assert "_user_input_ingress_time" not in avatar
    audio = {"input_type": "audio", "data": []}
    assert websocket_router._stamp_user_input_ingress(audio) is audio


def test_live_visual_ingress_is_restamped_before_async_dispatch(monkeypatch):
    patch_module_clock(monkeypatch, websocket_router, monotonic=lambda: 456.25)
    supplied = {
        "input_type": "screen",
        "data": "frame",
        "_visual_input_ingress_time": 999_999.0,
    }

    stamped = websocket_router._stamp_user_input_ingress(supplied)

    assert stamped["_visual_input_ingress_time"] == 456.25
    assert supplied["_visual_input_ingress_time"] == 999_999.0


def test_avatar_ingress_failure_isolated_from_websocket_loop():
    class FailingManager:
        @staticmethod
        def note_avatar_interaction_ingress(_message):
            raise RuntimeError("boom")

    reserved = websocket_router._reserve_avatar_interaction_ingress(
        FailingManager(),
        {"action": "avatar_interaction"},
        character_name="Test",
    )

    assert reserved is False


@pytest.mark.parametrize(
    ("input_type", "data"),
    (
        ("text", "hello"),
        ("avatar_drop_image", "data:image/png;base64,abc"),
        ("user_image", "data:image/png;base64,xyz"),
    ),
)
def test_one_shot_engagement_is_visible_before_stream_routing(input_type, data):
    class Manager:
        def __init__(self):
            self.engagement_times = []

        def note_stream_input_ingress(self, message):
            self.engagement_times.append(message["_user_input_ingress_time"])
            return True

    manager = Manager()
    message = {
        "input_type": input_type,
        "data": data,
        "_user_input_ingress_time": 123.5,
    }

    recorded = websocket_router._record_stream_engagement_ingress(
        manager,
        message,
        character_name="Test",
    )

    assert recorded is True
    assert manager.engagement_times == [123.5]


class _GoodbyeCycleState(LifecycleMixin):
    lanlan_name = "Test"
    goodbye_silent = False
    goodbye_silent_reason = ""
    goodbye_silent_updated_at = 0.0
    goodbye_silent_started_monotonic = 0.0
    goodbye_silent_completed_duration = None

    def _park_proactive_for_goodbye(self):
        pass


def test_goodbye_cycle_duration_is_server_timed_and_consumed_once(monkeypatch):
    monotonic_values = iter((100.0, 112.0))
    patch_module_clock(monkeypatch, lifecycle_module, monotonic=lambda: next(monotonic_values))
    state = _GoodbyeCycleState()

    state.set_goodbye_silent(True, "goodbye")
    state.set_goodbye_silent(True, "reconnect")
    state.set_goodbye_silent(False, "return")

    assert state.consume_goodbye_cycle_duration() == 12.0
    assert state.consume_goodbye_cycle_duration() is None

    never_started = _GoodbyeCycleState()
    never_started.set_goodbye_silent(False, "reconcile")
    assert never_started.consume_goodbye_cycle_duration() is None


def test_cat_greeting_router_uses_canonical_top_level_values_only():
    duration, tier, was_auto, episode = _normalize_cat_greeting_check({
        "cat_duration_seconds": 181.5,
        "tier": "  CAT2 ",
        "was_auto": True,
        "cat_memory_summary": {
            "duration_seconds": 999999,
            "entry": "manual",
            "final_tier": "cat3",
            "has_started_autonomous_action": True,
            "episode": {
                "kind": "rest_after_activity",
                "highlight": "played_yarn",
                "untrusted_text": "do not transport",
            },
        },
    })

    assert duration == 181.5
    assert tier == "cat2"
    assert was_auto is True
    assert episode == {"kind": "rest_after_activity", "highlight": "played_yarn"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (180, 180.0),
        (0, 0.0),
        (-1, 0.0),
        (7 * 24 * 3600 + 1, float(7 * 24 * 3600)),
        (True, 0.0),
        (False, 0.0),
        ("180", 0.0),
        (None, 0.0),
        (math.nan, 0.0),
        (math.inf, 0.0),
        (-math.inf, 0.0),
    ],
)
def test_cat_greeting_router_duration_accepts_only_finite_numbers(raw, expected):
    duration, _, _, _ = _normalize_cat_greeting_check({"cat_duration_seconds": raw})
    assert duration == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("cat1", "cat1"),
        (" CAT2 ", "cat2"),
        ("Cat3", "cat3"),
        ("cat4", ""),
        ("", ""),
        (True, ""),
        (["cat1"], ""),
        ({"tier": "cat1"}, ""),
    ],
)
def test_cat_greeting_router_tier_is_allowlisted(raw, expected):
    _, tier, _, _ = _normalize_cat_greeting_check({"tier": raw})
    assert tier == expected


@pytest.mark.parametrize("raw", [False, "false", "true", "1", 1, 0, [], {}, None])
def test_cat_greeting_router_only_literal_boolean_true_means_auto(raw):
    _, _, was_auto, _ = _normalize_cat_greeting_check({"was_auto": raw})
    assert was_auto is False


@pytest.mark.parametrize(
    ("raw_episode", "expected"),
    [
        ({"kind": "activity"}, {"kind": "activity"}),
        ({"kind": "activity", "highlight": "ate_snack"}, {"kind": "activity", "highlight": "ate_snack"}),
        ({"kind": "rest_after_activity"}, {"kind": "rest_after_activity"}),
        ({"kind": "rest_after_activity", "highlight": "small_move"}, {"kind": "rest_after_activity", "highlight": "small_move"}),
        ({"kind": "rested"}, {"kind": "rested"}),
    ],
)
def test_cat_greeting_router_accepts_only_valid_episode_combinations(raw_episode, expected):
    _, _, _, episode = _normalize_cat_greeting_check({
        "cat_memory_summary": {"episode": raw_episode},
    })
    assert episode == expected


@pytest.mark.parametrize(
    "raw_episode",
    [
        None,
        [],
        "activity",
        {"kind": "unknown"},
        {"kind": ["activity"]},
        {"kind": "activity", "highlight": "free text"},
        {"kind": "activity", "highlight": None},
        {"kind": "rested", "highlight": "social_ping"},
    ],
)
def test_cat_greeting_router_drops_invalid_episode_without_rejecting_the_check(raw_episode):
    duration, tier, was_auto, episode = _normalize_cat_greeting_check({
        "cat_duration_seconds": 240,
        "tier": "cat1",
        "was_auto": True,
        "cat_memory_summary": {"episode": raw_episode},
    })
    assert (duration, tier, was_auto) == (240.0, "cat1", True)
    assert episode is None


def test_cat_greeting_router_ignores_unrecognized_summary_fields_and_top_level_episode():
    _, _, _, episode = _normalize_cat_greeting_check({
        "episode": {"kind": "activity", "highlight": "played_yarn"},
        "cat_memory_summary": {
            "events": ["open", "text"],
            "scores": {"appetite": 100},
            "episode": {
                "kind": "activity",
                "highlight": "played_yarn",
                "coordinates": [1, 2],
            },
        },
    })
    assert episode == {"kind": "activity", "highlight": "played_yarn"}


def test_cat_greeting_router_ignores_non_object_summary():
    for summary in (None, [], "summary", 1):
        _, _, _, episode = _normalize_cat_greeting_check({"cat_memory_summary": summary})
        assert episode is None


def test_cat_greeting_router_ignores_obsolete_started_marker():
    _, _, _, episode = _normalize_cat_greeting_check({
        "cat_memory_summary": {
            "has_started_autonomous_action": True,
            "episode": {"kind": "activity", "highlight": "played_yarn"},
        },
    })
    assert episode == {"kind": "activity", "highlight": "played_yarn"}


def test_greeting_task_scheduler_coalesces_all_greeting_sources():
    async def scenario():
        websocket_router._greeting_tasks.clear()
        started = []
        release = asyncio.Event()

        async def greeting(kind):
            started.append(kind)
            await release.wait()

        try:
            assert websocket_router._schedule_greeting_task(
                "Test", "ordinary", lambda: greeting("ordinary"),
            ) is True
            # Different greeting sources must use the same per-character gate.
            assert websocket_router._schedule_greeting_task(
                "Test", "cat-return", lambda: greeting("cat-return"),
            ) is False

            await asyncio.sleep(0)
            assert started == ["ordinary"]

            release.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            assert "Test" not in websocket_router._greeting_tasks
        finally:
            release.set()
            for task in list(websocket_router._greeting_tasks.values()):
                task.cancel()
            websocket_router._greeting_tasks.clear()

    asyncio.run(scenario())


@pytest.mark.parametrize(
    ("server_duration", "expected_calls"),
    [
        (12.0, [(12.0, "", False, {"kind": "activity", "highlight": "ate_snack"})]),
        (None, []),
    ],
)
def test_cat_greeting_router_uses_one_server_cycle_and_canonical_episode(
    monkeypatch,
    server_duration,
    expected_calls,
):
    calls = []
    session_ids = {}

    class _Manager:
        pending_agent_callbacks = []
        websocket = None

        def set_user_language(self, _value):
            pass

        def consume_goodbye_cycle_duration(self):
            return server_duration

        def trigger_cat_greeting(self, duration, tier, was_auto, episode=None):
            calls.append((duration, tier, was_auto, episode))

            async def _done():
                return None

            return _done()

        async def cleanup(self, **_kwargs):
            return None

    class _WebSocket:
        client = "cat-greeting-router-test"

        def __init__(self):
            self._messages = [json.dumps({
                "action": "cat_greeting_check",
                "cat_duration_seconds": 9 * 24 * 3600,
                "tier": "cat4",
                "was_auto": "false",
                "cat_memory_summary": {
                    "duration_seconds": 1,
                    "entry": "auto",
                    "final_tier": "cat1",
                    "has_started_autonomous_action": True,
                    "episode": {
                        "kind": "activity",
                        "highlight": "ate_snack",
                        "raw_text": "must not reach the manager",
                    },
                },
            })]

        async def accept(self):
            return None

        async def receive_text(self):
            if self._messages:
                return self._messages.pop(0)
            raise WebSocketDisconnect()

    manager = _Manager()

    def _capture_task(coro):
        coro.close()
        return None

    monkeypatch.setattr(websocket_router, "get_config_manager", lambda: object())
    monkeypatch.setattr(websocket_router, "get_session_manager", lambda: {"Test": manager})
    monkeypatch.setattr(websocket_router, "get_session_id", lambda: session_ids)
    monkeypatch.setattr(websocket_router, "_fire_task", _capture_task)

    asyncio.run(websocket_router.websocket_endpoint(_WebSocket(), "Test"))

    assert calls == expected_calls
