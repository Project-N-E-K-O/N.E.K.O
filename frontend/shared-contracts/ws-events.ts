// Generated from config/ws_events.py by uv run python scripts/check_ws_events.py --write.
// Keys are wire names. Each list contains the minimum required payload keys, not value types.
export const WS_EVENTS = {
  activity_context_prompt: ['context'],
  agent_builtin_activity: ['activity'],
  agent_notification: ['source', 'status', 'text'],
  agent_status_update: ['snapshot'],
  agent_task_update: ['task'],
  assistant_response: ['text', 'isNewMessage'],
  audio_chunk: ['speech_id'],
  audio_done: ['speech_id'],
  auto_close_mic: ['message'],
  avatar_interaction_ack: ['interaction_id', 'accepted'],
  browser_pairing: [],
  cancel_topic_hint: ['turn_id'],
  capture_bridge_computer_use_request: ['request_id'],
  capture_bridge_region_request: ['request_id'],
  capture_bridge_request: ['request_id'],
  catgirl_switched: ['new_catgirl', 'old_catgirl', 'switch_revision'],
  chat_avatar_changed: ['character_uid', 'revision'],
  chat_blocks: ['blocks'],
  chat_sync_history_changed: ['characterSyncId'],
  conversation_settings_changed: ['revision', 'changed_keys'],
  cozy_audio: [],
  emotion: ['emotion', 'confidence'],
  expression: [],
  focus_charge: ['charge'],
  focus_state: ['active'],
  focus_thinking: ['active'],
  game_route_speech_cancel: ['game_type', 'session_id', 'sdk_speech_correlation_id'],
  game_window_state_change: ['action', 'game_type'],
  jukebox_control: ['command'],
  life_surface: ['lanlan_name', 'revision', 'mode', 'working', 'work', 'discover'],
  mini_game_invite_options: ['game_type', 'session_id', 'options'],
  mini_game_invite_resolved: ['action', 'session_id'],
  music_allowlist_add: ['domains'],
  music_command: ['op', 'request_id'],
  music_play_url: ['url'],
  nekopower_question: ['question_id', 'question'],
  plugin_view: ['view'],
  pong: [],
  reload_page: ['message'],
  repetition_warning: ['name'],
  request_screen_inspection: ['request_id', 'operation'],
  request_screenshot: ['request_id'],
  response_discarded: ['will_retry'],
  reviewed_input_activity: ['lanlan_name', 'timestamp'],
  role_action_state: ['lanlan_name', 'quiet'],
  screen_share_error: [],
  session_ended_by_server: ['input_mode'],
  session_failed: ['input_mode'],
  session_preparing: ['input_mode'],
  session_started: ['input_mode'],
  status: ['message'],
  sticker_deferred: ['reason'],
  sticker_queued: ['reason'],
  system: ['data'],
  task_outcome_commit: ['delivery_id', 'mode'],
  task_outcome_stage: ['delivery_id', 'block'],
  terminal_control: ['event'],
  topic_hint: ['turn_id'],
  user_activity: ['interrupted_speech_id'],
  user_avatar_changed: ['revision'],
  user_transcript: ['text'],
  user_transcript_preview: ['text', 'turn_id'],
  visit_cat_pose: ['visit_id', 'actor'],
  visit_cat_scene: ['visit_id', 'actor'],
  visit_cat_world: ['visit_id'],
  visit_cat_world_intent: ['visit_id', 'actor'],
  visit_debrief: ['visit_id', 'phase'],
  visit_invite: ['visit_id', 'peer_name'],
  visit_line: ['visit_id', 'line_id', 'text'],
  visit_line_abort: ['visit_id', 'line_id'],
  visit_line_delta: ['visit_id', 'line_id', 'text'],
  visit_state_change: ['visit_id', 'action'],
  visit_typing: ['visit_id', 'on'],
  vmc_state_changed: ['enabled'],
} as const;

export type WsEventType = keyof typeof WS_EVENTS;
export type WsFrame<T extends WsEventType = WsEventType> = T extends WsEventType
  ? { type: T; [field: string]: unknown } & Record<(typeof WS_EVENTS)[T][number], unknown>
  : never;

export type WsAction =
  | 'avatar_interaction'
  | 'browser_pairing'
  | 'capture_bridge_computer_use_response'
  | 'capture_bridge_region_response'
  | 'capture_bridge_response'
  | 'capture_bridge_status'
  | 'cat_greeting_check'
  | 'end_session'
  | 'goodbye_state'
  | 'greeting_check'
  | 'language_update'
  | 'life_surface'
  | 'music_playback_state'
  | 'pause_session'
  | 'ping'
  | 'proactive_vision_consent'
  | 'proactive_vision_invalidate'
  | 'reply_tail_capabilities'
  | 'reviewed_input_activity'
  | 'screen_inspection_response'
  | 'screen_share_stopped'
  | 'screenshot_response'
  | 'start_session'
  | 'stream_data'
  | 'telemetry'
  | 'terminal_control'
  | 'visit_bind'
  | 'visit_debrief_chip_ack'
  | 'visit_speech_progress'
  | 'voice_identity_control'
  | 'voice_input_control'
  | 'voice_play_end'
  | 'voice_play_start';

export type VmcEventType =
  | 'frame_ack'
  | 'ready';

export type VmcAction =
  | 'frame'
  | 'release';

export type VisitTransportEventType =
  | 'credentials'
  | 'media'
  | 'send'
  | 'stop';

export type VisitTransportAction =
  | 'auth'
  | 'caps'
  | 'recv'
  | 'state'
  | 'stats'
  | 'tx_backpressure';

export type BrowserViewingEventKind =
  | 'cancel'
  | 'line'
  | 'preview'
  | 'ready'
  | 'reselect';

export type BrowserViewingActionKind =
  | 'frame'
  | 'idle'
  | 'pause'
  | 'resume'
  | 'revoke'
  | 'shown'
  | 'start';

export type PluginRpcEventType =
  | 'event'
  | 'ping'
  | 'resp';

export type PluginRpcAction =
  | 'auth'
  | 'pong'
  | 'req'
  | 'subscribe';

export type PluginLogEventType =
  | 'append'
  | 'error'
  | 'initial'
  | 'ping';
