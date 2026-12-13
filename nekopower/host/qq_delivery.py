"""QQ text delivery only: durable outbox fencing, bounded ACK and no blind replay.

Connection/login and ingress are owned by the caller. This component never
selects a persona, grants identity, or interprets inbound content.
"""
from __future__ import annotations

import asyncio
import logging
import sqlite3
from typing import Any, Callable

PLUGIN_ID = "@host:qq_official"
logger = logging.getLogger(__name__)

class QQTextDelivery:
    def __init__(self, bridge: Any, *, enabled: Callable[[], bool] | None = None):
        self.bridge = bridge
        self.enabled = enabled or (lambda: True)
        self.sent = 0
        self.last_delivery = ""

    async def _deliver(self, connection: Any) -> None:
        while True:
            if not self.enabled():
                raise RuntimeError("nekopower_disabled")
            if connection.is_connected():
                result = await self._bridge_retry(self.bridge.pull_outbound, PLUGIN_ID, {"limit": 1})
                for item in result.get("items", []):
                    if not self.enabled():
                        raise RuntimeError("nekopower_disabled")
                    await self._send_item(connection, item)
            await asyncio.sleep(0.5)

    async def _send_item(self, connection: Any, item: dict) -> None:
        # Commit the no-replay fence *before* QQ can receive anything. Ledger
        # retries are safe here; after this point a lost ACK never enables resend.
        try:
            begun = await self._bridge_retry(self.bridge.begin_outbound_delivery, PLUGIN_ID, item)
            if not begun.get("ok"):
                return
            if asyncio.current_task().cancelling():
                raise asyncio.CancelledError
            if not self.enabled():
                await self._ack_item(item, stopping=True, operation=self.bridge.release_outbound_delivery)
                raise RuntimeError("nekopower_disabled")
        except asyncio.CancelledError:
            # No sender was entered. Ledger work continues after cancellation;
            # queue the token-bound release behind that transaction, even when
            # its successful result never reached this worker.
            await self._ack_item(item, stopping=True, operation=self.bridge.release_outbound_delivery)
            raise
        segments = [{"type": "reply", "data": {"id": item["reply_to_message_id"]}},
                    {"type": "text", "data": {"text": item["text"]}}]
        ack = {"outbox_id": item["outbox_id"], "attempt_token": item["attempt_token"],
               "status": "unknown_delivery"}
        try:
            sender = (connection.send_group_message_segments if item["chat_type"] == "group"
                      else connection.send_private_message_segments)
            message_id = await asyncio.wait_for(sender(item["external_chat_id"], segments, raise_errors=True, expand_cq=False,
                **({"markdown": False} if item["chat_type"] == "group" else {})), timeout=30)
            if message_id:
                ack.update(status="delivered", external_msg_id=str(message_id))
                self.sent += 1
                self.last_delivery = "delivered"
            else:
                self.last_delivery = "missing_message_id"
        except asyncio.CancelledError:
            # A cancelled in-flight send may have reached QQ. Mark uncertain rather
            # than blindly replaying it after a process restart.
            await self._ack_item(ack, stopping=True)
            raise
        except Exception as exc:
            # Never display exception bodies/URLs; QQ API codes are safe numbers.
            from utils.connection.qq.open_platform import QQOpenPlatformAPIError, QQMessageNotSent
            # A business code alone does not prove rejection: a 2xx response
            # can mean acceptance pending moderation. Keep such sends fenced.
            if isinstance(exc, QQMessageNotSent) or (
                isinstance(exc, QQOpenPlatformAPIError)
                and (exc.request_not_sent or 400 <= exc.http_status < 500)
            ):
                ack["status"] = "failed"
            code = getattr(exc, "err_code", None)
            self.last_delivery = type(exc).__name__
            if type(code) is int:
                self.last_delivery += f":{code}"
            logger.warning("Built-in QQ delivery %s (%s)", ack["status"], self.last_delivery)
        # wait_for may return its completed child's ID while swallowing this
        # worker's cancellation. Preserve confirmed delivery, but do not resume
        # polling or leave stop() waiting on an unbounded ACK retry.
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
                    # ACK-only grace, also bounded when invoked without _run.
                    now = asyncio.get_running_loop().time()
                    if disabled_deadline is None:
                        disabled_deadline = now + 2.0
                    if now >= disabled_deadline:
                        raise
                # Retry ledger work only; never repeat the QQ send.
                pause = delay if disabled_deadline is None else min(
                    delay, max(0.0, disabled_deadline - asyncio.get_running_loop().time()))
                await asyncio.sleep(pause)
                if stop_when_disabled and not self.enabled():
                    raise
                delay = min(2.0, delay * 2)

    async def _ack_item(self, ack: dict, *, stopping: bool = False, operation=None) -> None:
        # Join the ACK even when stop cancels this worker. A detached shielded
        # task could otherwise race binding retirement or database shutdown.
        task = asyncio.create_task(self._bridge_retry(operation or self.bridge.ack_outbound, PLUGIN_ID, ack, stop_when_disabled=False))
        try:
            if stopping:
                try:
                    await asyncio.wait_for(asyncio.shield(task), timeout=2.0)
                except Exception:
                    task.cancel()
                    await asyncio.gather(task, return_exceptions=True)
                    logger.warning("Built-in QQ final ACK unavailable during stop")
            else:
                await asyncio.shield(task)
        except asyncio.CancelledError:
            try:
                await asyncio.wait_for(task, timeout=2.0)
            except Exception:
                logger.warning("Built-in QQ final ACK unavailable during stop")
            raise
