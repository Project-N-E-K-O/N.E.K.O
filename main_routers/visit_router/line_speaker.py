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

"""Compatibility exports for :mod:`services.visit.line_speaker`.

The original import path and class identities are kept for existing callers.
"""

from services.visit.line_speaker import (  # noqa: F401
    _Callbacks,
    _GOODBYE_HOLD_WINDOW,
    _noop,
    _Piece,
    asyncio,
    Clause,
    ClauseSplitter,
    drive,
    EmotionTagFilter,
    estimate_speech_ms,
    FINISH_NO_WORKER,
    grapheme_safe_cut,
    LineHeader,
    LineResult,
    LineSpeaker,
    logger,
    OpenStream,
    PACED_AUDIO,
    PACED_ESTIMATE,
    ReleasedPiece,
    SpeechRouter,
    SpeechStream,
    VISIT_GOODBYE_MAX_CHARS,
    VISIT_SPEECH_PROGRESS_STALL_S,
    VISIT_TTS_START_FAILURES_LATCH,
    VISIT_TTS_START_TIMEOUT_S,
    VoiceState,
    WireBudget,
)
