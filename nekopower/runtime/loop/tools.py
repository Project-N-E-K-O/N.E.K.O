# Ported from huggingface/tau (https://github.com/huggingface/tau),
# commit 0d256d5729b76ad5dae2fef453b04da9b8241208, file src/tau_agent/tools.py.
# Copyright (c) 2026 Alejandro AO. MIT License: see LICENSE in the loop package root.
# Local changes are listed in nekopower/runtime/loop/__init__.py.

"""Pi-compatible provider-neutral tool definitions and execution results."""

from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Literal, Protocol

from pydantic import Field, PrivateAttr, model_validator

from nekopower.runtime.loop.messages import ImageContent, TextContent, ToolCall, WireModel
from nekopower.runtime.loop.types import JSONValue

# Local change: set inside streaming pre-dispatch tasks so read-only tools can
# defer side effects (such as file-state baselines, image repeat counters, and
# spill files) until the model turn succeeds and the call is accepted in order.
STREAM_PRE_DISPATCH: ContextVar[bool] = ContextVar("nekopower_stream_pre_dispatch", default=False)


def is_stream_pre_dispatch() -> bool:
    """Return whether the current task is executing inside streaming pre-dispatch."""
    return bool(STREAM_PRE_DISPATCH.get())


class ToolCancellationToken(Protocol):
    def is_cancelled(self) -> bool:
        """Return whether tool execution should stop."""
        ...


class AgentToolResult(WireModel):
    """Final or partial result produced by a tool."""

    content: list[TextContent | ImageContent] = Field(default_factory=list)
    details: JSONValue = None
    added_tool_names: list[str] | None = None
    # Runtime-only: skip automatic follow-up when every final batch result opts in.
    terminate: bool | None = None
    # Local change: runtime-only deferred commit hook for streaming pre-dispatch.
    _pre_dispatch_commit: PreDispatchCommit | None = PrivateAttr(default=None)

    @model_validator(mode="before")
    @classmethod
    def _normalize_text_content(cls, value: object) -> object:
        if not isinstance(value, dict):
            return value
        data = dict(value)
        content = data.get("content")
        if isinstance(content, str):
            data["content"] = [TextContent(text=content)] if content else []
        return data

    @property
    def text(self) -> str:
        return "".join(block.text for block in self.content if isinstance(block, TextContent))

    def set_pre_dispatch_commit(self, commit: PreDispatchCommit | None) -> "AgentToolResult":
        """Attach a deferred commit hook invoked only if the pre-dispatched result is accepted."""
        self._pre_dispatch_commit = commit
        return self

    def take_pre_dispatch_commit(self) -> PreDispatchCommit | None:
        """Pop and return any deferred pre-dispatch commit hook."""
        commit = self._pre_dispatch_commit
        self._pre_dispatch_commit = None
        return commit


PreDispatchCommit = Callable[[], Awaitable[AgentToolResult | None] | AgentToolResult | None]


class ToolCallRenderer(Protocol):
    def __call__(self, arguments: Mapping[str, JSONValue]) -> str | None:
        """Return a frontend-friendly tool invocation, or ``None``."""
        ...


class ToolResultRenderer(Protocol):
    def __call__(self, result: AgentToolResult, *, expanded: bool) -> str | None:
        """Return frontend markup for a tool result, or ``None``."""
        ...


ToolUpdateCallback = Callable[[AgentToolResult], None]


class ToolExecutor(Protocol):
    def __call__(
        self,
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> Awaitable[AgentToolResult]:
        """Execute one validated tool call."""
        ...


ToolExecutionMode = Literal["sequential", "parallel"]
ToolArgumentPreparer = Callable[[object], Mapping[str, JSONValue]]


@dataclass(frozen=True, slots=True)
class AgentTool:
    """A tool exposed to the portable agent loop."""

    name: str
    label: str
    description: str
    parameters: Mapping[str, JSONValue]
    execute_fn: ToolExecutor
    prompt_snippet: str | None = None
    prompt_guidelines: tuple[str, ...] = ()
    prepare_arguments: ToolArgumentPreparer | None = None
    # Local change: upstream defaults to "parallel" but never reads the field.
    # The loop now runs adjacent "parallel" calls together, so running in
    # parallel is opt-in and only read-only tools declare it.
    execution_mode: ToolExecutionMode = "sequential"
    # Local change: opt-in flag for strictly pure read-only tools that the loop
    # may pre-dispatch during streaming as soon as ``ToolCallEndEvent`` arrives,
    # gated by ``can_pre_dispatch`` and closed at the first non-eligible call.
    stream_pre_dispatch: bool = False
    render_call: ToolCallRenderer | None = None
    render_result: ToolResultRenderer | None = None

    @property
    def input_schema(self) -> Mapping[str, JSONValue]:
        """Alias used by provider payload builders."""
        return self.parameters

    async def execute(
        self,
        tool_call_id: str,
        arguments: Mapping[str, JSONValue],
        signal: ToolCancellationToken | None = None,
        on_update: ToolUpdateCallback | None = None,
    ) -> AgentToolResult:
        """Execute a tool with Pi-compatible call-id and progress semantics."""
        return await self.execute_fn(tool_call_id, arguments, signal, on_update)


__all__ = [
    "AgentTool",
    "AgentToolResult",
    "PreDispatchCommit",
    "STREAM_PRE_DISPATCH",
    "ToolCall",
    "ToolCallRenderer",
    "ToolCancellationToken",
    "ToolExecutionMode",
    "ToolResultRenderer",
    "ToolExecutor",
    "ToolUpdateCallback",
    "is_stream_pre_dispatch",
]
