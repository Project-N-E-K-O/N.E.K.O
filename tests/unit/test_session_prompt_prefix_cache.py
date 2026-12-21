"""Where the main dialogue's session prompt ends its cacheable head.

The session prompt is put together at a session start, a hot swap, and the
hand-over to the offline vision client. The parts that may differ at every
rebuild (tasks under way, the user's topic bans, recently discussed topics)
come after the long-term memory and before the inner-thoughts section, and
whoever puts the prompt together says where the head ends
(``StaticPrefixText.static_prefix_len``) instead of the text client guessing
it from the first inner-thoughts header.
"""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

import memory.anti_repeat as anti_repeat_module
import memory.anti_repeat_effects as anti_repeat_effects_module
import memory.habitual_phrases as habitual_phrases_module
import memory.user_directives as user_directives_module
import utils.slop_filter as slop_filter_module
from config.prompts.prompts_directives import (
    render_habitual_phrases_block,
    render_recent_topics_block,
)
from config.prompts.prompts_memory import (
    INNER_THOUGHTS_DYNAMIC,
    INNER_THOUGHTS_HEADER,
    PERSONA_HEADER,
    find_static_prefix_end,
)
from config.prompts.prompts_sys import AGENT_TASKS_HEADER, SESSION_INIT_PROMPT_AGENT
from main_logic.core import LLMSessionManager
from main_logic.core._shared import OpeningPromptParts
from main_logic.core.notify import NotifyMixin
from utils.http import internal_client
from utils.llm_client import CACHE_STATIC_PREFIX_LEN_KEY, StaticPrefixText

NAME = "Lan"
CARD = "<character card>"
BANS = "\n\n[BANS]\n- spiders"


def _memory_text(*, time: str = "2026-12-06 10:00", history: str = "user | hi\n", lang: str = "en") -> str:
    """A ``/new_dialog`` text: long-term memory, then the inner-thoughts section."""
    return (
        PERSONA_HEADER[lang].format(name=NAME)
        + "- likes tea\n"
        + INNER_THOUGHTS_HEADER[lang].format(name=NAME)
        + INNER_THOUGHTS_DYNAMIC[lang].format(name=NAME, time=time)
        + history
    )


def _memory_head(memory_text: str) -> str:
    split = find_static_prefix_end(memory_text)
    assert split, "fixture must carry an inner-thoughts header after the memory"
    return memory_text[:split]


# ---------------------------------------------------------------------------
# Composition
# ---------------------------------------------------------------------------


def test_volatile_parts_go_after_memory_and_before_inner_thoughts() -> None:
    parts = OpeningPromptParts(head="HEAD|", volatile="|VOLATILE|")
    memory = _memory_text()
    prompt = NotifyMixin._compose_session_prompt(parts, memory, "|TAIL")

    assert isinstance(prompt, StaticPrefixText)
    head = "HEAD|" + _memory_head(memory)
    assert prompt == head + "|VOLATILE|" + memory[len(_memory_head(memory)):] + "|TAIL"
    assert prompt.static_prefix_len == len(head)
    assert prompt[prompt.static_prefix_len:].startswith("|VOLATILE|")
    header = INNER_THOUGHTS_HEADER["en"].format(name=NAME).strip()
    assert prompt.index("- likes tea") < prompt.index("|VOLATILE|") < prompt.index(header)


def test_head_bytes_do_not_change_with_tasks_bans_topics_or_time() -> None:
    first = NotifyMixin._compose_session_prompt(
        OpeningPromptParts(head="HEAD|", volatile="tasks: A"),
        _memory_text(time="10:00", history="user | hi\n"),
    )
    second = NotifyMixin._compose_session_prompt(
        OpeningPromptParts(head="HEAD|", volatile="tasks: B; bans: spiders; topics: tea"),
        _memory_text(time="10:07", history="user | hi\nLan | hello\n"),
    )
    assert first.static_prefix_len == second.static_prefix_len
    assert first[: first.static_prefix_len] == second[: second.static_prefix_len]
    assert first != second


@pytest.mark.parametrize("memory", ["", "no header here", INNER_THOUGHTS_HEADER["zh"].format(name=NAME) + "x"])
def test_without_memory_before_a_header_the_head_is_the_opening_alone(memory: str) -> None:
    parts = OpeningPromptParts(head="HEAD|", volatile="|VOLATILE|")
    prompt = NotifyMixin._compose_session_prompt(parts, memory, "|TAIL")
    assert prompt == "HEAD|" + "|VOLATILE|" + memory + "|TAIL"
    assert prompt.static_prefix_len == len("HEAD|")


def test_static_prefix_text_drops_an_offset_outside_the_text() -> None:
    assert StaticPrefixText("abc", 2).static_prefix_len == 2
    for bad in (0, 3, 7, -1, None, True):
        assert StaticPrefixText("abc", bad).static_prefix_len is None
    # A new string made from it is a plain str again.
    assert type(StaticPrefixText("abc", 2) + "d") is str


# ---------------------------------------------------------------------------
# What goes into the head and what into the volatile part
# ---------------------------------------------------------------------------


class _Owner(NotifyMixin):
    def __init__(self) -> None:
        self.user_language = "en"
        self.lanlan_name = NAME
        self.character_prompt = CARD

    def _is_agent_enabled(self) -> bool:
        return True


@pytest.mark.asyncio
async def test_parts_put_habitual_phrases_in_the_head_and_tasks_bans_topics_in_the_volatile_part(monkeypatch) -> None:
    class _Directives:
        def render_prompt_block(self, name, lang):
            return BANS

    class _Topics:
        async def apreload(self, name):
            return None

        def top_recent_topics(self, name):
            return ["tea"]

    class _Phrases:
        async def aprompt_phrases(self, name, lang):
            return ["as always"]

    class _Brief:
        async def get(self, url, params=None, timeout=None):
            return SimpleNamespace(status_code=200, json=lambda: {"success": True, "lines": ["- open the map"]})

    monkeypatch.setattr(user_directives_module, "get_user_directives_manager", _Directives)
    monkeypatch.setattr(anti_repeat_module, "get_anti_repeat_corpus", _Topics)
    monkeypatch.setattr(habitual_phrases_module, "get_habitual_phrase_store", _Phrases)
    monkeypatch.setattr(slop_filter_module, "is_slop_filter_enabled", lambda: True)
    monkeypatch.setattr(internal_client, "get_internal_http_client", _Brief)
    monkeypatch.setattr(anti_repeat_effects_module, "record_anti_repeat_soft_hint", MagicMock())
    monkeypatch.setattr(anti_repeat_effects_module, "record_anti_repeat_phrase_hint", MagicMock())

    owner = _Owner()
    parts = await owner._build_initial_prompt_parts()

    phrases = render_habitual_phrases_block(["as always"], "en")
    assert parts.head == SESSION_INIT_PROMPT_AGENT["en"].format(name=NAME) + CARD + phrases
    assert parts.volatile.startswith(AGENT_TASKS_HEADER["en"])
    assert "- open the map" in parts.volatile
    assert parts.volatile.index("- open the map") < parts.volatile.index(BANS)
    assert parts.volatile.endswith(BANS + render_recent_topics_block(["tea"], "en"))
    # The prompt without memory text is the two parts in order.
    assert await owner._build_initial_prompt() == parts.head + parts.volatile


# ---------------------------------------------------------------------------
# The offline text client takes the offset it is given
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_offline_client_uses_the_given_offset_and_keeps_it_through_prime_context() -> None:
    from main_logic.omni_offline_client import OmniOfflineClient

    client = OmniOfflineClient(
        base_url="https://dashscope.aliyuncs.com/compatible-mode/v1",
        api_key="k",
        model="qwen3.8-flash",
        api_protocol="qwen",
    )
    try:
        memory = _memory_text()
        prompt = NotifyMixin._compose_session_prompt(OpeningPromptParts("HEAD|", "|VOLATILE|"), memory)
        await client.connect(prompt)
        system = client._conversation_history[0]
        # Not where the first inner-thoughts header is: the volatile part comes before it.
        assert system.metadata[CACHE_STATIC_PREFIX_LEN_KEY] == prompt.static_prefix_len
        assert find_static_prefix_end(prompt) > prompt.static_prefix_len
        assert type(system.content) is str and system.content == prompt

        await client.prime_context("\nuser | later\n")
        assert client._conversation_history[0].metadata[CACHE_STATIC_PREFIX_LEN_KEY] == prompt.static_prefix_len

        sent = client.llm._params(client._conversation_history)["messages"]
        assert sent[0]["content"][0]["text"] == "HEAD|" + _memory_head(memory)
        assert sent[0]["content"][0]["cache_control"] == {"type": "ephemeral"}
        assert sent[1]["content"].startswith("|VOLATILE|")

        await client.update_session({"instructions": prompt})
        assert client._conversation_history[0].metadata[CACHE_STATIC_PREFIX_LEN_KEY] == prompt.static_prefix_len

        # A plain string still falls back to the header search.
        await client.update_session({"instructions": str(prompt)})
        assert client._conversation_history[0].metadata[CACHE_STATIC_PREFIX_LEN_KEY] == find_static_prefix_end(prompt)
    finally:
        await client.close()


# ---------------------------------------------------------------------------
# The three places a session prompt is put together
# ---------------------------------------------------------------------------

_PARTS = OpeningPromptParts(head="HEAD|", volatile="|VOLATILE|")


def _assert_composed(prompt: object, memory: str) -> None:
    assert isinstance(prompt, StaticPrefixText)
    assert prompt[: prompt.static_prefix_len] == "HEAD|" + _memory_head(memory)
    assert prompt[prompt.static_prefix_len:].startswith("|VOLATILE|" + memory[len(_memory_head(memory)):])


@pytest.mark.asyncio
@pytest.mark.parametrize("input_mode", ["audio", "text"])
async def test_session_start_composes_the_prompt(monkeypatch, input_mode) -> None:
    from tests.unit.test_session_llm_start_paths import _StubClient, _async_return, _make_manager, _new_dialog_task

    mgr = _make_manager(monkeypatch, input_mode=input_mode)
    mgr._build_initial_prompt_parts = _async_return(_PARTS)
    memory = _memory_text()
    await LLMSessionManager._start_session_start_llm(
        mgr,
        input_mode,
        await mgr._config_manager.aget_core_config(),
        await mgr._config_manager.aget_model_api_config("realtime"),
        asyncio.create_task(_new_dialog_task(memory)),
        0.0,
    )
    prompt = _StubClient.instances[0].connected_with[0]
    _assert_composed(prompt, memory)


@pytest.mark.asyncio
async def test_hot_swap_composes_the_prompt(monkeypatch) -> None:
    from tests.unit.test_chat_context_reinjection import _drain_task, _manager

    mgr, pending = _manager(monkeypatch)
    mgr._build_initial_prompt_parts = AsyncMock(return_value=_PARTS)
    memory = _memory_text()

    async def get(*_args, **_kwargs):
        return SimpleNamespace(is_success=True, text=memory)

    monkeypatch.setattr(
        "utils.internal_http_client.get_internal_http_client",
        lambda: SimpleNamespace(get=get),
    )
    try:
        await asyncio.wait_for(mgr._background_prepare_pending_session(), 3)
        assert mgr.pending_session is pending
        system = pending._conversation_history[0]
        assert system.metadata[CACHE_STATIC_PREFIX_LEN_KEY] == len("HEAD|" + _memory_head(memory))
        assert system.content.startswith("HEAD|" + _memory_head(memory) + "|VOLATILE|")
    finally:
        await _drain_task(mgr.message_handler_task)


@pytest.mark.asyncio
async def test_offline_vision_handoff_composes_the_prompt() -> None:
    manager = LLMSessionManager.__new__(LLMSessionManager)
    manager.lanlan_name = "Test"
    manager.memory_server_port = 48912
    manager._config_manager = SimpleNamespace(
        aensure_region_resolved=AsyncMock(),
        aget_core_config=AsyncMock(return_value={"CORE_URL": "wss://www.lanlan.app/core", "DISABLE_TTS": False}),
        aget_model_api_config=AsyncMock(side_effect=[{"model": "text"}, {"model": "vision"}]),
    )
    manager._drop_free_voice_on_route_flip = MagicMock()
    manager._register_builtin_tools = MagicMock()
    manager.tool_registry = SimpleNamespace(all=MagicMock(return_value=[]))
    candidate = SimpleNamespace(connect=AsyncMock(), close=AsyncMock())
    manager._create_offline_vlm_client = MagicMock(return_value=candidate)
    manager._snapshot_next_session_context_messages = MagicMock(return_value=[])
    manager._build_initial_prompt_parts = AsyncMock(return_value=_PARTS)
    memory = _memory_text()
    manager._start_session_fetch_new_dialog = AsyncMock(return_value=memory)
    manager._convert_cache_to_str = MagicMock(return_value="|CACHE")
    manager._bind_session_lifecycle_callbacks = MagicMock()

    await manager._create_offline_vlm_handoff_candidate(cached_turns=[], previous_core_url="wss://www.lanlan.app/core")

    prompt = candidate.connect.await_args.args[0]
    _assert_composed(prompt, memory)
    assert prompt.endswith(memory[len(_memory_head(memory)):] + "|CACHE")
