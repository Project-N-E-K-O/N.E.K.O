import type { WS_EVENTS, WsFrame as WireFrame, WsEventType as RegisteredEvent } from '@neko/shared-contracts/ws-events';
import type { AvatarRecord } from '../chat/avatar-contracts';
import type { LifeAction, LifeSnapshot } from '@neko/shared-contracts';

/**
 * The renderer progressively installs its classic-script APIs on window. Keep the
 * dynamic part at the host boundary: each controller's public methods and every
 * dependency between controllers are inferred from their concrete factories.
 */
export type Payload = Record<string, any>;

export interface WebSocketHost {
    _agentTaskMap: Map<string, Payload>;
    fetch: typeof fetch;
    appState: Payload;
    appConst: { HEARTBEAT_INTERVAL: number; VOICE_TRANSCRIPT_MERGE_WINDOW: number };
    [bridge: string]: any;
}

// Factories publish into one object in a fixed order. These are the only
// operations exposed through appWebSocket, including the legacy chat surface.
export interface WebSocketCommands {
    isOpen(): boolean | null | undefined;
    ensureWebSocketOpen(timeoutMs?: number): Promise<void>;
    refreshCoreApiCapability(options?: Payload): unknown;
    syncProactiveVisionConsent(enabled?: boolean): unknown;
    setGameVoiceTranscriptionState(next: Payload): void;
    connectWebSocket(): void;
    ensureAssistantTurnStarted(source: string, serverTurnId: unknown, meta: Payload | undefined, requestId: unknown): unknown;
    clearPendingAssistantTurnStart(): void;
    sendBrowserPairing(op: string, requestId: string, pairingId?: string): boolean;
    syncLifeSurface(): void;
    sendLifeAction(snapshot: LifeSnapshot, action: LifeAction): boolean;
    send(payload: unknown): void;
    stopHeartbeat(): void;
    cancelAutoReconnect(): void;
}

export interface WebSocketEnvironment {
    readonly window: WebSocketHost;
    readonly S: WebSocketHost['appState'];
    readonly C: WebSocketHost['appConst'];
    readonly mod: Partial<WebSocketCommands>;
}

export interface ChatSocket extends WebSocket {
    _nekoDroppedTurnTerminal?: boolean;
    _nekoDroppedClosedGameSessionIds?: Record<string, boolean>;
}

// Receivers accept older servers that omit fields and newer ones that send
// extra data. The shared registry controls required wire keys. Only list the
// optional extensions read by this client, not arbitrary keys from JSON.parse.
interface OptionalKeys {
    agent_status_update: 'lanlan_name';
    avatar_interaction_ack: 'reason' | 'turn_id';
    agent_notification: 'ui_notice' | 'hud_notice' | 'error_message' | 'task_id' | 'commission_id' | 'outcome_brief';
    capture_bridge_region_request: 'selection_only' | 'copy_to_clipboard' | 'session_timeout_ms';
    capture_bridge_request: 'target_id' | 'pid' | 'title';
    assistant_response: 'ui_enabled' | 'tts_enabled' | 'tts_cutover' | 'delivery_ids' | 'turn_id' | 'blocks' | 'request_id';
    response_discarded: 'reason' | 'request_id' | 'attempt' | 'max_attempts' | 'message';
    music_allowlist_add: 'http_urls';
    mini_game_invite_resolved: 'game_type' | 'game_url';
    game_window_state_change: 'lanlan_name' | 'session_id' | 'sdk_route_instance_id';
    focus_charge: 'at_ms';
    topic_hint: 'author';
    sticker_deferred: 'request_id';
    session_started: 'request_id' | 'session_epoch' | 'microphone_route' | 'duplex_handoff';
    session_failed: 'message';
    status: 'request_id' | 'turn_id' | 'message_key';
    system: 'request_id';
    browser_pairing: 'prompt' | 'request_id';
    conversation_settings_changed: 'ui_language' | 'ui_language_revision';
    chat_sync_history_changed: 'memoryEditedName';
    user_transcript_preview: 'asr_turn_id';
    user_activity: 'icebreaker_request_id';
    user_transcript: 'request_id' | 'source' | 'game_type' | 'session_id' | 'sdk_route_instance_id';
    audio_chunk: 'sdk_speech_correlation_id' | 'turn_id' | 'request_id' | 'playback_gain' | 'audio_done_timeout_ms';
    cozy_audio: 'isNewMessage' | 'format' | 'audioData';
    screen_share_error: 'message';
}

// A handler can forward unknown data, but cannot assume a value type merely
// because its name exists in the schema.
interface FieldValues<K extends RegisteredEvent> {
    text: string;
    message: string;
    data: string;
    request_id: string | null;
    turn_id: string | number | null;
    speech_id: string | null;
    interrupted_speech_id: string | null;
    sdk_speech_correlation_id: string;
    playback_gain: number;
    audio_done_timeout_ms: number;
    isNewMessage: boolean;
    will_retry: boolean;
    tts_enabled: boolean;
    ui_enabled: boolean;
    tts_cutover: boolean;
    revision: K extends 'chat_avatar_changed' ? AvatarRecord['revision']
        : K extends 'conversation_settings_changed' ? number : unknown;
    ui_language_revision: number;
    activity: { group: string; state: string; commission_id?: string };
    task_id: string;
    commission_id: string;
    ui_notice: Payload;
    hud_notice: { kind: 'plugin' | 'system'; id: string; name: string };
    session_id: string;
    sdk_route_instance_id: string;
    reason: string;
    game_type: string;
    snapshot: Payload;
    task: Payload;
}

// The legacy expression reader uses message as its lookup key. It has no
// current producer, so the generated registry has no required payload for it.
type WireKeys<K extends RegisteredEvent> = 'type' | (typeof WS_EVENTS)[K][number]
    | (K extends 'expression' ? 'message' : never);
type Extensions<K extends RegisteredEvent> = K extends keyof OptionalKeys ? OptionalKeys[K] : never;

// Pick only declared fields from the open wire format. A new backend can send
// extras, but a misspelling in a known handler must be a compile-time error.
export type WsFrame<K extends RegisteredEvent = RegisteredEvent> = K extends RegisteredEvent ? {
    [F in WireKeys<K>]: F extends keyof FieldValues<K> ? FieldValues<K>[F] : WireFrame<K>[F];
} & {
    [F in Extensions<K>]?: F extends keyof FieldValues<K> ? FieldValues<K>[F] : unknown;
} & {
    meta?: Payload;
    metadata?: Payload;
} : never;

export type WsEventHandler<K extends RegisteredEvent = RegisteredEvent> =
    (response: WsFrame<K>, socket: ChatSocket) => void;
export type WsHandlers = { [K in RegisteredEvent]?: WsEventHandler<K> };
