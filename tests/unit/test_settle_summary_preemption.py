# -*- coding: utf-8 -*-
"""Unified background-only settlement and non-blocking cold-start /new_dialog invariants.

Settlement endpoints (/settle, plus backward-compatible /process and /renew) always
persist messages and hand summary compression off to the background worker without
ever invoking the summary LLM synchronously or holding the settle lock across model
calls. Cold-start /new_dialog reads directly from disk without waiting on background
summaries and never calls /preempt_summary; hot-swap /new_dialog passes wait_summary=true.
"""
from __future__ import annotations

import asyncio
import json
from contextlib import AsyncExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock, patch

import httpx2 as httpx
import pytest

from memory.recent import CompressedRecentHistoryManager
from utils.llm_client import AIMessage, HumanMessage, SystemMessage, messages_from_dict, messages_to_dict


class _FakeConfig:
    def __init__(self, character_name: str, recent_path: str):
        self._character_name = character_name
        self._recent_path = recent_path

    async def aget_character_data(self):
        return (None, None, None, None, {}, None, None, None, {self._character_name: self._recent_path})


@pytest.fixture(autouse=True)
def _patch_cloudsave(monkeypatch):
    monkeypatch.setattr("memory.recent.assert_cloudsave_writable", lambda *a, **kw: None)


@pytest.fixture
def runtime(monkeypatch):
    from app.memory_server import runtime as memory_runtime

    monkeypatch.setattr(memory_runtime, "_settle_locks", {})
    return memory_runtime


class _HangingSummary:
    """compress_history stand-in that never finishes on its own."""

    def __init__(self) -> None:
        self.started = asyncio.Event()
        self.calls = 0
        self.cancelled = False

    async def __call__(self, *_args, **_kwargs):
        self.calls += 1
        self.started.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            self.cancelled = True
            raise


def _make_manager(tmp_path: Path, name: str = "Neko") -> CompressedRecentHistoryManager:
    recent_path = str(tmp_path / "recent.json")
    mgr = object.__new__(CompressedRecentHistoryManager)
    mgr._config_manager = _FakeConfig(name, recent_path)
    mgr.max_history_length = 4
    mgr.compress_threshold = 5
    mgr.log_file_path = {name: recent_path}
    mgr.name_mapping = {"human": "Master", "ai": name, "system": "SYSTEM_MESSAGE"}
    mgr.user_histories = {name: []}
    old = [HumanMessage(content=f"old user {i}") if i % 2 == 0 else AIMessage(content=f"old ai {i}")
           for i in range(5)]
    with open(recent_path, "w", encoding="utf-8") as f:
        json.dump(messages_to_dict(old), f, ensure_ascii=False)
    return mgr


def _read_recent(mgr: CompressedRecentHistoryManager, name: str = "Neko") -> list:
    with open(mgr.log_file_path[name], encoding="utf-8") as f:
        return messages_from_dict(json.load(f))


class _CompressDone:
    def __init__(self) -> None:
        self.calls: list[tuple] = []

    async def __call__(self, name, snapshot, ok, detailed, admission_generation=None):
        self.calls.append((name, len(snapshot), ok, detailed))


@pytest.mark.asyncio
@pytest.mark.parametrize("defer_summary", [False, True])
async def test_update_history_never_calls_compress_history_synchronously(tmp_path, defer_summary):
    mgr = _make_manager(tmp_path)
    summary = _HangingSummary()
    mgr.compress_history = summary
    done = _CompressDone()

    await asyncio.wait_for(mgr.update_history(
        [AIMessage(content="new ai")], "Neko", detailed=True,
        on_compress_done=done, defer_summary=defer_summary,
    ), 1)

    assert summary.calls == 0
    assert done.calls == [("Neko", 3, False, True)]
    # The new message was persisted before handing off compression.
    assert [m.content for m in _read_recent(mgr)][-1] == "new ai"
    assert len(_read_recent(mgr)) == 6


def _route_patches(memory_server, update_history):
    fake_config = MagicMock()
    fake_config.aload_characters = AsyncMock(return_value={"猫娘": {"测试角色": {}}})
    fake_recent = MagicMock()
    fake_recent.update_history = update_history
    fake_time = MagicMock()
    fake_time.astore_conversation = AsyncMock(return_value=True)
    fake_time.astore_conversation_strict = AsyncMock(return_value=None)
    return [
        patch.object(memory_server.runtime, "_config_manager", fake_config),
        patch.object(memory_server.runtime, "embedding_warmup_worker", None),
        patch.object(memory_server.runtime, "time_manager", fake_time),
        patch.object(memory_server.runtime, "recent_history_manager", fake_recent),
        patch.object(memory_server.post_turn, "_spawn_outbox_post_turn_signals", AsyncMock()),
        patch.object(memory_server.gates, "_aclear_review_clean", AsyncMock()),
        patch.object(memory_server.review, "maybe_spawn_review", AsyncMock()),
    ]


def _assert_indexed_once(time_manager, endpoint):
    if endpoint == "cache_conversation":
        time_manager.astore_conversation.assert_awaited_once()
        time_manager.astore_conversation_strict.assert_not_awaited()
    else:
        time_manager.astore_conversation_strict.assert_awaited_once()
        time_manager.astore_conversation.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint, request_detailed, expected_detailed, expected_status", [
    ("settle_conversation", None, True, "settled"),
    ("settle_conversation", True, True, "settled"),
    ("settle_conversation", False, False, "settled"),
    ("process_conversation", None, False, "processed"),
    ("process_conversation", True, True, "processed"),
    ("process_conversation_for_renew", None, True, "processed"),
    ("process_conversation_for_renew", False, False, "processed"),
])
async def test_unified_settlement_endpoints_defer_summary_under_settle_lock_and_notify_warmup(
    runtime, endpoint, request_detailed, expected_detailed, expected_status,
):
    from app import memory_server

    seen = []

    async def update_history(messages, character_name, *, detailed=False, defer_summary=False, on_compress_done=None, **_kwargs):
        seen.append((
            [m.content for m in messages],
            character_name,
            detailed,
            defer_summary,
            on_compress_done,
            runtime._get_settle_lock(character_name).locked(),
        ))

    index_locks = []

    async def strict_store(_uid, _messages, character_name):
        index_locks.append(runtime._get_settle_lock(character_name).locked())

    warmup = MagicMock()
    # Wire summary_in_background=False is accepted for compatibility, yet summary still defers.
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "hello"}]),
        detailed=request_detailed,
        summary_in_background=False,
    )
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, update_history):
            stack.enter_context(p)
        stack.enter_context(patch.object(runtime, "embedding_warmup_worker", warmup))
        runtime.time_manager.astore_conversation_strict.side_effect = strict_store
        reply = await getattr(memory_server, endpoint)(request, "测试角色")

    assert reply == {"status": expected_status}
    assert seen == [(["hello"], "测试角色", expected_detailed, True, memory_server.review._on_compress_done, True)]
    assert index_locks == [True]
    assert not runtime._get_settle_lock("测试角色").locked()
    warmup.notify_first_process.assert_called_once_with()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint, expected_status", [
    ("settle_conversation", "settled"),
    ("process_conversation", "processed"),
    ("process_conversation_for_renew", "processed"),
])
async def test_empty_settlement_does_not_write_empty_timeindex_row(runtime, endpoint, expected_status):
    from app import memory_server

    update_history = AsyncMock(return_value=None)
    request = memory_server.HistoryRequest(input_history=json.dumps([]))
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, update_history):
            stack.enter_context(p)
        reply = await getattr(memory_server, endpoint)(request, "测试角色")
        assert reply == {"status": expected_status}
        update_history.assert_awaited_once()
        assert update_history.await_args.args[0] == []
        runtime.time_manager.astore_conversation.assert_not_awaited()
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint, expected_status", [
    ("settle_conversation", "settled"),
    ("process_conversation", "processed"),
    ("process_conversation_for_renew", "processed"),
])
async def test_empty_settlement_with_language_spawns_outbox_signals_without_timeindex(
    runtime, endpoint, expected_status,
):
    from app import memory_server

    update_history = AsyncMock(return_value=None)
    request = memory_server.HistoryRequest(input_history=json.dumps([]), language="ja")
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, update_history):
            stack.enter_context(p)
        reply = await getattr(memory_server, endpoint)(request, "测试角色")
        assert reply == {"status": expected_status}
        update_history.assert_awaited_once()
        assert update_history.await_args.args[0] == []
        runtime.time_manager.astore_conversation.assert_not_awaited()
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        call = memory_server.post_turn._spawn_outbox_post_turn_signals.await_args
        assert call.args == ("测试角色", [])
        assert call.kwargs["language"] == "ja"
        assert call.kwargs["locale_admission_order"] is not None


@pytest.mark.asyncio
@pytest.mark.parametrize("detailed", [False, True])
async def test_settle_with_non_empty_payload_writes_recent_timeindex_and_signals(
    tmp_path, runtime, monkeypatch, detailed,
):
    """Unified /settle with non-empty input_history persists to recent.json, indexes timeindex,
    and forwards explicit detailed to background summary registration."""
    from app import memory_server

    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    compress_calls = []

    async def capture_compress(character, snapshot, ok, is_detailed, _generation):
        compress_calls.append((character, len(snapshot), ok, is_detailed))

    monkeypatch.setattr(memory_server.review, "_on_compress_done", capture_compress)
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "unsynced tail"}]),
        detailed=detailed,
    )
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        reply = await memory_server.settle_conversation(request, name)
        assert reply == {"status": "settled"}
        assert [m.content for m in _read_recent(manager, name)][-1] == "unsynced tail"
        runtime.time_manager.astore_conversation_strict.assert_awaited_once()
        assert runtime.time_manager.astore_conversation_strict.await_args.args[1][0].content == "unsynced tail"
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        assert compress_calls == [(name, 3, False, detailed)]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint, status, trim", [
    ("renew", "processed", False),
    ("settle", "settled", False),
    ("process", "processed", False),
    ("renew", "processed", True),
])
async def test_background_settlement_releases_next_cache_write(tmp_path, runtime, monkeypatch, endpoint, status, trim):
    from app import memory_server
    from app.memory_server import long_term_sync, routes
    from main_logic import cross_server
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    started, finish_summary = asyncio.Event(), asyncio.Event()

    async def compress(*_args):
        started.set()
        await finish_summary.wait()
        if trim:
            return None
        return SystemMessage(content="the summary"), "the summary"

    if trim:
        monkeypatch.setattr(memory_server.review, "_record_compress_backup_failure", AsyncMock(return_value=1))
        monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
        monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
    manager.compress_history = compress
    manager.acommit_compression_experiences = AsyncMock()
    monkeypatch.setattr(memory_server.review, "compress_backup_tasks", {})
    monkeypatch.setattr(memory_server.review, "compress_backup_task_generations", {})
    monkeypatch.setattr(memory_server.review, "_clear_compress_backup_failure", AsyncMock())
    monkeypatch.setattr(memory_server.gates, "_maint_view", lambda _: {})
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(routes, "_arender_behavior_notes", AsyncMock(return_value=""))
    monkeypatch.setattr(
        "memory.introspection.arender_injected_memory",
        AsyncMock(return_value=SimpleNamespace(pinned_prefix="", persona="test profile")),
    )
    time_writes = []

    async def store(_uid, messages, character):
        assert character == name
        time_writes.extend(message.content for message in messages)

    async with AsyncExitStack() as stack:
        for fixture_patch in _route_patches(memory_server, manager.update_history):
            stack.enter_context(fixture_patch)
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1",
        ))
        monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
        runtime.recent_history_manager = manager
        runtime.time_manager.astore_conversation.side_effect = store
        runtime.time_manager.astore_conversation_strict.side_effect = store
        runtime.time_manager.aget_last_conversation_time = AsyncMock(return_value=None)
        runtime._config_manager.aget_character_data = AsyncMock(return_value=(
            "Master", None, None, None, manager.name_mapping.copy(), None, None, None, {},
        ))
        try:
            payload = [{"role": "user", "content": "the settled turn"}]
            if endpoint == "settle":
                ok, error, result = await cross_server._post_memory_server(
                    "cache", name, payload, timeout_s=10.0,
                )
                assert ok, error
                assert result == {"status": "cached", "count": 1}
                assert time_writes == ["the settled turn"]
                payload = []
            ok, error, result = await asyncio.wait_for(cross_server._post_memory_server(
                endpoint, name, payload, timeout_s=10.0,
                summary_in_background=True, boundary_id="renew-1",
            ), 1)
            assert ok, error
            assert result == {"status": status}
            assert time_writes == ["the settled turn"]
            boundary_turn = _read_recent(manager, name)[-1]
            assert boundary_turn.content == "the settled turn"
            assert boundary_turn.metadata[RECENT_SUMMARY_BOUNDARY_META_KEY] == "renew-1"
            backup = memory_server.review.compress_backup_tasks[name]
            await asyncio.wait_for(started.wait(), 1)
            assert not backup.done()
            ok, error, result = await asyncio.wait_for(cross_server._post_memory_server(
                "cache", name, [{"role": "user", "content": "the next turn"}], timeout_s=10.0,
            ), 1)
            assert ok, error
            assert result == {"status": "cached", "count": 1}
            assert _read_recent(manager, name)[-1].content == "the next turn"
            assert time_writes == ["the settled turn", "the next turn"]
            if trim:
                # The worker will remove the successfully registered boundary
                # while /new_dialog is waiting, leaving only live turns.
                await manager.update_history([HumanMessage("live")] * manager.max_history_length, name, compress=False)
            finish_summary.set()
            response = await asyncio.wait_for(
                client.get(f"/new_dialog/{name}", params={"wait_summary": "true", "until": "renew-1"}), 1,
            )
            if trim:
                assert all(m.content == "live" for m in _read_recent(manager, name))
                assert response.status_code == 410, response.text
                assert response.json() == {"error_code": "summary_boundary_lost", "boundary_id": "renew-1"}
                return
            assert response.status_code == 200, response.text
            assert backup.done()
            assert "the summary" in response.text
            assert boundary_turn.content in response.text
            assert "the next turn" not in response.text
            history = _read_recent(manager, name)
            assert history[0].content == "the summary"
            assert history[-2].metadata[RECENT_SUMMARY_BOUNDARY_META_KEY] == "renew-1"
            assert history[-1].content == "the next turn"

            # Even a populated cache cannot prove the on-disk boundary still exists.
            with patch("utils.recent_file.read_recent_text_unlocked", side_effect=OSError("busy")):
                blocked = await client.get(f"/new_dialog/{name}", params={"wait_summary": "true", "until": "renew-1"})
                assert blocked.status_code == 503
                assert blocked.json() == {"status": "pending", "pending_steps": ["summary"]}

            ok, error, _ = await cross_server._post_memory_server(
                "cache", name, [
                    {"role": "user", "metadata": {"source": "avatar_interaction"},
                     "content": [{"type": "text", "text": "[Master patted your head]"}]},
                    {"role": "assistant", "content": "already in live cache"},
                ], timeout_s=10.0,
            )
            assert ok, error
            response = await client.get(f"/new_dialog/{name}", params={"until": "renew-1"})
            assert response.status_code == 200
            assert "Master patted your head" in response.text
            assert "already in live cache" not in response.text
        finally:
            backup = memory_server.review.compress_backup_tasks.get(name)
            if backup is not None:
                backup.cancel()
                await asyncio.gather(backup, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["extended", "synced", "failed", "duplicate", "cancel"])
async def test_overlapping_deferred_summaries_share_one_worker(tmp_path, runtime, monkeypatch, mode):
    from app.memory_server import gates, long_term_sync, review
    from utils.language_utils import get_global_language_full, language_context
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    name = "Neko"
    manager = _make_manager(tmp_path, name)
    manager.acommit_compression_experiences = AsyncMock()
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(review, "_clear_compress_backup_failure", AsyncMock())
    monkeypatch.setattr(review, "_record_compress_backup_failure", AsyncMock(return_value=1))
    monkeypatch.setattr(gates, "_maint_view", lambda _: {})
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    started, release = asyncio.Event(), asyncio.Event()
    calls = []

    async def compress(messages, character, detailed):
        calls.append(([m.content for m in messages], detailed, get_global_language_full()))
        started.set()
        await release.wait()
        if mode == "failed" and len(calls) == 1:
            return None
        memo = f"summary {len(calls)}"
        return SystemMessage(memo), memo

    async def settle(turn, *, detailed=False):
        await manager.update_history(
            [HumanMessage(turn)] if turn else [], name, detailed=detailed,
            defer_summary=True, boundary_id=turn or "duplicate",
            on_compress_done=review._on_compress_done,
        )

    manager.compress_history = compress
    await settle("first")
    worker = review.compress_backup_tasks[name]
    try:
        await asyncio.wait_for(started.wait(), 2)
        if mode == "synced":
            from memory.recent_sync import RecentMemoryAdapter

            adapter = RecentMemoryAdapter(manager._config_manager)
            monkeypatch.setattr(adapter, "path", lambda _: tmp_path / "recent.json")
            monkeypatch.setattr("memory.recent_sync.assert_cloudsave_writable", lambda *a, **kw: None)
            await asyncio.to_thread(adapter.read, name)
        if mode == "duplicate":
            await settle("")
        else:
            await settle("second")
            with language_context("ja"):
                await settle("third", detailed=True)
                last_language = get_global_language_full()
        await manager.update_history([HumanMessage("live")], name, compress=False)
        assert review.compress_backup_tasks[name] is worker
        assert len(calls) == 1
        if mode == "cancel":
            worker.cancel()
        release.set()
        await asyncio.wait_for(review.wait_for_background_summary(name), 2)
        assert name not in review.compress_backup_tasks
        history = _read_recent(manager)
        if mode in {"extended", "synced", "failed"}:
            prefix = calls[0][0] if mode == "failed" else ["summary 1"]
            assert calls[1:] == [([*prefix, "old ai 3", "old user 4"], True, last_language)]
            assert [m.content for m in history] == ["summary 2", "first", "second", "third", "live"]
            assert history[-2].metadata[RECENT_SUMMARY_BOUNDARY_META_KEY] == "third"
        else:
            assert len(calls) == 1
            assert history[0].content == ("summary 1" if mode == "duplicate" else "old user 0")
    finally:
        release.set()
        worker.cancel()
        await asyncio.gather(worker, return_exceptions=True)


@pytest.fixture
def cache_outbox(tmp_path, runtime, monkeypatch):
    from app.memory_server import outbox_infra
    from memory.outbox import Outbox
    monkeypatch.setattr(outbox_infra, "_index_backlogs", set())
    monkeypatch.setattr(outbox_infra, "_volatile_cache_repairs", {})
    outbox = Outbox()
    monkeypatch.setattr(outbox, "_outbox_path", lambda _: str(tmp_path / "outbox.ndjson"))
    monkeypatch.setattr(runtime, "outbox", outbox)
    return outbox


@pytest.mark.asyncio
@pytest.mark.parametrize("action", ["flush", "stop"])
async def test_connector_drain_does_not_repeat_a_cache_append_after_index_failure(
    tmp_path, runtime, monkeypatch, action, cache_outbox,
):
    from app import memory_server
    from main_logic import cross_server
    from tests.unit.test_sync_connector_memory_lane import _turn

    name = "Lan"
    manager = _make_manager(tmp_path, name)
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    failed, indexed = asyncio.Event(), asyncio.Event()
    attempts = []

    async def store(uid, messages, character, *args, **kwargs):
        attempts.append(uid)
        if len(attempts) == 1:
            failed.set()
            raise OSError("temporary index failure")
        indexed.set()

    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        runtime.time_manager.astore_conversation.side_effect = store
        runtime.time_manager.astore_conversation_strict.side_effect = store
        runtime.time_manager.ahas_conversation = AsyncMock(return_value=False)
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1",
        ))
        monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
        queue = asyncio.Queue()
        task = asyncio.create_task(cross_server.run_sync_connector(queue, name, config={"bullet": False}))
        try:
            for item in _turn("question", "answer"):
                queue.put_nowait(item)
            await asyncio.wait_for(failed.wait(), 3)
            if action == "flush":
                done = asyncio.get_running_loop().create_future()
                queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
                await asyncio.wait_for(done, 3)
        finally:
            task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        await asyncio.wait_for(indexed.wait(), 3)
        await asyncio.gather(*tuple(memory_server.post_turn._character_post_turn_tasks.get(name, ())))
        assert len(_read_recent(manager, name)[5:]) == 2
        assert len(attempts) == 2 and attempts[0] == attempts[1]
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        assert not await cache_outbox.apending_ops(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read_recent_text_unlocked", "write_recent_payload_unlocked"])
@pytest.mark.parametrize("extra", [[], ["time_index"], ["post_turn"], ["time_index", "post_turn"]])
async def test_cache_reports_buffered_text_and_continues_other_steps(
    tmp_path, runtime, monkeypatch, failure, extra,
):
    from app import memory_server
    from app.memory_server import routes
    from utils import recent_file

    name = "Neko"
    manager = _make_manager(tmp_path)
    path = tmp_path / "recent.json"
    original = path.read_bytes()
    request = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "first"}]))
    repair = AsyncMock()
    monkeypatch.setattr(routes, "_queue_cache_repair", repair)
    monkeypatch.setattr("memory.directive_extraction.snapshot_directive_context", lambda *_: [])
    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        store = runtime.time_manager.astore_conversation
        signals = memory_server.post_turn._spawn_outbox_post_turn_signals
        if "time_index" in extra:
            store.side_effect = OSError("busy")
        if "post_turn" in extra:
            signals.side_effect = OSError("busy")
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, failure, MagicMock(side_effect=OSError("busy")))
            reply = await memory_server.cache_conversation(request, name)

        assert reply == {"status": "pending", "count": 1, "pending_steps": ["recent", *extra]}
        assert path.read_bytes() == original
        assert [m.content for m in recent_file.get_recent_pending(path)] == ["first"]
        _assert_indexed_once(runtime.time_manager, "cache_conversation")
        signals.assert_awaited_once()
        assert repair.await_count == len(extra)
        await manager.update_history([HumanMessage("later")], name, compress=False)
        assert [m.content for m in _read_recent(manager)[5:]] == ["first", "later"]
        assert not recent_file.get_recent_pending(path)


@pytest.mark.asyncio
@pytest.mark.parametrize("committed", [False, True])
async def test_cache_repair_replays_only_missing_rows_after_restart(
    tmp_path, runtime, monkeypatch, cache_outbox, committed,
):
    from datetime import datetime

    from sqlalchemy import text

    from app import memory_server
    from config import TIME_ORIGINAL_TABLE_NAME
    from memory.outbox import OP_REPAIR_CACHE_INDEX
    from memory.timeindex import TimeIndexedMemory

    name = "Neko"
    manager = _make_manager(tmp_path)
    index = TimeIndexedMemory(manager)
    monkeypatch.setattr(index, "_assert_timeindex_writable", MagicMock())
    monkeypatch.setattr(index, "_resolve_expected_db_path", lambda *a, **kw: str(tmp_path / "index.db"))
    monkeypatch.setattr(memory_server.review, "is_character_periodic_write_admitted", lambda _: True)
    request = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "once"}]))
    store = index.astore_conversation
    original_timestamp = datetime(2024, 1, 2, 3, 4, 5)
    store_result = None

    async def ambiguous_store(*args):
        nonlocal store_result
        store_result = await store(*args, timestamp=original_timestamp)
        raise OSError("commit acknowledgement lost")

    def original_rows():
        with index.engines[name].connect() as conn:
            return conn.execute(text(
                f"SELECT rowid, session_id, message, timestamp FROM {TIME_ORIGINAL_TABLE_NAME}"
            )).all()

    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        runtime.time_manager = index
        stack.callback(index.dispose_engine, name)
        assert index._ensure_engine_exists(name)
        with monkeypatch.context() as fault:
            if committed:
                fault.setattr(index, "astore_conversation", ambiguous_store)
                fault.setattr(index, "ahas_conversation", AsyncMock(side_effect=OSError("read busy")))
            else:
                fault.setattr(index, "_ensure_engine_exists", lambda *args, **kwargs: False)
            result = await memory_server.cache_conversation(request, name)
            assert result == {"status": "pending", "count": 1, "pending_steps": ["time_index"]}
            await asyncio.gather(*tuple(memory_server.post_turn._character_post_turn_tasks.get(name, ())))
        [op] = await cache_outbox.apending_ops(name)
        assert op["type"] == OP_REPAIR_CACHE_INDEX
        assert op["_attempt_count"] == 0  # A storage outage is not a poison payload.
        before = original_rows()
        if committed:
            # The route catches write exceptions, so check the result outside the fault.
            assert store_result is True
            [original] = before
            assert original.session_id == op["payload"]["uid"]
            assert datetime.fromisoformat(original.timestamp) == original_timestamp
        else:
            assert not before

        index.dispose_engine(name)
        await asyncio.gather(*await memory_server.outbox_infra._replay_pending_outbox_for(name))
        assert not await cache_outbox.apending_ops(name)
        [row] = original_rows()
        assert row.session_id == op["payload"]["uid"]
        if committed:
            assert row == original
        else:
            assert datetime.fromisoformat(row.timestamp) == datetime.fromtimestamp(op["payload"]["turn_at"])
        assert [m.content for m in _read_recent(manager)[5:]] == ["once"]
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["bad_database", "bad_database_on_store", "missing_table", "invalid_path", "busy"])
async def test_index_repair_counts_only_structural_failures(tmp_path, runtime, monkeypatch, cache_outbox, failure):
    import errno
    import time

    from sqlalchemy import text

    from app.memory_server import outbox_infra
    from config import TIME_ORIGINAL_TABLE_NAME
    from memory.outbox import OP_REPAIR_CACHE_INDEX
    from memory.timeindex import TimeIndexedMemory

    name = "Neko"
    db = tmp_path / "index.db"
    index = TimeIndexedMemory(_make_manager(tmp_path))
    monkeypatch.setattr(runtime, "time_manager", index)
    monkeypatch.setattr(index, "_assert_timeindex_writable", MagicMock())
    monkeypatch.setattr(index, "_resolve_expected_db_path", lambda *a, **kw: str(db))
    monkeypatch.setattr("config.MEMORY_LIVENESS_MAX_ATTEMPTS", 2)
    try:
        if failure in {"bad_database", "bad_database_on_store"}:
            db.write_bytes(b"this is not a database")
            if failure == "bad_database_on_store":
                # The read found no prior row. Only the subsequent write opens the damaged file.
                monkeypatch.setattr(index, "ahas_conversation", AsyncMock(return_value=False))
        elif failure == "missing_table":
            assert index._ensure_engine_exists(name)
            with index.engines[name].begin() as conn:
                conn.execute(text(f"DROP TABLE {TIME_ORIGINAL_TABLE_NAME}"))
        else:
            code = errno.EBUSY if failure == "busy" else errno.ENOTDIR
            monkeypatch.setattr(index, "ahas_conversation", AsyncMock(side_effect=OSError(code, failure)))
        await cache_outbox.aappend_pending(name, OP_REPAIR_CACHE_INDEX, {
            "uid": "turn", "turn_at": time.time(), "messages": messages_to_dict([HumanMessage("first")]),
        })
        await asyncio.gather(*await outbox_infra._replay_pending_outbox_for(name))
        [pending] = await cache_outbox.apending_ops(name)
        assert pending["_attempt_count"] == (0 if failure == "busy" else 1)
        await asyncio.gather(*await outbox_infra._replay_pending_outbox_for(name))
        assert bool(await cache_outbox.apending_ops(name)) == (failure == "busy")
    finally:
        index.dispose_engine(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("ledger_available", [True, False])
@pytest.mark.parametrize("endpoint", ["cache_conversation", "process_conversation"])
async def test_cache_signal_repair_leaves_both_stores_alone(
    tmp_path, runtime, monkeypatch, cache_outbox, ledger_available, endpoint,
):
    from app import memory_server

    name = "Neko"
    manager = _make_manager(tmp_path)
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "once"}]), language="zh-TW", summary_in_background=True,
    )
    manager.compress_threshold = 20
    context = MagicMock(return_value=["the previous turn"])
    monkeypatch.setattr("memory.directive_extraction.snapshot_directive_context", context)
    monkeypatch.setattr(memory_server.locale_state, "allocate_character_prompt_locale_order", lambda _: 314)
    deliver = AsyncMock()
    monkeypatch.setattr(memory_server.post_turn, "_run_post_turn_signals_after_locale_reservation", deliver)
    if not ledger_available:
        monkeypatch.setattr(cache_outbox, "aappend_pending", AsyncMock(side_effect=OSError("disk full")))
    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        memory_server.post_turn._spawn_outbox_post_turn_signals.side_effect = OSError("signal queue busy")
        result = await getattr(memory_server, endpoint)(request, name)
        if endpoint == "cache_conversation":
            assert result == {"status": "pending", "count": 1, "pending_steps": ["post_turn"]}
        else:
            assert result == {"status": "pending", "pending_steps": ["post_turn"]}
        await asyncio.gather(*tuple(memory_server.post_turn._character_post_turn_tasks.get(name, ())))
        deliver.assert_awaited_once()
        context.assert_called_once()
        assert deliver.await_args.kwargs["directive_context"] == context.return_value
        assert deliver.await_args.kwargs["language"] == "zh-TW"
        assert deliver.await_args.kwargs["admission_order"] == 314
        assert [m.content for m in deliver.await_args.args[0]] == ["once"]
        assert not await cache_outbox.apending_ops(name)
        _assert_indexed_once(runtime.time_manager, endpoint)
        assert [m.content for m in _read_recent(manager)[5:]] == ["once"]


@pytest.mark.asyncio
@pytest.mark.parametrize("release", [False, True])
async def test_cache_repair_survives_failed_ledger_and_failed_immediate_retry(
    tmp_path, runtime, monkeypatch, cache_outbox, release,
):
    from app import memory_server
    from app.memory_server import routes

    name = "Neko"
    manager = _make_manager(tmp_path)
    request = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "once"}]))
    monkeypatch.setattr(cache_outbox, "aappend_pending", AsyncMock(side_effect=OSError("no space")))
    admitted = True
    monkeypatch.setattr(memory_server.review, "is_character_periodic_write_admitted", lambda _: admitted)
    sleeps, wake = asyncio.Queue(), asyncio.Queue()
    attempts = []

    async def pause(delay):
        sleeps.put_nowait(delay)
        await wake.get()

    clock = MagicMock(wraps=asyncio)
    clock.sleep = pause
    monkeypatch.setattr(routes, "asyncio", clock)

    async def store(uid, *args, **kwargs):
        attempts.append(uid)
        if len(attempts) <= 2:
            raise OSError("disk full")

    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        runtime.time_manager.astore_conversation.side_effect = store
        runtime.time_manager.astore_conversation_strict.side_effect = store
        runtime.time_manager.ahas_conversation = AsyncMock(return_value=False)
        try:
            result = await memory_server.cache_conversation(request, name)
            assert result["status"] == "pending"
            first = await asyncio.wait_for(sleeps.get(), 2)
            [task] = memory_server.post_turn._character_post_turn_tasks[name]
            assert not await memory_server.outbox_infra._cache_index_ready(name)
            assert await memory_server.outbox_infra._cache_index_ready("Other")
            admitted = False
            wake.put_nowait(None)
            assert await asyncio.wait_for(sleeps.get(), 2) > first > 0
            assert len(attempts) == 2
            if release:
                assert await memory_server.post_turn.cancel_character_post_turn_tasks(name) == 1
                assert task.cancelled()
                [work] = memory_server.outbox_infra._volatile_cache_repairs.values()
                assert work.task is None
                assert work.payload["uid"] == attempts[0]
                admitted = True
                assert not await memory_server.outbox_infra._cache_index_ready(name)
                monkeypatch.setattr(routes, "_published_locale_identities", {})
                routes._replace_locale_identity(name)
            else:
                admitted = True
                wake.put_nowait(None)
                await asyncio.wait_for(task, 2)
                assert len(attempts) == 3 and len(set(attempts)) == 1
            assert not any(key[0] == name for key in memory_server.outbox_infra._volatile_cache_repairs)
            assert [m.content for m in _read_recent(manager)[5:]] == ["once"]
            memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        finally:
            await memory_server.post_turn.cancel_character_post_turn_tasks(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["drain", "dispose", "rollback", "reload_failed", "replacement", "new_generation"])
async def test_volatile_index_work_follows_release_outcome(tmp_path, runtime, monkeypatch, cache_outbox, failure):
    from app import memory_server
    from app.memory_server import outbox_infra, post_turn, review, routes

    name = "Neko"
    token = f"cache-release-{failure}"
    manager = _make_manager(tmp_path)
    request = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "once"}]))
    monkeypatch.setattr(cache_outbox, "aappend_pending", AsyncMock(side_effect=OSError("no space")))
    monkeypatch.setattr(runtime, "_wait_for_character_requests", AsyncMock(return_value=failure != "drain"))
    dispose = MagicMock(return_value=(0, 0))
    if failure == "dispose":
        dispose.side_effect = RuntimeError("dispose failed")
    monkeypatch.setattr(runtime, "_dispose_character_engines_across_generations", dispose)
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    entered = asyncio.Event()
    attempts = []

    async def store(uid, *args, **kwargs):
        attempts.append(uid)
        if len(attempts) == 1:
            raise OSError("disk full")
        if len(attempts) == 2:
            entered.set()
            await asyncio.Future()

    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        runtime._config_manager.memory_dir = str(tmp_path)
        runtime._config_manager.aload_characters.return_value = {"猫娘": {name: {}}}
        runtime.time_manager.astore_conversation.side_effect = store
        runtime.time_manager.astore_conversation_strict.side_effect = store
        runtime.time_manager.ahas_conversation = AsyncMock(return_value=False)
        try:
            assert (await memory_server.cache_conversation(request, name))["status"] == "pending"
            await asyncio.wait_for(entered.wait(), 3)
            [old] = post_turn._character_post_turn_tasks[name]
            result = await runtime.release_character_resources(
                name, hold_derived_task_admission=True, derived_task_claim_token=token,
                derived_task_claim_generation=0,
            )
            assert old.cancelled()
            if failure in ("drain", "dispose"):
                assert result.status_code == (503 if failure == "drain" else 500)
            elif failure == "reload_failed":
                monkeypatch.setattr(runtime, "CompressedRecentHistoryManager", MagicMock(side_effect=RuntimeError))
                assert not await runtime.reload_memory_components(
                    release_derived_task_claims={name: {token}}, replay_released_outbox=True,
                )
            else:
                assert result["status"] == "success"
                if failure == "replacement":
                    routes._replace_locale_identity(name)
                elif failure == "new_generation":
                    monkeypatch.setattr(review, "_capture_character_admission_generation", lambda _: 12345)
                await review.release_character_derived_task_admission_claim(name, token)
                # Receiving an explicit replay twice must still start a single worker.
                await runtime.replay_character_outbox(name)
                await runtime.replay_character_outbox(name)
            await asyncio.wait_for(asyncio.gather(*tuple(post_turn._character_post_turn_tasks.get(name, ()))), 3)
            assert len(attempts) == (2 if failure in ("replacement", "new_generation") else 3)
            assert len(set(attempts)) == 1
            assert await outbox_infra._cache_index_ready(name)
            assert [m.content for m in _read_recent(manager)[5:]] == ["once"]
            post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        finally:
            await review.release_character_derived_task_admission_claim(name, token)
            await post_turn.cancel_character_post_turn_tasks(name)


@pytest.mark.asyncio
async def test_cache_does_not_register_signals_twice_if_spawn_fails(tmp_path, runtime, monkeypatch, cache_outbox):
    from app import memory_server
    from memory.outbox import OP_POST_TURN_SIGNALS

    name = "Neko"
    manager = _make_manager(tmp_path)
    request = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "once"}]))
    enqueue = memory_server.post_turn._spawn_outbox_post_turn_signals
    monkeypatch.setattr("memory.directive_extraction.snapshot_directive_context", lambda *_: [])
    monkeypatch.setattr(memory_server.outbox_infra, "_spawn_outbox_op", MagicMock(side_effect=RuntimeError("busy")))
    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        memory_server.post_turn._spawn_outbox_post_turn_signals.side_effect = enqueue
        assert await memory_server.cache_conversation(request, name) == {"status": "cached", "count": 1}
        [op] = await cache_outbox.apending_ops(name)
        assert op["type"] == OP_POST_TURN_SIGNALS
        _assert_indexed_once(runtime.time_manager, "cache_conversation")
        assert [m.content for m in _read_recent(manager)[5:]] == ["once"]


@pytest.mark.asyncio
@pytest.mark.parametrize("powerful", [True, False])
async def test_rebuttal_tick_repairs_index_even_when_powerful_memory_is_off(
    tmp_path, runtime, monkeypatch, cache_outbox, powerful,
):
    from datetime import datetime, timedelta

    from app.memory_server import evidence_loops, gates, outbox_infra, post_turn, review
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from memory.outbox import OP_POST_TURN_SIGNALS, OP_REPAIR_CACHE_INDEX
    from memory.timeindex import TimeIndexedMemory

    name = "Neko"
    index = TimeIndexedMemory(_make_manager(tmp_path))
    monkeypatch.setattr(runtime, "time_manager", index)
    monkeypatch.setattr(index, "_assert_timeindex_writable", MagicMock())
    monkeypatch.setattr(index, "_resolve_expected_db_path", lambda *a, **kw: str(tmp_path / "index.db"))
    monkeypatch.setattr(review, "is_character_periodic_write_admitted", lambda _: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=powerful))
    config = SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {name: {}}}))
    monkeypatch.setattr(runtime, "_config_manager", config)
    reflections = SimpleNamespace(aget_confirmed_reflections=AsyncMock(return_value=[{"id": "r"}]))
    monkeypatch.setattr(runtime, "reflection_engine", reflections)
    check = AsyncMock(return_value=[])
    monkeypatch.setattr(evidence_loops, "_check_feedback_for_confirmed", check)
    t1 = datetime.now() - timedelta(minutes=3)
    t2 = t1 + timedelta(minutes=1)
    cursor = t1 - timedelta(minutes=1)

    async def advance(_name, _key, value):
        nonlocal cursor
        cursor = value

    cursors = SimpleNamespace(aget_cursor=AsyncMock(side_effect=lambda *_: cursor), aset_cursor=advance)
    monkeypatch.setattr(runtime, "cursor_store", cursors)

    async def tick():
        clock = MagicMock(wraps=asyncio)
        clock.sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        monkeypatch.setattr(evidence_loops, "asyncio", clock)
        with pytest.raises(asyncio.CancelledError):
            await evidence_loops._periodic_rebuttal_loop()
        await asyncio.gather(*tuple(post_turn._character_post_turn_tasks.get(name, ())))

    try:
        await cache_outbox.aappend_pending(name, OP_REPAIR_CACHE_INDEX, {
            "uid": "old", "turn_at": t1.timestamp(), "messages": messages_to_dict([HumanMessage("first")]),
        })
        await index.astore_conversation_strict("new", [HumanMessage("second")], name, timestamp=t2)
        with monkeypatch.context() as busy:
            busy.setattr(index, "ahas_conversation", AsyncMock(side_effect=OSError("busy")))
            await asyncio.gather(*await outbox_infra._replay_pending_outbox_for(name))
            other_id = await cache_outbox.aappend_pending(name, OP_POST_TURN_SIGNALS, {})
            for _ in range(MEMORY_LIVENESS_MAX_ATTEMPTS + 1):
                await tick()
            if powerful:
                assert cursor <= t1
            else:
                assert cursor > t2  # Off-mode still deliberately skips the feedback window.
            check.assert_not_awaited()
        await tick()  # A periodic probe can repair the index without a restart.
        [unrelated] = await cache_outbox.apending_ops(name)
        assert unrelated["op_id"] == other_id
        assert await index.ahas_conversation("old", name)
        await tick()
        if not powerful:
            reflections.aget_confirmed_reflections.assert_not_awaited()
            check.assert_not_awaited()
            return
        check.assert_awaited_once_with(name, [{"id": "r"}], ["first", "second"])
        assert cursor > t2
        await tick()
        check.assert_awaited_once()
    finally:
        index.dispose_engine(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("gap", ["cache_index", "sync_inbox", "inbox_while_reading", "partial_read"])
async def test_signal_window_and_turn_counter_survive_a_gap(runtime, monkeypatch, gap):
    from datetime import datetime

    from app.memory_server import extraction_handoff, gates, outbox_infra, review, signal_extraction as signals

    name = "Neko"
    state = {"turns_since": 2, "last_check_ts": None}
    monkeypatch.setattr(signals, "_signal_check_state", {name: state})
    monkeypatch.setattr(signals, "_signal_check_should_run", lambda *_: True)
    monkeypatch.setattr(signals, "_run_signal_check_with_character_locale", lambda n, fn: fn(n))
    monkeypatch.setattr(signals, "_judge_pending", AsyncMock())
    monkeypatch.setattr(review, "is_character_periodic_write_admitted", lambda _: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    ready, begin, read = AsyncMock(return_value=True), AsyncMock(return_value=None), AsyncMock(return_value=[])
    waiting = extraction_handoff.ExtractionDeferred("extraction_view_changed")
    if gap == "cache_index":
        ready.side_effect = [False, False, True]
    elif gap == "sync_inbox":
        begin.side_effect = [waiting, waiting, None]
    elif gap == "inbox_while_reading":
        begin.return_value = SimpleNamespace(check_current=AsyncMock(side_effect=[waiting, waiting, None]))
    else:
        # A page full of one timestamp is read again whole; that second read comes back empty.
        stored = datetime.now()
        full = [(stored, "s", "{}"), (stored, "s", "{}")]
        monkeypatch.setattr(signals, "MAX_AI_AWARE_WINDOW_MSGS", len(full))
        read.side_effect = [full, [], full, [], []]
    reads_early = gap in ("inbox_while_reading", "partial_read")
    monkeypatch.setattr(outbox_infra, "_cache_index_ready", ready)
    monkeypatch.setattr(extraction_handoff, "begin_extraction", begin)
    config = SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {name: {}}}))
    monkeypatch.setattr(runtime, "_config_manager", config)
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(aretrieve_original_by_timeframe=read))

    async def tick():
        clock = MagicMock(wraps=asyncio)
        clock.sleep = AsyncMock(side_effect=[None, asyncio.CancelledError()])
        monkeypatch.setattr(signals, "asyncio", clock)
        with pytest.raises(asyncio.CancelledError):
            await signals._periodic_signal_extraction_loop()

    await tick()
    assert bool(read.await_count) == reads_early
    assert state["turns_since"] == 2
    anchor = datetime.fromisoformat(state["last_check_ts"])
    # Another round of waiting must not slide the cold-start window forward.
    await tick()
    assert bool(read.await_count) == reads_early
    assert state["turns_since"] == 2
    assert datetime.fromisoformat(state["last_check_ts"]) == anchor
    # The character's own lines are read only here, so that pass keeps its start too.
    assert state["last_b_check_ts"] == anchor - signals._path_b_cold_lookback()
    await tick()
    assert read.await_args.args[1] == anchor
    assert state["turns_since"] == 0 and not state["unread"]


@pytest.mark.asyncio
@pytest.mark.parametrize("backlog", ["spread", "one_timestamp"])
async def test_a_backlog_is_extracted_page_by_page_without_skipping(runtime, monkeypatch, backlog):
    from datetime import datetime, timedelta

    from app.memory_server import extraction_handoff, gates, outbox_infra, review, signal_extraction as signals

    name, page = "Neko", 4
    start = datetime.now() - timedelta(days=2)
    # Messages stored together share a timestamp, possibly more of them than a page holds.
    minutes = range(10) if backlog == "spread" else [0] * 6 + [1, 2]
    rows = [(start + timedelta(minutes=minute), "s", json.dumps(
        {"type": "human", "data": {"content": f"message {index}"}})) for index, minute in enumerate(minutes)]

    async def read(_name, begin, end, limit_rows=None, *, strict):
        assert strict
        return [row for row in rows if begin <= row[0] <= end][:limit_rows]

    extract, own_lines = AsyncMock(return_value=([], [], [])), AsyncMock(return_value=[])
    state = {"turns_since": 2, "last_check_ts": (start - timedelta(minutes=1)).isoformat()}
    monkeypatch.setattr(signals, "MAX_AI_AWARE_WINDOW_MSGS", page)
    monkeypatch.setattr(signals, "_signal_check_state", {name: state})
    monkeypatch.setattr(signals, "_run_signal_check_with_character_locale", lambda n, fn: fn(n))
    monkeypatch.setattr(signals, "_judge_pending", AsyncMock())
    monkeypatch.setattr(signals, "_organizes", lambda _: True)
    monkeypatch.setattr(review, "is_character_periodic_write_admitted", lambda _: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(outbox_infra, "_cache_index_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(extraction_handoff, "begin_extraction", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "_config_manager",
                        SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {name: {}}})))
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(aretrieve_original_by_timeframe=read))
    monkeypatch.setattr(runtime, "fact_store", SimpleNamespace(
        aextract_facts_and_detect_signals=extract, aextraction_progress=AsyncMock(return_value={"a": [], "b": []}),
        aextract_facts_with_known_pool=own_lines, aload_facts=AsyncMock(return_value=[])))
    monkeypatch.setattr(runtime, "reflection_engine", SimpleNamespace(aauto_promote_stale=AsyncMock()))

    for _ in range(8):
        await signals._periodic_signal_extraction_loop(single_tick=True)
        if state["turns_since"] == 0:
            break
        assert datetime.fromisoformat(state["last_check_ts"]) <= rows[-1][0]
    assert state["turns_since"] == 0

    def pages(calls):
        return [[int(message.content.split()[-1]) for message in call.args[1]] for call in calls.await_args_list]

    read_pages = pages(extract)
    assert len(read_pages) > 1
    # Every message once, in order.
    assert [number for numbers in read_pages for number in numbers] == list(range(len(rows)))
    assert state["last_a_msg_ts"] == rows[-1][0]
    if backlog == "spread":
        assert all(len(numbers) <= page for numbers in read_pages)
        # The pass over the character's own lines gets to the end as well, without another user turn.
        assert {number for numbers in pages(own_lines) for number in numbers} == set(range(len(rows)))
        assert state["last_b_check_ts"] == rows[-1][0]


@pytest.mark.asyncio
async def test_her_own_lines_are_read_even_if_another_device_read_the_users(runtime, monkeypatch):
    """Path A skips the last page of a backlog; path B must still get there without another user turn."""
    from datetime import datetime, timedelta

    from app.memory_server import extraction_handoff, gates, outbox_infra, review, signal_extraction as signals

    name, page = "Neko", 4
    start = datetime.now() - timedelta(days=2)
    # The first page leaves its last timestamp to the second one.
    minutes, kinds = [0, 1, 2, 3, 3], ["human", "ai", "human", "ai", "human"]
    rows = [(start + timedelta(minutes=minute), "s", json.dumps({"type": kind, "data": {"content": f"line {index}"}}))
            for index, (minute, kind) in enumerate(zip(minutes, kinds))]

    async def read(_name, begin, end, limit_rows=None, *, strict):
        assert strict
        return [row for row in rows if begin <= row[0] <= end][:limit_rows]

    async def unread(_name, passage, messages):
        # The phone's user pass already covered the last line; her own lines are nobody else's job.
        return [m for m in messages if passage == "b" or m.content != f"line {len(rows) - 1}"]

    extract, own_lines = AsyncMock(return_value=([], [], [])), AsyncMock(return_value=[])
    state = {"turns_since": 2, "last_check_ts": (start - timedelta(minutes=1)).isoformat()}
    monkeypatch.setattr(signals, "MAX_AI_AWARE_WINDOW_MSGS", page)
    monkeypatch.setattr(signals, "_signal_check_state", {name: state})
    monkeypatch.setattr(signals, "_run_signal_check_with_character_locale", lambda n, fn: fn(n))
    monkeypatch.setattr(signals, "_judge_pending", AsyncMock())
    monkeypatch.setattr(signals, "_organizes", lambda _: True)
    monkeypatch.setattr(signals, "_unread_messages", unread)
    monkeypatch.setattr(review, "is_character_periodic_write_admitted", lambda _: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=True))
    monkeypatch.setattr(outbox_infra, "_cache_index_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(extraction_handoff, "begin_extraction", AsyncMock(return_value=None))
    monkeypatch.setattr(runtime, "_config_manager",
                        SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": {name: {}}})))
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(aretrieve_original_by_timeframe=read))
    monkeypatch.setattr(runtime, "fact_store", SimpleNamespace(
        aextract_facts_and_detect_signals=extract, aextract_facts_with_known_pool=own_lines,
        aload_facts=AsyncMock(return_value=[])))
    monkeypatch.setattr(runtime, "reflection_engine", SimpleNamespace(aauto_promote_stale=AsyncMock()))

    for _ in range(2):
        assert state["turns_since"] == 2
        await signals._periodic_signal_extraction_loop(single_tick=True)
    assert state["turns_since"] == 0
    # The user pass had one page with something to read, and only that one.
    extract.assert_awaited_once()
    assert state["last_a_msg_ts"] == state["last_b_check_ts"] == rows[-1][0]
    assert not state["b_follows_backlog"]
    assert {m.content for call in own_lines.await_args_list for m in call.args[1]} == {
        f"line {index}" for index in range(len(rows))}


@pytest.fixture
def backlog(runtime, monkeypatch, tmp_path):
    """An old chat (user lines 0, 2, 4..., each stored with her answer) read five rows at a time, with real cursors on disk."""
    from datetime import datetime, timedelta

    from app.memory_server import extraction_backlog, extraction_handoff, gates, outbox_infra, review
    from app.memory_server import signal_extraction as signals
    from memory import cursors

    name = "Neko"
    start = datetime.now() - timedelta(days=2)
    rows = [(start + timedelta(minutes=index // 2), "s", json.dumps(
        {"type": "ai" if index % 2 else "human", "data": {"content": f"line {index}"}})) for index in range(11)]

    async def read(_name, begin, end, limit_rows=None, *, strict):
        assert strict
        return [row for row in rows if begin <= row[0] <= end][:limit_rows]

    world = SimpleNamespace(
        name=name, start=start, rows=rows, signals=signals, kept=extraction_backlog, handoff=extraction_handoff,
        user_pass=AsyncMock(return_value=([], [], [])), own_pass=AsyncMock(return_value=[]),
        off_pass=AsyncMock(return_value=[]), begin=AsyncMock(return_value=None), powerful=AsyncMock(return_value=True),
    )
    world.waiting = extraction_handoff.ExtractionDeferred("extraction_view_changed")
    config = SimpleNamespace(memory_dir=str(tmp_path), aload_characters=AsyncMock(return_value={"猫娘": {name: {}}}))
    monkeypatch.setattr(cursors, "get_config_manager", lambda: config)
    monkeypatch.setattr(runtime, "_config_manager", config)
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(aretrieve_original_by_timeframe=read))
    monkeypatch.setattr(runtime, "fact_store", SimpleNamespace(
        aextract_facts_and_detect_signals=world.user_pass, aextract_facts_with_known_pool=world.own_pass,
        extract_facts=world.off_pass, aload_facts=AsyncMock(return_value=[]),
        aextraction_progress=AsyncMock(return_value={"a": [], "b": []})))
    monkeypatch.setattr(runtime, "reflection_engine", SimpleNamespace(aauto_promote_stale=AsyncMock()))
    monkeypatch.setattr(signals, "MAX_AI_AWARE_WINDOW_MSGS", 5)
    monkeypatch.setattr(signals, "_run_signal_check_with_character_locale", lambda n, fn: fn(n))
    world.judge_pending = signals._judge_pending
    # Module state too: a turn another test put off must not keep this one's start.
    monkeypatch.setattr(extraction_backlog, "_latest_put_off", {})
    monkeypatch.setattr(signals, "_judge_pending", AsyncMock())
    monkeypatch.setattr(signals, "_organizes", lambda _: True)
    monkeypatch.setattr(review, "is_character_periodic_write_admitted", lambda _: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", world.powerful)
    monkeypatch.setattr(gates, "_is_idle", lambda: False)
    monkeypatch.setattr(outbox_infra, "_cache_index_ready", AsyncMock(return_value=True))
    monkeypatch.setattr(extraction_handoff, "begin_extraction", world.begin)

    def restart():
        # A new process has the files and nothing else.
        monkeypatch.setattr(signals, "_signal_check_state", {})
        monkeypatch.setattr(runtime, "cursor_store", cursors.CursorStore())

    async def tick():
        await signals._periodic_signal_extraction_loop(single_tick=True)

    def lines(mock):
        return [int(m.content.split()[-1]) for call in mock.await_args_list
                for m in (call.args[0] if mock is world.off_pass else call.args[1])]

    async def unread_since():
        return (await extraction_backlog.positions(name))[0]

    async def own_lines_owed():
        return (await extraction_backlog.positions(name))[1]

    world.restart, world.tick, world.lines = restart, tick, lines
    world.unread_since, world.own_lines_owed = unread_since, own_lines_owed
    restart()
    return world


@pytest.mark.asyncio
async def test_a_restart_during_the_wait_or_the_catch_up_loses_no_messages(backlog):
    from datetime import timedelta

    w = backlog
    w.signals._signal_check_state[w.name] = {
        "turns_since": 2, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}
    w.begin.side_effect = w.waiting
    await w.tick()
    held = await w.unread_since()
    assert held == w.start - timedelta(minutes=1)
    # Still waiting after a restart, and nobody has talked since.
    w.restart()
    await w.tick()
    assert await w.unread_since() == held
    w.user_pass.assert_not_awaited()

    w.begin.side_effect = None
    await w.tick()
    assert w.lines(w.user_pass) == [0, 2]
    # Stopped between two pages.
    w.restart()
    for _ in range(6):
        await w.tick()
    assert w.lines(w.user_pass) == [0, 2, 4, 6, 8, 10]
    assert set(w.lines(w.own_pass)) == set(range(11))
    assert await w.unread_since() is None
    # Read once: the next start is an ordinary one.
    w.restart()
    calls = w.user_pass.await_count
    await w.tick()
    assert w.user_pass.await_count == calls


@pytest.mark.asyncio
async def test_her_own_lines_reach_the_end_from_a_start_far_behind_the_users(backlog):
    from datetime import timedelta

    w = backlog
    # Path A has two pages left; path B still has all eleven rows and needs more than one page for each.
    w.signals._signal_check_state[w.name] = {
        "turns_since": 1, "last_check_ts": (w.start + timedelta(minutes=3)).isoformat(), "last_b_check_ts": w.start}
    for _ in range(2):
        await w.tick()
    assert set(w.lines(w.own_pass)) == set(range(11))
    state = w.signals._signal_check_state[w.name]
    assert state["last_b_check_ts"] == state["last_a_msg_ts"] == w.rows[-1][0]

    # A pass that keeps failing stops where it is instead of repeating within one round.
    w.own_pass.reset_mock(side_effect=True, return_value=True)
    w.own_pass.return_value = None
    state.update(turns_since=1, last_check_ts=(w.start + timedelta(minutes=4)).isoformat(), last_b_check_ts=w.start,
                 b_follows_backlog=True)
    await w.tick()
    w.own_pass.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("problem", ["put_off", "failed"])
@pytest.mark.parametrize("restarted", [True, False])
async def test_her_own_lines_are_not_forgotten_once_the_users_are_read(backlog, problem, restarted):
    from datetime import datetime, timedelta

    w = backlog
    w.signals._signal_check_state[w.name] = {
        "turns_since": 1, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}
    await w.tick()
    await w.tick()
    # On the last page a version arrives during her pass, or the model fails, after the user pass is through.
    if problem == "put_off":
        w.own_pass.side_effect = w.waiting
    else:
        w.own_pass.return_value = None
    await w.tick()
    assert w.lines(w.user_pass) == [0, 2, 4, 6, 8, 10]
    # The two are kept apart: the user pass owes nothing any more.
    assert await w.unread_since() is None
    assert await w.own_lines_owed() == (w.rows[7][0], w.rows[-1][0])

    w.own_pass.reset_mock(side_effect=True)
    w.own_pass.return_value = []
    if restarted:
        w.restart()
        await w.tick()
    # The next look comes by itself some minutes later, without another word from the user.
    state = w.signals._signal_check_state[w.name]
    assert state["turns_since"] == 1
    state["last_check_ts"] = (datetime.now() - timedelta(minutes=6)).isoformat()
    await w.tick()
    assert {8, 9, 10} <= set(w.lines(w.own_pass))
    assert await w.unread_since() is None and await w.own_lines_owed() is None
    # Level means level: nothing is sent again.
    calls = w.own_pass.await_count
    w.signals._signal_check_state[w.name].update(
        turns_since=1, last_check_ts=(datetime.now() - timedelta(minutes=6)).isoformat())
    await w.tick()
    assert w.own_pass.await_count == calls
    assert w.lines(w.user_pass) == [0, 2, 4, 6, 8, 10]


@pytest.mark.asyncio
async def test_a_turn_put_off_meanwhile_keeps_or_moves_the_start(backlog):
    from datetime import timedelta

    w = backlog
    turns = [w.start + timedelta(minutes=minute) for minute in (30, 10, 20)]
    await asyncio.gather(*(w.kept.put_off(w.name, turn) for turn in turns))
    assert await w.unread_since() == turns[1] - timedelta(minutes=1)
    # A pass that read up to minute 25 finishes after the turn at minute 30 was put off.
    read_to = w.start + timedelta(minutes=25)
    first = turns[1] - timedelta(minutes=1)
    await w.kept.read_up_to(w.name, read_to, more=False, seen=first)
    assert await w.unread_since() == read_to
    await w.kept.read_up_to(w.name, w.start + timedelta(minutes=40), more=False, seen=read_to)
    assert await w.unread_since() is None

    # Strong memory was switched on while an older turn still waited for the model: the
    # pass that is running knows nothing of the start that turn leaves behind.
    await w.kept.put_off(w.name, turns[1])
    await w.kept.read_up_to(w.name, w.start + timedelta(minutes=40), more=True, seen=None)
    assert await w.unread_since() == first
    await w.kept.read_up_to(w.name, w.start + timedelta(minutes=40), more=False, seen=None)
    assert await w.unread_since() == first


@pytest.mark.asyncio
@pytest.mark.parametrize("powerful", [True, False])
async def test_a_failed_read_does_not_give_up_a_kept_start(backlog, monkeypatch, powerful):
    from datetime import timedelta

    from app.memory_server import runtime

    w = backlog
    w.powerful.return_value = powerful
    passed = w.user_pass if powerful else w.off_pass
    await w.kept.put_off(w.name, w.start)
    kept = await w.unread_since()
    with monkeypatch.context() as broken:
        unreadable = AsyncMock(side_effect=OSError("database is locked"))
        broken.setattr(runtime, "time_manager", SimpleNamespace(aretrieve_original_by_timeframe=unreadable))
        for _ in range(4):
            await w.tick()
        assert unreadable.await_count == 4
        assert await w.unread_since() == kept
    for _ in range(4):
        await w.tick()
    assert w.lines(passed) == [0, 2, 4, 6, 8, 10]
    assert await w.unread_since() is None

    # A chat that really is gone has nothing to read.
    await w.kept.put_off(w.name, w.start - timedelta(days=1))
    w.rows.clear()
    w.restart()
    await w.tick()
    assert await w.unread_since() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("restarted", [True, False])
async def test_catching_up_without_strong_memory_leaves_her_own_lines_owed(backlog, restarted):
    from datetime import datetime, timedelta

    w = backlog
    w.signals._signal_check_state[w.name] = {
        "turns_since": 1, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}
    w.own_pass.return_value = None
    for _ in range(3):
        await w.tick()
    owed = await w.own_lines_owed()
    assert owed is not None

    # Off for a while: that catch-up reads the user's words only and settles nothing else.
    w.powerful.return_value = False
    await w.kept.put_off(w.name, w.rows[-1][0])
    await w.tick()
    assert await w.unread_since() is None and await w.own_lines_owed() == owed
    for index in range(11, 51):
        w.rows.append((w.start + timedelta(minutes=index), "s", json.dumps(
            {"type": "ai" if index % 2 else "human", "data": {"content": f"line {index}"}})))
    await w.tick()

    if restarted:
        w.restart()
    w.powerful.return_value = True
    w.own_pass.reset_mock()
    w.own_pass.return_value = []
    now = datetime.now()
    w.rows.append((now - timedelta(minutes=1), "s", json.dumps({"type": "human", "data": {"content": "line 99"}})))
    w.signals._signal_check_state[w.name] = {
        **w.signals._signal_check_state.get(w.name, {}),
        "turns_since": 1, "last_check_ts": (now - timedelta(minutes=6)).isoformat()}
    await w.tick()
    # What it owed from before, and nothing that was said while strong memory was off.
    assert set(w.lines(w.own_pass)) == set(range(11))
    assert await w.own_lines_owed() is None


@pytest.mark.asyncio
async def test_an_unreadable_cursor_file_is_neither_trusted_nor_overwritten(backlog, monkeypatch):
    from datetime import timedelta

    from memory import cursors

    w = backlog
    await w.kept.put_off(w.name, w.start)
    w.restart()
    with monkeypatch.context() as broken:
        broken.setattr(cursors, "open", MagicMock(side_effect=PermissionError("in use")), raising=False)
        w.signals._signal_check_state[w.name] = {"turns_since": 1, "last_check_ts": w.rows[-1][0].isoformat()}
        await w.tick()
        with pytest.raises(OSError):
            await w.kept.put_off(w.name, w.rows[-1][0])
    # Extraction itself went on meanwhile, and the start is where it was.
    assert w.lines(w.user_pass) == [10]
    assert await w.unread_since() == w.start - timedelta(minutes=1)


@pytest.mark.asyncio
async def test_a_short_wait_leaves_nothing_of_hers_in_memory_only(backlog):
    from datetime import datetime, timedelta

    w = backlog
    # The whole chat fits one page and is minutes old, so neither its age nor its length makes B follow.
    begun = datetime.now() - timedelta(minutes=8)
    w.rows[:] = [(begun + timedelta(minutes=index // 2), *row[1:]) for index, row in enumerate(w.rows[:3])]
    w.signals._signal_check_state[w.name] = {
        "turns_since": 2, "last_check_ts": (begun - timedelta(minutes=1)).isoformat()}
    w.begin.side_effect = w.waiting
    await w.tick()
    w.begin.side_effect = None
    await w.tick()
    assert w.lines(w.user_pass) == [0, 2] and w.lines(w.own_pass) == [0, 1, 2]
    assert await w.unread_since() is None and await w.own_lines_owed() is None


@pytest.mark.asyncio
async def test_her_own_lines_survive_a_first_read_that_fails(backlog, monkeypatch):
    from datetime import datetime, timedelta

    from app.memory_server import outbox_infra
    from memory import cursors

    w = backlog
    w.signals._signal_check_state[w.name] = {
        "turns_since": 1, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}
    w.own_pass.return_value = None
    for _ in range(3):
        await w.tick()
    owed = await w.own_lines_owed()
    assert owed is not None

    # After the restart the file is in use and the chat index is not ready, so a new position is set first.
    w.restart()
    w.signals._signal_check_state[w.name] = {
        "turns_since": 1, "last_check_ts": (datetime.now() - timedelta(minutes=6)).isoformat()}
    with monkeypatch.context() as broken:
        broken.setattr(cursors, "open", MagicMock(side_effect=PermissionError("in use")), raising=False)
        broken.setattr(outbox_infra, "_cache_index_ready", AsyncMock(return_value=False))
        await w.tick()
    assert w.signals._signal_check_state[w.name]["last_b_check_ts"] > w.rows[-1][0]
    assert await w.own_lines_owed() == owed

    w.own_pass.reset_mock()
    w.own_pass.return_value = []
    await w.tick()
    assert set(w.lines(w.own_pass)) == set(range(11))
    assert await w.own_lines_owed() is None


@pytest.mark.asyncio
async def test_a_character_taking_over_the_name_inherits_no_position(backlog, monkeypatch):
    from app.memory_server import routes

    w = backlog
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    w.begin.side_effect = w.waiting
    w.signals._signal_check_state[w.name] = {"turns_since": 3, "last_check_ts": w.start.isoformat()}
    await w.tick()
    await w.kept.put_off(w.name, w.rows[-1][0])
    routes._replace_locale_identity(w.name)
    assert w.name not in w.signals._signal_check_state and w.name not in w.kept._latest_put_off


@pytest.mark.asyncio
@pytest.mark.parametrize("durable", [True, False])
async def test_a_turn_whose_start_cannot_be_saved_stays_in_the_outbox(backlog, monkeypatch, durable):
    from app.memory_server import outbox_infra, post_turn, runtime

    w = backlog
    w.powerful.return_value = False
    w.begin.side_effect = w.waiting
    mentions = AsyncMock()
    monkeypatch.setattr(runtime, "persona_manager", SimpleNamespace(arecord_mentions=mentions))
    monkeypatch.setattr(post_turn, "_record_user_profile_activity", AsyncMock())
    monkeypatch.setattr(runtime.cursor_store, "update_cursors", MagicMock(side_effect=OSError("disk full")))
    monkeypatch.setattr(outbox_infra, "get_current_outbox_op_id", lambda: "op-1" if durable else None)
    turn = post_turn._run_post_turn_signals.__wrapped__(
        [HumanMessage("line 0"), AIMessage("line 1")], w.name, conversation_at=w.start)
    if durable:
        with pytest.raises(outbox_infra.OutboxDeferred):
            await turn
        # The replay runs the whole turn, so nothing after the extraction may have run already.
        mentions.assert_not_awaited()
    else:
        # No entry to replay: the rest of the turn is all that is left to do.
        await turn
        mentions.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("then", ["stays_off", "turned_on"])
async def test_turns_skipped_with_strong_memory_off_are_read_after_the_wait(backlog, monkeypatch, then):
    from datetime import timedelta

    from app.memory_server import post_turn, runtime
    from memory.facts import FactExtractionFailed

    w = backlog
    w.powerful.return_value = False
    w.begin.side_effect = w.waiting
    monkeypatch.setattr(runtime, "persona_manager", SimpleNamespace(arecord_mentions=AsyncMock()))
    monkeypatch.setattr(post_turn, "_record_user_profile_activity", AsyncMock())
    turn = post_turn._run_post_turn_signals.__wrapped__
    for index in (0, 4):
        # Whatever else runs per turn has no bearing here and may fail against these stubs.
        await turn([HumanMessage(f"line {index}")], w.name, conversation_at=w.rows[index][0])
    # The first skipped turn counts, not the latest.
    assert w.start - timedelta(minutes=2) < await w.unread_since() <= w.start
    w.off_pass.assert_not_awaited()
    w.restart()
    await w.tick()
    w.off_pass.assert_not_awaited()

    w.begin.side_effect = None
    if then == "turned_on":
        w.powerful.return_value = True
        for _ in range(6):
            await w.tick()
        assert w.lines(w.user_pass) == [0, 2, 4, 6, 8, 10]
        w.off_pass.assert_not_awaited()
    else:
        w.off_pass.side_effect = FactExtractionFailed("model unavailable")
        await w.tick()
        await w.tick()
        assert w.lines(w.off_pass) == [0, 2, 0, 2]
        w.off_pass.reset_mock(side_effect=True)
        for _ in range(6):
            await w.tick()
        assert w.lines(w.off_pass) == [0, 2, 4, 6, 8, 10]
        w.user_pass.assert_not_awaited()
    assert await w.unread_since() is None


@pytest.mark.asyncio
async def test_a_turn_during_the_catch_up_is_not_taken_for_one_it_read(backlog):
    """Strong memory is turned on and the user talks once while the model is still busy."""
    from datetime import datetime

    w = backlog
    w.powerful.return_value = False
    w.rows[:] = w.rows[:3]
    await w.kept.put_off(w.name, w.start)
    w.signals._signal_check_state[w.name] = {"turns_since": 2, "last_check_ts": None}

    async def read(*_args, **_kwargs):
        w.powerful.return_value = True
        w.signals._signal_check_state[w.name]["turns_since"] += 1
        w.rows.append((datetime.now(), *w.rows[0][1:]))
        return []

    w.off_pass.side_effect = read
    await w.tick()
    assert await w.unread_since() is None
    # Only the two turns from before the round are settled; the new one still starts a round.
    assert w.signals._signal_check_state[w.name]["turns_since"] == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("unsaved", ["facts", "facts without sync", "start"])
async def test_a_page_that_cannot_be_saved_is_not_sent_to_the_model_every_round(backlog, runtime, monkeypatch, unsaved):
    """A full disk with strong memory off: the page waits longer each time and is never given up."""
    w = backlog
    w.powerful.return_value = False
    await w.kept.put_off(w.name, w.start)
    held = await w.unread_since()
    # Each model call takes most of a minute, which is not part of the wait.
    clock = SimpleNamespace(minute=0)
    monkeypatch.setattr(w.signals, "_monotonic", lambda: clock.minute * 60)

    async def rounds(*minutes):
        for clock.minute in minutes:
            await w.tick()
        return w.off_pass.await_count

    async def slow_answer(*_args, **_kwargs):
        clock.minute += 0.9
        if unsaved == "facts":
            raise w.handoff.ExtractionStorageDeferred("extraction_storage_unavailable")
        if unsaved == "facts without sync":
            raise OSError("disk full")
        return []

    def full(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        w.off_pass.side_effect = slow_answer
        if unsaved == "start":
            broken.setattr(runtime.cursor_store, "update_cursors", full)
        assert await rounds(*[0] * 30) == 1
        assert await rounds(1.5) == 1 and await rounds(2) == 2
        # Two minutes after this one, then four, eight and never more than fifteen.
        assert await rounds(3.9) == 2 and await rounds(5) == 3
        assert await rounds(8.9) == 3 and await rounds(10, 19, 35, 51) == 7
        assert await rounds(65) == 7 and await rounds(67) == 8
        assert await w.unread_since() == held
    w.off_pass.reset_mock(side_effect=True)
    # Saved again: the rest follows without a pause.
    assert await rounds(68) == 0
    await rounds(*range(90, 100))
    assert w.lines(w.off_pass) == [0, 2, 4, 6, 8, 10]
    assert await w.unread_since() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unsaved", ["facts", "pending votes", "pending marks", "her own facts"])
async def test_with_strong_memory_what_cannot_be_saved_is_not_asked_for_every_round(backlog, runtime, monkeypatch, unsaved):
    """The same full disk with strong memory on, whichever answer of the model it hits."""
    from datetime import timedelta

    w = backlog
    monkeypatch.setattr(w.signals, "_judge_pending", w.judge_pending)
    pending = AsyncMock(return_value=([], []))
    runtime.fact_store.adetect_pending_signals = pending
    commit = AsyncMock(return_value=True)
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", commit)
    clock = SimpleNamespace(minute=0)
    monkeypatch.setattr(w.signals, "_monotonic", lambda: clock.minute * 60)
    w.rows[:] = w.rows[:3]
    state = w.signals._signal_check_state[w.name] = {
        "turns_since": 2, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}

    broken = True
    asked = w.user_pass
    if unsaved == "facts":
        async def answer(*_args, **_kwargs):
            clock.minute += 0.9
            if broken:
                raise OSError("disk full")
            return [], [], []
        w.user_pass.side_effect = answer
    elif unsaved in ("pending votes", "pending marks"):
        # Nobody talks: only a fact another device extracted waits to be judged.
        asked, state["turns_since"] = pending, 0
        pending.return_value = ([{"source_fact_id": "f"}], ["f"])
        if unsaved == "pending votes":
            commit.return_value = False
        else:
            commit.side_effect = OSError("disk full")
    else:
        asked = w.own_pass
        state.update(last_b_check_ts=w.start, b_follows_backlog=True)
        w.own_pass.side_effect = OSError("disk full")
        # Otherwise tried again only every few minutes, which has no end either.
        monkeypatch.setattr(w.signals, "_signal_check_should_run", lambda *_: True)

    async def rounds(*minutes):
        for clock.minute in minutes:
            await w.tick()
        return asked.await_count

    assert await rounds(*[0] * 30) == 1
    # Two minutes after the second time, then four.
    assert await rounds(2) == 2 and await rounds(3.9) == 2
    assert await rounds(5) == 3 and await rounds(8.9) == 3

    # Saved again: whatever waited is asked for once more and then done.
    broken, commit.return_value, commit.side_effect = False, True, None
    w.own_pass.side_effect = None
    if asked is pending:
        pending.side_effect = [pending.return_value, ([], [])]
        assert await rounds(10) == 4
        assert await rounds(10.5) == 5
    else:
        assert await rounds(10, 10.5, 11) == 4
    assert await w.unread_since() is None and await w.own_lines_owed() is None
    # The next trouble, long after this one, starts with the short pause again.
    state = w.signals._signal_check_state[w.name]
    clock.minute = 60
    for work, (longest, _over) in list(state["pauses"].items()):
        w.signals._pause(state, work)
        assert longest > state["pauses"][work][0] == 60


@pytest.mark.asyncio
async def test_her_own_facts_wait_longer_each_time_while_the_users_are_saved(backlog, monkeypatch):
    """The user keeps talking: path A saves every round and is not held up, path B never can."""
    from datetime import datetime

    w = backlog
    clock = SimpleNamespace(minute=0)
    monkeypatch.setattr(w.signals, "_monotonic", lambda: clock.minute * 60)
    monkeypatch.setattr(w.signals, "_signal_check_should_run", lambda *_: True)
    monkeypatch.setattr(w.signals, "EVIDENCE_AI_AWARE_EVERY_N_A_TICKS", 1)
    w.rows.clear()
    began = datetime.now()
    w.signals._signal_check_state[w.name] = {
        "turns_since": 2, "last_check_ts": began.isoformat(), "last_b_check_ts": began}
    w.own_pass.side_effect = OSError("disk full")

    async def rounds(*minutes):
        for clock.minute in minutes:
            # Two messages of one clock step would count as one position.
            while (said := datetime.now()) <= (w.rows[-1][0] if w.rows else began):
                await asyncio.sleep(0)
            w.rows.append((said, "s", json.dumps(
                {"type": "human", "data": {"content": f"line {len(w.rows)}"}})))
            await w.tick()
        return w.own_pass.await_count

    assert await rounds(*[0] * 10) == 1
    assert await rounds(1.5) == 2 and await rounds(3) == 2
    assert await rounds(4) == 3 and await rounds(7.5) == 3 and await rounds(8.5) == 4
    assert w.user_pass.await_count == 15
    # Once they can be saved, path B still reads everything from where it stopped.
    w.own_pass.reset_mock(side_effect=True)
    await rounds(*range(20, 30))
    assert set(w.lines(w.own_pass)) == set(range(25))


@pytest.fixture
def talk(backlog, monkeypatch):
    """Rounds at chosen minutes, each after one more line of the user, or in silence."""
    from datetime import datetime

    w = backlog
    w.clock = SimpleNamespace(minute=0)
    monkeypatch.setattr(w.signals, "_monotonic", lambda: w.clock.minute * 60)
    # Silence counts as long enough at once, so only what is owed decides whether a round reads.
    monkeypatch.setattr(
        w.signals, "_signal_check_should_run", lambda name, _now: w.signals._signal_check_state[name]["turns_since"] > 0)
    w.rows.clear()
    began = datetime.now()

    async def say(*minutes):
        for w.clock.minute in minutes:
            while (said := datetime.now()) <= (w.rows[-1][0] if w.rows else began):
                await asyncio.sleep(0)
            w.rows.append((said, "s", json.dumps(
                {"type": "human", "data": {"content": f"line {len(w.rows)}"}})))
            w.signals._signal_check_state.setdefault(w.name, {"turns_since": 0, "last_check_ts": began.isoformat()})
            w.signals._signal_check_record_turn(w.name)
            await w.tick()

    async def silence(*minutes):
        for w.clock.minute in minutes:
            await w.tick()

    w.say, w.silence, w.began = say, silence, began
    monkeypatch.setattr(w.signals, "_signal_check_persist_locale", lambda *_, **__: None)
    return w


@pytest.mark.asyncio
async def test_her_turn_that_falls_into_a_pause_is_not_lost(talk):
    """Path B runs every third window. One turn fails, the next falls into the pause, then the user is gone."""
    w = talk
    w.own_pass.side_effect = OSError("disk full")
    await w.say(0, 0, 0)
    assert w.own_pass.await_count == 1
    w.own_pass.reset_mock(side_effect=True)
    await w.say(.2, .4, .6)
    w.own_pass.assert_not_awaited()
    # Owed on disk, so a restart would not lose it either.
    assert await w.own_lines_owed() is not None
    await w.silence(1.5, 2, 3)
    assert set(w.lines(w.own_pass)) == set(range(6))
    assert await w.own_lines_owed() is None
    calls = w.own_pass.await_count
    await w.silence(20, 40)
    assert w.own_pass.await_count == calls


@pytest.mark.asyncio
async def test_her_first_window_that_cannot_be_saved_does_not_slide_past_its_messages(talk, monkeypatch):
    from datetime import timedelta

    w = talk
    w.own_pass.side_effect = OSError("disk full")
    await w.say(0, 0, 0)
    w.own_pass.reset_mock(side_effect=True)
    # By the next try these lines lie further back than a first window looks.
    monkeypatch.setattr(w.signals, "_path_b_cold_lookback", lambda: timedelta(0))
    await w.silence(2)
    assert set(w.lines(w.own_pass)) == {0, 1, 2}


@pytest.mark.asyncio
async def test_an_old_stretch_that_cannot_be_saved_is_not_asked_for_every_round(talk):
    from datetime import timedelta

    w = talk
    old = w.began - timedelta(days=3)
    w.rows.append((old, "s", json.dumps({"type": "human", "data": {"content": "line 0"}})))
    await w.kept.read_up_to(w.name, old, more=False, seen=None, own=(old - timedelta(minutes=1), old))
    w.own_pass.side_effect = OSError("disk full")
    await w.say(*[0] * 10)
    # Once for the old stretch and once for the new lines, which wait by themselves.
    assert w.own_pass.await_count == 2
    w.own_pass.reset_mock(side_effect=True)
    await w.silence(2, 3)
    assert set(w.lines(w.own_pass)) == set(range(11))
    assert await w.own_lines_owed() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unsaved", ["facts", "facts of a synced character"])
async def test_a_restart_during_the_pause_loses_no_messages(talk, runtime, monkeypatch, unsaved):
    """The disk was full, room was made, and the app was started again before the pause was over."""
    from datetime import datetime, timedelta

    w = talk
    w.user_pass.side_effect = (
        OSError("disk full") if unsaved == "facts"
        else w.handoff.ExtractionStorageDeferred("extraction_storage_unavailable"))

    def full(*_args):
        raise OSError("disk full")

    with monkeypatch.context() as broken:
        broken.setattr(runtime.cursor_store, "update_cursors", full)
        await w.say(0)
    assert await w.unread_since() is None and w.user_pass.await_count == 1
    w.user_pass.reset_mock(side_effect=True)
    # Nothing is asked for yet, but where to start is saved as soon as it can be.
    await w.silence(.7)
    w.user_pass.assert_not_awaited()
    assert await w.unread_since() <= w.rows[0][0]
    # Days pass before the start.
    w.rows[:] = [(at - timedelta(days=2), *rest) for at, *rest in w.rows]
    await w.kept.put_off(w.name, w.rows[0][0])
    w.restart()
    await w.tick()
    assert w.lines(w.user_pass) == [0]
    assert w.rows[0][0] < datetime.now() - timedelta(days=1)


@pytest.mark.asyncio
async def test_an_old_stretch_the_model_cannot_read_does_not_keep_her_new_lines_waiting(talk):
    """The model's own failure is not an unsaved answer, or the pause it starts would skip what comes next."""
    from datetime import timedelta

    from memory.facts import FactExtractionFailed

    w = talk
    old = w.began - timedelta(days=3)
    w.rows.append((old, "s", json.dumps({"type": "human", "data": {"content": "line 0"}})))
    await w.kept.read_up_to(w.name, old, more=False, seen=None, own=(old - timedelta(minutes=1), old))

    async def read(_name, messages, *_args, **_kwargs):
        if any(message.content == "line 0" for message in messages):
            raise FactExtractionFailed("retired_assertion_context_exceeds_budget")
        return []

    w.own_pass.side_effect = read
    await w.say(*range(0, 200, 20))
    assert set(w.lines(w.own_pass)) >= set(range(1, 9))


def test_only_an_answer_lost_to_storage_starts_a_pause():
    from sqlalchemy.exc import OperationalError

    from app.memory_server import extraction_handoff as handoff
    from app.memory_server.signal_extraction import _could_not_save
    from memory.facts import FactExtractionFailed
    from memory.long_term_sync import FactEvidenceUnavailable
    from memory.timeindex import TimeIndexUnavailableError
    from utils.cloudsave_runtime import MaintenanceModeError

    lost = [
        OSError("disk full"), OperationalError("insert", {}, Exception("disk full")),
        RuntimeError("Refusing to overwrite unreadable facts file"), TimeIndexUnavailableError("closed"),
        MaintenanceModeError("sync", operation="save", target="facts"), handoff.ExtractionStorageDeferred("full"),
        UnicodeEncodeError("utf-8", "\ud83d", 0, 1, "surrogates not allowed"),
    ]
    others = [
        FactExtractionFailed("model"), FactEvidenceUnavailable("evidence"), handoff.ExtractionDeferred("version"),
        handoff.ExtractionOwnerChanged("replaced"), TypeError("bug"),
    ]
    assert [_could_not_save(error) for error in lost] == [True] * len(lost)
    assert [_could_not_save(error) for error in others] == [False] * len(others)


def test_a_facts_file_that_cannot_be_read_is_an_unsaved_answer(tmp_path):
    """What the store itself raises when the file is in use after the model has answered."""
    from unittest.mock import patch as patched

    from app.memory_server.signal_extraction import _could_not_save
    from memory.facts import FactStore

    config = SimpleNamespace(memory_dir=str(tmp_path), load_root_state=lambda: {"mode": "normal"})
    with patched("memory.facts.get_config_manager", return_value=config):
        store = FactStore()
    (tmp_path / "Neko").mkdir()
    (tmp_path / "Neko" / "facts.json").write_text("[", encoding="utf-8")
    store._facts["Neko"] = [{"id": "f", "text": "likes tea"}]
    with pytest.raises(RuntimeError, match="unreadable facts file") as refused:
        store.save_facts("Neko")
    assert _could_not_save(refused.value)


@pytest.mark.asyncio
async def test_a_window_whose_votes_cannot_be_saved_gets_through_without_them(talk, monkeypatch):
    """Its facts are saved. Only the file the votes go to cannot be written, for an hour of talking."""
    w = talk
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", AsyncMock(side_effect=lambda _n, _s, batch, **_: not batch))

    async def answer(*_args, judge, **_kwargs):
        return ([], [{"source_fact_id": "f"}], ["f"]) if judge else ([], [], [])

    w.user_pass.side_effect = answer
    await w.say(0)
    await w.silence(.5, .6, .7)
    assert [call.kwargs["judge"] for call in w.user_pass.await_args_list] == [True, False]
    assert await w.unread_since() is None
    await w.say(*range(1, 60))
    assert set(w.lines(w.user_pass)) == set(range(60))
    assert sum(call.kwargs["judge"] for call in w.user_pass.await_args_list) <= 8


@pytest.mark.asyncio
@pytest.mark.parametrize("raised", [True, False])
async def test_an_old_stretch_the_model_cannot_read_is_not_tried_in_every_paused_round(owed, raised):
    """Path B gives a page up after some attempts, which every round would use up within minutes."""
    from memory.facts import FactExtractionFailed

    w = owed
    if raised:
        w.own_pass.side_effect = FactExtractionFailed("retired_assertion_context_exceeds_budget")
    else:
        w.own_pass.return_value = None
    await w.say(0)
    await w.silence(*[.5] * 30)
    assert w.own_pass.await_count == 1
    assert await w.own_lines_owed() is not None
    w.own_pass.reset_mock(side_effect=True)
    w.own_pass.return_value = []
    # The first of these rounds goes to the user's window, which still cannot be saved.
    await w.silence(2, 2.5)
    assert w.lines(w.own_pass) == [0] and await w.own_lines_owed() is None


@pytest.mark.asyncio
async def test_votes_that_cannot_be_saved_do_not_hold_up_a_new_conversation(talk, runtime, monkeypatch):
    w = talk
    monkeypatch.setattr(w.signals, "_judge_pending", w.judge_pending)
    pending = runtime.fact_store.adetect_pending_signals = AsyncMock(return_value=([{"source_fact_id": "f"}], ["f"]))
    commit = AsyncMock(return_value=False)
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", commit)
    w.signals._signal_check_state[w.name] = {"turns_since": 0, "last_check_ts": w.began.isoformat()}
    await w.silence(0, .1, .2)
    assert pending.await_count == 1
    commit.return_value = True
    await w.say(.3)
    assert w.lines(w.user_pass) == [0]
    # The new facts wait unjudged with the old ones: judging would take those along.
    assert w.user_pass.await_args.kwargs["judge"] is False
    await w.say(2)
    assert w.user_pass.await_args.kwargs["judge"] is True


@pytest.mark.asyncio
async def test_a_place_that_cannot_be_saved_does_not_send_the_page_every_round(talk, runtime, monkeypatch):
    """The answers are saved but ``cursors.json`` is in use, and every round starts from what is in it."""
    w = talk
    await w.say(0)
    w.user_pass.reset_mock()
    await w.kept.put_off(w.name, w.rows[0][0])

    def in_use(*_args):
        raise PermissionError("in use")

    with monkeypatch.context() as broken:
        broken.setattr(runtime.cursor_store, "update_cursors", in_use)
        await w.silence(*[0] * 30)
        assert w.user_pass.await_count == 1
        await w.silence(1.5, 2)
        assert w.user_pass.await_count == 2
    await w.silence(10, 11)
    assert w.user_pass.await_count == 3
    assert await w.unread_since() is None


@pytest.fixture
async def owed(talk, runtime, monkeypatch):
    """A line of days ago still owed to path B, a fact waiting for its votes, and a user window that cannot be saved."""
    from datetime import timedelta

    w = talk
    monkeypatch.setattr(w.signals, "_judge_pending", w.judge_pending)
    runtime.fact_store.adetect_pending_signals = AsyncMock(return_value=([{"source_fact_id": "f"}], ["f"]))
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", AsyncMock(return_value=True))
    old = w.began - timedelta(days=3)
    w.rows.append((old, "s", json.dumps({"type": "human", "data": {"content": "line 0"}})))
    await w.kept.read_up_to(w.name, old, more=False, seen=None, own=(old - timedelta(minutes=1), old))
    w.user_pass.side_effect = OSError("disk full")
    return w


@pytest.mark.asyncio
async def test_a_paused_window_holds_up_neither_her_old_lines_nor_the_waiting_votes(owed, runtime):
    w = owed
    pending = runtime.fact_store.adetect_pending_signals
    await w.say(0)
    assert w.user_pass.await_count == 1 and pending.await_count == w.own_pass.await_count == 0
    await w.silence(.5)
    assert w.user_pass.await_count == 1 and pending.await_count == 1 and w.lines(w.own_pass) == [0]
    assert await w.own_lines_owed() is None and await w.unread_since() <= w.rows[1][0]


@pytest.mark.asyncio
async def test_her_old_lines_are_read_once_though_their_place_cannot_be_saved(owed, runtime, monkeypatch):
    """The stretch stays on disk after it was read, and every round looks there for what is owed."""
    w = owed

    def in_use(*_args):
        raise PermissionError("in use")

    with monkeypatch.context() as broken:
        broken.setattr(runtime.cursor_store, "update_cursors", in_use)
        await w.say(0)
        await w.silence(*[.5] * 30, 20, 40)
        assert w.own_pass.await_count == 1
        assert await w.own_lines_owed() is not None
    w.user_pass.reset_mock(side_effect=True)
    await w.silence(60, 61)
    assert await w.own_lines_owed() is None and await w.unread_since() is None


@pytest.mark.asyncio
async def test_lines_owed_by_the_old_character_are_not_read_from_the_new_one(owed, monkeypatch):
    """The name changes hands while the votes of the paused round are being saved."""
    from app.memory_server import routes

    w = owed
    fresh = {"turns_since": 1, "last_check_ts": None}

    async def replaced(*_args, **_kwargs):
        routes._replace_locale_identity(w.name)
        w.signals._signal_check_state[w.name] = dict(fresh)
        return False

    await w.say(0)
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", replaced)
    await w.silence(.5)
    w.own_pass.assert_not_awaited()
    assert w.signals._signal_check_state[w.name] == fresh


@pytest.mark.asyncio
async def test_a_stretch_of_several_pages_stops_when_the_name_changes_hands(owed):
    from datetime import timedelta

    from app.memory_server import routes

    w = owed
    begun = w.rows[0][0]
    w.rows[1:1] = [(begun + timedelta(minutes=index), "s", json.dumps(
        {"type": "human", "data": {"content": f"line {index}"}})) for index in range(1, 12)]
    await w.kept.read_up_to(w.name, begun, more=False, seen=None, own=(begun, begun + timedelta(minutes=11)))

    async def replaced(*_args, **_kwargs):
        routes._replace_locale_identity(w.name)
        w.signals._signal_check_state[w.name] = {"turns_since": 0, "last_check_ts": None}
        return []

    w.own_pass.side_effect = replaced
    await w.say(0)
    await w.silence(.5)
    assert w.own_pass.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("refused", [False, OSError("disk full")])
async def test_votes_that_fail_with_their_window_are_not_asked_for_again_at_once(talk, runtime, monkeypatch, refused):
    """The facts are saved, so the messages count as read and only the votes are left to ask for."""
    w = talk
    monkeypatch.setattr(w.signals, "_judge_pending", w.judge_pending)
    pending = runtime.fact_store.adetect_pending_signals = AsyncMock(return_value=([{"source_fact_id": "f"}], ["f"]))
    commit = AsyncMock(return_value=False) if refused is False else AsyncMock(side_effect=refused)
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", commit)
    w.user_pass.return_value = ([], [{"source_fact_id": "f"}], ["f"])
    await w.say(0)
    monkeypatch.setattr(w.signals, "_unread_messages", AsyncMock(return_value=[]))
    await w.silence(.3, .6)
    pending.assert_not_awaited()
    await w.silence(1.1)
    assert pending.await_count == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("during", ["window", "pending"])
async def test_a_new_character_does_not_inherit_the_pause_of_the_old_one(talk, runtime, monkeypatch, during):
    """The old one is replaced under the same name while its votes are being saved, which is then refused."""
    from app.memory_server import routes

    w = talk
    monkeypatch.setattr(w.signals, "_judge_pending", w.judge_pending)
    runtime.fact_store.adetect_pending_signals = AsyncMock(return_value=([{"source_fact_id": "f"}], ["f"]))
    fresh = {"turns_since": 1, "last_check_ts": None}

    async def refused(*_args, **_kwargs):
        routes._replace_locale_identity(w.name)
        w.signals._signal_check_state[w.name] = dict(fresh)
        return False

    monkeypatch.setattr(w.signals, "_commit_fact_judgments", refused)
    if during == "window":
        await w.say(0)
    else:
        w.signals._signal_check_state[w.name] = {"turns_since": 0, "last_check_ts": w.began.isoformat()}
        await w.silence(0)
    assert w.signals._signal_check_state[w.name] == fresh
    assert await w.unread_since() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("unsaved", ["facts", "votes"])
async def test_a_first_window_that_cannot_be_saved_does_not_slide_past_its_messages(backlog, monkeypatch, unsaved):
    from datetime import datetime, timedelta

    from app.memory_server import gates

    w = backlog
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    clock = SimpleNamespace(minute=0)
    monkeypatch.setattr(w.signals, "_monotonic", lambda: clock.minute * 60)
    said = datetime.now() - timedelta(minutes=2)
    w.rows[:] = [(said, *row[1:]) for row in w.rows[:2]]
    w.signals._signal_check_state[w.name] = {"turns_since": 1, "last_check_ts": None}
    commit = AsyncMock(return_value=True)
    monkeypatch.setattr(w.signals, "_commit_fact_judgments", commit)
    if unsaved == "facts":
        w.user_pass.side_effect = OSError("disk full")
    else:
        w.user_pass.return_value = ([], [{"source_fact_id": "f"}], ["f"])
        commit.return_value = False
    await w.tick()
    # However long the pause, the next try starts where this one did.
    kept = datetime.fromisoformat(w.signals._signal_check_state[w.name]["last_check_ts"])
    assert kept < said
    w.user_pass.reset_mock(side_effect=True)
    commit.return_value = True
    clock.minute = 2
    await w.tick()
    assert w.lines(w.user_pass) == [0]


@pytest.mark.asyncio
async def test_a_version_that_arrives_during_the_model_call_is_not_an_unsaved_answer(backlog):
    """Until it is applied the rounds stop before the model anyway; afterwards nothing should wait."""
    from datetime import timedelta

    w = backlog
    w.rows[:] = w.rows[:3]
    w.signals._signal_check_state[w.name] = {
        "turns_since": 2, "last_check_ts": (w.start - timedelta(minutes=1)).isoformat()}
    w.user_pass.side_effect = w.waiting
    await w.tick()
    w.user_pass.reset_mock(side_effect=True)
    await w.tick()
    assert w.lines(w.user_pass) == [0, 2]


@pytest.mark.asyncio
@pytest.mark.parametrize("powerful, during", [(True, "Other"), (False, "Other"), (False, "Neko")])
async def test_a_character_deleted_during_a_model_call_gets_no_directory_again(backlog, runtime, tmp_path, powerful, during):
    import shutil

    w = backlog
    w.powerful.return_value = powerful
    roster = runtime._config_manager.aload_characters
    roster.return_value = {"猫娘": {w.name: {}, "Other": {}}}
    for name in (w.name, "Other"):
        await w.kept.put_off(name, w.start)
    assert (tmp_path / "Other").is_dir()

    async def read(*args, **_kwargs):
        if during in args:
            roster.return_value = {"猫娘": {w.name: {}}}
            shutil.rmtree(tmp_path / "Other", ignore_errors=True)
        return ([], [], []) if powerful else []

    (w.user_pass if powerful else w.off_pass).side_effect = read
    await w.tick()
    assert roster.return_value == {"猫娘": {w.name: {}}}
    assert not (tmp_path / "Other").exists()
    # The one still there got on.
    assert await w.unread_since() > w.start
    # Nor does a start that would be new, from a turn or a pass that ends only now.
    with pytest.raises(RuntimeError):
        await w.kept.put_off("Other", w.start)
    with pytest.raises(RuntimeError):
        await w.kept.read_up_to("Other", w.start, more=True, seen=None, own=(w.start, w.start))
    assert not (tmp_path / "Other").exists()


@pytest.mark.asyncio
async def test_a_page_the_model_cannot_read_does_not_block_the_catch_up_with_strong_memory_off(backlog):
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from memory.facts import FactExtractionFailed

    w = backlog
    w.powerful.return_value = False
    await w.kept.put_off(w.name, w.start)

    async def model(messages, *_args, **_kwargs):
        if messages[0].content == "line 0":
            raise FactExtractionFailed("unreadable")
        return []

    w.off_pass.side_effect = model
    # Failures counted on another page, since read with strong memory on, are not this page's.
    w.signals._signal_check_state[w.name] = {
        "turns_since": 0, "catch_up_failures": (w.rows[-1][0], MEMORY_LIVENESS_MAX_ATTEMPTS - 1)}
    for _ in range(MEMORY_LIVENESS_MAX_ATTEMPTS + 5):
        await w.tick()
    read = w.lines(w.off_pass)
    assert read.count(0) == MEMORY_LIVENESS_MAX_ATTEMPTS
    assert [line for line in read if line > 2] == [4, 6, 8, 10]
    assert await w.unread_since() is None


@pytest.mark.asyncio
async def test_pending_settlement_queues_index_and_signals_if_engine_unavailable(
    tmp_path, runtime, monkeypatch, cache_outbox,
):
    from app import memory_server
    from memory.outbox import OP_POST_TURN_SIGNALS, OP_REPAIR_CACHE_INDEX
    from memory.timeindex import TimeIndexedMemory
    from utils import recent_file

    name = "Neko"
    manager = _make_manager(tmp_path)
    index = TimeIndexedMemory(manager)
    monkeypatch.setattr(index, "_assert_timeindex_writable", MagicMock())
    monkeypatch.setattr(index, "_resolve_expected_db_path", lambda *a, **kw: str(tmp_path / "index.db"))
    connect = MagicMock(side_effect=OSError("cannot initialize database"))
    monkeypatch.setattr("memory.timeindex.create_engine", connect)
    # Leave both real entries pending, as if the process stopped before delivery.
    enqueue = memory_server.post_turn._spawn_outbox_post_turn_signals
    monkeypatch.setattr("memory.directive_extraction.snapshot_directive_context", lambda *_: [])
    monkeypatch.setattr(memory_server.outbox_infra, "_spawn_outbox_op", lambda _, _id, op: op.close())
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "accepted once"}]),
        summary_in_background=True,
    )
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        runtime.time_manager = index
        memory_server.post_turn._spawn_outbox_post_turn_signals.side_effect = enqueue
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("busy")))
            reply = await memory_server.process_conversation(request, name)
        connect.assert_called_once()
        assert reply == {"status": "pending", "pending_steps": ["recent", "time_index"]}
        await manager.update_history([HumanMessage("later")], name, compress=False)
        assert [m.content for m in _read_recent(manager)[5:]] == ["accepted once", "later"]
        ops = await cache_outbox.apending_ops(name)
        assert [op["type"] for op in ops] == [OP_REPAIR_CACHE_INDEX, OP_POST_TURN_SIGNALS]
        for op in ops:
            assert [m.content for m in messages_from_dict(op["payload"]["messages"])] == ["accepted once"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["process_conversation", "process_conversation_for_renew", "settle_conversation"])
@pytest.mark.parametrize("disk_fails", [False, True])
async def test_index_failure_does_not_discard_settlement(
    tmp_path, runtime, monkeypatch, endpoint, disk_fails, cache_outbox,
):
    from datetime import datetime

    from sqlalchemy.exc import OperationalError

    from app import memory_server
    from app.memory_server import outbox_infra, post_turn
    from memory.outbox import OP_REPAIR_CACHE_INDEX
    from memory.timeindex import TimeIndexUnavailableError
    from utils import recent_file

    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 20
    repair_locks = []
    append = cache_outbox.aappend_pending

    async def track_append(*args):
        repair_locks.append(runtime._get_settle_lock(name).locked())
        return await append(*args)

    monkeypatch.setattr(cache_outbox, "aappend_pending", track_append)
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "tail"}]),
        summary_in_background=True, boundary_id="index-failed", language="zh-TW", render_language="ja",
    )
    monkeypatch.setattr(memory_server.locale_state, "allocate_character_prompt_locale_order", lambda _: 314)
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        stored = runtime.time_manager.astore_conversation_strict
        stored.side_effect = OperationalError("INSERT", {}, OSError("database is locked"))
        runtime.time_manager.ahas_conversation = AsyncMock(side_effect=OSError("index unavailable"))
        spawn = memory_server.post_turn._spawn_outbox_post_turn_signals
        at_enqueue = []

        def observe_enqueue(*_args, **_kwargs):
            at_enqueue.append((stored.await_count, runtime._get_settle_lock(name).locked()))

        spawn.side_effect = observe_enqueue
        with monkeypatch.context() as fault:
            if disk_fails:
                fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("disk")))
            reply = await getattr(memory_server, endpoint)(request, name)
        steps = ["recent", "time_index"] if disk_fails else ["time_index"]
        assert reply == {"status": "pending", "pending_steps": steps}
        assert repair_locks == [True]
        assert at_enqueue == [(1, False)]
        spawn.assert_awaited_once_with(
            name, stored.await_args.args[1], language="zh-TW", render_language="ja", locale_admission_order=314,
        )
        memory_server.review.maybe_spawn_review.assert_not_awaited()
        if not disk_fails:
            assert _read_recent(manager, name)[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "index-failed"
        await asyncio.gather(*tuple(post_turn._character_post_turn_tasks.get(name, ())))
        [op] = await cache_outbox.apending_ops(name)
        assert op["type"] == OP_REPAIR_CACHE_INDEX
        uid, messages, character = stored.await_args.args
        assert op["payload"]["uid"] == uid
        assert op["payload"]["messages"] == messages_to_dict(messages)
        assert not await outbox_infra._cache_index_ready(name)
        await asyncio.gather(*tuple(post_turn._character_post_turn_tasks.get(name, ())))
        assert stored.await_count == 1

        # A successful probe doesn't guarantee the engine is still writable.
        runtime.time_manager.ahas_conversation = AsyncMock(return_value=False)
        ordinary = runtime.time_manager.astore_conversation
        ordinary.return_value = False
        stored.side_effect = [TimeIndexUnavailableError("engine unavailable"), None]
        timestamp = datetime.fromtimestamp(op["payload"]["turn_at"])
        await asyncio.gather(*await outbox_infra._replay_pending_outbox_for(name))
        [pending] = await cache_outbox.apending_ops(name)
        assert pending["op_id"] == op["op_id"]
        assert pending["_attempt_count"] == 0
        runtime.time_manager.ahas_conversation.assert_awaited_once_with(uid, name)
        assert stored.await_count == 2
        stored.assert_awaited_with(uid, messages, character, timestamp=timestamp)
        ordinary.assert_not_awaited()

        ordinary.return_value = True
        await asyncio.gather(*await outbox_infra._replay_pending_outbox_for(name))
        assert stored.await_count == 3
        stored.assert_awaited_with(uid, messages, character, timestamp=timestamp)
        ordinary.assert_not_awaited()
        assert await outbox_infra._cache_index_ready(name)
        assert not await cache_outbox.apending_ops(name)
        later = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "later"}]))
        assert await memory_server.cache_conversation(later, name) == {"status": "cached", "count": 1}
        assert [call.args[1][0].content for call in spawn.await_args_list] == ["tail", "later"]
        assert [m.content for m in _read_recent(manager, name)][5:] == ["tail", "later"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["process_conversation", "process_conversation_for_renew", "settle_conversation"])
async def test_pending_settlement_indexes_and_enqueues_each_turn_once(tmp_path, runtime, monkeypatch, endpoint):
    from app import memory_server
    from utils import recent_file

    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "saved on retry"}]),
        summary_in_background=True, boundary_id="pending", language="zh-TW", render_language="ja",
    )
    monkeypatch.setattr(memory_server.locale_state, "allocate_character_prompt_locale_order", lambda _: 314)
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        stored = runtime.time_manager.astore_conversation_strict
        cached = runtime.time_manager.astore_conversation
        spawn = memory_server.post_turn._spawn_outbox_post_turn_signals
        at_enqueue = []

        def observe_enqueue(*_args, **_kwargs):
            at_enqueue.append((stored.await_count, cached.await_count, runtime._get_settle_lock(name).locked()))

        spawn.side_effect = observe_enqueue
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("disk")))
            reply = await getattr(memory_server, endpoint)(request, name)
        assert reply == {"status": "pending", "pending_steps": ["recent"]}
        stored.assert_awaited_once()
        assert stored.await_args.args[1][0].content == "saved on retry"
        spawn.assert_awaited_once_with(
            name, stored.await_args.args[1], language="zh-TW", render_language="ja", locale_admission_order=314,
        )
        memory_server.review.maybe_spawn_review.assert_not_awaited()

        later = memory_server.HistoryRequest(input_history=json.dumps([{"role": "user", "content": "later"}]))
        assert await memory_server.cache_conversation(later, name) == {"status": "cached", "count": 1}
        assert [m.content for m in _read_recent(manager, name)][5:] == ["saved on retry", "later"]
        assert at_enqueue == [(1, 0, False), (1, 1, False)]
        assert [m.content for m in spawn.await_args.args[1]] == ["later"]
        assert [m.content for m in cached.await_args.args[1]] == ["later"]


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["process_conversation", "process_conversation_for_renew", "settle_conversation"])
@pytest.mark.parametrize("error", ["RecentFileDeletedError", "RecentFileLockTimeout"])
async def test_rejected_settlement_skips_index_and_outbox(runtime, endpoint, error):
    from app import memory_server
    from utils import recent_file

    request = memory_server.HistoryRequest(
        input_history=json.dumps([{"role": "user", "content": "rejected"}]), summary_in_background=True,
    )
    rejected = AsyncMock(side_effect=getattr(recent_file, error)("not admitted"))
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, rejected):
            stack.enter_context(p)
        reply = await getattr(memory_server, endpoint)(request, "测试角色")
        assert reply == {"status": "error", "message": "not admitted"}
        runtime.time_manager.astore_conversation.assert_not_awaited()
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()
        memory_server.review.maybe_spawn_review.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("readable", [True, False])
async def test_empty_settle_cannot_claim_pending_without_a_batch(tmp_path, runtime, monkeypatch, readable):
    from app import memory_server
    from utils import recent_file

    manager = _make_manager(tmp_path)
    manager.compress_threshold = 20
    await manager.update_history([HumanMessage("cached")], "Neko", compress=False)
    request = memory_server.HistoryRequest(input_history="[]", summary_in_background=True)
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        write = MagicMock(side_effect=OSError("disk busy"))
        monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", write)
        if not readable:
            monkeypatch.setattr(recent_file, "read_recent_text_unlocked", MagicMock(side_effect=OSError("busy")))
        result = await memory_server.settle_conversation(request, "Neko")
        assert result["status"] == ("settled" if readable else "error")
        write.assert_not_called()
        assert _read_recent(manager)[-1].content == "cached"
        pending = recent_file.get_recent_pending(tmp_path / "recent.json")
        assert not pending and not pending.replaces_boundary
        assert memory_server.review.maybe_spawn_review.await_count == int(readable)
        runtime.time_manager.astore_conversation.assert_not_awaited()
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read_recent_text_unlocked", "write_recent_payload_unlocked"])
@pytest.mark.parametrize("endpoint", ["process_conversation", "process_conversation_for_renew", "cache_conversation"])
async def test_pending_overflow_rejects_the_whole_batch_and_keeps_prior_turns(
    tmp_path, runtime, monkeypatch, endpoint, failure,
):
    from app import memory_server
    from memory.recent import RECENT_PENDING_MAX_ITEMS
    from utils import recent_file

    manager = _make_manager(tmp_path)
    path = tmp_path / "recent.json"
    original = path.read_bytes()
    turns = [{"role": "user", "content": f"turn {i}"} for i in range(RECENT_PENDING_MAX_ITEMS + 2)]
    request = memory_server.HistoryRequest(
        input_history=json.dumps(turns), summary_in_background=True, boundary_id="rejected",
    )
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, failure, MagicMock(side_effect=OSError("busy")))
            await manager.update_history([HumanMessage("retained")], "Neko", compress=False, boundary_id="prior")
            reply = await getattr(memory_server, endpoint)(request, "Neko")
        assert reply["status"] == "error"
        assert reply["error_code"] == "recent_pending_full"
        assert path.read_bytes() == original
        pending = recent_file.get_recent_pending(path)
        assert [m.content for m in pending] == ["retained"]
        assert pending[0].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "prior"
        runtime.time_manager.astore_conversation.assert_not_awaited()
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()
        # Only the in-memory fallback is capped. A normal retry can write the entire batch.
        monkeypatch.setattr(memory_server.review, "_on_compress_done", AsyncMock())
        retry = await getattr(memory_server, endpoint)(request, "Neko")
        assert retry["status"] == ("cached" if endpoint == "cache_conversation" else "processed")
        _assert_indexed_once(runtime.time_manager, endpoint)
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        assert not recent_file.get_recent_pending(path)
        assert [m.content for m in _read_recent(manager)[5:]] == ["retained", *(t["content"] for t in turns)]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["read_recent_text_unlocked", "write_recent_payload_unlocked"])
@pytest.mark.parametrize("delta", [True, False])
async def test_failed_settlement_replays_boundary_before_later_cache_writes(tmp_path, monkeypatch, delta, failure):
    from app.memory_server.routes import _recent_history_until
    from tests.unit.test_recent_file_lock import _make_manager as reopen
    from utils import recent_file

    name = "Neko"
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    manager = _make_manager(tmp_path, name)
    await manager.update_history([], name, compress=False, boundary_id="old")
    tail = [HumanMessage("last settled")] if delta else []
    expected = [*_read_recent(manager, name), *tail]
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, failure, MagicMock(side_effect=OSError("disk busy")))
        with pytest.raises(OSError, match="Recent history could not be persisted"):
            await manager.update_history(tail, name, defer_summary=True, boundary_id="new")
        await manager.update_history([HumanMessage("cached once")], name, compress=False)
    fresh, _, _ = reopen(tmp_path, name)
    visible = await fresh.aget_recent_history(name)
    await fresh.update_history([AIMessage("cached twice")], name, compress=False)
    saved = _read_recent(fresh, name)
    assert [m.content for m in saved] == [m.content for m in expected] + ["cached once", "cached twice"]
    for history in (saved, visible):
        assert [m.metadata[key] for m in history if key in m.metadata] == ["new"]
        assert [m.content for m in _recent_history_until(history, "new", name)] == [m.content for m in expected]
    if tail:
        assert key not in tail[0].metadata


@pytest.mark.asyncio
async def test_pending_disk_boundary_survives_sync_assigning_message_ids(tmp_path, monkeypatch):
    from memory.recent_sync import RecentMemoryAdapter
    from utils import recent_file

    manager = _make_manager(tmp_path)
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("disk busy")))
        with pytest.raises(OSError):
            await manager.update_history([], "Neko", defer_summary=True, boundary_id="sync")
        await manager.update_history([HumanMessage("cached once")], "Neko", compress=False)
    path = tmp_path / "recent.json"
    pending = recent_file.get_recent_pending(path)
    assert pending.disk_boundary_id == "sync"
    assert [m.content for m in pending] == ["cached once"]
    adapter = RecentMemoryAdapter(manager._config_manager)
    monkeypatch.setattr(adapter, "path", lambda _: path)
    monkeypatch.setattr("memory.recent_sync.assert_cloudsave_writable", lambda *a, **kw: None)
    adapter.read("Neko")
    synced = _read_recent(manager)
    assert [m.content for m in synced[5:]] == ["cached once"]
    assert synced[4].metadata.get(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY) == "sync"
    remaining = recent_file.get_recent_pending(path)
    assert not remaining and remaining.disk_boundary_id is None
    await manager.update_history([HumanMessage("cached twice")], "Neko", compress=False)
    saved = _read_recent(manager)
    assert [m.content for m in saved[5:]] == ["cached once", "cached twice"]
    assert saved[4].metadata.get(recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY) == "sync"


@pytest.mark.asyncio
async def test_deferred_summary_requires_a_persisted_snapshot(tmp_path, monkeypatch):
    from utils import recent_file

    manager = _make_manager(tmp_path)
    done = AsyncMock()

    def disk_failure(*_args):
        raise OSError("simulated write failure")

    monkeypatch.setattr(recent_file, "write_recent_payload_unlocked", disk_failure)
    with pytest.raises(OSError, match="Recent history could not be persisted"):
        await manager.update_history(
            [HumanMessage("saved on retry")], "Neko", defer_summary=True, on_compress_done=done,
        )
    done.assert_not_awaited()
    assert "saved on retry" not in [m.content for m in _read_recent(manager)]


@pytest.mark.asyncio
async def test_recent_boundary_replaces_prior_marker_and_preserves_non_dialogue(tmp_path):
    from app.memory_server.routes import _recent_history_until
    from memory.message_sources import GAME_ARCHIVE_TAIL_SOURCE, THEATER_MEMORY_SOURCE
    from utils.recent_file import RECENT_IDEMPOTENCY_META_KEY, RECENT_SUMMARY_BOUNDARY_META_KEY

    manager = _make_manager(tmp_path)
    boundary_key = RECENT_SUMMARY_BOUNDARY_META_KEY
    await manager.update_history([], "Neko", compress=False, boundary_id="old")
    await manager.update_history([
        HumanMessage("boundary turn", metadata={boundary_key: "forged"}),
        AIMessage("theater note", metadata={"source": THEATER_MEMORY_SOURCE}),
    ], "Neko", compress=False, boundary_id="current")
    await manager.update_history([
        AIMessage("next turn", metadata={boundary_key: "current"}),
        AIMessage("game note", metadata={"source": GAME_ARCHIVE_TAIL_SOURCE}),
    ], "Neko", compress=False)
    diary = AIMessage("visit note", metadata={RECENT_IDEMPOTENCY_META_KEY: "visit-debrief:" + "a" * 22})
    await manager.append_keyed([diary], "Neko", diary.metadata[RECENT_IDEMPOTENCY_META_KEY])

    history = _read_recent(manager)
    assert [m.content for m in history if boundary_key in m.metadata] == ["boundary turn"]
    result = _recent_history_until(history, "current", "Neko")
    assert [m.content for m in result[-4:]] == ["boundary turn", "theater note", "game note", "visit note"]
    from memory.recent import RecentSummaryBoundaryLostError
    with pytest.raises(RecentSummaryBoundaryLostError):
        _recent_history_until(history, "old", "Neko")
    with pytest.raises(RecentSummaryBoundaryLostError):
        _recent_history_until(history + history, "current", "Neko")


@pytest.mark.asyncio
@pytest.mark.parametrize("cached", [False, True], ids=["renew", "settle"])
@pytest.mark.parametrize("later_cache", [False, True], ids=["retry-on-read", "already-flushed"])
@pytest.mark.parametrize("step", ["recent", "summary"])
async def test_hot_dialog_repairs_the_accepted_boundary_once(tmp_path, runtime, monkeypatch, cached, later_cache, step):
    from app import memory_server
    from app.memory_server import routes, review
    from utils import recent_file
    from utils.language_utils import get_global_language_full

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    if cached:
        await manager.update_history([HumanMessage("settled")], name, compress=False)
    request = routes.HistoryRequest(
        input_history="[]" if cached else json.dumps([{"role": "user", "content": "settled"}]),
        summary_in_background=True, boundary_id="retry", language="ja",
    )
    send = routes.settle_conversation if cached else routes.process_conversation_for_renew
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    read = AsyncMock(return_value="ready")
    monkeypatch.setattr(routes, "_new_dialog", read)
    calls = []

    async def register(character, snapshot, ok, detailed, generation):
        calls.append(([m.content for m in snapshot], get_global_language_full(), detailed))

        async def finish():
            async with runtime._get_settle_lock(character):
                read.assert_not_awaited()

        review.compress_backup_tasks[character] = asyncio.create_task(finish())

    monkeypatch.setattr(review, "_on_compress_done", register)
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        runtime.recent_history_manager = manager
        with monkeypatch.context() as fault:
            if step == "recent":
                fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("busy")))
            else:
                fault.setattr(review, "_on_compress_done", AsyncMock(side_effect=OSError("busy")))
            assert await send(request, name) == {"status": "pending", "pending_steps": [step]}
            assert not calls
            blocked = await routes.new_dialog(name, wait_summary=True, until="retry")
            read.assert_not_awaited()
            assert blocked.status_code == 503

        if later_cache:
            await manager.update_history([HumanMessage("later")], name, compress=False)
        readers = asyncio.gather(*(routes.new_dialog(name, wait_summary=True, until="retry") for _ in range(2)))
        assert await asyncio.wait_for(readers, 2) == ["ready", "ready"]
        assert review.compress_backup_tasks[name].result() is None
        assert await routes.new_dialog(name, wait_summary=True, until="retry") == "ready"
        assert calls == [(["old user 0", "old ai 1", "old user 2"], "ja", True)]
        saved = _read_recent(manager, name)
        assert [m.content for m in saved[5:]] == ["settled"] + (["later"] if later_cache else [])
        key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
        assert [m.content for m in saved if m.metadata.get(key) == "retry"] == ["settled"]
        assert runtime.time_manager.astore_conversation_strict.await_count == int(not cached)
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("loss", ["replacement", "hard-cap"])
async def test_hot_summary_retry_does_not_capture_a_replacement_tail(tmp_path, runtime, monkeypatch, loss):
    from app.memory_server import routes, review
    from utils import recent_file

    manager = _make_manager(tmp_path)
    manager.compress_threshold = 3
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(review, "_on_compress_done", AsyncMock())
    monkeypatch.setattr(review, "maybe_spawn_review", AsyncMock())
    read = AsyncMock(return_value="ready")
    monkeypatch.setattr(routes, "_new_dialog", read)
    request = routes.HistoryRequest(input_history="[]", summary_in_background=True, boundary_id="lost")
    with monkeypatch.context() as fault:
        fault.setattr(recent_file, "write_recent_payload_unlocked", MagicMock(side_effect=OSError("busy")))
        reply = await routes._record_settlement(
            request, "Neko", "uid", [], endpoint="settle", locale_admission_order=None,
        )
        assert reply["pending_steps"] == ["recent"]
    path = manager.log_file_path["Neko"]
    key = recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY
    if loss == "hard-cap":
        # A later cache persists the accepted marker before a failed summary
        # trims the old prefix. A temporary read error must not retire it.
        await manager.update_history([HumanMessage(f"later {i}") for i in range(5)], "Neko", compress=False)
        assert _read_recent(manager)[4].metadata[key] == "lost"
        with monkeypatch.context() as fault:
            fault.setattr(recent_file, "read_recent_text_unlocked", MagicMock(side_effect=OSError("busy")))
            blocked = await routes.new_dialog("Neko", wait_summary=True, until="lost")
            assert blocked.status_code == 503
        monkeypatch.setattr("memory.recent.RECENT_HARD_CAP_TOKENS", 1)
        monkeypatch.setattr("utils.tokenize.count_tokens", lambda _: 1)
        await manager.enforce_hard_cap("Neko")
        assert [m.content for m in _read_recent(manager)] == [f"later {i}" for i in range(1, 5)]
    else:
        with recent_file.recent_file_access(path) as locked:
            recent_file.write_recent_payload_unlocked(locked, messages_to_dict([HumanMessage("replaced")]))
    saved = _read_recent(manager)
    readers = await asyncio.gather(*(routes.new_dialog("Neko", wait_summary=True, until="lost") for _ in range(2)))
    for response in [*readers, await routes.new_dialog("Neko", wait_summary=True, until="lost")]:
        assert response.status_code == 410
        assert json.loads(response.body) == {"error_code": "summary_boundary_lost", "boundary_id": "lost"}
    read.assert_not_awaited()
    review._on_compress_done.assert_not_awaited()
    assert _read_recent(manager) == saved and all(key not in m.metadata for m in saved)
    with recent_file.recent_file_access(path) as locked:
        assert recent_file.get_recent_pending_unlocked(locked).disk_boundary_id is None
    assert await routes.new_dialog("Neko", until="lost") == "ready"
    assert "Neko" in routes._pending_hot_summaries
    if loss == "hard-cap":
        fresh = routes.HistoryRequest(input_history="[]", summary_in_background=True, boundary_id="fresh")
        assert await routes._record_settlement(
            fresh, "Neko", "uid", [], endpoint="settle", locale_admission_order=None,
        ) == {"status": "settled"}
        assert _read_recent(manager)[-1].metadata[key] == "fresh"
        assert await routes.new_dialog("Neko", wait_summary=True, until="fresh") == "ready"
    else:
        routes._replace_locale_identity("Neko")
    assert "Neko" not in routes._pending_hot_summaries


@pytest.mark.asyncio
@pytest.mark.parametrize("retirement", ["deleted", "already-reused", "reused", "new-settlement"])
async def test_hot_summary_loses_only_the_retired_boundary(tmp_path, runtime, monkeypatch, retirement):
    from app.memory_server import routes
    from utils import recent_file

    name = "Neko"
    (tmp_path / name).mkdir()
    manager = _make_manager(tmp_path / name)
    path = manager.log_file_path[name]
    saved = _read_recent(manager)
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime, "_config_manager", SimpleNamespace(memory_dir=tmp_path))
    monkeypatch.setattr(routes, "_published_locale_identities", {})
    monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="unsafe"))
    monkeypatch.setattr(recent_file, "_DELETED", set())
    monkeypatch.setattr(recent_file, "_GENERATIONS", {})
    pending = routes._PendingHotSummary("old", "en", True, routes._locale_identity(name))
    monkeypatch.setattr(routes, "_pending_hot_summaries", {name: pending})
    load = manager._config_manager.aget_character_data

    async def retire_after_admission():
        # The operation has captured the generation but has not taken the file lock yet.
        if retirement == "deleted":
            recent_file.mark_recent_deleted([path])
        else:
            recent_file.activate_recent_paths([path])
            if retirement == "new-settlement":
                routes._replace_locale_identity(name)
                routes._pending_hot_summaries[name] = pending._replace(
                    boundary_id="fresh", identity=routes._locale_identity(name),
                )
        return await load()

    manager._config_manager.aget_character_data = AsyncMock(side_effect=retire_after_admission)
    if retirement == "already-reused":
        recent_file.activate_recent_paths([path])
    async with runtime._get_settle_lock(name):
        readers = asyncio.gather(*(routes.new_dialog(name, wait_summary=True, until="old") for _ in range(2)))
        await asyncio.sleep(0)  # Both readers captured the original settlement.
    for response in await asyncio.wait_for(readers, 2):
        assert response.status_code == 410
        assert json.loads(response.body) == {"error_code": "summary_boundary_lost", "boundary_id": "old"}
    if retirement == "new-settlement":
        current = routes._pending_hot_summaries[name]
        assert current.boundary_id == "fresh" and not current.lost
        # If the first 410 was lost, the same read must not be allowed
        # through to the replacement character even after publication.
        again = await routes.new_dialog(name, wait_summary=True, until="old")
        assert again.status_code == 410
        assert json.loads(again.body) == {"error_code": "summary_boundary_lost", "boundary_id": "old"}
        assert routes._pending_hot_summaries[name] is current
    else:
        assert routes._pending_hot_summaries[name].lost
    assert manager._config_manager.aget_character_data.await_count == int(retirement != "already-reused")
    routes._new_dialog.assert_not_awaited()
    assert _read_recent(manager) == saved


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint, restored", [
    pytest.param("settle", [], id="empty"),
    pytest.param("settle", ["replacement"], id="replacement"),
    pytest.param("renew", ["prior"], id="pending-turn"),
])
async def test_initial_boundary_preserves_malformed_history(tmp_path, runtime, monkeypatch, endpoint, restored):
    from app import memory_server
    from app.memory_server import routes
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    name = "测试角色"
    manager = _make_manager(tmp_path, name)
    path = tmp_path / "recent.json"
    path.write_text("{broken", encoding="utf-8")
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="ready"))
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    tail = [] if endpoint == "settle" else [{"role": "user", "content": "accepted"}]
    payload = {"input_history": json.dumps(tail), "summary_in_background": True, "boundary_id": "saved"}
    params = {"wait_summary": "true", "until": "saved"}
    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        runtime.recent_history_manager = manager
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1",
        ))
        result = await client.post(f"/{endpoint}/{name}", json=payload)
        assert result.json() == {"status": "pending", "pending_steps": ["recent"]}
        assert path.read_text(encoding="utf-8") == "{broken"
        # Ordinary readers and later cache appends must leave a pending boundary intact.
        await manager.aget_recent_history(name)
        await manager.update_history([HumanMessage("later")], name, compress=False)
        blocked = await client.get(f"/new_dialog/{name}", params=params)
        assert blocked.status_code == 503
        assert path.read_text(encoding="utf-8") == "{broken"
        routes._new_dialog.assert_not_awaited()

        path.write_text(json.dumps(messages_to_dict([HumanMessage(text) for text in restored])), encoding="utf-8")
        response = await client.get(f"/new_dialog/{name}", params=params)
        saved = _read_recent(manager, name)
        marked = [m.content for m in saved if m.metadata.get(RECENT_SUMMARY_BOUNDARY_META_KEY) == "saved"]
        if endpoint == "renew":
            assert response.json() == "ready"
            assert marked == ["accepted"]
            runtime.time_manager.astore_conversation_strict.assert_awaited_once()
        else:
            assert response.status_code == 410
            assert not marked
        assert [m.content for m in saved] == restored + marked + ["later"]


@pytest.mark.asyncio
async def test_hot_dialog_needs_readable_history_to_confirm_boundary_loss(tmp_path, runtime, monkeypatch):
    from app.memory_server import long_term_sync, routes

    manager = _make_manager(tmp_path)
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime._config_manager, "aload_characters", AsyncMock(return_value={"猫娘": {"Neko": {}}}))
    monkeypatch.setattr(runtime._config_manager, "aget_character_data", manager._config_manager.aget_character_data)
    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr(
        "memory.introspection.arender_injected_memory",
        AsyncMock(return_value=SimpleNamespace(pinned_prefix="", persona="profile")),
    )
    path = tmp_path / "recent.json"
    path.write_text("{broken", encoding="utf-8")
    response = await routes.new_dialog("Neko", wait_summary=True, until="saved")
    assert response.status_code == 503
    assert path.read_text(encoding="utf-8") == "{broken"
    path.write_text("[]", encoding="utf-8")
    await manager.update_history([], "Neko", defer_summary=True, boundary_id="saved")
    response = await routes.new_dialog("Neko", wait_summary=True, until="saved")
    assert response.status_code == 410
    assert json.loads(response.body) == {"error_code": "summary_boundary_lost", "boundary_id": "saved"}


@pytest.mark.asyncio
@pytest.mark.parametrize("content", [None, "seed-only", "{", "[]", "{}", '{"猫娘": null}'])
async def test_hot_dialog_cannot_treat_unavailable_roster_as_empty_context(runtime, monkeypatch, tmp_path, content):
    from copy import copy

    from app.memory_server import long_term_sync

    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    config = copy(runtime._config_manager)
    config.config_dir = tmp_path
    config.project_config_dir = tmp_path / "project"
    config.get_default_characters = lambda: {"猫娘": {}}
    monkeypatch.setattr(runtime, "_config_manager", config)
    roster = config.get_runtime_config_path("characters.json")
    if content == "seed-only":
        config.project_config_dir.mkdir()
        (config.project_config_dir / roster.name).write_text('{"猫娘": {}}', encoding="utf-8")
    elif content is not None:
        roster.write_text(content, encoding="utf-8")

    url = "/new_dialog/Retired"
    params = {"wait_summary": "true", "until": "previous"}
    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1") as client:
        response = await client.get(url, params=params)
        assert response.status_code == 503
        assert response.json() == {"status": "pending", "pending_steps": ["summary"]}
        cold = await client.get(url)
        assert cold.status_code == 200 and cold.content == b""

        # Only a restored runtime roster can confirm that the character was removed.
        roster.write_text('{"猫娘": {}}', encoding="utf-8")
        response = await client.get(url, params=params)
        assert response.status_code == 410
        assert response.json() == {"error_code": "summary_boundary_lost", "boundary_id": "previous"}


async def _hot_dialog_reader(tmp_path, runtime, monkeypatch):
    from app.memory_server import routes

    name = "Neko"
    manager = _make_manager(tmp_path, name)
    await manager.update_history([AIMessage("accepted")], name, compress=False, boundary_id="saved")
    await manager.update_history([AIMessage("later-turn")], name, compress=False)
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(runtime._config_manager, "aload_characters", AsyncMock(return_value={"猫娘": {name: {}}}))
    monkeypatch.setattr(runtime._config_manager, "aget_character_data", manager._config_manager.aget_character_data)
    monkeypatch.setattr(runtime, "user_profile_store", None)
    monkeypatch.setattr(routes, "_pending_hot_summaries", {})
    monkeypatch.setattr(runtime, "time_manager", SimpleNamespace(aget_last_conversation_time=AsyncMock(return_value=None)))
    monkeypatch.setattr(routes, "_arender_behavior_notes", AsyncMock(return_value=""))
    render = AsyncMock(return_value=SimpleNamespace(pinned_prefix="", persona="profile"))
    monkeypatch.setattr("memory.introspection.arender_injected_memory", render)
    return manager, render


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["lock", "elapsed"])
async def test_hot_dialog_final_lock_shares_the_summary_deadline(tmp_path, runtime, monkeypatch, blocked):
    from app.memory_server import long_term_sync, review, routes

    name = "Neko"
    _, render = await _hot_dialog_reader(tmp_path, runtime, monkeypatch)
    monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 0.05)
    lock = runtime._get_settle_lock(name)

    async def after_summary(_):
        # Another writer may enter while the reader is loading its roster.
        if blocked == "lock":
            await lock.acquire()
        else:
            await asyncio.sleep(0.08)

    monkeypatch.setattr(long_term_sync, "consume_for_name", after_summary)
    try:
        result = await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="saved"), 1)
        assert result.status_code == 503
        assert json.loads(result.body) == {"status": "pending", "pending_steps": ["summary"]}
        assert lock.locked() == (blocked == "lock")
        render.assert_not_awaited()
    finally:
        if lock.locked():
            lock.release()
    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 2.0)
    result = await routes.new_dialog(name, wait_summary=True, until="saved")
    assert result.status_code == 200
    assert b"accepted" in result.body and b"later-turn" not in result.body
    assert not lock.locked()


@pytest.mark.asyncio
@pytest.mark.parametrize("until, expired", [("saved", False), (None, False), ("saved", True)])
async def test_hot_dialog_history_read_uses_remaining_budget(tmp_path, runtime, monkeypatch, until, expired):
    from app.memory_server import long_term_sync, review, routes
    from utils import recent_file

    name = "Neko"
    manager, render = await _hot_dialog_reader(tmp_path, runtime, monkeypatch)
    read = AsyncMock(wraps=manager.aget_recent_history)
    monkeypatch.setattr(manager, "aget_recent_history", read)
    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr("utils.stall_report.report_stall", MagicMock())
    monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 0.25)

    async def slow_render(*args, **kwargs):
        await asyncio.sleep(0.3 if expired else 0.05)
        return render.return_value

    render.side_effect = slow_render
    with recent_file.recent_file_lock(tmp_path / "recent.json"):
        response = await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until=until), 1.5)
        assert response.status_code == 503
        assert json.loads(response.body) == {"status": "pending", "pending_steps": ["summary"]}
        assert not runtime._get_settle_lock(name).locked()
    if expired:
        read.assert_not_awaited()
    else:
        read.assert_awaited_once()
        assert 0 < read.await_args.kwargs["lock_timeout"] < 0.22

    render.side_effect = None
    read.reset_mock()
    monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 2.0)
    response = await routes.new_dialog(name, wait_summary=True, until=until)
    assert response.status_code == 200
    assert b"accepted" in response.body and (b"later-turn" in response.body) == (until is None)
    read.assert_awaited_once()

    read.reset_mock()
    response = await routes.new_dialog(name)
    assert response.status_code == 200
    read.assert_awaited_once_with(name)


@pytest.mark.asyncio
@pytest.mark.parametrize("blocked", ["lock", "write"])
async def test_hot_summary_deadline_includes_settlement_recovery(runtime, monkeypatch, blocked):
    from app.memory_server import review, routes

    name = "Neko"
    pending = routes._PendingHotSummary("old", "en", True, routes._locale_identity(name))
    monkeypatch.setattr(routes, "_pending_hot_summaries", {name: pending})
    monkeypatch.setattr(routes, "_new_dialog", AsyncMock(return_value="ready"))
    monkeypatch.setattr(review, "_SUMMARY_READER_TIMEOUT_S", 0.05)
    lock = runtime._get_settle_lock(name)
    release = asyncio.Event()

    async def update(*args, **kwargs):
        # A dispatched recent-file mutation drains before giving up its lock.
        try:
            await release.wait()
        finally:
            await asyncio.wait_for(release.wait(), 2)

    manager = SimpleNamespace(update_history=AsyncMock(side_effect=update))
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    if blocked == "lock":
        await lock.acquire()
    try:
        response = await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="old"), 1)
        assert response.status_code == 503
        assert json.loads(response.body) == {"status": "pending", "pending_steps": ["summary"]}
        routes._new_dialog.assert_not_awaited()
        assert routes._pending_hot_summaries[name] is pending
        assert lock.locked()
        assert manager.update_history.await_count == int(blocked == "write")
    finally:
        release.set()
        if blocked == "lock":
            lock.release()
    assert await asyncio.wait_for(routes.new_dialog(name, wait_summary=True, until="old"), 1) == "ready"
    assert name not in routes._pending_hot_summaries
    assert manager.update_history.await_count == 1 + int(blocked == "write")
    assert all(c.args == ([], name) and c.kwargs["resume_boundary_id"] == "old"
               for c in manager.update_history.await_args_list)


@pytest.mark.asyncio
async def test_hot_new_dialog_waits_without_cancelling_shared_summary(runtime, monkeypatch):
    from app.memory_server import review, routes

    release = asyncio.Event()

    async def summary():
        await release.wait()
        async with runtime._get_settle_lock("Neko"):
            pass

    task = asyncio.create_task(summary())
    monkeypatch.setattr(review, "compress_backup_tasks", {"Neko": task})
    read = AsyncMock(return_value="context")
    monkeypatch.setattr(routes, "_new_dialog", read)
    waiting = asyncio.create_task(routes.new_dialog("Neko", wait_summary=True, until="renew-1"))
    try:
        await asyncio.sleep(0)
        read.assert_not_awaited()
        assert await routes.new_dialog("Neko") == "context"
        read.reset_mock()

        waiting.cancel()
        with pytest.raises(asyncio.CancelledError):
            await waiting
        assert not task.done()

        release.set()
        started = asyncio.get_running_loop().time()
        assert await asyncio.wait_for(
            routes.new_dialog("Neko", wait_summary=True, until="renew-1"), 1,
        ) == "context"
        assert task.done()
        deadline = read.await_args.kwargs["settle_deadline"]
        assert (
            started + review._SUMMARY_READER_TIMEOUT_S
            <= deadline
            <= asyncio.get_running_loop().time() + review._SUMMARY_READER_TIMEOUT_S
        )
        read.assert_awaited_once_with("Neko", None, None, until="renew-1", settle_deadline=deadline)
    finally:
        release.set()
        await asyncio.gather(waiting, task, return_exceptions=True)


@pytest.mark.asyncio
async def test_cold_start_new_dialog_is_not_blocked_by_background_summary_and_preemption_is_removed(
    tmp_path, runtime, monkeypatch,
):
    """Cold-start /new_dialog reads disk directly while background summary is hung,
    and neither /preempt_summary nor the legacy preemption state machine exists."""
    from app import memory_server
    from app.memory_server import long_term_sync, review, routes
    from main_logic.core import _shared as core_shared
    from main_logic.core.lifecycle import LifecycleMixin
    from memory.recent import CompressionSnapshot

    for removed_attr in (
        "_summary_preemption",
        "_preempting_summaries",
        "_preemptible_summaries",
        "_summary_preemption_waiters",
        "_summary_preemption_windows",
        "_summary_preemption_active",
        "_open_summary_preemption_window",
    ):
        assert not hasattr(runtime, removed_attr)
    assert not hasattr(routes, "PREEMPT_SUMMARY_WINDOW_S")
    assert not hasattr(routes, "preempt_summary")
    assert not hasattr(CompressedRecentHistoryManager, "_compress_unless_preempted")
    assert not hasattr(CompressedRecentHistoryManager, "_splice_compressed_locked")
    assert not hasattr(CompressionSnapshot, "merged_prefix")
    assert not hasattr(core_shared, "_PREEMPT_SUMMARY_TIMEOUT_S")
    assert not hasattr(LifecycleMixin, "_flush_memory_writes")

    name = "Neko"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    summary = _HangingSummary()
    manager.compress_history = summary
    manager.acommit_compression_experiences = AsyncMock()
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(review, "_clear_compress_backup_failure", AsyncMock())
    monkeypatch.setattr(memory_server.gates, "_maint_view", lambda _: {})
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    monkeypatch.setattr(long_term_sync, "consume_for_name", AsyncMock())
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(routes, "_arender_behavior_notes", AsyncMock(return_value=""))
    monkeypatch.setattr(
        "memory.introspection.arender_injected_memory",
        AsyncMock(return_value=SimpleNamespace(pinned_prefix="", persona="profile")),
    )

    async with AsyncExitStack() as stack:
        for p in _route_patches(memory_server, manager.update_history):
            stack.enter_context(p)
        runtime.recent_history_manager = manager
        runtime.time_manager.aget_last_conversation_time = AsyncMock(return_value=None)
        runtime._config_manager.aload_characters = AsyncMock(return_value={"猫娘": {name: {}}})
        runtime._config_manager.aget_character_data = AsyncMock(return_value=(
            "Master", None, None, None, manager.name_mapping.copy(), None, None, None, {},
        ))
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app), base_url="http://127.0.0.1",
        ))
        try:
            assert (await client.post(f"/preempt_summary/{name}")).status_code == 404
            settle_resp = await asyncio.wait_for(client.post(
                f"/settle/{name}",
                json={
                    "input_history": json.dumps([{"role": "user", "content": "fresh turn"}]),
                    "detailed": True,
                    "boundary_id": "b1",
                },
            ), 1)
            assert settle_resp.status_code == 200
            assert settle_resp.json() == {"status": "settled"}
            await asyncio.wait_for(summary.started.wait(), 1)
            backup = review.compress_backup_tasks[name]
            assert not backup.done()

            # Cold-start /new_dialog (wait_summary=False) returns immediately from disk
            # without blocking on or cancelling the running background summary worker.
            cold = await asyncio.wait_for(client.get(f"/new_dialog/{name}"), 1)
            assert cold.status_code == 200
            assert "fresh turn" in cold.text
            assert not backup.done()
            assert not summary.cancelled
        finally:
            backup = review.compress_backup_tasks.get(name)
            if backup is not None:
                backup.cancel()
                await asyncio.gather(backup, return_exceptions=True)


@pytest.mark.asyncio
async def test_idle_maint_compress_recent_history_queues_extended_prefix_on_inflight_worker(
    tmp_path, runtime, monkeypatch,
):
    """IdleMaint _compress_recent_history queues an extended prefix onto an
    in-flight background worker rather than silently dropping it."""
    from app.memory_server import evidence_loops, gates, locale_state, long_term_sync, review

    name = "Neko"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    calls: list[tuple[list[str], bool]] = []

    async def fake_compress(messages, _character, detailed):
        calls.append(([m.content for m in messages], bool(detailed)))
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
            return SystemMessage(content="first summary"), "first summary"
        return SystemMessage(content="extended detailed summary"), "extended detailed summary"

    manager.compress_history = fake_compress
    manager.acommit_compression_experiences = AsyncMock()
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(review, "_queued_summaries", {})
    monkeypatch.setattr(review, "_pending_backup_trims", {})
    monkeypatch.setattr(review, "_clear_compress_backup_failure", AsyncMock())
    monkeypatch.setattr(gates, "_maint_view", lambda _: {})
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    locale_path = tmp_path / "prompt_locale.json"
    monkeypatch.setattr(locale_state, "_locale_path", lambda _name: str(locale_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    locale_state.record_character_prompt_locale(name, "zh-CN")
    locale_state._locale_cache.clear()

    backup = None
    try:
        # Start an in-flight non-detailed background compression on the initial 5-message history.
        await manager.update_history(
            [], name, detailed=False,
            on_compress_done=review._on_compress_done,
        )
        await asyncio.wait_for(first_started.wait(), 1)
        backup = review.compress_backup_tasks[name]
        assert not backup.done()
        assert review._pending_backup_trims.get(name) is None

        # Append two more turns so the compressible prefix grows beyond what the worker started on.
        await manager.update_history(
            [HumanMessage(content="extra user"), AIMessage(content="extra ai")],
            name,
            compress=False,
        )

        # IdleMaint triggers compression while the worker is still running: it must queue the
        # extended detailed=True snapshot instead of dropping it.
        await evidence_loops._compress_recent_history(name)
        queued = review._queued_summaries.get(backup)
        assert queued is not None
        assert len(queued[0]) == 4
        assert queued[1] is True

        release_first.set()
        await asyncio.wait_for(backup, 2)
        assert len(calls) == 2
        assert calls[0] == (["old user 0", "old ai 1"], False)
        assert calls[1] == (["first summary", "old user 2", "old ai 3"], True)
        assert _read_recent(manager, name)[0].content == "extended detailed summary"
    finally:
        release_first.set()
        if backup is not None and not backup.done():
            backup.cancel()
            await asyncio.gather(backup, return_exceptions=True)


@pytest.mark.asyncio
async def test_idle_maint_compress_recent_history_holds_settle_lock_and_propagates_dead_letter_trim_error(
    tmp_path, runtime, monkeypatch,
):
    """IdleMaint _compress_recent_history holds settle_lock and propagates dead-letter
    hard-cap trim errors instead of swallowing them as success."""
    from app.memory_server import evidence_loops, gates, locale_state, review
    from config import MEMORY_LIVENESS_MAX_ATTEMPTS
    from memory.recent import RecentSummaryPendingError, build_review_fingerprint
    from utils.recent_file import capture_recent_generation

    name = "Neko"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    snapshot = _read_recent(manager, name)[:2]
    generation = capture_recent_generation(tmp_path / "recent.json")

    seen_lock_held = []
    real_enforce = AsyncMock(return_value="failed")

    async def fail_trim(*args, **kwargs):
        seen_lock_held.append(runtime._get_settle_lock(name).locked())
        return await real_enforce(*args, **kwargs)

    manager.enforce_hard_cap = fail_trim
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(review, "_queued_summaries", {})
    monkeypatch.setattr(review, "_pending_backup_trims", {})
    monkeypatch.setattr(gates, "_maint_state", {
        name: {
            "compress_backup_fail_attempts": MEMORY_LIVENESS_MAX_ATTEMPTS,
            "compress_backup_fail_fp": build_review_fingerprint(snapshot),
            "compress_backup_generation": list(generation),
        },
    })
    monkeypatch.setattr(gates, "_persist_maint_state_locked", MagicMock())
    locale_path = tmp_path / "prompt_locale.json"
    monkeypatch.setattr(locale_state, "_locale_path", lambda _name: str(locale_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    locale_state.record_character_prompt_locale(name, "zh-CN")
    locale_state._locale_cache.clear()

    with pytest.raises(RecentSummaryPendingError):
        await asyncio.wait_for(evidence_loops._compress_recent_history(name), 2)

    assert seen_lock_held == [True]
    assert not runtime._get_settle_lock(name).locked()


@pytest.mark.asyncio
async def test_update_history_warns_when_compress_threshold_exceeded_without_callback(
    tmp_path, monkeypatch,
):
    """Over-threshold update_history(compress=True) without on_compress_done logs a
    warning without leaking user dialogue text."""
    from memory import recent as recent_mod

    mgr = _make_manager(tmp_path)
    warnings = []
    monkeypatch.setattr(recent_mod.logger, "warning", lambda msg, *a, **kw: warnings.append(str(msg)))

    secret_text = "PRIVATE_USER_DIALOGUE_DO_NOT_LOG"
    await mgr.update_history([HumanMessage(content=secret_text)], "Neko", compress=True)

    assert len(warnings) == 1
    assert "on_compress_done" in warnings[0]
    assert secret_text not in warnings[0]


@pytest.mark.asyncio
@pytest.mark.parametrize("scenario", ["failure_no_amplification", "queued_foreground_preserved"])
async def test_idle_maint_equal_prefix_does_not_override_foreground_options_or_amplify_retry(
    tmp_path, runtime, monkeypatch, scenario,
):
    """IdleMaint (override_equal=False) must not overwrite equal-length queued foreground
    (detailed=False, render_language) options or trigger 800-char retry amplification on failure."""
    from app.memory_server import evidence_loops, gates, locale_state, long_term_sync, review
    from utils.language_utils import get_global_language_full, language_context

    monkeypatch.delenv("NEKO_LANGUAGE", raising=False)
    name = "Neko"
    manager = _make_manager(tmp_path, name)
    manager.compress_threshold = 4
    first_started = asyncio.Event()
    release_first = asyncio.Event()
    calls: list[tuple[list[str], bool, str]] = []

    async def fake_compress(messages, _character, detailed):
        calls.append(([m.content for m in messages], bool(detailed), get_global_language_full()))
        if len(calls) == 1:
            first_started.set()
            await release_first.wait()
            if scenario == "failure_no_amplification":
                return None
            return SystemMessage(content="first summary"), "first summary"
        return SystemMessage(content="second summary"), "second summary"

    manager.compress_history = fake_compress
    manager.acommit_compression_experiences = AsyncMock()
    trim_spy = AsyncMock()
    monkeypatch.setattr(runtime, "recent_history_manager", manager)
    monkeypatch.setattr(review, "compress_backup_tasks", {})
    monkeypatch.setattr(review, "compress_backup_task_generations", {})
    monkeypatch.setattr(review, "_queued_summaries", {})
    monkeypatch.setattr(review, "_pending_backup_trims", {})
    monkeypatch.setattr(review, "_clear_compress_backup_failure", AsyncMock())
    monkeypatch.setattr(review, "_record_compress_backup_failure", AsyncMock(return_value=1))
    monkeypatch.setattr(review, "_trim_failed_backup", trim_spy)
    monkeypatch.setattr(gates, "_maint_view", lambda _: {})
    monkeypatch.setattr(long_term_sync, "queue_capture", MagicMock())
    locale_path = tmp_path / "prompt_locale.json"
    monkeypatch.setattr(locale_state, "_locale_path", lambda _name: str(locale_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    locale_state.record_character_prompt_locale(name, "zh-CN")
    locale_state._locale_cache.clear()

    backup = None
    try:
        with language_context("ja"):
            await manager.update_history(
                [], name, detailed=False, defer_summary=True,
                on_compress_done=review._on_compress_done,
            )
        await asyncio.wait_for(first_started.wait(), 1)
        backup = review.compress_backup_tasks[name]
        assert not backup.done()

        if scenario == "queued_foreground_preserved":
            # Foreground session-end settles 2 more turns with detailed=False and render_language="ja".
            with language_context("ja"):
                await manager.update_history(
                    [HumanMessage(content="extra user"), AIMessage(content="extra ai")],
                    name, detailed=False, defer_summary=True,
                    on_compress_done=review._on_compress_done,
                )

        # IdleMaint hits the exact same prefix length with detailed=True and durable locale "zh-CN".
        await evidence_loops._compress_recent_history(name)
        queued = review._queued_summaries.get(backup)
        assert queued is not None
        expected_len = 2 if scenario == "failure_no_amplification" else 4
        assert (len(queued[0]), queued[1], queued[2]) == (expected_len, False, "ja")

        release_first.set()
        await asyncio.wait_for(backup, 2)

        if scenario == "failure_no_amplification":
            assert calls == [(["old user 0", "old ai 1"], False, "ja")]
            trim_spy.assert_awaited_once()
        else:
            assert calls == [
                (["old user 0", "old ai 1"], False, "ja"),
                (["first summary", "old user 2", "old ai 3"], False, "ja"),
            ]
            trim_spy.assert_not_awaited()
    finally:
        release_first.set()
        if backup is not None and not backup.done():
            backup.cancel()
            await asyncio.gather(backup, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "fence_attr",
    ["_publication_held_derived_task_names", "_retired_derived_task_names"],
    ids=["publication_hold", "retired"],
)
async def test_idle_maint_compress_recent_history_skips_when_fenced_waiting_on_settle_lock(
    tmp_path, runtime, monkeypatch, fence_attr,
):
    """_compress_recent_history re-checks the in-memory periodic write fence after
    acquiring settle_lock and skips update_history when fenced while queued."""
    from app.memory_server import evidence_loops, locale_state, review

    name = "Neko"
    update_history = AsyncMock()
    monkeypatch.setattr(runtime, "recent_history_manager", SimpleNamespace(update_history=update_history))
    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())

    locale_path = tmp_path / "prompt_locale.json"
    monkeypatch.setattr(locale_state, "_locale_path", lambda _name: str(locale_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    locale_state.record_character_prompt_locale(name, "zh-CN")
    locale_state._locale_cache.clear()

    real_lock = runtime._get_settle_lock(name)
    waiting_on_lock = asyncio.Event()

    class _ObservableLock:
        async def __aenter__(self):
            waiting_on_lock.set()
            await real_lock.acquire()
            return self

        async def __aexit__(self, exc_type, exc, tb):
            real_lock.release()
            return False

    monkeypatch.setattr(runtime, "_get_settle_lock", lambda _name: _ObservableLock())

    await real_lock.acquire()
    lock_released = False
    task = None
    try:
        task = asyncio.create_task(evidence_loops._compress_recent_history(name))
        await asyncio.wait_for(waiting_on_lock.wait(), 2)
        await asyncio.sleep(0)
        assert not task.done()

        # Lifecycle release sets the fence while holding settle_lock, then unlocks.
        getattr(review, fence_attr).add(name)
        assert not review.is_character_periodic_write_admitted(name)

        real_lock.release()
        lock_released = True

        submitted = await asyncio.wait_for(task, 2)
        assert submitted is False
        update_history.assert_not_awaited()
        assert not real_lock.locked()

        # Once unfenced, the same call acquires the lock, invokes update_history, and returns True.
        getattr(review, fence_attr).discard(name)
        assert review.is_character_periodic_write_admitted(name)
        submitted_after = await asyncio.wait_for(evidence_loops._compress_recent_history(name), 2)
        assert submitted_after is True
        update_history.assert_awaited_once()
        assert not real_lock.locked()
    finally:
        if not lock_released and real_lock.locked():
            real_lock.release()
        if task is not None and not task.done():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["fenced_returns_false", "mock_returns_none"])
async def test_idle_maint_loop_compress_submit_log_respects_fence_result(
    tmp_path, runtime, monkeypatch, mode,
):
    """_periodic_idle_maintenance_loop suppresses the submit log and skips remaining
    tasks for a fenced character without starving later characters, while preserving
    log behavior when a mocked helper returns None."""
    from app.memory_server import (
        evidence_loops,
        gates,
        legacy_dedup,
        legacy_ingame_cleanup,
        locale_state,
        review,
    )

    name = "Neko"
    other = "Mimi"
    update_history = AsyncMock()
    spawn_review = AsyncMock()
    review_pinned = AsyncMock(return_value={})
    info_logs: list[str] = []

    monkeypatch.setattr(review, "_retired_derived_task_names", set())
    monkeypatch.setattr(review, "_publication_held_derived_task_names", set())
    monkeypatch.setattr(gates, "_is_idle", lambda: True)
    monkeypatch.setattr(gates, "_ais_powerful_memory_enabled", AsyncMock(return_value=False))
    roster = {name: {}, other: {}} if mode == "fenced_returns_false" else {name: {}}
    monkeypatch.setattr(
        runtime,
        "_config_manager",
        SimpleNamespace(aload_characters=AsyncMock(return_value={"猫娘": roster})),
    )
    monkeypatch.setattr(runtime, "fact_dedup_resolver", None)
    monkeypatch.setattr(
        runtime,
        "persona_manager",
        SimpleNamespace(aprune_settled_clarifications=AsyncMock()),
    )
    monkeypatch.setattr(legacy_ingame_cleanup, "run", AsyncMock())
    monkeypatch.setattr(legacy_dedup, "run", AsyncMock())
    monkeypatch.setattr(evidence_loops, "_spawn_review_with_character_language", spawn_review)
    monkeypatch.setattr(evidence_loops, "_review_pinned_facts", review_pinned)
    monkeypatch.setattr(
        evidence_loops.logger,
        "info",
        lambda msg, *args, **kwargs: info_logs.append(str(msg) % args if args else str(msg)),
    )

    locale_path = tmp_path / "prompt_locale.json"
    monkeypatch.setattr(locale_state, "_locale_path", lambda _name: str(locale_path))
    monkeypatch.setattr(locale_state, "_locale_cache", {})
    locale_state.record_character_prompt_locale(name, "zh-CN")
    locale_state._locale_cache.clear()

    async def fake_aget_recent_history(character):
        if character != name:
            return []
        if mode == "fenced_returns_false":
            # Fence arrives after the outer ais_character_periodic_write_admitted check.
            review._publication_held_derived_task_names.add(name)
        return [HumanMessage(content=f"msg {i}") for i in range(6)]

    monkeypatch.setattr(
        runtime,
        "recent_history_manager",
        SimpleNamespace(
            compress_threshold=4,
            aget_recent_history=fake_aget_recent_history,
            update_history=update_history,
        ),
    )
    if mode == "mock_returns_none":
        monkeypatch.setattr(evidence_loops, "_compress_recent_history", AsyncMock(return_value=None))

    sleep_calls = 0

    async def fake_sleep(_delay):
        nonlocal sleep_calls
        sleep_calls += 1
        if sleep_calls > 1:
            raise asyncio.CancelledError

    monkeypatch.setattr(evidence_loops.asyncio, "sleep", fake_sleep)

    with pytest.raises(asyncio.CancelledError):
        await evidence_loops._periodic_idle_maintenance_loop()

    if mode == "fenced_returns_false":
        update_history.assert_not_awaited()
        assert not any("已提交历史记录后台压缩" in line for line in info_logs)
        spawn_review.assert_awaited_once_with(other)
        review_pinned.assert_awaited_once_with(other)
    else:
        assert any("已提交历史记录后台压缩" in line for line in info_logs)
        spawn_review.assert_awaited_once_with(name)
        review_pinned.assert_awaited_once_with(name)
