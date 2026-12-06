# -*- coding: utf-8 -*-
"""Leftover memory faults found in the nekobox runs.

- The conversation summary filled in what the user never said (a pet whose
  species was never named became "a one-year-old kitten", and every later memo
  copied it), and wrote the character's own guess about the screen as
  something the user did.
- A startup greeting read a line the character had said in the memo as
  something the user had said.
- Reflection synthesis and the legacy recheck prompts invited the model to
  guess an offset; synthesis sees no time on its fact lines, so the guess was
  counted from the synthesis run and replaced the facts' own event times.
- Fact extraction fused two things said in one line into one event.
- Offsets were resolved against the time the facts were saved, not the "now"
  the extraction prompt stated (covered with path B in
  ``test_fact_extraction_spoken_time.py``).
"""
from __future__ import annotations

from datetime import datetime, timedelta
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from config.prompts import prompts_memory as pm
from config.prompts.prompts_proactive import get_startup_greeting_guidance

LANGS = ('zh', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt')
OPEN, CLOSE = "======以下为对话======", "======以上为对话======"


# ── conversation summary ──

_SUMMARY_NO_FILL = {
    'zh': '没说出的细节不要自己补', 'zh-TW': '沒說出的細節不要自己補',
    'en': 'Do not fill in details the conversation never stated', 'ja': '会話で言われていない細部を補わないでください',
    'ko': '대화에서 말하지 않은 세부를 채우지 마세요', 'ru': 'Не додумывайте подробности, которых в беседе не было',
    'es': 'No completes detalles que la conversación no dijo', 'pt': 'Não complete detalhes que a conversa não disse',
}
_SUMMARY_WHO_SAID = {
    'zh': '分清是谁说的', 'zh-TW': '分清是誰說的', 'en': 'Keep track of who said what',
    'ja': '誰が言ったかを区別してください', 'ko': '누가 한 말인지 구분하세요', 'ru': 'Различайте, кто что сказал',
    'es': 'Distingue quién dijo qué', 'pt': 'Distinga quem disse o quê',
}


@pytest.mark.parametrize("table", ('RECENT_HISTORY_MANAGER_PROMPT', 'DETAILED_RECENT_HISTORY_MANAGER_PROMPT'))
@pytest.mark.parametrize("lang", LANGS)
def test_summary_prompts_add_no_details_and_keep_who_said_it(table, lang):
    text = getattr(pm, table)[lang]
    tail = text[text.index(CLOSE):]

    assert tail.count(_SUMMARY_NO_FILL[lang]) == 1, (table, lang)
    who = next(line for line in tail.splitlines() if _SUMMARY_WHO_SAID[lang] in line)
    assert who.count("{MASTER_NAME}") >= 2, "写明是用户本人说出口或认下的"
    assert text.count(OPEN) == 1 and text.count(CLOSE) == 1


@pytest.mark.parametrize("lang", LANGS)
def test_summary_prompts_still_render_the_way_the_compressor_renders_them(lang):
    brief = pm.get_recent_history_manager_prompt(lang).replace("%s", "小满 | 汤圆昨晚越狱了").replace("{MASTER_NAME}", "小满")
    detailed = (pm.get_detailed_recent_history_manager_prompt(lang) % "小满 | 汤圆昨晚越狱了").replace("{MASTER_NAME}", "小满")

    for prompt in (brief, detailed):
        assert "小满 | 汤圆昨晚越狱了" in prompt
        assert "{MASTER_NAME}" not in prompt and "%s" not in prompt


# ── startup greeting ──

_GREETING_OWN_WORDS = {
    'zh': '你自己说过或猜过、小满没说过也没认过的事，不是小满说的或做的',
    'zh-TW': '你自己說過或猜過、小满沒說過也沒認過的事，不是小满說的或做的',
    'en': 'and that 小满 never said or confirmed, is not something 小满 said or did',
    'ja': '小满が言っても認めてもいないものは、小满が言ったことやしたことではない',
    'ko': '小满가 말하거나 인정하지 않은 것은 小满가 한 말이나 행동이 아니다',
    'ru': 'а 小满 этого не говорил и не подтверждал, не говори, будто это сказал или сделал 小满',
    'es': 'y que 小满 nunca dijo ni confirmó, no es algo que 小满 dijo o hizo',
    'pt': 'e que 小满 nunca disse nem confirmou, não é algo que 小满 disse ou fez',
}


@pytest.mark.parametrize("lang", LANGS)
def test_startup_greeting_keeps_the_characters_own_words_apart(lang):
    """Only what the user never said or confirmed is kept apart: a guess the
    user later confirmed may still be brought up as theirs."""
    guidance = get_startup_greeting_guidance(3 * 3600, lang, master="小满", memory_cue="小满曾和阿宁一同吃湘菜")

    assert guidance.count(_GREETING_OWN_WORDS[lang]) == 1, lang
    assert "{master}" not in guidance
    assert guidance.count("======以下为启动问候约束======") == 1
    assert guidance.count("======以上为启动问候约束======") == 1


@pytest.mark.parametrize("lang", LANGS)
def test_startup_greeting_without_a_user_name_keeps_every_subject(lang):
    neutral = pm.get_neutral_human_label(lang)
    for master in ("", "   "):
        guidance = get_startup_greeting_guidance(3 * 3600, lang, master=master)

        assert _GREETING_OWN_WORDS[lang].replace("小满", neutral) in guidance, lang
        assert "{master}" not in guidance
        assert "  said" not in guidance and "不是说的" not in guidance


# ── reflection synthesis and legacy rechecks ──

_GUESS = {
    'zh': '猜测一个数字', 'zh-TW': '猜測一個數字', 'en': 'guess one from context', 'ja': '文脈から推測した数字',
    'ko': '맥락으로 추측한 수치', 'ru': 'угадать его из контекста', 'es': 'inferirlo del contexto',
    'pt': 'estimá-lo pelo contexto',
}
_NO_ESTIMATE = {
    'zh': '事实正文里没有写明时间的，整段 event_when 写 null，不要自己估一个',
    'zh-TW': '事實正文裡沒有寫明時間的，整段 event_when 寫 null，不要自己估一個',
    'en': 'when the fact text itself states no time, write event_when as null and do not estimate one',
    'ja': '事実の本文に時間が書かれていなければ event_when 全体を null にし、自分で見積もらない',
    'ko': '사실 본문에 시간이 적혀 있지 않으면 event_when 전체를 null로 쓰고, 직접 어림잡지 말 것',
    'ru': 'если в тексте факта время не названо, пишите всё event_when = null и не прикидывайте его сами',
    'es': 'si el texto del hecho no dice ningún momento, escribe event_when como null y no lo estimes',
    'pt': 'se o texto do fato não disser nenhum momento, escreva event_when como null e não o estime',
}
_CREATION_FALLBACK = {
    'zh': '兜底为创建时刻', 'zh-TW': '以建立時刻作為備援', 'en': 'falls back to creation time',
    'ja': '作成時刻でフォールバック', 'ko': '생성 시각으로 폴백', 'ru': 'подставит время создания',
    'es': 'usa el tiempo de creación', 'pt': 'usa o horário de criação',
}


@pytest.mark.parametrize("lang", LANGS)
def test_reflection_prompt_leaves_event_time_to_the_facts(lang):
    text = pm.REFLECTION_PROMPT[lang]

    assert _GUESS[lang] not in text, lang
    assert _CREATION_FALLBACK[lang] not in text, "合成拿不到时间时沿用事实自己的时间，不是创建时刻"
    assert text.count(_NO_ESTIMATE[lang]) == 1, lang
    assert '{"offset": -3, "unit": "day"}' in text, "「前几天」这类说法的粗粒度例子还在"
    assert text.count("======以下为事实======") == 1 and text.count("======以上为事实======") == 1


def test_legacy_recheck_prompts_do_not_guess_an_offset():
    fact = pm.MEMORY_RECHECK_FACT_PROMPT.format(FACT_TEXT="小满跟朋友吃了火锅", CREATED_AT="2027-03-02T20:13:00")
    reflection = pm.MEMORY_RECHECK_REFLECTION_PROMPT.format(
        REFLECTION_TEXT="小满喜欢火锅", CREATED_AT="2027-03-02T20:13:00", SOURCE_FACTS="（无）",
    )

    for prompt in (fact, reflection):
        assert "猜测一个数字" not in prompt
        assert '{"event_when": null}' in prompt or '"event_when": null}' in prompt
    assert "不要凭空猜一个日子" in fact, "没时间线索的具体的事写 null，按创建时刻算"


def test_synthesis_without_event_when_keeps_the_facts_event_time():
    """What the reflection prompt now promises: with event_when null, a
    reflection takes the event window its supporting facts recorded."""
    from memory.reflection.synthesis import _recover_supporting_event_window

    facts = [
        {"id": "f1", "created_at": "2027-03-08T12:30:00", "event_when_raw": {"start": {"offset": 4, "unit": "day"}, "end": None},
         "event_start_at": "2027-03-12T12:30:00", "event_end_at": None},
    ]

    start, end = _recover_supporting_event_window(facts, needs_end=True)

    assert start == "2027-03-12T12:30:00" and end == "2027-03-12T12:30:00"


# ── one line, two things ──

_KEEP_APART = {
    'zh': '一句话里说了两件事、没说它们是同一件事的，分开记', 'zh-TW': '一句話裡說了兩件事、沒說它們是同一件事的，分開記',
    'en': 'record them separately instead of fusing them into one', 'ja': '別々に記録して一つにまとめない',
    'ko': '따로 기록하고 하나로 합치지 말 것', 'ru': 'записывайте их отдельно, не сливая в одну',
    'es': 'regístralas por separado en vez de fundirlas en una', 'pt': 'registre-as separadamente em vez de fundi-las numa só',
}


@pytest.mark.parametrize("table", ('FACT_EXTRACTION_PROMPT', 'FACT_EXTRACTION_BATCH_PROMPT', 'FACT_EXTRACTION_AI_AWARE_PROMPT'))
@pytest.mark.parametrize("lang", LANGS)
def test_extraction_prompts_keep_two_things_in_one_line_apart(table, lang):
    text = getattr(pm, table)[lang]
    head = text[:text.index(OPEN)]

    assert head.count(_KEEP_APART[lang]) == 1, (table, lang)
    assert text.count(OPEN) == 1 and text.count(CLOSE) == 1


# ── offsets resolve against the conversation's "now" ──

_WALL = {"now": datetime(2027, 3, 3, 9, 0)}


class _FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return _WALL["now"]


def _store(tmp_path: Path):
    from memory.facts import FactStore

    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    data = ("小满", "奈奈", {}, {}, {"human": "小满", "system": "SYS"}, {}, {}, {}, {})
    cm.aget_character_data = AsyncMock(return_value=data)
    cm.get_character_data = MagicMock(return_value=data)
    with patch("memory.facts.get_config_manager", return_value=cm):
        store = FactStore()
    store._config_manager = cm
    return store


def _said(lines):
    import json

    from app.memory_server.rows import _extract_role_tagged_messages_from_rows
    from utils.llm_client import convert_to_messages

    rows = [
        (at, 'session-1', json.dumps({'type': 'human', 'data': {'content': text}}, ensure_ascii=False))
        for at, text in lines
    ]
    return convert_to_messages(_extract_role_tagged_messages_from_rows(rows))


@pytest.mark.asyncio
async def test_a_late_window_dates_events_from_when_it_was_said(tmp_path, monkeypatch):
    """Said before midnight, saved the next morning: "tomorrow" is the day
    after the conversation, not the day after the save."""
    store = _store(tmp_path)
    monkeypatch.setattr("memory.facts.write_pipeline.datetime", _FixedClock)
    said = datetime(2027, 3, 2, 23, 50)
    messages = _said([(said - timedelta(hours=1), "明天上午考科目二"), (said, "先睡了")])

    created = await store._apersist_new_facts("奈奈", [
        {"text": "小满要考科目二", "importance": 7, "entity": "master",
         "event_when": {"start": {"offset": 1, "unit": "day"}, "end": {"offset": 1, "unit": "day"}}},
        {"text": "小满喜欢早睡", "importance": 5, "entity": "master"},
    ], semantic_dedup=False, source_messages=messages, progress_pass='a')

    exam, habit = sorted(created, key=lambda f: f["text"] != "小满要考科目二")
    assert exam["created_at"] == _WALL["now"].isoformat()
    assert datetime.fromisoformat(exam["event_start_at"]) == said + timedelta(days=1), "从说话那一刻算，不从落盘时刻算"
    assert datetime.fromisoformat(exam["event_end_at"]) == said + timedelta(days=1)
    assert habit["event_start_at"] == habit["created_at"], "没写时间的仍按记下的时刻，不当成有事件时间"


@pytest.mark.asyncio
async def test_without_timed_messages_offsets_count_from_the_save(tmp_path, monkeypatch):
    from utils.llm_client import HumanMessage

    store = _store(tmp_path)
    monkeypatch.setattr("memory.facts.write_pipeline.datetime", _FixedClock)

    created = await store._apersist_new_facts("奈奈", [
        {"text": "小满要考科目二", "importance": 7, "entity": "master",
         "event_when": {"start": {"offset": 1, "unit": "day"}, "end": None}},
    ], semantic_dedup=False, source_messages=[HumanMessage(content="明天上午考科目二")], progress_pass='a')

    assert datetime.fromisoformat(created[0]["event_start_at"]) == _WALL["now"] + timedelta(days=1)
