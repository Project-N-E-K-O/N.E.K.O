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
    mgr.character_basic_config = {"Test": {"_reserved": {"character_uid": "b" * 32}}}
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
@pytest.mark.parametrize("state", ["legacy", "active", "reloading", "retired", "install_failed"])
async def test_silent_callback_keeps_role_guards_except_on_legacy_hosts(monkeypatch, state):
    from unittest.mock import Mock

    from main_logic.proactive_delivery import CALLBACK_ACTION_KEY, CALLBACK_EXPIRES_AT_KEY

    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    install = Mock(side_effect=RuntimeError("synthetic failure") if state == "install_failed" else None)
    monkeypatch.setattr(composition, "install", install)
    mgr = _make_mgr(_Session())
    if state != "legacy":
        mgr.character_basic_config = {"Test": {"_reserved": {"character_uid": "b" * 32}}}
    if state == "reloading":
        mgr._reload_pending = True
    elif state == "retired":
        runtime.retire(mgr)
    mgr.goodbye_silent = True
    cue = {"status": "completed", "summary": "queued"}
    try:
        mgr.submit_proactive_callback(cue)
        mgr.proactive_manager.submit.assert_not_called()
        mirror, = mgr.pending_extra_replies
        assert install.call_count == int(state in {"active", "install_failed"})
        if state == "legacy":
            assert CALLBACK_ACTION_KEY not in cue and CALLBACK_ACTION_KEY not in mirror
            assert CALLBACK_EXPIRES_AT_KEY not in cue and mirror[CALLBACK_EXPIRES_AT_KEY] is None
            assert mgr.filter_deliverable_callbacks([cue]) == [cue]
            return

        action = cue[CALLBACK_ACTION_KEY]
        assert mirror[CALLBACK_ACTION_KEY] is action
        assert mirror[CALLBACK_EXPIRES_AT_KEY] == cue[CALLBACK_EXPIRES_AT_KEY]
        if state == "active":
            assert action.owner is mgr._role_runtime and action.current()
            runtime.interrupt(mgr)
        elif state == "reloading":
            mgr._reload_pending = False
        assert not action.current()
        assert mgr.filter_deliverable_callbacks([cue]) == []
    finally:
        await runtime.close_all([mgr])


@pytest.mark.asyncio
async def test_legacy_host_keeps_results_and_reminders_until_reload(monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
    mgr = _make_mgr(_Session())
    mgr.proactive_manager = queue = ProactiveDeliveryManager(deliver=mgr._deliver_proactive_batch, ttl_s=1)
    now = 100
    queue._now = lambda: now
    optional = _cue("topic_hook")
    owed = [_cue("task_agent", origin="task_result"), _alarm()]
    for cue in [optional, *owed]:
        mgr.submit_proactive_callback(cue)

    now += 2
    queue._drop_stale()
    queue.reset_gate()
    queued = queue.drain_pending()
    assert queued == owed
    assert optional[DELIVERY_ACK_FUTURE_KEY].result() is False
    assert not any(cb[DELIVERY_ACK_FUTURE_KEY].done() for cb in owed)
    mgr._reload_generation = 1
    assert mgr.filter_deliverable_callbacks(queued) == []


@pytest.mark.asyncio
async def test_queue_ttl_expires_only_optional_openings_not_owed_callbacks(manager):
    mgr = manager
    mgr.proactive_manager = queue = ProactiveDeliveryManager(deliver=mgr._deliver_proactive_batch, ttl_s=1)
    moment = 50
    queue._now = lambda: moment
    optional = [
        _cue("plugin:news", event_type="reminder_fired", reminder_id="r2"),
        _cue("plugin:memo_reminder", event_type="unrelated"), _cue("topic_hook"),
        _cue("user_plugin"), {**_cue("user_plugin"), "plugin_push": True, "task_id": "push"},
        _cue("nekopower", nekopower_kind="notice"), _cue("toolkit"),
    ]
    owed = [
        _cue("task_agent", origin="task_result"), {**_cue("user_plugin"), "task_id": "receipt"},
        _cue("nekopower", nekopower_kind="question"), _cue("nekopower", nekopower_kind="correction"),
        _cue("nekopower", nekopower_kind="receipt"), _alarm(),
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
async def test_setting_card_and_promise_correction_survive_new_input_in_quiet_mode(manager):
    from main_logic import nekopower_enable
    from main_logic.self_settings import cards, turn_check

    manager.proactive_manager = queue = ProactiveDeliveryManager(deliver=manager._deliver_proactive_batch)
    for report in (
        cards.report("Test", "OLD_RESULT", lang="en"),
        cards.report("Test", "SETTING_RESULT", lang="en"),
        nekopower_enable.report("Test", "ENABLE_RESULT", lang="en"),
    ):
        manager.submit_proactive_callback(report, coalesce_key=report["coalesce_key"])
    assert turn_check._deliver_notice(
        manager, character_name="Test", lang="en", text="PROMISE_CORRECTION",
        delivery_mode="proactive", reason="promised_failed", event_id="test",
    )
    runtime.interrupt(manager)
    _quiet(manager)
    await manager._deliver_proactive_batch(queue.drain_pending())
    instruction, = manager.session.called_with
    assert "OLD_RESULT" not in instruction
    for text in ("SETTING_RESULT", "PROMISE_CORRECTION", "ENABLE_RESULT"):
        assert text in instruction
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


@pytest.mark.asyncio
async def test_builtin_correction_still_expires_with_its_own_turn(manager):
    from main_logic.toolkit.turn_check import deliver_builtin_followup

    manager.proactive_manager = queue = ProactiveDeliveryManager(deliver=manager._deliver_proactive_batch)
    manager._user_turn_serial = 5
    manager._toolkit_is_builtin = lambda: True
    assert deliver_builtin_followup(manager, verdict="promised", lang="en", user_turn_serial=5) == "not_called"
    correction, = queue.drain_pending()
    _quiet(manager)
    manager.enqueue_agent_callback(correction)
    assert manager.filter_deliverable_callbacks([correction]) == [correction]
    manager._user_turn_serial += 1
    assert not manager.filter_deliverable_callbacks([correction])
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


@pytest.mark.asyncio
@pytest.mark.parametrize("voice", [False, True])
async def test_host_plugin_push_and_neutral_receipt_keep_their_deadlines_after_drain(manager, monkeypatch, voice):
    from app.main_server import character_runtime
    from main_logic import proactive_delivery
    from tests.fake_clock import patch_module_clock

    if voice:
        manager.session = _make_voice_sess()
    now = 100.0
    for module in (character_runtime, proactive_delivery):
        patch_module_clock(monkeypatch, module, monotonic=lambda: now)
    monkeypatch.setattr(character_runtime, "_get_session_manager", lambda _: manager)
    manager.proactive_manager = queue = ProactiveDeliveryManager(deliver=manager._deliver_proactive_batch)
    for kind, text, ttl in (
        ("proactive_message", "PUSH", 600),
        ("proactive_message", "SHORT_PUSH", 15),
        ("task_result", "RECEIPT", 120),
        ("task_result", "OLD_RECEIPT", 30),
    ):
        await character_runtime._handle_agent_event({
            "event_type": kind, "channel": "user_plugin", "task_id": text, "lanlan_name": "Test",
            "summary": text, "ai_behavior": "respond", "result_kind": "event", "expires_in_s": ttl,
        })
    # A session reset can move the batch to the inner queue before the pacing TTL.
    callbacks = queue.drain_pending()
    assert [cb["origin"] for cb in callbacks] == ["event"] * 4
    assert [cb["plugin_push"] for cb in callbacks] == [True, True, False, False]
    now += 20
    fresh = manager.filter_deliverable_callbacks(callbacks)
    assert fresh == [callbacks[0], *callbacks[2:]]
    for cb in fresh:
        manager.enqueue_agent_callback(cb)
    now += 71
    assert await manager.trigger_agent_callbacks()
    instruction, = manager.session.injected if voice else manager.session.called_with
    assert "RECEIPT" in instruction and "OLD_RECEIPT" not in instruction
    assert "PUSH" not in instruction
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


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

    async def inject(text, *, on_rejected, admission_check):
        assert admission_check()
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
@pytest.mark.parametrize("provider", ["websocket", "gemini"])
@pytest.mark.parametrize("change", ["none", "quiet", "quiet_reminder"])
async def test_voice_admission_after_provider_wait(manager, monkeypatch, provider, change):
    from unittest.mock import AsyncMock

    from tests.unit.test_realtime_proactive_text import _make_client, _sent_events

    monkeypatch.setattr("main_logic.core.proactive._VOICE_PROACTIVE_ACK_GRACE_S", 0)
    manager._schedule_proactive_retry = lambda delay: None
    waiting, release = asyncio.Event(), asyncio.Event()

    if provider == "gemini":
        client = _make_client(api_type="gemini", model="gemini-live")
        client._gemini_session = AsyncMock()

        async def wait_for_tools():
            waiting.set()
            await release.wait()

        client._settle_tools_before_gemini_proactive = wait_for_tools
    else:
        client = _make_client()
        arbiter = client._response_arbiter

        async def on_send(_data):
            event = _sent_events(client)[-1]
            if event["type"] == "conversation.item.create":
                waiting.set()
            elif event["type"] == "conversation.item.delete":
                arbiter.notify_item_deleted({"type": "conversation.item.deleted", "item_id": event["item_id"]})
            elif event["type"] == "response.create":
                arbiter.notify_response_created({"type": "response.created", "response": {"id": "r1"}})
                arbiter.notify_response_terminal({"type": "response.done", "response": {"id": "r1"}})

        client.ws.send.side_effect = on_send

    manager.session = client
    cue = _alarm() if change == "quiet_reminder" else _cue("plugin:news")
    manager.enqueue_agent_callback(cue)
    delivery = asyncio.create_task(manager.trigger_agent_callbacks())
    try:
        await asyncio.wait_for(waiting.wait(), timeout=2)
        if change != "none":
            _quiet(manager)
        if provider == "gemini":
            release.set()
        else:
            item, = _sent_events(client)
            arbiter.notify_item_created({"type": "conversation.item.created", "item": item["item"]})

        expected = change != "quiet"
        assert await asyncio.wait_for(delivery, timeout=2) is expected
        if provider == "gemini":
            assert client._gemini_session.send_client_content.await_count == int(expected)
        else:
            assert [event["type"] for event in _sent_events(client)] == [
                "conversation.item.create", "response.create" if expected else "conversation.item.delete",
            ]
        if not expected:
            assert not await manager.trigger_agent_callbacks()
        assert await asyncio.wait_for(cue[DELIVERY_ACK_FUTURE_KEY], timeout=1) is expected
        assert not manager.pending_agent_callbacks and not manager.pending_extra_replies
    finally:
        delivery.cancel()
        await asyncio.gather(delivery, return_exceptions=True)
        await client.close()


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
    other.character_basic_config = {"Test": {"_reserved": {"character_uid": "c" * 32}}}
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

    mgr.send_character_response = publish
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


@pytest.mark.asyncio
@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("cut", ["veto", "before_publish", "after_publish"])
async def test_wrapped_writer_keeps_only_the_confirmed_delta(manager, monkeypatch, provider, cut):
    from tests.unit.test_offline_ephemeral_tool_rounds import (
        _client, _saved_text, _seeded, _text_step,
    )

    monkeypatch.setattr("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    manager.session = client = _seeded(_client(provider))
    client._prefix_buffer_size = 0
    manager.use_tts = False
    manager.emotion_pattern = SimpleNamespace(sub=lambda _replacement, text: text)
    update = _cue("plugin:news")
    shown = []

    async def publish(text, *args, on_published, **kwargs):
        if cut == "after_publish":
            shown.append(text)
            on_published(0.0)
        raise asyncio.CancelledError

    async def wrapped_writer(text, first):
        if cut == "veto" and first:
            # An older sink accepts the prefix without reporting publish times.
            shown.append(text)
            _quiet(manager)
            return
        await manager.handle_text_data(text, first)

    client.on_text_delta = wrapped_writer
    manager.send_character_response = publish
    client.script = [[_text_step(provider, "First part.")[0], *_text_step(provider, "Second part.")]]
    if cut == "veto":
        # Real queue admission binds the quiet-state guard to this callback.
        manager.enqueue_agent_callback(update)
        assert await manager.trigger_agent_callbacks()
        assert not manager.pending_agent_callbacks and not manager.pending_extra_replies
    else:
        with pytest.raises(asyncio.CancelledError):
            await manager._deliver_agent_callbacks_text([update])
    expected = [] if cut == "before_publish" else ["First part."]
    assert shown == expected
    assert _saved_text(client).count("First part.") == len(expected)
    assert "Second part." not in _saved_text(client)
    ack = update[DELIVERY_ACK_FUTURE_KEY]
    assert (ack.done() and ack.result()) is bool(expected)


@pytest.mark.asyncio
@pytest.mark.parametrize("explicit", [False, True])
@pytest.mark.parametrize("change", ["next_line", "game", "work", "resting"])
async def test_default_keeps_the_documented_wait_for_plugin_pushes(manager, monkeypatch, explicit, change):
    """docs/plugins/push-message.md: only 90 busy seconds drop a push. Resting has no limit."""
    from main_logic import proactive_delivery
    from tests.fake_clock import patch_module_clock

    if not explicit:
        monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    now = 100.0
    patch_module_clock(monkeypatch, proactive_delivery, monotonic=lambda: now)
    manager.proactive_manager = ProactiveDeliveryManager(deliver=manager._deliver_proactive_batch)
    push, alarm = _cue("plugin:feed"), _alarm()
    manager.goodbye_silent = change == "resting"
    if change in ("game", "work"):
        runtime.get_runtime(manager).component("work").read()["mode"] = change
    for cue in (push, alarm):
        manager.submit_proactive_callback(cue)
    if change == "next_line":
        runtime.interrupt(manager)
    if change == "resting":
        now += 120
        manager.goodbye_silent = False
        waiting = manager.pending_agent_callbacks
    else:
        waiting = manager.proactive_manager.drain_pending()
    kept = manager.filter_deliverable_callbacks(list(waiting))
    assert kept == ([alarm] if explicit else [push, alarm])


@pytest.mark.asyncio
async def test_default_still_drops_a_plugin_push_after_ninety_busy_seconds(manager, monkeypatch):
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    manager.proactive_manager = queue = ProactiveDeliveryManager(deliver=manager._deliver_proactive_batch)
    now = 100.0
    queue._now = lambda: now
    push = _cue("plugin:feed")
    manager.submit_proactive_callback(push)
    now += 91
    queue._drop_stale()
    assert not queue.drain_pending()
    assert push[DELIVERY_ACK_FUTURE_KEY].result() is False
