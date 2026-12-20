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

"""OpenAI TTS worker."""

from functools import partial
from inspect import signature
from urllib.parse import urlparse

import httpx2 as httpx
import numpy as np
import soxr

from .._http_pool import install_stale_connection_retry, tts_http_limits
from .._infra import (
    TTS_SHUTDOWN_SENTINEL,
    _resample_audio,
    _run_sentence_tts_worker,
    configured_tts_unavailable_worker,
    emit_interrupt_ack,
    log_configured_tts_failure,
)
from .._telemetry import _record_tts_telemetry
from utils.config_manager import _as_bool
from utils.logger_config import get_module_logger
from utils.openai_tts import (
    OPENAI_TTS_DEFAULT_MODEL,
    OPENAI_TTS_DEFAULT_VOICE,
    OPENAI_TTS_PCM_SAMPLE_RATE,
    build_openai_tts_payload,
    openai_tts_base_url,
    openai_tts_extra_body,
    openai_tts_pcm_format,
    openai_tts_sdk_options,
)

logger = get_module_logger(__name__, "Main")

# The SDK's default pool size (openai DEFAULT_CONNECTION_LIMITS), kept as is.
_OPENAI_SDK_MAX_CONNECTIONS = 1000
_OPENAI_SDK_MAX_KEEPALIVE_CONNECTIONS = 100

# Explicit per-sentence HTTP timeout aligned with sibling HTTP TTS workers
# (cogtts / doubao / minimax / qwen_token_plan), overriding the OpenAI SDK's
# 600s read/write/pool defaults.
OPENAI_TTS_HTTP_TIMEOUT = httpx.Timeout(connect=10.0, read=60.0, write=10.0, pool=10.0)

def _openai_auth_client_kwargs(client_type, audio_api_key):
    """Build SDK credentials for authenticated and auth-free endpoints."""
    client_kwargs = {"api_key": audio_api_key or ""}
    if audio_api_key:
        return client_kwargs

    # OpenAI SDK 2.34+ rejects empty keys by default but offers a credential-free compatibility switch; older versions lack that parameter.
    # Disable initialization checks only when the current SDK explicitly supports it; still remove Authorization explicitly at request time.
    try:
        supports_auth_free = "_enforce_credentials" in signature(client_type).parameters
    except (TypeError, ValueError):
        supports_auth_free = False
    if supports_auth_free:
        client_kwargs["_enforce_credentials"] = False
    return client_kwargs


def _openai_endpoint_query_http_client(client_type, endpoint_query):
    """Build an SDK HTTP client that preserves the configured endpoint query."""

    # Let httpx only normalize any non-ASCII characters into valid URL bytes; preserve duplicate keys,
    # order, and trailing slashes exactly as configured.
    endpoint_query_bytes = httpx.URL(
        f"https://openai-tts-query.invalid/?{endpoint_query}"
    ).query

    async def inject_endpoint_query(request):
        request_query = request.url.query
        combined_query = endpoint_query_bytes
        if request_query:
            combined_query += b"&" + request_query
        request.url = request.url.copy_with(query=combined_query)

    return client_type(event_hooks={"request": [inject_endpoint_query]})


def _openai_pcm_to_mono(pcm: bytes, channels: int, *, big_endian: bool = False) -> np.ndarray:
    """Decode whole int16 frames and downmix them to mono."""

    audio = np.frombuffer(pcm, dtype=">i2" if big_endian else "<i2")
    if channels <= 1:
        return audio.astype(np.int16, copy=False)
    mixed = audio.reshape(-1, channels).astype(np.int32).mean(axis=1)
    return np.round(mixed).astype(np.int16)


def openai_tts_worker(
    request_queue,
    response_queue,
    audio_api_key,
    voice_id,
    *,
    base_url=None,
    model=OPENAI_TTS_DEFAULT_MODEL,
    voice=OPENAI_TTS_DEFAULT_VOICE,
    label="OpenAI TTS",
    safe_error_provider=None,
):
    """OpenAI-compatible TTS: sentence input with a streamed PCM response."""

    # Normalize once so whitespace-only credentials use the auth-free path.
    # Keys containing only whitespace in configuration or environment variables count as missing; otherwise the SDK incorrectly sends
    # ``Authorization: Bearer <whitespace>``, inconsistent with credential-free connectivity testing.
    audio_api_key = str(audio_api_key or "").strip()

    try:
        from openai import (
            AsyncOpenAI,
            DefaultAsyncHttpxClient,
            omit as openai_omit,
        )
    except ImportError:
        logger.error("❌ 无法导入 openai 库，OpenAI TTS 不可用")
        response_queue.put(("__ready__", False))
        while True:
            try:
                sid, tts_text = request_queue.get()
                if sid == TTS_SHUTDOWN_SENTINEL:
                    break
                if sid == "__interrupt__":
                    emit_interrupt_ack(response_queue, tts_text)
                    continue
            except Exception:
                break
        return

    effective_model = str(model or "").strip() or OPENAI_TTS_DEFAULT_MODEL
    effective_voice = str(voice_id or "").strip() or str(voice or "").strip()

    async def setup(response_queue):
        client_kwargs = _openai_auth_client_kwargs(AsyncOpenAI, audio_api_key)
        # The SDK's own client and pool size, with the TTS keep-alive window
        # and the one-time retry on a connection the server already dropped.
        http_client_type = partial(
            DefaultAsyncHttpxClient,
            limits=tts_http_limits(
                max_connections=_OPENAI_SDK_MAX_CONNECTIONS,
                max_keepalive_connections=_OPENAI_SDK_MAX_KEEPALIVE_CONNECTIONS,
            ),
        )
        endpoint_query = None
        if base_url:
            # Validate/normalize inside setup so configuration failures travel
            # through the shared worker skeleton's normal __ready__ channel.
            # Configuration errors must use the unified not-ready signal rather than silently exiting outside the thread.
            sdk_base_url, endpoint_query = openai_tts_sdk_options(base_url)
            client_kwargs["base_url"] = sdk_base_url
        if endpoint_query:
            http_client = _openai_endpoint_query_http_client(
                http_client_type,
                endpoint_query,
            )
        else:
            http_client = http_client_type()
        client_kwargs["http_client"] = install_stale_connection_retry(http_client)
        client_kwargs["timeout"] = OPENAI_TTS_HTTP_TIMEOUT
        # Align with sibling raw-httpx TTS workers (cogtts / doubao / minimax /
        # qwen_token_plan): stale-connection drops are retried once below, while
        # 429/5xx surface promptly to the TTS error/fallback path rather than
        # stalling live speech playback across multiple SDK backoff retries.
        client_kwargs["max_retries"] = 0
        client = AsyncOpenAI(**client_kwargs)
        # Derive vendor extensions and the log host from the URL the SDK will
        # actually call: without ``base_url`` the SDK honors ``OPENAI_BASE_URL``.
        effective_base_url = str(client.base_url)
        extra_body = openai_tts_extra_body(effective_base_url)
        base_payload = build_openai_tts_payload("", effective_model, effective_voice)
        # Only the hostname is logged: the configured URL may carry signed query values.
        endpoint_host = (urlparse(effective_base_url).hostname or "").lower() or "unknown"
        logged_formats = set()
        requested_rate = extra_body.get("sample_rate")

        def resolve_pcm_format(response):
            sample_rate, channels, big_endian = openai_tts_pcm_format(
                response.headers.get("content-type")
            )
            from_header = sample_rate is not None
            if not from_header:
                sample_rate = OPENAI_TTS_PCM_SAMPLE_RATE
            format_key = (sample_rate, channels, big_endian, from_header)
            if format_key not in logged_formats:
                # Log once per distinct format so per-sentence requests do not flood the log.
                logged_formats.add(format_key)
                if from_header and requested_rate and sample_rate != requested_rate:
                    # The header wins, but a pinned host contradicting its own request is worth
                    # surfacing when a maintainer investigates odd playback speed.
                    logger.warning(
                        "OpenAI TTS PCM Content-Type rate differs from requested sample_rate: "
                        "host=%s rate=%d requested=%d",
                        endpoint_host,
                        sample_rate,
                        requested_rate,
                    )
                if from_header:
                    logger.info(
                        "OpenAI TTS PCM format from Content-Type: host=%s rate=%d channels=%d",
                        endpoint_host,
                        sample_rate,
                        channels,
                    )
                else:
                    logger.info(
                        "OpenAI TTS PCM Content-Type has no rate; using the OpenAI 24 kHz contract: host=%s rate=%d channels=%d",
                        endpoint_host,
                        sample_rate,
                        channels,
                    )
            return sample_rate, channels, big_endian

        async def synthesize(text: str, speech_id: str) -> None:
            request_kwargs = {**base_payload, "input": text}
            if extra_body:
                request_kwargs["extra_body"] = extra_body
            if not audio_api_key:
                # New SDKs also check authentication before sending requests; Omit ensures credential-free services
                # receive neither placeholder nor whitespace Bearer headers.
                request_kwargs["extra_headers"] = {
                    "Authorization": openai_omit,
                }
            async with client.audio.speech.with_streaming_response.create(
                **request_kwargs,
            ) as response:
                _record_tts_telemetry(effective_model, len(text))
                # Providers that ignore the 24 kHz contract usually say so in
                # Content-Type (e.g. ``audio/pcm; rate=44100``); trust that over the default.
                source_rate, channels, big_endian = resolve_pcm_format(response)
                frame_bytes = 2 * channels
                pending = b""
                received_samples = False
                resampler = soxr.ResampleStream(
                    source_rate,
                    48000,
                    1,
                    dtype="float32",
                )
                async for chunk in response.iter_bytes(chunk_size=4096):
                    if chunk:
                        pcm = pending + chunk
                        whole_length = len(pcm) - (len(pcm) % frame_bytes)
                        pending = pcm[whole_length:]
                        if not whole_length:
                            continue
                        audio_array = _openai_pcm_to_mono(
                            pcm[:whole_length],
                            channels,
                            big_endian=big_endian,
                        )
                        received_samples = True
                        resampled = _resample_audio(
                            audio_array,
                            source_rate,
                            48000,
                            resampler,
                        )
                        if len(resampled):
                            response_queue.put(resampled)

                if pending:
                    raise RuntimeError("OpenAI TTS returned a truncated PCM sample")
                if not received_samples:
                    raise RuntimeError("OpenAI TTS returned an empty PCM response")

                tail = _resample_audio(
                    np.empty(0, dtype=np.int16),
                    source_rate,
                    48000,
                    resampler,
                    last=True,
                )
                if len(tail):
                    response_queue.put(tail)

        return synthesize, client.close

    _run_sentence_tts_worker(
        request_queue,
        response_queue,
        setup,
        label=label,
        safe_error_provider=safe_error_provider,
    )


def _custom_openai_tts_is_selected(ctx) -> bool:
    """Whether the user selected the custom OpenAI-compatible TTS endpoint."""

    if not _as_bool(ctx.core_config.get("ENABLE_CUSTOM_API"), False):
        return False
    if str(ctx.core_config.get("ttsModelProvider") or "").strip() != "custom":
        return False

    configured_voice = str(ctx.core_config.get("ttsVoiceId") or "").strip()
    selected_voice = str(ctx.voice_id or "").strip()
    if selected_voice and configured_voice and selected_voice != configured_voice:
        return False

    # The exact configured voice is an explicit Custom API selection and wins
    # even if an old clone with the same ID still exists in voice storage.
    # When the character's selected voice matches the configured voice, custom APIs take precedence over historical clones with the same name.
    exact_configured_voice = bool(selected_voice and selected_voice == configured_voice)
    if (
        not exact_configured_voice
        and selected_voice
        and ctx.has_custom_voice
        and ctx.voice_meta
    ):
        return False

    effective_voice = selected_voice or configured_voice
    return bool(
        str(ctx.core_config.get("ttsModelUrl") or "").strip()
        and str(ctx.core_config.get("ttsModelId") or "").strip()
        and effective_voice
    )


def _custom_openai_tts_resolve(ctx):
    try:
        raw = ctx.cm.load_json_config("core_config.json", {}) or {}
        base_url = str(raw.get("ttsModelUrl") or "").strip()
        model = str(raw.get("ttsModelId") or "").strip()
        configured_voice = str(raw.get("ttsVoiceId") or "").strip()
        effective_voice = str(ctx.voice_id or "").strip() or configured_voice

        # Validate before spawning the network worker, but retain the provider
        # identity so the shared supervisor can sanitize and replay on fallback.
        # Validate configuration before starting the thread; retain provider identity on failure so supervision can fall back safely.
        openai_tts_base_url(base_url)
        build_openai_tts_payload("", model, effective_voice)
    except Exception:
        # The exception can contain a signed URL, credential, or provider echo.
        # Log only stable error codes and stages for configuration-read/validation exceptions, never raw exception content.
        log_configured_tts_failure("custom", "configuration")
        return configured_tts_unavailable_worker, "", "custom"

    worker = partial(
        openai_tts_worker,
        base_url=base_url,
        model=model,
        voice=configured_voice,
        label="自定义 TTS API (Custom OpenAI-compatible TTS)",
        safe_error_provider="custom",
    )
    return worker, str(raw.get("ttsModelApiKey") or "").strip(), "custom"
