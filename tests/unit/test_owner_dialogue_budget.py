"""Combined input budgeting, independent of desktop sessions/model discovery."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import platform_settings as limits
from config.prompts.character_dialogue import PLATFORM_DIALOGUE_BOUNDARY as BOUNDARY
from services.owner_dialogue.budget import (
    MEMORY_CONTEXT_PREFIX, budget_dialogue_messages, dialogue_context_window,
    dialogue_input_margin, dialogue_output_tokens, request_tokens,
)
from services.owner_dialogue.generation import _RECALL

pytestmark = pytest.mark.unit
OVERRIDES = {"tools": [_RECALL], "tool_choice": "auto"}
RESERVED = limits.DIALOGUE_MAX_OUTPUT_TOKENS + limits.DIALOGUE_INPUT_MARGIN_TOKENS


def prompt(persona="persona", memory=""):
    result = [{"role": "system", "content": persona + BOUNDARY}]
    if memory:
        result.append({"role": "system", "content": MEMORY_CONTEXT_PREFIX + memory})
    return result + [{"role": "user", "content": "current question"}]


def assert_fits(messages, overrides=OVERRIDES, window=8192):
    assert request_tokens(messages, overrides) + dialogue_output_tokens(window) + dialogue_input_margin(window) <= window
    assert messages[0]["content"].endswith(BOUNDARY)
    assert messages[0]["content"].count(BOUNDARY) == 1


def test_short_request_is_unchanged_and_copied():
    original = prompt(memory="recent memory")
    result = budget_dialogue_messages(original, OVERRIDES, 8192)
    assert result == original
    assert result is not original and result[0] is not original[0]
    assert_fits(result)


@pytest.mark.parametrize("text", ["中文记忆你好世界", "different words, numbers 123! ", "😀✨🐱"])
def test_combined_large_context_cannot_bypass_shared_budget(text):
    original = prompt(text * 3000, text * 3000)
    original[2:2] = [{"role": role, "content": text * 1000}
                     for _ in range(5) for role in ("user", "assistant")]
    snapshot = deepcopy(original)
    assert request_tokens(original, OVERRIDES) + RESERVED > 8192
    result = budget_dialogue_messages(original, OVERRIDES, 8192)
    assert result[-1] == original[-1]
    assert original == snapshot
    assert_fits(result)


def test_oldest_history_evicted_as_complete_turn_without_orphan_assistant():
    original = prompt()
    newest = [{"role": "user", "content": "new question"},
              {"role": "assistant", "content": "new answer"}]
    original[1:1] = [{"role": "user", "content": "old " * 12000},
                     {"role": "assistant", "content": "old answer"}] + newest
    result = budget_dialogue_messages(original, OVERRIDES, 8192)
    assert result == [original[0], *newest, original[-1]]
    assert_fits(result)


def test_saved_memory_preserves_label_and_recent_tail_when_trimmed():
    original = prompt(memory="old memory " * 12000 + "newest saved conversation")
    result = budget_dialogue_messages(original, OVERRIDES, 4096)
    assert result[1]["content"].startswith(MEMORY_CONTEXT_PREFIX)
    assert result[1]["content"].endswith("newest saved conversation")
    assert len(result[1]["content"]) < len(original[1]["content"])
    assert_fits(result, window=4096)


def test_tools_and_replay_metadata_are_included_in_budget():
    messages = prompt()
    assert request_tokens(messages, OVERRIDES) > request_tokens(messages, {})
    messages.extend([
        {"role": "assistant", "content": "", "reasoning_content": "reason " * 1000,
         "tool_calls": [{"id": "call", "type": "function", "function": {
             "name": "recall_memory", "arguments": '{"query":"question"}'},
             "extra_content": {"signature": "must survive"}}]},
        {"role": "tool", "tool_call_id": "call", "content": "memory " * 12000},
    ])
    original = deepcopy(messages)
    result = budget_dialogue_messages(messages, OVERRIDES, 8192)
    assert result[-2] == original[-2]
    assert result[-1]["tool_call_id"] == "call"
    assert 0 < len(result[-1]["content"]) < len(original[-1]["content"])
    assert messages == original
    assert_fits(result)


@pytest.mark.parametrize("kind", ["current", "reasoning", "schema", "boundary"])
def test_mandatory_material_that_cannot_fit_fails_closed(kind):
    messages, overrides = prompt(), deepcopy(OVERRIDES)
    window = 4096
    if kind == "current":
        messages[-1]["content"] = "current input " * 12000
    elif kind == "reasoning":
        messages += [{"role": "assistant", "content": "", "reasoning_content": "reason " * 12000,
                      "tool_calls": [{"id": "call", "type": "function", "function": {
                          "name": "recall_memory", "arguments": '{"query":"q"}'}}]},
                     {"role": "tool", "tool_call_id": "call", "content": "memory"}]
    elif kind == "schema":
        overrides["tools"][0]["function"]["description"] = "schema " * 12000
    else:
        window = 256
    with pytest.raises(ValueError, match="^dialogue_input_budget_exceeded$"):
        budget_dialogue_messages(messages, overrides, window)


@pytest.mark.parametrize("window", [0, -1, True, "4096", None, 4096.5])
def test_invalid_context_window_is_not_silently_ignored(window):
    with pytest.raises(ValueError, match="invalid_dialogue_context_window"):
        dialogue_context_window({"context_window": window})


def test_configured_context_window_overrides_unknown_model_fallback():
    assert dialogue_context_window({}) == limits.DIALOGUE_CONTEXT_WINDOW_TOKENS
    assert dialogue_context_window({"context_window": 4096}) == 4096
    assert dialogue_context_window({"context_window": 32768}) == 32768


async def test_character_model_projection_retains_optional_local_window(monkeypatch):
    from utils.dialogue_model import configured_character_model
    import utils.config_manager as config_manager
    manager = SimpleNamespace(
        aensure_region_resolved=AsyncMock(), aget_core_config=AsyncMock(return_value={}),
        aget_model_api_config=AsyncMock(return_value={"model": "local", "base_url": "http://localhost",
                                                     "context_window": 4096}),
    )
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **kwargs: manager)
    assert (await configured_character_model())["context_window"] == 4096


@pytest.mark.parametrize("persona_chars,memory_chars", [(1500, 6000), (3000, 12000), (6000, 20000)])
def test_long_saved_context_does_not_erase_recent_conversation(persona_chars, memory_chars):
    messages = prompt(("角色人设。" * persona_chars)[:persona_chars],
                      ("过去的记忆。" * memory_chars)[:memory_chars])
    history = [{"role": role, "content": f"第{i}轮：" + "我们刚才在讨论旅行安排。" * 8}
               for i in range(10) for role in ("user", "assistant")]
    messages[-1:-1] = history
    result = budget_dialogue_messages(messages, OVERRIDES, 8192)
    assert result[-7:-1] == history[-6:]
    assert result[-1] == messages[-1]
    assert_fits(result)


@pytest.mark.parametrize("window", [None, 2048, 4096, 32768, 0, -1, True, "4096", 4096.5])
@pytest.mark.parametrize("enabled,provider", [
    (False, "custom"), (False, " custom "),
    (True, "custom"), (True, " custom "),
    (True, "follow_assist"), (True, " follow_assist "),
])
async def test_real_custom_config_window_reaches_dialogue_budget(tmp_path, monkeypatch, window, enabled, provider):
    import json
    from utils import config_manager
    from utils.dialogue_model import configured_character_model
    manager = config_manager.ConfigManager.__new__(config_manager.ConfigManager)
    manager.config_dir = manager.project_config_dir = manager.anchor_root = tmp_path
    manager.app_name, manager._verbose, manager._core_config_cache = "N.E.K.O", False, None
    saved = {
        "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access",
        "enableCustomApi": enabled, "conversationModelProvider": provider,
        "conversationModelId": "local-test", "conversationModelUrl": "http://localhost:1234/v1",
        "conversationModelApiKey": "test-key",
    }
    if window is not None:
        saved["conversationModelContextWindow"] = window
    (tmp_path / "core_config.json").write_text(json.dumps(saved), encoding="utf-8")
    # Only regional networking is stubbed; file loading and model resolution are real.
    manager.aensure_region_resolved = AsyncMock()
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **kwargs: manager)
    resolved = await manager.aget_model_api_config("conversation")
    projected = await configured_character_model()
    if enabled and provider.strip() == "custom" and window is not None:
        assert resolved["context_window"] == projected["context_window"] == window
        if isinstance(window, bool) or not isinstance(window, int) or window <= 0:
            with pytest.raises(ValueError, match="invalid_dialogue_context_window"):
                dialogue_context_window(projected)
        else:
            assert dialogue_context_window(projected) == window
            if window == 2048:
                assert dialogue_output_tokens(dialogue_context_window(projected)) == 512
    else:
        assert "context_window" not in resolved and "context_window" not in projected
        assert dialogue_context_window(projected) == limits.DIALOGUE_CONTEXT_WINDOW_TOKENS

    assert "context_window" not in await manager.aget_model_api_config("memory")


@pytest.mark.parametrize("provider", [None, "follow_conversation"])
@pytest.mark.parametrize("window", [2048, -1, "4096"])
async def test_game_main_follow_does_not_inherit_conversation_window(tmp_path, window, provider):
    import json
    from utils import config_manager

    manager = config_manager.ConfigManager.__new__(config_manager.ConfigManager)
    manager.config_dir = manager.project_config_dir = manager.anchor_root = tmp_path
    manager.app_name, manager._verbose, manager._core_config_cache = "N.E.K.O", False, None
    saved = {
        "coreApi": "free", "assistApi": "free", "coreApiKey": "free-access",
        "enableCustomApi": True, "conversationModelProvider": "custom",
        "conversationModelId": "local-test", "conversationModelUrl": "http://localhost:1234/v1",
        "conversationModelApiKey": "test-key", "conversationModelContextWindow": window,
    }
    if provider is not None:
        saved["gameMainModelProvider"] = provider
    (tmp_path / "core_config.json").write_text(json.dumps(saved), encoding="utf-8")
    manager.aensure_region_resolved = AsyncMock()

    conversation = await manager.aget_model_api_config("conversation")
    game_main = await manager.aget_model_api_config("game_main")
    assert conversation["context_window"] == window
    assert game_main == {key: value for key, value in conversation.items() if key != "context_window"}
    assert (await manager.aget_model_api_config("conversation"))["context_window"] == window


@pytest.mark.parametrize("window,output,margin", [(2048, 512, 128), (4096, 1024, 256),
                                                  (8192, 2048, 256), (32768, 2048, 256)])
def test_output_and_framing_reservations_scale_with_window(window, output, margin):
    assert dialogue_output_tokens(window) == output
    assert dialogue_input_margin(window) == margin


def test_oversized_newest_history_turn_is_never_replaced_by_older_context():
    messages = prompt(memory="memory " * 10000)
    messages[1:1] = [{"role": "user", "content": "old question"},
                     {"role": "assistant", "content": "old answer"},
                     {"role": "user", "content": "huge question " * 10000},
                     {"role": "assistant", "content": "newest answer"}]
    result = budget_dialogue_messages(messages, OVERRIDES, 8192)
    assert [m for m in result if m["role"] in {"user", "assistant"}] == [messages[-1]]
    assert_fits(result)


@pytest.mark.parametrize("current_chars", [1500, 2000, 2500])
def test_recent_history_yields_space_to_persona_and_refills_original_text(current_chars):
    persona = "人" * 1500
    messages = prompt(persona, "忆" * 3000)
    history = [{"role": role, "content": "史" * 380}
               for _ in range(3) for role in ("user", "assistant")]
    messages[-1:-1] = history
    messages[-1]["content"] = "问" * current_chars
    snapshot = deepcopy(messages)
    result = budget_dialogue_messages(messages, OVERRIDES, 8192)
    retained = result[0]["content"][:-len(BOUNDARY)]
    assert len(retained) >= 512
    assert persona.startswith(retained)
    assert result[-1] == messages[-1]
    assert messages == snapshot
    assert_fits(result)


def test_eviction_refills_persona_then_recall_then_saved_memory(monkeypatch):
    from services.owner_dialogue import budget
    # Exact character accounting makes the refill priority independent of tokenizer changes.
    monkeypatch.setattr(budget, "request_tokens", lambda messages, overrides: sum(
        len(m["content"].removesuffix(BOUNDARY).removeprefix(MEMORY_CONTEXT_PREFIX)) for m in messages))
    messages = prompt("p" * 600, "m" * 1000)
    messages[2:2] = [{"role": role, "content": "h" * 700} for role in ("user", "assistant")]
    messages[-1]["content"] = "q" * 2000
    messages += [{"role": "assistant", "content": "", "tool_calls": [{"id": "call", "type": "function",
                 "function": {"name": "recall_memory", "arguments": '{"query":"q"}'}}]},
                 {"role": "tool", "tool_call_id": "call", "content": "r" * 200}]
    snapshot = deepcopy(messages)
    result = budget_dialogue_messages(messages, OVERRIDES, 4096)
    # Input allowance 2816: removing the turn leaves 816 for optional material.
    assert result[0]["content"] == "p" * 600 + BOUNDARY
    assert result[1]["content"] == MEMORY_CONTEXT_PREFIX + "m" * 16
    assert result[-1] == {"role": "tool", "tool_call_id": "call", "content": "r" * 200}
    assert result[-2] == messages[-2]
    assert messages == snapshot


def test_persona_floor_is_soft_when_mandatory_input_needs_the_space(monkeypatch):
    from services.owner_dialogue import budget
    monkeypatch.setattr(budget, "request_tokens", lambda messages, overrides: sum(
        len(m["content"].removesuffix(BOUNDARY)) for m in messages))
    messages = prompt("p" * 600)
    messages[-1]["content"] = "q" * 2700
    result = budget_dialogue_messages(messages, OVERRIDES, 4096)
    assert result[0]["content"] == "p" * 116 + BOUNDARY
    assert result[-1] == messages[-1]
