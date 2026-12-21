"""Contract tests for OmniRealtimeClient's neutral core-facing capabilities."""

from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from main_logic.core import LLMSessionManager
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.omni_realtime_client._response_arbiter import RealtimeResponseArbiter
from main_logic.voice_turn.contracts import VoiceIngressToken, VoiceTurnToken


@pytest.mark.unit
def test_realtime_capabilities_distinguish_openai_step_and_gemini() -> None:
    openai_client = OmniRealtimeClient(
        base_url="wss://api.openai.com/v1/realtime",
        api_key="test-key",
        model="gpt-realtime",
        api_type="openai",
    )
    step_client = OmniRealtimeClient(
        base_url="wss://api.stepfun.com/v1/realtime",
        api_key="test-key",
        model="step-1o-audio",
        api_type="step",
    )
    gemini_client = OmniRealtimeClient(
        base_url="wss://generativelanguage.googleapis.com",
        api_key="test-key",
        model="gemini-2.5-flash-native-audio-preview",
        api_type="gemini",
    )

    assert openai_client.supports_separate_passive_swap_prime() is True
    assert openai_client.supports_async_native_image_rejection() is True
    assert openai_client.uses_websocket_native_image_delivery() is True
    assert openai_client.uses_response_arbiter() is True

    # Switching visual delivery off native flips websocket native delivery off.
    openai_client.set_visual_delivery_mode("external_description")
    assert openai_client.uses_websocket_native_image_delivery() is False
    assert openai_client.supports_async_native_image_rejection() is True

    # Standard StepFun is WebSocket-backed (supports separate prime + arbiter)
    # without native image support.
    assert step_client.supports_separate_passive_swap_prime() is True
    assert step_client.supports_async_native_image_rejection() is True
    assert step_client.uses_websocket_native_image_delivery() is False
    assert step_client.uses_response_arbiter() is True

    # Gemini Live uses the SDK channel rather than the OpenAI WS / arbiter path.
    assert gemini_client.supports_separate_passive_swap_prime() is False
    assert gemini_client.supports_async_native_image_rejection() is False
    assert gemini_client.uses_websocket_native_image_delivery() is False
    assert gemini_client.uses_response_arbiter() is False


@pytest.mark.unit
def test_bind_and_clear_external_turn_pause_guard_respects_arbiter_ownership() -> None:
    ws_client = OmniRealtimeClient(
        base_url="wss://api.openai.com/v1/realtime",
        api_key="test-key",
        model="gpt-realtime",
        api_type="openai",
    )
    gemini_client = OmniRealtimeClient(
        base_url="wss://generativelanguage.googleapis.com",
        api_key="test-key",
        model="gemini-2.5-flash-native-audio-preview",
        api_type="gemini",
    )

    probe_a = lambda _owner: True  # noqa: E731
    probe_b = lambda _owner: False  # noqa: E731

    assert ws_client.bind_external_turn_pause_guard(probe_a) is True
    assert ws_client._response_arbiter.pause_owner_alive is probe_a

    # Clearing with a non-matching probe leaves the active probe intact.
    ws_client.clear_external_turn_pause_guard(probe_b)
    assert ws_client._response_arbiter.pause_owner_alive is probe_a

    ws_client.clear_external_turn_pause_guard(probe_a)
    assert ws_client._response_arbiter.pause_owner_alive is None

    # Gemini ignores pause guards without touching its arbiter attribute.
    assert gemini_client.bind_external_turn_pause_guard(probe_a) is False
    assert gemini_client._response_arbiter.pause_owner_alive is None


@pytest.mark.unit
@pytest.mark.asyncio
async def test_prepare_core_voice_turn_clears_pause_guard_via_neutral_api_on_failure() -> None:
    arbiter = RealtimeResponseArbiter(AsyncMock())
    session = OmniRealtimeClient.__new__(OmniRealtimeClient)
    session._is_gemini = False
    session._response_arbiter = arbiter
    bound_during_prepare = []

    async def _failing_prepare(*, turn_id: str):
        bound_during_prepare.append((turn_id, arbiter.pause_owner_alive))
        raise RuntimeError("boom")

    session.prepare_external_voice_turn = _failing_prepare

    ingress = VoiceIngressToken(
        session_epoch=1,
        connection_id="conn-1",
        lease_generation=1,
        route_generation=1,
        audio_generation=1,
    )
    turn_token = VoiceTurnToken(ingress=ingress, turn_id=9)

    mgr = object.__new__(LLMSessionManager)
    mgr.lanlan_name = "Lan"
    mgr.session = session
    mgr._voice_input_transition_generation = 1
    mgr._voice_lease_owner = "core"
    mgr._asr_runtime = SimpleNamespace(_capture_runtime_identity=lambda **_kw: ("id",))
    mgr._core_asr_preview_turn_id = None
    mgr._core_asr_preview_turn_token = None
    mgr._core_asr_preview_text = ""
    mgr._core_multimodal_turns = {}
    mgr._begin_core_multimodal_turn = lambda *_a, **_kw: None
    mgr._ingress_token_matches = lambda tok: tok == ingress
    mgr._abandon_core_voice_turn = lambda *_a, **_kw: None

    prepared = await LLMSessionManager._prepare_core_voice_turn(mgr, turn_token)

    assert prepared is False
    assert len(bound_during_prepare) == 1
    assert bound_during_prepare[0][0] == "asr-1-9"
    assert callable(bound_during_prepare[0][1])
    assert arbiter.pause_owner_alive is None
    await arbiter.shutdown()
