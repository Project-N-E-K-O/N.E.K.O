# -*- coding: utf-8 -*-
"""Unit tests for the proactive-chat NekoPower ON/OFF Messenger cat switch.

Covers Decisions 1A (NekoPower OFF = 100% legacy single-shot Phase 2),
3B (NekoPower ON = Messenger cat HTTP turn with seamless fallback),
and multimodal inbound desktop screenshots with strict privacy gating,
plus all proactive-chat hard invariants (ban-topic before anti-repeat disk
writes, length/fence/[PASS] guards, commit-on-delivery, preemption, and
CancelledError propagation).
"""

from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import httpx2 as httpx
import pytest

import config
import memory.anti_repeat as anti_repeat_module
import memory.user_directives as user_directives_module
from main_logic.activity.snapshot import ActivitySnapshot, WorkBreakPending
from main_logic.proactive_chat import (
    contracts,
    generation,
    messenger,
    service,
)
from main_logic.session_state import ProactivePhase, SessionStateMachine
from utils import internal_http_client, preferences


_CHARACTER_DATA = (
    "Master",
    "Yui",
    None,
    None,
    None,
    {"Yui": "You are Yui, a warm and concise companion for {MASTER_NAME}."},
    None,
    None,
    None,
)


class _FakeResponse:
    """Minimal httpx.Response test double."""

    def __init__(
        self,
        *,
        status_code: int = 200,
        json_data: object = None,
        json_error: Exception | None = None,
        text: str = "",
    ) -> None:
        self.status_code = status_code
        self._json_data = json_data
        self._json_error = json_error
        self.text = text

    def json(self):
        if self._json_error is not None:
            raise self._json_error
        return self._json_data

    def raise_for_status(self) -> None:
        if self.status_code >= 400:
            raise httpx.HTTPStatusError(
                f"HTTP {self.status_code}",
                request=httpx.Request("GET", "http://127.0.0.1/test"),
                response=httpx.Response(self.status_code),
            )


class _FakeStreamingLLM:
    """Minimal async streaming LLM test double for legacy Phase 2."""

    def __init__(self, chunks: list[str], seen_messages: list[list[object]]) -> None:
        self._chunks = chunks
        self._seen_messages = seen_messages

    async def __aenter__(self) -> "_FakeStreamingLLM":
        return self

    async def __aexit__(self, *_exc_info: object) -> bool:
        return False

    async def aclose(self) -> None:
        return None

    async def astream(self, messages: list[object], *, before_cache_retry=None):
        self._seen_messages.append(list(messages))
        for chunk in self._chunks:
            yield SimpleNamespace(content=chunk)


def _install_quiet_anti_repeat(monkeypatch: pytest.MonkeyPatch) -> MagicMock:
    corpus = MagicMock()
    corpus.apreload = AsyncMock()
    corpus.score_unanswered_proactive_draft.return_value = (
        anti_repeat_module.UnansweredProactiveRepeatSignal(
            triggered=False,
            match_count=0,
            considered_count=0,
            best_similarity=0.0,
            repeated_terms=(),
        )
    )
    corpus.score_draft.return_value = (0.0, {})
    monkeypatch.setattr(
        anti_repeat_module,
        "get_anti_repeat_corpus",
        lambda: corpus,
    )
    return corpus


def _install_directives(
    monkeypatch: pytest.MonkeyPatch, terms: list[str]
) -> MagicMock:
    manager = MagicMock()
    manager.get_active_terms.return_value = list(terms)
    manager.render_prompt_block.return_value = (
        "\n[DO NOT MENTION: " + ", ".join(terms) + "]\n" if terms else ""
    )
    monkeypatch.setattr(
        user_directives_module,
        "get_user_directives_manager",
        lambda: manager,
    )
    return manager


def _make_snapshot(
    *,
    state: str = "idle",
    propensity: str = "open",
    activity_guess: str = "secret_ide_session",
    anti_slack_pending: object = None,
    work_break_pending: object = None,
    unfinished_thread: object = None,
) -> ActivitySnapshot:
    return ActivitySnapshot(
        state=state,
        state_age_seconds=120.0,
        previous_state=None,
        transitioned_recently=False,
        stale_returning=False,
        propensity=propensity,
        skip_probability=0.0,
        tone="warm",
        activity_scores={activity_guess: 0.9} if activity_guess else {},
        activity_guess=activity_guess,
        anti_slack_pending=anti_slack_pending,
        work_break_pending=work_break_pending,
        unfinished_thread=unfinished_thread,
    )


def _build_service_harness(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    *,
    agent_enabled: bool = True,
    has_agent_method: bool = True,
    privacy_mode: bool = False,
    vision_enabled: bool = True,
    snapshot: ActivitySnapshot | None = None,
    sources_override: tuple[list[str], dict[str, dict], bool] | None = None,
    fresh_screenshot_b64: str = "",
    legacy_chunks: list[str] | None = None,
    messenger_post_handler: object = None,
    banned_terms: list[str] | None = None,
    conversation_model_supports_vision: bool = True,
    messenger_supports_images: bool = True,
) -> SimpleNamespace:
    """Create an isolated end-to-end harness for handle_proactive_chat."""
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    _install_quiet_anti_repeat(monkeypatch)
    _install_directives(monkeypatch, banned_terms or [])
    monkeypatch.setattr(
        generation,
        "_find_similar_recent_proactive_chat",
        lambda *_a, **_kw: generation.ProactiveSimilarityMatch(),
    )
    monkeypatch.setattr(
        generation,
        "_find_verbatim_recent_proactive_chat",
        lambda *_a, **_kw: generation.ProactiveSimilarityMatch(),
    )

    privacy_state = {"enabled": privacy_mode}
    monkeypatch.setattr(
        preferences,
        "ais_privacy_mode_enabled",
        AsyncMock(side_effect=lambda: privacy_state["enabled"]),
    )
    monkeypatch.setattr(
        preferences,
        "aload_global_conversation_settings",
        AsyncMock(
            side_effect=lambda **_kw: {
                "proactiveVisionEnabled": not privacy_state["enabled"]
            }
        ),
    )

    sm = SessionStateMachine("Yui")
    active_snapshot = snapshot if snapshot is not None else _make_snapshot()

    async def _prepare_delivery(*, min_idle_secs: float = 10.0, round_id: str | None = None):
        from main_logic.session_state import SessionEvent

        await sm.fire(
            SessionEvent.PROACTIVE_CLAIM,
            sid="sid-proactive-1",
            round_id=round_id,
        )
        assert sm.proactive_sid == "sid-proactive-1"
        return True

    mgr_attrs: dict[str, object] = {
        "is_active": True,
        "session": SimpleNamespace(is_active=True),
        "is_goodbye_silent": lambda: False,
        "last_user_message_time": None,
        "last_user_engagement_time": None,
        "proactive_engagement_observation_started_at": 100.0,
        "user_language": "en",
        "_user_language_explicit": True,
        "_conversation_render_language": "en",
        "_proactive_vision_enabled": vision_enabled,
        "_proactive_vision_revocation_epoch": 0,
        "_proactive_screenshot_request_id": None,
        "current_speech_id": "sid-proactive-1",
        "state": sm,
        "_activity_tracker": SimpleNamespace(
            get_snapshot=AsyncMock(return_value=active_snapshot),
            kickoff_open_threads_compute=lambda **_kw: None,
            mark_unfinished_thread_used=MagicMock(),
            mark_anti_slack_used=MagicMock(),
            mark_work_break_used=MagicMock(),
            _sm=SimpleNamespace(
                _prefs=SimpleNamespace(work_break_game_invite_probability=0.0)
            ),
        ),
        "prepare_proactive_delivery": AsyncMock(side_effect=_prepare_delivery),
        "request_fresh_screenshot": AsyncMock(
            return_value=SimpleNamespace(
                b64=fresh_screenshot_b64,
                source="websocket",
                avatar_position=None,
                declined=False,
            )
        ),
        "feed_tts_chunk": AsyncMock(return_value=True),
        "finish_proactive_delivery": AsyncMock(return_value=True),
        "handle_new_message": AsyncMock(),
        "_focus_idle_thinking": lambda: False,
        "_focus_idle_cooldown": AsyncMock(),
    }
    if has_agent_method:
        mgr_attrs["_is_agent_enabled"] = lambda: agent_enabled
    mgr = SimpleNamespace(**mgr_attrs)

    config_manager = SimpleNamespace(
        memory_dir=str(tmp_path),
        aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(
            side_effect=lambda tier, **_kw: (
                {
                    "model": "gpt-chat",
                    "base_url": "http://127.0.0.1:9/v1",
                    "api_key": "sk-chat",
                    "provider_type": "openai_compatible",
                }
                if tier == "conversation"
                else {}
            )
        ),
    )

    if not conversation_model_supports_vision:
        from utils import legacy_vision

        monkeypatch.setattr(
            legacy_vision,
            "chat_refuses_images",
            lambda _cfg: True,
        )

    get_calls: list[str] = []
    post_calls: list[dict[str, object]] = []

    async def _fake_http_get(url: str, **_kwargs):
        get_calls.append(url)
        if "/nekopower/dialogue/capabilities" in url:
            return _FakeResponse(
                status_code=200,
                json_data={
                    "ready": True,
                    "supports_images": messenger_supports_images,
                    "reason": "",
                },
            )
        if "/followup_topics/" in url:
            return _FakeResponse(status_code=200, json_data={"topics": []})
        return _FakeResponse(status_code=200, text="Master | Hello there")

    async def _fake_http_post(url: str, **kwargs):
        post_calls.append({"url": url, "json": kwargs.get("json"), "timeout": kwargs.get("timeout")})
        if "/record_surfaced/" in url:
            return _FakeResponse(status_code=200, json_data={"commitments_recorded": True})
        if messenger_post_handler is not None:
            return await messenger_post_handler(url, **kwargs)
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[CHAT]\nHey Master, how is your afternoon going?",
                "tool_used": True,
                "tools_called": ["recall_memory"],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    fake_http_client = SimpleNamespace(
        get=AsyncMock(side_effect=_fake_http_get),
        post=AsyncMock(side_effect=_fake_http_post),
    )
    monkeypatch.setattr(
        internal_http_client,
        "get_internal_http_client",
        lambda: fake_http_client,
    )
    monkeypatch.setattr(
        messenger,
        "get_internal_http_client",
        lambda: fake_http_client,
    )

    seen_legacy_messages: list[list[object]] = []
    chunks = legacy_chunks if legacy_chunks is not None else ["[CHAT]\n", "Legacy reply here."]
    monkeypatch.setattr(
        generation,
        "create_chat_llm_async",
        AsyncMock(
            side_effect=lambda *_a, **_kw: _FakeStreamingLLM(chunks, seen_legacy_messages)
        ),
    )

    default_sources = (
        ["news"],
        {
            "news": {
                "formatted_content": "1. Cool Topic | https://example.com/topic",
                "links": [
                    {
                        "title": "Cool Topic",
                        "url": "https://example.com/topic",
                        "source": "news",
                    }
                ],
            }
        },
        False,
    )
    chosen_sources = sources_override if sources_override is not None else default_sources
    monkeypatch.setattr(
        service,
        "_collect_sources_under_vision_consent",
        AsyncMock(return_value=chosen_sources),
    )
    monkeypatch.setattr(
        service,
        "_select_weighted_sources",
        lambda *_a, **_kw: SimpleNamespace(weights={}, suppressed=set()),
    )
    monkeypatch.setattr(service, "_should_skip_source", lambda *_a, **_kw: False)
    monkeypatch.setattr(service, "_format_recent_proactive_chats", lambda *_a, **_kw: "")
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_a, **_kw: None)
    monkeypatch.setattr(service, "get_global_language_full", lambda: "en")
    monkeypatch.setattr(
        service,
        "prepare_selected_web_candidate",
        AsyncMock(
            return_value=(
                {"title": "Cool Topic", "url": "https://example.com/topic", "source": "news"},
                "Cool Topic summary",
            )
        ),
    )
    monkeypatch.setattr(
        service,
        "_run_unified_phase1",
        AsyncMock(return_value={"web": {"title": "Cool Topic", "source": "news"}}),
    )

    return SimpleNamespace(
        mgr=mgr,
        state=sm,
        config_manager=config_manager,
        privacy_state=privacy_state,
        get_calls=get_calls,
        post_calls=post_calls,
        seen_legacy_messages=seen_legacy_messages,
        http_client=fake_http_client,
    )


async def _invoke_proactive(
    harness: SimpleNamespace,
    *,
    enabled_modes: list[str] | None = None,
    invite_short_circuit: object = None,
) -> contracts.ProactiveChatResult:
    return await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(
            lanlan_name="Yui",
            enabled_modes=enabled_modes if enabled_modes is not None else ["news"],
            enabled_modes_provided=True,
        ),
        config_manager=harness.config_manager,
        session_manager=SimpleNamespace(get=lambda _name: harness.mgr),
        character_data=_CHARACTER_DATA,
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=lambda: harness.config_manager,
        run_mini_game_invite_short_circuit=AsyncMock(return_value=invite_short_circuit),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(),
    )


# ---------------------------------------------------------------------------
# 1. Decision 1A: NekoPower OFF -> 100% pure legacy Phase 2
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("agent_enabled", "has_agent_method"),
    [(False, True), (False, False)],
    ids=("nekopower-off", "legacy-stub-without-flag"),
)
async def test_nekopower_off_takes_pure_legacy_path_with_zero_messenger_calls(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    agent_enabled: bool,
    has_agent_method: bool,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=agent_enabled,
        has_agent_method=has_agent_method,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_CHAT_DELIVERED
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []
    assert len(harness.seen_legacy_messages) == 1
    harness.mgr.finish_proactive_delivery.assert_awaited_once()
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0] == "Legacy reply here."
    )


@pytest.mark.asyncio
async def test_nekopower_off_with_screenshot_skips_capabilities_and_proactive_turn(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When NekoPower is OFF on a vision/screenshot round, neither /capabilities nor /proactive_turn is called."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=False,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "PhotoApp", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert [u for u in harness.get_calls if "/nekopower/dialogue/capabilities" in u] == []
    assert [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ] == []
    assert len(harness.seen_legacy_messages) == 1
    harness.mgr.finish_proactive_delivery.assert_awaited_once()
    assert (
        harness.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        == jpeg_b64
    )


# ---------------------------------------------------------------------------
# 2. NekoPower ON: Messenger cat path + Ban-topic / length / [PASS] / commit
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nekopower_on_calls_messenger_endpoint_and_commits_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_CHAT_DELIVERED
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    url = str(messenger_posts[0]["url"])
    assert url == f"http://127.0.0.1:{config.TOOL_SERVER_PORT}/nekopower/dialogue/proactive_turn"
    assert not url.endswith("/")
    assert messenger_posts[0]["timeout"] == float(config.PROACTIVE_MESSENGER_TIMEOUT_SECONDS)

    payload = messenger_posts[0]["json"]
    assert payload["lanlan_name"] == "Yui"
    assert payload["session_key"] == "main"
    assert payload["channel_kind"] == "main"
    assert payload["memory_scope"] == "main"
    assert payload["context_tier"] == "screen"
    assert payload["language"] == "en"
    assert payload["max_output_tokens"] == config.PROACTIVE_MESSENGER_MAX_OUTPUT_TOKENS
    assert payload["max_requests"] == config.PROACTIVE_MESSENGER_MAX_REQUESTS
    assert payload["timeout_seconds"] == float(config.PROACTIVE_MESSENGER_TURN_TIMEOUT_SECONDS)
    assert payload["images"] == []
    # Stable persona in system_context; dynamic activity state only in prompt_text.
    assert "You are Yui" in payload["system_context"]
    assert "secret_ide_session" not in payload["system_context"]
    assert "secret_ide_session" in payload["prompt_text"]
    assert "Cool Topic" in payload["prompt_text"]

    # Legacy Phase 2 stream was NOT called.
    assert harness.seen_legacy_messages == []
    harness.mgr.finish_proactive_delivery.assert_awaited_once()
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0]
        == "Hey Master, how is your afternoon going?"
    )
    assert harness.state.phase is ProactivePhase.IDLE


@pytest.mark.asyncio
async def test_messenger_output_hits_ban_topic_before_anti_repeat_disk_write(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    caplog: pytest.LogCaptureFixture,
) -> None:
    """Ban-topic hard gate must drop silently before record_anti_repeat_decision runs."""
    banned_word = "ex_partner_secret_name"
    anti_repeat_write = MagicMock()
    monkeypatch.setattr(generation, "record_anti_repeat_decision", anti_repeat_write)

    async def _messenger_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": f"[CHAT]\nHave you thought about {banned_word} today?",
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_messenger_reply,
        banned_terms=[banned_word],
    )
    # Also make literal similarity say "duplicate" so a misordered gate would write to disk.
    monkeypatch.setattr(
        generation,
        "_find_similar_recent_proactive_chat",
        lambda *_a, **_kw: generation.ProactiveSimilarityMatch(
            is_duplicate=True,
            best_score=0.98,
            common_fragment=banned_word,
        ),
    )

    with caplog.at_level(logging.DEBUG):
        result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_USER_DIRECTIVE
    assert result.body["directive_match_count"] == 1
    assert banned_word not in str(result.body)
    assert banned_word not in caplog.text
    anti_repeat_write.assert_not_called()
    harness.mgr.finish_proactive_delivery.assert_not_awaited()
    assert harness.seen_legacy_messages == []


@pytest.mark.asyncio
async def test_messenger_output_over_token_limit_is_rejected_without_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    monkeypatch.setattr(generation, "count_tokens", len)

    async def _long_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[CHAT]\n" + ("a" * (config.PROACTIVE_PHASE2_OUTPUT_MAX_TOKENS + 10)),
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_long_reply,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
    harness.mgr.finish_proactive_delivery.assert_not_awaited()
    assert harness.seen_legacy_messages == []


@pytest.mark.asyncio
@pytest.mark.parametrize("raw_reply", ["[PASS]", "[Screen]\n[PASS]", "  PASS  "])
async def test_messenger_pass_sentinel_exits_without_legacy_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    raw_reply: str,
) -> None:
    async def _pass_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": raw_reply,
                "tool_used": True,
                "tools_called": ["recall_memory"],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_pass_reply,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
    assert harness.seen_legacy_messages == []
    harness.mgr.finish_proactive_delivery.assert_not_awaited()


@pytest.mark.asyncio
async def test_messenger_untagged_reply_defaults_to_chat_without_attaching_web_link(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def _plain_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "Just checking in on you today!",
                "tool_used": True,
                "tools_called": ["recall_memory"],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_plain_reply,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["source_tag"] == "CHAT"
    assert result.body["source_links"] == []
    harness.mgr.finish_proactive_delivery.assert_awaited_once()
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0]
        == "Just checking in on you today!"
    )


# ---------------------------------------------------------------------------
# 3. Decision sub-option 2: Inbound screenshot + privacy stripping
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_nekopower_on_with_screenshot_and_privacy_off_sends_bounded_image(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "VS Code", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == [{"data": jpeg_b64, "mime_type": "image/jpeg"}]
    assert "VS Code" in payload["prompt_text"]
    assert "VS Code" not in payload["system_context"]


# The screen section tells the model where the screenshot is. These tests find
# the hint and the image in the messages the model actually receives and check
# that the word the hint uses matches the side the image is on.
_SCREENSHOT_HINT_LANGUAGES = (
    ("zh-CN", "zh"),
    ("zh-TW", "zh-TW"),
    ("en", "en"),
    ("ja", "ja"),
    ("ko", "ko"),
    ("ru", "ru"),
    ("es", "es"),
    ("pt", "pt"),
)
_SCREENSHOT_HINT_BELOW = {
    "zh": "下方", "zh-TW": "下面", "en": "below", "ja": "下に",
    "ko": "아래에", "ru": "Ниже", "es": "abajo", "pt": "abaixo",
}
_SCREENSHOT_HINT_ABOVE = {
    "zh": "上方", "zh-TW": "上面", "en": "above", "ja": "上に",
    "ko": "위에", "ru": "Выше", "es": "arriba", "pt": "acima",
}


def _message_parts_in_order(messages: list[object]) -> list[tuple[str, str]]:
    """Flatten chat messages (LangChain objects or wire dicts) into ordered text/image parts."""
    parts: list[tuple[str, str]] = []
    for message in messages:
        content = message.get("content") if isinstance(message, dict) else message.content
        blocks = [{"type": "text", "text": content}] if isinstance(content, str) else content
        for block in blocks:
            if block.get("type") == "image_url":
                parts.append(("image", ""))
            elif block.get("type") == "text":
                parts.append(("text", block["text"]))
    return parts


def _assert_screenshot_hint_matches_image_side(
    messages: list[object], prompt_key: str
) -> None:
    from config.prompts.prompts_proactive import SCREEN_IMG_HINT

    hint = SCREEN_IMG_HINT[prompt_key].format(master="Master")
    parts = _message_parts_in_order(messages)
    hint_at = [i for i, (kind, text) in enumerate(parts) if kind == "text" and hint in text]
    image_at = [i for i, (kind, _text) in enumerate(parts) if kind == "image"]
    assert len(hint_at) == 1, f"{prompt_key}: screenshot hint not found once in {parts!r}"
    assert len(image_at) == 1, f"{prompt_key}: expected one image part, got {image_at}"
    if image_at[0] > hint_at[0]:
        said, wrong = _SCREENSHOT_HINT_BELOW[prompt_key], _SCREENSHOT_HINT_ABOVE[prompt_key]
    else:
        said, wrong = _SCREENSHOT_HINT_ABOVE[prompt_key], _SCREENSHOT_HINT_BELOW[prompt_key]
    assert said in hint and wrong not in hint, (
        f"{prompt_key}: image is part {image_at[0]}, hint is part {hint_at[0]}, "
        f"so the hint should say {said!r}: {hint!r}"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize(("user_language", "prompt_key"), _SCREENSHOT_HINT_LANGUAGES)
async def test_phase2_screenshot_hint_points_to_where_the_image_is_sent(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user_language: str,
    prompt_key: str,
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=False,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "PhotoApp", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    harness.mgr.user_language = user_language

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.body["action"] == "chat"
    assert len(harness.seen_legacy_messages) == 1
    _assert_screenshot_hint_matches_image_side(harness.seen_legacy_messages[0], prompt_key)


@pytest.mark.asyncio
@pytest.mark.parametrize(("user_language", "prompt_key"), _SCREENSHOT_HINT_LANGUAGES)
async def test_messenger_screenshot_hint_points_to_where_the_runtime_puts_the_image(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    user_language: str,
    prompt_key: str,
) -> None:
    from nekopower.runtime.protocol import ModelConfig
    from tests.unit.nekopower.fakes import ScriptedLLM, finish, make_spec, open_session, say

    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "VS Code", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    harness.mgr.user_language = user_language

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == [{"data": jpeg_b64, "mime_type": "image/jpeg"}]

    # Hand the same text and image to a real Messenger session and read what reaches the model.
    llm = ScriptedLLM([[say("ok"), finish()]])
    messenger_dir = tmp_path / "messenger"
    messenger_dir.mkdir()
    spec = make_spec(
        messenger_dir,
        prompt_profile="dialogue",
        model=ModelConfig(model="vision-model", api_key="k", supports_images=True),
    )
    session, events = await open_session(spec, llm)
    try:
        session.prompt(payload["prompt_text"], images=payload["images"])
        ended = await events.wait_ended()
        assert ended["reason"] == "completed"
    finally:
        await session.close()
    _assert_screenshot_hint_matches_image_side(llm.requests[0], prompt_key)


@pytest.mark.asyncio
async def test_privacy_mode_on_at_entry_strips_screen_context_and_images(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=True,
        vision_enabled=False,
    )

    result = await _invoke_proactive(harness, enabled_modes=["news"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == []
    assert payload["context_tier"] == "private"
    assert "secret_ide_session" not in payload["prompt_text"]
    assert "secret_ide_session" not in payload["system_context"]


@pytest.mark.asyncio
async def test_privacy_mode_enabled_mid_round_strips_activity_and_images(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
    )
    original_prepare = harness.mgr.prepare_proactive_delivery.side_effect

    async def _prepare_and_enable_privacy(**kwargs):
        ok = await original_prepare(**kwargs)
        # Flip privacy mode ON mid-round before Phase 2 Messenger call.
        harness.privacy_state["enabled"] = True
        return ok

    harness.mgr.prepare_proactive_delivery = AsyncMock(
        side_effect=_prepare_and_enable_privacy
    )

    result = await _invoke_proactive(harness, enabled_modes=["news"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == []
    assert payload["context_tier"] == "private"
    assert "secret_ide_session" not in payload["prompt_text"]
    assert "secret_ide_session" not in payload["system_context"]


@pytest.mark.asyncio
async def test_vision_disabled_without_privacy_mode_emits_activity_context_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=False,
    )

    result = await _invoke_proactive(harness, enabled_modes=["news"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == []
    assert payload["context_tier"] == "activity"
    assert "secret_ide_session" in payload["prompt_text"]


@pytest.mark.asyncio
async def test_live_vision_consent_revoked_mid_round_blocks_messenger_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "Private Window", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    original_prepare = harness.mgr.prepare_proactive_delivery.side_effect

    async def _prepare_and_revoke_vision(**kwargs):
        ok = await original_prepare(**kwargs)
        harness.mgr._proactive_vision_enabled = False
        harness.mgr._proactive_vision_revocation_epoch += 1
        return ok

    harness.mgr.prepare_proactive_delivery = AsyncMock(
        side_effect=_prepare_and_revoke_vision
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_PRIVACY
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []
    assert harness.seen_legacy_messages == []
    harness.mgr.finish_proactive_delivery.assert_not_awaited()


def test_inbound_image_helper_enforces_privacy_mime_and_size_caps() -> None:
    png_b64 = "iVBORw0KGgoAAAANSUhEUgAAAAEAAAAB"
    assert messenger.build_messenger_inbound_images(
        f"data:image/png;base64,{png_b64}",
        privacy_mode=False,
    ) == [{"data": png_b64, "mime_type": "image/png"}]
    assert messenger.build_messenger_inbound_images(
        f"data:image/png;base64,{png_b64}",
        privacy_mode=True,
    ) == []
    assert messenger.build_messenger_inbound_images(
        "data:image/svg+xml;base64,PHN2Zz4=",
        privacy_mode=False,
    ) == []
    oversized = "A" * (config.PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS + 1)
    assert messenger.build_messenger_inbound_images(
        oversized,
        privacy_mode=False,
    ) == []


# ---------------------------------------------------------------------------
# 4. Decision 3B: Seamless fallback to legacy Phase 2 on errors / quota / gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "fallback_quota_exhausted",
        "fallback_agent_api_not_ready",
        "fallback_nekopower_disabled",
        "fallback_timeout_payload",
        "empty_text_payload",
        "http_500",
        "connect_error",
        "read_timeout",
        "invalid_json",
    ],
)
async def test_messenger_unavailable_or_error_falls_back_seamlessly_to_legacy_phase2(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    case: str,
) -> None:
    async def _failing_messenger(_url: str, **_kwargs):
        if case == "fallback_quota_exhausted":
            return _FakeResponse(
                status_code=200,
                json_data={"ok": False, "fallback": True, "text": "", "reason": "quota_exhausted"},
            )
        if case == "fallback_agent_api_not_ready":
            return _FakeResponse(
                status_code=200,
                json_data={"ok": False, "fallback": True, "text": "", "reason": "agent_api_not_ready"},
            )
        if case == "fallback_nekopower_disabled":
            return _FakeResponse(
                status_code=200,
                json_data={"ok": False, "fallback": True, "text": "", "reason": "nekopower_disabled"},
            )
        if case == "fallback_timeout_payload":
            return _FakeResponse(
                status_code=200,
                json_data={"ok": False, "fallback": True, "text": "", "reason": "timeout"},
            )
        if case == "empty_text_payload":
            return _FakeResponse(
                status_code=200,
                json_data={"ok": True, "fallback": False, "text": "   ", "reason": ""},
            )
        if case == "http_500":
            return _FakeResponse(status_code=500, json_data={"detail": "boom"})
        if case == "connect_error":
            raise httpx.ConnectError("connection refused")
        if case == "read_timeout":
            raise httpx.ReadTimeout("timed out")
        if case == "invalid_json":
            return _FakeResponse(status_code=200, json_error=ValueError("bad json"))
        raise AssertionError(f"Unhandled case: {case}")

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_failing_messenger,
        legacy_chunks=["[CHAT]\n", "Fallback legacy reply works!"],
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_CHAT_DELIVERED
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    assert len(harness.seen_legacy_messages) == 1
    harness.mgr.finish_proactive_delivery.assert_awaited_once()
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0]
        == "Fallback legacy reply works!"
    )


# ---------------------------------------------------------------------------
# 5. Short-circuit & kill-switch bypasses
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_mandatory_rest_reminder_bypasses_messenger_cat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    reminder_snap = _make_snapshot(
        state="focused_work",
        propensity="restricted_screen_only",
        work_break_pending=WorkBreakPending(minutes=50, app="VS Code"),
    )
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        snapshot=reminder_snap,
    )
    monkeypatch.setattr(
        service,
        "_deliver_break_reminder_via_llm",
        AsyncMock(
            return_value=SimpleNamespace(
                delivered_text="Take a quick water break!",
                proactive_sid="sid-break",
                repeat_suppressed=False,
            )
        ),
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["channel"] == "work_break"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []


@pytest.mark.asyncio
async def test_minigame_invite_short_circuit_bypasses_messenger_cat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
    )
    short_circuit = SimpleNamespace(
        options_payload=None,
        result=contracts.ProactiveChatResult(
            body=contracts._proactive_chat_body(
                contracts.PROACTIVE_REASON_CHAT_DELIVERED,
                channel="mini_game_invite",
                message="mini-game invite delivered",
            )
        ),
    )

    result = await _invoke_proactive(harness, invite_short_circuit=short_circuit)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["channel"] == "mini_game_invite"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []


@pytest.mark.asyncio
async def test_restricted_screen_only_bypasses_messenger_cat_and_uses_legacy(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    restricted_snap = _make_snapshot(
        state="gaming",
        propensity="restricted_screen_only",
    )
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        snapshot=restricted_snap,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "Game", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
        legacy_chunks=["[CHAT]\n", "Nice combo on screen!"],
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []
    assert len(harness.seen_legacy_messages) == 1
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0]
        == "Nice combo on screen!"
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("env_value", ["1", "true", "YES"])
async def test_disable_builtin_tools_env_bypasses_messenger_cat(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
    env_value: str,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        legacy_chunks=["[CHAT]\n", "Kill-switch legacy reply."],
    )
    monkeypatch.setenv("NEKO_DISABLE_BUILTIN_TOOLS", env_value)

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []
    assert len(harness.seen_legacy_messages) == 1
    assert (
        harness.mgr.finish_proactive_delivery.await_args.args[0]
        == "Kill-switch legacy reply."
    )


# ---------------------------------------------------------------------------
# 6. Preemption & asyncio.CancelledError handling
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_user_preemption_during_messenger_await_aborts_without_fallback_or_commit(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
    )

    async def _preempt_during_post(_url: str, **_kwargs):
        # User starts speaking while Messenger cat HTTP request is in flight.
        harness.mgr.last_user_engagement_time = 250.0
        harness.mgr.current_speech_id = "sid-user-takeover"
        await harness.state.reset(force=True)
        return _FakeResponse(
            status_code=200,
            json_data={"ok": False, "fallback": True, "text": "", "reason": "timeout"},
        )

    harness.http_client.post = AsyncMock(side_effect=_preempt_during_post)

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    # Neither legacy fallback nor delivery commit may execute after user takeover.
    assert harness.seen_legacy_messages == []
    harness.mgr.finish_proactive_delivery.assert_not_awaited()
    harness.mgr.feed_tts_chunk.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["success", "timeout", "cancel"])
async def test_messenger_starts_in_calling_task_and_preserves_deadlines(monkeypatch, mode):
    started = asyncio.Event()
    callers = []

    async def post(_url, **kwargs):
        callers.append(asyncio.current_task())
        started.set()
        if mode == "success":
            return _FakeResponse(json_data={"ok": True, "text": "hello"})
        await asyncio.Event().wait()

    monkeypatch.setattr(messenger, "get_internal_http_client", lambda: SimpleNamespace(post=post))
    if mode == "timeout":
        # Expire at the next suspension without a wall-clock delay.
        monkeypatch.setattr(messenger, "PROACTIVE_MESSENGER_TIMEOUT_SECONDS", 0)

    turn = asyncio.create_task(messenger.request_messenger_proactive_turn({}, character_name="Yui"))
    if mode == "cancel":
        async with asyncio.timeout(2):
            await started.wait()
        turn.cancel()
        with pytest.raises(asyncio.CancelledError):
            await turn
    else:
        result = await turn
        if mode == "timeout":
            assert result.fallback and result.reason == "timeout"
        else:
            assert result.succeeded and result.text == "hello"
    assert callers == [turn]


@pytest.mark.asyncio
async def test_cancelled_error_during_messenger_await_propagates_and_cleans_lifecycle(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def _cancel_post(_url: str, **_kwargs):
        raise asyncio.CancelledError()

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_cancel_post,
    )

    with pytest.raises(asyncio.CancelledError):
        await _invoke_proactive(harness)

    assert harness.state.phase is ProactivePhase.IDLE
    assert harness.seen_legacy_messages == []
    harness.mgr.finish_proactive_delivery.assert_not_awaited()
    harness.mgr.feed_tts_chunk.assert_not_awaited()


@pytest.mark.asyncio
async def test_messenger_pipe_fence_rejected_without_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def _fenced_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[CHAT]\ncol1 | col2 | col3",
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_fenced_reply,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY
    harness.mgr.finish_proactive_delivery.assert_not_awaited()


@pytest.mark.asyncio
async def test_messenger_web_tag_attaches_selected_web_link(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    async def _web_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[WEB]\nDid you see this cool topic today?",
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        messenger_post_handler=_web_reply,
    )

    result = await _invoke_proactive(harness)

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert result.body["source_tag"] == "WEB"
    assert len(result.body["source_links"]) == 1
    assert result.body["source_links"][0]["url"] == "https://example.com/topic"


@pytest.mark.asyncio
async def test_preemption_before_messenger_request_skips_http_and_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
    )

    output = await generation._run_phase2_generation(
        mgr=harness.mgr,
        proactive_sid="sid-proactive-1",
        model_config=generation.ProactiveModelConfig(
            conversation_model="gpt-chat",
            conversation_base_url="http://127.0.0.1:9/v1",
            conversation_api_key="sk-chat",
            conversation_provider_type="openai_compatible",
        ),
        character_name="Yui",
        proactive_lang="en",
        master_name="Master",
        system_prompt="sys",
        dynamic_context="",
        screenshot_b64=None,
        focus_thinking=False,
        expects_source_tag=False,
        active_channels=["news"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        round_is_current=lambda: False,
    )

    assert output.result is not None
    assert output.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert messenger_posts == []
    assert harness.seen_legacy_messages == []


@pytest.mark.asyncio
async def test_text_only_chat_model_passes_screenshot_to_messenger_and_omits_image_on_fallback(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When chat model refuses images, Messenger still receives the screenshot, while legacy fallback stays text-only."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="

    async def _quota_fallback(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={"ok": False, "fallback": True, "text": "", "reason": "quota_exhausted"},
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=False,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "Editor", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
        messenger_post_handler=_quota_fallback,
        legacy_chunks=["[CHAT]\n", "Text-only fallback reply."],
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    assert messenger_posts[0]["json"]["images"] == [
        {"data": jpeg_b64, "mime_type": "image/jpeg"}
    ]
    # Legacy fallback message carries plain text (no image_url list).
    assert len(harness.seen_legacy_messages) == 1
    human_msg = harness.seen_legacy_messages[0][1]
    assert isinstance(human_msg.content, str)
    # Text-only chat model must not stage a screenshot for the next text turn.
    assert (
        harness.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        is None
    )


@pytest.mark.asyncio
async def test_text_only_messenger_skips_screenshot_capture_and_omits_screen_section(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When neither chat/vision nor Messenger agent model supports images, skip screenshot capture and screen_section."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=False,
        messenger_supports_images=False,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "SecretEditorWindow", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    # No wasted desktop/frontend screenshot capture when neither vision nor Messenger supports images.
    harness.mgr.request_fresh_screenshot.assert_not_awaited()
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == []
    assert "SecretEditorWindow" not in payload["prompt_text"]
    assert "SecretEditorWindow" not in payload["system_context"]


@pytest.mark.asyncio
async def test_privacy_toggled_during_vision_consent_rechecks_privacy_and_emits_private_tier(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If privacy mode flips ON while awaiting vision consent, re-check privacy so context_tier is 'private'."""
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
    )

    async def _settings_and_enable_privacy(**_kw):
        # Simulate user turning on privacy mode concurrently while vision consent check runs.
        harness.privacy_state["enabled"] = True
        return {"proactiveVisionEnabled": False}

    monkeypatch.setattr(
        preferences,
        "aload_global_conversation_settings",
        AsyncMock(side_effect=_settings_and_enable_privacy),
    )

    result = await _invoke_proactive(harness, enabled_modes=["news"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    messenger_posts = [
        c for c in harness.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["context_tier"] == "private"
    assert payload["images"] == []
    assert "secret_ide_session" not in payload["prompt_text"]
    assert "secret_ide_session" not in payload["system_context"]


@pytest.mark.asyncio
async def test_messenger_only_image_support_preserves_visual_delivery_state(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When no legacy vision model is configured but Messenger sees the screenshot, delivery preserves visual state."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=False,
        messenger_supports_images=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "DesignCanvas", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert harness.seen_legacy_messages == []
    # Messenger saw the screenshot and succeeded -> preserve next-reply screenshot & screen_observation payload.
    assert (
        harness.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        == jpeg_b64
    )
    assert result.body.get("screen_observation") is not None


@pytest.mark.asyncio
async def test_messenger_only_image_support_fallback_to_legacy_discards_screenshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When Messenger-only image support falls back to legacy text-only Phase 2, delivery discards the screenshot."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="

    async def _messenger_fallback(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": False,
                "fallback": True,
                "text": "",
                "tool_used": False,
                "tools_called": [],
                "session_id": None,
                "reason": "timeout",
            },
        )

    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=False,
        messenger_supports_images=True,
        messenger_post_handler=_messenger_fallback,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "DesignCanvas", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )

    result = await _invoke_proactive(harness, enabled_modes=["vision"])

    assert result.status_code == 200
    assert result.body["action"] == "chat"
    assert len(harness.seen_legacy_messages) == 1
    # Legacy text-only model never saw the screenshot -> discard next-reply screenshot & screen_observation payload.
    assert (
        harness.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        is None
    )
    assert result.body.get("screen_observation") is None


@pytest.mark.asyncio
async def test_vision_consent_revoked_during_privacy_recheck_passes_without_calling_messenger(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If live vision consent flips False during privacy re-check on a vision round, PASS without calling Messenger."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "PrivateDoc", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    # Use _run_phase2_generation directly to isolate the exact TOCTOU window cleanly.
    post_calls: list[dict] = []

    async def _fail_if_called(*_a, **_kw):
        post_calls.append({"called": True})
        raise AssertionError("Messenger must not be called once vision consent is revoked")

    monkeypatch.setattr(generation, "request_messenger_proactive_turn", _fail_if_called)
    check_calls = {"n": 0}

    async def _privacy_check_flips_epoch():
        check_calls["n"] += 1
        # Second call is the post-consent privacy re-check; simulate consent revoked concurrently.
        if check_calls["n"] >= 2:
            harness.mgr._proactive_vision_revocation_epoch = 1
        return False

    monkeypatch.setattr(generation, "_check_proactive_vision_consent", AsyncMock(return_value=None))
    output = await generation._run_phase2_generation(
        mgr=harness.mgr,
        vision_consent_epoch=0,
        round_is_current=lambda: True,
        vision_consent_required=True,
        proactive_sid="sid-consent-toctou",
        model_config=SimpleNamespace(
            has_vision_model=True,
            conversation_model="conv-model",
            vision_model="vis-model",
        ),
        character_name="Yui",
        proactive_lang="en",
        master_name="Master",
        system_prompt="You are Yui.",
        dynamic_context="Check in.",
        screenshot_b64=jpeg_b64,
        focus_thinking=False,
        expects_source_tag=False,
        active_channels=["vision"],
        selected_music_link=None,
        selected_meme_link=None,
        music_content=None,
        meme_content=None,
        is_playing_music=False,
        music_cooldown=False,
        messenger_privacy_mode_check=_privacy_check_flips_epoch,
    )
    assert output.result is not None
    assert output.result.body["action"] == "pass"
    assert output.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_PRIVACY
    assert post_calls == []


@pytest.mark.asyncio
async def test_finalize_messenger_output_catches_pass_after_intent_label_strip() -> None:
    """Intent-label-prefixed PASS output must return MODEL_PASS while normal text still delivers."""
    mgr = SimpleNamespace(
        handle_new_message=AsyncMock(),
        current_speech_id="sid-pass-strip",
        state=SimpleNamespace(
            proactive_sid="sid-pass-strip",
            is_proactive_preempted=lambda _sid: False,
        ),
    )

    res_pass = await generation._finalize_messenger_phase2_output(
        mgr=mgr,
        proactive_sid="sid-pass-strip",
        character_name="Yui",
        raw_text="用户当前操作: PASS",
    )
    assert res_pass.result is not None
    assert res_pass.result.body["action"] == "pass"
    assert res_pass.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MODEL_PASS

    res_normal = await generation._finalize_messenger_phase2_output(
        mgr=mgr,
        proactive_sid="sid-pass-strip",
        character_name="Yui",
        raw_text="Pass me the jasmine tea when you take a break!",
    )
    assert res_normal.result is None
    assert res_normal.response_text == "Pass me the jasmine tea when you take a break!"

    # Silence, not None: None would hand the round to the legacy model.
    res_tool_call = await generation._finalize_messenger_phase2_output(
        mgr=mgr,
        proactive_sid="sid-pass-strip",
        character_name="Yui",
        raw_text="[CHAT]recall_memory(query='x')",
    )
    assert res_tool_call.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_GENERATION_EMPTY


@pytest.mark.asyncio
async def test_text_only_messenger_with_legacy_vision_runs_text_only_and_preserves_legacy_fallback_screenshot(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """When has_vision_model=True and Messenger is text-only, Messenger runs text-only without screen_section, while legacy fallback still keeps the screenshot."""
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="

    # Part A: Text-only Messenger succeeds directly (no images_unsupported fallback, no screen_section, text-only delivery).
    harness_ok = _build_service_harness(
        monkeypatch,
        tmp_path / "case_ok",
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=True,
        messenger_supports_images=False,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "CodeEditor", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    res_ok = await _invoke_proactive(harness_ok, enabled_modes=["vision"])
    assert res_ok.status_code == 200
    assert res_ok.body["action"] == "chat"
    assert harness_ok.seen_legacy_messages == []

    messenger_posts = [
        c for c in harness_ok.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])
    ]
    assert len(messenger_posts) == 1
    payload = messenger_posts[0]["json"]
    assert payload["images"] == []
    assert payload["context_tier"] == "screen"
    # Screen prompt section stripped for text-only Messenger.
    assert "screenshot" not in payload["prompt_text"].lower()
    assert (
        harness_ok.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        is None
    )
    assert res_ok.body.get("screen_observation") is None

    # Part B: Same config, but Messenger falls back -> legacy Phase 2 STILL receives the screenshot and preserves visual delivery.
    async def _messenger_timeout(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": False,
                "fallback": True,
                "text": "",
                "tool_used": False,
                "tools_called": [],
                "session_id": None,
                "reason": "timeout",
            },
        )

    harness_fb = _build_service_harness(
        monkeypatch,
        tmp_path / "case_fb",
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
        conversation_model_supports_vision=True,
        messenger_supports_images=False,
        messenger_post_handler=_messenger_timeout,
        sources_override=(
            ["vision"],
            {"vision": {"window_title": "CodeEditor", "screenshot_b64": jpeg_b64}},
            False,
        ),
        fresh_screenshot_b64=jpeg_b64,
    )
    res_fb = await _invoke_proactive(harness_fb, enabled_modes=["vision"])
    assert res_fb.status_code == 200
    assert res_fb.body["action"] == "chat"
    assert len(harness_fb.seen_legacy_messages) == 1
    human_content = harness_fb.seen_legacy_messages[0][1].content
    assert isinstance(human_content, list) and any(
        isinstance(part, dict) and part.get("type") == "image_url" for part in human_content
    )
    assert (
        harness_fb.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"]
        == jpeg_b64
    )
    assert res_fb.body.get("screen_observation") is not None


@pytest.mark.asyncio
async def test_text_only_messenger_screenshot_turn_does_not_rotate_channel_session(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """A no-screenshot turn followed by a text-only Messenger screenshot turn keeps context_tier='screen' with zero rotation."""
    from nekopower.host.service import NekoPowerHost

    class _SimpleDialogueRuntime:
        def __init__(self, on_event, _cb) -> None:
            self.on_event = on_event

        async def start(self, spec) -> None:
            self.on_event({"type": "started", "session_id": spec.session_id})

        async def prompt(self, session_id: str, _text: str, *, opening: bool = False, human: bool = True, images=None) -> None:
            self.on_event(
                {
                    "type": "ended",
                    "session_id": session_id,
                    "reason": "completed",
                    "stop_reason": "stop",
                    "text": "[CHAT]\nStaying in the same Messenger session!",
                }
            )

        async def abort(self, _session_id: str) -> None:
            return None

        async def close(self, _session_id: str) -> None:
            return None

    host = NekoPowerHost(
        root=tmp_path / "no_rotate_host",
        enabled=lambda: True,
        task_agent_model=lambda: asyncio.sleep(
            0,
            result={
                "model": "text-only-agent",
                "base_url": "http://127.0.0.1:9/v1",
                "api_key": "sk-user",
                "supports_images": False,
            },
        ),
        runtime_factory=lambda on_ev, cb: _SimpleDialogueRuntime(on_ev, cb),
    )
    session_ids: list[str] = []

    async def _dispatch_to_real_host(_url: str, **kwargs):
        body = kwargs["json"]
        turn = await host.run_dialogue_turn(
            lanlan_name=body["lanlan_name"],
            prompt_text=body["prompt_text"],
            session_key=body["session_key"],
            channel_kind=body["channel_kind"],
            system_context=body["system_context"],
            images=body["images"],
            timeout_seconds=body["timeout_seconds"],
            memory_scope=body["memory_scope"],
            context_tier=body["context_tier"],
            language=body["language"],
            max_output_tokens=body["max_output_tokens"],
            max_requests=body["max_requests"],
        )
        assert turn.ok is True and turn.session_id is not None
        session_ids.append(turn.session_id)
        return _FakeResponse(status_code=200, json_data=turn.to_dict())

    try:
        # Turn 1: No screenshot (news-only round), vision enabled.
        h1 = _build_service_harness(
            monkeypatch,
            tmp_path / "turn1",
            agent_enabled=True,
            privacy_mode=False,
            vision_enabled=True,
            conversation_model_supports_vision=True,
            messenger_supports_images=False,
            messenger_post_handler=_dispatch_to_real_host,
        )
        res1 = await _invoke_proactive(h1, enabled_modes=["news"])
        assert res1.status_code == 200 and res1.body["action"] == "chat"
        p1 = [c["json"] for c in h1.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])][0]
        assert p1["context_tier"] == "screen"

        # Turn 2: Captured screenshot with text-only Messenger -> same session_id (ZERO rotation!).
        jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
        h2 = _build_service_harness(
            monkeypatch,
            tmp_path / "turn2",
            agent_enabled=True,
            privacy_mode=False,
            vision_enabled=True,
            conversation_model_supports_vision=True,
            messenger_supports_images=False,
            messenger_post_handler=_dispatch_to_real_host,
            sources_override=(
                ["vision"],
                {"vision": {"window_title": "SecretCanvasWindow", "screenshot_b64": jpeg_b64}},
                False,
            ),
            fresh_screenshot_b64=jpeg_b64,
        )
        res2 = await _invoke_proactive(h2, enabled_modes=["vision"])
        assert res2.status_code == 200 and res2.body["action"] == "chat"
        p2 = [c["json"] for c in h2.post_calls if "/nekopower/dialogue/proactive_turn" in str(c["url"])][0]
        assert p2["context_tier"] == "screen"
        assert p2["images"] == []
        assert "SecretCanvasWindow" not in p2["prompt_text"]
        assert len(session_ids) == 2
        assert session_ids[1] == session_ids[0]
        assert h2.mgr.finish_proactive_delivery.await_args.kwargs["vision_screenshot_b64"] is None
        assert res2.body.get("screen_observation") is None
    finally:
        await host.shutdown()


@pytest.mark.asyncio
async def test_privacy_mode_enabled_during_messenger_turn_suppresses_delivery(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """If privacy mode flips ON while Messenger HTTP call is in flight, suppress delivery with PASS_PRIVACY."""
    harness = _build_service_harness(
        monkeypatch,
        tmp_path,
        agent_enabled=True,
        privacy_mode=False,
        vision_enabled=True,
    )

    async def _enable_privacy_mid_flight(url: str, **kwargs):
        if "/nekopower/dialogue/proactive_turn" in url:
            harness.privacy_state["enabled"] = True
            return _FakeResponse(
                status_code=200,
                json_data={
                    "ok": True,
                    "fallback": False,
                    "text": "[CHAT]\nSaw you working in secret_ide_session!",
                    "tool_used": False,
                    "tools_called": [],
                    "session_id": "dialogue-yui-main",
                    "reason": "",
                },
            )
        return _FakeResponse(status_code=200, json_data={"commitments_recorded": True})

    harness.http_client.post = AsyncMock(side_effect=_enable_privacy_mid_flight)

    result = await _invoke_proactive(harness, enabled_modes=["news"])

    assert result.status_code == 200
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_PRIVACY
    harness.mgr.finish_proactive_delivery.assert_not_awaited()
    assert harness.seen_legacy_messages == []


@pytest.mark.asyncio
async def test_user_takeover_during_messenger_turn_records_commitment_only_when_replied(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """on_model_reply must fire before user-takeover exit when Messenger replied, and not fire when Messenger failed."""
    for replied in (True, False):
        harness = _build_service_harness(
            monkeypatch,
            tmp_path / f"takeover_{replied}",
            agent_enabled=True,
        )
        replied_calls: list[bool] = []

        async def _takeover_outcome(_payload, **_kw):
            harness.mgr.last_user_engagement_time = 250.0
            harness.mgr.current_speech_id = "sid-user-takeover"
            await harness.state.reset(force=True)
            if replied:
                return messenger.MessengerTurnOutcome(
                    succeeded=True,
                    text="[CHAT]\nChecking in!",
                    session_id="dialogue-yui-main",
                )
            return messenger.MessengerTurnOutcome(
                succeeded=False,
                reason="timeout",
            )

        monkeypatch.setattr(generation, "request_messenger_proactive_turn", _takeover_outcome)
        output = await generation._run_phase2_generation(
            mgr=harness.mgr,
            proactive_sid="sid-proactive-1",
            model_config=generation.ProactiveModelConfig(
                conversation_model="gpt-chat",
                conversation_base_url="http://127.0.0.1:9/v1",
                conversation_api_key="sk-chat",
                conversation_provider_type="openai_compatible",
            ),
            character_name="Yui",
            proactive_lang="en",
            master_name="Master",
            system_prompt="You are Yui.",
            dynamic_context="Check in.",
            screenshot_b64=None,
            focus_thinking=False,
            expects_source_tag=False,
            active_channels=["news"],
            selected_music_link=None,
            selected_meme_link=None,
            music_content=None,
            meme_content=None,
            is_playing_music=False,
            music_cooldown=False,
            on_model_reply=lambda: replied_calls.append(True),
        )
        assert output.result is not None
        assert output.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert harness.seen_legacy_messages == []
        assert len(replied_calls) == (1 if replied else 0)


@pytest.mark.asyncio
async def test_messenger_empty_after_tag_strip_falls_back_to_legacy_while_pass_stays_terminal(
    monkeypatch: pytest.MonkeyPatch,
    tmp_path: Path,
) -> None:
    """Tag-only empty Messenger output ('[CHAT]\\n') falls back to legacy Phase 2, while explicit '[PASS]' stays terminal."""
    async def _tag_only_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[CHAT]\n",
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    h_empty = _build_service_harness(
        monkeypatch,
        tmp_path / "tag_only",
        agent_enabled=True,
        messenger_post_handler=_tag_only_reply,
        legacy_chunks=["[CHAT]\n", "Legacy rescued empty tag output!"],
    )
    res_empty = await _invoke_proactive(h_empty)
    assert res_empty.status_code == 200
    assert res_empty.body["action"] == "chat"
    assert len(h_empty.seen_legacy_messages) == 1
    assert (
        h_empty.mgr.finish_proactive_delivery.await_args.args[0]
        == "Legacy rescued empty tag output!"
    )

    async def _explicit_pass_reply(_url: str, **_kwargs):
        return _FakeResponse(
            status_code=200,
            json_data={
                "ok": True,
                "fallback": False,
                "text": "[CHAT]\n[PASS]",
                "tool_used": False,
                "tools_called": [],
                "session_id": "dialogue-yui-main",
                "reason": "",
            },
        )

    h_pass = _build_service_harness(
        monkeypatch,
        tmp_path / "explicit_pass",
        agent_enabled=True,
        messenger_post_handler=_explicit_pass_reply,
    )
    res_pass = await _invoke_proactive(h_pass)
    assert res_pass.status_code == 200
    assert res_pass.body["action"] == "pass"
    assert res_pass.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_MODEL_PASS
    assert h_pass.seen_legacy_messages == []


# ---------------------------------------------------------------------------
# Merged from test_proactive_phase2_begin_reminder.py
# ---------------------------------------------------------------------------

# Phase 2's do-not-disturb and stick-to-the-material reminder is the last thing in the user turn.
# -*- coding: utf-8 -*-

from pathlib import Path

import pytest

from config.prompts import prompts_proactive as P
from tests.unit.test_proactive_messenger_switch import (
    _CHARACTER_DATA,
    _build_service_harness,
    _invoke_proactive,
)

LANGUAGES = (
    ("zh-CN", "zh"),
    ("zh-TW", "zh-TW"),
    ("en", "en"),
    ("ja", "ja"),
    ("ko", "ko"),
    ("ru", "ru"),
    ("es", "es"),
    ("pt", "pt"),
)
MASTER = _CHARACTER_DATA[0]


def test_reminder_exists_for_every_begin_marker_language():
    assert set(P.PROACTIVE_PHASE2_BEGIN_REMINDER) == set(P.BEGIN_GENERATE)
    for lang, text in P.PROACTIVE_PHASE2_BEGIN_REMINDER.items():
        assert "[PASS]" in text, lang
        assert "{master}" in text, lang
        # no delimiter inside: the begin marker stays the only one
        assert "======" not in text, lang


def test_no_tools_reminder_exists_for_every_language():
    word = {"zh": "没有工具", "zh-TW": "沒有工具", "en": "No tools", "ja": "ツールを使えない", "ko": "도구를 쓸 수 없음",
            "ru": "инструментов нет", "es": "no hay herramientas", "pt": "não há ferramentas"}
    assert set(word) == set(P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER)
    for lang, text in P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER.items():
        assert word[lang] in text and "======" not in text, lang


def _user_text(message) -> str:
    content = message.content
    if isinstance(content, str):
        return content
    return "".join(p["text"] for p in content if isinstance(p, dict) and p.get("type") == "text")


@pytest.mark.asyncio
@pytest.mark.parametrize("screenshot", [False, True], ids=["text_round", "screenshot_round"])
@pytest.mark.parametrize(("user_language", "key"), LANGUAGES)
async def test_phase2_user_turn_ends_with_reminder_then_begin_marker(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, user_language: str, key: str, screenshot: bool
) -> None:
    jpeg_b64 = "/9j/4AAQSkZJRgABAQAAAQABAAD/2wBDAAgGBgc="
    kwargs = {}
    modes = None
    if screenshot:
        kwargs = dict(
            conversation_model_supports_vision=True,
            sources_override=(
                ["vision"],
                {"vision": {"window_title": "PhotoApp", "screenshot_b64": jpeg_b64}},
                False,
            ),
            fresh_screenshot_b64=jpeg_b64,
        )
        modes = ["vision"]
    harness = _build_service_harness(monkeypatch, tmp_path, agent_enabled=False, **kwargs)
    harness.mgr.user_language = user_language

    result = await _invoke_proactive(harness, enabled_modes=modes)

    assert result.body["action"] == "chat"
    assert len(harness.seen_legacy_messages) == 1
    system, human = harness.seen_legacy_messages[0]
    expected = (
        P.PROACTIVE_PHASE2_BEGIN_REMINDER[key].replace("{master}", MASTER)
        + "\n"
        + P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER[key]
        + "\n\n"
        + P.BEGIN_GENERATE[key]
    )
    text = _user_text(human)
    assert text.endswith(expected), (key, text[-200:])
    assert "{master}" not in text
    # the reminder lives in the user turn only, not duplicated into the system prompt
    assert P.PROACTIVE_PHASE2_BEGIN_REMINDER[key].replace("{master}", MASTER) not in str(system.content)


@pytest.mark.asyncio
async def test_messenger_round_is_not_told_it_has_no_tools(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    harness = _build_service_harness(monkeypatch, tmp_path, agent_enabled=True)

    await _invoke_proactive(harness)

    prompt = next(c["json"]["prompt_text"] for c in harness.post_calls if "/proactive_turn" in str(c["url"]))
    assert prompt.endswith(
        P.PROACTIVE_PHASE2_BEGIN_REMINDER["en"].replace("{master}", MASTER) + "\n\n" + P.BEGIN_GENERATE["en"]
    )
    assert P.PROACTIVE_PHASE2_NO_TOOLS_REMINDER["en"] not in prompt
