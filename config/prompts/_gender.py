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

"""Prompt wording that follows the gender on the character card.

A word that refers to the active character and carries gender is written in
place as ``⟦female wording|male wording⟧`` (U+27E6 / U+27E7), for example
``⟦She|He⟧ keeps ⟦her|his⟧ promise``. One side is kept when the template is
picked, before any ``{slot}`` is filled, so text a user wrote is never touched.

A card whose gender is not exactly a shipped value (see
``config.character_defaults.get_character_gender_kind``) reads the left side.

- Localized tables: ``prompts_sys._loc`` resolves them. Nothing else to do.
- Text that is not looked up through ``_loc``: call ``gendered(text, gender)``.
- Work done for a character other than the selected one: wrap it in
  ``prompt_character(name)``, next to ``language_context``.

Do not mark words about the user, about another character, or grammatical
gender that belongs to a noun. ``tests/unit/test_prompt_gender_markers.py``
checks the markers themselves.
"""

from __future__ import annotations

import re
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any, TypeVar

_T = TypeVar("_T")

MARKER_OPEN = "\u27e6"
MARKER_CLOSE = "\u27e7"
_SPAN = re.compile("\u27e6([^\u27e6\u27e7|\n]*)\\|([^\u27e6\u27e7|\n]*)\u27e7")

# (gender kind by character name, selected character). Replaced as one value,
# so a reader on another thread never sees half of an update.
_recorded: tuple[Mapping[str, str], str] = ({}, "")
_task_character: ContextVar[str | None] = ContextVar("neko_prompt_character", default=None)


def record_character_genders(by_name: Mapping[str, str], selected: str | None) -> None:
    """Remember each card's gender kind and which character is selected."""
    global _recorded
    _recorded = (dict(by_name), selected or "")


@contextmanager
def prompt_character(name: str | None) -> Iterator[None]:
    """Render prompts for ``name`` instead of the selected character in this task."""
    token = _task_character.set(name or None)
    try:
        yield
    finally:
        _task_character.reset(token)


def set_prompt_character(name: str | None) -> None:
    """Same as ``prompt_character`` for a handler that owns its task to the end.

    One socket connection is one task, so nothing has to be put back. Anywhere
    else use ``prompt_character``.
    """
    _task_character.set(name or None)


def current_prompt_gender() -> str:
    """``"male"`` / ``"female"`` of the character being rendered, else ``""``."""
    by_name, selected = _recorded
    return by_name.get(_task_character.get() or selected, "")


def gendered(value: _T, gender: str | None = None) -> _T:
    """Resolve every marked span in ``value`` (text, or nested dict/list/tuple).

    ``gender`` defaults to the character being rendered. A value without
    markers comes back as the same object.
    """
    if not _has_marker(value):
        return value
    kind = current_prompt_gender() if gender is None else gender
    return _resolve(value, r"\2" if kind == "male" else r"\1")


def gender_variants(value: _T) -> tuple[_T, _T]:
    """Both wordings, ``(female, male)``, for code that must recognize either."""
    return gendered(value, "female"), gendered(value, "male")


def _has_marker(value: Any) -> bool:
    if isinstance(value, str):
        return MARKER_OPEN in value
    if isinstance(value, Mapping):
        return any(_has_marker(item) for item in value.values())
    if isinstance(value, (list, tuple)):
        return any(_has_marker(item) for item in value)
    return False


def _resolve(value: Any, side: str) -> Any:
    if isinstance(value, str):
        return _SPAN.sub(side, value)
    if isinstance(value, Mapping):
        return {key: _resolve(item, side) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return type(value)(_resolve(item, side) for item in value)
    return value
