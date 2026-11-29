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
# 分段门槛：把短句合并到这么长才发一段。零样本克隆每次请求都重新起调，
# 段越碎，句与句之间的自然停顿/换气/抑扬就丢得越干净——拆出来的小段被宿主
# 硬拼在一起，中间零停顿，就是「一段一段、没真人感、没气息」的根源。
# 千问实时语音（qwen3-omni）是端到端整句生成，句间停顿气息是模型原生带出来的；
# 我们做不到端到端，但可以让 IndexTTS **尽量一次合成完整的回复**，把「在哪里
# 停顿、怎么换气」交给 gpt 模型自己按标点处理，而不是我们提前把它切碎。
# 实测 50 字以内整段合成最自然（音色相似度也最高，整段约 0.89）；超过 50 字
# 才在句号处拆段，避免单段过长拖慢首字、也避免 gpt 生成质量下降。
INDEXTTS_MIN_SENTENCE_CHARS = 50
# 首段门槛：设成和 min 一样 = 不做「逗号处提前拆首段」。
# 原来的 8 字首段优化会在逗号处把一句话拦腰切开（「我们今天一起出去玩，然后…」
# → 拆在逗号），这正是「不该分段的地方分了段」。取消它，只在句号/问号/感叹号
# 处拆，代价是首字稍晚（整段合成完才出第一块音频，热状态下约多等几秒）。
INDEXTTS_FIRST_SENTENCE_CHARS = 50
_OUTPUT_RATE = 48000
_RATE_RE = re.compile(r"rate\s*=\s*(\d+)", re.IGNORECASE)

# 情绪 → 语气：合成前按这句回复文本猜一个情绪标签，让插件按情绪注入语气。
# 轻量关键词启发式，与 system_router/emotion.py 的降级回退同思路（无 LLM 调用、
# 微秒级）；只覆盖主情绪，猜不到就 neutral（不注入、走原声）。英文/日文暂不覆盖，
# 回 neutral，安全不跑偏。
_EMOTION_HINTS = {
    "happy": ("开心", "高兴", "快乐", "太棒", "好耶", "哈哈", "嘻嘻", "喜欢", "爱你",
              "可爱", "太好了", "真开心", "幸福", "兴奋", "棒极了"),
    "sad": ("难过", "伤心", "悲伤", "不开心", "想哭", "失落", "委屈", "心疼", "遗憾",
            "失望", "沮丧", "低落", "寂寞", "孤独", "忧郁"),
    "angry": ("生气", "愤怒", "讨厌", "烦死", "气死", "可恶", "混蛋", "别烦", "闭嘴",
              "发火", "恼火", "真烦", "受不了"),
    "surprised": ("哇", "天啊", "竟然", "居然", "没想到", "惊讶", "震惊", "不会吧",
                  "真的假的", "不可思议", "太神奇"),
}


def _infer_emotion(text: str) -> str:
    """按文本关键词猜一个情绪标签（happy/sad/angry/surprised/neutral）。"""
    t = text or ""
    if not t:
        return "neutral"
    best, best_score = "neutral", 0
    for label, words in _EMOTION_HINTS.items():
        score = sum(t.count(w) for w in words)
        if score > best_score:
            best, best_score = label, score
    return best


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
            # 情绪 → 语气：让插件按这句回复的情绪注入语气（插件侧按标签映射成
            # 8 维情绪向量；不支持/neutral 时插件忽略、走原声）。
            emotion = _infer_emotion(text)
            if emotion != "neutral":
                payload["emotion"] = emotion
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
