import type { WsEventType as RegisteredEvent } from '../../../shared-contracts/ws-events';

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

// Older backends may send partial payloads or event names newer than this build.
// Validate the envelope in the dispatcher and leave payload-specific gates in
// each handler, including the stamped character-switch exception on old sockets.
export interface WsFrame {
    type: string;
    [field: string]: any;
}

export type WsEventHandler = (response: WsFrame, socket: ChatSocket) => void;
export type WsHandlers = Partial<Record<RegisteredEvent, WsEventHandler>>;
