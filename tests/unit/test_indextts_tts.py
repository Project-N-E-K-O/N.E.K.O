import asyncio
import queue
import threading
import time

import numpy as np

from main_logic import tts_client
from main_logic.tts_client._infra import TTS_SHUTDOWN_SENTINEL, SentenceBuffer
from main_logic.tts_client.workers import indextts as indextts_module
from utils.tts import provider_registry


class _Cm:
    def __init__(self, raw):
        self.raw = raw

    def load_json_config(self, name, default=None):
        return dict(self.raw)


def _ctx(raw):
    return provider_registry.DispatchContext(
        core_config={**raw, "ENABLE_CUSTOM_API": raw.get("enableCustomApi")},
        cm=_Cm(raw),
        voice_id="",
        has_custom_voice=False,
    )


def test_indextts_selected_only_when_custom_api_enabled_and_chosen():
    assert indextts_module._indextts_is_selected(
        _ctx({"enableCustomApi": True, "ttsModelProvider": "indextts"})
    )
    assert not indextts_module._indextts_is_selected(
        _ctx({"enableCustomApi": False, "ttsModelProvider": "indextts"})
    )
    assert not indextts_module._indextts_is_selected(
        _ctx({"enableCustomApi": True, "ttsModelProvider": "custom"})
    )


def test_indextts_wins_over_generic_custom_in_dispatch():
    raw = {
        "enableCustomApi": True,
        "ttsModelProvider": "indextts",
        "ttsModelUrl": "http://127.0.0.1:9884/v1",
        "ttsModelId": "indextts25",
        "ttsVoiceId": "default",
    }
    provider = provider_registry.selected_provider(_ctx(raw))
    assert provider is not None and provider.key == "indextts"
    worker, api_key, key = provider.resolve(_ctx(raw))
    assert key == "indextts"
    assert worker.func is indextts_module.indextts_tts_worker
    assert worker.keywords["base_url"] == "http://127.0.0.1:9884/v1"
    assert worker.keywords["voice"] == "default"


def test_indextts_resolve_fills_defaults():
    worker, _, key = indextts_module._indextts_resolve(
        _ctx({"enableCustomApi": True, "ttsModelProvider": "indextts"})
    )
    assert key == "indextts"
    assert worker.keywords["base_url"] == indextts_module.INDEXTTS_DEFAULT_BASE_URL
    assert worker.keywords["model"] == indextts_module.INDEXTTS_DEFAULT_MODEL


def test_indextts_appears_in_tts_dropdown_metadata():
    meta = {m["key"]: m for m in provider_registry.ui_metadata()}
    assert meta["indextts"]["tts_config_visible"] is True
    assert meta["indextts"]["editable_endpoint"] is True
    assert meta["indextts"]["default_url"] == "http://127.0.0.1:9884/v1"
    assert "indextts" in tts_client.TTS_PROVIDER_REGISTRY


def test_declared_sample_rate_parsing():
    assert indextts_module._declared_sample_rate("audio/pcm; rate=22050; channels=1") == 22050
    assert indextts_module._declared_sample_rate("audio/pcm") == 24000
    assert indextts_module._declared_sample_rate("audio/pcm; rate=7") == 24000


def test_sentence_buffer_merges_short_clauses_for_cloning_models():
    reply = "还没睡呀？都这么晚了。别熬夜了，对身体不好。嗯，今天能陪你聊这么久，我挺开心的。"
    default = SentenceBuffer()
    merged = SentenceBuffer(18)
    d_out = default.append(reply)
    m_out = merged.append(reply)
    assert d_out[0] == "还没睡呀？"
    assert all(len(s) >= 18 for s in m_out)
    assert "".join(m_out) + (merged.flush() or "") == reply
    assert "".join(d_out) + (default.flush() or "") == reply


def test_min_sentence_chars_env_override(monkeypatch):
    monkeypatch.setenv("NEKO_INDEXTTS_MIN_SENTENCE_CHARS", "30")
    assert indextts_module._min_sentence_chars() == 30
    monkeypatch.setenv("NEKO_INDEXTTS_MIN_SENTENCE_CHARS", "x")
    assert indextts_module._min_sentence_chars() == indextts_module.INDEXTTS_MIN_SENTENCE_CHARS


def test_worker_resamples_declared_rate_and_synthesizes_serially(monkeypatch):
    calls = []
    active = {"now": 0, "max": 0}
    tone = (np.sin(np.arange(2205) * 2 * np.pi * 440 / 22050) * 8000).astype("<i2").tobytes()

    async def handler(request):
        import json as _json
        body = _json.loads(request.content)
        calls.append(body)
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        await asyncio.sleep(0.05)
        active["now"] -= 1
        import httpx
        return httpx.Response(
            200,
            headers={"content-type": "audio/pcm; rate=22050; channels=1"},
            content=tone,
        )

    import httpx
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs.pop("trust_env", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(indextts_module.httpx, "AsyncClient", fake_client)
    req_q, resp_q = queue.Queue(), queue.Queue()
    t = threading.Thread(
        target=indextts_module.indextts_tts_worker,
        args=(req_q, resp_q, "", "some-other-provider-voice"),
        kwargs={"base_url": "http://127.0.0.1:9884/v1", "voice": "default"},
        daemon=True,
    )
    t.start()
    assert resp_q.get(timeout=5) == ("__ready__", True)
    req_q.put(("s1", "还没睡呀？都这么晚了。别熬夜了，对身体不好。明天还要早起呢，我会叫你的。"))
    req_q.put((None, None))

    audio = b""
    deadline = time.time() + 10
    while time.time() < deadline:
        item = resp_q.get(timeout=5)
        if isinstance(item, (bytes, bytearray)):
            audio += item
        elif isinstance(item, tuple) and item and item[0] == "__audio_done__":
            break
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)

    assert calls, "no synthesis request was made"
    assert all(c["voice"] == "default" for c in calls)
    # A reply under the merge threshold is synthesized whole, never cut at a comma.
    # 门槛以内的整条回复一次合成，不在逗号处拆。
    assert len(calls) == 1
    assert calls[0]["input"] == "还没睡呀？都这么晚了。别熬夜了，对身体不好。明天还要早起呢，我会叫你的。"
    assert active["max"] == 1
    # 0.1 s of 22.05 kHz input per request → 0.1 s at 48 kHz, 16-bit
    expected = len(calls) * 4800 * 2
    assert abs(len(audio) - expected) <= len(calls) * 200


def test_first_segment_starts_early_then_merges():
    buf = SentenceBuffer(18, 8)
    # LLM streams token by token; the opening clause should go out at the first
    # comma once it reaches 8 chars, not wait for 18.
    out = []
    for ch in "还没睡呀都这么晚了，别熬夜了对身体不好。明天还要早起呢，我会叫你的。":
        out += buf.append(ch)
    assert out[0] == "还没睡呀都这么晚了，"
    assert all(len(s) >= 18 for s in out[1:])
    # flush resets: the next reply gets an early opening again
    buf.flush()
    assert buf.append("好的好的我知道啦，") == ["好的好的我知道啦，"]


def test_first_segment_waits_when_too_short():
    buf = SentenceBuffer(18, 8)
    assert buf.append("嗯，") == []
    assert buf.append("好的。") == []
    assert buf.append("我马上就去睡，") == ["嗯，好的。我马上就去睡，"]


def test_default_buffer_unchanged_without_first_threshold():
    buf = SentenceBuffer()
    assert buf.append("还没睡呀，都这么晚了。") == ["还没睡呀，都这么晚了。"]


def test_first_sentence_chars_never_exceeds_min(monkeypatch):
    monkeypatch.setenv("NEKO_INDEXTTS_MIN_SENTENCE_CHARS", "6")
    monkeypatch.setenv("NEKO_INDEXTTS_FIRST_SENTENCE_CHARS", "12")
    assert indextts_module._first_sentence_chars() == 6


def test_long_reply_splits_only_at_full_stops():
    buf = SentenceBuffer(indextts_module.INDEXTTS_MIN_SENTENCE_CHARS,
                         indextts_module._first_sentence_chars())
    text = ("今天其实挺开心的，你刚才蹲在窗边晒太阳的时候，我一直在旁边看着你。"
            "看你认真改代码的样子，我就觉得特别安心。不过有一点小委屈啦，你刚才说要清磁盘。")
    out = []
    for ch in text:
        out += buf.append(ch)
    rest = buf.flush()
    segs = out + ([rest] if rest else [])
    assert "".join(segs) == text
    assert all(s.rstrip()[-1] in "。！？；…" for s in segs[:-1])
    assert all(len(s) >= indextts_module.INDEXTTS_MIN_SENTENCE_CHARS for s in segs[:-1])


def test_infer_emotion_labels():
    assert indextts_module._infer_emotion("今天好开心呀，哈哈") == "happy"
    assert indextts_module._infer_emotion("有点委屈，想哭") == "sad"
    assert indextts_module._infer_emotion("哇，竟然是真的") == "surprised"
    assert indextts_module._infer_emotion("早点休息吧") == "neutral"


def test_emotion_styles_are_finer_than_one_sad_label():
    crying = indextts_module._emotion_vector("呜……你是不是不要我了，我真的好想哭……")
    sad = indextts_module._emotion_vector("对不起，是我不好，你别难过了。")
    whisper = indextts_module._emotion_vector("嘘，小声点，乖，晚安，睡吧。")
    assert crying and sad and whisper
    dims = indextts_module._EMO_DIMS
    assert crying[dims.index("sad")] > sad[dims.index("sad")]
    assert whisper[dims.index("calm")] > 0.4
    assert indextts_module._emotion_vector("今天早点休息吧。") is None


def test_emotion_vector_stays_within_safe_limits():
    texts = ["呜呜呜想哭想哭眼泪……", "太好了！好耶！超开心！", "气死我了！闭嘴！滚！",
             "好怕好怕，不敢，发抖", "一个人好寂寞，好想你……"]
    dims = indextts_module._EMO_DIMS
    for t in texts:
        vec = indextts_module._emotion_vector(t)
        assert vec is not None and len(vec) == 8
        assert sum(vec) <= 0.8 + 1e-6
        # afraid garbles words on this voice; melancholic above ~0.3 swallows syllables
        assert vec[dims.index("afraid")] == 0
        assert vec[dims.index("melancholic")] <= 0.2 + 1e-6


def test_breathy_styles_pause_at_commas_without_changing_words():
    text = "一个人在家好寂寞，好想你，你什么时候回来呀"
    style, _ = indextts_module._infer_emotion_style(text)
    shaped = indextts_module._shape_text_for_style(text, style)
    assert "……" in shaped and "，" not in shaped
    assert shaped.replace("……", "") == text.replace("，", "")
    assert indextts_module._shape_text_for_style("你好，我在。", "happy") == "你好，我在。"


def test_prosody_differs_by_emotion_and_sentence():
    sad = indextts_module._prosody_for("对不起，是我不好，你别难过了。")
    happy = indextts_module._prosody_for("太好了！好耶！我们终于可以一起去了！")
    crying = indextts_module._prosody_for("呜……你是不是不要我了，我好想哭……")
    assert sad["pitch_st"] < 0 < happy["pitch_st"]
    assert sad["speed"] < 1 < happy["speed"]
    assert sad.get("end_drop_st", 0) > 0 and happy.get("end_rise_st", 0) > 0
    assert crying.get("tremor", 0) >= 0.4
    assert indextts_module._prosody_for("今天早点休息吧。") is None
    q = indextts_module._prosody_for("你吃饭了吗？")
    assert q and q["end_rise_st"] > 0
    a = indextts_module._prosody_for("对不起，是我不好，你别难过了。", 0)
    b = indextts_module._prosody_for("对不起，是我不好，你别难过了。", 1)
    assert a != b


def test_prosody_stays_within_timbre_safe_limits():
    for t in ["太好了！好耶！超开心！激动！", "呜呜呜想哭，眼泪……", "嘘，小声，晚安，睡吧，乖，",
              "哇！竟然！没想到！", "气死我了！闭嘴！滚！"]:
        p = indextts_module._prosody_for(t)
        assert abs(p["pitch_st"]) <= 1.3
        assert 0.8 <= p["range"] <= 1.4
        assert 0.8 <= p["speed"] <= 1.15


def test_scene_detection_and_interjection_rewrites():
    cases = {
        "啊啊啊！！！小心！！！快跑！": ("danger", "啊，小心，快跑！"),
        "♪啦啦啦～我是快乐的小猫咪～♪": ("singing", "啦啦，啦，我是快乐的小猫咪"),
        "哈哈哈哈，你好笨啊！": ("laughing", "哈哈，你好笨啊！"),
        "喂～你在哪呀～": ("calling", "喂，你在哪呀"),
        "略略略，才不告诉你～": ("teasing", "略略略，才不告诉你"),
        "好困啊，眼皮都睁不开了……": ("sleepy", "好困啊，眼皮都睁不开了……"),
    }
    for text, (scene, spoken) in cases.items():
        out, _, _, got = indextts_module._apply_scene(text, None, None)
        assert got == scene, (text, got)
        assert out == spoken, (text, out)
    assert indextts_module._detect_scene("好呀～") is None
    assert indextts_module._detect_scene("今天早点休息吧。") is None


def test_scene_overrides_prosody_and_adds_emotion():
    _, pros, vec, _ = indextts_module._apply_scene("小心！快跑！", None, None)
    assert pros["speed"] > 1 and pros["pitch_st"] > 0
    dims = indextts_module._EMO_DIMS
    assert vec[dims.index("surprised")] > 0
    sad_pros = indextts_module._prosody_for("对不起，我好难过。")
    _, merged, _, scene = indextts_module._apply_scene("唉，对不起，我好难过。", sad_pros, None)
    assert scene == "sighing" and merged.get("end_drop_st", 0) > 0 and "end_rise_st" not in merged


def test_cute_and_onee_personas():
    cases = {
        "陪我玩一会儿嘛～好不好嘛": "cute_beg",
        "喵喵喵～主人回来啦，抱抱～": "cute_meow",
        "哼哼～厉害吧，快夸我！": "cute_proud",
        "小家伙，过来，乖乖听话。": "onee",
        "呵，就这点本事吗？": "onee",
        "真拿你没办法，过来吧，宝贝。": "onee",
    }
    for text, scene in cases.items():
        assert indextts_module._detect_scene(text) == scene, text
    assert indextts_module._fix_interjections("喵喵喵～主人") == "喵喵，主人"
    assert indextts_module._fix_interjections("哼哼～厉害吧") == "哼，厉害吧"
    _, cute, _, _ = indextts_module._apply_scene("陪我玩嘛～好不好嘛", None, None)
    _, onee, _, _ = indextts_module._apply_scene("小家伙，乖乖听话。", None, None)
    assert cute["pitch_st"] > 0 and cute.get("end_rise_st", 0) > 0
    assert onee["pitch_st"] < 0 and onee["speed"] < 1 and onee.get("end_drop_st", 0) > 0


def test_build_request_has_phrase_plan_and_safe_sampling():
    from main_logic.tts_client.workers import indextts_expressive as xp
    body = indextts_module.build_request("呜……你是不是不要我了，我好想哭……", 0, None)
    plan = body["plan"]["phrases"]
    assert [p["n"] for p in plan] == [1, 8, 4]
    assert body["temperature"] < 0.8 and body["top_k"] <= 20
    assert plan[0]["syl"][0]["tremor"] > 0.5                  # 「呜」带颤
    assert any(p.get("inhale_before") for p in plan[1:])     # 哭腔短语之间抽气
    assert plan[-1]["tremor"] >= plan[0]["tremor"]           # 越说越哽咽
    shout = indextts_module.build_request("啊，小心，快躲开！", 0, None)["plan"]["phrases"]
    assert all(p["gain_db"] > 2 and p.get("bright", 0) > 1 for p in shout)
    assert xp.split_phrases("嗯？好啊。")[0] == {"text": "嗯", "punct": "？", "n": 1}


def test_heart_state_bias_and_fallback_style():
    from main_logic.tts_client.workers import indextts_expressive as xp
    low = {"emotions": [{"name": "失落", "strength": 0.9}], "energy": 0.3}
    b = xp.heart_bias(low)
    assert b["pitch"] < 0 and b["speed"] < 0 and b["gain"] < 0
    assert xp.heart_bias(None)["pitch"] == 0
    body = indextts_module.build_request("我知道了，你先去忙吧。", 0, low)
    assert body.get("emo_vector") is None and body["prosody"]["speed"] < 1   # 心境只改快慢，不改口吻
    # 文本自己有场景时，不借心境的语气
    shout = indextts_module.build_request("小心！快跑！", 0, low)
    assert shout["plan"]["phrases"][0]["gain_db"] > 0


def test_worker_waits_for_service_on_cold_start(monkeypatch):
    # 主程序先起来、插件的 TTS 服务还没监听：连接被拒要等一等重试，不能直接判失败回退别家声音。
    import httpx

    tone = (np.zeros(2400)).astype("<i2").tobytes()
    attempts = {"n": 0}

    async def handler(request):
        attempts["n"] += 1
        if attempts["n"] < 3:
            raise httpx.ConnectError("refused", request=request)
        return httpx.Response(200, headers={"content-type": "audio/pcm; rate=24000"}, content=tone)

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs.pop("trust_env", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(indextts_module.httpx, "AsyncClient", fake_client)
    monkeypatch.setattr(indextts_module, "_CONNECT_RETRY_S", 0.01)
    req_q, resp_q = queue.Queue(), queue.Queue()
    t = threading.Thread(target=indextts_module.indextts_tts_worker,
                         args=(req_q, resp_q, "", ""), daemon=True)
    t.start()
    assert resp_q.get(timeout=5) == ("__ready__", True)
    req_q.put(("s1", "你终于来啦，我等你好久了呢，今天想吃点什么呀？"))
    req_q.put((None, None))
    got_audio, errors = False, []
    deadline = time.time() + 10
    while time.time() < deadline:
        item = resp_q.get(timeout=5)
        if isinstance(item, (bytes, bytearray)):
            got_audio = True
        elif isinstance(item, tuple) and item and item[0] == "__audio_done__":
            break
        elif isinstance(item, tuple) and item and item[0] == "__error__":
            errors.append(item)
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    assert attempts["n"] == 3
    assert got_audio and not errors


# ── review follow-ups (#4765) ───────────────────────────────────────────


def _run_worker(monkeypatch, handler, text, *, base_url="http://127.0.0.1:9884/v1", wait=10):
    """Run the worker against a mock transport; return every item it put on the response queue."""
    import httpx

    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs.pop("trust_env", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    monkeypatch.setattr(indextts_module.httpx, "AsyncClient", fake_client)
    req_q, resp_q = queue.Queue(), queue.Queue()
    t = threading.Thread(target=indextts_module.indextts_tts_worker, args=(req_q, resp_q, "", ""),
                         kwargs={"base_url": base_url}, daemon=True)
    t.start()
    assert resp_q.get(timeout=5) == ("__ready__", True)
    req_q.put(("s1", text))
    req_q.put((None, None))
    items = []
    deadline = time.time() + wait
    while time.time() < deadline:
        try:
            item = resp_q.get(timeout=1)
        except queue.Empty:
            continue
        items.append(item)
        if isinstance(item, tuple) and item and item[0] == "__audio_done__":
            break
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    return items


def _pcm_response(rate_header="audio/pcm; rate=24000"):
    import httpx
    return httpx.Response(200, headers={"content-type": rate_header},
                          content=np.zeros(2400, dtype="<i2").tobytes())


def test_declared_sample_rate_accepts_quoted_values():
    assert indextts_module._declared_sample_rate('audio/pcm; rate="22050"') == 22050
    assert indextts_module._declared_sample_rate("audio/pcm; rate=22050") == 22050
    assert indextts_module._declared_sample_rate("audio/pcm; rate=abc") == 24000
    assert indextts_module._declared_sample_rate("audio/pcm") == 24000


def test_speech_url_keeps_query_parameters(monkeypatch):
    seen = []

    async def handler(request):
        seen.append(request.url)
        return _pcm_response()

    _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？",
                base_url="http://127.0.0.1:9884/v1?token=x")
    assert seen and seen[0].path == "/v1/audio/speech"
    assert seen[0].params.get("token") == "x"


def test_two_segments_are_synthesized_one_at_a_time(monkeypatch):
    spans = []
    active = {"now": 0, "max": 0}

    async def handler(request):
        active["now"] += 1
        active["max"] = max(active["max"], active["now"])
        start = time.monotonic()
        await asyncio.sleep(0.1)
        spans.append((start, time.monotonic()))
        active["now"] -= 1
        return _pcm_response()

    first = "今天天气特别好，我们一起去公园散步吧，顺便看看湖边新开的那些花，听说开得特别漂亮，还有好多小鸟在树上唱歌呢。"
    second = "等我们走累了就去旁边那家小店坐一会儿，点两杯热乎乎的奶茶，再慢慢聊聊最近发生的事情，好不好呀，我真的很想和你一起去。"
    _run_worker(monkeypatch, handler, first + second)
    assert len(spans) == 2
    assert active["max"] == 1
    assert spans[1][0] >= spans[0][1]


def test_non_200_fails_without_waiting_for_the_error_body(monkeypatch):
    import httpx

    class SlowBody(httpx.AsyncByteStream):
        async def __aiter__(self):
            await asyncio.sleep(5)
            yield b"late error text"

    async def handler(request):
        return httpx.Response(503, stream=SlowBody())

    started = time.monotonic()
    items = _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？")
    assert time.monotonic() - started < 4
    assert any(isinstance(i, tuple) and i and i[0] == "__tts_sentence_failed__" for i in items)


def test_connect_retry_stops_at_the_deadline(monkeypatch):
    import httpx
    attempts = {"n": 0}

    async def handler(request):
        attempts["n"] += 1
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(indextts_module, "_CONNECT_WAIT_S", 0.25)
    monkeypatch.setattr(indextts_module, "_CONNECT_RETRY_S", 0.1)
    started = time.monotonic()
    items = _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？")
    assert time.monotonic() - started < 3
    assert 2 <= attempts["n"] <= 4
    assert any(isinstance(i, tuple) and i and i[0] == "__tts_sentence_failed__" for i in items)


def test_heart_read_has_a_total_time_budget(monkeypatch):
    import pytest
    from main_logic.tts_client.workers import indextts_expressive as xp

    class Drip:
        def __enter__(self):
            return self

        def __exit__(self, *exc):
            return False

        def read(self, n=-1):
            time.sleep(0.2)
            return b" "

    monkeypatch.setattr(xp.urllib.request, "urlopen", lambda *a, **k: Drip())
    started = time.monotonic()
    with pytest.raises(TimeoutError):
        xp._read_heart("http://127.0.0.1:1/voice_state.json")
    assert time.monotonic() - started < 1.5


def test_malformed_heart_state_never_blocks_synthesis(monkeypatch):
    import json as _json
    from main_logic.tts_client.workers import indextts_expressive as xp

    raw = {"ts": time.time(), "emotions": [None, {"name": "孤单", "strength": "x"}],
           "energy": "unknown", "sick": "a bit"}
    monkeypatch.setattr(xp, "_read_heart", lambda url: _json.dumps(raw).encode("utf-8"))
    monkeypatch.setattr(xp, "_heart_cache", {"at": 0.0, "data": None})
    state = xp.heart_state()
    assert state is not None and state["emotions"] == [{"name": "孤单", "strength": 0.0}]
    assert "energy" not in state and "sick" not in state
    xp.heart_bias(state)
    assert xp.heart_style(state) == ("neutral", 0.0)
    assert indextts_module.build_request("今天下雨，我带了伞。", 0, state)["input"]


def test_zero_energy_counts_as_exhausted():
    from main_logic.tts_client.workers import indextts_expressive as xp
    none = xp.heart_bias({"emotions": [], "energy": 0})
    some = xp.heart_bias({"emotions": [], "energy": 0.4})
    full = xp.heart_bias({"emotions": []})
    assert none["speed"] < some["speed"] < full["speed"] == 0


def test_borrowed_mood_does_not_rewrite_punctuation():
    lonely = {"emotions": [{"name": "孤单", "strength": 0.9}]}
    body = indextts_module.build_request("今天下雨，我带了伞。", 0, lonely)
    assert body["input"] == "今天下雨，我带了伞。"
    assert body["prosody"]["speed"] < 1          # the mood still slows the sentence down


def test_explicit_indextts_choice_speaks_for_realtime_sessions():
    class Cm:
        def load_json_config(self, name, default=None):
            return {"ttsModelProvider": "indextts"}

        def voice_id_exists_in_any_storage(self, voice_id):
            return False

    core = {"ENABLE_CUSTOM_API": True, "ttsModelProvider": "indextts"}
    assert tts_client.selected_realtime_output_tts_provider_key(core, Cm(), "") == "indextts"
