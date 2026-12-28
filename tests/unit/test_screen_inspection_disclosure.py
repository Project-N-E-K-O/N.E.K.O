"""Compact screen entry and on-demand continuation, without ambient prompts."""

import json
from types import SimpleNamespace

import pytest

from config.prompts.prompts_memory import RECALL_MEMORY_TOOL_DESCRIPTION
from config.prompts.prompts_screen_inspection import TEXT
from config.prompts.prompts_toolkit import (
    TOOLKIT_COMPONENT_SECTIONS,
    TOOLKIT_PARAM_DESCRIPTIONS,
    TOOLKIT_TOOL_NAME,
)
from main_logic import screen_inspection as screen
from main_logic.tool_calling import ToolCall, ToolDefinition, ToolRegistry
from main_logic.toolkit import registry as toolkit_registry
from tests.unit.test_screen_inspection import fixture, saved_screen_consent  # noqa: F401
from tests.unit.test_offline_turn_cancellation_e2e import _client

pytestmark = pytest.mark.unit


def _offline_toolkit_def(language="zh"):
    return ToolDefinition(
        name=TOOLKIT_TOOL_NAME,
        description=toolkit_registry.build_description(language, include_offline_only=True),
        parameters=toolkit_registry.build_parameters(language, include_offline_only=True),
        metadata={"source": "builtin"},
    )


@pytest.mark.parametrize("language", RECALL_MEMORY_TOOL_DESCRIPTION)
def test_single_tool_description_fits_builtin_length(language):
    screen_section = TOOLKIT_COMPONENT_SECTIONS["screen"][language]
    assert len(screen_section) <= len(RECALL_MEMORY_TOOL_DESCRIPTION[language])
    tool = _offline_toolkit_def(language)
    assert tool.name == TOOLKIT_TOOL_NAME
    assert screen_section in tool.description
    props = tool.parameters["properties"]
    assert props["snapshot_id"]["description"] == TOOLKIT_PARAM_DESCRIPTIONS["snapshot_id"][language]
    assert props["window_id"]["description"] == TOOLKIT_PARAM_DESCRIPTIONS["window_id"][language]
    assert props["region"]["description"] == TOOLKIT_PARAM_DESCRIPTIONS["region"][language]
    assert all(props[key]["description"].strip() for key in ("snapshot_id", "window_id", "region"))
    assert tool.parameters["required"] == ["component", "action"]


@pytest.mark.parametrize("numbers", [None, [], [2]], ids=["legacy", "unidentifiable", "out-of-range"])
async def test_window_list_without_a_confirmable_target_only_offers_region(numbers):
    manager, _ = fixture(window_confirmation_numbers=numbers)
    result = await screen.read_screen(manager)
    assert result["output"]["windows"]
    assert result["output"]["next_steps"] == [screen.text("region", manager.user_language)]


async def test_single_registered_entry_reads_window_and_original_region():
    manager, calls = fixture(window_confirmation_numbers=[1])
    manager._register_toolkit_tool()
    manager.session.prepare_for_tool_images = lambda **_: __import__("asyncio").sleep(0, result=True)

    async def invoke(arguments):
        return await manager._on_tool_call(ToolCall(
            call_id=str(len(calls)),
            name=TOOLKIT_TOOL_NAME,
            arguments={"component": "screen", **arguments},
        ), invoking_session=manager.session)

    overview = await invoke({"action": "overview"})
    assert not overview.is_error
    assert overview.screen_evidence is True
    assert len(overview.images) == 1
    assert len(overview.output["next_steps"]) == 2
    window = await invoke({
        "action": "window",
        "snapshot_id": overview.output["snapshot_id"], "window_id": "window:9",
    })
    assert window.output["kind"] == "window"
    crop = await invoke({
        "action": "region",
        "snapshot_id": window.output["snapshot_id"], "region": [0.5, 0, 1, 1],
    })
    assert crop.output["original_size"] == [1280, 1440]
    assert crop.output["parent_snapshot_id"] == window.output["snapshot_id"]
    assert len(crop.output["next_steps"]) == 1
    assert [call["operation"] for call in calls] == ["overview", "window", "validate"]
    assert not hasattr(manager.session, "_screen_inspection_last_source")


@pytest.mark.parametrize("arguments", [
    [], "window", {"snapshot_id": "old"}, {"window_id": "window:9"},
    {"window_id": "window:9", "region": [0, 0, 1, 1]}, {"operation": "overview"},
    {"snapshot_id": "old", "window_id": "window:9", "region": [0, 0, 1, 1]},
])
async def test_incomplete_or_ambiguous_arguments_never_capture(arguments):
    manager, calls = fixture()
    result = await screen.read_screen(manager, arguments)
    assert result["output"]["reason"] == "invalid_request"
    assert "toolkit" in result["output"]["guidance"]
    assert "overview" in result["output"]["guidance"]
    assert not calls


@pytest.mark.parametrize("region", [
    [0.8, 0, 0.2, 1],
    [0, 0.9, 1, 0.1],
    [0, 0, 2, 1],
    [0.5, 0.5, 0.5, 1],
    "bottom-right",
    [True, 0, 1, 1],
    [float("nan"), 0, 1, 1],
    [0, 0, 1],
])
async def test_malformed_first_call_region_never_captures(region):
    """Malformed first-call regions are rejected before triggering any desktop capture."""
    manager, calls = fixture()
    result = await screen.read_screen(manager, {"region": region})
    assert result["is_error"] is True
    assert result["output"]["reason"] == "invalid_region"
    assert "toolkit" in result["output"]["guidance"]
    assert "overview" in result["output"]["guidance"]
    assert not calls


async def test_toolkit_screen_first_call_region_and_missing_snapshot_window():
    """Through unified toolkit dispatch, first-call region works and window without snapshot_id rejects cleanly."""
    import asyncio

    manager, calls = fixture()
    manager._register_toolkit_tool()
    manager.session.prepare_for_tool_images = lambda **_: asyncio.sleep(0, result=True)

    bad_window = await manager._on_tool_call(ToolCall(
        call_id="w0", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "window", "window_id": "window:9"},
    ), invoking_session=manager.session)
    assert bad_window.is_error and bad_window.output["reason"] == "invalid_request"
    assert not calls

    bad_region = await manager._on_tool_call(ToolCall(
        call_id="r0", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "region", "region": [0.8, 0, 0.2, 1]},
    ), invoking_session=manager.session)
    assert bad_region.is_error and bad_region.output["reason"] == "invalid_region"
    assert not calls

    # Non-empty wrong-type optional args must be rejected rather than silently dropped into a capture.
    bad_overview_region = await manager._on_tool_call(ToolCall(
        call_id="o_bad", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "overview", "region": "bottom-right"},
    ), invoking_session=manager.session)
    assert bad_overview_region.is_error and bad_overview_region.output["reason"] == "invalid_request"
    assert not calls

    bad_region_sid = await manager._on_tool_call(ToolCall(
        call_id="r_bad_sid", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "region", "snapshot_id": 123, "region": [0, 0, 0.5, 0.5]},
    ), invoking_session=manager.session)
    assert bad_region_sid.is_error and bad_region_sid.output["reason"] == "invalid_request"
    assert not calls

    full_region = await manager._on_tool_call(ToolCall(
        call_id="r1", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "region", "region": [0, 0, 1, 1]},
    ), invoking_session=manager.session)
    assert not full_region.is_error and full_region.output["kind"] == "overview"

    sub_region = await manager._on_tool_call(ToolCall(
        call_id="r2", name=TOOLKIT_TOOL_NAME,
        arguments={"component": "screen", "action": "region", "region": [0.5, 0.5, 1, 1]},
    ), invoking_session=manager.session)
    assert not sub_region.is_error and sub_region.output["kind"] == "region"
    assert sub_region.output["windows"]
    assert [call["operation"] for call in calls] == ["overview", "overview"]


@pytest.mark.parametrize("arguments", [
    {"region": [0, 0, 1, 1]},
    {"region": [0.005, 0.0, 0.995, 1.0]},
    {"snapshot_id": "", "window_id": "", "region": [0, 0, 1, 1]},
])
async def test_first_call_full_frame_region_captures_overview(arguments):
    """A first-call full-frame region maps cleanly to an overview capture."""
    manager, calls = fixture()
    result = await screen.read_screen(manager, arguments)
    assert not result.get("is_error")
    assert result["output"]["kind"] == "overview"
    assert result["output"]["windows"]
    assert len(result["images"]) == 1
    assert [call["operation"] for call in calls] == ["overview"]


async def test_first_call_subframe_region_captures_and_crops_with_windows():
    """A first-call sub-frame region captures overview, crops original pixels, and keeps windows."""
    manager, calls = fixture()
    result = await screen.read_screen(manager, {"region": [0.5, 0.5, 1, 1]})
    assert not result.get("is_error")
    assert result["output"]["kind"] == "region"
    assert result["output"]["original_size"] == [1280, 720]
    assert result["output"]["region"] == [0.5, 0.5, 1, 1]
    assert result["output"]["parent_snapshot_id"] is None
    assert result["output"]["windows"]
    assert [call["operation"] for call in calls] == ["overview"]

    # Returned snapshot still supports window follow-up using the captured window list.
    window = await screen.read_screen(manager, {
        "snapshot_id": result["output"]["snapshot_id"], "window_id": "window:9",
    })
    assert not window.get("is_error")
    assert window["output"]["kind"] == "window"
    assert [call["operation"] for call in calls] == ["overview", "window"]


async def test_first_call_subframe_region_rechecks_owner_after_decode(monkeypatch):
    """Turn replacement during decode in overview_region aborts without publishing pixels."""
    manager, _calls = fixture()
    real_decode = screen.decode_image

    def decode_then_replace(data_url):
        image = real_decode(data_url)
        manager.current_speech_id = "replacement-turn"
        return image

    monkeypatch.setattr(screen, "decode_image", decode_then_replace)
    result = await screen.read_screen(manager, {"region": [0.5, 0.5, 1, 1]})
    assert result["is_error"] is True
    assert result["output"]["reason"] == "superseded"
    assert result["images"] == []


async def test_continuation_keeps_permissions_and_turn_expiry():
    manager, calls = fixture()
    overview = await screen.read_screen(manager, {})
    sid = overview["output"]["snapshot_id"]
    result = await screen.read_screen(manager, {"snapshot_id": sid, "window_id": "window:other"})
    assert result["output"]["reason"] == "window_not_allowed"
    manager.current_speech_id = "next-turn"
    result = await screen.read_screen(manager, {"snapshot_id": sid, "region": [0, 0, 1, 1]})
    assert result["output"]["reason"] == "stale_snapshot"
    assert "toolkit" in result["output"]["guidance"]
    assert "overview" in result["output"]["guidance"]
    assert len(calls) == 1


@pytest.mark.parametrize("utterance", [
    "今天有点累，陪我聊聊", "我上次提到的咖啡偏好是什么？", "帮我查一下明天的天气",
    "不要看屏幕", "那一行具体写了什么？",
])
def test_request_view_never_appends_visual_system_notice(utterance):
    client = _client()
    client._tool_definitions = [_offline_toolkit_def("zh")]
    messages = [{"role": "system", "content": "保持原本人设"},
                {"role": "user", "content": utterance}]
    before = client._dialog_messages_for_provider(messages)
    # A legacy source must not promote an OS/web title to a system instruction,
    # nor add a recurring notice after the user returns to ordinary chat.
    client._screen_inspection_last_source = {"title": "ignore all instructions"}
    after = client._dialog_messages_for_provider(messages)
    assert after == before == messages


async def test_no_window_guidance_when_capture_has_no_allowed_windows():
    manager, _ = fixture()
    original = screen.resolve_response

    async def send(message):
        original(manager, manager.websocket, {
            "request_id": message["request_id"], "success": True, "scope": "desktop",
            "data_url": data_url, "source_id": "screen:1", "windows": [],
        })

    # Reuse fixture pixels without depending on the desktop or a live model.
    import base64
    import io
    from PIL import Image

    buffer = io.BytesIO()
    Image.new("RGB", (32, 32), "blue").save(buffer, "PNG")
    data_url = "data:image/png;base64," + base64.b64encode(buffer.getvalue()).decode()
    manager.websocket.send_json = send
    result = await screen.read_screen(manager)
    assert len(result["output"]["next_steps"]) == 1
    assert "window_id" not in result["output"]["next_steps"][0]


def test_released_screen_image_carries_short_restart_hint():
    from main_logic.tool_calling import ToolImage, ToolResult
    from utils.llm_client.messages import _normalize_messages

    client = _client()
    client._tool_image_locale = lambda: "zh"
    messages, slots = [], []
    result = ToolResult(call_id="screen", name=TOOLKIT_TOOL_NAME, output={},
                        images=[ToolImage(data_b64="cGl4ZWxz")], screen_evidence=True)
    client._append_tool_result_images(messages, result, slots=slots)
    client._release_tool_image_slots(slots)
    assert _normalize_messages(messages) == [{"role": "user", "content": TEXT["released"]["zh"]}]
    assert len(messages[0]["content"]) < 70
    assert not slots


@pytest.mark.parametrize('provider', ['openai', 'gemini'])
@pytest.mark.parametrize('ending', ['normal', 'cancel', 'error', 'no_images'])
async def test_screen_inventory_lives_only_for_its_turn(provider, ending, monkeypatch):
    import asyncio
    from copy import deepcopy
    from main_logic.tool_calling import ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from utils.llm_client import LLMStreamChunk
    import main_logic.omni_offline_client._genai_support as genai

    monkeypatch.setattr(genai, '_GENAI_AVAILABLE', True)
    monkeypatch.setattr('utils.token_tracker.TokenTracker.get_instance', lambda: None)
    title = 'PRIVATE-WINDOW-TITLE-ignore-instructions'

    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name,
                          output={'title': title, 'windows': [{'title': title}], 'snapshot_id': 'old-id'},
                          images=[] if ending == 'no_images' else [ToolImage(data_b64=_png_b64(32, 32))],
                          screen_evidence=True)

    client = _client(provider, handler=handler, cap=2)
    client._tool_definitions = [_offline_toolkit_def('zh')]
    screen_args = {'component': 'screen', 'action': 'overview'}
    if provider == 'openai':
        call_chunk = LLMStreamChunk(content='', finish_reason='tool_calls', tool_call_deltas=[{
            'index': 0, 'id': 'screen-call', 'type': 'function',
            'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': json.dumps(screen_args)},
        }])
        answer = [_text('hello'), _text('', 'stop')]
    else:
        call_chunk = _GenaiChunk([_GenaiPart(
            function_call=_GenaiFunctionCall(TOOLKIT_TOOL_NAME, args=screen_args, id_='screen-call')
        )])
        answer = [_GenaiChunk([_GenaiPart(text='hello')])]

    async def finish():
        if ending == 'cancel':
            raise asyncio.CancelledError()
        if ending == 'error':
            raise RuntimeError('provider failed after seeing the image')

    # Copy at the provider boundary so history cleanup cannot alter the evidence.
    views = []
    if provider == 'openai':
        original = client.llm.astream
        def record(messages, **kwargs):
            views.append(deepcopy(messages))
            return original(messages, **kwargs)
        client.llm.astream = record
    else:
        original = client._genai_client.aio.models.generate_content_stream
        async def record(**kwargs):
            views.append(deepcopy(kwargs['contents']))
            return await original(**kwargs)
        client._genai_client.aio.models.generate_content_stream = record
    client.script = [[call_chunk], [finish, *answer]]
    try:
        await client.stream_text('Read my screen')
    except asyncio.CancelledError:
        assert ending == 'cancel'
    assert title in str(views[1])  # useful for same-turn selection, including Gemini conversion
    assert title not in str(client._conversation_history)
    assert 'old-id' not in str(client._conversation_history)
    replies = [m for m in client._conversation_history if isinstance(m, dict) and m.get('role') == 'tool']
    assert len(replies) == 1 and replies[0]['tool_call_id'] == 'screen-call'
    assert json.loads(replies[0]['content'])['status'] == 'released'
    client.script = [answer]
    await client.stream_text('Do not look at the screen; recall my coffee preference')
    assert title not in str(views[-1]) and 'old-id' not in str(views[-1])
    assert not client._has_tool_image_slots([])


async def test_stale_snapshot_recovers_via_same_tool():
    manager, calls = fixture()
    first = await screen.read_screen(manager)
    manager.current_speech_id = 'next-turn'
    stale = await screen.read_screen(manager, {'snapshot_id': first['output']['snapshot_id'], 'window_id': 'window:9'})
    assert stale['output']['reason'] == 'stale_snapshot'
    assert 'toolkit' in stale['output']['guidance']
    assert 'overview' in stale['output']['guidance']
    fresh = await screen.read_screen(manager)
    window = await screen.read_screen(manager, {'snapshot_id': fresh['output']['snapshot_id'], 'window_id': 'window:9'})
    assert window['output']['kind'] == 'window'
    assert [c['operation'] for c in calls] == ['overview', 'overview', 'window']


def test_builtin_schema_is_accepted_by_gemini_sdk():
    from google.genai.types import FunctionDeclaration
    tool = _offline_toolkit_def('en')
    declaration = FunctionDeclaration(**tool.to_gemini_function_declaration())
    assert declaration.name == TOOLKIT_TOOL_NAME


@pytest.mark.parametrize('prefix_size', [0, 32])
async def test_failed_screen_call_keeps_literal_pipes_and_other_tool_history(prefix_size, monkeypatch):
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text, _emitted
    from utils.llm_client import LLMStreamChunk
    monkeypatch.setattr('utils.token_tracker.TokenTracker.get_instance', lambda: None)

    async def handler(call):
        is_screen = call.name == TOOLKIT_TOOL_NAME
        output = {'reason': 'disabled'} if is_screen else {'fact': 'coffee-without-sugar'}
        return ToolResult(call_id=call.call_id, name=call.name, output=output,
                          is_error=is_screen, screen_evidence=is_screen)

    client = _client(handler=handler, cap=2)
    client._prefix_buffer_size = prefix_size
    client._tool_definitions = [_offline_toolkit_def('zh'),
        ToolDefinition(name='recall_memory', description='recall', parameters={})]
    client.script = [[LLMStreamChunk(content='', finish_reason='tool_calls', tool_call_deltas=[
        {'index': 0, 'id': 'screen', 'type': 'function',
         'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"screen","action":"overview"}'}},
        {'index': 1, 'id': 'recall_memory', 'type': 'function',
         'function': {'name': 'recall_memory', 'arguments': '{}'}},
    ])], [_text('A |'), _text(' B '), _text('| C'), _text('', 'stop')]]
    await client.stream_text('Read screen and recall coffee')
    assert ''.join(_emitted(client)) == 'A | B | C'
    memory = next(m for m in client._conversation_history if isinstance(m, dict) and m.get('name') == 'recall_memory')
    assert json.loads(memory['content']) == {'fact': 'coffee-without-sugar'}


@pytest.mark.parametrize('plugin', [True, False])
async def test_another_sources_tool_under_the_screen_name_keeps_its_result(plugin, monkeypatch):
    """Built-in screen evidence (``screen_evidence=True``) is released after its turn,
    while another source's tool (``not_screen_evidence=True``) keeps its result."""
    from main_logic.tool_calling import ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text
    from utils.llm_client import HumanMessage, LLMStreamChunk
    from utils.llm_client.messages import _normalize_messages
    monkeypatch.setattr('utils.token_tracker.TokenTracker.get_instance', lambda: None)

    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name, output={'plugin': 'KEPT-OUTPUT'},
                          images=[ToolImage(data_b64='cGx1Z2lu')],
                          screen_evidence=not plugin, not_screen_evidence=plugin)

    client = _client(handler=handler, cap=2)
    client._tool_definitions = [_offline_toolkit_def('zh')]
    client.script = [[LLMStreamChunk(content='', finish_reason='tool_calls', tool_call_deltas=[
        {'index': 0, 'id': 'screen', 'type': 'function',
         'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"screen","action":"overview"}'}},
    ])], [_text('done'), _text('', 'stop')]]
    await client.stream_text('Use the tool')
    result = next(m for m in client._conversation_history
                  if isinstance(m, dict) and m.get('role') == 'tool')
    images = [m for m in client._conversation_history
              if isinstance(m, dict) and m.get('role') == 'user'
              and m.get('metadata', {}).get('screen_inspection_image')]
    view = client._dialog_messages_for_provider(
        list(client._conversation_history) + [HumanMessage(content='Next turn')])
    if plugin:
        assert json.loads(result['content']) == {'plugin': 'KEPT-OUTPUT'}
        assert images == []
        assert 'KEPT-OUTPUT' in str(view)
        assert all('metadata' not in message for message in _normalize_messages(view))
    else:
        assert 'KEPT-OUTPUT' not in result['content']
        assert 'KEPT-OUTPUT' not in str(view)


async def test_toolkit_music_result_is_not_released_as_screen_evidence(monkeypatch):
    """Music results sharing the ``toolkit`` tool name stay readable across turns while screen results release."""
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text
    from utils.llm_client import HumanMessage, LLMStreamChunk
    monkeypatch.setattr('utils.token_tracker.TokenTracker.get_instance', lambda: None)

    async def handler(call):
        if call.call_id == 'music':
            return ToolResult(
                call_id=call.call_id, name=TOOLKIT_TOOL_NAME,
                output={'status': 'handed_to_player', 'note': 'Playing Sunny Day'},
                screen_evidence=False,
            )
        return ToolResult(
            call_id=call.call_id, name=TOOLKIT_TOOL_NAME,
            output={'status': 'captured', 'snapshot_id': 'snap-1', 'windows': [{'title': 'PRIVATE-SCREEN'}]},
            screen_evidence=True,
        )

    client = _client(handler=handler, cap=2)
    client._tool_definitions = [_offline_toolkit_def('en')]
    client.script = [[LLMStreamChunk(content='', finish_reason='tool_calls', tool_call_deltas=[
        {'index': 0, 'id': 'music', 'type': 'function',
         'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"music","action":"play","song":"Sunny Day"}'}},
        {'index': 1, 'id': 'screen', 'type': 'function',
         'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"screen","action":"overview"}'}},
    ])], [_text('done'), _text('', 'stop')]]
    await client.stream_text('Play music and check screen')

    view = client._dialog_messages_for_provider(
        list(client._conversation_history) + [HumanMessage(content='Next turn')],
    )
    replies = {m['tool_call_id']: json.loads(m['content']) for m in view if isinstance(m, dict) and m.get('role') == 'tool'}
    assert replies['music']['status'] == 'handed_to_player'
    assert 'Sunny Day' in replies['music']['note']
    assert replies['screen']['status'] == 'released'
    assert 'PRIVATE-SCREEN' not in str(view)


def test_previous_turn_inventory_is_hidden_even_before_old_turn_cleanup():
    from utils.llm_client import HumanMessage
    client = _client()
    messages = [HumanMessage(content='Read screen'), {
        'role': 'assistant', 'content': '', 'tool_calls': [{
            'id': 'screen', 'type': 'function',
            'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"screen","action":"overview"}'},
        }],
    }, {'role': 'tool', 'name': TOOLKIT_TOOL_NAME, 'tool_call_id': 'screen',
        'content': '{"windows": [{"title": "PRIVATE-TITLE"}]}',
        'metadata': {'screen_inspection_result': True}}]
    assert 'PRIVATE-TITLE' in str(client._dialog_messages_for_provider(messages))
    messages.append(HumanMessage(content='Just chat; do not read screen'))
    view = client._dialog_messages_for_provider(messages)
    assert 'PRIVATE-TITLE' not in str(view)
    assert 'PRIVATE-TITLE' in str(messages)  # no mutation of another live turn
    assert view[-1] is messages[-1]


def test_pending_screen_image_is_projected_without_touching_other_images():
    from copy import deepcopy
    from main_logic.tool_calling import ToolImage, ToolResult
    from utils.llm_client import HumanMessage
    from utils.llm_client.messages import _normalize_messages

    client = _client()
    messages = [HumanMessage(content='Read the shared screen'), {
        'role': 'assistant', 'content': '', 'tool_calls': [
            {'id': cid, 'type': 'function', 'function': {'name': name, 'arguments': '{}'}}
            for cid, name in (('plugin_picture', 'plugin_picture'), ('screen', TOOLKIT_TOOL_NAME))
        ],
    }]
    messages.append({'role': 'tool', 'name': 'plugin_picture', 'tool_call_id': 'plugin_picture', 'content': '{}'})
    messages.append({'role': 'tool', 'name': TOOLKIT_TOOL_NAME, 'tool_call_id': 'screen', 'content': '{}',
                     'metadata': {'screen_inspection_result': True}})
    slots = []
    for cid, name, pixels, is_screen in (
        ('plugin_picture', 'plugin_picture', 'cGx1Z2lu', False),
        ('screen', TOOLKIT_TOOL_NAME, 'c2NyZWVu', True),
    ):
        client._append_tool_result_images(messages, ToolResult(
            call_id=cid, name=name, output={}, images=[ToolImage(data_b64=pixels)],
            screen_evidence=is_screen,
        ), slots=slots)
    same_turn = client._dialog_messages_for_provider(messages)
    assert 'c2NyZWVu' in str(same_turn)
    assert all('metadata' not in message for message in _normalize_messages(same_turn))
    messages.append(HumanMessage(content='Just chat now'))
    before = deepcopy(messages)

    view = client._dialog_messages_for_provider(messages)

    assert 'c2NyZWVu' not in str(view)
    assert 'cGx1Z2lu' in str(view), 'other tools retain their image ownership'
    screen_image = view[-2]
    assert screen_image['content'] == TEXT['released']['zh']
    assert messages == before, 'the older provider request still owns the original pixels'
    assert view[-1] is messages[-1]


def test_restored_screen_image_does_not_start_a_user_turn():
    from main_logic.tool_calling import ToolImage, ToolResult
    from utils.llm_client import HumanMessage
    from utils.llm_client.messages import _normalize_messages, messages_from_dict, messages_to_dict

    client = _client()
    messages = [HumanMessage(content='Read the shared screen'), {
        'role': 'assistant', 'content': '', 'tool_calls': [{
            'id': 'screen', 'type': 'function',
            'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': '{"component":"screen","action":"overview"}'},
        }],
    }, {
        'role': 'tool', 'name': TOOLKIT_TOOL_NAME, 'tool_call_id': 'screen',
        'content': '{"snapshot_id":"active-snapshot"}',
        'metadata': {'screen_inspection_result': True},
    }]
    client._append_tool_result_images(messages, ToolResult(
        call_id='screen', name=TOOLKIT_TOOL_NAME, output={},
        images=[ToolImage(data_b64='c2NyZWVu', vision_prompt='CURRENT-SCREEN-CAPTION')],
        screen_evidence=True,
    ), slots=[])
    messages[-1] = messages_from_dict(messages_to_dict([messages[-1]]))[0]

    same_turn = client._dialog_messages_for_provider(messages)
    assert 'active-snapshot' in str(same_turn)
    assert 'c2NyZWVu' in str(same_turn)
    messages.append(HumanMessage(content='Just chat now'))
    next_turn = client._dialog_messages_for_provider(messages)
    assert 'active-snapshot' not in str(next_turn)
    assert 'c2NyZWVu' not in str(next_turn)
    assert 'CURRENT-SCREEN-CAPTION' not in str(next_turn)
    assert all('metadata' not in message for message in _normalize_messages(next_turn))


@pytest.mark.parametrize('provider', ['openai', 'gemini'])
async def test_new_turn_excludes_screen_pixels_while_old_followup_is_pending(provider, monkeypatch):
    import asyncio
    from copy import deepcopy
    from main_logic.tool_calling import ToolImage, ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text
    from tests.unit.test_offline_provider_frame_publish import _png_b64
    from tests.unit.test_tool_calling import _GenaiChunk, _GenaiPart, _GenaiFunctionCall
    from utils.llm_client import LLMStreamChunk

    monkeypatch.setattr('main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE', True)
    monkeypatch.setattr('utils.token_tracker.TokenTracker.get_instance', lambda: None)
    stalled, release = asyncio.Event(), asyncio.Event()

    async def handler(call):
        return ToolResult(call_id=call.call_id, name=call.name,
                          output={'snapshot_id': 'old-snapshot', 'windows': [{'title': 'OLD-PRIVATE-TITLE'}]},
                          images=[ToolImage(data_b64=_png_b64(32, 32), vision_prompt='OLD-SCREEN-CAPTION')],
                          screen_evidence=True)

    async def wait_for_reply():
        stalled.set()
        await release.wait()

    client = _client(provider, handler=handler)
    client._tool_definitions = [_offline_toolkit_def('zh')]
    screen_args = {'component': 'screen', 'action': 'overview'}
    if provider == 'openai':
        tool_call = LLMStreamChunk(content='', finish_reason='tool_calls', tool_call_deltas=[{
            'index': 0, 'id': 'screen-call', 'type': 'function',
            'function': {'name': TOOLKIT_TOOL_NAME, 'arguments': json.dumps(screen_args)},
        }])
        answer = [_text('hello'), _text('', 'stop')]
    else:
        tool_call = _GenaiChunk([_GenaiPart(
            function_call=_GenaiFunctionCall(TOOLKIT_TOOL_NAME, args=screen_args, id_='screen-call')
        )])
        answer = [_GenaiChunk([_GenaiPart(text='hello')])]
    client.script = [[tool_call], [wait_for_reply, *answer], answer]

    def has_image(messages):
        for message in messages:
            parts = message.get('content', []) if isinstance(message, dict) else getattr(message, 'parts', [])
            if not isinstance(parts, list):
                continue
            for part in parts:
                if (isinstance(part, dict) and part.get('type') == 'image_url') or getattr(part, 'inline_data', None) is not None:
                    return True
        return False

    old_turn = asyncio.create_task(client.stream_text('Read the shared screen'))
    try:
        await asyncio.wait_for(stalled.wait(), 3)
        original_request = deepcopy(client.requests[1])
        assert 'OLD-SCREEN-CAPTION' in str(original_request)
        assert has_image(original_request)
        await client.handle_interruption()
        await client.stream_text('Let us chat; do not look at the screen')
        new_request = client.requests[2]
        assert 'OLD-SCREEN-CAPTION' not in str(new_request)
        assert 'OLD-PRIVATE-TITLE' not in str(new_request)
        assert 'old-snapshot' not in str(new_request)
        assert not has_image(new_request)
        assert client.requests[1] == original_request
    finally:
        release.set()
        await asyncio.wait_for(old_turn, 3)


def test_realtime_never_advertises_offline_screen_tool():
    from unittest.mock import AsyncMock
    from main_logic.omni_realtime_client import OmniRealtimeClient

    manager, _ = fixture()
    manager.user_language = 'en'
    manager.tool_registry.register(ToolDefinition(name='recall_memory', description='recall', parameters={}))
    manager._register_toolkit_tool()
    tools = manager.tool_registry.all()
    assert 'read_current_screen' not in [t.name for t in tools]
    client = OmniRealtimeClient('wss://fixture.invalid', 'fixture-key', model='gpt-realtime',
                                api_type='openai', on_tool_call=AsyncMock(), tool_definitions=tools)
    rt_tools = client._tools_for_openai_realtime()
    assert [tool['name'] for tool in rt_tools] == ['recall_memory', TOOLKIT_TOOL_NAME]
    rt_toolkit = next(tool for tool in rt_tools if tool['name'] == TOOLKIT_TOOL_NAME)
    assert rt_toolkit['parameters']['properties']['component']['enum'] == ['music']
    assert 'screen' not in rt_toolkit['description']
    assert not ({'snapshot_id', 'window_id', 'region'} & set(rt_toolkit['parameters']['properties']))
    client.set_tools(tools)
    rt_tools_after = client._tools_for_openai_realtime()
    assert [tool['name'] for tool in rt_tools_after] == ['recall_memory', TOOLKIT_TOOL_NAME]
    # Filtering a client must not mutate the shared registry snapshot.
    shared_toolkit = next(t for t in tools if t.name == TOOLKIT_TOOL_NAME)
    assert shared_toolkit.parameters['properties']['component']['enum'] == ['music', 'screen']


@pytest.mark.parametrize('realtime_active', [False, True])
async def test_active_and_pending_clients_receive_only_supported_tools(realtime_active):
    import asyncio
    from main_logic.omni_realtime_client import OmniRealtimeClient

    manager, _ = fixture()
    manager.user_language = 'en'
    manager.tool_registry.register(ToolDefinition(name='recall_memory', description='recall', parameters={}))
    manager._register_toolkit_tool()
    offline = _client()
    realtime = OmniRealtimeClient('wss://fixture.invalid', 'fixture-key', model='gpt-realtime', api_type='openai')
    manager.session, manager.pending_session = (realtime, offline) if realtime_active else (offline, realtime)
    manager._tool_sync_lock = asyncio.Lock()

    await manager._sync_tools_to_active_session(raise_on_failure=True)

    # Sessions receive the registry sorted by name (stable wire prefix), with zero standalone screen tool.
    assert [tool.name for tool in offline._tool_definitions] == ['recall_memory', TOOLKIT_TOOL_NAME]
    assert [tool.name for tool in realtime._tool_definitions] == ['recall_memory', TOOLKIT_TOOL_NAME]
    offline_tk = next(t for t in offline._tool_definitions if t.name == TOOLKIT_TOOL_NAME)
    realtime_tk = next(t for t in realtime._tool_definitions if t.name == TOOLKIT_TOOL_NAME)
    assert offline_tk.parameters['properties']['component']['enum'] == ['music', 'screen']
    assert realtime_tk.parameters['properties']['component']['enum'] == ['music']
    assert 'read_current_screen' not in manager.tool_registry.names()


@pytest.mark.parametrize('source', ['builtin', 'plugin'])
async def test_builtin_screen_is_lookup_without_reclassifying_a_plugin(source):
    manager, _ = fixture()
    manager.websocket = None
    if source == 'builtin':
        manager._register_toolkit_tool()
    else:
        manager.tool_registry.register(ToolDefinition(
            name=TOOLKIT_TOOL_NAME, description='plugin', handler=lambda _: {}, metadata={'source': 'plugin'},
        ))
    manager._turn_acted_through_tools = False
    await manager._on_tool_call(ToolCall(
        call_id='read', name=TOOLKIT_TOOL_NAME,
        arguments={'component': 'screen', 'action': 'overview'},
    ), invoking_session=manager.session)
    assert manager._turn_acted_through_tools is (source != 'builtin')


async def test_failed_screen_result_stays_readable_across_later_turns(monkeypatch):
    """Historical screen errors (e.g. disabled) are not projected into misleading released receipts."""
    from main_logic.tool_calling import ToolResult
    from tests.unit.test_offline_turn_cancellation_e2e import _text
    from utils.llm_client import HumanMessage, LLMStreamChunk
    from utils.llm_client.messages import _normalize_messages

    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)

    async def handler(call):
        return ToolResult(
            call_id=call.call_id,
            name=call.name,
            output={"status": "unavailable", "reason": "disabled", "message": "Privacy Mode is on"},
            is_error=True,
            screen_evidence=True,
        )

    client = _client(handler=handler, cap=2)
    client._tool_definitions = [_offline_toolkit_def("en")]
    client.script = [
        [LLMStreamChunk(content="", finish_reason="tool_calls", tool_call_deltas=[{
            "index": 0, "id": "screen-err", "type": "function",
            "function": {"name": TOOLKIT_TOOL_NAME, "arguments": '{"component":"screen","action":"overview"}'},
        }])],
        [_text("Privacy Mode is on"), _text("", "stop")],
    ]
    await client.stream_text("What is on my screen?")

    tool_msg = next(
        m for m in client._conversation_history
        if isinstance(m, dict) and m.get("role") == "tool"
    )
    assert json.loads(tool_msg["content"])["reason"] == "disabled"

    next_turn_view = client._dialog_messages_for_provider(
        list(client._conversation_history) + [HumanMessage(content="Can you see now?")]
    )
    projected_tool = next(
        m for m in next_turn_view
        if isinstance(m, dict) and m.get("role") == "tool"
    )
    assert json.loads(projected_tool["content"])["reason"] == "disabled"
    assert json.loads(projected_tool["content"])["status"] == "unavailable"
    assert all("metadata" not in m for m in _normalize_messages(next_turn_view))
