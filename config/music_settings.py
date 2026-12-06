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

"""Listening context: what the model may read about the music playing now.

The player's receipts keep a per-character record of the current track. While
that record is live, a text reply is offered two read-only tools (the player
state and the pet's listening observation); otherwise neither the tools nor
their usage notes reach the request.
"""

# ---- When the music tools are offered ----
MUSIC_CONTEXT_RECENT_SECONDS = 600
"""How long after the last paused / ended / error receipt the tools stay offered, seconds.
- Playing and buffering keep them offered for as long as the player's connection lives.
- Ten minutes covers "what was that song?" right after it ended, and keeps a
  long-idle player out of every later request."""

LISTENING_OBSERVATION_MAX_AGE_SECONDS = 30
"""A listening observation captured by the page is evidence for this long, seconds."""

LISTENING_CONTEXT_MAX_TOKENS = 450
"""Token budget of one listening observation handed back by its tool."""

MUSIC_STATE_MAX_TOKENS = 300
"""Token budget of one player-state result handed back by its tool."""

# ---- Whole-track mood classification (recognition tier) ----
MUSIC_MOOD_INPUT_MAX_TOKENS = 1800
"""Token budget of the song data (title, artist, tags, lyrics) sent for one classification."""

MUSIC_MOOD_OUTPUT_MAX_TOKENS = 256
"""Output token ceiling of one classification (the answer is a four-field JSON object)."""

MUSIC_MOOD_MODEL_TIMEOUT_SECONDS = 12
"""Timeout of the model request of one classification, seconds."""

MUSIC_MOOD_TOTAL_TIMEOUT_SECONDS = 19
"""Timeout of one classification including the lyrics fetch, seconds."""

MUSIC_MOOD_CACHE_MAX_ITEMS = 256
"""Classified tracks kept in memory (oldest dropped first)."""

MUSIC_MOOD_CACHE_TTL_SECONDS = 86400
"""How long a classified track's result is kept, seconds."""

MUSIC_MOOD_UNKNOWN_TTL_SECONDS = 300
"""How long an undetermined result (no lyrics, failure, timeout) is kept before retrying, seconds."""

MUSIC_MOOD_MAX_PENDING = 2
"""Classifications allowed to run at the same time."""

MUSIC_MOOD_MAX_STARTS_PER_MINUTE = 6
"""Classifications allowed to start in any sixty seconds."""

MUSIC_MOOD_MIN_CONFIDENCE = 0.6
"""Below this confidence a mood is treated as unknown (default listening pose, no mood in context)."""
