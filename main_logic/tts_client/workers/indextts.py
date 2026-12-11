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
  clause (a lone interjection, a two-word aside) gives the model too little
  text, so each fragment drifts in timbre and pitch. Sentences are merged until they reach
  ``INDEXTTS_MIN_SENTENCE_CHARS`` before being sent.
* **Serial synthesis.** A single local model serves all requests; running
  sentences in parallel only queues them behind each other on the GPU and has
  caused stale/overlapping audio. One request at a time.
* **Honours the declared sample rate.** The service declares
  ``audio/pcm; rate=<n>``; the generic worker assumes 24 kHz, which plays a
  22.05 kHz voice 8.8 % fast and ~1.5 semitones sharp.
"""

from __future__ import annotations

import asyncio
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
from . import indextts_expressive as _xp
from utils.config_manager import _as_bool
from utils.logger_config import get_module_logger
from utils.openai_tts import openai_tts_base_url, openai_tts_pcm_format, openai_tts_speech_url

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
# Cold start: the main server is up before the plugin's TTS service listens on its port.
# 冷启动时主程序先于插件的 TTS 服务就绪：连接被拒最多等这么久再算失败。
_CONNECT_WAIT_S = 90.0
_CONNECT_RETRY_S = 3.0
# 连上过一次以后服务又连不上，说明插件中途退出了（不是还没起来）：只再等这么久就交给回退，
# 保证段与段之间的最长等待落在浏览器的等待预算（_registry_meta 的 end_timeout_seconds）之内
_RECONNECT_WAIT_S = 8.0
_CONNECT_TIMEOUT_S = 5.0
# 两块音频之间最多等这么久（冷加载模型约 20 秒）；和 _RECONNECT_WAIT_S 加起来要小于 end_timeout_seconds
_READ_TIMEOUT_S = 50.0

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
    # 单字「泪」会和「眼泪」重复计分，也会命中「泪目」「笑出泪」这类说法，不收
    ("crying", ("想哭", "要哭", "哭了", "在哭", "哭出来", "呜呜", "嗚嗚", "呜", "嗚", "哽咽",
                "眼泪", "眼淚", "流泪", "流淚", "不要我了", "别丢下", "別丟下", "抽泣")),
    # 「乖」单独出现太常见（「乖乖认错」），只收「乖，」这种哄人的用法
    # 「轻轻」多是描述动作（「轻轻放下」），不收；「晚安」保留：道晚安本来就该放轻
    ("whisper", ("嘘", "噓", "小声", "小聲", "悄悄", "晚安", "睡吧", "乖，",
                 "乖乖睡", "别吵", "別吵", "耳边", "耳邊", "闭上眼", "閉上眼", "眼睛闭上",
                 "眼睛閉上", "放心睡", "歇会儿", "歇會兒", "声音调小", "聲音調小")),
    # 「一个人」「没人」单独出现多是陈述（「我今天一个人去超市」），只收表达孤单的搭配
    ("lonely", ("寂寞", "孤单", "孤單", "孤独", "孤獨", "好想你", "想你了",
                "只剩我一个", "只剩我一個", "就剩我一个", "就剩我一個", "留我一个人", "留我一個人",
                "丢下我一个", "丟下我一個", "没人陪", "沒人陪", "没人理", "沒人理",
                "空荡荡", "空蕩蕩")),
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


# 「谈论」某种情绪不等于「正在」这种情绪：「哭就哭一会儿」「你不是说要哭」「别难过」
# 是她在安慰 / 调侃对方。实测主程序真实回复里，这类句子被当成哭腔，整段加了抽泣和颤抖，
# 字准 1.00 → 0.80。命中词前后带这些说法时不算数。
_ABOUT_OTHER = re.compile(
    r"(别|不要|不用|不许|何必|就|你|他|她|还说|说要|说你|不还|才不会|怕你|以为)[^，。！？…\n]{0,3}$")


def _style_pattern(words: tuple[str, ...]) -> re.Pattern:
    # 长词优先、匹配不重叠：「呜呜」只算一次，不再同时算「呜呜」+ 两个「呜」
    return re.compile("|".join(re.escape(w) for w in sorted(set(words), key=len, reverse=True)))


_HINT_PATTERNS = tuple((style, _style_pattern(words)) for style, words in _EMOTION_HINTS)


def _style_hits(text: str, pattern: re.Pattern) -> int:
    return sum(1 for m in pattern.finditer(text)
               if not _ABOUT_OTHER.search(text[max(0, m.start() - 6):m.start()]))


def _infer_emotion_style(text: str) -> tuple[str, int]:
    """Guess the speaking style from keywords; return ``(style, hits)``, or ``("neutral", 0)``."""
    t = text or ""
    best, best_score = "neutral", 0
    for style, pattern in _HINT_PATTERNS:
        score = _style_hits(t, pattern)
        if score > best_score:
            best, best_score = style, score
    return best, best_score


def _emotion_vector(text: str) -> list[float] | None:
    """Map reply text to IndexTTS's 8-dim emotion vector; ``None`` for neutral (keep the plain voice)."""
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
    """Legacy helper: return a coarse label (happy / sad / angry / surprised / neutral)."""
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


# 句末标点：全角句号 / 问号 / 叹号，以及 ASCII 「. ! ?」；后面紧跟数字的「.」是小数点，不算句末
_SENTENCE_END = re.compile(r"(?:[。！？!?]|\.(?!\d))+")


def _split_sentences(text: str) -> list[str]:
    parts, start = [], 0
    for m in _SENTENCE_END.finditer(text):
        parts.append(text[start:m.end()])
        start = m.end()
    if start < len(text):
        parts.append(text[start:])
    return parts


def _shape_sentences(text: str) -> str:
    """Apply breathy punctuation sentence by sentence, each by its own style.

    A merged segment can hold a cheerful sentence next to a lonely one; only the
    sentences that express a breathy style get their commas turned into pauses.
    """
    return "".join(_shape_text_for_style(p, _infer_emotion_style(p)[0]) for p in _split_sentences(text))


def _emotion_strength(text: str, style: str, hits: int) -> float:
    k = min(1.0, max(0, hits - 1) / 2)
    if style in ("crying", "sad", "lonely", "whisper") and ("……" in text or "..." in text):
        k = min(1.0, k + 0.35)
    if style in ("excited", "angry", "surprised") and ("！" in text or "!" in text):
        k = min(1.0, k + 0.35)
    return k


# ── 场景：同一种情绪，场景不同，语气词和说法也不一样 ──────────────────────────
# 情绪说的是「她心里什么感觉」，场景说的是「她这会儿在干嘛」：唱歌、遇到危险、
# 大笑、叹气、犯困、喊加油……场景决定语气词怎么念、尾音拖不拖、语速快慢。
#
# 实测这把声音对符号和语气词的处理（每种合成 2 次，听写回来比对）：
#   「～」「——」「♪」基本被忽略，拖长音全靠我们自己放慢、尾音拉长；
#   「啊啊啊！！！」常被念成别的字（「喔 加油」「呀啊」），「啊，」单个最稳；
#   「哈哈哈」三连会念乱，「哈哈，」两个最稳；「啦啦，啦，」比「啦啦啦」清楚；
#   「唉……」偶尔念成「嗨」，「唉，」更稳。
# 所以场景层做两件事：①把语气词改写成模型念得准的形式；②按场景覆盖语调参数。

class _TwoDrags:
    """At least two drawn-out segments (text followed by ～/~), found in one linear scan."""

    _PAIR = re.compile(r"[^～~][～~]")

    def search(self, text: str) -> bool:
        return sum(1 for _ in zip(range(2), self._PAIR.finditer(text))) >= 2


_SCENE_RULES = (
    # (场景, 触发正则)；顺序 = 优先级
    # 「小心 / 当心 / 危险 / 停下 / 不好了 / 快走」在关怀话里很常见（「路上小心」「小心着凉。」），
    # 只有紧跟感叹号（喊出来）才算危险；「快跑 / 救命 / 别过来」这类本身就是喊的，照常算。
    ("danger", re.compile(r"(小心|当心|危险|停下|不好了|快走)[！!]|快跑|快躲|快闪|救命|躲开|别过来|着火|出事了|快停")),
    ("singing", re.compile(r"[♪♫🎵🎶]|啦啦|lalala|唱(首|个|歌|给你)|哼(着|一段|歌)")),
    ("laughing", re.compile(r"哈哈|嘿嘿嘿|嘻嘻嘻|笑死|噗|hhh")),
    ("cheering", re.compile(r"加油|冲鸭|冲啊|干杯|万岁|赢了|我们赢|好耶|耶！")),
    ("sighing", re.compile(r"^\s*(唉|哎|嗐|害)[，。…\s]|叹气|唉……|哎……")),
    ("sleepy", re.compile(r"好困|困了|好累|哈欠|呵欠|眼皮|迷迷糊糊|想睡|睡不醒")),
    # 御姐：从容、慵懒、带点压迫感或宠溺的成熟语气（排在可爱前面：「乖孩子」不是撒娇）
    # 「姐姐」只算她自称的用法（姐姐抱你 / 姐姐在）；「别闹」太常见（生气时也说），不收。
    # 实测主程序回复「……你骗我。……别闹了」「……姐姐？」被当成御姐，音调整体压低，听着不对
    ("onee", re.compile(r"小家伙|乖孩子|听话|姐姐(来|在|抱|陪|帮|疼|给|教|带)|不许|我允许|^\s*呵[，。]|呵呵|"
                        r"真拿你没办法|想要的话|求我|就这点本事|小笨蛋|嗯哼|还不错嘛|算你|我说了算|过来[，。吧]")),
    # 可爱：撒娇 / 卖萌 / 得意求夸
    ("cute_meow", re.compile(r"喵|nya|咕噜|嗷呜")),
    ("cute_proud", re.compile(r"厉害吧|快夸我|夸夸我|本(喵|小姐|宝宝)|我超棒|看我的")),
    ("cute_beg", re.compile(r"嘛[～~！!。，]?\s*$|好不好嘛|求求你|拜托啦|抱抱|摸摸头|亲亲|贴贴|陪我嘛|人家(想|要|不要)")),
    ("teasing", re.compile(r"略略略|哼哼|笨蛋～|才不告诉你|你猜|嘿嘿～")),
    ("calling", re.compile(r"^\s*(喂+|欸+|诶+|哎+)[，！!～~]|你在哪|快过来|回来啦|我回来了")),
    # 句子里一堆「～」拖音、别的都没命中时，按哼唱处理（「～」单独出现很常见，所以排最后）
    ("singing", _TwoDrags()),
)

# 语气词改写：(正则, 替换)。只动语气词和拖音符号，不动正文。
_INTERJECTION_FIXES = (
    (re.compile(r"啊{2,}"), "啊"),
    (re.compile(r"哈{3,}"), "哈哈"),
    (re.compile(r"嘿{3,}"), "嘿嘿"),
    (re.compile(r"嘻{3,}"), "嘻嘻"),
    (re.compile(r"呜{3,}"), "呜呜"),
    (re.compile(r"啦{3,}"), "啦啦，啦"),
    (re.compile(r"[！!]{2,}"), "！"),
    (re.compile(r"[？?]{2,}"), "？"),
    (re.compile(r"[♪♫🎵🎶]+"), ""),
    (re.compile(r"\s*[～~]+\s*"), "，"),          # 拖长音交给语速 / 尾音，不留符号让模型乱念
    (re.compile(r"——+"), "，"),
    (re.compile(r"(唉|哎)……"), r"\1，"),
    (re.compile(r"喵{3,}"), "喵喵"),               # 「喵喵喵」三连会念乱；单个「喵，」开头又会被吞掉，留两个
    (re.compile(r"嘛{2,}"), "嘛"),
    (re.compile(r"^哼{2,}"), "哼"),                # 句首「哼哼」会把后面整句带糊（实测念对 3/8，单个「哼」6/8）
    (re.compile(r"呵{3,}"), "呵呵"),
    (re.compile(r"，+"), "，"),
    (re.compile(r"，([。！？])"), r"\1"),
)

# 每个场景的语调覆盖（在情绪语调之后应用，覆盖同名字段）
_SCENE_PROSODY = {
    # 危险：语速快、音调抬高、起伏大、尾音短促上扬（喊出来）
    "danger":   {"pitch_st": 1.0, "range": 1.3, "speed": 1.12, "end_rise_st": 1.0},
    # 唱歌：放慢、起伏放大、尾音拖长上挑，像哼唱
    "singing":  {"pitch_st": 0.6, "range": 1.4, "speed": 0.88, "end_rise_st": 1.8},
    # 大笑：音调高、快、起伏大，带一点颤（笑到发抖）
    "laughing": {"pitch_st": 0.6, "range": 1.25, "speed": 1.04, "tremor": 0.15, "tremor_hz": 7.0,
                 "end_rise_st": 1.0},
    # 喊加油：响亮上扬
    "cheering": {"pitch_st": 1.0, "range": 1.3, "speed": 1.08, "end_rise_st": 1.6},
    # 叹气：低、慢、平，尾音下沉
    "sighing":  {"pitch_st": -0.6, "range": 0.9, "speed": 0.93, "end_drop_st": 1.5},
    # 犯困：低、慢、平，带一点含糊的抖
    # 犯困不加颤抖：4Hz 的抖让字变糊（实测「好困」→「好灌」）
    "sleepy":   {"pitch_st": -0.6, "range": 0.88, "speed": 0.9, "end_drop_st": 1.2},
    # 逗人：语速正常偏快，尾音俏皮上挑
    "teasing":  {"pitch_st": 0.5, "range": 1.2, "speed": 1.03, "end_rise_st": 1.5},
    # 喊人：开头扬起、尾音上挑
    "calling":  {"pitch_st": 0.6, "range": 1.15, "speed": 1.0, "end_rise_st": 1.4},
    # 撒娇：调子高一点、慢一点、尾音软软往上拐
    # 可爱类只轻推音高：短句里音高 + 起伏一起拉大，字会糊（实测「厉害吧」→「一海拔」）
    "cute_beg":   {"pitch_st": 0.6, "range": 1.1, "speed": 0.95, "end_rise_st": 1.6},
    # 卖萌（喵/嗷呜）：高、起伏大、尾音上翘、带一点俏皮颤音
    "cute_meow":  {"pitch_st": 0.6, "range": 1.15, "speed": 0.97, "end_rise_st": 1.5},
    # 得意求夸：高、快一点、尾音上扬
    "cute_proud": {"pitch_st": 0.5, "range": 1.1, "speed": 0.98, "end_rise_st": 1.4},
    # 御姐：低一点、慢、起伏收着、句尾往下落（不上扬），从容压得住
    "onee":       {"pitch_st": -1.0, "range": 0.88, "speed": 0.9, "end_drop_st": 1.0},
}

# 场景对情绪向量的影响：有些场景本身就带情绪（危险 → 紧张；唱歌、大笑 → 开心）
_SCENE_EMOTION = {
    "danger":   {"surprised": 0.35, "angry": 0.15, "sad": 0.1},
    "singing":  {"happy": 0.45, "calm": 0.1},
    "laughing": {"happy": 0.6, "surprised": 0.1},
    "cheering": {"happy": 0.5, "surprised": 0.15},
    "sighing":  {"sad": 0.3, "calm": 0.2},
    "sleepy":   {"calm": 0.45, "melancholic": 0.1},
    "teasing":  {"happy": 0.35, "surprised": 0.1},
    # 可爱类情绪给轻：happy 太浓时短句的字会被「笑」糊掉
    "cute_beg":   {"happy": 0.2, "calm": 0.15},
    "cute_meow":  {"happy": 0.25, "calm": 0.1},
    "cute_proud": {"happy": 0.25, "calm": 0.1},
    "onee":       {"calm": 0.5, "happy": 0.1},
}


def _detect_scene(text: str) -> str | None:
    t = text or ""
    for scene, pat in _SCENE_RULES:
        if pat.search(t):
            return scene
    return None


def _fix_interjections(text: str) -> str:
    out = text
    for pat, rep in _INTERJECTION_FIXES:
        out = pat.sub(rep, out)
    out = out.strip("，, ")
    return out or text


def _apply_scene(text: str, pros: dict | None, vec: list[float] | None):
    """Rewrite interjections for the detected scene and override prosody / emotion.

    Returns ``(text, prosody, emotion_vector, scene)``.
    """
    scene = _detect_scene(text)
    fixed = _fix_interjections(text)
    if scene == "danger" and fixed.rstrip().endswith(("！", "!")):
        # 连喊的短句（「啊！小心！快跑！」）中间用逗号连起来更清楚（实测念对 6/8 → 7/8），只留句末感叹号。
        # 原文不是以感叹号结尾时不动标点，也不补感叹号（不在「？」「。」后面追加）。
        body = fixed.rstrip().rstrip("！!")
        fixed = re.sub(r"[！!]", "，", body) + "！"
    if scene is None:
        return fixed, pros, vec, None
    merged = dict(pros or {})
    sp = dict(_SCENE_PROSODY.get(scene, {}))
    if "end_rise_st" in sp:
        merged.pop("end_drop_st", None)
    if "end_drop_st" in sp:
        merged.pop("end_rise_st", None)
    merged.update({k: round(v, 3) for k, v in sp.items()})
    sv = _SCENE_EMOTION.get(scene)
    if sv:
        base = list(vec) if vec else [0.0] * 8
        # 场景情绪和文本情绪各占一半，避免互相盖掉
        scene_vec = [sv.get(d, 0.0) for d in _EMO_DIMS]
        mix = [(b + s) / 2 if vec else s for b, s in zip(base, scene_vec)]
        total = sum(mix)
        if total > _EMO_SUM_CAP:
            mix = [m * _EMO_SUM_CAP / total for m in mix]
        vec = [round(m, 4) for m in mix]
    return fixed, merged or None, vec, scene


# 采样更保守：温度 0.8 → 0.6、top_p 0.8 → 0.7、top_k 30 → 15。实测（16 句 × 2 次，听写比对）
# 字准 0.87 → 0.90、声调 0.84 → 0.86、被认成日语 1 → 0 次、音色相似度 0.846 → 0.855。
# 这把声音的训练语料里约 35% 是日语，采样越随机越容易「飘」到日语发音上去。
_SAMPLING = {"temperature": 0.6, "top_p": 0.7, "top_k": 15}


def build_request(text: str, seq: int = 0, heart: dict | None = None) -> dict:
    """Build the plugin request body for one sentence (without model / voice / response_format).

    The emotion vector and the per-phrase / per-syllable delivery plan are both
    computed here, so test scripts and the app take the same path.
    """
    style, hits = _infer_emotion_style(text)
    vec = _emotion_vector(text)
    strength = _emotion_strength(text, style, hits) if style != "neutral" else 0.0
    borrowed = False
    if style == "neutral" and _detect_scene(text) is None:
        # 文本看不出情绪：借她此刻的心境（她的心插件），强度打折
        hs, hk = _xp.heart_style(heart)
        if hs != "neutral":
            # 只借语气做整句快慢 / 音量，不注入情绪向量：情绪向量会改模型的口吻
            # （实测 16 句：注入后字准 0.86 → 0.82、音色相似度 0.860 → 0.841），
            # 平常话保持她训练出来的原本口吻
            style, strength, borrowed = hs, hk, True
            vec = None
    spoken, _pros, vec, scene = _apply_scene(text.strip(), None, vec)
    tone = scene if scene and scene != "singing" else style
    if scene == "singing":
        tone = "singing"
    # 每句按自己的语气决定要不要改逗号；中性句、只借心境的句子不改
    spoken = _shape_sentences(spoken)
    # 借来的心境语气只走「免费」的维度（情绪向量、整句语速、音量）：
    # 主程序实测，心境低落时给每句平常话都加气声和颤抖，音色相似度 0.90 → 0.77、字准 1.00 → 0.80
    plan_tone = "neutral" if borrowed else tone
    plan, summary = _xp.build_plan(spoken, plan_tone, strength if scene is None else max(strength, 0.6),
                                   seq, heart)
    # 句首念错：试过开头垫「……」（两轮结果 0.66→0.75 / 0.66→0.66，不稳定）和拼音锁读音
    # （0.48→0.27，更差），都不用。实测句首错主要来自采样随机性，靠 _SAMPLING 压低。
    body: dict = {"input": spoken, **_SAMPLING}
    if vec is not None:
        body["emo_vector"] = vec
        body["emotion"] = _infer_emotion(text)
    pros = {}
    if abs(summary["speed"] - 1) >= 0.02:
        pros["speed"] = summary["speed"]
    if pros:
        body["prosody"] = pros
    if plan.get("phrases"):
        body["plan"] = plan
    return body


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


def _pcm_to_mono(pcm: bytes, channels: int, *, big_endian: bool = False) -> np.ndarray:
    """Decode whole int16 frames (little- or big-endian) and downmix them to mono."""
    audio = np.frombuffer(pcm, dtype=">i2" if big_endian else "<i2")
    if channels <= 1:
        return audio.astype(np.int16, copy=False)
    return np.round(audio.reshape(-1, channels).astype(np.int32).mean(axis=1)).astype(np.int16)


def _declared_sample_rate(content_type: str) -> int:
    """Sample rate from ``audio/pcm; rate=<n>`` (quoted or not); falls back to 24 kHz."""
    return openai_tts_pcm_format(content_type).sample_rate or INDEXTTS_DEFAULT_SAMPLE_RATE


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
        speech_url = openai_tts_speech_url(base_url)
        headers = {"Content-Type": "application/json"}
        if audio_api_key:
            headers["Authorization"] = f"Bearer {audio_api_key}"
        # A cold model load (first sentence after the plugin's idle unload) can take ~20 s.
        # 插件空闲卸载后第一句要重新加载模型，约 20 秒。
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(_READ_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S), trust_env=False)
        # 每轮回复里的第几句（用来错开语调）；换一轮回复从 0 重新数
        seq_counter = [0]
        last_speech = [None]
        # 某一段已经等满 _CONNECT_WAIT_S 还连不上：后面的段只试一次就失败，让回退尽快接管，
        # 不再每段各等 90 秒（一轮 3 段就是约 270 秒没声音）。连上一次就清掉。
        service_down = [False]
        ever_connected = [False]

        async def synthesize(text: str, speech_id: str) -> None:
            if speech_id != last_speech[0]:
                last_speech[0] = speech_id
                seq_counter[0] = 0
            # 情绪向量 + 场景 + 她的心境 → 逐短语、逐音节的语气方案（见 indextts_expressive）
            heart = await _xp.heart_state()
            payload = build_request(text, seq_counter[0], heart)
            seq_counter[0] += 1
            payload.update({
                "model": effective_model,
                "voice": effective_voice,
                "response_format": "pcm",
            })
            # 主程序比插件先起来：开机头一两分钟 IndexTTS 服务还没监听端口，连不上就等一等再试，
            # 不要第一句失败就整场会话回退成别家的声音。
            # 只限制「等服务起来」这一段：每次重试前都按剩余时间判断，睡眠也不超过剩余时间；
            # 连上以后的合成读取用 client 自己的超时，不受这个截止时间约束。
            loop = asyncio.get_running_loop()
            probe_only = service_down[0]
            window = 0.0 if probe_only else (_RECONNECT_WAIT_S if ever_connected[0] else _CONNECT_WAIT_S)
            deadline = loop.time() + window
            while True:
                # 每次连接尝试也不超过剩余窗口；已知离线时只做一次正常超时的探测
                connect_t = _CONNECT_TIMEOUT_S if probe_only else max(
                    0.05, min(_CONNECT_TIMEOUT_S, deadline - loop.time()))
                timeout = httpx.Timeout(_READ_TIMEOUT_S, connect=connect_t)
                try:
                    async with client.stream("POST", speech_url, json=payload, headers=headers,
                                             timeout=timeout) as response:
                        service_down[0] = False
                        ever_connected[0] = True
                        await _consume(response, text)
                    return
                except (httpx.ConnectError, httpx.ConnectTimeout):
                    remaining = deadline - loop.time()
                    if remaining <= 0:
                        service_down[0] = True
                        raise
                    if remaining <= _CONNECT_RETRY_S:
                        # 剩下的时间不够再等一轮：睡到截止就放弃。不睡醒后再看时钟——Windows 计时器
                        # 粒度约 16 毫秒，可能早醒一点，在截止边缘又多试一两次
                        await asyncio.sleep(remaining)
                        service_down[0] = True
                        raise
                    logger.info("IndexTTS 服务还没起来，%.1f 秒后重试", _CONNECT_RETRY_S)
                    await asyncio.sleep(_CONNECT_RETRY_S)

        async def _consume(response, text: str) -> None:
            if response.status_code != 200:
                # 不等错误正文读完：外层 async with 会关闭响应，串行 worker 立刻能报失败
                raise RuntimeError(f"IndexTTS HTTP {response.status_code}")
            _record_tts_telemetry(effective_model, len(text))
            fmt = openai_tts_pcm_format(response.headers.get("content-type", ""))
            src_rate = fmt.sample_rate or INDEXTTS_DEFAULT_SAMPLE_RATE
            frame = 2 * fmt.channels
            resampler = None
            if src_rate != _OUTPUT_RATE:
                resampler = soxr.ResampleStream(src_rate, _OUTPUT_RATE, 1, dtype="float32")
            pending = b""
            received_samples = False
            async for chunk in response.aiter_bytes(chunk_size=4096):
                if not chunk:
                    continue
                pcm = pending + chunk
                whole = len(pcm) - (len(pcm) % frame)
                pending = pcm[whole:]
                if not whole:
                    continue
                received_samples = True
                out = _resample_audio(
                    _pcm_to_mono(pcm[:whole], fmt.channels, big_endian=fmt.big_endian),
                    src_rate, _OUTPUT_RATE, resampler,
                )
                if len(out):
                    response_queue.put(out)
            if not received_samples:
                raise RuntimeError("IndexTTS returned an empty PCM response")
            if pending:
                # 半帧残留：响应被截断。已经送出的音频不撤回，但这一段按失败报告
                raise RuntimeError(f"IndexTTS PCM stream truncated ({len(pending)} trailing bytes)")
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
