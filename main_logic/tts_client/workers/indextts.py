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

"""IndexTTS (local zero-shot voice cloning) TTS worker.

Talks to the OpenAI-compatible ``/v1/audio/speech`` service exposed by the
local IndexTTS plugin, but with three differences from the generic custom
OpenAI worker that matter for a zero-shot cloning model:

* **Longer synthesis units.** IndexTTS re-derives speaker timbre and prosody
  from the reference clip on every request. Splitting a reply at every short
  clause ("嗯。" / "好啦，") gives the model too little text, so each fragment
  drifts in timbre and pitch. Sentences are merged until they reach
  ``INDEXTTS_MIN_SENTENCE_CHARS`` before being sent.
* **Serial synthesis.** A single local model serves all requests; running
  sentences in parallel only queues them behind each other on the GPU and has
  caused stale/overlapping audio. One request at a time.
* **Honours the declared sample rate.** The service declares
  ``audio/pcm; rate=<n>``; the generic worker assumes 24 kHz, which plays a
  22.05 kHz voice 8.8 % fast and ~1.5 semitones sharp.

零样本克隆模型（IndexTTS）每次请求都重新从参考音频起调：句子切得越碎，音色越飘。
这里把短句合并成足够长的段再请求、串行合成、并按服务端声明的采样率重采样。
"""

from __future__ import annotations

import os
import re

import httpx
import numpy as np
import soxr

from .._infra import (
    _resample_audio,
    _run_sentence_tts_worker,
    configured_tts_unavailable_worker,
    log_configured_tts_failure,
)
from .._telemetry import _record_tts_telemetry
from utils.config_manager import _as_bool
from utils.logger_config import get_module_logger
from utils.openai_tts import openai_tts_base_url

logger = get_module_logger(__name__, "Main")

INDEXTTS_PROVIDER_KEY = "indextts"
INDEXTTS_DEFAULT_BASE_URL = "http://127.0.0.1:9884/v1"
INDEXTTS_DEFAULT_MODEL = "indextts25"
INDEXTTS_DEFAULT_VOICE = "default"
INDEXTTS_DEFAULT_SAMPLE_RATE = 24000
# Measured on a 9-epoch fine-tune (CAMPPlus speaker similarity to the reference):
# 3-5 character fragments ~0.55-0.70, 10+ characters ~0.85, a whole reply ~0.89.
# 实测：3~5 字的碎句和参考的音色相似度只有 0.55~0.70，十字以上约 0.85，整段约 0.89。
INDEXTTS_MIN_SENTENCE_CHARS = 18
# The opening segment only needs to be long enough to carry the voice (~8 chars);
# waiting for 18 delayed the first word by ~10 s.
# 第一段只要够撑起音色（约 8 字）就先合成；等满 18 字会让她晚约 10 秒开口。
INDEXTTS_FIRST_SENTENCE_CHARS = 8
_OUTPUT_RATE = 48000
_RATE_RE = re.compile(r"rate\s*=\s*(\d+)", re.IGNORECASE)


def _env_chars(name: str, default: int) -> int:
    raw = os.environ.get(name, "").strip()
    try:
        value = int(raw) if raw else default
    except ValueError:
        value = default
    return max(2, value)


def _min_sentence_chars() -> int:
    return _env_chars("NEKO_INDEXTTS_MIN_SENTENCE_CHARS", INDEXTTS_MIN_SENTENCE_CHARS)


def _first_sentence_chars() -> int:
    return min(
        _env_chars("NEKO_INDEXTTS_FIRST_SENTENCE_CHARS", INDEXTTS_FIRST_SENTENCE_CHARS),
        _min_sentence_chars(),
    )


def _declared_sample_rate(content_type: str) -> int:
    """Sample rate from ``audio/pcm; rate=<n>``; falls back to 24 kHz."""
    match = _RATE_RE.search(content_type or "")
    if match:
        rate = int(match.group(1))
        if 8000 <= rate <= 192000:
            return rate
    return INDEXTTS_DEFAULT_SAMPLE_RATE


def indextts_tts_worker(
    request_queue,
    response_queue,
    audio_api_key,
    voice_id,
    *,
    base_url=INDEXTTS_DEFAULT_BASE_URL,
    model=INDEXTTS_DEFAULT_MODEL,
    voice=INDEXTTS_DEFAULT_VOICE,
    label="IndexTTS",
):
    """IndexTTS: merged-sentence input, serial synthesis, streamed PCM response."""

    audio_api_key = str(audio_api_key or "").strip()
    effective_model = str(model or "").strip() or INDEXTTS_DEFAULT_MODEL
    # The voice is a reference clip name inside the plugin, configured once in the
    # settings page; a character's voice_id from another provider means nothing here.
    # 这里的音色是插件里的参考音频名，以设置页配置为准；别家服务商的角色音色 id 对它无意义。
    effective_voice = str(voice or "").strip() or INDEXTTS_DEFAULT_VOICE

    async def setup(response_queue):
        speech_url = openai_tts_base_url(base_url).rstrip("/") + "/audio/speech"
        headers = {"Content-Type": "application/json"}
        if audio_api_key:
            headers["Authorization"] = f"Bearer {audio_api_key}"
        # A cold model load (first sentence after the plugin's idle unload) can take ~20 s.
        # 插件空闲卸载后第一句要重新加载模型，约 20 秒。
        client = httpx.AsyncClient(timeout=httpx.Timeout(120.0, connect=5.0), trust_env=False)

        async def synthesize(text: str, speech_id: str) -> None:
            payload = {
                "model": effective_model,
                "input": text.strip(),
                "voice": effective_voice,
                "response_format": "pcm",
            }
            async with client.stream("POST", speech_url, json=payload, headers=headers) as response:
                if response.status_code != 200:
                    await response.aread()
                    raise RuntimeError(f"IndexTTS HTTP {response.status_code}")
                _record_tts_telemetry(effective_model, len(text))
                src_rate = _declared_sample_rate(response.headers.get("content-type", ""))
                resampler = None
                if src_rate != _OUTPUT_RATE:
                    resampler = soxr.ResampleStream(src_rate, _OUTPUT_RATE, 1, dtype="float32")
                pending = b""
                received_samples = False
                async for chunk in response.aiter_bytes(chunk_size=4096):
                    if not chunk:
                        continue
                    pcm = pending + chunk
                    even_length = len(pcm) - (len(pcm) % 2)
                    pending = pcm[even_length:]
                    if not even_length:
                        continue
                    received_samples = True
                    out = _resample_audio(
                        np.frombuffer(pcm[:even_length], dtype="<i2"),
                        src_rate, _OUTPUT_RATE, resampler,
                    )
                    if len(out):
                        response_queue.put(out)
                if not received_samples:
                    raise RuntimeError("IndexTTS returned an empty PCM response")
                if resampler is not None:
                    tail = _resample_audio(
                        np.empty(0, dtype=np.int16), src_rate, _OUTPUT_RATE, resampler, last=True,
                    )
                    if len(tail):
                        response_queue.put(tail)

        return synthesize, client.aclose

    _run_sentence_tts_worker(
        request_queue,
        response_queue,
        setup,
        label=label,
        safe_error_provider=INDEXTTS_PROVIDER_KEY,
        max_concurrent=1,
        min_sentence_chars=_min_sentence_chars(),
        first_sentence_min_chars=_first_sentence_chars(),
    )


def _configured_provider(ctx) -> str:
    core_config = ctx.core_config
    if "ttsModelProvider" in core_config:
        return str(core_config.get("ttsModelProvider") or "").strip()
    try:
        raw = ctx.cm.load_json_config("core_config.json", {}) or {}
    except Exception:
        log_configured_tts_failure(INDEXTTS_PROVIDER_KEY, "selection")
        return ""
    return str(raw.get("ttsModelProvider") or "").strip()


def _indextts_is_selected(ctx) -> bool:
    """Selected by the TTS dropdown (``ttsModelProvider == 'indextts'``)."""
    if not _as_bool(ctx.core_config.get("ENABLE_CUSTOM_API"), False):
        return False
    return _configured_provider(ctx) == INDEXTTS_PROVIDER_KEY


def _indextts_resolve(ctx):
    try:
        raw = ctx.cm.load_json_config("core_config.json", {}) or {}
        base_url = str(raw.get("ttsModelUrl") or "").strip() or INDEXTTS_DEFAULT_BASE_URL
        model = str(raw.get("ttsModelId") or "").strip() or INDEXTTS_DEFAULT_MODEL
        configured_voice = str(raw.get("ttsVoiceId") or "").strip() or INDEXTTS_DEFAULT_VOICE
        openai_tts_base_url(base_url)
    except Exception:
        log_configured_tts_failure(INDEXTTS_PROVIDER_KEY, "configuration")
        return configured_tts_unavailable_worker, "", INDEXTTS_PROVIDER_KEY

    from functools import partial

    worker = partial(
        indextts_tts_worker,
        base_url=base_url,
        model=model,
        voice=configured_voice,
        label="IndexTTS（本地克隆）",
    )
    return worker, str(raw.get("ttsModelApiKey") or "").strip(), INDEXTTS_PROVIDER_KEY
