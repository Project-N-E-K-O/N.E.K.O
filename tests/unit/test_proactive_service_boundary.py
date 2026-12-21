# -*- coding: utf-8 -*-

"""Boundary contracts for the proactive-chat service and HTTP adapter."""

from __future__ import annotations

import ast
import asyncio
import inspect
import json
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from config import APP_NAME
from main_logic import music_playback, music_requests
from main_logic.proactive_chat import (
    break_reminders,
    contracts,
    decisions,
    delivery,
    generation,
    mini_game_invite,
    music_recommendation,
    service,
    state,
)
from main_routers import system_router as system_router_facade
from main_routers.system_router import break_reminders as break_reminder_adapter
from main_routers.system_router import proactive_chat_flow

_CHARACTER_DATA = (
    "博士",
    "Yui",
    None,
    None,
    None,
    {},
    None,
    None,
    None,
)


def _imported_modules(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            modules.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            modules.add(node.module)
    return modules


def test_service_has_no_http_or_router_dependency() -> None:
    modules = _imported_modules(Path(service.__file__))

    forbidden = {
        module
        for module in modules
        if module == "fastapi"
        or module.startswith("fastapi.")
        or module == "main_routers"
        or module.startswith("main_routers.")
    }
    assert forbidden == set()


@pytest.mark.parametrize(
    ("channel", "expected_marker"),
    (
        ("anti_slack", "mark_anti_slack_used"),
        ("work_break", "mark_work_break_used"),
        ("work_break_game_invite", "mark_work_break_used"),
    ),
)
def test_repeat_suppressed_break_reminder_consumes_pending_source(
    channel: str,
    expected_marker: str,
) -> None:
    tracker = SimpleNamespace(
        mark_anti_slack_used=MagicMock(),
        mark_work_break_used=MagicMock(),
    )
    mgr = SimpleNamespace(_activity_tracker=tracker)

    service._consume_repeat_suppressed_break_reminder(
        mgr,
        character_name="Neko",
        channel=channel,
    )

    getattr(tracker, expected_marker).assert_called_once_with()
    other_marker = (
        "mark_work_break_used"
        if expected_marker == "mark_anti_slack_used"
        else "mark_anti_slack_used"
    )
    getattr(tracker, other_marker).assert_not_called()


def test_all_break_reminder_branches_consume_repeat_suppression() -> None:
    source = inspect.getsource(service.handle_proactive_chat)
    assert source.count("if reminder_delivery.repeat_suppressed:") == 3
    assert source.count("_consume_repeat_suppressed_break_reminder(") == 3


@pytest.mark.asyncio
async def test_break_reminder_router_adapter_preserves_tuple_contract(
    monkeypatch,
) -> None:
    domain_delivery = AsyncMock(
        return_value=break_reminders.BreakReminderDeliveryResult(
            delivered_text="起来活动一下吧。",
            proactive_sid="break-sid",
            repeat_suppressed=True,
        )
    )
    config_manager = object()
    monkeypatch.setattr(
        break_reminder_adapter,
        "_deliver_break_reminder_via_llm_domain",
        domain_delivery,
    )
    monkeypatch.setattr(
        break_reminder_adapter,
        "get_config_manager",
        lambda: config_manager,
    )

    result = await break_reminder_adapter._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=object(),
        system_prompt="prompt",
        channel="work_break",
        lang="zh",
    )

    assert result == ("起来活动一下吧。", "break-sid")
    assert isinstance(result, tuple)
    assert domain_delivery.await_args.kwargs["config_manager"] is config_manager


@pytest.mark.asyncio
@pytest.mark.parametrize("retired", [False, True], ids=("owned-round", "retired-round"))
async def test_break_reminder_respects_round_ownership(monkeypatch, retired) -> None:
    """A retired HTTP round's break reminder cannot advance the replacement round."""
    from main_logic.session_state import ProactivePhase, SessionStateMachine

    state_machine = SessionStateMachine("Neko")
    assert await state_machine.try_start_proactive(session=None, round_id="current-round")
    corpus = SimpleNamespace(apreload=AsyncMock())
    monkeypatch.setattr(break_reminders, "get_anti_repeat_corpus", lambda: corpus)
    monkeypatch.setattr(
        break_reminders,
        "create_chat_llm_async",
        AsyncMock(side_effect=RuntimeError("synthetic model failure")),
    )
    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True),
        current_speech_id="break-sid",
        state=state_machine,
        handle_new_message=AsyncMock(),
        last_user_message_time=None,
    )
    config_manager = SimpleNamespace(
        aget_model_api_config=AsyncMock(return_value={
            "model": "fake-model",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "fake-key",
            "provider_type": "openai_compatible",
        }),
    )
    round_id = "retired-round" if retired else "current-round"

    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=mgr,
        config_manager=config_manager,
        system_prompt="prompt",
        channel="work_break",
        lang="zh",
        round_id=round_id,
    )

    assert result == break_reminders.BreakReminderDeliveryResult()
    mgr.prepare_proactive_delivery.assert_awaited_once_with(
        min_idle_secs=10.0, round_id=round_id,
    )
    assert state_machine.phase is (
        ProactivePhase.PHASE1 if retired else ProactivePhase.PHASE2
    )
    assert state_machine.proactive_round_id == "current-round"


@pytest.mark.asyncio
@pytest.mark.parametrize("restart", [True, False], ids=("restarted", "owned"))
async def test_break_reminder_stops_when_round_retires_during_generation(
    monkeypatch, restart,
) -> None:
    """A restart mid-generation must not let the old reminder speak or commit."""
    from main_logic.session_state import SessionStateMachine

    state_machine = SessionStateMachine("Neko")
    assert await state_machine.try_start_proactive(session=None, round_id="old-round")
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = SimpleNamespace(
        triggered=False, match_count=0, considered_count=0, best_similarity=0.0,
        repeated_terms=(),
    )
    monkeypatch.setattr(break_reminders, "get_anti_repeat_corpus", lambda: corpus)
    monkeypatch.setattr(break_reminders, "_record_proactive_chat", MagicMock())
    mgr = SimpleNamespace(
        prepare_proactive_delivery=AsyncMock(return_value=True),
        current_speech_id="old-sid",
        state=state_machine,
        feed_tts_chunk=AsyncMock(return_value=True),
        finish_proactive_delivery=AsyncMock(return_value=True),
        handle_new_message=AsyncMock(),
        proactive_engagement_observation_started_at=100.0,
        last_user_message_time=None,
        last_user_engagement_time=None,
    )

    class RestartingLlm:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return None

        async def astream(self, _messages):
            yield SimpleNamespace(content="记得起来活动一下。")
            if not restart:
                return
            # Session restart, then a replacement round claims its own SID.
            await state_machine.reset(force=True)
            assert await state_machine.try_start_proactive(session=None, round_id="new-round")
            mgr.current_speech_id = "new-sid"
            yield SimpleNamespace(content="")

    monkeypatch.setattr(
        break_reminders, "create_chat_llm_async", AsyncMock(return_value=RestartingLlm()),
    )
    config_manager = SimpleNamespace(
        aget_model_api_config=AsyncMock(return_value={
            "model": "fake-model",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "fake-key",
            "provider_type": "openai_compatible",
        }),
    )

    result = await break_reminders._deliver_break_reminder_via_llm(
        character_name="Neko",
        mgr=mgr,
        config_manager=config_manager,
        system_prompt="prompt",
        channel="work_break",
        lang="zh",
        round_id="old-round",
    )

    if not restart:
        assert result.delivered_text == "记得起来活动一下。"
        # The core TTS/commit critical sections recheck the round themselves.
        assert mgr.feed_tts_chunk.await_args.kwargs["expected_round_id"] == "old-round"
        assert (
            mgr.finish_proactive_delivery.await_args.kwargs["expected_round_id"]
            == "old-round"
        )
        return
    assert result == break_reminders.BreakReminderDeliveryResult()
    mgr.feed_tts_chunk.assert_not_awaited()
    mgr.finish_proactive_delivery.assert_not_awaited()
    mgr.handle_new_message.assert_not_awaited()
    assert state_machine.proactive_round_id == "new-round"


@pytest.mark.parametrize(
    "module",
    (
        break_reminders,
        decisions,
        delivery,
        generation,
        mini_game_invite,
        music_recommendation,
        service,
        state,
    ),
)
def test_proactive_domain_logs_to_main_service(module) -> None:
    assert module.logger.name == f"{APP_NAME}.Main.{module.__name__}"


@pytest.mark.parametrize(
    ("value", "keyword", "song", "artist", "playlist", "source", "strict"),
    (
        ("source:liked", "", "", "", "", "liked", True),
        ("source：daily", "", "", "", "", "daily", True),
        ("playlist:夜间循环", "", "", "", "夜间循环", "auto", True),
        ("song:晴天|周杰伦", "晴天 周杰伦", "晴天", "周杰伦", "", "auto", True),
        ("personalized", "", "", "", "", "auto", False),
        ("周杰伦", "周杰伦", "", "", "", "auto", False),
    ),
)
def test_parse_music_request_directives(
    value,
    keyword,
    song,
    artist,
    playlist,
    source,
    strict,
) -> None:
    request = music_recommendation._parse_music_request(value)

    assert request.keyword == keyword
    assert request.song_name == song
    assert request.song_artist == artist
    assert request.playlist_name == playlist
    assert request.personalization_source == source
    assert request.strict is strict


@pytest.mark.asyncio
async def test_strict_music_request_does_not_fall_back(monkeypatch) -> None:
    fetch = AsyncMock(return_value={"success": False, "data": []})
    monkeypatch.setattr(music_recommendation, "fetch_music_content", fetch)

    result = await music_recommendation._fetch_music_with_fallback("source:liked")

    assert result is None
    fetch.assert_awaited_once()


@pytest.mark.asyncio
async def test_recent_user_query_skips_proactive_search(monkeypatch) -> None:
    scope = "YUI-query-dedupe"
    user_request = music_requests.MusicRequest(
        keyword="童年",
        song_name="童年",
    )
    music_requests.mark_music_request_query(scope, user_request)
    fetch = AsyncMock()
    monkeypatch.setattr(music_recommendation, "fetch_music_content", fetch)

    result = await music_recommendation._fetch_music_with_fallback(
        "童年",
        character_name=scope,
    )

    assert result is None
    fetch.assert_not_awaited()


@pytest.mark.asyncio
async def test_successful_proactive_query_is_remembered(monkeypatch) -> None:
    scope = "YUI-proactive-query"
    fetch = AsyncMock(
        return_value={
            "success": True,
            "data": [{"name": "童年", "url": "/api/music/play/netease/1"}],
        }
    )
    monkeypatch.setattr(music_recommendation, "fetch_music_content", fetch)

    result = await music_recommendation._fetch_music_with_fallback(
        "童年",
        character_name=scope,
    )

    assert result is not None
    assert result["_strict_song_request"] is False
    assert music_requests.was_music_request_recent(
        scope,
        music_requests.MusicRequest(keyword="童年"),
    )


@pytest.mark.asyncio
async def test_music_failsafe_only_applies_to_strict_song_request(
    monkeypatch,
) -> None:
    fuzzy_content = {
        "raw_data": {
            "best_match": {"status": "fuzzy"},
        }
    }

    normal_context = music_recommendation._build_music_dynamic_context(
        selected_music_link={"title": "Track"},
        music_content=fuzzy_content,
        is_playing_music=False,
        master_name="User",
        lang="zh",
    )
    fetch = AsyncMock(
        return_value={
            "success": True,
            "data": [{"name": "童年", "url": "/api/music/play/netease/1"}],
            "best_match": {"status": "fuzzy"},
        }
    )
    monkeypatch.setattr(music_recommendation, "fetch_music_content", fetch)
    strict_content, _ = await generation._fetch_phase1_followups(
        parsed={"music_keyword": "song:童年", "music_pass": False},
        has_music_task=True,
        has_meme_task=False,
        music_content=None,
        meme_content=None,
        proactive_lang="zh",
        character_name="YUI-fuzzy-data-flow",
    )
    strict_context = music_recommendation._build_music_dynamic_context(
        selected_music_link={"title": "Track"},
        music_content=strict_content,
        is_playing_music=False,
        master_name="User",
        lang="zh",
    )

    assert strict_content["raw_data"]["_strict_song_request"] is True
    assert "未找到与关键词精准匹配" not in normal_context
    assert "未找到与关键词精准匹配" in strict_context


@pytest.mark.asyncio
async def test_controlled_music_request_preserves_failure_reason() -> None:
    fetch = AsyncMock(
        return_value={
            "success": False,
            "error_code": "cookie_invalid",
            "data": [],
        }
    )

    result = await music_requests.fetch_music_request(
        music_requests.MusicRequest(personalization_source="liked"),
        fetcher=fetch,
        include_failure=True,
    )

    assert result["error_code"] == "cookie_invalid"


def test_music_playback_keeps_core_entrypoints_thin() -> None:
    core_dir = Path(__file__).parents[2] / "main_logic" / "core"
    streaming_source = (core_dir / "streaming.py").read_text(encoding="utf-8")
    turn_source = "\n".join(
        (core_dir / name).read_text(encoding="utf-8") for name in ("turn.py", "reply_turn.py")
    )
    tool_source = "\n".join(
        (core_dir / name).read_text(encoding="utf-8") for name in ("tool_calling.py", "tool_dispatch.py")
    )

    assert "music_request" not in streaming_source
    assert "music_request" not in turn_source
    assert "_execute_music_request" not in tool_source
    assert "music_playback" not in tool_source
    assert "play_music" not in tool_source


def test_confirmed_music_playback_stays_passive() -> None:
    manager = SimpleNamespace(
        lanlan_name="YUI",
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
        # Text session with the built-in toolkit: routine receipts stay in the record.
        _toolkit_is_builtin=lambda: True,
    )
    event = {
        "state": "playing",
        "playback_id": "player:1",
        "playback_window_id": "window:1",
        "playback_started_at": 100,
        "source": "proactive",
        "track": {"name": "大喜", "artist": "泠鸢yousa"},
    }

    assert music_playback.handle_music_playback_state(manager, event) is True
    # A routine receipt only updates the listening record the reply reads on
    # demand; it no longer brings the song into the next reply.
    manager.enqueue_agent_callback.assert_not_called()
    manager.submit_proactive_callback.assert_not_called()
    assert manager._music_confirmed_state["state"] == "playing"
    assert manager._music_confirmed_state["name"] == "大喜"
    assert manager._music_confirmed_state["artist"] == "泠鸢yousa"

    assert music_playback.handle_music_playback_state(manager, event) is False


def test_music_failure_is_passive_and_coalesced() -> None:
    manager = SimpleNamespace(
        lanlan_name="YUI",
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
    )

    assert music_playback.handle_music_playback_state(
        manager,
        {
            "state": "error",
            "playback_id": "player:2",
            "playback_window_id": "window:2",
            "playback_started_at": 200,
            "source": "proactive",
            "track": {"name": "勾指起誓", "artist": "洛天依"},
        },
    ) is True

    callback = manager.enqueue_agent_callback.call_args.args[0]
    assert callback["delivery_mode"] == "passive"
    assert callback["coalesce_key"] == "music-playback-state:YUI"
    manager.submit_proactive_callback.assert_not_called()


@pytest.mark.parametrize(
    ("reported_reason", "expected_reason"),
    (("load_timeout", "load_timeout"), ("secret conversation", "unknown")),
)
def test_music_playback_error_logs_only_sanitized_reason(
    monkeypatch,
    reported_reason: str,
    expected_reason: str,
) -> None:
    warning = MagicMock()
    monkeypatch.setattr(music_playback.logger, "warning", warning)
    manager = SimpleNamespace(
        lanlan_name="YUI",
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
    )

    assert music_playback.handle_music_playback_state(
        manager,
        {
            "state": "error",
            "reason": reported_reason,
            "playback_id": "player:error",
            "playback_window_id": "window:error",
            "playback_started_at": 250,
            "source": "proactive",
            "track": {"name": "Track", "artist": "Artist"},
        },
    ) is True

    callback = manager.enqueue_agent_callback.call_args.args[0]
    assert callback["metadata"]["failure_reason"] == expected_reason
    warning.assert_called_once_with(
        "[%s] 音乐播放器报告失败: reason=%s",
        "YUI",
        expected_reason,
    )
    if expected_reason == "unknown":
        assert reported_reason not in repr(warning.call_args)


def test_music_playback_keeps_current_owner_until_track_finishes() -> None:
    manager = SimpleNamespace(
        lanlan_name="YUI",
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
        # Text session with the built-in toolkit: routine receipts stay in the record.
        _toolkit_is_builtin=lambda: True,
    )
    event = {
        "state": "playing",
        "playback_id": "player:current",
        "playback_window_id": "window:current",
        "playback_started_at": 100,
        "source": "proactive",
    }

    assert music_playback.handle_music_playback_state(manager, event) is True

    event["state"] = "ended"
    assert music_playback.handle_music_playback_state(manager, event) is True
    assert manager._music_confirmed_state["state"] == "ended"
    assert manager._music_confirmed_state["playback_id"] == "player:current"
    manager.enqueue_agent_callback.assert_not_called()
    manager.submit_proactive_callback.assert_not_called()


def test_music_playback_rejects_stale_windows() -> None:
    manager = SimpleNamespace(
        lanlan_name="YUI",
        submit_proactive_callback=MagicMock(),
        enqueue_agent_callback=MagicMock(),
    )

    current_event = {
        "state": "playing",
        "playback_id": "player:new",
        "playback_window_id": "window:new",
        "playback_started_at": 200,
        "source": "proactive",
    }
    stale_window_event = {
        "state": "ended",
        "playback_id": "player:old",
        "playback_window_id": "window:old",
        "playback_started_at": 100,
        "source": "music_play_url",
    }
    assert music_playback.handle_music_playback_state(manager, current_event) is True
    assert music_playback.handle_music_playback_state(manager, stale_window_event) is False
    assert manager._music_confirmed_state["playback_id"] == "player:new"
    assert manager._music_confirmed_state["state"] == "playing"


def test_proactive_router_is_a_thin_ordered_adapter() -> None:
    source = inspect.getsource(proactive_chat_flow.proactive_chat)

    required_in_order = (
        "_validate_local_mutation_request",
        "aget_character_data",
        "request.json",
        "ProactiveChatCommand.from_payload",
        "handle_proactive_chat",
        "_adapt_result",
    )
    positions = [source.index(anchor) for anchor in required_in_order]
    assert positions == sorted(positions)

    orchestration_anchors = (
        "try_start_proactive",
        "_generate_phase2_stream",
        "_guard_phase2_output",
        "_commit_proactive_delivery",
        "_record_committed_delivery",
        "finish_proactive_delivery",
        "fetch_trending_content",
        "fetch_window_context_content",
    )
    assert not [anchor for anchor in orchestration_anchors if anchor in source]
    assert "JSONResponse" in inspect.getsource(proactive_chat_flow._adapt_result)
    service_source = inspect.getsource(service.handle_proactive_chat)
    assert ".websocket" not in service_source
    assert ".send_json(" not in service_source
    assert service_source.count("push_mini_game_invite_options(") >= 2


def test_music_dedupe_is_recorded_only_after_delivery_commit() -> None:
    source = inspect.getsource(service.handle_proactive_chat)

    commit = source.index("delivery_commit = await _commit_proactive_delivery(")
    committed = source.index("committed_delivery = delivery_commit.delivery")
    mark_played = source.index("mark_music_as_played(")
    record = source.index("recorded_result = await _record_committed_delivery(")
    assert commit < committed < mark_played < record
    assert "committed_delivery.is_music_used" in source
    assert "committed_delivery.delivered_music_link" in source
    assert "mark_music_as_played(track)" not in inspect.getsource(
        music_recommendation._select_music_recommendation
    )


def test_music_selection_trims_skipped_tracks_before_delivery_fallback() -> None:
    tracks = [
        {
            "name": "easy hiphop",
            "artist": "VibeDepot",
            "url": "https://freemusicarchive.org/track/easy-hiphop/stream/",
        },
        {
            "name": "Nocturne in B flat minor",
            "artist": "Pianist A",
            "url": "https://dl.musopen.org/nocturne-flat.mp3",
        },
        {
            "name": "Left Track",
            "artist": "Singer",
            "url": "/api/music/play/netease/123",
        },
        {
            "name": "calm hiphop",
            "artist": "VibeDepot",
            "url": "https://freemusicarchive.org/track/calm-hiphop/stream/",
        },
        {
            "name": "Nocturne in B minor",
            "artist": "Pianist B",
            "url": "https://dl.musopen.org/nocturne-minor.mp3",
        },
    ]
    skipped_urls = {track["url"] for track in tracks[:3]}
    music_content = {
        "formatted_content": "music candidates",
        "raw_data": {"success": True, "data": tracks},
    }

    selection = music_recommendation._select_music_recommendation(
        music_content,
        lang="en",
        source_hash=lambda url, _title: url,
        should_skip_source=lambda key: key in skipped_urls,
        character_name="YUI",
    )

    assert selection.link["title"] == "calm hiphop"
    assert [
        track["name"] for track in selection.content["raw_data"]["data"]
    ] == ["calm hiphop", "Nocturne in B minor"]

    source_links = [selection.link]
    appended = music_recommendation._append_music_recommendations(
        source_links,
        selection.content,
    )

    assert appended == 1
    assert [link["title"] for link in source_links] == [
        "calm hiphop",
        "Nocturne in B minor",
    ]


def test_proactive_command_parses_music_occupied() -> None:
    command = contracts.ProactiveChatCommand.from_payload(
        {"is_music_occupied": True}
    )

    assert command.is_music_occupied is True


def _wire_router_dependencies(monkeypatch, handle_result) -> tuple[object, object]:
    config_manager = SimpleNamespace(
        aget_character_data=AsyncMock(return_value=_CHARACTER_DATA),
    )
    session_manager = SimpleNamespace()
    monkeypatch.setattr(
        proactive_chat_flow,
        "_validate_local_mutation_request",
        lambda request: None,
    )
    monkeypatch.setattr(
        proactive_chat_flow,
        "get_config_manager",
        lambda: config_manager,
    )
    monkeypatch.setattr(
        proactive_chat_flow,
        "get_session_manager",
        lambda: session_manager,
    )
    monkeypatch.setattr(
        proactive_chat_flow.proactive_service,
        "handle_proactive_chat",
        handle_result,
    )
    return config_manager, session_manager


@pytest.mark.asyncio
@pytest.mark.parametrize("status_code", (200, 409, 500, 504))
async def test_router_adapts_service_status_and_body_verbatim(
    monkeypatch,
    status_code: int,
) -> None:
    body = {"status_marker": status_code, "nested": {"preserved": True}}
    handle = AsyncMock(
        return_value=contracts.ProactiveChatResult(
            body=body,
            status_code=status_code,
        )
    )
    config_manager, session_manager = _wire_router_dependencies(
        monkeypatch,
        handle,
    )
    request = SimpleNamespace(
        json=AsyncMock(return_value={"lanlan_name": "Yui"}),
    )

    response = await proactive_chat_flow.proactive_chat(request)

    assert response.status_code == status_code
    assert json.loads(response.body) == body
    command = handle.await_args.args[0]
    kwargs = handle.await_args.kwargs
    assert command == contracts.ProactiveChatCommand.from_payload(
        {"lanlan_name": "Yui"}
    )
    assert kwargs["config_manager"] is config_manager
    assert kwargs["session_manager"] is session_manager
    assert kwargs["character_data"] == _CHARACTER_DATA
    assert (
        kwargs["break_config_manager_provider"]
        is proactive_chat_flow.get_config_manager
    )
    assert (
        kwargs["meme_proxy_candidate_fetchable"]
        is proactive_chat_flow._meme_proxy_candidate_fetchable
    )


@pytest.mark.asyncio
async def test_router_snapshots_character_data_before_reading_payload(
    monkeypatch,
) -> None:
    handle = AsyncMock(
        return_value=contracts.ProactiveChatResult(body={"success": True})
    )
    config_manager, _ = _wire_router_dependencies(monkeypatch, handle)
    mutable_character_data = list(_CHARACTER_DATA)
    config_manager.aget_character_data.return_value = mutable_character_data

    async def _read_payload():
        mutable_character_data[0] = "mutated-during-body-read"
        return {"lanlan_name": "Yui"}

    request = SimpleNamespace(json=AsyncMock(side_effect=_read_payload))

    await proactive_chat_flow.proactive_chat(request)

    assert handle.await_args.kwargs["character_data"][0] == "博士"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("character_data", "expected_detail"),
    (
        ([None] * 8, "not enough values to unpack (expected 9, got 8)"),
        ([None] * 10, "too many values to unpack (expected 9)"),
    ),
)
async def test_router_unpacks_character_data_before_reading_payload(
    monkeypatch,
    character_data,
    expected_detail: str,
) -> None:
    handle = AsyncMock()
    config_manager, _ = _wire_router_dependencies(monkeypatch, handle)
    config_manager.aget_character_data.return_value = character_data
    request = SimpleNamespace(json=AsyncMock(return_value={"lanlan_name": "Yui"}))

    response = await proactive_chat_flow.proactive_chat(request)

    assert response.status_code == 500
    assert json.loads(response.body)["detail"] == expected_detail
    request.json.assert_not_awaited()
    handle.assert_not_awaited()


@pytest.mark.asyncio
async def test_router_maps_pre_service_timeout_to_504(monkeypatch) -> None:
    handle = AsyncMock()
    _wire_router_dependencies(monkeypatch, handle)
    request = SimpleNamespace(json=AsyncMock(side_effect=asyncio.TimeoutError))

    response = await proactive_chat_flow.proactive_chat(request)

    assert response.status_code == 504
    assert json.loads(response.body) == {
        "success": False,
        "reason_code": contracts.PROACTIVE_REASON_ERROR_TIMEOUT,
        "stage": contracts.PROACTIVE_STAGE_RUNTIME_ERROR,
        "error": "AI处理超时",
    }
    handle.assert_not_awaited()


@pytest.mark.asyncio
async def test_router_maps_pre_service_failure_to_500(monkeypatch) -> None:
    handle = AsyncMock()
    _wire_router_dependencies(monkeypatch, handle)
    request = SimpleNamespace(json=AsyncMock(side_effect=RuntimeError("bad json")))

    response = await proactive_chat_flow.proactive_chat(request)

    assert response.status_code == 500
    assert json.loads(response.body) == {
        "success": False,
        "reason_code": contracts.PROACTIVE_REASON_ERROR_INTERNAL,
        "stage": contracts.PROACTIVE_STAGE_RUNTIME_ERROR,
        "error": "服务器内部错误",
        "detail": "bad json",
    }
    handle.assert_not_awaited()


@pytest.mark.asyncio
async def test_router_preserves_malformed_list_error_detail(monkeypatch) -> None:
    handle = AsyncMock()
    _wire_router_dependencies(monkeypatch, handle)
    request = SimpleNamespace(json=AsyncMock(return_value=[]))

    response = await proactive_chat_flow.proactive_chat(request)

    assert response.status_code == 500
    body = json.loads(response.body)
    assert body["reason_code"] == contracts.PROACTIVE_REASON_ERROR_INTERNAL
    assert body["detail"] == "'list' object has no attribute 'get'"
    handle.assert_not_awaited()


@pytest.mark.asyncio
async def test_service_missing_manager_returns_domain_result() -> None:
    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Missing"),
        config_manager=SimpleNamespace(),
        session_manager=SimpleNamespace(get=lambda character_name: None),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda character_name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    assert type(result) is contracts.ProactiveChatResult
    assert result.status_code == 404
    assert result.body == {
        "success": False,
        "reason_code": contracts.PROACTIVE_REASON_ERROR_CHARACTER_NOT_FOUND,
        "stage": contracts.PROACTIVE_STAGE_ENTRY_GUARD,
        "error": "角色 Missing 不存在",
    }


@pytest.mark.asyncio
@pytest.mark.parametrize('exit_kind', ['cancel', 'timeout', 'error', 'busy'])
async def test_service_retires_only_its_screenshot_id_on_abnormal_exit(monkeypatch, exit_kind):
    from main_logic.session_state import SessionStateMachine
    from utils import preferences

    state_machine = SessionStateMachine('Yui')
    manager = SimpleNamespace(is_active=False, state=state_machine,
                              _proactive_screenshot_request_id=None)
    if exit_kind == 'busy':
        await state_machine.try_start_proactive(session=None)
        manager._proactive_screenshot_request_id = 'running-round'
    monkeypatch.setattr(preferences, 'ais_privacy_mode_enabled', AsyncMock(return_value=False))
    observed_ids = []

    def interrupt(_privacy):
        observed_ids.append(manager._proactive_screenshot_request_id)
        if exit_kind == 'cancel':
            raise asyncio.CancelledError()
        if exit_kind == 'timeout':
            raise asyncio.TimeoutError()
        raise RuntimeError('synthetic service interruption')

    monkeypatch.setattr(service, '_should_fetch_activity_snapshot', interrupt)
    pending = service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name='Yui'),
        config_manager=SimpleNamespace(), session_manager={'Yui': manager},
        character_data=_CHARACTER_DATA, game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
    )
    if exit_kind == 'cancel':
        with pytest.raises(asyncio.CancelledError):
            await pending
    else:
        result = await pending
        assert result.status_code == {'timeout': 504, 'error': 500, 'busy': 409}[exit_kind]
    assert manager._proactive_screenshot_request_id == ('running-round' if exit_kind == 'busy' else None)
    assert state_machine.phase.value == ('phase1' if exit_kind == 'busy' else 'idle')
    assert bool(observed_ids) is (exit_kind != 'busy')
    assert all(observed_ids)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    (
        "request_language",
        "render_language",
        "manager_language",
        "manager_explicit",
        "expected_language",
    ),
    (
        (None, "ja", "en", False, "ja"),
        (None, "ja", "zh-TW", True, "zh-TW"),
        ("pt", "ja", "zh-TW", True, "pt"),
    ),
)
async def test_voice_fast_path_passes_request_locale_without_mutating_manager(
    monkeypatch,
    request_language,
    render_language,
    manager_language,
    manager_explicit,
    expected_language,
) -> None:
    class _VoiceSession:
        pass

    monkeypatch.setattr(service, "OmniRealtimeClient", _VoiceSession)
    monkeypatch.setattr(
        service,
        "_advance_mini_game_invite_entry",
        lambda *_args, **_kwargs: None,
    )
    trigger = AsyncMock(return_value=False)
    manager = SimpleNamespace(
        is_active=True,
        session=_VoiceSession(),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        state=SimpleNamespace(can_start_proactive=lambda *, session: True),
        trigger_voice_proactive_nudge=trigger,
        user_language=manager_language,
        _user_language_explicit=manager_explicit,
        _conversation_render_language=None,
    )
    original_language_state = (
        manager.user_language,
        manager._user_language_explicit,
        manager._conversation_render_language,
    )

    await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(
            lanlan_name="Yui",
            voice_mode=True,
            i18n_language=request_language,
            render_language=render_language,
        ),
        config_manager=SimpleNamespace(),
        session_manager=SimpleNamespace(get=lambda _character_name: manager),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _character_name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    trigger.assert_awaited_once_with(
        language=expected_language, allow_vision=True, vision_consent_epoch=0,
    )
    assert (
        manager.user_language,
        manager._user_language_explicit,
        manager._conversation_render_language,
    ) == original_language_state


@pytest.mark.asyncio
async def test_voice_fast_path_switch_off_during_entry_awaits_ends_the_nudge_vision(
    monkeypatch,
) -> None:
    """A switch-off while the request awaits the mini-game invite push (#3800).

    The nudge must judge vision against the epoch the request started under;
    re-reading the epoch at the nudge would take the invalidated one as its
    new baseline and still let the cached frame out.
    """
    class _VoiceSession:
        pass

    monkeypatch.setattr(service, "OmniRealtimeClient", _VoiceSession)
    monkeypatch.setattr(
        service,
        "_advance_mini_game_invite_entry",
        lambda *_args, **_kwargs: SimpleNamespace(session_id="s", action="dismissed"),
    )
    manager = SimpleNamespace(
        is_active=True,
        session=_VoiceSession(),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        state=SimpleNamespace(can_start_proactive=lambda *, session: True),
        user_language="en",
        _user_language_explicit=False,
        _conversation_render_language=None,
        _proactive_vision_enabled=True,
        _proactive_vision_revocation_epoch=0,
    )
    seen: list = []

    async def _nudge(**kwargs):
        # Same baseline rule as LLMSessionManager.trigger_voice_proactive_nudge.
        epoch = kwargs.get("vision_consent_epoch")
        if epoch is None:
            epoch = manager._proactive_vision_revocation_epoch
        seen.append(
            kwargs["allow_vision"]
            and manager._proactive_vision_revocation_epoch == epoch
        )
        return False

    manager.trigger_voice_proactive_nudge = _nudge

    async def _push_resolved(mgr, **_kwargs):
        # The user turns Screen Share off while this push is awaited.
        from main_logic.core import LLMSessionManager

        LLMSessionManager.invalidate_proactive_vision_rounds(mgr)

    await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(
            lanlan_name="Yui",
            voice_mode=True,
            enabled_modes=["vision"],
            enabled_modes_provided=True,
        ),
        config_manager=SimpleNamespace(),
        session_manager=SimpleNamespace(get=lambda _character_name: manager),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _character_name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=_push_resolved,
    )

    assert manager._proactive_vision_revocation_epoch == 1
    assert seen == [False]



@pytest.mark.parametrize(
    ("name", "canonical"),
    (
        ("build_proactive_response", decisions.build_proactive_response),
        ("_open_threads_for_activity_state", service._open_threads_for_activity_state),
        ("_render_followup_topic_hooks", service._render_followup_topic_hooks),
        ("_resolve_proactive_locale", service._resolve_proactive_locale),
        ("_resolve_topic_hook_locale", service._resolve_topic_hook_locale),
    ),
)
def test_compatibility_helpers_preserve_object_identity(name, canonical) -> None:
    assert getattr(proactive_chat_flow, name) is canonical
    assert getattr(system_router_facade, name) is canonical


def test_locale_helpers_accept_legacy_data_keyword_from_all_import_paths() -> None:
    mgr = SimpleNamespace(user_language="zh-CN")

    for resolver in (
        service._resolve_proactive_locale,
        proactive_chat_flow._resolve_proactive_locale,
        system_router_facade._resolve_proactive_locale,
    ):
        assert resolver(data={"language": "en"}, mgr=mgr) == "en"
        assert resolver(
            data={"render_language": "zh-CN"},
            mgr=mgr,
            fmt="prompt",
        ) == "zh"
        assert resolver(
            data={"render_language": "zh-TW"},
            mgr=mgr,
            fmt="prompt",
        ) == "zh-TW"

    for resolver in (
        service._resolve_topic_hook_locale,
        proactive_chat_flow._resolve_topic_hook_locale,
        system_router_facade._resolve_topic_hook_locale,
    ):
        assert resolver(data={"language": "zh-TW"}, mgr=mgr, fallback="zh") == "zh-TW"


def test_topic_hook_locale_uses_render_language_without_declaring_it(monkeypatch) -> None:
    mgr = SimpleNamespace(user_language="en", _user_language_explicit=False)
    data = {"render_language": "zh-TW"}
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")

    assert service._resolve_topic_hook_locale(data, mgr, fallback="zh-CN") == "zh-TW"
    assert service._resolve_declared_topic_hook_locale(data, mgr) is None
    assert service._new_dialog_locale_params(data, mgr) == {
        "render_language": "zh-TW",
    }


def test_safe_fire_proactive_done_is_exported_from_legacy_paths() -> None:
    assert (
        system_router_facade._safe_fire_proactive_done
        is proactive_chat_flow._safe_fire_proactive_done
    )


@pytest.mark.asyncio
async def test_safe_fire_proactive_done_preserves_legacy_scope_contract() -> None:
    done_event = object()
    fire = AsyncMock()
    scope = {
        "mgr": SimpleNamespace(state=SimpleNamespace(fire=fire)),
        "_SE": SimpleNamespace(PROACTIVE_DONE=done_event),
    }

    await proactive_chat_flow._safe_fire_proactive_done(scope)

    fire.assert_awaited_once_with(done_event)


@pytest.mark.asyncio
async def test_safe_fire_proactive_done_noops_before_start_or_after_done() -> None:
    fire = AsyncMock()
    populated_scope = {
        "mgr": SimpleNamespace(state=SimpleNamespace(fire=fire)),
        "_SE": SimpleNamespace(PROACTIVE_DONE=object()),
        "_proactive_done_emitted": True,
    }

    await proactive_chat_flow._safe_fire_proactive_done({})
    await proactive_chat_flow._safe_fire_proactive_done(populated_scope)

    fire.assert_not_awaited()


@pytest.mark.asyncio
async def test_safe_fire_proactive_done_swallows_and_logs_fire_errors(
    monkeypatch,
) -> None:
    warning = MagicMock()
    monkeypatch.setattr(proactive_chat_flow.logger, "warning", warning)
    scope = {
        "mgr": SimpleNamespace(
            state=SimpleNamespace(
                fire=AsyncMock(side_effect=RuntimeError("done failed")),
            )
        ),
        "_SE": SimpleNamespace(PROACTIVE_DONE=object()),
    }

    await proactive_chat_flow._safe_fire_proactive_done(scope)

    warning.assert_called_once()
    assert warning.call_args.args[0] == "safe_fire_proactive_done 异常: %s"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["granted", "revoked-before", "revoked-during", "unreadable", "no-vision-modes"],
)
async def test_screen_and_window_sources_follow_live_vision_consent(monkeypatch, case) -> None:
    """A revocation while the POST is in flight must stop server-side screen/window reads."""
    from utils import preferences

    consent = {"enabled": case != "revoked-before"}
    settings_reads = []

    async def load_settings(*, strict=False):
        settings_reads.append(strict)
        if case == "unreadable":
            raise OSError("synthetic unreadable preferences")
        return {"proactiveVisionEnabled": True}

    monkeypatch.setattr(preferences, "aload_global_conversation_settings", load_settings)
    collected_modes = []

    async def fake_collect(*, command, enabled_modes, character_name, log, community_locale=None):
        collected_modes.append(list(enabled_modes))
        if case == "revoked-during":
            consent["enabled"] = False
        return {mode: {"formatted_content": mode} for mode in enabled_modes}

    monkeypatch.setattr(service, "collect_proactive_sources", fake_collect)
    requested = ["news"] if case == "no-vision-modes" else ["vision", "window", "news"]

    modes, sources, withheld = await service._collect_sources_under_vision_consent(
        command=contracts.ProactiveChatCommand(lanlan_name="Yui"),
        enabled_modes=requested,
        character_name="Yui",
        vision_consent_check=lambda: consent["enabled"],
    )
    assert withheld is (case not in ("granted", "no-vision-modes"))

    if case in ("granted", "no-vision-modes"):
        assert collected_modes == [requested]
        assert modes == requested
        assert set(sources) == set(requested)
    elif case == "revoked-during":
        assert collected_modes == [requested], "the read had already started"
        assert set(sources) == {"news"}
    else:
        assert collected_modes == [["news"]], "the screen and window are never read"
        assert modes == ["news"]
        assert set(sources) == {"news"}
    if case == "no-vision-modes":
        assert settings_reads == [], "text-only rounds do not depend on vision consent"
    elif case not in ("revoked-before",):
        assert settings_reads and all(settings_reads), "consent is read strictly"


def test_service_collects_sources_only_through_the_vision_consent_gate() -> None:
    handler_source = inspect.getsource(service.handle_proactive_chat)
    assert "_collect_sources_under_vision_consent(" in handler_source
    assert "collect_proactive_sources(" not in handler_source


def test_service_rechecks_vision_consent_at_every_later_model_and_commit_boundary() -> None:
    """Screen/window material collected earlier must not outlive a revocation."""
    source = inspect.getsource(service.handle_proactive_chat)
    withhold = source.index('stage="Phase 1 前"')
    phase1 = source.index("_run_unified_phase1(")
    phase2 = source.index("_run_phase2_generation(")
    commit_check = source.index("vision consent revoked before delivery")
    commit = source.index("_commit_proactive_delivery(")
    assert withhold < phase1 < phase2 < commit_check < commit
    phase1_call = source[phase1:source.index(")", source.index("vision_consent_required", phase1))]
    assert "live_consent_check=vision_consent_check" in phase1_call
    assert 'vision_consent_required="window" in sources' in phase1_call
    assert "vision_consent_required=round_uses_vision_material" in source[phase2:commit_check]
    assert (
        "if round_uses_vision_material and await _vision_consent_declined(vision_consent_check):"
        in source[phase2:commit_check]
    )
    assert "await _withhold_revoked_vision_sources(" in source[withhold - 200:withhold]
    # Consent removing every source is a privacy pass, not a 500 source failure.
    assert "vision consent revoked; no other source" in source


@pytest.mark.asyncio
@pytest.mark.parametrize("declined", [False, True])
async def test_withhold_revoked_vision_sources_keeps_other_sources(monkeypatch, declined) -> None:
    from utils import preferences

    monkeypatch.setattr(
        preferences, "aload_global_conversation_settings",
        AsyncMock(return_value={"proactiveVisionEnabled": True}),
    )
    sources = {"vision": {}, "window": {}, "news": {}}

    withheld = await service._withhold_revoked_vision_sources(
        sources, lambda: not declined, character_name="Yui", stage="test",
    )

    assert withheld is declined
    assert set(sources) == ({"news"} if declined else {"vision", "window", "news"})

@pytest.mark.asyncio
@pytest.mark.parametrize("auth_status", [None, 401, 403, 200])
@pytest.mark.parametrize(
    ("request_locale", "render_locale", "manager_locale", "explicit", "expected"),
    [
        ("ja", None, "en", False, "ja"),
        (None, "ja", "en", False, "ja"),
        (None, "ja", "zh-TW", True, "zh-TW"),
        ("pt", "ja", "zh-TW", True, "pt"),
        ("undefined", None, "zh-TW", True, "zh-TW"),
        (None, None, "ko", False, "ko"),
        (None, None, None, False, "en"),
    ],
)
async def test_community_source_uses_round_locale_through_http(
    monkeypatch, auth_status, request_locale, render_locale, manager_locale, explicit, expected,
):
    import httpx2 as httpx
    from utils.web_scraper import trending_content

    # Coverage can preload the compatibility facade before the collector is
    # imported. Patch the dependency captured by that collector, so this test
    # cannot fall through to the real credential loader of an older module instance.
    source_fetch = service.collect_proactive_sources.__globals__["_fetch_source"]
    feed_globals = source_fetch.__globals__["fetch_neko_community_feed"].__globals__

    requests = []

    def handle(request):
        requests.append(request)
        if "Authorization" in request.headers and auth_status != 200:
            return httpx.Response(auth_status)
        return httpx.Response(200, json={"items": [{"id": "card", "title": "Recommended"}]})

    command = contracts.ProactiveChatCommand(
        i18n_language=request_locale, render_language=render_locale,
    )
    manager = SimpleNamespace(user_language=manager_locale, _user_language_explicit=explicit)
    transport = httpx.MockTransport(handle)
    isolated = httpx.AsyncClient(transport=transport)
    async with httpx.AsyncClient(transport=transport) as shared:
        monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
        monkeypatch.setattr(trending_content, "get_global_language_full", lambda: "en")
        monkeypatch.setitem(feed_globals, "get_external_http_client", lambda: shared)
        monkeypatch.setitem(feed_globals, "_neko_community_access_token", AsyncMock(
            return_value="desktop-token" if auth_status else "",
        ))
        monkeypatch.setattr(trending_content.httpx, "AsyncClient", lambda **kwargs: isolated)
        modes, sources, withheld = await service._collect_sources_under_vision_consent(
            command=command, enabled_modes=["community"], character_name="Yui",
            vision_consent_check=AsyncMock(return_value=True), mgr=manager,
        )
    await isolated.aclose()

    assert modes == ["community"]
    assert withheld is False
    assert sources["community"]["raw_data"]["posts"][0]["id"] == "card"
    assert len(requests) == (2 if auth_status in (401, 403) else 1)
    body = json.loads(requests[-1].content)
    if auth_status == 200:
        assert "locale" not in body, "authenticated requests honor the account preference"
    else:
        assert body["locale"] == expected
    assert manager.user_language == manager_locale
    assert manager._user_language_explicit is explicit


@pytest.mark.asyncio
@pytest.mark.parametrize("privacy_mode_trigger", ["enabled", "read_error"])
async def test_mid_round_privacy_mode_degrades_activity_enrichment_for_non_vision_round(
    monkeypatch, privacy_mode_trigger,
) -> None:
    """Mid-round privacy activation degrades to no-tracker mode and preserves non-vision delivery."""
    from main_logic.activity.snapshot import ActivitySnapshot
    from utils import internal_http_client, preferences

    privacy_state = {"enabled": False, "raise_err": False}

    async def fake_privacy() -> bool:
        if privacy_state["raise_err"]:
            raise OSError("preferences unreadable")
        return privacy_state["enabled"]

    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", fake_privacy)

    get_snapshot_calls = 0

    async def fake_get_snapshot():
        nonlocal get_snapshot_calls
        get_snapshot_calls += 1
        return ActivitySnapshot(
            state="idle",
            state_age_seconds=120.0,
            previous_state=None,
            transitioned_recently=False,
            stale_returning=False,
            propensity="open",
            skip_probability=0.0,
            tone="warm",
            activity_scores={"secret_ide_session": 0.9},
            activity_guess="secret_ide_session",
        )

    async def _try_start_proactive(**_kwargs):
        return True

    state = SimpleNamespace(
        try_start_proactive=AsyncMock(side_effect=_try_start_proactive),
        fire=AsyncMock(),
        is_proactive_preempted=lambda *_a, **_kw: False,
        snapshot=lambda: {"focus_episode_id": 0, "focus_turn_count": 0},
    )
    mgr = SimpleNamespace(
        is_active=True,
        session=SimpleNamespace(is_active=True),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        user_language="en",
        _user_language_explicit=True,
        _conversation_render_language="en",
        _proactive_vision_enabled=True,
        _proactive_vision_revocation_epoch=0,
        _proactive_screenshot_request_id=None,
        current_speech_id="speech-1",
        state=state,
        _activity_tracker=SimpleNamespace(
            get_snapshot=fake_get_snapshot,
            kickoff_open_threads_compute=lambda **_kw: None,
        ),
        prepare_proactive_delivery=AsyncMock(return_value=True),
        _focus_idle_thinking=lambda: False,
    )

    config_manager = SimpleNamespace(
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            return_value={"model": "gpt-test", "api_key": "sk-test"}
        ),
    )

    async def fake_http_get(url, **_kwargs):
        if "/followup_topics/" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"topics": []})
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=fake_http_get)),
    )
    monkeypatch.setattr(service, "_ensure_source_history_loaded", AsyncMock())
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(
            return_value=(
                ["news"],
                {
                    "news": {
                        "formatted_content": "1. Headline | https://example.com",
                        "links": [{"title": "Headline", "url": "https://example.com", "source": "news"}],
                    }
                },
                False,
            )
        ),
    )
    monkeypatch.setattr(service, "_select_weighted_sources", lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=[]))
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_record_source_used", AsyncMock())
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(return_value=("news topic", {"title": "Headline", "url": "https://example.com"})),
    )

    async def fake_phase1(**_kwargs):
        if privacy_mode_trigger == "enabled":
            privacy_state["enabled"] = True
        else:
            privacy_state["raise_err"] = True
        return {"web": {"title": "Headline", "source": "news"}}

    monkeypatch.setattr(service, "_run_unified_phase1", AsyncMock(side_effect=fake_phase1))
    monkeypatch.setattr(service, "_enter_proactive_phase2", AsyncMock(return_value=True))

    captured_prompts: list[str] = []

    async def fake_phase2_generation(**kwargs):
        captured_prompts.append(kwargs["system_prompt"])
        return SimpleNamespace(
            result=None,
            response_text="Hello there",
            source_tag="NEWS",
            selected_music_link=None,
            music_content=None,
            is_music_used=False,
        )

    phase2_mock = AsyncMock(side_effect=fake_phase2_generation)
    monkeypatch.setattr(service, "_run_phase2_generation", phase2_mock)
    commit_mock = AsyncMock(
        return_value=SimpleNamespace(
            result=None,
            delivery=SimpleNamespace(
                is_music_used=False,
                delivered_music_link=None,
            ),
        )
    )
    monkeypatch.setattr(service, "_commit_proactive_delivery", commit_mock)
    record_mock = AsyncMock(
        return_value=SimpleNamespace(
            body={"action": "speak", "reply": "Hello there"},
            status_code=200,
        )
    )
    monkeypatch.setattr(service, "_record_committed_delivery", record_mock)

    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", enabled_modes=["news"], enabled_modes_provided=True),
        config_manager=config_manager,
        session_manager=SimpleNamespace(get=lambda _name: mgr),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(return_value=None),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    assert result.status_code == 200
    assert result.body["action"] == "speak"
    assert get_snapshot_calls == 1  # No fresh enrichment fetch after privacy became active.
    phase2_mock.assert_awaited_once()
    commit_mock.assert_awaited_once()
    record_mock.assert_awaited_once()
    assert "secret_ide_session" not in captured_prompts[0]
    assert record_mock.await_args.kwargs["has_unfinished_thread"] is False


@pytest.mark.asyncio
async def test_privacy_off_with_vision_consent_false_delivers_non_vision_round(
    monkeypatch,
) -> None:
    """Browser vision consent=false alone must not trigger privacy degradation or abort non-vision chat."""
    from main_logic.activity.snapshot import ActivitySnapshot
    from utils import internal_http_client, preferences

    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", AsyncMock(return_value=False))

    get_snapshot_calls = 0

    async def fake_get_snapshot():
        nonlocal get_snapshot_calls
        get_snapshot_calls += 1
        return ActivitySnapshot(
            state="idle",
            state_age_seconds=120.0,
            previous_state=None,
            transitioned_recently=False,
            stale_returning=False,
            propensity="open",
            skip_probability=0.0,
            tone="warm",
            activity_scores={"secret_ide_session": 0.9},
            activity_guess="secret_ide_session",
        )

    async def _try_start_proactive(**_kwargs):
        return True

    state = SimpleNamespace(
        try_start_proactive=AsyncMock(side_effect=_try_start_proactive),
        fire=AsyncMock(),
        is_proactive_preempted=lambda *_a, **_kw: False,
        snapshot=lambda: {"focus_episode_id": 0, "focus_turn_count": 0},
    )
    mgr = SimpleNamespace(
        is_active=True,
        session=SimpleNamespace(is_active=True),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        user_language="en",
        _user_language_explicit=True,
        _conversation_render_language="en",
        _proactive_vision_enabled=False,
        _proactive_vision_revocation_epoch=0,
        _proactive_screenshot_request_id=None,
        current_speech_id="speech-1",
        state=state,
        _activity_tracker=SimpleNamespace(
            get_snapshot=fake_get_snapshot,
            kickoff_open_threads_compute=lambda **_kw: None,
        ),
        prepare_proactive_delivery=AsyncMock(return_value=True),
        _focus_idle_thinking=lambda: False,
    )
    config_manager = SimpleNamespace(
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            return_value={"model": "gpt-test", "api_key": "sk-test"}
        ),
    )

    async def fake_http_get(url, **_kwargs):
        if "/followup_topics/" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"topics": []})
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=fake_http_get)),
    )
    monkeypatch.setattr(service, "_ensure_source_history_loaded", AsyncMock())
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(
            return_value=(
                ["news"],
                {
                    "news": {
                        "formatted_content": "1. Headline | https://example.com",
                        "links": [{"title": "Headline", "url": "https://example.com", "source": "news"}],
                    }
                },
                False,
            )
        ),
    )
    monkeypatch.setattr(service, "_select_weighted_sources", lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=[]))
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_record_source_used", AsyncMock())
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(return_value=("news topic", {"title": "Headline", "url": "https://example.com"})),
    )
    monkeypatch.setattr(service, "_run_unified_phase1", AsyncMock(return_value={"web": {"title": "Headline", "source": "news"}}))
    monkeypatch.setattr(service, "_enter_proactive_phase2", AsyncMock(return_value=True))
    phase2_mock = AsyncMock(
        return_value=SimpleNamespace(
            result=None,
            response_text="Hello there",
            source_tag="NEWS",
            selected_music_link=None,
            music_content=None,
            is_music_used=False,
        )
    )
    monkeypatch.setattr(service, "_run_phase2_generation", phase2_mock)
    commit_mock = AsyncMock(
        return_value=SimpleNamespace(
            result=None,
            delivery=SimpleNamespace(
                is_music_used=False,
                delivered_music_link=None,
            ),
        )
    )
    monkeypatch.setattr(service, "_commit_proactive_delivery", commit_mock)
    record_mock = AsyncMock(
        return_value=SimpleNamespace(
            body={"action": "speak", "reply": "Hello there"},
            status_code=200,
        )
    )
    monkeypatch.setattr(service, "_record_committed_delivery", record_mock)

    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", enabled_modes=["news"], enabled_modes_provided=True),
        config_manager=config_manager,
        session_manager=SimpleNamespace(get=lambda _name: mgr),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(return_value=None),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    assert result.status_code == 200
    assert result.body["action"] == "speak"
    assert get_snapshot_calls == 2
    phase2_mock.assert_awaited_once()
    commit_mock.assert_awaited_once()
    record_mock.assert_awaited_once()


@pytest.mark.asyncio
async def test_entry_privacy_mode_still_allows_non_vision_proactive_round(
    monkeypatch,
) -> None:
    """Entry-time privacy mode disables tracker capture while allowing non-vision proactive chat."""
    from utils import internal_http_client, preferences

    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", AsyncMock(return_value=True))
    get_snapshot_mock = AsyncMock()
    kickoff_mock = MagicMock()

    async def _try_start_proactive(**_kwargs):
        return True

    state = SimpleNamespace(
        try_start_proactive=AsyncMock(side_effect=_try_start_proactive),
        fire=AsyncMock(),
        is_proactive_preempted=lambda *_a, **_kw: False,
        snapshot=lambda: {"focus_episode_id": 0, "focus_turn_count": 0},
    )
    mgr = SimpleNamespace(
        is_active=True,
        session=SimpleNamespace(is_active=True),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        user_language="en",
        _user_language_explicit=True,
        _conversation_render_language="en",
        _proactive_vision_enabled=False,
        _proactive_vision_revocation_epoch=0,
        _proactive_screenshot_request_id=None,
        current_speech_id="speech-1",
        state=state,
        _activity_tracker=SimpleNamespace(
            get_snapshot=get_snapshot_mock,
            kickoff_open_threads_compute=kickoff_mock,
        ),
        prepare_proactive_delivery=AsyncMock(return_value=True),
        _focus_idle_thinking=lambda: False,
    )
    config_manager = SimpleNamespace(
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            return_value={"model": "gpt-test", "api_key": "sk-test"}
        ),
    )

    async def fake_http_get(url, **_kwargs):
        if "/followup_topics/" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"topics": []})
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=fake_http_get)),
    )
    monkeypatch.setattr(service, "_ensure_source_history_loaded", AsyncMock())
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(
            return_value=(
                ["news"],
                {
                    "news": {
                        "formatted_content": "1. Headline | https://example.com",
                        "links": [{"title": "Headline", "url": "https://example.com", "source": "news"}],
                    }
                },
                False,
            )
        ),
    )
    monkeypatch.setattr(service, "_select_weighted_sources", lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=[]))
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_record_source_used", AsyncMock())
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(return_value=("news topic", {"title": "Headline", "url": "https://example.com"})),
    )
    monkeypatch.setattr(service, "_run_unified_phase1", AsyncMock(return_value={"web": {"title": "Headline", "source": "news"}}))
    monkeypatch.setattr(service, "_enter_proactive_phase2", AsyncMock(return_value=True))
    phase2_mock = AsyncMock(
        return_value=SimpleNamespace(
            result=None,
            response_text="Hello there",
            source_tag="NEWS",
            selected_music_link=None,
            music_content=None,
            is_music_used=False,
        )
    )
    monkeypatch.setattr(service, "_run_phase2_generation", phase2_mock)
    commit_mock = AsyncMock(
        return_value=SimpleNamespace(
            result=None,
            delivery=SimpleNamespace(
                is_music_used=False,
                delivered_music_link=None,
            ),
        )
    )
    monkeypatch.setattr(service, "_commit_proactive_delivery", commit_mock)
    record_mock = AsyncMock(
        return_value=SimpleNamespace(
            body={"action": "speak", "reply": "Hello there"},
            status_code=200,
        )
    )
    monkeypatch.setattr(service, "_record_committed_delivery", record_mock)

    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", enabled_modes=["news"], enabled_modes_provided=True),
        config_manager=config_manager,
        session_manager=SimpleNamespace(get=lambda _name: mgr),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(return_value=None),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    get_snapshot_mock.assert_not_awaited()
    phase2_mock.assert_awaited_once()
    commit_mock.assert_awaited_once()
    record_mock.assert_awaited_once()
    assert result.status_code == 200
    assert result.body["action"] == "speak"


@pytest.mark.asyncio
async def test_privacy_enabled_after_entry_snapshot_before_phase2_generation_strips_state_section(
    monkeypatch,
) -> None:
    """Privacy turning on while awaiting delivery prep still strips state_section before Phase 2."""
    from main_logic.activity.snapshot import ActivitySnapshot
    from utils import internal_http_client, preferences

    privacy_enabled = {"value": False}

    async def fake_privacy() -> bool:
        return privacy_enabled["value"]

    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", fake_privacy)

    snap = ActivitySnapshot(
        state="idle",
        state_age_seconds=120.0,
        previous_state=None,
        transitioned_recently=False,
        stale_returning=False,
        propensity="open",
        skip_probability=0.0,
        tone="warm",
        activity_scores={"secret_ide_session": 0.9},
        activity_guess="secret_ide_session",
    )

    state = SimpleNamespace(
        try_start_proactive=AsyncMock(return_value=True),
        fire=AsyncMock(),
        is_proactive_preempted=lambda *_a, **_kw: False,
        snapshot=lambda: {"focus_episode_id": 0, "focus_turn_count": 0},
    )

    async def prepare_and_enable_privacy(**_kwargs):
        privacy_enabled["value"] = True
        return True

    mgr = SimpleNamespace(
        is_active=True,
        session=SimpleNamespace(is_active=True),
        is_goodbye_silent=lambda: False,
        last_user_message_time=None,
        user_language="en",
        _user_language_explicit=True,
        _conversation_render_language="en",
        _proactive_vision_enabled=True,
        _proactive_vision_revocation_epoch=0,
        _proactive_screenshot_request_id=None,
        current_speech_id="speech-1",
        state=state,
        _activity_tracker=SimpleNamespace(
            get_snapshot=AsyncMock(return_value=snap),
            kickoff_open_threads_compute=lambda **_kw: None,
        ),
        prepare_proactive_delivery=AsyncMock(side_effect=prepare_and_enable_privacy),
        _focus_idle_thinking=lambda: False,
    )
    config_manager = SimpleNamespace(
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            return_value={"model": "gpt-test", "api_key": "sk-test"}
        ),
    )

    async def fake_http_get(url, **_kwargs):
        if "/followup_topics/" in url:
            return SimpleNamespace(status_code=200, json=lambda: {"topics": []})
        return SimpleNamespace(status_code=200, text="", raise_for_status=lambda: None)

    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: SimpleNamespace(get=AsyncMock(side_effect=fake_http_get)),
    )
    monkeypatch.setattr(service, "_ensure_source_history_loaded", AsyncMock())
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(
            return_value=(
                ["news"],
                {
                    "news": {
                        "formatted_content": "1. Headline | https://example.com",
                        "links": [{"title": "Headline", "url": "https://example.com", "source": "news"}],
                    }
                },
                False,
            )
        ),
    )
    monkeypatch.setattr(service, "_select_weighted_sources", lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=[]))
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_record_source_used", AsyncMock())
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(return_value=("news topic", {"title": "Headline", "url": "https://example.com"})),
    )
    monkeypatch.setattr(service, "_run_unified_phase1", AsyncMock(return_value={"web": {"title": "Headline", "source": "news"}}))
    monkeypatch.setattr(service, "_enter_proactive_phase2", AsyncMock(return_value=True))

    captured_prompts: list[str] = []

    async def fake_phase2_generation(**kwargs):
        captured_prompts.append(kwargs["system_prompt"])
        return SimpleNamespace(
            result=None,
            response_text="Hello there",
            source_tag="NEWS",
            selected_music_link=None,
            music_content=None,
            is_music_used=False,
        )

    phase2_mock = AsyncMock(side_effect=fake_phase2_generation)
    monkeypatch.setattr(service, "_run_phase2_generation", phase2_mock)
    monkeypatch.setattr(
        service,
        "_commit_proactive_delivery",
        AsyncMock(
            return_value=SimpleNamespace(
                result=None,
                delivery=SimpleNamespace(
                    is_music_used=False,
                    delivered_music_link=None,
                ),
            )
        ),
    )
    record_mock = AsyncMock(
        return_value=SimpleNamespace(
            body={"action": "speak", "reply": "Hello there"},
            status_code=200,
        )
    )
    monkeypatch.setattr(service, "_record_committed_delivery", record_mock)

    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", enabled_modes=["news"], enabled_modes_provided=True),
        config_manager=config_manager,
        session_manager=SimpleNamespace(get=lambda _name: mgr),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: SimpleNamespace(),
        run_mini_game_invite_short_circuit=AsyncMock(return_value=None),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )

    assert result.status_code == 200
    assert result.body["action"] == "speak"
    assert "secret_ide_session" not in captured_prompts[0]
    assert phase2_mock.await_args.kwargs["degraded_system_prompt"] is None
    assert record_mock.await_args.kwargs["has_unfinished_thread"] is False


@pytest.mark.asyncio
async def test_run_phase2_generation_swaps_degraded_prompt_when_privacy_enables_during_llm_create(
    monkeypatch,
) -> None:
    """Enabling privacy during create_chat_llm_async swaps SystemMessage before astream."""
    seen_system_prompts: list[str] = []
    privacy_state = {"enabled": False}
    degraded_calls = 0

    class FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def aclose(self):
            return None

        async def astream(self, msgs):
            seen_system_prompts.append(str(msgs[0].content))
            yield SimpleNamespace(content="[CHAT] Hello without state")

    async def fake_create_chat_llm(*_args, **_kwargs):
        privacy_state["enabled"] = True
        return FakeLLM()

    async def fake_privacy_check() -> bool:
        return privacy_state["enabled"]

    def mark_degraded() -> None:
        nonlocal degraded_calls
        degraded_calls += 1

    mgr = SimpleNamespace(
        current_speech_id="sid-1",
        last_user_engagement_time=None,
        _proactive_vision_enabled=False,
        _proactive_vision_revocation_epoch=0,
        state=SimpleNamespace(is_proactive_preempted=lambda *_a, **_kw: False),
        handle_new_message=AsyncMock(),
    )

    monkeypatch.setattr(generation, "create_chat_llm_async", fake_create_chat_llm)
    monkeypatch.setattr(generation, "_loc", lambda *_args: "begin")
    guard_mock = AsyncMock(
        return_value=generation.Phase2GuardedOutput(
            result=None,
            response_text="Hello without state",
            source_tag="CHAT",
        )
    )
    monkeypatch.setattr(generation, "_guard_phase2_output", guard_mock)

    output = await generation._run_phase2_generation(
        mgr=mgr,
        proactive_sid="sid-1",
        model_config=generation.ProactiveModelConfig(
            conversation_model="gpt-test",
            conversation_base_url=None,
            conversation_api_key="sk-test",
            conversation_provider_type=None,
        ),
        character_name="Yui",
        proactive_lang="en",
        master_name="Master",
        system_prompt="prompt WITH activity_scores",
        degraded_system_prompt="prompt WITHOUT activity",
        privacy_mode_check=fake_privacy_check,
        on_privacy_degraded=mark_degraded,
        dynamic_context="",
        screenshot_b64=None,
        focus_thinking=False,
        expects_source_tag=True,
        active_channels=["news"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
    )

    assert seen_system_prompts == ["prompt WITHOUT activity"]
    assert degraded_calls == 1
    assert guard_mock.await_args.kwargs["messages"][0].content == "prompt WITHOUT activity"
    assert output.response_text == "Hello without state"


@pytest.mark.asyncio
async def test_run_phase2_generation_rechecks_live_consent_after_privacy_check(
    monkeypatch,
) -> None:
    """Revoking live vision consent while privacy_mode_check awaits closes LLM and aborts."""
    from utils import preferences

    astream_calls = 0
    aclose_calls = 0

    class FakeLLM:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_args):
            return False

        async def aclose(self):
            nonlocal aclose_calls
            aclose_calls += 1

        async def astream(self, _msgs):
            nonlocal astream_calls
            astream_calls += 1
            yield SimpleNamespace(content="[CHAT] should not stream")

    mgr = SimpleNamespace(
        current_speech_id="sid-1",
        last_user_engagement_time=None,
        _proactive_vision_enabled=True,
        _proactive_vision_revocation_epoch=0,
        state=SimpleNamespace(is_proactive_preempted=lambda *_a, **_kw: False),
        handle_new_message=AsyncMock(),
    )

    async def revoke_during_privacy_check() -> bool:
        mgr._proactive_vision_enabled = False
        mgr._proactive_vision_revocation_epoch = 1
        return False

    monkeypatch.setattr(
        preferences,
        "aload_global_conversation_settings",
        AsyncMock(return_value={"proactiveVisionEnabled": True}),
    )
    monkeypatch.setattr(
        generation,
        "create_chat_llm_async",
        AsyncMock(return_value=FakeLLM()),
    )
    monkeypatch.setattr(generation, "_loc", lambda *_args: "begin")

    output = await generation._run_phase2_generation(
        mgr=mgr,
        proactive_sid="sid-1",
        model_config=generation.ProactiveModelConfig(
            conversation_model="gpt-test",
            conversation_base_url=None,
            conversation_api_key="sk-test",
            conversation_provider_type=None,
        ),
        character_name="Yui",
        proactive_lang="en",
        master_name="Master",
        system_prompt="prompt WITH screen context",
        degraded_system_prompt="prompt WITHOUT activity",
        privacy_mode_check=revoke_during_privacy_check,
        vision_consent_required=True,
        dynamic_context="",
        screenshot_b64=None,
        focus_thinking=False,
        expects_source_tag=True,
        active_channels=["vision"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
    )

    assert aclose_calls == 1
    assert astream_calls == 0
    assert output.result is not None
    assert output.result.body["action"] == "pass"
    assert output.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
