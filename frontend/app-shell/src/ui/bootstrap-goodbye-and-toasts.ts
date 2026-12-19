/**
 * frontend/app-shell/src/ui/bootstrap-goodbye-and-toasts.ts
 * UI display helpers: shared runtime contract, goodbye resource suspend,
 * status/voice toasts, prominent notices, and survey modal.
 *
 * Strictly zero top-level side effects: all runtime state and listeners are
 * initialized only when initUiDomain() executes via
 * window.__NEKO_APP_SHELL__.initDomain('ui').
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

export interface UiAppState {
    dom: Record<string, any>;
    goodbyeResourceSuspended?: boolean;
    goodbyeResourceSuspendPending?: boolean;
    goodbyeResourceSuspendSnapshot?: Record<string, any> | null;
    statusToastTimeout?: any;
    _statusToastRemaining?: number | null;
    _statusToastStart?: number | null;
    _statusToastShowTimer?: any;
    _statusToastCleanupTimer?: any;
    _statusToastPriority: number;
    localAsrPreparingMessage?: string | null;
    isRecording?: boolean;
    voiceStartPending?: boolean;
    voiceChatActive?: boolean;
    isTextSessionActive?: boolean;
    isSwitchingMode?: boolean;
    focusModeEnabled?: boolean;
    proactiveChatEnabled?: boolean;
    proactiveVisionEnabled?: boolean;
    [key: string]: any;
}

export interface UiPublicApi {
    api?: {
        setMouseThrough?: (enabled: boolean) => void;
        copyText?: (value: string) => any;
        [key: string]: any;
    };
    completeGoodbyeResourceSuspend: (token: any) => any;
    restoreGoodbyeResourceSuspend: (reason?: any) => any;
    showStatusToast: (message: any, duration?: any, options?: Record<string, any>) => void;
    showVoicePreparingToast: (message?: any) => void;
    hideVoicePreparingToast: (options?: Record<string, any>) => void;
    showReadyToSpeakToast: (message?: any) => void;
    syncFloatingMicButtonState: (isRecording: any) => void;
    syncFloatingScreenButtonState: (isSharing: any) => void;
    showProminentNotice: (notice: any) => Promise<void>;
    showSurveyModal: (survey?: any) => Promise<any>;
    hideLive2d: () => void;
    showLive2d: (options?: Record<string, any>) => void;
    showCurrentModel: (options?: Record<string, any>) => Promise<any>;
    returnFromGoodbye: (options?: Record<string, any>) => Promise<boolean>;
    initFloatingButtonListeners: () => void;
    ensureHiddenElements: () => void;
    initFinalUiGuards: () => void;
    [key: string]: any;
}

/**
 * Private typed runtime shared across the 6 UI TypeScript modules inside a
 * single `initUiDomain()` closure. Never exposed on `window`.
 */
export interface UiRuntime {
    mod: Partial<UiPublicApi>;
    S: UiAppState;

    // Part 1: bootstrap-goodbye-and-toasts constants & state
    NEKO_MODEL_CAT_TRANSITION_ASSET: string;
    NEKO_MODEL_CAT_TRANSITION_DURATION_MS: number;
    NEKO_MODEL_CAT_TRANSITION_LOOP_GUARD_MS: number;
    NEKO_MODEL_CAT_REVEAL_BEFORE_SMOKE_HIDE_MS: number;
    NEKO_MODEL_CAT_TRANSITION_LOAD_FALLBACK_MS: number;
    NEKO_MODEL_CAT_TO_MODEL_LOCK_MS: number;
    NEKO_MODEL_CAT_TRANSITION_MODEL_SCALE: number;
    NEKO_MODEL_CAT_TRANSITION_SIZE_FACTOR: number;
    NEKO_MODEL_CAT_TRANSITION_MIN_SIZE: number;
    NEKO_MODEL_CAT_TRANSITION_MAX_SIZE: number;
    NEKO_MODEL_CAT_TRANSITION_EDGE_MASK: string;
    NEKO_MODEL_RETURN_ENTER_TRANSITION: string;
    NEKO_MODEL_RETURN_ENTER_CLEANUP_MS: number;
    NEKO_MODEL_RETURN_ENTER_SETTLE_BUFFER_MS: number;
    NEKO_MODEL_GOODBYE_VISUAL_FADE_TRANSITION: string;
    NEKO_MODEL_RETURN_CANVAS_FADE_TRANSITION: string;
    NEKO_MODEL_RETURN_CANVAS_FADE_CLEANUP_MS: number;
    NEKO_GOODBYE_IDLE_APPEARANCE_CAT: string;
    NEKO_GOODBYE_IDLE_APPEARANCE_BALL: string;
    NEKO_GOODBYE_IDLE_APPEARANCE_ATTR: string;
    NEKO_GOODBYE_IDLE_BALL_ASSET: string;
    NEKO_MODEL_CAT_TRANSITION_VERSION: string;
    nekoGoodbyeIdleAppearance: string;
    nekoModelCatTransitionToken: number;
    nekoModelCatTransitionActive: any;
    _voicePreparingHideTimer: any;

    // Part 1: bootstrap-goodbye-and-toasts helpers
    normalizeNekoGoodbyeIdleAppearance: (value: unknown) => string;
    publishCatLocalActive: (active: boolean, detail?: Record<string, any>) => void;
    beginGoodbyeResourceSuspend: (options?: Record<string, any>) => number;
    completeGoodbyeResourceSuspend: (token: any) => void;
    restoreGoodbyeResourceSuspend: (reason?: any) => void;
    showStatusToast: (message: any, duration?: any, options?: Record<string, any>) => void;
    showVoicePreparingToast: (message?: any) => void;
    hideVoicePreparingToast: (options?: Record<string, any>) => void;
    showReadyToSpeakToast: (message?: any) => void;
    syncFloatingMicButtonState: (isRecording: any) => void;
    syncFloatingScreenButtonState: (isSharing: any) => void;

    // Part 2: model-display
    pendingPngtuberReturnConfig: any;
    keepAvatarRootContainerPassthrough: (container: any) => boolean;
    isNativeReturnBallViewportSize: (width?: any, height?: any) => boolean;
    getPendingModelViewportRestoreBounds: (options?: any) => any;
    setPendingNativeModelViewportRestoreBounds: (bounds: any) => void;
    isModelViewportRestored: (expectedBounds?: any, tolerance?: any) => boolean;
    ensureModelViewportReadyBeforeShowCurrentModel: (options?: any) => Promise<any>;
    ensureActiveModelOverlayControls: (prefix: string) => any;
    hideLive2d: () => void;
    showLive2d: (options?: Record<string, any>) => void;
    showCurrentModel: (options?: Record<string, any>) => Promise<any>;

    // Part 3: return-transitions constants & state
    MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_SIZE: number;
    RETURN_BALL_DRAG_RECOVERY_POLL_MS: number;
    RETURN_BALL_DRAG_STALE_RECOVERY_MS: number;
    MULTI_WINDOW_RETURN_BALL_DRAG_SHRINK_FALLBACK_MS: number;
    MULTI_WINDOW_RETURN_BALL_DRAG_RESTORE_FALLBACK_MS: number;
    MULTI_WINDOW_RETURN_BALL_REVEAL_FALLBACK_MS: number;
    NEKO_MODEL_FORM_PREPARE_TIMEOUT_MS: number;
    multiWindowReturnBallDragState: any;
    modelReturnEnterSequence: number;
    savedGoodbyeReturnBallRect: any;

    // Part 3: return-transitions helpers
    getReturnButtonAppearance: (container: any) => string;
    isNativeReturnBallDragDisabled: () => boolean;
    isNiriPhysicalCropReturnBallDragActive: () => boolean;
    isIdleCat1PlaygroundActiveForReturnBallDesktopBridge: (container?: any) => boolean;
    scheduleIdleReturnBallDesktopDragState: (container: any, activeOrRect: any, options?: Record<string, any>) => void;
    scheduleIdleReturnBallDesktopBridge: (reasonOrContainer?: any, containerOrReason?: any, options?: Record<string, any>) => void;
    clearMultiWindowReturnBallDeferredWork: (state?: any) => void;
    clearReturnBallDragRecoveryTimer: (state?: any) => void;
    restoreSavedReturnBallStyle: (container: any, savedStyle?: any) => void;
    cleanupMultiWindowReturnBallDrag: (options?: any) => void;
    applyPngtuberScreenDelta: (dx: number, dy: number) => any;
    shouldAnimateModelCatTransition: () => boolean;
    isNekoModelCatTransitionActive: (direction?: any) => boolean;
    reserveNekoModelCatTransition: (direction?: any) => any;
    releaseNekoModelCatTransition: (token: any) => void;
    toNekoVirtualTransitionRect: (rect: any) => any;
    getReturnBallDragScreenCoordinate: (rawValue: any, windowOffset?: any) => number;
    getReturnBallDragScreenRect: (screenX: any, screenY: any, width: any, height: any) => any;
    getActiveModelTransitionRect: (options?: any) => any;
    waitForAnimationFrames: (count?: number) => Promise<void>;
    cancelModelReturnEnter: (container?: any) => void;
    consumeModelReturnEnterRect: () => any;
    prepareModelReturnContainer: (container: any, rect?: any, options?: Record<string, any>) => any;
    playModelReturnEnter: (container: any, rect?: any, options?: Record<string, any>) => any;
    playModelGoodbyeExit: (container: any, options?: Record<string, any>) => any;
    prepareModelCatForm: (options?: any) => Promise<any>;
    ensureModelReturnFormReady: (sequence?: any, options?: Record<string, any>) => Promise<any>;
    settleReturnedModelBounds: (wasMoved: boolean, options?: Record<string, any>) => Promise<void>;
    applyGoodbyeIdleAppearanceToReturnButton: (container: any, appearance?: any, options?: any) => any;
    getVisibleIdleReturnBallContainer: () => any;
    restartNekoModelCatRevealArt: (container: any) => void;
    isNekoIdleCat1EdgePeekEligible: (container?: any) => boolean;
    getNekoIdleCat1EdgePeekPlacement: (
        left: any,
        top: any,
        width: any,
        height: any,
        viewportWidth?: any,
        viewportHeight?: any,
    ) => any;
    _getNekoIdleCat1EdgePeekVisualShiftY: (container: any, placement?: any) => number;
    applyNekoIdleCat1EdgePeek: (container: any, options?: Record<string, any>) => any;
    clearNekoIdleCat1EdgePeek: (container: any, options?: any) => void;
    restoreNekoIdleCat1EdgePeekBeforeDrag: (container: any, options?: Record<string, any>) => any;
    hideReturnBallContainer: (container: any, options?: any) => void;
    showReturnBallContainer: (container: any, anchorRect?: any, options?: Record<string, any>) => any;
    revealReturnBallContainer: (container: any, reason?: any, options?: Record<string, any>) => void;
    playNekoModelCatTransition: (options?: Record<string, any>) => any;

    // Part 4: return-window-drag
    ensureMultiWindowReturnBallDrag: (container: any) => void;

    // Part 5: surface-floating-controls
    nekoCatReturnInProgress: boolean;
    nekoCatReturnOperation: any;
    setGoodbyePointerBlocked: (element: any, blocked: boolean, options?: Record<string, any>) => void;
    clearGoodbyePointerBlocks: () => void;
    cancelGoodbyeReturn: (reason?: any) => void;
    returnFromGoodbye: (options?: Record<string, any>) => Promise<boolean>;
}

declare global {
    var safeT: ((key: string, fallback?: string) => string) | undefined;
    var lanlan_config: Record<string, any> | undefined;
    var _dispatchNekoIdleReturnBallManualMove:
        | ((container: any, reason: string, detail?: Record<string, any>) => void)
        | undefined;

    interface Window {
        AgentHUD?: any;
        NekoDesktopWindowEdgePeek?: any;
        NekoDesktopWindowGravity?: any;
        NekoDesktopWindowTopEdgePerch?: any;
        NekoEdgePeekController?: any;
        NekoPointerGate?: {
            setElementBlocked?: (element: any, token: string, blocked: boolean, options?: Record<string, any>) => void;
            isElementBlocked?: (element: any, token: string) => boolean;
            [key: string]: any;
        };
        NekoUI?: any;
        __NEKO_DISABLE_NATIVE_RETURN_BALL_DRAG__?: boolean;
        __NEKO_MULTI_WINDOW__?: boolean;
        __nekoGoodbyeIdleAppearance?: string;
        __nekoGoodbyeResourceSuspendPending?: boolean;
        __nekoGoodbyeResourceSuspendSnapshot?: Record<string, any> | null;
        __nekoOpenFullCommunityOnce?: boolean;
        __nekoSocialOpenState?: any;
        __nekoSocialThemeBridgeInstalled?: boolean;
        __nekoSocialThemeBridgeState?: any;
        _agentTaskMap?: any;
        _goodbyeHideTimerId?: any;
        _goodbyeResetClickTimerId?: any;
        _mmdCanvasFadeInId?: any;
        _nekoModelReturnEnterContainer?: any;
        _nekoModelReturnEnterPromise?: Promise<any> | null;
        _nekoModelReturnEnterRect?: any;
        _nekoModelReturnEnterResolve?: ((value?: any) => void) | null;
        _nekoModelReturnEnterTimer?: any;
        _returnFadeTimer?: any;
        _savedGoodbyeRect?: any;
        _vrmCanvasFadeInId?: any;
        _vrmCanvasFadeInListener?: any;
        appConst?: Record<string, any>;
        checkAndToggleTaskHUD?: (...args: any[]) => any;
        electronShell?: any;
        ensureHiddenElements?: () => void;
        focusModeEnabled?: boolean;
        getNekoGoodbyeIdleAppearance?: () => string;
        goodbyeResourceSuspended?: boolean;
        hideAllNekoReturnBallContainers?: (reason?: string) => void;
        hideLive2d?: () => void;
        hideNekoReturnBallContainer?: (container: any) => void;
        hideVoicePreparingToast?: (options?: Record<string, any>) => void;
        isInTutorial?: boolean | (() => boolean);
        isNekoGoodbyeResourceSuspended?: () => boolean;
        isNekoGoodbyeResourceSuspendingOrSuspended?: () => boolean;
        isRecording?: boolean;
        live2d?: any;
        nekoAgentHud?: any;
        nekoAutoGoodbye?: any;
        nekoCatMind?: any;
        nekoLive2DPeek?: any;
        nekoPetDrag?: any;
        nekoPetPowerSave?: any;
        nekoSocial?: any;
        nekoSocialHub?: any;
        nekoSocialUnlock?: any;
        nekoSubtitleWindow?: any;
        nekoTheme?: any;
        nekoVisitCatScene?: any;
        nekoVoiceAutoScreen?: any;
        nekoYuiGuideLive2dPreparing?: boolean;
        playNekoModelCatTransition?: (options?: Record<string, any>) => any;
        proactiveChatEnabled?: boolean;
        proactiveVisionEnabled?: boolean;
        renderMiniMarkdown?: (text: string) => string;
        resetProactiveChatBackoff?: () => void;
        safeT?: (key: string, fallback?: string) => string;
        showCurrentModel?: (options?: Record<string, any>) => Promise<any>;
        showProminentNotice?: (notice: any) => void;
        showReadyToSpeakToast?: (message?: string) => void;
        showSurveyModal?: (survey?: any) => void;
        showVoicePreparingToast?: (message?: string) => void;
        startScreenSharing?: (...args: any[]) => any;
        stopAgentTaskPolling?: (...args: any[]) => any;
        stopScreenSharing?: (...args: any[]) => any;
        syncFloatingMicButtonState?: (isRecording: boolean) => void;
        syncFloatingScreenButtonState?: (isSharing: boolean) => void;
        translateStatusMessage?: (message: string) => string;
    }
}

export function createUiRuntime(): UiRuntime {
    return {} as UiRuntime;
}

export function initBootstrapGoodbyeAndToasts(rt: UiRuntime): void {
    window.appUi = window.appUi || {};
    rt.mod = window.appUi;
    rt.S = window.appState as UiAppState;
    rt.NEKO_MODEL_CAT_TRANSITION_ASSET = '/static/assets/neko-idle/cat_model_change.gif';
    rt.NEKO_MODEL_CAT_TRANSITION_DURATION_MS = 850;
    rt.NEKO_MODEL_CAT_TRANSITION_LOOP_GUARD_MS = 70;
    rt.NEKO_MODEL_CAT_REVEAL_BEFORE_SMOKE_HIDE_MS = 48;
    rt.NEKO_MODEL_CAT_TRANSITION_LOAD_FALLBACK_MS = 1200;
    rt.NEKO_MODEL_CAT_TO_MODEL_LOCK_MS = 1120;
    rt.NEKO_MODEL_CAT_TRANSITION_MODEL_SCALE = 0.38;
    rt.NEKO_MODEL_CAT_TRANSITION_MIN_SIZE = 260;
    rt.NEKO_MODEL_CAT_TRANSITION_MAX_SIZE = 680;
    rt.NEKO_MODEL_CAT_TRANSITION_SIZE_FACTOR = 0.86;
    rt.NEKO_MODEL_CAT_TRANSITION_EDGE_MASK = 'radial-gradient(circle at center, #000 0%, #000 44%, rgba(0,0,0,0.72) 58%, rgba(0,0,0,0.18) 72%, rgba(0,0,0,0) 88%, rgba(0,0,0,0) 100%)';
    rt.NEKO_MODEL_RETURN_ENTER_TRANSITION = 'opacity 1120ms ease-out, transform 1080ms cubic-bezier(0.22, 1, 0.36, 1)';
    rt.NEKO_MODEL_RETURN_ENTER_CLEANUP_MS = 1160;
    rt.NEKO_MODEL_RETURN_ENTER_SETTLE_BUFFER_MS = 180;
    rt.NEKO_MODEL_RETURN_CANVAS_FADE_TRANSITION = 'opacity 1.12s ease-out';
    rt.NEKO_MODEL_RETURN_CANVAS_FADE_CLEANUP_MS = 1160;
    rt.NEKO_MODEL_GOODBYE_VISUAL_FADE_TRANSITION = 'opacity 240ms ease-in';
    rt.NEKO_GOODBYE_IDLE_APPEARANCE_CAT = 'cat';
    rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL = 'ball';
    rt.NEKO_GOODBYE_IDLE_APPEARANCE_ATTR = 'data-neko-goodbye-idle-appearance';
    rt.NEKO_GOODBYE_IDLE_BALL_ASSET = '/static/icons/expand_icon_off_ball.png';
    rt.publishCatLocalActive = function publishCatLocalActive(active, detail = {}) {
        let currentTier = typeof detail.tier === 'string' ? detail.tier : '';
        if (!currentTier) {
            try {
                const goodbyeState = window.nekoAutoGoodbye
                    && typeof window.nekoAutoGoodbye.getState === 'function'
                    ? window.nekoAutoGoodbye.getState()
                    : null;
                currentTier = goodbyeState && typeof goodbyeState.visualTier === 'string'
                    ? goodbyeState.visualTier
                    : '';
            } catch (_) {}
        }
        window.dispatchEvent(new CustomEvent('neko:cat-local-active-change', {
            detail: Object.assign({}, detail, {
                active: active === true,
                ...(currentTier ? { tier: currentTier } : {}),
                timestamp: Number(detail.timestamp) || Date.now()
            })
        }));
    };
    rt.normalizeNekoGoodbyeIdleAppearance = function normalizeNekoGoodbyeIdleAppearance(mode) {
        return mode === rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL
            ? rt.NEKO_GOODBYE_IDLE_APPEARANCE_BALL
            : rt.NEKO_GOODBYE_IDLE_APPEARANCE_CAT;
    }
    rt.NEKO_MODEL_CAT_TRANSITION_VERSION = (() => {
        try {
            const currentScript = document.currentScript as HTMLScriptElement | null;
            if (currentScript && currentScript.src) {
                return new URL(currentScript.src, window.location.href).searchParams.get('v') || '';
            }
        } catch (_) {}
        return '';
    })();
    rt.nekoModelCatTransitionToken = 0;
    rt.nekoModelCatTransitionActive = null;
    rt.nekoGoodbyeIdleAppearance = rt.normalizeNekoGoodbyeIdleAppearance(window.__nekoGoodbyeIdleAppearance);
    window.__nekoGoodbyeIdleAppearance = rt.nekoGoodbyeIdleAppearance;
    const GOODBYE_RESOURCE_SUSPEND_STORAGE_KEY = 'neko-goodbye-resource-suspended';
    let goodbyeResourceSuspendToken = 0;

    function getGoodbyeResourceSnapshot() {
        return rt.S && rt.S.goodbyeResourceSuspendSnapshot ? rt.S.goodbyeResourceSuspendSnapshot : null;
    }

    function publishGoodbyeResourceState(snapshot: any, source: any) {
        const suspended = !!(snapshot && snapshot.suspended);
        const pending = !!(snapshot && snapshot.pending);
        if (rt.S) {
            rt.S.goodbyeResourceSuspended = suspended;
            rt.S.goodbyeResourceSuspendPending = pending;
            rt.S.goodbyeResourceSuspendSnapshot = snapshot || null;
        }
        window.goodbyeResourceSuspended = suspended;
        window.__nekoGoodbyeResourceSuspendPending = pending;
        window.__nekoGoodbyeResourceSuspendSnapshot = snapshot || null;
        try {
            localStorage.setItem(GOODBYE_RESOURCE_SUSPEND_STORAGE_KEY, suspended ? 'true' : 'false');
        } catch (_) { /* ignore */ }
        window.dispatchEvent(new CustomEvent('neko:goodbye-resource-suspend-state', {
            detail: {
                suspended,
                pending,
                source: source || 'goodbye-resource',
                token: snapshot ? snapshot.token : goodbyeResourceSuspendToken,
                activeModelType: snapshot ? snapshot.activeModelType : ''
            }
        }));
    }

    publishGoodbyeResourceState(null, 'goodbye-resource-boot');

    window.isNekoGoodbyeResourceSuspended = function () {
        return !!(rt.S && rt.S.goodbyeResourceSuspended);
    };

    window.isNekoGoodbyeResourceSuspendingOrSuspended = function () {
        return !!(rt.S && (rt.S.goodbyeResourceSuspended || rt.S.goodbyeResourceSuspendPending));
    };

    function isVisibleElement(el: any) {
        if (!el) return false;
        if (el.classList && el.classList.contains('hidden')) return false;
        if (el.style && el.style.display === 'none') return false;
        try {
            const style = window.getComputedStyle ? window.getComputedStyle(el) : null;
            if (style && (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0')) {
                return false;
            }
        } catch (_) { /* ignore */ }
        return true;
    }

    function isElementVisibleById(id: string) {
        return isVisibleElement(document.getElementById(id));
    }

    function getActiveGoodbyeModelType(fallbackType?: string) {
        if (fallbackType) return fallbackType;
        if (isElementVisibleById('mmd-container')) return 'mmd';
        if (isElementVisibleById('vrm-container')) return 'vrm';
        const configured = (window.lanlan_config?.model_type || '').toLowerCase();
        if (configured === 'pngtuber' && isElementVisibleById('pngtuber-container')) return 'pngtuber';
        return 'live2d';
    }

    function getModelManagerByType(type: string) {
        if (type === 'live2d') return window.live2dManager;
        if (type === 'vrm') return window.vrmManager;
        if (type === 'mmd') return window.mmdManager;
        if (type === 'pngtuber') return window.pngtuberManager;
        return null;
    }

    function isModelRenderingActive(type: string, manager: any) {
        if (!manager) return false;
        // 各形态的空闲低频 tick 模式下，rAF id / ticker.started 都是"停"的假象
        // （渲染由 setInterval 驱动）——必须把 _idleTickMode 也算作"在渲染"，
        // 否则 goodbye 资源暂停会漏掉它们。
        if (type === 'live2d') {
            const ticker = manager.pixi_app && manager.pixi_app.ticker;
            return !!(ticker && (ticker.started !== false || manager._idleTickMode));
        }
        if (type === 'vrm') {
            return !!(manager._animationFrameId || manager._idleTickMode);
        }
        if (type === 'mmd') {
            return !!(manager._animationFrameId || (manager.core && manager.core._idleTickMode));
        }
        if (type === 'pngtuber') {
            const container = manager.container || document.getElementById('pngtuber-container');
            return !!(container && container.style.display !== 'none' &&
                !(container.classList && container.classList.contains('hidden')));
        }
        return false;
    }

    function pauseModelRenderingForGoodbye(snapshot: any) {
        const activeModelType = snapshot && snapshot.activeModelType;
        ['live2d', 'vrm', 'mmd', 'pngtuber'].forEach((type) => {
            const manager = getModelManagerByType(type);
            if (!manager || typeof manager.pauseRendering !== 'function') return;
            if (activeModelType !== type && !isModelRenderingActive(type, manager)) return;
            try {
                manager.pauseRendering();
                snapshot.pausedByCat[type] = true;
            } catch (error) {
                console.warn('[GoodbyeResource] pauseRendering failed:', type, error);
            }
        });
    }

    function resumeModelRenderingFromGoodbye(snapshot: any) {
        if (!snapshot || !snapshot.pausedByCat) return;
        ['live2d', 'vrm', 'mmd', 'pngtuber'].forEach((type) => {
            if (!snapshot.pausedByCat[type]) return;
            const manager = getModelManagerByType(type);
            if (!manager || typeof manager.resumeRendering !== 'function') return;
            try {
                manager.resumeRendering();
            } catch (error) {
                console.warn('[GoodbyeResource] resumeRendering failed:', type, error);
            }
        });
    }

    function isSubtitleDisplayVisible() {
        return isVisibleElement(document.getElementById('subtitle-display'));
    }

    function wasSubtitleVisibleBeforeGoodbyeSnapshot() {
        try {
            const subtitleBridge: any = window.subtitleBridge;
            if (subtitleBridge && typeof subtitleBridge.wasVisibleBeforeGoodbye === 'function' &&
                subtitleBridge.wasVisibleBeforeGoodbye()) {
                return true;
            }
        } catch (_) { /* ignore */ }
        return isSubtitleDisplayVisible();
    }

    function isAgentHudVisible() {
        const hud = document.getElementById('agent-task-hud');
        return !!(hud && hud.style.display !== 'none' && hud.style.opacity !== '0');
    }

    function hideSubtitleSettingsDomForGoodbye() {
        const panel = document.getElementById('subtitle-settings-panel');
        if (panel) {
            panel.classList.add('hidden');
            panel.style.opacity = '0';
        }
        const settingsBtn = document.getElementById('subtitle-settings-btn');
        if (settingsBtn) {
            settingsBtn.setAttribute('aria-expanded', 'false');
        }
    }

    function hideGoodbyeAuxiliaryWindows(snapshot: any) {
        try {
            const subtitleBridge: any = window.subtitleBridge;
            if (subtitleBridge && typeof subtitleBridge.suspendForGoodbye === 'function') {
                subtitleBridge.suspendForGoodbye({ source: 'goodbye-resource-suspend' });
            }
        } catch (error) {
            console.warn('[GoodbyeResource] subtitle suspend failed:', error);
        }
        hideSubtitleSettingsDomForGoodbye();
        try {
            if (window.nekoSubtitleWindow && typeof window.nekoSubtitleWindow.hide === 'function') {
                window.nekoSubtitleWindow.hide();
            }
        } catch (_) { /* ignore */ }
        try {
            if (window.AgentHUD && typeof window.AgentHUD.hideAgentTaskHUD === 'function') {
                window.AgentHUD.hideAgentTaskHUD();
            }
            if (typeof window.stopAgentTaskPolling === 'function') {
                window.stopAgentTaskPolling({ source: 'goodbye-resource-suspend' });
            }
            if (window.nekoAgentHud && typeof window.nekoAgentHud.hide === 'function') {
                window.nekoAgentHud.hide();
            }
            // Decouple visual perception in cat/goodbye mode (decision 3A): page-in HUD stays hidden
            // and goodbye_silent stays locked, while yarn-ball badge aggregation stays active.
            if (typeof window.dispatchEvent === 'function' && typeof CustomEvent === 'function') {
                const currentTasks = window._agentTaskMap && typeof window._agentTaskMap.values === 'function'
                    ? Array.from(window._agentTaskMap.values())
                    : [];
                window.dispatchEvent(new CustomEvent('neko:agent-tasks-updated', {
                    detail: { tasks: currentTasks, source: 'goodbye-resource-suspend' }
                }));
            }
        } catch (error) {
            console.warn('[GoodbyeResource] Agent HUD suspend failed:', error);
        }
        snapshot.subtitleWindowHiddenByCat = true;
        snapshot.agentHudHiddenByCat = true;
    }

    rt.beginGoodbyeResourceSuspend = function beginGoodbyeResourceSuspend(options = {}) {
        const token = ++goodbyeResourceSuspendToken;
        const activeModelType = getActiveGoodbyeModelType(options.activeModelType);
        const snapshot = {
            token,
            pending: true,
            suspended: false,
            activeModelType,
            pausedByCat: { live2d: false, vrm: false, mmd: false, pngtuber: false },
            subtitleWindowWasVisible: wasSubtitleVisibleBeforeGoodbyeSnapshot(),
            agentHudWasVisible: isAgentHudVisible(),
            subtitleWindowHiddenByCat: false,
            agentHudHiddenByCat: false
        };
        publishGoodbyeResourceState(snapshot, 'goodbye-resource-pending');
        return token;
    }

    rt.completeGoodbyeResourceSuspend = function completeGoodbyeResourceSuspend(token) {
        const snapshot = getGoodbyeResourceSnapshot();
        if (!snapshot || snapshot.token !== token) return;
        if (typeof window.isNekoGoodbyeModeActive === 'function' && !window.isNekoGoodbyeModeActive()) {
            publishGoodbyeResourceState(null, 'goodbye-resource-stale');
            return;
        }
        snapshot.pending = false;
        snapshot.suspended = true;
        publishGoodbyeResourceState(snapshot, 'goodbye-resource-suspended');
        hideGoodbyeAuxiliaryWindows(snapshot);
        pauseModelRenderingForGoodbye(snapshot);
        publishGoodbyeResourceState(snapshot, 'goodbye-resource-paused');
    }

    rt.restoreGoodbyeResourceSuspend = function restoreGoodbyeResourceSuspend(reason) {
        goodbyeResourceSuspendToken += 1;
        const snapshot = getGoodbyeResourceSnapshot();
        if (!snapshot) {
            publishGoodbyeResourceState(null, reason || 'goodbye-resource-restore-empty');
            return;
        }
        resumeModelRenderingFromGoodbye(snapshot);
        publishGoodbyeResourceState(null, reason || 'goodbye-resource-restoring');
        try {
            const subtitleBridge: any = window.subtitleBridge;
            if (subtitleBridge && typeof subtitleBridge.restoreAfterGoodbye === 'function') {
                subtitleBridge.restoreAfterGoodbye({
                    source: reason || 'goodbye-resource-restore',
                    restoreWindow: true
                });
            }
        } catch (error) {
            console.warn('[GoodbyeResource] subtitle restore failed:', error);
        }
        if (snapshot.subtitleWindowWasVisible) {
            try {
                if (window.nekoSubtitleWindow && typeof window.nekoSubtitleWindow.show === 'function') {
                    window.nekoSubtitleWindow.show();
                }
            } catch (_) { /* ignore */ }
        }
        if (snapshot.agentHudWasVisible) {
            try {
                if (window.AgentHUD && typeof window.AgentHUD.showAgentTaskHUD === 'function') {
                    window.AgentHUD.showAgentTaskHUD();
                }
                if (typeof window.checkAndToggleTaskHUD === 'function') {
                    window.checkAndToggleTaskHUD();
                }
            } catch (error) {
                console.warn('[GoodbyeResource] Agent HUD restore failed:', error);
            }
        } else if (window._agentTaskMap && window._agentTaskMap.size > 0) {
            try {
                if (typeof window.checkAndToggleTaskHUD === 'function') {
                    window.checkAndToggleTaskHUD();
                }
            } catch (error) {
                console.warn('[GoodbyeResource] Agent HUD task restore check failed:', error);
            }
        }
    }

    rt.mod.restoreGoodbyeResourceSuspend = rt.restoreGoodbyeResourceSuspend;
    rt.mod.completeGoodbyeResourceSuspend = rt.completeGoodbyeResourceSuspend;
    window.addEventListener('neko:goodbye-state-cleared', (event: Event) => {
        const detail = event && (event as CustomEvent).detail ? (event as CustomEvent).detail : {};
        const reason = detail.reason || 'goodbye-state-cleared';
        rt.restoreGoodbyeResourceSuspend(reason);
    });

    // ================================================================
    //  1. Status toast  (app.js lines 86-145)
    // ================================================================

    /**
     * Show / hide the floating status toast bubble.
     * @param {string} message  Text to display (empty string hides)
     * @param {number} [duration=3000]  Auto-hide delay in ms
     * @param {object} [options]  Additional options
     * @param {number} [options.priority=0]  Priority level (higher = more important, won't be overwritten by lower priority)
     * @param {boolean} [options.important=false]  Whether this is an important message (same as priority=100)
     */
    rt.showStatusToast = function showStatusToast(message, duration, options = {}) {
        if (duration == null) duration = 3000;
        const priority = (options && options.important) ? 100 : ((options && options.priority) || 0);

        const statusToast = rt.S.dom.statusToast || document.getElementById('status-toast');
        const statusElement = rt.S.dom.statusElement || document.getElementById('status');

        if (!statusToast) {
            console.error(window.t!('console.statusToastNotFound'));
            return;
        }
        rt.S.dom.statusToast = statusToast;
        if (statusElement) rt.S.dom.statusElement = statusElement;

        function scheduleHide(ms: number) {
            if (rt.S.statusToastTimeout) clearTimeout(rt.S.statusToastTimeout);
            rt.S._statusToastRemaining = ms;
            rt.S._statusToastStart = Date.now();
            rt.S.statusToastTimeout = setTimeout(hideNow, ms);
        }

        function copyStatusToastTextLegacy(value: string) {
            if (!document.body || typeof document.execCommand !== 'function') return false;
            const activeElement: any = document.activeElement;
            const selectionStart = activeElement && typeof activeElement.selectionStart === 'number'
                ? activeElement.selectionStart
                : null;
            const selectionEnd = activeElement && typeof activeElement.selectionEnd === 'number'
                ? activeElement.selectionEnd
                : null;
            const textArea = document.createElement('textarea');
            textArea.value = value;
            textArea.setAttribute('readonly', '');
            textArea.style.cssText = 'position:fixed;left:-9999px;top:0;opacity:0;pointer-events:none;';
            document.body.appendChild(textArea);
            let copied = false;
            try {
                textArea.focus({ preventScroll: true });
                textArea.select();
                copied = document.execCommand('copy') === true;
            } catch (_) {
                copied = false;
            }
            textArea.remove();
            try {
                if (activeElement && typeof activeElement.focus === 'function') {
                    activeElement.focus({ preventScroll: true });
                    if (selectionStart !== null
                        && selectionEnd !== null
                        && typeof activeElement.setSelectionRange === 'function') {
                        activeElement.setSelectionRange(selectionStart, selectionEnd);
                    }
                }
            } catch (_) {}
            return copied;
        }

        function copyStatusToastText(value: string) {
            if (!value) return Promise.resolve(false);
            const copyWithWebClipboard = () => {
                try {
                    if (typeof navigator !== 'undefined'
                        && navigator.clipboard
                        && typeof navigator.clipboard.writeText === 'function') {
                        return navigator.clipboard.writeText(value)
                            .then(() => true)
                            .catch(() => copyStatusToastTextLegacy(value));
                    }
                } catch (_) {}
                return Promise.resolve(copyStatusToastTextLegacy(value));
            };
            try {
                if (rt.mod.api && typeof rt.mod.api.copyText === 'function') {
                    return Promise.resolve(rt.mod.api.copyText(value))
                        .then(result => result !== false ? true : copyWithWebClipboard())
                        .catch(copyWithWebClipboard);
                }
            } catch (_) {
                return copyWithWebClipboard();
            }
            return copyWithWebClipboard();
        }

        function showStatusToastCopyFeedback(textEl: any, copyRevision: number) {
            if (textEl._copyFeedbackTimer) clearTimeout(textEl._copyFeedbackTimer);
            textEl.classList.remove('status-toast-copy-success');
            void textEl.offsetWidth;
            textEl.classList.add('status-toast-copy-success');
            const feedbackTimer = setTimeout(() => {
                if (textEl._copyFeedbackTimer !== feedbackTimer) return;
                if (statusToast._copyRevision === copyRevision) {
                    textEl.classList.remove('status-toast-copy-success');
                }
                textEl._copyFeedbackTimer = null;
            }, 450);
            textEl._copyFeedbackTimer = feedbackTimer;
        }

        function hideNow() {
            statusToast._copyRevision = (Number(statusToast._copyRevision) || 0) + 1;
            if (rt.S._statusToastShowTimer) { clearTimeout(rt.S._statusToastShowTimer); rt.S._statusToastShowTimer = null; }
            if (rt.S.statusToastTimeout) { clearTimeout(rt.S.statusToastTimeout); rt.S.statusToastTimeout = null; }
            if (rt.S._statusToastCleanupTimer) { clearTimeout(rt.S._statusToastCleanupTimer); rt.S._statusToastCleanupTimer = null; }
            if (statusToast._toastEnter) { statusToast.removeEventListener('mouseenter', statusToast._toastEnter); statusToast._toastEnter = null; }
            if (statusToast._toastLeave) { statusToast.removeEventListener('mouseleave', statusToast._toastLeave); statusToast._toastLeave = null; }
            if (statusToast._toastFocusIn) { statusToast.removeEventListener('focusin', statusToast._toastFocusIn); statusToast._toastFocusIn = null; }
            if (statusToast._toastFocusOut) { statusToast.removeEventListener('focusout', statusToast._toastFocusOut); statusToast._toastFocusOut = null; }
            statusToast.classList.remove('show');
            statusToast.classList.add('hide');
            const _copyText = statusToast.querySelector('#status-toast-text');
            if (_copyText) { _copyText.classList.remove('status-toast-copy-success'); _copyText.tabIndex = -1; _copyText.setAttribute('aria-hidden', 'true'); if (document.activeElement === _copyText) _copyText.blur(); }
            const _cb3 = statusToast.querySelector('#status-toast-close');
            if (_cb3) { _cb3.disabled = true; _cb3.tabIndex = -1; _cb3.setAttribute('aria-hidden','true'); }
            rt.S._statusToastCleanupTimer = setTimeout(() => { const t = statusToast.querySelector('#status-toast-text'); if (t) t.textContent = ''; Array.from(statusToast.childNodes as NodeListOf<ChildNode>).forEach((n: ChildNode) => { if (n.nodeType === 3) n.textContent = ''; }); rt.S._statusToastPriority = 0; rt.S._statusToastCleanupTimer = null; if (rt.mod.api && rt.mod.api.setMouseThrough && !document.getElementById('prominent-notice-overlay')) rt.mod.api.setMouseThrough(true); }, 400);
        }

        if (!message || message.trim() === '') {
            statusToast._copyRevision = (Number(statusToast._copyRevision) || 0) + 1;
            if (rt.S._statusToastShowTimer) { clearTimeout(rt.S._statusToastShowTimer); rt.S._statusToastShowTimer = null; }
            if (rt.S.statusToastTimeout) { clearTimeout(rt.S.statusToastTimeout); rt.S.statusToastTimeout = null; }
            if (rt.S._statusToastCleanupTimer) { clearTimeout(rt.S._statusToastCleanupTimer); rt.S._statusToastCleanupTimer = null; }
            if (statusToast._toastEnter) { statusToast.removeEventListener('mouseenter', statusToast._toastEnter); statusToast._toastEnter = null; }
            if (statusToast._toastLeave) { statusToast.removeEventListener('mouseleave', statusToast._toastLeave); statusToast._toastLeave = null; }
            if (statusToast._toastFocusIn) { statusToast.removeEventListener('focusin', statusToast._toastFocusIn); statusToast._toastFocusIn = null; }
            if (statusToast._toastFocusOut) { statusToast.removeEventListener('focusout', statusToast._toastFocusOut); statusToast._toastFocusOut = null; }
            const _cb2 = statusToast.querySelector('#status-toast-close');
            if (_cb2) { _cb2.disabled = true; _cb2.tabIndex = -1; _cb2.setAttribute('aria-hidden','true'); if (document.activeElement === _cb2) _cb2.blur(); }
            const _copyText2 = statusToast.querySelector('#status-toast-text');
            if (_copyText2) { _copyText2.classList.remove('status-toast-copy-success'); _copyText2.tabIndex = -1; _copyText2.setAttribute('aria-hidden', 'true'); if (document.activeElement === _copyText2) _copyText2.blur(); }
            statusToast.classList.remove('show');
            statusToast.classList.add('hide');
            rt.S._statusToastCleanupTimer = setTimeout(() => { const t = statusToast.querySelector('#status-toast-text'); if (t) t.textContent = ''; Array.from(statusToast.childNodes as NodeListOf<ChildNode>).forEach((n: ChildNode) => { if (n.nodeType === 3) n.textContent = ''; }); rt.S._statusToastCleanupTimer = null; if (rt.mod.api && rt.mod.api.setMouseThrough && !document.getElementById('prominent-notice-overlay')) rt.mod.api.setMouseThrough(true); }, 400);
            rt.S._statusToastRemaining = null; rt.S._statusToastStart = null;
            rt.S._statusToastPriority = 0;
            return;
        }

        if (priority < rt.S._statusToastPriority) {
            console.log('[StatusToast] Ignored lower priority message:', priority, '<', rt.S._statusToastPriority);
            return;
        }

        console.log(window.t!('console.statusToastShow'), message, window.t!('console.statusToastDuration'), duration);

        let textEl = statusToast.querySelector('#status-toast-text');
        if (!textEl) { textEl = document.createElement('span'); textEl.id = 'status-toast-text'; statusToast.appendChild(textEl); }
        let closeBtn = statusToast.querySelector('#status-toast-close');
        if (!closeBtn) {
            closeBtn = document.createElement('button');
            closeBtn.id = 'status-toast-close';
            closeBtn.type = 'button';
            closeBtn.setAttribute('aria-label', 'close');
            statusToast.appendChild(closeBtn);
        }
        // 关闭叉走图标登记表（x）；登记表没加载时钮里是空的，样式表里也没有兜底的叉
        if (window.NekoIcons && typeof window.NekoIcons.create === 'function' && !closeBtn.querySelector('svg')) {
            closeBtn.appendChild(window.NekoIcons.create('x'));
        }
        if (rt.S._statusToastCleanupTimer) {
            clearTimeout(rt.S._statusToastCleanupTimer);
            rt.S._statusToastCleanupTimer = null;
        }
        Array.from(statusToast.childNodes as NodeListOf<ChildNode>).forEach((n: ChildNode) => { if (n !== textEl && n !== closeBtn && n.nodeType === 3) n.textContent = ''; });
        const copyRevision = (Number(statusToast._copyRevision) || 0) + 1;
        statusToast._copyRevision = copyRevision;
        textEl.classList.remove('status-toast-copy-success');
        textEl.textContent = message;
        textEl.title = typeof window.t === 'function'
            ? (window.t as any)('chat.copyToClipboard', { defaultValue: 'Copy to clipboard' })
            : 'Copy to clipboard';
        textEl.setAttribute('role', 'button');
        textEl.setAttribute('aria-hidden', 'false');
        textEl.tabIndex = 0;
        const copyCurrentMessage = (e: Event) => {
            e.stopPropagation();
            copyStatusToastText(message).then((copied) => {
                if (copied && statusToast._copyRevision === copyRevision) {
                    showStatusToastCopyFeedback(textEl, copyRevision);
                }
            });
        };
        textEl.onclick = (e: MouseEvent) => {
            copyCurrentMessage(e);
            if (document.activeElement === textEl) textEl.blur();
            if (statusToast._toastFocusOut) statusToast._toastFocusOut();
        };
        textEl.onkeydown = (e: KeyboardEvent) => {
            if (e.key !== 'Enter' && e.key !== ' ') return;
            e.preventDefault();
            copyCurrentMessage(e);
        };
        closeBtn.disabled = false; closeBtn.tabIndex = 0; closeBtn.removeAttribute('aria-hidden');
        closeBtn.onclick = (e: MouseEvent) => { e.stopPropagation(); hideNow(); };
        if (rt.mod.api && rt.mod.api.setMouseThrough) rt.mod.api.setMouseThrough(false);
        rt.S._statusToastPriority = priority;
        statusToast.style.display = 'block';
        statusToast.style.visibility = 'visible';
        statusToast.classList.remove('hide');
        rt.S._statusToastShowTimer = setTimeout(() => {
            statusToast.classList.add('show');
            rt.S._statusToastShowTimer = null;
            console.log(window.t!('console.statusToastClassAdded'), statusToast, window.t!('console.statusToastClassList'), statusToast.classList);
        }, 10);
        if (statusToast._toastEnter) statusToast.removeEventListener('mouseenter', statusToast._toastEnter);
        if (statusToast._toastLeave) statusToast.removeEventListener('mouseleave', statusToast._toastLeave);
        if (statusToast._toastFocusIn) statusToast.removeEventListener('focusin', statusToast._toastFocusIn);
        if (statusToast._toastFocusOut) statusToast.removeEventListener('focusout', statusToast._toastFocusOut);
        statusToast._toastEnter = () => {
            if (!rt.S.statusToastTimeout) return;
            clearTimeout(rt.S.statusToastTimeout); rt.S.statusToastTimeout = null;
            const elapsed = Date.now() - (rt.S._statusToastStart || Date.now());
            const base = rt.S._statusToastRemaining != null ? rt.S._statusToastRemaining : duration;
            rt.S._statusToastRemaining = Math.max(0, base - elapsed);
        };
        statusToast._toastLeave = () => {
            if (rt.S.statusToastTimeout || statusToast.classList.contains('hide')) return;
            if (!statusToast.matches(':hover, :focus-within')) scheduleHide(rt.S._statusToastRemaining != null ? rt.S._statusToastRemaining : duration);
        };
        statusToast._toastFocusIn = () => {
            if (!rt.S.statusToastTimeout) return;
            clearTimeout(rt.S.statusToastTimeout); rt.S.statusToastTimeout = null;
            const elapsed = Date.now() - (rt.S._statusToastStart || Date.now());
            const base = rt.S._statusToastRemaining != null ? rt.S._statusToastRemaining : duration;
            rt.S._statusToastRemaining = Math.max(0, base - elapsed);
        };
        statusToast._toastFocusOut = () => {
            if (rt.S.statusToastTimeout || statusToast.classList.contains('hide')) return;
            if (!statusToast.matches(':hover, :focus-within')) scheduleHide(rt.S._statusToastRemaining != null ? rt.S._statusToastRemaining : duration);
        };
        statusToast.addEventListener('mouseenter', statusToast._toastEnter);
        statusToast.addEventListener('mouseleave', statusToast._toastLeave);
        statusToast.addEventListener('focusin', statusToast._toastFocusIn);
        statusToast.addEventListener('focusout', statusToast._toastFocusOut);
        if (statusToast.matches(':hover, :focus-within')) {
            rt.S._statusToastRemaining = duration;
            rt.S._statusToastStart = Date.now();
        } else scheduleHide(duration);

        if (statusElement) {
            statusElement.textContent = message || '';
        }
    }

    // Marks the page's own DOM toast, so callers that verify a notice by reading
    // #status-toast-text can tell it apart from a replacement that renders
    // elsewhere (the desktop shell forwards window.showStatusToast over IPC to
    // a separate toast window).
    try {
        Object.defineProperty(rt.showStatusToast, '__nekoDomStatusToast', { value: true });
    } catch (_) {}
    rt.mod.showStatusToast = rt.showStatusToast;
    window.showStatusToast = rt.showStatusToast;

    // ================================================================
    //  2. Voice toasts & prominent notice  (app.js lines 3674-3999)
    // ================================================================

    function normalizeVoiceToastMessage(message: any) {
        var fallbackKey = 'app.voiceSystemPreparing';
        var defaultFallback = '语音系统准备中...';

        function usableText(value: any) {
            if (typeof value !== 'string') return '';
            var text = value.trim();
            if (!text || text === '[object Module]' || text === '[object Object]') return '';
            return value;
        }
        var fallback = defaultFallback;
        if (typeof window.t === 'function') {
            var translatedFallback = usableText((window.t as any)(fallbackKey, defaultFallback));
            if (translatedFallback && translatedFallback.trim() !== fallbackKey) {
                fallback = translatedFallback;
            }
        }

        var directText = usableText(message);
        if (directText) return directText;

        if (message && typeof message === 'object') {
            if (typeof window.translateStatusMessage === 'function') {
                var translated = usableText(window.translateStatusMessage(message));
                if (translated) return translated;
            }
            var nestedText = usableText(message.message);
            if (nestedText) return nestedText;
            var codeText = usableText(message.code);
            if (codeText) return codeText;
            console.warn('[VoiceToast] Non-string message ignored:', message);
        } else if (message !== undefined && message !== null) {
            console.warn('[VoiceToast] Unusable message ignored:', message);
        }

        return fallback;
    }

    // --- showVoicePreparingToast ---
    rt.showVoicePreparingToast = function showVoicePreparingToast(message) {
        // 检查是否已存在提示框，避免重复创建
        let toast = document.getElementById('voice-preparing-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'voice-preparing-toast';
            document.body.appendChild(toast);
        }

        // 确保样式始终一致（每次更新时都重新设置）
        toast.style.cssText = `
            position: fixed;
            bottom: 18%;
            left: 50%;
            transform: translateX(-50%);
            background-image: url('/static/icons/reminder_blue.png');
            background-size: 100% 100%;
            background-position: center;
            background-repeat: no-repeat;
            background-color: transparent;
            color: white;
            padding: 20px 32px;
            border-radius: 16px;
            font-size: 16px;
            font-weight: 600;
            z-index: 10000;
            display: flex;
            align-items: center;
            gap: 12px;
            animation: voiceToastFadeIn 0.3s ease;
            pointer-events: none;
            width: 320px;
            box-sizing: border-box;
            justify-content: center;
        `;

        // 添加动画样式（只添加一次）
        if (!document.querySelector('style[data-voice-toast-animation]')) {
            const style = document.createElement('style');
            style.setAttribute('data-voice-toast-animation', 'true');
            style.textContent = `
                @keyframes voiceToastFadeIn {
                    from {
                        opacity: 0;
                        transform: translateX(-50%) scale(0.8);
                    }
                    to {
                        opacity: 1;
                        transform: translateX(-50%) scale(1);
                    }
                }
                @keyframes voiceToastPulse {
                    0%, 100% {
                        transform: scale(1);
                    }
                    50% {
                        transform: scale(1.1);
                    }
                }
            `;
            document.head.appendChild(style);
        }

        // 更新消息内容（使用 DOM API 避免 innerHTML 注入风险）
        toast.innerHTML = '';
        var spinner = document.createElement('div');
        spinner.style.cssText = 'width:20px;height:20px;border:3px solid rgba(255,255,255,0.3);border-top-color:white;border-radius:50%;animation:spin 1s linear infinite;';
        var msgSpan = document.createElement('span');
        msgSpan.textContent = normalizeVoiceToastMessage(message);
        toast.appendChild(spinner);
        toast.appendChild(msgSpan);

        // 添加旋转动画
        const spinStyle = document.createElement('style');
        spinStyle.textContent = `
            @keyframes spin {
                to { transform: rotate(360deg); }
            }
        `;
        if (!document.querySelector('style[data-spin-animation]')) {
            spinStyle.setAttribute('data-spin-animation', 'true');
            document.head.appendChild(spinStyle);
        }

        // 之前一次隐藏的淡出还没走完：取消它，别把刚显示的提示又藏掉。
        if (rt._voicePreparingHideTimer) {
            clearTimeout(rt._voicePreparingHideTimer);
            rt._voicePreparingHideTimer = null;
        }
        toast.style.animation = '';
        toast.style.display = 'flex';
    }

    rt.mod.showVoicePreparingToast = rt.showVoicePreparingToast;

    // --- hideVoicePreparingToast ---
    rt.hideVoicePreparingToast = function hideVoicePreparingToast(options) {
        // 本地语音识别模型还在准备（ASR_INDEPENDENT_PREPARING 之后、PREPARED 之前）：
        // 只有语音会话成功启动时那两处隐藏传 keepLocalAsrNotice，收起自己的
        // 「准备中」但留下这条等待原因。其余调用（出错、拖拽拆除、会话结束……）
        // 一律连同这条提示一起收起，不会让转圈留在已经结束的会话上。
        if (options && options.keepLocalAsrNotice && rt.S && rt.S.localAsrPreparingMessage) {
            rt.showVoicePreparingToast(rt.S.localAsrPreparingMessage);
            return;
        }
        if (rt.S) rt.S.localAsrPreparingMessage = null;
        const toast = document.getElementById('voice-preparing-toast');
        if (toast) {
            toast.style.animation = 'voiceToastFadeIn 0.3s ease reverse';
            if (rt._voicePreparingHideTimer) clearTimeout(rt._voicePreparingHideTimer);
            rt._voicePreparingHideTimer = setTimeout(() => {
                rt._voicePreparingHideTimer = null;
                toast.style.display = 'none';
            }, 300);
        }
    }

    rt.mod.hideVoicePreparingToast = rt.hideVoicePreparingToast;

    // --- Prominent notice (modal queue) ---
    const _prominentNoticeQueue: Array<{ notice: any; resolve: () => void; dedupeKey: string }> = [];
    let _prominentNoticeActive = false;
    let _prominentNoticeActiveKey = '';

    function _prominentNoticeDedupeKey(notice: any) {
        if (!notice || typeof notice !== 'object') return '';
        const visibleFields = [
            notice.kind,
            notice.code,
            notice.version,
            notice.title,
            notice.message,
            notice.message_en,
        ].map(value => String(value || ''));
        return visibleFields.some(Boolean) ? JSON.stringify(visibleFields) : '';
    }

    function _prominentNoticeText(key: string, fallback: string) {
        try {
            if (typeof window.safeT === 'function') {
                const translated = window.safeT(key, fallback);
                if (typeof translated === 'string' && translated && translated !== key) {
                    return translated;
                }
            }
            if (typeof window.t === 'function') {
                const translated = (window.t as any)(key, { defaultValue: fallback });
                if (typeof translated === 'string' && translated && translated !== key) {
                    return translated;
                }
            }
        } catch (_) { }
        return fallback;
    }

    function _escapeProminentNoticeHtml(value: any) {
        return String(value || '')
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#39;');
    }

    function _stripProminentMarkdown(value: any) {
        return String(value || '')
            .replace(/^#{1,6}\s+/, '')
            .replace(/\*\*(.*?)\*\*/g, '$1')
            .replace(/(?<!\*)\*(?!\*)(.*?)(?<!\*)\*(?!\*)/g, '$1')
            .trim();
    }

    function _renderChangelogNoticeContent(container: any, notice: any, displayText: any) {
        const lines = String(displayText || '')
            .split(/\r?\n/)
            .map(line => line.trim())
            .filter(Boolean);
        const firstLine = lines[0] || '';
        const firstLineIsItem = /^[-•]\s+/.test(firstLine);
        const headingText = firstLineIsItem ? '' : _stripProminentMarkdown(firstLine);
        const versionMatch = headingText.match(/^v?([0-9]+(?:\.[0-9]+)*)(?:\s+(.+))?$/i);
        const version = notice.version || (versionMatch ? versionMatch[1] : '');
        const title = notice.title || (versionMatch ? versionMatch[2] : '') || headingText || _prominentNoticeText('notice.changelog.title', '更新内容');
        const firstLineIsHeading = !!firstLine
            && !firstLineIsItem
            && (!!versionMatch || (!notice.title && !!headingText));
        const itemLines = lines
            .slice(firstLineIsHeading ? 1 : 0)
            .filter(line => /^[-•]\s+/.test(line));

        const itemsHtml = itemLines.map(line => {
            const content = line.replace(/^[-•]\s+/, '').trim();
            const match = content.match(/^\*\*(.+?)\*\*\s*[:：]\s*(.+)$/);
            const itemTitle = match ? match[1] : '';
            const itemBody = match ? match[2] : _stripProminentMarkdown(content);
            return [
                '<li class="prominent-notice-changelog-item">',
                '<span class="prominent-notice-changelog-dot" aria-hidden="true"></span>',
                '<span class="prominent-notice-changelog-copy">',
                itemTitle ? '<strong>' + _escapeProminentNoticeHtml(itemTitle) + '</strong>' : '',
                '<span>', _escapeProminentNoticeHtml(itemBody), '</span>',
                '</span>',
                '</li>',
            ].join('');
        }).join('');

        container.innerHTML = [
            '<div class="prominent-notice-changelog-head">',
            version ? '<span class="prominent-notice-changelog-version">v' + _escapeProminentNoticeHtml(version) + '</span>' : '',
            '<h2>', _escapeProminentNoticeHtml(title), '</h2>',
            '</div>',
            '<ul class="prominent-notice-changelog-list">',
            itemsHtml || '<li class="prominent-notice-changelog-item"><span class="prominent-notice-changelog-copy"><span>' + _escapeProminentNoticeHtml(_stripProminentMarkdown(displayText)) + '</span></span></li>',
            '</ul>',
        ].join('');
    }

    function _drainProminentNoticeQueue() {
        if (_prominentNoticeActive || _prominentNoticeQueue.length === 0) return;
        const { notice, resolve, dedupeKey } = _prominentNoticeQueue.shift()!;
        _prominentNoticeActive = true;
        _prominentNoticeActiveKey = dedupeKey;
        _renderProminentNotice(notice, () => {
            resolve();
            _prominentNoticeActive = false;
            _prominentNoticeActiveKey = '';
            _drainProminentNoticeQueue();
        });
    }

    function _renderProminentNotice(notice: any, onDismiss: () => void) {
        const fallbackText = (notice && (notice.message || notice.message_en)) || '';
        const displayText = (notice && notice.code && typeof safeT === 'function')
            ? safeT(notice.code, fallbackText)
            : fallbackText;
        const isChangelogNotice = notice && notice.kind === 'changelog';

        // Electron 桌面宠物模式下 body 为 pointer-events:none，
        // 导致 preload 轮询器的 elementFromPoint 无法检测到 overlay，
        // 窗口穿透不会解除，按钮点不了。显示期间临时恢复 body pointer-events。
        const bodyPE = document.body.style.pointerEvents;
        const needRestoreBodyPE = getComputedStyle(document.body).pointerEvents === 'none';
        if (needRestoreBodyPE) {
            document.body.style.pointerEvents = 'auto';
        }

        const overlay = document.createElement('div');
        overlay.id = 'prominent-notice-overlay';
        overlay.style.cssText = `
            position: fixed; inset: 0;
            background: rgba(0,0,0,0.55);
            z-index: 2147483647;
            display: flex; align-items: center; justify-content: center;
            pointer-events: auto;
            animation: pnOverlayIn 0.25s ease;
        `;

        const box = document.createElement('div');
        box.setAttribute('role', 'dialog');
        box.setAttribute('aria-modal', 'true');
        box.setAttribute('aria-label', displayText || 'Notice');
        box.tabIndex = -1;
        box.className = isChangelogNotice
            ? 'prominent-notice-box prominent-notice-box-changelog'
            : 'prominent-notice-box';
        box.style.cssText = isChangelogNotice
            ? `
                position: relative;
                background: linear-gradient(180deg, #fffafd 0%, #f1f8ff 100%);
                color: #334155;
                border: 1px solid rgba(255,255,255,0.92);
                border-radius: 26px;
                padding: 28px 30px 24px;
                width: min(640px, calc(100vw - 44px));
                max-height: min(82vh, 720px);
                box-sizing: border-box;
                box-shadow: 0 24px 70px rgba(92,132,184,0.28), inset 0 1px 0 rgba(255,255,255,0.95);
                text-align: left;
                pointer-events: auto;
                display: flex;
                flex-direction: column;
                align-items: stretch;
                animation: pnBoxIn 0.3s ease;
            `
            : `
                position: relative;
                background: #1e293b;
                color: #f1f5f9;
                border: 1px solid rgba(255,255,255,0.12);
                border-radius: 16px;
                padding: 32px 28px 24px;
                width: 370px; max-width: 88vw;
                max-height: min(82vh, 720px);
                box-sizing: border-box;
                box-shadow: 0 12px 40px rgba(0,0,0,0.5);
                text-align: center;
                pointer-events: auto;
                display: flex;
                flex-direction: column;
                align-items: center;
                animation: pnBoxIn 0.3s ease;
            `;

        const btn = document.createElement('button');
        const _hasMore = _prominentNoticeQueue.length > 0;
        btn.textContent = _hasMore
            ? _prominentNoticeText('common.next', '下一个')
            : _prominentNoticeText('common.confirm', '确认');
        btn.style.cssText = isChangelogNotice
            ? `
                align-self: center;
                min-width: 150px;
                background: linear-gradient(180deg, #8dccff 0%, #65aef4 100%);
                color: #fff;
                border: none;
                border-radius: 999px;
                padding: 12px 42px;
                font-size: 15px;
                font-weight: 700;
                cursor: pointer;
                pointer-events: auto;
                transition: transform 0.15s ease, filter 0.15s ease;
                box-shadow: 0 14px 30px rgba(101,174,244,0.34), inset 0 3px 6px rgba(255,255,255,0.36);
                flex-shrink: 0;
            `
            : `
                background: #3b82f6; color: #fff; border: none;
                border-radius: 10px; padding: 10px 48px;
                font-size: 15px; font-weight: 600; cursor: pointer;
                pointer-events: auto;
                transition: background 0.15s;
                flex-shrink: 0;
            `;

        // 标题前的记号是产品自己的形象（带「!」的小猫脸），不换成通用的警告图标
        const icon = document.createElement('img');
        if (!isChangelogNotice) {
            icon.src = '/static/icons/exclamation.png';
            icon.alt = '';
            icon.style.cssText = 'width:36px;height:36px;margin-bottom:14px;flex-shrink:0;';
        }

        const textDiv = document.createElement('div');
        textDiv.className = isChangelogNotice
            ? 'prominent-notice-body prominent-notice-body-changelog'
            : 'prominent-notice-body';
        textDiv.style.cssText = [
            isChangelogNotice ? 'font-size:14px' : 'font-size:16px',
            isChangelogNotice ? 'font-weight:500' : 'font-weight:600',
            isChangelogNotice ? 'line-height:1.55' : 'line-height:1.7',
            isChangelogNotice ? 'margin-bottom:20px' : 'margin-bottom:22px',
            'text-align:left',
            'width:100%',
            'min-height:0',
            'flex:1 1 auto',
            isChangelogNotice ? 'max-height:min(56vh,460px)' : 'max-height:min(54vh,420px)',
            'overflow-y:auto',
            'overflow-x:hidden',
            'overflow-wrap:anywhere',
            'scrollbar-gutter:stable',
            'scrollbar-width:thin',
            'scrollbar-color:rgba(148,163,184,0.62) rgba(15,23,42,0.18)',
            'padding-right:8px',
            'overscroll-behavior:contain',
            'box-sizing:border-box',
        ].join(';');
        if (isChangelogNotice) {
            _renderChangelogNoticeContent(textDiv, notice, displayText);
        } else if (typeof window.renderMiniMarkdown === 'function') {
            textDiv.innerHTML = window.renderMiniMarkdown(displayText);
        } else {
            textDiv.textContent = displayText;
        }

        if (!isChangelogNotice) {
            box.appendChild(icon);
        }
        box.appendChild(textDiv);
        box.appendChild(btn);
        overlay.appendChild(box);
        const prevActive = document.activeElement instanceof HTMLElement ? document.activeElement : null;
        let dismissed = false;
        document.body.appendChild(overlay);
        if (!dismissed) {
            btn.focus();
        }

        if (!document.querySelector('style[data-prominent-notice-animation]')) {
            const s = document.createElement('style');
            s.setAttribute('data-prominent-notice-animation', 'true');
            s.textContent = `
                @keyframes pnOverlayIn { from{opacity:0} to{opacity:1} }
                @keyframes pnBoxIn    { from{opacity:0;transform:scale(0.85)} to{opacity:1;transform:scale(1)} }
                @keyframes pnOverlayOut { from{opacity:1} to{opacity:0} }
                .prominent-notice-body::-webkit-scrollbar {
                    width: 8px;
                }
                .prominent-notice-body::-webkit-scrollbar-track {
                    background: transparent;
                }
                .prominent-notice-body::-webkit-scrollbar-thumb {
                    background: rgba(148, 163, 184, 0.42);
                    border-radius: 999px;
                    border: 2px solid transparent;
                    background-clip: padding-box;
                }
                .prominent-notice-body::-webkit-scrollbar-thumb:hover {
                    background: rgba(148, 163, 184, 0.62);
                    border: 2px solid transparent;
                    background-clip: padding-box;
                }
                .prominent-notice-box-changelog .prominent-notice-body::-webkit-scrollbar-thumb {
                    background: rgba(126, 166, 211, 0.36);
                }
                .prominent-notice-box-changelog .prominent-notice-body::-webkit-scrollbar-thumb:hover {
                    background: rgba(126, 166, 211, 0.58);
                }
                .prominent-notice-changelog-head {
                    display: flex;
                    align-items: center;
                    justify-content: center;
                    gap: 12px;
                    margin: 0 0 18px;
                    text-align: center;
                }
                .prominent-notice-changelog-version {
                    display: inline-flex;
                    align-items: center;
                    justify-content: center;
                    min-width: 64px;
                    height: 32px;
                    padding: 0 12px;
                    border-radius: 999px;
                    background: rgba(107, 176, 242, 0.14);
                    color: #4f91d6;
                    font-size: 14px;
                    font-weight: 800;
                    box-shadow: inset 0 0 0 1px rgba(107,176,242,0.18);
                }
                .prominent-notice-changelog-head h2 {
                    margin: 0;
                    color: #334155;
                    font-size: 24px;
                    line-height: 1.25;
                    font-weight: 800;
                    letter-spacing: 0;
                }
                .prominent-notice-changelog-list {
                    display: grid;
                    grid-template-columns: 1fr;
                    gap: 10px;
                    margin: 0;
                    padding: 0;
                    list-style: none;
                }
                .prominent-notice-changelog-item {
                    display: grid;
                    grid-template-columns: 10px 1fr;
                    gap: 12px;
                    align-items: start;
                    margin: 0 !important;
                    padding: 12px 14px;
                    list-style: none !important;
                    border-radius: 14px;
                    background: rgba(255,255,255,0.62);
                    box-shadow: inset 0 0 0 1px rgba(148,163,184,0.13);
                    text-align: left !important;
                }
                .prominent-notice-changelog-dot {
                    width: 8px;
                    height: 8px;
                    margin-top: 7px;
                    border-radius: 999px;
                    background: #8dccff;
                    box-shadow: 0 0 0 4px rgba(141,204,255,0.18);
                }
                .prominent-notice-changelog-copy {
                    display: flex;
                    flex-direction: column;
                    gap: 3px;
                    min-width: 0;
                }
                .prominent-notice-changelog-copy strong {
                    color: #475569;
                    font-size: 15px;
                    line-height: 1.35;
                    font-weight: 800;
                }
                .prominent-notice-changelog-copy span {
                    color: #64748b;
                    font-size: 13px;
                    line-height: 1.55;
                    font-weight: 600;
                }
                .prominent-notice-box-changelog button:hover,
                .prominent-notice-box-changelog button:focus-visible {
                    transform: translateY(-2px);
                    filter: brightness(1.03);
                    outline: none;
                }
                .prominent-notice-box-changelog button:active {
                    transform: translateY(0) scale(0.98);
                }
                @media (max-width: 560px) {
                    .prominent-notice-changelog-head {
                        flex-direction: column;
                        gap: 8px;
                    }
                    .prominent-notice-changelog-head h2 {
                        font-size: 20px;
                    }
                    .prominent-notice-changelog-item {
                        padding: 11px 12px;
                    }
                }
            `;
            document.head.appendChild(s);
        }

        const dismiss = () => {
            if (dismissed) return;
            dismissed = true;
            btn.removeEventListener('click', dismiss);
            overlay.style.animation = 'pnOverlayOut 0.2s ease forwards';
            setTimeout(() => {
                overlay.remove();
                // 恢复 body pointer-events
                if (needRestoreBodyPE) {
                    document.body.style.pointerEvents = bodyPE;
                }
                if (prevActive && document.contains(prevActive)) {
                    prevActive.focus();
                }
                onDismiss();
            }, 200);
        };
        btn.addEventListener('click', dismiss);
    }

    function showProminentNotice(noticeOrMessage: any) {
        let notice: any;
        if (typeof noticeOrMessage === 'string') {
            notice = { message: noticeOrMessage };
        } else if (noticeOrMessage && typeof noticeOrMessage === 'object') {
            notice = noticeOrMessage;
        } else {
            notice = { message: String(noticeOrMessage ?? '') };
        }
        return new Promise<void>((resolve) => {
            const dedupeKey = _prominentNoticeDedupeKey(notice);
            const duplicatePending = dedupeKey && _prominentNoticeQueue.some(
                item => item.dedupeKey === dedupeKey
            );
            if (dedupeKey && (_prominentNoticeActiveKey === dedupeKey || duplicatePending)) {
                resolve();
                return;
            }
            _prominentNoticeQueue.push({ notice, resolve, dedupeKey });
            _drainProminentNoticeQueue();
        });
    }

    rt.mod.showProminentNotice = showProminentNotice;
    window.showProminentNotice = showProminentNotice;

    // --- showSurveyModal ---
    // 版本问卷弹窗：在 changelog 确认后对老玩家弹出。题目来自后端 /api/survey
    // （已本地化），支持单选 / 多选 / 填空。返回 Promise，resolve 为
    //   { action: 'submit', answers: {qid: value|[values]|text} }  或
    //   { action: 'skip',   answers: {} }
    // 调用方据此 POST /api/survey/submit 并记 localStorage（不再重复弹）。
    function _surveyText(key: string, fallback: string) {
        try {
            if (typeof window.t === 'function') {
                const v = window.t(key);
                if (typeof v === 'string' && v && v !== key) return v;
            }
        } catch (_) { }
        return fallback;
    }

    function showSurveyModal(survey: any) {
        survey = survey || {};
        const questions = Array.isArray(survey.questions) ? survey.questions : [];

        return new Promise((resolve) => {
            const bodyPE = document.body.style.pointerEvents;
            const needRestoreBodyPE = getComputedStyle(document.body).pointerEvents === 'none';
            if (needRestoreBodyPE) document.body.style.pointerEvents = 'auto';

            const overlay = document.createElement('div');
            overlay.id = 'survey-modal-overlay';
            overlay.className = 'modal-overlay';
            overlay.style.cssText = `
                position: fixed; inset: 0;
                z-index: 2147483647;
                display: flex; align-items: center; justify-content: center;
                pointer-events: auto;
            `;

            const box = document.createElement('div');
            box.setAttribute('role', 'dialog');
            box.setAttribute('aria-modal', 'true');
            box.setAttribute('aria-label', survey.title || 'Survey');
            box.tabIndex = -1;
            box.className = 'survey-modal-box nk nk-surface-enter nk-shell-enter';

            // 标题（钉在顶部，不随正文滚动）
            const head = document.createElement('div');
            head.className = 'survey-modal-head nk-streak-enter';
            const titleStar = document.createElement('span');
            titleStar.className = 'nk-star nk-star--mark nk-star--idle';
            titleStar.setAttribute('aria-hidden', 'true');
            const h2 = document.createElement('h2');
            h2.className = 'survey-modal-title';
            h2.textContent = survey.title || _surveyText('survey.title', '问卷调查');
            head.appendChild(titleStar);
            head.appendChild(h2);

            // 题目滚动区
            const form = document.createElement('form');
            form.className = 'survey-modal-form nk-scroll-settle';

            // 引导语/公告正文放进滚动区而不是 head：纯公告（questions 为空）时正文
            // 可能很长，留在 flex-shrink:0 的 head 里会在窄/矮窗口把页脚按钮挤出
            // 视口，用户既不能提交也不能跳过。放这里则正文自己滚，按钮始终可见。
            if (survey.intro) {
                const intro = document.createElement('p');
                intro.className = 'survey-modal-intro';
                intro.textContent = survey.intro;
                form.appendChild(intro);
            }

            // 每题状态记录：{ q, getValue, showError }
            const fields: any[] = [];
            // 联动 placeholder 用：单选题 id -> 其 input 列表 / 待联动的填空题
            const optionInputsById: Record<string, any[]> = {};
            const linkedPlaceholders: any[] = [];

            questions.forEach((q: any) => {
                if (!q || typeof q !== 'object' || !q.id) return;
                const type = (q.type === 'multi' || q.type === 'text') ? q.type : 'single';
                const qid = String(q.id);

                const wrap = document.createElement('div');
                wrap.className = 'survey-q';

                const label = document.createElement('div');
                label.className = 'survey-q-label';
                if (q.required) {
                    const reqMark = document.createElement('span');
                    reqMark.className = 'survey-q-required';
                    reqMark.textContent = '*';
                    reqMark.setAttribute('aria-hidden', 'true');
                    label.appendChild(reqMark);
                }
                const labelText = document.createElement('span');
                labelText.textContent = q.label || '';
                label.appendChild(labelText);
                wrap.appendChild(label);

                const err = document.createElement('div');
                err.className = 'survey-q-err';
                err.setAttribute('role', 'alert');
                err.textContent = _surveyText('survey.requiredHint', '这道题需要先回答哦');

                let getValue;
                let clearInputError = null;
                let markInputError = null;

                if (type === 'text') {
                    const ta = document.createElement('textarea');
                    ta.rows = 4;
                    ta.placeholder = q.placeholder || '';
                    const maxLen = (typeof q.max_length === 'number' && q.max_length > 0) ? q.max_length : 500;
                    ta.maxLength = maxLen;
                    ta.className = 'nk-textarea survey-input';
                    ta.addEventListener('input', () => {
                        ta.classList.remove('is-error');
                        err.classList.remove('is-visible');
                    });
                    wrap.appendChild(ta);
                    getValue = () => ta.value.trim();
                    markInputError = () => ta.classList.add('is-error');
                    clearInputError = () => ta.classList.remove('is-error');
                    // 声明式联动：placeholder 跟着指定单选题的选择走，引导用户写具体方向
                    if (q.placeholder_from && q.placeholder_template) {
                        linkedPlaceholders.push({
                            ta,
                            fromId: String(q.placeholder_from),
                            template: String(q.placeholder_template),
                            fallback: q.placeholder || '',
                        });
                    }
                } else {
                    // single / multi —— 选项组
                    const optionsBox = document.createElement('div');
                    optionsBox.className = 'survey-opt-list';
                    const opts = Array.isArray(q.options) ? q.options : [];
                    const inputs: any[] = [];
                    opts.forEach((opt: any) => {
                        if (!opt || typeof opt !== 'object') return;
                        const optRow = document.createElement('label');
                        optRow.className = 'survey-opt';

                        const input: any = document.createElement('input');
                        input.type = (type === 'multi') ? 'checkbox' : 'radio';
                        input.name = 'survey_' + qid;
                        input.value = String(opt.value != null ? opt.value : '');
                        input._label = opt.label != null ? String(opt.label) : input.value;

                        const mark = document.createElement('i');
                        mark.className = (type === 'multi') ? 'nk-pawmark' : 'survey-radio-mark';
                        mark.setAttribute('aria-hidden', 'true');

                        const span = document.createElement('span');
                        span.className = 'survey-opt-text';
                        span.textContent = opt.label || input.value;

                        optRow.appendChild(input);
                        optRow.appendChild(mark);
                        optRow.appendChild(span);

                        const sync = () => {
                            optRow.classList.toggle('is-checked', input.checked);
                            err.classList.remove('is-visible');
                        };
                        input.addEventListener('change', () => {
                            if (type === 'single') inputs.forEach((i) => i._sync && i._sync());
                            sync();
                            const ui = window.NekoUI;
                            if (ui) {
                                if (input.checked && typeof ui.flash === 'function') ui.flash(mark);
                                else if (!input.checked && type === 'multi' && typeof ui.flashOff === 'function') ui.flashOff(mark);
                            }
                        });
                        input._sync = sync;
                        inputs.push(input);
                        optionsBox.appendChild(optRow);
                    });
                    wrap.appendChild(optionsBox);
                    optionInputsById[qid] = inputs;
                    getValue = () => {
                        const checked = inputs.filter((i) => i.checked).map((i) => i.value);
                        if (type === 'multi') return checked;
                        return checked.length ? checked[0] : '';
                    };
                }

                wrap.appendChild(err);
                form.appendChild(wrap);
                fields.push({
                    q, type, wrap,
                    getValue,
                    isEmpty: () => {
                        const v = getValue();
                        return Array.isArray(v) ? v.length === 0 : !v;
                    },
                    showError: () => {
                        err.classList.add('is-visible');
                        if (markInputError) markInputError();
                    },
                    clearError: () => {
                        err.classList.remove('is-visible');
                        if (clearInputError) clearInputError();
                    },
                });
            });

            // 接线：填空题的 placeholder 跟着来源单选题的选择变化，未选时回退到通用提示
            linkedPlaceholders.forEach((link) => {
                const srcInputs = optionInputsById[link.fromId];
                if (!Array.isArray(srcInputs) || !srcInputs.length) return;
                const refresh = () => {
                    const picked = srcInputs.find((i) => i.checked);
                    link.ta.placeholder = picked
                        ? link.template.replaceAll('{label}', picked._label || picked.value)
                        : link.fallback;
                };
                srcInputs.forEach((i) => i.addEventListener('change', refresh));
                refresh();
            });

            // 底部按钮：跳过（退出用 ghost） + 提交（主按钮用 primary）
            const footer = document.createElement('div');
            footer.className = 'survey-modal-footer';

            const skipBtn = document.createElement('button');
            skipBtn.type = 'button';
            skipBtn.className = 'nk-btn nk-btn--ghost survey-btn-skip';
            skipBtn.setAttribute('data-nk-ghost-exit', 'true');
            skipBtn.textContent = _surveyText('survey.skip', '跳过');

            const submitBtn = document.createElement('button');
            submitBtn.type = 'submit';
            submitBtn.className = 'nk-btn nk-btn--primary survey-btn-submit';
            submitBtn.textContent = _surveyText('survey.submit', '提交');

            footer.appendChild(skipBtn);
            footer.appendChild(submitBtn);

            box.appendChild(head);
            box.appendChild(form);
            box.appendChild(footer);
            overlay.appendChild(box);

            const prevActive = document.activeElement instanceof HTMLElement ? document.activeElement : null;
            let done = false;

            const finishClose = (result: any) => {
                overlay.remove();
                if (needRestoreBodyPE) document.body.style.pointerEvents = bodyPE;
                if (prevActive && document.contains(prevActive)) prevActive.focus();
                resolve(result);
            };

            const teardown = (result: any) => {
                if (done) return;
                done = true;
                skipBtn.disabled = true;
                submitBtn.disabled = true;
                overlay.classList.add('is-leaving');
                if (window.NekoUI && typeof window.NekoUI.playLeave === 'function') {
                    window.NekoUI.playLeave(box, () => finishClose(result));
                } else {
                    setTimeout(() => finishClose(result), 180);
                }
            };

            const collectAnswers = () => {
                const answers: Record<string, any> = {};
                fields.forEach((f) => {
                    const v = f.getValue();
                    if (Array.isArray(v)) {
                        if (v.length) answers[String(f.q.id)] = v;
                    } else if (v) {
                        answers[String(f.q.id)] = v;
                    }
                });
                return answers;
            };

            let submitting = false;
            const onSubmit = (e: Event) => {
                if (e) e.preventDefault();
                if (done || submitting) return;
                // 必填校验：仅对 submit 生效
                let firstMissing: any = null;
                fields.forEach((f) => {
                    if (f.q.required && f.isEmpty()) {
                        f.showError();
                        if (!firstMissing) firstMissing = f;
                    } else {
                        f.clearError();
                    }
                });
                if (firstMissing) {
                    // 滚到第一个未答的必填题，而不是一律回到顶部——否则底部的题报错时
                    // 视口停在上方，用户看不到红字提示。
                    try {
                        if (firstMissing.wrap && typeof firstMissing.wrap.scrollIntoView === 'function') {
                            firstMissing.wrap.scrollIntoView({ block: 'nearest', behavior: 'smooth' });
                        } else {
                            form.scrollTop = 0;
                        }
                    } catch (_) { try { form.scrollTop = 0; } catch (_) { } }
                    return;
                }
                submitting = true;
                submitBtn.disabled = true;
                skipBtn.disabled = true;
                const payload = { action: 'submit', answers: collectAnswers() };
                const ui = window.NekoUI;
                if (ui && typeof ui.flash === 'function' && typeof ui.waitFlash === 'function') {
                    ui.flash(submitBtn);
                    ui.waitFlash(submitBtn).finally(() => teardown(payload));
                } else {
                    teardown(payload);
                }
            };

            form.addEventListener('submit', onSubmit);
            submitBtn.addEventListener('click', onSubmit);
            skipBtn.addEventListener('click', () => {
                if (submitting) return;
                teardown({ action: 'skip', answers: {} });
            });

            document.body.appendChild(overlay);
            try {
                const firstInput = form.querySelector('input, textarea') as HTMLElement | null;
                (firstInput || submitBtn).focus();
            } catch (_) { submitBtn.focus(); }
        });
    }

    rt.mod.showSurveyModal = showSurveyModal;
    window.showSurveyModal = showSurveyModal;

    // --- showReadyToSpeakToast ---
    rt.showReadyToSpeakToast = function showReadyToSpeakToast() {
        let toast = document.getElementById('voice-ready-toast');
        if (!toast) {
            toast = document.createElement('div');
            toast.id = 'voice-ready-toast';
            document.body.appendChild(toast);
        }

        // 确保样式始终一致（和前两个弹窗一样的大小）
        toast.style.cssText = `
            position: fixed;
            bottom: 18%;
            left: 50%;
            transform: translateX(-50%);
            background-image: url('/static/icons/reminder_midori.png');
            background-size: 100% 100%;
            background-position: center;
            background-repeat: no-repeat;
            background-color: transparent;
            color: white;
            padding: 20px 32px;
            border-radius: 16px;
            font-size: 16px;
            font-weight: 600;
            box-shadow: none;
            z-index: 10000;
            display: flex;
            align-items: center;
            gap: 12px;
            animation: voiceToastFadeIn 0.3s ease;
            pointer-events: none;
            width: 320px;
            box-sizing: border-box;
            justify-content: center;
        `;

        // 前面的记号走图标登记表（wave，一道声波，和原图同一个意思；跟文字色）；登记表没加载时退回原来的图片
        const readyIcons = window.NekoIcons;
        const useReadyIcon = !!(readyIcons && typeof readyIcons.create === 'function');
        toast.innerHTML = `
            ${useReadyIcon ? '' : '<img src="/static/icons/ready_to_talk.png" style="width: 36px; height: 36px; object-fit: contain; display: block; flex-shrink: 0;" alt="ready">'}
            <span style="display: flex; align-items: center;">${window.t ? window.t('app.readyToSpeak') : '可以开始说话了！'}</span>
        `;
        if (useReadyIcon) {
            const readyIcon = readyIcons.create('wave');
            readyIcon.style.cssText = 'display:block;width:36px;height:36px;flex-shrink:0;';
            toast.insertBefore(readyIcon, toast.firstChild);
        }

        // 2秒后自动消失
        setTimeout(() => {
            toast.style.animation = 'voiceToastFadeIn 0.3s ease reverse';
            setTimeout(() => {
                toast.style.display = 'none';
            }, 300);
        }, 2000);
    }

    rt.mod.showReadyToSpeakToast = rt.showReadyToSpeakToast;

    function syncFloatingMicMuteButtonVisibility(manager: any, isActive: any) {
        const muteButtonData = manager._floatingButtons && manager._floatingButtons['mic-mute'];
        if (muteButtonData && typeof muteButtonData.updateVisibility === 'function') {
            muteButtonData.updateVisibility(isActive);
        } else if (muteButtonData && muteButtonData.button) {
            muteButtonData.button.style.display = isActive ? 'flex' : 'none';
        }
    }

    // --- syncFloatingMicButtonState ---
    rt.syncFloatingMicButtonState = function syncFloatingMicButtonState(isActive) {
        const managers = [window.live2dManager, window.vrmManager, window.mmdManager, window.pngtuberManager];

        for (const manager of managers) {
            if (manager && manager._floatingButtons && manager._floatingButtons.mic) {
                if (typeof manager.setButtonActive === 'function') {
                    manager.setButtonActive('mic', isActive);
                } else {
                    const { button } = manager._floatingButtons.mic;
                    if (button) {
                        button.dataset.active = isActive ? 'true' : 'false';
                        if (typeof manager.updateSeparatePopupTriggerIcon === 'function') {
                            manager.updateSeparatePopupTriggerIcon('mic');
                        }
                    }
                }

                syncFloatingMicMuteButtonVisibility(manager, isActive);
            }
        }
    }

    rt.mod.syncFloatingMicButtonState = rt.syncFloatingMicButtonState;

    // --- syncFloatingScreenButtonState ---
    rt.syncFloatingScreenButtonState = function syncFloatingScreenButtonState(isActive) {
        const managers = [window.live2dManager, window.vrmManager, window.mmdManager, window.pngtuberManager];

        for (const manager of managers) {
            if (
                manager
                && manager._floatingButtons
                && (manager._floatingButtons.screen || manager._floatingButtons['screen-share-quick'])
            ) {
                if (typeof manager.setButtonActive === 'function') {
                    manager.setButtonActive('screen', isActive);
                } else {
                    const screenRef = manager._floatingButtons.screen;
                    const quickRef = manager._floatingButtons['screen-share-quick'];
                    if (screenRef) {
                        const { button } = screenRef;
                        if (button) {
                            button.dataset.active = isActive ? 'true' : 'false';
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
        }
    }

    rt.mod.syncFloatingScreenButtonState = rt.syncFloatingScreenButtonState;

    // ================================================================
    //  3. Model display / hide  (app.js lines 5590-5830)
    // ================================================================

    // --- hideLive2d ---

    Object.assign(window.appUi, rt.mod || {});
}
