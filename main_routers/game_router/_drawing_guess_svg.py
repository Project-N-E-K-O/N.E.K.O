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

"""Thin router facade for Drawing Guess SVG repair/sanitization, plans, and memory summaries.

Canonical domain logic lives in ``services/game/drawing_guess_svg.py``.
This module preserves every late-binding monkeypatch hook expected on
``main_routers.game_router.drawing_guess``.
"""

from __future__ import annotations

__all__ = [
    "DrawingGuessWord",
    "_SvgRepairParser",
    "_append_game_chat",
    "_build_drawing_guess_memory_summary",
    "_drawing_guess_chat_public_details",
    "_drawing_guess_memory_label",
    "_drawing_plan_coordinate",
    "_drawing_plan_object_from_payload",
    "_drawing_plan_svg_number",
    "_drawing_plan_to_svg",
    "_drawing_plan_visible_color",
    "_extract_svg_fragment",
    "_is_repairable_svg_reference_reason",
    "_is_safe_svg_attr_value",
    "_is_safe_svg_color",
    "_is_svg_text_leak",
    "_iter_balanced_json_object_candidates",
    "_local_xml_name",
    "_normalize_drawing_plan_color",
    "_normalize_drawing_plan_number",
    "_normalize_drawing_plan_path",
    "_normalize_memory_consent",
    "_normalize_repaired_svg_attr",
    "_parse_json_object_payload",
    "_parse_model_drawing_plan_payload",
    "_parse_model_svg_payload",
    "_recent_game_chat_payload",
    "_repair_svg_xml_tree",
    "_sanitize_drawing_plan",
    "_sanitize_memory_summary_text",
    "_sanitize_model_svg",
    "_sanitize_svg_element",
    "_serialize_svg_element",
    "_strip_json_fence",
    "_strip_repairable_svg_references",
    "_svg_attr_has_external_reference",
    "_truncate_text",
    "_validated_drawing_from_plan",
    "_wrap_svg",
]


from typing import Any

from services.game import drawing_guess_svg as _svc
from services.game.drawing_guess_svg import (  # noqa: F401
    _SvgRepairParser,
    _append_game_chat,
    _build_drawing_guess_memory_summary,
    _drawing_guess_chat_public_details,
    _drawing_guess_memory_label,
    _drawing_plan_coordinate,
    _drawing_plan_object_from_payload,
    _drawing_plan_svg_number,
    _drawing_plan_to_svg,
    _drawing_plan_visible_color,
    _extract_svg_fragment,
    _is_repairable_svg_reference_reason,
    _is_safe_svg_attr_value,
    _is_safe_svg_color,
    _iter_balanced_json_object_candidates,
    _local_xml_name,
    _normalize_drawing_plan_color,
    _normalize_drawing_plan_number,
    _normalize_drawing_plan_path,
    _normalize_memory_consent,
    _normalize_repaired_svg_attr,
    _parse_json_object_payload,
    _parse_model_drawing_plan_payload,
    _parse_model_svg_payload,
    _recent_game_chat_payload,
    _repair_svg_xml_tree,
    _sanitize_drawing_plan,
    _sanitize_memory_summary_text,
    _sanitize_svg_element,
    _serialize_svg_element,
    _strip_json_fence,
    _strip_repairable_svg_references,
    _svg_attr_has_external_reference,
    _truncate_text,
    _wrap_svg,
)
from services.game.drawing_guess_words import DrawingGuessWord

def _validated_drawing_from_plan(
    raw_plan: Any,
    *,
    word: DrawingGuessWord,
    source: str,
    sanitizer: dict[str, Any] | None = None,
) -> tuple[dict[str, Any] | None, str]:
    """Late-binding wrapper for _validated_drawing_from_plan."""
    from . import drawing_guess as _dg

    return _svc._validated_drawing_from_plan(
        raw_plan,
        word=word,
        source=source,
        sanitizer=sanitizer,
        sanitize_model_svg_fn=_dg._sanitize_model_svg,
        sanitize_drawing_plan_fn=_dg._sanitize_drawing_plan,
        drawing_plan_to_svg_fn=_dg._drawing_plan_to_svg,
    )

def _is_svg_text_leak(value: Any, word: DrawingGuessWord) -> bool:
    from . import drawing_guess as _dg
    return _svc._is_svg_text_leak(
        value,
        word,
        word_aliases_fn=_dg._word_aliases,
    )


def _drawing_guess_round_memory_consent(
    data: dict[str, Any],
    *,
    sdk_route_instance_id: str,
) -> str:
    """Resolve legacy consent or SDK host-owned memory policy via facade hooks."""
    from . import drawing_guess as _dg

    return _svc._drawing_guess_round_memory_consent(
        data,
        sdk_route_instance_id=sdk_route_instance_id,
        get_active_route_state_fn=_dg._get_active_game_route_state,
        mismatch_reason_fn=_dg.game_route_identity_mismatch_reason,
    )


async def _post_drawing_guess_memory_summary(
    character_name: str, summary: str
) -> dict[str, Any]:
    """Post a Drawing Guess round summary using facade timeout configuration."""
    from . import drawing_guess as _dg

    return await _svc._post_drawing_guess_memory_summary(
        character_name,
        summary,
        timeout_seconds=_dg.MEMORY_SUMMARY_TIMEOUT_SECONDS,
    )


async def _maybe_write_drawing_guess_memory_summary(
    *,
    session: dict[str, Any],
    locale: str,
    character_name: str,
    correct: bool,
    answer: DrawingGuessWord,
    guessed_word: DrawingGuessWord | None,
    attempts: int,
) -> dict[str, Any]:
    """Write a consent-gated Drawing Guess summary via late-bound facade hooks."""
    from . import drawing_guess as _dg

    return await _svc._maybe_write_drawing_guess_memory_summary(
        session=session,
        locale=locale,
        character_name=character_name,
        correct=correct,
        answer=answer,
        guessed_word=guessed_word,
        attempts=attempts,
        is_current_fn=_dg._sdk_bound_drawing_guess_session_is_current,
        build_summary_fn=_dg._build_drawing_guess_memory_summary,
        post_summary_fn=_dg._post_drawing_guess_memory_summary,
        get_route_lock_fn=_dg._get_route_lock,
        get_active_route_state_fn=_dg._get_active_game_route_state,
        log=_dg.logger,
    )


def _drawing_guess_scene_premise(event: str) -> str:
    """Resolve scene premise via late-bound facade prompt helper."""
    from . import drawing_guess as _dg

    return _svc._drawing_guess_scene_premise(
        event, getter=_dg.get_drawing_guess_scene_premise
    )


def _drawing_guess_event_roles(event: str) -> dict[str, Any]:
    """Resolve event roles via late-bound facade prompt helper."""
    from . import drawing_guess as _dg

    return _svc._drawing_guess_event_roles(
        event, getter=_dg.get_drawing_guess_event_roles
    )


def _bounded_vision_image_data_url(value: Any) -> str | None:
    """Validate vision image data URL size against facade ``VISION_GUESS_MAX_DATA_URL_CHARS``."""
    from . import drawing_guess as _dg

    return _svc._bounded_vision_image_data_url(
        value, max_chars=_dg.VISION_GUESS_MAX_DATA_URL_CHARS
    )

def _sanitize_model_svg(raw_svg: Any, word: DrawingGuessWord) -> tuple[str | None, str]:
    from . import drawing_guess as _dg
    return _svc._sanitize_model_svg(raw_svg, word, is_svg_text_leak_fn=_dg._is_svg_text_leak)
