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

"""Mini-game invitation and proactive-source decay settings."""

MINI_GAME_INVITE_ENABLED = True
"""Master switch for the mini-game invitation shortcut (enabled by default).
- Purpose: after proactive_chat passes propensity / skip_probability / restricted_screen_only
  gates, use MINI_GAME_INVITE_TRIGGER_PROBABILITY to shortcut to inviting the player to a
  mini-game, skipping Phase 1/2 LLM. Disabling this switch prevents the branch entirely, returning proactive_chat
  to purely source-driven behavior.
- Upstream: main_routers/system_router._maybe_deliver_mini_game_invite."""

MINI_GAME_INVITE_TRIGGER_PROBABILITY = 0.02
"""Probability that each eligible ordinary proactive chat takes the invite shortcut.
- Values: [0.0, 1.0]; 0.0 disables it (equivalent to ENABLED=False), 1.0 always invites.
- Ordinary proactive chat now only auto-invites theater (MINI_GAME_INVITE_AVAILABLE_GAMES);
  0.02 preserves theater's original ~2% share from the prior 0.12 / 6 six-way split.
- Upstream: random.random() < this value -> hit -> take the invitation shortcut."""

MINI_GAME_INVITE_COOLDOWN_AFTER_ACCEPT_SECONDS = 2 * 3600
"""Minimum quiet period in seconds after accept (default 2h).
- Combined with MINI_GAME_INVITE_COOLDOWN_CHATS: both thresholds must pass before rolling again.
- Upstream: time check in _mini_game_invite_in_cooldown (state.last_response_choice='accept').
- History: originally a shared 1h (reduced from 24h in PR follow-up #1), later split into accept/decline
  thresholds: accept feels like just finishing a game, so shorter (2h); decline signals disinterest, extended to 5h
  to avoid repeated short-term interruptions. Both still share the same 10-chat gate."""

MINI_GAME_INVITE_COOLDOWN_AFTER_DECLINE_SECONDS = 5 * 3600
"""Minimum quiet period in seconds after decline (default 5h).
- Combined with MINI_GAME_INVITE_COOLDOWN_CHATS: both thresholds must pass before rolling again.
- Upstream: time check in _mini_game_invite_in_cooldown (state.last_response_choice='decline').
- Longer than accept because decline explicitly signals no desire to play, making quick repeat invitations unpleasant; 5h exceeds
  the usual asking-again-minutes-after-rejection window without imposing silence for a whole day."""

MINI_GAME_INVITE_NEW_USER_FORCE_AT: int | None = None
"""Optional forced invite on a new user's Nth successfully delivered proactive chat.
- None (default) disables the forced first-time invite now that mini-games have explicit
  manual toolbar entry points and ordinary proactive chat only auto-invites theater.
- When set to an integer >= 1: for a new user (persisted ever_delivered is False) with
  ``proactive_chat_total >= N - 1``, bypass the probability roll while still respecting
  propensity / working status / unfinished_thread / cooldown and other gates.
- Upstream: force-first branch in _attempt_mini_game_invite_delivery."""

MINI_GAME_INVITE_AVAILABLE_GAMES: tuple[str, ...] = (
    "theater",
)
"""Available game_type list for ordinary proactive chat invitations.
- Ordinary proactive chat only auto-invites theater (gated on proactiveTheaterInviteEnabled).
  The five mini-games (soccer, badminton, drawing_guess, air_basketball, watch-together)
  are no longer auto-invited during ordinary proactive chat and instead launch via manual
  toolbar entry points, slash commands, or work-break rest reminders.
- On a hit, select one via random.choice and retrieve its text from
  config.prompts.prompts_proactive.MINI_GAME_INVITE_LINES_BY_GAME[game_type].
- Order is irrelevant (random.choice); use a tuple to prevent runtime mutation."""

WORK_BREAK_INVITE_AVAILABLE_GAMES: tuple[str, ...] = (
    "soccer",
    "badminton",
    "drawing_guess",
    "air_basketball",
    "watch-together",
    "theater",
)
"""Available game_type list for focused-work break reminders.
- When a work-break reminder pivots into a rest+game invitation, all five mini-games remain
  eligible alongside theater (which still respects proactiveTheaterInviteEnabled), subject
  to readiness checks (e.g. watch-together) and per-character cooldowns.
- Order is irrelevant (random.choice); use a tuple to prevent runtime mutation."""

MINI_GAME_INVITE_COOLDOWN_CHATS = 10
"""Number of further successfully delivered proactive chats required after an invitation response.
- Both this and MINI_GAME_INVITE_COOLDOWN_AFTER_{ACCEPT,DECLINE}_SECONDS must pass;
  failure of either keeps suppression active. The chat gate is shared across accept/decline, not split by choice.
- Upstream: count check in _mini_game_invite_in_cooldown."""

MINI_GAME_INVITE_LATER_SUPPRESS_SECONDS = 5 * 60
"""Short-term reroll suppression in seconds after the user chooses later (default 5min).
- D2 semantics: reset state (clear delivered_at/responded_at/chats_since_response,
  restoring force-first and ordinary 10% rolls), but add a ``suppressed_until`` soft gate;
  ``_mini_game_invite_in_cooldown`` still returns True during this period, preventing another immediate proactive
  invitation, effectively ask me later. Only after this window does the next proactive chat roll again.
- Upstream: 'later' action at endpoint /api/mini_game/invite/respond."""

MINI_GAME_LAUNCH_URL_BY_GAME: dict[str, str] = {
    'theater': '/theater',
    'soccer': '/soccer_demo',
    'badminton': '/badminton_demo',
    'air_basketball': '/air_basketball',
    'watch-together': '/watch_together',
    'drawing_guess': '/drawing_guess_demo',
}
"""game_type -> actual page URL. Frontend `window.open(url)` is intercepted by Electron's main-process
``setWindowOpenHandler`` to create a separate BrowserWindow (a new tab in ordinary browsers); URLs
include ``?lanlan_name=...&session_id=...`` query parameters. Add an entry for each new mini-game."""

MINI_GAME_INVITE_FORCE_GAME_TYPE: str | None = None
"""[Temporary debugging flag] When non-None, every eligible proactive chat takes the mini-game invitation shortcut,
using this value as game_type, bypassing activity_snapshot / propensity / away /
unfinished_thread / cooldown / probability / force-first / user toggle and all other
gates; only the ``MINI_GAME_INVITE_ENABLED`` master switch remains as a final kill switch.
- Values: None disables it (production default); otherwise a valid key such as 'soccer' in ``MINI_GAME_INVITE_LINES_BY_GAME``.
  Invalid keys produce a warning and skip delivery.
- Purpose: manually testing the three-context UI locally without waiting for N-1 proactive chats for force-first or
  repeatedly restarting fixtures to adjust cooldowns. Do not enable in production.
- Upstream: ``main_routers/system_router._maybe_deliver_mini_game_invite``."""

PROACTIVE_SOURCE_HARD_SKIP_SECONDS = 5 * 3600
"""Hard window for proactive-chat source decay history (p_skip=1.0).
- Purpose: always skip the same URL within 5h; afterward decay exponentially using its kind's half-life.
- Upstream: system_router._should_skip_source."""

PROACTIVE_SOURCE_HALF_LIFE_BY_KIND: dict[str, float] = {
    'web': 3 * 86400.0,
    'image': 3 * 86400.0,
    'music': 1 * 86400.0,
}
"""Per-kind p_skip half-life in seconds outside the hard window.
- web/image: 3d (news / memes have relatively low repetition costs and gradually return).
- music: 1d (small library, more frequent rotation).
- Purpose: lookup by system_router._half_life_for."""

PROACTIVE_SOURCE_HALF_LIFE_DEFAULT = 3 * 86400.0
"""Fallback half-life when _BY_KIND has no match."""

PROACTIVE_SOURCE_FORGET_P = 0.05
"""Forget a source from decay history when p_skip falls below this threshold (naturally bounding file size).
- With current parameters: forget music after ≈4.5d, web/image after ≈13d."""

EMOTION_ANALYSIS_MAX_TOKENS = 256
"""Sentiment-analysis LLM max_completion_tokens.
- Purpose: return sentiment labels, confidence, and optional emoji.
- Upstream: LLM output (including possible Gemini markdown wrappers).
- Room for models that always think: the cap covers reasoning + answer. At 64,
  MiniMax-M3.1-Flash spent 63 tokens reasoning once in ten and returned no answer
  (2026-12-04); the answer itself is about 20 tokens."""


# Reuse the existing outward emotion decision; no additional inference.
MESSAGE_REACTION_CONFIDENCE_THRESHOLD = 0.72
MESSAGE_REACTION_EMOJIS_BY_EMOTION = {
    "happy": ("😊", "😄", "🥰", "✨", "🎉"),
    "sad": ("😢", "🥺", "🤗", "💧"),
    "surprised": ("😮", "😲", "👀", "❗"),
    "angry": ("😤", "😠", "💢", "😾"),
}

# ---- Messenger cat deep proactive chat (NekoPower ON) ----
PROACTIVE_MESSENGER_TIMEOUT_SECONDS = 30.0
"""Overall HTTP timeout in seconds for POST /nekopower/dialogue/proactive_turn.
- Purpose: hard client-side deadline on main_logic/proactive_chat -> agent_server.
  Exceeding this cancels the request and falls back seamlessly to legacy Phase 2.
- Rationale: slightly higher than PROACTIVE_MESSENGER_TURN_TIMEOUT_SECONDS so the
  agent server can return a structured fallback=True timeout before the socket drops."""

PROACTIVE_MESSENGER_TURN_TIMEOUT_SECONDS = 25.0
"""Per-turn execution timeout hint (seconds) passed to /nekopower/dialogue/proactive_turn.
- Purpose: bounds the Messenger cat dialogue turn on the agent server side.
- Upstream: matches the legacy Phase 2 25s latency envelope while leaving 5s margin
  below PROACTIVE_MESSENGER_TIMEOUT_SECONDS for clean fallback framing."""

PROACTIVE_MESSENGER_MAX_REQUESTS = 3
"""Maximum model/tool request rounds per Messenger cat proactive turn.
- Purpose: caps multi-step recall/inspection loops so proactive turns stay concise
  and bounded in both latency and token cost."""

PROACTIVE_MESSENGER_MAX_OUTPUT_TOKENS = 300
"""Maximum output tokens requested for a Messenger cat proactive turn.
- Purpose: matches PROACTIVE_PHASE2_OUTPUT_MAX_TOKENS so proactive replies stay
  short and conversational before local output guards run."""

PROACTIVE_MESSENGER_SYSTEM_CONTEXT_MAX_TOKENS = 2000
"""Token budget for stable persona system_context sent to /nekopower/dialogue/proactive_turn.
- Purpose: bounds caller-supplied persona framing before wire serialization."""

PROACTIVE_MESSENGER_PROMPT_MAX_TOKENS = 4000
"""Token budget for per-turn dynamic prompt_text sent to /nekopower/dialogue/proactive_turn.
- Purpose: bounds memory/source/activity/directive cues with head+tail truncation
  so closing format instructions and [PASS] rules are preserved."""

PROACTIVE_MESSENGER_MAX_IMAGE_BASE64_CHARS = 2 * 1024 * 1024
"""Maximum base64 character length for one inbound desktop screenshot image.
- Purpose: prevents oversized screenshots from bloating the HTTP payload or
  runtime image budget; compressed 720p JPEG screenshots are typically 40-200KB."""

PROACTIVE_FOR_OWNER_QUEUE_MAX_TOKENS = 200
"""Token ceiling for the untrusted ``for_owner`` inbox block injected into proactive turns.
- Purpose: bounds external channel summaries surfaced between ``rendered`` and ``trigger``
  without touching ``system_context`` or bloating proactive prompt budgets."""

# ---- Body-side silent side-answer (POST /internal/agent/side_answer) ----
SIDE_ANSWER_NEW_DIALOG_TOTAL_MAX_TOKENS = 7_500
"""Hard ceiling on the bounded ``/new_dialog`` snapshot fed into ``side_answer``.
- Purpose: prevents 60,000-token ``recent.json`` files from blowing model context
  while keeping persona, opening memo, and newest recent turns within <= 8,000 tokens."""

SIDE_ANSWER_OPENING_MEMO_MAX_TOKENS = 800
"""Token budget reserved for the opening compressed summary memo inside ``/new_dialog``."""

SIDE_ANSWER_HISTORY_TAIL_MAX_TOKENS = 2_600
"""Token budget reserved for the newest recent dialogue tail lines from ``/new_dialog``."""

SIDE_ANSWER_LIVE_TAIL_MAX_TOKENS = 800
"""Token budget for deduplicated unflushed live turns read from the main-process session manager."""

SIDE_ANSWER_MEMORY_RECALL_MAX_TOKENS = 800
"""Token budget for the single programmatic memory recall block in ``side_answer``."""

SIDE_ANSWER_QUESTION_MAX_TOKENS = 400
"""Token budget for the incoming cross-session question passed to ``side_answer``."""

SIDE_ANSWER_OUTPUT_MAX_TOKENS = 600
"""``max_completion_tokens`` cap for a body-side ``side_answer`` response."""

SIDE_ANSWER_TIMEOUT_SECONDS = 30.0
"""Overall LLM invocation timeout (seconds) for one body-side ``side_answer`` call."""

SIDE_ANSWER_RECALL_BUDGET_MS = 800
"""Programmatic recall latency budget (milliseconds) for ``side_answer`` memory lookup."""
