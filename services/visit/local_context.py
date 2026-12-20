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

"""Local facts the visit domain needs: family names, character cards, display labels.

Everything is read through the config manager off the event loop
(``aget_character_data``); nothing here writes. Tests replace
:func:`load_character_context` or inject ``config_manager_getter`` instead of
touching the real runtime root.
"""

from __future__ import annotations

import re
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass, field
from typing import Any

from config import CHARACTER_NICKNAME_FIELD_KEYS
from config.prompts.prompts_visit import get_family_neutral_term, get_visit_speaker_header
from utils.language_utils import get_global_language_full

# Common nickname separators: Chinese/English commas, enumeration commas, slashes, semicolons, and whitespace (matching memory.stop_names,
# with slashes added). "Alice Ally" denotes two names; standalone "Alice" must also be replaced.
_NICKNAME_SPLIT_RE = re.compile(r"[,，、/;；\s]+")
# Transliteration names such as "约翰·史密斯": replace both full names and middle-dot components, covering given names or surnames alone.
# Do not split space-separated Latin names such as "Will Smith": casefold whole-word redaction would otherwise
# replace common words like will / brown throughout the persona. Users can add given-name aliases in nicknames.
_PROFILE_NAME_SPLIT_RE = re.compile(r"[·・]+")
_NAME_PART_MIN_CHARS = 2


@dataclass(frozen=True)
class CharacterContext:
    """Snapshot of the local characters as the visit code sees them.

    ``cards`` maps every character name to its raw prompt card
    (``character_prompt_map``); ``family_names`` are the names the family member
    goes by (profile name plus nicknames), replaced by the neutral family term
    in everything that leaves this machine.
    """

    family_names: tuple[str, ...] = ()
    cards: Mapping[str, str] = field(default_factory=dict)

    @property
    def char_names(self) -> tuple[str, ...]:
        return tuple(self.cards)

    def card(self, name: str) -> str | None:
        value = self.cards.get(name)
        return value if isinstance(value, str) else None


def _resolve_master_nickname_raw(master: Mapping[str, Any]) -> str | None:
    """Return the first non-empty string nickname from ``master``, checking localized keys."""
    for key in CHARACTER_NICKNAME_FIELD_KEYS:
        raw = master.get(key)
        if isinstance(raw, str) and raw.strip():
            return raw
    folded: dict[str, str] = {}
    for k, v in master.items():
        if isinstance(v, str) and v.strip():
            folded.setdefault(str(k).casefold(), v)
    for key in CHARACTER_NICKNAME_FIELD_KEYS:
        raw = folded.get(key.casefold())
        if raw is not None:
            return raw
    return None


def family_names_of(master: Mapping[str, Any] | None) -> tuple[str, ...]:
    """Profile name and nicknames of the family member, deduplicated, in profile order."""
    if not isinstance(master, Mapping):
        return ()
    out: list[str] = []
    raw_profile = master.get("档案名")
    if isinstance(raw_profile, str):
        parts = [
            raw_profile,
            *(
                p
                for p in _PROFILE_NAME_SPLIT_RE.split(raw_profile.strip())
                if len(p.strip()) >= _NAME_PART_MIN_CHARS
            ),
        ]
        for part in parts:
            name = part.strip()
            if name and name not in out:
                out.append(name)
    raw_nickname = _resolve_master_nickname_raw(master)
    if isinstance(raw_nickname, str):
        for part in _NICKNAME_SPLIT_RE.split(raw_nickname):
            name = part.strip()
            if name and name not in out:
                out.append(name)
    return tuple(out)


async def load_character_context(
    *,
    config_manager_getter: Callable[[], Any] | None = None,
) -> CharacterContext:
    """Read the family names and every character card (off the event loop)."""
    if config_manager_getter is None:
        from utils.config_manager import get_config_manager

        config_manager_getter = get_config_manager

    data = await config_manager_getter().aget_character_data()
    master = data[2] if len(data) > 2 else None
    prompt_map = data[5] if len(data) > 5 else None
    cards = {
        str(name): str(card or "")
        for name, card in (prompt_map.items() if isinstance(prompt_map, Mapping) else ())
    }
    return CharacterContext(family_names=family_names_of(master), cards=cards)


def prompt_lang(
    *,
    global_language_getter: Callable[[], str] | None = None,
) -> str:
    """Language of visit-generated text and labels (the UI language, ``zh-TW`` kept)."""
    getter = global_language_getter or get_global_language_full
    try:
        return getter()
    except Exception:  # noqa: BLE001 - Language affects wording only; default to English if unreadable.
        return "en"


def speaker_label(speaker: str, lang: str | None) -> str:
    """The bare speaker label (``own_cat`` / ``peer_cat`` / ...) without its brackets."""
    return get_visit_speaker_header(speaker, lang).strip("[] ")


def protected_display_names(
    lang: str | None, family_names: Iterable[str], char_names: Iterable[str],
) -> tuple[str, ...]:
    """Names a peer-reported display name must never take over (OD-23).

    Every local character, the family names, the neutral family term and the
    four visit speaker labels -- the same set the memory commit uses.
    """
    labels = tuple(speaker_label(s, lang) for s in ("own_cat", "own_human", "peer_cat", "peer_human"))
    return (*char_names, *labels, get_family_neutral_term(lang), *family_names)


def protected_live_display_names(
    lang: str | None, family_names: Iterable[str],
) -> tuple[str, ...]:
    """Names a peer card name must not replace in live visit UI.

    A signed peer character name may legitimately match another character card
    installed on this machine (notably when two local test profiles share one
    character library).  The UI already carries the peer short code and side,
    so hiding that real card name makes the identity less clear instead of more
    clear.  Keep family/system/speaker labels protected here; memory attribution
    continues to use :func:`protected_display_names` with every local card.
    """
    return protected_display_names(lang, family_names, ())
