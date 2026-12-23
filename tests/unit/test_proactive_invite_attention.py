"""Local invite selection, generation and delivery on a single proactive turn."""

from contextlib import ExitStack
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, mini_game_invite as invites
from main_logic.proactive_chat.attention import ProactiveDispatch
from main_logic.role_runtime import resources
from tests.unit.test_mini_game_invite import _make_mgr, _make_snapshot

_AUTHOR = "旧车站的灯还亮着，你愿意推门进来吗？"
_LINE = "雾港下雨了，失物招领室的灯还亮着……陪我去看看吗？"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["theater", "legacy", "busy", "building", "generating", "ordinary", "selecting", "prepared"],
)
async def test_invite_turn_owns_its_preparation_and_delivery(monkeypatch, case):
    from utils import config_manager, llm_client, tokenize

    pool = resources.InferenceBudget()
    monkeypatch.setattr(resources, "inference_budget", pool)
    mgr = _make_mgr()
    theater = case not in {"ordinary", "selecting", "prepared"}
    game = "theater" if theater else "soccer"
    current = True
    calls = []

    def observe(phase):
        nonlocal current
        if case == phase:
            current = False

    async def load():
        observe("selecting")
        return False

    async def prepare(**kwargs):
        observe("prepared")
        return True

    def record(phase):
        preparing = pool.diagnostics()["deliberation_setup"]["active"]
        calls.append((phase, preparing, pool.snapshot()["proactive"]["active"]))
        observe(phase)

    class Client:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            return False

        async def ainvoke(self, messages):
            record("generating")
            counts = {"prompt_tokens": 7, "completion_tokens": 2}
            return SimpleNamespace(content=_LINE, response_metadata={"token_usage": counts})

    async def build(*args, **kwargs):
        record("building")
        return Client()

    synthetic = SimpleNamespace(aget_model_api_config=AsyncMock(return_value={
        "model": "synthetic", "base_url": "", "api_key": "",
    }))
    monkeypatch.setattr(config_manager, "get_config_manager", lambda: synthetic)
    monkeypatch.setattr(llm_client, "create_chat_llm_async", build)
    monkeypatch.setattr(tokenize, "truncate_to_tokens", lambda text, limit: text[:limit])
    story = {"title": "月台尽头的猫灯", "background": "旧车站", "invitation": _AUTHOR}
    monkeypatch.setattr(invites, "_select_theater_story", AsyncMock(return_value=story))
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(invites, "_pick_mini_game_type", lambda *args, **kwargs: game)
    monkeypatch.setattr(invites, "_ensure_proactive_chat_totals_loaded", load)
    monkeypatch.setattr(invites, "_mini_game_invite_state", {})
    monkeypatch.setattr(invites, "_record_proactive_chat", Mock())
    monkeypatch.setattr(invites, "_record_invite_delivery_persistent", AsyncMock())
    monkeypatch.setattr(invites, "_release_proactive_turn", AsyncMock())
    mgr.prepare_proactive_delivery = AsyncMock(side_effect=prepare)
    dispatch = None if case == "legacy" else ProactiveDispatch("A", lambda: current)
    with ExitStack() as stack:
        if case == "busy":
            for name in ("B", "C"):
                assert stack.enter_context(pool.attempt(name, "deliberation"))
        result = await invites._run_mini_game_invite_short_circuit(
            character_name="Yui", mgr=mgr, activity_snapshot=_make_snapshot(), invite_lang="zh", master_name="阿八",
            user_toggle_enabled=not theater, theater_toggle_enabled=theater, dispatch=dispatch,
        )

    expected = []
    if case in {"theater", "building", "generating"}:
        expected.append(("building", 1, 0))
        if case != "building":
            expected.append(("generating", 0, 1))
    elif case == "legacy":
        expected = [("building", 0, 0), ("generating", 0, 0)]
    assert calls == expected
    assert pool.diagnostics()["deliberation_setup"]["active"] == pool.diagnostics()["active"] == 0
    row = pool.snapshot()["proactive"]
    spent = case in {"theater", "generating"}
    assert row["attempts"] == row["usage_reports"] == int(spent)
    assert (row["input_tokens"], row["output_tokens"]) == ((7, 2) if spent else (0, 0))
    assert result is not None
    body = result.result.body
    if case in {"building", "generating", "selecting", "prepared"}:
        assert body["action"] == "pass" and body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert result.options_payload is None
        mgr.feed_tts_chunk.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        invites._record_proactive_chat.assert_not_called()
        invites._record_invite_delivery_persistent.assert_not_awaited()
        invites._release_proactive_turn.assert_not_awaited()
        if case == "prepared":
            mgr.prepare_proactive_delivery.assert_awaited_once()
        else:
            mgr.prepare_proactive_delivery.assert_not_awaited()
        return
    assert body["action"] == "chat" and body["game_type"] == game and result.options_payload
    mgr.feed_tts_chunk.assert_awaited_once()
    mgr.finish_proactive_delivery.assert_awaited_once()
    invites._record_invite_delivery_persistent.assert_awaited_once()
    line = mgr.feed_tts_chunk.await_args.args[0]
    assert line == mgr.finish_proactive_delivery.await_args.args[0]
    if theater:
        assert line == ("阿八，" + _AUTHOR if case == "busy" else _LINE)


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["prepared", "phase2", "replacement", "user", "legacy-user"])
async def test_expired_unsent_invite_only_finalizes_its_own_round(monkeypatch, case):
    from main_logic.proactive_chat.delivery import ProactiveLifecycle
    from main_logic.session_state import ProactivePhase, SessionEvent, TurnOwner
    from tests.unit.test_proactive_busy_release import _claimed_turn

    # Reuse the actual handle_new_message implementation and the local state machine.
    mgr = await _claimed_turn()
    state = mgr.state
    await state.fire(SessionEvent.PROACTIVE_DONE, round_id="old-round")
    mgr._proactive_screenshot_request_id = "invite"
    assert await state.try_start_proactive(round_id="invite")
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, "Yui", screenshot_request_id="invite")
    activity = state.last_user_activity

    async def start_next():
        mgr.current_speech_id = mgr._proactive_screenshot_request_id = "next"
        assert await state.try_start_proactive(round_id="next")
        await state.fire(SessionEvent.PROACTIVE_CLAIM, round_id="next", sid="next")

    async def prepare(*, round_id, min_idle_secs):
        await state.fire(SessionEvent.PROACTIVE_CLAIM, round_id=round_id, sid="s")
        assert state.proactive_sid == "s"
        if case in {"user", "legacy-user"}:
            mgr.current_speech_id = "user"
            await state.fire(SessionEvent.USER_INPUT, sid="user")
        elif case == "replacement":
            await state.fire(SessionEvent.PROACTIVE_DONE, round_id=round_id)
            await start_next()
        return True

    def current():
        if not lifecycle.owns_round() or state.owner is TurnOwner.USER:
            return False
        if case == "phase2":
            return state.phase is not ProactivePhase.PHASE2
        return state.proactive_sid is None

    monkeypatch.setattr(invites, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(invites, "_pick_mini_game_type", lambda *args, **kwargs: "soccer")
    monkeypatch.setattr(invites, "_ensure_proactive_chat_totals_loaded", AsyncMock(return_value=False))
    mgr.prepare_proactive_delivery = AsyncMock(side_effect=prepare)
    mgr.feed_tts_chunk = AsyncMock(side_effect=pytest.fail)
    mgr.finish_proactive_delivery = AsyncMock(side_effect=pytest.fail)
    result = await invites._run_mini_game_invite_short_circuit(
        character_name="Yui", mgr=mgr, activity_snapshot=_make_snapshot(), invite_lang="zh", master_name="阿八",
        round_id="invite", dispatch=None if case == "legacy-user" else ProactiveDispatch("A", current),
    )
    mgr.prepare_proactive_delivery.assert_awaited_once()
    assert result.options_payload is None
    assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    if case == "phase2":
        assert state.phase is ProactivePhase.PHASE2
    await lifecycle.finalize(result.result)
    if case != "replacement":
        assert state.phase is ProactivePhase.IDLE and state.proactive_sid is None
        assert state.proactive_round_id is mgr._proactive_screenshot_request_id is None
    if case in {"user", "legacy-user"}:
        assert state.owner is TurnOwner.USER and state.user_sid == mgr.current_speech_id == "user"
        return

    assert state.last_user_activity == activity and state.user_sid is None
    if case != "replacement":
        assert state.owner is TurnOwner.NONE
        await start_next()
    await lifecycle.finalize(result.result)
    assert state.owner is TurnOwner.PROACTIVE
    assert state.proactive_round_id == mgr._proactive_screenshot_request_id == "next"
    assert state.proactive_sid == mgr.current_speech_id == "next"
    await state.fire(SessionEvent.PROACTIVE_DONE, round_id="next")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case", ["live", "expired", "other-refusal", "no-dispatch", "declined-live", "declined-expired"],
)
async def test_invite_rechecks_role_before_text_publication(monkeypatch, case):
    import asyncio

    from main_logic.proactive_chat.attention import Opportunity
    from main_logic.proactive_chat.delivery import ProactiveLifecycle
    from main_logic.role_runtime import composition, runtime
    from main_logic.session_state import SessionEvent, TurnOwner
    from tests.unit.test_proactive_sid_guard import _make_mgr as text_manager

    declined = case.startswith("declined-")
    changed = case in {"expired", "other-refusal", "declined-expired"}
    mgr = text_manager()
    mgr.use_tts = declined
    mgr.feed_tts_chunk = AsyncMock(return_value=False) if declined else None
    mgr.handle_new_message = AsyncMock()
    mgr.character_basic_config = {mgr.lanlan_name: {"_reserved": {"character_uid": "a" * 32}}}
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    owner = runtime.get_runtime(mgr)
    work = owner.attach("work", SimpleNamespace(revision=1))
    opening = Opportunity.capture(mgr)
    dispatch = None if case == "no-dispatch" else ProactiveDispatch(owner.kernel.role_id, opening.current)
    mgr.finish_proactive_delivery = AsyncMock(wraps=mgr.finish_proactive_delivery)
    mgr._proactive_screenshot_request_id = "invite"
    assert await mgr.state.try_start_proactive(round_id="invite")
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, mgr.lanlan_name, screenshot_request_id="invite")
    waiting, release = asyncio.Event(), asyncio.Event()
    published = []

    async def prepare(*, round_id, min_idle_secs):
        mgr.current_speech_id = "s"
        await mgr.state.fire(SessionEvent.PROACTIVE_CLAIM, round_id=round_id, sid="s")
        return True

    async def publish(text, *, publish_if, **kwargs):
        assert mgr.use_tts is declined and opening.current()
        if declined:
            mgr.feed_tts_chunk.assert_awaited_once()
        waiting.set()
        await release.wait()
        if case == "other-refusal":
            return None
        if not publish_if():
            return None
        published.append(text)
        return True

    monkeypatch.setattr(invites, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(invites, "_pick_mini_game_type", lambda *args, **kwargs: "soccer")
    monkeypatch.setattr(invites, "_ensure_proactive_chat_totals_loaded", AsyncMock(return_value=False))
    monkeypatch.setattr(invites, "_mini_game_invite_state", {})
    monkeypatch.setattr(invites, "_record_proactive_chat", Mock())
    monkeypatch.setattr(invites, "_record_invite_delivery_persistent", AsyncMock())
    if case == "other-refusal":
        monkeypatch.setattr(invites, "_release_proactive_turn", AsyncMock(return_value=True))
    mgr.prepare_proactive_delivery = prepare
    mgr.send_character_response = publish
    try:
        task = asyncio.create_task(invites._run_mini_game_invite_short_circuit(
            character_name=mgr.lanlan_name, mgr=mgr, activity_snapshot=_make_snapshot(), invite_lang="zh",
            master_name="阿八", round_id="invite", dispatch=dispatch,
        ))
        try:
            await asyncio.wait_for(waiting.wait(), 1)
            if changed:
                work.revision += 1
                assert not opening.current() and lifecycle.owns_round()
        finally:
            release.set()
            result = await task
        finished = await lifecycle.finalize(result.result)
        assert mgr.use_tts is declined
        assert len(published) == int(not changed)
        assert ("text_still_allowed" in mgr.finish_proactive_delivery.await_args.kwargs) == (dispatch is not None)
        if case == "other-refusal":
            invites._release_proactive_turn.assert_awaited_once_with(mgr, "s")
        mgr.handle_new_message.assert_not_awaited()
        assert mgr.state.owner is TurnOwner.NONE and mgr.state.user_sid is None
        if changed:
            assert finished.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert result.options_payload is None and not invites._mini_game_invite_state
            invites._record_proactive_chat.assert_not_called()
            invites._record_invite_delivery_persistent.assert_not_awaited()
        else:
            assert finished.body["action"] == "chat" and result.options_payload
            invites._record_proactive_chat.assert_called_once()
            invites._record_invite_delivery_persistent.assert_awaited_once()
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True], ids=["live", "expired"])
async def test_invite_validates_work_after_waiting_for_first_audio_lock(monkeypatch, changed):
    import asyncio

    from main_logic.proactive_chat.attention import Opportunity
    from main_logic.proactive_chat.delivery import ProactiveLifecycle
    from main_logic.role_runtime import composition, runtime
    from main_logic.session_state import ProactivePhase, SessionEvent, TurnOwner
    from tests.unit.test_proactive_sid_guard import _make_mgr as local_manager

    class FirstHandoff(BaseException):
        """End the positive control before any audio work can begin."""

    mgr = local_manager()
    mgr.use_tts = mgr.tts_ready = True
    mgr.tts_thread = SimpleNamespace(is_alive=lambda: True)
    mgr._enqueue_tts_text_chunk = Mock(side_effect=FirstHandoff)
    mgr.handle_new_message = AsyncMock()
    mgr.finish_proactive_delivery = AsyncMock(side_effect=pytest.fail)
    mgr.character_basic_config = {mgr.lanlan_name: {"_reserved": {"character_uid": "a" * 32}}}
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    owner = runtime.get_runtime(mgr)
    work = owner.attach("work", SimpleNamespace(revision=1))
    opening = Opportunity.capture(mgr)
    dispatch = ProactiveDispatch(owner.kernel.role_id, opening.current)
    mgr._proactive_screenshot_request_id = "invite"
    assert await mgr.state.try_start_proactive(round_id="invite")
    lifecycle = ProactiveLifecycle(mgr, SessionEvent.PROACTIVE_DONE, mgr.lanlan_name, screenshot_request_id="invite")
    activity = mgr.state.last_user_activity

    async def prepare(*, round_id, min_idle_secs):
        mgr.current_speech_id = "s"
        await mgr.state.fire(SessionEvent.PROACTIVE_CLAIM, round_id=round_id, sid="s")
        return True

    waiting = asyncio.Event()
    lock = mgr.tts_cache_lock
    acquire = lock.acquire

    async def observe_acquire():
        waiting.set()
        return await acquire()

    monkeypatch.setattr(invites, "MINI_GAME_INVITE_ENABLED", True)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_FORCE_GAME_TYPE", None)
    monkeypatch.setattr(invites, "MINI_GAME_INVITE_TRIGGER_PROBABILITY", 1.0)
    monkeypatch.setattr(invites, "_pick_mini_game_type", lambda *args, **kwargs: "soccer")
    monkeypatch.setattr(invites, "_ensure_proactive_chat_totals_loaded", AsyncMock(return_value=False))
    monkeypatch.setattr(invites, "_mini_game_invite_state", {})
    monkeypatch.setattr(invites, "_record_proactive_chat", Mock())
    monkeypatch.setattr(invites, "_record_invite_delivery_persistent", AsyncMock())
    mgr.prepare_proactive_delivery = prepare
    try:
        async with lock:
            monkeypatch.setattr(lock, "acquire", observe_acquire)
            task = asyncio.create_task(invites._run_mini_game_invite_short_circuit(
                character_name=mgr.lanlan_name, mgr=mgr, activity_snapshot=_make_snapshot(), invite_lang="zh",
                master_name="阿八", round_id="invite", dispatch=dispatch,
            ))
            await asyncio.wait_for(waiting.wait(), 1)
            assert not task.done() and opening.current() and lifecycle.owns_round()
            if changed:
                work.revision += 1
                assert not opening.current() and lifecycle.owns_round()

        if changed:
            result = await task
            mgr._enqueue_tts_text_chunk.assert_not_called()
            assert result.options_payload is None
            finished = await lifecycle.finalize(result.result)
            assert finished.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert mgr.state.phase is ProactivePhase.IDLE and mgr.state.owner is TurnOwner.NONE
            assert mgr.state.last_user_activity == activity and mgr.state.user_sid is None
        else:
            with pytest.raises(FirstHandoff):
                await task
            mgr._enqueue_tts_text_chunk.assert_called_once()
        mgr.handle_new_message.assert_not_awaited()
        mgr.finish_proactive_delivery.assert_not_awaited()
        invites._record_proactive_chat.assert_not_called()
        invites._record_invite_delivery_persistent.assert_not_awaited()
    finally:
        await lifecycle.safe_done()
        await owner.aclose()
