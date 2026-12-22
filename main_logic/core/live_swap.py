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
"""Deliver read-only cues on native silent transports and prepare swap images."""

from __future__ import annotations

import asyncio
import hashlib
from collections import OrderedDict
from contextlib import ExitStack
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
    unavailable: bool = False


@dataclass(slots=True, repr=False)
class _ImageMemo:
    """One role's logical voice session, shared by its live and warming sockets."""

    generation: int
    # Dedicated to paid previews. The session and PCM locks never enter here.
    analysis_lock: asyncio.Lock = field(default_factory=asyncio.Lock)
    attempted: set[bytes] = field(default_factory=set)
    notes: OrderedDict[bytes, str] = field(default_factory=OrderedDict)

    async def describe(self, candidate, image, allowed, preview):
        from config import AGENT_CALLBACK_QUEUE_MAX_ITEMS, VISION_ANALYSIS_MAX_TOKENS
        from main_logic.proactive_delivery import CALLBACK_IMAGE_MAX_COUNT
        from utils.tokenize import truncate_to_tokens

        key = await asyncio.to_thread(_fingerprint, image)
        if not allowed():
            return ""
        if key in self.notes:
            self.notes.move_to_end(key)
            return self.notes[key]
        if key in self.attempted:
            preview.unavailable = True
            return ""
        # Reserve the attempt before invoking the billable helper. Even a
        # cancellation or missing reply may already have incurred a charge.
        self.attempted.add(key)
        try:
            note = await candidate.describe_passive_image(image)
            note = truncate_to_tokens(
                str(note or "").strip(), VISION_ANALYSIS_MAX_TOKENS
            ).strip()
        except (Exception, asyncio.CancelledError):
            preview.unavailable = True
            raise
        if not note:
            preview.unavailable = True
        else:
            # Never retain the image itself. Limit reusable notes to one
            # queue's worth. Eviction does not grant another paid attempt.
            self.notes[key] = note
            if (
                len(self.notes)
                > AGENT_CALLBACK_QUEUE_MAX_ITEMS * CALLBACK_IMAGE_MAX_COUNT
            ):
                self.notes.popitem(last=False)
        return note


def _fingerprint(image):
    return hashlib.sha256(image.encode("utf-8")).digest()


def _image_source(cb):
    if cb.get("source_kind") != "plugin" or cb.get("origin") != "event":
        return ""
    name = str(cb.get("source_name") or "").strip()
    channel = str(cb.get("channel") or "")
    return name or (channel[7:] if channel.startswith("plugin:") else "")


def _unavailable(cb):
    preview = cb.get(_CAPTIONS)
    return (
        isinstance(preview, _Captions)
        and preview.unavailable
        and preview.images == tuple(cb.get("media_images") or ())
    )


def voice_candidates(callbacks):
    """Leave a failed plugin picture and its successors for a text turn.

    Filter before charging the voice budget. Never move these items to a
    second queue or acknowledge them as delivered.
    """
    blocked = set()
    result = []
    for cb in callbacks:
        source = _image_source(cb)
        if source and _unavailable(cb):
            blocked.add(source)
        if source not in blocked:
            result.append(cb)
    return result


def _collapse_plugin_snapshots(host):
    """Only passive image events from a named plugin are replacement snapshots."""
    sources = set()
    superseded = []
    for cb in reversed(host.pending_agent_callbacks):
        if (
            not isinstance(cb, dict)
            or cb.get("delivery_mode") != "passive"
            or cb.get("channel") == "topic_hook"
            or _unavailable(cb)
            or not cb.get("media_images")
            or cb.get(DELIVERY_RETRACTED_KEY)
            or cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
        ):
            continue
        source = _image_source(cb)
        if not source:
            continue
        if source in sources:
            cb[DELIVERY_RETRACTED_KEY] = True
            superseded.append(cb)
        sources.add(source)
    if superseded:
        host.filter_deliverable_callbacks(superseded)


async def prepare_passive_images(host, candidate, current, *, head=None):
    """Serialize lookups across direct delivery and renewal without claiming a cue."""
    from config import VISION_ANALYSIS_MAX_TOKENS
    from utils.tokenize import tokenizer_identity, truncate_to_tokens

    # Link the active and warming clients even if the queue is empty at
    # preheat. Neither raw images nor notes are retained on the long-lived
    # role manager after the logical voice session is retired.
    generation = getattr(host, "_session_generation", 0)
    owner = host.session
    if getattr(owner, "requires_passive_image_description", False) is not True:
        owner = candidate
    memo = getattr(owner, "_live_image_memo", None)
    if not isinstance(memo, _ImageMemo) or memo.generation != generation:
        owner._live_image_memo = memo = _ImageMemo(generation)
    candidate._live_image_memo = memo
    if not _has_passive(host):
        return

    def owns():
        return (
            current()
            and getattr(host, "_session_generation", 0) == generation
            and (host.session if head is not None else host.pending_session)
            is candidate
            and getattr(host.session, "waiting_for_voice_activation", False) is not True
            and not _standby_required(
                host, getattr(host, "_voice_session_activation_runtime", None)
            )
        )

    def queued(cb):
        return (
            owns()
            and not cb.get(DELIVERY_RETRACTED_KEY)
            and not cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY)
            and any(entry is cb for entry in host.pending_agent_callbacks)
            and not host._coalesce_entry_is_stale(cb)
            and bool(host.filter_deliverable_callbacks([cb]))
        )

    try:
        async with asyncio.timeout(_PREVIEW_SECONDS):
            if head is None:
                # A cold vocabulary load must not stall the audio loop.
                candidate.passive_budget_ready = False
                await asyncio.to_thread(tokenizer_identity)
                candidate.passive_budget_ready = True
            async with memo.analysis_lock:
                if not owns():
                    return
                if head is None:
                    _collapse_plugin_snapshots(host)
                    batch, _ = host._select_passive_callbacks_for_swap_prime(
                        require_media_ready=False, render=False, preview=True
                    )
                    prefix, _ = split_callbacks_by_image_budget(batch)
                else:
                    # Never wait for a later picture before delivering ready text.
                    prefix = [head]
                for cb in prefix:
                    images = tuple(cb.get("media_images") or ())
                    if not images or not queued(cb):
                        continue
                    preview = cb.get(_CAPTIONS)
                    if not isinstance(preview, _Captions) or preview.images != images:
                        cb[_CAPTIONS] = preview = _Captions(images)
                    per_image = max(1, VISION_ANALYSIS_MAX_TOKENS // len(images))
                    for image in images[len(preview.notes) :]:
                        note = await memo.describe(
                            candidate, image, lambda cb=cb: queued(cb), preview
                        )
                        if (
                            not queued(cb)
                            or tuple(cb.get("media_images") or ()) != images
                        ):
                            break
                        note = truncate_to_tokens(note, per_image).strip()
                        if not note:
                            return
                        preview.notes.append(note)
    except Exception as exc:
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
        character_name=host.lanlan_name,
        master_name=host.master_name,
    )
    return within_budget


def fit_passive_update(views, render, limit):
    """Find a FIFO prefix whose complete rendering fits one silent event."""
    from utils.tokenize import count_tokens

    text = render(views)
    if count_tokens(text) <= limit:
        return len(views), text
    # Only the original summary may replace optional detail. Never slice the
    # body of a fact, drop its image notes, or summarize on the audio path.
    first = views[0]
    best = render(views[:1]) if len(views) > 1 else text
    if count_tokens(best) > limit:
        if first.get("summary") and first.get("detail") != first["summary"]:
            brief = render([dict(first, detail="")])
            if count_tokens(brief) <= limit:
                return 1, brief
        return 0, ""

    low, high = 1, len(views)
    while high - low > 1:
        mid = (high + low) // 2
        text = render(views[:mid])
        if count_tokens(text) <= limit:
            low, best = mid, text
        else:
            high = mid
    return low, best


def _has_passive(host):
    return any(
        isinstance(cb, dict)
        and cb.get("delivery_mode") == "passive"
        and cb.get("channel") != "topic_hook"
        and not cb.get(DELIVERY_RETRACTED_KEY)
        for cb in getattr(host, "pending_agent_callbacks", ()) or ()
    )


def defer_passive_for_wake(host, session, selected=None):
    """Leave originals in the shared queue. Re-select all eligible cues on wake."""
    if getattr(session, "supports_deferred_context", False) is not True:
        return False
    runtime = getattr(host, "_voice_session_activation_runtime", None)
    if selected is not None:
        if not _standby_required(host, runtime):
            return False
        host._release_swap_prime_passive_claims(selected)
    elif not _has_passive(host):
        return False
    session.pending_passive_wake = True
    return True


def _active(host, session, connection):
    return (
        host.session is session
        and connection is not None
        and session.ws is connection
        and not session.waiting_for_voice_activation
        and session.pending_passive_wake is not True
        and getattr(host, "session_ready", False)
        and getattr(host, "is_active", False)
        and getattr(host, "input_mode", None) == "audio"
        and getattr(host, "_voice_lease_owner", "core") != "game"
        and not getattr(host, "_takeover_active", False)
        and not getattr(host, "_reload_pending", False)
        and not getattr(host, "session_closed_by_server", False)
        and not getattr(host, "is_hot_swap_imminent", False)
        and not _standby_required(
            host, getattr(host, "_voice_session_activation_runtime", None)
        )
    )


def schedule_passive_delivery(host):
    """Event-driven only. Enqueue never connects, triggers speech or waits for I/O."""
    session = getattr(host, "session", None)
    if type(
        getattr(session, "silent_context_token_limit", None)
    ) is not int or not _has_passive(host):
        return
    _collapse_plugin_snapshots(host)
    if session.waiting_for_voice_activation or _standby_required(
        host, getattr(host, "_voice_session_activation_runtime", None)
    ):
        defer_passive_for_wake(host, session)
        return
    connection = session.ws
    if not _active(host, session, connection):
        return
    task = getattr(session, "_passive_delivery_task", None)
    if task is None or task.done():
        session._passive_delivery_task = host._fire_task(
            _deliver_passive(host, session, connection)
        )


async def _deliver_passive(host, session, connection):
    """One writer per active session. Release all claims on every exit."""
    from utils.tokenize import tokenizer_identity

    def current():
        return _active(host, session, connection)

    try:
        # Keep a cold vocabulary load off the event loop. Re-select entries
        # afterwards: ordinary turn drains and coalescing still own the queue.
        await asyncio.to_thread(tokenizer_identity)
        while current() and _has_passive(host):
            with ExitStack() as claims:
                delivered = await stage_passive_context(
                    host, session, None, claims, current
                )
                if delivered is None:
                    continue
                if (
                    not delivered
                    or host.session is not session
                    or session.ws is not connection
                ):
                    break
                if not host._remove_swap_delivered_callbacks(delivered):
                    break
    except Exception as exc:
        logger.warning("Live background context deferred (%s)", type(exc).__name__)
    finally:
        session._passive_delivery_task = None
        # A complete receipt on the same socket settles that item even
        # if standby began in transit. Mark any unwritten tail for wake,
        # including a quick reactivation before the physical close.
        if host.session is session and (
            session.ws is not connection
            or _standby_required(
                host, getattr(host, "_voice_session_activation_runtime", None)
            )
        ):
            schedule_passive_delivery(host)


async def stage_passive_context(host, session, cutoff, claims, current):
    """Stage one whole event. None asks the active writer to reselect a changed queue."""
    loop = asyncio.get_running_loop()
    if cutoff is not None and loop.time() >= cutoff:
        return []
    # Until the writer is ready, text turns, replacement and expiry may
    # still remove these originals. Do not fence them behind a busy socket.
    selected, _ = host._select_passive_callbacks_for_swap_prime(
        require_media_ready=False, render=False, preview=True, target_session=session
    )
    if not selected:
        return []
    generation = session._connection_generation
    identity = (generation, selected[0].get("_callback_delivery_id"))
    if identity in getattr(session, "_unconfirmed_passive", ()):
        return []
    if (
        cutoff is None
        and selected[0].get("media_images")
        and session.requires_passive_image_description
    ):
        await prepare_passive_images(host, session, current, head=selected[0])
        if not current():
            return []
        # Keep any replacement or expiry that landed during image analysis.
        latest, _ = host._select_passive_callbacks_for_swap_prime(
            require_media_ready=False,
            render=False,
            preview=True,
            target_session=session,
        )
        if not latest or latest[0] is not selected[0]:
            return None
        selected = latest
    submitted = changed = False

    def allowed():
        nonlocal submitted, changed
        if not current() or session._connection_generation != generation:
            return False
        host._retract_stale_coalesced(ready)
        live = {id(cb) for cb in host.pending_agent_callbacks}
        if any(
            id(cb) not in live or cb.get(SWAP_PRIME_DELIVERY_CLAIM_KEY) for cb in ready
        ):
            changed = True
            return False
        if len(host.filter_deliverable_callbacks(ready)) != len(ready):
            changed = True
            return False
        # No await from here until the socket write. Keep the exact prefix
        # fenced through the server receipt and the final wake commit.
        for cb in ready:
            cb[SWAP_PRIME_DELIVERY_CLAIM_KEY] = True
        claims.callback(host._release_swap_prime_passive_claims, ready)
        submitted = True
        return True

    try:
        ready, text = host._render_claimed_passive_callbacks_for_swap_prime(
            selected, waking_session=session
        )
        if not text or not ready or (cutoff is not None and loop.time() >= cutoff):
            return []
        async with asyncio.timeout_at(cutoff):
            await session.prime_context(text, skipped=True, passive_guard=allowed)
        return ready if submitted else []
    except ConnectionError:
        raise
    except Exception as exc:
        if session.ws is None:
            raise ConnectionError("Live connection closed during activation") from None
        if changed:
            return None
        # After a write, absence of a receipt is ambiguous. Never retry it
        # for every enqueue on the same physical socket.
        if submitted:
            session._unconfirmed_passive = frozenset(
                (generation, cb.get("_callback_delivery_id")) for cb in ready
            )
        logger.warning("Live passive cue deferred (%s)", type(exc).__name__)
        return []
