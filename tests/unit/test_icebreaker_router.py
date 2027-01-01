import json
from types import SimpleNamespace

import pytest

from config import (
    ICEBREAKER_FREE_TEXT_ASSISTANT_LINE_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_HISTORY_MAX_ITEMS,
    ICEBREAKER_FREE_TEXT_HISTORY_TEXT_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_INTERPRETER_TIMEOUT_SECONDS,
    ICEBREAKER_FREE_TEXT_OPTION_LABEL_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_REPLY_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_OUTPUT_MAX_TOKENS,
    ICEBREAKER_FREE_TEXT_USER_TEXT_MAX_TOKENS,
)
from config._runtime import register_truncate_to_tokens
from config.prompts.prompts_icebreaker import build_icebreaker_free_text_prompts
from main_routers import icebreaker_router, system_router
from main_routers.system_router import AUTOSTART_CSRF_TOKEN
from tests.fake_clock import patch_module_clock
from utils.icebreaker_free_text import parse_icebreaker_free_text_decision
from utils import icebreaker_route_state
from utils.game_route_state import _get_active_game_route_state
from utils.tokenize import count_tokens, truncate_to_tokens


class _FakeRequest:
    def __init__(self, payload, *, mutation_headers=True, path="/api/icebreaker/context"):
        self._payload = payload
        self.base_url = "http://127.0.0.1:8000/"
        self.url = SimpleNamespace(path=path)
        self.method = "POST"
        self.headers = {}
        if mutation_headers:
            self.headers = {
                "origin": "http://127.0.0.1:8000",
                "X-CSRF-Token": AUTOSTART_CSRF_TOKEN,
            }

    async def json(self):
        return self._payload


class _FakeAppendContextManager:
    def __init__(self, result=None, error=None, speech_error=None):
        self.calls = []
        self.spoken = []
        self.engagement_calls = 0
        self.engagement_times = []
        self.language_updates = []
        self.render_language_updates = []
        self.user_language = "zh-CN"
        self._user_language_explicit = True
        self._conversation_render_language = None
        self.result = result or SimpleNamespace(appended=True, deduped=False, reason=None)
        self.error = error
        self.speech_error = speech_error

    def set_user_language(self, language):
        self.language_updates.append(language)
        self.user_language = language
        self._user_language_explicit = True

    def set_render_language(self, language):
        self.render_language_updates.append(language)
        self._conversation_render_language = language
        if not self._user_language_explicit:
            self.user_language = language

    def note_user_engagement(self, *, at=None):
        self.engagement_calls += 1
        self.engagement_times.append(at)

    async def append_context(self, **kwargs):
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return self.result

    async def mirror_assistant_speech(self, line, **kwargs):
        self.spoken.append((line, kwargs))
        if self.speech_error is not None:
            raise self.speech_error
        return {"ok": True, "audio_sent": True}


class _FakeConfigManager:
    def __init__(self, characters=None):
        self._characters = characters or {"当前猫娘": "Lan"}

    def load_characters(self):
        return self._characters

    async def aget_model_api_config(self, model_type, *, core_config=None):
        return self.get_model_api_config(model_type)

    def get_model_api_config(self, model_type):
        assert model_type == "recognition"
        return {
            "model": "fake-emotion-model",
            "base_url": "http://127.0.0.1:9/v1",
            "api_key": "fake-key",
            "provider_type": "openai_compatible",
        }


class _FakeLlm:
    def __init__(self, content):
        self.content = content
        self.messages = None
        self.invocations = 0
        self.closed = False

    async def ainvoke(self, messages):
        self.invocations += 1
        self.messages = messages
        return SimpleNamespace(content=self.content)

    async def aclose(self):
        self.closed = True


def _allow_local_mutation(request, payload=None, **kwargs):
    return None


def _prompt_field(prompt: str, label: str) -> str:
    prefix = f"{label}："
    for line in prompt.splitlines():
        if line.startswith(prefix):
            return line[len(prefix):]
    raise AssertionError(f"missing prompt field: {label}")


@pytest.mark.parametrize(
    (
        "payload",
        "expected_language",
        "language_updates",
        "render_updates",
        "manager_language",
        "explicit",
    ),
    [
        ({"language": "en"}, "en", ["en"], [], "en", True),
        ({"render_language": "ja"}, None, [], ["ja"], "ja", False),
        (
            {"i18n_language": "zh-TW", "render_language": "ja"},
            "zh-TW",
            ["zh-TW"],
            ["ja"],
            "zh-TW",
            True,
        ),
    ],
)
def test_icebreaker_request_language_provenance(
    monkeypatch,
    payload,
    expected_language,
    language_updates,
    render_updates,
    manager_language,
    explicit,
):
    manager = _FakeAppendContextManager()
    manager.user_language = "en"
    manager._user_language_explicit = False
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": manager})

    assert (
        icebreaker_router._absorb_request_language(payload, "Lan"),
        manager.language_updates,
        manager.render_language_updates,
        manager.user_language,
        manager._user_language_explicit,
    ) == (
        expected_language,
        language_updates,
        render_updates,
        manager_language,
        explicit,
    )
    if "render_language" in payload:
        assert manager._conversation_render_language == payload["render_language"]
    if expected_language is None:
        prompt_options = [{"id": "yes", "label": "はい"}]
        prompt_kwargs = {"recent_turns": [], "derail_streak": 0}
        assert build_icebreaker_free_text_prompts(
            payload, prompt_options, **prompt_kwargs
        ) == (
            build_icebreaker_free_text_prompts(
                {"i18n_language": "ja"}, prompt_options, **prompt_kwargs
            )
        )


async def _fake_cache_memory(**kwargs):
    return True, ""


@pytest.mark.asyncio
async def test_icebreaker_route_start_does_not_activate_game_route(monkeypatch):
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})

    result = await icebreaker_router.icebreaker_route_start(
        _FakeRequest({"lanlan_name": "Lan", "session_id": "icebreaker-day1"})
    )

    assert result["ok"] is True
    assert result["state"]["icebreaker_active"] is True
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is not None
    assert _get_active_game_route_state("Lan") is None


@pytest.mark.asyncio
async def test_icebreaker_route_start_falls_back_to_current_character(monkeypatch):
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})
    monkeypatch.setattr(icebreaker_router, "get_config_manager", lambda: _FakeConfigManager({"当前猫娘": "YUI"}))

    result = await icebreaker_router.icebreaker_route_start(
        _FakeRequest({"session_id": "icebreaker-day1"})
    )

    assert result["ok"] is True
    assert result["state"]["lanlan_name"] == "YUI"
    assert icebreaker_route_state._get_active_icebreaker_route_state("YUI") is not None


@pytest.mark.asyncio
async def test_icebreaker_route_start_requires_local_mutation_csrf(monkeypatch):
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})

    result = await icebreaker_router.icebreaker_route_start(
        _FakeRequest({"lanlan_name": "Lan", "session_id": "icebreaker-day1"}, mutation_headers=False)
    )

    assert result.status_code == 403
    assert b"csrf_validation_failed" in result.body
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is None


@pytest.mark.asyncio
async def test_icebreaker_context_endpoint_appends_session_history(monkeypatch):
    mgr = _FakeAppendContextManager()
    memory_cache_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "assistant",
            "text": "教程看完啦？",
            "session_id": "icebreaker-day1-test",
            "i18n_language": "zh-TW",
        })
    )

    assert result["ok"] is True
    assert result["method"] == "project_session_history"
    assert mgr.calls == [{
        "source": "icebreaker",
        "role": "assistant",
        "text": "教程看完啦？",
        "audience": "model",
        "timing": "when_ready",
        "lifetime": "session_family",
        "request_id": None,
        "ordering_key": "icebreaker-day1-test",
        "metadata": {
            "source": "new_user_icebreaker",
            "session_id": "icebreaker-day1-test",
        },
    }]
    assert memory_cache_calls == [{
        "character_name": "Lan",
        "role": "assistant",
        "text": "教程看完啦？",
        "language": "zh-TW",
        "render_language": None,
    }]
    assert mgr.engagement_calls == 0


@pytest.mark.asyncio
async def test_icebreaker_context_caches_user_choice_to_recent_memory(monkeypatch):
    mgr = _FakeAppendContextManager()
    memory_cache_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "user",
            "text": "可以，多陪一会儿",
            "session_id": "icebreaker-day1-test",
            "request_id": "choice-1",
        })
    )

    assert result["ok"] is True
    assert result["memory_cached"] is True
    assert memory_cache_calls == [{
        "character_name": "Lan",
        "role": "user",
        "text": "可以，多陪一会儿",
        "language": "zh-CN",
        "render_language": None,
    }]
    assert mgr.engagement_calls == 1


@pytest.mark.asyncio
async def test_icebreaker_context_preserves_user_request_ingress_time(monkeypatch):
    mgr = _FakeAppendContextManager()
    clock = {"now": 100.0}

    class _DelayedJsonRequest(_FakeRequest):
        async def json(self):
            clock["now"] = 200.0
            return self._payload

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    # icebreaker_context records entry-time request_arrival_time = time.time() directly.
    patch_module_clock(monkeypatch, icebreaker_router, time=lambda: clock["now"])

    async def fake_cache_memory(**_kwargs):
        return True, ""

    monkeypatch.setattr(
        icebreaker_router,
        "_cache_icebreaker_context_memory",
        fake_cache_memory,
    )
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _DelayedJsonRequest(
            {
                "lanlan_name": "Lan",
                "role": "user",
                "text": "可以，多陪一会儿",
                "session_id": "icebreaker-day1-test",
            }
        )
    )

    assert result["ok"] is True
    assert mgr.engagement_times == [100.0]


@pytest.mark.asyncio
async def test_icebreaker_choice_records_user_engagement(monkeypatch):
    mgr = _FakeAppendContextManager()
    clock = {"now": 100.0}

    class _DelayedJsonRequest(_FakeRequest):
        async def json(self):
            clock["now"] = 150.0
            return self._payload

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    # choice_arrival_time = time.time() likewise lives inside icebreaker_choice.
    patch_module_clock(monkeypatch, icebreaker_router, time=lambda: clock["now"])

    def record_choice(payload):
        clock["now"] = 200.0
        return {
            "ok": True,
            "lanlan_name": payload["lanlan_name"],
            "day": payload["day"],
        }

    monkeypatch.setattr(
        icebreaker_router,
        "record_tutorial_choice",
        record_choice,
    )
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_choice(
        _DelayedJsonRequest(
            {
                "lanlan_name": "Lan",
                "session_id": "icebreaker-day1-test",
                "day": "day1",
                "node_id": "welcome",
                "choice": "stay",
            },
            path="/api/icebreaker/choice",
        )
    )

    assert result["ok"] is True
    assert mgr.engagement_calls == 1
    assert mgr.engagement_times == [100.0]


@pytest.mark.asyncio
async def test_icebreaker_choice_write_failure_still_records_user_engagement(
    monkeypatch,
):
    mgr = _FakeAppendContextManager()

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    # As above: icebreaker_choice itself reads the clock.
    patch_module_clock(monkeypatch, icebreaker_router, time=lambda: 123.0)

    def fail_record_choice(_payload):
        raise OSError("state unavailable")

    monkeypatch.setattr(
        icebreaker_router,
        "record_tutorial_choice",
        fail_record_choice,
    )
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_choice(
        _FakeRequest(
            {
                "lanlan_name": "Lan",
                "session_id": "icebreaker-day1-test",
                "day": "day1",
                "node_id": "welcome",
                "choice": "stay",
            },
            path="/api/icebreaker/choice",
        )
    )

    assert result["ok"] is False
    assert result["reason"] == "choice_write_failed"
    assert mgr.engagement_calls == 1
    assert mgr.engagement_times == [123.0]


@pytest.mark.asyncio
async def test_icebreaker_context_cache_failure_does_not_block_context(monkeypatch):
    mgr = _FakeAppendContextManager()
    memory_cache_calls = []
    warning_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return False, "timeout"

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    monkeypatch.setattr(icebreaker_router.logger, "warning", lambda *args: warning_calls.append(args))
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "assistant",
            "text": "教程看完啦？",
            "session_id": "icebreaker-day1-test",
            "request_id": "line-1",
        })
    )

    assert result["ok"] is True
    assert result["memory_cached"] is False
    assert mgr.calls[0]["text"] == "教程看完啦？"
    assert memory_cache_calls == [{
        "character_name": "Lan",
        "role": "assistant",
        "text": "教程看完啦？",
        "language": "zh-CN",
        "render_language": None,
    }]
    assert warning_calls
    assert "icebreaker memory cache failed" in warning_calls[0][0]


@pytest.mark.asyncio
async def test_icebreaker_context_forwards_render_fallback_without_durable_locale(monkeypatch):
    mgr = _FakeAppendContextManager()
    mgr.user_language = "en"
    mgr._user_language_explicit = False
    memory_cache_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "assistant",
            "text": "教程看完啦？",
            "session_id": "icebreaker-day1-test",
            "request_id": "line-seeded",
            "render_language": "ja-JP",
        })
    )

    assert result["ok"] is True
    assert memory_cache_calls[0]["language"] is None
    assert memory_cache_calls[0]["render_language"] == "ja"
    assert mgr.render_language_updates == ["ja-JP"]
    assert mgr._user_language_explicit is False


@pytest.mark.asyncio
async def test_icebreaker_context_deduped_response_keeps_memory_cached_field(monkeypatch):
    mgr = _FakeAppendContextManager(result=SimpleNamespace(appended=False, deduped=True, reason="duplicate"))
    memory_cache_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "assistant",
            "text": "教程看完啦？",
            "session_id": "icebreaker-day1-test",
            "request_id": "line-1",
        })
    )

    assert result["ok"] is True
    assert result["deduped"] is True
    assert result["memory_cached"] is False
    assert memory_cache_calls == []


class _RealDedupAppendContextManager(_FakeAppendContextManager):
    """Routes append_context through LLMSessionManager's real request-id dedup."""

    def __init__(self):
        super().__init__()
        from main_logic.core import LLMSessionManager

        # Built without __init__, like test_new_user_icebreaker_context's
        # _make_mgr: only the fields append_context reads on this path are set.
        # If append_context starts reading another one, this fails with an
        # AttributeError that has nothing to do with the icebreaker.
        real = LLMSessionManager.__new__(LLMSessionManager)
        real.session = SimpleNamespace(_conversation_history=[])
        real.session_ready = True
        real.is_preparing_new_session = False
        real.message_cache_for_new_session = []
        real.next_session_context_messages = []
        real.lanlan_name = "Lan"
        real.master_name = "Master"
        self.real = real
        self._append = LLMSessionManager.append_context

    async def append_context(self, **kwargs):
        self.calls.append(kwargs)
        return await self._append(self.real, **kwargs)


@pytest.mark.asyncio
async def test_pending_hiding_line_is_cached_only_once_across_a_window_rebuild(monkeypatch):
    import asyncio

    mgr = _RealDedupAppendContextManager()
    cached = []
    started, release = asyncio.Event(), asyncio.Event()

    async def cache(**kwargs):
        cached.append(kwargs["text"])
        started.set()
        await release.wait()
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", cache)

    def send(session_id):
        icebreaker_route_state.activate_icebreaker_route("Lan", session_id)
        return icebreaker_router.icebreaker_context(_FakeRequest({
            "lanlan_name": "Lan", "session_id": session_id, "role": "assistant", "text": "藏在哪里呢？",
            "request_id": "icebreaker-assistant-1798400000000-abc123",
            "event": {"day": "1", "node_id": "seat-1604"},
        }))

    original = asyncio.create_task(send("icebreaker-day1-candy-original"))
    try:
        await asyncio.wait_for(started.wait(), 2)
        retry = await asyncio.wait_for(send("icebreaker-day1-candy-rebuilt"), 2)
    finally:
        release.set()
        first = await original
    assert first["ok"] and retry["ok"] and retry["deduped"]
    assert [line.content for line in mgr.real.session._conversation_history] == cached == ["藏在哪里呢？"]
    assert len(mgr.real.next_session_context_messages) == 1


@pytest.mark.asyncio
async def test_icebreaker_free_text_reply_sharing_the_users_request_id_is_kept(monkeypatch):
    """The page sends the composer's request id with the user's free text and
    with the reply to it. The reply must reach history; a retry of either line
    is still deduplicated."""
    mgr = _RealDedupAppendContextManager()
    memory_cache_calls = []

    async def fake_cache_memory(**kwargs):
        memory_cache_calls.append(kwargs)
        return True, ""

    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    def line(role, text):
        return _FakeRequest({
            "lanlan_name": "Lan",
            "role": role,
            "text": text,
            "session_id": "icebreaker-day1-test",
            "request_id": "req-free-1",
            "event": {"free_text": True, "request_id": "req-free-1"},
        })

    user = await icebreaker_router.icebreaker_context(line("user", "昨晚不才聊了火锅嘛"))
    reply = await icebreaker_router.icebreaker_context(line("assistant", "看来你对吃的印象很深呀"))
    retry = await icebreaker_router.icebreaker_context(line("assistant", "看来你对吃的印象很深呀"))
    user_retry = await icebreaker_router.icebreaker_context(line("user", "昨晚不才聊了火锅嘛"))

    assert user["ok"] is True and "deduped" not in user
    assert reply["ok"] is True and "deduped" not in reply
    assert retry["ok"] is True and retry["deduped"] is True
    assert user_retry["ok"] is True and user_retry["deduped"] is True
    assert [message.content for message in mgr.real.session._conversation_history] == [
        "昨晚不才聊了火锅嘛",
        "看来你对吃的印象很深呀",
    ]
    assert mgr.real.next_session_context_messages == [
        {"role": "Master", "text": "昨晚不才聊了火锅嘛"},
        {"role": "Lan", "text": "看来你对吃的印象很深呀"},
    ]
    assert [call["role"] for call in memory_cache_calls] == ["user", "assistant"]


@pytest.mark.asyncio
async def test_icebreaker_context_falls_back_to_active_session_id(monkeypatch):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", _fake_cache_memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", "active-session")

    result = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "role": "assistant",
            "text": "missing session still belongs to the active icebreaker",
        })
    )

    assert result["ok"] is True
    assert result["session_id"] == "active-session"
    assert mgr.calls[0]["ordering_key"] == "active-session"
    assert mgr.calls[0]["metadata"]["session_id"] == "active-session"


@pytest.mark.asyncio
async def test_icebreaker_context_memory_cache_uses_existing_cache_endpoint(monkeypatch):
    calls = []

    async def fake_post_memory_server(
        endpoint,
        character_name,
        payload,
        *,
        timeout_s,
        language,
        render_language,
    ):
        calls.append({
            "endpoint": endpoint,
            "lanlan_name": character_name,
            "payload": payload,
            "timeout_s": timeout_s,
            "language": language,
            "render_language": render_language,
        })
        return True, "", {"status": "cached", "count": 1}

    import main_logic.cross_server as cross_server

    monkeypatch.setattr(cross_server, "_post_memory_server", fake_post_memory_server)

    ok, err = await icebreaker_router._cache_icebreaker_context_memory(
        character_name="Lan",
        role="user",
        text="可以，多陪一会儿",
        language="zh-TW",
        render_language="ja",
    )

    assert ok is True
    assert err == ""
    assert calls == [{
        "endpoint": "cache",
        "lanlan_name": "Lan",
        "payload": [{
            "role": "user",
            "content": [{"type": "text", "text": "可以，多陪一会儿"}],
        }],
        "timeout_s": icebreaker_router.ICEBREAKER_MEMORY_CACHE_TIMEOUT_SECONDS,
        "language": "zh-TW",
        "render_language": "ja",
    }]


def test_icebreaker_free_text_decision_parser_strips_markdown_and_watermark():
    decision = parse_icebreaker_free_text_decision(
        """```json
        {
          "action": "respond_and_keep_options",
          "choice": "",
          "reply": "嗯，本喵听见了。======以上为新用户破冰插话解释器系统提示======"
        }
        ```"""
    )

    assert decision == {
        "action": "respond_and_keep_options",
        "choice": "",
        "reply": "嗯，本喵听见了。",
        "topic_state": "on_topic",
    }


def test_icebreaker_free_text_decision_parser_rejects_invalid_choice():
    decision = parse_icebreaker_free_text_decision(
        '{"action":"choose","choice":"C","reply":"走 C。"}'
    )

    assert decision["action"] == "respond_and_keep_options"
    assert decision["choice"] == ""
    assert decision["reply"] == "走 C。"


def test_icebreaker_free_text_decision_parser_clears_choose_reply():
    decision = parse_icebreaker_free_text_decision(
        '{"action":"choose","choice":"A","reply":"我选 A 喵。","topic_state":"on_topic"}'
    )

    assert decision == {
        "action": "choose",
        "choice": "A",
        "reply": "",
        "topic_state": "on_topic",
    }


def test_icebreaker_free_text_decision_parser_normalizes_topic_state():
    decision = parse_icebreaker_free_text_decision(
        '{"action":"respond_and_keep_options","choice":"","reply":"我听见啦。","topic_state":"soft_derail"}'
    )

    assert decision == {
        "action": "respond_and_keep_options",
        "choice": "",
        "reply": "我听见啦。",
        "topic_state": "soft_derail",
    }


def test_icebreaker_free_text_prompt_keeps_exit_judgment_contextual():
    system_prompt, user_prompt = build_icebreaker_free_text_prompts(
        {
            "i18n_language": "zh-CN",
            "day": "3",
            "node_id": "1A",
            "assistant_line": "第三天，本喵想多争取五分钟。",
            "user_text": "你这句没听懂，能说人话吗",
            "free_text_derail_streak": 1,
            "recent_free_text_turns": [
                {
                    "user_text": "我们来聊赛伯朋克2077吧",
                    "action": "respond_and_keep_options",
                    "reply": "赛伯朋克2077超带感喵！不过先帮本喵选一下压住还是偷看？",
                },
                {
                    "user_text": "不是聊赛伯朋克吗",
                    "action": "respond_and_keep_options",
                    "reply": "赛伯朋克的话题可以续上，不过先看看这两个小选项？",
                },
            ],
        },
        [
            {"choice": "A", "label": "可以，先试五分钟"},
            {"choice": "B", "label": "别得意，稳住"},
        ],
        recent_turns=[
            {
                "user_text": "我们来聊赛伯朋克2077吧",
                "action": "respond_and_keep_options",
                "reply": "赛伯朋克的话题可以续上，不过先看看这两个小选项？",
            },
            {
                "user_text": "不是聊赛伯朋克吗",
                "action": "respond_and_keep_options",
                "reply": "赛伯朋克的话题可以续上，不过先看看这两个小选项？",
            },
        ],
        derail_streak=1,
    )

    assert "不要做关键词匹配式判断" in system_prompt
    assert "结合 YUI 当前台词、当前选项和用户自由输入的整体语义" in system_prompt
    assert "追问当前台词/选项、没听懂、吐槽、调侃、短寒暄" in system_prompt
    assert "最新一句的真实意图优先于次数统计" in system_prompt
    assert "追问当前台词/选项" in system_prompt
    assert "短寒暄" in system_prompt
    assert "当前问题的回答但还不够明确选 A/B" in system_prompt
    assert "soft_derail：用户抛出普通聊天/新任务/现实计划/其他作品或事件" in system_prompt
    assert "明确表达暂时不选、不想继续、随便你决定、要求转入普通聊天" in system_prompt
    assert "已经自然接住并轻轻带回过一次后" in system_prompt
    assert "用户第一次抛出新话题但没有明确拒绝当前选择时" in system_prompt
    assert "优先 respond_and_keep_options" in system_prompt
    assert "如果后续仍坚持新话题，再 release" in system_prompt
    assert "第一次明显转场也可以 release" not in system_prompt
    assert "不需要用户逐字说“退出/跳过”" in system_prompt
    assert "不要按词表或例句匹配" in system_prompt
    assert "是在帮助完成当前破冰选择，还是在发起普通聊天" in system_prompt
    assert "破冰先放一边/晚点再继续" in system_prompt
    assert "GTA6" not in system_prompt
    assert "???" not in system_prompt
    assert "不要反复用“先看选项”" in system_prompt
    assert "当前问题或两个选项的核心差异" in system_prompt
    assert "topic_state 只能是" in system_prompt
    assert "on_topic" in system_prompt
    assert "soft_derail" in system_prompt
    assert "hard_exit" in system_prompt
    assert "连续跑题状态" in user_prompt
    assert "连续跑题状态：1" in user_prompt
    assert "YUI 当前台词：第三天，本喵想多争取五分钟。" in user_prompt
    assert "近期自由输入记录" in user_prompt
    assert "我们来聊赛伯朋克2077吧" in user_prompt
    assert "不是聊赛伯朋克吗" in user_prompt
    assert "用户自由输入：你这句没听懂，能说人话吗" in user_prompt
    assert "choose|respond_and_keep_options|release" in user_prompt
    assert "topic_state" in user_prompt
    assert "那破冰先放一边" not in user_prompt


def test_icebreaker_free_text_prompt_uses_i18n_templates():
    base_payload = {
        "day": "1",
        "node_id": "1A",
        "assistant_line": "先从哪里开始？",
        "user_text": "I want to talk about cars",
        "free_text_derail_streak": 0,
        "recent_free_text_turns": [],
    }
    options = [
        {"choice": "A", "label": "Nicknames first"},
        {"choice": "B", "label": "Chat style first"},
    ]

    zh_system, zh_user = build_icebreaker_free_text_prompts(
        {**base_payload, "i18n_language": "zh-CN"},
        options,
        recent_turns=[],
        derail_streak=0,
    )
    en_system, en_user = build_icebreaker_free_text_prompts(
        {**base_payload, "i18n_language": "en-US"},
        options,
        recent_turns=[],
        derail_streak=0,
    )
    ja_system, ja_user = build_icebreaker_free_text_prompts(
        {**base_payload, "i18n_language": "ja-JP"},
        options,
        recent_turns=[],
        derail_streak=0,
    )
    tw_system, tw_user = build_icebreaker_free_text_prompts(
        {**base_payload, "i18n_language": "zh-TW"},
        options,
        recent_turns=[],
        derail_streak=0,
    )

    assert "你是 N.E.K.O 新用户破冰插话解释器" in zh_system
    assert "回复语言：zh" in zh_user
    assert "You are the N.E.K.O new-user icebreaker free-text interpreter" in en_system
    assert "Reply language: en" in en_user
    assert "回复语言：" not in en_user
    assert "N.E.K.O 新規ユーザー向けアイスブレイク" in ja_system
    assert "返信言語：ja" in ja_user
    assert "N.E.K.O 新使用者破冰插話解釋器" in tw_system
    assert "回覆語言：zh-TW" in tw_user
    assert "回复语言：" not in tw_user

    pt_system, pt_user = build_icebreaker_free_text_prompts(
        {**base_payload, "i18n_language": "pt-BR"},
        options,
        recent_turns=[],
        derail_streak=0,
    )
    assert "Você é o interpretador" in pt_system
    assert "Opções atuais" in pt_user
    assert "Idioma da resposta: pt" in pt_user


def test_icebreaker_free_text_prompt_token_caps_dynamic_fields():
    register_truncate_to_tokens(truncate_to_tokens)

    _, user_prompt = build_icebreaker_free_text_prompts(
        {
            "day": "1",
            "node_id": "1",
            "i18n_language": "zh-CN",
            "assistant_line": "猫" * 3000,
            "user_text": "狗" * 3000,
        },
        [
            {"choice": "A", "label": "甲" * 1200},
            {"choice": "B", "label": "乙" * 1200},
        ],
        recent_turns=[
            {"user_text": "前" * 1000, "action": "respond_and_keep_options", "reply": "回" * 1000}
            for _ in range(8)
        ],
        derail_streak=0,
    )

    assistant_line = _prompt_field(user_prompt, "YUI 当前台词")
    user_text = _prompt_field(user_prompt, "用户自由输入")
    options = json.loads(_prompt_field(user_prompt, "当前选项"))
    turns = json.loads(_prompt_field(user_prompt, "近期自由输入记录"))

    assert count_tokens(assistant_line) <= ICEBREAKER_FREE_TEXT_ASSISTANT_LINE_MAX_TOKENS
    assert count_tokens(user_text) <= ICEBREAKER_FREE_TEXT_USER_TEXT_MAX_TOKENS
    assert count_tokens(options[0]["label"]) <= ICEBREAKER_FREE_TEXT_OPTION_LABEL_MAX_TOKENS
    assert count_tokens(options[1]["label"]) <= ICEBREAKER_FREE_TEXT_OPTION_LABEL_MAX_TOKENS
    assert len(turns) <= ICEBREAKER_FREE_TEXT_HISTORY_MAX_ITEMS
    assert count_tokens(turns[0]["user_text"]) <= ICEBREAKER_FREE_TEXT_HISTORY_TEXT_MAX_TOKENS
    assert count_tokens(turns[0]["reply"]) <= ICEBREAKER_FREE_TEXT_REPLY_MAX_TOKENS


@pytest.mark.asyncio
async def test_icebreaker_free_text_interpreter_calls_emotion_llm_with_watermark(monkeypatch):
    fake_llm = _FakeLlm('{"action":"choose","choice":"A","reply":""}')
    create_calls = []

    async def fake_create_chat_llm_async(model, base_url, api_key, **kwargs):
        create_calls.append({
            "model": model,
            "base_url": base_url,
            "api_key": api_key,
            "kwargs": kwargs,
        })
        return fake_llm

    monkeypatch.setattr(icebreaker_router, "get_config_manager", lambda: _FakeConfigManager())
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "create_chat_llm_async", fake_create_chat_llm_async, raising=False)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_free_text_interpret(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "icebreaker-day1-test",
            "day": "1",
            "node_id": "1",
            "i18n_language": "zh-CN",
            "assistant_line": "现在开始跟我聊天吧！",
            "options": [
                {"choice": "A", "label": "可以，先聊五分钟"},
                {"choice": "B", "label": "别得意，稳住"},
            ],
            "user_text": "可以，先试五分钟",
        }, path="/api/icebreaker/free-text/interpret")
    )

    assert result == {"ok": True, "action": "choose", "choice": "A", "reply": "", "topic_state": "on_topic"}
    assert create_calls[0]["model"] == "fake-emotion-model"
    assert create_calls[0]["kwargs"]["provider_type"] == "openai_compatible"
    assert create_calls[0]["kwargs"]["timeout"] == ICEBREAKER_FREE_TEXT_INTERPRETER_TIMEOUT_SECONDS
    assert create_calls[0]["kwargs"]["max_completion_tokens"] == ICEBREAKER_FREE_TEXT_OUTPUT_MAX_TOKENS
    assert fake_llm.closed is True
    assert "======以上为新用户破冰插话解释器系统提示======" in fake_llm.messages[0].content
    assert "用户自由输入：可以，先试五分钟" in fake_llm.messages[1].content


_CANDY_SESSION = "icebreaker-day1-candy-example"


def _candy_request(node, user_text, locale="zh-CN"):
    opening = node == "seat-1601"
    labels = ("闭眼不许偷看", "闭眼数到三") if opening else ("坐垫底下", "猫耳后面")
    return _FakeRequest({
        "lanlan_name": "Lan", "session_id": _CANDY_SESSION, "day": "1", "node_id": node,
        "i18n_language": locale, "assistant_line": "你藏，我找！" if opening else "藏好了吗？",
        "options": [{"choice": key, "label": label} for key, label in zip("AB", labels)],
        "user_text": user_text,
    }, path="/api/icebreaker/free-text/interpret")


def _start_candy(monkeypatch, llm):
    requests = []

    async def make_client(*args, **kwargs):
        requests.append(kwargs)
        return llm

    monkeypatch.setattr(icebreaker_router, "get_config_manager", _FakeConfigManager)
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "create_chat_llm_async", make_client)
    icebreaker_route_state.activate_icebreaker_route("Lan", _CANDY_SESSION)
    return requests


@pytest.mark.asyncio
@pytest.mark.parametrize(("node", "choice"), [("seat-1601", "A"), ("seat-1601", "B"), ("seat-1604", "B")])
@pytest.mark.parametrize(("locale", "count", "ear"), [
    ("zh-CN", "数到三", "猫耳"), ("zh-TW", "數到三", "貓耳"), ("ja", "三つ", "猫耳"),
    ("ko", "셋", "고양이 귀"), ("en", "three", "cat ears"), ("ru", "трёх", "уш"),
    ("es", "tres", "orejas"), ("pt", "três", "orelhas"),
])
async def test_candy_uses_one_node_specific_recognition(monkeypatch, locale, count, ear, node, choice):
    opening = node == "seat-1601"
    if opening:
        intent = "eyes_shut" if choice == "A" else "count_to_three"
        text = "不准看呀" if choice == "A" else "数到三再开始找吧"
        llm = _FakeLlm(json.dumps({"intent": intent, "reply": ""}))
    else:
        text = "（悄悄拨开她右边的猫耳，把糖塞在耳后）"
        llm = _FakeLlm(json.dumps({"action": "choose", "choice": choice, "reply": "discard"}))
    requests = _start_candy(monkeypatch, llm)
    result = await icebreaker_router.icebreaker_free_text_interpret(_candy_request(node, text, locale))
    assert len(requests) == 1 and llm.invocations == 1 and llm.closed
    assert result == {"ok": True, "action": "choose", "choice": choice, "reply": "", "topic_state": "on_topic"}
    system, user = (message.content for message in llm.messages)
    assert system.endswith("======以上为新用户破冰插话解释器系统提示======")
    if opening:
        assert all(word in system for word in (count, "eyes_shut", "count_to_three", "ask", "chat"))
        assert "respond_and_keep_options" not in system + user
        assert "choice" not in user and "seat-1601" not in user
        assert "闭眼不许偷看" not in user and "闭眼数到三" not in user
    else:
        assert node in system and ear in system and "seat-1601" not in system
        assert all(field in system for field in ("respond_and_keep_options", "release", "on_topic"))
        assert "count_to_three" not in system + user and "choice" in user
    assert "50" in system and "seat_name" not in system + user
    assert text in user and text not in system


@pytest.mark.asyncio
@pytest.mark.parametrize(("intent", "user", "reply", "action", "topic"), [
    ("ask", "为什么要闭眼？", "这样才不知道糖藏在哪儿呀。", "respond_and_keep_options", "on_topic"),
    ("chat", "算了，聊点别的吧。", "好呀，最近怎么样？", "release", "hard_exit"),
])
async def test_candy_opening_maps_replies_without_advancing(monkeypatch, intent, user, reply, action, topic):
    llm = _FakeLlm(json.dumps({"intent": intent, "reply": reply}))
    _start_candy(monkeypatch, llm)
    result = await icebreaker_router.icebreaker_free_text_interpret(_candy_request("seat-1601", user))
    assert result == {"ok": True, "action": action, "choice": "", "reply": reply, "topic_state": topic}
    assert llm.invocations == 1 and llm.closed


@pytest.mark.parametrize("payload", [
    {"action": "choose", "choice": "A"},
    {"intent": "unknown", "reply": "unsafe"},
    {"intent": ["eyes_shut"], "reply": ""},
    {"intent": "eyes_shut", "choice": "B", "reply": ""},
    {"intent": "count_to_three", "reply": None},
])
def test_candy_opening_rejects_mixed_or_invalid_decisions(payload):
    result = parse_icebreaker_free_text_decision(json.dumps(payload), candy_opening=True)
    assert result == {"action": "respond_and_keep_options", "choice": "", "topic_state": "on_topic", "reply": ""}


def test_candy_opening_does_not_replay_labels_or_old_decisions():
    data = {"day": 1, "node_id": "seat-1601", "session_id": _CANDY_SESSION, "i18n_language": "en",
            "assistant_line": "You hide, I seek!", "user_text": "Three, please."}
    recent = [{"user_text": "Give me a minute", "reply": "How long?", "choice": "B", "action": "choose"}]
    options = [{"choice": "A", "label": "First label"}, {"choice": "B", "label": "Other label"}]
    system, prompt = build_icebreaker_free_text_prompts(data, options, recent_turns=recent, derail_streak=1)
    assert "count_to_three" in system
    assert prompt.splitlines() == [
        "Youyi: You hide, I seek!", "Player: Give me a minute", "Youyi: How long?", "Player: Three, please."
    ]
    for unrelated in ({"day": 2}, {"session_id": "legacy"}, {"node_id": "seat-1604"}, {"node_id": "1"}):
        system, prompt = build_icebreaker_free_text_prompts(
            {**data, **unrelated}, options, recent_turns=recent, derail_streak=1,
        )
        assert "count_to_three" not in system
        assert "First label" in prompt and "Other label" in prompt
    regular = parse_icebreaker_free_text_decision('{"intent":"count_to_three","reply":""}')
    assert regular["action"] != "choose"


@pytest.mark.asyncio
@pytest.mark.parametrize(("text", "action", "reply", "topic"), [
    ("（把糖塞进冰箱）", "release", "冰箱？我爪子够不着门把手呀！", "on_topic"),
    ("还没，等等！", "respond_and_keep_options", "好，我再等一下。", "on_topic"),
    ("不玩了，讲讲星星吧。", "release", "想先听哪颗星星的故事？", "hard_exit"),
])
async def test_candy_keeps_the_recognition_reply_without_inventing_a_choice(monkeypatch, text, action, reply, topic):
    llm = _FakeLlm(json.dumps({"action": action, "choice": "A", "reply": reply, "topic_state": topic}))
    _start_candy(monkeypatch, llm)
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    result = await icebreaker_router.icebreaker_free_text_interpret(_candy_request("seat-1604", text))
    assert result == {"ok": True, "action": action, "choice": "", "reply": reply, "topic_state": topic}
    assert llm.invocations == 1 and llm.closed
    assert not mgr.calls and not mgr.spoken


def test_candy_omits_empty_history_but_keeps_the_real_exchange_for_a_clarification():
    data = {"day": 1, "node_id": "seat-1604", "i18n_language": "en", "user_text": "Under it!"}
    _, empty = build_icebreaker_free_text_prompts(data, [], recent_turns=[], derail_streak=1)
    assert "Derail streak" not in empty and "Recent free-text turns" not in empty
    _, follow_up = build_icebreaker_free_text_prompts(
        data, [], recent_turns=[{"user_text": "The cushion?", "reply": "Where exactly?", "seat_name": "Nimbus"}],
        derail_streak=0,
    )
    assert "The cushion?" in follow_up and "Where exactly?" in follow_up
    assert "Nimbus" not in follow_up and "seat_name" not in follow_up


@pytest.mark.asyncio
@pytest.mark.parametrize(("clip", "line"), [(1605, "原来在坐垫下面！"), (1606, "原来在耳朵后面！")])
async def test_candy_handoff_appends_only_the_actual_ending(monkeypatch, clip, line):
    mgr = _FakeAppendContextManager()
    cached = []

    async def memory(**kwargs):
        cached.append(kwargs["text"])
        return True, ""

    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(icebreaker_router, "_cache_icebreaker_context_memory", memory)
    icebreaker_route_state.activate_icebreaker_route("Lan", _CANDY_SESSION)
    result = await icebreaker_router.icebreaker_context(_FakeRequest({
        "lanlan_name": "Lan", "session_id": _CANDY_SESSION, "role": "assistant", "text": line,
        "event": {"day": "1", "node_id": f"seat-{clip}", "handoff": True, "seat_name": "Nimbus"},
    }))
    assert result["ok"] and cached == [line]
    assert [(call["role"], call["text"]) for call in mgr.calls] == [("assistant", line)]
    assert "Nimbus" not in str(mgr.calls)
    assert not mgr.spoken


def test_legacy_name_decision_cannot_select_a_hiding_place():
    result = parse_icebreaker_free_text_decision(
        '{"action":"choose","choice":"A","seat_name":"Nimbus","reply":"Nimbus"}'
    )
    assert result == {"action": "respond_and_keep_options", "choice": "", "reply": "", "topic_state": "on_topic"}


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["context", "choice", "speak", "free_text_interpret"])
async def test_retired_naming_session_cannot_supply_candy_actions(monkeypatch, endpoint):
    old = "icebreaker-day1-old"
    icebreaker_route_state.activate_icebreaker_route("Lan", old)
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    for name in ("get_session_manager", "get_config_manager", "record_tutorial_choice"):
        monkeypatch.setattr(icebreaker_router, name, lambda *a, **kw: pytest.fail("stale scene reached a writer"))
    body = {"lanlan_name": "Lan", "session_id": old, "day": "1"}
    event = {"day": "1", "node_id": "seat-1604"}
    if endpoint == "context":
        body.update(event=event, role="user", text="Nimbus")
    elif endpoint == "speak":
        body.update(event=event, line="Nimbus")
    elif endpoint == "choice":
        body.update(node_id="seat-1604", choice="A", label="Nimbus")
    else:
        body.update(node_id="seat-1604", user_text="Nimbus", options=[{"choice": "A", "label": "Nimbus"}])
    result = await getattr(icebreaker_router, "icebreaker_" + endpoint)(_FakeRequest(body))
    assert result["skipped"] == "stale_session"
    assert "Nimbus" not in str(result)


@pytest.mark.asyncio
@pytest.mark.parametrize("reload", [False, True])
async def test_candy_ignores_recognition_that_outlived_its_owner(monkeypatch, reload):
    class LateRecognition(_FakeLlm):
        async def ainvoke(self, messages):
            icebreaker_route_state.finalize_icebreaker_route("Lan", _CANDY_SESSION)
            if reload:
                icebreaker_route_state.activate_icebreaker_route("Lan", _CANDY_SESSION)
            return await super().ainvoke(messages)

    llm = LateRecognition('{"action":"choose","choice":"B"}')
    _start_candy(monkeypatch, llm)
    result = await icebreaker_router.icebreaker_free_text_interpret(_candy_request("seat-1604", "藏在你耳后！"))
    assert result["skipped"] == "stale_session"
    assert "choice" not in result and "reply" not in result and llm.closed
    assert icebreaker_route_state.is_icebreaker_route_active("Lan") is reload


@pytest.mark.asyncio
async def test_icebreaker_free_text_interpreter_rejects_missing_session_id(monkeypatch):
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_free_text_interpret(
        _FakeRequest({
            "lanlan_name": "Lan",
            "day": "1",
            "node_id": "1",
            "i18n_language": "zh-CN",
            "assistant_line": "现在开始跟我聊天吧！",
            "options": [
                {"choice": "A", "label": "可以，先聊五分钟"},
                {"choice": "B", "label": "别得意，稳住"},
            ],
            "user_text": "可以，先试五分钟",
        }, path="/api/icebreaker/free-text/interpret")
    )

    assert result["ok"] is False
    assert result["reason"] == "missing_session_id"


@pytest.mark.asyncio
async def test_icebreaker_free_text_interpreter_does_not_absorb_language_before_route_is_active(monkeypatch):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)

    result = await icebreaker_router.icebreaker_free_text_interpret(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "icebreaker-day1-test",
            "day": "1",
            "node_id": "1",
            "i18n_language": "ja",
            "render_language": "ko",
            "assistant_line": "今から話しましょう。",
            "options": [
                {"choice": "A", "label": "はい"},
                {"choice": "B", "label": "あとで"},
            ],
            "user_text": "こんにちは",
        }, path="/api/icebreaker/free-text/interpret")
    )

    assert result["ok"] is False
    assert result["reason"] == "route_not_active"
    assert mgr.language_updates == []
    assert mgr.render_language_updates == []


@pytest.mark.asyncio
async def test_icebreaker_free_text_invalid_options_do_not_absorb_language(monkeypatch):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    icebreaker_route_state.activate_icebreaker_route("Lan", "active-session")

    result = await icebreaker_router.icebreaker_free_text_interpret(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "active-session",
            "user_text": "keep going",
            "i18n_language": "ja",
            "render_language": "ko",
            "options": [],
        }, path="/api/icebreaker/free-text/interpret")
    )

    assert result == {"ok": False, "reason": "missing_options", "lanlan_name": "Lan"}
    assert mgr.language_updates == []
    assert mgr.render_language_updates == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("endpoint_name", "payload", "method", "calls_attribute"),
    [
        (
            "icebreaker_context", {"role": "assistant", "text": "late line"},
            "project_session_history", "calls",
        ),
        (
            "icebreaker_speak", {"line": "late line"}, "project_tts", "spoken",
        ),
    ],
)
async def test_icebreaker_endpoints_reject_stale_locale_updates(
    monkeypatch,
    endpoint_name,
    payload,
    method,
    calls_attribute,
):
    manager = _FakeAppendContextManager(
        error=AssertionError("stale context must not append"),
        speech_error=AssertionError("stale speech must not run"),
    )
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": manager})
    monkeypatch.setattr(
        system_router,
        "_validate_local_mutation_request",
        _allow_local_mutation,
    )
    icebreaker_route_state.activate_icebreaker_route("Lan", "active-session")

    result = await getattr(icebreaker_router, endpoint_name)(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "old-session",
            "render_language": "ja",
            **payload,
        })
    )

    assert (result["ok"], result["skipped"], result["reason"], result["method"]) == (
        True, "stale_session", "session_id_mismatch", method,
    )
    assert getattr(manager, calls_attribute) == []
    assert manager.render_language_updates == []


@pytest.mark.asyncio
async def test_icebreaker_speak_uses_independent_project_tts(monkeypatch):
    mgr = _FakeAppendContextManager()
    mgr.user_language = "en"
    mgr._user_language_explicit = False
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_speak(
        _FakeRequest({
            "lanlan_name": "Lan",
            "line": "现在开始跟我聊天吧",
            "session_id": "icebreaker-day1-test",
            "request_id": "icebreaker-tts-1",
            "mirror_text": False,
            "emit_turn_end": True,
            "interrupt_audio": True,
            "render_language": "ja",
        })
    )

    assert result["ok"] is True
    assert result["method"] == "project_tts"
    assert mgr.render_language_updates == ["ja"]
    assert mgr.user_language == "ja"
    assert mgr._user_language_explicit is False
    assert mgr.spoken == [("现在开始跟我聊天吧", {
        "metadata": {
            "source": "new_user_icebreaker",
            "kind": "new_user_icebreaker",
            "session_id": "icebreaker-day1-test",
            "mirror": {
                "kind": "new_user_icebreaker",
                "session_id": "icebreaker-day1-test",
                "event": {},
            },
        },
        "request_id": "icebreaker-tts-1",
        "mirror_text": False,
        "emit_turn_end_after": True,
        "interrupt_audio": True,
    })]


@pytest.mark.asyncio
@pytest.mark.parametrize(("overrides", "correlated"), [
    ({}, True),
    ({"request_id": "icebreaker-user-1798400000000-abc123"}, False),
    ({"request_id": "icebreaker-tts-1798400000000-ABC123"}, False),
    ({"request_id": "icebreaker-tts-1798400000000-abc12"}, False),
    ({"request_id": "icebreaker-tts-1798400000000-abc123\n"}, False),
    ({"request_id": "icebreaker-tts-1798400000000-" + "a" * 1000}, False),
    ({"request_id": "icebreaker-tts-１７９８４００００００００-abc123"}, False),
    ({"request_id": None, "event": {
        "source": "new_user_icebreaker", "kind": "icebreaker-line",
        "request_id": "icebreaker-tts-1798400000000-abc123",
    }}, False),
    ({"event": {"source": "new_user_icebreaker", "kind": "context"}}, False),
    ({"event": {"source": "game_route", "kind": "icebreaker-line"}}, False),
    ({"mirror_text": True}, False),
])
async def test_icebreaker_speak_only_correlates_its_own_audio_takeover(monkeypatch, overrides, correlated):
    from tests.unit.test_core_game_route_memory_contract import (
        _FakeAliveThread, _FakeConnectedWebSocket, _make_manager,
    )

    mgr = _make_manager()
    del mgr.send_user_activity  # Exercise the real USER_ACTIVITY writer.
    mgr.websocket = _FakeConnectedWebSocket()
    mgr.tts_thread = _FakeAliveThread()
    mgr.tts_ready = True
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    session_id = "icebreaker-day1-audio"
    icebreaker_route_state.activate_icebreaker_route("Lan", session_id)
    payload = {
        "lanlan_name": "Lan", "line": "练习对白", "session_id": session_id,
        "mirror_text": False, "emit_turn_end": True, "interrupt_audio": True,
        "request_id": "icebreaker-tts-1798400000000-abc123",
        "event": {"kind": "icebreaker-line", "source": "new_user_icebreaker", "voice_key": "sample"},
        **overrides,
    }
    try:
        result = await icebreaker_router.icebreaker_speak(_FakeRequest(payload, path="/api/icebreaker/speak"))
    finally:
        icebreaker_route_state.finalize_icebreaker_route("Lan", session_id)
    assert result["ok"] and result["audio_queued"]
    expected = {"type": "user_activity", "interrupted_speech_id": "old-speech"}
    if correlated:
        expected["icebreaker_request_id"] = payload["request_id"]
    assert mgr.websocket.sent[0] == expected
    assert mgr.audio_resampler.cleared
    assert result["speech_id"] != "old-speech"
    await mgr.send_user_activity()
    assert mgr.websocket.sent[-1] == {
        "type": "user_activity", "interrupted_speech_id": result["speech_id"],
    }


@pytest.mark.asyncio
async def test_other_mirror_cannot_tag_its_interrupt_with_an_icebreaker_event():
    from tests.unit.test_core_game_route_memory_contract import _make_manager
    from utils.mirror_meta import build_mirror_meta

    mgr = _make_manager()  # send_user_activity only accepts the original positional argument.
    await mgr.mirror_assistant_speech(
        "练习对白",
        metadata=build_mirror_meta(
            source="game_route", kind="soccer", session_id="round-1",
            event={"source": "new_user_icebreaker", "kind": "icebreaker-line"},
        ),
        request_id="icebreaker-tts-1798400000000-abc123",
        mirror_text=False, interrupt_audio=True,
    )
    assert mgr.user_activity == ["old-speech"]


@pytest.mark.asyncio
async def test_icebreaker_speak_coerces_numeric_false_options(monkeypatch):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_speak(
        _FakeRequest({
            "lanlan_name": "Lan",
            "line": "现在开始跟我聊天吧",
            "session_id": "icebreaker-day1-test",
            "mirror_text": 0,
            "emit_turn_end": 0,
        })
    )

    assert result["ok"] is True
    assert mgr.spoken[0][1]["mirror_text"] is False
    assert mgr.spoken[0][1]["emit_turn_end_after"] is False


@pytest.mark.asyncio
async def test_icebreaker_speak_falls_back_to_active_session_id(monkeypatch):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    icebreaker_route_state.activate_icebreaker_route("Lan", "active-session")

    result = await icebreaker_router.icebreaker_speak(
        _FakeRequest({
            "lanlan_name": "Lan",
            "line": "现在开始跟我聊天吧",
        })
    )

    assert result["ok"] is True
    assert mgr.spoken[0][1]["metadata"]["session_id"] == "active-session"


@pytest.mark.asyncio
async def test_icebreaker_speak_returns_structured_failure_when_project_tts_fails(monkeypatch):
    mgr = _FakeAppendContextManager(speech_error=RuntimeError("tts down"))
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_speak(
        _FakeRequest({
            "lanlan_name": "Lan",
            "line": "现在开始跟我聊天吧",
            "session_id": "icebreaker-day1-test",
        })
    )

    assert result["ok"] is False
    assert result["reason"] == "project_tts_failed"
    assert result["audio_sent"] is False
    assert result["method"] == "project_tts"


@pytest.mark.asyncio
async def test_icebreaker_route_end_clears_only_icebreaker_state(monkeypatch):
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})
    icebreaker_route_state.activate_icebreaker_route("Lan", "icebreaker-day1-test")

    result = await icebreaker_router.icebreaker_route_end(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "icebreaker-day1-test",
            "reason": "icebreaker_handoff",
        })
    )

    assert result["ok"] is True
    assert result["state"]["icebreaker_active"] is False
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is None
    assert _get_active_game_route_state("Lan") is None


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("stale_preference", [{}, {"i18n_language": "ko"}, {"language": "ko"}, {"lang": "ko"}])
async def test_candy_end_restores_current_ui_language_without_overriding_conversation_preference(
    monkeypatch, explicit, stale_preference,
):
    mgr = _FakeAppendContextManager()
    mgr._user_language_explicit = explicit
    mgr.user_language = "ja" if explicit else "zh-CN"
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    owner = {"lanlan_name": "Lan", "session_id": "icebreaker-day1-candy-active"}
    started = await icebreaker_router.icebreaker_route_start(_FakeRequest({**owner, "render_language": "zh-CN"}))
    assert started["ok"]
    # An exiting renderer may still have an older preference than the live conversation.
    result = await icebreaker_router.icebreaker_route_end(
        _FakeRequest({**owner, "render_language": "en", **stale_preference})
    )
    assert result["ok"]
    assert mgr.language_updates == []
    assert mgr.render_language_updates == ["zh-CN", "en"]
    assert mgr.user_language == ("ja" if explicit else "en")
    assert mgr._user_language_explicit is explicit
    # A duplicate end must not overwrite a later update to the live chat.
    await icebreaker_router.icebreaker_route_end(_FakeRequest({**owner, "render_language": "ko"}))
    assert mgr.render_language_updates == ["zh-CN", "en"]


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "stale", "other_route", "legacy"])
async def test_only_the_matching_candy_exit_may_restore_language(monkeypatch, case):
    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    sid = "legacy" if case == "legacy" else "icebreaker-day1-candy-active"
    icebreaker_route_state.activate_icebreaker_route("Lan", sid)
    if case == "other_route":
        monkeypatch.setattr(icebreaker_router, "is_external_route_locked", lambda *args, **kwargs: True)
    requested = {"missing": "", "stale": "icebreaker-day1-candy-previous"}.get(case, sid)
    await icebreaker_router.icebreaker_route_end(_FakeRequest({
        "lanlan_name": "Lan", "session_id": requested, "render_language": "en", "i18n_language": "ja",
    }))
    assert mgr.render_language_updates == []
    assert mgr.language_updates == []


@pytest.mark.asyncio
async def test_icebreaker_route_end_rejects_stale_session(monkeypatch):
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {})
    icebreaker_route_state.activate_icebreaker_route("Lan", "active-session")

    result = await icebreaker_router.icebreaker_route_end(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "old-session",
            "reason": "icebreaker_handoff",
        })
    )

    assert result["ok"] is False
    assert result["reason"] == "session_id_mismatch"
    assert result["method"] == "route_end"
    assert icebreaker_route_state._get_active_icebreaker_route_state("Lan") is not None


@pytest.mark.parametrize("locale", ["zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
def test_icebreaker_free_text_system_prompts_enforce_50_char_cap_and_watermark(locale):
    from config.prompts.prompts_icebreaker import (
        ICEBREAKER_FREE_TEXT_WATERMARK,
        _SYSTEM_PROMPTS,
        build_icebreaker_free_text_prompts,
    )

    prompt = _SYSTEM_PROMPTS[locale]
    assert "50" in prompt
    sys_prompt, _ = build_icebreaker_free_text_prompts(
        {"i18n_language": locale, "assistant_line": "hi", "user_text": "hello", "day": 1, "node_id": "n1"},
        [{"choice": "A", "label": "Opt A"}, {"choice": "B", "label": "Opt B"}],
        recent_turns=[],
        derail_streak=0,
    )
    assert "50" in sys_prompt
    assert ICEBREAKER_FREE_TEXT_WATERMARK in sys_prompt
    assert sys_prompt == f"{prompt}\n{ICEBREAKER_FREE_TEXT_WATERMARK}"


@pytest.mark.asyncio
async def test_icebreaker_router_endpoints_refresh_last_activity_and_lazily_expire_idle_route(
    monkeypatch,
):
    """Active onboarding turns refresh ICEBREAKER last_activity; idle expiry releases TakeoverToken and unlocks the slot."""
    from utils import external_route_registry, takeover_lease
    from utils.takeover_lease import (
        ICEBREAKER_IDLE_TTL_SECONDS,
        LeasePhase,
        TakeoverKind,
        bind_session_manager_takeover_lease,
        get_takeover_lease_registry,
    )

    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    patch_module_clock(
        monkeypatch,
        icebreaker_route_state,
        monotonic=lambda: clock[0],
        time=lambda: 1_700_000_000.0 + clock[0],
    )

    mgr = _FakeAppendContextManager()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)
    monkeypatch.setattr(
        icebreaker_router,
        "_cache_icebreaker_context_memory",
        lambda **kwargs: _async_return((True, "")),
    )
    monkeypatch.setattr(
        icebreaker_router,
        "record_tutorial_choice",
        lambda payload: {"ok": True, "recorded": True},
    )

    registry = get_takeover_lease_registry()

    start_res = await icebreaker_router.icebreaker_route_start(
        _FakeRequest({"lanlan_name": "Lan", "session_id": "ice-turn-ttl"})
    )
    assert start_res["ok"] is True
    lease = registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert lease is not None
    assert lease.ttl_seconds == ICEBREAKER_IDLE_TTL_SECONDS
    assert lease.last_refreshed_at == 100.0

    # Bind a TakeoverToken to verify idle expiry triggers unmute outside the lock.
    released_tokens: list[object] = []
    token = object()
    mgr._takeover_token = token
    mgr.release_takeover = lambda tok: released_tokens.append(tok)
    assert bind_session_manager_takeover_lease(mgr, token, lease) is True

    # 1. /choice refreshes last_activity.
    clock[0] = 1000.0
    choice_res = await icebreaker_router.icebreaker_choice(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "ice-turn-ttl",
            "day": "day1",
            "node_id": "n1",
            "choice": "A",
        })
    )
    assert choice_res["ok"] is True
    assert lease.last_refreshed_at == 1000.0

    # 2. /context (normal and deduped) refreshes last_activity.
    clock[0] = 2000.0
    ctx_res = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "ice-turn-ttl",
            "role": "user",
            "text": "hi",
        })
    )
    assert ctx_res["ok"] is True
    assert lease.last_refreshed_at == 2000.0

    clock[0] = 2100.0
    mgr.result = SimpleNamespace(appended=False, deduped=True, reason=None)
    ctx_dedup = await icebreaker_router.icebreaker_context(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "ice-turn-ttl",
            "role": "user",
            "text": "hi",
            "request_id": "dup-1",
        })
    )
    assert ctx_dedup["ok"] is True and ctx_dedup["deduped"] is True
    assert lease.last_refreshed_at == 2100.0

    # 3. /free-text/interpret refreshes last_activity.
    monkeypatch.setattr(icebreaker_router, "get_config_manager", _FakeConfigManager)
    monkeypatch.setattr(
        icebreaker_router,
        "create_chat_llm_async",
        lambda *args, **kwargs: _async_return(_FakeLlm('{"action":"choose","choice":"A","reply":""}')),
        raising=False,
    )
    clock[0] = 2500.0
    ft_res = await icebreaker_router.icebreaker_free_text_interpret(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "ice-turn-ttl",
            "day": "1",
            "node_id": "1",
            "i18n_language": "zh-CN",
            "assistant_line": "Hi",
            "options": [{"choice": "A", "label": "Opt A"}, {"choice": "B", "label": "Opt B"}],
            "user_text": "Opt A",
        }, path="/api/icebreaker/free-text/interpret")
    )
    assert ft_res["ok"] is True
    assert lease.last_refreshed_at == 2500.0

    # 4. /speak refreshes last_activity.
    clock[0] = 3000.0
    speak_res = await icebreaker_router.icebreaker_speak(
        _FakeRequest({
            "lanlan_name": "Lan",
            "session_id": "ice-turn-ttl",
            "line": "hello",
        })
    )
    assert speak_res["ok"] is True
    assert lease.last_refreshed_at == 3000.0

    # 5. Read-only GET /route/state reports active WITHOUT refreshing last_activity.
    clock[0] = 3500.0
    state_res = await icebreaker_router.icebreaker_route_state("Lan")
    assert state_res["ok"] is True
    assert state_res["state"]["icebreaker_active"] is True
    assert lease.last_refreshed_at == 3000.0
    assert released_tokens == []

    # 6. Advancing past 3000 + ICEBREAKER_IDLE_TTL_SECONDS lazily expires the route,
    # fires TakeoverToken release, and unlocks the slot for new routes.
    clock[0] = 3000.0 + ICEBREAKER_IDLE_TTL_SECONDS
    expired_state_res = await icebreaker_router.icebreaker_route_state("Lan")
    assert expired_state_res == {"ok": True, "state": {"icebreaker_active": False}}
    assert lease.phase is LeasePhase.EXPIRED
    assert released_tokens == [token]
    assert external_route_registry.is_external_route_locked("Lan") is False


@pytest.mark.asyncio
async def test_icebreaker_router_refreshes_before_await_and_fails_closed_when_touch_rejected(
    monkeypatch,
):
    """Turn endpoints extend TTL before downstream awaits and fail closed if touch_icebreaker_route returns False."""
    from utils import takeover_lease
    from utils.takeover_lease import (
        ICEBREAKER_IDLE_TTL_SECONDS,
        TakeoverKind,
        get_takeover_lease_registry,
    )

    clock = [100.0]
    patch_module_clock(monkeypatch, takeover_lease, monotonic=lambda: clock[0])
    patch_module_clock(
        monkeypatch,
        icebreaker_route_state,
        monotonic=lambda: clock[0],
        time=lambda: 1_700_000_000.0 + clock[0],
    )
    monkeypatch.setattr(system_router, "_validate_local_mutation_request", _allow_local_mutation)

    downstream_calls: list[str] = []

    class _SlowMgr(_FakeAppendContextManager):
        async def append_context(self, **kwargs):
            downstream_calls.append("context")
            clock[0] += 5.0
            return await super().append_context(**kwargs)

    class _SlowLlm(_FakeLlm):
        async def ainvoke(self, messages):
            downstream_calls.append("interpret")
            clock[0] += 5.0
            return await super().ainvoke(messages)

    async def _slow_speak(mgr, line, **kwargs):
        downstream_calls.append("speak")
        clock[0] += 5.0
        return {"ok": True, "audio_sent": True}

    def _slow_record_choice(payload):
        downstream_calls.append("choice")
        clock[0] += 5.0
        return {"ok": True, "recorded": True}

    mgr = _SlowMgr()
    monkeypatch.setattr(icebreaker_router, "get_session_manager", lambda: {"Lan": mgr})
    monkeypatch.setattr(
        icebreaker_router,
        "_cache_icebreaker_context_memory",
        lambda **kwargs: _async_return((True, "")),
    )
    monkeypatch.setattr(icebreaker_router, "record_tutorial_choice", _slow_record_choice)
    monkeypatch.setattr(icebreaker_router, "get_config_manager", _FakeConfigManager)
    monkeypatch.setattr(
        icebreaker_router,
        "create_chat_llm_async",
        lambda *args, **kwargs: _async_return(_SlowLlm('{"action":"choose","choice":"A","reply":""}')),
        raising=False,
    )
    monkeypatch.setattr(icebreaker_router, "_speak_icebreaker_line_via_project_tts", _slow_speak)

    registry = get_takeover_lease_registry()
    start_res = await icebreaker_router.icebreaker_route_start(
        _FakeRequest({"lanlan_name": "Lan", "session_id": "ice-pre-await"})
    )
    assert start_res["ok"] is True
    lease = registry.get_exclusive_lease("Lan", kind=TakeoverKind.ICEBREAKER)
    assert lease is not None

    # 1. Each endpoint arrives 1s before expiry and crosses the original deadline inside downstream await;
    # pre-await refresh keeps the route alive throughout.
    endpoints = [
        (
            "context",
            icebreaker_router.icebreaker_context,
            {"lanlan_name": "Lan", "session_id": "ice-pre-await", "role": "user", "text": "hi"},
            "/api/icebreaker/context",
        ),
        (
            "interpret",
            icebreaker_router.icebreaker_free_text_interpret,
            {
                "lanlan_name": "Lan",
                "session_id": "ice-pre-await",
                "day": "1",
                "node_id": "1",
                "i18n_language": "zh-CN",
                "assistant_line": "Hi",
                "options": [{"choice": "A", "label": "Opt A"}],
                "user_text": "Opt A",
            },
            "/api/icebreaker/free-text/interpret",
        ),
        (
            "choice",
            icebreaker_router.icebreaker_choice,
            {
                "lanlan_name": "Lan",
                "session_id": "ice-pre-await",
                "day": "day1",
                "node_id": "n1",
                "choice": "A",
            },
            "/api/icebreaker/choice",
        ),
        (
            "speak",
            icebreaker_router.icebreaker_speak,
            {"lanlan_name": "Lan", "session_id": "ice-pre-await", "line": "hello"},
            "/api/icebreaker/speak",
        ),
    ]
    for name, handler, payload, path in endpoints:
        near_deadline = lease.last_refreshed_at + ICEBREAKER_IDLE_TTL_SECONDS - 1.0
        clock[0] = near_deadline
        res = await handler(_FakeRequest(payload, path=path))
        assert res["ok"] is True, f"{name} failed: {res}"
        assert lease.last_refreshed_at == near_deadline
        assert icebreaker_route_state.is_icebreaker_route_active("Lan") is True
    assert downstream_calls == ["context", "interpret", "choice", "speak"]

    # 2. If touch_icebreaker_route returns False, all 4 endpoints fail closed without calling downstream work.
    downstream_calls.clear()
    monkeypatch.setattr(icebreaker_router, "touch_icebreaker_route", lambda *_args, **_kwargs: False)
    for name, handler, payload, path in endpoints:
        res = await handler(_FakeRequest(payload, path=path))
        assert res["ok"] is False and res["reason"] == "route_not_active", f"{name}: {res}"
    assert downstream_calls == []


async def _async_return(value):
    return value
