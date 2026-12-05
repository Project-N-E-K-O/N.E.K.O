# Ported from huggingface/tau (https://github.com/huggingface/tau),
# commit 0d256d5729b76ad5dae2fef453b04da9b8241208, file src/tau_agent/__init__.py.
# Copyright (c) 2026 Alejandro AO. MIT License: see LICENSE in the loop package root.
# Local changes are listed below.

"""Portable Pi-compatible agent harness primitives, ported from Tau.

This package is the ``tau_agent`` core loop of huggingface/tau at commit
``0d256d5`` (release 0.4.10), kept in this repository and maintained here. It
is not synchronized with upstream; an upstream fix is taken by porting the
relevant commit by hand.

Changes from upstream:

* Python 3.11: the eleven PEP 695 ``type`` statements are plain assignments,
  and the recursive ``JSONValue`` is a ``typing_extensions.TypeAliasType``.
  Imports name ``nekopower.runtime.loop`` instead of ``tau_agent``.
* Live tool progress (``loop.py``): a tool's ``on_update`` calls are emitted as
  ``ToolExecutionUpdateEvent`` while the tool is still running. Upstream
  collected them and emitted them after the tool returned.
* Parallel read-only tools (``loop.py``, ``tools.py``): adjacent calls to tools
  declared ``execution_mode="parallel"`` run together, at most
  ``MAX_PARALLEL_TOOL_CALLS`` at a time; result messages still enter the
  transcript in call order. ``AgentTool.execution_mode`` now defaults to
  ``"sequential"`` so that running in parallel is opt-in.
* ``session/storage.py`` carries two ``noqa: ASYNC_BLOCK`` comments for this
  repository's blocking-call guard. Its coroutines do file work without
  suspending; the runtime drives them in a worker thread.
* Side-effect-aware interrupted tool results (``loop.py``, ``harness.py``,
  ``tool_history.py``): synthetic results distinguish queued calls skipped
  before execution (no side effects), calls interrupted mid-execution (possible
  partial side effects), and calls orphaned by crash/persistence loss (outcome
  unknown); duplicate-result repair still recognizes legacy interruption text.
* Per-turn tool call cap (``loop.py``, ``harness.py``): at most
  ``max_tool_calls_per_turn`` (defaulting to ``DEFAULT_MAX_TOOL_CALLS_PER_TURN``)
  tool calls are executed from a single assistant reply; overflow calls are
  skipped without executing (including during streaming pre-dispatch) and
  receive protocol-valid error tool results and matching loop events so the
  model can continue in smaller batches on the next turn.
* Streaming pre-dispatch for pure read-only tools (``loop.py``, ``harness.py``,
  ``tools.py``): tools opting into ``stream_pre_dispatch=True`` (alongside
  ``execution_mode="parallel"``) may start running under the shared
  ``MAX_PARALLEL_TOOL_CALLS`` semaphore as soon as ``ToolCallEndEvent`` arrives
  during streaming, gated by ``can_pre_dispatch`` and closed at the first
  non-eligible call or per-turn cap; results emit in exact original call order
  after ``AssistantDoneEvent``, and any stream error, abort, or cancellation
  cancels and awaits in-flight tasks cleanly.

Everything else keeps upstream behavior: ``prompt`` / ``steer`` /
``follow_up`` / ``cancel``, the tool hooks, ``finish_turn`` and the repair of
interrupted tool calls.
"""

# ruff: noqa: F401 - this module intentionally defines the public facade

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
from nekopower.runtime.loop.harness import (
    AgentHarness,
    AgentHarnessConfig,
    EventListener,
    QueuedMessages,
    SimpleCancellationToken,
)
from nekopower.runtime.loop.loop import DEFAULT_MAX_TOOL_CALLS_PER_TURN, run_agent_loop
from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    BashExecutionMessage,
    BranchSummaryMessage,
    CompactionSummaryMessage,
    CustomMessage,
    ImageContent,
    ResponseTiming,
    TextContent,
    ThinkingContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UsageCost,
    UserMessage,
    content_text,
    message_text,
)
from nekopower.runtime.loop.session import (
    BranchSummaryEntry,
    CompactionEntry,
    CustomEntry,
    CustomMessageEntry,
    JsonlSessionStorage,
    LabelEntry,
    LeafEntry,
    MessageEntry,
    ModelChangeEntry,
    SessionEntry,
    SessionInfoEntry,
    SessionState,
    ThinkingLevelChangeEntry,
)
from nekopower.runtime.loop.tools import (
    AgentTool,
    AgentToolResult,
    ToolCancellationToken,
    ToolExecutionMode,
    ToolExecutor,
    ToolUpdateCallback,
)
from nekopower.runtime.loop.turns import AgentTurnContext, AgentTurnDecision, FinishTurn
from nekopower.runtime.loop.types import JSONObject, JSONPrimitive, JSONValue

__all__ = [name for name in globals() if not name.startswith("_")]
