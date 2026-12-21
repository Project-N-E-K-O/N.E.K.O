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

"""Unit tests for the shared L1 turn-check core in ``utils/turn_check.py`` and L0 prompt contracts."""

from __future__ import annotations

import json
import re
from types import SimpleNamespace
from typing import Any

import pytest

from config.prompts.prompts_nekopower_brain import (
    TURN_CHECK_DECISION_INSTRUCTIONS,
    TURN_CHECK_PROMPT,
    TURN_CHECK_SCOPES,
    TURN_CHECK_VERDICTS,
)
from config.prompts.prompts_self_settings import (
    SELF_SETTINGS_EXTERNAL_SUBJECT_CUES,
    SELF_SETTINGS_TURN_CHECK_CUES,
    SELF_SETTINGS_TURN_CHECK_STRICT_CUES,
    SELF_SETTINGS_TURN_CHECK_TEXTS,
)
from config.prompts.prompts_visit import VISIT_FORBIDDEN_TERMS
from nekopower.host import decision
from utils import turn_check

pytestmark = pytest.mark.unit

LANGUAGES = ("zh", "zh-TW", "en", "ja", "ko", "ru", "es", "pt")


class _StubLLM:
    def __init__(self, chat_raw: str, *, decided: Any = None) -> None:
        self.chat_raw = chat_raw
        self.decided = decided
        self.calls: list[tuple[str, list[dict[str, Any]]]] = []
        self.decide_calls: list[dict[str, Any]] = []

    async def complete(self, tier: str, messages: list[dict[str, Any]]) -> str:
        self.calls.append((tier, messages))
        return self.chat_raw

    async def decide(
        self,
        tier: str,
        site: str,
        *,
        state: str,
        questions: dict[str, Any],
        rehost: bool = True,
    ) -> dict[str, Any] | None:
        self.decide_calls.append({"tier": tier, "site": site, "state": state, "questions": questions, "rehost": rehost})
        if isinstance(self.decided, Exception):
            raise self.decided
        return self.decided


def test_decision_module_reexports_shared_turn_check_symbols() -> None:
    assert decision.TIER_TURN_CHECK == turn_check.TIER_TURN_CHECK
    assert decision.TURN_CHECK_NONE_WEIGHT == turn_check.TURN_CHECK_NONE_WEIGHT
    assert decision.TurnVerdict is turn_check.TurnVerdict
    assert decision.parse_json_object is turn_check.parse_json_object
    assert decision.turn_verdict_from is turn_check.turn_verdict_from


@pytest.mark.parametrize(
    ("raw_scope", "expected"),
    [
        ("settings", "settings"),
        ("  EXTERNAL  ", "external"),
        ("both", "both"),
        ("settings (app settings)", "settings"),
        ("settings（本应用设置）", "settings"),
        ("external: weather lookup", "external"),
        ("both - settings and task", "both"),
        # Literal template echoes and slash-delimited multi-values MUST be rejected.
        ("external|settings|both", ""),
        ("external | settings | both", ""),
        ("external|settings", ""),
        ("settings|external|both", ""),
        ("settings | external | both", ""),
        ("settings|external", ""),
        ("settings/external", ""),
        ("settings/external/both", ""),
        ("settings (app/external)", ""),
        ("settings_extra", ""),
        ("settings extra", ""),
        ("unknown", ""),
        ("", ""),
        (None, ""),
        (123, ""),
    ],
)
def test_parse_turn_check_scope_rejects_template_echoes_and_multi_values(raw_scope: Any, expected: str) -> None:
    assert turn_check.parse_turn_check_scope(raw_scope) == expected


@pytest.mark.parametrize(
    ("raw_scope", "verdict", "expected"),
    [
        # verdict == "none" ALWAYS forces scope == "".
        ("settings", "none", ""),
        ("external", "none", ""),
        ("both", "none", ""),
        # Non-none valid scopes survive normalization.
        ("settings", "promised", "settings"),
        ("settings（本应用设置）", "unable", "settings"),
        ("both", "claimed_done", "both"),
        # Missing, invalid, or template-echo scope defaults explicitly to "external".
        ("", "promised", "external"),
        (None, "unable", "external"),
        ("settings|external|both", "promised", "external"),
        ("settings/external", "claimed_done", "external"),
        ("bogus", "promised", "external"),
    ],
)
def test_normalize_turn_check_scope_defaults_and_none_clearing(raw_scope: Any, verdict: str, expected: str) -> None:
    assert turn_check.normalize_turn_check_scope(raw_scope, verdict) == expected


@pytest.mark.asyncio
async def test_judge_turn_with_llm_clears_scope_and_task_when_d28_overturns_to_none() -> None:
    llm = _StubLLM(
        json.dumps({"verdict": "promised", "scope": "settings", "task": "打开字幕"}),
        decided={"verdict": SimpleNamespace(probabilities={"chat": 0.9, "will_do": 0.1})},
    )
    verdict = await turn_check.judge_turn_with_llm(llm, "字幕真好看", "哈哈是呀", "zh")
    assert (verdict.kind, verdict.scope, verdict.raw_scope, verdict.task, verdict.model_calls) == ("none", "", "", "", 2)


@pytest.mark.asyncio
async def test_judge_turn_with_llm_preserves_scope_when_d28_confirms_non_none() -> None:
    llm = _StubLLM(
        json.dumps({"verdict": "promised", "scope": "settings（本应用设置）", "task": "打开字幕"}),
        decided={"verdict": SimpleNamespace(probabilities={"done_action": 0.85, "chat": 0.15})},
    )
    verdict = await turn_check.judge_turn_with_llm(llm, "帮我打开字幕", "字幕已经开好啦", "zh")
    assert (verdict.kind, verdict.scope, verdict.raw_scope, verdict.task, verdict.model_calls) == (
        "claimed_done",
        "settings",
        "settings",
        "打开字幕",
        2,
    )


@pytest.mark.asyncio
async def test_judge_turn_with_llm_defaults_template_echo_scope_to_external() -> None:
    llm = _StubLLM(json.dumps({"verdict": "promised", "scope": "settings|external|both", "task": "查天气"}))
    verdict = await turn_check.judge_turn_with_llm(llm, "查天气", "好的我去查", "zh")
    assert (verdict.kind, verdict.scope, verdict.raw_scope, verdict.task, verdict.model_calls) == (
        "promised",
        "external",
        "",
        "查天气",
        1,
    )


@pytest.mark.parametrize(
    ("text", "expected_gate", "expected_strict"),
    [
        # All 8 locales positive N.E.K.O. setting requests.
        ("帮我打开悬浮字幕", True, True),
        ("幫我把主動搭話模式調成專注模式", True, True),
        ("Please turn on floating subtitles", True, True),
        ("Turn on subtitles", True, True),
        ("Please merge consecutive messages", True, True),
        ("字幕表示をオンにして", True, True),
        ("連続メッセージの統合をオンにして", True, True),
        ("능동 대화 모드를 켜줘", True, True),
        ("연속 메시지 합치기 켜줘", True, True),
        ("Включи субтитры пожалуйста", True, True),
        ("Activa los subtítulos por favor", True, True),
        ("Ative as legendas por favor", True, True),
        ("帮我关掉隐私模式", True, False),
        ("帮我关掉视觉隐私", True, True),
        ("换个角色音色", True, True),
        ("把你的声音换一下", True, True),
        ("把界面语言改成英文", True, True),
        ("Please turn on edge peek", True, True),
        ("帮我把subtitleEnabled打开", True, True),
        ("把proactive.mode改成专注", True, True),
        ("帮我改一下API密钥", True, False),
        ("Can you change the API key", True, False),
        ("帮我改一下自定义人设", True, True),
        ("把使魔权限全打开", True, True),
        ("Grant familiar permissions", True, True),
        ("Grant all tool permissions", True, False),
        ("帮我开启自动回忆", True, True),
        ("Turn on memory recall", True, True),
        ("以后叫我阿明", True, False),
        ("以後叫我阿明", True, False),
        ("改叫我老大", True, False),
        ("改口叫我阿明", True, True),
        ("Call me Alex from now on", True, False),
        ("Turn off catgirl visit", True, True),
        ("Enable visit mode", True, True),
        ("お出かけモードをオフにして", True, True),
        ("Please undo your last setting change", True, False),
        ("undo the last setting change", True, False),
        ("Please undo your last app setting change", True, True),
        # Round 2 (R2-1): ride-hailing, documents, dev/cloud tools, and generic unbranded phrases MUST NOT promote!
        ("call me a taxi", False, False),
        ("call me an Uber", False, False),
        ("change the language of my Word document to French", True, False),
        ("find my OpenAI api key", True, False),
        ("enable auto start for my docker container", True, False),
        ("change the language of this file", True, False),
        ("find my api key", True, False),
        ("enable auto start for my script", True, False),
        ("帮我打车去机场", False, False),
        ("帮我改文档语言", True, False),
        ("帮我修改这个文档的语言", False, False),
        ("帮我配置Docker容器开机自启", True, False),
        # C-class external traps (including CJK + ASCII adjacency) MUST NOT trigger strict promotion.
        ("把Windows系统音量调小一点", False, False),
        ("把声音调大一点", False, False),
        ("把电脑声音调小", False, False),
        ("帮我开启文件夹权限", False, False),
        ("ファイルの権限を変更して", False, False),
        ("把Windows界面语言改成英文", True, False),
        ("把Steam界面语言改成中文", True, False),
        ("帮我改一下VSCode界面语言", True, False),
        ("帮我开启OBS的语音降噪", True, False),
        ("帮我打开Chrome的隐私模式", True, False),
        ("帮我打开Edge隐私模式", True, False),
        ("帮我给这个视频压中文字幕", False, False),
        ("帮我打开B站的字幕", True, False),
        ("幫我打開嗶哩嗶哩的字幕", False, False),
        ("帮我给这部电影打开字幕", True, False),
        ("帮我打开播放器字幕", True, False),
        ("把Chrome浏览器设置打开", False, False),
        ("把OBS降噪打开", False, False),
        ("帮我给movie.mp4导出.srt字幕文件", False, False),
        ("Chromeのプライバシーモードをオンにして", True, False),
        ("OBSの音声ノイズ低減をオンにして", True, False),
        ("YouTubeの字幕をオンにして", True, False),
        ("Windowsの表示言語を英語にして", True, False),
        ("Chrome의 프라이버시 모드를 켜줘", True, False),
        ("YouTube의 자막을 켜줘", True, False),
        ("Turn on subtitles in YouTube browser", True, False),
        ("Turn on subtitles in Plex", True, False),
        ("Turn on subtitles in Jellyfin", True, False),
        ("把客厅的灯关掉", False, False),
        # Ordinary chitchat & non-setting requests MUST NOT fire pre-gate or strict guard.
        ("今天好累啊", False, False),
        ("帮我订一张去东京的机票", False, False),
        ("明天上海天气怎么样", False, False),
        ("I want to visit Japan next month", False, False),
        ("Visit https://example.com and check the price", False, False),
        ("我妈刚才叫我下去吃饭", False, False),
        ("老板叫我明天早点到", False, False),
        ("我媽剛才叫我下去吃飯", False, False),
        ("今日はお出かけしたよ", False, False),
        ("Call me when you get home", False, False),
        ("Please call me later", False, False),
        ("Call me back at 5", False, False),
    ],
)
def test_zero_token_setting_cues_gate_and_strict_guard(
    text: str,
    expected_gate: bool,
    expected_strict: bool,
) -> None:
    assert turn_check.looks_like_settings_request(text, "") is expected_gate
    assert turn_check.looks_like_strict_neko_setting(text, "") is expected_strict


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("帮我开启OBS的语音降噪", True),
        ("帮我打开Chrome的隐私模式", True),
        ("把Windows界面语言改成英文", True),
        ("YouTubeの字幕をオンにして", True),
        ("Chrome의 프라이버시 모드를 켜줘", True),
        ("帮我打开B站字幕", True),
        ("幫我打開嗶哩嗶哩的字幕", True),
        ("帮我打开Edge隐私模式", True),
        ("Please turn on edge peek", False),
        ("帮我打开悬浮字幕", False),
    ],
)
def test_has_external_subject_cue_handles_cjk_ascii_boundaries_and_edge_peek(
    text: str,
    expected: bool,
) -> None:
    assert turn_check.has_external_subject_cue(text) is expected


@pytest.mark.parametrize("lang", LANGUAGES)
def test_clean_c_prompts_preserve_structure_watermark_and_scope_schema(lang: str) -> None:
    prompt = TURN_CHECK_PROMPT[lang]
    lines = prompt.splitlines()
    assert len(lines) == 7, f"{lang}: expected 7 lines, got {len(lines)}"
    assert "automation assessment agent, " in lines[0]
    for needle in (*TURN_CHECK_VERDICTS, *TURN_CHECK_SCOPES, '"verdict"', '"task"', '"scope"'):
        assert needle in prompt, f"{lang}: missing {needle}"
    l7 = lines[-1]
    assert "external|settings|builtin|both" in l7
    assert l7.index('"verdict"') < l7.index('"task"') < l7.index('"scope"')


def test_en_clean_c_l7_has_no_double_meaning_both_and_decision_instructions_updated() -> None:
    l7_en = TURN_CHECK_PROMPT["en"].splitlines()[-1]
    assert "for none leave task and scope empty" in l7_en
    assert "both empty for none" not in l7_en
    assert "changing this app's or the character's own settings." in TURN_CHECK_DECISION_INSTRUCTIONS


def test_extractor_system_prompt_documents_all_guided_denied_keys_and_rules() -> None:
    from config.prompts.prompts_self_settings import SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT
    from main_logic.self_settings.registry import SETTING_SPECS

    prompt = SELF_SETTINGS_EXTRACTOR_SYSTEM_PROMPT
    for key, spec in SETTING_SPECS.items():
        if not spec.is_writable:
            assert key in prompt, f"guided/denied key {key} missing from extractor system prompt"
    assert "Action hint is get" in prompt
    assert "proactiveVisionEnabled (privacy mode" in prompt
    assert "NOT focusModeEnabled" in prompt
    assert "familiar" not in prompt.lower()


def test_self_settings_turn_check_tables_cover_all_8_locales_and_respect_i18n_rules() -> None:
    required_keys = {"can_do", "no_record", "still_waiting", "claimed_not_writable", "filed", "card_sent", "promised_failed"}
    assert set(SELF_SETTINGS_TURN_CHECK_CUES) == set(LANGUAGES)
    assert set(SELF_SETTINGS_TURN_CHECK_STRICT_CUES) == set(LANGUAGES)
    assert set(SELF_SETTINGS_EXTERNAL_SUBJECT_CUES) == set(LANGUAGES)
    assert set(SELF_SETTINGS_TURN_CHECK_TEXTS) == set(LANGUAGES)

    for lang in LANGUAGES:
        table = SELF_SETTINGS_TURN_CHECK_TEXTS[lang]
        assert set(table) == required_keys
        assert "self_settings" in table["can_do"]
        assert "self_settings" in table["no_record"]
        for key, text in table.items():
            assert "dispatch_task" not in text, f"{lang}.{key} leaked dispatch_task"
            assert "任务派发" not in text and "任務派發" not in text, f"{lang}.{key} leaked task dispatch wording"
            for forbidden in VISIT_FORBIDDEN_TERMS.get(lang, ()):
                if lang in ("zh", "zh-TW", "ja", "ko"):
                    assert forbidden.lower() not in text.lower(), f"{lang}.{key} contains forbidden term {forbidden!r}"
                else:
                    assert re.search(rf"\b{re.escape(forbidden)}\b", text, re.IGNORECASE) is None, (
                        f"{lang}.{key} contains forbidden term {forbidden!r}"
                    )

    # Verify zh-TW entries contain no common Simplified-only characters.
    for simplified in ("应用", "设置", "记录", "确认", "刚才", "实际", "调用", "没能", "无法", "说明"):
        for text in SELF_SETTINGS_TURN_CHECK_TEXTS["zh-TW"].values():
            assert simplified not in text
        assert simplified not in TURN_CHECK_PROMPT["zh-TW"]


@pytest.mark.asyncio
async def test_aclose_turn_check_llm_closes_and_resets_singleton() -> None:
    closed: list[str] = []

    class _FakeClient:
        async def aclose(self) -> None:
            closed.append("closed")

    llm = turn_check.get_turn_check_llm()
    llm._clients[120] = (("recognition", "k", "u", "m", None, 120), _FakeClient())
    await turn_check.aclose_turn_check_llm()
    assert closed == ["closed"]
    assert turn_check._default_turn_check_llm is None


@pytest.mark.asyncio
async def test_configured_turn_check_llm_evicts_and_closes_client_on_config_change(monkeypatch) -> None:
    created: list[Any] = []
    closed: list[str] = []
    current_cfg = {
        "api_key": "key-1",
        "base_url": "https://api.example.com/v1",
        "model": "small-v1",
        "provider_type": "openai",
    }

    class _FakeCM:
        def get_model_api_config(self, tier: str) -> dict[str, Any]:
            assert tier == "recognition"
            return dict(current_cfg)

    class _FakeClient:
        def __init__(self, tag: str) -> None:
            self.tag = tag

        async def aclose(self) -> None:
            closed.append(self.tag)

    async def _fake_create_chat_llm_async(**kwargs: Any) -> Any:
        c = _FakeClient(f"{kwargs['model']}:{kwargs['api_key']}")
        created.append(c)
        return c

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda migrate=False: _FakeCM())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_chat_llm_async)

    llm = turn_check.ConfiguredTurnCheckLLM()
    first = await llm._client(120)
    second = await llm._client(120)
    assert first is second
    assert len(created) == 1
    assert closed == []

    # Switching model/api_key under the same budget evicts and acloses the old client.
    current_cfg["model"] = "small-v2"
    current_cfg["api_key"] = "key-2"
    third = await llm._client(120)
    assert third is not first
    assert len(created) == 2
    assert closed == ["small-v1:key-1"]
    assert list(llm._clients.keys()) == [120]

    await llm.aclose()
    assert closed == ["small-v1:key-1", "small-v2:key-2"]


@pytest.mark.asyncio
async def test_configured_turn_check_llm_concurrent_same_key_cold_start_preserves_winner(monkeypatch) -> None:
    import asyncio

    both_creating = asyncio.Event()
    release_creation = asyncio.Event()
    created: list[Any] = []
    closed: list[int] = []

    class _FakeCM:
        def get_model_api_config(self, tier: str) -> dict[str, Any]:
            assert tier == "recognition"
            return {
                "api_key": "key-1",
                "base_url": "https://api.example.com/v1",
                "model": "small-v1",
                "provider_type": "openai",
            }

    class _FakeClient:
        def __init__(self, idx: int) -> None:
            self.idx = idx

        async def aclose(self) -> None:
            closed.append(self.idx)

    async def _fake_create_chat_llm_async(**kwargs: Any) -> Any:
        del kwargs
        c = _FakeClient(len(created) + 1)
        created.append(c)
        if len(created) == 2:
            both_creating.set()
        await release_creation.wait()
        return c

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda migrate=False: _FakeCM())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_chat_llm_async)

    llm = turn_check.ConfiguredTurnCheckLLM()
    t1 = asyncio.create_task(llm._client(120))
    t2 = asyncio.create_task(llm._client(120))
    await asyncio.wait_for(both_creating.wait(), timeout=2.0)
    release_creation.set()
    c1, c2 = await asyncio.gather(t1, t2)

    # Both coroutines receive the exact same surviving winner; only the duplicate loser is closed.
    assert c1 is c2
    assert len(created) == 2
    loser_idx = 2 if c1.idx == 1 else 1
    assert closed == [loser_idx]
    assert llm._clients[120][1] is c1

    await llm.aclose()
    assert sorted(closed) == [1, 2]


@pytest.mark.asyncio
async def test_configured_turn_check_llm_defers_closing_retired_client_until_inflight_finishes(monkeypatch) -> None:
    import asyncio

    invoking_old = asyncio.Event()
    allow_old_finish = asyncio.Event()
    closed: list[str] = []
    current_cfg = {
        "api_key": "key-1",
        "base_url": "https://api.example.com/v1",
        "model": "small-v1",
        "provider_type": "openai",
    }

    class _FakeCM:
        def get_model_api_config(self, tier: str) -> dict[str, Any]:
            assert tier == "recognition"
            return dict(current_cfg)

    class _FakeClient:
        def __init__(self, tag: str) -> None:
            self.tag = tag
            self.is_closed = False

        async def ainvoke(self, messages: list[dict[str, Any]]) -> Any:
            del messages
            if self.tag == "small-v1":
                invoking_old.set()
                await allow_old_finish.wait()
            assert self.is_closed is False, f"{self.tag} was closed while ainvoke was in flight"
            return SimpleNamespace(content=f'{{"verdict":"none","from":"{self.tag}"}}')

        async def aclose(self) -> None:
            self.is_closed = True
            closed.append(self.tag)

    async def _fake_create_chat_llm_async(**kwargs: Any) -> Any:
        return _FakeClient(kwargs["model"])

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda migrate=False: _FakeCM())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _fake_create_chat_llm_async)
    monkeypatch.setattr("utils.token_tracker.set_call_type", lambda _t: None)

    llm = turn_check.ConfiguredTurnCheckLLM()
    old_task = asyncio.create_task(llm.complete(turn_check.TIER_TURN_CHECK, [{"role": "user", "content": "hi"}]))
    await asyncio.wait_for(invoking_old.wait(), timeout=2.0)

    # Switch config while small-v1 is actively awaiting ainvoke().
    current_cfg["model"] = "small-v2"
    new_resp = await llm.complete(turn_check.TIER_TURN_CHECK, [{"role": "user", "content": "hi2"}])
    assert "small-v2" in new_resp
    # Old client MUST NOT be closed while still in flight!
    assert closed == []

    # Once old_task finishes ainvoke(), the retired old client is automatically closed.
    allow_old_finish.set()
    old_resp = await old_task
    assert "small-v1" in old_resp
    assert closed == ["small-v1"]
    assert llm._retired == {}
    assert llm._in_flight == {}

    await llm.aclose()
    assert closed == ["small-v1", "small-v2"]


@pytest.mark.parametrize(
    ("user_text", "reply_text"),
    [
        ("連続メッセージの統合をオンにして", "はい、そうします"),
        ("メッセージ結合をオフにして", "はい、承知しました"),
        ("연속 메시지 합치기를 켜줘", "네, 알겠어요"),
        ("메시지 병합 꺼줘", "네, 알겠어요"),
    ],
)
def test_r3_9_ja_ko_merge_messages_ui_labels_hit_both_gate_and_strict_with_plain_affirmative_reply(
    user_text: str,
    reply_text: str,
) -> None:
    assert turn_check.looks_like_settings_request(user_text, reply_text) is True
    assert turn_check.looks_like_strict_neko_setting(user_text, "") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "cfg",
    [
        {"model": "", "api_key": "", "base_url": ""},
        {"model": "gpt-4o-mini", "api_key": "", "provider_type": "openai"},
        {},
    ],
)
async def test_r15_1_judge_turn_with_llm_skips_quietly_when_recognition_slot_unconfigured(
    cfg: dict[str, Any],
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    import logging

    class _FakeCM:
        def get_model_api_config(self, tier: str) -> dict[str, Any]:
            assert tier == "recognition"
            return dict(cfg)

    async def _unexpected_create(**kwargs: Any) -> Any:
        raise AssertionError(f"create_chat_llm_async should not be called when unconfigured: {kwargs}")

    monkeypatch.setattr("utils.config_manager.get_config_manager", lambda migrate=False: _FakeCM())
    monkeypatch.setattr("utils.llm_client.create_chat_llm_async", _unexpected_create)

    llm = turn_check.ConfiguredTurnCheckLLM()
    with caplog.at_level(logging.WARNING, logger=turn_check.__name__):
        verdict = await turn_check.judge_turn_with_llm(llm, "帮我打开字幕", "好的这就开", "zh")

    assert verdict == turn_check.TurnVerdict(kind="none", task="", model_calls=0, scope="", raw_scope="")
    assert [r for r in caplog.records if r.levelno >= logging.WARNING] == []


def test_parse_json_object_handles_deep_nesting_braces_in_strings_and_stray_braces() -> None:
    assert not hasattr(turn_check, "_EMBEDDED_OBJECT_RE")

    # 4+ levels of nested objects wrapped in prose (the old 3-level regex failed here).
    deep = 'Analysis complete:\n{"a": {"b": {"c": {"d": {"e": 42}}}}}\nThanks!'
    assert turn_check.parse_json_object(deep) == {"a": {"b": {"c": {"d": {"e": 42}}}}}

    # Braces inside JSON string values wrapped in prose.
    braces_in_str = 'Result: {"verdict": "promised", "task": "fix {foo} and }bar{ in template"}'
    assert turn_check.parse_json_object(braces_in_str) == {
        "verdict": "promised",
        "task": "fix {foo} and }bar{ in template",
    }

    # Earlier non-JSON `{...}` in prose must not block scanning the later valid JSON object.
    stray_prefix = 'Note {not json} -> {"verdict": "none", "task": "", "scope": ""}'
    assert turn_check.parse_json_object(stray_prefix) == {"verdict": "none", "task": "", "scope": ""}

    # Trailing commas inside an embedded object even after an unbalanced quote in prose.
    trailing = 'She said "ok: {"verdict": "promised", "items": [1, 2,],} trailing'
    assert turn_check.parse_json_object(trailing) == {"verdict": "promised", "items": [1, 2]}

    # Top-level JSON arrays still return None rather than extracting an inner dict.
    assert turn_check.parse_json_object('[{"verdict": "none"}]') is None

    # Adversarial repeated braces with commas must not explode quadratically.
    assert turn_check.parse_json_object("{" * 500 + "," * 100) is None
