# -*- coding: utf-8 -*-
"""Regression tests for the hypothetical / role-play fact guard.

The design contract is deliberately narrow:

1. A fact whose **leading** frame is hypothetical or role-play never enters
   ``facts.json``.
2. A conditional tail inside an asserted fact is not discarded; it can encode
   a real constraint.
3. Ordinary preferences that merely mention role-play (a genre, a game) are
   still facts.
"""
from __future__ import annotations

from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from memory.fact_guard import is_hypothetical_statement


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "假设我喜欢猫",
        "假如主人讨厌下雨",
        "如果明天有空，用户会去图书馆",
        "用户说如果考试不及格就重考",
        "就当我已经毕业了",
        "假装我们认识很多年",
        "角色扮演：我现在是一只猫",
        "剧本里主人是我哥哥",
        "故事中用户会飞",
        "开玩笑说用户是外星人",
        "If I were a cat, I would sleep all day.",
        "User said suppose she likes coffee.",
        "What if the master is a wizard?",
        "In character, the neko is a knight.",
        "Roleplay as a pirate captain.",
        "Предположим, я люблю кофе.",
    ],
)
def test_explicit_hypothetical_or_roleplay_is_rejected(text):
    assert is_hypothetical_statement(text) is True


@pytest.mark.unit
@pytest.mark.parametrize(
    "text",
    [
        "用户喜欢喝咖啡",
        "用户对花生过敏，如果在外吃饭需要提醒",
        "假设检验是统计学方法",
        "用户喜欢角色扮演游戏",
        "用户是《剧本杀》玩家",
        "Imagine Dragons 是用户喜欢的乐队",
        "幻想乡是用户喜欢的游戏场景",
        "Roleplay is the user's favorite genre.",
        "用户说明天要去跑步",
    ],
)
def test_asserted_fact_is_kept(text):
    assert is_hypothetical_statement(text) is False


def _make_fact_store():
    """Build a FactStore that can drive ``_apersist_new_facts`` without config."""
    from memory.facts import FactStore

    with patch("memory.facts.get_config_manager", return_value=MagicMock()):
        fs = FactStore(time_indexed_memory=None)
    fs._facts = {"悠怡": []}
    return fs


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apersist_skips_hypothetical_fact_but_keeps_asserted_one():
    fs = _make_fact_store()
    fs.asave_facts = AsyncMock(return_value=None)

    extracted = [
        {"text": "假设我喜欢猫", "importance": 8, "entity": "master"},
        {"text": "用户喜欢猫", "importance": 8, "entity": "master"},
    ]
    with patch.object(fs, "aload_facts", AsyncMock(return_value=[])):
        created = await fs._apersist_new_facts("悠怡", extracted)

    assert [fact["text"] for fact in created] == ["用户喜欢猫"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apersist_only_hypotheticals_returns_empty():
    fs = _make_fact_store()
    fs.asave_facts = AsyncMock(return_value=None)

    with patch.object(fs, "aload_facts", AsyncMock(return_value=[])):
        created = await fs._apersist_new_facts(
            "悠怡",
            [{"text": "如果用户是猫", "importance": 7, "entity": "master"}],
        )

    assert created == []
