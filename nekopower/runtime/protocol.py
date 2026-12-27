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

"""Wire format of the built-in runtime: session spec, commands and events.

Everything here is plain JSON once dumped, so the same messages serve the
in-process runtime and the subprocess shell.

Commands (``type`` field):

* ``start``      - create a session from a ``TaskAgentSpec``.
* ``prompt``     - hand the session work. Rejected while a run is in progress.
  ``opening`` marks the text that opens a commission (a session takes
  several, one after the other): a summary of the conversation leaves the
  text that opened the commission under way as it is, word for word.
* ``steer``      - deliver text before the next model request of the current
  run; on an idle session it starts a run.
* ``follow_up``  - deliver text once the current run has nothing left to do; on
  an idle session it starts a run.
* ``abort``      - stop the current run. Queued steer / follow-up text is dropped.
* ``close``      - stop the run, kill the session's background jobs and forget
  the session.
* ``fork``       - make the record of a new session from that of another, by
  copying what was said in it up to one entry (``fork.py``). The new session
  is not opened: a ``start`` for it then goes on from the copy, with the
  system prompt and the tool definitions the other was opened with.
* ``compact``    - sum the conversation of an idle session up now, whatever
  its length. Rejected while a run is in progress.

Events (``type`` field). Every session event carries ``session_id`` and a
per-session ``seq`` that increases by one:

* ``started``     - the session exists; ``tools`` lists what the model is offered.
* ``text``        - an increment of assistant text.
* ``thinking``    - an increment of what the model thought before it answered,
  where the model says it. For whoever shows what the session does: it goes
  into nothing a model is given.
* ``plan``        - the whole of the session's plan, as it stands now (a
  runtime that keeps one of its own says it so).
* ``notice``      - something a runtime says of itself that is worth showing
  (its mode changed, it started helpers of its own): a ``code`` a page has
  words for, and what it said.
* ``retrying``    - a request to its service did not go through, and it tries
  again by itself: how it stands until the next thing it does. Said once for tries that follow
  one another with nothing between them.
* ``tool_start`` / ``tool_update`` / ``tool_end`` - one tool call; updates
  arrive while the tool is still running.
* ``report``      - a structured report made through the ``report`` tool.
* ``usage``       - token usage of one model request and the context size.
  ``summary`` marks the request that summed the conversation up, which is
  none of the run's own.
* ``forked``      - the record of a new session was made from another's
  (``fork``); ``upto`` is the entry of the other the copy ends with.
* ``model_capability`` - something the session learned about its model: the
  provider refused a request for the pictures in it, so the session goes on
  without pictures (once per session at most); or it refused a request as
  too long and stated a context window smaller than the one the session
  was started with, which the session is managed for from then on.
* ``model_fallback`` - the session fell back once to its configured secondary
  model after primary pre-output retries exhausted on 429/529/5xx.
* ``compacted``   - the conversation was summed up. The session's system
  prompt and tool definitions were put together anew after it.
* ``taken``       - one of the texts the session was given (``prompt``,
  ``steer``, ``follow_up``) is in its conversation for good: where the
  session keeps a record of its own, the text is written to it, so that a
  session opened again finds it. ``inputs`` says which, counted from 1 in
  the order they were given. A text that was given and is dropped before
  that (an ``abort``, a ``close``, a record that could not be written) is
  never told of: a driver that needs to know whether what it sent stays
  in the conversation waits for this, not for the next thing the session
  puts out. It says that much and no more: not that a model request was
  made with the text (a run that comes to its limit of requests as it
  takes the text ends without one), only that the text is there for the
  next request the session makes.
* ``ended``       - a run finished and the session is idle (``completed``,
  ``aborted``, ``error``), or the session is gone (``closed``). A finished
  run states ``inputs``: how many texts (``prompt``, ``steer``,
  ``follow_up``) the session had taken by then. A driver that has sent more
  knows that a later run is under way.
* ``error``       - a command was rejected.

The subprocess shell adds messages of its own: ``host_request`` (the runtime
asks the host to run a callback; answered by a ``host_response`` command), and
the process-level ``runtime_ready``, ``runtime_idle`` and ``runtime_exit``,
which carry no ``session_id``. ``runtime_idle`` is the process asking to exit;
the shell answers it itself and does not pass it on.
"""

from __future__ import annotations

import base64
import binascii
from collections.abc import Callable, Sequence
from typing import Annotated, Any, Literal, Union

from pydantic import AliasChoices, BaseModel, ConfigDict, Field, TypeAdapter, field_validator, model_validator

SESSION_ID_PATTERN = r"^[A-Za-z0-9][A-Za-z0-9_.-]{0,63}$"

# Receives every event as a JSON-ready dict.
EventSink = Callable[[dict[str, Any]], None]

PromptProfile = Literal["task", "dialogue"]
PromptImageMimeType = Literal["image/png", "image/jpeg", "image/webp", "image/gif"]
PROMPT_IMAGE_MAX_COUNT = 4
# Matches ``nekopower.runtime.tools.image.NORMALIZED_MAX_BYTES`` (4 MiB raw bytes).
PROMPT_IMAGE_MAX_BYTES = 4 * 1024 * 1024
PROMPT_IMAGE_MAX_BASE64_CHARS = ((PROMPT_IMAGE_MAX_BYTES + 2) // 3) * 4
PROMPT_IMAGE_ALLOWED_MIME_TYPES: frozenset[str] = frozenset(
    {"image/png", "image/jpeg", "image/webp", "image/gif"}
)

ReportStatus = Literal["progress", "waiting", "ready", "blocked", "failed"]
ReportDelivery = Literal["proactive", "passive", "silent"]
EndReason = Literal["completed", "aborted", "error", "closed"]
ErrorKind = Literal[
    "rate_limit",
    "auth",
    "billing",
    "invalid_request",
    "server_error",
    "max_output_tokens",
    "empty_completion",
    "context_overflow",
    "unknown",
]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# ---------------------------------------------------------------------------
# Session spec
# ---------------------------------------------------------------------------


# The smallest window a session is managed for (the host's setting of the
# same is ``TASK_AGENT_CONTEXT_WINDOW_MIN``; a test keeps the two equal).
MIN_CONTEXT_WINDOW = 4_000


class ModelConfig(_Strict):
    """Model endpoint of one session. ``http://`` endpoints are allowed."""

    model: str = Field(min_length=1)
    base_url: str | None = None
    # Travels inside the start command only; never read from argv or the environment.
    api_key: str | None = Field(default=None, repr=False)
    provider_type: str | None = None
    # Request dialect of the slot (config.providers.normalize_api_dialect): the
    # chosen provider key, or a custom slot's protocol; provider-specific request
    # shaping is looked up by it. Left out of the start command when unset.
    api_protocol: str | None = Field(default=None, exclude_if=lambda value: value is None)
    context_window: int = Field(default=128_000, ge=MIN_CONTEXT_WINDOW)
    # The length of the conversation from which it is summed up, for the
    # window above; None for the runtime's own part of the window. A window
    # the session comes to be managed for later keeps the same part.
    compact_at: int | None = Field(default=None, ge=1_000)
    max_output_tokens: int = Field(default=8_192, ge=256)
    request_timeout_seconds: float = Field(default=180.0, gt=0)
    max_retries: int = Field(default=1, ge=0)
    supports_images: bool = False
    # ``extra_body`` given: sent as is. Otherwise ``auto_extra_body`` decides
    # between the provider default registered in config.providers and none.
    extra_body: dict[str, Any] | None = None
    auto_extra_body: bool = True
    # Opt-in single-hop fallback model used after primary pre-output retries
    # exhaust on 429/529/5xx (LOOP-13). Default OFF (None).
    fallback_model: ModelConfig | None = Field(default=None, exclude_if=lambda value: value is None)

    @model_validator(mode="after")
    def _forbid_nested_fallback(self) -> "ModelConfig":
        if self.fallback_model is not None and self.fallback_model.fallback_model is not None:
            raise ValueError("fallback_model cannot chain to another fallback_model")
        return self


ModelConfig.model_rebuild()


class GoalSpec(_Strict):
    """A goal the session starts with; see the goal tools."""

    objective: str = Field(min_length=1)
    max_rounds: int | None = Field(default=None, ge=1)


class RuntimeLimits(_Strict):
    # Model requests in one run; None leaves it unbounded.
    max_turns: int | None = Field(default=None, ge=1)
    command_timeout_ms: int = Field(default=120_000, ge=1)
    command_max_timeout_ms: int = Field(default=600_000, ge=1)
    # Rounds a goal gets when neither the spec nor the model names a number,
    # and the most the model may ask for.
    goal_default_rounds: int = Field(default=20, ge=1)
    goal_max_rounds: int = Field(default=100, ge=1)


class GatewaySpec(_Strict):
    """Where a session reaches the host's capability gateway (an MCP service)."""

    # Endpoint on the loopback address, e.g. "http://127.0.0.1:50123/mcp".
    url: str = Field(min_length=1)
    # Issued by the host for this one session; sent as a bearer token.
    token: str = Field(min_length=1, repr=False)
    # The host and its same-version Python child share this optional start
    # hint. Neither runtime sends it to its model or grants access with it.
    opening_browser_context: bool | None = Field(default=None, exclude_if=lambda value: value is None)


class TaskAgentSpec(_Strict):
    """Everything needed to create one task agent session."""

    session_id: str = Field(pattern=SESSION_ID_PATTERN)
    # Directory the tools resolve relative paths against.
    workdir: str = Field(min_length=1)
    # Directory owned by this session: the JSONL transcript and spilled tool
    # output are written below it. Chosen by the caller.
    session_dir: str = Field(min_length=1)
    model: ModelConfig
    # Host-supplied text appended to the built-in system prompt.
    instructions: str | None = None
    # True when ``instructions`` was encoded by the host with
    # ``SYSTEM_PROMPT_DYNAMIC_BOUNDARY`` separating static/dynamic regions.
    instructions_encoded: bool = False
    # A host maintenance opening reuses the saved prompt until the next commission.
    idle_compaction: bool = False
    # A fresh snapshot without the workspace brief should be retried on the next opening.
    workspace_brief_unavailable: bool = False
    # Token count of the host-injected workspace brief portion of ``instructions``
    # (0 when no workspace brief was injected; used by diagnostic /context breakdown).
    space_brief_tokens: int = 0
    # What the head of the session's requests is for, by a name of the host's
    # (the session's preset): the system prompt and the tool definitions kept
    # with a session that were put together for another are put together anew
    # as it is opened. Empty says nothing, and what is kept is used as it is.
    head_of: str = ""
    # False for a task agent started by another task agent: such a session cannot
    # manage goals on the strength of the messages it receives.
    top_level: bool = True
    goal: GoalSpec | None = None
    limits: RuntimeLimits = Field(default_factory=RuntimeLimits)
    # Tools withheld from this session's model, e.g. ["subagent"] for a task agent
    # that may not start further task agents.
    disabled_tools: list[str] = Field(default_factory=list)
    # Tool name -> how many of its most recent image results stay in context.
    image_retention: dict[str, int] = Field(default_factory=dict)
    # Tool name -> hysteresis high-water mark before batch-evicting older images
    # down to ``image_retention`` (preserving prompt KV caches between evictions).
    image_evict_at: dict[str, int] = Field(default_factory=dict)
    # Tool name -> pool. Tools of one pool are counted together: the pool as a
    # whole keeps that many image results (the largest number among its tools).
    image_pools: dict[str, str] = Field(default_factory=dict)
    # The host's capability gateway. Its tools are offered next to the
    # built-in ones; without it the session has the built-in tools only.
    gateway: GatewaySpec | None = None
    # Optional shared task DAG board path (e.g. shared across a leader's team).
    task_board_path: str | None = None
    # Optional member identity on a shared task board (enforces owner scoping).
    task_owner: str | None = None
    # System prompt profile: "task" (default coding/execution identity) or
    # "dialogue" (lightweight conversational/messenger identity).
    prompt_profile: PromptProfile = "task"
    # Optional absolute path to the host's task-agent space root so the runtime
    # can project withdrawn space notes even before the first compaction.
    space_root: str | None = Field(default=None, exclude_if=lambda value: value is None)
    # True when prompt caching has already been observed for the session's model
    # (allows cache-preserving context management from the first resumed turn).
    cache_supported: bool = Field(default=False, exclude_if=lambda value: not value)
    # Which of the accounts registered for its runtime the session works with
    # (``own``: the sign-in the user had there already); empty for a runtime that is given none.
    account: str = Field(default="", exclude_if=lambda value: not value)
    # The agent's own id of a session the user began in its program, which this one goes on in
    # (design ``08``): that session is taken up, or the start fails. No other is begun in its
    # place, and nothing is said in it that the user did not say.
    resume_only: str = Field(default="", exclude_if=lambda value: not value)
    # The partners the session may ask in with a tool of the host's
    # (``hand_to_partner``), by their runtimes; empty for a session that has
    # none, or that reaches them through the gateway.
    partners: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    # The commission the session is started for. A runtime that keeps something of a commission
    # with the session tells by it whose that is: one that is taken up again may be opened once
    # more (``opening``), where nothing of what was said is there. No model is told of it.
    commission_id: str = Field(default="", exclude_if=lambda value: not value)


# ---------------------------------------------------------------------------
# Commands
# ---------------------------------------------------------------------------


class PromptImage(_Strict):
    """One bounded inbound image attached to a ``prompt`` command.

    Mirrors ``nekopower.runtime.loop.messages.ImageContent`` (``data`` +
    ``mime_type``) with strict wire validation on MIME type, base64 encoding,
    and decoded byte length.
    """

    type: Literal["image"] = "image"
    data: str = Field(min_length=1, max_length=PROMPT_IMAGE_MAX_BASE64_CHARS)
    mime_type: PromptImageMimeType = Field(
        validation_alias=AliasChoices("mime_type", "mimeType"),
    )

    @model_validator(mode="before")
    @classmethod
    def _coerce_input(cls, value: object) -> object:
        from nekopower.runtime.loop.messages import ImageContent

        if isinstance(value, ImageContent):
            return {
                "type": value.type,
                "data": value.data,
                "mime_type": value.mime_type.strip().lower(),
            }
        if isinstance(value, dict):
            updated = dict(value)
            for key in ("mime_type", "mimeType"):
                raw_mime = updated.get(key)
                if isinstance(raw_mime, str):
                    updated[key] = raw_mime.strip().lower()
            return updated
        return value

    @field_validator("data")
    @classmethod
    def _validate_base64(cls, value: str) -> str:
        if not value.isascii():
            raise ValueError("image data must be ASCII base64")
        if value.lower().startswith("data:"):
            raise ValueError("image data must be raw base64 without a data URI prefix")
        try:
            decoded = base64.b64decode(value, validate=True)
        except (binascii.Error, ValueError) as exc:
            raise ValueError("image data must be valid base64") from exc
        if not decoded:
            raise ValueError("image data decodes to empty bytes")
        if len(decoded) > PROMPT_IMAGE_MAX_BYTES:
            raise ValueError(
                f"image exceeds maximum decoded size of {PROMPT_IMAGE_MAX_BYTES} bytes"
            )
        return value

    def decoded_size(self) -> int:
        """Return the exact decoded byte length of ``self.data``."""
        padding = 2 if self.data.endswith("==") else 1 if self.data.endswith("=") else 0
        return max(0, (len(self.data) // 4) * 3 - padding)

    def to_image_content(self) -> Any:
        """Convert to the loop's canonical ``ImageContent`` block."""
        from nekopower.runtime.loop.messages import ImageContent

        return ImageContent(data=self.data, mime_type=self.mime_type)


_PROMPT_IMAGES_ADAPTER: TypeAdapter[tuple[PromptImage, ...]] = TypeAdapter(
    Annotated[tuple[PromptImage, ...], Field(max_length=PROMPT_IMAGE_MAX_COUNT)]
)


def validate_prompt_images(images: Sequence[Any] | None) -> tuple[PromptImage, ...]:
    """Validate and normalize a bounded sequence of inbound prompt images."""
    if not images:
        return ()
    return _PROMPT_IMAGES_ADAPTER.validate_python(tuple(images))


class StartCommand(_Strict):
    type: Literal["start"] = "start"
    spec: TaskAgentSpec


class PromptCommand(_Strict):
    type: Literal["prompt"] = "prompt"
    session_id: str
    text: str = Field(min_length=1)
    # True for the text that opens a commission: what the session works on
    # from here. A summary of the conversation leaves it as it is.
    opening: bool = False
    # False for text no person wrote for this session: what another session
    # sent it, or what the host tells it of a time that has come. It stands
    # in the conversation like any text, and entitles the run to nothing
    # that only the user's own words entitle it to.
    human: bool = True
    # A number of the sender's own for this text, or None. Said again by
    # the ``error`` event of a text that is refused: texts are sent without
    # waiting for the one before, so "the last one sent" need not be the
    # one a refusal is about.
    serial: int | None = None
    # Optional bounded inbound images attached to this user prompt.
    images: tuple[PromptImage, ...] = Field(
        default=(),
        max_length=PROMPT_IMAGE_MAX_COUNT,
        exclude_if=lambda value: not value,
    )


class SteerCommand(_Strict):
    type: Literal["steer"] = "steer"
    session_id: str
    text: str = Field(min_length=1)
    # See ``PromptCommand.human``.
    human: bool = True
    # See ``PromptCommand.serial``.
    serial: int | None = None


class FollowUpCommand(_Strict):
    type: Literal["follow_up"] = "follow_up"
    session_id: str
    text: str = Field(min_length=1)
    # See ``PromptCommand.human``.
    human: bool = True
    # See ``PromptCommand.serial``.
    serial: int | None = None


class AbortCommand(_Strict):
    type: Literal["abort"] = "abort"
    session_id: str
    # Keep queued steer/follow-up messages when soft-interrupting.
    keep_queue: bool = False
    # Leave background jobs and monitors running when interrupting only the foreground turn.
    spare_background_jobs: bool = False


class RedirectCommand(_Strict):
    """Soft-interrupt the active run and immediately continue in the same hot session."""

    type: Literal["redirect"] = "redirect"
    session_id: str
    text: str = Field(min_length=1)
    human: bool = True
    serial: int | None = None
    spare_background_jobs: bool = True


class WithdrawCommand(_Strict):
    """Take back a text the session was given and has not come to yet; a ``withdrawn`` event says whether it was."""

    type: Literal["withdraw"] = "withdraw"
    session_id: str
    # The number it was sent under (``PromptCommand.serial``).
    serial: int


class AskEphemeralCommand(_Strict):
    """Run a zero-tool, non-persisted one-shot side question reusing the live prefix."""

    type: Literal["ask_ephemeral"] = "ask_ephemeral"
    session_id: str
    ask_id: str = Field(min_length=1)
    question: str = Field(min_length=1)


class CancelEphemeralCommand(_Strict):
    """Cancel an in-flight ephemeral side question without affecting the main run."""

    type: Literal["cancel_ephemeral"] = "cancel_ephemeral"
    session_id: str
    ask_id: str = Field(min_length=1)


class CloseCommand(_Strict):
    type: Literal["close"] = "close"
    session_id: str


class ForkCommand(_Strict):
    """Make the record of a new session from that of another; see ``nekopower.runtime.fork``.

    The copy is made of the other's record as it is on the disk. What a
    session that is open said and could not write there (the disk
    refused it, after the retries) is not part of the record: a
    session opened from it later does not have it, and neither does
    the copy. That is not an error of the copying.
    """

    type: Literal["fork"] = "fork"
    # The session that is made. It must have no record yet.
    session_id: str = Field(pattern=SESSION_ID_PATTERN)
    # Where its record is to be kept (``TaskAgentSpec.session_dir`` of its start).
    session_dir: str = Field(min_length=1)
    # The session that is copied, and where its record is kept. One that is
    # open in this runtime has what it said so far written out first.
    source_session_id: str
    source_dir: str = Field(min_length=1)
    # The entry of the other's record the copy is to end with; None for all
    # of it. The copy ends at the last place at or before it where no tool
    # call is left without its result.
    upto: str | None = None
    # When set, keep an in-flight parent assistant turn containing this tool
    # call id and synthesize placeholder tool results for unpaired sibling calls
    # so the forked child shares the parent's exact prompt-cache prefix.
    pending_tool_call_id: str | None = None


class CompactCommand(_Strict):
    type: Literal["compact"] = "compact"
    session_id: str
    # Write a precomputed sidecar (precompact.json) without mutating transcript.jsonl.
    sidecar: bool = False
    # Wall-clock timestamp when the provider cache for this warm sidecar expires.
    expires_at: float | None = None


class HostResponseCommand(_Strict):
    """Answer to a ``host_request`` event (subprocess shell only)."""

    type: Literal["host_response"] = "host_response"
    request_id: str
    ok: bool
    result: dict[str, Any] | None = None
    error: str | None = None


class ShutdownCommand(_Strict):
    """Close every session and exit the runtime process (subprocess shell only)."""

    type: Literal["shutdown"] = "shutdown"
    # Reported back in ``runtime_exit``. ``idle`` answers a ``runtime_idle``.
    reason: Literal["shutdown", "idle"] = "shutdown"


Command = Annotated[
    Union[
        StartCommand,
        PromptCommand,
        SteerCommand,
        FollowUpCommand,
        AbortCommand,
        RedirectCommand,
        WithdrawCommand,
        AskEphemeralCommand,
        CancelEphemeralCommand,
        CloseCommand,
        ForkCommand,
        CompactCommand,
        HostResponseCommand,
        ShutdownCommand,
    ],
    Field(discriminator="type"),
]

_COMMAND_ADAPTER: TypeAdapter[Command] = TypeAdapter(Command)


def parse_command(payload: object) -> Command:
    """Validate one decoded command; raises ``pydantic.ValidationError``."""
    return _COMMAND_ADAPTER.validate_python(payload)


# ---------------------------------------------------------------------------
# Events
# ---------------------------------------------------------------------------


class _SessionEvent(_Strict):
    session_id: str
    seq: int = 0


class StartedEvent(_SessionEvent):
    type: Literal["started"] = "started"
    # True when the transcript already existed and the session continues it.
    resumed: bool = False
    tools: list[str] = Field(default_factory=list)


class TextEvent(_SessionEvent):
    type: Literal["text"] = "text"
    delta: str


class ThinkingEvent(_SessionEvent):
    type: Literal["thinking"] = "thinking"
    delta: str
    # A new thought begins here (a part of its own, or the same request tried again): what came
    # before is not continued. Sent with no ``delta`` as the thinking begins; optional.
    begins: bool = False


# The kinds of tool call a page tells apart (``nekopower.host.journal.kinds.TOOL_KINDS``).
ToolKind = Literal["read", "search", "edit", "write", "shell", "web", "plugin", "agent", "ask", "todo", "other"]


def _absent(value: Any) -> bool:
    return value is None


class ToolLocation(_Strict):
    path: str
    line: int | None = None


class ToolStartEvent(_SessionEvent):
    type: Literal["tool_start"] = "tool_start"
    tool_call_id: str
    tool_name: str
    args: dict[str, Any] = Field(default_factory=dict)
    # What kind of call it is, where the runtime says (the host goes by the name of the tool
    # otherwise), a line for a person to read, and where in which files it works. Left out of
    # what is dumped where not given: the built-in runtime gives none of them.
    tool_kind: ToolKind | None = Field(default=None, exclude_if=_absent)
    title: str | None = Field(default=None, exclude_if=_absent)
    locations: list[ToolLocation] | None = Field(default=None, exclude_if=_absent)


class ToolUpdateEvent(_SessionEvent):
    type: Literal["tool_update"] = "tool_update"
    tool_call_id: str
    tool_name: str
    text: str


class FileChange(_Strict):
    path: str
    status: Literal["added", "modified", "deleted", "renamed"] = "modified"
    added: int | None = None
    deleted: int | None = None
    # A unified diff; None where none is known.
    patch: str | None = None


class ToolEndEvent(_SessionEvent):
    type: Literal["tool_end"] = "tool_end"
    tool_call_id: str
    tool_name: str
    is_error: bool
    # The text the model receives for this call.
    text: str
    # Where the runtime says: the files the call changed, the exit code of a command, and
    # whether it was not let to run (its approval was refused). Left out of what is dumped
    # where not given.
    files: list[FileChange] | None = Field(default=None, exclude_if=_absent)
    exit_code: int | None = Field(default=None, exclude_if=_absent)
    denied: bool = Field(default=False, exclude_if=lambda value: not value)


class ReportEvent(_SessionEvent):
    type: Literal["report"] = "report"
    status: ReportStatus
    summary: str
    details: str | None = None
    delivery: ReportDelivery | None = None
    artifacts: list[str] | None = None
    create_pr: bool = False
    # Of a ``progress``: the session said it is done, and more waits for it. What it
    # asked the user before that needs no answer any more.
    done_so_far: bool = Field(default=False, exclude_if=lambda value: not value)
    # Up to which of the texts the session was given it knew of as it reported this. One with a higher
    # number it has not looked at: a session that says it is done is not through with that. None says nothing.
    given: int | None = Field(default=None, exclude_if=lambda value: value is None)


class UsageEvent(_SessionEvent):
    type: Literal["usage"] = "usage"
    input: int = 0
    output: int = 0
    cache_read: int = 0
    cache_write: int = 0
    cache_write_1h: int | None = None
    reasoning: int | None = None
    total_tokens: int = 0
    # Size of the conversation as of this request, and the model's window.
    context_tokens: int = 0
    context_window: int = 0
    # True for the request that summed the conversation up: it is counted
    # with what the session used, and says nothing of how long the
    # conversation is (``context_tokens`` is 0).
    summary: bool = False
    # True for zero-tool ephemeral side-question requests (LOOP-19/20): counted
    # in the ledger and metered upfront without consuming main-run wind-up turns.
    ephemeral: bool = False
    # True when this turn was answered by the opt-in fallback model (LOOP-13):
    # counted for billing/quota, but excluded from primary context_tokens and
    # primary prompt-cache TTL learning.
    fallback: bool = Field(default=False, exclude_if=lambda value: not value)
    # True when the prompt prefix (system prompt, tool set, or compacted head)
    # changed since the prior main request, so a cache miss does not indicate
    # provider cache TTL expiry.
    prefix_changed: bool = False
    # True for a request that the program of another maker sent by way of the host's
    # forwarder. It may be of something the program left running, and it is told once
    # it is counted: either may be after the run it was made in ended. So it is no
    # sign that a run is at work; what the program says itself is.
    forwarded: bool = Field(default=False, exclude_if=lambda value: not value)
    # Wall-clock epoch seconds when this model request began (used by host
    # prompt-cache TTL learning so generation latency never inflates ttl_low).
    request_started_at: float | None = None
    # How long the request took, how long the first of the answer took to come,
    # and which model answered. Only shown (``host/usage_board.py``); left out
    # by a runtime that does not know.
    duration_ms: int | None = None
    first_output_ms: int | None = None
    model: str | None = None


class ContextEvent(_SessionEvent):
    """How full the conversation is, from a runtime that does not tell of its requests one by one (``UsageEvent``).

    0 where that is not known (any more): the conversation began anew, and nothing was said of it yet.
    """

    type: Literal["context"] = "context"
    used: int
    window: int


class WorkEvent(_SessionEvent):
    """How much work the commission took so far, from a runtime that measures that (``nekopower/acp/limits.py``): all of it, each time.

    The host keeps the latest with the commission and hands it back where
    that is gone on with (``budget`` with ``standing``, ``took``).
    """

    type: Literal["work"] = "work"
    seconds: float
    messages: int
    # Up to where the user let it go on, of what they were asked about.
    seconds_allowed: float | None = None
    messages_allowed: int | None = None


class EphemeralAnswerEvent(_SessionEvent):
    """Answer to one ``ask_ephemeral`` side question."""

    type: Literal["ephemeral_answer"] = "ephemeral_answer"
    ask_id: str
    answer: str = ""
    error: str | None = None
    cancelled: bool = False
    needs_disk: bool = False
    model_attempted: bool = False
    # Exact model name that failed when ``error`` stems from a model request.
    error_model: str | None = None


class ForkedEvent(_SessionEvent):
    """The record of a new session (``session_id``) was made from another's."""

    type: Literal["forked"] = "forked"
    source_session_id: str
    # The entry of the other's record the copy ends with.
    upto: str
    # How many entries were copied.
    entries: int = 0


class ModelCapabilityEvent(_SessionEvent):
    """What the session learned about its model while it ran."""

    type: Literal["model_capability"] = "model_capability"
    # False: the provider said the model takes no pictures. None: this is
    # not about pictures.
    supports_images: bool | None = None
    # The context window the provider stated when it refused a request as
    # too long; only when that is smaller than the session's.
    context_window: int | None = None
    # What the provider said, shortened: kept with what is remembered, so
    # that it can be seen why the model was taken not to see pictures.
    reason: str = ""
    # False: said of this session only (its pictures were refused more than
    # once, for what they were); nothing is to be remembered about the model.
    lasting: bool = True

    @model_validator(mode="after")
    def _says_something(self) -> "ModelCapabilityEvent":
        if self.supports_images is None and self.context_window is None:
            raise ValueError("a model_capability event says what was learned")
        return self


class ModelFallbackEvent(_SessionEvent):
    """The session switched once to its configured fallback model for this request."""

    type: Literal["model_fallback"] = "model_fallback"
    from_model: str
    to_model: str
    reason: str = ""
    status_code: int | None = None
    window_shrunk: bool = False
    from_context_window: int | None = None
    to_context_window: int | None = None
    compacted: bool = False
    adjusted_max_tokens: int | None = None
    # True when this fallback occurred during a compaction summary call.
    summary: bool = False
    # True when this fallback occurred during an ephemeral side-question call.
    ephemeral: bool = False


class ModelErrorEvent(_SessionEvent):
    """A non-terminal model request failed (for example inline or precompute summary)."""

    type: Literal["model_error"] = "model_error"
    model: str
    summary: bool = False
    ephemeral: bool = False
    error_kind: ErrorKind | None = None


class CompactedEvent(_SessionEvent):
    """The conversation was summed up; the session goes on from the summary."""

    type: Literal["compacted"] = "compacted"
    # Lifetime count and pre-summary size, when the runtime measured them.
    count: int | None = 0
    tokens_before: int | None = 0
    # True when idle pre-compaction staged a precompact.json sidecar without
    # rewriting transcript.jsonl yet.
    staged: bool = False
    # The summary, where the runtime tells it (for whoever shows what the session did).
    summary: str = Field(default="", exclude_if=lambda value: not value)


class PlanStep(_Strict):
    text: str
    status: Literal["pending", "in_progress", "completed"] = "pending"


class PlanEvent(_SessionEvent):
    """The whole of the session's plan as it stands now; an empty one where it has none any more."""

    type: Literal["plan"] = "plan"
    steps: list[PlanStep] = Field(default_factory=list)


class NoticeEvent(_SessionEvent):
    """Something a runtime says of itself that is worth showing, by a ``code`` a page has words for."""

    type: Literal["notice"] = "notice"
    code: str
    level: Literal["info", "warn", "error"] = "info"
    params: dict[str, Any] = Field(default_factory=dict)
    # What it said, as it said it: shown where the code has no words.
    detail: str = ""


class RetryingEvent(_SessionEvent):
    """A request of the run to its service did not go through, and it tries again by itself, until the session does something else or ends."""

    type: Literal["retrying"] = "retrying"


# ``EndedEvent.error`` of a session whose runtime process went away. Nothing
# more comes for such a session, not even the end of a close asked for.
PROCESS_EXITED_ERROR = "the runtime process exited"


class TakenEvent(_SessionEvent):
    type: Literal["taken"] = "taken"
    # Which of the texts the session was given is in its conversation now,
    # counted from 1 in the order they were given.
    inputs: int
    # True where this is said after the run that took the text has ended:
    # it was not known until then that the text had got into the
    # conversation. What is told of the text is then what that run came to,
    # and not what the next one does.
    late: bool = False
    # With ``late``: which run took the text, by the number its ``ended``
    # event gave it (``EndedEvent.run``). A text may have gone to more than
    # one run before it got into the conversation; this says which.
    run: int | None = None


class HandedEvent(_SessionEvent):
    """Of a runtime that hands its agent a text and hears only later that it has it (``taken``)."""

    type: Literal["handed"] = "handed"
    # The texts, counted as ``TakenEvent.inputs`` counts them, that go to the agent this very moment:
    # from here on none of them can be taken back (``WithdrawCommand``).
    inputs: list[int]


class WithdrawnEvent(_SessionEvent):
    """What came of a ``WithdrawCommand``."""

    type: Literal["withdrawn"] = "withdrawn"
    # The number the text was sent under.
    serial: int
    # True: the session never comes to it. Which text it was counted as stays unused. False: it has it, or is about to.
    done: bool


class EndedEvent(_SessionEvent):
    type: Literal["ended"] = "ended"
    reason: EndReason
    # Stop reason of the last model response of the run, when there was one.
    stop_reason: str | None = None
    # Text of the last model response of the run. With what the session said it
    # had done before, where that was told as a step only as more was waiting
    # for it, and nothing was reported since; ``artifacts`` are those of that,
    # and ``delivery`` how it wished that to be told.
    text: str = ""
    artifacts: list[str] = Field(default_factory=list, exclude_if=lambda value: not value)
    delivery: str | None = Field(default=None, exclude_if=lambda value: value is None)
    error: str | None = None
    error_kind: ErrorKind | None = None
    # Up to which of the texts the session was given this run is accounted
    # for: the number of the last one it was handed when it finished. An
    # upper bound, for telling the run's texts from those of the next. That
    # a given text is in the conversation is said by its ``taken`` event and
    # by nothing else: one whose answer never got there counts here, and is
    # given again. None for ``closed``.
    inputs: int | None = None
    # How many texts the session had been given in all as the run ended. A text with a higher number
    # came after that and is in a run of its own by now; of those up to it that no ``taken`` was said
    # of, none is with the runtime any more once a run went wrong or was stopped. None says neither.
    given: int | None = Field(default=None, exclude_if=lambda value: value is None)
    # A number for this run among the session's runs, where the runtime
    # counts them: what a ``taken`` event that comes late names (its ``run``).
    run: int | None = None
    # Of the texts this run was handed, those of which it is not known, as
    # the run ends, whether they got into the conversation. A ``taken`` that
    # comes late and names this run is of one of them, and of no other: a
    # runtime that may say so late lists the text here. (One that knows of
    # every text as its run ends, like the built-in one, lists none.)
    open_inputs: list[int] = Field(default_factory=list)
    # Of the texts this run was handed and that no ``taken`` was said of,
    # those it had begun to act on as it failed (it called a tool, or asked
    # whether it may): told again, they might be done twice, so what is told
    # again for not having got through leaves them out. Words alone are no
    # sign of it: nothing is done by them, and some agents say what went
    # wrong as a reply before their turn fails. (A runtime that says
    # ``taken`` before it acts on a text, like the built-in one, lists none.)
    worked_on: list[int] = Field(default_factory=list)
    # Background jobs of the session not yet gone when the run finished.
    jobs: int = 0
    # Those of them that tell the session when they finish, which starts its
    # next run. Closing the session ends them, so a driver that would close
    # an idle session to let it rest leaves one with such jobs open. (One
    # that is being stopped is not among them: whoever stopped it knows,
    # and nothing follows its end.)
    waking_jobs: int = 0
    # True when an ``aborted`` run ended specifically to hand off immediately
    # to a soft ``redirect`` turn in the same hot session (LOOP-16).
    redirected: bool = False
    # True when ``reason == "error"`` was caused by a failed model request
    # (distinguishing upstream model failures from local runtime errors).
    model_error: bool = False
    # Exact model name that produced the terminal model error (primary or fallback).
    error_model: str | None = None
    # Why it went wrong, where that is something the user sees to (the account
    # it works with has nothing left, say), and what goes with it.
    code: str | None = Field(default=None, exclude_if=lambda value: value is None)
    params: dict[str, Any] = Field(default_factory=dict, exclude_if=lambda value: not value)


class ErrorEvent(_SessionEvent):
    type: Literal["error"] = "error"
    command: str
    message: str
    # Of a text that was refused: the number it was sent under
    # (``PromptCommand.serial``), where it had one.
    serial: int | None = None
    # Of a refused ``ask_ephemeral`` command: the request id to wake immediately.
    ask_id: str | None = None
    error_kind: ErrorKind | None = None
    # As of ``ended``.
    code: str | None = Field(default=None, exclude_if=lambda value: value is None)
    params: dict[str, Any] = Field(default_factory=dict, exclude_if=lambda value: not value)


class HostRequestEvent(_Strict):
    """The runtime asks the host to run a callback (subprocess shell only)."""

    type: Literal["host_request"] = "host_request"
    session_id: str
    request_id: str
    name: str
    payload: dict[str, Any] = Field(default_factory=dict)
    # True cancels a request sent earlier under the same ``request_id``.
    cancel: bool = False


class RuntimeReadyEvent(_Strict):
    type: Literal["runtime_ready"] = "runtime_ready"
    pid: int


class RuntimeIdleEvent(_Strict):
    """The runtime process has been idle long enough and asks to exit.

    Subprocess shell only, and never passed on to the event sink. ``received``
    is the number of messages the process has read. The parent lets it exit
    only when that equals the number it has sent, so no command can be on its
    way to a process that is about to stop reading.
    """

    type: Literal["runtime_idle"] = "runtime_idle"
    received: int


class RuntimeExitEvent(_Strict):
    type: Literal["runtime_exit"] = "runtime_exit"
    reason: Literal["idle", "shutdown", "parent_gone", "error"]
    detail: str | None = None


SessionEvent = Union[
    StartedEvent,
    TextEvent,
    ThinkingEvent,
    PlanEvent,
    NoticeEvent,
    RetryingEvent,
    ToolStartEvent,
    ToolUpdateEvent,
    ToolEndEvent,
    ReportEvent,
    UsageEvent,
    ContextEvent,
    WorkEvent,
    EphemeralAnswerEvent,
    ModelCapabilityEvent,
    ModelFallbackEvent,
    ModelErrorEvent,
    CompactedEvent,
    TakenEvent,
    HandedEvent,
    WithdrawnEvent,
    ForkedEvent,
    EndedEvent,
    ErrorEvent,
]

RuntimeEvent = Annotated[
    Union[
        StartedEvent,
        TextEvent,
        ThinkingEvent,
        PlanEvent,
        NoticeEvent,
        RetryingEvent,
        ToolStartEvent,
        ToolUpdateEvent,
        ToolEndEvent,
        ReportEvent,
        UsageEvent,
        ContextEvent,
        WorkEvent,
        EphemeralAnswerEvent,
        ModelCapabilityEvent,
        ModelFallbackEvent,
        ModelErrorEvent,
        CompactedEvent,
        TakenEvent,
        HandedEvent,
        WithdrawnEvent,
        ForkedEvent,
        EndedEvent,
        ErrorEvent,
        HostRequestEvent,
        RuntimeReadyEvent,
        RuntimeIdleEvent,
        RuntimeExitEvent,
    ],
    Field(discriminator="type"),
]

_EVENT_ADAPTER: TypeAdapter[RuntimeEvent] = TypeAdapter(RuntimeEvent)


def parse_event(payload: object) -> RuntimeEvent:
    """Validate one decoded event; raises ``pydantic.ValidationError``."""
    return _EVENT_ADAPTER.validate_python(payload)


def dump(message: BaseModel) -> dict[str, Any]:
    """Return the JSON-ready dict of a command or event."""
    return message.model_dump(mode="json")
