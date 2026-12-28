"""Native transcript admission, host ID rotation, then standalone tool events."""

from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import pytest

from main_logic import nekopower_enable as cards
from main_logic.core.tool_calling import ENABLE_NEKOPOWER_TOOL_NAME, TOOLKIT_TOOL_NAME
from main_logic.omni_realtime_client import OmniRealtimeClient, _gemini_support
from main_logic.role_runtime import composition, runtime
from main_logic.tool_calling import ToolRegistry
from main_logic.toolkit.turn_check import registered_user_turn
from tests.unit.test_core_game_route_memory_contract import _make_transcript_manager
from tests.unit.test_realtime_tool_ownership import _GeminiSession, _gemini_response, _wait_for_tool_tasks


async def _decline(manager):
    question = cards.waiting_card(manager.lanlan_name)
    assert question
    outcome = await manager.answer_enable_nekopower_card(question, choice="no")
    assert outcome == cards.DECLINED


@pytest.fixture
async def native(monkeypatch):
    monkeypatch.setattr(_gemini_support, "types", SimpleNamespace(FunctionResponse=SimpleNamespace))
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    monkeypatch.setattr("main_logic.core.tool_calling.is_remote_backend_deployment", lambda: False)
    monkeypatch.setattr(composition, "install", lambda owner: None)
    monkeypatch.setenv("NEKO_ROLE_RUNTIME", "1")
    monkeypatch.delenv("NEKO_DISABLE_BUILTIN_TOOLS", raising=False)
    manager = _make_transcript_manager()
    manager.user_language = "en"
    manager.input_mode = "voice"
    manager._fire_task = lambda coro: coro.close()
    manager._push_focus_thinking = AsyncMock()
    manager._clear_tts_pipeline = AsyncMock()
    manager.send_user_activity = AsyncMock()
    manager.submit_proactive_callback = Mock()
    manager._inject_pending_user_directives = AsyncMock()
    manager._dispatch_mini_game_invite_keyword = AsyncMock()
    manager.websocket = SimpleNamespace(send_json=AsyncMock())
    manager.character_basic_config = {"Lan": {"_reserved": {"character_uid": "a" * 32}}}
    manager.tool_registry = ToolRegistry()
    manager.agent_flags = {"agent_enabled": False}
    installed = manager._register_enable_nekopower_tool()
    assert installed
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gemini-live", api_type="gemini",
        get_host_turn_id=manager.read_current_speech_id, on_new_message=manager.handle_new_message,
        on_input_transcript=manager.handle_input_transcript,
        on_input_transcript_with_route=manager.handle_input_transcript,
    )
    client.on_tool_call = manager._make_tool_call_handler(client)
    session = client.ws = client._gemini_session = _GeminiSession()
    client._on_connection_attached()

    async def receive(*, call=None, start=False, activity=False, music=False, **content):
        event = _gemini_response(
            calls=((call, TOOLKIT_TOOL_NAME if music else ENABLE_NEKOPOWER_TOOL_NAME),) if call else (),
            vad_signal_type="VAD_SIGNAL_TYPE_SOS" if start else None,
        )
        if activity:
            event.voice_activity = SimpleNamespace(voice_activity_type="ACTIVITY_START")
        if music:
            event.tool_call.function_calls[0].args = {"component": "music", "action": "status"}
        if content:
            event.server_content = SimpleNamespace(model_turn=None, **content)
        await client._process_gemini_response(
            event, provider_session=session, connection_generation=client._connection_generation,
        )
        await _wait_for_tool_tasks(client)

    cards.reset_for_tests()
    try:
        yield manager, session, receive
    finally:
        await runtime.close_all([manager])
        cards.reset_for_tests()


@pytest.mark.parametrize("scope_only", [False, True])
async def test_gemini_standalone_tool_retry_after_click(native, scope_only):
    manager, session, receive = native
    previous = manager.current_speech_id
    await receive(input_transcription=SimpleNamespace(text="Synthetic input"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    assert manager.current_speech_id != previous
    assert manager._user_turn_serial == 1
    await receive(call="first")
    await _decline(manager)
    if scope_only:
        # Text submission or tool retirement can advance this without new speech.
        manager.session.note_user_turn_started()
    await receive(call="again")
    assert [row[0].id for row in session.tool_responses] == ["first", "again"]
    assert cards.waiting_card(manager.lanlan_name) is None
    assert registered_user_turn(manager).enable_declined
    assert not session.client_contents


@pytest.mark.parametrize("case", ["no_registration", "noop", "repeated", "rejected", "changed", "interrupted"])
async def test_gemini_does_not_guess_the_input_from_the_latest_serial(native, case):
    manager, _, receive = native
    if case in ("repeated", "rejected", "no_registration", "noop"):
        manager._note_user_turn(text="Previous")
    if case == "noop":
        manager._note_user_turn = Mock()
    if case == "rejected":
        manager._should_suppress_dirty_voice_transcript = lambda text: True
    if case == "no_registration":
        manager.session.on_input_transcript_with_route = AsyncMock(return_value=True)

    async def interrupt_before_rotation():
        if case == "changed":
            manager.current_speech_id = "another"
            manager._note_user_turn(text="Other input")
        elif case == "interrupted":
            manager.session.note_user_turn_started()

    manager.send_user_activity = interrupt_before_rotation
    await receive(input_transcription=SimpleNamespace(text="Synthetic input"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    assert manager.current_speech_id not in {"old-speech", "another"}
    assert registered_user_turn(manager) is None


@pytest.mark.parametrize("overlap", [False, True])
async def test_duplex_caption_then_first_reply_carries_only_its_accepted_input(native, monkeypatch, overlap):
    from tests.unit.test_gemini_duplex import Socket, setup, until

    manager, _, _ = native
    sock = Socket()
    client, _ = setup(monkeypatch, sock)
    manager.session = client
    client.on_new_message = manager.handle_new_message
    client.get_host_turn_id = manager.read_current_speech_id
    client.on_input_transcript_with_route = manager.handle_input_transcript
    client.on_tool_call = manager._make_tool_call_handler(client)
    client.set_tools(manager.tool_registry.all())
    await client.connect("synthetic")
    try:
        dialogue = client.ws.dialogue
        dialogue.transcript({"delta": "Synthetic input", "start_ms": 0, "end_ms": 10}, user=True)
        await dialogue.commit_input()
        original = registered_user_turn(manager)
        assert original is not None
        dialogue.transcript({"delta": "Reply", "start_ms": 20, "end_ms": 30}, user=False)
        await dialogue.flush_captions()
        assert manager.current_speech_id != "old-speech"
        if overlap:
            assert dialogue.speaking
            dialogue.transcript({"delta": "New input", "start_ms": 40, "end_ms": 50}, user=True)
            await dialogue.commit_input()
            dialogue.discard_output()
            dialogue.transcript({"delta": "Another reply", "start_ms": 60, "end_ms": 70}, user=False)
            await dialogue.flush_captions()
            current = registered_user_turn(manager)
            assert current is not None and current is not original
            assert not original.enable_declined
        else:
            current = original
        for index in (1, 2):
            client.ws._function_call(SimpleNamespace(
                call_id=str(index), name=ENABLE_NEKOPOWER_TOOL_NAME, arguments={},
            ))
            await until(lambda: len(sock.sent) >= index)
            if index == 1:
                await _decline(manager)
        assert cards.waiting_card(manager.lanlan_name) is None
        assert registered_user_turn(manager) is current and current.enable_declined
    finally:
        await client.close()


@pytest.mark.parametrize("start", ["absent", "before", "after"])
async def test_new_gemini_speech_can_call_a_tool_before_its_first_output(native, start):
    manager, session, receive = native
    if start == "before":
        await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="First input"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    first = registered_user_turn(manager)
    previous = manager.current_speech_id
    await receive(call="first")
    await _decline(manager)
    await receive(turn_complete=True)

    # Gemini admits the transcript only on the first model output. A standalone
    # function call can already belong to the new speech before that callback.
    if start == "before":
        await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="Second input"))
    if start == "after":
        await receive(start=True)
    assert manager.current_speech_id == previous and manager._user_turn_serial == 1
    await receive(call="second")
    assert [row[0].id for row in session.tool_responses] == ["first", "second"]
    question = cards.waiting_card(manager.lanlan_name)
    assert question
    assert cards.confirmation_ticket(manager.lanlan_name, question).turn is None
    assert first.enable_declined

    await receive(output_transcription=SimpleNamespace(text="Second reply"))
    second = registered_user_turn(manager)
    assert second is not None and second is not first and not second.enable_declined
    assert manager._user_turn_serial_by_speech_id[previous] == 1
    assert manager._user_turn_serial == 2
    assert not session.client_contents


@pytest.mark.parametrize("start", [False, True])
async def test_three_gemini_inputs_on_one_connection_get_separate_replies(native, start):
    manager, session, receive = native
    turns = []
    replies = {}
    for index in range(3):
        if start:
            await receive(start=True)
        await receive(input_transcription=SimpleNamespace(text="Synthetic input"))
        await receive(output_transcription=SimpleNamespace(text="Reply"))
        assert manager._user_turn_serial == index + 1
        replies[manager.current_speech_id] = index + 1
        assert len(replies) == index + 1
        assert replies.items() <= manager._user_turn_serial_by_speech_id.items()
        if index:
            await receive(call=f"ask-{index}")
            card = cards.waiting_card(manager.lanlan_name)
            assert card
            if index == 1:
                await _decline(manager)
                await receive(call="retry")
                assert cards.waiting_card(manager.lanlan_name) is None
        turn = registered_user_turn(manager)
        assert turn is not None and turn not in turns
        turns.append(turn)
        await receive(turn_complete=True)
    assert [turn.enable_declined for turn in turns] == [False, True, False]
    assert [row[0].id for row in session.tool_responses] == ["ask-1", "retry", "ask-2"]
    assert not session.client_contents


@pytest.mark.parametrize("case", ["session", "connection", "reload", "unregistered"])
async def test_an_old_reply_cannot_supply_a_new_voice_registration(native, case):
    manager, _, receive = native
    await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="Synthetic input"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    first = registered_user_turn(manager)
    assert first is not None
    first.enable_declined = True
    previous = manager.current_speech_id
    await receive(turn_complete=True)
    if case == "session":
        manager._session_generation = 2
    elif case == "connection":
        manager.session._connection_generation += 1
    elif case == "reload":
        manager._reload_generation = 2
    elif case == "unregistered":
        manager._note_user_turn = Mock()
    await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="Synthetic input"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    assert manager.current_speech_id != previous
    assert manager._user_turn_serial_by_speech_id[previous] == 1
    assert registered_user_turn(manager) is None


@pytest.mark.parametrize("timing", [
    "absent", "before", "late_sos", "late_activity", "late_interrupt", "during_open", "start_and_open",
])
async def test_gemini_tool_before_speech_output_counts_only_for_its_input(native, timing):
    manager, session, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    previous = manager.current_speech_id
    await receive(turn_complete=True)
    if timing in ("before", "start_and_open"):
        await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="Is music playing?"))
    if timing in ("during_open", "start_and_open"):
        # The host can yield while clearing TTS, before assigning a reply ID.
        manager.send_user_activity = lambda: receive(call="lookup", music=True)
    else:
        await receive(call="lookup", music=True)
        if timing in ("late_sos", "late_activity", "late_interrupt"):
            # The provider already received the result before this signal.
            assert [row[0].id for row in session.tool_responses] == ["lookup"]
            await receive(
                start=timing == "late_sos", activity=timing == "late_activity",
                interrupted=timing == "late_interrupt",
            )
    await receive(output_transcription=SimpleNamespace(text="Second reply"))
    (entry,) = manager._turn_toolkit_outcomes
    assert entry[0] == "music.status"
    old, current = {}, {}
    manager._note_turn_toolkit_state(old, speech_id=previous)
    manager._note_turn_toolkit_state(current, speech_id=manager.current_speech_id)
    assert current == {"user_turn_serial": 2, "toolkit_called": True}
    assert old == {"user_turn_serial": 1}
    assert entry.user_turn_serial == 2


@pytest.mark.parametrize("case", ["empty", "only_scope", "whitespace", "rejected_interruption"])
async def test_gemini_completion_without_new_words_does_not_clear_decline(native, case):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    await receive(call="ask")
    await _decline(manager)
    await receive(turn_complete=True)
    if case == "only_scope":
        manager.session.note_user_turn_started()
    elif case == "whitespace":
        await receive(input_transcription=SimpleNamespace(text="   "))
    elif case == "rejected_interruption":
        manager._should_suppress_dirty_voice_transcript = lambda text: True
        await receive(interrupted=True, input_transcription=SimpleNamespace(text="Echo"))
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None


@pytest.mark.parametrize("case", ["interrupted", "greeting"])
async def test_gemini_new_reply_registers_after_interruption_or_greeting(native, case):
    manager, _, receive = native
    if case == "interrupted":
        await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    previous = manager.current_speech_id
    if case == "greeting":
        manager._assistant_turn_speech_id = previous
        await receive(turn_complete=True)
        await receive(input_transcription=SimpleNamespace(text="Now"))
    else:
        await receive(input_transcription=SimpleNamespace(text="Now"), interrupted=True)
    await receive(output_transcription=SimpleNamespace(text="New reply"))
    assert manager.current_speech_id != previous
    await receive(call="ask")
    await _decline(manager)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    assert registered_user_turn(manager, previous) is None


async def test_reconnected_gemini_binds_new_input_only_to_its_own_reply(native):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    old = registered_user_turn(manager)
    old.enable_declined = True
    previous = manager.current_speech_id
    await receive(turn_complete=True)
    manager.session._on_connection_attached()
    assert registered_user_turn(manager) is None
    await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(output_transcription=SimpleNamespace(text="New reply"))
    current = registered_user_turn(manager)
    assert current is not None and current is not old and not current.enable_declined
    assert registered_user_turn(manager, previous) is None
    assert manager._user_turn_serial_by_speech_id[previous] == 1
    await receive(call="ask-new")
    await _decline(manager)
    await receive(call="retry-new")
    assert cards.waiting_card(manager.lanlan_name) is None


async def test_gemini_late_input_does_not_move_tool_of_ongoing_reply(native):
    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    await receive(input_transcription=SimpleNamespace(text="Trailing words"))
    await receive(call="lookup", music=True)
    (lookup,) = manager._turn_toolkit_outcomes
    message = {}
    manager._note_turn_toolkit_state(message, speech_id=manager.current_speech_id)
    assert message == {"user_turn_serial": 1, "toolkit_called": True}
    assert lookup.user_turn_serial == 1


@pytest.mark.parametrize("late_start", [False, True])
async def test_gemini_first_tool_cannot_pin_an_unregistered_id(native, late_start):
    manager, session, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    await receive(input_transcription=SimpleNamespace(text="Is there music?"))
    await receive(call="lookup", music=True)
    if late_start:
        assert [row[0].id for row in session.tool_responses] == ["lookup"]
        await receive(start=True)
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    assert registered_user_turn(manager) is not None
    message = {}
    manager._note_turn_toolkit_state(message, speech_id=manager.current_speech_id)
    assert message == {"user_turn_serial": 1, "toolkit_called": True}
