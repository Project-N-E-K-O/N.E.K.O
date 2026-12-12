# -*- coding: utf-8 -*-
"""IndexTTS delivery planning.

Splits a sentence into phrases and syllables and, from the text's emotion, the
scene and the character's current mood, writes a plan for how each phrase and
each interjection should be said. The IndexTTS plugin applies the plan to the
synthesized audio segment by segment.

Three layers, coarse to fine:

1. Sentence baseline: emotion from the text (``_infer_emotion_style``), the scene
   (danger, singing, coaxing, ...) and the lasting mood published by the optional
   her_heart plugin (low, tired, hurt, ...) set the overall pitch, rate and level.
2. Phrases, split at punctuation: each gets its own pitch contour, level,
   breathiness, tremor and rising or falling tail. Later phrases drift down
   (natural declination), exclamations are louder, and crying sentences take a
   breath between phrases.
3. Syllables: interjections and sentence-final particles are shaped on their own:
   lengthened, rising / falling / rise-fall / fall-rise, stressed or softened,
   breathy or trembling.

Lexical tones of content words are never changed (in Chinese the tone is part
of the word's meaning); only overall pitch, rate and level are.

Limits of the model: real screaming or wailing is not in IndexTTS's emotion
vector. Louder, brighter, faster, trembling delivery with breaths gets close,
but it is not a torn voice.
"""
from __future__ import annotations

import asyncio
import json
import os
import re
import threading
import time

# ── 她的心：持续心境 ────────────────────────────────────────────────────

_HEART_URL = os.environ.get(
    "NEKO_INDEXTTS_HEART_URL", "http://127.0.0.1:48916/plugin/her_heart/ui/voice_state.json")
_HEART_TTL = 8.0
_HEART_MAX_AGE = 3 * 3600.0       # 超过这么久没更新的心境不用（插件停了）
_heart_cache: dict = {"at": 0.0, "data": None}
_heart_lock = threading.Lock()

# 她的心的 19 种情绪 → 嗓音上的偏向（每项都是强度为 1 时的量）
#   pitch 半音 / range 倍数增量 / speed 增量 / gain dB / breath / tremor / style（文本中性时借用的语气）
_HEART_VOICE = {
    "开心":   dict(pitch=.35, range=.08, speed=.03, gain=1.0, style="happy"),
    "安心":   dict(pitch=0.0, range=-.03, speed=-.03, gain=-.5),
    "被在乎": dict(pitch=.2, range=.03, speed=-.02, gain=-.3, breath=.05, style="shy"),
    "得意":   dict(pitch=.3, range=.08, speed=.02, gain=1.0),
    "期待":   dict(pitch=.3, range=.06, speed=.04, gain=.5, style="happy"),
    "心动":   dict(pitch=.2, range=.02, speed=-.04, gain=-1.0, breath=.12, style="shy"),
    "委屈":   dict(pitch=-.2, range=-.04, speed=-.05, gain=-1.0, breath=.12, tremor=.15, style="sulky"),
    "失落":   dict(pitch=-.45, range=-.1, speed=-.06, gain=-1.5, breath=.08, style="sad"),
    "孤单":   dict(pitch=-.4, range=-.1, speed=-.06, gain=-1.5, breath=.1, style="lonely"),
    "想念":   dict(pitch=-.2, range=-.05, speed=-.05, gain=-1.0, breath=.1, style="lonely"),
    "焦虑":   dict(pitch=.15, range=-.02, speed=.06, gain=0.0, tremor=.1),
    "害怕":   dict(pitch=.2, range=-.05, speed=.05, gain=-1.0, breath=.12, tremor=.2, style="afraid"),
    "尴尬":   dict(pitch=0.0, range=-.05, speed=-.03, gain=-1.0),
    "害羞":   dict(pitch=.2, range=0.0, speed=-.04, gain=-1.5, breath=.1, style="shy"),
    "生气":   dict(pitch=.2, range=.1, speed=.05, gain=2.0, bright=1.5, style="angry"),
    "烦躁":   dict(pitch=0.0, range=-.04, speed=.06, gain=1.0, bright=.8, style="sulky"),
    "嫉妒":   dict(pitch=-.1, range=-.03, speed=-.02, gain=0.0, style="sulky"),
    "疲惫":   dict(pitch=-.4, range=-.12, speed=-.08, gain=-2.0, breath=.12),
    "无聊":   dict(pitch=-.2, range=-.12, speed=-.04, gain=-1.0),
}


async def heart_state() -> dict | None:
    """Read the ``voice_state.json`` written by the her_heart plugin (cached briefly).

    Returns ``None`` when it cannot be read, is too old, or does not arrive within
    the time budget; synthesis then goes ahead without mood.
    """
    if os.environ.get("NEKO_INDEXTTS_HEART", "1").strip() in ("0", "off", "false"):
        return None
    now = time.time()
    with _heart_lock:
        if now - _heart_cache["at"] < _HEART_TTL:
            return _heart_cache["data"]
    data = None
    try:
        body = await _read_heart(_HEART_URL + f"?ts={int(now)}")
        raw = json.loads(body.decode("utf-8"))
        ts = _finite(raw.get("ts")) if isinstance(raw, dict) else None
        if ts is not None and now - ts < _HEART_MAX_AGE:
            data = _clean_heart(raw)
    except Exception:  # noqa: BLE001 - 她的心没装 / 没开 / 太慢：按没有心境处理
        data = None
    with _heart_lock:
        _heart_cache.update(at=now, data=data)
    return data


_HEART_TIMEOUT_S = 0.6
_HEART_MAX_BYTES = 256 * 1024


async def _read_heart(url: str) -> bytes:
    """Fetch the mood file under one total deadline (connect, headers and body).

    The read is async I/O, so on timeout it is really cancelled instead of
    being left running in a thread. Proxies are not used for this local URL.
    """
    import httpx
    from utils.http.internal_client import internal_service_event_hooks

    async def fetch() -> bytes:
        chunks, size = [], 0
        # The her_heart plugin is an internal loopback service: sign the request like
        # every other internal httpx client (the hook skips non-internal ports).
        async with httpx.AsyncClient(timeout=_HEART_TIMEOUT_S, trust_env=False,
                                     event_hooks=internal_service_event_hooks()) as client:
            async with client.stream("GET", url) as r:
                r.raise_for_status()
                async for chunk in r.aiter_bytes():
                    size += len(chunk)
                    if size > _HEART_MAX_BYTES:
                        raise ValueError("her_heart voice state is too large")
                    chunks.append(chunk)
        return b"".join(chunks)

    try:
        return await asyncio.wait_for(fetch(), _HEART_TIMEOUT_S)
    except asyncio.TimeoutError as exc:
        raise TimeoutError("her_heart voice state read exceeded its time budget") from exc


def _finite(value) -> float | None:
    if isinstance(value, bool):
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if f == f and f not in (float("inf"), float("-inf")) else None


def _clean_heart(raw: dict) -> dict:
    # 插件写的数据不一定规整（emotions 里有 null、energy 是 "unknown"……）：
    # 缓存前只留能用的字段，坏值按「没有」处理，保证心境出错时这句话照常合成。
    emotions = []
    for e in raw.get("emotions") or []:
        if not isinstance(e, dict) or not isinstance(e.get("name"), str):
            continue
        emotions.append({"name": e["name"], "strength": _finite(e.get("strength")) or 0.0})
    out: dict = {"ts": _finite(raw.get("ts")), "emotions": emotions}
    energy = _finite(raw.get("energy"))
    if energy is not None:
        out["energy"] = energy
    sick = _finite(raw.get("sick"))
    if sick:
        out["sick"] = sick
    crushed = raw.get("crushed")
    if crushed is True or (_finite(crushed) or 0.0) > 0:
        out["crushed"] = True
    return out


def heart_bias(state: dict | None) -> dict:
    """Map the mood to a voice bias added on top of the sentence baseline.

    Weighted by each emotion's intensity, then scaled by 0.6 overall so the mood
    only tints the delivery.
    """
    out = dict(pitch=0.0, range=0.0, speed=0.0, gain=0.0, breath=0.0, tremor=0.0, bright=0.0)
    if not state:
        return out
    emos = [e for e in (state.get("emotions") or []) if isinstance(e, dict)]
    total_w = 0.0
    for rank, e in enumerate(emos[:3]):
        prof = _HEART_VOICE.get(str(e.get("name")))
        if not prof:
            continue
        w = max(0.0, min(1.0, _finite(e.get("strength")) or 0.0)) * (1.0, .6, .35)[rank]
        total_w += w
        for k in out:
            out[k] += prof.get(k, 0.0) * w
    if total_w > 1.0:
        for k in out:
            out[k] /= total_w
    for k in out:
        out[k] *= .6
    # 心境是底色：主要体现在语速（模型自己生成，不伤音色）和音量上。
    # 音高 / 气声要过 PSOLA 或加噪声，实测每用一次和她原声的相似度掉 0.03~0.06，
    # 所以心境只轻推，不单独触发这两项（真要明显的哭腔、轻声，由这句话本身的情绪决定）。
    out["pitch"] *= .5
    out["range"] *= .5
    out["breath"] = min(out["breath"], .05)
    out["tremor"] = min(out["tremor"], .04)
    # 身体：没精神 → 慢、轻、气声多；被压垮 → 更低、更容易颤
    # 只有缺失 / 无效才当满精神；0 是「完全没精神」，要参与下面的疲惫修正
    energy = _finite(state.get("energy"))
    if energy is None:
        energy = 1.0
    if energy < .5:
        tired = (.5 - energy) / .5
        out["speed"] -= .05 * tired
        out["gain"] -= 1.5 * tired
        out["breath"] += .08 * tired
        out["range"] -= .05 * tired
    if state.get("sick"):
        s = min(1.0, _finite(state["sick"]) or 0.0)
        out["speed"] -= .04 * s
        out["gain"] -= 1.5 * s
        out["breath"] += .1 * s
    if state.get("crushed"):
        out["pitch"] -= .2
        out["speed"] -= .03
    # 心境 / 身体只是底色：气声、颤抖不由它单独触发（这两项伤音色），音高也压在 PSOLA 门槛以下
    out["breath"] = min(out["breath"], .03)
    out["tremor"] = min(out["tremor"], .02)
    out["pitch"] = max(-.5, min(.5, out["pitch"]))
    return out


def heart_style(state: dict | None) -> tuple[str, float]:
    """When the text shows no emotion, borrow the strongest mood as the style (at reduced strength)."""
    if not state:
        return "neutral", 0.0
    for e in (state.get("emotions") or [])[:1]:
        if not isinstance(e, dict):
            break
        prof = _HEART_VOICE.get(str(e.get("name"))) or {}
        st = prof.get("style")
        s = _finite(e.get("strength")) or 0.0
        if st and s >= .35:
            return st, min(1.0, s) * .5
    return "neutral", 0.0


# ── 短语 / 音节 ─────────────────────────────────────────────────────────

_HAN = re.compile(r"[一-鿿]")
_SPOKEN = re.compile(r"[一-鿿A-Za-z0-9]")
_PHRASE_SPLIT = re.compile(r"([，,。！？!?…～~、；;：:]+)")

_OPENERS = set("啊哇哎唉嗯呃欸诶哼呜嘘喂哦噢咦哈嘿嘻喵呵切嗐哟呀嗷")
_FINALS = set("吧呢嘛啦呀哦喔哟啊呗咯噢诶欸哇吗么嘞")


def split_phrases(text: str) -> list[dict]:
    """Split text into phrases at punctuation: ``[{text, punct, n}]``.

    ``n`` is the number of spoken characters (Han characters plus letters and digits).
    """
    parts = _PHRASE_SPLIT.split(text)
    out = []
    for i in range(0, len(parts), 2):
        body = parts[i]
        punct = parts[i + 1] if i + 1 < len(parts) else ""
        n = len(_SPOKEN.findall(body))
        if n == 0:
            if out and punct:
                out[-1]["punct"] += punct
            continue
        out.append({"text": body, "punct": punct, "n": n})
    return out


def _spoken_chars(s: str) -> list[str]:
    return _SPOKEN.findall(s)


# ── 语气基调 ────────────────────────────────────────────────────────────
# 每种语气：整句的音高、起伏、短语语速（相对，语速主体交给模型的 duration_factor）、
# 音量、明亮度（喊叫时的「亮」）、气声、颤抖、短语间停顿、短语前抽气。
_TONE = {
    "neutral":  dict(),
    "happy":    dict(pitch=.4, range=.12, gain=1.0, bright=.5),
    "excited":  dict(pitch=.7, range=.2, gain=2.5, bright=1.5),
    "shy":      dict(pitch=.3, range=0.0, gain=-2.0, breath=.18, pause=120),
    "sad":      dict(pitch=-.6, range=-.12, gain=-2.0, breath=.15, tremor=.08, pause=160),
    "crying":   dict(pitch=0.0, range=.08, gain=-1.0, breath=.3, tremor=.45, pause=240, inhale=.7),
    "lonely":   dict(pitch=-.6, range=-.15, gain=-2.5, breath=.2, pause=200, inhale=.3),
    "whisper":  dict(pitch=-.5, range=-.15, gain=-5.0, breath=.5, bright=-2.0, pause=150),
    "angry":    dict(pitch=.4, range=.25, gain=4.0, bright=2.5),
    "sulky":    dict(pitch=.2, range=.08, gain=.5),
    "afraid":   dict(pitch=.4, range=-.1, gain=-1.0, breath=.2, tremor=.3, pause=100, inhale=.3),
    "surprised": dict(pitch=.8, range=.25, gain=2.0, bright=1.0),
    # 场景
    "danger":   dict(pitch=1.0, range=.3, gain=5.5, bright=3.5),
    "cheering": dict(pitch=1.0, range=.3, gain=4.5, bright=2.5),
    "laughing": dict(pitch=.6, range=.2, gain=1.5, bright=1.5),
    "sighing":  dict(pitch=-.6, range=-.1, gain=-2.0, breath=.3, pause=200, inhale=.35),
    "sleepy":   dict(pitch=-.6, range=-.15, gain=-3.5, breath=.3, pause=180),
    "teasing":  dict(pitch=.5, range=.15, gain=.5),
    "calling":  dict(pitch=.6, range=.15, gain=3.0, bright=1.5),
    "cute_beg": dict(pitch=.6, range=.1, gain=-.5, breath=.08),
    "cute_meow": dict(pitch=.6, range=.12, gain=.5),
    "cute_proud": dict(pitch=.5, range=.1, gain=1.0),
    "onee":     dict(pitch=-1.0, range=-.12, gain=-.5, breath=.12, pause=120),
    "singing":  dict(pitch=.5, range=.3, gain=.5),
}
_CUTE = ("cute_beg", "cute_meow", "cute_proud", "shy", "happy", "teasing")
_LOUD = ("danger", "cheering", "angry", "calling", "excited")


def _opener_shape(ch: str, tone: str, phrase: dict, alone: bool) -> dict | None:
    """How to say an interjection at the start of a sentence or phrase.

    ``alone`` means the phrase is only that interjection.
    """
    q = "？" in phrase["punct"] or "?" in phrase["punct"]
    ex = "！" in phrase["punct"] or "!" in phrase["punct"]
    ell = "…" in phrase["punct"]
    if ch == "啊":
        if tone in ("danger",):
            return dict(contour="risefall", depth=3.0, stretch=1.05, gain_db=3.0, bright=2.0)
        if tone in ("surprised", "excited") or q:
            return dict(contour="rise", depth=3.0, stretch=1.2, gain_db=1.5)
        if tone in ("sad", "crying", "lonely", "sighing"):
            return dict(contour="fall", depth=2.0, stretch=1.4, breath=.3)
        return dict(contour="fall", depth=1.5, stretch=1.15)
    if ch == "哇":
        return dict(contour="risefall", depth=3.5, stretch=1.3, gain_db=2.0, bright=1.0)
    if ch in "唉哎嗐":
        if tone == "calling" or q or ex:
            return dict(contour="rise", depth=2.5, stretch=1.15, gain_db=2.0)
        return dict(contour="fall", depth=3.0, stretch=1.6, breath=.5, gain_db=-1.5)
    if ch == "嗯":
        if q:
            return dict(contour="rise", depth=3.0, stretch=1.3)
        if tone in ("sulky", "angry"):
            return dict(contour="fall", depth=2.0, stretch=1.15)
        if tone in ("shy", "cute_beg") or ell:
            return dict(contour="dip", depth=1.5, stretch=1.45, breath=.15)
        return dict(contour="dip", depth=1.0, stretch=1.2)
    if ch == "呃":
        return dict(contour="flat", stretch=1.5, gain_db=-2.0)
    if ch in "欸诶咦":
        return dict(contour="rise", depth=3.0, stretch=1.2, gain_db=1.0)
    if ch == "哼":
        # 「哼」很脆：改音调或拉长都会被念成「呃」「嗯」（实测 0.74 → 0.57），只加重
        return dict(gain_db=1.5, bright=1.0) if tone not in _CUTE else dict(gain_db=.5)
    if ch == "呜":
        return dict(contour="fall", depth=1.5, stretch=1.6, tremor=.65, breath=.45)
    if ch == "嘘":
        # 拉长 + 满气声会被听成「嘻」，只放轻、带一点气
        return dict(breath=.5, gain_db=-3.0)
    if ch == "喂":
        return dict(contour="rise", depth=2.5, stretch=1.2, gain_db=3.0, bright=1.5)
    if ch in "哦噢":
        if q:
            return dict(contour="rise", depth=3.0, stretch=1.25)
        return dict(contour="risefall", depth=2.5, stretch=1.3)
    if ch in "哈嘿嘻":
        return dict(contour="flat", stretch=.95, gain_db=1.0, bright=1.5)
    if ch == "喵":
        # 音调拐太大会变成「妖」，轻轻上挑
        return dict(contour="risefall", depth=1.2, stretch=1.1)
    if ch == "呵":
        if tone == "onee":
            return dict(contour="fall", depth=1.5, stretch=1.25, breath=.35)
        return dict(contour="fall", depth=1.0, stretch=1.1)
    if ch in "哟呀嗷":
        return dict(contour="rise", depth=2.0, stretch=1.15)
    if ch == "切":
        return dict(contour="fall", depth=1.5, stretch=1.0, gain_db=1.0)
    return None


def _final_shape(ch: str, tone: str, phrase: dict, last_phrase: bool) -> dict | None:
    """How to close a phrase that ends in a sentence-final particle."""
    if ch not in _FINALS:
        return None
    q = "？" in phrase["punct"] or "?" in phrase["punct"]
    ex = "！" in phrase["punct"] or "!" in phrase["punct"]
    if q and ch in "吗么呢吧":
        return dict(contour="rise", depth=2.5, stretch=1.15)
    if tone in _CUTE and ch in "嘛啦呀哦喔哟呗":
        return dict(contour="risefall", depth=2.0, stretch=1.3)
    if tone in ("sulky", "angry") and ch in "嘛啦呢":
        return dict(contour="fall", depth=2.0, stretch=1.15)
    if tone in ("sad", "lonely", "crying", "sighing", "sleepy"):
        return dict(contour="fall", depth=1.5, stretch=1.35, breath=.2)
    if tone == "onee" and ch in "呢吧嘛哦":
        return dict(contour="fall", depth=1.5, stretch=1.25)
    if ex:
        return dict(contour="fall", depth=1.5, stretch=1.0, gain_db=1.0)
    if ch == "吧":
        return dict(contour="dip", depth=1.0, stretch=1.1)
    if ch == "呢":
        return dict(contour="fall", depth=1.0, stretch=1.1)
    return dict(contour="flat", stretch=1.1)


def build_plan(text: str, tone: str, strength: float, seq: int, heart: dict | None) -> tuple[dict, dict]:
    """Return ``(plan, summary)``.

    The plugin applies ``plan`` segment by segment; ``summary`` carries the
    sentence-level rate passed to the model as ``duration_factor``.
    """
    phrases = split_phrases(text)
    base = dict(_TONE.get(tone) or {})
    k = .55 + .45 * max(0.0, min(1.0, strength))       # 情绪越强，各项越接近满量
    hb = heart_bias(heart)
    loud_shout = tone in _LOUD and ("！" in text or "!" in text)
    n_ph = len(phrases)
    out_ph = []
    # 句序轻微错开（同一轮回复里每句不一样）：只错开音量和语速，不错开音高（音高要过 PSOLA，伤字）
    wob = ((0.0, 0.0), (.25, .5), (-.2, -.5), (.15, .8), (-.25, -.3))[seq % 5]
    for i, ph in enumerate(phrases):
        last = i == n_ph - 1
        q = "？" in ph["punct"] or "?" in ph["punct"]
        ex = "！" in ph["punct"] or "!" in ph["punct"]
        ell = "…" in ph["punct"]
        chars = _spoken_chars(ph["text"])
        p = {"n": ph["n"]}
        # 音高：基调 + 心境。不再人为做「越往后越低」的下倾：模型自己就会下倾，
        # 再加一刀只会让每个短语都过一遍 PSOLA（实测字准 0.84 → 0.78）。
        # 整段音高 / 起伏要过 PSOLA（音色相似度约掉 0.06），只给变化明显的语气用：
        # 小于 0.6 半音、起伏变化小于 15% 的听不太出来，不值得这个代价，直接不改
        pitch = base.get("pitch", 0.0) * k + hb["pitch"]
        rng = 1 + base.get("range", 0.0) * k + hb["range"] + (.08 if ex else 0)
        p["pitch_st"] = round(pitch, 2) if abs(pitch) >= .6 else 0.0
        p["range"] = round(max(.75, min(1.45, rng)), 2) if abs(rng - 1) >= .15 else 1.0
        g = base.get("gain", 0.0) * k + hb["gain"] + wob[1] * .5
        if ex:
            g += 1.5 if tone in _LOUD else .8
        if loud_shout and i == 0:
            g += 1.0
        p["gain_db"] = round(g, 1)
        br = base.get("bright", 0.0) * k + hb["bright"] + (.8 if ex and tone in _LOUD else 0)
        if abs(br) > .1:
            p["bright"] = round(br, 1)
        # 气声：加的是噪声，实测 0.1 / 0.2 / 0.35 时音色相似度掉 0.02 / 0.05 / 0.10，
        # 只给真正需要的语气（轻声、哭腔、叹气）用，其它语气最多一点点
        bt = base.get("breath", 0.0) * k + hb["breath"]
        if ell and tone in ("sad", "crying", "lonely", "sighing", "sleepy", "whisper", "shy"):
            bt += .06
        if tone not in ("whisper", "crying", "sighing", "sleepy", "lonely"):
            bt = min(bt, .08)
        if bt > .04:
            p["breath"] = round(min(.6, bt), 2)
        tr = base.get("tremor", 0.0) * k + hb["tremor"]
        if tone == "crying":
            tr *= .7 + .3 * (i / max(1, n_ph - 1))           # 越说越哽咽
        if tr > .03:
            p["tremor"] = round(min(.9, tr), 2)
            p["tremor_hz"] = 6.5 if tone == "crying" else 5.5
        # 短语语速（相对，要过 PSOLA）：只在省略号前放慢、喊的时候加快；其余快慢交给模型整句语速
        # 省略号本身模型就会停顿，这里只在难过类语气里再放慢（她平时说话就爱用「……」，
        # 每处都放慢会让整段过 PSOLA，实测字准掉 0.2）
        sp = 1.0
        if ell and tone in ("sad", "crying", "lonely", "sighing", "sleepy", "whisper"):
            sp -= .07
        if ex and tone in _LOUD:
            sp += .06
        if abs(sp - 1) > .02:
            p["speed"] = round(max(.8, min(1.2, sp)), 3)
        # 句尾：只在问句（上扬）、撒娇（上挑）、难过类 / 御姐（下沉）时改；平叙句的句尾模型自己会落
        if q:
            p["end_rise_st"] = 2.0 if tone not in ("sad", "lonely") else 1.2
        elif tone in _CUTE and (last or ex):
            p["end_rise_st"] = 1.2
        elif tone in ("sad", "lonely", "crying", "sighing", "sleepy", "onee", "whisper"):
            p["end_drop_st"] = round(1.6 if tone in ("sad", "lonely", "sighing", "crying") else 1.0, 2)
        # 停顿和抽气（只在短语之间）
        pause = base.get("pause", 0) * k + (80 if ell else 0)
        if pause >= 40 and not last:
            p["pause_after_ms"] = int(min(600, pause))
        if i > 0 and base.get("inhale", 0) * k >= .2:
            p["inhale_before"] = round(base["inhale"] * k, 2)
        # 音节：短语首的语气词、短语末的助词
        syl = []
        if chars:
            sh = _opener_shape(chars[0], tone, ph, len(chars) == 1) if chars[0] in _OPENERS else None
            if sh:
                syl.append(dict(i=0, **sh))
            if len(chars) > 1 or not sh:
                fs = _final_shape(chars[-1], tone, ph, last)
                if fs and not (sh and len(chars) == 1):
                    syl.append(dict(i=len(chars) - 1, **fs))
            # 叠字语气词（哈哈、喵喵、呜呜）：第二个也跟着造型，轻一点
            if sh and len(chars) > 1 and chars[1] == chars[0]:
                s2 = dict(sh)
                s2["depth"] = round(float(s2.get("depth", 0)) * .7, 2)
                syl.append(dict(i=1, **s2))
            # 哭腔：每个短语最后一个字拖长、抖得最厉害
            if tone == "crying" and not any(s["i"] == len(chars) - 1 for s in syl):
                syl.append(dict(i=len(chars) - 1, stretch=1.3, tremor=.75, breath=.35, contour="fall", depth=1.5))
            # 喊：短语第一个实词重读
            if loud_shout and not sh and len(chars) > 1:
                syl.append(dict(i=0, gain_db=2.0, bright=1.0))
        if syl:
            p["syl"] = syl
        out_ph.append(p)
    # 整句语速：交给模型（duration_factor 比事后拉伸自然、不伤字）
    speed = 1.0 + {"excited": .08, "angry": .07, "danger": .12, "cheering": .08, "afraid": .06,
                   "surprised": .04, "happy": .03, "laughing": .04, "teasing": .03,
                   "sad": -.08, "crying": -.1, "lonely": -.09, "whisper": -.08, "sleepy": -.1,
                   "sighing": -.07, "onee": -.08, "shy": -.05, "cute_beg": -.04}.get(tone, 0.0) * k
    speed += hb["speed"] + wob[0] * .04
    summary = {"speed": round(max(.82, min(1.18, speed)), 3), "phrases": n_ph}
    return {"phrases": out_ph}, summary
