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


async def run_owner_core_turn(*, character, platform, sender_id, chat_id, batch):
    # Stable across outbox retries/recovered inbound rows; never include prompts
    # or account identifiers in logs. Only host-validated native DM calls here.
    request_id = hashlib.sha256(json.dumps(
        [str(item.get("event_id") or item["id"]) for item in batch],
        ensure_ascii=False, separators=(",", ":"),
    ).encode()).hexdigest()
    text = "\n".join(str(item.get("text") or "") for item in batch)
    if not text.strip() or len(text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
        return DialogueTurnResult(ok=False, fallback=False, reason="invalid_core_input")
    # This endpoint requires service proof even in native desktop mode. The
    # shared client's automatic signing hook only runs in proxy/remote mode.
    # Sign this privileged hop explicitly; never weaken the receiver's check.
    try:
        key = await asyncio.to_thread(instance_access.instance_key)
        proof = instance_access.internal_service_proof(
            key, "POST", "/internal/platform/dialogue", port=MAIN_SERVER_PORT,
        )
    except Exception as exc:
        # Definitely not sent. Log only the type, never key/path/prompt details.
        logger.warning("[PlatformCore] signing failed: %s", type(exc).__name__)
        return DialogueTurnResult(ok=False, fallback=False, reason="session_busy")
    memory_text = text
    started_at = time.monotonic()
    collecting = False
    payload = {"character": character, "platform": platform, "sender_id": sender_id,
               "chat_id": chat_id, "request_id": request_id, "text": text,
               "memory_text": memory_text,
               "recover_only": any(item.get("interruptions", 0) > 0 for item in batch)}
    try:
        # A result awaiting authorization is not permission to regenerate. Only
        # bounded, read-only collection of the same cached request is allowed.
        async with asyncio.timeout(settings.PLATFORM_CORE_HTTP_TIMEOUT_SECONDS):
            for attempt in range(4):
                if collecting:
                    # Generation may outlive the first hop's 60-second proof.
                    proof = instance_access.internal_service_proof(
                        key, "POST", "/internal/platform/dialogue", port=MAIN_SERVER_PORT,
                    )
                response = await get_internal_http_client().post(
                    f"http://127.0.0.1:{MAIN_SERVER_PORT}/internal/platform/dialogue",
                    json=dict(payload), headers={instance_access.INTERNAL_SERVICE_HEADER: proof},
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
                    # Even a cached unstarted outcome cannot reopen generation
                    # after collection began; losing proof is always no-replay.
                    result = {**result, "started": True}
                if result.get("reason") != "core_result_pending" or result.get("started") is not True:
                    break
                collecting = True
                if attempt == 3:
                    break
                payload.update(collect_only=True, recover_only=True)
                await asyncio.sleep(0.25 * (2 ** attempt))
    except (httpx.ConnectError, httpx.ConnectTimeout, httpx.PoolTimeout):
        # Definitely not sent; let the existing inbound queue retry later.
        return DialogueTurnResult(ok=False, fallback=False, tool_used=collecting,
                                  reason="core_delivery_unknown" if collecting else "session_busy")
    except Exception:
        # Delivery is ambiguous. The existing tool_used flag also serves as the
        # adapter's no-replay fence. Do not silently generate the same turn again.
        return DialogueTurnResult(ok=False, fallback=False, tool_used=True, reason="core_delivery_unknown",
                                  duration_seconds=max(0.0, time.monotonic() - started_at))
    return DialogueTurnResult(
        ok=result.get("ok") is True, fallback=False,
        text=str(result.get("text") or ""),
        tool_used=result["started"], session_id=f"core:{character}",
        duration_seconds=max(0.0, time.monotonic() - started_at) if result["started"] else 0.0,
        reason=str(result.get("reason") or ""),
    )
