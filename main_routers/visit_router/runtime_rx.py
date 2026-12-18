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

"""Process identity and rate-limit adapters for the visit receive pipeline."""

from __future__ import annotations

import asyncio  # noqa: F401

from main_logic.visit.identity import JtiWindow, PeerBlocked, TicketRejected, verify_identity_ticket
from main_logic.visit.limits import RateChannel, channel_for
from main_logic.visit.subjects import derive_short_code
from main_routers.visit_router import local_context
from services.visit.runtime import receive as _svc
from services.visit.runtime.receive import (  # noqa: F401
    _DISPLAY_BACKLOG_MAX,
    _DISPLAY_QUEUE_MAX,
    _DROPPABLE_DISPLAY_TYPES,
    _HANDLERS,
    _REASON_MAX,
    clamp_peer_line,
    decode_addressee,
    decode_msg,
    defang_markdown_media,
    finalize_reason_for_peer_leave,
    GATE_PASS,
    IncomingLineDone,
    IncomingLineStart,
    is_reliable,
    LineDeltaAssembler,
    LineRef,
    logger,
    PeerInfo,
    PHASE_ACTIVE,
    PHASE_AWAITING,
    proto_compatible,
    ReceiveMixin,
    RoomEffects,
    side_of_ln,
    VISIT_CAT_SCENE_VERSION,
    VISIT_GOODBYE_MAX_CHARS,
)

_JTI_WINDOW = JtiWindow()
"""Accepted ticket ``jti`` values of this process (same room and vid may replay)."""


def _verify(ticket, **kwargs):
    return verify_identity_ticket(ticket, jti_window=_JTI_WINDOW, **kwargs)


_svc.ports.install(_svc.ReceivePorts(
    channel_for=channel_for,
    text_channel=RateChannel.TEXT,
    verify=_verify,
    peer_blocked=PeerBlocked,
    ticket_rejected=TicketRejected,
    derive_short_code=derive_short_code,
    prompt_lang=lambda: local_context.prompt_lang(),
))
