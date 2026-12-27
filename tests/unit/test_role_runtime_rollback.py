"""Exercise legacy -> opt-in -> legacy against one synthetic character on disk."""

import asyncio
import json
import sqlite3
from contextlib import AsyncExitStack, closing, suppress
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from tests.unit.test_character_persona_router import _make_config_manager
from tests.unit.test_sync_connector_memory_lane import (
    _REPLY_STAMP,
    _flush_memory,
    _memory_routes,
    _turn,
)

pytestmark = [pytest.mark.asyncio, pytest.mark.integration_serial]


@pytest.fixture(scope="session", autouse=True)
def mock_memory_server():
    """The existing in-process memory routes do not need a listening server."""
    yield


def _originals(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        return db.execute(
            "SELECT id, session_id, CAST(message AS BLOB), timestamp "
            "FROM time_indexed_original ORDER BY id"
        ).fetchall()


async def _append_turn(sandbox, monkeypatch, config, role, previous_content, question, answer):
    from app.memory_server import runtime
    from main_logic import cross_server
    from memory import recent, timeindex

    original_stores = {
        name: getattr(runtime, name)
        for name in ("_config_manager", "recent_history_manager", "time_manager")
    }
    # Retain the main chat connector, ASGI app and ordinary cache route.
    # Replace the lane fixture's disposable histories with real, reopened stores.
    async with AsyncExitStack() as stack:
        routes = stack.enter_context(monkeypatch.context())
        await stack.enter_async_context(_memory_routes(sandbox, routes))
        # Restore the route's temporary stores before the route restores the originals.
        local = stack.enter_context(monkeypatch.context())
        local.setattr(recent, "get_config_manager", lambda: config)
        local.setattr(timeindex, "get_config_manager", lambda: config)
        local.setattr(runtime, "_config_manager", config)
        history = recent.CompressedRecentHistoryManager()
        index = timeindex.TimeIndexedMemory(history)
        stack.callback(index.dispose_engine, role)
        local.setattr(runtime, "recent_history_manager", history)
        local.setattr(runtime, "time_manager", index)
        local.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
        saved = await history.aget_recent_history(role)
        assert [item.content for item in saved] == previous_content
        queue = asyncio.Queue()
        task = asyncio.create_task(
            cross_server.run_sync_connector(queue, role, config={"bullet": False})
        )
        try:
            for event in _turn(question, answer):
                queue.put_nowait(event)
            assert await _flush_memory(queue)
        finally:
            task.cancel()
            with suppress(asyncio.CancelledError):
                await task
    assert not [name for name, original in original_stores.items() if getattr(runtime, name) is not original]


@pytest.mark.parametrize("activated", [None, "1"], ids=["default", "explicit"])
async def test_role_runtime_off_on_off_preserves_chat_and_prompt(tmp_path, monkeypatch, activated):
    from main_logic.role_runtime.runtime import close_all, get_runtime
    from services.chat_history.store import browse
    from utils.cloudsave_runtime import bootstrap_local_cloudsave_environment
    from utils.config_manager.reserved_schema import set_reserved

    prompt = "和我一起收集雨声。\n窗台上有一只青瓷杯。"
    config = _make_config_manager(tmp_path)
    assert config.config_dir.resolve().is_relative_to(tmp_path.resolve())
    assert config.memory_dir.resolve().is_relative_to(tmp_path.resolve())
    bootstrap_local_cloudsave_environment(config)
    data = config.load_characters()
    role = data["当前猫娘"]
    set_reserved(data["猫娘"][role], "character_uid", "a" * 32)
    set_reserved(data["猫娘"][role], "system_prompt", prompt)
    config.save_characters(data)
    card = config.config_dir / "characters.json"
    original_card = card.read_bytes()
    archive = config.memory_dir / role / "time_indexed.db"
    turns = (
        ("0", "旧书签上写着雨停后去看蓝花楹。", "记住啦。"),
        (activated, "书架留一点位置给明天。", "给明天留了一个位置。"),
        ("0", "青瓷杯还在窗台上吗？", "还在呢。"),
    )
    sandbox = tmp_path / "lane"
    sandbox.mkdir()
    previous = []
    expected = []
    for flag, question, answer in turns:
        if flag is None:
            monkeypatch.delenv("NEKO_ROLE_RUNTIME", raising=False)
        else:
            monkeypatch.setenv("NEKO_ROLE_RUNTIME", flag)
        config = _make_config_manager(tmp_path)
        assert config.config_dir.resolve() == card.parent.resolve()
        assert config.memory_dir.resolve() == archive.parent.parent.resolve()
        _, _, _, characters, _, prompts, *_ = config.get_character_data()
        assert prompt in prompts[role]
        manager = SimpleNamespace(lanlan_name=role, character_basic_config=characters)
        owner = get_runtime(manager)
        assert (owner is not None) == (flag == activated)
        if owner is not None:
            branch = owner.kernel.fork(owner.root, "game", permissions=frozenset({"publish", "share"}))
            owner.kernel.publish(branch, {"round": 1})
            assert owner.kernel.read(owner.root, branch) == {"round": 1}

        try:
            if previous:
                assert _originals(archive) == previous
            previous_content = [json.loads(row[2])["data"]["content"] for row in previous]
            await _append_turn(sandbox, monkeypatch, config, role, previous_content, question, answer)
        finally:
            await close_all([manager])
        if owner is not None:
            assert not owner.kernel.list_sessions()
            assert owner.kernel.read(owner.root, branch) is None
        rows = _originals(archive)
        assert rows[:len(previous)] == previous
        assert len(rows) == len(previous) + 2
        assert rows[-2][1] and rows[-2][1] == rows[-1][1]
        assert rows[-2][1] not in {row[1] for row in previous}
        human, assistant = [json.loads(row[2]) for row in rows[-2:]]
        assert (human["type"], assistant["type"]) == ("human", "ai")
        assert human["data"]["content"] == [{"type": "text", "text": question}]
        assert _REPLY_STAMP.sub("", assistant["data"]["content"][0]["text"]) == answer
        previous = rows
        expected.extend([question, answer])
        page = browse(config.memory_dir, role, cursor=0, limit=10)
        assert [_REPLY_STAMP.sub("", entry["text"]) for entry in reversed(page["messages"])] == expected
        assert card.read_bytes() == original_card
