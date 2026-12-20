# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.
"""Exercise callback ownership across cancellation, late rejection and sink handoff."""

import asyncio
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, call

import pytest

from main_logic.core import proactive
from main_logic.proactive_delivery import DELIVERY_ACK_FUTURE_KEY, VOICE_DELIVERY_COMMITTED_KEY
from tests.unit.test_proactive_sm_integration import _FakeOmniOffline, _make_mgr, _make_voice_sess

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


def _queue(manager, key):
    ack = asyncio.get_running_loop().create_future()
    callback = {
        "_callback_delivery_id": key, "summary": "test", "status": "completed",
        DELIVERY_ACK_FUTURE_KEY: ack,
    }
    extra = {"_callback_delivery_id": key, "summary": "test"}
    manager.pending_agent_callbacks.append(callback)
    manager.pending_extra_replies.append(extra)
    return callback, extra, ack


@pytest.mark.parametrize("stage", ["rotation", "media", "inject", "prompt", "committed"])
async def test_cancellation_releases_locks_and_only_retries_uncommitted_callbacks(stage):
    text = stage in {"prompt", "committed"}
    session = _FakeOmniOffline() if text else _make_voice_sess()
    manager = _make_mgr(session=session)
    callback, extra, ack = _queue(manager, "interrupted")
    entered = asyncio.Event()

    async def suspend(*args, **kwargs):
        if stage == "committed":
            kwargs["on_committed_text"]("shown")
            kwargs["on_committed"]()
        entered.set()
        await asyncio.Future()

    if text:
        session.prompt_ephemeral = suspend
    elif stage == "rotation":
        session.on_sid_rotate = suspend
    elif stage == "media":
        manager._stream_cb_media = suspend
    else:
        session.inject_text_and_request_response = suspend

    task = asyncio.create_task(manager.trigger_agent_callbacks())
    try:
        await asyncio.wait_for(entered.wait(), 3)
        assert bool(callback.get(VOICE_DELIVERY_COMMITTED_KEY)) == (stage in {"media", "inject"})
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
    assert not manager._voice_proactive_inject_lock.locked()
    assert not manager._proactive_write_lock.locked()
    assert manager.state.phase is proactive.ProactivePhase.IDLE
    assert not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
    if stage == "committed":
        assert ack.result() is True
        assert not manager.pending_agent_callbacks and not manager.pending_extra_replies
    else:
        assert not ack.done()
        assert manager.pending_agent_callbacks == [callback]
        assert manager.pending_extra_replies == [extra]


async def test_late_voice_rejection_restores_only_its_own_batch_during_replacement_inject(monkeypatch):
    first = _make_voice_sess(inject=AsyncMock())
    first._is_openai_live = True
    manager = _make_mgr(session=first)
    manager._schedule_proactive_retry = Mock()
    old, mirror, first_ack = _queue(manager, "first")
    owner = manager.proactive_delivery_coordinator.callbacks
    # Drive both grace windows explicitly, including the one still pending
    # when the newer injection acquires the same manager lock.
    timer = Mock()
    monkeypatch.setattr(proactive, "asyncio", SimpleNamespace(get_running_loop=lambda: timer))
    assert await manager.trigger_agent_callbacks()
    initial = first.inject_text_and_request_response.await_args.kwargs
    assert initial["admission_check"]()

    second = _make_voice_sess()
    manager.session = second
    assert not initial["admission_check"]()
    new, _, second_ack = _queue(manager, "second")

    async def inject(text, *, on_rejected):
        assert initial["on_rejected"]("late")
        assert not initial["on_rejected"]("duplicate")
        assert new[VOICE_DELIVERY_COMMITTED_KEY]

    second.inject_text_and_request_response = inject
    assert await manager.trigger_agent_callbacks()
    assert manager.proactive_delivery_coordinator.callbacks is owner
    assert timer.call_later.call_count == 2
    for scheduled in reversed(timer.call_later.call_args_list):
        scheduled.args[1]()
    assert second_ack.result() is True
    assert not first_ack.done()
    assert manager.pending_agent_callbacks == [old]
    assert manager.pending_extra_replies == [mirror]
    manager._schedule_proactive_retry.assert_called_once_with(manager.proactive_manager.min_gap_s)


@pytest.mark.parametrize(("result", "mode"), [(True, "standalone"), (False, "auto"), (None, "auto")])
async def test_sink_can_settle_a_card_inside_submit_before_late_bound_commit(monkeypatch, result, mode):
    manager = _make_mgr()
    manager._takeover_active = True
    callback = {"_callback_delivery_id": "card", "_task_outcome_block": {"type": "task_outcome"}}

    def settle(item):
        future = item[DELIVERY_ACK_FUTURE_KEY]
        if result is None:
            future.set_exception(RuntimeError("failed"))
        else:
            future.set_result(result)
        return True

    manager._takeover_callback_sink = settle
    manager.submit_proactive_callback(callback)
    manager.proactive_manager.submit.assert_not_called()
    generation = callback["_task_outcome_generation"]
    manager._bump_task_outcome_generation()
    commit = Mock()
    monkeypatch.setattr(proactive.ProactiveMixin, "_schedule_callback_task_outcome_commit", commit)
    await asyncio.sleep(0)
    commit.assert_called_once_with(manager, callback, mode=mode, expected_generation=generation)


async def test_render_failure_releases_the_voice_claim_without_acknowledging(monkeypatch):
    manager = _make_mgr(session=_make_voice_sess())
    callback, extra, ack = _queue(manager, "render")
    owner = manager.proactive_delivery_coordinator.callbacks
    render = Mock(side_effect=RuntimeError("render failed"))
    monkeypatch.setattr(proactive, "_build_callback_instruction", render)
    with pytest.raises(RuntimeError, match="render failed"):
        await owner.trigger_agent_callbacks()
    render.assert_called_once()
    assert not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
    assert not manager._voice_proactive_inject_lock.locked()
    assert not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]


async def test_synchronous_grant_failure_releases_text_pacing_and_restores_outer_turn(monkeypatch):
    manager = _make_mgr(session=_FakeOmniOffline())
    manager.lifecycle_bus = Mock()
    callback, extra, ack = _queue(manager, "setup")
    grant = Mock(side_effect=RuntimeError("setup failed"))
    monkeypatch.setattr("main_logic.toolkit.turn_check.bind_grant", grant)
    token = proactive._proactive_expected_sid.set("outer")
    try:
        assert not await manager.trigger_agent_callbacks()
        assert proactive._proactive_expected_sid.get() == "outer"
    finally:
        proactive._proactive_expected_sid.reset(token)
    grant.assert_called_once()
    assert manager.lifecycle_bus.emit.call_args_list == [call("text_start"), call("text_end")]
    assert manager.state.phase is proactive.ProactivePhase.IDLE
    assert not manager.session.called_with and not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]


@pytest.mark.parametrize("with_card", [False, True])
async def test_late_rejection_after_reset_cannot_restore_a_dequeued_batch(with_card):
    first = _make_voice_sess(inject=AsyncMock())
    manager = _make_mgr(session=first)
    manager._schedule_proactive_retry = Mock()
    callback, _, _ = _queue(manager, "old")
    if with_card:
        callback["_task_outcome_block"] = {"type": "task_outcome"}
    assert await manager.trigger_agent_callbacks()
    reject = first.inject_text_and_request_response.await_args.kwargs["on_rejected"]

    manager.invalidate_staged_task_outcomes_for_reset()
    manager.session = _make_voice_sess()
    assert not reject("late")
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies
    manager._schedule_proactive_retry.assert_not_called()
    assert not await manager.trigger_agent_callbacks()
    assert manager.session.inject_calls == 0


@pytest.mark.parametrize("stage", ["inject", "second_image", "render"])
@pytest.mark.parametrize("replace", [False, True])
async def test_unpaired_native_prefix_retires_only_its_owner(monkeypatch, stage, replace):
    session = _make_voice_sess()
    session.uses_websocket_native_image_delivery = lambda: True
    session._fatal_error_occurred = False
    session.close = AsyncMock()
    manager = _make_mgr(session)
    manager._schedule_proactive_retry = Mock()
    manager.end_session = AsyncMock()
    cleanup = []
    manager._fire_task = lambda coro: cleanup.append(asyncio.create_task(coro))
    callback, extra, ack = _queue(manager, "native")
    images = ["first", "second"] if stage == "second_image" else ["first"]
    callback["media_images"] = list(images)
    replacement = _make_voice_sess()
    replacement.close = AsyncMock()
    entered = asyncio.Event()

    def swap():
        if replace:
            manager.session = replacement

    async def suspend(*args, **kwargs):
        swap()
        entered.set()
        await asyncio.Future()

    async def send_image(image, **kwargs):
        if image == "second":
            await suspend()
        return SimpleNamespace(accepted=True, mode="native")

    def fail_render(*args, **kwargs):
        swap()
        raise RuntimeError("render failed")

    session.stream_image = AsyncMock(side_effect=send_image)
    session.inject_text_and_request_response = suspend
    if stage == "render":
        monkeypatch.setattr(proactive, "_build_callback_instruction", fail_render)
        with pytest.raises(RuntimeError, match="render failed"):
            await manager.trigger_agent_callbacks()
    else:
        task = asyncio.create_task(manager.trigger_agent_callbacks())
        try:
            await asyncio.wait_for(entered.wait(), 3)
        finally:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
    await asyncio.gather(*cleanup)
    session.close.assert_awaited_once_with()
    assert session._fatal_error_occurred
    if replace:
        manager.end_session.assert_not_awaited()
        replacement.close.assert_not_awaited()
    else:
        manager.end_session.assert_awaited_once_with(by_server=True, expected_session=session)
    assert callback["media_images"] == images
    assert not callback.get(VOICE_DELIVERY_COMMITTED_KEY)
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]
    assert not ack.done()


async def test_retryable_media_failure_stops_the_batch_until_one_complete_retry():
    session = _make_voice_sess()
    session.uses_websocket_native_image_delivery = lambda: True
    session.close = AsyncMock()
    accepted = SimpleNamespace(accepted=True, mode="native")
    session.stream_image = AsyncMock(side_effect=[
        SimpleNamespace(accepted=False, mode="native", rejection_reason="temporary"),
        accepted, accepted,
    ])
    manager = _make_mgr(session)
    manager._schedule_proactive_retry = Mock()
    first, _, first_ack = _queue(manager, "one")
    second, _, second_ack = _queue(manager, "two")
    first["media_images"] = ["A"]
    second["media_images"] = ["B"]
    assert not await manager.trigger_agent_callbacks()
    assert session.stream_image.await_count == 1
    assert not session.inject_calls and not first_ack.done() and not second_ack.done()
    session.close.assert_not_awaited()
    manager._schedule_proactive_retry.assert_called_once()
    assert await manager.trigger_agent_callbacks()
    assert [args.args[0] for args in session.stream_image.await_args_list] == ["A", "A", "B"]
    assert session.inject_calls == 1
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


@pytest.mark.parametrize("remove_owner", [False, True])
async def test_withdrawn_native_image_owner_cannot_donate_its_picture_to_another_callback(remove_owner):
    session = _make_voice_sess()
    session.close = AsyncMock()
    manager = _make_mgr(session)
    manager._schedule_proactive_retry = Mock()
    owner, _, owner_ack = _queue(manager, "image")
    other, extra, other_ack = _queue(manager, "plain")
    owner["media_images"] = ["A"]

    async def stage(*args, **kwargs):
        revoked = owner if remove_owner else other
        revoked[proactive.DELIVERY_RETRACTED_KEY] = True
        return SimpleNamespace(accepted=True, mode="native")

    session.stream_image = AsyncMock(side_effect=stage)
    delivered = await manager.trigger_agent_callbacks()
    session.stream_image.assert_awaited_once()
    if remove_owner:
        assert not delivered and not session.inject_calls
        assert owner_ack.result() is False and not other_ack.done()
        session.close.assert_awaited_once()
        assert manager.pending_agent_callbacks == [other]
        assert manager.pending_extra_replies == [extra]
        manager.session = _make_voice_sess()
        assert await manager.trigger_agent_callbacks()
        assert manager.session.inject_calls == 1
    else:
        assert delivered and session.inject_calls == 1
        assert other_ack.result() is False
        session.close.assert_not_awaited()
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


@pytest.mark.parametrize("stage", ["lock", "rotation", "media"])
@pytest.mark.parametrize("gate", ["_takeover_active", "goodbye_silent"])
async def test_voice_callbacks_wait_for_ordinary_output_after_a_gate_closes(stage, gate):
    session = _make_voice_sess()
    manager = _make_mgr(session)
    callback, extra, ack = _queue(manager, "held")

    async def block(*args, **kwargs):
        setattr(manager, gate, True)
        return True

    if stage == "lock":
        async with manager._voice_proactive_inject_lock:
            task = asyncio.create_task(manager.trigger_agent_callbacks())
            await asyncio.sleep(0)
            assert not task.done()
            setattr(manager, gate, True)
        delivered = await task
    else:
        if stage == "rotation":
            session.on_sid_rotate = AsyncMock(side_effect=block)
        else:
            manager._stream_cb_media = AsyncMock(side_effect=block)
        delivered = await manager.trigger_agent_callbacks()
    assert not delivered and not session.inject_calls
    assert not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]
    setattr(manager, gate, False)
    session.on_sid_rotate = AsyncMock()
    manager._stream_cb_media = AsyncMock(return_value=True)
    assert await manager.trigger_agent_callbacks()
    assert session.inject_calls == 1
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


async def test_rejection_plus_transport_error_retires_and_retries_only_once(monkeypatch):
    from main_logic.core import callback_voice

    warning = Mock()
    monkeypatch.setattr(callback_voice.logger, "warning", warning)

    async def reject(*args, on_rejected, **kwargs):
        on_rejected("private-rejection-payload")
        raise RuntimeError("private-transport-payload")

    session = _make_voice_sess(inject=reject)
    session.close = AsyncMock()
    session.stream_image = AsyncMock(return_value=SimpleNamespace(accepted=True, mode="native"))
    manager = _make_mgr(session)
    manager._schedule_proactive_retry = Mock()
    manager.end_session = AsyncMock()
    cleanup = []
    manager._fire_task = lambda coro: cleanup.append(asyncio.create_task(coro))
    callback, extra, ack = _queue(manager, "native")
    callback["media_images"] = ["first"]
    assert not await manager.trigger_agent_callbacks()
    await asyncio.gather(*cleanup)
    session.close.assert_awaited_once()
    manager.end_session.assert_awaited_once_with(by_server=True, expected_session=session)
    manager._schedule_proactive_retry.assert_called_once()
    assert warning.called
    assert "private-rejection-payload" not in str(warning.call_args_list)
    assert "private-transport-payload" not in str(warning.call_args_list)
    assert not ack.done()
    assert manager.pending_agent_callbacks == [callback]
    assert manager.pending_extra_replies == [extra]


async def test_empty_game_inbox_release_resumes_a_callback_deferred_during_image_analysis():
    from functools import partial

    from services.game.runtime import lifecycle

    session = _make_voice_sess()
    manager = _make_mgr(session)
    callback, _, _ = _queue(manager, "already-pending")
    callback["media_images"] = ["A"]
    inbox = Mock()
    inbox.close.return_value = []
    state = {lifecycle._TAKEOVER_CALLBACK_INBOX_KEY: inbox}
    injected = asyncio.Event()
    manager._fire_task = asyncio.create_task

    async def analyze(*args, **kwargs):
        if lifecycle._TAKEOVER_TOKEN_KEY not in state and not inbox.close.called:
            state[lifecycle._TAKEOVER_TOKEN_KEY] = manager.acquire_takeover("game", None, callback_sink=inbox.accept)
        return SimpleNamespace(accepted=True, mode="external_description", description="test image")

    async def inject(*args, **kwargs):
        injected.set()

    session._inject_rejection_handlers = {}
    session._fire_task = lambda coro: coro.close()
    session.stream_image = AsyncMock(side_effect=analyze)
    session.inject_text_and_request_response = AsyncMock(side_effect=inject)
    assert not await manager.trigger_agent_callbacks()
    assert not session._inject_rejection_handlers
    assert manager.pending_agent_callbacks == [callback]
    session.inject_text_and_request_response.assert_not_awaited()
    assert lifecycle._release_route_takeover(
        state, manager,
        close_inbox_fn=partial(lifecycle._close_takeover_callback_inbox, log=Mock(), resolve_ack_fn=Mock()),
    )
    inbox.close.assert_called_once()
    inbox.accept.assert_not_called()
    # No user input, playback event, or manual second trigger.
    await asyncio.wait_for(injected.wait(), 2)
    assert session.stream_image.await_count == 2
    session.inject_text_and_request_response.assert_awaited_once()
    assert len(session.inject_text_and_request_response.await_args.kwargs["events_before_text"]) == 1
    assert not manager.pending_agent_callbacks and not manager.pending_extra_replies


async def test_takeover_wake_waits_for_current_owner_and_callback_hold():
    session = _make_voice_sess()
    manager = _make_mgr(session)
    manager._schedule_proactive_retry = Mock()
    callback, _, _ = _queue(manager, "held")
    first = manager.acquire_takeover("game", None)
    assert not await manager.trigger_agent_callbacks()
    assert not await manager.trigger_agent_callbacks()
    second = manager.acquire_takeover("game", None)
    assert not manager.release_takeover(first)
    hold = manager.hold_callbacks(lambda cb: True)
    assert manager.release_takeover(second)
    await asyncio.sleep(0)
    manager._schedule_proactive_retry.assert_not_called()
    assert manager.release_callback_hold(hold)
    assert not manager.release_callback_hold(hold)
    # A new controller can acquire the session before the loop handles the wake.
    replacement = manager.acquire_takeover("visit", None)
    await asyncio.sleep(0)
    manager._schedule_proactive_retry.assert_not_called()
    # A handed-back copy has the same stable delivery ID.
    manager.pending_agent_callbacks[:] = [dict(callback)]
    assert manager.release_takeover(replacement)
    await asyncio.sleep(0)
    manager._schedule_proactive_retry.assert_called_once_with(manager.proactive_manager.min_gap_s)


@pytest.mark.parametrize("case", ["silent", "withdrawn", "passive", "never_attempted", "replaced"])
async def test_takeover_release_does_not_start_unsolicited_delivery(case):
    manager = _make_mgr(_make_voice_sess())
    manager._schedule_proactive_retry = Mock()
    callback, _, _ = _queue(manager, "pending")
    token = manager.acquire_takeover("game", None)
    if case == "passive":
        callback["delivery_mode"] = "passive"
    if case != "never_attempted":
        assert not await manager.trigger_agent_callbacks()
    if case == "silent":
        manager.goodbye_silent = True
    if case in {"withdrawn", "replaced"}:
        callback[proactive.DELIVERY_RETRACTED_KEY] = True
    if case == "replaced":
        _queue(manager, "new")
    assert manager.release_takeover(token)
    await asyncio.sleep(0)
    manager._schedule_proactive_retry.assert_not_called()
    assert not manager.session.inject_calls


async def test_release_without_waiting_callbacks_keeps_delivery_lazy():
    manager = _make_mgr()
    assert "_proactive_delivery" not in vars(manager)
    assert manager.release_takeover(manager.acquire_takeover("game", None))
    assert "_proactive_delivery" not in vars(manager)
    owner = manager.proactive_delivery_coordinator
    assert manager.release_takeover(manager.acquire_takeover("game", None))
    assert manager.release_callback_hold(manager.hold_callbacks(lambda cb: True))
    assert not hasattr(owner, "_callbacks")
