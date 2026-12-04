# Ported from huggingface/tau (https://github.com/huggingface/tau),
# commit 0d256d5729b76ad5dae2fef453b04da9b8241208, file src/tau_agent/loop.py.
# Copyright (c) 2026 Alejandro AO. MIT License: see LICENSE in the loop package root.
# Local changes are listed in nekopower/runtime/loop/__init__.py.

"""Pure Pi-compatible provider/tool agent loop."""

from __future__ import annotations

import asyncio
import threading
from collections.abc import AsyncIterator, Awaitable, Callable, Mapping, Sequence
from contextlib import aclosing
from dataclasses import dataclass
from inspect import isawaitable
from time import monotonic_ns
from typing import Final

from nekopower.runtime.loop.events import (
    AgentEndEvent,
    AgentEvent,
    AgentStartEvent,
    MessageEndEvent,
    MessageStartEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    TurnEndEvent,
    TurnStartEvent,
)
from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    ResponseTiming,
    TextContent,
    ToolCall,
    ToolResultMessage,
)
from nekopower.runtime.loop.provider import CancellationToken, ModelProvider
from nekopower.runtime.loop.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ToolCallDeltaEvent,
    ToolCallEndEvent,
    ToolCallStartEvent,
)
from nekopower.runtime.loop.tool_history import INTERRUPTED_TOOL_SKIPPED, repair_tool_history
from nekopower.runtime.loop.tools import STREAM_PRE_DISPATCH, AgentTool, AgentToolResult
from nekopower.runtime.loop.turns import AgentTurnContext, AgentTurnDecision, FinishTurn

BeforeToolCall = Callable[[ToolCall], Awaitable[tuple[bool, str | None]]]
AfterToolCall = Callable[
    [ToolCall, AgentToolResult, bool],
    Awaitable[tuple[AgentToolResult, bool]],
]
# Local change: pure zero-prompt gate for streaming read-only tool pre-dispatch.
CanPreDispatch = Callable[[ToolCall], bool]

# Local change: adjacent calls to tools declared ``execution_mode="parallel"``
# run together, at most this many at a time.
MAX_PARALLEL_TOOL_CALLS: Final = 10

# Local change: default per-turn cap on executed tool calls when callers omit
# ``max_tool_calls_per_turn`` (kept inside ``nekopower.runtime.loop`` so the
# loop package stays self-contained; outer callers pass
# ``TASK_AGENT_MAX_TOOL_CALLS_PER_TURN``).
DEFAULT_MAX_TOOL_CALLS_PER_TURN: Final = 100


async def run_agent_loop(
    *,
    provider: ModelProvider,
    model: str,
    system: str,
    messages: list[AgentMessage],
    tools: list[AgentTool],
    prompts: Sequence[AgentMessage] = (),
    prelude_messages: Sequence[AgentMessage] = (),
    max_turns: int | None = None,
    max_tool_calls_per_turn: int | None = None,
    turns_taken: int = 0,
    signal: CancellationToken | None = None,
    session_id: str | None = None,
    get_steering_messages: Callable[[], Sequence[AgentMessage]] | None = None,
    get_follow_up_messages: Callable[[], Sequence[AgentMessage]] | None = None,
    before_tool_call: BeforeToolCall | None = None,
    after_tool_call: AfterToolCall | None = None,
    finish_turn: FinishTurn | None = None,
    started_tool_call_ids: set[str] | None = None,
    can_pre_dispatch: CanPreDispatch | None = None,
) -> AsyncIterator[AgentEvent]:
    """Run the provider/tool loop and emit Pi-compatible agent events."""
    new_messages = list(prompts)
    if prompts:
        messages.extend(prompts)

    yield AgentStartEvent()
    yield TurnStartEvent()
    for message in prelude_messages:
        yield MessageStartEvent(message=message)
        yield MessageEndEvent(message=message)
    for prompt in prompts:
        yield MessageStartEvent(message=prompt)
        yield MessageEndEvent(message=prompt)

    if max_turns is not None and max_turns < 1:
        error = _error_message(model, "max_turns must be at least 1")
        messages.append(error)
        new_messages.append(error)
        yield MessageStartEvent(message=error)
        yield MessageEndEvent(message=error)
        await _finish_turn(finish_turn, error, (), messages, new_messages, signal)
        yield TurnEndEvent(message=error)
        yield AgentEndEvent(messages=new_messages)
        return

    tool_by_name = {tool.name: tool for tool in tools}
    # Local change: ``turns_taken`` is how many model requests the caller has
    # made before this, in what it counts as one run: ``max_turns`` is a limit
    # on all of them.
    turn = 1 + turns_taken
    first_turn = True
    pending = tuple(get_steering_messages() if get_steering_messages else ())
    # Error text of the tool call that cancelled the run, e.g. a hook's reason.
    stop_note: str | None = None
    explicit_continuation = False

    while True:
        has_more_tools = True
        while has_more_tools or pending:
            if not first_turn:
                yield TurnStartEvent()
            first_turn = False

            for message in pending:
                messages.append(message)
                new_messages.append(message)
                yield MessageStartEvent(message=message)
                yield MessageEndEvent(message=message)
            pending = ()

            if max_turns is not None and turn > max_turns:
                error = _error_message(model, f"Agent stopped after max_turns={max_turns}")
                messages.append(error)
                new_messages.append(error)
                yield MessageStartEvent(message=error)
                yield MessageEndEvent(message=error)
                await _finish_turn(finish_turn, error, (), messages, new_messages, signal)
                yield TurnEndEvent(message=error)
                yield AgentEndEvent(messages=new_messages)
                return

            if signal is not None and signal.is_cancelled():
                # A request started after a cancel would fail as a provider error.
                aborted = _aborted_message(model, stop_note)
                messages.append(aborted)
                new_messages.append(aborted)
                yield MessageStartEvent(message=aborted)
                yield MessageEndEvent(message=aborted)
                await _finish_turn(finish_turn, aborted, (), messages, new_messages, signal)
                yield TurnEndEvent(message=aborted)
                yield AgentEndEvent(messages=new_messages)
                return

            # Python async generators cannot pass a yielding callback through a
            # normal await cleanly, so consume the assistant sub-generator and
            # retain its final message through the terminal event.
            # Local change: pre-dispatch eligible pure read-only tool calls
            # as soon as ToolCallEndEvent arrives during streaming; any
            # non-eligible call closes the barrier, and stream error/abort/close
            # cancels and awaits every in-flight task cleanly.
            per_turn_limit = _resolve_max_tool_calls_per_turn(max_tool_calls_per_turn)
            dispatcher = _StreamPreDispatcher(
                tools=tool_by_name,
                signal=signal,
                before_tool_call=before_tool_call,
                can_pre_dispatch=can_pre_dispatch,
                started_tool_call_ids=started_tool_call_ids,
                max_tool_calls=per_turn_limit,
            )
            pre_dispatched: dict[str, _PreDispatchedCall] = {}
            try:
                assistant = None
                async with aclosing(
                    _assistant_events(
                        provider=provider,
                        model=model,
                        system=system,
                        messages=_provider_context(messages),
                        tools=tools,
                        signal=signal,
                        session_id=session_id,
                    )
                ) as stream_events:
                    async for event in stream_events:
                        if (
                            isinstance(event, MessageUpdateEvent)
                            and isinstance(event.assistant_message_event, ToolCallEndEvent)
                        ):
                            dispatcher.on_tool_call_end(event.assistant_message_event.tool_call)
                        yield event
                        if isinstance(event, MessageEndEvent) and isinstance(
                            event.message, AssistantMessage
                        ):
                            assistant = event.message

                if assistant is None:  # defensive: _assistant_events always terminates
                    assistant = _error_message(model, "Provider produced no assistant message")
                    yield MessageStartEvent(message=assistant)
                    yield MessageEndEvent(message=assistant)

                messages.append(assistant)
                new_messages.append(assistant)
                if assistant.stop_reason in {"error", "aborted"}:
                    await dispatcher.cancel_all()
                    await _finish_turn(finish_turn, assistant, (), messages, new_messages, signal)
                    yield TurnEndEvent(message=assistant)
                    yield AgentEndEvent(messages=new_messages)
                    return

                calls = list(assistant.tool_calls)
                if len(calls) > per_turn_limit:
                    executed_calls = calls[:per_turn_limit]
                    overflow_calls = calls[per_turn_limit:]
                else:
                    executed_calls = calls
                    overflow_calls = []
                pre_dispatched = await dispatcher.reconcile(executed_calls)
            finally:
                await dispatcher.cancel_all()

            tool_results: list[ToolResultMessage] = []
            all_tools_terminate = True
            # Local change: calls are grouped into batches. A batch is either one
            # call or a run of adjacent parallel-safe calls executed together;
            # results still reach the transcript in call order.
            try:
                for batch in _tool_batches(executed_calls, tool_by_name):
                    cancelled_before = signal is not None and signal.is_cancelled()
                    batch_pre = {
                        call.id: pre_dispatched.pop(call.id)
                        for call in batch
                        if call.id in pre_dispatched
                    }
                    async with aclosing(
                        _execute_tool_batch(
                            batch,
                            tool_by_name,
                            signal,
                            before_tool_call,
                            after_tool_call,
                            started_tool_call_ids=started_tool_call_ids,
                            pre_dispatched=batch_pre or None,
                            limiter=dispatcher.limiter if batch_pre else None,
                        )
                    ) as batch_events:
                        async for event in batch_events:
                            if isinstance(event, ToolExecutionEndEvent):
                                all_tools_terminate = (
                                    all_tools_terminate and event.result.terminate is True
                                )
                            yield event
                            if isinstance(event, MessageEndEvent) and isinstance(
                                event.message, ToolResultMessage
                            ):
                                tool_results.append(event.message)
                                messages.append(event.message)
                                new_messages.append(event.message)
                                if (
                                    stop_note is None
                                    and not cancelled_before
                                    and signal is not None
                                    and signal.is_cancelled()
                                    and event.message.is_error
                                ):
                                    stop_note = event.message.text or None
            finally:
                if pre_dispatched:
                    await _cancel_pre_dispatched(pre_dispatched.values())

            # Local change: calls past the per-turn cap are skipped without
            # executing, while still emitting matched error results and loop
            # events so provider tool_use/tool_result pairing stays intact.
            if overflow_calls:
                assert per_turn_limit is not None
                for call in overflow_calls:
                    if signal is not None and signal.is_cancelled():
                        overflow_result = _error_result(INTERRUPTED_TOOL_SKIPPED)
                    else:
                        overflow_result = _error_result(_tool_call_limit_error(per_turn_limit))
                    all_tools_terminate = False
                    yield ToolExecutionStartEvent(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        args=call.arguments,
                    )
                    yield ToolExecutionEndEvent(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        result=overflow_result,
                        is_error=True,
                    )
                    overflow_message = ToolResultMessage(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        content=overflow_result.content,
                        details=overflow_result.details,
                        is_error=True,
                        ended_turn=False,
                    )
                    yield MessageStartEvent(message=overflow_message)
                    yield MessageEndEvent(message=overflow_message)
                    tool_results.append(overflow_message)
                    messages.append(overflow_message)
                    new_messages.append(overflow_message)

            # Termination is a batch scheduling hint, not an interruption of
            # sibling tools or cancellation. Only final, post-hook results count.
            has_more_tools = bool(calls) and (
                not all_tools_terminate or (signal is not None and signal.is_cancelled())
            )
            decision = await _finish_turn(
                finish_turn, assistant, tool_results, messages, new_messages, signal
            )
            yield TurnEndEvent(message=assistant, tool_results=tool_results)
            if decision is not None and decision.action == "end":
                yield AgentEndEvent(messages=new_messages)
                return

            turn += 1
            explicit_continuation = decision is not None and decision.action == "continue"
            pending = tuple(get_steering_messages() if get_steering_messages else ())
            if has_more_tools or pending:
                explicit_continuation = False

        follow_ups = tuple(get_follow_up_messages() if get_follow_up_messages else ())
        if follow_ups:
            pending = follow_ups
            explicit_continuation = False
            continue
        if explicit_continuation:
            explicit_continuation = False
            continue
        break

    yield AgentEndEvent(messages=new_messages)


async def _finish_turn(
    callback: FinishTurn | None,
    message: AssistantMessage,
    tool_results: Sequence[ToolResultMessage],
    messages: Sequence[AgentMessage],
    new_messages: Sequence[AgentMessage],
    signal: CancellationToken | None,
) -> AgentTurnDecision | None:
    if callback is None:
        return None
    decision = callback(
        AgentTurnContext(
            message=message,
            tool_results=tuple(tool_results),
            messages=tuple(messages),
            new_messages=tuple(new_messages),
        ),
        signal,
    )
    return await decision if isawaitable(decision) else decision


def _provider_context(messages: list[AgentMessage]) -> list[AgentMessage]:
    """Return replayable messages while retaining failures in durable history.

    Providers cannot consistently accept an assistant turn with no content. Tau
    persists terminal failures for diagnostics, but an empty failed or aborted
    turn is not model context and must not poison the next request.
    """
    replayable = tuple(
        message
        for message in messages
        if not (
            isinstance(message, AssistantMessage)
            and message.stop_reason in {"error", "aborted"}
            and not message.content
        )
    )
    return list(repair_tool_history(replayable).messages)


async def _assistant_events(
    *,
    provider: ModelProvider,
    model: str,
    system: str,
    messages: list[AgentMessage],
    tools: list[AgentTool],
    signal: CancellationToken | None,
    session_id: str | None,
) -> AsyncIterator[AgentEvent]:
    source: AsyncIterator[AssistantMessageEvent] = provider.stream_response(
        model=model,
        system=system,
        messages=messages,
        tools=tools,
        signal=signal,
        session_id=session_id,
    )
    started = False
    provider_elapsed_ns = 0
    first_output_elapsed_ns: int | None = None
    source_iterator = source.__aiter__()
    while True:
        wait_started_ns = monotonic_ns()
        try:
            event = await anext(source_iterator)
        except StopAsyncIteration:
            break
        provider_elapsed_ns += max(0, monotonic_ns() - wait_started_ns)
        if first_output_elapsed_ns is None and isinstance(
            event,
            (
                TextDeltaEvent,
                ThinkingDeltaEvent,
                ToolCallStartEvent,
                ToolCallDeltaEvent,
                ToolCallEndEvent,
            ),
        ):
            first_output_elapsed_ns = provider_elapsed_ns
        if isinstance(event, AssistantStartEvent):
            started = True
            yield MessageStartEvent(message=event.partial)
        elif isinstance(event, AssistantDoneEvent):
            event.message.timing = _response_timing(
                first_output_elapsed_ns,
                provider_elapsed_ns,
            )
            if not started:
                yield MessageStartEvent(message=event.message)
            yield MessageEndEvent(message=event.message)
        elif isinstance(event, AssistantErrorEvent):
            event.error.timing = _response_timing(
                first_output_elapsed_ns,
                provider_elapsed_ns,
            )
            if not started:
                yield MessageStartEvent(message=event.error)
            yield MessageEndEvent(message=event.error)
        else:
            yield MessageUpdateEvent(
                message=event.partial,
                assistant_message_event=event,
            )


def _response_timing(
    first_output_elapsed_ns: int | None,
    total_elapsed_ns: int,
) -> ResponseTiming:
    """Build persistable durations from time spent awaiting provider events."""
    return ResponseTiming(
        time_to_first_output_ms=(
            first_output_elapsed_ns // 1_000_000 if first_output_elapsed_ns is not None else None
        ),
        total_duration_ms=total_elapsed_ns // 1_000_000,
    )


def _tool_batches(
    calls: Sequence[ToolCall],
    tools: Mapping[str, AgentTool],
) -> list[list[ToolCall]]:
    """Split one assistant message's calls into execution batches (local change).

    Adjacent calls whose tools are declared ``execution_mode="parallel"`` share
    a batch. Every other call, including one to an unknown tool, is a batch of
    its own, so a call never overtakes a sequential call that precedes it.
    """
    batches: list[list[ToolCall]] = []
    parallel_run = False
    for call in calls:
        tool = tools.get(call.name)
        parallel = tool is not None and tool.execution_mode == "parallel"
        if parallel and parallel_run:
            batches[-1].append(call)
        else:
            batches.append([call])
        parallel_run = parallel
    return batches


# Local change: streaming read-only tool pre-dispatch state and helpers.
@dataclass(slots=True)
class _PreDispatchedCall:
    """In-flight or completed background execution of one pre-dispatched tool call."""

    call: ToolCall
    task: asyncio.Task[None]
    queue: asyncio.Queue[AgentToolResult | _ToolOutcome | BaseException]
    started: bool = False
    error: BaseException | None = None


def _spawn_tool_execution(
    call: ToolCall,
    tools: Mapping[str, AgentTool],
    limiter: asyncio.Semaphore,
    signal: CancellationToken | None,
    before_tool_call: BeforeToolCall | None,
    started_tool_call_ids: set[str] | None,
    *,
    on_error: Callable[[BaseException], None] | None = None,
    pre_dispatch: bool = False,
) -> _PreDispatchedCall:
    """Run ``before_tool_call`` and ``_run_tool`` in a background task under ``limiter``."""
    queue: asyncio.Queue[AgentToolResult | _ToolOutcome | BaseException] = asyncio.Queue()
    entry: _PreDispatchedCall

    async def run() -> None:
        if pre_dispatch:
            STREAM_PRE_DISPATCH.set(True)
        try:
            async with limiter:
                blocked = False
                block_reason: str | None = None
                if before_tool_call is not None:
                    blocked, block_reason = await before_tool_call(call)
                if blocked:
                    queue.put_nowait(
                        _ToolOutcome(_error_result(block_reason or "Tool execution was blocked"), True)
                    )
                    return
                if signal is not None and signal.is_cancelled():
                    queue.put_nowait(_ToolOutcome(_error_result(INTERRUPTED_TOOL_SKIPPED), True))
                    return
                tool = tools.get(call.name)
                if tool is None:
                    queue.put_nowait(_ToolOutcome(_error_result(f"Tool {call.name} not found"), True))
                    return
                entry.started = True
                if started_tool_call_ids is not None:
                    started_tool_call_ids.add(call.id)
                outcome: _ToolOutcome | None = None
                async with aclosing(_run_tool(tool, call, signal)) as progress:
                    async for item in progress:
                        if isinstance(item, _ToolOutcome):
                            outcome = item
                        else:
                            queue.put_nowait(item)
                queue.put_nowait(outcome or _ToolOutcome(_error_result("Tool produced no result"), True))
        except asyncio.CancelledError:
            raise
        except BaseException as exc:  # noqa: BLE001 - handed to the consumer, which re-raises it
            entry.error = exc
            queue.put_nowait(exc)
            if on_error is not None:
                on_error(exc)

    # Create the dataclass before scheduling so ``run`` can update ``entry`` safely.
    task = asyncio.ensure_future(run())
    entry = _PreDispatchedCall(call=call, task=task, queue=queue)
    return entry


async def _cancel_pre_dispatched(entries: Sequence[_PreDispatchedCall] | object) -> None:
    """Cancel and await every unfinished pre-dispatched task, suppressing CancelledError."""
    pending = [entry.task for entry in entries if not entry.task.done()]  # type: ignore[union-attr]
    for task in pending:
        task.cancel()
    if pending:
        await asyncio.gather(*pending, return_exceptions=True)


class _StreamPreDispatcher:
    """Starts eligible pure read-only tool calls as ``ToolCallEndEvent`` arrives (local change)."""

    def __init__(
        self,
        *,
        tools: Mapping[str, AgentTool],
        signal: CancellationToken | None,
        before_tool_call: BeforeToolCall | None,
        can_pre_dispatch: CanPreDispatch | None,
        started_tool_call_ids: set[str] | None,
        max_tool_calls: int | None = None,
    ) -> None:
        self._tools = tools
        self._signal = signal
        self._before_tool_call = before_tool_call
        self._can_pre_dispatch = can_pre_dispatch
        self._started_tool_call_ids = started_tool_call_ids
        self._max_tool_calls = max_tool_calls
        self.limiter = asyncio.Semaphore(MAX_PARALLEL_TOOL_CALLS)
        self._open = True
        self._entries: dict[str, _PreDispatchedCall] = {}

    def on_tool_call_end(self, call: ToolCall) -> None:
        if not self._open:
            return
        if self._max_tool_calls is not None and len(self._entries) >= self._max_tool_calls:
            self._open = False
            return
        if self._signal is not None and self._signal.is_cancelled():
            self._open = False
            return
        tool = self._tools.get(call.name)
        if (
            tool is None
            or tool.execution_mode != "parallel"
            or not tool.stream_pre_dispatch
            or call.id in self._entries
        ):
            self._open = False
            return
        if self._can_pre_dispatch is not None:
            try:
                allowed = bool(self._can_pre_dispatch(call))
            except Exception:  # noqa: BLE001 - fail closed on predicate error
                allowed = False
            if not allowed:
                self._open = False
                return
        elif self._before_tool_call is not None:
            # Fail closed when a before_tool_call hook exists without an explicit
            # zero-prompt predicate, so pre-dispatch can never trigger a prompt.
            self._open = False
            return
        self._entries[call.id] = _spawn_tool_execution(
            call,
            self._tools,
            self.limiter,
            self._signal,
            self._before_tool_call,
            self._started_tool_call_ids,
            pre_dispatch=True,
        )

    async def reconcile(self, calls: Sequence[ToolCall]) -> dict[str, _PreDispatchedCall]:
        """Match a contiguous prefix of pre-dispatched entries to finalized calls and cancel the rest.

        Matched entries stay owned by ``self._entries`` until unmatched cleanup
        finishes so cancellation during cleanup still cancels them via
        ``cancel_all()``.
        """
        self._open = False
        matched_ids: list[str] = []
        for call in calls:
            entry = self._entries.get(call.id)
            if (
                entry is not None
                and entry.call.name == call.name
                and entry.call.arguments == call.arguments
            ):
                matched_ids.append(call.id)
            else:
                break
        matched_set = set(matched_ids)
        unmatched = [entry for cid, entry in self._entries.items() if cid not in matched_set]
        if unmatched:
            await _cancel_pre_dispatched(unmatched)
            if self._started_tool_call_ids is not None:
                for entry in unmatched:
                    self._started_tool_call_ids.discard(entry.call.id)
        matched = {cid: self._entries[cid] for cid in matched_ids if cid in self._entries}
        self._entries.clear()
        return matched

    async def cancel_all(self) -> None:
        """Cancel and await all remaining pre-dispatched tasks and clear their started IDs."""
        self._open = False
        if not self._entries:
            return
        entries = list(self._entries.values())
        self._entries.clear()
        await _cancel_pre_dispatched(entries)
        if self._started_tool_call_ids is not None:
            for entry in entries:
                self._started_tool_call_ids.discard(entry.call.id)


async def _next_pre_dispatched_item(
    entry: _PreDispatchedCall,
    any_error: asyncio.Event,
    error_holder: list[BaseException],
) -> AgentToolResult | _ToolOutcome | BaseException:
    if error_holder:
        return error_holder[0]
    if not entry.queue.empty():
        return entry.queue.get_nowait()
    get_task = asyncio.ensure_future(entry.queue.get())
    err_task = asyncio.ensure_future(any_error.wait())
    try:
        done, pending = await asyncio.wait(
            {get_task, err_task}, return_when=asyncio.FIRST_COMPLETED
        )
        for task in pending:
            task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
        if error_holder:
            if get_task in done:
                item = get_task.result()
                if isinstance(item, BaseException):
                    return item
            return error_holder[0]
        return get_task.result()
    except BaseException:
        if not get_task.done():
            get_task.cancel()
        if not err_task.done():
            err_task.cancel()
        await asyncio.gather(get_task, err_task, return_exceptions=True)
        raise


async def _execute_tool_batch(
    batch: Sequence[ToolCall],
    tools: Mapping[str, AgentTool],
    signal: CancellationToken | None,
    before_tool_call: BeforeToolCall | None,
    after_tool_call: AfterToolCall | None,
    *,
    started_tool_call_ids: set[str] | None = None,
    pre_dispatched: Mapping[str, _PreDispatchedCall] | None = None,
    limiter: asyncio.Semaphore | None = None,
) -> AsyncIterator[AgentEvent]:
    """Run one batch, emitting each call's transcript messages in call order (local change).

    Execution events (start, update, end) are forwarded as they happen for
    standard parallel batches, while batches containing streaming pre-dispatched
    calls emit start, update, end, and tool result messages in exact original
    call order. Result messages always enter the transcript in call order.
    """
    if pre_dispatched:
        shared_limiter = limiter if limiter is not None else asyncio.Semaphore(MAX_PARALLEL_TOOL_CALLS)
        any_error = asyncio.Event()
        error_holder: list[BaseException] = []
        closing = False

        def _record_error(exc: BaseException) -> None:
            if not error_holder:
                error_holder.append(exc)
            any_error.set()

        def _attach_watcher(entry: _PreDispatchedCall) -> None:
            if entry.error is not None:
                _record_error(entry.error)
                return
            if entry.task.done():
                if entry.task.cancelled():
                    _record_error(asyncio.CancelledError())
                return

            def _watch_done(done: asyncio.Task[None], target: _PreDispatchedCall = entry) -> None:
                if closing:
                    return
                if target.error is not None:
                    _record_error(target.error)
                elif done.cancelled():
                    _record_error(asyncio.CancelledError())

            entry.task.add_done_callback(_watch_done)

        entries: list[_PreDispatchedCall] = []
        for call in batch:
            existing = pre_dispatched.get(call.id)
            if existing is not None:
                _attach_watcher(existing)
                entries.append(existing)
            else:
                spawned = _spawn_tool_execution(
                    call,
                    tools,
                    shared_limiter,
                    signal,
                    before_tool_call,
                    started_tool_call_ids,
                    on_error=_record_error,
                )
                _attach_watcher(spawned)
                entries.append(spawned)
        try:
            for call, entry in zip(batch, entries):
                if error_holder:
                    raise error_holder[0]
                yield ToolExecutionStartEvent(
                    tool_call_id=call.id,
                    tool_name=call.name,
                    args=call.arguments,
                )
                outcome: _ToolOutcome | None = None
                while True:
                    item = await _next_pre_dispatched_item(entry, any_error, error_holder)
                    if isinstance(item, BaseException):
                        raise item
                    if isinstance(item, _ToolOutcome):
                        outcome = item
                        break
                    yield ToolExecutionUpdateEvent(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        args=call.arguments,
                        partial_result=item,
                    )
                result = outcome.result
                is_error = outcome.is_error
                if not is_error:
                    commit = result.take_pre_dispatch_commit()
                    if signal is not None and signal.is_cancelled():
                        # Cancellation arrived after ToolExecutionStartEvent: skip deferred
                        # commit hooks and report interruption just like the standard path.
                        result = _error_result(INTERRUPTED_TOOL_SKIPPED)
                        is_error = True
                    elif commit is not None:
                        try:
                            committed = commit()
                            if isawaitable(committed):
                                committed = await committed
                            if isinstance(committed, AgentToolResult):
                                result = committed
                        except asyncio.CancelledError:
                            raise
                        except Exception as exc:  # noqa: BLE001 - tools are an isolation boundary
                            result = _error_result(str(exc))
                            is_error = True
                if after_tool_call is not None:
                    result, is_error = await after_tool_call(call, result, is_error)
                yield ToolExecutionEndEvent(
                    tool_call_id=call.id,
                    tool_name=call.name,
                    result=result,
                    is_error=is_error,
                )
                message = ToolResultMessage(
                    tool_call_id=call.id,
                    tool_name=call.name,
                    content=result.content,
                    details=result.details,
                    added_tool_names=result.added_tool_names,
                    is_error=is_error,
                    ended_turn=bool(result.terminate is True and not is_error),
                )
                yield MessageStartEvent(message=message)
                yield MessageEndEvent(message=message)
        finally:
            closing = True
            await _cancel_pre_dispatched(entries)
        return

    if len(batch) == 1:
        async with aclosing(
            _execute_tool_call(
                batch[0],
                tools,
                signal,
                before_tool_call,
                after_tool_call,
                started_tool_call_ids=started_tool_call_ids,
            )
        ) as events:
            async for event in events:
                yield event
        return

    merged: asyncio.Queue[tuple[int, AgentEvent | None, BaseException | None]] = asyncio.Queue()
    limiter = asyncio.Semaphore(MAX_PARALLEL_TOOL_CALLS)

    async def pump(index: int, call: ToolCall) -> None:
        try:
            async with limiter:
                async with aclosing(
                    _execute_tool_call(
                        call,
                        tools,
                        signal,
                        before_tool_call,
                        after_tool_call,
                        started_tool_call_ids=started_tool_call_ids,
                    )
                ) as events:
                    async for event in events:
                        merged.put_nowait((index, event, None))
            merged.put_nowait((index, None, None))
        except BaseException as exc:  # noqa: BLE001 - handed to the consumer, which re-raises it
            merged.put_nowait((index, None, exc))

    pumps = [asyncio.ensure_future(pump(index, call)) for index, call in enumerate(batch)]
    held: dict[int, list[AgentEvent]] = {}
    finished: set[int] = set()
    next_index = 0
    try:
        while next_index < len(batch):
            index, event, error = await merged.get()
            if error is not None:
                raise error
            if event is None:
                finished.add(index)
            elif isinstance(event, (MessageStartEvent, MessageEndEvent)):
                held.setdefault(index, []).append(event)
                continue
            else:
                yield event
                continue
            while next_index in finished:
                for held_event in held.pop(next_index, ()):
                    yield held_event
                next_index += 1
    finally:
        for task in pumps:
            task.cancel()
        await asyncio.gather(*pumps, return_exceptions=True)


async def _execute_tool_call(
    call: ToolCall,
    tools: Mapping[str, AgentTool],
    signal: CancellationToken | None,
    before_tool_call: BeforeToolCall | None,
    after_tool_call: AfterToolCall | None,
    *,
    started_tool_call_ids: set[str] | None = None,
) -> AsyncIterator[AgentEvent]:
    yield ToolExecutionStartEvent(
        tool_call_id=call.id,
        tool_name=call.name,
        args=call.arguments,
    )

    blocked = False
    block_reason: str | None = None
    if before_tool_call is not None:
        blocked, block_reason = await before_tool_call(call)

    if blocked:
        result = _error_result(block_reason or "Tool execution was blocked")
        is_error = True
    elif signal is not None and signal.is_cancelled():
        result = _error_result(INTERRUPTED_TOOL_SKIPPED)
        is_error = True
    else:
        tool = tools.get(call.name)
        if tool is None:
            result = _error_result(f"Tool {call.name} not found")
            is_error = True
        else:
            # Record execution start synchronously before awaiting the tool so
            # cancellation during parallel batches never mislabels a running
            # sibling as skipped while its start event is still queued.
            if started_tool_call_ids is not None:
                started_tool_call_ids.add(call.id)
            # Local change: progress is forwarded while the tool is still running
            # instead of being collected and emitted after it returns.
            result = _error_result("Tool produced no result")
            is_error = True
            async with aclosing(_run_tool(tool, call, signal)) as progress:
                async for item in progress:
                    if isinstance(item, _ToolOutcome):
                        result, is_error = item.result, item.is_error
                    else:
                        yield ToolExecutionUpdateEvent(
                            tool_call_id=call.id,
                            tool_name=call.name,
                            args=call.arguments,
                            partial_result=item,
                        )

    if after_tool_call is not None:
        result, is_error = await after_tool_call(call, result, is_error)

    yield ToolExecutionEndEvent(
        tool_call_id=call.id,
        tool_name=call.name,
        result=result,
        is_error=is_error,
    )
    message = ToolResultMessage(
        tool_call_id=call.id,
        tool_name=call.name,
        content=result.content,
        details=result.details,
        added_tool_names=result.added_tool_names,
        is_error=is_error,
        ended_turn=bool(result.terminate is True and not is_error),
    )
    yield MessageStartEvent(message=message)
    yield MessageEndEvent(message=message)


@dataclass(frozen=True, slots=True)
class _ToolOutcome:
    """Final result of one tool run; the last item ``_run_tool`` yields."""

    result: AgentToolResult
    is_error: bool


_TOOL_FINISHED: Final = object()


async def _run_tool(
    tool: AgentTool,
    call: ToolCall,
    signal: CancellationToken | None,
) -> AsyncIterator[AgentToolResult | _ToolOutcome]:
    """Run one tool, yielding progress as it is reported and then the outcome.

    Local change. Upstream awaited the tool and returned the collected updates
    afterwards, so a long command showed no output until it ended. The tool now
    runs in its own task and its ``on_update`` calls are yielded as they arrive.
    Updates reported after the tool returned are still dropped, as upstream does.
    """
    updates: asyncio.Queue[object] = asyncio.Queue()
    loop = asyncio.get_running_loop()
    owner_thread = threading.get_ident()
    accepting = True

    def on_update(partial: AgentToolResult) -> None:
        if not accepting:
            return
        snapshot = partial.model_copy(deep=True)
        if threading.get_ident() == owner_thread:
            updates.put_nowait(snapshot)
        else:
            # A tool may report from a worker thread; the queue is loop-bound.
            loop.call_soon_threadsafe(updates.put_nowait, snapshot)

    async def run() -> _ToolOutcome:
        try:
            return _ToolOutcome(
                await tool.execute(call.id, call.arguments, signal, on_update), False
            )
        except asyncio.CancelledError:
            raise
        except Exception as exc:  # noqa: BLE001 - tools are an isolation boundary
            return _ToolOutcome(_error_result(str(exc)), True)

    task = asyncio.ensure_future(run())
    task.add_done_callback(lambda _done: updates.put_nowait(_TOOL_FINISHED))
    try:
        while True:
            item = await updates.get()
            if item is _TOOL_FINISHED:
                break
            if isinstance(item, AgentToolResult):
                yield item
        # Re-raises a cancellation raised by the tool itself, as upstream does.
        outcome = task.result()
    finally:
        accepting = False
        if not task.done():
            # The consumer went away or was cancelled: stop the tool and wait for
            # its cleanup before unwinding.
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
    yield outcome


def _resolve_max_tool_calls_per_turn(limit: int | None) -> int:
    """Resolve the per-turn tool call cap from the argument or loop default."""
    if limit is None:
        limit = DEFAULT_MAX_TOOL_CALLS_PER_TURN
    return max(1, int(limit))


def _tool_call_limit_error(limit: int) -> str:
    return (
        f"Skipped: this reply exceeded the per-turn tool call limit ({limit}). "
        "Continue the remaining tool calls in smaller batches on the next turn."
    )


def _error_result(message: str) -> AgentToolResult:
    return AgentToolResult(content=[TextContent(text=message)], details={})


def _error_message(model: str, message: str) -> AssistantMessage:
    return AssistantMessage(
        model=model,
        content=[],
        stop_reason="error",
        error_message=message,
    )


def _aborted_message(model: str, reason: str | None) -> AssistantMessage:
    return AssistantMessage(
        model=model,
        content=[],
        stop_reason="aborted",
        error_message=reason or "Operation aborted",
    )
