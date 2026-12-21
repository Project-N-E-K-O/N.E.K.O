"""A stale Phase 2 build releases the turn and any object handed to the caller."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, generation
from main_logic.proactive_chat.attention import Opportunity, ProactiveDispatch
from main_logic.role_runtime import composition, resources, runtime
from tests.unit.test_proactive_attention import _manager


@pytest.mark.asyncio
@pytest.mark.parametrize("rewrite", [False, True])
@pytest.mark.parametrize("at_handoff", [False, True])
async def test_stale_opportunity_during_phase_two_build_preserves_preemption(monkeypatch, rewrite, at_handoff):
    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)
    mgr = SimpleNamespace(state=SimpleNamespace(is_proactive_preempted=lambda *_: False))
    live = True
    closed = AsyncMock()

    class Built:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            await self.aclose()

        async def aclose(self):
            await closed()

    def current():
        return live and not mgr.state.is_proactive_preempted("s")

    async def build(*args, round_is_current, **kwargs):
        nonlocal live
        assert round_is_current()
        built = Built() if at_handoff else None
        live = False
        if built is not None:
            # The caller owns this object before reserving a generation slot.
            return built
        # A boolean rejection would let the builder report an ordinary failure.
        if round_is_current():
            pytest.fail("stale opportunity reached generation")
        raise RuntimeError("stale local build")

    result, release = await _run_draft(monkeypatch, mgr, current, build, rewrite)
    assert not live and not mgr.state.is_proactive_preempted("s")
    assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    # Only the opening expired. Do not synthesize user input to end this round.
    release.assert_not_awaited()
    assert pool.diagnostics()["active"] == 0
    if at_handoff:
        closed.assert_awaited_once_with()
    else:
        closed.assert_not_awaited()


async def _run_draft(monkeypatch, mgr, current, build, rewrite):
    if rewrite:
        # Supply a local draft and force a rewrite without reading any history.
        draft = generation.Phase2Generation(None, "[CHAT] A", "A", "CHAT")
        monkeypatch.setattr(generation, "_generate_phase2_stream", AsyncMock(return_value=draft))
        monkeypatch.setattr(generation, "_proactive_directive_hits", lambda *_: [])
        monkeypatch.setattr(generation, "_find_similar_recent_proactive_chat",
                            lambda *a, **kw: generation.ProactiveSimilarityMatch())
        corpus = SimpleNamespace(
            apreload=AsyncMock(),
            score_unanswered_proactive_draft=lambda *a, **kw: None,
            score_draft=Mock(side_effect=[(generation.ANTI_REPEAT_REGEN_THRESHOLD, {"A": 1.0}), (0.0, {})]),
        )
        monkeypatch.setattr("memory.anti_repeat.get_anti_repeat_corpus", lambda: corpus)
        monkeypatch.setattr(generation, "record_anti_repeat_decision", Mock())

    release = AsyncMock(return_value=False)
    monkeypatch.setattr(generation, "_make_proactive_llm", build)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    monkeypatch.setattr(generation, "count_tokens", len)
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: False)
    result = await generation._run_phase2_generation(
        dispatch=ProactiveDispatch("A", current), round_is_current=current, mgr=mgr, proactive_sid="s",
        model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
        screenshot_b64=None, character_name="Yui",
        proactive_lang="en", master_name="Local", system_prompt="test", dynamic_context="",
        focus_thinking=False, expects_source_tag=True, active_channels=[],
        selected_music_link=None, selected_meme_link=None, music_content=None, meme_content=None,
        is_playing_music=False, music_cooldown=False,
    )
    return result, release


@pytest.fixture
async def active_role(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = _manager()
    mgr._reload_generation = 2
    owner = runtime.get_runtime(mgr)
    try:
        yield owner
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", ["return", "cleanup", "never"])
async def test_rewrite_rechecks_work_before_scoring_and_recording(monkeypatch, expire, active_role):
    pool = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", pool)
    owner = active_role
    mgr = owner.manager
    work = owner.attach("work", SimpleNamespace(revision=1))
    opening = Opportunity.capture(mgr)
    assert opening.owner is owner
    closed = AsyncMock()

    async def rewrite(messages):
        assert opening.current()
        if expire == "return":
            work.revision += 1
        return SimpleNamespace(content="[CHAT] Another idea.")

    invoke = AsyncMock(side_effect=rewrite)

    @asynccontextmanager
    async def client():
        try:
            yield SimpleNamespace(ainvoke=invoke)
        finally:
            if expire == "cleanup":
                work.revision += 1
            await closed()

    score = Mock(wraps=generation._score_regenerated_draft)
    monkeypatch.setattr(generation, "_score_regenerated_draft", score)
    build = AsyncMock(return_value=client())
    result, release = await _run_draft(monkeypatch, mgr, opening.current, build, rewrite=True)
    invoke.assert_awaited_once()
    closed.assert_awaited_once()
    release.assert_not_awaited()
    assert pool.diagnostics()["active"] == 0
    if expire == "never":
        assert opening.current()
        assert result.result is None
        assert result.response_text == "Another idea."
        score.assert_called_once()
        generation.record_anti_repeat_decision.assert_called_once()
        assert generation.record_anti_repeat_decision.call_args.args[1].outcome == "regen_guard_passed"
    else:
        assert not opening.current() and not mgr.state.is_proactive_preempted("s")
        assert result.result is not None
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        score.assert_not_called()
        generation.record_anti_repeat_decision.assert_not_called()
