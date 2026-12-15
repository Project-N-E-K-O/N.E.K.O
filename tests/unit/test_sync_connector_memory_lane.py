# -*- coding: utf-8 -*-
"""The sync connector never waits for the memory server (#3601).

Memory writes run on one ordered lane: a hot-reset /renew (whose summary may take minutes)
must not hold up the loop that forwards the live conversation and dispatches turn-check
requests, and must still reach the memory server before the next turn's /cache.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
from contextlib import AsyncExitStack, asynccontextmanager
from unittest.mock import AsyncMock, patch

import httpx
import pytest


def _user(text):
    return {"type": "user", "data": {"data": text, "input_type": "transcript"}}


def _reply(text):
    return {"type": "json", "data": {"type": "gemini_response", "text": text, "isNewMessage": True}}


def _turn(user_text, reply_text):
    return [_user(user_text), _reply(reply_text), {"type": "system", "data": "turn end"}]


# replace_blank can remove spaces next to a localized weekday or reply.
_REPLY_STAMP = re.compile(r"^\[\d{8} ?[^\[\]\s\d]+ ?(?:[01]\d|2[0-3]):[0-5]\d\] ?")


def _texts(payload):
    texts = []
    for message in payload:
        text = message["content"][0]["text"]
        texts.append(_REPLY_STAMP.sub("", text) if message["role"] == "assistant" else text)
    return texts


def test_payload_texts_only_strip_leading_assistant_timestamps():
    stamp = "[20261213 Sun 09:13] "
    payload = [
        {"role": "user", "content": [{"text": "hello]world"}]},
        {"role": "assistant", "content": [{"text": stamp + "[note]answer"}]},
        {"role": "user", "metadata": {"source": "avatar_interaction"}, "content": [{"text": stamp + "摸头"}]},
        {"role": "assistant", "content": [{"text": "[20261213周日09:13]喵"}]},
        {"role": "assistant", "content": [{"text": "[note]  unstamped"}]},
    ]
    assert _texts(payload) == ["hello]world", "[note]answer", stamp + "摸头", "喵", "[note]  unstamped"]


async def _until(predicate, timeout=1.0):
    async def _poll():
        while not predicate():
            await asyncio.sleep(0.005)

    await asyncio.wait_for(_poll(), timeout)


class _Memory:
    """Fake _post_memory_server; endpoints listed in ``blocked`` wait for ``release``."""

    def __init__(self, *, blocked=(), results=None):
        self.posts: list[tuple[str, list]] = []
        self.options: list[tuple[float, bool, str | None]] = []
        self.detaileds: list[bool | None] = []
        self.languages: list[tuple[str | None, str | None]] = []
        self.blocked = set(blocked)
        self.release = asyncio.Event()
        self.results = dict(results or {})

    async def __call__(
        self, endpoint, name, payload, *, timeout_s, language=None, render_language=None,
        detailed=None, summary_in_background=False, boundary_id=None, recent_context=None,
    ):
        self.posts.append((endpoint, list(payload)))
        self.options.append((timeout_s, summary_in_background, boundary_id))
        self.detaileds.append(detailed)
        self.languages.append((language, render_language))
        if endpoint in self.blocked:
            await self.release.wait()
        result = self.results.get(endpoint, (True, "", {}))
        if isinstance(result, list):
            result = result.pop(0)
        if isinstance(result, BaseException):
            raise result
        return result

    def endpoints(self):
        return [endpoint for endpoint, _ in self.posts]


@pytest.fixture
def connector(monkeypatch):
    from main_logic import cross_server

    started = []

    def start(memory, *, status_callback=None, user_language_provider=None):
        turn_check = AsyncMock(return_value=True)
        monkeypatch.setattr(cross_server, "_post_memory_server", memory)
        monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", turn_check)
        queue = asyncio.Queue()
        task = asyncio.create_task(cross_server.run_sync_connector(
            queue, "Lan", config={"bullet": False},
            status_callback=status_callback, user_language_provider=user_language_provider,
        ))
        started.append(task)
        return queue, turn_check

    yield start
    for task in started:
        task.cancel()


@pytest.mark.asyncio
async def test_hot_reset_does_not_hold_up_the_live_conversation(connector):
    memory = _Memory(blocked={"settle"})
    queue, turn_check = connector(memory)

    for item in _turn("u1", "a1"):
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache"])
    queue.put_nowait({"type": "user", "data": {"data": "u2", "input_type": "transcript"}})
    queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "boundary-1"})
    await _until(lambda: memory.endpoints() == ["cache", "settle"])
    assert memory.options[1] == (10.0, True, "boundary-1")
    assert memory.detaileds[1] is True

    # The hot-reset settlement is still running; the next turn is processed meanwhile.
    for item in _turn("u3", "a3"):
        queue.put_nowait(item)
    await _until(lambda: turn_check.await_count == 2)
    assert memory.endpoints() == ["cache", "settle"]

    # Its /cache reaches the memory server only after the settlement, as before.
    memory.release.set()
    await _until(lambda: memory.endpoints() == ["cache", "settle", "cache"])
    assert _texts(memory.posts[1][1]) == ["u2"]
    assert _texts(memory.posts[2][1]) == ["u3", "a3"]


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", [(False, "HTTP 503", {}), httpx.ReadTimeout("slow summary")])
async def test_hot_reset_memory_failure_is_not_shown_to_the_user(connector, failure):
    memory = _Memory(results={"settle": failure})
    status = []
    queue, _ = connector(memory, status_callback=status.append)

    queue.put_nowait(_user("u1"))
    queue.put_nowait({"type": "system", "data": "renew session"})
    for item in _turn("u2", "a2"):
        queue.put_nowait(item)

    await _until(lambda: memory.endpoints() == ["settle", "cache"])
    assert memory.detaileds == [True, None]
    assert status == []


@pytest.mark.asyncio
async def test_rejected_turn_end_cache_is_resent_with_the_next_write(connector):
    refused = (False, "full", {"error_code": "recent_pending_full"})
    memory = _Memory(results={"cache": [refused, (True, "", {})]})
    queue, _ = connector(memory)

    for item in _turn("u1", "a1") + _turn("u2", "a2"):
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache", "cache"])
    assert _texts(memory.posts[1][1]) == ["u1", "a1", "u2", "a2"]

    queue.put_nowait({"type": "system", "data": "renew session"})
    await _until(lambda: len(memory.posts) == 3)
    # Everything was accepted, so the hot reset settles with empty payload and detailed=True.
    assert memory.posts[2] == ("settle", [])
    assert memory.options[2] == (10.0, True, None)
    assert memory.detaileds[2] is True


@pytest.mark.asyncio
async def test_undelivered_cache_is_carried_into_the_hot_reset(connector):
    memory = _Memory(results={"cache": httpx.ConnectTimeout("offline")})
    queue, _ = connector(memory)

    for item in _turn("u1", "a1"):
        queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": "renew session"})
    await _until(lambda: memory.endpoints() == ["cache", "settle"])
    assert memory.detaileds == [None, True]
    assert _texts(memory.posts[1][1]) == ["u1", "a1"]


@asynccontextmanager
async def _memory_routes(tmp_path, monkeypatch, **hooks):
    """Use the real HTTP routes and temporary recent.json with isolated downstream services."""
    from app import memory_server
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _make_manager, _route_patches
    from utils.cloudsave_runtime import fence

    manager = _make_manager(tmp_path, "Lan")
    monkeypatch.setattr(fence, "is_cloudsave_disabled_due_to_local_state_unavailable", lambda: False)
    monkeypatch.setattr(runtime, "_settle_locks", {})
    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", False)
    monkeypatch.setattr(memory_server.review, "_on_compress_done", AsyncMock())
    async with AsyncExitStack() as stack:
        for guard in _route_patches(memory_server, manager.update_history):
            stack.enter_context(guard)
        client = await stack.enter_async_context(httpx.AsyncClient(
            transport=httpx.ASGITransport(app=runtime.app), event_hooks=hooks,
        ))
        monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
        yield manager


async def _flush_memory(queue):
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    return await asyncio.wait_for(done, 3)


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["cache", "session_end", "hot_reset_tail", "hot_reset_empty"])
@pytest.mark.parametrize("refusal", ["recent_lock_unavailable", "recent_context_unavailable"])
async def test_recent_lock_refusal_replays_once_after_recovery(tmp_path, monkeypatch, connector, mode, refusal):
    from app import memory_server
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils import recent_file
    from utils.cloudsave_runtime import fence

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    requests, replies = [], []

    async def capture(response):
        await response.aread()
        requests.append((response.request.url.path, response.request.content))
        replies.append(response.json())

    async with _memory_routes(tmp_path, monkeypatch, response=[capture]) as manager:
        original = _read_recent(manager, "Lan")
        path = manager.log_file_path["Lan"]
        lock = recent_file.recent_file_lock(path)
        if refusal == "recent_context_unavailable":
            marker = tmp_path / ".recent.json.persona-context.json"
            marker.write_text(json.dumps(recent_file.next_recent_context()), encoding="utf-8")

            def deny_marker(filename, *args, **kwargs):
                # recent_file_access normalizes the drive and directory case on Windows.
                if os.path.normcase(filename) == os.path.normcase(marker):
                    raise PermissionError("private persona path")
                return open(filename, *args, **kwargs)

            failure = patch.object(recent_file, "open", deny_marker, create=True)
        else:
            failure = patch.object(lock, "_acquire_file", side_effect=PermissionError("lock unavailable"))
        queue, _ = connector(cross_server._post_memory_server, user_language_provider=lambda: "ja")
        with failure:
            if mode == "cache":
                for item in _turn("question", "answer"):
                    queue.put_nowait(item)
            else:
                if mode != "hot_reset_empty":
                    queue.put_nowait(_user("tail"))
                action = "session end" if mode == "session_end" else "renew session"
                queue.put_nowait({"type": "system", "data": action, "boundary_id": "old"})
            # The first attempt and the queued retry are both refused.
            assert not await _flush_memory(queue)
            assert [r.get("error_code") for r in replies] == [refusal] * 2
            assert "private persona path" not in str(replies)
            assert _read_recent(manager, "Lan") == original
            runtime.time_manager.astore_conversation.assert_not_awaited()
            runtime.time_manager.astore_conversation_strict.assert_not_awaited()
            memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()

        assert not recent_file.get_recent_pending(path)
        assert await _flush_memory(queue)
        assert await _flush_memory(queue)
        expected_endpoint = "cache" if mode == "cache" else "settle"
        assert requests == [(f"/{expected_endpoint}/Lan", requests[0][1])] * 3
        assert replies[-1]["status"] == ("cached" if mode == "cache" else "settled")
        saved = _read_recent(manager, "Lan")
        assert len(saved) == len(original) + {"hot_reset_empty": 0, "cache": 2}.get(mode, 1)
        if mode in {"hot_reset_tail", "hot_reset_empty"}:
            assert saved[-1].metadata[recent_file.RECENT_SUMMARY_BOUNDARY_META_KEY] == "old"
        assert runtime.time_manager.astore_conversation.await_count == int(mode == "cache")
        assert runtime.time_manager.astore_conversation_strict.await_count == int(mode in {"session_end", "hot_reset_tail"})
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("damaged", [b"{", b"\xff", b'"invalid-context"'])
async def test_malformed_persona_cutoff_retries_cache_after_repair(tmp_path, monkeypatch, connector, damaged):
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils import recent_file
    from utils.cloudsave_runtime import fence

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    replies = []

    async def capture(response):
        await response.aread()
        replies.append(response.json())

    async with _memory_routes(tmp_path, monkeypatch, response=[capture]) as manager:
        original = _read_recent(manager, "Lan")
        marker = tmp_path / ".recent.json.persona-context.json"
        cutoff = recent_file.next_recent_context()
        marker.write_bytes(damaged)
        queue, _ = connector(cross_server._post_memory_server)
        for item in _turn("question", "answer"):
            queue.put_nowait(item)
        assert not await _flush_memory(queue)
        assert [reply.get("error_code") for reply in replies] == ["recent_context_unavailable"] * 2
        assert marker.read_bytes() == damaged
        assert _read_recent(manager, "Lan") == original
        runtime.time_manager.astore_conversation.assert_not_awaited()

        marker.write_text(json.dumps(cutoff), encoding="utf-8")
        assert await _flush_memory(queue)
        assert await _flush_memory(queue)
        assert len(_read_recent(manager, "Lan")) == len(original) + 2
        runtime.time_manager.astore_conversation.assert_awaited_once()


@pytest.mark.asyncio
async def test_context_retry_checks_pending_and_respects_a_new_persona(tmp_path, monkeypatch, connector):
    """A failed second cutoff read must neither claim the batch nor bypass a later reset."""
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils import recent_file
    from utils.cloudsave_runtime import fence
    from utils.llm_client import HumanMessage, messages_to_dict

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    async with _memory_routes(tmp_path, monkeypatch) as manager:
        path = manager.log_file_path["Lan"]
        original = _read_recent(manager, "Lan")
        pending = HumanMessage("old pending")
        pending._recent_context = recent_file.next_recent_context()
        with recent_file.recent_file_access(path) as locked:
            recent_file.set_recent_pending_unlocked(locked, [pending])
        queue, _ = connector(cross_server._post_memory_server)
        with patch.object(recent_file, "_retired_context_unlocked", side_effect=[
            None, PermissionError("pending unavailable"), None, PermissionError("pending unavailable"),
        ]):
            for item in _turn("old turn", "reply"):
                queue.put_nowait(item)
            assert not await _flush_memory(queue)
        assert _read_recent(manager, "Lan") == original
        assert recent_file.get_recent_pending(path) == [pending]
        runtime.time_manager.astore_conversation.assert_not_awaited()
        recent_file.write_recent_payload(path, [], retire_context=recent_file.next_recent_context())
        recent_file.write_recent_payload(path, messages_to_dict([HumanMessage("new")]))
        assert await _flush_memory(queue)
        assert await _flush_memory(queue)
        assert [msg.content for msg in _read_recent(manager, "Lan")] == ["new"]
        assert not recent_file.get_recent_pending(path)
        runtime.time_manager.astore_conversation.assert_awaited_once()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["process", "renew", "settle"])
async def test_foreground_context_read_refusal_precedes_admission(tmp_path, monkeypatch, endpoint):
    from app import memory_server
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils import recent_file
    from utils.cloudsave_runtime import fence

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    async with _memory_routes(tmp_path, monkeypatch) as manager:
        original = _read_recent(manager, "Lan")
        batch = [] if endpoint == "settle" else [{"role": "user", "content": "once"}]
        with patch.object(recent_file, "_retired_context_unlocked", side_effect=PermissionError("private path")):
            ok, _, result = await cross_server._post_memory_server(
                endpoint, "Lan", batch, timeout_s=3, recent_context=recent_file.next_recent_context(),
            )
        assert not ok and result["error_code"] == "recent_context_unavailable"
        assert "private path" not in str(result)
        assert _read_recent(manager, "Lan") == original
        assert not recent_file.get_recent_pending(manager.log_file_path["Lan"])
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("endpoint", ["process", "renew", "settle"])
@pytest.mark.parametrize("has_payload", [False, True])
async def test_settlement_lock_refusal_precedes_append_and_never_runs_foreground_splice(
    tmp_path, monkeypatch, endpoint, has_payload,
):
    from app import memory_server
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils import recent_file
    from utils.cloudsave_runtime import fence

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    async with _memory_routes(tmp_path, monkeypatch) as manager:
        original = _read_recent(manager, "Lan")
        manager.compress_threshold = 3
        manager.compress_history = AsyncMock(side_effect=AssertionError("foreground summary must not run"))
        batch = [{"role": "user", "content": "once"}] if has_payload else []
        lock = recent_file.recent_file_lock(manager.log_file_path["Lan"])
        acquire = lock._acquire_file
        attempts = 0

        def fail_first(timeout):
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                raise PermissionError("private lock path")
            return acquire(timeout)

        with patch.object(lock, "_acquire_file", fail_first):
            ok, _, result = await cross_server._post_memory_server(endpoint, "Lan", batch, timeout_s=3)
        assert not ok and result["error_code"] == "recent_lock_unavailable"
        assert _read_recent(manager, "Lan") == original
        runtime.time_manager.astore_conversation_strict.assert_not_awaited()
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()

        # On retry without fault, only the single append/read lock acquisition happens;
        # summary compression is deferred to background without any CS-2 foreground splice.
        attempts = 0

        def count_acquire(timeout):
            nonlocal attempts
            attempts += 1
            return acquire(timeout)

        with patch.object(lock, "_acquire_file", count_acquire):
            ok, _, result = await cross_server._post_memory_server(endpoint, "Lan", batch, timeout_s=3)
        assert ok and attempts == 1 and "error_code" not in result
        saved = _read_recent(manager, "Lan")
        assert [m.content for m in saved[len(original):]] == (["once"] if batch else [])
        assert memory_server.post_turn._spawn_outbox_post_turn_signals.await_count == int(bool(batch))
        manager.compress_history.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("failure", ["fence", "after_append", "late_lock", "late_context", "read_timeout"])
async def test_cache_maintenance_retries_only_before_admission(tmp_path, monkeypatch, connector, failure):
    from app import memory_server
    from app.memory_server import routes, runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils.cloudsave_runtime import fence

    mode = fence.ROOT_MODE_MAINTENANCE_READONLY if failure == "fence" else fence.ROOT_MODE_NORMAL
    monkeypatch.setattr(fence, "get_root_mode", lambda _: mode)
    if failure in {"after_append", "late_lock"}:
        from utils.recent_file import RecentLockDirectoryError

        error = (
            RecentLockDirectoryError("late lock failure") if failure == "late_lock"
            else fence.MaintenanceModeError(fence.ROOT_MODE_MAINTENANCE_READONLY, operation="save")
        )
        monkeypatch.setattr(routes, "_queue_accepted_post_turn_signals", AsyncMock(side_effect=error))
    if failure == "late_context":
        from memory.recent import RecentHistoryContextUnavailableError

        monkeypatch.setattr(routes, "_queue_accepted_post_turn_signals", AsyncMock(
            side_effect=RecentHistoryContextUnavailableError("late context read"),
        ))
    replies = []

    async def capture(response):
        await response.aread()
        replies.append((response.status_code, response.json(), response.request.content))
        if failure == "read_timeout" and len(replies) == 1:
            raise httpx.ReadTimeout("lost after append")

    async with _memory_routes(tmp_path, monkeypatch, response=[capture]) as manager:
        original = len(_read_recent(manager, "Lan"))
        queue, _ = connector(cross_server._post_memory_server, user_language_provider=lambda: "ja")
        for item in _turn("question", "answer"):
            queue.put_nowait(item)
        await _until(lambda: bool(replies), timeout=3)
        if failure == "fence":
            assert len(_read_recent(manager, "Lan")) == original
            runtime.time_manager.astore_conversation.assert_not_awaited()
            memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()
        mode = fence.ROOT_MODE_NORMAL
        await _flush_memory(queue)

        assert replies[0][0] == 200
        if failure == "fence":
            assert len(replies) == 2
            assert replies[0][1]["error_code"] == "recent_write_fenced"
            assert replies[1][1]["status"] == "cached"
            assert replies[1][2] == replies[0][2]
        else:
            assert len(replies) == 1
            assert replies[0][1]["status"] == ("cached" if failure == "read_timeout" else "error")
            assert "error_code" not in replies[0][1]
            if failure == "late_lock":
                assert replies[0][1]["message"] == "Recent history lock unavailable"
        runtime.time_manager.astore_conversation.assert_awaited_once()
        rows = _read_recent(manager, "Lan")[original:]
        assert len(rows) == 2
        indexed = runtime.time_manager.astore_conversation.await_args.args[1]
        assert [m.content for m in rows] == [m.content for m in indexed]


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["session_end", "hot_reset_tail", "hot_reset_empty"])
@pytest.mark.parametrize("queued", [False, True], ids=["first", "queued"])
@pytest.mark.parametrize("outcome", [
    "fence", "publication", "migration_pending", "runtime_initializing", "after_append", "hard_cap",
    "late_409", "read_timeout",
])
async def test_settlement_maintenance_retries_only_before_admission(
    tmp_path, monkeypatch, connector, mode, queued, outcome,
):
    from app import memory_server
    from app.memory_server import runtime
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils.cloudsave_runtime import fence
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    fence_mode = fence.ROOT_MODE_MAINTENANCE_READONLY if outcome == "fence" else fence.ROOT_MODE_NORMAL
    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence_mode)
    held = {"Lan"} if outcome == "publication" else set()
    monkeypatch.setattr(memory_server.review, "_publication_held_derived_task_names", held)
    startup_blocked = outcome in {"migration_pending", "runtime_initializing"}
    refused = startup_blocked or outcome in {"fence", "publication"}
    requests, replies = [], []

    async def before(request):
        requests.append((request.url.path, json.loads(request.content)))
        if queued and len(requests) == 1:
            raise httpx.ConnectError("offline")

    async def after(response):
        await response.aread()
        if outcome == "late_409":
            response.status_code = 409
        replies.append((response.status_code, response.json()))
        if outcome == "read_timeout":
            raise httpx.ReadTimeout("lost after append")

    async with _memory_routes(tmp_path, monkeypatch, request=[before], response=[after]) as manager:
        original = len(_read_recent(manager, "Lan"))
        manager.compress_threshold = original - 1
        if startup_blocked:
            monkeypatch.setattr(runtime, "_memory_runtime_init_completed", False)
            reason = "migration_pending" if outcome == "migration_pending" else None
            monkeypatch.setattr(runtime, "get_storage_startup_blocking_reason", lambda _: reason)
        if outcome == "after_append":
            monkeypatch.setattr(memory_server.review, "_on_compress_done", AsyncMock(
                side_effect=OSError("summary registration failed"),
            ))
        if outcome == "hard_cap":
            manager.max_history_length = 1
            monkeypatch.setattr(manager, "enforce_hard_cap", AsyncMock(
                side_effect=fence.MaintenanceModeError(fence.ROOT_MODE_MAINTENANCE_READONLY, operation="save"),
            ))
        language = "ja"
        statuses = []
        queue, _ = connector(
            cross_server._post_memory_server, status_callback=statuses.append, user_language_provider=lambda: language,
        )
        if mode != "hot_reset_empty":
            queue.put_nowait(_user("tail"))
        if mode == "session_end":
            queue.put_nowait({"type": "system", "data": "session end"})
        else:
            queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "old"})
        if queued:
            await _flush_memory(queue)
        await _until(lambda: bool(replies), timeout=3)
        if refused:
            assert len(_read_recent(manager, "Lan")) == original
            runtime.time_manager.astore_conversation_strict.assert_not_awaited()
            memory_server.post_turn._spawn_outbox_post_turn_signals.assert_not_awaited()
        language, fence_mode = "en", fence.ROOT_MODE_NORMAL
        held.clear()
        if startup_blocked:
            monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
        await _flush_memory(queue)
        await _flush_memory(queue)

        assert len(replies) == (2 if refused else 1)
        assert requests == [requests[0]] * (len(replies) + int(queued))
        # Only the ordinary session end reports to the UI. Both the late
        # conflict and the lost reply here follow a successful append.
        expected = []
        if mode == "session_end":
            if queued or refused:
                expected.append("MEMORY_WRITE_PENDING")
            if outcome in {"late_409", "read_timeout"}:
                expected.append("MEMORY_WRITE_UNKNOWN")
        assert [json.loads(message)["code"] for message in statuses] == expected
        path, payload = requests[0]
        assert path == "/settle/Lan"
        assert payload["language"] == "ja" and payload["summary_in_background"] is True
        assert payload["detailed"] is (mode != "session_end")
        assert payload.get("boundary_id") == (None if mode == "session_end" else "old")
        assert replies[0][0] == (409 if startup_blocked or outcome in {"publication", "late_409"} else 200)
        if startup_blocked:
            assert replies[0][1]["error_code"] == "storage_startup_blocked"
            assert replies[0][1]["blocking_reason"] == outcome
        if outcome == "publication":
            assert replies[0][1]["status"] == "cancelled"
            assert replies[0][1]["error_code"] == "character_publication_fenced"
        if outcome == "fence":
            assert replies[0][1]["error_code"] == "recent_write_fenced"
        if outcome in {"after_append", "hard_cap"}:
            assert replies[0][1] == {"status": "pending", "pending_steps": ["summary"]}
            assert runtime.time_manager.astore_conversation_strict.await_count == int(mode != "hot_reset_empty")
        else:
            assert replies[-1][1]["status"] == "settled"
        memory_server.post_turn._spawn_outbox_post_turn_signals.assert_awaited_once()
        rows = _read_recent(manager, "Lan")
        assert len(rows) == original + int(mode != "hot_reset_empty")
        if mode != "session_end":
            assert rows[-1].metadata[RECENT_SUMMARY_BOUNDARY_META_KEY] == "old"


@pytest.mark.asyncio
@pytest.mark.parametrize(("status", "body"), [
    (409, b"{"),
    (409, b"[]"),
    (409, b'{"error_code":[]}'),
    (409, b'{"status":"cancelled","error_code":"recent_write_fenced"}'),
    (503, b'{"status":"cancelled","error_code":"character_publication_fenced"}'),
    (503, b'{"error_code":"storage_startup_blocked"}'),
])
async def test_other_http_errors_do_not_authorize_a_settlement_replay(monkeypatch, status, body):
    from main_logic import cross_server

    client = AsyncMock()
    client.post.return_value = httpx.Response(status, content=body)
    monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
    ok, _, result = await cross_server._post_memory_server("process", "Lan", [], timeout_s=10)
    assert not ok and result == {"http_status": status}


@pytest.mark.asyncio
async def test_retired_connector_does_not_pass_fenced_settlements_to_reused_name(tmp_path, monkeypatch, connector):
    from app import memory_server
    from main_logic import cross_server
    from tests.unit.test_settle_summary_preemption import _read_recent
    from utils.cloudsave_runtime import fence

    held = {"Lan"}
    monkeypatch.setattr(memory_server.review, "_publication_held_derived_task_names", held)
    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    attempts = []

    async def capture(response):
        body = json.loads(response.request.content)
        attempts.append((response.status_code, _texts(json.loads(body["input_history"]))))

    async with _memory_routes(tmp_path, monkeypatch, response=[capture]) as manager:
        original = len(_read_recent(manager, "Lan"))
        queue = asyncio.Queue()
        task = asyncio.create_task(cross_server.run_sync_connector(queue, "Lan", config={"bullet": False}))
        try:
            queue.put_nowait(_user("retired"))
            queue.put_nowait({"type": "system", "data": "session end"})
            await _until(lambda: bool(attempts), timeout=3)
        finally:
            # Rename/delete stops the old connector while publication is still held.
            task.cancel()
            await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)
        assert attempts == [(409, ["retired"])] * 2
        held.clear()
        replacement, _ = connector(cross_server._post_memory_server)
        replacement.put_nowait(_user("replacement"))
        replacement.put_nowait({"type": "system", "data": "session end"})
        await _flush_memory(replacement)
        assert attempts[2:] == [(200, ["replacement"])]
        assert len(_read_recent(manager, "Lan")) == original + 1


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["flush", "stop", "turn", "renew"])
@pytest.mark.parametrize("outcome", [
    "read_timeout", "bad_json", "late_error", "connect", "busy", "unavailable", "capacity",
])
async def test_cache_replay_requires_known_non_delivery(monkeypatch, finish, outcome):
    from main_logic import cross_server

    sent = []
    refused = outcome in {"connect", "busy", "unavailable", "capacity"}

    async def post(url, **kwargs):
        sent.append((url.split("/")[-2], _texts(json.loads(kwargs["json"]["input_history"]))))
        if len(sent) == 1:
            if outcome == "read_timeout":
                raise httpx.ReadTimeout("response lost after append")
            if outcome == "bad_json":
                return httpx.Response(200, content=b"{")
            if outcome == "late_error":
                return httpx.Response(200, json={"status": "error", "message": "unknown admission"})
            if outcome == "capacity":
                return httpx.Response(200, json={
                    "status": "error", "error_code": "recent_pending_full", "message": "full",
                })
            if outcome == "connect":
                raise httpx.ConnectError("offline")
            return httpx.Response(409 if outcome == "busy" else 503)
        return httpx.Response(200, json={"status": "cached"})

    client = AsyncMock()
    client.post.side_effect = post
    monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    task = asyncio.create_task(cross_server.run_sync_connector(queue, "Lan", config={"bullet": False}))
    try:
        for item in _turn("A", "a"):
            queue.put_nowait(item)
        await _until(lambda: bool(sent))
        if finish == "turn":
            for item in _turn("B", "b"):
                queue.put_nowait(item)
        elif finish == "renew":
            queue.put_nowait({"type": "system", "data": "renew session"})
        if finish != "stop":
            done = asyncio.get_running_loop().create_future()
            queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
            await asyncio.wait_for(done, 1)
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)

    first = ("cache", ["A", "a"])
    carry = first[1] if refused else []
    if finish == "turn":
        assert sent == [first, ("cache", carry + ["B", "b"])]
    elif finish == "renew":
        assert sent == [first, ("settle", carry)]
    else:
        assert sent == [first] * (2 if refused else 1)


@pytest.mark.asyncio
async def test_session_end_barrier_follows_the_settlement_without_blocking_the_loop(connector):
    # A session end carrying a callback is the language-switch barrier, which writes via /cache.
    memory = _Memory(blocked={"cache"})
    queue, turn_check = connector(memory)
    order = []
    completion = asyncio.get_running_loop().create_future()

    queue.put_nowait(_user("u1"))
    queue.put_nowait(_reply("a1"))
    queue.put_nowait({
        "type": "system", "data": "session end",
        "_after_memory_settlement": lambda: order.append("callback"),
        "_memory_settlement_done": completion,
    })
    await _until(lambda: memory.endpoints() == ["cache"])
    assert memory.options[0] == (10.0, False, None)

    for item in _turn("u2", "a2"):
        queue.put_nowait(item)
    await _until(lambda: turn_check.await_count == 2)
    assert order == [] and not completion.done()

    memory.release.set()
    await asyncio.wait_for(completion, 1)
    assert order == ["callback"]
    assert _texts(memory.posts[0][1]) == ["u1", "a1"]
    await _until(lambda: memory.endpoints() == ["cache", "cache"])


def _avatar_turn(rank):
    return [_reply("喵"), {"type": "system", "data": "turn end", "meta": {
        "kind": "avatar_interaction", "memory_note": "摸头",
        "memory_dedupe_key": "head", "memory_dedupe_rank": rank,
    }}]


@pytest.mark.asyncio
async def test_avatar_action_survives_the_live_cache_boundary(connector):
    from app.memory_server.routes import _recent_history_until
    from utils.llm_client import HumanMessage, convert_to_messages
    from utils.recent_file import RECENT_SUMMARY_BOUNDARY_META_KEY

    memory = _Memory()
    queue, _ = connector(memory)
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache"])
    action, answer = convert_to_messages(memory.posts[0][1])
    before = HumanMessage("earlier", metadata={RECENT_SUMMARY_BOUNDARY_META_KEY: "hot"})
    assert _recent_history_until([before, action, answer], "hot", "Neko") == [before, action]


@pytest.mark.asyncio
@pytest.mark.parametrize("refusals", [2, 4])
async def test_avatar_waits_for_an_earlier_settlement_without_joining_a_renewal(connector, refusals):
    offline = httpx.ConnectError("offline")
    memory = _Memory(results={"settle": [offline] * refusals + [(True, "", {})] * 2})
    language = "en"
    queue, _ = connector(memory, user_language_provider=lambda: language)
    queue.put_nowait(_user("A"))
    queue.put_nowait({"type": "system", "data": "session end"})
    assert not await _flush_memory(queue)

    language = "ja"
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    await _until(lambda: len(memory.posts) >= 3)
    language = "es"
    queue.put_nowait(_user("C"))
    queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "after-C"})
    assert await _flush_memory(queue)
    assert await _flush_memory(queue)
    assert memory.endpoints() == ["settle"] * (refusals + 1) + ["cache", "settle"]
    assert [_texts(payload) for _, payload in memory.posts] == [["A"]] * (refusals + 1) + [["摸头", "喵"], ["C"]]
    assert memory.languages == [("en", None)] * (refusals + 1) + [("ja", None), ("es", None)]
    assert memory.detaileds == [False] * (refusals + 1) + [None, True]
    assert memory.options[-1] == (10.0, True, "after-C")


@pytest.mark.asyncio
async def test_avatar_context_refusal_keeps_its_dedupe_slot_until_admission(connector):
    refusal = (False, "context unavailable", {"error_code": "recent_context_unavailable"})
    memory = _Memory(results={"cache": [refusal, refusal, (True, "", {})]})
    queue, _ = connector(memory)
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    assert not await _flush_memory(queue)
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    assert await _flush_memory(queue)
    assert await _flush_memory(queue)
    assert memory.endpoints() == ["cache"] * 3
    assert memory.posts[0] == memory.posts[1] == memory.posts[2]


@pytest.mark.asyncio
async def test_held_avatar_cache_rolls_back_dedupe_without_replaying_an_ambiguous_write(connector):
    refused = (False, "full", {"error_code": "recent_pending_full"})
    memory = _Memory(results={
        "settle": [refused, refused, (True, "", {})],
        "cache": [httpx.ReadTimeout("lost reply"), (True, "", {})],
    })
    queue, _ = connector(memory)
    queue.put_nowait(_user("A"))
    queue.put_nowait({"type": "system", "data": "session end"})
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    assert await _flush_memory(queue)
    assert await _flush_memory(queue)
    assert memory.endpoints() == ["settle"] * 3 + ["cache"]
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    assert await _flush_memory(queue)
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    assert await _flush_memory(queue)
    assert memory.endpoints() == ["settle"] * 3 + ["cache"] * 2


@pytest.mark.asyncio
async def test_held_avatar_stays_separate_and_cannot_replay_after_language_reset(connector):
    memory = _Memory(results={"settle": httpx.ConnectError("offline")})
    queue, _ = connector(memory)
    queue.put_nowait(_user("A"))
    queue.put_nowait({"type": "system", "data": "session end"})
    for item in _avatar_turn(1):
        queue.put_nowait(item)
    queue.put_nowait(_user("C"))
    reset = asyncio.Event()
    queue.put_nowait({"type": "system", "data": "session end", "_after_memory_settlement": reset.set})
    await asyncio.wait_for(reset.wait(), 1)
    assert await _flush_memory(queue)
    assert memory.endpoints() == ["settle"] * 2 + ["cache"] * 3
    assert [_texts(payload) for _, payload in memory.posts[2:]] == [["A"], ["摸头", "喵"], ["C"]]


@pytest.mark.asyncio
@pytest.mark.parametrize(("blocked_batch", "expected"), [
    (1, ["MEMORY_WRITE_UNKNOWN", "MEMORY_WRITE_FAILED"]),
    (2, ["MEMORY_WRITE_FAILED"]),
    (3, ["MEMORY_WRITE_UNKNOWN"]),
])
async def test_cancelled_language_reset_reports_the_held_tail_once(monkeypatch, blocked_batch, expected):
    from main_logic import cross_server

    memory = _Memory(results={"settle": httpx.ConnectError("offline")})

    async def post(endpoint, *args, **kwargs):
        if endpoint == "cache" and memory.endpoints().count("cache") + 1 == blocked_batch:
            memory.blocked.add("cache")
        return await memory(endpoint, *args, **kwargs)

    monkeypatch.setattr(cross_server, "_post_memory_server", post)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    monkeypatch.setattr(cross_server, "MEMORY_LANE_DRAIN_TIMEOUT_S", 0.1)
    queue = asyncio.Queue()
    statuses = []
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False}, status_callback=statuses.append,
    ))
    try:
        queue.put_nowait(_user("A"))
        queue.put_nowait({"type": "system", "data": "session end"})
        for item in [*_avatar_turn(1), *_turn("C", "c"), _user("tail")]:
            queue.put_nowait(item)
        queue.put_nowait({"type": "system", "data": "session end", "_after_memory_settlement": lambda: None})
        await _until(lambda: "cache" in memory.blocked)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    assert memory.endpoints() == ["settle"] * 3 + ["cache"] * blocked_batch
    assert [json.loads(message)["code"] for message in statuses] == ["MEMORY_WRITE_PENDING", *expected]


@pytest.mark.asyncio
async def test_two_failed_avatar_writes_do_not_suppress_the_next_interaction(connector):
    """A (rank 1) and B (rank 2, same key) are both queued before either write finishes.
    When both fail, neither may keep suppressing a later rank-1 interaction."""
    failed = (False, "HTTP 503", {})
    memory = _Memory(blocked={"cache"}, results={"cache": [failed, failed, (True, "", {})]})
    queue, _ = connector(memory)

    for item in _avatar_turn(1) + _avatar_turn(2):
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache"])
    memory.release.set()
    await _until(lambda: memory.endpoints() == ["cache", "cache"])
    await asyncio.sleep(0.05)  # let B's rollback run

    for item in _avatar_turn(1):
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache", "cache", "cache"])


@pytest.mark.asyncio
async def test_stopping_connector_sends_queued_settlement(monkeypatch):
    """A session end queued behind a slow write still goes out if the lane drains in time."""
    from main_logic import cross_server

    memory = _Memory(blocked={"settle"})
    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False},
    ))
    queue.put_nowait(_user("u1"))
    queue.put_nowait({"type": "system", "data": "renew session"})
    queue.put_nowait(_user("u2"))
    queue.put_nowait(_reply("a2"))
    queue.put_nowait({"type": "system", "data": "session end"})
    await _until(lambda: memory.endpoints() == ["settle"] and queue.empty())
    await asyncio.sleep(0.02)

    task.cancel()
    await asyncio.sleep(0.1)
    memory.release.set()
    await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 3)

    assert memory.endpoints() == ["settle", "settle"]
    assert memory.detaileds == [True, False]
    assert _texts(memory.posts[1][1]) == ["u2", "a2"]
    assert memory.options[1] == (10.0, True, None)


@pytest.mark.asyncio
@pytest.mark.parametrize("finish", ["flush", "stop", "retry_cache", "renew", "stop_timeout"])
async def test_drain_delivers_held_turns_in_order_with_their_original_languages(monkeypatch, finish):
    from main_logic import cross_server

    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    rejections = 4 if finish == "renew" else 3
    memory = _Memory(blocked={"cache"} if finish == "stop_timeout" else (), results={
        "settle": [refused] * rejections + [(True, "", {"status": "pending"})] + ([(True, "", {"status": "settled"})] if finish == "renew" else []),
        "cache": ([refused] if finish == "retry_cache" else []) + [(True, "", {})] * 2,
    })
    if finish == "stop_timeout":
        monkeypatch.setattr(cross_server, "MEMORY_LANE_DRAIN_TIMEOUT_S", 0.1)
    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    language, render = "en", None
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False},
        user_language_provider=lambda: language, render_language_provider=lambda: render,
    ))
    try:
        queue.put_nowait(_user("A"))
        queue.put_nowait({"type": "system", "data": "session end"})
        await _until(lambda: len(memory.posts) == 1)
        language = "ja"
        for item in _turn("B", "b"):
            queue.put_nowait(item)
        await _until(lambda: len(memory.posts) == 2)
        language, render = None, "ko"
        for item in _turn("C", "c"):
            queue.put_nowait(item)
        await _until(lambda: len(memory.posts) == 3)
        if finish == "renew":
            queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "end-C"})
            await _until(lambda: len(memory.posts) == 4)
        language, render = "es", None
        if finish not in {"stop", "stop_timeout"}:
            for count in ([5, 7] if finish == "retry_cache" else [rejections + 3] * 2):
                done = asyncio.get_running_loop().create_future()
                queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
                await asyncio.wait_for(done, 1)
                assert len(memory.posts) == count
    finally:
        task.cancel()
        await asyncio.wait_for(asyncio.gather(task, return_exceptions=True), 1)
    if finish == "stop_timeout":
        assert memory.endpoints() == ["settle"] * 4 + ["cache"]
        return
    attempts = 2 if finish == "retry_cache" else 1
    last = "settle" if finish == "renew" else "cache"
    assert memory.endpoints() == ["settle"] * (rejections + 1) + ["cache"] * attempts + [last]
    assert [_texts(batch) for _, batch in memory.posts] == (
        [["A"]] * (rejections + 1) + [["B", "b"]] * attempts + [["C", "c"]]
    )
    assert memory.languages == [("en", None)] * (rejections + 1) + [("ja", None)] * attempts + [(None, "ko")]
    if finish == "renew":
        assert memory.options[-1] == (10.0, True, "end-C")
        assert memory.detaileds[-1] is True


@pytest.mark.asyncio
@pytest.mark.parametrize("final", [
    "accepted", "refused", "timeout", "retry_before_next", "retry_before_empty", "retry_before_hot",
])
async def test_stopping_connector_retries_a_refused_final_batch_during_drain(monkeypatch, final):
    from main_logic import cross_server

    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    last = refused if final == "refused" else (True, "", {"status": "settled"})
    memory = _Memory(results={"settle": [refused, last]})
    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    statuses = []
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False}, status_callback=statuses.append,
    ))
    try:
        queue.put_nowait(_user("last"))
        queue.put_nowait({"type": "system", "data": "session end"})
        await _until(lambda: len(memory.posts) == 1)
        if final == "timeout" or final.startswith("retry_before_"):
            monkeypatch.setattr(cross_server, "MEMORY_LANE_DRAIN_TIMEOUT_S", 0.1)
            memory.blocked.add("settle")
        if final.startswith("retry_before_"):
            # The second settlement is draining the first. Only the retry is in flight.
            if final != "retry_before_empty":
                queue.put_nowait(_user("not sent"))
            terminal = "renew session" if final == "retry_before_hot" else "session end"
            queue.put_nowait({"type": "system", "data": terminal})
            await _until(lambda: len(memory.posts) == 2)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    assert memory.endpoints() == ["settle", "settle"]
    assert memory.posts[1] == memory.posts[0]
    expected = ["MEMORY_WRITE_PENDING"]
    if final != "accepted":
        expected.append("MEMORY_WRITE_FAILED" if final == "refused" else "MEMORY_WRITE_UNKNOWN")
    # An empty second settlement has no additional dialogue to lose.
    if final == "retry_before_next":
        expected.append("MEMORY_WRITE_FAILED")
    assert [json.loads(message)["code"] for message in statuses] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("terminal", "expected_detailed"), [("session end", False), ("renew session", True)])
async def test_capacity_refusal_retries_the_original_settlement_before_the_next_turn(connector, terminal, expected_detailed):
    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    memory = _Memory(results={
        "cache": [httpx.ConnectError("offline")] * 33 + [(True, "", {})],
        "settle": [refused, (True, "", {"status": "settled"})],
    })
    queue, _ = connector(memory)
    expected = []
    for i in range(33):
        turn = [f"u{i}", f"a{i}"]
        expected.extend(turn)
        for item in _turn(*turn):
            queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": terminal, "boundary_id": "old-end"})
    for item in _turn("later", "answer"):
        queue.put_nowait(item)
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 5)
    assert _texts(memory.posts[33][1]) == expected
    assert memory.endpoints()[33:] == ["settle", "settle", "cache"]
    assert memory.detaileds[33:35] == [expected_detailed, expected_detailed]
    assert memory.posts[34] == memory.posts[33]
    assert memory.options[34] == memory.options[33]
    assert _texts(memory.posts[-1][1]) == ["later", "answer"]


@pytest.mark.asyncio
@pytest.mark.parametrize("retry_on", ["flush", "turn"])
@pytest.mark.parametrize(("mode", "failure"), [
    ("session_end", httpx.ConnectError("offline")),
    ("session_end", ConnectionRefusedError("offline")),
    ("hot_reset_tail", httpx.ConnectTimeout("offline")),
    ("hot_reset_empty", httpx.PoolTimeout("busy")),
    ("hot_reset_empty", (False, "full", {"error_code": "recent_pending_full"})),
])
async def test_initial_settlement_retries_undelivered_tail_or_boundary(connector, mode, failure, retry_on):
    memory = _Memory(results={"settle": [failure, (True, "", {"status": "pending"})]})
    statuses = []
    language = "ja"
    queue, _ = connector(memory, status_callback=statuses.append, user_language_provider=lambda: language)
    if mode != "hot_reset_empty":
        queue.put_nowait(_user("tail"))
    if mode == "session_end":
        queue.put_nowait({"type": "system", "data": "session end"})
    else:
        queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "old-end"})
    await _until(lambda: bool(memory.posts))
    language = "en"
    if retry_on == "turn":
        for item in _turn("later", "reply"):
            queue.put_nowait(item)
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 1)

    assert memory.endpoints() == ["settle", "settle"] + (["cache"] if retry_on == "turn" else [])
    assert memory.posts[1] == memory.posts[0]
    assert _texts(memory.posts[1][1]) == ([] if mode == "hot_reset_empty" else ["tail"])
    assert memory.options[:2] == [(10.0, True, None if mode == "session_end" else "old-end")] * 2
    assert memory.detaileds[:2] == [mode != "session_end"] * 2
    assert memory.languages[:2] == [("ja", None)] * 2
    if retry_on == "turn":
        assert memory.languages[2] == ("en", None)
        assert _texts(memory.posts[2][1]) == ["later", "reply"]
    expected = ["MEMORY_WRITE_PENDING"] if mode == "session_end" else []
    assert [json.loads(message)["code"] for message in statuses] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize(("mode", "failure"), [
    ("session_end_tail", httpx.ReadTimeout("reply lost")),
    ("session_end_empty", httpx.ReadTimeout("reply lost")),
    ("cache", httpx.ConnectError("offline")),
])
async def test_initial_settlement_does_not_retry_ambiguous_or_isolated_writes(connector, mode, failure):
    endpoint = "cache" if mode == "cache" else "settle"
    memory = _Memory(results={endpoint: [failure, (True, "", {})]})
    statuses = []
    queue, _ = connector(memory, status_callback=statuses.append)
    if mode != "session_end_empty":
        queue.put_nowait(_user("old"))
    end = {"type": "system", "data": "session end"}
    if mode == "cache":
        end["_after_memory_settlement"] = lambda: None
    queue.put_nowait(end)
    for item in _turn("new", "reply"):
        queue.put_nowait(item)
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 1)
    assert memory.endpoints() == [endpoint, "cache"]
    assert _texts(memory.posts[1][1]) == ["new", "reply"]
    expected = {"session_end_tail": ["MEMORY_WRITE_UNKNOWN"], "session_end_empty": [], "cache": ["MEMORY_WRITE_FAILED"]}
    assert [json.loads(message)["code"] for message in statuses] == expected[mode]


@pytest.mark.asyncio
@pytest.mark.parametrize(("failure", "expected"), [
    ((False, "invalid request", {"http_status": 422}), "MEMORY_WRITE_FAILED"),
    ((False, "index failed", {"status": "error"}), "MEMORY_WRITE_UNKNOWN"),
    ((False, "non-JSON response", {}), "MEMORY_WRITE_UNKNOWN"),
    (httpx.ReadTimeout("lost after append"), "MEMORY_WRITE_UNKNOWN"),
])
async def test_deferred_session_end_reports_terminal_result_once_without_replay(connector, failure, expected):
    memory = _Memory(results={"settle": [
        httpx.ConnectError("offline"),
        (False, "full", {"error_code": "recent_pending_full"}),
        failure,
    ]})
    statuses = []

    def notify(message):
        statuses.append(json.loads(message))
        if len(statuses) > 1:
            raise RuntimeError("notification failed")

    queue, _ = connector(memory, status_callback=notify)
    queue.put_nowait(_user("original"))
    queue.put_nowait({"type": "system", "data": "session end"})
    assert not await _flush_memory(queue)
    assert statuses == [{"code": "MEMORY_WRITE_PENDING"}]
    for item in _turn("later", "reply"):
        queue.put_nowait(item)
    assert await _flush_memory(queue)
    assert await _flush_memory(queue)
    assert statuses == [{"code": "MEMORY_WRITE_PENDING"}, {"code": expected}]
    assert memory.endpoints() == ["settle"] * 3 + ["cache"]
    assert memory.detaileds == [False] * 3 + [None]
    assert [_texts(payload) for _, payload in memory.posts] == [["original"]] * 3 + [["later", "reply"]]


@pytest.mark.asyncio
@pytest.mark.parametrize("final", ["rejected", "lost_reply", "offline", "interrupted"])
async def test_deferred_empty_settlement_does_not_report_a_failed_conversation_write(monkeypatch, final):
    from main_logic import cross_server

    result = {
        "rejected": (False, "invalid request", {"http_status": 422}),
        "lost_reply": httpx.ReadTimeout("timed out"),
        "offline": httpx.ConnectError("still offline"),
        "interrupted": (True, "", {}),
    }[final]
    memory = _Memory(results={"settle": [httpx.ConnectError("offline"), result]})
    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    statuses = []
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False}, status_callback=statuses.append,
    ))
    try:
        for item in _turn("cached", "answer"):
            queue.put_nowait(item)
        queue.put_nowait({"type": "system", "data": "session end"})
        await _until(lambda: memory.endpoints() == ["cache", "settle"])
        if final == "interrupted":
            monkeypatch.setattr(cross_server, "MEMORY_LANE_DRAIN_TIMEOUT_S", 0.1)
            memory.blocked.add("settle")
        elif final != "offline":
            assert await _flush_memory(queue)
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 3)
    assert _texts(memory.posts[0][1]) == ["cached", "answer"]
    assert memory.posts[1:] == [("settle", [])] * 2
    assert statuses == []


@pytest.mark.asyncio
async def test_flush_retries_only_confirmed_refusals_and_stops_after_an_index_error(connector):
    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    accepted = (False, "time index unavailable", {"status": "error"})
    memory = _Memory(results={"settle": [refused, refused, accepted]})
    queue, _ = connector(memory)
    queue.put_nowait(_user("original"))
    queue.put_nowait({"type": "system", "data": "session end"})
    for _ in range(3):
        done = asyncio.get_running_loop().create_future()
        queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
        await asyncio.wait_for(done, 1)
    assert memory.endpoints() == ["settle"] * 3
    assert all(_texts(payload) == ["original"] for _, payload in memory.posts)


@pytest.mark.asyncio
async def test_repeated_refusal_does_not_reorder_or_duplicate_later_turns(connector):
    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    memory = _Memory(results={"settle": [
        refused, refused, httpx.ConnectError("offline"),
        (True, "", {"status": "pending"}), (True, "", {"status": "settled"}),
    ]})
    queue, _ = connector(memory)
    queue.put_nowait(_user("first"))
    queue.put_nowait({"type": "system", "data": "session end"})
    for item in _turn("second", "reply"):
        queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "second-end"})
    for item in _turn("third", "answer"):
        queue.put_nowait(item)
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 2)
    assert memory.endpoints() == ["settle"] * 5 + ["cache"]
    assert memory.detaileds == [False] * 4 + [True, None]
    assert [_texts(batch) for _, batch in memory.posts] == [["first"]] * 4 + [["second", "reply"], ["third", "answer"]]
    assert memory.options[-2] == (10.0, True, "second-end")


@pytest.mark.asyncio
async def test_refused_settlement_does_not_cross_a_language_reset(connector):
    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    memory = _Memory(results={"settle": refused, "cache": [refused, (True, "", {})]})
    queue, _ = connector(memory)
    queue.put_nowait(_user("old"))
    queue.put_nowait({"type": "system", "data": "session end"})
    queue.put_nowait(_user("tail"))
    reset = asyncio.Event()
    queue.put_nowait({"type": "system", "data": "session end", "_after_memory_settlement": reset.set})
    await asyncio.wait_for(reset.wait(), 1)
    for item in _turn("new", "reply"):
        queue.put_nowait(item)
    await _until(lambda: len(memory.posts) >= 3)
    assert memory.endpoints() == ["settle", "cache", "cache"]
    assert _texts(memory.posts[1][1]) == ["old", "tail"]
    assert _texts(memory.posts[2][1]) == ["new", "reply"]


@pytest.mark.asyncio
@pytest.mark.parametrize("turns", [("refused",), ("refused", "behind it")])
async def test_empty_session_end_reports_pending_while_earlier_writes_are_queued(connector, turns):
    refused = (False, "full", {"status": "error", "error_code": "recent_pending_full"})
    memory = _Memory(results={"settle": refused})
    statuses = []
    queue, _ = connector(memory, status_callback=statuses.append)
    for text in turns:
        queue.put_nowait(_user(text))
        queue.put_nowait({"type": "system", "data": "session end"})
    queue.put_nowait({"type": "system", "data": "session end"})
    attempts = len(turns) + 1
    await _until(lambda: len(statuses) == attempts)
    assert [json.loads(message)["code"] for message in statuses] == ["MEMORY_WRITE_PENDING"] * attempts
    assert [_texts(payload) for _, payload in memory.posts] == [["refused"]] * attempts

    # The empty settlement follows the queued turns without repeating their messages.
    memory.results["settle"] = (True, "", {"status": "settled"})
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 1)
    assert memory.endpoints() == ["settle"] * (attempts + len(turns) + 1)
    assert all(d is False for d in memory.detaileds)
    assert [_texts(payload) for _, payload in memory.posts[attempts:]] == [[text] for text in turns] + [[]]


@pytest.mark.asyncio
@pytest.mark.parametrize("refusal", [
    (False, "read-only", {"error_code": "recent_write_fenced"}),
    httpx.ConnectError("offline"),
], ids=["maintenance", "connect"])
async def test_empty_session_end_keeps_its_language_ahead_of_new_turns(connector, refusal):
    memory = _Memory(results={"settle": [refusal, refusal, (True, "", {})]})
    statuses = []
    language = "ja"
    queue, _ = connector(memory, status_callback=statuses.append, user_language_provider=lambda: language)
    for item in _turn("cached", "answer"):
        queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": "session end"})
    await _until(lambda: len(memory.posts) == 2)
    language = "en"
    for item in _turn("later", "reply"):
        queue.put_nowait(item)
    await _flush_memory(queue)

    assert memory.endpoints() == ["cache"] + ["settle"] * 3 + ["cache"]
    assert _texts(memory.posts[0][1]) == ["cached", "answer"]
    assert memory.posts[1:4] == [("settle", [])] * 3
    assert memory.options[1:4] == [(10.0, True, None)] * 3
    assert memory.languages == [("ja", None)] * 4 + [("en", None)]
    assert _texts(memory.posts[-1][1]) == ["later", "reply"]
    assert statuses == []


@pytest.mark.asyncio
async def test_blocked_empty_settlement_keeps_its_language_without_claiming_unwritten_turns(connector):
    memory = _Memory(results={"settle": [httpx.ConnectError("offline")] * 2 + [(True, "", {})] * 2})
    statuses = []
    language = "en"
    queue, _ = connector(memory, status_callback=statuses.append, user_language_provider=lambda: language)
    queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "old"})
    await _until(lambda: len(memory.posts) == 1)
    language = "ja"
    queue.put_nowait({"type": "system", "data": "session end"})
    await _until(lambda: len(memory.posts) == 2)
    language = "ko"
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 1)

    assert memory.posts == [("settle", [])] * 4
    assert memory.options == [(10.0, True, "old")] * 3 + [(10.0, True, None)]
    assert memory.languages == [("en", None)] * 3 + [("ja", None)]
    assert statuses == []


@pytest.mark.asyncio
@pytest.mark.parametrize("steps", [
    ["recent"], ["recent", "time_index"], ["time_index"], ["post_turn"], ["time_index", "post_turn"], None,
])
async def test_session_end_reports_only_unpersisted_history_without_resending_it(connector, steps):
    reply = {"status": "pending"}
    if steps is not None:
        reply["pending_steps"] = steps
    memory = _Memory(results={"settle": (True, "", reply)})
    statuses = []
    queue, _ = connector(memory, status_callback=statuses.append)
    queue.put_nowait(_user("queued"))
    queue.put_nowait({"type": "system", "data": "session end"})
    for item in _turn("later", "reply"):
        queue.put_nowait(item)

    await _until(lambda: len(memory.posts) >= 2)
    assert memory.endpoints() == ["settle", "cache"]
    assert memory.detaileds == [False, None]
    assert _texts(memory.posts[1][1]) == ["later", "reply"]
    expected = [{"code": "MEMORY_WRITE_PENDING"}] if steps and "recent" in steps else []
    assert [json.loads(message) for message in statuses] == expected


@pytest.mark.asyncio
@pytest.mark.parametrize("source", ["tail", "cached", "undelivered"])
@pytest.mark.parametrize(("failure", "expected"), [
    ((False, "invalid character", {"http_status": 400}), "MEMORY_WRITE_FAILED"),
    (httpx.ReadTimeout("write timed out"), "MEMORY_WRITE_UNKNOWN"),
])
async def test_session_end_status_reports_only_writes_with_dialogue(connector, monkeypatch, failure, expected, source):
    from main_logic import cross_server

    warnings = []
    monkeypatch.setattr(cross_server.logger, "warning", lambda msg, *a, **k: warnings.append(msg))
    memory = _Memory(results={"settle": failure})
    if source == "undelivered":
        memory.results["cache"] = httpx.ConnectError("offline")
    statuses = []
    queue, _ = connector(memory, status_callback=statuses.append)
    if source == "tail":
        queue.put_nowait(_user("u1"))
    else:
        for item in _turn("u1", "a1"):
            queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": "session end"})

    assert await _flush_memory(queue)
    assert memory.endpoints() == ([] if source == "tail" else ["cache"]) + ["settle"]
    assert memory.detaileds[-1] is False
    assert _texts(memory.posts[-1][1]) == {"tail": ["u1"], "cached": [], "undelivered": ["u1", "a1"]}[source]
    assert any("session end 记忆写入失败 (settle)" in warning for warning in warnings)
    assert [json.loads(message)["code"] for message in statuses] == ([] if source == "cached" else [expected])


@pytest.mark.asyncio
async def test_memory_write_backlog_is_logged(connector, monkeypatch):
    from main_logic import cross_server

    monkeypatch.setattr(cross_server, "MEMORY_LANE_BACKLOG_WARN", 2)
    warnings = []
    monkeypatch.setattr(cross_server.logger, "warning", lambda msg, *a, **k: warnings.append(msg))
    memory = _Memory(blocked={"cache"})
    queue, _ = connector(memory)

    for i in range(4):
        for item in _turn(f"u{i}", f"a{i}"):
            queue.put_nowait(item)
    await _until(lambda: any("积压" in w for w in warnings))
    memory.release.set()


@pytest.mark.asyncio
@pytest.mark.parametrize("mode", ["hot_reset", "session_end_tail", "session_end_empty", "cache"])
async def test_drain_timeout_reports_the_write_in_flight(monkeypatch, mode):
    from main_logic import cross_server

    endpoint = "cache" if mode == "cache" else "settle"
    monkeypatch.setattr(cross_server, "MEMORY_LANE_DRAIN_TIMEOUT_S", 0.1)
    warnings = []
    monkeypatch.setattr(cross_server.logger, "warning", lambda msg, *a, **k: warnings.append(msg))
    memory = _Memory(blocked={endpoint})
    monkeypatch.setattr(cross_server, "_post_memory_server", memory)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", AsyncMock(return_value=True))
    queue = asyncio.Queue()
    statuses = []
    task = asyncio.create_task(cross_server.run_sync_connector(
        queue, "Lan", config={"bullet": False}, status_callback=statuses.append,
    ))
    try:
        if mode != "session_end_empty":
            queue.put_nowait(_user("u1"))
        terminal = "renew session" if mode == "hot_reset" else "session end"
        end = {"type": "system", "data": terminal}
        if mode == "cache":
            end["_after_memory_settlement"] = lambda: None
        queue.put_nowait(end)
        await _until(lambda: memory.endpoints() == [endpoint])
    finally:
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await asyncio.wait_for(task, 2)
    assert memory.endpoints() == [endpoint]
    expected = ["MEMORY_WRITE_UNKNOWN"] if mode in {"session_end_tail", "cache"} else []
    assert [json.loads(message)["code"] for message in statuses] == expected
    # Only the language reset has a cleanup barrier queued behind the write.
    queued = int(mode == "cache")
    assert any(f"执行中 1 个，排队中 {queued} 个，待补写 0 批" in w for w in warnings)


@pytest.mark.asyncio
async def test_memory_flush_resolves_after_the_writes_queued_before_it(connector):
    memory = _Memory(blocked={"settle"})
    queue, _ = connector(memory)
    done = asyncio.get_running_loop().create_future()

    queue.put_nowait(_user("u1"))
    queue.put_nowait({"type": "system", "data": "renew session"})
    for item in _turn("u2", "a2"):
        queue.put_nowait(item)
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await _until(lambda: memory.endpoints() == ["settle"])
    await asyncio.sleep(0.02)
    assert not done.done()

    memory.release.set()
    assert await asyncio.wait_for(done, 1) is True
    assert memory.endpoints() == ["settle", "cache"]
    assert memory.detaileds == [True, None]


@pytest.mark.asyncio
async def test_discard_retry_retains_platform_owner_memory_source(connector):
    memory = _Memory()
    queue, _ = connector(memory)
    user = _user("owner question")
    user["data"]["source"] = "platform_owner"
    reply = _reply("discarded")
    reply["data"]["metadata"] = {"source": "platform_owner"}
    retry = _reply("final reply")
    retry["data"]["metadata"] = {"source": "platform_owner"}
    for item in [user, reply, {"type": "system", "data": "response_discarded_clear"},
                 retry, {"type": "system", "data": "turn end"}]:
        queue.put_nowait(item)
    await _until(lambda: memory.endpoints() == ["cache"])
    history = memory.posts[0][1]
    assistants = [m for m in history if m["role"] == "assistant"]
    assert len(assistants) == 1
    assert "final reply" in assistants[0]["content"][0]["text"]
    assert assistants[0]["metadata"]["source"] == "platform_owner"
    assert len([m for m in history if m["role"] == "user"]) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("platform_first", [True, False])
@pytest.mark.parametrize("source_form", ["source", "metadata"])
async def test_textless_turn_preserves_platform_desktop_source_boundary(connector, platform_first, source_form):
    from memory.message_sources import is_platform_owner_memory_message
    memory = _Memory()
    queue, _ = connector(memory)
    qq = _user("QQ owner fact")
    qq["data"][source_form] = "platform_owner" if source_form == "source" else {"sources": ["platform_owner"]}
    desktop = _user("desktop fact")
    first, second = (qq, desktop) if platform_first else (desktop, qq)
    reply = _reply("answer")
    if not platform_first:
        reply["data"]["metadata"] = {"source": "platform_owner"}
    for item in [first, {"type": "system", "data": "turn end"}, second, reply,
                 {"type": "system", "data": "turn end"}]:
        queue.put_nowait(item)
    done = asyncio.get_running_loop().create_future()
    queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": done})
    await asyncio.wait_for(done, 1)
    users = [m for m in memory.posts[-1][1] if m["role"] == "user"]
    assert len(users) == 2
    assert _texts(users) == (["QQ owner fact", "desktop fact"] if platform_first else ["desktop fact", "QQ owner fact"])
    assert [is_platform_owner_memory_message(m) for m in users] == [platform_first, not platform_first]


@pytest.mark.asyncio
@pytest.mark.parametrize("has_tail", [True, False])
@pytest.mark.parametrize("refusal", [
    (False, "read-only", {"error_code": "recent_write_fenced"}),
    (False, "full", {"error_code": "recent_pending_full"}),
    httpx.ConnectError("offline"),
])
async def test_memory_flush_reports_blocked_renewal_until_sent(connector, has_tail, refusal):
    memory = _Memory(results={"settle": [refusal, refusal, (True, "", {})]})
    queue, _ = connector(memory)
    if has_tail:
        queue.put_nowait(_user("tail"))
    queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "old"})

    assert await _flush_memory(queue) is False
    assert memory.endpoints() == ["settle", "settle"]
    assert await _flush_memory(queue) is True
    assert await _flush_memory(queue) is True
    assert memory.posts == [memory.posts[0]] * 3
    assert memory.options == [(10.0, True, "old")] * 3
    assert memory.detaileds == [True] * 3
