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
"""Build clients for initial starts and hot swaps, and bind session callbacks.

The lifecycle owner supplies the live client classes. Configuration snapshots
and promotion still belong to the caller, including its cancellation checks.
"""

import asyncio
import json
import os

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient

from ._collaborator import SessionCollaborator
from ._shared import logger
from .session_shutdown import SessionShutdownCoordinator


def _voice_model(provider, model, base_url=None, *, is_custom=None):
    """Only opt in a known built-in preset. Respect a custom model or proxy."""
    from config.api_profiles import DEFAULT_CORE_API_PROFILES

    if is_custom:
        return model
    if base_url is not None:
        preset = DEFAULT_CORE_API_PROFILES.get(provider, {}).get("CORE_URL", "")
        if base_url.rstrip("/") != preset.rstrip("/"):
            # SDK presets without an endpoint inherit the core URL placeholder.
            from config import DEFAULT_CORE_URL

            if preset or is_custom is not False or base_url.rstrip("/") != DEFAULT_CORE_URL.rstrip("/"):
                return model
    if (provider == "openai" and model == "gpt-realtime-2.1"
            and os.getenv("NEKO_OPENAI_LIVE") == "1"):
        return "gpt-live-1.2"
    if provider == "gemini" and model == "gemini-3.8-live":
        if os.getenv("NEKO_GEMINI_LIVE_DUPLEX") == "1":
            return "gemini-live-duplex-1"
        if os.getenv("NEKO_GEMINI_LIVE_1") == "1":
            return "gemini-live-1"
    return model


async def duplex_selected(host) -> bool:
    """Whether a voice start opens Duplex, before it gets to build its client."""
    manager = host._config_manager
    core = await manager.aget_core_config()
    realtime = await manager.aget_model_api_config("realtime", core_config=core)
    provider = realtime.get("api_type") or core.get("CORE_API_TYPE") or ""
    model = _voice_model(
        provider, realtime.get("model") or "", realtime.get("base_url", ""), is_custom=realtime.get("is_custom"),
    )
    return (
        provider.strip().lower() == "gemini"
        and model.strip().lower().removeprefix("models/") == "gemini-live-duplex-1"
    )


def _live_delegate(host, session):
    """Read only current, role-owned facts. Delegation metadata is never a tool call."""
    from main_logic.omni_realtime_client._live_dialogue import LiveResult

    async def delegate(request):
        if host.session is not session or not request.transcript:
            return None
        owner = getattr(host, "_role_runtime", None)
        if owner is None or not owner.current():
            return None
        connection = session.ws
        if connection is None or not connection.current():
            return None
        reader = connection.dialogue.advice
        if reader is not None:
            fact = reader.project(500)
            return LiveResult(fact) if fact else None
        desk = owner.component("work")
        if desk is None:
            return None
        state = desk.read()
        fact = {"mode": state["mode"], "timer": state["work"], "action_confirmed": False}
        return LiveResult(json.dumps(fact, separators=(",", ":")))

    return delegate


class ClientBootstrapCoordinator(SessionCollaborator):
    """Client construction, lifecycle callbacks and listener recovery."""

    __slots__ = ()
    _slot = "_client_bootstrap"

    def bind_session_lifecycle_callbacks(
        self,
        session,
        *,
        realtime_type: type[OmniRealtimeClient],
        offline_type: type[OmniOfflineClient],
    ) -> None:
        """Bind lifecycle callbacks with closure-captured session reference.

        Ensures that even if the active session is replaced later, the callbacks
        still carry a reference to the session they were bound to,
        enabling the expected_session guard to detect stale callbacks.
        """
        host = self._host
        host._bind_owned_output_callbacks(session)

        async def on_connection_error(message=None, session_ref=session):
            await host._run_owned_lifecycle_callback(
                session_ref, host.handle_connection_error, message, expected_session=session_ref,
            )

        # OmniRealtimeClient stores as .on_connection_error
        if isinstance(session, realtime_type):
            session.on_connection_error = on_connection_error

            async def on_external_submit_reconnect(session_ref=session):
                # Preparation already handles its own reconnect. A later one
                # inside submission needs the same Core-owned listener swap.
                return await host._restart_message_handler_after_session_reconnect(session_ref)

            session.on_external_submit_reconnect = on_external_submit_reconnect
        # OmniOfflineClient stores as .handle_connection_error
        elif isinstance(session, offline_type):
            session.handle_connection_error = on_connection_error

        if hasattr(session, 'on_silence_timeout'):
            async def on_silence_timeout(session_ref=session):
                await host._run_owned_lifecycle_callback(
                    session_ref, host.handle_silence_timeout, expected_session=session_ref,
                )
            session.on_silence_timeout = on_silence_timeout

    async def restart_message_handler_after_session_reconnect(
        self,
        session_ref,
    ) -> bool:
        """Replace the receive task after an in-place Provider reconnect.

        Gemini quarantine reconnects the same ``OmniRealtimeClient`` object,
        while its existing handler remains bound to the retired SDK session.
        Keep task ownership in Core and use the manager/session identity as the
        CAS fence so a concurrent end-session or hot swap cannot resurrect a
        listener for a session it already replaced.
        """
        host = self._host

        if session_ref is not host.session or not host.is_active:
            return False
        generation = getattr(session_ref, "_connection_generation", None)
        previous_task = host.message_handler_task
        if previous_task is not None and previous_task is not asyncio.current_task():
            if not previous_task.done():
                previous_task.cancel()
            # Wait boundedly: receive tasks tied to retired SDK sessions may delay or swallow
            # CancelledError, and several helper callers enter **holding**
            # _core_voice_session_swap_lock (e.g. asr_runtime.py's
            # final-submit path). Unbounded gather would deadlock later voice finals and hot swaps.
            # Follow handoff listener-timeout criteria: wait until the deadline, not cancellation completion.
            done, _pending = await asyncio.wait(
                {previous_task},
                timeout=getattr(
                    host,
                    "_core_voice_listener_cancel_timeout_s",
                    2.0,
                ),
            )
            if not done:
                # An unstoppable listener remains tied to the retired session. Never install a replacement
                # over it, running two receive loops on the same client.
                #
                # Merely returning False is insufficient: callers abandon only this delivery while
                # host.session / is_active / message_handler_task still reference an apparently
                # live client with no receive loop. Every later turn would hit the same
                # stuck task and time out, leaving voice replies permanently unavailable. Therefore
                # retire this session, following the handoff timeout path's same criterion.
                logger.error(
                    '[%s] session reconnect: previous listener cancellation timed out; retiring the unusable session',
                    host.lanlan_name,
                )
                shutdown = SessionShutdownCoordinator.for_manager(host)
                if await shutdown.retire_reconnect_listener(session_ref, previous_task):
                    await shutdown.stop_detached_voice()
                return False
            # Retrieve the result once so old listener exceptions do not become never-retrieved warnings.
            if not previous_task.cancelled():
                previous_task.exception()

        async with host.lock:
            if (
                session_ref is not host.session or not host.is_active
                or generation != getattr(session_ref, "_connection_generation", None)
            ):
                return False
            current_task = host.message_handler_task
            if current_task is None or current_task is previous_task or current_task.done():
                host.message_handler_task = asyncio.create_task(session_ref.handle_messages())
            # A successful prepare can be followed by submit before the new
            # task first runs. Acknowledge installation under the same lock.
            installed = getattr(session_ref, "note_listener_installed", None)
            if callable(installed):
                installed(generation)
        return True

    def create_offline_vlm_client(
        self,
        client_type: type[OmniOfflineClient],
        *,
        conversation_config: dict,
        vision_config: dict,
        vision_provider: str | None = None,
        tool_definitions: list,
        max_response_length: int,
        external_tts_enabled: bool,
    ) -> OmniOfflineClient:
        """Build the shared Offline/VLM client used by starts and promotions.

        Images go to the chat model. ``vision_config`` reaches the client only
        when it is a separate route (a retired vision slot the user filled in);
        images then keep going there until the release removes the slot.
        """
        from utils.legacy_vision import choose_image_model

        host = self._host
        image_choice = choose_image_model(conversation_config, vision_config, vision_provider)
        legacy_vision = image_choice.legacy or {}
        session = client_type(
            base_url=conversation_config['base_url'],
            api_key=conversation_config['api_key'],
            model=conversation_config['model'],
            vision_model=legacy_vision.get('model', ''),
            vision_base_url=legacy_vision.get('base_url', ''),
            vision_api_key=legacy_vision.get('api_key', ''),
            provider_type=conversation_config.get('provider_type'),
            vision_provider_type=legacy_vision.get('provider_type'),
            api_protocol=conversation_config.get('api_protocol'),
            vision_api_protocol=legacy_vision.get('api_protocol', '') if legacy_vision else None,
            image_choice=image_choice,
            on_text_delta=host.handle_text_data,
            on_input_transcript=host.handle_text_input_transcript,
            on_output_transcript=host.handle_output_transcript,
            on_connection_error=host.handle_connection_error,
            on_response_done=host.handle_response_complete,
            on_repetition_detected=host.handle_repetition_detected,
            on_response_discarded=host.handle_response_discarded,
            on_status_message=host.send_status,
            max_response_length=max_response_length,
            character_name=host.lanlan_name,
            master_name=host.master_name,
            user_language_provider=lambda: host.user_language,
            on_tool_call=None,
            tool_definitions=tool_definitions,
            # Other replies keep the default 3 rounds. One that captured the
            # screen: recall, overview, selected window, crop, verification.
            screen_tool_iterations=6,
            enable_long_response_summary=external_tts_enabled,
        )
        session.on_proactive_done = host.handle_proactive_complete
        # A reply whose completion is skipped is closed by whoever took it
        # over: a displacing user reply reports it here; the owed wrap-up is
        # paid once the session goes idle (the interrupted reply's own
        # completion would have run it).
        session.on_response_displaced = host._close_displaced_offline_turn
        session.on_idle = host._on_offline_session_idle
        session.on_thinking_active = host._make_thinking_active_callback(session)
        # Open the TTS socket while the model is still producing its first text.
        session.on_response_start = host.request_tts_preconnect
        # Bind the handle to this client itself, rather than
        # construction-time host.session. Before promotion, a handoff candidate is neither
        # host.session nor pending_session and _sync_tools_to_active_session
        # cannot find it; it must recognize itself from creation.
        session.on_tool_call = host._make_tool_call_handler(session)
        return session

    def create_realtime_client(
        self,
        client_type: type[OmniRealtimeClient],
        *,
        realtime_config: dict,
        tool_definitions: list,
        noise_reduction_enabled: bool,
    ) -> OmniRealtimeClient:
        """Bind identical voice callbacks for foreground and prewarmed sessions."""
        from . import lifecycle as bridge

        host = self._host
        livestream = host._is_livestream_active()
        model = realtime_config["model"]
        if not livestream:
            model = _voice_model(
                host.core_api_type, model, realtime_config.get("base_url", ""),
                is_custom=realtime_config.get("is_custom"),
            )
        session = client_type(
            base_url=realtime_config.get('base_url', ''),
            api_key=realtime_config['api_key'],
            model=model,
            voice=host._resolve_realtime_voice(realtime_config),
            # Copied frames are shared across characters and need owner attribution.
            character_name=host.lanlan_name,
            on_text_delta=host.handle_text_data,
            on_audio_delta=host.handle_audio_data,
            on_audio_done=host.handle_audio_done,
            on_new_message=host.handle_new_message,
            on_sid_rotate=host.rotate_speech_id_for_response_done,
            get_host_turn_id=host.read_current_speech_id,
            on_input_transcript=host.handle_input_transcript,
            on_input_transcript_with_route=host.handle_input_transcript,
            get_input_route_identity=lambda: bridge.get_active_game_route_generation_identity(
                host.lanlan_name
            ),
            on_output_transcript=host.handle_output_transcript,
            on_connection_error=host.handle_connection_error,
            on_response_done=host.handle_response_complete,
            on_silence_timeout=host.handle_silence_timeout,
            on_status_message=host.send_status,
            on_repetition_detected=host.handle_repetition_detected,
            api_type=host.core_api_type,
            on_tool_call=None,
            tool_definitions=tool_definitions,
            livestream_mode=livestream,
            noise_reduction_enabled=noise_reduction_enabled,
            turn_admission_lock=host._voice_proactive_inject_lock,
        )
        if getattr(session, "_is_openai_live", False) is True:
            from main_logic import live_plugin
            from main_logic.live_intent import bind_live_intent
            from main_logic.live_lookup import bind_live_lookup

            session.on_live_intent = bind_live_intent(host, session)
            session.on_live_lookup = bind_live_lookup(host, session)
            session.on_live_delegation = _live_delegate(host, session)

            if live_plugin.enabled():
                session.supports_live_plugin_proposals = True
                session.capture_live_plugin = live_plugin.bind_live_plugin(host, session)
        return session
