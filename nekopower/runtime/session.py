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

"""One task agent session: the loop wired to tools, context management and disk.

A session owns a harness from ``nekopower.runtime.loop`` and adds everything
around it:

* it is the harness's model provider, so it can manage the context before a
  request and retry once after a context overflow;
* it turns the loop's events into runtime events and appends every message to
  the session's JSONL transcript;
* it implements the commands (prompt, steer, follow-up, abort, close) and keeps
  a run going while its goal or queued notices call for it.

A session whose transcript file already exists continues that conversation,
with the system prompt and the tool definitions it was opened with before
(``snapshot.py``): the head of its requests stays the same from one
commission to the next. They are put together anew after the conversation
was summed up, and not before: a tool that came since the session was first
opened is told of from then on.
"""

from __future__ import annotations

import asyncio
import contextvars
import dataclasses
import functools
import hashlib
import json
import logging
import os
import re
import stat
import sys
import time
from collections.abc import AsyncIterator, Callable, Mapping, Sequence
from contextlib import AsyncExitStack
from datetime import datetime
from pathlib import Path
from typing import Any, Literal

from pydantic import ValidationError

from config.nekopower_settings import (
    BUILTIN_GROUP_BROWSER,
    BUILTIN_GROUP_HEADLESS_BROWSER,
    TASK_AGENT_MAX_TOOL_CALLS_PER_TURN,
)
from config.prompts import prompts_nekopower as texts
from nekopower.runtime import protocol
from nekopower.runtime import fork
from nekopower.runtime.context import (
    Compaction,
    ContextManager,
    ContextPolicy,
    Row,
    RowKind,
    SummaryCutShort,
    SummaryUsedToolError,
    Transcript,
    cap_parallel_batch_results,
    compact_ratio,
    estimate_tokens,
    kind_of,
    output_allowance,
)
from nekopower.runtime.guards import GoalNoProgressGuard, GoalRound, RepeatToolGuard, next_goal_round
from nekopower.runtime.host import HostBridge
from nekopower.runtime.loop.events import (
    AgentEvent,
    MessageEndEvent,
    MessageUpdateEvent,
    ToolExecutionEndEvent,
    ToolExecutionStartEvent,
    ToolExecutionUpdateEvent,
    TurnEndEvent,
)
from nekopower.runtime.loop.harness import AgentHarness, AgentHarnessConfig, SimpleCancellationToken
from nekopower.runtime.loop.loop import _provider_context
from nekopower.runtime.loop.messages import (
    AgentMessage,
    AssistantMessage,
    CustomMessage,
    ImageContent,
    TextContent,
    ToolCall,
    ToolResultMessage,
    Usage,
    UserMessage,
)
from nekopower.runtime.loop.provider import CancellationToken
from nekopower.runtime.loop.provider_events import (
    AssistantDoneEvent,
    AssistantErrorEvent,
    AssistantMessageEvent,
    AssistantStartEvent,
    TextDeltaEvent,
    ThinkingDeltaEvent,
    ThinkingStartEvent,
)
from nekopower.runtime.loop.session import (
    CompactionEntry,
    CustomEntry,
    CustomMessageEntry,
    JsonlSessionStorage,
    MessageEntry,
    SessionEntry,
    SessionInfoEntry,
    SessionState,
)
from nekopower.runtime.loop.session.entries import new_entry_id
from nekopower.runtime.loop.tool_history import repair_tool_history
from nekopower.runtime.loop.tools import AgentTool, AgentToolResult
from nekopower.runtime.loop.turns import AgentTurnContext, AgentTurnDecision
from nekopower.runtime.model import (
    WIRE_TEXT_PART_MAX_TOKENS,
    ContextOverflowError,
    ErrorKind,
    FallbackPreparation,
    LLMClientProvider,
    ModelFallbackInfo,
    ModelRequestError,
    RequestRefusedError,
    classify_model_error,
    parse_combined_overflow,
    window_from_overflow,
)
from nekopower.runtime.permissions import make_permission_hook
from nekopower.runtime.precompact import (
    PrecompactSidecar,
    apply_precompact_to_rows,
    clear_precompact,
    read_precompact,
    sidecar_is_valid_for_rows,
    sidecar_is_warm_early_return,
    write_precompact,
)
from nekopower.runtime.prompt import build_system_prompt, wrap_system_reminder
from nekopower.runtime.snapshot import (
    REASON_COMPACTED,
    REASON_MOVED,
    REASON_OPENED,
    REASON_PRESET,
    SystemSnapshot,
    ToolDefinition,
    definitions_of,
    read_snapshot,
    write_snapshot,
)
from nekopower.runtime.tools import build_tools
from nekopower.runtime.tools.base import (
    INVALID_ARGUMENTS_KEY,
    FileStateTracker,
    SessionInbox,
    SpillStore,
    ToolContext,
    ToolError,
    define_tool,
    resolve_path,
)
from nekopower.runtime.tools.goal import GOAL_NAMESPACE, GoalState, evaluate_goal_stop
from nekopower.runtime.tools.jobs import (
    NOTICE_INLINE_BYTES,
    Job,
    JobRegistry,
    PendingNotice,
    bounded_label,
    completion_notice,
    preview_completion_notice,
)
from nekopower.runtime.tools.monitor import MonitorRegistry
from nekopower.runtime.tools.plan import PLAN_FILENAME, PLAN_NAMESPACE, PlanState, read_plan_for_reinject
from nekopower.runtime.tools.tasks import TASKS_FILENAME, TaskDagStore
from nekopower.runtime.tools.todo import TodoState

logger = logging.getLogger(__name__)

TRANSCRIPT_FILE = fork.TRANSCRIPT_FILE
OUTPUTS_DIRECTORY = fork.OUTPUTS_DIRECTORY
TODO_NAMESPACE = "nekopower.todos"
# Which entry holds the text that opened the commission under way (``prompt`` with ``opening``).
COMMISSION_NAMESPACE = "nekopower.commission"
# Persisted provenance marking whether historical tool results / summaries came from a managed host.
MANAGED_CONTEXT_NAMESPACE = "nekopower.managed_context"
# Persisted commission ownership token for private task boards so failed clears cannot resurrect stale tasks.
TASK_BOARD_NAMESPACE = "nekopower.task_board"
# The smallest window a session is managed for; ``protocol.ModelConfig`` takes no less.
MIN_CONTEXT_WINDOW = protocol.MIN_CONTEXT_WINDOW
# After an abort the run is given this long to unwind before its task is cancelled.
ABORT_GRACE_SECONDS = 15.0
CLOSE_GRACE_SECONDS = 5.0
# Within one long run the runtime context is repeated after this much time.
RUNTIME_CONTEXT_INTERVAL_SECONDS = 1800.0
# Pauses before the second and third attempt at appending one transcript entry.
APPEND_RETRY_DELAYS: tuple[float, ...] = (0.2, 1.0)
_TAIL_STEP_BYTES = 65536
MAX_OUTPUT_CUT_OFF_NUDGES = 3
MAX_EMPTY_COMPLETION_NUDGES = 2
MAX_INVALID_TOOL_NUDGES = 2
MAX_TOTAL_RECOVERY_NUDGES = 4
_INPUT_POLL_SECONDS = 0.1
_SUMMARY_REQUIRED: contextvars.ContextVar[bool] = contextvars.ContextVar(
    "_nekopower_summary_required", default=False
)
_SUMMARY_WITHDRAWN_OUT: contextvars.ContextVar[list[tuple[str, ...]] | None] = contextvars.ContextVar(
    "_nekopower_summary_withdrawn_out", default=None
)
_FALLBACK_KIND: contextvars.ContextVar[Literal["main", "summary", "ephemeral"]] = contextvars.ContextVar(
    "_nekopower_fallback_kind", default="main"
)
_REPLY_LANGUAGE_RE = re.compile(
    r"questions with their options, in ([^,.\n]+), whatever language",
)

EventSink = protocol.EventSink

# Sensitive path segments rejected by the pure lexical pre-dispatch guard.
_PRE_DISPATCH_SENSITIVE_SEGMENTS = frozenset({".git", ".ssh", ".aws", ".gnupg"})


def _lexically_inside(target: Path, root: Path) -> bool:
    """Return whether ``target`` lies inside ``root`` by pure lexical path normalization (zero disk IO)."""
    target_key = os.path.normcase(os.path.normpath(str(target)))
    root_key = os.path.normcase(os.path.normpath(str(root)))
    if target_key == root_key:
        return True
    try:
        return os.path.commonpath([root_key, target_key]) == root_key
    except ValueError:
        return False


def _has_sensitive_relative_segment(target: Path, root: Path) -> bool:
    """Return whether the path below ``root`` enters a sensitive credential/VCS directory or ``.env`` file."""
    target_key = os.path.normcase(os.path.normpath(str(target)))
    root_key = os.path.normcase(os.path.normpath(str(root)))
    if target_key == root_key:
        return False
    try:
        rel = os.path.relpath(target_key, root_key)
    except ValueError:
        return True
    parts = [part.lower() for part in Path(rel).parts if part not in ("", ".")]
    if any(part in _PRE_DISPATCH_SENSITIVE_SEGMENTS for part in parts):
        return True
    if parts and (parts[-1] == ".env" or parts[-1].startswith(".env.")):
        return True
    return False


def _is_pure_timer_wake_text(text: str) -> bool:
    """Return whether a non-human prompt consists solely of timer-wake frame(s)."""
    from config.prompts.prompts_nekopower_sessions import FRAME_INDENT, FRAME_MARKER, WAKE_TIMER_NOTICE

    prefix = WAKE_TIMER_NOTICE.split("{", 1)[0]
    marker_prefix = FRAME_MARKER.split("{", 1)[0]
    saw_timer_intro = False
    for line in text.splitlines():
        if not line.strip():
            continue
        if line.startswith(FRAME_INDENT) or line.startswith(marker_prefix):
            continue
        if line.startswith(prefix):
            saw_timer_intro = True
            continue
        return False
    return saw_timer_intro


# The tools a turn may end after with nothing said: each tells the model to end
# its turn once only waiting remains, and what it waits for starts the next one.
# ``subagent`` and ``start_team`` start task agents whose results are brought to
# the session; ``hand_over`` gives the commission away. A turn that ends so is
# not taken for one that came to nothing.
_ENDS_TURN_SILENTLY = frozenset({"subagent", "start_team", "hand_over"})
# The same of what is reached through ``more_tools``, by the tool that was
# reached: a wake that was set, a question another session answers later, a
# commission handed to a member, a member opened for a piece of work; and a
# note, where it asks to be told when the turn it begins is over. Not a group
# that was read, nor a tool that leaves nothing to wait for (a session found
# or read, a goal looked at).
_WAITS_THROUGH_MORE_TOOLS = frozenset({"schedule_wake", "ask_session", "hand", "open"})
# The notice in which the runtime says what changed about itself (``_inject_runtime_context``).
_RUNTIME_CONTEXT_NOTICE = "notice:runtime_context"
# What the runtime puts in after a turn with calls in it that reminds the session of how it
# works and gives it nothing to do: with one of these behind a call after which only waiting
# remains, only waiting remains still (``_only_waiting_remains``). Not what tells it to do
# something over (a batch that half ended the turn, a reply that was cut off), nor what the
# host says of how much may still be used.
_BRINGS_NO_WORK = frozenset(
    {_RUNTIME_CONTEXT_NOTICE, "notice:todo_reminder", "notice:plan_reminder", "notice:tasks", "notice:background_active"}
)

def _only_waiting_remains(messages: Sequence[Any]) -> bool:
    """Whether what a turn did last, before a reply with nothing in it, was a call after which only waiting remains.

    Of the tool results right in front of that reply (one batch of
    calls), any that went through: a call that failed set nothing going.
    What the runtime says of itself between them and the reply (the
    time, the jobs that run, the todo list, a reminder to keep the todo
    list or of plan mode: ``_BRINGS_NO_WORK``) is looked past: it brings
    the session no work. Not anything else that came in between (what
    the user said, what a task agent handed back): that is to be acted on.
    """
    results: list[ToolResultMessage] = []
    at = len(messages) - 2
    while at >= 0 and isinstance(messages[at], CustomMessage) and messages[at].custom_type in _BRINGS_NO_WORK:
        at -= 1
    while at >= 0 and isinstance(messages[at], ToolResultMessage):
        results.append(messages[at])
        at -= 1
    calls = {
        block.id: block
        for block in (getattr(messages[at], "content", None) or [] if at >= 0 else [])
        if isinstance(block, ToolCall)
    }
    for result in results:
        if result.is_error:
            continue
        if result.tool_name in _ENDS_TURN_SILENTLY:
            return True
        made = calls.get(result.tool_call_id)
        if result.tool_name != "more_tools" or made is None:
            continue
        reached = str(made.arguments.get("tool") or "").strip()
        given = made.arguments.get("arguments")
        if reached in _WAITS_THROUGH_MORE_TOOLS:
            return True
        if reached == "message_session" and isinstance(given, dict) and given.get("notify_when_done") is True:
            return True
    return False


def _sanitize_user_message_for_transcript(message: AgentMessage) -> AgentMessage:
    """Replace inline base64 image payloads on persisted user messages with compact placeholders.

    The live in-memory ``UserMessage`` keeps its ``ImageContent`` blocks for the
    active turn, while ``transcript.jsonl`` avoids multi-megabyte base64 disk
    and replay bloat.
    """
    if not isinstance(message, UserMessage) or not isinstance(message.content, list):
        return message
    if not any(isinstance(block, ImageContent) for block in message.content):
        return message
    sanitized: list[TextContent | ImageContent] = []
    for block in message.content:
        if isinstance(block, ImageContent):
            padding = 2 if block.data.endswith("==") else 1 if block.data.endswith("=") else 0
            approx_bytes = max(0, (len(block.data) // 4) * 3 - padding)
            sanitized.append(
                TextContent(
                    text=(
                        f"[Inbound image omitted from persisted transcript "
                        f"({block.mime_type}, ~{approx_bytes} bytes).]"
                    )
                )
            )
        else:
            sanitized.append(block)
    return message.model_copy(update={"content": sanitized})


class SessionError(Exception):
    """A session could not be created or a command could not be accepted."""


def _stand_in(definition: ToolDefinition) -> AgentTool:
    """Return a tool that answers for one the session was opened with and that is not there now.

    The model is still told of it (the tool definitions of a session stay
    as they were), so a call has to be answered: with what it can do about it.
    """

    async def unavailable(args: dict[str, Any], call: Any) -> str:
        del args, call
        raise ToolError(texts.TOOL_UNAVAILABLE.replace("<<NAME>>", definition.name))

    return define_tool(
        {
            "name": definition.name,
            "description": definition.description,
            # Anything is taken: the call is refused for what it is, not for how it was written.
            "parameters": {"type": "object", "properties": {}},
        },
        unavailable,
    )


def _drive(coroutine: Any) -> Any:
    """Run a coroutine that never suspends; used to call storage from a thread."""
    try:
        coroutine.send(None)
    except StopIteration as stop:
        return stop.value
    coroutine.close()
    raise RuntimeError("the storage coroutine suspended unexpectedly")


class TranscriptStorage(JsonlSessionStorage):
    """The ported storage plus recovery from an append that was cut short."""

    def ensure_uncompressed(self) -> None:
        """Restore ``transcript.jsonl`` from ``transcript.jsonl.gz`` when reopening a cold session."""
        if self.path.is_file():
            return
        from nekopower.runtime.transcript_io import TRANSCRIPT_ARCHIVE_FILE, decompress_transcript

        if (self.path.parent / TRANSCRIPT_ARCHIVE_FILE).is_file():
            decompress_transcript(self.path.parent)
            self._parsed = None

    def drop_torn_tail(self) -> bool:
        """Remove an incomplete last line; return whether the file was changed.

        Every entry is appended as one line that ends in a newline. A file that
        does not end in one was being written when its process died (or the
        write failed half way). Left alone, the fragment makes the transcript
        unreadable for good, and the next entry would be glued onto it. The
        fragment is an entry that was never completely written, so nothing
        that was saved is lost. A last line that is complete JSON only lacks
        its newline and is kept.
        """
        self.ensure_uncompressed()
        with self._locked(exclusive=True):
            try:
                with self.path.open("rb+") as file:
                    size = file.seek(0, os.SEEK_END)
                    if size == 0:
                        return False
                    file.seek(size - 1)
                    if file.read(1) == b"\n":
                        return False
                    file.seek(0)
                    data = file.read()
                    start = data.rfind(b"\n") + 1
                    try:
                        complete = isinstance(json.loads(data[start:].decode("utf-8")), dict)
                    except ValueError:
                        complete = False
                    if complete:
                        file.seek(0, os.SEEK_END)
                        file.write(b"\n")
                    else:
                        file.truncate(start)
                        logger.warning(
                            "dropped an incomplete last entry (%d bytes) from %s",
                            size - start,
                            self.path,
                        )
                    file.flush()
                    os.fsync(file.fileno())
            except FileNotFoundError:
                return False
            self._parsed = None
            return True

    def last_entry_id(self) -> str | None:
        """Return the id of the entry on the last line, or ``None`` if there is none."""
        with self._locked(exclusive=False):
            try:
                with self.path.open("rb") as file:
                    position = file.seek(0, os.SEEK_END)
                    tail = b""
                    # Read backwards until the start of the last line is in hand.
                    while position > 0:
                        step = min(_TAIL_STEP_BYTES, position)
                        position -= step
                        file.seek(position)
                        tail = file.read(step) + tail
                        body = tail.rstrip(b"\n")
                        cut = body.rfind(b"\n")
                        if cut != -1:
                            tail = body[cut + 1:]
                            break
                    else:
                        tail = tail.rstrip(b"\n")
            except FileNotFoundError:
                return None
        try:
            payload = json.loads(tail.decode("utf-8"))
        except ValueError:
            return None
        entry_id = payload.get("id") if isinstance(payload, dict) else None
        return entry_id if isinstance(entry_id, str) else None

    def sync(self) -> None:
        """Have what the file holds written to the disk."""
        with self._locked(exclusive=True):
            # Opened for writing: where a file is flushed through its handle,
            # one that only reads cannot be.
            with self.path.open("ab") as file:
                os.fsync(file.fileno())


class SessionRecorder:
    """Appends entries to the JSONL transcript in order, off the event loop.

    The storage ported with the loop does blocking file work inside its
    coroutines (lock, write, fsync). Each call is therefore driven in a worker
    thread, one at a time, by a single writer task.
    """

    def __init__(self, path: Path) -> None:
        self._storage = TranscriptStorage(path)
        self._queue: asyncio.Queue[SessionEntry] = asyncio.Queue()
        self._writer: asyncio.Task[None] | None = None
        # Set when the file may end in a fragment: before the first read, and
        # after an append that failed.
        self._check_tail = True
        # Entries that never reached the disk: id -> the parent they had.
        self._lost: dict[str, str | None] = {}
        # True after an entry was given up on, until a write succeeds again.
        self._failing = False
        # What to call once an entry is in the file: id -> the call.
        self._saved: dict[str, Callable[[], None]] = {}
        self.last_id: str | None = None

    def _read_blocking(self) -> list[SessionEntry]:
        self._storage.ensure_uncompressed()
        if self._check_tail:
            self._storage.drop_torn_tail()
            self._check_tail = False
        return _drive(self._storage.read_all())

    def _is_saved_blocking(self, entry: SessionEntry) -> bool:
        """Settle what a failed write left behind; say whether ``entry`` is in the file.

        A fragment at the end is removed. The entry counts as saved when it is
        the last complete line: its write reached the file whole and only a
        later step (syncing it to disk) failed. That step is made up for
        here, before the entry is said to be saved: whoever is told so
        (``link``'s ``saved``) takes it to be on the disk.
        """
        self._storage.drop_torn_tail()
        saved = self._storage.last_entry_id() == entry.id
        if saved:
            self._storage.sync()
        # Cleared only now: had any step failed, the next attempt must look
        # again instead of writing the entry a second time unseen.
        self._check_tail = False
        return saved

    def _append_blocking(self, entry: SessionEntry) -> None:
        # After a failed write the entry may be in the file already; writing
        # it a second time would give the transcript two entries with one id.
        self._storage.ensure_uncompressed()
        if self._check_tail and self._is_saved_blocking(entry):
            return
        try:
            _drive(self._storage.append(entry))
        except BaseException:
            # The write may have stopped half way; look before the next one.
            self._check_tail = True
            raise

    async def read_all(self) -> list[SessionEntry]:
        return await asyncio.to_thread(self._read_blocking)

    def link(self, entry: SessionEntry, *, saved: Callable[[], None] | None = None) -> SessionEntry:
        """Chain ``entry`` behind the previous one and queue it for writing.

        ``saved`` is called once the entry is in the file, and not at all
        when it had to be given up on.
        """
        entry.parent_id = self.last_id
        self.last_id = entry.id
        if saved is not None:
            self._saved[entry.id] = saved
        self._queue.put_nowait(entry)
        if self._writer is None or self._writer.done():
            self._writer = asyncio.ensure_future(self._write())
        return entry

    async def _write(self) -> None:
        while True:
            entry = await self._queue.get()
            try:
                await self._append(entry)
                saved = self._saved.pop(entry.id, None)
                if saved is not None and entry.id not in self._lost:
                    try:
                        saved()
                    except Exception:  # noqa: BLE001 - what is told of a write must not stop the writing
                        logger.exception("telling that a transcript entry is saved failed")
            finally:
                self._queue.task_done()

    async def _append(self, entry: SessionEntry) -> None:
        """Write one entry, trying again after a failure before giving it up.

        A failed write must not stop the session, and it must not break the
        saved chain either: every entry names its parent, and a transcript in
        which a parent is missing cannot be loaded again. So an entry whose
        parent was given up on is attached to the nearest ancestor that did
        reach the disk.
        """
        while entry.parent_id in self._lost:
            entry.parent_id = self._lost[entry.parent_id]
        # While writes keep failing, later entries get one attempt each, so a
        # full disk does not hold up the session (or its closing) for long.
        delays = () if self._failing else APPEND_RETRY_DELAYS
        for delay in (*delays, None):
            try:
                await asyncio.to_thread(self._append_blocking, entry)
            except Exception:  # noqa: BLE001 - a failed write must not stop the session
                if delay is None:
                    logger.exception(
                        "could not append to the session transcript; the entry is dropped"
                    )
                    try:
                        saved = await asyncio.to_thread(self._is_saved_blocking, entry)
                    except Exception:  # noqa: BLE001 - the file cannot even be inspected
                        saved = False
                    if not saved:
                        self._lost[entry.id] = entry.parent_id
                    self._failing = True
                    return
                logger.warning("appending to the session transcript failed; trying again", exc_info=True)
                await asyncio.sleep(delay)
            else:
                self._failing = False
                return

    async def flush(self) -> None:
        await self._queue.join()

    def gave_up_on(self, entry_id: str | None) -> bool:
        """Whether an entry was given up on: it could not be written, and is not on the record."""
        return entry_id is not None and entry_id in self._lost

    async def close(self) -> None:
        await self.flush()
        writer, self._writer = self._writer, None
        if writer is not None:
            writer.cancel()
            await asyncio.gather(writer, return_exceptions=True)


class SessionHarness(AgentHarness):
    """The ported harness plus what a session needs to reach inside it."""

    @property
    def message_list(self) -> list[AgentMessage]:
        """The very list the loop appends to; rewritten in place by compaction."""
        return self._messages

    @property
    def current_signal(self) -> SimpleCancellationToken | None:
        return self._current_signal

    @property
    def cancelled(self) -> bool:
        signal = self._current_signal
        return signal is not None and signal.is_cancelled()

    def withdraw_queued(self, message: AgentMessage) -> bool:
        """``remove_queued`` for what whoever gave it wants back; not where the work under way was begun for it."""
        return not self._begun_for_queued and self.remove_queued(message)

    def remove_queued(self, message: AgentMessage) -> bool:
        """Take one specific message object out of the queues, if it is still there."""
        for queue in (self._steering_queue, self._follow_up_queue):
            for index, queued in enumerate(queue):
                if queued is message:
                    del queue[index]
                    return True
        return False


class _SummaryQuotaStopped(BaseException):
    """Raised inside ``_summarize`` when shared free daily quota stops the session or fallback."""


class _SummaryQuotaSkipped(BaseException):
    """Raised inside ``_summarize`` when shared free quota denies summary but preserves a prepaid main request."""


class TaskAgentSession(SessionInbox):
    """A running task agent. Create one with ``TaskAgentSession.open``."""

    def __init__(
        self,
        spec: protocol.TaskAgentSpec,
        host: HostBridge,
        emit: EventSink,
        *,
        model: LLMClientProvider | None = None,
        platform: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.spec = spec
        self.session_id = spec.session_id
        self._host = host
        self._emit_sink = emit
        # Explicit cache breakpoints pay a write surcharge that only a later
        # request reading the same head within the provider's cache time pays
        # back: a tool loop sends many such requests. A dialogue session (the
        # messenger) mostly sends one per turn, and a session opened only to be
        # summed up after its cache has gone cold sends one: both stay on the
        # provider's implicit caching.
        self._model = (
            model
            if model is not None
            else LLMClientProvider(
                spec.model,
                explicit_cache=spec.prompt_profile != "dialogue" and not spec.idle_compaction,
            )
        )
        if isinstance(self._model, LLMClientProvider):
            # The provider may turn out to take no pictures; the host is told
            # so it can remember that for the sessions it starts later.
            self._model.on_images_refused = self._images_refused
            self._model.on_model_fallback = self._on_model_fallback
            self._model.prepare_fallback = self._prepare_model_fallback
            self._model.allow_fallback = self._allow_model_fallback
        self._summarize_with_fallback = False
        self._fallback_quota_blocked: bool = False
        self._summary_usage_emitted: int = 0
        self._persisted_managed_context = False
        self._managed_context_recorded = False
        self._managed_context_flushed = False
        self._managed_marker_entry_id: str | None = None
        self._task_board_epoch: int = 0
        self._readable_roots: tuple[Path, ...] = ()
        self._withheld_tools: frozenset[str] = frozenset()
        self._tool_by_name: dict[str, AgentTool] = {}
        self._platform = platform if platform is not None else sys.platform
        self._clock = clock if clock is not None else (lambda: datetime.now().astimezone())
        self._seq = 0
        # Texts taken through prompt, steer and follow_up; see EndedEvent.inputs.
        self._inputs = 0
        # Those of them that are not in the conversation yet, each with its
        # number (see TakenEvent) and the sender's (``PromptCommand.serial``).
        self._given: list[tuple[int, AgentMessage, int | None]] = []
        # Those of them no person wrote (``human`` False), until they are in
        # the conversation.
        self._not_human: list[AgentMessage] = []
        self._closing = False
        self._abort_requested = False
        self._abort_keep_queue = False
        # True while what runs is the summing up asked for by ``compact``.
        self._compacting = False
        self._run_task: asyncio.Task[None] | None = None
        self._abort_timer: asyncio.TimerHandle | None = None
        self._human_in_run = False
        self._timer_wake_run = False
        self._goal_round: GoalRound | None = None
        self._last_assistant: AssistantMessage | None = None
        self._context_due = True
        self._context_injected_at = 0.0
        self._time_context_injected_at = 0.0
        self._last_request_started_at: float | None = None
        self._last_sent_prefix_sig: tuple[str, str, str, str] | None = None
        self._last_withdrawn_sig: tuple[str, ...] = ()
        self._last_request_prefix_changed = False
        self._pending_taken_flush = False
        self._diag_head: tuple[str, tuple[AgentTool, ...], int] | None = None
        self._last_runtime_snapshot: tuple[Any, ...] | None = None
        self._last_emitted_todos: tuple[tuple[str, str], ...] = ()
        self._last_emitted_tasks: tuple[str, ...] = ()
        self._tasks_anchored_after_compaction = False
        self._tasks_externally_changed = False
        self._pending_task_ops: set[asyncio.Task[None]] = set()
        self._output_nudges = 0
        self._empty_nudges = 0
        self._invalid_tool_nudges = 0
        self._recovery_nudges = 0
        self._turns_since_last_compaction = 0
        self._rapid_compactions = 0
        self._compaction_breaker_tripped = False
        self._compaction_breaker_notified = False
        self._turns_since_breaker_tripped = 0
        self._breaker_overflow_compaction_used = False
        self._turns_since_todo_write = 0
        self._turns_since_todo_nudge = 0
        self._turns_since_task_write = 0
        self._turns_since_task_nudge = 0
        self._last_image_hash: str | None = None
        self._consecutive_image_count = 0
        self._reply_language_hint: str | None = None
        self._repeat = RepeatToolGuard()
        self._goal_no_progress = GoalNoProgressGuard()
        self._goal_idle_wrapup_rounds = 0
        self._closed_goal_info: tuple[str, str] | None = None
        self._goal_sentinel_due = False
        self._last_error_kind: ErrorKind | None = None
        self._last_summary_model_error = False
        self._last_summary_error_model: str | None = None
        self._ephemeral_tasks: dict[str, tuple[asyncio.Task[None], SimpleCancellationToken]] = {}
        self._precompute_task: asyncio.Task[None] | None = None
        self._precompact_sidecar: PrecompactSidecar | None = None
        self._precompact_checked = False
        # (With the number it has among the texts the session was given, see ``_inputs``.)
        self._pending_redirect: tuple[str, bool, int] | None = None
        self._pending_budget_resumed = False
        self._consecutive_poll_turns = 0
        self._round_tool_calls = 0
        self._round_tool_errors = 0
        self._round_error_sigs: list[str] = []
        self._tool_context: ToolContext | None = None
        self._system = ""
        # Every tool a call can be carried out by: those there are now, and a
        # stand-in for each the session was opened with that is not.
        self._tools: list[AgentTool] = []
        # Those there are now.
        self._executors: list[AgentTool] = []
        # These gateway tools follow a commission, not its persistent session.
        # They belong to live requests but never to the shared system snapshot.
        self._commission_tools: list[AgentTool] = []
        # Fresh user input only. Consume it at the next summary, even when
        # it asked for the same device as the commission that opened here.
        self._wanted_device_groups: tuple[str, ...] = ()
        # A summary can run again after a provider refuses a request. Keep
        # this input's groups until an ordinary model request gets a reply.
        self._unanswered_device_groups: tuple[str, ...] = ()
        self._browser_click_context = False
        self._browser_track: str | None = None
        self._device_fold_due = False
        self._device_fold_at = 0
        # What the model is told of, as the snapshot has it.
        self._wire_tools: list[AgentTool] = []
        self._workdir = Path(".")
        self._session_dir = Path(".")
        # How often the conversation has been summed up, and whether what
        # follows a summary (a new snapshot) is still to be done.
        self._compactions = 0
        self._compaction_due = False
        self._tokens_before_compaction = 0
        # The entry of the latest summary made here, to ask the record whether it took it.
        self._compaction_entry_id: str | None = None
        # The entry of the text that opened the commission under way, which a
        # summary leaves as it is; and that text as a message, from the
        # moment it is handed over until it is in the transcript.
        self._opening_entry_id: str | None = None
        self._opening_message: AgentMessage | None = None
        # What the head of its requests was put together for (``SystemSnapshot.head_of``).
        self._head_of = ""
        # Which prompt profile produced the current system prompt (``SystemSnapshot.prompt_profile``).
        self._prompt_profile: protocol.PromptProfile = spec.prompt_profile
        # Whether the last request of the conversation the session was
        # opened with failed (``_restore``); looked at before its first one.
        self._last_request_failed = False
        # Whether the goal the session has was given with this start of it
        # (``spec.goal``): that one is the goal of what is opened next.
        self._goal_of_this_start = False
        # Whether the goal the session was started with has been made the
        # session's goal, or the commission it was for has been opened.
        self._goal_given = False
        # The window the conversation is managed for.
        self._window = spec.model.context_window
        # The output a request asks for: what the model is configured for,
        # less in a small window (``output_allowance``).
        self._max_output = output_allowance(spec.model.context_window, spec.model.max_output_tokens)
        self._gateway: Any = None
        self._file_state: FileStateTracker | None = None
        self._space_root: Path | None = (
            Path(os.path.abspath(spec.space_root))
            if isinstance(spec.space_root, str) and spec.space_root.strip()
            else None
        )
        # True once prompt caching is confirmed for the session's primary model
        # (from host capability hint or observed cache_read/cache_write usage).
        self._cache_observed: bool = bool(spec.cache_supported)
        # ``time.monotonic()`` of the last reply from the primary model in this
        # opening; None before the first. Says whether its cache is likely warm.
        self._primary_reply_at: float | None = None
        # Set in _open.
        self._recorder: SessionRecorder
        self.harness: SessionHarness
        self.transcript: Transcript
        self.context: ContextManager
        self.jobs: JobRegistry
        self.monitors: MonitorRegistry
        self.plan: PlanState
        self.todos: TodoState
        self.goals: GoalState
        self.tasks: TaskDagStore | None = None

    # ------------------------------------------------------------------
    # Creation
    # ------------------------------------------------------------------

    @classmethod
    async def open(
        cls,
        spec: protocol.TaskAgentSpec,
        host: HostBridge,
        emit: EventSink,
        *,
        model: LLMClientProvider | None = None,
        platform: str | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> "TaskAgentSession":
        """Create the session, continuing its transcript if one exists."""
        session = cls(spec, host, emit, model=model, platform=platform, clock=clock)
        await session._open()
        return session

    async def _open(self) -> None:
        spec = self.spec
        # Absolute from here on. The model is told where saved output lies and
        # hands such paths back to the tools, which resolve relative paths
        # against the working directory, not against this process's own.
        workdir = Path(os.path.abspath(spec.workdir))
        session_dir = Path(os.path.abspath(spec.session_dir))
        if not await asyncio.to_thread(workdir.is_dir):
            raise SessionError(f'workdir "{spec.workdir}" is not a directory')
        try:
            await asyncio.to_thread(session_dir.mkdir, parents=True, exist_ok=True)
        except OSError as exc:
            raise SessionError(f'session_dir "{spec.session_dir}" cannot be created: {exc}') from exc

        self._recorder = SessionRecorder(session_dir / TRANSCRIPT_FILE)
        try:
            entries = await self._recorder.read_all()
            state = SessionState.from_entries(entries) if entries else None
        except Exception as exc:  # noqa: BLE001 - a damaged transcript fails the start
            raise SessionError(f"the session transcript cannot be read: {exc}") from exc

        self.todos = TodoState(on_change=self._save_todos)
        self.goals = GoalState(
            default_rounds=spec.limits.goal_default_rounds,
            max_rounds=spec.limits.goal_max_rounds,
            on_change=self._save_goal,
        )
        self.plan = PlanState(session_dir / PLAN_FILENAME, on_change=self._save_plan)
        shared_board = bool(spec.task_board_path and spec.task_board_path.strip())
        board_path: Path | None
        if shared_board:
            board_path = Path(os.path.abspath(str(spec.task_board_path)))
        elif spec.top_level:
            board_path = session_dir / TASKS_FILENAME
        else:
            board_path = None
        if board_path is not None:
            self.tasks = TaskDagStore(board_path, shared=shared_board)
            await asyncio.to_thread(self.tasks.load)
        else:
            self.tasks = None
        self.jobs = JobRegistry(self._job_finished)
        self.monitors = MonitorRegistry(self.deliver_notice, authorize=self._authorize_monitor_delivery)
        spill = SpillStore(session_dir / OUTPUTS_DIRECTORY)
        tool_context = ToolContext(
            session_id=self.session_id,
            workdir=workdir,
            spill=spill,
            host=self._host,
            limits=spec.limits,
            supports_images=spec.model.supports_images,
            platform=self._platform,
            inbox=self,
            jobs=self.jobs,
            todos=self.todos,
            goals=self.goals,
            emit_report=self._emit_report,
            knows=self._knows,
            top_level=spec.top_level,
            session_dir=session_dir,
            plan=self.plan,
            monitors=self.monitors,
            clear_for_plan=self._clear_for_plan,
            goal_evidence=self._goal_evidence_excerpt,
            goal_redacted=self._has_managed_context,
            tasks=self.tasks,
            task_board_path=board_path if shared_board else None,
            task_owner=spec.task_owner,
        )
        self._tool_context = tool_context
        self._file_state = tool_context.file_state
        # A session made from another by copying what was said in it
        # (``fork.py``) reads the tool output that one kept where it is:
        # what was said names those files.
        readable = [spill.directory]
        for custom in state.custom_entries if state is not None else ():
            if custom.namespace != fork.FORK_NAMESPACE:
                continue
            # Where the session it was made from kept its output, and
            # where the ones that one was made from kept theirs.
            behind = custom.data.get("outputs_behind")
            for kept_there in (custom.data.get("outputs"), *(behind if isinstance(behind, list) else ())):
                if isinstance(kept_there, str) and kept_there:
                    readable.append(Path(kept_there))
        from nekopower.runtime.execution import managed_tool

        call_id_var: contextvars.ContextVar[str] = contextvars.ContextVar("_nekopower_tool_call_id", default="")
        base_host = self._host

        class _CallScopedHost:
            @property
            def capabilities(self) -> frozenset[str]:
                return base_host.capabilities

            async def call(self, session_id: str, callback: str, payload: dict[str, Any]) -> dict[str, Any] | None:
                if (
                    (
                        callback == "decide_permission"
                        or (callback == "execution_action" and payload.get("phase") == "begin")
                    )
                    and payload.get("tool") == "read"
                    and isinstance(payload.get("path"), str)
                    and payload["path"].lower().endswith(".md")
                ):
                    cid = call_id_var.get("")
                    if cid and "tool_call_id" not in payload:
                        payload = {**payload, "tool_call_id": cid}
                return await base_host.call(session_id, callback, payload)

        scoped_host = _CallScopedHost()

        def _bind_read_call_id(wrapped: AgentTool) -> AgentTool:
            orig_execute = wrapped.execute_fn

            async def execute_with_call_id(
                tool_call_id: str,
                arguments: Any,
                signal: Any = None,
                on_update: Any = None,
            ) -> Any:
                tok = call_id_var.set(str(tool_call_id or ""))
                try:
                    return await orig_execute(tool_call_id, arguments, signal, on_update)
                finally:
                    call_id_var.reset(tok)

            return dataclasses.replace(wrapped, execute_fn=execute_with_call_id)

        builtins = build_tools(tool_context, disabled=spec.disabled_tools)
        executors = [
            managed_tool(tool, scoped_host, self.session_id, workdir, tuple(readable), self.jobs,  # type: ignore[arg-type]
                         spill=spill, cap=lambda *args: self.context.cap_tool_result(*args),
                         plan_state=self.plan, monitors=self.monitors) for tool in builtins
        ]
        self._managed_tools = {wrapped.name for original, wrapped in zip(builtins, executors) if wrapped is not original}
        executors = [
            _bind_read_call_id(tool) if tool.name == "read" and tool.name in self._managed_tools else tool
            for tool in executors
        ]
        gateway_tool_names: frozenset[str] = frozenset()
        if spec.gateway is not None:
            # Capabilities the host serves (plugin entries, MCP tools) join the
            # built-in tools. The host decides permissions for them itself.
            from nekopower.runtime.tools.gateway import GatewayError, connect_gateway

            try:
                self._gateway, gateway_tools = await connect_gateway(
                    spec.gateway.url,
                    spec.gateway.token,
                    reserved={tool.name for tool in executors},
                    disabled=spec.disabled_tools,
                )
            except GatewayError as exc:
                raise SessionError(f"the capability gateway cannot be reached: {exc}") from exc
            gateway_tool_names = frozenset(tool.name for tool in gateway_tools)
            self._commission_tools = [tool for tool in gateway_tools if tool.name in self._gateway.commission_tools]
            self._wanted_device_groups = tuple(sorted(set(self._gateway.device_groups.values())))
            self._unanswered_device_groups = self._wanted_device_groups
            focus = spec.gateway.opening_browser_context
            browser_groups = {BUILTIN_GROUP_BROWSER, BUILTIN_GROUP_HEADLESS_BROWSER}
            registered_browser_groups = set(self._wanted_device_groups) & browser_groups
            self._browser_click_context = (
                focus
                if focus is not None
                else bool(self._wanted_device_groups) and set(self._wanted_device_groups) <= browser_groups
            )
            self._browser_track = (
                next(iter(registered_browser_groups))
                if len(registered_browser_groups) == 1
                else None
            )
            executors = sorted([*executors, *gateway_tools], key=lambda tool: tool.name)
        self._workdir, self._session_dir = workdir, session_dir
        self._executors = executors
        # Known before the snapshot is looked at, which says how often the
        # conversation had been summed up when it was made.
        self._compactions = len(state.compaction_entries) if state is not None else 0
        # A session that goes on with a conversation begins its requests as
        # it did before, with the tools it was told of then. A tool that
        # came since is told of after the next summary, when the head of
        # the requests changes anyway. One that has nothing said yet is put
        # together from what there is now.
        snapshot = await asyncio.to_thread(read_snapshot, session_dir) if state is not None else None
        if snapshot is None or snapshot.workdir not in ("", str(workdir)):
            # A moved session's system prompt must name its new working directory.
            await self._renew_snapshot(REASON_OPENED if snapshot is None else REASON_MOVED)
        else:
            # An interrupted summary still owes the host a completion event.
            # Its recovery renews the snapshot before the first model request.
            self._compaction_due = snapshot.compactions is not None and snapshot.compactions != self._compactions
            if snapshot.refresh_on_resume and not spec.idle_compaction and not self._compaction_due:
                await self._renew_snapshot(REASON_COMPACTED)
            elif (
                ((spec.head_of and snapshot.head_of != spec.head_of) or snapshot.prompt_profile != spec.prompt_profile)
                and not spec.idle_compaction and not self._compaction_due
            ):
                # Put together for another preset than the one it is opened
                # as (also one that does not say what it was for): what it
                # is told of its role and the tools it has are this one's
                # from its first request. Told by what is kept with it, so
                # however the session came to be opened as another, and
                # whatever became of the start that made this. (Not for the
                # host's own summary of an idle session, which reads the
                # head the provider kept; nor before a summary that is
                # still owed, after which it is put together anew in any
                # case.)
                await self._renew_snapshot(REASON_PRESET)
            else:
                self._adopt(snapshot)
        # Fixed for as long as the session is open: a run looks its tools up
        # here by name. Every tool there is now, and a stand-in for each the
        # model is still told of that is not there. What the model is told
        # of (``_wire_tools``) changes after a summary, and never names a
        # tool that is not among these.
        there = {tool.name for tool in executors}
        self._tools = [*executors, *(tool for tool in self._wire_tools if tool.name not in there)]
        self._readable_roots = tuple(readable)
        self._tool_by_name = {tool.name: tool for tool in self._tools}
        withheld_tools = (frozenset(spec.disabled_tools) | {tool.name for tool in self._tools}) - there
        self._withheld_tools = withheld_tools

        raw_before_tool_call = make_permission_hook(
            workdir=workdir,
            host=scoped_host,  # type: ignore[arg-type]
            session_id=self.session_id,
            is_cancelled=lambda: self.harness.cancelled,
            # Reading back a result kept there is not reading
            # outside the working directory.
            readable=tuple(readable),
            # Called, these are answered by what stands in for
            # them, which does nothing: nobody is asked about them.
            # Those the session was opened without, and any other
            # the model is told of that is not there now. (Never
            # one that is there after all.)
            withheld=withheld_tools,
            managed=self._managed_tools,
            plan_state=self.plan,
            gateway_tools=gateway_tool_names,
        )

        async def _before_tool_call(call: ToolCall) -> tuple[bool, str | None]:
            tok = call_id_var.set(str(getattr(call, "id", "") or ""))
            try:
                return await raw_before_tool_call(call)
            finally:
                call_id_var.reset(tok)

        self.harness = SessionHarness(
            AgentHarnessConfig(
                provider=self,
                model=spec.model.model,
                system=self._system,
                tools=self._tools,
                max_turns=spec.limits.max_turns,
                max_tool_calls_per_turn=TASK_AGENT_MAX_TOOL_CALLS_PER_TURN,
                queue_mode="all",
                session_id=self.session_id,
                before_tool_call=_before_tool_call,
                after_tool_call=self._after_tool_call,
                finish_turn=self._finish_turn,
                can_pre_dispatch=self._can_pre_dispatch,
            ),
            messages=state.messages if state is not None else (),
        )
        self.transcript = Transcript(self.harness.message_list, new_entry_id)
        if state is not None:
            self._restore(state)
            if self.tasks is not None and not self.tasks.shared:
                self._task_board_epoch = await asyncio.to_thread(
                    self.tasks.reconcile_board_epoch, self._task_board_epoch
                )
        else:
            self._recorder.link(SessionInfoEntry(cwd=str(workdir)))
        self.harness.subscribe(self._on_harness_event)

        self.context = ContextManager(
            policy=ContextPolicy(
                window=spec.model.context_window,
                max_output=self._max_output,
                # The part of the window it is summed up from: kept when the
                # session comes to be managed for a smaller window.
                threshold_ratio=compact_ratio(spec.model.context_window, spec.model.compact_at),
            ),
            spill=spill,
            summarize=self._summarize,
            new_entry_id=new_entry_id,
            fixed_tokens=await self._fixed_tokens(),
            image_retention=dict(spec.image_retention),
            image_pools=dict(spec.image_pools),
            image_evict_at=dict(spec.image_evict_at),
            on_summary_overflow=self._learn_window,
        )
        self._diag_head = (
            self._system,
            tuple(self._wire_tools),
            max(0, int(spec.space_brief_tokens or 0)),
        )
        if self._gateway is not None:
            self._gateway.compactions = self._compactions
        if spec.goal is not None and self.goals.current is None:
            self.goals.create(spec.goal.objective, spec.goal.max_rounds)
            self._goal_of_this_start = True
            self._goal_given = True
        self._emit(
            protocol.StartedEvent(
                session_id=self.session_id,
                resumed=state is not None,
                tools=[tool.name for tool in self._wire_tools],
            )
        )

    def _adopt(self, snapshot: SystemSnapshot) -> None:
        """Use the system prompt and the tool definitions the session was opened with before.

        A tool is carried out by what there is now and described as it was
        then. One that is not there now gets a stand-in, which says so when
        it is called.
        """
        by_name = {tool.name: tool for tool in self._executors}
        scoped = {tool.name for tool in self._commission_tools}
        wire: list[AgentTool] = []
        for definition in snapshot.tools:
            if definition.name in scoped:
                continue
            tool = by_name.get(definition.name) or _stand_in(definition)
            wire.append(
                dataclasses.replace(tool, description=definition.description, parameters=definition.parameters)
            )
        self._system = snapshot.system
        self._head_of = snapshot.head_of
        self._prompt_profile = snapshot.prompt_profile
        self._wire_tools = [*wire, *self._visible_commission_tools()]

    def _visible_commission_tools(self) -> list[AgentTool]:
        return [tool for tool in self._commission_tools if tool.name in self._gateway.commission_tools]

    async def _refresh_device_tools(self, *, compacted: bool = False) -> None:
        gateway = self._gateway
        if not self._commission_tools or not gateway.device_groups:
            return
        # Only a whole summary made while this commission held the session
        # may fold its tools. A disk replay or forced truncation may not.
        fold = (compacted and self._device_fold_at > 0) or self._device_fold_due
        if not (fold or gateway.device_list_dirty):
            return
        from nekopower.runtime.tools.gateway import GatewayError

        try:
            definitions = await gateway.list_tools(
                compactions=self._device_fold_at if fold else None,
                wanted=self._wanted_device_groups or self._unanswered_device_groups,
            )
        except GatewayError:
            # The host still controls every call. Keep the last usable list
            # and retry on the next request instead of losing the session.
            logger.warning("could not refresh device tools for session %s", self.session_id)
            self._device_fold_due = fold
            return
        self._device_fold_due = False
        gateway.device_list_dirty = False
        if fold:
            self._wanted_device_groups = ()
            self._device_fold_at = 0
        by_name = {tool.name: tool for tool in self._commission_tools}
        # Keep all original executors. This list alone changes what the next
        # model request describes and removes the group's guidance with it.
        for definition in definitions:
            name = definition["name"]
            if name in by_name and name in gateway.commission_tools:
                by_name[name] = dataclasses.replace(
                    by_name[name], description=definition["description"], parameters=definition["inputSchema"]
                )
        self._commission_tools = list(by_name.values())
        self._wire_tools = [tool for tool in self._wire_tools if tool.name not in by_name] + self._visible_commission_tools()
        if not compacted:
            self.context.fixed_tokens = await self._fixed_tokens()
            self.context.invalidate()
            self._diag_head = (
                self._system,
                tuple(self._wire_tools),
                max(0, int(self.spec.space_brief_tokens or 0)),
            )

    async def _renew_snapshot(self, reason: str) -> bool:
        """Put the system prompt and the tool definitions together from what there is now, and keep them.

        Returns True when ``system.json`` was written cleanly to disk, False if persisting failed.
        """
        spec = self.spec
        scoped = {tool.name for tool in self._commission_tools}
        if spec.idle_compaction and reason == REASON_COMPACTED:
            # Keep the same prompt and tools the summary request used.
            baseline = [tool for tool in self._wire_tools if tool.name not in scoped]
        else:
            baseline = [tool for tool in self._executors if tool.name not in scoped]
            self._system = build_system_prompt(
                tool_names=[tool.name for tool in baseline],
                workdir=str(self._workdir),
                platform=self._platform,
                instructions=spec.instructions,
                instructions_encoded=spec.instructions_encoded,
                prompt_profile=spec.prompt_profile,
            )
            self._wire_tools = [*baseline, *self._visible_commission_tools()]
            # What it is put together for from here on. (Kept as it was above:
            # the head is the one the summary request used.)
            self._head_of = spec.head_of
            self._prompt_profile = spec.prompt_profile
        snapshot = SystemSnapshot(
            self._system,
            definitions_of(baseline),
            reason,
            time.time(),
            workdir=str(self._workdir),
            compactions=self._compactions,
            refresh_on_resume=spec.idle_compaction or spec.workspace_brief_unavailable,
            head_of=self._head_of,
            prompt_profile=self._prompt_profile,
        )
        try:
            await asyncio.to_thread(write_snapshot, self._session_dir, snapshot)
            return True
        except Exception:  # noqa: BLE001 - the session works without the file
            # Opened again, it finds the snapshot from before or none, and
            # goes on with that or with one put together then.
            logger.warning("the system snapshot of session %s could not be written", self.session_id, exc_info=True)
            return False

    async def _fixed_tokens(self) -> int:
        """Return the size of what every request begins with: the system prompt and the tool definitions."""
        from utils.tokenize import acount_tokens

        fixed_text = self._system + json.dumps(
            [[tool.name, tool.description, dict(tool.parameters)] for tool in self._wire_tools],
            ensure_ascii=False,
        )
        return await acount_tokens(fixed_text)

    def _restore(self, state: SessionState) -> None:
        by_id = {entry.id: entry for entry in state.entries}
        for entry_id, message in zip(state.context_entry_ids, self.harness.message_list):
            entry = by_id.get(entry_id)
            kind: RowKind
            if entry is not None and entry.type == "compaction":
                kind = "summary"
            elif entry is not None and entry.type == "message":
                kind = kind_of(message)
            else:
                kind = "notice"
            self.transcript.register(message, entry_id, kind)
        self._recorder.last_id = state.active_leaf_id
        unmanaged_compaction_ids: set[str] = set()
        for custom in state.custom_entries:
            if custom.namespace == TODO_NAMESPACE:
                self.todos.restore(custom.data.get("items"))
            elif custom.namespace == GOAL_NAMESPACE:
                self.goals.restore(custom.data)
            elif custom.namespace == PLAN_NAMESPACE:
                self.plan.restore(custom.data)
            elif custom.namespace == COMMISSION_NAMESPACE:
                # The last one counts: the commission the session was on.
                entry_id = custom.data.get("entry_id")
                self._opening_entry_id = entry_id if isinstance(entry_id, str) and entry_id else None
            elif custom.namespace == MANAGED_CONTEXT_NAMESPACE:
                if custom.data.get("managed") is True:
                    self._persisted_managed_context = True
                    self._managed_context_recorded = True
                    self._managed_context_flushed = True
                elif custom.data.get("managed") is False and isinstance(custom.data.get("compaction_id"), str):
                    unmanaged_compaction_ids.add(custom.data["compaction_id"])
            elif custom.namespace == TASK_BOARD_NAMESPACE:
                raw_epoch = custom.data.get("board_epoch")
                if isinstance(raw_epoch, int) and not isinstance(raw_epoch, bool) and raw_epoch > self._task_board_epoch:
                    self._task_board_epoch = raw_epoch
            elif custom.namespace == fork.FORK_NAMESPACE:
                # Everything before this was said in another session, and
                # copied: its to-do list, plan, and goal were that one's. (The
                # entries after it are this session's own.)
                self.todos.restore(None)
                self.goals.restore(None)
                self.plan.clear()
                self._task_board_epoch = 0
        if not self._persisted_managed_context:
            from nekopower.runtime.execution import EXECUTION_TOOLS

            if any(ce.id not in unmanaged_compaction_ids for ce in state.compaction_entries) or any(
                self._is_managed_notice(m)
                or (
                    isinstance(m, ToolResultMessage)
                    and (
                        (isinstance(m.details, dict) and m.details.get("managed") is True)
                        or (
                            m.tool_name in EXECUTION_TOOLS
                            and not (isinstance(m.details, dict) and m.details.get("managed") is False)
                        )
                    )
                )
                for m in self.harness.message_list
            ):
                # Entry-level or legacy transcript provenance: any managed tool result,
                # managed/untagged notice, untagged execution output, or compaction
                # lacking an explicit per-compaction unmanaged proof fails closed.
                self._persisted_managed_context = True
                self._managed_context_flushed = True
        self._last_emitted_tasks = self._restore_emitted_tasks_from_history()
        if self.goals.current is not None and self.goals.current.phase in ("complete", "blocked"):
            self._closed_goal_info = (self.goals.current.phase, self.goals.current.objective)
        self._compactions = len(state.compaction_entries)
        replies = [message for message in self.harness.message_list if isinstance(message, AssistantMessage)]
        self._last_request_failed = bool(replies) and replies[-1].stop_reason == "error"
        if self._file_state is not None:
            succeeded_read_ids = {
                message.tool_call_id
                for message in self.harness.message_list
                if isinstance(message, ToolResultMessage) and message.tool_name == "read" and not message.is_error
            }
            for message in self.harness.message_list:
                if isinstance(message, AssistantMessage):
                    for tool_call in message.tool_calls:
                        if (
                            tool_call.name != "read"
                            or tool_call.id not in succeeded_read_ids
                            or not isinstance(tool_call.arguments, dict)
                        ):
                            continue
                        raw = tool_call.arguments.get("file_path") or tool_call.arguments.get("path")
                        if isinstance(raw, str) and raw.strip():
                            self._file_state.record_restored_path(resolve_path(self._workdir, raw))
                elif (
                    isinstance(message, CustomMessage)
                    and message.custom_type == "notice:compaction_reread"
                    and isinstance(message.details, dict)
                ):
                    raw_paths = message.details.get("paths")
                    if isinstance(raw_paths, list):
                        for raw_path in raw_paths:
                            if isinstance(raw_path, str) and raw_path.strip():
                                self._file_state.record_restored_path(resolve_path(self._workdir, raw_path))

    # ------------------------------------------------------------------
    # Events and persistence
    # ------------------------------------------------------------------

    def _emit(self, event: Any) -> None:
        self._seq += 1
        event.seq = self._seq
        try:
            self._emit_sink(protocol.dump(event))
        except Exception:  # noqa: BLE001 - a broken sink must not break the session
            logger.exception("the event sink failed")

    def _images_refused(self, said: str = "", about_model: bool = True) -> None:
        """The provider takes no pictures (at all, or not this session's); the session goes on without them."""
        self._emit(
            protocol.ModelCapabilityEvent(
                session_id=self.session_id, supports_images=False, reason=str(said)[:300], lasting=bool(about_model)
            )
        )

    def _on_model_fallback(self, info: ModelFallbackInfo) -> None:
        """Emit a structured fallback event without leaking credentials."""
        fb_kind = _FALLBACK_KIND.get()
        self._emit(
            protocol.ModelFallbackEvent(
                session_id=self.session_id,
                from_model=info.from_model,
                to_model=info.to_model,
                reason=info.reason,
                status_code=info.status_code,
                window_shrunk=info.window_shrunk,
                from_context_window=info.from_context_window,
                to_context_window=info.to_context_window,
                compacted=info.compacted,
                adjusted_max_tokens=info.adjusted_max_tokens,
                summary=(fb_kind == "summary"),
                ephemeral=(fb_kind == "ephemeral"),
            )
        )

    def _has_free_model_slot(self, *, fallback_only: bool = False) -> bool:
        """Return whether the targeted model slot(s) use the built-in free-access credential."""
        primary = self.spec.model
        fallback = primary.fallback_model
        fallback_free = fallback is not None and str(fallback.api_key or "").strip() == "free-access"
        if fallback_only:
            return fallback_free
        return str(primary.api_key or "").strip() == "free-access" or fallback_free

    async def _fits_hard_window(self, reserve_tokens: int = 0) -> bool:
        """Return whether the current conversation fits inside the model's hard input window."""
        hard_input_limit = max(0, self._window - self._max_output)
        return (await self._size()) + reserve_tokens <= hard_input_limit

    async def _prepare_model_fallback(
        self,
        fallback: protocol.ModelConfig,
        reason: str,
        status_code: int | None,
        request_max_tokens: int | None = None,
    ) -> FallbackPreparation:
        """Prepare context and output allowance before a main-turn availability fallback.

        Invoked only for primary harness conversation turns (never for
        standalone ``_run_ephemeral`` or ``_summarize`` requests). When the
        fallback model has a smaller context window than the primary model and
        the current conversation exceeds the pre-compaction ratio of the
        fallback window, compact or prune safely using the fallback model for
        summarization without mutating the primary model's learned window, while
        preserving any tighter request-specific ``max_tokens`` clamp.
        """
        from config.nekopower_settings import TASK_AGENT_MODEL_SWITCH_PRECOMPACT_RATIO

        del reason, status_code
        if not self._allow_model_fallback(fallback):
            if getattr(self, "_fallback_quota_blocked", False):
                abort_reason = (
                    f"fallback model {fallback.model} blocked: "
                    "free agent daily quota exceeded"
                )
            else:
                abort_reason = (
                    f"fallback model {fallback.model} blocked: "
                    "session holds managed content authorized only for the primary model recipient"
                )
            return FallbackPreparation(
                messages=(),
                system=self._system,
                tools=self._wire_tools,
                max_tokens=None,
                abort_reason=abort_reason,
            )
        from nekopower.runtime.model import is_same_model_target

        primary = self.spec.model
        same_recipient = is_same_model_target(primary, fallback)
        managed_host = bool(getattr(self, "_managed_tools", ())) or "execution_action" in self._host.capabilities
        window_shrunk = fallback.context_window < primary.context_window
        precompact_limit = int(fallback.context_window * TASK_AGENT_MODEL_SWITCH_PRECOMPACT_RATIO)
        sent = await self._size()
        compacted = False

        # On a managed host switching to a different model recipient, never
        # mutate the session with fallback pre-compaction (which writes a
        # summary / reread notice that transitions the session to managed).
        summary_usage_before_fb = self._summary_usage_emitted
        fallback_quota_aborted = False
        if (
            fallback.context_window < max(self._window, primary.context_window)
            and sent > precompact_limit
            and (same_recipient or not managed_host)
        ):
            saved = (self._window, self._max_output, self.context.policy)
            compactions_before = self._compactions
            fb_allowance = output_allowance(fallback.context_window, fallback.max_output_tokens)
            target_ratio = min(self.context.policy.threshold_ratio, TASK_AGENT_MODEL_SWITCH_PRECOMPACT_RATIO)
            self._summarize_with_fallback = True
            try:
                precompute_task = self._precompute_task
                self._cancel_precompute()
                if precompute_task is not None and not precompute_task.done():
                    await asyncio.gather(precompute_task, return_exceptions=True)
                self._window = fallback.context_window
                self._max_output = fb_allowance
                self.context.policy = dataclasses.replace(
                    self.context.policy,
                    window=fallback.context_window,
                    max_output=fb_allowance,
                    threshold_ratio=target_ratio,
                )
                await self._fit(force=False, or_drop=True)
                if self._compaction_due:
                    await self._after_compaction()
                sent = await self._size()
                if sent > precompact_limit:
                    await self._fit(force=True, or_drop=True)
                    if self._compaction_due:
                        await self._after_compaction()
                    sent = await self._size()
                compacted = self._compactions > compactions_before
            except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
                fallback_quota_aborted = True
                compacted = self._compactions > compactions_before
            finally:
                self._summarize_with_fallback = False
                self._window, self._max_output, self.context.policy = saved
                self.context.invalidate()
        if fallback_quota_aborted:
            return FallbackPreparation(
                messages=(),
                system=self._system,
                tools=self._wire_tools,
                max_tokens=None,
                estimated_tokens=sent,
                compacted=compacted,
                abort_reason=(
                    f"fallback model {fallback.model} blocked: "
                    "free agent daily quota exceeded"
                ),
            )
        if self._summary_usage_emitted > summary_usage_before_fb and self._has_free_model_slot(fallback_only=True):
            signal = self.harness.current_signal
            if signal is None or not signal.is_cancelled():
                stopped = await self._budget_spent(signal, quota_only=True)
                if stopped or not self._allow_model_fallback(fallback):
                    return FallbackPreparation(
                        messages=(),
                        system=self._system,
                        tools=self._wire_tools,
                        max_tokens=None,
                        estimated_tokens=sent,
                        compacted=compacted,
                        abort_reason=(
                            f"fallback model {fallback.model} blocked: "
                            "free agent daily quota exceeded"
                        ),
                    )

        fb_allowance = output_allowance(fallback.context_window, fallback.max_output_tokens)
        room = fallback.context_window - sent - 256
        if room < 256:
            return FallbackPreparation(
                messages=(),
                system=self._system,
                tools=self._wire_tools,
                max_tokens=None,
                estimated_tokens=sent,
                compacted=compacted,
                abort_reason=(
                    f"fallback model {fallback.model} context window ({fallback.context_window}) "
                    f"is too small for the current request (~{sent} tokens)"
                ),
            )
        adjusted_max_tokens = min(fb_allowance, room)
        if request_max_tokens is not None:
            adjusted_max_tokens = min(adjusted_max_tokens, request_max_tokens)
        prepared_messages, _withdrawn = await self._project_withdrawn_space_notes(
            _provider_context(self.harness.message_list)
        )
        if window_shrunk:
            notice = wrap_system_reminder(
                texts.model_fallback_window_notice(
                    primary.model,
                    fallback.model,
                    primary.context_window,
                    fallback.context_window,
                    compacted=compacted,
                )
            )
            prepared_messages = [
                *prepared_messages,
                CustomMessage(custom_type="notice:model_fallback", content=notice, display=False),
            ]
        return FallbackPreparation(
            messages=prepared_messages,
            system=self._system,
            tools=self._wire_tools,
            max_tokens=adjusted_max_tokens,
            estimated_tokens=sent,
            compacted=compacted,
        )

    def _can_pre_dispatch(self, call: ToolCall) -> bool:
        """Pure, zero-IO, zero-prompt predicate for streaming read-only tool pre-dispatch.

        Returns True only when the call targets a strictly read-only built-in
        tool declared ``stream_pre_dispatch=True`` and is guaranteed to be
        auto-allowed without prompting the user or invoking host audit callbacks.
        """
        tool = self._tool_by_name.get(call.name)
        if (
            tool is None
            or tool.execution_mode != "parallel"
            or not tool.stream_pre_dispatch
            or call.name in self._withheld_tools
        ):
            return False
        args = call.arguments
        if not isinstance(args, Mapping) or INVALID_ARGUMENTS_KEY in args:
            return False

        raw_path: str | None
        if call.name in {"read", "read_image"}:
            raw = args.get("file_path")
            if raw is None:
                raw = args.get("path")
            if not isinstance(raw, str) or not raw.strip():
                return False
            raw_path = raw.strip()
        elif call.name in {"glob", "grep"}:
            pattern = args.get("pattern")
            if not isinstance(pattern, str) or not pattern.strip():
                return False
            raw = args.get("path")
            if raw is None or (isinstance(raw, str) and not raw.strip()):
                raw_path = None
            elif isinstance(raw, str):
                raw_path = raw.strip()
            else:
                return False
        else:
            return False

        if raw_path is None:
            candidate = self._workdir
        else:
            if (
                "\x00" in raw_path
                or raw_path == "~"
                or raw_path.startswith(("~/", "~\\"))
                or raw_path.startswith(("\\\\", "//"))
            ):
                return False
            joined = raw_path if os.path.isabs(raw_path) else os.path.join(str(self._workdir), raw_path)
            candidate = Path(os.path.normpath(joined))

        # Reading the session's own plan.md bypasses both decide_permission and execution_action.
        if call.name == "read" and self.plan is not None:
            cand_key = os.path.normcase(os.path.normpath(str(candidate)))
            plan_key = os.path.normcase(os.path.normpath(str(self.plan.plan_path)))
            if cand_key == plan_key:
                return True

        # Never pre-dispatch when a host permission/execution callback could prompt or write audit state.
        if call.name in self._managed_tools or "decide_permission" in self._host.capabilities:
            return False

        matched_root: Path | None = None
        for root in (self._workdir, *self._readable_roots):
            if _lexically_inside(candidate, root):
                matched_root = root
                break
        if matched_root is None:
            return False
        if _has_sensitive_relative_segment(candidate, matched_root):
            return False
        if self._tool_context is not None and candidate in self._tool_context.spill.protected:
            return False
        return True

    def _emit_report(self, payload: dict[str, Any]) -> None:
        self._emit(protocol.ReportEvent(session_id=self.session_id, **payload))

    def _knows(self) -> int:
        """Return up to which of the texts it was given the session has read."""
        unread = [number for number, _message, _serial in self._given]
        if self._pending_redirect is not None:
            unread.append(self._pending_redirect[2])
        return min(unread) - 1 if unread else self._inputs

    def _save_todos(self) -> None:
        self._recorder.link(CustomEntry(namespace=TODO_NAMESPACE, data={"items": self.todos.items}))

    def _save_goal(self) -> None:
        goal = self.goals.current
        if goal is not None and goal.phase in ("complete", "blocked"):
            self._closed_goal_info = (goal.phase, goal.objective)
        elif goal is not None and goal.phase == "active":
            self._closed_goal_info = None
            self._goal_sentinel_due = False
        self._recorder.link(CustomEntry(namespace=GOAL_NAMESPACE, data=self.goals.to_json()))

    def _save_plan(self) -> None:
        self._recorder.link(CustomEntry(namespace=PLAN_NAMESPACE, data=self.plan.to_json()))

    def _on_managed_marker_saved(self) -> None:
        self._managed_context_flushed = True

    def _record(self, message: AgentMessage, *, saved: Callable[[], None] | None = None) -> None:
        """Append one message to the transcript and register it; ``saved`` is called once it is in the file."""
        from nekopower.runtime.execution import EXECUTION_TOOLS

        has_managed_host = bool(getattr(self, "_managed_tools", ())) or "execution_action" in self._host.capabilities
        managed_tool_names = getattr(self, "_managed_tools", frozenset()) | EXECUTION_TOOLS
        # If this session already holds managed context whose provenance marker
        # has not yet been confirmed on disk (e.g. a transient disk failure dropped
        # the earlier marker/tool result), re-queue a fresh marker right before any
        # derived assistant reply or when the previous marker was lost.
        if self._persisted_managed_context and not self._managed_context_flushed:
            force_requeue = isinstance(message, AssistantMessage) or (
                self._managed_marker_entry_id is not None and self._managed_marker_entry_id in self._recorder._lost
            )
            if force_requeue:
                self._note_managed_provenance(managed=True, force=True)

        entry: SessionEntry
        entry_marks_managed = False
        if isinstance(message, CustomMessage):
            if message.custom_type in self._MANAGED_CONTEXT_NOTICE_TYPES and self._is_managed_notice(message):
                self._note_managed_provenance(managed=True)
                entry_marks_managed = True
            entry = CustomMessageEntry(
                custom_type=message.custom_type,
                content=message.content,
                display=message.display,
                details=message.details,
            )
            kind: RowKind = "notice"
        elif isinstance(message, ToolResultMessage) and message.tool_name in managed_tool_names:
            # Stamp provenance atomically onto the persisted tool result itself
            # so a crash or dropped trailing entry cannot mask managed origin.
            if isinstance(message.details, dict):
                stamped_details: Any = {**message.details, "managed": has_managed_host}
            elif message.details is None:
                stamped_details = {"managed": has_managed_host}
            else:
                stamped_details = {"value": message.details, "managed": has_managed_host}
            persisted_msg = message.model_copy(update={"details": stamped_details})
            message.details = stamped_details
            if has_managed_host:
                self._note_managed_provenance(managed=True)
                entry_marks_managed = True
            entry = MessageEntry(message=persisted_msg)
            kind = kind_of(message)
        else:
            persisted_msg = _sanitize_user_message_for_transcript(message)
            entry = MessageEntry(message=persisted_msg)
            kind = kind_of(message)

        effective_saved = saved
        if entry_marks_managed:
            if saved is None:
                effective_saved = self._on_managed_marker_saved
            else:
                orig_saved = saved

                def _chained_saved() -> None:
                    self._on_managed_marker_saved()
                    orig_saved()

                effective_saved = _chained_saved

        self._recorder.link(entry, saved=effective_saved)
        self.transcript.register(message, entry.id, kind)
        if message is self._opening_message:
            # Noted in the transcript, so that a session opened later knows
            # which text a summary is to leave alone.
            self._opening_message = None
            self._opening_entry_id = entry.id
            self._recorder.link(CustomEntry(namespace=COMMISSION_NAMESPACE, data={"entry_id": entry.id}))

    def _note_managed_provenance(self, *, managed: bool, force: bool = False) -> None:
        """Persist monotonic managed-context provenance so reopened sessions know historical origin."""
        if not managed:
            return
        self._persisted_managed_context = True
        if self._managed_context_flushed:
            return
        previous_lost = (
            self._managed_marker_entry_id is not None and self._managed_marker_entry_id in self._recorder._lost
        )
        if force or not self._managed_context_recorded or previous_lost:
            self._managed_context_recorded = True
            marker = CustomEntry(namespace=MANAGED_CONTEXT_NAMESPACE, data={"managed": True})
            self._managed_marker_entry_id = marker.id
            self._recorder.link(marker, saved=self._on_managed_marker_saved)

    def _restore_emitted_tasks_from_history(self) -> tuple[str, ...]:
        """Reconstruct the last task-board snapshot shown in restored transcript notices."""
        restored: tuple[str, ...] = ()
        for message in self.harness.message_list:
            if not isinstance(message, CustomMessage):
                continue
            if message.custom_type == _RUNTIME_CONTEXT_NOTICE:
                if isinstance(message.details, dict) and "tasks_emitted" in message.details:
                    flag = message.details["tasks_emitted"]
                    if flag is not None:
                        restored = ("(restored)",) if bool(flag) else ()
                    continue
                text = message.text
                if not text:
                    continue
                # Legacy notice without structured details: scan all lines and keep
                # the last Task board header (Task board is emitted after Todo list).
                lines = text.splitlines()
                for idx, raw_line in enumerate(lines):
                    stripped = raw_line.strip()
                    if stripped == "Task board: (none)":
                        restored = ()
                    elif stripped == "Task board:":
                        items: list[str] = []
                        for follow in lines[idx + 1 :]:
                            f_strip = follow.strip()
                            if f_strip.startswith("- "):
                                items.append(f_strip[2:])
                            else:
                                break
                        restored = tuple(items) if items else ("(restored)",)
            elif message.custom_type == "notice:tasks":
                if isinstance(message.details, dict) and "tasks_emitted" in message.details:
                    restored = ("(restored)",) if bool(message.details["tasks_emitted"]) else ()
                    continue
                text = message.text
                if not text:
                    continue
                items = [
                    line.strip()[2:]
                    for line in text.splitlines()
                    if line.strip().startswith("- ")
                ]
                restored = tuple(items) if items else ("(restored)",)
        return restored

    def _on_harness_event(self, event: AgentEvent) -> None:
        sid = self.session_id
        if isinstance(event, MessageUpdateEvent):
            inner = event.assistant_message_event
            if isinstance(inner, TextDeltaEvent) and inner.delta:
                self._emit(protocol.TextEvent(session_id=sid, delta=inner.delta))
            elif isinstance(inner, ThinkingDeltaEvent) and inner.delta:
                # For whoever shows what the session does; the model is given nothing of this.
                self._emit(protocol.ThinkingEvent(session_id=sid, delta=inner.delta))
            elif isinstance(inner, ThinkingStartEvent):
                # A thought of its own: one cut short by a request tried again is not run on into it.
                self._emit(protocol.ThinkingEvent(session_id=sid, delta="", begins=True))
        elif isinstance(event, ToolExecutionStartEvent):
            self._emit(
                protocol.ToolStartEvent(
                    session_id=sid,
                    tool_call_id=event.tool_call_id,
                    tool_name=event.tool_name,
                    args=dict(event.args),
                )
            )
        elif isinstance(event, ToolExecutionUpdateEvent):
            text = event.partial_result.text
            if text:
                self._emit(
                    protocol.ToolUpdateEvent(
                        session_id=sid,
                        tool_call_id=event.tool_call_id,
                        tool_name=event.tool_name,
                        text=text,
                    )
                )
        elif isinstance(event, ToolExecutionEndEvent):
            text = event.result.text
            if event.is_error and not text.startswith("Error: "):
                text = f"Error: {text}"
            self._emit(
                protocol.ToolEndEvent(
                    session_id=sid,
                    tool_call_id=event.tool_call_id,
                    tool_name=event.tool_name,
                    is_error=event.is_error,
                    text=text,
                )
            )
        elif isinstance(event, MessageEndEvent):
            self._on_message(event.message)

    def _on_message(self, message: AgentMessage) -> None:
        if isinstance(message, CustomMessage) and message.custom_type == "notice:pending_job":
            # Resolve the wake after budget and context checks. Only the
            # approved view belongs in the transcript or in a fork.
            for notice in self.jobs.pending_notices.values():
                if notice.handle is message:
                    notice.admitted = True
                    break
            self.harness.message_list[:] = [item for item in self.harness.message_list if item is not message]
            return
        if isinstance(message, CustomMessage) and message.custom_type == "notice:pending_monitor":
            # Defer managed monitor batch/exit content until model-request boundary re-authorization.
            for mnotice in self.monitors.pending_notices:
                if mnotice.handle is message:
                    mnotice.admitted = True
                    break
            self.harness.message_list[:] = [item for item in self.harness.message_list if item is not message]
            return
        taken: Callable[[], None] | None = None
        opening = message is self._opening_message
        for index, (number, given, _serial) in enumerate(self._given):
            if given is message:
                # One of the texts the session was given is in its
                # conversation from here on. That is told once it is in the
                # record too, where a session opened again finds it: told
                # before, a process that ends meanwhile would leave a text
                # that is nowhere and that nobody sends again.
                del self._given[index]
                if number > 1:
                    self._pending_taken_flush = True
                taken = functools.partial(
                    self._emit, protocol.TakenEvent(session_id=self.session_id, inputs=number)
                )
                break
        if not self.transcript.is_registered(message):
            self._record(message, saved=taken)
        elif taken is not None:
            taken()
        if isinstance(message, UserMessage):
            written_by_nobody = any(message is other for other in self._not_human)
            if written_by_nobody:
                # What another session wrote, or what the host says of a
                # time that has come: it is in the conversation like any
                # text, and is no word of the user's. The run is not one
                # the user spoke in on its account.
                self._not_human = [other for other in self._not_human if other is not message]
                if not self._human_in_run:
                    self._timer_wake_run = _is_pure_timer_wake_text(message.text)
            else:
                # Text from the user: it authorizes goal management for this run
                # and resets the automatic-compaction circuit breaker and recovery nudges.
                self._human_in_run = True
                self._timer_wake_run = False
                self._rapid_compactions = 0
                self._compaction_breaker_tripped = False
                self._compaction_breaker_notified = False
                self._turns_since_breaker_tripped = 0
                self._breaker_overflow_compaction_used = False
                self._output_nudges = 0
                self._empty_nudges = 0
                self._invalid_tool_nudges = 0
                self._recovery_nudges = 0
                self._goal_no_progress.reset()
                self._goal_idle_wrapup_rounds = 0
                # Paused goal resumes only on real direct human input (MULTI-13).
                # Cold-restored active goals stay deferred until a real human turn arrives.
                if self.goals.current is not None:
                    if self.goals.current.phase == "paused":
                        try:
                            self.goals.resume(self.goals.current)
                        except ToolError:
                            # Goal may have transitioned concurrently; keep current phase.
                            logger.debug("session %s: could not resume paused goal", self.session_id)
                    elif self.goals.current.deferred:
                        self.goals.clear_deferral()
                gateway = self._gateway
                if opening:
                    lang_match = _REPLY_LANGUAGE_RE.search(message.text)
                    if lang_match is not None:
                        detected_lang = lang_match.group(1).strip()
                        if detected_lang and detected_lang != self._reply_language_hint:
                            self._reply_language_hint = detected_lang
                            self._context_due = True
                    if gateway is not None and gateway.device_groups:
                        from nekopower.device_intent import classify_device_intent_with_track

                        _, _, opening_track = classify_device_intent_with_track(
                            message.text, browser_context=None, inherit_target=False
                        )
                        if opening_track in gateway.device_groups.values():
                            self._browser_track = opening_track
                if taken is not None and not opening and self._commission_tools and gateway.device_groups:
                    from nekopower.device_intent import classify_device_intent_with_track

                    registered_browser_groups = set(gateway.device_groups.values()) & {
                        BUILTIN_GROUP_BROWSER,
                        BUILTIN_GROUP_HEADLESS_BROWSER,
                    }
                    fallback_track = (
                        next(iter(registered_browser_groups))
                        if len(registered_browser_groups) == 1
                        else None
                    )
                    effective_track = self._browser_track or fallback_track
                    # All steering messages drained together share the next
                    # reply. An earlier, answered batch contributes nothing.
                    selected, self._browser_click_context, self._browser_track = (
                        classify_device_intent_with_track(
                            message.text,
                            browser_context=self._browser_click_context,
                            browser_track=effective_track,
                        )
                    )
                    if self._browser_track is None and self._browser_click_context:
                        self._browser_track = fallback_track
                    requested = set(selected).intersection(gateway.device_groups.values())
                    self._unanswered_device_groups = tuple(sorted(requested.union(self._unanswered_device_groups)))
                    self._wanted_device_groups = self._unanswered_device_groups
                    hidden = gateway.device_groups.keys() - gateway.commission_tools
                    if any(gateway.device_groups[name] in self._wanted_device_groups for name in hidden):
                        gateway.device_list_dirty = True
            # Either makes an earlier run of identical tool calls irrelevant.
            self._repeat.reset()
        elif isinstance(message, AssistantMessage):
            from config.nekopower_settings import TASK_AGENT_AUTO_COMPACT_BREAKER_COOLDOWN_TURNS

            self._last_assistant = message
            self._turns_since_last_compaction += 1
            if self._compaction_breaker_tripped:
                self._turns_since_breaker_tripped += 1
                if self._turns_since_breaker_tripped >= TASK_AGENT_AUTO_COMPACT_BREAKER_COOLDOWN_TURNS:
                    self._compaction_breaker_tripped = False
                    self._compaction_breaker_notified = False
                    self._rapid_compactions = 0
                    self._turns_since_breaker_tripped = 0
                    self._breaker_overflow_compaction_used = False
            if self._gateway is not None:
                # The tool calls that follow were written in this reply.
                self._gateway.next_reply()
            usage = message.usage
            prompt_tokens = usage.input + usage.cache_read + usage.cache_write
            if prompt_tokens or usage.output:
                answered_by_fallback = getattr(self._model, "last_fallback_info", None) is not None
                if answered_by_fallback:
                    # Fallback may use a different tokenizer or replace images
                    # with text placeholders; invalidate rather than anchoring
                    # the primary model's incremental token estimator to it.
                    self.context.invalidate()
                else:
                    # The loop appends the response right after this event.
                    self.context.note_usage(usage, len(self.harness.message_list) + 1)
                    self._primary_reply_at = time.monotonic()
                    if usage.cache_read > 0 or usage.cache_write > 0:
                        self._cache_observed = True
                timing = message.timing
                self._emit(
                    protocol.UsageEvent(
                        session_id=self.session_id,
                        input=usage.input,
                        output=usage.output,
                        cache_read=usage.cache_read,
                        cache_write=usage.cache_write,
                        cache_write_1h=usage.cache_write_1h,
                        reasoning=usage.reasoning,
                        total_tokens=usage.total_tokens,
                        context_tokens=0 if answered_by_fallback else prompt_tokens + usage.output,
                        context_window=self._window,
                        fallback=answered_by_fallback,
                        prefix_changed=self._last_request_prefix_changed,
                        request_started_at=self._last_request_started_at,
                        duration_ms=timing.total_duration_ms if timing is not None else None,
                        first_output_ms=timing.time_to_first_output_ms if timing is not None else None,
                        model=self._answering_model_name(answered_by_fallback),
                    )
                )
                if not answered_by_fallback:
                    self._maybe_schedule_active_precompute(prompt_tokens)

    # ------------------------------------------------------------------
    # Active-session space note withdrawal projection
    # ------------------------------------------------------------------

    _PREFETCH_ENTRY_HEADING_RE = re.compile(
        r"^- \[[^\n]*?\] \(([^\n]+?), updated [^\r\n]*\):$",
        re.MULTILINE,
    )
    _REREAD_FILE_HEADING_RE = re.compile(r"^--- ([^\r\n]+?) ---\r?$", re.MULTILINE)
    _REREAD_BOUNDARY_RE = re.compile(
        r"^(?:--- ([^\r\n]+?) ---|- ([^\r\n]+?): \[deleted on disk since last read\])\r?$",
        re.MULTILINE,
    )
    _DOUBLE_NEWLINE_RE = re.compile(r"(?:\r?\n){2,}")
    _XML_SECTION_START_RE = re.compile(r"^<[A-Za-z_][A-Za-z0-9_-]*>")

    def _space_memory_note_path(self, raw_path: Any) -> Path | None:
        """Return the normalized path if ``raw_path`` points to a space memory ``.md`` note, else None.

        Matches only ``<space_root>/memory/<entry>.md`` and
        ``<space_root>/projects/<project>/memory/<entry>.md`` using lexical
        path checks (no disk IO). Never matches workspace code files, rules
        (``AGENTS.md``), indexes (``MEMORY.md``), or review logs.
        """
        if self._space_root is None or not isinstance(raw_path, str) or not raw_path.strip():
            return None
        try:
            resolved = resolve_path(self._workdir, raw_path.strip())
            abs_root = os.path.normpath(os.path.abspath(str(self._space_root)))
            abs_target = os.path.normpath(os.path.abspath(str(resolved)))
            norm_root = os.path.normcase(abs_root)
            norm_target = os.path.normcase(abs_target)
            if os.path.commonpath([norm_root, norm_target]) != norm_root or norm_target == norm_root:
                return None
            rel = os.path.relpath(abs_target, abs_root)
        except (OSError, ValueError):
            return None
        parts = Path(rel).parts
        if (
            len(parts) == 2
            and parts[0].lower() == "memory"
            and parts[1].lower().endswith(".md")
        ):
            return Path(abs_target)
        if (
            len(parts) == 4
            and parts[0].lower() == "projects"
            and parts[2].lower() == "memory"
            and parts[3].lower().endswith(".md")
        ):
            return Path(abs_target)
        return None

    def _extract_prefetch_note_paths(self, text: str) -> list[Path]:
        """Collect space memory ``.md`` paths embedded in a prefetched space section."""
        from config.prompts import prompts_nekopower_space as space_texts

        if space_texts.SPACE_PREFETCH_HEADER not in text and space_texts.SPACE_PREFETCH_OPEN not in text:
            return []
        found: list[Path] = []
        for match in self._PREFETCH_ENTRY_HEADING_RE.finditer(text):
            note_path = self._space_memory_note_path(match.group(1))
            if note_path is not None:
                found.append(note_path)
        return found

    def _redact_withdrawn_prefetch_text(
        self,
        text: str,
        missing_keys: frozenset[str],
        placeholder: str,
    ) -> tuple[str, bool]:
        """Replace only withdrawn prefetched space-note blocks in ``text``, preserving everything else."""
        from config.prompts import prompts_nekopower_space as space_texts

        if space_texts.SPACE_PREFETCH_HEADER not in text and space_texts.SPACE_PREFETCH_OPEN not in text:
            return text, False

        def redact_span(span_text: str, *, bounded: bool) -> tuple[str, bool]:
            matches = list(self._PREFETCH_ENTRY_HEADING_RE.finditer(span_text))
            if not matches:
                return span_text, False
            out_parts: list[str] = []
            cursor = 0
            changed = False
            for idx, match in enumerate(matches):
                raw_target = match.group(1)
                note_path = self._space_memory_note_path(raw_target)
                if note_path is None or os.path.normcase(str(note_path)) not in missing_keys:
                    continue
                block_start = match.start()
                if idx + 1 < len(matches):
                    next_start = matches[idx + 1].start()
                    block_end = next_start
                    while block_end > block_start and span_text[block_end - 1] in "\r\n":
                        block_end -= 1
                elif bounded:
                    block_end = len(span_text)
                    while block_end > block_start and span_text[block_end - 1] in "\r\n":
                        block_end -= 1
                else:
                    # Legacy pre-tag transcripts: consume multi-paragraph note bodies
                    # until a known post-prefetch opening section marker (or end of text).
                    from config.prompts import prompts_nekopower as runtime_texts
                    from config.prompts import prompts_nekopower_brain as brain_texts

                    trailing_prefixes = (
                        brain_texts.TASK_AGENT_COMMISSION_CANDIDATES_HEADER,
                        brain_texts.TASK_AGENT_BRIEF_REPO_DOCUMENTS_NOTE.split("{root}", 1)[0],
                        "[Voice-transcribed request:",
                        runtime_texts.REPLY_LANGUAGE_SENTENCE.split("<<LANGUAGE>>", 1)[0],
                    )
                    block_end = len(span_text)
                    for sep in self._DOUBLE_NEWLINE_RE.finditer(span_text, match.end()):
                        after = span_text[sep.end() :]
                        if any(after.startswith(prefix) for prefix in trailing_prefixes) or self._XML_SECTION_START_RE.match(
                            after
                        ):
                            block_end = sep.start()
                            break
                    while block_end > block_start and span_text[block_end - 1] in "\r\n":
                        block_end -= 1
                out_parts.append(span_text[cursor:block_start])
                out_parts.append(f"- [Withdrawn space note] ({raw_target}): {placeholder}")
                cursor = block_end
                changed = True
            if not changed:
                return span_text, False
            out_parts.append(span_text[cursor:])
            return "".join(out_parts), True

        open_tag = space_texts.SPACE_PREFETCH_OPEN
        close_tag = space_texts.SPACE_PREFETCH_CLOSE
        if open_tag in text and close_tag in text:
            out_chunks: list[str] = []
            pos = 0
            any_changed = False
            while True:
                start_tag = text.find(open_tag, pos)
                if start_tag == -1:
                    out_chunks.append(text[pos:])
                    break
                body_start = start_tag + len(open_tag)
                end_tag = text.find(close_tag, body_start)
                if end_tag == -1:
                    out_chunks.append(text[pos:])
                    break
                out_chunks.append(text[pos:body_start])
                redacted_body, span_changed = redact_span(text[body_start:end_tag], bounded=True)
                if span_changed:
                    any_changed = True
                out_chunks.append(redacted_body)
                out_chunks.append(close_tag)
                pos = end_tag + len(close_tag)
            return ("".join(out_chunks), True) if any_changed else (text, False)

        header_idx = text.find(space_texts.SPACE_PREFETCH_HEADER)
        if header_idx == -1:
            return text, False
        prefix = text[:header_idx]
        tail_redacted, changed = redact_span(text[header_idx:], bounded=False)
        return (prefix + tail_redacted, True) if changed else (text, False)

    def _extract_reread_note_paths(self, msg: CustomMessage) -> list[Path]:
        """Collect space memory ``.md`` paths referenced by a ``notice:compaction_reread`` message."""
        found: list[Path] = []
        if isinstance(msg.details, dict) and isinstance(msg.details.get("paths"), list):
            for raw in msg.details["paths"]:
                note_path = self._space_memory_note_path(raw)
                if note_path is not None:
                    found.append(note_path)
            return found
        texts_to_scan: list[str] = []
        if isinstance(msg.content, str):
            texts_to_scan.append(msg.content)
        elif isinstance(msg.content, list):
            for block in msg.content:
                if isinstance(block, TextContent):
                    texts_to_scan.append(block.text)
        for text in texts_to_scan:
            for match in self._REREAD_FILE_HEADING_RE.finditer(text):
                note_path = self._space_memory_note_path(match.group(1))
                if note_path is not None:
                    found.append(note_path)
        return found

    def _redact_withdrawn_reread_text(
        self,
        text: str,
        missing_keys: frozenset[str],
        placeholder: str,
        *,
        known_paths: frozenset[str] | None = None,
        deleted_paths: frozenset[str] | None = None,
        spans: Sequence[Mapping[str, Any]] | None = None,
    ) -> tuple[str, bool, set[str]]:
        """Replace only withdrawn space-note excerpts inside a compaction reread notice."""
        from config.prompts import prompts_nekopower_space as space_texts

        if spans:
            validated: list[tuple[int, int, str]] = []
            prev_end = 0
            valid_spans = True
            for item in spans:
                if not isinstance(item, Mapping):
                    valid_spans = False
                    break
                raw_path = item.get("path")
                start = item.get("start")
                end = item.get("end")
                if (
                    not isinstance(raw_path, str)
                    or isinstance(start, bool)
                    or isinstance(end, bool)
                    or not isinstance(start, int)
                    or not isinstance(end, int)
                    or start < prev_end
                    or start >= end
                    or end > len(text)
                    or not text.startswith(f"--- {raw_path} ---", start)
                ):
                    valid_spans = False
                    break
                validated.append((start, end, raw_path))
                prev_end = end
            if valid_spans and validated:
                out_parts: list[str] = []
                cursor = 0
                changed = False
                used: set[str] = set()
                for start, end, raw_target in validated:
                    note_path = self._space_memory_note_path(raw_target)
                    if note_path is None:
                        continue
                    key = os.path.normcase(str(note_path))
                    if key not in missing_keys:
                        continue
                    out_parts.append(text[cursor:start])
                    out_parts.append(f"--- {raw_target} ---\n{placeholder}")
                    cursor = end
                    used.add(key)
                    changed = True
                if not changed:
                    return text, False, set()
                out_parts.append(text[cursor:])
                return "".join(out_parts), True, used

        def redact_span(span_text: str) -> tuple[str, bool, set[str]]:
            matches = [
                match
                for match in self._REREAD_BOUNDARY_RE.finditer(span_text)
                if (match.group(1) is not None and (known_paths is None or match.group(1) in known_paths))
                or (match.group(2) is not None and (deleted_paths is None or match.group(2) in deleted_paths))
            ]
            if not matches:
                return span_text, False, set()
            out_parts: list[str] = []
            cursor = 0
            changed = False
            used: set[str] = set()
            for idx, match in enumerate(matches):
                raw_target = match.group(1)
                if raw_target is None:
                    continue
                note_path = self._space_memory_note_path(raw_target)
                if note_path is None:
                    continue
                key = os.path.normcase(str(note_path))
                if key not in missing_keys:
                    continue
                block_start = match.start()
                block_end = matches[idx + 1].start() if idx + 1 < len(matches) else len(span_text)
                while block_end > block_start and span_text[block_end - 1] in "\r\n":
                    block_end -= 1
                out_parts.append(span_text[cursor:block_start])
                out_parts.append(f"--- {raw_target} ---\n{placeholder}")
                cursor = block_end
                used.add(key)
                changed = True
            if not changed:
                return span_text, False, set()
            out_parts.append(span_text[cursor:])
            return "".join(out_parts), True, used

        open_tag = "<post_compaction_reread>"
        close_tag = space_texts.COMPACTION_REREAD_FOOTER
        start_tag = text.find(open_tag)
        end_tag = text.rfind(close_tag)
        if start_tag != -1 and end_tag > start_tag:
            body_start = start_tag + len(open_tag)
            redacted_body, span_changed, span_used = redact_span(text[body_start:end_tag])
            if not span_changed:
                return text, False, set()
            return text[:body_start] + redacted_body + text[end_tag:], True, span_used

        return redact_span(text)

    def _scan_space_note_references(
        self,
        messages: Sequence[AgentMessage],
    ) -> tuple[dict[int, Path], set[Path]]:
        """Scan ``messages`` in memory for referenced space memory ``.md`` note paths.

        Pairs each ``read`` tool call occurrence to its corresponding result
        position (matching ``repair_tool_history``'s adjacent-first semantics)
        so repeated ``tool_call_id`` values across turns keep independent paths.
        Returns ``(result_index_to_note_path, candidate_paths)``.
        """
        call_occurrences: list[tuple[int, str, Path | None]] = []
        results_by_id: dict[str, list[tuple[int, ToolResultMessage]]] = {}
        candidates: set[Path] = set()

        for msg_idx, msg in enumerate(messages):
            if isinstance(msg, AssistantMessage):
                for call_offset, tool_call in enumerate(msg.tool_calls, start=1):
                    note_path: Path | None = None
                    if tool_call.name == "read" and isinstance(tool_call.arguments, dict):
                        raw = tool_call.arguments.get("file_path") or tool_call.arguments.get("path")
                        note_path = self._space_memory_note_path(raw)
                    call_occurrences.append((msg_idx + call_offset, tool_call.id, note_path))
            elif isinstance(msg, ToolResultMessage):
                results_by_id.setdefault(msg.tool_call_id, []).append((msg_idx, msg))
            elif isinstance(msg, UserMessage):
                if isinstance(msg.content, str):
                    candidates.update(self._extract_prefetch_note_paths(msg.content))
                elif isinstance(msg.content, list):
                    for block in msg.content:
                        if isinstance(block, TextContent):
                            candidates.update(self._extract_prefetch_note_paths(block.text))
            elif isinstance(msg, CustomMessage) and msg.custom_type == "notice:compaction_reread":
                candidates.update(self._extract_reread_note_paths(msg))

        active_read_paths: dict[int, Path] = {}
        used_result_positions: set[int] = set()
        matched_calls: set[int] = set()

        # Pass 1: reserve already-adjacent pairs first (mirrors repair_tool_history).
        for occ_idx, (expected_pos, call_id, note_path) in enumerate(call_occurrences):
            if expected_pos >= len(messages) or expected_pos in used_result_positions:
                continue
            candidate_msg = messages[expected_pos]
            if isinstance(candidate_msg, ToolResultMessage) and candidate_msg.tool_call_id == call_id:
                used_result_positions.add(expected_pos)
                matched_calls.add(occ_idx)
                if note_path is not None and not candidate_msg.is_error:
                    active_read_paths[expected_pos] = note_path
                    candidates.add(note_path)

        # Pass 2: pair remaining calls with unused results in occurrence order.
        for occ_idx, (_expected_pos, call_id, note_path) in enumerate(call_occurrences):
            if occ_idx in matched_calls:
                continue
            for res_idx, res_msg in results_by_id.get(call_id, ()):
                if res_idx in used_result_positions:
                    continue
                used_result_positions.add(res_idx)
                if note_path is not None and not res_msg.is_error:
                    active_read_paths[res_idx] = note_path
                    candidates.add(note_path)
                break

        return active_read_paths, candidates

    @staticmethod
    def _sidecar_prefix_messages(
        rows: Sequence[Any],
        anchor_entry_id: str,
        replaced_entry_ids: Sequence[str],
    ) -> list[AgentMessage]:
        """Return all transcript messages up through ``anchor_entry_id`` (fallback for legacy sidecars)."""
        for idx, row in enumerate(rows):
            if row.entry_id == anchor_entry_id:
                return [item.message for item in rows[: idx + 1]]
        replaced_set = set(replaced_entry_ids)
        return [item.message for item in rows if item.entry_id in replaced_set]

    @classmethod
    def _sidecar_input_messages(
        cls,
        rows: Sequence[Any],
        sidecar: PrecompactSidecar,
    ) -> list[AgentMessage] | None:
        """Return the exact transcript messages that formed ``sidecar``'s summarizer input.

        Uses ``sidecar.summary_entry_ids`` when recorded (covering retained user
        messages inside the summarized region while excluding the unsummarized
        tail), returning ``None`` if any summarized row has vanished. Falls back
        to ``_sidecar_prefix_messages`` for legacy sidecars without that field.
        """
        if sidecar.summary_entry_ids is not None:
            by_id = {row.entry_id: row.message for row in rows}
            messages: list[AgentMessage] = []
            for entry_id in sidecar.summary_entry_ids:
                msg = by_id.get(entry_id)
                if msg is None:
                    return None
                messages.append(msg)
            return messages
        return cls._sidecar_prefix_messages(rows, sidecar.anchor_entry_id, sidecar.replaced_entry_ids)

    async def _project_withdrawn_space_notes(
        self,
        messages: list[AgentMessage],
    ) -> tuple[list[AgentMessage], tuple[str, ...]]:
        """Project deleted space notes out of an in-memory request copy without touching the transcript.

        Inspects prior ``read`` tool calls targeting space memory ``.md`` files
        and prefetched space blocks inside user messages. When a referenced
        note file no longer exists on disk (while ``self._space_root`` itself
        still exists), replaces only the projected content with
        ``SPACE_NOTE_WITHDRAWN_PLACEHOLDER``, preserving ``tool_call_id``
        pairing and leaving ``transcript.jsonl`` and live history untouched.
        Returns ``(projected_messages, withdrawn_path_keys)``.
        """
        from config.prompts import prompts_nekopower_space as space_texts
        from nekopower.runtime.permissions import is_inside

        space_root = self._space_root
        if space_root is None or not messages:
            return messages, ()

        # Pass 1: pure in-memory scan for space memory .md references.
        active_read_paths, candidates = self._scan_space_note_references(messages)

        if not candidates:
            return messages, ()

        # Pass 2: single off-loop filesystem check (fail-safe if space_root is unavailable).
        ordered_candidates = tuple(candidates)

        def find_missing() -> frozenset[str]:
            try:
                if not space_root.is_dir():
                    return frozenset()
                real_root = Path(os.path.realpath(space_root))
            except OSError:
                return frozenset()
            missing: set[str] = set()
            for candidate in ordered_candidates:
                try:
                    parent = candidate.parent
                    if parent.exists() and not is_inside(parent, real_root):
                        continue
                    if not candidate.is_file():
                        missing.add(os.path.normcase(str(candidate)))
                except OSError:
                    continue
            return frozenset(missing)

        missing_keys = await asyncio.to_thread(find_missing)
        if not missing_keys:
            return messages, ()

        # Pass 3: build projected shallow copy with deleted note contents withdrawn.
        placeholder = space_texts.SPACE_NOTE_WITHDRAWN_PLACEHOLDER
        projected: list[AgentMessage] = []
        changed = False
        used_missing: set[str] = set()
        for idx, msg in enumerate(messages):
            if isinstance(msg, ToolResultMessage) and not msg.is_error and idx in active_read_paths:
                key = os.path.normcase(str(active_read_paths[idx]))
                if key in missing_keys:
                    projected.append(
                        msg.model_copy(
                            update={
                                "content": [TextContent(text=placeholder)],
                                "details": None,
                            }
                        )
                    )
                    used_missing.add(key)
                    changed = True
                    continue
            elif isinstance(msg, UserMessage):
                if isinstance(msg.content, str):
                    redacted, msg_changed = self._redact_withdrawn_prefetch_text(
                        msg.content, missing_keys, placeholder
                    )
                    if msg_changed:
                        projected.append(msg.model_copy(update={"content": redacted}))
                        changed = True
                        for path in self._extract_prefetch_note_paths(msg.content):
                            k = os.path.normcase(str(path))
                            if k in missing_keys:
                                used_missing.add(k)
                        continue
                elif isinstance(msg.content, list):
                    new_blocks: list[TextContent | ImageContent] = []
                    msg_changed = False
                    for block in msg.content:
                        if isinstance(block, TextContent):
                            redacted, block_changed = self._redact_withdrawn_prefetch_text(
                                block.text, missing_keys, placeholder
                            )
                            if block_changed:
                                msg_changed = True
                                new_blocks.append(block.model_copy(update={"text": redacted}))
                                for path in self._extract_prefetch_note_paths(block.text):
                                    k = os.path.normcase(str(path))
                                    if k in missing_keys:
                                        used_missing.add(k)
                                continue
                        new_blocks.append(block)
                    if msg_changed:
                        projected.append(msg.model_copy(update={"content": new_blocks}))
                        changed = True
                        continue
            elif isinstance(msg, CustomMessage) and msg.custom_type == "notice:compaction_reread":
                raw_known = msg.details.get("paths") if isinstance(msg.details, dict) else None
                known_paths = (
                    frozenset(str(p) for p in raw_known if isinstance(p, str))
                    if isinstance(raw_known, list)
                    else None
                )
                raw_deleted = msg.details.get("deleted_paths") if isinstance(msg.details, dict) else None
                deleted_paths = (
                    frozenset(str(p) for p in raw_deleted if isinstance(p, str))
                    if isinstance(raw_deleted, list)
                    else None
                )
                raw_spans = msg.details.get("spans") if isinstance(msg.details, dict) else None
                spans = raw_spans if isinstance(raw_spans, list) else None
                if isinstance(msg.content, str):
                    redacted, msg_changed, msg_used = self._redact_withdrawn_reread_text(
                        msg.content,
                        missing_keys,
                        placeholder,
                        known_paths=known_paths,
                        deleted_paths=deleted_paths,
                        spans=spans,
                    )
                    if msg_changed:
                        projected.append(msg.model_copy(update={"content": redacted}))
                        changed = True
                        used_missing.update(msg_used)
                        continue
                elif isinstance(msg.content, list):
                    new_blocks = []
                    msg_changed = False
                    for block in msg.content:
                        if isinstance(block, TextContent):
                            redacted, block_changed, block_used = self._redact_withdrawn_reread_text(
                                block.text,
                                missing_keys,
                                placeholder,
                                known_paths=known_paths,
                                deleted_paths=deleted_paths,
                                spans=spans,
                            )
                            if block_changed:
                                msg_changed = True
                                used_missing.update(block_used)
                                new_blocks.append(block.model_copy(update={"text": redacted}))
                                continue
                        new_blocks.append(block)
                    if msg_changed:
                        projected.append(msg.model_copy(update={"content": new_blocks}))
                        changed = True
                        continue
            projected.append(msg)

        if not changed:
            return messages, ()
        return projected, tuple(sorted(used_missing))

    # ------------------------------------------------------------------
    # Model provider (the harness calls this for every model request)
    # ------------------------------------------------------------------

    def stream_response(
        self,
        *,
        model: str,
        system: str,
        messages: list[AgentMessage],
        tools: list[AgentTool],
        signal: CancellationToken | None = None,
        session_id: str | None = None,
    ) -> AsyncIterator[AssistantMessageEvent]:
        # The loop passes a copy of its history. Context management may rewrite
        # the history just before the request, so the request is built from the
        # live list instead. Likewise the system prompt and the tools: what
        # the model is told of is what the session holds (``_wire_tools``),
        # which is put together anew after a summary.
        del messages, session_id, system, tools
        return self._model_request(model, signal)

    async def _model_request(
        self,
        model: str,
        signal: CancellationToken | None,
    ) -> AsyncIterator[AssistantMessageEvent]:
        from config.nekopower_settings import TASK_AGENT_UNSURE_REFUSAL_TOKENS

        summary_usage_checked = self._summary_usage_emitted
        if signal is None or not signal.is_cancelled():
            if await self._budget_spent(signal):
                # The host has ended what this session works on, for what
                # it used: no further request is made.
                stopped = AssistantMessage(
                    model=model, stop_reason="aborted", error_message="stopped: the usage allowed for this work is spent"
                )
                yield AssistantErrorEvent(reason="aborted", error=stopped)
                return
            if signal is not None and signal.is_cancelled():
                # Stopped while the host was waited for (the user was
                # asked). It ends here: nothing more is said to the
                # session, its conversation is not summed up (a request
                # as long as all of it, after the stop), and what is due
                # after an earlier summary is left to the next run.
                stopped = AssistantMessage(model=model, stop_reason="aborted", error_message="stopped")
                yield AssistantErrorEvent(reason="aborted", error=stopped)
                return
            await self._refresh_device_tools()
            await self._consume_or_discard_idle_precompact()
            await self._spill_oversized_user_messages()
            await self._cap_parallel_tool_batch()
            if self.tasks is not None and await asyncio.to_thread(self.tasks.refresh_if_changed):
                self._tasks_externally_changed = True
            self._inject_runtime_context()
            failed_before, self._last_request_failed = self._last_request_failed, False
            long = failed_before and await self._size() > TASK_AGENT_UNSURE_REFUSAL_TOKENS
            try:
                if long:
                    # The session was opened again with a conversation whose
                    # last request failed, and it is long. Sent as it is, the
                    # request would fail the same way if that was about its
                    # length, and so would every commission after this one.
                    logger.warning("session %s: its last request failed and it is long; summed up first", self.session_id)
                    # Fitted to a window of its own length, so that the request
                    # that sums it up is shorter than what failed; and managed
                    # for the window it had from then on. Why the last request
                    # failed is not known (it may have been a timeout): nothing
                    # is concluded of the model's window from it.
                    window, max_output, policy = self._window, self._max_output, self.context.policy
                    self._assume_window(await self._size())
                    try:
                        await self._fit(force=True)
                    finally:
                        self._window, self._max_output, self.context.policy = window, max_output, policy
                elif self._compaction_breaker_tripped:
                    # Auto-compaction tripped its rapid-refill circuit breaker: keep
                    # running lightweight image retention and tool pruning without
                    # burning extra summary requests, and emit a diagnostic notice once.
                    await self._fit(force=False)
                    if not self._compaction_breaker_notified:
                        self._compaction_breaker_notified = True
                        diagnostic = CustomMessage(
                            custom_type="notice:compaction_breaker",
                            content=texts.AUTO_COMPACT_CIRCUIT_BREAKER_NOTICE.replace(
                                "<<TOP_ITEMS>>", self._top_context_consumers()
                            ),
                            display=False,
                        )
                        self.harness.message_list.append(diagnostic)
                        self._record(diagnostic)
                else:
                    await self._fit(force=False)
            except _SummaryQuotaSkipped:
                # Shared free quota denied optional summary while preserving the prepaid main
                # request: continue if the un-compacted conversation still fits the hard window.
                if not await self._fits_hard_window():
                    # Summary is mandatory because the conversation exceeds the hard window:
                    # retry with summary_required=True so the host either approves (if quota just
                    # recovered across midnight) or stops the session with quota_run.
                    if signal is not None and signal.is_cancelled():
                        stopped = AssistantMessage(model=model, stop_reason="aborted", error_message="stopped")
                        yield AssistantErrorEvent(reason="aborted", error=stopped)
                        return
                    try:
                        if long:
                            window, max_output, policy = self._window, self._max_output, self.context.policy
                            self._assume_window(await self._size())
                            try:
                                await self._fit_required(force=True)
                            finally:
                                self._window, self._max_output, self.context.policy = window, max_output, policy
                        else:
                            await self._fit_required(force=False)
                    except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
                        stopped = AssistantMessage(
                            model=model,
                            stop_reason="aborted",
                            error_message="stopped: the usage allowed for this work is spent",
                        )
                        yield AssistantErrorEvent(reason="aborted", error=stopped)
                        return
                    if signal is not None and signal.is_cancelled():
                        stopped = AssistantMessage(model=model, stop_reason="aborted", error_message="stopped")
                        yield AssistantErrorEvent(reason="aborted", error=stopped)
                        return
                else:
                    logger.info(
                        "session %s: skipping optional summary because shared free quota is exhausted; "
                        "prepaid main request still fits hard context window",
                        self.session_id,
                    )
            except _SummaryQuotaStopped:
                stopped = AssistantMessage(
                    model=model, stop_reason="aborted", error_message="stopped: the usage allowed for this work is spent"
                )
                yield AssistantErrorEvent(reason="aborted", error=stopped)
                return
        retried = False
        clamped_output = False
        refit_for_restored_notes = False
        request_max_output: int | None = None
        # What the session was managed for before a window was assumed for
        # a retry (after a refusal that did not say it was about length),
        # to go back to when the retry does not go through.
        before: tuple[int, int, ContextPolicy] | None = None

        def back() -> None:
            nonlocal before
            if before is not None:
                self._window, self._max_output, self.context.policy = before
            before = None

        try:
            while True:
                for _again in range(2):
                    if not self._compaction_due:
                        break
                    await self._after_compaction()
                    # What every request begins with was put together anew, and
                    # may be longer than what the conversation was just fitted
                    # next to (more to tell, more tools): fitted again, which
                    # sums up further only if it no longer fits.
                    try:
                        await self._fit(force=False)
                    except _SummaryQuotaSkipped:
                        if not await self._fits_hard_window():
                            await self._fit_required(force=False)
                        else:
                            break
                if (
                    self._context_due
                    and self.harness.message_list
                    and isinstance(self.harness.message_list[-1], ToolResultMessage)
                ):
                    # After mid-run compaction on tool turns, immediately refresh
                    # runtime context (todos, active goal, reply language, time)
                    # without displacing a trailing user prompt.
                    self._inject_runtime_context()
                # How much is about to be sent, as the conversation is measured.
                sent = await self._size()
                if (signal is None or not signal.is_cancelled()) and (
                    self.jobs.pending_notices or self.monitors.pending_notices
                ):
                    defer_monitors = False
                    monitor_tokens = self._pending_monitor_notice_tokens() if self.monitors.pending_notices else 0
                    job_reserve = 0
                    if self.jobs.pending_notices:
                        job_reserve = await self._job_notice_room(
                            self.context.policy.threshold - sent - monitor_tokens
                        )
                    total_reserve = job_reserve + (
                        monitor_tokens
                        if (monitor_tokens and sent + job_reserve + monitor_tokens > self.context.policy.threshold)
                        else 0
                    )
                    if total_reserve:
                        try:
                            await self._fit(force=False, reserve_tokens=total_reserve)
                        except _SummaryQuotaSkipped:
                            if not await self._fits_hard_window(reserve_tokens=job_reserve):
                                await self._fit_required(force=False, reserve_tokens=total_reserve)
                            elif monitor_tokens and not await self._fits_hard_window(
                                reserve_tokens=job_reserve + monitor_tokens
                            ):
                                defer_monitors = True
                        if self._compaction_due:
                            continue
                        sent = await self._size()
                    elif (
                        monitor_tokens
                        and not await self._fits_hard_window(reserve_tokens=monitor_tokens)
                        and await self._fits_hard_window()
                    ):
                        try:
                            await self._fit(force=False, reserve_tokens=monitor_tokens)
                        except _SummaryQuotaSkipped:
                            if not await self._fits_hard_window(reserve_tokens=monitor_tokens):
                                defer_monitors = True
                        if self._compaction_due:
                            continue
                        sent = await self._size()
                    if signal is None or not signal.is_cancelled():
                        sent += await self._deliver_job_notices(include_monitors=not defer_monitors)
                if self._summary_usage_emitted > summary_usage_checked:
                    summary_usage_checked = self._summary_usage_emitted
                    if signal is None or not signal.is_cancelled():
                        if await self._budget_spent(signal, quota_only=True):
                            stopped = AssistantMessage(
                                model=model,
                                stop_reason="aborted",
                                error_message="stopped: the usage allowed for this work is spent",
                            )
                            yield AssistantErrorEvent(reason="aborted", error=stopped)
                            return
                        if signal is not None and signal.is_cancelled():
                            stopped = AssistantMessage(model=model, stop_reason="aborted", error_message="stopped")
                            yield AssistantErrorEvent(reason="aborted", error=stopped)
                            return
                history, withdrawn_sig = await self._project_withdrawn_space_notes(
                    _provider_context(self.harness.message_list)
                )
                prev_withdrawn_sig = self._last_withdrawn_sig
                if withdrawn_sig != prev_withdrawn_sig:
                    self._last_withdrawn_sig = withdrawn_sig
                    self.context.invalidate()
                    sent = await self.context.measure(history)
                    if (
                        prev_withdrawn_sig
                        and not refit_for_restored_notes
                        and sent > self.context.policy.threshold
                    ):
                        refit_for_restored_notes = True
                        try:
                            await self._fit(force=False)
                        except _SummaryQuotaSkipped:
                            if not await self._fits_hard_window():
                                await self._fit_required(force=False)
                        continue
                # Held back until output follows, so a request that is retried after
                # an overflow does not announce two responses.
                held: AssistantStartEvent | None = None
                answered = False
                try:
                    # Said only when it is less than the model is configured
                    # for, which is what a request asks for unless told otherwise.
                    effective_max_output = (
                        request_max_output if request_max_output is not None else self._max_output
                    )
                    less = request_max_output is not None or effective_max_output < self.spec.model.max_output_tokens
                    rows_now = self.transcript.rows()
                    head_id = rows_now[0].entry_id if rows_now else ""
                    tools_digest = hashlib.sha256(
                        json.dumps(
                            [[tool.name, tool.description, dict(tool.parameters)] for tool in self._wire_tools],
                            sort_keys=True,
                            ensure_ascii=False,
                        ).encode("utf-8")
                    ).hexdigest()
                    cur_prefix_sig = (self._system, tools_digest, head_id, "|".join(withdrawn_sig))
                    self._last_request_prefix_changed = (
                        self._last_sent_prefix_sig is not None and cur_prefix_sig != self._last_sent_prefix_sig
                    )
                    if self._last_request_prefix_changed:
                        self.context.invalidate()
                        sent = await self.context.measure(history)
                    self._last_sent_prefix_sig = cur_prefix_sig
                    self._last_request_started_at = time.time()
                    async for event in self._model.stream_response(
                        model=model,
                        system=self._system,
                        messages=history,
                        tools=self._wire_tools,
                        signal=signal,
                        **({"max_tokens": effective_max_output} if less else {}),
                        **({"allow_session_compact": True} if isinstance(self._model, LLMClientProvider) else {}),
                    ):
                        if isinstance(event, AssistantStartEvent):
                            held = event
                            continue
                        if held is not None:
                            yield held
                            held = None
                        if isinstance(event, AssistantErrorEvent) and event.error_kind is not None:
                            self._last_error_kind = event.error_kind  # type: ignore[assignment]
                        if isinstance(event, AssistantDoneEvent):
                            self._unanswered_device_groups = ()
                            answered = True
                        yield event
                    if answered and getattr(self._model, "last_fallback_info", None) is None:
                        # Shorter, it went through on the primary model. That does not
                        # show it was too long: summing up rewrites what was said,
                        # and a refusal for something in it (a turn the
                        # provider does not take, words it screens out)
                        # goes away with that as well. So the session keeps
                        # the smaller window for as long as it is open,
                        # which is all it needs to go on, and the host is
                        # told nothing: it would manage every session with
                        # the model for that window for a month, and tell
                        # the user that the model's window is smaller than
                        # was set. When the fallback model answered instead,
                        # leave ``before`` intact so the primary's window is
                        # restored in ``finally``.
                        before = None
                    # (Not answered: the request ended in an error of
                    # another kind, or was stopped. The stream ends without
                    # raising then.)
                    return
                except RequestRefusedError as exc:
                    fallback_info = getattr(self._model, "last_fallback_info", None)
                    if exc.from_fallback or fallback_info is not None or retried or sent <= TASK_AGENT_UNSURE_REFUSAL_TOKENS:
                        # Not long enough to be about length, refused on fallback, or
                        # refused again after it was made shorter: reported as it came.
                        logger.warning("model request failed: %s", exc)
                        self._last_error_kind = exc.error_kind or classify_model_error(exc)
                        err_model = fallback_info.to_model if fallback_info is not None else model
                        failure = AssistantMessage(model=err_model, stop_reason="error", error_message=str(exc))
                        yield AssistantErrorEvent(reason="error", error=failure, error_kind=self._last_error_kind)
                        return
                    retried = True
                    logger.warning(
                        "a request of about %d tokens was refused in words that were not recognized; "
                        "taken for too long, summed up and sent once more: %s",
                        sent,
                        exc,
                    )
                    managed = (self._window, self._max_output, self.context.policy)
                    if self._assume_window(sent):
                        before = managed
                    await self._fit_required(force=True)
                except ContextOverflowError as exc:
                    fallback_info = getattr(self._model, "last_fallback_info", None)
                    if exc.from_fallback or fallback_info is not None:
                        # Never attribute a fallback model's smaller window to the primary model
                        # or loop back into primary retries after a fallback window overflow.
                        back()
                        self._last_error_kind = "context_overflow"
                        err_model = fallback_info.to_model if fallback_info is not None else model
                        failure = AssistantMessage(
                            model=err_model,
                            stop_reason="error",
                            error_message=str(exc),
                        )
                        yield AssistantErrorEvent(reason="error", error=failure, error_kind="context_overflow")
                        return
                    # Before compacting or shrinking the session window, check
                    # whether the provider only rejected input + max_tokens > limit.
                    combined = parse_combined_overflow(str(exc)) if not clamped_output and not retried else None
                    if combined is not None:
                        input_tokens, limit = combined
                        available = limit - input_tokens - 1_000
                        if available >= 3_000:
                            clamped_output = True
                            request_max_output = min(self._max_output, available)
                            logger.info(
                                "session %s: combined input+output overflow (%d / %d); retrying once with max_tokens=%d",
                                self.session_id,
                                input_tokens,
                                limit,
                                request_max_output,
                            )
                            continue
                    # What the provider says of its window now stands in the
                    # place of one that was only assumed.
                    back()
                    request_max_output = None
                    self._learn_window(str(exc), sent)
                    if retried:
                        self._last_error_kind = "context_overflow"
                        failure = AssistantMessage(
                            model=model,
                            stop_reason="error",
                            error_message=(
                                "the conversation does not fit the model's context window even "
                                f"after compaction: {exc}"
                            ),
                        )
                        yield AssistantErrorEvent(reason="error", error=failure)
                        return
                    retried = True
                    logger.warning("context overflow reported by the provider; compacting and retrying")
                    if self._compaction_breaker_tripped:
                        await self._fit_required(force=True, overflow=True)
                    else:
                        await self._fit_required(force=True)
        except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
            stopped = AssistantMessage(
                model=model, stop_reason="aborted", error_message="stopped: the usage allowed for this work is spent"
            )
            yield AssistantErrorEvent(reason="aborted", error=stopped)
            return
        finally:
            # However this ended without an answer to the request that was
            # sent once more (refused again, an error of another kind, a
            # stop, also one while the conversation was summed up for it):
            # the window that was assumed was not shown to be anything, and
            # the session is managed for the one it had.
            back()

    async def _budget_spent(
        self,
        signal: CancellationToken | None,
        *,
        quota_only: bool = False,
        ephemeral_ask_id: str | None = None,
        summary: bool = False,
        summary_required: bool = False,
        deny_summary_out: list[bool] | None = None,
    ) -> bool:
        """Ask the host, before a model request, whether what this session works on may use more; True to stop.

        A host that keeps count of what its sessions use (``budget`` among
        its callbacks) is asked before every request of a run: between two
        steps, when no tool call of the run is under way. It answers at
        once while there is room. When there is none it asks the user,
        which may take as long as the user does, and the request waits.
        Its answer may carry a ``notice``: said to the model in front of
        the request (the user allowed no more, and what there is has to be
        handed over). ``stop`` ends the run without the request.

        When ``quota_only`` is True, only the shared free daily quota is
        rechecked (e.g. right after an in-turn summary emitted usage or before
        a summary/ephemeral request), updating ``_fallback_quota_blocked`` and
        returning ``stop`` without consuming wind-up turns or emitting usage
        notices.

        A host that cannot answer does not hold the work up.
        """
        if "budget" not in self._host.capabilities:
            if not quota_only and self._pending_budget_resumed:
                self._pending_budget_resumed = False
                resumed_msg = CustomMessage(
                    custom_type="notice:usage_resumed",
                    content=texts.USAGE_BUDGET_RESUMED_NOTICE,
                    display=False,
                )
                self.harness.message_list.append(resumed_msg)
                self._record(resumed_msg)
            return False
        if not quota_only and self._pending_taken_flush:
            self._pending_taken_flush = False
            await self._recorder.flush()
        if quota_only:
            payload: dict[str, Any] = {"quota_only": True}
            if ephemeral_ask_id is not None:
                payload["ephemeral"] = True
                payload["ask_id"] = ephemeral_ask_id
            if summary or summary_required:
                payload["summary"] = True
            if summary_required:
                payload["summary_required"] = True
        else:
            payload = {}
        asking = asyncio.ensure_future(self._host.call(self.session_id, "budget", payload))
        try:
            while True:
                done, _pending = await asyncio.wait({asking}, timeout=_INPUT_POLL_SECONDS)
                if done:
                    break
                if signal is not None and signal.is_cancelled():
                    # Stopped while it waited: the request that follows says so itself.
                    return False
        finally:
            if not asking.done():
                asking.cancel()
                await asyncio.gather(asking, return_exceptions=True)
        try:
            verdict = asking.result()
        except asyncio.CancelledError:
            # The question was withdrawn: what it was asked for is over.
            return True
        except Exception:  # noqa: BLE001 - counting must not stop the work
            logger.warning("session %s: the host could not say whether more may be used", self.session_id, exc_info=True)
            return False
        if signal is not None and signal.is_cancelled():
            # Stopped by the time the answer is looked at: the run is over,
            # and nothing more is said to its session. The request that
            # follows says so itself.
            return False
        self._fallback_quota_blocked = bool(isinstance(verdict, dict) and verdict.get("deny_fallback"))
        if deny_summary_out is not None and isinstance(verdict, dict) and verdict.get("deny_summary"):
            deny_summary_out.append(True)
        stop = bool(verdict.get("stop")) if isinstance(verdict, dict) else False
        if quota_only:
            return stop
        notice = verdict.get("notice") if isinstance(verdict, dict) else None
        if isinstance(notice, str) and notice.strip():
            self._pending_budget_resumed = False
            message = CustomMessage(custom_type="notice:usage", content=notice, display=False)
            self.harness.message_list.append(message)
            self._record(message)
        elif not stop and self._pending_budget_resumed:
            self._pending_budget_resumed = False
            resumed_msg = CustomMessage(
                custom_type="notice:usage_resumed",
                content=texts.USAGE_BUDGET_RESUMED_NOTICE,
                display=False,
            )
            self.harness.message_list.append(resumed_msg)
            self._record(resumed_msg)
        return stop

    async def _spill_oversized_user_messages(self) -> None:
        """Spill any oversized human text message to disk with a head/tail preview and anti-guess notice."""
        rows = self.transcript.rows()
        # Spill inputs that exceed either the single-part wire limit or the
        # session's remaining input budget (threshold minus system prompt, tool
        # schemas, inline image tokens, and headroom) so small-window sessions
        # never choke on a single oversized user message that compaction cannot
        # shorten.
        base_budget = self.context.policy.threshold - self.context.fixed_tokens - 256
        image_tokens = self.context.policy.image_tokens

        def _cap_for(message: UserMessage) -> int:
            images = (
                sum(1 for block in message.content if isinstance(block, ImageContent))
                if isinstance(message.content, list)
                else 0
            )
            return min(WIRE_TEXT_PART_MAX_TOKENS, max(128, base_budget - images * image_tokens))

        candidates = [
            (index, _cap_for(row.message))
            for index, row in enumerate(rows)
            if isinstance(row.message, UserMessage)
            and len(row.message.text.encode("utf-8", errors="replace")) > _cap_for(row.message)
        ]
        if not candidates:
            return

        def _spill_batch() -> list[Row] | None:
            from utils.tokenize import count_tokens, truncate_head_tail_tokens

            out = list(rows)
            changed = False
            for index, cap in candidates:
                row = out[index]
                message = row.message
                assert isinstance(message, UserMessage)
                raw = message.text
                if count_tokens(raw) <= cap:
                    continue
                path = self.context.spill.save(f"user-{row.entry_id}", raw)
                if path is None:
                    # Never replace or hide user instructions when the full text
                    # could not be saved to disk.
                    continue
                raw_bytes = len(raw.encode("utf-8", errors="replace"))
                sample_notice = texts.user_input_spill_notice(raw_bytes, str(path))
                notice_tokens = count_tokens(sample_notice) + 16
                preview_total = max(0, cap - notice_tokens)
                if preview_total >= 32:
                    preview_half = min(2_000, max(16, preview_total // 2))
                    kept = truncate_head_tail_tokens(raw, preview_half, preview_half, separator=texts.SPILL_GAP)
                    omitted = max(
                        0,
                        raw_bytes
                        - len(kept.replace(texts.SPILL_GAP, "", 1).encode("utf-8", errors="replace")),
                    )
                    notice = texts.user_input_spill_notice(omitted, str(path))
                    spilled_content = f"{kept}\n\n{notice}"
                else:
                    spilled_content = texts.user_input_spill_notice(raw_bytes, str(path))
                if isinstance(message.content, list):
                    images = [block for block in message.content if isinstance(block, ImageContent)]
                    new_content: Any = [TextContent(text=spilled_content), *images]
                else:
                    new_content = spilled_content
                out[index] = Row(
                    row.entry_id,
                    row.kind,
                    message.model_copy(update={"content": new_content}),
                )
                changed = True
            return out if changed else None

        rewritten = await asyncio.to_thread(_spill_batch)
        if rewritten is not None:
            self.transcript.rewrite(rewritten)
            self.context.invalidate()

    async def _cap_parallel_tool_batch(self) -> None:
        """Enforce a combined token budget on a parallel batch of fresh tool results."""
        from config.nekopower_settings import TASK_AGENT_BATCH_TOOL_RESULT_MAX_TOKENS

        rows = self.transcript.rows()
        budget = min(TASK_AGENT_BATCH_TOOL_RESULT_MAX_TOKENS, max(1, self._window // 3))
        rewritten = await asyncio.to_thread(
            cap_parallel_batch_results,
            rows,
            budget=budget,
            spill=self.context.spill,
            skip_tools=self._managed_tools,
            first_whole_up_to=self.context.policy.prune_threshold_tokens,
        )
        if rewritten is not None:
            self.transcript.rewrite(rewritten)
            self.context.invalidate()

    def _top_context_consumers(self, limit: int = 3) -> str:
        """Return a short bullet list of the largest messages currently in context."""
        scored: list[tuple[int, str]] = []
        for row in self.transcript.rows():
            tokens = estimate_tokens(row.message, self.context.policy.image_tokens)
            if isinstance(row.message, ToolResultMessage):
                label = f"tool `{row.message.tool_name}` ({row.message.tool_call_id})"
            elif isinstance(row.message, AssistantMessage):
                label = "assistant turn"
            elif isinstance(row.message, UserMessage):
                label = "summary checkpoint" if row.kind == "summary" else "user message"
            else:
                label = row.kind
            scored.append((tokens, f"- {label}: ~{tokens} tokens"))
        scored.sort(key=lambda item: item[0], reverse=True)
        return "\n".join(line for _, line in scored[:limit]) or "- (no items)"

    def _cancel_precompute(self) -> None:
        task, self._precompute_task = self._precompute_task, None
        if task is not None and not task.done():
            task.cancel()

    def _maybe_schedule_active_precompute(self, prompt_tokens: int) -> None:
        """Start an asynchronous precomputed summary sidecar at 80% of the compaction threshold."""
        from config.nekopower_settings import TASK_AGENT_PRECOMPUTE_COMPACT_RATIO

        if (
            self._closing
            or self._compacting
            or self._summarize_with_fallback
            or self.spec.idle_compaction
            or self._compaction_breaker_tripped
            or self._precompute_task is not None
        ):
            return
        threshold = self.context.policy.threshold
        trigger = int(threshold * TASK_AGENT_PRECOMPUTE_COMPACT_RATIO)
        if trigger <= 0 or not (trigger <= prompt_tokens < threshold):
            return
        rows = self.transcript.rows()
        if not rows:
            return
        if (
            self._precompact_sidecar is not None
            and self._precompact_sidecar.source == "active"
            and sidecar_is_valid_for_rows(
                self._precompact_sidecar, rows, current_model=self.spec.model.model
            )
        ):
            return
        task = asyncio.ensure_future(self._run_precompute_sidecar())
        self._precompute_task = task
        task.add_done_callback(self._on_precompute_done)

    def _on_precompute_done(self, task: "asyncio.Task[None]") -> None:
        if self._precompute_task is task:
            self._precompute_task = None
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.debug("session %s: background precompute sidecar failed: %s", self.session_id, exc)

    async def _run_precompute_sidecar(self) -> None:
        rows = self.transcript.rows()
        if not rows:
            return
        tokens_before = await self._size()
        pinned = self._pinned()
        summary_entry_ids: list[str] = []
        withdrawn_out: list[tuple[str, ...]] = []
        token = _SUMMARY_REQUIRED.set(False)
        withdrawn_token = _SUMMARY_WITHDRAWN_OUT.set(withdrawn_out)
        try:
            computed = await self.context.precompute(
                rows,
                tokens_before,
                pinned=pinned,
                preserve_cache=self._cache_observed,
                summary_entry_ids_out=summary_entry_ids,
            )
        except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
            return
        finally:
            _SUMMARY_WITHDRAWN_OUT.reset(withdrawn_token)
            _SUMMARY_REQUIRED.reset(token)
        if computed is None or self._closing or self._abort_requested or self._summarize_with_fallback:
            return
        stored_summary, replaced_ids, anchor_id, tail_id, _usage, complete = computed
        withdrawn_at_gen: tuple[str, ...] | None = withdrawn_out[-1] if withdrawn_out else None
        sidecar = PrecompactSidecar(
            source="active",
            model=self.spec.model.model,
            created_at=time.time(),
            expires_at=None,
            anchor_entry_id=anchor_id,
            tail_entry_id=tail_id,
            replaced_entry_ids=replaced_ids,
            stored_summary=stored_summary,
            tokens_before=tokens_before,
            complete=complete,
            withdrawn_notes=withdrawn_at_gen,
            summary_entry_ids=tuple(summary_entry_ids) if summary_entry_ids else None,
        )
        await asyncio.to_thread(write_precompact, self._session_dir, sidecar)
        self._precompact_sidecar = sidecar

    async def _clear_sidecar(self) -> None:
        self._precompact_sidecar = None
        await asyncio.to_thread(clear_precompact, self._session_dir)

    async def _try_apply_sidecar(self, sidecar: PrecompactSidecar) -> bool:
        """Apply a valid precomputed sidecar onto the live transcript without calling the LLM."""
        if sidecar.model and sidecar.model != self.spec.model.model:
            await self._clear_sidecar()
            return False
        rows = self.transcript.rows()
        tokens_before = await self._size()
        compaction = apply_precompact_to_rows(
            sidecar,
            rows,
            current_model=self.spec.model.model,
            new_entry_id=new_entry_id,
            tokens_before=tokens_before,
        )
        if compaction is None:
            await self._clear_sidecar()
            return False
        if self._space_root is not None and sidecar.replaced_entry_ids:
            input_msgs = self._sidecar_input_messages(rows, sidecar)
            if input_msgs is None:
                logger.info(
                    "session %s: discarding precompact sidecar because summarized input rows changed",
                    self.session_id,
                )
                await self._clear_sidecar()
                return False
            if input_msgs:
                repaired_input = list(repair_tool_history(tuple(input_msgs)).messages)
                _projected, cur_withdrawn = await self._project_withdrawn_space_notes(repaired_input)
                if sidecar.withdrawn_notes is None:
                    stale_withdrawal = bool(cur_withdrawn)
                else:
                    stale_withdrawal = cur_withdrawn != sidecar.withdrawn_notes
                if stale_withdrawal:
                    logger.info(
                        "session %s: discarding precompact sidecar because space note withdrawal state changed",
                        self.session_id,
                    )
                    await self._clear_sidecar()
                    return False
        before, due_before, as_it_was = self._compactions, self._compaction_due, rows
        self.transcript.rewrite(compaction.rows)
        self.context.invalidate()
        self._persist_compaction(compaction)
        settling = asyncio.ensure_future(self._summary_on_record(before, due_before, as_it_was))
        try:
            persisted = await asyncio.shield(settling)
        except asyncio.CancelledError:
            while not settling.done():
                try:
                    await asyncio.shield(settling)
                except asyncio.CancelledError:
                    continue
                except Exception:  # noqa: BLE001 - settlement failure already logged/rolled back
                    break
            if not settling.cancelled() and settling.exception() is None and settling.result():
                try:
                    await asyncio.shield(asyncio.ensure_future(self._clear_sidecar()))
                except Exception:  # noqa: BLE001 - best-effort sidecar cleanup on cancel
                    pass
            raise
        if not persisted:
            return False
        await self._clear_sidecar()
        return True

    async def _consume_or_discard_idle_precompact(self) -> None:
        """Consume a cold idle sidecar (<0.2s) or discard it on warm early return."""
        if self.spec.idle_compaction:
            return
        if not self._precompact_checked:
            self._precompact_checked = True
            if self._precompact_sidecar is None:
                self._precompact_sidecar = await asyncio.to_thread(read_precompact, self._session_dir)
        sidecar = self._precompact_sidecar
        if sidecar is None or sidecar.source != "idle":
            return
        if sidecar.model and sidecar.model != self.spec.model.model:
            await self._clear_sidecar()
            return
        if sidecar_is_warm_early_return(sidecar, now=time.time()):
            # User returned while prompt cache is still warm: discard sidecar to keep hot prefix.
            logger.info(
                "session %s: discarding warm idle precompact sidecar on early return",
                self.session_id,
            )
            await self._clear_sidecar()
            return
        # Cache has expired (cold return): apply precomputed summary in <0.2s.
        if await self._try_apply_sidecar(sidecar):
            logger.info(
                "session %s: consumed idle precompact sidecar on cold return",
                self.session_id,
            )

    async def _fit_required(self, **kwargs: Any) -> None:
        """Invoke ``_fit(**kwargs)`` while marking any summary request it issues as mandatory."""
        token = _SUMMARY_REQUIRED.set(True)
        try:
            await self._fit(**kwargs)
        finally:
            _SUMMARY_REQUIRED.reset(token)

    async def _fit(
        self,
        *,
        force: bool,
        tight: bool | None = None,
        or_drop: bool = True,
        reserve_tokens: int = 0,
        overflow: bool = False,
    ) -> None:
        # Each summary is saved the moment it is applied, not after fit()
        # returns: an abort during a later summary ends fit() with the earlier
        # one already in the conversation, and later entries refer to its id.
        before = self._compactions
        allow_overflow_once = (
            overflow
            and self._compaction_breaker_tripped
            and not self._breaker_overflow_compaction_used
        )
        if allow_overflow_once:
            self._breaker_overflow_compaction_used = True
        # Consume a ready active-run precomputed sidecar before invoking a blocking summary call.
        if (
            not self._compacting
            and (self._compacting or not self._compaction_breaker_tripped or allow_overflow_once)
            and self._precompact_sidecar is not None
            and self._precompact_sidecar.source == "active"
        ):
            need_compact = force or (await self._size() + reserve_tokens >= self.context.policy.threshold)
            if need_compact:
                self._cancel_precompute()
                if await self._try_apply_sidecar(self._precompact_sidecar):
                    if not force and (await self._size() + reserve_tokens < self.context.policy.threshold):
                        if self._compactions > before:
                            self._note_fit_compacted(had_prior_compaction=before > 0)
                        return
        try:
            await self.context.fit(
                self.transcript,
                force=force,
                tight=tight,
                on_compaction=self._persist_compaction,
                # The commission under way stays as it was handed over.
                pinned=self._pinned(),
                or_drop=or_drop,
                reserve_tokens=reserve_tokens,
                summarize=self._compacting or not self._compaction_breaker_tripped or allow_overflow_once,
                preserve_cache=self._cache_observed,
            )
        except _SummaryQuotaSkipped:
            # When preserve_cache deferred tool-result pruning so an optional
            # summary could reuse the warm KV cache, quota skipping that summary
            # leaves the unpruned transcript intact. Commit the allowed
            # non-summary prune now so callers re-checking _fits_hard_window()
            # do not falsely escalate to a mandatory summary (and abort) when
            # pruning alone fits the hard context window.
            if or_drop and not force and self._cache_observed:
                await self.context.fit(
                    self.transcript,
                    force=False,
                    tight=tight,
                    on_compaction=self._persist_compaction,
                    pinned=self._pinned(),
                    or_drop=True,
                    reserve_tokens=reserve_tokens,
                    summarize=False,
                    preserve_cache=False,
                )
            raise
        finally:
            if self._compactions > before:
                self._cancel_precompute()
                self._note_fit_compacted(had_prior_compaction=before > 0)

    def _note_fit_compacted(self, *, had_prior_compaction: bool) -> None:
        """Update the auto-compaction circuit breaker once per ``_fit()`` call."""
        from config.nekopower_settings import (
            TASK_AGENT_AUTO_COMPACT_BREAKER_COUNT,
            TASK_AGENT_AUTO_COMPACT_BREAKER_TURNS,
        )

        if self._compacting:
            return
        if had_prior_compaction and self._turns_since_last_compaction < TASK_AGENT_AUTO_COMPACT_BREAKER_TURNS:
            self._rapid_compactions += 1
        else:
            self._rapid_compactions = 1
        self._turns_since_last_compaction = 0
        if self._rapid_compactions >= TASK_AGENT_AUTO_COMPACT_BREAKER_COUNT:
            self._compaction_breaker_tripped = True
            self._turns_since_breaker_tripped = 0
            logger.warning(
                "session %s: auto-compaction circuit breaker tripped after %d rapid compactions",
                self.session_id,
                self._rapid_compactions,
            )

    def _pinned(self) -> tuple[str, ...]:
        """Return the rows a summary leaves word for word: the text that opened the commission under way, and what the host said about usage.

        What the host said about usage (that no more may be used, and
        that what there is has to be handed over) is said for the run
        it was said in, and taken out when that is over
        (``_drop_usage_notices``). Summed up on the way, it would be
        part of the summary, which is told to keep such limits, and
        every later run of the session would be told to stop.

        The text that opened the commission:
        Not when it is longer than half of what a conversation may fill of
        the window: kept whole next to what every request begins with, it
        would leave a summary nothing to shorten, and the request would be
        refused as too long however often it was summed up. (What a task
        agent hands to one it starts has no cap, and a window may turn out
        small.) It is then cut down and summed up like what the user said
        before it.
        """
        rows = self.transcript.rows()
        pinned = [
            row.entry_id
            for row in rows
            if isinstance(row.message, CustomMessage) and row.message.custom_type == "notice:usage"
        ]
        opening = self._opening_entry_id
        row = next((row for row in rows if row.entry_id == opening), None) if opening else None
        if row is not None:
            policy = self.context.policy
            room = (policy.threshold - self.context.fixed_tokens) // 2
            if estimate_tokens(row.message, policy.image_tokens) <= room:
                pinned.append(row.entry_id)
        return tuple(pinned)

    def _persist_compaction(self, compaction: Compaction) -> None:
        has_managed_host = bool(getattr(self, "_managed_tools", ())) or "execution_action" in self._host.capabilities
        compaction_managed = bool(
            self._persisted_managed_context or has_managed_host or self._has_managed_context()
        )
        if compaction_managed:
            self._note_managed_provenance(managed=True)
        self._recorder.link(
            CompactionEntry(
                id=compaction.summary_row.entry_id,
                summary=compaction.stored_summary,
                replaces_entry_ids=list(compaction.replaced_entry_ids),
                tokens_before=compaction.tokens_before,
                usage=compaction.usage,
                model=self.spec.model.model,
            )
        )
        if not compaction_managed:
            self._recorder.link(
                CustomEntry(
                    namespace=MANAGED_CONTEXT_NAMESPACE,
                    data={"managed": False, "compaction_id": compaction.summary_row.entry_id},
                )
            )
        self._compactions += 1
        if compaction.complete:
            self._device_fold_at = self._compactions
        self._compaction_entry_id = compaction.summary_row.entry_id
        self._tokens_before_compaction = compaction.tokens_before
        # (What the request that wrote it used was told when it came back:
        # ``_summarize``.)
        # What follows a summary is done before the next request, not here:
        # this is called while the conversation is still being fitted.
        self._compaction_due = True
        if self._gateway is not None:
            # From the next call on the gateway knows that what it handed
            # over before (a group of tools and how they are used) may be gone.
            self._gateway.compactions = self._compactions

    async def _after_compaction(self, *, tell: bool = True) -> None:
        """Do what follows a summary of the conversation, before the next request.

        The head of the request changes with a summary anyway, so this is
        when the system prompt and the tool definitions are put together
        anew: what the host's instructions hold by now, and the tools there
        are now, take effect.

        ``tell`` is whether the host is told that the conversation was
        summed up. Not when this is only made up for (the summary was
        made before the session was last closed) by a summing up that
        made none itself: the host takes the word for that one.
        """
        await self._refresh_device_tools(compacted=True)
        refreshed: dict[str, Any] = {}
        ack_token: str | None = None
        if not self.spec.idle_compaction and "refresh_space_brief" in self._host.capabilities:
            try:
                refreshed = await self._host.call(
                    self.session_id, "refresh_space_brief", {"compactions": self._compactions}
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fall back to existing instructions
                logger.warning("refreshing space brief after compaction failed", exc_info=True)
                refreshed = {"workspace_brief_unavailable": True}
            if isinstance(refreshed.get("instructions"), str):
                raw_sbt = refreshed.get("space_brief_tokens", self.spec.space_brief_tokens)
                sbt = int(raw_sbt) if isinstance(raw_sbt, int) and not isinstance(raw_sbt, bool) and raw_sbt >= 0 else 0
                self.spec = self.spec.model_copy(
                    update={
                        "instructions": refreshed["instructions"],
                        "instructions_encoded": bool(
                            refreshed.get("instructions_encoded", self.spec.instructions_encoded)
                        ),
                        "workspace_brief_unavailable": bool(refreshed.get("workspace_brief_unavailable", False)),
                        "space_brief_tokens": sbt,
                    }
                )
            elif refreshed.get("workspace_brief_unavailable") is True:
                self.spec = self.spec.model_copy(update={"workspace_brief_unavailable": True})
            raw_ack = refreshed.get("ack_token")
            if isinstance(raw_ack, str) and raw_ack:
                ack_token = raw_ack
            raw_space_root = refreshed.get("space_root")
            if isinstance(raw_space_root, str) and raw_space_root:
                self._space_root = Path(raw_space_root)
        snapshot_saved = await self._renew_snapshot(REASON_COMPACTED)
        self.context.fixed_tokens = await self._fixed_tokens()
        self.context.invalidate()
        self._diag_head = (
            self._system,
            tuple(self._wire_tools),
            max(0, int(self.spec.space_brief_tokens or 0)),
        )
        caps_applied = False
        if tell and not self.spec.idle_compaction and not self._compaction_breaker_tripped:
            managed_host = (
                "decide_permission" in self._host.capabilities
                or "execution_action" in self._host.capabilities
            )
            if managed_host:
                managed_ok = refreshed.get("reread_managed_allowed") is True
                workdir_ok = managed_ok and refreshed.get("reread_workdir_allowed") is True
                outside_ok = managed_ok and refreshed.get("reread_outside_allowed") is True
            else:
                managed_ok = refreshed.get("reread_managed_allowed", True) is True
                workdir_ok = managed_ok and refreshed.get("reread_workdir_allowed", True) is True
                outside_ok = managed_ok and refreshed.get("reread_outside_allowed") is True
            await self._reread_after_compaction(
                workdir_allowed=workdir_ok,
                outside_allowed=outside_ok,
                filter_supported=refreshed.get("reread_filter_supported") is True,
                managed_host=managed_host,
            )
            # COMPACT-08: re-inject previously loaded lazy built-in groups & discovered
            # MCP/plugin capability signatures returned by the host gateway.
            recovered_caps = refreshed.get("recovered_capabilities")
            if isinstance(recovered_caps, str) and recovered_caps.strip():
                cap_msg = CustomMessage(
                    custom_type="notice:compaction_capabilities",
                    content=recovered_caps,
                    display=False,
                )
                self.harness.message_list.append(cap_msg)
                self._record(cap_msg)
                self.context.invalidate()
                caps_applied = True
            # MULTI-08: re-inject active or approved plan.md across compaction boundaries.
            plan_notice = await read_plan_for_reinject(self.plan)
            if plan_notice:
                plan_msg = CustomMessage(
                    custom_type="notice:plan",
                    content=plan_notice,
                    display=False,
                )
                self.harness.message_list.append(plan_msg)
                self._record(plan_msg)
                self.context.invalidate()
            # MULTI-10: reload persistent task DAG and re-anchor open tasks across compaction.
            if self.tasks is not None:
                from config.nekopower_settings import TASK_DAG_CONTEXT_MAX_TOKENS

                await asyncio.to_thread(self.tasks.reload)
                open_task_lines = self.tasks.open_summary(max_tokens=TASK_DAG_CONTEXT_MAX_TOKENS)
                if open_task_lines:
                    task_body = "\n".join(
                        [texts.TASK_DAG_COMPACTION_HEADER, *(f"- {line}" for line in open_task_lines)]
                    )
                    task_msg = CustomMessage(
                        custom_type="notice:tasks",
                        content=wrap_system_reminder(task_body, tag="task-board"),
                        display=False,
                        details={"tasks_emitted": True},
                    )
                    self.harness.message_list.append(task_msg)
                    self._record(task_msg)
                    self.context.invalidate()
                    self._last_emitted_tasks = tuple(open_task_lines)
                    self._tasks_anchored_after_compaction = True
                else:
                    self._last_emitted_tasks = ()
                    self._tasks_anchored_after_compaction = False
        if ack_token is not None and (snapshot_saved or caps_applied):
            try:
                await self._host.call(
                    self.session_id,
                    "refresh_space_brief",
                    {
                        "ack_token": ack_token,
                        "brief_applied": snapshot_saved,
                        "capabilities_applied": caps_applied,
                    },
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - best-effort acknowledgement after instructions applied
                logger.debug("acknowledging refreshed space brief failed", exc_info=True)
        # Re-arm runtime context so todos, open DAG tasks, running jobs, active goal, and reply
        # language are re-injected on the next turn after compaction.
        self._context_due = True
        self._last_runtime_snapshot = None
        self._last_emitted_todos = ()
        if not self._tasks_anchored_after_compaction:
            self._last_emitted_tasks = ()
        if self._closed_goal_info is not None and (
            self.goals.current is None or self.goals.current.phase in ("complete", "blocked")
        ):
            self._goal_sentinel_due = True
        self._last_image_hash = None
        self._consecutive_image_count = 0
        self._turns_since_todo_nudge = 0
        # Only now: stopped while the snapshot was written, the next run
        # does all of this again, and measures against what it sends.
        self._compaction_due = False
        if not tell:
            return
        self._emit(
            protocol.CompactedEvent(
                session_id=self.session_id,
                count=self._compactions,
                tokens_before=self._tokens_before_compaction,
            )
        )

    async def _reread_after_compaction(
        self,
        *,
        workdir_allowed: bool = True,
        outside_allowed: bool = False,
        filter_supported: bool = False,
        managed_host: bool = False,
    ) -> None:
        """Re-inject fresh excerpts of recently read files after compaction within strict token caps."""
        if self._file_state is None or (not workdir_allowed and not outside_allowed):
            return
        recent = self._file_state.recent_reads()
        if not recent:
            return
        from config.nekopower_settings import (
            COMPACTION_REREAD_FILE_MAX_TOKENS,
            COMPACTION_REREAD_MAX_FILES,
            COMPACTION_REREAD_TOTAL_MAX_TOKENS,
        )
        from config.prompts import prompts_nekopower_space as space_texts
        from nekopower.runtime.permissions import is_inside
        from utils.tokenize import count_tokens, truncate_to_tokens

        retain_cap = int(self.context.policy.retain_tokens * 0.30)
        total_cap = min(COMPACTION_REREAD_TOTAL_MAX_TOKENS, retain_cap)
        current_tokens = await self._size()
        available = min(total_cap, max(0, self.context.policy.threshold - current_tokens - 256))
        if available < 120:
            return

        # Skip files already read successfully inside the retained post-compaction tail.
        raw_retained_paths: list[str] = []
        rows = self.transcript.rows()
        summary_idx = -1
        for idx, row in enumerate(rows):
            if row.kind == "summary":
                summary_idx = idx
        tail_rows = rows[summary_idx + 1 :] if summary_idx >= 0 else rows
        retained_succeeded = {
            row.message.tool_call_id
            for row in tail_rows
            if isinstance(row.message, ToolResultMessage) and row.message.tool_name == "read" and not row.message.is_error
        }
        for row in tail_rows:
            if not isinstance(row.message, AssistantMessage):
                continue
            for tool_call in row.message.tool_calls:
                if (
                    tool_call.name != "read"
                    or tool_call.id not in retained_succeeded
                    or not isinstance(tool_call.arguments, dict)
                ):
                    continue
                raw = tool_call.arguments.get("file_path") or tool_call.arguments.get("path")
                if isinstance(raw, str) and raw.strip():
                    raw_retained_paths.append(raw)

        workdir = self._workdir
        session_dir = self._session_dir
        spill_dir = self.context.spill.directory
        space_root = self._space_root
        file_state = self._file_state
        per_file_cap = min(COMPACTION_REREAD_FILE_MAX_TOKENS, available)
        overhead = count_tokens(space_texts.COMPACTION_REREAD_HEADER) + count_tokens(space_texts.COMPACTION_REREAD_FOOTER) + 8
        if overhead >= available:
            return

        def plan_candidates() -> list[tuple[Path, str, tuple[int, int] | None]]:
            retained_keys = {
                os.path.normcase(os.path.realpath(resolve_path(workdir, raw))) for raw in raw_retained_paths
            }
            space_paths: list[tuple[Path, str, tuple[int, int] | None]] = []
            other_paths: list[tuple[Path, str, tuple[int, int] | None]] = []
            for path in recent:
                resolved = Path(os.path.realpath(path))
                key = os.path.normcase(str(resolved))
                if key in retained_keys:
                    continue
                if is_inside(resolved, spill_dir):
                    continue
                in_space = space_root is not None and is_inside(resolved, space_root)
                in_workdir = is_inside(resolved, workdir)
                if in_space:
                    if not workdir_allowed:
                        continue
                    bucket, category = space_paths, "space"
                elif in_workdir:
                    if not workdir_allowed:
                        continue
                    bucket, category = other_paths, "workdir"
                elif is_inside(resolved, session_dir):
                    continue
                elif outside_allowed:
                    bucket, category = other_paths, "outside"
                else:
                    continue
                try:
                    st = resolved.stat()
                except FileNotFoundError:
                    bucket.append((resolved, category, None))
                    continue
                except OSError:
                    continue
                if not stat.S_ISREG(st.st_mode):
                    continue
                bucket.append((resolved, category, (st.st_dev, st.st_ino)))
            return [*space_paths, *other_paths]

        candidates = await asyncio.to_thread(plan_candidates)
        if not candidates:
            return
        if "refresh_space_brief" in self._host.capabilities and (filter_supported or managed_host):
            try:
                filtered = await self._host.call(
                    self.session_id,
                    "refresh_space_brief",
                    {"filter_reread_paths": [str(path) for path, _cat, _ident in candidates]},
                )
            except asyncio.CancelledError:
                raise
            except Exception:  # noqa: BLE001 - fail closed when host session-record check cannot run
                logger.warning("filtering compaction reread paths failed; skipping reread", exc_info=True)
                return
            if isinstance(filtered, dict) and isinstance(filtered.get("allowed_paths"), list):
                live_managed = filtered.get("reread_managed_allowed")
                live_workdir = filtered.get("reread_workdir_allowed")
                live_outside = filtered.get("reread_outside_allowed")
                if live_managed is False:
                    return
                eff_workdir = workdir_allowed if live_workdir is None else bool(live_workdir)
                eff_outside = outside_allowed if live_outside is None else bool(live_outside)
                allowed_set = {os.path.normcase(str(item)) for item in filtered["allowed_paths"] if isinstance(item, str)}
                kept_candidates: list[tuple[Path, str, tuple[int, int] | None]] = []
                for path, category, ident in candidates:
                    if os.path.normcase(str(path)) not in allowed_set:
                        continue
                    if category in ("space", "workdir") and not eff_workdir:
                        continue
                    if category == "outside" and not eff_outside:
                        continue
                    kept_candidates.append((path, category, ident))
                candidates = kept_candidates
            elif filter_supported:
                return
        max_attempts = max(COMPACTION_REREAD_MAX_FILES * 4, 20)
        ordered = candidates[:max_attempts]
        if not ordered:
            return

        def collect() -> tuple[str, list[str], list[str], list[dict[str, Any]]]:
            blocks: list[str] = []
            block_paths: list[str | None] = []
            reread_paths: list[str] = []
            deleted_paths: list[str] = []
            used = overhead
            max_read_bytes = 262_144
            for path, _category, expected_ident in ordered:
                if len(blocks) >= COMPACTION_REREAD_MAX_FILES:
                    break
                if expected_ident is None:
                    if not path.exists():
                        line = space_texts.COMPACTION_REREAD_DELETED_LINE.format(path=path)
                        cost = count_tokens(line) + 2
                        if used + cost <= available:
                            blocks.append(line)
                            block_paths.append(None)
                            deleted_paths.append(str(path))
                            used += cost
                        file_state.mark_deleted(path)
                    continue
                try:
                    open_flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_BINARY", 0)
                    fd = os.open(path, open_flags)
                    handle = None
                    try:
                        st = os.fstat(fd)
                        if not stat.S_ISREG(st.st_mode) or (st.st_dev, st.st_ino) != expected_ident:
                            continue
                        handle = os.fdopen(fd, "rb")
                        fd = -1
                    finally:
                        if fd >= 0:
                            os.close(fd)
                    with handle:
                        raw = handle.read(max_read_bytes + 1)
                except FileNotFoundError:
                    line = space_texts.COMPACTION_REREAD_DELETED_LINE.format(path=path)
                    cost = count_tokens(line) + 2
                    if used + cost <= available:
                        blocks.append(line)
                        block_paths.append(None)
                        deleted_paths.append(str(path))
                        used += cost
                    file_state.mark_deleted(path)
                    continue
                except OSError:
                    continue
                if b"\x00" in raw[:8192]:
                    continue
                whole_file = len(raw) <= max_read_bytes
                if not whole_file:
                    raw = raw[:max_read_bytes]
                decoded = raw.decode("utf-8", errors="replace").strip()
                if not decoded:
                    continue
                orig_decoded = decoded
                # Escape outer envelope tags for every reread file so literal
                # </post_compaction_reread> text (e.g. in this repository's own
                # sources) cannot prematurely break out of the data boundary.
                decoded = re.sub(
                    r"<(/?)post_compaction_reread>",
                    r"&lt;\1post_compaction_reread&gt;",
                    decoded,
                    flags=re.IGNORECASE,
                )
                if self._space_memory_note_path(str(path)) is not None:
                    decoded = re.sub(r"(?m)^(?=--- [^\r\n]+ ---\r?$)", "  ", decoded)
                    decoded = re.sub(
                        r"(?m)^(?=- [^\r\n]+?: \[deleted on disk since last read\]\r?$)",
                        "  ",
                        decoded,
                    )
                escaped = decoded != orig_decoded
                header_prefix = f"--- {path} ---\n"
                raw_tokens = count_tokens(decoded)
                plain_cap = min(per_file_cap, available - used - count_tokens(header_prefix) - 2)
                if whole_file and plain_cap > 0 and raw_tokens <= plain_cap:
                    snippet = decoded
                    truncated = False
                else:
                    trunc_overhead = count_tokens(f"{header_prefix}\n... (truncated)") + 4
                    body_cap = min(per_file_cap, available - used - trunc_overhead)
                    if body_cap <= 0:
                        continue
                    snippet = truncate_to_tokens(decoded, body_cap)
                    truncated = (not whole_file) or (snippet != decoded)
                    if truncated:
                        snippet = f"{snippet.rstrip()}\n... (truncated)"
                block = f"{header_prefix}{snippet}"
                cost = count_tokens(block) + 2
                if used + cost > available:
                    continue
                blocks.append(block)
                block_paths.append(str(path))
                reread_paths.append(str(path))
                used += cost
                if whole_file:
                    if escaped:
                        file_state.forget(path)
                    file_state.record_read(path, raw=raw, stat_result=st, is_partial=(truncated or escaped))
                # For files larger than max_read_bytes, preserve the prior snapshot
                # rather than triggering a full-file hash scan on disk.
            if not blocks:
                return "", [], [], []
            parts: list[str] = [space_texts.COMPACTION_REREAD_HEADER]
            reread_spans: list[dict[str, Any]] = []
            offset = len(space_texts.COMPACTION_REREAD_HEADER)
            for block, bpath in zip(blocks, block_paths, strict=True):
                offset += 2  # "\n\n" separator
                start = offset
                offset += len(block)
                if bpath is not None:
                    reread_spans.append({"path": bpath, "start": start, "end": offset})
                parts.append(block)
            parts.append(space_texts.COMPACTION_REREAD_FOOTER)
            return "\n\n".join(parts), reread_paths, deleted_paths, reread_spans

        text, reread_paths, deleted_paths, reread_spans = await asyncio.to_thread(collect)
        if not text:
            return
        reread_details: dict[str, Any] = {"managed": bool(managed_host)}
        if reread_paths:
            reread_details["paths"] = reread_paths
        reread_details["deleted_paths"] = deleted_paths
        if reread_spans:
            reread_details["spans"] = reread_spans
        message = CustomMessage(
            custom_type="notice:compaction_reread",
            content=text,
            display=False,
            details=reread_details,
        )
        self.harness.message_list.append(message)
        self._record(message)
        self.context.invalidate()

    async def _size(self) -> int:
        """Return how long the conversation is, with what every request begins with."""
        return await self.context.measure(self.transcript.messages)

    def _learn_window(self, said: str, sent: int) -> None:
        """Manage the conversation for the window a refusal of a request as too long tells of.

        The window the provider stated, if it stated one. If it stated
        none, the length of the request it refused (``sent``): the window
        is smaller than that, whatever it is, and without a number the
        conversation would go on being summed up for the window the session
        was started with, in requests as long as the one just refused.

        Only for a window smaller than the session's: the request is then
        fitted to it and sent again, the host is told, and sessions it
        starts for this model later are given that window from the start.
        """
        from config.nekopower_settings import TASK_AGENT_INFERRED_WINDOW_MIN_TOKENS

        stated = window_from_overflow(said)
        if stated is None:
            if sent < TASK_AGENT_INFERRED_WINDOW_MIN_TOKENS:
                return
            stated = sent
        if self._assume_window(stated) and not self._summarize_with_fallback:
            self._tell_window(self._window, said)

    def _assume_window(self, tokens: int) -> bool:
        """Manage the conversation for a window of ``tokens``, if that is smaller than the one it is managed for."""
        window = max(int(tokens), MIN_CONTEXT_WINDOW)
        if window >= self._window:
            return False
        logger.info("session %s: managed for a window of %d tokens now", self.session_id, window)
        self._window = window
        # The output asked for shrinks with it: the provider counts it
        # against the window too, and what the conversation is fitted to
        # (``ContextPolicy``) is the window less the output.
        self._max_output = min(self._max_output, output_allowance(window, self.spec.model.max_output_tokens))
        self.context.policy = dataclasses.replace(self.context.policy, window=window, max_output=self._max_output)
        return True

    def _tell_window(self, window: int, said: str) -> None:
        """Tell the host the window this session came to be managed for, and what the provider said."""
        self._emit(
            protocol.ModelCapabilityEvent(
                session_id=self.session_id, context_window=window, reason=" ".join(said.split())[:300]
            )
        )

    async def _summarize(
        self,
        messages: list[AgentMessage],
        max_tokens: int,
        *,
        no_tools: bool = False,
        retry_note: str | None = None,
        summary_required: bool | None = None,
    ) -> tuple[str, Usage | None]:
        instruction = (
            f"{texts.COMPACTION_INSTRUCTION}\n\n{retry_note}"
            if retry_note
            else texts.COMPACTION_INSTRUCTION
        )
        request = [*messages, UserMessage(content=instruction)]
        repaired = list(repair_tool_history(tuple(request)).messages)
        signal = self.harness.current_signal
        if "budget" in self._host.capabilities and self._has_free_model_slot(
            fallback_only=self._summarize_with_fallback
        ):
            deny_summary_flag: list[bool] = []
            required_now = bool(
                _SUMMARY_REQUIRED.get() if summary_required is None else summary_required
            )
            if await self._budget_spent(
                signal,
                quota_only=True,
                summary=True,
                summary_required=required_now,
                deny_summary_out=deny_summary_flag,
            ):
                raise _SummaryQuotaStopped
            if (
                self._summarize_with_fallback
                and self.spec.model.fallback_model is not None
                and not self._allow_model_fallback(self.spec.model.fallback_model)
            ):
                raise _SummaryQuotaStopped
            if deny_summary_flag:
                if required_now or self._summarize_with_fallback:
                    raise _SummaryQuotaStopped
                raise _SummaryQuotaSkipped
        repaired, actual_withdrawn = await self._project_withdrawn_space_notes(repaired)
        fallback_flag: list[bool] = []
        complete_extra: dict[str, Any] = {}
        if self._summarize_with_fallback:
            complete_extra["use_fallback"] = True
        if isinstance(self._model, LLMClientProvider):
            complete_extra["used_fallback_out"] = fallback_flag
            # The fallback model's cache was never warmed by this session,
            # whether the summary is sent there on purpose or the provider
            # turns to it after the primary failed: no pictures there.
            complete_extra["strip_images_on_fallback"] = True
        # Pictures stay in the request while the provider's cache is known to
        # work for the model and is likely still warm (the primary replied in
        # this opening a short while ago): dropping them would change the
        # request from the first picture on, so everything after it would be
        # read at the full price. The size the request is cut to
        # (``_shrink_for_summary``) already counts each picture. Without a cache
        # seen, without a recent reply (``spec.cache_supported`` is a record of
        # the model, not of this session's cache), on the fallback model (see
        # above), or in a session opened to be summed up after it went idle,
        # they are left out as before.
        from config.nekopower_settings import TASK_AGENT_SUMMARY_IMAGES_WARM_SECONDS

        cache_warm = (
            self._cache_observed
            and self._primary_reply_at is not None
            and time.monotonic() - self._primary_reply_at <= TASK_AGENT_SUMMARY_IMAGES_WARM_SECONDS
        )
        strip_images = (
            not cache_warm
            or self._summarize_with_fallback
            or self.spec.idle_compaction
        )
        fb_kind_token = _FALLBACK_KIND.set("summary")
        asked_at = time.monotonic()
        try:
            reply = await self._model.complete(
                system=self._system,
                messages=repaired,
                # Keep the same tool list so provider prompt caches match and
                # Anthropic/Bedrock accept tool_use/tool_result blocks in history;
                # forbid tool execution via tool_choice="none" on no_tools retries.
                tools=self._wire_tools,
                tool_choice="none" if (no_tools and self._wire_tools) else None,
                max_tokens=max_tokens,
                signal=signal,
                skip_cache_write=True,
                strip_images=strip_images,
                **complete_extra,
            )
        except (ModelRequestError, RequestRefusedError, ContextOverflowError) as exc:
            if signal is not None and signal.is_cancelled():
                # An abort must not be mistaken for a failed summary, which would
                # drop the older part of the conversation. (A request that is
                # refused outright, or as too long, raises from the stream
                # itself: looked at here like any other failure.)
                raise asyncio.CancelledError from None
            self._last_summary_model_error = True
            self._last_summary_error_model = self._failed_model_name(exc)
            if not self._compacting:
                # Non-service summary paths (inline auto-compaction, active
                # precompute sidecar, standalone side-ask) do not pass through
                # ``_compact()``'s terminal ``EndedEvent``; emit a scoped model
                # error event so TokenTracker still counts the failed request.
                self._emit(
                    protocol.ModelErrorEvent(
                        session_id=self.session_id,
                        model=self._last_summary_error_model or self.spec.model.model,
                        summary=True,
                        error_kind=classify_model_error(exc),
                    )
                )
            if isinstance(exc, ContextOverflowError) and exc.from_fallback:
                # Never let a fallback summary overflow trigger on_summary_overflow
                # and overwrite the primary model's learned context window.
                raise ModelRequestError(
                    str(exc),
                    from_fallback=True,
                    model=self._last_summary_error_model,
                ) from exc
            raise
        finally:
            _FALLBACK_KIND.reset(fb_kind_token)
        self._last_summary_model_error = False
        self._last_summary_error_model = None
        summary_fallback = (
            bool(fallback_flag[-1])
            if fallback_flag
            else bool(self._summarize_with_fallback and self.spec.model.fallback_model is not None)
        )
        self._tell_summary_usage(
            reply.usage, fallback=summary_fallback, duration_ms=int((time.monotonic() - asked_at) * 1000)
        )
        if reply.stop_reason == "toolUse":
            # It called a tool instead of writing the summary (the request
            # offers the tools, as every request of the session does).
            # What it wrote before that leads up to the call and sums
            # nothing up: a summary that failed, not one that was cut
            # short.
            raise SummaryUsedToolError("the model called a tool instead of writing the summary")
        if reply.stop_reason == "length":
            # Ended at its limit: the last sections are missing, or cut off.
            raise SummaryCutShort(reply.text)
        withdrawn_out = _SUMMARY_WITHDRAWN_OUT.get()
        if withdrawn_out is not None:
            withdrawn_out[:] = [actual_withdrawn]
        return reply.text, reply.usage

    def _tell_summary_usage(
        self, usage: Usage | None, *, fallback: bool = False, duration_ms: int | None = None
    ) -> None:
        """Tell what a request that sums the conversation up used, whether or not its summary is taken."""
        if usage is not None and (usage.input + usage.cache_read + usage.cache_write or usage.output):
            if not fallback:
                self._primary_reply_at = time.monotonic()
            if not fallback and (usage.cache_read > 0 or usage.cache_write > 0):
                self._cache_observed = True
            # The request that wrote the summary is one the session made:
            # counted with what it used, apart from those of its runs.
            self._emit(
                protocol.UsageEvent(
                    session_id=self.session_id,
                    input=usage.input,
                    output=usage.output,
                    cache_read=usage.cache_read,
                    cache_write=usage.cache_write,
                    cache_write_1h=usage.cache_write_1h,
                    reasoning=usage.reasoning,
                    total_tokens=usage.total_tokens,
                    context_window=self._window,
                    summary=True,
                    fallback=fallback,
                    duration_ms=duration_ms,
                    model=self._answering_model_name(fallback),
                )
            )
            self._summary_usage_emitted += 1

    def _inject_runtime_context(self) -> None:
        """Append full runtime context on start/compaction or compact diffs mid-run."""
        from config.nekopower_settings import TASK_DAG_CONTEXT_MAX_TOKENS

        loop_time = asyncio.get_running_loop().time()
        time_due = (loop_time - self._time_context_injected_at) >= RUNTIME_CONTEXT_INTERVAL_SECONDS
        running_jobs = [
            f"{job.id} ({job.kind}: {bounded_label(job.label)})"
            for job in self.jobs.running()
            if not job.origin
        ]
        running_jobs.extend(
            f"{mon.id} (monitor: {bounded_label(mon.description)})"
            for mon in self.monitors.active_monitors()
            if not mon.origin
        )
        open_todos = [(item["status"], item["content"]) for item in self.todos.open_items()]
        open_tasks = (
            self.tasks.open_summary(max_tokens=TASK_DAG_CONTEXT_MAX_TOKENS)
            if self.tasks is not None
            else []
        )
        goal = self.goals.current
        active_goal = (
            f"{goal.objective} (round {goal.rounds_started}/{goal.max_goal_rounds})"
            if goal is not None and goal.phase == "active"
            else None
        )
        plan_status = self.plan.status_summary()
        sentinel = (
            texts.goal_ended_sentinel(self._closed_goal_info[0], self._closed_goal_info[1])
            if (self._closed_goal_info is not None and active_goal is None and self._goal_sentinel_due)
            else None
        )
        jobs_key = tuple(running_jobs)
        todos_key = tuple(open_todos)
        tasks_key = tuple(open_tasks)
        snapshot = (jobs_key, todos_key, tasks_key, plan_status, active_goal, self._reply_language_hint)
        refreshed_time = False

        emitted_todos = False
        emitted_tasks = False
        if self._context_due or self._last_runtime_snapshot is None:
            now = self._clock()
            refreshed_time = True
            emitted_todos = True
            tasks_payload: list[str] | None
            if self._tasks_anchored_after_compaction and tasks_key == self._last_emitted_tasks:
                tasks_payload = None
                emitted_tasks = False
            elif open_tasks:
                tasks_payload = open_tasks
                emitted_tasks = True
            elif self._last_emitted_tasks:
                tasks_payload = []
                emitted_tasks = True
            else:
                tasks_payload = None
                emitted_tasks = False
            self._tasks_anchored_after_compaction = False
            self._tasks_externally_changed = False
            text = texts.runtime_context_notice(
                f"{now.strftime('%Y-%m-%d %H:%M %z')} ({now.strftime('%A')})",
                running_jobs or None,
                open_todos or None,
                active_goal=active_goal,
                reply_language=self._reply_language_hint,
                model_name=self.spec.model.model,
                plan_status=plan_status,
                goal_ended_sentinel=sentinel,
                open_tasks=tasks_payload,
            )
            self._goal_sentinel_due = False
        else:
            prev_jobs, _prev_todos, prev_tasks, prev_plan, prev_goal, prev_lang = self._last_runtime_snapshot
            jobs_changed = jobs_key != prev_jobs
            todos_cleared = bool(self._last_emitted_todos) and not open_todos
            tasks_cleared = bool(self._last_emitted_tasks) and not open_tasks
            tasks_changed = bool(
                self.tasks is not None
                and (self.tasks.shared or self._tasks_externally_changed)
                and tasks_key != prev_tasks
            )
            self._tasks_externally_changed = False
            plan_changed = plan_status != prev_plan
            goal_changed = active_goal != prev_goal
            lang_changed = self._reply_language_hint != prev_lang
            if not (
                time_due
                or jobs_changed
                or todos_cleared
                or tasks_cleared
                or tasks_changed
                or plan_changed
                or goal_changed
                or lang_changed
                or sentinel
            ):
                return
            now = self._clock()
            refreshed_time = time_due
            # Emit todo/task delta immediately when previously-reported items clear to empty,
            # when a shared team task board changes externally, or on periodic time refresh.
            todos_payload: list[tuple[str, str]] | None = None
            if todos_cleared or (time_due and (open_todos or self._last_emitted_todos)):
                todos_payload = open_todos
                emitted_todos = True
            tasks_payload = None
            if tasks_cleared or tasks_changed or (time_due and (open_tasks or self._last_emitted_tasks)):
                tasks_payload = open_tasks
                emitted_tasks = True
            text = texts.runtime_context_notice(
                f"{now.strftime('%Y-%m-%d %H:%M %z')} ({now.strftime('%A')})" if time_due else None,
                running_jobs if jobs_changed else None,
                todos_payload,
                active_goal=active_goal if (goal_changed or time_due) else None,
                reply_language=self._reply_language_hint if lang_changed else None,
                plan_status=plan_status if plan_changed else None,
                goal_ended_sentinel=sentinel,
                open_tasks=tasks_payload,
            )
            self._goal_sentinel_due = False

        if not text:
            self._context_due = False
            self._last_runtime_snapshot = snapshot
            if emitted_todos:
                self._last_emitted_todos = todos_key
            if emitted_tasks:
                self._last_emitted_tasks = tasks_key
            return
        notice_details: dict[str, Any] = {"tasks_emitted": bool(open_tasks) if emitted_tasks else None}
        message = CustomMessage(
            custom_type=_RUNTIME_CONTEXT_NOTICE,
            content=text,
            display=False,
            details=notice_details,
        )
        self.harness.message_list.append(message)
        self._record(message)
        self._context_due = False
        self._context_injected_at = loop_time
        if refreshed_time:
            self._time_context_injected_at = loop_time
        self._last_runtime_snapshot = snapshot
        if emitted_todos:
            self._last_emitted_todos = todos_key
        if emitted_tasks:
            self._last_emitted_tasks = tasks_key

    async def context_breakdown(self) -> dict[str, Any]:
        """Return a 6-part token diagnostic breakdown for the console /context endpoint."""
        from utils.tokenize import count_tokens

        # Snapshot all mutable session & context fields synchronously before yielding.
        # Read the system/tools/space head from `_diag_head`, which is published atomically
        # with `context.fixed_tokens` and `context.invalidate()`, so concurrent snapshot
        # renewal cannot mix newly refreshed headers with pre-refresh fixed_tokens/anchors.
        if self._diag_head is not None:
            system_text, wire_tools_snap, space_tokens = self._diag_head
        else:
            system_text = self._system
            wire_tools_snap = tuple(self._wire_tools)
            space_tokens = max(0, int(self.spec.space_brief_tokens or 0))
        tools_text = json.dumps(
            [[tool.name, tool.description, dict(tool.parameters)] for tool in wire_tools_snap],
            ensure_ascii=False,
        )
        messages_snapshot = list(self.transcript.messages)
        ctx_snapshot = (
            self.context._anchor_tokens,
            self.context._anchor_count,
            self.context.fixed_tokens,
            self.context.policy,
        )

        def _count_prefix() -> tuple[int, int]:
            return (count_tokens(system_text), count_tokens(tools_text))

        system_tokens, tools_tokens = await asyncio.to_thread(_count_prefix)
        return await self.context.context_breakdown(
            messages_snapshot,
            system_tokens=system_tokens,
            tools_tokens=tools_tokens,
            space_brief_tokens=space_tokens,
            snapshot=ctx_snapshot,
        )

    async def _clear_for_plan(self, approved_plan_text: str) -> bool:
        """Replace exploration history with the approved plan context (MULTI-08).

        Returns True iff the replacement compaction entry persisted to disk (or
        the transcript was already empty). If disk persistence fails, restores
        the prior transcript so memory and disk stay consistent.
        """
        rows = self.transcript.rows()
        if not rows:
            return True
        before, due_before, as_it_was = self._compactions, self._compaction_due, rows
        transcript_path = str(self._session_dir / TRANSCRIPT_FILE)
        prefix = texts.PLAN_APPROVED_CLEAR_PREFIX.replace("<<TRANSCRIPT_PATH>>", transcript_path)
        stored_summary = f"{prefix}{approved_plan_text}"
        summary_id = new_entry_id()
        summary_message = UserMessage(content=stored_summary)
        summary_row = Row(summary_id, "summary", summary_message)
        replaced_ids = [row.entry_id for row in rows]
        tokens_before = await self._size()
        self.transcript.rewrite([summary_row])
        self.context.invalidate()
        self._persist_compaction(
            Compaction(
                rows=[summary_row],
                summary_row=summary_row,
                stored_summary=stored_summary,
                replaced_entry_ids=replaced_ids,
                tokens_before=tokens_before,
                usage=None,
                complete=True,
            )
        )
        settling = asyncio.ensure_future(self._summary_on_record(before, due_before, as_it_was))
        try:
            return await asyncio.shield(settling)
        except asyncio.CancelledError:
            while not settling.done():
                try:
                    await asyncio.shield(settling)
                except asyncio.CancelledError:
                    continue
                except Exception:  # noqa: BLE001 - settlement failure already logged/rolled back
                    break
            raise

    _MANAGED_CONTEXT_NOTICE_TYPES = frozenset(
        {"notice:job", "notice:monitor", "notice:compaction_reread"}
    )

    @classmethod
    def _is_managed_notice(cls, msg: AgentMessage) -> bool:
        """Return True for managed (or legacy untagged) job/monitor/reread notices."""
        if not (isinstance(msg, CustomMessage) and msg.custom_type in cls._MANAGED_CONTEXT_NOTICE_TYPES):
            return False
        return not (isinstance(msg.details, dict) and msg.details.get("managed") is False)

    def _has_managed_context(self) -> bool:
        """Whether this session may hold content from host-managed tools.

        Managed tool outputs (and any subsequent assistant quotes, job/monitor
        notices, post-compaction file rereads, or compaction summaries) are
        authorized only for this session's primary model recipient and must
        never be forwarded verbatim to another model (such as the independent
        memory-tier goal stop evaluator or an availability fallback model on a
        different recipient).
        """
        from nekopower.runtime.execution import EXECUTION_TOOLS

        if self._persisted_managed_context:
            return True
        managed_tools = getattr(self, "_managed_tools", frozenset())
        has_managed_host = bool(managed_tools) or "execution_action" in self._host.capabilities
        harness = getattr(self, "harness", None)
        transcript = getattr(self, "transcript", None)
        if harness is None or transcript is None:
            # Fail closed if inspected before session initialization finishes on a managed host.
            return has_managed_host

        # Persisted managed (or legacy untagged) notices and explicitly managed
        # tool results must be detected even if a session is reopened without
        # execution_action; explicitly unmanaged items (details={"managed": False})
        # do not block NoHost fallback.
        def _is_persisted_managed_tool_result(msg: AgentMessage) -> bool:
            return (
                isinstance(msg, ToolResultMessage)
                and isinstance(msg.details, dict)
                and msg.details.get("managed") is True
            )

        if any(self._is_managed_notice(m) or _is_persisted_managed_tool_result(m) for m in harness.message_list) or any(
            row.kind == "message"
            and row.message is not None
            and (self._is_managed_notice(row.message) or _is_persisted_managed_tool_result(row.message))
            for row in transcript.rows()
        ):
            return True

        if not has_managed_host:
            return False
        managed_names = managed_tools | EXECUTION_TOOLS
        if self._compactions > 0 or any(row.kind == "summary" for row in transcript.rows()):
            return True

        def _is_managed_tool_result(msg: AgentMessage) -> bool:
            return (
                isinstance(msg, ToolResultMessage)
                and msg.tool_name in managed_names
                and not (isinstance(msg.details, dict) and msg.details.get("managed") is False)
            )

        if any(_is_managed_tool_result(m) for m in harness.message_list):
            return True
        return any(
            row.kind == "message" and row.message is not None and _is_managed_tool_result(row.message)
            for row in transcript.rows()
        )

    def _allow_model_fallback(self, fallback: protocol.ModelConfig) -> bool:
        """Fail closed before switching model recipients when blocked by free quota or managed content.

        Host ``execution_action`` / ``managed_delivery`` grants bind content
        disclosure to the primary model recipient ``(base_url, model)``. Once
        managed content is in context, switching to a different model recipient
        without re-authorization is refused. Free-tier fallback slots are also
        blocked whenever the host reports daily free agent quota exhaustion.
        """
        if getattr(self, "_fallback_quota_blocked", False):
            return False
        from nekopower.runtime.model import is_same_model_target

        if is_same_model_target(self.spec.model, fallback):
            return True
        return not self._has_managed_context()

    def _goal_evidence_excerpt(self) -> str:
        """Build a compact tail excerpt of recent assistant/tool messages for Goal Stop evaluation."""
        from config.nekopower_settings import GOAL_EVALUATOR_INPUT_MAX_TOKENS
        from utils.tokenize import truncate_head_tail_tokens

        if self._has_managed_context():
            assistant_turns = 0
            user_turns = 0
            tool_counts: dict[str, list[int]] = {}
            tail_status: list[str] = []
            for message in self.harness.message_list:
                if isinstance(message, AssistantMessage):
                    assistant_turns += 1
                elif isinstance(message, UserMessage):
                    user_turns += 1
                elif isinstance(message, ToolResultMessage):
                    bucket = tool_counts.setdefault(message.tool_name, [0, 0])
                    bucket[1 if message.is_error else 0] += 1
            for message in self.harness.message_list[-24:]:
                if isinstance(message, AssistantMessage):
                    call_names = ", ".join(tc.name for tc in message.tool_calls)
                    if call_names:
                        tail_status.append(f"[assistant] calls: {call_names} (body omitted: managed session)")
                    else:
                        tail_status.append("[assistant] (body omitted: managed session)")
                elif isinstance(message, ToolResultMessage):
                    status = "ERROR" if message.is_error else "ok"
                    tail_status.append(f"[tool:{message.tool_name}] {status} (output omitted)")
                elif isinstance(message, UserMessage):
                    tail_status.append("[user] (body omitted: managed session)")
            tool_summary = ", ".join(
                f"{name}(ok={ok}, err={err})" for name, (ok, err) in sorted(tool_counts.items())
            )
            header = (
                f"[managed session summary: body omitted] "
                f"assistant_turns={assistant_turns}, user_turns={user_turns}, "
                f"tools=[{tool_summary or 'none'}]"
            )
            joined = "\n".join([header, *tail_status])
            half = max(200, GOAL_EVALUATOR_INPUT_MAX_TOKENS // 2)
            return truncate_head_tail_tokens(joined, half, GOAL_EVALUATOR_INPUT_MAX_TOKENS - half)

        parts: list[str] = []
        for message in self.harness.message_list[-24:]:
            if isinstance(message, AssistantMessage):
                calls = ", ".join(f"{tc.name}({json.dumps(tc.arguments, ensure_ascii=False)[:180]})" for tc in message.tool_calls)
                text = message.text.strip()
                if text or calls:
                    parts.append(f"[assistant] {text}" + (f"\n  calls: {calls}" if calls else ""))
            elif isinstance(message, ToolResultMessage):
                if message.tool_name in self._managed_tools:
                    status = "ERROR (output omitted)" if message.is_error else "ok (output omitted)"
                    parts.append(f"[tool:{message.tool_name}] {status}")
                else:
                    prefix = "ERROR " if message.is_error else ""
                    parts.append(f"[tool:{message.tool_name}] {prefix}{message.text[:1200]}")
            elif isinstance(message, UserMessage):
                parts.append(f"[user] {message.text[:600]}")
        joined = "\n\n".join(parts)
        half = max(200, GOAL_EVALUATOR_INPUT_MAX_TOKENS // 2)
        return truncate_head_tail_tokens(joined, half, GOAL_EVALUATOR_INPUT_MAX_TOKENS - half)

    # ------------------------------------------------------------------
    # Loop hooks
    # ------------------------------------------------------------------

    async def _after_tool_call(
        self, call: ToolCall, result: AgentToolResult, is_error: bool
    ) -> tuple[AgentToolResult, bool]:
        # Managed results, including tool errors, were capped under their source receipt.
        if call.name not in self._managed_tools:
            result = await self.context.cap_tool_result(call.name, call.id, result)
        self._round_tool_calls += 1
        if is_error:
            self._round_tool_errors += 1
            sig = f"{call.name}:{result.text[:160]}"
            self._round_error_sigs.append(sig)
        reached_tool = call.name
        if call.name == "more_tools" and isinstance(call.arguments, dict):
            reached_tool = str(call.arguments.get("tool") or "").strip() or call.name
        if reached_tool == "todo_write" and not is_error:
            self._turns_since_todo_write = 0
            self._turns_since_todo_nudge = 0
        elif reached_tool in ("task_create", "task_update") and not is_error:
            self._turns_since_task_write = 0
            self._turns_since_task_nudge = 0
        for block in result.content:
            if isinstance(block, ImageContent) and block.data:
                digest = hashlib.sha1(
                    block.data.encode("ascii", errors="replace"), usedforsecurity=False
                ).hexdigest()
                if digest == self._last_image_hash:
                    self._consecutive_image_count += 1
                else:
                    self._last_image_hash = digest
                    self._consecutive_image_count = 1
                if self._consecutive_image_count >= 3 and self._consecutive_image_count % 3 == 0:
                    self.deliver_notice("repeated_image", texts.REPEATED_IMAGE_REMINDER)
                    break
        reminder = self._repeat.observe(call.name, call.arguments)
        if reminder is not None:
            self.deliver_notice("repeat_tool", reminder)
        return result, is_error

    def _reset_recovery_nudges(self) -> None:
        self._output_nudges = 0
        self._empty_nudges = 0
        self._invalid_tool_nudges = 0
        self._recovery_nudges = 0

    def _finish_turn(
        self, turn: AgentTurnContext, signal: CancellationToken | None
    ) -> AgentTurnDecision | None:
        from config.nekopower_settings import TASK_AGENT_TODO_NUDGE_TURNS

        message = turn.message
        cancelled = signal is not None and signal.is_cancelled()
        self._turns_since_todo_write += 1
        self._turns_since_todo_nudge += 1
        self._turns_since_task_write += 1
        self._turns_since_task_nudge += 1

        if (
            message.stop_reason == "length"
            and not message.tool_calls
            and not cancelled
            and self.spec.prompt_profile != "dialogue"
        ):
            if (
                self._output_nudges < MAX_OUTPUT_CUT_OFF_NUDGES
                and self._recovery_nudges < MAX_TOTAL_RECOVERY_NUDGES
            ):
                self._output_nudges += 1
                self._recovery_nudges += 1
                dropped_tools = getattr(self._model, "last_dropped_truncated_tools", ())
                if dropped_tools:
                    nudge = texts.OUTPUT_CUT_OFF_TOOL_NUDGE.replace("<<TOOLS>>", ", ".join(dropped_tools))
                elif not message.text.strip() and message.thinking_text.strip():
                    nudge = texts.OUTPUT_CUT_OFF_THINKING_NUDGE
                elif not self.spec.top_level:
                    nudge = texts.OUTPUT_CUT_OFF_SUBAGENT_NUDGE
                else:
                    nudge = texts.OUTPUT_CUT_OFF_NUDGE
                self.harness.steer_message(
                    CustomMessage(
                        custom_type="notice:output_cut_off",
                        content=nudge,
                        display=False,
                    )
                )
            else:
                # Exhausted recovery nudges: fail explicitly instead of silently
                # reporting a truncated turn as completed, and persist an error
                # notice because MessageEndEvent already recorded the raw turn.
                self._last_error_kind = "max_output_tokens"
                message.stop_reason = "error"
                message.error_message = (
                    "the response hit the output token limit repeatedly and could not be completed"
                )
                self._record(
                    CustomMessage(
                        custom_type="notice:output_cut_off_exhausted",
                        content=message.error_message,
                        display=False,
                    )
                )
            return None

        if message.stop_reason == "stop" and not message.tool_calls and not cancelled:
            if getattr(self._model, "last_dropped_unnamed_tool_calls", False):
                if (
                    self._invalid_tool_nudges < MAX_INVALID_TOOL_NUDGES
                    and self._recovery_nudges < MAX_TOTAL_RECOVERY_NUDGES
                ):
                    self._invalid_tool_nudges += 1
                    self._recovery_nudges += 1
                    self.harness.steer_message(
                        CustomMessage(
                            custom_type="notice:invalid_tool_turn",
                            content=texts.INVALID_TOOL_TURN_NUDGE,
                            display=False,
                        )
                    )
                else:
                    message.stop_reason = "error"
                    message.error_message = (
                        "the model emitted unnamed tool calls repeatedly and could not complete the turn"
                    )
                    self._record(
                        CustomMessage(
                            custom_type="notice:invalid_tool_turn_exhausted",
                            content=message.error_message,
                            display=False,
                        )
                    )
                return None
            if not message.text.strip():
                # Timer wakes explicitly ask the model to end its turn silently
                # when nothing changed, and so do the tools after which only
                # waiting remains (``_only_waiting_remains``); inter-session
                # questions and notes (also human=False) still require an answer.
                silent_wake_end = (self._timer_wake_run and not self._human_in_run) or _only_waiting_remains(
                    turn.messages
                )
                has_hidden_reasoning = (
                    bool(message.thinking_text.strip()) or (message.usage.reasoning or 0) > 0
                )
                suspicious_empty = has_hidden_reasoning and not silent_wake_end
                if suspicious_empty:
                    if (
                        self._empty_nudges < MAX_EMPTY_COMPLETION_NUDGES
                        and self._recovery_nudges < MAX_TOTAL_RECOVERY_NUDGES
                    ):
                        self._empty_nudges += 1
                        self._recovery_nudges += 1
                        self.harness.steer_message(
                            CustomMessage(
                                custom_type="notice:empty_completion",
                                content=texts.EMPTY_COMPLETION_NUDGE,
                                display=False,
                            )
                        )
                    else:
                        self._last_error_kind = "empty_completion"
                        message.stop_reason = "error"
                        message.error_message = (
                            "the model produced empty responses repeatedly without a visible answer"
                        )
                        self._record(
                            CustomMessage(
                                custom_type="notice:empty_completion_exhausted",
                                content=message.error_message,
                                display=False,
                            )
                        )
                    return None
            # Normal non-empty stop completion is genuine progress: reset all
            # recovery counters so later work gets a fresh budget.
            self._reset_recovery_nudges()
        elif not cancelled and (message.tool_calls or message.text.strip()):
            self._reset_recovery_nudges()

        has_open_todos = bool(self.todos.open_items())
        # (Not for an entry the host keeps for a member of a leader's team: its status follows the member.)
        has_open_tasks = bool(self.tasks is not None and self.tasks.has_open_tasks(skip_host_kept=True))
        todo_due = (
            has_open_todos
            and self._turns_since_todo_write >= TASK_AGENT_TODO_NUDGE_TURNS
            and self._turns_since_todo_nudge >= TASK_AGENT_TODO_NUDGE_TURNS
        )
        can_update_tasks = (
            "task_update" not in self._withheld_tools and "task_update" not in self.spec.disabled_tools
        )
        tasks_due = (
            has_open_tasks
            and can_update_tasks
            and self._turns_since_task_write >= TASK_AGENT_TODO_NUDGE_TURNS
            and self._turns_since_task_nudge >= TASK_AGENT_TODO_NUDGE_TURNS
        )
        if not cancelled and message.tool_calls and (todo_due or tasks_due):
            if todo_due:
                self._turns_since_todo_nudge = 0
            if tasks_due:
                self._turns_since_task_nudge = 0
            if todo_due and tasks_due:
                nudge_text = texts.TODO_AND_TASKS_IDLE_NUDGE
            elif tasks_due:
                nudge_text = texts.TASK_DAG_IDLE_NUDGE
            else:
                nudge_text = texts.TODO_IDLE_NUDGE
            self.harness.steer_message(
                CustomMessage(
                    custom_type="notice:todo_reminder",
                    content=nudge_text,
                    display=False,
                )
            )

        # LOOP-22: mixed terminal batch (a terminal tool like report succeeded
        # alongside a sibling that failed or did not terminate the turn).
        if (
            not cancelled
            and turn.tool_results
            and any(item.ended_turn for item in turn.tool_results)
            and not all(item.ended_turn for item in turn.tool_results)
        ):
            self.harness.steer_message(
                CustomMessage(
                    custom_type="notice:mixed_terminal_batch",
                    content=wrap_system_reminder(texts.MIXED_TERMINAL_BATCH_REMINDER),
                    display=False,
                )
            )

        # LOOP-22: active background jobs/monitors + repeated polling turns.
        has_bg = bool(self.jobs.running() or self.monitors.active_monitors())
        if not cancelled and has_bg and message.tool_calls:
            if self._is_polling_only_turn(message.tool_calls):
                self._consecutive_poll_turns += 1
                if self._consecutive_poll_turns >= 2:
                    self._consecutive_poll_turns = 0
                    self.harness.steer_message(
                        CustomMessage(
                            custom_type="notice:background_active",
                            content=wrap_system_reminder(texts.BACKGROUND_ACTIVE_WAIT_REMINDER),
                            display=False,
                        )
                    )
            else:
                self._consecutive_poll_turns = 0
        elif not has_bg:
            self._consecutive_poll_turns = 0

        # MULTI-08: rotated brief/full Plan mode reminder every N turns while locked.
        if not cancelled:
            plan_reminder = self.plan.note_turn()
            if plan_reminder:
                self.harness.steer_message(
                    CustomMessage(
                        custom_type="notice:plan_reminder",
                        content=wrap_system_reminder(plan_reminder),
                        display=False,
                    )
                )
        return None

    @staticmethod
    def _is_polling_only_turn(calls: tuple[ToolCall, ...]) -> bool:
        """Return True when every tool call in the turn is a background wait/poll or sleep command."""
        if not calls:
            return False
        for tc in calls:
            if tc.name in ("job_output", "job_list"):
                continue
            if tc.name in ("bash", "pwsh"):
                cmd = str(tc.arguments.get("command") or "")
                if re.search(r"\b(?:sleep|Start-Sleep|timeout)\b", cmd, re.IGNORECASE):
                    continue
            return False
        return True

    # ------------------------------------------------------------------
    # SessionInbox (what tools may ask the session)
    # ------------------------------------------------------------------

    def has_pending_input(self) -> bool:
        return self.harness.has_queued_messages()

    def has_pending_user_steer(self) -> bool:
        # Not what another session wrote, or the host says of a time that has
        # come: that waits its turn in the queue, and ends no wait as the
        # user's own words do.
        return any(
            isinstance(message, UserMessage) and not any(message is other for other in self._not_human)
            for message in self.harness.queued_messages.steering
        )

    async def wait_for_input(self, timeout_seconds: float) -> bool:
        deadline = asyncio.get_running_loop().time() + timeout_seconds
        while not self.has_pending_input():
            remaining = deadline - asyncio.get_running_loop().time()
            if remaining <= 0:
                return False
            await asyncio.sleep(min(_INPUT_POLL_SECONDS, remaining))
        return True

    def in_direct_human_turn(self) -> bool:
        return self._human_in_run

    def in_goal_round(self, goal_id: str, revision: int, round_number: int) -> bool:
        return self._goal_round == GoalRound(goal_id, revision, round_number)

    def deliver_notice(self, kind: str, text: str, *, details: Any = None) -> object:
        if details is None:
            if kind in ("monitor", "job"):
                details = {
                    "managed": bool(getattr(self, "_managed_tools", ()))
                    or "execution_action" in self._host.capabilities
                }
            elif kind == "pending_job":
                details = {"managed": True}
        message = CustomMessage(custom_type=f"notice:{kind}", content=text, display=False, details=details)
        if self._closing:
            return message
        if self.running:
            self.harness.steer_message(message)
        else:
            self._begin_run(message)
        return message

    def notice_queued(self, handle: object) -> bool:
        queue = self.harness.queued_messages
        return any(message is handle for message in (*queue.steering, *queue.follow_up))

    def withdraw_notice(self, handle: object) -> bool:
        return isinstance(handle, CustomMessage) and self.harness.remove_queued(handle)

    async def _job_notice_room(self, available: int) -> int:
        """Reserve space for notices without putting private text in a summary."""
        pending = [(job_id, notice) for job_id, notice in self.jobs.pending_notices.items()
                   if notice.admitted and isinstance(notice.handle, CustomMessage)]
        # With room for even one token per inline byte, avoid reading output twice.
        if sum(NOTICE_INLINE_BYTES + estimate_tokens(notice.handle) for _, notice in pending) <= available:
            return 0
        sizes = []
        for job_id, notice in pending:
            job = self.jobs.get(job_id)
            text, _, _ = preview_completion_notice(self.jobs, job)
            preview = CustomMessage(custom_type="notice:job", content=text, display=False)
            sizes.append((job, estimate_tokens(preview), estimate_tokens(notice.handle)))
        if sum(full for _, full, _ in sizes) <= available:
            return 0
        # Only near the context limit, avoid compressing history for a revoked notice.
        total = 0
        for job, full, minimal in sizes:
            try:
                ruling = await self._host.call(self.session_id, "execution_action", {
                    "phase": "job_notice_live", "receipt": job.origin,
                })
            except Exception:
                ruling = {}
            total += full if ruling.get("allow") is True else minimal
        return total if total > available else 0

    def _pending_monitor_notice_tokens(self) -> int:
        """Estimate tokens that pending admitted monitor notices would add on delivery."""
        total = 0
        for mnotice in list(self.monitors.pending_notices):
            if (
                not mnotice.admitted
                or not isinstance(mnotice.handle, CustomMessage)
                or not mnotice.origin
            ):
                continue
            mon = self.monitors.get(mnotice.monitor_id)
            if mon is not None and mon.notice_suppressed:
                continue
            preview = CustomMessage(custom_type="notice:monitor", content=mnotice.text, display=False)
            total += estimate_tokens(preview)
        return total

    async def _deliver_job_notices(self, *, include_monitors: bool = True) -> int:
        # The queue carries only the wake. Record the final approved view
        # once, at the same boundary as its delivery to the model.
        added_tokens = 0
        async with AsyncExitStack() as locks:
            pending = []
            for job_id, notice in list(self.jobs.pending_notices.items()):
                if not notice.admitted or not isinstance(notice.handle, CustomMessage):
                    continue
                job = self.jobs.get(job_id)
                if not job.origin:
                    continue
                await locks.enter_async_context(job.output_lock)
                if self.jobs.pending_notices.get(job_id) is notice:
                    pending.append((job, notice))
            pending_monitors = (
                [
                    mnotice
                    for mnotice in list(self.monitors.pending_notices)
                    if mnotice.admitted
                    and isinstance(mnotice.handle, CustomMessage)
                    and mnotice.origin
                    and not ((mon := self.monitors.get(mnotice.monitor_id)) is not None and mon.notice_suppressed)
                ]
                if include_monitors
                else []
            )
            if (not pending and not pending_monitors) or self._abort_requested or self._closing:
                return 0
            origins = list(dict.fromkeys([*(job.origin for job, _ in pending), *(m.origin for m in pending_monitors)]))
            one = len(origins) == 1
            payload = {"receipt": origins[0]} if one else {"receipts": origins}
            try:
                ruling = await self._host.call(self.session_id, "execution_action", {"phase": "job_notice", **payload})
            except Exception:
                ruling = {}
            if self._abort_requested or self._closing:
                return 0
            if one:
                allowed = set(origins) if ruling.get("allow") is True else set()
            else:
                approved = ruling.get("origins")
                allowed = {r for r in approved if isinstance(r, str)} if isinstance(approved, list) else set()
            for job, notice in pending:
                self.jobs.pending_notices.pop(job.id, None)
                saved = None
                if job.origin in allowed:
                    raw_notice, inline, cursors = preview_completion_notice(self.jobs, job)
                    notice.handle.content = self._frame_job_notice(raw_notice)
                    if inline is not None:
                        saved = functools.partial(self.jobs.commit, job, cursors)
                        job.output_write = self._recorder.flush
                notice.handle.custom_type = "notice:job"
                notice.handle.details = {"managed": True}
                self.harness.message_list.append(notice.handle)
                self._record(notice.handle, saved=saved)
                added_tokens += estimate_tokens(notice.handle)
            for mnotice in pending_monitors:
                try:
                    self.monitors.pending_notices.remove(mnotice)
                except ValueError:
                    continue
                mon = self.monitors.get(mnotice.monitor_id)
                if mnotice.origin not in allowed or (mon is not None and mon.notice_suppressed):
                    continue
                assert isinstance(mnotice.handle, CustomMessage)
                mnotice.handle.content = mnotice.text
                mnotice.handle.custom_type = "notice:monitor"
                mnotice.handle.details = {"managed": True}
                self.harness.message_list.append(mnotice.handle)
                self._record(mnotice.handle)
                added_tokens += estimate_tokens(mnotice.handle)
        return added_tokens

    @staticmethod
    def _frame_job_notice(text: str) -> str:
        """Append untrusted-source framing to a background job notice while keeping its leading header."""
        return f"{text}\n\n{wrap_system_reminder(texts.JOB_NOTIFICATION_PREAMBLE)}"

    async def _authorize_monitor_delivery(self, origin: str) -> bool:
        """Check whether a managed monitor's delivery policy is still live before waking the session."""
        if not origin:
            return True
        if self._closing or (self.running and self._abort_requested) or "execution_action" not in self._host.capabilities:
            return False
        try:
            ruling = await asyncio.wait_for(
                self._host.call(
                    self.session_id,
                    "execution_action",
                    {"phase": "job_notice_live", "receipt": origin},
                ),
                CLOSE_GRACE_SECONDS,
            )
        except asyncio.CancelledError:
            raise
        except Exception:  # noqa: BLE001 - fail-closed on delivery authorization error
            return False
        return ruling.get("allow") is True

    async def _job_finished(self, job: Job) -> None:
        if job.command_finished is not None:
            await job.command_finished.wait()
        async with job.output_lock:
            if job.origin:
                try:
                    decision = await asyncio.wait_for(self._host.call(self.session_id, "execution_action", {
                        "phase": "job_notice_live", "receipt": job.origin,
                    }), CLOSE_GRACE_SECONDS)
                except Exception:
                    return
                if decision.get("allow") is not True:
                    return
            if self._closing or job.notice_suppressed or job.waiters or job.id in self.jobs.pending_notices:
                return
            if job.origin:
                text, held = f"Background job {job.id} finished.", None
            else:
                raw_text, held = completion_notice(self.jobs, job)
                text = self._frame_job_notice(raw_text)
            handle = self.deliver_notice("pending_job" if job.origin else "job", text)
            self.jobs.pending_notices[job.id] = PendingNotice(handle, held)

    # ------------------------------------------------------------------
    # Commands
    # ------------------------------------------------------------------

    @property
    def running(self) -> bool:
        return self._run_task is not None

    @property
    def busy(self) -> bool:
        """True while a run, ephemeral side-question, background job, or monitor is active."""
        return (
            self.running
            or bool(self._ephemeral_tasks)
            or bool(self.jobs.running())
            or bool(self.jobs.waking())
            or bool(self.monitors.active_monitors())
            or bool(self.monitors.waking())
        )

    def prompt(
        self,
        text: str,
        *,
        opening: bool = False,
        human: bool = True,
        images: Sequence[Any] | None = (),
    ) -> None:
        """Hand the session work. ``opening`` marks the text that opens a commission.

        A session takes several commissions, one after the other. The text
        that opens the one under way stays in the conversation word for
        word when the rest is summed up: what the commission is, what was
        said of it and what was picked for it is all in that text.

        ``human`` False says that no person wrote the text (another
        session did, or the host): the run it starts is not one the user
        spoke in, for what only the user's own words allow.

        ``images`` optionally attaches bounded inbound images validated via
        ``protocol.validate_prompt_images``.
        """
        if self._closing:
            raise SessionError("the session is closed")
        if self.running:
            raise SessionError("a run is in progress; use steer or follow_up to add to it")
        validated_images: tuple[protocol.PromptImage, ...] = ()
        if images:
            try:
                validated_images = protocol.validate_prompt_images(images)
            except (ValidationError, TypeError, ValueError) as exc:
                raise SessionError(f"invalid prompt images: {exc}") from exc
        message = self._give(text, human, images=validated_images)
        if opening:
            # Its entry is known once the run has taken it (``_record``).
            self._opening_message = message
            self._leave_behind()
            if human:
                lang_match = _REPLY_LANGUAGE_RE.search(text)
                if lang_match is not None:
                    self._reply_language_hint = lang_match.group(1).strip() or None
        self._begin_run(message)

    def _leave_behind(self) -> None:
        """Drop what the commission before this one left unfinished: its to-do list and its goal.

        A session is opened again with both as they were, which is right
        for a commission that goes on. One that is opened now is another
        piece of work: told of the other's open items before its first
        request, it would take them for its own, and the other's goal would
        stand in the way of one of its own.
        """
        self.todos.clear()
        self._last_image_hash = None
        self._consecutive_image_count = 0
        self._turns_since_todo_write = 0
        self._turns_since_todo_nudge = 0
        self._turns_since_task_write = 0
        self._turns_since_task_nudge = 0
        self._rapid_compactions = 0
        self._compaction_breaker_tripped = False
        self._compaction_breaker_notified = False
        self._turns_since_breaker_tripped = 0
        self._breaker_overflow_compaction_used = False
        self._timer_wake_run = False
        self._reset_recovery_nudges()
        self._goal_no_progress.reset()
        self._goal_idle_wrapup_rounds = 0
        self._closed_goal_info = None
        self._goal_sentinel_due = False
        self._consecutive_poll_turns = 0
        self._last_runtime_snapshot = None
        self._last_emitted_todos = ()
        # Keep ``_last_emitted_tasks`` until the new commission's first full
        # refresh explicitly emits ``Task board: (none)`` when previous tasks
        # were shown in the transcript.
        self._tasks_anchored_after_compaction = False
        if self.tasks is not None and not self.tasks.shared:
            if not self._last_emitted_tasks:
                prior_open = self.tasks.open_summary(max_tokens=128)
                if prior_open:
                    self._last_emitted_tasks = tuple(prior_open)
            self._task_board_epoch = max(self._task_board_epoch, self.tasks.board_epoch()) + 1
            epoch = self.tasks.clear_in_memory(board_epoch=self._task_board_epoch)
            self._recorder.link(
                CustomEntry(namespace=TASK_BOARD_NAMESPACE, data={"board_epoch": self._task_board_epoch})
            )
            self._schedule_task_clear(epoch)
        self._last_sent_prefix_sig = None
        self._last_request_prefix_changed = False
        if self._last_withdrawn_sig:
            self.context.invalidate()
        self.plan.clear()
        self._reply_language_hint = None
        if not self._goal_of_this_start:
            self.goals.drop()
            goal = self.spec.goal
            if goal is not None and not self._goal_given:
                # The session was started with a goal, and had one from
                # before that stood in its way: this is the commission the
                # goal was given for.
                self.goals.create(goal.objective, goal.max_rounds)
        self._goal_of_this_start = False
        self._goal_given = True

    def _give(
        self,
        text: str,
        human: bool,
        *,
        images: Sequence[protocol.PromptImage] = (),
        number: int | None = None,
        serial: int | None = None,
    ) -> UserMessage:
        """Count a text (and optional validated images) the session is given and return the message it becomes.

        ``number`` is that of one that was counted before (``redirect``).
        """
        if number is None:
            self._inputs += 1
            number = self._inputs
        if images:
            blocks: list[TextContent | ImageContent] = [
                TextContent(text=text),
                *(img.to_image_content() for img in images),
            ]
            message = UserMessage(content=blocks)
        else:
            message = UserMessage(content=text)
        self._given.append((number, message, serial))
        if not human:
            self._not_human.append(message)
        return message

    def steer(self, text: str, *, human: bool = True, serial: int | None = None) -> None:
        if self._closing:
            raise SessionError("the session is closed")
        if self._compacting:
            # Not a run that would take it: it would be counted as taken and never read.
            raise SessionError("the conversation is being summed up; nothing can be added to it now")
        # LOOP-15: mid-turn human steer carries CC P64 framing so the model
        # recognizes it as live mid-turn user redirection rather than a fresh turn.
        delivered = (
            f"{text}\n\n{wrap_system_reminder(texts.MID_TURN_STEER_REMINDER)}"
            if (human and self.running)
            else text
        )
        message = self._give(delivered, human, serial=serial)
        if self.running:
            self.harness.steer_message(message)
        else:
            self._begin_run(message)

    def follow_up(self, text: str, *, human: bool = True, serial: int | None = None) -> None:
        if self._closing:
            raise SessionError("the session is closed")
        if self._compacting:
            raise SessionError("the conversation is being summed up; nothing can be added to it now")
        message = self._give(text, human, serial=serial)
        if self.running:
            self.harness.follow_up_message(message)
        else:
            self._begin_run(message)

    def withdraw(self, serial: int) -> bool:
        """Take a text back that waits to be read, by the number it was sent under; ``withdrawn`` says whether it was.

        The number the session counted it as stays unused, as that of any text it drops.
        """
        given = next((each for each in self._given if each[2] == serial), None)
        done = given is not None and self.harness.withdraw_queued(given[1])
        if done:
            self._given = [each for each in self._given if each is not given]
            self._not_human = [message for message in self._not_human if message is not given[1]]
        self._emit(protocol.WithdrawnEvent(session_id=self.session_id, serial=serial, done=done))
        return done

    def abort(
        self,
        *,
        keep_queue: bool = False,
        spare_background_jobs: bool = False,
        _clear_redirect: bool = True,
    ) -> bool:
        """Stop the current run and optionally the session's background jobs/monitors.

        Returns False when there was nothing to stop. By default background jobs
        and monitors stop too (so finishing later does not wake an aborted
        session) and queued inputs (including any pending soft redirect) are
        cleared; callers performing a soft redirect can pass ``keep_queue=True``,
        ``spare_background_jobs=True``, and ``_clear_redirect=False``.
        """
        if _clear_redirect:
            self._pending_redirect = None
        self._cancel_precompute()
        stopped_jobs = 0
        if not spare_background_jobs:
            stopped_jobs = self.jobs.stop_all("run aborted") + self.monitors.stop_all("run aborted")
        task = self._run_task
        if task is None:
            return stopped_jobs > 0
        self._abort_requested = True
        self._abort_keep_queue = keep_queue
        if not keep_queue:
            self.harness.clear_queues()
            self.monitors.pending_notices = [n for n in self.monitors.pending_notices if n.admitted]
        self.harness.cancel()
        if self._compacting:
            # Not a run of the loop: there is no token for it to look at.
            task.cancel()
            return True
        if self._abort_timer is None:
            self._abort_timer = asyncio.get_running_loop().call_later(
                ABORT_GRACE_SECONDS, self._force_stop, task
            )
        return True

    def redirect(
        self,
        text: str,
        *,
        human: bool = True,
        spare_background_jobs: bool = True,
    ) -> None:
        """Soft-interrupt the active turn and immediately launch ``text`` in the same hot session."""
        if self._closing:
            raise SessionError("the session is closed")
        if self._compacting:
            raise SessionError("the conversation is being summed up; nothing can be redirected now")
        if not self.running:
            self.steer(text, human=human)
            return
        # Counted now, and not once the run it stops has ended: what is given meanwhile comes after it.
        # (One that this takes the place of leaves its number unused.)
        self._inputs += 1
        self._pending_redirect = (text, human, self._inputs)
        # Drop only superseded queued human steers/follow-ups while preserving
        # queued non-human inputs (child subagent results, peer messages, wake
        # notices) and background job/monitor notices.
        if human:
            queued = self.harness.queued_messages
            for msg in (*queued.steering, *queued.follow_up):
                if isinstance(msg, UserMessage) and not any(msg is nh for nh in self._not_human):
                    self.harness.remove_queued(msg)
                    self._given = [each for each in self._given if each[1] is not msg]
        self.abort(keep_queue=True, spare_background_jobs=spare_background_jobs, _clear_redirect=False)

    def ask_ephemeral(self, ask_id: str, question: str) -> None:
        """Launch a zero-tool, non-persisted, cache-reusing one-shot side-question (LOOP-19/20)."""
        if self._closing:
            raise SessionError("the session is closed")
        if not ask_id or not question.strip():
            raise SessionError("ask_id and question must be non-empty strings")
        if ask_id in self._ephemeral_tasks:
            return
        token = SimpleCancellationToken()
        emitted = [False]
        task = asyncio.ensure_future(self._run_ephemeral(ask_id, question, token, emitted))
        self._ephemeral_tasks[ask_id] = (task, token)

        def _cleanup(done: "asyncio.Task[None]") -> None:
            self._ephemeral_tasks.pop(ask_id, None)
            if not emitted[0]:
                emitted[0] = True
                was_cancelled = done.cancelled() or self._closing
                self._emit(
                    protocol.EphemeralAnswerEvent(
                        session_id=self.session_id,
                        ask_id=ask_id,
                        answer="",
                        needs_disk=False,
                        cancelled=was_cancelled,
                        error="session closed" if self._closing else (None if was_cancelled else "ephemeral side-question ended unexpectedly"),
                    )
                )

        task.add_done_callback(_cleanup)

    def cancel_ephemeral(self, ask_id: str) -> bool:
        """Cancel one in-flight ephemeral side-question without disturbing the main run."""
        entry = self._ephemeral_tasks.get(ask_id)
        if entry is None:
            return False
        task, token = entry
        token.cancel()
        if not task.done():
            task.cancel()
        return True

    async def _run_ephemeral(
        self,
        ask_id: str,
        question: str,
        token: SimpleCancellationToken,
        emitted: list[bool] | None = None,
    ) -> None:
        text = ""
        needs_disk = False
        cancelled = False
        error: str | None = None
        model_attempted = False
        error_model: str | None = None
        try:
            # Snapshot current in-memory transcript without mutating or persisting anything.
            snapshot: list[AgentMessage] = list(self.harness.message_list)
            # Synthesize CC P122 (Xu) in-memory placeholders for any unanswered in-flight
            # tool calls at the tail so the side-question sees what is currently running.
            last_assistant_idx = next(
                (idx for idx in range(len(snapshot) - 1, -1, -1) if isinstance(snapshot[idx], AssistantMessage)),
                None,
            )
            if last_assistant_idx is not None:
                tail_assistant = snapshot[last_assistant_idx]
                assert isinstance(tail_assistant, AssistantMessage)
                if tail_assistant.tool_calls:
                    answered = {
                        msg.tool_call_id
                        for msg in snapshot[last_assistant_idx + 1 :]
                        if isinstance(msg, ToolResultMessage)
                    }
                    for tc in tail_assistant.tool_calls:
                        if tc.id not in answered:
                            snapshot.append(
                                ToolResultMessage(
                                    tool_call_id=tc.id,
                                    tool_name=tc.name,
                                    content=texts.EPHEMERAL_IN_FLIGHT_TOOL_PLACEHOLDER,
                                )
                            )
            ephemeral_prompt = f"{question}\n\n{wrap_system_reminder(texts.EPHEMERAL_SIDE_QUESTION_REMINDER)}"
            snapshot.append(UserMessage(content=ephemeral_prompt))
            if "budget" in self._host.capabilities and self._has_free_model_slot():
                if await self._budget_spent(token, quota_only=True, ephemeral_ask_id=ask_id):
                    error = "stopped: free agent daily quota exceeded"
                elif token.is_cancelled():
                    cancelled = True
            if error is None and not cancelled:
                repaired, _withdrawn = await self._project_withdrawn_space_notes(_provider_context(snapshot))
                if token.is_cancelled():
                    cancelled = True
            if error is None and not cancelled:
                ephem_started_at = time.time()
                ephem_fallback_flag: list[bool] = []
                ephem_extra: dict[str, Any] = {}
                if isinstance(self._model, LLMClientProvider):
                    ephem_extra["used_fallback_out"] = ephem_fallback_flag
                model_attempted = True
                fb_kind_token = _FALLBACK_KIND.set("ephemeral")
                try:
                    reply = await self._model.complete(
                        system=self._system,
                        messages=repaired,
                        tools=self._wire_tools,
                        tool_choice="none" if self._wire_tools else None,
                        max_tokens=min(self._max_output, 1_024),
                        signal=token,
                        skip_cache_write=True,
                        **ephem_extra,
                    )
                finally:
                    _FALLBACK_KIND.reset(fb_kind_token)
                if reply.usage is not None:
                    ephem_fallback = bool(ephem_fallback_flag[-1]) if ephem_fallback_flag else False
                    if not ephem_fallback:
                        self._primary_reply_at = time.monotonic()
                    if not ephem_fallback and (reply.usage.cache_read > 0 or reply.usage.cache_write > 0):
                        self._cache_observed = True
                    # Report side-question usage so ledger and request quota count it
                    # without overwriting the session's live context_tokens measurement.
                    self._emit(
                        protocol.UsageEvent(
                            session_id=self.session_id,
                            input=reply.usage.input,
                            output=reply.usage.output,
                            cache_read=reply.usage.cache_read,
                            cache_write=reply.usage.cache_write,
                            cache_write_1h=reply.usage.cache_write_1h,
                            context_tokens=0,
                            summary=False,
                            ephemeral=True,
                            fallback=ephem_fallback,
                            request_started_at=ephem_started_at,
                            duration_ms=max(0, int((time.time() - ephem_started_at) * 1000)),
                            model=self._answering_model_name(ephem_fallback),
                        )
                    )
                text = reply.text.strip()
                if text.startswith("[NEEDS_DISK]"):
                    needs_disk = True
                    text = text[len("[NEEDS_DISK]") :].strip()
        except asyncio.CancelledError:
            cancelled = True
        except Exception as exc:  # noqa: BLE001 - reported via EphemeralAnswerEvent
            if token.is_cancelled():
                cancelled = True
            else:
                error = str(exc)
                if model_attempted:
                    error_model = self._failed_model_name(exc)
        if emitted is not None:
            emitted[0] = True
        self._emit(
            protocol.EphemeralAnswerEvent(
                session_id=self.session_id,
                ask_id=ask_id,
                answer=text,
                needs_disk=needs_disk,
                cancelled=cancelled,
                error=error,
                model_attempted=model_attempted,
                error_model=error_model,
            )
        )

    def _failed_model_name(self, exc: BaseException) -> str:
        """Resolve which configured model (primary or fallback) produced ``exc``."""
        explicit = getattr(exc, "model", None)
        if isinstance(explicit, str) and explicit:
            return explicit
        if getattr(exc, "from_fallback", False) and self.spec.model.fallback_model is not None:
            return self.spec.model.fallback_model.model
        return self.spec.model.model

    def _answering_model_name(self, fallback: bool) -> str:
        """Return the name of the configured model that answered: the primary, or the one it fell back to."""
        if fallback and self.spec.model.fallback_model is not None:
            return self.spec.model.fallback_model.model
        return self.spec.model.model

    def _force_stop(self, task: asyncio.Task[None]) -> None:
        self._abort_timer = None
        if self._run_task is task and not task.done():
            logger.warning("session %s did not stop after an abort; cancelling its run", self.session_id)
            task.cancel()

    async def close(self) -> None:
        """Stop everything this session owns and announce that it is gone."""
        if self._closing:
            return
        self._closing = True
        self._pending_redirect = None
        self._cancel_precompute()
        for ask_id in list(self._ephemeral_tasks):
            self.cancel_ephemeral(ask_id)
        # Background commands and monitors are told to stop before anything is waited for.
        # Should the caller give up half way (a runtime that has to exit within
        # a time limit), they are at least no longer running.
        self.jobs.close()
        self.monitors.close()
        task = self._run_task
        if task is not None:
            self._abort_requested = True
            self.harness.clear_queues()
            self.harness.cancel()
            if self._compacting:
                task.cancel()
            try:
                await asyncio.wait_for(asyncio.shield(task), CLOSE_GRACE_SECONDS)
            except asyncio.CancelledError:
                current = asyncio.current_task()
                if not task.cancelled() or (current is not None and current.cancelling()):
                    raise
                # The summing up was stopped before it took a step: it is
                # over, and the rest of the closing goes on.
            except asyncio.TimeoutError:
                task.cancel()
                await asyncio.gather(task, return_exceptions=True)
            except Exception:  # noqa: BLE001 - the run already reported its own failure
                pass
        if self._abort_timer is not None:
            self._abort_timer.cancel()
            self._abort_timer = None
        # Once more, for a command or monitor the run started while it was unwinding.
        self.jobs.close()
        self.monitors.close()
        await self.jobs.wait_closed()
        await self.monitors.wait_closed()
        ephemeral_tasks = [t for t, _tok in self._ephemeral_tasks.values()]
        if ephemeral_tasks:
            await asyncio.gather(*ephemeral_tasks, return_exceptions=True)
        await self._drain_task_ops()
        await asyncio.to_thread(self.context.spill.close)
        await self._recorder.close()
        await self._model.aclose()
        if self._gateway is not None:
            await self._gateway.aclose()
        self._emit(protocol.EndedEvent(session_id=self.session_id, reason="closed"))

    def _schedule_task_clear(self, epoch: int) -> None:
        if self.tasks is None:
            return
        store = self.tasks

        async def _persist() -> None:
            try:
                await asyncio.to_thread(store.persist_clear, epoch)
            except Exception:  # noqa: BLE001 - best-effort async cleanup of private task board
                logger.warning("clearing private task board %s failed", store.path, exc_info=True)

        op = asyncio.ensure_future(_persist())
        self._pending_task_ops.add(op)
        op.add_done_callback(self._pending_task_ops.discard)

    async def _drain_task_ops(self) -> None:
        while self._pending_task_ops:
            pending = list(self._pending_task_ops)
            await asyncio.gather(*pending, return_exceptions=True)

    async def flush(self) -> None:
        """Wait until everything said so far is written to the transcript."""
        await self._drain_task_ops()
        await self._recorder.flush()

    def compact(self, *, sidecar: bool = False, expires_at: float | None = None) -> None:
        """Sum the conversation up now, whatever its length; its end is told like that of a run.

        For a session nothing is at work in, a background command or monitor
        included: when ``sidecar`` is False (the default), what was said is
        replaced by a summary and the newest part of it, as before a request
        that would not fit. When ``sidecar`` is True (warm idle precompact),
        the summary is written to ``precompact.json`` without mutating
        ``transcript.jsonl`` so an early return discards it and keeps hitting
        the provider's hot prompt cache. A ``compacted`` event follows when a
        summary was made, and an ``ended`` event either way.
        """
        if self._closing:
            raise SessionError("the session is closed")
        if self.running:
            raise SessionError("a run is in progress")
        if self.jobs.running() or self.jobs.waking() or self.monitors.active_monitors() or self.monitors.waking():
            # What a background command says when it ends would come while
            # the conversation is summed up: it would reach no run, and
            # wait for whatever is said to the session next.
            raise SessionError("a background command is still running")
        self._cancel_precompute()
        self._abort_requested = False
        self._compacting = True
        self._rapid_compactions = 0
        self._compaction_breaker_tripped = False
        self._compaction_breaker_notified = False
        self._turns_since_breaker_tripped = 0
        self._breaker_overflow_compaction_used = False
        self._timer_wake_run = False
        task = asyncio.ensure_future(self._compact(sidecar=sidecar, expires_at=expires_at))
        self._run_task = task
        task.add_done_callback(self._compact_never_ran)

    def _compact_never_ran(self, task: "asyncio.Task[None]") -> None:
        """End a summing up that was stopped before it took its first step.

        A task that is cancelled before it has run never enters its own
        code: nothing in ``_compact`` gets to say that it is over. Left
        like that, the session would count as at work for good.
        """
        if self._run_task is not task:
            # It ran, and ended itself.
            return
        self._compacting = False
        self._run_task = None
        if not self._closing:
            self._emit(protocol.EndedEvent(session_id=self.session_id, reason="aborted", inputs=self._inputs, given=self._inputs))

    async def _compact(self, *, sidecar: bool = False, expires_at: float | None = None) -> None:
        reason: protocol.EndReason = "completed"
        error: str | None = None
        model_error = False
        error_model: str | None = None
        self._last_summary_model_error = False
        self._last_summary_error_model = None
        # The conversation as it stands before anything is done to it: what
        # it goes back to when the record does not take the summary.
        as_it_was: list[Any] | None = None
        before, due_before = self._compactions, self._compaction_due
        try:
            if sidecar:
                # Warm idle precompact sidecar (LOOP-28 / COMPACT-09):
                # summarize while prompt cache is warm without touching transcript.jsonl.
                rows = self.transcript.rows()
                if rows:
                    tokens_before = await self._size()
                    summary_entry_ids: list[str] = []
                    withdrawn_out: list[tuple[str, ...]] = []
                    withdrawn_token = _SUMMARY_WITHDRAWN_OUT.set(withdrawn_out)
                    try:
                        computed = await self.context.precompute(
                            rows,
                            tokens_before,
                            pinned=self._pinned(),
                            preserve_cache=self._cache_observed,
                            summary_entry_ids_out=summary_entry_ids,
                        )
                    finally:
                        _SUMMARY_WITHDRAWN_OUT.reset(withdrawn_token)
                    if computed is not None:
                        stored_summary, replaced_ids, anchor_id, tail_id, _usage, complete = computed
                        withdrawn_at_gen: tuple[str, ...] | None = withdrawn_out[-1] if withdrawn_out else None
                        stored = PrecompactSidecar(
                            source="idle",
                            model=self.spec.model.model,
                            created_at=time.time(),
                            expires_at=expires_at,
                            anchor_entry_id=anchor_id,
                            tail_entry_id=tail_id,
                            replaced_entry_ids=replaced_ids,
                            stored_summary=stored_summary,
                            tokens_before=tokens_before,
                            complete=complete,
                            withdrawn_notes=withdrawn_at_gen,
                            summary_entry_ids=tuple(summary_entry_ids) if summary_entry_ids else None,
                        )
                        await asyncio.to_thread(write_precompact, self._session_dir, stored)
                        self._precompact_sidecar = stored
                        self._emit(
                            protocol.CompactedEvent(
                                session_id=self.session_id,
                                count=self._compactions,
                                tokens_before=tokens_before,
                                staged=True,
                            )
                        )
            else:
                # As much is kept word for word as a summary before a request
                # keeps: this is not the conversation that was refused as too
                # long. Nor does anything have to go: without a whole summary
                # the conversation stays as it is. What the host said about
                # usage in a run that is over is not part of what is summed up.
                self._drop_usage_notices(include_sent=True)
                await self._clear_sidecar()
                as_it_was = self.transcript.rows()
                await self._fit(force=True, tight=False, or_drop=False)
                made = await self._summary_on_record(before, due_before, as_it_was)
                if self._compaction_due:
                    # Also when no summary was made now and one from before the
                    # session was last closed still waits for what follows it:
                    # that is done, and the host is not told of a summing up,
                    # there having been none this time.
                    await self._after_compaction(tell=made)
                await self._recorder.flush()
        except asyncio.CancelledError:
            if not (self._abort_requested or self._closing):
                self._compacting = False
                self._run_task = None
                raise
            reason = "aborted"
            if as_it_was is not None:
                settling = asyncio.ensure_future(self._summary_on_record(before, due_before, as_it_was))
                while not settling.done():
                    try:
                        await asyncio.shield(settling)
                    except asyncio.CancelledError:
                        continue
                    except Exception:  # noqa: BLE001 - told below
                        break
                if not settling.cancelled() and settling.exception() is not None:
                    logger.warning(
                        "session %s: whether the record took a summary could not be settled: %s",
                        self.session_id,
                        settling.exception(),
                    )
        except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
            reason = "aborted"
            if as_it_was is not None:
                try:
                    await self._summary_on_record(before, due_before, as_it_was)
                except Exception:  # noqa: BLE001 - best-effort settlement after quota stop
                    logger.warning("session %s: settling record after quota stop failed", self.session_id, exc_info=True)
        except Exception as exc:  # noqa: BLE001 - reported through the ended event
            logger.exception("session %s: summing the conversation up failed", self.session_id)
            reason = "error"
            error = f"{type(exc).__name__}: {exc}"
            if isinstance(exc, (ModelRequestError, RequestRefusedError, ContextOverflowError)):
                model_error = True
                error_model = self._failed_model_name(exc)
            elif self._last_summary_model_error:
                model_error = True
                error_model = self._last_summary_error_model or self.spec.model.model
        if reason != "aborted" and self._last_summary_model_error:
            model_error = True
            error_model = error_model or self._last_summary_error_model or self.spec.model.model
        self._last_summary_model_error = False
        self._last_summary_error_model = None
        self._compacting = False
        self._abort_requested = False
        self._run_task = None
        self._emit(
            protocol.EndedEvent(
                session_id=self.session_id,
                reason=reason,
                error=error,
                model_error=model_error,
                error_model=error_model,
                inputs=self._inputs,
                given=self._inputs,
            )
        )

    async def _summary_on_record(self, before: int, due_before: bool, as_it_was: list[Any]) -> bool:
        """Wait for what was said to be written, and return whether a summary was made since ``before`` and is on the record.

        One the record did not take (the disk refused it, after the
        retries) is undone: the conversation goes back to ``as_it_was``,
        which is what the record has. Left with the summary, a later
        one would stand for it and not for what it had replaced, and a
        session opened from the record would be handed that later
        summary and the old replies both. Nor is it counted, here, in
        the snapshot or with the gateway, or told to the host.
        """
        await self._recorder.flush()
        if self._compactions <= before:
            return False
        if not self._recorder.gave_up_on(self._compaction_entry_id):
            return True
        self.transcript.rewrite(as_it_was)
        self.context.invalidate()
        self._compactions, self._compaction_due = before, due_before
        if self._device_fold_at > before:
            self._device_fold_at = 0
        if self._gateway is not None:
            # Nor is the gateway to take what it handed over before (a
            # group of tools and how they are used) for gone: the
            # conversation that is back holds it.
            self._gateway.compactions = before
        return False

    # ------------------------------------------------------------------
    # Runs
    # ------------------------------------------------------------------

    def _drop_usage_notices(self, *, include_sent: bool = False) -> None:
        """Drop unsent trailing usage notices without mutating already-sent prompt cache prefixes.

        When ``include_sent`` is True (before full compaction, which rewrites the
        prefix anyway), all ``notice:usage`` rows are dropped so wrap-up notices
        never enter compacted summaries. When ``include_sent`` is False (starting
        a new run on an existing prefix), already-sent ``notice:usage`` rows
        preceding the last assistant message are preserved to keep provider prompt
        caches intact, and ``_pending_budget_resumed`` is armed so the new run
        appends a short resumed notice if additional budget is granted (LOOP-04).
        """
        rows = self.transcript.rows()
        if include_sent:
            kept = [
                row
                for row in rows
                if not (isinstance(row.message, CustomMessage) and row.message.custom_type == "notice:usage")
            ]
            if len(kept) != len(rows):
                self.transcript.rewrite(kept)
                self.context.invalidate()
            self._pending_budget_resumed = False
            return

        last_assistant_idx = next(
            (idx for idx in range(len(rows) - 1, -1, -1) if isinstance(rows[idx].message, AssistantMessage)),
            -1,
        )
        kept = []
        last_sent_usage_idx = -1
        last_resumed_idx = -1
        for idx, row in enumerate(rows):
            if isinstance(row.message, CustomMessage) and row.message.custom_type == "notice:usage":
                if idx > last_assistant_idx:
                    # Unsent trailing notice: safe to strip without touching cached prefix.
                    continue
                last_sent_usage_idx = len(kept)
            elif isinstance(row.message, CustomMessage) and row.message.custom_type == "notice:usage_resumed":
                last_resumed_idx = len(kept)
            kept.append(row)
        if len(kept) != len(rows):
            self.transcript.rewrite(kept)
            self.context.invalidate()
        self._pending_budget_resumed = last_sent_usage_idx > last_resumed_idx

    def _begin_run(self, message: AgentMessage, goal_round: GoalRound | None = None) -> None:
        self._drop_usage_notices(include_sent=False)
        self._abort_requested = False
        self._abort_keep_queue = False
        self._last_error_kind = None
        self._run_task = asyncio.ensure_future(self._run(message, goal_round))

    async def _run(self, message: AgentMessage, goal_round: GoalRound | None) -> None:
        reason: protocol.EndReason = "completed"
        error: str | None = None
        error_kind: ErrorKind | None = None
        model_error = False
        error_model: str | None = None
        self._last_assistant = None
        # Model requests made since something from outside set this off: the
        # text or notice the run began with, or a notice that came in as it
        # was ending. The limit on them (``RuntimeLimits.max_turns``) holds
        # for all the rounds of a goal that follow: counted for each round
        # alone, a goal would multiply the limit by its rounds.
        requests = 0
        subagent_empty_retried = False
        async def _refresh_tasks() -> None:
            if self.tasks is not None and await asyncio.to_thread(self.tasks.refresh_if_changed):
                self._tasks_externally_changed = True

        try:
            await _refresh_tasks()
            stream: AsyncIterator[AgentEvent] | None
            if self._abort_requested:
                # abort() came before this task first ran or while refreshing the
                # task board. The harness had no cancellation token yet, so there
                # was nothing to cancel: the run must not start at all.
                reason = "aborted"
                stream = None
            else:
                stream = self.harness.prompt_message(message)
            while stream is not None:
                self._human_in_run = False
                self._timer_wake_run = False
                self._goal_round = goal_round
                self._round_tool_calls = 0
                self._round_tool_errors = 0
                self._round_error_sigs = []
                # Stated before the text that starts this stretch of work, so that
                # text stays the last thing the model reads.
                self._context_due = True
                self._inject_runtime_context()
                async for event in stream:
                    if isinstance(event, TurnEndEvent):
                        requests += 1
                last = self._last_assistant
                if self._abort_requested or (last is not None and last.stop_reason == "aborted"):
                    reason = "aborted"
                    break
                if last is not None and last.stop_reason == "error":
                    reason = "error"
                    model_error = True
                    error_model = last.model or self.spec.model.model
                    error = last.error_message
                    error_kind = (
                        self._last_error_kind
                        or (classify_model_error(error) if error else "unknown")
                    )
                    break
                await self._recorder.flush()
                await _refresh_tasks()
                if self._abort_requested:
                    # Aborted during the flush or task refresh, between two
                    # stretches of work: again there was no token to cancel.
                    reason = "aborted"
                    break
                if self.harness.has_queued_messages():
                    # A notice arrived while the run was ending: keep going.
                    # It came from outside, as what begins a run does, and
                    # has the limit to itself as a run has: it would have
                    # begun one had it come a moment later. Held to what is
                    # left, a notice that comes in as the last request
                    # allowed is answered would get no request at all, and
                    # the answer that was written would end as an error.
                    requests = 0
                    stream = self.harness.continue_()
                    continue
                goal_eval_note: str | None = None
                active_goal = self.goals.current
                if (
                    goal_round is not None
                    and active_goal is not None
                    and active_goal.phase == "active"
                    and active_goal.activation == "armed"
                ):
                    all_errored = self._round_tool_calls > 0 and self._round_tool_errors == self._round_tool_calls
                    err_sig = ";".join(sorted(set(self._round_error_sigs))) if all_errored else ""
                    no_progress = self._goal_no_progress.observe_round(
                        tool_calls_count=self._round_tool_calls,
                        all_tools_errored=all_errored,
                        error_signature=err_sig,
                    )
                    # Let max_goal_rounds take precedence when the round limit is already exhausted.
                    if no_progress and active_goal.rounds_started < active_goal.max_goal_rounds:
                        reason_detail = (
                            "no tool calls across consecutive continuation rounds"
                            if self._goal_no_progress.last_reason == "empty_rounds"
                            else "every tool call failed across consecutive continuation rounds"
                        )
                        self.goals.block(
                            active_goal,
                            "no-progress",
                            f"no progress across consecutive continuation rounds ({reason_detail})",
                        )
                    elif self._round_tool_calls == 0:
                        self._goal_idle_wrapup_rounds += 1
                        if (
                            self._goal_idle_wrapup_rounds >= 2
                            and active_goal.rounds_started < active_goal.max_goal_rounds
                            and "goal_evaluate" in self._host.capabilities
                            and self._tool_context is not None
                        ):
                            self._goal_idle_wrapup_rounds = 0
                            goal_eval_note = await evaluate_goal_stop(
                                self._tool_context,
                                active_goal,
                                proposed_action="wrap_up",
                                proposed_reason=last.text.strip()[:300] if last is not None else "",
                            )
                    else:
                        self._goal_idle_wrapup_rounds = 0
                if self._abort_requested:
                    # Aborted while awaiting the independent stop evaluator: do
                    # not start another continuation round.
                    reason = "aborted"
                    break
                following = next_goal_round(self.goals)
                if following is None:
                    # MULTI-02: if a subagent finishes with an empty final message
                    # (and did not end via a terminal report tool), nudge once so
                    # the parent does not receive "(it handed back nothing)".
                    if (
                        not self.spec.top_level
                        and self.spec.prompt_profile != "dialogue"
                        and not subagent_empty_retried
                        and (self.spec.limits.max_turns is None or requests < self.spec.limits.max_turns)
                        and last is not None
                        and last.stop_reason == "stop"
                        and not last.text.strip()
                        and not last.tool_calls
                    ):
                        subagent_empty_retried = True
                        stream = self.harness.prompt_message(
                            CustomMessage(
                                custom_type="notice:subagent_empty_finish",
                                content=(
                                    "Your run is ending with an empty final response. Write a concise final "
                                    "summary of your findings, changes, and verification for the lead agent now."
                                ),
                                display=False,
                            ),
                            turns_taken=requests,
                        )
                        continue
                    if self.harness.has_queued_messages():
                        # Given while the goal was looked at: read before the run ends (as above). From here to
                        # where that is told nothing is awaited: a run that ends well leaves nothing unread.
                        requests = 0
                        stream = self.harness.continue_()
                        continue
                    break
                prompt, goal_round = following
                if goal_eval_note:
                    prompt = f"{prompt}\n\n{goal_eval_note}"
                stream = self.harness.prompt_message(
                    CustomMessage(custom_type="notice:goal_round", content=prompt, display=False),
                    turns_taken=requests,
                )
        except asyncio.CancelledError:
            if not (self._abort_requested or self._closing):
                self._run_task = None
                raise
            reason = "aborted"
        except (_SummaryQuotaStopped, _SummaryQuotaSkipped):
            reason = "aborted"
        except Exception as exc:  # noqa: BLE001 - reported through the ended event
            logger.exception("session %s: the run failed", self.session_id)
            reason = "error"
            error = f"{type(exc).__name__}: {exc}"
            error_kind = classify_model_error(exc)
            if isinstance(exc, (ModelRequestError, RequestRefusedError, ContextOverflowError)):
                model_error = True
                error_model = self._failed_model_name(exc)

        if self._abort_timer is not None:
            self._abort_timer.cancel()
            self._abort_timer = None
        if reason != "completed":
            self.goals.disarm()
            await self._recorder.flush()
        if reason == "aborted" and not self._abort_keep_queue:
            self.harness.clear_queues()
            self.monitors.pending_notices = [n for n in self.monitors.pending_notices if n.admitted]
            # What was given and never got into the conversation went with
            # the queues: it is not kept to be looked for.
            self._given.clear()
            self._not_human.clear()
        elif reason == "error" and self._pending_redirect is None:
            # What was given and the run did not get to goes with it, as a driver has it
            # (``AcpRuntime._run``): whoever gave it is not told that it was taken, and says it again.
            # Left here, it would come up behind what is said next. (Redirected meanwhile, it goes on with
            # that, and with what waits here, as any run that is stopped for it.)
            for _number, message, _serial in self._given:
                self.harness.remove_queued(message)
                self._not_human = [other for other in self._not_human if other is not message]
            self._given.clear()
        self._goal_round = None
        self._human_in_run = False
        self._timer_wake_run = False
        self._abort_requested = False
        self._run_task = None
        last = self._last_assistant
        # LOOP-16: capture pending redirect before emitting EndedEvent so the
        # host knows unambiguously whether this end hands off to a redirect turn.
        pending_redirect, self._pending_redirect = self._pending_redirect, None
        will_redirect = pending_redirect is not None and not self._closing
        self._emit(
            protocol.EndedEvent(
                session_id=self.session_id,
                reason=reason,
                stop_reason=last.stop_reason if last is not None else None,
                text=last.text if last is not None else "",
                error=error,
                error_kind=error_kind,
                # (Not the text that takes the place of this run, nor what was given after that.)
                inputs=pending_redirect[2] - 1 if will_redirect and pending_redirect is not None else self._inputs,
                given=self._inputs,
                jobs=len(self.jobs.running()) + len(self.monitors.active_monitors()),
                waking_jobs=len(self.jobs.waking()) + len(self.monitors.waking()),
                redirected=will_redirect,
                model_error=model_error,
                error_model=error_model,
            )
        )
        if will_redirect and pending_redirect is not None:
            r_text, r_human, r_number = pending_redirect
            self._begin_run(self._give(r_text, r_human, number=r_number))
