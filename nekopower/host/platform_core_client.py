"""Native platform bridge to Main: no local model fallback after submission."""
import asyncio
import hashlib
import logging
import json
import time

import httpx

from config import MAIN_SERVER_PORT
from config import nekopower_settings as settings
from nekopower.host.channel import DialogueTurnResult
from utils.internal_http_client import get_internal_http_client
from utils import instance_access

logger = logging.getLogger(__name__)


async def run_owner_core_turn(*, character, platform, sender_id, chat_id, batch, lease_token=""):
    # A durable pending checkpoint survives retry limits and Host restarts. Its
    # payload is immutable; only the current inbound lease changes on collection.
    checkpoint = next((item["core_request"] for item in batch if item.get("core_request")), None)
    collecting = checkpoint is not None
    started_at = time.monotonic()
    if collecting:
        if time.time() >= checkpoint["expires_at"]:
            return DialogueTurnResult(ok=False, fallback=False, tool_used=True, reason="core_delivery_unknown")
        payload = dict(checkpoint["payload"], collect_only=True, recover_only=True)
    else:
        request_id = hashlib.sha256(json.dumps(
            [str(item.get("event_id") or item["id"]) for item in batch],
            ensure_ascii=False, separators=(",", ":"),
        ).encode()).hexdigest()
        text = "\n".join(str(item.get("text") or "") for item in batch)
        if not text.strip() or len(text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
            return DialogueTurnResult(ok=False, fallback=False, reason="invalid_core_input")
        payload = {"character": character, "platform": platform, "sender_id": sender_id,
                   "chat_id": chat_id, "request_id": request_id, "text": text, "memory_text": text,
                   "recover_only": any(item.get("interruptions", 0) > 0 for item in batch)}
        checkpoint = {"payload": dict(payload),
                      "expires_at": time.time() + settings.PLATFORM_CORE_CACHE_TTL_SECONDS}
    payload["lease_token"] = lease_token

    def pending():
        return DialogueTurnResult(
            ok=False, fallback=False, tool_used=True, reason="core_result_pending",
            core_pending=checkpoint, session_id=f"core:{character}",
            duration_seconds=0.0 if collecting else max(0.0, time.monotonic() - started_at),
        )

    try:
        key = await asyncio.to_thread(instance_access.instance_key)
        proof = instance_access.internal_service_proof(
            key, "POST", "/internal/platform/dialogue", port=MAIN_SERVER_PORT,
        )
    except Exception as exc:
        logger.warning("[PlatformCore] signing failed: %s", type(exc).__name__)
        return pending() if collecting else DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
    try:
        # One request per scheduled attempt. A transient collect failure keeps the
        # same checkpoint, rather than completing or reopening the inbound batch.
        async with asyncio.timeout(settings.PLATFORM_CORE_HTTP_TIMEOUT_SECONDS):
            response = await get_internal_http_client().post(
                f"http://127.0.0.1:{MAIN_SERVER_PORT}/internal/platform/dialogue",
                json=payload, headers={instance_access.INTERNAL_SERVICE_HEADER: proof},
                timeout=settings.PLATFORM_CORE_HTTP_TIMEOUT_SECONDS,
            )
            if (response.status_code == 403
                    and response.json() == {"detail": "internal_service_required"} and not collecting):
                return DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
            response.raise_for_status()
            result = response.json()
            if not isinstance(result, dict) or not isinstance(result.get("started"), bool):
                raise ValueError("invalid_core_result")
            if collecting:
                if result.get("reason") == "core_unstarted" and result["started"] is False:
                    return DialogueTurnResult(ok=False, fallback=False, reason="core_unstarted")
                result = {**result, "started": True}
            if result.get("reason") == "core_result_pending" and result["started"]:
                return pending()
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        return pending() if collecting else DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
    except Exception:
        # A lost first response may already have committed history. Retain the
        # immutable request and only collect; a cache miss cannot regenerate.
        return pending()
    return DialogueTurnResult(
        ok=result.get("ok") is True, fallback=False, text=str(result.get("text") or ""),
        tool_used=result["started"], session_id=f"core:{character}",
        duration_seconds=max(0.0, time.monotonic() - started_at) if result["started"] and not collecting else 0.0,
        reason=str(result.get("reason") or ""),
    )
