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

"""Main-side call for the shared-experience cards memory_server keeps.

Two features on the Main server know that something was done together and
say so here: a finished mini game and a video played in watch-together.
memory_server owns the cards (``app/memory_server/experience_routes.py``);
Main only posts what happened under the event's key. The call never raises:
the game archive and the viewing record are already saved when it runs,
and a card that could not be written is reported, not retried here.
"""

from __future__ import annotations

import itertools
import os
import time
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import quote

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Main")

_TIMEOUT_SECONDS = 6.0

# Every write carries who asked and the how-manieth request of theirs it is.
# memory_server refuses a write older than the one a card already holds from
# the same writer: a request that timed out here may still be waiting over
# there, and must not land on top of the one sent after it.
_WRITER = f"main-{os.getpid()}-{int(time.time())}"
_sequence = itertools.count(1)


@dataclass(frozen=True, slots=True, order=True)
class ExperienceWriteOrder:
    """Reserve this process's next number before an asynchronous source write."""

    sequence: int = field(init=False, default_factory=lambda: next(_sequence))


def _url(character_name: str, action: str) -> str:
    from config import MEMORY_SERVER_PORT

    name = quote(str(character_name or ""), safe="")
    return f"http://127.0.0.1:{MEMORY_SERVER_PORT}/internal/memory/{name}/experiences/{action}"


async def _post(character_name: str, action: str, body: dict) -> dict | None:
    from utils.internal_http_client import get_internal_http_client

    try:
        response = await get_internal_http_client().post(
            _url(character_name, action), json=body, timeout=_TIMEOUT_SECONDS,
        )
        data = response.json() if response.content else {}
    except Exception as exc:  # noqa: BLE001
        logger.warning("shared experience %s failed: %s", action, type(exc).__name__)
        return None
    if not response.is_success or not isinstance(data, dict) or data.get("ok") is not True:
        logger.warning("shared experience %s refused: status=%s", action, response.status_code)
        return None
    return data


async def upsert_shared_experience(
    character_name: str, *, _order: ExperienceWriteOrder | None = None,
    _snapshot_sequence: int | None = None, **card: Any,
) -> dict | None:
    """Write (or update) the card of one keyed event; the answer body, or None when it was not written.

    ``card`` holds ``key``, ``kind``, ``source``, ``title`` and optionally
    ``status``, ``progress``, ``summary``, ``outcome``, ``event_start_at``,
    ``event_end_at`` (see ``ExperienceUpsertRequest``).
    """
    if not str(character_name or "").strip():
        return None
    body = {key: value for key, value in card.items() if value is not None}
    if type(_order) is ExperienceWriteOrder:
        sequence = _order.sequence
        # A refreshed snapshot can include a later accepted event from the
        # same viewing. Use its issued number, never the probe's upper bound:
        # a new viewing of the same video may already have written its card.
        if type(_snapshot_sequence) is int and sequence < _snapshot_sequence < next(_sequence):
            sequence = _snapshot_sequence
    else:
        sequence = next(_sequence)
    body.update(writer=_WRITER, sequence=sequence)
    return await _post(character_name, "upsert", body)

