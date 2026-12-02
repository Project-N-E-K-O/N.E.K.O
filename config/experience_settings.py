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

"""Settings of the shared-experience store (``memory/experiences.py``).

A shared experience is one card per thing the user and the character went
through together: a show they watched, a game they played, a theater story,
a visit. Cards are written by the recent-history compression (riding its
existing model call) and by four structured channels; they are read only by
recall. Design: ``docs/design/shared-experience-memory.md``.
"""

# ---- What one card may hold ----
EXPERIENCE_TITLE_MAX_TOKENS = 48
"""Token cap of a card title (a work or activity name)."""

EXPERIENCE_PROGRESS_MAX_TOKENS = 48
"""Token cap of the progress field ("episode 3", "chapter 2, the wind ridge")."""

EXPERIENCE_SUMMARY_MAX_TOKENS = 160
"""Token cap of the summary field: what the two of them did or talked through."""

EXPERIENCE_NOTES_MAX_TOKENS = 100
"""Token cap of the notes field: what a later conversation added to a card
that a structured channel owns (its summary stays the channel's)."""

EXPERIENCE_OUTCOME_MAX_TOKENS = 64
"""Token cap of the outcome field (how it ended, when it has)."""

EXPERIENCE_REACTION_MAX_TOKENS = 80
"""Token cap of the user's reaction field."""

EXPERIENCE_ENTRY_MAX_TOKENS = 320
"""Token cap of the rendered card text (the string recall searches, embeds and shows).
- Upstream: the fields above, joined by code. Their caps add up to more than
  this on purpose: a card rarely fills every field, and the join is cut here.
- Downstream: recall renders at most RECALL_RENDER_ENTRY_MAX_TOKENS (400) of it."""

# ---- How many cards ----
EXPERIENCE_MAX_ACTIVE = 200
"""Cards kept in the active file. Past this, the least recently updated cards
move to this device's cold shards (``experience_cold/``): not recalled, not in
the cloud save. Finished cards and stale ongoing ones go first. Bounds the
recall pool and the vector matrix."""

EXPERIENCE_ONGOING_STALE_DAYS = 90
"""Days without an update after which an "ongoing" card is moved to cold
storage as readily as a finished one. A summary writes "ongoing" whenever it
cannot tell, so most cards a conversation makes stay ongoing for good; left
alone they would fill the active file and push every finished card out the
moment it was written. A season-long show is still updated well within this."""

EXPERIENCE_OPS_PER_COMPRESS_MAX = 4
"""Card changes accepted from one compression. More than this in one summary
is the model listing topics, not experiences; the rest are dropped."""

# ---- The catalog shown to the compression model ----
EXPERIENCE_ACTIVE_CATALOG_MAX = 8
"""Cards listed to the compression model so it can update one by id instead of
creating a second card for the same show or game."""

EXPERIENCE_CATALOG_RECENT_DAYS = 30
"""A finished card stays in the catalog this long after its last update; an
ongoing one is always eligible."""

EXPERIENCE_CATALOG_LINE_MAX_TOKENS = 64
"""Token cap of one catalog line (id, kind, state, title, progress)."""

# ---- Duplicates and replays ----
EXPERIENCE_DEDUP_WINDOW_DAYS = 30
"""A new card whose title matches one updated within this window updates that
card instead (the model did not use the id from the catalog)."""

EXPERIENCE_APPLIED_SPANS_MAX = 64
"""Fingerprints of the compressed message spans already applied. A span seen
again (a restored recent file, a replayed commit) changes nothing."""

EXPERIENCE_FORGET_FENCE_SECONDS = 600
"""After cards are removed for a forgotten subject, a write naming that subject
is refused for this long: a diary commit already in flight when the user
forgot the person must not put the card back."""

EXPERIENCE_FORGET_FENCES_MAX = 256
"""Forget fences kept (oldest dropped first); each lives only the seconds above."""

# ---- Recall ----
TURN_CONTEXT_MAX_EXPERIENCES = 1
"""Cards among the memories one reply is shown unasked. They share the memory
kind's TURN_CONTEXT_MAX_ITEMS_PER_KIND slots; this only caps their share."""

EXPERIENCE_SAME_THING_TITLE_MIN_CHARS = 2
"""Shortest normalized title that may mark a fact as "the same thing" as a card
when both would be shown (the fact then gives way). Shorter titles match too
much to be evidence."""

EXPERIENCE_SAME_THING_ALPHABETIC_TITLE_MIN_CHARS = 4
"""The same floor for a title written in an alphabet, counted in letters and
digits. Such a title is matched as whole words, and a two- or three-letter one
("Up", "Her") is too often just a word of the sentence."""

# ---- Structured channels ----
EXPERIENCE_CHANNEL_TEXT_MAX_CHARS = 4000
"""Longest field a structured channel may send (cut to the token caps above on
arrival); only bounds the request body."""
