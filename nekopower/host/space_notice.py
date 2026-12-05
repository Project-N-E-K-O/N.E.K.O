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

"""Rendering of the space change notices a reused session gets in its opening.

Each notice template quotes the changed data paths through ``{paths}``. Only
the template text counts against ``SPACE_UPDATES_NOTICE_MAX_TOKENS``; the
paths are spliced in whole, because a partial path points the task agent at
a file that does not exist.
"""

from __future__ import annotations

_PATHS_SLOT = "\x00paths\x00"


def _split(template: str) -> tuple[str, str]:
    """Split a ``{paths}`` notice template into the text before and after the paths."""
    head, sep, tail = template.format(paths=_PATHS_SLOT).partition(_PATHS_SLOT)
    if not sep:
        raise ValueError("space change notice template has no {paths} slot")
    return head, tail


def notice_text_only(template: str) -> str:
    """Return the notice text without its paths: the part that counts against the token budget."""
    head, tail = _split(template)
    return head + tail


def render_notice(template: str, paths: str, max_tokens: int) -> str:
    """Render a space change notice with ``paths`` spliced in whole.

    Only the template text is held to ``max_tokens``; the paths are never
    counted or cut.
    """
    from utils.tokenize import count_tokens, truncate_to_tokens

    head, tail = _split(template)
    if count_tokens(head + tail) <= max_tokens:
        return head + paths + tail
    head_kept = truncate_to_tokens(head, max_tokens)
    tail_kept = truncate_to_tokens(tail, max(0, max_tokens - count_tokens(head_kept)))
    return head_kept + paths + tail_kept
