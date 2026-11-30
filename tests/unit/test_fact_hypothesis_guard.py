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

import logging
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
        "如果用户是猫是用户最喜欢的电影",
        "若有一天用户变成猫，用户就能听懂猫叫",
        "假如明天是用户最喜欢的歌手的生日，用户会去见他",
        "用户说如果考试不及格就重考",
        "用户说：“假设我喜欢猫”",
        "用户表示，如果考试不及格就重考",
        "用户说：“角色扮演：我现在是一只猫”",
        "就当我已经毕业了",
        "假装我们认识很多年",
        "角色扮演：我现在是一只猫",
        "角色扮演中，我是主人",
        "剧本里主人是我哥哥",
        "故事中用户会飞",
        "开玩笑说用户是外星人",
        "If I were a cat, I would sleep all day.",
        "User said suppose she likes coffee.",
        'User said "suppose she likes coffee."',
        'User said, "suppose she likes coffee."',
        "I suppose she likes coffee.",
        "Hypothetically, the user is a cat.",
        "What if the master is a wizard?",
        "In character, the neko is a knight.",
        "Roleplay as a pirate captain.",
        "Предположим, я люблю кофе.",
        "Juego de rol: ahora soy un gato.",
        "Juego de rol en el que soy un gato.",
        "Juego de rol donde soy un gato.",
        "Imagina que soy un gato.",
        "가정하면 나는 고양이다",
        "가정해 보자, 나는 고양이다.",
        "가정한다면 나는 고양이다.",
        "ロールプレイで私は猫",
        "역할극에서 나는 고양이",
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
        "用户如果吃花生过敏，需要避免花生",
        "用户梦到自己在考试",
        "用户假装喜欢猫",
        "用户假设明天会下雨",
        "用户认为如果努力就能成功",
        "用户开玩笑时喜欢讲双关",
        "假设检验是统计学方法",
        "若い頃から彼は東京に住んでいる",
        "若无事，用户会早点睡",
        "若有所思是用户现在的状态",
        "用户喜欢角色扮演游戏",
        "用户是《剧本杀》玩家",
        "角色扮演是用户最喜欢的类型",
        "幻想小说是用户喜欢的类型",
        "Imagine Dragons 是用户喜欢的乐队",
        "Imaginary worlds are the user's favorite setting.",
        "Imaginary friends were common in the user's childhood.",
        "They pretend nothing happened.",
        "Hypothetical situations are common in this game.",
        "假如爱有天意是用户最喜欢的电影",
        "假如爱有天意是用户最喜欢的电影之一",
        "如果爱是用户喜欢的歌",
        "幻想乡是用户喜欢的游戏场景",
        "Juego de rol es mi género favorito.",
        "juego de rol favorito: D&D",
        "Imaginación y creatividad son las cualidades que más valora el usuario.",
        "가정에서 요리를 한다",
        "Roleplay is the user's favorite genre.",
        "Role-playing games are the user's favorite genre.",
        "ロールプレイングはユーザーの好きなジャンル",
        "ролевые игры — любимый жанр пользователя",
        "ロールプレイはユーザーの好きなジャンル",
        "역할극은 사용자가 가장 좋아하는 장르",
        "기억에서 사라진 사실",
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


@pytest.mark.unit
@pytest.mark.asyncio
async def test_apersist_keeps_bare_subject_conditional_fact():
    """A real conditional must not be dropped merely because it starts with a bare subject."""
    fs = _make_fact_store()
    fs.asave_facts = AsyncMock(return_value=None)

    text = "用户如果吃花生过敏，需要避免花生"
    with patch.object(fs, "aload_facts", AsyncMock(return_value=[])):
        created = await fs._apersist_new_facts(
            "悠怡",
            [{"text": text, "importance": 9, "entity": "master"}],
        )

    assert [fact["text"] for fact in created] == [text]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_source_accepted_excludes_hypothetical_before_pinned_admission():
    """Pinned admission reads ``source_accepted``, not the persisted facts."""
    fs = _make_fact_store()
    fs.asave_facts = AsyncMock(return_value=None)

    hypothetical = {
        "text": "假设我喜欢猫",
        "importance": 8,
        "entity": "master",
        "pin": True,
    }
    asserted = {"text": "用户喜欢猫", "importance": 8, "entity": "master"}
    accepted: list[dict] = []

    with patch.object(fs, "aload_facts", AsyncMock(return_value=[])):
        created = await fs._apersist_new_facts(
            "悠怡", [hypothetical, asserted], source_accepted=accepted
        )

    assert [fact["text"] for fact in created] == ["用户喜欢猫"]
    assert accepted == [asserted]

    pinned_store = MagicMock()
    pinned_store.aadmit_extracted = AsyncMock()
    fs._pinned_fact_store = pinned_store
    await fs._aadmit_pinned_candidates("悠怡", accepted)

    admitted = pinned_store.aadmit_extracted.await_args.args[1]
    assert [candidate["text"] for candidate in admitted] == ["用户喜欢猫"]


@pytest.mark.unit
@pytest.mark.asyncio
async def test_rejection_debug_log_does_not_include_fact_text(caplog):
    fs = _make_fact_store()
    fs.asave_facts = AsyncMock(return_value=None)

    secret = "假设我的验证码是123456"
    with caplog.at_level(logging.DEBUG):
        with patch.object(fs, "aload_facts", AsyncMock(return_value=[])):
            created = await fs._apersist_new_facts(
                "悠怡",
                [{"text": secret, "importance": 7, "entity": "master"}],
            )

    assert created == []
    assert "123456" not in caplog.text
    assert secret not in caplog.text
