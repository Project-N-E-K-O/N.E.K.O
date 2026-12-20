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
"""Prepare GPT-Live read-only callback images outside the audio and swap paths."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

from main_logic.proactive_delivery import (
    DELIVERY_RETRACTED_KEY,
    SWAP_PRIME_DELIVERY_CLAIM_KEY,
    split_callbacks_by_image_budget,
)
from ._shared import logger
from .callback_render import _select_callbacks_within_token_budget
from .live_activation import _standby_required

# One bounded window before opening the new (metered) connection, for the
# whole batch. A slow image must never enter the final handoff critical path.
_PREVIEW_SECONDS = 5.0
_CAPTIONS = "_live_passive_captions"


@dataclass(slots=True, repr=False)
class _Captions:
    # A tuple of references, not another copy of the image data. Only local
    # previews for this exact batch may substitute for the original pixels.
    images: tuple[str, ...]
    notes: list[str] = field(default_factory=list)


async def prepare_passive_images(host, candidate, current):
    """Preview without claiming. A newer cue may replace this one while we wait."""
    from config import VISION_ANALYSIS_MAX_TOKENS
    from utils.tokenize import tokenizer_identity, truncate_to_tokens

    def queued(cb):
        return (
            current()
            and host.pending_session is candidate
            and getattr(host.session, "waiting_for_voice_activation", False) is not True
            and not _standby_required(
                host, getattr(host, "_voice_session_activation_runtime", None)
            )
            and not cb.get(DELIVERY_RETRACTED_KEY)
            and not cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            and any(entry is cb for entry in host.pending_agent_callbacks)
        )

    try:
        if not any(
            isinstance(cb, dict)
            and cb.get("delivery_mode") == "passive"
            and cb.get("channel") != "topic_hook"
            for cb in getattr(host, "pending_agent_callbacks", ()) or ()
        ):
            return
        async with asyncio.timeout(_PREVIEW_SECONDS):
            # A missing vocabulary can trigger a blocking cold load on the
            # first budget check. Do not acquire its lock on the audio loop,
            # even if the preview times out and the worker is still loading.
            candidate.passive_budget_ready = False
            await asyncio.to_thread(tokenizer_identity)
            candidate.passive_budget_ready = True
            if not current() or host.pending_session is not candidate:
                return
            batch, _ = host._select_passive_callbacks_for_swap_prime(
                require_media_ready=False, render=False, preview=True
            )
            prefix, _ = split_callbacks_by_image_budget(batch)
            for cb in prefix:
                images = tuple(cb.get("media_images") or ())
                if not images or not queued(cb):
                    continue
                preview = cb.get(_CAPTIONS)
                if not isinstance(preview, _Captions) or preview.images != images:
                    cb[_CAPTIONS] = preview = _Captions(images)
                notes = preview.notes
                per_image = max(1, VISION_ANALYSIS_MAX_TOKENS // len(images))
                for image in images[len(notes) :]:
                    if not queued(cb) or not host.filter_deliverable_callbacks([cb]):
                        break
                    note = await candidate.describe_passive_image(image)
                    if not queued(cb) or tuple(cb.get("media_images") or ()) != images:
                        break
                    note = truncate_to_tokens(
                        str(note or "").strip(), per_image
                    ).strip()
                    if not note:
                        return
                    notes.append(note)
    except Exception as exc:
        # Fail closed for the image/text pair, not for the voice connection.
        logger.warning("Live passive image preview deferred (%s)", type(exc).__name__)


def passive_text_views(host, selected):
    """Budget the annotated FIFO prefix. Only the original entries own receipts."""
    from config import AGENT_CALLBACK_TOTAL_MAX_TOKENS

    views = []
    prefix, _ = split_callbacks_by_image_budget(selected)
    for cb in prefix:
        images = cb.get("media_images")
        if not images:
            views.append(cb)
            continue
        preview = cb.get(_CAPTIONS)
        if (
            not isinstance(preview, _Captions)
            or preview.images != tuple(images)
            or len(preview.notes) != len(images)
        ):
            break
        view = dict(cb, media_images=[])
        caption = "\n".join(f"🖼 {note}" for note in preview.notes)
        # output_hint is rendered even for spoken briefs. For image-only
        # entries the renderer requires an actual body before emitting hints.
        if any(
            (cb.get(k) or "").strip() for k in ("summary", "detail", "spoken_brief")
        ):
            view["output_hint"] = f"{cb.get('output_hint') or ''}\n{caption}".strip()
        else:
            view["summary"] = caption
        views.append(view)

    # GPT-Live never includes proactive announcements in the passive prime.
    within_budget, _ = _select_callbacks_within_token_budget(
        views,
        AGENT_CALLBACK_TOTAL_MAX_TOKENS,
        lanlan_name=host.lanlan_name,
        master_name=host.master_name,
    )
    return within_budget


def defer_passive_for_wake(host, session, selected=None):
    """Keep unsent callbacks in the one authoritative queue when parking wins."""
    if getattr(session, "supports_deferred_context", False) is not True:
        return False
    runtime = getattr(host, "_voice_session_activation_runtime", None)
    if selected is None:
        # The source parked before the replacement could be promoted.
        selected, _ = host._select_passive_callbacks_for_swap_prime(
            require_media_ready=False, render=False, preview=True
        )
    elif not _standby_required(host, runtime):
        return False
    if not selected:
        return False

    # Neither copy the payload nor hold a claim across standby. Coalescing,
    # expiry, a text turn and ordinary queue limits must all keep working.
    from uuid import uuid4

    session.pending_passive_wake = uuid4().hex
    for cb in selected:
        cb["_passive_wake_token"] = session.pending_passive_wake
    host._release_swap_prime_passive_claims(selected)
    return True


async def stage_passive_on_wake(host, session, cutoff, claims):
    """Only return confirmed originals. Commit with the other wake messages."""
    loop = asyncio.get_running_loop()
    if loop.time() >= cutoff:
        return []
    selected, _ = host._select_passive_callbacks_for_swap_prime(
        require_media_ready=False, render=False, wake_token=session.pending_passive_wake
    )
    # Stay claimed until all wake writes have settled. A disconnect during a
    # later game update closes this socket and must preserve the whole batch.
    claims.callback(host._release_swap_prime_passive_claims, selected)
    try:
        ready, text = host._render_claimed_passive_callbacks_for_swap_prime(
            selected, waking_session=session
        )
        if not text or loop.time() >= cutoff:
            return []
        async with asyncio.timeout_at(cutoff):
            await session.prime_context(text, skipped=True)
        return ready
    except ConnectionError:
        # The activation writer can reconnect a lost transport once.
        raise
    except Exception as exc:
        if session.ws is None:
            raise ConnectionError("Live connection closed during activation") from None
        # A local formatting or provider error must not make the audio writer
        # retry the same optional cue on every frame. No receipt, no dequeue.
        logger.warning("Live passive cue deferred (%s)", type(exc).__name__)
        return []
