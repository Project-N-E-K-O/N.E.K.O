"""Host-owned QQ transport registered through platform_adapters.

Authorization and memory stay in the shared channel boundary. External replies
now use the shared core.character persona and default to the main conversation
model; the legacy bounded dialogue executor remains during core-dialogue migration.

"""

# PROMPT-INTEGRATION: QQ 官方适配器的提示词整合索引（仅代码标记，无运行时配置）。
# - core.character: config/prompts/character_dialogue.py 与桌面共享人格构建；
#   utils/dialogue_persona.py 只读取本体角色提示词和风格预设，不读取主人档案或桌面历史。
#   host/channel.py 外部会话不再使用 Messenger template.body 作为人格；仍保留原执行器与
#   工具禁用基线。runtime/prompt.py 的 dialogue profile 只提供通用对话约束。
# - core.model: utils/dialogue_model.py 与本体共用 conversation 配置；
#   host/platform_dialogue_models.py 依据注册表与宿主绑定解析默认模型，不接受消息覆盖。
# - core.generation: utils/llm_client/generation.py 与桌面通用客户端路径共用单次流式请求；
#   runtime/model.py 仍负责受限编排的事件与回退，公共入口不读桌面历史、不授予工具。
# - core.owner_memory: host/channel_adapter.py 的 recall_owner_memory 仅向经实时验证的
#   原生平台主人私聊开放本体记忆按需召回；不另请主会话回答，不扩大群聊/普通私聊范围。
#   私密结果进入模型前必须持久化来源标记；回复提交与 outbox 仍复核主人权限。
# - core.owner_memory.writeback: host/channel_consolidation.py 仅将接收时已验证的主人
#   私聊本人发言交给本体 Stage-1/整理器；不把原生平台 AI memo 注入桌面主历史。
#   app/memory_server 的最终提取入口在模型前后复核实时身份；不新建 QQ 记忆库。
# - messenger.channel: config/prompts/prompts_messenger.py 中的
#   EXTERNAL_GROUP_SYSTEM_GUIDANCE / EXTERNAL_DM_SYSTEM_GUIDANCE，由
#   host/channel_adapter.py 按群聊/私聊选择；这些来源由外部平台共享。
# - messenger.turn: host/channel_adapter.py 的 _build_prompt / prompt_builder
#   组装通知、权限内档案及当前消息；消息和档案是非可信数据，不是系统指令。
# - messenger.prefilter: GROUP_PREFILTER_SYSTEM_PROMPT 用于独立的群聊回复判断，
#   不应混入猫娘回复正文的提示词。
# - platform.qq_official: 后续平台表达约束的整合标记，当前未实现加载器或覆盖规则。
#   统一整合应在宿主链路完成，不在传输层、消息标准化或凭据配置中另建提示词库。
# 提示词不能替代授权、记忆隔离或工具权限；AppSecret 不进入提示词。

from __future__ import annotations

import asyncio
from collections import deque
from time import monotonic
import sqlite3
import logging
from typing import Any, Callable
from pathlib import Path

from nekopower.host.messenger_settings import LocalSettings, SettingsConflict
from nekopower.host.qq_qr_login import QQQrLogin

from nekopower.host.platform_adapters import PlatformDescriptor, PlatformSource, PlatformMessage

QQ_SOURCE = PlatformSource("qq_official", group_delivery_is_admission=True)
QQ_DESCRIPTOR = PlatformDescriptor(
    id="qq-official", source=QQ_SOURCE, name="QQ 官方平台",
    description="通过 QQ 官方机器人接收私聊与群聊消息。", mark="QQ",
    capabilities=("direct", "group", "text", "image", "audio", "file", "reference"),
)
PLUGIN_ID = QQ_SOURCE.binding_id
PLATFORM = QQ_SOURCE.platform
logger = logging.getLogger(__name__)


def builtin_qq_settings(root: Callable[[], Path]) -> LocalSettings:
    return LocalSettings(lambda: root() / "qq_official.json", {
        "app_id": "", "client_secret": "", "sandbox": False, "auto_connect": False,
        "account_switch_pending": False,
    })


async def should_restore_qq(root: Callable[[], Path]) -> bool:
    config = await builtin_qq_settings(root).get()
    return bool(config["auto_connect"] and config["app_id"] and config["client_secret"])


def normalize_message(message: dict[str, Any]) -> PlatformMessage | None:
    kind = message.get("message_type")
    if kind not in {"group", "private"}:
        return None
    return {
        "platform": PLATFORM,
        "chat_type": "group" if kind == "group" else "dm",
        "external_chat_id": str(message.get("group_id" if kind == "group" else "user_id") or ""),
        "sender_id": str(message.get("user_id") or ""),
        "sender_name": str(message.get("user_nickname") or ""),
        "external_message_id": str(message.get("message_id") or ""),
        "text": str(message.get("content") or ""),
        # PLATFORM_PROMPT_INTEGRATION: transport metadata only. Shared ingress
        # validates it and renders unavailable bodies; no QQ-specific persona.
        "attachments": message.get("attachments", []),
        "quoted_message_id": message.get("quoted_message_id", ""),
        "mentioned": bool(message.get("is_at_bot") or message.get("is_reply_to_bot")),
    }


# In-memory admission limits include the item currently being retried. Reject
# newest on overload: never evict an accepted event or reorder a conversation.
INBOUND_PENDING_LIMIT = 256
INBOUND_CHAT_LIMIT = 32
# Admission budget includes time queued behind another trust-blocked message.
INBOUND_TRUST_RETRY_SECONDS = 180.0


class _InboundRetryExpired(Exception):
    """No new ingress attempt may start after its admission deadline."""


class BuiltinQQ:
    def __init__(self, root: Callable[[], Path], bridge: Any, *, factory: Any = None, enabled: Callable[[], bool] | None = None):
        self.bridge = bridge
        self.store = builtin_qq_settings(root)
        self.enabled = enabled or (lambda: True)
        self.factory = factory
        self.lock = asyncio.Lock()
        self.qr_login = QQQrLogin()
        self._closed = False
        self._disconnecting = False
        self.lifecycle_generation = 0
        self.task: asyncio.Task | None = None
        self.connection: Any = None
        self.state = "stopped"
        self.error = ""
        self.last_inbound = ""
        self.last_delivery = ""
        self.invalid_fields: list[str] = []
        self.received = 0
        self.sent = 0
        self.inbound_pending = 0
        self.inbound_overloaded = 0

    async def snapshot(self) -> dict[str, Any]:
        config = await self.store.get()
        state = self.state
        if state == "connected" and self.connection and not self.connection.is_connected():
            state = "reconnecting"
        return {
            "id": "qq-official", "platform": PLATFORM, "plugin_id": PLUGIN_ID,
            "state": state, "error": self.error, "last_inbound": self.last_inbound,
            "invalid_fields": self.invalid_fields,
            "inbound_pending": self.inbound_pending, "inbound_overloaded": self.inbound_overloaded,
            "received": self.received, "sent": self.sent, "last_delivery": self.last_delivery,
            "config": {key: config[key] for key in ("app_id", "sandbox", "auto_connect", "revision")},
            "secret_configured": bool(config["client_secret"]),
            "configured": bool(config["app_id"] and config["client_secret"]),
        }

    async def set_auto_connect(self, *, auto_connect: bool, revision: int) -> dict:
        async with self.lock:
            if type(auto_connect) is not bool:
                raise ValueError("invalid_auto_connect")
            # Do not interrupt a live connection or replace credential drafts.
            # QR sessions carry a config revision; finish/cancel them first.
            session = self.qr_login.session
            if session and self.qr_login.clock() < session["expires"]:
                raise ValueError("qq_qr_in_progress")
            await self.store.update({"auto_connect": auto_connect}, revision)
            return await self.snapshot()

    async def restore_connection(self, *, expected_generation: int | None = None) -> None:
        """One attempt when the host master switch is restored/enabled, not on reads."""
        generation = self.lifecycle_generation if expected_generation is None else expected_generation
        async with self.lock:
            if self._closed or not self.enabled() or generation != self.lifecycle_generation:
                return
            try:
                await self._join_exiting_connection()
                config = await self.store.get()
                if self._closed or not self.enabled() or generation != self.lifecycle_generation:
                    return
                if not config["auto_connect"] or not config["app_id"] or not config["client_secret"]:
                    return
                await self._start_locked()
            except Exception as exc:
                code = str(exc).split(":", 1)[0] if isinstance(exc, ValueError) else ""
                self.error = code if code in {"nekopower_disabled", "platform_already_bound"} else type(exc).__name__
                self.state = "error"
                logger.warning("Built-in QQ auto-connect failed (%s)", self.error)

    async def configure(self, *, app_id: str, client_secret: str | None, sandbox: bool, revision: int) -> dict:
        async with self.lock:
            if self.task is not None:
                raise ValueError("stop_before_configuring")
            if not app_id.isascii() or not app_id.isdigit() or len(app_id) > 32:
                raise ValueError("invalid_app_id")
            changes: dict[str, Any] = {"app_id": app_id, "sandbox": sandbox}
            current = await self.store.get()
            if client_secret is not None:
                if not client_secret.strip() or len(client_secret) > 512:
                    raise ValueError("invalid_client_secret")
                changes["client_secret"] = client_secret.strip()
            elif current["app_id"] != app_id and current["client_secret"]:
                raise ValueError("new_app_requires_secret")
            await self._save_credentials(current, changes, revision)
            self.qr_login.cancel()
            return await self.snapshot()

    async def _save_credentials(self, current, changes, revision):
        """Persist the switch intent before irreversibly retiring old-bot work."""
        switching = bool(current["app_id"] and current["app_id"] != changes["app_id"])
        config = await self.store.update({**changes, "account_switch_pending":
            current["account_switch_pending"] or switching}, revision)
        await self._complete_account_switch(config)

    async def _complete_account_switch(self, config):
        # A crash or ledger failure leaves a durable intent. No connection may
        # use the saved credentials until retirement completes (also on reboot).
        if config["account_switch_pending"]:
            await self.bridge.bind_plugin_platform(PLUGIN_ID, PLATFORM, enabled=False, retire_inbound=True)
            config = await self.store.update({"account_switch_pending": False}, config["revision"])
        return config

    async def _join_exiting_connection(self):
        task = self.task
        if task and not task.done() and (self._disconnecting or task.cancelling()):
            await asyncio.shield(asyncio.gather(task, return_exceptions=True))

    async def qr_start(self, *, revision: int) -> dict:
        async with self.lock:
            if self.task is not None:
                raise ValueError("stop_before_configuring")
            current = await self.store.get()
            if revision != current["revision"]:
                raise SettingsConflict()
            return await self.qr_login.start(revision)

    async def qr_poll(self, *, session_id: str) -> dict:
        async with self.lock:
            if self.task is not None:
                raise ValueError("stop_before_configuring")
            result, credentials = await self.qr_login.poll(session_id)
            if credentials:
                revision = credentials.pop("revision")
                user_openid = credentials.pop("user_openid", None)
                current = await self.store.get()
                await self._save_credentials(current, credentials, revision)
                # QR onboarding binds only the identity returned by this task.
                # Bind before starting receive workers so the first DM sees it.
                try:
                    result["owner_binding"] = await self.bridge.bind_qq_qr_owner(user_openid)
                except Exception:
                    # A timeout can occur after persistence; never claim refusal
                    # or success, and never expose identity/transport bodies.
                    result["owner_binding"] = "unknown"
                # Save and start in the same critical section: never let another
                # configuration replace the credentials between these operations.
                try:
                    result["status"] = await self._start_locked()
                except Exception as exc:
                    # Binding succeeded even when transport startup is blocked.
                    # Return saved state for retry, not a misleading QR failure.
                    code = str(exc).split(":", 1)[0] if isinstance(exc, ValueError) else ""
                    self.error = code if code in {"nekopower_disabled", "platform_already_bound"} else type(exc).__name__
                    self.state = "error"
                    result["status"] = await self.snapshot()
            return result

    async def qr_cancel(self, *, session_id: str) -> dict:
        async with self.lock:
            session = self.qr_login.session
            if session and session["id"] == session_id:
                self.qr_login.cancel()
            return {"state": "cancelled"}

    async def start(self) -> dict:
        async with self.lock:
            return await self._start_locked()

    async def _start_locked(self) -> dict:
        """Caller holds self.lock (also used by successful QR binding)."""
        generation = self.lifecycle_generation
        await self._join_exiting_connection()
        if self._closed or not self.enabled() or generation != self.lifecycle_generation:
            raise ValueError("nekopower_disabled")
        if self.task and not self.task.done():
            return await self.snapshot()
        config = await self.store.get()
        if not config["app_id"] or not config["client_secret"]:
            raise ValueError("qq_credentials_required")
        # Existing plugin ownership is never stolen. Users must explicitly
        # stop/unbind the old bridge before switching to the built-in one.
        config = await self._complete_account_switch(config)
        await self.bridge.bind_plugin_platform(PLUGIN_ID, PLATFORM)
        if self._closed or not self.enabled() or generation != self.lifecycle_generation:
            self.state = "stopped"
            raise ValueError("nekopower_disabled")
        self.qr_login.cancel()
        self.bridge.kick_recovery()
        self.error = ""
        self.state = "connecting"
        self._disconnecting = False
        self.task = asyncio.create_task(self._run(config), name="builtin-qq-official")
        return await self.snapshot()

    async def stop(self, *, retire_binding: bool = True) -> dict:
        # Invalidate pending restores before waiting for their lifecycle lock.
        self.lifecycle_generation += 1
        async with self.lock:
            if self.task and not self.task.done():
                self.task.cancel()
                await asyncio.gather(self.task, return_exceptions=True)
            self.task = None
            # Retire queued replies on an explicit stop, so changing credentials
            # cannot deliver a previous bot's replies through a new account.
            if retire_binding and await self.bridge.bound_platform_for_plugin(PLUGIN_ID):
                await self.bridge.bind_plugin_platform(PLUGIN_ID, PLATFORM, enabled=False)
            self.state = "stopped"
            return await self.snapshot()

    async def close(self) -> None:
        # Wait for an in-flight restore before deciding whether it needs stopping.
        async with self.lock:
            self._closed = True
            self.qr_login.cancel()
        if self.task is not None:
            await self.stop(retire_binding=False)

    async def _run(self, config: dict) -> None:
        connection = None
        try:
            if self._closed or not self.enabled():
                self.state = "stopped"
                return
            factory = self.factory
            if factory is None:
                from utils.connection.qq.open_platform import QQOpenPlatformConnection
                factory = QQOpenPlatformConnection
            connection = factory(app_id=config["app_id"], client_secret=config["client_secret"],
                                 sandbox=config["sandbox"], logger=logger)
            self.connection = connection
            # Keep connect in this task: wait_for can swallow cancellation when
            # its child finishes concurrently, leaving stop waiting on live workers.
            async with asyncio.timeout(30):
                if not self.enabled():
                    self.state = "stopped"
                    return
                await connection.connect()
            if not connection.is_connected():
                raise RuntimeError("connection_not_ready")
            self.state = "connected"
            workers = [asyncio.create_task(self._receive(connection)),
                       asyncio.create_task(self._deliver(connection))]
            try:
                await asyncio.gather(*workers)
            finally:
                # Cleanup can wait for final ACK/SQLite work before disconnect().
                # Auto-restore must not mistake that draining task for a live one.
                self._disconnecting = True
                if self.state in {"connecting", "connected", "reconnecting"}:
                    self.state = "stopped"
                for worker in workers:
                    # gather forwards parent cancellation; do not interrupt an
                    # already-cancelling worker while it joins its final ACK.
                    if not worker.done() and not worker.cancelling():
                        worker.cancel()
                await asyncio.gather(*workers, return_exceptions=True)
        except asyncio.CancelledError:
            self.state = "stopped"
            raise
        except Exception as exc:
            # Transport exceptions may contain HTTP bodies/tokens. Never expose them.
            self.error = type(exc).__name__
            self.state = "error"
            logger.warning("Built-in QQ stopped (%s)", type(exc).__name__)
        finally:
            self._disconnecting = True
            if self.state in {"connecting", "connected", "reconnecting"}:
                self.state = "stopped"
            if connection:
                try:
                    await asyncio.wait_for(connection.disconnect(), timeout=10)
                except Exception:
                    logger.warning("Built-in QQ disconnect did not finish")
            self.connection = None

    async def _receive(self, connection: Any) -> None:
        conversations: dict[tuple[str, str], deque] = {}
        workers: set[asyncio.Task] = set()
        expired = 0

        async def ingest(key, queue):
            nonlocal expired
            delay = 1.0

            def discard_expired() -> None:
                nonlocal expired
                self.last_inbound = "trust_retry_expired"
                self.invalid_fields = []
                expired += 1
                if expired == 1 or expired % 100 == 0:
                    logger.warning("Built-in QQ trust retry expired; discarding stale event (count=%s)", expired)
                queue.popleft()
                self.inbound_pending -= 1

            try:
                while queue and self.enabled():
                    payload, received_at = queue[0]
                    deadline = received_at + INBOUND_TRUST_RETRY_SECONDS
                    remaining = deadline - monotonic()
                    if remaining <= 0:
                        discard_expired()
                        delay = 1.0
                        continue
                    try:
                        answer = await self._bridge_retry(
                            self.bridge.handle_platform_inbound, QQ_SOURCE, payload, deadline=deadline,
                        )
                        self.last_inbound = str(answer.get("reason") or ("accepted" if answer.get("accepted") else "rejected"))
                        self.invalid_fields = [field for field in answer.get("invalid_fields", [])
                                               if field in {"external_chat_id", "sender_id", "external_message_id"}]
                        if not answer.get("accepted") and answer.get("reason") == "trust_store_unavailable":
                            # No ledger admission yet: retain this head item and
                            # retry only this chat, without relying on QQ redelivery.
                            remaining = deadline - monotonic()
                            await asyncio.sleep(max(0.0, min(delay, remaining)))
                            delay = min(30.0, delay * 2)
                            continue
                    except _InboundRetryExpired:
                        discard_expired()
                        delay = 1.0
                        continue
                    except asyncio.CancelledError:
                        raise
                    except Exception as exc:
                        self.last_inbound = "ingest_failed:" + type(exc).__name__
                        self.invalid_fields = []
                        logger.warning("Built-in QQ ingest failed (%s)", type(exc).__name__)
                    queue.popleft()
                    self.inbound_pending -= 1
                    delay = 1.0
            finally:
                self.inbound_pending -= len(queue)
                conversations.pop(key, None)

        try:
            while True:
                if not self.enabled():
                    raise RuntimeError("nekopower_disabled")
                message = await connection.receive_message(timeout=1.0)
                # A buffered dequeue need not suspend. Give ingest workers a
                # turn before judging capacity; a blocked chat still stays bounded.
                await asyncio.sleep(0)
                # A transport's nested wait_for can race a completed dequeue
                # and swallow cancellation. Do not start more work in that case.
                if asyncio.current_task().cancelling():
                    raise asyncio.CancelledError
                if not self.enabled():
                    raise RuntimeError("nekopower_disabled")
                if not message:
                    continue
                try:
                    payload = normalize_message(message)
                    if payload is None:
                        continue
                    key = (payload["chat_type"], payload["external_chat_id"])
                    queue = conversations.get(key)
                    if self.inbound_pending >= INBOUND_PENDING_LIMIT or (queue is not None and len(queue) >= INBOUND_CHAT_LIMIT):
                        self.inbound_overloaded += 1
                        self.last_inbound = "inbound_overloaded"
                        self.invalid_fields = []
                        if self.inbound_overloaded == 1 or self.inbound_overloaded % 100 == 0:
                            logger.warning("Built-in QQ inbound capacity exceeded; rejecting newest event (count=%s)",
                                           self.inbound_overloaded)
                        continue
                    if queue is None:
                        queue = conversations[key] = deque()
                        worker = asyncio.create_task(ingest(key, queue))
                        workers.add(worker)
                        worker.add_done_callback(workers.discard)
                    queue.append((payload, monotonic()))
                    self.inbound_pending += 1
                    self.received += 1
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.last_inbound = "ingest_failed:" + type(exc).__name__
                    self.invalid_fields = []
                    logger.warning("Built-in QQ ingest failed (%s)", type(exc).__name__)
        finally:
            # Join all per-chat work before binding retirement / ledger shutdown.
            pending = list(workers)
            for worker in pending:
                worker.cancel()
            await asyncio.gather(*pending, return_exceptions=True)
            # Tasks cancelled before their first instruction do not run finally.
            conversations.clear()
            self.inbound_pending = 0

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
            if isinstance(exc, QQMessageNotSent) or (
                isinstance(exc, QQOpenPlatformAPIError) and (
                    400 <= exc.http_status < 500 or (exc.http_status < 500 and exc.err_code))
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

    async def _bridge_retry(self, operation, *args, stop_when_disabled=True, deadline: float | None = None):
        delay = 0.1
        disabled_deadline = None
        while True:
            if deadline is not None and monotonic() >= deadline:
                raise _InboundRetryExpired
            try:
                # Bound retries, not an already submitted ledger transaction:
                # cancelling its await does not prove that the write rolled back.
                return await operation(*args)
            except sqlite3.OperationalError:
                if deadline is not None and monotonic() >= deadline:
                    raise _InboundRetryExpired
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
                if deadline is not None:
                    pause = min(pause, max(0.0, deadline - monotonic()))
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
