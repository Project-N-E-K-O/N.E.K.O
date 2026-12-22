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

"""Compatibility exports for :mod:`services.visit.runtime.room`.

The original import path and class identities are kept for existing callers.
"""

from services.visit.runtime.room import (  # noqa: F401
    _GOODBYE_ONLY_REASON,
    _is_int,
    _LINE_MAX_ENCODED_BYTES,
    _ln_counter,
    _ln_of,
    _MINUTE_WINDOW_S,
    _other,
    _OWN_TEXT_WINDOW_S,
    _PeerLine,
    _SEEN_LNS_MAX,
    _side_prefix,
    _side_rank,
    _silences,
    _SILENCING_TRUNC_REASONS,
    _VALID_CROPS,
    _WRAP_REASONS,
    FINALIZE_MAX_LINES,
    FINALIZE_PROTOCOL_VIOLATION,
    FINALIZE_WRAP_UP,
    IncomingLineDone,
    IncomingLineStart,
    LineRef,
    Phase,
    ReplyPlan,
    RoomEffects,
    Side,
    SILENCING_TRUNC_REASONS,
    SpeakerKind,
    VISIT_ANOMALY_FINALIZE_COUNT,
    VISIT_CLAUSE_MAX_MS,
    VISIT_CROP_DEFAULT,
    VISIT_HUMAN_REPLY_GRACE_S,
    VISIT_LP_MAX,
    VISIT_LP_MAX_JUMP,
    VISIT_LP_REGRESS_MAX,
    VISIT_MAX_CAT_TURNS_WITHOUT_HUMAN,
    VISIT_MAX_LINES,
    VISIT_OUTBOX_PENDING_MAX_BYTES,
    VISIT_OWN_LINES_PER_MINUTE,
    VISIT_OWN_LINES_PER_VISIT,
    VISIT_OWN_TEXT_PER_10S,
    VISIT_PIECE_MAX_BYTES,
    VISIT_PIECES_MAX,
    VISIT_REORDER_BUFFER_MAX,
    VISIT_REPLY_GAP_S,
    VISIT_SPEAKING_ABORT_AFTER_S,
    VISIT_WRAP_UP_MAX_S,
    VISIT_WRAP_UP_PROPOSE_TIMEOUT_S,
    VISIT_WRAP_UP_STEP_S,
    VisitRoom,
    WRAP_REASON_BUDGET,
    WRAP_REASON_QUIET,
    WRAP_REASON_RECALL,
    WRAP_REASON_TIME_UP,
    WrapUpAction,
    WrapUpDecision,
    WrapUpPhase,
    WrapUpState,
)
