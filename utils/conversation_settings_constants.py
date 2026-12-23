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

"""Protocol constants shared by conversation-settings persistence paths."""

WORK_COMPANION_KEYS = {"hobbies": "companionHobbies", "focus": "companionFocus"}
FIRST_WORK_MARKER = ".companion-hobbies-default"

ALLOWED_CONVERSATION_SETTINGS = frozenset({
    *WORK_COMPANION_KEYS.values(),
    "activityContextPromptEnabled",
    "proactiveChatEnabled",
    "proactiveVisionEnabled",
    "proactiveVisionChatEnabled",
    "proactiveNewsChatEnabled",
    "proactiveCommunityChatEnabled",
    "proactiveVideoChatEnabled",
    "proactivePersonalChatEnabled",
    "proactiveMusicEnabled",
    "proactiveMemeEnabled",
    "proactiveTheaterInviteEnabled",
    "mergeMessagesEnabled",
    "focusModeEnabled",
    "focusCognitionEnabled",
    # Automatically recall relevant memories before text replies (passive injection), enabled by default; backend reads use
    # MEMORY_SETTING_KEY in main_logic/turn_context.py.
    "autoMemoryRecallEnabled",
    "avatarReactionBubbleEnabled",
    # Write what she says in the bubble beside her head while the chat is folded into the yarn ball
    # (static/avatar/avatar-speech-words.js). Frontend only; default on.
    "avatarBubbleTextEnabled",
    "slopFilterEnabled",
    # Mask N.E.K.O's own chat history / option regions in screen frames sent
    # to the model (static/app/app-capture-mask.js). Frontend only; default on.
    "captureSelfUiMaskEnabled",
    "proactiveChatInterval",
    "proactiveVisionInterval",
    "subtitleEnabled",
    "userLanguage",
    "textGuardMaxLength",
    "noiseReductionEnabled",
    "independentAsrEnabled",
    "independentAsrProviderPreference",
    "voiceInputResourceOptimizationEnabled",
    # Visits (docs/design/visit-infrastructure.md section 3.7.6): visitEnabled defaults off;
    # visitMemoryEnabled defaults on and stays hidden from settings; visitVoiceEnabled defaults on.
    # Defaults are VISIT_*_DEFAULT in config/visit_settings.py.
    "visitEnabled",
    "visitMemoryEnabled",
    "visitVoiceEnabled",
    # Chat composer typing effect (frontend/react-neko-chat/src/composer/typingEffect.ts). Frontend only;
    # off by default. Kept here (not in per-window localStorage) because the desktop full chat
    # window lives in its own storage partition and only sees settings through this channel.
    "chatTypingEffectEnabled",
    "chatTypingEffectStyle",
})

# Keys added after archives were already in the wild. A complete archive from before them has
# none, and must still count as complete. Such an archive carries no reset marker, so clients only
# apply the keys it has: the restore writes these defaults in, or they would keep their old values.
# Must match the frontend defaults (_defaultConversationSettingsForReset in app-settings.ts).
CONVERSATION_RESTORE_DEFAULTS = {"chatTypingEffectEnabled": False, "chatTypingEffectStyle": "glow-line"}
_OPTIONAL_RESTORE_KEYS = frozenset({*WORK_COMPANION_KEYS.values(), *CONVERSATION_RESTORE_DEFAULTS})
REQUIRED_CONVERSATION_RESTORE_KEYS = ALLOWED_CONVERSATION_SETTINGS - _OPTIONAL_RESTORE_KEYS

# Accepted values for ``chatTypingEffectStyle``; the first frontend default is "glow-line".
# Must match TYPING_EFFECT_STYLES in frontend/react-neko-chat/src/composer/typingEffect.ts.
CHAT_TYPING_EFFECT_STYLES = frozenset({"glow-line", "starburst", "combo", "paw", "notes"})
# Accepted values for ``independentAsrProviderPreference``. "auto" follows the
# Core route; every other value must be a user-selectable provider key in
# main_logic/asr_client/_registry_meta.py (kept in sync by a unit test, since
# utils must not import main_logic).
INDEPENDENT_ASR_PROVIDER_PREFERENCES = frozenset({"auto", "faster_whisper"})


def normalize_independent_asr_provider_preference_handshake(
    value: object,
) -> str | None:
    """Validate the provider preference carried by a start_session handshake.

    ``None`` (field absent: older frontend, or a window whose value is not yet
    authoritative) defers to the persisted setting. Any other value that is not
    an accepted preference is treated as ``"auto"`` so a malformed handshake can
    never select an unintended provider.
    """

    if value is None:
        return None
    if isinstance(value, str) and value in INDEPENDENT_ASR_PROVIDER_PREFERENCES:
        return value
    return "auto"


MAX_SAFE_ASR_WRITE_ID = 9_007_199_254_740_991
MAX_SAFE_CONVERSATION_SETTINGS_REVISION = 9_007_199_254_740_991
ASR_WRITE_ID_MAX_FUTURE_SKEW_MS = 365 * 24 * 60 * 60 * 1000
CONVERSATION_SETTINGS_RESET_KEY = "_conversation_settings_reset"
