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

"""OpenAI Realtime TTS worker using ``gpt-realtime-2.1-mini``.

Replaces OpenAI's retired HTTP ``/v1/audio/speech`` models (tts-1, tts-1-hd,
gpt-4o-mini-tts) for native OpenAI sessions. Custom OpenAI-compatible HTTP
endpoints continue using ``workers/openai.py``.
"""

from __future__ import annotations

import asyncio
import base64
import json

import numpy as np
import soxr
import websockets

from utils.config_manager import get_config_manager
from utils.logger_config import get_module_logger
from utils.tts.native_voice_registry import (
    make_native_tts_resolver,
    register_tts_worker_resolver,
)
from utils.tts.providers.openai import (
    OPENAI_LEGACY_VOICE_ALIASES,
    OPENAI_REALTIME_TTS_DEFAULT_MODEL,
    OPENAI_REALTIME_TTS_DEFAULT_URL,
    OPENAI_REALTIME_TTS_SAMPLE_RATE,
    build_openai_realtime_tts_response_create,
    build_openai_realtime_tts_session_update,
    normalize_openai_tts_voice,
    openai_realtime_tts_headers,
    openai_realtime_tts_ws_url,
)

from .._infra import (
    _resample_audio,
    _run_sentence_tts_worker,
    _ws_is_open,
    classify_server_close,
)
from .._telemetry import _record_tts_telemetry

logger = get_module_logger(__name__, "Main")

_OPENAI_REALTIME_OPEN_TIMEOUT = 10.0
_OPENAI_REALTIME_CLOSE_TIMEOUT = 0.5
_OPENAI_REALTIME_HANDSHAKE_TIMEOUT = 15.0
_OPENAI_REALTIME_RESPONSE_TIMEOUT = 60.0

_AUDIO_DELTA_EVENTS = frozenset({
    "response.output_audio.delta",
    "response.audio.delta",
})


class _OpenAIRealtimeTtsError(RuntimeError):
    """Non-retryable protocol or upstream error from OpenAI Realtime TTS."""


def _format_realtime_error(error_obj: object, fallback: str = "OpenAI Realtime TTS error") -> str:
    """Format an OpenAI Realtime ``error`` payload into a concise diagnostic string."""
    if isinstance(error_obj, dict):
        parts = []
        err_type = str(error_obj.get("type") or "").strip()
        err_code = str(error_obj.get("code") or "").strip()
        err_msg = str(error_obj.get("message") or "").strip()
        if err_type:
            parts.append(err_type)
        if err_code:
            parts.append(err_code)
        prefix = "/".join(parts)
        if prefix and err_msg:
            return f"{prefix}: {err_msg}"
        if err_msg:
            return err_msg
        if prefix:
            return prefix
    text = str(error_obj or "").strip()
    return text or fallback


def _resolve_openai_realtime_base_url(base_url: str | None) -> str:
    """Resolve the WebSocket base URL, honoring explicit overrides or OpenAI CORE_URL."""
    explicit = str(base_url or "").strip()
    if explicit:
        return explicit
    try:
        core_cfg = get_config_manager().get_core_config() or {}
        if str(core_cfg.get("CORE_API_TYPE") or "").strip().lower() == "openai":
            core_url = str(core_cfg.get("CORE_URL") or "").strip()
            if core_url:
                return core_url
    except Exception:
        # Config lookup may fail in isolated unit/worker contexts; fall back to default URL.
        logger.debug("Falling back to default OpenAI Realtime TTS URL", exc_info=True)
    return OPENAI_REALTIME_TTS_DEFAULT_URL


async def _configure_realtime_tts_session(ws, canonical_voice: str) -> None:
    """Send GA ``session.update`` and wait for ``session.updated``."""
    await ws.send(json.dumps(build_openai_realtime_tts_session_update(canonical_voice)))
    async with asyncio.timeout(_OPENAI_REALTIME_HANDSHAKE_TIMEOUT):
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            event = json.loads(raw)
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "")
            if event_type == "session.updated":
                return
            if event_type == "error":
                raise _OpenAIRealtimeTtsError(
                    _format_realtime_error(event.get("error"), "OpenAI Realtime session.update failed")
                )
    raise RuntimeError("OpenAI Realtime TTS closed before session.updated")


async def _stream_realtime_tts_response(
    ws,
    text: str,
    canonical_voice: str,
    on_pcm_chunk,
    *,
    timeout: float = _OPENAI_REALTIME_RESPONSE_TIMEOUT,
) -> bool:
    """Send an out-of-band ``response.create`` and stream decoded 24 kHz PCM16 chunks.

    Returns True if at least one audio sample was delivered to ``on_pcm_chunk``.
    """
    await ws.send(
        json.dumps(
            build_openai_realtime_tts_response_create(text, canonical_voice),
            ensure_ascii=False,
        )
    )
    pending = b""
    received_samples = False

    async with asyncio.timeout(timeout):
        async for raw in ws:
            if isinstance(raw, bytes):
                continue
            event = json.loads(raw)
            if not isinstance(event, dict):
                continue
            event_type = str(event.get("type") or "")
            if event_type in _AUDIO_DELTA_EVENTS:
                delta_b64 = event.get("delta")
                if not isinstance(delta_b64, str) or not delta_b64:
                    continue
                chunk = base64.b64decode(delta_b64)
                if not chunk:
                    continue
                pcm = pending + chunk
                aligned = len(pcm) & ~1
                pending = pcm[aligned:]
                if aligned:
                    received_samples = True
                    on_pcm_chunk(pcm[:aligned])
            elif event_type == "error":
                raise _OpenAIRealtimeTtsError(
                    _format_realtime_error(event.get("error"))
                )
            elif event_type == "response.done":
                response_obj = event.get("response") or {}
                status = str(response_obj.get("status") or "").strip().lower()
                status_details = response_obj.get("status_details") or {}
                if status == "failed":
                    raise _OpenAIRealtimeTtsError(
                        _format_realtime_error(
                            status_details.get("error"),
                            "OpenAI Realtime TTS response failed",
                        )
                    )
                if status == "cancelled":
                    raise _OpenAIRealtimeTtsError("OpenAI Realtime TTS response cancelled")
                if status == "incomplete":
                    reason = str(status_details.get("reason") or "").strip()
                    detail = f" ({reason})" if reason else ""
                    raise _OpenAIRealtimeTtsError(
                        f"OpenAI Realtime TTS response incomplete{detail}"
                    )
                if status != "completed":
                    raise _OpenAIRealtimeTtsError(
                        f"OpenAI Realtime TTS unexpected response status: {status or 'missing'}"
                    )
                break
        else:
            raise RuntimeError("OpenAI Realtime TTS closed before response.done")

    if pending:
        raise RuntimeError("OpenAI Realtime TTS returned a truncated PCM sample")
    if not received_samples:
        raise RuntimeError("OpenAI Realtime TTS returned an empty PCM response")
    return True


async def synthesize_openai_realtime_tts_pcm(
    text: str,
    *,
    api_key: str,
    voice_id: str | None = None,
    base_url: str | None = None,
    model: str | None = None,
    timeout: float = 30.0,
) -> bytes:
    """Synthesize a single utterance via OpenAI Realtime API and return 24 kHz PCM16 bytes."""
    canonical_voice, _ = normalize_openai_tts_voice(voice_id)
    ws_url = openai_realtime_tts_ws_url(
        _resolve_openai_realtime_base_url(base_url),
        model or OPENAI_REALTIME_TTS_DEFAULT_MODEL,
    )
    headers = openai_realtime_tts_headers(api_key)
    chunks: list[bytes] = []

    async with websockets.connect(
        ws_url,
        additional_headers=headers,
        open_timeout=_OPENAI_REALTIME_OPEN_TIMEOUT,
        close_timeout=_OPENAI_REALTIME_CLOSE_TIMEOUT,
    ) as ws:
        await _configure_realtime_tts_session(ws, canonical_voice)
        await _stream_realtime_tts_response(
            ws,
            text,
            canonical_voice,
            chunks.append,
            timeout=timeout,
        )

    return b"".join(chunks)


def openai_realtime_tts_worker(
    request_queue,
    response_queue,
    audio_api_key,
    voice_id,
    *,
    base_url: str | None = None,
    model: str = OPENAI_REALTIME_TTS_DEFAULT_MODEL,
    label: str = "OpenAI Realtime TTS",
):
    """OpenAI Realtime TTS worker: per-sentence verbatim synthesis over Realtime GA WebSocket."""
    requested_voice_id = str(voice_id or "").strip()
    canonical_voice, recognized = normalize_openai_tts_voice(requested_voice_id)
    if requested_voice_id:
        lowered = requested_voice_id.casefold()
        if lowered in OPENAI_LEGACY_VOICE_ALIASES:
            logger.info(
                "OpenAI Realtime TTS mapped retired voice '%s' -> '%s'",
                requested_voice_id,
                canonical_voice,
            )
        elif not recognized:
            logger.warning(
                "OpenAI Realtime TTS voice '%s' is not in the supported catalog; falling back to '%s'",
                requested_voice_id,
                canonical_voice,
            )

    effective_model = str(model or "").strip() or OPENAI_REALTIME_TTS_DEFAULT_MODEL
    effective_api_key = str(audio_api_key or "").strip()
    effective_base_url = _resolve_openai_realtime_base_url(base_url)

    async def setup(response_queue):
        ws_url = openai_realtime_tts_ws_url(effective_base_url, effective_model)
        headers = openai_realtime_tts_headers(effective_api_key)
        ws_lock = asyncio.Lock()
        ws = None

        async def close_ws() -> None:
            nonlocal ws
            socket = ws
            ws = None
            if socket is not None:
                try:
                    await socket.close()
                except Exception:
                    # Best-effort teardown on an already closing/broken socket.
                    logger.debug("Ignoring close error on OpenAI Realtime TTS socket", exc_info=True)

        async def ensure_connected() -> tuple[object, bool]:
            nonlocal ws
            if _ws_is_open(ws):
                return ws, True
            await close_ws()
            socket = await websockets.connect(
                ws_url,
                additional_headers=headers,
                open_timeout=_OPENAI_REALTIME_OPEN_TIMEOUT,
                close_timeout=_OPENAI_REALTIME_CLOSE_TIMEOUT,
            )
            try:
                await _configure_realtime_tts_session(socket, canonical_voice)
            except BaseException:
                try:
                    await socket.close()
                except Exception:
                    # Preserve the original handshake failure if closing the socket also fails.
                    logger.debug("Ignoring close error after handshake failure", exc_info=True)
                raise
            ws = socket
            return ws, False

        async def synthesize(text: str, speech_id: str) -> None:
            async with ws_lock:
                _record_tts_telemetry(effective_model, len(text))
                for attempt in range(2):
                    socket, reused = await ensure_connected()
                    resampler = soxr.ResampleStream(
                        OPENAI_REALTIME_TTS_SAMPLE_RATE,
                        48000,
                        1,
                        dtype="float32",
                    )
                    emitted_audio = False

                    def handle_pcm(pcm_bytes: bytes) -> None:
                        nonlocal emitted_audio
                        audio_array = np.frombuffer(pcm_bytes, dtype="<i2")
                        resampled = _resample_audio(
                            audio_array,
                            OPENAI_REALTIME_TTS_SAMPLE_RATE,
                            48000,
                            resampler,
                        )
                        if len(resampled):
                            emitted_audio = True
                            response_queue.put(resampled)

                    try:
                        await _stream_realtime_tts_response(
                            socket,
                            text,
                            canonical_voice,
                            handle_pcm,
                        )
                    except asyncio.CancelledError:
                        # Drop the socket on interrupt so cancelled audio frames cannot leak
                        # into the next utterance.
                        await close_ws()
                        raise
                    except (_OpenAIRealtimeTtsError, TimeoutError, asyncio.TimeoutError):
                        await close_ws()
                        raise
                    except Exception as exc:
                        await close_ws()
                        if (
                            attempt == 0
                            and reused
                            and not emitted_audio
                            and classify_server_close(exc) is None
                        ):
                            logger.info(
                                "OpenAI Realtime TTS stale socket dropped before audio; reconnecting once"
                            )
                            continue
                        raise

                    tail = _resample_audio(
                        np.empty(0, dtype=np.int16),
                        OPENAI_REALTIME_TTS_SAMPLE_RATE,
                        48000,
                        resampler,
                        last=True,
                    )
                    if len(tail):
                        response_queue.put(tail)
                    return

        return synthesize, close_ws

    _run_sentence_tts_worker(
        request_queue,
        response_queue,
        setup,
        label=label,
    )


# OpenAI built-in voices share CORE_API_KEY with realtime/LLM endpoints; they do not use custom TTS slots.
register_tts_worker_resolver(
    "openai",
    make_native_tts_resolver(openai_realtime_tts_worker, "core_api_key"),
)
