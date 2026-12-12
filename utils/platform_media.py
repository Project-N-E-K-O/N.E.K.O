"""Shared, bounded platform attachment ingestion; no persona or dialogue state."""
from __future__ import annotations

import asyncio
import copy
from dataclasses import dataclass
import base64
import hashlib
import io
import ipaddress
import json
import socket
import time
from urllib.parse import urljoin, urlsplit

from config import nekopower_settings as settings
from config.prompts.prompts_platform_input import PLATFORM_MEDIA_NOTE, PLATFORM_MEDIA_GUIDANCE


class MediaError(ValueError):
    """Stable, non-sensitive failure code for an individual attachment."""


class MediaNotReadError(MediaError):
    """Downloader rejected headers/status without reading any response body."""


async def download_media(url: str, *, max_bytes: int | None = None) -> bytes:
    """Fetch public HTTP(S) bytes with DNS pinning and no ambient credentials."""
    import aiohttp

    limit = min(settings.PLATFORM_MEDIA_MAX_BYTES, max_bytes) if max_bytes is not None else settings.PLATFORM_MEDIA_MAX_BYTES
    if limit <= 0:
        raise MediaError("media_batch_too_large")

    class PublicResolver(aiohttp.abc.AbstractResolver):
        async def resolve(self, host, port=0, family=socket.AF_INET):
            rows = await asyncio.get_running_loop().getaddrinfo(
                host, port, type=socket.SOCK_STREAM, family=family,
            )
            if not rows or any(not _public_address(row[4][0]) for row in rows):
                raise MediaError("unsafe_media_address")
            # The connector connects to THESE addresses, never a second DNS lookup.
            return [{"hostname": host, "host": row[4][0], "port": port,
                     "family": row[0], "proto": row[2], "flags": socket.AI_NUMERICHOST}
                    for row in rows]

        async def close(self):
            pass

    timeout = aiohttp.ClientTimeout(total=settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS)
    connector = aiohttp.TCPConnector(resolver=PublicResolver(), use_dns_cache=False)
    # No shared internal client, cookies, bearer tokens, proxy environment or decompression.
    async with asyncio.timeout(settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS):
        async with aiohttp.ClientSession(connector=connector, timeout=timeout, trust_env=False,
                                         cookie_jar=aiohttp.DummyCookieJar(),
                                         auto_decompress=False) as client:
            for _ in range(4):
                _validate_url(url)
                async with client.get(url, allow_redirects=False) as response:
                    if response.status in {301, 302, 303, 307, 308}:
                        url = urljoin(url, response.headers.get("Location", ""))
                        continue
                    if response.status != 200:
                        raise MediaNotReadError("media_http_error")
                    if response.headers.get("Content-Encoding", "identity").lower() != "identity":
                        raise MediaNotReadError("media_encoded_response")
                    if (response.content_length is not None
                            and response.content_length > limit):
                        reason = ("media_too_large" if response.content_length > settings.PLATFORM_MEDIA_MAX_BYTES
                                  else "media_batch_too_large")
                        raise MediaNotReadError(reason)
                    data = bytearray()
                    while True:
                        # At most one overflow-probe byte, not another full chunk.
                        chunk = await response.content.read(min(64 * 1024, limit - len(data) + 1))
                        if not chunk:
                            break
                        if len(data) + len(chunk) > limit:
                            raise MediaError("media_too_large" if limit == settings.PLATFORM_MEDIA_MAX_BYTES
                                             else "media_batch_too_large")
                        data.extend(chunk)
                    if not data:
                        raise MediaError("media_empty")
                    return bytes(data)
    raise MediaError("media_redirect_limit")


def _public_address(address: str) -> bool:
    try:
        ip = ipaddress.ip_address(address)
        if isinstance(ip, ipaddress.IPv6Address):
            # Reject transition/embedded addresses as well as local IPv6.
            if (ip.ipv4_mapped or ip.sixtofour or ip.teredo or ip.is_site_local
                    or ip in ipaddress.ip_network("64:ff9b::/96")
                    or ip in ipaddress.ip_network("64:ff9b:1::/48")):
                return False
        return ip.is_global and not ip.is_multicast and not ip.is_unspecified
    except ValueError:
        return False


def _validate_url(url: str) -> None:
    try:
        parsed = urlsplit(url)
        if (len(url) > settings.PLATFORM_INPUT_MAX_URL_CHARS
                or parsed.scheme not in {"http", "https"} or not parsed.hostname
                or parsed.username is not None or parsed.password is not None
                or parsed.port not in {None, 80, 443}
                or any(ord(c) < 33 or ord(c) == 127 for c in url)
                or "%" in parsed.hostname):
            raise ValueError
        try:
            ipaddress.ip_address(parsed.hostname)
        except ValueError:
            pass  # Hostnames are validated against actual DNS results by the connector.
        else:
            if not _public_address(parsed.hostname):
                raise ValueError
    except (ValueError, TypeError):
        raise MediaError("unsafe_media_url") from None


def prepare_image(data: bytes) -> dict:
    """Decode pixels, bound dimensions and strip metadata before model delivery."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data)) as image:
        if image.format not in {"JPEG", "PNG", "WEBP", "GIF", "BMP"}:
            raise MediaError("image_format_unsupported")
        if image.width * image.height > settings.PLATFORM_MEDIA_IMAGE_PIXELS:
            raise MediaError("image_too_many_pixels")
        animated = bool(getattr(image, "is_animated", False))
        image.seek(0)
        image = ImageOps.exif_transpose(image).convert("RGB")
        image.thumbnail((settings.PLATFORM_MEDIA_IMAGE_EDGE, settings.PLATFORM_MEDIA_IMAGE_EDGE))
        for quality in (85, 65, 45):
            buffer = io.BytesIO()
            image.save(buffer, format="JPEG", quality=quality)
            if buffer.tell() <= settings.PLATFORM_MEDIA_IMAGE_BYTES:
                return {"data": base64.b64encode(buffer.getvalue()).decode("ascii"),
                        "mime_type": "image/jpeg", "first_frame_only": animated}
    raise MediaError("image_too_large")


def decode_audio(data: bytes) -> bytes:
    """Decode an in-memory recording to the desktop ASR's mono PCM16 format."""
    import av

    # Never open a filename or let a playlist/container initiate nested I/O.
    allowed = {"wav", "mp3", "ogg", "flac", "aac", "amr", "mov", "mp4", "m4a", "3gp", "3g2", "mj2", "matroska", "webm"}
    limit = settings.PLATFORM_MEDIA_AUDIO_SECONDS * 16000 * 2
    deadline = time.monotonic() + settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS
    result = bytearray()
    if data.startswith((b"#!SILK", b"\x02#!SILK")):
        raise MediaError("audio_silk_unsupported")
    # Block nested file/protocol opens even if a demuxer probes a playlist.
    def reject_external_io(*args, **kwargs):
        raise MediaError("audio_external_io_forbidden")

    with av.open(io.BytesIO(data), io_open=reject_external_io,
                 options={"protocol_whitelist": "", "max_alloc": "16777216"}) as container:
        if not set(container.format.name.split(",")).intersection(allowed):
            raise MediaError("audio_format_unsupported")
        if not container.streams.audio:
            raise MediaError("audio_stream_missing")
        if container.duration and container.duration / av.time_base > settings.PLATFORM_MEDIA_AUDIO_SECONDS:
            raise MediaError("audio_too_long")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=16000)

        def append(frames):
            for frame in frames:
                pcm = frame.to_ndarray().tobytes()
                if len(result) + len(pcm) > limit:
                    raise MediaError("audio_too_long")
                result.extend(pcm)

        for frame in container.decode(audio=0):
            if time.monotonic() > deadline:
                raise MediaError("audio_decode_timeout")
            append(resampler.resample(frame))
        append(resampler.resample(None))
    if not result:
        raise MediaError("audio_empty")
    return bytes(result)


def read_document(name: str, mime: str, data: bytes) -> dict:
    """Reuse the desktop Office/PDF parser, with a bounded plain-text fallback."""
    from utils.document_parser import DocumentLimits, DocumentParseError, parse_document

    # Use desktop format detection first: a misleading text/plain MIME must
    # not bypass supported binary formats or their validation/policy errors.
    try:
        return parse_document(name, mime, data, limits=DocumentLimits(
            max_document_bytes=settings.PLATFORM_MEDIA_MAX_BYTES,
            max_extracted_chars=settings.PLATFORM_MEDIA_TEXT_CHARS,
        ))
    except DocumentParseError as exc:
        if exc.code != "unsupported_document":
            raise MediaError(exc.code) from None
    extension = name.lower().rsplit(".", 1)[-1]
    plain_text = mime.split(";", 1)[0].strip().lower() == "text/plain"
    if extension in {"txt", "md", "csv", "json", "log"} or plain_text:
        try:
            text = data.decode("utf-8-sig")
        except UnicodeDecodeError:
            # Invalid bytes are deterministic, not a transient download failure.
            raise MediaError("unsupported_document") from None
        if "\x00" in text:
            raise MediaError("document_binary_text")
        return {"content": text[:settings.PLATFORM_MEDIA_TEXT_CHARS],
                "truncated": len(text) > settings.PLATFORM_MEDIA_TEXT_CHARS}
    raise MediaError("unsupported_document")


def _observe_task(task):
    """Retrieve failures even if every HTTP waiter disconnected."""
    if not task.cancelled():
        task.exception()


@dataclass
class _MediaExtraction:
    output: dict
    reusable: dict
    retryable: bool


# Permanent policy/format failures remain cached. Only transient attachment
# failures can start another extraction; an in-flight task is always joined.
_RETRYABLE_MEDIA_ERRORS = frozenset({
    "media_http_error", "media_timeout", "media_read_failed", "media_decoder_busy",
    "audio_transcript_empty", "audio_transcript_invalid", "media_batch_too_large", "ASR_OFFLINE_TIMEOUT",
})


class PlatformMediaResolver:
    """Deduplicate bounded extraction jobs without accessing any chat history."""

    def __init__(self, transcribe, *, downloader=None):
        self.transcribe = transcribe
        self.downloader = downloader or download_media
        self.entries = {}
        self.cpu_jobs = set()
        self.slots = asyncio.Semaphore(settings.PLATFORM_MEDIA_CONCURRENCY)

    async def resolve(self, character: str, contents: list[dict], *, allow_images=True, image_offset=0,
                      byte_budget=None, text_budget=None, verified_transcriptions=None) -> dict:
        # Scoped turns may resolve multiple bounded chunks. Keep image references
        # and the total image cap aligned with the caller's accumulated images.
        if type(image_offset) is not int or not 0 <= image_offset <= settings.PLATFORM_MEDIA_MAX_IMAGES:
            raise MediaError("invalid_image_offset")
        byte_budget = settings.PLATFORM_MEDIA_BATCH_BYTES if byte_budget is None else byte_budget
        text_budget = settings.PLATFORM_MEDIA_TEXT_CHARS if text_budget is None else text_budget
        if (type(byte_budget) is not int or not 0 <= byte_budget <= settings.PLATFORM_MEDIA_BATCH_BYTES
                or type(text_budget) is not int or not 0 <= text_budget <= settings.PLATFORM_MEDIA_TEXT_CHARS):
            raise MediaError("invalid_media_budget")
        # Immutable media identity shares extracted artifacts. Verified speech
        # has a separate result identity so a cache hit cannot replace it.
        wire = json.dumps(contents, ensure_ascii=False, sort_keys=True)
        if verified_transcriptions:
            from utils.platform_content import validate_host_transcriptions
            validate_host_transcriptions(verified_transcriptions)
            contents = copy.deepcopy(contents)
            if len(verified_transcriptions) != len(contents):
                raise MediaError("invalid_media_transcriptions")
            for content, stored in zip(contents, verified_transcriptions):
                for index, speech in stored.items():
                    content["attachments"][int(index)]["transcript"] = speech
        # Durable, Host-verified words have their own count/length bounds. They
        # must not consume metadata budget and prevent unfinished ASR recovery.
        if len(wire) > settings.PLATFORM_MEDIA_WIRE_CHARS:
            raise MediaError("media_input_too_large")
        key = hashlib.sha256((character + "\0" + str(allow_images) + "\0" + str(image_offset) + "\0"
                              + str(byte_budget) + "\0" + str(text_budget) + "\0" + wire).encode()).hexdigest()
        now = time.monotonic()
        for old, (task, created) in list(self.entries.items()):
            if task.done() and now - created > settings.PLATFORM_MEDIA_CACHE_SECONDS:
                del self.entries[old]
        base_key = key
        overlay = bool(verified_transcriptions and any(verified_transcriptions))
        if overlay:
            key = hashlib.sha256((base_key + "\0" + json.dumps(
                verified_transcriptions, ensure_ascii=False, sort_keys=True)).encode()).hexdigest()
        entry = self.entries.get(key)
        seed = self.entries.get(base_key) if overlay else None
        previous = None
        if entry is not None and entry[0].done() and not entry[0].cancelled():
            if entry[0].exception() is None and entry[0].result().retryable:
                previous = entry[0].result()
        if entry is None or previous is not None:
            if entry is None and len(self.entries) >= settings.PLATFORM_MEDIA_CACHE_ENTRIES:
                # Evict only finished entries; running jobs remain deduplicated.
                old = next((k for k, (t, _) in self.entries.items() if t.done()), None)
                if old is None:
                    raise MediaError("media_busy")
                del self.entries[old]
            task = asyncio.create_task(self._resolve(
                character, contents, allow_images=allow_images, image_offset=image_offset,
                byte_budget=byte_budget, text_budget=text_budget, reusable=previous.reusable if previous else {},
                verified_transcriptions=verified_transcriptions, seed_task=seed[0] if seed else None))
            task.add_done_callback(_observe_task)
            task.add_done_callback(self._discard_failed_task)
            self.entries[key] = (task, now)
            # Preserve reusable verified ASR for later rows without an overlay.
            # Alias only within the same bounded cache capacity.
            if overlay and base_key not in self.entries and len(self.entries) < settings.PLATFORM_MEDIA_CACHE_ENTRIES:
                self.entries[base_key] = (task, now)
        else:
            task = entry[0]
        try:
            # Retrying a dropped HTTP call joins the same ASR instead of billing twice.
            extraction = await asyncio.shield(task)
            return copy.deepcopy(extraction.output)
        except Exception:
            self._discard_failed_task(task)
            raise

    def _discard_failed_task(self, task):
        # An overlay may alias the base key. Clear every failed alias, including
        # when its HTTP waiter was cancelled, but never remove a replacement.
        if task.done() and (task.cancelled() or task.exception() is not None):
            for key, (current, _) in list(self.entries.items()):
                if current is task:
                    self.entries.pop(key, None)

    async def _run_cpu(self, function, *args):
        # Cancelling to_thread does NOT stop the worker. Keep timed-out workers
        # counted until they actually finish, so hostile input cannot exhaust
        # the shared executor by repeatedly cancelling and resubmitting parses.
        if len(self.cpu_jobs) >= settings.PLATFORM_MEDIA_CONCURRENCY:
            raise MediaError("media_decoder_busy")
        task = asyncio.create_task(asyncio.to_thread(function, *args))
        self.cpu_jobs.add(task)
        task.add_done_callback(self.cpu_jobs.discard)
        task.add_done_callback(_observe_task)
        return await asyncio.shield(task)

    async def _resolve(self, character, contents, *, allow_images, image_offset, byte_budget, text_budget, reusable,
                       verified_transcriptions=None, seed_task=None):
        seed_result = None
        if seed_task is not None:
            try:
                seed_result = await asyncio.shield(seed_task)
                # A previous overlay retry may already have newer successes.
                reusable = {**seed_result.reusable, **reusable}
            except Exception:
                pass
        reusable = copy.deepcopy(reusable)
        # Keep image/document successes and logical byte costs, replacing only
        # audio slots whose words have already been verified for this caller.
        for content_index, stored in enumerate(verified_transcriptions or []):
            for index, speech in stored.items():
                cached = reusable.get((content_index, int(index)))
                if cached is not None:
                    cached["item"] = {"type": "audio", "name": cached["item"].get("name", ""),
                                      "body_status": "transcribed", "text": speech, "truncated": False}
                    cached["transcript"] = speech
        async with asyncio.timeout(settings.PLATFORM_MEDIA_DOWNLOAD_SECONDS):
            await self.slots.acquire()
        try:
            extraction = await self._extract(
                character, contents, allow_images=allow_images, image_offset=image_offset,
                byte_budget=byte_budget, text_budget=text_budget, reusable=reusable)
            # Verified Host speech is reusable ASR, not platform-supplied text.
            # Keep its provenance in the shared result so another inbound row
            # with the same attachments also persists the words it consumes.
            if verified_transcriptions:
                for content_index, (recognized, stored) in enumerate(zip(
                        extraction.output["transcriptions"], verified_transcriptions)):
                    recognized.update(stored)
                    for index, speech in stored.items():
                        cached = extraction.reusable.get((content_index, int(index)))
                        if cached is not None and cached["item"]["body_status"] == "platform_transcript":
                            # A later retry may omit the overlay. Preserve verified
                            # ASR provenance in reusable successes as well as output.
                            cached["item"]["body_status"] = "transcribed"
                            cached["transcript"] = speech
            if seed_result is not None:
                # Publish newly recovered artifacts, never this caller's verified
                # overlay or rendered output. The retryable base result will be
                # re-rendered from these successes on its next resolve, without
                # downloading/transcribing them again. Existing base values win.
                covered = {(row, int(index)) for row, stored in enumerate(verified_transcriptions or [])
                           for index in stored}
                for position, artifact in extraction.reusable.items():
                    if (position not in covered and artifact["item"]["body_status"]
                            in {"transcribed", "image_attached", "extracted", "platform_transcript"}):
                        seed_result.reusable.setdefault(position, copy.deepcopy(artifact))
            return extraction
        finally:
            self.slots.release()

    async def _extract(self, character, contents, *, allow_images, image_offset, byte_budget, text_budget, reusable):
        deadline = time.monotonic() + settings.PLATFORM_MEDIA_RESOLVE_SECONDS
        images, messages, media_texts, transcripts, transcriptions, image_counts = [], [], [], [], [], []
        reusable = copy.deepcopy(reusable)
        # Retained successes and permanent failures keep their logical byte costs.
        # Reserve them before retrying earlier failures so they cannot be starved.
        byte_count = sum(value["bytes"] for value in reusable.values())
        cached_images_left = min(settings.PLATFORM_MEDIA_MAX_IMAGES - image_offset,
                                 sum(value["image"] is not None for value in reusable.values()))
        retry_reasons = set()
        text_left = text_budget
        attachment_count = 0
        attachments = [a for c in contents for a in c.get("attachments", [])]
        text_slots = sum(a.get("type", "file") not in {"image", "video"}
                         for a in attachments[:settings.PLATFORM_INPUT_MAX_ATTACHMENTS])
        for content_index, content in enumerate(contents):
            image_start = len(images)
            evidence, speech, recognized = [], [], {}
            for index, attachment in enumerate(content.get("attachments", [])):
                attachment_count += 1
                item = {"type": attachment.get("type", "file"),
                        "name": str(attachment.get("name", ""))[:256],
                        "body_status": "unavailable"}
                supplied = attachment.get("transcript")
                supplied = (supplied.strip() if item["type"] == "audio"
                            and isinstance(supplied, str) else "")
                # Already-supplied words belong to the sender, not to the media
                # evidence budget. Keep them even when extraction is skipped or
                # truncated; the Core separately validates its full input cap.
                if supplied:
                    speech.append(supplied)
                text_allowance = text_left
                if item["type"] not in {"image", "video"} and text_slots:
                    text_allowance = text_left // text_slots
                    text_slots -= 1
                cached = reusable.get((content_index, index))
                transcript = ""
                bytes_before = byte_count
                if cached is not None:
                    item = dict(cached["item"])
                    transcript = cached["transcript"]
                    if "text" in item:
                        item["truncated"] = item.get("truncated", False) or len(item["text"]) > text_allowance
                        item["text"] = item["text"][:text_allowance]
                        text_left -= len(item["text"])
                    if cached["image"] is not None:
                        cached_images_left = max(0, cached_images_left - 1)
                        if image_offset + len(images) < settings.PLATFORM_MEDIA_MAX_IMAGES:
                            item["image_index"] = image_offset + len(images) + 1
                            images.append(cached["image"])
                        else:
                            # Merged base/overlay artifacts can exceed this result's
                            # budget. Keep the artifact, not a false attached claim.
                            item.pop("image_index", None)
                            item.update(body_status="unavailable", reason="image_count_limit")
                try:
                    async with asyncio.timeout(max(0, deadline - time.monotonic())):
                        if cached is None:
                            if attachment_count > settings.PLATFORM_INPUT_MAX_ATTACHMENTS:
                                raise MediaError("media_count_limit")
                            if time.monotonic() >= deadline:
                                raise MediaError("media_timeout")
                            kind = item["type"]
                            if kind == "image" and not allow_images:
                                raise MediaError("vision_unavailable")
                            if kind == "video":
                                raise MediaError("video_unsupported")
                            if kind != "image" and text_allowance <= 0:
                                raise MediaError("media_text_budget_exhausted")
                            if kind == "image" and image_offset + len(images) + cached_images_left >= settings.PLATFORM_MEDIA_MAX_IMAGES:
                                raise MediaError("image_count_limit")
                            transcript = attachment.get("transcript")
                            if kind == "audio" and isinstance(transcript, str) and transcript.strip():
                                transcript = transcript.strip()
                                item.update(body_status="platform_transcript", text=transcript[:text_allowance])
                                item["truncated"] = len(transcript) > text_allowance
                                text_left -= len(item["text"])
                            else:
                                if byte_count >= byte_budget:
                                    raise MediaError("media_batch_too_large")
                                url = attachment.get("url") or ""
                                if not url:
                                    raise MediaError("media_url_missing")
                                allowance = min(settings.PLATFORM_MEDIA_MAX_BYTES,
                                                byte_budget - byte_count)
                                # Failed/partial downloads conservatively spend their reservation.
                                # Otherwise repeated bad streams could evade the aggregate cap.
                                byte_count += allowance
                                try:
                                    data = await self.downloader(url, max_bytes=allowance)
                                except MediaNotReadError:
                                    # Only an explicit zero-body outcome refunds the
                                    # reservation; unknown/partial reads stay charged.
                                    byte_count -= allowance
                                    raise
                                if len(data) > allowance:
                                    raise MediaError("media_batch_too_large")
                                byte_count -= allowance - len(data)
                                if kind == "image":
                                    image = await self._run_cpu(prepare_image, data)
                                    item.update(body_status="image_attached", image_index=image_offset + len(images) + 1,
                                                first_frame_only=image.pop("first_frame_only"))
                                    images.append(image)
                                elif kind == "audio":
                                    pcm = await self._run_cpu(decode_audio, data)
                                    async with asyncio.timeout(settings.PLATFORM_MEDIA_ASR_SECONDS):
                                        transcript = await self.transcribe(character, pcm)
                                    if not isinstance(transcript, str):
                                        raise MediaError("audio_transcript_invalid")
                                    transcript = transcript.strip()
                                    if not transcript:
                                        raise MediaError("audio_transcript_empty")
                                    item.update(body_status="transcribed", text=transcript[:text_allowance],
                                                truncated=len(transcript) > text_allowance)
                                    text_left -= len(item["text"])
                                else:
                                    document = await self._run_cpu(read_document, item["name"],
                                                                      attachment.get("content_type", ""), data)
                                    item.update(body_status="extracted", text=document["content"][:text_allowance],
                                                truncated=bool(document.get("truncated")) or len(document["content"]) > text_allowance)
                                    text_left -= len(item["text"])
                except Exception as exc:
                    # Never echo a URL, provider exception, path, key or raw content.
                    item["reason"] = (str(exc) if isinstance(exc, MediaError) else
                                      "media_timeout" if isinstance(exc, TimeoutError) else "media_read_failed")
                if item.get("reason") not in _RETRYABLE_MEDIA_ERRORS:
                    if cached is None:
                        reusable[(content_index, index)] = {
                            "item": dict(item), "transcript": transcript,
                            "image": images[-1] if item["body_status"] == "image_attached" else None,
                            "bytes": byte_count - bytes_before,
                        }
                else:
                    retry_reasons.add(item["reason"])
                if not supplied and item["body_status"] == "transcribed":
                    speech.append(transcript)
                    recognized[str(index)] = transcript
                evidence.append(item)
            metadata = {"attachments": evidence}
            if content.get("reference"):
                metadata["reference"] = content["reference"]
            media_text = (PLATFORM_MEDIA_NOTE.format(metadata=json.dumps(metadata, ensure_ascii=False))
                          if evidence or content.get("reference") else "")
            media_texts.append(media_text)
            # Supplied speech and successful ASR retain attachment order. Never
            # derive history from instructions, URLs, reference text or files.
            transcripts.append(speech)
            transcriptions.append(recognized)
            image_counts.append(len(images) - image_start)
            text = str(content.get("text") or "")
            messages.append(text + ("\n" + media_text if media_text else ""))
        output = {"texts": messages, "media_texts": media_texts, "transcripts": transcripts,
                "transcriptions": transcriptions, "images": images, "image_counts": image_counts, "guidance": PLATFORM_MEDIA_GUIDANCE}
        # A budget-only miss cannot recover if retained outcomes already spend
        # the entire allowance. Transient failures are not retained, so their
        # reservations can become available on a later attempt.
        retryable = bool(retry_reasons - {"media_batch_too_large"}) or (
            "media_batch_too_large" in retry_reasons
            and sum(value["bytes"] for value in reusable.values()) < byte_budget
        )
        return _MediaExtraction(output, reusable, retryable)
