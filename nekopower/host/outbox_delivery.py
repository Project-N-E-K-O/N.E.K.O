"""Platform-neutral text delivery from the channel outbox: durable fence, bounded ACK, no blind replay.

Connection/login and ingress are owned by the caller, and so is the transport:
anything that satisfies ``utils.connection.base.TextDeliveryTransport`` can be
driven here. This component never selects a persona, grants identity, or
interprets inbound content, and it knows nothing about a specific platform.
"""
from __future__ import annotations

import asyncio
import logging
import re
import sqlite3
from typing import Any, Callable

from utils.connection.base import OutboundNotSentError, TextDeliveryTransport

logger = logging.getLogger(__name__)

_SAFE_DIAGNOSTIC_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_.-]{0,63}")
# Recheck interval for a bridge or transport that offers no change notification.
_UNHOOKED_RECHECK_SECONDS = 5.0


def _safe_diagnostic(exc: BaseException) -> str:
    """Return a short label for a send failure that never carries message bodies or URLs."""
    label = type(exc).__name__
    if isinstance(exc, OutboundNotSentError):
        raw = str(getattr(exc, "diagnostic", "") or "")
        if _SAFE_DIAGNOSTIC_RE.fullmatch(raw):
            label = raw
    code = getattr(exc, "err_code", None)
    if type(code) is int:
        label += f":{code}"
    return label


class OutboxTextDelivery:
    """Deliver queued outbox text for one bound plugin id through a text transport."""

    def __init__(
        self,
        bridge: Any,
        *,
        plugin_id: str,
        enabled: Callable[[], bool] | None = None,
        send_timeout: float = 30.0,
    ) -> None:
        clean_plugin = str(plugin_id or "").strip()
        if not clean_plugin:
            raise ValueError("plugin_id is required")
        self.bridge = bridge
        self.plugin_id = clean_plugin
        self.enabled = enabled or (lambda: True)
        self.send_timeout = max(0.1, float(send_timeout))
        self.sent = 0
        self.last_delivery = ""
        self._wake = asyncio.Event()

    def wake(self) -> None:
        """Signal the delivery loop that connection or outbox state may have changed."""
        self._wake.set()

    async def deliver(self, transport: TextDeliveryTransport) -> None:
        """Deliver the outbox while the transport is connected, sleeping between events.

        The loop never polls. It parks until the bridge reports an outbox change or the
        transport reports a (re)connection, and otherwise sleeps exactly until the bridge's
        ``next_due_in`` (a retry backoff or an expiring lease). A bridge or transport
        without the subscription hooks is rechecked on a slow timer instead, so it can never
        be left parked forever.
        """
        unsubscribers: list[Callable[[], None]] = []
        subscribe_bridge = getattr(self.bridge, "subscribe_outbound", None)
        bridge_hooked = callable(subscribe_bridge)
        subscribe_transport = getattr(transport, "add_connect_listener", None)
        transport_hooked = callable(subscribe_transport)
        # Without a hook nothing would ever wake the loop for that signal, so a side that cannot
        # notify is rechecked on a slow timer instead of being left parked forever.
        connect_recheck = None if transport_hooked else _UNHOOKED_RECHECK_SECONDS
        outbox_recheck = None if bridge_hooked else _UNHOOKED_RECHECK_SECONDS
        zero_waits = 0
        try:
            # Subscribe inside the try, so a failure part-way still removes what was registered.
            if bridge_hooked:
                unsubscribers.append(subscribe_bridge(self.plugin_id, self.wake))
            if transport_hooked:
                unsubscribers.append(subscribe_transport(self.wake))
            while True:
                # Clear before looking at any state, so a change made while we look re-arms the loop.
                self._wake.clear()
                if not self.enabled():
                    self.on_disabled_exit()
                    raise RuntimeError("nekopower_disabled")
                if not transport.is_connected():
                    zero_waits = 0
                    await self._park(connect_recheck)
                    continue
                result = await self._bridge_retry(self.bridge.pull_outbound, self.plugin_id, {"limit": 1})
                if not self.enabled():
                    self.on_disabled_exit()
                    raise RuntimeError("nekopower_disabled")
                items = result.get("items") or []
                if items:
                    zero_waits = 0
                    for item in items:
                        if not self.enabled():
                            self.on_disabled_exit()
                            raise RuntimeError("nekopower_disabled")
                        await self.send_item(transport, item)
                    continue
                next_due_in = result.get("next_due_in")
                if next_due_in is None:
                    zero_waits = 0
                    await self._park(outbox_recheck)
                    continue
                delay = max(0.0, float(next_due_in))
                if delay == 0.0:
                    # Something is due right now but was not returned: yield once, then back off a
                    # little so a bridge that keeps saying "now" can never spin the loop.
                    delay = 0.05 if zero_waits else 0.0
                    zero_waits += 1
                else:
                    zero_waits = 0
                if outbox_recheck is not None:
                    # A bridge that cannot announce new rows must not be slept on for a whole backoff.
                    delay = min(delay, outbox_recheck)
                if delay == 0.0:
                    await asyncio.sleep(0)
                    continue
                try:
                    await asyncio.wait_for(self._wake.wait(), timeout=delay)
                except asyncio.TimeoutError:
                    pass
        finally:
            for unsubscribe in unsubscribers:
                try:
                    unsubscribe()
                except Exception:  # noqa: BLE001 - cleanup must never mask the loop's outcome
                    pass

    async def _park(self, timeout: float | None) -> None:
        """Sleep until woken; with a timeout, also return when it runs out."""
        if timeout is None:
            await self._wake.wait()
            return
        try:
            await asyncio.wait_for(self._wake.wait(), timeout=timeout)
        except asyncio.TimeoutError:
            pass

    def on_disabled_exit(self) -> None:
        """Lifecycle hook: the delivery worker has committed to stopping."""

    async def send_item(self, transport: TextDeliveryTransport, item: dict) -> None:
        """Fence, send and acknowledge one leased outbox item."""
        # Commit the no-replay fence *before* the platform can receive anything. Ledger
        # retries are safe here; after this point a lost ACK never enables resend.
        try:
            begun = await self._bridge_retry(self.bridge.begin_outbound_delivery, self.plugin_id, item)
            if not begun.get("ok"):
                return
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if not self.enabled():
                self.on_disabled_exit()
                await self._ack_item(item, stopping=True, operation=self.bridge.release_outbound_delivery)
                raise RuntimeError("nekopower_disabled")
        except asyncio.CancelledError:
            # No sender was entered. Ledger work continues after cancellation;
            # queue the token-bound release behind that transaction, even when
            # its successful result never reached this worker.
            await self._ack_item(item, stopping=True, operation=self.bridge.release_outbound_delivery)
            raise
        ack = {"outbox_id": item["outbox_id"], "attempt_token": item["attempt_token"],
               "status": "unknown_delivery"}
        try:
            message_id = await asyncio.wait_for(
                transport.send_text_delivery(
                    chat_type=item["chat_type"],
                    chat_id=item["external_chat_id"],
                    text=item["text"],
                    reply_to_message_id=str(item.get("reply_to_message_id") or ""),
                ),
                timeout=self.send_timeout,
            )
            if message_id:
                ack.update(status="delivered", external_msg_id=str(message_id))
                self.sent += 1
                self.last_delivery = "delivered"
            else:
                self.last_delivery = "missing_message_id"
        except asyncio.CancelledError:
            # A cancelled in-flight send may have reached the platform. Mark uncertain
            # rather than blindly replaying it after a process restart.
            await self._ack_item(ack, stopping=True)
            raise
        except OutboundNotSentError as exc:
            # Only a send that provably was not accepted may be retried.
            ack["status"] = "failed"
            self.last_delivery = _safe_diagnostic(exc)
            logger.warning("Outbox delivery %s failed (%s)", self.plugin_id, self.last_delivery)
        except Exception as exc:
            # Never display exception bodies/URLs; keep the send fenced as uncertain.
            self.last_delivery = _safe_diagnostic(exc)
            logger.warning("Outbox delivery %s uncertain (%s)", self.plugin_id, self.last_delivery)
        # wait_for may return its completed child's ID while swallowing this
        # worker's cancellation. Preserve confirmed delivery, but do not resume
        # the delivery loop or leave stop() waiting on an unbounded ACK retry.
        stopping = bool(asyncio.current_task().cancelling())
        await self._ack_item(ack, stopping=stopping)
        if stopping:
            raise asyncio.CancelledError

    async def _bridge_retry(self, operation, *args, stop_when_disabled=True):
        delay = 0.1
        disabled_deadline = None
        while True:
            try:
                # Bound retries, not an already submitted ledger transaction:
                # cancelling its await does not prove that the write rolled back.
                return await operation(*args)
            except sqlite3.OperationalError:
                if not self.enabled():
                    if stop_when_disabled:
                        raise
                    # ACK-only grace, also bounded when invoked without a polling loop.
                    now = asyncio.get_running_loop().time()
                    if disabled_deadline is None:
                        disabled_deadline = now + 2.0
                    if now >= disabled_deadline:
                        raise
                # Retry ledger work only; never repeat the platform send.
                pause = delay if disabled_deadline is None else min(
                    delay, max(0.0, disabled_deadline - asyncio.get_running_loop().time()))
                await asyncio.sleep(pause)
                if stop_when_disabled and not self.enabled():
                    raise
                delay = min(2.0, delay * 2)

    async def _ack_item(self, ack: dict, *, stopping: bool = False, operation=None) -> None:
        # Join the ACK even when stop cancels this worker. A detached shielded
        # task could otherwise race binding retirement or database shutdown.
        task = asyncio.create_task(self._bridge_retry(
            operation or self.bridge.ack_outbound, self.plugin_id, ack, stop_when_disabled=False))
        try:
            if stopping:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                except Exception:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    logger.warning("Outbox final ACK unavailable during stop (%s)", self.plugin_id)
            else:
                await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                logger.warning("Outbox final ACK unavailable during stop (%s)", self.plugin_id)
            raise
