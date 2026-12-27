# -- coding: utf-8 --
"""Resolve provider-specific Realtime lifecycle capabilities.

Routes select a protocol profile; they don't directly change arbiter policy.
Unknown routes stay on the strict OpenAI-compatible lifecycle so a provider
must be explicitly verified before content events can stand in for a missing
``response.created`` announcement.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import Any

from utils.tts.native_voice_registry import (
    is_free_lanlan_app_route,
    is_free_lanlan_tech_route,
)


# Only events that prove actual model output may replace a missing
# response.created on a capability-approved route. Boundary-only events such
# as output_item.added are intentionally excluded: allocating an item is not
# proof that the response itself has started producing content.
ID_BEARING_RESPONSE_CONTENT_EVENT_TYPES = frozenset(
    {
        "response.text.delta",
        "response.output_text.delta",
        "response.audio.delta",
        "response.output_audio.delta",
        "response.audio_transcript.delta",
        "response.output_audio_transcript.delta",
        "response.function_call_arguments.delta",
        "response.function_call_arguments.done",
    }
)


# Server events that acknowledge a conversation item the client created. The
# OpenAI beta protocol and the OpenAI-compatible providers (qwen / glm / step /
# free routes) announce it with ``conversation.item.created``; OpenAI Realtime
# GA renamed it to ``conversation.item.added`` (followed by ``.done``) and never
# sends ``.created``, so a route listening only for the old name waits out the
# whole item-ack timeout on every turn (#3350).
ITEM_CREATED_EVENT_TYPE = "conversation.item.created"
ITEM_ADDED_EVENT_TYPE = "conversation.item.added"
LEGACY_ITEM_ACK_EVENT_TYPES = frozenset({ITEM_CREATED_EVENT_TYPE})
# The OpenAI route keeps the legacy name too: an ``openai`` api_type may point
# at a compatible proxy that still speaks the beta dialect. A provider that
# sends both for one item is counted once -- see
# ``RealtimeResponseArbiter.notify_item_created``.
OPENAI_ITEM_ACK_EVENT_TYPES = frozenset(
    {ITEM_CREATED_EVENT_TYPE, ITEM_ADDED_EVENT_TYPE}
)


def _response_id_text(value: Any) -> str | None:
    """Return one canonical reading of whether a value names a response.

    ``None`` and the empty string name nothing. Numeric zero remains a valid
    identity, because a provider may number its first response from zero. All
    response lifecycle paths share this normalization so ownership, stale
    filtering, and terminal matching cannot disagree about the same frame.
    """

    if value is None:
        return None
    text = str(value)
    return text or None


class ResponseStartEvidence(str, Enum):
    """Evidence the arbiter may accept as proof an owned response started."""

    ANNOUNCEMENT_ONLY = "response_created_only"
    ANNOUNCEMENT_OR_ID_BEARING_CONTENT = "response_created_or_id_bearing_content"


class MultimodalTurnDelivery(str, Enum):
    """How a completed text+image user turn must be delivered."""

    DIRECT_ATOMIC = "direct_atomic"
    HANDOFF_REQUIRED = "handoff_required"


@dataclass(frozen=True, slots=True)
class RealtimeProtocolCapabilities:
    """Immutable capabilities for one resolved Realtime route."""

    route_key: str
    response_start_evidence: ResponseStartEvidence
    multimodal_turn_delivery: MultimodalTurnDelivery = (
        MultimodalTurnDelivery.HANDOFF_REQUIRED
    )
    responds_to_conversation_items: bool = False
    function_call_ids_match_terminal: bool = True
    item_ack_event_types: frozenset[str] = LEGACY_ITEM_ACK_EVENT_TYPES
    supports_silent_tool_receipts: bool = False

    @property
    def accepts_id_bearing_content_start(self) -> bool:
        return (
            self.response_start_evidence
            is ResponseStartEvidence.ANNOUNCEMENT_OR_ID_BEARING_CONTENT
        )


STRICT_REALTIME_PROTOCOL_CAPABILITIES = RealtimeProtocolCapabilities(
    route_key="strict_default",
    response_start_evidence=ResponseStartEvidence.ANNOUNCEMENT_ONLY,
)

OPENAI_REALTIME_PROTOCOL_CAPABILITIES = RealtimeProtocolCapabilities(
    route_key="strict_default",
    response_start_evidence=ResponseStartEvidence.ANNOUNCEMENT_ONLY,
    multimodal_turn_delivery=MultimodalTurnDelivery.DIRECT_ATOMIC,
    item_ack_event_types=OPENAI_ITEM_ACK_EVENT_TYPES,
)

GEMINI_REALTIME_PROTOCOL_CAPABILITIES = RealtimeProtocolCapabilities(
    route_key="strict_default",
    response_start_evidence=ResponseStartEvidence.ANNOUNCEMENT_ONLY,
    multimodal_turn_delivery=MultimodalTurnDelivery.DIRECT_ATOMIC,
)

LANLAN_APP_REALTIME_PROTOCOL_CAPABILITIES = RealtimeProtocolCapabilities(
    route_key="lanlan_app_gemini",
    response_start_evidence=(
        ResponseStartEvidence.ANNOUNCEMENT_OR_ID_BEARING_CONTENT
    ),
    responds_to_conversation_items=True,
    function_call_ids_match_terminal=False,
)

LANLAN_TECH_REALTIME_PROTOCOL_CAPABILITIES = RealtimeProtocolCapabilities(
    route_key="lanlan_tech_stepfun",
    response_start_evidence=ResponseStartEvidence.ANNOUNCEMENT_ONLY,
)


def resolve_realtime_protocol_capabilities(
    api_type: str | None,
    realtime_base_url: str | None,
    *,
    livestream_mode: bool = False,
) -> RealtimeProtocolCapabilities:
    """Return the verified lifecycle profile for a concrete route."""

    if str(api_type or "").lower() == "free" and livestream_mode:
        return LANLAN_APP_REALTIME_PROTOCOL_CAPABILITIES
    if is_free_lanlan_app_route(api_type, realtime_base_url):
        return LANLAN_APP_REALTIME_PROTOCOL_CAPABILITIES
    if is_free_lanlan_tech_route(api_type, realtime_base_url):
        return LANLAN_TECH_REALTIME_PROTOCOL_CAPABILITIES
    provider_key = str(api_type or "").strip().lower()
    if provider_key == "gemini":
        return GEMINI_REALTIME_PROTOCOL_CAPABILITIES
    if provider_key in {"openai", "gpt"}:
        provider_key = "openai"
        capabilities = OPENAI_REALTIME_PROTOCOL_CAPABILITIES
    elif provider_key in {"qwen", "qwen_intl"}:
        capabilities = STRICT_REALTIME_PROTOCOL_CAPABILITIES
    else:
        return STRICT_REALTIME_PROTOCOL_CAPABILITIES

    # Only the selected provider's own Realtime endpoint is verified to wait
    # for response.create after function_call_output. A compatible proxy may
    # start a reply on the item itself.
    from config.api_profiles import DEFAULT_CORE_API_PROFILES

    if not livestream_mode and realtime_base_url == DEFAULT_CORE_API_PROFILES[provider_key]["CORE_URL"]:
        return replace(capabilities, supports_silent_tool_receipts=True)
    return capabilities
