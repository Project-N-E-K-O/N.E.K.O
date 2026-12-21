"""One local browser pairing, independent of chat, memory and cloud saves."""

from __future__ import annotations

import asyncio
import base64
import secrets
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path

from utils.asyncio_executor import to_thread_through_cancellation
from utils.file_utils import atomic_write_bytes, replace_with_busy_retry

_SETUP_SECONDS = 300


@dataclass(eq=False, slots=True, repr=False)
class Pairing:
    extension: str
    key: bytes
    retired: asyncio.Event = field(default_factory=asyncio.Event)
    # An opaque UI version, unrelated to the key. A restart invalidates old dialogs.
    pairing_id: str = field(default_factory=lambda: uuid.uuid4().hex, init=False)


@dataclass(slots=True, repr=False)
class _Pending:
    pair: Pairing
    controller: object
    manager: object
    expires: float
    timer: asyncio.TimerHandle
    request_id: str | None


class PairingBook:
    """Activate a new pairing only after a successful two-way confirmation."""

    def __init__(self, state_dir: Path | None = None):
        self._state_dir = state_dir
        self._lock = asyncio.Lock()
        self._pending: _Pending | None = None
        self._paired: Pairing | None = None
        self._forget_pending: str | None = None

    def _path(self) -> Path:
        if self._state_dir is None:
            from utils.config_manager import get_config_manager

            self._state_dir = get_config_manager().local_state_dir
        return self._state_dir / "browser_viewing" / "pair-v1"

    def _read(self, extension):
        try:
            data = self._path().read_bytes()
        except FileNotFoundError:
            return None
        if len(data) == 64 and data[:32] == extension.encode("ascii"):
            return Pairing(extension, data[32:])
        return None

    def _remove(self):
        self._path().unlink(missing_ok=True)

    def _drop(self):
        if pending := self._pending:
            self._pending = None
            pending.timer.cancel()
            pending.pair.retired.set()

    def depart(self, controller):
        if self._pending and self._pending.controller is controller:
            self._drop()

    def _expire(self, pair):
        if self._pending and self._pending.pair is pair:
            self._drop()

    def _pending_valid(self, extension, current):
        p = self._pending
        if p is not None and (
            p.pair.extension != extension or p.expires <= time.monotonic()
            or not current(p.manager, p.controller)
        ):
            self._drop()
        return self._pending

    async def _load(self, extension):
        if self._paired is not None and self._paired.extension != extension:
            self._paired.retired.set()
            self._paired = None
        if self._paired is None and self._pending is None and not self._forget_pending:
            self._paired = await asyncio.to_thread(self._read, extension)
        return self._paired

    async def _finish_forget(self, pairing_id: str):
        # Stop using this pairing immediately. Until the delete has actually
        # succeeded the user must still be able to retry it from the panel.
        self._forget_pending = pairing_id
        try:
            await to_thread_through_cancellation(self._remove)
        except OSError:
            return False
        self._forget_pending = None
        return True

    async def control(self, extension, manager, socket, op, current, revoke, request_id=None, *, pairing_id=None):
        # Like closing the panel or timing out, cancel must take effect even
        # while confirm() is waiting for the preparatory disk write.
        if op == "cancel" and current(manager, socket):
            self.depart(socket)
        async with self._lock:
            if not current(manager, socket):
                return {"state": "disabled"}
            if op == "forget":
                # The request ID correlates the reply, not the pairing the
                # user saw. Compare that version before any state change.
                pair = self._paired
                expected = pair.pairing_id if pair is not None else self._forget_pending
                if expected is None or pairing_id != expected:
                    return {"state": "changed"}
                if pair is not None:
                    pair.retired.set()
                    self._paired = None
                    revoke()
                if await self._finish_forget(expected):
                    return {"state": "unpaired"}
            if self._forget_pending:
                return {"state": "forget_failed", "pairing_id": self._forget_pending}
            self._pending_valid(extension, current)
            if pair := await self._load(extension):
                return {"state": "paired", "pairing_id": pair.pairing_id}
            if not current(manager, socket):
                return {"state": "disabled"}
            if op != "begin":
                return {"state": "pending" if self._pending else "unpaired"}
            if self._pending is not None and self._pending.controller is not socket:
                return {"state": "pending"}
            self._drop()
            pair = Pairing(extension, secrets.token_bytes(32))
            self._pending = _Pending(
                pair, socket, manager, time.monotonic() + _SETUP_SECONDS,
                asyncio.get_running_loop().call_later(_SETUP_SECONDS, self._expire, pair), request_id,
            )
            return {
                "state": "pending",
                "code": base64.urlsafe_b64encode(pair.key).rstrip(b"=").decode("ascii"),
                "expiresIn": _SETUP_SECONDS * 1000,
            }

    async def candidate(self, extension, current):
        async with self._lock:
            pending = self._pending_valid(extension, current)
            return pending.pair if pending else await self._load(extension)

    async def confirm(self, pair, current):
        """Return the initiating controller once, for its local completion notice."""
        async with self._lock:
            if self._paired is pair and not pair.retired.is_set():
                return None
            p = self._pending_valid(pair.extension, current)
            if p is None or p.pair is not pair:
                raise ValueError("Pairing no longer active")
            target = self._path()
            staged = target.with_name(f".{target.name}.{uuid.uuid4().hex}.pending")
            try:
                # Only the final name is ever loaded as a completed pairing.
                await to_thread_through_cancellation(
                    atomic_write_bytes, staged, pair.extension.encode("ascii") + pair.key,
                )
                if self._pending_valid(pair.extension, current) is not p:
                    raise ValueError("Pairing ended")
                # Commit decision. From here on, a late cancel waits for the
                # result and cannot silently forget an established pairing.
                p.timer.cancel()
                self._pending = None
                await to_thread_through_cancellation(replace_with_busy_retry, staged, target)
            except BaseException:
                await to_thread_through_cancellation(staged.unlink, missing_ok=True)
                raise
            self._paired = pair
            return p.manager, p.controller, p.request_id
