/** Type-only contracts for browser windows, the Electron relay and the chat mirror. */
export type JsonValue = null | boolean | number | string | JsonValue[] | { [key: string]: JsonValue };
export type TargetScope = 'all' | 'pet' | 'chat' | 'others';
export type RendererRole = 'pet' | 'compact-chat' | 'full-chat';
export type Transport = 'none' | 'broadcast-channel' | 'post-message' | 'electron-ipc';
export type JsonFailure = 'unserializable-payload' | 'unsupported-payload-type';
export type ValidationFailure = {
    ok: false;
    reason: JsonFailure | 'invalid-message' | 'unsupported-protocol-version'
        | 'invalid-topic' | 'invalid-target-scope' | 'payload-too-large';
    byteLength?: number;
    maxBytes?: number;
};
export type ValidationResult = ValidationFailure | {
    ok: true;
    topic: string;
    targetScope: TargetScope;
    payload: JsonValue;
    byteLength: number;
};

export interface BusCandidate {
    protocolVersion?: unknown;
    topic?: unknown;
    targetScope?: unknown;
    payload?: unknown;
}
export interface BusEnvelope {
    protocolVersion?: number;
    topic: string;
    targetScope?: TargetScope;
    senderRole?: RendererRole;
    senderId?: string;
    msgId?: number;
    origin?: string;
    timestamp?: number;
    payload?: unknown;
}
export interface WindowPacket {
    __nekoCrossWindowBusV1?: true;
    envelope?: BusEnvelope;
}
export type BusHandler = (message: BusEnvelope) => void;
export interface BusAck { ok: boolean; reason?: string; msgId?: number }
export interface HostBus {
    publish(topic: string, payload: JsonValue, options: { targetScope: TargetScope }): Promise<BusAck> | BusAck;
    subscribe(handler: BusHandler): () => void;
}
export interface PublishOptions {
    targetScope?: TargetScope;
    targetWindow?: Window;
}
export type PublishResult = (ValidationFailure & { transport: Transport }) | {
    ok: false;
    reason: 'bus-destroyed' | 'ipc-publish-failed' | 'untrusted-origin'
        | 'post-message-failed' | 'transport-unavailable';
    transport: Transport;
} | {
    ok: true;
    byteLength: number;
    transport: 'electron-ipc';
    ack: Promise<BusAck>;
} | {
    ok: true;
    byteLength: number;
    transport: 'broadcast-channel' | 'post-message';
    msgId: number;
};

export interface CrossWindowBus {
    PROTOCOL_VERSION: number;
    MAX_BYTES: number;
    MAX_TOPIC_LEN: number;
    BROADCAST_CHANNEL_NAME: string;
    BUS_DOM_EVENT: string;
    TARGET_SCOPE: Readonly<Record<'ALL' | 'PET' | 'CHAT' | 'OTHERS', TargetScope>>;
    RENDERER_ROLE: Readonly<Record<'PET' | 'COMPACT_CHAT' | 'FULL_CHAT', RendererRole>>;
    publish(topic: string, payload: unknown, options?: PublishOptions): PublishResult;
    subscribe(handler: BusHandler): () => void;
    subscribe(topic: string, handler: BusHandler): () => void;
    registerPeerWindow(peer: Window): boolean;
    getTransportMode(): Transport;
    getSenderId(): string;
    getRole(): RendererRole;
    validateMessage(raw: unknown): ValidationResult;
    utf8ByteLength(text: string): number;
    destroy(): void;
}
export interface BusRuntime extends Partial<Pick<Window, 'addEventListener' | 'removeEventListener'
    | 'dispatchEvent' | 'location' | 'document' | 'crypto' | 'setTimeout'>> {
    clearTimeout?(id: number | ReturnType<typeof setTimeout>): void;
    BroadcastChannel?: typeof BroadcastChannel;
    CustomEvent?: typeof CustomEvent;
    opener?: Window | null;
    nekoDesktopHost?: { bus?: HostBus };
    __nekoCrossWindowBusInstalled?: boolean;
    createNekoCrossWindowBus?(options?: BusOptions): CrossWindowBus;
    nekoCrossWindowBus?: CrossWindowBus;
}
export interface BusOptions {
    window?: BusRuntime;
    maxBytes?: number;
    channelName?: string;
    senderId?: string;
    role?: RendererRole;
    origin?: string;
    hostBus?: HostBus | null;
    BroadcastChannel?: typeof BroadcastChannel | null;
    autoBindPageHide?: boolean;
}

export interface AvatarIdentity { name: string; uid: string; identityEpoch: number }
export type AvatarRef =
    | { kind: 'user-avatar-ref' }
    | { kind: 'local-avatar-cache'; author: string }
    | { kind: 'character-chat-avatar'; url: string; uid: string; revision?: string };
export type AttachmentRef = { kind: 'attachment-ref'; key: string; mimeType: string };
export interface MirrorBlock {
    type: string;
    text?: string;
    url?: string;
    alt?: string;
    label?: string;
    attachmentRef?: AttachmentRef;
}
export interface MirrorEntry {
    id?: string;
    author?: string;
    role?: string;
    avatarRef?: AvatarRef;
    avatarUrl?: string;
    blocks?: MirrorBlock[];
}
interface ListeningSnapshot {
    version: 1;
    request_id: string;
    character_name: string;
    captured_at: number;
    playback_id: string;
    expression: string | null;
    facts: string[];
}
// The same wire filter walks both full messages and partial updates. Only
// update packets can address an existing bubble by messageId.
interface MirrorFields {
    message?: MirrorEntry;
    patch?: MirrorEntry;
    messages?: MirrorEntry[];
    character?: string;
    sender?: string;
    target?: string;
    ts?: number;
    mirrorRole?: { uid: string; name: string; at: number };
}
export type MirrorPayload = MirrorFields & (
    | { type: 'append'; message: MirrorEntry }
    | { type: 'update'; messageId: string; patch?: MirrorEntry }
    | { type: 'recommendation_request'; requestId: string; character: string }
    | { type: 'recommendation_snapshot'; requestId: string; character: string; messages: MirrorEntry[] }
    | { type: 'recommendation_reset'; ids: string[] }
    | { type: 'listening_context_request'; nonce: string; requestId: string; playbackId: string; characterName: string }
    | { type: 'listening_context_response'; nonce: string; characterName: string; snapshot: ListeningSnapshot | null }
);
export interface MirrorBridgeEvent { type: 'chat_mirror'; sender: string; payload: MirrorPayload; ts: number }
export interface MirrorHost {
    appendMessage?(message: MirrorEntry): unknown;
    updateMessage?(messageId: string, patch: MirrorEntry): unknown;
}
export interface MirrorGlobals {
    __nekoCrossWindowChatMirrorInstalled?: boolean;
    __nekoBroadcastChatMirror?(payload: MirrorPayload): void;
    __nekoMirrorChatAppend?(host: MirrorHost | null, message: MirrorEntry): void;
    __nekoMirrorChatUpdate?(host: MirrorHost | null, messageId: string, patch: MirrorEntry): void;
    __nekoResolveMirrorAttachment?(ref: AttachmentRef): string | null;
    appChatAvatarState?: {
        getIdentity(): AvatarIdentity | null;
        getRecord(): { revision?: string } | null;
        getDataUrl(): string | null;
    };
    appChatAvatar?: { init(): void; getCurrentAvatarDataUrl?(): string | null };
    nekoWindowRole?: { pinnedName?: string };
    nekoElectronMusicBridge?: { send(packet: { type: 'chat_mirror'; sender: string; ts: number; payload: JsonValue }): void };
    nekoCrossWindowBus?: CrossWindowBus;
}
