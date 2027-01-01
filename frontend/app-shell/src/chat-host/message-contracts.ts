/// <reference lib="es2022.intl" />
/** Host-side projections of the message store and the optional APIs supplied by the page. */
import type { ChatSurfaceMode } from '@neko/shared-contracts';
import type { CompactChatState } from '@neko/shared-contracts/chat-surface-protocol';
import type { AssistantTurnPipeline, CompactCaption, MessageBlock, QueueItem, TrackedBubble } from '../chat/adapter-contracts';
import type { AudioMessage, Emotion, HistoryDrop, SendOptions, StickerBatch, SubmissionResult } from '../media/app-buttons-contracts';
import type {
    Attachments, AvatarInteraction, AvatarToolRequests, AvatarToolState, BubbleWait, ChoicePrompt, StoryNode,
    ChromeSlice, GalgameOption, GalgameOptions, HostMessage, HostState, IncomingMessage, MessageAction,
    SurfaceRect, TurnLifecycle, ViewProps,
} from './host-contracts';
import type { BadgeBindings } from './layout-contracts';
import type { VisitChatContext } from './visit-chat-types';

export type CaptionInput = CompactCaption & { settlementOnly?: boolean };
export type VisitView = ReturnType<VisitChatContext['getVisitChatView']>;
export type ComposerDetail = { text: string; requestId: string; submitMethod: 'button' | 'enter' };
export type SubmitResult = false | void | Promise<SubmissionResult>;
export type StickerDetail = StickerBatch & { visitMode?: boolean };
export type PromptOption = ChoicePrompt['options'][number] & { text?: string };
export type PromptSource = 'galgame' | 'new_user_icebreaker' | 'mini_game_invite';
export type GameResolution = { sessionId: string; action: string; gameType?: string; url?: string };
export type GameLaunch = { sessionId: string; gameType: string; url: string; source: 'button' | 'ws' };
export type WatchLaunch = { mode: 'open' | 'prepare' | 'discover'; url?: string; topic?: string };
export type LaunchIntent = Pick<WatchLaunch, 'mode'> & {
    sessionId: string; lanlanName: string; prepareUrl: string; topic: string;
};
export type PreparePopup = (params: URLSearchParams, sessionId: string, characterName: string) => (() => void) | null;
export type GalgameHandoff = { icebreakerHandoffMessageId?: string };
export type HistoryRow = { role: 'assistant' | 'user'; text: string };
export type GalgamePayload = { messages: HistoryRow[]; language: string; lanlan_name?: string; master_name?: string };
export type LiveBubble = TrackedBubble & { restoredHistoryBlocks?: MessageBlock[] };
export type SwitchOptions = { restoreTurnLifecycle?: boolean; rescheduleGalgame?: boolean };
export type ReactionTarget = {
    message: HostMessage; text: string; name: string; generation: number; requestId: string | null;
};
export type SubtitleState = { subtitleEnabled?: boolean };
export type SubtitleChange = { changedKeys?: string[]; state?: SubtitleState };
export type HostTimer = number | ReturnType<typeof setTimeout>;
export type CompactUnfold = { x: number; y: number; seq: number };
export interface SurfaceSlice {
    chatSurfaceMode: ChatSurfaceMode;
    compactChatState: CompactChatState;
    compactMinimizeCancelSeq: number;
    compactUnfoldFrom: CompactUnfold | null;
    compactInputLocked?: boolean;
    catLocalTextOnly: boolean;
}
export interface ComposerSlice {
    composerHidden: boolean;
    goodbyeComposerHidden?: boolean;
    composerDisabled?: boolean;
    composerAttachments?: Attachments;
    inputPlaceholder?: string;
    inputHint?: string;
    audioMessageTarget?: string;
    rollbackDraft?: string;
    _rollbackKey?: string;
    _avatarToolDeactivationKey?: string;
}
export interface ExtensionsSlice {
    translateEnabled?: boolean;
    galgameModeEnabled: boolean;
    galgameOptions: GalgameOption[];
    galgameOptionsLoading: boolean;
    choicePrompt: ChoicePrompt | null;
    theaterPresentation?: ViewProps['theaterPresentation'];
    visitBar: NonNullable<VisitView>['bar'];
    avatarToolRequests: AvatarToolRequests;
}

type MinimizedMessage = { key: string; text: string };
type IcebreakerTurn = { sessionId: string; storyNode?: StoryNode; storyTurn?: number };
type IcebreakerText = IcebreakerTurn & { text: string; requestId: string };
type IcebreakerChoice = IcebreakerTurn & { gameType: string; choice: string; label: string; option: PromptOption };
type EmptyDetail = Record<string, never>;

/** Event names are relative to the host prefix. Keep each payload paired with its consumer. */
export interface HostEventMap {
    'action': { message: HostMessage; action: MessageAction };
    'submit': ComposerDetail;
    'avatar-interaction': AvatarInteraction;
    'avatar-tool-state': AvatarToolState;
    'import-image': EmptyDetail;
    'screenshot': { handled: boolean };
    'remove-attachment': { attachmentId: string };
    'jukebox-click': EmptyDetail;
    'avatar-generator-click': EmptyDetail;
    'chat-export-click': EmptyDetail;
    'translate-toggle': { enabled: boolean };
    'galgame-mode-change': { enabled: boolean };
    'galgame-option-select': { text: string; requestId: string; source: 'galgame-option'; label?: string };
    'icebreaker-free-text-submit': IcebreakerText;
    'icebreaker-choice-selected': IcebreakerChoice;
    'composer-attachments-change': { hasAttachments: boolean };
    'compact-chat-state-change': { state: CompactChatState };
    'chat-surface-mode-change': { mode: ChatSurfaceMode; previousMode: ChatSurfaceMode; desktopBallAlreadyTakenOver?: boolean };
    'nekopower-ask-waiting-change': BadgeBindings['ballBadgeState'] & {
        waiting: boolean;
        badge_text: string;
        counts: { waiting: number; failed_unread: number; running: number; recent_done: number };
    };
    'minimized-message-preview-gesture': { gesture: 'dismiss' | 'leave' | 'hover' | 'pin'; anchor?: SurfaceRect | null };
    'minimized-message-preview-change': {
        message: (MinimizedMessage & {
            tasks_preview: ReturnType<BadgeBindings['getBallTasksPreview']>;
            unread: boolean;
            newMessageLabel: string;
            dark: boolean;
        }) | null;
    };
}

export interface MessageHandlers {
    handleMessageAction(message: HostMessage, action: MessageAction): void;
    handleComposerSubmit(payload: Partial<ComposerDetail> & {
        sessionId?: string; storyNode?: StoryNode; storyTurn?: number; storyEnding?: boolean;
    }): SubmitResult;
    handleComposerImportImage(): void;
    handleComposerScreenshot(): boolean;
    handleComposerAudioMessage(payload: AudioMessage): Promise<boolean>;
    handleAudioMessageActiveChange(active: boolean, phase?: HostState['audioMessagePhase']): void;
    handleComposerRemoveAttachment(attachmentId: string): void;
    handleTheaterSuggestedInputSelect(text: string): void;
    handleTheaterSubmit(text: string): void;
    handleTheaterEnd(): void;
    handleAvatarInteraction(payload: AvatarInteraction): void;
    handleAvatarToolStateChange(payload: AvatarToolState): void;
    handleJukeboxClick(): void;
    handleMiniGameLaunch(gameType: string): void;
    handleStickerOptimisticUpdate(detail: StickerDetail): void;
    handleStickerOptimisticDiscard(messageId: string): void;
    handleStickerBatchSubmit(detail: StickerDetail): false | Promise<boolean>;
    handleWatchTogetherLaunch(request?: WatchLaunch): void;
    handleAvatarGeneratorClick(): void;
    handleExportConversationClick(): void;
    handleTranslateToggle(): void;
    handleGalgameModeToggle(): void;
    handleGalgameOptionSelect(option: Partial<GalgameOption>): SubmitResult;
    handleChoiceSelect(option: PromptOption, source: PromptSource): void;
    handleCompactChatStateChange(next: CompactChatState): void;
    handleCompactMinimizeRequest(): boolean;
}

export type HandlersSlice = {
    [K in keyof MessageHandlers as K extends `handle${infer Name}` ? `on${Name}` : never]?: MessageHandlers[K];
} & Pick<ViewProps, 'onOpenPowerDetail'> & {
    onVisitBarAction?: VisitChatContext['handleVisitBarAction'];
    onCompactUnfoldPainted?: () => void;
    onNekoPowerAskWaitingChange?: (waiting: boolean) => void;
    onMinimizedChatMessageChange?: (message: MinimizedMessage | null) => void;
};
export interface NonMessageSlices {
    surface: SurfaceSlice;
    composer: ComposerSlice;
    extensions: ExtensionsSlice;
    chrome: ChromeSlice;
    handlers: HandlersSlice;
}
export type SliceName = keyof NonMessageSlices;
export type LegacyRenderProps = ViewProps & Partial<SurfaceSlice & ComposerSlice & Omit<ExtensionsSlice, 'avatarToolRequests'>> &
    HandlersSlice & { messages: readonly HostMessage[]; avatarToolRequests?: AvatarToolRequests };
export type RenderHint =
    | { type: 'noop'; patchExtensions?: never }
    | { type: 'patchSlices'; slices: SliceName[] }
    | ({ patchExtensions?: boolean } & (
        | { type: 'appendMessage'; message: HostMessage; appendedAtEnd: boolean; evictedIds: string[]; hasEvictedIdCollision: boolean }
        | { type: 'patchMessage'; messageId: string; message: HostMessage; orderUnchanged: boolean }
        | { type: 'removeMessages'; ids: string[]; hasRemainingIdCollision: boolean }
        | { type: 'replaceMessages' }
    ));
export interface StoreSyncState extends Partial<SurfaceSlice>, Pick<ChromeSlice, 'assistantName' | 'userName'> {
    messagesDirty: boolean;
    nonMessageDirty: boolean;
    extensionsDirty: boolean;
    hadCatMessages: boolean;
    lastHostMessagesRef: HostMessage[] | null;
    rollbackDraft: string;
    rollbackKey: string;
    avatarToolDeactivationKey: string;
}
export interface HostChatStore {
    getSnapshot(): { messages: readonly HostMessage[]; caption?: CompactCaption | null };
    subscribeSlice<T>(selector: (state: ReturnType<HostChatStore['getSnapshot']>) => T, listener: () => void): () => void;
    getErrorResetSeq(): number;
    subscribeErrorReset(listener: () => void): () => void;
    appendMessage(message: HostMessage): HostMessage | null;
    patchMessage(id: string, message: HostMessage): HostMessage | null;
    removeMessages(ids: string[]): void;
    replaceMessages(messages: HostMessage[]): void;
    setCaption?(caption: CaptionInput | null): void;
    setTurnLifecycle?(lifecycle: TurnLifecycle | null): void;
    patchSurface(surface: SurfaceSlice): void;
    patchComposer(composer: Partial<ComposerSlice>): void;
    patchExtensions(extensions: ExtensionsSlice): void;
    patchChrome(chrome: ChromeSlice): void;
    setHandlers(handlers: HandlersSlice): void;
    ingestLegacyProps?(props: LegacyRenderProps): void;
    dispose?(): void;
}
type LegacyMount = (root: HTMLElement, props: LegacyRenderProps) => void;
export interface StoreMount {
    createStore(): Partial<HostChatStore> | null;
    mountWithStore(root: HTMLElement, store: HostChatStore): void;
}
export type ChatBundle = Partial<StoreMount> & { mount?: LegacyMount; mountChatWindow?: LegacyMount };

export interface MessageWindow extends Pick<Window, 'document' | 'innerWidth' | 'innerHeight' | 'dispatchEvent'
    | 'addEventListener' | 'removeEventListener' | 'location' | 'open' | 'crypto' | 'localStorage'
    | 'sessionStorage' | 'setTimeout'> {
    clearTimeout(id: HostTimer): void;
    console?: Console;
    reactChatWindowHost?: { removeMessage?(id: string): void; maxMessages?: number };
    NekoChatWindow?: ChatBundle;
    nekoChatWindow?: { requestAutoCollapseAfterEnter?(detail: { requestId: string }): void; isCollapsed?(): boolean };
    __NEKO_IS_ELECTRON_PET__?: boolean;
    nekoChatHistory?: { publish(): void };
    AssistantTurnPipeline?: Partial<Pick<AssistantTurnPipeline, 'whenDrained' | 'getSnapshot'>> & {
        getTurnBubbles?(): LiveBubble[];
        getActiveBubble?(): LiveBubble | null;
    };
    currentTurnAssistantBubbles?: LiveBubble[];
    currentAssistantMessage?: LiveBubble | null;
    _lastSubmittedRequestId?: string | null;
    _assistantReplyQueue?: QueueItem[];
    _isProcessingRealisticQueue?: boolean;
    __NEKO_MULTI_WINDOW__?: boolean;
    __nekoGoodbyeChatComposerHidden?: { hidden: boolean; reason: string; timestamp: number };
    requestGoodbyeChatComposerHiddenState?(reason: string): boolean;
    __nekoDesktopCompactBallHandoff?: {
        requestCollapseHandoff(input: {
            commit(options?: { fallbackToLegacy?: boolean; awaitResult?: boolean }): false | void | Promise<boolean>;
        }): boolean;
    };
    __nekoRequestAvatarPreview?(): void;
    __nekoJukeboxToggle?(): void;
    Jukebox?: { toggle(): void };
    appChatAvatar?: { getModelAvatarDataUrl?(): string | null; showPopup?(anchor: Element | null): void };
    avatarPortrait?: {
        capture(options: { width: number; height: number; padding: number; shape: 'rounded'; radius: number;
            background: string; includeDataUrl: boolean }): Promise<{ dataUrl?: string; modelType?: string } | null>;
    };
    appChatExport?: { open?(): void; refreshMessageReaction?(id: string): void };
    appButtons?: {
        sendTextPayload?(text: string, options: SendOptions): Promise<SubmissionResult>;
        sendStickerBatchPayload?(detail: StickerDetail): Promise<boolean>;
        openImageImportPicker?(): void;
        removePendingAttachmentById?(id: string): void;
        captureScreenshotToPendingList?(): void;
    };
    appInterpage?: {
        postIcebreakerFreeTextSubmitted?(data: IcebreakerText): void;
        postIcebreakerChoiceSelected?(data: IcebreakerChoice): void;
    };
    appChat?: { upsertReactUserStickerMessage?(detail: StickerDetail): void };
    appState?: { lanlan_name?: string; mergeMessagesEnabled?: boolean; subtitleEnabled?: boolean };
    lanlan_config?: { lanlan_name?: string };
    mergeMessagesEnabled?: boolean;
    isNekoHomeTutorialInteractionLocked?(): boolean;
    universalTutorialManager?: { currentPage?: string; isTutorialRunning?: boolean };
    nekoTerminalControl?: { isReadonly(): boolean };
    i18next?: { language?: string };
    getCurrentLocale?(): string;
    appSettings?: { saveSettings(): void };
    nekoSubtitleShared?: {
        getSettings?(): SubtitleState;
        updateSettings?(settings: SubtitleState, options: { source: string; persist?: boolean }): void;
        subscribeSettings?(subscriber: (state: SubtitleState, change?: SubtitleChange) => void): void;
    };
    subtitleBridge?: {
        toggle?(): boolean;
        setSubtitleEnabled?(enabled: boolean, options: { persist: boolean; source: string }): void;
    };
    nekoSubtitleWindow?: { setEnabled?(enabled: boolean): void; show?(): void; hide?(): void };
    nekoLocalMutationSecurity?: { getMutationHeaders(): Promise<Record<string, string>>; refreshToken(): Promise<void> };
    captureMessageReactionTarget?(id: string): ReactionTarget | null;
    applyMessageReactionFromEmotion?(target: ReactionTarget | null, emotion: Partial<Emotion> | null): void;
}

/** Fields and operations provided by message handling. The context supplies
 * the shell, layout, page and feature bindings from their own declarations. */
export interface MessageBindings extends MessageHandlers {
    _chatStoreSyncState?: StoreSyncState | null;
    loadedPromise: Promise<ChatBundle> | null;
    chatStore?: HostChatStore | null;
    chatStoreRoot?: HTMLElement | null;
    chatStoreApi?: ChatBundle | null;
    rejectedChatStoreApi?: ChatBundle | null;
    compactMinimizeCancelSeq: number;
    compactMinimizeBallTargetAnchor: SurfaceRect | null;

    getStoredPosition(): { left: number; top: number } | null;
    clampPosition(left: number, top: number, options?: { fullHeight?: boolean }): { left: number; top: number };
    getCompactSurfaceMetrics(): { width: number; height: number; heightMeasured: boolean };
    applyCompactSurfaceRect(left: number, top: number, width: number, height: number,
        options?: { persist?: boolean; preserveBottom?: boolean }): SurfaceRect | null;
    seedCompactSurfaceAnchorForRender(): void;
    clearCompactMinimizePressTimer(): void;
    coerceChatSurfaceModeForHost(mode?: ChatSurfaceMode): ChatSurfaceMode;
    normalizeCompactChatState(state?: CompactChatState): CompactChatState;
    persistChatSurfaceModePreference(mode: ChatSurfaceMode): void;
    persistGalgameModePreference(enabled: boolean): void;
    applyGalgameBodyClass(): void;
    getNekoGoodbyeModeActive(): boolean;
    hasLocalGoodbyeModeSource(): boolean;
    getEffectiveComposerHidden(): boolean;
    getEffectiveComposerAttachmentsVisible(): boolean;
    syncComposerAttachmentsVisibility(previousVisible?: boolean): boolean;

    ensureBundleLoaded(): Promise<ChatBundle>;
    mountWindow(hint?: RenderHint): boolean;
    renderWindow(hint?: RenderHint): void;
    buildRenderProps(): LegacyRenderProps;
    buildSurfaceSlice(): SurfaceSlice;
    buildComposerSlice(visit?: VisitView): ComposerSlice;
    buildExtensionsSlice(visit?: VisitView): ExtensionsSlice;
    buildChromeSlice(): ChromeSlice;
    buildHandlersSlice(): HandlersSlice;
    dispatchHostEvent<K extends keyof HostEventMap>(name: K, detail: HostEventMap[K]): void;
    setCompactCaption(caption: CaptionInput | null): CompactCaption | null;
    setTurnLifecycle(lifecycle: TurnLifecycle | null): TurnLifecycle | null;
    setViewProps(next?: ViewProps): ViewProps;
    setGalgameModeTemporarilyDisabled(disabled: boolean, options?: GalgameOptions): void;
    setGalgameModeEnabled(enabled: boolean, options?: GalgameOptions): void;
    getRevealedChoicePrompt(): ChoicePrompt | null;
    invalidatePendingGalgameRequest(): boolean;
    isTheaterPresentationActive(): boolean;
    isLiveAssistantTurnInProgress(): boolean;
    isLiveAssistantTurnComplete(): boolean;
    waitForAssistantBubblesFlushed(timeout?: number, turnId?: string | null): Promise<BubbleWait>;
    handleCancelledGalgameBubbleWait(sequence: number): void;
    fetchGalgameOptionsForLatestTurn(options?: GalgameHandoff & { reuseExisting?: boolean }): void;
    queuePendingAvatarInteraction(detail: AvatarInteraction): void;
    prepareCompactHistoryDropSubmit(payload: HistoryDrop): boolean;
    cloneMessage(message: HostMessage): HostMessage;
    cloneMessage(message?: IncomingMessage): IncomingMessage | null;
    normalizeMessage(message: IncomingMessage | undefined, sortKey: number): HostMessage | null;
    sortMessages(messages: HostMessage[]): HostMessage[];
    persistWebAskHistory(name?: string): void;
}
