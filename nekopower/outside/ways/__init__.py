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

"""How the sessions of each kind are had: one module for each, found by the kind's name (``way_of``)."""

from __future__ import annotations

import importlib
from typing import Any

from nekopower.outside.types import Way

# The kinds whose sessions can be had, in the order they are shown, each with where its way is.
WAYS: dict[str, tuple[str, str]] = {
    "codex": ("nekopower.outside.ways.codex", "CodexWay"),
    "claude-code": ("nekopower.outside.ways.claude", "ClaudeWay"),
    "opencode": ("nekopower.outside.ways.opencode", "OpenCodeWay"),
    "qwen-code": ("nekopower.outside.ways.qwen", "QwenWay"),
    "kimi-code": ("nekopower.outside.ways.kimi", "KimiWay"),
    "zcode": ("nekopower.outside.ways.zcode", "ZcodeWay"),
    "codebuddy": ("nekopower.outside.ways.codebuddy", "CodeBuddyWay"),
    "qoder": ("nekopower.outside.ways.qoder", "QoderWay"),
    "qoder-cn": ("nekopower.outside.ways.qoder", "QoderChinaWay"),
    "antigravity": ("nekopower.outside.ways.antigravity", "AntigravityWay"),
}


def way_of(kind: str, talks: Any) -> Way | None:
    """Return the way of a kind, or None for one whose sessions cannot be had."""
    where = WAYS.get(kind)
    if where is None:
        return None
    made: Way = getattr(importlib.import_module(where[0]), where[1])(talks)
    return made
