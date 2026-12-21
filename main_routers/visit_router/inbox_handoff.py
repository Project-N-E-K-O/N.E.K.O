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

"""Thin compatibility facade for visit post-exit inbox handoff bookkeeping.

Domain state machine lives in ``services/visit/inbox_handoff.py``; ``_by_speech``
is re-exported by identity so all callers and tests observe the same registry.
"""

from __future__ import annotations

from services.visit.inbox_handoff import (  # noqa: F401
    SEGMENTS,
    InboxHandoff,
    _ABS_FLOOR_S,
    _ABS_MARGIN_S,
    _Segment,
    _by_speech,
    _reset_for_tests,
    pending_speech_ids,
    route_progress,
)

__all__ = [
    "InboxHandoff",
    "SEGMENTS",
    "pending_speech_ids",
    "route_progress",
]
