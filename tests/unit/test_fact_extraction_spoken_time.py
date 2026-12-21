# -*- coding: utf-8 -*-
"""Fact extraction knows when each line was said and what time it is now.

event_when offsets are resolved against the time a fact is written. Without
the current time in the prompt and the time on each line, the model dated an
untimed event ("had beef stir-fry with A-Ning") a day early in about one in
five dated facts, and recall by date then missed it.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock

import pytest

from config.prompts import prompts_memory as pm
from memory.facts import FactStore
from utils.llm_client import HumanMessage, convert_to_messages

LANGS = ('zh', 'zh-TW', 'en', 'ja', 'ko', 'ru', 'es', 'pt')
NOW = datetime(2027, 3, 3, 0, 30)
_WALL_CLOCK = {"now": NOW}


class _FixedClock(datetime):
    @classmethod
    def now(cls, tz=None):
        return _WALL_CLOCK["now"]


@pytest.fixture(autouse=True)
def _reset_wall_clock():
    _WALL_CLOCK["now"] = NOW
    yield
    _WALL_CLOCK["now"] = NOW


def _store(tmp_path: Path) -> FactStore:
    cm = MagicMock()
    cm.memory_dir = str(tmp_path)
    data = ("小明", "小天", {}, {}, {"human": "小明", "system": "SYS"}, {}, {}, {}, {})
    cm.get_character_data = MagicMock(return_value=data)
    cm.aget_character_data = AsyncMock(return_value=data)
    store = FactStore(time_indexed_memory=MagicMock())
    store._config_manager = cm
    return store


def _stored_rows_as_messages(lines: list[tuple[datetime, str]]):
    """The messages the signal loop builds from stored chat rows."""
    from app.memory_server.rows import _extract_role_tagged_messages_from_rows

    rows = [
        (at, 'session-1', json.dumps({'type': 'human', 'data': {'content': text}}, ensure_ascii=False))
        for at, text in lines
    ]
    return convert_to_messages(_extract_role_tagged_messages_from_rows(rows))


@pytest.fixture
def captured(tmp_path, monkeypatch):
    store = _store(tmp_path)
    prompts: list[str] = []

    async def _capture(prompt, character_name, **_kwargs):
        prompts.append(prompt)
        return []

    monkeypatch.setattr(store, "_allm_call_with_retries", _capture)
    monkeypatch.setattr("memory.facts.get_global_language_full", lambda: "zh-CN")
    # raising=False: the same tests also run against code without the clock.
    monkeypatch.setattr("memory.facts.extraction.datetime", _FixedClock, raising=False)
    return store, prompts


@pytest.mark.asyncio
async def test_prompt_states_now_and_when_each_line_was_said(captured):
    store, prompts = captured
    messages = _stored_rows_as_messages([
        (datetime(2027, 3, 2, 23, 50), "刚跟阿宁吃完小炒黄牛肉，辣得嗓子疼"),
        (datetime(2027, 3, 3, 0, 20), "明天还要早起开会"),
        (datetime(2026, 12, 31, 23, 0), "跨年夜那天我在加班"),
    ])

    await store._allm_extract_facts("小天", messages)

    prompt = prompts[0]
    assert "现在是 2027-03-03 00:20（星期三）" in prompt, "现在取这段对话最后一句的时刻"
    assert "[SOURCE 1] human (小明) [03-02 23:50] | 刚跟阿宁吃完小炒黄牛肉" in prompt, "零点前说的那句要带上它的日期"
    assert "[SOURCE 2] human (小明) [03-03 00:20] | 明天还要早起开会" in prompt
    assert "[SOURCE 3] human (小明) [2026-12-31 23:00] | 跨年夜那天我在加班" in prompt, "不是今年的要写出年份"
    assert "{NOW}" not in prompt
    assert "猜测一个数字" not in prompt


@pytest.mark.asyncio
async def test_a_late_extraction_counts_from_the_conversation(captured):
    """A window extracted the next morning (a retry, a replay after a restart)
    keeps the conversation's present: the pinned section resolves the same
    offsets against the conversation's latest message, not the extraction."""
    store, prompts = captured
    _WALL_CLOCK["now"] = datetime(2027, 3, 3, 9, 0)
    messages = _stored_rows_as_messages([
        (datetime(2027, 3, 2, 22, 0), "明天上午考科目二"),
        (datetime(2027, 3, 2, 23, 50), "先睡了"),
    ])

    await store._allm_extract_facts("小天", messages)

    assert "现在是 2027-03-02 23:50（星期二）" in prompts[0]
    assert "[SOURCE 1] human (小明) [03-02 22:00] | 明天上午考科目二" in prompts[0]


@pytest.mark.asyncio
async def test_late_received_messages_date_the_pinned_section_from_the_conversation(tmp_path, monkeypatch):
    """Received and owner-DM messages reach ``extract_facts`` without a
    conversation time and are extracted late by design; the pinned section
    must resolve offsets against the clock the prompt stated, not the admission."""
    from datetime import timedelta
    from unittest.mock import AsyncMock as _AsyncMock

    store = _store(tmp_path)
    said = (datetime.now() - timedelta(days=1)).replace(hour=23, minute=50, second=0, microsecond=0)
    messages = _stored_rows_as_messages([(said - timedelta(hours=1), "明天上午考科目二"), (said, "先睡了")])
    admitted: list = []

    async def _admit(character_name, accepted, *, conversation_at=None, **_kwargs):
        admitted.append(conversation_at)

    monkeypatch.setattr(store, "_allm_call_with_retries", _AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "_apersist_new_facts", _AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "_aadmit_pinned_candidates", _admit)
    monkeypatch.setattr("memory.facts.get_global_language_full", lambda: "zh-CN")

    await store.extract_facts(messages, "小天", fail_closed=True)
    # The window's last row is the character's reply, past midnight: the prompt
    # never shows it, so it must not date the pinned section.
    await store.extract_facts(messages, "小天", fail_closed=True, conversation_at=said + timedelta(minutes=11))
    await store.aextract_facts_and_detect_signals(
        "小天", messages, conversation_at=said + timedelta(minutes=11), judge=False,
    )
    untimed = [HumanMessage(content="明天上午考科目二")]
    await store.extract_facts(untimed, "小天", fail_closed=True, conversation_at=said - timedelta(days=3))

    assert admitted == [said, said, said, said - timedelta(days=3)], (
        "常驻区用提示词里的那个时刻（最后一句有时间的消息）；消息都没时间时才用调用方给的"
    )


@pytest.mark.asyncio
async def test_a_line_stamped_after_the_wall_clock_does_not_move_now_forward(captured):
    store, prompts = captured

    await store._allm_extract_facts("小天", _stored_rows_as_messages([
        (datetime(2027, 3, 3, 2, 0), "这句的时间戳比现在还晚"),
    ]))

    assert "现在是 2027-03-03 00:30（星期三）" in prompts[0]


@pytest.mark.asyncio
async def test_a_line_without_a_known_time_gets_no_mark(captured):
    store, prompts = captured

    await store._allm_extract_facts("小天", [HumanMessage(content="我周末打算去爬山")])

    assert "[SOURCE 1] human (小明) | 我周末打算去爬山" in prompts[0]
    assert "现在是 2027-03-03 00:30（星期三）" in prompts[0]


@pytest.mark.asyncio
async def test_group_batch_prompt_states_now(captured):
    store, prompts = captured
    segments = [{'messages': [HumanMessage(content="我下周三要去杭州出差")], 'speaker_label': 'Alice'}]

    await store._allm_extract_facts_batch("小天", segments)

    assert "现在是 2027-03-03 00:30（星期三），offset 从现在算起" in prompts[0]
    assert "{NOW}" not in prompts[0]


@pytest.mark.asyncio
async def test_ai_aware_extraction_states_now_and_when_each_line_was_said(captured, monkeypatch):
    """Path B counts offsets from the same "now" as path A: the latest timed line."""
    store, prompts = captured
    monkeypatch.setattr("memory.facts.external_import.datetime", _FixedClock, raising=False)
    _WALL_CLOCK["now"] = datetime(2027, 3, 3, 9, 0)
    messages = _stored_rows_as_messages([
        (datetime(2027, 3, 2, 22, 0), "明天上午考科目二"),
        (datetime(2027, 3, 2, 23, 50), "刚跟阿宁吃完小炒黄牛肉"),
    ])

    await store._allm_extract_facts_with_known_pool("小天", messages, [])

    assert "现在是 2027-03-02 23:50（星期二）" in prompts[0], "晚抽的窗口也按这段对话最后一句的时刻"
    assert "[SOURCE 1] human (小明) [03-02 22:00] | 明天上午考科目二" in prompts[0]
    assert "[SOURCE 2] human (小明) [03-02 23:50] | 刚跟阿宁吃完小炒黄牛肉" in prompts[0]
    assert "{NOW}" not in prompts[0]


@pytest.mark.asyncio
async def test_ai_aware_pinned_section_uses_the_clock_the_prompt_stated(tmp_path, monkeypatch):
    from datetime import timedelta
    from unittest.mock import AsyncMock as _AsyncMock

    store = _store(tmp_path)
    said = (datetime.now() - timedelta(days=1)).replace(hour=23, minute=50, second=0, microsecond=0)
    messages = _stored_rows_as_messages([(said - timedelta(hours=1), "明天上午考科目二"), (said, "先睡了")])
    admitted: list = []

    async def _admit(character_name, accepted, *, conversation_at=None, **_kwargs):
        admitted.append(conversation_at)

    monkeypatch.setattr(store, "_allm_call_with_retries", _AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "_apersist_new_facts", _AsyncMock(return_value=[]))
    monkeypatch.setattr(store, "_aadmit_pinned_candidates", _admit)
    monkeypatch.setattr("memory.facts.get_global_language_full", lambda: "zh-CN")

    await store.aextract_facts_with_known_pool("小天", messages, [], conversation_at=said + timedelta(minutes=11))
    await store.aextract_facts_with_known_pool(
        "小天", [HumanMessage(content="明天上午考科目二")], [], conversation_at=said - timedelta(days=3),
    )

    assert admitted == [said, said - timedelta(days=3)], "常驻区用提示词里的那个时刻；消息都没时间时才用调用方给的"


_OLD_GUESS = {
    'zh': '猜测一个数字',
    'zh-TW': '猜測一個數字',
    'en': 'you may guess one from context',
    'ja': '文脈から推測した数字を使ってよく',
    'ko': '맥락으로 추측한 수치를 써도 되며',
    'ru': 'можно угадать его из контекста',
    'es': 'puedes inferirlo del contexto',
    'pt': 'você pode estimá-lo pelo contexto',
}


@pytest.mark.parametrize("lang", LANGS)
def test_extraction_prompts_state_now_and_drop_the_guess(lang):
    base = pm.FACT_EXTRACTION_PROMPT[lang]
    batch = pm.FACT_EXTRACTION_BATCH_PROMPT[lang]

    for text in (base, batch):
        assert text.count("{NOW}") == 1, lang
        section = text[text.index("\nevent_when"):]
        assert section.index("{NOW}") < section.index("offset"), "现在的时刻写在 event_when 说明里"
    assert "[03-02 20:13]" in base, "说明对话行上的时间是什么"
    assert _OLD_GUESS[lang] not in base, lang
    assert base.count("======以下为对话======") == 1 and base.count("======以上为对话======") == 1
    assert batch.count("======以下为对话======") == 1 and batch.count("======以上为对话======") == 1

    ai_aware = pm.FACT_EXTRACTION_AI_AWARE_PROMPT[lang]
    assert ai_aware.count("{NOW}") == 1, lang
    head = ai_aware[:ai_aware.index("======以下为对话======")]
    now_line = next(line for line in head.splitlines() if "{NOW}" in line)
    assert "[03-02 20:13]" in now_line, "路径 B 也说明对话行上的时间是什么"
    assert head.index(now_line) < head.index("- event_when"), lang
    assert _OLD_GUESS[lang] not in ai_aware, lang


@pytest.mark.parametrize("lang", LANGS)
def test_render_prompt_now_names_the_weekday(lang):
    names = pm.PROMPT_NOW_WEEKDAYS[lang]
    assert len(names) == 7 and len(set(names)) == 7, lang
    rendered = pm.render_prompt_now(NOW, lang)
    assert rendered.startswith("2027-03-03 00:30"), rendered
    assert names[2] in rendered, "2027-03-03 是星期三"


def test_prompt_now_tables_cover_every_locale():
    assert set(pm.PROMPT_NOW_WEEKDAYS) == set(LANGS)
    assert set(pm.PROMPT_NOW_FORMAT) == set(LANGS)
