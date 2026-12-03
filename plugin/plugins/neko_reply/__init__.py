"""N.E.K.O. reply-policy plugin.

Owns a single QQ connection, decides per message whether to answer (probability,
keywords, wake words, @ mention), renders the answer with the configured persona
through the host model gateway, and sends it back as text bubbles.

The policy table itself lives in :mod:`plugin.plugins.neko_reply.policy` and has
no host dependency. This module only wires it to the documented ChatConnector
surface and the plugin SDK.
"""

from __future__ import annotations

import asyncio
from collections.abc import Mapping
import random
import threading
import time
from typing import Any

from plugin.sdk.plugin import (
    Err,
    NekoPluginBase,
    Ok,
    lifecycle,
    neko_plugin,
    plugin_entry,
)

from utils.connection.base import ChatConnector
from utils.connection.qq.factory import create_qq_connection

from .policy import decide, split_bubbles

DEFAULT_SETTINGS: dict[str, Any] = {
    "connection": {
        "onebot_url": "ws://127.0.0.1:6199",
        "token": "",
        "mode": "napcat",
    },
    "persona": {
        "name": "N.E.K.O.",
        "prompt": (
            "You are N.E.K.O., a gentle and curious desktop companion. "
            "Answer briefly and naturally in the language of the other person."
        ),
    },
    "reply": {
        "private_probability": 1.0,
        "group_probability": 0.3,
        "preference_probability": 0.9,
        "preference_keywords": [],
        "wake_words": [],
        "silence_marker": "[…]",
        "bubble_split": False,
        "bubble_separator": "||",
        "typing_delay_ms": 0,
    },
    "models": {"name": "chat", "max_tokens": 220},
}

SILENCE_RULE = (
    "If you do not want to answer this message, output exactly the silence "
    "marker and nothing else: {marker}"
)


def _merge(defaults: Mapping[str, Any], raw: Mapping[str, Any]) -> dict[str, Any]:
    """Shallow-merge one config section over its defaults."""
    merged = {key: value for key, value in defaults.items()}
    for key, value in raw.items():
        merged[key] = value
    return merged


def _as_mapping(value: Any) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _as_text(value: Any) -> str:
    return "" if value is None else str(value).strip()


@neko_plugin
class NekoReplyPlugin(NekoPluginBase):
    """Reply-policy plugin with its own QQ connection."""

    def __init__(self, ctx):
        super().__init__(ctx)
        self.file_logger = self.enable_file_logging(log_level="INFO")
        self.logger = self.file_logger
        self._settings: dict[str, Any] = {
            section: dict(values) if isinstance(values, dict) else values
            for section, values in DEFAULT_SETTINGS.items()
        }
        self._rng = random.Random()
        self._thread: threading.Thread | None = None
        self._worker_loop: asyncio.AbstractEventLoop | None = None
        self._connector: ChatConnector | None = None
        self._stop = threading.Event()
        self._started_at: float = 0.0
        self._handled: int = 0
        self._sent: int = 0
        self._last_error: str = ""

    # ── configuration ──────────────────────────────────────────
    async def _reload_settings(self, config: Mapping[str, Any] | None = None) -> None:
        raw = config if isinstance(config, Mapping) else await self.config.dump(timeout=5.0)
        merged: dict[str, Any] = {}
        for section, defaults in DEFAULT_SETTINGS.items():
            merged[section] = _merge(defaults, _as_mapping(raw.get(section)))
        self._settings = merged

    def _connection_settings(self) -> dict[str, Any]:
        connection = self._settings["connection"]
        mode = _as_text(connection.get("mode")) or "napcat"
        return {
            "qq_connection_mode": mode,
            "onebot_url": _as_text(connection.get("onebot_url")),
            "token": _as_text(connection.get("token")),
        }

    # ── lifecycle ──────────────────────────────────────────────
    @lifecycle(id="startup")
    async def startup(self, **_):
        await self._reload_settings()
        if not self._connection_settings()["onebot_url"]:
            return Ok({"status": "disabled", "reason": "connection.onebot_url is empty"})
        self._start_worker()
        return Ok({"status": "starting", "url": self._connection_settings()["onebot_url"]})

    @lifecycle(id="config_change")
    async def on_config_change(self, new_config: Any = None, old_config: Any = None, **_):
        await self._reload_settings(new_config if isinstance(new_config, Mapping) else None)
        if self._thread is not None and self._thread.is_alive():
            self._stop_worker()
            self._start_worker()
        return Ok({"status": "reloaded"})

    @lifecycle(id="shutdown")
    async def shutdown(self, **_):
        self._stop_worker()
        return Ok({"status": "stopped"})

    def _start_worker(self) -> None:
        self._stop.clear()
        self._thread = threading.Thread(target=self._thread_main, daemon=True, name="neko-reply")
        self._thread.start()

    def _stop_worker(self) -> None:
        self._stop.set()
        loop = self._worker_loop
        connector = self._connector
        if loop is not None and connector is not None and not loop.is_closed():
            future = asyncio.run_coroutine_threadsafe(connector.disconnect(), loop)
            try:
                future.result(timeout=5)
            except Exception:  # noqa: BLE001 - best-effort shutdown
                pass
        thread = self._thread
        if thread is not None and thread.is_alive():
            thread.join(timeout=5)
        self._thread = None

    def _thread_main(self) -> None:
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        self._worker_loop = loop
        try:
            loop.run_until_complete(self._serve())
        except Exception as exc:  # noqa: BLE001 - keep the worker alive across reconnects
            self._last_error = str(exc)
            self.logger.error("neko_reply worker stopped: {}", exc)
        finally:
            self._worker_loop = None
            try:
                pending = asyncio.all_tasks(loop)
                for task in pending:
                    task.cancel()
                if pending:
                    loop.run_until_complete(
                        asyncio.gather(*pending, return_exceptions=True)
                    )
            finally:
                loop.close()

    async def _serve(self) -> None:
        settings = self._connection_settings()
        connector = create_qq_connection(settings, logger=self.logger)
        self._connector = connector
        self._started_at = time.time()
        await connector.connect()
        self.logger.info("neko_reply connected to {}", settings["onebot_url"])
        try:
            while not self._stop.is_set():
                message = await connector.receive_message(timeout=1.0)
                if not message:
                    continue
                try:
                    await self._handle(connector, message)
                except Exception as exc:  # noqa: BLE001 - one bad message must not stop the loop
                    self._last_error = str(exc)
                    self.logger.warning("neko_reply handling failed: {}", exc)
        finally:
            try:
                await connector.disconnect()
            except Exception:  # noqa: BLE001
                pass
            self._connector = None

    # ── message handling ───────────────────────────────────────
    async def _handle(self, connector: ChatConnector, message: Mapping[str, Any]) -> None:
        if str(message.get("message_type") or "") not in {"group", "private"}:
            return
        self._handled += 1

        result = decide(message, self._settings, rng=self._rng)
        if not result.send:
            self.logger.debug("neko_reply skipped: {}", result.reason)
            return

        reply = await self._generate_reply(message)
        if not reply:
            return

        marker = _as_text(self._settings["reply"].get("silence_marker")) or "[…]"
        if marker in reply:
            self.logger.debug("neko_reply model chose silence")
            return

        for bubble in self._bubbles(reply):
            if self._stop.is_set():
                return
            await self._send_bubble(connector, message, bubble)
            self._sent += 1
            delay_ms = self._typing_delay_ms(bubble)
            if delay_ms:
                await asyncio.sleep(delay_ms / 1000)

    def _bubbles(self, reply: str) -> list[str]:
        reply = reply.strip()
        if not reply:
            return []
        reply_settings = self._settings["reply"]
        if not bool(reply_settings.get("bubble_split")):
            return [reply]
        separator = _as_text(reply_settings.get("bubble_separator")) or "||"
        return split_bubbles(reply, separator) or [reply]

    def _typing_delay_ms(self, bubble: str) -> int:
        try:
            per_char = int(self._settings["reply"].get("typing_delay_ms") or 0)
        except (TypeError, ValueError):
            return 0
        if per_char <= 0:
            return 0
        return min(15_000, per_char * len(bubble))

    async def _generate_reply(self, message: Mapping[str, Any]) -> str:
        persona = self._settings["persona"]
        reply_settings = self._settings["reply"]
        marker = _as_text(reply_settings.get("silence_marker")) or "[…]"
        system = (
            f"{_as_text(persona.get('prompt'))}\n\n"
            + SILENCE_RULE.format(marker=marker)
        )
        sender = _as_text(message.get("user_nickname")) or _as_text(message.get("user_id"))
        content = _as_text(message.get("content"))
        prompt = f"{sender}: {content}" if sender else content
        model_name = _as_text(self._settings["models"].get("name")) or "chat"
        try:
            max_tokens = int(self._settings["models"].get("max_tokens") or 220)
        except (TypeError, ValueError):
            max_tokens = 220

        try:
            client = await self.ctx.models.get_client()
            completion = await client.chat.completions.create(
                model=model_name,
                messages=[
                    {"role": "system", "content": system},
                    {"role": "user", "content": prompt},
                ],
                max_tokens=max(16, min(2000, max_tokens)),
            )
        except Exception as exc:  # noqa: BLE001 - surface the reason in status
            self._last_error = f"model: {exc}"
            self.logger.warning("neko_reply model call failed: {}", exc)
            return ""
        choices = getattr(completion, "choices", None) or []
        if not choices:
            return ""
        reply_message = getattr(choices[0], "message", None)
        return _as_text(getattr(reply_message, "content", ""))

    async def _send_bubble(
        self, connector: ChatConnector, message: Mapping[str, Any], bubble: str
    ) -> None:
        segments = [{"type": "text", "data": {"text": bubble}}]
        if str(message.get("message_type")) == "group":
            await connector.send_group_message_segments(str(message.get("group_id")), segments)
        else:
            await connector.send_private_message_segments(str(message.get("user_id")), segments)

    # ── entries ────────────────────────────────────────────────
    @plugin_entry(
        id="reply_status",
        name="回复服务状态",
        description="查看 QQ 连接、回复策略与模型网关的运行状态。",
    )
    async def reply_status(self, **_):
        return Ok(
            {
                "running": self._thread is not None and self._thread.is_alive(),
                "connected": bool(self._connector and self._connector.is_connected()),
                "url": self._connection_settings()["onebot_url"],
                "handled": self._handled,
                "sent": self._sent,
                "started_at": self._started_at,
                "last_error": self._last_error,
            }
        )

    @plugin_entry(
        id="test_policy",
        name="测试回复策略",
        description="用一条示例消息检查当前配置会回复还是保持沉默，不发送 QQ 消息。",
        input_schema={
            "type": "object",
            "properties": {
                "content": {"type": "string", "description": "示例消息内容。"},
                "message_type": {
                    "type": "string",
                    "enum": ["group", "private"],
                    "description": "会话类型，默认 private。",
                },
                "is_at_bot": {"type": "boolean", "description": "群聊里是否 @ 了机器人。"},
            },
            "required": ["content"],
        },
    )
    async def test_policy(
        self,
        content: str = "",
        message_type: str = "private",
        is_at_bot: bool = False,
        **_,
    ):
        sample = {
            "message_type": message_type or "private",
            "content": content,
            "is_at_bot": bool(is_at_bot),
        }
        result = decide(sample, self._settings, rng=self._rng)
        return Ok({"send": result.send, "reason": result.reason})

    @plugin_entry(
        id="restart_connection",
        name="重启 QQ 连接",
        description="按当前配置断开并重新建立 QQ 连接。",
    )
    async def restart_connection(self, **_):
        if not self._connection_settings()["onebot_url"]:
            return Err("connection.onebot_url 未配置")
        self._stop_worker()
        self._start_worker()
        return Ok({"status": "restarting"})
