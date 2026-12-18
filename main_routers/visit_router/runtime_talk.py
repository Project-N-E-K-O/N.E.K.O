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

"""Mirror and client bindings for the visit speaking pipeline."""

from __future__ import annotations

import asyncio  # noqa: F401

from config.visit_settings import VISIT_CEREMONY_TIMEOUT_S, VISIT_GOODBYE_LLM_TIMEOUT_S, VISIT_LLM_TIMEOUT_S
from main_routers.visit_router import session_pool
from main_routers.visit_router.line_speaker import LineSpeaker, drive
from services.visit.runtime import talk as _svc
from services.visit.runtime.talk import (  # noqa: F401
    _await_stray,
    _drop_new_messages,
    _LineRun,
    _purge_untracked,
    _settle_or_abandon,
    _stream_bounded,
    _without_repeated_speaker_prefix,
    addressee_code,
    append_visit_message,
    clamp_peer_line,
    clamp_text_utf8,
    decode_addressee,
    defang_markdown_media,
    estimate_speech_ms,
    estimate_turn_usage,
    fixed_line_kind,
    get_module_logger,
    LINE_ABORT_REASONS,
    LineHeader,
    LineRef,
    LineResult,
    logger,
    make_envelope_nonce,
    NATURAL_REASONS,
    PHASE_WRAP_UP,
    redact_outbound,
    ReleasedPiece,
    ReplyPlan,
    sanitize_relay_text,
    side_prefix,
    SILENCING_TRUNC_REASONS,
    sort_key,
    sort_visit_history,
    strip_emotion_tags,
    TalkMixin,
    trim_visit_history,
    VISIT_HUMAN_LINE_MAX_TOKENS,
    VISIT_LLM_ERROR_FINALIZE_COUNT,
    VISIT_STREAM_DELTAS,
    WAITING_PHASES,
    wrap_nonce_envelope,
)
from utils.visit_wire import fit_text_to_wire

_BUSY_RETRY_S = 1.0
_LINE_CLOSE_WAIT_S = 5.0
_HOME_TURN_WAIT_S = 30.0
_HOME_TURN_START_S = 3.0
_LLM_SETTLE_S = 2.0


def _mirror_meta(**kwargs) -> dict:
    from main_logic.mirror_meta import build_mirror_meta

    return build_mirror_meta(**kwargs)


_svc.ports.install(_svc.TalkPorts(
    mirror_meta=lambda **kw: _mirror_meta(**kw),
    new_speaker=lambda **kw: LineSpeaker(**kw),
    drive=lambda speaker, **kw: drive(speaker, **kw),
    close_session=lambda session: session_pool.close_visit_session(session),
    fit_text=lambda *args, **kw: fit_text_to_wire(*args, **kw),
    stream=lambda *args, **kw: _stream_bounded(*args, **kw),
    settle_timeout=lambda: _LLM_SETTLE_S,
    llm_timeout=lambda: VISIT_LLM_TIMEOUT_S,
    busy_retry=lambda: _BUSY_RETRY_S,
    line_close=lambda: _LINE_CLOSE_WAIT_S,
    home_turn_wait=lambda: _HOME_TURN_WAIT_S,
    home_turn_start=lambda: _HOME_TURN_START_S,
    ceremony_timeout=lambda: VISIT_CEREMONY_TIMEOUT_S,
    goodbye_timeout=lambda: VISIT_GOODBYE_LLM_TIMEOUT_S,
))
