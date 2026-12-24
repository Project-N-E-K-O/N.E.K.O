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

"""The main dialogue asks one session a read-only question (``ask_task_agent``).

The third task tool of the main dialogue, beside dispatch and query. She
names the session to ask by its id, its name, or a few words describing it
("the one in the QQ group", "the one that works on the report"), and the
question. This module finds the session and hands the question to
``TaskAgentManager.side_ask``: a copy of the session's record answers once,
with no tools, and the session itself is neither woken nor changed; nothing
is dispatched. What comes back is framed between two marker lines with a
random nonce and said to be material, not instructions.

Which session is meant
    An id, or a name only one session that may be asked is called by,
    settles it; of several called so, she gets the candidates. Otherwise the
    description is matched with what is known of every session that may be
    asked (its name, card, project, character, the chat platform and the
    name of the chat, the titles of its latest commissions), as the
    orchestrator matches a dispatched sentence (``orchestrator.rank``): the
    share of the description's words found there, each weighed by how few
    sessions have it. Words that say the kind of session ("group", "private
    chat", "task") or a chat platform count as words of their own
    (``ASK_ROUTE_CUES``). No model is asked. A description that says more than
    that ("the private chat with Bob") is not settled by a session that shares
    none of the rest: whom or what it names is not there. The best match is asked only when
    it is clearly ahead (``ASK_TASK_AGENT_ROUTE_MIN_SCORE``,
    ``ASK_TASK_AGENT_ROUTE_MARGIN``); otherwise nobody is asked, nothing is
    counted, and she gets the best candidates back to ask again by id
    (``shortlist``).
    Looked through are the sessions of task agents last in use
    (``ASK_TASK_AGENT_ROUTE_POOL``) and, counted apart, the external chats
    (``ASK_TASK_AGENT_ROUTE_CHATS``), of either only what may be asked. A
    name only sessions that may not be asked have is refused, unless a card
    title or a chat's name is exactly the same.

What may be asked
    Sessions of task agents (of a project, a member, or one commission) and
    the dialogue sessions of external chats, group and private alike, of any
    character, that have not expired (``Ledger.session_alive``) and whose
    record was not cleared. Not: copies and helpers of other sessions
    (asking them could go round in circles, and they answer for their
    session), a session the user has in another program (nobody but the user
    says anything in it), the dialogue session of her own conversation (``channel_kind``
    ``main``), a dialogue session another one replaced for its chat, and a
    session kept by a runtime that owns its record (dsh, a third-party driver,
    or one no longer installed), whose record cannot be copied.

How often
    Counted globally per hour in a pool of its own
    (``ask_task_agent_max_per_hour``), the way ``side_answer`` is counted. A
    question nobody was asked (a refusal, candidates, a session with no
    record to copy) is not counted.

Logging carries ids, statuses and times, never what was asked or answered.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
import time
from dataclasses import dataclass
from typing import Any

from config import nekopower_settings as settings
from nekopower.host.ledger import SESSION_KIND_DIALOGUE, SESSION_KIND_OUTSIDE, Session

logger = logging.getLogger(__name__)

# The kinds of session she may ask. Helpers (``child``) and copies (``fork``)
# are left out.
_ASKABLE_KINDS = ("project", "line", "single", SESSION_KIND_DIALOGUE)
_KIND_TOKEN = "#kind:"
_PLATFORM_TOKEN = "#platform:"

# How sure the host is of where the question went, and what came of it.
ANSWERED = "answered"
CANDIDATES = "candidates"
REFUSED = "refused"
RATE_LIMITED = "rate_limited"
TIMED_OUT = "timeout"
FAILED = "failed"


@dataclass(frozen=True, slots=True)
class MainAskAnswer:
    """What ``ask_task_agent`` tells her, and how it ended (for the log and the tests)."""

    status: str
    text: str
    reason: str = ""
    session_id: str | None = None
    # How many model calls this made: 1 once the question was handed to a copy.
    model_calls: int = 0
    # Whether what is handed back came from an external chat (a group or a private chat):
    # the main server takes dispatch away for the rest of that user input.
    external: bool = False


@dataclass(frozen=True, slots=True)
class Candidate:
    """A session she may ask, with what it is matched by."""

    session: Session
    # ``group``, ``dm`` (dialogue sessions of external chats) or ``task``.
    kind: str
    platform: str = ""
    # What the chat is called (or its id where it has no name); "" for a task session.
    chat: str = ""
    # The titles of its latest commissions, the newest first.
    lately: tuple[str, ...] = ()

    def text(self) -> str:
        """Return what is known of the session, as the router reads it."""
        s = self.session
        parts = [s.name, s.title, s.duty, s.summary, s.project or "", s.lanlan_name, self.platform, self.chat, *self.lately]
        return "\n".join(part for part in parts if part)

    def names(self) -> frozenset[str]:
        """Return what the session is called, ignoring case: a description equal to one of these settles it."""
        found = {self.session.id, self.session.name, self.session.title, self.chat}
        return frozenset(" ".join(item.split()).casefold() for item in found if item and item.strip())


@dataclass(frozen=True, slots=True)
class Ranked:
    """A candidate and how well the description matches it."""

    candidate: Candidate
    score: float
    hits: int
    # Whether it is of every kind and on every platform the description names
    # ("the QQ group" is not a task session, nor a group on another platform).
    meets: bool = True
    # Whether it has any of the description's own words, those that say more than
    # a kind of session or a platform; True where the description has none.
    named: bool = True
    # Whether it has any of those words; False where the description has none.
    shares: bool = False


def _texts(lang: str) -> dict[str, str]:
    from config.prompts.prompts_task_tools import ASK_TOOL_RESULTS
    from nekopower.host.task_brain import _texts as localized

    return localized(ASK_TOOL_RESULTS, lang)


def _cue_hits(text: str, patterns: tuple[str, ...] | list[str]) -> bool:
    for pattern in patterns:
        try:
            if re.search(pattern, text, re.IGNORECASE):
                return True
        except re.error:
            if pattern.casefold() in text.casefold():
                return True
    return False


def _platform_patterns(platform: str) -> tuple[str, ...]:
    from config.prompts.prompts_task_tools import ASK_ROUTE_PLATFORM_ALIASES

    clean = platform.casefold()
    if not clean:
        return ()
    # The platform's key and its plain Latin aliases as words of their own in Latin letters
    # ("line" is not in "online", "qq" not in "QQQ", "weixin" not in "weixinhelper"),
    # but next to any other script ("QQ群"). Other aliases are patterns as written.
    def word(name: str) -> str:
        return rf"(?<![a-z0-9]){re.escape(name)}(?![a-z0-9])"

    aliases = ASK_ROUTE_PLATFORM_ALIASES.get(clean, ())
    return (word(clean), *(word(alias) if re.fullmatch(r"[a-z0-9]+", alias, re.IGNORECASE) else alias for alias in aliases))


def cue_tokens(description: str, platforms: set[str]) -> frozenset[str]:
    """Return the kinds of session and the chat platforms a description names, as router tokens.

    Platforms are looked for among those the candidates are on and those
    users are known to call by other names (``ASK_ROUTE_PLATFORM_ALIASES``),
    so that one no candidate is on is still seen to be named.
    """
    from config.prompts.prompts_task_tools import ASK_ROUTE_CUES, ASK_ROUTE_PLATFORM_ALIASES

    found: set[str] = set()
    for kind, patterns in ASK_ROUTE_CUES.items():
        if _cue_hits(description, patterns):
            found.add(_KIND_TOKEN + kind)
    for platform in {item.casefold() for item in platforms if item} | set(ASK_ROUTE_PLATFORM_ALIASES):
        if _cue_hits(description, _platform_patterns(platform)):
            found.add(_PLATFORM_TOKEN + platform)
    return frozenset(found)


def meets(required: frozenset[str], tokens: frozenset[str]) -> bool:
    """Whether a candidate is of a kind and on a platform the description names.

    Within each of the two, any one named will do ("the QQ group where we
    talk about tasks" names a group and a task, and the group meets it); a
    description that names no kind, or no platform, asks nothing of that.
    """
    for prefix in (_KIND_TOKEN, _PLATFORM_TOKEN):
        named = {token for token in required if token.startswith(prefix)}
        if named and not named & tokens:
            return False
    return True


def description_tokens(description: str, platforms: set[str]) -> frozenset[str]:
    """Return the words of a description that the router matches: its own, and the kinds and platforms it names."""
    from nekopower.host.orchestrator import content_tokens

    return frozenset(content_tokens(description)) | cue_tokens(description, platforms)


def _kana_words(text: str) -> frozenset[str]:
    """Return the names a text has in hiragana, each of them whole.

    ``content_tokens`` drops every pair of hiragana as a particle, and with it
    a name written so. A run of hiragana right after a word in another script
    is the ending of that word (a form of address, a particle, a verb's
    ending) and no name, unless "no" or "to" joins the two. Nor is a form of address
    on its own, wherever it stands: a quotation mark, a space or an emoji may
    part it from the name. Of the others, one that is all a known function
    word, with at most a particle on either side, says nothing. What is left
    is taken for a name, without what follows it (``_kana_name``). ``text``
    has "|" for each character of a word taken out.
    """
    from config.prompts.prompts_task_tools import (
        ASK_ROUTE_KANA_BOUND_NOUNS,
        ASK_ROUTE_KANA_DEMONSTRATIVES,
        ASK_ROUTE_KANA_ENDINGS,
        ASK_ROUTE_KANA_PARTICLES,
        ASK_ROUTE_KANA_TITLES,
        ASK_ROUTE_KANA_WORDS,
    )

    def says_nothing(run: str, known: tuple[str, ...]) -> bool:
        # A demonstrative goes before a noun, so with a particle after it it is no demonstrative.
        return (
            run in ASK_ROUTE_KANA_ENDINGS
            or run in ASK_ROUTE_KANA_DEMONSTRATIVES
            or run in known
            or (run[-1] in ASK_ROUTE_KANA_PARTICLES and run[:-1] in known)
        )

    def only_a_title(run: str) -> bool:
        ends = ("", *ASK_ROUTE_KANA_ENDINGS, *ASK_ROUTE_KANA_PARTICLES)
        return any(run.startswith(title) and run[len(title) :] in ends for title in ASK_ROUTE_KANA_TITLES)

    words: set[str] = set()
    for match in re.finditer("[ぁ-ゖ][ぁ-ゖー]+", text):
        run = match.group()
        before = text[match.start() - 1] if match.start() else " "
        # A quotation mark or a comma before it is no word it could belong to.
        if before.isalnum() and run[0] == "と" and len(run) > 2:
            run = run[1:]
        elif before.isalnum() and run[0] != "の":
            continue
        if only_a_title(run):
            continue
        attached = before == "|" or before.isalnum()
        known = ASK_ROUTE_KANA_WORDS
        if attached:
            known += ASK_ROUTE_KANA_BOUND_NOUNS
        if says_nothing(run, known) or (
            attached and run[0] in ASK_ROUTE_KANA_PARTICLES and says_nothing(run[1:], known)
        ):
            continue
        if attached and run[0] == "の" and len(run) > 2:
            run = run[1:]
        for demonstrative in ASK_ROUTE_KANA_DEMONSTRATIVES:
            if run.startswith(demonstrative) and run[len(demonstrative) :].startswith(ASK_ROUTE_KANA_BOUND_NOUNS):
                run, attached = run[len(demonstrative) :], True
                break
        name = _kana_name(run, text[match.end() :])
        if not (attached and name in ASK_ROUTE_KANA_BOUND_NOUNS):
            words.add(name)
    return frozenset(words)


def _has_kana_name(name: str, text: str) -> bool:
    """Whether a text has a name in hiragana as a run of its own, with or without a form of address.

    Within a longer run it may be another name: "Haru" is in "Haruto" and
    "Riko" in "Noriko", and the character too many looks like a particle
    there. A form of address ends the name only where the run ends with it or
    a particle follows; in "Sakurachanko" it is part of a longer one. "No"
    ends it right before a word in another script ("Sakura no kai"). What
    begins with the object particle is the end of a sentence and no name.
    ``name`` may have a word in another script before the hiragana, a family
    name, which is then a whole word too.
    """
    from config.prompts.prompts_task_tools import ASK_ROUTE_KANA_ENDINGS, ASK_ROUTE_KANA_PARTICLES, ASK_ROUTE_KANA_TITLES

    titles = "|".join(ASK_ROUTE_KANA_TITLES)
    particles = "|".join(ASK_ROUTE_KANA_ENDINGS + ASK_ROUTE_KANA_PARTICLES)
    end = "(?![ぁ-ゖー])"
    start = "(?<![ぁ-ゖ])" if re.match("[ぁ-ゖ]", name) else r"(?<![^\Wぁ-ゖ])"
    pattern = rf"{start}{re.escape(name)}(?:{end}|の(?=[^\Wぁ-ゖー])|(?:{titles})(?:{end}|{particles}))"
    return name[0] != "を" and re.search(pattern, text) is not None


def _joints(text: str) -> frozenset[str]:
    """Return the pairs of a word's last character and the hiragana after it, or its first and the hiragana before.

    They are among ``content_tokens``, but two names that end alike share
    them before the same form of address. A word of one character has no
    other pairs, so its own are left out here, and so are those of a word
    that has nothing among ``content_tokens``, and an honorific prefix, which
    is part of the word.
    """
    from nekopower.host.orchestrator import content_tokens

    content = content_tokens(text)
    found: set[str] = set()
    for match in re.finditer("[゠-ヿ㐀-䶿一-鿿々]{2,}", text):
        start, end = match.span()
        if not content & content_tokens(match.group()):
            continue
        pairs = (text[max(start - 1, 0) : start + 1], text[end - 1 : end + 1])
        found.update(pair for pair in pairs if re.search("[ぁ-ゖ]", pair) and pair[0] not in "おご")
    return frozenset(found)


def _kana_name(run: str, after: str) -> str:
    """Return a run of hiragana without the form of address and the particles that end it.

    A form of address shows where the name ends, whatever particles follow.
    Without one a name may itself end like a particle ("Haruto", "Yukino"),
    and cut short it is someone else's. So a particle of several characters
    that a name hardly ends in is taken off, and a single one only where
    what comes ``after`` the run shows it to be one: "no" before a word, any
    other right before a word that is no kind of session or platform ("|"),
    "to" never. A space, a quotation mark, a form of address in kanji or the end of the
    text shows nothing, except that a "no" at the end of the text after four
    characters is one: names that long hardly end in it. At least two
    characters are left.
    """
    from config.prompts.prompts_task_tools import (
        ASK_ROUTE_KANA_ENDINGS,
        ASK_ROUTE_KANA_LONG_ENDINGS,
        ASK_ROUTE_KANA_PARTICLES,
        ASK_ROUTE_KANA_TITLES,
        ASK_ROUTE_KANJI_TITLES,
    )

    for title in ASK_ROUTE_KANA_TITLES:
        name, found, rest = run.rpartition(title)
        if found and len(name) >= 2 and (not rest or rest in ASK_ROUTE_KANA_ENDINGS + ASK_ROUTE_KANA_PARTICLES):
            return name
    for ending in ASK_ROUTE_KANA_LONG_ENDINGS:
        if run.endswith(ending) and len(run) - len(ending) >= 2:
            return run[: -len(ending)]
    spaced = after[:1].isspace()
    after = after.lstrip()
    before_word = not spaced and after[:1].isalnum() and not after.startswith(ASK_ROUTE_KANJI_TITLES)
    particle = run[-1] in ASK_ROUTE_KANA_PARTICLES and run[-1] != "と"
    joins = run[-1] == "の" and (after[:1] == "|" or (not after and len(run) > 4))
    if len(run) > 2 and particle and (before_word or joins):
        return run[:-1]
    return run


def own_words(description: str, platforms: set[str]) -> frozenset[str]:
    """Return the words of a description that say more than which kind of session, or which platform.

    What is left of it without the kinds, the platforms and the words for any
    conversation (``ASK_ROUTE_NEUTRAL_WORDS``): a person's or a group's name,
    a subject. Taken out of the text and not of its tokens, so that no piece
    of such a word is left over (Japanese "group" is several pairs of
    characters), and a word with an ending goes with its ending. A name in
    hiragana counts too (``_kana_words``).
    """
    from config.prompts.prompts_task_tools import (
        ASK_ROUTE_CUES,
        ASK_ROUTE_NEUTRAL_WORDS,
        ASK_ROUTE_PLATFORM_ALIASES,
    )
    from nekopower.host.orchestrator import content_tokens

    def hangul(char: str) -> bool:
        return "\uac00" <= char <= "\ud7a3"

    def spelled(char: str) -> bool:
        # Letters of the scripts written with spaces between words.
        return char.isalpha() and (char < "\u1100" or "\u1e00" <= char <= "\u1fff")

    patterns = [pattern for kind in ASK_ROUTE_CUES.values() for pattern in kind]
    for platform in {item.casefold() for item in platforms if item} | set(ASK_ROUTE_PLATFORM_ALIASES):
        patterns.extend(_platform_patterns(platform))
    patterns.extend(ASK_ROUTE_NEUTRAL_WORDS)
    gone = [False] * len(description)
    for pattern in patterns:
        for match in re.finditer(pattern, description, re.IGNORECASE):
            start, end = match.span()
            if start == end:
                continue
            if spelled(description[start]):
                while start > 0 and spelled(description[start - 1]):
                    start -= 1
            for same in (spelled, hangul):
                if same(description[end - 1]):
                    while end < len(description) and same(description[end]):
                        end += 1
            gone[start:end] = [True] * (end - start)
    left = "".join(" " if out else char for char, out in zip(description, gone, strict=True))
    # Marked and not blank there: what follows a word taken out is still attached to it.
    marked = "".join("|" if out else char for char, out in zip(description, gone, strict=True))
    return (content_tokens(left) - _joints(left)) | _kana_words(marked)


def candidate_tokens(candidate: Candidate) -> frozenset[str]:
    """Return what a candidate is matched by: the words of what is known of it, its kind and its platform."""
    from nekopower.host.selection import token_set

    tokens = set(token_set(candidate.text()))
    tokens.add(_KIND_TOKEN + candidate.kind)
    if candidate.platform:
        tokens.add(_PLATFORM_TOKEN + candidate.platform.casefold())
    return frozenset(tokens)


def rank(description: str, candidates: list[Candidate]) -> list[Ranked]:
    """Return every candidate with how well the description matches it, the best first.

    The score is the share of the description's words that occur in what is
    known of a candidate, each word weighed by how few candidates have it
    (as BM25 weighs them; see ``orchestrator.rank``). Words no candidate has
    are left out of the share: they tell no candidate from another. They
    still count in ``named``: a candidate that has none of the description's
    own words (``own_words``) is not who or what it names, and neither is
    one that lacks any of the names in hiragana, whatever else it shares
    with it. Ties go to the
    session last in use.

    A kind of session or a chat platform the description names is more
    than a word. Those it names are hard constraints, any one of each will
    do: a candidate of none of the kinds named, or on none of the platforms
    named, does not meet the description (``meets``) whatever else it
    shares with it, also when no candidate is on such a platform at all.
    In the score the kinds named count as one word, and the platforms as
    another.
    """
    import math

    from nekopower.host.selection import token_set

    if not candidates:
        return []
    documents = [candidate_tokens(candidate) for candidate in candidates]
    platforms = {candidate.platform for candidate in candidates}
    words = description_tokens(description, platforms)
    required = cue_tokens(description, platforms)
    own = own_words(description, platforms)
    # A name in hiragana is no content token: it is looked for as a whole, never by its pairs
    # (one of two characters is itself a pair, found in any longer name).
    kana = {word for word in own if re.fullmatch("[ぁ-ゖ][ぁ-ゖー]+", word)}
    having = [{name for name in kana if _has_kana_name(name, candidate.text())} for candidate in candidates]
    barred: set[int] = set()
    for name in kana:
        # The "to" before one may be its first character ("Sato Tomomi", not "Sato and Momi").
        # A session has the name too where it has all of that, the family name included. With a
        # "Momi" and any "Tomomi" there it does not tell which is meant: no other session is asked
        # then. The scores stay as they are: a lower one would put another session further ahead.
        whole = re.findall(rf"[^\Wぁ-ゖ]+と{re.escape(name)}", description)
        if not whole:
            continue
        texts = [candidate.text() for candidate in candidates]
        unsure = any(name in found for found in having) and any(_has_kana_name("と" + name, text) for text in texts)
        for index, text in enumerate(texts):
            if any(_has_kana_name(item, text) for item in whole):
                having[index].add(name)
            elif unsure:
                barred.add(index)
    documents = [(tokens - kana) | found for tokens, found in zip(documents, having, strict=True)]
    words |= own
    # A character's name is in what is known of all her sessions: "YUI's chat with Bob" is
    # not matched by YUI alone. Where it is all the description says, it does tell them apart.
    called = "\n".join(candidate.session.lanlan_name for candidate in candidates)
    own = own - (token_set(called) - kana) - {name for name in kana if _has_kana_name(name, called)} or own
    count = len(documents)
    weights: dict[str, float] = {}
    for token in words:
        have = sum(1 for tokens in documents if token in tokens)
        if have:
            weights[token] = math.log((count - have + 0.5) / (have + 0.5) + 1.0)
    # The kinds a description names count as one word, and so do its platforms: any one of
    # them will do (``meets``), so a candidate of one kind is not short of the other's weight.
    slots: dict[str, list[str]] = {}
    for token in weights:
        prefix = next((item for item in (_KIND_TOKEN, _PLATFORM_TOKEN) if token.startswith(item)), token)
        slots.setdefault(prefix, []).append(token)
    total = sum(max(weights[token] for token in group) for group in slots.values())
    ranked: list[Ranked] = []
    for index, (candidate, tokens) in enumerate(zip(candidates, documents, strict=True)):
        shared = [token for token in weights if token in tokens]
        got = sum(
            max((weights[token] for token in group if token in tokens), default=0.0) for group in slots.values()
        )
        score = got / total if total > 0 else 0.0
        ranked.append(
            Ranked(
                candidate=candidate,
                score=score,
                hits=len(shared),
                meets=meets(required, tokens),
                named=index not in barred and (not own or bool(own & tokens)) and (own & kana) <= tokens,
                shares=bool(own & tokens),
            )
        )
    ranked.sort(
        key=lambda item: (item.meets, item.score, item.hits, item.candidate.session.last_active_at), reverse=True
    )
    return ranked


def settle(ranked: list[Ranked]) -> Candidate | None:
    """Return the candidate the description settles on, or None when it does not settle it.

    The best of those that meet the description, when it has any of the
    description's own words, holds enough of all its words and is well ahead
    of the next: of those that meet it too, and of any other that has some of
    its own words. One that has only the platform or only the kind ("the QQ
    group": a private chat on QQ) is no rival, however rare that word is.
    """
    best = next((item for item in ranked if item.meets), None)
    if best is None or best.hits == 0 or not best.named:
        return None
    runner_up = max((item.score for item in ranked if item is not best and (item.meets or item.shares)), default=0.0)
    if best.score >= settings.ASK_TASK_AGENT_ROUTE_MIN_SCORE and best.score - runner_up >= settings.ASK_TASK_AGENT_ROUTE_MARGIN:
        return best.candidate
    return None


def shortlist(ranked: list[Ranked], limit: int) -> list[Candidate]:
    """Return the candidates to choose from when the description settles on none, the best score first.

    Not those that meet it before all others: "the one building the QQ bot"
    names a platform and means a task, which any number of QQ groups meet
    better. Nor by score alone: several tasks may share more words with "the
    QQ group where we talk about the parser" than that group does. So a few
    places are kept for each: for those that meet the description, and for
    those that do not but have some of its own words.
    """
    matched = sorted((item for item in ranked if item.hits > 0), key=lambda item: item.score, reverse=True)
    each = settings.ASK_TASK_AGENT_ROUTE_CANDIDATES_EACH
    kept = [
        *[item for item in matched if item.meets][:each],
        *[item for item in matched if not item.meets and item.shares][:each],
    ]
    taken = {id(item) for item in kept}
    chosen = [*kept, *(item for item in matched if id(item) not in taken)][:limit]
    chosen.sort(key=lambda item: item.score, reverse=True)
    return [item.candidate for item in chosen]


def _shown_name(session: Session) -> str:
    """Return a session's name as it is put in what she is told outside the frame: one line, short."""
    from utils.tokenize import truncate_to_tokens

    return truncate_to_tokens(" ".join(str(session.name or session.id).split()), settings.ASK_TASK_AGENT_CANDIDATE_MAX_TOKENS)


def _described(candidate: Candidate, lang: str) -> str:
    """Return what a session is: its kind, and for an external chat its platform and the chat's name.

    The chat's name is outsiders' text: this goes inside the frame only.
    """
    from config.prompts.prompts_task_tools import ASK_TOOL_SESSION_KINDS
    from nekopower.host.task_brain import _texts as localized
    from utils.tokenize import truncate_to_tokens

    kinds = localized(ASK_TOOL_SESSION_KINDS, lang)
    whole = " ".join(candidate.chat.split())
    chat = truncate_to_tokens(whole, settings.ASK_TASK_AGENT_CHAT_NAME_MAX_TOKENS)
    if chat != whole:
        chat += "…"
    return " ".join(kinds[candidate.kind].format(platform=candidate.platform, chat=chat).split())


def _about(candidate: Candidate) -> str:
    """Return what a session is about, in a few words of its card."""
    s = candidate.session
    return s.title or s.duty or (candidate.lately[0] if candidate.lately and candidate.kind == "task" else "")


def _platform_and_type(channel_kind: str) -> tuple[str, str]:
    """``ext_qq_group`` gives ``("qq", "group")``; anything else ``("", "")``."""
    if not channel_kind.startswith("ext_"):
        return "", ""
    platform, _sep, chat_type = channel_kind[len("ext_") :].rpartition("_")
    return platform, chat_type


class MainAsk:
    """Find the session she means, check that it may be asked, count it, and have a copy of it answer."""

    def __init__(self, *, ledger: Any, task_agents: Any, governance: Any = None) -> None:
        self._ledger = ledger
        self._task_agents = task_agents
        self._governance = governance

    async def ask(self, target: str, question: str, *, lang: str = "en", lanlan_name: str = "") -> MainAskAnswer:
        """Answer one ``ask_task_agent`` call. Never raises for what she asked: every outcome is a text for her."""
        from utils.tokenize import atruncate_to_tokens

        started = time.monotonic()
        words = _texts(lang)
        clean_question = str(question or "").strip()
        clean_target = " ".join(str(target or "").split())
        if not clean_question:
            return self._done(MainAskAnswer(REFUSED, words["empty_question"], "empty_question"), started)
        if not clean_target:
            return self._done(MainAskAnswer(REFUSED, words["empty_target"], "empty_target"), started)
        clean_question = await atruncate_to_tokens(clean_question, settings.ASK_TASK_AGENT_QUESTION_MAX_TOKENS)
        clean_target = await atruncate_to_tokens(clean_target, settings.ASK_TASK_AGENT_TARGET_MAX_TOKENS)

        found = await self._find(clean_target, words, lang, lanlan_name)
        if isinstance(found, MainAskAnswer):
            return self._done(found, started)
        return self._done(await self._ask(found, clean_question, words, lang), started)

    # -- finding the session ------------------------------------------------

    async def _find(self, target: str, words: dict[str, str], lang: str, asker: str = "") -> Candidate | MainAskAnswer:
        bindings = {item.session_id: item for item in await self._ledger.list_channel_bindings()}
        shown_as = await self._ledger.channel_display_names()
        # One the user has in another program is the user's own: it is not known here, as it is not to a task agent.
        known = await self._ledger.sessions_named(target)
        named = [item for item in known if item.kind != SESSION_KIND_OUTSIDE]
        refused: MainAskAnswer | None = None
        if named:
            # An id or a name: settled, unless the name is that of several.
            looked: list[tuple[Session, Candidate | str]] = [
                (session, await self._candidate(session, bindings, shown_as, asker=asker)) for session in named
            ]
            askable = [item for _session, item in looked if isinstance(item, Candidate)]
            # Not so of one found by how its id begins.
            by_name = all(item.name == target for item in named)
            if len(askable) == 1 and (by_name or len(named) == 1):
                return askable[0]
            if askable:
                # Also the only one that may be asked, where what she said is a name of one and how
                # the id of another begins: that other may be the one she means.
                return self._candidates(askable, words, lang, "ambiguous_name")
            session, reason = looked[0]
            if reason == "other_main":
                # Another character's main conversation: what it is called and its id are not
                # told back; she hears what she asked for, refused.
                shown = " ".join(target.split())
                refused = MainAskAnswer(REFUSED, words["other_main"].format(name=shown), "other_main")
            else:
                refused = self._refusal(session, str(reason), words)
            if not by_name:
                # By its id, or how that begins: this one is meant and no other.
                return refused
            # By its name only: a title or a chat's name may be the very same, and is looked for below.
        pool = await self._pool(bindings, shown_as, asker)
        if not pool and refused is None:
            return MainAskAnswer(REFUSED, words["nothing"], "nothing")
        wanted = target.casefold()
        same = [candidate for candidate in pool if wanted in candidate.names()]
        if same:
            # Equal to a title or a chat's name (an id or a session's own name was settled above):
            # that is a description too, and a kind or platform it names must be met, as in ``rank``.
            required = cue_tokens(target, {candidate.platform for candidate in pool})
            same = [candidate for candidate in same if meets(required, candidate_tokens(candidate))]
        if len(same) == 1:
            return same[0]
        if same:
            return self._candidates(same, words, lang, "ambiguous_name")
        if refused is not None:
            # Nothing else is called exactly so. What only resembles it is not what she named.
            return refused
        ranked = await asyncio.to_thread(rank, target, pool)
        chosen = settle(ranked)
        if chosen is not None and len(named) == len(known) and not await self._called_elsewhere(target):
            return chosen
        # Also where she named one the user has in another program: what only resembles that is
        # not asked in its place, and what it is she named is not said.
        matched = shortlist(ranked, settings.ASK_TASK_AGENT_ROUTE_CANDIDATES)
        met = any(item.meets and item.hits > 0 for item in ranked)
        # Nothing matched at all: the sessions last in use, for her to choose from.
        shown = matched or pool
        return self._candidates(shown, words, lang, "ambiguous" if met else "no_match")

    async def _called_elsewhere(self, target: str) -> bool:
        """Whether a session the user has in another program is called so, by its name or its card's title, ignoring case."""
        rows = await self._ledger.find_sessions(
            kinds=[SESSION_KIND_OUTSIDE], limit=settings.ASK_TASK_AGENT_ROUTE_CHATS, commissions_each=0
        )
        return any(target.casefold() in Candidate(row.session, "task").names() for row in rows)

    async def _pool(
        self, bindings: dict[str, Any], shown_as: dict[tuple[str, str], str], asker: str = ""
    ) -> list[Candidate]:
        """Return the sessions a description is matched with.

        Task sessions and external chats apart, and of either only those that may be asked: none
        that may not, and none of the other sort, crowds out one that has been quiet for a while.
        The chats go by their bindings, so what was replaced for its chat is not among them.
        """

        def keep(session: Session) -> bool:
            return session.status != "cleared" and not self._task_agents.runtime_capabilities(session.runtime).owns_transcript

        chats = [item.session_id for item in bindings.values() if _platform_and_type(str(item.channel_kind or ""))[0]]
        rows = [
            *await self._ledger.find_sessions(
                kinds=[kind for kind in _ASKABLE_KINDS if kind != SESSION_KIND_DIALOGUE],
                keep=keep, alive=True, limit=settings.ASK_TASK_AGENT_ROUTE_POOL, commissions_each=3,
            ),
            *await self._ledger.find_sessions(
                kinds=[SESSION_KIND_DIALOGUE], ids=chats,
                keep=keep, alive=True, limit=settings.ASK_TASK_AGENT_ROUTE_CHATS, commissions_each=3,
            ),
        ]
        pool: list[Candidate] = []
        for row in rows:
            found = await self._candidate(row.session, bindings, shown_as, commissions=row.commissions, asker=asker)
            if isinstance(found, Candidate):
                pool.append(found)
        # Of both sorts together, the ones last in use first: several of one name are shown in this order.
        pool.sort(key=lambda item: item.session.last_active_at, reverse=True)
        return pool

    async def _candidate(
        self,
        session: Session,
        bindings: dict[str, Any],
        shown_as: dict[tuple[str, str], str],
        *,
        commissions: tuple[Any, ...] | None = None,
        asker: str = "",
    ) -> Candidate | str:
        """Return the session as a candidate, or why it may not be asked (a key of ``ASK_TOOL_RESULTS``)."""
        if session.kind not in _ASKABLE_KINDS:
            return "copy"
        if session.status == "cleared":
            return "cleared"
        # Whatever keeps its own record (dsh, a third-party driver, one no longer installed) cannot be copied.
        if self._task_agents.runtime_capabilities(session.runtime).owns_transcript:
            return "other_runtime"
        kind, platform, chat = "task", "", ""
        if session.kind == SESSION_KIND_DIALOGUE:
            binding = bindings.get(session.id)
            if binding is None:
                # Replaced for its chat (when what it may remember was narrowed): the new one is asked.
                return "rotated"
            platform, chat_type = _platform_and_type(str(binding.channel_kind or ""))
            if not platform:
                # The dialogue session of a main conversation (``channel_kind`` ``main``): her own, or
                # that of another character, which is not a task agent's nor an external chat's.
                own = not asker or str(session.lanlan_name or "") == asker
                return "self" if own else "other_main"
            kind = "dm" if chat_type == "dm" else "group"
            chat = shown_as.get((platform, str(binding.session_key or ""))) or str(binding.session_key or "")
        if not await self._ledger.session_alive(session):
            return "expired"
        if commissions is None:
            last = await self._ledger.last_commission(session.id)
            commissions = (last,) if last is not None else ()
        lately = tuple(str(item.title or "") for item in commissions if item is not None and item.title)
        return Candidate(session=session, kind=kind, platform=platform, chat=chat, lately=lately)

    def _refusal(self, session: Session, reason: str, words: dict[str, str]) -> MainAskAnswer:
        text = words.get(reason) or words["failed"]
        return MainAskAnswer(
            REFUSED,
            text.format(name=_shown_name(session)),
            reason,
            session_id=session.id,
        )

    def _candidates(self, shown: list[Candidate], words: dict[str, str], lang: str, reason: str) -> MainAskAnswer:
        from config.prompts.prompts_nekopower_sessions import frame
        from utils.tokenize import truncate_to_tokens

        lines: list[str] = []
        for candidate in shown[: settings.ASK_TASK_AGENT_ROUTE_CANDIDATES]:
            s = candidate.session
            # The id whole (she asks again with it), then what tells the sessions apart, the rest last.
            line = " · ".join(part for part in (_described(candidate, lang), s.lanlan_name, s.name, _about(candidate)) if part)
            line = truncate_to_tokens(" ".join(line.split()), settings.ASK_TASK_AGENT_CANDIDATE_MAX_TOKENS)
            lines.append(f"{s.id} · {line}")
        nonce = secrets.token_hex(8)
        text = frame(words["candidates"].format(nonce=nonce), "\n".join(lines), nonce)
        return MainAskAnswer(CANDIDATES, text, reason)

    # -- asking -------------------------------------------------------------

    async def _limit(self) -> int:
        cap = int(settings.MAIN_ASK_TASK_AGENT_PER_HOUR)
        effective = getattr(self._governance, "effective_limit", None)
        if callable(effective):
            try:
                cap = int(await effective("ask_task_agent_max_per_hour", scope_key="global"))
            except Exception:  # noqa: BLE001 - fall back to the default
                logger.warning("[ask_task_agent] reading the hourly limit failed; using the default", exc_info=True)
        return max(1, cap)

    async def _ask(self, chosen: Candidate, question: str, words: dict[str, str], lang: str) -> MainAskAnswer:
        from config.prompts.prompts_nekopower_sessions import frame
        from nekopower.host.service import HostShuttingDown
        from nekopower.runtime.session import SessionError
        from utils.tokenize import atruncate_to_tokens, truncate_to_tokens

        session = chosen.session
        name = _shown_name(session)
        available, _why = await self._task_agents.available(session)
        if not available:
            return MainAskAnswer(REFUSED, words["unavailable"].format(name=name), "unavailable", session_id=session.id)
        cap = await self._limit()
        counted, _refusal, wait = await self._ledger.main_ask_record_and_check(
            to_session=session.id, question=question, max_per_hour=cap
        )
        if counted is None:
            minutes = max(1, int(-(-float(wait) // 60)))
            return MainAskAnswer(
                RATE_LIMITED,
                words["rate_limit"].format(limit=cap, minutes=minutes),
                "hourly_limit",
                session_id=session.id,
            )
        if not await self._still_bound(chosen):
            # Its chat went on in a new session while this was looked up: the old record is not read.
            await self._ledger.void_main_ask(counted, "rotated")
            return MainAskAnswer(REFUSED, words["rotated"].format(name=name), "rotated", session.id)
        timeout = float(settings.ASK_TASK_AGENT_ANSWER_TIMEOUT_SECONDS)
        try:
            result = await asyncio.wait_for(
                self._task_agents.side_ask(
                    session.id,
                    question,
                    allow_tools=False,
                    timeout=timeout,
                    max_turns=1,
                    max_output_tokens=settings.ASK_TASK_AGENT_COPY_MAX_OUTPUT_TOKENS,
                    end_at_output_limit=True,
                ),
                timeout + 2.0,
            )
        except asyncio.TimeoutError:
            return MainAskAnswer(TIMED_OUT, words["timeout"].format(name=name), "timeout", session.id, 1)
        except HostShuttingDown:
            await self._ledger.void_main_ask(counted, "host_shutting_down")
            return MainAskAnswer(FAILED, words["failed"].format(name=name), "host_shutting_down", session.id)
        except LookupError:
            # No record to copy: nothing was asked, nothing is counted.
            await self._ledger.void_main_ask(counted, "no_record")
            return MainAskAnswer(REFUSED, words["no_record"].format(name=name), "no_record", session.id)
        except (RuntimeError, ValueError) as exc:
            # Turned down before any model was called (no model, a spent budget or quota, another runtime):
            # every RuntimeError and ValueError ``side_ask`` raises today is raised before it prompts the copy.
            # One raised after a model call would be given back here; keep it that way when changing side_ask.
            await self._ledger.void_main_ask(counted, "refused")
            logger.info("[ask_task_agent] side_ask refused session=%s (%s)", session.id, type(exc).__name__)
            return MainAskAnswer(FAILED, words["failed"].format(name=name), "side_ask_refused", session.id)
        except (OSError, SessionError) as exc:
            # The copy could not be made or opened (a temporary directory, the record, the runtime session):
            # ``side_ask`` raises these only before it prompts the copy, so no model was called.
            await self._ledger.void_main_ask(counted, "not_opened")
            logger.warning("[ask_task_agent] side_ask could not open a copy session=%s (%s)", session.id, type(exc).__name__)
            return MainAskAnswer(FAILED, words["failed"].format(name=name), "copy_not_opened", session.id)
        except Exception as exc:  # noqa: BLE001 - every outcome is a text for her, never a server error
            logger.warning("[ask_task_agent] side_ask failed session=%s (%s)", session.id, type(exc).__name__)
            return MainAskAnswer(FAILED, words["failed"].format(name=name), "side_ask_error", session.id, 1)
        answer = str((result or {}).get("answer") or (result or {}).get("text") or "").strip()
        error = str((result or {}).get("error") or "")
        cancelled = bool((result or {}).get("cancelled"))
        if cancelled and "timed out" in error:
            return MainAskAnswer(TIMED_OUT, words["timeout"].format(name=name), "timeout", session.id, 1)
        if (error or cancelled) and (result or {}).get("model_attempted") is False:
            # Stopped before the model was called (its session closed, a quota ran out). Only said
            # so outright: where it is not known, the count stays.
            await self._ledger.void_main_ask(counted, "not_called")
            return MainAskAnswer(FAILED, words["failed"].format(name=name), "model_not_called", session.id)
        if error or cancelled:
            # Cut off midway (a model error, a budget or quota that stopped it): what came before is
            # not what that session would say, and is not handed on as if it were. The model was
            # called, or may have been, so it stays counted. One that only ran to the output cap is no such case
            # (``truncated``, no error): it is handed on, said to be cut.
            reason = "partial_answer" if answer else "side_ask_error"
            return MainAskAnswer(FAILED, words["failed"].format(name=name), reason, session.id, 1)
        if not answer:
            return MainAskAnswer(FAILED, words["no_answer"].format(name=name), "no_answer", session.id, 1)
        whole = answer
        answer = await atruncate_to_tokens(whole, settings.ASK_TASK_AGENT_ANSWER_MAX_TOKENS)
        cut = bool((result or {}).get("truncated")) or answer != whole
        # The last look, after the last await before the answer is handed on: rotated at any moment
        # until now, what the copy read is the replaced session's, and is not handed on. The model
        # was called, so the count stays (only what called no model is given back).
        if not await self._still_bound(chosen):
            return MainAskAnswer(REFUSED, words["rotated"].format(name=name), "rotated", session.id, 1)
        nonce = secrets.token_hex(8)
        # Which session answered goes first inside the frame, so that she can tell when it is not
        # the one that was meant. Not in the intro: a chat's name is outsiders' text.
        about = _about(chosen) if chosen.kind == "task" else ""
        who = " · ".join(part for part in (_described(chosen, lang), session.lanlan_name, about) if part)
        who = truncate_to_tokens(" ".join(who.split()), settings.ASK_TASK_AGENT_CANDIDATE_MAX_TOKENS)
        intro = words["answer"].format(name=name, nonce=nonce) + words["answer_from"]
        if cut:
            intro += words["answer_cut"]
        text = frame(intro, f"{who}\n{answer}", nonce)
        return MainAskAnswer(ANSWERED, text, "", session.id, 1, external=chosen.kind in ("group", "dm"))

    async def _still_bound(self, chosen: Candidate) -> bool:
        """Whether a chat's dialogue session is still the one bound to its chat; always True for a task session."""
        if chosen.session.kind != SESSION_KIND_DIALOGUE:
            return True
        binding = await self._ledger.get_channel_binding_by_session(chosen.session.id)
        return binding is not None and binding.session_id == chosen.session.id

    @staticmethod
    def _done(answer: MainAskAnswer, started: float) -> MainAskAnswer:
        logger.info(
            "[ask_task_agent] status=%s reason=%s session=%s model_calls=%d elapsed=%.2fs",
            answer.status,
            answer.reason or "-",
            answer.session_id or "-",
            answer.model_calls,
            time.monotonic() - started,
        )
        return answer
