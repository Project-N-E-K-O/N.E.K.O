/**
 * frontend/app-shell/src/chat-host/bootstrap-state-and-geometry.ts
 * Host-side controller bootstrap state, preferences, and compact-surface geometry
 * (migrated from `static/app/app-react-chat-window/bootstrap-state-and-geometry.js`).
 *
 * Contract:
 * - Shares per-window state across app-shell domains through the private host context.
 * - Binds `I.state` and `I.lastRestorableChatSurfaceMode` into `I.shellStateMachine`
 *   during `initBootstrapStateAndGeometry()`.
 * - Strictly zero top-level side effects: all state, preferences listeners, and
 *   `I.*` bindings are initialized only when `initBootstrapStateAndGeometry()` runs.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import { getChatHostContext, requireBinding, requireHostFields, type ChatHostContext } from './context';
import type { SurfaceRect } from './host-contracts';
import type { CompactLayout, CompactSize, ScreenRect } from './layout-contracts';
import type { ChatSurfaceMode } from '@neko/shared-contracts';

import { VALID_COMPACT_CHAT_STATES } from '@neko/shared-contracts/chat-surface-protocol';

// The active compact↔minimized cycle. `full` is intentionally NOT here: it is
// the frozen legacy surface, entered only via an explicit setChatSurfaceMode
// ('full') (e.g. the NEKO-PC tray toggle), never by cycling through compact.
export const CHAT_SURFACE_MODE_SEQUENCE = ['compact', 'minimized'] as const;

// Full set of valid surface modes for normalization. Keeps `full` a first-class
// mode the host honors when set, without letting it pollute the compact cycle.
export const CHAT_SURFACE_MODES = ['full', 'compact', 'minimized'] as const;

const GALGAME_STORAGE_KEY = 'neko.reactChatWindow.galgameMode';
const CHAT_SURFACE_MODE_STORAGE_KEY = 'neko.reactChatWindow.chatSurfaceMode';
const CHAT_FONT_PRESET_STORAGE_KEY = 'neko.reactChatWindow.fontPreset';
const CHAT_FONT_PRESET_ATTRIBUTE = 'data-neko-chat-font-preset';
const COMPACT_CHAT_STATES = VALID_COMPACT_CHAT_STATES;

const MOBILE_MAX_HEIGHT_RATIO = 0.85;
const COMPACT_SURFACE_RESIZE_MAX_WIDTH = 720;
const COMPACT_SURFACE_MOBILE_MIN_WIDTH = 180;
const COMPACT_SURFACE_MOBILE_VIEWPORT_GUTTER = 16;
const COMPACT_SURFACE_POSITION_STORAGE_KEY = 'neko.reactChatWindow.compactSurfacePosition';
const IDLE_CAT1_COMPACT_MIRROR_TIMEOUT_MS = 1600;

export interface ChatHostCoreParts {
    restoreChatFontPresetPreference?: () => string;
    isCompactOnlyElectronRuntimeChatHost?: () => boolean;
    getCurrentChatSurfaceMode?: () => ChatSurfaceMode;
    isHomeCompactSurfaceRoute?: () => boolean;
    isDesktopHomeCompactSurfaceRoute?: () => boolean;
    getNextChatSurfaceMode?: (mode: ChatSurfaceMode) => ChatSurfaceMode;
    resetCompactChatState?: () => void;
    readGalgameModePreference?: () => boolean;
    getEffectiveGalgameEnabled?: () => boolean;
    applyGalgameBodyClass?: () => void;
    getEffectiveComposerAttachmentsVisible?: () => boolean;
    isCompactSurfaceManualDragReleaseGuardActive?: () => boolean;
    getElectronCompactLayoutOverride?: () => CompactLayout | null;
    getMobileMaxHeight?: () => number;
    $?: (id: string) => HTMLElement | null;
    isElectronChatWindow?: () => boolean;
    isSameWindowChatHost?: () => boolean;
    usesPageMinimizedBall?: () => boolean;
    isHostDragActive?: () => boolean;
    isElectronLinuxRuntime?: () => boolean;
    isMobileWidth?: () => boolean;
    isCompactHomeMinimizeBallEnabled?: () => boolean;
    isElectronCompactExternalBallEnabled?: () => boolean;
    isHomeCompactMinimizeBallRoute?: () => boolean;
    getCompactMinimizeBallAvatarBounds?: () => ScreenRect | null;
    shouldDelayCompactSurfaceOpenForModel?: () => boolean;
    getCompactSurfaceMobileWidthBounds?: () => { minWidth: number; maxWidth: number };
    getCompactSurfaceResizeMaxWidth?: () => number;
    clampCompactSurfacePosition?: (left: number, top: number, metrics: CompactSize) => { left: number; top: number };
    loadCompactSurfacePosition?: (metrics: CompactSize) => { left: number; top: number } | null;
    saveCompactSurfaceWidth?: (width: number) => void;
    getCompactSurfaceDesktopWindowBounds?: () => CompactLayout['windowBounds'];
    getCompactSurfaceResizeScreenRect?: (rect: SurfaceRect | null) => SurfaceRect | null;
    hideIdleCat1CompactMirror?: (reason?: string) => void;
    refreshIdleCat1CompactMirrorPosition?: () => void;
    getCompactSurfaceDesktopWindowX?: () => number;
}

function normalizeChatFontPreset(value: any): 'system' | 'handwritten' {
    return value === 'system' ? 'system' : 'handwritten';
}

function normalizeChatSurfaceMode(mode: unknown): ChatSurfaceMode {
    return CHAT_SURFACE_MODES.find(candidate => candidate === mode) ?? 'compact';
}

function normalizeCompactDesktopRect(raw: Partial<SurfaceRect> | null | undefined): ScreenRect | null {
    if (!raw) return null;
    const left = Number(raw.left);
    const top = Number(raw.top);
    const width = Number(raw.width);
    const height = Number(raw.height);
    if (!Number.isFinite(left) || !Number.isFinite(top) || !Number.isFinite(width) || !Number.isFinite(height)) {
        return null;
    }
    if (width <= 0 || height <= 0) return null;
    return {
        left,
        top,
        width,
        height,
        right: Number.isFinite(Number(raw.right)) ? Number(raw.right) : left + width,
        bottom: Number.isFinite(Number(raw.bottom)) ? Number(raw.bottom) : top + height,
    };
}

function serializeCompactSurfaceRectSnapshot(rect: any): string {
    const normalized = normalizeCompactDesktopRect(rect);
    if (!normalized) return '';
    return [
        Math.round(normalized.left),
        Math.round(normalized.top),
        Math.round(normalized.width),
        Math.round(normalized.height),
    ].join(':');
}

function getCompactDesktopLayoutAnchorSnapshot(layout: any): string {
    if (!layout) return '';
    const anchorVersion = Number(layout.anchorVersion);
    if (Number.isFinite(anchorVersion)) {
        return 'version:' + Math.round(anchorVersion);
    }
    const screenSnapshot = serializeCompactSurfaceRectSnapshot(layout.surfaceScreenRect);
    if (screenSnapshot) return 'screen:' + screenSnapshot;
    const pageSnapshot = serializeCompactSurfaceRectSnapshot(layout.surface);
    return pageSnapshot ? 'page:' + pageSnapshot : '';
}

function normalizeCompactDesktopWorkArea(raw: Partial<SurfaceRect & { x: number; y: number }> | null | undefined): ScreenRect | null {
    if (!raw) return null;
    const left = Number.isFinite(Number(raw.left)) ? Number(raw.left) : Number(raw.x);
    const top = Number.isFinite(Number(raw.top)) ? Number(raw.top) : Number(raw.y);
    const width = Number(raw.width);
    const height = Number(raw.height);
    if (!Number.isFinite(left) || !Number.isFinite(top) || !Number.isFinite(width) || !Number.isFinite(height)) {
        return null;
    }
    if (width <= 0 || height <= 0) return null;
    return {
        left,
        top,
        width,
        height,
        right: left + width,
        bottom: top + height,
    };
}

function normalizeCompactDesktopWindowBounds(raw: Parameters<typeof normalizeCompactDesktopWorkArea>[0]): CompactLayout['windowBounds'] {
    const area = normalizeCompactDesktopWorkArea(raw);
    if (!area) return null;
    return {
        x: area.left,
        y: area.top,
        width: area.width,
        height: area.height,
        left: area.left,
        top: area.top,
        right: area.right,
        bottom: area.bottom,
    };
}

function normalizeSurfaceGeometryRect(raw: any): { x: number; y: number; width: number; height: number } | null {
    if (!raw || typeof raw !== 'object') return null;
    const x = Number(raw.x !== undefined ? raw.x : raw.left);
    const y = Number(raw.y !== undefined ? raw.y : raw.top);
    const width = Number(raw.width);
    const height = Number(raw.height);
    if (!Number.isFinite(x) || !Number.isFinite(y) || !Number.isFinite(width) || !Number.isFinite(height)) {
        return null;
    }
    if (width <= 0 || height <= 0) return null;
    return { x, y, width, height };
}

function normalizeSurfaceZoomFactor(raw: any): number {
    const z = Number(raw);
    return Number.isFinite(z) && z > 0 ? Math.max(0.25, Math.min(5, z)) : 1;
}

function normalizeSurfaceViewportRevision(raw: any): number | null {
    if (raw === undefined || raw === null) return null;
    const rev = Number(raw);
    return Number.isFinite(rev) && rev >= 0 ? Math.floor(rev) : null;
}

function normalizeIdleCat1CompactMirrorAssetUrl(value: any): string {
    return String(value || '').split(/[?#]/, 1)[0];
}

export function initBootstrapStateAndGeometry(): ChatHostContext {
    const win = window as any;
    win.reactChatWindowHost = win.reactChatWindowHost || {};
    const I = getChatHostContext(win);

    I.BUNDLE_SRC = '/static/react/neko-chat/neko-chat-window.iife.js';
    I.STORAGE_LEFT_KEY = 'neko.reactChatWindow.left';
    I.STORAGE_TOP_KEY = 'neko.reactChatWindow.top';
    I.STORAGE_WIDTH_KEY = 'neko.reactChatWindow.width';
    I.STORAGE_HEIGHT_KEY = 'neko.reactChatWindow.height';

    function readChatFontPreset() {
        try {
            return normalizeChatFontPreset(window.localStorage.getItem(CHAT_FONT_PRESET_STORAGE_KEY));
        } catch (_) {
            return 'handwritten';
        }
    }

    function applyChatFontPreset(value: any) {
        const preset = normalizeChatFontPreset(value);
        if (typeof document !== 'undefined' && document.documentElement) {
            document.documentElement.setAttribute(CHAT_FONT_PRESET_ATTRIBUTE, preset);
        }
        return preset;
    }

    I.restoreChatFontPresetPreference = function restoreChatFontPresetPreference() {
        return applyChatFontPreset(readChatFontPreset());
    };

    function installChatFontPresetSync() {
        if (I.chatFontPresetSyncInstalled) return;
        I.chatFontPresetSyncInstalled = true;

        if (typeof window.addEventListener !== 'function') return;
        window.addEventListener('storage', function (event: any) {
            if (
                event.storageArea === window.localStorage
                && (event.key === CHAT_FONT_PRESET_STORAGE_KEY || event.key === null)
            ) {
                applyChatFontPreset(event.newValue);
            }
        });
        window.addEventListener('neko:chat-font-preset-changed', function (event: any) {
            const detail = event && event.detail;
            const preset = detail && detail.preset != null
                ? detail.preset
                : readChatFontPreset();
            applyChatFontPreset(preset);
        });
    }

    // Install live synchronization immediately, but defer the initial read until
    // initAfterStorageBarrier() has resolved the active storage namespace.
    installChatFontPresetSync();

    I.GALGAME_HISTORY_LIMIT = 6;
    I.EVENT_PREFIX = 'react-chat-window:';
    // The web minimized ball draws its body from the tail-less drawing (128px covers 3x) and its tail as a
    // vector (minimized-yarn-ball.js), so the tail can swing and be tugged like the one the bar folds into.
    I.CHAT_MINIMIZED_BALL_ICON_SRC = '/static/assets/neko-idle/chat-minimized-yarn-ball-body.png';
    I.CHAT_MINIMIZED_BALL_ICON_SRCSET = '';
    I.CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC = '/static/assets/neko-idle/chat-minimized-yarn-ball-playground.png';
    // Frozen legacy `full` keeps its era's minimized orb — the glowing "breathing
    // light" ball (old icon + box-shadow pulse from full-chat-minimize.css) —
    // instead of the active compact yarn ball. Strictly gated on the restorable
    // surface being full so the compact minimize path is untouched.
    I.CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC = '/static/icons/expand_icon_off_ball.png';

    I.loadedPromise = null;
    I.mounted = false;
    I.dragState = null;
    I.suppressDragReleaseClick = false;
    I.resizeState = null;
    if (!I.shellStateMachine) {
        I.minimized = false;
    }
    I.idleCatPlaygroundActive = false;
    I.idleCatPlaygroundYarnSkinActive = false;
    I.savedShellSize = null;
    I.savedShellPosition = null; // {left, top} before minimize – used to fly back on expand
    I.HOME_IDLE_DOCK_GAP = -12;
    I.IDLE_DOCK_TIER_NONE = 'none';
    I.IDLE_DOCK_TIER_CAT2 = 'cat2';
    I.IDLE_DOCK_TIER_CAT3 = 'cat3';
    I.idleDockTier = I.IDLE_DOCK_TIER_NONE;
    I.idleDockActive = false;
    I.idleDockSavedPosition = null;
    I.idleDockTriggeredMinimize = false;
    I.idleDockMinimizeObserver = null;
    // Set when the cat wakes up on its own while the chat is idle-docked: the
    // chat stays minimized, but reopens once the user actually brings her back.
    I.idleDockParkedRestore = null;
    I.electronIdleDockActive = false;
    I.electronIdleDockTriggeredCollapse = false;
    I.electronIdleDockSavedBounds = null;
    I.electronIdleDockParkedRestoreBounds = null;
    I.electronIdleDockLastScreenRect = null;
    I.electronIdleDockEntering = false;
    I.electronIdleDockRetryTimer = 0;
    I.electronIdleDockDesired = false;
    I.electronIdleDockGeneration = 0;
    I.electronIdleDockPositionFrame = 0;
    I.electronIdleDockPositionSeq = 0;
    I.electronIdleDockCurrentBounds = null;
    I.electronIdleDockWorkArea = null;
    I.electronChatMinimizedStateFrame = 0;
    I.electronChatMinimizedStateTimer = 0;
    I.electronChatMinimizedStateSignature = '';
    I.electronChatMinimizedStatePublishedAt = 0;
    I.electronCat1PairMoveBoundsFrame = 0;
    I.electronCat1PairMovePendingBounds = null;
    I.electronCat1PairMovePendingForce = false;
    I.electronCat1PairMovePendingReason = '';
    I.ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS = 1000;
    I.savedExpandedShellPosition = null; // last known full-surface desktop position
    I.lastRestorableChatSurfaceMode = 'compact';
    I.tutorialChatRequestSeq = 0;
    I.homeTutorialCompactChatStateSnapshot = null;
    I._sortKeySeq = 0; // monotonically increasing sortKey counter

    I.state = {
        viewProps: null,
        messages: [],
        composerAttachments: [],
        composerHidden: false,
        goodbyeComposerHidden: false,
        onMessageAction: null,
        onComposerImportImage: null,
        onComposerScreenshot: null,
        onComposerRemoveAttachment: null,
        onComposerSubmit: null,
        // 语音消息：宿主给出发送回调和目标角色后，聊天窗才显示麦克风按钮
        onComposerAudioMessage: null,
        audioMessageTarget: '',
        // 聊天窗报告的录音/试听/发送中状态（迷你窗折叠后控件卸载，DOM 里看不到）
        audioMessageActive: false,
        audioMessagePhase: 'idle',
        // 因草稿还在而推迟的收起；草稿一结束立即生效
        deferredAudioMessageTarget: null,
        onTheaterSubmit: null,
        onTheaterSuggestedInputSelect: null,
        onTheaterEnd: null,
        onAvatarInteraction: null,
        onAvatarToolStateChange: null,
        pendingAvatarInteractions: [],
        pendingRollbackDrafts: Object.create(null),
        rollbackDraft: '',
        _avatarToolDeactivationKey: '',
        compactChatState: 'default',
        chatSurfaceMode: 'compact',
        // Off until init() reads the persisted preference post-barrier and
        // calls setGalgameModeEnabled(true) — that path fires the
        // galgame-mode-change event, which is the only signal chat.html's
        // syncWindowToMinH uses to bump Electron window height.
        // Defaulting to true here would leave saved-OFF users permanently
        // bumped: chat.html's listener only ever grows the window.
        galgameModeEnabled: false,
        galgameOptions: [],
        galgameOptionsLoading: false,
        galgameTemporarilyDisabled: false,
        homeTutorialInteractionLocked: false,
        homeTutorialInputLocked: false,
        _avatarToolMenuOpenRequestSeq: 0,
        _galgameRequestSeq: 0,
        pendingIcebreakerGalgameHandoffMessageId: '',
        // 通用 ChoicePrompt 框架。当前承载 mini_game_invite 与新手破冰；
        // galgame mode 仍走 galgameOptions 路径（BC，渐进迁移）。
        // shape: { source, sessionId, gameType, options: [{choice,label}] } | null
        choicePrompt: null,
        // dedupe set：已经 window.open 过的 mini-game session_id。键集，行为按 set 用。
        // 防止 endpoint 路径 + WS push 路径同一 session 双开窗口。
        _launchedMiniGameSessionIds: Object.create(null),
    };

    requireHostFields(I, 'state');
    if (I.shellStateMachine && typeof I.shellStateMachine.bindHostParts === 'function') {
        I.shellStateMachine.bindHostParts(I);
    }

    function isCompactOnlyElectronChatHost() {
        const body = typeof document !== 'undefined' ? document.body : null;
        return !!(
            body
            && I.isElectronChatWindow!()
            && body.getAttribute('data-chat-host-kind') === 'compact'
        );
    }

    function isElectronChatRuntime() {
        const body = typeof document !== 'undefined' ? document.body : null;
        const userAgent = typeof navigator !== 'undefined' ? (navigator.userAgent || '') : '';
        return !!(
            (body && body.classList.contains('neko-electron-runtime'))
            || win.nekoChatWindow
            || /Electron/i.test(userAgent)
            || (win.process && win.process.versions && win.process.versions.electron)
        );
    }

    I.isCompactOnlyElectronRuntimeChatHost = function isCompactOnlyElectronRuntimeChatHost() {
        return !!(isCompactOnlyElectronChatHost() && isElectronChatRuntime());
    };

    I.coerceChatSurfaceModeForHost = function coerceChatSurfaceModeForHost(mode) {
        const normalized = normalizeChatSurfaceMode(mode);
        // /chat 是 Electron 紧凑宿主；full 由 /chat_full 独立窗口承载，避免历史 full 状态污染透明承载窗。
        if (normalized === 'full' && isCompactOnlyElectronChatHost()) {
            return 'compact';
        }
        return normalized;
    };

    I.normalizeCompactChatState = function normalizeCompactChatState(mode) {
        return COMPACT_CHAT_STATES.find(candidate => candidate === mode) ?? 'default';
    };

    I.getCurrentChatSurfaceMode = function getCurrentChatSurfaceMode() {
        if (I.shellStateMachine && typeof I.shellStateMachine.getSurfaceMode === 'function') {
            return I.shellStateMachine.getSurfaceMode();
        }
        return I.coerceChatSurfaceModeForHost!(I.state.chatSurfaceMode);
    };

    I.getCurrentCompactChatState = function getCurrentCompactChatState() {
        return I.normalizeCompactChatState!(I.state.compactChatState);
    };

    I.isHomeCompactSurfaceRoute = function isHomeCompactSurfaceRoute() {
        const body = typeof document !== 'undefined' ? document.body : null;
        return !!(
            body
            && body.classList.contains('subtitle-web-host')
            && I.getCurrentChatSurfaceMode!() === 'compact'
        );
    };

    I.isDesktopHomeCompactSurfaceRoute = function isDesktopHomeCompactSurfaceRoute() {
        const body = typeof document !== 'undefined' ? document.body : null;
        return !!(
            I.isElectronChatWindow!()
            && body
            && body.classList.contains('subtitle-web-host')
            && document.querySelector('.compact-chat-surface-shell')
        );
    };

    I.getNextChatSurfaceMode = function getNextChatSurfaceMode(mode) {
        const normalized = I.coerceChatSurfaceModeForHost!(mode);
        if (normalized === 'minimized') {
            return I.coerceChatSurfaceModeForHost!(I.lastRestorableChatSurfaceMode);
        }
        // Any real surface — compact or the revived legacy full — minimizes to the
        // ball; restoring returns to the last real surface via the branch above.
        // full is deliberately kept out of CHAT_SURFACE_MODE_SEQUENCE so it never
        // pollutes the compact cycle, but that made the old index-based fallback
        // resolve full -> sequence[0] -> compact, which surfaced as "full minimize
        // jumps to compact". Minimizing is the same intent from either surface.
        return 'minimized';
    };

    I.resetCompactChatState = function resetCompactChatState() {
        I.state.compactChatState = 'default';
    };

    // Default surface when the user has no persisted preference yet.
    //   - Web / browser (wide) → `full` (the complete chat window).
    //   - Web / browser (mobile width, non-Electron) → `compact` (the floating
    //     bar): the full window is built for desktop and overflows a phone, so a
    //     fresh narrow visitor opens compact. `isMobileWidth()` already excludes
    //     both Electron runtimes, so this only ever fires for narrow web.
    //   - Electron desktop shell → `compact` (the floating bar): the chat window
    //     (chat.html, electron chat body class) and the pet window (index.html,
    //     __LANLAN_IS_ELECTRON_PET__) both opt into compact.
    // An explicit `window.__NEKO_CHAT_DEFAULT_COMPACT__` boolean overrides either
    // way, so a host can force the default without relying on the markers above.
    function getDefaultChatSurfaceMode() {
        try {
            if (win.__NEKO_CHAT_DEFAULT_COMPACT__ === true) return 'compact';
            if (win.__NEKO_CHAT_DEFAULT_COMPACT__ === false) return 'full';
        } catch (_) {}
        if (I.isElectronChatWindow!()) return 'compact';
        try {
            if (win.__LANLAN_IS_ELECTRON_PET__) return 'compact';
        } catch (_) {}
        if (I.isMobileWidth!()) return 'compact';
        return 'full';
    }

    function shouldPersistChatSurfaceModePreference() {
        // Desktop and web share the same page state contract. The caller only
        // persists compact only; minimized still restores to the last real surface.
        return true;
    }

    function restorableMode(mode: 'compact' | 'full') {
        return I.coerceChatSurfaceModeForHost!(mode) === 'full' ? 'full' : 'compact';
    }

    function readChatSurfaceModePreference() {
        const fallback = restorableMode(getDefaultChatSurfaceMode());
        if (!shouldPersistChatSurfaceModePreference()) {
            return fallback;
        }
        try {
            const raw = localStorage.getItem(CHAT_SURFACE_MODE_STORAGE_KEY);
            // The storage key holds the last restorable surface: 'compact' or the
            // revived legacy 'full'. An explicit stored choice wins; otherwise we
            // fall back to the per-runtime default (web=full / Electron=compact).
            // A stray 'minimized' never lingers — rewrite it to the fallback.
            if (raw === 'full' || raw === 'compact') return restorableMode(raw);
            if (raw === 'minimized') {
                localStorage.setItem(CHAT_SURFACE_MODE_STORAGE_KEY, fallback);
            }
            return fallback;
        } catch (_) {
            return fallback;
        }
    }

    I.readInitialChatSurfaceMode = function readInitialChatSurfaceMode() {
        const body = typeof document !== 'undefined' ? document.body : null;
        const declaredModeAttr = body
            ? body.getAttribute('data-initial-chat-surface-mode')
            : '';
        const declaredMode = declaredModeAttr ? normalizeChatSurfaceMode(declaredModeAttr) : '';
        if (declaredMode === 'compact' || declaredMode === 'full') {
            if (declaredMode === 'full' && isCompactOnlyElectronChatHost()) {
                return 'compact';
            }
            return declaredMode;
        }
        return readChatSurfaceModePreference();
    };

    I.persistChatSurfaceModePreference = function persistChatSurfaceModePreference(mode) {
        // Persist only the restorable surfaces (compact/full); minimized restores
        // to lastRestorableChatSurfaceMode rather than being persisted directly.
        if (mode !== 'compact' && mode !== 'full') return;
        if (!shouldPersistChatSurfaceModePreference()) return;
        // 小剧场演绎期间宿主形态被临时覆盖为 compact（含退出时恢复前的中间态），这不是用户选择；
        // 写入偏好会让刷新、关闭或崩溃后永久丢失用户原来的形态。
        if (typeof I.isTheaterPresentationActive === 'function' && I.isTheaterPresentationActive()) return;
        try {
            localStorage.setItem(CHAT_SURFACE_MODE_STORAGE_KEY, mode);
        } catch (_) {}
    };

    I.readGalgameModePreference = function readGalgameModePreference() {
        try {
            const raw = localStorage.getItem(GALGAME_STORAGE_KEY);
            if (raw === null) return true; // default ON per spec
            return raw === 'true';
        } catch (_) {
            return true;
        }
    };

    I.persistGalgameModePreference = function persistGalgameModePreference(enabled) {
        try {
            localStorage.setItem(GALGAME_STORAGE_KEY, enabled ? 'true' : 'false');
        } catch (_) {}
    };

    // composer 隐藏（请她离开）时强制视为 OFF：保留 state.galgameModeEnabled，
    // 但摘掉 body class，让 chat.html / preload-chat-react 里依赖该 class 的
    // 高最小高度 / 窗口最小高度 CSS 不再撑住空白输入区。
    // body class 切换、change 事件 payload 都走这个 helper，避免逻辑分叉。
    I.getEffectiveComposerHidden = function getEffectiveComposerHidden() {
        const catLocalTextOnly = typeof I.isCatLocalChatActive === 'function'
            && I.isCatLocalChatActive();
        return !!(
            !I.state.homeTutorialInputLocked
            && !catLocalTextOnly
            && (I.state.composerHidden || I.state.goodbyeComposerHidden)
        );
    };

    I.getNekoGoodbyeModeActive = function getNekoGoodbyeModeActive() {
        try {
            if (typeof win.isNekoGoodbyeModeActive === 'function') {
                return !!win.isNekoGoodbyeModeActive();
            }
        } catch (_) {}
        return !!(
            (win.live2dManager && win.live2dManager._goodbyeClicked)
            || (win.vrmManager && win.vrmManager._goodbyeClicked)
            || (win.mmdManager && win.mmdManager._goodbyeClicked)
            || (win.__nekoGoodbyeSilentState && win.__nekoGoodbyeSilentState.active === true)
        );
    };

    I.hasLocalGoodbyeModeSource = function hasLocalGoodbyeModeSource() {
        // Standalone chat pages inherit window.isNekoGoodbyeModeActive from
        // app-state.js even though they do not own model managers. A false
        // hook result is therefore not authoritative here; only a true hook
        // result or an actual local manager/silent-state object can safely
        // drive localOnly goodbye recomputation.
        try {
            if (typeof win.isNekoGoodbyeModeActive === 'function'
                && win.isNekoGoodbyeModeActive()) {
                return true;
            }
        } catch (_) {}
        return !!(
            win.live2dManager
            || win.vrmManager
            || win.mmdManager
            || (win.__nekoGoodbyeSilentState && typeof win.__nekoGoodbyeSilentState === 'object')
        );
    };

    I.getEffectiveGalgameEnabled = function getEffectiveGalgameEnabled() {
        return !!I.state.galgameModeEnabled
            && !I.getEffectiveComposerHidden!()
            && !(typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive());
    };

    I.applyGalgameBodyClass = function applyGalgameBodyClass() {
        if (typeof document === 'undefined' || !document.body) return;
        document.body.classList.toggle('galgame-mode-enabled', I.getEffectiveGalgameEnabled!());
    };

    // 镜像 galgame 的 body class 策略：附件区（截图 / 导入图片）出现时贴
    // body 上 composer-has-attachments，让 chat.html 的 min-height 兜底和
    // preload-chat-react.js 的 Electron resize 下限同时感知。否则附件直接
    // 把 .composer-input 顶出可视区域 —— galgame 的 385px 兜底不覆盖它。
    function applyAttachmentsBodyClass(hasAttachments: any) {
        if (typeof document === 'undefined' || !document.body) return;
        document.body.classList.toggle('composer-has-attachments', !!hasAttachments);
    }

    I.getEffectiveComposerAttachmentsVisible = function getEffectiveComposerAttachmentsVisible() {
        return !!(
            I.state.composerAttachments
            && I.state.composerAttachments.length > 0
            && !I.getEffectiveComposerHidden!()
            && !(typeof I.isCatLocalChatActive === 'function' && I.isCatLocalChatActive())
        );
    };

    I.syncComposerAttachmentsVisibility = function syncComposerAttachmentsVisibility(previousVisible) {
        const nextVisible = I.getEffectiveComposerAttachmentsVisible!();
        applyAttachmentsBodyClass(nextVisible);
        if (previousVisible !== undefined && previousVisible !== nextVisible) {
            requireBinding(I, 'dispatchHostEvent')('composer-attachments-change', { hasAttachments: nextVisible });
        }
        return nextVisible;
    };
    // No module-eval apply: state defaults to off here; init() resolves the
    // persisted preference and calls setGalgameModeEnabled(...) which flips
    // the class and fires the change event chat.html listens to.

    I.MOBILE_MESSAGE_MIN_HEIGHT = 60;
    I.DESKTOP_DEFAULT_LEFT_RATIO = 0.05;
    I.MOBILE_MIN_HEIGHT = 150;
    I.MOBILE_HEIGHT_STORAGE_KEY = 'neko.reactChatWindow.mobileHeight';
    I.MOBILE_EXPAND_CLICK_GUARD_MS = 700;
    I.MOBILE_EXPAND_CLICK_GUARD_RADIUS = 24;
    I.MOBILE_EXPAND_VISUAL_GUARD_MS = 900;
    I.COMPACT_SURFACE_MAX_WIDTH = 430;
    // 桌面端 compact surface 可拖到的最短宽度。默认/初始宽度仍为 COMPACT_SURFACE_MAX_WIDTH=430
    // （见 getCompactSurfaceMetrics），这里只放宽 resize 下限，让用户能把对话条拖得更窄。
    // 须与 react-neko-chat App.tsx 的 COMPACT_SURFACE_RESIZE_(MOBILE_)MIN_WIDTH 同步，
    // 否则 React 侧拖到的宽度会在 phase=end 时被 host 这份 clamp 顶回去。
    I.COMPACT_SURFACE_DESKTOP_MIN_WIDTH = 180;
    I.COMPACT_SURFACE_VIEWPORT_PAD_X = 16;
    I.COMPACT_SURFACE_VIEWPORT_PAD_TOP = 12;
    I.COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM = 18;
    I.COMPACT_SURFACE_ELECTRON_DEFAULT_BOTTOM_GAP = 320;
    I.COMPACT_SURFACE_DEFAULT_HEIGHT = 64;
    I.COMPACT_SURFACE_SINGLE_LINE_HEIGHT = 58;
    I.COMPACT_SURFACE_AVATAR_VERTICAL_RATIO = 0.72;
    I.mobileUserHeight = 0; // 用户手动设置的手机端高度（0 = 自动）
    I.mobileLayoutFrame = 0;
    I.mobileExpandClickGuard = null;
    I.mobileExpandVisualGuardTimer = 0;
    I.compactMinimizeBallFrame = 0;
    // surface 锚点跟踪：拖拽/缩放会话每帧同步保证跟手；静止时只做短暂 settle，
    // 后续由 layout/avatar/resize/geometry 事件重新唤醒，避免 compact 打开后长期空转。
    I.COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT = 3;
    I.compactSurfaceTrackingSettleFramesRemaining = 0;
    I.compactSurfaceAnchorSnapshot = '';
    let compactDesktopSurfaceAnchorSnapshot = '';
    let compactSurfaceManualDragReleaseUntil = 0;
    I.compactInteractionGeometrySnapshot = '';
    I.compactSurfaceAnchorLocked = false;
    I.compactSurfaceBottom = null;
    requireHostFields(I, 'MOBILE_MIN_HEIGHT', 'COMPACT_SURFACE_MAX_WIDTH',
        'COMPACT_SURFACE_DESKTOP_MIN_WIDTH', 'COMPACT_SURFACE_VIEWPORT_PAD_X',
        'COMPACT_SURFACE_VIEWPORT_PAD_TOP', 'COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM',
        'COMPACT_SURFACE_DEFAULT_HEIGHT');

    I.noteCompactSurfaceManualDragRelease = function noteCompactSurfaceManualDragRelease() {
        compactSurfaceManualDragReleaseUntil = Date.now() + 1400;
        I.compactSurfaceAnchorLocked = true;
    };
    I.isCompactSurfaceManualDragReleaseGuardActive = function isCompactSurfaceManualDragReleaseGuardActive() {
        return Date.now() < compactSurfaceManualDragReleaseUntil;
    };
    I.compactSurfacePendingModelOpen = false;
    I.compactSurfaceResizeSession = null;
    I.compactSurfaceDesktopResizeActive = false;
    I.compactSurfaceDesktopDragActive = false;
    let idleCat1CompactMirrorElement: any = null;
    let idleCat1CompactMirrorTimer = 0;
    let idleCat1CompactMirrorLastDetail: any = null;

    I.handleDesktopCompactLayoutChange = function handleDesktopCompactLayoutChange(layout) {
        I.compactSurfaceDesktopDragActive = !!(layout && layout.dragging);
        const nextAnchorSnapshot = getCompactDesktopLayoutAnchorSnapshot(layout);
        let baseAnchorChanged = false;
        if (!nextAnchorSnapshot) {
            baseAnchorChanged = !!compactDesktopSurfaceAnchorSnapshot || !layout;
            compactDesktopSurfaceAnchorSnapshot = '';
        } else if (nextAnchorSnapshot !== compactDesktopSurfaceAnchorSnapshot) {
            baseAnchorChanged = true;
            compactDesktopSurfaceAnchorSnapshot = nextAnchorSnapshot;
        }
        if (baseAnchorChanged && !I.compactSurfaceDesktopResizeActive) {
            const localCompactDragActive = !!(I.dragState && I.dragState.compactSurface);
            const manualDragReleaseGuardActive = typeof I.isCompactSurfaceManualDragReleaseGuardActive === 'function'
                && I.isCompactSurfaceManualDragReleaseGuardActive();
            if (!localCompactDragActive && !manualDragReleaseGuardActive) {
                I.compactSurfaceAnchorLocked = false;
                I.compactSurfaceAnchorSnapshot = '';
            }
        }
        // 桌面侧布局变化（窗口移动/跨屏等）：立即唤醒短 settle，避免静止态停帧后漏掉新 anchor。
        requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
    };

    I.getElectronCompactLayoutOverride = function getElectronCompactLayoutOverride() {
        if (!I.isElectronChatWindow!()) return null;
        const layout = win.__nekoDesktopCompactLayout;
        if (!layout) return null;
        const surface = normalizeCompactDesktopRect(layout.surface);
        if (!surface) return null;
        const surfaceScreenRect = normalizeCompactDesktopRect(layout.surfaceScreenRect);
        const ball = normalizeCompactDesktopRect(layout.ball);
        const workArea = normalizeCompactDesktopWorkArea(layout.workArea);
        const windowBounds = normalizeCompactDesktopWindowBounds(layout.windowBounds);
        const compactChoicePlacement = layout.compactChoicePlacement === 'above' || layout.compactChoicePlacement === 'below'
            ? layout.compactChoicePlacement
            : null;
        return {
            surface,
            surfaceScreenRect,
            ball,
            workArea,
            windowBounds,
            compactChoicePlacement,
        };
    };

    I.getMobileMaxHeight = function getMobileMaxHeight() {
        return Math.max(I.MOBILE_MIN_HEIGHT, Math.floor(window.innerHeight * MOBILE_MAX_HEIGHT_RATIO));
    };

    I.$ = function $(id) {
        return typeof document !== 'undefined' ? document.getElementById(id) : null;
    };

    I.isElectronChatWindow = function isElectronChatWindow() {
        // chat.html 用 <body class="electron-chat-window">；Electron 独立聊天窗口。
        // 本 PR 的所有移动端改动都必须对它无感，作为显式隔离在全局 touch 处理里用来短路。
        return !!(typeof document !== 'undefined' && document.body && document.body.classList.contains('electron-chat-window'));
    };

    function isLegacySameWindowChatHost() {
        const flag = win.__NEKO_SAME_WINDOW_CHAT__;
        return !!(flag && flag.enabled === true && I.isElectronChatWindow!());
    }

    // Same-window mode (V3-6): under Track 1A protocol v1 authoritative snapshots,
    // strictly determine same-window via `hostKind !== 'standalone'` (never hardcode
    // `hostKind === 'pet'`), falling back to legacy `__NEKO_SAME_WINDOW_CHAT__`
    // before the first snapshot arrives or on legacy desktop shells.
    I.isSameWindowChatHost = function isSameWindowChatHost() {
        if (
            I.surfaceProtocol
            && typeof I.surfaceProtocol.hasAuthoritativeSnapshot === 'function'
            && I.surfaceProtocol.hasAuthoritativeSnapshot()
        ) {
            const hostKind = typeof I.surfaceProtocol.getHostKind === 'function'
                ? I.surfaceProtocol.getHostKind()
                : null;
            if (hostKind !== null) {
                return typeof I.surfaceProtocol.isSameWindowHostKind === 'function'
                    ? I.surfaceProtocol.isSameWindowHostKind(hostKind)
                    : hostKind !== 'standalone';
            }
        }
        return isLegacySameWindowChatHost();
    };

    // 收起后的球由本页画：网页，以及同窗的桌面聊天页。
    I.usesPageMinimizedBall = function usesPageMinimizedBall() {
        return !I.isElectronChatWindow!() || I.isSameWindowChatHost!();
    };

    // 同窗时桌面端提供的视图接口（改视图大小、报可点范围）；不在同窗里时为 null。
    I.getSameWindowChatApi = function getSameWindowChatApi() {
        if (!I.isSameWindowChatHost!()) return null;
        const api = win.__nekoSameWindowChat;
        return api && api.enabled === true ? api : null;
    };

    // Authoritative surface geometry accessor (DIPs + zoomFactor + viewportRevision).
    // Prefers Track 1A `surfaceProtocol.getGeometry()`, then same-window preload
    // `getGeometry()`, falling back to legacy same-window `getBounds()`/`getWorkArea()`.
    I.getSurfaceGeometry = function getSurfaceGeometry() {
        const proto = I.surfaceProtocol || win.nekoChatSurfaceProtocol || null;
        let raw: any = null;
        if (proto && typeof proto.getGeometry === 'function') {
            try { raw = proto.getGeometry(); } catch (_) { raw = null; }
        }
        const sameWindowApi = I.getSameWindowChatApi!();
        if (!raw && sameWindowApi && typeof sameWindowApi.getGeometry === 'function') {
            try { raw = sameWindowApi.getGeometry(); } catch (_) { raw = null; }
        }
        if (raw && typeof raw === 'object') {
            let bounds = normalizeSurfaceGeometryRect(raw.bounds);
            let workArea = normalizeSurfaceGeometryRect(raw.workArea);
            let hostBounds = normalizeSurfaceGeometryRect(raw.hostBounds);
            if (!bounds && sameWindowApi && typeof sameWindowApi.getBounds === 'function') {
                try { bounds = normalizeSurfaceGeometryRect(sameWindowApi.getBounds()); } catch (_) {}
            }
            if (!workArea && sameWindowApi && typeof sameWindowApi.getWorkArea === 'function') {
                try { workArea = normalizeSurfaceGeometryRect(sameWindowApi.getWorkArea()); } catch (_) {}
            }
            if (!hostBounds && sameWindowApi && typeof sameWindowApi.getHostBounds === 'function') {
                try { hostBounds = normalizeSurfaceGeometryRect(sameWindowApi.getHostBounds()); } catch (_) {}
            }
            if (bounds || workArea || hostBounds) {
                return {
                    bounds,
                    workArea,
                    hostBounds,
                    hostKind: typeof raw.hostKind === 'string' && raw.hostKind ? raw.hostKind : null,
                    displayId: typeof raw.displayId === 'string' && raw.displayId ? raw.displayId : null,
                    zoomFactor: normalizeSurfaceZoomFactor(raw.zoomFactor),
                    viewportRevision: normalizeSurfaceViewportRevision(raw.viewportRevision),
                    seq: raw.seq !== undefined && raw.seq !== null && Number.isFinite(Number(raw.seq)) ? Number(raw.seq) : null,
                };
            }
        }
        if (sameWindowApi) {
            let legacyBounds = null;
            let legacyWorkArea = null;
            let legacyHostBounds = null;
            if (typeof sameWindowApi.getBounds === 'function') {
                try { legacyBounds = normalizeSurfaceGeometryRect(sameWindowApi.getBounds()); } catch (_) {}
            }
            if (typeof sameWindowApi.getWorkArea === 'function') {
                try { legacyWorkArea = normalizeSurfaceGeometryRect(sameWindowApi.getWorkArea()); } catch (_) {}
            }
            if (typeof sameWindowApi.getHostBounds === 'function') {
                try { legacyHostBounds = normalizeSurfaceGeometryRect(sameWindowApi.getHostBounds()); } catch (_) {}
            }
            if (legacyBounds || legacyWorkArea || legacyHostBounds) {
                return {
                    bounds: legacyBounds,
                    workArea: legacyWorkArea,
                    hostBounds: legacyHostBounds,
                    hostKind: null,
                    displayId: null,
                    zoomFactor: 1,
                    viewportRevision: null,
                    seq: null,
                };
            }
        }
        return null;
    };

    // V3-9 guardrail: returns true while desktop host owns an active drag
    // (authoritative `snapshot.hostDragActive` or active local host-drag handoff).
    I.isHostDragActive = function isHostDragActive() {
        const proto = I.surfaceProtocol || win.nekoChatSurfaceProtocol || null;
        if (proto && typeof proto.getLatestSnapshot === 'function') {
            let snap: any = null;
            try { snap = proto.getLatestSnapshot(); } catch (_) { snap = null; }
            if (snap && snap.hostDragActive === true) return true;
        }
        if (I.shellStateMachine && typeof I.shellStateMachine.getState === 'function') {
            let state: any = null;
            try { state = I.shellStateMachine.getState(); } catch (_) { state = null; }
            if (state && state.hostDragActive === true) return true;
        }
        return !!(I.dragState && I.dragState.hostDrag === true);
    };

    I.isElectronLinuxRuntime = function isElectronLinuxRuntime() {
        const runtime = win.__NEKO_DESKTOP_RUNTIME__ || {};
        return !!(
            I.isElectronChatWindow!()
            && (
                runtime.isLinux
                || runtime.isLinuxX11
                || runtime.platform === 'linux'
            )
        );
    };

    I.isMobileWidth = function isMobileWidth() {
        // chat.html 是 Electron 独立窗口，始终按 PC 行为处理（即使用户把窗口拖窄到 <768px），
        // 通过 <body class="electron-chat-window"> 从"手机端布局"中排除。
        if (I.isElectronChatWindow!()) {
            return false;
        }
        // index.html 的 Electron Pet 窗口同理：永不进入手机模式（黑背景 + 窄布局）。
        // 标记 __LANLAN_IS_ELECTRON_PET__ 由 index.html 头部脚本同步注入。
        if (win.__LANLAN_IS_ELECTRON_PET__) {
            return false;
        }
        return window.innerWidth <= 768;
    };

    I.isCompactHomeMinimizeBallEnabled = function isCompactHomeMinimizeBallEnabled() {
        const overlay = requireBinding(I, 'getOverlay')();
        return !!(
            I.isHomeCompactSurfaceRoute!()
            && overlay
            && !overlay.hidden
            && I.getCurrentChatSurfaceMode!() !== 'minimized'
        );
    };

    I.isElectronCompactExternalBallEnabled = function isElectronCompactExternalBallEnabled() {
        return !!(I.isElectronChatWindow!() && win.__nekoDesktopCompactExternalBall);
    };

    I.isHomeCompactMinimizeBallRoute = function isHomeCompactMinimizeBallRoute() {
        const overlay = requireBinding(I, 'getOverlay')();
        const body = typeof document !== 'undefined' ? document.body : null;
        return !!(
            body
            && body.classList.contains('subtitle-web-host')
            && overlay
            && !overlay.hidden
        );
    };

    I.getCompactMinimizeBallAvatarBounds = function getCompactMinimizeBallAvatarBounds() {
        if (I.isElectronChatWindow!()) {
            return normalizeCompactDesktopRect(win.__nekoDesktopAvatarBounds);
        }

        const managers = [
            win.live2dManager,
            win.vrmManager,
            win.mmdManager,
        ];
        for (let i = 0; i < managers.length; i += 1) {
            const manager = managers[i];
            if (!manager || !manager.currentModel || typeof manager.getModelScreenBounds !== 'function') continue;
            if (manager === win.mmdManager && !manager.currentModel.mesh) continue;
            try {
                const bounds = normalizeCompactDesktopRect(manager.getModelScreenBounds());
                if (bounds) return bounds;
            } catch (_) {}
        }
        return null;
    };

    I.shouldDelayCompactSurfaceOpenForModel = function shouldDelayCompactSurfaceOpenForModel() {
        return false;
    };

    I.getCompactSurfaceMobileWidthBounds = function getCompactSurfaceMobileWidthBounds() {
        const viewportWidth = Math.max(1, window.innerWidth || 0);
        const viewportMax = Math.max(
            1,
            Math.min(COMPACT_SURFACE_RESIZE_MAX_WIDTH, viewportWidth - COMPACT_SURFACE_MOBILE_VIEWPORT_GUTTER),
        );
        const minWidth = Math.min(COMPACT_SURFACE_MOBILE_MIN_WIDTH, viewportMax);
        return {
            minWidth: Math.round(minWidth),
            maxWidth: Math.round(Math.max(minWidth, viewportMax)),
        };
    };

    I.getCompactSurfaceResizeMaxWidth = function getCompactSurfaceResizeMaxWidth() {
        if (I.isMobileWidth!()) {
            return I.getCompactSurfaceMobileWidthBounds!().maxWidth;
        }
        return Math.max(
            I.COMPACT_SURFACE_MAX_WIDTH,
            Math.min(COMPACT_SURFACE_RESIZE_MAX_WIDTH, window.innerWidth - (I.COMPACT_SURFACE_VIEWPORT_PAD_X * 2)),
        );
    };

    function loadCompactSurfaceStoredWidth() {
        try {
            const raw = window.localStorage.getItem(COMPACT_SURFACE_POSITION_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            const width = Number(parsed && parsed.width);
            if (!Number.isFinite(width) || width <= 0) return null;
            const maxWidth = I.getCompactSurfaceResizeMaxWidth!();
            const minWidth = I.isMobileWidth!()
                ? I.getCompactSurfaceMobileWidthBounds!().minWidth
                : requireBinding(I, 'COMPACT_SURFACE_DESKTOP_MIN_WIDTH');
            return Math.round(Math.max(minWidth, Math.min(width, maxWidth)));
        } catch (_) {
            return null;
        }
    }

    function saveCompactSurfacePosition(left: number, top: number, width: number, height: number) {
        try {
            const payload: Record<string, number> = {
                left: Math.round(left),
                top: Math.round(top),
                height: Math.round(height),
            };
            if (Number.isFinite(Number(width)) && Number(width) > 0) {
                payload.width = Math.round(Number(width));
            }
            window.localStorage.setItem(COMPACT_SURFACE_POSITION_STORAGE_KEY, JSON.stringify(payload));
        } catch (_) {}
    }

    I.getCompactSurfaceMetrics = function getCompactSurfaceMetrics() {
        const shell = requireBinding(I, 'getShell')();
        const baseRect = requireBinding(I, 'getCompactSurfaceBaseRect')();
        const rect = baseRect || (shell ? requireBinding(I, 'normalizeCompactDomRect')(shell.getBoundingClientRect()) : null);
        const mobileWidthBounds = I.isMobileWidth!() ? I.getCompactSurfaceMobileWidthBounds!() : null;
        const defaultWidth = I.isMobileWidth!()
            ? mobileWidthBounds!.maxWidth
            : Math.min(I.COMPACT_SURFACE_MAX_WIDTH, Math.max(280, window.innerWidth - (I.COMPACT_SURFACE_VIEWPORT_PAD_X * 2)));
        const measuredWidth = rect && rect.width > 0 ? rect.width : 0;
        const storedWidth = loadCompactSurfaceStoredWidth();
        // 有用户拖拽记忆（stored）时以它为准——桌面端允许小于默认 430（仅 clamp 到 [桌面最短, resize 上限]），
        // 否则 applyCompactSurfacePosition 等重算会用 max(default,…) 把拖窄后的宽度顶回 430。
        // 无 stored 时才回退默认宽度（首次/重置仍为 430，不改默认）。
        let width: number;
        if (I.isMobileWidth!() && storedWidth) {
            width = storedWidth;
        } else if (storedWidth && storedWidth > 0) {
            // 桌面端有拖拽记忆：以 stored 为准，可小于默认 430（仅 clamp 到 [桌面最短, resize 上限]）。
            width = Math.round(Math.min(
                Math.max(storedWidth, I.COMPACT_SURFACE_DESKTOP_MIN_WIDTH),
                I.getCompactSurfaceResizeMaxWidth!(),
            ));
        } else {
            width = Math.round(Math.min(
                Math.max(defaultWidth, measuredWidth),
                I.getCompactSurfaceResizeMaxWidth!(),
            ));
        }
        const height = rect && rect.height > 0 ? rect.height : I.COMPACT_SURFACE_DEFAULT_HEIGHT;
        return {
            width,
            height,
            // True only when the height comes from the mounted compact composer, not a fallback.
            heightMeasured: !!(baseRect && baseRect.height > 0),
        };
    };

    I.clampCompactSurfacePosition = function clampCompactSurfacePosition(left, top, metrics) {
        const width = metrics.width || I.COMPACT_SURFACE_MAX_WIDTH;
        const height = metrics.height || I.COMPACT_SURFACE_DEFAULT_HEIGHT;
        const layoutOverride = I.getElectronCompactLayoutOverride!();
        if (layoutOverride && layoutOverride.windowBounds && layoutOverride.workArea) {
            const windowBounds = layoutOverride.windowBounds;
            const workArea = layoutOverride.workArea;
            const screenLeft = windowBounds.x + left;
            const screenTop = windowBounds.y + top;
            const screenMinLeft = workArea.left + I.COMPACT_SURFACE_VIEWPORT_PAD_X;
            const screenMaxLeft = Math.max(screenMinLeft, workArea.right - width - I.COMPACT_SURFACE_VIEWPORT_PAD_X);
            const screenMinTop = workArea.top + I.COMPACT_SURFACE_VIEWPORT_PAD_TOP;
            const screenMaxTop = Math.max(screenMinTop, workArea.bottom - height - I.COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM);
            return {
                left: Math.max(screenMinLeft, Math.min(screenLeft, screenMaxLeft)) - windowBounds.x,
                top: Math.max(screenMinTop, Math.min(screenTop, screenMaxTop)) - windowBounds.y,
            };
        }
        const minLeft = I.isMobileWidth!() ? 8 : I.COMPACT_SURFACE_VIEWPORT_PAD_X;
        const maxLeft = Math.max(minLeft, window.innerWidth - width - minLeft);
        const maxTop = Math.max(
            I.COMPACT_SURFACE_VIEWPORT_PAD_TOP,
            window.innerHeight - height - I.COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM,
        );
        return {
            left: Math.max(minLeft, Math.min(left, maxLeft)),
            top: Math.max(I.COMPACT_SURFACE_VIEWPORT_PAD_TOP, Math.min(top, maxTop)),
        };
    };

    I.loadCompactSurfacePosition = function loadCompactSurfacePosition(metrics) {
        try {
            const raw = window.localStorage.getItem(COMPACT_SURFACE_POSITION_STORAGE_KEY);
            if (!raw) return null;
            const parsed = JSON.parse(raw);
            const left = Number(parsed && parsed.left);
            let top = Number(parsed && parsed.top);
            if (!Number.isFinite(left) || !Number.isFinite(top)) return null;
            const savedHeight = Number(parsed.height);
            // Before the composer mounts the height is a placeholder, so keep the saved top
            // until a real measurement is available.
            if (metrics.heightMeasured === true) {
                if (Number.isFinite(savedHeight) && savedHeight > 0) {
                    top += savedHeight - metrics.height;
                } else {
                    // Legacy records store only the top edge of an unknown height. Keep that top
                    // on the first measured restore, then hold its bottom so a growing composer
                    // extends upward. The next save records the measured height.
                    const legacyKey = left + ':' + top;
                    if (!I.compactSurfaceLegacyBottom || I.compactSurfaceLegacyBottom.key !== legacyKey) {
                        I.compactSurfaceLegacyBottom = { key: legacyKey, bottom: top + metrics.height };
                    }
                    top = I.compactSurfaceLegacyBottom.bottom - metrics.height;
                }
            }
            return I.clampCompactSurfacePosition!(left, top, metrics);
        } catch (_) {
            return null;
        }
    };

    I.saveCompactSurfaceWidth = function saveCompactSurfaceWidth(width) {
        try {
            const raw = window.localStorage.getItem(COMPACT_SURFACE_POSITION_STORAGE_KEY);
            let payload = raw ? JSON.parse(raw) : {};
            if (!payload || typeof payload !== 'object') payload = {};
            payload.width = Math.round(Number(width));
            window.localStorage.setItem(COMPACT_SURFACE_POSITION_STORAGE_KEY, JSON.stringify(payload));
        } catch (_) {}
    };

    I.getCompactSurfaceDesktopWindowBounds = function getCompactSurfaceDesktopWindowBounds() {
        const layoutOverride = I.getElectronCompactLayoutOverride!();
        const windowBounds = layoutOverride && layoutOverride.windowBounds;
        if (!windowBounds) return null;
        const x = Number(windowBounds.x);
        const y = Number(windowBounds.y);
        if (!Number.isFinite(x) || !Number.isFinite(y)) return null;
        return windowBounds;
    };

    I.getCompactSurfaceResizeScreenRect = function getCompactSurfaceResizeScreenRect(rect) {
        if (!rect) return null;
        if (I.compactSurfaceResizeSession) {
            const screenLeft = I.compactSurfaceResizeSession.side === 'left'
                ? I.compactSurfaceResizeSession.anchorRightScreen - rect.width
                : I.compactSurfaceResizeSession.anchorLeftScreen;
            return {
                left: Math.round(screenLeft),
                top: Math.round(I.compactSurfaceResizeSession.anchorTopScreen),
                width: Math.round(rect.width),
                height: Math.round(rect.height),
            };
        }
        const windowBounds = I.getCompactSurfaceDesktopWindowBounds!();
        if (!windowBounds) return null;
        return {
            left: Math.round(Number(windowBounds.x) + rect.left),
            top: Math.round(Number(windowBounds.y) + rect.top),
            width: Math.round(rect.width),
            height: Math.round(rect.height),
        };
    };

    function getIdleCat1CompactMirrorElement() {
        if (idleCat1CompactMirrorElement && idleCat1CompactMirrorElement.isConnected) {
            return idleCat1CompactMirrorElement;
        }
        const host = typeof document !== 'undefined' ? document.body : null;
        if (!host) return null;
        const element = document.createElement('div');
        element.id = 'neko-idle-cat1-compact-mirror';
        element.className = 'neko-idle-cat1-compact-mirror';
        element.setAttribute('data-compact-geometry-owner', 'surface');
        element.setAttribute('data-compact-geometry-item', 'cat1Mirror');
        element.setAttribute('aria-hidden', 'true');
        element.hidden = true;
        const image = document.createElement('img');
        image.className = 'neko-idle-cat1-compact-mirror-art';
        image.alt = '';
        image.draggable = false;
        element.appendChild(image);
        host.appendChild(element);
        idleCat1CompactMirrorElement = element;
        return element;
    }

    function clearIdleCat1CompactMirrorTimer() {
        if (!idleCat1CompactMirrorTimer) return;
        window.clearTimeout(idleCat1CompactMirrorTimer);
        idleCat1CompactMirrorTimer = 0;
    }

    I.hideIdleCat1CompactMirror = function hideIdleCat1CompactMirror(reason) {
        void reason;
        clearIdleCat1CompactMirrorTimer();
        const element = idleCat1CompactMirrorElement;
        if (element) {
            element.hidden = true;
            element.removeAttribute('data-active');
            element.removeAttribute('data-neko-cat1-wide-art');
            element.removeAttribute('data-neko-cat1-art-layout');
            element.style.removeProperty('left');
            element.style.removeProperty('top');
            element.style.removeProperty('width');
            element.style.removeProperty('height');
        }
        idleCat1CompactMirrorLastDetail = null;
        requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
        requireBinding(I, 'syncCompactInteractionGeometry')();
    };

    function getIdleCat1CompactMirrorWindowBounds() {
        const windowBounds = I.getCompactSurfaceDesktopWindowBounds!();
        if (windowBounds) return windowBounds;
        const geo = typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
        if (geo && geo.bounds && Number.isFinite(Number(geo.bounds.x)) && Number.isFinite(Number(geo.bounds.y))) {
            return {
                x: Number(geo.bounds.x),
                y: Number(geo.bounds.y),
                width: Number(geo.bounds.width) || 0,
                height: Number(geo.bounds.height) || 0,
            };
        }
        if (I.legacyDesktopShim && typeof I.legacyDesktopShim.getFallbackWindowOrigin === 'function') {
            return I.legacyDesktopShim.getFallbackWindowOrigin({ allowBrowserFallback: !I.isElectronChatWindow!() });
        }
        return { x: 0, y: 0 };
    }

    function getIdleCat1CompactMirrorPageRect(detail: any) {
        const surface = normalizeCompactDesktopRect(detail && detail.surfaceScreenRect);
        if (!surface) return null;
        const catRect = detail && detail.catRect ? detail.catRect : null;
        const catWidth = Math.round(Number(catRect && catRect.width) || 112);
        const catHeight = Math.round(Number(catRect && catRect.height) || 112);
        if (catWidth <= 0 || catHeight <= 0) return null;
        const windowBounds = getIdleCat1CompactMirrorWindowBounds();
        const surfaceLeft = surface.left - (Number(windowBounds.x) || 0);
        const surfaceTop = surface.top - (Number(windowBounds.y) || 0);
        const sidePadding = Math.max(0, Number(detail && detail.sidePaddingPx) || 12);
        const capInset = Math.max(sidePadding, surface.height / 2 + sidePadding);
        const edgePadding = Math.min(capInset, Math.max(0, surface.width / 2));
        const minCenterX = surfaceLeft + edgePadding;
        const maxCenterX = surfaceLeft + surface.width - edgePadding;
        let ratio = Number(detail && detail.anchorRatio);
        if (!Number.isFinite(ratio)) ratio = 0.5;
        ratio = Math.max(0, Math.min(1, ratio));
        const centerX = maxCenterX >= minCenterX
            ? minCenterX + (maxCenterX - minCenterX) * ratio
            : surfaceLeft + surface.width / 2;
        let overlap = Number(detail && detail.overlapPx);
        if (!Number.isFinite(overlap)) overlap = 28;
        return {
            left: Math.round(centerX - catWidth / 2),
            top: Math.round(surfaceTop - catHeight + overlap),
            width: catWidth,
            height: catHeight,
        };
    }

    function getIdleCat1CompactMirrorPlayYarnResource() {
        const registry = win.NekoCatResourceRegistry;
        if (!registry || typeof registry.getAppearance !== 'function') return null;
        try {
            const resource = registry.getAppearance('action.cat1.play_yarn', { random: false });
            if (!resource || !resource.metadata || resource.metadata.wideArt !== true) return null;
            return resource;
        } catch (_) {
            return null;
        }
    }

    function getIdleCat1CompactMirrorDefaultSrc() {
        const registry = win.NekoCatResourceRegistry;
        if (!registry || typeof registry.getAppearance !== 'function') return '';
        try {
            const resource = registry.getAppearance('idle.cat1', { random: false });
            return resource && resource.available && resource.url ? String(resource.url) : '';
        } catch (_) {
            return '';
        }
    }

    function isIdleCat1CompactMirrorWideArt(src: any) {
        const resource = getIdleCat1CompactMirrorPlayYarnResource();
        if (!resource) return false;
        const normalizedSrc = normalizeIdleCat1CompactMirrorAssetUrl(src);
        if (!normalizedSrc) return false;
        let urls = Array.isArray(resource.urls) ? resource.urls : [];
        if (!urls.length && resource.url) urls = [resource.url];
        return urls.some(function (url: any) {
            return normalizeIdleCat1CompactMirrorAssetUrl(url) === normalizedSrc;
        });
    }

    function showIdleCat1CompactMirror(detail: Record<string, any>) {
        const element = getIdleCat1CompactMirrorElement();
        const rect = getIdleCat1CompactMirrorPageRect(detail);
        if (!element || !rect) {
            I.hideIdleCat1CompactMirror!('invalid');
            return;
        }
        idleCat1CompactMirrorLastDetail = Object.assign({}, detail);
        const image = element.querySelector('.neko-idle-cat1-compact-mirror-art');
        if (image) {
            const src = detail.assetUrl ? String(detail.assetUrl) : getIdleCat1CompactMirrorDefaultSrc();
            if (!src) {
                // 没有可用的猫图时不显示镜像，避免沿用上一次的图片。
                I.hideIdleCat1CompactMirror!('missing_asset');
                return;
            }
            if (image.getAttribute('src') !== src) image.setAttribute('src', src);
            if (detail.wideArt === true || isIdleCat1CompactMirrorWideArt(src)) {
                element.setAttribute('data-neko-cat1-wide-art', 'true');
            } else {
                element.removeAttribute('data-neko-cat1-wide-art');
            }
            const artLayout = (detail.artLayout === 'wide-centered' || detail.artLayout === 'tall-bottom')
                ? detail.artLayout
                : '';
            if (artLayout) {
                element.setAttribute('data-neko-cat1-art-layout', artLayout);
            } else {
                element.removeAttribute('data-neko-cat1-art-layout');
            }
            image.style.transform = detail.facingRight ? 'scaleX(-1)' : 'scaleX(1)';
        }
        element.style.left = rect.left + 'px';
        element.style.top = rect.top + 'px';
        element.style.width = rect.width + 'px';
        element.style.height = rect.height + 'px';
        element.hidden = false;
        element.setAttribute('data-active', 'true');
        clearIdleCat1CompactMirrorTimer();
        idleCat1CompactMirrorTimer = window.setTimeout(function () {
            I.hideIdleCat1CompactMirror!('timeout');
        }, IDLE_CAT1_COMPACT_MIRROR_TIMEOUT_MS);
        requireBinding(I, 'scheduleCompactMinimizeBallTracking')();
        requireBinding(I, 'syncCompactInteractionGeometry')();
    }

    I.refreshIdleCat1CompactMirrorPosition = function refreshIdleCat1CompactMirrorPosition() {
        const element = idleCat1CompactMirrorElement;
        if (!element || element.hidden || !idleCat1CompactMirrorLastDetail) return;
        const rect = getIdleCat1CompactMirrorPageRect(idleCat1CompactMirrorLastDetail);
        if (!rect) return;
        element.style.left = rect.left + 'px';
        element.style.top = rect.top + 'px';
        element.style.width = rect.width + 'px';
        element.style.height = rect.height + 'px';
        requireBinding(I, 'syncCompactInteractionGeometry')();
    };

    function shouldIgnoreIdleCat1CompactMirrorState(detail: any) {
        return !!(
            win.__LANLAN_IS_ELECTRON_PET__
            && detail
            && detail.via === 'local'
            && detail.source === 'pet-window'
        );
    }

    I.handleIdleCat1CompactMirrorState = function handleIdleCat1CompactMirrorState(event: Event & { detail?: { active?: boolean; reason?: string } }) {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        if (shouldIgnoreIdleCat1CompactMirrorState(detail)) return;
        if (!detail || !detail.active) {
            I.hideIdleCat1CompactMirror!(detail && detail.reason ? detail.reason : 'inactive');
            return;
        }
        showIdleCat1CompactMirror(detail);
    };

    function getIdleCat1PlayYarnReleaseTargetRect(detail: any) {
        if (!detail || typeof detail !== 'object') return null;
        const screenTarget = normalizeCompactDesktopRect(detail.targetScreenRect);
        if (screenTarget && !I.isElectronChatWindow!()) {
            const geo = typeof I.getSurfaceGeometry === 'function' ? I.getSurfaceGeometry() : null;
            const origin = geo && geo.bounds && Number.isFinite(Number(geo.bounds.x)) && Number.isFinite(Number(geo.bounds.y))
                ? { x: Number(geo.bounds.x), y: Number(geo.bounds.y) }
                : (I.legacyDesktopShim && typeof I.legacyDesktopShim.getFallbackWindowOrigin === 'function'
                    ? I.legacyDesktopShim.getFallbackWindowOrigin({ allowBrowserFallback: true })
                    : null);
            if (origin && Number.isFinite(origin.x) && Number.isFinite(origin.y)) {
                return normalizeCompactDesktopRect({
                    left: screenTarget.left - origin.x,
                    top: screenTarget.top - origin.y,
                    width: screenTarget.width,
                    height: screenTarget.height,
                });
            }
        }
        return normalizeCompactDesktopRect(detail.targetRect);
    }

    function applyIdleCat1PlayYarnRelease(detail: any) {
        if (!detail || !detail.releaseDrag) return;
        if (I.dragState) {
            requireBinding(I, 'stopDrag')({ suppressClick: true });
        }
        if (I.isElectronChatWindow!()) return;
        const shell = requireBinding(I, 'getShell')();
        if (!shell || !shell.classList || !shell.classList.contains('is-minimized')) return;
        const target = getIdleCat1PlayYarnReleaseTargetRect(detail);
        if (!target) return;
        const shellRect = shell.getBoundingClientRect();
        const width = shellRect && shellRect.width > 0 ? shellRect.width : requireBinding(I, 'MINIMIZED_SIZE');
        const height = shellRect && shellRect.height > 0 ? shellRect.height : requireBinding(I, 'MINIMIZED_SIZE');
        requireBinding(I, 'applyPosition')(
            target.left + target.width / 2 - width / 2,
            target.top + target.height / 2 - height / 2,
        );
        requireBinding(I, 'syncCompactInteractionGeometry')();
    }

    I.handleIdleCat1PlayYarnVisibility = function handleIdleCat1PlayYarnVisibility(event: Event & { detail?: { hidden?: boolean; releaseDrag?: boolean; targetScreenRect?: unknown; releaseReason?: string } }) {
        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
        const hidden = !!(detail && detail.hidden);
        const shell = requireBinding(I, 'getShell')();
        if (shell && shell.classList) {
            if (hidden && shell.classList.contains('is-minimized')) {
                shell.setAttribute('data-neko-cat1-play-hidden', 'true');
                requireBinding(I, 'syncCompactInteractionGeometry')();
            } else if (!hidden) {
                shell.removeAttribute('data-neko-cat1-play-hidden');
                requireBinding(I, 'syncCompactInteractionGeometry')();
            }
        }
        if (!hidden) {
            applyIdleCat1PlayYarnRelease(detail);
        }
        const bridge = win.nekoChatWindow;
        if (bridge && typeof bridge.setCompactChatBallTemporarilyHidden === 'function') {
            try {
                bridge.setCompactChatBallTemporarilyHidden(hidden, {
                    releaseDrag: !!(detail && detail.releaseDrag),
                    targetScreenRect: detail && detail.targetScreenRect ? detail.targetScreenRect : null,
                    releaseReason: detail && detail.releaseReason ? detail.releaseReason : '',
                });
            } catch (_) {}
        }
    };

    I.dispatchCompactSurfaceLayoutChange = function dispatchCompactSurfaceLayoutChange(rect) {
        let detail = rect || null;
        if (detail && I.isElectronChatWindow!()) {
            detail = Object.assign({}, detail, {
                screenRect: I.getCompactSurfaceResizeScreenRect!(detail),
                resizeActive: !!I.compactSurfaceResizeSession,
            });
        }
        if (detail) {
            detail = Object.assign({}, detail, {
                dragging: !!(I.dragState && I.dragState.compactSurface) || I.compactSurfaceDesktopDragActive,
            });
        }
        const CustomEventCtor = win.CustomEvent || (typeof CustomEvent === 'function' ? CustomEvent : null);
        if (typeof window.dispatchEvent === 'function' && typeof CustomEventCtor === 'function') {
            window.dispatchEvent(new CustomEventCtor('neko:compact-surface-layout-change', {
                detail,
            }));
        }
    };

    I.applyCompactSurfaceRect = function applyCompactSurfaceRect(left, top, width, height, options) {
        const shell = requireBinding(I, 'getShell')();
        if (!shell) return null;

        let safeWidth = Number(width);
        let safeHeight = Number(height);
        if (!Number.isFinite(safeWidth) || safeWidth <= 0) {
            safeWidth = I.COMPACT_SURFACE_MAX_WIDTH;
        }
        if (!Number.isFinite(safeHeight) || safeHeight <= 0) {
            safeHeight = I.COMPACT_SURFACE_DEFAULT_HEIGHT;
        }

        const clamped = I.clampCompactSurfacePosition!(Number(left) || 0, Number(top) || 0, {
            width: safeWidth,
            height: safeHeight,
        });
        const rect = {
            left: Math.round(clamped.left),
            top: Math.round(clamped.top),
            width: Math.round(safeWidth),
            height: Math.round(safeHeight),
        };

        I.compactSurfaceAnchorSnapshot = [
            rect.left,
            rect.top,
            rect.width,
            rect.height,
        ].join(':');
        I.compactSurfaceAnchorLocked = true;
        if (!options?.preserveBottom || !Number.isFinite(I.compactSurfaceBottom)) {
            I.compactSurfaceBottom = rect.top + rect.height;
        }
        shell.style.setProperty('--compact-surface-left', rect.left + 'px');
        shell.style.setProperty('--compact-surface-top', rect.top + 'px');
        shell.style.setProperty('--compact-surface-width', rect.width + 'px');
        shell.style.setProperty('--compact-surface-height', rect.height + 'px');
        document.documentElement.style.setProperty('--compact-surface-left', rect.left + 'px');
        document.documentElement.style.setProperty('--compact-surface-top', rect.top + 'px');
        document.documentElement.style.setProperty('--compact-surface-width', rect.width + 'px');
        document.documentElement.style.setProperty('--compact-surface-height', rect.height + 'px');
        if (I.isElectronChatWindow!()) {
            shell.style.setProperty('--desktop-compact-surface-left', rect.left + 'px');
            shell.style.setProperty('--desktop-compact-surface-top', rect.top + 'px');
            shell.style.setProperty('--desktop-compact-surface-width', rect.width + 'px');
            shell.style.setProperty('--desktop-compact-surface-height', rect.height + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-left', rect.left + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-top', rect.top + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-width', rect.width + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-height', rect.height + 'px');
        }
        shell.setAttribute('data-compact-surface-anchor-ready', 'true');
        shell.style.transform = 'none';
        if (options && options.persist && !I.isElectronChatWindow!()) {
            saveCompactSurfacePosition(rect.left, (I.compactSurfaceBottom ?? 0) - rect.height, rect.width, rect.height);
        }
        I.dispatchCompactSurfaceLayoutChange!(rect);
        requireBinding(I, 'syncCompactInteractionGeometry')();
        return rect;
    };

    I.seedCompactSurfaceAnchorForRender = function seedCompactSurfaceAnchorForRender() {
        const shell = requireBinding(I, 'getShell')();
        if (!shell || I.getCurrentChatSurfaceMode!() !== 'compact') return;
        if (I.compactSurfaceAnchorLocked) return;
        if (I.compactSurfaceDesktopResizeActive || I.compactSurfaceResizeSession) return;
        if ((I.dragState && I.dragState.compactSurface) || I.compactSurfaceDesktopDragActive) return;
        if (shell.hasAttribute('data-compact-surface-anchor-ready')) return;
        const layoutOverride = I.getElectronCompactLayoutOverride!();
        const target = requireBinding(I, 'getCompactSurfaceTarget')(layoutOverride);
        if (!target) {
            shell.removeAttribute('data-compact-surface-anchor-ready');
            return;
        }
        const left = Math.round(target.left);
        const top = Math.round(target.top);
        const width = Math.round(target.width);
        const height = Math.round(target.height || I.COMPACT_SURFACE_DEFAULT_HEIGHT);
        shell.style.setProperty('--compact-surface-left', left + 'px');
        shell.style.setProperty('--compact-surface-top', top + 'px');
        shell.style.setProperty('--compact-surface-width', width + 'px');
        shell.style.setProperty('--compact-surface-height', height + 'px');
        document.documentElement.style.setProperty('--compact-surface-left', left + 'px');
        document.documentElement.style.setProperty('--compact-surface-top', top + 'px');
        document.documentElement.style.setProperty('--compact-surface-width', width + 'px');
        document.documentElement.style.setProperty('--compact-surface-height', height + 'px');
        if (I.isElectronChatWindow!() || (layoutOverride && layoutOverride.surface)) {
            shell.style.setProperty('--desktop-compact-surface-left', left + 'px');
            shell.style.setProperty('--desktop-compact-surface-top', top + 'px');
            shell.style.setProperty('--desktop-compact-surface-width', width + 'px');
            shell.style.setProperty('--desktop-compact-surface-height', height + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-left', left + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-top', top + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-width', width + 'px');
            document.documentElement.style.setProperty('--desktop-compact-surface-height', height + 'px');
        }
        if (layoutOverride && layoutOverride.workArea) {
            document.documentElement.style.setProperty('--compact-desktop-workarea-width', Math.round(layoutOverride.workArea.width) + 'px');
            document.documentElement.style.setProperty('--compact-desktop-workarea-height', Math.round(layoutOverride.workArea.height) + 'px');
        }
        shell.setAttribute('data-compact-surface-anchor-ready', 'true');
    };

    I.getCurrentCompactSurfaceRect = function getCurrentCompactSurfaceRect() {
        const shell = requireBinding(I, 'getShell')();
        if (!shell) return null;
        const domRect = requireBinding(I, 'normalizeCompactDomRect')(shell.getBoundingClientRect());
        if (!domRect) return null;
        const css = window.getComputedStyle ? window.getComputedStyle(document.documentElement) : null;
        const cssLeft = css ? parseFloat(css.getPropertyValue('--compact-surface-left')) : NaN;
        const cssTop = css ? parseFloat(css.getPropertyValue('--compact-surface-top')) : NaN;
        const cssWidth = css ? parseFloat(css.getPropertyValue('--compact-surface-width')) : NaN;
        const cssHeight = css ? parseFloat(css.getPropertyValue('--compact-surface-height')) : NaN;
        return {
            left: Number.isFinite(cssLeft) ? cssLeft : domRect.left,
            top: Number.isFinite(cssTop) ? cssTop : domRect.top,
            width: Number.isFinite(cssWidth) && cssWidth > 0 ? cssWidth : domRect.width,
            height: Number.isFinite(cssHeight) && cssHeight > 0 ? cssHeight : domRect.height,
        };
    };

    I.getCompactSurfaceDesktopWindowX = function getCompactSurfaceDesktopWindowX() {
        const windowBounds = I.getCompactSurfaceDesktopWindowBounds!();
        const x = Number(windowBounds && windowBounds.x);
        return Number.isFinite(x) ? x : 0;
    };

    return I;
}
