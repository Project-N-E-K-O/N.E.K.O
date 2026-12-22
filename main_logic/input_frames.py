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
"""Input frame rules shared by terminal handover and the chat host."""

from typing import Any

TEXT_SESSION_INPUT_TYPES = frozenset({"text", "avatar_drop_image", "user_image"})
IMAGE_INPUT_TYPES = frozenset({"screen", "camera", "avatar_drop_image", "user_image"})
LIVE_VISION_STREAM_INPUT_TYPES = frozenset({"screen", "camera"})
# Field the frontend sets on continuous screen/camera frames (manual screen
# share and the voice-time vision heartbeat). Frames without it are one-shot
# attachments the user chose to send (screenshot button, pasted image).
LIVE_SHARE_FRAME_FIELD = "live_share"


def is_live_share_frame(message: Any) -> bool:
    """Whether ``message`` is a continuous share frame rather than a user attachment.

    Only an explicit ``live_share: true`` counts. Untagged screen/camera
    frames keep the attachment contract: the bundled web/Electron frontend
    always tags its live frames, and guessing from a missing ``request_id``
    could silently drop a photo another client attached on purpose.
    """
    return (
        isinstance(message, dict)
        and message.get("input_type") in LIVE_VISION_STREAM_INPUT_TYPES
        and message.get(LIVE_SHARE_FRAME_FIELD) is True
    )
