"""Exercise the real phase-two cleanup and local turn state, without a service."""

import asyncio
from types import MethodType, SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.core.turn import TurnMixin
from main_logic.proactive_chat import contracts, generation
from main_logic.proactive_chat.attention import Opportunity, ProactiveDispatch
from main_logic.proactive_chat.delivery import ProactiveLifecycle
from main_logic.role_runtime import resources, runtime
from main_logic.session_state import ProactivePhase, SessionEvent, TurnOwner

from .test_proactive_attention import _manager, pool  # noqa: F401


pytestmark = [pytest.mark.unit, pytest.mark.asyncio, pytest.mark.usefixtures("pool")]


async def _claimed_turn():
    mgr = _manager()
    mgr.handle_new_message = MethodType(TurnMixin.handle_new_message, mgr)
    mgr.lock = asyncio.Lock()
    mgr._takeover_active = False
    mgr.audio_resampler = Mock()
    mgr._clear_tts_pipeline = AsyncMock()
    mgr._reset_ai_turn_buffer = Mock()
    mgr.send_user_activity = AsyncMock()
    mgr._proactive_screenshot_request_id = "old-round"
    assert await mgr.state.try_start_proactive(round_id="old-round")
    await mgr.state.fire(SessionEvent.PROACTIVE_CLAIM, sid="s")
    await mgr.state.fire(SessionEvent.PROACTIVE_PHASE2)
    return mgr


@pytest.mark.parametrize("case", [
    "messenger", "stream", "format_retry", "bm25", "user",
    "work_messenger", "work_stream", "work_format_retry", "work_bm25",
    "reload_messenger", "reload_stream", "reload_format_retry", "reload_bm25",
])
async def test_phase_two_busy_never_fakes_user_activity(monkeypatch, case):
    mgr = await _claimed_turn()
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, "Yui", screenshot_request_id="old-round")
    switch_to_work = case.startswith("work_")
    reloading = case.startswith("reload_")
    expires = switch_to_work or reloading
    case = case.removeprefix("work_").removeprefix("reload_")
    if switch_to_work:
        view = {"mode": "leisure", "initiative": "steady", "quiet": False}
        work = runtime.get_runtime(mgr).attach("work", SimpleNamespace(revision=0, read=lambda: view))
    opening = Opportunity.capture(mgr)
    assert opening.allowed()
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, opening.current)
    previous_activity = mgr.state.last_user_activity
    budget = resources.inference_budget
    withdraw = None

    def interrupt():
        nonlocal withdraw
        if switch_to_work:
            view["mode"] = "work"
            work.revision += 1
        elif reloading:
            mgr._reload_pending = True
            mgr._reload_generation = getattr(mgr, "_reload_generation", 0) + 1
            mgr._reload_pending = False
        else:
            withdraw = budget.contend("now", "B")

    class Draft:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            if case == "format_retry" or (case == "bm25" and not expires):
                interrupt()

        async def astream(self, messages, **kwargs):
            if case == "user":
                mgr.current_speech_id = "new"
                await mgr.state.fire(SessionEvent.USER_INPUT, sid="new")
                yield SimpleNamespace(content="[CHAT]old")
                return
            if case == "bm25":
                yield SimpleNamespace(content="[CHAT]A synthetic topic for today.")
                return
            assert case == "format_retry"
            yield SimpleNamespace(content='[CHAT]{"source":"fixture"}')

    if case == "bm25":
        from memory import anti_repeat

        corpus = Mock(apreload=AsyncMock())
        corpus.score_unanswered_proactive_draft.return_value = SimpleNamespace(triggered=False)

        def high_score(*_args, **_kwargs):
            if expires:
                interrupt()
            return 100.0, {"topic": 100.0}

        corpus.score_draft.side_effect = high_score
        monkeypatch.setattr(anti_repeat, "get_anti_repeat_corpus", lambda: corpus)
        monkeypatch.setattr(generation, "_proactive_directive_hits", lambda *_: [])
        for check in ("_find_similar_recent_proactive_chat", "_find_verbatim_recent_proactive_chat"):
            monkeypatch.setattr(generation, check, lambda *_a, **_kw: generation.ProactiveSimilarityMatch())

    monkeypatch.setattr(generation, "count_tokens", len)
    monkeypatch.setattr(generation, "leaks_thinking_in_content", lambda _: False)
    build = AsyncMock(return_value=Draft())
    messenger = AsyncMock()
    monkeypatch.setattr(generation, "_make_proactive_llm", build)
    monkeypatch.setattr(generation, "request_messenger_proactive_turn", messenger)
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *a, **kw: case == "messenger")
    try:
        if case in ("messenger", "stream"):
            interrupt()
        output = await generation._run_phase2_generation(
            dispatch=dispatch, round_is_current=dispatch.current, mgr=mgr, proactive_sid="s",
            model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
            character_name="Yui", proactive_lang="en", master_name="Local", system_prompt="test",
            dynamic_context="", screenshot_b64=None, focus_thinking=False, expects_source_tag=True,
            active_channels=[], selected_music_link=None, selected_meme_link=None, music_content=None,
            meme_content=None, is_playing_music=False, music_cooldown=False,
        )
        assert output.result.body["action"] == "pass"
        reason = output.result.body["reason_code"]
        messenger.assert_not_awaited()
        assert build.await_count == int(case in ("format_retry", "bm25", "user"))
        if case == "bm25":
            corpus.score_draft.assert_called_once()
        if case == "user":
            assert reason == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert mgr.state.is_proactive_preempted()
            assert mgr.state.user_sid == mgr.current_speech_id == "new"
            mgr._clear_tts_pipeline.assert_not_awaited()
        else:
            if expires:
                assert reason == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
                assert not opening.current()
            else:
                assert reason == contracts.PROACTIVE_REASON_PASS_BUSY
                assert opening.current()
            assert not mgr.state.is_proactive_preempted()
            assert lifecycle.owns_round()
            assert mgr.state.owner is TurnOwner.PROACTIVE
            assert mgr.state.last_user_activity == previous_activity
            assert mgr.state.user_sid is None
            mgr.send_user_activity.assert_not_awaited()
        finished = await lifecycle.finalize(output.result)
        assert finished.body["reason_code"] == reason
        assert mgr.state.phase is ProactivePhase.IDLE
        assert mgr.state.owner is (TurnOwner.USER if case == "user" else TurnOwner.NONE)
        assert await mgr.state.try_start_proactive(round_id="next-round")
        mgr._proactive_screenshot_request_id = "next-round"
        await lifecycle.finalize(output.result)
        assert mgr.state.phase is ProactivePhase.PHASE1
        assert mgr.state.proactive_round_id == "next-round"
        if expires:
            fresh = Opportunity.capture(mgr)
            assert fresh.owner is opening.owner and fresh.current()
            assert fresh.allowed() is reloading
            assert not opening.current()
        await mgr.state.fire(SessionEvent.PROACTIVE_DONE, round_id="next-round")
    finally:
        if withdraw is not None:
            withdraw()
        await runtime.close_all([mgr])


@pytest.mark.parametrize("case", ["expired", "current", "no-dispatch", "disabled"])
@pytest.mark.parametrize("fallback", [False, True], ids=["text", "unaccepted"])
async def test_plain_delivery_rechecks_opening_after_last_wait(monkeypatch, case, fallback):
    from main_logic.proactive_chat.delivery import _commit_proactive_delivery
    from tests.unit.test_proactive_sid_guard import _make_mgr as text_manager

    if case == "disabled":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    mgr = text_manager()
    mgr.lanlan_name = "Yui"
    mgr.character_basic_config = _manager().character_basic_config
    mgr.current_speech_id = "s"
    mgr.use_tts = fallback
    mgr.session = SimpleNamespace(_conversation_history=[])
    first_checks = []

    async def decline_first(*args, **kwargs):
        allowed = kwargs.get("first_output_allowed")
        if allowed is not None:
            first_checks.append(allowed())
        return False

    mgr.feed_tts_chunk = AsyncMock(side_effect=decline_first) if fallback else AsyncMock(return_value=True)
    mgr.send_user_activity = AsyncMock()
    mgr.finish_proactive_delivery = AsyncMock(wraps=mgr.finish_proactive_delivery)
    mgr._proactive_screenshot_request_id = "old-round"
    assert await mgr.state.try_start_proactive(round_id="old-round")
    await mgr.state.fire(SessionEvent.PROACTIVE_CLAIM, sid="s")
    await mgr.state.fire(SessionEvent.PROACTIVE_PHASE2)
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, "Yui", screenshot_request_id="old-round")
    previous_activity = mgr.state.last_user_activity
    owner = runtime.get_runtime(mgr)
    view = {"mode": "leisure", "initiative": "steady", "quiet": False}
    work = SimpleNamespace(revision=0, read=lambda: view)
    if owner is not None:
        owner.attach("work", work)
    opening = Opportunity.capture(mgr)
    if case == "disabled":
        assert owner is None and opening is None
    else:
        assert opening.allowed()
    waiting, resume = asyncio.Event(), asyncio.Event()
    decisions, published = [], []
    dispatch = None
    if opening is not None and case != "no-dispatch":
        dispatch = ProactiveDispatch(owner.kernel.role_id, opening.current)

    async def before_first_output(_text, *, publish_if, **_kwargs):
        waiting.set()
        await resume.wait()
        decisions.append(publish_if())
        if not decisions[-1]:
            return None
        published.append(_text)
        return True

    mgr.send_character_response = before_first_output
    task = asyncio.create_task(_commit_proactive_delivery(
        dispatch=dispatch,
        mgr=mgr, proactive_sid="s", character_name="Yui", response_text="A synthetic thought.",
        source_tag="CHAT", active_channels=[], selected_web_link=None, selected_music_link=None,
        selected_meme_link=None, music_content=None, is_music_used=False, is_playing_music=False,
        music_cooldown=False, vision_content=None, phase2_use_vision=False, screenshot_b64=None,
        proactive_lang="en", master_name="Local", round_id="old-round",
    ))
    try:
        try:
            await asyncio.wait_for(waiting.wait(), timeout=2)
            assert mgr.state.phase is ProactivePhase.COMMITTING
            if opening is not None:
                assert opening.current()
            if case != "current":
                view["mode"] = "work"
                work.revision += 1
                assert lifecycle.owns_round()
                if opening is not None:
                    assert not opening.current()
        finally:
            resume.set()
            outcome = await task
        if fallback:
            mgr.feed_tts_chunk.assert_awaited_once()
            assert first_checks == ([True] if dispatch is not None else [])
        mgr.finish_proactive_delivery.assert_awaited_once()
        kwargs = mgr.finish_proactive_delivery.await_args.kwargs
        assert decisions == [case != "expired"], (decisions, len(published))
        assert ("text_still_allowed" in kwargs) == (dispatch is not None)
        assert mgr.state.owner is TurnOwner.PROACTIVE
        if case == "expired":
            assert not published
            assert outcome.delivery is None
            assert outcome.result.body["action"] == "pass"
            assert outcome.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert not mgr.session._conversation_history
        else:
            assert published == ["A synthetic thought."]
            assert outcome.result is None and outcome.delivery.turn_id == "s"
        assert not mgr.state.is_proactive_preempted()
        assert mgr.state.last_user_activity == previous_activity
        assert mgr.state.user_sid is None
        mgr.send_user_activity.assert_not_awaited()
        if outcome.result is None:
            await lifecycle.safe_done()
        else:
            await lifecycle.finalize(outcome.result)
        assert lifecycle.done_emitted
        assert mgr.state.phase is ProactivePhase.IDLE
        assert mgr.state.owner is TurnOwner.NONE
    finally:
        await runtime.close_all([mgr])


@pytest.mark.parametrize("case", ["expired", "current", "disabled"])
async def test_first_output_rechecks_opening_inside_lock(monkeypatch, case):
    from main_logic.core.proactive import ProactiveMixin
    from main_logic.proactive_chat.delivery import _commit_proactive_delivery

    class FirstAttempt(BaseException):
        """Stop before any output, including the normal error fallback."""

    if case == "disabled":
        monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    mgr = await _claimed_turn()
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, "Yui", screenshot_request_id="old-round")
    previous_activity = mgr.state.last_user_activity
    view = {"mode": "leisure", "initiative": "steady", "quiet": False}
    work = SimpleNamespace(revision=0, read=lambda: view)
    owner = runtime.get_runtime(mgr)
    if owner is not None:
        owner.attach("work", work)
    opening = Opportunity.capture(mgr)
    assert (opening is None) == (case == "disabled")
    dispatch = ProactiveDispatch(owner.kernel.role_id, opening.current) if opening else None
    waiting = asyncio.Event()

    async def first_chunk(*args, **kwargs):
        waiting.set()
        return await ProactiveMixin.feed_tts_chunk(mgr, *args, **kwargs)

    mgr.use_tts = mgr.tts_ready = True
    mgr.tts_cache_lock = asyncio.Lock()
    mgr.tts_thread = SimpleNamespace(is_alive=lambda: True)
    mgr._enqueue_tts_text_chunk = Mock(side_effect=FirstAttempt)
    mgr.feed_tts_chunk = first_chunk
    mgr.finish_proactive_delivery = AsyncMock()
    try:
        async with mgr.tts_cache_lock:
            task = asyncio.create_task(_commit_proactive_delivery(
                dispatch=dispatch,
                mgr=mgr, proactive_sid="s", character_name="Yui", response_text="A synthetic thought.",
                source_tag="CHAT", active_channels=[], selected_web_link=None, selected_music_link=None,
                selected_meme_link=None, music_content=None, is_music_used=False, is_playing_music=False,
                music_cooldown=False, vision_content=None, phase2_use_vision=False, screenshot_b64=None,
                proactive_lang="en", master_name="Local", round_id="old-round",
            ))
            await asyncio.wait_for(waiting.wait(), timeout=2)
            assert not task.done()
            if opening:
                assert opening.allowed()
            if case != "current":
                view["mode"] = "work"
                work.revision += 1
                assert opening is None or not opening.current()
        if case != "expired":
            with pytest.raises(FirstAttempt):
                await task
            mgr._enqueue_tts_text_chunk.assert_called_once_with("s", "A synthetic thought.")
            return

        outcome = await task
        mgr._enqueue_tts_text_chunk.assert_not_called()
        mgr.finish_proactive_delivery.assert_not_awaited()
        assert outcome.delivery is None
        assert outcome.result.body["action"] == "pass"
        assert outcome.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert lifecycle.owns_round() and not mgr.state.is_proactive_preempted()
        assert mgr.state.owner is TurnOwner.PROACTIVE
        assert mgr.state.last_user_activity == previous_activity
        assert mgr.state.user_sid is None
        mgr.send_user_activity.assert_not_awaited()
        await lifecycle.finalize(outcome.result)
        assert lifecycle.done_emitted
        assert mgr.state.phase is ProactivePhase.IDLE
        assert mgr.state.owner is TurnOwner.NONE
    finally:
        await runtime.close_all([mgr])


async def test_expired_draft_skips_dedup_at_guard_entry(monkeypatch):
    mgr = await _claimed_turn()
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, "Yui", screenshot_request_id="old-round")
    view = {"mode": "leisure", "initiative": "steady", "quiet": False}
    work = runtime.get_runtime(mgr).attach("work", SimpleNamespace(revision=0, read=lambda: view))
    opening = Opportunity.capture(mgr)
    assert opening.allowed()
    text = "A synthetic thought."
    match = Mock(return_value=generation.ProactiveSimilarityMatch(True, 1.0, text, text))
    record, model = Mock(), AsyncMock()
    monkeypatch.setattr(generation, "_proactive_directive_hits", lambda *_: [])
    monkeypatch.setattr(generation, "_find_similar_recent_proactive_chat", match)
    monkeypatch.setattr(generation, "record_anti_repeat_decision", record)
    try:
        view["mode"] = "work"
        work.revision += 1
        assert not opening.current() and lifecycle.owns_round()
        output = await generation._guard_phase2_output(
            current=opening.current, mgr=mgr, proactive_sid="s", character_name="Yui",
            response_text=text, full_text="[CHAT]" + text, source_tag="CHAT", active_channels=[],
            selected_music_link=None, selected_meme_link=None, music_content=None, meme_content=None,
            is_playing_music=False, music_cooldown=False, expects_source_tag=True, make_llm=model,
            messages=[], human_text="", screenshot_b64=None, phase2_use_vision=False,
            phase2_disable_thinking=True, proactive_lang="en", master_name="Local",
        )
        assert output.result.body["action"] == "pass"
        assert (output.result.body["reason_code"], match.call_count, record.call_count) == (
            contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED, 0, 0,
        )
        model.assert_not_called()
        assert mgr.state.owner is TurnOwner.PROACTIVE
        mgr.send_user_activity.assert_not_awaited()
        await lifecycle.finalize(output.result)
        assert mgr.state.phase is ProactivePhase.IDLE
        assert mgr.state.owner is TurnOwner.NONE
    finally:
        await runtime.close_all([mgr])
