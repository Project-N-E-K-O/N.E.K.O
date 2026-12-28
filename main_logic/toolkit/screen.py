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

"""The ``screen`` component of the unified ``toolkit`` tool.

Provides turn-scoped, read-only screen inspection (``overview``, ``window``,
``region``) through the single ``toolkit`` entry without adding another
top-level tool to the dialogue model's tool surface. Offered only on offline
text sessions (``offline_only=True``); realtime voice sessions omit this
component and its parameters cleanly.
"""

from __future__ import annotations

from typing import Any, Callable

from main_logic.role_runtime import settings
from main_logic.screen_inspection import failure, read_screen
from main_logic.toolkit.registry import ActionOutcome, ActionSpec, ComponentSpec, ParamSpec


def _outcome_from_inspection(result: dict) -> ActionOutcome:
    output = result.get("output") if isinstance(result, dict) else {}
    is_error = bool(result.get("is_error")) if isinstance(result, dict) else True
    images = list(result.get("images") or []) if isinstance(result, dict) else []
    status = "unavailable"
    if isinstance(output, dict):
        status = str(output.get("reason") or output.get("status") or status)
    return ActionOutcome(
        status=status,
        definitive=False,
        output=output,
        is_error=is_error,
        images=images,
    )


async def overview(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    """Capture a 720p overview and allowed window list (or crop directly if a valid region is given)."""
    if is_stale():
        return _outcome_from_inspection(failure(manager, "superseded"))
    arguments = {"region": params["region"]} if "region" in params else {}
    return _outcome_from_inspection(await read_screen(manager, arguments))


async def window(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    """Capture one allowed window identified by ``snapshot_id`` and ``window_id``."""
    if is_stale():
        return _outcome_from_inspection(failure(manager, "superseded"))
    return _outcome_from_inspection(
        await read_screen(
            manager,
            {"snapshot_id": params["snapshot_id"], "window_id": params["window_id"]},
        )
    )


async def region(manager: Any, params: dict, is_stale: Callable[[], bool]) -> ActionOutcome:
    """Crop original-resolution pixels from a retained snapshot (or fresh overview if no snapshot_id)."""
    if is_stale():
        return _outcome_from_inspection(failure(manager, "superseded"))
    arguments: dict[str, Any] = {"region": params["region"]}
    if params.get("snapshot_id"):
        arguments["snapshot_id"] = params["snapshot_id"]
    return _outcome_from_inspection(await read_screen(manager, arguments))


COMPONENT = ComponentSpec(
    name="screen",
    # Only the local role runtime can ask for one-shot capture consent.
    available=lambda manager: settings.enabled(),
    offline_only=True,
    strict_optional=True,
    counts_for_turn_check=False,
    params=(
        ParamSpec("snapshot_id", {"type": "string"}),
        ParamSpec("window_id", {"type": "string"}),
        ParamSpec(
            "region",
            {
                "type": "array",
                "items": {"type": "number", "minimum": 0, "maximum": 1},
                "minItems": 4,
                "maxItems": 4,
            },
        ),
    ),
    actions=(
        ActionSpec("overview", overview, acts=False, optional=("region",)),
        ActionSpec("window", window, acts=False, required=("snapshot_id", "window_id")),
        ActionSpec("region", region, acts=False, required=("region",), optional=("snapshot_id",)),
    ),
)
