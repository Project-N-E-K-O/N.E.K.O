import type { Values } from './desktop-contracts';

type MaybePromise<T> = T | Promise<T>;
type Timer = ReturnType<typeof setTimeout>;

interface PageState extends Values {
    independentAsrEnabled?: boolean;
    independentAsrActive?: boolean;
    independentAsrProviderPreference?: 'faster_whisper' | 'auto';
    voiceChatActive?: boolean;
    voiceInputLifecycleState?: string;
    voiceSettingsPendingUntilEpoch?: number | null;
    voiceInputResourceOptimizationEnabled?: boolean;
    coreApiSupportsIndependentAsr?: boolean | null;
    readonly coreApiDisableTts?: boolean | null;
    localAsrAvailable?: boolean | null;
    asrSlotActive?: boolean | null;
    asrSlotProvider?: string;
    asrSlotAvailability?: string;
    spatialAudioEnabled?: boolean;
    noiseReductionEnabled?: boolean;
    microphoneGainDb?: number;
    selectedMicrophoneId?: string;
    selectedSpeakerId?: string;
}

interface SettingsData {
    success?: boolean;
    error?: string;
    enabled?: boolean;
    disableTts?: boolean;
    available?: boolean;
    supportsIndependentAsr?: boolean;
    localAsrAvailable?: boolean;
    asrSlotActive?: boolean;
    asrSlotProvider?: string;
    asrSlotAvailability?: string;
}

interface ApiResult {
    ok: boolean;
    status: number;
    data: SettingsData | null;
}

interface WriteContext {
    seq: number;
    baseValue: unknown;
    isCurrent(): boolean;
    markReconciled(epoch: number): void;
    markTerminal(): void;
    hasDeferredRefresh(): boolean;
    hasAnyDeferredRefresh(): boolean;
}

interface WriteOutcome {
    ok: boolean;
    status?: number;
    terminal?: boolean;
    commit?(): void;
    onCurrentCommit?(): void;
    onTerminal?(): void;
}

interface PendingValue {
    seq: number;
    optimisticValue: unknown;
    baseValue: unknown;
}

interface PendingWrite extends PendingValue {
    addedDirtyKeys: string[];
    reconciledEpoch: number;
    terminal: boolean;
}

// opSeq identifies the local edit, epoch orders external updates, and gen
// rejects completions from an earlier page / desktop provider.
interface DeferredRefresh {
    opSeq: number;
    epoch: number;
    reconcileOnly: boolean;
}

interface DeferredSync extends DeferredRefresh {
    key: string;
    sourceHydrated: boolean;
    value?: unknown;
}

interface Refresh<T> {
    gen: number;
    epoch: number;
    reqSeq: number;
    promise: Promise<T>;
}

interface BackendRefresh extends Refresh<boolean> { seq: number }
interface ScreenshotResult { enabled: boolean; applied: boolean; failed: boolean; reqSeq: number }
interface ScreenshotRefresh extends Refresh<ScreenshotResult> { opSeq: number }
interface ScreenshotRetry {
    attempt?: number;
    isPostSettleReplay?: boolean;
    flushPendingBroadcast?: boolean;
}

interface SyncPacket {
    hydrated: boolean;
    explicitDirtyKeys: string[];
    values: Values;
}

type SyncMessage =
    | (SyncPacket & { kind: 'store-sync' })
    | { kind: 'screenshot-local-save'; noticeId: string; enabled: boolean; ts: number };
interface SyncEnvelope { payload?: SyncMessage }
interface PublishResult {
    ok: boolean;
    reason?: string;
    payload?: SyncPacket;
    transport?: string;
    byteLength?: number;
    ack?: Promise<{ ok?: boolean; reason?: string } | null | undefined>;
}
interface SettingsBus {
    subscribe(topic: 'settings-sync', listener: (envelope: SyncEnvelope) => void): (() => void) | void;
    publish?(topic: 'settings-sync', payload: SyncMessage, options: { targetScope: 'others' }): PublishResult;
}

interface Change {
    key: string | null;
    value?: unknown;
    requested?: unknown;
    ok: boolean;
    external?: boolean;
}
interface Notice extends Values { type: string }
interface SaveOptions {
    explicitSharedKeys?: string[];
    debounce?: boolean;
    debounceMs?: number;
    serverMerged?: boolean;
    skipServerSync?: boolean;
    pendingRecovery?: boolean;
}
interface PersistenceBridge {
    isServerMerged?(): boolean;
    isHydrated?(): boolean;
    getDirtyKeys?(): string[];
    getPendingPersistenceKeys?(): string[];
    save?(options?: SaveOptions): unknown;
    syncToServer?(options?: SaveOptions): Promise<unknown>;
    scheduleDebouncedSave?(options?: SaveOptions): void;
    flushDebouncedSave?(): boolean;
    cancelDebouncedSave?(): void;
}
interface AvatarManager {
    _getMouseTrackingState?(): boolean;
    _onMouseTrackingToggle?(enabled: boolean): void;
    _onQualityChange?(quality: unknown): void;
}

type SettingOutcome = boolean | { ok?: boolean } | void;
interface PageSetting {
    get(): unknown;
    available?(): boolean;
    preview?(value: unknown): void;
    set?(value: unknown, ctx?: WriteContext): MaybePromise<SettingOutcome>;
    settlesLater?: boolean;
    readOnly?: boolean;
}

interface SettingsProvider {
    name: string;
    keys(): string[];
    has(key: string): boolean;
    isAvailable(key: string): boolean;
    settlesLater?(key: string): boolean;
    get(key: string): unknown;
    preview?(key: string, value: unknown): void;
    set(key: string, value: unknown, ctx?: WriteContext): MaybePromise<boolean>;
    read(): MaybePromise<Values>;
    canRun?(action: string): boolean;
    run?(action: string, payload?: unknown): MaybePromise<SettingOutcome>;
}

interface SettingsStore {
    readonly CHANGE_EVENT: string;
    readonly SETTINGS_SYNC_BUS_TOPIC: string;
    readonly WINDOW_SHIM_KEYS: readonly string[];
    readonly provider: string;
    readonly hydrated: boolean;
    readonly pageProvider: SettingsProvider;
    keys(): string[];
    has(key: string): boolean;
    isAvailable(key: string): boolean;
    settlesLater(key: string): boolean;
    get(key: string): unknown;
    getDisplayState(key: string): { value: unknown; pending: boolean; available: boolean };
    isPending(key: string): boolean;
    getPendingKeys(): string[];
    getPendingOp(key: string): PendingValue | null;
    isHydrated(): boolean;
    markHydrated(flag?: boolean): void;
    getExplicitDirtyKeys(): string[];
    markExplicitDirty(key: string): void;
    clearExplicitDirtyKeys(keys?: string[]): void;
    buildSyncPayload(requestedKeys?: string[]): SyncPacket;
    applyExternalSync(packet: SyncPacket): { appliedKeys: string[]; skippedKeys: string[] };
    connectCrossWindowBus(bus?: SettingsBus): SettingsBus | null;
    publishCrossWindowSync(requestedKeys?: string[]): PublishResult;
    refreshScreenshotLocalSave(): Promise<boolean>;
    bindAppState(state: PageState, keys: string[]): boolean;
    bindPersistenceBridge(bridge: PersistenceBridge | null): void;
    getPersistenceBridge(): PersistenceBridge | null;
    requestDebouncedSave(options?: SaveOptions): boolean;
    flushSave(): boolean;
    cancelDebouncedSave(): boolean;
    preview(key: string, value: unknown): void;
    set(key: string, value: unknown): Promise<{ ok: boolean; stale?: boolean }>;
    read(): Promise<Values>;
    subscribe(listener: (change: Change) => void): () => void;
    canRun(action: string): boolean;
    run(action: string, payload?: unknown): Promise<{ ok: boolean }>;
    notifyNotice(notice: Notice): void;
    onNotice(listener: (notice: Notice) => void): () => void;
    notifyExternalChange(key: string | null): void;
    bindManager(manager: AvatarManager | null): void;
    use(next: SettingsProvider | null): void;
}

type ToggleReader = 'isAutoCatEnabled' | 'isGravityCatEnabled' | 'isEnabled' | 'isHidden';
type ToggleWriter = 'setAutoCatEnabled' | 'setGravityCatEnabled' | 'setEnabled' | 'setHidden';
type ToggleModule = Partial<Record<ToggleReader, () => boolean> & Record<ToggleWriter, (value: boolean) => void>>;
type Channel = 'voice' | 'sfx';
type ChannelGetter = 'getSpeakerVolume' | 'getSfxVolume';
type ChannelSetter = 'setSpeakerVolume' | 'setSfxVolume';
interface VolumeChannel {
    max: number;
    get(): number;
    preview(value: number): void;
    commit(value: number): void;
    isMuted(): boolean;
    setMuted(value: boolean): void;
}
type OpacityTarget = 'floatingMenu' | 'chat';
interface Tracking {
    setEnabled?(value: boolean): void;
    setLocalTrackingEnabled?(value: boolean): void;
}
interface AutostartStatus { ok?: boolean; supported?: boolean; enabled?: boolean }
interface PageActions {
    resetProactiveChatBackoff(): void;
    acquireProactiveVisionAfterUserEnable(): void;
    stopProactiveChatSchedule(): void;
    releaseProactiveVisionStream(): void;
    canProactiveVisionRunDuringSpeech(): boolean;
    startProactiveVisionDuringSpeech(): void;
    stopProactiveVisionDuringSpeech(): void;
    isScreenSourceTitleMatchEnabled(): boolean;
    markVoiceSettingsPending(activeRoute?: boolean | null): void;
    getSpeakerVolume(): number;
    getSfxVolume(): number;
}

// Page features mount independently. Read each hook when the setting is
// used so a later host registration or a replaced manager takes effect.
declare const window: Pick<Window, 'addEventListener' | 'dispatchEvent'> & Partial<PageActions> & {
    NekoSettingsStore?: SettingsStore;
    appState?: PageState;
    appConst?: object;
    appSettings?: { saveSettings?(): void };
    lanlan_config?: { model_type?: string; live3d_sub_type?: string };
    isRecording?: boolean;
    saveNEKOSettings?(): void;
    setScreenSourceTitleMatchEnabled?(enabled: boolean): void;
    persistVoiceSettingChange?(): void;
    saveNoiseReductionSetting?(): void;
    refreshCoreApiCapability?(options: { force: boolean }): Promise<unknown>;
    live2dManager?: { setMouseTrackingEnabled?(value: boolean): void; setFullscreenTrackingEnabled?(value: boolean): void };
    NekoPresence?: { apply?: unknown };
    NekoLive2DPresenceMotion?: { create?: unknown };
    NekoEveryday?: { create?: unknown };
    NekoFaceBridge?: { readonly presenceReady?: boolean };
    vrmManager?: { setMouseTrackingEnabled?(value: boolean): void; _cursorFollow?: Tracking };
    mmdManager?: { cursorFollow?: Tracking };
    NekoAvatarClickShake?: { isEnabled?(): boolean };
    nekoAutoGoodbye?: ToggleModule;
    nekoIdleCat1Playground?: ToggleModule & { getYarnMass?(): number; setYarnMass?(value: unknown): void };
    nekoIdleCatAudio?: ToggleModule;
    nekoPowerEntry?: ToggleModule;
    nekoCommunityEntry?: ToggleModule;
    nekoWidgetMode?: {
        isEnabled?(): boolean;
        setEnabled?(enabled: boolean): MaybePromise<boolean | void>;
        isStealthEnabled?(): boolean;
        setStealthEnabled?(enabled: boolean): MaybePromise<boolean | void>;
    };
    appVolume?: Partial<Record<Channel, VolumeChannel>>;
    setSpeakerVolume?(value: number): void;
    setSfxVolume?(value: number): void;
    appSpatialAudio?: { getEnabled?(): boolean; setEnabled?(value: boolean): void };
    setMicrophoneGain?(value: number): void;
    selectMicrophone?(value: unknown): MaybePromise<void>;
    selectSpeakerDevice?(value: unknown): MaybePromise<boolean | void>;
    nekoSubtitleShared?: { getSettings?(): Values; updateSettings?(patch: Values): void };
    subtitleBridge?: { setSubtitleEnabled?(enabled: boolean): void; setUserLanguage?(language: unknown): void };
    nekoTheme?: {
        isDark(): boolean;
        toggle(): void;
        palettes?: { current(): string; set(value: unknown): boolean; list(): unknown[] };
    };
    NekoUiOpacityPreferences?: {
        get?(target: OpacityTarget): number;
        apply?(target: OpacityTarget, value: unknown): void;
        set?(target: OpacityTarget, value: unknown): void;
    };
    nekoVisitSettings?: {
        isReleased?(): boolean;
        onVisitEnabledChanged?(enabled: boolean): void;
        getCrop?(): string;
        setCrop?(value: unknown): void;
    };
    nekoAutostartProvider?: {
        getStatus(): MaybePromise<AutostartStatus>;
        getCachedStatus?(): AutostartStatus | null;
        enable(): MaybePromise<AutostartStatus>;
        disable?(): MaybePromise<AutostartStatus>;
    };
    nekoScreenshotLocalSaveSettings?: { getState?(): { available?: boolean; enabled?: boolean } };
    nekoLocalMutationSecurity?: { getMutationHeaders?(): MaybePromise<Record<string, string>> };
    nekoCrossWindowBus?: SettingsBus;
};

/**
 * 设置的读写层。
 *
 * 设置窗口里每一行「读哪个值、写的时候还要做什么」原来散在各行自己的函数里，桌面壳的设置窗又照着
 * 这些函数在壳里另抄了一份（往这个页面里执行脚本来读写）。这里把它们收到一处：
 *
 *   NekoSettingsStore.get(key)            读当前值（同步）。不认识的键、这台环境里没有的功能，返回 undefined
 *   NekoSettingsStore.set(key, value)     写，并做完这一项该有的副作用。返回 Promise<{ ok }>
 *   NekoSettingsStore.preview(key, value) 拖动途中的预览（音量、不透明度）：只让画面跟着变，不保存
 *   NekoSettingsStore.isAvailable(key)    这一项在这台环境里能不能用（比如没装重力猫猫的页面）
 *   NekoSettingsStore.read()              整份快照。包含要问后端才知道的几项（关闭语音播报、线路支不支持独立识别）
 *   NekoSettingsStore.subscribe(fn)       有值变了就调 fn({ key, value, ok })
 *
 * 界面只认这一层，不直接碰 window 上的全局变量。这样同一份设置界面可以有两种「值从哪来」：
 *   - 她所在的页面里：下面这份「页面里直接读写」（provider 是 page）
 *   - 桌面端的独立设置窗口里：通过壳的接口读写（独立设置窗口的启动脚本调 use() 换进来）
 *
 * 键名和桌面壳 pet-preference-actions.js 的 PET_PREF_KEYS 一致，多出来的是内置设置页有、壳的设置窗没有的几项。
 * 每一项写的时候做的事，照的是页面里原来那一行（旧开关项的点击处理、设置窗口各行的 set）的做法。
 */
export function init(): void {
    'use strict';

    if (typeof window === 'undefined' || window.NekoSettingsStore) return;

    const CHANGE_EVENT = 'neko:settings-changed';
    const PRESENCE_STORAGE_KEY = 'neko.live2d.presence.enabled';
    const SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY = 'nekoScreenshotLocalSaveSync';
    const SETTINGS_SYNC_BUS_TOPIC = 'settings-sync';
    const STORE_SYNC_BUS_KIND = 'store-sync';
    const SCREENSHOT_SYNC_BUS_KIND = 'screenshot-local-save';
    const BACKEND_SYNC_KEYS = new Set(['disableTts', 'memoryAutoReview', 'memoryStrong']);
    const hasOwn = (obj: unknown, key: string) => !!obj && typeof obj === 'object' && Object.prototype.hasOwnProperty.call(obj, key);

    const appState = (): PageState => window.appState || {};
    const bool = (value: unknown, fallback: boolean) => (typeof value === 'boolean' ? value : fallback);
    const num = (value: unknown, fallback: number) => {
        const next = Number(value);
        return Number.isFinite(next) ? next : fallback;
    };
    function has<T extends object, K extends keyof T>(
        owner: T | null | undefined, name: K
    ): owner is T & Required<Pick<T, K>> {
        return !!owner && typeof owner[name] === 'function';
    }
    function call<K extends keyof PageActions>(name: K, ...args: Parameters<PageActions[K]>): unknown {
        const action = window[name];
        return typeof action === 'function' ? Reflect.apply(action, window, args) : undefined;
    }
    const emit = (name: string, detail: object) => window.dispatchEvent(new CustomEvent(name, { detail }));

    // 权威内存状态源：所有设置键（含 31 个旧 window.* 双向 shim 与 appState 共享键）的单一内存槽。
    // canonicalState 仅记录已被显式初始化、加载或写入的键，未写入的键在旧 window.* getter 上保持 undefined，
    // 避免独立设置窗（shellProvider）等裸页误以为页面全局已被写入。
    const WINDOW_SHIM_KEYS = Object.freeze([
        'activityContextPromptEnabled',
        'proactiveChatEnabled',
        'proactiveVisionEnabled',
        'proactiveVisionChatEnabled',
        'proactiveNewsChatEnabled',
        'proactiveCommunityChatEnabled',
        'proactiveVideoChatEnabled',
        'proactivePersonalChatEnabled',
        'proactiveMusicEnabled',
        'proactiveMemeEnabled',
        'proactiveTheaterInviteEnabled',
        'mergeMessagesEnabled',
        'focusModeEnabled',
        'focusCognitionEnabled',
        'autoMemoryRecallEnabled',
        'proactiveChatInterval',
        'proactiveVisionInterval',
        'avatarReactionBubbleEnabled',
        'avatarBubbleTextEnabled',
        'slopFilterEnabled',
        'captureSelfUiMaskEnabled',
        'visitEnabled',
        'visitVoiceEnabled',
        'renderQuality',
        'targetFrameRate',
        'textGuardMaxLength',
        'mouseTrackingEnabled',
        'live2dFullscreenTrackingEnabled',
        'humanoidLocalTrackingEnabled',
        'lockedHoverFadeEnabled',
        'forgeDropEffectsEnabled',
        'modelClickShakeEnabled'
    ]);

    const WINDOW_STATE_SYNC_KEYS = new Set([
        'activityContextPromptEnabled',
        'proactiveChatEnabled',
        'proactiveVisionEnabled',
        'proactiveVisionChatEnabled',
        'proactiveNewsChatEnabled',
        'proactiveCommunityChatEnabled',
        'proactiveVideoChatEnabled',
        'proactivePersonalChatEnabled',
        'proactiveMusicEnabled',
        'proactiveMemeEnabled',
        'proactiveTheaterInviteEnabled',
        'mergeMessagesEnabled',
        'focusModeEnabled',
        'focusCognitionEnabled',
        'autoMemoryRecallEnabled',
        'proactiveChatInterval',
        'proactiveVisionInterval',
        'avatarReactionBubbleEnabled',
        'avatarBubbleTextEnabled',
        'slopFilterEnabled',
        'captureSelfUiMaskEnabled',
        'visitEnabled',
        'visitVoiceEnabled',
        'renderQuality',
        'targetFrameRate',
        'textGuardMaxLength'
    ]);

    const canonicalState: Values = Object.create(null);
    let boundAppState: PageState | null = null;
    const boundAppStateKeys = new Set<string>();

    function readCanonical(key: string): unknown {
        if (hasOwn(canonicalState, key)) return canonicalState[key];
        const S = window.appState;
        if (S && !(S === boundAppState && boundAppStateKeys.has(key)) && hasOwn(S, key)) {
            return S[key];
        }
        return undefined;
    }

    function writeCanonical(key: string, value: unknown, syncAppState: boolean) {
        canonicalState[key] = value;
        if (syncAppState) {
            const S = window.appState;
            if (S && !(S === boundAppState && boundAppStateKeys.has(key))) {
                S[key] = value;
            }
        }
    }

    function installWindowShims() {
        const globals = window as typeof window & Values;
        WINDOW_SHIM_KEYS.forEach((key) => {
            const desc = Object.getOwnPropertyDescriptor(window, key);
            if (desc && desc.configurable === false) return;
            if (hasOwn(window, key)) {
                const existing = globals[key];
                if (existing !== undefined && !hasOwn(canonicalState, key)) {
                    canonicalState[key] = existing;
                }
                try { delete globals[key]; } catch (_) {}
            }
            const syncToAppState = WINDOW_STATE_SYNC_KEYS.has(key);
            Object.defineProperty(window, key, {
                get: () => readCanonical(key),
                set: (value: unknown) => { writeCanonical(key, value, syncToAppState); },
                configurable: true,
                enumerable: true
            });
        });
    }

    const STATE_ONLY_STORE_KEYS = Object.freeze([
        'noiseReductionEnabled',
        'independentAsrEnabled',
        'voiceInputResourceOptimizationEnabled',
        'independentAsrProviderPreference',
        'textGuardMaxLength'
    ]);

    function bindAppState(stateObj: PageState, keys: string[]) {
        if (!stateObj || typeof stateObj !== 'object' || !Array.isArray(keys)) return false;
        if (boundAppState !== stateObj) {
            boundAppState = stateObj;
            boundAppStateKeys.clear();
        }
        keys.forEach((key) => {
            if (typeof key !== 'string' || !key) return;
            const desc = Object.getOwnPropertyDescriptor(stateObj, key);
            if (desc && desc.configurable === false) return;
            if (!hasOwn(canonicalState, key) && hasOwn(stateObj, key)) {
                canonicalState[key] = stateObj[key];
            }
            boundAppStateKeys.add(key);
            Object.defineProperty(stateObj, key, {
                get: () => canonicalState[key],
                set: (value: unknown) => { canonicalState[key] = value; },
                configurable: true,
                enumerable: true
            });
        });
        return true;
    }

    function autoBindExistingAppState() {
        const S = window.appState;
        if (!S || typeof S !== 'object') return;
        const candidateKeys = Array.from(WINDOW_STATE_SYNC_KEYS).concat(STATE_ONLY_STORE_KEYS);
        const existingKeys = candidateKeys.filter((key) => hasOwn(S, key));
        if (window.appConst && existingKeys.indexOf('textGuardMaxLength') === -1) {
            existingKeys.push('textGuardMaxLength');
        }
        if (existingKeys.length > 0) {
            bindAppState(S, existingKeys);
        }
    }

    installWindowShims();
    autoBindExistingAppState();

    // 水合闸门 + 显式脏键集：未水合窗口只广播 explicitDirtyKeys，绝不用启动默认值整包覆盖服务端或他窗。
    let hydrated = false;
    const explicitDirtyKeys = new Set<string>();
    let persistenceBridge: PersistenceBridge | null = null;

    // 每键单调乐观锁：严禁使用裸 pendingKeys: Set，避免快速连点（关→开）时旧 Promise 迟到误回滚第 2 次点击。
    const pendingOps = new Map<string, PendingWrite>();
    const keySeqCounters = new Map<string, number>();
    let providerGeneration = 0;

    function nextOpSeq(key: string) {
        const next = (keySeqCounters.get(key) || 0) + 1;
        keySeqCounters.set(key, next);
        return next;
    }

    function isCurrentOp(key: string, seq: number, gen: number) {
        if (gen !== providerGeneration) return false;
        const current = pendingOps.get(key);
        return !!current && current.seq === seq;
    }

    function markExplicitDirty(key: string) {
        if (typeof key !== 'string' || !key) return;
        explicitDirtyKeys.add(key);
        if (key === 'allowInterrupt') explicitDirtyKeys.add('focusModeEnabled');
        else if (key === 'privacyMode') explicitDirtyKeys.add('proactiveVisionEnabled');
    }

    // 她现在是哪种形象：和 live2d-init.js 的 _getActiveModelType 同一套判断，只是认不出来时给空串（不硬猜成 Live2D）
    function avatarKind() {
        const cfg = window.lanlan_config;
        if (!cfg || typeof cfg !== 'object') return '';
        const type = String(cfg.model_type || '').toLowerCase();
        if (type === 'live3d') {
            const sub = String(cfg.live3d_sub_type || '').toLowerCase();
            return sub === 'vrm' || sub === 'mmd' ? sub : '';
        }
        if (type === 'vrm') return 'vrm';
        return type === 'live2d' ? 'live2d' : '';
    }

    // 仅本机的表现偏好。动画每帧取值，只有启动和其他页面改动时才读存储。
    function readPresenceEnabled() {
        try { return localStorage.getItem(PRESENCE_STORAGE_KEY) !== '0'; }
        catch (_) { return true; }
    }
    let presenceEnabled = readPresenceEnabled();
    // 串门的发布总闸：visit-settings.js 探过后端、明确说开着才算。没加载那个模块的页面一律不可用
    const visitReleased = () => has(window.nekoVisitSettings, 'isReleased') && window.nekoVisitSettings.isReleased() === true;

    // 本地截图保存：远端 / 代理部署保持隐藏（available=false），仅在后端 /api/screenshot/available 确认本机直连后显示
    const screenshotLocalSaveCache = {
        available: false,
        enabled: false,
        hydrated: false,
        refreshSeq: 0
    };
    let emittingScreenshotEvent = false;
    let screenshotLocalSaveBroadcastPending = false;
    let screenshotLocalSaveBroadcastNeedsReconcile = false;
    let screenshotLocalSaveReconcileNotifyPending = false;

    // 统一串行化后端异步写入（screenshotLocalSave / memoryAutoReview / memoryStrong / disableTts）：
    // 1. 同键写入严格按调用顺序串行发送，已被更新请求取代的排队项跳过发 POST，防止服务端乱序落盘；
    // 2. 已在服务端落盘成功的旧请求始终诚实更新 committed cache（即使后续请求已排队），
    //    避免新请求失败后缓存停在连点前的旧值；
    // 3. 遇到网络/超时不确定失败（status === 0）或前置不确定写入后再遇失败，自动重读服务端真值对账。
    const backendWriteTails = new Map<string, Promise<void>>();
    const backendWriteUncertain = new Set<string>();
    const backendReconcileInFlight = new Map<string, BackendRefresh>();
    const backendReconcileRetryTimers = new Map<string, Timer>();
    const backendBroadcastPending = new Set<string>();
    const backendRefreshSeq = new Map<string, number>();
    const backendMinValidRefreshSeq = new Map<string, number>();
    const backendCommittedRefreshSeq = new Map<string, number>();
    let screenshotLocalSaveReconcileRetryTimer: Timer | null = null;
    const BACKEND_RECONCILE_MAX_RETRIES = 2;
    const BACKEND_RECONCILE_RETRY_DELAYS_MS = [1500, 4000];
    const RESYNC_SNAPSHOT_MAX_ROUNDS = 4;
    const RESYNC_SNAPSHOT_MAX_WAIT_MS = 5000;

    function nextBackendRefreshSeq(key: string) {
        const next = (backendRefreshSeq.get(key) || 0) + 1;
        backendRefreshSeq.set(key, next);
        return next;
    }

    function markBackendRefreshInvalidationFloor(key: string, reqSeq: number) {
        const current = backendMinValidRefreshSeq.get(key) || 0;
        if (reqSeq > current) {
            backendMinValidRefreshSeq.set(key, reqSeq);
        }
    }

    function markBackendRefreshCommitted(key: string, reqSeq?: number) {
        const seq = typeof reqSeq === 'number' && reqSeq > 0 ? reqSeq : nextBackendRefreshSeq(key);
        const currentCommitted = backendCommittedRefreshSeq.get(key) || 0;
        if (seq > currentCommitted) {
            backendCommittedRefreshSeq.set(key, seq);
        }
        return seq;
    }

    function isBackendRefreshSeqAcceptable(key: string, reqSeq: number) {
        return reqSeq >= (backendMinValidRefreshSeq.get(key) || 0)
            && reqSeq > (backendCommittedRefreshSeq.get(key) || 0);
    }

    function isReconcileEntryValid(key: string, entry?: BackendRefresh): entry is BackendRefresh {
        if (!entry || !entry.promise) return false;
        if (entry.gen !== providerGeneration) return false;
        if (pendingOps.has(key)) return false;
        if ((keySeqCounters.get(key) || 0) !== entry.seq) return false;
        if ((externalSyncKeyEpochs.get(key) || 0) !== entry.epoch) return false;
        return isBackendRefreshSeqAcceptable(key, entry.reqSeq);
    }

    function clearScreenshotLocalSaveReconcileRetry() {
        if (screenshotLocalSaveReconcileRetryTimer) {
            clearTimeout(screenshotLocalSaveReconcileRetryTimer);
            screenshotLocalSaveReconcileRetryTimer = null;
        }
    }

    function clearBackendReconcileRetry(key?: string) {
        if (key === 'screenshotLocalSave') {
            clearScreenshotLocalSaveReconcileRetry();
            return;
        }
        if (key) {
            const timer = backendReconcileRetryTimers.get(key);
            if (timer) {
                clearTimeout(timer);
                backendReconcileRetryTimers.delete(key);
            }
            return;
        }
        clearScreenshotLocalSaveReconcileRetry();
        backendReconcileRetryTimers.forEach((timer) => {
            if (timer) clearTimeout(timer);
        });
        backendReconcileRetryTimers.clear();
    }

    function enqueueSerializedBackendWrite(
        key: string,
        isCurrent: () => boolean,
        performWrite: () => Promise<WriteOutcome>,
        reconcileFromServer: (current: () => boolean, mark: WriteContext['markReconciled'] | null) => Promise<boolean>,
        onCurrentFail: (() => void) | null,
        opContext?: WriteContext
    ): Promise<boolean> {
        const markReconciled = opContext && typeof opContext.markReconciled === 'function'
            ? opContext.markReconciled
            : null;
        const markTerminal = opContext && typeof opContext.markTerminal === 'function'
            ? opContext.markTerminal
            : null;
        const prevTail = backendWriteTails.get(key) || Promise.resolve();
        const runWrite = () => {
            if (!isCurrent()) return false;
            return Promise.resolve().then(performWrite).then((outcome) => {
                if (outcome && outcome.ok) {
                    backendWriteUncertain.delete(key);
                    if (typeof outcome.commit === 'function') outcome.commit();
                    if (!isCurrent()) return false;
                    if (typeof outcome.onCurrentCommit === 'function') outcome.onCurrentCommit();
                    return true;
                }
                if (outcome && outcome.terminal) {
                    backendWriteUncertain.delete(key);
                    if (markTerminal) markTerminal();
                    if (typeof outcome.onTerminal === 'function') outcome.onTerminal();
                    return false;
                }
                const hadPriorUncertain = backendWriteUncertain.has(key);
                const status = outcome && typeof outcome.status === 'number' ? outcome.status : 0;
                if (status === 0) {
                    backendWriteUncertain.add(key);
                }
                if (!isCurrent()) return false;
                const finishFail = () => {
                    if (isCurrent() && typeof onCurrentFail === 'function') onCurrentFail();
                    return false;
                };
                if ((hadPriorUncertain || status === 0) && typeof reconcileFromServer === 'function') {
                    return Promise.resolve(reconcileFromServer(isCurrent, markReconciled)).then(finishFail, finishFail);
                }
                return finishFail();
            }, () => {
                backendWriteUncertain.add(key);
                if (!isCurrent()) return false;
                const finishFail = () => {
                    if (isCurrent() && typeof onCurrentFail === 'function') onCurrentFail();
                    return false;
                };
                if (typeof reconcileFromServer === 'function') {
                    return Promise.resolve(reconcileFromServer(isCurrent, markReconciled)).then(finishFail, finishFail);
                }
                return finishFail();
            });
        };
        const chained = prevTail.then(runWrite, runWrite);
        backendWriteTails.set(key, chained.then(() => {}, () => {}));
        return chained;
    }

    function reconcileScreenshotLocalSaveFromServer(isCurrent: () => boolean, markReconciled: WriteContext['markReconciled'] | null) {
        const probeStartEpoch = externalSyncEpoch;
        const reqSeq = ++screenshotLocalSaveCache.refreshSeq;
        return getJson('/api/screenshot/available', 5000, {
            credentials: 'same-origin',
            cache: 'no-store'
        }).then((probe) => {
            if (!isCurrent() || screenshotLocalSaveCache.refreshSeq !== reqSeq) {
                return false;
            }
            if (probe.ok && probe.data && typeof probe.data === 'object') {
                const prevEnabled = screenshotLocalSaveCache.enabled;
                const prevAvailable = screenshotLocalSaveCache.available;
                screenshotLocalSaveCache.available = probe.data.available === true;
                screenshotLocalSaveCache.enabled = screenshotLocalSaveCache.available && probe.data.enabled === true;
                screenshotLocalSaveCache.hydrated = true;
                backendWriteUncertain.delete('screenshotLocalSave');
                clearScreenshotLocalSaveReconcileRetry();
                screenshotLocalSaveBroadcastNeedsReconcile = false;
                if (typeof markReconciled === 'function') markReconciled(probeStartEpoch);
                if (screenshotLocalSaveCache.available && (!prevAvailable || screenshotLocalSaveCache.enabled !== prevEnabled)) {
                    screenshotLocalSaveBroadcastPending = true;
                } else if (!screenshotLocalSaveCache.available) {
                    screenshotLocalSaveBroadcastPending = false;
                }
            }
            return false;
        }, () => false);
    }

    function reconcileMemoryConfigFromServer(
        key: string, url: string, isCurrent: () => boolean, markReconciled: WriteContext['markReconciled'] | null
    ) {
        const probeStartEpoch = externalSyncEpoch;
        const keyEpochAtStart = externalSyncKeyEpochs.get(key) || 0;
        const reqSeq = nextBackendRefreshSeq(key);
        return getJson(url).then((probe) => {
            if (!isCurrent()) return false;
            if (probe.ok && probe.data && typeof probe.data.enabled === 'boolean') {
                markBackendRefreshInvalidationFloor(key, reqSeq);
                markBackendRefreshCommitted(key, reqSeq);
                backendCache[key] = probe.data.enabled;
                backendWriteUncertain.delete(key);
                clearBackendReconcileRetry(key);
                if (typeof markReconciled === 'function') markReconciled(probeStartEpoch);
                if ((externalSyncKeyEpochs.get(key) || 0) === keyEpochAtStart) {
                    flushPendingBackendBroadcastIfReady(key, probe.data.enabled);
                }
            }
            return false;
        }, () => false);
    }

    function reconcileDisableTtsFromServer(isCurrent: () => boolean, markReconciled: WriteContext['markReconciled'] | null) {
        const probeStartEpoch = externalSyncEpoch;
        const keyEpochAtStart = externalSyncKeyEpochs.get('disableTts') || 0;
        const reqSeq = nextBackendRefreshSeq('disableTts');
        return getJson('/api/config/core_api').then((probe) => {
            if (!isCurrent()) return false;
            if (probe.ok && probe.data && typeof probe.data.disableTts === 'boolean') {
                markBackendRefreshInvalidationFloor('disableTts', reqSeq);
                markBackendRefreshCommitted('disableTts', reqSeq);
                backendCache.disableTts = probe.data.disableTts;
                backendWriteUncertain.delete('disableTts');
                clearBackendReconcileRetry('disableTts');
                if (typeof markReconciled === 'function') markReconciled(probeStartEpoch);
                if ((externalSyncKeyEpochs.get('disableTts') || 0) === keyEpochAtStart) {
                    flushPendingBackendBroadcastIfReady('disableTts', probe.data.disableTts);
                }
            }
            return false;
        }, () => false);
    }

    function flushPendingBackendBroadcastIfReady(key: string, serverValue: unknown) {
        if (!backendBroadcastPending.delete(key)) return;
        if (typeof serverValue !== 'boolean') return;
        publishCrossWindowBusPayload({
            kind: STORE_SYNC_BUS_KIND,
            hydrated: true,
            explicitDirtyKeys: [key],
            values: { [key]: serverValue }
        });
    }

    function reconcileBackendSyncKeyAfterSettle(
        key: string, genAtStart: number, seqAtStart: number, options?: { attempt?: number; broadcast?: boolean }
    ): Promise<boolean> {
        let url: string;
        let extract: (data: SettingsData | null) => boolean | null;
        if (key === 'disableTts') {
            url = '/api/config/core_api';
            extract = (data) => (data && typeof data.disableTts === 'boolean' ? data.disableTts : null);
        } else if (key === 'memoryAutoReview') {
            url = '/api/memory/review_config';
            extract = (data) => (data && typeof data.enabled === 'boolean' ? data.enabled : null);
        } else if (key === 'memoryStrong') {
            url = '/api/memory/powerful_memory_config';
            extract = (data) => (data && typeof data.enabled === 'boolean' ? data.enabled : null);
        } else {
            return Promise.resolve(false);
        }
        const opts = options && typeof options === 'object' ? options : {};
        const attempt = typeof opts.attempt === 'number' && opts.attempt >= 0 ? opts.attempt : 0;
        if (opts.broadcast === true) {
            backendBroadcastPending.add(key);
        }
        const keyEpochAtStart = externalSyncKeyEpochs.get(key) || 0;
        const existing = backendReconcileInFlight.get(key);
        if (
            attempt === 0
            && existing
            && existing.gen === genAtStart
            && existing.seq === seqAtStart
            && existing.epoch === keyEpochAtStart
            && isReconcileEntryValid(key, existing)
        ) {
            return existing.promise;
        }
        clearBackendReconcileRetry(key);
        backendWriteUncertain.add(key);
        const reqSeq = nextBackendRefreshSeq(key);
        markBackendRefreshInvalidationFloor(key, reqSeq);
        let entry: BackendRefresh;
        const promise = getJson(url).then((probe) => {
            if (
                provider !== pageProvider
                || genAtStart !== providerGeneration
                || pendingOps.has(key)
                || (keySeqCounters.get(key) || 0) !== seqAtStart
                || (externalSyncKeyEpochs.get(key) || 0) !== keyEpochAtStart
                || !isBackendRefreshSeqAcceptable(key, reqSeq)
            ) {
                return false;
            }
            const serverValue = probe.ok ? extract(probe.data) : null;
            if (typeof serverValue !== 'boolean') {
                backendWriteUncertain.add(key);
                if (attempt < BACKEND_RECONCILE_MAX_RETRIES) {
                    const delayMs = BACKEND_RECONCILE_RETRY_DELAYS_MS[attempt] || 4000;
                    const timer = setTimeout(() => {
                        if (backendReconcileRetryTimers.get(key) === timer) {
                            backendReconcileRetryTimers.delete(key);
                        }
                        if (
                            provider !== pageProvider
                            || genAtStart !== providerGeneration
                            || pendingOps.has(key)
                            || (keySeqCounters.get(key) || 0) !== seqAtStart
                            || (externalSyncKeyEpochs.get(key) || 0) !== keyEpochAtStart
                            || !isBackendRefreshSeqAcceptable(key, reqSeq)
                        ) {
                            return;
                        }
                        reconcileBackendSyncKeyAfterSettle(key, genAtStart, seqAtStart, {
                            broadcast: backendBroadcastPending.has(key),
                            attempt: attempt + 1
                        });
                    }, delayMs);
                    if (timer && typeof timer.unref === 'function') {
                        timer.unref();
                    }
                    backendReconcileRetryTimers.set(key, timer);
                }
                return false;
            }
            clearBackendReconcileRetry(key);
            markBackendRefreshCommitted(key, reqSeq);
            backendCache[key] = serverValue;
            backendWriteUncertain.delete(key);
            notify({ key, value: serverValue, ok: true, external: true });
            flushPendingBackendBroadcastIfReady(key, serverValue);
            return true;
        }, () => false).finally(() => {
            if (backendReconcileInFlight.get(key) === entry) {
                backendReconcileInFlight.delete(key);
            }
        });
        entry = {
            gen: genAtStart,
            seq: seqAtStart,
            epoch: keyEpochAtStart,
            reqSeq,
            promise
        };
        backendReconcileInFlight.set(key, entry);
        return promise;
    }

    function readLegacyScreenshotLocalSaveState() {
        const legacy = window.nekoScreenshotLocalSaveSettings;
        if (!has(legacy, 'getState')) return null;
        try {
            const state = legacy.getState();
            return state && typeof state === 'object' ? state : null;
        } catch (_) {
            return null;
        }
    }

    function isScreenshotLocalSaveAvailable() {
        if (screenshotLocalSaveCache.hydrated) {
            return screenshotLocalSaveCache.available === true;
        }
        const legacy = readLegacyScreenshotLocalSaveState();
        return !!(legacy && legacy.available === true);
    }

    function getScreenshotLocalSaveEnabled() {
        if (screenshotLocalSaveCache.hydrated) {
            return screenshotLocalSaveCache.available === true && screenshotLocalSaveCache.enabled === true;
        }
        const legacy = readLegacyScreenshotLocalSaveState();
        return !!(legacy && legacy.available === true && legacy.enabled === true);
    }

    let screenshotLocalSaveNoticeSeq = 0;
    let externalSyncEpoch = 0;
    const externalSyncKeyEpochs = new Map<string, number>();
    let screenshotLocalSaveDeferredRefresh: DeferredRefresh | null = null;
    let screenshotLocalSaveRefreshInFlight: ScreenshotRefresh | null = null;
    const seenScreenshotNoticeIds = new Set<string>();
    const deferredExternalSync = new Map<string, DeferredSync>();
    let boundCrossWindowBus: SettingsBus | null = null;
    let unsubscribeCrossWindowBus: (() => void) | void | null = null;
    let crossWindowBusDomReadyBound = false;

    function rememberScreenshotNoticeId(noticeId: string | null) {
        if (typeof noticeId !== 'string' || !noticeId) return true;
        if (seenScreenshotNoticeIds.has(noticeId)) return false;
        seenScreenshotNoticeIds.add(noticeId);
        if (seenScreenshotNoticeIds.size > 64) {
            const oldest = seenScreenshotNoticeIds.values().next().value;
            if (oldest !== undefined) seenScreenshotNoticeIds.delete(oldest);
        }
        return true;
    }

    function emitScreenshotLocalSaveChanged(enabled: boolean) {
        const normalized = enabled === true;
        const ts = Date.now();
        screenshotLocalSaveNoticeSeq += 1;
        const noticeId = `${ts}-${screenshotLocalSaveNoticeSeq}-${Math.random().toString(36).slice(2, 8)}`;
        rememberScreenshotNoticeId(noticeId);
        emittingScreenshotEvent = true;
        try {
            emit('neko-screenshot-local-save-changed', { enabled: normalized });
        } finally {
            emittingScreenshotEvent = false;
        }
        try {
            if (typeof localStorage !== 'undefined' && localStorage && typeof localStorage.setItem === 'function') {
                localStorage.setItem(
                    SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY,
                    JSON.stringify({ enabled: normalized, ts, noticeId })
                );
            }
        } catch (_) {}
        publishCrossWindowBusPayload({
            kind: SCREENSHOT_SYNC_BUS_KIND,
            enabled: normalized,
            ts,
            noticeId
        });
    }

    function isScreenshotRefreshEntryValid(entry: ScreenshotRefresh | null): entry is ScreenshotRefresh {
        return !!(
            entry
            && !pendingOps.has('screenshotLocalSave')
            && entry.gen === providerGeneration
            && entry.opSeq === (keySeqCounters.get('screenshotLocalSave') || 0)
            && entry.epoch === (externalSyncKeyEpochs.get('screenshotLocalSave') || 0)
            && entry.reqSeq === screenshotLocalSaveCache.refreshSeq
        );
    }

    function refreshScreenshotLocalSaveInternal(): Promise<ScreenshotResult> {
        const opSeqAtStart = keySeqCounters.get('screenshotLocalSave') || 0;
        const genAtStart = providerGeneration;
        const epochAtStart = externalSyncKeyEpochs.get('screenshotLocalSave') || 0;
        if (
            isScreenshotRefreshEntryValid(screenshotLocalSaveRefreshInFlight)
            && screenshotLocalSaveRefreshInFlight.opSeq === opSeqAtStart
            && screenshotLocalSaveRefreshInFlight.gen === genAtStart
            && screenshotLocalSaveRefreshInFlight.epoch === epochAtStart
        ) {
            return screenshotLocalSaveRefreshInFlight.promise;
        }
        const reqSeq = ++screenshotLocalSaveCache.refreshSeq;
        let entry: ScreenshotRefresh;
        const promise = getJson('/api/screenshot/available', 5000, {
            credentials: 'same-origin',
            cache: 'no-store'
        }).then((result) => {
            if (!result.ok || !result.data || typeof result.data !== 'object') {
                return { enabled: getScreenshotLocalSaveEnabled(), applied: false, failed: true, reqSeq };
            }
            if (
                pendingOps.has('screenshotLocalSave')
                || (keySeqCounters.get('screenshotLocalSave') || 0) !== opSeqAtStart
                || genAtStart !== providerGeneration
                || (externalSyncKeyEpochs.get('screenshotLocalSave') || 0) !== epochAtStart
                || screenshotLocalSaveCache.refreshSeq !== reqSeq
            ) {
                return { enabled: getScreenshotLocalSaveEnabled(), applied: false, failed: false, reqSeq };
            }
            const prevHydrated = screenshotLocalSaveCache.hydrated;
            const prevAvailable = screenshotLocalSaveCache.available;
            const prevEnabled = screenshotLocalSaveCache.enabled;
            const hadPendingLocalNotify = screenshotLocalSaveReconcileNotifyPending
                || screenshotLocalSaveReconcileRetryTimer !== null
                || backendWriteUncertain.has('screenshotLocalSave');
            clearScreenshotLocalSaveReconcileRetry();
            screenshotLocalSaveCache.available = result.data.available === true;
            screenshotLocalSaveCache.enabled = screenshotLocalSaveCache.available && result.data.enabled === true;
            screenshotLocalSaveCache.hydrated = true;
            screenshotLocalSaveBroadcastNeedsReconcile = false;
            screenshotLocalSaveReconcileNotifyPending = false;
            backendWriteUncertain.delete('screenshotLocalSave');
            const stateChanged = prevHydrated && (
                prevAvailable !== screenshotLocalSaveCache.available
                || prevEnabled !== screenshotLocalSaveCache.enabled
            );
            if (provider === pageProvider && (hadPendingLocalNotify || stateChanged)) {
                notify({
                    key: 'screenshotLocalSave',
                    value: getDisplayValue('screenshotLocalSave'),
                    ok: true,
                    external: true
                });
            }
            return { enabled: screenshotLocalSaveCache.enabled, applied: true, failed: false, reqSeq };
        }, () => ({ enabled: getScreenshotLocalSaveEnabled(), applied: false, failed: true, reqSeq })).finally(() => {
            if (screenshotLocalSaveRefreshInFlight === entry) {
                screenshotLocalSaveRefreshInFlight = null;
            }
        });
        entry = {
            opSeq: opSeqAtStart,
            gen: genAtStart,
            epoch: epochAtStart,
            reqSeq,
            promise
        };
        screenshotLocalSaveRefreshInFlight = entry;
        return promise;
    }

    function flushPendingScreenshotBroadcastIfReady(
        res: ScreenshotResult, genAtStart: number, seqAtStart: number, epochAtStart: number
    ) {
        if (
            !res
            || res.applied !== true
            || provider !== pageProvider
            || genAtStart !== providerGeneration
            || pendingOps.has('screenshotLocalSave')
            || (keySeqCounters.get('screenshotLocalSave') || 0) !== seqAtStart
            || (externalSyncKeyEpochs.get('screenshotLocalSave') || 0) !== epochAtStart
        ) {
            return false;
        }
        if (screenshotLocalSaveBroadcastPending) {
            screenshotLocalSaveBroadcastPending = false;
            if (screenshotLocalSaveCache.available) {
                emitScreenshotLocalSaveChanged(screenshotLocalSaveCache.enabled);
            }
        }
        return true;
    }

    function refreshScreenshotLocalSave() {
        const genAtStart = providerGeneration;
        const seqAtStart = keySeqCounters.get('screenshotLocalSave') || 0;
        const epochAtStart = externalSyncKeyEpochs.get('screenshotLocalSave') || 0;
        return refreshScreenshotLocalSaveInternal().then((res) => {
            flushPendingScreenshotBroadcastIfReady(res, genAtStart, seqAtStart, epochAtStart);
            return res.enabled;
        });
    }

    // 存盘。页面还没准备好（没有 saveNEKOSettings）时，写入只改了内存，不能报成功
    function save() {
        if (typeof window.saveNEKOSettings !== 'function') return false;
        window.saveNEKOSettings();
        return true;
    }

    function requestDebouncedSave(options?: SaveOptions) {
        if (persistenceBridge && typeof persistenceBridge.scheduleDebouncedSave === 'function') {
            persistenceBridge.scheduleDebouncedSave(options);
            return true;
        }
        return save();
    }

    function flushSave() {
        if (persistenceBridge && typeof persistenceBridge.flushDebouncedSave === 'function') {
            return persistenceBridge.flushDebouncedSave();
        }
        return false;
    }

    function cancelDebouncedSave() {
        if (persistenceBridge && typeof persistenceBridge.cancelDebouncedSave === 'function') {
            persistenceBridge.cancelDebouncedSave();
            return true;
        }
        return false;
    }

    // 设置窗口打开时把当前形象的管理器交进来：画质、跟踪鼠标这两项要通知它。没交（独立窗口里）就只发事件
    let boundManager: AvatarManager | null = null;

    // 一个布尔值统一落在 canonicalState 并通过 window.* / appState 双向同步、改完存盘的那一类
    function flag(name: string, defaultOn: boolean, afterSet?: (enabled: boolean) => void): PageSetting {
        return {
            get: () => bool(readCanonical(name), defaultOn ? appState()[name] !== false : appState()[name] === true),
            set: (value) => {
                const next = value === true;
                writeCanonical(name, next, true);
                const saved = save();
                if (typeof afterSet === 'function') afterSet(next);
                return saved;
            }
        };
    }

    // 她可以聊的话题：开着的那一项刚打开时，重排一次搭话的计时
    function chatMode(name: string, defaultOn: boolean): PageSetting {
        return flag(name, defaultOn, (next) => {
            if (next && readCanonical('proactiveChatEnabled')) call('resetProactiveChatBackoff');
        });
    }

    function interval(name: string, fallback: number, afterSet?: (value: number) => void): PageSetting {
        return {
            get: () => num(readCanonical(name), num(appState()[name], fallback)),
            set: (value) => {
                const next = Number(value);
                if (!Number.isFinite(next)) return false;
                writeCanonical(name, next, true);
                const saved = requestDebouncedSave({ explicitSharedKeys: [name] });
                if (typeof afterSet === 'function') afterSet(next);
                return saved;
            }
        };
    }

    // 由别的模块自己保管的开关（独立的本地存储，不走对话设置的保存）
    function moduleFlag(
        owner: () => ToggleModule | undefined, getter: ToggleReader, setter: ToggleWriter, fallback: boolean
    ): PageSetting {
        return {
            available: () => has(owner(), setter),
            get: () => {
                const feature = owner();
                return has(feature, getter) ? feature[getter]() === true : fallback;
            },
            set: (value) => {
                const feature = owner();
                if (!has(feature, setter)) return false;
                feature[setter](value === true);
                return true;
            }
        };
    }

    // 两条音量（她的声音、系统音效），读写口在播放模块
    const channel = (name: Channel) => (window.appVolume && window.appVolume[name]) || null;
    function volume(name: Channel, fallbackGetter: ChannelGetter, fallbackSetter: ChannelSetter, fallbackMax: number): PageSetting {
        const limit = () => { const c = channel(name); return c ? c.max : fallbackMax; };
        const clamp = (value: unknown) => Math.max(0, Math.min(limit(), Number(value)));
        return {
            available: () => !!channel(name) || typeof window[fallbackSetter] === 'function',
            get: () => { const c = channel(name); return c ? c.get() : num(call(fallbackGetter), 100); },
            preview: (value) => { const c = channel(name); if (c && Number.isFinite(Number(value))) c.preview(clamp(value)); },
            set: (value) => {
                if (!Number.isFinite(Number(value))) return false;
                const c = channel(name);
                if (c) { c.commit(clamp(value)); return true; }
                if (typeof window[fallbackSetter] !== 'function') return false;
                window[fallbackSetter](clamp(value));
                return true;
            }
        };
    }
    function muted(name: Channel): PageSetting {
        return {
            available: () => !!channel(name),
            get: () => { const c = channel(name); return c ? c.isMuted() === true : false; },
            set: (value) => { const c = channel(name); if (!c) return false; c.setMuted(value === true); return true; }
        };
    }

    const subtitle = () => window.nekoSubtitleShared;
    const subtitleSettings = (): Values => {
        const api = subtitle();
        return has(api, 'getSettings') ? (api.getSettings() || {}) : {};
    };
    function subtitleLook(key: string, read: (values: Values) => unknown, normalize: (value: unknown) => unknown): PageSetting {
        return {
            available: () => has(subtitle(), 'updateSettings'),
            get: () => read(subtitleSettings()),
            set: (value) => {
                const api = subtitle();
                if (!has(api, 'updateSettings')) return false;
                const patch: Values = {};
                patch[key] = normalize(value);
                api.updateSettings(patch);
                return true;
            }
        };
    }

    const widget = () => window.nekoWidgetMode;
    // 配色的登记表（static/theme-manager.js）。老页面、没加载那个脚本的页面上没有
    const palettes = () => {
        const theme = window.nekoTheme;
        return theme && theme.palettes && typeof theme.palettes.current === 'function' ? theme.palettes : null;
    };
    // 开机自启：桌面壳给页面留了一个口（window.nekoAutostart，经 app-autostart-provider.js 包了一层）。浏览器里它会回答「不支持」
    const autostart = () => {
        const provider = window.nekoAutostartProvider;
        return provider && typeof provider.getStatus === 'function' && typeof provider.enable === 'function' ? provider : null;
    };
    const autostartStatus = () => {
        const api = autostart();
        return has(api, 'getCachedStatus') ? api.getCachedStatus() : null;
    };
    const opacity = () => window.NekoUiOpacityPreferences;
    function opacityOf(target: OpacityTarget): PageSetting {
        return {
            available: () => has(opacity(), 'get') && has(opacity(), 'set'),
            get: () => {
                const api = opacity();
                return has(api, 'get') ? api.get(target) : undefined;
            },
            preview: (value) => {
                const api = opacity();
                if (has(api, 'apply')) api.apply(target, value);
            },
            set: (value) => {
                const api = opacity();
                if (!has(api, 'set')) return false;
                api.set(target, value);
                return true;
            }
        };
    }

    // 独立语音识别这一组：通话进行中改的要到下一次通话才生效，先把「这通电话实际走的是哪条识别」记下来再改，
    // 改完存本地、把同步到服务器的那一步挂出来（开语音会话前会等它）。和语音面板原来的做法一样
    const supportsIndependentAsr = () => {
        const cached = appState().coreApiSupportsIndependentAsr;
        return typeof cached === 'boolean' ? cached : null;
    };
    const persistVoice = () => {
        if (typeof window.persistVoiceSettingChange === 'function') window.persistVoiceSettingChange();
        else if (window.appSettings && typeof window.appSettings.saveSettings === 'function') window.appSettings.saveSettings();
        else return save();
        return true;
    };
    const markVoicePending = (activeRoute?: boolean | null) => call('markVoiceSettingsPending', activeRoute);

    let qualityTimer: Timer | null = null;
    const backendCache: Record<string, boolean | undefined> = {};

    type WritableSetting = PageSetting & Required<Pick<PageSetting, 'set'>>;
    const DEFS: Record<string, PageSetting> & { proactiveVisionEnabled: WritableSetting } = {
        // ── 对话 ──
        proactiveChatEnabled: flag('proactiveChatEnabled', true, (next) => {
            if (next) {
                call('resetProactiveChatBackoff');
                // 「看屏幕」也要这个开关开着才会用到屏幕流：关的时候流已经放掉了，这里重新去要
                call('acquireProactiveVisionAfterUserEnable');
            } else {
                call('stopProactiveChatSchedule');
            }
        }),
        proactiveChatInterval: interval('proactiveChatInterval', 15, () => call('resetProactiveChatBackoff')),
        proactiveVisionChatEnabled: chatMode('proactiveVisionChatEnabled', false),
        proactiveNewsChatEnabled: chatMode('proactiveNewsChatEnabled', false),
        proactiveCommunityChatEnabled: chatMode('proactiveCommunityChatEnabled', false),
        proactiveVideoChatEnabled: chatMode('proactiveVideoChatEnabled', true),
        proactivePersonalChatEnabled: chatMode('proactivePersonalChatEnabled', false),
        proactiveMusicEnabled: chatMode('proactiveMusicEnabled', true),
        proactiveMemeEnabled: chatMode('proactiveMemeEnabled', true),
        proactiveTheaterInviteEnabled: chatMode('proactiveTheaterInviteEnabled', true),
        mergeMessagesEnabled: flag('mergeMessagesEnabled', false),
        // 「允许打断」存的是反过来的那个值（专注模式 = 不许打断）
        allowInterrupt: {
            get: () => !bool(readCanonical('focusModeEnabled'), appState().focusModeEnabled === true),
            set: (value) => {
                const focus = value !== true;
                writeCanonical('focusModeEnabled', focus, true);
                return save();
            }
        },
        textGuardMaxLength: {
            get: () => {
                const value = readCanonical('textGuardMaxLength');
                return (value === null || value === undefined) ? num(appState().textGuardMaxLength, 300) : num(value, 300);
            },
            set: (value) => {
                const next = Number(value) || 0;
                writeCanonical('textGuardMaxLength', next, true);
                return requestDebouncedSave({ explicitSharedKeys: ['textGuardMaxLength'] });
            }
        },
        focusCognitionEnabled: flag('focusCognitionEnabled', true),
        autoMemoryRecallEnabled: flag('autoMemoryRecallEnabled', true),
        slopFilterEnabled: flag('slopFilterEnabled', true),
        activityContextPromptEnabled: flag('activityContextPromptEnabled', true),

        // ── 隐私 ──
        // 「看屏幕」。壳那边叫 privacyMode，是反过来的同一个值，两个键都认
        proactiveVisionEnabled: {
            get: () => bool(readCanonical('proactiveVisionEnabled'), appState().proactiveVisionEnabled !== false),
            set: (value) => {
                const enabled = value === true;
                writeCanonical('proactiveVisionEnabled', enabled, true);
                const saved = save();
                if (enabled) {
                    call('acquireProactiveVisionAfterUserEnable');
                    call('resetProactiveChatBackoff');
                    if (window.isRecording && call('canProactiveVisionRunDuringSpeech') === true) call('startProactiveVisionDuringSpeech');
                } else {
                    call('releaseProactiveVisionStream');
                    if (!readCanonical('proactiveChatEnabled')) call('stopProactiveChatSchedule');
                    call('stopProactiveVisionDuringSpeech');
                }
                return saved;
            }
        },
        privacyMode: {
            get: () => !DEFS.proactiveVisionEnabled.get(),
            set: (value) => DEFS.proactiveVisionEnabled.set(value !== true)
        },
        proactiveVisionInterval: interval('proactiveVisionInterval', 15),
        captureSelfUiMaskEnabled: flag('captureSelfUiMaskEnabled', true),
        screenshotLocalSave: {
            settlesLater: true,
            available: () => isScreenshotLocalSaveAvailable(),
            get: () => getScreenshotLocalSaveEnabled(),
            set: (value, ctx) => {
                if (!isScreenshotLocalSaveAvailable()) return false;
                const targetEnabled = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'screenshotLocalSave',
                    isCurrent,
                    () => postJson('/api/screenshot/settings', { enabled: targetEnabled }, true, 15000).then((result) => {
                        if (result.ok) {
                            const settledEnabled = (result.data && typeof result.data.enabled === 'boolean')
                                ? result.data.enabled
                                : targetEnabled;
                            return {
                                ok: true,
                                commit: () => {
                                    screenshotLocalSaveCache.refreshSeq++;
                                    clearScreenshotLocalSaveReconcileRetry();
                                    screenshotLocalSaveCache.available = true;
                                    screenshotLocalSaveCache.enabled = settledEnabled;
                                    screenshotLocalSaveCache.hydrated = true;
                                    screenshotLocalSaveBroadcastPending = true;
                                    screenshotLocalSaveBroadcastNeedsReconcile = false;
                                    screenshotLocalSaveReconcileNotifyPending = false;
                                },
                                onCurrentCommit: () => {
                                    if (ctx && typeof ctx.hasDeferredRefresh === 'function' && ctx.hasDeferredRefresh()) {
                                        // 并发跨窗通知已到达，保留 broadcastPending 并标记需服务端对账，
                                        // 待 settle 后权威 GET 对账再广播，避免 GET 500 后下一次失败写入盲广旧值。
                                        screenshotLocalSaveBroadcastNeedsReconcile = true;
                                        backendWriteUncertain.add('screenshotLocalSave');
                                        return;
                                    }
                                    screenshotLocalSaveBroadcastPending = false;
                                    screenshotLocalSaveBroadcastNeedsReconcile = false;
                                    emitScreenshotLocalSaveChanged(settledEnabled);
                                }
                            };
                        }
                        if (result.status === 403 && result.data && result.data.error === 'local_access_required') {
                            return {
                                ok: false,
                                terminal: true,
                                onTerminal: () => {
                                    screenshotLocalSaveCache.refreshSeq++;
                                    screenshotLocalSaveCache.available = false;
                                    screenshotLocalSaveCache.enabled = false;
                                    screenshotLocalSaveCache.hydrated = true;
                                    screenshotLocalSaveBroadcastPending = false;
                                    screenshotLocalSaveBroadcastNeedsReconcile = false;
                                    screenshotLocalSaveReconcileNotifyPending = false;
                                }
                            };
                        }
                        return { ok: false, status: result.status };
                    }),
                    reconcileScreenshotLocalSaveFromServer,
                    () => {
                        const hasDeferred = ctx && (
                            (typeof ctx.hasAnyDeferredRefresh === 'function' && ctx.hasAnyDeferredRefresh())
                            || (typeof ctx.hasDeferredRefresh === 'function' && ctx.hasDeferredRefresh())
                        );
                        if (hasDeferred) {
                            // 并发跨窗通知尚未完成权威 GET 对账，延后到 settle 后统一广播并标记需服务端对账
                            screenshotLocalSaveBroadcastNeedsReconcile = true;
                            backendWriteUncertain.add('screenshotLocalSave');
                            return;
                        }
                        if (screenshotLocalSaveBroadcastNeedsReconcile || backendWriteUncertain.has('screenshotLocalSave')) {
                            return;
                        }
                        if (screenshotLocalSaveBroadcastPending && screenshotLocalSaveCache.available) {
                            screenshotLocalSaveBroadcastPending = false;
                            emitScreenshotLocalSaveChanged(screenshotLocalSaveCache.enabled);
                        }
                    },
                    ctx
                );
            }
        },
        rememberScreenWindow: {
            available: () => typeof window.setScreenSourceTitleMatchEnabled === 'function',
            get: () => call('isScreenSourceTitleMatchEnabled') === true,
            set: (value) => {
                if (typeof window.setScreenSourceTitleMatchEnabled !== 'function') return false;
                window.setScreenSourceTitleMatchEnabled(value === true);
                return true;
            }
        },

        // ── 形象 ──
        // 只读：她现在是哪种形象（'live2d' / 'vrm' / 'mmd'）。设置窗口按它决定放「全屏跟踪」还是「局部跟踪」；
        // 独立设置窗里没有形象的前缀，只能靠它。不是这三种（纸片形象、还没配置）时不可用
        avatarKind: {
            readOnly: true,
            available: () => !!avatarKind(),
            get: () => avatarKind() || undefined
        },
        avatarReactionBubbleEnabled: flag('avatarReactionBubbleEnabled', true, (next) => {
            emit('neko-avatar-reaction-bubble-setting-changed', { enabled: next, timestamp: Date.now() });
        }),
        avatarBubbleTextEnabled: flag('avatarBubbleTextEnabled', true, (next) => {
            emit('neko-avatar-bubble-text-setting-changed', { enabled: next, timestamp: Date.now() });
        }),
        live2dPresenceEnabled: {
            available: () => avatarKind() === 'live2d' && window.NekoFaceBridge?.presenceReady === true
                && has(window.NekoPresence, 'apply') && has(window.NekoLive2DPresenceMotion, 'create')
                && has(window.NekoEveryday, 'create'),
            get: () => presenceEnabled,
            set: (value) => {
                if (typeof value !== 'boolean') return false;
                presenceEnabled = value;
                try { localStorage.setItem(PRESENCE_STORAGE_KEY, value ? '1' : '0'); }
                catch (_) { /* 禁用存储时仍尊重本次会话的选择。 */ }
                return true;
            }
        },
        mouseTrackingEnabled: {
            get: () => (has(boundManager, '_getMouseTrackingState')
                ? boundManager._getMouseTrackingState() !== false
                : readCanonical('mouseTrackingEnabled') !== false),
            set: (value) => {
                const enabled = value === true;
                if (has(boundManager, '_onMouseTrackingToggle')) {
                    // 各形象自己的回调负责写全局变量、通知模型
                    boundManager._onMouseTrackingToggle(enabled);
                } else {
                    writeCanonical('mouseTrackingEnabled', enabled, false);
                    if (has(window.live2dManager, 'setMouseTrackingEnabled')) window.live2dManager.setMouseTrackingEnabled(enabled);
                    if (has(window.vrmManager, 'setMouseTrackingEnabled')) window.vrmManager.setMouseTrackingEnabled(enabled);
                    const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                    if (has(mmdFollow, 'setEnabled')) mmdFollow.setEnabled(enabled);
                }
                return save();
            }
        },
        live2dFullscreenTrackingEnabled: {
            get: () => readCanonical('live2dFullscreenTrackingEnabled') === true,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('live2dFullscreenTrackingEnabled', enabled, false);
                if (has(window.live2dManager, 'setFullscreenTrackingEnabled')) window.live2dManager.setFullscreenTrackingEnabled(enabled);
                return save();
            }
        },
        humanoidLocalTrackingEnabled: {
            get: () => readCanonical('humanoidLocalTrackingEnabled') === true,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('humanoidLocalTrackingEnabled', enabled, false);
                const vrmFollow = window.vrmManager && window.vrmManager._cursorFollow;
                const mmdFollow = window.mmdManager && window.mmdManager.cursorFollow;
                if (has(vrmFollow, 'setLocalTrackingEnabled')) vrmFollow.setLocalTrackingEnabled(enabled);
                if (has(mmdFollow, 'setLocalTrackingEnabled')) mmdFollow.setLocalTrackingEnabled(enabled);
                return save();
            }
        },
        lockedHoverFadeEnabled: {
            get: () => readCanonical('lockedHoverFadeEnabled') !== false,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('lockedHoverFadeEnabled', enabled, false);
                const saved = save();
                // 关掉时马上让正淡着的她恢复；打开不用通知，下次悬停自然生效
                if (!enabled) emit('neko-locked-hover-fade-changed', { enabled });
                return saved;
            }
        },
        modelClickShakeEnabled: {
            get: () => (has(window.NekoAvatarClickShake, 'isEnabled')
                ? window.NekoAvatarClickShake.isEnabled() !== false
                : readCanonical('modelClickShakeEnabled') !== false),
            set: (value) => {
                writeCanonical('modelClickShakeEnabled', value === true, false);
                return save();
            }
        },
        renderQuality: {
            get: () => readCanonical('renderQuality') || appState().renderQuality || 'medium',
            set: (value) => {
                writeCanonical('renderQuality', value, true);
                const saved = save();
                // 防抖：连续切换画质只重载一次模型
                if (qualityTimer) clearTimeout(qualityTimer);
                qualityTimer = setTimeout(() => {
                    qualityTimer = null;
                    const currentQuality = readCanonical('renderQuality');
                    emit('neko-render-quality-changed', { quality: currentQuality });
                    if (has(boundManager, '_onQualityChange')) boundManager._onQualityChange(currentQuality);
                }, 300);
                return saved;
            }
        },
        targetFrameRate: {
            get: () => num(readCanonical('targetFrameRate'), num(appState().targetFrameRate, 60)),
            set: (value) => {
                const fps = Number(value);
                if (!Number.isFinite(fps)) return false;
                writeCanonical('targetFrameRate', fps, true);
                // 先派发再保存：串门取帧期间的临时帧率由这个事件撤掉，保存时才存用户新选的值
                emit('neko-frame-rate-changed', { fps });
                return save();
            }
        },
        autoCatEnabled: moduleFlag(() => window.nekoAutoGoodbye, 'isAutoCatEnabled', 'setAutoCatEnabled', true),
        gravityCatEnabled: moduleFlag(() => window.nekoIdleCat1Playground, 'isGravityCatEnabled', 'setGravityCatEnabled', false),
        catAudioEnabled: moduleFlag(() => window.nekoIdleCatAudio, 'isEnabled', 'setEnabled', true),
        yarnMass: {
            available: () => has(window.nekoIdleCat1Playground, 'getYarnMass') && has(window.nekoIdleCat1Playground, 'setYarnMass'),
            get: () => (has(window.nekoIdleCat1Playground, 'getYarnMass') ? Number(window.nekoIdleCat1Playground.getYarnMass()) : undefined),
            preview: (value) => { if (has(window.nekoIdleCat1Playground, 'setYarnMass')) window.nekoIdleCat1Playground.setYarnMass(value); },
            set: (value) => {
                if (!has(window.nekoIdleCat1Playground, 'setYarnMass')) return false;
                window.nekoIdleCat1Playground.setYarnMass(value);
                return true;
            }
        },
        // 贴边探身：状态存在后端，点了以后要等它答复（别处改了也会发 neko:widget-mode-state-changed）
        edgePeekEnabled: {
            available: () => has(widget(), 'isEnabled') && has(widget(), 'setEnabled'),
            settlesLater: true,
            get: () => {
                const api = widget();
                return has(api, 'isEnabled') && api.isEnabled() === true;
            },
            set: (value) => {
                const api = widget();
                if (!has(api, 'setEnabled')) return false;
                return Promise.resolve(api.setEnabled(value === true)).then((ok) => ok !== false);
            }
        },
        edgePeekStealthEnabled: {
            available: () => has(widget(), 'isStealthEnabled') && has(widget(), 'setStealthEnabled'),
            settlesLater: true,
            get: () => {
                const api = widget();
                return has(api, 'isStealthEnabled') && api.isStealthEnabled() === true;
            },
            set: (value) => {
                const api = widget();
                if (!has(api, 'setStealthEnabled')) return false;
                return Promise.resolve(api.setStealthEnabled(value === true)).then((ok) => ok !== false);
            }
        },

        // ── 语音 ──
        speakerVolume: volume('voice', 'getSpeakerVolume', 'setSpeakerVolume', 200),
        speakerMuted: muted('voice'),
        sfxVolume: volume('sfx', 'getSfxVolume', 'setSfxVolume', 100),
        sfxMuted: muted('sfx'),
        spatialAudioEnabled: {
            get: () => (has(window.appSpatialAudio, 'getEnabled')
                ? window.appSpatialAudio.getEnabled() !== false
                : appState().spatialAudioEnabled !== false),
            set: (value) => {
                if (has(window.appSpatialAudio, 'setEnabled')) { window.appSpatialAudio.setEnabled(value === true); return true; }
                appState().spatialAudioEnabled = value === true;
                return true;
            }
        },
        microphoneGainDb: {
            available: () => typeof window.setMicrophoneGain === 'function',
            get: () => num(appState().microphoneGainDb, 0),
            set: (value) => {
                const next = Number(value);
                if (!Number.isFinite(next) || typeof window.setMicrophoneGain !== 'function') return false;
                window.setMicrophoneGain(next);
                return true;
            }
        },
        selectedMicrophoneId: {
            available: () => typeof window.selectMicrophone === 'function',
            get: () => appState().selectedMicrophoneId || '',
            set: (value) => {
                if (typeof window.selectMicrophone !== 'function') return false;
                return Promise.resolve(window.selectMicrophone(value ? value : null)).then(() => true);
            }
        },
        // 「系统默认」在这一层是空串（界面上的那一项）；页面里存的是 'default'
        selectedSpeakerId: {
            available: () => typeof window.selectSpeakerDevice === 'function',
            get: () => { const id = appState().selectedSpeakerId; return id && id !== 'default' ? id : ''; },
            set: (value) => {
                if (typeof window.selectSpeakerDevice !== 'function') return false;
                return Promise.resolve(window.selectSpeakerDevice(value && value !== 'default' ? value : 'default')).then((applied) => applied !== false);
            }
        },
        noiseReductionEnabled: {
            get: () => appState().noiseReductionEnabled !== false,
            set: (value) => {
                appState().noiseReductionEnabled = value === true;
                if (typeof window.saveNoiseReductionSetting === 'function') { window.saveNoiseReductionSetting(); return true; }
                return persistVoice();
            }
        },
        // 免费线路自带识别，用不上独立识别这几项：线路明确说不支持时不写，保住用户原来选的值
        independentAsrEnabled: {
            get: () => appState().independentAsrEnabled === true,
            set: (value) => {
                if (supportsIndependentAsr() === false) return false;
                const S = appState();
                const activeRoute = S.voiceChatActive === true
                    ? (S.independentAsrActive === true || (S.voiceInputLifecycleState === 'blocked' && S.independentAsrEnabled === true))
                    : null;
                S.independentAsrEnabled = value === true;
                markVoicePending(activeRoute);
                return persistVoice();
            }
        },
        voiceInputResourceOptimizationEnabled: {
            get: () => appState().voiceInputResourceOptimizationEnabled !== false,
            set: (value) => {
                appState().voiceInputResourceOptimizationEnabled = value === true;
                markVoicePending();
                return persistVoice();
            }
        },
        // 用哪种独立识别：'auto'，或者本地识别 'faster_whisper'
        independentAsrProviderPreference: {
            get: () => (appState().independentAsrProviderPreference === 'faster_whisper' ? 'faster_whisper' : 'auto'),
            set: (value) => {
                appState().independentAsrProviderPreference = value === 'faster_whisper' ? 'faster_whisper' : 'auto';
                markVoicePending();
                return persistVoice();
            }
        },
        // 只读：独立语音识别那张卡要看的几样状态（这条线路用不用得上、AI 服务里有没有单独指定、通话里的情况）
        asrState: {
            readOnly: true,
            get: () => {
                const S = appState();
                const slotActive = S.asrSlotActive === true;
                return {
                    supported: supportsIndependentAsr(),
                    slotActive,
                    slotUnavailable: slotActive && !!S.asrSlotAvailability && S.asrSlotAvailability !== 'implemented',
                    callActive: S.voiceChatActive === true,
                    pendingNextCall: S.voiceChatActive === true && S.voiceSettingsPendingUntilEpoch !== null && S.voiceSettingsPendingUntilEpoch !== undefined,
                    blockedThisCall: S.voiceInputLifecycleState === 'blocked',
                    localAsrAvailable: S.localAsrAvailable === true
                };
            }
        },

        // ── 字幕 ──
        subtitleEnabled: {
            get: () => bool(
                hasOwn(appState(), 'subtitleEnabled') ? appState().subtitleEnabled : readCanonical('subtitleEnabled'),
                subtitleSettings().subtitleEnabled === true
            ),
            set: (value) => {
                const enabled = value === true;
                writeCanonical('subtitleEnabled', enabled, true);
                const api = subtitle();
                if (has(api, 'updateSettings')) api.updateSettings({ subtitleEnabled: enabled });
                if (has(window.subtitleBridge, 'setSubtitleEnabled')) window.subtitleBridge.setSubtitleEnabled(enabled);
                return save();
            }
        },
        // 字幕翻译成哪种语言
        userLanguage: {
            get: () => (hasOwn(appState(), 'userLanguage') ? appState().userLanguage : readCanonical('userLanguage'))
                || subtitleSettings().userLanguage
                || 'zh',
            set: (value) => {
                writeCanonical('userLanguage', value, true);
                const api = subtitle();
                if (has(api, 'updateSettings')) api.updateSettings({ userLanguage: value });
                if (has(window.subtitleBridge, 'setUserLanguage')) window.subtitleBridge.setUserLanguage(value);
                return save();
            }
        },
        subtitleOpacity: subtitleLook('subtitleOpacity', (s) => num(s.subtitleOpacity, 95), (v) => Number(v)),
        subtitleFontSize: subtitleLook('subtitleFontSize', (s) => num(s.subtitleFontSize, 26), (v) => Number(v)),
        subtitleColorScheme: subtitleLook('subtitleColorScheme', (s) => s.subtitleColorScheme || 'default', (v) => v),
        subtitleDanmakuMode: subtitleLook('subtitleDanmakuMode', (s) => s.subtitleDanmakuMode === true, (v) => v === true),

        // ── 外观 ──
        theme: {
            available: () => !!window.nekoTheme,
            get: () => (window.nekoTheme && window.nekoTheme.isDark() ? 'dark' : 'light'),
            set: (value) => {
                if (!window.nekoTheme) return false;
                if (window.nekoTheme.isDark() !== (value === 'dark')) window.nekoTheme.toggle();
                return true;
            }
        },
        // 配色：晴窗、星辉……登记表在 static/theme-manager.js（window.nekoTheme.palettes）。
        // theme 只说日夜；palette 说的是具体哪一套，换它的时候要换底会连带把日夜换掉
        palette: {
            available: () => !!palettes(),
            get: () => palettes()?.current(),
            set: (value) => palettes()?.set(value) === true
        },
        // 设置里那一行列哪几套：放出的配色，按登记的先后。[{ id, base, labelKey, label }]
        paletteOptions: {
            readOnly: true,
            available: () => !!palettes(),
            get: () => palettes()?.list() ?? []
        },
        menuOpacity: opacityOf('floatingMenu'),
        chatOpacity: opacityOf('chat'),

        // ── 喵能力 ──
        // 只管她身边的面板里出不出「喵能力」那一行，不动总开关
        powerEntryHidden: moduleFlag(() => window.nekoPowerEntry, 'isHidden', 'setHidden', false),

        // ── 喵宇宙 ──
        communityEntryHidden: moduleFlag(() => window.nekoCommunityEntry, 'isHidden', 'setHidden', false),
        forgeDropEffectsEnabled: {
            get: () => readCanonical('forgeDropEffectsEnabled') !== false,
            set: (value) => {
                const enabled = value === true;
                writeCanonical('forgeDropEffectsEnabled', enabled, false);
                const saved = save();
                emit('neko-forge-drop-effects-changed', { enabled });
                return saved;
            }
        },
        // 串门这两项只在发布总闸开着时可用：设置窗口按这个决定显不显示串门那张卡
        //（独立设置窗不加载串门模块，靠壳从她页面读来的「可不可用」）
        visitEnabled: Object.assign(flag('visitEnabled', false, (next) => {
            if (has(window.nekoVisitSettings, 'onVisitEnabledChanged')) window.nekoVisitSettings.onVisitEnabledChanged(next);
        }), { available: visitReleased }),
        visitVoiceEnabled: Object.assign(flag('visitVoiceEnabled', true), { available: visitReleased }),
        visitCrop: {
            available: () => has(window.nekoVisitSettings, 'getCrop') && has(window.nekoVisitSettings, 'setCrop'),
            get: () => (has(window.nekoVisitSettings, 'getCrop') ? window.nekoVisitSettings.getCrop() : undefined),
            set: (value) => {
                if (!has(window.nekoVisitSettings, 'setCrop')) return false;
                window.nekoVisitSettings.setCrop(value);
                return true;
            }
        },

        // ── 桌面 ──
        // 开和关都要等桌面壳答复；在浏览器里不能用（autostartSupported 是 false）
        autostartEnabled: {
            settlesLater: true,
            available: () => !!autostart(),
            get: () => { const status = autostartStatus(); return !!status && status.supported !== false && status.enabled === true; },
            set: (value) => {
                const provider = autostart();
                if (!provider) return false;
                const want = value === true;
                if (!want && typeof provider.disable !== 'function') return false;
                return Promise.resolve(want ? provider.enable() : provider.disable?.())
                    .then((result) => !!result && result.ok !== false && (result.enabled === true) === want);
            }
        },
        // 只读：这台环境里开机自启能不能用。还没问到是 null
        autostartSupported: {
            readOnly: true,
            get: () => { const status = autostartStatus(); return status ? status.supported !== false : null; }
        },

        // ── 要问后端才知道的 ──
        // 首次打开设置前借用启动时的只读快照。后续读写和跨窗口同步确认过的值优先，包括 false。
        disableTts: {
            get: () => backendCache.disableTts ?? appState().coreApiDisableTts ?? undefined,
            set: (value, ctx) => postTtsMute(value === true, ctx)
        },
        memoryAutoReview: {
            get: () => backendCache.memoryAutoReview,
            set: (value, ctx) => {
                const next = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'memoryAutoReview',
                    isCurrent,
                    () => postJson('/api/memory/review_config', { enabled: next }, true).then((result) => (
                        result.ok
                            ? {
                                ok: true,
                                commit: () => {
                                    const seq = markBackendRefreshCommitted('memoryAutoReview');
                                    markBackendRefreshInvalidationFloor('memoryAutoReview', seq);
                                    clearBackendReconcileRetry('memoryAutoReview');
                                    backendCache.memoryAutoReview = next;
                                }
                            }
                            : { ok: false, status: result.status }
                    )),
                    (checkCurrent, markReconciled) => reconcileMemoryConfigFromServer('memoryAutoReview', '/api/memory/review_config', checkCurrent, markReconciled),
                    null,
                    ctx
                );
            }
        },
        memoryStrong: {
            get: () => backendCache.memoryStrong,
            set: (value, ctx) => {
                const next = value === true;
                const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
                return enqueueSerializedBackendWrite(
                    'memoryStrong',
                    isCurrent,
                    () => postJson('/api/memory/powerful_memory_config', { enabled: next }, true).then((result) => (
                        result.ok
                            ? {
                                ok: true,
                                commit: () => {
                                    const seq = markBackendRefreshCommitted('memoryStrong');
                                    markBackendRefreshInvalidationFloor('memoryStrong', seq);
                                    clearBackendReconcileRetry('memoryStrong');
                                    backendCache.memoryStrong = next;
                                }
                            }
                            : { ok: false, status: result.status }
                    )),
                    (checkCurrent, markReconciled) => reconcileMemoryConfigFromServer('memoryStrong', '/api/memory/powerful_memory_config', checkCurrent, markReconciled),
                    null,
                    ctx
                );
            }
        }
    };

    // ── 和后端说话 ──

    function withTimeout(ms: number) {
        const controller = typeof AbortController === 'function' ? new AbortController() : null;
        const timer = controller ? setTimeout(() => controller.abort(), ms) : null;
        return { signal: controller ? controller.signal : undefined, done: () => { if (timer) clearTimeout(timer); } };
    }

    function mutationHeaders(): Promise<Record<string, string>> {
        const security = window.nekoLocalMutationSecurity;
        if (!security || typeof security.getMutationHeaders !== 'function') return Promise.resolve({});
        return Promise.resolve(security.getMutationHeaders()).then((headers) => headers || {}).catch(() => ({}));
    }

    function postJson(url: string, body: Values, requireSuccess: boolean, timeoutMs?: number): Promise<ApiResult> {
        const resolvedTimeoutMs = (typeof timeoutMs === 'number' && Number.isFinite(timeoutMs) && timeoutMs > 0)
            ? timeoutMs
            : 5000;
        const guard = withTimeout(resolvedTimeoutMs);
        return mutationHeaders().then((extra) => fetch(url, {
            method: 'POST',
            headers: Object.assign({ 'Content-Type': 'application/json', Accept: 'application/json' }, extra),
            credentials: 'same-origin',
            body: JSON.stringify(body),
            signal: guard.signal
        })).then((response) => response.json().catch(() => ({})).then((data: SettingsData | null) => {
            if (!response.ok || !data) return { ok: false, status: response.status, data };
            return { ok: requireSuccess ? data.success === true : data.success !== false, status: response.status, data };
        })).catch(() => ({ ok: false, status: 0, data: null })).finally(guard.done);
    }

    function getJson(url: string, ms?: number, extraOptions?: RequestInit): Promise<ApiResult> {
        const guard = withTimeout(ms || 3000);
        const options = Object.assign({ headers: { Accept: 'application/json' }, signal: guard.signal }, extraOptions || {});
        return Promise.resolve().then(() => fetch(url, options))
            .then((response) => response.json().catch(() => null)
                .then((data: SettingsData | null) => ({ ok: response.ok, status: response.status, data })))
            .catch(() => ({ ok: false, status: 0, data: null }))
            .finally(guard.done);
    }

    // /api/config/core_api 答复里识别相关的几样落进 appState：和 app-websocket.js 的 publishCoreApiCapability 同一套归一化
    //（那个函数不在的页面才用这里）
    function hydrateAsrCapability(data: SettingsData) {
        const S = appState();
        if (!window.appState) return;
        const boolOrNull = (value: unknown) => (typeof value === 'boolean' ? value : null);
        S.coreApiSupportsIndependentAsr = boolOrNull(data.supportsIndependentAsr);
        S.localAsrAvailable = boolOrNull(data.localAsrAvailable);
        S.asrSlotActive = boolOrNull(data.asrSlotActive);
        S.asrSlotProvider = S.asrSlotActive && typeof data.asrSlotProvider === 'string' ? data.asrSlotProvider : '';
        S.asrSlotAvailability = S.asrSlotActive && typeof data.asrSlotAvailability === 'string' ? data.asrSlotAvailability : '';
    }

    function postTtsMute(mutedNow: boolean, ctx?: WriteContext) {
        const isCurrent = ctx && typeof ctx.isCurrent === 'function' ? ctx.isCurrent : () => true;
        return enqueueSerializedBackendWrite(
            'disableTts',
            isCurrent,
            () => postJson('/api/config/tts_mute', { muted: mutedNow }, true).then((result) => {
                if (result.ok) {
                    return {
                        ok: true,
                        commit: () => {
                            const seq = markBackendRefreshCommitted('disableTts');
                            markBackendRefreshInvalidationFloor('disableTts', seq);
                            clearBackendReconcileRetry('disableTts');
                            backendCache.disableTts = mutedNow;
                        }
                    };
                }
                // 404、405：后端还没有这个接口。别的失败（校验没过、存不进去）不换路，如实报失败
                if (result.status !== 404 && result.status !== 405) {
                    return { ok: false, status: result.status };
                }
                return postJson('/api/config/core_api', { disableTts: mutedNow }, false).then((fallback) => (
                    fallback.ok
                        ? {
                            ok: true,
                            commit: () => {
                                const seq = markBackendRefreshCommitted('disableTts');
                                markBackendRefreshInvalidationFloor('disableTts', seq);
                                clearBackendReconcileRetry('disableTts');
                                backendCache.disableTts = mutedNow;
                            }
                        }
                        : { ok: false, status: fallback.status }
                ));
            }),
            reconcileDisableTtsFromServer,
            null,
            ctx
        );
    }

    // ── 页面里直接读写（provider: page） ──

    const pageProvider: SettingsProvider = {
        name: 'page',
        keys: () => Object.keys(DEFS),
        has: (key) => Object.prototype.hasOwnProperty.call(DEFS, key),
        isAvailable: (key) => {
            const def = DEFS[key];
            if (!def) return false;
            return typeof def.available === 'function' ? def.available() === true : true;
        },
        settlesLater: (key) => !!(DEFS[key] && DEFS[key].settlesLater),
        get: (key) => {
            const def = DEFS[key];
            if (!def) return undefined;
            try { return def.get(); } catch (_) { return undefined; }
        },
        preview: (key, value) => {
            const def = DEFS[key];
            if (def && typeof def.preview === 'function') def.preview(value);
        },
        set: (key, value, ctx) => {
            const def = DEFS[key];
            if (!def || def.readOnly || typeof def.set !== 'function') return Promise.resolve(false);
            let result: MaybePromise<SettingOutcome>;
            try { result = def.set(value, ctx); } catch (_) { return Promise.resolve(false); }
            // 各项的写法返回三种东西：true / false；一个 Promise；或者和后端说话的 { ok }。只有明确的 false 算失败
            const succeeded = (outcome: SettingOutcome) => (outcome && typeof outcome === 'object' ? outcome.ok !== false : outcome !== false);
            return Promise.resolve(result).then(succeeded, () => false);
        },
        read: () => {
            const readGenAtStart = providerGeneration;
            const readSeqsAtStart = new Map(keySeqCounters);
            const readEpochsAtStart = new Map(externalSyncKeyEpochs);
            const readCommittedSeqsAtStart = new Map(backendCommittedRefreshSeq);
            const readKeyReqSeqs = new Map<string, number>();
            const readCommittedKeys = new Set<string>();
            const readPendingAtStart = new Set(pendingOps.keys());
            const snapshot: Values = { available: typeof window.saveNEKOSettings === 'function', provider: 'page' };
            Object.keys(DEFS).forEach((key) => { snapshot[key] = pageProvider.get(key); });
            const awaitReconcileIfAny = (key: string) => {
                const inflight = backendReconcileInFlight.get(key);
                if (!isReconcileEntryValid(key, inflight)) {
                    snapshot[key] = getDisplayValue(key);
                    return;
                }
                return inflight.promise.then(() => {
                    snapshot[key] = getDisplayValue(key);
                }, () => {
                    snapshot[key] = getDisplayValue(key);
                });
            };
            const memory = (key: string, url: string) => {
                const opSeqAtStart = keySeqCounters.get(key) || 0;
                const genAtStart = providerGeneration;
                const epochAtStart = externalSyncKeyEpochs.get(key) || 0;
                const reqSeq = nextBackendRefreshSeq(key);
                readKeyReqSeqs.set(key, reqSeq);
                return getJson(url).then((result) => {
                    if (
                        pendingOps.has(key)
                        || (keySeqCounters.get(key) || 0) !== opSeqAtStart
                        || genAtStart !== providerGeneration
                        || (externalSyncKeyEpochs.get(key) || 0) !== epochAtStart
                        || !isBackendRefreshSeqAcceptable(key, reqSeq)
                    ) {
                        return awaitReconcileIfAny(key);
                    }
                    if (result.ok && result.data && typeof result.data.enabled === 'boolean') {
                        markBackendRefreshCommitted(key, reqSeq);
                        readCommittedKeys.add(key);
                        backendCache[key] = result.data.enabled;
                        backendWriteUncertain.delete(key);
                        clearBackendReconcileRetry(key);
                        snapshot[key] = result.data.enabled;
                        flushPendingBackendBroadcastIfReady(key, result.data.enabled);
                    } else {
                        snapshot[key] = null;
                    }
                });
            };
            // 识别能力（线路支不支持独立识别、本地识别装没装、AI 服务里的识别槽位）整份强制刷新一次，
            // 和原来打开识别面板时一样：初次探测失败、或者这个窗口错过了一次配置重载，打开设置就能补回来
            const refreshesCapability = typeof window.refreshCoreApiCapability === 'function';
            const ttsOpSeqAtStart = keySeqCounters.get('disableTts') || 0;
            const ttsGenAtStart = providerGeneration;
            const ttsEpochAtStart = externalSyncKeyEpochs.get('disableTts') || 0;
            const ttsReqSeq = nextBackendRefreshSeq('disableTts');
            readKeyReqSeqs.set('disableTts', ttsReqSeq);
            const core = getJson('/api/config/core_api').then((result) => {
                if (!result.ok || !result.data) return;
                let waitTtsReconcile: Promise<void> | void | null = null;
                if (typeof result.data.disableTts === 'boolean') {
                    if (
                        !pendingOps.has('disableTts')
                        && (keySeqCounters.get('disableTts') || 0) === ttsOpSeqAtStart
                        && ttsGenAtStart === providerGeneration
                        && (externalSyncKeyEpochs.get('disableTts') || 0) === ttsEpochAtStart
                        && isBackendRefreshSeqAcceptable('disableTts', ttsReqSeq)
                    ) {
                        markBackendRefreshCommitted('disableTts', ttsReqSeq);
                        readCommittedKeys.add('disableTts');
                        backendCache.disableTts = result.data.disableTts;
                        backendWriteUncertain.delete('disableTts');
                        clearBackendReconcileRetry('disableTts');
                        snapshot.disableTts = result.data.disableTts;
                        flushPendingBackendBroadcastIfReady('disableTts', result.data.disableTts);
                    } else {
                        waitTtsReconcile = awaitReconcileIfAny('disableTts');
                    }
                }
                // 页面有统一的能力刷新（app-websocket.js）时由它管识别那几样；没有才自己把答复里相关的都落进去
                if (!refreshesCapability) hydrateAsrCapability(result.data);
                return waitTtsReconcile;
            });
            const capability = refreshesCapability
                ? Promise.resolve().then(() => window.refreshCoreApiCapability?.({ force: true })).catch(() => {})
                : Promise.resolve();
            const asr = Promise.all([core, capability]).then(() => {
                snapshot.asrState = pageProvider.get('asrState');
            }, () => {});
            const startupProvider = autostart();
            const startup = startupProvider
                ? Promise.resolve(startupProvider.getStatus()).then(() => {
                    snapshot.autostartEnabled = getDisplayValue('autostartEnabled');
                    snapshot.autostartSupported = pageProvider.get('autostartSupported');
                }).catch(() => {})
                : Promise.resolve();
            const screenshot = refreshScreenshotLocalSave().then(() => {
                snapshot.screenshotLocalSave = getDisplayValue('screenshotLocalSave');
            }, () => {});
            const readScreenshotOwnReqSeq = screenshotLocalSaveRefreshInFlight
                ? screenshotLocalSaveRefreshInFlight.reqSeq
                : screenshotLocalSaveCache.refreshSeq;
            const resyncSnapshot = () => {
                if (readGenAtStart !== providerGeneration) return snapshot;
                const waitStartedAt = Date.now();
                const waitedPromises = new Set<Promise<unknown>>();
                const finalize = () => {
                    if (readGenAtStart !== providerGeneration) return snapshot;
                    const touched = new Set(readPendingAtStart);
                    pendingOps.forEach((_, key) => touched.add(key));
                    keySeqCounters.forEach((seq, key) => {
                        if (seq !== (readSeqsAtStart.get(key) || 0)) touched.add(key);
                    });
                    externalSyncKeyEpochs.forEach((epoch, key) => {
                        if (epoch !== (readEpochsAtStart.get(key) || 0)) touched.add(key);
                    });
                    backendCommittedRefreshSeq.forEach((cSeq, key) => {
                        const ownReqSeq = readKeyReqSeqs.get(key) || 0;
                        const startCommitted = readCommittedSeqsAtStart.get(key) || 0;
                        if (cSeq > ownReqSeq || (cSeq !== startCommitted && !readCommittedKeys.has(key))) {
                            touched.add(key);
                        }
                    });
                    if (screenshotLocalSaveCache.refreshSeq !== readScreenshotOwnReqSeq) {
                        touched.add('screenshotLocalSave');
                    }
                    touched.forEach((key) => {
                        if (hasOwn(snapshot, key)) {
                            snapshot[key] = getDisplayValue(key);
                        }
                    });
                    return snapshot;
                };
                const collectPendingWaits = () => {
                    const waits: Promise<unknown>[] = [];
                    BACKEND_SYNC_KEYS.forEach((bKey) => {
                        const inflight = backendReconcileInFlight.get(bKey);
                        if (!isReconcileEntryValid(bKey, inflight)) return;
                        if (waitedPromises.has(inflight.promise)) return;
                        const epochChanged = (externalSyncKeyEpochs.get(bKey) || 0) !== (readEpochsAtStart.get(bKey) || 0);
                        const ownReqSeq = readKeyReqSeqs.get(bKey) || 0;
                        const newerReconcileStarted = inflight.reqSeq > ownReqSeq;
                        if (epochChanged || newerReconcileStarted) {
                            waitedPromises.add(inflight.promise);
                            waits.push(inflight.promise);
                        }
                    });
                    if (
                        isScreenshotRefreshEntryValid(screenshotLocalSaveRefreshInFlight)
                        && !waitedPromises.has(screenshotLocalSaveRefreshInFlight.promise)
                    ) {
                        const screenshotEpochChanged = (externalSyncKeyEpochs.get('screenshotLocalSave') || 0)
                            !== (readEpochsAtStart.get('screenshotLocalSave') || 0);
                        const newerScreenshotRefreshStarted = screenshotLocalSaveRefreshInFlight.reqSeq > readScreenshotOwnReqSeq;
                        if (screenshotEpochChanged || newerScreenshotRefreshStarted) {
                            waitedPromises.add(screenshotLocalSaveRefreshInFlight.promise);
                            waits.push(screenshotLocalSaveRefreshInFlight.promise);
                        }
                    }
                    return waits;
                };
                const waitRounds = (round: number): Values | Promise<Values> => {
                    if (readGenAtStart !== providerGeneration) return snapshot;
                    const remainingMs = RESYNC_SNAPSHOT_MAX_WAIT_MS - (Date.now() - waitStartedAt);
                    if (round >= RESYNC_SNAPSHOT_MAX_ROUNDS || remainingMs <= 0) {
                        return finalize();
                    }
                    const waits = collectPendingWaits();
                    if (waits.length === 0) {
                        return finalize();
                    }
                    return new Promise<Values>((resolve) => {
                        let settled = false;
                        const timer = setTimeout(() => {
                            if (settled) return;
                            settled = true;
                            resolve(finalize());
                        }, remainingMs);
                        if (timer && typeof timer.unref === 'function') {
                            timer.unref();
                        }
                        const onWaitsDone = () => {
                            if (settled) return;
                            settled = true;
                            clearTimeout(timer);
                            resolve(waitRounds(round + 1));
                        };
                        Promise.all(waits).then(onWaitsDone, onWaitsDone);
                    });
                };
                return waitRounds(0);
            };
            return Promise.all([
                memory('memoryAutoReview', '/api/memory/review_config'),
                memory('memoryStrong', '/api/memory/powerful_memory_config'),
                asr,
                startup,
                screenshot
            ]).then(resyncSnapshot, resyncSnapshot);
        }
    };

    // ── 对外 ──

    let provider: SettingsProvider = pageProvider;
    const listeners = new Set<(change: Change) => void>();
    const noticeListeners = new Set<(notice: Notice) => void>();

    function rawGet(key: string): unknown {
        return provider.get(key);
    }

    function get(key: string) {
        return rawGet(key);
    }

    function getDisplayValue(key: string) {
        const pendingOp = pendingOps.get(key);
        return pendingOp ? pendingOp.optimisticValue : rawGet(key);
    }

    function getDisplayState(key: string) {
        const pendingOp = pendingOps.get(key);
        return {
            value: pendingOp ? pendingOp.optimisticValue : rawGet(key),
            pending: !!pendingOp,
            available: provider.isAvailable(key)
        };
    }

    function notify(detail: Change) {
        listeners.forEach((listener) => { try { listener(detail); } catch (_) {} });
        emit(CHANGE_EVENT, detail);
    }

    function set(key: string, value: unknown) {
        const activeProvider = provider;
        const gen = providerGeneration;
        const def = activeProvider === pageProvider ? DEFS[key] : null;
        const writable = activeProvider === pageProvider
            ? (!!def && !def.readOnly && typeof def.set === 'function' && activeProvider.isAvailable(key))
            : (typeof activeProvider.has !== 'function' || activeProvider.has(key));

        if (!writable) {
            return Promise.resolve(false).then(() => {
                notify({ key, value: get(key), requested: value, ok: false });
                return { ok: false };
            });
        }

        const hadActiveBackendReconcile = BACKEND_SYNC_KEYS.has(key) && (
            backendReconcileRetryTimers.has(key)
            || isReconcileEntryValid(key, backendReconcileInFlight.get(key))
        );
        const hadActiveScreenshotReconcile = key === 'screenshotLocalSave' && (
            screenshotLocalSaveReconcileRetryTimer !== null
            || isScreenshotRefreshEntryValid(screenshotLocalSaveRefreshInFlight)
        );
        const seq = nextOpSeq(key);
        const existingOp = pendingOps.get(key);
        const baseValue = existingOp ? existingOp.baseValue : rawGet(key);
        const addedDirtyKeys = existingOp ? existingOp.addedDirtyKeys : [];
        clearBackendReconcileRetry(key);
        // 新的本地写请求（seq+1）发起时，对后端同步键保留仅服务端对账标记（绝不重放旧 seq 的跨窗布尔值），
        // 若此前存在尚未完成的跨窗对账重试/在途回读，同样结转为 reconcileOnly 并在本次写入双失败时恢复重试。
        const prevDeferred = deferredExternalSync.get(key);
        if (prevDeferred) {
            if (BACKEND_SYNC_KEYS.has(key)) {
                deferredExternalSync.set(key, {
                    key: prevDeferred.key,
                    reconcileOnly: true,
                    sourceHydrated: prevDeferred.sourceHydrated,
                    opSeq: seq,
                    epoch: prevDeferred.epoch
                });
            } else {
                deferredExternalSync.delete(key);
            }
        } else if (hadActiveBackendReconcile) {
            deferredExternalSync.set(key, {
                key,
                reconcileOnly: true,
                sourceHydrated: true,
                opSeq: seq,
                epoch: externalSyncEpoch
            });
        }
        if (key === 'screenshotLocalSave') {
            if (screenshotLocalSaveDeferredRefresh) {
                screenshotLocalSaveDeferredRefresh = {
                    opSeq: seq,
                    epoch: screenshotLocalSaveDeferredRefresh.epoch,
                    reconcileOnly: true
                };
            } else if (hadActiveScreenshotReconcile) {
                screenshotLocalSaveDeferredRefresh = {
                    opSeq: seq,
                    epoch: externalSyncEpoch,
                    reconcileOnly: true
                };
            }
        }
        const op = {
            seq,
            optimisticValue: value,
            baseValue,
            addedDirtyKeys,
            reconciledEpoch: -1,
            terminal: false
        };
        pendingOps.set(key, op);

        if (activeProvider === pageProvider) {
            const keysToMark = [key];
            if (key === 'allowInterrupt') keysToMark.push('focusModeEnabled');
            else if (key === 'privacyMode') keysToMark.push('proactiveVisionEnabled');
            keysToMark.forEach((dirtyKey) => {
                if (!explicitDirtyKeys.has(dirtyKey)) {
                    explicitDirtyKeys.add(dirtyKey);
                    addedDirtyKeys.push(dirtyKey);
                }
            });
        }

        const opContext: WriteContext = {
            seq,
            baseValue,
            isCurrent: () => isCurrentOp(key, seq, gen),
            markReconciled: (epoch) => {
                if (isCurrentOp(key, seq, gen) && typeof epoch === 'number' && epoch > op.reconciledEpoch) {
                    op.reconciledEpoch = epoch;
                }
            },
            markTerminal: () => {
                if (isCurrentOp(key, seq, gen)) {
                    op.terminal = true;
                }
            },
            hasDeferredRefresh: () => !!(
                key === 'screenshotLocalSave'
                && screenshotLocalSaveDeferredRefresh
                && screenshotLocalSaveDeferredRefresh.opSeq === seq
                && !screenshotLocalSaveDeferredRefresh.reconcileOnly
                && screenshotLocalSaveDeferredRefresh.epoch > op.reconciledEpoch
            ),
            hasAnyDeferredRefresh: () => !!(
                key === 'screenshotLocalSave'
                && screenshotLocalSaveDeferredRefresh
                && screenshotLocalSaveDeferredRefresh.opSeq === seq
                && screenshotLocalSaveDeferredRefresh.epoch > op.reconciledEpoch
            )
        };

        let rawOutcome: MaybePromise<boolean>;
        try {
            rawOutcome = activeProvider.set(key, value, opContext);
        } catch (_) {
            rawOutcome = Promise.resolve(false);
        }

        const settle = (succeeded: boolean) => {
            // stale: true 表示本次调用已被同一键更新的请求取代，并非本次写入报错；
            // 调用方看到 result.stale === true 时应静默忽略，不要将其当作失败提示用户。
            if (!isCurrentOp(key, seq, gen)) {
                return { ok: false, stale: true };
            }
            pendingOps.delete(key);
            if (!succeeded && activeProvider === pageProvider && op.addedDirtyKeys.length > 0) {
                op.addedDirtyKeys.forEach((dirtyKey) => explicitDirtyKeys.delete(dirtyKey));
            }
            const result = { ok: succeeded };
            notify({ key, value: rawGet(key), requested: value, ok: result.ok });

            if (activeProvider === pageProvider) {
                if (key === 'screenshotLocalSave') {
                    const deferredRefresh = (
                        screenshotLocalSaveDeferredRefresh
                        && screenshotLocalSaveDeferredRefresh.opSeq === seq
                    ) ? screenshotLocalSaveDeferredRefresh : null;
                    screenshotLocalSaveDeferredRefresh = null;
                    // 仅当本次 op 内尚未在延迟标记之后完成权威 GET 对账且非 403 终态时补做一次 GET；
                    // 若是前序 seq 结转的 reconcileOnly 标记，仅在当前 seq 也失败时补做 GET 对账，
                    // 既避免两次 HTTP 500 滞留过期值，又避免最新写入成功后被早于它的通知干扰。
                    if (
                        deferredRefresh
                        && !op.terminal
                        && (!succeeded || !deferredRefresh.reconcileOnly)
                        && deferredRefresh.epoch > op.reconciledEpoch
                    ) {
                        handleCrossWindowScreenshotLocalSaveNotice(null, {
                            flushPendingBroadcast: true,
                            isPostSettleReplay: true
                        });
                    }
                }
                const rawDeferred = deferredExternalSync.get(key);
                if (rawDeferred) {
                    deferredExternalSync.delete(key);
                }
                const activeDeferred = (rawDeferred && rawDeferred.opSeq === seq) ? rawDeferred : null;
                if (BACKEND_SYNC_KEYS.has(key)) {
                    const hasUncoveredDeferred = !!activeDeferred && activeDeferred.epoch > op.reconciledEpoch;
                    if (hasUncoveredDeferred && (!succeeded || !activeDeferred.reconcileOnly)) {
                        if (succeeded) {
                            // 慢 POST 返回 200 期间他窗已落盘并广播：发起权威 GET 对账并广播服务端真值，
                            // 绝不盲广可能已被服务端覆写的本地值。
                            reconcileBackendSyncKeyAfterSettle(key, gen, seq, { broadcast: true, attempt: 0 });
                        } else {
                            // 本窗写入失败（含 seq1→seq2 均失败或先前对账重试被新写入取消后双失败）：
                            // 向服务端回读权威真值并恢复有界重试，绝不盲目重放旧序列中可能过期的跨窗布尔值。
                            reconcileBackendSyncKeyAfterSettle(key, gen, seq, {
                                broadcast: backendBroadcastPending.has(key),
                                attempt: 0
                            });
                        }
                    } else if (succeeded) {
                        backendBroadcastPending.delete(key);
                        const settledValue = rawGet(key);
                        if (typeof settledValue === 'boolean') {
                            publishCrossWindowBusPayload({
                                kind: STORE_SYNC_BUS_KIND,
                                hydrated: true,
                                explicitDirtyKeys: [key],
                                values: { [key]: settledValue }
                            });
                        }
                    }
                } else if (!succeeded && activeDeferred) {
                    applyExternalSync({
                        hydrated: activeDeferred.sourceHydrated,
                        explicitDirtyKeys: [activeDeferred.key],
                        values: { [activeDeferred.key]: activeDeferred.value }
                    });
                }
            }
            return result;
        };

        return Promise.resolve(rawOutcome).then(
            (ok) => settle(ok === true),
            () => settle(false)
        );
    }

    // 跨窗同步出站水合闸门：未水合窗只广播 explicitDirtyKeys，绝不带启动默认值整包覆盖服务端或他窗
    function buildSyncPayload(requestedKeys?: string[]): SyncPacket {
        const candidateKeys = Array.isArray(requestedKeys)
            ? requestedKeys
            : WINDOW_SHIM_KEYS.concat([
                'noiseReductionEnabled',
                'independentAsrEnabled',
                'voiceInputResourceOptimizationEnabled',
                'independentAsrProviderPreference',
                'subtitleEnabled',
                'userLanguage'
            ]);
        const values: Values = {};
        const dirtyList = Array.from(explicitDirtyKeys);
        const S = window.appState;
        candidateKeys.forEach((key) => {
            if (typeof key !== 'string' || !key) return;
            if (!hydrated && !explicitDirtyKeys.has(key)) return;
            if (S && !(S === boundAppState && boundAppStateKeys.has(key)) && hasOwn(S, key)) {
                values[key] = S[key];
            } else if (hasOwn(canonicalState, key)) {
                values[key] = canonicalState[key];
            } else if (provider === pageProvider && pageProvider.has(key) && !(DEFS[key] && DEFS[key].readOnly)) {
                const current = get(key);
                if (current !== undefined) values[key] = current;
            }
        });
        return {
            hydrated: hydrated === true,
            explicitDirtyKeys: dirtyList,
            values
        };
    }

    // 跨窗同步入站水合闸门：源窗未水合时仅采纳其 explicitDirtyKeys，且绝不覆盖本窗 pendingOps 在途键
    function applyExternalSync(packet: SyncPacket) {
        const appliedKeys: string[] = [];
        const skippedKeys: string[] = [];
        const asyncReconciledKeys = new Set<string>();
        if (!packet || typeof packet !== 'object' || !packet.values || typeof packet.values !== 'object') {
            return { appliedKeys, skippedKeys };
        }
        const sourceHydrated = packet.hydrated === true;
        const allowedKeys = sourceHydrated
            ? null
            : new Set(Array.isArray(packet.explicitDirtyKeys) ? packet.explicitDirtyKeys : []);
        const incomingKeys = Object.keys(packet.values);
        const bumpExternalSyncEpochForKey = (targetKey: string) => {
            externalSyncEpoch += 1;
            externalSyncKeyEpochs.set(targetKey, externalSyncEpoch);
            if (targetKey === 'focusModeEnabled') externalSyncKeyEpochs.set('allowInterrupt', externalSyncEpoch);
            else if (targetKey === 'allowInterrupt') externalSyncKeyEpochs.set('focusModeEnabled', externalSyncEpoch);
            else if (targetKey === 'proactiveVisionEnabled') externalSyncKeyEpochs.set('privacyMode', externalSyncEpoch);
            else if (targetKey === 'privacyMode') externalSyncKeyEpochs.set('proactiveVisionEnabled', externalSyncEpoch);
        };
        const queueDeferredForPending = (pendingKey: string, incomingKey: string, incomingValue: unknown) => {
            const pendingOp = pendingOps.get(pendingKey);
            if (!pendingOp) return false;
            bumpExternalSyncEpochForKey(pendingKey);
            deferredExternalSync.set(pendingKey, {
                key: incomingKey,
                value: incomingValue,
                reconcileOnly: false,
                sourceHydrated,
                opSeq: pendingOp.seq,
                epoch: externalSyncEpoch
            });
            return true;
        };
        incomingKeys.forEach((key) => {
            if (allowedKeys && !allowedKeys.has(key)) {
                skippedKeys.push(key);
                return;
            }
            if (queueDeferredForPending(key, key, packet.values[key])) {
                skippedKeys.push(key);
                return;
            }
            if (key === 'allowInterrupt') {
                if (queueDeferredForPending('focusModeEnabled', key, packet.values[key])) {
                    skippedKeys.push(key);
                    return;
                }
                bumpExternalSyncEpochForKey('allowInterrupt');
                writeCanonical('focusModeEnabled', packet.values[key] !== true, true);
                appliedKeys.push(key);
                return;
            }
            if (key === 'privacyMode') {
                if (queueDeferredForPending('proactiveVisionEnabled', key, packet.values[key])) {
                    skippedKeys.push(key);
                    return;
                }
                bumpExternalSyncEpochForKey('privacyMode');
                writeCanonical('proactiveVisionEnabled', packet.values[key] !== true, true);
                appliedKeys.push(key);
                return;
            }
            if (key === 'focusModeEnabled' && queueDeferredForPending('allowInterrupt', key, packet.values[key])) {
                skippedKeys.push(key);
                return;
            }
            if (key === 'proactiveVisionEnabled' && queueDeferredForPending('privacyMode', key, packet.values[key])) {
                skippedKeys.push(key);
                return;
            }
            const def = DEFS[key];
            if (def && def.readOnly) {
                skippedKeys.push(key);
                return;
            }
            if (BACKEND_SYNC_KEYS.has(key)) {
                if (typeof packet.values[key] !== 'boolean') {
                    skippedKeys.push(key);
                    return;
                }
                bumpExternalSyncEpochForKey(key);
                if (provider === pageProvider && typeof fetch === 'function') {
                    // 后端专属开关与 screenshotLocalSave 对称：跨窗总线消息仅作为服务端权威回读触发器，
                    // 防止乱序迟到的旧提交回包覆写已落盘的新状态（不二次回播）。
                    reconcileBackendSyncKeyAfterSettle(
                        key,
                        providerGeneration,
                        keySeqCounters.get(key) || 0,
                        { broadcast: false, attempt: 0 }
                    );
                    asyncReconciledKeys.add(key);
                } else {
                    backendCache[key] = packet.values[key];
                }
                appliedKeys.push(key);
                return;
            }
            const isCanonicalWindowKey = WINDOW_SHIM_KEYS.indexOf(key) !== -1;
            const isStateKey = boundAppStateKeys.has(key)
                || key === 'noiseReductionEnabled'
                || key === 'independentAsrEnabled'
                || key === 'voiceInputResourceOptimizationEnabled'
                || key === 'independentAsrProviderPreference'
                || key === 'subtitleEnabled'
                || key === 'userLanguage';
            if (!isCanonicalWindowKey && !isStateKey) {
                skippedKeys.push(key);
                return;
            }
            bumpExternalSyncEpochForKey(key);
            writeCanonical(key, packet.values[key], WINDOW_STATE_SYNC_KEYS.has(key) || isStateKey);
            appliedKeys.push(key);
        });
        if (provider === pageProvider && appliedKeys.length > 0) {
            const notifiedKeys = new Set<string>();
            const emitExternal = (targetKey: string) => {
                if (!targetKey || notifiedKeys.has(targetKey)) return;
                notifiedKeys.add(targetKey);
                notify({ key: targetKey, value: getDisplayValue(targetKey), ok: true, external: true });
            };
            appliedKeys.forEach((key) => {
                if (asyncReconciledKeys.has(key)) return;
                const notifyKey = key === 'focusModeEnabled' ? 'allowInterrupt' : key;
                emitExternal(notifyKey);
                if (key === 'proactiveVisionEnabled') {
                    emitExternal('privacyMode');
                } else if (key === 'privacyMode') {
                    emitExternal('proactiveVisionEnabled');
                }
            });
        }
        return { appliedKeys, skippedKeys };
    }

    // 有几项的值是别的模块管的，它们变了会发自己的事件：转成读写层的「变了」，界面只用听一处。
    // 对话设置从服务器、别的窗口同步过来以后哪几项变了说不准，按「全部重画」处理
    const externalEvents: [string, (string | null)[]][] = [
        ['live2d-model-ready', ['avatarKind']],
        ['vrm-model-loaded', ['avatarKind']],
        ['mmd-model-loaded', ['avatarKind']],
        ['neko:autostart-status-changed', ['autostartEnabled', 'autostartSupported']],
        ['neko:widget-mode-state-changed', ['edgePeekEnabled', 'edgePeekStealthEnabled']],
        ['neko:core-api-capability-changed', ['asrState']],
        ['neko-power-entry-visibility-changed', ['powerEntryHidden']],
        // 串门的发布总闸探完了：串门那几项「可不可用」变了
        ['neko-visit-availability-changed', ['visitEnabled', 'visitVoiceEnabled']],
        // 配色换了（日夜一换配色也跟着换）、登记表多了一套
        ['neko-palette-changed', ['palette', 'paletteOptions', 'theme']],
        ['neko:conversation-settings-hydrated', [null]]
    ];
    externalEvents.forEach(([type, keys]) => {
        window.addEventListener(type, () => {
            if (type === 'neko:conversation-settings-hydrated') {
                hydrated = true;
            }
            if (provider !== pageProvider) return;
            keys.forEach((key) => notify({ key, value: key ? getDisplayValue(key) : undefined, ok: true, external: true }));
        });
    });

    window.addEventListener('neko-screenshot-local-save-changed', (event: Event & { detail?: { enabled?: boolean } }) => {
        if (provider !== pageProvider || emittingScreenshotEvent) return;
        const detail = event && event.detail;
        if (detail && typeof detail.enabled === 'boolean' && !pendingOps.has('screenshotLocalSave')) {
            screenshotLocalSaveCache.refreshSeq++;
            screenshotLocalSaveCache.available = true;
            screenshotLocalSaveCache.enabled = detail.enabled === true;
            screenshotLocalSaveCache.hydrated = true;
            screenshotLocalSaveReconcileNotifyPending = false;
        }
        notify({ key: 'screenshotLocalSave', value: getDisplayValue('screenshotLocalSave'), ok: true, external: true });
    });

    // 跨窗口截图本地保存变更：只作为重新探测触发器，不凭跨窗口消息直接将本窗口标记为可用；
    // 若本窗该键正在 pending，记下延迟刷新标记，待本窗请求 settle 后补做一次权威 GET 对账。
    function handleCrossWindowScreenshotLocalSaveNotice(noticeId: string | null, options?: ScreenshotRetry) {
        if (provider !== pageProvider) return;
        if (!rememberScreenshotNoticeId(noticeId)) return;
        const opts = options && typeof options === 'object' ? options : {};
        const isPostSettleReplay = !!opts.isPostSettleReplay;
        const attempt = typeof opts.attempt === 'number' && opts.attempt >= 0 ? opts.attempt : 0;
        if (!isPostSettleReplay) {
            externalSyncEpoch += 1;
            externalSyncKeyEpochs.set('screenshotLocalSave', externalSyncEpoch);
        }
        if (pendingOps.has('screenshotLocalSave')) {
            const pendingOp = pendingOps.get('screenshotLocalSave');
            screenshotLocalSaveDeferredRefresh = {
                opSeq: pendingOp ? pendingOp.seq : 0,
                epoch: externalSyncEpoch,
                reconcileOnly: false
            };
            return;
        }
        clearScreenshotLocalSaveReconcileRetry();
        screenshotLocalSaveReconcileNotifyPending = true;
        const genAtStart = providerGeneration;
        const seqAtStart = keySeqCounters.get('screenshotLocalSave') || 0;
        const epochAtStart = externalSyncKeyEpochs.get('screenshotLocalSave') || 0;
        refreshScreenshotLocalSaveInternal().then((res) => {
            if (flushPendingScreenshotBroadcastIfReady(res, genAtStart, seqAtStart, epochAtStart)) {
                return;
            }
            if (
                res
                && res.failed === true
                && provider === pageProvider
                && genAtStart === providerGeneration
                && !pendingOps.has('screenshotLocalSave')
                && (keySeqCounters.get('screenshotLocalSave') || 0) === seqAtStart
                && (externalSyncKeyEpochs.get('screenshotLocalSave') || 0) === epochAtStart
            ) {
                backendWriteUncertain.add('screenshotLocalSave');
                if (attempt < BACKEND_RECONCILE_MAX_RETRIES) {
                    const delayMs = BACKEND_RECONCILE_RETRY_DELAYS_MS[attempt] || 4000;
                    const timer = setTimeout(() => {
                        if (screenshotLocalSaveReconcileRetryTimer === timer) {
                            screenshotLocalSaveReconcileRetryTimer = null;
                        }
                        if (
                            provider !== pageProvider
                            || genAtStart !== providerGeneration
                            || pendingOps.has('screenshotLocalSave')
                            || (keySeqCounters.get('screenshotLocalSave') || 0) !== seqAtStart
                            || (externalSyncKeyEpochs.get('screenshotLocalSave') || 0) !== epochAtStart
                        ) {
                            return;
                        }
                        handleCrossWindowScreenshotLocalSaveNotice(null, {
                            isPostSettleReplay: true,
                            attempt: attempt + 1
                        });
                    }, delayMs);
                    if (timer && typeof timer.unref === 'function') {
                        timer.unref();
                    }
                    screenshotLocalSaveReconcileRetryTimer = timer;
                }
            }
        }, () => {});
    }

    function handleCrossWindowBusMessage(envelope: SyncEnvelope) {
        if (provider !== pageProvider) return;
        const payload = envelope && envelope.payload;
        if (!payload || typeof payload !== 'object') return;
        if (payload.kind === SCREENSHOT_SYNC_BUS_KIND) {
            handleCrossWindowScreenshotLocalSaveNotice(payload.noticeId || null);
            return;
        }
        if (payload.kind === STORE_SYNC_BUS_KIND) {
            applyExternalSync(payload);
        }
    }

    function connectCrossWindowBus(explicitBus?: SettingsBus): SettingsBus | null {
        const candidate = explicitBus || (
            window.nekoCrossWindowBus && typeof window.nekoCrossWindowBus.subscribe === 'function'
                ? window.nekoCrossWindowBus
                : null
        );
        if (!candidate) {
            if (
                !crossWindowBusDomReadyBound
                && typeof document !== 'undefined'
                && document
                && document.readyState === 'loading'
                && typeof document.addEventListener === 'function'
            ) {
                crossWindowBusDomReadyBound = true;
                document.addEventListener('DOMContentLoaded', () => {
                    connectCrossWindowBus();
                }, { once: true });
            }
            return null;
        }
        if (candidate === boundCrossWindowBus) {
            return boundCrossWindowBus;
        }
        if (typeof unsubscribeCrossWindowBus === 'function') {
            try { unsubscribeCrossWindowBus(); } catch (_) {}
            unsubscribeCrossWindowBus = null;
        }
        try {
            unsubscribeCrossWindowBus = candidate.subscribe(SETTINGS_SYNC_BUS_TOPIC, handleCrossWindowBusMessage);
            boundCrossWindowBus = candidate;
        } catch (_) {
            boundCrossWindowBus = null;
            unsubscribeCrossWindowBus = null;
        }
        return boundCrossWindowBus;
    }

    function publishCrossWindowBusPayload(payload: SyncMessage): PublishResult {
        const bus = connectCrossWindowBus();
        if (!bus || typeof bus.publish !== 'function') {
            return { ok: false, reason: 'bus-unavailable' };
        }
        try {
            return bus.publish(SETTINGS_SYNC_BUS_TOPIC, payload, { targetScope: 'others' });
        } catch (_) {
            return { ok: false, reason: 'bus-publish-failed' };
        }
    }

    function publishCrossWindowSync(requestedKeys?: string[]): PublishResult {
        const payload = buildSyncPayload(requestedKeys);
        if (Object.keys(payload.values).length === 0) {
            return { ok: false, reason: 'empty-payload', payload };
        }
        return publishCrossWindowBusPayload({
            kind: STORE_SYNC_BUS_KIND,
            hydrated: payload.hydrated,
            explicitDirtyKeys: payload.explicitDirtyKeys,
            values: payload.values
        });
    }

    window.addEventListener('storage', (event) => {
        if (provider !== pageProvider) return;
        if (event && (event.key === PRESENCE_STORAGE_KEY || event.key === null)) {
            const next = readPresenceEnabled();
            if (next !== presenceEnabled) {
                presenceEnabled = next;
                notify({ key: 'live2dPresenceEnabled', value: next, ok: true, external: true });
            }
            return;
        }
        if (!event || event.key !== SCREENSHOT_LOCAL_SAVE_STORAGE_SYNC_KEY) return;
        let noticeId: string | null = null;
        if (typeof event.newValue === 'string' && event.newValue) {
            try {
                const parsed: { noticeId?: unknown } | null = JSON.parse(event.newValue);
                if (parsed && typeof parsed.noticeId === 'string') {
                    noticeId = parsed.noticeId;
                }
            } catch (_) {}
        }
        handleCrossWindowScreenshotLocalSaveNotice(noticeId);
    });

    connectCrossWindowBus();

    window.NekoSettingsStore = {
        CHANGE_EVENT,
        SETTINGS_SYNC_BUS_TOPIC,
        WINDOW_SHIM_KEYS,
        get provider() { return provider.name; },
        get hydrated() { return hydrated; },
        keys: () => provider.keys(),
        has: (key) => provider.has(key),
        isAvailable: (key) => provider.isAvailable(key),
        settlesLater: (key) => (typeof provider.settlesLater === 'function' ? provider.settlesLater(key) === true : false),
        get,
        getDisplayState,
        isPending: (key) => pendingOps.has(key),
        getPendingKeys: () => Array.from(pendingOps.keys()),
        getPendingOp: (key) => {
            const op = pendingOps.get(key);
            return op ? { seq: op.seq, optimisticValue: op.optimisticValue, baseValue: op.baseValue } : null;
        },
        isHydrated: () => hydrated === true,
        markHydrated: (flag) => { hydrated = flag !== false; },
        getExplicitDirtyKeys: () => Array.from(explicitDirtyKeys),
        markExplicitDirty,
        clearExplicitDirtyKeys: (keys) => {
            if (Array.isArray(keys)) keys.forEach((k) => explicitDirtyKeys.delete(k));
            else explicitDirtyKeys.clear();
        },
        buildSyncPayload,
        applyExternalSync,
        connectCrossWindowBus,
        publishCrossWindowSync,
        refreshScreenshotLocalSave,
        bindAppState,
        bindPersistenceBridge: (bridge) => {
            persistenceBridge = bridge || null;
            connectCrossWindowBus();
        },
        getPersistenceBridge: () => persistenceBridge,
        requestDebouncedSave,
        flushSave,
        cancelDebouncedSave,
        preview: (key, value) => { if (typeof provider.preview === 'function') provider.preview(key, value); },
        set,
        read: () => {
            const genAtStart = providerGeneration;
            const seqAtStart = new Map(keySeqCounters);
            const epochAtStart = new Map(externalSyncKeyEpochs);
            const committedSeqAtStart = new Map(backendCommittedRefreshSeq);
            const pendingAtStart = new Set(pendingOps.keys());
            return Promise.resolve(provider.read()).then((snapshot) => {
                if (snapshot && typeof snapshot === 'object' && genAtStart === providerGeneration) {
                    const touched = new Set(pendingAtStart);
                    pendingOps.forEach((_, key) => touched.add(key));
                    keySeqCounters.forEach((seq, key) => {
                        if (seq !== (seqAtStart.get(key) || 0)) touched.add(key);
                    });
                    externalSyncKeyEpochs.forEach((epoch, key) => {
                        if (epoch !== (epochAtStart.get(key) || 0)) touched.add(key);
                    });
                    backendCommittedRefreshSeq.forEach((cSeq, key) => {
                        if (cSeq !== (committedSeqAtStart.get(key) || 0)) touched.add(key);
                    });
                    touched.forEach((key) => {
                        if (hasOwn(snapshot, key) || (provider && typeof provider.has === 'function' && provider.has(key))) {
                            snapshot[key] = getDisplayValue(key);
                        }
                    });
                }
                return snapshot;
            });
        },
        subscribe: (listener) => {
            listeners.add(listener);
            return () => listeners.delete(listener);
        },
        // 不是「改一个值」的事（恢复默认模型、登录、保存一组快捷键、重启）：来源提供了才能做，没提供的界面不显示。
        // 返回 Promise<{ ok, ... }>，多出来的字段是这件事自己的答复（比如冲突的是哪个键）
        canRun: (action) => typeof provider.canRun === 'function' && provider.canRun(action) === true,
        run: (action, payload) => {
            if (typeof provider.run !== 'function') return Promise.resolve({ ok: false });
            let outcome: MaybePromise<SettingOutcome>;
            try { outcome = provider.run(action, payload); } catch (_) { return Promise.resolve({ ok: false }); }
            return Promise.resolve(outcome).then(
                (answer) => (answer && typeof answer === 'object' ? { ...answer, ok: answer.ok !== false } : { ok: answer !== false }),
                () => ({ ok: false })
            );
        },
        // 来源那边说的一次性的话（保存端口后探测自定义地址不通、重启没成）：不是哪个键的值，只转给在听的界面。
        // notice 是 { type, ... }；没人在听就丢掉，不攒着
        notifyNotice: (notice) => {
            if (!notice || typeof notice !== 'object' || typeof notice.type !== 'string') return;
            noticeListeners.forEach((listener) => { try { listener(notice); } catch (_) {} });
        },
        onNotice: (listener) => {
            if (typeof listener !== 'function') return () => {};
            noticeListeners.add(listener);
            return () => { noticeListeners.delete(listener); };
        },
        // 别处改了值（别的窗口、她自己改的设置），告诉界面重画
        notifyExternalChange: (key) => notify({ key: key || null, value: key ? getDisplayValue(key) : undefined, ok: true, external: true }),
        bindManager: (manager) => { boundManager = manager || null; },
        // 换一种「值从哪来」。next 的样子和上面的 pageProvider 一样：name、keys、has、isAvailable、get、set、read
        //（preview、settlesLater 可以没有；canRun、run 有了才能做「不是改一个值」的那些事）
        use: (next) => {
            providerGeneration += 1;
            clearBackendReconcileRetry();
            pendingOps.clear();
            deferredExternalSync.clear();
            externalSyncKeyEpochs.clear();
            backendReconcileInFlight.clear();
            backendBroadcastPending.clear();
            backendWriteUncertain.clear();
            backendRefreshSeq.clear();
            backendMinValidRefreshSeq.clear();
            backendCommittedRefreshSeq.clear();
            screenshotLocalSaveDeferredRefresh = null;
            screenshotLocalSaveRefreshInFlight = null;
            screenshotLocalSaveBroadcastPending = false;
            screenshotLocalSaveBroadcastNeedsReconcile = false;
            screenshotLocalSaveReconcileNotifyPending = false;
            provider = next || pageProvider;
            notify({ key: null, ok: true, external: true });
        },
        pageProvider
    };
}
