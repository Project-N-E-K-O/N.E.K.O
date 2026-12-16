"""Only current proactive rounds may use the final chunk or repaired text."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, generation
from main_logic.proactive_chat.attention import ProactiveDispatch
from main_logic.role_runtime import resources


async def _run_phase(monkeypatch, dispatch, client):
    manager = SimpleNamespace(state=SimpleNamespace(is_proactive_preempted=lambda sid: False))
    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)

    release, guard = AsyncMock(return_value=False), AsyncMock()
    count = Mock(side_effect=len)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    monkeypatch.setattr(generation, "_guard_phase2_output", guard)
    monkeypatch.setattr(generation, "count_tokens", count)
    monkeypatch.setattr(generation, "_make_proactive_llm", AsyncMock(side_effect=lambda *a, **kw: client()))
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: False)
    result = await generation._run_phase2_generation(
        dispatch=dispatch, round_is_current=dispatch.current if dispatch else None, mgr=manager, proactive_sid="s",
        model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
        lanlan_name="Yui", proactive_lang="en", master_name="Local", system_prompt="test", dynamic_context="",
        screenshot_b64=None, focus_thinking=False, expects_source_tag=True, active_channels=[],
        selected_music_link=None, selected_meme_link=None, music_content=None, meme_content=None,
        is_playing_music=False, music_cooldown=False,
    )
    assert pool.diagnostics()["active"] == 0
    return result, guard, count, release, manager


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["eof", "cleanup", "current", "legacy"])
async def test_last_chunk_is_rechecked_before_flushing(monkeypatch, when):
    current = True
    dispatch = None if when == "legacy" else ProactiveDispatch("A", lambda: current)

    async def stream(messages, **kwargs):
        nonlocal current
        yield SimpleNamespace(content="[CHAT]Hi!")
        if when == "eof":
            current = False  # No later chunk can observe this interruption.

    @asynccontextmanager
    async def client():
        nonlocal current
        yield SimpleNamespace(astream=stream)
        if when == "cleanup":
            current = False

    result, guard, count, release, manager = await _run_phase(monkeypatch, dispatch, client)
    if when in {"eof", "cleanup"}:
        guard.assert_not_awaited()
        count.assert_not_called()  # The short body was still in the final PASS probe.
        release.assert_awaited_once_with(manager, "s")
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    else:
        guard.assert_awaited_once()
        assert guard.await_args.kwargs["response_text"] == "Hi!"
        release.assert_not_awaited()


@pytest.mark.unit
@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["repair", "cleanup", "current", "legacy"])
async def test_format_repair_rechecks_round_before_accepting_text(monkeypatch, when):
    current = True
    dispatch = None if when == "legacy" else ProactiveDispatch("A", lambda: current)

    async def stream(messages, **kwargs):
        yield SimpleNamespace(content="[CHAT]Unfinished", finish_reason="length")

    async def repair(messages):
        nonlocal current
        if when == "repair":
            current = False
        return SimpleNamespace(content="[CHAT]Repaired.")

    fixed = AsyncMock(side_effect=repair)

    @asynccontextmanager
    async def client():
        nonlocal current
        yield SimpleNamespace(astream=stream, ainvoke=fixed)
        if fixed.await_count and when == "cleanup":
            current = False

    result, guard, _, release, manager = await _run_phase(monkeypatch, dispatch, client)
    fixed.assert_awaited_once()
    if when in {"repair", "cleanup"}:
        guard.assert_not_awaited()
        release.assert_awaited_once_with(manager, "s")
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    else:
        guard.assert_awaited_once()
        assert guard.await_args.kwargs["response_text"] == "Repaired."
        release.assert_not_awaited()
