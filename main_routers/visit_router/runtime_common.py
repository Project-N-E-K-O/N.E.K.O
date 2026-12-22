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

"""Thin compatibility facade for visit runtime constants and reason tables.

Domain definitions live in ``services/visit/runtime_common.py``.
"""

from __future__ import annotations

from services.visit.runtime_common import (  # noqa: F401
    ABORT_REASONS,
    EXPLICIT_VENDOR_LEAVES,
    FINALIZE_REASONS,
    KICKED_VENDOR_REASONS,
    LEAVE_REASON_FOR,
    NATURAL_REASONS,
    NO_LEAVE_REASONS,
    PEER_LEFT_REASONS,
    PHASE_ACTIVE,
    PHASE_AWAITING,
    PHASE_ENDED,
    PHASE_ENDING,
    PHASE_INVITE_READY,
    PHASE_JOINING,
    PHASE_PENDING,
    PHASE_WRAP_UP,
    STATUS_FOR_REASON,
    WAITING_PHASES,
    _FIXED_LINE_KIND,
    _PEER_LEAVE_SAME,
    addressee_code,
    decode_addressee,
    finalize_reason_for_peer_leave,
    fixed_line_kind,
    leave_reason_for,
    other_side,
    side_of_ln,
    side_prefix,
)

__all__ = [
    "ABORT_REASONS",
    "EXPLICIT_VENDOR_LEAVES",
    "FINALIZE_REASONS",
    "KICKED_VENDOR_REASONS",
    "LEAVE_REASON_FOR",
    "NATURAL_REASONS",
    "NO_LEAVE_REASONS",
    "PEER_LEFT_REASONS",
    "PHASE_ACTIVE",
    "PHASE_AWAITING",
    "PHASE_ENDED",
    "PHASE_ENDING",
    "PHASE_INVITE_READY",
    "PHASE_JOINING",
    "PHASE_PENDING",
    "PHASE_WRAP_UP",
    "STATUS_FOR_REASON",
    "WAITING_PHASES",
    "addressee_code",
    "decode_addressee",
    "finalize_reason_for_peer_leave",
    "fixed_line_kind",
    "leave_reason_for",
    "other_side",
    "side_of_ln",
    "side_prefix",
]
