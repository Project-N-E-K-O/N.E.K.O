from __future__ import annotations

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from utils import recent_file
from utils.llm_client import AIMessage, HumanMessage


def _history(length: int) -> list:
    return [
        HumanMessage(content=f"u{index}")
        if index % 2 == 0
        else AIMessage(content=f"a{index}")
        for index in range(length)
    ]


def test_review_response_detects_explicit_output_limit():
    from config import MEMORY_THINKING_OUTPUT_MAX_TOKENS
    from memory.thinking_llm import response_hit_output_limit

    response = SimpleNamespace(
        content="partial json",
        response_metadata={"finish_reason": "length", "token_usage": {}},
    )

    assert response_hit_output_limit(response, MEMORY_THINKING_OUTPUT_MAX_TOKENS) is True


def test_review_response_does_not_treat_short_empty_response_as_output_limit():
    from config import MEMORY_THINKING_OUTPUT_MAX_TOKENS
    from memory.thinking_llm import response_hit_output_limit

    response = SimpleNamespace(
        content="",
        response_metadata={
            "finish_reason": "stop",
            "token_usage": {"completion_tokens": 12},
        },
    )

    assert response_hit_output_limit(response, MEMORY_THINKING_OUTPUT_MAX_TOKENS) is False


def test_review_response_detects_empty_response_at_review_output_cap():
    from config import MEMORY_THINKING_OUTPUT_MAX_TOKENS
    from memory.thinking_llm import response_hit_output_limit

    response = SimpleNamespace(
        content="",
        response_metadata={
            "token_usage": {"output_tokens": MEMORY_THINKING_OUTPUT_MAX_TOKENS},
        },
    )

    assert response_hit_output_limit(response, MEMORY_THINKING_OUTPUT_MAX_TOKENS) is True



def test_review_response_detects_empty_response_at_fallback_cap():
    """After the lower-cap retry, exhaustion is judged against that cap."""
    from config import LLM_OUTPUT_GUARD_MAX_TOKENS, MEMORY_THINKING_OUTPUT_MAX_TOKENS
    from memory.thinking_llm import response_hit_output_limit

    response = SimpleNamespace(
        content="",
        response_metadata={
            "token_usage": {"completion_tokens": LLM_OUTPUT_GUARD_MAX_TOKENS},
        },
    )

    assert response_hit_output_limit(response, MEMORY_THINKING_OUTPUT_MAX_TOKENS) is False
    assert response_hit_output_limit(
        response, LLM_OUTPUT_GUARD_MAX_TOKENS,
    ) is True

def _review_llm_extra_body(model: str, base_url: str, dialect: str = ""):
    from memory.recent import CompressedRecentHistoryManager

    manager = object.__new__(CompressedRecentHistoryManager)
    manager._config_manager = MagicMock()
    manager._config_manager.get_model_api_config.return_value = {
        "model": model,
        "base_url": base_url,
        "api_key": "test",
        "provider_type": "openai",
        **({"api_protocol": dialect} if dialect else {}),
    }
    sentinel = object()

    with patch("memory.recent.create_chat_llm", return_value=sentinel) as factory:
        assert manager._get_review_llm() is sentinel
    return factory.call_args.kwargs["extra_body"]


def test_review_llm_leaves_thinking_on_model_default():
    # None overrides the factory's thinking-off dialect: native thinking stays on.
    assert _review_llm_extra_body("qwen3.7-plus-2026-05-26", "https://llm.example.com/v1") is None


def test_review_llm_bounds_dashscope_thinking_with_budget():
    from config.providers import EXTRA_BODY_DASHSCOPE_MEMORY_THINKING

    assert _review_llm_extra_body(
        "qwen3.7-plus-2026-05-26", "https://dashscope.aliyuncs.com/compatible-mode/v1", "qwen",
    ) == EXTRA_BODY_DASHSCOPE_MEMORY_THINKING
    # By the slot's provider, not its address: a custom slot (no dialect) on the same
    # address keeps native thinking; the custom dashscope protocol gets the budget.
    assert _review_llm_extra_body(
        "qwen3.7-plus-2026-05-26", "https://dashscope.aliyuncs.com/compatible-mode/v1",
    ) is None
    assert _review_llm_extra_body(
        "qwen3.7-plus-2026-05-26", "https://relay.example.test/v1", "dashscope",
    ) == EXTRA_BODY_DASHSCOPE_MEMORY_THINKING


def test_review_llm_bounds_deepseek_thinking():
    """DeepSeek's native thinking overruns the review cap; review asks for low effort."""
    from config.providers import EXTRA_BODY_DEEPSEEK_MEMORY_THINKING
    from memory.recent import CompressedRecentHistoryManager

    manager = object.__new__(CompressedRecentHistoryManager)
    manager._config_manager = MagicMock()
    manager._config_manager.get_model_api_config.return_value = {
        "model": "deepseek-flash",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "test",
        "provider_type": "openai",
        "api_protocol": "deepseek",
    }

    with patch("memory.recent.create_chat_llm", return_value=object()) as factory:
        manager._get_review_llm()

    assert factory.call_args.kwargs["extra_body"] == EXTRA_BODY_DEEPSEEK_MEMORY_THINKING


@pytest.mark.asyncio
async def test_review_context_token_count_uses_async_counter():
    from memory.recent import review_context_token_count

    with patch("memory.recent.acount_tokens", AsyncMock(return_value=123)) as counter:
        result = await review_context_token_count(_history(8))

    assert result == 123
    counter.assert_awaited_once()


@pytest.mark.unit
@pytest.mark.asyncio
async def test_three_output_exhaustions_block_across_growing_contexts():
    from app import memory_server
    from config import MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS

    name = "output-limit-growing-context"
    memory_server.gates._maint_state.pop(name, None)
    fake_manager = MagicMock()
    fake_manager.review_history = AsyncMock(return_value=("output_exhausted", None))

    with (
        patch.object(memory_server.runtime, "recent_history_manager", fake_manager),
        patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()),
        patch(
            "memory.recent.review_context_token_count",
            side_effect=lambda rows: len(rows) * 100,
        ),
    ):
        for length in (10, 12, 14):
            await memory_server._run_review_in_background(
                name,
                _history(length),
                asyncio.Event(),
            )

    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_attempts"] == (
        MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS
    )
    assert state["review_output_exhaustion_min_context_tokens"] == 1000
    assert state["review_output_exhaustion_blocked"] is True
    assert state.get("review_fail_attempts", 0) == 0
    memory_server.gates._maint_state.pop(name, None)


async def _drive_review_gate(
    memory_server, name: str, history: list, token_count=None
) -> None:
    fake_manager = MagicMock()
    fake_manager.aget_recent_history = AsyncMock(
        return_value=(
            history,
            recent_file.capture_recent_generation("review-test-recent.json"),
        ),
    )
    fake_manager.review_history = AsyncMock(return_value=("white", None))

    with (
        patch.object(memory_server.runtime, "recent_history_manager", fake_manager),
        patch.object(
            memory_server.gates,
            "_ais_review_enabled",
            AsyncMock(return_value=True),
        ),
        patch.object(
            memory_server.review,
            "_count_new_user_msgs_since_last_review",
            return_value=999,
        ),
        patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()),
        patch(
            "memory.recent.review_context_token_count",
            side_effect=token_count or (lambda rows: len(rows) * 100),
        ),
    ):
        await memory_server.maybe_spawn_review(name)
        task = memory_server.correction_tasks.get(name)
        if task is not None:
            await task
    return fake_manager


@pytest.mark.unit
@pytest.mark.asyncio
async def test_output_exhaustion_gate_waits_for_context_to_shrink():
    from app import memory_server
    from config import MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS

    name = "output-limit-gate"
    memory_server.correction_tasks.pop(name, None)
    generation = recent_file.capture_recent_generation("review-test-recent.json")
    memory_server.gates._maint_state[name] = {
        "review_output_exhaustion_attempts": (
            MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS
        ),
        "review_output_exhaustion_min_context_tokens": 1000,
        "review_output_exhaustion_blocked": True,
        "review_output_exhaustion_generation": list(generation),
    }

    await _drive_review_gate(memory_server, name, _history(14))
    assert name not in memory_server.correction_tasks

    fake_manager = await _drive_review_gate(memory_server, name, _history(8))
    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_attempts"] == 0
    assert state["review_output_exhaustion_min_context_tokens"] is None
    assert state["review_output_exhaustion_blocked"] is False
    fake_manager.review_history.assert_awaited_once()

    memory_server.gates._maint_state.pop(name, None)
    memory_server.correction_tasks.pop(name, None)
    memory_server.correction_cancel_flags.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_success_clears_output_exhaustion_state():
    from app import memory_server

    name = "output-limit-success"
    memory_server.gates._maint_state[name] = {
        "review_output_exhaustion_attempts": 2,
        "review_output_exhaustion_min_context_tokens": 1000,
        "review_output_exhaustion_blocked": False,
    }
    fake_manager = MagicMock()
    fake_manager.review_history = AsyncMock(return_value=("patched", []))

    with (
        patch.object(memory_server.runtime, "recent_history_manager", fake_manager),
        patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()),
    ):
        await memory_server._run_review_in_background(
            name,
            _history(10),
            asyncio.Event(),
        )

    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_attempts"] == 0
    assert state["review_output_exhaustion_min_context_tokens"] is None
    assert state["review_output_exhaustion_blocked"] is False
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_white_review_clears_output_exhaustion_state():
    """Mirror of the patched-branch case: a white review must reset the breaker too.

    A white review means the cutoff anchor no longer matches, i.e. the input has
    actually changed, so the previous "context is too long to summarise" verdict
    no longer describes the current input. Leaving the breaker armed would keep
    blocking reviews on an input that was never the one that exhausted the
    output budget.
    """
    from app import memory_server

    name = "output-limit-white"
    memory_server.gates._maint_state[name] = {
        "review_output_exhaustion_attempts": 2,
        "review_output_exhaustion_min_context_tokens": 1000,
        "review_output_exhaustion_blocked": True,
        "review_fail_attempts": 3,
        "review_fail_fp": "old-fp",
        "last_reviewed_cutoff_tail": "old-anchor",
    }
    fake_manager = MagicMock()
    fake_manager.review_history = AsyncMock(return_value=("white", None))

    with (
        patch.object(memory_server.runtime, "recent_history_manager", fake_manager),
        patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()),
    ):
        await memory_server._run_review_in_background(
            name,
            _history(10),
            asyncio.Event(),
        )

    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_attempts"] == 0
    assert state["review_output_exhaustion_min_context_tokens"] is None
    assert state["review_output_exhaustion_blocked"] is False
    # Also lock down existing empty-review semantics: clear anchors and failure backoff, intentionally leaving last_review_ts unchanged
    # (gate 4 admits the next round using the old ts, while fingerprint=None triggers gate 5's unlimited passage).
    assert state["last_reviewed_cutoff_tail"] is None
    assert state["review_fail_attempts"] == 0
    assert state["review_fail_fp"] is None
    assert "last_review_ts" not in state
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_generic_failure_breaks_output_exhaustion_streak():
    from app import memory_server

    name = "output-limit-then-generic-failure"
    memory_server.gates._maint_state[name] = {
        "review_output_exhaustion_attempts": 2,
        "review_output_exhaustion_min_context_tokens": 1000,
        "review_output_exhaustion_blocked": False,
    }
    fake_manager = MagicMock()
    fake_manager.review_history = AsyncMock(return_value=("failed", None))

    with (
        patch.object(memory_server.runtime, "recent_history_manager", fake_manager),
        patch.object(memory_server.gates, "_persist_maint_state_locked", MagicMock()),
    ):
        await memory_server._run_review_in_background(
            name,
            _history(10),
            asyncio.Event(),
        )

    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_attempts"] == 0
    assert state["review_output_exhaustion_min_context_tokens"] is None
    assert state["review_output_exhaustion_blocked"] is False
    assert state["review_fail_attempts"] == 1
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_recovery_that_loses_the_race_does_not_spawn_a_review():
    """A breaker armed while the async token count ran must still block the spawn."""
    # Gate 6a can check recovery only outside the lock (review_context_token_count is async and cannot enter the synchronous
    # mutator); rechecking under the lock rejects reset. Rejecting reset alone is insufficient: the caller must abandon this round,
    # or a stale decision bypasses the newly armed circuit breaker and burns another round on context
    # already proven incompressible. This checks the call site, not the mutator return value.
    from app import memory_server
    from config import MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS

    name = "output-limit-lost-race"
    memory_server.correction_tasks.pop(name, None)
    generation = recent_file.capture_recent_generation("review-test-recent.json")
    memory_server.gates._maint_state[name] = {
        "review_output_exhaustion_attempts": (
            MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS
        ),
        "review_output_exhaustion_min_context_tokens": 1000,
        "review_output_exhaustion_blocked": True,
        "review_output_exhaustion_generation": list(generation),
    }

    def count_while_a_concurrent_writer_arms_a_newer_breaker(rows):
        # Simulate another background review failing during this async count and writing a newer circuit-breaker state.
        memory_server.gates._maint_state[name][
            "review_output_exhaustion_min_context_tokens"
        ] = 400
        return len(rows) * 100

    # 8 lines -> 800 tokens, which appears recoverable compared with the 1000 observed outside the lock.
    await _drive_review_gate(
        memory_server,
        name,
        _history(8),
        token_count=count_while_a_concurrent_writer_arms_a_newer_breaker,
    )

    assert name not in memory_server.correction_tasks, "恢复判定过期时不许 spawn"
    state = memory_server.gates._maint_state[name]
    assert state["review_output_exhaustion_min_context_tokens"] == 400, (
        "并发写者刚 armed 的断路器必须留着"
    )
    assert state["review_output_exhaustion_attempts"] == (
        MEMORY_REVIEW_OUTPUT_EXHAUSTION_MAX_ATTEMPTS
    )
    assert state["review_output_exhaustion_blocked"] is True
    memory_server.gates._maint_state.pop(name, None)


@pytest.mark.unit
@pytest.mark.asyncio
async def test_stale_output_exhaustion_cannot_arm_reused_identity(tmp_path):
    """An old review result must not mutate the reused identity's breaker."""
    from app import memory_server
    from utils import recent_file

    name = "测试角色-stale-output"
    path = tmp_path / "recent.json"
    path.write_text("[]", encoding="utf-8")
    old_generation = recent_file.capture_recent_generation(path)
    recent_file.activate_recent_paths([path])
    memory_server.gates._maint_state.pop(name, None)

    with patch(
        "memory.recent.review_context_token_count",
        AsyncMock(return_value=100),
    ):
        result = await memory_server.review._record_review_output_exhaustion(
            name, _history(10), old_generation,
    )

    assert result is None
    assert memory_server.gates._maint_state.get(name) == {}
    memory_server.gates._maint_state.pop(name, None)
