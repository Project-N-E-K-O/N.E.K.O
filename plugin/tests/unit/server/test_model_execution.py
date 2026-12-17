from __future__ import annotations

import asyncio
from copy import deepcopy
from types import SimpleNamespace

import pytest

from plugin.server.domain.model_config import ModelSlot
from plugin.server.model_gateway.errors import ModelGatewayError
from plugin.server.model_gateway.execution import ModelExecutor, ResolvedModelCall
from plugin.server.model_gateway.request import prepare_chat_request


pytestmark = pytest.mark.plugin_unit

USAGE = {"prompt_tokens": 7, "completion_tokens": 3, "total_tokens": 10}
DONE = b"data: [DONE]\n\n"


def slot(model="primary", **updates):
    return ModelSlot.model_validate({
        "name": model, "protocol": "openai_chat", "base_url": "https://models.test/v1",
        "model": model, "capabilities": ["text", "streaming"], **updates,
    })


def call(primary=None, fallback=None):
    return ResolvedModelCall(
        "test_plugin", "analysis", "slot_" + "a" * 32, primary or slot(),
        "slot_" + "b" * 32 if fallback is not None else None, fallback,
    )


def body(**updates):
    return {"model": "analysis", "messages": [{"role": "user", "content": "hello"}], **updates}


class Recorder:
    def __init__(self):
        self.requests = []
        self.entered = asyncio.Event()
        self.gate = None
        self.error = None

    async def record_request(self, request):
        self.entered.set()
        if self.gate is not None:
            await self.gate.wait()
        if self.error:
            raise self.error
        self.requests.append(deepcopy(request))


class Gateway:
    def __init__(self, complete=None, stream=None):
        self.on_complete = complete
        self.on_stream = stream
        self.calls = []
        self.started = asyncio.Event()
        self.closed = asyncio.Event()

    async def complete(self, model_slot, request, *, observation, before_send=None):
        prepare_chat_request(model_slot, request)
        if before_send is not None:
            await before_send()
        self.calls.append(model_slot.model)
        observation.upstream_started = True
        self.started.set()
        try:
            if self.on_complete is not None:
                return await self.on_complete(model_slot, request, observation)
            observation.observe(USAGE, reported=True)
            return {"model": request["model"], "usage": USAGE}
        finally:
            self.closed.set()

    async def stream(self, model_slot, request, *, observation, before_send=None):
        prepare_chat_request(model_slot, request)
        if before_send is not None:
            await before_send()
        self.calls.append(model_slot.model)
        observation.upstream_started = True
        self.started.set()
        try:
            if self.on_stream is not None:
                upstream = self.on_stream(model_slot, request, observation)
                try:
                    async for chunk in upstream:
                        yield chunk
                finally:
                    await upstream.aclose()
            else:
                yield b"first"
                observation.observe(USAGE, reported=True)
                yield DONE
        finally:
            self.closed.set()


async def stalled(*_args):
    await asyncio.Event().wait()


async def wait_until(predicate):
    async with asyncio.timeout(1):
        while not predicate():
            await asyncio.sleep(0)


async def test_success_has_one_request_and_one_upstream_attempt():
    recorder = Recorder()
    executor = ModelExecutor(Gateway(), recorder)
    result = await executor.complete(call(), body())
    assert result["usage"] == USAGE
    assert len(recorder.requests) == 1
    request = recorder.requests[0]
    assert request["plugin_id"] == "test_plugin"
    assert request["usage_id"] == "analysis"
    assert request["status"] == "success"
    assert request["error_code"] is None
    assert isinstance(request["started_at"], float)
    assert request["started_at"] > 0
    assert request["duration_ms"] >= 0
    assert len(request["request_id"]) == 32
    attempt, = request["attempts"]
    assert attempt["upstream_started"] is True
    assert attempt["usage"] == USAGE
    assert attempt["usage_status"] == "reported"
    assert attempt["model"] == "primary"
    await executor.aclose()


@pytest.mark.parametrize("code", [
    "upstream_connection_error", "upstream_timeout", "upstream_rate_limited", "upstream_error",
])
async def test_only_one_fallback_attempt_and_each_usage_is_retained(code):
    async def execute(model_slot, _request, observation):
        observation.observe(USAGE, reported=True)
        if model_slot.model == "primary":
            raise ModelGatewayError(code, "failure", 502)
        return {"ok": True}

    recorder = Recorder()
    gateway = Gateway(complete=execute)
    executor = ModelExecutor(gateway, recorder)
    assert await executor.complete(call(fallback=slot("backup")), body()) == {"ok": True}
    assert gateway.calls == ["primary", "backup"]
    request, = recorder.requests
    assert request["status"] == "success"
    assert len(request["attempts"]) == 2
    assert request["attempts"][0]["error_code"] == code
    assert all(attempt["usage"] == USAGE for attempt in request["attempts"])
    assert request["attempts"][0]["attempt_id"] != request["attempts"][1]["attempt_id"]


@pytest.mark.parametrize("code", [
    "upstream_authentication_failed", "upstream_request_rejected", "invalid_upstream_response",
    "incomplete_upstream_stream", "unsupported_parameter", "upstream_redirect_rejected",
])
async def test_permanent_errors_do_not_fallback(code):
    async def fail(*_args):
        raise ModelGatewayError(code, "failure", 502)

    recorder = Recorder()
    gateway = Gateway(complete=fail)
    with pytest.raises(ModelGatewayError, match="failure"):
        await ModelExecutor(gateway, recorder).complete(call(fallback=slot("backup")), body())
    assert gateway.calls == ["primary"]
    assert recorder.requests[0]["error_code"] == code


async def test_fallback_failure_is_final_without_following_its_fallback():
    async def fail(*_args):
        raise ModelGatewayError("upstream_error", "failure", 502)

    gateway = Gateway(complete=fail)
    recorder = Recorder()
    fallback = slot("backup", fallback_slot_id="slot_" + "c" * 32)
    executor = ModelExecutor(gateway, recorder)
    with pytest.raises(ModelGatewayError):
        await executor.complete(call(fallback=fallback), body())
    assert gateway.calls == ["primary", "backup"]
    await executor.aclose()
    assert len(recorder.requests[0]["attempts"]) == 2


async def test_validation_failure_is_recorded_without_upstream_usage():
    recorder = Recorder()
    gateway = Gateway()
    with pytest.raises(ModelGatewayError):
        await ModelExecutor(gateway, recorder).complete(call(fallback=slot("backup")), body(audio={}))
    assert not gateway.calls
    attempt, = recorder.requests[0]["attempts"]
    assert attempt["upstream_started"] is False
    assert attempt["usage_status"] == "unknown"
    assert attempt["usage"] is None


async def test_fallback_cannot_drop_declared_slot_capabilities():
    async def fail(*_args):
        raise ModelGatewayError("upstream_error", "failure", 502)

    recorder = Recorder()
    gateway = Gateway(complete=fail)
    resolved = call(slot(capabilities=["text", "image_input"]), slot("backup", capabilities=["text"]))
    with pytest.raises(ModelGatewayError) as error:
        await ModelExecutor(gateway, recorder).complete(resolved, body())
    assert error.value.code == "model_capability_mismatch"
    assert gateway.calls == ["primary"]


async def test_total_deadline_covers_upstream_and_records_partial_usage():
    async def timeout(_slot, _request, observation):
        observation.observe(USAGE)
        await stalled()

    recorder = Recorder()
    gateway = Gateway(complete=timeout)
    with pytest.raises(ModelGatewayError) as error:
        await ModelExecutor(gateway, recorder).complete(call(slot(timeout_seconds=0.04)), body())
    assert error.value.code == "gateway_timeout"
    assert error.value.status_code == 504
    assert gateway.closed.is_set()
    request, = recorder.requests
    assert request["status"] == "timeout"
    attempt, = request["attempts"]
    assert attempt["status"] == "timeout"
    assert attempt["error_code"] == "gateway_timeout"
    assert attempt["usage"] == USAGE
    assert attempt["usage_status"] == "partial"


class _AsyncioProxy:
    def __init__(self, **overrides):
        self._overrides = overrides

    def __getattr__(self, name):
        if name in self._overrides:
            return self._overrides[name]
        return getattr(asyncio, name)


async def test_fallback_shares_primary_deadline():
    async def execute(model_slot, _request, _observation):
        if model_slot.model == "primary":
            raise ModelGatewayError("upstream_timeout", "failure", 504)
        await stalled()

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=execute), recorder)
    try:
        with pytest.raises(ModelGatewayError) as error:
            await asyncio.wait_for(
                executor.complete(call(slot(timeout_seconds=0.15), slot("backup", timeout_seconds=10.0)), body()),
                timeout=5.0,
            )
    finally:
        await executor.aclose()
    assert error.value.code == "gateway_timeout"
    request, = recorder.requests
    assert request["duration_ms"] < 5000
    assert len(request["attempts"]) == 2
    assert [attempt["model"] for attempt in request["attempts"]] == ["primary", "backup"]
    assert request["attempts"][1]["status"] == "timeout"
    assert request["attempts"][1]["error_code"] == "gateway_timeout"


async def test_fallback_deducts_primary_elapsed_time_from_shared_deadline(monkeypatch):
    from plugin.server.model_gateway import execution

    loop = asyncio.get_running_loop()
    deadlines: list[float] = []
    real_timeout_at = asyncio.timeout_at

    def record_timeout_at(when):
        if when is not None:
            deadlines.append(when)
        return real_timeout_at(when)

    monkeypatch.setattr(execution, "asyncio", _AsyncioProxy(timeout_at=record_timeout_at))

    primary_started = 0.0
    primary_raised = 0.0
    backup_started = 0.0

    async def execute(model_slot, _request, _observation):
        nonlocal primary_started, primary_raised, backup_started
        if model_slot.model == "primary":
            primary_started = loop.time()
            # Ensure the monotonic loop clock advances even on coarse Windows (~15.6 ms) timers.
            while loop.time() - primary_started < 0.05:
                await asyncio.sleep(0.01)
            primary_raised = loop.time()
            raise ModelGatewayError("upstream_timeout", "failure", 504)
        backup_started = loop.time()
        return {"ok": True}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=execute), recorder)
    try:
        result = await executor.complete(
            call(slot(timeout_seconds=30.0), slot("backup", timeout_seconds=120.0)),
            body(),
        )
    finally:
        await executor.aclose()

    assert result == {"ok": True}
    # Expected non-None timeout_at calls: [primary outer deadline, primary 2/3 cutoff, fallback outer deadline].
    assert len(deadlines) == 3
    primary_deadline, primary_cutoff, fallback_deadline = deadlines
    assert primary_cutoff < primary_deadline
    # Without after_attempt pausing the clock, the fallback deadline stays pinned to the
    # original request deadline (within the synchronous handoff window between attempts)
    # rather than resetting to a fresh primary timeout or switching to backup.timeout_seconds.
    handoff_window = max(0.0, backup_started - primary_raised)
    assert primary_raised - primary_started >= 0.05
    assert primary_deadline - 1e-6 <= fallback_deadline <= primary_deadline + handoff_window + 1e-6


async def test_manual_fallback_skips_worker_thread_while_host_follow_resolves_off_loop(monkeypatch):
    from plugin.server.model_gateway import execution
    from plugin.server.infrastructure import host_model_slots

    to_thread_calls = []

    async def record_to_thread(func, *args, **kwargs):
        to_thread_calls.append(func)
        return await asyncio.to_thread(func, *args, **kwargs)

    monkeypatch.setattr(execution, "asyncio", _AsyncioProxy(to_thread=record_to_thread))

    async def execute(model_slot, _request, _observation):
        if model_slot.model == "primary":
            raise ModelGatewayError("upstream_timeout", "failure", 504)
        return {"model": model_slot.model}

    # Manual fallback is already materialized and must not pay for a worker-thread hop.
    executor = ModelExecutor(Gateway(complete=execute), Recorder())
    try:
        assert await executor.complete(call(slot(), slot("backup")), body()) == {"model": "backup"}
    finally:
        await executor.aclose()
    assert to_thread_calls == []

    # Host-follow fallback still resolves host credentials off the event loop.
    resolved_backup = slot("host-backup")
    monkeypatch.setattr(host_model_slots, "resolve_host_slot", lambda _slot: resolved_backup)
    host_backup = ModelSlot.model_validate({
        "name": "Host assist",
        "source": "host_follow",
        "host_api": "agent",
        "capabilities": ["text", "streaming"],
    })
    executor = ModelExecutor(Gateway(complete=execute), Recorder())
    try:
        assert await executor.complete(call(slot(), host_backup), body()) == {"model": "host-backup"}
    finally:
        await executor.aclose()
    assert len(to_thread_calls) == 1


async def test_stalled_primary_leaves_part_of_the_budget_for_fallback():
    async def execute(model_slot, _request, observation):
        if model_slot.model == "primary":
            await stalled()
        observation.observe(USAGE, reported=True)
        return {"model": "backup"}

    recorder = Recorder()
    gateway = Gateway(complete=execute)
    executor = ModelExecutor(gateway, recorder)
    assert await executor.complete(call(slot(timeout_seconds=0.3), slot("backup")), body()) == {"model": "backup"}
    assert gateway.calls == ["primary", "backup"]
    await executor.aclose()
    request, = recorder.requests
    assert request["status"] == "success"
    assert [(item["status"], item["error_code"]) for item in request["attempts"]] == [
        ("timeout", "upstream_timeout"), ("success", None),
    ]


async def test_primary_without_fallback_keeps_the_whole_budget():
    async def execute(*_args):
        await asyncio.sleep(0.45)
        return {"ok": True}

    executor = ModelExecutor(Gateway(complete=execute), Recorder())
    try:
        assert await executor.complete(call(slot(timeout_seconds=0.6)), body()) == {"ok": True}
    finally:
        await executor.aclose()


async def test_stream_primary_budget_only_limits_time_to_first_chunk():
    async def execute(_slot, _request, observation):
        yield b"first"
        await asyncio.sleep(0.5)
        observation.observe(USAGE, reported=True)
        yield DONE

    gateway = Gateway(stream=execute)
    executor = ModelExecutor(gateway, Recorder())
    try:
        stream = executor.stream(call(slot(timeout_seconds=0.6), slot("backup")), body(stream=True))
        assert [chunk async for chunk in stream] == [b"first", DONE]
        assert gateway.calls == ["primary"]
    finally:
        await executor.aclose()


async def test_stream_stalled_before_first_chunk_falls_back():
    async def execute(model_slot, _request, _observation):
        if model_slot.model == "primary":
            await stalled()
        yield b"backup"
        yield DONE

    gateway = Gateway(stream=execute)
    executor = ModelExecutor(gateway, Recorder())
    try:
        stream = executor.stream(call(slot(timeout_seconds=0.3), slot("backup")), body(stream=True))
        assert [chunk async for chunk in stream] == [b"backup", DONE]
        assert gateway.calls == ["primary", "backup"]
    finally:
        await executor.aclose()


async def test_queue_timeout_and_capacity_rejection_have_no_attempts():
    gateway = Gateway(complete=stalled)
    recorder = Recorder()
    executor = ModelExecutor(gateway, recorder, max_active=1, max_waiting=1)
    active = asyncio.create_task(executor.complete(call(), body()))
    await gateway.started.wait()
    waiting = asyncio.create_task(executor.complete(call(slot(timeout_seconds=0.05)), body()))
    await wait_until(lambda: executor._admitted == 2)
    with pytest.raises(ModelGatewayError) as busy:
        await executor.complete(call(), body())
    assert busy.value.code == "model_gateway_busy"
    assert busy.value.status_code == 429
    with pytest.raises(ModelGatewayError) as timeout:
        await waiting
    assert timeout.value.code == "gateway_timeout"
    assert gateway.calls == ["primary"]
    assert all(request["attempts"] == [] for request in recorder.requests)
    await executor.aclose()
    with pytest.raises(asyncio.CancelledError):
        await active
    assert recorder.requests[-1]["status"] == "cancelled"
    assert executor._admitted == 0


async def test_close_cancels_active_and_queued_and_rejects_new_requests():
    gateway = Gateway(complete=stalled)
    recorder = Recorder()
    executor = ModelExecutor(gateway, recorder, max_active=1, max_waiting=1)
    active = asyncio.create_task(executor.complete(call(), body()))
    await gateway.started.wait()
    waiting = asyncio.create_task(executor.complete(call(), body()))
    await wait_until(lambda: executor._admitted == 2)
    await executor.aclose()
    for task in (active, waiting):
        with pytest.raises(asyncio.CancelledError):
            await task
    assert len(recorder.requests) == 2
    assert sorted(len(item["attempts"]) for item in recorder.requests) == [0, 1]
    assert all(item["status"] == "cancelled" for item in recorder.requests)
    with pytest.raises(ModelGatewayError) as error:
        await executor.complete(call(), body())
    assert error.value.code == "model_gateway_unavailable"


async def test_close_before_runner_starts_still_accounts_for_the_request():
    recorder = Recorder()
    gateway = Gateway()
    executor = ModelExecutor(gateway, recorder)
    consumer = asyncio.create_task(executor.complete(call(), body()))
    # complete() schedules its owned runner after this task's next turn.
    await asyncio.sleep(0)
    await executor.aclose()
    with pytest.raises(ModelGatewayError) as error:
        await consumer
    assert error.value.code == "model_gateway_unavailable"
    assert not gateway.calls
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["attempts"] == []


async def test_complete_cancellation_does_not_wait_for_accounting_even_if_cancelled_twice():
    recorder = Recorder()
    recorder.gate = asyncio.Event()
    gateway = Gateway(complete=stalled)
    executor = ModelExecutor(gateway, recorder)
    consumer = asyncio.create_task(executor.complete(call(), body()))
    await gateway.started.wait()
    consumer.cancel()
    await recorder.entered.wait()
    consumer.cancel()
    await asyncio.sleep(0)
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(consumer, 0.5)
    assert recorder.requests == []
    recorder.gate.set()
    await executor.aclose()
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "cancelled"
    assert gateway.closed.is_set()
    await executor.aclose()


@pytest.mark.parametrize("failure", [RuntimeError("ledger unavailable"), asyncio.CancelledError()])
async def test_recording_failure_cannot_change_model_result(failure):
    recorder = Recorder()
    recorder.error = failure
    result = await ModelExecutor(Gateway(), recorder).complete(call(), body())
    assert result["usage"] == USAGE


async def test_stream_prefetch_and_body_consumption_can_use_different_tasks():
    recorder = Recorder()
    executor = ModelExecutor(Gateway(), recorder)
    stream = executor.stream(call(), body(stream=True))
    assert await asyncio.create_task(anext(stream)) == b"first"

    async def consume():
        return [chunk async for chunk in stream]

    assert await asyncio.create_task(consume()) == [DONE]
    assert recorder.requests[0]["status"] == "success"


async def test_done_is_delivered_before_slow_accounting_completes():
    recorder = Recorder()
    recorder.gate = asyncio.Event()
    gateway = Gateway()
    executor = ModelExecutor(gateway, recorder)
    stream = executor.stream(call(), body(stream=True))
    assert await anext(stream) == b"first"
    terminal = asyncio.create_task(anext(stream))
    await recorder.entered.wait()
    assert await asyncio.wait_for(terminal, 0.5) == DONE
    assert gateway.closed.is_set()
    assert recorder.requests == []
    recorder.gate.set()
    await stream.aclose()
    await executor.aclose()
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "success"


async def test_stream_fallback_discards_primary_chunks_not_yet_delivered():
    async def execute(model_slot, _request, observation):
        if model_slot.model == "primary":
            # No await: the producer fails before the waiting consumer wakes.
            yield b"discarded-primary"
            raise ModelGatewayError("upstream_error", "failure", 502)
        yield b"backup"
        observation.observe(USAGE, reported=True)
        yield DONE

    recorder = Recorder()
    gateway = Gateway(stream=execute)
    executor = ModelExecutor(gateway, recorder)
    output = [chunk async for chunk in executor.stream(call(fallback=slot("backup")), body(stream=True))]
    assert output == [b"backup", DONE]
    assert gateway.calls == ["primary", "backup"]
    await executor.aclose()
    assert len(recorder.requests[0]["attempts"]) == 2


async def test_stream_never_falls_back_after_prefetch_delivered_a_chunk():
    proceed = asyncio.Event()

    async def execute(_slot, _request, observation):
        yield b"primary"
        await proceed.wait()
        observation.observe(USAGE)
        raise ModelGatewayError("upstream_connection_error", "failure", 502)

    recorder = Recorder()
    gateway = Gateway(stream=execute)
    stream = ModelExecutor(gateway, recorder).stream(call(fallback=slot("backup")), body(stream=True))
    assert await anext(stream) == b"primary"
    proceed.set()
    with pytest.raises(ModelGatewayError) as error:
        await anext(stream)
    assert error.value.code == "upstream_connection_error"
    assert gateway.calls == ["primary"]
    assert recorder.requests[0]["attempts"][0]["usage_status"] == "partial"


async def test_backpressure_counts_toward_deadline_and_does_not_deadlock_error():
    async def execute(*_args):
        yield b"first"
        yield b"queued"
        yield b"blocked"

    recorder = Recorder()
    gateway = Gateway(stream=execute)
    stream = ModelExecutor(gateway, recorder).stream(call(slot(timeout_seconds=0.04)), body(stream=True))
    assert await anext(stream) == b"first"
    await recorder.entered.wait()
    assert await anext(stream) == b"queued"
    with pytest.raises(ModelGatewayError) as error:
        await anext(stream)
    assert error.value.code == "gateway_timeout"
    assert recorder.requests[0]["status"] == "timeout"
    assert gateway.closed.is_set()


async def test_stream_close_cancels_stalled_upstream_and_keeps_partial_usage():
    async def execute(_slot, _request, observation):
        observation.observe(USAGE)
        yield b"first"
        await stalled()

    recorder = Recorder()
    gateway = Gateway(stream=execute)
    stream = ModelExecutor(gateway, recorder).stream(call(), body(stream=True))
    assert await anext(stream) == b"first"
    await stream.aclose()
    assert gateway.closed.is_set()
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "cancelled"
    assert recorder.requests[0]["attempts"][0]["usage_status"] == "partial"


async def test_empty_bytes_do_not_prevent_fallback():
    async def execute(model_slot, _request, _observation):
        if model_slot.model == "primary":
            yield b""
            raise ModelGatewayError("upstream_error", "failure", 502)
        yield b"backup"
        yield DONE

    recorder = Recorder()
    stream = ModelExecutor(Gateway(stream=execute), recorder).stream(call(fallback=slot("backup")), body(stream=True))
    assert [chunk async for chunk in stream] == [b"backup", DONE]


@pytest.mark.parametrize("active, waiting", [(0, 1), (-1, 1), (1, -1), (True, 1), (1, 1.5)])
def test_invalid_concurrency_limits_are_rejected(active, waiting):
    with pytest.raises(ValueError):
        ModelExecutor(None, None, max_active=active, max_waiting=waiting)


async def test_accounting_queue_is_bounded_without_blocking_models(monkeypatch):
    from plugin.server.model_gateway import execution

    warnings = []
    monkeypatch.setattr(execution, "logger", SimpleNamespace(warning=lambda *args: warnings.append(args)))
    recorder = Recorder()
    recorder.gate = asyncio.Event()
    executor = ModelExecutor(Gateway(), recorder, max_pending_records=1)
    first = await executor.complete(call(), body())
    await recorder.entered.wait()
    second = await executor.complete(call(), body())
    third = await executor.complete(call(), body())
    assert first == second == third
    assert recorder.requests == []
    assert warnings  # Queue overflow must not silently discard usage.
    recorder.gate.set()
    await executor.aclose()
    assert len(recorder.requests) == 2  # One active write and one queued record.
    assert len({record["request_id"] for record in recorder.requests}) == 2


async def test_shutdown_drain_and_recorder_close_share_one_budget():
    class SlowRecorder(Recorder):
        def __init__(self):
            super().__init__()
            self.close_started = asyncio.Event()
            self.close_cancelled = asyncio.Event()

        async def aclose(self):
            self.close_started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.close_cancelled.set()

    recorder = SlowRecorder()
    recorder.gate = asyncio.Event()
    executor = ModelExecutor(Gateway(), recorder, accounting_flush_timeout_seconds=0.05)
    await executor.complete(call(), body())
    await recorder.entered.wait()
    started = asyncio.get_running_loop().time()
    await asyncio.wait_for(executor.aclose(), 0.5)
    assert asyncio.get_running_loop().time() - started < 0.3
    assert recorder.close_started.is_set()
    assert recorder.close_cancelled.is_set()
    assert recorder.requests == []
    await executor.aclose()  # Closing again never launches a second drain.


@pytest.mark.parametrize("options", [
    {"max_pending_records": 0}, {"max_pending_records": True},
    {"accounting_flush_timeout_seconds": -1}, {"accounting_flush_timeout_seconds": float("inf")},
])
def test_invalid_accounting_limits_are_rejected(options):
    with pytest.raises(ValueError):
        ModelExecutor(None, None, **options)


@pytest.mark.parametrize("failure", [OSError("disk failure"), asyncio.CancelledError()])
async def test_one_failed_record_does_not_abandon_the_accounting_queue(failure):
    class FailingOnce(Recorder):
        def __init__(self):
            super().__init__()
            self.gate = asyncio.Event()
            self.calls = 0

        async def record_request(self, request):
            self.calls += 1
            if self.calls == 1:
                self.entered.set()
                await self.gate.wait()
                raise failure
            self.requests.append(deepcopy(request))

    recorder = FailingOnce()
    executor = ModelExecutor(Gateway(), recorder)
    await executor.complete(call(), body())
    await recorder.entered.wait()
    await executor.complete(call(), body())
    recorder.gate.set()
    await executor.aclose()
    assert recorder.calls == 2
    assert len(recorder.requests) == 1


class _RecordingLogger:
    def __init__(self):
        self.warnings: list[tuple] = []

    def warning(self, message, *args):
        self.warnings.append((message, *args))


@pytest.fixture
def execution_log(monkeypatch):
    log = _RecordingLogger()
    monkeypatch.setattr("plugin.server.model_gateway.execution.logger", log)
    monkeypatch.setattr("plugin.server.model_gateway.execution._warned_drops", set())
    return log


def plugin_call(plugin_id, usage_id="analysis", fallback=None):
    return ResolvedModelCall(
        plugin_id, usage_id, "slot_" + "a" * 32, slot(),
        "slot_" + "b" * 32 if fallback is not None else None, fallback,
    )


async def test_dropped_temperature_warning_names_the_plugin_once_per_plugin_usage(execution_log):
    executor = ModelExecutor(Gateway(), Recorder())
    for _ in range(3):
        await executor.complete(plugin_call("weather_bot"), body(temperature=0.3))
    assert len(execution_log.warnings) == 1
    assert "weather_bot" in execution_log.warnings[0] and "analysis" in execution_log.warnings[0]
    # Usage ids are each plugin's own names: the same name in another plugin
    # still gets its own warning, as does another usage of the first plugin.
    await executor.complete(plugin_call("note_bot"), body(temperature=0.3))
    await executor.complete(plugin_call("weather_bot", "summary"), body(model="summary", temperature=0.3))
    assert [entry[1:] for entry in execution_log.warnings] == [
        ("weather_bot", "temperature", "analysis"),
        ("note_bot", "temperature", "analysis"),
        ("weather_bot", "temperature", "summary"),
    ]
    # Streaming requests are reported the same way.
    chunks = [chunk async for chunk in executor.stream(plugin_call("stream_bot"), body(stream=True, temperature=1))]
    assert chunks
    assert execution_log.warnings[-1][1] == "stream_bot"
    await executor.aclose()


async def test_no_warning_without_temperature_and_none_per_fallback_attempt(execution_log):
    async def execute(model_slot, _request, observation):
        if model_slot.model == "primary":
            raise ModelGatewayError("upstream_error", "failure", 502)
        return {"ok": True}

    gateway = Gateway(complete=execute)
    executor = ModelExecutor(gateway, Recorder())
    assert await executor.complete(plugin_call("quiet_bot", fallback=slot("backup")), body()) == {"ok": True}
    assert execution_log.warnings == []
    assert await executor.complete(plugin_call("weather_bot", fallback=slot("backup")), body(temperature=0.3)) == {"ok": True}
    assert gateway.calls[-2:] == ["primary", "backup"]
    assert len(execution_log.warnings) == 1
    await executor.aclose()


async def test_rejected_request_neither_warns_nor_uses_up_the_report(execution_log):
    executor = ModelExecutor(Gateway(), Recorder())
    # Invalid (no messages): rejected during preparation, before any send.
    with pytest.raises(ModelGatewayError):
        await executor.complete(plugin_call("weather_bot"), body(messages=[], temperature=0.3))
    assert execution_log.warnings == []
    # The first request that is actually sent still gets the warning.
    await executor.complete(plugin_call("weather_bot"), body(temperature=0.3))
    assert len(execution_log.warnings) == 1
    await executor.aclose()
    # A closed gateway rejects before any attempt: no warning either.
    with pytest.raises(ModelGatewayError):
        await executor.complete(plugin_call("late_bot"), body(temperature=0.3))
    dropped = [entry for entry in execution_log.warnings if "it was dropped" in entry[0]]
    assert [entry[1] for entry in dropped] == ["weather_bot"]


async def test_quota_rejection_neither_warns_nor_uses_up_the_report(execution_log):
    allow = False

    async def reserve_quota(_slot_id, _slot):
        if not allow:
            raise ModelGatewayError("agent_quota_exceeded", "quota", 429)

    def quota_call(plugin_id):
        return ResolvedModelCall(
            plugin_id, "analysis", "slot_" + "a" * 32, slot(), before_attempt=reserve_quota,
        )

    executor = ModelExecutor(Gateway(), Recorder())
    with pytest.raises(ModelGatewayError):
        await executor.complete(quota_call("weather_bot"), body(temperature=0.3))
    assert [entry for entry in execution_log.warnings if "it was dropped" in entry[0]] == []
    allow = True
    await executor.complete(quota_call("weather_bot"), body(temperature=0.3))
    assert [entry[1] for entry in execution_log.warnings if "it was dropped" in entry[0]] == ["weather_bot"]
    await executor.aclose()


async def test_native_cancel_during_after_attempt_completes_token_accounting_and_enqueues_record():
    """Native task.cancel() on _run while after_attempt is running must not drop token accounting or usage recording."""
    entered = asyncio.Event()
    release = asyncio.Event()
    recorded_tokens: list[tuple[str, dict]] = []

    async def blocking_after_attempt(slot_id, _slot, usage):
        recorded_tokens.append((slot_id, dict(usage)))
        entered.set()
        await release.wait()

    async def ok_complete(_slot, _body, observation):
        observation.upstream_started = True
        observation.observe(
            {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500},
            reported=True,
        )
        return {"choices": [{"message": {"content": "ok"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=ok_complete), recorder)
    model_call = ResolvedModelCall(
        "alpha", "analysis", "slot_" + "a" * 32, slot(), after_attempt=blocking_after_attempt,
    )
    run_task = executor._start(model_call, body())
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    # Cancel the _run task natively (same path as client disconnect / executor.aclose).
    run_task.cancel()
    await asyncio.sleep(0.02)
    assert not run_task.done(), "cancellation must wait for shielded after_attempt accounting to complete"

    release.set()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run_task, timeout=2.0)

    await executor.aclose()
    assert recorded_tokens == [
        ("slot_" + "a" * 32, {"prompt_tokens": 1200, "completion_tokens": 300, "total_tokens": 1500}),
    ]
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "success"
    assert recorder.requests[0]["attempts"][0]["usage"]["prompt_tokens"] == 1200


async def test_after_attempt_internal_cancelled_error_preserves_model_response_and_runs_remaining_hooks(execution_log):
    """An internal CancelledError raised by after_attempt must be logged as accounting failure without dropping the response."""
    hook_calls: list[tuple[str, dict]] = []

    async def flaky_after_attempt(slot_id, _slot, usage):
        hook_calls.append((slot_id, dict(usage)))
        if len(hook_calls) == 1:
            raise asyncio.CancelledError("internal accounting cancellation")

    async def fallback_complete(model_slot, _body, observation):
        observation.upstream_started = True
        if model_slot.model == "primary":
            observation.observe({"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}, reported=True)
            raise ModelGatewayError("upstream_error", "primary failed", 502)
        observation.observe({"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250}, reported=True)
        return {"choices": [{"message": {"content": "preserved"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=fallback_complete), recorder)
    model_call = ResolvedModelCall(
        "alpha",
        "analysis",
        "slot_" + "a" * 32,
        slot("primary"),
        "slot_" + "b" * 32,
        slot("backup"),
        after_attempt=flaky_after_attempt,
    )
    result = await executor.complete(model_call, body())
    await executor.aclose()

    assert result == {"choices": [{"message": {"content": "preserved"}}]}
    assert hook_calls == [
        ("slot_" + "a" * 32, {"prompt_tokens": 100, "completion_tokens": 20, "total_tokens": 120}),
        ("slot_" + "b" * 32, {"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250}),
    ]
    assert any(args == ["CancelledError"] for _msg, *args in execution_log.warnings)
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "success"


async def test_native_cancel_racing_after_attempt_completion_still_propagates_cancelled_error():
    """Cancelling _run right after releasing after_attempt must still propagate CancelledError and enqueue the record."""
    entered = asyncio.Event()
    release = asyncio.Event()
    recorded_tokens: list[tuple[str, dict]] = []

    async def blocking_after_attempt(slot_id, _slot, usage):
        recorded_tokens.append((slot_id, dict(usage)))
        entered.set()
        await release.wait()

    async def ok_complete(_slot, _body, observation):
        observation.upstream_started = True
        observation.observe(
            {"prompt_tokens": 900, "completion_tokens": 100, "total_tokens": 1000},
            reported=True,
        )
        return {"choices": [{"message": {"content": "ok"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=ok_complete), recorder)
    model_call = ResolvedModelCall(
        "alpha", "analysis", "slot_" + "a" * 32, slot(), after_attempt=blocking_after_attempt,
    )
    run_task = executor._start(model_call, body())
    await asyncio.wait_for(entered.wait(), timeout=2.0)

    # Release accounting_task first, then immediately cancel run_task in the same event-loop turn:
    # accounting_task completes before run_task wakes up with CancelledError from asyncio.shield.
    release.set()
    run_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await asyncio.wait_for(run_task, timeout=2.0)

    await executor.aclose()
    assert recorded_tokens == [
        ("slot_" + "a" * 32, {"prompt_tokens": 900, "completion_tokens": 100, "total_tokens": 1000}),
    ]
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "success"
    assert recorder.requests[0]["attempts"][0]["usage"]["prompt_tokens"] == 900


async def test_failed_primary_usage_is_settled_before_fallback_quota_check():
    """Usage reported by a failed primary attempt must settle before a free fallback checks quota."""
    events: list[str] = []
    tokens_used = 0
    token_limit = 1_500
    after_calls: list[tuple[str, dict]] = []
    upstream_calls: list[str] = []

    async def before_attempt(slot_id, _slot):
        events.append(f"before:{slot_id}")
        if tokens_used >= token_limit:
            raise ModelGatewayError("agent_quota_exceeded", "Free agent daily quota exceeded", 429)

    async def after_attempt(slot_id, _slot, usage):
        nonlocal tokens_used
        events.append(f"after:{slot_id}")
        after_calls.append((slot_id, dict(usage)))
        tokens_used += int(usage.get("prompt_tokens", 0))

    async def primary_fails_with_usage(model_slot, _body, observation):
        upstream_calls.append(model_slot.model)
        observation.upstream_started = True
        if model_slot.model == "primary":
            observation.observe(
                {"prompt_tokens": 2_000, "completion_tokens": 100, "total_tokens": 2_100},
                reported=True,
            )
            raise ModelGatewayError("upstream_error", "primary failed after reporting usage", 502)
        return {"choices": [{"message": {"content": "fallback should not run"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=primary_fails_with_usage), recorder)
    primary_id = "slot_" + "a" * 32
    fallback_id = "slot_" + "b" * 32
    model_call = ResolvedModelCall(
        "alpha",
        "analysis",
        primary_id,
        slot("primary"),
        fallback_id,
        slot("backup"),
        before_attempt=before_attempt,
        after_attempt=after_attempt,
    )
    with pytest.raises(ModelGatewayError) as exc_info:
        await executor.complete(model_call, body())
    await executor.aclose()

    assert exc_info.value.code == "agent_quota_exceeded"
    assert exc_info.value.status_code == 429
    # Primary's after_attempt settled BEFORE fallback's before_attempt ran, and never double-ran.
    assert events == [f"before:{primary_id}", f"after:{primary_id}", f"before:{fallback_id}"]
    assert upstream_calls == ["primary"]
    assert after_calls == [
        (primary_id, {"prompt_tokens": 2_000, "completion_tokens": 100, "total_tokens": 2_100}),
    ]
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["error_code"] == "agent_quota_exceeded"


async def test_slow_primary_after_attempt_pauses_model_deadline_for_fallback():
    """Slow primary after_attempt accounting must not consume the fallback model's remaining timeout budget."""
    after_calls: list[str] = []

    async def slow_after_attempt(slot_id, _slot, _usage):
        after_calls.append(slot_id)
        if len(after_calls) == 1:
            # Sleep longer than the entire 0.18s model deadline; because accounting runs
            # outside the model timeout, the fallback still gets its un-deducted remaining budget.
            await asyncio.sleep(0.25)

    async def primary_fails_backup_succeeds(model_slot, _body, observation):
        observation.upstream_started = True
        if model_slot.model == "primary":
            observation.observe({"prompt_tokens": 500, "completion_tokens": 50, "total_tokens": 550}, reported=True)
            raise ModelGatewayError("upstream_error", "primary failed", 502)
        await asyncio.sleep(0.03)
        observation.observe({"prompt_tokens": 200, "completion_tokens": 30, "total_tokens": 230}, reported=True)
        return {"choices": [{"message": {"content": "backup ok"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=primary_fails_backup_succeeds), recorder)
    primary_id = "slot_" + "a" * 32
    fallback_id = "slot_" + "b" * 32
    model_call = ResolvedModelCall(
        "alpha",
        "analysis",
        primary_id,
        slot("primary", timeout_seconds=0.18),
        fallback_id,
        slot("backup", timeout_seconds=10.0),
        after_attempt=slow_after_attempt,
    )
    result = await executor.complete(model_call, body())
    await executor.aclose()

    assert result == {"choices": [{"message": {"content": "backup ok"}}]}
    assert after_calls == [primary_id, fallback_id]
    assert len(recorder.requests) == 1
    assert recorder.requests[0]["status"] == "success"


async def test_slow_primary_after_attempt_releases_semaphore_for_unrelated_byok_request():
    """Waiting on failed-primary after_attempt accounting must release the concurrency semaphore for other requests."""
    accounting_entered = asyncio.Event()
    release_accounting = asyncio.Event()

    async def blocking_after_attempt(slot_id, _slot, _usage):
        if slot_id == "slot_" + "a" * 32:
            accounting_entered.set()
            await release_accounting.wait()

    async def dispatch_complete(model_slot, _body, observation):
        observation.upstream_started = True
        if model_slot.model == "primary":
            observation.observe({"prompt_tokens": 400, "completion_tokens": 20, "total_tokens": 420}, reported=True)
            raise ModelGatewayError("upstream_error", "primary failed", 502)
        if model_slot.model == "byok":
            return {"choices": [{"message": {"content": "byok immediate"}}]}
        return {"choices": [{"message": {"content": "backup done"}}]}

    recorder = Recorder()
    executor = ModelExecutor(Gateway(complete=dispatch_complete), recorder, max_active=1, max_waiting=1)
    primary_id = "slot_" + "a" * 32
    fallback_id = "slot_" + "b" * 32
    free_call = ResolvedModelCall(
        "alpha",
        "analysis",
        primary_id,
        slot("primary"),
        fallback_id,
        slot("backup"),
        after_attempt=blocking_after_attempt,
    )
    byok_call = ResolvedModelCall("beta", "chat", "slot_" + "c" * 32, slot("byok"))

    free_task = asyncio.create_task(executor.complete(free_call, body()))
    try:
        await asyncio.wait_for(accounting_entered.wait(), timeout=2.0)

        # While free_call is blocked in failed-primary accounting, the single concurrency slot must be free.
        byok_result = await asyncio.wait_for(executor.complete(byok_call, body()), timeout=1.0)
        assert byok_result == {"choices": [{"message": {"content": "byok immediate"}}]}

        release_accounting.set()
        free_result = await asyncio.wait_for(free_task, timeout=2.0)
        assert free_result == {"choices": [{"message": {"content": "backup done"}}]}
    finally:
        release_accounting.set()
        await executor.aclose()
        await asyncio.gather(free_task, return_exceptions=True)
