"""Wire discriminators for the application's WebSocket protocols.

The first field of a chat event is its wire name, followed by the minimum
payload keys shared by its producers. Values may be nullable. Additional fields
stay extensible. Keep the main socket separate from the visit media transport,
VMC, browser captions and plugin RPC. Upstream model APIs are separate protocols.

Run ``uv run python scripts/check_ws_events.py --write`` after editing.
"""

from enum import StrEnum, unique
from typing import Any


@unique
class WsEventType(StrEnum):
    """Server-to-page text frames on /ws/{lanlan_name}, including legacy readers."""

    required_fields: tuple[str, ...]

    def __new__(cls, name: str, *required_fields: str):
        member = str.__new__(cls, name)
        member._value_ = name
        member.required_fields = required_fields
        return member

    def frame(self, /, **fields: Any) -> dict[str, Any]:
        """Build a wire dictionary without coercing values or logging payloads."""
        if "type" in fields:
            raise ValueError("The event owns its type")
        for key in self.required_fields:
            if key not in fields:
                raise ValueError(f"Missing {key} for {self.value}")
        return {"type": self.value, **fields}

    ACTIVITY_CONTEXT_PROMPT = "activity_context_prompt", "context"
    AGENT_BUILTIN_ACTIVITY = "agent_builtin_activity", "activity"
    AGENT_NOTIFICATION = "agent_notification", "source", "status", "text"
    AGENT_STATUS_UPDATE = "agent_status_update", "snapshot"
    AGENT_TASK_UPDATE = "agent_task_update", "task"
    AUDIO_CHUNK = "audio_chunk", "speech_id"
    AUDIO_DONE = "audio_done", "speech_id"
    AUTO_CLOSE_MIC = "auto_close_mic", "message"
    AVATAR_INTERACTION_ACK = "avatar_interaction_ack", "interaction_id", "accepted"
    BROWSER_PAIRING = "browser_pairing"
    CANCEL_TOPIC_HINT = "cancel_topic_hint", "turn_id"
    CAPTURE_BRIDGE_COMPUTER_USE_REQUEST = "capture_bridge_computer_use_request", "request_id"
    CAPTURE_BRIDGE_REGION_REQUEST = "capture_bridge_region_request", "request_id"
    CAPTURE_BRIDGE_REQUEST = "capture_bridge_request", "request_id"
    CATGIRL_SWITCHED = "catgirl_switched", "new_catgirl", "old_catgirl", "switch_revision"
    CHAT_AVATAR_CHANGED = "chat_avatar_changed", "character_uid", "revision"
    CHAT_BLOCKS = "chat_blocks", "blocks"
    CHAT_SYNC_HISTORY_CHANGED = "chat_sync_history_changed", "characterSyncId"
    CONVERSATION_SETTINGS_CHANGED = "conversation_settings_changed", "revision", "changed_keys"
    COZY_AUDIO = "cozy_audio"
    EMOTION = "emotion", "emotion", "confidence"
    EXPRESSION = "expression"
    FOCUS_CHARGE = "focus_charge", "charge"
    FOCUS_STATE = "focus_state", "active"
    FOCUS_THINKING = "focus_thinking", "active"
    GAME_ROUTE_SPEECH_CANCEL = "game_route_speech_cancel", "game_type", "session_id", "sdk_speech_correlation_id"
    GAME_WINDOW_STATE_CHANGE = "game_window_state_change", "action", "game_type"
    # Streaming assistant reply from every provider, not only Google Gemini.
    # "gemini_response" is the historical wire name, so this member is the one
    # entry whose name differs from its value (see RENAMED_WIRE_MEMBERS in
    # scripts/ws_event_scan.py). Step 1: the frontends accept both
    # "gemini_response" and "assistant_response" while the server keeps sending
    # the old name for desktop builds that only know it. Step 2, after the next
    # desktop release: change the value to "assistant_response".
    ASSISTANT_RESPONSE = "gemini_response", "text", "isNewMessage"
    JUKEBOX_CONTROL = "jukebox_control", "command"
    MINI_GAME_INVITE_OPTIONS = "mini_game_invite_options", "game_type", "session_id", "options"
    MINI_GAME_INVITE_RESOLVED = "mini_game_invite_resolved", "action", "session_id"
    MUSIC_ALLOWLIST_ADD = "music_allowlist_add", "domains"
    MUSIC_COMMAND = "music_command", "op", "request_id"
    MUSIC_PLAY_URL = "music_play_url", "url"
    NEKOPOWER_QUESTION = "nekopower_question", "question_id", "question"
    PLUGIN_VIEW = "plugin_view", "view"
    PONG = "pong"
    RELOAD_PAGE = "reload_page", "message"
    REPETITION_WARNING = "repetition_warning", "name"
    REQUEST_SCREEN_INSPECTION = "request_screen_inspection", "request_id", "operation"
    REQUEST_SCREENSHOT = "request_screenshot", "request_id"
    RESPONSE_DISCARDED = "response_discarded", "will_retry"
    REVIEWED_INPUT_ACTIVITY = "reviewed_input_activity", "lanlan_name", "timestamp"
    ROLE_ACTION_STATE = "role_action_state", "lanlan_name", "quiet"
    SCREEN_SHARE_ERROR = "screen_share_error"
    SESSION_ENDED_BY_SERVER = "session_ended_by_server", "input_mode"
    SESSION_FAILED = "session_failed", "input_mode"
    SESSION_PREPARING = "session_preparing", "input_mode"
    SESSION_STARTED = "session_started", "input_mode"
    STATUS = "status", "message"
    STICKER_DEFERRED = "sticker_deferred", "reason"
    STICKER_QUEUED = "sticker_queued", "reason"
    SYSTEM = "system", "data"
    TASK_OUTCOME_COMMIT = "task_outcome_commit", "delivery_id", "mode"
    TASK_OUTCOME_STAGE = "task_outcome_stage", "delivery_id", "block"
    TERMINAL_CONTROL = "terminal_control", "event"
    TOPIC_HINT = "topic_hint", "turn_id"
    USER_ACTIVITY = "user_activity", "interrupted_speech_id"
    USER_AVATAR_CHANGED = "user_avatar_changed", "revision"
    USER_TRANSCRIPT = "user_transcript", "text"
    USER_TRANSCRIPT_PREVIEW = "user_transcript_preview", "text", "turn_id"
    VISIT_CAT_POSE = "visit_cat_pose", "visit_id", "actor"
    VISIT_CAT_SCENE = "visit_cat_scene", "visit_id", "actor"
    VISIT_CAT_WORLD = "visit_cat_world", "visit_id"
    VISIT_CAT_WORLD_INTENT = "visit_cat_world_intent", "visit_id", "actor"
    VISIT_DEBRIEF = "visit_debrief", "visit_id", "phase"
    VISIT_INVITE = "visit_invite", "visit_id", "peer_name"
    VISIT_LINE = "visit_line", "visit_id", "line_id", "text"
    VISIT_LINE_ABORT = "visit_line_abort", "visit_id", "line_id"
    VISIT_LINE_DELTA = "visit_line_delta", "visit_id", "line_id", "text"
    VISIT_STATE_CHANGE = "visit_state_change", "visit_id", "action"
    VISIT_TYPING = "visit_typing", "visit_id", "on"
    VMC_STATE_CHANGED = "vmc_state_changed", "enabled"


@unique
class WsAction(StrEnum):
    AVATAR_INTERACTION = "avatar_interaction"
    BROWSER_PAIRING = "browser_pairing"
    CAPTURE_BRIDGE_COMPUTER_USE_RESPONSE = "capture_bridge_computer_use_response"
    CAPTURE_BRIDGE_REGION_RESPONSE = "capture_bridge_region_response"
    CAPTURE_BRIDGE_RESPONSE = "capture_bridge_response"
    CAPTURE_BRIDGE_STATUS = "capture_bridge_status"
    CAT_GREETING_CHECK = "cat_greeting_check"
    END_SESSION = "end_session"
    GOODBYE_STATE = "goodbye_state"
    GREETING_CHECK = "greeting_check"
    LANGUAGE_UPDATE = "language_update"
    MUSIC_PLAYBACK_STATE = "music_playback_state"
    PAUSE_SESSION = "pause_session"
    PING = "ping"
    PROACTIVE_VISION_CONSENT = "proactive_vision_consent"
    PROACTIVE_VISION_INVALIDATE = "proactive_vision_invalidate"
    REPLY_TAIL_CAPABILITIES = "reply_tail_capabilities"
    REVIEWED_INPUT_ACTIVITY = "reviewed_input_activity"
    SCREEN_INSPECTION_RESPONSE = "screen_inspection_response"
    SCREEN_SHARE_STOPPED = "screen_share_stopped"
    SCREENSHOT_RESPONSE = "screenshot_response"
    START_SESSION = "start_session"
    STREAM_DATA = "stream_data"
    TELEMETRY = "telemetry"
    TERMINAL_CONTROL = "terminal_control"
    VISIT_BIND = "visit_bind"
    VISIT_DEBRIEF_CHIP_ACK = "visit_debrief_chip_ack"
    VISIT_SPEECH_PROGRESS = "visit_speech_progress"
    VOICE_IDENTITY_CONTROL = "voice_identity_control"
    VOICE_INPUT_CONTROL = "voice_input_control"
    VOICE_PLAY_END = "voice_play_end"
    VOICE_PLAY_START = "voice_play_start"


@unique
class VmcEventType(StrEnum):
    FRAME_ACK = "frame_ack"
    READY = "ready"


@unique
class VmcAction(StrEnum):
    FRAME = "frame"
    RELEASE = "release"


@unique
class VisitTransportEventType(StrEnum):
    CREDENTIALS = "credentials"
    MEDIA = "media"
    SEND = "send"
    STOP = "stop"


@unique
class VisitTransportAction(StrEnum):
    AUTH = "auth"
    CAPS = "caps"
    RECV = "recv"
    STATE = "state"
    STATS = "stats"
    TX_BACKPRESSURE = "tx_backpressure"


@unique
class BrowserViewingEventKind(StrEnum):
    CANCEL = "cancel"
    LINE = "line"
    PREVIEW = "preview"
    READY = "ready"
    RESELECT = "reselect"


@unique
class BrowserViewingActionKind(StrEnum):
    FRAME = "frame"
    IDLE = "idle"
    PAUSE = "pause"
    RESUME = "resume"
    REVOKE = "revoke"
    SHOWN = "shown"
    START = "start"


@unique
class PluginRpcEventType(StrEnum):
    EVENT = "event"
    PING = "ping"
    RESP = "resp"


@unique
class PluginRpcAction(StrEnum):
    AUTH = "auth"
    PONG = "pong"
    REQ = "req"
    SUBSCRIBE = "subscribe"


@unique
class PluginLogEventType(StrEnum):
    APPEND = "append"
    ERROR = "error"
    INITIAL = "initial"
    PING = "ping"
