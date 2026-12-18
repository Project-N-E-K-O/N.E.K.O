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

"""Thin compatibility facade for local visit character context helpers.

Domain implementation lives in ``services/visit/local_context.py``. Thin
wrappers here preserve module-level late-binding hooks patched by tests
(for example ``main_routers.visit_router.local_context.prompt_lang``).
"""

from __future__ import annotations

from services.visit import local_context as _svc
from services.visit.local_context import (  # noqa: F401
    CharacterContext,
    _NAME_PART_MIN_CHARS,
    _NICKNAME_SPLIT_RE,
    _PROFILE_NAME_SPLIT_RE,
    _resolve_master_nickname_raw,
    family_names_of,
    protected_display_names,
    protected_live_display_names,
    speaker_label,
)
from utils.language_utils import get_global_language_full


async def load_character_context() -> CharacterContext:
    """Read the family names and every character card (off the event loop)."""
    return await _svc.load_character_context()


def prompt_lang() -> str:
    """Language of visit-generated text and labels (the UI language, ``zh-TW`` kept)."""
    return _svc.prompt_lang(global_language_getter=get_global_language_full)


__all__ = [
    "CharacterContext",
    "family_names_of",
    "load_character_context",
    "prompt_lang",
    "protected_display_names",
    "protected_live_display_names",
    "speaker_label",
]
