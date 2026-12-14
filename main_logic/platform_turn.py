"""Request-owned platform routing on the *existing* desktop conversation.

Only the internal, owner-verified gateway may bind this context. No wire field
can select a policy/output. ContextVars also fence late child callbacks: closing
an output never redirects it to the desktop or another platform request.
"""
from __future__ import annotations

import asyncio
from collections import deque
import logging
from contextlib import asynccontextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from typing import Any


@dataclass
class OwnerTurnAccess:
    active: bool = True

    def allows(self, capability, *, tool_name=""):
        # Owner conversation/memory is shared; device actions and delegation are
        # NOT granted by QR ownership. Existing tool guards recheck after awaits.
        return self.active and (capability == "desktop_context" or
                                (capability == "tool" and tool_name == "recall_memory"))


class PlatformTurnOutput:
    def __init__(self, request_id: str):
        self.request_id = request_id
        self.parts: list[str] = []
        self.ended = asyncio.Event()
        self.closed = False
        self.dispatch_rejected = False
        self.dispatch_rejection_reason = "session_busy"
        self.admission_retry_safe = False

    async def send_text(self, message, *, ui_enabled=True, tts_enabled=True, tts_cutover=False):
        if self.closed or message.get("request_id") != self.request_id:
            return False
        if ui_enabled and message.get("type") == "gemini_response":
            if message.get("isNewMessage"):
                self.parts.clear()
            self.parts.append(str(message.get("text") or ""))
        return True

    def discard(self, request_id):
        if not self.closed and request_id == self.request_id:
            self.parts.clear()

    async def send_turn_end(self, message):
        if self.closed or message.get("request_id") != self.request_id:
            return False
        if message.get("data") == "turn end":
            self.ended.set()
        return True


@dataclass
class PlatformTurn:
    manager: Any
    output: PlatformTurnOutput
    access: OwnerTurnAccess
    session: Any
    abandon_epoch: int
    admission: Any = None
    admitted: bool = False

    async def admit_dispatch(self):
        """Commit once at actual Core ingress, not at an earlier HTTP check."""
        if not self.can_dispatch():
            return False
        if self.admission is not None and not self.admitted:
            allowed = await self.admission()
            if allowed is not True:
                self.output.admission_retry_safe = allowed is None
                self.output.dispatch_rejection_reason = (
                    "session_busy" if allowed is None else "owner_not_authorized")
                return False
            self.admitted = True
            self.output.admission_retry_safe = True
        # Session changes during the admission round trip still reject locally.
        return self.can_dispatch()

    def can_dispatch(self):
        return (self.manager.session is self.session
                and getattr(self.manager, "_user_session_abandon_epoch", 0) == self.abandon_epoch)


_current: ContextVar[PlatformTurn | None] = ContextVar("platform_owner_turn", default=None)


def current_platform_turn(manager):
    turn = _current.get()
    return turn if turn is not None and turn.manager is manager else None


def dialogue_access_for(manager):
    turn = current_platform_turn(manager)
    return turn.access if turn is not None else getattr(manager, "_dialogue_access", None)


@asynccontextmanager
async def bind_platform_turn(manager, output, access, *, admission=None):
    token = _current.set(PlatformTurn(manager, output, access, getattr(manager, "session", None),
                                    getattr(manager, "_user_session_abandon_epoch", 0), admission=admission))
    try:
        yield
    finally:
        output.closed = True
        access.active = False
        _current.reset(token)


class DialogueIngress:
    """Preserve desktop barge-in, but order platform turns against desktop input.

    Desktop inputs can still interrupt each other. Once a platform turn reserves
    the lane, new desktop text waits; audio/video frames are dropped until it
    releases the lane (never buffer stale microphone frames).
    """
    def __init__(self):
        self.lock = asyncio.Lock()
        self.platform_waiters = 0
        self.desktop_count = 0
        self.desktop_idle = asyncio.Event()
        self.desktop_idle.set()
        self._desktop_queue = deque()
        self._desktop_bytes = 0
        self._desktop_worker = None
        self._desktop_dispatches = {}
        self._desktop_wakeup = asyncio.Event()

    @property
    def desktop_pending(self):
        return self._desktop_worker is not None

    def defer_desktop(self, callback, *, size, valid=None):
        """Bounded FIFO; stale sessions cannot consume a successor's capacity."""
        self._desktop_queue = deque(
            entry for entry in self._desktop_queue if entry[2] is None or entry[2]()
        )
        self._desktop_bytes = sum(entry[1] for entry in self._desktop_queue)
        if len(self._desktop_queue) + len(self._desktop_dispatches) >= 32 or self._desktop_bytes + size > 8 * 1024 * 1024:
            raise OverflowError("desktop_input_queue_full")
        self._desktop_queue.append((callback, size, valid))
        self._desktop_bytes += size
        self._desktop_wakeup.set()
        if self._desktop_worker is None:
            self._desktop_worker = asyncio.create_task(self._drain_desktop())

    def desktop_reply_started(self):
        """Release input ordering only after the offline producer is interruptible."""
        ready = self._desktop_dispatches.get(asyncio.current_task())
        if ready is not None:
            ready.set()
            self._desktop_wakeup.set()

    async def _drain_desktop(self):
        preparing = None
        try:
            async with self.desktop():
                try:
                    while self._desktop_queue or self._desktop_dispatches:
                        self._desktop_wakeup.clear()
                        for task in list(self._desktop_dispatches):
                            if task.done():
                                self._desktop_dispatches.pop(task)
                                try:
                                    task.result()
                                except asyncio.CancelledError:
                                    pass
                                except Exception as exc:
                                    logging.getLogger(__name__).warning(
                                        "Deferred desktop input failed (%s)", type(exc).__name__)
                        if preparing is not None and (
                            preparing not in self._desktop_dispatches
                            or self._desktop_dispatches[preparing].is_set()
                        ):
                            preparing = None
                        if preparing is None and self._desktop_queue:
                            callback, size, valid = self._desktop_queue.popleft()
                            self._desktop_bytes -= size
                            if valid is None or valid():
                                preparing = asyncio.create_task(callback())
                                self._desktop_dispatches[preparing] = asyncio.Event()
                                preparing.add_done_callback(lambda _: self._desktop_wakeup.set())
                            continue
                        if self._desktop_queue or self._desktop_dispatches:
                            await self._desktop_wakeup.wait()
                finally:
                    # Hold the desktop lane until every in-flight callback has
                    # stopped, including cancellation cleanup that may await.
                    for task in self._desktop_dispatches:
                        task.cancel()
                    if self._desktop_dispatches:
                        await asyncio.gather(*self._desktop_dispatches, return_exceptions=True)
        finally:
            self._desktop_dispatches.clear()
            self._desktop_queue.clear()
            self._desktop_bytes = 0
            self._desktop_worker = None

    @asynccontextmanager
    async def desktop(self):
        while self.platform_waiters:
            async with self.lock:
                pass
            await asyncio.sleep(0)
        self.desktop_count += 1
        self.desktop_idle.clear()
        try:
            yield
        finally:
            self.desktop_count -= 1
            if not self.desktop_count:
                self.desktop_idle.set()

    @asynccontextmanager
    async def platform(self):
        self.platform_waiters += 1
        try:
            async with self.lock:
                await self.desktop_idle.wait()
                yield
        finally:
            self.platform_waiters -= 1
