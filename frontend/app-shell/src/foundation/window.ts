/**
 * Only the methods used by the foundation slots belong here. The slots run
 * independently, including on pages without the main chat or desktop host.
 */
import type { ChatSurfaceMode } from '@neko/shared-contracts';
import type { MirrorGlobals, MirrorHost } from './messaging-types';
import type { TerminalGlobals, WindowTable } from './terminal-types';
import type { GameGlobals } from './game-route-types';
import type { WidgetGlobals, Telemetry } from './widget-types';
import type { NekoIconsApi } from './neko-icons-types';

export type TranslationParams = Record<string, unknown> & { defaultValue?: string };
export interface CharacterConfig { lanlan_name: string }
export interface Notice {
    kind?: string;
    title: string;
    message: string;
    version?: string;
}
export interface Survey {
    survey_version?: string;
    questions?: readonly object[];
}
export type PreviewMessage =
    | { type: 'voice_id_updated'; voice_id: string }
    | { type: 'vrm-preview-expression'; expression: string }
    | { type: 'vrm-get-expressions' | 'mmd-get-morphs' }
    | { type: 'mmd-preview-morph'; morph: string };
export interface PersonaOptions { requireConfirm?: boolean }
type StartMode = 'audio' | 'text';
type StartOwner = (mode: StartMode) => void;
type StartNotification = { request_id?: string };
type StorageDecision = { canContinue?: boolean } | null;
type KneeValue = (value: number, base: number, max: number, knee: number) => number;
type Constants = Readonly<{
    DEFAULT_PROACTIVE_CHAT_INTERVAL: number;
    DEFAULT_PROACTIVE_VISION_INTERVAL: number;
    DEFAULT_SPEAKER_DEVICE_ID: string;
    DEFAULT_SPATIAL_AUDIO_ENABLED: boolean;
    [name: string]: number | boolean | string;
}>;
interface PageState {
    dom: { statusElement?: HTMLElement | null; statusToast?: HTMLElement | null };
    socket: WebSocket | null;
    screenCaptureStream: MediaStream | null;
    screenCaptureStreamIdleTimer: ReturnType<typeof setTimeout> | number | null;
    screenCaptureStreamLastUsed: number | null;
    isRecording: boolean;
    voiceChatActive: boolean;
    voiceStartPending: boolean;
    isTextSessionActive: boolean;
    suppressAssistantStreamUntilNextSession: boolean;
    isSwitchingCatgirl: boolean;
    lanlan_name?: string;
    gameRouteActive: boolean;
    gameRouteGameType: string;
    gameRouteInstanceId: string;
    gameRouteSessionId: string;
    gameRouteStateRevision: number;
    gameRouteAppliedQueryGeneration?: number;
    gameRouteQueryGeneration?: number;
    gameRouteQueryGenerationCharacterName?: string;
}
interface SessionGlobals {
    appState: PageState;
    appConst: Constants;
    appUtils: {
        dbToLinear(db: number): number;
        linearToDb(linear: number): number;
        mapRenderQualityToFollowPerf(quality: string): string;
        isMobile(): boolean;
        kneeTrackToValue: KneeValue;
        valueToKneeTrack: KneeValue;
    };
    appAudioCapture?: { resetVoiceInputRecoveryState(): void };
    NekoSettingsStore?: { bindAppState(state: PageState, keys: string[]): void };
    audioPlayerContext: AudioContext | null;
    globalAnalyser: AnalyserNode | null;
    syncAudioGlobals(): void;
    sessionTimeoutId: ReturnType<typeof setTimeout> | number | null;
    isRecording?: boolean;
    isMicStarting: boolean;
    isNekoGoodbyeModeActive(): boolean;
    makeNekoSessionAbortError(reason: string): Error;
    claimSessionStart(mode: StartMode, resolve: StartOwner, reject: (error: Error) => void): StartOwner;
    releaseSessionStart(owner: StartOwner | null): boolean;
    sessionStartRequestId(owner: StartOwner | null): string | null;
    sessionStartNotificationIsRetired(response: StartNotification): boolean;
    sessionStartNotificationAnswersPending(response: StartNotification): boolean;
    sessionStartClaimSeq(): number;
    sessionStartsSince(seq: number): boolean;
    audioStartsSince(seq: number): boolean;
    sessionStartIsCurrent(owner: StartOwner | null): boolean;
    sessionStartSuperseded(owner: StartOwner | null): boolean;
    supersededByAudioStart(owner: StartOwner | null): boolean;
    voiceStartEpochIsCurrent(epoch: number): boolean;
    cancelPendingSessionStart(reason: string): void;
}

interface ChatHost extends MirrorHost {
    getCompactSurfaceBaseRect?(): Pick<DOMRect, 'top' | 'left' | 'width' | 'height'> | null;
    isDesktopHomeCompactSurfaceRoute?(): boolean;
    getChatSurfaceMode(): ChatSurfaceMode;
}
interface FoundationGlobals extends SessionGlobals, GameGlobals, TerminalGlobals, WidgetGlobals, MirrorGlobals {
    __NEKO_DESKTOP_RUNTIME__?: { isLinuxX11?: boolean };
    opener: Window | null;
    CustomEvent: typeof CustomEvent;
    NekoIcons?: NekoIconsApi;
    lanlan_config?: CharacterConfig;
    pageConfigReady?: Promise<unknown>;
    startPageConfigLoad?(): void;
    t(key: string, fallback?: string | TranslationParams): string;
    safeT(key: string, fallback?: string | TranslationParams): string;
    i18next?: { isInitialized: boolean; language?: string };
    appTelemetry?: Telemetry;
    reactChatWindowHost?: ChatHost;
    showSurveyModal(data: Survey): Promise<{ action: string; answers: Record<string, unknown> } | undefined>;
    showProminentNotice(options: Notice): Promise<unknown>;
    showStatusToast: ((message: string, ms?: number, options?: { priority?: number; important?: boolean; kind?: 'success' | 'warn' | 'error'; i18nKey?: string }) => void)
        & { __nekoDomStatusToast?: boolean };
    nekoLocalMutationSecurity?: {
        peekCachedToken?(): string | null;
        getMutationHeaders?(): Promise<Record<string, string>>;
        refreshToken?(): Promise<unknown>;
    };
    appStorageLocation?: { init(): Promise<StorageDecision> };
    waitForStorageLocationStartupBarrier?(): Promise<StorageDecision>;
    __nekoStorageLocationStartupBarrier?: Promise<StorageDecision>;
    __universalTutorialManagerInitialized?: boolean;
    __NEKO_TUTORIAL_STARTUP_SETTLED__?: boolean;
    initUniversalTutorialManager?(): unknown;
    isNekoHomeTutorialPending?: boolean;
    isInTutorial?: boolean;
    universalTutorialManager?: {
        isTutorialRunning?: boolean;
        activeAvatarFloatingGuideRound?: object | null;
        _pendingI18nStart?: boolean;
        _teardownPromise?: Promise<unknown> | null;
    };
    CharacterPersonalityOnboarding?: {
        whenSettled(): Promise<unknown>;
        overlay?: HTMLElement;
        pendingResumeAfterTutorial?: boolean;
    };
    appUi?: { initFloatingButtonListeners(): void; ensureHiddenElements(): void; initFinalUiGuards(): void };
    appButtons?: { init(): void };
    appAutostartPrompt?: { init(): void };
    appAgent?: { setupAgentCheckboxListeners?(): void };
    appSettings?: { initProactiveChatScheduler(): void };
    appWebSocket?: { connectWebSocket(): void };
    Jukebox?: { init(): void };
    MusicPrompt?: { initMusicPromptModule(a: null, b: null): void };
    AssistantTurnPipeline?: { clearPendingMusicCommand(): void };
    invalidatePendingMusicSearch(): void;
    lastUserInputTime: number;
    live2dManager?: { _openSettingsWindows?: WindowTable; _goodbyeClicked?: boolean };
    vrmManager?: {
        _goodbyeClicked?: boolean;
        expression?: { setBaseExpression(name: string): void; getExpressionList(): string[] };
    };
    mmdManager?: {
        _goodbyeClicked?: boolean;
        expression?: {
            _clearEmotionMorphs(): void;
            getMorphNames(): string[];
            setMorphWeight(name: string, weight: number): void;
        };
    };
    _mmdMorphPreviewTimer?: ReturnType<typeof setTimeout>;
    closeAllSettingsWindows(): void;
    __nekoAcquireForceInteractiveLease?(): () => void;
    __nekoForceInteractiveLeaseState?: { count: number; restore: boolean };
    __nekoForceInteractive?: boolean;
    __NEKO_VISIT_PERSONA_STANDALONE__?: boolean;
    buildCenteredPopupFeatures?(width: number, height: number): string;
    openVisitPersonaPreview?(name: string, options?: PersonaOptions): Promise<boolean>;
    closeVisitPersonaPreview?(): void;
    nekoBeforeWindowClose?(): void;
    nekoHost?: { closeWindow?(): Promise<{ ok: boolean }> };
}

type BrowserApi = Pick<Window, 'addEventListener' | 'removeEventListener' | 'dispatchEvent'
    | 'location' | 'document' | 'localStorage' | 'sessionStorage' | 'innerHeight' | 'innerWidth'
    | 'crypto' | 'setTimeout' | 'clearTimeout' | 'setInterval' | 'clearInterval'
    | 'open' | 'close' | 'alert' | 'fetch' | 'focus' | 'navigator' | 'closed'>;

// app-state removes dynamically named setting shims before installing accessors.
// Undeclared keys may be absent and must be narrowed before they can be used.
export type FoundationWindow = BrowserApi & FoundationGlobals & Record<string, unknown>;
