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

"""Automatic vision analysis for user-uploaded chat stickers.

When a user uploads a custom sticker (or saves one from ``/emote_maker``), this
module runs one bounded vision call via the canonical image-model resolver
(``utils.legacy_vision``) to produce:
  1. ``description``: complete semantic description seen by the AI companion.
  2. ``label``: ultra-short tag (< 7 characters) auto-attached to the sticker.

If no vision-capable model is configured, or if the model refuses image input
or times out, the helper degrades cleanly to a filename-based fallback without
blocking sticker upload.
"""

from __future__ import annotations

import asyncio
import base64
import io
import json
import logging
import re
import time
from dataclasses import dataclass
from typing import Any

from PIL import Image, ImageOps

from config.prompts.prompts_sticker import (
    STICKER_VISION_SYSTEM_PROMPT,
    get_sticker_fallback_label,
    get_sticker_vision_user_prompt,
    normalize_sticker_description,
    normalize_sticker_label,
)
from utils.legacy_vision import (
    ChatModelImageUnsupported,
    chat_refuses_images,
    is_image_unsupported_error,
    resolve_image_model,
    run_image_call,
)
from utils.llm_client import create_chat_llm_async
from utils.llm_client.anthropic_client import _is_anthropic_endpoint
from utils.tokenize import truncate_to_tokens
from utils.user_sticker_store import fallback_label_from_filename

logger = logging.getLogger(__name__)

STICKER_VISION_TIMEOUT_SECONDS = 15
STICKER_VISION_MAX_COMPLETION_TOKENS = 220
STICKER_VISION_SYSTEM_MAX_TOKENS = 768  # Includes the closing line even with the byte-count fallback.
STICKER_VISION_FRAME_MAX_EDGE_PX = 512

_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.DOTALL | re.IGNORECASE)


@dataclass(frozen=True)
class StickerVisionResult:
    label: str
    description: str
    status: str  # "ok" | "unavailable" | "unsupported" | "failed"


def _has_usable_vision_config(cfg: dict[str, Any] | None) -> bool:
    if not isinstance(cfg, dict):
        return False
    model = str(cfg.get("model") or "").strip()
    if not model:
        return False
    return bool(cfg.get("api_key")) or bool(cfg.get("is_custom"))


def is_sticker_vision_available(config_manager: Any) -> bool:
    """Lightweight synchronous check for whether an image-capable route exists."""
    try:
        choice = resolve_image_model(config_manager)
    except Exception:
        return False
    if choice is None:
        return False
    if not getattr(choice, "using_legacy", False) and chat_refuses_images(
        getattr(choice, "conversation", None)
    ):
        return False
    return _has_usable_vision_config(getattr(choice, "config", None))


def prepare_sticker_vision_data_url(image_bytes: bytes) -> str:
    """Extract a representative opaque JPEG/PNG frame (<= 512px) as a data URL.

    Animated GIFs/WebPs are flattened to their first representative frame onto
    a clean white canvas so all OpenAI-compatible and Anthropic vision models
    accept them reliably at low image token cost.
    """
    with Image.open(io.BytesIO(image_bytes)) as img:
        n_frames = int(getattr(img, "n_frames", 1) or 1)
        if n_frames > 1:
            try:
                img.seek(0)
                if img.convert("RGBA").getbbox() is None:
                    img.seek(n_frames // 2)
            except EOFError:
                # Truncated or single-accessible animation: fall back to the already-loaded frame.
                logger.debug("[sticker-vision] animated frame seek hit EOF; using current frame")
            rgba = img.convert("RGBA")
        else:
            rgba = ImageOps.exif_transpose(img).convert("RGBA")
        if max(rgba.width, rgba.height) > STICKER_VISION_FRAME_MAX_EDGE_PX:
            scale = STICKER_VISION_FRAME_MAX_EDGE_PX / float(max(rgba.width, rgba.height))
            rgba = rgba.resize(
                (
                    max(1, int(round(rgba.width * scale))),
                    max(1, int(round(rgba.height * scale))),
                ),
                Image.Resampling.LANCZOS,
            )
        canvas = Image.new("RGB", rgba.size, (255, 255, 255))
        canvas.paste(rgba, mask=rgba.split()[3])
        buf = io.BytesIO()
        canvas.save(buf, format="JPEG", quality=85, optimize=True)
        b64 = base64.b64encode(buf.getvalue()).decode("ascii")
        return f"data:image/jpeg;base64,{b64}"


def _extract_json_object(raw_content: Any) -> dict[str, Any] | None:
    if isinstance(raw_content, list):
        parts = []
        for item in raw_content:
            if isinstance(item, dict) and isinstance(item.get("text"), str):
                parts.append(item["text"])
            elif isinstance(item, str):
                parts.append(item)
        text = "\n".join(parts)
    else:
        text = str(raw_content or "")

    text = text.strip()
    if not text:
        return None

    candidates = [text]
    fence_match = _CODE_FENCE_RE.search(text)
    if fence_match:
        candidates.insert(0, fence_match.group(1).strip())

    brace_start = text.find("{")
    brace_end = text.rfind("}")
    if brace_start != -1 and brace_end > brace_start:
        candidates.append(text[brace_start : brace_end + 1])

    for candidate in candidates:
        try:
            parsed = json.loads(candidate)
        except (ValueError, json.JSONDecodeError, RecursionError):
            continue
        if isinstance(parsed, dict):
            return parsed
    return None


async def describe_sticker_image(
    config_manager: Any,
    image_bytes: bytes,
    *,
    language: str | None = None,
    filename: str | None = None,
    require_label: bool = True,
    require_description: bool = True,
) -> StickerVisionResult:
    """Analyze a sticker, requiring only fields the user left blank for success."""
    default_fb = get_sticker_fallback_label(language)
    fallback_label = fallback_label_from_filename(filename, default=default_fb) or default_fb

    try:
        choice = await asyncio.to_thread(resolve_image_model, config_manager)
    except Exception as exc:
        logger.warning("[sticker-vision] resolve_image_model failed: %s", type(exc).__name__)
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="unavailable")

    if choice is None:
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="unavailable")
    if not getattr(choice, "using_legacy", False) and chat_refuses_images(
        getattr(choice, "conversation", None)
    ):
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="unsupported")

    cfg = getattr(choice, "config", None)
    if not _has_usable_vision_config(cfg):
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="unavailable")

    try:
        data_url = await asyncio.to_thread(prepare_sticker_vision_data_url, image_bytes)
    except Exception as exc:
        logger.warning("[sticker-vision] frame preparation failed: %s", type(exc).__name__)
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="failed")

    started = time.monotonic()

    async def _invoke(route_cfg: dict[str, Any]) -> Any:
        bounded_system = await asyncio.to_thread(
            truncate_to_tokens,
            STICKER_VISION_SYSTEM_PROMPT,
            STICKER_VISION_SYSTEM_MAX_TOKENS,
        )
        bounded_user = await asyncio.to_thread(get_sticker_vision_user_prompt, language)
        client = await create_chat_llm_async(
            model=route_cfg["model"],
            api_key=route_cfg.get("api_key"),
            base_url=route_cfg.get("base_url"),
            provider_type=route_cfg.get("provider_type"),
            api_protocol=route_cfg.get("api_protocol"),
            timeout=STICKER_VISION_TIMEOUT_SECONDS,
            max_retries=0,
            max_completion_tokens=STICKER_VISION_MAX_COMPLETION_TOKENS,
        )
        invoke_kwargs: dict[str, Any] = {}
        if not _is_anthropic_endpoint(
            provider_type=route_cfg.get("provider_type"),
            dialect=route_cfg.get("api_protocol"),
        ):
            invoke_kwargs["response_format"] = {"type": "json_object"}
        messages = [
            {"role": "system", "content": bounded_system},
            {
                "role": "user",
                "content": [
                    {"type": "text", "text": bounded_user},
                    {"type": "image_url", "image_url": {"url": data_url}},
                ],
            },
        ]
        async with client:
            return await client.ainvoke(messages, **invoke_kwargs)

    try:
        async with asyncio.timeout(STICKER_VISION_TIMEOUT_SECONDS):
            response = await run_image_call(choice, _invoke, where="sticker_describe", has_image=True)
    except ChatModelImageUnsupported:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        logger.info("[sticker-vision] chat route already refuses images (%dms)", elapsed_ms)
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="unsupported")
    except Exception as exc:
        elapsed_ms = int((time.monotonic() - started) * 1000)
        if is_image_unsupported_error(exc):
            logger.info("[sticker-vision] model refused image input (%dms)", elapsed_ms)
            return StickerVisionResult(label=fallback_label, description=fallback_label, status="unsupported")
        logger.warning(
            "[sticker-vision] vision call failed (%dms, err=%s)",
            elapsed_ms,
            type(exc).__name__,
        )
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="failed")

    elapsed_ms = int((time.monotonic() - started) * 1000)
    parsed = _extract_json_object(getattr(response, "content", ""))
    if not parsed:
        logger.warning("[sticker-vision] unparseable JSON response (%dms)", elapsed_ms)
        return StickerVisionResult(label=fallback_label, description=fallback_label, status="failed")

    label = normalize_sticker_label(parsed.get("label"))
    description = normalize_sticker_description(parsed.get("description"))
    if (require_label and not label) or (require_description and not description):
        logger.warning("[sticker-vision] incomplete caption (%dms)", elapsed_ms)
        return StickerVisionResult(
            label=label or fallback_label,
            description=description or label or fallback_label,
            status="failed",
        )
    logger.info(
        "[sticker-vision] ok (%dms, label_len=%d, desc_len=%d)",
        elapsed_ms,
        len(label),
        len(description),
    )
    return StickerVisionResult(label=label, description=description, status="ok")
