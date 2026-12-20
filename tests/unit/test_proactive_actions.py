"""Local proactive admission through the service, with no network or speech output."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.activity.snapshot import AntiSlackPending, WorkBreakPending
from main_logic.proactive_chat import break_reminders, contracts, mini_game_invite, service
from main_logic.role_runtime import actions, expression, install_work, runtime
from tests.unit.test_proactive_attention import _manager, pool


@pytest.fixture
def scene(pool, monkeypatch):
    from utils import preferences

    manager = _manager()
    manager.is_active = True
    manager.session = SimpleNamespace()
    snapshot = SimpleNamespace(
        state="focused_work", propensity="restricted_screen_only", propensity_reasons=[],
        skip_probability=0, tone=None, seconds_since_user_msg=None, unfinished_thread=None,
        anti_slack_pending=None, work_break_pending=WorkBreakPending(30, "editor"),
    )
    prefs = SimpleNamespace(thresholds={}, work_break_game_invite_probability=1.0)
    tracker = manager._activity_tracker = SimpleNamespace(
        _sm=SimpleNamespace(_prefs=prefs), get_snapshot=AsyncMock(return_value=snapshot),
        mark_work_break_used=Mock(), mark_anti_slack_used=Mock(),
    )
    manager.prepare_proactive_delivery = AsyncMock(return_value=True)
    manager.feed_tts_chunk = AsyncMock(return_value=True)
    manager.finish_proactive_delivery = AsyncMock(side_effect=lambda *args, text_still_allowed, **kw: text_still_allowed())
    manager.trigger_voice_proactive_nudge = AsyncMock(side_effect=lambda *, still_allowed, **kw: still_allowed())
    config = SimpleNamespace(aget_model_api_config=AsyncMock(return_value={
        "model": "synthetic", "provider_type": "chatgpt",
    }))
    monkeypatch.setattr(preferences, "ais_privacy_mode_enabled", AsyncMock(return_value=False))
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_: None)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    monkeypatch.setattr(service, "_mini_game_invite_count_post_response_chat", Mock())
    monkeypatch.setattr(service, "_increment_proactive_chat_total", AsyncMock())
    monkeypatch.setattr(service, "OmniRealtimeClient", SimpleNamespace)
    monkeypatch.setattr(service, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(service, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(service, "_pick_mini_game_type", Mock(return_value=None))
    monkeypatch.setattr(break_reminders, "count_tokens", lambda _: 5)
    monkeypatch.setattr(break_reminders, "_record_proactive_chat", Mock())
    monkeypatch.setattr(break_reminders, "get_anti_repeat_corpus", lambda: SimpleNamespace(apreload=AsyncMock()))
    monkeypatch.setattr(break_reminders, "_score_unanswered_break_reminder", lambda **kw: None)

    async def stream(messages):
        assert pool.snapshot()["proactive"]["active"] == 1
        yield SimpleNamespace(content="Take a short break.", usage_metadata={"input_tokens": 7, "output_tokens": 4})

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(astream=stream)

    build = AsyncMock(side_effect=lambda *args, **kw: client())
    monkeypatch.setattr(break_reminders, "create_chat_llm_async", build)
    receipts = []
    finish = actions.Ticket.finish

    def record(ticket, outcome):
        receipts.append((ticket.capability, ticket.source, outcome))
        finish(ticket, outcome)

    async def request(*, voice=False):
        # WorkDesk setup has its own user-action receipts in a full installation.
        with monkeypatch.context() as probe:
            probe.setattr(actions.Ticket, "finish", record)
            return await service.handle_proactive_chat(
                contracts.ProactiveChatCommand(
                    lanlan_name="Yui", voice_mode=voice, theater_invite_enabled=True,
                    enabled_modes=[], enabled_modes_provided=True,
                ),
                config_manager=config, session_manager={"Yui": manager},
                character_data=("Local", "Yui", None, None, None, {}, None, None, None),
                game_route_active_for=lambda _: False,
                break_config_manager_provider=lambda: config,
                run_mini_game_invite_short_circuit=mini_game_invite._run_mini_game_invite_short_circuit,
                push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
            )

    return SimpleNamespace(
        manager=manager, tracker=tracker, snapshot=snapshot, prefs=prefs, pool=pool,
        request=request, build=build, receipts=receipts, config=config,
    )


@pytest.fixture
async def desk(scene):
    owner = runtime.get_runtime(scene.manager)
    expression.install(owner)
    install_work.install(owner)
    work = owner.component("work")
    work.clock = lambda: 0.0
    work.select("leisure")
    try:
        yield work
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("kind", ["auto", "anti_slack", "scheduled", "both"])
async def test_quiet_only_honors_the_requested_interval(scene, desk, kind):
    desk.control("quiet", True)
    if kind in ("anti_slack", "both"):
        scene.snapshot.anti_slack_pending = AntiSlackPending(35, "editor", "game")
    if kind == "anti_slack":
        scene.snapshot.work_break_pending = None
    if kind in ("scheduled", "both"):
        scene.prefs.thresholds["work_break_minutes"] = 30
    result = await scene.request()
    service._pick_mini_game_type.assert_not_called()
    scene.tracker.mark_anti_slack_used.assert_not_called()
    if kind in ("scheduled", "both"):
        assert result.body.get("channel") == "work_break"
        assert scene.receipts == [("work.break", "reminder", "done")]
        scene.tracker.mark_work_break_used.assert_called_once()
        assert scene.pool.snapshot()["proactive"]["usage_reports"] == 1
        assert desk._last_opening is None
    else:
        assert result.body.get("reason_code") == contracts.PROACTIVE_REASON_PASS_DISABLED
        scene.config.aget_model_api_config.assert_not_awaited()
        scene.tracker.mark_work_break_used.assert_not_called()
        assert not scene.receipts


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["busy", "voice", "text", "cancel", "rejected"])
async def test_unpublished_break_keeps_the_source_pending(scene, desk, case):
    scene.prefs.thresholds["work_break_minutes"] = 30
    desk.control("quiet", True)
    if case == "busy":
        with scene.pool.attempt("other", "deliberation") as ok:
            assert ok
            result = await scene.request()
        assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_BUSY
        scene.build.assert_not_awaited()
    elif case == "cancel":
        scene.manager.prepare_proactive_delivery.side_effect = asyncio.CancelledError
        with pytest.raises(asyncio.CancelledError):
            await scene.request()
    else:
        def onset(*args, first_output_allowed, **kwargs):
            scene.manager.session._client_vad_active = True
            return first_output_allowed()

        def before_text(*args, text_still_allowed, **kwargs):
            runtime.interrupt(scene.manager)
            return text_still_allowed()

        if case == "voice":
            scene.manager.feed_tts_chunk.side_effect = onset
        elif case == "text":
            scene.manager.finish_proactive_delivery.side_effect = before_text
        else:
            scene.manager.finish_proactive_delivery.side_effect = None
            scene.manager.finish_proactive_delivery.return_value = False
        result = await scene.request()
        assert result.body["action"] == "pass"
        if case == "voice":
            scene.manager.finish_proactive_delivery.assert_not_awaited()
    assert scene.receipts == [("work.break", "reminder", "skipped")]
    assert scene.manager.state.phase.value == "idle"
    assert scene.pool.diagnostics()["active"] == 0
    scene.tracker.mark_work_break_used.assert_not_called()
    break_reminders._record_proactive_chat.assert_not_called()


@pytest.mark.asyncio
async def test_invite_miss_spends_nothing_and_voice_and_theater_share_the_opening(scene, desk, monkeypatch):
    scene.snapshot.work_break_pending = None
    scene.snapshot.state = "idle"
    scene.snapshot.propensity = "open"
    monkeypatch.setattr(mini_game_invite, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(mini_game_invite, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(mini_game_invite, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(mini_game_invite, "_pick_mini_game_type", lambda *a, **k: "theater")
    monkeypatch.setattr(mini_game_invite, "_ensure_proactive_chat_totals_loaded", AsyncMock(return_value=False))
    monkeypatch.setattr(mini_game_invite, "_select_theater_story", AsyncMock(side_effect=[None, {"title": "Local"}]))
    compose = AsyncMock(return_value="Local story")
    monkeypatch.setattr(mini_game_invite, "_compose_theater_invite_line", compose)
    miss = await scene.request()
    assert miss.body["action"] == "pass" and scene.receipts == []
    voice = await scene.request(voice=True)
    assert voice.body["action"] == "chat"
    assert scene.receipts == [("proactive.voice", "ambient", "accepted")]
    blocked = await scene.request()
    assert blocked.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_THROTTLED
    compose.assert_not_awaited()
    assert scene.pool.snapshot()["proactive"]["attempts"] == 0


@pytest.mark.asyncio
async def test_anti_slack_rewrite_counts_both_attempts_but_only_one_candidate(scene, desk, monkeypatch):
    scene.snapshot.anti_slack_pending = AntiSlackPending(30, "editor", "game")
    scene.snapshot.work_break_pending = None
    attempts = Mock(wraps=desk.claim_opening)
    monkeypatch.setattr(desk, "claim_opening", attempts)
    monkeypatch.setattr(break_reminders, "_score_unanswered_break_reminder", Mock(side_effect=[
        SimpleNamespace(triggered=True, repeated_terms=("short break",)), None,
    ]))
    monkeypatch.setattr(break_reminders, "record_anti_repeat_decision", Mock())

    @asynccontextmanager
    async def rewrite():
        yield SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(
            content="Your draft is still open.", usage_metadata={"input_tokens": 11, "output_tokens": 6},
        )))

    first = scene.build.side_effect()
    scene.build.side_effect = [first, rewrite()]
    result = await scene.request()
    assert result.body.get("channel") == "anti_slack"
    assert scene.receipts == [("work.anti_slack", "ambient", "done")]
    scene.tracker.mark_anti_slack_used.assert_called_once()
    attempts.assert_called_once_with("steady")
    usage = scene.pool.snapshot()["proactive"]
    assert usage["attempts"] == usage["usage_reports"] == 2
    assert usage["input_tokens"] == 18 and usage["output_tokens"] == 10


@pytest.mark.asyncio
async def test_scheduled_break_survives_a_throttled_theater_invitation(scene, desk, monkeypatch):
    scene.prefs.thresholds["work_break_minutes"] = 30
    assert desk.claim_opening("steady")
    service._pick_mini_game_type.return_value = "theater"
    monkeypatch.setattr(service, "_select_theater_story", AsyncMock(return_value={"title": "Local"}))
    result = await scene.request()
    service._select_theater_story.assert_awaited_once()
    assert result.body.get("channel") == "work_break"
    assert scene.receipts == [("work.break", "reminder", "done")]
    assert scene.pool.snapshot()["proactive"]["usage_reports"] == 1


@pytest.mark.asyncio
async def test_scheduled_break_cannot_recapture_a_changed_session(scene, desk):
    scene.prefs.thresholds["work_break_minutes"] = 30

    async def updated():
        scene.manager.session = SimpleNamespace()
        return scene.snapshot

    scene.tracker.get_snapshot.side_effect = updated
    result = await scene.request()
    assert result.body.get("action") == "pass"
    assert not scene.receipts
    scene.config.aget_model_api_config.assert_not_awaited()
    scene.tracker.mark_work_break_used.assert_not_called()
