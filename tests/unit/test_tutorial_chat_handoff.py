"""One desktop follow-up may inform an actual user turn. No game route or scripted send."""

import asyncio
import json
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_logic import core, turn_context, tutorial_chat, tutorial_theater
from main_logic.omni_offline_client import TurnContext
from main_routers import icebreaker_router as api, terminal_control
from main_routers.characters_router import crud
from main_routers.system_router import AUTOSTART_CSRF_TOKEN
from tests.unit.test_tutorial_theater_handoff import (
    _PAGE, _URL, _begin, _install_client, _pending, _request, _take, host,
)
from tests.unit.test_turn_context_request_view import (
    _client, _handler, _round_step, _saved, _text_step, _view,
)
from utils.icebreaker_route_state import activate_icebreaker_route, finalize_icebreaker_route
from utils.llm_client import HumanMessage

pytestmark = pytest.mark.unit
_BRANCHES = {1: ("ear", "cushion", "other"), 7: ("photo", "declined"), 13: ("both", "one")}


def _payload(host, day=14, branch="default"):
    return {**_PAGE, "character_uid": host._window_initial_uid, "day": day, "branch": branch}


async def _reserve(host, day=14, branch="default"):
    data = _payload(host, day, branch)
    result = await api.tutorial_chat_begin(_request(data))
    assert result["ok"] and result["ticket"]
    assert set(result) == {"ok", "character_uid", "lanlan_name", "ticket"}
    return {**data, "ticket": result["ticket"], "completed": True}


async def _complete(host, day=14, branch="default"):
    data = await _reserve(host, day, branch)
    result = await api.tutorial_chat_finish(_request(data))
    assert result["ok"] and result["status"] == "pending"
    return data


@pytest.mark.parametrize("kind", ["daily", "withdraw", "theater"])
@pytest.mark.parametrize("switched", [False, True])
async def test_finish_waits_for_config_read_but_rejects_a_switch_back(host, kind, switched):
    if kind == "theater":
        data, finish = await _begin(), api.tutorial_theater_finish
    else:
        data, finish = await _reserve(host), api.tutorial_chat_finish
        data["completed"] = kind != "withdraw"
    async with crud.character_config_mutation_lock:
        pending = asyncio.create_task(finish(_request(data)))
        await asyncio.sleep(0)
        if switched:
            crud.ensure_current_catgirl_switch_revision("another")
            crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    result = await asyncio.wait_for(pending, 2)
    if switched:
        assert not result["ok"] and result["reason"] == "stale_ticket"
    else:
        assert result["ok"] and result["status"] == ("cancelled" if kind == "withdraw" else "pending")


@pytest.mark.parametrize("locale", ["zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"])
async def test_all_scenes_follow_the_server_locale_and_never_include_player_drafts(host, locale):
    for day in range(1, 15):
        rows = json.loads((tutorial_chat._AFTER / f"{day:02}.json").read_text(encoding="utf-8"))[locale]
        for branch in _BRANCHES.get(day, ("default",)):
            row = rows if branch == "default" else rows[branch]
            await _complete(host, day, branch)
            host.user_language = locale
            reply = _take(host).request_ephemeral().content
            assert row["context"] in reply
            if branch == "other":
                assert "line" not in row and reply.endswith(row["context"])
            else:
                assert row["line"] in reply
            assert all(draft not in reply for draft in row["replies"])
            assert host.lanlan_name not in reply and len(reply.encode("utf-8")) < 700
            assert turn_context.with_task_note(host, None, host.session, "duplicate") is None
    host.websocket.send_json.assert_not_awaited()
    host.websocket.send_text.assert_not_awaited()


@pytest.mark.parametrize("bad", [
    {"day": 0}, {"day": 15}, {"day": 1.0, "branch": "ear"}, {"day": True, "branch": "ear"},
    {"day": "14"}, {"day": "../14"}, {"branch": []}, {"branch": "ear"}, {"day": 13},
    {"day": 7, "branch": "other"}, {"day": 1, "branch": "photo"},
    {"line": "invented"}, {"context": "invented"}, {"replies": []}, {"locale": "en"},
    {"choice": "a"}, {"character_uid": ""}, {"tid": ""}, {"pid": None},
])
async def test_only_exact_payloads_can_authorize_a_scene(host, bad):
    valid = await _reserve(host)
    for call, payload in ((api.tutorial_chat_begin, _payload(host)), (api.tutorial_chat_finish, valid)):
        assert not (await call(_request({**payload, **bad})))["ok"]
    assert (await api.tutorial_chat_finish(_request(valid)))["ok"]


async def test_all_identity_and_scene_fields_are_required(host):
    valid = await _reserve(host)
    for call, payload in ((api.tutorial_chat_begin, _payload(host)), (api.tutorial_chat_finish, valid)):
        for required in payload:
            incomplete = {k: v for k, v in payload.items() if k != required}
            assert not (await call(_request(incomplete)))["ok"]
    assert (await api.tutorial_chat_finish(_request(valid)))["ok"]


@pytest.mark.parametrize("options", [
    {"origin": None}, {"site": "cross-site"}, {"origin": "http://127.0.0.1:50000"}, {"csrf": None},
])
async def test_both_endpoints_require_the_controller_origin_and_mutation_headers(host, options):
    for call, data in [(api.tutorial_chat_begin, _payload(host)), (api.tutorial_chat_finish, await _reserve(host))]:
        result = await call(_request(data, **options))
        assert not result["ok"] if isinstance(result, dict) else result.status_code == 403
    assert _take(host) is None


@pytest.mark.parametrize("confirmed", [False, True])
async def test_can_withdraw_the_exact_unclaimed_scene_only(host, confirmed):
    data = await _reserve(host, 7, "declined")
    ticket = host._tutorial_theater
    for change in ({"completed": 0}, {"completed": 1}, {"completed": None}, {"completed": "false"},
                   {"ticket": "wrong"}, {"ticket": "私"}, {"tid": "another"}, {"pid": "another"},
                   {"branch": "photo"}, {"day": 13, "branch": "both"}, {"character_uid": "other"}):
        assert not (await api.tutorial_chat_finish(_request({**data, **change})))["ok"]
    if confirmed:
        assert (await api.tutorial_chat_finish(_request(data)))["ok"]
        assert not (await api.tutorial_chat_finish(_request(data)))["ok"]
    cancel = {**data, "completed": False}
    assert (await api.tutorial_chat_finish(_request(cancel)))["status"] == "cancelled"
    assert host._tutorial_theater is None and ticket.timer.cancelled()
    assert not (await api.tutorial_chat_finish(_request(data)))["ok"]
    assert _take(host) is None


@pytest.mark.parametrize("confirmed", [False, True])
async def test_new_route_blocks_accepting_a_cue_but_the_controller_can_still_withdraw(host, confirmed):
    data = await _reserve(host)
    if confirmed:
        assert (await api.tutorial_chat_finish(_request(data)))["ok"]
    name = host.lanlan_name
    activate_icebreaker_route(name, "icebreaker-day1-candy-fixture")
    try:
        assert not (await api.tutorial_chat_finish(_request(data)))["ok"]
        cancel = {**data, "completed": False}
        assert not (await api.tutorial_chat_finish(_request({**cancel, "pid": "other"})))["ok"]
        assert (await api.tutorial_chat_finish(_request(cancel)))["status"] == "cancelled"
    finally:
        finalize_icebreaker_route(name, session_id="icebreaker-day1-candy-fixture")
    assert _take(host) is None


async def test_ticket_replacement_and_the_original_curtain_call_are_isolated(host):
    old = await _complete(host, 1, "ear")
    daily = await _complete(host, 13, "one")
    assert not (await api.tutorial_chat_finish(_request({**old, "completed": False})))["ok"]
    theatre = await _begin()
    assert not (await api.tutorial_chat_finish(_request({**daily, "completed": False})))["ok"]
    assert not (await api.tutorial_chat_finish(_request({**daily, "ticket": theatre["ticket"]})))["ok"]
    for pending in (False, True):
        if pending:
            assert (await api.tutorial_theater_finish(_request(theatre)))["ok"]
        assert (await api.tutorial_chat_begin(_request(_payload(host))))["reason"] == "route_busy"
    assert "这句出自剧本" in _take(host).request_ephemeral().content
    data = await _reserve(host)
    assert not (await api.tutorial_theater_finish(_request({**theatre, "ticket": data["ticket"]})))["ok"]
    assert (await api.tutorial_chat_finish(_request(data)))["ok"]
    reader = _take(host)
    assert not (await api.tutorial_chat_finish(_request({**data, "completed": False})))["ok"]
    await _pending()
    assert reader.request_ephemeral() is None


async def test_first_day_must_leave_its_icebreaker_before_starting_a_followup(host):
    name = host.lanlan_name
    activate_icebreaker_route(name, "icebreaker-day1-candy-fixture")
    try:
        result = await api.tutorial_chat_begin(_request(_payload(host, 1, "other")))
        assert result["reason"] == "route_busy"
    finally:
        finalize_icebreaker_route(name, session_id="icebreaker-day1-candy-fixture")
    await _complete(host, 1, "other")
    row = json.loads((tutorial_chat._AFTER / "01.json").read_text(encoding="utf-8"))["zh-CN"]["other"]
    cue = _take(host).request_ephemeral().content
    assert cue.endswith(row["context"]) and "line" not in row


@pytest.mark.parametrize("state", [
    "timeout", "second_turn", "new_socket", "switch_back", "reload", "abandon", "session", "handover", "route",
])
@pytest.mark.parametrize("claimed", [False, True])
async def test_ownership_is_rechecked_at_dispatch_and_each_provider_request(host, state, claimed, monkeypatch):
    await _complete(host)
    ticket = host._tutorial_theater
    assert 299 < ticket.deadline - tutorial_theater.time.monotonic() <= 300
    reader = _take(host) if claimed else None
    if state == "timeout":
        ticket.deadline = 0
    elif state == "second_turn":
        host._user_turn_serial += 1
    elif state == "new_socket":
        host.websocket = SimpleNamespace(**vars(host.websocket))
    elif state == "switch_back":
        crud.ensure_current_catgirl_switch_revision("other")
        crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    elif state == "reload":
        host._reload_generation = 1
    elif state == "abandon":
        host._user_session_abandon_epoch += 1
    elif state == "session":
        host.session._connection_generation = 100
    elif state == "handover":
        terminal_control._rosters[host.lanlan_name].approved = True
    elif state == "route":
        monkeypatch.setattr(tutorial_theater, "is_theater_active", lambda _: True)
    if claimed:
        assert reader.request_ephemeral() is None
    else:
        assert _take(host) is None


@pytest.mark.parametrize("broken", [None, b"{}", b"[]", b"{", b" " * 32769, "long", "newline"])
async def test_unavailable_or_unbounded_copy_cannot_overwrite_another_ticket(host, monkeypatch, tmp_path, broken):
    await _complete(host)
    previous = host._tutorial_theater
    path = tmp_path / "14.json"
    if isinstance(broken, str):
        original = json.loads((tutorial_chat._AFTER / path.name).read_text(encoding="utf-8"))
        original["zh-CN"]["context"] = "x" * 129 if broken == "long" else "one\ntwo"
        path.write_text(json.dumps(original), encoding="utf-8")
    elif broken is not None:
        path.write_bytes(broken)
    monkeypatch.setattr(tutorial_chat, "_AFTER", tmp_path)
    assert (await api.tutorial_chat_begin(_request(_payload(host))))["reason"] == "scene_unavailable"
    assert host._tutorial_theater is previous


async def test_message_queued_before_confirmation_cannot_receive_or_replay_the_scene(host):
    await _complete(host)
    host._user_turn_serial += 1
    assert turn_context.with_task_note(
        host, None, host.session, "queued", ingress_time=host._tutorial_theater.accepted_at - 1,
    ) is None
    assert _take(host) is None


@pytest.mark.parametrize("replacement", [
    "new_day", "withdraw", "user", "theater", "reload", "reconnect", "abandon", "cancel",
])
async def test_delayed_file_read_cannot_overwrite_a_later_action(host, monkeypatch, replacement):
    started, release = asyncio.Event(), asyncio.Event()
    thread = asyncio.to_thread

    async def pause(fn, *args, **kwargs):
        if fn is tutorial_chat.load_scene and args[0] == 7:
            started.set()
            await release.wait()
        return await thread(fn, *args, **kwargs)

    monkeypatch.setattr(asyncio, "to_thread", pause)
    slow = asyncio.create_task(api.tutorial_chat_begin(_request(_payload(host, 7, "photo"))))
    await asyncio.wait_for(started.wait(), timeout=2)
    if replacement == "user":
        host._user_turn_serial += 1
    elif replacement == "reload":
        host._reload_generation = 1
    elif replacement == "reconnect":
        host.session._connection_generation = 42
    elif replacement == "abandon":
        host._user_session_abandon_epoch += 1
    elif replacement == "cancel":
        slow.cancel()
    elif replacement == "theater":
        await _pending()
    else:
        data = await _complete(host)
        if replacement == "withdraw":
            await api.tutorial_chat_finish(_request({**data, "completed": False}))
    current = getattr(host, "_tutorial_theater", None)
    release.set()
    if replacement == "cancel":
        with pytest.raises(asyncio.CancelledError):
            await slow
    else:
        assert not (await slow)["ok"]
    assert not hasattr(host, "_tutorial_chat_opening")
    assert getattr(host, "_tutorial_theater", None) is current


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_provider_request_only_even_on_tool_rounds(host, provider):
    client = host.session = _client(provider, handler=_handler())
    client.script = [_round_step(provider, "c1"), _text_step(provider, "好呀"), _text_step(provider, "嗯")]
    await _complete(host)
    context = _take(host, TurnContext(ephemeral=HumanMessage(content="earlier"), task_note="last"))
    await client.stream_text("刚才猜了什么？", turn_context=context)
    await client.stream_text("说点别的")
    assert len(client.requests) == 3
    for index, request in enumerate(client.requests):
        texts = [text for _, text, _ in _view(request, provider)]
        if index < 2:
            cue = texts[texts.index("刚才猜了什么？") + 1]
            assert cue.startswith("earlier\n") and cue.endswith("\nlast") and "先猜了猫" in cue
        else:
            assert "先猜了猫" not in "".join(texts)
    assert "先猜了猫" not in _saved(client)


@pytest.mark.parametrize("day", [14, 15])
@pytest.mark.parametrize("replacement", ["same", "registered_swap", "unknown_swap", "retired"])
async def test_idle_ticket_is_owned_by_the_client_of_the_first_start(host, day, replacement):
    host.session, host.is_active = None, False
    if day == 15:
        await _pending()
    else:
        await _complete(host)
    original = _install_client(host, _client("openai"))
    if replacement != "same":
        original.retired = True
        if replacement != "retired":
            host.session = _client("openai")
            if replacement == "registered_swap":
                assert host._register_connection(host.session).operation is None
    assert host._session_generation == original.operation.generation
    context = _take(host)
    if replacement == "same":
        assert ("先猜了猫" if day == 14 else "猫耳朵") in context.request_ephemeral().content
    else:
        assert context is None


@pytest.mark.parametrize("idle", [False, True])
@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_real_asgi_and_composer_deliver_only_the_first_actual_turn(host, monkeypatch, idle, provider):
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
    client.script = [_text_step(provider, "好呀"), _text_step(provider, "嗯")]
    host.session, host.is_active = (None, False) if idle else (client, True)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 52216))
    headers = {"origin": _URL, "x-csrf-token": AUTOSTART_CSRF_TOKEN, "sec-fetch-site": "same-origin"}
    async with httpx.AsyncClient(transport=transport, base_url=_URL, headers=headers) as browser:
        base = "/api/icebreaker/tutorial-chat/"
        page = _payload(host)
        started = (await browser.post(base + "begin", json=page)).json()
        finish = {**page, "ticket": started["ticket"], "completed": True}
        assert (await browser.post(base + "finish", json=finish)).json()["status"] == "pending"
    assert not client.requests
    if idle:
        _install_client(host, client)
    for step, text in enumerate(("今天吃什么", "午饭呢")):
        await host._process_stream_data_internal({
            "input_type": "text", "source": "react-chat-window", "data": text, "request_id": f"act-{step}",
        })
    assert len(client.requests) == 2
    first, second = ([text for _, text, _ in _view(r, provider)] for r in client.requests)
    assert first.count("今天吃什么") == 1 and "先猜了猫" in first[first.index("今天吃什么") + 1]
    assert "先猜了猫" not in "".join(second) and "先猜了猫" not in _saved(client)
