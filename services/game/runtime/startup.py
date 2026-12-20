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

"""Bind a newly admitted game route to its session manager under the host's locks."""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from typing import Any

from utils.takeover_lease import TakeoverLease

from .lifecycle import _TAKEOVER_CALLBACK_INBOX_KEY, _TAKEOVER_LEASE_KEY, _TAKEOVER_TOKEN_KEY


async def start_takeover(
    state: dict,
    manager: Any,
    *,
    game_type: str,
    dispatcher: Callable[..., Awaitable[Any]],
    bind_lease: Callable[..., bool],
    deactivate: Callable[[dict, str], None],
    release_lease: Callable[[dict], bool],
    release_takeover: Callable[..., bool],
    new_inbox: Callable[[], Any],
    close_inbox: Callable[..., None],
    start_watch_speech: Callable[..., Awaitable[None]],
    log: logging.Logger,
) -> bool:
    """Return False if ownership was lost. The caller owns both admission locks.

    Acquire and publish the token before the first suspension. A failed start
    must not launch postgame or send a window-open event. Rollback runs under
    the same locks and a release failure leaves the token available for retry.
    """
    try:
        token = manager.acquire_takeover("game", dispatcher)
    except (Exception, asyncio.CancelledError):
        deactivate(state, "takeover_acquire_failed")
        release_lease(state)
        raise
    state[_TAKEOVER_TOKEN_KEY] = token

    def clear_token() -> None:
        if state.get(_TAKEOVER_TOKEN_KEY) is token:
            state.pop(_TAKEOVER_TOKEN_KEY, None)

    def lost_lease() -> bool:
        # The lease hook has already attempted to release this token.
        deactivate(state, "lease_terminated")
        state.pop(_TAKEOVER_LEASE_KEY, None)
        close_inbox(state, manager, handoff=False)
        return False

    failure = "takeover_bind_failed"
    try:
        lease = state.get(_TAKEOVER_LEASE_KEY)
        if isinstance(lease, TakeoverLease) and not bind_lease(
            manager, token, lease,
            is_token_current=lambda candidate: state.get(_TAKEOVER_TOKEN_KEY) is candidate,
            on_released=clear_token,
        ):
            return lost_lease()

        if game_type in {"watch-together", "drawing_guess"}:
            # These routes speak callbacks themselves instead of ordinary proactive delivery.
            failure = "takeover_inbox_failed"
            inbox = new_inbox()
            state[_TAKEOVER_CALLBACK_INBOX_KEY] = inbox
            if manager.set_takeover_callback_sink(token, inbox.accept) is False:
                deactivate(state, "takeover_superseded")
                release_takeover(state, manager)
                return False
            if game_type == "watch-together":
                failure = "speech_takeover_failed"
                await start_watch_speech(state, manager)
                if state.get(_TAKEOVER_TOKEN_KEY) is not token:
                    return lost_lease()
    except (Exception, asyncio.CancelledError):
        # The watch speech adapter can already have rolled back and unmuted
        # this token. Never release it twice or unmute a newer owner.
        if state.get(_TAKEOVER_TOKEN_KEY) is token:
            deactivate(state, failure)
            try:
                release_takeover(state, manager)
            except Exception as exc:
                log.warning("game startup takeover release needs retry: %s", type(exc).__name__)
        raise
    return True
