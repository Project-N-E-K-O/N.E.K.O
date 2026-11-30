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

This module is the last write-side line of defence. It only rejects an
**explicit, sentence-initial** hypothetical or role-play frame. A conditional
tail ("... if ...") is deliberately left alone: it can encode a real
constraint, and the prompt owns that semantic judgment.
"""
from __future__ import annotations

import re

__all__ = ["is_hypothetical_statement"]

# Sentence-initial framing, optionally preceded by a reporting phrase such as
# "用户说如果……".  A bare subject is deliberately not accepted: "用户如果对
# 花生过敏" / "用户梦到……" / "用户假装……" describe real facts, not hypotheses.
_CJK_SUBJECT = r"(?:用户|主人|玩家|对方|发言人|master|user|他|她)"
_CJK_REPORTING = r"(?:说|表示|提到|称|问)"
_CJK_PREFIX = (
    rf"^(?:(?:{_CJK_SUBJECT})?\s*{_CJK_REPORTING}\s*[：:，,]?\s*[“\"'「『]?\s*)?"
)

_CJK_HYPOTHESIS_RE = re.compile(
    rf"{_CJK_PREFIX}"
    r"(?:"
    r"假设(?!检验|测试)"
    r"|假如|假使|如果|要是|倘若|若(?!干|い|者|虫|無|无|有(?:所?思))"
    r"|就当|假装"
    r"|设想|想象(?!力|小说|小說|作品|文学|文學)"
    r"|幻想(?!乡|鄉|郷|小说|小說|作品|文学|文學)"
    r"|梦到"
    r")"
)

_CJK_ROLEPLAY_RE = re.compile(
    rf"{_CJK_PREFIX}"
    r"(?:"
    r"角色扮演(?:[：:]|中|里|裡|中的|里的|裡的)"
    r"|剧本(?:中|里|裡|中的|里的|裡的)"
    r"|故事(?:中|里|裡)"
    r"|开玩笑(?:说|地)?"
    r")"
)

# A work title can itself begin with 假如/如果 (假如爱有天意, 如果爱).  Keep the
# narrow case where the rest of the sentence is a preference predicate about a
# work; a title starting with a pronoun is not exempted, so a real hypothetical
# about the user still falls through to the guards below.
_CJK_TITLE_PREFERENCE_RE = re.compile(
    r"^(?:假如|如果|要是|倘若|若)"
    r"(?!用户|主人|我|你|他|她|明天|今天|昨天|后天|每天|下次|这次|那天|某天|有一天|将来|未来|现在|以后|之前|之后)"
    r"[^，。；;,!?！？\n]{1,40}?"
    r"(?:是|为)(?:用户|主人|我)?(?:最)?(?:喜欢|爱看|爱听|爱玩)的"
    r"(?:电影|歌曲|书|小说|作品|剧|动漫|游戏|动画|歌)(?:之一)?"
    r"(?=$|[，。；;！？!?、\s])"
)

# English framing.  "roleplay as" / "in character" are role-play cues;
# bare "roleplay" is not rejected because it can be a genuine genre preference.
_ENGLISH_RE = re.compile(
    r"^(?:(?:(?:the|a)\s+)?(?:user|master|speaker|i|he|she|they)\s*"
    r"(?:said|says|mentioned|asked|thought)\s*[：:,]?\s*[“\"']?\s*)?"
    r"(?:"
    r"i\s+suppose\b"
    r"|if|suppose|supposing|pretend|pretending"
    r"|imagine\s+(?:that|if|i|you|he|she|they|we|it|this|what|how|a|an|the|being)\b"
    r"|imagining\b"
    r"|hypothetical(?!\s+(?:situations?|scenarios?|cases?|questions?|statements?|worlds?))(?:ly)?|what\s+if"
    r"|in\s+character|roleplay\s+as|role-play\s+as"
    r"|jokingly|as\s+a\s+joke"
    r")\b",
    re.IGNORECASE,
)

# Other supported locales: only unambiguous sentence-initial cues.  Unlike the
# CJK/English patterns above these are intentionally coarse, because the guard
# must not require a full parser for every language to be useful.  Role-play
# words need an explicit frame ("role-play: ..." / "role-play as ..."), not a
# bare genre name such as "role-play is my favorite genre".
_OTHER_LOCALE_RE = re.compile(
    r"^(?:"
    r"もし|仮に|仮定(?!法)|想像(?!力|小説|作品|文学)|妄想"
    r"|ロールプレイ(?:[：:]|で|の中|として|中)"
    r"|만약|가정(?:[：:]|하(?:면|자|고|여|여서|는|ㄴ|ㄹ)|해(?:\s*보자)?|한(?:다면|다)|이라면|일\s*때)|만일|상상(?!력|소설|작품)"
    r"|역할극(?:[：:]|에서|중|으로)"
    r"|если\b|предположим\b|допустим\b|представь\b|вообрази\b"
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
    middle of the sentence untouched.  That keeps a real constraint such as
    "the user is allergic to peanuts; if eating out, remind them" from being
    discarded.
    """
    if not isinstance(text, str):
        return False
    candidate = text.strip().lstrip(" \t\r\n，。；;：:,!?！？…—-“”\"'「」『』")
    if not candidate:
        return False
    if _CJK_TITLE_PREFERENCE_RE.match(candidate):
        return False
    return bool(
        _CJK_HYPOTHESIS_RE.match(candidate)
        or _CJK_ROLEPLAY_RE.match(candidate)
        or _ENGLISH_RE.match(candidate)
        or _OTHER_LOCALE_RE.match(candidate)
    )
