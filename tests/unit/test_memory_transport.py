# Copyright 2025-2026 Project N.E.K.O. Team
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
#     http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

"""Wire, ownership, timeout and shutdown parity of the history POST adapter."""

from __future__ import annotations

import asyncio
import contextvars
import json
from contextlib import contextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock
from urllib.parse import quote

import httpx2 as httpx
import pytest
from starlette.requests import Request
from starlette.responses import JSONResponse, Response

from main_logic import cross_server, memory_transport
from utils.http.merged_transport import pending_requests
from utils.merged_runtime import bind_merged_runtime

pytestmark = [pytest.mark.unit, pytest.mark.asyncio]


@pytest.fixture(autouse=True)
def _opt_in(monkeypatch):
    monkeypatch.delenv("NEKO_INTERNAL_HTTP_TRANSPORT", raising=False)
    monkeypatch.setenv("NEKO_MEMORY_TRANSPORT", "inprocess")
    # Direct-path tests must not quietly make a real network request.
    monkeypatch.setattr(cross_server, "get_internal_http_client", Mock(side_effect=AssertionError("unexpected HTTP")))


@contextmanager
def _merged(app, *, ready=True, port=None):
    state = SimpleNamespace(tasks=set())
    server = SimpleNamespace(started=True, should_exit=False, server_state=state)
    with bind_merged_runtime(
        [(app, port or cross_server.MEMORY_SERVER_PORT, "Memory")],
        {"Memory": server},
        stopping=lambda: False,
    ) as binding:
        if ready:
            binding.mark_ready({"Memory": asyncio.current_task()})
        yield server


def _http(monkeypatch):
    client = SimpleNamespace(post=AsyncMock(return_value=httpx.Response(200, json={"via": "http"})))
    monkeypatch.setattr(cross_server, "get_internal_http_client", lambda: client)
    return client


async def _post(endpoint="cache", *, timeout=2.0):
    return await cross_server._post_memory_server(endpoint, "Lan", [], timeout_s=timeout)


@pytest.mark.parametrize("mode", [None, "", "auto", "inprocess"])
async def test_ready_history_prefers_local_delivery(monkeypatch, mode):
    if mode is None:
        monkeypatch.delenv("NEKO_MEMORY_TRANSPORT")
    else:
        monkeypatch.setenv("NEKO_MEMORY_TRANSPORT", mode)
    with _merged(JSONResponse({"via": "local"})):
        assert await _post() == (True, "", {"via": "local"})


@pytest.mark.parametrize("reason", [
    "http", "internal_http", "typo", "separate", "starting", "stopping", "other_port", "other_route",
])
async def test_http_override_or_without_a_matching_ready_service(monkeypatch, reason):
    client = _http(monkeypatch)
    app = AsyncMock()
    if reason in {"http", "typo"}:
        monkeypatch.setenv("NEKO_MEMORY_TRANSPORT", reason)
    if reason == "internal_http":
        monkeypatch.setenv("NEKO_INTERNAL_HTTP_TRANSPORT", "http")
    if reason == "separate":
        result = await _post()
    else:
        port = cross_server.MEMORY_SERVER_PORT + 1 if reason == "other_port" else None
        with _merged(app, ready=reason != "starting", port=port) as server:
            server.should_exit = reason == "stopping"
            result = await _post("other" if reason == "other_route" else "cache")
    assert result == (True, "", {"via": "http"})
    client.post.assert_awaited_once()
    assert client.post.await_args.kwargs == {"json": {"input_history": "[]"}, "timeout": 2.0}
    app.assert_not_awaited()


async def test_same_wire_payload_signing_and_context_isolation(monkeypatch):
    role = contextvars.ContextVar("test_scope", default="fresh")
    snapshot = {}
    name = "Lan #/猫"

    async def sign(request):
        snapshot["signed_path"] = request.url.raw_path
        request.headers["x-test-internal"] = "hook"

    async def app(scope, receive, send):
        request = Request(scope, receive)
        snapshot.update(
            role=role.get(), task=asyncio.current_task(), raw_path=scope["raw_path"],
            peer=scope["client"][0], port=scope["server"][1], body=await request.json(),
            signature=request.headers.get("x-test-internal"),
        )
        role.set("server")
        await JSONResponse({"status": "settled"})(scope, receive, send)

    monkeypatch.setattr(memory_transport, "internal_service_event_hooks", lambda: {"request": [sign]})
    token = role.set("private-client")
    history = [{"role": "user", "content": "fixture", cross_server._PROACTIVE_HISTORY_PARTS: ("x",)}]
    try:
        with _merged(app):
            result = await cross_server._post_memory_server(
                "settle", name, history, timeout_s=2.0, detailed=False, summary_in_background=True,
                language="ja", render_language="zh-TW", boundary_id="b", recent_context="ctx",
            )
        assert role.get() == "private-client"
    finally:
        role.reset(token)
    assert result == (True, "", {"status": "settled"})
    assert snapshot["task"] is not asyncio.current_task()
    assert snapshot["role"] == "fresh"
    assert snapshot["peer"] == "127.0.0.1"
    assert snapshot["port"] == cross_server.MEMORY_SERVER_PORT
    assert snapshot["signature"] == "hook"
    assert snapshot["signed_path"] == snapshot["raw_path"] == f"/settle/{quote(name, safe='')}".encode()
    body = snapshot["body"]
    assert json.loads(body.pop("input_history")) == [{"role": "user", "content": "fixture"}]
    assert body == {
        "detailed": False, "summary_in_background": True, "language": "ja",
        "boundary_id": "b", "recent_context": "ctx",
    }
    assert cross_server._PROACTIVE_HISTORY_PARTS in history[0]


@pytest.mark.parametrize(("status", "body", "ok", "detail", "result"), [
    (200, b'{"status":"cached"}', True, "", {"status": "cached"}),
    (204, b"", True, "", {}),
    (200, b'{"status":"error","message":"no"}', False, "no", {"status": "error", "message": "no"}),
    (200, b"[]", False, "unexpected response type", {}),
    (200, b"invalid", False, "non-JSON", {}),
    (409, b'{"error_code":"other"}', False, "HTTP 409", {"http_status": 409}),
    (503, b"busy", False, "HTTP 503", {"http_status": 503}),
])
async def test_asgi_responses_use_one_existing_decoder(status, body, ok, detail, result):
    with _merged(Response(body, status_code=status)):
        actual, error, payload = await _post()
    assert actual is ok and error.startswith(detail) and payload == result


@pytest.mark.parametrize("guard", ["character_publication_fenced", "storage_startup_blocked"])
async def test_real_memory_middleware_is_not_bypassed(monkeypatch, guard):
    from app.memory_server import runtime

    monkeypatch.setattr(runtime, "_memory_runtime_init_completed", True)
    monkeypatch.setattr(runtime, "_memory_storage_blocked_after_init", guard == "storage_startup_blocked")
    monkeypatch.setattr(runtime, "get_storage_startup_blocking_reason", lambda config: "blocked")
    monkeypatch.setattr(runtime, "_begin_character_request", lambda name: None)
    with _merged(runtime.app):
        ok, error, result = await _post("settle")
    assert not ok and "HTTP 409" in error
    assert result == {"http_status": 409, "error_code": guard}


async def test_shutdown_during_signing_can_fall_back_before_dispatch(monkeypatch):
    client = _http(monkeypatch)
    app = AsyncMock()
    with _merged(app) as server:
        async def begin_shutdown(request):
            server.should_exit = True

        monkeypatch.setattr(memory_transport, "internal_service_event_hooks", lambda: {"request": [begin_shutdown]})
        assert await _post() == (True, "", {"via": "http"})
    app.assert_not_awaited()
    client.post.assert_awaited_once()
    assert not server.server_state.tasks


def _assert_private_warning(caplog, phase, error_type):
    records = [r for r in caplog.records if r.name == memory_transport.__name__]
    assert len(records) == 1
    record, = records
    assert record.levelname == "WARNING"
    assert record.args == (phase, error_type)
    assert record.getMessage() == f"Memory history transport failed (phase={phase}, type={error_type})"
    assert record.exc_info is None and record.exc_text is None and record.stack_info is None


@pytest.mark.parametrize("completed", [False, True])
async def test_detached_asgi_failure_is_reported_once_without_request_data(caplog, completed):
    entered, release = asyncio.Event(), asyncio.Event()

    async def app(scope, receive, send):
        if completed:
            await JSONResponse({"status": "cached"})(scope, receive, send)
        entered.set()
        await release.wait()
        raise ValueError("private failure", scope["path"])

    with _merged(app) as server:
        caller = asyncio.create_task(cross_server._post_memory_server(
            "cache", "private-name", [{"content": "private-input"}], timeout_s=3,
        ))
        try:
            async with asyncio.timeout(4):
                await entered.wait()
                pending, = server.server_state.tasks
                if completed:
                    assert await caller == (True, "", {"status": "cached"})
                else:
                    caller.cancel()
                    with pytest.raises(asyncio.CancelledError):
                        await caller
                assert not pending.done()
                release.set()
                await asyncio.wait({pending})
        finally:
            release.set()
            await asyncio.gather(caller, *server.server_state.tasks, return_exceptions=True)
    assert not server.server_state.tasks
    _assert_private_warning(caplog, "after_response" if completed else "before_headers", "ValueError")


async def test_second_terminal_body_does_not_complete_the_receipt_twice(caplog):
    completed = []

    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 204, "headers": []})
        for _ in range(2):
            await send({"type": "http.response.body", "body": b""})
        completed.append(True)

    # A permissive downstream send isolates the completion future from HTTPX's
    # independent ASGI protocol validation.
    with _merged(app):
        request = memory_transport._Request(
            app, cross_server.MEMORY_SERVER_PORT, memory_transport.current_merged_runtime(),
            asyncio.get_running_loop().time() + 2,
        )
        await request._serve({}, AsyncMock(), AsyncMock())
    assert completed == [True]
    assert not [r for r in caplog.records if r.name == memory_transport.__name__]


async def test_a_late_application_error_cannot_become_a_pre_send_retry(caplog):
    calls = []

    async def app(scope, receive, send):
        calls.append(scope["path"])
        # The application may have written the turn before a downstream call fails.
        raise httpx.ConnectError("unrelated dependency")

    with _merged(app):
        ok, detail, result = await _post()
    assert not ok and detail.startswith("HTTP 500") and result == {"http_status": 500}
    assert calls == ["/cache/Lan"]
    _assert_private_warning(caplog, "before_headers", "ConnectError")


async def test_partial_2xx_is_never_a_success(caplog):
    async def app(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": []})
        raise RuntimeError("interrupted reply")

    with _merged(app), pytest.raises(httpx.RemoteProtocolError) as failure:
        await _post()
    assert failure.value.__cause__ is None and failure.value.__context__ is None
    _assert_private_warning(caplog, "after_headers", "RuntimeError")


@pytest.mark.parametrize("reason", ["timeout", "caller", "server"])
async def test_inflight_request_is_owned_by_server_drain(reason):
    entered, release, completed = asyncio.Event(), asyncio.Event(), asyncio.Event()

    async def app(scope, receive, send):
        entered.set()
        await release.wait()
        completed.set()
        await JSONResponse({"status": "cached"})(scope, receive, send)

    with _merged(app) as server:
        tasks = server.server_state.tasks
        caller = asyncio.create_task(_post(timeout=0.5 if reason == "timeout" else 3))
        try:
            async with asyncio.timeout(5):
                await entered.wait()
                assert len(tasks) == 1 and caller not in tasks
                request = next(iter(tasks))
                if reason == "server":
                    request.cancel()
                    with pytest.raises(httpx.ReadError):
                        await caller
                    assert request.cancelled()
                else:
                    if reason == "caller":
                        caller.cancel()
                    with pytest.raises(asyncio.CancelledError if reason == "caller" else httpx.ReadTimeout):
                        await caller
                    assert request in tasks and not request.done()
                    release.set()
                    await request
                    assert completed.is_set()
                await asyncio.sleep(0)
                assert not tasks and request not in pending_requests
        finally:
            release.set()
            await asyncio.gather(caller, *tasks, return_exceptions=True)


async def test_cancel_before_admission_never_writes_even_if_hook_ignores_cancellation(monkeypatch):
    signing = asyncio.Event()
    hook_exited = asyncio.Event()
    app = AsyncMock()

    async def slow_hook(request):
        signing.set()
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            hook_exited.set()

    monkeypatch.setattr(memory_transport, "internal_service_event_hooks", lambda: {"request": [slow_hook]})
    with _merged(app) as server:
        caller = asyncio.create_task(_post())
        try:
            async with asyncio.timeout(3):
                await signing.wait()
                caller.cancel()
                with pytest.raises(asyncio.CancelledError):
                    await caller
                await hook_exited.wait()
                await asyncio.gather(*pending_requests, return_exceptions=True)
        finally:
            caller.cancel()
            await asyncio.gather(caller, return_exceptions=True)
    assert not server.server_state.tasks
    app.assert_not_awaited()


async def test_inprocess_lane_orders_real_cache_settle_and_later_flush(tmp_path, monkeypatch):
    """Hold a real settlement before its guard while a new live turn is forwarded."""
    from app.memory_server import runtime
    from tests.unit.test_settle_summary_preemption import _read_recent
    from tests.unit.test_sync_connector_memory_lane import _memory_routes, _turn, _until, _user
    from utils.cloudsave_runtime import fence

    monkeypatch.setattr(fence, "get_root_mode", lambda _: fence.ROOT_MODE_NORMAL)
    paths = []
    entered, release = asyncio.Event(), asyncio.Event()

    async def app(scope, receive, send):
        path = scope["path"]
        paths.append(path)
        if path == "/settle/Lan":
            entered.set()
            await release.wait()
        await runtime.app(scope, receive, send)

    turn_check = AsyncMock(return_value=True)
    monkeypatch.setattr(cross_server, "_publish_turn_check_with_fallback", turn_check)
    async with _memory_routes(tmp_path, monkeypatch) as manager:
        monkeypatch.setattr(cross_server, "get_internal_http_client", Mock(side_effect=AssertionError("unexpected HTTP")))
        queue = asyncio.Queue()
        with _merged(app) as server:
            connector = asyncio.create_task(cross_server.run_sync_connector(queue, "Lan", config={"bullet": False}))
            try:
                for item in _turn("fixture-one", "one") + [_user("fixture-tail")]:
                    queue.put_nowait(item)
                queue.put_nowait({"type": "system", "data": "renew session", "boundary_id": "first"})
                async with asyncio.timeout(15):
                    await entered.wait()
                for item in _turn("fixture-two", "two"):
                    queue.put_nowait(item)
                flushed = asyncio.get_running_loop().create_future()
                queue.put_nowait({"type": "system", "data": "memory flush", "_memory_flush_done": flushed})
                await _until(lambda: turn_check.await_count == 2, timeout=5)
                assert paths == ["/cache/Lan", "/settle/Lan"]
                assert not flushed.done()
                release.set()
                # Verify ordering, independent of cold on-disk cache timings.
                async with asyncio.timeout(15):
                    assert await flushed
                assert paths == ["/cache/Lan", "/settle/Lan", "/cache/Lan"]
                saved = await asyncio.to_thread(_read_recent, manager, "Lan")
                # Persisted turns may include a locale-dependent timestamp.
                turns = "\n".join(str(msg.content) for msg in saved)
                assert turns.index("fixture-one") < turns.index("fixture-tail") < turns.index("fixture-two")
                assert all(turns.count(tag) == 1 for tag in ("fixture-one", "fixture-tail", "fixture-two"))
                assert runtime.time_manager.astore_conversation.await_count == 2
                assert runtime.time_manager.astore_conversation_strict.await_count == 1
            finally:
                release.set()
                connector.cancel()
                await asyncio.gather(connector, return_exceptions=True)
                async with asyncio.timeout(3):
                    await asyncio.gather(*server.server_state.tasks, return_exceptions=True)


@pytest.mark.parametrize("shutdown", [False, True])
async def test_complete_response_returns_before_the_server_finishes_cleanup(shutdown):
    release = asyncio.Event()

    async def app(scope, receive, send):
        await JSONResponse({"status": "cached"})(scope, receive, send)
        await release.wait()

    with _merged(app) as server:
        tasks = server.server_state.tasks
        try:
            assert await _post(timeout=1) == (True, "", {"status": "cached"})
            assert len(tasks) == 1
            pending = next(iter(tasks))
            assert not pending.done()
            if shutdown:
                pending.cancel()
        finally:
            release.set()
            await asyncio.gather(*tasks, return_exceptions=True)
        assert not tasks
        assert pending.cancelled() == shutdown


async def test_old_transport_cannot_enter_a_new_launcher_using_the_same_app_and_port(monkeypatch):
    client = _http(monkeypatch)
    app = AsyncMock()
    port = cross_server.MEMORY_SERVER_PORT
    with _merged(app):
        selected = memory_transport.memory_history_transport("cache", port, cross_server.get_internal_http_client)
    with _merged(app), pytest.raises(httpx.ConnectError, match="generation"):
        await selected.post(f"http://127.0.0.1:{port}/cache/Lan", json={}, timeout=2)
    app.assert_not_awaited()
    client.post.assert_not_awaited()


async def test_timeout_before_admission_is_safe_to_retry(monkeypatch):
    app = AsyncMock()
    finished = asyncio.Event()

    async def slow_sign(request):
        try:
            await asyncio.Event().wait()
        except asyncio.CancelledError:
            finished.set()  # Returning from a cancelled hook must not dispatch the expired write.

    monkeypatch.setattr(memory_transport, "internal_service_event_hooks", lambda: {"request": [slow_sign]})
    with _merged(app) as server:
        with pytest.raises(httpx.ConnectTimeout) as result:
            await _post(timeout=0.05)
        assert isinstance(result.value, cross_server._MEMORY_PRE_SEND_ERRORS)
        async with asyncio.timeout(2):
            await finished.wait()
            await asyncio.gather(*pending_requests, return_exceptions=True)
    app.assert_not_awaited()
    assert not server.server_state.tasks


async def test_expired_budget_never_admits_a_write():
    app = AsyncMock()
    with _merged(app), pytest.raises(httpx.ConnectTimeout):
        await _post(timeout=0)
    await asyncio.gather(*pending_requests, return_exceptions=True)
    app.assert_not_awaited()


async def test_request_hook_failure_is_not_a_reason_to_retry_without_it(monkeypatch):
    app = AsyncMock()
    client = _http(monkeypatch)

    async def fail(request):
        raise httpx.RequestError("request preparation failed", request=request)

    monkeypatch.setattr(memory_transport, "internal_service_event_hooks", lambda: {"request": [fail]})
    with _merged(app), pytest.raises(httpx.RequestError, match="preparation failed"):
        await _post()
    app.assert_not_awaited()
    client.post.assert_not_awaited()
