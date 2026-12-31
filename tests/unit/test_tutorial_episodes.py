"""A confirmed desktop lesson may enter one temporary A/B exchange, never history."""

import asyncio
import json
from unittest.mock import AsyncMock, Mock

import httpx2 as httpx
import pytest
from fastapi import FastAPI

from main_logic import tutorial_chat, tutorial_theater
from main_routers import icebreaker_router as api
from main_routers.system_router import AUTOSTART_CSRF_TOKEN
from tests.unit.test_core_game_route_memory_contract import _FakeAliveThread
from tests.unit.test_icebreaker_router import _FakeConfigManager, _FakeLlm
from tests.unit.test_turn_context_request_view import _client, _saved, _text_step, _view
from tests.unit.test_tutorial_chat_handoff import _complete, _payload, _reserve
from tests.unit.test_tutorial_theater_handoff import _PAGE, _URL, _pending, _request, _take, host
from utils.icebreaker_route_state import (
    _get_active_icebreaker_route_state, activate_icebreaker_route, finalize_icebreaker_route,
)

pytestmark = pytest.mark.unit
_BRANCHES = {1: ("ear", "cushion", "other"), 7: ("photo", "declined"), 13: ("both", "one"), 15: ("A", "B")}


@pytest.fixture(autouse=True)
def clean_up(host):
    yield
    finalize_icebreaker_route(host.lanlan_name)


def _page(host, day=14, branch="default", nonce="f" * 32):
    sid = f"icebreaker-yui15-{day}-{branch}-{nonce}"
    return {**_payload(host, day, branch), "session_id": sid}


async def _start(host, day=14, branch="default"):
    if day == 15:
        await _pending(branch.lower())
    else:
        await _complete(host, day, branch)
    data = _page(host, day, branch)
    started = await api.icebreaker_route_start(_request(data))
    assert started["ok"] and started["state"]["session_id"] == data["session_id"]
    assert "_tutorial_owner" not in started["state"]
    assert 0 < started["remaining_ms"] <= 300_000
    return data


@pytest.mark.parametrize("switched", [False, True])
@pytest.mark.parametrize("during_load", [False, True])
async def test_episode_step_waits_for_an_in_progress_character_read(host, monkeypatch, switched, during_load):
    from main_routers.characters_router import crud

    data = await _start(host)
    started, resume = asyncio.Event(), asyncio.Event()
    if during_load:
        async def load(fn, *args):
            started.set()
            await resume.wait()
            return fn(*args)

        monkeypatch.setattr(asyncio, "to_thread", load)
        pending = asyncio.create_task(_step(data, "A"))
        await asyncio.wait_for(started.wait(), timeout=2)
    async with crud.character_config_mutation_lock:
        if not during_load:
            pending = asyncio.create_task(_step(data, "A"))
        resume.set()
        await asyncio.sleep(0)
        was_waiting = not pending.done()
        if switched:
            crud.ensure_current_catgirl_switch_revision("another")
            crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    result = await asyncio.wait_for(pending, timeout=2)
    assert was_waiting
    if switched:
        assert result["reason"] == "stale_ticket"
    else:
        assert result["ok"] and result["path"] == "A"


@pytest.mark.parametrize("operation", ["start", "interpret", "recognizing", "speak", "end"])
@pytest.mark.parametrize("switched", [False, True])
async def test_episode_requests_wait_for_character_read_and_recheck_owner(host, monkeypatch, operation, switched):
    from main_routers.characters_router import crud

    if operation == "start":
        await _complete(host, 14, "default")
        data = _page(host)
    else:
        data = await _start(host)
    ticket = host._tutorial_theater
    started, resume = asyncio.Event(), asyncio.Event()
    if operation == "start":
        call = api.icebreaker_route_start(_request(data))
    elif operation == "speak":
        host.tts_thread = _FakeAliveThread()
        host.tts_ready = True
        host.send_user_activity = AsyncMock()
        call = api.icebreaker_speak(_speech(data))
    elif operation == "end":
        call = _end(data)
    else:
        llm = _FakeLlm('{"action":"release","reply":"好呀。"}')

        async def recognize(messages):
            started.set()
            await resume.wait()
            return await _FakeLlm.ainvoke(llm, messages)

        llm.ainvoke = recognize
        monkeypatch.setattr(api, "get_config_manager", _FakeConfigManager)
        monkeypatch.setattr(api, "create_chat_llm_async", AsyncMock(return_value=llm))
        call = api.icebreaker_free_text_interpret(_free(data))

    if operation == "recognizing":
        pending = asyncio.create_task(call)
        await asyncio.wait_for(started.wait(), 2)
    async with crud.character_config_mutation_lock:
        if operation != "recognizing":
            pending = asyncio.create_task(call)
        resume.set()
        await asyncio.sleep(0)
        if switched:
            crud.ensure_current_catgirl_switch_revision("another")
            crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    result = await asyncio.wait_for(pending, 2)
    if operation == "start":
        assert result["ok"] is not switched
        assert (ticket.route is None) is switched
    elif operation == "end":
        assert ticket.route is None
        assert host._tutorial_theater is (None if switched else ticket)
    elif switched:
        assert result["reason"] == "session_id_mismatch" and not result["ok"]
    elif operation == "speak":
        assert result["ok"] and result["audio_queued"]
    else:
        assert result["ok"] and result["reply"] == "好呀。"


async def test_route_start_reports_only_the_time_left_on_the_confirmed_scene(host):
    await _complete(host, 14, "default")
    ticket = host._tutorial_theater
    ticket.deadline -= 90
    deadline = ticket.deadline
    started = await api.icebreaker_route_start(_request(_page(host)))
    assert started["ok"]
    assert 0 < started["remaining_ms"] <= 210_000
    assert ticket.deadline == deadline


async def _step(data, path):
    return await api.tutorial_chat_step(_request({**data, "path": path}))


async def _end(data, reason="icebreaker_handoff"):
    result = await api.icebreaker_route_end(_request({**data, "reason": reason}))
    assert result["ok"] and not result["state"]["icebreaker_active"]


def _pack(base, day):
    return json.loads((base / f"{day:02}.json").read_text(encoding="utf-8"))


@pytest.mark.parametrize("day", range(1, 16))
async def test_confirmed_day_routes_only_the_last_published_exchange_into_one_turn(host, day):
    nodes = _pack(tutorial_chat._EPISODES, day)["zh-CN"]
    opening = _pack(tutorial_chat._AFTER, day)["zh-CN"]
    for branch in _BRANCHES.get(day, ("default",)):
        data = await _start(host, day, branch)
        deadline = host._tutorial_theater.deadline
        script = nodes[branch]
        for path in ("B", "BA", "BAB"):
            result = await _step(data, path)
            assert result == {"ok": True, "lanlan_name": host.lanlan_name, "character_uid": data["character_uid"],
                              "path": path}
            assert host._tutorial_theater.deadline == deadline
        await _end(data)
        assert not (await api.icebreaker_route_start(_request(_page(host, day, branch, "2" * 32))))["ok"]
        cue = _take(host).request_ephemeral().content
        assert script["BA"]["replies"][1] in cue and script["BAB"]["line"] in cue
        assert script["BA"]["line"] not in cue and script["BA"]["replies"][0] not in cue
        if day == 15:
            assert "这句出自剧本" in cue and ("猫耳朵" if branch == "A" else "打雷") in cue
        else:
            row = opening if branch == "default" else opening[branch]
            assert row["context"] in cue
            if branch != "other":
                assert row["line"] in cue
        assert _take(host) is None
        assert not (await api.icebreaker_route_start(_request(data)))["ok"]


def test_packaged_script_edges_and_their_choices_are_resolved_in_each_shipped_locale():
    for day in range(1, 16):
        nodes = _pack(tutorial_chat._EPISODES, day)
        opening = _pack(tutorial_chat._AFTER, day)
        assert set(nodes) == set(opening) == {"zh-CN", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
        for branch in _BRANCHES.get(day, ("default",)):
            for path in ("A", "B", "AA", "AB", "BA", "BB", "AAA", "AAB", "ABA", "ABB", "BAA", "BAB", "BBA", "BBB"):
                exchanges = tutorial_chat.load_exchange(day, branch, path)
                for language, scripts in nodes.items():
                    script = scripts[branch]
                    root = opening[language] if branch == "default" else opening[language][branch]
                    source = script[path[:-1]] if len(path) > 1 else root
                    text = exchanges["zh" if language == "zh-CN" else language]
                    assert source["replies"]["AB".index(path[-1])] in text and script[path]["line"] in text


@pytest.mark.parametrize("bad", [
    {"day": True}, {"day": "14"}, {"day": 7}, {"branch": "A"}, {"character_uid": "other"},
    {"tid": "other"}, {"pid": "other"}, {"session_id": "icebreaker-yui15-14-default-A"},
    {"session_id": "icebreaker-yui15-014-default-" + "f" * 32}, {"session_id": "wrong-format"},
    {"session_id": "icebreaker-yui15-14-default-" + "A" * 32},
])
async def test_only_matching_confirmed_page_can_start_once(host, bad):
    data = _page(host)
    assert not (await api.icebreaker_route_start(_request(data)))["ok"]
    ticket = await _reserve(host)
    assert not (await api.icebreaker_route_start(_request(data)))["ok"]
    assert (await api.tutorial_chat_finish(_request(ticket)))["ok"]
    for wrong in ({**data, **bad}, _page(host, 7, "declined"), _page(host, 15, "B")):
        assert not (await api.icebreaker_route_start(_request(wrong)))["ok"]
    assert (await api.icebreaker_route_start(_request(data, origin=None))).status_code == 403
    assert (await api.icebreaker_route_start(_request(data)))["ok"]
    for sid in (data["session_id"], "icebreaker-old", _page(host, nonce="3" * 32)["session_id"]):
        assert not (await api.icebreaker_route_start(_request({**data, "session_id": sid})))["ok"]
    for invalid in ({"pid": "other"}, {"session_id": ""}, {"character_uid": "other"}):
        assert not (await api.icebreaker_route_end(_request({**data, **invalid})))["ok"]
    await _end(data)


async def test_old_route_cannot_be_replaced_and_a_closed_ticket_cannot_be_restarted(host):
    data = _page(host)
    await _complete(host)
    activate_icebreaker_route(host.lanlan_name, "icebreaker-day1-candy-active")
    assert not (await api.icebreaker_route_start(_request(data)))["ok"]
    assert _get_active_icebreaker_route_state(host.lanlan_name)["session_id"] == "icebreaker-day1-candy-active"
    finalize_icebreaker_route(host.lanlan_name)
    assert (await api.icebreaker_route_start(_request(data)))["ok"]
    await _end(data, "dismiss")
    assert not (await api.icebreaker_route_start(_request(data)))["ok"]


async def test_step_rejects_injected_text_skipped_replayed_and_cross_window_branches(host):
    data = await _start(host)
    for extra in ({"line": "text"}, {"context": "text"}, {"pid": "other"}, {"branch": "B"}, {"day": 15},
                  {"session_id": ""}, {"character_uid": "other"}):
        assert not (await _step({**data, **extra}, "A"))["ok"]
    for path in ("", "a", "A ", "BA", "ABA", "AAAA", None, [], True):
        assert not (await _step(data, path))["ok"]
    assert (await _step(data, "A"))["ok"]
    for path in ("A", "B", "BA", "BB", "AAA"):
        assert not (await _step(data, path))["ok"]
    await _end(data)
    assert not (await _step(data, "AA"))["ok"]
    assert _pack(tutorial_chat._AFTER, 14)["zh-CN"]["replies"][0] in _take(host).request_ephemeral().content


async def test_new_route_cannot_write_to_context_or_choices_even_without_session_id(host):
    data = await _start(host)
    host.append_context = AsyncMock()
    for sid in ("", data["session_id"], "another"):
        payload = {**data, "session_id": sid, "role": "user", "text": "private", "node_id": "root", "choice": "A"}
        for endpoint in (api.icebreaker_context, api.icebreaker_choice):
            assert not (await endpoint(_request(payload)))["ok"]
    host.append_context.assert_not_called()


@pytest.mark.parametrize("reset", ["turn", "replacement", "socket", "expiry", "cancel"])
async def test_obsolete_owners_can_release_but_never_continue_or_revive_their_scene(host, reset):
    data = await _start(host)
    if reset == "turn":
        host._user_turn_serial += 1
    if reset == "replacement":
        host.session = type(host.session).__new__(type(host.session))
    if reset == "socket":
        host.websocket = None
    if reset == "expiry":
        host._tutorial_theater.deadline = 0
    if reset == "cancel":
        cancel = {**_payload(host), "ticket": host._tutorial_theater.token, "completed": False}
        assert (await api.tutorial_chat_finish(_request(cancel)))["status"] == "cancelled"
    assert not (await _step(data, "B"))["ok"]
    await _end(data)
    assert not _get_active_icebreaker_route_state(host.lanlan_name)
    assert _take(host) is None


async def test_broken_followup_keeps_last_confirmed_exchange(host, monkeypatch, tmp_path):
    data = await _start(host)
    assert (await _step(data, "A"))["ok"]
    original = host._tutorial_theater.exchange
    nodes = _pack(tutorial_chat._EPISODES, 14)
    nodes["zh-CN"]["default"]["AB"]["line"] = "x" * 129
    (tmp_path / "14.json").write_text(json.dumps(nodes, ensure_ascii=False), encoding="utf-8")
    monkeypatch.setattr(tutorial_chat, "_EPISODES", tmp_path)
    assert (await _step(data, "AB"))["reason"] == "scene_unavailable"
    assert host._tutorial_theater.path == "A" and host._tutorial_theater.exchange is original
    await _end(data)
    assert original["zh"] in _take(host).request_ephemeral().content


async def test_step_cannot_reinstall_a_retired_scene_after_file_io(host, monkeypatch):
    data = await _start(host)
    started, release = asyncio.Event(), asyncio.Event()
    thread = asyncio.to_thread

    async def pause(fn, *args):
        started.set()
        await release.wait()
        return await thread(fn, *args)

    monkeypatch.setattr(asyncio, "to_thread", pause)
    delayed = asyncio.create_task(_step(data, "A"))
    await asyncio.wait_for(started.wait(), 2)
    await _end(data)
    release.set()
    assert not (await delayed)["ok"]
    assert host._tutorial_theater.exchange is None


def _free(data):
    return _request({
        **data, "path": "root", "node_id": "root", "assistant_line": "你听见了吗？", "user_text": "我换个话题",
        "options": [{"choice": "A", "label": "木门"}, {"choice": "B", "label": "窗户"}],
    })


@pytest.mark.parametrize("retire", ["end", "advance", "replace", "sid", "current"])
async def test_free_text_waits_for_the_exact_owner_and_exchange(host, monkeypatch, retire):
    data = await _start(host)
    llm = _FakeLlm('{"action":"release","reply":"好呀。"}')
    started, release = asyncio.Event(), asyncio.Event()

    async def recognize(messages):
        started.set()
        await release.wait()
        return await _FakeLlm.ainvoke(llm, messages)

    llm.ainvoke = recognize
    monkeypatch.setattr(api, "get_config_manager", _FakeConfigManager)
    monkeypatch.setattr(api, "create_chat_llm_async", AsyncMock(return_value=llm))
    pending = asyncio.create_task(api.icebreaker_free_text_interpret(_free(data)))
    await asyncio.wait_for(started.wait(), 2)
    if retire == "end":
        await _end(data)
    elif retire == "advance":
        assert (await _step(data, "A"))["ok"]
    elif retire == "replace":
        activate_icebreaker_route(host.lanlan_name, data["session_id"])
    elif retire == "sid":
        _get_active_icebreaker_route_state(host.lanlan_name)["session_id"] = "other"
    release.set()
    result = await pending
    assert llm.closed and llm.invocations == 1
    if retire == "current":
        assert result["ok"] and result["reply"] == "好呀。"
    else:
        assert not result["ok"] and "reply" not in result


@pytest.mark.parametrize(("day", "branch"), [
    (day, branch) for day in range(1, 16) for branch in _BRANCHES.get(day, ("default",))
])
async def test_interpreter_and_next_ordinary_turn_share_only_the_confirmed_episode(host, monkeypatch, day, branch):
    # Use the real prompt builder and the real route. Only the recognition
    # model is replaced. A question must not consume the ordinary turn.
    opening = _pack(tutorial_chat._AFTER, day)
    scripts = _pack(tutorial_chat._EPISODES, day)
    config = api.get_config_manager()
    config.aget_model_api_config = _FakeConfigManager().aget_model_api_config
    build = Mock(wraps=api.build_icebreaker_free_text_prompts)
    monkeypatch.setattr(api, "build_icebreaker_free_text_prompts", build)
    for language, variants in scripts.items():
        root = opening[language] if branch == "default" else opening[language][branch]
        nodes = variants[branch]
        host.user_language, host._user_language_explicit = language, True
        for path in ("root", "AB"):
            data = await _start(host, day, branch)
            if path != "root":
                for step in ("A", "AB"):
                    assert (await _step(data, step))["ok"]
            ticket = host._tutorial_theater
            before = ticket.deadline, ticket.choice, ticket.path, ticket.accepted_at
            row = root if path == "root" else nodes[path]
            question = "你说的那句是什么？" if day == 15 else "刚刚发生了什么？"
            text = row.get("line", "")
            request = _request({
                **data, "node_id": path, "path": path, "assistant_line": text,
                "i18n_language": language, "user_text": question,
                "options": [{"choice": key, "label": label} for key, label in zip("AB", row["replies"])],
                "episode": {"zh": "untrusted_scene", "en": "untrusted_scene"},
            })
            llm = _FakeLlm('{"action":"release","reply":"好呀。"}')
            monkeypatch.setattr(api, "create_chat_llm_async", AsyncMock(return_value=llm))
            response = await api.icebreaker_free_text_interpret(request)
            assert response["ok"] and llm.invocations == 1 and llm.closed
            assert before == (ticket.deadline, ticket.choice, ticket.path, ticket.accepted_at)
            assert "episode" not in build.call_args.args[0]
            references = build.call_args.kwargs["episode"]
            assert set(references) == {"zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt"}
            prompt = "\n".join(message.content for message in llm.messages)
            assert "untrusted_scene" not in prompt and prompt.count(question) == 1
            assert "======以上为" in prompt
            if text:
                assert prompt.count(text) == 1
            if path == "AB":
                assert nodes["A"]["replies"][1] in prompt
                assert nodes["A"]["line"] not in prompt
            if day == 15 and language == "zh-CN":
                assert "教程小剧场" in prompt and "车站躲雨" in prompt
                assert prompt.count("其实……我就是想跟你再待一会儿。") == 1
                assert prompt.count("刚才那句，是剧本里的。") == 1
                assert "这句出自剧本" in prompt and "演出已结束" in prompt
                assert ("猫耳朵" if branch == "A" else "打雷") in prompt
            elif day != 15:
                assert root["context"] in prompt
            await _end(data, "icebreaker_free_text_release")
            cue = _take(host).request_ephemeral().content
            assert cue == references["zh" if language == "zh-CN" else language]
            assert prompt.count(cue) == 1 and question not in cue
            assert _take(host) is None and llm.invocations == 1


async def test_legacy_interpreter_does_not_receive_an_episode_keyword_or_client_recap(host, monkeypatch):
    data = {"lanlan_name": host.lanlan_name, "day": "4", "session_id": "icebreaker-day4-classic",
            "episode": {"zh": "not-a-server-scene"}}
    activate_icebreaker_route(host.lanlan_name, data["session_id"])
    llm = _FakeLlm('{"action":"release","reply":"好呀。"}')
    build = Mock(wraps=api.build_icebreaker_free_text_prompts)
    monkeypatch.setattr(api, "get_config_manager", _FakeConfigManager)
    monkeypatch.setattr(api, "create_chat_llm_async", AsyncMock(return_value=llm))
    monkeypatch.setattr(api, "build_icebreaker_free_text_prompts", build)
    assert (await api.icebreaker_free_text_interpret(_free(data)))["ok"]
    assert "episode" not in build.call_args.kwargs and "episode" not in build.call_args.args[0]
    assert all("not-a-server-scene" not in message.content for message in llm.messages)


def _speech(data, path="root"):
    return _request({
        **data, "line": "纸背面好像有谁在敲门。", "path": path, "interrupt_audio": True,
        "request_id": "icebreaker-tts-1798400000000-abc123", "mirror_text": True,
        "event": {"kind": "icebreaker-line", "source": "new_user_icebreaker"},
    })


@pytest.mark.parametrize("action", [
    "close", "advance", "newer", "icebreaker_handoff", "icebreaker_free_text_release",
])
async def test_real_tts_queue_and_only_this_utterance_can_be_interrupted(host, action):
    data = await _start(host)
    host.tts_thread = _FakeAliveThread()
    host.tts_ready = True
    host.send_user_activity = AsyncMock()
    response = await api.icebreaker_speak(_speech(data))
    assert response["ok"] and response["audio_queued"] and not host.sent_responses
    assert host.send_user_activity.await_args.kwargs["icebreaker_request_id"] == "icebreaker-tts-1798400000000-abc123"
    host.send_user_activity.reset_mock()
    if action == "advance":
        assert (await _step(data, "A"))["ok"]
        assert not (await api.icebreaker_speak(_speech(data)))["ok"]
    else:
        if action == "newer":
            host.current_speech_id = "ordinary-turn"
        await _end(data, action)
    if action in ("advance", "close"):
        host.send_user_activity.assert_awaited_once_with(response["speech_id"])
    else:
        host.send_user_activity.assert_not_called()


async def test_timer_releases_exactly_the_live_route_and_its_audio(host, monkeypatch):
    monkeypatch.setattr(tutorial_theater, "_CHAT_SECONDS", 0.1)
    data = await _start(host)
    host._fire_task = asyncio.create_task
    host.interrupt_mirror_speech = AsyncMock()
    host._tutorial_theater.speech_id = host.current_speech_id
    await asyncio.sleep(0.15)
    assert host._tutorial_theater is None
    assert _get_active_icebreaker_route_state(host.lanlan_name) is None
    assert not (await _step(data, "A"))["ok"]
    host.interrupt_mirror_speech.assert_awaited_once()


@pytest.mark.parametrize("switched", [False, True])
async def test_config_read_during_voice_preparation_rechecks_the_original_action(host, switched):
    from main_routers.characters_router import crud

    data = await _start(host)
    ready, release = asyncio.Event(), asyncio.Event()

    async def prepare():
        ready.set()
        await release.wait()

    host.send_user_activity = AsyncMock()
    host.tts_thread = _FakeAliveThread()
    host.tts_ready = True
    host.ensure_tts_pipeline_alive = prepare
    host._enqueue_tts_text_chunk = Mock()
    speaking = asyncio.create_task(api.icebreaker_speak(_speech(data)))
    await asyncio.wait_for(ready.wait(), 2)
    async with crud.character_config_mutation_lock:
        release.set()
        await asyncio.sleep(0)
        if switched:
            crud.ensure_current_catgirl_switch_revision("another")
            crud.ensure_current_catgirl_switch_revision(host.lanlan_name)
    result = await asyncio.wait_for(speaking, 2)
    if switched:
        assert not result["ok"] and not result["audio_sent"]
        host._enqueue_tts_text_chunk.assert_not_called()
    else:
        assert result["ok"] and result["audio_queued"]
        host._enqueue_tts_text_chunk.assert_called_once()


@pytest.mark.parametrize("replacement", ["close", "new_message"])
async def test_preparing_a_voice_line_must_yield_to_the_next_action(host, replacement):
    data = await _start(host)
    started, release = asyncio.Event(), asyncio.Event()

    async def prepare():
        started.set()
        await release.wait()

    host.send_user_activity = AsyncMock()
    host.tts_thread = _FakeAliveThread()
    host.tts_ready = True
    host.ensure_tts_pipeline_alive = prepare
    host._enqueue_tts_text_chunk = Mock()
    speaking = asyncio.create_task(api.icebreaker_speak(_speech(data)))
    await asyncio.wait_for(started.wait(), 2)
    if replacement == "close":
        await _end(data, "dismiss")
    else:
        assert (await _step(data, "A"))["ok"]
    release.set()
    result = await speaking
    assert not result["ok"] and not result["audio_sent"]
    host._enqueue_tts_text_chunk.assert_not_called()


@pytest.mark.parametrize("provider", ["openai", "gemini"])
async def test_one_view_of_the_last_exchange_only_with_no_provider_memory(host, provider):
    client = host.session = _client(provider)
    client.script = [_text_step(provider, "好呀"), _text_step(provider, "嗯")]
    data = await _start(host)
    for path in ("A", "AB", "ABA"):
        assert (await _step(data, path))["ok"]
    await _end(data)
    assert not client.requests
    await client.stream_text("聊点别的吧", turn_context=_take(host))
    await client.stream_text("午饭呢")
    assert len(client.requests) == 2
    first, second = ["".join(t for _, t, _ in _view(req, provider)) for req in client.requests]
    assert first.count("聊点别的吧") == 1 and "换话题" in first
    script = _pack(tutorial_chat._EPISODES, 14)["zh-CN"]["default"]
    for item in (script["AB"]["replies"][0], script["ABA"]["line"]):
        assert item in first and item not in second and item not in _saved(client)


_GATEWAY_SETTINGS = ("NEKO_BEHIND_PROXY", "NEKO_TRUSTED_ORIGINS", "NEKO_INSTANCE_PUBLIC_ORIGIN")


@pytest.mark.parametrize("setting", _GATEWAY_SETTINGS)
@pytest.mark.parametrize("day,branch,scene", [(14, "default", "tutorial-chat"), (15, "A", "tutorial-theater")])
async def test_tutorial_handoff_behind_https_gateway(host, monkeypatch, setting, day, branch, scene):
    origin = "https://neko.example.com"
    for key in _GATEWAY_SETTINGS:
        monkeypatch.delenv(key, raising=False)
    app = FastAPI()
    app.include_router(api.router)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 52216))
    headers = {"origin": origin, "x-csrf-token": AUTOSTART_CSRF_TOKEN, "sec-fetch-site": "same-origin"}
    base = "http://neko.example.com/api/icebreaker/"
    async with httpx.AsyncClient(transport=transport, base_url=base, headers=headers) as browser:
        data = dict(_PAGE) if day == 15 else _payload(host, day, branch)
        denied = (await browser.post(scene + "/begin", json=data)).json()
        assert not denied["ok"] and denied["reason"] == "csrf_validation_failed"
        monkeypatch.setenv(setting, "1" if setting == "NEKO_BEHIND_PROXY" else origin)
        started = (await browser.post(scene + "/begin", json=data)).json()
        assert started["ok"], started
        finish = {**data, "character_uid": started["character_uid"], "ticket": started["ticket"], "completed": True}
        if day == 15:
            finish["choice"] = branch.lower()
        assert (await browser.post(scene + "/finish", json=finish)).json()["status"] == "pending"
        page = _page(host, day, branch)
        assert (await browser.post("route/start", json=page)).json()["ok"]
        assert (await browser.post("route/end", json=page)).json()["ok"]


async def test_real_routes_from_theater_confirmation_to_ordinary_chat(host):
    app = FastAPI()
    app.include_router(api.router)
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 52216))
    headers = {"origin": _URL, "x-csrf-token": AUTOSTART_CSRF_TOKEN, "sec-fetch-site": "same-origin"}
    async with httpx.AsyncClient(transport=transport, base_url=_URL, headers=headers) as browser:
        base = "/api/icebreaker/"
        page = _page(host, 15, "B")
        await _pending("b")
        assert (await browser.post(base + "route/start", json=page)).json()["ok"]
        step = await browser.post(base + "tutorial-chat/step", json={**page, "path": "A"})
        assert step.json()["path"] == "A"
        assert (await browser.post(base + "route/end", json=page)).json()["ok"]
    cue = _take(host).request_ephemeral().content
    assert "打雷" in cue and "剧本" in cue and "在你身边" in cue
