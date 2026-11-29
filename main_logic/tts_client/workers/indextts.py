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

# 情绪 → 语气：合成前按回复文本推一个情绪，直接换算成 IndexTTS 的 8 维情绪向量
# （happy, angry, sad, afraid, disgusted, melancholic, surprised, calm）。
# 只用一个标签、固定强度时，「难过」和「想哭」听起来一样，气声、哽咽都出不来。
# 这里细分出更多语气，并按关键词命中数调强度。实测（同一句难过台词，各合成 2 次）：
#   不注入：         气声比 0.19  停顿 30%  音色相似 0.88
#   旧做法 sad=0.7： 气声比 0.22  停顿 46%  音色相似 0.87
#   想哭配方：       气声比 0.27  停顿 57%  音色相似 0.83
# 向量总和越大情绪越重、越偏离原声，所以总和封顶 0.8（与上游 webui 的归一化一致）。
_EMO_DIMS = ("happy", "angry", "sad", "afraid", "disgusted", "melancholic", "surprised", "calm")
_EMOTION_STYLES = {
    # 风格: (基础向量, 满强度向量)；强度按命中数在两者之间插值
    "happy":     ({"happy": 0.45}, {"happy": 0.7, "surprised": 0.1}),
    "excited":   ({"happy": 0.45, "surprised": 0.15}, {"happy": 0.55, "surprised": 0.25}),
    "shy":       ({"happy": 0.25, "calm": 0.25}, {"happy": 0.3, "calm": 0.35}),
    "sad":       ({"sad": 0.45, "melancholic": 0.15}, {"sad": 0.6, "melancholic": 0.2}),
    "crying":    ({"sad": 0.55, "melancholic": 0.15}, {"sad": 0.65, "melancholic": 0.15}),
    # 这把声音上 afraid 维度只要约 0.3 就开始念错字（「外面好黑」→「七幼人」），melancholic
    # 超过约 0.3 会吞字（「好想你」→「呃呃呃」）：afraid 不用，melancholic 压在 0.2，
    # 用 sad / calm 补足情绪量。
    "lonely":    ({"sad": 0.35, "melancholic": 0.15, "calm": 0.1}, {"sad": 0.45, "melancholic": 0.2, "calm": 0.1}),
    "whisper":   ({"calm": 0.45, "melancholic": 0.15}, {"calm": 0.55, "melancholic": 0.2}),
    "angry":     ({"angry": 0.5}, {"angry": 0.7, "disgusted": 0.1}),
    "sulky":     ({"angry": 0.25, "sad": 0.25}, {"angry": 0.3, "sad": 0.3, "disgusted": 0.1}),
    "afraid":    ({"sad": 0.35, "calm": 0.15}, {"sad": 0.45, "calm": 0.15}),
    "surprised": ({"surprised": 0.55}, {"surprised": 0.7, "happy": 0.1}),
}
# 关键词（简繁都收）。顺序有意义：更具体的风格排前面，同分时先命中的赢。
_EMOTION_HINTS = (
    ("crying", ("想哭", "要哭", "哭了", "在哭", "哭出来", "呜呜", "嗚嗚", "呜", "嗚", "哽咽",
                "眼泪", "眼淚", "泪", "淚", "不要我了", "别丢下", "別丟下", "抽泣")),
    # 「乖」单独出现太常见（「乖乖认错」），只收「乖，」这种哄人的用法
    ("whisper", ("嘘", "噓", "小声", "小聲", "悄悄", "轻轻", "輕輕", "晚安", "睡吧", "乖，",
                 "乖乖睡", "别吵", "別吵", "耳边", "耳邊", "闭上眼", "閉上眼", "眼睛闭上",
                 "眼睛閉上", "放心睡", "歇会儿", "歇會兒", "声音调小", "聲音調小")),
    ("lonely", ("寂寞", "孤单", "孤單", "孤独", "孤獨", "好想你", "想你了", "一个人", "一個人",
                "没人", "沒人", "空荡荡", "空蕩蕩")),
    # 嘴硬（「我才没哭」「谁要你管」）其实是委屈，按赌气处理：带一点难过，不当成没情绪
    ("sulky", ("哼", "才不", "才没", "才沒", "不理你", "坏蛋", "壞蛋", "笨蛋", "讨厌啦", "討厭啦",
               "人家", "谁要", "誰要", "逼我", "得意")),
    ("shy", ("害羞", "脸红", "臉紅", "不好意思", "羞", "讨厌啦", "嘿嘿", "那个……", "其实")),
    ("excited", ("太好了", "好耶", "太棒", "耶", "超开心", "超開心", "兴奋", "興奮", "激动", "激動")),
    ("sad", ("难过", "難過", "伤心", "傷心", "委屈", "心疼", "失落", "失望", "沮丧", "沮喪",
             "低落", "遗憾", "遺憾", "对不起", "對不起", "舍不得", "捨不得", "心里难受", "心裡難受",
             "不要你", "弄丢", "弄丟", "别走", "別走", "离开我", "離開我")),
    ("afraid", ("害怕", "好怕", "怕怕", "吓死", "嚇死", "恐怖", "不敢", "发抖", "發抖")),
    ("angry", ("生气", "生氣", "气死", "氣死", "愤怒", "憤怒", "烦死", "煩死", "可恶", "可惡",
               "闭嘴", "閉嘴", "受不了", "滚", "滾")),
    ("surprised", ("哇", "天啊", "竟然", "居然", "没想到", "沒想到", "不会吧", "不會吧",
                   "真的假的", "诶？", "欸？")),
    ("happy", ("开心", "開心", "高兴", "高興", "快乐", "快樂", "哈哈", "嘻嘻", "喜欢", "喜歡",
               "爱你", "愛你", "可爱", "可愛", "幸福", "好棒")),
)
_EMO_SUM_CAP = 0.8


def _infer_emotion_style(text: str) -> tuple[str, int]:
    """按关键词猜语气风格，返回 (风格, 命中数)；猜不到返回 ("neutral", 0)。"""
    t = text or ""
    best, best_score = "neutral", 0
    for style, words in _EMOTION_HINTS:
        score = sum(t.count(w) for w in words)
        if score > best_score:
            best, best_score = style, score
    return best, best_score


def _emotion_vector(text: str) -> list[float] | None:
    """回复文本 → 8 维情绪向量；中性返回 None（不注入，走原声）。"""
    style, hits = _infer_emotion_style(text)
    if style == "neutral":
        return None
    base, full = _EMOTION_STYLES[style]
    # 命中 1 次用基础强度，3 次及以上用满强度；句子里有省略号/感叹号叠加一点
    k = min(1.0, (hits - 1) / 2)
    if style in ("crying", "sad", "lonely", "whisper") and ("……" in text or "..." in text):
        k = min(1.0, k + 0.35)
    if style in ("excited", "angry", "surprised") and ("！" in text or "!" in text):
        k = min(1.0, k + 0.35)
    vec = [base.get(d, 0.0) * (1 - k) + full.get(d, 0.0) * k for d in _EMO_DIMS]
    total = sum(vec)
    if total > _EMO_SUM_CAP:
        vec = [v * _EMO_SUM_CAP / total for v in vec]
    return [round(v, 4) for v in vec]


def _infer_emotion(text: str) -> str:
    """兼容旧接口：返回粗粒度标签（happy/sad/angry/surprised/neutral）。"""
    style, _ = _infer_emotion_style(text)
    return {
        "excited": "happy", "shy": "happy", "crying": "sad", "lonely": "sad",
        "whisper": "neutral", "sulky": "angry", "afraid": "sad",
    }.get(style, style)


# 哭腔/气声这类语气，靠停顿换气才出得来：把逗号换成省略号，让模型在这里停一下、带出气息。
# 只动标点，不改字。
_BREATHY_STYLES = ("crying", "lonely", "whisper")


def _shape_text_for_style(text: str, style: str) -> str:
    if style not in _BREATHY_STYLES:
        return text
    shaped = re.sub(r"[，,](?!…)", "……", text)
    return shaped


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
            style, _ = _infer_emotion_style(text)
            payload = {
                "model": effective_model,
                "input": _shape_text_for_style(text.strip(), style),
                "voice": effective_voice,
                "response_format": "pcm",
            }
            # 情绪 → 语气：直接传 8 维情绪向量（插件优先用 emo_vector，其次 emotion 标签；
            # 旧版插件不认 emo_vector 时仍能按 emotion 标签粗略注入）。中性不注入、走原声。
            vec = _emotion_vector(text)
            if vec is not None:
                payload["emo_vector"] = vec
                payload["emotion"] = _infer_emotion(text)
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
