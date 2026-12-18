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

"""Pending drawing review records and public review results."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from ..drawing_guess_words import (
    _AI_DRAWING_REVIEW_KEY,
    ROUND_GUESS_SECONDS,
)


def _drawing_with_review_pending(drawing: dict[str, Any], pending: bool) -> dict[str, Any]:
    public_drawing = dict(drawing)
    public_drawing["review_pending"] = bool(pending)
    return public_drawing


def _cache_ai_drawing_review_result(
    session: dict[str, Any],
    *,
    drawing: dict[str, Any],
    status: str,
    accepted: bool,
    corrected: bool,
    unavailable: bool,
    reason: str,
    confidence: float | None = None,
) -> dict[str, Any] | None:
    record = session.get(_AI_DRAWING_REVIEW_KEY)
    if not isinstance(record, dict) or record.get("round_id") != session.get("round_id"):
        return None
    public_review: dict[str, Any] = {
        "status": str(status),
        "accepted": bool(accepted),
        "corrected": bool(corrected),
        "unavailable": bool(unavailable),
        "reason": str(reason),
    }
    if confidence is not None:
        public_review["confidence"] = round(max(0.0, min(1.0, float(confidence))), 3)
    result = {
        "drawing": _drawing_with_review_pending(drawing, False),
        "review": public_review,
    }
    record["pending"] = False
    record["status"] = str(status)
    record["result"] = result
    return result


def _adopt_pending_ai_drawing_review(session: dict[str, Any], *, reason: str) -> bool:
    record = session.get(_AI_DRAWING_REVIEW_KEY)
    if (
        not isinstance(record, dict)
        or record.get("round_id") != session.get("round_id")
        or not record.get("pending")
    ):
        return False
    drawing = record.get("drawing")
    if not isinstance(drawing, dict):
        record["pending"] = False
        record["status"] = "unavailable"
        return False
    _cache_ai_drawing_review_result(
        session,
        drawing=drawing,
        status="draft_adopted",
        accepted=False,
        corrected=False,
        unavailable=True,
        reason=reason,
    )
    return True


def _ai_drawing_review_response(
    session: dict[str, Any],
    locale: str,
    result: dict[str, Any],
    *,
    public_state_fn: Callable[[dict, str], dict],
) -> dict[str, Any]:
    record = session.get(_AI_DRAWING_REVIEW_KEY)
    return {
        "ok": True,
        "kind": "ai_drawing_review",
        "phase": session.get("phase"),
        "review_pending": False,
        "drawing": result.get("drawing"),
        "review": result.get("review"),
        "guess_seconds": ROUND_GUESS_SECONDS,
        "message": str(record.get("message") or "") if isinstance(record, dict) else "",
        "message_source": str(record.get("message_source") or "") if isinstance(record, dict) else "",
        "state": public_state_fn(session, locale),
    }
