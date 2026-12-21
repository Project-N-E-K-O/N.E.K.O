import type { ChatLaunchSource } from '@neko/shared-contracts';
import type { ChatAvatar } from './avatar-contracts';
import type { AskBlock } from '../features/nekopower-ask-types';

/** Messages and events accepted by the host before React has mounted. */
export type Role = 'user' | 'assistant' | 'tool' | 'system';
export type MessageStatus = 'sending' | 'sent' | 'streaming' | 'failed';

export interface PowerDetailRef {
    page: 'commission' | 'familiar' | 'plugin';
    commission?: string;
    familiar?: string;
    plugin?: string;
    project?: string;
    tab?: string;
}

export type NoticePart = string | UiNotice;
export interface UiNotice {
    key?: string;
    fallback?: string;
    prefix_text?: string;
    has_prefix?: boolean;
    joiner?: string;
    parts?: NoticePart[];
    params?: Record<string, NoticePart | number | boolean>;
}

export interface TaskOutcome {
    type: 'task_outcome';
    commissionId: string;
    status: 'completed' | 'failed' | 'blocked' | 'cancelled';
    title: string;
    detailRef: PowerDetailRef;
    familiar?: { title: string; preset?: string; level?: number; leveled?: boolean; reached?: number | null };
    highlights?: string[];
    errorPreview?: string;
    uiNotice?: NoticePart;
    artifacts?: Array<{ url: string; caption?: string; mime?: string }>;
}

export interface HtmlCard {
    type: 'html_card';
    pluginId: string;
    cardId: string;
    targetLanlan: string;
    operation?: string;
    html?: string;
    css?: string;
    summary?: string;
    actions?: Record<string, unknown>;
}

export type MessageBlock =
    | { type: 'text'; text: string; plain_text?: boolean }
    | { type: 'image'; url: string; alt?: string }
    | { type: 'sticker'; stickerId: string; url: string; label: string; description: string; animated: boolean }
    | { type: 'status'; tone?: string; text: string }
    | { type: 'topic-hint'; author: string }
    | { type: 'link'; title?: string; description?: string; url: string; thumbnailUrl?: string }
    | { type: 'buttons'; buttons: Array<{ label: string }> }
    | HtmlCard
    | AskBlock
    | TaskOutcome;

export interface ChatMessage {
    id: string;
    role: Role;
    author: string;
    time: string;
    createdAt?: number;
    blocks: MessageBlock[];
    turnId?: string;
    status?: MessageStatus;
    avatarUrl?: string;
    avatarLabel?: string;
    sortKey?: number;
    spokenStreamText?: string;
}

export interface PendingOutcome {
    deliveryId: string;
    block: TaskOutcome;
}

export interface OutcomeReceipt extends PendingOutcome {
    turnId: string;
}

export interface QueuedMessage extends ChatMessage {
    text?: string;
    _nekoFlushRetryCount?: number;
    _nekoDeferredMuteBubbleIds?: string[] | null;
    _nekoCommittedOutcomes?: OutcomeReceipt[] | null;
}

export interface PreparedOutcomes {
    turnKey: string;
    deliveryIds: string[];
    entries?: OutcomeReceipt[];
}

export type MessageTarget =
    | { source: 'host'; message: ChatMessage }
    | { source: 'pending'; message: QueuedMessage };

/**
 * 她这段话里的一截，见 app-chat-text-utils.ts 的 splitCaptionParts。spoken：代码块、表格她念起来要念几个字；
 * held：还可能变成代码块或表格，这一段话说完之前先别拿去显示（说完时会再发一次不带 held 的）。
 */
export type CaptionPart = { held?: boolean } & (
    | { text: string; block?: undefined }
    | { block: 'code' | 'table'; spoken: number }
);

// 露到第 at 个字时停下来，等她念完没写出来的 spoken 个字（表格）
export interface CaptionPause {
    at: number;
    spoken: number;
}

export interface CaptionSegment {
    segmentId: string;
    text: string;
    pauses?: CaptionPause[];
}

export interface CompactCaption {
    turnId: string;
    segmentId: string | null;
    text: string;
    isEnded: boolean;
    isTurnEnded: boolean;
    segments?: CaptionSegment[];
    lastSegmentText?: string;
    pauses?: CaptionPause[];
}

// final：这一段话说完了，说不准的那一截按普通话或者代码、表格定下来
export type CaptionOptions = { isEnded?: boolean; isTurnEnded?: boolean; replay?: boolean; final?: boolean };
export type CaptionEvent = CaptionSegment & {
    turnId: string;
    parts?: CaptionPart[];
    __syncedToStore: boolean;
    __replay?: boolean;
    isEnded?: boolean;
    isTurnEnded?: boolean;
};

export type MessageUpdateOptions = { streamText?: boolean; pendingMusicCommand?: string };
// The React host returns its normalized message. Older hosts and test
// harnesses may acknowledge an update without returning the message.
export type AppendResult = ChatMessage | null;
export interface ReactMessageHost {
    appendMessage(message: ChatMessage): AppendResult;
    updateMessage(messageId: string, patch: Partial<ChatMessage>, options?: MessageUpdateOptions): ChatMessage | boolean | null | undefined;
    getState(): { messages?: ChatMessage[] };
    removeMessage(messageId: string): void;
    removeMessages?(messageIds: string[]): void;
    setCompactCaption?(caption: CompactCaption | null): void;
    getCompactCaption?(): CompactCaption | null;
    getCompactCaptionGameSessionId?(): string;
    isCompactCaptionGameSessionRevoked?(sessionId: string): boolean;
    setViewProps?(options: { onOpenPowerDetail(ref: PowerDetailRef): void }): void;
    openWindow?(options: { auto: boolean; source: ChatLaunchSource }): void;
}

// Switch rollback temporarily snapshots live handles. Keep references, never
// serialize the parent or replace the queue arrays exposed by the shims.
export type QueueItem = string | { text: string; turnId?: string };
export interface TrackedBubble {
    dataset: { reactChatMessageId: string; reactChatMessageStatus?: string };
    parentNode: { removeChild(bubble: TrackedBubble): void } | null;
    textContent: string;
    nodeType: number;
    isConnected: boolean;
    _stableTime?: string;
    _deliveryOutcome?: 'skipped' | 'appended' | 'queued' | 'failed';
    _pendingHostMessageRef?: QueuedMessage | null;
}

export interface TurnState {
    queue: QueueItem[];
    version: number;
    processingOwner: string | null;
    isProcessingQueue: boolean;
    buffer: string;
    fullText: string;
    endSealed: boolean;
    activeBubble: TrackedBubble | null;
    turnBubbles: TrackedBubble[];
    turnAttachments: Node[];
    pendingMusicCommand: string;
    isStructured: boolean;
    structuredStreaming: boolean;
    spokenText: string;
    spokenSplit: boolean;
    turnId: string | null;
    lastBubbleTime: number;
    spokenAwaitingBubble: boolean;
    captionSegmentTurnId: string;
    captionSegmentSeq: number;
    captionSegmentId: string;
    captionSegmentsTurnId: string;
    captionSegments: CaptionSegment[];
    requestId: string | null;
    turnVersionFresh: boolean;
    syncFlushTokens: Array<{ id: number }>;
    resetEpoch: number;
}

export type TurnSnapshot = Pick<TurnState,
    'turnId' | 'requestId' | 'isProcessingQueue' | 'isStructured' | 'structuredStreaming' |
    'fullText' | 'spokenText' | 'spokenSplit' | 'buffer' | 'pendingMusicCommand' |
    'endSealed' | 'turnAttachments' | 'version'
> & {
    phase: 'idle' | 'awaiting-bubble' | 'streaming' | 'draining' | 'sealed';
    queueLength: number;
    activeBubbleId: string | null;
    turnBubbleIds: string[];
    inFlight: boolean;
};

interface AssistantSession {
    assistantTurnId: string | null;
    assistantPendingTurnServerId: string | null;
    assistantTurnAwaitingBubble: boolean;
    assistantTurnRequestId: string | null;
}

export type SwitchSnapshot = Pick<TurnState,
    'turnId' | 'activeBubble' | 'fullText' | 'endSealed' | 'turnBubbles' | 'turnAttachments' |
    'spokenText' | 'spokenSplit' | 'spokenAwaitingBubble' | 'isStructured' | 'structuredStreaming' |
    'captionSegmentTurnId' | 'captionSegmentSeq' | 'captionSegmentId'
> & AssistantSession & {
    captionGameSessionId: string;
    captionGameRevocationEpoch: number;
    captionRevokedByGameClose: boolean;
    compactCaption: CompactCaption | null;
};

export interface LegacyTurnFields {
    _assistantReplyQueue: QueueItem[];
    _assistantReplyVersion: number;
    _realisticProcessingOwner: string | null;
    _isProcessingRealisticQueue: boolean;
    _assistantReplyBuffer: string;
    _assistantTurnFullText: string;
    _assistantTurnEndSealed: boolean;
    currentAssistantMessage: TrackedBubble | null;
    currentTurnAssistantBubbles: TrackedBubble[];
    currentTurnAssistantAttachments: Node[];
    _pendingMusicCommand: string;
    _turnIsStructured: boolean;
    _structuredAssistantStreaming: boolean;
    _assistantTurnSpokenText: string;
    _assistantTurnSpokenSplit: boolean;
    _nekoAssistantTurnId: string | null;
    _lastBubbleTime: number;
    _assistantTurnSpokenAwaitingBubble: boolean;
    _nekoCompactCaptionSegmentTurnId: string;
    _nekoCompactCaptionSegmentSeq: number;
    _nekoCompactCaptionSegmentId: string;
}

/**
 * 旧版桌面壳（lanlan_frd）直接读写的三个旧全局名。它们只是别名：读写都转到
 * 新名（`_assistantReplyQueue` / `_assistantReplyVersion` / `createAssistantBubble`），
 * 不另存状态。旧版桌面壳在读，下一个桌面版本发出后删。
 */
export interface DesktopShellLegacyAliases {
    _realisticGeminiQueue: QueueItem[];
    _realisticGeminiVersion: number;
    createGeminiBubble: ChatCommands['createAssistantBubble'];
}

export type TurnEvent =
    | { type: 'legacy-write'; field: keyof LegacyTurnFields }
    | { type: 'reset'; reason: string; version: number }
    | { type: 'bubble-created'; messageId: string; turnId: string | null }
    | { type: 'queue-start' | 'queue-idle' | 'recording-stop' | 'turn-discarded'; version: number }
    | { type: 'chunk'; sender: string; isNewMessage: boolean; structured?: boolean; createdVisibleBubble: boolean }
    | { type: 'turn-begin'; turnId: string; requestId: string | null; source: string }
    | { type: 'spoken-chunk' | 'turn-sealed' | 'turn-id' | 'switch-rollback-restored'; turnId: string | null }
    | { type: 'flush'; reason: 'manual' }
    | { type: 'clear-pending-music' | 'clear-active-bubble' | 'set-turn-bubbles' | 'clear-spoken-state' }
    | { type: 'disconnect-settle' | 'session-end'; source: string; version: number };

export type TurnListener = (snapshot: TurnSnapshot, event: TurnEvent) => void;
export type DrainResult = { drained: true; cancelled: false } | { drained: false; cancelled: true };
export type DrainPromise = Promise<DrainResult> & { cancel(): boolean };
export type DrainOptions = { turnId?: string | null; signal?: AbortSignal };
export interface DrainWaiter {
    turnId: string | null;
    version: number;
    settle(result: DrainResult): boolean;
}

export interface TurnOptions {
    turnId?: string;
    turn_id?: string;
    version?: number;
}

export interface BubbleOptions {
    turnId?: string;
    status?: MessageStatus;
    suppressTurnStart?: boolean;
}

export interface AppendOptions {
    expectedVersion?: number;
    blocks?: MessageBlock[];
    ui_enabled?: boolean;
    uiEnabled?: boolean;
    tts_enabled?: boolean;
    ttsEnabled?: boolean;
    tts_cutover?: boolean;
    ttsCutover?: boolean;
    turn_id?: string;
    turnId?: string;
    delivery_ids?: string[];
    deliveryIds?: string[];
    skipMutedLipSync?: boolean;
    skipReactSync?: boolean;
    _onSpokenApplied?(): void;
}

export type BeginOptions = { turnId?: string; requestId?: string; source?: string; discardPending?: boolean };
export type IngestOptions = TurnOptions & {
    options?: AppendOptions;
    sender?: string;
    isNewMessage?: boolean;
    ttsCutover?: boolean;
};

export interface UserMessage {
    text?: string;
    imageUrls?: string[];
    id?: string;
    time?: string;
    status?: MessageStatus;
}
export interface StickerMessage {
    messageId: string;
    items: Array<{ id: string; url: string; label?: string; description?: string; animated?: boolean }>;
    status?: MessageStatus;
}
export interface ReplyTailDescriptor {
    version: number;
    request_id: string;
    reply_id: string;
    registration_id: string;
    invocation_id?: string;
    call_id?: string;
}

export interface ChatBlocksPayload {
    reply_tail?: ReplyTailDescriptor;
    blocks?: MessageBlock[];
    request_id?: string;
    metadata?: { source_name?: string; source?: string };
}
export type ReplyTailPayload = ChatBlocksPayload & { reply_tail: ReplyTailDescriptor };
export type TailPlacement = Pick<ChatMessage, 'id' | 'createdAt'> & { sortKey: number };

export interface OutcomeFrame {
    delivery_id?: string;
    deliveryId?: string;
    mode?: string;
    turn_id?: string;
    turnId?: string;
    block?: unknown;
}

export interface VisitLine {
    messageId: string;
    speaker?: { self?: boolean; kind?: string };
    author?: string;
    blocks?: MessageBlock[];
    text?: string;
    notice?: string;
    avatarUrl?: string;
    sortKey?: number;
}

export interface TurnStartDetail {
    turnId?: string;
    meta?: { source?: string; mirror?: { session_id?: string }; game_route?: { session_id?: string } };
}
export interface GameWindowDetail {
    sessionId?: string;
    gameType?: string;
    action?: string;
}

interface ChatCommands {
    appendMessage(text: string, sender: string, isNewMessage?: boolean, options?: AppendOptions): boolean;
    createAssistantBubble(text: string, options?: BubbleOptions): TrackedBubble;
    processRealisticQueue(version?: number): Promise<void>;
    renderVisitLine(spec: VisitLine): boolean;
    openPowerDetail(ref: PowerDetailRef): void;
}

export interface AssistantTurnPipeline extends ChatCommands {
    getSnapshot(): TurnSnapshot;
    isInFlight(): boolean;
    subscribe(listener: TurnListener): () => void;
    whenDrained(turnId?: string | DrainOptions | null, options?: DrainOptions): DrainPromise;
    getPendingDrainWaiterCount(): number;
    getVersion(): number;
    getActiveBubble(): TrackedBubble | null;
    getTurnBubbles(): TrackedBubble[];
    getTurnAttachments(): Node[];
    hasPendingOutputBacklog(): boolean;
    hasActiveTurnState(): boolean;
    setTurnId(turnId: string | null): string | null;
    clearPendingMusicCommand(): void;
    clearActiveBubble(): void;
    setTurnBubbles(bubbles: TrackedBubble[]): void;
    clearSpokenState(): void;
    flushAndSealTurnEnd(turnId?: string): boolean;
    flushAndSettleOnDisconnect(source?: string): void;
    markClosedGameSession(sessionId: string): void;
    stopOutputOnSessionEnd(source?: string): void;
    discardCurrentTurn(): { hadTrackedBubbles: boolean };
    resetForRecordingStop(): void;
    captureSwitchSnapshot(): SwitchSnapshot;
    restoreSwitchSnapshot(snapshot: SwitchSnapshot, options?: { captionOnly?: boolean }): boolean;
    beginTurn(options?: BeginOptions): string | null;
    ingestTextChunk(text: string, options?: IngestOptions): boolean;
    ingestSpokenStreamText(text: string, turnId?: string, options?: IngestOptions): boolean;
    sealTurnEnd(turnId?: string | TurnOptions, options?: TurnOptions): boolean;
    flushNow(): boolean;
    reset(reason?: string): void;
    setMessageStatus(element: TrackedBubble, role: Role, status: MessageStatus): void;
    appendUserMessage(payload?: UserMessage): AppendResult;
    upsertUserStickerMessage(payload: StickerMessage): string | AppendResult;
    appendChatBlocks(payload: ChatBlocksPayload, placement?: TailPlacement): boolean;
    appendHtmlCard(block: HtmlCard): boolean;
    appendTopicHint(author: string, turnId: string): AppendResult;
    removeTopicHint(turnId: string): void;
    stageTaskOutcome(frame: OutcomeFrame): boolean;
    commitTaskOutcome(frame: OutcomeFrame): boolean;
    getSpokenText(): string;
    getLegacyGlobalWriteCounts(): Partial<Record<keyof LegacyTurnFields, number>>;
}

export interface AppChat extends ChatCommands {
    getCurrentTimeString(): string;
    ensureUserDisplayName(): Promise<string>;
    checkAndUnlockFirstDialogueAchievement(): Promise<void>;
    markAssistantVisibleResponse(): void;
    markFirstUserInput(): void;
    isFirstUserInput(): boolean;
    isFirstAIResponse(): boolean;
    appendReactUserMessage: AssistantTurnPipeline['appendUserMessage'];
    upsertReactUserStickerMessage: AssistantTurnPipeline['upsertUserStickerMessage'];
    appendReactChatBlocks: AssistantTurnPipeline['appendChatBlocks'];
    appendReactTopicHint: AssistantTurnPipeline['appendTopicHint'];
    removeReactTopicHint: AssistantTurnPipeline['removeTopicHint'];
    stageReactTaskOutcome: AssistantTurnPipeline['stageTaskOutcome'];
    commitReactTaskOutcome: AssistantTurnPipeline['commitTaskOutcome'];
    handleTaskOutcomeStage: AssistantTurnPipeline['stageTaskOutcome'];
    handleTaskOutcomeCommit: AssistantTurnPipeline['commitTaskOutcome'];
    getAssistantTurnSpokenText: AssistantTurnPipeline['getSpokenText'];
    setReactMessageStatus: AssistantTurnPipeline['setMessageStatus'];
}

interface Account {
    nickname?: string;
    display_name?: string;
    displayName?: string;
    username?: string;
    name?: string;
}
interface MasterNames {
    master_name?: string;
    master_display_name?: string;
    master_profile_name?: string;
    master_nickname?: string;
}

export interface AdapterWindow extends MasterNames, Partial<LegacyTurnFields>, Partial<DesktopShellLegacyAliases>,
    Pick<Window, 'location' | 'addEventListener' | 'dispatchEvent'>,
    Partial<Pick<AppChat, 'getCurrentTimeString' | 'checkAndUnlockFirstDialogueAchievement' |
        'appendMessage' | 'createAssistantBubble' | 'processRealisticQueue' | 'setReactMessageStatus' |
        'appendReactTopicHint' | 'appendReactChatBlocks' | 'removeReactTopicHint' |
        'stageReactTaskOutcome' | 'commitReactTaskOutcome' | 'getAssistantTurnSpokenText'>> {
    appState?: Partial<AssistantSession> & {
        assistantTurnCompletedId?: string;
        assistantTurnSettledId?: string;
        mergeMessagesEnabled?: boolean;
    };
    reactChatWindowHost?: ReactMessageHost;
    AssistantTurnPipeline?: AssistantTurnPipeline;
    handleReactTaskOutcomeStage?: AssistantTurnPipeline['stageTaskOutcome'];
    handleReactTaskOutcomeCommit?: AssistantTurnPipeline['commitTaskOutcome'];
    openReactPowerDetail?: AppChat['openPowerDetail'];
    appChat?: Partial<AppChat>;
    appChatAvatar?: Pick<ChatAvatar, 'getCurrentAvatarDataUrl'>;
    appChatTextUtils: {
        looksLikeStructuredRichText(text: string): boolean;
        splitCaptionParts?(text: string): CaptionPart[];
        endOpenBlock?(text: string): string;
        captionLine?(parts: CaptionPart[]): { text: string; pauses: CaptionPause[] };
    };
    appMutedLipSync?: { appendText(text: string, turnId: string, newSegment: boolean): void };
    nekoReplyTail?: {
        changed(): void;
        reset(): void;
        enqueue(payload: ChatBlocksPayload): boolean;
    };
    NekoPluginViews?: { clear(): void };
    AgentHUD?: { openPowerWindow(ref: PowerDetailRef): void };
    _chatAdapterActive?: boolean;
    _tryFlushPendingHostMessages?(): void;
    _clearPendingHostMessagesByIds?(ids: string[]): void;
    _resetReactChatSwitchState?(): void;
    __NEKO_MULTI_WINDOW__?: boolean;
    __NEKO_PIPELINE_DEV_WARN__?: boolean;
    __NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__?: string;
    __nekoStorageLocationStartupBarrier?: Promise<unknown>;
    waitForStorageLocationStartupBarrier?(): Promise<unknown>;
    t?(key: string, fallbackOrValues?: string | Record<string, number>): string;
    unlockAchievement?(key: string): Promise<unknown>;
    ensureAssistantTurnStarted?(source: string): void;
    beginSubtitleTurn?(): void;
    updateSubtitleStreamingText?(text: string): void;
    markSubtitleStructured?(): void;
    mergeMessagesEnabled?: boolean;
    nekoWindowRole?: { pinnedName?: string };
    lanlan_config?: MasterNames & { lanlan_name?: string };
    _currentCatgirl?: string;
    currentCatgirl?: string;
    currentUser?: Account;
    userProfile?: Account;
    appUser?: Account;
    username?: string;
    userName?: string;
    displayName?: string;
    nickname?: string;
}
