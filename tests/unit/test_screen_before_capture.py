"""Exercise the real offline toolkit and local card with a synthetic screen transport."""

import asyncio
import base64
import io
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from PIL import Image

from main_logic import screen_inspection as screen
from main_logic.core.tool_calling import ToolCallingMixin
from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.role_runtime import action_confirm, composition, runtime
from main_logic.tool_calling import ToolCall, ToolRegistry

pytestmark = [pytest.mark.asyncio, pytest.mark.unit]


@pytest.fixture
async def desktop(monkeypatch):
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    settings = {"proactiveVisionEnabled": True, "proactiveVisionChatEnabled": True}
    monkeypatch.setattr("main_logic.core.aload_global_conversation_settings", AsyncMock(return_value=settings))

    manager = object.__new__(ToolCallingMixin)
    manager.lanlan_name = "A"
    manager.character_basic_config = {"A": {"_reserved": {"character_uid": "a" * 32}}}
    manager.user_language = "en"
    manager.current_speech_id = "user-turn"
    manager._user_turn_serial = 1
    manager._turn_has_spoken = True
    manager.session = session = object.__new__(OmniOfflineClient)
    reply = SimpleNamespace(speech_id=manager.current_speech_id, meta={"kind": "text"})
    session._begin_response_generation(owner=reply)
    session.prepare_for_tool_images = AsyncMock(return_value=True)
    manager.tool_registry = ToolRegistry()
    manager._register_toolkit_tool()
    frames = []
    first = asyncio.Event()
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(buf, "PNG")

    async def send(frame):
        frames.append(frame)
        first.set()
        if "operation" in frame:
            ready = {}
            if frame["operation"] == "overview" and d.ready_numbers is not None:
                ready["window_confirmation_numbers"] = d.ready_numbers
            screen.resolve_response(manager, manager.websocket, {
                **ready, "request_id": frame["request_id"], "success": True, "scope": "synthetic",
                "data_url": "data:image/png;base64," + base64.b64encode(buf.getvalue()).decode(),
                "windows": [{"id": "window:9", "name": "synthetic-title"}, {"id": "window:10", "name": "other"}],
                "source_id": frame.get("window_id", "screen:1"),
            })

    manager.websocket = SimpleNamespace(send_json=send, _neko_action_scope="page-A")
    call = ToolCall("toolkit", {"component": "screen", "action": "overview"}, "one",
                    reply_owner=session._active_reply_owner)

    async def run():
        return await manager._on_tool_call(d.call, invoking_session=session)

    async def answer(choice="yes"):
        card = frames[0]
        payload = {"question_id": card["question_id"], "choice": choice}
        if "window_confirmation" in card:
            payload["window_id"] = card["window_confirmation"]["window_id"]
        return await action_confirm.answer(
            card["task_id"], payload,
            {"A": manager}, action_scope=card["action_scope"],
        )

    try:
        d = SimpleNamespace(manager=manager, session=session, call=call, frames=frames, first=first,
                            run=run, answer=answer, settings=settings, ready_numbers=[1, 2])
        yield d
    finally:
        await runtime.close_all([manager])


async def _offered(d):
    job = asyncio.create_task(d.run())
    await asyncio.wait_for(d.first.wait(), 2)
    assert len(d.frames) == 1 and d.frames[0]["type"] == "nekopower_question"
    assert not getattr(d.manager, "_screen_inspection_pending", None)
    return job


async def test_refusal_precedes_capture_and_suppresses_repeat(desktop):
    d = desktop
    job = await _offered(d)
    assert await d.answer("no") == "declined"
    result = await asyncio.wait_for(job, 2)
    assert result.is_error and not result.images and result.output["status"] == "unavailable"
    assert await d.answer() == "not_taken"
    d.call.call_id = "retry"
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert len(d.frames) == 2 and d.frames[-1]["question"] is None
    d.session.prepare_for_tool_images.assert_not_awaited()


def _saved(d):
    runtime.get_runtime(d.manager)
    snapshot = {
        "expires": screen.time.monotonic() + 120, "image": Image.new("RGB", (32, 32), "red"),
        "windows": [{"window_id": "window:9"}], "scope": "synthetic", "source_id": "screen:1",
        "title": "synthetic-title", "captured_at": 123,
    }
    screen._state(d.manager)["images"]["snap"] = snapshot
    return snapshot


@pytest.mark.parametrize("operation", ["overview", "overview_region"])
async def test_one_click_releases_only_the_original_request(desktop, operation):
    from main_logic.screen_confirmation import question

    d = desktop
    if operation == "overview_region":
        d.call.arguments.update(action="region", region=[0, 0, .5, 1])
    job = await _offered(d)
    assert d.frames[0]["question"]["question"] == question(operation, "en", "A")
    assert "category" not in d.frames[0]["question"]
    assert await d.answer() == "pending"
    result = await asyncio.wait_for(job, 2)
    assert [frame.get("operation") for frame in d.frames] == [None, None, "overview"]
    assert d.frames[1]["question"] is None
    assert not result.is_error and result.screen_evidence and len(result.images) == 1
    assert result.output["kind"] == ("region" if operation == "overview_region" else operation)
    assert await d.answer() == "not_taken"
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert len(d.frames) == 3


async def test_retained_region_validates_source_without_a_new_capture_or_card(desktop):
    snapshot = await _approved_overview(desktop)
    parent = screen._state(desktop.manager)["images"][snapshot]
    desktop.call.arguments = {
        "component": "screen", "action": "region", "snapshot_id": snapshot, "region": [0, 0, .5, 1],
    }
    result = await desktop.run()
    assert not result.is_error and result.output["captured_at"] == parent["captured_at"]
    assert [frame["operation"] for frame in desktop.frames] == ["validate"]


@pytest.mark.parametrize("state", [
    "disabled", "no_runtime", "remote", "no_scope", "expired_reply",
    "invalid_region", "unknown_window", "unapproved_window",
])
async def test_ineligible_requests_never_ask_or_capture(desktop, monkeypatch, state):
    d = desktop
    if state == "disabled":
        d.settings["proactiveVisionChatEnabled"] = False
    elif state == "no_runtime":
        monkeypatch.setenv("NEKO_ROLE_RUNTIME", "0")
    elif state == "remote":
        monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: True)
    elif state == "no_scope":
        d.manager.websocket._neko_action_scope = ""
    elif state == "expired_reply":
        d.session._active_response_generation = None
    elif state == "invalid_region":
        d.call.arguments.update(action="region", region=[1, 0, 0, 1])
    else:
        _saved(d)
        target = "window:2" if state == "unknown_window" else "window:9"
        d.call.arguments.update(action="window", snapshot_id="snap", window_id=target)
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert not d.frames


@pytest.mark.parametrize("change", [
    "cancel", "interrupt", "expire", "reply", "generation", "settings", "revoke", "source",
    "socket_scope", "reload", "arguments", "handler", "snapshot_expiry",
])
async def test_stale_approval_cannot_capture(desktop, change):
    d = desktop
    if change == "snapshot_expiry":
        snapshot = await _approved_overview(d)
        saved = screen._state(d.manager)["images"][snapshot]
    job = await _offered(d)
    if change == "cancel":
        assert await d.session.cancel_response()
    elif change == "interrupt":
        runtime.interrupt(d.manager)
    elif change == "expire":
        action_confirm._open[d.frames[0]["task_id"]].deadline = asyncio.get_running_loop().time()
    elif change == "reply":
        d.session._active_reply_owner = object()
    elif change == "generation":
        d.manager._session_generation = 2
    elif change == "settings":
        d.settings["proactiveVisionEnabled"] = False
    elif change == "revoke":
        d.manager._proactive_vision_revocation_epoch = 1
    elif change == "source":
        d.manager._screen_inspection_scope_epoch = 1
    elif change == "socket_scope":
        d.manager.websocket._neko_action_scope = "renewed"
    elif change == "reload":
        d.manager._reload_generation = 2
    elif change == "arguments":
        d.call.arguments["region"] = [0, 0, .5, 1]
    elif change == "handler":
        d.manager.tool_registry.get("toolkit").handler = AsyncMock()
    else:
        saved["expires"] = 0
    if change in ("cancel", "interrupt"):
        await asyncio.wait_for(asyncio.shield(job), 2)
    assert await d.answer() == "not_taken"
    result = await asyncio.wait_for(job, 2)
    assert result.is_error and not result.images
    assert not any("operation" in frame for frame in d.frames)
    assert await d.answer() == "not_taken"


async def test_no_unbound_capture_even_with_open_settings(desktop):
    result = await screen.read_screen(desktop.manager)
    assert result["output"]["reason"] == "action_not_confirmed"
    assert not desktop.frames


async def test_correction_during_wait_bubble_is_not_a_new_proposal(desktop):
    d = desktop
    d.manager._turn_has_spoken = False

    async def replace(active):
        assert active
        d.manager._session_generation = 2

    d.manager._push_focus_thinking = replace
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert not d.frames


async def test_declined_registered_input_is_not_reopened_by_synthetic_interrupt(desktop):
    from main_logic.toolkit.turn_check import RegisteredUserTurn

    d = desktop
    manager = d.manager
    manager._user_turn_serial_by_speech_id = {manager.current_speech_id: manager._user_turn_serial}
    manager._registered_user_turn = RegisteredUserTurn(manager, manager.current_speech_id)
    job = await _offered(d)
    assert await d.answer("no") == "declined"
    assert (await asyncio.wait_for(job, 2)).is_error
    runtime.interrupt(manager, source="synthetic")
    d.call.call_id = "retry"
    assert (await asyncio.wait_for(d.run(), 1)).is_error
    assert len(d.frames) == 2


@pytest.mark.parametrize("change", ["cancel", "remote", "new_input"])
async def test_click_does_not_skip_last_permission_recheck(desktop, monkeypatch, change):
    d = desktop
    job = await _offered(d)

    async def load(*, strict):
        assert strict
        if change == "cancel":
            await d.session.cancel_response()
        elif change == "remote":
            monkeypatch.setattr(action_confirm, "is_remote_backend_deployment", lambda: True)
        else:
            d.manager._user_turn_serial += 1
        return d.settings

    monkeypatch.setattr("main_logic.core.aload_global_conversation_settings", load)
    assert await d.answer() == "not_taken"
    assert (await asyncio.wait_for(job, 2)).is_error
    assert not any("operation" in frame for frame in d.frames)


async def test_error_after_approval_is_not_success(desktop):
    d = desktop
    send = d.manager.websocket.send_json

    async def fail_capture(frame):
        if "operation" not in frame:
            return await send(frame)
        d.frames.append(frame)
        screen.resolve_response(d.manager, d.manager.websocket, {
            "request_id": frame["request_id"], "success": False, "error": "capture_failed",
        })

    d.manager.websocket.send_json = fail_capture
    job = await _offered(d)
    assert await d.answer() == "pending"
    result = await asyncio.wait_for(job, 2)
    assert result.is_error and not result.images and result.output["reason"] == "capture_failed"
    d.session.prepare_for_tool_images.assert_not_awaited()


async def _approved_overview(d):
    job = await _offered(d)
    assert await d.answer() == "pending"
    result = await asyncio.wait_for(job, 2)
    assert not result.is_error and result.output["windows"][0]["window_id"] == "window:9"
    d.overview_request_id = d.frames[-1]["request_id"]
    assert d.overview_request_id not in str(result.output)
    assert "window_confirmation_numbers" not in result.output
    d.frames.clear()
    d.first.clear()
    d.call = ToolCall(
        "toolkit", {"component": "screen", "action": "window", "snapshot_id": result.output["snapshot_id"],
                    "window_id": "window:9"}, "second", reply_owner=d.session._active_reply_owner,
    )
    return result.output["snapshot_id"]


@pytest.mark.parametrize("choice", ["yes", "no", "expire", "retarget"])
async def test_only_one_separate_window_confirmation_after_real_overview(desktop, choice):
    from main_logic.screen_confirmation import question

    d = desktop
    snapshot = await _approved_overview(d)
    job = await _offered(d)
    assert d.frames[0]["question"] is None
    private = d.frames[0]["window_confirmation"].copy()
    assert 0 < private.pop("expires_in_ms") <= action_confirm.CARD_SECONDS * 1000
    assert private == {
        "question": question("window", "en", "A", window_number=1),
        "overview_request_id": d.overview_request_id,
        "window_id": "window:9",
        "window_number": 1,
    }
    assert "synthetic-title" not in str(d.frames)
    assert not action_confirm.waiting_rows({"A": d.manager}, action_scope="page-A")
    if choice == "expire":
        action_confirm._open[d.frames[0]["task_id"]].deadline = asyncio.get_running_loop().time()
    if choice == "retarget":
        d.call.arguments["window_id"] = "window:10"
    receipt = await d.answer("no" if choice == "no" else "yes")
    result = await asyncio.wait_for(job, 2)
    if choice == "yes":
        assert receipt == "pending" and not result.is_error and result.output["parent_snapshot_id"] == snapshot
        assert [f["window_id"] for f in d.frames if "operation" in f] == ["window:9"]
        assert d.frames[-1]["overview_request_id"] == d.overview_request_id
        assert d.frames[-1]["request_id"] != d.overview_request_id
        assert d.overview_request_id not in str(result.output)
    else:
        assert receipt == ("declined" if choice == "no" else "not_taken")
        assert result.is_error and not result.images
        assert not any("operation" in frame for frame in d.frames)
    assert await d.answer() == "not_taken"
    d.frames.clear()
    for window_id in ("window:9", "window:10"):
        d.call.arguments["window_id"] = window_id
        assert (await asyncio.wait_for(d.run(), 2)).is_error
    d.call.arguments = {"component": "screen", "action": "overview"}
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert not d.frames


@pytest.mark.parametrize("window", [False, True])
async def test_permission_read_cannot_outlive_the_card_deadline(desktop, monkeypatch, window):
    d = desktop
    if window:
        await _approved_overview(d)
    job = await _offered(d)
    card = action_confirm._open[d.frames[0]["task_id"]]

    async def load(*, strict):
        assert strict
        # Simulate the real deadline elapsing between approval and the
        # return of the final, asynchronous permission read.
        card.deadline = asyncio.get_running_loop().time()
        return d.settings

    monkeypatch.setattr("main_logic.core.aload_global_conversation_settings", load)
    assert await d.answer() == "not_taken"
    result = await asyncio.wait_for(job, 2)
    assert result.is_error and not result.images
    assert not any("operation" in frame for frame in d.frames)


async def test_second_list_entry_requires_its_own_click_and_keeps_the_first_snapshot_private(desktop):
    from main_logic.screen_confirmation import question

    d = desktop
    d.ready_numbers = [2]
    snapshot = await _approved_overview(d)
    d.call.arguments["window_id"] = "window:10"
    job = await _offered(d)
    private = d.frames[0]["window_confirmation"]
    assert private["question"] == question("window", "en", "A", window_number=2)
    assert private["window_id"] == "window:10" and private["window_number"] == 2
    assert d.frames[0]["question"] is None
    assert snapshot not in str(d.frames) and "other" not in str(d.frames)
    assert await d.answer() == "pending"
    result = await asyncio.wait_for(job, 2)
    assert result.output["source_id"] == "window:10" and "window_after" not in result.output
    d.frames.clear()
    d.call.arguments.update(snapshot_id=result.output["snapshot_id"], window_id="window:9")
    assert (await asyncio.wait_for(d.run(), 2)).is_error
    assert not d.frames


@pytest.mark.parametrize("change", [
    "session", "connection", "reload", "controller", "input", "retired", "renamed", "uid",
])
async def test_delivery_rechecks_original_owner_after_vision_route(desktop, change):
    d = desktop
    route_checks = []
    original_owner = None

    async def prepare(*, abandon_if):
        nonlocal original_owner
        original_owner = screen._owner(d.manager)
        if change == "session":
            d.manager._session_generation = 2
        elif change == "connection":
            d.session._connection_generation = 2
        elif change == "reload":
            d.manager._reload_generation = 2
        elif change == "controller":
            d.manager.websocket._neko_action_scope = "new-controller"
        elif change == "retired":
            runtime.retire(d.manager)
        elif change == "renamed":
            d.manager.lanlan_name = "C"
        elif change == "uid":
            d.manager.character_basic_config["A"]["_reserved"]["character_uid"] = "b" * 32
        else:
            d.manager._user_turn_serial += 1
        route_checks.append(abandon_if())
        return True

    d.session.prepare_for_tool_images = prepare
    job = await _offered(d)
    assert await d.answer() == "pending"
    result = await asyncio.wait_for(job, 2)
    assert route_checks == [True]
    assert result.is_error and result.output["reason"] == "superseded" and not result.images
    assert not await d.session.screen_capture_still_valid(original_owner)
    assert not screen._state(d.manager)["images"]


@pytest.mark.parametrize("setting", ["0", "invalid"])
async def test_no_screen_when_confirmation_runtime_is_off_but_music_remains(desktop, monkeypatch, setting):
    d = desktop
    original = d.manager.tool_registry.get("toolkit")
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", setting)
    assert d.manager._register_toolkit_tool()
    legacy = d.manager.tool_registry.get("toolkit")
    assert legacy.parameters == original.metadata["realtime_definition"].parameters
    assert legacy.description == original.metadata["realtime_definition"].description
    assert legacy.parameters["properties"]["component"]["enum"] == ["music"]
    result = await asyncio.wait_for(d.run(), 2)
    assert result.is_error and result.output["reason"] == "action_not_confirmed"
    d.call.arguments = {"component": "music", "action": "status"}
    monkeypatch.setattr("main_logic.music_context.music_state_text", lambda _: "synthetic")
    music = await d.run()
    assert not music.is_error and music.output == {"observation": "synthetic"}
    assert not d.frames
    monkeypatch.delenv("NEKO_ROLE_RUNTIME")
    assert d.manager._register_toolkit_tool()
    restored = d.manager.tool_registry.get("toolkit")
    assert restored.parameters == original.parameters and restored.description == original.description
    d.call.arguments = {"component": "screen", "action": "overview"}
    job = await _offered(d)
    assert await d.answer("no") == "declined"
    assert (await asyncio.wait_for(job, 2)).is_error


async def test_window_grant_cannot_move_to_another_overview(desktop):
    d = desktop
    snapshot = await _approved_overview(d)
    screen._state(d.manager)["images"][snapshot]["overview_request_id"] = "b" * 32
    result = await asyncio.wait_for(d.run(), 2)
    assert result.is_error and not d.frames


@pytest.mark.parametrize("extra", [{}, {"window_id": "window:10"}])
async def test_legacy_or_different_window_click_cannot_authorize_window(desktop, extra):
    d = desktop
    await _approved_overview(d)
    job = await _offered(d)
    frame = d.frames[0]
    answer = await action_confirm.answer(
        frame["task_id"], {"question_id": frame["question_id"], "choice": "yes", **extra},
        {"A": d.manager}, action_scope=frame["action_scope"],
    )
    assert answer == "not_taken"
    assert (await asyncio.wait_for(job, 2)).is_error
    assert not any("operation" in f for f in d.frames)
    assert await d.answer() == "not_taken"


@pytest.mark.parametrize("numbers", [None, [], [2], True, [True], [1, 1], [1, 3], [2, 1], ["1"]])
async def test_missing_or_ineligible_window_ui_returns_without_waiting(desktop, numbers):
    d = desktop
    d.ready_numbers = numbers
    snapshot = await _approved_overview(d)
    result = await asyncio.wait_for(d.run(), 1)
    assert result.is_error and not result.images and result.output["reason"] == "action_not_confirmed"
    assert not d.frames
    # The already approved image remains available under the ordinary
    # source validation rules, even on a legacy desktop.
    d.call.arguments = {
        "component": "screen", "action": "region", "snapshot_id": snapshot, "region": [0, 0, .5, 1],
    }
    crop = await asyncio.wait_for(d.run(), 2)
    assert not crop.is_error and [f["operation"] for f in d.frames] == ["validate"]
