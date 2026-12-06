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
from typing import TYPE_CHECKING, Iterable, Mapping, Sequence

from config.prompts._locale import normalize_prompt_locale
from .text import is_cjk_token, strict_surface

if TYPE_CHECKING:
    from .store import StoredEntry


_WHOLE_NAME = "match:whole-name"
_SENTENCE_START = "match:sentence-start"
_SENTENCE_PREFIX = "match:sentence-prefix:"
_LOCALE = r"[a-z]{2,3}(?:-[a-z0-9]{1,8})*"
_TRANSLATION = re.compile(rf"translation:([a-z0-9][a-z0-9._-]*):({_LOCALE})", re.ASCII)
_CHOICE = re.compile(r"match:choice:([a-z0-9][a-z0-9._-]*):(.+)", re.ASCII)
_ACTION = "match:action:"
_UNLESS_FOLLOWED = "match:unless-followed-by:"


def content_tags(tags: Sequence[str]) -> Iterable[str]:
    """Retrieval metadata does not contribute keywords to the card."""
    for tag in tags:
        key = tag.lower()
        if (key in {_WHOLE_NAME, _SENTENCE_START} or _TRANSLATION.fullmatch(key)
                or _CHOICE.fullmatch(key) or key.startswith((_ACTION, _UNLESS_FOLLOWED, _SENTENCE_PREFIX))):
            continue
        yield tag


def whole_names_only(tags: Sequence[str]) -> bool:
    return any(tag.lower() == _WHOLE_NAME for tag in tags)


def translation(tags: Sequence[str]) -> tuple[str, str] | None:
    editions = {m.groups() for tag in tags if (m := _TRANSLATION.fullmatch(tag.lower()))}
    return editions.pop() if len(editions) == 1 else None


@lru_cache(maxsize=512)
def choice_group(tags: tuple[str, ...]) -> str | None:
    groups = {m[1] for tag in tags if (m := _CHOICE.fullmatch(tag.lower()))}
    if len(groups) == 1 and any(tag.lower().startswith(_ACTION) and tag[len(_ACTION):].strip() for tag in tags):
        return groups.pop()
    return None


@lru_cache(maxsize=512)
def _choice_phrases(tags: tuple[str, ...]) -> re.Pattern | None:
    """Adjacent authored literals only. Neither part can match a message alone."""
    cues = [m.groups() for tag in tags if (m := _CHOICE.fullmatch(strict_surface(tag)))]
    actions = [key.removeprefix(_ACTION).strip() for tag in tags if (key := strict_surface(tag)).startswith(_ACTION)]

    def alternatives(literals: Iterable[str]) -> str:
        forms = []
        for word in sorted(set(filter(None, literals)), key=lambda word: (-len(word), word)):
            start = r"(?<!\w)" if word[0].isalnum() and not is_cjk_token(word[0]) else ""
            end = r"(?!\w)" if word[-1].isalnum() and not is_cjk_token(word[-1]) else ""
            forms.append(start + re.escape(word) + end)
        return "|".join(forms)

    cue = alternatives(value.strip() for _, value in cues)
    action = alternatives(actions)
    if not cue or not action:
        return None
    pair = f"(?:{cue}) ?(?:{action})|(?:{action}) ?(?:{cue})"
    suffixes = alternatives(key[len(_UNLESS_FOLLOWED):].strip() for tag in tags
                            if (key := strict_surface(tag)).startswith(_UNLESS_FOLLOWED))
    if suffixes:
        pair = f"(?:{pair})(?! ?(?:{suffixes}))"
    if any(tag.lower() == _SENTENCE_START for tag in tags):
        prefixes = alternatives(key[len(_SENTENCE_PREFIX):].strip() for tag in tags
                                if (key := strict_surface(tag)).startswith(_SENTENCE_PREFIX))
        if prefixes:
            pair = rf"(?:(?:{prefixes})(?:, ?| ))?(?:{pair})"
        pair = rf"(?:^|(?<=[.!?。！？]) ?)(?:{pair})"
    return re.compile(pair)


def resolve_choices(
    text: str, members: Mapping[int, tuple[str, ...]], exact: set[int],
) -> tuple[set[int], set[int]]:
    """Resolve one pack's choice group, including unavailable alternatives as guards."""
    winners = members.keys() & exact
    if winners:
        return winners, members.keys() - winners
    spans: dict[tuple[int, int], set[int]] = {}
    for i, tags in members.items():
        pattern = _choice_phrases(tags)
        if pattern:
            for match in pattern.finditer(text):
                spans.setdefault(match.span(), set()).add(i)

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


class TopicGroups:
    """Unannotated cards are independent. Topic identifiers are local to a pack."""

    def __init__(self, entries: Mapping[int, StoredEntry]):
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
        selected: dict[int | tuple[str, str], int] = {}
        preferences: dict[int | tuple[str, str], tuple[bool, bool]] = {}
        for i in ranked:
            topic = self.key(i)
            edition = self._locales.get(i, "")
            preference = (edition == locale, edition.partition("-")[0] == base)
            if topic not in selected or preference > preferences[topic]:
                selected[topic] = i
                preferences[topic] = preference
        return list(selected.values())
