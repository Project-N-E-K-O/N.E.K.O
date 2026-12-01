# -*- coding: utf-8 -*-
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

"""Deterministic guard for hypothetical and role-play fact candidates.

The extraction prompt asks the model to ignore made-up content, but a model
can still turn a hypothetical line or a role-play line into a normal fact.
Facts feed reflections and the persona, so a leaked hypothetical is not just
noise: it becomes a durable claim about the user or the character.

This module is the last write-side line of defence. It rejects explicit
sentence-initial hypothetical or role-play frames, and quoted first/second
person conditionals. A third-person conditional is treated as a real
constraint or habit: extracted facts use the master's name, not the speaker's
pronoun, and the prompt owns the remaining semantic judgment.
"""

from __future__ import annotations

import re

__all__ = ["is_hypothetical_statement"]

# A master name can be any short noun-like span before a reporting verb.
# Keeping it generic matters because facts use the real name, not "用户".
_CJK_NAME = r"[^，。；;：:,\s]{1,16}?"
_CJK_REPORTING = r"(?:说|表示|提到|称|问)"
_CJK_TIMEWORD = r"(?:明天|今天|昨天|后天|後天|今晚|现在|現在|以后|以後|将来|將來|未来|未來|刚才|剛才|那天|某天|下次|这次|這次)"
_CJK_MODAL = r"(?:能不能|能否|可不可以|可以|能|会|會)"
_CJK_PREFIX = (
    rf"^(?:(?:(?:请|請)(?:帮我|幫我|帮忙|幫忙|你|您)?|帮我|幫我|帮忙|幫忙)\s*)?"
    rf"(?:(?:{_CJK_MODAL})\s*)?"
    rf"(?:(?:{_CJK_TIMEWORD})\s*[，,]?\s*)?"
    rf"(?:(?:让|讓)?(?:我们|我們|咱们|咱們)(?:来|來)?|(?:让|讓)我)?\s*"
    rf"(?:(?:{_CJK_NAME})\s*{_CJK_REPORTING}\s*[：:，,]?\s*[“\"'「『]?\s*)?"
    rf"(?:(?:我们|我們|你们|你們|他们|他們|她们|她們|我|你|您|他|她|它)\s*(?:{_CJK_TIMEWORD})?\s*(?:{_CJK_MODAL})?\s*)?"
)
_CJK_WORK_TYPES = (
    r"(?:电影|電影|歌曲|书|書|小说|小說|作品|剧|劇|动漫|動漫|游戏|遊戲|动画|動畫|歌)"
)
_CJK_WORK_QUANTIFIER = (
    r"(?:(?:[一二三四五六七八九十百千万0-9两兩]+|[这這那])(?:[首部本张張个個支篇])?)?"
)
_CJK_PREFERENCE_TAIL = (
    rf"(?:是|为)(?:[^，。；;：:,\s]{{1,12}})?(?:最)?(?:喜欢|爱看|爱听|爱玩)的"
    rf"{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
)

# Explicit hypothetical / role-play cues.  These are rejected regardless of
# whether the sentence uses the master's real name; the reporting-verb prefix
# only handles the quoted form ("小明说假设……").
_CJK_GIVEN_NAME = (
    r"(?:小|阿|老)"
    r"(?:明|华|红|刚|丽|芳|伟|杰|军|磊|洋|勇|艳|娜|敏|静|婷|俊|浩|宇|轩|"
    r"涵|怡|欣|悦|晨|阳|雪|琳|凯|文|斌|鑫|龙)"
)
_CJK_IMAGINE_SUBJECT = (
    rf"(?:一下|自己|[我你他她它]|我们|你们|他们|这|那|{_CJK_GIVEN_NAME}|"
    r"[A-Za-z][A-Za-z0-9_'-]{0,15})"
)
_CJK_ROLE_NOUN = (
    r"(?:哥哥|姐姐|弟弟|妹妹|爸爸|妈妈|媽媽|父亲|父親|母亲|母親|主人|朋友|"
    r"老师|老師|学生|學生|猫|貓|狗|狼|狐狸|兔子|骑士|騎士|公主|王子|"
    r"机器人|機器人|怪物|吸血鬼|魔法师|魔法師|精灵|精靈|医生|醫生|护士|護士|"
    r"警察|律师|律師|工程师|工程師|科学家|科學家|演员|演員|歌手|明星|偶像|"
    r"海盗|海盜|国王|國王|女王|皇帝|将军|將軍|士兵|猎人|獵人|刺客|"
    r"巫师|巫師|法师|法師|龙|龍|怪兽|怪獸|外星人|天使|恶魔|惡魔|"
    r"幽灵|幽靈|僵尸|殭屍|妖怪|小丑|神仙|宠物|寵物|同学|同學|同事|"
    r"室友|邻居|鄰居|孩子|宝宝|寶寶|男孩|女孩|男人|女人|老板|老闆)"
)
_CJK_ROLE_CONNECTOR = r"(?:的|和|与|與|、|,|，|或|或者|跟|及)"
_CJK_ROLE_PREFERENCE = (
    rf"(?:最)?(?:喜欢|喜歡|爱看|愛看|爱听|愛聽|爱玩|愛玩|爱|愛)的{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
    rf"(?=$|[^\u4e00-\u9fff]|[，。；;！？!?.])"
)
# A complete work assertion must end here or at punctuation.  A following
# title delimiter such as ``《原神》中的角色`` is a role-target continuation,
# not proof that the whole sentence is a preference.
_CJK_ROLE_PREFERENCE_FULL = (
    rf"(?:最)?(?:喜欢|喜歡|爱看|愛看|爱听|愛聽|爱玩|愛玩|爱|愛)的{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
    rf"(?=$|[，。；;！？!?.])"
)
_CJK_ROLE_CHAIN = rf"(?:{_CJK_ROLE_CONNECTOR}{_CJK_ROLE_NOUN})*"
_CJK_ACTION_HINT = (
    r"(?:去|保护|救|打|杀|追|帮|找|陪|带|骑|穿|戴|吃|喝|"
    r"成为|战斗|冒险|上班|上学)"
)
# A role target ends at a boundary, continues with an action, or takes a
# non-work noun after 的 (哥哥的剑).  A work preference after 的 is the
# ordinary-assertion exception and is handled by _CJK_ROLE_PREFERENCE.
_CJK_ROLE_TAIL = (
    rf"(?:"
    rf"(?=$|[^\u4e00-\u9fff]|[，。；;！？!?])"
    rf"|(?!{_CJK_ROLE_CONNECTOR})(?!{_CJK_ROLE_PREFERENCE})"
    rf"|的(?!{_CJK_ROLE_PREFERENCE})(?!{_CJK_ROLE_NOUN})"
    rf")"
)
_CJK_ROLE_TARGET = (
    rf"(?:一[只隻个個名位条條头頭]|"
    rf"[我你他她它](?:"
    rf"(?:家)?(?:的)?{_CJK_ROLE_NOUN}{_CJK_ROLE_CHAIN}{_CJK_ROLE_TAIL}"
    rf"|(?:{_CJK_ROLE_CONNECTOR}{_CJK_ROLE_NOUN})+{_CJK_ROLE_TAIL}"
    rf"|(?=$|[^\u4e00-\u9fff])"
    rf")"
    rf"|{_CJK_ROLE_NOUN}{_CJK_ROLE_CHAIN}{_CJK_ROLE_TAIL})"
)
_CJK_BARE_ROLE = rf"是{_CJK_ROLE_TARGET}"
_CJK_HYPOTHESIS_RE = re.compile(
    rf"{_CJK_PREFIX}"
    r"(?:"
    r"假设(?!检验|测试)"
    r"|假設(?!檢驗|測試)"
    r"|假如|假使"
    r"|就当(?!前|时|地|天|下)"
    rf"|假装(?=(?:{_CJK_BARE_ROLE}|{_CJK_IMAGINE_SUBJECT}))"
    rf"|假裝(?=(?:{_CJK_BARE_ROLE}|{_CJK_IMAGINE_SUBJECT}))"
    rf"|设想(?={_CJK_IMAGINE_SUBJECT})"
    rf"|設想(?={_CJK_IMAGINE_SUBJECT})"
    rf"|想象(?={_CJK_IMAGINE_SUBJECT})"
    rf"|想像(?={_CJK_IMAGINE_SUBJECT})"
    rf"|幻想(?={_CJK_IMAGINE_SUBJECT})"
    r")"
)

_CJK_ROLEPLAY_VERB_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"(?:是|成|为|為|做|当|當)?{_CJK_ROLE_TARGET}"
)
_CJK_ROLEPLAY_ANY_RE = re.compile(
    rf"{_CJK_PREFIX}(?:"
    rf"(?:假装|假裝|装作|裝作|装扮|裝扮)(?:是|成|为|為|做|当|當)"
    rf"|假扮(?:是|成|为|為)"
    rf")[^\s，。；;！？]{{1,40}}(?=$|[，。；;！？])"
)
_CJK_POLITE_ROLEPLAY_RE = re.compile(
    r"^(?:(?:请|請)(?:帮我|幫我|帮忙|幫忙)?|帮我|幫我|帮忙|幫忙|能不能|能否|可不可以|可以|能|会|會)\s*"
    r"(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
)
_CJK_FAKE_KEEP_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"(?:是|成|为|為|做|当|當)?"
    rf"[^，。；;！？]{{0,16}}?(?:"
    rf"{_CJK_ROLE_PREFERENCE_FULL}"
    rf"|(?:最)?常用[^，。；;！？]{{0,16}}?(?:方式|方法|手段|做法|策略|办法|辦法|习惯|習慣|口头禅|口頭禪|说法|說法|表达|表達|句式|措辞|措辭|技巧|流程|规则|規則)"
    rf"|(?:我|你|他|她|它)(?:家)?的{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
    rf"(?=$|[，。；;！？!?.])"
    rf"|[^，。；;！？]{{0,16}}?的{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
    rf"(?=$|[，。；;！？!?.])"
    rf")"
)
# A role noun followed by a real action and then a work noun is still a
# role-play frame ("pretend to be a knight protecting the princess's song").
# Anchoring the action to the role noun avoids treating hobbies inside a
# possessive ("a friend who likes playing games") as role actions.
_CJK_ROLE_ACTION_WORK_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"(?:是|成|为|為|做|当|當)?{_CJK_ROLE_TARGET}"
    rf"{_CJK_ACTION_HINT}[^，。；;！？]{{0,20}}?"
    rf"的{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?"
)
# Some role-play verbs take a bare target without 是/成/为 (假扮出租车司机,
# 扮演出租车司机).  Keep the explicit work-preference exceptions above, but
# reject any remaining short target after one of these verbs.
_CJK_ROLEPLAY_BARE_TARGET_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"[^，。；;！？\s]{{1,20}}(?=$|[，。；;！？])"
)

# "扮演公主是小明最喜欢的游戏" is a complete assertion about an activity,
# not an instruction; keep it while still rejecting bare "扮演公主".
_CJK_ROLEPLAY_ACTIVITY_KEEP_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"(?:是|成|为|為|做|当|當)?{_CJK_ROLE_TARGET}"
    rf"是[^，。；;！？]{{0,16}}?(?:游戏|遊戲|活动|活動|节目|節目|比赛|比賽|电影|電影|项目|項目|任务|任務|表演|作品)"
)
# "假装睡觉是小明的习惯" is a complete assertion about a habit, not a
# role-play instruction; keep it even though the target is not a role noun.
_CJK_ROLEPLAY_HABIT_KEEP_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假装|假裝|假扮|装作|裝作|扮演|扮成|装扮|裝扮)"
    rf"(?:是|成|为|為|做|当|當)?[^，。；;！？]{{0,20}}?是[^，。；;！？]{{0,16}}?"
    r"(?:习惯|習慣|日常|爱好|愛好|兴趣|興趣|癖好|毛病|特点|特點|风格|風格)"
    r"(?:之一|了)?(?=$|[，。；;！？.,!?])"
)
# "能扮演很多角色是小明的优势" is an ability assertion, not a polite request.
# Only keep it when the modal role-play phrase is followed by a statement
# predicate; bare "能扮演公主" remains a request.
_CJK_ABILITY_ROLEPLAY_KEEP_RE = re.compile(
    rf"^(?:能|会|會|可以)\s*(?:扮演|假扮|装扮|裝扮|扮成)[^，。；;！？]{{1,40}}?(?:"
    r"是[^，。；;！？]{0,20}?(?:优势|優勢|特点|特點|能力|本事|本领|本領|特长|特長|天赋|天賦)"
    r"|(?:让|讓|使)\s*(?!(?:我|你|您|俺|咱|我们|我們|你们|你們|咱们|咱們))"
    r"[^，。；;！？]{0,12}?(?:开心|開心|高兴|高興|快乐|快樂|难过|難過|感动|感動|满意|滿意|放心|安心|骄傲|驕傲)"
    r")(?![\s\S]*[？?])(?![\s\S]*[吗嗎])"
)
# Reject only the quoted first/second-person form, plus 若有一天-style
# counterfactuals.
_CJK_CONDITIONAL_RE = re.compile(
    rf"{_CJK_PREFIX}"
    r"(?:"
    r"(?:如果|要是|倘若|万一|假定)(?:有一天|某天|哪天|将来|未來|未来|以后|以後|之前|明天|今天|昨天|后天|後天|下次|这次|這次|那天|现在|現在)?[，,]?\s*(?:的)?\s*(?:我|你|您|俺|咱|我们|我們|你们|你們|咱们|咱們|他|她|它|他们|他們|她们|她們|它们|它們|自己|本人|自身)"
    r"|(?:如果|要是|倘若|万一|假定)(?:有一天|某天|哪天|将来|未來|未来|以后|以後|之前|明天|今天|昨天|后天|後天|下次|这次|這次|那天|现在|現在)?[，,]?\s*(?:是|为|為|变成|變成|成为|成為)?\s*"
    rf"{_CJK_ROLE_TARGET}"
    r"|(?:如果|要是|倘若|万一|假定)[^，。；;！？\n]{0,10}?(?:大家|人人|所有人|众人|人们|人类)(?:都)?(?:是|变成|成為|成为|为|為)"
    rf"{_CJK_ROLE_TARGET}"
    r"|(?:如果|要是|倘若|万一|假定)(?=[^，。；;！？\n]{1,40}?(?:是|为)(?:用户|主人|我|你|您|俺|咱)(?:最)?(?:喜欢|爱看|爱听|爱玩)的"
    rf"{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?(?:，|,))"
    r"|(?:如果|要是|倘若|万一|假定)(?=[^，。；;！？\n]{1,40}?(?:是|为)(?:用户|主人|我|你|您|俺|咱)(?:最)?(?:喜欢|爱看|爱听|爱玩)的"
    rf"{_CJK_WORK_QUANTIFIER}{_CJK_WORK_TYPES}(?:之一)?(?:[。；;！？!?]|$))"
    r"|若(?=是|要|我|你|您|有一天)"
    r")"
)

# A third-person condition with a real consequent is a care instruction, not a
# quoted role-play premise ("如果她感到焦虑，提醒她深呼吸").  The antecedent
# must not itself assert a role identity; "如果我是猫，……" remains rejected.
_CJK_CONDITIONAL_CARE_KEEP_RE = re.compile(
    r"^(?:如果|要是|倘若|万一|假定)"
    # Atomic: a leading time word must not be backtracked away, otherwise the
    # pronoun check below runs at "明天我…" instead of "我…" and the whole
    # conditional bypasses the guard ("如果明天我有空，提醒我去图书馆").
    r"(?>(?:有一天|某天|哪天|将来|未來|未来|以后|以後|之前|明天|今天|昨天|后天|後天|下次|这次|這次|那天|现在|現在)?)"
    r"(?!\s*(?:我们|我們|你们|你們|咱们|咱們|(?:我|你|您|俺|咱)(?![们們]))"
    r"(?!\s*(?:(?:的(?!"
    r"(?:确|確)(?!(?:诊|診)\s*"
    r"(?:报告|報告|结果|結果|证明|證明|单|單|书|書|通知|病历|病歷|记录|記錄|资料|資料|信息|日期)))"
    r")|家)))"
    r"(?![^，。；;！？\n]{0,60}?(?:(?:是|为|為|变成|變成|成为|成為|当|當|做)(?:了)?)\s*"
    rf"{_CJK_ROLE_TARGET})"
    r"(?![^，。；;！？\n]{0,60}?(?:是|为|為)[^，。；;！？\n]{0,30}?(?:最)?(?:喜欢|喜歡|爱|愛)的)"
    r"(?![^，。；;！？\n]{0,60}?(?:是|为|為)\s*(?:用户|主人|我|你|您))"
    r"[^，。；;！？\n]{1,60}?[，,]\s*"
    r"(?:请|請|提醒|建议|建議|记得|記得|要|应该|應該|别|別|不要|带|帶|给|給|"
    r"让|讓|通知|告诉|告訴|帮助|幫助|他|她|用户|主人|[A-Za-z]|"
    rf"{_CJK_GIVEN_NAME})"
)

_CJK_ROLEPLAY_RE = re.compile(
    rf"{_CJK_PREFIX}"
    r"(?:"
    r"角色扮演(?:[：:]|中|里|裡|中的|里的|裡的)(?![的地得])"
    r"|(?:剧本|劇本|故事)(?:中|里|裡)(?=$|[，,:：；;！？\n]|(?:我|你|您|他|她|它|用户|主人|我们|我們|你们|你們|他们|他們|她们|她們|它们|它們|自己|本人))"
    r"|开玩笑(?:说|道|地)?(?=$|[，,:：；;！？\n]|(?:我|你|您|他|她|它|用户|主人|我们|我們|你们|你們|他们|他們|她们|她們|它们|它們|自己|本人|假装|假裝|扮演|扮成))"
    r")"
)

# A work title can itself begin with 假如/如果 (假如爱有天意, 如果爱).  Keep the
# narrow case where the rest of the sentence is a preference predicate about a
# work; the subject after 是 may be the master's real name, not just 用户.
_CJK_TITLE_PREFERENCE_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假如|如果|要是|倘若|若)"
    r"(?!用户|主人|我|你|他|她|明天|今天|昨天|后天|每天|下次|这次|那天|某天|有一天|将来|未来|现在|以后|之前|之后|《|〈|「|『|“|\")"
    r"[^，。；;,!?！？\n]{1,40}?"
    rf"{_CJK_PREFERENCE_TAIL}"
    r"(?=$|[。；;！？!?、\s”\"」』'])"
    r"(?![ \t]*[”\"'」』]\s*[，,])"
    r"(?![。；;！？!?\.]\s*[”\"'」』]\s*[，,])"
    r"(?![ \t]*[”\"'」』]\s*[^，。；;！？!?\.、\s])"
    r"(?![。；;！？!?\.]\s*[”\"'」』]\s*[^，。；;！？!?\.、\s])"
)
# The same title-shaped preference, but the closing quote is followed by a
# comma or more text.  That is a truncated title/conditional, not a complete
# work preference; reject it even though the cue word can also be a title.
_CJK_TITLE_QUOTE_CONTINUATION_RE = re.compile(
    rf"{_CJK_PREFIX}(?:假如|如果|要是|倘若|若)"
    r"(?!用户|主人|我|你|他|她|明天|今天|昨天|后天|每天|下次|这次|那天|某天|有一天|将来|未来|现在|以后|之前|之后|《|〈|「|『|“|\")"
    r"[^，。；;,!?！？\n]{1,40}?"
    rf"{_CJK_PREFERENCE_TAIL}"
    r"(?:[。；;！？!?\.]\s*)?[ \t]*[”\"'」』]\s*(?:[，,]|[^，。；;！？!?\.、\s])"
)

# English framing.  A plain "if" is kept for third-person habits; only
# first/second-person "If I/you/we..." is a quoted hypothetical.  "pretend"
# and "pretending" need a clause-like continuation, so "Pretending to be fine
# is hard" stays a real fact, while "Pretend to be a cat" is rejected.
_ENGLISH_ROLE_NOUN = (
    r"(?:cat|dog|wolf|fox|rabbit|knight|princess|prince|robot|monster|"
    r"vampire|wizard|elf|dragon|ghost|angel|demon|alien|doctor|teacher|"
    r"student|pirate|king|queen|cats|dogs|wolves|foxes|rabbits|knights|"
    r"princesses|princes|robots|monsters|vampires|wizards|elves|dragons|"
    r"ghosts|angels|demons|aliens|doctors|teachers|students|pirates|kings|queens)"
)
_ENGLISH_STATEMENT_PREDICATE = (
    r"(?:(?:is|are|was|were)\s++(?!\b(?:you|i|we|he|she|they)\b|(?-i:[A-Z])[A-Za-z0-9_'-]*(?<!['’]s)(?!\s+(?:and|or|&)\s+(?-i:[A-Z])[A-Za-z0-9_'-]*(?:['’]s)\b)\s+(?-i:[a-z]))|"
    r"(?:makes|made|seems|seemed|feels|felt|looks|looked|sounds|sounded|appears|appeared|"
    r"becomes|became|gets|got|remains|remained|stays|stayed|turns|turned|helps|helped|"
    r"means|meant)\s+|"
    r"(?:can|could|may|might|must|should|would|will)\s++(?!(?:you|i|we|he|she|they)\b)(?-i:[a-z]))"
)
_ENGLISH_ASSERTION_END = (
    r"(?=$|(?![\s\S]*\?)"
    r"(?![\s\S]*\bplease\b)"
    r"(?![\s\S]*[.!?,;]\s*(?:now\s+)?(?:please\s+)?(?:act|pretend|role[\s-]*play(?:s|ing)?\s+(?:as|like)\b(?![\s\S]*\b(?:is|are|was|were|helps|helped|makes|made|means|meant|seems|feels|looks|sounds|appears|becomes|gets|remains|stays|turns)\s+(?:[A-Za-z][A-Za-z0-9_'-]*))|cosplay)\b)"
    r"[.;:!,])"
)
_ENGLISH_PREFIX = (
    r"^(?:(?:would\s+you\s+mind|can\s+you|could\s+you|would\s+you|will\s+you)\s+)?"
    r"(?:(?:today|tomorrow|yesterday|tonight|now|back\s+then)\s*,?\s*)?"
    r"(?:(?:let's|let\s+us)\s+)?"
    r"(?:(?:(?:the|a)\s+)?(?:[A-Za-z][A-Za-z0-9_'-]{0,24}|i|he|she|they)\s*"
    r"(?:said|says|mentioned|asked|thought)\s*[：:,]?\s*[“\"']?\s*)?"
    r"(?:(?:(?:i|you|he|she|they|we)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)?|let\s+me)\s+)?"
)
_ENGLISH_ROLE_END = r"(?:\s+(?:named|called)\s+[A-Za-z][A-Za-z0-9_'-]*)?(?=$|[.,;:!?])"
_ENGLISH_HYPOTHESIS_END = (
    r"(?:\s+(?:named|called)\s+[A-Za-z][A-Za-z0-9_'-]*)?"
    r"(?=$|[.,;:!?]|\s+(?:and|but|so|then|i|you|he|she|they|we)\b)"
)
_ENGLISH_RE = re.compile(
    _ENGLISH_PREFIX + r"(?:"
    r"i\s+suppose\b"
    r"|suppose\b|supposing\b"
    r"|imagine\s+(?:that|if|i|you|he|she|they|we|it|this|what|how|a|an|the|being|today|tomorrow|yesterday|tonight)\b"
    r"|imagining\s+(?:that|if|i|you|he|she|they|we|it|this|what|how|being)\b"
    r"(?![\s\S]*\b(?:is|are|was|were|makes|made|seems|seemed|feels|felt|looks|looked|sounds|sounded|appears|appeared|becomes|became|gets|got|remains|remained|stays|stayed|turns|turned|helps|helped|means|meant)\s+(?-i:[a-z]))"
    r"|imagining\s+a\s+(?:scenario|situation|world|scene|case|place)\s+(?:where|in\s+which|that)\b"
    r"|hypothetical(?:ly)?\s*[：:]\s*"
    r"|hypothetical\s+(?:situations?|scenarios?|cases?|statements?)\s*[：:]\s*"
    r"|hypothetical(?!\s+(?:situations?|scenarios?|cases?|questions?|statements?|worlds?))(?:ly)?|what\s+if"
    r"|in\s+character\b(?=$|[.,;:!?]|\s+as\b|\s+[A-Za-z][A-Za-z0-9_'-]*\s+(?:is|was)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN})"
    r"|role[\s-]*play(?:s|ing)?\s+as"
    r"|jokingly|as\s+a\s+joke"
    r"|if\s+(?:i|you|we)\b"
    r"|if\s+only\s+(?:i|you|we)\s+(?:were|was|am|are)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_HYPOTHESIS_END}"
    r"|were\s+(?:i|you|he|she|they|we)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_HYPOTHESIS_END}"
    r"|if\s+(?:everyone|everybody|all\s+of\s+us)\s+(?:is|are|was|were|becomes?|became)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    r"|cosplay(?:s|ing)?\s+as\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|pretend(?:s)?\s+that\b"
    r"|pretending\s+that\s+(?:i|you|he|she|they|we)\s+(?:is|was|are|were|am)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|say\s+(?:i|you|he|she|they|we)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|pretend(?:s|ing)?\s+(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|pretend(?:s|ing)?\s+like\s+(?:(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+)?(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|(?:act|pretend)(?:s|ing)?\s+(?:as|like)\s+if\s+(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_HYPOTHESIS_END}"
    r"|act(?:s|ing)?\s+(?:as|like)\s+(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r"|act(?:s|ing)?\s+(?:as|like)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    r"(?=$|[.,;:!?]|\s+(?:and|to|then)\s+(?![^.,;:!?]*\b(?:is|was|are|were|am|seems|seemed|feels|felt|looks|looked|sounds\s+(?=[^.,;:!?])|sounded|appears|appeared|becomes|became|gets|got|remains|remained|stays|stayed|turns|turned|makes|made|can|could|will|would|should|may|might|must|helps|helped|means|meant)\b)[^.,;:!?]{1,60}(?=$|[.,;:!?]))"
    r"|(?:is|are|was|were|am)\s+pretending\s+to\s+be\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"{_ENGLISH_ROLE_END}"
    r")(?=$|[^A-Za-z0-9_])",
    re.IGNORECASE,
)
# Requests and bare fragments for "pretend ... to be":
#   * a polite or invitation frame ("Can you pretend to be a cat?",
#     "Would you mind pretending to be a cat?", "Let's pretend to be a cat.");
#   * a progressive frame with a role target ("You are pretending to be a cat.",
#     "I'm pretending to be a cat.");
#   * a sentence-initial imperative ("Pretend to be my girlfriend.",
#     "Pretend to be a cute cat.", "Pretend to be a cat for a while.");
#   * a bare gerund fragment ("Pretending to be happy.");
#   * a third-person simple present with a role target and no real context
#     ("He pretends to be a cat").
# Habit sentences stay because a real-context clause follows the target
# ("She pretends to be asleep when her mom calls.", "He pretends to be a doctor
# at work.", "She pretends to be a cat in the school play.") and because a
# statement predicate turns the phrase into a subject ("Pretend to be a cat is
# fun.", "Pretending to be happy is hard.").
_ENGLISH_PRETEND_REQUEST_RE = re.compile(
    r"^(?:"
    r"(?:(?:today|tonight|now|then|so|just|ok(?:ay)?|please)(?:\s*,\s*|\s+))*"
    r"(?:(?:can|could|would|will)\s+you|would\s+you\s+mind|let(?:\s+me|\s+us|['’]s))\s+"
    r"(?:please\s+)?(?:pretend|pretending)\s+to\s+be\s+[A-Za-z]"
    r"|^(?:(?:today|tonight|now|then|so|just|ok(?:ay)?|please)(?:\s*,\s*|\s+))*"
    r"(?:you|i|we|he|she|they)(?:['’](?:m|re|s)|\s+(?:am|are|is))\s+pretending\s+to\s+be\s+"
    r"(?:a|an|the)?\s*"
    + _ENGLISH_ROLE_NOUN
    + _ENGLISH_ROLE_END
    + r"|^(?:(?:[A-Za-z][A-Za-z0-9_'-]*|i|you|he|she|they|we)\s+"
    r"(?:said|says|asked|yelled|shouted|wrote|whispered)\s*:\s*)?"
    r"(?:(?:today|tonight|now|then|so|just|ok(?:ay)?|please)(?:\s*,\s*|\s+))*pretend\s+to\s+be\s+"
    r"(?:a|an|the|my|your|our|his|her|their)?\s*"
    r"(?!(?:is|was|are|were|am|can|seems|feels|makes|made|helps|means)\b)"
    r"[A-Za-z][A-Za-z0-9_'-]*"
    r"(?:\s+(?!(?:is|was|are|were|am|can|seems|feels|makes|made|helps|means)\b)"
    r"[A-Za-z][A-Za-z0-9_'-]*){0,3}"
    r"(?=$|[.,;:!?]|\s+(?:named|called|and|to|then|for|please)\b)"
    r"|^pretending\s+to\s+be\s+(?:a|an|the)?\s*"
    r"(?!(?:is|was|are|were|am|can|seems|feels|makes|made|helps|means)\b)"
    r"[A-Za-z][A-Za-z0-9_'-]*"
    r"(?:\s+(?!(?:is|was|are|were|am|can|seems|feels|makes|made|helps|means)\b)"
    r"[A-Za-z][A-Za-z0-9_'-]*){0,3}"
    r"(?=$|[.,;:!?]|\s+(?:named|called|and|to|then|for|please)\b)"
    r"|^\s*(?:[A-Za-z][A-Za-z0-9_'-]*|i|you|he|she|they|we)\s+pretends?\s+to\s+be\s+"
    r"(?:a|an|the)?\s*" + _ENGLISH_ROLE_NOUN + _ENGLISH_ROLE_END + r")",
    re.IGNORECASE,
)

# The precise shape keeps the bare "Pretend that he is a cat." rejected: the
# regex has to consume the subordinate subject, copula and role noun first.
# "Roleplay as a cat is fun." is a complete activity assertion; the bare
# "Roleplay as a cat." stays rejected.
_ENGLISH_ROLEPLAY_ASSERTION_KEEP_RE = re.compile(
    _ENGLISH_PREFIX
    + rf"(?:role[\s-]*play(?:s|ing)?|cosplay(?:s|ing)?)\s+as\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}"
    rf"(?:\s+(?:named|called)\s+[A-Za-z][A-Za-z0-9_'-]*)?"
    rf"(?:\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,)?"
    rf"\s+{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)
_ENGLISH_PRETEND_THAT_ASSERTION_KEEP_RE = re.compile(
    _ENGLISH_PREFIX + rf"pretend(?:s|ing)?\s+that\s+(?:i|you|he|she|they|we)\s+"
    rf"(?:is|am|are|was|were)\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}"
    rf"(?:\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,)?"
    rf"\s+{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)
# "Pretending that he is a cat, not a dog, is Alex's favorite game." is the
# subject of a complete assertion; the comma is not a roleplay boundary.
_ENGLISH_PRETENDING_CONTRAST_KEEP_RE = re.compile(
    _ENGLISH_PREFIX
    + rf"pretending\s+that\s+(?:i|you|he|she|they|we)\s+(?:is|was|are|were|am)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}"
    rf"\s*,\s*{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)
# A question about the activity ("... is fun?") is a request, not the
# assertion form kept above; the same question-form rule used for "Act as".
_ENGLISH_PRETENDING_QUESTION_RE = re.compile(
    _ENGLISH_PREFIX
    + rf"pretending\s+that\s+(?:i|you|he|she|they|we)\s+(?:is|am|are|was|were)\s+(?:a|an|the)?\s*"
    rf"{_ENGLISH_ROLE_NOUN}"
    rf"(?:\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,)?"
    rf"\s+(?:is|was|are|were|makes|made|can|could|will|would|should|may|might|must|"
    rf"seems|seemed|feels|felt|looks|looked|sounds|sounded|appears|appeared|"
    rf"becomes|became|gets|got|remains|remained|stays|stayed|turns|turned|"
    rf"helps|helped|means|meant)\s+[^.,;:!?]{{1,48}}?\?",
    re.IGNORECASE,
)
# "Act as a cat, not a dog, is fun." is also an activity assertion, not an
# imperative; without this the comma after the first role noun ends the act
# frame and the sentence is rejected.
_ENGLISH_ACT_CONTRAST_KEEP_RE = re.compile(
    _ENGLISH_PREFIX
    + rf"act(?:s|ing)?\s+(?:as|like)\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}"
    rf"\s*,\s*{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)

# "Acting as if I were a cat and meowing is fun." is a complete activity
# assertion; "Act as if I were a cat and you were a dog." is still a bare
# roleplay frame.  Only an outer predicate after the second conjunct keeps it.
_ENGLISH_AS_IF_ACTIVITY_KEEP_RE = re.compile(
    _ENGLISH_PREFIX + rf"(?:act(?:s|ing)?|pretend(?:s|ing)?)\s+(?:as|like)\s+if\s+"
    rf"(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+"
    rf"(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,?\s*and\s+"
    rf"(?:(?:very|so|quite|rather|extremely|really|too)\s+)?"
    rf"(?:[A-Za-z][A-Za-z0-9_'-]*ly\s+)*[A-Za-z][A-Za-z0-9_'-]*ing\b[^.,;:!?]{{0,60}}?\s+"
    rf"{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)

# Progressive be + pretending is a real action, even when the auxiliary is
# separated by multiple spaces or a tab.  Match the raw candidate before the
# rejecting branch, whose fixed-width lookbehind cannot see variable whitespace.
_ENGLISH_PROGRESSIVE_PRETEND_KEEP_RE = re.compile(
    r"^(?:(?:the|a|an)\s+)?"
    r"(?:[A-Za-z][A-Za-z0-9_'-]*|i|you|he|she|they|we)\s+"
    rf"(?:is|was|are|were|am)\s+pretending\s+to\s+be\s+"
    rf"(?!(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\b)[A-Za-z]",
    re.IGNORECASE,
)

_ENGLISH_AS_IF_CONTRAST_KEEP_RE = re.compile(
    _ENGLISH_PREFIX + rf"(?:act(?:s|ing)?|pretend(?:s|ing)?)\s+(?:as|like)\s+if\s+"
    rf"(?:i|you|we|he|she|they)(?:'m|'re|'s|\s+am|\s+are|\s+is|\s+was|\s+were)\s+"
    rf"(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}\s*,\s*not\s+(?:a|an|the)?\s*{_ENGLISH_ROLE_NOUN}"
    rf"\s*,\s*{_ENGLISH_STATEMENT_PREDICATE}[^.,;:!?]{{1,48}}{_ENGLISH_ASSERTION_END}",
    re.IGNORECASE,
)

# Other supported locales: only explicit hypothesis/role-play cues, or a
# first/second-person conditional.  A plain third-person conditional such as
# もし雨なら / 만약 비가 오면 / Если идет дождь stays a real habit.
_OTHER_LOCALE_RE = re.compile(
    r"^(?:"
    r"仮に|仮定(?!法)"
    r"|ロールプレイ(?:[：:]|で|の中|として|中)"
    r"|もし\s*(?:私|僕|俺|わたし|ぼく|おれ|あなた|君|お前)"
    r"|만약\s*(?:내가|나는|너|당신|우리)"
    r"|가정(?:하면|해(?:\s*보자)?|한다면|한다|하자|하고|하여|여|는|ㄴ|ㄹ)"
    r"|만일\s*(?:내가|나는|너|당신|우리)|상상(?!력|소설|작품)"
    r"|妄想(?!症|是)|想像(?!力|小説|作品|文学|中)"
    r"|역할극(?:[：:]|에서|중|으로)"
    r"|если\s*(?:я|ты|вы|мы)\b|предположим\b|допустим\b|представь\b|вообрази\b"
    r"|supongamos\b|imagina\b"
    r"|juego\s+de\s+rol(?:[：:]|\s+en\s+el\s+que|\s+donde)"
    r"|suponha\b|hipotétic"
    r")",
    re.IGNORECASE,
)


def is_hypothetical_statement(text: str) -> bool:
    """Return True when ``text`` opens with an explicit hypothetical frame.

    The check is intentionally conservative.  It only looks at the start of
    the fact (after optional quotes) and leaves a conditional clause in the
    middle of the sentence untouched.  A third-person ``if`` is kept because
    it normally encodes a real habit or care instruction; a first/second-person
    ``if`` is treated as a quoted hypothetical.
    """
    if not isinstance(text, str):
        return False
    candidate = text.strip().lstrip(" \t\r\n，。；;：:,!?！？…—-“”\"'「」『』")
    if not candidate:
        return False
    if _CJK_CONDITIONAL_CARE_KEEP_RE.match(candidate):
        return False
    if _CJK_POLITE_ROLEPLAY_RE.match(candidate):
        if candidate.startswith(("请", "請")):
            return True
        if _CJK_ABILITY_ROLEPLAY_KEEP_RE.match(candidate):
            return False
        if not _CJK_ROLEPLAY_ACTIVITY_KEEP_RE.match(candidate) and not (
            _CJK_ROLEPLAY_HABIT_KEEP_RE.match(candidate)
        ):
            return True
    if _CJK_TITLE_PREFERENCE_RE.match(candidate):
        return False
    if _CJK_TITLE_QUOTE_CONTINUATION_RE.match(candidate):
        return True
    if _CJK_ROLE_ACTION_WORK_RE.match(candidate):
        return True
    if _CJK_FAKE_KEEP_RE.match(candidate):
        return False
    if _CJK_ROLEPLAY_ACTIVITY_KEEP_RE.match(candidate):
        return False
    if _CJK_ROLEPLAY_HABIT_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_PROGRESSIVE_PRETEND_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_ROLEPLAY_ASSERTION_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_PRETEND_THAT_ASSERTION_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_PRETENDING_CONTRAST_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_ACT_CONTRAST_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_AS_IF_ACTIVITY_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_AS_IF_CONTRAST_KEEP_RE.match(candidate):
        return False
    if _ENGLISH_PRETEND_REQUEST_RE.search(candidate):
        return True
    return bool(
        _CJK_HYPOTHESIS_RE.match(candidate)
        or _CJK_ROLEPLAY_VERB_RE.match(candidate)
        or _CJK_ROLEPLAY_ANY_RE.match(candidate)
        or _CJK_ROLEPLAY_BARE_TARGET_RE.match(candidate)
        or _CJK_CONDITIONAL_RE.match(candidate)
        or _CJK_ROLEPLAY_RE.match(candidate)
        or _ENGLISH_RE.match(candidate)
        or _ENGLISH_PRETENDING_QUESTION_RE.match(candidate)
        or _OTHER_LOCALE_RE.match(candidate)
    )
