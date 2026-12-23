# -*- coding: utf-8 -*-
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

"""Reload-page notices and memory-server reload/release notifications
shared by CRUD, voice and persona endpoints.

Split out of the former monolithic ``main_routers/characters_router.py``.
"""

from ._shared import logger

import asyncio
import json
import httpx2 as httpx
import uuid
from pathlib import Path
from config import (
    MEMORY_SERVER_PORT,
)
from config.ws_events import WsEventType


def create_derived_task_claim_token() -> str:
    """Create an opaque token identifying one derived-task admission claim."""
    return uuid.uuid4().hex


def _capture_derived_task_claim_generation(character_name: str) -> int:
    from ..shared_state import get_config_manager
    from utils.recent_file import capture_recent_generation

    config_manager = get_config_manager()
    recent_path = Path(config_manager.memory_dir) / character_name / "recent.json"
    return capture_recent_generation(recent_path)[1]


def _resolve_reload_page_notice_code(message_text: str, message_code: str | None = None) -> str:
    if message_code:
        return message_code

    text = str(message_text or "")
    if "云存档" in text:
        return "RELOAD_PAGE_CLOUDSAVE_CHARACTER"
    if "人格" in text:
        return "RELOAD_PAGE_PERSONA"
    if "角色设定" in text or "设定" in text:
        return "RELOAD_PAGE_CHARACTER_SETTINGS"
    if "音色" in text:
        return "RELOAD_PAGE_VOICE_STYLE"
    if "语音" in text:
        return "RELOAD_PAGE_VOICE"
    return "RELOAD_PAGE"


async def send_reload_page_notice(
    session,
    message_text: str = "语音已更新，页面即将刷新",
    message_code: str | None = None,
):
    """
    Send a page-reload notice to the frontend (via WebSocket).

    Args:
        session: LLMSessionManager instance
        message_text: message text to send (auto-translated)
        message_code: explicit localized message code; inferred from the message text when empty

    Returns:
        bool: whether the notice was sent successfully
    """
    if not session or not session.websocket:
        return False

    # Check WebSocket connection state.
    if not hasattr(session.websocket, 'client_state') or session.websocket.client_state != session.websocket.client_state.CONNECTED:
        return False

    try:
        notice_code = _resolve_reload_page_notice_code(message_text, message_code)
        notice = WsEventType.RELOAD_PAGE.frame(
            message=json.dumps({"code": notice_code, "details": {"message": message_text}}),
        )
        await session.websocket.send_text(json.dumps(notice))
        logger.info("已通知前端刷新页面")
        return True
    except Exception as e:
        logger.warning(f"通知前端刷新页面失败: {e}")
        return False


async def notify_memory_server_reload(
    *,
    reason: str = "",
    resume_derived_task_names: list[str] | tuple[str, ...] = (),
    release_derived_task_claims: dict[str, list[str] | tuple[str, ...]] | None = None,
    replay_released_outbox: bool = False,
    workshop_publication_uids: dict[str, str] | None = None,
) -> bool:
    try:
        from utils.internal_http_client import internal_service_event_hooks, internal_service_transport

        resume_names = sorted(set(resume_derived_task_names))
        async with httpx.AsyncClient(
            proxy=None,
            trust_env=False,
            transport=internal_service_transport(trust_env=False),
            event_hooks=internal_service_event_hooks(),
        ) as client:
            response = await client.post(
                f"http://127.0.0.1:{MEMORY_SERVER_PORT}/reload",
                json={
                    "resume_derived_task_names": resume_names,
                    "resume_derived_task_generations": {
                        name: _capture_derived_task_claim_generation(name)
                        for name in resume_names
                    },
                    "release_derived_task_claims": {
                        name: sorted(set(tokens))
                        for name, tokens in (release_derived_task_claims or {}).items()
                        if name and tokens
                    },
                    "replay_released_outbox": replay_released_outbox,
                    **({"workshop_publication_uids": workshop_publication_uids} if workshop_publication_uids else {}),
                },
                timeout=5.0,
            )
        if response.status_code != 200:
            logger.warning(
                "⚠️ 记忆服务器重新加载失败，status=%s, reason=%s",
                response.status_code,
                reason,
            )
            return False

        payload = response.json()
        if payload.get("status") == "success":
            logger.info("✅ 已通知记忆服务器重新加载配置（%s）", reason or "角色数据更新")
            return True

        logger.warning(
            "⚠️ 记忆服务器重新加载返回非成功状态，payload=%s, reason=%s",
            payload,
            reason,
        )
    except Exception as exc:
        logger.warning("⚠️ 通知记忆服务器重新加载配置时出错: %s（reason=%s）", exc, reason)
    return False


async def notify_memory_server_outbox_replay(character_name: str) -> None:
    """Request one character's outbox replay after its on-disk lifecycle change."""
    from urllib.parse import quote
    from utils.internal_http_client import get_internal_http_client

    url = f"http://127.0.0.1:{MEMORY_SERVER_PORT}/replay_character_outbox/{quote(character_name, safe='')}"
    try:
        client = get_internal_http_client()
        # The publication caller still owns the lifecycle lock. Keep all
        # attempts within the original notification budget.
        async with asyncio.timeout(2.0):
            for retry_delay in (0.15, 0.35, None):
                try:
                    response = await client.post(url, timeout=0.5)
                    response.raise_for_status()
                    return
                except (httpx.TransportError, httpx.HTTPStatusError) as exc:
                    if retry_delay is None:
                        raise
                    if isinstance(exc, httpx.HTTPStatusError):
                        response = exc.response
                        if response.status_code not in {408, 409} and not response.is_server_error:
                            raise
                    await asyncio.sleep(retry_delay)
    except Exception as exc:
        logger.warning("未能通知记忆服务器重放 %s 的 outbox: %s", character_name, exc)


async def release_memory_server_character(
    character_name: str,
    *,
    reason: str = "",
    hold_derived_task_admission: bool = False,
    derived_task_claim_token: str | None = None,
    flush_recent_pending: bool = False,
    workshop_character_uid: str | None = None,
) -> bool:
    from urllib.parse import quote
    from utils.config_manager import is_valid_character_uid
    from utils.internal_http_client import get_internal_http_client

    # Older Memory servers may ignore the Workshop UID but still acquire a
    # hold. Never send a claim that cannot be reconciled after a restart.
    if workshop_character_uid is not None and not is_valid_character_uid(workshop_character_uid):
        return False

    try:
        claim_token = derived_task_claim_token or create_derived_task_claim_token()
        claim_generation = _capture_derived_task_claim_generation(character_name)
        encoded_name = quote(character_name, safe="")
        # Reuse the process singleton to avoid per-call SSLContext cold starts (measured ~1.1s each).
        # aclose_internal_http_client closes it at the end of on_shutdown;
        # safe to share through release/upload, without async with.
        client = get_internal_http_client()
        response = await client.post(
            f"http://127.0.0.1:{MEMORY_SERVER_PORT}/release_character/{encoded_name}",
            params={
                "hold_derived_task_admission": str(
                    hold_derived_task_admission
                ).lower(),
                "derived_task_claim_token": claim_token,
                "derived_task_claim_generation": claim_generation,
                **({"flush_recent_pending": "true"} if flush_recent_pending else {}),
                **({"workshop_character_uid": workshop_character_uid} if workshop_character_uid is not None else {}),
            },
            timeout=5.0,
        )
        if response.status_code != 200:
            logger.warning(
                "⚠️ 释放记忆服务器角色句柄失败，status=%s, character=%s, reason=%s",
                response.status_code,
                character_name,
                reason,
            )
            return False

        payload = response.json()
        # An older Memory Server can ignore the query parameter and still return success.
        if payload.get("status") == "success" and (
            not flush_recent_pending or payload.get("recent_pending_flushed") is True
        ) and (
            workshop_character_uid is None or (
                bool(workshop_character_uid)
                and payload.get("workshop_character_uid") == workshop_character_uid
            )
        ):
            logger.info("✅ 已释放角色 %s 的记忆服务器句柄（%s）", character_name, reason or "角色文件操作前")
            return True

        logger.warning(
            "⚠️ 释放记忆服务器角色句柄返回非成功状态，payload=%s, character=%s, reason=%s",
            payload,
            character_name,
            reason,
        )
    except Exception as exc:
        logger.warning(
            "⚠️ 调用记忆服务器释放角色句柄时出错: %s（character=%s, reason=%s）",
            exc,
            character_name,
            reason,
        )
    return False
