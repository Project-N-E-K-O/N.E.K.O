"""Combined input budgeting, independent of desktop sessions/model discovery."""
from copy import deepcopy
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from config import platform_settings as limits
from config.prompts.character_dialogue import PLATFORM_DIALOGUE_BOUNDARY as BOUNDARY
from services.owner_dialogue.budget import (
    MEMORY_CONTEXT_PREFIX, budget_dialogue_messages, dialogue_context_window,
    request_tokens,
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
    assert request_tokens(messages, overrides) + RESERVED <= window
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
        window = RESERVED + 1
    with pytest.raises(ValueError, match="^dialogue_input_budget_exceeded$"):
        budget_dialogue_messages(messages, overrides, window)


@pytest.mark.parametrize("window", [0, -1, True, "4096", None, 4096.5])
def test_invalid_context_window_is_not_silently_ignored(window):
    with pytest.raises(ValueError, match="invalid_dialogue_context_window"):
        dialogue_context_window({"context_window": window})


def test_context_window_cannot_exceed_local_ceiling():
    assert dialogue_context_window({}) == limits.DIALOGUE_CONTEXT_WINDOW_TOKENS
    assert dialogue_context_window({"context_window": 4096}) == 4096
    assert dialogue_context_window({"context_window": 1000000}) == limits.DIALOGUE_CONTEXT_WINDOW_TOKENS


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
