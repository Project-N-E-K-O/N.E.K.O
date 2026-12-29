# -- coding: utf-8 --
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

import asyncio  # noqa: F401 - compatibility export and sibling dependency

import os  # noqa: F401 - compatibility export and sibling dependency

import uuid  # noqa: F401 - compatibility export and sibling dependency

import websockets  # noqa: F401 - compatibility export and sibling dependency
# Explicit, because `websockets.exceptions` is NOT reachable as a lazy
# attribute on the package (measured on 15.0.1: it raises AttributeError
# until some submodule import pulls it in). `handle_messages` names it in
# except clauses, and today those only resolve because `connect()` ran
# first and imported `websockets.asyncio.client` as a side effect. That
# holds in production and does not hold anywhere else — a test driving
# the receive loop over a fake socket hits AttributeError inside the
# except clause instead of the handler it was reaching for.
import websockets.exceptions  # noqa: F401 - named in except clauses

import json  # noqa: F401 - compatibility export and sibling dependency

import base64  # noqa: F401 - compatibility export and sibling dependency

import time  # noqa: F401 - compatibility export and sibling dependency

import wave  # noqa: F401 - compatibility export and sibling dependency

import numpy as np  # noqa: F401 - compatibility export and sibling dependency

import soxr  # noqa: F401 - compatibility export and sibling dependency

from pathlib import Path  # noqa: F401

from typing import Optional, Callable, Dict, Any, Awaitable, List  # noqa: F401

from enum import Enum

from contextlib import contextmanager
from dataclasses import dataclass

from main_logic.tool_calling import (  # noqa: F401
    OnToolCallCallback,
    ToolCall,
    ToolDefinition,
    ToolInputKey,
    ToolResult,
    parse_arguments_json,
)

from config import (  # noqa: F401
    NATIVE_IMAGE_MIN_INTERVAL,
    IMAGE_IDLE_RATE_MULTIPLIER,
    OMNI_RECENT_RESPONSES_MAX,
    OMNI_WS_FRAME_LIMIT_BYTES,
    VISION_ANALYSIS_MAX_TOKENS,
)

from utils.config_manager import get_config_manager  # noqa: F401

from utils.audio_processor import AudioProcessor  # noqa: F401

from utils.file_utils import atomic_write_json  # noqa: F401

from utils.frontend_utils import calculate_text_similarity  # noqa: F401

from utils.tts.providers.gemini import normalize_gemini_tts_voice  # noqa: F401

from utils.logger_config import get_module_logger  # noqa: F401

from utils.ssl_env_diagnostics import write_ssl_diagnostic  # noqa: F401

from utils.tts.providers.stepfun import get_stepfun_tts_default_voice  # noqa: F401

logger = get_module_logger(__name__, "Main")

_IMAGE_ANALYSIS_PENDING_DESCRIPTION = "[实时屏幕截图或相机画面正在分析中。先不要瞎编内容，可以稍等片刻。在此期间不要用搜索功能应付。等收到画面分析结果后再描述画面。]"

# OpenAI Realtime GA rejects item.id longer than 32 characters (invalid_request_error /
# string_above_max_length), preventing item creation and leaving the whole turn unanswered (#3350). All client-generated
# item IDs must use new_client_item_id; do not hand-build prefix + full UUID hex at call sites.
CLIENT_ITEM_ID_MAX_LENGTH = 32

# Set while ``on_sid_rotate`` runs because a response ended (response.done,
# no server VAD): only such a rotation may continue the ended response's
# turn after a tool call. A proactive inject's own rotation does not.
import contextvars as _contextvars  # noqa: E402

RESPONSE_DONE_SID_ROTATION: "_contextvars.ContextVar[bool]" = _contextvars.ContextVar(
    "response_done_sid_rotation", default=False,
)

_transcript_rotation = _contextvars.ContextVar("transcript_rotation", default=None)


@dataclass(frozen=True, slots=True, eq=False)
class GeminiExternalInput:
    """Identity of one provider submission, retained until its terminal event."""

    speech_id: str | None
    prepared_connection: int
    connection: int

    def current_for(self, client, speech_id: str | None) -> bool:
        return (
            bool(speech_id) and self.speech_id == speech_id
            and self is client._gemini_external_outcome_token
            and self.connection == client._connection_generation
        )


class TranscriptRotation:
    """Pair a native transcript callback with the reply that opens after it.

    The host alone supplies the opaque registration. A child task, another
    client, or the next utterance cannot inherit a callback's binding.
    """

    def __init__(self, client, *, after_reply=False, item_id=None):
        self.client = client
        self.item_id = item_id
        self.opened_sid = None
        self.scope = getattr(client, "_tool_scope_generation", 0)
        self.after_reply = after_reply
        self.tool_received = False
        self.completed = False
        self.previous_admission = None
        self.first_on_connection = getattr(client, "_voice_connection_epoch", None) == (
            getattr(client, "_connection_generation", None), getattr(client, "_current_turn_epoch", None)
        )
        self.external = None
        self.registration = None
        # A recorded tool call must not retain the live client.
        self.tool_key = ToolInputKey()

    def successor(self, *, new_input: bool, interrupted: bool = False):
        """A new utterance gets a fresh receipt. A late onset keeps the existing one."""
        successor = TranscriptRotation(self.client, after_reply=new_input or self.after_reply or interrupted)
        if new_input:
            # A tool-only reply never opened a new host ID. Keep proof of
            # its admission for the next rotation, never its refusal.
            successor.previous_admission = self.registration or self.previous_admission
            if self.registration is None:
                # One bounded marker until the combined transcript is admitted.
                successor.tool_key = ToolInputKey(
                    owner=self.tool_key.owner, provisional_serial=self.tool_key.provisional_serial,
                )
        else:
            successor.previous_admission = self.previous_admission
            successor.tool_key = self.tool_key
            successor.registration = self.registration
            successor.tool_received = self.tool_received
            successor.completed = self.completed
        return successor

    def opened(self, sid):
        """Server VAD opens a reply before its transcript. Gemini does the reverse."""
        if self.item_id:
            self.opened_sid = sid
            self.client._pending_voice_rotation = self
        else:
            self.release()

    def submitted_for(self, speech_id: str | None) -> bool:
        """Only the reply to this still-active external input can carry its ID."""
        external = self.external
        return isinstance(external, GeminiExternalInput) and external.current_for(self.client, speech_id)

    def follows(self, scope: int) -> bool:
        """A new transcript after a settled reply also works without VAD events."""
        return self.after_reply or self.scope > scope

    @classmethod
    def pending(cls, client):
        value = getattr(client, "_pending_voice_rotation", None)
        if (isinstance(value, cls) and value.client is client
                and value.scope == getattr(client, "_tool_scope_generation", 0)
                and (not value.item_id or value.opened_sid == client._read_host_turn_id())):
            return value
        return None

    def release(self):
        """Retire just this pairing, never a newer input from another callback."""
        if getattr(self.client, "_pending_voice_rotation", None) is self:
            self.client._pending_voice_rotation = None

    @contextmanager
    def bind(self, *, admitting=False):
        token = _transcript_rotation.set((self, asyncio.current_task(), admitting))
        try:
            yield
        finally:
            _transcript_rotation.reset(token)

    @staticmethod
    def current(client, *, admitting=False):
        binding = _transcript_rotation.get()
        if binding is not None:
            rotation, task, phase = binding
            if (phase == admitting and task is asyncio.current_task() and client is rotation.client
                    and rotation.scope == getattr(client, "_tool_scope_generation", 0)):
                return rotation
        return None


# Retain at least this many random hex digits after truncation (80 bits), making same-connection collisions negligible.
_CLIENT_ITEM_ID_MIN_RANDOM_HEX = 20


def new_client_item_id(kind: str = "") -> str:
    """Return a client-assigned conversation item id within provider limits.

    ``kind`` is a short tag that only makes the id readable in logs
    (``neko_vis_...``); nothing parses it back.
    """

    prefix = f"neko_{kind}_" if kind else "neko_"
    random_len = CLIENT_ITEM_ID_MAX_LENGTH - len(prefix)
    if random_len < _CLIENT_ITEM_ID_MIN_RANDOM_HEX:
        raise ValueError(f"client item id kind too long: {kind!r}")
    return prefix + uuid.uuid4().hex[:random_len]


class TurnDetectionMode(Enum):
    SERVER_VAD = "server_vad"
    MANUAL = "manual"


class VisualDeliveryMode(str, Enum):
    """How ambient images are delivered to the active realtime session."""

    NATIVE = "native"
    EXTERNAL_DESCRIPTION = "external_description"


@dataclass(frozen=True, slots=True)
class ImageStageResult:
    """Observable result of staging or delivering one image."""

    accepted: bool
    mode: str
    generation: int | None = None
    description: str | None = None
    rejection_reason: str | None = None
    # event_id of the rejection callback still registered after successful sending. Rejection may arrive after send returns, so
    # stream_image cannot remove it itself. Once the caller has stronger evidence of provider processing
    # (such as a session.updated barrier), the handler is irrelevant, but its closure retains the whole
    # callback, potentially including several ~13MB base64 images. Expose the ID for removal at that evidence point.
    rejection_event_id: str | None = None


# Opt-in escape hatch for the response arbiter's escalation policy (issue
# #2583). When a response lifecycle cannot reach a terminal state the arbiter
# tears the realtime WebSocket down by default — safe, but a provider-side
# event-timing quirk in the field would then present as repeated
# disconnect-and-rebuild, with no server-side switch to reach those users.
# Setting this makes the arbiter end only the stuck turn and keep the
# connection, whenever it can still tell whose events are whose.
#
# An environment variable on purpose, not a settings-UI toggle: the support
# path is "set this, restart, tell us if it helped". Read once per client
# construction, so a change needs a restart.
_ARBITER_FAIL_OPEN_ENV_VAR = "NEKO_REALTIME_ARBITER_FAIL_OPEN"


def response_arbiter_fail_open_enabled() -> bool:
    """Read the arbiter fail-open escape hatch. Default off."""

    raw = os.getenv(_ARBITER_FAIL_OPEN_ENV_VAR, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


# Opt-in structural trace of the realtime wire and of the response arbiter's
# decisions, for attributing provider lifecycle quirks from a field log. Same
# support path as the hatch above: set it, restart, send the Main log. Read
# once per client construction. Records carry types, ids, counts, names and
# statuses (see ``_wire_trace``), never conversation content. The one free-text
# exception: provider error messages, arbiter dispatch-failure exception text
# and connection-loss reasons are included, truncated to 200 characters.
_REALTIME_WIRE_TRACE_ENV_VAR = "NEKO_REALTIME_WIRE_TRACE"


def realtime_wire_trace_enabled() -> bool:
    """Read the realtime wire-trace switch. Default off."""

    raw = os.getenv(_REALTIME_WIRE_TRACE_ENV_VAR, "").strip().lower()
    return raw in ("1", "true", "yes", "on")


# ``api_type`` carries the provider key that ``CORE_API_TYPE`` resolves to
# ('openai', 'qwen_intl', ...), never a model-name fragment. Several wire
# branches were written against 'gpt' — a value the config layer has never
# produced — so an OpenAI session silently missed every mid-session tool
# update while its connect-time tools still went out (that path matches on
# the model name, where 'gpt' really does appear). 'qwen_intl' missed the
# 'qwen' branch the same way. Normalising here keeps the dialect branches
# keyed on one vocabulary; 'gpt' stays accepted so existing callers and
# fixtures that pass it keep working.
_REALTIME_DIALECT_ALIASES = {
    "openai": "gpt",
    "gpt": "gpt",
    "qwen_intl": "qwen",
}
KNOWN_REALTIME_DIALECTS = frozenset({"glm", "qwen", "gpt", "step", "free", "grok", "gemini"})
_MODEL_FALLBACK_DIALECTS = ("glm", "qwen", "gpt", "step", "grok")


# Maximum lifetime of outstanding cancellation obligations. The cancelled round owes a terminal event, but Gemini has no
# response.cancel: **delivery of subsequent content** stops it, so start timing at that point
# (_gemini_send_user_turn), not when handle_interruption decides to cancel.
# The tradeoff is asymmetric: too short merely settles early once, leaving the session idle and self-healing next turn; too long lets
# stale obligations consume a **valid** terminal event, leaving that turn's external token unsettled,
# is_active_response() permanently true, and proactive chat completely silent. Prefer a short lifetime.
GEMINI_CANCELLED_TERMINAL_TTL_SECONDS = 3.0

# The mime a Gemini user turn's frames are sent under. One definition, because
# it is read twice: once by the sender and once by the frame-bus publisher that
# labels the very same bytes. Two literals would let a changed format mislabel
# every record on the bus without anything going red.
GEMINI_TURN_IMAGE_MIME = "image/jpeg"

# GLM session.update resets the entire payload rather than patching it. Omitting beta_fields causes the server to reset
# chat_mode from video_passive to default audio and tear down video downstream; after 3 gateway reconnects,
# downstream_reconnect_exceeded closes the WebSocket. Both connect() and every later
# partial update (tool synchronization, instructions) must include the same fields.
GLM_REALTIME_BETA_FIELDS = {
    "chat_mode": "video_passive",
    "auto_search": True,
}

# Public WebSocket ?model= accepts only these names. Using glm-realtime-plus in query parameters
# is rejected after handshake with code 1234 / close 1003. Enter with an accepted query model,
# then put the actual model in session.update. Rewrite only for Zhipu's official gateway: custom URLs (proxies,
# self-hosted servers) may route by query parameters, so preserve the user-configured model.
_GLM_REALTIME_PUBLIC_HOST = "open.bigmodel.cn"
_GLM_REALTIME_GATEWAY_MODELS = frozenset({
    "glm-realtime",
    "glm-realtime-air",
    "glm-realtime-flash",
})
_GLM_REALTIME_GATEWAY_FALLBACK = "glm-realtime-air"


def glm_realtime_gateway_model(model: object, base_url: object) -> str:
    """Model name to put on the URL; remapped only for the public GLM gateway."""

    name = str(model or "").strip()
    from urllib.parse import urlparse

    try:
        host = (urlparse(str(base_url or "")).hostname or "").lower()
    except ValueError:
        host = ""
    if host != _GLM_REALTIME_PUBLIC_HOST or name in _GLM_REALTIME_GATEWAY_MODELS:
        return name
    return _GLM_REALTIME_GATEWAY_FALLBACK


def canonical_realtime_dialect(api_type: object) -> str:
    """Map a provider key to the wire dialect its session speaks."""

    raw = str(api_type or "").strip().lower()
    return _REALTIME_DIALECT_ALIASES.get(raw, raw)


def resolve_effective_realtime_api_type(
    api_type: object,
    model: object,
    *,
    base_url: object = None,
    livestream_mode: bool = False,
) -> str:
    """Resolve effective api_type, inferring 'free' only on known Lanlan/livestream routes."""

    effective = str(api_type or "").strip()
    model_lower = str(model or "").lower()
    base_url_lower = str(base_url or "").lower()
    known_lanlan_free_route = (
        "lanlan.tech" in base_url_lower
        or "lanlan.app" in base_url_lower
        or bool(livestream_mode)
    )
    if not effective and "free" in model_lower and known_lanlan_free_route:
        return "free"
    return effective


def resolve_realtime_dialect(
    api_type: object,
    model: object,
    *,
    base_url: object = None,
    livestream_mode: bool = False,
) -> str:
    """Resolve wire dialect from api_type, falling back to model name for unrecognized types."""

    effective = resolve_effective_realtime_api_type(
        api_type, model, base_url=base_url, livestream_mode=livestream_mode,
    )
    dialect = canonical_realtime_dialect(effective)
    if dialect in KNOWN_REALTIME_DIALECTS:
        return dialect
    model_lower = str(model or "").lower()
    for candidate in _MODEL_FALLBACK_DIALECTS:
        if candidate in model_lower:
            return candidate
    return ""
