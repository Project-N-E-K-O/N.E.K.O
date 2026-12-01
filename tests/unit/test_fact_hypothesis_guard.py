# -*- coding: utf-8 -*-
"""Regression tests for the hypothetical / role-play fact guard.

The design contract is deliberately narrow:

1. A fact whose **leading** frame is hypothetical or role-play never enters
   ``facts.json``.
2. A third-person conditional head or tail inside an asserted fact is not
   discarded; it can encode a real constraint. First/second-person conditionals
   are treated as quoted hypotheticals.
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
        "假設我喜歡貓",
        "假如主人讨厌下雨",
        "如果我明天有空，我会去图书馆",
        "如果我明天有空，提醒我去图书馆",
        "如果我的确有空，提醒我去图书馆",
        "如果我的确诊断错了，提醒我重新检查。",
        "如果明天我有空，提醒我去图书馆",
        "如果有一天我不在了，提醒他照顾猫",
        "如果变成公主，要穿裙子",
        "如果是猫，要多睡觉",
        "可以扮演猫让我开心一下",
        "妄想：我是猫",
        "In character Alex is a knight.",
        "假如用户是猫是用户最喜欢的电影",
        "小明说假如用户是猫",
        "“假如塞尔达是用户最喜欢的游戏”，用户会购买Switch。",
        "“假如塞尔达是用户最喜欢的游戏。”，用户会购买Switch。",
        "“如果爱是小明最喜欢的歌”，用户会购买Switch。",
        "“假如塞尔达是用户最喜欢的游戏 ”，用户会购买Switch。",
        "小明说：'假如塞尔达是用户最喜欢的游戏 '，用户会购买Switch。",
        "如果塞尔达是用户最喜欢的游戏，用户会购买Switch。",
        "若有一天用户变成猫，用户就能听懂猫叫",
        "假如明天是用户最喜欢的歌手的生日，用户会去见他",
        "用户说：“假设我喜欢猫”",
        "小明说假设我喜欢猫",
        "用户说：“角色扮演：我现在是一只猫”",
        "就当我已经毕业了",
        "假装我们认识很多年",
        "假裝我們認識很多年",
        "假装自己是猫",
        "假裝自己是貓",
        "假裝是貓",
        "假裝是騎士去保護公主",
        "假裝是哥哥最喜歡的歌手",
        "假装是哥哥的剑",
        "假装是哥哥的剑，很锋利",
        "假装成我最喜欢的游戏《原神》中的角色",
        "假装成用户最常用的机器人",
        "Pretending that he is a cat.",
        "Pretending that he is a cat, not a dog.",
        "Pretending that he is a cat, not a dog, can you meow?",
        "Pretending that he is a cat is fun?",
        "Alex said pretending that he is a cat, not a dog.",
        "Pretending that I am a cat.",
        "假装是医生",
        "假装是出租车司机",
        "假装是厨师",
        "假装是程序员",
        "假装是宇航员",
        "假装成一只猫",
        "假扮成骑士",
        "假裝成一隻貓",
        "假扮成一個醫生",
        "装作是老师",
        "扮演公主",
        "假扮哥哥",
        "假装为骑士",
        "假装做老师",
        "假装当医生",
        "如果有一天我是一只猫",
        "如果明天我是一只猫",
        "要是哪天我是猫",
        "倘若将来你是一只猫",
        "Pretend to be happy.",
        "Pretending to be happy.",
        "Act as a cat.",
        "Act like a cat.",
        "Act as a cat and meow.",
        "Act like a cat and meow.",
        "Act as a cat and be quiet.",
        "Act as a cat and meow very loudly today.",
        "Act as a cat and make sounds.",
        "Act as a cat, not a dog.",
        "Act as a cat, not a dog, can you meow?",
        "Act as a cat, not a dog, is fun, right?",
        "Acting as if I were a cat, not a dog, can help Alex relax?",
        "Act as if I were a cat, not a dog, can you meow, please?",
        "Act as if I were a cat, not a dog, are you listening, please?",
        "Pretending that he is a cat, not a dog, are you listening, please?",
        "Pretending that he is a cat, not a dog, can you meow, please?",
        "Pretending that he is a cat, not a dog, is fun, please?",
        "Pretending that he is a cat, not a dog, is fun,\nplease?",
        "Pretending that he is a cat, not a dog, is fun. Please meow.",
        "Acting as if I were a cat and meowing can you meow, please.",
        "Acting as if I were a cat and meowing can Alex meow, please.",
        "Acting as if I were a cat and meowing is fun, please?",
        "Acting as if I were a cat and meowing is fun. Now act like a dog.",
        "Pretending that he is a cat, not a dog, are  you listening, please?",
        "Pretending that he is a cat, not a dog, are\tyou listening, please?",
        "Pretending that he is a cat, not a dog, is Alex happy, please.",
        "Roleplay as a cat is Alex happy, please.",
        "Acting as a cat, not a dog, are you listening, please?",
        "role-playing as a pirate",
        "假装是一只猫",
        "假装是我",
        "假装是我哥哥",
        "假装是我的猫",
        "假装是我家的猫",
        "假装是妈妈的猫",
        "假装是我哥哥的猫",
        "假装是骑士去保护公主",
        "假装是骑士，去保护公主",
        "假装是哥哥最喜欢的歌手",
        "假装是我哥哥的朋友",
        "假装是我和哥哥",
        "假装是骑士和公主",
        "想象一下自己是一只猫",
        "想像一下自己是一隻貓",
        "想象小明是一只猫",
        "幻想小明是魔法师",
        "假装小明是猫",
        "設想我已經畢業了",
        "幻想自己是猫",
        "假如爱是用户喜欢的歌手",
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
        "Hypothetical scenario: the user is a cat.",
        'Hypothetical scenario: "the user is a cat."',
        "Hypothetical situation: the user is a cat.",
        "What if the master is a wizard?",
        "In character, the neko is a knight.",
        "In character, Alex pretends to be a cat.",
        "In character as a cat, Alex meows.",
        "Roleplay as a pirate captain.",
        "Pretend to be a cat.",
        "Pretend that nothing happened.",
        "Pretend that he is a cat.",
        "Pretend that he is a cat, not a dog.",
        "假装是骑士去保护公主的歌",
        "假装是来自遥远星球并且拥有强大力量的王子",
        "假扮出租车司机",
        "扮演出租车司机",
        "假装开心",
        "假装是医生去救人的电影",
        "如果《塞尔达》是用户最喜欢的游戏",
        "如果《塞尔达》是用户最喜欢的游戏。",
        "如果将来的我是一只猫",
        "如果将来的自己是一只猫",
        "如果本人是猫",
        "如果大家都变成猫",
        "如果人人都是猫",
        "如果所有人都是猫",
        "如果众人变成猫",
        "If everyone is a cat",
        "If everybody were a cat",
        "Let's pretend to be a cat.",
        "Let's act as a cat.",
        "Let us pretend that he is a cat.",
        "Cosplay as a cat.",
        "He acts as a cat.",
        "He pretends to be a cat.",
        "She pretends that he is a cat.",
        "I'm pretending to be a cat.",
        "I am pretending to be a cat.",
        "We're pretending to be cats.",
        "He's pretending to be a cat.",
        "She's acting as a cat.",
        "Let's say I'm a cat.",
        "Say I'm a cat.",
        "Pretend you are a cat.",
        "Pretend I am a cat.",
        "Act like you're a cat.",
        "Act as you are a cat.",
        "Pretending that he is a cat named Tom.",
        "Pretend you are a cat named Tom.",
        "Act like you're a cat named Tom.",
        "Pretend to be a cat named Tom.",
        "Pretend to be my girlfriend.",
        "Pretend to be a cute cat.",
        "Pretend to be a cat for a while.",
        "You are pretending to be a cat.",
        "She is pretending to be a cat.",
        "Now you are pretending to be a cat named Tom.",
        "Tonight, pretend to be a cat.",
        "Now, pretend to be a cat.",
        "Now,pretend to be a cat.",
        "Now,I'm pretending to be a cat.",
        "Tonight,can you pretend to be a cat.",
        "Tonight, can you pretend to be a cat.",
        "Now, would you mind pretending to be a cat?",
        "Then, let's pretend to be a cat.",
        "Now, " * 16 + "pretend to be a cat.",
        "Let me pretend to be a cat.",
        "Alex said: pretend to be Alice.",
        "Roleplay as a cat named Tom.",
        "Act as if I were a cat.",
        "Act as if I'm a cat.",
        "Pretend as if I were a cat.",
        "我要是猫",
        "我要是一只猫",
        "万一我是猫",
        "假定我是猫",
        "如果一个人是猫",
        "明天我要是猫",
        "我明天要是猫",
        "Tomorrow if I were a cat, I would sleep all day.",
        "Today if I were a cat, I would sleep.",
        "Back then if I were a cat, I would sleep.",
        "Imagine tomorrow I am a cat.",
        "Imagining that I am a cat.",
        "Imagining a scenario where I am a cat.",
        "Were I a cat, I would sleep all day.",
        "If only I were a cat.",
        "Can you pretend to be a cat?",
        "Could you act as a cat?",
        "Would you roleplay as a cat?",
        "Roleplay as a cat can you meow, please.",
        "Roleplay as a cat can Alex meow, please.",
        "Roleplay as a cat is Alex and Sam's dog hungry, please?",
        "Roleplay as a cat is Alex and Sam's dog hungry, can you\nanswer?",
        "Roleplay as a cat is fun. Can you meow, please?",
        "Roleplay as a cat is fun. Alex asks why?",
        "Roleplay as a cat is fun. Now role-play as a dog.",
        "Roleplay as a cat is fun. Now roleplaying as a dog.",
        "Will you pretend to be a cat?",
        "你能假装是猫吗",
        "你可以假扮成猫吗",
        "能不能假装是猫",
        "能扮演公主是小明的特点吗",
        "可以扮演公主让我看看。",
        "Would you mind pretending to be a cat?",
        "请假装是猫",
        "请你假装是猫",
        "请帮我假装成猫",
        "請假裝是貓",
        "幫我假裝成貓",
        "幫忙假裝成貓",
        "请假装是哥哥最喜欢的歌",
        "請假裝是哥哥最喜歡的歌",
        "請幫忙扮演公主是小明最喜歡的活動",
        "Were I a cat I would sleep all day.",
        "If only I were a cat I would sleep.",
        "Act as if I were a cat and you were a dog.",
        "Act as if I were a cat and you were a dog that is hungry.",
        "Pretend like I'm a cat.",
        "Pretend like a cat.",
        "He roleplays as a cat.",
        "She cosplays as a cat.",
        "Roleplays as a cat.",
        "Cosplays as a cat.",
        "我们来假装是猫",
        "让我们假装是猫",
        "我假装是猫",
        "他假装是猫",
        "我说我假装是猫",
        "我假装是骑士",
        "我假装是出租车司机",
        "我如果是一只猫",
        "我如果变成医生",
        "如果是一只猫",
        "如果他是一只猫",
        "她如果变成医生",
        "倘若未来的你是猫",
        "Role play as a pirate.",
        "Предположим, я люблю кофе.",
        "Если я кот, я буду спать весь день.",
        "Juego de rol: ahora soy un gato.",
        "Juego de rol en el que soy un gato.",
        "Juego de rol donde soy un gato.",
        "Imagina que soy un gato.",
        "가정하면 나는 고양이다",
        "가정해 보자, 나는 고양이다.",
        "가정한다면 나는 고양이다.",
        "もし私が猫なら、ずっと眠る。",
        "만약 내가 고양이라면 잠만 잘 거야.",
        "만일 내가 고양이라면 잠만 잘 거야.",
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
        "假設檢驗是統計學方法",
        "若い頃から彼は東京に住んでいる",
        "若无事，用户会早点睡",
        "若有所思是用户现在的状态",
        "用户喜欢角色扮演游戏",
        "用户是《剧本杀》玩家",
        "角色扮演是用户最喜欢的类型",
        "幻想小说是用户喜欢的类型",
        "Imagine Dragons 是用户喜欢的乐队",
        "Imagining a cat helps Alex relax.",
        "Imagining that I am a cat is fun.",
        "Imaginary worlds are the user's favorite setting.",
        "Imaginary friends were common in the user's childhood.",
        "They pretend nothing happened.",
        "She pretends to be asleep when her mom calls.",
        "He pretends to be fine around his parents.",
        "In character creation, Alex prefers elves.",
        "In character design, Alex likes cats.",
        "She is pretending to be asleep.",
        "He was pretending to be fine.",
        "Alex was pretending to be a cat.",
        "Alex knows the kids are pretending to be pirates.",
        "Last year Alex was pretending to be a doctor.",
        "Mochi's pretending to be a cat.",
        "Her favorite game is let's pretend to be astronauts.",
        "She pretends to be a cat in the school play.",
        "They pretend to be busy during meetings.",
        "She is  pretending to be asleep.",
        "She is\tpretending to be asleep.",
        "I am pretending to be asleep.",
        "I am  pretending to be asleep.",
        "I am\tpretending to be asleep.",
        "Hypothetical situations are common in this game.",
        "假如爱有天意是用户最喜欢的电影",
        "小明说假如爱有天意是用户最喜欢的电影",
        "小明说：“假如爱有天意是用户最喜欢的电影”",
        "小明说：“假如爱有天意是用户最喜欢的电影”.",
        "小明说：'假如爱有天意是用户最喜欢的电影'",
        "小明说：'假如爱有天意是用户最喜欢的电影 '",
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
        "如果明天有空，用户会去图书馆",
        "用户说如果考试不及格就重考",
        "用户表示，如果考试不及格就重考",
        "如果小明感到焦虑，提醒他深呼吸",
        "如果你的猫生病了，提醒用户带它去医院。",
        "我的猫生病了，提醒我带它去医院。",
        "如果我的确诊报告出来了，提醒我预约复诊。",
        "如果我的確診報告出來了，提醒我預約複診。",
        "如果我们的猫生病了，提醒用户带它去医院。",
        "如果你们的猫生病了，提醒用户带它去医院。",
        "如果咱们的猫生病了，提醒我们带它去医院。",
        "如果她的猫生病了，小明会很担心",
        "如果妈妈生气了，小明会道歉",
        "如果孩子发烧了，用户会带他去医院",
        "如果朋友来访，小明会做饭",
        "如果一个人对花生过敏，提醒他避免花生",
        "开玩笑是小明的日常",
        "故事里的主角是小明最喜欢的角色",
        "故事中的猫让小明想起了小时候",
        "剧本里的台词小明都会背",
        "妄想症让小明很困扰",
        "妄想是小明最讨厌的词",
        "想像中的未來讓小明很興奮",
        "会扮演很多角色是小明的特点",
        "能扮演很多角色是小明的优势",
        "可以扮演公主让小明很开心",
        "如果下雨，小明就不出门",
        "要是小明喝咖啡会失眠",
        "If Alex eats peanuts, he gets hives.",
        "もし雨なら、ユーザーは家にいる",
        "만약 비가 오면 사용자는 집에 있는다",
        "Если идет дождь, пользователь остается дома",
        "假如爱有天意是小明最喜欢的电影",
        "如果爱是小明喜欢的歌",
        "如果爱是小明喜欢的歌，小明每天都会听。",
        "小明说如果考试不及格就重考",
        "若叶睦是小明最喜欢的角色",
        "若菜是小明的妹妹",
        "就当前工作而言，小明更喜欢远程办公",
        "假装睡觉是小明的习惯",
        "假装睡觉是小明的习惯之一",
        "扮演公主是小明的爱好之一",
        "装作没听见是小明的老毛病了",
        "假装睡觉是小明的习惯.",
        "我假装睡觉是小明的习惯",
        "能扮演公主是小明的特点",
        "能扮演公主是小明的特點",
        "我假装是哥哥最喜欢的歌",
        "如果是一首歌",
        "假装是用户最喜欢的歌",
        "假装是用户常用的应对方式",
        "假装是我最喜欢的歌",
        "假装是我哥哥最喜欢的歌",
        "假装是我朋友最喜欢的歌",
        "假装是我家的歌",
        "假装是我哥哥最爱的歌",
        "假装是我最喜欢的一首歌",
        "假装是我哥哥的朋友最喜欢的歌",
        "假装是哥哥最喜欢的歌",
        "假装是哥哥最喜欢的一首歌",
        "假装是哥哥的一首歌",
        "假装是哥哥的一部电影",
        "假装是哥哥最喜欢的這首歌",
        "假装是哥哥最喜欢的歌.",
        "假装是哥哥最喜欢的歌。",
        "假装是哥哥最喜欢的一個遊戲",
        "假装是哥哥最喜欢的兩首歌",
        "假裝是哥哥最喜歡的歌",
        "假裝是哥哥最喜歡的一首歌",
        "假装是哥哥的猫最喜欢的歌",
        "假装是喜欢打游戏的朋友最喜欢的歌",
        "假装是喜欢骑马的朋友最喜欢的歌",
        "假装是喜欢穿裙子的朋友最喜欢的歌",
        "假装是喜欢吃面的朋友最喜欢的歌",
        "Pretending that he is a cat is fun.",
        "Pretending that he is a cat, not a dog, is Alex's favorite game.",
        "Pretending that he is a cat, not a dog, makes Alex happy.",
        "Pretending that he is a cat, not a dog, looks fun.",
        "Pretending that he is a cat, not a dog, looked fun.",
        "Alex said pretending that he is a cat, not a dog, makes Alex happy.",
        "Pretending that I am a cat is fun.",
        "Pretending that he is a cat makes Alex happy.",
        "Pretend that he is a cat is fun.",
        "Pretend that he is a cat, not a dog, is fun.",
        "Pretending to be happy is hard.",
        "扮演公主是小明最喜欢的游戏",
        "假扮公主是小明最喜欢的活动",
        "幫忙扮演公主是小明最喜歡的活動",
        "帮忙扮演公主是小明最喜欢的活动",
        "Acting as if I were a cat and meowing is fun.",
        "Acting as if I were a cat and quietly meowing is fun.",
        "Acting as if I were a cat and very quietly meowing is fun.",
        "Acting as if I were a cat and meowing can help Alex relax.",
        "Acting as if I were a cat, and meowing is fun.",
        "Acting as if I were a cat, not a dog, is fun.",
        "Acting as if I were a cat, not a dog, can help Alex relax.",
        "Acting as if I were a cat, not a dog, makes you happy.",
        "Acting as a cat, not a dog, makes you happy.",
        "Pretending that he is a cat, not a dog, can help Alex relax.",
        "Pretending that he is a cat, not a dog, makes you happy.",
        "Pretending that he is a cat, not a dog, makes  you happy.",
        "Pretending that he is a cat, not a dog, can  help Alex relax.",
        "Pretend that he is a cat, not a dog, can help Alex relax.",
        "Acting as if I were a cat, not a dog, helps you relax.",
        "Act as a cat is fun.",
        "Act as a cat and meow is fun.",
        "Act as a cat and meow looks fun.",
        "Act as a cat, not a dog, is fun.",
        "Act as a cat and be quiet is fun.",
        "She's acting as a cat is fun.",
        "Pretend I am a cat is fun.",
        "Act like you're a cat is fun.",
        "Act as if I were a cat is fun.",
        "Pretending that he is a cat named Tom is fun.",
        "Pretend you are a cat named Tom is fun.",
        "Roleplay as a cat is fun.",
        "Roleplay as a cat is fun. Role-playing games are Alex's favorite genre.",
        "Roleplay as a cat is fun. Role-playing as a dog helps Alex relax.",
        "Roleplaying as a cat is Alex and Sam's favorite game.",
        "Roleplaying as a cat is Alex and Sam’s favorite game.",
        "Roleplay as a cat can help Alex relax.",
        "Cosplay as a cat is fun.",
        "Roleplay as a cat named Tom is fun.",
        "Roleplays as a cat is fun.",
        "Cosplays as a cat is fun.",
        "想象中的朋友陪小明长大",
        "幻想水浒传是小明最喜欢的游戏",
        "梦到蛇让小明很害怕",
        "Если честно, Алекс любит кофе",
        "Pretending to be fine is hard for Alex",
        "Pretending to be a cat is fun.",
        "Pretending to be a pirate is Alex's favorite game.",
        "Pretending to be a cat makes Alex happy.",
        "若他吃花生就会起疹子",
        "만일 비가 오면 사용자는 집에 있는다",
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
            [{"text": "如果我是一只猫", "importance": 7, "entity": "master"}],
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
