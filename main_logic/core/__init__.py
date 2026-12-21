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
"""
This is the main logic file, responsible for managing the entire conversation flow. When TTS is not selected, the Omni model's native speech output is used via the OpenAI-compatible interface.
When TTS is selected, speech is synthesized through an extra TTS API. Note that the TTS API output is streamed and must interact with user input to implement interruption logic.
The TTS part uses two queues; one would normally suffice, but Aliyun's TTS API callbacks only support synchronous functions, so a response queue was added to asynchronously send audio data to the frontend.

Package layout (split from the former single-file ``main_logic/core.py``; the
import path ``main_logic.core`` is unchanged):

- ``_shared``: module-level constants, the package logger, and small pure
  helpers shared across the package.
- ``callback_render``: pure rendering helpers for agent-task callbacks and
  voice-swap injection strings.
- ``notices``: the prominent-notice buffer pool (single owner of the queue
  state).
- ``task_outcome``: composed collaborator owning companion-card staging,
  idempotent commit/withdraw framing, reconnect retry flushing, and deferred
  voice-reply attach waiters.
- ``session_start_guard``: composed collaborator owning session-start collision
  handling, failure classification, and circuit-breaker state transitions.
- ``session_renewal``: composed collaborator owning pending-session preparation
  cleanup, explicit renewal orchestration, and memory settlement barriers.
- ``proactive_context``: screen consent, capture requests and activity context.
- ``proactive_stream``: proactive turn claims, output commits and playback gating.
- ``session_shutdown``: disconnect, silence handling and ownership-aware cleanup.
- ``client_bootstrap``: client construction, lifecycle callbacks and listener recovery.
- ``reply_turn``: reply ownership, continuation links and deferred turn completion.
- ``tool_dispatch``: tool invocation, result routing and registry synchronization.
- ``tts_pipeline``: TTS worker lifecycle, interrupt acknowledgements and response delivery.
- ``asr_pipeline``: voice input routing, shared turn state and ASR recovery.
- ``manager``: ``LLMSessionManager`` -- ``__init__`` (the single home of
  every instance attribute) assembled from the domain mixin modules
  (``context_append``, ``focus``, ``tts_runtime``, ``turn``,
  ``tool_calling``, ``lifecycle``, ``proactive``, ``greeting``,
  ``streaming``, ``notify``, ``takeover``), which hold methods only.
- ``__init__``: re-exports the supported compatibility surface of the old
  module so retained imports and test monkeypatches
  (``main_logic.core.<attr>``) keep working unchanged. Helpers explicitly
  retired by later refactors are not recreated as facade aliases. Mixin
  methods read supported test-patchable symbols late through this module's
  namespace (see the re-export block below), which is exactly what tests
  patch.
"""
import asyncio
import contextvars
import json
import os
import struct  # For packing audio data
import re
import time
from collections import OrderedDict, deque
from dataclasses import dataclass
from difflib import SequenceMatcher
from functools import lru_cache
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional
from datetime import datetime
from websockets import exceptions as web_exceptions
from fastapi import WebSocket, WebSocketDisconnect
from utils.frontend_utils import contains_chinese, replace_blank, replace_corner_mark, remove_bracket, \
    is_only_punctuation, TtsStreamNormalizer, TtsBracketStripper, TtsMarkdownStripper
from utils.screenshot_utils import process_screen_data, overlay_avatar_annotation
from utils.external_route_registry import route_external_start_session
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.omni_offline_client import OmniOfflineClient, _is_safety_violation_signal
from main_logic.tts_client import (
    get_tts_worker,
    dummy_tts_worker,
    selected_configured_tts_preset_provider_key,
    selected_realtime_output_tts_provider_key,
    realtime_output_tts_provider_ready,
    tts_provider_falls_back_on_failure,
    tts_provider_uses_configured_preset_voice,
    resolve_tts_api_key,
    tts_worker_supports_completion,
    tts_provider_endpoint_runtime_identity,
    tts_provider_default_voice_identity,
    has_configured_local_custom_tts,
    resolve_fallback_custom_tts_voice_id,
    chosen_settings_tts_voice_id,
    TTS_PROVIDER_REGISTRY,
)
from main_logic.tool_calling import (
    ToolCall,
    ToolDefinition,
    ToolRegistry,
    ToolResult,
)
from utils.llm_client import AIMessage, HumanMessage
from main_logic.session_state import SessionStateMachine, SessionEvent, ProactivePhase, CognitionMode, TurnOwner
from main_logic.lifecycle_bus import LifecycleEventBus
from main_logic.proactive_delivery import (
    DELIVERY_RETRACTED_KEY,
    ProactiveDeliveryManager,
    resolve_callback_delivery_ack,
)
from main_logic.agent_event_bus import (
    dispatch_text_user_message,
    dispatch_user_utterance,
    publish_voice_transcript_observed_best_effort,
)
from utils.preferences import load_global_conversation_settings, aload_global_conversation_settings
from config import (
    MEMORY_SERVER_PORT,
    TOOL_SERVER_PORT,
    SESSION_ARCHIVE_TRIGGER_TOKENS,
    SESSION_TURN_THRESHOLD,
    AVATAR_INTERACTION_DEDUPE_MAX_ITEMS,
    HIDE_DIRTY_VOICE_TRANSCRIPTS,
    ANTI_REPEAT_EXEMPT_SOURCE_TAGS,
)
# FOCUS_MODE_ENABLED is read live with a function-local ``from config import
# FOCUS_MODE_ENABLED`` at each gate (re-imported per call → picks up a runtime
# toggle / test monkeypatch), consistent with how the SM/scorer read the other
# knobs at call time. Single import style keeps the module clean.
from config.prompts.prompts_sys import (
    _loc,
    SESSION_INIT_PROMPT, SESSION_INIT_PROMPT_AGENT,
    AGENT_TASKS_HEADER, AGENT_TASKS_NOTICE,
    SYSTEM_NOTIFICATION_TASK_ACTIVE,
    SYSTEM_NOTIFICATION_TASK_PASSIVE,
    SYSTEM_NOTIFICATION_EVENT_ACTIVE,
    SYSTEM_NOTIFICATION_EVENT_PASSIVE,
    SOURCE_DESCRIPTORS,
    TASK_STATUS_PHRASES,
    TASK_ACTION_PHRASES,
    CONTEXT_SUMMARY_TASK_HEADER, CONTEXT_SUMMARY_TASK_FOOTER,
    CONTEXT_SUMMARY_EVENT_HEADER, CONTEXT_SUMMARY_EVENT_FOOTER,
    RESULT_PARSER_PHRASES,
)
from config.prompts.prompts_memory import (
    RECALL_MEMORY_TOOL_DESCRIPTION,
    RECALL_MEMORY_TOOL_QUERY_DESCRIPTION,
    RECALL_MEMORY_TOOL_TIME_DESCRIPTION,
    RECALL_MEMORY_TOOL_NO_RESULT,
    RECALL_MEMORY_TOOL_NO_RESULT_LOOSEN,
    RECALL_MEMORY_TOOL_FOUND_HEADER,
)


from config.prompts.prompts_avatar_interaction import (
    _build_avatar_interaction_instruction,
    _build_avatar_interaction_memory_meta,
)
from utils.config_manager import _as_bool, get_config_manager, get_reserved
from utils.logger_config import get_module_logger
from utils.tts.native_voice_registry import (
    is_free_preset_voice_id,
    resolve_native_voice_for_routing,
)
from utils.api_config_loader import (
    get_livestream_config,
    is_livestream_active,
)
from utils.language_utils import normalize_language_code, get_global_language, get_global_language_full, is_supported_language_code
import threading
from threading import Thread
from queue import Queue, Empty
from uuid import uuid4
import numpy as np
import soxr
import httpx2 as httpx


# Re-exports from the package submodules. Supported names retained from the
# old single-file module stay importable as ``main_logic.core.<name>``. A
# private helper deliberately replaced by a public contract API is not kept
# merely because the old module imported it at top level. Every remaining
# import in this file is intentional even though the class body no longer
# lives here (ruff F401 is not enforced on this facade).
#
# Rebind/monkeypatch semantics: ``LLMSessionManager`` methods live in the
# mixin modules, whose functions resolve globals against their OWN module
# dict -- rebinding a facade attribute does not reach them by default. Every
# test-patched target on this facade (``monkeypatch.setattr(
# "main_logic.core.<attr>", ...)`` and the ``setattr(core_module, ...)``
# form): CROSS_MODE_RESTART_WAIT_SECONDS, HIDE_DIRTY_VOICE_TRANSCRIPTS,
# _CONTEXT_APPEND_DEFAULT_MAX_TOKENS, load/aload_global_conversation_settings,
# dispatch_text_user_message, is_livestream_active, process_screen_data,
# route_external_start_session,
# get_tts_worker and
# publish_voice_transcript_observed_best_effort therefore keeps working
# through a different mechanism: the mixins do not from-import those symbols
# but read them late via ``_core_facade.<attr>`` at every call site. When
# adding a NEW patch target on this facade, route its mixin read points
# through ``_core_facade`` the same way -- a bare-name read in a mixin would
# snapshot the import and silently miss the patch. For symbols moved into
# other submodules (e.g. ``_loc`` inside ``callback_render``), patch that
# submodule directly -- same contract as ``main_routers/system_router``
# (#2148).
#
# State-carrying objects (the notice queue/lock, the
# proactive ContextVars, ``_notified_legacy_voices``) are re-exported by
# reference; their single owner is the defining submodule.
# ``notices._prominent_notice_seq`` is intentionally NOT re-exported: the
# owner rebinds that int on every enqueue, so a facade snapshot would go
# stale immediately (no external reader exists).
from ._shared import (  # noqa: F401
    _REQUEST_ID_UNSET,
    _MAGIC_COMMAND_IMAGE_DROP_REQUEST_MAX,
    _VOICE_PROACTIVE_ACK_GRACE_S,
    _TEXT_SESSION_INPUT_TYPES,
    _IMAGE_INPUT_TYPES,
    _LIVE_VISION_STREAM_INPUT_TYPES,
    _CONTEXT_APPEND_DEDUP_TTL_SECONDS,
    _CONTEXT_APPEND_DEDUP_MAX_ENTRIES,
    _CONTEXT_APPEND_READY_FLUSH_MAX_PASSES,
    _CONTEXT_APPEND_DEFAULT_MAX_TOKENS,
    _CONTEXT_APPEND_SOURCE_MAX_TOKENS,
    _CONTEXT_APPEND_BARE_PRIME_SOURCES,
    _VOICE_ECHO_LOOKBACK_SECONDS,
    _VOICE_ECHO_LOOKBACK_CHARS,
    _VOICE_ECHO_MIN_NORMALIZED_CHARS,
    _VOICE_ECHO_MIN_WINDOW_CHARS,
    _VOICE_ECHO_SIMILARITY_THRESHOLD,
    _VOICE_ECHO_NORMALIZE_RE,
    _normalize_voice_echo_text,
    _looks_like_recent_ai_echo,
    logger,
    IDLE_SESSION_RESET_THRESHOLD_SECONDS,
    IDLE_SESSION_RESET_CHECK_INTERVAL_SECONDS,
    FRONTEND_START_SESSION_TIMEOUT_SECONDS,
    CROSS_MODE_RESTART_WAIT_SECONDS,
    _proactive_expected_sid,
    _proactive_expected_engagement,
    _proactive_turn_end_kind,
    _proactive_published_text_chunks,
    NO_RETRY_TTS_CODES,
    IMMEDIATE_REPORT_TTS_CODES,
    _STATIC_LOCALES_DIR,
    _load_locale_messages,
    _get_chat_locale_text,
    _START_LLM_CONCURRENT_ABORTED,
    ContextAppendResult,
    FreshScreenshot,
    _ReplyTurn,
    _purge_closed_tool_calls,
)
from .callback_render import (  # noqa: F401
    _STATUS_EMOJI,
    _format_callback_source,
    apply_role_placeholders,
    simplify_for_spoken_delivery,
    _render_callback_inner_item,
    _build_callback_instruction,
    _format_voice_swap_item,
    _render_pending_extra_replies_by_origin,
    _select_callbacks_within_token_budget,
)
from .notices import (  # noqa: F401
    _prominent_notice_queue,
    _prominent_notice_lock,
    enqueue_prominent_notice,
    peek_prominent_notices,
    drain_prominent_notices,
    remove_prominent_notices_by_codes,
    _notified_legacy_voices,
    enqueue_voice_migration_notice,
)
from .proactive_context import ProactiveContextAssembler  # noqa: F401
from .proactive_stream import ProactiveDeliveryCoordinator  # noqa: F401
from .session_shutdown import SessionShutdownCoordinator  # noqa: F401
from .client_bootstrap import ClientBootstrapCoordinator  # noqa: F401
from .reply_turn import ReplyTurnCoordinator  # noqa: F401
from .tool_dispatch import ToolDispatchCoordinator  # noqa: F401
from .tts_pipeline import TtsPipelineCoordinator  # noqa: F401
from .asr_pipeline import AsrPipelineCoordinator  # noqa: F401
from .task_outcome import (  # noqa: F401
    ManagerTaskOutcomeHost,
    TaskOutcomeCoordinator,
    TaskOutcomeHost,
)
from .session_start_guard import (  # noqa: F401
    ManagerSessionStartGuardHost,
    SessionStartGuardCoordinator,
    SessionStartGuardHost,
)
from .session_renewal import (  # noqa: F401
    ManagerSessionRenewalHost,
    SessionRenewalCoordinator,
    SessionRenewalHost,
)



# The class itself is assembled in ``manager`` from the domain mixin
# modules. Keep this import at the very bottom: it (indirectly) imports the
# mixin modules, which bind this partially-initialized facade module as
# ``_core_facade`` for late-binding reads of the test-patchable symbols
# re-exported above.
from .manager import LLMSessionManager  # noqa: F401
