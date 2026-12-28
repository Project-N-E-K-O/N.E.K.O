"""Only a new input registration or its verified continuation can identify a turn."""

import asyncio
from contextvars import ContextVar
from types import SimpleNamespace

import pytest

from main_logic import core, nekopower_enable, screen_inspection
from main_logic.core import tool_calling
from main_logic.role_runtime import settings
from main_logic.session_state import SessionStateMachine
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry
from main_logic.toolkit import turn_check


class _Client:
    pass


def _manager(name="Lan"):
    manager = core.LLMSessionManager.__new__(core.LLMSessionManager)
    manager.state = SessionStateMachine(lanlan_name=name)
    manager.lanlan_name = name
    manager.session = _Client()
    manager.current_speech_id = "first"
    manager._tool_call_turn_ids = {}
    manager._turn_dispatcher = SimpleNamespace(note_user_message=lambda **kwargs: None)
    manager._note_user_turn(text="synthetic")
    return manager


def _continue(manager, target, *, owner="user"):
    previous = manager.current_speech_id
    manager._remember_bounded("_tool_call_turn_ids", previous, owner)
    manager.current_speech_id = target
    manager._link_tool_continuation(previous, target)


def test_same_input_and_verified_continuations_share_one_local_identity():
    manager = _manager()
    original = turn_check.registered_user_turn(manager)
    assert original is not None
    assert turn_check.registered_user_turn(_manager("B")) is not original
    assert not original.screen_offered and not original.enable_declined
    original.enable_declined = True
    assert not original.screen_offered
    original.screen_offered = True
    for index in range(40):
        _continue(manager, str(index))
        assert turn_check.registered_user_turn(manager) is original
    assert turn_check.registered_user_turn(manager, "first") is None
    assert len(manager._user_turn_serial_by_speech_id) == 32
    manager.current_speech_id = "next"
    manager._note_user_turn(text="synthetic")
    fresh = turn_check.registered_user_turn(manager)
    assert fresh is not original and not fresh.enable_declined and not fresh.screen_offered
    assert turn_check.registered_user_turn(manager, "39") is None


@pytest.mark.parametrize("pin", [True, False])
def test_tool_pinning_unknown_parent_and_continuation_do_not_register_an_input(pin):
    manager = _manager()
    manager.current_speech_id = "unregistered"
    if pin:
        assert turn_check.user_turn_serial_of(manager, "unregistered", pin=True) == 1
    _continue(manager, "continued")
    assert turn_check.user_turn_serial_is_noted(manager, "continued")
    assert turn_check.user_turn_serial_of(manager, "continued") == 1
    assert turn_check.registered_user_turn(manager) is None
    assert turn_check.registered_user_turn(manager, "first") is None


def test_transcript_before_rotation_invalidates_old_proof_without_relabeling_old_reply():
    manager = _manager()
    manager._note_user_turn(text="synthetic")
    assert turn_check.user_turn_serial_of(manager, "first") == 1
    assert turn_check.registered_user_turn(manager) is None
    manager.current_speech_id = "after-transcript"
    assert turn_check.user_turn_serial_of(manager, "after-transcript", pin=True) == 2
    assert turn_check.registered_user_turn(manager) is None


@pytest.mark.parametrize("change", ["session", "connection", "generation", "reload", "role", "uid", "assistant"])
def test_identity_never_crosses_a_session_role_or_non_user_reply(change):
    manager = _manager()
    if change == "session":
        manager.session = _Client()
    elif change == "connection":
        manager.session._connection_generation = 2
    elif change == "generation":
        manager._session_generation = 2
    elif change == "uid":
        manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    elif change == "reload":
        manager._reload_generation = 1
    elif change == "role":
        manager.lanlan_name = "B"
    else:
        manager._assistant_turn_speech_id = manager.current_speech_id
    assert turn_check.registered_user_turn(manager) is None
    _continue(manager, "other")
    assert turn_check.registered_user_turn(manager) is None


def test_a_non_user_continuation_does_not_gain_proof_when_its_owner_record_expires():
    manager = _manager()
    _continue(manager, "not-user", owner="her")
    assert turn_check.registered_user_turn(manager) is None
    for index in range(32):
        manager._remember_bounded("_tool_call_turn_ids", str(index), "user")
    assert turn_check.registered_user_turn(manager) is None


def test_unknown_id_cannot_replace_proven_id_then_reuse_its_identity():
    manager = _manager()
    turn_check.carry_user_turn_serial(manager, "unknown", "first", pin_unknown=True)
    assert turn_check.user_turn_serial_of(manager, "first") == 1
    assert turn_check.registered_user_turn(manager) is None


@pytest.mark.parametrize("screen", [True, False])
@pytest.mark.parametrize("cancel", [True, False])
async def test_dispatch_captures_before_wait_and_resets_host_only_context(monkeypatch, screen, cancel):
    manager = _manager()
    monkeypatch.setattr(settings, "enabled", lambda: screen)
    manager.tool_registry = ToolRegistry()
    manager._turn_toolkit_outcomes = []
    manager._turn_provisional_acts = set()
    manager._is_screen_toolkit_call = lambda call: screen
    module = screen_inspection if screen else nekopower_enable
    name = tool_calling.TOOLKIT_TOOL_NAME if screen else tool_calling.ENABLE_NEKOPOWER_TOOL_NAME
    var = ContextVar("test_call", default=None)
    binding = object()
    phases = []

    def capture(host, session, call):
        assert host is manager and session is manager.session
        phases.append(("capture", host.current_speech_id))
        return binding

    async def wait_bubble(enabled):
        phases.append(("wait", var.get()))
        manager.current_speech_id = "new"

    async def handle(arguments):
        phases.append(("run", var.get(), arguments))
        if cancel:
            raise asyncio.CancelledError
        return "ok"

    manager._push_focus_thinking = wait_bubble
    monkeypatch.setattr(module, "capture_call", capture)
    monkeypatch.setattr(module, "screen_call" if screen else "enable_call", var)
    monkeypatch.setattr(screen_inspection, "_owner", lambda host: ("test",))
    manager.tool_registry.register(ToolDefinition(name, "", handler=handle, metadata={"source": "builtin"}))
    call = ToolCall(name, {}, call_id="synthetic")
    if cancel:
        with pytest.raises(asyncio.CancelledError):
            await manager._on_tool_call(call)
    else:
        result = await manager._on_tool_call(call)
        assert result.output == "ok"
    assert phases == [("capture", "first"), ("wait", None), ("run", binding, {})]
    assert var.get() is None


@pytest.mark.parametrize("swap", [True, False])
async def test_plugin_named_enable_does_not_capture_or_hand_off_to_builtin(monkeypatch, swap):
    manager = _manager()
    monkeypatch.setattr(settings, "enabled", lambda: False)
    manager.tool_registry = ToolRegistry()
    name = tool_calling.ENABLE_NEKOPOWER_TOOL_NAME
    calls = []

    async def execute(arguments):
        calls.append("ran")
        return "ok"

    async def change_holder(enabled):
        if swap:
            manager.tool_registry.register(ToolDefinition(name, "", handler=execute, metadata={"source": "builtin"}))

    manager._push_focus_thinking = change_holder
    manager.tool_registry.register(ToolDefinition(name, "", handler=execute, metadata={"source": "plugin:synthetic"}))
    monkeypatch.setattr(nekopower_enable, "capture_call", lambda *args: calls.append("captured"))
    result = await manager._on_tool_call(ToolCall(name, {}, call_id="synthetic"))
    assert calls == ([] if swap else ["ran"])
    assert result.is_error is swap


def test_repinning_an_evicted_id_does_not_revive_a_registration():
    manager = _manager()
    for index in range(32):
        turn_check.user_turn_serial_of(manager, str(index), pin=True)
    assert turn_check.user_turn_serial_of(manager, "first", pin=True) == 1
    assert turn_check.registered_user_turn(manager) is None


def test_manager_does_not_keep_retired_provider_alive():
    from weakref import ref

    manager = _manager()
    old = ref(manager.session)
    manager.session = _Client()
    assert old() is None
