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

"""Visit domain services sunk out of ``main_routers/visit_router/``.

Provides framework-free domain state machines, local character context helpers,
bounded one-shot LLM invocation, N.E.K.O. Servers credentials/grant/preview
clients, public visit persona privacy/storage/generation workflows, speech,
upload and debrief. Each visit's session lifecycle, receive pipeline, dialogue,
cat scene and teardown are in the runtime subpackage. The application still
owns admission, account changes and the process-wide shutdown barrier.

Layering invariant: modules in ``services/visit/`` must never import
``fastapi``, ``starlette``, ``main_routers``, ``main_logic``, ``app``,
``plugin``, ``nekopower``, or ``services.knowledge``. Host capabilities from
higher or peer layers are supplied by typed bindings and late-binding slots in
:mod:`services.visit.host`.
"""

from .credentials import (
    InvitePreview,
    PubkeysState,
    VisitCredentials,
    VisitGrant,
    VisitServersError,
    allowed_livekit_hosts,
    banned_recently,
    cancel_pending_host_invites,
    cancel_visit_room,
    fetch_direct_visit_preview,
    fetch_invite_preview,
    fetch_pubkeys,
    fetch_visit_credentials,
    is_locally_blocked,
    redact_invite_paths,
    resolve_char_tag,
)
from .inbox_handoff import InboxHandoff, pending_speech_ids, route_progress
from .llm import OneShotLLM, VisitLLMUnavailable, one_shot, one_shot_llm
from .local_context import (
    CharacterContext,
    family_names_of,
    load_character_context,
    prompt_lang,
    protected_display_names,
    protected_live_display_names,
    speaker_label,
)
from .persona import (
    PersonaActionResult,
    PersonaGate,
    PersonaHooks,
    PersonaResult,
    PersonaUnavailable,
    PrivacyHit,
    VisitPersonaStore,
    card_hash,
    confirm_or_edit_persona,
    configure_persona,
    extract_sensitive_tokens,
    generate_visit_persona,
    persona_gate,
    persona_privacy_check,
    persona_state,
    persona_version,
    retire_persona,
    start_regeneration,
)
from .runtime_common import (
    ABORT_REASONS,
    FINALIZE_REASONS,
    LEAVE_REASON_FOR,
    NO_LEAVE_REASONS,
    WAITING_PHASES,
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
    "CharacterContext",
    "FINALIZE_REASONS",
    "InboxHandoff",
    "InvitePreview",
    "LEAVE_REASON_FOR",
    "NO_LEAVE_REASONS",
    "OneShotLLM",
    "PersonaActionResult",
    "PersonaGate",
    "PersonaHooks",
    "PersonaResult",
    "PersonaUnavailable",
    "PrivacyHit",
    "PubkeysState",
    "VisitCredentials",
    "VisitGrant",
    "VisitLLMUnavailable",
    "VisitPersonaStore",
    "VisitServersError",
    "WAITING_PHASES",
    "addressee_code",
    "allowed_livekit_hosts",
    "banned_recently",
    "cancel_pending_host_invites",
    "cancel_visit_room",
    "card_hash",
    "confirm_or_edit_persona",
    "configure_persona",
    "decode_addressee",
    "extract_sensitive_tokens",
    "family_names_of",
    "fetch_direct_visit_preview",
    "fetch_invite_preview",
    "fetch_pubkeys",
    "fetch_visit_credentials",
    "finalize_reason_for_peer_leave",
    "fixed_line_kind",
    "generate_visit_persona",
    "is_locally_blocked",
    "leave_reason_for",
    "load_character_context",
    "one_shot",
    "one_shot_llm",
    "other_side",
    "pending_speech_ids",
    "persona_gate",
    "persona_privacy_check",
    "persona_state",
    "persona_version",
    "prompt_lang",
    "protected_display_names",
    "protected_live_display_names",
    "redact_invite_paths",
    "resolve_char_tag",
    "retire_persona",
    "route_progress",
    "side_of_ln",
    "side_prefix",
    "speaker_label",
    "start_regeneration",
]
