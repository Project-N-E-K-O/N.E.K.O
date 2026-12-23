"""Synthetic turns at the ordinary proactive service and model boundaries."""

import asyncio
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic.proactive_chat import contracts, generation, service
from main_logic.proactive_chat.attention import DispatchSkipped, FirstOutputGuard, Opportunity, ProactiveDispatch
from main_logic.role_runtime import composition, expression, resources, runtime
from main_logic.session_state import SessionStateMachine


def _manager(name="Yui", key="a"):
    return SimpleNamespace(
        lanlan_name=name, character_basic_config={name: {"_reserved": {"character_uid": key * 32}}},
        state=SessionStateMachine(name), is_active=False,
        last_user_engagement_time=None, last_user_message_time=None, current_speech_id="s",
        user_language="en", _user_language_explicit=False, _conversation_render_language=None,
    )


@pytest.fixture
def pool(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    # Install only the work state under test, even in a full composition.
    monkeypatch.setattr(composition, "install", lambda owner: None)
    budget = resources.InferenceBudget(max_concurrent=1)
    monkeypatch.setattr(resources, "inference_budget", budget)
    return budget


def test_default_opening_tracks_its_role_and_turn(pool, monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    mgr = _manager()
    opening = Opportunity.capture(mgr)
    assert opening is not None and opening.owner is runtime.get_runtime(mgr)
    assert opening.current()
    runtime.interrupt(mgr)
    assert not opening.current()


@pytest.mark.parametrize("pending", [False, True])
def test_disabled_opening_does_not_create_a_role_or_read_work(monkeypatch, pending):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    mgr = _manager()
    mgr._reload_pending = pending
    assert Opportunity.capture(mgr) is None
    assert not hasattr(mgr, "_role_runtime")


async def _open(mgr, monkeypatch, *, voice, on_resolution=None):
    resolved = SimpleNamespace(session_id="previous", action="dismiss") if on_resolution else None
    monkeypatch.setattr(service, "_advance_mini_game_invite_entry", lambda *_: resolved)
    monkeypatch.setattr(service, "_should_fetch_activity_snapshot", lambda *_: False)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    mgr.trigger_voice_proactive_nudge = AsyncMock(return_value=False)
    if voice:
        mgr.is_active, mgr.session = True, SimpleNamespace()
        monkeypatch.setattr(service, "OmniRealtimeClient", SimpleNamespace)
    return await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui", voice_mode=voice),
        config_manager=SimpleNamespace(), session_manager={"Yui": mgr},
        character_data=("Local", "Yui", None, None, None, {}, None, None, None),
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=SimpleNamespace,
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(),
        push_mini_game_invite_resolved=AsyncMock(side_effect=on_resolution),
    )


@pytest.mark.asyncio
@pytest.mark.parametrize("voice,working", [(False, True), (True, True), (True, False)])
async def test_opening_on_original_service_respects_work_without_waiting_for_model(pool, monkeypatch, voice, working):
    mgr = _manager()
    owner = runtime.get_runtime(mgr)
    if working:
        work = SimpleNamespace(revision=1, read=lambda: {"mode": "work", "initiative": "quiet", "quiet": False})
        owner.attach("work", work)
    with pool.attempt("B", "deliberation") as ok:
        assert ok
        result = await _open(mgr, monkeypatch, voice=voice)
    if working:
        assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_DISABLED
        mgr.trigger_voice_proactive_nudge.assert_not_awaited()
    else:
        mgr.trigger_voice_proactive_nudge.assert_awaited_once()
    assert mgr.state.phase.value == "idle"
    assert pool.snapshot()["proactive"]["attempts"] == 0
    await owner.aclose()


@pytest.mark.asyncio
async def test_work_commands_and_interruption_between_entry_and_voice_nudge(pool, monkeypatch):
    from main_logic.role_runtime import expression, install_work

    mgr = _manager()
    owner = runtime.get_runtime(mgr)
    expression.install(owner)
    install_work.install(owner)
    desk = owner.component("work")

    def say(text):
        runtime.interrupt(mgr)
        expression.begin(owner, text, "text")

    try:
        say("/neko leisure")
        old = Opportunity.capture(mgr)
        assert old.allowed()
        say("一起工作吧")
        assert desk.read()["mode"] == "work"
        for voice in (False, True):
            result = await _open(mgr, monkeypatch, voice=voice)
            assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_DISABLED
            mgr.trigger_voice_proactive_nudge.assert_not_awaited()

        say("/neko leisure")
        assert desk.read()["mode"] == "leisure" and not old.current()
        revision, turn = desk.revision, owner.input_revision

        # A new ordinary input arrives at the existing await before the nudge.
        def change_topic(*args, **kwargs):
            say("不对，换个话题吧")

        result = await _open(mgr, monkeypatch, voice=True, on_resolution=change_topic)
        assert owner.input_revision == turn + 1 and desk.revision == revision
        assert result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_DISABLED
        mgr.trigger_voice_proactive_nudge.assert_not_awaited()

        await _open(mgr, monkeypatch, voice=True)
        mgr.trigger_voice_proactive_nudge.assert_awaited_once()
        assert mgr.state.phase.value == "idle"
        assert pool.snapshot()["proactive"]["attempts"] == 0
    finally:
        await owner.aclose()


@pytest.mark.asyncio
async def test_work_round_trip_does_not_revive_an_old_opening(pool):
    mgr, peer = _manager(), _manager("B", "b")
    owner = runtime.get_runtime(mgr)
    view = {"mode": "leisure", "initiative": "steady", "quiet": False}
    work = owner.attach("work", SimpleNamespace(revision=0, read=lambda: view))
    first = Opportunity.capture(mgr)
    other = Opportunity.capture(peer)
    assert first.allowed() and other.allowed()
    for mode in ("work", "leisure"):
        work.revision += 1
        view["mode"] = mode
        assert not first.current() and other.allowed()
    assert Opportunity.capture(mgr).allowed()
    work.revision += 1
    view["initiative"] = "quiet"
    assert not Opportunity.capture(mgr).allowed()
    runtime.interrupt(mgr)
    assert other.allowed()
    await runtime.close_all([mgr, peer])


@pytest.mark.asyncio
@pytest.mark.parametrize("cause", ["busy", "input", "switch", "ok"])
async def test_phase_one_reserves_only_the_actual_call(pool, monkeypatch, cause):
    manager = _manager()
    opening = Opportunity.capture(manager)
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, opening.current)
    calls = []

    @asynccontextmanager
    async def client():
        async def ask(messages):
            assert pool.snapshot()["proactive"]["active"] == 1
            calls.append("ask")
            return SimpleNamespace(content="ok")

        try:
            if cause == "input":
                runtime.interrupt(manager)
            if cause == "switch":
                runtime.retire(manager)
            yield SimpleNamespace(ainvoke=ask)
        finally:
            calls.append("closed")

    async def build(*args, **kwargs):
        assert pool.snapshot()["proactive"]["active"] == 0
        calls.append("setup")
        return client()

    monkeypatch.setattr(generation, "_make_proactive_llm", build)
    monkeypatch.setattr(generation, "_proactive_llm_retry_error_types", lambda: (TimeoutError,))

    async def run():
        return await generation._llm_call_with_retry(
            dispatch=dispatch, model_config=None, proactive_lang="en", character_name="Yui",
            system_prompt="Synthetic", label="test",
        )

    if cause == "busy":
        with pool.attempt("B", "deliberation") as ok:
            assert ok
            with pytest.raises(DispatchSkipped) as exc:
                await run()
        assert exc.value.reason == contracts.PROACTIVE_REASON_PASS_BUSY
        assert calls == []
    elif cause == "ok":
        assert await run() == "ok"
        assert calls == ["setup", "ask", "closed"]
    else:
        with pytest.raises(DispatchSkipped) as exc:
            await run()
        assert exc.value.reason == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert calls == ["setup", "closed"]
    assert pool.diagnostics()["active"] == 0
    assert pool.snapshot()["proactive"]["attempts"] == int(cause == "ok")
    await runtime.close_all([manager])


@pytest.mark.asyncio
@pytest.mark.parametrize("busy", [False, True])
async def test_stream_skips_busy_or_stale_opening_without_user_preemption(pool, monkeypatch, busy):
    mgr = _manager()
    opening = Opportunity.capture(mgr)
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, opening.current)

    class Client:
        close_count = 0

        async def __aenter__(self):
            return self

        async def __aexit__(self, *exc):
            self.close_count += 1

        async def astream(self, messages, **kwargs):
            assert pool.snapshot()["proactive"]["active"] == 1
            yield SimpleNamespace(content="[CHAT]")
            runtime.interrupt(mgr)
            yield SimpleNamespace(content="stale")
            pytest.fail("the stale stream was consumed again")

    if busy:
        # A ready explicit question has priority over optional generation.
        withdraw = pool.contend("now", "B")
    client = Client()
    release = AsyncMock(return_value=False)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    monkeypatch.setattr(generation, "count_tokens", len)
    monkeypatch.setattr(generation, "_make_proactive_llm", AsyncMock(return_value=client))
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: False)
    result = await generation._run_phase2_generation(
        dispatch=dispatch, round_is_current=dispatch.current, mgr=mgr, proactive_sid="s",
        model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None), character_name="Yui",
        proactive_lang="en", master_name="Local", system_prompt="test", dynamic_context="",
        screenshot_b64=None, focus_thinking=False, expects_source_tag=True, active_channels=[],
        selected_music_link=None, selected_meme_link=None, music_content=None, meme_content=None,
        is_playing_music=False, music_cooldown=False,
    )
    if busy:
        withdraw()
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_BUSY
        generation._make_proactive_llm.assert_not_awaited()
    else:
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
        assert not opening.current()
        generation._make_proactive_llm.assert_awaited_once()
    # Invalidating an opportunity does not mark a user interruption on the turn.
    assert not mgr.state.is_proactive_preempted("s")
    release.assert_not_awaited()
    assert client.close_count == int(not busy)
    assert pool.snapshot()["proactive"]["attempts"] == int(not busy)
    assert pool.diagnostics()["active"] == 0
    await runtime.close_all([mgr])


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "case",
    [
        "busy", "disabled", "success", "session", "fallback", "cancelled", "error", "stale", "work",
        "install", "partition", "expired", "oversize", "takeover",
    ],
)
async def test_messenger_respects_shared_slot_and_releases_before_fallback(pool, monkeypatch, caplog, case):
    from main_logic.role_runtime import execution

    caplog.set_level("INFO", logger=execution.__name__)
    if case == "disabled":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    mgr = _manager()
    if case in {"success", "session"}:
        mgr.session = object()

    def in_partition():
        return any(session.kind == "messenger" for session in opening.owner.kernel.list_sessions())

    def current():
        # Work changes only after partition admission, before the actual request.
        if case == "work" and in_partition():
            work.revision = 1
        return opening.current()

    mgr.state = SimpleNamespace(is_proactive_preempted=lambda sid: case == "stale" and in_partition())
    if case == "work":
        work = runtime.get_runtime(mgr).attach("work", SimpleNamespace(revision=0))
    opening = Opportunity.capture(mgr)
    dispatch = ProactiveDispatch(opening.owner.kernel.role_id, current) if opening else None
    if case == "install":
        monkeypatch.setattr(execution, "get_runtime", Mock(side_effect=RuntimeError("synthetic install")))
    if case == "expired":
        clock = Mock(return_value=opening.owner.kernel._clock())
        monkeypatch.setattr(opening.owner.kernel, "_clock", clock)

    async def request(*args, **kwargs):
        assert pool.snapshot()["proactive"]["active"] == (0 if case == "disabled" else 1)
        if case == "cancelled":
            raise asyncio.CancelledError
        if case == "error":
            raise RuntimeError("synthetic failure")
        if case in {"success", "session"}:
            assert in_partition()
        if case == "session":
            # The role remains live. Only its underlying conversation changes.
            mgr.session = object()
        if case == "expired":
            clock.return_value += execution._MESSENGER.ttl + 1
            return SimpleNamespace(succeeded=True, text="late draft")
        if case == "oversize":
            return SimpleNamespace(succeeded=True, text="超" * 3000)
        if case == "takeover":
            mgr.last_user_engagement_time = 50.0
            return SimpleNamespace(succeeded=True, text="discard this")
        return SimpleNamespace(succeeded=case in {"success", "session"}, text="ok")

    async def complete(**kwargs):
        assert pool.snapshot()["proactive"]["active"] == 0
        return generation.Phase2Generation(result=contracts.ProactiveChatResult(body={"done": True}))

    messenger = AsyncMock(side_effect=request)
    fallback = AsyncMock(side_effect=complete)
    finish = AsyncMock(side_effect=complete)
    release = AsyncMock(return_value=False)
    monkeypatch.setattr(generation, "should_use_messenger_proactive", lambda *args, **kwargs: True)
    monkeypatch.setattr(generation, "request_messenger_proactive_turn", messenger)
    monkeypatch.setattr(generation, "_generate_phase2_stream", fallback)
    monkeypatch.setattr(generation, "_finalize_messenger_phase2_output", finish)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    model_reply = Mock()
    phase = generation._run_phase2_generation(
        on_model_reply=model_reply,
        dispatch=dispatch, round_is_current=dispatch.current if dispatch else None, mgr=mgr, proactive_sid="s",
        model_config=SimpleNamespace(conversation_model="synthetic", vision_model="", image_choice=None),
        character_name="Yui", proactive_lang="en", master_name="Local", system_prompt="test",
        dynamic_context="", screenshot_b64=None, focus_thinking=False, expects_source_tag=True,
        active_channels=[], selected_music_link=None, selected_meme_link=None, music_content=None,
        meme_content=None, is_playing_music=False, music_cooldown=False,
        messenger_privacy_mode_check=AsyncMock(return_value=False),
    )
    try:
        if case in {"busy", "disabled"}:
            with pool.attempt("B", "deliberation") as admitted:
                assert admitted
                result = await phase
                assert pool.diagnostics()["active"] == 1  # B still owns its slot.
            if case == "busy":
                assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_PASS_BUSY
                release.assert_not_awaited()
        elif case in {"cancelled", "error"}:
            with pytest.raises(asyncio.CancelledError if case == "cancelled" else RuntimeError):
                await phase
        elif case in {"stale", "takeover"}:
            body = (await phase).result.body
            assert body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert "user takeover" in body["message"]
            if case == "stale":
                release.assert_awaited_once_with(mgr, "s")
            else:
                release.assert_not_awaited()
        elif case in {"work", "session"}:
            body = (await phase).result.body
            assert body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            assert "user" not in body["message"]
            assert not opening.current() and not mgr.state.is_proactive_preempted("s")
            release.assert_not_awaited()
        elif case in {"install", "partition", "expired", "oversize"}:
            if case == "partition":
                with execution._MESSENGER.work(opening.owner):
                    body = (await phase).result.body
            else:
                body = (await phase).result.body
            assert opening.current() and not mgr.state.is_proactive_preempted("s")
            assert body["reason_code"] == "PASS_MESSENGER_UNAVAILABLE"
            assert body["stage"] == contracts.PROACTIVE_STAGE_GENERATION
            assert "user" not in body["message"]
            diagnostic = {
                "install": "runtime installation failed",
                "partition": "partition unavailable",
                "expired": "partition read ended without a current result",
                "oversize": "receipt invalid",
            }[case]
            assert diagnostic in caplog.text and "user takeover" not in caplog.text
            release.assert_awaited_once_with(mgr, "s")
        else:
            assert (await phase).result.body == {"done": True}
        attempted = case not in {"busy", "stale", "work", "install", "partition"}
        assert messenger.await_count == int(attempted)
        if case in {"success", "session"}:
            assert opening.owner.input_revision == opening.turn and not in_partition()
            guard = FirstOutputGuard.for_turn(dispatch)
            assert guard() == (case == "success")
        # An offer counts once the model has replied, even if the draft must not be delivered.
        assert model_reply.call_count == int(case in {"success", "session", "expired", "oversize", "takeover"})
        assert finish.await_count == int(case == "success")
        assert fallback.await_count == int(case in {"fallback", "disabled"})
        if fallback.await_count:
            assert fallback.await_args.kwargs["on_model_reply"] is model_reply
        counts = pool.snapshot()["proactive"]
        assert counts["attempts"] == int(attempted and case != "disabled")
        assert counts["usage_reports"] == 0
        assert pool.diagnostics()["active"] == 0
    finally:
        await runtime.close_all([mgr])


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["missing", "zero", "retry"])
async def test_phase_one_records_only_reported_usage_per_attempt(pool, monkeypatch, case):
    metadata = {}
    if case == "zero":
        metadata["token_usage"] = {"prompt_tokens": 0, "completion_tokens": 0}
    if case == "retry":
        metadata["token_usage"] = {
            "prompt_tokens": 6, "completion_tokens": 3,
            "prompt_tokens_details": {"cached_tokens": 0, "cache_creation_input_tokens": 2},
        }
    alternate = {"input_tokens": 4, "output_tokens": 2} if case == "zero" else None
    reply = SimpleNamespace(content="ok", response_metadata=metadata, usage_metadata=alternate)
    ask = AsyncMock(side_effect=[TimeoutError(), reply] if case == "retry" else [reply])

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(ainvoke=ask)

    async def build(*args, **kwargs):
        return client()

    monkeypatch.setattr(generation, "_make_proactive_llm", build)
    monkeypatch.setattr(generation, "_proactive_llm_retry_error_types", lambda: (TimeoutError,))
    answer = await generation._llm_call_with_retry(
        dispatch=ProactiveDispatch("A", lambda: True), model_config=None, proactive_lang="en",
        character_name="Yui", system_prompt="Synthetic", label="test",
    )
    row = pool.snapshot()["proactive"]
    assert answer == "ok" and row["active"] == 0
    assert row["attempts"] == ask.await_count == (2 if case == "retry" else 1)
    assert row["usage_reports"] == int(case != "missing")
    assert (row["input_tokens"], row["output_tokens"]) == ((6, 3) if case == "retry" else (0, 0))
    assert row["cache_read_reports"] == row["cache_write_reports"] == int(case == "retry")
    assert (row["cached_tokens"], row["cache_write_tokens"]) == (0, 2 if case == "retry" else 0)


@pytest.mark.asyncio
@pytest.mark.parametrize("preempt", [False, True])
async def test_phase_two_records_last_snapshot_even_when_stream_stops(pool, monkeypatch, preempt):
    current = True
    dispatch = ProactiveDispatch("A", lambda: current)

    async def stream(messages):
        nonlocal current
        first = {"input_tokens": 5, "output_tokens": 1, "input_tokens_details": {"cached_tokens": 2}}
        yield SimpleNamespace(
            content="[CHAT]Hello!", usage_metadata=first, response_metadata={"token_usage": {"total_tokens": 6}},
        )
        if preempt:
            current = False
            yield SimpleNamespace(content="stale", response_metadata={})
            pytest.fail("the obsolete stream continued")
        final = {"prompt_tokens": 5, "completion_tokens": 3}
        for content in (" Again.", ""):
            yield SimpleNamespace(content=content, usage_metadata=first, response_metadata={"token_usage": final})
        yield SimpleNamespace(content="", response_metadata={})

    @asynccontextmanager
    async def client():
        yield SimpleNamespace(astream=stream)

    release = AsyncMock(return_value=False)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    monkeypatch.setattr(generation, "count_tokens", len)
    result = await generation._generate_phase2_stream(
        current=dispatch.current, mgr=_manager(), proactive_sid="s", character_name="Yui",
        messages=[], make_llm=dispatch.wrap(AsyncMock(return_value=client())),
        phase2_use_vision=False, phase2_disable_thinking=True, conversation_model="synthetic",
        expects_source_tag=True, proactive_lang="en", master_name="Local", human_text="test", screenshot_b64=None,
    )
    if preempt:
        release.assert_not_awaited()
        assert result.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    else:
        assert result.result is None and result.response_text == "Hello! Again."
    row = pool.snapshot()["proactive"]
    assert row["active"] == 0 and row["attempts"] == row["usage_reports"] == 1
    assert (row["input_tokens"], row["output_tokens"], row["cached_tokens"]) == (5, 1 if preempt else 3, 2)


@pytest.mark.asyncio
@pytest.mark.parametrize("expire", [False, True])
async def test_output_guard_rechecks_work_revision_after_preload(pool, monkeypatch, expire):
    mgr = _manager()
    owner = runtime.get_runtime(mgr)
    work = owner.attach("work", SimpleNamespace(
        revision=0, read=lambda: {"mode": "leisure", "initiative": "steady", "quiet": False},
    ))
    opening = Opportunity.capture(mgr)

    async def preload(_name):
        await asyncio.sleep(0)
        if expire:
            work.revision += 1

    corpus = SimpleNamespace(
        apreload=AsyncMock(side_effect=preload),
        score_unanswered_proactive_draft=Mock(return_value=None),
        score_draft=Mock(return_value=(0.0, {})),
    )
    record = Mock()
    release = AsyncMock()
    build = AsyncMock()
    monkeypatch.setattr("memory.anti_repeat.get_anti_repeat_corpus", lambda: corpus)
    monkeypatch.setattr(
        generation, "_find_similar_recent_proactive_chat", Mock(return_value=generation.ProactiveSimilarityMatch()),
    )
    monkeypatch.setattr(generation, "record_anti_repeat_decision", record)
    monkeypatch.setattr(generation, "_release_proactive_turn", release)
    try:
        assert opening.allowed()
        output = await generation._guard_phase2_output(
            current=opening.current, mgr=mgr, proactive_sid="s", character_name="Yui",
            response_text="Draft", full_text="[CHAT] Draft", source_tag="CHAT", active_channels=[],
            selected_music_link=None, selected_meme_link=None, music_content=None, meme_content=None,
            is_playing_music=False, music_cooldown=False, expects_source_tag=True, make_llm=build,
            messages=[], human_text="test", screenshot_b64=None, phase2_use_vision=False,
            phase2_disable_thinking=True, proactive_lang="en", master_name="Local",
        )
        corpus.apreload.assert_awaited_once_with("Yui")
        assert not mgr.state.is_proactive_preempted("s")
        release.assert_not_awaited()
        build.assert_not_awaited()
        record.assert_not_called()
        if expire:
            assert not opening.current()
            assert output.result is not None
            assert output.result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
            corpus.score_unanswered_proactive_draft.assert_not_called()
            corpus.score_draft.assert_not_called()
        else:
            assert opening.current()
            assert output.result is None and output.response_text == "Draft"
            corpus.score_unanswered_proactive_draft.assert_called_once()
            corpus.score_draft.assert_called_once_with("Yui", "Draft")
    finally:
        await owner.aclose()


@pytest.fixture
def reload_role(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = _manager()
    mgr._reload_pending = False
    mgr._reload_generation = 0
    return mgr


@pytest.mark.asyncio
@pytest.mark.parametrize("already_attached", [False, True])
async def test_reload_skips_ordinary_opening_without_legacy_fallback(monkeypatch, reload_role, already_attached):
    mgr = reload_role
    owner = runtime.get_runtime(mgr) if already_attached else None
    mgr._reload_pending = True
    mgr._reload_generation += 1
    monkeypatch.setattr(service, "_should_fetch_activity_snapshot", lambda *_: False)
    monkeypatch.setattr(service, "is_music_refusal_cooldown_active", lambda _: False)
    monkeypatch.setattr(
        service, "_advance_mini_game_invite_entry",
        lambda *_a, **_kw: pytest.fail("a reloading role reached the ordinary proactive path"),
    )
    result = await service.handle_proactive_chat(
        contracts.ProactiveChatCommand(lanlan_name="Yui"),
        config_manager=SimpleNamespace(), session_manager={"Yui": mgr},
        character_data=("Local", "Yui", None, None, None, {}, None, None, None),
        game_route_active_for=lambda _name: False,
        break_config_manager_provider=SimpleNamespace,
        run_mini_game_invite_short_circuit=AsyncMock(),
        push_mini_game_invite_options=AsyncMock(), push_mini_game_invite_resolved=AsyncMock(),
    )
    assert result.body["action"] == "pass"
    assert result.body["reason_code"] == contracts.PROACTIVE_REASON_DELIVERY_PREEMPTED
    assert mgr.state.phase.value == "idle"
    assert runtime.get_runtime(mgr) is None
    mgr._reload_pending = False
    fresh = Opportunity.capture(mgr)
    assert fresh.allowed()
    if owner is not None:
        assert fresh.owner is owner
    await runtime.close_all([mgr])


@pytest.mark.parametrize("observe", [False, True])
def test_reload_expires_an_opening_even_without_polling(reload_role, observe):
    mgr = reload_role
    before = Opportunity.capture(mgr)
    assert before.allowed()
    mgr._reload_pending = True
    mgr._reload_generation += 1
    if observe:
        assert runtime.get_runtime(mgr) is None
        assert not before.current()
    mgr._reload_pending = False
    after = Opportunity.capture(mgr)
    assert after is not None and after.owner is before.owner and after.allowed()
    assert not before.current() and not before.allowed()


@pytest.mark.parametrize("reason", ["shutdown", "replace", "uid"])
def test_reload_cannot_revive_an_expired_role(reload_role, reason):
    mgr = reload_role
    before = Opportunity.capture(mgr)
    mgr._reload_pending = True
    mgr._reload_generation += 1
    if reason == "shutdown":
        mgr._manager_shutdown = True
    elif reason == "replace":
        runtime.retire(mgr)
        assert Opportunity.capture(_manager()).owner is not before.owner
    else:
        mgr.character_basic_config["Yui"]["_reserved"]["character_uid"] = "c" * 32
    mgr._reload_pending = False
    assert not before.current() and runtime.get_runtime(mgr) is None
    assert before.owner.closed


@pytest.mark.asyncio
async def test_two_reloads_expire_only_the_reloading_roles_openings(reload_role):
    mgr, peer = reload_role, _manager("B", "b")
    opening, other = Opportunity.capture(mgr), Opportunity.capture(peer)
    owner = opening.owner

    def assert_peer_live():
        assert runtime.get_runtime(peer) is other.owner
        assert other.current() and other.allowed()

    try:
        assert owner.kernel.role_id != other.owner.kernel.role_id
        assert opening.allowed()
        assert_peer_live()
        expired = []
        for poll_during_reload in (True, False):
            expired.append(opening)
            mgr._reload_pending = True
            mgr._reload_generation += 1
            if poll_during_reload:
                assert runtime.get_runtime(mgr) is None
                assert not opening.current()
            # On the second pass only the other role is observed until recovery.
            assert_peer_live()
            mgr._reload_pending = False
            assert runtime.get_runtime(mgr) is owner
            opening = Opportunity.capture(mgr)
            assert opening.owner is owner and opening.allowed()
            assert all(not old.current() and not old.allowed() for old in expired)
            assert_peer_live()
    finally:
        await runtime.close_all([mgr, peer])


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["replace", "end", "reload", "first-start"])
async def test_session_change_expires_only_its_opening_and_unread_facts(reload_role, change):
    mgr, peer = reload_role, _manager("B", "b")
    first = object()
    mgr.session = None if change == "first-start" else first
    peer.session = object()
    opening, other = Opportunity.capture(mgr), Opportunity.capture(peer)
    owner = opening.owner
    revision = owner.input_revision
    try:
        assert opening.allowed() and other.allowed()
        if change == "first-start":
            # An idle opening may create its first session, then belongs to it.
            mgr.session = first
            assert opening.allowed()
        for role in (owner, other.owner):
            expression.register(role, "local", lambda turn: lambda: turn.text)

        unread = expression.begin(owner, "old", "text")
        peer_fact = expression.begin(other.owner, "peer", "text")
        assert unread is not None and peer_fact is not None
        if change == "reload":
            # No reads while pending. The manager and session both survive.
            mgr._reload_pending = True
            mgr._reload_generation += 1
            mgr._reload_pending = False
        else:
            mgr.session = None if change == "end" else object()

        assert runtime.get_runtime(mgr) is owner and owner.input_revision == revision
        assert unread() is None
        current_after_change = opening.current()
        allowed_after_change = opening.allowed()
        # Reusing the old object must not revive anything already invalidated.
        mgr.session = first
        assert unread() is None
        assert not current_after_change and not allowed_after_change
        assert not opening.current() and not opening.allowed()
        assert Opportunity.capture(mgr).allowed()
        fresh = expression.begin(owner, "new", "text")
        assert fresh is not None and fresh() == "new"
        assert runtime.get_runtime(peer) is other.owner and other.allowed()
        assert peer_fact() == "peer"
    finally:
        await runtime.close_all([mgr, peer])


@pytest.mark.asyncio
@pytest.mark.parametrize("line, mode", [
    ("陪我玩游戏吧", "game"), ("陪我看视频吧", "game"), ("一起工作吧", "work"),
])
@pytest.mark.parametrize("explicit", [False, True])
async def test_asking_for_company_does_not_silence_openings_for_good(pool, monkeypatch, line, mode, explicit):
    """Nothing ends "play with me", and a real game already holds openings back."""
    from main_logic.role_runtime import install_work

    if not explicit:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    mgr = _manager()
    owner = runtime.get_runtime(mgr)
    install_work.install(owner)
    try:
        runtime.interrupt(mgr)
        expression.begin(owner, line, "text")
        desk = owner.component("work")
        assert desk.mode == mode
        opening = Opportunity.capture(mgr)
        assert opening.current()
        if mode == "game" and not explicit:
            opening.admit_candidate()
            desk.control("feedback", ("less", None, None))
            with pytest.raises(DispatchSkipped):
                Opportunity.capture(mgr).admit_candidate()
        else:
            with pytest.raises(DispatchSkipped):
                opening.admit_candidate()
    finally:
        await owner.aclose()
