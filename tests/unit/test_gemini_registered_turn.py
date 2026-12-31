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
            event.server_content = SimpleNamespace(**{"model_turn": None, **content})
        await client._process_gemini_response(
            event, provider_session=client._gemini_session, connection_generation=client._connection_generation,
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


@pytest.mark.parametrize("start", ["absent", "before", "after", "tail"])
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
    if start == "tail":
        await receive(input_transcription=SimpleNamespace(text=" delayed fragment"))
    await receive(turn_complete=True)
    if start == "tail":
        # The fragment alone is not a new request.
        await receive(call="continuation")
        assert cards.waiting_card(manager.lanlan_name) is None

    # Gemini admits the transcript only on the first model output. A standalone
    # function call can already belong to the new speech before that callback.
    if start == "before":
        await receive(start=True)
    await receive(input_transcription=SimpleNamespace(text="Second input"))
    if start == "after":
        await receive(start=True)
    assert manager.current_speech_id == previous and manager._user_turn_serial == 1
    await receive(call="second")
    expected = ["first", "continuation", "second"] if start == "tail" else ["first", "second"]
    assert [row[0].id for row in session.tool_responses] == expected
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


@pytest.mark.parametrize("case", [
    "interrupted", "greeting", "split", "split_complete", "late_sos", "late_activity", "split_and_sos",
])
async def test_gemini_new_reply_registers_after_interruption_or_greeting(native, case):
    manager, _, receive = native
    if case != "greeting":
        await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    previous = manager.current_speech_id
    if case == "greeting":
        manager._assistant_turn_speech_id = previous
        await receive(turn_complete=True)
        await receive(input_transcription=SimpleNamespace(text="Now"))
    else:
        await receive(input_transcription=SimpleNamespace(text="Now"), interrupted=True)
        if case == "split_complete":
            await receive(turn_complete=True)
        if case in ("late_sos", "late_activity", "split_and_sos"):
            await receive(start=case != "late_activity", activity=case == "late_activity")
        if case in ("split", "split_complete", "split_and_sos"):
            await receive(input_transcription=SimpleNamespace(text=" please continue"))
    await receive(output_transcription=SimpleNamespace(text="New reply"))
    assert manager.current_speech_id != previous
    await receive(call="ask")
    await _decline(manager)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    assert registered_user_turn(manager, previous) is None
    assert manager._user_turn_serial == (1 if case == "greeting" else 2)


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


async def _prepare_independent_input(manager, *, turn_id=1):
    from main_logic.voice_turn.contracts import VoiceIngressToken, VoiceTurnToken

    manager._ensure_asr_runtime_state()
    manager._voice_lease_owner = "core"
    ingress = VoiceIngressToken(1, "synthetic", 1, 1, 1)
    manager._ingress_token_matches = lambda token: token == ingress
    token = VoiceTurnToken(ingress, turn_id)
    prepared = await manager._prepare_core_voice_turn(token, session_ref=manager.session)
    assert prepared
    accepted = await manager.handle_input_transcript("Synthetic voice", source="independent_asr")
    assert accepted


async def _submit_independent_input(manager):
    await _prepare_independent_input(manager)
    await manager._submit_core_voice_turn("Synthetic voice", turn_id="asr-1-1")


@pytest.mark.parametrize("ask_before_output", [False, True])
async def test_gemini_external_asr_decline_follows_the_submitted_input(native, ask_before_output):
    manager, session, receive = native
    await _submit_independent_input(manager)
    original = registered_user_turn(manager)
    previous = manager.current_speech_id
    assert original is not None
    if ask_before_output:
        await receive(call="ask")
        await _decline(manager)
    await receive(output_transcription=SimpleNamespace(text="External reply"))
    assert manager.current_speech_id != previous
    if not ask_before_output:
        await receive(call="ask")
        await _decline(manager)
    await receive(call="retry")
    assert session.client_contents == [True]
    assert cards.waiting_card(manager.lanlan_name) is None
    assert registered_user_turn(manager) is original and original.enable_declined


async def _submit_gemini_image_turn(native, monkeypatch, *, new_input):
    from main_logic.omni_realtime_client import _responses
    from tests.unit.test_external_visual_delivery import DUMMY_IMAGE_B64

    manager, session, _ = native
    await _prepare_independent_input(manager)
    original = registered_user_turn(manager)
    assert original is not None
    submitted = manager.current_speech_id

    async def fit(images, _budget):
        if new_input:
            await _prepare_independent_input(manager, turn_id=2)
        return images, None

    monkeypatch.setattr(_responses, "fit_images_to_turn_budget", fit)
    await manager.session.submit_multimodal_turn(
        "Synthetic voice", DUMMY_IMAGE_B64, turn_id="asr-1-1", visual_still_owned=lambda: not new_input,
    )
    assert session.client_contents == [True]
    return original, submitted


@pytest.mark.parametrize("new_input", [False, True])
@pytest.mark.parametrize("ask_before_output", [False, True])
async def test_gemini_image_wait_keeps_only_the_submitted_input(native, monkeypatch, new_input, ask_before_output):
    manager, _, receive = native
    original, _ = await _submit_gemini_image_turn(native, monkeypatch, new_input=new_input)
    live = registered_user_turn(manager)
    assert live is not None
    if new_input:
        assert live.serial != original.serial
    else:
        assert live is original
    if ask_before_output:
        await receive(call="early")
        await _decline(manager)
        if new_input:
            assert not live.enable_declined
        else:
            assert original.enable_declined
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    if new_input:
        assert registered_user_turn(manager) is None
    else:
        assert registered_user_turn(manager) is original
        if not ask_before_output:
            await receive(call="ask")
            await _decline(manager)
        await receive(call="retry")
        assert cards.waiting_card(manager.lanlan_name) is None


@pytest.mark.parametrize("pending", [False, True])
async def test_gemini_image_wait_counts_tool_for_submitted_input(native, monkeypatch, pending):
    from main_logic.omni_realtime_client import TranscriptRotation

    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    original, submitted = await _submit_gemini_image_turn(native, monkeypatch, new_input=True)
    newer = manager.current_speech_id
    assert newer != submitted
    if pending:
        await receive(input_transcription=SimpleNamespace(text="Next input"))
        assert TranscriptRotation.pending(manager.session) is not None

    await receive(call="lookup", music=True)
    (entry,) = manager._turn_toolkit_outcomes
    assert entry[0] == "music.status"
    first, second = {}, {}
    manager._note_turn_toolkit_state(first, speech_id=submitted)
    manager._note_turn_toolkit_state(second, speech_id=newer)
    assert (first, second) == (
        {"user_turn_serial": original.serial, "toolkit_called": True},
        {"user_turn_serial": original.serial + 1},
    )


async def test_gemini_evicted_submission_cannot_pin_the_next_input(native, monkeypatch):
    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    _, submitted = await _submit_gemini_image_turn(native, monkeypatch, new_input=True)
    del manager._user_turn_serial_by_speech_id[submitted]
    await receive(call="lookup", music=True)
    current = {}
    manager._note_turn_toolkit_state(current, speech_id=manager.current_speech_id)
    assert current == {"user_turn_serial": 2}
    assert submitted not in manager._user_turn_serial_by_speech_id


async def test_gemini_empty_submission_id_keeps_current_tool_accounting(native, monkeypatch):
    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    monkeypatch.setattr(manager.session, "get_host_turn_id", None)
    await _submit_independent_input(manager)
    assert manager.session._gemini_external_outcome_token.speech_id is None
    await receive(call="lookup", music=True)
    current = {}
    manager._note_turn_toolkit_state(current, speech_id=manager.current_speech_id)
    assert current == {"user_turn_serial": 1, "toolkit_called": True}


def _arm_gemini_reconnect(client, *, during_wait=None, replacement=None):
    context = client._gemini_context_manager = AsyncMock()
    client.instructions = "Synthetic role"
    if client._gemini_external_outcome_token is None:
        client._gemini_external_outcome_token = object()

    async def reconnect(*args, **kwargs):
        if during_wait is not None:
            during_wait()
        client.ws = client._gemini_session = replacement or _GeminiSession()
        client._fatal_error_occurred = False
        client._on_connection_attached()

    client.connect = reconnect
    return context


@pytest.mark.parametrize("finished", [False, True], ids=["barge_in", "after_reply"])
async def test_gemini_external_asr_keeps_displayed_enable_card(native, monkeypatch, finished):
    import asyncio

    from main_routers import agent_router as router
    from tests.unit.test_realtime_tool_ownership import _GeminiReceiveSession

    manager, _, receive = native
    manager._init_session_lifecycle_state()
    manager.is_active = True
    client = manager.session
    manager._bind_session_lifecycle_callbacks(client)
    switch = AsyncMock(return_value="")
    monkeypatch.setattr(router, "get_session_manager", lambda: {"Lan": manager})
    monkeypatch.setattr(router, "_switch_nekopower_on", switch)
    manager.message_handler_task = None
    try:
        await _submit_independent_input(manager)
        await receive(output_transcription=SimpleNamespace(text="First reply"))
        await receive(call="ask")
        question = cards.waiting_card("Lan")
        assert question
        assert client._gemini_external_outcome_token is not None
        _arm_gemini_reconnect(client, replacement=_GeminiReceiveSession())
        if finished:
            await receive(turn_complete=True)

        previous = client._connection_generation
        await _prepare_independent_input(manager, turn_id=2)
        assert manager.session is client
        assert client._connection_generation == previous + (0 if finished else 1)
        assert cards.waiting_card("Lan") == question
        switch.assert_not_awaited()

        answer = {"question_id": question, "choice": "yes"}
        result = await router.proxy_commission_answer(cards.task_id_for("Lan"), answer)
        assert result == {"success": True, "outcome": cards.ACCEPTED}
        replay = await router.proxy_commission_answer(cards.task_id_for("Lan"), answer)
        assert replay.status_code == 409
        switch.assert_awaited_once_with(manager, "Lan")
    finally:
        task = manager.message_handler_task
        if task is not None:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


async def _submit_across_reconnect(manager, *, during_wait=None, replacement=None):
    """A predecessor becomes outstanding between ASR preparation and send."""
    await _prepare_independent_input(manager)
    client = manager.session
    previous = client._connection_generation
    original = registered_user_turn(manager)
    assert original is not None
    context = _arm_gemini_reconnect(client, during_wait=during_wait, replacement=replacement)
    await manager._submit_core_voice_turn("Synthetic voice", turn_id="asr-1-1")
    context.__aexit__.assert_awaited_once()
    assert client._connection_generation == previous + 1
    assert client._gemini_session.client_contents == [True]
    return original


@pytest.mark.parametrize("ask_before_output", [False, True])
async def test_gemini_asr_reconnect_before_send_keeps_one_input(native, ask_before_output):
    manager, old_session, receive = native
    original = await _submit_across_reconnect(manager)
    assert not old_session.client_contents
    if ask_before_output:
        await receive(call="early")
        await _decline(manager)
    await receive(output_transcription=SimpleNamespace(text="New connection reply"))
    if not ask_before_output:
        await receive(call="ask")
        await _decline(manager)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    current = registered_user_turn(manager)
    assert current is not None and current.serial == original.serial
    assert current is not original and not original.enable_declined and current.enable_declined
    assert current.connection_generation == manager.session._connection_generation
    assert [row[0].id for row in manager.session._gemini_session.tool_responses] == [
        "early" if ask_before_output else "ask", "retry",
    ]


@pytest.mark.parametrize("change", ["input", "role", "reload", "session", "serial", "unregistered"])
async def test_gemini_submit_wait_cannot_claim_a_different_input_or_owner(native, change):
    manager, _, receive = native

    def replace_owner():
        if change == "input":
            manager.current_speech_id = "newer"
            manager._note_user_turn(text="Another request")
        elif change == "role":
            manager.character_basic_config["Lan"]["_reserved"]["character_uid"] = "b" * 32
        elif change == "reload":
            manager._reload_generation = 2
        elif change == "session":
            manager._session_generation = 2
        elif change == "serial":
            manager._user_turn_serial += 1
        else:
            # Accounting alone cannot attest to the original admission.
            manager._registered_user_turn = None

    await _submit_across_reconnect(manager, during_wait=replace_owner)
    assert registered_user_turn(manager) is None
    await receive(output_transcription=SimpleNamespace(text="Delayed reply"))
    assert registered_user_turn(manager) is None


async def test_gemini_submit_wait_cannot_copy_an_old_connection_refusal(native):
    manager, _, receive = native

    def mark_previous():
        registered_user_turn(manager).enable_declined = True

    original = await _submit_across_reconnect(manager, during_wait=mark_previous)
    await receive(call="new")
    assert original.enable_declined and cards.waiting_card(manager.lanlan_name)
    assert not registered_user_turn(manager).enable_declined
    await _decline(manager)
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None


@pytest.mark.parametrize("change", ["other_input", "settled", "reconnected", "proactive"])
async def test_gemini_external_marker_does_not_bind_an_unrelated_reply(native, change):
    manager, _, receive = native
    await _submit_independent_input(manager)
    if change == "other_input":
        manager.current_speech_id = "newer"
        manager._note_user_turn(text="Independent new request")
    elif change == "settled":
        await receive(turn_complete=True)
    elif change == "reconnected":
        manager.session._on_connection_attached()
    else:
        manager._assistant_turn_speech_id = manager.current_speech_id
    before = manager.current_speech_id
    await receive(output_transcription=SimpleNamespace(text="Unrelated reply"))
    assert manager.current_speech_id != before
    assert registered_user_turn(manager) is None


@pytest.mark.parametrize("change", ["other_input", "reconnected", "cancelled"])
async def test_gemini_interrupted_registration_cannot_outlive_its_owner(native, change):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    await receive(input_transcription=SimpleNamespace(text="Interrupting"), interrupted=True)
    if change == "other_input":
        manager.current_speech_id = "other"
        manager._note_user_turn(text="Newer request")
    elif change == "reconnected":
        manager.session._on_connection_attached()
    else:
        manager.session.note_user_turn_started()
    await receive(start=True)
    await receive(output_transcription=SimpleNamespace(text="Next"))
    assert registered_user_turn(manager) is None


@pytest.mark.parametrize("click_before", [False, True])
async def test_early_gemini_decline_covers_only_the_same_input(native, click_before):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="A request"))
    await receive(call="early")
    card = cards.waiting_card(manager.lanlan_name)
    assert card
    if click_before:
        await _decline(manager)
    await receive(start=True)
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    if not click_before:
        await _decline(manager)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    await receive(turn_complete=True)
    await receive(input_transcription=SimpleNamespace(text="Another request"))
    await receive(call="next")
    assert cards.waiting_card(manager.lanlan_name)


@pytest.mark.parametrize("case", ["lookup", "decline", "different_item", "next_input"])
async def test_server_vad_tool_before_final_does_not_take_the_transcript_id(native, case):
    import asyncio

    from tests.unit.test_realtime_tool_ownership import _QueueSocket, _raw_tool_event

    manager, _, _ = native
    installed = manager._register_toolkit_tool()
    assert installed
    client = manager.session = OmniRealtimeClient(
        "wss://example.invalid/realtime", "test-key", model="gpt-realtime", api_type="gpt",
        get_host_turn_id=manager.read_current_speech_id, on_new_message=manager.handle_new_message,
        on_input_transcript_with_route=manager.handle_input_transcript,
    )
    client._has_server_vad = True
    client.on_tool_call = manager._make_tool_call_handler(client)
    socket = client.ws = _QueueSocket()
    client._on_connection_attached()
    receiver = asyncio.create_task(client.handle_messages())
    try:
        socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "voice"})
        socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "voice"})
        socket.feed({"type": "response.created", "response": {"id": "reply"}})
        event = _raw_tool_event("early", response_id="reply")
        if case == "lookup":
            event.update(name=TOOLKIT_TOOL_NAME, arguments='{"component":"music","action":"status"}')
        else:
            event.update(name=ENABLE_NEKOPOWER_TOOL_NAME, arguments="{}")
        socket.feed(event)
        socket.feed({"type": "response.done", "response": {"id": "reply", "status": "completed"}})
        await asyncio.wait_for(socket.send_observed.wait(), 2)
        await _wait_for_tool_tasks(client)
        if case == "lookup":
            assert manager._turn_toolkit_outcomes[0][0] == "music.status"
        else:
            await _decline(manager)
        assert registered_user_turn(manager) is None
        if case == "next_input":
            socket.feed({"type": "input_audio_buffer.speech_started", "item_id": "next"})
            socket.feed({"type": "input_audio_buffer.speech_stopped", "item_id": "next"})
        socket.feed({
            "type": "conversation.item.input_audio_transcription.completed",
            "item_id": {"different_item": "other", "next_input": "next"}.get(case, "voice"),
            "transcript": "Synthetic voice request",
        })
    finally:
        socket.finish()
        await asyncio.wait_for(receiver, 2)
    assert manager._user_turn_serial == 1
    turn = registered_user_turn(manager)
    assert turn is not None and turn.enable_declined is (case == "decline")
    if case == "lookup":
        assert manager._turn_toolkit_outcomes[0].user_turn_serial == 1


@pytest.mark.parametrize("change", ["role", "reload", "session", "connection"])
async def test_early_decline_cannot_follow_a_new_owner(native, change):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="A request"))
    await receive(call="early")
    await _decline(manager)
    if change == "role":
        manager.character_basic_config["Lan"]["_reserved"]["character_uid"] = "b" * 32
    elif change == "reload":
        manager._reload_generation = 2
    elif change == "session":
        manager._session_generation = 2
    else:
        manager.session._on_connection_attached()
        await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    current = registered_user_turn(manager)
    assert current is None or not current.enable_declined


@pytest.mark.parametrize("spoken", [False, True], ids=["tool_only", "spoken"])
@pytest.mark.parametrize("signal", ["start", "activity", "words", "together", "tool_first", "activity_tool_first"])
async def test_gemini_completion_keeps_retry_but_not_next_input(native, signal, spoken):
    manager, session, receive = native
    await receive(input_transcription=SimpleNamespace(text="First request"))
    if spoken:
        await receive(output_transcription=SimpleNamespace(text="First reply"))
    await receive(call="ask")
    await _decline(manager)
    await receive(turn_complete=True)
    await receive(call="same-request")
    assert cards.waiting_card(manager.lanlan_name) is None
    tool_first = signal in ("tool_first", "activity_tool_first")
    if signal in ("start", "tool_first"):
        await receive(start=True)
    elif signal in ("activity", "activity_tool_first"):
        await receive(activity=True)
    if not tool_first:
        await receive(start=signal == "together", input_transcription=SimpleNamespace(text="New request"))
    await receive(call="next-request")
    assert [row[0].id for row in session.tool_responses] == ["ask", "same-request", "next-request"]
    assert cards.waiting_card(manager.lanlan_name)
    await _decline(manager)
    if tool_first:
        await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    assert registered_user_turn(manager).enable_declined


@pytest.mark.parametrize("onset, boundary", [
    ("none", "interrupt"),
    ("none", "mixed_terminal"),
    ("none", "complete"),
    ("none", "transcript_complete"),
    *((signal, boundary) for signal in ("start", "activity")
      for boundary in ("interrupt", "late_start", "complete", "transcript_complete")),
])
async def test_gemini_barge_in_does_not_inherit_previous_refusal(native, onset, boundary):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First request"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    await receive(call="first")
    await _decline(manager)
    previous = registered_user_turn(manager)
    assert previous is not None and previous.enable_declined

    if boundary == "late_start":
        await receive(interrupted=True)
    if onset != "none":
        await receive(**{onset: True})
    if boundary == "transcript_complete":
        await receive(input_transcription=SimpleNamespace(text="Next request" if onset != "none" else "tail"))
    if boundary in ("interrupt", "mixed_terminal"):
        await receive(interrupted=True, turn_complete=boundary == "mixed_terminal")
    elif boundary != "late_start":
        await receive(turn_complete=True)

    await receive(call="next")
    if onset == "none" and boundary in ("complete", "transcript_complete"):
        # Completion or trailing transcription alone must not clear a refusal.
        assert cards.waiting_card(manager.lanlan_name) is None
        return

    assert cards.waiting_card(manager.lanlan_name)
    await _decline(manager)
    if boundary != "transcript_complete":
        await receive(input_transcription=SimpleNamespace(text="Next request"))
    await receive(output_transcription=SimpleNamespace(text="Next reply"))
    current = registered_user_turn(manager)
    assert current is not None and current is not previous and current.enable_declined


@pytest.mark.parametrize("with_words", [False, True])
@pytest.mark.parametrize("signal", ["words", "start", "activity"])
async def test_tool_only_barge_in_finishes_before_next_request(native, signal, with_words):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    words = SimpleNamespace(text="Interrupting") if with_words else None
    await receive(interrupted=True, input_transcription=words)
    await receive(call="ask")
    await _decline(manager)
    await receive(turn_complete=True)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None

    if signal != "words":
        await receive(**{signal: True})
    await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(call="new")
    question = cards.waiting_card(manager.lanlan_name)
    assert question
    ticket = cards.confirmation_ticket(manager.lanlan_name, question)
    await receive(output_transcription=SimpleNamespace(text="New reply"))
    current = registered_user_turn(manager)
    assert current is not None and current.tool_key is ticket.tool_key
    assert not current.enable_declined


@pytest.mark.parametrize("signal", ["start", "activity"])
@pytest.mark.parametrize("timing", ["before_words", "after_words", "after_refusal"])
async def test_barge_in_survives_late_output(native, monkeypatch, signal, timing):
    manager, _, receive = native
    client = manager.session
    clock = Mock(wraps=_gemini_support.time)
    clock.time = lambda: 100.0
    monkeypatch.setattr(_gemini_support, "time", clock)
    client.on_text_delta = AsyncMock()
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    if timing != "after_refusal":
        await receive(call="ask")
        await _decline(manager)
    await receive(interrupted=True)
    if timing == "after_refusal":
        await receive(call="interrupting")
        await _decline(manager)
    epoch = client._current_turn_epoch
    await receive(output_transcription=SimpleNamespace(text="Late output"))
    assert client._current_turn_epoch != epoch and not client._live_reply_expects_terminal()
    if timing == "after_words":
        await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(**{signal: True})
    await receive(call="early")
    assert bool(cards.waiting_card(manager.lanlan_name)) == (timing != "after_refusal")


@pytest.mark.parametrize("separate", [False, True])
async def test_blank_transcript_does_not_erase_barge_in(native, separate):
    manager, _, receive = native
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    await receive(call="ask")
    await _decline(manager)
    if separate:
        await receive(input_transcription=SimpleNamespace(text="  "))
        await receive(interrupted=True)
    else:
        await receive(interrupted=True, input_transcription=SimpleNamespace(text="  "))
    assert manager._user_turn_serial == 1
    await receive(call="next")
    assert cards.waiting_card(manager.lanlan_name)


@pytest.mark.parametrize("blank", ["before", "during", "after"])
async def test_barge_in_blank_transcript_does_not_silence_reply(native, monkeypatch, blank):
    from main_logic.omni_realtime_client import _audio

    manager, _, receive = native
    client = manager.session
    now = 100.0
    clock = Mock(wraps=_gemini_support.time)
    clock.time = lambda: now
    monkeypatch.setattr(_gemini_support, "time", clock)
    monkeypatch.setattr(_audio, "time", clock)
    client.on_text_delta = AsyncMock()
    client.on_audio_delta = AsyncMock()
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    now += 0.5
    loud = client.note_pcm16_ingress_activity((12000).to_bytes(2, "little") * 320)
    assert loud
    space = SimpleNamespace(text=" ")
    if blank == "before":
        await receive(input_transcription=space)
    await receive(interrupted=True, input_transcription=space if blank == "during" else None)
    if blank == "after":
        await receive(input_transcription=space)
    now += 0.5
    part = SimpleNamespace(inline_data=SimpleNamespace(data=b"synthetic"))
    await receive(output_transcription=SimpleNamespace(text="New reply"), model_turn=SimpleNamespace(parts=[part]))
    client.on_text_delta.assert_awaited_with("New reply", True)
    client.on_audio_delta.assert_awaited_once_with(b"synthetic")
    assert manager._user_turn_serial == 1


async def test_interrupting_late_tail_can_ask_before_words(native, monkeypatch):
    manager, _, receive = native
    client = manager.session
    clock = Mock(wraps=_gemini_support.time)
    clock.time = lambda: 100.0
    monkeypatch.setattr(_gemini_support, "time", clock)
    client.on_text_delta = AsyncMock()
    await receive(input_transcription=SimpleNamespace(text="First"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    await receive(call="ask")
    await _decline(manager)
    await receive(turn_complete=True)
    await receive(output_transcription=SimpleNamespace(text="Late tail"))
    client.on_text_delta.assert_awaited_with("Late tail", False)
    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    await receive(interrupted=True)
    await receive(call="new")
    assert cards.waiting_card(manager.lanlan_name)


@pytest.mark.parametrize("interrupted", [False, True])
@pytest.mark.parametrize("spoken_parts", [1, 2, 3])
async def test_tool_receipts_survive_until_merged_transcript_admission(native, interrupted, spoken_parts):
    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    if interrupted:
        await receive(input_transcription=SimpleNamespace(text="First"))
        await receive(output_transcription=SimpleNamespace(text="First reply"))
        await receive(interrupted=True)

    before = getattr(manager, "_user_turn_serial", 0)
    for number in range(spoken_parts):
        await receive(input_transcription=SimpleNamespace(text="Request"))
        await receive(call=f"lookup-{number}", music=True)
        # Two lookups and two enable calls use the normal four-tool budget.
        if number == 0 and spoken_parts == 2:
            await receive(call="ask")
            await _decline(manager)
        await receive(turn_complete=True)
    assert getattr(manager, "_user_turn_serial", 0) == before

    await receive(input_transcription=SimpleNamespace(text="More detail"))
    if spoken_parts == 2:
        await receive(call="new")
        assert cards.waiting_card(manager.lanlan_name)
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    current = registered_user_turn(manager)
    assert current is not None and not current.enable_declined
    message = {}
    manager._note_turn_toolkit_state(message, speech_id=manager.current_speech_id)
    assert message == {"user_turn_serial": before + 1, "toolkit_called": True}
    assert [entry.user_turn_serial for entry in manager._turn_toolkit_outcomes] == [before + 1] * spoken_parts


@pytest.mark.parametrize("parts", [1, 2])
@pytest.mark.parametrize("changed", [False, True], ids=["same", "reconnected"])
async def test_closed_tool_only_reply_waits_for_its_transcript(native, parts, changed):
    from main_logic.toolkit.turn_check import followup_reason, judged_turn_outcomes

    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    manager.session.on_response_done = manager.handle_response_complete
    # Keep the real queue and close path. No unrelated renewal or prewarming.
    manager._finalize_turn_after_emit = AsyncMock()
    for index in range(parts):
        await receive(input_transcription=SimpleNamespace(text="Request"))
        await receive(call=f"lookup-{index}", music=True)
        await receive(turn_complete=True)
    if changed:
        manager.session._on_connection_attached()
    await receive(input_transcription=SimpleNamespace(text="Supplement"))
    await receive(output_transcription=SimpleNamespace(text="Reply"))
    await receive(turn_complete=True)

    ends = [m for m in manager.sync_message_queue.messages if isinstance(m, dict) and m.get("data") == "turn end"]
    assert len(ends) == parts + 1
    assert ends[-1]["user_turn_serial"] == 1
    outcomes = judged_turn_outcomes(manager, 1)
    if changed:
        assert "toolkit_called" not in ends[-1]
        assert not outcomes
    else:
        assert ends[-1]["toolkit_called"] is True
        assert len(outcomes) == parts
        assert followup_reason("promised", outcomes) is None


@pytest.mark.parametrize("boundary", ["admitted", "role", "reconnect"])
async def test_provisional_tool_accounting_stops_at_its_owner(native, boundary):
    manager, _, receive = native
    installed = manager._register_toolkit_tool()
    assert installed
    if boundary == "admitted":
        await receive(input_transcription=SimpleNamespace(text="First"))
        await receive(output_transcription=SimpleNamespace(text="First reply"))
        await receive(input_transcription=SimpleNamespace(text="Request"), interrupted=True)
    else:
        await receive(input_transcription=SimpleNamespace(text="Request"))
    await receive(call="lookup", music=True)
    (entry,) = manager._turn_toolkit_outcomes
    owner = entry.user_turn_serial
    await receive(turn_complete=True)
    if boundary == "role":
        manager.character_basic_config["Lan"]["_reserved"]["character_uid"] = "b" * 32
    elif boundary == "reconnect":
        manager.session._on_connection_attached()
    await receive(input_transcription=SimpleNamespace(text="Another request"))
    await receive(output_transcription=SimpleNamespace(text="Next reply"))
    current = registered_user_turn(manager)
    assert current is not None
    assert entry.user_turn_serial is owner
    message = {}
    manager._note_turn_toolkit_state(message, speech_id=manager.current_speech_id)
    assert message == {"user_turn_serial": current.serial}


@pytest.mark.parametrize("signal", ["start", "activity", "words", "start_words", "activity_words"])
@pytest.mark.parametrize("interrupt", [False, True])
async def test_tool_only_refusal_waits_for_completion(native, interrupt, signal):
    manager, session, receive = native
    await receive(input_transcription=SimpleNamespace(text="Request"))
    await receive(call="ask")
    await _decline(manager)
    if interrupt:
        await receive(interrupted=True)
    if signal.startswith("start"):
        await receive(start=True)
    elif signal.startswith("activity"):
        await receive(activity=True)
    if signal.endswith("words"):
        await receive(input_transcription=SimpleNamespace(text="Follow-up"))
    await receive(call="before-end")
    assert cards.waiting_card(manager.lanlan_name) is None
    await receive(turn_complete=True)
    await receive(input_transcription=SimpleNamespace(text="New request"))
    await receive(call="after-end")
    assert [row[0].id for row in session.tool_responses] == ["ask", "before-end", "after-end"]
    assert cards.waiting_card(manager.lanlan_name)


@pytest.mark.parametrize("terminal", ["combined", "interrupt_first", "complete_first"])
@pytest.mark.parametrize("signal", ["start", "activity", "words"])
async def test_tool_only_completion_with_interruption(native, terminal, signal):
    manager, session, receive = native
    await receive(input_transcription=SimpleNamespace(text="Request"))
    await receive(call="ask")
    await _decline(manager)
    if terminal == "combined":
        await receive(interrupted=True, turn_complete=True)
    elif terminal == "interrupt_first":
        await receive(interrupted=True)
        await receive(turn_complete=True)
    else:
        await receive(turn_complete=True)
        await receive(interrupted=True)

    await receive(call="retry")
    assert cards.waiting_card(manager.lanlan_name) is None
    if signal == "words":
        await receive(input_transcription=SimpleNamespace(text="New request"))
    else:
        await receive(**{signal: True})
    await receive(call="new")
    assert [row[0].id for row in session.tool_responses] == ["ask", "retry", "new"]
    assert cards.waiting_card(manager.lanlan_name)


@pytest.mark.parametrize("case", ["late_tail", "at_limit", "new_voice", "after_limit"])
async def test_gemini_decline_distinguishes_late_output_from_new_speech(native, monkeypatch, case):
    from main_logic.omni_realtime_client import _audio

    manager, _, receive = native
    client = manager.session
    now = 100.0
    clock = Mock(wraps=_gemini_support.time)
    clock.time = lambda: now
    monkeypatch.setattr(_gemini_support, "time", clock)
    monkeypatch.setattr(_audio, "time", clock)
    client.on_text_delta = AsyncMock()

    await receive(input_transcription=SimpleNamespace(text="First request"))
    await receive(output_transcription=SimpleNamespace(text="First reply"))
    client.on_text_delta.assert_awaited_once_with("First reply", True)
    assert client._ai_recent_activity_time == now
    first = registered_user_turn(manager)
    first_id = manager.current_speech_id
    await receive(call="ask")
    await _decline(manager)
    await receive(turn_complete=True)

    window = client._ai_recent_activity_window
    assert window == 3.0
    now += {"at_limit": window, "after_limit": window + 0.01}.get(case, window / 2)
    if case in ("late_tail", "at_limit"):
        await receive(output_transcription=SimpleNamespace(text="Late fragment"))
        client.on_text_delta.assert_awaited_with("Late fragment", False)
        assert manager.current_speech_id == first_id and registered_user_turn(manager) is first
        await receive(call="retry")
        assert cards.waiting_card(manager.lanlan_name) is None
        # The late fragment does not need another turn_complete before
        # fresh speech can own its tool call.
        if case == "late_tail":
            await receive(start=True)
        else:
            await receive(input_transcription=SimpleNamespace(text="Second request"))
        await receive(call="new")
        assert cards.waiting_card(manager.lanlan_name)
        return

    # An immediate answer needs fresh speech activity. Outside the window
    # the new output can open its own reply without a local audio sample.
    if case == "new_voice":
        loud = client.note_pcm16_ingress_activity((12000).to_bytes(2, "little") * 320)
        assert loud
    await receive(start=True)
    await receive(call="new")
    assert cards.waiting_card(manager.lanlan_name)
    await receive(input_transcription=SimpleNamespace(text="Second request"))
    await receive(output_transcription=SimpleNamespace(text="Second reply"))
    client.on_text_delta.assert_awaited_with("Second reply", True)
    second = registered_user_turn(manager)
    assert manager.current_speech_id != first_id and second is not None and second is not first
    assert first.enable_declined and not second.enable_declined


async def test_gemini_submit_reconnect_delivers_through_replacement_listener(native):
    import asyncio

    from tests.unit.test_realtime_tool_ownership import _GeminiReceiveSession

    manager, _, _ = native
    client = manager.session
    manager._init_session_lifecycle_state()
    manager.is_active = True
    old = client.ws = client._gemini_session = _GeminiReceiveSession()
    replacement = _GeminiReceiveSession()
    received = asyncio.Queue()
    responses = asyncio.Queue()

    async def on_text(text, first):
        received.put_nowait((text, first))

    async def on_result(*, function_responses):
        responses.put_nowait(function_responses[0].id)

    client.on_text_delta = on_text
    replacement.send_tool_response = on_result
    manager._bind_session_lifecycle_callbacks(client)
    listener = manager.message_handler_task = asyncio.create_task(client.handle_messages())
    try:
        async with asyncio.timeout(4):
            await old.receive_started.wait()
            original = await _submit_across_reconnect(manager, replacement=replacement)
            assert manager.message_handler_task is not listener
            assert listener.done()
            await replacement.receive_started.wait()
            reply = _gemini_response()
            reply.server_content = SimpleNamespace(
                model_turn=None, output_transcription=SimpleNamespace(text="Reply")
            )
            replacement._responses.put_nowait(reply)
            assert await received.get() == ("Reply", True)
            current = registered_user_turn(manager)
            assert current is not None and current.serial == original.serial
            for call_id in ("ask", "retry"):
                replacement._responses.put_nowait(_gemini_response(calls=((call_id, ENABLE_NEKOPOWER_TOOL_NAME),)))
                assert await responses.get() == call_id
                if call_id == "ask":
                    await _decline(manager)
            assert cards.waiting_card(manager.lanlan_name) is None
    finally:
        for task in {listener, manager.message_handler_task}:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
        await _wait_for_tool_tasks(client)


@pytest.mark.parametrize("change", ["ended", "swapped", "another_connection"])
async def test_gemini_submit_reconnect_cannot_send_after_losing_the_listener(native, change):
    manager, _, _ = native
    manager._init_session_lifecycle_state()
    manager.is_active = True
    manager.message_handler_task = None
    client = manager.session
    manager._bind_session_lifecycle_callbacks(client)
    replacement = _GeminiSession()

    def lose_listener():
        if change == "ended":
            manager.is_active = False
        elif change == "swapped":
            manager.session = object()
        else:
            async def replaced_again(session):
                assert session is client
                client._on_connection_attached()
                return True

            manager._restart_message_handler_after_session_reconnect = replaced_again

    with pytest.raises(RuntimeError, match="lost its receive loop"):
        await _submit_across_reconnect(manager, during_wait=lose_listener, replacement=replacement)
    assert manager.message_handler_task is None
    assert not replacement.client_contents
    assert client._gemini_external_outcome_token is None


@pytest.mark.parametrize("phase", ["prepare", "submit", "superseded"])
async def test_interrupted_gemini_listener_recovery_retries_before_next_send(native, phase):
    import asyncio

    from tests.unit.test_realtime_tool_ownership import _GeminiReceiveSession

    manager, _, _ = native
    client = manager.session
    manager._init_session_lifecycle_state()
    manager.is_active = True
    old = client.ws = client._gemini_session = _GeminiReceiveSession()
    replacement = _GeminiReceiveSession()
    retiring = asyncio.Event()
    release = asyncio.Event()
    received = asyncio.Queue()
    sent_with = []

    async def retire_slowly():
        try:
            await client.handle_messages()
        finally:
            retiring.set()
            await release.wait()

    async def on_text(text, first):
        received.put_nowait(text)

    async def send(*, turns, turn_complete):
        listener = manager.message_handler_task
        sent_with.append((listener, listener is not None and not listener.done()))

    client.on_text_delta = on_text
    replacement.send_client_content = send
    manager._bind_session_lifecycle_callbacks(client)
    previous = manager.message_handler_task = asyncio.create_task(retire_slowly())
    submission = None
    try:
        async with asyncio.timeout(5):
            await old.receive_started.wait()
            if phase == "prepare":
                _arm_gemini_reconnect(client, replacement=replacement)
                submission = asyncio.create_task(_prepare_independent_input(manager))
            else:
                submission = asyncio.create_task(_submit_across_reconnect(manager, replacement=replacement))
            await retiring.wait()
            if phase == "superseded":
                # The older restart must not acknowledge the newer connection.
                replacement = client.ws = client._gemini_session = _GeminiReceiveSession()
                replacement.send_client_content = send
                client._on_connection_attached()
                release.set()
                with pytest.raises(RuntimeError, match="lost its receive loop"):
                    await submission
                assert manager.message_handler_task is previous
            else:
                submission.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await submission
                release.set()
            await previous
            assert not sent_with and client._gemini_external_outcome_token is None
            generation = client._connection_generation

            # No further reconnect, no provider token to force quarantine.
            for turn_id in (2, 3):
                await _prepare_independent_input(manager, turn_id=turn_id)
                await manager._submit_core_voice_turn("Synthetic voice", turn_id=f"asr-1-{turn_id}")
                assert client._connection_generation == generation
                assert manager.message_handler_task is not previous
                assert sent_with == [(manager.message_handler_task, True)] * (turn_id - 1)
                await replacement.receive_started.wait()
                reply = _gemini_response()
                text = f"Reply {turn_id}"
                reply.server_content = SimpleNamespace(
                    model_turn=None, output_transcription=SimpleNamespace(text=text), turn_complete=True,
                )
                replacement._responses.put_nowait(reply)
                delivered = await received.get()
                assert delivered == text
    finally:
        release.set()
        for task in {submission, previous, manager.message_handler_task}:
            if task is not None:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)


@pytest.mark.parametrize("installed_by", ["prepare", "session"])
async def test_gemini_reconnect_reuses_installed_listener_at_send(native, installed_by):
    import asyncio

    from tests.unit.test_realtime_tool_ownership import _GeminiReceiveSession

    manager, _, _ = native
    client = manager.session
    manager._init_session_lifecycle_state()
    manager.is_active = True
    manager.message_handler_task = None
    manager._bind_session_lifecycle_callbacks(client)
    replacement = _GeminiReceiveSession()
    try:
        if installed_by == "prepare":
            _arm_gemini_reconnect(client, replacement=replacement)
        else:
            # Direct session promotion can already have started the receive loop.
            client.ws = client._gemini_session = replacement
            client._on_connection_attached()
            manager.message_handler_task = asyncio.create_task(client.handle_messages())
            await asyncio.wait_for(replacement.receive_started.wait(), timeout=2)
        await _prepare_independent_input(manager)
        installed = manager.message_handler_task
        assert installed is not None
        # Submission may run before the newly scheduled listener first runs.
        await manager._submit_core_voice_turn("Synthetic voice", turn_id="asr-1-1")
        assert manager.message_handler_task is installed and not installed.done()
        assert replacement.client_contents == [True]
        await asyncio.wait_for(replacement.receive_started.wait(), timeout=2)
    finally:
        if manager.message_handler_task is not None:
            manager.message_handler_task.cancel()
            await asyncio.gather(manager.message_handler_task, return_exceptions=True)
