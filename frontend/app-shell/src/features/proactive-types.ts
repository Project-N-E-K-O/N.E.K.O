import type {
    ContentOffer,
    ContentRecommendations,
    MusicOffer,
    MusicRecommendations,
} from './recommendation-types';

export type Timer = ReturnType<typeof setTimeout>;
export type Interval = ReturnType<typeof setInterval>;
export type VisionSwitch = 'proactiveVisionEnabled' | 'proactiveChatEnabled' | 'proactiveVisionChatEnabled';
export type ProactiveMode = 'vision' | 'window' | 'news' | 'community' | 'video' | 'personal' | 'music' | 'meme';
export type TurnId = string | number;

// These are the mutable fields used by the scheduler. The voice and text paths
// deliberately share a timer, but keep separate backoff and cancellation state.
interface SchedulerState extends Record<VisionSwitch, boolean> {
    proactiveNewsChatEnabled: boolean;
    proactiveCommunityChatEnabled: boolean;
    proactiveVideoChatEnabled: boolean;
    proactivePersonalChatEnabled: boolean;
    proactiveMemeEnabled: boolean;
    proactiveMusicEnabled: boolean;
    proactiveTheaterInviteEnabled: boolean;
    proactiveChatInterval: number;
    proactiveChatTimer: Timer | null;
    proactiveChatBackoffLevel: number;
    proactiveFixedScheduleMode?: boolean;
    proactiveVisionFrameTimer: Interval | null;
    proactiveVisionInterval: number;
    isProactiveChatRunning: boolean;
    _lastProactiveChatScreenTime: number;
    _proactiveSchedulerInitialized?: boolean;
    _proactiveStartupDelayApplied?: boolean;
    _voiceProactiveBackoffResetVersion?: number;
    _voiceProactiveNoResponseCount: number;
    _voiceProactiveLastResult?: string;
    _voiceSessionInitialTimer?: Timer | null;

    socket: WebSocket | null;
    gameRouteActive?: boolean;
    isRecording: boolean;
    isPlaying: boolean;
    isSwitchingCatgirl?: boolean;
    _switchAttemptCounter?: number;
    assistantSpeechActiveTurnId?: TurnId | null;
    assistantTurnId?: TurnId | null;
    assistantTurnCompletedId?: TurnId | null;
    assistantTurnStartedAt?: number;
    userRecentSpeechTime?: number;
    scheduledSources?: ArrayLike<unknown>;
    incomingAudioBlobQueue?: ArrayLike<unknown>;
    audioBufferQueue?: ArrayLike<unknown>;
    selectedScreenSourceId: SourceId;
    screenCaptureStream: MediaStream | null;
    screenCaptureStreamLastUsed: number | null;
    screenCaptureStreamIdleTimer: Timer | null;
    screenRecordingPermissionHintShown?: boolean;
}

export interface IcebreakerDay {
    triggeredAt?: number;
    updatedAt?: number;
    completedAt?: number;
    endedAt?: number;
    completed?: boolean;
}
export interface IcebreakerStore { days?: Record<string, IcebreakerDay | undefined> }

export interface ProactivePeer {
    rank: number;
    expireAt: number;
    suppressed: boolean;
}
export interface InputActivity { lanlan_name: string; timestamp: number }
export interface ElectionMessage extends Partial<InputActivity> {
    id?: string;
    type: 'announce' | 'heartbeat' | 'goodbye' | 'user_input_reset'
        | 'reviewed_input_activity' | 'chat_input_focus_slowdown';
    rank?: number;
    suppressed?: boolean;
    ts?: number;
}

export interface LanguagePayload {
    i18n_language?: string;
    render_language?: string;
}
interface TriggerPayload extends LanguagePayload {
    lanlan_name: string;
    theater_invite_enabled: boolean;
    enabled_modes: ProactiveMode[];
}
export interface VoicePayload extends TriggerPayload {
    voice_mode: true;
    voice_session_active?: boolean;
}
export interface VisionPayload {
    screenshot_data?: string;
    screenshot_allow_desktop_fallback?: boolean;
    avatar_position?: AvatarPosition;
    window_title?: string;
}
export interface TextPayload extends TriggerPayload, VisionPayload {
    is_playing_music: boolean;
    is_music_occupied: boolean;
    current_track: Partial<MusicOffer['track']> | null;
    music_cooldown: boolean;
    base_interval_seconds: number;
}
export type RevocablePayload = VisionPayload & Partial<Pick<TriggerPayload, 'enabled_modes'>>;
export interface PlatformStatus {
    success: boolean;
    data?: Record<string, { has_cookies: boolean; supports_personal_dynamic?: boolean }>;
}
export interface TriggerResult {
    success: boolean;
    action?: string;
    reason_code?: string;
    system_inactive_reason?: string;
    source_mode?: string;
    next_schedule_fixed_mode?: boolean;
    message?: string;
    error?: string;
    turn_id?: string;
    source_links?: Array<{ url?: string; artist?: string; source?: string }>;
    proactive_recommendations?: ContentOffer[];
    music_recommendation?: MusicOffer;
}
export interface WindowTitleResult { success: boolean; window_title?: string }

export type SourceId = string | null;
export type CaptureType = 'screen' | 'viewport' | null;
export type CaptureVia = 'native' | 'stream' | 'backend';
export type StreamInput = 'camera' | 'screen';
interface AvatarPosition { centerX: number; centerY: number; width: number; height: number }
interface Frame { dataUrl: string; width: number; height: number }
interface BackendFrame { dataUrl: string | null; status: number | null; reason?: string | null }
interface DesktopFrame { success?: boolean; dataUrl?: string; error?: unknown }
interface DesktopProvider {
    nativeFrameCapture?: boolean;
    captureSourceAsDataUrl?(sourceId: string): Promise<DesktopFrame | null>;
}
export interface RememberedCapture {
    required: boolean;
    allowed: boolean;
    isCurrent?(): boolean;
}
export interface MaskHint {
    sourceId: SourceId;
    via: CaptureVia | null;
    stream: MediaStream | null;
}
export interface MaskSession { hint: Partial<MaskHint> }
export interface MaskContext extends MaskHint { captureType: CaptureType; jpegQuality: number }
export interface MaskOptions extends MaskHint { session: MaskSession | null }
export interface CaptureScope {
    maskSession: MaskSession | null;
    rememberedCaptureStillCurrent?(): boolean;
}
export interface Screenshot {
    dataUrl: string | null;
    via: CaptureVia | null;
    captureType: CaptureType;
    sourceId?: SourceId;
    stream?: MediaStream;
    declined?: boolean;
    allowDesktopFallback?: boolean;
    avatarPositionPinned?: boolean;
    avatarPosition?: AvatarPosition | null;
}
interface StreamData {
    action: 'stream_data';
    data: string;
    input_type: StreamInput;
    live_share: true;
    avatar_position?: AvatarPosition;
}
interface ScreenApi {
    captureCanvasFrame(video: HTMLVideoElement, jpegQuality?: number, detectBlack?: boolean): Frame | null;
    captureFrameFromStream(stream: MediaStream, jpegQuality: number): Promise<Frame | null>;
    acquireOrReuseCachedStream(options: { allowPrompt: boolean }): Promise<MediaStream | null>;
    fetchBackendScreenshot(): Promise<BackendFrame>;
    scheduleScreenCaptureIdleCheck(): void;
    normalizeNativeCaptureDataUrlForStream(dataUrl: string): Promise<string | null>;
    buildStreamDataMessage(dataUrl: string, input: StreamInput, sourceId: SourceId, captureType: CaptureType): StreamData;
    buildMaskedStreamDataMessage?(dataUrl: string, input: StreamInput, sourceId: SourceId, captureType: CaptureType,
        mask: MaskOptions): Promise<StreamData | null>;
    getStreamCaptureSourceId?(stream: MediaStream): SourceId;
}

export interface Attachment { safeUrl: string; url?: string; title?: string; source?: string }
export interface AttachmentMessage {
    id: string;
    role: 'assistant';
    author: string;
    time: string;
    createdAt?: number;
    turnId?: string;
    avatarLabel?: string;
    avatarUrl?: string;
    status?: 'sent';
    blocks: Array<
        | { type: 'link'; url: string; title?: string; siteName: string }
        | { type: 'image'; url: string; alt: string }
    >;
}
interface AttachmentHost { appendMessage(message: AttachmentMessage): void }
interface AvatarIdentity { name: string; uid: string }
interface ModelManager { _goodbyeClicked?: boolean }

interface PublicScheduler {
    hasAnyChatModeEnabled(): boolean;
    resetProactiveChatBackoff(options?: { _fromIpc?: boolean }): void;
    scheduleProactiveChat(): void;
    stopProactiveChatSchedule(): void;
    isProactiveLeader(): boolean;
    isProactiveChatSuppressed(): boolean;
    startProactiveVisionDuringSpeech(): void;
    stopProactiveVisionDuringSpeech(): void;
    canProactiveVisionRunDuringSpeech(): boolean;
    holdsProactiveVisionStream(): boolean;
    syncProactiveVisionDuringSpeech(): void;
    acquireProactiveVisionAfterUserEnable(): void;
    acquireProactiveVisionStream(): Promise<boolean>;
    releaseProactiveVisionStream(): void;
    captureProactiveChatScreenshot(): Promise<string | null>;
    isWindowsOS(): boolean;
    getAvailablePersonalPlatforms(): Promise<string[]>;
}

export interface ProactiveApi extends PublicScheduler {
    isProactiveVisionEnabledNow(): boolean;
    isVisionConsentHeldNow(): boolean;
    noteProactiveVisionConsent(enabled: boolean): void;
    currentProactiveVisionRevocationSeq(): number;
    discardVisionRevokedSince(payload: RevocablePayload, seq: number): boolean;
    isNewUserIcebreakerPeriodActive(): boolean;
    isHomeTutorialFeatureSuppressed(): boolean;
    receiveReviewedInputActivity(message: ElectionMessage): void;
    isProactiveSuppressedByPeer(): boolean;
    refreshProactiveSuppression(): void;
    onTerminalControlChanged(): void;
    canTriggerProactively(): boolean;
    triggerProactiveChat(): Promise<boolean | undefined>;
    sendOneProactiveVisionFrame(): Promise<void>;
    captureProactiveChatScreenshotWithSource(): Promise<Screenshot>;
    _isAssistantSpeaking(): boolean;
    _isUserRecentlySpeaking(): boolean;
    _dumpSpeakingGateState(): Record<string, unknown>;
    _proactiveTickMissedBySleep(): boolean;
    _getSystemQuietDelay(): number;
    _flushProactiveAttachments(turnId: TurnId): void;
    _appendReactImageBubble(url: string, alt: string, turnId: string | undefined, idPrefix: string, logTag: string, logDetail?: string): boolean;
    _showMemeBubbles(memes: Attachment[], turnId: TurnId): void;
}

interface BrowserServices extends Partial<PublicScheduler>, Partial<Pick<ScreenApi,
    'captureCanvasFrame' | 'fetchBackendScreenshot' | 'scheduleScreenCaptureIdleCheck'>> {
    appState: SchedulerState;
    appProactive?: Partial<ProactiveApi>;
    appScreen: ScreenApi;
    appCaptureMask?: {
        beginMaskSession?(hint: MaskHint): MaskSession;
        maskFrameForModel?(url: string, context: MaskContext, session: MaskSession | null): Promise<string | null>;
    };
    appChatAvatar?: { getCurrentAvatarDataUrl?(): string | null };
    appChatAvatarState?: { getIdentity?(): AvatarIdentity | null; isCurrent?(identity: AvatarIdentity): boolean };
    appSettings?: { sharedSwitchRevokedElsewhere?(key: VisionSwitch): boolean };
    appUtils?: { isMobile?(): boolean };
    NekoSettingsStore?: {
        get?(key: VisionSwitch): unknown;
        subscribe?(listener: (change: { key: string | null; value?: unknown }) => void): () => void;
    };
    NekoNewUserIcebreakerState?: { isPeriodActive?(): boolean };
    NekoHomeTutorialFeatureController?: { isActive?(): boolean };
    universalTutorialManager?: { _tutorialAvatarReloadController?: { isProactiveRuntimeHeld?(): boolean } };
    newUserIcebreaker?: { getActiveSession?(): unknown };
    nekoLocalMutationSecurity?: {
        getMutationHeaders?(): Promise<Record<string, string>>;
        refreshToken?(): Promise<unknown>;
    };
    nekoMusicRecommendations?: MusicRecommendations;
    nekoRecommendations?: ContentRecommendations;
    nekoTerminalControl?: { blocksProactive?(): boolean };
    nekoTheaterRuntime?: { suppressesProactiveChat?(): boolean };
    nekoSessionControl?: { isScreenSharing?(): boolean };
    nekoWindowRole?: { pinnedName?: string };
    reactChatWindowHost?: AttachmentHost;
    __nekoMirrorChatAppend?(host: AttachmentHost, message: AttachmentMessage): void;
    _proactiveAttachmentBuffer?: Record<TurnId, { memes?: Attachment[]; links?: Attachment[] }>;
    realisticGeminiCurrentTurnId?: TurnId;
    lanlan_config?: { lanlan_name?: string };
    _currentCatgirl?: string;
    currentCatgirl?: string;
    lastUserInputTime?: number;
    proactiveVisionEnabled?: boolean;
    live2dManager?: ModelManager;
    vrmManager?: ModelManager;
    mmdManager?: ModelManager;
    pngtuberManager?: { hasReviewedActions?(): boolean; _reviewedIdleSince?: number | null };
    getReviewedPNGTuberActivity?(): { proactiveEnabled: boolean; owner: boolean; inputAt: number; busy: boolean };
    isNekoClickGuideActive?: boolean;
    isNekoHomeTutorialInteractionLocked?(): boolean;
    isNekoHomeTutorialProactiveSuppressed?(): boolean;
    isMusicOccupied?(): boolean;
    isMusicPlaying?(): boolean;
    isMusicPending?(): boolean;
    isRemoteMusicActive?(): boolean;
    isMusicRecommendRateLimited?(): boolean;
    isMusicCooldown?(): boolean;
    getMusicCurrentTrack?(): Partial<MusicOffer['track']> | null;
    getConversationLanguagePreference?(name: string): string;
    getExplicitConversationLanguagePreference?(name: string): string;
    getDesktopCaptureProvider?(): DesktopProvider | null;
    captureDesktopSourceWithTimeout(provider: DesktopProvider, method: 'captureSourceAsDataUrl', sourceId: string): Promise<DesktopFrame | null>;
    prepareRememberedWindowCapture?(): Promise<RememberedCapture>;
    detectScreenshotCaptureType(stream: MediaStream | null, sourceId: SourceId): CaptureType;
    getAvatarScreenPosition?(type: CaptureType): AvatarPosition | null;
    maybeClearSourceOnNotFound?(result: DesktopFrame | null, reason: string): void;
    isScreenSharingStartPending?(): boolean;
    unlockAchievement?(id: string): Promise<unknown>;
    showStatusToast?(message: string, durationMs: number, options?: { kind?: 'success' | 'warn' | 'error' }): void;
    t?(key: string): string;
    addEventListener(type: 'neko:home-tutorial-features-suppressed' | 'neko:click-guide-active' | 'neko:home-tutorial-lock-changed',
        callback: (event: CustomEvent<{ active?: boolean; source?: string; locked?: boolean }>) => void): void;
}

export type ProactiveWindow = BrowserServices & Omit<Window, Exclude<keyof BrowserServices, 'addEventListener'>>;
