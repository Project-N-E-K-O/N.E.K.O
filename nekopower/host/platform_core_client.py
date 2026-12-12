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
from utils.platform_content import canonical_platform_words, render_platform_content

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
    contents = [item.get("content") or {"text": str(item.get("text") or "")} for item in batch]
    stored_transcriptions = [dict(c.get("host_audio_transcripts") or {}) for c in contents]
    # Keep the Core request fingerprint stable after durable ASR writeback.
    contents = [{k: v for k, v in content.items() if k != "host_audio_transcripts"}
                for content in contents]
    memory_text = canonical_platform_words(contents)
    if len(memory_text) > settings.PLATFORM_CORE_MAX_TEXT_CHARS:
        return DialogueTurnResult(ok=False, fallback=False, reason="invalid_core_input")
    has_media = any(c.get("attachments") for c in contents)
    media_fits = (len(contents) <= settings.PLATFORM_MEDIA_MAX_MESSAGES
                  and len(json.dumps(contents, ensure_ascii=False)) <= settings.PLATFORM_MEDIA_WIRE_CHARS)
    if any(stored_transcriptions) and (not has_media or not media_fits):
        # The queue splits media batches before claiming them. Fail closed for
        # an individually invalid row: never bypass Main's ASR proof validation
        # by copying durable speech into text, or silently omit those words.
        return DialogueTurnResult(ok=False, fallback=False, reason="invalid_core_input")
    # Oversized structured batches use the honest metadata-only prompt rather
    # than a 422 which could otherwise be mistaken for uncertain delivery.
    media_payload = {"contents": contents, "message_ids": [item["id"] for item in batch],
                     "stored_transcriptions": stored_transcriptions} if has_media and media_fits else {}
    started_at = time.monotonic()
    collecting = False
    payload = {"character": character, "platform": platform, "sender_id": sender_id,
               "chat_id": chat_id, "request_id": request_id, "text": text,
               "memory_text": memory_text,
               "recover_only": any(item.get("interruptions", 0) > 0 for item in batch), **media_payload}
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


def _media_chunks(batch):
    """Bound extraction requests without changing the admitted dialogue batch."""
    chunk, attachments, wire_chars = [], 0, 2
    for item in batch:
        content = item.get("content") or {"text": str(item.get("text") or "")}
        count = len(content.get("attachments") or [])
        size = len(json.dumps(content, ensure_ascii=False))
        if chunk and (attachments + count > settings.PLATFORM_INPUT_MAX_ATTACHMENTS
                      or len(chunk) >= settings.PLATFORM_MEDIA_MAX_MESSAGES
                      or wire_chars + 2 + size > settings.PLATFORM_MEDIA_WIRE_CHARS):
            yield chunk
            chunk, attachments, wire_chars = [], 0, 2
        if size + 2 > settings.PLATFORM_MEDIA_WIRE_CHARS or count > settings.PLATFORM_INPUT_MAX_ATTACHMENTS:
            # Individually invalid rows retain honest metadata-only fallback.
            continue
        wire_chars += size + (2 if chunk else 0)
        attachments += count
        chunk.append((item, content))
    if chunk:
        yield chunk


async def resolve_batch_media(*, character, batch, allow_images=True, before_request=None):
    """Resolve scoped media in chunks, preserving the logical turn and gate."""
    # Unresolved/skipped rows contribute no images to the returned vector.
    for item in batch:
        item["media_image_count"] = 0
    if not any((item.get("content") or {}).get("attachments") for item in batch):
        return []
    # Allocate attachment AND image slots by mention/recency first, then
    # submit in message order. Unsupported videos never consume read slots.
    attachment_left = settings.PLATFORM_INPUT_MAX_ATTACHMENTS
    image_left = settings.PLATFORM_MEDIA_MAX_IMAGES if allow_images else 0
    selected_rows, sources = {}, {}
    for index in sorted(range(len(batch)), key=lambda i: (bool(batch[i].get("mentioned")), i), reverse=True):
        item = batch[index]
        content = item.get("content") or {}
        attachments = content.get("attachments") or []
        indexes = []
        for position, attachment in enumerate(attachments):
            kind = attachment.get("type", "file")
            if (not attachment_left or kind == "video"
                    or (kind == "image" and (not image_left or not str(attachment.get("url") or "").strip()))):
                continue
            candidate = {**content, "attachments": [attachments[i] for i in [*indexes, position]]}
            if len(json.dumps([candidate], ensure_ascii=False)) > settings.PLATFORM_MEDIA_WIRE_CHARS:
                continue
            indexes.append(position)
            attachment_left -= 1
            if kind == "image":
                image_left -= 1
        if indexes:
            projected = {**item, "content": {**content, "attachments": [attachments[i] for i in indexes]}}
            selected_rows[index] = projected
            sources[id(projected)] = (item, indexes)
    selected = [selected_rows[index] for index in sorted(selected_rows)]
    chunks = list(_media_chunks(selected))
    total = sum(len(content.get("attachments") or []) for chunk in chunks for _, content in chunk)
    byte_left, text_left = settings.PLATFORM_MEDIA_BATCH_BYTES, settings.PLATFORM_MEDIA_TEXT_CHARS
    images = []
    timeout = settings.PLATFORM_MEDIA_RESOLVE_SECONDS + settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS + 5
    deadline = time.monotonic() + timeout
    try:
        key = await asyncio.to_thread(instance_access.instance_key)
        proof = instance_access.internal_service_proof(
            key, "POST", "/internal/platform/media", port=MAIN_SERVER_PORT,
        )
    except Exception:
        return images  # Signing failed before any request; keep metadata-only input.
    guidance_added = False
    for chunk in chunks:
        contents = [content for _, content in chunk]
        if not any(c.get("attachments") for c in contents):
            continue
        # Signing and previous chunks can suspend after Host admission.
        # Revalidate immediately before each request, not before key loading.
        if before_request is not None and not await before_request():
            return None
        remaining = deadline - time.monotonic()
        if remaining <= 0:
            break
        count = sum(len(c.get("attachments") or []) for c in contents)
        byte_budget, text_budget = byte_left * count // total, text_left * count // total
        byte_left -= byte_budget
        text_left -= text_budget
        total -= count
        try:
            # A single total deadline bounds all requests, including clients
            # whose per-phase HTTP timeout would otherwise reset per chunk.
            async with asyncio.timeout(remaining):
                response = await get_internal_http_client().post(
                    f"http://127.0.0.1:{MAIN_SERVER_PORT}/internal/platform/media",
                    json={"character": character, "contents": contents, "allow_images": allow_images,
                          "image_offset": len(images), "byte_budget": byte_budget, "text_budget": text_budget},
                    headers={instance_access.INTERNAL_SERVICE_HEADER: proof}, timeout=remaining,
                )
            response.raise_for_status()
            result = response.json()
            texts, chunk_images = result["media_texts"], result["images"]
            if (not isinstance(texts, list) or len(texts) != len(chunk)
                    or not all(isinstance(t, str) for t in texts)
                    or not isinstance(chunk_images, list)
                    or len(images) + len(chunk_images) > settings.PLATFORM_MEDIA_MAX_IMAGES):
                raise ValueError("invalid_media_result")
            speech = result.get("transcripts")
            if speech is not None and (not isinstance(speech, list) or len(speech) != len(chunk) or not all(
                isinstance(words, list) and all(isinstance(word, str) for word in words) for words in speech
            )):
                raise ValueError("invalid_media_speech")
            transcriptions = result.get("transcriptions")
            if transcriptions is not None and (
                not isinstance(transcriptions, list) or len(transcriptions) != len(chunk)
                or any(not isinstance(mapping, dict) or any(
                    not isinstance(key, str) or not key.isascii() or not key.isdigit()
                    or str(int(key)) != key or int(key) >= len(content.get("attachments") or [])
                    or content["attachments"][int(key)].get("type") != "audio"
                    or not isinstance(words, str) or not words.strip()
                    for key, words in mapping.items())
                    for mapping, (_, content) in zip(transcriptions, chunk))
            ):
                raise ValueError("invalid_media_transcriptions")
            image_counts = result.get("image_counts")
            if image_counts is not None and (
                not isinstance(image_counts, list) or len(image_counts) != len(chunk)
                or any(type(n) is not int or n < 0 for n in image_counts)
                or sum(image_counts) != len(chunk_images)
            ):
                raise ValueError("invalid_media_image_counts")
            guidance = str(result.get("guidance") or "")
            for index, ((projected, _), text) in enumerate(zip(chunk, texts)):
                item, positions = sources[id(projected)]
                attachments = item["content"]["attachments"]
                omitted = [a for i, a in enumerate(attachments) if i not in positions]
                fallback = render_platform_content("", {"attachments": omitted}) if omitted else ""
                # Enrich copies only: accepted content/IDs remain immutable.
                item["media_text"] = (guidance + "\n" if not guidance_added else "") + "\n".join(filter(None, [text, fallback]))
                guidance_added = True
                if image_counts is not None:
                    item["media_image_count"] = image_counts[index]
                elif chunk_images:
                    # A legacy successful response with images has unknown
                    # ownership; do not misrepresent those rows as zero.
                    item.pop("media_image_count", None)
                if speech is not None:
                    item["speech"] = speech[index]
                if transcriptions is not None:
                    mapped = {str(positions[int(key)]): words for key, words in transcriptions[index].items()}
                    item["transcriptions"] = {**mapped, **item.get("transcriptions", {})}
                    if speech is not None:
                        item["speech"] = [words for position, attachment in enumerate(attachments)
                                          if attachment.get("type") == "audio"
                                          and isinstance(words := (attachment.get("transcript") or
                                              item["transcriptions"].get(str(position))), str) and words.strip()]
            images.extend(chunk_images)
        except Exception:
            # A failed chunk cannot erase successful earlier evidence/images
            # or suppress speech in a later chunk. Unread rows keep fallback.
            continue
    return images
