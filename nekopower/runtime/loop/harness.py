# Ported from huggingface/tau (https://github.com/huggingface/tau),
# commit 0d256d5729b76ad5dae2fef453b04da9b8241208, file src/tau_agent/harness.py.
# Copyright (c) 2026 Alejandro AO. MIT License: see LICENSE in the loop package root.
# Local changes are listed in nekopower/runtime/loop/__init__.py.

"""Stateful reusable agent harness built on the Pi-compatible loop."""

from __future__ import annotations

from collections import deque
from collections.abc import AsyncIterator, Awaitable, Callable, Sequence
from contextlib import aclosing, suppress
from dataclasses import dataclass, field
from inspect import isawaitable
from typing import Literal

from nekopower.runtime.loop.events import (
    AgentEvent,
    MessageEndEvent,
    MessageStartEvent,
)
from nekopower.runtime.loop.loop import AfterToolCall, BeforeToolCall, CanPreDispatch, run_agent_loop
from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    TextContent,
    ToolResultMessage,
    UserMessage,
)
from nekopower.runtime.loop.provider import ModelProvider
from nekopower.runtime.loop.tool_history import (
    INTERRUPTED_TOOL_RUNNING,
    INTERRUPTED_TOOL_SKIPPED,
    INTERRUPTED_TOOL_UNKNOWN,
)
from nekopower.runtime.loop.tools import AgentTool
from nekopower.runtime.loop.turns import FinishTurn

EventListener = Callable[[AgentEvent], Awaitable[None] | None]
QueueMode = Literal["one_at_a_time", "all"]


@dataclass(frozen=True, slots=True)
class QueuedMessages:
    steering: tuple[AgentMessage, ...] = ()
    follow_up: tuple[AgentMessage, ...] = ()

    @property
    def count(self) -> int:
        return len(self.steering) + len(self.follow_up)


@dataclass(slots=True)
class AgentHarnessConfig:
    provider: ModelProvider
    model: str
    system: str
    tools: list[AgentTool] = field(default_factory=list)
    max_turns: int | None = None
    max_tool_calls_per_turn: int | None = None
    queue_mode: QueueMode = "one_at_a_time"
    session_id: str | None = None
    before_tool_call: BeforeToolCall | None = None
    after_tool_call: AfterToolCall | None = None
    finish_turn: FinishTurn | None = None
    # Local change: pure zero-prompt gate for streaming read-only tool pre-dispatch.
    can_pre_dispatch: CanPreDispatch | None = None


class SimpleCancellationToken:
    def __init__(self) -> None:
        self._cancelled = False

    def cancel(self) -> None:
        self._cancelled = True

    def is_cancelled(self) -> bool:
        return self._cancelled


class AgentHarness:
    """Reusable stateful agent brain independent of coding/UI policy."""

    def __init__(
        self,
        config: AgentHarnessConfig,
        *,
        messages: Sequence[AgentMessage] = (),
    ) -> None:
        self._config = config
        self._messages = list(messages)
        self._listeners: list[EventListener] = []
        self._current_signal: SimpleCancellationToken | None = None
        self._running = False
        self._steering_queue: deque[AgentMessage] = deque()
        self._follow_up_queue: deque[AgentMessage] = deque()
        # Local change: a stretch of work was begun for what is queued (``continue_``) and has not taken it
        # out of the queue yet. Taken from it now, the model would be asked with nothing new to answer.
        self._begun_for_queued = False

    @property
    def messages(self) -> tuple[AgentMessage, ...]:
        return tuple(self._messages)

    @property
    def config(self) -> AgentHarnessConfig:
        return self._config

    @property
    def is_running(self) -> bool:
        return self._running

    @property
    def queued_messages(self) -> QueuedMessages:
        return QueuedMessages(tuple(self._steering_queue), tuple(self._follow_up_queue))

    @property
    def pending_message_count(self) -> int:
        return self.queued_messages.count

    def has_queued_messages(self) -> bool:
        return bool(self._steering_queue or self._follow_up_queue)

    def append_message(self, message: AgentMessage) -> None:
        self._messages.append(message)

    def replace_messages(self, messages: Sequence[AgentMessage]) -> None:
        self._messages = list(messages)

    def subscribe(self, listener: EventListener) -> Callable[[], None]:
        self._listeners.append(listener)

        def unsubscribe() -> None:
            with suppress(ValueError):
                self._listeners.remove(listener)

        return unsubscribe

    def cancel(self) -> None:
        if self._current_signal is not None:
            self._current_signal.cancel()

    def steer(self, content: str) -> QueuedMessages:
        return self.steer_message(UserMessage(content=content))

    def steer_message(self, message: AgentMessage) -> QueuedMessages:
        self._steering_queue.append(message)
        return self.queued_messages

    def follow_up(self, content: str) -> QueuedMessages:
        return self.follow_up_message(UserMessage(content=content))

    def follow_up_message(self, message: AgentMessage) -> QueuedMessages:
        self._follow_up_queue.append(message)
        return self.queued_messages

    def clear_queues(self) -> QueuedMessages:
        snapshot = self.queued_messages
        self._steering_queue.clear()
        self._follow_up_queue.clear()
        return snapshot

    def pop_latest_follow_up(self) -> AgentMessage | None:
        return self._follow_up_queue.pop() if self._follow_up_queue else None

    def pop_latest_steering(self) -> AgentMessage | None:
        return self._steering_queue.pop() if self._steering_queue else None

    def prompt_message(self, message: AgentMessage, *, turns_taken: int = 0) -> AsyncIterator[AgentEvent]:
        """Run the loop on a message. ``turns_taken``: model requests already made that count against ``max_turns``."""
        self._ensure_not_running()
        self._running = True
        return self._run(prompts=(message,), turns_taken=turns_taken)

    def prompt(self, content: str) -> AsyncIterator[AgentEvent]:
        return self.prompt_message(UserMessage(content=content))

    def continue_(self) -> AsyncIterator[AgentEvent]:
        self._ensure_not_running()
        self._running = True
        self._begun_for_queued = self.has_queued_messages()
        return self._run()

    async def _run(
        self,
        *,
        prompts: Sequence[AgentMessage] = (),
        turns_taken: int = 0,
    ) -> AsyncIterator[AgentEvent]:
        signal = SimpleCancellationToken()
        self._current_signal = signal
        started_call_ids: set[str] = set()
        try:
            # Repair dangling tool calls here, not in prompt()/continue_(),
            # so the synthetic results flow through events and reach push
            # subscribers (persistence) as well as the consumer.
            repaired_from = len(self._messages)
            self._append_interrupted_tool_results(text=INTERRUPTED_TOOL_UNKNOWN)
            repairs = self._messages[repaired_from:]
            # Local change: close the inner loop generator before repairing
            # history or releasing ``_running`` so any pre-dispatched tool tasks
            # finish cancelling before the next turn can start.
            async with aclosing(
                run_agent_loop(
                    provider=self._config.provider,
                    model=self._config.model,
                    system=self._config.system,
                    messages=self._messages,
                    prompts=prompts,
                    prelude_messages=repairs,
                    tools=self._config.tools,
                    max_turns=self._config.max_turns,
                    max_tool_calls_per_turn=self._config.max_tool_calls_per_turn,
                    turns_taken=turns_taken,
                    signal=signal,
                    session_id=self._config.session_id,
                    get_steering_messages=self._drain_steering_messages,
                    get_follow_up_messages=self._drain_follow_up_messages,
                    before_tool_call=self._config.before_tool_call,
                    after_tool_call=self._config.after_tool_call,
                    finish_turn=self._config.finish_turn,
                    started_tool_call_ids=started_call_ids,
                    can_pre_dispatch=self._config.can_pre_dispatch,
                )
            ) as events:
                async for event in events:
                    await self._notify(event)
                    yield event
        finally:
            if signal.is_cancelled():
                repaired_from = len(self._messages)
                self._append_interrupted_tool_results(started_ids=started_call_ids)
                # The consumer is usually gone here; push the repairs to
                # subscribers. Listener errors are suppressed; cancellation
                # itself is not.
                for message in self._messages[repaired_from:]:
                    with suppress(Exception):
                        await self._notify(MessageStartEvent(message=message))
                        await self._notify(MessageEndEvent(message=message))
            if self._current_signal is signal:
                self._current_signal = None
            self._running = False

    async def _notify(self, event: AgentEvent) -> None:
        for listener in list(self._listeners):
            result = listener(event)
            if isawaitable(result):
                await result

    def _ensure_not_running(self) -> None:
        if self._running:
            raise RuntimeError(
                "AgentHarness is already running; use steer() or follow_up() to queue messages."
            )

    def _drain_steering_messages(self) -> tuple[AgentMessage, ...]:
        self._begun_for_queued = False
        return self._drain_queue(self._steering_queue)

    def _drain_follow_up_messages(self) -> tuple[AgentMessage, ...]:
        return self._drain_queue(self._follow_up_queue)

    def _drain_queue(self, queue: deque[AgentMessage]) -> tuple[AgentMessage, ...]:
        if not queue:
            return ()
        if self._config.queue_mode == "all":
            messages = tuple(queue)
            queue.clear()
            return messages
        return (queue.popleft(),)

    def append_interrupted_tool_results(self, *, text: str = INTERRUPTED_TOOL_RUNNING) -> int:
        before = len(self._messages)
        self._append_interrupted_tool_results(text=text)
        return len(self._messages) - before

    def _append_interrupted_tool_results(
        self,
        *,
        text: str = INTERRUPTED_TOOL_RUNNING,
        started_ids: set[str] | None = None,
    ) -> None:
        returned_ids = {
            message.tool_call_id
            for message in self._messages
            if isinstance(message, ToolResultMessage)
        }
        for message in tuple(self._messages):
            if not isinstance(message, AssistantMessage):
                continue
            for call in message.tool_calls:
                if call.id in returned_ids:
                    continue
                returned_ids.add(call.id)
                if started_ids is None:
                    repair_text = text
                elif call.id in started_ids:
                    repair_text = INTERRUPTED_TOOL_RUNNING
                else:
                    repair_text = INTERRUPTED_TOOL_SKIPPED
                self._messages.append(
                    ToolResultMessage(
                        tool_call_id=call.id,
                        tool_name=call.name,
                        content=[TextContent(text=repair_text)],
                        is_error=True,
                    )
                )
