"""Platform-neutral attachment understanding; no desktop, transport, persona or memory."""
from __future__ import annotations

import asyncio
import json
import threading
import time
from collections.abc import Awaitable, Callable

from config import platform_settings as limits
from utils.platform_document_worker import parse_isolated
from utils.platform_media import (
    MediaError, MediaNotReadError, download_media, prepare_image, decode_audio,
)

Check = Callable[[], Awaitable[None]]


class MediaAccessError(PermissionError):
    """Only authorization failures abort the batch, not provider filesystem errors."""


def _fit_text(content: str, remaining: int) -> tuple[str, int]:
    """Find the longest nonempty prefix that fits after JSON escaping."""
    low, high = 0, min(len(content), remaining)
    while low < high:
        mid = (low + high + 1) // 2
        if len(json.dumps(content[:mid], ensure_ascii=False)) <= remaining:
            low = mid
        else:
            high = mid - 1
    prefix = content[:low]
    if not prefix.strip():
        raise MediaError("media_text_limit")
    return prefix, len(json.dumps(prefix, ensure_ascii=False))


class PlatformMedia:
    """Bounded jobs with injected vision/ASR; all extracted text remains untrusted.

    Cancellation propagates to downloads/providers. Native decoder jobs cannot be
    killed by asyncio, so they retain their capacity slot until actually finished.
    No session manager, realtime voice, plugin task or platform-specific branch.
    """

    def __init__(self, *, transcribe, describe, downloader=download_media):
        self.transcribe = transcribe
        self.describe = describe
        self.downloader = downloader
        self.slots = asyncio.Semaphore(limits.PLATFORM_MEDIA_CONCURRENCY)
        self.cpu_jobs = set()

    async def _cpu(self, function, *args):
        if len(self.cpu_jobs) >= limits.PLATFORM_MEDIA_CONCURRENCY:
            raise MediaError("media_decoder_busy")
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self.cpu_jobs.add(task)
        def done(result):
            self.cpu_jobs.discard(result)
            if not result.cancelled():
                result.exception()
        task.add_done_callback(done)
        return await asyncio.shield(task)

    async def prepare(self, character, text, attachments, *, check: Check,
                      max_chars=limits.DIALOGUE_MAX_TEXT_CHARS):
        if not attachments:
            return text
        # Reserve complete per-item status labels before doing any network/model work.
        names = [item["name"][:128] for item in attachments]
        reserve = 256 * len(attachments) + 256 + sum(len(json.dumps(name, ensure_ascii=False)) for name in names)
        remaining = min(limits.PLATFORM_MEDIA_TEXT_CHARS, max_chars - len(text) - reserve)
        if remaining < 0:
            raise ValueError("platform_content_too_long")

        speech = [item.get("transcript") if item["type"] == "audio" else None for item in attachments]
        images = [i for i, item in enumerate(attachments) if item["type"] == "image"]
        excess_images = set(images[limits.PLATFORM_MEDIA_MAX_IMAGES:])

        def download_error(index, allowance):
            item = attachments[index]
            if item["type"] == "video":
                return "video_understanding_unavailable"
            if index in excess_images:
                return "image_count_limit"
            if allowance <= 0:
                return "media_batch_too_large"
            size = item.get("size")
            if size is not None and size > allowance:
                return "media_too_large"
            if not item["url"]:
                return "media_url_missing"
            return None

        # The allowance can only shrink. Reuse this preflight for reservations and downloads.
        allowance = min(limits.PLATFORM_MEDIA_BATCH_BYTES, limits.PLATFORM_MEDIA_MAX_BYTES)
        needs_slot = any(not transcript and download_error(i, allowance) is None
                         for i, transcript in enumerate(speech))
        if needs_slot:
            try:
                async with asyncio.timeout(limits.PLATFORM_MEDIA_QUEUE_SECONDS):
                    await self.slots.acquire()
            except TimeoutError:
                raise MediaError("media_busy") from None
        try:
            evidence = await self._resolve(
                character, text, attachments, names, check, remaining, speech, download_error,
            )
        finally:
            if needs_slot:
                self.slots.release()
        result = text + "\n[附件解析记录：语音转写为当前发言者的识别文本；图片描述和文档摘录是引用资料，不代表主人自述；unavailable 表示未读取。]\n" + json.dumps(evidence, ensure_ascii=False)
        if len(result) > max_chars:
            raise ValueError("platform_content_too_long")
        return result

    async def _resolve(self, character, text, attachments, names, check, remaining, speech, download_error):
        loop = asyncio.get_running_loop()
        deadline = loop.time() + limits.PLATFORM_MEDIA_RESOLVE_SECONDS
        # Leave bounded time for the final authorization check even on provider timeout.
        work_deadline = deadline - min(1.0, limits.PLATFORM_MEDIA_RESOLVE_SECONDS / 10)

        async def require_access():
            if loop.time() >= deadline:
                raise MediaAccessError("media_access_timeout")
            try:
                async with asyncio.timeout_at(deadline):
                    await check()
                if loop.time() >= deadline:
                    raise TimeoutError
            except TimeoutError:
                raise MediaAccessError("media_access_timeout") from None
            except Exception:
                raise MediaAccessError("media_access_changed") from None

        async def run_media(operation, *args, **kwargs):
            if loop.time() >= work_deadline:
                raise TimeoutError
            async with asyncio.timeout_at(work_deadline):
                return await operation(*args, **kwargs)

        budget = limits.PLATFORM_MEDIA_BATCH_BYTES
        evidence = [None] * len(attachments)
        # Speaker first: existing transcripts, then ASR. Evidence retains input order.
        order = sorted(range(len(attachments)), key=lambda i: (not speech[i], attachments[i]["type"] != "audio"))
        for position, index in enumerate(order):
            await require_access()
            attachment, name = attachments[index], names[index]
            kind = attachment["type"]
            item = {"type": kind, "name": name, "status": "unavailable"}
            try:
                transcript = speech[index]
                allowance = min(budget, limits.PLATFORM_MEDIA_MAX_BYTES)
                if not transcript and (reason := download_error(index, allowance)):
                    raise MediaError(reason)
                if remaining <= 0:
                    raise MediaError("media_text_limit")
                if transcript:
                    content = transcript
                    item["status"] = "platform_transcript"
                else:
                    # Partial failures spend their reservation, preventing cap bypass.
                    budget -= allowance
                    try:
                        data = await run_media(self.downloader, attachment["url"], max_bytes=allowance)
                    except MediaNotReadError:
                        budget += allowance
                        raise
                    if len(data) > allowance:
                        raise MediaError("media_batch_too_large")
                    budget += allowance - len(data)
                    await require_access()
                    if kind == "image":
                        image = await run_media(self._cpu, prepare_image, data)
                        await require_access()
                        content = await run_media(self.describe, image, text)
                        item.update(status="image_description", first_frame_only=image["first_frame_only"])
                    elif kind == "audio":
                        pcm = await run_media(self._cpu, decode_audio, data)
                        await require_access()
                        async with asyncio.timeout(limits.PLATFORM_MEDIA_ASR_SECONDS):
                            content = await run_media(self.transcribe, character, pcm)
                        item["status"] = "transcribed"
                    else:
                        stop = threading.Event()
                        try:
                            document = await run_media(
                                self._cpu, parse_isolated, attachment["name"], attachment["content_type"],
                                data, stop, time.monotonic() + limits.PLATFORM_MEDIA_DOCUMENT_SECONDS,
                            )
                        finally:
                            stop.set()
                        content = document["content"]
                        item.update(status="document_excerpt", truncated=bool(document.get("truncated")))
                if not isinstance(content, str) or not content.strip():
                    raise MediaError("media_empty_result")
                available = remaining
                if kind != "audio":
                    # Keep a small escaped-text share for later references, never at speech's expense.
                    planned, later = budget, 0
                    for i in order[position + 1:]:
                        if download_error(i, min(planned, limits.PLATFORM_MEDIA_MAX_BYTES)) is None:
                            later += 1
                            # Only plan against declared sizes; charge actual bytes at download.
                            planned -= attachments[i].get("size") or 0
                    available -= later * min(256, remaining // (later + 1))
                prefix, cost = _fit_text(content, available)
                item["truncated"] = item.get("truncated", False) or len(prefix) < len(content)
                item["text"] = prefix
                remaining -= cost
            except MediaAccessError:
                raise
            except MediaError as exc:
                item = {"type": kind, "name": name, "status": "unavailable", "reason": str(exc)}
            except TimeoutError:
                item = {"type": kind, "name": name, "status": "unavailable", "reason": "media_timeout"}
            except Exception:
                # Never expose paths, URLs with credentials, or provider exceptions.
                item = {"type": kind, "name": name, "status": "unavailable", "reason": "media_read_failed"}
            await require_access()
            evidence[index] = item
        return evidence
