/**
 * app-screen.ts — Screen sharing, video streaming, and desktop source selector
 *
 * Extracted from the monolithic app.js.
 * Publishes the existing window globals when the host initializes this domain.
 *
 * Exports: window.appScreen
 * Backward-compat globals:
 *   window.startScreenSharing, window.stopScreenSharing,
 *   window.switchScreenSharing, window.switchMicCapture,
 *   window.selectScreenSource, window.getSelectedScreenSourceId,
 *   window.renderFloatingScreenSourceList
 */
import type { MaskHint } from './capture-mask-contract';
import type {
    AcquireOptions, BackendScreenshot, CaptureFallback, CaptureType, ControlUpdate, FrameMaskOptions,
    NativeImage, RememberedCapture, RememberedSource, RenderOptions, ScreenHost, ScreenModule, ScreenPopup,
    ScreenProvider, ScreenSource, ShareStart, ShareStopOptions, SourceId, SourceMeta, SourceQuery,
    StreamMessage, ValidationResult,
} from './screen-contract';

declare const window: Omit<Window, keyof ScreenHost> & ScreenHost;

interface DesktopStreamOptions {
    audio: false;
    video: {
        mandatory: { chromeMediaSource: 'desktop'; chromeMediaSourceId: string; maxFrameRate: number };
    };
}
declare const navigator: Navigator & {
    mediaDevices: { getUserMedia(options: DesktopStreamOptions): Promise<MediaStream> };
};
type NativeCapture = { provider: ScreenProvider; sourceId: string };
type SourceIndex = number | null;
type SourceChange = { notifyBackend?: boolean };
type TitleRefresh = { partial?: boolean };
type SourceSelection = { force?: boolean };
type BrowserCapture = { readOnly?: boolean };
type ChooseSource = { available: boolean; currentIds: Set<string> | null; source: ScreenSource | null };
type SourcePreview = { host: HTMLElement; source: ScreenSource };
type DesktopCaptureError = { name?: string; message?: string };
type SourceCard = HTMLElement & { _nekoRenameNeedsConfirm?: boolean; _nekoRenameAcknowledged?: boolean };
type PickerConstraints = DisplayMediaStreamOptions & {
    video: MediaTrackConstraints & { cursor?: 'always' | 'motion' | 'never' };
};

export function init(): void {
    'use strict';

    const mod = {} as ScreenModule;
    const S = window.appState;
    const C = window.appConst;
    const safeT = window.safeT;
    const isMobile = window.appUtils.isMobile;
    const SCREEN_SOURCE_TITLE_MATCH_ENABLED_KEY = 'screenSourceTitleMatchEnabled';
    const SCREEN_SOURCE_WINDOW_TITLE_KEY = 'selectedScreenWindowTitle';
    // { id, screenIndex?, name? }：只在 id 与当前选中源一致时有效，漏更新的写入点
    // 最多让设置行退回通用文案，不会显示成别的来源名称。窗口标题 name 只在开启
    // 「记住窗口」时才写入，与 selectedScreenWindowTitle 受同一个开关约束。
    const SCREEN_SOURCE_LABEL_KEY = 'selectedScreenSourceLabel';
    const MAX_REMEMBERED_WINDOW_TITLE_LENGTH = 512;
    const screenCaptureStreamSources = new WeakMap<MediaStream, string>();
    window.getScreenCaptureStreamSourceId = stream => screenCaptureStreamSources.get(stream);
    var screenSourceSelectionGeneration = 0;
    window.getScreenSourceSelectionGeneration = () => screenSourceSelectionGeneration;
    var explicitScreenSourceSelectionGeneration: number | null = null;
    // 来源列表里最近一次点击的令牌：所有列表（宠物窗口菜单、设置面板等）共用，
    // 后点的那次让更早、还在确认来源是否存在的点击作废。
    var latestScreenSourceClickToken: object | null = null;
    // 选择被改成某个来源（不含清空）的次数。进行中的点选据此判断期间有没有
    // 出现更新的选择；后台只是清空选择时不推进，不会作废用户的点击。
    var screenSourceChoiceGeneration = 0;
    // 来源列表里还在确认来源是否存在的点选：开始分享前等它们结束，免得先拿
    // 上一个来源（或默认的整块屏幕）开播，再被晚到的选择切走。
    var pendingScreenSourceValidations = new Set<Promise<ValidationResult>>();
    // 最近一次点选（latestScreenSourceClickToken 对应的那次）的确认结果。
    var latestScreenSourceClickOutcome: ValidationResult | null = null;

    // 返回的 release(outcome)：'committed' 这次点击选中了来源；'rejected' 来源
    // 不在或需要用户再确认一次；'superseded' 被更新的点击或选择取代。
    function holdScreenShareStartForSourceValidation(clickToken: object) {
        var resolveValidation: (outcome: ValidationResult) => void;
        var validation = new Promise<ValidationResult>(function (resolve) { resolveValidation = resolve; });
        pendingScreenSourceValidations.add(validation);
        var released = false;
        return function (outcome?: ValidationResult) {
            if (released) return;
            released = true;
            outcome = outcome || 'superseded';
            if (latestScreenSourceClickToken === clickToken) {
                latestScreenSourceClickOutcome = outcome;
            }
            pendingScreenSourceValidations.delete(validation);
            resolveValidation(outcome);
        };
    }
    var explicitScreenSourceSelectionTitle: string | null = null;

    // 调用方先写好 S.selectedScreenSourceId 再调用。
    // options.notifyBackend === false: the same window found again under a
    // new ID (remembered title, unique match) -- no notice to the backend.
    function markScreenSourceSelectionChanged(options?: SourceChange) {
        screenSourceSelectionGeneration += 1;
        if (S.selectedScreenSourceId) screenSourceChoiceGeneration += 1;
        explicitScreenSourceSelectionGeneration = null;
        explicitScreenSourceSelectionTitle = null;
        // The backend may hold evidence of the former source (a screen-read
        // reply's frames, window list and snapshot ids) and send it on before
        // it asks here again. This message moves its revocation epoch, so
        // that evidence is released; like a shared-tab switch, it also stops
        // proactive rounds in flight from using the screen. A remap by the
        // remembered title is the same window under a new ID: the notice
        // would void the very screenshot a proactive round is waiting for.
        if (options && options.notifyBackend === false) return;
        notifyScreenScopeChanged();
    }

    // Moves the backend's revocation epoch: screen evidence of an earlier
    // scope (a screen-read reply's frames, window list and snapshot ids) is
    // released, and proactive rounds in flight stop using the screen.
    function notifyScreenScopeChanged() {
        try {
            if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                S.socket.send(JSON.stringify({ action: 'proactive_vision_invalidate' }));
            }
        } catch (_) { }
    }

    function markCurrentScreenSourceSelectionExplicit(sourceTitle?: string) {
        explicitScreenSourceSelectionGeneration = screenSourceSelectionGeneration;
        explicitScreenSourceSelectionTitle = normalizeScreenSourceTitle(sourceTitle);
    }

    function isCurrentScreenSourceSelectionExplicit(source: ScreenSource) {
        var normalizedExplicitTitle = normalizeScreenSourceTitle(
            explicitScreenSourceSelectionTitle
        );
        return explicitScreenSourceSelectionGeneration === screenSourceSelectionGeneration
            && !!normalizedExplicitTitle
            && normalizedExplicitTitle === normalizeScreenSourceTitle(source && source.name);
    }

    function currentExplicitScreenSourceSelectionMatches(expectedTitle: string) {
        var normalizedExplicitTitle = normalizeScreenSourceTitle(
            explicitScreenSourceSelectionTitle
        );
        var normalizedExpectedTitle = normalizeScreenSourceTitle(expectedTitle);
        return explicitScreenSourceSelectionGeneration === screenSourceSelectionGeneration
            && typeof S.selectedScreenSourceId === 'string'
            && S.selectedScreenSourceId.startsWith('window:')
            && !!normalizedExplicitTitle
            && (!normalizedExpectedTitle
                || normalizedExplicitTitle === normalizedExpectedTitle);
    }

    function normalizeScreenSourceTitle(value: unknown) {
        return String(value || '').normalize('NFC').trim().replace(/\s+/g, ' ').toLowerCase();
    }

    function isScreenSourceTitleMatchEnabled() {
        try {
            return localStorage.getItem(SCREEN_SOURCE_TITLE_MATCH_ENABLED_KEY) === 'true';
        } catch (_) {
            return false;
        }
    }

    function readRememberedWindowTitle() {
        try {
            var title = localStorage.getItem(SCREEN_SOURCE_WINDOW_TITLE_KEY) || '';
            if (!title || title.length > MAX_REMEMBERED_WINDOW_TITLE_LENGTH) return '';
            return title;
        } catch (_) {
            return '';
        }
    }

    function storeRememberedWindowTitle(title?: SourceId) {
        try {
            var value = String(title || '').trim();
            if (!value || value.length > MAX_REMEMBERED_WINDOW_TITLE_LENGTH) {
                localStorage.removeItem(SCREEN_SOURCE_WINDOW_TITLE_KEY);
                return false;
            }
            localStorage.setItem(SCREEN_SOURCE_WINDOW_TITLE_KEY, value);
            return true;
        } catch (error) {
            console.warn('[屏幕源] 无法保存窗口标题:', error);
            return false;
        }
    }

    function clearRememberedWindowTitle() {
        try { localStorage.removeItem(SCREEN_SOURCE_WINDOW_TITLE_KEY); } catch (_) { }
    }

    function updateScreenSourceTitleMatchToggleState() {
        var enabled = isScreenSourceTitleMatchEnabled();
        document.querySelectorAll<HTMLInputElement>('.neko-screen-source-title-match-toggle').forEach(function (input) {
            input.checked = enabled;
            input.dispatchEvent(new CustomEvent('neko:toggle-visual-sync'));
        });
    }

    function rememberCurrentlySelectedWindowFromDom() {
        var selectedId = S.selectedScreenSourceId;
        if (!selectedId || !selectedId.startsWith('window:')) return;
        if (!currentExplicitScreenSourceSelectionMatches('')) return;
        var options = document.querySelectorAll<HTMLElement>('.screen-source-option');
        for (var i = 0; i < options.length; i += 1) {
            if (options[i].dataset.sourceId === selectedId
                && options[i].getClientRects().length > 0) {
                storeRememberedWindowTitle(options[i].dataset.sourceName || '');
                return;
            }
        }
        storeRememberedWindowTitle(explicitScreenSourceSelectionTitle);
    }

    function setScreenSourceTitleMatchEnabled(enabled: boolean) {
        try {
            if (enabled) {
                localStorage.setItem(SCREEN_SOURCE_TITLE_MATCH_ENABLED_KEY, 'true');
            } else {
                localStorage.removeItem(SCREEN_SOURCE_TITLE_MATCH_ENABLED_KEY);
            }
        } catch (error) {
            console.warn('[屏幕源] 无法保存标题匹配设置:', error);
        }
        if (enabled) {
            rememberCurrentlySelectedWindowFromDom();
        } else {
            clearRememberedWindowTitle();
        }
        syncPersistedScreenSourceTitle();
        // 本窗口收不到自己写入的 storage 事件，关掉开关后标题可能退回「窗口」。
        notifyScreenSourceChanged();
        updateScreenSourceTitleMatchToggleState();
    }

    window.isScreenSourceTitleMatchEnabled = isScreenSourceTitleMatchEnabled;
    window.setScreenSourceTitleMatchEnabled = setScreenSourceTitleMatchEnabled;

    function resolveDesktopCaptureProvider() {
        return typeof window.getDesktopCaptureProvider === 'function'
            ? window.getDesktopCaptureProvider()
            : null;
    }

    function isNativeFrameProvider(provider: ScreenProvider | null): provider is ScreenProvider & { nativeFrameCapture: true } {
        return !!(provider && provider.nativeFrameCapture
            && typeof provider.captureSourceAsDataUrl === 'function');
    }

    // 归一化逻辑在 desktop-capture-provider.js：旧版桌面端没有声明标志时按平台推断。
    // 两个函数来自同一个脚本，没有它就不会有 provider。
    function desktopSourceEnumerationMayPrompt(provider: ScreenProvider | null) {
        return window.desktopSourceEnumerationMayPrompt(provider) === true;
    }

    async function requestWindowsGraphicsCaptureFallback(provider: ScreenProvider | null, error: unknown, sourceId: SourceId) {
        if (!provider || typeof provider.requestWindowsGraphicsCaptureFallback !== 'function') {
            return null;
        }
        try {
            return await provider.requestWindowsGraphicsCaptureFallback({
                name: String((error as DesktopCaptureError | null)?.name || ''),
                message: String((error as DesktopCaptureError | null)?.message || ''),
                deferRestartUntilConfirmed: true,
                sourceType: typeof sourceId === 'string' && sourceId.startsWith('window:')
                    ? 'window'
                    : 'screen'
            });
        } catch (fallbackRequestError) {
            console.warn('[屏幕源] 请求 Windows Graphics Capture 兼容模式失败:', fallbackRequestError);
            return null;
        }
    }

    async function confirmWindowsGraphicsCaptureFallback(provider: ScreenProvider | null, fallback: CaptureFallback | null): Promise<CaptureFallback | null> {
        if (!fallback || fallback.restartApproved !== true || !fallback.restartToken
            || !provider || typeof provider.restartWindowsGraphicsCaptureFallback !== 'function') {
            return fallback;
        }
        try {
            return await provider.restartWindowsGraphicsCaptureFallback(fallback.restartToken);
        } catch (restartError) {
            console.warn('[屏幕源] 确认 Windows Graphics Capture 兼容模式重启失败:', restartError);
            return {
                prompted: false,
                restarting: false,
                reason: 'restart-confirmation-failed'
            };
        }
    }

    function hasVisibleModelSurface() {
        var modelContainerIds = [
            'live2d-container',
            'vrm-container',
            'mmd-container',
            'pngtuber-container'
        ];
        for (var i = 0; i < modelContainerIds.length; i += 1) {
            var container = document.getElementById(modelContainerIds[i]);
            if (!container || container.classList.contains('hidden') || container.classList.contains('minimized')) {
                continue;
            }
            var computed = typeof window.getComputedStyle === 'function' ? getComputedStyle(container) : null;
            if (container.style.display === 'none' || (computed && computed.display === 'none')) continue;
            if (container.style.visibility === 'hidden' || (computed && computed.visibility === 'hidden')) continue;
            return true;
        }
        return false;
    }

    async function ensureModelVisibleForScreenSharing() {
        // 屏幕分享不应改变当前模型/毛线球状态。只有模型确实没有可见容器时，
        // 才执行历史兼容的恢复逻辑，避免 showCurrentModel 重新触发视口和边界同步。
        if (hasVisibleModelSurface() || typeof window.showCurrentModel !== 'function') return;
        await window.showCurrentModel();
    }

    var nativeCaptureGeneration = 0;
    var activeNativeCaptureSourceId: string | null = null;

    // ======================== DOM refs (lazy, filled on first use) ========================
    function dom(id: string) {
        return document.getElementById(id) as HTMLButtonElement | null;
    }
    function screenButton()       { return dom('screenButton'); }
    function micButton()          { return dom('micButton'); }
    function muteButton()         { return dom('muteButton'); }
    function stopButton()         { return dom('stopButton'); }
    function resetSessionButton() { return dom('resetSessionButton'); }

    function isScreenControlActive() {
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.isScreenSharing === 'function') {
            return sessionControl.isScreenSharing();
        }
        var screen = screenButton();
        return !!(screen && screen.classList && screen.classList.contains('active'));
    }

    function isStopControlDisabled() {
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.isStopDisabled === 'function') {
            return sessionControl.isStopDisabled();
        }
        var stop = stopButton();
        return !stop || !!stop.disabled;
    }

    function isMuteControlDisabled() {
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.isMuteDisabled === 'function') {
            return sessionControl.isMuteDisabled();
        }
        var mute = muteButton();
        return !mute || !!mute.disabled;
    }

    function patchSessionControls(updates: ControlUpdate, reason: string) {
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.patch === 'function') {
            sessionControl.patch(updates, reason);
            return;
        }
        if (updates.mic) {
            var mic = micButton();
            if (mic && typeof updates.mic.disabled === 'boolean') mic.disabled = updates.mic.disabled;
        }
        if (updates.mute) {
            var mute = muteButton();
            if (mute && typeof updates.mute.disabled === 'boolean') mute.disabled = updates.mute.disabled;
        }
        if (updates.screen) {
            var screen = screenButton();
            if (screen) {
                if (typeof updates.screen.disabled === 'boolean') screen.disabled = updates.screen.disabled;
                if (typeof updates.screen.active === 'boolean' && screen.classList) {
                    if (updates.screen.active) screen.classList.add('active');
                    else screen.classList.remove('active');
                }
            }
        }
        if (updates.stop) {
            var stop = stopButton();
            if (stop && typeof updates.stop.disabled === 'boolean') stop.disabled = updates.stop.disabled;
        }
        if (updates.reset) {
            var reset = resetSessionButton();
            if (reset && typeof updates.reset.disabled === 'boolean') reset.disabled = updates.reset.disabled;
        }
    }

    // ======================== Restore persisted screen source ========================
    S.selectedScreenSourceId = (function () {
        try {
            var saved = localStorage.getItem('selectedScreenSourceId');
            return saved || null;
        } catch (e) {
            return null;
        }
    })();

    // ======================== pushSelectedSourceToMain ========================
    /**
     * 将渲染器端的 selectedScreenSourceId 同步到主进程，供 main.js 的
     * setDisplayMediaRequestHandler 回调使用；任何修改 S.selectedScreenSourceId
     * 的代码点都应调用此函数，保证 getDisplayMedia 兜底也能认用户的选择。
     * fire-and-forget，不阻塞调用方。
     */
    function pushSelectedSourceToMain(sourceId: SourceId) {
        try {
            var provider = resolveDesktopCaptureProvider();
            if (provider && typeof provider.setSelectedSource === 'function') {
                Promise.resolve(provider.setSelectedSource(sourceId || null))
                    .catch(function (e) { console.warn('[屏幕源] 同步选中源到主进程失败:', e); });
            }
        } catch (e) {
            console.warn('[屏幕源] 同步选中源到主进程异常:', e);
        }
    }
    mod.pushSelectedSourceToMain = pushSelectedSourceToMain;

    // ======================== selected source label ========================
    // 本页知道的来源名称 { id, screenIndex, name }，按 id 分别存：来自本页的选择
    // 和枚举，以及其他同源窗口的广播。显示时只取当前选中 id 的那一条，所以广播
    // 和本地选择谁先到都不会互相覆盖。窗口标题未开启「记住窗口」时只存在这里，不落盘。
    var MAX_KNOWN_SCREEN_SOURCE_META = 16;
    var knownScreenSourceMeta: SourceMeta[] = [];

    function getKnownScreenSourceMeta(sourceId: SourceId) {
        if (!sourceId) return null;
        for (var i = 0; i < knownScreenSourceMeta.length; i += 1) {
            if (knownScreenSourceMeta[i].id === sourceId) return knownScreenSourceMeta[i];
        }
        return null;
    }

    function forgetKnownScreenSourceMeta(sourceId: SourceId) {
        knownScreenSourceMeta = knownScreenSourceMeta.filter(function (meta) {
            return meta.id !== sourceId;
        });
    }

    function addKnownScreenSourceMeta(meta: SourceMeta) {
        forgetKnownScreenSourceMeta(meta.id);
        knownScreenSourceMeta.push(meta);
        if (knownScreenSourceMeta.length > MAX_KNOWN_SCREEN_SOURCE_META) {
            knownScreenSourceMeta.shift();
        }
    }

    function readPersistedScreenSourceMeta(): SourceMeta | null {
        try {
            var record = JSON.parse(localStorage.getItem(SCREEN_SOURCE_LABEL_KEY) || 'null');
            if (record && typeof record.id === 'string') return record;
        } catch (_) { }
        return null;
    }

    function persistSelectedScreenSourceMeta() {
        var meta = getKnownScreenSourceMeta(S.selectedScreenSourceId);
        try {
            if (!meta) {
                localStorage.removeItem(SCREEN_SOURCE_LABEL_KEY);
                return;
            }
            var record: SourceMeta = { id: meta.id };
            if (typeof meta.screenIndex === 'number') record.screenIndex = meta.screenIndex;
            // 与 storeRememberedWindowTitle 同一规则：超长标题不落盘（也不截断），
            // 本次会话仍用内存里的完整标题显示。
            if (meta.name && meta.name.length <= MAX_REMEMBERED_WINDOW_TITLE_LENGTH
                && meta.id.startsWith('window:') && isScreenSourceTitleMatchEnabled()) {
                record.name = meta.name;
            }
            localStorage.setItem(SCREEN_SOURCE_LABEL_KEY, JSON.stringify(record));
        } catch (_) { }
    }

    // 「记住窗口」开关变化后，按新设置重写落盘记录里的窗口标题。
    function syncPersistedScreenSourceTitle() {
        if (getKnownScreenSourceMeta(S.selectedScreenSourceId)) {
            persistSelectedScreenSourceMeta();
            return;
        }
        if (isScreenSourceTitleMatchEnabled()) return;
        var record = readPersistedScreenSourceMeta();
        if (!record || !('name' in record)) return;
        delete record.name;
        try { localStorage.setItem(SCREEN_SOURCE_LABEL_KEY, JSON.stringify(record)); } catch (_) { }
    }

    function getSelectedScreenSourceLabel() {
        var sourceId = S.selectedScreenSourceId;
        if (!sourceId) return '';
        var meta = getKnownScreenSourceMeta(sourceId) || readPersistedScreenSourceMeta();
        var isScreen = sourceId.startsWith('screen:');
        if (meta && meta.id === sourceId
            && (!isScreen || typeof meta.screenIndex === 'number')) {
            // 屏幕名称按当前语言现算，切换语言后不会残留旧语言的文案。
            var label = getScreenSourceDisplayName(
                { id: sourceId, name: typeof meta.name === 'string' ? meta.name : '' },
                typeof meta.screenIndex === 'number' ? meta.screenIndex : null
            );
            if (label) return label;
        }
        // 窗口标题 / 屏幕序号未知（其他窗口、重启后、系统对话框只返回一块屏幕）：
        // 只说是窗口或屏幕，不把某个具体名称安到可能已被复用的 id 上。
        return getGenericScreenSourceLabel(sourceId);
    }

    // 已选中但具体名称未知时的单数兜底文案。来源列表的分组标题
    // app.screenSource.screens / windows 是复数，不能拿来当某一个来源的名字
    // （英文会显示成 "Windows"）。
    function getGenericScreenSourceLabel(sourceId: SourceId) {
        if (typeof sourceId === 'string' && sourceId.startsWith('window:')) {
            return window.t ? window.t('app.screenSource.genericWindow') : '窗口';
        }
        return window.t ? window.t('app.screenSource.genericScreen') : '屏幕';
    }

    function notifyScreenSourceChanged() {
        try {
            window.dispatchEvent(new CustomEvent('neko:screen-source-changed', {
                detail: {
                    sourceId: S.selectedScreenSourceId || null,
                    sourceLabel: getSelectedScreenSourceLabel()
                }
            }));
        } catch (_) { }
    }

    function normalizeScreenSourceMeta(source: ScreenSource, screenIndex?: SourceIndex): SourceMeta | null {
        if (!source || typeof source.id !== 'string' || !source.id) return null;
        return {
            id: source.id,
            screenIndex: typeof screenIndex === 'number' && isFinite(screenIndex) ? screenIndex : null,
            name: String(source.name || '')
        };
    }

    // 同源的其他窗口（Pet / Chat）通过内存广播拿到本窗口选中的来源名称：
    // 窗口标题在未开启「记住窗口」时不落盘，只能这样同步；每次选择都会发送，
    // 不依赖内容变化才触发的 storage 事件。
    var screenSourceLabelChannel: BroadcastChannel | null = null;
    try {
        if (typeof BroadcastChannel === 'function') {
            screenSourceLabelChannel = new BroadcastChannel('neko-screen-source-label');
            screenSourceLabelChannel.onmessage = function (event) {
                var data = event && event.data;
                var meta = data && typeof data === 'object' && data.meta
                    ? normalizeScreenSourceMeta(data.meta, data.meta.screenIndex)
                    : null;
                if (!meta) return;
                addKnownScreenSourceMeta(meta);
                notifyScreenSourceChanged();
            };
        }
    } catch (_) {
        screenSourceLabelChannel = null;
    }

    /**
     * 记录当前选中源（枚举结果里的 { id, name }）并通知设置行刷新。调用方先更新
     * S.selectedScreenSourceId；清除选择时传 null。
     */
    function rememberScreenSourceLabel(source: ScreenSource | null, screenIndex?: SourceIndex) {
        var meta = source && source.id
            ? normalizeScreenSourceMeta({ id: String(source.id), name: source.name }, screenIndex)
            : null;
        if (meta) addKnownScreenSourceMeta(meta);
        persistSelectedScreenSourceMeta();
        try {
            if (meta && screenSourceLabelChannel) {
                screenSourceLabelChannel.postMessage({ meta: meta });
            }
        } catch (_) { }
        notifyScreenSourceChanged();
    }

    /**
     * 用本次枚举结果刷新当前选中源的名称：升级前保存的选择没有名称记录，
     * 窗口标题也可能已经变了，以当前枚举为准。
     */
    function refreshSelectedScreenSourceLabelFromSources(screens: ScreenSource[], windows: ScreenSource[], options?: TitleRefresh) {
        var sourceId = S.selectedScreenSourceId;
        if (!sourceId) return;
        var screenIndex = screens.findIndex(function (s) { return s.id === sourceId; });
        var source = screenIndex >= 0
            ? screens[screenIndex]
            : windows.find(function (s) { return s.id === sourceId; });
        // partial：系统对话框只返回用户选中的那一项，不是完整列表——当前来源
        // 不在里面不代表它已不存在，结果里的位置也不是物理屏幕序号。
        var partial = !!(options && options.partial);
        if (!source) {
            if (partial) return;
            // 窗口已关、屏幕已拔：这次枚举证明来源不在了，不再显示它的具体名称。
            var persisted = readPersistedScreenSourceMeta();
            var persistedIsThisSource = !!(persisted && persisted.id === sourceId);
            if (getKnownScreenSourceMeta(sourceId) || persistedIsThisSource) {
                forgetKnownScreenSourceMeta(sourceId);
                // 只删属于这个来源的落盘记录：同源的其他窗口可能刚为新选中的
                // 来源写入了记录，本页仍持有旧 id 时不能把它一并删掉。
                if (persistedIsThisSource) {
                    try { localStorage.removeItem(SCREEN_SOURCE_LABEL_KEY); } catch (_) { }
                }
                notifyScreenSourceChanged();
            }
            return;
        }
        var nextIndex = screenIndex >= 0 && !partial ? screenIndex : null;
        var current = getKnownScreenSourceMeta(sourceId);
        if (current && current.screenIndex === nextIndex
            && current.name === String(source.name || '')) {
            return;
        }
        rememberScreenSourceLabel(source, nextIndex);
    }

    // 语言切换后屏幕名称要按新语言重算。
    window.addEventListener('localechange', notifyScreenSourceChanged);

    // 延迟枚举面板里的「当前来源：<来源>」。面板开着时来源可能在别处（其他窗口、
    // 自动回退）变化；这里只注册一个模块级监听，刷新页面上现存的摘要，
    // 面板反复开关不会累积监听器。常驻状态行用「标签：值」的写法，不复用
    // 描述一次事件的 toast 模板 app.screenSource.selected（西语、葡语配上
    // 阴性名词会出现性数不一致）。
    function renderScreenSourceSummary(summary: HTMLElement) {
        var currentLabel = getSelectedScreenSourceLabel();
        summary.hidden = !currentLabel;
        summary.textContent = !currentLabel ? '' : (window.t
            ? window.t('app.screenSource.current', { source: currentLabel })
            : '当前来源：' + currentLabel);
        summary.title = currentLabel;
    }
    window.addEventListener('neko:screen-source-changed', function () {
        document.querySelectorAll<HTMLElement>('.screen-source-current').forEach(renderScreenSourceSummary);
    });

    // ======================== clearSelectedScreenSource ========================
    /**
     * 统一清除已失效的选中屏幕源 ID：渲染器 state + localStorage + 主进程三处一起清，
     * 并同步 popup UI 高亮状态。用在检测到 selectedScreenSourceId 对应的窗口/屏幕
     * 已不复存在（HWND 失效、窗口被关、屏幕被拔掉）时，防止下一次截图仍拿同一个
     * 过期 ID 去走必然失败的快路径。
     */
    function clearSelectedScreenSource(reason?: string) {
        if (S.selectedScreenSourceId == null) return;
        try {
            console.log('[屏幕源] 清除失效的选中源' + (reason ? ' (' + reason + ')' : ''), S.selectedScreenSourceId);
        } catch (_) { }
        S.selectedScreenSourceId = null;
        markScreenSourceSelectionChanged();
        try { localStorage.removeItem('selectedScreenSourceId'); } catch (_) { }
        pushSelectedSourceToMain(null);
        try {
            if (typeof updateScreenSourceListSelection === 'function') {
                updateScreenSourceListSelection();
            }
        } catch (_) { }
        rememberScreenSourceLabel(null);
    }
    mod.clearSelectedScreenSource = clearSelectedScreenSource;

    function reconcileRememberedWindowSource(sources: ScreenSource[]) {
        var result: RememberedSource = {
            enabled: isScreenSourceTitleMatchEnabled(),
            hadRememberedTitle: false,
            status: 'disabled',
            sourceId: S.selectedScreenSourceId
        };
        if (!result.enabled) return result;

        sources = Array.isArray(sources) ? sources : [];
        const selectedSource = sources.find(function (source) {
            return source.id === S.selectedScreenSourceId;
        });
        var rememberedTitle = readRememberedWindowTitle();
        var normalizedRememberedTitle = normalizeScreenSourceTitle(rememberedTitle);
        result.hadRememberedTitle = !!normalizedRememberedTitle;

        if (normalizedRememberedTitle) {
            var titleMatches = sources.filter(function (source) {
                return source.id.startsWith('window:')
                    && normalizeScreenSourceTitle(source.name) === normalizedRememberedTitle;
            });
            var explicitSelectedTitleMatch = selectedSource
                && selectedSource.id.startsWith('window:')
                && titleMatches.some(function (source) {
                    return source.id === selectedSource.id;
                })
                && isCurrentScreenSourceSelectionExplicit(selectedSource);
            if (titleMatches.length === 1) {
                if (S.selectedScreenSourceId !== titleMatches[0].id) {
                    var previousSourceId = S.selectedScreenSourceId;
                    S.selectedScreenSourceId = titleMatches[0].id;
                    markScreenSourceSelectionChanged({ notifyBackend: false });
                    try { localStorage.setItem('selectedScreenSourceId', titleMatches[0].id); } catch (_) { }
                    rememberScreenSourceLabel(titleMatches[0], null);
                    pushSelectedSourceToMain(titleMatches[0].id);
                    restartActiveCaptureForSourceRemap(previousSourceId, titleMatches[0].id);
                    console.log('[屏幕源] 已通过唯一窗口标题恢复来源:', rememberedTitle);
                }
                result.status = 'matched';
            } else if (explicitSelectedTitleMatch) {
                result.status = 'matched';
            } else {
                stopActiveCaptureForRememberedSourceRejection();
                if (S.selectedScreenSourceId != null) {
                    clearSelectedScreenSource(
                        titleMatches.length > 1 ? '窗口标题存在多个匹配' : '窗口标题未匹配到来源'
                    );
                }
                result.status = titleMatches.length > 1 ? 'ambiguous' : 'missing';
            }
            result.sourceId = S.selectedScreenSourceId;
            return result;
        }

        if (selectedSource) {
            if (selectedSource.id.startsWith('window:')) {
                if (!isCurrentScreenSourceSelectionExplicit(selectedSource)) {
                    stopActiveCaptureForRememberedSourceRejection();
                    clearSelectedScreenSource('恢复的窗口来源缺少可信标题或本轮显式选择');
                    result.status = 'untrusted-restored-window';
                    result.sourceId = S.selectedScreenSourceId;
                    return result;
                }
                storeRememberedWindowTitle(selectedSource.name || '');
                result.status = 'adopted-current-window';
            } else {
                clearRememberedWindowTitle();
                result.status = 'current-screen';
            }
        } else {
            if (S.selectedScreenSourceId != null) {
                clearSelectedScreenSource('已保存的来源 ID 不在当前枚举结果中');
            }
            result.status = 'no-preference';
        }
        result.sourceId = S.selectedScreenSourceId;
        return result;
    }
    mod.reconcileRememberedWindowSource = reconcileRememberedWindowSource;

    function rememberedSelectionAllowed(sources: ScreenSource[], sourceId: SourceId, rememberedTitle: string) {
        const selected = sources.find(function (source) {
            return source.id === sourceId && source.id.startsWith('window:');
        });
        var matches = rememberedTitle ? sources.filter(function (source) {
            return source.id.startsWith('window:')
                && normalizeScreenSourceTitle(source.name) === rememberedTitle;
        }) : [];
        var selectedIsTitleMatch = !!selected && matches.some(function (source) {
            return source.id === selected.id;
        });
        return !!selected && (rememberedTitle
            ? (matches.length === 1 && matches[0].id === selected.id)
                || (selectedIsTitleMatch && isCurrentScreenSourceSelectionExplicit(selected))
            : isCurrentScreenSourceSelectionExplicit(selected));
    }

    async function prepareRememberedWindowCapture(options?: BrowserCapture): Promise<RememberedCapture> {
        var rememberedTitle = normalizeScreenSourceTitle(readRememberedWindowTitle());
        var titleMatchEnabled = isScreenSourceTitleMatchEnabled();
        var selectedWindowIsBounded = typeof S.selectedScreenSourceId === 'string'
            && S.selectedScreenSourceId.startsWith('window:');
        var required = titleMatchEnabled && (!!rememberedTitle || selectedWindowIsBounded);

        function buildCaptureResult(allowed: boolean, status: string): RememberedCapture {
            var expectedGeneration = screenSourceSelectionGeneration;
            var expectedSourceId = S.selectedScreenSourceId;
            var expectedTitle = normalizeScreenSourceTitle(readRememberedWindowTitle());
            var expectedEnabled = isScreenSourceTitleMatchEnabled();
            return {
                required: required,
                allowed: allowed,
                sourceId: expectedSourceId,
                status: status,
                isCurrent: function () {
                    return expectedGeneration === screenSourceSelectionGeneration
                        && expectedSourceId === S.selectedScreenSourceId
                        && expectedTitle === normalizeScreenSourceTitle(readRememberedWindowTitle())
                        && expectedEnabled === isScreenSourceTitleMatchEnabled();
                }
            };
        }

        if (!required) {
            return { required: false, allowed: true, sourceId: S.selectedScreenSourceId };
        }

        var provider = resolveDesktopCaptureProvider();
        if (!provider || desktopSourceEnumerationMayPrompt(provider)
            || typeof provider.getSources !== 'function') {
            // Portal-style providers cannot be silently enumerated without opening
            // another OS picker. Only the current renderer's explicit selection is
            // trustworthy here; a restored snapshot ID may already name another window.
            var promptSelectionIsExplicit =
                currentExplicitScreenSourceSelectionMatches(rememberedTitle);
            return buildCaptureResult(
                promptSelectionIsExplicit,
                promptSelectionIsExplicit
                    ? 'prompt-required'
                    : 'untrusted-prompt-source'
            );
        }

        var resolutionGeneration = screenSourceSelectionGeneration;
        var resolutionSourceId = S.selectedScreenSourceId;
        try {
            var sources = await window.invokeDesktopCaptureWithTimeout(
                provider,
                'getSources',
                [{
                    types: ['window', 'screen'],
                    thumbnailSize: { width: 0, height: 0 }
                }]
            );
            if (resolutionGeneration !== screenSourceSelectionGeneration
                || resolutionSourceId !== S.selectedScreenSourceId
                || rememberedTitle !== normalizeScreenSourceTitle(readRememberedWindowTitle())
                || !isScreenSourceTitleMatchEnabled()) {
                return buildCaptureResult(false, 'superseded');
            }

            if (options && options.readOnly) {
                var allowed = rememberedSelectionAllowed(sources, resolutionSourceId, rememberedTitle);
                var readOnlyResult = buildCaptureResult(allowed, allowed ? 'matched' : 'scope-changed');
                // Callers that enumerate again (screen inspection) re-apply the
                // same identity rule to that later list: a window ID can be reused.
                readOnlyResult.allowsSources = function (laterSources) {
                    return rememberedSelectionAllowed(
                        Array.isArray(laterSources) ? laterSources : [],
                        resolutionSourceId, rememberedTitle
                    );
                };
                return readOnlyResult;
            }

            var selectedBeforeReconcile = S.selectedScreenSourceId;
            var resolution = reconcileRememberedWindowSource(sources);
            if (selectedBeforeReconcile !== S.selectedScreenSourceId && S.screenCaptureStream) {
                try {
                    S.screenCaptureStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (_) { }
                    });
                } catch (_) { }
                S.screenCaptureStream = null;
                S.screenCaptureStreamLastUsed = null;
            }
            return buildCaptureResult(
                resolution.status === 'matched'
                    || resolution.status === 'adopted-current-window',
                resolution.status
            );
        } catch (error) {
            console.warn('[屏幕源] 无法确认记忆窗口，停止本次截图:', error);
            return buildCaptureResult(false, 'enumeration-failed');
        }
    }
    mod.prepareRememberedWindowCapture = prepareRememberedWindowCapture;

    // ======================== maybeClearSourceOnNotFound ========================
    /**
     * 通用兜底：主进程 captureSourceAsDataUrl 返回 { error: 'Source not found' }
     * 时统一清掉失效的 selectedScreenSourceId。所有调用 captureSourceAsDataUrl 的
     * 路径（截图、隐藏NEKO 重截、主动搭话）共用同一份语义，避免漏处理。
     * 返回 true 表示已清理（调用方可据此判断要不要走下一个兜底）。
     */
    function maybeClearSourceOnNotFound(direct: Pick<NativeImage, 'error'> | null, reason?: string) {
        if (!direct || direct.error !== 'Source not found') return false;
        clearSelectedScreenSource(reason);
        return true;
    }
    mod.maybeClearSourceOnNotFound = maybeClearSourceOnNotFound;

    // 模块初始化：立刻将还原的选择推送到主进程，覆盖上次会话遗留的值
    pushSelectedSourceToMain(S.selectedScreenSourceId);

    // ======================== 跨窗口同步 selectedScreenSourceId ========================
    // 在多窗口场景下（Pet 窗口有下拉菜单、独立 Chat 窗口只有截图按钮），两个窗口是
    // 两个渲染进程，各自持有独立的 window.appState。Pet 窗口更新选择后，Chat 窗口
    // 的 S.selectedScreenSourceId 仍是启动时的旧值 —— 导致 Chat 截图总是截"启动后
    // 首次选择的那个窗口"。
    //
    // 修复：localStorage 在 Pet / Chat 两个同源窗口间共享，任一窗口 setItem 时
    // 另一窗口会触发 storage 事件（w3c 规范）。监听它把 S 拉回最新值。
    // 注意：storage 事件在写入它的那个窗口内部并不触发，所以不会产生回环。
    window.addEventListener('storage', function (e) {
        if (e.key === SCREEN_SOURCE_TITLE_MATCH_ENABLED_KEY) {
            updateScreenSourceTitleMatchToggleState();
            return;
        }
        if (e.key === SCREEN_SOURCE_LABEL_KEY) {
            // 另一个窗口写了新记录。标题未落盘时，内存里的名称由广播保持最新；
            // 落盘记录带着不同的标题时以它为准，丢掉本页知道的那条。
            // 记录被删（另一个窗口确认来源已消失或清除了选择）时，同样丢掉本页
            // 缓存的当前来源名称；屏幕序号变了也以落盘记录为准。
            var record = readPersistedScreenSourceMeta();
            if (!record) {
                // 只丢被删记录对应的那个来源：本页可能选着另一个仍然有效的来源。
                var removedRecord: SourceMeta | null = null;
                try { removedRecord = JSON.parse(e.oldValue || 'null'); } catch (_) { }
                if (removedRecord && removedRecord.id === S.selectedScreenSourceId) {
                    forgetKnownScreenSourceMeta(removedRecord.id);
                }
            } else {
                var known = getKnownScreenSourceMeta(record.id);
                var recordScreenIndex = typeof record.screenIndex === 'number'
                    ? record.screenIndex : null;
                if (known && ((record.name && known.name !== record.name)
                    || known.screenIndex !== recordScreenIndex)) {
                    forgetKnownScreenSourceMeta(record.id);
                }
            }
            notifyScreenSourceChanged();
            return;
        }
        if (e.key !== 'selectedScreenSourceId') return;
        var newId = e.newValue || null;
        if (S.selectedScreenSourceId === newId) return;
        var oldId = S.selectedScreenSourceId;
        S.selectedScreenSourceId = newId;
        markScreenSourceSelectionChanged();
        notifyScreenSourceChanged();
        try {
            if (typeof updateScreenSourceListSelection === 'function') {
                updateScreenSourceListSelection();
            }
        } catch (_) { }
        // 源切换时释放本窗口缓存的旧流或原生帧发送循环，强制下次用新源。
        if ((S.screenCaptureStream || activeNativeCaptureSourceId) && oldId !== newId) {
            // 先停掉可能仍在跑的发送循环，否则 startScreenVideoStreaming 创建的临时
            // <video> 会保留在旧流上，interval 继续向 WebSocket 推送冻结帧；tracks 停止
            // 后 UI 和后端都会收到"还在分享但画面不动"的矛盾状态。
            var shareWasEngaged = isManualScreenShareEngaged();
            stopScreening();
            if (S.screenCaptureStream) {
                try {
                    if (typeof S.screenCaptureStream.getTracks === 'function') {
                        S.screenCaptureStream.getTracks().forEach(function (track) {
                            try { track.stop(); } catch (_) { }
                        });
                    }
                } catch (_) { }
            }
            S.screenCaptureStream = null;
            S.screenCaptureStreamLastUsed = null;
            if (S.screenCaptureStreamIdleTimer) {
                clearTimeout(S.screenCaptureStreamIdleTimer);
                S.screenCaptureStreamIdleTimer = null;
            }
            // 旧源已停止推流，所有分享控件也必须回到未分享状态。
            resetScreenSharingControls();
            if (shareWasEngaged) notifyScreenShareStopped();
        }
        console.log('[屏幕源] 从其它窗口同步了新选择:', newId);
        // 不要再写 localStorage 或 pushSelectedSourceToMain —— 源窗口已经做过了，
        // 再做会产生回环/重复 IPC。
    });

    // Speech-time vision may see the screen only when app-proactive's
    // canProactiveVisionRunDuringSpeech says so; treat a missing gate as "no".
    function canSpeechVisionSeeScreen() {
        return typeof window.canProactiveVisionRunDuringSpeech === 'function'
            && window.canProactiveVisionRunDuringSpeech() === true;
    }

    // Whether proactive vision still needs the stream; the rule lives in
    // app-proactive (holdsProactiveVisionStream). A missing rule means "no".
    function isProactiveVisionHoldingStream() {
        return typeof window.holdsProactiveVisionStream === 'function'
            && window.holdsProactiveVisionStream() === true;
    }

    // ======================== scheduleScreenCaptureIdleCheck ========================
    function scheduleScreenCaptureIdleCheck() {
        // 清除现有定时器
        if (S.screenCaptureStreamIdleTimer) {
            clearTimeout(S.screenCaptureStreamIdleTimer);
            S.screenCaptureStreamIdleTimer = null;
        }

        // 如果没有屏幕流，不需要调度
        if (!S.screenCaptureStream || !S.screenCaptureStreamLastUsed) {
            return;
        }

        var IDLE_TIMEOUT = C.SCREEN_IDLE_TIMEOUT;     // 5 min
        var CHECK_INTERVAL = C.SCREEN_CHECK_INTERVAL;  // 1 min

        S.screenCaptureStreamIdleTimer = setTimeout(async function () {
            if (S.screenCaptureStream && S.screenCaptureStreamLastUsed) {
                var idleTime = Date.now() - S.screenCaptureStreamLastUsed;
                if (idleTime >= IDLE_TIMEOUT) {
                    // A manual share still starting may be about to use this
                    // stream; releasing it here would cancel that start.
                    if (isScreenSharingStartPending()) {
                        scheduleScreenCaptureIdleCheck();
                        return;
                    }
                    // 主动视觉活跃时，不释放屏幕流（避免 macOS 反复弹窗 getDisplayMedia）。
                    // 教程抑制期间设置内存保持用户真值（开），但视觉属于被暂停面，
                    // 不得据设置值保留流。
                    var tutorialHoldsVision = typeof window.isNekoHomeTutorialProactiveSuppressed === 'function'
                        && window.isNekoHomeTutorialProactiveSuppressed() === true;
                    var proactiveVisionActive = !tutorialHoldsVision && isProactiveVisionHoldingStream();
                    var isManualScreenShare = isScreenControlActive();
                    if (proactiveVisionActive && !isManualScreenShare) {
                        console.log('[屏幕流闲置] 主动视觉活跃中，跳过释放并续约定时器');
                        S.screenCaptureStreamLastUsed = Date.now();
                        scheduleScreenCaptureIdleCheck();
                        return;
                    }

                    // 达到闲置阈值，调用 stopScreenSharing 统一释放资源并同步 UI
                    console.log(safeT('console.screenShareIdleDetected', 'Screen share idle detected, releasing resources'));
                    try {
                        await stopScreenSharing();
                    } catch (e) {
                        console.warn(safeT('console.screenShareAutoReleaseFailed', 'Screen share auto-release failed'), e);
                        // stopScreenSharing 失败时，手动清理残留状态防止 double-teardown
                        if (S.screenCaptureStream) {
                            try {
                                if (typeof S.screenCaptureStream.getTracks === 'function') {
                                    S.screenCaptureStream.getTracks().forEach(function (track) {
                                        try { track.stop(); } catch (err) { }
                                    });
                                }
                            } catch (err) {
                                console.warn('Failed to stop tracks in catch block', err);
                            }
                        }
                        S.screenCaptureStream = null;
                        S.screenCaptureStreamLastUsed = null;
                        S.screenCaptureStreamIdleTimer = null;
                    }
                } else {
                    // 未达到阈值，继续调度下一次检查
                    scheduleScreenCaptureIdleCheck();
                }
            }
        }, CHECK_INTERVAL);
    }
    mod.scheduleScreenCaptureIdleCheck = scheduleScreenCaptureIdleCheck;

    // ======================== captureCanvasFrame ========================
    /**
     * 统一的截图辅助函数：从video元素捕获一帧到canvas，统一720p节流和JPEG压缩
     * @param {HTMLVideoElement} video - 视频源元素
     * @param {number} jpegQuality - JPEG压缩质量 (0-1)，默认0.8
     * @param {boolean} detectBlack - 是否检测纯黑帧（窗口最小化等），默认false
     * @param {boolean} [fullResolution] - true 时保留原生分辨率不缩放（手动截图用）
     * @returns {{dataUrl: string, width: number, height: number}|null}
     *   canvas 绘制/编码失败（如超大虚拟显示器超出 canvas 上限）时返回 null，由调用方兜底
     */
    function captureCanvasFrame(video: HTMLVideoElement, jpegQuality?: number, detectBlack?: boolean, fullResolution?: boolean) {
        if (jpegQuality === undefined) jpegQuality = 0.8;

        // 流无效时 videoWidth/videoHeight 为 0，直接返回 null 避免生成空图
        if (!video.videoWidth || !video.videoHeight) {
            return null;
        }

        var canvas = document.createElement('canvas');
        var ctx = canvas.getContext('2d');
        if (!ctx) return null;

        // 计算缩放后的尺寸（保持宽高比，限制到720p）。
        // fullResolution=true 时保留原生分辨率不缩放 —— 手动截图走这条路，让裁剪在全
        // 分辨率上进行，720p 压缩在裁剪后入列前统一做（见 compressScreenshotDataUrlTo720p）。
        var targetWidth = video.videoWidth;
        var targetHeight = video.videoHeight;

        if (!fullResolution && (targetWidth > C.MAX_SCREENSHOT_WIDTH || targetHeight > C.MAX_SCREENSHOT_HEIGHT)) {
            var widthRatio = C.MAX_SCREENSHOT_WIDTH / targetWidth;
            var heightRatio = C.MAX_SCREENSHOT_HEIGHT / targetHeight;
            var scale = Math.min(widthRatio, heightRatio);
            targetWidth = Math.round(targetWidth * scale);
            targetHeight = Math.round(targetHeight * scale);
        }

        canvas.width = targetWidth;
        canvas.height = targetHeight;

        // 绘制 + 黑帧检测 + 编码整段做防御：fullResolution 下 canvas 尺寸不再受 720p 约束，
        // 超大/虚拟显示器可能超出浏览器 canvas 上限，导致 drawImage/getImageData/toDataURL
        // 抛错或返回空。这里捕获后返回 null，让调用方走兜底（同流退 720p / 后端抓屏），
        // 而不是把可恢复的失败变成硬失败。
        var dataUrl;
        try {
            ctx.drawImage(video, 0, 0, targetWidth, targetHeight);

            // 黑帧检测：采样中心16x16区域，全黑则返回null（窗口最小化等场景）
            if (detectBlack) {
                var sw = Math.min(16, targetWidth), sh = Math.min(16, targetHeight);
                var sx = Math.floor((targetWidth - sw) / 2);
                var sy = Math.floor((targetHeight - sh) / 2);
                var sample = ctx.getImageData(sx, sy, sw, sh);
                var allBlack = true;
                for (var i = 0; i < sample.data.length; i += 4) {
                    if (sample.data[i] > 2 || sample.data[i + 1] > 2 || sample.data[i + 2] > 2) {
                        allBlack = false;
                        break;
                    }
                }
                if (allBlack) return null;
            }

            // 手动截图（fullResolution）走无损 PNG —— 这帧会被前端置顶预览并在其上裁剪/标注，
            // JPEG 0.8 会肉眼可见地发糊（尤其文字边缘）。发后端的 720p/JPEG 压缩在裁剪后下游单独做。
            // 实时取流（720p 节流）仍用 JPEG，控带宽。
            dataUrl = fullResolution
                ? canvas.toDataURL('image/png')
                : canvas.toDataURL('image/jpeg', jpegQuality);
        } catch (e) {
            console.warn('[截图] canvas 绘制/编码失败（可能分辨率超出上限），返回 null 交由调用方兜底:', e);
            return null;
        }

        // toDataURL 在部分实现下对超限 canvas 不抛错而返回 'data:,' 空串，这里一并视为失败
        if (!dataUrl || dataUrl.length < 'data:image/jpeg;base64,'.length) {
            console.warn('[截图] canvas 编码返回空结果（可能分辨率超出上限），返回 null 交由调用方兜底');
            return null;
        }

        return { dataUrl: dataUrl, width: targetWidth, height: targetHeight };
    }
    mod.captureCanvasFrame = captureCanvasFrame;

    /**
     * 将桌面壳原生截图统一编码成后端屏幕流要求的 JPEG。
     * Electron 的 NativeImage.toDataURL() 返回 PNG，而 stream_data 的
     * 屏幕数据校验只接受 data:image/jpeg;base64,...。
     */
    function normalizeNativeCaptureDataUrlForStream(dataUrl: string) {
        if (typeof dataUrl !== 'string' || !dataUrl.startsWith('data:image/')) {
            return Promise.resolve(null);
        }
        if (dataUrl.startsWith('data:image/jpeg;base64,')) {
            return Promise.resolve(dataUrl);
        }

        return new Promise<string | null>(function (resolve) {
            var image = new Image();
            var settled = false;

            function finish(result: string | null) {
                if (settled) return;
                settled = true;
                image.onload = null;
                image.onerror = null;
                image.src = '';
                resolve(result);
            }

            image.onload = function () {
                var width = image.naturalWidth || image.width;
                var height = image.naturalHeight || image.height;
                if (!width || !height) {
                    finish(null);
                    return;
                }

                var maxWidth = C.MAX_SCREENSHOT_WIDTH || 1280;
                var maxHeight = C.MAX_SCREENSHOT_HEIGHT || 720;
                if (width > maxWidth || height > maxHeight) {
                    var scale = Math.min(maxWidth / width, maxHeight / height);
                    width = Math.max(1, Math.round(width * scale));
                    height = Math.max(1, Math.round(height * scale));
                }

                try {
                    var canvas = document.createElement('canvas');
                    canvas.width = width;
                    canvas.height = height;
                    var context = canvas.getContext('2d');
                    if (!context) return finish(null);
                    context.drawImage(image, 0, 0, width, height);
                    var jpegDataUrl = canvas.toDataURL('image/jpeg', 0.8);
                    finish(jpegDataUrl.startsWith('data:image/jpeg;base64,') ? jpegDataUrl : null);
                } catch (error) {
                    console.warn('[屏幕源] 原生截图转 JPEG 失败:', error);
                    finish(null);
                }
            };
            image.onerror = function () {
                console.warn('[屏幕源] 原生截图图片加载失败');
                finish(null);
            };
            image.src = dataUrl;
        });
    }
    mod.normalizeNativeCaptureDataUrlForStream = normalizeNativeCaptureDataUrlForStream;

    // ======================== captureFrameFromStream ========================
    /**
     * 从MediaStream提取单帧截图（创建临时video元素，用后即销毁）
     * @param {MediaStream} stream - 媒体流
     * @param {number} jpegQuality - JPEG压缩质量 (0-1)
     * @param {boolean} [fullResolution] - true 时保留原生分辨率（手动截图用），不缩放到720p
     * @returns {Promise<{dataUrl: string, width: number, height: number}|null>}
     */
    async function captureFrameFromStream(stream: MediaStream, jpegQuality?: number, fullResolution?: boolean) {
        if (!stream || !stream.active) return null;
        var video = document.createElement('video');
        video.srcObject = stream;
        video.autoplay = true;
        video.muted = true;
        try {
            try {
                var playRequest = video.play();
                if (playRequest && typeof playRequest.catch === 'function') playRequest.catch(function () {});
            } catch (e) { /* 某些情况下不需要 play() 成功也能读取帧 */ }
            if (video.readyState < HTMLMediaElement.HAVE_CURRENT_DATA) {
                var loaded = await new Promise(function (resolve) {
                    var timer = setTimeout(function () {
                        video.removeEventListener('loadeddata', onLoaded);
                        resolve(false);
                    }, 3000);
                    function onLoaded() {
                        clearTimeout(timer);
                        resolve(true);
                    }
                    video.addEventListener('loadeddata', onLoaded, { once: true });
                });
                if (!loaded) return null;
            }
            return captureCanvasFrame(video, jpegQuality, true, fullResolution); // detectBlack=true
        } finally {
            video.srcObject = null;
            video.remove();
        }
    }
    mod.captureFrameFromStream = captureFrameFromStream;

    // ======================== acquireOrReuseCachedStream ========================
    // A cached capture stream is usable while it is active and has a live video track.
    function isLiveCaptureStream(stream: MediaStream | null) {
        if (!stream || !stream.active || typeof stream.getVideoTracks !== 'function') {
            return false;
        }
        return stream.getVideoTracks().some(function (track) {
            return track.readyState === 'live';
        });
    }

    // Another acquisition (a manual share or another proactive capture) may have
    // cached a live stream while this one was still waiting for its own. Keep the
    // stream already in use: stop the redundant new one and hand back the cached
    // one instead of overwriting it, which would orphan the cached stream's tracks
    // and cut off the share sending from it.
    function reuseLiveCachedStreamInsteadOf(newStream: MediaStream) {
        var cached = S.screenCaptureStream;
        if (!cached || cached === newStream || !isLiveCaptureStream(cached)) {
            return null;
        }
        try {
            newStream.getTracks().forEach(function (track) {
                try { track.stop(); } catch (_) { }
            });
        } catch (_) { }
        S.screenCaptureStreamLastUsed = Date.now();
        scheduleScreenCaptureIdleCheck();
        return cached;
    }

    // 流实际截的是哪个桌面源（#3474 遮罩查询要用）。选中源失效时，下面会清空
    // S.selectedScreenSourceId 并回退到第一个 screen: 源，事后读选中状态只能拿到 null。
    var streamCaptureSourceIds = typeof WeakMap === 'function' ? new WeakMap<MediaStream, string>() : null;
    function getStreamCaptureSourceId(stream: MediaStream) {
        if (!stream || !streamCaptureSourceIds) return null;
        return streamCaptureSourceIds.get(stream) || null;
    }
    mod.getStreamCaptureSourceId = getStreamCaptureSourceId;
    // getDisplayMedia numbered by the mask module (#3474), so frames of an
    // older stream are not masked at a newer request's source.
    // Every getDisplayMedia pick behind S.screenCaptureStream comes through
    // here (the cached-stream path and the manual share start). The user just
    // chose what to share, possibly narrower than what a screen read already
    // took (the whole-desktop backend fallback, another tab or window), even
    // with no stream before. Tell the backend as soon as the pick arrives, as
    // for a native source change, so that evidence is released before the
    // next request. A pick dropped later (stale or cancelled) only voids more.
    function requestDisplayMediaStream(constraints: PickerConstraints) {
        var mask = window.appCaptureMask;
        // Called synchronously: the picker needs the transient user activation.
        var request = mask && typeof mask.requestDisplayMedia === 'function'
            ? mask.requestDisplayMedia(navigator.mediaDevices, constraints)
            : navigator.mediaDevices.getDisplayMedia(constraints);
        return Promise.resolve(request).then(function (stream) {
            if (stream) notifyScreenScopeChanged();
            return stream;
        });
    }
    function recordStreamCaptureSource(stream: MediaStream, sourceId: SourceId) {
        if (stream && sourceId && streamCaptureSourceIds) streamCaptureSourceIds.set(stream, sourceId);
        return stream;
    }

    /**
     * 统一的流获取函数：优先缓存流 → Electron sourceId → getDisplayMedia → null
     * @param {Object} opts
     * @param {boolean} opts.allowPrompt - 是否允许 getDisplayMedia 弹窗（用户手势上下文传true）
     * @returns {Promise<MediaStream|null>}
     */
    async function acquireOrReuseCachedStream(opts?: AcquireOptions): Promise<MediaStream | null> {
        if (!opts) opts = {};

        var desktopProvider = resolveDesktopCaptureProvider();
        var rememberedTitleRequired = isScreenSourceTitleMatchEnabled()
            && !!normalizeScreenSourceTitle(readRememberedWindowTitle());
        var rememberedCaptureRequired = isScreenSourceTitleMatchEnabled()
            && (rememberedTitleRequired
                || (typeof S.selectedScreenSourceId === 'string'
                    && S.selectedScreenSourceId.startsWith('window:')));
        var rememberedResolutionGeneration = screenSourceSelectionGeneration;
        var rememberedResolutionSourceId = S.selectedScreenSourceId;
        var rememberedResolutionTitle = normalizeScreenSourceTitle(
            readRememberedWindowTitle()
        );
        var currentSources: ScreenSource[] | null = null;

        // Electron source IDs are enumeration snapshots and can later be reused for
        // another window. On providers that can enumerate without prompting, resolve
        // the remembered title before trusting either a cached stream or an ID.
        if (rememberedTitleRequired && desktopProvider
            && !desktopSourceEnumerationMayPrompt(desktopProvider)) {
            try {
                currentSources = await window.invokeDesktopCaptureWithTimeout(
                    desktopProvider,
                    'getSources',
                    [{
                        types: ['window', 'screen'],
                        thumbnailSize: { width: 0, height: 0 }
                    }]
                );
                if (rememberedResolutionGeneration !== screenSourceSelectionGeneration
                    || rememberedResolutionSourceId !== S.selectedScreenSourceId
                    || rememberedResolutionTitle !== normalizeScreenSourceTitle(
                        readRememberedWindowTitle()
                    )
                    || !isScreenSourceTitleMatchEnabled()) {
                    return null;
                }
                var selectedBeforeReconcile = S.selectedScreenSourceId;
                var rememberedResolution = reconcileRememberedWindowSource(currentSources);
                if (selectedBeforeReconcile !== S.selectedScreenSourceId && S.screenCaptureStream) {
                    try {
                        S.screenCaptureStream.getTracks().forEach(function (track) {
                            try { track.stop(); } catch (_) { }
                        });
                    } catch (_) { }
                    S.screenCaptureStream = null;
                    S.screenCaptureStreamLastUsed = null;
                }
                if (rememberedResolution.status !== 'matched') {
                    return null;
                }
            } catch (error) {
                console.warn('[acquireStream] 无法确认记忆窗口，停止本次捕获:', error);
                return null;
            }
        }

        // 1. 缓存流有效且 tracks live → 直接返回（~0ms）
        if (isLiveCaptureStream(S.screenCaptureStream)) {
            S.screenCaptureStreamLastUsed = Date.now();
            scheduleScreenCaptureIdleCheck();
            return S.screenCaptureStream;
        }
        if (S.screenCaptureStream && S.screenCaptureStream.active) {
            // tracks 已结束，废弃流
            console.warn('[acquireStream] 缓存流 tracks 已结束，废弃');
            try { S.screenCaptureStream.getTracks().forEach(function (t) { try { t.stop(); } catch (e) { } }); } catch (e) { }
            S.screenCaptureStream = null;
            S.screenCaptureStreamLastUsed = null;
        }

        // 2. Electron selectedScreenSourceId → getUserMedia(chromeMediaSource).
        // Native-frame providers such as Tauri do not expose a MediaStream and
        // must skip this Chromium-only branch.
        var selectedSourceId = S.selectedScreenSourceId;
        if (selectedSourceId && desktopProvider && !isNativeFrameProvider(desktopProvider)) {
            try {
                var timedOut = false;
                var acquisitionGeneration = screenSourceSelectionGeneration;
                var acquisitionSelectionId = S.selectedScreenSourceId;
                const newStream = await Promise.race([
                    (async function () {
                        var captureSourceId = selectedSourceId;
                        // Linux desktopCapturer may be backed by xdg-desktop-portal;
                        // even a "validation" enumeration can open another system
                        // sharing dialog. Trust the source selected by the preceding
                        // user gesture and let getUserMedia report a stale id instead.
                        if (!desktopSourceEnumerationMayPrompt(desktopProvider)) {
                            if (!currentSources) {
                                currentSources = await window.invokeDesktopCaptureWithTimeout(
                                    desktopProvider,
                                    'getSources',
                                    [{
                                        types: ['window', 'screen'],
                                        thumbnailSize: { width: 1, height: 1 }
                                    }]
                                );
                            }
                            var sourceExists = currentSources.some(function (s) { return s.id === selectedSourceId; });

                            if (!sourceExists) {
                                console.warn('[acquireStream] 选中的源已不可用，尝试回退到全屏源');
                                // 把失效的 ID 从 state / localStorage / 主进程一起清掉，
                                // 否则下次截图还会拿这个过期 ID 去走 Priority 1 (主进程
                                // 直接捕获 "Source not found") 和 Priority 2 的 Electron
                                // getUserMedia（会跑到 500ms 超时），整条失败链路每次重放。
                                clearSelectedScreenSource('getSources 未找到该源');
                                if (rememberedCaptureRequired) {
                                    console.warn('[acquireStream] 记忆窗口已失效，停止全屏源回退');
                                    return null;
                                }
                                acquisitionGeneration = screenSourceSelectionGeneration;
                                acquisitionSelectionId = S.selectedScreenSourceId;
                                var screenSources = currentSources.filter(function (s) { return s.id.startsWith('screen:'); });
                                if (screenSources.length > 0) {
                                    captureSourceId = screenSources[0].id;
                                } else {
                                    return null; // 无可用源
                                }
                            }
                        }

                        var stream = await navigator.mediaDevices.getUserMedia({
                            audio: false,
                            video: {
                                mandatory: {
                                    chromeMediaSource: 'desktop',
                                    chromeMediaSourceId: captureSourceId,
                                    maxFrameRate: 1
                                }
                            }
                        });
                        recordStreamCaptureSource(stream, captureSourceId);
                        // 超时后晚到的流需要立即释放，防止资源泄漏
                        if (timedOut) {
                            console.warn('[acquireStream] getUserMedia 在超时后返回，释放晚到的流');
                            stream.getTracks().forEach(function (t) { t.stop(); });
                            return null;
                        }
                        if (acquisitionGeneration !== screenSourceSelectionGeneration
                            || S.selectedScreenSourceId !== acquisitionSelectionId) {
                            console.warn('[acquireStream] 来源选择已变化，释放晚到的旧流');
                            stream.getTracks().forEach(function (t) { t.stop(); });
                            return null;
                        }
                        // 多终端：取流期间焦点交给了其他终端，本页已只读，不能再采集。
                        if (window.nekoTerminalControl && window.nekoTerminalControl.isReadonly()) {
                            console.warn('[acquireStream] 页面已变为只读，释放晚到的 Electron 流');
                            stream.getTracks().forEach(function (t) { t.stop(); });
                            return null;
                        }
                        screenCaptureStreamSources.set(stream, captureSourceId);
                        return stream;
                    })(),
                    new Promise<never>(function (_, reject) {
                        setTimeout(function () { timedOut = true; reject(new Error('Electron capture timeout')); }, 500);
                    })
                ]);

                if (newStream) {
                    var liveCachedStream = reuseLiveCachedStreamInsteadOf(newStream);
                    if (liveCachedStream) {
                        console.warn('[acquireStream] 已有正在使用的缓存流，释放并发取到的 Electron 流');
                        return liveCachedStream;
                    }
                    S.screenCaptureStream = newStream;
                    S.screenCaptureStreamLastUsed = Date.now();
                    S.screenCaptureAutoPromptFailed = false;
                    scheduleScreenCaptureIdleCheck();

                    // 添加 ended 监听
                    newStream.getVideoTracks().forEach(function (track) {
                        track.addEventListener('ended', function () {
                            console.log('[acquireStream] 流被终止');
                            handleScreenCaptureTrackEnded(newStream);
                        });
                    });

                    console.log('[acquireStream] Electron 源获取成功');
                    return newStream;
                }
            } catch (electronErr) {
                console.warn('[acquireStream] Electron 源获取失败:', (electronErr as DesktopCaptureError | null)?.message);
            }
        }

        if (rememberedCaptureRequired) {
            console.warn('[acquireStream] 记忆窗口捕获失败，停止无约束 picker 回退');
            return null;
        }

        // 3. getDisplayMedia（仅 web/Electron 流 provider；Tauri 原生帧不支持 Chromium picker）
        if (opts.allowPrompt && !isNativeFrameProvider(desktopProvider)
            && !S.screenCaptureAutoPromptFailed &&
            navigator.mediaDevices && typeof navigator.mediaDevices.getDisplayMedia === 'function') {
            try {
                var pickerGeneration = screenSourceSelectionGeneration;
                var pickerSelectionId = S.selectedScreenSourceId;
                var pickerRememberedTitle = normalizeScreenSourceTitle(
                    readRememberedWindowTitle()
                );
                var pickerRememberedEnabled = isScreenSourceTitleMatchEnabled();
                var displayStream = await requestDisplayMediaStream({
                    video: { cursor: 'always', frameRate: { max: 1 } },
                    audio: false,
                });

                if (pickerGeneration !== screenSourceSelectionGeneration
                    || pickerSelectionId !== S.selectedScreenSourceId
                    || pickerRememberedTitle !== normalizeScreenSourceTitle(
                        readRememberedWindowTitle()
                    )
                    || pickerRememberedEnabled !== isScreenSourceTitleMatchEnabled()) {
                    console.warn('[acquireStream] 来源选择已变化，释放晚到的 picker 流');
                    displayStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (_) { }
                    });
                    return null;
                }
                // 多终端：选择器开着时焦点交给了其他终端，本页已只读，不能再采集。
                if (window.nekoTerminalControl && window.nekoTerminalControl.isReadonly()) {
                    console.warn('[acquireStream] 页面已变为只读，释放晚到的 picker 流');
                    displayStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (_) { }
                    });
                    return null;
                }

                var liveCachedDisplayStream = reuseLiveCachedStreamInsteadOf(displayStream);
                if (liveCachedDisplayStream) {
                    console.warn('[acquireStream] 已有正在使用的缓存流，释放并发取到的 picker 流');
                    return liveCachedDisplayStream;
                }

                S.screenCaptureStream = displayStream;
                S.screenCaptureStreamLastUsed = Date.now();
                S.screenCaptureAutoPromptFailed = false;
                scheduleScreenCaptureIdleCheck();

                displayStream.getVideoTracks().forEach(function (track) {
                    track.addEventListener('ended', function () {
                        console.log('[acquireStream] getDisplayMedia 流被用户终止');
                        handleScreenCaptureTrackEnded(displayStream);
                    });
                });

                console.log('[acquireStream] getDisplayMedia 获取成功');
                return displayStream;
            } catch (displayErr) {
                console.warn('[acquireStream] getDisplayMedia 失败:', displayErr);
                // 仅当非用户手势上下文时才标记自动弹窗失败，防止用户手势失败后
                // 误抑制后续用户主动触发的 getDisplayMedia 重试
                // 注意：当前 allowPrompt=true 只有用户手势上下文才会传入，
                // 所以此处不设置 screenCaptureAutoPromptFailed
            }
        }

        // 4. 返回 null，调用者自行 fallback 到 pyautogui
        return null;
    }
    mod.acquireOrReuseCachedStream = acquireOrReuseCachedStream;

    async function buildLocalSecureHeaders() {
        var helper = window.nekoLocalMutationSecurity;
        if (!helper || typeof helper.getMutationHeaders !== 'function') {
            return {};
        }
        try {
            return await helper.getMutationHeaders();
        } catch (e) {
            console.warn('[截图] 获取本地安全请求头失败:', e);
            return {};
        }
    }

    async function isLocalCsrfFailure(resp: Response) {
        if (!resp || resp.status !== 403) return false;
        try {
            var cloned = typeof resp.clone === 'function' ? resp.clone() : resp;
            var payload = await cloned.json();
            return !!(payload && payload.error_code === 'csrf_validation_failed');
        } catch (_) {
            return false;
        }
    }

    async function secureLocalScreenshotFetch(url: string, options?: RequestInit) {
        var helper = window.nekoLocalMutationSecurity;
        var requestOptions = options || {};
        var baseHeaders = Object.assign({}, requestOptions.headers);

        async function send(headers: HeadersInit) {
            return fetch(url, {
                method: requestOptions.method || 'POST',
                headers: headers,
                body: requestOptions.body,
                cache: requestOptions.cache,
            });
        }

        var headers = Object.assign({}, baseHeaders, await buildLocalSecureHeaders());
        var resp = await send(headers);
        if (
            await isLocalCsrfFailure(resp)
            && helper
            && typeof helper.refreshToken === 'function'
        ) {
            try {
                await helper.refreshToken();
                headers = Object.assign({}, baseHeaders, await buildLocalSecureHeaders());
                resp = await send(headers);
            } catch (e) {
                console.warn('[截图] 刷新本地安全 token 失败:', e);
            }
        }
        return resp;
    }

    // ======================== fetchBackendScreenshot ========================
    /**
     * 后端单帧截图兜底：供截图、主动视觉等一次性取帧场景使用。
     * 持续屏幕分享不得轮询此接口：系统截图工具可能产生闪光/声音，而且全桌面
     * 截图无法保持用户选择的窗口来源，存在隐私语义变化。
     * 安全限制：仅当页面来自 localhost / 127.0.0.1 / 0.0.0.0 时才调用。
     * @returns {Promise<{dataUrl: string|null, status: number|null, reason: string|null}>}
     */
    async function fetchBackendScreenshot() {
        var h = window.location.hostname;
        if (h !== 'localhost' && h !== '127.0.0.1' && h !== '0.0.0.0') {
            return { dataUrl: null, status: null, reason: null };
        }
        try {
            var resp = await secureLocalScreenshotFetch('/api/screenshot', { method: 'POST' });
            var json: BackendScreenshot | null = null;
            try {
                json = await resp.json();
            } catch (_) {
                json = null;
            }
            if (!resp.ok) {
                return {
                    dataUrl: null,
                    status: resp.status,
                    reason: (json && json.reason) ? json.reason : null
                };
            }
            if (json && json.success && json.data) {
                console.log('[截图] 后端 pyautogui 截图成功,', json.size, 'bytes');
                return { dataUrl: json.data, status: 200, reason: null };
            }
            return {
                dataUrl: null,
                status: resp.status,
                reason: (json && json.reason) ? json.reason : null
            };
        } catch (e) {
            console.warn('[截图] 后端截图请求失败:', e);
            return { dataUrl: null, status: null, reason: null };
        }
    }
    mod.fetchBackendScreenshot = fetchBackendScreenshot;

    /**
     * 后端系统原生交互截图：触发操作系统级的全桌面框选截图。
     * 仅适合用户手势触发的场景（如点击聊天截图按钮）。
     * @returns {Promise<{dataUrl: string|null, status: number|null, canceled?: boolean, error?: string|null}>}
     */
    async function fetchBackendInteractiveScreenshot() {
        var h = window.location.hostname;
        if (h !== 'localhost' && h !== '127.0.0.1' && h !== '0.0.0.0') {
            return { dataUrl: null, status: null, canceled: false, error: null };
        }
        try {
            var resp = await secureLocalScreenshotFetch('/api/screenshot/interactive', { method: 'POST' });
            var json: BackendScreenshot | null = null;
            try {
                json = await resp.json();
            } catch (_) {
                json = null;
            }
            if (json && json.canceled) {
                console.log('[截图] 系统原生交互截图已取消');
                return { dataUrl: null, status: resp.status, canceled: true, error: null };
            }
            if (resp.ok && json && json.success && json.data) {
                console.log('[截图] 系统原生交互截图成功,', json.size, 'bytes');
                return { dataUrl: json.data, status: resp.status, canceled: false, error: null };
            }
            return {
                dataUrl: null,
                status: resp.status,
                canceled: false,
                error: (json && json.error) ? json.error : null
            };
        } catch (e) {
            console.warn('[截图] 系统原生交互截图请求失败:', e);
            return { dataUrl: null, status: null, canceled: false, error: (e as DesktopCaptureError | null)?.message || null };
        }
    }
    mod.fetchBackendInteractiveScreenshot = fetchBackendInteractiveScreenshot;

    // ======================== stopScreening ========================
    function stopScreening() {
        nativeCaptureGeneration += 1;
        activeNativeCaptureSourceId = null;
        if (S.videoSenderInterval) {
            clearInterval(S.videoSenderInterval);
            clearTimeout(S.videoSenderInterval);
            S.videoSenderInterval = null;
        }
    }

    // ======================== syncFloatingScreenButtonState ========================
    function syncFloatingScreenButtonState(isActive: boolean) {
        // 更新所有存在的 manager 的按钮状态
        var managers = [window.live2dManager, window.vrmManager, window.mmdManager, window.pngtuberManager];

        for (var i = 0; i < managers.length; i++) {
            var manager = managers[i];
            if (!manager || !manager._floatingButtons) continue;
            var screenRef = manager._floatingButtons.screen;
            var quickRef = manager._floatingButtons['screen-share-quick'];
            if (!screenRef && !quickRef) continue;

            if (typeof manager.setButtonActive === 'function') {
                manager.setButtonActive('screen', isActive);
                continue;
            }

            if (screenRef) {
                var ref = screenRef;
                var button = ref.button;
                var imgOff = ref.imgOff;
                var imgOn = ref.imgOn;
                if (button) {
                    button.dataset.active = isActive ? 'true' : 'false';
                    if (imgOff && imgOn) {
                        imgOff.style.opacity = isActive ? '0' : '0.75';
                        imgOn.style.opacity = isActive ? '1' : '0';
                    }
                    if (typeof manager.updateSeparatePopupTriggerIcon === 'function') {
                        manager.updateSeparatePopupTriggerIcon('screen');
                    }
                }
            }
            if (quickRef && typeof quickRef.updateState === 'function') {
                quickRef.updateState(isActive);
            }
        }
    }
    mod.syncFloatingScreenButtonState = syncFloatingScreenButtonState;

    function resetScreenSharingControls() {
        if (S.isRecording) {
            patchSessionControls({
                mic: { disabled: true },
                mute: { disabled: false },
                screen: { disabled: false, active: false },
                stop: { disabled: true },
                reset: { disabled: false }
            }, 'screen-share-reset-recording');
        } else {
            patchSessionControls({
                screen: { active: false }
            }, 'screen-share-reset');
        }
        manualScreenShareRunning = false;
        syncFloatingScreenButtonState(false);
    }

    // ======================== buildStreamDataMessage ========================
    /**
     * 构造屏幕/相机分享的 stream_data 消息，并在适用时附带 Avatar 位置元数据。
     * 与主动搭话截图（app-proactive.js）口径保持一致：仅桌面/全屏分享叠加注解，
     * 窗口分享 / 移动相机不含 Avatar（captureType 为 null → 不附带）。
     *
     * @param {string} dataUrl 已归一化成 JPEG 的画面数据
     * @param {string} input_type 'screen' | 'camera'
     * @param {string|null} [sourceId] 原生帧的显式源 ID
     * @param {'screen'|'viewport'|null} [explicitCaptureType]
     *        调用方已经知道这一帧来自哪种画面来源时显式传入；传 null 表示
     *        「已确认无法判定」→ 不叠加。省略时按 sourceId / 缓存流推断。
     */
    function buildStreamDataMessage(dataUrl: string, input_type: string, sourceId?: SourceId, explicitCaptureType?: CaptureType): StreamMessage {
        // live_share: a continuous share frame (manual screen share, voice-time
        // vision heartbeat), not an image the user chose to attach. The backend
        // keeps these out of a text session's attachment queue and its replay.
        // User screenshot attachments are sent by app-buttons.js without it.
        var msg: StreamMessage = { action: 'stream_data', data: dataUrl, input_type: input_type, live_share: true };
        // 仅屏幕分享可能包含 Avatar；移动相机拍的是现实画面，无 Avatar
        if (input_type === 'screen') {
            var captureType = resolveStreamFrameCaptureType(sourceId, explicitCaptureType);
            var avatarPos = getAvatarScreenPosition(captureType);
            if (avatarPos) {
                msg.avatar_position = avatarPos;
            }
        }
        return msg;
    }
    mod.buildStreamDataMessage = buildStreamDataMessage;

    /**
     * 屏幕帧的画面来源（Avatar 标注和聊天区遮罩共用同一判据）。
     * @param {string|null|undefined} sourceId 原生帧的显式源 ID
     * @param {'screen'|'viewport'|null|undefined} explicitCaptureType 见 buildStreamDataMessage
     */
    function resolveStreamFrameCaptureType(sourceId?: SourceId, explicitCaptureType?: CaptureType): CaptureType {
        if (typeof explicitCaptureType !== 'undefined') {
            // 单帧路径的画面可能来自缓存流 / 原生帧 / 后端整屏兜底，三者互相回退。
            // 发送时的 S.screenCaptureStream / S.selectedScreenSourceId 描述的是
            // 「本会话配置抓什么」，不是「这一帧抓到了什么」，推不出来。
            return explicitCaptureType;
        }
        if (sourceId) {
            // 原生帧按显式源判定。
            return detectScreenshotCaptureType(null, sourceId);
        }
        // 有前端流时按流/已选源判定；两者都没有时按全屏处理，
        // 持续屏幕分享不会再进入后端整屏截图轮询。
        return S.screenCaptureStream
            ? detectScreenshotCaptureType(S.screenCaptureStream, S.selectedScreenSourceId)
            : 'screen';
    }

    // ======================== self-UI mask (#3474) ========================
    // 遮罩实现在 app-capture-mask.js；模块缺失时按「拿不到区域」处理（原样发送，等同改动前）。
    function beginScreenFrameMaskSession(inputType: string, hint: MaskHint) {
        if (inputType !== 'screen') return null;
        var mask = window.appCaptureMask;
        if (!mask || typeof mask.beginMaskSession !== 'function') return null;
        try { return mask.beginMaskSession(hint); } catch (e) { return null; }
    }
    mod.beginScreenFrameMaskSession = beginScreenFrameMaskSession;

    // 浏览器流和原生屏幕分享的抓帧质量；被遮的屏幕帧按它重编码，帧不会因遮罩变大。
    var STREAM_FRAME_JPEG_QUALITY = 0.8;

    /**
     * 持续屏幕分享、原生屏幕分享、语音期间视觉心跳共用的发送前一步：
     * 先把这一帧里 N.E.K.O 自己的聊天记录 / 选项区遮住，再构造 stream_data。
     * 画面来源在 await 之前钉住，避免遮罩期间换源导致 Avatar 标注按新源解释旧帧。
     *
     * @param {{sourceId?: string|null, via?: string, session?: object, stream?: MediaStream}} [maskOptions]
     *        stream：浏览器流帧所属的流，用来判断共享的是不是本标签页
     * @returns {Promise<object|null>} 要发送的消息；null 表示这一帧不发
     */
    async function buildMaskedStreamDataMessage(dataUrl: string, input_type: string, sourceId?: SourceId, explicitCaptureType?: CaptureType, maskOptions?: FrameMaskOptions) {
        // 后端整屏兜底图是桌面截图：移动端会把它标成 'camera'，但它照样拍得到聊天区，也要遮。
        var opts0 = maskOptions || {};
        if (input_type !== 'screen' && opts0.via !== 'backend') {
            return buildStreamDataMessage(dataUrl, input_type, sourceId, explicitCaptureType);
        }
        var captureType = resolveStreamFrameCaptureType(sourceId, explicitCaptureType);
        // 消息骨架（含 avatar_position）在遮罩等待之前按拍图这一刻算好，遮完只换 data。
        var msg = buildStreamDataMessage(dataUrl, input_type, sourceId, captureType);
        var opts = maskOptions || {};
        var mask = window.appCaptureMask;
        if (mask && typeof mask.maskFrameForModel === 'function') {
            var maskedDataUrl = await mask.maskFrameForModel(dataUrl, {
                captureType: captureType,
                sourceId: opts.sourceId || sourceId || null,
                via: opts.via || (sourceId ? 'native' : 'stream'),
                stream: opts.stream || null,
                // 语音心跳的原生帧可能是壳的默认质量，这里统一按 0.8 重编码。
                jpegQuality: STREAM_FRAME_JPEG_QUALITY
            }, opts.session);
            if (!maskedDataUrl) return null;
            msg.data = maskedDataUrl;
        }
        return msg;
    }
    mod.buildMaskedStreamDataMessage = buildMaskedStreamDataMessage;

    function getLiveVisionStreamBlockedReason(inputType: string) {
        if (inputType !== 'screen' && inputType !== 'camera') {
            return '';
        }
        if (typeof window.isNekoGoodbyeModeActive === 'function' && window.isNekoGoodbyeModeActive()) {
            return 'goodbye_active';
        }
        if (!S.isRecording) {
            return 'recording_stopped';
        }
        if (!S.voiceChatActive) {
            return 'voice_session_inactive';
        }
        return '';
    }
    mod.getLiveVisionStreamBlockedReason = getLiveVisionStreamBlockedReason;

    function canSendLiveVisionStreamFrame(inputType: string) {
        if (inputType !== 'screen' && inputType !== 'camera') {
            return true;
        }
        if (getLiveVisionStreamBlockedReason(inputType)) return false;
        return true;
    }
    mod.canSendLiveVisionStreamFrame = canSendLiveVisionStreamFrame;

    async function stopLiveVisionStreamIfBlocked(inputType: string) {
        var blockedReason = getLiveVisionStreamBlockedReason(inputType);
        if (!blockedReason) {
            return false;
        }
        await stopScreenSharing(blockedReason === 'goodbye_active');
        return true;
    }
    mod.stopLiveVisionStreamIfBlocked = stopLiveVisionStreamIfBlocked;

    // ======================== startScreenVideoStreaming ========================
    function startScreenVideoStreaming(stream: MediaStream, input_type: string) {
        var generation = nativeCaptureGeneration;

        function isCurrentStream() {
            return generation === nativeCaptureGeneration
                && stream === S.screenCaptureStream;
        }

        // 更新最后使用时间并调度闲置检查
        if (isCurrentStream()) {
            S.screenCaptureStreamLastUsed = Date.now();
            scheduleScreenCaptureIdleCheck();
        }

        var video = document.createElement('video');
        video.srcObject = stream;
        video.autoplay = true;
        video.muted = true;

        S.videoTrack = stream.getVideoTracks()[0];

        // 定时抓取当前帧并编码为jpeg（使用统一的 captureCanvasFrame）
        video.play().then(async function () {
            if (!isCurrentStream()) return;
            if (await stopLiveVisionStreamIfBlocked(input_type)) {
                return;
            }
            if (!isCurrentStream()) return;
            if (video.videoWidth && video.videoHeight) {
                var vw = video.videoWidth, vh = video.videoHeight;
                if (vw > C.MAX_SCREENSHOT_WIDTH || vh > C.MAX_SCREENSHOT_HEIGHT) {
                    var scale = Math.min(C.MAX_SCREENSHOT_WIDTH / vw, C.MAX_SCREENSHOT_HEIGHT / vh);
                    console.log('屏幕共享：原尺寸 ' + vw + 'x' + vh + ' -> 缩放到 ' + Math.round(vw * scale) + 'x' + Math.round(vh * scale));
                }
            }

            // 遮罩（#3474）让每帧多了一次异步等待：上一帧还没发完时跳过这一拍，
            // 避免相邻两帧重叠、乱序发送。
            var frameInFlight = false;
            async function sendOneScreenShareFrame() {
                if (!isCurrentStream()) {
                    clearInterval(senderInterval);
                    if (S.videoSenderInterval === senderInterval) {
                        S.videoSenderInterval = null;
                    }
                    return;
                }
                if (await stopLiveVisionStreamIfBlocked(input_type)) {
                    return;
                }
                if (!isCurrentStream()) return;
                if (!S.socket || S.socket.readyState !== WebSocket.OPEN) return;
                // 帧属于抓帧时的那条连接：遮罩等待期间重连换了 S.socket 的话只丢这一帧，
                // 下一拍在新连接上继续（原生路径则停止整段分享，见 startNativeScreenStreaming）。
                var captureSocket = S.socket;
                // 同一帧的源 ID 在抓帧时钉住；截图前后各取一次遮罩区域（#3474）。
                // Only the recorded source of this stream, never the selection cache;
                // null lets the shell use its getDisplayMedia record (see
                // streamCaptureSourceId in app-proactive.js).
                var frameSourceId = getStreamCaptureSourceId(stream);
                var maskSession = beginScreenFrameMaskSession(input_type, { sourceId: frameSourceId, via: 'stream', stream: stream });
                var frame = captureCanvasFrame(video, 0.8);
                if (frame && frame.dataUrl) {
                    var frameMessage = await buildMaskedStreamDataMessage(
                        frame.dataUrl, input_type, undefined, undefined,
                        { sourceId: frameSourceId, via: 'stream', session: maskSession, stream: stream }
                    );
                    // 遮罩期间可能停止 / 换源 / 断线：旧帧不能落到新会话里。
                    if (!frameMessage || !isCurrentStream()) return;
                    if (!canSendLiveVisionStreamFrame(input_type)) return;
                    if (S.socket !== captureSocket || captureSocket.readyState !== WebSocket.OPEN) return;
                    captureSocket.send(JSON.stringify(frameMessage));

                    // 刷新最后使用时间，防止活跃屏幕分享被误释放
                    if (isCurrentStream()) {
                        S.screenCaptureStreamLastUsed = Date.now();
                    }
                }
            }

            var senderInterval = setInterval(async function () {
                if (frameInFlight) return;
                frameInFlight = true;
                try {
                    await sendOneScreenShareFrame();
                } finally {
                    frameInFlight = false;
                }
            }, 1000);
            if (!isCurrentStream()) {
                clearInterval(senderInterval);
                return;
            }
            S.videoSenderInterval = senderInterval;
        }, function (playError) {
            // Without playback no sender is installed and no frame is ever sent.
            // Stop the share fully so the UI does not stay on "sharing" and the
            // backend gets screen_share_stopped, like the native capture failures.
            if (!isCurrentStream()) return;
            console.warn('[屏幕分享] 视频播放失败，停止屏幕分享:', playError);
            stopScreenSharing(true).catch(function (stopError) {
                console.warn('[屏幕分享] 视频播放失败后停止屏幕分享出错:', stopError);
            }).then(function () {
                window.showStatusToast(
                    safeT(
                        'app.screenSource.captureFailed',
                        '屏幕捕获已停止，请检查系统权限或重新选择来源'
                    ),
                    5000
                );
            });
        }); // 每1000ms一帧
    }
    mod.startScreenVideoStreaming = startScreenVideoStreaming;

    async function startNativeScreenStreaming(provider: ScreenProvider, sourceId: string, inputType: string) {
        stopScreening();
        var generation = nativeCaptureGeneration;
        var captureSocket = S.socket;
        activeNativeCaptureSourceId = sourceId;

        function isCurrentNativeCapture() {
            return generation === nativeCaptureGeneration
                && activeNativeCaptureSourceId === sourceId;
        }

        function isCaptureSocketOpen() {
            return !!(captureSocket
                && captureSocket === S.socket
                && captureSocket.readyState === WebSocket.OPEN);
        }

        async function captureAndSend() {
            if (!isCurrentNativeCapture()) return false;
            if (!isCaptureSocketOpen()) {
                await stopScreenSharing(true);
                return false;
            }
            if (await stopLiveVisionStreamIfBlocked(inputType)) {
                return false;
            }
            if (!isCurrentNativeCapture()) return false;
            if (!isCaptureSocketOpen()) {
                await stopScreenSharing(true);
                return false;
            }
            var maskSession = beginScreenFrameMaskSession(inputType, { sourceId: sourceId, via: 'native' });
            var result = await window.captureDesktopSourceWithTimeout(
                provider,
                'captureSourceAsDataUrl',
                sourceId,
                {
                    maxWidth: C.MAX_SCREENSHOT_WIDTH || 1280,
                    quality: 80
                }
            );
            // stop/restart/source-switch may happen while native capture awaits.
            // Never let that obsolete frame reach the replacement session.
            if (!isCurrentNativeCapture()) return false;
            if (!isCaptureSocketOpen()) {
                await stopScreenSharing(true);
                return false;
            }
            if (!result || !result.success || !result.dataUrl) {
                var errorMessage = result && result.error ? result.error : 'Screen capture failed';
                if (errorMessage === 'Source not found') {
                    clearSelectedScreenSource('原生屏幕捕获源已失效');
                }
                throw new Error(errorMessage);
            }
            var streamDataUrl = await normalizeNativeCaptureDataUrlForStream(result.dataUrl);
            if (!isCurrentNativeCapture()) return false;
            if (!isCaptureSocketOpen()) {
                await stopScreenSharing(true);
                return false;
            }
            if (!streamDataUrl) {
                throw new Error('Native screen capture image conversion failed');
            }
            // 遮住聊天记录 / 选项区后才发（#3474）；遮罩是异步的，回来后重新确认会话仍有效。
            var nativeMessage = await buildMaskedStreamDataMessage(
                streamDataUrl, inputType, sourceId, undefined,
                { sourceId: sourceId, via: 'native', session: maskSession }
            );
            if (!isCurrentNativeCapture()) return false;
            // 遮罩是异步的：等待期间连接断开或被重连替换时，和前面几处一样完整停止分享
            // （更新 UI、通知后端、释放原生源），不能只停帧循环。
            if (!isCaptureSocketOpen()) {
                await stopScreenSharing(true);
                return false;
            }
            if (!nativeMessage) return true;
            if (!canSendLiveVisionStreamFrame(inputType)) {
                // 遮罩等待期间语音结束 / 进入告别模式：和函数开头一样完整停止分享，
                // 不只停帧循环（否则界面仍显示共享中、后端也不知道）。
                if (isCurrentNativeCapture()) await stopLiveVisionStreamIfBlocked(inputType);
                return false;
            }
            if (!captureSocket) return false;
            captureSocket.send(JSON.stringify(nativeMessage));
            return true;
        }

        // Wait for the first frame so permission and stale-source failures are
        // reported by the user-initiated start action.
        var firstFrameSent;
        try {
            firstFrameSent = await captureAndSend();
        } catch (error) {
            if (isCurrentNativeCapture()) {
                stopScreening();
            }
            throw error;
        }
        if (!firstFrameSent) {
            return false;
        }

        async function scheduleNextFrame() {
            if (generation !== nativeCaptureGeneration) return;
            try {
                var shouldContinue = await captureAndSend();
                if (!shouldContinue) return;
            } catch (error) {
                console.warn('[屏幕源] 原生帧捕获失败:', error);
                if (generation === nativeCaptureGeneration) {
                    await stopScreenSharing(true);
                    window.showStatusToast(
                        safeT(
                            'app.screenSource.captureFailed',
                            '屏幕捕获已停止，请检查系统权限或重新选择来源'
                        ),
                        5000
                    );
                }
                return;
            }
            if (generation === nativeCaptureGeneration) {
                S.videoSenderInterval = setTimeout(scheduleNextFrame, 1000);
            }
        }

        S.videoSenderInterval = setTimeout(scheduleNextFrame, 1000);
        return true;
    }
    mod.startNativeScreenStreaming = startNativeScreenStreaming;

    function restartActiveNativeCaptureForSourceRemap(previousSourceId: SourceId, nextSourceId: SourceId) {
        if (!previousSourceId || !nextSourceId || previousSourceId === nextSourceId
            || activeNativeCaptureSourceId !== previousSourceId) {
            return;
        }

        var provider = resolveDesktopCaptureProvider();
        var pendingStartWasActive = typeof isScreenSharingStartPending === 'function'
            && isScreenSharingStartPending();
        stopScreening();
        if (!isNativeFrameProvider(provider)) return;

        if (pendingStartWasActive) {
            cancelPendingScreenSharingStart();
            Promise.resolve(startScreenSharing()).catch(function (error) {
                console.warn('[屏幕源] 标题恢复后重启原生捕获失败:', error);
                stopScreenSharing(true);
                window.showStatusToast(
                    safeT(
                        'app.screenSource.captureFailed',
                        '屏幕捕获已停止，请检查系统权限或重新选择来源'
                    ),
                    5000
                );
            });
            return;
        }

        Promise.resolve(startNativeScreenStreaming(provider, nextSourceId, 'screen'))
            .catch(async function (error) {
                console.warn('[屏幕源] 标题恢复后重启原生捕获失败:', error);
                await stopScreenSharing(true);
                window.showStatusToast(
                    safeT(
                        'app.screenSource.captureFailed',
                        '屏幕捕获已停止，请检查系统权限或重新选择来源'
                    ),
                    5000
                );
            });
    }

    // notifyBackend: the share ends here (not restarted right away), so tell the backend.
    function releaseActiveScreenCaptureForSourceChange(notifyBackend?: boolean) {
        var shareWasEngaged = !!notifyBackend && isManualScreenShareEngaged();
        stopScreening();
        if (S.screenCaptureStream) {
            try {
                if (typeof S.screenCaptureStream.getTracks === 'function') {
                    S.screenCaptureStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (_) { }
                    });
                }
            } catch (_) { }
        }
        S.screenCaptureStream = null;
        S.screenCaptureStreamLastUsed = null;
        if (S.screenCaptureStreamIdleTimer) {
            clearTimeout(S.screenCaptureStreamIdleTimer);
            S.screenCaptureStreamIdleTimer = null;
        }
        resetScreenSharingControls();
        if (shareWasEngaged) notifyScreenShareStopped();
    }

    function isScreenSharingActiveForSourceChange() {
        if (activeNativeCaptureSourceId || S.videoSenderInterval) return true;
        var sessionControl = window.nekoSessionControl;
        if (sessionControl && typeof sessionControl.isStopDisabled === 'function'
                && typeof sessionControl.isScreenSharing === 'function') {
            return !sessionControl.isStopDisabled() || sessionControl.isScreenSharing();
        }
        var stop = stopButton();
        if (stop && !stop.disabled) return true;
        var screen = screenButton();
        return !!(screen && screen.classList && screen.classList.contains('active'));
    }

    function restartActiveCaptureForSourceRemap(previousSourceId: SourceId, nextSourceId: SourceId) {
        if (!previousSourceId || !nextSourceId || previousSourceId === nextSourceId) return;

        if (activeNativeCaptureSourceId === previousSourceId) {
            restartActiveNativeCaptureForSourceRemap(previousSourceId, nextSourceId);
            return;
        }

        if (!S.screenCaptureStream) return;
        var shouldRestart = isScreenSharingActiveForSourceChange();
        releaseActiveScreenCaptureForSourceChange();
        if (!shouldRestart) return;
        // A stop during the restart (e.g. the user cancels it) already sent the
        // notice; only a restart that ends without a share and without one sends it.
        var noticeSeqAtRestart = screenShareStopNoticeSeq;
        function notifyIfRestartEndedWithoutShare() {
            if (!isScreenShareRunningOrStarting()
                && screenShareStopNoticeSeq === noticeSeqAtRestart) {
                notifyScreenShareStopped();
            }
        }
        Promise.resolve(startScreenSharing()).then(function () {
            // The restart handles its own failures and resolves without a share;
            // the old source's frames then need the stop notice it skipped.
            notifyIfRestartEndedWithoutShare();
        }, function (error) {
            notifyIfRestartEndedWithoutShare();
            console.warn('[屏幕源] 标题恢复后重启流捕获失败:', error);
            window.showStatusToast(
                safeT(
                    'app.screenSource.captureFailed',
                    '屏幕捕获已停止，请检查系统权限或重新选择来源'
                ),
                5000
            );
        });
    }

    function stopActiveCaptureForRememberedSourceRejection() {
        if (!isScreenSharingActiveForSourceChange() && !S.screenCaptureStream) return;
        releaseActiveScreenCaptureForSourceChange(true);
    }

    // ======================== getMobileCameraStream ========================
    // isStale：调用方的启动已被取消时返回 true，此时既不再试下一个摄像头，
    // 也不弹失败提示。
    async function getMobileCameraStream(isStale?: () => boolean) {
        var makeConstraints = function (facing: ConstrainDOMString): MediaStreamConstraints {
            return {
                video: {
                    facingMode: facing,
                    frameRate: { ideal: 1, max: 1 },
                },
                audio: false,
            };
        };

        var attempts = [
            { label: 'rear', constraints: makeConstraints({ ideal: 'environment' }) },
            { label: 'front', constraints: makeConstraints('user') },
            { label: 'any', constraints: { video: { frameRate: { ideal: 1, max: 1 } }, audio: false } },
        ];

        var lastError;

        for (var i = 0; i < attempts.length; i++) {
            var attempt = attempts[i];
            try {
                console.log((window.t('console.tryingCamera')) + ' ' + attempt.label + ' ' + (window.t('console.cameraLabel')) + ' 1' + (window.t('console.cameraFps')));
                return await navigator.mediaDevices.getUserMedia(attempt.constraints);
            } catch (err) {
                console.warn(attempt.label + ' ' + (window.t('console.cameraFailed')), err);
                lastError = err;
                if (typeof isStale === 'function' && isStale()) throw err;
            }
        }

        if (lastError) {
            window.showStatusToast(lastError.toString(), 4000);
            throw lastError;
        }
    }
    mod.getMobileCameraStream = getMobileCameraStream;

    // ======================== startScreenSharing ========================
    // 所有入口共享同一次启动尝试，避免授权弹窗未返回时重复创建捕获流。
    // attempt 上的 cancelled 标记让“停止”可以否决尚未返回的系统授权弹窗；
    // getDisplayMedia 本身不可中断，因此晚到的流会在返回后立即释放。
    var screenSharingStartAttempt: ShareStart | null = null;
    // 进行中的换源重启（停止、等待、重新开始）的令牌；新的选择会换掉它，
    // 其他停止会清掉它。
    var sourceSwitchRestart: object | null = null;
    // 手动分享已经跑起来（启动成功后置 true，任何停止或界面复位后置 false）。
    // 换源重启期间界面保持「共享中」，不能再用按钮状态判断分享是否在跑。
    var manualScreenShareRunning = false;

    function isScreenSharingStartPending() {
        return !!screenSharingStartAttempt && !screenSharingStartAttempt.cancelled;
    }
    mod.isScreenSharingStartPending = isScreenSharingStartPending;

    // startReplacement：在取消之后发起、取代这次启动的新启动（返回 promise）。
    // 传入时原调用方跟着新启动结束并拿到它的结果，而不是在取消时立即返回，
    // 否则按「启动结束后是否在分享」记状态的调用方（语音自动共享、开关的
    // busy 状态）会读到半途的结果。
    function cancelPendingScreenSharingStart(startReplacement?: () => Promise<void>) {
        var attempt = screenSharingStartAttempt;
        if (!attempt) return false;

        attempt.cancelled = true;
        // If acquisition already completed but activation is still awaiting a
        // guard, release that attempt's stream before another start can reuse it.
        discardCancelledScreenSharingStart(attempt);
        // Detach immediately so the user can retry without waiting for an
        // already-open browser chooser that JavaScript cannot dismiss.
        if (screenSharingStartAttempt === attempt) {
            screenSharingStartAttempt = null;
        }
        var replacement = typeof startReplacement === 'function' ? startReplacement() : undefined;
        if (typeof attempt.resolveCancelled === 'function') {
            attempt.resolveCancelled(replacement && Promise.resolve(replacement).catch(function () { }));
        }
        return replacement === undefined ? true : replacement;
    }
    mod.cancelPendingScreenSharingStart = cancelPendingScreenSharingStart;

    // 分享的收尾（后端报错、会话结束、goodbye）：停发送，并取消换源重启和
    // 进行中的启动，否则授权请求返回后会在会话已结束时把分享打开。
    // 只临时停发送、分享要继续的调用方（切换麦克风、隐私模式停主动视觉）
    // 仍用 window.stopScreening。
    function teardownScreenSharing() {
        var wasEngaged = isManualScreenShareEngaged();
        var cancelledStart = sourceSwitchRestart !== null || isScreenSharingStartPending();
        sourceSwitchRestart = null;
        manualScreenShareRunning = false;
        cancelPendingScreenSharingStart();
        stopScreening();
        // 会话收尾时 isRecording 可能还没关（stopRecording 先收尾、后关标志），
        // 所以这里只撤掉「共享中」的样式和停止按钮：不按录音状态重新启用按钮，
        // 也不恢复主动视觉，其余按钮交给调用方自己的收尾。
        if (cancelledStart) clearScreenSharingIndicators();
        if (wasEngaged) notifyScreenShareStopped();
    }

    // Whether a manual share is in use: running, starting or restarting for a
    // source switch, holding a native capture source, still sending frames, or
    // shown as sharing. The voice-time vision heartbeat does not count.
    function isManualScreenShareEngaged() {
        return manualScreenShareRunning
            || isScreenSharingStartPending()
            || sourceSwitchRestart !== null
            || activeNativeCaptureSourceId !== null
            || !!S.videoSenderInterval
            || isScreenControlActive();
    }

    // Tell the backend the manual share has ended so it forgets earlier share
    // frames (the voice session's cached frame, frames still buffered or being
    // validated). Sent however the share ends; a temporary pause of the sender
    // (pauseScreenFrameSender) does not send it.
    var screenShareStopNoticeSeq = 0;
    function notifyScreenShareStopped() {
        screenShareStopNoticeSeq += 1;
        try {
            if (S.socket && S.socket.readyState === WebSocket.OPEN) {
                S.socket.send(JSON.stringify({ action: 'screen_share_stopped' }));
            }
        } catch (e) {
            console.warn('[ScreenShare] failed to send screen_share_stopped:', e);
        }
    }
    mod.notifyScreenShareStopped = notifyScreenShareStopped;

    // The stream's video track was ended by the browser or the system (the
    // browser's "stop sharing", the window closing, a display unplugged; our own
    // track.stop() does not fire it). If a manual share owns the stream, release
    // it fully (buttons, manualScreenShareRunning, frame sender, stream) and tell
    // the backend. This does not start the voice-time vision heartbeat; whether it
    // runs is decided by its own switches. A stream only cached for proactive
    // vision just leaves the cache.
    function handleScreenCaptureTrackEnded(stream: MediaStream) {
        if (S.screenCaptureStream !== stream) {
            if (stream && typeof stream.getTracks === 'function') {
                stream.getTracks().forEach(function (track) {
                    try { track.stop(); } catch (e) { }
                });
            }
            return;
        }
        // Native capture (Tauri etc.) does not use this stream; its end does not end that share.
        // A start still before its sender (e.g. waiting on audio init or the remembered-window
        // check) has not adopted the stream yet: leave it to acquire a fresh one, as before.
        var startNotAdopted = isScreenSharingStartPending() && !S.videoSenderInterval;
        if (isManualScreenShareEngaged() && activeNativeCaptureSourceId === null && !startNotAdopted) {
            sourceSwitchRestart = null;
            releaseScreenSharing(true, false, { resumeProactiveVision: false });
            return;
        }
        // Only cached (a picker stream proactive vision or a screen read
        // took): no manual share ends, so no screen_share_stopped. The backend
        // may still hold evidence read from this stream; as for a shared-tab
        // switch (capturehandlechange), move its revocation epoch so that
        // evidence is released before the next request.
        notifyScreenScopeChanged();
        S.screenCaptureStream = null;
        S.screenCaptureStreamLastUsed = null;
        if (S.screenCaptureStreamIdleTimer) {
            clearTimeout(S.screenCaptureStreamIdleTimer);
            S.screenCaptureStreamIdleTimer = null;
        }
    }
    mod.handleScreenCaptureTrackEnded = handleScreenCaptureTrackEnded;

    // 外部的 stopScreening：只停发送。启动还在进行时（例如原生捕获在等首帧）
    // 不能推进原生代次，否则那次启动会被当成过期丢掉，而切换麦克风这类调用方
    // 看不到它、之后也不会恢复分享；这时只停掉可能已有的发送定时器。
    function pauseScreenFrameSender() {
        if (isScreenSharingStartPending()) {
            if (S.videoSenderInterval) {
                clearInterval(S.videoSenderInterval);
                clearTimeout(S.videoSenderInterval);
                S.videoSenderInterval = null;
            }
            return;
        }
        stopScreening();
    }

    function clearScreenSharingIndicators() {
        manualScreenShareRunning = false;
        patchSessionControls({
            stop: { disabled: true },
            screen: { active: false }
        }, 'screen-share-clear-indicators');
        syncFloatingScreenButtonState(false);
    }

    function rememberScreenSharingAttemptStream(attempt: ShareStart, stream: MediaStream) {
        if (attempt && stream && stream !== attempt.initialStream) {
            attempt.acquiredStream = stream;
        }
        return stream;
    }

    function discardCancelledScreenSharingStart(attempt: ShareStart) {
        if (!attempt || !attempt.cancelled) {
            return false;
        }

        var stream = attempt.acquiredStream;
        if (stream && stream !== attempt.initialStream) {
            try {
                var videoTrack = stream.getVideoTracks && stream.getVideoTracks()[0];
                if (videoTrack) videoTrack.onended = null;
                if (typeof stream.getTracks === 'function') {
                    stream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (e) { }
                    });
                }
            } catch (e) {
                console.warn(
                    safeT('console.screenShareStopTracksFailed', '屏幕共享停止轨道失败'),
                    e
                );
            }

            if (S.screenCaptureStream === stream) {
                // A screen read may have used the cancelled pick meanwhile;
                // the scope goes back to the earlier stream (or none).
                notifyScreenScopeChanged();
                S.screenCaptureStream = attempt.initialStream || null;
                S.screenCaptureStreamLastUsed = null;
                if (S.screenCaptureStreamIdleTimer) {
                    clearTimeout(S.screenCaptureStreamIdleTimer);
                    S.screenCaptureStreamIdleTimer = null;
                }
            }
            attempt.acquiredStream = null;
        }
        return true;
    }

    async function startScreenSharing() {
        if (isScreenSharingStartPending()) {
            return screenSharingStartAttempt?.settled ?? undefined;
        }
        // Defensive cleanup for attempts created before immediate detaching was
        // introduced. Their own finally/cleanup still retains the attempt object.
        if (screenSharingStartAttempt && screenSharingStartAttempt.cancelled) {
            screenSharingStartAttempt = null;
        }

        var attempt: ShareStart = {
            cancelled: false,
            initialStream: S.screenCaptureStream,
            acquiredStream: null,
            promise: null,
            settled: null,
            resolveCancelled: null
        };
        // 取消（例如用户停止）后调用方立即继续，不再等可能永不返回的系统
        // 授权请求；那次请求晚到的流仍由 discardCancelledScreenSharingStart 释放。
        var cancelledSignal = new Promise<void>(function (resolve) {
            attempt.resolveCancelled = resolve;
        });
        attempt.promise = startScreenSharingOnce(attempt);
        attempt.settled = Promise.race([attempt.promise, cancelledSignal]);
        screenSharingStartAttempt = attempt;
        try {
            return await attempt.settled;
        } finally {
            if (screenSharingStartAttempt === attempt) {
                screenSharingStartAttempt = null;
            }
            releaseReusedStreamIfUnheld(attempt);
        }
    }

    // 手动启动进行中打开隐私模式、或关掉「主动搭话」/「屏幕分享」时，不动那次
    // 启动复用的主动视觉流（释放会被跳过）。启动最终没跑起来（失败或被取消）
    // 时，若主动视觉也不再需要这条流，在这里补释放，不用等 idle 检查。
    function releaseReusedStreamIfUnheld(attempt: ShareStart) {
        if (isProactiveVisionHoldingStream()) return;
        if (manualScreenShareRunning || isScreenSharingStartPending()
            || sourceSwitchRestart !== null) return;
        var stream = attempt.initialStream;
        if (!stream || S.screenCaptureStream !== stream) return;
        try {
            if (typeof stream.getTracks === 'function') {
                stream.getTracks().forEach(function (track) {
                    try { track.stop(); } catch (e) { }
                });
            }
        } catch (e) { }
        S.screenCaptureStream = null;
        S.screenCaptureStreamLastUsed = null;
        if (S.screenCaptureStreamIdleTimer) {
            clearTimeout(S.screenCaptureStreamIdleTimer);
            S.screenCaptureStreamIdleTimer = null;
        }
    }

    // 换源重启以外的启动入口（开关、按钮、恢复分享）：用当前选中的来源开始
    // 分享，取代还没走到启动的换源重启。无论这次成败，重启都不再补一次，
    // 否则用户在系统对话框里拒绝后会马上又弹一次。
    async function startScreenSharingSupersedingSourceSwitch() {
        var supersededRestart = sourceSwitchRestart !== null;
        sourceSwitchRestart = null;
        try {
            return await startScreenSharing();
        } finally {
            // 被取代的重启让界面一直显示「共享中」；这次启动没跑起来时复位。
            if (supersededRestart) resetControlsIfNotSharing();
        }
    }

    async function startScreenSharingOnce(attempt: ShareStart) {
        // 等待期间用户可能又点了别的来源，新的确认会在等待中加进来：一直等到
        // 没有进行中的确认为止。最后一次点选被拒（来源已关闭，或标题变了要
        // 再确认）时停止这次启动，不拿上一个来源（或默认整块屏幕）开播；更早
        // 被拒、之后又点选成功的，按最后那次选择照常开播。
        var waitedForSourceChoice = false;
        while (pendingScreenSourceValidations.size > 0) {
            waitedForSourceChoice = true;
            await Promise.all(Array.from(pendingScreenSourceValidations));
            if (discardCancelledScreenSharingStart(attempt)) return;
        }
        if (waitedForSourceChoice && latestScreenSourceClickOutcome === 'rejected') {
            console.warn('[屏幕源] 用户选的来源未通过确认，停止本次屏幕分享启动');
            return;
        }
        // 检查是否在录音状态
        if (!S.isRecording) {
            window.showStatusToast(window.t ? window.t('app.micRequired') : '请先开启麦克风录音！', 3000);
            return;
        }

        var windowsGraphicsCapturePrompted = false;
        try {
            var nativeCapture: NativeCapture | null = null;
            // Capture into a local reference first. A cancelled browser picker may
            // return after proactive vision has already installed another stream;
            // it must never overwrite that newer global stream.
            var captureStream = attempt.initialStream;

            // 初始化音频播放上下文
            await ensureModelVisibleForScreenSharing();
            if (discardCancelledScreenSharingStart(attempt)) return;
            if (typeof window.ensureAudioPlayerContext === 'function') {
                await window.ensureAudioPlayerContext();
            } else if (!S.audioPlayerContext) {
                // Backward-compatible fallback for isolated route/test harnesses.
                S.audioPlayerContext = new (window.AudioContext || window.webkitAudioContext)();
                if (typeof window.syncAudioGlobals === 'function') {
                    window.syncAudioGlobals();
                }
            }
            if (discardCancelledScreenSharingStart(attempt)) return;

            // 如果上下文被暂停，则恢复它
            if (S.audioPlayerContext?.state === 'suspended') {
                await S.audioPlayerContext.resume();
                if (discardCancelledScreenSharingStart(attempt)) return;
            }

            // A stream retained by proactive vision belongs to the source identity
            // that acquired it. Validate that remembered-window identity before a
            // manual share adopts the stream and starts its sender lifecycle.
            if (captureStream && !isMobile()) {
                var initialRememberedCapture = await prepareRememberedWindowCapture();
                if (discardCancelledScreenSharingStart(attempt)) return;
                if (initialRememberedCapture.required) {
                    var initialCaptureIsCurrent = typeof initialRememberedCapture.isCurrent !== 'function'
                        || initialRememberedCapture.isCurrent();
                    var initialStreamStillOwned = S.screenCaptureStream === captureStream;
                    if (!initialRememberedCapture.allowed
                        || !initialCaptureIsCurrent
                        || !initialStreamStillOwned) {
                        if (initialStreamStillOwned) {
                            releaseActiveScreenCaptureForSourceChange(true);
                        } else {
                            try {
                                captureStream.getTracks().forEach(function (track) {
                                    try { track.stop(); } catch (_) { }
                                });
                            } catch (_) { }
                        }
                        attempt.initialStream = null;
                        captureStream = null;
                        if (!initialRememberedCapture.allowed || !initialCaptureIsCurrent) {
                            window.showStatusToast(
                                safeT(
                                    'app.screenSource.rememberedWindowUnavailable',
                                    '无法唯一找到记住的窗口，请重新选择屏幕来源'
                                ),
                                4000
                            );
                            return;
                        }
                        var replacementStream = S.screenCaptureStream;
                        if (replacementStream && replacementStream.active) {
                            var replacementTracks = replacementStream.getVideoTracks();
                            if (replacementTracks.some(function (track) {
                                return track.readyState === 'live';
                            })) {
                                attempt.initialStream = replacementStream;
                                captureStream = replacementStream;
                            }
                        }
                    }
                }
            }

            if (captureStream == null) {
                if (isMobile()) {
                    // 移动端使用摄像头
                    const tmp: unknown = await getMobileCameraStream(function () {
                        return attempt.cancelled;
                    });
                    if (tmp instanceof MediaStream) {
                        captureStream = rememberScreenSharingAttemptStream(attempt, tmp);
                    } else {
                        // 保持原有错误处理路径：让 catch 去接手
                        throw (tmp instanceof Error ? tmp : new Error('无法获取摄像头流'));
                    }
                } else {

                    // Desktop/laptop: capture the user's chosen screen / window / tab.
                    var selectedSourceId = window.getSelectedScreenSourceId ? window.getSelectedScreenSourceId() : null;
                    var desktopProvider = resolveDesktopCaptureProvider();
                    var sourceEnumerationMayPrompt = desktopSourceEnumerationMayPrompt(desktopProvider);
                    var rememberedWindowNeedsSelection = false;
                    var hasRememberedWindowTitle = isScreenSourceTitleMatchEnabled()
                        && !!normalizeScreenSourceTitle(readRememberedWindowTitle());

                    // Native-frame shells do not expose Chromium's picker.
                    // Default to the first monitor when no source is persisted.
                    if (!selectedSourceId && !hasRememberedWindowTitle
                        && isNativeFrameProvider(desktopProvider)) {
                        try {
                            var initialScreens = await desktopProvider.getSources!({ types: ['screen'] });
                            // 已取消的启动不能再改写选中的来源。
                            if (discardCancelledScreenSharingStart(attempt)) return;
                            if (initialScreens && initialScreens.length > 0) {
                                selectedSourceId = initialScreens[0].id;
                                S.selectedScreenSourceId = selectedSourceId;
                                try { localStorage.setItem('selectedScreenSourceId', selectedSourceId); } catch (e) { }
                                rememberScreenSourceLabel(initialScreens[0], 0);
                                updateScreenSourceListSelection();
                            }
                        } catch (initialSourceError) {
                            console.warn('[屏幕源] 无法取得原生默认屏幕源:', initialSourceError);
                        }
                        if (discardCancelledScreenSharingStart(attempt)) return;
                    }

                    var rememberedWindowWasBounded = isScreenSourceTitleMatchEnabled()
                        && (hasRememberedWindowTitle
                            || (typeof selectedSourceId === 'string'
                                && selectedSourceId.startsWith('window:')));
                    if (rememberedWindowWasBounded && sourceEnumerationMayPrompt) {
                        var promptedRememberedCapture = await prepareRememberedWindowCapture();
                        if (discardCancelledScreenSharingStart(attempt)) return;
                        var promptedCaptureIsCurrent = typeof promptedRememberedCapture.isCurrent !== 'function'
                            || promptedRememberedCapture.isCurrent();
                        if (promptedRememberedCapture.required
                            && (!promptedRememberedCapture.allowed || !promptedCaptureIsCurrent)) {
                            window.showStatusToast(
                                safeT(
                                    'app.screenSource.rememberedWindowUnavailable',
                                    '无法确认之前选择的窗口，请重新选择屏幕来源'
                                ),
                                5000
                            );
                            return;
                        }
                        selectedSourceId = S.selectedScreenSourceId;
                    }
                    if ((selectedSourceId || hasRememberedWindowTitle)
                        && desktopProvider && !sourceEnumerationMayPrompt
                        && typeof desktopProvider.getSources === 'function') {
                        // 验证选中的源是否仍然存在（窗口可能已关闭）
                        try {
                            var manualResolutionGeneration: number | undefined = screenSourceSelectionGeneration;
                            var manualResolutionSourceId: SourceId | undefined = S.selectedScreenSourceId;
                            var manualResolutionTitle: string | undefined = normalizeScreenSourceTitle(
                                readRememberedWindowTitle()
                            );
                            var manualResolutionEnabled: boolean | undefined = isScreenSourceTitleMatchEnabled();
                            var currentSources = await window.invokeDesktopCaptureWithTimeout(
                                desktopProvider,
                                'getSources',
                                [{
                                    types: ['window', 'screen'],
                                    thumbnailSize: { width: 0, height: 0 }
                                }]
                            );
                            // 已取消的启动不能再按记住的标题改写选中的来源。
                            if (discardCancelledScreenSharingStart(attempt)) return;
                            if (manualResolutionGeneration !== screenSourceSelectionGeneration
                                || manualResolutionSourceId !== S.selectedScreenSourceId
                                || manualResolutionTitle !== normalizeScreenSourceTitle(
                                    readRememberedWindowTitle()
                                )
                                || manualResolutionEnabled !== isScreenSourceTitleMatchEnabled()) {
                                console.warn('[屏幕源] 来源选择已变化，停止过期的屏幕分享启动');
                                return;
                            }
                            var titleResolution = reconcileRememberedWindowSource(currentSources);
                            if (titleResolution.status === 'adopted-current-window') {
                                // This attempt is already constrained to the explicitly
                                // selected window even if persisting its title failed.
                                // Never widen its acquisition fallback to a monitor/picker.
                                hasRememberedWindowTitle = true;
                            }
                            selectedSourceId = S.selectedScreenSourceId;
                            var sourceStillExists = currentSources.some(function (s) { return s.id === selectedSourceId; });
                            var rememberedWindowNeedsPicker = titleResolution.hadRememberedTitle
                                && titleResolution.status !== 'matched';
                            if (rememberedWindowWasBounded
                                && titleResolution.status !== 'matched'
                                && titleResolution.status !== 'adopted-current-window') {
                                rememberedWindowNeedsPicker = true;
                            }

                            if (!sourceStillExists && !rememberedWindowNeedsPicker) {
                                console.warn('[屏幕源] 选中的源已不可用 (ID:', selectedSourceId, ')，自动回退到全屏');
                                window.showStatusToast(
                                    safeT('app.screenSource.sourceLost', '屏幕分享无法找到之前选择窗口，已切换为全屏分享'),
                                    3000
                                );
                                // 查找第一个全屏源作为回退
                                var screenSources = currentSources.filter(function (s) { return s.id.startsWith('screen:'); });
                                if (screenSources.length > 0) {
                                    selectedSourceId = screenSources[0].id;
                                    S.selectedScreenSourceId = selectedSourceId;
                                    try { localStorage.setItem('selectedScreenSourceId', selectedSourceId); } catch (e) { }
                                    rememberScreenSourceLabel(screenSources[0], 0);
                                    pushSelectedSourceToMain(selectedSourceId);
                                    updateScreenSourceListSelection();
                                } else {
                                    // 连全屏源都拿不到，清空选择让下面走 getDisplayMedia
                                    selectedSourceId = null;
                                    S.selectedScreenSourceId = null;
                                    try { localStorage.removeItem('selectedScreenSourceId'); } catch (e) { }
                                    rememberScreenSourceLabel(null);
                                    pushSelectedSourceToMain(null);
                                }
                            } else if (rememberedWindowNeedsPicker) {
                                selectedSourceId = null;
                                rememberedWindowNeedsSelection = true;
                                console.warn('[屏幕源] 记住的窗口标题无法唯一匹配，停止本次启动并等待用户重新选择');
                            }
                        } catch (validateErr) {
                            if (manualResolutionGeneration !== screenSourceSelectionGeneration
                                || manualResolutionSourceId !== S.selectedScreenSourceId
                                || manualResolutionTitle !== normalizeScreenSourceTitle(
                                    readRememberedWindowTitle()
                                )
                                || manualResolutionEnabled !== isScreenSourceTitleMatchEnabled()) {
                                console.warn('[屏幕源] 来源选择已变化，停止过期的屏幕分享启动');
                                return;
                            }
                            if (rememberedWindowWasBounded) {
                                selectedSourceId = null;
                                rememberedWindowNeedsSelection = true;
                                console.warn('[屏幕源] 记忆窗口来源验证失败，停止本次启动:', validateErr);
                            } else {
                                console.warn('[屏幕源] 验证源可用性失败，继续尝试使用保存的源:', validateErr);
                            }
                        }
                        if (discardCancelledScreenSharingStart(attempt)) return;
                    }

                    if (rememberedWindowNeedsSelection) {
                        window.showStatusToast(
                            safeT(
                                'app.screenSource.rememberedWindowUnavailable',
                                '无法唯一找到记住的窗口，请重新选择屏幕来源'
                            ),
                            4000
                        );
                        return;
                    }

                    if (selectedSourceId && isNativeFrameProvider(desktopProvider)) {
                        nativeCapture = {
                            provider: desktopProvider,
                            sourceId: selectedSourceId
                        };
                        console.log('[屏幕源] 使用原生帧捕获源:', selectedSourceId);
                    } else if (selectedSourceId && desktopProvider) {
                        // Electron uses the selected Chromium desktop source.
                        var manualCaptureGeneration = screenSourceSelectionGeneration;
                        var manualCaptureSourceId = S.selectedScreenSourceId;
                        var manualCaptureTitle = normalizeScreenSourceTitle(
                            readRememberedWindowTitle()
                        );
                        var manualCaptureEnabled = isScreenSourceTitleMatchEnabled();
                        function manualCaptureIdentityIsCurrent() {
                            return manualCaptureGeneration === screenSourceSelectionGeneration
                                && manualCaptureSourceId === S.selectedScreenSourceId
                                && manualCaptureTitle === normalizeScreenSourceTitle(
                                    readRememberedWindowTitle()
                                )
                                && manualCaptureEnabled === isScreenSourceTitleMatchEnabled();
                        }
                        function discardSupersededManualCapture() {
                            if (manualCaptureIdentityIsCurrent()) return false;
                            console.warn('[屏幕源] 来源选择已变化，释放晚到的屏幕分享流');
                            attempt.cancelled = true;
                            discardCancelledScreenSharingStart(attempt);
                            return true;
                        }
                        try {
                            captureStream = rememberScreenSharingAttemptStream(attempt, await navigator.mediaDevices.getUserMedia({
                                audio: false,
                                video: {
                                    mandatory: {
                                        chromeMediaSource: 'desktop',
                                        chromeMediaSourceId: selectedSourceId,
                                        maxFrameRate: 1
                                    }
                                }
                            }));
                            recordStreamCaptureSource(captureStream, selectedSourceId);
                            if (discardSupersededManualCapture()) return;
                            screenCaptureStreamSources.set(captureStream, selectedSourceId);
                        } catch (captureErr) {
                            if (discardCancelledScreenSharingStart(attempt)) return;
                            if (!manualCaptureIdentityIsCurrent()) {
                                console.warn('[屏幕源] 来源选择已变化，忽略过期的屏幕分享失败');
                                return;
                            }
                            console.warn('[屏幕源] 指定源捕获失败:', captureErr);
                            var fallbackSucceeded = false;

                            // Remember-window is a fail-closed privacy boundary: once
                            // the named window was resolved, an acquisition failure must
                            // not silently widen capture to a monitor or unconstrained picker.
                            if (hasRememberedWindowTitle) {
                                console.warn('[屏幕源] 记忆窗口捕获失败，停止本次启动而不扩大捕获范围');
                            } else if (!sourceEnumerationMayPrompt) {
                                // 回退策略1: 非 Portal 平台可静默枚举其它全屏源。
                                // Linux Portal 每次枚举都可能再次弹系统窗口，因此直接进入
                                // 一次 getDisplayMedia，让用户重新选择来源。
                                try {
                                    var fallbackSources = await desktopProvider.getSources!({
                                        types: ['screen'],
                                        thumbnailSize: { width: 1, height: 1 }
                                    });
                                    if (discardCancelledScreenSharingStart(attempt)) return;
                                    if (!manualCaptureIdentityIsCurrent()) return;
                                    if (fallbackSources.length > 0) {
                                        captureStream = rememberScreenSharingAttemptStream(attempt, await navigator.mediaDevices.getUserMedia({
                                            audio: false,
                                            video: {
                                                mandatory: {
                                                    chromeMediaSource: 'desktop',
                                                    chromeMediaSourceId: fallbackSources[0].id,
                                                    maxFrameRate: 1
                                                }
                                            }
                                        }));
                                        recordStreamCaptureSource(captureStream, fallbackSources[0].id);
                                        if (discardCancelledScreenSharingStart(attempt)) return;
                                        if (discardSupersededManualCapture()) return;
                                        screenCaptureStreamSources.set(captureStream, fallbackSources[0].id);
                                        S.selectedScreenSourceId = fallbackSources[0].id;
                                        try { localStorage.setItem('selectedScreenSourceId', fallbackSources[0].id); } catch (e) { }
                                        rememberScreenSourceLabel(fallbackSources[0], 0);
                                        pushSelectedSourceToMain(fallbackSources[0].id);
                                        window.showStatusToast(
                                            safeT('app.screenSource.sourceLost', '屏幕分享无法找到之前选择窗口，已切换为全屏分享'),
                                            3000
                                        );
                                        fallbackSucceeded = true;
                                    }
                                } catch (fallback1Err) {
                                    if (!manualCaptureIdentityIsCurrent()) return;
                                    console.warn('[屏幕源] chromeMediaSource 全屏回退也失败:', fallback1Err);
                                }
                            }

                            // 回退策略2: chromeMediaSource 在该系统上完全不可用，降级到 getDisplayMedia
                            if (!hasRememberedWindowTitle && !fallbackSucceeded) {
                                if (discardCancelledScreenSharingStart(attempt)) return;
                                if (!manualCaptureIdentityIsCurrent()) return;
                                try {
                                    console.log('[屏幕源] chromeMediaSource 不可用，降级到 getDisplayMedia');
                                    captureStream = rememberScreenSharingAttemptStream(attempt, await requestDisplayMediaStream({
                                        video: { cursor: 'always', frameRate: 1 },
                                        audio: false,
                                    }));
                                    if (discardCancelledScreenSharingStart(attempt)) return;
                                    if (discardSupersededManualCapture()) return;
                                    S.selectedScreenSourceId = null;
                                    try { localStorage.removeItem('selectedScreenSourceId'); } catch (e) { }
                                    rememberScreenSourceLabel(null);
                                    pushSelectedSourceToMain(null);
                                    fallbackSucceeded = true;
                                } catch (fallback2Err) {
                                    if (discardCancelledScreenSharingStart(attempt)) return;
                                    if (!manualCaptureIdentityIsCurrent()) return;
                                    // 用户关闭系统选择器时沿用标准路径的取消语义，
                                    // 不要把此前的指定源失败误报为 WGC 故障。
                                    if (fallback2Err && typeof fallback2Err === 'object' && 'name' in fallback2Err && fallback2Err.name === 'NotAllowedError') throw fallback2Err;
                                    console.warn('[屏幕源] getDisplayMedia 回退也失败:', fallback2Err);
                                }
                            }

                            if (!fallbackSucceeded) {
                                var windowsGraphicsCaptureFallback = await requestWindowsGraphicsCaptureFallback(
                                    desktopProvider,
                                    captureErr,
                                    selectedSourceId
                                );
                                windowsGraphicsCapturePrompted = !!(
                                    windowsGraphicsCaptureFallback
                                    && windowsGraphicsCaptureFallback.prompted
                                );
                                if (windowsGraphicsCaptureFallback
                                    && windowsGraphicsCaptureFallback.restartApproved === true) {
                                    if (discardCancelledScreenSharingStart(attempt)) return;
                                    if (!manualCaptureIdentityIsCurrent()) return;
                                    windowsGraphicsCaptureFallback = await confirmWindowsGraphicsCaptureFallback(
                                        desktopProvider,
                                        windowsGraphicsCaptureFallback
                                    );
                                    windowsGraphicsCapturePrompted = !!(
                                        windowsGraphicsCaptureFallback
                                        && windowsGraphicsCaptureFallback.prompted
                                    );
                                }
                                if (windowsGraphicsCaptureFallback && windowsGraphicsCaptureFallback.restarting) {
                                    return;
                                }
                                console.warn('[屏幕源] 所有前端持续流方式均失败，停止屏幕分享');
                            }
                        }
                        if (captureStream) {
                            console.log(window.t('console.screenShareUsingSource'), selectedSourceId);
                        }
                    } else if (!isNativeFrameProvider(desktopProvider)) {
                        // 使用标准的getDisplayMedia（显示系统选择器）
                        var displayCaptureGeneration = screenSourceSelectionGeneration;
                        try {
                            captureStream = rememberScreenSharingAttemptStream(attempt, await requestDisplayMediaStream({
                                video: {
                                    cursor: 'always',
                                    frameRate: 1,
                                },
                                audio: false,
                            }));
                        } catch (displayErr) {
                            if (discardCancelledScreenSharingStart(attempt)) return;
                            // 用户主动取消则直接抛出，不兜底
                            if (displayErr && typeof displayErr === 'object' && 'name' in displayErr && displayErr.name === 'NotAllowedError') throw displayErr;
                            console.warn('[屏幕源] getDisplayMedia 失败，停止屏幕分享:', displayErr);
                            var displayWgcFallback = await requestWindowsGraphicsCaptureFallback(
                                desktopProvider,
                                displayErr,
                                null
                            );
                            windowsGraphicsCapturePrompted = !!(
                                displayWgcFallback
                                && displayWgcFallback.prompted
                            );
                            if (displayWgcFallback && displayWgcFallback.restartApproved === true) {
                                if (discardCancelledScreenSharingStart(attempt)) return;
                                if (displayCaptureGeneration !== screenSourceSelectionGeneration) return;
                                displayWgcFallback = await confirmWindowsGraphicsCaptureFallback(
                                    desktopProvider,
                                    displayWgcFallback
                                );
                                windowsGraphicsCapturePrompted = !!(
                                    displayWgcFallback
                                    && displayWgcFallback.prompted
                                );
                            }
                            if (displayWgcFallback && displayWgcFallback.restarting) {
                                return;
                            }
                        }
                    }
                }
            }

            if (discardCancelledScreenSharingStart(attempt)) return;
            if (captureStream !== attempt.initialStream) {
                // A proactive capture may have cached its own stream while this
                // start was acquiring. The user's explicit pick replaces it; stop
                // the replaced stream so its tracks do not leak.
                var replacedStream = S.screenCaptureStream;
                if (captureStream && replacedStream && replacedStream !== captureStream) {
                    try {
                        replacedStream.getTracks().forEach(function (track) {
                            try { track.stop(); } catch (_) { }
                        });
                    } catch (_) { }
                }
                S.screenCaptureStream = captureStream;
            }

            if (nativeCapture) {
                var nativeStreamStarted = await startNativeScreenStreaming(
                    nativeCapture.provider,
                    nativeCapture.sourceId,
                    'screen'
                );
                if (discardCancelledScreenSharingStart(attempt)) return;
                if (!nativeStreamStarted) {
                    return;
                }
            } else if (captureStream) {
                // 用户手势成功获取了流，重置自动弹窗失败标记
                S.screenCaptureAutoPromptFailed = false;
                // 正常流模式
                if (S.screenCaptureStream === captureStream) {
                    S.screenCaptureStreamLastUsed = Date.now();
                    scheduleScreenCaptureIdleCheck();
                }

                var streamInputType = isMobile() ? 'camera' : 'screen';
                if (await stopLiveVisionStreamIfBlocked(streamInputType)) {
                    return;
                }
                if (discardCancelledScreenSharingStart(attempt)) return;
                if (S.screenCaptureStream !== captureStream) return;
                startScreenVideoStreaming(captureStream, streamInputType);

                // 当用户停止共享屏幕时
                captureStream.getVideoTracks()[0].onended = function () {
                    if (!captureStream) return;
                    if (S.screenCaptureStream !== captureStream) {
                        if (typeof captureStream.getTracks === 'function') {
                            captureStream.getTracks().forEach(function (track) {
                                try { track.stop(); } catch (e) { }
                            });
                        }
                        return;
                    }

                    handleScreenCaptureTrackEnded(captureStream);
                };
            } else {
                // 连续分享必须保持系统/窗口选择器授予的来源。后端 pyautogui 只能
                // 截取整个桌面，还可能调用带闪光和声音的系统截图工具；在这里静默
                // 降级既会打扰用户，也可能发送用户没有选择的其它窗口。
                var streamError = new Error(safeT(
                    'app.screenSource.captureFailed',
                    '屏幕捕获已停止，请检查系统权限或重新选择来源'
                ));
                streamError.name = 'NotReadableError';
                throw streamError;
            }

            if (discardCancelledScreenSharingStart(attempt)) return;

            patchSessionControls({
                mic: { disabled: true },
                mute: { disabled: false },
                screen: { disabled: true, active: true },
                stop: { disabled: false },
                reset: { disabled: false }
            }, 'screen-share-started');
            syncFloatingScreenButtonState(true);
            manualScreenShareRunning = true;

            if (window.unlockAchievement) {
                window.unlockAchievement('ACH_SEND_IMAGE').catch(function (err) {
                    console.error('解锁发送图片成就失败:', err);
                });
            }

            try {
                if (window.stopProactiveVisionDuringSpeech) {
                    window.stopProactiveVisionDuringSpeech();
                }
            } catch (e) {
                console.warn(window.t('console.stopVoiceActiveVisionFailed'), e);
            }

            if (!S.isRecording) window.showStatusToast(window.t ? window.t('app.micNotOpen') : '没开麦啊喂！', 3000);
        } catch (err) {
            if (discardCancelledScreenSharingStart(attempt)) return;
            console.error(isMobile() ? window.t('console.cameraAccessFailed') : window.t('console.screenShareFailed'), err);
            console.error(window.t('console.startupFailed'), err);
            var hint = '';
            var isDesktop = !isMobile();
            const failure = err as DesktopCaptureError;
                switch (failure.name) {
                case 'NotAllowedError':
                    hint = isDesktop
                        ? '用户取消了屏幕共享，或系统未授予屏幕录制权限'
                        : '请检查 iOS 设置 → Safari → 摄像头 权限是否为"允许"';
                    break;
                case 'NotFoundError':
                    hint = isDesktop ? '未检测到可用的屏幕源' : '未检测到摄像头设备';
                    break;
                case 'NotReadableError':
                case 'AbortError':
                    hint = isDesktop
                        ? '屏幕捕获启动失败，可能与显卡驱动或系统权限有关，请尝试重启应用'
                        : '摄像头被其它应用占用？关闭扫码/拍照应用后重试';
                    break;
            }
            if (!hint && isDesktop && isNativeFrameProvider(resolveDesktopCaptureProvider())) {
                hint = safeT(
                    'app.screenSource.captureFailed',
                    '屏幕捕获已停止，请检查系统权限或重新选择来源'
                );
            }
            if (!windowsGraphicsCapturePrompted) {
                window.showStatusToast(failure.name + ': ' + failure.message + (hint ? '\n' + hint : ''), 5000);
            }
        }
    }

    // ======================== stopScreenSharing ========================
    /**
     * 停止屏幕分享。
     * @param {boolean} forceRelease - 是否强制释放流。false时若主动视觉仍活跃则保留缓存流。
     */
    async function stopScreenSharing(forceRelease?: boolean) {
        // 换源重启以外的停止（用户停止、失败收尾）都取消还没走到启动的换源
        // 重启，否则它醒来后会把刚停掉的分享重新打开。
        sourceSwitchRestart = null;
        releaseScreenSharing(forceRelease, false);
    }

    // forSourceSwitch：换源重启自己的停止。保留重启令牌，停完接着启动新来源；
    // 界面保持「共享中」，停顿和重新启动期间各个开关都按「停止」处理，与显示
    // 一致；重启没能恢复分享时由 resetControlsIfNotSharing 复位。
    // options.resumeProactiveVision === false: do not start the voice-time vision
    // heartbeat while finishing (used when the track was ended externally, which
    // never started it before either).
    function releaseScreenSharing(forceRelease?: boolean, forSourceSwitch?: boolean, options?: ShareStopOptions) {
        var wasEngaged = isManualScreenShareEngaged();
        manualScreenShareRunning = false;
        cancelPendingScreenSharingStart();
        stopScreening();

        // 判断主动视觉是否活跃（教程抑制期间视觉属于被暂停面，
        // 不得据设置真值保留流，否则停止分享后屏幕流被无限期扣住）。
        var tutorialHoldsVision = typeof window.isNekoHomeTutorialProactiveSuppressed === 'function'
            && window.isNekoHomeTutorialProactiveSuppressed() === true;
        var proactiveVisionActive = !tutorialHoldsVision && isProactiveVisionHoldingStream();

        // 条件释放流
        if (forceRelease || !proactiveVisionActive) {
            // 完全释放流
            try {
                if (S.screenCaptureStream && typeof S.screenCaptureStream.getTracks === 'function') {
                    var vt = S.screenCaptureStream.getVideoTracks && S.screenCaptureStream.getVideoTracks()[0];
                    if (vt) {
                        vt.onended = null;
                    }
                    S.screenCaptureStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (e) { }
                    });
                }
            } catch (e) {
                console.warn(window.t('console.screenShareStopTracksFailed'), e);
            } finally {
                S.screenCaptureStream = null;
                S.screenCaptureStreamLastUsed = null;
                if (S.screenCaptureStreamIdleTimer) {
                    clearTimeout(S.screenCaptureStreamIdleTimer);
                    S.screenCaptureStreamIdleTimer = null;
                }
            }
        } else {
            // 主动视觉仍活跃，保留缓存流，仅停止发送和 UI
            console.log('[屏幕分享] 主动视觉仍活跃，保留缓存流');
        }

        if (!forSourceSwitch) {
            finishScreenSharingStopped({
                notify: wasEngaged,
                resumeProactiveVision: !(options && options.resumeProactiveVision === false)
            });
        }
    }
    mod.stopScreenSharing = stopScreenSharing;

    // 分享真正停下后的界面与主动视觉收尾。
    // options.notify: the share was in use; tell the backend it has stopped.
    // options.resumeProactiveVision === false: do not resume the voice-time vision timer.
    function finishScreenSharingStopped(options?: ShareStopOptions) {
        // 仅在主动录像/语音连接分享时更新禁用状态；任何情况下都移除分享样式。
        resetScreenSharingControls();
        if (options && options.notify) notifyScreenShareStopped();
        if (options && options.resumeProactiveVision === false) return;

        // 停止手动屏幕共享后，如果满足条件则恢复语音期间主动视觉定时
        try {
            if (S.isRecording && canSpeechVisionSeeScreen()) {
                if (window.startProactiveVisionDuringSpeech) {
                    window.startProactiveVisionDuringSpeech();
                }
            }
        } catch (e) {
            console.warn(window.t('console.resumeVoiceActiveVisionFailed'), e);
        }
    }

    // 选择来源时判断「是否在分享」：看用户看到的状态（停止按钮可用）、原生
    // 捕获和进行中的换源重启。
    function isScreenShareRunning() {
        // 原生捕获在等首帧时已经占了来源，但那次启动还没结束：算「启动中」，
        // 不算在跑，换来源走「取消并用新来源重新启动」，不走停顿。
        var nativeRunning = activeNativeCaptureSourceId !== null
            && !isScreenSharingStartPending();
        return nativeRunning
            || !isStopControlDisabled()
            || sourceSwitchRestart !== null;
    }

    // 复位界面前判断分享是否真在跑或正在启动。不能看按钮：换源重启期间界面
    // 故意保持「共享中」。按钮被别处撤掉 active 时，启动成功的标志也不再算数。
    function isScreenShareRunningOrStarting() {
        var markedRunning = manualScreenShareRunning && isScreenControlActive();
        return markedRunning
            || isScreenSharingStartPending()
            || sourceSwitchRestart !== null;
    }

    // 换源重启让界面一直显示「共享中」。重启被取消、被取代或启动失败后，若
    // 分享最终没有跑起来，这里把界面复位，不会停在假的「共享中」。界面已经
    // 复位过（例如停止分享时）就不再重复收尾。
    function resetControlsIfNotSharing() {
        if (isScreenShareRunningOrStarting()) return;
        var showsSharing = isScreenControlActive() || !isStopControlDisabled();
        if (showsSharing) finishScreenSharingStopped({ notify: true });
    }

    // ======================== switchMicCapture ========================
    window.switchMicCapture = async function () {
        if (isMuteControlDisabled()) {
            if (window.startMicCapture) await window.startMicCapture();
        } else {
            if (window.stopMicCapture) await window.stopMicCapture();
        }
    };

    // ======================== switchScreenSharing ========================
    window.switchScreenSharing = async function () {
        if (isScreenSharingStartPending()) {
            await stopScreenSharing();
        } else if (isStopControlDisabled()) {
            // 检查是否在录音状态
            if (!S.isRecording) {
                window.showStatusToast(window.t ? window.t('app.micRequired') : '请先开启麦克风录音！', 3000);
                return;
            }
            await startScreenSharingSupersedingSourceSwitch();
        } else {
            await stopScreenSharing();
        }
    };

    function getScreenSourceDisplayName(source: ScreenSource, screenIndex?: SourceIndex) {
        if (!source) return '';

        var rawName = source.name ? String(source.name) : '';
        var sourceId = source.id ? String(source.id) : '';
        if (!sourceId.startsWith('screen:')) {
            return rawName;
        }

        var index = null;
        if (typeof screenIndex === 'number' && isFinite(screenIndex)) {
            index = screenIndex + 1;
        }

        if (!index || index < 1) {
            var displayId = source.display_id != null ? String(source.display_id) : '';
            var displayIdMatch = displayId.match(/\d+/);
            if (displayIdMatch) {
                index = Number(displayIdMatch[0]);
            }
        }

        if (!index || index < 1) {
            index = 1;
        }

        if (window.t) {
            return window.t('app.screenSource.screenLabel', { index: index });
        }

        return '屏幕 ' + index;
    }
    mod.getScreenSourceDisplayName = getScreenSourceDisplayName;

    // ======================== selectScreenSource ========================
    // options.force：id 与当前相同也当作一次新选择，推进选择代次，让还在等待
    // 的分享启动作废（来源 id 只是枚举快照，同一个 id 可能已换成别的窗口）。
    async function selectScreenSource(sourceId: SourceId, sourceName?: string, displayName?: string, screenIndex?: SourceIndex, options?: SourceSelection) {
        var previousSourceId = S.selectedScreenSourceId;
        S.selectedScreenSourceId = sourceId;
        if (previousSourceId !== sourceId || (options && options.force === true)) {
            markScreenSourceSelectionChanged();
        }
        markCurrentScreenSourceSelectionExplicit(sourceName || '');

        var resolvedSourceName = displayName || sourceName || sourceId;

        // 持久化到 localStorage
        try {
            if (sourceId) {
                localStorage.setItem('selectedScreenSourceId', sourceId);
            } else {
                localStorage.removeItem('selectedScreenSourceId');
            }
        } catch (e) {
            console.warn('[屏幕源] 无法保存到 localStorage:', e);
        }
        rememberScreenSourceLabel(sourceId ? { id: sourceId, name: sourceName } : null, screenIndex);

        if (isScreenSourceTitleMatchEnabled()) {
            if (sourceId && sourceId.startsWith('window:')) {
                storeRememberedWindowTitle(sourceName || '');
            } else {
                clearRememberedWindowTitle();
            }
        }

        // 同步到主进程，确保 setDisplayMediaRequestHandler 兜底也认这个选择
        pushSelectedSourceToMain(sourceId);

        // 更新UI选中状态
        updateScreenSourceListSelection();

        // 显示选择提示
        window.showStatusToast(window.t ? window.t('app.screenSource.selected', { source: resolvedSourceName }) : '已选择 ' + resolvedSourceName, 3000);

        console.log('[屏幕源] 已选择:', sourceName || resolvedSourceName, '(ID:', sourceId, ')');

        // 切换窗口源时，强制释放旧的缓存流（无论是否在屏幕分享中）
        // 这确保下次获取流时使用新选择的源
        if (S.screenCaptureStream) {
            console.log('[屏幕源] 窗口选择已切换，强制释放旧缓存流');
            try {
                if (typeof S.screenCaptureStream.getTracks === 'function') {
                    S.screenCaptureStream.getTracks().forEach(function (track) {
                        try { track.stop(); } catch (e) { }
                    });
                }
            } catch (e) { }
            S.screenCaptureStream = null;
            S.screenCaptureStreamLastUsed = null;
            if (S.screenCaptureStreamIdleTimer) {
                clearTimeout(S.screenCaptureStreamIdleTimer);
                S.screenCaptureStreamIdleTimer = null;
            }
        }

        // 智能刷新：如果当前正在屏幕分享中，自动重启以应用新的屏幕源
        // Native first-frame startup has already claimed a source, but the Stop
        // button is enabled only after that awaited frame returns. Treat this
        // pending interval as active so switching sources invalidates the old
        // generation before its late frame can be accepted.
        // 换源重启或其他启动还在进行时，分享只是还没跑起来。这次选择推进了
        // 代次，会让那次还在等待的启动作废；如果这里不接着重启，分享就停在
        // 那里了。
        var isScreenSharingRunning = isScreenShareRunning();
        var isScreenSharingActive = isScreenSharingRunning || isScreenSharingStartPending();

        if (!isScreenSharingRunning && isScreenSharingActive && typeof window.switchScreenSharing === 'function') {
            // 分享还没跑起来，只是启动在等授权：没有要停的分享，不走停顿，
            // 直接取消这次启动、用新来源重新启动。期间一直处于「启动中」，
            // 开关照旧按取消处理，不会出现一段既不在启动也不显示共享的空档。
            console.log('[屏幕源] 启动进行中换来源，改用新来源重新启动');
            // 先让原生捕获等待中的首帧作废（推进原生代次），它不会再被当成
            // 新来源的画面发出去。
            stopScreening();
            // 原调用方跟着新启动结束，拿到的是新来源的结果。
            await cancelPendingScreenSharingStart(startScreenSharing);
            return;
        }

        if (isScreenSharingActive && typeof window.switchScreenSharing === 'function') {
            console.log('[屏幕源] 检测到正在屏幕分享中，将自动重启以应用新源');
            // 不等上一次重启：它可能卡在还没返回的授权请求上。这里的停止会
            // 取消并脱开那次等待中的启动；上一次重启若还没走到启动，醒来时
            // 发现已被取代就不再启动，只由最新这次启动。
            var restartToken = {};
            sourceSwitchRestart = restartToken;
            try {
                // 先停止当前分享（流已释放，forceRelease 无所谓）
                releaseScreenSharing(true, true);
                // 等待一小段时间
                await new Promise(function (resolve) { setTimeout(resolve, 300); });
                // 重新开始分享（使用新选择的源）。停顿期间用户或其他入口已经
                // 发起过启动时令牌已被清掉，不论那次成败都不再补一次；会话在
                // 停顿中结束（isRecording 已关）也不再启动。
                if (sourceSwitchRestart === restartToken && S.isRecording) {
                    await startScreenSharing();
                }
            } finally {
                if (sourceSwitchRestart === restartToken) {
                    sourceSwitchRestart = null;
                }
                resetControlsIfNotSharing();
            }
        }
    }
    mod.selectScreenSource = selectScreenSource;

    // ======================== 来源卡片名称刷新 ========================
    // 把卡片上的名称换成当前标题（窗口的显示名就是标题；屏幕显示序号不变）。
    function applyScreenSourceOptionName(option: HTMLElement, name: string) {
        option.dataset.sourceName = name;
        option.dataset.sourceSearchText = normalizeScreenSourceTitle(name);
        option.title = name;
        var optionLabel = option.querySelector<HTMLElement>('.screen-source-option-label');
        if (optionLabel) {
            if (String(option.dataset.sourceId || '').startsWith('window:')) {
                optionLabel.textContent = name;
            }
            optionLabel.title = name;
        }
    }

    // 复用已渲染的来源列表时，用新取到的来源元数据就地刷新卡片名称，
    // 不必整块重建；有改动就按当前筛选重算一次可见窗口。
    window.refreshScreenSourceOptionNames = function (container, sources) {
        if (!container) return;
        var names = new Map<string, string>();
        (sources || []).forEach(function (source) {
            if (!source || !source.id) return;
            var id = String(source.id);
            var name = String(source.name || '');
            // 窗口的空标题也要同步（可能是 id 被复用了）；屏幕的空名称忽略。
            if (name || id.startsWith('window:')) names.set(id, name);
        });
        var changed = false;
        container.querySelectorAll<SourceCard>('.screen-source-option').forEach(function (option) {
            var name = names.get(option.dataset.sourceId || '');
            if (name !== undefined && name !== (option.dataset.sourceName || '')) {
                applyScreenSourceOptionName(option, name);
                // 窗口卡片的缩略图还是旧的（id 可能已换成另一个窗口），点选时
                // 先请用户确认；之前确认过的也要重新确认。
                if (String(option.dataset.sourceId || '').startsWith('window:')) {
                    option._nekoRenameNeedsConfirm = true;
                    option._nekoRenameAcknowledged = false;
                }
                changed = true;
            }
        });
        var titleFilter = changed ? container.querySelector('.screen-source-title-filter') : null;
        if (titleFilter) titleFilter.dispatchEvent(new Event('input'));
        // 和完整渲染一样：开着「记住窗口」时按标题重新解析当前选中的窗口（id
        // 可能已换成别的窗口），再刷新当前选中来源的名称（设置行摘要）。选中
        // 来源因此变化时，调用方的缓存戳会对不上，面板随之重建。
        var listed = (sources || []).filter(function (source) { return source && source.id; });
        reconcileRememberedWindowSource(listed);
        refreshSelectedScreenSourceLabelFromSources(
            listed.filter(function (source) { return String(source.id).startsWith('screen:'); }),
            listed.filter(function (source) { return String(source.id).startsWith('window:'); })
        );
    };

    // ======================== updateScreenSourceListSelection ========================
    function updateScreenSourceListSelection() {
        var popupIds = ['live2d-popup-screen', 'vrm-popup-screen', 'mmd-popup-screen'];
        var screenPopups: HTMLElement[] = [];
        popupIds.forEach(function (popupId) {
            var screenPopup = document.getElementById(popupId);
            if (screenPopup) screenPopups.push(screenPopup);
        });
        document.querySelectorAll<HTMLElement>('.neko-mic-popup-screen-sources').forEach(function (screenPopup) {
            screenPopups.push(screenPopup);
        });

        screenPopups.forEach(function (screenPopup) {
            if (!screenPopup) return;

            var options = screenPopup.querySelectorAll<HTMLElement>('.screen-source-option');
            options.forEach(function (option) {
                var sourceId = option.dataset.sourceId;
                var isSelected = sourceId === S.selectedScreenSourceId;

                if (isSelected) {
                    option.classList.add('selected');
                    option.style.background = 'var(--neko-popup-selected-bg)';
                    option.style.borderColor = '#4f8cff';
                } else {
                    option.classList.remove('selected');
                    option.style.background = 'transparent';
                    option.style.borderColor = 'transparent';
                }
            });
        });
    }
    mod.updateScreenSourceListSelection = updateScreenSourceListSelection;

    // ======================== renderFloatingScreenSourceList ========================
    window.renderFloatingScreenSourceList = async function (popupArg, options) {
        const popup = popupArg || document.getElementById('live2d-popup-screen');
        const renderOptions = options || {};
        if (!popup) {
            console.warn('[屏幕源] 弹出框不存在');
            return false;
        }

        const screenPopup: ScreenPopup = popup;
        var popupId = screenPopup.id;
        var renderToken = (Number(screenPopup._screenSourceRenderToken) || 0) + 1;
        screenPopup._screenSourceRenderToken = renderToken;
        var requireVisible = renderOptions.requireVisible !== false;
        var isPopupAvailable = function () {
            if (!screenPopup || !screenPopup.isConnected) return false;
            if (popupId && document.getElementById(popupId) !== screenPopup) return false;
            if (screenPopup._screenSourceRenderToken !== renderToken) return false;
            if (!requireVisible) return true;
            return screenPopup.style.display === 'flex' && screenPopup.style.opacity !== '0';
        };
        if (!isPopupAvailable()) return false;

        const provider = resolveDesktopCaptureProvider();
        if (!provider || typeof provider.getSources !== 'function') {
            screenPopup.innerHTML = '';
            var notAvailableItem = document.createElement('div');
            notAvailableItem.textContent = window.t ? window.t('app.screenSource.notAvailable') : '仅在桌面版可用';
            notAvailableItem.style.padding = '12px';
            notAvailableItem.style.color = 'var(--neko-popup-text-sub)';
            notAvailableItem.style.fontSize = '13px';
            notAvailableItem.style.textAlign = 'center';
            screenPopup.appendChild(notAvailableItem);
            return false;
        }

        // 悬停打开时调用方传 deferEnumeration：Linux 上枚举来源可能弹出系统
        // 分享对话框，先只放一个按钮，用户点击后再枚举。
        const desktopProvider = provider;
        if (renderOptions.deferEnumeration === true) {
            screenPopup.innerHTML = '';
            appendCurrentSourceSummary(screenPopup);
            appendDeferredLoadButton(screenPopup, renderOptions);
            return true;
        }

        // 延迟枚举时列表是空的，在按钮上方显示当前选中的来源。
        function appendCurrentSourceSummary(targetPopup: HTMLElement) {
            var summary = document.createElement('div');
            summary.className = 'screen-source-current';
            renderScreenSourceSummary(summary);
            Object.assign(summary.style, {
                padding: '4px 12px 8px',
                color: 'var(--neko-popup-text-sub)',
                fontSize: '12px',
                textAlign: 'center',
                overflow: 'hidden',
                textOverflow: 'ellipsis',
                whiteSpace: 'nowrap'
            });
            targetPopup.appendChild(summary);
        }

        // 采用系统对话框返回的唯一来源：它就是用户这次在系统层面的明确选择。
        // 调用方不等它，所以整段都在 try 里，永远不会 reject。
        async function adoptPortalSource(portalSource: ScreenSource) {
            // id 与之前相同也走完整选择：来源 id 只是枚举快照，可能已经换成
            // 另一个窗口，缓存的流和正在进行的分享都要按新选择重建，还在等待的
            // 分享启动也要作废，不会把上一次选的窗口分享出去。
            try {
                var portalLabel = portalSource.id.startsWith('screen:')
                    ? getGenericScreenSourceLabel(portalSource.id)
                    : getScreenSourceDisplayName(portalSource, null);
                await selectScreenSource(
                    portalSource.id, portalSource.name, portalLabel, null, { force: true }
                );
            } catch (error) {
                console.warn('[屏幕源] 采用系统对话框选择的来源失败:', error);
            }
        }

        // 用户取消系统对话框或列来源失败：保留提示，放回当前来源摘要和按钮以便
        // 重试——选择本身没有变，面板不应看起来像来源没了。无论这次是从延迟
        // 按钮还是直接点击（含键盘）触发的都适用。
        function appendRetryButtonIfRequested() {
            if (renderOptions.retryOnFailure === true) {
                appendCurrentSourceSummary(screenPopup);
                appendDeferredLoadButton(screenPopup, renderOptions);
            }
        }

        // 点选列表里的来源前确认它仍然存在。会弹系统对话框的桌面端（Linux
        // 门户）不能为了确认再枚举一次，列表本身就是用户刚在对话框里选的；
        // 枚举失败也放行，开始分享时还有原有的校验。
        async function checkListedScreenSourceAvailable(sourceId: string): Promise<ChooseSource> {
            if (desktopSourceEnumerationMayPrompt(desktopProvider)) {
                return { available: true, currentIds: null, source: null };
            }
            try {
                var currentSources = await window.invokeDesktopCaptureWithTimeout(
                    desktopProvider,
                    'getSources',
                    [{ types: ['window', 'screen'], thumbnailSize: { width: 0, height: 0 } }]
                );
                var currentIds = new Set((currentSources || []).map(function (s) {
                    return s && s.id;
                }));
                var currentSource = (currentSources || []).find(function (s) {
                    return s && s.id === sourceId;
                }) || null;
                return {
                    available: !!currentSource,
                    currentIds: currentIds,
                    source: currentSource
                };
            } catch (error) {
                console.warn('[屏幕源] 确认来源是否存在失败，按原选择继续:', error);
                return { available: true, currentIds: null, source: null };
            }
        }

        // 把列表里已经不存在的来源去掉，避免用户再点到它们。
        function dropUnavailableScreenSourceOptions(targetPopup: HTMLElement, currentIds: Set<string> | null) {
            if (!currentIds) return;
            targetPopup.querySelectorAll<HTMLElement>('.screen-source-option').forEach(function (option) {
                if (!currentIds.has(option.dataset.sourceId || '')) option.remove();
            });
            // 分组被移空就连标题一起隐藏，不留一块空网格。
            targetPopup.querySelectorAll<HTMLElement>('.screen-source-group-label').forEach(function (groupLabel) {
                var grid = groupLabel.nextElementSibling as HTMLElement | null;
                if (grid && !grid.querySelector('.screen-source-option')) {
                    groupLabel.style.display = 'none';
                    grid.style.display = 'none';
                }
            });
            // 还有窗口时按当前筛选重算可见数；窗口全没了就把筛选框也收起。
            var titleFilter = targetPopup.querySelector('.screen-source-title-filter');
            if (titleFilter) {
                if (targetPopup.querySelector('.screen-source-option[data-source-id^="window:"]')) {
                    titleFilter.dispatchEvent(new Event('input'));
                } else if (titleFilter.parentElement) {
                    titleFilter.parentElement.style.display = 'none';
                }
            }
        }

        function appendDeferredLoadButton(targetPopup: ScreenPopup, deferredOptions: RenderOptions, buttonText?: string) {
            // 通用按钮组件（static/neko-ui.js）。类名 screen-source-deferred-load 保留，别处按它找这个按钮。
            var deferredLoadButton = window.NekoUI.createButton({
                label: buttonText || (window.t
                    ? window.t('app.screenSource.clickToChoose')
                    : '点击选择屏幕来源'),
                variant: 'secondary',
                block: true,
                className: 'screen-source-deferred-load'
            });
            deferredLoadButton.dataset.nekoScreenSourceDeferredLoad = '';
            deferredLoadButton.addEventListener('click', function (event) {
                event.stopPropagation();
                if (!targetPopup.isConnected || !deferredLoadButton.isConnected) return;
                var loadOptions = Object.assign({}, deferredOptions, {
                    deferEnumeration: false,
                    retryOnFailure: true
                });
                Promise.resolve(window.renderFloatingScreenSourceList(targetPopup, loadOptions))
                    .then(function (rendered) {
                        if (typeof deferredOptions.onDeferredRender === 'function') {
                            deferredOptions.onDeferredRender(rendered);
                        }
                    })
                    .catch(function (error) {
                        console.warn('[屏幕源] 加载屏幕来源失败:', error);
                    });
            });
            targetPopup.appendChild(deferredLoadButton);
            return deferredLoadButton;
        }

        try {
            // 显示加载中
            screenPopup.innerHTML = '';
            var loadingItem = document.createElement('div');
            loadingItem.textContent = window.t ? window.t('app.screenSource.loading') : '加载中...';
            loadingItem.style.padding = '12px';
            loadingItem.style.color = 'var(--neko-popup-text-sub)';
            loadingItem.style.fontSize = '13px';
            loadingItem.style.textAlign = 'center';
            screenPopup.appendChild(loadingItem);

            // 第一阶段只枚举来源元数据。Electron 明确允许用 0x0 跳过每个窗口的
            // 缩略图捕获，名称返回后立即绘制，完整图片在第二阶段后台补齐。
            var sources = await provider.getSources({
                types: ['window', 'screen'],
                thumbnailSize: { width: 0, height: 0 }
            });

            // Wayland 的 xdg-desktop-portal 只返回用户在系统对话框里选中的那一个
            // 来源，它在结果里的位置不是物理屏幕序号。
            var isPortalPick = desktopSourceEnumerationMayPrompt(desktopProvider)
                && !!sources && sources.length === 1;

            if (!isPopupAvailable()) {
                // 系统对话框期间面板被收起（例如对话框关闭后指针落回左侧菜单）。
                // 这仍是用户在系统层面的明确选择，照常采用，只跳过渲染；同一个
                // 容器已经开始了更新的一轮渲染时交给那一轮。
                if (isPortalPick && screenPopup._screenSourceRenderToken === renderToken) {
                    adoptPortalSource(sources[0]);
                }
                return false;
            }

            screenPopup.innerHTML = '';

            if (!sources || sources.length === 0) {
                // 会弹系统对话框的桌面端返回空列表，基本就是用户取消了对话框；
                // 这时「没有可用的屏幕源」会误导，只留当前来源和重试按钮。
                var portalCancelled = renderOptions.retryOnFailure === true
                    && desktopSourceEnumerationMayPrompt(desktopProvider);
                if (!portalCancelled) {
                    var noSourcesItem = document.createElement('div');
                    noSourcesItem.textContent = window.t ? window.t('app.screenSource.noSources') : '没有可用的屏幕源';
                    noSourcesItem.style.padding = '12px';
                    noSourcesItem.style.color = 'var(--neko-popup-text-sub)';
                    noSourcesItem.style.fontSize = '13px';
                    noSourcesItem.style.textAlign = 'center';
                    screenPopup.appendChild(noSourcesItem);
                }
                appendRetryButtonIfRequested();
                return false;
            }

            // 分组：屏幕和窗口
            var screens = sources.filter(function (s) { return s.id.startsWith('screen:'); });
            var windows = sources.filter(function (s) { return s.id.startsWith('window:'); });
            var previewHosts = new Map<string, SourcePreview>();

            // Electron 的 source ID 只适合当前枚举结果；显式开启“记住窗口”后，
            // 用规范化标题重新解析当前 ID。只有唯一精确匹配才恢复，避免同名窗口误选。
            // 系统对话框的结果本身就是用户这次的明确选择，下面按新选择处理；
            // 这里若按旧标题比对，会在换窗口时先把进行中的分享停掉。
            if (!isPortalPick) {
                reconcileRememberedWindowSource(sources);
            }
            refreshSelectedScreenSourceLabelFromSources(screens, windows, {
                partial: isPortalPick
            });

            function previewFrameStyles() {
                return {
                    width: '100%',
                    maxWidth: '90px',
                    height: '56px',
                    borderRadius: '4px',
                    border: '1px solid var(--neko-popup-separator)',
                    marginBottom: '4px',
                    boxSizing: 'border-box',
                    overflow: 'hidden'
                };
            }

            function renderPreviewLoading(host: HTMLElement) {
                host.innerHTML = '';
                host.className = 'screen-source-thumbnail screen-source-thumbnail-loading';
                host.textContent = window.t ? window.t('app.screenSource.loading') : 'Loading...';
                Object.assign(host.style, previewFrameStyles(), {
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    padding: '4px',
                    background: 'var(--neko-screen-placeholder-bg, #f5f5f5)',
                    color: 'var(--neko-popup-text-sub)',
                    fontSize: '10px',
                    textAlign: 'center'
                });
            }

            function renderPreviewFallback(host: HTMLElement, source: ScreenSource) {
                host.innerHTML = '';
                host.className = 'screen-source-thumbnail screen-source-thumbnail-fallback';
                host.textContent = source.id.startsWith('screen:') ? '\uD83D\uDDA5\uFE0F' : '\uD83E\uDE9F';
                Object.assign(host.style, previewFrameStyles(), {
                    display: 'flex',
                    alignItems: 'center',
                    justifyContent: 'center',
                    background: 'var(--neko-screen-placeholder-bg, #f5f5f5)',
                    fontSize: '24px'
                });
            }

            function sourceThumbnailDataUrl(source: ScreenSource) {
                if (!source || !source.thumbnail) return '';
                if (typeof source.thumbnail === 'string') return source.thumbnail;
                if (typeof source.thumbnail.toDataURL === 'function') {
                    return source.thumbnail.toDataURL();
                }
                return '';
            }

            function renderPreviewImage(host: HTMLElement, source: ScreenSource) {
                var thumbnailDataUrl = '';
                try {
                    thumbnailDataUrl = sourceThumbnailDataUrl(source);
                    if (!thumbnailDataUrl || thumbnailDataUrl.trim() === '') {
                        throw new Error('thumbnail data URL is empty');
                    }
                } catch (error) {
                    console.warn('[屏幕源] 缩略图转换失败，使用占位图:', error);
                    renderPreviewFallback(host, source);
                    return false;
                }

                host.innerHTML = '';
                host.className = 'screen-source-thumbnail screen-source-thumbnail-ready';
                Object.assign(host.style, previewFrameStyles(), {
                    display: 'block',
                    padding: '0',
                    background: 'var(--neko-screen-placeholder-bg, #f5f5f5)'
                });
                var thumb = document.createElement('img');
                thumb.alt = '';
                thumb.src = thumbnailDataUrl;
                thumb.onerror = function () { renderPreviewFallback(host, source); };
                Object.assign(thumb.style, {
                    display: 'block',
                    width: '100%',
                    height: '100%',
                    objectFit: 'cover'
                });
                host.appendChild(thumb);
                return true;
            }

            // 创建网格容器的辅助函数
            function createGridContainer() {
                var grid = document.createElement('div');
                Object.assign(grid.style, {
                    display: 'grid',
                    gridTemplateColumns: 'repeat(3, 1fr)',
                    gap: '8px',
                    padding: '6px',
                    width: '100%',
                    boxSizing: 'border-box'
                });
                return grid;
            }

            // 创建屏幕源选项元素（网格样式：垂直布局，名字在下）
            function createSourceOption(source: ScreenSource, screenIndex?: SourceIndex) {
                // 系统对话框只返回用户选的那一块屏幕时，它在列表里排第一不代表
                // 它是第 1 块显示器，与副标题一样只显示「屏幕」。
                var displayName = isPortalPick && source.id.startsWith('screen:')
                    ? getGenericScreenSourceLabel(source.id)
                    : getScreenSourceDisplayName(source, screenIndex);
                var option: SourceCard = document.createElement('div');
                option.className = 'screen-source-option';
                option.dataset.sourceId = source.id;
                option.dataset.sourceName = source.name || '';
                option.dataset.sourceSearchText = normalizeScreenSourceTitle(source.name || displayName);
                Object.assign(option.style, {
                    display: 'flex',
                    flexDirection: 'column',
                    alignItems: 'center',
                    padding: '4px',
                    cursor: 'pointer',
                    borderRadius: '6px',
                    border: '2px solid transparent',
                    transition: 'all 0.2s ease',
                    background: 'transparent',
                    boxSizing: 'border-box',
                    minWidth: '0'  // 允许收缩
                });

                if (S.selectedScreenSourceId === source.id) {
                    option.classList.add('selected');
                    option.style.background = 'var(--neko-popup-selected-bg)';
                    option.style.borderColor = '#4f8cff';
                }

                // 名称阶段先保留与最终图片一致的 90x56 预览区域。
                var previewHost = document.createElement('div');
                // 元数据请求明确使用 0x0 跳过缩略图；Electron 仍可能返回
                // truthy 但为空的 NativeImage，因此这里始终等待第二阶段结果。
                renderPreviewLoading(previewHost);
                previewHosts.set(source.id, { host: previewHost, source: source });
                option.appendChild(previewHost);

                // 名称（在缩略图下方，允许多行）
                var label = document.createElement('span');
                label.className = 'screen-source-option-label';
                label.textContent = displayName || source.name || '';
                if (source.name) {
                    label.title = source.name;
                    option.title = source.name;
                }
                Object.assign(label.style, {
                    fontSize: '10px',
                    color: 'var(--neko-popup-text)',
                    width: '100%',
                    textAlign: 'center',
                    lineHeight: '1.3',
                    wordBreak: 'break-word',
                    display: '-webkit-box',
                    WebkitLineClamp: '2',
                    WebkitBoxOrient: 'vertical',
                    overflow: 'hidden',
                    height: '26px'
                });
                option.appendChild(label);

                option.addEventListener('click', async function (e) {
                    e.stopPropagation();
                    var clickToken = {};
                    latestScreenSourceClickToken = clickToken;
                    var clickChoiceGeneration = screenSourceChoiceGeneration;
                    var clickRenderToken = screenPopup._screenSourceRenderToken;
                    // 列表是枚举那一刻的快照：期间关掉的窗口还列在这里。选中
                    // 一个已不存在的来源，开始分享时会退回到分享整块屏幕，所
                    // 以点下时先确认它还在，不在就提示重新选，不改动当前选择。
                    // 确认期间开始分享要等这次确认结束，不能先拿上一个来源开播。
                    var releaseValidation = holdScreenShareStartForSourceValidation(clickToken);
                    var availability;
                    try {
                        availability = await checkListedScreenSourceAvailable(source.id);
                    } catch (error) {
                        releaseValidation('superseded');
                        throw error;
                    }
                    try {
                        // 下面的判断都是同步的；每条出口都带上结果放行等待中的启动。
                        // 选中时在 selectScreenSource 同步写入选择之前放行，等待的
                        // 启动在之后的微任务里才继续，读到的已是新选择。
                        // 确认期间又点了别的项（任一列表），或者出现过更新的选择（例
                        // 如另一个窗口选了别的来源，哪怕之后又改回来）：这次点击作
                        // 废，不能覆盖更新的选择。后台只是清空选择时不算。
                        if (latestScreenSourceClickToken !== clickToken
                            || clickChoiceGeneration !== screenSourceChoiceGeneration) {
                            releaseValidation('superseded');
                            return;
                        }
                        // 列表在确认期间重新渲染过（关掉又打开）：不拿旧快照去改新
                        // 列表，但来源确认存在时选择照常生效。
                        var renderIsCurrent = screenPopup._screenSourceRenderToken === clickRenderToken;
                        // 列表已换成新一轮渲染：选中前和新列表里这张卡片的标题对一下，
                        // 对不上（或新列表里没有它）就不选，请用户在新列表里重新点。
                        if (!renderIsCurrent && availability.available) {
                            const freshCard = Array.from(screenPopup.querySelectorAll<HTMLElement>('.screen-source-option'))
                                .reverse().find(card => card.dataset.sourceId === source.id);
                            // 确认失败（拿不到最新标题）时用旧卡片上的标题去对。
                            var expectedName = availability.source
                                ? String(availability.source.name || '')
                                : (option.dataset.sourceName || '');
                            if (!freshCard || expectedName !== (freshCard.dataset.sourceName || '')) {
                                releaseValidation('rejected');
                                return;
                            }
                        }
                        if (!availability.available) {
                            releaseValidation('rejected');
                            if (renderIsCurrent) {
                                dropUnavailableScreenSourceOptions(screenPopup, availability.currentIds);
                            }
                            window.showStatusToast(
                                safeT(
                                    'app.screenSource.sourceClosed',
                                    '所选来源已不存在（窗口可能已关闭），请重新选择'
                                ),
                                4000
                            );
                            return;
                        }
                        // 标题和卡片上的不一样：可能只是窗口改了标题，也可能这个 id
                        // 已经换成了另一个窗口。先把卡片刷新成当前标题、请用户确认
                        // 后再点一次，不直接选中，免得分享出用户没看到的窗口。卡片
                        // 上记的名称一并更新，之后打开「记住窗口」读到的是当前标题。
                        // 复用缓存时就地改过名的卡片（缩略图还是旧的）同样要确认。
                        // 只拦一次：标题一直在变的窗口（下载进度、闪烁的未读提示）
                        // 每次确认都会不同，用户看过新标题后再点就直接选中。
                        var current = availability.source;
                        // 窗口的空标题也算变化：卡片上留着非空的旧标题时，空标题
                        // 可能就是 id 被别的（没有标题的）窗口复用了。
                        var currentName = current ? String(current.name || '') : '';
                        var renamed = !!current
                            && (currentName !== '' || source.id.startsWith('window:'))
                            && currentName !== (option.dataset.sourceName || '');
                        // 只对窗口确认：显示器卡片显示的是序号，名称变了也不会误导。
                        var needsConfirm = source.id.startsWith('window:')
                            && (renamed || option._nekoRenameNeedsConfirm === true);
                        if (needsConfirm && !option._nekoRenameAcknowledged) {
                            releaseValidation('rejected');
                            // 旧列表的卡片已不在屏幕上，没法让用户在它上面确认。
                            if (!renderIsCurrent) return;
                            if (renamed) applyScreenSourceOptionName(option, currentName);
                            option._nekoRenameAcknowledged = true;
                            option._nekoRenameNeedsConfirm = false;
                            // 已确认的标题可能就是空串，照实显示，不退回旧标题。
                            var shownName = option.dataset.sourceName !== undefined
                                ? option.dataset.sourceName : (source.name || '');
                            window.showStatusToast(
                                window.t
                                    ? window.t('app.screenSource.sourceRenamed', { source: shownName })
                                    : '这个窗口的标题已变为「' + shownName + '」，确认是它后请再点一次',
                                4000
                            );
                            return;
                        }
                        if (renamed && renderIsCurrent) {
                            applyScreenSourceOptionName(option, currentName);
                        }
                        option._nekoRenameAcknowledged = false;
                        option._nekoRenameNeedsConfirm = false;
                        // 用卡片上已确认的标题，空串也照用（窗口标题可能确实变成了空）。
                        var selectedName = renamed ? currentName
                            : (option.dataset.sourceName !== undefined
                                ? option.dataset.sourceName : source.name);
                        releaseValidation('committed');
                        // 系统对话框只返回一块屏幕时，它的列表位置不是显示器序号。
                        await selectScreenSource(
                            source.id,
                            selectedName,
                            source.id.startsWith('window:') ? selectedName : displayName,
                            isPortalPick && source.id.startsWith('screen:') ? null : screenIndex
                        );
                    } finally {
                        // 兜底：任何意外出口都放行等待中的启动（已放行过则无效）。
                        releaseValidation('superseded');
                    }
                });

                option.addEventListener('mouseenter', function () {
                    if (!option.classList.contains('selected')) {
                        option.style.background = 'var(--neko-popup-hover)';
                    }
                });
                option.addEventListener('mouseleave', function () {
                    if (!option.classList.contains('selected')) {
                        option.style.background = 'transparent';
                    }
                });

                return option;
            }

            var windowGrid: HTMLDivElement | null = null;
            var noWindowMatchesItem: HTMLDivElement | null = null;
            if (windows.length > 0) {
                var filterWrap = document.createElement('div');
                Object.assign(filterWrap.style, {
                    padding: '2px 6px 6px',
                    flexShrink: '0'
                });
                var titleFilterInput = document.createElement('input');
                titleFilterInput.type = 'search';
                titleFilterInput.className = 'screen-source-title-filter';
                titleFilterInput.placeholder = window.t
                    ? window.t('app.screenSource.titleFilterPlaceholder')
                    : '筛选窗口标题';
                titleFilterInput.setAttribute(
                    'aria-label',
                    window.t ? window.t('app.screenSource.titleFilterAriaLabel') : '按标题筛选窗口'
                );
                Object.assign(titleFilterInput.style, {
                    width: '100%',
                    height: '28px',
                    padding: '4px 9px',
                    boxSizing: 'border-box',
                    border: '1px solid var(--neko-popup-separator)',
                    borderRadius: '6px',
                    outline: 'none',
                    background: 'var(--neko-popup-bg)',
                    color: 'var(--neko-popup-text)',
                    fontSize: '12px'
                });
                titleFilterInput.addEventListener('focus', function () {
                    titleFilterInput.style.borderColor = '#4f8cff';
                });
                titleFilterInput.addEventListener('blur', function () {
                    titleFilterInput.style.borderColor = 'var(--neko-popup-separator)';
                });
                titleFilterInput.addEventListener('input', function () {
                    if (!windowGrid) return;
                    var query = normalizeScreenSourceTitle(titleFilterInput.value);
                    var visibleCount = 0;
                    windowGrid.querySelectorAll<HTMLElement>('.screen-source-option').forEach(function (option) {
                        var visible = !query || (option.dataset.sourceSearchText || '').indexOf(query) !== -1;
                        option.hidden = !visible;
                        option.style.display = visible ? 'flex' : 'none';
                        if (visible) visibleCount += 1;
                    });
                    if (noWindowMatchesItem) {
                        noWindowMatchesItem.hidden = visibleCount !== 0;
                    }
                });
                filterWrap.appendChild(titleFilterInput);
                screenPopup.appendChild(filterWrap);
            }

            // 添加屏幕列表（网格布局）
            if (screens.length > 0) {
                var screenLabel = document.createElement('div');
                screenLabel.className = 'screen-source-group-label screen-source-screen-label';
                screenLabel.textContent = window.t ? window.t('app.screenSource.screens') : '屏幕';
                Object.assign(screenLabel.style, {
                    padding: '4px 8px',
                    fontSize: '11px',
                    color: 'var(--neko-popup-text-sub)',
                    fontWeight: '600',
                    textTransform: 'uppercase'
                });
                screenPopup.appendChild(screenLabel);

                var screenGrid = createGridContainer();
                screens.forEach(function (source, index) {
                    screenGrid.appendChild(createSourceOption(source, index));
                });
                screenPopup.appendChild(screenGrid);
            }

            // 添加窗口列表（网格布局）
            if (windows.length > 0) {
                var windowLabel = document.createElement('div');
                windowLabel.className = 'screen-source-group-label screen-source-window-label';
                windowLabel.textContent = window.t ? window.t('app.screenSource.windows') : '窗口';
                Object.assign(windowLabel.style, {
                    padding: '4px 8px',
                    fontSize: '11px',
                    color: 'var(--neko-popup-text-sub)',
                    fontWeight: '600',
                    textTransform: 'uppercase',
                    marginTop: '8px'
                });
                screenPopup.appendChild(windowLabel);

                const cards = createGridContainer();
                windowGrid = cards;
                windows.forEach(function (source) {
                    cards.appendChild(createSourceOption(source, null));
                });
                screenPopup.appendChild(windowGrid);

                noWindowMatchesItem = document.createElement('div');
                noWindowMatchesItem.className = 'screen-source-no-window-matches';
                noWindowMatchesItem.textContent = window.t
                    ? window.t('app.screenSource.noWindowMatches')
                    : '没有匹配的窗口';
                noWindowMatchesItem.hidden = true;
                Object.assign(noWindowMatchesItem.style, {
                    padding: '8px 12px',
                    color: 'var(--neko-popup-text-sub)',
                    fontSize: '12px',
                    textAlign: 'center'
                });
                screenPopup.appendChild(noWindowMatchesItem);
            }

            // 系统对话框里选中的来源：用户已经选过一次，直接采用，不要求在列表里
            // 再点一次。屏幕不知道是第几块，名称退回通用的「屏幕」。
            // 不等采用完成就返回：分享进行中时采用要走完停止、等待、重新开始，
            // 调用方得先拿到渲染结果去定位面板、接上悬停保持。采用期间马上再选
            // 也安全：新选择会换掉换源重启令牌，并让还在等待的启动作废。
            if (isPortalPick) {
                adoptPortalSource(sources[0]);
            }

            // Linux portal 的来源枚举可能再次弹出系统选择器。名称阶段已经完成
            // 一次必要枚举，此类 provider 不再为缩略图重复请求。
            if (desktopSourceEnumerationMayPrompt(desktopProvider)) {
                previewHosts.forEach(function (entry) {
                    renderPreviewFallback(entry.host, entry.source);
                });
                // 换来源要重新枚举（Wayland 下会再次弹出系统对话框）。保留同一个
                // 按钮，点击设置行时 _nekoOnExplicitOpen 也能找到它。
                var chooseAgainButton = appendDeferredLoadButton(
                    screenPopup,
                    renderOptions,
                    window.t ? window.t('app.screenSource.chooseAgain') : '重新选择屏幕来源'
                );
                chooseAgainButton.style.marginTop = '6px';
                return true;
            }

            // 第二阶段在后台获取整批缩略图。N.E.K.O.-PC 对这个显式缓存请求
            // 做 60 秒单快照缓存和 in-flight 去重；旧弹窗的迟到结果不会越过 token。
            Promise.resolve().then(function () {
                var thumbnailOptions: SourceQuery = {
                    types: ['window', 'screen'],
                    thumbnailSize: { width: 160, height: 100 },
                    thumbnailCache: true
                };
                var configuredTimeoutMs = Number(C.SCREEN_SOURCE_THUMBNAIL_TIMEOUT);
                var thumbnailTimeoutMs = Number.isFinite(configuredTimeoutMs) && configuredTimeoutMs > 0
                    ? configuredTimeoutMs
                    : 15000;
                return window.invokeDesktopCaptureWithTimeout(
                    desktopProvider,
                    'getSources',
                    [thumbnailOptions],
                    thumbnailTimeoutMs
                );
            }).then(function (thumbnailSources) {
                if (!isPopupAvailable()) return;
                var thumbnailsById = new Map<string, ScreenSource>();
                (thumbnailSources || []).forEach(function (source) {
                    thumbnailsById.set(source.id, source);
                });
                previewHosts.forEach(function (entry, sourceId) {
                    var thumbnailSource = thumbnailsById.get(sourceId);
                    if (thumbnailSource && thumbnailSource.thumbnail) {
                        renderPreviewImage(entry.host, thumbnailSource);
                    } else {
                        renderPreviewFallback(entry.host, entry.source);
                    }
                });
            }).catch(function (error) {
                console.error('[屏幕源] 获取缩略图失败:', error);
                if (!isPopupAvailable()) return;
                previewHosts.forEach(function (entry) {
                    renderPreviewFallback(entry.host, entry.source);
                });
            });

            return true;
        } catch (error) {
            if (!isPopupAvailable()) return false;
            console.error('[屏幕源] 获取屏幕源失败:', error);
            screenPopup.innerHTML = '';
            var errorItem = document.createElement('div');
            errorItem.textContent = window.t ? window.t('app.screenSource.loadFailed') : '获取屏幕源失败';
            errorItem.style.padding = '12px';
            errorItem.style.color = '#dc3545';
            errorItem.style.fontSize = '13px';
            errorItem.style.textAlign = 'center';
            screenPopup.appendChild(errorItem);
            appendRetryButtonIfRequested();
            return false;
        }
    };

    // ======================== getSelectedScreenSourceId ========================
    window.getSelectedScreenSourceId = function () { return S.selectedScreenSourceId; };
    window.getSelectedScreenSourceLabel = getSelectedScreenSourceLabel;

    // ======================== detectScreenshotCaptureType ========================
    /**
     * 判断截图的捕获类型，用于正确映射 Avatar 坐标。
     *
     * @param {MediaStream|null} stream - 捕获流（如有）
     * @param {string|null} sourceId - Electron desktopCapturer 源 ID（如有）
     * @returns {'screen'|'viewport'|null}
     *   'screen'   — 全屏/整个桌面截图，坐标需从视口映射到屏幕
     *   'viewport' — 浏览器窗口/标签页截图，坐标直接映射
     *   null       — 无法确定或不应叠加（如其他应用窗口、手机相机等）
     */
    function detectScreenshotCaptureType(stream?: MediaStream | null, sourceId?: SourceId): CaptureType {
        // Electron source ID: 'screen:0:0' → 全屏, 'window:12345' → 窗口
        if (sourceId) {
            if (sourceId.startsWith('screen:')) return 'screen';
            // Electron 窗口源 — 可能是浏览器自身或其他 app
            // 如果是其他 app 窗口，Avatar 不在截图中，应返回 null。
            // 暂时保守返回 null（窗口截图不叠加）。
            return null;
        }

        // getDisplayMedia / 缓存流: 检查 displaySurface
        if (stream) {
            try {
                var tracks = stream.getVideoTracks();
                for (var i = 0; i < tracks.length; i++) {
                    var settings = tracks[i].getSettings();
                    if (settings.displaySurface === 'monitor') return 'screen';
                    if (settings.displaySurface === 'window') return null; // 窗口截图不叠加
                    if (settings.displaySurface === 'browser') return 'viewport'; // 标签页
                }
            } catch (e) { /* ignore */ }
            // displaySurface 可能不可用（部分浏览器），无法确定
            return null;
        }

        return null;
    }
    mod.detectScreenshotCaptureType = detectScreenshotCaptureType;

    // ======================== 多显示器闸门 ========================
    // getAvatarScreenPosition 的 'screen' 分支用 window.screenX（虚拟桌面全局坐标）
    // 当原点、用 window.screen.width（当前所在显示器尺寸）当归一化分母，两个参考系
    // 差一个「当前显示器 bounds 原点」。单屏下该原点恒为 0 所以结果正确；多屏下
    // 「捕获副屏 / Pet 窗口在主屏」会算出一个落在 [0,1] 内的错误坐标，把注解叠到
    // 另一块屏的截图上。
    //
    // 要把参考系修对，必须知道「被捕获的是哪块屏」，而整条链路都不携带这个信息：
    // sourceId 只被 startsWith('screen:') 判一下就丢弃，getSettings() 里没有任何
    // 显示器标识，运行时又不能重新 getSources（Linux Portal 会再弹系统窗口）。
    // 所以这里只做闸门：确认是多屏就不叠。宁可不叠，也不叠到错误的屏上。
    var multiDisplayCache: boolean | null = null;   // true / false / null(未知)
    var multiDisplayCacheAt = 0;
    // 桥上没有显示器拓扑变更事件（electronScreen 只有 getAllDisplays /
    // getCurrentDisplay / getCursorPoint / getDesktopCoordinateSnapshot /
    // getPrimaryDisplayInfo / moveWindowToDisplay），只能按 TTL 重查：一次查完就
    // 永久缓存的话，笔记本插上外接屏之后闸门会一直按单屏放行。
    var MULTI_DISPLAY_CACHE_TTL_MS = 5000;

    function refreshMultiDisplayCache() {
        // 无条件先打时间戳，失败/没有桥时也算「这一轮问过了」：否则查询失败会让
        // multiDisplayCache 一直是 null，下面的节流判据就永远放行，持续分享时
        // 变成每帧一次 IPC（还会叠出多个在途请求）。
        multiDisplayCacheAt = Date.now();
        var bridge = window.electronScreen;
        if (!bridge || typeof bridge.getAllDisplays !== 'function') return;
        try {
            Promise.resolve(bridge.getAllDisplays()).then(function (list) {
                if (list && typeof list.length === 'number') {
                    multiDisplayCache = list.length > 1;
                }
            }).catch(function () { /* 拿不到就保持上一次的判断 */ });
        } catch (e) { /* 拿不到就保持上一次的判断 */ }
    }

    function isKnownMultiDisplay() {
        // Chromium 的 Screen.isExtended 不需要权限，且随拓扑实时变化，是最直接的信号。
        // 拿不到时退回 electronScreen 缓存；两者都拿不到就返回 false，
        // 即逐字沿用改动前的行为（单屏用户与纯浏览器场景不受本闸门影响）。
        if (window.screen && typeof window.screen.isExtended === 'boolean') {
            return window.screen.isExtended;
        }
        // 刷新是 fire-and-forget：本次仍用上一轮的值，拓扑变化最多晚 TTL + 一次 IPC
        // 生效。不 await 是因为这条在截图路径上，持续分享时每秒都会问一次。
        // 节流只看时间戳，不看缓存是否还是未知——查询失败时 multiDisplayCache 会
        // 一直是 null，若把它放进判据就等于不节流。
        if (multiDisplayCacheAt === 0
            || (Date.now() - multiDisplayCacheAt) > MULTI_DISPLAY_CACHE_TTL_MS) {
            refreshMultiDisplayCache();
        }
        return multiDisplayCache === true;
    }
    mod.isKnownMultiDisplay = isKnownMultiDisplay;

    // ======================== getAvatarScreenPosition ========================
    /**
     * 获取 Avatar 模型在截图图片坐标系中的归一化位置（0-1）。
     *
     * 根据 captureType 做不同的坐标映射：
     *  - 'viewport': 截图内容 = 浏览器视口，直接用 viewport 坐标归一化
     *  - 'screen':   截图内容 = 整个屏幕，需要加上浏览器窗口在屏幕上的偏移
     *  - null:       不叠加，返回 null
     *
     * @param {'screen'|'viewport'|null} captureType
     * @returns {{ centerX: number, centerY: number, width: number, height: number } | null}
     */
    function getAvatarScreenPosition(captureType: CaptureType) {
        if (!captureType) return null;

        // 如果 live2d-container 被最小化/隐藏，截图中无 Avatar
        var container = document.getElementById('live2d-container');
        if (container && (container.classList.contains('minimized') ||
            getComputedStyle(container).visibility === 'hidden')) {
            return null;
        }

        // --- 第一步：获取 Avatar 在视口 CSS 像素中的绝对坐标 ---
        var avatarCx = NaN, avatarCy = NaN, avatarW = 0, avatarH = 0;

        // Live2D (PIXI) — getBounds 返回的就是视口像素坐标
        if (window.live2dManager && typeof window.live2dManager.getModelScreenBounds === 'function') {
            try {
                var bounds = window.live2dManager.getModelScreenBounds();
                if (bounds && bounds.width > 0 && bounds.height > 0) {
                    avatarCx = bounds.centerX;
                    avatarCy = bounds.centerY;
                    avatarW = bounds.width;
                    avatarH = bounds.height;
                }
            } catch (e) { /* ignore */ }
        }

        // VRM (Three.js)
        var THREE = window.THREE;
        if (isNaN(avatarCx) && THREE && window.vrmManager) {
            try {
                var vrm = window.vrmManager;
                var model = (typeof vrm.getCurrentModel === 'function' ? vrm.getCurrentModel() : vrm.currentModel);
                if (model && model.vrm && model.vrm.scene && vrm.camera) {
                    var canvas = vrm.renderer && vrm.renderer.domElement || document.getElementById('vrm-canvas');
                    if (canvas) {
                        var box = new THREE.Box3().setFromObject(model.vrm.scene);
                        var size3 = box.getSize(new THREE.Vector3());
                        var boxCenter = box.getCenter(new THREE.Vector3());
                        var cProj = boxCenter.clone().project(vrm.camera);
                        var cw = canvas.clientWidth || 1;
                        var ch = canvas.clientHeight || 1;
                        avatarCx = (cProj.x * 0.5 + 0.5) * cw;
                        avatarCy = (-cProj.y * 0.5 + 0.5) * ch;
                        var topPt = new THREE.Vector3(boxCenter.x, box.max.y, boxCenter.z).project(vrm.camera);
                        var botPt = new THREE.Vector3(boxCenter.x, box.min.y, boxCenter.z).project(vrm.camera);
                        avatarH = Math.abs((-topPt.y * 0.5 + 0.5) - (-botPt.y * 0.5 + 0.5)) * ch;
                        avatarW = avatarH * (size3.x / Math.max(size3.y, 0.01));
                        avatarW = Math.max(avatarW, 1);
                        avatarH = Math.max(avatarH, 1);
                    }
                }
            } catch (e) { /* ignore */ }
        }

        // MMD (Three.js)
        if (isNaN(avatarCx) && THREE && window.mmdManager) {
            try {
                var mmd = window.mmdManager;
                var mmdModel = (typeof mmd.getCurrentModel === 'function' ? mmd.getCurrentModel() : mmd.currentModel);
                if (mmdModel && mmdModel.mesh && mmd.camera) {
                    var mmdCanvas = mmd.renderer && mmd.renderer.domElement || mmd.canvas || document.getElementById('mmd-canvas');
                    if (mmdCanvas) {
                        var mbox = new THREE.Box3().setFromObject(mmdModel.mesh);
                        var msize = mbox.getSize(new THREE.Vector3());
                        var mc = mbox.getCenter(new THREE.Vector3());
                        var mcP = mc.clone().project(mmd.camera);
                        var mcw = mmdCanvas.clientWidth || 1;
                        var mch = mmdCanvas.clientHeight || 1;
                        avatarCx = (mcP.x * 0.5 + 0.5) * mcw;
                        avatarCy = (-mcP.y * 0.5 + 0.5) * mch;
                        var mtop = new THREE.Vector3(mc.x, mbox.max.y, mc.z).project(mmd.camera);
                        var mbot = new THREE.Vector3(mc.x, mbox.min.y, mc.z).project(mmd.camera);
                        avatarH = Math.abs((-mtop.y * 0.5 + 0.5) - (-mbot.y * 0.5 + 0.5)) * mch;
                        avatarW = avatarH * (msize.x / Math.max(msize.y, 0.01));
                        avatarW = Math.max(avatarW, 1);
                        avatarH = Math.max(avatarH, 1);
                    }
                }
            } catch (e) { /* ignore */ }
        }

        if (isNaN(avatarCx)) return null;

        // --- 第二步：根据 captureType 将视口像素坐标映射到截图坐标系 ---
        var refW, refH; // 截图所覆盖区域的 CSS 尺寸（用于归一化分母）

        if (captureType === 'screen') {
            // 多屏下无法判断截的是哪块屏，下面的坐标换算会算错屏，直接不叠。
            if (isKnownMultiDisplay()) return null;

            // 截图覆盖整个屏幕 → 坐标需加上浏览器窗口在屏幕上的偏移
            // viewportOrigin = windowOuter 的左上角 + chrome 偏移
            var chromeLeft = Math.round((window.outerWidth - window.innerWidth) / 2);
            var chromeTop = window.outerHeight - window.innerHeight - chromeLeft; // 减去等量底部边框
            var vpOriginX = (window.screenX || 0) + chromeLeft;
            var vpOriginY = (window.screenY || 0) + chromeTop;

            avatarCx += vpOriginX;
            avatarCy += vpOriginY;
            refW = window.screen.width || 1;
            refH = window.screen.height || 1;

            // 如果 Avatar 中心超出屏幕范围，说明不在截图内
            if (avatarCx < 0 || avatarCx > refW || avatarCy < 0 || avatarCy > refH) {
                return null;
            }
        } else {
            // 'viewport' — 截图覆盖浏览器视口
            refW = window.innerWidth || 1;
            refH = window.innerHeight || 1;
        }

        return {
            centerX: avatarCx / refW,
            centerY: avatarCy / refH,
            width:   avatarW / refW,
            height:  avatarH / refH
        };
    }
    mod.getAvatarScreenPosition = getAvatarScreenPosition;

    // ======================== Backward-compat window exports ========================
    // window 与 mod 上的同名导出是同一个函数（换源重启相关的包装）。
    mod.startScreenSharing = startScreenSharingSupersedingSourceSwitch;
    mod.stopScreening = pauseScreenFrameSender;
    mod.teardownScreenSharing = teardownScreenSharing;
    window.startScreenSharing = startScreenSharingSupersedingSourceSwitch;
    window.stopScreenSharing = stopScreenSharing;
    window.isScreenSharingStartPending = isScreenSharingStartPending;
    window.selectScreenSource = selectScreenSource;
    window.getScreenSourceDisplayName = getScreenSourceDisplayName;
    window.captureCanvasFrame = captureCanvasFrame;
    window.captureFrameFromStream = captureFrameFromStream;
    window.prepareRememberedWindowCapture = prepareRememberedWindowCapture;
    window.acquireOrReuseCachedStream = acquireOrReuseCachedStream;
    window.fetchBackendScreenshot = fetchBackendScreenshot;
    window.fetchBackendInteractiveScreenshot = fetchBackendInteractiveScreenshot;
    window.getMobileCameraStream = getMobileCameraStream;
    window.startScreenVideoStreaming = startScreenVideoStreaming;
    // stopScreening 只停发送（切换麦克风、隐私模式临时停用）；会话结束、
    // 报错等真正的收尾用 teardownScreenSharing，它还会取消换源重启和
    // 进行中的启动。
    window.stopScreening = pauseScreenFrameSender;
    window.teardownScreenSharing = teardownScreenSharing;
    window.scheduleScreenCaptureIdleCheck = scheduleScreenCaptureIdleCheck;
    window.syncFloatingScreenButtonState = syncFloatingScreenButtonState;
    window.getAvatarScreenPosition = getAvatarScreenPosition;
    window.detectScreenshotCaptureType = detectScreenshotCaptureType;
    window.clearSelectedScreenSource = clearSelectedScreenSource;
    window.maybeClearSourceOnNotFound = maybeClearSourceOnNotFound;

    // 预热多显示器缓存：electronScreen 桥是异步的，等到第一次截图再问就来不及，
    // 那一帧会按「未知 → 单屏」处理。screen.isExtended 可用时这一步是多余的。
    refreshMultiDisplayCache();

    // ======================== Export module ========================
    window.appScreen = mod;
}
