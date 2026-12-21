/**
 * Type-only boundaries of the composer, mic and screenshot controller.
 * These hosts are installed in separate script slots. Electron satellite
 * windows and the web page can supply different subsets of the bridges.
 */
import type { AvatarKind } from '@neko/shared-contracts';
import type { CaptureProvider } from './desktop-capture-provider';

export type TemplateValues = Record<string, string | number | undefined>;
export type DetailEvent<T> = Event & { detail?: T };
export type TutorialControl = HTMLButtonElement | HTMLTextAreaElement | null;
export interface ErrorInfo {
    name?: string;
    message?: string;
}
export interface ErrorFlags extends ErrorInfo {
    textSessionStartCancelled?: boolean;
    voiceConfigSwitchTimedOut?: boolean;
    voiceStartCancelled?: boolean;
    microphoneStartCancelled?: boolean;
    sessionStartCancelled?: boolean;
}

export interface DropFile {
    name: string;
    size: number;
    reason?: string;
}
export type ImageDropFile = DropFile & {
    type: 'image'; dataUrl: string; width?: number; height?: number; animated?: boolean;
};
type ParsedFile = ImageDropFile | (DropFile & {
    type: 'text'; content: string; documentType?: string; truncated?: boolean;
});
export interface DropPayload {
    items?: ParsedFile[];
    rejected?: DropFile[];
    targetType?: 'chat' | 'avatar';
}
export interface HistoryImage { url: string; alt?: string }
interface Attachment extends HistoryImage { id: string }
export interface HistoryDrop {
    text?: string;
    images?: HistoryImage[];
    requestId?: string;
    compactHistoryDragSessionId?: string;
}

export interface AudioMessage {
    requestId: string;
    target: string;
    audio: string;
    sampleRateHz: number;
}
export type ImageImportResult = PromiseFulfilledResult<string> | { status: 'rejected'; reason: unknown };
export interface TranscriptResult { ok: boolean; data: AudioResponse }
export interface AudioResponse {
    ok?: boolean;
    error_code?: string;
    text?: string;
}
interface Sticker { id: string; label: string; description: string }
export interface StickerBatch { requestId?: string; messageId?: string; items: Partial<Sticker>[] }
type SubmitMethod = 'enter' | 'button';
export interface SendOptions {
    source?: string;
    requestId?: string;
    submitMethod?: SubmitMethod;
    skipAvatarInteractionDeferral?: boolean;
    compactHistoryDragSessionId?: string;
    ignoreComposerAttachments?: boolean;
    expectedCharacterName?: string;
    audioMessage?: boolean;
    awaitDeferredSend?: boolean;
    rerouteToVisit?: boolean;
    optimisticMessageId?: string;
    stickerItems?: Sticker[];
    extraImageDataUrls?: string[];
    displayText?: string;
    memoryText?: string;
    rollbackText?: string;
    forceReactOptimisticMessage?: boolean;
    visitLine?: boolean;
    visitId?: string;
    autoCollapseAfterEnterRequested?: boolean;
    preserveInputValue?: boolean;
    countTextForMeowAchievement?: boolean;
}
export type SubmissionResult = boolean | 'visit_reroute' | undefined;
type SendText = (text: string, options?: SendOptions) => Promise<SubmissionResult>;
export interface DeferredSubmission {
    text: string;
    options: SendOptions;
    settle: ((sent: SubmissionResult) => void) | null;
}
export interface SentSubmission { requestId: string; messageId: string; startedSession: boolean }
export type MessageBlock = { type: 'text'; text: string } | { type: 'image'; url: string; alt: string };
export type DeliveryStatus = 'sent' | 'failed';
export interface MessagePatch { blocks: MessageBlock[] }
interface StreamMessage {
    action: 'stream_data';
    data: string;
    request_id: string;
    source?: string;
}
export interface ScreenshotMessage extends StreamMessage {
    input_type: 'user_image' | 'camera' | 'screen' | 'avatar_drop_image';
    input_kind?: 'image_only';
    avatar_position?: AvatarPosition;
}
export interface TextMessage extends StreamMessage {
    input_type: 'text';
    input_kind?: 'sticker';
    sticker_items?: Sticker[];
    memory_text?: string;
    listening_context?: ListeningContext;
    visit_id?: string;
}

// The tool validator accepts both wire spelling and the host's camelCase
// spelling. Only the validated snake_case representation reaches the socket.
export type InteractionInput = Record<string, unknown> & { pointer?: Record<string, unknown> };
export interface InteractionOptions { isStillValid?: () => boolean }
export interface ToolContract {
    readonly actions: Readonly<Record<string, readonly string[] | undefined>>;
    readonly acceptsTouchZone: boolean;
    readonly booleanField: {
        readonly input: 'rewardDrop' | 'easterEgg' | 'specialTriggered';
        readonly output: 'reward_drop' | 'easter_egg' | 'special_triggered';
    } | null;
    readonly roundChoice: boolean;
}
export interface InteractionContract {
    readonly tools: Readonly<Record<string, ToolContract | undefined>>;
    readonly touchZones: readonly string[];
}
export interface InteractionMessage {
    action: 'avatar_interaction';
    interaction_id: string;
    tool_id: string;
    target: 'avatar';
    timestamp: number;
    pointer?: { clientX: number; clientY: number };
    user_gesture?: string;
    avatar_gesture?: string;
    round_result?: 'draw' | 'avatar_win' | 'user_win';
    text_context?: string;
    action_id?: string;
    touch_zone?: string;
    intensity?: string;
    tool_revision?: string;
    image_id?: string;
    change_index?: number;
    reward_drop?: boolean;
    easter_egg?: boolean;
    special_triggered?: boolean;
}
export interface TurnMeta { kind?: string; interaction_id?: string }
export interface TurnDetail { turnId?: string; turn_id?: string; meta?: TurnMeta; will_retry?: boolean }
export type ContinuationTimer = 'resultTimerId' | 'activeTurnTimerId' | 'finalAckTimerId';
export interface ContinuationState extends Record<ContinuationTimer, number> {
    interactionId: string;
    activeTurnId: string;
    phase: 'idle' | 'awaiting_result' | 'active_turn' | 'awaiting_final_ack';
    deferredTextSubmissions: DeferredSubmission[];
    deferredSendHandler: SendText | null;
    drainingDeferredTextSubmissions: boolean;
}

interface AvatarManager {
    _goodbyeClicked?: boolean;
    _isInReturnState?: boolean;
    setEmotion?(emotion: string): boolean;
    getDebugState?(): unknown;
}
interface AvatarAdapter { kind: string; getManager?(): AvatarManager | null }
export type AvatarVisitor = (kind: string, manager: AvatarManager | null, adapter: AvatarAdapter | null) => void;
export type AvatarManagerKey = `${AvatarKind}Manager`;
export interface Reaction { emoji: string; author: string }
export interface Emotion {
    emotion: string;
    confidence: number;
    error?: string;
    reaction?: Reaction | null;
    reaction_pending?: string;
}

interface ListeningContext {
    version: 1;
    request_id: string;
    character_name: string;
    captured_at: number;
    playback_id: string;
    expression: string | null;
    facts: string[];
}

export interface ChatHost {
    setOnComposerSubmit(handler: (detail: { text: string; requestId?: string; submitMethod?: SubmitMethod }) =>
        Promise<SubmissionResult>): void;
    setOnComposerImportImage(handler: () => boolean): void;
    setOnComposerScreenshot(handler: () => boolean | Promise<false | void>): void;
    setOnComposerRemoveAttachment(handler: (id: string) => void): void;
    setOnAvatarInteraction(handler: (payload: InteractionInput) => Promise<boolean>): void;
    setOnCompactHistoryDrop?(handler: (detail: HistoryDrop) => Promise<boolean>): void;
    setOnComposerAudioMessage?(handler: (payload: AudioMessage) => Promise<boolean>): void;
    setAudioMessageTarget?(target: string, options: { keepDraft: boolean; stopCapture: boolean }): boolean | void;
    setHomeTutorialInteractionLocked?(locked: boolean, reason: string): void;
    getState?(): { composerAttachments?: Attachment[] };
    setComposerAttachments?(attachments: Attachment[]): void;
    prepareCompactHistoryDropSubmit?(payload: HistoryDrop): void;
    deactivateAvatarTool?(): void;
    removeMessage?(id: string): void;
    updateMessage?(id: string, patch: { status: DeliveryStatus; blocks?: MessageBlock[] }): void;
}

export type SaveResult =
    | { status: 'saved'; path: string }
    | { status: 'unavailable' | 'failed'; reason: string };
export interface SaveResponse { success?: boolean; path?: string; error?: string; detail?: string }
type AvatarPosition = { width: number; height: number } & (
    | { centerX: number; centerY: number }
    | { left: number; top: number }
);
interface ScreenshotFrame { dataUrl: string; width: number; height: number }
interface BackendScreenshot {
    dataUrl: string | null;
    status: number | null;
    reason: string | null;
}
interface InteractiveScreenshot {
    dataUrl: string | null;
    status: number | null;
    canceled: boolean;
    error: string | null;
}
interface Screenshot {
    dataUrl?: string;
    originalDataUrl?: string;
    avatarPos?: AvatarPosition | null;
    pinned?: boolean;
    pinId?: string | null;
    rememberedWindowUnavailable?: boolean;
    error?: string;
}
export interface CaptureFailure {
    code?: string | null;
    message?: string;
    error?: string;
    reason?: string;
    capability?: string | null;
    retryable?: boolean;
}
interface BridgeCapture extends Screenshot, CaptureFailure {
    success?: boolean;
    canceled?: boolean;
    cancelled?: boolean;
    avatarPosition?: AvatarPosition;
    captureType?: string;
    width?: number;
    height?: number;
}
export type RegionResponse = BridgeCapture | string | null;
export type RegionMethod = 'beginDesktopRegionSelection' | 'captureDesktopRegion'
    | 'captureDesktopRegionAsDataUrl' | 'captureSelectedRegion' | 'startDesktopSelectionCapture';
type CaptureRegion = (options: {
    sourceId: string | null;
    returnDataUrl: boolean;
    includeOriginalDataUrl: boolean;
    translations: Record<string, string>;
}) => Promise<RegionResponse>;
interface DesktopProvider extends CaptureProvider, Partial<Record<RegionMethod, CaptureRegion>> {
    captureSourceWithoutNeko?(id: string | null): Promise<BridgeCapture | null>;
    hideNekoWindows?(): Promise<{ success?: boolean; hiddenIds?: number[] } | null>;
    restoreNekoWindows?(ids: number[]): Promise<void>;
}
export interface RememberedWindow {
    required: boolean;
    allowed: boolean;
    isCurrent?(): boolean;
}

export type SessionOwner = () => void;
type SessionMode = 'audio' | 'text';
type RejectStart = (reason: Error) => void;
export type VoiceOutcome = 'pending' | 'started' | 'cancelled' | 'failed' | 'superseded';
interface StartReceipt {
    accepted: boolean;
    committed: boolean;
    outcome: VoiceOutcome;
    voiceStartEpoch: number | null;
}
export type WaitReason = 'not_in_flight' | 'not_in_flight_event' | 'submit_window_expired'
    | 'turn_end' | 'pipeline_idle' | 'timeout';
type ControlName = 'mic' | 'screen' | 'stop' | 'reset' | 'returnSession' | 'mute';
type ControlState = { disabled?: boolean; active?: boolean; recording?: boolean };
export type ControlPatch = Partial<Record<ControlName, ControlState>>;
export type StopScreenOptions = { forceRelease?: boolean };
interface SessionControl {
    patch(update: ControlPatch, reason: string): void;
    isMicDisabled(): boolean;
    isMicActive(): boolean;
    setMicState(update: ControlState, reason: string): void;
    setResetState(update: ControlState, reason: string): void;
    setReturnSessionState(update: ControlState, reason: string): void;
    registerAction(name: 'stopScreenShare', action: (options?: StopScreenOptions) => void | Promise<void>): void;
    registerAction(name: 'startVoice' | 'startScreenShare' | 'stopVoice' | 'resetSession' | 'returnSession',
        action: () => void | Promise<void>): void;
    syncToDom(): void;
}
interface ButtonState {
    dom: Partial<{
        textSendButton: HTMLButtonElement | null;
        textInputBox: HTMLTextAreaElement | null;
        screenshotButton: HTMLButtonElement | null;
        screenshotsList: HTMLElement | null;
        screenshotThumbnailContainer: HTMLElement | null;
        screenshotCount: HTMLElement | null;
        clearAllScreenshots: HTMLElement | null;
    }>;
    socket: WebSocket | null;
    isRecording: boolean;
    voiceChatActive: boolean;
    voiceStartPending: boolean;
    voiceSessionStartEpoch: number;
    sessionStartedResolver: SessionOwner | null;
    sessionStartedRejecter: RejectStart | null;
    _pendingSessionStartMode: SessionMode | null;
    isTextSessionActive: boolean;
    isSwitchingMode: boolean;
    isSwitchingCatgirl: boolean;
    voiceInputRouteBlocked: boolean;
    _suppressCharacterLeft: boolean;
    proactiveChatEnabled: boolean;
    gameRouteActive: boolean;
    assistantTurnId: string | null;
    assistantTurnCompletedId: string | null;
    assistantTurnSettledId: string | null;
    assistantTurnAwaitingBubble: boolean;
    assistantPendingTurnServerId: string | null;
    assistantSpeechActiveTurnId: string | null;
    activeAudioSpeechGenerationId: string | null;
    pendingTextTurnSubmitAt: number;
    screenshotCounter: number;
    selectedScreenSourceId: string | null;
    screenCaptureStream: MediaStream | null;
    screenCaptureStreamLastUsed: number;
}

export interface ButtonController {
    init(): void;
    normalizeImageBlobForPendingList(blob: Blob): Promise<string>;
    normalizeImageDataUrlForPendingList(dataUrl: string): Promise<string>;
    compressScreenshotDataUrlTo720p(dataUrl: string): Promise<string>;
    normalizePendingAttachmentItem(item: HTMLElement): Promise<string>;
    normalizeAllPendingComposerAttachments(items?: readonly HTMLElement[]): Promise<string[]>;
    addScreenshotToList(dataUrl: string, avatarPosition?: AvatarPosition | null,
        options?: { source?: string; title?: string; alt?: string }): HTMLDivElement;
    removeScreenshotFromList(item: HTMLElement): void;
    updateScreenshotCount(): void;
    resetScreenshotSaveAvailability(): void;
    saveScreenshotToDisk(dataUrl: string): Promise<SaveResult>;
    enqueueCapturedScreenshotResult(result: Screenshot): Promise<boolean>;
    handleProxyScreenshotResult(event: DetailEvent<Screenshot>): void;
    getPendingComposerAttachments(): Attachment[];
    syncPendingComposerAttachments(): void;
    ensureImportImageInput(): HTMLInputElement;
    importImageFilesToPendingList(files: ArrayLike<File>, options?: { logPrefix?: string }):
        Promise<{ succeeded: number; failed: number }>;
    importImageFileToPendingList(file: File): Promise<string>;
    openImageImportPicker(): boolean;
    removePendingAttachmentById(id: string): void;
    normalizeHistoryImageForPendingList(image: HistoryImage | string): Promise<string>;
    addHistoryImageAttachmentToPendingList(image: HistoryImage): Promise<HTMLDivElement>;
    sendCompactHistoryDropPayload(payload: HistoryDrop): Promise<boolean>;
    captureScreenshotDataUrl(): Promise<Screenshot | null>;
    captureScreenshotToPendingList(): Promise<false | void>;

    analyzeEmotion(text: string): Promise<Emotion | null>;
    fetchEmotionReaction(token: string): Promise<Reaction | null>;
    applyEmotion(emotion: string): void;
    avatarInteractionContract: InteractionContract;
    ensureAvatarInteractionTextContinuationLifecycle(): void;
    normalizeAvatarInteractionPayload(payload: InteractionInput): InteractionMessage | null;
    sendAvatarInteractionPayload(payload: InteractionInput, options?: InteractionOptions): Promise<boolean>;
    sendAudioMessagePayload(payload: AudioMessage): Promise<boolean>;
    refreshAudioMessageAvailability(): Promise<void>;
    isAssistantSpeakingForSticker(): boolean;
    sendTextPayload: SendText;
    sendStickerBatchPayload(detail: StickerBatch): Promise<SubmissionResult>;
    finishPairingPrompt(id: string): void;
    markTextSubmissionRefused(id: string): boolean;
    sendAvatarDropPayload(payload: DropPayload): Promise<SubmissionResult>;

    _textSessionStartRejecter?: RejectStart | null;
    _textSessionStartPromise?: Promise<void> | null;
    _importImageInput?: HTMLInputElement;
    _avatarInteractionTextContinuationLifecycleBound?: boolean;
    _audioMessageWatchBound?: boolean;
    _reactChatWindowHostBindingPollId?: number;
    _boundReactChatWindowHost?: ChatHost;
    _captureScreenshotToPendingListBusy?: boolean;
}

export type CaptureType = 'screen' | 'viewport' | null;
// The domain exposes the controller before static/app/app.js calls its init().
// These actions are installed with the controls and their event listeners.
type BoundAction = 'sendTextPayload' | 'sendStickerBatchPayload' | 'sendAvatarDropPayload'
    | 'finishPairingPrompt' | 'markTextSubmissionRefused'
    | 'captureScreenshotDataUrl' | 'captureScreenshotToPendingList';
type RegisteredButtons = Omit<ButtonController, BoundAction> & Partial<Pick<ButtonController, BoundAction>>;

type NativeWindowApi = Pick<Window, 'setTimeout' | 'setInterval' | 'clearTimeout' | 'clearInterval'
    | 'open' | 'location' | 'dispatchEvent' | 'removeEventListener'>;
type LegacyExports = Partial<Pick<ButtonController, 'addScreenshotToList' | 'removeScreenshotFromList'
    | 'updateScreenshotCount' | 'addHistoryImageAttachmentToPendingList' | 'sendCompactHistoryDropPayload'
    | 'analyzeEmotion' | 'fetchEmotionReaction' | 'applyEmotion' | 'sendTextPayload'
    | 'sendStickerBatchPayload' | 'captureScreenshotDataUrl'>>;
interface ButtonEvents {
    'neko-avatar-interaction-ack': DetailEvent<{ interaction_id?: string; interactionId?: string; accepted?: boolean }>;
    'neko-assistant-turn-start': DetailEvent<TurnDetail>;
    'neko-assistant-turn-end': DetailEvent<TurnDetail>;
    'neko:home-tutorial-lock-changed': DetailEvent<{ reason?: string }>;
    'neko:screenshot-result': DetailEvent<Screenshot>;
    storage: StorageEvent;
}

export interface ButtonWindow extends NativeWindowApi, LegacyExports, Partial<Record<AvatarManagerKey, AvatarManager>> {
    addEventListener<K extends keyof ButtonEvents>(name: K, handler: (event: ButtonEvents[K]) => void,
        options?: AddEventListenerOptions): void;
    addEventListener(name: string, handler: EventListener, options?: AddEventListenerOptions): void;

    appButtons?: RegisteredButtons;
    appState: ButtonState;
    appConst: { MAX_SCREENSHOT_WIDTH: number; MAX_SCREENSHOT_HEIGHT: number };
    appUtils: { isMobile(): boolean };
    lanlan_config: { lanlan_name: string; model_type?: string };
    t(key: string, fallbackOrParams?: string | TemplateValues): string;
    translateStatusMessage?(message: object): string;
    showStatusToast(message: string, durationMs: number): void;
    showConfirm(message: string, title: string, options: { danger: boolean }): Promise<boolean>;
    NekoSettingsStore?: { CHANGE_EVENT: string };
    nekoLocalMutationSecurity?: {
        getMutationHeaders(): Promise<Record<string, string>>;
        refreshToken?(): Promise<void>;
    };
    isNekoHomeTutorialInteractionLocked?(): boolean;
    isNekoHomeTutorialProactiveSuppressed?(): boolean;
    isNekoGoodbyeModeActive?(): boolean;
    isNekoVisitVoiceBlocked?(): boolean;
    getNekoVisitVoiceBlockReason(): string;
    nekoTheaterRuntime?: {
        blocksOrdinaryChat?(): boolean;
        blocksOrdinaryVoice?(): boolean;
        isActive(): boolean;
        handleComposerSubmit(text: string): Promise<boolean>;
    };
    nekoVisitChat: {
        isActive(): boolean;
        submitAudioTranscript(detail: { text: string; requestId: string; expectedCharacterName: string }):
            Promise<'sent' | 'empty' | 'refused'>;
    };
    nekoReadonlyLock?: { isLocked(): boolean };
    nekoTerminalControl?: { isReadonly?(): boolean; isHandoverPending?(): boolean };
    nekoDesktopHost?: { chatSurface?: object };
    nekoChatWindow?: { requestAutoCollapseAfterEnter(options: { requestId?: string }): void };
    reactChatWindowHost?: ChatHost;
    __NEKO_IS_ELECTRON_PET__?: boolean;
    __NEKO_MULTI_WINDOW__?: boolean;
    __NEKO_SCREENSHOT_CAPTURE_READY__?: boolean;

    AvatarRuntimeHost?: {
        getActiveKind?(): string | null;
        getAdapter?(kind: string): AvatarAdapter | null;
        forEachAdapter?(callback: (adapter: AvatarAdapter, manager: AvatarManager | null) => void): void;
    };
    LanLan1?: { setEmotion(emotion: string): void };
    NekoAvatarDropParser?: { parseFiles(files: File[]): Promise<{ accepted: ParsedFile[]; rejected: DropFile[] }> };
    nekoListeningContext?: {
        capture(requestId: string): Promise<ListeningContext | null>;
        forMessage(snapshot: ListeningContext | null): ListeningContext | null;
    };
    AssistantTurnPipeline?: { subscribe(handler: () => void): () => void };
    appChat?: {
        isFirstUserInput(): boolean;
        markFirstUserInput(): void;
        appendReactUserMessage(payload: {
            id?: string; time?: string; status?: 'sending'; text: string; imageUrls: string[];
        }): { readonly id: string } | null;
        ensureUserDisplayName?(): Promise<string>;
    };
    _lastSubmittedRequestId?: string;
    _lastSubmittedText?: string;
    lastUserInputTime: number;
    getCurrentTimeString?(): string;
    appendMessage(text: string, role: 'user', isFinal: boolean, options: { skipReactSync: boolean }): void;
    unlockAchievement?(name: string): Promise<void>;
    incrementAchievementCounter?(name: string): void;

    nekoSessionControl?: SessionControl;
    shouldKeepVoiceComposerHidden?(): boolean;
    syncVoiceChatComposerHidden?(hidden: boolean): void;
    syncFloatingMicButtonState(active: boolean): void;
    syncFloatingScreenButtonState(active: boolean): void;
    ensureWebSocketOpen(): Promise<void>;
    sessionTimeoutId: ReturnType<typeof setTimeout> | null;
    makeNekoSessionAbortError?(reason: string): Error & ErrorFlags;
    claimSessionStart(mode: SessionMode, resolve: SessionOwner, reject: RejectStart): SessionOwner;
    releaseSessionStart(owner: SessionOwner | null): boolean;
    sessionStartRequestId(owner: SessionOwner | null): string | null;
    sessionStartIsCurrent(owner: SessionOwner | null): boolean;
    sessionStartSuperseded(owner: SessionOwner | null): boolean;
    supersededByAudioStart(owner: SessionOwner | null): boolean;
    cancelPendingSessionStart?(reason: string): void;
    showCurrentModel(): Promise<void>;
    hideLive2d(): void;
    hasAnyChatModeEnabled(): boolean;
    resetProactiveChatBackoff(): void;
    stopProactiveChatSchedule(): void;
    canProactiveVisionRunDuringSpeech?(): boolean;
    acquireProactiveVisionStream?(): Promise<boolean>;
    startProactiveVisionDuringSpeech(): void;
    stopProactiveVisionDuringSpeech?(): void;

    isMicStarting: boolean;
    isRecording: boolean;
    voiceStartEpochIsCurrent(epoch: number): boolean;
    abortVoiceStartForBlockedRoute?(): void;
    waitForVoiceConfigSwitchReady?(options: { timeoutMs: number; stableMs: number; onWaiting(): void }):
        Promise<{ timedOut: boolean }>;
    offerVoiceStartReceipt?(receipt: StartReceipt): void;
    takeVoiceStartReceipt?(): StartReceipt | null;
    nekoVoiceCaptureReadiness?: { prepareCapture(): Promise<void> };
    showVoicePreparingToast(message: string): void;
    hideVoicePreparingToast(options?: { keepLocalAsrNotice: boolean }): void;
    showReadyToSpeakToast(): void;
    startMicCapture(): Promise<boolean>;
    stopMicCapture?(): Promise<void>;
    stopRecording(options?: { notifyServer: boolean }): void;
    stopSilenceDetection?(): void;
    startSilenceDetection(): void;
    updateMicVolumeStatusNow?(active: boolean): void;
    monitorInputVolume(): void;
    clearAudioQueue(): Promise<void>;

    startScreenSharing?(): Promise<void>;
    stopScreenSharing?(forceRelease: boolean): Promise<void>;
    teardownScreenSharing?(): void;
    nekoScreenshotProxy?: { request(): void };
    getDesktopCaptureProvider?(): DesktopProvider | null;
    captureDesktopSourceWithTimeout(provider: DesktopProvider,
        method: 'captureSourceWithoutNeko' | 'captureSourceAsDataUrl', sourceId: string | null):
        Promise<BridgeCapture | null>;
    maybeClearSourceOnNotFound?(result: CaptureFailure | null, reason: string): boolean;
    acquireOrReuseCachedStream?(options: { allowPrompt: boolean }): Promise<MediaStream | null>;
    captureFrameFromStream(stream: MediaStream, quality: number, fullResolution: boolean):
        Promise<ScreenshotFrame | null>;
    fetchBackendScreenshot(): Promise<BackendScreenshot>;
    fetchBackendInteractiveScreenshot?(): Promise<InteractiveScreenshot>;
    getMobileCameraStream(): Promise<MediaStream>;
    prepareRememberedWindowCapture?(): Promise<RememberedWindow>;
    detectScreenshotCaptureType?(stream: MediaStream | null, sourceId: string | null): CaptureType;
    scheduleScreenCaptureIdleCheck?(): void;
    getAvatarScreenPosition?(type: CaptureType): AvatarPosition | null;
    appCrop?: { cropImage(url: string, options: { recaptureFn(): Promise<string | null> }): Promise<string | null> };
}
