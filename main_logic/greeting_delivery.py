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
"""Keep a spontaneous greeting tied to the turn that admitted it."""

from inspect import signature

from main_logic.omni_offline_client import _strip_nonverbal_directives
from main_logic.role_runtime import actions
from main_logic.session_state import session_reply_in_progress


class GreetingDelivery:
    """A greeting can start a text session, but cannot follow a later user turn."""

    def __init__(self, manager, kind):
        self.manager = manager
        self.engagement = getattr(manager, "last_user_engagement_time", None)
        self.ticket = actions.capture(manager, kind, source="ambient")
        self.spoken = False
        self.withdrawn = False

    def allowed(self):
        manager = self.manager
        return (
            not self.withdrawn
            and self.ticket.can_speak()
            and self.engagement == getattr(manager, "last_user_engagement_time", None)
            and not manager.is_goodbye_silent()
            and not manager._takeover_active
        )

    def claim(self):
        manager = self.manager
        return (
            self.allowed()
            and not (getattr(manager, "_voice_playback_active", False) and manager._is_voice_playing())
            and not session_reply_in_progress(manager.session)
            and self.ticket.claim()
        )

    async def prompt(self, session, sid, instruction, chunks, **kwargs):
        manager = self.manager

        def can_publish():
            # A denied delta ends this opening, even if quiet later clears.
            self.withdrawn = not (
                manager.session is session
                and manager.current_speech_id == sid
                and not manager.state.is_proactive_preempted()
                and not manager._is_voice_session_active_or_starting()
                and self.allowed()
            )
            return not self.withdrawn

        if not can_publish():
            return False
        # The host can veto retries and deferred starts too. Older hosts may
        # expose only the original ephemeral prompt arguments.
        if "_before_request" in signature(session.prompt_ephemeral).parameters:
            kwargs["_before_request"] = can_publish
        manager._proactive_publish_guard = (sid, can_publish)
        try:
            delivered = await session.prompt_ephemeral(instruction, **kwargs)
        finally:
            manager._proactive_publish_guard = None
            # A later turn can veto the next delta, never a published prefix.
            # Completion itself may yield or be cancelled after publication.
            self.spoken = bool(_strip_nonverbal_directives("".join(chunks)).strip())
        if delivered and not chunks and not getattr(session, "on_text_delta", None):
            # Legacy hosts without a delta callback only report a boolean.
            self.spoken = can_publish()
        return self.spoken

    def finish(self):
        self.ticket.finish("done" if self.spoken else "skipped")
