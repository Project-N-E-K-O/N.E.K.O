import type { CaptureProvider, CaptureSource } from './desktop-capture-provider';
import type { CaptureMask, MaskHint, MaskSession } from './capture-mask-contract';

export type SourceId = string | null;
export type CaptureType = 'screen' | 'viewport' | null;
export type ValidationResult = 'committed' | 'rejected' | 'superseded';

export interface ScreenSource extends CaptureSource {
    display_id?: string | number;
    thumbnail?: string | { toDataURL(): string };
}

export interface SourceMeta {
    id: string;
    name?: string;
    screenIndex?: number | null;
}

export interface SourceQuery {
    types: Array<'window' | 'screen'>;
    thumbnailSize?: { width: number; height: number };
    thumbnailCache?: boolean;
}

export interface CaptureFallback {
    prompted?: boolean;
    restarting?: boolean;
    restartApproved?: boolean;
    restartToken?: string;
    reason?: string;
}

export interface NativeImage {
    success: boolean;
    dataUrl?: string;
    error?: string;
}

export interface ScreenProvider extends CaptureProvider {
    nativeFrameCapture?: boolean;
    getSources?(options: SourceQuery): Promise<ScreenSource[]>;
    setSelectedSource?(sourceId: SourceId): Promise<unknown> | void;
    captureSourceAsDataUrl?(sourceId: string, options?: CaptureOptions): Promise<NativeImage | null>;
    requestWindowsGraphicsCaptureFallback?(options: {
        name: string; message: string; deferRestartUntilConfirmed: boolean; sourceType: 'window' | 'screen';
    }): Promise<CaptureFallback | null>;
    restartWindowsGraphicsCaptureFallback?(token: string): Promise<CaptureFallback | null>;
}
interface CaptureOptions { maxWidth: number; quality: number }

export interface RememberedSource {
    enabled: boolean;
    hadRememberedTitle: boolean;
    status: 'disabled' | 'matched' | 'ambiguous' | 'missing' | 'untrusted-restored-window'
        | 'adopted-current-window' | 'current-screen' | 'no-preference';
    sourceId: SourceId;
}

export interface RememberedCapture {
    required: boolean;
    allowed: boolean;
    sourceId: SourceId;
    status?: string;
    isCurrent?(): boolean;
    allowsSources?(sources: ScreenSource[]): boolean;
}

interface ScreenState {
    selectedScreenSourceId: SourceId;
    socket: WebSocket | null;
    screenCaptureStream: MediaStream | null;
    screenCaptureStreamLastUsed: number | null;
    screenCaptureStreamIdleTimer: ReturnType<typeof setTimeout> | null;
    screenCaptureAutoPromptFailed: boolean;
    videoSenderInterval: ReturnType<typeof setInterval> | null;
    isRecording: boolean;
    voiceChatActive: boolean;
    videoTrack: MediaStreamTrack | null;
    audioPlayerContext: AudioContext | null;
}

export interface ShareStart {
    cancelled: boolean;
    initialStream: MediaStream | null;
    acquiredStream: MediaStream | null;
    promise: Promise<void> | null;
    settled: Promise<void> | null;
    resolveCancelled: ((replacement?: Promise<void>) => void) | null;
}
export interface ShareStopOptions { notify?: boolean; resumeProactiveVision?: boolean }
export interface AcquireOptions { allowPrompt?: boolean }
export type ControlUpdate = Partial<Record<'screen' | 'mic' | 'mute' | 'stop' | 'reset', {
    disabled?: boolean; active?: boolean;
}>>;

export interface AvatarPosition {
    centerX: number;
    centerY: number;
    width: number;
    height: number;
}
export interface StreamMessage {
    action: 'stream_data';
    data: string;
    input_type: string;
    live_share: true;
    avatar_position?: AvatarPosition;
}
export interface FrameMaskOptions extends MaskHint { session?: MaskSession | null }
interface CanvasFrame { dataUrl: string; width: number; height: number }
interface ScreenshotResult { dataUrl: string | null; status: number | null }
export interface BackendScreenshot {
    success?: boolean;
    canceled?: boolean;
    error?: string;
    reason?: string;
    data?: string;
    size?: number;
}

export interface RenderOptions {
    requireVisible?: boolean;
    deferEnumeration?: boolean;
    retryOnFailure?: boolean;
    onDeferredRender?(success: boolean): void;
}
export interface ScreenPopup extends HTMLElement { _screenSourceRenderToken?: number }
interface ModelSurface {
    _floatingButtons?: {
        screen?: { button?: HTMLElement; imgOff?: HTMLElement; imgOn?: HTMLElement };
        'screen-share-quick'?: { updateState?(active: boolean): void };
    };
    setButtonActive?(id: string, active: boolean): void;
    updateSeparatePopupTriggerIcon?(id: string): void;
}
interface ProjectedSurface<T> extends ModelSurface {
    getCurrentModel?(): T | null;
    currentModel?: T | null;
    camera?: object;
    renderer?: { domElement?: HTMLElement };
    canvas?: HTMLElement;
}
interface Vector {
    x: number; y: number; z: number;
    clone(): Vector;
    project(camera: object): Vector;
}
interface Bounds {
    min: Vector; max: Vector;
    setFromObject(model: object): Bounds;
    getSize(out: Vector): Vector;
    getCenter(out: Vector): Vector;
}

interface ScreenGlobals {
    startScreenSharing(): Promise<void>;
    stopScreenSharing(forceRelease?: boolean): Promise<void>;
    isScreenSharingStartPending(): boolean;
    isManualScreenSharing(): boolean;
    selectScreenSource(sourceId: SourceId, name?: string, displayName?: string, index?: number | null, options?: { force?: boolean }): Promise<void>;
    getScreenSourceDisplayName(source: ScreenSource, index?: number | null): string;
    captureCanvasFrame(video: HTMLVideoElement, quality?: number, detectBlack?: boolean, fullResolution?: boolean): CanvasFrame | null;
    captureFrameFromStream(stream: MediaStream, quality?: number, fullResolution?: boolean): Promise<CanvasFrame | null>;
    prepareRememberedWindowCapture(options?: { readOnly?: boolean }): Promise<RememberedCapture>;
    acquireOrReuseCachedStream(options?: AcquireOptions): Promise<MediaStream | null>;
    fetchBackendScreenshot(): Promise<ScreenshotResult & { reason: string | null }>;
    fetchBackendInteractiveScreenshot(): Promise<ScreenshotResult & { canceled: boolean; error: string | null }>;
    getMobileCameraStream(isStale?: () => boolean): Promise<MediaStream | undefined>;
    startScreenVideoStreaming(stream: MediaStream, inputType: string): void;
    stopScreening(): void;
    teardownScreenSharing(): void;
    scheduleScreenCaptureIdleCheck(): void;
    syncFloatingScreenButtonState(active: boolean): void;
    getAvatarScreenPosition(captureType: CaptureType): AvatarPosition | null;
    detectScreenshotCaptureType(stream?: MediaStream | null, sourceId?: SourceId): CaptureType;
    clearSelectedScreenSource(reason?: string): void;
    maybeClearSourceOnNotFound(result: { error?: string } | null, reason?: string): boolean;
}

export interface ScreenModule extends ScreenGlobals {
    pushSelectedSourceToMain(sourceId: SourceId): void;
    reconcileRememberedWindowSource(sources: ScreenSource[]): RememberedSource;
    normalizeNativeCaptureDataUrlForStream(url: string): Promise<string | null>;
    getStreamCaptureSourceId(stream: MediaStream): SourceId;
    buildStreamDataMessage(data: string, input: string, source?: SourceId, captureType?: CaptureType): StreamMessage;
    beginScreenFrameMaskSession(input: string, hint: MaskHint): MaskSession | null;
    buildMaskedStreamDataMessage(data: string, input: string, source?: SourceId, captureType?: CaptureType, options?: FrameMaskOptions): Promise<StreamMessage | null>;
    getLiveVisionStreamBlockedReason(input: string): string;
    canSendLiveVisionStreamFrame(input: string): boolean;
    stopLiveVisionStreamIfBlocked(input: string): Promise<boolean>;
    startNativeScreenStreaming(provider: ScreenProvider, sourceId: string, input: string): Promise<boolean>;
    cancelPendingScreenSharingStart(startReplacement?: () => Promise<void>): boolean | Promise<void>;
    notifyScreenShareStopped(): void;
    handleScreenCaptureTrackEnded(stream: MediaStream): void;
    updateScreenSourceListSelection(): void;
    isKnownMultiDisplay(): boolean;
}

export interface ScreenHost extends ScreenGlobals {
    appScreen: ScreenModule;
    appState: ScreenState;
    appConst: {
        SCREEN_IDLE_TIMEOUT: number;
        SCREEN_CHECK_INTERVAL: number;
        MAX_SCREENSHOT_WIDTH: number;
        MAX_SCREENSHOT_HEIGHT: number;
        SCREEN_SOURCE_THUMBNAIL_TIMEOUT: number;
    };
    appUtils: { isMobile(): boolean };
    safeT(key: string, fallback: string, values?: object): string;
    t(key: string, values?: object): string;
    getScreenCaptureStreamSourceId(stream: MediaStream): string | undefined;
    getScreenSourceSelectionGeneration(): number;
    isScreenSourceTitleMatchEnabled(): boolean;
    setScreenSourceTitleMatchEnabled(enabled: boolean): void;
    getDesktopCaptureProvider?(): ScreenProvider | null;
    desktopSourceEnumerationMayPrompt(provider: ScreenProvider | null): boolean;
    invokeDesktopCaptureWithTimeout(provider: ScreenProvider, method: 'getSources', args: [SourceQuery], timeout?: number): Promise<ScreenSource[]>;
    captureDesktopSourceWithTimeout(provider: ScreenProvider, method: 'captureSourceAsDataUrl', sourceId: string, options: CaptureOptions, timeout?: number): Promise<NativeImage | null>;
    showCurrentModel?(): Promise<void>;
    nekoSessionControl?: {
        isScreenSharing?(): boolean;
        isStopDisabled?(): boolean;
        isMuteDisabled?(): boolean;
        patch?(updates: ControlUpdate, reason: string): void;
    };
    canProactiveVisionRunDuringSpeech?(): boolean;
    holdsProactiveVisionStream?(): boolean;
    isNekoHomeTutorialProactiveSuppressed?(): boolean;
    appCaptureMask?: Partial<CaptureMask>;
    nekoTerminalControl?: { isReadonly(): boolean };
    nekoLocalMutationSecurity?: {
        getMutationHeaders?(): Promise<Record<string, string>>;
        refreshToken?(): Promise<void>;
    };
    live2dManager?: ModelSurface & { getModelScreenBounds?(): AvatarPosition | null };
    vrmManager?: ProjectedSurface<{ vrm?: { scene?: object } }>;
    mmdManager?: ProjectedSurface<{ mesh?: object }>;
    pngtuberManager?: ModelSurface;
    isNekoGoodbyeModeActive?(): boolean;
    showStatusToast(message: string, duration: number): void;
    ensureAudioPlayerContext?(): Promise<AudioContext>;
    AudioContext: typeof AudioContext;
    webkitAudioContext: typeof AudioContext;
    syncAudioGlobals?(): void;
    getSelectedScreenSourceId(): SourceId;
    unlockAchievement?(key: string): Promise<unknown>;
    stopProactiveVisionDuringSpeech?(): void;
    startProactiveVisionDuringSpeech?(): void;
    switchMicCapture(): Promise<void>;
    startMicCapture?(): Promise<boolean>;
    stopMicCapture?(): Promise<void>;
    switchScreenSharing(): Promise<void>;
    refreshScreenSourceOptionNames(container: HTMLElement, sources: ScreenSource[]): void;
    renderFloatingScreenSourceList(popup?: ScreenPopup | null, options?: RenderOptions): Promise<boolean>;
    NekoUI: { createButton(options: { label: string; variant: string; block: boolean; className: string }): HTMLButtonElement };
    getSelectedScreenSourceLabel(): string;
    electronScreen?: { getAllDisplays?(): Promise<unknown[]> };
    screen: Screen & { isExtended?: boolean };
    THREE?: { Box3: new () => Bounds; Vector3: new (x?: number, y?: number, z?: number) => Vector };
}
