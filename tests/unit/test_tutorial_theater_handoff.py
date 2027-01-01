"""The tutorial's fake rain crosses into one ordinary request only after a deliberate click."""
import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

import httpx2 as httpx
import pytest
from fastapi import FastAPI, Request
from starlette.websockets import WebSocketState

from main_logic import core, tutorial_theater, turn_context
from main_logic.core.asr_runtime import AsrRuntimeMixin
from main_logic.omni_offline_client import TurnContext
from main_routers import icebreaker_router as api, terminal_control
from main_routers.characters_router import crud
from main_routers.system_router import AUTOSTART_CSRF_TOKEN
from tests.unit.test_core_game_route_memory_contract import (
    _make_callback_media_manager, _make_offline_session_for_callback_media,
)
from tests.unit.test_turn_context_request_view import (
    _client, _handler, _round_step, _saved, _text_step, _view,
)
from utils.config_manager.reserved_schema import assign_new_character_uid
from utils.llm_client import HumanMessage, SystemMessage

pytestmark = pytest.mark.unit
_URL = "http://127.0.0.1:48911"
_PAGE = {"tid": "test-terminal", "pid": "test-page", "lanlan_name": "Test-Neko"}


def _request(data, *, origin=_URL, csrf=AUTOSTART_CSRF_TOKEN, site="same-origin"):
    async def receive():
        return {"type": "http.request", "body": json.dumps(data).encode()}

    headers = {"host": "127.0.0.1:48911", "content-type": "application/json",
               "sec-fetch-site": site, "x-csrf-token": csrf, "origin": origin}
    return Request({
        "type": "http", "method": "POST", "scheme": "http", "path": "/api/icebreaker/tutorial-theater",
        "headers": [(k.encode(), v.encode()) for k, v in headers.items() if v is not None],
        "client": ("127.0.0.1", 55555),
    }, receive)


@pytest.fixture
def host(monkeypatch, request):
    host = _make_callback_media_manager(_make_offline_session_for_callback_media())
    name = host.lanlan_name = getattr(request, "param", _PAGE["lanlan_name"])
    host._init_session_lifecycle_state()
    host._session_generation = 3
    host._user_turn_serial = 5
    host.character_basic_config = {name: {}}
    host._window_initial_uid = assign_new_character_uid(host.character_basic_config[name])
    host.websocket = SimpleNamespace(
        client_state=WebSocketState.CONNECTED, query_params={**_PAGE, "lanlan_name": name},
        send_json=AsyncMock(), send_text=AsyncMock(),
    )
    host.input_mode = "text"
    holder = terminal_control.Terminal(
        name, host.websocket, uuid4(), _PAGE["tid"], _PAGE["pid"], "controller", 1,
    )
    roster = SimpleNamespace(manager=lambda: host, holder=holder, approved=False)
    monkeypatch.setitem(terminal_control._rosters, name, roster)
    monkeypatch.setattr(api, "get_session_manager", lambda: {name: host})
    config = SimpleNamespace(aload_characters=AsyncMock(return_value={"当前猫娘": name}))
    monkeypatch.setattr(api, "get_config_manager", lambda: config)
    monkeypatch.setattr(crud, "_catgirl_switch_revision", 1)
    monkeypatch.setattr(crud, "_catgirl_switch_revision_target", name)
    monkeypatch.setattr(api, "_cache_icebreaker_context_memory", AsyncMock())
    monkeypatch.setattr(api, "record_tutorial_choice", Mock())
    monkeypatch.setattr("main_logic.omni_offline_client._genai_support._GENAI_AVAILABLE", True)
    monkeypatch.setattr("utils.token_tracker.TokenTracker.get_instance", lambda: None)
    yield host
    api._cache_icebreaker_context_memory.assert_not_awaited()
    api.record_tutorial_choice.assert_not_called()


async def _begin(**options):
    result = await api.tutorial_theater_begin(_request(_PAGE, **options))
    assert result["ok"], result
    return {**_PAGE, "character_uid": result["character_uid"], "ticket": result["ticket"],
            "choice": "a", "completed": True}


async def _pending(choice="a"):
    data = await _begin()
    result = await api.tutorial_theater_finish(_request({**data, "choice": choice}))
    assert result["ok"] and result["status"] == "pending"
    return data


def _install_client(host, client):
    """Register under the real startup owner, without connecting to a provider."""
    deadline = asyncio.get_running_loop().time() + 10
    operation, token = host._claim_start_operation(host.websocket, "new", "text", deadline)
    try:
        record = host._register_connection(client)
        assert record.operation is operation
        host.session, host.is_active = client, True
        return record
    finally:
        host._finish_start_operation(operation, token)


def _take(host, context=None):
    host._user_turn_serial += 1
    return turn_context.with_task_note(host, context, host.session, "刚才怎么回事呀？")


@pytest.mark.parametrize("options", [
    {"origin": "null"}, {"origin": None}, {"origin": "file://"},
    {"origin": "http://127.0.0.1:49999"}, {"site": "cross-site"}, {"csrf": None},
])
async def test_only_the_app_origin_with_csrf_can_stage_or_finish(host, options):
    for call, data in [(api.tutorial_theater_begin, _PAGE), (api.tutorial_theater_finish, await _begin())]:
        result = await call(_request(data, **options))
        if not isinstance(result, dict):
            assert result.status_code == 403
        else:
            assert not result["ok"]
    assert _take(host) is None


async def test_ticket_bound_to_controller_and_explicit_completed_branch(host):
    data = await _begin()
    for bad in ({"text": "custom"}, {"choice": "c"}, {"choice": []}, {"completed": 1},
                {"ticket": "wrong"}, {"pid": "other"}, {"tid": "other"}, {"character_uid": "other"}):
        result = await api.tutorial_theater_finish(_request({**data, **bad}))
        assert not result["ok"]
    assert host._tutorial_theater.choice == ""
    replacement = await _pending()
    for invalid in [data, replacement]:
        assert not (await api.tutorial_theater_finish(_request(invalid)))["ok"]
    assert host._user_turn_serial == 5
    host.websocket.send_json.assert_not_awaited()
    host.websocket.send_text.assert_not_awaited()


async def test_only_the_completed_scene_can_supply_context(host):
    # Neither a retired client flag nor an extra line can change the story.
    data = await _begin()
    for extra in ({"revealed": True}, {"revealed": False}, {"reply": "extra"}, {"script": "extra"}):
        for call, payload in ((api.tutorial_theater_begin, _PAGE), (api.tutorial_theater_finish, data)):
            response = await call(_request({**payload, **extra}))
            assert response == {"ok": False, "reason": "invalid_request"}
    assert (await api.tutorial_theater_finish(_request(data)))["ok"]
    cue = _take(host).request_ephemeral().content
    assert "这句出自剧本" in cue and "演出已结束" in cue


async def test_replay_only_carries_the_current_performance(host):
    await _pending("b")
    first = _take(host)
    assert "打雷" in first.request_ephemeral().content
    await _pending("a")
    assert first.request_ephemeral() is None
    second = _take(host).request_ephemeral().content
    assert "猫耳朵" in second and "打雷" not in second


@pytest.mark.parametrize("state", ["expired", "other_uid", "switch_back", "reconnect", "generation",
                                   "new_session", "other_manager", "reload", "another_turn", "game",
                                   "abandon", "reloaded", "provider_reconnect", "handover", "lost_scope"])
@pytest.mark.parametrize("phase", ["finish", "read"])
async def test_revalidate_before_finish_and_on_each_request(host, monkeypatch, state, phase):
    if phase == "read":
        await _pending()
        context = _take(host)
        assert "猫耳朵" in context.request_ephemeral().content
    else:
        data = await _begin()
    if state == "expired":
        host._tutorial_theater.deadline = 0
    elif state == "other_uid":
        assign_new_character_uid(host.character_basic_config[host.lanlan_name])
    elif state == "switch_back":
        crud.ensure_current_catgirl_switch_revision("other")
        crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    elif state == "reconnect":
        host.websocket = SimpleNamespace(**vars(host.websocket))
    elif state == "generation":
        host._session_generation += 1
    elif state == "new_session":
        host.session = _make_offline_session_for_callback_media()
    elif state == "other_manager":
        monkeypatch.setattr(api, "get_session_manager", lambda: {})
    elif state == "reload":
        host._reload_pending = True
    elif state == "abandon":
        host._user_session_abandon_epoch += 1
    elif state == "reloaded":
        host._reload_generation = 123
    elif state == "provider_reconnect":
        host.session._connection_generation = 123
    elif state == "handover":
        terminal_control._rosters[host.lanlan_name].approved = True
    elif state == "lost_scope":
        host.websocket._neko_action_scope = "another"
    elif state == "another_turn":
        host._user_turn_serial += 1
    elif state == "game":
        monkeypatch.setattr(tutorial_theater, "is_external_route_locked", lambda name: True)
    if phase == "read":
        assert context.request_ephemeral() is None
    else:
        assert not (await api.tutorial_theater_finish(_request(data)))["ok"]


@pytest.mark.parametrize("generation", [1, 2])
async def test_idle_window_may_start_just_one_new_text_session(host, generation):
    host.session = None
    host.input_mode = "audio"  # a new manager's default, before a real send
    host.is_active = False
    await _pending("b")
    host.input_mode = "text"
    host._session_generation += generation - 1
    _install_client(host, _make_offline_session_for_callback_media())
    context = _take(host)
    if generation == 1:
        assert "打雷" in context.request_ephemeral().content
    else:
        assert context is None


async def test_no_injection_into_realtime_or_occupied_routes(host, monkeypatch):
    monkeypatch.setattr(tutorial_theater, "is_theater_active", lambda name: True)
    assert (await api.tutorial_theater_begin(_request(_PAGE)))["reason"] == "route_busy"
    monkeypatch.setattr(tutorial_theater, "is_theater_active", lambda name: False)
    host.session = SimpleNamespace(prime_context=AsyncMock())
    assert (await api.tutorial_theater_begin(_request(_PAGE)))["reason"] == "unsupported_session"
    host.session.prime_context.assert_not_awaited()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_ephemeral_in_real_provider_request_loop_only(host, provider):
    client = host.session = _client(provider, handler=_handler())
    client.script = [_round_step(provider, "c1"), _text_step(provider, "好呀"), _text_step(provider, "嗯")]
    await _pending("b")
    context = _take(host, TurnContext(ephemeral=HumanMessage(content="earlier"), task_note="last"))
    assert not context.empty
    assert turn_context.with_task_note(host, None, client, "duplicate") is None
    await client.stream_text("刚才怎么回事呀？", turn_context=context)
    await client.stream_text("继续")
    assert len(client.requests) == 3
    for index, request in enumerate(client.requests):
        texts = [text for _role, text, _calls in _view(request, provider)]
        if index < 2:
            cue = texts[texts.index("刚才怎么回事呀？") + 1]
            assert cue.startswith("earlier\n") and cue.endswith("\nlast")
            assert all(part in cue for part in ("教程小剧场", "车站", "打雷", "再待一会儿", "这句出自剧本", "别当成现实"))
            assert "猫耳朵" not in cue
        else:
            assert "教程小剧场" not in "".join(texts)
    assert "教程小剧场" not in _saved(client)


async def test_independent_asr_uses_same_ephemeral_projection(host):
    host.input_mode = "audio"
    host.session.stream_text = AsyncMock()
    host.response_backend = "offline_vlm"
    host.ensure_tts_pipeline_alive = AsyncMock()
    await _pending()
    host._user_turn_serial += 1
    await AsrRuntimeMixin._submit_core_voice_turn(host, "刚才？", turn_id="asr")
    context = host.session.stream_text.await_args.kwargs["turn_context"]
    assert "猫耳朵" in context.request_ephemeral().content


@pytest.mark.parametrize("mode", ["ordinary", "queued_before_click", "synthetic"])
async def test_original_composer_dispatches_actual_words_only(host, monkeypatch, mode):
    monkeypatch.setattr(turn_context, "_post_json", AsyncMock(return_value=None))
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda _name, _text: None)
    host.session_start_time = None
    host.memory_server_port = 1
    host._focus_inline_decision = AsyncMock(return_value=False)
    host._send_turn_abandoned = AsyncMock()
    host.session.stream_text = AsyncMock()
    await _pending()
    frame = {
        "input_type": "text", "source": "react-chat-window", "data": "刚才？", "request_id": "typed",
    }
    if mode == "queued_before_click":
        frame["_user_input_ingress_time"] = host._tutorial_theater.accepted_at - 1
    if mode == "synthetic":
        frame["source"] = "avatar-drop"
    await core.LLMSessionManager._process_stream_data_internal(host, frame)
    host.session.stream_text.assert_awaited_once()
    sent = host.session.stream_text.await_args
    assert sent.args == ("刚才？",)
    if mode == "ordinary":
        assert "猫耳朵" in sent.kwargs["turn_context"].request_ephemeral().content
        host.current_speech_id = "overtaken"
        assert sent.kwargs["turn_context"].request_ephemeral() is None
    else:
        assert not getattr(sent.kwargs.get("turn_context"), "read_tutorial", None)


@pytest.mark.parametrize("locale,scene,tease,thunder,written,actor,other_role", [
    ("zh-CN", "教程小剧场", "耳朵却露了馅", "她吓了一跳，随后笑了", "这句出自剧本", "若你就是悠怡", "保持原身份"),
    ("zh-TW", "教學小劇場", "耳朵卻露了餡", "她嚇了一跳，接著笑了", "這句出自劇本", "若你就是悠怡", "保持原身分"),
    ("en", "tutorial play", "ears gave her away", "jumped, then giggled", "That line was in the script", "If you’re Youyi", "stay yourself"),
    ("ja", "寸劇", "耳だけ見えて", "びくっとしてから笑った", "これは台本のセリフ", "あなたがユーイなら", "自分らしく"),
    ("ko", "튜토리얼 연극", "귀가 삐죽", "깜짝 놀랐다가 웃었어", "이 말은 대본에 있는 대사", "네가 유이라면", "너답게"),
    ("es", "obra del tutorial", "orejas la delataron", "respingo y luego se rio", "Esa frase estaba en el guion", "Si eres Youyi", "conserva tu identidad"),
    ("pt", "peça do tutorial", "orelhas a entregaram", "susto e depois riu", "Essa fala estava no roteiro", "Se você é a Yui", "mantenha sua identidade"),
    ("ru", "учебной сценке", "ушки видны", "вздрогнула и хихикнула", "Эта реплика из сценария", "Если ты Юи", "не присваивай её слова"),
])
async def test_both_ending_cues_are_fixed_localized_and_exclusive(
    host, locale, scene, tease, thunder, written, actor, other_role,
):
    host.user_language = locale
    for choice, present, absent in (("a", tease, thunder), ("b", thunder, tease)):
        await _pending(choice)
        context = _take(host)
        assert not context.empty
        cue = context.request_ephemeral().content
        assert all(fragment in cue for fragment in (scene, present, written, actor, other_role))
        assert absent not in cue and "{" not in cue and host.lanlan_name not in cue
        # A stage role must not supply the user's form of address to the ordinary chat.
        for title in ("主人", "老师", "老師", "搭档", "搭檔", "先生", "相棒", "주인", "선생님", "파트너",
                      "master", "teacher", "partner", "patrón", "amo ", "mestre", "господин", "хозяин"):
            assert title not in cue.casefold()
        assert len(cue.encode()) < 700


@pytest.mark.parametrize("locale", ["zh-CN", "zh-TW", "en", "ja", "ko", "es", "pt", "ru"])
async def test_handoff_quotes_the_play_without_supplying_an_answer(host, locale):
    from pathlib import Path

    host.user_language = locale
    folder = Path(__file__).resolve().parents[2] / "experiments" / "yui-everyday" / "locales"
    script = json.loads((folder / f"{locale}.json").read_text(encoding="utf-8"))
    await _pending()
    cue = _take(host).request_ephemeral().content

    def words(text):
        return "".join(c for c in text.casefold() if c.isalnum())

    first, last = (words(script["voice"][key]) for key in ("1510", "1511"))
    record = words(cue)
    assert record.count(first) == record.count(last) == 1
    assert record.index(first) < record.index(last)
    assert words(script["voice"]["1512"]) not in words(cue)
    assert not {"endA", "endB", "endC", "askScript"}.intersection(script["ui"])
    assert not set(map(str, range(1701, 1707))).intersection(script["voice"])


async def test_fixed_role_window_is_bound_to_its_own_character(host):
    host.websocket.query_params["character_uid"] = host._window_initial_uid
    await _pending()
    crud.ensure_current_catgirl_switch_revision("another default window")
    assert "猫耳朵" in _take(host).request_ephemeral().content
    host.websocket.query_params["character_uid"] = "wrong"
    assert (await api.tutorial_theater_begin(_request(_PAGE)))["reason"] == "host_unavailable"


async def test_started_during_play_is_pinned_before_acceptance(host):
    host.session, host.is_active = None, False
    data = await _begin()
    _install_client(host, _make_offline_session_for_callback_media())
    assert (await api.tutorial_theater_finish(_request(data)))["ok"]
    host.session = _make_offline_session_for_callback_media()
    assert _take(host) is None


async def test_pending_expires_and_an_older_timer_cannot_clear_its_replacement(host, monkeypatch):
    monkeypatch.setattr(tutorial_theater, "_CHAT_SECONDS", 0)
    await _pending()
    first = host._tutorial_theater
    await _begin()
    assert first.timer.cancelled()
    await asyncio.sleep(0)
    assert host._tutorial_theater.token
    await _pending()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert host._tutorial_theater is None


async def test_an_unavailable_registry_cannot_break_the_actual_reply(host, monkeypatch):
    await _pending()
    context = _take(host, TurnContext(ephemeral=HumanMessage(content="existing")))
    monkeypatch.setattr(api, "get_session_manager", Mock(side_effect=RuntimeError("retired")))
    assert context.request_ephemeral().content == "existing"


@pytest.mark.parametrize("idle,choice", [(True, "a"), (False, "b")])
@pytest.mark.parametrize("provider", ["openai", "gemini"])
@pytest.mark.parametrize("host", ["林悠怡", "小满"], indirect=True)
@pytest.mark.parametrize("question", ["刚才那句是什么意思", "刚才的雨是你学的？", "今天吃什么好"])
async def test_app_post_then_real_composer_reaches_only_the_selected_provider_turn(
    host, monkeypatch, caplog, idle, choice, provider, question,
):
    """Exercise ASGI, real turn dispatch and provider views without memory, tools or network."""
    app = FastAPI()
    app.include_router(api.router)
    monkeypatch.setattr(turn_context, "_post_json", AsyncMock(return_value=None))
    monkeypatch.setattr(core, "aload_global_conversation_settings", AsyncMock(return_value={}))
    monkeypatch.setattr(core, "dispatch_text_user_message", lambda _name, _text: None)
    host._init_session_lifecycle_state()
    host._activity_tracker.on_ai_message = Mock()
    host.session_start_time = None
    host.memory_server_port = 1
    host._focus_inline_decision = AsyncMock(return_value=False)
    client = _client(provider)
    if provider == "gemini":
        models = client._genai_client.aio.models
        models.generate_content_stream = AsyncMock(wraps=models.generate_content_stream)
    role = f"你叫{host.lanlan_name}。"
    client.lanlan_name = host.lanlan_name
    client._conversation_history = [SystemMessage(content=role)]
    page = {**_PAGE, "lanlan_name": host.lanlan_name}
    client.script = [_text_step(provider, "好呀"), _text_step(provider, "嗯")]
    host.session, host.is_active = (None, False) if idle else (client, True)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 52216))
    headers = {"Origin": _URL, "X-CSRF-Token": AUTOSTART_CSRF_TOKEN, "Sec-Fetch-Site": "same-origin"}
    async with httpx.AsyncClient(transport=transport, base_url=_URL, headers=headers) as browser:
        path = "/api/icebreaker/tutorial-theater/"
        begun = (await browser.post(path + "begin", json=page)).json()
        assert begun["ok"]
        finish = {**page, "ticket": begun["ticket"], "character_uid": begun["character_uid"],
                  "choice": choice, "completed": True}
        assert (await browser.post(path + "finish", json=finish)).json()["status"] == "pending"
        assert not (await browser.post(path + "finish", json=finish)).json()["ok"]
    assert not client.requests
    if idle:
        _install_client(host, client)
    await host._process_stream_data_internal({
        "input_type": "text", "source": "react-chat-window", "data": question, "request_id": "typed-first",
    })
    await host._process_stream_data_internal({
        "input_type": "text", "source": "react-chat-window", "data": "换个话题", "request_id": "typed-next",
    })
    assert len(client.requests) == 2
    assert "Error sending data" not in caplog.text
    first, second = ([text for _, text, _ in _view(request, provider)] for request in client.requests)
    assert first.count(question) == 1
    cue = first[first.index(question) + 1]
    assert ("猫耳朵" if choice == "a" else "打雷") in cue
    assert "对方接林悠怡下班" in cue and "悠怡学雨声" in cue
    assert cue.count("我就是想跟你再待一会儿") == 1 and "这句出自剧本" in cue
    assert cue.count("刚才那句，是剧本里的。") == 1 and "红着脸" in cue
    assert "演出已结束" in cue and "追问" not in cue and "真心话" not in cue
    assert "若你就是悠怡" in cue and "否则保持原身份" in cue and "别把她的台词说成自己的" in cue
    assert role in _saved(client)
    if provider == "gemini":
        # Gemini sends the role separately from the contents array.
        calls = models.generate_content_stream.await_args_list
        assert [call.kwargs["config"].system_instruction for call in calls] == [role, role]
    else:
        assert first[0] == second[0] == role
    if host.lanlan_name != "林悠怡":
        assert "悠怡" not in _saved(client) and all("悠怡" not in line for line in second)
    for marker in ("教程小剧场", "这句出自剧本", "我就是想跟你再待一会儿", "刚才那句，是剧本里的。"):
        assert marker not in "".join(second) and marker not in _saved(client)
