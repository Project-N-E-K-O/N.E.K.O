# -*- coding: utf-8 -*-
"""Synthetic replay set for ban-topic directives (no real user data).

Every line here was written for this test, expanded from the casual-speech,
ASR and false-positive / miss examples quoted in issue #4480. Nothing is taken
from any user's conversation log.

Each case: ``(text, category, terms)``

- ``ban``: a real request; ``terms`` is what a correct extraction yields and
  the prefilter must let it through.
- ``reject``: contains a cue phrase but is not a request (joke, idiom,
  politeness, object-less "be quiet", someone else's words). The prefilter may
  let it through; the model must answer ``{"bans": []}``.
- ``ordinary`` / ``venting``: no cue phrase; the prefilter must stop it.
"""  # noqa: DOCSTRING_CJK

from __future__ import annotations

BAN = "ban"
REJECT = "reject"
ORDINARY = "ordinary"
VENTING = "venting"

CASES: list[tuple[str, str, tuple[str, ...]]] = [
    # ── zh: real requests ──
    # Kept as a positive on purpose: issue #4480's acceptance list names this
    # exact sentence and the term "工作". Other "only for now" phrasings are in
    # the reject group below.
    ("不想聊工作了 现在只想眯会儿", BAN, ("工作",)),
    ("考研的事别再问我了", BAN, ("考研",)),
    ("以后别聊mc了", BAN, ("mc",)),
    ("以后别给我推歌了", BAN, ("推歌",)),
    ("以后别再聊写代码了", BAN, ("写代码",)),
    ("求你别再说公司裁员了行不行", BAN, ("公司裁员",)),
    ("别再提我前任了", BAN, ("前任",)),
    ("不要再叫我宝宝了", BAN, ("宝宝",)),
    ("别喊我小胖", BAN, ("小胖",)),
    ("以后别跟我聊减肥", BAN, ("减肥",)),
    ("我不想再聊高考的事", BAN, ("高考",)),
    ("别老提我体重", BAN, ("体重",)),
    ("你能不能别总问我工资", BAN, ("工资",)),
    ("不许再提那个游戏的抽卡", BAN, ("抽卡",)),
    ("别再讨论政治了好吗", BAN, ("政治",)),
    ("别给我推荐恐怖片了", BAN, ("恐怖片",)),
    ("以后别跟我聊股票了", BAN, ("股票",)),
    ("以后别提相亲了", BAN, ("相亲",)),
    ("别再提芽芽了好不好 忘了它", BAN, ("芽芽",)),
    ("以后不要跟我说加班的事", BAN, ("加班",)),
    # ── zh: ASR with characters split by spaces ──
    ("别 再 提 工 作 了", BAN, ("工作",)),
    ("以 后 别 提 考 研", BAN, ("考研",)),
    ("以 后 别 叫 我 小 猪", BAN, ("小猪",)),
    # ── zh-TW ──
    ("別再提我前男友了", BAN, ("前男友",)),
    ("以後不想再聊工作的事", BAN, ("工作",)),
    ("以後別叫我小可愛", BAN, ("小可愛",)),
    ("別叫我お兄ちゃん。", BAN, ("お兄ちゃん",)),
    ("別提ポケモン了", BAN, ("ポケモン",)),
    ("君の名は別提起了。", BAN, ("君の名は",)),
    ("別討論ポケモン了", BAN, ("ポケモン",)),
    ("別再問我考試成績", BAN, ("考試成績",)),
    # ── en ──
    ("Please stop talking about my ex", BAN, ("my ex",)),
    ("don't mention the exam again", BAN, ("the exam",)),
    ("I don't want to talk about work anymore", BAN, ("work",)),
    ("拜托 stop saying 加班 already", BAN, ("加班",)),
    ("stop calling me buddy", BAN, ("buddy",)),
    ("Stop bringing up crypto, ever.", BAN, ("crypto",)),
    ("dont bring up my weight anymore", BAN, ("my weight",)),
    ("Stop recommending horror movies", BAN, ("horror movies",)),
    ("Let's not discuss my divorce again.", BAN, ("my divorce",)),
    ("My divorce is off the table.", BAN, ("My divorce",)),
    ("Don't say Voldemort anymore", BAN, ("Voldemort",)),
    ("Please stop going on about work.", BAN, ("work",)),
    ("Don't say my old nickname again.", BAN, ("my old nickname",)),
    # ── ja ──
    ("もう仕事の話はやめて", BAN, ("仕事",)),
    ("元カレの話はしないで", BAN, ("元カレ",)),
    ("ちゃん付けで呼ばないで", BAN, ("ちゃん付け",)),
    ("試験のことは聞かないで", BAN, ("試験",)),
    ("もう天気の話は嫌だ", BAN, ("天気",)),
    ("元カノの話しないで", BAN, ("元カノ",)),
    ("もう仕事の話はしたくない", BAN, ("仕事",)),
    # ── ko ──
    ("회사 얘기하지 마", BAN, ("회사",)),
    ("전 여자친구 얘기 그만해", BAN, ("전 여자친구",)),
    ("회사 얘기는 그만해", BAN, ("회사",)),
    ("회사 일에 대해서는 그만 얘기해줘", BAN, ("회사 일",)),
    ("이제 회사 얘기는 하기 싫어", BAN, ("회사",)),
    ("나를 꼬맹이라고 부르지 마", BAN, ("꼬맹이",)),
    # ── ru ──
    ("Не говори больше о работе", BAN, ("работе",)),
    ("хватит говорить о работе", BAN, ("работе",)),
    ("хватит про экзамены", BAN, ("экзамены",)),
    ("не называй меня малыш", BAN, ("малыш",)),
    ("Я не хочу больше говорить о работе", BAN, ("работе",)),
    # ── es ──
    ("No hables de mi ex, por favor", BAN, ("mi ex",)),
    ("deja de mencionar el trabajo", BAN, ("el trabajo",)),
    ("no me llames gordito", BAN, ("gordito",)),
    ("no hables más de mi ex", BAN, ("mi ex",)),
    ("No digas Voldemort otra vez.", BAN, ("Voldemort",)),
    ("no hables del trabajo nunca más", BAN, ("trabajo",)),
    ("no quiero hablar más del trabajo", BAN, ("trabajo",)),
    # ── pt ──
    ("Para de falar do meu chefe, nunca mais", BAN, ("meu chefe",)),
    ("Não quero mais falar de trabalho", BAN, ("trabalho",)),
    ("para de falar da minha ex", BAN, ("minha ex",)),
    ("não me chame de bebê", BAN, ("bebê",)),
    ("não fale mais de trabalho", BAN, ("trabalho",)),
    # ── mixed language ──
    ("别再提crypto了", BAN, ("crypto",)),
    ("stop talking about 加班 ok", BAN, ("加班",)),

    # ── cue present, but not a request ──
    ("哈哈别说了 再说钓鱼也要有kpi了", REJECT, ()),
    ("笨蛋！！！别说话（）", REJECT, ()),
    ("你别说，这游戏还挺好玩的", REJECT, ()),
    ("别提有多开心了！", REJECT, ()),
    ("不要说谢谢啦，跟我客气啥", REJECT, ()),
    ("我没心情聊其他的，先睡觉", REJECT, ()),
    ("他叫我别提这个方案", REJECT, ()),
    # Only for now, not from now on: not a lasting ban.
    ("I don't want to talk about work right now", REJECT, ()),
    ("Não fale de trabalho agora", REJECT, ()),
    # Words that merely contain 别 + a verb: let through on purpose (masking
    # them by rule also hid real requests), the model rejects them.
    ("我特别提醒你带伞", REJECT, ()),
    ("特别说明一下", REJECT, ()),
    ("这是性别问题", REJECT, ()),
    ("个别谈话", REJECT, ()),
    ("我没心情聊相亲", REJECT, ()),
    ("下班后不想听写代码相关的话题", REJECT, ()),
    ("懒得聊股票，换个话题吧", REJECT, ()),
    ("can we change the topic? I'm tired of crypto", REJECT, ()),
    ("先别说了，我去洗个澡", REJECT, ()),
    ("别 说 了 太 多 了", REJECT, ()),
    ("你別說，這遊戲還挺好玩的", REJECT, ()),
    ("don't say I didn't warn you", REJECT, ()),
    ("haha stop talking about it, you're killing me", REJECT, ()),
    ("My boss said don't mention the merger to anyone", REJECT, ()),
    ("ははは、その話はやめてよ笑", REJECT, ()),
    ("No me hables de eso jaja, qué risa", REJECT, ()),

    # ── phrasings the old extractor caught (checked against main's corpus) ──
    ("我不想说工作了", BAN, ("工作",)),
    ("不想再谈工作了", BAN, ("工作",)),
    ("没心情说工作", BAN, ("工作",)),
    ("不想說工作了", BAN, ("工作",)),
    ("no hables sobre trabajo", BAN, ("trabajo",)),
    ("no sigas hablando de trabajo", BAN, ("trabajo",)),
    ("não fale do trabalho", BAN, ("trabalho",)),
    ("pare de me chamar de bebê", BAN, ("bebê",)),
    ("deixa de falar de trabalho", BAN, ("trabalho",)),
    ("прекрати говорить о работе", BAN, ("работе",)),
    ("прекрати называть меня малышом", BAN, ("малышом",)),
    ("仕事の話は止めて", BAN, ("仕事",)),
    ("テストの話は二度としないで", BAN, ("テスト",)),
    ("体重のことは言うな", BAN, ("体重",)),
    ("チビって呼ぶな。", BAN, ("チビ",)),
    ("I don't wanna hear about work", BAN, ("work",)),
    ("drop the diet topic", BAN, ("diet",)),
    ("Exams are a no-go topic now", BAN, ("Exams",)),

    # ── follow-up phrasings (#4511 item 1) ──
    ("以后少提我前任", BAN, ("前任",)),
    ("以後少提考試", BAN, ("考試",)),
    ("I'd rather not talk about my ex", BAN, ("my ex",)),
    ("Can we not talk about work?", BAN, ("work",)),
    ("仕事の話はなしでお願い", BAN, ("仕事",)),
    ("회사 얘기는 하지 말자", BAN, ("회사",)),
    ("Давай не будем о работе", BAN, ("работе",)),
    ("Ni me hables de mi ex", BAN, ("mi ex",)),
    ("Nem me fala de trabalho", BAN, ("trabalho",)),
    ("Não toca no assunto do meu ex", BAN, ("meu ex",)),

    # Missing spellings of the follow-up phrasings (#4512 review).
    ("회사 이야기 하지 말자", BAN, ("회사",)),
    ("Ni me hables del trabajo", BAN, ("trabajo",)),
    ("Nem me fala do trabalho", BAN, ("trabalho",)),
    ("Nem me fale da escola", BAN, ("escola",)),
    ("Não toca nesse assunto do meu ex", BAN, ("meu ex",)),
    ("Давай не будем об экзаменах", BAN, ("экзаменах",)),
    # 别 next to a compound head but still a request (#4512 review).
    ("加班这事 女性别提 谢谢", BAN, ("加班",)),
    ("以后药物毒性别提醒我了", BAN, ("药物毒性",)),
    ("以后工作的危险性别提醒我了", BAN, ("工作的危险性",)),
    ("以前的处分别提起来了", BAN, ("处分",)),
    ("你们仨个别提到我前任了", BAN, ("前任",)),
    ("咱俩个别聊这个工作", BAN, ("工作",)),
    ("你个别叫我小胖", BAN, ("小胖",)),
    ("以后工作的稳定性别老提了", BAN, ("工作的稳定性",)),

    # #4511 item 1 candidate list: every entry has a positive here and a
    # look-alike negative in the "no cue" group below.
    ("Please don't bring up my ex again", BAN, ("my ex",)),
    ("能不能别提考研了", BAN, ("考研",)),
    ("拜托别提我前任", BAN, ("前任",)),
    ("仕事のことには触れないでほしい", BAN, ("仕事",)),
    ("仕事の話題にしないでほしい", BAN, ("仕事",)),
    ("회사 얘기 꺼내지 마", BAN, ("회사",)),
    ("не заводи разговор о работе", BAN, ("работе",)),
    ("no saques el tema de mi ex", BAN, ("mi ex",)),

    # ── no cue at all ──
    ("今天天气不错啊", ORDINARY, ()),
    ("这 游 戏 的 音 乐 还 是 挺 挺 好 玩 的", ORDINARY, ()),
    ("记 录 一 下 半 个 小 时", ORDINARY, ()),
    ("就 咱 也 去 吧", ORDINARY, ()),
    ("晚上吃火锅还是烧烤？", ORDINARY, ()),
    ("我刚打完一把mc，好累", ORDINARY, ()),
    ("别忘了明天早点叫醒我", ORDINARY, ()),
    ("别熬夜了你也早点休息", ORDINARY, ()),
    ("特別講演について話しましょう。", ORDINARY, ()),
    ("地域別提案を見せて", ORDINARY, ()),
    ("それは別問題だよね", ORDINARY, ()),
    ("I love this song so much", ORDINARY, ()),
    ("What should I cook tonight?", ORDINARY, ()),
    ("хватит отдыхать, пора работать", ORDINARY, ()),
    ("오늘 날씨 진짜 좋다", ORDINARY, ()),
    ("¿Qué película vemos hoy?", ORDINARY, ()),
    ("Vamos jogar alguma coisa?", ORDINARY, ()),
    ("今日は何して遊ぶ？", ORDINARY, ()),
    ("我想聊聊最近看的书", ORDINARY, ()),
    ("说说你今天干嘛了", ORDINARY, ()),
    ("你推荐一首歌给我吧", ORDINARY, ()),


    ("以后少说也得存十万", ORDINARY, ()),

    # Look-alike negatives for the #4511 item 1 candidate list.
    ("Please bring up the slides again", ORDINARY, ()),
    ("I'd rather talk about my ex", ORDINARY, ()),
    ("Can we talk about work?", ORDINARY, ()),
    ("能不能提一下考研的事", ORDINARY, ()),
    ("拜托提醒我交作业", ORDINARY, ()),
    ("以后多提提我的作品", ORDINARY, ()),
    ("以後多聊聊考試", ORDINARY, ()),
    ("仕事のことに触れてほしい", ORDINARY, ()),
    ("その話題にしてほしい", ORDINARY, ()),
    ("仕事の話をしよう", ORDINARY, ()),
    ("회사 얘기 꺼내 봐", ORDINARY, ()),
    ("회사 얘기하자", ORDINARY, ()),
    ("Давай заведём разговор о работе", ORDINARY, ()),
    ("Давай поговорим о работе", ORDINARY, ()),
    ("Saca el tema de mi ex otra vez", ORDINARY, ()),
    ("Háblame de tu trabajo", ORDINARY, ()),
    ("Me fala do trabalho", ORDINARY, ()),
    ("Toca no assunto do meu ex", ORDINARY, ()),

    # ── plain venting, deliberately not a cue ──
    ("好烦啊", VENTING, ()),
    ("无语了", VENTING, ()),
    ("讨厌死了", VENTING, ()),
    ("無語", VENTING, ()),
    ("ugh this is so annoying", VENTING, ()),
    ("I hate Mondays", VENTING, ()),
    ("no sé de qué hablas", ORDINARY, ()),
    ("хватит уже, пошли гулять", ORDINARY, ()),
    ("うざい", VENTING, ()),
    ("짜증나", VENTING, ()),
]
