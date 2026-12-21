import type { CaptureProvider, CaptureSource } from './desktop-capture-provider';
import type { NekoIconsApi } from '../foundation/neko-icons-types';

export type MicLeaseOwner = 'none' | 'game' | 'core';
export type VoiceInputState =
    | 'off' | 'local_listen' | 'prewarming' | 'active' | 'draining'
    | 'warm_idle' | 'deep_sleep' | 'backoff' | 'blocked' | 'suspended';
export type RecoveryState = 'idle' | 'recovering' | 'ready' | 'failed' | 'timed_out';
export type RecoveryStatus = 'ASR_RECOVERY_STARTED' | 'ASR_RECOVERY_READY' | 'ASR_RECOVERY_FAILED' | 'ASR_TURN_INCOMPLETE';
export interface RecoveryDetail {
    generation?: number;
    session_epoch?: number;
    lease_generation?: number;
}
export interface AutomaticRecoveryDetail {
    recovery_id: number;
    session_epoch: number;
    lease_generation: number;
    route_generation: number;
    buffering?: boolean;
}
interface AutomaticRecovery extends AutomaticRecoveryDetail {
    state: 'recovering' | 'retired' | 'ready' | 'failed';
    incomplete: boolean;
}

export interface VoiceStartReceipt {
    origin: 'game_voice_control';
    accepted: boolean;
    voiceStartEpoch: number | null;
    captureToken: number | null;
    committed: boolean;
    outcome: string;
}
export interface GameVoiceRoute {
    gameType: string;
    sessionId: string;
    routeInstanceId: string;
}
export interface GameVoiceStopOptions {
    keepActive?: boolean;
    restoreOrdinaryMic?: boolean;
}

// Web Speech's recognition constructor is still vendor-prefixed in some hosts.
interface BrowserRecognition {
    lang: string;
    continuous: boolean;
    interimResults: boolean;
    maxAlternatives: number;
    _gameVoiceRouteSnapshot?: GameVoiceRoute;
    start(): void;
    stop(): void;
    abort(): void;
    onstart(): void;
    onaudiostart(): void;
    onsoundstart(): void;
    onspeechstart(): void;
    onspeechend(): void;
    onsoundend(): void;
    onaudioend(): void;
    onnomatch(event: Event): void;
    onresult(event: Event & { resultIndex: number; results: SpeechRecognitionResultList }): void;
    onerror(event: Event & { error: string; message?: string }): void;
    onend(): void;
}
type RecognitionConstructor = new () => BrowserRecognition;
export type MicrophoneId = string | null;
export type MicrophoneOpenResult =
    | { cancelled: true; stream: null; fallbackFromMicrophoneId: null }
    | { cancelled?: false; stream: MediaStream; fallbackFromMicrophoneId: MicrophoneId };
export interface StopRecordingOptions { normalEnd?: boolean; notifyServer?: boolean }
export interface DeviceEnumeration { devices: MediaDeviceInfo[]; generation: number }
export type VolumeTest =
    | { mode: 'probe'; stream: MediaStream; context: AudioContext; gain: GainNode; analyser: AnalyserNode }
    | { mode: 'live' | 'failed'; gain?: never; analyser?: never };
export type VolumeTestResult =
    | { ok: true; mode: 'live' | 'probe'; fellBack?: boolean }
    | { ok: false; error?: string };
export type VolumeTone = 'clipping' | 'high' | 'low' | 'normal' | 'waiting';
export type VolumeSample =
    | { recording: true; percent: number; tone: VolumeTone }
    | { recording: false; percent: 0; tone: 'idle'; failed?: true; noSession?: true };

type Timer = ReturnType<typeof setTimeout>;
interface CaptureState {
    socket: WebSocket | null;
    sessionEpoch?: number;
    sessionStartedRejecter: ((error: Error) => void) | null;
    sessionStartedResolver: (() => void) | null;
    voiceSessionEpoch?: number;
    voiceSessionStartEpoch: number;
    voiceSettingsPendingUntilEpoch: number | null;
    pendingVoiceRouteIndependentAsr: boolean | null;
    pendingSettingsSyncPromise: Promise<void> | null;
    voiceInputLifecycleState: VoiceInputState;
    voiceInputRecoveryState: RecoveryState;
    voiceInputRecoveryGeneration: number;
    voiceInputRecoverySessionEpoch: number | null;
    voiceInputRecoveryLeaseGeneration: number | null;
    voiceInputRecoveryTimer: Timer | null;
    voiceInputCurrentLeaseGeneration?: number;
    asrAutomaticRecovery: AutomaticRecovery | null;
    voiceInputRouteBlocked: boolean;
    voiceStartPending: boolean;
    voiceChatActive: boolean;
    independentAsrActive: boolean;
    independentAsrProvider: string;
    localAsrPreparingMessage: string | null;
    lastVoiceUserMessage: Pick<HTMLElement, 'textContent' | 'isConnected'> | null;
    lastVoiceUserMessageTime: number;
    userRecentSpeechTime: number;
    isRecording: boolean;
    isMicMuted: boolean;
    isPlaying: boolean;
    isSwitchingMode: boolean;
    focusModeEnabled: boolean;
    proactiveChatEnabled: boolean;
    hasSoundDetected: boolean;
    silenceDetectionTimer: Timer | null;
    micVolumeAnimationId: number | null;
    videoSenderInterval: ReturnType<typeof setInterval> | null;
    micLeaseOwner: MicLeaseOwner;
    selectedMicrophoneId: MicrophoneId;
    microphoneGainDb: number;
    noiseReductionEnabled: boolean;
    stream: MediaStream | null;
    audioContext: AudioContext | null;
    workletNode: AudioWorkletNode | null;
    micGainNode: GainNode | null;
    inputAnalyser: AnalyserNode | null;
    audioPlayerContext: AudioContext | null;
    selectedSpeakerId: string;
    effectiveSpeakerId: string;
    selectedSpeakerAvailable: boolean;
    selectedScreenSourceId: string | null;
    speakerVolume: number;
    speakerMuted: boolean;
    spatialAudioEnabled: boolean;
    gameRouteGameType: string;
    gameRouteCharacterName: string;
    gameRouteSessionId: string;
    gameRouteInstanceId: string;
    gameVoiceSttGameType: string;
    gameVoiceSttSessionId: string;
    gameVoiceSttRecognition: BrowserRecognition | null;
    gameVoiceSttRestartTimer: Timer | null;
    gameVoiceSttUnsupportedNotified: boolean;
    gameVoiceSttGateActive: boolean;
    gameVoiceSttListening: boolean;
    gameVoiceSttCapturing: boolean;
    gameVoiceSttStopping: boolean;
}

interface CaptureEvents {
    'mic-mute-state-changed': { muted: boolean };
    'mic-lease-changed': { owner: MicLeaseOwner };
    'voice-input-socket-open': { socket: WebSocket };
    'voice-input-recovery-ready': RecoveryDetail;
    'voice-input-recovery-failed': RecoveryDetail;
}
export type SessionControlKey = 'mic' | 'mute' | 'screen' | 'stop' | 'reset';
export type SessionUpdates = Partial<Record<SessionControlKey, {
    active?: boolean; recording?: boolean; disabled?: boolean;
}>>;
export type Point = Pick<DOMPointReadOnly, 'x' | 'y'>;
export type MicAction = 'device' | 'speaker-device' | 'screen';
export type OpenPanel = (event?: MouseEvent) => Promise<void>;
export interface MicActionButton extends HTMLButtonElement {
    _nekoMicActionRow?: HTMLDivElement;
    _nekoMicHoverDismissed?: boolean;
    _nekoMicHoverOpenedAt?: number;
}
export interface MicSubwindow extends HTMLDivElement {
    _nekoScreenRenderOk?: boolean;
    _nekoScreenCacheStamp?: string;
    _nekoMicHoverBridgeWired?: boolean;
    _nekoOnExplicitOpen?(): void;
    _nekoIsAwaitingExplicitOpen?(): boolean;
    _nekoMicSubwindowHeaderActions: HTMLDivElement;
    _nekoMicSubwindowBody: HTMLDivElement;
    _popupElement?: HTMLElement;
    _originalMaxHeight?: string;
    _originalOverflowY?: string;
}
export interface MicPopupLayout {
    disconnect(): void;
    setPanel(panel: MicSubwindow | null): void;
}
export interface SpeakerVolume {
    max: number;
    base: number;
    knee: number;
    get(): number;
    preview(volume: number): void;
    commit(volume: number): void;
    isMuted(): boolean;
    setMuted(muted: boolean): void;
}
interface CaptureUI {
    attachScrollHint(element: HTMLElement): void;
    attachMarquee?(label: HTMLElement, target: HTMLElement): void;
    enhanceSlider(slider: HTMLInputElement): void;
    leaveGhost(element: HTMLElement, options: { stripAttributes: string[]; stripClasses: string[] }): void;
    icon(name: string): Node;
    createButton(options: { label: string; variant: string; block: boolean; icon: string }): HTMLButtonElement;
    createVolume(options: {
        source: SpeakerVolume; id: string; valueId: string; ariaLabelKey: string; ariaLabel: string;
    }): {
        slider: HTMLInputElement; button: HTMLButtonElement; value: HTMLElement;
        anchor: number | null; dispose?(): void;
    };
    createCheck(options: {
        checked: boolean; titleKey: string; title: string; hintKey?: string; hint?: string;
        onChange(value: boolean): void;
    }): {
        element: HTMLElement; input: HTMLInputElement; title: HTMLElement; hint: HTMLElement;
        setDisabled(disabled: boolean): void; setChecked(checked: boolean): void;
    };
}
interface CaptureReadiness {
    blocked(): boolean;
    register(recording: boolean): Promise<{ sessionId: string; revision: string; recording: boolean }>;
    stopped(): void;
}

interface CaptureControls {
    selectMicrophone(deviceId: MicrophoneId): Promise<void>;
    saveSelectedMicrophone(deviceId: MicrophoneId): Promise<void>;
    loadSelectedMicrophone(): void;
    saveMicGainSetting(): void;
    saveNoiseReductionSetting(): void;
    loadMicGainSetting(): void;
    formatGainDisplay(db: number): string;
    startSilenceDetection(): void;
    stopSilenceDetection(): void;
    monitorInputVolume(): void;
    startMicCapture(): Promise<boolean>;
    stopMicCapture(options?: StopRecordingOptions): Promise<void>;
    invalidatePendingMicStart(): void;
    offerVoiceStartReceipt(receipt: VoiceStartReceipt | null): void;
    takeVoiceStartReceipt(): VoiceStartReceipt | null;
    micStartTokenOwnsLiveCapture(token: unknown): boolean;
    hostMicrophoneCaptureLive(): boolean;
    hostMicrophoneCaptureReopening(): boolean;
    stopRecording(options?: StopRecordingOptions): void;
    sampleMicVolumeLevel(options?: { liveOnly?: boolean }): VolumeSample;
    startSettingsMicVolumeTest(): Promise<VolumeTestResult>;
    stopSettingsMicVolumeTest(): { ok: boolean };
    startMicVolumeVisualization(): void;
    stopMicVolumeVisualization(): void;
    updateMicVolumeStatusNow(recording: boolean): void;
    startGameVoiceSttGate(): boolean;
    stopGameVoiceSttGate(options?: GameVoiceStopOptions): void;
}

interface AudioCaptureApi extends CaptureControls {
    handleAutomaticRecoveryStatus(code: RecoveryStatus, detail: AutomaticRecoveryDetail | null | undefined): boolean;
    matchesAutomaticRecoveryOperation(detail: AutomaticRecoveryDetail | null | undefined): boolean;
    handleAutomaticRecoveryBlocked(detail: AutomaticRecoveryDetail | null | undefined): boolean;
    resetVoiceInputRecoveryState(): void;
    loadNoiseReductionSetting(): void;
    startAudioWorklet(stream: MediaStream, token: number, selected: MicrophoneId,
        selectionGeneration: number, sampleRate?: number): Promise<boolean>;
    refreshMicLease(): MicLeaseOwner;
    sendVoiceInputControlState(force?: boolean): boolean;
    canUploadOrdinaryMicFrame(): boolean;
    setVoiceInputLifecycleState(state: VoiceInputState): void;
    ensureMicrophonePermission(): Promise<MediaDeviceInfo[]>;
    updateMicListSelection(): void;
}

// A local view of the actual host avoids broad declarations from unrelated shell domains.
interface CaptureHost extends CaptureControls {
    addEventListener<K extends keyof CaptureEvents>(name: K, listener: (event: CustomEvent<CaptureEvents[K]>) => void): void;
    appState: CaptureState;
    appAudioCapture: AudioCaptureApi;
    appConst: {
        MIN_MIC_GAIN_DB: number; MAX_MIC_GAIN_DB: number; DEFAULT_MIC_GAIN_DB: number;
        DEFAULT_SPEAKER_DEVICE_ID: string; MAX_SPEAKER_VOLUME: number;
        DEFAULT_SPEAKER_VOLUME: number; SPEAKER_VOLUME_KNEE_RATIO: number;
    };
    appUtils: { isMobile(): boolean; dbToLinear(gain: number): number };
    appSettings?: {
        saveSettings(options?: { skipServerSync: boolean }): void;
        syncSettingsToServer?(options: { userInitiated: boolean }): Promise<unknown>;
    };
    appWebSocket?: {
        setGameVoiceTranscriptionState?(state: {
            transcription_mode: 'browser_fallback' | 'unavailable'; provider: 'browser'; ready: boolean; reason: string;
        }): void;
    };
    appVolume?: { voice: SpeakerVolume };
    appSpatialAudio?: { getEnabled(): boolean; setEnabled(enabled: boolean): void };
    AssistantTurnPipeline?: { resetForRecordingStop?(): void; reset?(reason: string): void };
    AvatarPopupUI?: {
        positionSidePanel(panel: HTMLElement, anchor: Element, options: { adaptivePlacement: boolean }): void;
        applySidePanelTransform(panel: HTMLElement, transform: string): void;
        positionPopup?(popup: HTMLElement, options: {
            buttonId: string; buttonPrefix: string; triggerPrefix: string; preserveDirection: boolean;
        }): void;
        observePopupLayout?(popup: HTMLElement, update: () => void, options: { anchors: Element[] }): MicPopupLayout;
    };
    NekoUI: CaptureUI;
    NekoIcons?: NekoIconsApi;
    nekoFramePacing?: { requestPacedFrame(callback: () => void): () => void };
    nekoLocalMutationSecurity?: {
        refreshToken?(): Promise<unknown>;
        getMutationHeaders(): Promise<Record<string, string>>;
    };
    nekoMicrophoneInput?: {
        constraints: MediaTrackConstraints;
        liveTrack(stream: MediaStream): MediaStreamTrack | null;
        stop(stream: MediaStream): void;
    };
    nekoSessionControl?: {
        patch?(updates: SessionUpdates, reason: string): void;
        isScreenSharing?(): boolean;
        subscribeScreenSharing?(update: () => void): () => void;
    };
    nekoTheaterRuntime?: { blocksOrdinaryVoice(): boolean };
    nekoVoiceCaptureReadiness?: CaptureReadiness;
    createVoiceCaptureReadiness?(state: CaptureState, stop: () => Promise<void>): CaptureReadiness;
    SpeechRecognition?: RecognitionConstructor;
    webkitSpeechRecognition?: RecognitionConstructor;
    AudioContext: typeof AudioContext;
    webkitAudioContext: typeof AudioContext;
    lanlan_config?: { lanlan_name?: string };
    i18next?: { language?: string };
    t(key: string, parameters?: Record<string, number | string>): string;
    isMicStarting?: boolean;
    isRecording: boolean;
    isInTutorial?: boolean | (() => boolean);
    sessionTimeoutId: Timer | null;
    lastUserInputTime: number;
    _isSwitchingMicDevice?: boolean;
    toggleMicMute(showToast?: boolean): boolean;
    setMicMuted(muted: boolean, showToast?: boolean): void;
    isMicMuted(): boolean;
    setMicrophoneGain(db: number): void;
    getMicrophoneGain(): number;
    abortVoiceStartForBlockedRoute(): void;
    persistVoiceSettingChange(): void;
    markVoiceSettingsPending(activeRouteSnapshot?: boolean): void;
    settleVoiceSettingsPending(): boolean;
    renderFloatingMicList(popup?: HTMLElement | null): Promise<boolean>;
    reconcileSelectedSpeakerDevices?(devices: MediaDeviceInfo[]): Promise<unknown>;
    selectSpeakerDevice?(deviceId: string): Promise<boolean>;
    getDesktopCaptureProvider?(): CaptureProvider | null;
    desktopSourceEnumerationMayPrompt(provider?: CaptureProvider | null): boolean;
    invokeDesktopCaptureWithTimeout?(
        provider: CaptureProvider, method: 'getSources', args: Parameters<NonNullable<CaptureProvider['getSources']>>,
    ): Promise<CaptureSource[]>;
    getSelectedScreenSourceLabel?(): string;
    isScreenSourceTitleMatchEnabled?(): boolean;
    setScreenSourceTitleMatchEnabled?(active: boolean): void;
    refreshScreenSourceOptionNames?(list: Element | null, sources: CaptureSource[]): void;
    renderFloatingScreenSourceList?(list: HTMLElement, options: {
        requireVisible: boolean; deferEnumeration: boolean; retryOnFailure: boolean;
        onDeferredRender(rendered: boolean): void;
    }): Promise<boolean>;
    isScreenSharingStartPending?(): boolean;
    startScreenSharing?(): Promise<unknown>;
    stopScreenSharing?(): Promise<unknown>;
    stopScreening?(): void;
    teardownScreenSharing?(): void;
    syncFloatingScreenButtonState?(active: boolean): void;
    syncFloatingMicButtonState?(active: boolean): void;
    syncVoiceChatComposerHidden?(active: boolean): void;
    ensureAudioPlayerContext?(): Promise<unknown>;
    syncAudioGlobals?(): void;
    refreshCoreApiCapability?(options: { force: boolean }): Promise<unknown>;
    hasAnyChatModeEnabled?(): boolean;
    showStatusToast(message: string, timeout: number, options?: { important: boolean }): void;
    showVoicePreparingToast?(message: string): void;
    hideVoicePreparingToast?(): void;
    isNekoVisitVoiceBlocked?(): boolean;
    isNekoShortcutBlockedByTutorial?(): boolean;
    isNekoHomeTutorialProactiveSuppressed?(): boolean;
    canProactiveVisionRunDuringSpeech?(): boolean;
    acquireProactiveVisionStream?(): Promise<unknown>;
    startProactiveVisionDuringSpeech?(): void;
    stopProactiveVisionDuringSpeech?(): void;
    stopProactiveChatSchedule?(): void;
    resetProactiveChatBackoff?(): void;
    invalidatePendingMusicSearch?(): void;
    removeExternalAsrPreview?(): void;
}
export type CaptureWindow = CaptureHost & Pick<Window,
    'addEventListener' | 'removeEventListener' | 'dispatchEvent' | 'innerHeight' | 'innerWidth'
    | 'isSecureContext' | 'location' | 'nekoActions'
>;
