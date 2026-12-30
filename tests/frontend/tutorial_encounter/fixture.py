"""Synthetic role + app ASGI routes + real offline turn construction, no outside services.

Run with the encounter project as cwd. The browser driver supplies only QA frames.
Stdout records beginning with BRIDGE: are the JSONL control channel.
"""
import asyncio
import json
import os
from pathlib import Path
import secrets
import sys
import tempfile
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from uuid import uuid4

sys.stdin.reconfigure(encoding="utf-8")
sys.stdout.reconfigure(encoding="utf-8", line_buffering=True)
sys.stderr.reconfigure(encoding="utf-8")
ROOT = Path(__file__).resolve().parents[3]
sys.path.insert(0, str(ROOT))
assert (ROOT / "main_logic/tutorial_theater.py").is_file()
# Set this before importing any app modules, including tests.process_isolation.
tempfile.tempdir = os.environ["QA_SANDBOX"]
assert Path(tempfile.tempdir).is_dir()
os.environ.pop("NEKO_STORAGE_SELECTED_ROOT", None)
os.environ.pop("NEKO_TEST_REAL_DATA_ROOT", None)

from tests.process_isolation import isolate_test_process

isolate_test_process()

import httpx2 as httpx
from fastapi import FastAPI
from starlette.websockets import WebSocketState
from main_logic import core, turn_context
from main_logic.omni_offline_client import _genai_support
from main_routers import icebreaker_router as api, terminal_control
from main_routers.characters_router import crud
from main_routers.system_router import _shared
from main_routers.websocket_router import _stamp_user_input_ingress
from tests.unit.test_core_game_route_memory_contract import _make_callback_media_manager
from tests.unit.test_turn_context_request_view import _client, _saved, _text_step, _view
from utils.config_manager.reserved_schema import assign_new_character_uid
from utils.llm_client import SystemMessage
from utils.token_tracker import TokenTracker

NAME = "小满"
PID, TID = "page-qa", "terminal-qa"
ORIGIN = os.environ["QA_ORIGIN"].rstrip("/")
PROVIDER = os.getenv("QA_PROVIDER", "openai")
assert PROVIDER in {"openai", "gemini"}
WORDS = ("我喜欢雨停后的空气。", "晚饭做什么好呢")
ROLE = "你叫小满。"
_shared.AUTOSTART_CSRF_TOKEN = secrets.token_urlsafe(24)


def emit(i, data):
    print("BRIDGE:" + json.dumps({"id": i, "data": data}, ensure_ascii=False), flush=True)


def set_up():
    app = FastAPI()
    app.include_router(api.router)
    TokenTracker.get_instance = staticmethod(lambda: None)
    core.aload_global_conversation_settings = AsyncMock(return_value={})
    core.dispatch_text_user_message = lambda _name, _text: None
    turn_context._post_json = AsyncMock(return_value=None)
    _genai_support._GENAI_AVAILABLE = True
    client = _client(PROVIDER)
    if PROVIDER == "gemini":
        models = client._genai_client.aio.models
        models.generate_content_stream = AsyncMock(wraps=models.generate_content_stream)
    client.lanlan_name = NAME
    client._conversation_history = [SystemMessage(content=ROLE)]
    client.script = [_text_step(PROVIDER, "听到啦。"), _text_step(PROVIDER, "试试蛋炒饭？")]
    host = _make_callback_media_manager(client)
    host._init_session_lifecycle_state()
    host._activity_tracker.on_ai_message = Mock()
    host.lanlan_name = NAME
    host.character_basic_config = {NAME: {}}
    uid = host._window_initial_uid = assign_new_character_uid(host.character_basic_config[NAME])
    host.websocket = SimpleNamespace(
        client_state=WebSocketState.CONNECTED, query_params={"tid": TID, "pid": PID},
        send_json=AsyncMock(), send_text=AsyncMock(),
    )
    host.input_mode = "text"
    host.session_start_time = None
    host.memory_server_port = 1
    host._focus_inline_decision = AsyncMock(return_value=False)
    holder = terminal_control.Terminal(NAME, host.websocket, uuid4(), TID, PID, "controller", 1)
    terminal_control._rosters[NAME] = SimpleNamespace(manager=lambda: host, holder=holder, approved=False)
    api.get_session_manager = lambda: {NAME: host}
    config = SimpleNamespace(aload_characters=AsyncMock(return_value={"当前猫娘": NAME}))
    api.get_config_manager = lambda: config
    crud._catgirl_switch_revision = 1
    crud._catgirl_switch_revision_target = NAME
    api._cache_icebreaker_context_memory = AsyncMock()
    api.record_tutorial_choice = Mock()
    ready = {"lanlan_name": NAME, "character_uid": uid, "tid": TID, "pid": PID,
             "csrf": _shared.AUTOSTART_CSRF_TOKEN, "origin": ORIGIN, "provider": PROVIDER}
    return app, host, client, ready


def snapshot(host, client, choice, words):
    requests = [[text for _, text, _ in _view(req, PROVIDER)] for req in client.requests]
    history = json.loads(_saved(client))
    if PROVIDER == "gemini":
        submitted = client._genai_client.aio.models.generate_content_stream.await_args_list
        systems = [call.kwargs["config"].system_instruction for call in submitted]
    else:
        systems = [req[0] for req in requests]
    assert systems == [ROLE] * len(requests), "provider lost or replaced custom system identity"
    assert len(requests) == len(words), "model request count differs from explicit sends"
    assert ROLE in history and "教程小剧场" not in "".join(history), "tutorial leaked into history"
    assert "教程小剧场" not in str(host.sync_message_queue.messages), "tutorial leaked into queue"
    assert "悠怡" not in str(history) and "YUI" not in str(history), "actor identity leaked into role"
    api._cache_icebreaker_context_memory.assert_not_awaited()
    api.record_tutorial_choice.assert_not_called()
    if requests:
        assert choice in ("a", "b") and words[0] in requests[0]
        cue = requests[0][requests[0].index(words[0])+1]
        assert all(x in cue for x in ("教程小剧场", "林悠怡", "车站", "学雨声", "再待一会儿",
                                      "刚才那句，是剧本里的。", "演出已结束"))
        assert cue.count("「") == cue.count("」") == 2
        assert "刚才那句" not in "".join(history) and "刚才那句" not in str(host.sync_message_queue.messages)
        assert ("耳朵却露了馅" if choice == "a" else "她吓了一跳，随后笑了") in cue
        assert ("猫耳朵" in cue) == (choice == "a")
        assert ("打雷" in cue) == (choice == "b")
        assert "月台尽头" not in cue
    if len(requests) >= 2:
        assert words[1] in requests[1]
        assert all(marker not in "".join(requests[1]) for marker in ("教程小剧场", "再待一会儿", "刚才那句"))
    return {"requests": requests, "history": history, "calls": len(requests),
            "provider": PROVIDER, "choice": choice, "lanlan_name": NAME, "systems": systems,
            "memory_writes": 0, "tutorial_progress_writes": 0}


async def run():
    app, host, client, ready = set_up()
    transport = httpx.ASGITransport(app=app, client=("127.0.0.1", 52216))
    choice = None
    words = []
    async with httpx.AsyncClient(transport=transport, base_url=ORIGIN) as browser:
        emit("ready", ready)
        while line := await asyncio.to_thread(sys.stdin.readline):
            cmd = json.loads(line)
            i, action, data = cmd["id"], cmd["action"], cmd.get("data") or {}
            try:
                if action in ("begin", "finish"):
                    allowed = {"content-type", "origin", "x-csrf-token", "sec-fetch-site"}
                    headers = {k.lower(): v for k,v in cmd["headers"].items() if k.lower() in allowed}
                    response = await browser.post("/api/icebreaker/tutorial-theater/" + action,
                                                  headers=headers, json=data)
                    result = response.json()
                    if action == "finish" and result.get("ok"):
                        choice = data["choice"]
                    snapshot(host, client, choice, words)
                elif action in {"inspect", "text", "done"}:
                    if action == "text":
                        assert choice and data["input_type"] == "text"
                        assert len(words) < 2 and data["data"] == WORDS[len(words)], "expected synthetic text only"
                        assert data["source"] == "react-chat-window"
                        words.append(data["data"])
                        await host._process_stream_data_internal(_stamp_user_input_ingress(data))
                    result = snapshot(host, client, choice, words)
                else:
                    raise ValueError("Unexpected command")
                emit(i, result)
                if action == "done":
                    break
            except Exception as exc:
                import traceback
                traceback.print_exc()
                emit(i, {"ok": False, "error": str(exc) or type(exc).__name__})


if __name__ == "__main__":
    asyncio.run(run())
