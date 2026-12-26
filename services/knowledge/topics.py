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

"""Optional schema-v1 tags for multilingual cards and ambiguous names."""

from __future__ import annotations

import re
from functools import lru_cache
from typing import TYPE_CHECKING, Collection, Iterable, Mapping, Sequence

from config.prompts._locale import normalize_prompt_locale
from .text import is_spaceless_char, strict_surface, title_key

if TYPE_CHECKING:
    from .store import StoredEntry, TaggedEntry


_WHOLE_NAME = "match:whole-name"
_SENTENCE_START = "match:sentence-start"
_SENTENCE_PREFIX = "match:sentence-prefix:"
_SENTENCE_PREFIXES = "match:sentence-prefixes:"
_LEAD_INS = "match:lead-ins:"
_LOCALE = r"[a-z]{2,3}(?:-[a-z0-9]{1,8})*"
_TRANSLATION = re.compile(rf"translation:([a-z0-9][a-z0-9._-]*):({_LOCALE})", re.ASCII)
_CHOICE = re.compile(r"match:choice(?:s|-stem)?:([a-z0-9][a-z0-9._-]*):(.+)", re.ASCII)
_ACTION = "match:action:"
_UNLESS_FOLLOWED = "match:unless-followed-by:"
_UNLESS_PRECEDED = "match:unless-preceded-by:"


def content_tags(tags: Sequence[str]) -> Iterable[str]:
    """Retrieval metadata does not contribute keywords to the card."""
    for tag in tags:
        key = tag.lower()
        if (key in {_WHOLE_NAME, _SENTENCE_START} or _TRANSLATION.fullmatch(key)
                or _CHOICE.fullmatch(key)
                or key.startswith((_ACTION, _UNLESS_FOLLOWED, _UNLESS_PRECEDED, _SENTENCE_PREFIX, _SENTENCE_PREFIXES, _LEAD_INS))):
            continue
        yield tag


def whole_names_only(tags: Sequence[str]) -> bool:
    return any(tag.lower() == _WHOLE_NAME for tag in tags)


def translation(tags: Sequence[str]) -> tuple[str, str] | None:
    editions = {m.groups() for tag in tags if (m := _TRANSLATION.fullmatch(tag.lower()))}
    return editions.pop() if len(editions) == 1 else None


def translation_names(
    cards: Iterable[tuple[str, Sequence[str], Sequence[str]]],
) -> tuple[dict[str, tuple[str, str]], dict[str, tuple[str, str]]]:
    """Map title keys and unambiguous aliases to editions within a pack."""
    titles = set()
    editions = {}
    aliases: dict[str, set[tuple[str, str]]] = {}
    for key, tags, names in cards:
        titles.add(key)
        if edition := translation(tags):
            editions[key] = edition
            for name in names:
                aliases.setdefault(title_key(name), set()).add(edition)
    unique = {key: next(iter(found)) for key, found in aliases.items()
              if len(found) == 1 and (key not in titles or editions.get(key) in found)}
    return editions, unique


@lru_cache(maxsize=512)
def choice_group(tags: tuple[str, ...]) -> str | None:
    groups = {m[1] for tag in tags if (m := _CHOICE.fullmatch(tag.lower()))}
    if len(groups) == 1 and any(tag.lower().startswith(_ACTION) and tag[len(_ACTION):].strip() for tag in tags):
        return groups.pop()
    return None


@lru_cache(maxsize=512)
def _choice_prefixes(tags: tuple[str, ...]) -> tuple[tuple[str, ...], tuple[str, ...]]:
    lead_ins = []
    prefixes = []
    for tag in tags:
        key = strict_surface(tag)
        if key.startswith(_LEAD_INS):
            lead_ins.extend(key[len(_LEAD_INS):].split("|"))
        elif key.startswith(_SENTENCE_PREFIX):
            prefixes.append(key[len(_SENTENCE_PREFIX):])
        elif key.startswith(_SENTENCE_PREFIXES):
            prefixes.extend(key[len(_SENTENCE_PREFIXES):].split("|"))
    return (tuple(p.strip() for p in lead_ins if p.strip()),
            tuple(p.strip() for p in prefixes if p.strip()))


def prefixed_choice_names(text: str, members: Mapping[int, tuple[str, ...]]) -> dict[str, set[int]]:
    """Remainders eligible for a whole-name lookup after an authored opening."""
    def strip_prefixes(value: str, prefixes: tuple[str, ...]) -> set[str]:
        return {rest for p in prefixes if value.startswith((p + ",", p + " "))
                and (rest := value[len(p) + 1:].strip())}

    names: dict[str, set[int]] = {}
    for i, tags in members.items():
        lead_ins, prefixes = _choice_prefixes(tags)
        after_lead = strip_prefixes(text, lead_ins)
        candidates = after_lead | strip_prefixes(text, prefixes)
        for rest in after_lead:
            candidates.update(strip_prefixes(rest, prefixes))
        for name in candidates:
            names.setdefault(name, set()).add(i)
    return names


@lru_cache(maxsize=512)
def _choice_phrases(tags: tuple[str, ...]) -> tuple[tuple[re.Pattern, ...], re.Pattern | None, re.Pattern | None] | None:
    """Adjacent authored literals only. Neither part can match a message alone."""
    cues = [m for tag in tags if (m := _CHOICE.fullmatch(strict_surface(tag)))]
    actions = [key.removeprefix(_ACTION).strip() for tag in tags if (key := strict_surface(tag)).startswith(_ACTION)]

    def literals_with_boundaries(literals: Iterable[str], *, korean_stems: Collection[str] = ()) -> list[str]:
        forms = []
        for word in sorted(set(filter(None, literals)), key=lambda word: (-len(word), word)):
            start = r"(?<!\w)" if word[0].isalnum() and not is_spaceless_char(word[0]) else ""
            end = r"(?!\w)" if word[-1].isalnum() and not is_spaceless_char(word[-1]) else ""
            if word in korean_stems and "가" <= word[-1] <= "힣":
                end = r"[가-힣]*" + end
            forms.append(start + re.escape(word) + end)
        return forms

    stems = {m[2].strip() for m in cues if m[0].startswith("match:choice-stem:")}
    literals = []
    for cue in cues:
        forms = cue[2].split("|") if cue[0].startswith("match:choices:") else [cue[2]]
        literals.extend(word.strip() for word in forms)
    cue_forms = literals_with_boundaries(literals, korean_stems=stems)
    action_forms = literals_with_boundaries(actions)
    if not cue_forms or not action_forms:
        return None
    # Keep first literals separate: two different splits at the same start
    # can have different ends. Within each split the longest ending wins.
    pairs = [f"{first} ?(?:{'|'.join(second)})"
             for firsts, second in ((cue_forms, action_forms), (action_forms, cue_forms))
             for first in firsts]
    suffixes = literals_with_boundaries(key[len(_UNLESS_FOLLOWED):].strip() for tag in tags
                                      if (key := strict_surface(tag)).startswith(_UNLESS_FOLLOWED))
    prefix = ""
    if any(tag.lower() == _SENTENCE_START for tag in tags):
        prefix = r"(?:^|(?<=[.!?。！？]) ?)"
        for openings in _choice_prefixes(tags):
            forms = literals_with_boundaries(openings)
            if forms:
                prefix += rf"(?:(?:{'|'.join(forms)})(?:, ?| ))?"
    suffix = re.compile(f" ?(?:{'|'.join(suffixes)})") if suffixes else None
    preceding = literals_with_boundaries(key[len(_UNLESS_PRECEDED):].strip() for tag in tags
                                         if (key := strict_surface(tag)).startswith(_UNLESS_PRECEDED))
    before = re.compile(rf"(?:{'|'.join(preceding)}) ?\Z") if preceding else None
    return tuple(re.compile(prefix + pair) for pair in pairs), before, suffix


def resolve_choices(
    text: str, members: Mapping[int, tuple[str, ...]], exact: set[int],
) -> tuple[set[int], set[int]]:
    """Resolve one pack's choice group, including unavailable alternatives as guards."""
    winners = members.keys() & exact
    directions = {edition[0] if (edition := translation(members[i])) else i for i in winners}
    if len(directions) == 1:
        return winners, members.keys() - winners
    winners.clear()
    spans: dict[tuple[int, int], set[int]] = {}
    for i, tags in members.items():
        phrases = _choice_phrases(tags)
        if not phrases:
            continue
        patterns, before, suffix = phrases
        ends: dict[int, int] = {}
        for pattern in patterns:
            for match in pattern.finditer(text):
                start, end = match.span()
                ends[start] = max(ends.get(start, 0), end)
        for start, end in ends.items():
            if before and before.search(text, 0, start):
                continue
            if suffix and suffix.match(text, end):
                continue
            spans.setdefault((start, end), set()).add(i)

    # Ignore a shorter cue contained in a longer one. Crossing phrases
    # support only cards they agree on; independent requests can select both.
    active: set[int] = set()
    right = -1
    for (start, end), owners in sorted(spans.items(), key=lambda item: (item[0][0], -item[0][1])):
        if end <= right:
            continue
        if start >= right:
            winners.update(active)
            active = owners
        else:
            active = active.intersection(owners)
        right = end
    winners.update(active)
    return winners, members.keys() - winners


def _chinese_script(locale: str) -> str:
    """Prefer an explicit script over the region when both are present."""
    language, _, rest = locale.partition("-")
    if language != "zh":
        return ""
    subtag = rest.partition("-")[0]
    if subtag in {"hant", "tw", "hk", "mo"}:
        return "hant"
    if subtag in {"", "hans", "cn", "sg"}:
        return "hans"
    return ""


class TopicGroups:
    """Unannotated cards are independent. Topic identifiers are local to a pack."""

    def __init__(self, entries: Mapping[int, StoredEntry | TaggedEntry]):
        self._keys: dict[int, tuple[str, str]] = {}
        self._locales: dict[int, str] = {}
        for i, entry in entries.items():
            edition = translation(entry.tags)
            if edition:
                topic, locale = edition
                self._keys[i] = (entry.pack_id, topic)
                self._locales[i] = locale

    def key(self, i: int) -> int | tuple[str, str]:
        return self._keys.get(i, i)

    def representatives(self, ranked: Iterable[int], language: str | None = None) -> list[int]:
        """Rank by the first hit per topic, choose only among qualified editions."""
        if not self._keys:
            return list(ranked)
        locale = (language or "").strip().lower().replace("_", "-")
        if locale and not re.fullmatch(_LOCALE, locale):
            locale = normalize_prompt_locale(locale, simplified="zh-CN").lower()  # Steam language names
        base = locale.partition("-")[0]
        script = _chinese_script(locale)
        selected: dict[int | tuple[str, str], int] = {}
        preferences: dict[int | tuple[str, str], tuple[bool, bool, bool]] = {}
        for i in ranked:
            topic = self.key(i)
            edition = self._locales.get(i, "")
            preference = (edition == locale, bool(script) and _chinese_script(edition) == script,
                          edition.partition("-")[0] == base)
            if topic not in selected or preference > preferences[topic]:
                selected[topic] = i
                preferences[topic] = preference
        return list(selected.values())
