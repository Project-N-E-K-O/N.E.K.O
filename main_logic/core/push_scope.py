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
"""Which tools a turn that answers plugin pushes may use.

A push opens a turn nobody asked for. Unless the user exempted the plugin, or
switched the limit off (``plugin.server.application.plugins.push_tool_scope``), such
a turn only has the pushing plugins' own tools and two look-ups. Who a tool
belongs to is read from its registration, and who pushed from the callback:
nothing here looks at what was said.

The tools stay declared either way, so the prompt cache holds; a call outside
the scope is dropped before it runs (``prompt_ephemeral``'s ``may_call``).
"""
from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any

from main_logic import public_knowledge

# Built-in tools that only look something up, for any push turn.
_LOOKUP_TOOLS = ("recall_memory", public_knowledge.TOOL_NAME)

# What the prompt has to say about tools (``callback_render``).
OPEN = "open"
OWN_TOOLS = "own_tools"
NO_TOOLS = "no_tools"
SPEECH_ONLY = "speech_only"


@dataclass(frozen=True, slots=True)
class PushScope:
    kind: str
    # None: every tool.
    may_call: Callable[[str], bool] | None
    # Those of the tools above that are the built-in ones here (a plugin may hold
    # a name). Running one alone does nothing about the push.
    lookups: frozenset[str] = field(default_factory=frozenset)


def push_scope(callbacks: list, tool_registry: Any) -> PushScope:
    """The scope of a turn that answers ``callbacks`` and nothing else.

    One reply answers the whole batch, and a call does not say which message it
    answers. So one callback that may use every tool opens the turn for all,
    and several limited plugins share their own tools.
    """
    limited = bool(callbacks) and all(
        isinstance(cb, dict) and (cb.get("own_tools_only") is True or cb.get("drop_tool_calls") is True)
        for cb in callbacks
    )
    if not limited:
        return PushScope(OPEN, None)
    if all(cb.get("drop_tool_calls") is True for cb in callbacks):
        return PushScope(SPEECH_ONLY, lambda _name: False)
    sources = {
        f"plugin:{cb['source_name']}"
        for cb in callbacks
        if cb.get("drop_tool_calls") is not True and cb.get("source_name")
    }

    def source_of(name: str) -> str:
        tool = tool_registry.get(name) if tool_registry is not None else None
        return str((getattr(tool, "metadata", None) or {}).get("source") or "")

    lookups = frozenset(name for name in _LOOKUP_TOOLS if source_of(name) == "builtin")

    def may_call(name: str) -> bool:
        # Asked at each call: who holds a name can change while she answers. The
        # name of a lookup stays the built-in one's for the whole turn, so that
        # what ran under it did only look something up.
        source = source_of(name)
        return source == "builtin" if name in lookups else source in sources

    has_own = tool_registry is not None and any(
        str((tool.metadata or {}).get("source") or "") in sources for tool in tool_registry.all()
    )
    return PushScope(OWN_TOOLS if has_own else NO_TOOLS, may_call, lookups)
