"""Role-owned callback admission across the ordinary text and voice queues."""

import asyncio
from types import SimpleNamespace

import pytest

from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, ProactiveDeliveryManager
from main_logic.role_runtime import actions, composition, runtime
from tests.unit.test_proactive_sm_integration import _FakeOmniOffline, _make_mgr, _make_voice_sess


class _Session(_FakeOmniOffline):
    async def prompt_ephemeral(self, instruction, *, _before_request=None, **kwargs):
        if _before_request and not _before_request():
            return False
        return await super().prompt_ephemeral(instruction, **kwargs)


@pytest.fixture
async def manager(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(composition, "install", lambda owner: None)
    mgr = _make_mgr(_Session())
    mgr.lanlan_basic_config = {"Test": {"_reserved": {"character_uid": "b" * 32}}}
    owner = runtime.get_runtime(mgr)
    view = {"mode": "leisure", "quiet": False, "initiative": "active"}
    owner.attach("work", SimpleNamespace(read=lambda: view))
    try:
        yield mgr
    finally:
        await owner.aclose()


def _cue(channel, *, origin="event", **metadata):
    return {
        "summary": channel, "channel": channel, "origin": origin, "status": "completed",
        "metadata": metadata, "plugin_push": channel.startswith("plugin:"),
        DELIVERY_ACK_FUTURE_KEY: asyncio.get_running_loop().create_future(),
    }


def _alarm():
    return _cue("plugin:memo_reminder", event_type="reminder_fired", reminder_id="r1")


def _quiet(manager):
    runtime.get_runtime(manager).component("work").read()["quiet"] = True


@pytest.mark.asyncio
async def test_queue_ttl_expires_only_optional_openings_not_owed_callbacks(manager):
    mgr = manager
    mgr.proactive_manager = queue = ProactiveDeliveryManager(deliver=mgr._deliver_proactive_batch, ttl_s=1)
    moment = 50
    queue._now = lambda: moment
    optional = [
        _cue("plugin:news", event_type="reminder_fired", reminder_id="r2"),
        _cue("plugin:memo_reminder", event_type="unrelated"), _cue("topic_hook"),
    ]
    owed = [
        _cue("task_agent", origin="task_result"), _cue("user_plugin"),
        _cue("nekopower", nekopower_kind="question"), _alarm(),
    ]
    for cue in optional + owed:
        mgr.submit_proactive_callback(cue)
    moment += 2
    runtime.interrupt(mgr)
    _quiet(mgr)
    queue._drop_stale()
    queued = queue.drain_pending()
    assert queued == owed
    assert all(cb[DELIVERY_ACK_FUTURE_KEY].result() is False for cb in optional)
    assert not any(cb[DELIVERY_ACK_FUTURE_KEY].done() for cb in owed)
    await mgr._deliver_proactive_batch(queued)
    assert all(cb[DELIVERY_ACK_FUTURE_KEY].result() is True for cb in owed)
    assert len(mgr.session.called_with) == 1


@pytest.mark.asyncio
async def test_quiet_between_request_and_first_text_cannot_claim_delivery(manager):
    update = _cue("plugin:feed")
    mgr = manager
    mgr.enqueue_agent_callback(update)

    async def prepare(instruction, *, _before_request, **kwargs):
        assert _before_request()
        _quiet(mgr)
        sid, publish_if = mgr._proactive_publish_guard
        assert sid == mgr.current_speech_id
        assert not publish_if()
        assert not _before_request()
        return False

    mgr.session.prompt_ephemeral = prepare
    assert not await mgr.trigger_agent_callbacks()
    assert update[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies
    assert mgr._proactive_publish_guard is None


@pytest.mark.asyncio
async def test_rejection_then_retry_settles_only_after_voice_ack(manager, monkeypatch):
    mgr = manager
    callbacks = []
    outcomes = []
    finish = actions.Ticket.finish

    def observe(ticket, outcome):
        outcomes.append(outcome)
        finish(ticket, outcome)

    monkeypatch.setattr(actions.Ticket, "finish", observe)
    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0)

    async def inject(text, *, on_rejected):
        callbacks.append(on_rejected)

    mgr.session = _make_voice_sess(inject=inject)
    mgr._schedule_proactive_retry = lambda delay: None
    cue = _alarm()
    mgr.enqueue_agent_callback(cue)
    ack = cue[DELIVERY_ACK_FUTURE_KEY]
    _quiet(mgr)
    assert await mgr.trigger_agent_callbacks()
    assert not ack.done() and not outcomes
    callbacks[0]("busy")
    assert not ack.done() and outcomes == ["rejected"]
    runtime.interrupt(mgr)
    assert await mgr.trigger_agent_callbacks()
    assert not ack.done()
    assert await asyncio.wait_for(ack, timeout=1) is True
    assert outcomes == ["rejected", "accepted"]
    assert len(callbacks) == 2


@pytest.mark.asyncio
async def test_quiet_between_voice_queue_and_issue_suppresses_optional_push_only(manager):
    mgr = manager
    mgr.session = _make_voice_sess()
    cue, reminder = _cue("plugin:feed"), _alarm()
    mgr.enqueue_agent_callback(cue)
    mgr.enqueue_agent_callback(reminder)

    async def rotate():
        _quiet(mgr)

    mgr.session.on_sid_rotate = rotate
    assert await mgr.trigger_agent_callbacks()
    assert cue[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies
    assert len(mgr.session.injected) == 1
    assert "plugin:feed" not in mgr.session.injected[0]
    assert "plugin:memo_reminder" in mgr.session.injected[0]


@pytest.mark.asyncio
async def test_expired_batch_member_preserves_unspent_task_ack_and_wakes_retry(manager):
    from unittest.mock import Mock

    from main_logic.proactive_delivery import CALLBACK_EXPIRES_AT_KEY

    mgr = manager
    expired = _cue("plugin:instant")
    task = _cue("task_agent", origin="task_result")
    mgr.enqueue_agent_callback(expired)
    mgr.enqueue_agent_callback(task)
    mgr._schedule_proactive_retry = Mock()
    real_prompt = mgr.session.prompt_ephemeral

    async def expire_before_request(instruction, *, _before_request, **kwargs):
        expired[CALLBACK_EXPIRES_AT_KEY] = 0.01
        assert not _before_request()
        return False

    mgr.session.prompt_ephemeral = expire_before_request
    assert not await mgr.trigger_agent_callbacks()
    assert expired[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert not task[DELIVERY_ACK_FUTURE_KEY].done()
    assert mgr.pending_agent_callbacks == [task]
    mgr._schedule_proactive_retry.assert_called_once()
    mgr.session.prompt_ephemeral = real_prompt
    assert await mgr.trigger_agent_callbacks()
    assert task[DELIVERY_ACK_FUTURE_KEY].result() is True
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies
    only, = mgr.session.called_with
    assert "task_agent" in only and "plugin:instant" not in only


@pytest.mark.asyncio
async def test_a_queued_task_result_cannot_follow_a_different_manager(manager):
    task = _cue("task_agent", origin="task_result")
    manager.submit_proactive_callback(task)
    other = _make_mgr(_Session())
    other.lanlan_basic_config = {"Test": {"_reserved": {"character_uid": "c" * 32}}}
    owner = runtime.get_runtime(other)
    try:
        await other._deliver_proactive_batch([task])
        assert not other.session.called_with
        assert not other.pending_agent_callbacks and not other.pending_extra_replies
        assert task[DELIVERY_ACK_FUTURE_KEY].result() is False
    finally:
        await owner.aclose()


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("acted", [False, True])
async def test_suppressed_first_chunk_skips_hidden_history_and_never_repeats_a_tool(
    manager, monkeypatch, provider, acted,
):
    from tests.unit.test_offline_ephemeral_tool_rounds import (
        _client, _recording_handler, _round_step, _saved_text, _seeded, _text_step,
    )

    monkeypatch.setattr("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    mgr = manager
    executed = []
    mgr.session = client = _seeded(_client(provider, handler=_recording_handler(executed)))
    mgr.use_tts = False
    mgr.emotion_pattern = SimpleNamespace(sub=lambda _replacement, text: text)
    client.on_text_delta = mgr.handle_text_data
    published = []

    async def publish(text, *args, publish_if, on_published, **kwargs):
        if not publish_if():
            return None
        published.append(text)
        on_published(0.0)
        return True

    async def quiet_before_first_chunk():
        _quiet(mgr)

    mgr.send_lanlan_response = publish
    update, alarm = _cue("plugin:news"), _alarm()
    mgr.enqueue_agent_callback(update)
    if not acted:
        mgr.enqueue_agent_callback(alarm)
    client.script = [
        [quiet_before_first_chunk, *_text_step(provider, "Hidden draft.")],
        _text_step(provider, "Alarm only."),
    ]
    if acted:
        client.script.insert(0, _round_step(provider, "call-1"))

    assert await mgr.trigger_agent_callbacks() is acted
    assert not published and "Hidden draft." not in _saved_text(client)
    if acted:
        assert update[DELIVERY_ACK_FUTURE_KEY].result() is True
        assert not await mgr.trigger_agent_callbacks()
        assert executed == ["call-1"] and len(client.requests) == 2
        return

    assert len(client.requests) == 1
    assert update[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert not alarm[DELIVERY_ACK_FUTURE_KEY].done()

    assert await mgr.trigger_agent_callbacks()
    assert len(client.requests) == 2
    assert "".join(published) == "Alarm only."
    assert _saved_text(client).count("Alarm only.") == 1
    assert alarm[DELIVERY_ACK_FUTURE_KEY].result() is True
    assert not mgr.pending_agent_callbacks and not mgr.pending_extra_replies
