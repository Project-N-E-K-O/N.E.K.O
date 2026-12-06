"""Player receipts: the buffering state and the NetEase song id."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest

from main_logic import music_playback
from main_logic.omni_realtime_client import OmniRealtimeClient


def _manager() -> SimpleNamespace:
    # A voice session: there routine receipts are still queued as passive
    # background, so the callback carries everything checked below. A text
    # session reads them through the listening tools instead
    # (tests/unit/test_music_listening_context.py).
    return SimpleNamespace(
        lanlan_name="YUI",
        session=OmniRealtimeClient.__new__(OmniRealtimeClient),
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
    )


def _receipt(state: str = "playing", **track) -> dict:
    return {
        "state": state,
        "playback_id": "player:1",
        "playback_window_id": "window:1",
        "playback_started_at": 100,
        "source": "proactive",
        "track": {"name": "大喜", "artist": "泠鸢yousa", **track},
    }


def test_buffering_is_a_passive_confirmed_state() -> None:
    manager = _manager()

    assert music_playback.handle_music_playback_state(manager, _receipt("playing")) is True
    assert music_playback.handle_music_playback_state(manager, _receipt("buffering")) is True
    callback = manager.enqueue_agent_callback.call_args.args[0]
    assert callback["metadata"]["state"] == "buffering"
    assert callback["success"] is True
    assert callback["delivery_mode"] == "passive"
    assert "缓冲" in callback["detail"] and "《大喜》" in callback["detail"]
    manager.submit_proactive_callback.assert_not_called()

    # The same buffering spell repeated (e.g. after a reconnect) is not news.
    assert music_playback.handle_music_playback_state(manager, _receipt("buffering")) is False
    assert music_playback.handle_music_playback_state(manager, _receipt("playing")) is True
    assert manager.enqueue_agent_callback.call_count == 3


def test_unknown_states_are_still_rejected() -> None:
    manager = _manager()
    assert music_playback.handle_music_playback_state(manager, _receipt("loading")) is False
    manager.enqueue_agent_callback.assert_not_called()


@pytest.mark.parametrize("state", ["playing", "buffering", "paused", "ended", "error"])
def test_netease_id_is_carried_into_the_callback(state: str) -> None:
    manager = _manager()
    assert music_playback.handle_music_playback_state(
        manager, _receipt(state, netease_id=2070160351)
    ) is True
    metadata = manager.enqueue_agent_callback.call_args.args[0]["metadata"]
    assert metadata["netease_id"] == 2070160351
    assert type(metadata["netease_id"]) is int


@pytest.mark.parametrize(
    "value",
    [None, True, False, 0, -7, 1.0, "123", "", 2**53, [123], {"id": 123}],
)
def test_anything_but_a_positive_integer_id_is_omitted(value) -> None:
    manager = _manager()
    assert music_playback.handle_music_playback_state(
        manager, _receipt("playing", netease_id=value)
    ) is True
    metadata = manager.enqueue_agent_callback.call_args.args[0]["metadata"]
    assert "netease_id" not in metadata


def test_largest_safe_integer_id_is_kept() -> None:
    manager = _manager()
    assert music_playback.handle_music_playback_state(
        manager, _receipt("playing", netease_id=2**53 - 1)
    ) is True
    assert manager.enqueue_agent_callback.call_args.args[0]["metadata"]["netease_id"] == 2**53 - 1


def test_receipt_without_track_id_still_works() -> None:
    manager = _manager()
    assert music_playback.handle_music_playback_state(manager, _receipt("playing")) is True
    assert "netease_id" not in manager.enqueue_agent_callback.call_args.args[0]["metadata"]
