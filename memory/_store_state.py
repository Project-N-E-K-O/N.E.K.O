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
"""Process-local shared state containers for reloadable memory stores.

``app/memory_server/runtime.py`` rebuilds ``FactStore``, ``PersonaManager``,
and ``ReflectionEngine`` on ``/reload`` to refresh configuration snapshots,
while in-flight requests may still hold references to the previous generation.
Injecting these typed containers at construction time keeps file locks,
in-memory caches, courtesy rate-limit gates, and scoped-forget fences coherent
across generations without post-construction private-attribute copying.

No ``asyncio.Lock`` objects are instantiated during container creation so the
module-level container can be constructed safely at import time and across
fresh event loops in tests.
"""

from __future__ import annotations

import asyncio
import threading
from dataclasses import dataclass, field
from typing import Any


@dataclass
class SubjectForgetFenceState:
    """Process-local scoped-erasure fences shared across store reloads.

    Each store family (``FactStore`` and ``ReflectionEngine``) must own an
    independent ``SubjectForgetFenceState`` instance because the scoped-forget
    route opens tombstones on both stores concurrently for the same subject.
    """

    generations: dict[tuple[str, str, str], int] = field(default_factory=dict)
    active_forgets: set[tuple[str, str, str]] = field(default_factory=set)
    transaction_locks: dict[tuple[str, str, str], asyncio.Lock] = field(
        default_factory=dict
    )


@dataclass
class FactStoreSharedState:
    """Reload-invariant locks, caches, call gate, and forget fences for ``FactStore``."""

    locks: dict[str, threading.Lock] = field(default_factory=dict)
    locks_guard: threading.Lock = field(default_factory=threading.Lock)
    persist_alocks: dict[str, asyncio.Lock] = field(default_factory=dict)
    facts: dict[str, list[dict[str, Any]]] = field(default_factory=dict)
    external_daily_call_gate: Any | None = None
    forget_fence: SubjectForgetFenceState = field(
        default_factory=SubjectForgetFenceState
    )


@dataclass
class ReflectionSharedState:
    """Reload-invariant write locks and forget fences for ``ReflectionEngine``."""

    alocks: dict[str, asyncio.Lock] = field(default_factory=dict)
    alocks_guard: threading.Lock = field(default_factory=threading.Lock)
    forget_fence: SubjectForgetFenceState = field(
        default_factory=SubjectForgetFenceState
    )


@dataclass
class PersonaSharedState:
    """Reload-invariant write locks and persona cache for ``PersonaManager``."""

    alocks: dict[str, asyncio.Lock] = field(default_factory=dict)
    resolve_alocks: dict[str, asyncio.Lock] = field(default_factory=dict)
    alocks_guard: threading.Lock = field(default_factory=threading.Lock)
    personas: dict[str, dict[str, Any]] = field(default_factory=dict)


@dataclass
class MemoryStoreStateContainer:
    """Process-scoped root container for reload-invariant memory store state."""

    facts: FactStoreSharedState = field(default_factory=FactStoreSharedState)
    persona: PersonaSharedState = field(default_factory=PersonaSharedState)
    reflection: ReflectionSharedState = field(
        default_factory=ReflectionSharedState
    )
