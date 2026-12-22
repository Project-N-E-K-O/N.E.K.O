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

"""In-memory record of characters whose theater session a client is driving.

This is a cheap server-side backstop for the frontend's own theater guards
(``isProactiveChatSuppressed`` / ``blocksOrdinaryVoice``): proactive chat and
ordinary voice (start and PCM frames) consult :func:`is_theater_active` so a
client that missed the frontend suppression still cannot interleave ordinary
chat with a running performance.

The signal is deliberately lossy and fails open:

- it is refreshed by successful theater session requests (launch, restore,
  input, resume) and cleared by end, by an ended snapshot, and by the capsule's
  explicit owner release on exit. Ending clears all owners of that Session's
  lifecycle, including old windows, while other Sessions keep their guard;
- every entry expires ``THEATER_ACTIVITY_TTL_SECONDS`` after the last refresh,
  so a crashed or closed theater window can never block ordinary voice or
  proactive chat for longer than that;
- it lives only in process memory, so a restart forgets it, and a character
  that never opened the theater never appears here (zero behaviour change).

Lives in ``utils/`` so the theater router, the proactive-chat router and the
WebSocket router can share it without importing each other.
"""

from __future__ import annotations

import time
from typing import Any

from utils.takeover_lease import (
    THEATER_ACTIVITY_TTL_SECONDS,
    get_takeover_lease_registry,
)

_lease_registry = get_takeover_lease_registry()

# Shared directly by object identity with TakeoverLeaseRegistry so legacy
# inspections and clear_all_theater_activity() stay 100% synchronized.
_last_activity: dict[str, float] = _lease_registry._theater_last_activity
_activity_claims: dict[str, dict[str, float]] = _lease_registry._theater_activity_claims
_released_claims: dict[str, float] = _lease_registry._theater_released_claims
# Session identity and lifecycle fence keep an ended Session from leaving
# orphaned owners, without releasing a different Session of the same character.
_claim_sessions: dict[str, tuple[str, str, int]] = _lease_registry._theater_claim_sessions
_legacy_sessions: dict[str, tuple[str, str, int]] = _lease_registry._theater_legacy_sessions
_ended_sessions: dict[tuple[str, str], tuple[int, float]] = _lease_registry._theater_ended_sessions


def _key(character_name: Any) -> str:
    return str(character_name or "").strip()


def mark_theater_activity(character_name: Any, *, now: float | None = None, activity_claim_id: str = "") -> bool:
    """Record that a client is currently driving ``character_name``'s theater session."""

    current = time.monotonic() if now is None else now
    return _lease_registry.mark_theater_activity(
        character_name,
        now=current,
        activity_claim_id=activity_claim_id,
        ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
    )


def clear_theater_activity(character_name: Any, *, activity_claim_id: str = "") -> None:
    """Release one owner, or the legacy unowned signal; preserve peer owners."""

    _lease_registry.clear_theater_activity(
        character_name,
        activity_claim_id=activity_claim_id,
        now=time.monotonic(),
        ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
    )


def clear_all_theater_activity() -> None:
    """Forget every character's theater activity (process reset and test isolation only)."""

    _lease_registry.clear_all_theater_activity()


def is_theater_active(character_name: Any, *, now: float | None = None) -> bool:
    """Return True while ``character_name`` had theater activity within the TTL."""

    current = time.monotonic() if now is None else now
    return _lease_registry.is_theater_active(
        character_name,
        now=current,
        ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
    )


def can_retire_cancelled_start(story_id: str, session_id: str, lifecycle: int, claim_id: str) -> bool:
    """A late cancelled start must not retire a Session claimed by another host."""
    return _lease_registry.can_retire_cancelled_theater_start(
        story_id,
        session_id,
        lifecycle,
        claim_id,
        now=time.monotonic(),
        ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
    )


def note_theater_session_response(response: Any, *, activity_claim_id: str = "") -> bool:
    """Update the registry from a successful theater session payload.

    Only dict payloads with ``ok: True`` carrying both ``session`` and
    ``participants`` count; error responses (``JSONResponse``) are ignored so a
    failed request neither refreshes nor clears the signal.
    """

    return _lease_registry.note_theater_session_response(
        response,
        activity_claim_id=activity_claim_id,
        now=time.monotonic(),
        ttl_seconds=THEATER_ACTIVITY_TTL_SECONDS,
    )


__all__ = [
    "THEATER_ACTIVITY_TTL_SECONDS",
    "clear_all_theater_activity",
    "clear_theater_activity",
    "is_theater_active",
    "mark_theater_activity",
    "note_theater_session_response",
]
