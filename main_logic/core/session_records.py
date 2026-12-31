"""Owned session records, task-local start identity, and phase fencing."""

from __future__ import annotations

import asyncio
import contextvars
from collections.abc import Callable
from dataclasses import dataclass, field
from functools import wraps
from weakref import ref

from ._shared import _IMAGE_INPUT_TYPES


_start_context = contextvars.ContextVar("session_start_operation", default=None)
MAX_LIVE_LLM_CONNECTIONS = 3
INPUT_DISPATCH_DEFERRED = object()


@dataclass(eq=False)
class StartOperation:
    manager: object
    generation: int
    websocket: object
    request_id: object
    input_mode: str
    deadline: float
    task: asyncio.Task
    valid: bool = True
    finished: asyncio.Event = field(default_factory=asyncio.Event)
    children: set = field(default_factory=set)
    pending_inputs: tuple = ()
    previous_session: object = None
    # Overlapping voice requests must know the model before taking the mic.
    # A slot or a saved preference can require independent ASR even on old clients.
    native_audio_only: bool | None = None
    voice_target_ready: asyncio.Event = field(default_factory=asyncio.Event)
    # What settings said when this start began. Memory work can delay the
    # client itself for seconds, while another window already needs an answer.
    duplex_expected: bool = False
    duplex_lookup: asyncio.Task | None = None

    @property
    def uses_duplex(self) -> bool:
        return self.duplex_expected if self.native_audio_only is None else self.native_audio_only

    def select_voice_target(self, client):
        self.native_audio_only = getattr(client, "_is_gemini_duplex", False) is True
        self.voice_target_ready.set()


@dataclass(frozen=True, slots=True, eq=False)
class SessionIdentity:
    """A hot swap can replace a client without a new start, and a reconnect can reuse it."""

    session: object | None
    generation: int | None
    connection_generation: int | None

    @classmethod
    def capture(cls, manager, session=None) -> SessionIdentity:
        if session is None:
            session = getattr(manager, "session", None)
        return cls(
            session,
            getattr(manager, "_session_generation", None),
            getattr(session, "_connection_generation", None),
        )

    def same_session(self, manager, *, pending: bool = False) -> bool:
        """The same conversation can outlive an in-place transport reconnect."""
        return (
            self.session is getattr(manager, "pending_session" if pending else "session", None)
            and self.generation == getattr(manager, "_session_generation", None)
        )

    def is_current(self, manager, *, pending: bool = False) -> bool:
        return self.same_session(manager, pending=pending) and (
            self.connection_generation == getattr(self.session, "_connection_generation", None)
        )


@dataclass(frozen=True, slots=True, eq=False)
class SessionOwner:
    """The session some deferred work belongs to, even one its start has yet to install.

    A start connects the model and the speech worker side by side, so work that
    begins during it can precede ``manager.session``. That start installing its
    own connection is not a replacement; that start being revoked or superseded is.
    """

    session: object | None
    start: StartOperation | None

    @classmethod
    def capture(cls, manager) -> SessionOwner:
        session = getattr(manager, "session", None)
        start = getattr(manager, "_start_operation", None) if session is None else None
        if start is not None and (not start.valid or start.finished.is_set()):
            start = None  # Speech without a session outlives the last start.
        return cls(session, start)

    def is_current(self, manager) -> bool:
        start = self.start
        if start is not None and (not start.valid or manager._start_operation is not start):
            return False
        session = getattr(manager, "session", None)
        if session is self.session:
            return True
        if start is None:
            return False
        record = manager._connection_record(session)
        return record is not None and not record.retired and record.operation is start


@dataclass(frozen=True, slots=True)
class VoiceHandoff:
    """One window's accepted microphone start, before local capture commits."""

    request_id: str
    operation: StartOperation
    identity: SessionIdentity
    recorder: str

    def current(self, manager) -> bool:
        if not (
            self.operation is getattr(manager, "_start_operation", None)
            and self.operation.valid and self.operation.finished.is_set()
            and self.identity.is_current(manager) and manager.is_active
            and manager.input_mode == "audio"
            and manager._voice_lease_connection_id == self.recorder
            and not getattr(manager, "_reload_pending", False)
        ):
            return False
        record = manager._connection_record(self.identity.session)
        return record is not None and not record.retired and record.operation is self.operation


@dataclass(slots=True, eq=False)
class AttachmentRequest:
    """Shared by pictures and their caption, including during startup replay."""

    client: ref | None = None
    generation: int | None = None
    connection_generation: int | None = None
    retired: bool = False
    scheduled_images: int = 0

    def schedule_image(self, manager) -> None:
        if self.client is None:
            self.bind(SessionIdentity.capture(manager))
        elif not self.scheduled_images:
            return  # Validation already made this binding permanent.
        self.scheduled_images += 1

    def accept_image(self) -> None:
        # Siblings share a receipt. Only a fully buffered batch may move
        # with startup while another session takes over.
        if self.scheduled_images:
            self.scheduled_images -= 1
            if not self.scheduled_images:
                self.client = None

    def bind(self, owner: SessionIdentity) -> None:
        # An uncaptioned upload must not keep a retired provider alive.
        self.scheduled_images = 0
        self.client = ref(owner.session)
        self.generation = owner.generation
        self.connection_generation = owner.connection_generation

    def matches(self, manager) -> bool:
        if self.retired:
            return False
        if self.client is None:
            return True  # Queued for startup, no client has handled the photo yet.
        session = self.client()
        return session is not None and SessionIdentity(
            session, self.generation, self.connection_generation,
        ).is_current(manager)


def discard_buffered_inputs(
    pending: list[dict], *, discard_if: Callable[[dict], bool] | None = None,
) -> None:
    """Discard under the input lock, never when detaching a batch for replay."""
    kept = []
    for message in pending:
        if discard_if is not None and not discard_if(message):
            kept.append(message)
            continue
        # The sender may still have the paired receipt awaiting a caption.
        # Retire that object, never a successor's photo with the same wire ID.
        if message.get("input_type") in _IMAGE_INPUT_TYPES:
            request = message.get(AttachmentRequest)
            if request is not None:
                request.retired = True
    pending[:] = kept


@dataclass(eq=False)
class ConnectionRecord:
    session: object
    close: object
    operation: StartOperation | None = None
    retired: bool = False
    closed: bool = False
    close_task: asyncio.Task | None = None
    callbacks: set = field(default_factory=set)
    connect_task: asyncio.Task | None = None


@dataclass(eq=False)
class Retirement:
    generation: int
    operation: StartOperation | None
    session: object
    websocket: object
    listener: object
    tts: object
    initiating_task: object
    was_active: bool
    handoff_safe: asyncio.Event = field(default_factory=asyncio.Event)
    handoff_finished: asyncio.Event = field(default_factory=asyncio.Event)
    handoff_error: BaseException | None = None
    cleanup_complete: asyncio.Event = field(default_factory=asyncio.Event)
    task: asyncio.Task | None = None
    memory_completion: object = None
    memory_callback: object = None
    resets_operation: bool = True
    preparation: object = None
    swap: object = None
    retry_kwargs: dict = field(default_factory=dict)
    pending_inputs: tuple = ()
    state_detached: bool = False
    asr_detached: bool = False
    renewal_complete: bool = False
    stream_state_cleared: bool = False
    memory_boundary_sent: bool = False
    memory_settled: bool = False
    departure_notified: bool = False


def start_phase(method):
    """Fence phase entry/exit and retain children spawned by gather."""
    @wraps(method)
    async def run(self, *args, **kwargs):
        operation = self._current_start_request()
        self._check_start_operation()
        task = asyncio.current_task()
        if operation is not None and task is not operation.task:
            operation.children.add(task)
        try:
            result = await method(self, *args, **kwargs)
            self._check_start_operation()
            return result
        finally:
            if operation is not None:
                operation.children.discard(task)
    return run
