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

from main_logic.omni_offline_client import OmniOfflineClient
from main_logic.omni_realtime_client import OmniRealtimeClient
from main_logic.session_state import set_manager_session_active, set_manager_session_ready
from utils.game_route_state import get_active_game_route_generation_identity

from ._collaborator import SessionCollaborator
from ._shared import _ORPHAN_SESSION_REAPER_TASKS, logger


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
                orphan_session = session_ref
                stuck_listener = previous_task
                async with host.lock:
                    # Dual-identity CAS: never clear a concurrent winner's new session or
                    # listener through this failure path.
                    if (
                        host.session is session_ref
                        and host.message_handler_task is previous_task
                    ):
                        host.session = None
                        host.message_handler_task = None
                        set_manager_session_active(host, False)
                        set_manager_session_ready(host, False)
                    else:
                        orphan_session = None

                if orphan_session is not None:
                    async def _reap_reconnect_session_after_listener_exit():
                        # Close first (close() synchronously detaches the socket), then bounded join;
                        # reversing this waits for a task already proven unstoppable.
                        try:
                            await host._close_owned_session(orphan_session)
                        except Exception as reap_err:
                            logger.debug(
                                '[%s] session reconnect: orphan close failed: %s',
                                host.lanlan_name,
                                reap_err,
                            )
                        try:
                            await asyncio.wait(
                                {stuck_listener},
                                timeout=getattr(
                                    host,
                                    "_core_voice_listener_cancel_timeout_s",
                                    2.0,
                                ),
                            )
                        except (asyncio.CancelledError, Exception):
                            pass

                    reaper = asyncio.create_task(
                        _reap_reconnect_session_after_listener_exit()
                    )
                    _ORPHAN_SESSION_REAPER_TASKS.add(reaper)
                    reaper.add_done_callback(_ORPHAN_SESSION_REAPER_TASKS.discard)
                    # With no session, the microphone must not keep collecting PCM; standalone ASR would send transcripts
                    # into a nonexistent reply session. Follow handoff's
                    # listener_timeout_fail_closed behavior, only after winning CAS and actually
                    # clearing this session ourselves.
                    await host._close_independent_asr(next_route_mode="blocked")
                    await host.send_session_ended_by_server()
                return False
            # Retrieve the result once so old listener exceptions do not become never-retrieved warnings.
            if not previous_task.cancelled():
                previous_task.exception()

        async with host.lock:
            if session_ref is not host.session or not host.is_active:
                return False
            current_task = host.message_handler_task
            if (
                current_task is not None
                and current_task is not previous_task
                and not current_task.done()
            ):
                return True
            host.message_handler_task = asyncio.create_task(
                session_ref.handle_messages()
            )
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
            lanlan_name=host.lanlan_name,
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
        host = self._host
        return client_type(
            base_url=realtime_config.get('base_url', ''),
            api_key=realtime_config['api_key'],
            model=realtime_config['model'],
            voice=host._resolve_realtime_voice(realtime_config),
            # Copied frames are shared across characters and need owner attribution.
            lanlan_name=host.lanlan_name,
            on_text_delta=host.handle_text_data,
            on_audio_delta=host.handle_audio_data,
            on_audio_done=host.handle_audio_done,
            on_new_message=host.handle_new_message,
            on_sid_rotate=host.rotate_speech_id_for_response_done,
            get_host_turn_id=host.read_current_speech_id,
            on_input_transcript=host.handle_input_transcript,
            on_input_transcript_with_route=host.handle_input_transcript,
            get_input_route_identity=lambda: get_active_game_route_generation_identity(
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
            livestream_mode=host._is_livestream_active(),
            noise_reduction_enabled=noise_reduction_enabled,
            turn_admission_lock=host._voice_proactive_inject_lock,
        )
