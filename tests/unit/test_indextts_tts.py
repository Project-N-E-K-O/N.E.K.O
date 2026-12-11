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

    # The mock transport replaces httpx globally; keep the mood read out of it.
    monkeypatch.setenv("NEKO_INDEXTTS_HEART", "0")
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
    _, merged, _, scene = indextts_module._apply_scene("唉，对不起，我好难过。", {"end_rise_st": 1.0}, None)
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

    # The mock transport replaces httpx globally; keep the mood read out of it.
    monkeypatch.setenv("NEKO_INDEXTTS_HEART", "0")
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

    # The mock transport replaces httpx globally; keep the mood read out of it.
    monkeypatch.setenv("NEKO_INDEXTTS_HEART", "0")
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


def _serve(handler_cls):
    import socketserver
    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), handler_cls)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv


def test_heart_read_deadline_covers_slow_response_headers():
    import http.server
    import pytest
    from main_logic.tts_client.workers import indextts_expressive as xp

    class SlowHeaders(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            try:
                self.wfile.write(b"HTTP/1.1 200 OK\r\n")
                for k in range(10):
                    self.wfile.write(f"X-Slow-{k}: 1\r\n".encode())
                    self.wfile.flush()
                    time.sleep(0.3)
                self.wfile.write(b"Content-Length: 2\r\n\r\n{}")
            except OSError:
                pass

        def log_message(self, *args):
            pass

    srv = _serve(SlowHeaders)
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            asyncio.run(xp._read_heart(f"http://127.0.0.1:{srv.server_address[1]}/voice_state.json"))
        assert time.monotonic() - started < 1.0
    finally:
        srv.shutdown()
        srv.server_close()


def test_malformed_heart_state_never_blocks_synthesis(monkeypatch):
    import json as _json
    from main_logic.tts_client.workers import indextts_expressive as xp

    raw = {"ts": time.time(), "emotions": [None, {"name": "孤单", "strength": "x"}],
           "energy": "unknown", "sick": "a bit"}
    async def fake_read(url):
        return _json.dumps(raw).encode("utf-8")

    monkeypatch.setenv("NEKO_INDEXTTS_HEART", "1")      # a developer's local "off" must not skip the check
    monkeypatch.setattr(xp, "_read_heart", fake_read)
    monkeypatch.setattr(xp, "_heart_cache", {"at": 0.0, "data": None})
    state = asyncio.run(xp.heart_state())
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


# ── review follow-ups, round 2 (#4765) ──────────────────────────────────


def _start_worker(monkeypatch, handler):
    import httpx
    real_client = httpx.AsyncClient

    def fake_client(*args, **kwargs):
        kwargs.pop("trust_env", None)
        return real_client(transport=httpx.MockTransport(handler), **kwargs)

    # The mock transport replaces httpx globally; keep the mood read out of it.
    monkeypatch.setenv("NEKO_INDEXTTS_HEART", "0")
    monkeypatch.setattr(indextts_module.httpx, "AsyncClient", fake_client)
    req_q, resp_q = queue.Queue(), queue.Queue()
    t = threading.Thread(target=indextts_module.indextts_tts_worker, args=(req_q, resp_q, "", ""), daemon=True)
    t.start()
    assert resp_q.get(timeout=5) == ("__ready__", True)
    return req_q, resp_q, t


def _collect(resp_q, seconds):
    items, end = [], time.time() + seconds
    while time.time() < end:
        try:
            items.append(resp_q.get(timeout=0.05))
        except queue.Empty:
            pass
    return items


def _is_audio(item):
    return isinstance(item, (bytes, bytearray)) or (hasattr(item, "dtype") and len(item))


def test_interrupt_after_end_of_turn_drops_the_unfinished_segment(monkeypatch):
    async def handler(request):
        await asyncio.sleep(1.0)            # still synthesizing when the user interrupts
        return _pcm_response()

    req_q, resp_q, t = _start_worker(monkeypatch, handler)
    req_q.put(("s1", "你好呀，今天过得怎么样？"))
    req_q.put((None, None))                 # end of turn: the whole reply is in the final flush
    time.sleep(0.2)
    req_q.put(("__interrupt__", None))
    items = _collect(resp_q, 2.0)
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    assert not any(_is_audio(i) for i in items)
    assert not any(isinstance(i, tuple) and i and i[0] == "__audio_done__" for i in items)


def test_next_turn_without_interrupt_lets_the_previous_turn_finish(monkeypatch):
    import json as _json
    order = []

    async def handler(request):
        order.append(_json.loads(request.content)["input"])
        await asyncio.sleep(0.2)
        return _pcm_response()

    req_q, resp_q, t = _start_worker(monkeypatch, handler)
    req_q.put(("s1", "第一轮的话，说完了。"))
    req_q.put((None, None))
    req_q.put(("s2", "第二轮的话，也说完了。"))
    req_q.put((None, None))
    items = _collect(resp_q, 2.0)
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    done = [i[1] for i in items if isinstance(i, tuple) and i and i[0] == "__audio_done__"]
    assert done == ["s1", "s2"]
    assert len(order) == 2


def test_shutdown_right_after_end_of_turn_still_delivers_audio(monkeypatch):
    async def handler(request):
        await asyncio.sleep(0.2)
        return _pcm_response()

    req_q, resp_q, t = _start_worker(monkeypatch, handler)
    req_q.put(("s1", "你好呀，今天过得怎么样？"))
    req_q.put((None, None))
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    items = _collect(resp_q, 0.3)
    assert any(_is_audio(i) for i in items)
    assert any(isinstance(i, tuple) and i and i[0] == "__audio_done__" for i in items)


def test_caring_phrases_are_not_danger():
    for text in ("出门要小心，别着凉了。", "小心着凉。", "路上小心哦", "这样很危险哦，下次别这样了。"):
        assert indextts_module._detect_scene(text) != "danger", text
    assert indextts_module._detect_scene("小心！") == "danger"
    assert indextts_module._detect_scene("快跑") == "danger"
    body = indextts_module.build_request("出门要小心，别着凉了。今天好开心呀！我们明天再聊吧？", 0, None)
    assert body["input"].endswith("我们明天再聊吧？")


def test_danger_does_not_append_an_exclamation_after_a_question():
    out, _, _, scene = indextts_module._apply_scene("救命，这是怎么回事？", None, None)
    assert scene == "danger" and out == "救命，这是怎么回事？"


def test_plain_statements_with_generic_words_stay_neutral():
    text = "我今天一个人去超市买了好多零食，晚上我们一起看电影吧。"
    assert indextts_module._infer_emotion_style(text)[0] != "lonely"
    assert "，" in indextts_module.build_request(text, 0, None)["input"]
    assert indextts_module._infer_emotion_style("只剩我一个人了")[0] == "lonely"


def test_overlapping_keywords_count_once():
    assert indextts_module._infer_emotion_style("呜呜")[1] == 1
    assert indextts_module._infer_emotion_style("眼泪掉下来了")[1] == 1


def test_breathy_punctuation_only_in_the_sentences_that_express_it():
    text = "今天好开心呀，我们去吃蛋糕吧。好想你，你什么时候回来呀。"
    spoken = indextts_module.build_request(text, 0, None)["input"]
    assert spoken.startswith("今天好开心呀，我们去吃蛋糕吧。")
    assert "好想你……你什么时候回来呀" in spoken


def test_later_segments_fail_fast_once_the_service_is_known_down(monkeypatch):
    import httpx
    import json as _json
    attempts = {}

    async def handler(request):
        key = _json.loads(request.content)["input"][:4]
        attempts[key] = attempts.get(key, 0) + 1
        raise httpx.ConnectError("refused", request=request)

    monkeypatch.setattr(indextts_module, "_CONNECT_WAIT_S", 0.3)
    monkeypatch.setattr(indextts_module, "_CONNECT_RETRY_S", 0.1)
    first = "今天天气特别好，我们一起去公园散步吧，顺便看看湖边新开的那些花，听说开得特别漂亮，还有好多小鸟在树上唱歌呢。"
    second = "等我们走累了就去旁边那家小店坐一会儿，点两杯热乎乎的奶茶，再慢慢聊聊最近发生的事情，好不好呀，我真的很想和你一起去。"
    _run_worker(monkeypatch, handler, first + second, wait=4)
    assert attempts[first[:4]] >= 2
    assert attempts[second[:4]] == 1


def test_stereo_big_endian_pcm_is_downmixed(monkeypatch):
    import httpx
    frames = 2400
    stereo = np.zeros((frames, 2), dtype=">i2").tobytes()

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "audio/L16; rate=24000; channels=2"}, content=stereo)

    items = _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？")
    total = sum(len(i) // (2 if isinstance(i, (bytes, bytearray)) else 1) for i in items if _is_audio(i))
    assert abs(total - frames * 2) <= frames * 0.1        # mono at 48 kHz: 2x the 24 kHz frame count


def test_indextts_never_inherits_another_slots_key():
    assert tts_client.resolve_tts_api_key("indextts", None, {"api_key": "other-slot-key"}) == ""


def test_heart_read_ignores_proxy_environment(monkeypatch):
    import http.server
    from main_logic.tts_client.workers import indextts_expressive as xp

    class Ok(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *args):
            pass

    monkeypatch.setenv("HTTP_PROXY", "http://127.0.0.1:9")       # dead proxy
    monkeypatch.setenv("NO_PROXY", "")
    srv = _serve(Ok)
    try:
        assert asyncio.run(xp._read_heart(f"http://127.0.0.1:{srv.server_address[1]}/v.json")) == b"{}"
    finally:
        srv.shutdown()
        srv.server_close()


def test_heart_read_deadline_holds_against_a_real_trickling_server():
    import http.server
    import pytest
    import socketserver
    from main_logic.tts_client.workers import indextts_expressive as xp

    class Trickle(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Length", "4000")
            self.end_headers()
            try:
                for _ in range(250):
                    self.wfile.write(b" " * 16)
                    self.wfile.flush()
                    time.sleep(0.1)
            except OSError:
                pass

        def log_message(self, *args):
            pass

    srv = socketserver.ThreadingTCPServer(("127.0.0.1", 0), Trickle)
    srv.daemon_threads = True
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    try:
        started = time.monotonic()
        with pytest.raises(TimeoutError):
            asyncio.run(xp._read_heart(f"http://127.0.0.1:{srv.server_address[1]}/voice_state.json"))
        assert time.monotonic() - started < 1.2
    finally:
        srv.shutdown()
        srv.server_close()


def test_prosody_scale_knob_is_gone():
    # The knob only scaled a prosody dict that is never sent, so it was removed.
    assert not hasattr(indextts_module, "_prosody_scale")



# ── review follow-ups, round 3 (#4765) ──────────────────────────────────


def test_interrupt_while_waiting_for_the_previous_turn_drops_it(monkeypatch):
    async def handler(request):
        await asyncio.sleep(1.0)
        return _pcm_response()

    req_q, resp_q, t = _start_worker(monkeypatch, handler)
    req_q.put(("s1", "你好呀，今天过得怎么样？"))
    req_q.put((None, None))
    req_q.put(("s2", "第二轮的话，也说完了。"))    # main loop now waits for s1 to finish
    time.sleep(0.2)
    req_q.put(("__interrupt__", None))
    items = _collect(resp_q, 2.0)
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    assert not any(_is_audio(i) for i in items)
    assert not any(isinstance(i, tuple) and i and i[0] == "__audio_done__" for i in items)


def test_ascii_periods_split_sentences_but_not_decimals():
    assert indextts_module._split_sentences("晚安，早点休息. 明天见，路上小心.") == ["晚安，早点休息.", " 明天见，路上小心."]
    assert indextts_module._split_sentences("体温37.5度，好想你，快回来.") == ["体温37.5度，好想你，快回来."]
    spoken = indextts_module._shape_sentences("晚安，早点休息. 明天见，路上小心.")
    assert spoken == "晚安……早点休息. 明天见，路上小心."


def test_each_sentence_decides_its_own_breathy_punctuation():
    text = "今天好开心呀，真的好高兴。好想你，你什么时候回来呀。"
    spoken = indextts_module.build_request(text, 0, None)["input"]
    assert spoken.startswith("今天好开心呀，真的好高兴。")
    assert "好想你……你什么时候回来呀" in spoken


def test_singing_check_is_linear_on_long_plain_text():
    text = "plain words without any drawn out marks " * 100
    started = time.perf_counter()
    for _ in range(5):
        assert indextts_module._detect_scene(text) is None
    assert time.perf_counter() - started < 0.05
    assert indextts_module._detect_scene("我们一起走～慢慢走～") == "singing"
    assert indextts_module._detect_scene("好呀～") is None


def test_truncated_pcm_tail_is_reported_as_a_failure(monkeypatch):
    import httpx

    async def handler(request):
        return httpx.Response(200, headers={"content-type": "audio/L16; rate=48000"},
                              content=b"\x00\x00" * 4800 + b"\x01")

    items = _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？")
    assert any(_is_audio(i) for i in items)
    assert any(isinstance(i, tuple) and i and i[0] == "__tts_sentence_failed__" for i in items)


def test_each_connect_attempt_stays_inside_the_window(monkeypatch):
    import httpx
    seen = []

    async def handler(request):
        seen.append(request.extensions["timeout"]["connect"])
        raise httpx.ConnectTimeout("slow", request=request)

    monkeypatch.setattr(indextts_module, "_CONNECT_WAIT_S", 0.5)
    monkeypatch.setattr(indextts_module, "_CONNECT_RETRY_S", 0.2)
    _run_worker(monkeypatch, handler, "你好呀，今天过得怎么样？", wait=3)
    assert len(seen) >= 2 and all(t <= 0.5 for t in seen)


def test_browser_wait_budget_covers_the_worker_gap():
    from main_logic.tts_client._registry_meta import TTS_PROVIDER_REGISTRY
    budget = TTS_PROVIDER_REGISTRY["indextts"].end_timeout_seconds
    assert budget >= indextts_module._RECONNECT_WAIT_S + indextts_module._READ_TIMEOUT_S



def test_interrupt_while_waiting_never_flushes_buffered_old_audio():
    """Sentence 1 still synthesizing, sentence 2 already buffered, then end / new turn / interrupt."""
    from main_logic.tts_client._infra import _run_sentence_tts_worker

    gate, started = threading.Event(), threading.Event()
    second_buffered, first_cancelled = threading.Event(), threading.Event()

    async def setup(queue_proxy):
        async def synthesize(text, _speech_id):
            if text.startswith("第一句"):
                started.set()
                try:
                    while not gate.is_set():
                        await asyncio.sleep(0.01)
                except asyncio.CancelledError:
                    first_cancelled.set()
                    raise
            queue_proxy.put(b"audio-" + text.encode())
            if text.startswith("第二句"):
                second_buffered.set()          # held in its slot behind sentence 1

        return synthesize, None

    req_q, resp_q = queue.Queue(), queue.Queue()
    t = threading.Thread(target=_run_sentence_tts_worker, args=(req_q, resp_q, setup),
                         kwargs={"label": "Mock", "max_concurrent": 2, "min_sentence_chars": 1,
                                 "first_sentence_min_chars": 1}, daemon=True)
    t.start()
    assert resp_q.get(timeout=5) == ("__ready__", True)
    req_q.put(("s1", "第一句话说完了。"))
    req_q.put(("s1", "第二句话也说完了。"))
    req_q.put((None, None))
    assert started.wait(5)
    assert second_buffered.wait(5)
    # Both go in together: the interrupt sits behind s2, so the main loop reads it
    # inside _await_finish() while the old turn is still draining.
    req_q.put(("s2", "新的一轮开始了。"))
    req_q.put(("__interrupt__", None))
    assert first_cancelled.wait(5)           # the interrupt took effect before sentence 1 could finish
    gate.set()
    items = _collect(resp_q, 0.8)
    req_q.put((TTS_SHUTDOWN_SENTINEL, None))
    t.join(timeout=5)
    audio = [i for i in items if isinstance(i, (bytes, bytearray))]
    assert not any("第一句".encode() in a or "第二句".encode() in a for a in audio), audio
    assert not any(isinstance(i, tuple) and i and i[0] == "__audio_done__" and i[1] == "s1" for i in items)
