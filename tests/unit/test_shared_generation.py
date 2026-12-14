"""Shared request execution without shared history, authority or delivery."""
from __future__ import annotations

import asyncio
import logging
from types import SimpleNamespace

import pytest

from utils.llm_client.generation import (
    GenerationCancelled,
    GenerationIdleTimeout,
    GenerationStream,
)
from utils.llm_client.messages import LLMStreamChunk
from utils.token_tracker.call_context import is_token_tracking_suppressed

pytestmark = pytest.mark.asyncio


class Probe:
    def __init__(self, steps=(), *, close_error=None):
        self.steps = list(steps)
        self.close_error = close_error
        self.requests = []
        self.closed = 0
        self.contexts = []
        self.tasks = []
        self.started = asyncio.Event()
        self.cancelled = asyncio.Event()

    def observe(self, phase):
        self.contexts.append((phase, is_token_tracking_suppressed()))
        self.tasks.append(asyncio.current_task())

    def astream(self, messages, **overrides):
        self.observe("request")
        self.requests.append((messages, overrides))
        return self

    def __aiter__(self):
        return self

    async def __anext__(self):
        self.observe("next")
        if not self.steps:
            raise StopAsyncIteration
        step = self.steps.pop(0)
        if isinstance(step, BaseException):
            raise step
        if step == "wait":
            self.started.set()
            try:
                await asyncio.Event().wait()
            finally:
                self.cancelled.set()
        return step

    async def aclose(self):
        self.observe("close")
        self.closed += 1
        if self.close_error is not None:
            raise self.close_error


@pytest.mark.parametrize("watchdog", [False, True])
async def test_request_is_lazy_explicit_and_passes_all_chunks_unchanged(watchdog):
    chunks = [
        LLMStreamChunk(content=""),
        LLMStreamChunk(content="hi", reasoning_content="reason"),
        LLMStreamChunk(content="", tool_call_deltas=[{"index": 0, "id": "tool"}]),
        LLMStreamChunk(content="", usage_metadata={"total_tokens": 7}),
    ]
    client = Probe(chunks)
    messages = [{"role": "system", "content": "only this group's scoped context"}]
    overrides = {"tools": [], "max_completion_tokens": 83, "extra_body": None}
    request = GenerationStream(
        client, messages, overrides=overrides, first_chunk_timeout=1 if watchdog else 0,
    )
    assert not client.requests
    async with request:
        actual = [chunk async for chunk in request]
    assert len(actual) == len(chunks)
    assert all(a is b for a, b in zip(actual, chunks))
    assert client.requests == [(messages, overrides)]
    assert client.requests[0][0] is messages
    assert client.closed == 1
    await request.aclose()
    assert client.closed == 1
    with pytest.raises(StopAsyncIteration):
        await anext(request)


async def test_unstarted_close_never_opens_a_request():
    client = Probe()
    async with GenerationStream(client, []) as stream:
        pass
    assert client.requests == [] and client.closed == 0
    with pytest.raises(StopAsyncIteration):
        await anext(stream)


async def test_early_consumer_exit_closes_the_borrowed_stream_once():
    client = Probe([LLMStreamChunk(content="one"), "wait"])
    async with GenerationStream(client, []) as stream:
        async for _ in stream:
            break
    assert client.closed == 1 and not client.started.is_set()


@pytest.mark.parametrize("watchdog", [False, True])
async def test_error_is_not_retried_or_replaced_by_cleanup_error(watchdog, caplog):
    failure = RuntimeError("provider failure")
    client = Probe([failure], close_error=RuntimeError("secret-key-and-private-context"))
    with caplog.at_level(logging.DEBUG, logger="utils.llm_client.generation"):
        with pytest.raises(RuntimeError) as raised:
            async with GenerationStream(client, [], first_chunk_timeout=int(watchdog)) as stream:
                await anext(stream)
    assert raised.value is failure
    assert len(client.requests) == 1 and client.closed == 1
    assert "secret-key-and-private-context" not in caplog.text


@pytest.mark.parametrize("phase", ["first", "later"])
async def test_first_and_idle_timeout_cancel_pending_read_and_close(phase):
    client = Probe(([LLMStreamChunk(content="")] if phase == "later" else []) + ["wait"])
    async with GenerationStream(
        client, [], first_chunk_timeout=0.02 if phase == "first" else 1,
        chunk_idle_timeout=0.02 if phase == "later" else 1,
    ) as stream:
        if phase == "later":
            assert (await anext(stream)).content == ""
        with pytest.raises(GenerationIdleTimeout):
            await anext(stream)
    assert client.cancelled.is_set() and client.closed == 1


async def test_consumer_work_does_not_exhaust_provider_idle_budget():
    client = Probe([LLMStreamChunk(content="one"), LLMStreamChunk(content="two")])
    async with GenerationStream(client, [], first_chunk_timeout=1, chunk_idle_timeout=0.02) as stream:
        await anext(stream)
        await asyncio.sleep(0.04)
        assert (await anext(stream)).content == "two"


@pytest.mark.parametrize("watchdog", [False, True])
async def test_task_cancellation_drains_read_and_closes(watchdog):
    client = Probe(["wait"])

    async def consume():
        async with GenerationStream(client, [], first_chunk_timeout=5 if watchdog else 0) as stream:
            await anext(stream)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(client.started.wait(), 1)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert client.cancelled.is_set() and client.closed == 1


async def test_revocation_before_request_does_not_send_context():
    client = Probe(["wait"])
    async with GenerationStream(client, [], is_cancelled=lambda: True) as stream:
        with pytest.raises(GenerationCancelled):
            await anext(stream)
    assert client.requests == [] and client.closed == 0


async def test_revocation_while_waiting_cancels_provider_read():
    revoked = asyncio.Event()
    client = Probe(["wait"])

    async def consume():
        async with GenerationStream(client, [], is_cancelled=revoked.is_set) as stream:
            await anext(stream)

    task = asyncio.create_task(consume())
    await asyncio.wait_for(client.started.wait(), 1)
    revoked.set()
    with pytest.raises(GenerationCancelled):
        await asyncio.wait_for(task, 1)
    assert client.cancelled.is_set() and client.closed == 1


@pytest.mark.parametrize("suppress", [False, True])
@pytest.mark.parametrize("watchdog", [False, True])
async def test_sdk_usage_context_is_local_and_covers_request_read_and_close(suppress, watchdog):
    client = Probe([LLMStreamChunk(content="ok")])
    owner = asyncio.current_task()
    async with GenerationStream(
        client, [], suppress_usage_tracking=suppress, first_chunk_timeout=int(watchdog),
        chunk_idle_timeout=int(watchdog),
    ) as stream:
        async for _ in stream:
            assert not is_token_tracking_suppressed()
    assert {phase for phase, _ in client.contexts} == {"request", "next", "close"}
    assert all(value is suppress for _, value in client.contexts)
    assert not is_token_tracking_suppressed()
    if not watchdog:
        assert all(task is owner for task in client.tasks)


async def test_parallel_requests_do_not_share_messages_tools_or_usage_context():
    ready = asyncio.Event()
    entered = 0

    class ConcurrentProbe(Probe):
        async def __anext__(self):
            nonlocal entered
            if self.steps:
                entered += 1
                if entered == 2:
                    ready.set()
                await asyncio.wait_for(ready.wait(), 1)
            return await super().__anext__()

    async def run(label, suppress):
        client = ConcurrentProbe([LLMStreamChunk(content=label)])
        messages = [{"role": "user", "content": label}]
        async with GenerationStream(
            client, messages, overrides={"tools": [], "max_completion_tokens": 12},
            suppress_usage_tracking=suppress, first_chunk_timeout=1,
        ) as stream:
            result = [chunk.content async for chunk in stream]
        assert client.requests[0][0] == messages
        assert all(value is suppress for _, value in client.contexts)
        return result

    assert await asyncio.gather(run("owner-private", False), run("group-public", True)) == [
        ["owner-private"], ["group-public"],
    ]


async def test_desktop_and_runtime_actually_use_shared_entry(monkeypatch):
    import main_logic.omni_offline_client._tools as desktop
    import nekopower.runtime.model as runtime
    from nekopower.runtime.loop.messages import UserMessage
    from nekopower.runtime.protocol import ModelConfig

    seen = []

    class ObservedStream(GenerationStream):
        def __init__(self, client, messages, **kwargs):
            seen.append((messages, kwargs))
            super().__init__(client, messages, **kwargs)

    monkeypatch.setattr(desktop, "GenerationStream", ObservedStream)
    # Runtime imports lazily so loading the package does not initialize LLM SDKs.
    monkeypatch.setattr("utils.llm_client.generation.GenerationStream", ObservedStream)
    desk_llm = Probe([LLMStreamChunk(content="desktop-reply")])
    scoped = [{"role": "user", "content": "desktop-only"}]
    desk = SimpleNamespace(llm=desk_llm, _resident_permissions_for_request=lambda messages: ())
    assert [chunk.content async for chunk in desktop._ToolingMixin._astream_declining_tools(
        desk, lambda: scoped, {"max_completion_tokens": 20},
    )] == ["desktop-reply"]
    platform_llm = Probe([LLMStreamChunk(content="group-reply", finish_reason="stop")])

    async def factory():
        return platform_llm

    provider = runtime.LLMClientProvider(ModelConfig(model="fake"), client_factory=factory)
    reply = await provider.complete(
        system="scoped-character", messages=[UserMessage(content="group-only")],
        tools=[], max_tokens=20,
    )
    assert reply.text == "group-reply"
    assert len(seen) == 2
    assert seen[0][0] is scoped
    assert "desktop-only" not in str(seen[1][0])
    assert seen[1][1]["suppress_usage_tracking"] is True
    assert desk_llm.closed == platform_llm.closed == 1
    assert all(not value for _, value in desk_llm.contexts)
    assert all(value for _, value in platform_llm.contexts)


async def test_desktop_tool_refusal_closes_old_request_before_retry():
    from main_logic.omni_offline_client._tools import _ToolingMixin

    order = []

    class Client:
        def astream(self, messages, **overrides):
            order.append("request")
            probe = Probe([RuntimeError("tools refused")] if "tools" in overrides else [
                LLMStreamChunk(content="reply"),
            ])
            original = probe.aclose

            async def close():
                order.append("close")
                await original()

            probe.aclose = close
            return probe

    desk = SimpleNamespace(
        llm=Client(), model="fake", _classify_openai_tools_refusal=lambda exc: "model",
        _resident_permissions_for_request=lambda messages: (),
    )
    options = {"tools": [{"type": "function"}], "tool_choice": "auto", "max_completion_tokens": 20}
    desk._astream_declining_tools = _ToolingMixin._astream_declining_tools.__get__(desk)
    chunks = [chunk async for chunk in desk._astream_declining_tools(lambda: [], options)]
    assert chunks[0].content == "reply"
    assert order == ["request", "close", "request", "close"]
    assert options == {"max_completion_tokens": 20}
