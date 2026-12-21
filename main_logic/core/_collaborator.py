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
"""Binding for per-manager collaborators used through the legacy mixin API."""

from __future__ import annotations

from typing import TYPE_CHECKING, ClassVar, Self

if TYPE_CHECKING:
    from .manager import LLMSessionManager


class SessionCollaborator:
    """Share the host's existing state and use its current hooks, including overrides.

    The manager binds one instance during initialization. Older callers also
    invoke unbound mixin methods on partial managers and lightweight hosts.
    Use actual instance storage there so mocks cannot fabricate a collaborator,
    and never reuse a binding copied over from a different manager.
    """

    __slots__ = ("_host",)
    _slot: ClassVar[str]

    def __init__(self, host: LLMSessionManager) -> None:
        self._host = host

    @classmethod
    def for_manager(cls, manager: LLMSessionManager) -> Self:
        fields = getattr(manager, "__dict__", None)
        if not isinstance(fields, dict):
            return cls(manager)
        existing = fields.get(cls._slot)
        if isinstance(existing, cls) and existing._host is manager:
            return existing
        component = cls(manager)
        fields[cls._slot] = component
        return component
