/** Shared contracts for the chat host, consumed by its installers and the React bridge. */
import type { ChatSurfaceMode } from '@neko/shared-contracts';
import type {
    ChatSurfaceBounds, ChatSurfaceCommand, ChatSurfaceCommandResult, ChatSurfaceGeometry,
    ChatSurfaceOwnerLease, ChatSurfaceProtocolApi,
    ChatSurfaceSnapshot, CompactChatState, RestorableChatSurfaceMode,
} from '@neko/shared-contracts/chat-surface-protocol';
import type {
    CaptionEvent, ChatMessage, CompactCaption, DrainResult,
    MessageUpdateOptions, PowerDetailRef,
} from '../chat/adapter-contracts';
import type { ChatHost, DetailEvent, HistoryDrop, InteractionInput, Reaction } from '../media/app-buttons-contracts';
import type { NormalizedLaunchIntent } from './bootstrap-03-launch-coordinator';
import type { ChatHostCoreParts } from './bootstrap-state-and-geometry';

export type CompactDragTarget = (EventTarget & Partial<Pick<Element, 'closest'>>) | null;
export type PointerPosition = Pick<MouseEvent, 'clientX' | 'clientY'>;
export type DragStart = Partial<Pick<MouseEvent, 'screenX' | 'screenY'>> & { touch?: boolean; compactSurface?: boolean };
export type DragStop = Partial<PointerPosition & Pick<MouseEvent, 'type' | 'button'> & Pick<TouchEvent, 'changedTouches'>> & {
    suppressClick?: boolean;
};
export interface DragState {
    sameWindowView: ChatSurfaceBounds | null;
    hostDrag: boolean;
    touch: boolean;
    startScreenX: number | null;
    startScreenY: number | null;
    grabClientX: number;
    grabClientY: number;
    pointerOffsetX: number;
    pointerOffsetY: number;
    startClientX: number;
    startClientY: number;
    compactSurface: boolean;
    moved: boolean;
    minimizedYarn: boolean;
    yarnLifecycleSequence: number;
    yarnSessionId: string;
}
export interface ResizeState {
    dir: string;
    startX: number;
    startY: number;
    origLeft: number;
    origTop: number;
    origWidth: number;
    origHeight: number;
}
export type SurfaceGeometry = Partial<ChatSurfaceGeometry>;
export interface SameWindowChatApi {
    getGeometry?(): SurfaceGeometry | null;
    getBounds?(): ChatSurfaceBounds | null;
    getHostBounds?(): ChatSurfaceBounds | null;
    prepareExpand?(): void;
    refreshMinimizedInputRects?(reason: string): void;
    fitMinimized?(input: { reason: string; extraRects: SurfaceRect[] }): boolean | void;
    getWorkArea?(): ChatSurfaceBounds | null;
    beginHostDrag?(grab: PointerPosition & Pick<DragState, 'touch' | 'grabClientX' | 'grabClientY'>): boolean;
    moveHostDrag?(pointer: PointerPosition): void;
    endHostDrag?(): void;
    syncBounds?: ChatSurfaceProtocolApi['syncBounds'];
    setBounds?(bounds: ChatSurfaceBounds, options: { shift: boolean; reason: string }): void;
}
export type DragProtocol = Omit<ChatSurfaceProtocolApi, 'getDesktopChatSurface'> & {
    getDesktopChatSurface(): Pick<SameWindowChatApi, 'syncBounds'> | null;
};
export type ViewShift = { bounds?: ChatSurfaceBounds; dx?: number; dy?: number; zoomFactor?: number };
export type SurfaceRect = Pick<DOMRect, 'left' | 'top' | 'width' | 'height'> & Partial<Pick<DOMRect, 'right' | 'bottom'>>;
export interface DesktopCompactLayout {
    dragging?: boolean;
    anchorVersion?: number;
    surface?: SurfaceRect;
    surfaceScreenRect?: SurfaceRect;
    ball?: SurfaceRect;
    workArea?: ChatSurfaceBounds | SurfaceRect;
    windowBounds?: ChatSurfaceBounds | SurfaceRect;
    compactChoicePlacement?: 'above' | 'below';
}
export interface CompactResize {
    side?: 'left' | 'right';
    phase?: 'start' | 'move' | 'end';
    width?: number;
    screenRect?: SurfaceRect;
    keepCarrier?: boolean;
}
export type IdleTier = 'none' | 'cat1' | 'cat2' | 'cat3';
export type IdleChange = { type?: string; tier?: IdleTier; source?: string };
export type IdleBall = { visible?: boolean; tier?: IdleTier; reason?: string; screenRect?: SurfaceRect | null };
export interface PairMove {
    screenRect?: SurfaceRect | null;
    bounds?: SurfaceRect;
    reason?: string;
    source?: string;
    force?: boolean;
}
export type ComposerVisibility = { hidden?: boolean; reason?: string };
export type TutorialEvent = DetailEvent<{ page?: string; yui15?: boolean }>;
export type CaptionUpdate = Partial<Omit<CaptionEvent, 'segmentId'>> & {
    segmentId?: number | string | null;
    segmentIndex?: number | string;
};
export type TurnEnd = {
    turnId?: string;
    source?: string;
    meta?: { source?: string; kind?: string; event?: { source?: string } };
};
export type TurnLifecycle = { turnId: string; acceptStreaming: boolean; turnEnded: boolean; gameClosed?: boolean };
export type BubbleWait = DrainResult
    | { drained: true; cancelled: false; timedOut: false }
    | { drained: false; cancelled: false; timedOut?: true };

export interface MessageAction {
    id: string;
    label: string;
    action: string;
    variant?: 'primary' | 'secondary' | 'danger';
    disabled?: boolean;
    payload?: Record<string, unknown>;
}
export type HostMessage = ChatMessage & {
    actions?: MessageAction[];
    baseAvatarUrl?: string;
    reaction?: Reaction;
    source?: string;
    icebreaker?: { source?: string; seatSessionId?: string };
};
export type IncomingMessage = Partial<HostMessage>;
export type Attachments = Parameters<NonNullable<ChatHost['setComposerAttachments']>>[0];
export interface GalgameOption { label: string; text: string }
export interface TutorialChatRequest { id: string; open: boolean; reason?: string }
export interface AvatarToolRequests {
    avatarToolMenuOpenRequest?: TutorialChatRequest | null;
    compactToolDrawerOpenRequest?: TutorialChatRequest | null;
    compactToolFanOpenRequest?: TutorialChatRequest | null;
    compactHistoryOpenRequest?: TutorialChatRequest | null;
}
export interface ChromeSlice {
    title?: string;
    assistantName?: string;
    userName?: string;
    iconSrc?: string;
    sendButtonLabel?: string;
    chatWindowAriaLabel?: string;
    messageListAriaLabel?: string;
    composerToolsAriaLabel?: string;
    composerAttachmentsAriaLabel?: string;
    importImageButtonLabel?: string;
    screenshotButtonLabel?: string;
    importImageButtonAriaLabel?: string;
    screenshotButtonAriaLabel?: string;
    removeAttachmentButtonAriaLabel?: string;
    failedStatusLabel?: string;
    jukeboxButtonLabel?: string;
    jukeboxButtonAriaLabel?: string;
    avatarGeneratorButtonLabel?: string;
    avatarGeneratorButtonAriaLabel?: string;
    exportConversationButtonLabel?: string;
    exportConversationButtonAriaLabel?: string;
    translateButtonLabel?: string;
    translateButtonAriaLabel?: string;
    galgameToggleButtonLabel?: string;
    galgameToggleButtonAriaLabel?: string;
    galgameLoadingLabel?: string;
}
export interface ViewProps extends ChromeSlice, AvatarToolRequests {
    inputPlaceholder?: string;
    inputHint?: string;
    emptyText?: string;
    translateEnabled?: boolean;
    onOpenPowerDetail?(ref: PowerDetailRef): void;
    chatSurfaceMode?: ChatSurfaceMode;
    compactChatState?: CompactChatState;
    composerDisabled?: boolean;
    compactInputLocked?: boolean;
    theaterPresentation?: { active?: boolean } | null;
}
export interface AvatarToolState {
    active: boolean;
    timestamp?: number;
    tool?: { id?: string } | null;
    toolId?: string | null;
    variant?: string;
    withinAvatarRange?: boolean;
    overCompactZone?: boolean;
    insideHostWindow?: boolean;
    cursorClientX?: number;
    cursorClientY?: number;
    cursorScreenX?: number;
    cursorScreenY?: number;
    textContext?: string;
}
export type AvatarInteraction = InteractionInput & {
    interactionId?: string;
    interaction_id?: string;
    target?: 'avatar';
    toolId?: string;
    pointer?: Partial<PointerPosition>;
    timestamp?: number;
};
export type MediaHandler<K extends keyof ChatHost> = Parameters<NonNullable<ChatHost[K]>>[0];
export interface HostCallbacks {
    onMessageAction: ((message: HostMessage, action: MessageAction) => void) | null;
    onComposerImportImage: MediaHandler<'setOnComposerImportImage'> | null;
    onComposerScreenshot: MediaHandler<'setOnComposerScreenshot'> | null;
    onComposerRemoveAttachment: MediaHandler<'setOnComposerRemoveAttachment'> | null;
    onComposerSubmit: MediaHandler<'setOnComposerSubmit'> | null;
    onComposerAudioMessage: MediaHandler<'setOnComposerAudioMessage'> | null;
    onTheaterSubmit: ((text: string) => void) | null;
    onTheaterSuggestedInputSelect: ((text: string) => void) | null;
    onTheaterEnd: (() => void) | null;
    onAvatarInteraction: ((payload: AvatarInteraction) => void | Promise<boolean>) | null;
    onAvatarToolStateChange: ((detail: AvatarToolState) => void) | null;
}
export type AudioTargetOptions = Partial<Parameters<NonNullable<ChatHost['setAudioMessageTarget']>>[1]>;
export type GalgameOptions = { persist?: boolean; force?: boolean; skipRender?: boolean; suppressRefetch?: boolean };
export type TranslateOptions = { persist?: boolean; source?: string; syncBridge?: boolean; suppressHostEvent?: boolean };
export type LeaseInput = Pick<ChatSurfaceOwnerLease, 'owner' | 'leaseId' | 'roundKey' | 'desiredPresentation' | 'desiredCompactState'>;
export type LeaseRelease = Pick<ChatSurfaceOwnerLease, 'leaseId' | 'roundKey'>;
export type LeaseResult = { ownerLease?: ChatSurfaceOwnerLease | null } & (
    | { accepted: false; reason: string }
    | { accepted: false; delegatedToHost: true; command: ChatSurfaceCommand; promise: Promise<ChatSurfaceCommandResult> }
    | { accepted: true; lease?: ChatSurfaceOwnerLease; desiredPresentation: string | null; effective?: boolean }
);
export type HistorySnapshot = { messages: HostMessage[]; updatedAt: number; resetAt?: number; handoffStartedAt?: number };

export interface HostState extends HostCallbacks {
    messages: HostMessage[];
    viewProps: ViewProps | null;
    chatSurfaceMode: ChatSurfaceMode;
    compactChatState: CompactChatState;
    composerAttachments: Attachments;
    composerHidden: boolean;
    goodbyeComposerHidden: boolean;
    pendingRollbackDrafts: Record<string, string>;
    rollbackDraft: string;
    _rollbackKey?: string;
    _avatarToolDeactivationKey: string;
    _avatarToolMenuOpenRequestSeq: number;
    galgameModeEnabled: boolean;
    galgameOptions: GalgameOption[];
    galgameOptionsLoading: boolean;
    galgameTemporarilyDisabled: boolean;
    choicePrompt: ChoicePrompt | null;
    _launchedMiniGameSessionIds: Record<string, boolean>;
    _galgameRequestSeq: number;
    pendingIcebreakerGalgameHandoffMessageId?: string | null;
    compactCaption?: CompactCaption | null;
    turnLifecycle?: TurnLifecycle | null;
    _closedCompactGameSessionIds?: Record<string, boolean>;
    _compactCaptionGameSessionId?: string;
    _activeCompactGameSessionId?: string;
    homeTutorialInteractionLocked: boolean;
    homeTutorialInputLocked: boolean;
    audioMessageTarget: string;
    deferredAudioMessageTarget: string | null;
    audioMessageActive: boolean;
    audioMessagePhase: 'idle' | 'active' | 'starting' | 'recording' | 'preview' | 'sending';
    pendingAvatarInteractions: AvatarInteraction[];
}

export interface ShellMachine {
    getState(): { authoritativeSnapshotActive: boolean; lastSnapshotSeq: number };
    applyInitialSurfaceMode(mode: RestorableChatSurfaceMode): void;
    applyAuthoritativeSnapshot(snapshot: ChatSurfaceSnapshot): { applied: boolean; reason?: string };
    acquireLease(input: LeaseInput): LeaseResult;
    renewLease(owner: string, leaseId: string): Promise<ChatSurfaceCommandResult>;
    releaseLease(owner: string, options?: LeaseRelease): LeaseResult;
}
export type StoryNode = 'root' | 'A' | 'B' | 'AA' | 'AB' | 'BA' | 'BB';
export interface IcebreakerStory {
    day: number;
    node: StoryNode;
    line: string;
    mode: 'open' | 'one' | 'fold';
    ending?: boolean;
    turn?: number;
}
export interface ChoicePrompt {
    sessionId: string;
    retryRequestId?: string;
    gameType?: string;
    source?: string;
    day1SeatHint?: 'seat' | 'reply' | 'hide';
    story?: IcebreakerStory;
    options: { choice: string; label: string; sessionId?: string; storyNode?: StoryNode; storyTurn?: number }[];
    revealDelayMs?: number;
    revealAt?: number;
}
export interface HostSnapshot {
    mounted: boolean;
    minimized: boolean;
    chatSurfaceMode: ChatSurfaceMode;
    compactChatState: CompactChatState;
    viewProps: ViewProps;
    messages: HostMessage[];
    composerAttachments: Attachments;
    composerHidden: boolean;
    composerHiddenRequested: boolean;
    goodbyeComposerHidden: boolean;
    composerExternallyLocked: boolean;
}
export interface SwitchSnapshot {
    messages: HostMessage[];
    choicePrompt: ChoicePrompt | null;
    launchedMiniGameSessionIds: string[];
    pendingIcebreakerGalgameHandoffMessageId: string;
    turnLifecycle: TurnLifecycle | null;
    galgameOptionsLoading: boolean;
    hadGalgameOptions: boolean;
    hadAssistantTurnInMessages: boolean;
    hadCompletedAssistantTurnInMessages: boolean;
    hadIncompleteAssistantTurn: boolean;
}
export interface LaunchState {
    bootPhase: 'idle' | 'booting' | 'ready';
    launchGeneration: number;
    initialMinimizedHandled: boolean;
    pendingIntent: NormalizedLaunchIntent | null;
    lastResolvedIntent: NormalizedLaunchIntent | null;
    pendingDeferredIntent: NormalizedLaunchIntent | null;
    pendingOpenAfterModelManagerHidden: boolean;
    openTransitionsCount: number;
}
export type InstalledCore = Required<Pick<ChatHostCoreParts,
    '$' | 'isSameWindowChatHost' | 'isElectronChatWindow' | 'isMobileWidth' | 'isHostDragActive' |
    'usesPageMinimizedBall' | 'getMobileMaxHeight' | 'getEffectiveGalgameEnabled' |
    'restoreChatFontPresetPreference' | 'readGalgameModePreference' | 'resetCompactChatState' |
    'isDesktopHomeCompactSurfaceRoute' | 'isCompactHomeMinimizeBallEnabled' |
    'refreshIdleCat1CompactMirrorPosition'>>;

// This entry runs after core, surface and feature installation. Keep the
// mutable parts bag private; these are the slots this entry consumes.
export interface ApiHost extends InstalledCore {
    state: HostState;
    mounted: boolean;
    surfaceProtocol?: DragProtocol;
    standaloneWindowAdapter?: { init(): void };
    legacyDesktopShim?: { init(): void };
    gameLeaseBridge?: { init(): void };
    shellStateMachine?: ShellMachine;
    launchCoordinator?: { getState(): LaunchState };
    pendingChatSurfaceMode?: { mode: ChatSurfaceMode } | null;
    lastRestorableChatSurfaceMode: RestorableChatSurfaceMode;
    dragState: DragState | null;
    resizeState: ResizeState | null;
    yarnDragSequence?: number;
    mobileUserHeight: number | null;
    MOBILE_MIN_HEIGHT: number;
    MOBILE_HEIGHT_STORAGE_KEY: string;
    MINIMIZED_SIZE: number;
    EVENT_PREFIX: string;
    IDLE_DOCK_TIER_NONE: 'none';
    IDLE_DOCK_TIER_CAT2: 'cat2';
    IDLE_DOCK_TIER_CAT3: 'cat3';
    idleDockTier: IdleTier;
    idleDockActive: boolean;
    idleDockParkedRestore: { position: { left: number; top: number } | null } | null;
    electronIdleDockParkedRestoreBounds: ChatSurfaceBounds | null;
    compactSurfaceAnchorLocked: boolean;
    compactSurfaceBottom: number | null;

    getShell(): HTMLElement | null;
    getHeader(): HTMLElement | null;
    getMinimizeButton(): HTMLElement | null;
    getOverlay(): HTMLElement | null;
    getSurfaceGeometry?(): SurfaceGeometry | null;
    getSameWindowChatApi?(): SameWindowChatApi | null;
    getCurrentChatSurfaceMode(): ChatSurfaceMode;
    getCurrentCompactChatState(): CompactChatState;
    readInitialChatSurfaceMode(): RestorableChatSurfaceMode;
    isYuiGuideDragLocked(): boolean;
    isShellMinimized(): boolean;
    stopDrag(options?: DragStop): void;
    applyCompactSurfacePosition(left: number, top: number): void;
    clampPosition(left: number, top: number): { left: number; top: number };
    applyPosition(left: number, top: number): void;
    rememberExpandedShellPosition(left: number, top: number): void;
    persistPosition(left: number, top: number): void;
    persistSize(width: number, height: number): void;
    resumeDeferredElectronIdleDockPosition?(): void;
    getCurrentCompactSurfaceRect(): SurfaceRect | null;
    noteCompactSurfaceManualDragRelease?(rect: SurfaceRect): void;
    dispatchCompactSurfaceLayoutChange(rect: SurfaceRect | null): void;
    armDragReleaseClickGuard(): void;
    reopenMinimizedMessageAfterDrag?(clientX?: number, clientY?: number): void;
    resumeDeferredMinimizedPreviewShrink?(): void;
    armMobileExpandClickGuard(clientX: number, clientY: number): void;
    toggleMinimized(): boolean;
    blockMobileExpandSyntheticPointerEvent(event: MouseEvent): void;
    consumeDragReleaseClickGuard(event: MouseEvent): void;
    ensureElectronChatMinimizedStateBridge(): void;
    applyMinimizedBallSkin(icon: Element | null): void;
    restoreFullPosition(): void;
    restorePosition(): void;
    syncCompactSurfaceAnchor(): void;
    scheduleMobileContentLayout(): void;
    scheduleCompactMinimizeBallTracking(): void;
    handleDesktopCompactLayoutChange(layout: DesktopCompactLayout | null): void;
    applyCompactSurfaceResizeRequest(request: CompactResize): void;
    syncCompactInteractionGeometry(): void;
    applyCompactSurfaceRect(left: number, top: number, width: number, height: number,
        options: { preserveBottom: boolean }): SurfaceRect | null;

    isGoodbyeIdleBallAppearanceActive(): boolean;
    isIdleDockPlaygroundBlocked(): boolean;
    suspendIdleDockForPlayground(): void;
    isIdleDockTierActive(): boolean;
    enterIdleDock(): void;
    hasIdleDockPendingOrActive(): boolean;
    exitIdleDock(options?: { preserveCurrentPosition?: boolean; parkRestoreForReturn?: boolean }): void;
    clearIdleDockState(): void;
    readAutoGoodbyeVisualTier(): IdleTier;
    handleElectronIdleReturnBallState(detail: IdleBall): void;
    scheduleElectronCat1PairMoveBounds(rect: SurfaceRect | undefined, options: { force: boolean; reason: string }): void;
    handleIdleCat1CompactMirrorState: EventListener;
    handleIdleCat1PlayYarnVisibility: EventListener;
    _handleIdleCat1PlaygroundYarnRequest: EventListener;
    _handleIdleCat1PlaygroundYarnActivate: EventListener;
    _handleIdleCat1PlaygroundState: EventListener;
    hasElectronIdleDockPendingOrActive(): boolean;
    exitElectronIdleDock(options?: {
        preserveCurrentPosition?: boolean;
        preserveScreenRect?: SurfaceRect | null;
        parkRestoreForReturn?: boolean;
    }): Promise<void>;

    ensureBundleLoaded(): Promise<unknown>;
    openWindow(options?: MouseEvent | Partial<NormalizedLaunchIntent>): Promise<{
        opened: boolean; reason?: string; deferred?: string; intent?: NormalizedLaunchIntent; cancelled?: boolean;
    }>;
    closeWindow(options?: MouseEvent | { reason?: 'programmatic' | 'user' }): void;
    renderWindow(): void;
    revealPendingCompactSurfaceOpen(): void;
    refreshAssistantAvatarUrls(): void;
    refreshUserAvatarUrls(): void;
    ensureViewProps(): ViewProps;
    createBaseViewProps(): ViewProps;
    setViewProps(props?: ViewProps): void;
    setMessages(messages?: IncomingMessage[], options?: { keepClearedScreen?: boolean }): HostMessage[];
    appendMessage(message?: IncomingMessage): HostMessage | null;
    updateMessage(messageId?: string, patch?: IncomingMessage, options?: MessageUpdateOptions): HostMessage | null;
    removeMessage(messageId?: string): boolean;
    clearMessages(): void;
    clearGuideMessages(): void;
    getStateSnapshot(): HostSnapshot;
    captureSwitchSnapshot(): SwitchSnapshot;
    restoreSwitchSnapshot(snapshot: SwitchSnapshot, options?: { restoreTurnLifecycle?: boolean; rescheduleGalgame?: boolean }): void;
    restoreChatHistory(snapshot: HistorySnapshot): void;
    setComposerAttachments(attachments?: Attachments): void;
    setComposerHidden(hidden?: boolean): void;
    setGoodbyeComposerHidden(hidden: boolean, reason: string): void;
    syncGoodbyeComposerHidden(reason: string, options?: { localOnly?: boolean }): void;
    requestGoodbyeComposerHiddenState(reason: string): boolean;
    setGalgameModeEnabled(enabled: boolean, options: GalgameOptions): void;
    setHomeTutorialInteractionLocked(locked: boolean, reason: string): void;
    setHomeTutorialInputLocked(locked: boolean, reason: string): void;
    setGalgameModeTemporarilyDisabled(disabled: boolean): void;
    clearChoicePromptBySource(source: string, reason: string): boolean;
    clearIcebreakerChoicePrompt(sessionId: string, options?: { retryRequestId?: string }): boolean;
    rememberIcebreakerGalgameHandoff(messageId: string): void;
    waitForAssistantBubblesFlushed(timeout: number): Promise<BubbleWait>;
    handleCancelledGalgameBubbleWait?(sequence: number): void;
    fetchPendingIcebreakerGalgameHandoffOrLatest(): void;
    setCompactCaption(caption: CompactCaption | null): CompactCaption | null;
    setTurnLifecycle(lifecycle: TurnLifecycle | null): void;
    fetchGalgameOptionsForLatestTurn(): void;
    isHomeTutorialRunning(): boolean;
    bindSubtitleSettingsSync(): void;
    syncChatSurfaceModeUI(): void;
    prewarmUserDisplayName(): void;
    isHomeTutorialInteractionLocked(): boolean;
    dispatchHostEvent(name: 'avatar-generator-click', detail: Record<string, never>): void;
    flushPendingAuthoritativeSnapshotReconcile?(): void;
    setAvatarToolMenuOpen(open: boolean, reason?: string): boolean;
    setCompactToolDrawerOpen(open: boolean, reason?: string): boolean;
    setCompactHistoryOpen(open: boolean, reason?: string): boolean;
    deactivateAvatarTool(): void;
    handleComposerScreenshot(): boolean;
    isAudioMessageActive(): boolean;
    prepareCompactHistoryDropSubmit(payload: HistoryDrop): void;
    rollbackLastDraft(requestId: string): void;
    clearPendingRollbackDraft(requestId: string): void;
    ensureChatSurfaceVisible(): boolean;
    setChatSurfaceMode(mode: ChatSurfaceMode): ChatSurfaceMode;
    cycleChatSurfaceMode(): ChatSurfaceMode;
    setCompactChatState(state: CompactChatState): CompactChatState;
    getCompactCaption(): CompactCaption | null;
    setTranslateEnabled(enabled: boolean, options: TranslateOptions): boolean;
    getCompactSurfaceBaseRect(): SurfaceRect | null;
    republishCompactSurfaceLayoutChange(reason?: string): boolean;
    setMiniGameInvitePrompt(payload: ChoicePrompt): void;
    setIcebreakerChoicePrompt(payload: ChoicePrompt): void;
    setChoicePrompt(payload: ChoicePrompt): void;
    setNewUserIcebreakerPrompt(payload: ChoicePrompt): void;
    handleMiniGameInviteResolved(payload: { sessionId: string; action: string; url?: string; gameType?: string }): void;
    restoreWebAskHistory(name?: string): boolean;
}
