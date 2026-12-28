"""Offline timing and model isolation for the opt-in OpenAI Live transport."""

import asyncio
from unittest.mock import AsyncMock

import pytest

from tests.support.loop_waits import wait_until
from tests.unit.test_voice_live_sessions import caption, delegation, open_client


async def _pcm(client, count, *, loud):
    for _ in range(count):
        await client.stream_audio((b"\x00\x10" if loud else b"\0\0") * 1600)


@pytest.mark.asyncio
async def test_delayed_captions_belong_to_one_voiced_interval(monkeypatch):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        clock = [0.0]
        live.dialogue.clock = lambda: clock[0]
        await _pcm(client, 30, loud=True)
        await _pcm(client, 18, loud=False)
        client._last_local_loud_time = 0
        client.on_live_delegation = AsyncMock(return_value=None)
        for i, word in enumerate(("给我设", "一个", "十五分钟", "的番茄", "钟")):
            await live.handle(caption(word, i * 700))
            clock[0] += 1.1
            if i < 4:
                await live.dialogue.settle()
        await live.handle(delegation(offset=3000))
        await live.handle({"type": "session.output_audio.delta", "delta": "AAA="})
        clock[0] += 1
        await live.dialogue.settle()
        await asyncio.gather(*live.pending)
        client.on_input_transcript.assert_awaited_once_with("给我设一个十五分钟的番茄钟")
        assert client.on_live_delegation.await_args.args[0].transcript == "给我设一个十五分钟的番茄钟"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_real_pause_does_not_merge_bunched_captions(monkeypatch):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8, loud=True)
        await _pcm(client, 14, loud=False)
        client._last_local_loud_time = 0
        await live.handle(caption("等一下", 300))
        await live.handle(caption("继续吧", 2500))
        await live.dialogue.commit_input()
        assert [c.args[0] for c in client.on_input_transcript.await_args_list] == ["等一下", "继续吧"]
    finally:
        await client.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("signal", ["before", "during", "after", "missing"])
async def test_one_native_decision_per_admitted_utterance(monkeypatch, signal):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    entered, finish = asyncio.Event(), asyncio.Event()

    async def classify(text):
        entered.set()
        await finish.wait()
        return "state"

    client.on_live_intent = AsyncMock(side_effect=classify)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("current fact"))
    try:
        await live.handle(caption("how much"))
        if signal == "before":
            await live.handle(delegation("first", 250))
        await live.handle(caption(" time?", 150))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        if signal == "during":
            await live.handle(delegation("first", 250))
            await live.handle(delegation("second", 250))
        await asyncio.wait_for(client.stream_audio(b"\0\0" * 1600), 1)
        finish.set()
        await asyncio.gather(*live.pending)
        if signal == "after":
            await live.handle(delegation("first", 250))
            await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once_with("how much time?")
        client.on_live_delegation.assert_awaited_once()
        replies = [e for e in sock.sent if e["type"] == "session.thinking.append"]
        assert len(replies) == 1
        assert replies[0]["content"] == "current fact"
        if signal in ("before", "during"):
            assert replies[0]["delegation_id"] == "first"
        assert not any(e["type"] == "session.commentary.append" for e in sock.sent)
    finally:
        finish.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["state", "interrupt", "empty", "chat"])
async def test_silent_judgment_holds_standby_only_for_a_sent_current_result(monkeypatch, outcome):
    from types import SimpleNamespace
    from unittest.mock import Mock

    from main_logic.core import live_activation
    from main_logic.omni_realtime_client import _responses
    from main_logic.omni_realtime_client._live_dialogue import LiveResult
    from main_logic.voice_input.activation import ActivationState

    now = 10.0
    clock = Mock(wraps=_responses.time)
    clock.monotonic = lambda: now
    monkeypatch.setattr(_responses, "time", clock)
    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="chat" if outcome == "chat" else "state")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("" if outcome == "empty" else "time left"))
    try:
        await live.handle(caption("how much time?"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        assert not live.pending
        sent = [e for e in sock.sent if e["type"] == "session.thinking.append"]
        assert len(sent) == int(outcome in ("state", "interrupt"))
        if outcome == "interrupt":
            live.dialogue.interrupt()

        runtime = SimpleNamespace(
            state=ActivationState.WAITING, output_inflight=False, pending_output_bytes=0
        )
        host = SimpleNamespace(
            session=client,
            _voice_session_activation_runtime=runtime,
            _capture_voice_session_activation_generation=lambda: 1,
            _core_voice_session_swap_lock=asyncio.Lock(),
        )
        deadline = now + client._ai_recent_activity_window

        async def advance(_delay):
            nonlocal now
            assert now < deadline
            now = deadline

        scheduler = Mock(wraps=asyncio)
        scheduler.sleep = advance
        monkeypatch.setattr(live_activation, "asyncio", scheduler)
        await live_activation.park_live(host, client, 1, runtime, client._connection_generation)
        assert client.waiting_for_voice_activation
        assert now == (deadline if outcome == "state" else 10.0)
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_kind", ["rejected", "correction", "interrupt", "close"])
async def test_stale_or_rejected_input_never_contributes_a_decision(monkeypatch, exit_kind):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    entered, finish = asyncio.Event(), asyncio.Event()

    async def classify(text):
        entered.set()
        await finish.wait()
        return "task"

    client.on_input_transcript = AsyncMock(return_value=exit_kind != "rejected")
    client.on_live_intent = AsyncMock(side_effect=classify)
    try:
        await live.handle(caption("first"))
        await live.dialogue.commit_input()
        if exit_kind == "rejected":
            await asyncio.sleep(0)
            client.on_live_intent.assert_not_called()
        else:
            await asyncio.wait_for(entered.wait(), 1)
            if exit_kind == "correction":
                await live.handle(caption("cancel", 700))
            elif exit_kind == "interrupt":
                live.dialogue.interrupt()
            else:
                await client.close()
        finish.set()
        await asyncio.gather(*live.pending, return_exceptions=True)
        assert all(e["type"] in {"session.start", "session.close"} for e in sock.sent)
    finally:
        finish.set()
        await client.close()

def _bootstrap(provider, model, url):
    from unittest.mock import Mock
    from main_logic.core.client_bootstrap import ClientBootstrapCoordinator
    from main_logic.omni_realtime_client import OmniRealtimeClient

    host = Mock(core_api_type=provider, lanlan_name="synthetic", _role_runtime=None)
    host._resolve_realtime_voice.return_value = None
    host._is_livestream_active.return_value = False
    host._voice_proactive_inject_lock = asyncio.Lock()
    host.handle_input_transcript = AsyncMock(return_value=True)
    host._reload_pending = False
    host._user_turn_serial = 1
    client = ClientBootstrapCoordinator(host).create_realtime_client(
        OmniRealtimeClient,
        realtime_config={"model": model, "base_url": url, "api_key": "synthetic"},
        tool_definitions=[],
        noise_reduction_enabled=False,
    )
    host.session = client
    return host, client


@pytest.mark.asyncio
@pytest.mark.parametrize("provider,model,url,flag", [
    ("free", "free-model", "wss://www.lanlan.tech/core", False),
    ("free", "free-model", "wss://www.lanlan.app/core", True),
    ("openai", "gpt-realtime-2.1", "wss://api.openai.com/v1/realtime", False),
    ("step", "step-audio-2", "wss://api.stepfun.com/v1/realtime", True),
])
async def test_normal_voice_has_no_live_decision_or_extra_frames(monkeypatch, provider, model, url, flag):
    import json
    from utils import decision_client

    monkeypatch.setenv("NEKO_OPENAI_LIVE", "1" if flag else "0")
    judge = AsyncMock(side_effect=AssertionError("unrelated voice route"))
    monkeypatch.setattr(decision_client, "ask_site_questions", judge)
    sock = AsyncMock()
    connect = AsyncMock(return_value=sock)
    monkeypatch.setattr("websockets.connect", connect)
    host, client = _bootstrap(provider, model, url)
    try:
        assert client._is_openai_live is False
        assert getattr(client, "on_live_intent", None) is None
        assert client.on_live_delegation is None
        assert client.model == model
        await client.connect("synthetic persona")
        await client.stream_audio(b"\x00\x10" * 1600)
        await client._deliver_input_transcript("test")
        await asyncio.sleep(0)
        connect.assert_awaited_once()
        host.handle_input_transcript.assert_awaited_once()
        judge.assert_not_called()
        frames = [json.loads(c.args[0]) for c in sock.send.await_args_list]
        assert [e["type"] for e in frames] == ["session.update", "input_audio_buffer.append"]
        assert frames[0]["session"]["instructions"] == "synthetic persona"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["task", "chat", "clarify", "unavailable", "replaced", "reload"])
async def test_host_uses_only_native_decision_slot_and_never_executes(monkeypatch, route):
    from types import SimpleNamespace
    from tests.unit.test_voice_live_sessions import Socket
    from utils import decision_client
    from utils import config_manager

    sock = Socket()
    monkeypatch.setenv("NEKO_OPENAI_LIVE", "1")
    monkeypatch.setattr("websockets.connect", AsyncMock(return_value=sock))
    host, client = _bootstrap("openai", "gpt-live-1.2", "wss://api.openai.com/v1/realtime")
    model = "chat-model" if route == "unavailable" else "gpt-6-luna"
    resolve = AsyncMock(return_value={"model": model, "api_protocol": "openai", "api_key": "synthetic"})
    manager = SimpleNamespace(aget_model_api_config=resolve)
    monkeypatch.setattr(config_manager, "get_config_manager", lambda **_: manager)

    async def ask(site, **kwargs):
        assert kwargs["chat_config"] is None and kwargs["rehost"] is False
        assert kwargs["state"] == "current utterance"
        assert list(kwargs["questions"]) == ["route"]
        if route == "replaced":
            host.session = object()
        if route == "reload":
            host._reload_pending = True
        return {"route": SimpleNamespace(value=route if route in ("task", "chat", "clarify") else "task")}

    judge = AsyncMock(side_effect=ask)
    monkeypatch.setattr(decision_client, "ask_site_questions", judge)
    try:
        await client.connect("synthetic persona")
        live = client.ws
        await live.handle(caption("current utterance"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        resolve.assert_awaited_once_with("decision")
        assert judge.await_count == (0 if route == "unavailable" else 1)
        if route in ("task", "clarify"):
            assert [e["type"] for e in sock.sent] == ["session.start", "session.thinking.append"]
            assert '"action_confirmed":false' in sock.sent[-1]["content"]
            assert client.live_reply_pending(stalled=True)
        else:
            assert len(sock.sent) == 1
        host._make_tool_call_handler.assert_not_called()
    finally:
        await client.close()

@pytest.mark.asyncio
async def test_slow_but_advancing_audio_is_not_a_stall(monkeypatch):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        clock = [0.0]
        live.dialogue.clock = lambda: clock[0]
        await _pcm(client, 40, loud=True)
        await _pcm(client, 15, loud=False)
        client._last_local_loud_time = 0
        await live.dialogue.audio(bytes(48000 * 3))
        await live.handle(caption("part", 3000))
        for _ in range(4):
            clock[0] += 0.81
            await live.dialogue.audio(bytes(4800))
            await live.dialogue.settle()
        client.on_input_transcript.assert_not_called()
        await live.handle(caption(" two", 4000))
        clock[0] += 6
        await live.dialogue.settle()
        client.on_input_transcript.assert_awaited_once_with("part two")
    finally:
        await client.close()

@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["before_caption", "after_caption", "early_in_speech"])
async def test_live_signal_can_expedite_only_a_complete_quiet_input(monkeypatch, when):
    client, _ = await open_client(monkeypatch)
    try:
        live = client.ws
        clock = [10.0]
        live.dialogue.clock = lambda: clock[0]
        client.on_live_intent = AsyncMock(return_value="chat")
        client.on_live_delegation = AsyncMock()
        await _pcm(client, 20, loud=True)
        await _pcm(client, 11, loud=False)
        client._last_local_loud_time = 0
        await live.handle(caption("start", 0))
        if when == "early_in_speech":
            await live.handle(delegation("premature", 100))
            assert live.dialogue.input_deadline > clock[0]
            await live.dialogue.settle()
            client.on_input_transcript.assert_not_called()
        if when == "before_caption":
            await live.handle(delegation("real", 2200))
        await live.handle(caption(" end", 2100))
        if when != "before_caption":
            await live.handle(delegation("real", 2200))
        assert live.dialogue.input_deadline <= clock[0]
        await live.dialogue.settle()
        await asyncio.gather(*live.pending)
        client.on_input_transcript.assert_awaited_once_with("start end")
        client.on_live_intent.assert_awaited_once_with("start end")
        # Chat suppresses speculation only; a real lookup remains independent.
        client.on_live_delegation.assert_awaited_once()
        assert client.on_live_delegation.await_args.args[0].request_id == "real"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_next_microphone_onset_during_update_lock_discards_earlier_result(monkeypatch):
    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="task")
    try:
        async with live.updates.lock:
            await live.handle(caption("previous task"))
            await live.dialogue.commit_input()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            client.on_live_intent.assert_awaited_once()
            # PCM marks the onset before it waits on this same lock.
            sending = asyncio.create_task(client.stream_audio(b"\x00\x10" * 1600))
            await asyncio.sleep(0)
            assert not sending.done()
        await asyncio.wait_for(sending, 1)
        await asyncio.gather(*live.pending)
        assert all(e["type"] != "session.thinking.append" for e in sock.sent)
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_no_config_retains_the_original_live_fact_lookup(monkeypatch):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value=None)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("original"))
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        assert len(sock.sent) == 1
        await live.handle(delegation("one"))
        await live.handle(delegation("two"))
        await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once()
        client.on_live_delegation.assert_awaited_once()
        assert sock.sent[-1]["content"] == "original"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("delegated", [False, True])
async def test_late_caption_cannot_judge_a_superseded_microphone_burst(monkeypatch, delegated):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="task")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("old fact"))
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8, loud=True)
        await live.handle(caption("first", 300))
        if delegated:
            await live.handle(delegation("old", 400))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        assert live.dialogue.committed_sequence < client._voice_handoff_input_sequence
        client.on_live_intent.assert_not_called()
        client.on_live_delegation.assert_not_called()
        assert not client.live_reply_pending()
        assert not any(e["type"] == "session.thinking.append" for e in sock.sent)

        await live.handle(caption("second", 2500))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once_with("second")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["commit", "interrupt", "silent", "stalled"])
@pytest.mark.usefixtures("wall_clock_timeouts")  # The moved clock ends the wait.
async def test_early_delegation_during_media_wait_without_native_decisions(monkeypatch, outcome):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value=None)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("current fact"))
    try:
        await _pcm(client, 10, loud=True)
        await _pcm(client, 12, loud=False)
        client._last_local_loud_time = 0
        loop = asyncio.get_running_loop()
        start = loop.time()
        now = 0.0
        live.dialogue.clock = lambda: now
        monkeypatch.setattr(loop, "time", lambda: start + now)
        await live.handle(delegation("early", 100))
        await asyncio.sleep(0)
        if outcome != "silent":
            now = 3.0
            await live.handle(caption("question"))
            now = 3.9
            await live.dialogue.settle()
            client.on_input_transcript.assert_not_called()

        async def drain():
            # Run due timers, wake the waiter and drain its done callback.
            for _ in range(5):
                await asyncio.sleep(0)

        now = 5.1
        await drain()
        assert bool(live.pending) == (outcome != "silent")
        client.on_live_delegation.assert_not_called()
        if outcome != "commit":
            if outcome == "interrupt":
                live.dialogue.interrupt()
            elif outcome == "stalled":
                now = 9.1
            await drain()
            assert not live.pending
            client.on_live_delegation.assert_not_called()
            client.on_live_intent.assert_not_called()
            return
        now = 5.9
        await live.dialogue.settle()
        await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once_with("question")
        client.on_live_delegation.assert_awaited_once()
        assert sock.sent[-1]["delegation_id"] == "early"
        assert sock.sent[-1]["content"] == "current fact"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("changed", [False, True])
async def test_bunched_live_captions_keep_their_audio_routes(monkeypatch, changed):
    client, _ = await open_client(monkeypatch)
    first = ("game", "1", "a")
    second = ("game", "2", "b") if changed else first
    route = first
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = second
        await _pcm(client, 8, loud=True)
        route = ("game", "3", "not-the-audio-source")
        await client.ws.handle(caption("first", 300))
        await client.ws.handle(caption("second", 2500))
        await client.ws.dialogue.commit_input()
        calls = client.on_input_transcript_with_route.await_args_list
        assert [(c.args[0], c.kwargs["source_game_route_identity"]) for c in calls] == [
            ("first", first), ("second", second)
        ]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("replacement", [False, True])
async def test_split_caption_does_not_restore_input_after_stop_or_replacement(monkeypatch, replacement):
    from tests.unit.test_voice_live_sessions import _live_receipt

    client, sock = await open_client(monkeypatch)
    live = client.ws

    async def supersede(_):
        if replacement:
            await live.typed_input("replacement")
        else:
            await client.cancel_response()
        return True

    client.on_input_transcript = AsyncMock(side_effect=supersede)
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8, loud=True)
        await live.handle(caption("first", 300))
        await live.handle(caption("stale", 2500))
        assert not live.dialogue.user.parts
        if replacement:
            await live.handle(_live_receipt(sock.sent[-1], 3000))
            assert live.dialogue.input_ready.is_set()
            assert live.dialogue.delegation_text(3000) == "replacement"
        else:
            assert live.dialogue.muted
        client.on_input_transcript.assert_awaited_once_with("first")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("pause_frames", [0, 12])
@pytest.mark.parametrize("frames", [1, 8])
async def test_only_sustained_new_speech_supersedes_a_current_read(monkeypatch, frames, pause_frames):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    entered, release = asyncio.Event(), asyncio.Event()

    async def judge(_):
        entered.set()
        await release.wait()
        return "state"

    client.on_live_intent = judge
    client.on_live_delegation = AsyncMock(return_value=LiveResult("time left"))
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, pause_frames, loud=False)
        await live.handle(caption("first", 300))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        await _pcm(client, frames, loud=True)
        release.set()
        await asyncio.gather(*live.pending)
        assert client.on_live_delegation.await_count == int(frames == 1)
        assert sum(e["type"] == "session.thinking.append" for e in sock.sent) == int(frames == 1)
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["chat", "task", "clarify", "state"])
async def test_explicit_lookup_does_not_wait_for_or_get_vetoed_by_prediction(monkeypatch, route):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    release = asyncio.Event()

    async def judge(_):
        await release.wait()
        return route

    client.on_live_intent = AsyncMock(side_effect=judge)
    client.on_live_delegation = AsyncMock(return_value=LiveResult("ready"))
    try:
        await live.handle(delegation("asked"))
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*(task for task in live.pending if task is not live._judging))
        assert sock.sent[-1].get("delegation_id") == "asked"
        assert sock.sent[-1]["content"] == "ready"
        release.set()
        await asyncio.gather(*live.pending)
        client.on_live_delegation.assert_awaited_once()
        client.on_live_intent.assert_awaited_once()
        assert sum(e.get("content") == "ready" for e in sock.sent) == 1
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", ["chat", "state", "task", "clarify"])
async def test_later_delegation_can_read_after_an_empty_prediction_or_status(monkeypatch, route):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value=route)
    client.on_live_delegation = AsyncMock(return_value=None)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_live_delegation.return_value = LiveResult("now ready")
        await live.handle(delegation("late"))
        await asyncio.gather(*live.pending)
        assert sock.sent[-1].get("delegation_id") == "late"
        assert sock.sent[-1]["content"] == "now ready"
        client.on_live_intent.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("result", ["ready", "empty", "unsent"])
async def test_explicit_id_can_join_an_inflight_read_or_retry_an_unsent_fact(monkeypatch, result):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    entered, release = asyncio.Event(), asyncio.Event()

    async def lookup(request):
        if not request.request_id:
            entered.set()
            await release.wait()
            if result == "empty":
                return None
            if result == "unsent":
                return LiveResult("")
        return LiveResult("fact")

    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(side_effect=lookup)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(entered.wait(), 1)
        await live.handle(delegation("joined"))
        await wait_until(lambda: live.judgment.request is not None, 1, poll=0)
        release.set()
        await asyncio.gather(*live.pending)
        frames = [e for e in sock.sent if e["type"] == "session.thinking.append"]
        assert [(e["content"], e["delegation_id"]) for e in frames] == [("fact", "joined")]
        assert client.on_live_delegation.await_count == (1 if result == "ready" else 2)
        client.on_live_intent.assert_awaited_once()
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("when", ["settling", "admission", "lookup"])
async def test_sustained_continuation_while_admitting_or_reading_never_sends_a_stale_fact(monkeypatch, when):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    now = 0.0
    live.dialogue.clock = lambda: now

    async def admit(_):
        if when == "admission":
            await _pcm(client, 8, loud=True)
        return True

    async def read(_):
        if when == "lookup":
            await _pcm(client, 8, loud=True)
        return LiveResult("old fact")

    client.on_input_transcript = AsyncMock(side_effect=admit)
    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(side_effect=read)
    try:
        await _pcm(client, 8, loud=True)
        await live.handle(caption("first", 300))
        await live.handle(delegation("old", 400))
        if when == "settling":
            await _pcm(client, 8, loud=True)
        now = 5.0
        await live.dialogue.settle()
        await asyncio.gather(*live.pending)
        assert len(live.dialogue.timeline.spans) == 1
        client.on_input_transcript.assert_awaited_once_with("first")
        assert client.on_live_delegation.await_count == int(when == "lookup")
        assert not any(e["type"] == "session.thinking.append" for e in sock.sent)
        assert not client.live_reply_pending()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_later_delegation_waits_across_an_intermediate_commit(monkeypatch):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="chat")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("second fact"))
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8, loud=True)
        await live.handle(caption("first", 300))
        await live.handle(delegation("second-id", 2600))
        await asyncio.sleep(0)
        await live.handle(caption("second", 2500))
        for _ in range(4):
            await asyncio.sleep(0)
        client.on_live_delegation.assert_not_called()
        await live.dialogue.commit_input()
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        client.on_live_delegation.assert_awaited_once()
        assert client.on_live_delegation.await_args.args[0].transcript == "second"
        assert sock.sent[-1]["delegation_id"] == "second-id"
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_delegation_rechecks_after_transient_microphone_write(monkeypatch):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_delegation = AsyncMock(return_value=LiveResult("answer"))
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        async with live.updates.lock:
            sending = asyncio.create_task(_pcm(client, 1, loud=True))
            await asyncio.sleep(0)
            await live.handle(delegation("later", 250))
            await asyncio.sleep(0)
            client.on_live_delegation.assert_not_called()
        await sending
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        client.on_live_delegation.assert_awaited_once()
        assert sock.sent[-1]["delegation_id"] == "later"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("rejected", [False, True])
async def test_written_fact_is_deduplicated_unless_explicitly_rejected(monkeypatch, rejected):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("first fact"))
    sent, release = asyncio.Event(), asyncio.Event()
    send = live.send

    async def pause_write(kind, **kwargs):
        await send(kind, **kwargs)
        if kind == "session.thinking.append":
            sent.set()
            await release.wait()

    monkeypatch.setattr(live, "send", pause_write)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.wait_for(sent.wait(), 1)
        event_id = sock.sent[-1]["event_id"]
        if not rejected:
            sending = asyncio.create_task(_pcm(client, 1, loud=True))
            await asyncio.sleep(0)
        release.set()
        await asyncio.gather(*live.pending)
        if rejected:
            await live.handle({"type": "error", "error": {
                "type": "invalid_request_error", "client_event_id": event_id,
            }})
        else:
            await sending
        client.on_live_delegation.return_value = LiveResult("refreshed")
        await live.handle(delegation("lookup"))
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        writes = [e for e in sock.sent if e["type"] == "session.thinking.append"]
        assert len(writes) == client.on_live_delegation.await_count == 1 + int(rejected)
        if rejected:
            assert writes[-1]["delegation_id"] == "lookup"
            assert writes[-1]["content"] == "refreshed"
        client.on_live_intent.assert_awaited_once()
    finally:
        release.set()
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [None, ("game", "1", "a")])
async def test_shifted_caption_cannot_relabel_prior_audio_for_another_game(monkeypatch, first):
    client, _ = await open_client(monkeypatch)
    route = first
    client.get_input_route_identity = lambda: route
    delivered = []

    async def admit(text, *, source_game_route_identity, **_):
        if source_game_route_identity != route:
            return False
        delivered.append(text)
        return True

    client.on_input_transcript_with_route = admit
    client.on_live_intent = AsyncMock(return_value="chat")
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = ("game", "2", "b")
        await _pcm(client, 8, loud=True)
        await client.ws.handle(caption("delayed first", 2500))
        await client.ws.dialogue.commit_input()
        await asyncio.gather(*client.ws.pending)
        assert not delivered
        client.on_live_intent.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("first", [None, ("game", "1", "a")])
async def test_route_conflict_cannot_be_consumed_by_the_first_late_caption(monkeypatch, first):
    client, _ = await open_client(monkeypatch)
    route = first
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = ("game", "2", "b")
        await _pcm(client, 8, loud=True)
        for offset in (2500, 2700):
            await live.handle(caption("old fragment", offset))
            await live.dialogue.commit_input()
            await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_awaited()
        client.on_live_intent.assert_not_awaited()

        await _pcm(client, 12, loud=False)
        await _pcm(client, 8, loud=True)
        await live.handle(caption("new question", 4600))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_awaited_once()
        assert client.on_input_transcript_with_route.await_args.kwargs["source_game_route_identity"] == route
        client.on_live_intent.assert_awaited_once_with("new question")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("outcome", ["reject", "accept", "interrupt", "expire"])
async def test_delegation_between_silent_write_and_receipt(monkeypatch, outcome):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult
    from tests.unit.test_voice_live_sessions import _live_receipt

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("pre-read"))
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        sent = sock.sent[-1]
        assert sent["content"] == "pre-read"
        await live.handle(delegation("requested"))
        await asyncio.gather(*live.pending)
        client.on_live_delegation.assert_awaited_once()
        client.on_live_delegation.return_value = LiveResult("updated")
        if outcome == "interrupt":
            live.dialogue.interrupt()
        if outcome == "expire":
            loop = asyncio.get_running_loop()
            later = loop.time() + 6
            monkeypatch.setattr(loop, "time", lambda: later)
        error = {"type": "error", "error": {
            "type": "invalid_request_error", "client_event_id": sent["event_id"],
        }}
        await live.handle(_live_receipt(sent, 200) if outcome == "accept" else error)
        await asyncio.gather(*live.pending)
        if outcome == "reject":
            assert sock.sent[-1]["delegation_id"] == "requested"
            assert sock.sent[-1]["content"] == "updated"
            error["error"]["client_event_id"] = sock.sent[-1]["event_id"]
            await live.handle(error)
            await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once()
        assert client.on_live_delegation.await_count == 1 + int(outcome == "reject")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("route", [None, ("game", "1", "a")])
async def test_late_pieces_of_a_verified_span_keep_the_recorded_route(monkeypatch, route):
    client, _ = await open_client(monkeypatch)
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    try:
        await _pcm(client, 10, loud=True)
        for offset in (100, 600):
            await client.ws.handle(caption("part", offset))
            await client.ws.dialogue.commit_input()
        calls = client.on_input_transcript_with_route.await_args_list
        assert [c.kwargs["source_game_route_identity"] for c in calls] == [route, route]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["extended", "late_piece"])
async def test_verified_recording_keeps_its_source_across_timeline_changes(monkeypatch, case):
    client, _ = await open_client(monkeypatch)
    route = ("game", "1", "a")
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    live = client.ws
    entered, resume = asyncio.Event(), asyncio.Event()
    send = live.send
    writing = None

    async def hold_write(kind, **kwargs):
        if kind == "session.input_audio.append":
            entered.set()
            await resume.wait()
        await send(kind, **kwargs)

    async def piece(text, offset):
        await live.handle(caption(text, offset))
        await live.dialogue.commit_input()

    try:
        await _pcm(client, 8, loud=True)
        expected = ["first"]
        if case == "extended":
            # The ingress snapshot exists, but the final PCM frame is still in flight.
            monkeypatch.setattr(live, "send", hold_write)
            writing = asyncio.create_task(_pcm(client, 1, loud=True))
            await asyncio.wait_for(entered.wait(), 1)
            await piece("first", 100)
            resume.set()
            await writing
        else:
            await piece("first", 100)
            await _pcm(client, 16, loud=False)
            await _pcm(client, 8, loud=True)
            await piece("second", 2500)
            expected.append("second")
        await piece("tail", 500)
        expected.append("tail")
        calls = client.on_input_transcript_with_route.await_args_list
        assert [(c.args[0], c.kwargs["source_game_route_identity"]) for c in calls] == [
            (text, route) for text in expected
        ]
    finally:
        resume.set()
        if writing:
            await writing
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["noise", "during_read", "speech", "interrupt", "expired"])
@pytest.mark.usefixtures("wall_clock_timeouts")  # The moved clock closes the window.
async def test_resumed_lookup_keeps_its_result_while_pcm_is_queued(monkeypatch, case):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    entered, finish_read = asyncio.Event(), asyncio.Event()

    async def lookup(request):
        if request.request_id:
            entered.set()
            if case == "during_read":
                await finish_read.wait()
        return LiveResult("fact")

    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(side_effect=lookup)
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        event_id = sock.sent[-1]["event_id"]
        await live.handle(delegation("original"))
        await asyncio.gather(*live.pending)

        # A quiet upload owns the lock. A new frame is registered after the
        # recovery starts, but before it can put the fact on the wire.
        async with live.updates.lock:
            await live.handle({"type": "error", "error": {
                "type": "invalid_request_error", "client_event_id": event_id,
            }})
            await asyncio.wait_for(entered.wait(), 1)
            samples = 12000 if case == "speech" else 1600
            sending = asyncio.create_task(client.stream_audio(b"\x00\x10" * samples))
            await asyncio.sleep(0)
            assert not sending.done()
            finish_read.set()
            await asyncio.sleep(0)
            if case == "interrupt":
                live.dialogue.interrupt()
            if case == "expired":
                loop = asyncio.get_running_loop()
                clock = loop.time
                monkeypatch.setattr(loop, "time", lambda: clock() + 6)
            recovering = tuple(live.pending)
        results = await asyncio.gather(sending, *recovering, return_exceptions=True)
        for result in results:
            if case == "expired" and isinstance(result, TimeoutError):
                continue
            if isinstance(result, BaseException):
                raise result
        ids = [e["delegation_id"] for e in sock.sent if e.get("delegation_id")]
        assert ids == (["original"] if case in ("noise", "during_read") else [])
        client.on_live_intent.assert_awaited_once()
        assert client.on_live_delegation.await_count == 2
    finally:
        finish_read.set()
        await client.close()


@pytest.mark.asyncio
async def test_resumed_lookup_never_replays_a_partial_write(monkeypatch):
    from main_logic.omni_realtime_client import _live_updates
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(side_effect=[LiveResult("first"), LiveResult("x" * 600)])
    monkeypatch.setattr(_live_updates, "count_tokens", len)
    send = live.send
    sending = None

    async def interrupt_between_parts(kind, **kwargs):
        nonlocal sending
        await send(kind, **kwargs)
        if kwargs.get("delegation_id") == "original" and sending is None:
            sending = asyncio.create_task(_pcm(client, 1, loud=True))
            await asyncio.sleep(0)

    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        event_id = sock.sent[-1]["event_id"]
        await live.handle(delegation("original"))
        await asyncio.gather(*live.pending)
        monkeypatch.setattr(live, "send", interrupt_between_parts)
        await live.handle({"type": "error", "error": {
            "type": "invalid_request_error", "client_event_id": event_id,
        }})
        await asyncio.wait_for(asyncio.gather(*live.pending), 1)
        assert sending is not None
        await sending
        parts = [e["content"] for e in sock.sent if e.get("delegation_id") == "original"]
        assert parts == ["x" * _live_updates.MAX_UPDATE_TOKENS]
        assert client.on_live_delegation.await_count == 2
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["later_request", "noise", "interrupted", "expired"])
@pytest.mark.usefixtures("wall_clock_timeouts")  # The moved clock closes the window.
async def test_pre_read_rejection_resumes_only_a_live_request_in_its_original_window(monkeypatch, case):
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    client, sock = await open_client(monkeypatch)
    live = client.ws
    client.on_live_intent = AsyncMock(return_value="state")
    client.on_live_delegation = AsyncMock(return_value=LiveResult("fact"))
    try:
        await live.handle(caption("question"))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        rejection = {"type": "error", "error": {
            "type": "invalid_request_error", "client_event_id": sock.sent[-1]["event_id"],
        }}
        loop = asyncio.get_running_loop()
        start = loop.time()
        now = 0.0
        monkeypatch.setattr(loop, "time", lambda: start + now)
        await live.handle(delegation("one"))
        await asyncio.gather(*live.pending)
        if case == "later_request":
            now = 4.0
            await live.handle(delegation("two"))
            await asyncio.gather(*live.pending)
            now = 5.1
            await live.handle(rejection)
        else:
            async with live.updates.lock:
                sending = asyncio.create_task(_pcm(client, 1, loud=True))
                await asyncio.sleep(0)
                assert not sending.done()
                await live.handle(rejection)
                await asyncio.sleep(0)
                client.on_live_delegation.assert_awaited_once()
                if case == "interrupted":
                    live.dialogue.interrupt()
                if case == "expired":
                    now = 5.1
            await sending
        outcomes = await asyncio.gather(*live.pending, return_exceptions=True)
        assert all(
            result is None or (case == "expired" and isinstance(result, TimeoutError))
            for result in outcomes
        )
        expected = {"later_request": ["two"], "noise": ["one"]}.get(case, [])
        assert [e["delegation_id"] for e in sock.sent if e.get("delegation_id")] == expected
        client.on_live_intent.assert_awaited_once()
        assert client.on_live_delegation.await_count == 1 + len(expected)
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("successor", [None, ("game", "2", "b")])
async def test_disputed_audio_cannot_recover_by_silence_or_unmatched_caption(monkeypatch, successor):
    client, _ = await open_client(monkeypatch)
    route = ("game", "1", "a")
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = successor
        await _pcm(client, 8, loud=True)
        await live.handle(caption("shifted", 2500))
        await live.dialogue.commit_input()
        if successor is not None:
            await _pcm(client, 1, loud=False)
        await live.handle(caption("out of range", 3300))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_called()
        client.on_live_intent.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_drop_prior_tail_without_invalidating_next_game(monkeypatch):
    client, _ = await open_client(monkeypatch)
    first, second = ("game", "1", "a"), ("game", "2", "b")
    route = first
    client.get_input_route_identity = lambda: route
    seen = []

    async def accept(text, *, source_game_route_identity, **_):
        seen.append((text, source_game_route_identity))
        return source_game_route_identity == route

    client.on_input_transcript_with_route = accept
    live = client.ws
    try:
        await _pcm(client, 10, loud=True)
        await live.handle(caption("one", 100))
        await live.dialogue.commit_input()
        await _pcm(client, 16, loud=False)
        route = second
        await _pcm(client, 8, loud=True)
        await live.handle(caption("tail", 600))
        await live.dialogue.commit_input()
        # The old proof cannot override newer audio, even before host admission.
        assert live.dialogue.recent.text() == ""
        assert seen == [("one", first)]
        await live.handle(caption("two", 2700))
        await live.dialogue.commit_input()
        assert seen == [("one", first), ("two", second)]
        assert live.dialogue.recent.text() == "two"
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["changed", "noise", "no_game"])
async def test_untranscribed_audio_before_a_caption_is_checked_by_source(monkeypatch, case):
    client, _ = await open_client(monkeypatch)
    first = None if case == "no_game" else ("game", "1", "a")
    route = first
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8 if case == "changed" else 2, loud=True)
        if case == "changed":
            await live.handle(caption("one", 300))
            await live.dialogue.commit_input()
            route = ("game", "2", "b")
        await _pcm(client, 16, loud=False)
        await _pcm(client, 8, loud=True)
        if case != "changed":
            await live.handle(caption("one", 300))
        await live.handle(caption("two", 4900 if case == "changed" else 4300))
        await live.dialogue.commit_input()
        calls = client.on_input_transcript_with_route.await_args_list
        expected = ["one"] if case == "changed" else ["one", "two"]
        assert [(c.args[0], c.kwargs["source_game_route_identity"]) for c in calls] == [
            (text, first) for text in expected
        ]
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("new_route", [None, ("game", "2", "b")])
async def test_unmatched_tail_cannot_borrow_a_fresh_recording_after_conflict(monkeypatch, new_route):
    client, _ = await open_client(monkeypatch)
    route = ("game", "1", "a")
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = new_route
        await _pcm(client, 8, loud=True)
        await live.handle(caption("conflict", 2500))
        await live.dialogue.commit_input()
        await _pcm(client, 12, loud=False)
        await _pcm(client, 8, loud=True)
        await live.handle(caption("old tail in gap", 3500))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_called()
        client.on_live_intent.assert_not_called()

        await live.handle(caption("new question", 4600))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_live_intent.assert_awaited_once_with("new question")
        assert client.on_input_transcript_with_route.await_args.kwargs["source_game_route_identity"] == route
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("pause_frames", [0, 16])
async def test_game_speech_cannot_reuse_a_verified_chat_span_after_exit(monkeypatch, pause_frames):
    client, _ = await open_client(monkeypatch)
    route = None
    client.get_input_route_identity = lambda: route
    recorded = []

    async def accept(text, *, source_game_route_identity, **_):
        if source_game_route_identity != route:
            return False
        recorded.append(text)
        return True

    client.on_input_transcript_with_route = accept
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws

    async def deliver(text, offset):
        await live.handle(caption(text, offset))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)

    try:
        await _pcm(client, 8, loud=True)
        await deliver("ordinary chat", 100)
        await _pcm(client, pause_frames, loud=False)
        route = ("game", "1", "a")
        await _pcm(client, 8, loud=True)
        route = None
        await deliver("game input", 300)
        await deliver("late part", 500)
        if not pause_frames:
            await deliver("same burst", 1100)
        assert recorded == ["ordinary chat"]
        client.on_live_intent.assert_awaited_once_with("ordinary chat")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_game", [False, True])
@pytest.mark.parametrize("loud", [False, True])
async def test_unmatched_tail_keeps_the_only_uploaded_source(monkeypatch, exit_game, loud):
    client, _ = await open_client(monkeypatch)
    game = ("game", "1", "a")
    route = game
    client.get_input_route_identity = lambda: route
    seen = []

    async def accept(text, *, source_game_route_identity, **_):
        seen.append(source_game_route_identity)
        return source_game_route_identity == route

    client.on_input_transcript_with_route = accept
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=loud)
        await live.handle(caption("first", 100))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_live_intent.reset_mock()
        if exit_game:
            route = None
        await live.handle(caption("tail", 900))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        assert seen == [game, game]
        if exit_game:
            client.on_live_intent.assert_not_called()
        else:
            client.on_live_intent.assert_awaited_once_with("tail")
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("loud", [False, True])
async def test_unmatched_caption_cannot_borrow_an_inflight_frame(monkeypatch, loud):
    client, _ = await open_client(monkeypatch)
    route = ("game", "1", "a")
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=loud)
        await live.handle(caption("first", 100))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_live_intent.reset_mock()
        client.on_input_transcript_with_route.reset_mock()
        route = ("game", "2", "b")
        async with live.updates.lock:
            sending = asyncio.create_task(_pcm(client, 1, loud=False))
            await asyncio.sleep(0)
            assert not sending.done()
            await live.handle(caption("late tail", 900))
            await live.dialogue.commit_input()
        await sending
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_called()
        client.on_live_intent.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("return_audio", ["none", "quiet", "new_speech"])
async def test_pending_chat_cannot_bridge_a_game_even_with_quiet_audio(monkeypatch, return_audio):
    client, _ = await open_client(monkeypatch)
    route = None
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = ("game", "1", "a")
        await _pcm(client, 8, loud=return_audio != "new_speech")
        route = None
        if return_audio != "none":
            await _pcm(client, 16, loud=False)
        if return_audio == "new_speech":
            await _pcm(client, 8, loud=True)
        offset = 4900 if return_audio == "new_speech" else 300
        await live.handle(caption("game speech", offset))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_called()
        client.on_live_intent.assert_not_called()
    finally:
        await client.close()


_GAME = ("game", "1", "a")


@pytest.mark.asyncio
@pytest.mark.parametrize("old, new", [(None, _GAME), (_GAME, None), (_GAME, ("game", "2", "b"))])
@pytest.mark.parametrize("case", ["one_noise", "two_noises", "soft_edges"])
async def test_noise_before_a_source_change_does_not_cost_the_next_sentence(monkeypatch, old, new, case):
    client, _ = await open_client(monkeypatch)
    route = old
    client.get_input_route_identity = lambda: route
    receive = client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 1, loud=True)  # A cough or a click, never transcribed.
        frames = 1
        if case == "two_noises":
            await _pcm(client, 9, loud=False)
            await _pcm(client, 1, loud=True)
            frames += 10
        await _pcm(client, 8, loud=False)
        route = new
        await _pcm(client, 10, loud=False)
        begin = (frames + 18) * 100
        await _pcm(client, 24, loud=True)
        await _pcm(client, 9, loud=False)
        first, last = begin + 100, begin + 2200
        if case == "soft_edges":
            # The server hears a quieter onset and tail than the local detector.
            first, last = begin - 200, begin + 2500
        await live.handle(caption("first ", first))
        await live.handle(caption("sentence", last))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        receive.assert_awaited_once()
        assert receive.await_args.args == ("first sentence",)
        assert receive.await_args.kwargs["source_game_route_identity"] == new
        client.on_live_intent.assert_awaited_once_with("first sentence")

        # The noise is settled as well: it owns no later caption.
        await live.handle(caption("late", 0))
        await live.dialogue.commit_input()
        receive.assert_awaited_once()
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("old, new", [(None, _GAME), (_GAME, None)])
@pytest.mark.parametrize("case", ["short", "speech", "near", "early", "queued"])
async def test_an_old_recording_that_could_own_the_caption_still_blocks_it(monkeypatch, old, new, case):
    client, _ = await open_client(monkeypatch)
    route = old
    client.get_input_route_identity = lambda: route
    receive = client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        old_frames, gap = (16 if case == "speech" else 1), (10 if case == "near" else 18)
        await _pcm(client, old_frames, loud=True)
        await _pcm(client, 4, loud=False)
        route = new
        await _pcm(client, gap - 4, loud=False)
        begin = (old_frames + gap) * 100
        await _pcm(client, 24, loud=True)
        await _pcm(client, 9, loud=False)
        first = begin - 900 if case == "early" else begin + 100
        last = first + 500 if case == "short" else begin + 2200
        await live.handle(caption("maybe ", first))
        await live.handle(caption("old", last))
        if case == "queued":
            # A third source is on its way; the snapshot no longer explains either.
            client._input_route_identity = ("game", "3", "c")
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        receive.assert_not_awaited()
        client.on_live_intent.assert_not_awaited()
    finally:
        await client.close()


async def _soft_pcm(client, frames=8):
    # Non-silent PCM below the local speech threshold, with a server transcript.
    for _ in range(frames):
        await client.stream_audio(b"\x00\x01" * 1600)


@pytest.mark.asyncio
@pytest.mark.parametrize("exit_game", [False, True])
async def test_soft_captions_resume_after_a_source_change(monkeypatch, exit_game):
    client, _ = await open_client(monkeypatch)
    game = ("game", "1", "a")
    route = game if exit_game else None
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws

    async def deliver(text, start):
        await live.handle(caption(text, start))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)

    try:
        await _pcm(client, 8, loud=True)
        await deliver("loud", 300)
        original = route
        route = None if exit_game else game
        await _soft_pcm(client)
        await deliver("soft question", 2900)
        await _soft_pcm(client)
        await deliver("soft follow-up", 3700)
        assert len(live.dialogue.timeline.spans) == 1
        calls = client.on_input_transcript_with_route.await_args_list
        assert [(c.args[0], c.kwargs["source_game_route_identity"]) for c in calls] == [
            ("loud", original), ("soft question", route), ("soft follow-up", route)
        ]
        assert client.on_live_intent.await_count == 3
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("loud_frames, switch_game", [(1, False), (8, False), (8, True)])
async def test_soft_caption_after_louder_audio(monkeypatch, loud_frames, switch_game):
    client, _ = await open_client(monkeypatch)
    route = None
    client.get_input_route_identity = lambda: route
    receive = client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    live = client.ws
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        await live.handle(caption("first", 300))
        await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        receive.reset_mock()

        route = ("game", "1", "a")
        await _soft_pcm(client, 30)  # The question starts at 4.5s, before the loud burst.
        if switch_game:
            route = ("game", "2", "b")
        await _pcm(client, loud_frames, loud=True)
        await _soft_pcm(client, 1)
        await live.handle(caption("soft question", 4500))
        await live.dialogue.commit_input()
        if switch_game:
            receive.assert_not_called()
        else:
            receive.assert_awaited_once()
            assert receive.await_args.args[0] == "soft question"
            assert receive.await_args.kwargs["source_game_route_identity"] == route
    finally:
        await client.close()


@pytest.mark.asyncio
@pytest.mark.parametrize("case", ["silence", "boundary", "older_pending", "inflight", "gap"])
async def test_soft_caption_needs_consistent_source_evidence(monkeypatch, case):
    client, _ = await open_client(monkeypatch)
    live = client.ws
    route = None
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    client.on_live_intent = AsyncMock(return_value="chat")
    try:
        await _pcm(client, 8, loud=True)
        if case != "older_pending":
            await live.handle(caption("first", 100))
            await live.dialogue.commit_input()
            await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.reset_mock()
        client.on_live_intent.reset_mock()
        route = ("game", "1", "a")
        if case in ("gap", "older_pending"):
            await _pcm(client, 18, loud=False)
        if case == "silence":
            await _pcm(client, 24, loud=False)
        else:
            await _soft_pcm(client)
        start = {"boundary": 1000, "gap": 2200}.get(case, 2900)
        if case == "inflight":
            route = ("game", "2", "b")
            async with live.updates.lock:
                sending = asyncio.create_task(_soft_pcm(client, 1))
                await asyncio.sleep(0)
                assert not sending.done()
                await live.handle(caption("late", start))
                await live.dialogue.commit_input()
            await sending
        else:
            await live.handle(caption("late", start))
            await live.dialogue.commit_input()
        await asyncio.gather(*live.pending)
        client.on_input_transcript_with_route.assert_not_called()
        client.on_live_intent.assert_not_called()
    finally:
        await client.close()


@pytest.mark.asyncio
async def test_soft_input_after_conflict_requires_new_upload(monkeypatch):
    client, _ = await open_client(monkeypatch)
    live = client.ws
    route = None
    client.get_input_route_identity = lambda: route
    client.on_input_transcript_with_route = AsyncMock(return_value=True)
    try:
        await _pcm(client, 8, loud=True)
        await _pcm(client, 16, loud=False)
        route = ("game", "2", "b")
        await _soft_pcm(client)
        await live.handle(caption("ambiguous", 3600))
        await live.dialogue.commit_input()
        await _pcm(client, 16, loud=False)
        await live.handle(caption("tail", 4300))
        await live.dialogue.commit_input()
        client.on_input_transcript_with_route.assert_not_called()

        await _soft_pcm(client, 12)
        await live.handle(caption("new question", 5500))
        await live.dialogue.commit_input()
        client.on_input_transcript_with_route.assert_awaited_once()
        call = client.on_input_transcript_with_route.await_args
        assert call.args == ("new question",)
        assert call.kwargs["source_game_route_identity"] == route
    finally:
        await client.close()
