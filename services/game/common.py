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

"""Framework-free common helpers for game domain services."""

import json
import math
import os
import re
from typing import Any, Dict
from urllib.parse import urlparse

from utils.logger_config import get_module_logger

logger = get_module_logger(__name__, "Game")

_DEFAULT_LAST_FULL_DIALOGUE_COUNT = 8
_ACCIDENTAL_GAME_ENTRY_GRACE_MS = 10_000
_GAME_DEBUG_MATERIAL_LOG_LIMIT = 24000


def _log_game_debug_material(
    label: str,
    material: Any,
    *,
    game_type: str = "",
    session_id: str = "",
    character_name: str = "",
    source: str = "",
    log: Any = None,
) -> None:
    """Log game context/memory material metadata at INFO without writing raw bodies to logger."""
    active_logger = logger if log is None else log
    if isinstance(material, str):
        text = material
    else:
        try:
            text = json.dumps(material, ensure_ascii=False, indent=2)
        except Exception:
            text = str(material)
    if not text.strip():
        return
    active_logger.info(
        "🎮 调试材料[%s]: game=%s session=%s lanlan=%s source=%s chars=%d",
        label,
        game_type or "-",
        session_id or "-",
        character_name or "-",
        source or "-",
        len(text),
    )
    if os.environ.get("NEKO_PRINT_GAME_DEBUG_MATERIAL", "").strip().lower() in (
        "1",
        "true",
        "yes",
        "on",
    ):
        truncated = ""
        body = text
        if len(body) > _GAME_DEBUG_MATERIAL_LOG_LIMIT:
            omitted = len(body) - _GAME_DEBUG_MATERIAL_LOG_LIMIT
            body = body[:_GAME_DEBUG_MATERIAL_LOG_LIMIT]
            truncated = f" truncated=+{omitted}"
        print(
            f"🎮 调试材料[{label}]: game={game_type or '-'} session={session_id or '-'} "
            f"lanlan={character_name or '-'} source={source or '-'} chars={len(text)}{truncated}\n{body}"
        )


def _infer_service_source(
    base_url: str,
    model: str = "",
    api_type: str = "",
    api_protocol: str = "",
) -> Dict[str, str]:
    """Return a compact provider label for logs/debug responses from explicit fields only.

    The label is the slot's request dialect (the chosen provider key, or a
    custom slot's protocol), else its realtime api type, else ``custom``. The
    address and the model name are reported as they are but never used to name
    a provider.
    """
    raw_url = str(base_url or "").strip()
    raw_model = str(model or "").strip()
    raw_api_type = str(api_type or "").strip()
    raw_dialect = str(api_protocol or "").strip()

    host = ""
    try:
        host = (urlparse(raw_url).hostname or "").lower()
    except Exception:
        host = ""

    provider = raw_dialect.lower() or raw_api_type.lower() or "custom"

    label_parts = [provider]
    if raw_model:
        label_parts.append(raw_model)

    return {
        "provider": provider,
        "model": raw_model,
        "api_type": raw_api_type,
        "api_protocol": raw_dialect,
        "base_url": raw_url,
        "host": host,
        "label": " / ".join(label_parts),
    }


def _strip_json_fence(text: str) -> str:
    """Extract the JSON body from an LLM reply, tolerating ```json code fences."""
    raw = text.strip()
    code_block = re.search(r"```(?:json)?\s*(.+?)\s*```", raw, flags=re.S)
    if code_block:
        return code_block.group(1).strip()
    if raw.startswith("```"):
        lines = raw.splitlines()
        if lines and lines[0].startswith("```"):
            lines = lines[1:]
        if lines and lines[-1].strip() == "```":
            lines = lines[:-1]
        return "\n".join(lines).strip()
    json_start = raw.find("{")
    json_end = raw.rfind("}")
    if 0 <= json_start < json_end:
        return raw[json_start:json_end + 1].strip()
    return raw


def _normalize_short_text(value: Any, *, max_chars: int = 120) -> str:
    """Collapse whitespace and optionally cap a short display or identifier string."""
    text = str(value or "").strip().replace("\n", " ")
    text = re.sub(r"\s+", " ", text)
    if max_chars > 0:
        text = text[:max_chars]
    return text


def _is_repeated_neko_invite(opening_line: str, neko_invite_text: str) -> bool:
    """Return True when the opening line repeats or subsumes the recent invite line."""
    line = re.sub(r"[\s，。！？、,.!?~～\"'“”‘’]+", "", str(opening_line or ""))
    invite = re.sub(r"[\s，。！？、,.!?~～\"'“”‘’]+", "", str(neko_invite_text or ""))
    if not line or not invite:
        return False
    return line == invite or line in invite or invite in line


def _coerce_payload_bool(value: Any) -> bool | None:
    """Coerce a JSON-ish payload value to bool, returning None when unrecognized."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"1", "true", "yes", "y", "on"}:
            return True
        if normalized in {"0", "false", "no", "n", "off"}:
            return False
    return None


def _coerce_payload_float(value: Any) -> float | None:
    """Coerce a payload value to a finite float, returning None otherwise."""
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(number):
        return None
    return number
