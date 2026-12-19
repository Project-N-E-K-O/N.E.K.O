// The full state is local to a window. Server patches deliberately omit
// rendering, tracking and desktop preferences.
export interface ConversationSettings {
    activityContextPromptEnabled: boolean;
    proactiveChatEnabled: boolean;
    proactiveVisionEnabled: boolean;
    proactiveVisionChatEnabled: boolean;
    proactiveNewsChatEnabled: boolean;
    proactiveCommunityChatEnabled: boolean;
    proactiveVideoChatEnabled: boolean;
    proactivePersonalChatEnabled: boolean;
    proactiveMusicEnabled: boolean;
    proactiveMemeEnabled: boolean;
    proactiveTheaterInviteEnabled: boolean;
    mergeMessagesEnabled: boolean;
    focusModeEnabled: boolean;
    focusCognitionEnabled: boolean;
    autoMemoryRecallEnabled: boolean;
    noiseReductionEnabled: boolean;
    independentAsrEnabled: boolean;
    independentAsrProviderPreference: string;
    voiceInputResourceOptimizationEnabled: boolean;
    avatarReactionBubbleEnabled: boolean;
    avatarBubbleTextEnabled: boolean;
    slopFilterEnabled: boolean;
    captureSelfUiMaskEnabled: boolean;
    visitEnabled: boolean;
    visitVoiceEnabled: boolean;
    proactiveChatInterval: number;
    proactiveVisionInterval: number;
    subtitleEnabled: boolean;
    userLanguage?: string | null;
    textGuardMaxLength: number;
}

interface LocalPreferences {
    renderQuality: string;
    targetFrameRate: number;
    mouseTrackingEnabled: boolean;
    live2dFullscreenTrackingEnabled: boolean;
    humanoidLocalTrackingEnabled: boolean;
    lockedHoverFadeEnabled: boolean;
    forgeDropEffectsEnabled: boolean;
    modelClickShakeEnabled: boolean;
}

export interface WriteToken {
    writeId: number;
    writerId: string;
    confirmedRevision?: number;
}

export interface SettingDecision extends WriteToken {
    // Legacy envelopes can name a changed key without carrying its value.
    value: boolean | undefined;
}

export type KeyWrites = Record<string, WriteToken>;
export type Revisions = Record<string, number>;

export interface SharedWriteMeta extends WriteToken {
    changedKeys: string[];
    hydrated: boolean;
    serverMerged: boolean | null;
    asrAuthoritative: boolean;
    pendingRecovery: boolean;
    knownKeyWrites?: KeyWrites;
    serverKeyRevisions?: Revisions;
    serverAuthoritativeKeys?: string[];
    serverRevision?: number | null;
    asrDecision?: SettingDecision | null;
    optimizationDecision?: SettingDecision | null;
    optimizationDecisionPendingSync?: boolean;
}

// Legacy snapshots may carry only the envelope. Once read, the per-key
// maps are always present, even if the sender did not supply them.
export interface ParsedMeta extends SharedWriteMeta {
    optimizationDecisionPendingSync: boolean;
    hydratedPresent: boolean;
    knownKeyWritesPresent: boolean;
    knownKeyWrites: KeyWrites;
    serverKeyRevisions: Revisions;
    serverAuthoritativeKeys: string[];
    serverRevision: number | null;
}

export type Snapshot = Partial<ConversationSettings & LocalPreferences> & {
    _sharedWriteMeta?: SharedWriteMeta;
    [key: string]: unknown;
};

export interface ServerSnapshot {
    settings?: Snapshot | null;
    telemetryBranch?: string | null;
    decisions?: { independentAsrEnabled?: unknown } | null;
    etag?: string | null;
    revision?: number | null;
    reset?: boolean;
}
export interface SettingsResponse extends ServerSnapshot {
    success: boolean;
    error?: string;
}

export interface SaveOptions {
    skipServerSync?: boolean;
    debounce?: boolean;
    debounceMs?: number;
    pendingRecovery?: boolean;
    serverMerged?: boolean;
    explicitSharedKeys?: string[];
    serverAuthoritativeKeys?: string[];
}
export interface SyncOptions {
    userInitiated?: boolean;
    isRetry?: boolean;
    isPendingFlush?: boolean;
}
interface PersistenceBridge {
    isServerMerged(): boolean;
    isHydrated(): boolean;
    getDirtyKeys(): string[];
    getPendingPersistenceKeys(): string[];
    save(options?: SaveOptions): void;
    scheduleDebouncedSave(options?: SaveOptions): void;
    flushDebouncedSave(): boolean;
    cancelDebouncedSave(): void;
    syncToServer(options?: SyncOptions): Promise<void>;
}

export interface StoreChange {
    key?: string | null;
    external?: boolean;
    ok?: boolean;
}
export interface SettingsStore {
    markHydrated?(hydrated: boolean): void;
    markExplicitDirty?(key: string): void;
    isPending?(key: string): boolean;
    notifyExternalChange?(key: string): void;
    subscribe?(listener: (detail: StoreChange) => void): () => void;
    bindPersistenceBridge?(bridge: PersistenceBridge): void;
    connectCrossWindowBus?(): void;
}

interface SyncMessage {
    kind: 'conversation-snapshot';
    snapshot: Snapshot;
}
export interface SyncEnvelope {
    payload?: SyncMessage;
}
export interface SettingsBus {
    subscribe(topic: 'settings-sync', listener: (envelope: SyncEnvelope) => void): () => void;
    publish?(topic: 'settings-sync', payload: SyncMessage, options: { targetScope: 'others'}): void;
}
export interface SettingsEvent extends Pick<StorageEvent, 'key' | 'newValue'> {
    _fromCrossWindowBus?: boolean;
    _isDeferredReplay?: boolean;
    _deferredReplayKeys?: ReadonlySet<string>;
}

export interface DeferredSnapshot {
    raw: string;
    fromBus: boolean;
    meta: ParsedMeta | null;
}
export interface ReplayGroup extends Pick<DeferredSnapshot, 'raw' | 'fromBus'> {
    keys: Set<string>;
}

export type SubtitlePatch = Pick<Snapshot, 'subtitleEnabled' | 'userLanguage'>;
export interface SubtitleSyncOptions {
    source?: string;
    persist?: boolean;
    saveSettings?: boolean;
    serverAuthoritative?: boolean;
    serverAuthoritativeKeys?: string[];
    syncWriteTokens?: KeyWrites;
}
export interface SubtitleChange {
    source?: string;
    state?: Snapshot;
    changedKeys?: string[];
    keyWriteTokens?: KeyWrites;
}
interface SubtitleShared {
    SETTINGS_EVENT?: string;
    getSettings?(): SubtitlePatch | null;
    getLatestWriteId?(): number;
    isWriteTokenOutranked?(key: string, token: WriteToken | null): boolean;
    seedKnownWriteTokens?(tokens: KeyWrites): void;
    updateSettings?(patch: SubtitlePatch, options: SubtitleSyncOptions): void;
}

interface SettingsState extends ConversationSettings {
    [key: string]: unknown;
    settingsHydrated: boolean;
    independentAsrAuthoritative: boolean;
    independentAsrProviderPreferenceAuthoritative: boolean;
    voiceInputResourceOptimizationAuthoritative: boolean;
    independentAsrActive?: boolean;
    pendingVoiceRouteIndependentAsr?: boolean | null;
    voiceChatActive?: boolean;
    voiceInputLifecycleState?: string;
    voiceSessionStartEpoch: number;
    voiceSettingsPendingUntilEpoch?: number | null;
    renderQuality: string;
    targetFrameRate: number;
    screenCaptureStream?: MediaStream | null;
    screenCaptureStreamIdleTimer?: ReturnType<typeof setTimeout> | number | null;
    screenCaptureStreamLastUsed?: number | null;
    socket?: WebSocket | null;
    _proactiveSchedulerInitialized?: boolean;
}

interface MouseTracking {
    setMouseTrackingEnabled?(enabled: boolean): void;
}
interface CursorFollow {
    setLocalTrackingEnabled?(enabled: boolean): void;
}
interface AudioCaptureSettings {
    loadSelectedMicrophone?(): void;
    loadMicGainSetting?(): void;
    loadNoiseReductionSetting?(): void;
}
interface AudioPlaybackSettings {
    loadSpeakerVolumeSetting?(): void;
    loadSelectedSpeaker?(): void;
}

export interface SettingsApi {
    saveSettings(options?: SaveOptions): void;
    markUserDirtySettingsKeys(keys: string[], options?: { force?: boolean }): void;
    scheduleDebouncedSave(options?: SaveOptions): void;
    flushDebouncedSave(): boolean;
    cancelDebouncedSave(): void;
    connectCrossWindowBus(bus?: SettingsBus): SettingsBus | null;
    visionConsentForBackend(): boolean;
    sharedSwitchRevokedElsewhere(key: string): boolean;
    loadSettings(): void;
    syncSettingsToServer(options?: SyncOptions): Promise<void>;
    refreshFromServer(notice?: { revision?: number }): Promise<boolean>;
    getConversationSettings(): ConversationSettings;
    initProactiveChatScheduler(): void;
    _isUserRegionChina(): boolean;
}

// Only the registry's three requiresGlobals are mandatory. A desktop
// settings window may have no avatar, capture, subtitle or speech runtime.
export interface SettingsRuntimeHost extends Pick<Window, 'addEventListener' | 'dispatchEvent'>,
    Partial<ConversationSettings>, Partial<LocalPreferences>, AudioCaptureSettings, AudioPlaybackSettings {
    [key: string]: unknown;
    AbortController?: typeof AbortController;
    appState: SettingsState;
    appConst: { DEFAULT_PROACTIVE_CHAT_INTERVAL: number; DEFAULT_PROACTIVE_VISION_INTERVAL: number };
    appUtils: { mapRenderQualityToFollowPerf(quality: string): string };
    appSettings?: SettingsApi;
    saveNEKOSettings?: SettingsApi['saveSettings'];
    NekoSettingsStore?: SettingsStore;
    nekoCrossWindowBus?: SettingsBus;
    nekoSubtitleShared?: SubtitleShared;
    subtitleBridge?: {
        setSubtitleEnabled?(enabled: boolean, options: SubtitleSyncOptions): void;
        setUserLanguage?(language: string | null | undefined, options: SubtitleSyncOptions): void;
    };
    appAudioCapture?: AudioCaptureSettings;
    appAudioPlayback?: AudioPlaybackSettings;
    appProactive?: {
        scheduleProactiveChat?(): void;
        noteProactiveVisionConsent?(consent: boolean): void;
    };
    appContextPrompt?: { syncSetting?(): void };
    appWebSocket?: { syncProactiveVisionConsent?(consent: boolean): void };
    nekoSessionControl?: {
        isScreenSharing?(): boolean;
        getState?(): { screenSharing?: boolean; screen?: { active?: boolean } } | null;
    };
    NekoHomeTutorialFeatureController?: { isActive?(): boolean };
    live2dManager?: MouseTracking & { setFullscreenTrackingEnabled?(enabled: boolean): void };
    vrmManager?: MouseTracking & { _cursorFollow?: CursorFollow };
    pngtuberManager?: MouseTracking;
    mmdManager?: { cursorFollow?: CursorFollow };
    cursorFollowPerformanceLevel?: string;
    nekoTargetFrameRateHold?: { userFps: number; heldFps: number };
    nekoTelemetryBranch?: string | null;
    scheduleProactiveChat?(): void;
    isScreenSharingStartPending?(): boolean;
    syncProactiveVisionDuringSpeech?(): void;
    stopProactiveVisionDuringSpeech?(): void;
    stopScreening?(): void;
}
