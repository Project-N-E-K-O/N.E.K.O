/**
 * frontend/app-shell/src/interpage/bootstrap-resources-and-model-reload.ts
 * Inter-page / cross-tab communication: shared runtime contract, scoped
 * resources, deduplication, overlay cleanup, memory refresh, and model reload.
 *
 * Strictly zero top-level side effects: all runtime state and listeners are
 * initialized only when `initInterpageDomain()` executes via
 * `window.__NEKO_APP_SHELL__.initDomain('interpage')`.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { createChatShellStateMachine } from '../chat-host/bootstrap-02-shell-state-machine';

type GuideSurfaceMachine = ReturnType<typeof createChatShellStateMachine>;

export interface InterpageScopedResources {
    addEventListener(
        target: EventTarget | null | undefined,
        type: string,
        handler: EventListenerOrEventListenerObject,
        options?: boolean | AddEventListenerOptions,
    ): EventListenerOrEventListenerObject | null;
    setTimeout(callback: (...args: any[]) => void, delayMs?: number): number;
    clearTimeout(timerId: number): void;
    setInterval(callback: (...args: any[]) => void, delayMs?: number): number;
    clearInterval(intervalId: number): void;
    destroy(): void;
    isDestroyed(): boolean;
}

export interface CrossWindowBusPublishResult {
    ok?: boolean;
    reason?: string;
    ack?: Promise<{ ok?: boolean; reason?: string } | null | undefined>;
}

export interface CrossWindowBusLike {
    publish(
        topic: string,
        payload: Record<string, any>,
        options?: { targetScope?: string },
    ): CrossWindowBusPublishResult | void;
    subscribe(
        topic: string,
        handler: (envelope: { payload?: Record<string, any> } | null | undefined) => void,
    ): (() => void) | void;
    getTransportMode?: () => string;
}

export interface InterpageChannelLike {
    name?: string;
    onmessage: ((event: { data?: any; envelope?: any }) => unknown) | null;
    addEventListener?: (type: string, handler: (event: any) => void) => void;
    removeEventListener?: (type: string, handler: (event: any) => void) => void;
    postMessage: (
        payload: Record<string, any>,
        options?: Record<string, any>,
    ) => CrossWindowBusPublishResult | void;
    postLargeLocalBroadcastFallback?: (payload: Record<string, any>) => boolean;
    close?: () => void;
}

export interface InterpagePostOptions {
    targetScope?: string;
    openerFallback?: boolean;
    onAsyncFailure?: (result: { ok?: boolean; reason?: string }) => void;
    bypassDedup?: boolean;
    skipNativeRelay?: boolean;
}

export interface InterpagePoint {
    x: number;
    y: number;
}

export interface InterpageScreenRect {
    id: string;
    kind: string;
    shape: string;
    variant: string;
    x: number;
    y: number;
    width: number;
    height: number;
    radius: number;
}

export interface InterpageSkipControl {
    visible: boolean;
    label: string;
    dark: boolean;
}

export interface InterpageAppState {
    lanlan_name?: string;
    isRecording?: boolean;
    voiceChatActive?: boolean;
    voiceStartPending?: boolean;
    isTextSessionActive?: boolean;
    isSwitchingCatgirl?: boolean;
    _switchAttemptCounter?: number;
    socket?: {
        readyState: number;
        send(data: string): void;
    } | null;
    [key: string]: any;
}

export interface DesktopGuideLease {
    kind: 'yui' | 'click';
    /** Aborted only on involuntary loss, never on the guide's own release. */
    readonly lost: AbortSignal;
    release(): Promise<boolean>;
    setPresentation(desired: 'expanded' | 'minimized'): Promise<boolean>;
}

export interface InterpagePublicApi {
    prepareClickGuideChat: (runId: string, signal: AbortSignal) => Promise<DesktopGuideLease | null>;
    nekoBroadcastChannel: InterpageChannelLike | null;
    handleModelReload: (
        targetCharacterName?: string,
        reloadOptions?: Record<string, any>,
    ) => Promise<any>;
    resetToDefaultModel: () => Promise<{ success: boolean; error?: string }>;
    handleHideMainUI: (options?: Record<string, any>) => void;
    handleShowMainUI: (options?: Record<string, any>) => void;
    isMainUIHiddenByModelManager: () => boolean;
    handleMemoryEdited: (
        catgirlName?: string,
        options?: { silent?: boolean },
    ) => Promise<void>;
    cleanupLive2DOverlayUI: () => void;
    cleanupVRMOverlayUI: () => void;
    cleanupMMDOverlayUI: () => void;
    cleanupPNGTuberOverlayUI: () => void;
    syncVoiceChatComposerHidden: (hidden: boolean) => void;
    shouldKeepVoiceComposerHidden: () => boolean;
    applyVoiceComposerHiddenFromActive: (active: unknown) => boolean;
    postVoiceChatComposerHiddenElectron: (payload?: Record<string, any>) => boolean;
    handleVoiceChatComposerHiddenMessage: (data: Record<string, any> | null | undefined) => boolean;
    requestVoiceChatComposerHiddenState: () => boolean;
    consumePendingVoiceChatComposerHiddenMessage: (characterName?: string) => boolean;
    applyGoodbyeChatComposerHidden: (
        hidden: unknown,
        reason?: string,
        payload?: Record<string, any>,
    ) => void;
    postGoodbyeChatComposerHiddenElectron: (payload?: Record<string, any>) => boolean;
    handleGoodbyeChatComposerHiddenMessage: (
        data: Record<string, any> | null | undefined,
        via?: string,
    ) => boolean;
    postGoodbyeChatComposerHiddenState: (hidden?: boolean, reason?: string) => void;
    requestGoodbyeChatComposerHiddenState: (reason?: string) => boolean;
    postCatLocalTextSubmit: (payload?: Record<string, any>) => boolean;
    postIcebreakerBridgeEvent: (action: string, payload?: Record<string, any>) => void;
    postIcebreakerChoiceSelected: (payload?: Record<string, any>) => void;
    postIcebreakerFreeTextSubmitted: (payload?: Record<string, any>) => void;
    isVoiceConfigSwitching: () => boolean;
    waitForVoiceConfigSwitchReady: (options?: {
        timeoutMs?: number;
        stableMs?: number;
        onWaiting?: () => void;
    }) => Promise<{ timedOut: boolean }>;
    applyTutorialChatIdentityOverride: (payload?: Record<string, any>) => void;
    setYuiGuidePcOverlaySkipControl?: (visible: boolean, label?: string) => boolean;
    [key: string]: any;
}

/**
 * Private typed runtime shared across the 7 interpage TypeScript modules inside
 * a single `initInterpageDomain()` closure. Never exposed on `window`.
 */
export interface InterpageRuntime {
    mod: Partial<InterpagePublicApi>;
    S: InterpageAppState | undefined;
    ICEBREAKER_BRIDGE_STORAGE_KEY: string;
    INTERPAGE_BUS_TOPIC: string;
    CROSS_WINDOW_IDLE_ACTIVITY_MIN_INTERVAL_MS: number;
    _lastCrossWindowIdleActivityAt: number;
    yuiGuideTargetGeometryRegistry: any;
    yuiGuideBridgeCommandBus: any;
    yuiGuideInterpageResources: InterpageScopedResources;
    yuiGuideChatSpotlightResources: InterpageScopedResources;

    // Cross-window channel & relay state
    nekoBroadcastChannel: InterpageChannelLike | null;
    _isRelayingYuiGuideHandoffSent: boolean;
    handleNekoBroadcastMessage: ((event: { data?: any; envelope?: any }) => Promise<void>) | null;

    // Guide compact-chat prepare/restore state
    yuiGuideCompactChatPrepareRequestId: string;
    yuiGuideCompactChatPrepareWasCollapsed: boolean;
    yuiGuideCompactChatRestoreRequestId: string;
    prepareClickGuideChat: InterpagePublicApi['prepareClickGuideChat'];
    cancelDesktopGuideChat: () => void;
    releaseYuiGuideCompactChatLease: () => Promise<boolean>;
    noteYuiGuideHeartbeat: (message: Record<string, any>) => void;

    // Guide spotlight / PC overlay state
    yuiGuideChatSpotlightKind: string;
    yuiGuideChatSpotlightTimer: number;
    YUI_GUIDE_EXTERNAL_CHAT_CURSOR_SCREEN_POINT_KEY: string;
    yuiGuidePcOverlayActive: boolean;
    yuiGuidePcOverlayReady: boolean;
    yuiGuidePcOverlayRunIdOverride: string;
    yuiGuidePcOverlayEndedRunId: string;
    yuiGuidePcOverlayLifecycleClosed: boolean;
    yuiGuidePcOverlaySpotlights: InterpageScreenRect[];
    yuiGuidePcOverlayCursor: Record<string, any> | null;
    yuiGuidePcOverlaySkipControl: InterpageSkipControl | null;
    yuiGuideChatSpotlightLastPcKind: string;
    yuiGuideChatSpotlightLastPcVariant: string;
    yuiGuideChatSpotlightLastPcRects: InterpageScreenRect[];
    yuiGuideChatSpotlightPcOverlayRunId: string;
    yuiGuideChatSpotlightVariant: string;
    yuiGuideChatCursorRequestToken: number;
    yuiGuideChatCursorPoint: InterpagePoint | null;
    yuiGuideChatCursorFrozenScreenPoints: Record<string, InterpagePoint>;

    // Part 1: bootstrap-resources-and-model-reload
    getCrossWindowBus: () => CrossWindowBusLike | null;
    isElectronCrossWindowBusActive: () => boolean;
    createAppInterpageScopedResources: () => InterpageScopedResources;
    isDuplicateMessage: (
        action: string,
        timestamp?: unknown,
        lifecycleSequence?: unknown,
    ) => boolean;
    getYuiGuideBridgeMessageTimestamp: (message: Record<string, any> | null | undefined) => number;
    shouldBypassYuiGuideMessageDedup: (
        action: string,
        message?: Record<string, any> | null,
    ) => boolean;
    isHighVolumeBroadcastChannelAction: (action: string) => boolean;
    isMainUIHiddenByModelManager: () => boolean;
    handleModelManagerWindowState: (message: Record<string, any> | null | undefined) => void;
    applyTutorialChatIdentityOverride: (payload?: Record<string, any>) => void;
    cleanupLive2DOverlayUI: () => void;
    cleanupVRMOverlayUI: () => void;
    cleanupMMDOverlayUI: () => void;
    cleanupPNGTuberOverlayUI: () => void;
    handleMemoryEdited: (
        catgirlName?: string,
        options?: { silent?: boolean },
    ) => Promise<void>;
    handleModelReload: (
        targetCharacterName?: string,
        reloadOptions?: Record<string, any>,
    ) => Promise<any>;
    handleReloadModelParametersMessage: (
        message: Record<string, any> | null | undefined,
    ) => Promise<boolean>;
    handleHideMainUI: (options?: Record<string, any>) => void;
    handleShowMainUI: (options?: Record<string, any>) => void;

    // Part 2: composer-voice-sync
    getCurrentCharacterName: () => string;
    shouldKeepVoiceComposerHidden: () => boolean;
    getVoiceChatComposerHiddenElectronBridge: () => { send: (payload: Record<string, any>) => void } | null;
    postVoiceChatComposerHiddenElectron: (payload?: Record<string, any>) => boolean;
    requestVoiceChatComposerHiddenState: () => boolean;
    applyVoiceComposerHiddenFromActive: (active: unknown) => boolean;
    handleVoiceChatComposerHiddenMessage: (data: Record<string, any> | null | undefined) => boolean;
    consumePendingVoiceChatComposerHiddenMessage: (characterName?: string) => boolean;
    applyGoodbyeChatComposerHidden: (
        hidden: unknown,
        reason?: string,
        payload?: Record<string, any>,
    ) => void;
    getGoodbyeChatComposerHiddenElectronBridge: () => { send: (payload: Record<string, any>) => void } | null;
    postGoodbyeChatComposerHiddenElectron: (payload?: Record<string, any>) => boolean;
    requestGoodbyeChatComposerHiddenState: (reason?: string) => boolean;
    consumePendingGoodbyeChatComposerHiddenMessage: (characterName?: string) => boolean;
    handleGoodbyeChatComposerHiddenMessage: (
        data: Record<string, any> | null | undefined,
        via?: string,
    ) => boolean;
    postCatLocalTextSubmit: (payload?: Record<string, any>) => boolean;
    postGoodbyeChatComposerHiddenState: (hidden?: boolean, reason?: string) => void;
    isVoiceConfigSwitching: () => boolean;
    handleVoiceConfigSwitchingMessage: (data: Record<string, any> | null | undefined) => void;
    waitForVoiceConfigSwitchReady: (options?: {
        timeoutMs?: number;
        stableMs?: number;
        onWaiting?: () => void;
    }) => Promise<{ timedOut: boolean }>;
    syncVoiceChatComposerHidden: (hidden: boolean) => void;

    // Part 3: cross-window-broadcast-and-bridge
    nextIdleChatLifecycleSequence: () => number;
    isTransientYuiGuidePublishFailure: (result: unknown) => boolean;
    postInterpageMessage: (
        message: Record<string, any> | null | undefined,
        options?: InterpagePostOptions,
    ) => boolean;
    stopIdleChatCompactSurfaceHeartbeat: () => void;
    stopIdleChatCompactSurfaceStateRetry: () => void;
    canResumeIdleChatCompactSurfaceLifecycle: (payload: Record<string, any> | null | undefined) => boolean;
    resumeIdleChatCompactSurfaceLifecycle: (payload: Record<string, any> | null | undefined) => boolean;
    isIdleChatSurfaceAvailable: () => boolean;
    postIdleChatCompactSurfaceState: (detail: Record<string, any> | null | undefined) => boolean;
    postIdleChatCompactSurfaceUnavailable: (reason?: string) => boolean | undefined;
    clearYuiGuideChatFlushTimer: () => void;
    appendYuiGuideChatMessage: (message: Record<string, any> | null | undefined) => void;
    updateYuiGuideChatMessage: (
        messageId: unknown,
        patch: Record<string, any> | null | undefined,
    ) => void;
    resetAppliedYuiGuideChatMessageIds: () => void;
    clearYuiGuideChatMessages: () => void;
    drainPendingYuiGuideChatBridgeQueue: () => void;
    hasPendingYuiGuideChatReplayMessage: (message: Record<string, any> | null | undefined) => boolean;
    recordPendingYuiGuideChatReplay: (message: Record<string, any> | null | undefined) => void;
    replayPendingYuiGuideChatMessages: () => number;
    clearIcebreakerBridgeFlushTimer: () => void;
    isIcebreakerBridgeAction: (action: unknown) => boolean;
    flushPendingIcebreakerIdentityMessages: () => boolean;
    handleIcebreakerBridgeData: (data: Record<string, any> | null | undefined) => boolean;
    postIcebreakerBridgeEvent: (action: string, payload?: Record<string, any>) => void;
    postIcebreakerChoiceSelected: (payload?: Record<string, any>) => void;
    postIcebreakerFreeTextSubmitted: (payload?: Record<string, any>) => void;
    postYuiGuideMessageToChat: (
        action: string | Record<string, any>,
        payload?: Record<string, any>,
        options?: InterpagePostOptions,
    ) => boolean;
    postYuiGuideMessageToPet: (
        action: string | Record<string, any>,
        payload?: Record<string, any>,
        options?: InterpagePostOptions,
    ) => boolean;
    handleYuiGuideRelayedCustomEvent: (event: any) => void;
    handleYuiGuideRelayedWindowMessage: (event: any) => void;
    bindIcebreakerBridgeRuntime: () => void;

    // Part 4: guide-message-relay
    isStandaloneChatPage: () => boolean;
    applyYuiGuideChatLockState: (disabled?: boolean) => void;
    ensureYuiGuideExternalChatExpanded: () => boolean;
    handleYuiGuideClickAvatarToolButtonCommand: (message: Record<string, any> | null | undefined) => boolean;
    cancelPendingYuiGuideAvatarToolClick: () => void;
    reconcilePendingYuiGuideAvatarToolClickOnLifecycleChange: () => void;
    getYuiGuidePcOverlayLifecycleEpoch: () => number;
    getYuiGuidePcOverlayLifecycleInvalidationEpoch: () => number;
    getYuiGuidePcOverlayLifecycleRunId: () => string;
    prepareYuiGuideCompactChatSurface: (
        message: Record<string, any> | null | undefined,
        hostRetryAttempt?: number,
    ) => boolean;
    restoreYuiGuideCompactChatSurface: (message: Record<string, any> | null | undefined) => boolean | Promise<boolean>;
    applyYuiGuideChatInputLocked: (locked: boolean, reason?: string) => void;
    applyYuiGuideCompactChatFixedLayout: (fixed: boolean) => void;
    applyYuiGuideCompactHistoryOpen: (open: boolean, reason?: string) => void;
    applyYuiGuideAvatarToolMenuOpen: (open: boolean, reason?: string) => void;
    applyYuiGuideCompactToolDrawerOpen: (open: boolean, reason?: string) => void;
    dispatchCrossWindowIdleActivity: (detail?: Record<string, any>) => void;

    // Part 5: guide-overlay
    getYuiGuideChatSpotlightElement: (createIfMissing?: boolean) => HTMLElement | null;
    isYuiGuidePcOverlayAvailable: () => boolean;
    getExistingYuiGuidePcOverlayRunId: () => string;
    isYuiGuidePcOverlayRunEnded: (runId?: string) => boolean;
    resolveCanonicalYuiGuideBridgeRunId: (message: Record<string, any> | null | undefined) => string;
    rememberYuiGuidePcOverlayRunId: (runId?: string) => string;
    getYuiGuidePcOverlayRunIdFromMessage: (message: Record<string, any> | null | undefined) => string;
    isYuiGuideLifecycleScopedAction: (action: unknown) => boolean;
    isYuiGuideLifecycleStartAction: (action: unknown) => boolean;
    openYuiGuidePcOverlayLifecycle: (message: Record<string, any> | null | undefined) => boolean;
    closeYuiGuidePcOverlayLifecycle: () => void;
    isYuiGuideMessageForCurrentLifecycle: (message: Record<string, any> | null | undefined) => boolean;
    getYuiGuideWindowMetrics: () => Record<string, any>;
    toYuiGuideScreenPoint: (
        x: number,
        y: number,
        metricsOverride?: Record<string, any> | null,
    ) => InterpagePoint;
    toYuiGuideScreenRect: (
        rect: { left: number; top: number; width: number; height: number } | null | undefined,
        kind?: string,
        variant?: string,
        metricsOverride?: Record<string, any> | null,
    ) => InterpageScreenRect | null;
    sendYuiGuidePcOverlayPatch: (
        patch: Record<string, any> | null | undefined,
        retried?: number | boolean,
        options?: Record<string, any>,
    ) => boolean;
    setYuiGuidePcOverlaySkipControl: (visible: boolean, label?: string) => boolean;

    // Part 6: guide-targets
    getYuiGuideChatTargetShape: (kind?: string) => string;
    clickYuiGuideAvatarToolButton: (reason?: string) => boolean;
    applyYuiGuideChatCursor: (kind: string, options?: Record<string, any>) => boolean;
    applyYuiGuideChatCursorDrag: (kind: string, options?: Record<string, any>) => boolean;
    clearYuiGuideChatSpotlightTracking: () => void;
    scheduleYuiGuideChatInputSpotlightRetry: (kind?: string, pcOverlayRunId?: string) => void;
    applyYuiGuideChatSpotlight: (kind: string, options?: Record<string, any>) => void;
    clearYuiGuidePcOverlayBridgeState: (reason?: string, tutorialRunId?: string) => void;
}

declare const initLive2DModel: (() => Promise<any>) | undefined;
declare const initVRMModel: (() => Promise<any>) | undefined;
declare const initMMDModel: (() => Promise<any>) | undefined;

declare global {
    interface Window {
        appInterpage?: Partial<InterpagePublicApi>;
        appState?: InterpageAppState;
        appUtils?: { isMobile?: () => boolean; [key: string]: any };
        appUi?: { returnFromGoodbye?: (options?: Record<string, any>) => Promise<boolean>; [key: string]: any };
        appCharacter?: { publishCurrentModelRecoveryState?: () => void; [key: string]: any };
        appChatAvatar?: {
            getScopedOwnerPreview?: (scope: any) => any;
            hasCurrentModelAvatar?: () => boolean;
            getModelAvatarDataUrl?: () => string;
            setScopedExternalAvatar?: (dataUrl: string, modelType: string, scope: any) => void;
            setExternalAvatar?: (dataUrl: string, modelType: string) => void;
            getCachedPreview?: () => { dataUrl?: string; modelType?: string } | null;
            setTutorialAvatarOverride?: (avatarDataUrl: string, modelType: string) => void;
            clearTutorialAvatarOverride?: () => void;
            [key: string]: any;
        };
        avatarPortrait?: { capture?: (options: Record<string, any>) => Promise<any> };
        nekoCrossWindowBus?: CrossWindowBusLike;
        nekoTerminalControl?: {
            isReadonly?: () => boolean;
            stampPage?: (payload: Record<string, any>) => void;
            fromOtherTerminal?: (data: Record<string, any>) => boolean;
        };
        nekoSessionControl?: {
            startVoice?: (options?: Record<string, any>) => any;
        };
        nekoCatLocalChatManager?: {
            getSnapshot?: () => {
                active?: boolean;
                tier?: string;
                enteredAt?: number;
                items?: any[];
            };
        };
        nekoChatWindow?: {
            isIdleTargetAvailable?: () => boolean;
            prepareExpandedForTutorial?: () => any;
            ensureExpandedForTutorial?: () => any;
            isCollapsed?: () => boolean;
            restoreCollapsedAfterTutorial?: () => any;
        };
        nekoTutorialOverlay?: {
            update?: (payload: Record<string, any>) => any;
            begin?: (payload: Record<string, any>) => any;
            clear?: (payload: Record<string, any>) => any;
            getWindowMetricsSync?: () => Record<string, any>;
            relayToPet?: (message: Record<string, any>) => void;
            relayToChat?: (message: Record<string, any>) => void;
        };
        nekoElectronVoiceChatComposerHidden?: { send?: (payload: Record<string, any>) => void };
        nekoElectronGoodbyeChatComposerHidden?: { send?: (payload: Record<string, any>) => void };
        nekoElectronIcebreakerBridge?: { send?: (payload: Record<string, any>) => void };
        YuiGuideCommon?: {
            createScopedTutorialResources?: (options?: { window?: Window }) => InterpageScopedResources;
            createTutorialTargetGeometryRegistry?: () => any;
            [key: string]: any;
        };
        reactChatWindowHost?: Partial<Pick<GuideSurfaceMachine, 'acquireLease' | 'renewLease' | 'releaseLease'>> & {
            setComposerHidden?: (hidden: boolean) => void;
            setGoodbyeComposerHidden?: (hidden: boolean, reason?: string) => void;
            republishCompactSurfaceLayoutChange?: (reason?: string) => void;
            scheduleCompactMinimizeBallTracking?: () => void;
            appendMessage?: (message: Record<string, any>) => any;
            updateMessage?: (messageId: any, patch: Record<string, any>) => any;
            clearGuideMessages?: () => void;
            openWindow?: (options?: {
                source?: string;
                auto?: boolean;
                requireExpanded?: boolean;
                desiredCompactState?: string;
                tutorialLease?: import('../chat-host/bootstrap-03-launch-coordinator').NormalizedLaunchIntent['tutorialLease'];
            }) => any;
            setIcebreakerChoicePrompt?: (prompt: any) => void;
            clearIcebreakerChoicePrompt?: (sessionId: string, options?: { retryRequestId?: string }) => void;
            clearChoicePromptBySource?: (source: string, reason?: string) => void;
            isMounted?: () => boolean;
            getChatSurfaceMode?: () => string;
            getShellState?: GuideSurfaceMachine['getState'];
            setChatSurfaceMode?: (mode: string) => void;
            setHomeTutorialInputLocked?: (locked: boolean, reason?: string) => void;
            setCompactHistoryOpen?: (open: boolean, reason?: string) => void;
            setAvatarToolMenuOpen?: (open: boolean, reason?: string) => void;
            setCompactToolDrawerOpen?: (open: boolean, reason?: string) => void;
            setCompactToolFanOpen?: (open: boolean, reason?: string) => void;
            [key: string]: any;
        };
        subtitleBridge?: {
            beginTurn?: (options?: Record<string, any>) => void;
            finalizeTurnWithTranslation?: (line: string) => any;
        };
        lanlan_config?: Record<string, any>;
        pageConfigReady?: Promise<any>;
        live2dManager?: any;
        Live2DManager?: (new () => any) & {
            workshopModelFilesUrl?: (path?: string) => string | null;
        };
        Live2DModel?: {
            from?: (path: string, options?: Record<string, any>) => Promise<any>;
        };
        vrmManager?: any;
        mmdManager?: any;
        pngtuberManager?: any;
        MMDLoadingOverlay?: {
            begin?: (sessionId: string, options?: Record<string, any>) => void;
            update?: (sessionId: string, options?: Record<string, any>) => void;
            end?: (sessionId: string) => void;
            fail?: (sessionId: string, options?: Record<string, any>) => void;
        };
        LanLan1?: Record<string, any>;
        VRM_DEFAULT_LIGHTING?: Record<string, any>;
        vrmModel?: string;
        cubism4Model?: string;
        mmdModel?: string;
        isMicStarting?: boolean;
        nekoYuiGuideAvatarCornerPeekActive?: boolean;
        t?: (key: string) => string;
        showStatusToast?: (message: string, durationMs?: number) => void;
        stopMicCapture?: (options?: Record<string, any>) => void;
        clearAudioQueue?: () => Promise<void> | void;
        showLive2d?: () => void;
        isMobileWidth?: () => boolean;
        applyVRMLighting?: (lighting: any, manager: any) => void;
        AvatarRuntimeHost?: any;
        applyVRMOutlineWidth?: (scale: any, manager: any) => void;
        loadPNGTuberAvatar?: (config: any, options?: Record<string, any>) => Promise<any>;
        nekoRefreshLive2DTouchSet?: (options?: Record<string, any>) => Promise<any>;
        handleCatgirlSwitch?: (newCatgirl: string, oldCatgirl: string, options?: Record<string, any>) => any;
        isNekoGoodbyeModeActive?: () => boolean;
        isNekoModelCatTransitionActive?: () => boolean;
        initLive2DModel?: () => Promise<any>;
        initVRMModel?: () => Promise<any>;
        initMMDModel?: () => Promise<any>;
        _stopVrmIdleRotation?: () => void;
        _startVrmIdleRotation?: (list: any[]) => void;
        _stopMmdIdleRotation?: () => void;
        _startMmdIdleRotation?: (list: any[]) => void;
        _createMMDLoadingSessionId?: (prefix: string) => string;
        _waitForMMDRenderFrame?: (manager: any) => Promise<void>;
        _removeNekoFloatingButtonsElement?: (el: Element) => void;
        _lastModelReloadKey?: string;
        _lastModelReloadAt?: number;
        _lastModelReloadResult?: boolean;
        _modelReloadInFlight?: boolean;
        _modelReloadGeneration?: number;
        _modelReloadKey?: string;
        _modelReloadPromise?: Promise<any>;
        __nekoTemporaryAvatarOverrideActive?: boolean;
        __nekoTemporaryAvatarOverrideToken?: number;
        __nekoDeferredVrmCheckAfterMainUIShow?: boolean;
        checkAndLoadVRM?: () => any;
        _pendingModelReload?: {
            targetCharacterName: string;
            reloadOptions: Record<string, any>;
            isCurrentRole: () => boolean;
            resolve: (value: any) => void;
            reject: (reason?: any) => void;
        } | null;
        __NEKO_MAIN_UI_HIDDEN_BY_MODEL_MANAGER?: boolean;
        __NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__?: Record<string, any>;
        __NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__?: string;
        __NEKO_DESKTOP_RUNTIME__?: boolean;
        __nekoPendingTutorialChatIdentity?: Record<string, any>;
        __nekoGoodbyeChatComposerHidden?: { hidden: boolean; reason: string; timestamp: number };
        __nekoGoodbyeSilentState?: { active?: boolean };
        __nekoCatLocalChatState?: Record<string, any>;
        __nekoIdleChatLifecycleSequence?: number;
        __nekoIcebreakerBridgeReady?: boolean;
        __nekoPendingIcebreakerBridgeMessages?: any[];
        __nekoPendingAvatar?: Record<string, any>;
        __nekoNiriPetPhysicalCrop?: Record<string, any>;
        restoreLive2DIdleAnimationOnMainPage?: (options?: { shouldContinue?: () => boolean }) => Promise<void>;
        handleModelReload?: InterpagePublicApi['handleModelReload'];
        resetToDefaultModel?: InterpagePublicApi['resetToDefaultModel'];
        handleHideMainUI?: InterpagePublicApi['handleHideMainUI'];
        handleShowMainUI?: InterpagePublicApi['handleShowMainUI'];
        isMainUIHiddenByModelManager?: InterpagePublicApi['isMainUIHiddenByModelManager'];
        cleanupLive2DOverlayUI?: InterpagePublicApi['cleanupLive2DOverlayUI'];
        cleanupVRMOverlayUI?: InterpagePublicApi['cleanupVRMOverlayUI'];
        cleanupMMDOverlayUI?: InterpagePublicApi['cleanupMMDOverlayUI'];
        cleanupPNGTuberOverlayUI?: InterpagePublicApi['cleanupPNGTuberOverlayUI'];
        syncVoiceChatComposerHidden?: InterpagePublicApi['syncVoiceChatComposerHidden'];
        shouldKeepVoiceComposerHidden?: InterpagePublicApi['shouldKeepVoiceComposerHidden'];
        applyGoodbyeChatComposerHidden?: InterpagePublicApi['applyGoodbyeChatComposerHidden'];
        postGoodbyeChatComposerHiddenState?: InterpagePublicApi['postGoodbyeChatComposerHiddenState'];
        requestGoodbyeChatComposerHiddenState?: InterpagePublicApi['requestGoodbyeChatComposerHiddenState'];
        postCatLocalTextSubmit?: InterpagePublicApi['postCatLocalTextSubmit'];
        isVoiceConfigSwitching?: InterpagePublicApi['isVoiceConfigSwitching'];
        waitForVoiceConfigSwitchReady?: InterpagePublicApi['waitForVoiceConfigSwitchReady'];
    }
}

const MAIN_UI_HIDDEN_BY_MODEL_MANAGER_KEY = '__NEKO_MAIN_UI_HIDDEN_BY_MODEL_MANAGER' as const;

export function createInterpageRuntime(): InterpageRuntime {
    return {} as InterpageRuntime;
}

export function initBootstrapResourcesAndModelReload(rt: InterpageRuntime): void {
    window.appInterpage = window.appInterpage || {};
    rt.mod = window.appInterpage;
    rt.S = window.appState;
    rt.ICEBREAKER_BRIDGE_STORAGE_KEY = 'neko_new_user_icebreaker_bridge_event';
    rt.INTERPAGE_BUS_TOPIC = 'interpage';

    function getCrossWindowBus(): CrossWindowBusLike | null {
        const bus = window.nekoCrossWindowBus;
        if (bus && typeof bus.publish === 'function' && typeof bus.subscribe === 'function') {
            return bus;
        }
        return null;
    }

    function isElectronCrossWindowBusActive(): boolean {
        const bus = getCrossWindowBus();
        return !!(
            bus
            && typeof bus.getTransportMode === 'function'
            && bus.getTransportMode() === 'electron-ipc'
        );
    }

    // =====================================================================
    // Message deduplication (legacy fallback paths)
    // =====================================================================
    const _processedMsgKeys: Record<string, boolean> = {};
    rt.CROSS_WINDOW_IDLE_ACTIVITY_MIN_INTERVAL_MS = 250;
    rt._lastCrossWindowIdleActivityAt = 0;
    rt.yuiGuideTargetGeometryRegistry = null;
    rt.yuiGuideBridgeCommandBus = null;

    function createAppInterpageScopedResources(): InterpageScopedResources {
        if (
            window.YuiGuideCommon
            && typeof window.YuiGuideCommon.createScopedTutorialResources === 'function'
        ) {
            try {
                return window.YuiGuideCommon.createScopedTutorialResources({ window: window });
            } catch (error) {
                console.warn('[YuiGuide] scoped resource helper unavailable; using local fallback:', error);
            }
        }

        let destroyed = false;
        const timers: number[] = [];
        const intervals: number[] = [];
        const listeners: Array<{
            target: EventTarget;
            type: string;
            handler: EventListenerOrEventListenerObject;
            options?: boolean | AddEventListenerOptions;
        }> = [];

        function removeFrom<T>(list: T[], value: T): void {
            const index = list.indexOf(value);
            if (index !== -1) {
                list.splice(index, 1);
            }
        }

        function addEventListener(
            target: EventTarget | null | undefined,
            type: string,
            handler: EventListenerOrEventListenerObject,
            options?: boolean | AddEventListenerOptions,
        ): EventListenerOrEventListenerObject | null {
            if (destroyed || !target || typeof target.addEventListener !== 'function') {
                return null;
            }
            target.addEventListener(type, handler, options);
            listeners.push({
                target: target,
                type: type,
                handler: handler,
                options: options
            });
            return handler;
        }

        function setScopedTimeout(callback: (...args: any[]) => void, delayMs?: number): number {
            if (destroyed || typeof window.setTimeout !== 'function') {
                return 0;
            }
            const timerId = window.setTimeout(function scopedTimeoutCallback() {
                removeFrom(timers, timerId);
                if (typeof callback === 'function') {
                    callback();
                }
            }, delayMs);
            timers.push(timerId);
            return timerId;
        }

        function clearScopedTimeout(timerId: number): void {
            if (!timerId || typeof window.clearTimeout !== 'function') {
                return;
            }
            removeFrom(timers, timerId);
            window.clearTimeout(timerId);
        }

        function setScopedInterval(callback: (...args: any[]) => void, delayMs?: number): number {
            if (destroyed || typeof window.setInterval !== 'function') {
                return 0;
            }
            const intervalId = window.setInterval(function scopedIntervalCallback() {
                if (typeof callback === 'function') {
                    callback();
                }
            }, delayMs);
            intervals.push(intervalId);
            return intervalId;
        }

        function clearScopedInterval(intervalId: number): void {
            if (!intervalId || typeof window.clearInterval !== 'function') {
                return;
            }
            removeFrom(intervals, intervalId);
            window.clearInterval(intervalId);
        }

        function destroy(): void {
            destroyed = true;
            timers.slice().forEach(clearScopedTimeout);
            intervals.slice().forEach(clearScopedInterval);
            listeners.splice(0).forEach(function (entry) {
                try {
                    entry.target.removeEventListener(entry.type, entry.handler, entry.options);
                } catch (_) {}
            });
        }

        return {
            addEventListener: addEventListener,
            setTimeout: setScopedTimeout,
            clearTimeout: clearScopedTimeout,
            setInterval: setScopedInterval,
            clearInterval: clearScopedInterval,
            destroy: destroy,
            isDestroyed: function () { return destroyed; }
        };
    }

    rt.yuiGuideInterpageResources = createAppInterpageScopedResources();
    rt.yuiGuideChatSpotlightResources = createAppInterpageScopedResources();

    /**
     * Returns true if this action+timestamp+optional lifecycle sequence was
     * already processed (duplicate).
     * First call for a given key returns false and registers it.
     */
    function isDuplicateMessage(action: string, timestamp?: unknown, lifecycleSequence?: unknown): boolean {
        if (!timestamp) return false; // no timestamp -> cannot deduplicate
        let key = action + '_' + timestamp;
        const sequence = Number(lifecycleSequence);
        if (Number.isSafeInteger(sequence) && sequence > 0) {
            key += '_' + sequence;
        }
        if (_processedMsgKeys[key]) return true;
        _processedMsgKeys[key] = true;
        setTimeout(function () { delete _processedMsgKeys[key]; }, 5000);
        return false;
    }

    function getYuiGuideBridgeMessageTimestamp(message: Record<string, any> | null | undefined): number {
        const timestamp = Number(message && message.timestamp);
        return Number.isFinite(timestamp) && timestamp > 0 ? timestamp : Date.now();
    }

    function shouldBypassYuiGuideMessageDedup(action: string, message?: Record<string, any> | null): boolean {
        // Starts are ordered by run ID and sender time, including same-ms
        // replacements. A rejected end cannot consume the matching end's time.
        return !!(message && message.bypassDedup === true)
            || rt.isYuiGuideLifecycleStartAction(action)
            || (action === 'yui_guide_tutorial_lifecycle_ended' && !rt.isYuiGuideMessageForCurrentLifecycle(message))
            || action === 'yui_guide_set_chat_spotlight'
            || action === 'yui_guide_set_chat_cursor'
            || action === 'yui_guide_set_chat_buttons_disabled'
            || action === 'yui_guide_set_chat_input_locked'
            || action === 'yui_guide_set_compact_chat_fixed_layout'
            || action === 'yui_guide_set_compact_history_open'
            || action === 'yui_guide_set_avatar_tool_menu_open'
            || action === 'yui_guide_click_avatar_tool_button'
            || action === 'yui_guide_set_compact_tool_drawer_open'
            || action === 'yui_guide_set_compact_tool_fan_open';
    }

    function isHighVolumeBroadcastChannelAction(action: string): boolean {
        return action === 'model_manager_window_state'
            || action === 'idle_return_ball_state'
            || action === 'idle_chat_minimized_state'
            || action === 'idle_chat_compact_surface_state'
            || action === 'idle_cat1_compact_mirror_state'
            || action === 'idle_chat_pair_move_bounds';
    }

    function isMainUIHiddenByModelManager(): boolean {
        return window[MAIN_UI_HIDDEN_BY_MODEL_MANAGER_KEY] === true;
    }

    function ensureMainUIHiddenStyle(): void {
        if (document.getElementById('neko-main-ui-hidden-by-model-manager-style')) return;
        const style = document.createElement('style');
        style.id = 'neko-main-ui-hidden-by-model-manager-style';
        style.textContent = [
            'body.neko-main-ui-hidden-by-model-manager #live2d-container,',
            'body.neko-main-ui-hidden-by-model-manager #vrm-container,',
            'body.neko-main-ui-hidden-by-model-manager #mmd-container,',
            'body.neko-main-ui-hidden-by-model-manager #pngtuber-container,',
            'body.neko-main-ui-hidden-by-model-manager #pngtuber-container .pngtuber-image,',
            'body.neko-main-ui-hidden-by-model-manager #live2d-canvas,',
            'body.neko-main-ui-hidden-by-model-manager #vrm-canvas,',
            'body.neko-main-ui-hidden-by-model-manager #mmd-canvas,',
            'body.neko-main-ui-hidden-by-model-manager #react-chat-window-overlay,',
            'body.neko-main-ui-hidden-by-model-manager #live2d-floating-buttons,',
            'body.neko-main-ui-hidden-by-model-manager #vrm-floating-buttons,',
            'body.neko-main-ui-hidden-by-model-manager #mmd-floating-buttons,',
            'body.neko-main-ui-hidden-by-model-manager #pngtuber-floating-buttons,',
            'body.neko-main-ui-hidden-by-model-manager #live2d-lock-icon,',
            'body.neko-main-ui-hidden-by-model-manager #vrm-lock-icon,',
            'body.neko-main-ui-hidden-by-model-manager #mmd-lock-icon,',
            'body.neko-main-ui-hidden-by-model-manager #pngtuber-lock-icon,',
            'body.neko-main-ui-hidden-by-model-manager #live2d-return-button-container,',
            'body.neko-main-ui-hidden-by-model-manager #vrm-return-button-container,',
            'body.neko-main-ui-hidden-by-model-manager #mmd-return-button-container,',
            'body.neko-main-ui-hidden-by-model-manager #pngtuber-return-button-container {',
            '  display: none !important;',
            '  visibility: hidden !important;',
            '  pointer-events: none !important;',
            '}'
        ].join('\n');
        (document.head || document.documentElement).appendChild(style);
    }

    function setMainUIHiddenByModelManager(hidden: boolean): void {
        window[MAIN_UI_HIDDEN_BY_MODEL_MANAGER_KEY] = !!hidden;
        ensureMainUIHiddenStyle();
        if (document.body) {
            document.body.classList.toggle('neko-main-ui-hidden-by-model-manager', !!hidden);
        }
        try {
            window.dispatchEvent(new CustomEvent('neko:main-ui-hidden-by-model-manager-changed', {
                detail: { hidden: !!hidden }
            }));
        } catch (_) {}
    }

    function ensureModelManagerOverlapHiddenStyle(): void {
        if (document.getElementById('neko-model-hidden-by-manager-overlap-style')) return;
        const style = document.createElement('style');
        style.id = 'neko-model-hidden-by-manager-overlap-style';
        style.textContent = [
            'body.neko-model-hidden-by-manager-overlap #live2d-container,',
            'body.neko-model-hidden-by-manager-overlap #vrm-container,',
            'body.neko-model-hidden-by-manager-overlap #mmd-container,',
            'body.neko-model-hidden-by-manager-overlap #pngtuber-container,',
            'body.neko-model-hidden-by-manager-overlap #pngtuber-container .pngtuber-image,',
            'body.neko-model-hidden-by-manager-overlap #live2d-canvas,',
            'body.neko-model-hidden-by-manager-overlap #vrm-canvas,',
            'body.neko-model-hidden-by-manager-overlap #mmd-canvas {',
            '  visibility: hidden !important;',
            '  pointer-events: none !important;',
            '}'
        ].join('\n');
        (document.head || document.documentElement).appendChild(style);
    }

    function setModelManagerOverlapModelHidden(hidden: boolean): void {
        ensureModelManagerOverlapHiddenStyle();
        if (document.body) {
            document.body.classList.toggle('neko-model-hidden-by-manager-overlap', !!hidden);
        }
    }

    function invalidateModelManagerOverlapBounds(): void {
        modelManagerCachedModelClientBounds = null;
        if (modelManagerOverlapHidden) {
            modelManagerOverlapHidden = false;
            setModelManagerOverlapModelHidden(false);
        }
        scheduleModelManagerWindowOverlapRefresh();
    }

    interface ModelManagerRect {
        x: number;
        y: number;
        width: number;
        height: number;
    }

    interface ModelManagerWindowStateEntry {
        active: boolean;
        visible: boolean;
        bounds: ModelManagerRect | null;
        updatedAt: number;
    }

    // Browser/dev fallback for model-manager overlap tracking. Electron uses
    // BrowserWindow bounds in the main process; regular web popups report their
    // outer screen rect through the existing inter-page channel instead.
    const MODEL_MANAGER_WINDOW_STATE_TTL_MS = 1200;
    const modelManagerWindowStates: Record<string, ModelManagerWindowStateEntry> = Object.create(null);
    let modelManagerCachedModelClientBounds: ModelManagerRect | null = null;
    let modelManagerOverlapHidden = false;
    let modelManagerOverlapRefreshTimer = 0;
    const mainUIHideOwners: Record<string, boolean> = Object.create(null);
    let deferredMainUIShowAfterModelReload: Record<string, any> | null = null;
    let activeMMDReloadCanvasSessionId = '';

    function getMainUIHideOwner(options?: Record<string, any>): string {
        return String((options && (options.owner || options.reason)) || 'legacy-main-ui');
    }

    function hasMainUIHideOwner(): boolean {
        return Object.keys(mainUIHideOwners).length > 0;
    }

    function normalizeModelManagerScreenRect(rect: any): ModelManagerRect | null {
        if (!rect || typeof rect !== 'object') return null;
        const x = Number(rect.x);
        const y = Number(rect.y);
        const width = Number(rect.width);
        const height = Number(rect.height);
        if (!Number.isFinite(x) || !Number.isFinite(y) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        return { x: x, y: y, width: width, height: height };
    }

    function modelManagerRectFullyCovers(coverRect: any, targetRect: any): boolean {
        const cover = normalizeModelManagerScreenRect(coverRect);
        const target = normalizeModelManagerScreenRect(targetRect);
        if (!cover || !target) return false;
        const tolerance = 1;
        return target.x >= cover.x - tolerance &&
            target.y >= cover.y - tolerance &&
            target.x + target.width <= cover.x + cover.width + tolerance &&
            target.y + target.height <= cover.y + cover.height + tolerance;
    }

    function isVisibleModelManagerElement(element: Element | null): boolean {
        if (!element) return false;
        try {
            const style = window.getComputedStyle(element);
            return style.display !== 'none' &&
                style.visibility !== 'hidden' &&
                parseFloat(style.opacity || '1') !== 0;
        } catch (_) {
            return false;
        }
    }

    function normalizeModelManagerClientRect(rect: any): ModelManagerRect | null {
        if (!rect) return null;
        const left = Number(rect.left ?? rect.x ?? rect.minX);
        const top = Number(rect.top ?? rect.y ?? rect.minY);
        const right = Number(rect.right ?? rect.maxX);
        const bottom = Number(rect.bottom ?? rect.maxY);
        let width = Number(rect.width);
        let height = Number(rect.height);
        if (!Number.isFinite(width) && Number.isFinite(left) && Number.isFinite(right)) width = right - left;
        if (!Number.isFinite(height) && Number.isFinite(top) && Number.isFinite(bottom)) height = bottom - top;
        if (!Number.isFinite(left) || !Number.isFinite(top) ||
            !Number.isFinite(width) || !Number.isFinite(height) ||
            width <= 0 || height <= 0) {
            return null;
        }
        return { x: left, y: top, width: width, height: height };
    }

    function clipModelManagerClientRectToViewport(rect: any): ModelManagerRect | null {
        const normalized = normalizeModelManagerClientRect(rect);
        if (!normalized) return null;
        const viewportWidth = Number(window.innerWidth);
        const viewportHeight = Number(window.innerHeight);
        if (!Number.isFinite(viewportWidth) || !Number.isFinite(viewportHeight) ||
            viewportWidth <= 0 || viewportHeight <= 0) {
            return normalized;
        }
        const left = Math.max(0, normalized.x);
        const top = Math.max(0, normalized.y);
        const right = Math.min(viewportWidth, normalized.x + normalized.width);
        const bottom = Math.min(viewportHeight, normalized.y + normalized.height);
        if (right <= left || bottom <= top) return null;
        return { x: left, y: top, width: right - left, height: bottom - top };
    }

    function getModelManagerPngTuberClientRect(allowHidden: boolean): ModelManagerRect | null {
        const selectors = [
            '#pngtuber-canvas',
            '#pngtuber-container img.pngtuber-image',
            '#pngtuber-container canvas.pngtuber-image',
            '#pngtuber-container .pngtuber-image',
            '.pngtuber-image',
            '[data-pngtuber-interactive]'
        ];
        let union: ModelManagerRect | null = null;
        try {
            document.querySelectorAll(selectors.join(', ')).forEach(function (element) {
                if (!allowHidden && !isVisibleModelManagerElement(element)) return;
                const rect = normalizeModelManagerClientRect(element.getBoundingClientRect());
                if (!rect) return;
                if (!union) {
                    union = rect;
                    return;
                }
                const left = Math.min(union.x, rect.x);
                const top = Math.min(union.y, rect.y);
                const right = Math.max(union.x + union.width, rect.x + rect.width);
                const bottom = Math.max(union.y + union.height, rect.y + rect.height);
                union = { x: left, y: top, width: right - left, height: bottom - top };
            });
        } catch (_) {}
        return union;
    }

    const avatarKinds = ['live2d', 'vrm', 'mmd', 'pngtuber'] as const;
    type AvatarKind = typeof avatarKinds[number];

    // A registered adapter owns its runtime, including the interval when it
    // reports no manager. Only older pages without the adapter use globals.
    function getAvatarRuntime(kind: AvatarKind) {
        const adapter = window.AvatarRuntimeHost?.getAdapter?.(kind);
        const manager = typeof adapter?.getManager === 'function' ? adapter.getManager()
            : kind === 'live2d' ? window.live2dManager
            : kind === 'vrm' ? window.vrmManager
            : kind === 'mmd' ? window.mmdManager
            : window.pngtuberManager;
        return { adapter, manager: manager?._isDisposed ? null : manager };
    }

    function setAvatarRendering(kind: AvatarKind, running: boolean): void {
        const { adapter, manager } = getAvatarRuntime(kind);
        const operation = running ? 'resumeRendering' : 'pauseRendering';
        if (typeof adapter?.[operation] === 'function') adapter[operation]();
        else manager?.[operation]?.();
    }

    function startAvatarUiLoop(manager: any): void {
        if (manager && manager._uiUpdateLoopId == null && typeof manager._startUIUpdateLoop === 'function') {
            manager._snapUIPosition = true;
            manager._startUIUpdateLoop();
        }
    }

    function hideAvatarSurface(kind: AvatarKind, preserveLoading = false): void {
        const container = document.getElementById(kind + '-container');
        if (container) {
            container.style.display = 'none';
            container.classList.add('hidden');
        }
        const canvas = document.getElementById(kind + '-canvas');
        if (canvas) {
            if (kind === 'mmd' && !preserveLoading) clearMMDCanvasLoadingSession(canvas);
            else canvas.style.visibility = 'hidden';
        }
    }

    function getModelManagerActiveModelClientRect(allowHidden: boolean): ModelManagerRect | null {
        try {
            const configuredModelType = String(window.lanlan_config?.model_type || 'live2d').toLowerCase();
            let activeModelType = configuredModelType;
            if (configuredModelType === 'live3d') {
                activeModelType = String(window.lanlan_config?.live3d_sub_type || 'vrm').toLowerCase() === 'mmd'
                    ? 'mmd'
                    : 'vrm';
            }

            const host = window.AvatarRuntimeHost;
            const active = host?.forActive?.((adapter: any, manager: any) => ({ kind: adapter.kind, manager }));
            if (active?.kind) activeModelType = active.kind;
            if (!avatarKinds.includes(activeModelType as AvatarKind)) return null;
            const container = document.getElementById(activeModelType + '-container');
            if (!allowHidden && !isVisibleModelManagerElement(container)) return null;
            const bounds = normalizeModelManagerClientRect(host?.getFloatingAnchor?.({ kind: activeModelType })?.bounds);
            if (bounds) return bounds;
            const manager = active ? active.manager : getAvatarRuntime(activeModelType as AvatarKind).manager;
            if (activeModelType === 'live2d') {
                const live2dModel = manager?.getCurrentModel?.();
                if (live2dModel && typeof live2dModel.getBounds === 'function') {
                    const live2dBounds = normalizeModelManagerClientRect(live2dModel.getBounds());
                    if (live2dBounds) return live2dBounds;
                }
            }

            const vrmInteraction = manager?.interaction;
            if (activeModelType === 'vrm' && vrmInteraction) {
                if (typeof vrmInteraction.updateModelBoundsCache === 'function') vrmInteraction.updateModelBoundsCache();
                const vrmBounds = normalizeModelManagerClientRect(vrmInteraction._cachedScreenBounds);
                if (vrmBounds) return vrmBounds;
            }

            const mmdInteraction = manager?.interaction;
            if (activeModelType === 'mmd' && mmdInteraction) {
                if (typeof mmdInteraction.updateModelBoundsCache === 'function') mmdInteraction.updateModelBoundsCache();
                else if (typeof mmdInteraction.updateScreenBounds === 'function') mmdInteraction.updateScreenBounds();
                const mmdBounds = normalizeModelManagerClientRect(mmdInteraction._cachedScreenBounds);
                if (mmdBounds) return mmdBounds;
            }

            if (activeModelType === 'pngtuber') {
                return getModelManagerPngTuberClientRect(allowHidden);
            }
        } catch (_) {}
        return null;
    }

    function getModelManagerBrowserContentScreenOrigin(): InterpagePoint {
        const outerX = Number(window.screenX) || 0;
        const outerY = Number(window.screenY) || 0;
        const horizontalFrame = Math.max(0, (Number(window.outerWidth) - Number(window.innerWidth)) / 2) || 0;
        const verticalFrame = Math.max(0, Number(window.outerHeight) - Number(window.innerHeight) - horizontalFrame) || 0;
        return { x: outerX + horizontalFrame, y: outerY + verticalFrame };
    }

    function getModelManagerActiveModelScreenRect(): ModelManagerRect | null {
        let clientRect = getModelManagerActiveModelClientRect(modelManagerOverlapHidden);
        if (clientRect) modelManagerCachedModelClientBounds = clientRect;
        else clientRect = modelManagerCachedModelClientBounds;
        if (!clientRect) return null;
        clientRect = clipModelManagerClientRectToViewport(clientRect);
        if (!clientRect) return null;
        const origin = getModelManagerBrowserContentScreenOrigin();
        return {
            x: origin.x + clientRect.x,
            y: origin.y + clientRect.y,
            width: clientRect.width,
            height: clientRect.height
        };
    }

    function refreshModelManagerWindowOverlap(): boolean {
        if (!_isModelHostPage()) return false;
        const now = Date.now();
        const visibleModelManagerStates: ModelManagerWindowStateEntry[] = [];
        Object.keys(modelManagerWindowStates).forEach(function (instanceId) {
            const state = modelManagerWindowStates[instanceId];
            if (!state || now - state.updatedAt > MODEL_MANAGER_WINDOW_STATE_TTL_MS) {
                delete modelManagerWindowStates[instanceId];
                return;
            }
            if (state.active && state.visible && state.bounds) {
                visibleModelManagerStates.push(state);
            }
        });
        if (!visibleModelManagerStates.length) {
            modelManagerCachedModelClientBounds = null;
            if (!modelManagerOverlapHidden) return false;
            modelManagerOverlapHidden = false;
            setModelManagerOverlapModelHidden(false);
            return false;
        }
        const modelBounds = getModelManagerActiveModelScreenRect();
        const shouldHide = visibleModelManagerStates.some(function (state) {
            return modelManagerRectFullyCovers(state.bounds, modelBounds);
        });
        if (shouldHide === modelManagerOverlapHidden) return shouldHide;
        modelManagerOverlapHidden = shouldHide;
        setModelManagerOverlapModelHidden(shouldHide);
        if (!shouldHide) modelManagerCachedModelClientBounds = null;
        return shouldHide;
    }

    function scheduleModelManagerWindowOverlapRefresh(): void {
        if (modelManagerOverlapRefreshTimer) return;
        modelManagerOverlapRefreshTimer = rt.yuiGuideInterpageResources.setTimeout(function () {
            modelManagerOverlapRefreshTimer = 0;
            refreshModelManagerWindowOverlap();
        }, 100);
    }

    function handleModelManagerWindowState(message: Record<string, any> | null | undefined): void {
        if (!_isModelHostPage() || !message) return;
        const instanceId = String(message.instanceId || 'model-manager-window');
        if (message.active === false) {
            delete modelManagerWindowStates[instanceId];
        } else {
            modelManagerWindowStates[instanceId] = {
                active: true,
                visible: message.visible !== false,
                bounds: normalizeModelManagerScreenRect(message.bounds),
                updatedAt: Date.now()
            };
        }
        scheduleModelManagerWindowOverlapRefresh();
    }

    if (_isModelHostPage()) {
        rt.yuiGuideInterpageResources.setInterval(refreshModelManagerWindowOverlap, 500);
    }

    function applyTutorialChatIdentityOverride(payload?: Record<string, any>): void {
        const detail = payload || {};
        if (detail.active) {
            window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__ = {
                active: true,
                displayName: detail.displayName || 'YUI',
                avatarDataUrl: detail.avatarDataUrl || '',
                modelType: detail.modelType || ''
            };
            window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__ = detail.displayName || 'YUI';
            if (window.appChatAvatar && typeof window.appChatAvatar.setTutorialAvatarOverride === 'function') {
                window.appChatAvatar.setTutorialAvatarOverride(detail.avatarDataUrl || '', detail.modelType || '');
            } else {
                window.__nekoPendingTutorialChatIdentity = {
                    active: true,
                    avatarDataUrl: detail.avatarDataUrl || '',
                    modelType: detail.modelType || ''
                };
            }
        } else {
            delete window.__NEKO_TUTORIAL_CHAT_IDENTITY_OVERRIDE__;
            delete window.__NEKO_TUTORIAL_ASSISTANT_NAME_OVERRIDE__;
            if (window.appChatAvatar && typeof window.appChatAvatar.clearTutorialAvatarOverride === 'function') {
                window.appChatAvatar.clearTutorialAvatarOverride();
            } else {
                window.__nekoPendingTutorialChatIdentity = { active: false };
            }
        }
        window.dispatchEvent(new CustomEvent('neko:tutorial-chat-identity-changed', {
            detail: {
                active: !!detail.active,
                displayName: detail.displayName || '',
                avatarDataUrl: detail.avatarDataUrl || '',
                modelType: detail.modelType || ''
            }
        }));
    }

    // =====================================================================
    // Overlay cleanup helpers
    // =====================================================================

    /**
     * Remove Live2D overlay UI elements (floating buttons, lock icon, etc.)
     */
    function cleanupLive2DOverlayUI(): void {
        const { adapter, manager: live2dManager } = getAvatarRuntime('live2d');
        adapter?.cleanupUI?.();

        if (live2dManager) {
            if (live2dManager._lockIconTicker && live2dManager.pixi_app?.ticker) {
                try {
                    live2dManager.pixi_app.ticker.remove(live2dManager._lockIconTicker);
                } catch (_) {
                    // ignore
                }
                live2dManager._lockIconTicker = null;
            }
            if (live2dManager._floatingButtonsTicker && live2dManager.pixi_app?.ticker) {
                try {
                    live2dManager.pixi_app.ticker.remove(live2dManager._floatingButtonsTicker);
                } catch (_) {
                    // ignore
                }
                live2dManager._floatingButtonsTicker = null;
            }
            if (live2dManager._floatingButtonsResizeHandler) {
                window.removeEventListener('resize', live2dManager._floatingButtonsResizeHandler);
                live2dManager._floatingButtonsResizeHandler = null;
            }
            if (live2dManager.tutorialProtectionTimer) {
                clearInterval(live2dManager.tutorialProtectionTimer);
                live2dManager.tutorialProtectionTimer = null;
            }
            live2dManager._floatingButtonsContainer = null;
            live2dManager._returnButtonContainer = null;
            live2dManager._lockIconElement = null;
        }

        document.querySelectorAll('#live2d-floating-buttons, #live2d-lock-icon, #live2d-return-button-container')
            .forEach(function (el) {
                if (window._removeNekoFloatingButtonsElement) {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    }

    /**
     * Remove VRM overlay UI elements.
     */
    function cleanupVRMOverlayUI(): void {
        const { adapter, manager } = getAvatarRuntime('vrm');
        if (typeof adapter?.cleanupUI === 'function') return adapter.cleanupUI();
        if (typeof manager?.cleanupUI === 'function') {
            manager.cleanupUI();
            return;
        }
        document.querySelectorAll('#vrm-floating-buttons, #vrm-lock-icon, #vrm-return-button-container')
            .forEach(function (el) {
                if (window._removeNekoFloatingButtonsElement) {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    }

    /**
     * Remove MMD overlay UI elements.
     */
    function cleanupMMDOverlayUI(): void {
        const { adapter, manager } = getAvatarRuntime('mmd');
        if (typeof adapter?.cleanupUI === 'function') return adapter.cleanupUI();
        if (typeof manager?.cleanupFloatingButtons === 'function') {
            manager.cleanupFloatingButtons();
            return;
        }
        document.querySelectorAll('#mmd-floating-buttons, #mmd-lock-icon, #mmd-return-button-container')
            .forEach(function (el) {
                if (window._removeNekoFloatingButtonsElement) {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    }

    function cleanupPNGTuberOverlayUI(): void {
        // The PNGTuber adapter calls this fallback when no manager owns the UI.
        const { manager } = getAvatarRuntime('pngtuber');
        if (typeof manager?.cleanupFloatingButtons === 'function') {
            manager.cleanupFloatingButtons();
            return;
        }
        document.querySelectorAll('#pngtuber-floating-buttons, #pngtuber-lock-icon, #pngtuber-return-button-container')
            .forEach(function (el) {
                if (window._removeNekoFloatingButtonsElement) {
                    window._removeNekoFloatingButtonsElement(el);
                } else {
                    el.remove();
                }
            });
    }

    function markMMDCanvasLoadingSession(canvas: HTMLElement | null, loadingSessionId: string): void {
        if (!canvas) return;
        canvas.dataset.mmdLoadingSessionId = String(loadingSessionId);
        canvas.style.visibility = 'hidden';
        canvas.style.pointerEvents = 'none';
    }

    function restoreMMDCanvasForLoadingSession(canvas: HTMLElement | null, loadingSessionId: string): boolean {
        if (!canvas) return false;
        if (canvas.dataset.mmdLoadingSessionId !== String(loadingSessionId)) {
            return false;
        }
        delete canvas.dataset.mmdLoadingSessionId;
        canvas.style.visibility = 'visible';
        canvas.style.pointerEvents = 'auto';
        return true;
    }

    function isMMDLoadingSessionActive(canvas: HTMLElement | null, loadingSessionId: string): boolean {
        return !!canvas && canvas.dataset.mmdLoadingSessionId === String(loadingSessionId);
    }

    function clearMMDCanvasLoadingSession(canvas: HTMLElement | null): void {
        if (!canvas) return;
        delete canvas.dataset.mmdLoadingSessionId;
        canvas.style.visibility = 'hidden';
        canvas.style.pointerEvents = 'none';
    }

    // =====================================================================
    // Shared: memory-edited session reset logic
    // =====================================================================

    /**
     * Common handler for memory_edited events (used by both BroadcastChannel
     * and postMessage code paths).
     */
    async function handleMemoryEdited(catgirlName?: string, options: { silent?: boolean } = {}): Promise<void> {
        console.log(
            window.t?.('console.memoryEditedRefreshContext'),
            catgirlName
        );

        // Was the user in voice mode before the edit?
        const wasRecording = rt.S?.isRecording;

        // Stop current mic capture
        if (rt.S?.isRecording && typeof window.stopMicCapture === 'function') {
            window.stopMicCapture({ normalEnd: false });
        }

        // Tell backend to drop old context
        if (rt.S?.socket && rt.S.socket.readyState === WebSocket.OPEN) {
            rt.S.socket.send(JSON.stringify({ action: 'end_session' }));
            console.log('[Memory] 已向后端发送 end_session');
        }

        // Reset text session so next message reloads context
        if (rt.S?.isTextSessionActive) {
            rt.S.isTextSessionActive = false;
            console.log('[Memory] 文本会话已重置，下次发送将重新加载上下文');
        }

        // Stop any playing AI audio (wait for decoder reset to avoid races)
        if (typeof window.clearAudioQueue === 'function') {
            try {
                await window.clearAudioQueue();
            } catch (e) {
                console.error('[Memory] clearAudioQueue 失败:', e);
            }
        }

        // If was in voice mode, wait for session teardown then re-connect
        if (wasRecording) {
            if (!options.silent && typeof window.showStatusToast === 'function') {
                window.showStatusToast(
                    window.t ? window.t('memory.refreshingContext') : '正在刷新上下文...',
                    3000
                );
            }
            // Wait for backend session to fully end
            await new Promise<void>(function (resolve) { setTimeout(resolve, 1500); });
            // Trigger full startup flow via SessionControlStore
            try {
                if (window.nekoSessionControl && typeof window.nekoSessionControl.startVoice === 'function') {
                    window.nekoSessionControl.startVoice({ reason: 'memory-edited-reconnect' });
                }
            } catch (e) {
                console.error('[Memory] 自动重连语音失败:', e);
            }
        } else if (!options.silent && typeof window.showStatusToast === 'function') {
            window.showStatusToast(
                window.t ? window.t('memory.refreshed') : '记忆已更新，下次对话将使用新记忆',
                4000
            );
        }
    }

    // =====================================================================
    // Model hot-reload
    // =====================================================================

    /**
     * Capability check: does the current page host the full model UI?
     * index.html (served at / and /{lanlan_name}) has live2d-container,
     * vrm-container AND mmd-container. Other pages (chat, subtitle, etc.)
     * lack the complete set and must not run model reload / hide / show.
     */
    function _isModelHostPage(): boolean {
        return !!(document.getElementById('live2d-container')
              && document.getElementById('vrm-container')
              && document.getElementById('mmd-container'));
    }

    async function _waitForLive2DManagerIdle(timeoutMs: number): Promise<void> {
        let manager = getAvatarRuntime('live2d').manager;
        if (!manager || !manager._isLoadingModel) {
            return;
        }

        const waitMs = Number.isFinite(timeoutMs) && timeoutMs > 0 ? timeoutMs : 30000;
        const startedAt = Date.now();
        console.log('[Model] Live2D 模型仍在加载，等待空闲后继续热切换');

        while (manager && manager._isLoadingModel) {
            if (Date.now() - startedAt >= waitMs) {
                console.warn('[Model] 等待 Live2D 模型加载空闲超时，继续尝试热切换');
                return;
            }
            await new Promise<void>(function (resolve) {
                setTimeout(resolve, 80);
            });
            manager = getAvatarRuntime('live2d').manager;
        }
    }

    /**
     * Handle model hot-swap triggered from another tab (model_manager).
     *
     * Concurrency-safe: if a reload is already in flight, the new request
     * is queued and executed once the current one finishes.
     */
    async function handleModelReload(
        targetCharacterName?: string,
        reloadOptions?: Record<string, any>,
    ): Promise<any> {
        const normalizedTargetCharacterName = targetCharacterName || '';
        const normalizedReloadOptions = reloadOptions || {};
        const temporaryConfig = normalizedReloadOptions.temporaryConfig && typeof normalizedReloadOptions.temporaryConfig === 'object'
            ? normalizedReloadOptions.temporaryConfig
            : null;
        const suppressToast = !!normalizedReloadOptions.suppressToast;
        const skipIdleRestore = !!normalizedReloadOptions.skipIdleRestore;
        const skipPersistentExpressions = !!normalizedReloadOptions.skipPersistentExpressions;
        const deferRevealPrepared = !!normalizedReloadOptions.deferRevealPrepared;
        const throwOnError = !!normalizedReloadOptions.throwOnError;
        const currentSwitchAttempt = window.appState?._switchAttemptCounter || 0;
        const reloadKey = JSON.stringify({
            lanlan_name: normalizedTargetCharacterName,
            temporaryConfig: temporaryConfig || null,
            skipIdleRestore: skipIdleRestore,
            skipPersistentExpressions: skipPersistentExpressions,
            deferRevealPrepared: deferRevealPrepared,
            preservePreviousUntilLoaded: !!normalizedReloadOptions.preservePreviousUntilLoaded,
            switchAttempt: normalizedReloadOptions.preservePreviousUntilLoaded ? currentSwitchAttempt : null
        });

        if (window._lastModelReloadKey === reloadKey && Date.now() - (window._lastModelReloadAt || 0) < 1000) {
            console.log('[Model] 忽略短时间内重复的模型重载请求');
            return window._lastModelReloadResult;
        }

        // 只有承载完整模型 UI 的页面才处理重载；Chat 等子窗口缺少渲染容器，
        // 执行会导致异常并弹出误导性的"模型切换失败"toast。
        if (!_isModelHostPage()) {
            console.log('[Model] 当前页面无模型容器，跳过模型重载');
            return;
        }

        // If the message targets a different character, ignore it
        const currentCharacterName = window.lanlan_config?.lanlan_name || '';
        if (normalizedTargetCharacterName && currentCharacterName && normalizedTargetCharacterName !== currentCharacterName) {
            console.log('[Model] 忽略来自其它角色的模型重载请求:', {
                targetCharacterName: normalizedTargetCharacterName,
                currentCharacterName: currentCharacterName
            });
            return;
        }

        // Concurrency: wait if another reload is in-flight
        if (window._modelReloadInFlight) {
            console.log('[Model] 模型重载已在进行中，等待完成后重试');
            if (window._modelReloadKey === reloadKey) {
                console.log('[Model] 模型重载已在进行，复用当前重载请求');
                return window._modelReloadPromise;
            }
            console.log('[Model] 模型重载已在进行，记录最后一次不同的重载请求');
            let pendingResolve!: (value: any) => void;
            let pendingReject!: (reason?: any) => void;
            const pendingPromise = new Promise(function (resolve, reject) {
                pendingResolve = resolve;
                pendingReject = reject;
            });
            if (window._pendingModelReload && typeof window._pendingModelReload.resolve === 'function') {
                window._pendingModelReload.resolve(false);
            }
            window._pendingModelReload = {
                targetCharacterName: normalizedTargetCharacterName,
                reloadOptions: normalizedReloadOptions,
                isCurrentRole: function () {
                    return !normalizedReloadOptions.preservePreviousUntilLoaded ||
                        (!window.appState?.isSwitchingCatgirl &&
                            (window.appState?._switchAttemptCounter || 0) === currentSwitchAttempt &&
                            (window.lanlan_config?.lanlan_name || '') === currentCharacterName);
                },
                resolve: pendingResolve,
                reject: pendingReject
            };
            return pendingPromise;
        }

        // Mark in-flight and advance monotonic generation so concurrent background
        // checks (e.g. checkAndLoadVRM) detect completed reloads even after
        // _modelReloadInFlight returns to false.
        window._modelReloadInFlight = true;
        const currentReloadGeneration = (Number(window._modelReloadGeneration) || 0) + 1;
        window._modelReloadGeneration = currentReloadGeneration;
        window._modelReloadKey = reloadKey;
        window._pendingModelReload = null;

        let resolveReload!: (value: any) => void;
        window._modelReloadPromise = new Promise(function (resolve) {
            resolveReload = resolve;
        });

        console.log('[Model] 开始热切换模型');
        let mmdRequestSessionId = '';
        let activeMmdLoadingSessionId = '';
        let reloadSucceeded = false;
        let preparedLive2DModel: any = null;
        let oldModelType = window.lanlan_config?.model_type || 'live2d';
        let oldLive3dSubType = (window.lanlan_config?.live3d_sub_type || '').toLowerCase();
        const reloadHost = window.AvatarRuntimeHost;
        const initialReloadHostToken = reloadHost?.getSwitchToken?.() ?? null;
        let ownedHostToken = initialReloadHostToken;
        type ReloadTarget = { kind: AvatarKind; adapter: any; manager: any; model?: any; loadToken?: number };
        const reload: { target?: ReloadTarget; dispatchToken?: number } = {};
        const previousLighting = window.lanlan_config?.lighting;
        const previousPaths = { cubism4Model: window.cubism4Model, vrmModel: window.vrmModel, mmdModel: window.mmdModel };
        const superseded = new Error('model_reload_superseded');

        let otherAvatarsPaused = false;
        function pauseOtherAvatars(target: AvatarKind): void {
            otherAvatarsPaused = true;
            for (const kind of avatarKinds) {
                if (kind === target) continue;
                hideAvatarSurface(kind);
                setAvatarRendering(kind, false);
                const { manager } = getAvatarRuntime(kind);
                if (kind === 'live2d') manager?.pixi_app?.renderer?.clear?.();
                if (kind === 'vrm') manager?.renderer?.clear?.();
                if (kind === 'pngtuber') manager?.hide?.();
            }
        }

        function reloadStillOwned(): boolean {
            if (window.appState?.isSwitchingCatgirl
                || (window.appState?._switchAttemptCounter || 0) !== currentSwitchAttempt
                || (window.lanlan_config?.lanlan_name || '') !== currentCharacterName
                || window._modelReloadGeneration !== currentReloadGeneration
                || window.AvatarRuntimeHost !== reloadHost
                || (ownedHostToken !== null && reloadHost?.getSwitchToken?.() !== ownedHostToken)) return false;
            if (!reload.target) return true;
            const { kind, adapter, manager, loadToken, model } = reload.target;
            const current = getAvatarRuntime(kind);
            const activeToken = manager._activeLoadToken;
            return current.adapter === adapter && current.manager === manager && !manager._isDisposed
                && (loadToken === undefined || activeToken === loadToken
                    || (reload.dispatchToken !== undefined && activeToken === reload.dispatchToken))
                && (model === undefined || manager.currentModel === model);
        }

        function assertReloadOwner(): void {
            if (!reloadStillOwned()) throw superseded;
        }

        function bindReloadTarget(kind: AvatarKind): any {
            // A cold initializer may have published its own startup activation.
            const meta = reloadHost?.getActiveMeta?.();
            if (meta?.source === kind + '-init' && reloadHost.getActiveKind?.() === kind) {
                ownedHostToken = reloadHost.getSwitchToken?.() ?? ownedHostToken;
            }
            assertReloadOwner();
            const { adapter, manager } = getAvatarRuntime(kind);
            if (!manager || manager._isDisposed) throw new Error(kind + ' manager unavailable');
            reload.target = { kind, adapter, manager, loadToken: manager._activeLoadToken };
            return manager;
        }

        // MMD checks ownership both before incrementing the token and inside
        // core.loadModel, before the first await. All three managers increment
        // once on entry. A second increment belongs to a reentrant load.
        function trackModelLoad(start: () => Promise<any>): Promise<any> {
            assertReloadOwner();
            const target = reload.target!;
            if (target.loadToken !== undefined) reload.dispatchToken = target.loadToken + 1;
            try {
                return start();
            } finally {
                const token = target.manager._activeLoadToken;
                if (target.loadToken === undefined || token === reload.dispatchToken) target.loadToken = token;
                delete reload.dispatchToken;
            }
        }

        function confirmModelLoad(result: any): void {
            assertReloadOwner();
            if (result === null) throw superseded;
            const target = reload.target!;
            target.model = target.manager.currentModel;
        }
        let typeChanged = false;

        function ensureLive2DRenderActive(reason?: string): void {
            try {
                const preserveAvatarCornerPeekOpacity = window.nekoYuiGuideAvatarCornerPeekActive === true;
                const { manager } = getAvatarRuntime('live2d');
                const app = manager && manager.pixi_app;
                const ticker = app && app.ticker;
                const currentModel = manager && typeof manager.getCurrentModel === 'function'
                    ? manager.getCurrentModel()
                    : manager && manager.currentModel;

                if (currentModel) {
                    currentModel.visible = true;
                    if (!preserveAvatarCornerPeekOpacity) {
                        currentModel.alpha = 1;
                    }
                    if (currentModel.renderable !== undefined) {
                        currentModel.renderable = true;
                    }
                }
                if (app && app.stage) {
                    app.stage.visible = true;
                    if (!preserveAvatarCornerPeekOpacity) {
                        app.stage.alpha = 1;
                    }
                    if (app.stage.renderable !== undefined) {
                        app.stage.renderable = true;
                    }
                }
                if (ticker) {
                    if (!ticker.started && typeof ticker.start === 'function') {
                        ticker.start();
                    }
                    if (typeof ticker.update === 'function') {
                        ticker.update();
                    }
                }
                if (app && app.renderer && typeof app.renderer.render === 'function' && app.stage) {
                    app.renderer.render(app.stage);
                }
            } catch (error) {
                console.warn('[Model] Live2D render activation failed:', reason || 'unknown', error);
            }
        }

        function scheduleLive2DRenderActivation(reason?: string): void {
            [80, 300].forEach(function (delayMs) {
                window.setTimeout(function () {
                    if (reloadStillOwned() && !isMainUIHiddenByModelManager()) {
                        ensureLive2DRenderActive((reason || 'model-reload-live2d') + ':delay-' + delayMs);
                    }
                }, delayMs);
            });
        }

        try {
            // 1. Re-fetch page config, or use a caller-provided temporary runtime config.
            const nameForConfig = normalizedTargetCharacterName || currentCharacterName;
            let data: Record<string, any>;
            if (temporaryConfig) {
                data = Object.assign({ success: true }, temporaryConfig);
            } else {
                const pageConfigUrl = nameForConfig
                    ? '/api/config/page_config?lanlan_name=' + encodeURIComponent(nameForConfig)
                    : '/api/config/page_config';
                const response = await fetch(pageConfigUrl);
                data = await response.json();
            }

            if (data.success) {
                let newModelPath = data.model_path || '';
                const newModelType = (data.model_type || 'live2d').toLowerCase();
                const live3dSubType = (data.live3d_sub_type || '').toLowerCase();
                const targetKind = reloadHost?.normalizeAvatarKind?.(newModelType, live3dSubType)
                    ?? (newModelType === 'live3d' ? (live3dSubType === 'mmd' ? 'mmd' : 'vrm') : newModelType);
                oldModelType = window.lanlan_config?.model_type || 'live2d';
                const oldEffectiveBeforeReload = oldModelType === 'live3d'
                    ? ((window.lanlan_config?.live3d_sub_type || '').toLowerCase() || 'vrm')
                    : oldModelType;
                const hostSwitchedToNewKindDuringFetch = (() => {
                    if (window.AvatarRuntimeHost !== reloadHost) return true;
                    if (initialReloadHostToken === null || reloadHost.getSwitchToken() === initialReloadHostToken) return false;
                    // Startup may finish marking the previous or requested renderer during the fetch.
                    return [reloadHost.getLatestRequestedKind?.(), reloadHost.getActiveKind?.()]
                        .some(kind => kind && kind !== targetKind && kind !== oldEffectiveBeforeReload);
                })();
                if (newModelType === 'pngtuber' && (
                    window.appState?.isSwitchingCatgirl
                    || (window.appState?._switchAttemptCounter || 0) !== currentSwitchAttempt
                    || (currentCharacterName && (window.lanlan_config?.lanlan_name || '') !== currentCharacterName)
                    || (Number(window._modelReloadGeneration) || 0) !== currentReloadGeneration
                    || hostSwitchedToNewKindDuringFetch
                )) {
                    console.log('[Model] PNGTuber 热重载在拉取配置期间已过期，跳过配置覆写与卸载');
                    return false;
                }
                if (newModelType !== 'pngtuber') {
                    if (!hostSwitchedToNewKindDuringFetch && reloadHost?.getActiveMeta?.()?.source?.endsWith?.('-init')) {
                        ownedHostToken = reloadHost.getSwitchToken?.() ?? ownedHostToken;
                    }
                    assertReloadOwner();
                }
                if (normalizedReloadOptions.preservePreviousUntilLoaded && newModelType === 'live2d' && newModelPath) {
                    if (!window.Live2DModel || typeof window.Live2DModel.from !== 'function') throw new Error('live2d_loader_unavailable');
                    preparedLive2DModel = await window.Live2DModel.from(newModelPath, { autoFocus: false });
                    if (window.appState?.isSwitchingCatgirl ||
                        (window.appState?._switchAttemptCounter || 0) !== currentSwitchAttempt ||
                        (window.lanlan_config?.lanlan_name || '') !== currentCharacterName) throw new Error('model_role_changed');
                    assertReloadOwner();
                }
                const nextLighting = (temporaryConfig && !Object.prototype.hasOwnProperty.call(data, 'lighting'))
                    ? (window.lanlan_config?.lighting || null)
                    : ((data.lighting && typeof data.lighting === 'object')
                        ? Object.assign({}, data.lighting)
                        : null);

                window.lanlan_config = window.lanlan_config || {};
                if (newModelType !== 'pngtuber') {
                    window.lanlan_config.lighting = nextLighting;
                }

                console.log('[Model] 模型切换:', {
                    oldType: oldModelType,
                    newType: newModelType,
                    newPath: newModelPath
                });

                // Empty model path -> fall back to default for VRM/Live3D-VRM
                if (!newModelPath) {
                    if (targetKind === 'vrm') {
                        newModelPath = '/static/vrm/sister1.0.vrm';
                        console.info('[Model] VRM模型路径为空，使用默认模型:', newModelPath);
                    } else {
                        console.warn('[Model] 模型路径为空，仍然执行模型类型切换');
                    }
                }

                // Cross-type switch: clean up the old overlay
                oldLive3dSubType = (window.lanlan_config?.live3d_sub_type || '').toLowerCase();
                typeChanged = oldModelType !== newModelType ||
                    (newModelType === 'live3d' && oldLive3dSubType !== live3dSubType);

                // 提前更新 config，防止异步间隙中其他代码基于过时类型重建按钮
                if (typeChanged && window.lanlan_config) {
                    window.lanlan_config.model_type = newModelType;
                    window.lanlan_config.live3d_sub_type = live3dSubType;
                }

                if (typeChanged) {
                    if (oldEffectiveBeforeReload === 'live2d') cleanupLive2DOverlayUI();
                    if (oldEffectiveBeforeReload === 'vrm') cleanupVRMOverlayUI();
                    if (oldEffectiveBeforeReload === 'mmd') cleanupMMDOverlayUI();
                    if (oldModelType === 'pngtuber') {
                        cleanupPNGTuberOverlayUI();
                        const oldPngtuberContainer = document.getElementById('pngtuber-container');
                        if (oldPngtuberContainer) {
                            oldPngtuberContainer.style.display = 'none';
                            oldPngtuberContainer.style.visibility = 'hidden';
                            oldPngtuberContainer.classList.add('hidden');
                            oldPngtuberContainer.style.pointerEvents = 'none';
                        }
                    }
                }

                // 3. Switch based on model type
                if (targetKind === 'vrm') {
                    window.vrmModel = newModelPath;
                    window.cubism4Model = '';

                    pauseOtherAvatars('vrm');

                    // Show & reload VRM
                    console.log('[Model] 加载 VRM 模型:', newModelPath);
                    const vrmContainer = document.getElementById('vrm-container');
                    if (vrmContainer) {
                        vrmContainer.classList.remove('hidden');
                        vrmContainer.style.display = 'block';
                        vrmContainer.style.visibility = 'visible';
                        vrmContainer.style.removeProperty('pointer-events');
                    }

                    const vrmCanvas = document.getElementById('vrm-canvas');
                    if (vrmCanvas) {
                        vrmCanvas.style.visibility = 'visible';
                        if (vrmCanvas.style.pointerEvents === 'none') vrmCanvas.style.removeProperty('pointer-events');
                    }

                    // Ensure VRM manager is initialised
                    if (!getAvatarRuntime('vrm').manager) {
                        console.log('[Model] VRM 管理器未初始化，等待初始化完成');
                        if (typeof initVRMModel === 'function') {
                            await initVRMModel();
                        } else if (typeof window.initVRMModel === 'function') {
                            await window.initVRMModel();
                        }
                    }

                    // Load the new model
                    {
                        const vrmManager = bindReloadTarget('vrm');
                        {
                            const vrmContainerEl = document.getElementById('vrm-container');
                            if (vrmContainerEl && !vrmContainerEl.querySelector('canvas')) {
                                const newCanvas = document.createElement('canvas');
                                newCanvas.id = 'vrm-canvas';
                                vrmContainerEl.appendChild(newCanvas);
                            }
                        }
                        await vrmManager.initThreeJS('vrm-canvas', 'vrm-container', nextLighting);
                        assertReloadOwner();

                        // 停止旧的待机轮换
                        if (typeof window._stopVrmIdleRotation === 'function') window._stopVrmIdleRotation();
                        if (typeof window._stopMmdIdleRotation === 'function') window._stopMmdIdleRotation();

                        let vrmIdleList: any[] = [];
                        window.lanlan_config.vrmIdleAnimation = '';
                        window.lanlan_config.vrmIdleAnimations = [];
                        if (nameForConfig) {
                            try {
                                const charResVrm = await fetch('/api/characters');
                                if (charResVrm.ok) {
                                    const charDataVrm = await charResVrm.json();
                                    const catDataVrm = charDataVrm?.['猫娘']?.[nameForConfig];
                                    const rawVrmIdle = catDataVrm?._reserved?.avatar?.vrm?.idle_animation
                                                  || catDataVrm?.idle_animation
                                                  || catDataVrm?.idleAnimations
                                                  || catDataVrm?.idleAnimation;
                                    vrmIdleList = Array.isArray(rawVrmIdle) ? rawVrmIdle : (rawVrmIdle ? [rawVrmIdle] : []);
                                }
                            } catch (e) {
                                console.warn('[Model] 获取VRM待机动作列表失败:', e);
                            }
                        }

                        assertReloadOwner();
                        window.lanlan_config.vrmIdleAnimation = vrmIdleList[0] || '';
                        window.lanlan_config.vrmIdleAnimations = vrmIdleList;
                        const loading = trackModelLoad(() => vrmManager.loadModel(newModelPath));
                        confirmModelLoad(await loading);

                        // 启动待机动作轮换（多个动作时自动切换）
                        if (vrmIdleList.length > 0 && typeof window._startVrmIdleRotation === 'function') {
                            window._startVrmIdleRotation(vrmIdleList);
                        }

                        // 重新应用打光/曝光/描边；若角色未保存自定义光照，则回退到默认值，避免沿用上一个角色的灯光状态。
                        const effectiveLighting = window.lanlan_config?.lighting || window.VRM_DEFAULT_LIGHTING || null;
                        if (effectiveLighting && typeof window.applyVRMLighting === 'function') {
                            window.applyVRMLighting(effectiveLighting, vrmManager);
                            if (typeof window.applyVRMOutlineWidth === 'function') {
                                const currentModelRef = vrmManager.currentModel;
                                const outlineScale = effectiveLighting.outlineWidthScale;
                                requestAnimationFrame(function () {
                                    if (!reloadStillOwned() || vrmManager.currentModel !== currentModelRef) {
                                        return;
                                    }
                                    if (outlineScale !== undefined) {
                                        window.applyVRMOutlineWidth?.(outlineScale, vrmManager);
                                    }
                                });
                            }
                        }

                        startAvatarUiLoop(vrmManager);
                    }
                } else if (targetKind === 'mmd') {
                    // MMD mode (Live3D sub-type)
                    window.cubism4Model = '';
                    window.vrmModel = '';

                    pauseOtherAvatars('mmd');

                    // Show MMD container
                    console.log('[Model] 加载 MMD 模型:', newModelPath);
                    const mmdContainerShow = document.getElementById('mmd-container');
                    if (mmdContainerShow) {
                        mmdContainerShow.classList.remove('hidden');
                        mmdContainerShow.style.display = 'block';
                        mmdContainerShow.style.visibility = 'visible';
                        mmdContainerShow.style.removeProperty('pointer-events');
                    }
                    const mmdCanvasShow = document.getElementById('mmd-canvas');
                    const loadingSessionId = window._createMMDLoadingSessionId
                        ? window._createMMDLoadingSessionId('mmd-interpage')
                        : `mmd-interpage-${Date.now()}`;
                    if (mmdCanvasShow) {
                        // 先隐藏 canvas，避免旧帧或加载中的模型透过半透明 overlay 露出。
                        markMMDCanvasLoadingSession(mmdCanvasShow, loadingSessionId);
                    }
                    activeMMDReloadCanvasSessionId = loadingSessionId;
                    mmdRequestSessionId = loadingSessionId;
                    activeMmdLoadingSessionId = loadingSessionId;
                    window.MMDLoadingOverlay?.begin?.(loadingSessionId, { stage: 'engine' });

                    // Ensure MMD manager is initialised
                    if (!getAvatarRuntime('mmd').manager) {
                        const init = typeof initMMDModel === 'function' ? initMMDModel : window.initMMDModel;
                        if (!await init?.()) throw new Error('MMD 管理器初始化失败');
                    }
                    {
                        const mmdManager = bindReloadTarget('mmd');
                        let savedSettings: any = null;
                        try {
                            window.MMDLoadingOverlay?.update?.(loadingSessionId, { stage: 'settings' });
                            const settingsRes = await fetch('/api/characters/catgirl/' + encodeURIComponent(nameForConfig) + '/mmd_settings');
                            const settingsData = await settingsRes.json();
                            if (settingsData.success && settingsData.settings) {
                                savedSettings = settingsData.settings;
                            }
                        } catch (settingsErr) {
                            console.warn('[Model] 获取MMD设置失败:', settingsErr);
                        }
                        assertReloadOwner();
                        if (savedSettings?.physics?.enabled != null) mmdManager.enablePhysics = !!savedSettings.physics.enabled;
                        if (typeof window._stopVrmIdleRotation === 'function') window._stopVrmIdleRotation();
                        if (typeof window._stopMmdIdleRotation === 'function') window._stopMmdIdleRotation();

                        window.MMDLoadingOverlay?.update?.(loadingSessionId, { stage: 'model' });
                        const loading = trackModelLoad(() => mmdManager.loadModel(newModelPath, {
                            loadingSessionId, ownsLoad: reloadStillOwned
                        }));
                        confirmModelLoad(await loading);

                        if (savedSettings) {
                            mmdManager.applySettings(savedSettings);
                        }

                        if (nameForConfig) {
                            try {
                                const charRes = await fetch('/api/characters');
                                if (charRes.ok) {
                                    const charData = await charRes.json();
                                    const catData = charData?.['猫娘']?.[nameForConfig];
                                    const rawMmdIdle = catData?._reserved?.avatar?.mmd?.idle_animation
                                                  || catData?.mmd_idle_animations
                                                  || catData?.mmd_idle_animation;
                                    const idleList = Array.isArray(rawMmdIdle) ? rawMmdIdle : (rawMmdIdle ? [rawMmdIdle] : []);
                                    if (idleList.length > 0) {
                                        try {
                                            assertReloadOwner();
                                            window.MMDLoadingOverlay?.update?.(loadingSessionId, { stage: 'idle' });
                                            await mmdManager.loadAnimation(idleList[0]);
                                            assertReloadOwner();
                                            mmdManager.playAnimation();
                                            console.log('[Model] 已播放待机动作:', idleList[0]);
                                            if (typeof window._startMmdIdleRotation === 'function') {
                                                window._startMmdIdleRotation(idleList);
                                            }
                                        } catch (idleErr) {
                                            if (idleErr === superseded) throw idleErr;
                                            console.warn('[Model] 播放待机动作失败:', idleErr);
                                        }
                                    }
                                }
                            } catch (idleErr) {
                                if (idleErr === superseded) throw idleErr;
                                console.warn('[Model] 获取角色待机动作失败:', idleErr);
                            }
                        }
                        assertReloadOwner();
                        window.MMDLoadingOverlay?.update?.(loadingSessionId, { stage: 'done' });
                        if (window._waitForMMDRenderFrame) {
                            await window._waitForMMDRenderFrame(mmdManager);
                            assertReloadOwner();
                        }
                        const mmdCanvasReady = document.getElementById('mmd-canvas');
                        if (mmdRequestSessionId === loadingSessionId && isMMDLoadingSessionActive(mmdCanvasReady, loadingSessionId)) {
                            window.MMDLoadingOverlay?.end?.(loadingSessionId);
                            restoreMMDCanvasForLoadingSession(mmdCanvasReady, loadingSessionId);
                            activeMMDReloadCanvasSessionId = '';
                            mmdRequestSessionId = '';
                            activeMmdLoadingSessionId = '';
                        }

                        startAvatarUiLoop(mmdManager);
                    }
                } else if (newModelType === 'pngtuber') {
                    const pngtuberConfig = (data.pngtuber && typeof data.pngtuber === 'object')
                        ? Object.assign({}, data.pngtuber)
                        : { idle_image: newModelPath };
                    if (typeof window.loadPNGTuberAvatar !== 'function') {
                        throw new Error('PNGTuber runtime not loaded');
                    }
                    const pngtuberResult: Record<string, any> = {};
                    const pngtuberLoadOptions: Record<string, any> = { resultTarget: pngtuberResult };
                    if (oldModelType === 'vrm' || (oldModelType === 'live3d' && oldLive3dSubType === 'vrm')) {
                        pngtuberLoadOptions.prevVrmConfig = {
                            modelType: oldModelType,
                            live3dSubType: oldLive3dSubType,
                            vrmModel: getAvatarRuntime('vrm').manager?.currentModel?.url || window.vrmModel || ''
                        };
                    }
                    const hostForPng = window.AvatarRuntimeHost;
                    const oldEffectiveKind = oldModelType === 'live3d' ? (oldLive3dSubType || 'vrm') : oldModelType;
                    const prePngHostToken = typeof hostForPng?.getSwitchToken === 'function'
                        ? hostForPng.getSwitchToken()
                        : null;
                    const getResultHostToken = (): number | null => (
                        typeof pngtuberResult.hostToken === 'number'
                            ? pngtuberResult.hostToken
                            : null
                    );
                    const hasPngOwnershipTransferred = (ownedPostLoadToken: number | null = null): boolean => {
                        if (window.AvatarRuntimeHost !== hostForPng || window.appState?.isSwitchingCatgirl) return true;
                        if ((window.appState?._switchAttemptCounter || 0) !== currentSwitchAttempt) return true;
                        if (currentCharacterName && (window.lanlan_config?.lanlan_name || '') !== currentCharacterName) return true;
                        if ((Number(window._modelReloadGeneration) || 0) !== currentReloadGeneration) return true;
                        if (window.lanlan_config && window.lanlan_config.model_type && window.lanlan_config.model_type !== 'pngtuber') {
                            return true;
                        }
                        const activeHostKind = typeof hostForPng?.getActiveKind === 'function'
                            ? (hostForPng.getActiveKind() || '')
                            : '';
                        if (activeHostKind && activeHostKind !== 'pngtuber' && activeHostKind !== oldEffectiveKind) {
                            return true;
                        }
                        const currentHostToken = typeof hostForPng?.getSwitchToken === 'function'
                            ? hostForPng.getSwitchToken()
                            : null;
                        if (ownedPostLoadToken !== null
                            && currentHostToken !== null
                            && currentHostToken !== ownedPostLoadToken) {
                            return true;
                        }
                        return false;
                    };
                    const restorePngModelTypeIfStillOwned = (ownedPostLoadToken: number | null = null): void => {
                        if (!typeChanged || !window.lanlan_config || window.lanlan_config.model_type !== 'pngtuber') {
                            return;
                        }
                        if (hasPngOwnershipTransferred(ownedPostLoadToken)) {
                            return;
                        }
                        const activeHostKind = typeof hostForPng?.getActiveKind === 'function'
                            ? (hostForPng.getActiveKind() || '')
                            : '';
                        const currentHostToken = typeof hostForPng?.getSwitchToken === 'function'
                            ? hostForPng.getSwitchToken()
                            : null;
                        if (activeHostKind === 'pngtuber'
                            && prePngHostToken !== null
                            && currentHostToken !== null
                            && currentHostToken !== prePngHostToken) {
                            return;
                        }
                        window.lanlan_config.model_type = oldModelType;
                        window.lanlan_config.live3d_sub_type = oldLive3dSubType || '';
                    };
                    const isPngReloadStale = (expectedPostLoadToken: number | null = null): boolean => {
                        if (hasPngOwnershipTransferred(expectedPostLoadToken)) return true;
                        const latestHostKind = typeof hostForPng?.getLatestRequestedKind === 'function'
                            ? hostForPng.getLatestRequestedKind()
                            : '';
                        if (latestHostKind && latestHostKind !== 'pngtuber') return true;
                        const activeHostKind = typeof hostForPng?.getActiveKind === 'function'
                            ? hostForPng.getActiveKind()
                            : '';
                        if (typeof hostForPng?.hasAdapter === 'function'
                            && hostForPng.hasAdapter('pngtuber')
                            && activeHostKind !== 'pngtuber') {
                            return true;
                        }
                        if (activeHostKind && activeHostKind !== 'pngtuber') return true;
                        if (expectedPostLoadToken !== null
                            && typeof hostForPng?.getSwitchToken === 'function'
                            && hostForPng.getSwitchToken() !== expectedPostLoadToken) {
                            return true;
                        }
                        return false;
                    };
                    try {
                        await window.loadPNGTuberAvatar(pngtuberConfig, pngtuberLoadOptions);
                    } catch (pngLoadErr) {
                        if (pngtuberResult.stale === true) {
                            restorePngModelTypeIfStillOwned(getResultHostToken());
                            console.log('[Model] PNGTuber 热重载在异常路径已过期，跳过配置覆写与旧模型卸载');
                            return false;
                        }
                        throw pngLoadErr;
                    }
                    if (pngtuberResult.stale === true) {
                        restorePngModelTypeIfStillOwned(getResultHostToken());
                        console.log('[Model] PNGTuber 热重载已过期，跳过配置覆写与旧模型卸载');
                        return false;
                    }
                    if (pngtuberResult.aborted === true) {
                        restorePngModelTypeIfStillOwned(getResultHostToken());
                        console.log('[Model] PNGTuber 热重载已中止，跳过提交与回滚:', pngtuberResult.reason || '');
                        return false;
                    }
                    if (pngtuberResult.mounted === false && pngtuberResult.reason === 'load-failed') {
                        throw new Error('PNGTuber model load failed');
                    }
                    const atomicPostLoadToken = getResultHostToken();
                    if (isPngReloadStale(atomicPostLoadToken)) {
                        restorePngModelTypeIfStillOwned(atomicPostLoadToken);
                        console.log('[Model] PNGTuber 热重载在加载完成后已被新切换取代，跳过配置覆写与旧模型卸载');
                        return false;
                    }

                    if (hostForPng && typeof hostForPng.unmountOthers === 'function') {
                        const postLoadHostToken = atomicPostLoadToken !== null
                            ? atomicPostLoadToken
                            : (typeof hostForPng.getSwitchToken === 'function'
                                ? hostForPng.getSwitchToken()
                                : null);
                        const unmountRes = hostForPng.unmountOthers('pngtuber', 'switch', {
                            forceAllOthers: false,
                            isStale: () => isPngReloadStale(postLoadHostToken)
                        });
                        const settledUnmount = (unmountRes && typeof unmountRes.then === 'function')
                            ? await unmountRes
                            : unmountRes;
                        if (settledUnmount?.stale || isPngReloadStale(postLoadHostToken)) {
                            restorePngModelTypeIfStillOwned(postLoadHostToken);
                            console.log('[Model] PNGTuber 卸载旧形象时已被新切换取代，跳过提交');
                            return false;
                        }
                    } else {
                        pauseOtherAvatars('pngtuber');
                    }
                    setAvatarRendering('pngtuber', true);
                    if (window.lanlan_config) {
                        window.lanlan_config.lighting = nextLighting;
                        window.lanlan_config.pngtuber = Object.assign({}, pngtuberConfig);
                    }
                    window.cubism4Model = '';
                    window.vrmModel = '';
                    window.mmdModel = '';
                } else {
                    // Live2D mode
                    window.cubism4Model = newModelPath;
                    window.vrmModel = '';

                    pauseOtherAvatars('live2d');
                    if (oldModelType !== 'pngtuber') cleanupPNGTuberOverlayUI();

                    // Show & reload Live2D
                    const live2dContainer2 = document.getElementById('live2d-container');
                    if (live2dContainer2) {
                        live2dContainer2.classList.remove('hidden');
                        live2dContainer2.style.display = 'block';
                        live2dContainer2.style.visibility = 'visible';
                        live2dContainer2.style.setProperty('pointer-events', 'none', 'important');
                    }
                    const live2dCanvas2 = document.getElementById('live2d-canvas');
                    if (live2dCanvas2) {
                        live2dCanvas2.style.visibility = 'visible';
                        live2dCanvas2.style.pointerEvents = 'auto';
                    }

                    if (newModelPath) {
                        console.log('[Model] 加载 Live2D 模型:', newModelPath);

                        // Ensure Live2D manager is initialised
                        if (!getAvatarRuntime('live2d').manager) {
                            console.log('[Model] Live2D 管理器未初始化，等待初始化完成');
                            if (temporaryConfig && typeof window.Live2DManager === 'function') {
                                window.live2dManager = new window.Live2DManager();
                            } else if (typeof initLive2DModel === 'function') {
                                await initLive2DModel();
                            } else if (typeof window.initLive2DModel === 'function') {
                                await window.initLive2DModel();
                            }
                        }

                        // Load the new model
                        {
                            const live2dManager = bindReloadTarget('live2d');
                            if (!live2dManager.pixi_app) {
                                let live2dCanvasEl = document.getElementById('live2d-canvas');
                                if (!live2dCanvasEl) {
                                    console.log('[Model] live2d-canvas 不存在，重新创建');
                                    live2dCanvasEl = document.createElement('canvas');
                                    live2dCanvasEl.id = 'live2d-canvas';
                                    const live2dContainerEl = document.getElementById('live2d-container');
                                    if (live2dContainerEl) {
                                        live2dContainerEl.appendChild(live2dCanvasEl);
                                    }
                                }
                                console.log('[Model] PIXI 应用未初始化，正在初始化...');
                                await live2dManager.initPIXI('live2d-canvas', 'live2d-container');
                                assertReloadOwner();
                            }
                            await _waitForLive2DManagerIdle(30000);

                            let modelPreferences: any = null;
                            try {
                                const preferences = await live2dManager.loadUserPreferences();
                                modelPreferences = preferences ? preferences.find(function (p: any) { return p && p.model_path === newModelPath; }) : null;
                            } catch (prefError) {
                                console.warn('[Model] 读取 Live2D 用户偏好失败，将继续加载模型:', prefError);
                            }
                            if (normalizedReloadOptions.preservePreviousUntilLoaded && (window.appState?.isSwitchingCatgirl ||
                                (window.appState?._switchAttemptCounter || 0) !== currentSwitchAttempt ||
                                (window.lanlan_config?.lanlan_name || '') !== currentCharacterName)) throw new Error('model_role_changed');

                            assertReloadOwner();
                            const loading = trackModelLoad(() => live2dManager.loadModel(newModelPath, {
                                preparedModel: preparedLive2DModel,
                                preservePreviousUntilLoaded: !!normalizedReloadOptions.preservePreviousUntilLoaded,
                                preferences: modelPreferences,
                                isMobile: typeof window.isMobileWidth === 'function' ? window.isMobileWidth() : (window.innerWidth <= 768),
                                suppressInitialIdle: skipIdleRestore,
                                suppressPersistentExpressions: skipPersistentExpressions
                            }));
                            confirmModelLoad(await loading);
                            preparedLive2DModel = null;
                            if (live2dContainer2) {
                                live2dContainer2.classList.remove('hidden');
                                live2dContainer2.style.display = 'block';
                                live2dContainer2.style.visibility = 'visible';
                                if (!deferRevealPrepared) {
                                    live2dContainer2.style.removeProperty('opacity');
                                }
                                live2dContainer2.style.setProperty('pointer-events', 'none', 'important');
                            }
                            if (live2dCanvas2) {
                                live2dCanvas2.style.display = 'block';
                                live2dCanvas2.style.visibility = 'visible';
                                if (!deferRevealPrepared) {
                                    live2dCanvas2.style.removeProperty('opacity');
                                }
                                live2dCanvas2.style.pointerEvents = 'auto';
                            }
                            if (window.lanlan_config) {
                                window.lanlan_config.model_type = newModelType;
                                window.lanlan_config.live3d_sub_type = live3dSubType;
                            }
                            if (!deferRevealPrepared && typeof window.showLive2d === 'function') {
                                window.showLive2d();
                            }
                            setAvatarRendering('live2d', true);
                            ensureLive2DRenderActive('model-reload-live2d');
                            scheduleLive2DRenderActivation('model-reload-live2d');

                            // Sync legacy global references
                            if (window.LanLan1) {
                                window.LanLan1.live2dModel = live2dManager.getCurrentModel();
                                window.LanLan1.currentModel = window.LanLan1.live2dModel;
                            }

                            if (!skipIdleRestore) {
                                restoreLive2DIdleAnimationOnMainPage();
                            }

                            if (typeof window.nekoRefreshLive2DTouchSet === 'function') {
                                window.nekoRefreshLive2DTouchSet({ forceRefetch: true, allowLive2DReload: true }).catch(function (touchSetError) {
                                    console.warn('[Model] 刷新触摸配置失败:', touchSetError);
                                });
                            }
                        }
                    } else {
                        console.warn('[Model] Live2D 模型路径为空，已切换容器但跳过模型加载');
                        window.showStatusToast?.(
                            window.t ? window.t('app.modelPathEmpty') : '模型路径为空',
                            2000
                        );
                    }
                }

                // The custom hot-load paths keep their preferences, physics and
                // preload logic. Only retire a previous runtime once this load
                // is known to have succeeded and still owns the target.
                const target = reload.target;
                if (target) {
                    assertReloadOwner();
                    if (target.kind !== 'live2d') setAvatarRendering(target.kind, true);
                    // Temporary previews must leave the previous renderer available for restoration.
                    if (target.adapter && !temporaryConfig && typeof reloadHost?.unmountOthers === 'function') {
                        try {
                            const result = reloadHost.unmountOthers(target.kind, 'switch', {
                                forceAllOthers: false,
                                isStale: () => !reloadStillOwned()
                            });
                            const settled = typeof result?.then === 'function' ? await result : result;
                            if (settled?.stale) throw superseded;
                        } catch (cleanupError) {
                            if (cleanupError === superseded) throw cleanupError;
                            // Other adapters may already have retired. Keep the loaded target.
                            console.warn('[Model] 旧形象清理失败:', cleanupError);
                        }
                        assertReloadOwner();
                    }
                    if (target.adapter && typeof reloadHost?.markActive === 'function') {
                        reloadHost.markActive(target.kind, { source: 'interpage-reload', modelPath: newModelPath });
                        ownedHostToken = reloadHost.getSwitchToken?.() ?? ownedHostToken;
                    }
                }

                // 4. Commit config only after successful switch
                if (window.lanlan_config) {
                    window.lanlan_config.model_type = newModelType;
                    window.lanlan_config.live3d_sub_type = live3dSubType;
                }
                window.__nekoTemporaryAvatarOverrideToken = (Number(window.__nekoTemporaryAvatarOverrideToken) || 0) + 1;
                window.__nekoTemporaryAvatarOverrideActive = Boolean(temporaryConfig);

                // 5. Success toast
                if (!suppressToast) {
                    window.showStatusToast?.(
                        window.t ? window.t('app.modelSwitched') : '模型已切换',
                        2000
                    );
                }
                reloadSucceeded = true;
            } else {
                console.error('[Model] 获取页面配置失败:', data.error);
                if (!suppressToast) {
                    window.showStatusToast?.(
                        window.t ? window.t('app.modelSwitchFailed') : '模型切换失败',
                        3000
                    );
                }
                if (throwOnError) {
                    throw new Error(data.error || 'page_config_failed');
                }
            }
            return reloadSucceeded;
        } catch (error: any) {
            const stale = error === superseded || error?.name === 'LoadSuperseded'
                || ((typeChanged || reload.target) && !reloadStillOwned());
            if (activeMmdLoadingSessionId) {
                if (stale) window.MMDLoadingOverlay?.end?.(activeMmdLoadingSessionId);
                else window.MMDLoadingOverlay?.fail?.(activeMmdLoadingSessionId, { detail: error?.message || String(error) });
                const failedMmdCanvas = document.getElementById('mmd-canvas');
                if (isMMDLoadingSessionActive(failedMmdCanvas, activeMmdLoadingSessionId)) {
                    clearMMDCanvasLoadingSession(failedMmdCanvas);
                }
                if (mmdRequestSessionId === activeMmdLoadingSessionId) {
                    mmdRequestSessionId = '';
                }
                if (activeMMDReloadCanvasSessionId === activeMmdLoadingSessionId) {
                    activeMMDReloadCanvasSessionId = '';
                }
                activeMmdLoadingSessionId = '';
            }
            if (stale) {
                if (throwOnError && error?.message === 'model_role_changed') throw error;
                return false;
            }
            console.error('[Model] 模型热切换失败:', error);
            if (reloadStillOwned()) {
                Object.assign(window, previousPaths);
                if (window.lanlan_config) window.lanlan_config.lighting = previousLighting;
                // PNGTuber handles its own rollback before handing presentation to us.
                if (typeChanged && otherAvatarsPaused && !isMainUIHiddenByModelManager()) {
                    deferredMainUIShowAfterModelReload ??= {};
                }
            }
            const canRestoreModelConfig = !normalizedReloadOptions.preservePreviousUntilLoaded ||
                (!window.appState?.isSwitchingCatgirl &&
                    (window.appState?._switchAttemptCounter || 0) === currentSwitchAttempt &&
                    (window.lanlan_config?.lanlan_name || '') === currentCharacterName);
            if (typeChanged && window.lanlan_config && canRestoreModelConfig) {
                window.lanlan_config.model_type = oldModelType;
                window.lanlan_config.live3d_sub_type = oldLive3dSubType || '';
                console.warn('[Model] 已回滚 config:', { model_type: oldModelType, live3d_sub_type: oldLive3dSubType });
            }
            if (typeChanged && oldModelType === 'pngtuber' && canRestoreModelConfig) {
                try {
                    if (window.lanlan_config && window.lanlan_config.pngtuber && typeof window.loadPNGTuberAvatar === 'function') {
                        await window.loadPNGTuberAvatar(window.lanlan_config.pngtuber);
                    } else {
                        getAvatarRuntime('pngtuber').manager?.show?.();
                    }
                    const restoredPngtuberContainer = document.getElementById('pngtuber-container');
                    if (restoredPngtuberContainer) {
                        restoredPngtuberContainer.classList.remove('hidden');
                        restoredPngtuberContainer.style.display = 'block';
                        restoredPngtuberContainer.style.visibility = 'visible';
                        restoredPngtuberContainer.style.pointerEvents = 'none';
                        const restoredPngtuberImage = restoredPngtuberContainer.querySelector('.pngtuber-image') as HTMLElement | null;
                        if (restoredPngtuberImage) {
                            restoredPngtuberImage.style.visibility = 'visible';
                            restoredPngtuberImage.style.pointerEvents = 'auto';
                        }
                    }
                } catch (restoreError) {
                    console.warn('[Model] PNGTuber restore after failed switch failed:', restoreError);
                }
            }
            if (!suppressToast) {
                window.showStatusToast?.(
                    window.t ? window.t('app.modelSwitchFailed') : '模型切换失败',
                    3000
                );
            }
            if (throwOnError) {
                throw error;
            }
            return false;
        } finally {
            if (preparedLive2DModel && reload.target?.manager?.currentModel !== preparedLive2DModel
                && getAvatarRuntime('live2d').manager?.currentModel !== preparedLive2DModel) {
                try {
                    preparedLive2DModel.destroy({ children: true });
                } catch (destroyError) {
                    console.warn('[Model] 清理未使用的预加载模型失败:', destroyError);
                }
            }
            // Clear in-flight flag
            window._modelReloadInFlight = false;
            activeMMDReloadCanvasSessionId = '';
            if (reloadSucceeded) {
                window._lastModelReloadKey = reloadKey;
                window._lastModelReloadAt = Date.now();
                window._lastModelReloadResult = true;
                invalidateModelManagerOverlapBounds();
            } else {
                window._lastModelReloadResult = false;
            }
            window._modelReloadKey = '';
            resolveReload(window._lastModelReloadResult);

            if (isMainUIHiddenByModelManager()) {
                console.log('[Model] 主界面处于模型管理隐藏状态，模型重载完成后重新隐藏 UI');
                handleHideMainUI({ preserveHiddenState: true });
                deferredMainUIShowAfterModelReload = null;
            } else if (deferredMainUIShowAfterModelReload) {
                const deferredShowOptions = deferredMainUIShowAfterModelReload;
                deferredMainUIShowAfterModelReload = null;
                console.log('[Model] 执行热重载期间延后的主界面恢复');
                handleShowMainUI(deferredShowOptions);
            }

            const pendingReload: any = window._pendingModelReload;
            if (pendingReload) {
                console.log('[Model] 执行待处理的模型重载请求');
                window._pendingModelReload = null;
                setTimeout(function () {
                    if (!pendingReload.isCurrentRole()) {
                        pendingReload.resolve(false);
                        return;
                    }
                    handleModelReload(pendingReload.targetCharacterName, pendingReload.reloadOptions)
                        .then(function (result) {
                            if (typeof pendingReload.resolve === 'function') pendingReload.resolve(result);
                        })
                        .catch(function (error) {
                            if (typeof pendingReload.reject === 'function') pendingReload.reject(error);
                        });
                }, 100);
            }
        }
    }

    async function handleReloadModelParametersMessage(
        message: Record<string, any> | null | undefined,
    ): Promise<boolean> {
        const { manager } = getAvatarRuntime('live2d');
        if (!manager || typeof manager.reloadModelParameters !== 'function') {
            await handleModelReload(message && message.lanlan_name);
            return false;
        }

        const model = manager.currentModel;
        const internalModel = model?.internalModel;
        const coreModel = internalModel?.coreModel;
        const modelPath = manager._lastLoadedModelPath;
        const modelName = manager.modelName;
        const reloadSequence = manager._parameterReloadSequence;
        const configRevision = manager._parameterConfigRevision;

        try {
            const result = await manager.reloadModelParameters({
                model_name: message && message.model_name,
                model_path: message && message.model_path
            });
            if (result && (result.reason === 'model_mismatch' || result.reason === 'superseded')) {
                console.log('[Live2D] 忽略已被接管的参数热刷新消息');
                return false;
            }
            return !!(result && result.applied);
        } catch (error: any) {
            if (getAvatarRuntime('live2d').manager !== manager || manager.currentModel !== model ||
                model?.internalModel !== internalModel || internalModel?.coreModel !== coreModel ||
                manager._lastLoadedModelPath !== modelPath || manager.modelName !== modelName) {
                return false;
            }
            const ticket = error && error._parameterReloadTicket;
            if (ticket && typeof manager._getParameterReloadTicketStatus === 'function') {
                if (manager._getParameterReloadTicketStatus(ticket) !== 'active') return false;
            } else if (manager._parameterReloadSequence !== reloadSequence ||
                manager._parameterConfigRevision !== configRevision) {
                return false;
            }
            console.warn('[Live2D] 参数轻量热刷新失败，降级为完整模型重载:', error);
            await handleModelReload(message && message.lanlan_name);
            return false;
        }
    }

    /**
     * [HACK/WORKAROUND] 动态向已加载的 Live2D 模型实例注入动作组。
     * 注意：这里直接修改了 pixi-live2d-display SDK 的内部私有/只读数据结构。
     */
    function _injectMotionGroupSafely(live2dModel: any, groupName: string, motionFiles: string[]): boolean {
        if (!live2dModel || !live2dModel.internalModel || !live2dModel.internalModel.motionManager) {
            console.warn('[_injectMotionGroup] 模型结构不完整，注入失败');
            return false;
        }

        const internalModel = live2dModel.internalModel;
        const motionManager = internalModel.motionManager;
        const motionsList = motionFiles.map(file => ({ File: file }));

        try {
            console.debug(`[_injectMotionGroup] 正在向内部结构注入动作组: ${groupName}`);

            if (!motionManager.definitions) motionManager.definitions = {};
            motionManager.definitions[groupName] = motionsList;

            if (!motionManager.motionGroups) motionManager.motionGroups = {};
            if (!motionManager.motionGroups[groupName]) motionManager.motionGroups[groupName] = [];

            if (!internalModel.settings) internalModel.settings = {};
            if (!internalModel.settings.motions) internalModel.settings.motions = {};
            internalModel.settings.motions[groupName] = motionsList;

            if (!live2dModel.fileReferences) live2dModel.fileReferences = {};
            if (!live2dModel.fileReferences.Motions) live2dModel.fileReferences.Motions = {};
            live2dModel.fileReferences.Motions[groupName] = motionsList;

            console.debug('[_injectMotionGroup] 注入完成');
            return true;
        } catch (err) {
            console.error('[_injectMotionGroup] 篡改 SDK 内部结构时崩溃，可能是 SDK 已升级:', err);
            return false;
        }
    }

    async function restoreLive2DIdleAnimationOnMainPage(
        options: { shouldContinue?: () => boolean } = {},
    ): Promise<void> {
        try {
            const shouldContinue = options && typeof options.shouldContinue === 'function'
                ? options.shouldContinue
                : null;
            const { manager: expectedManager } = getAvatarRuntime('live2d');
            const expectedModel = expectedManager?.getCurrentModel();
            const restoreSequence = (expectedManager?._idleAnimationRestoreSequence || 0) + 1;
            if (expectedManager) expectedManager._idleAnimationRestoreSequence = restoreSequence;
            const canContinue = () => {
                if (getAvatarRuntime('live2d').manager !== expectedManager || expectedManager?.getCurrentModel() !== expectedModel) return false;
                if (expectedManager && expectedManager._idleAnimationRestoreSequence !== restoreSequence) return false;
                if (!shouldContinue) return true;
                try {
                    return shouldContinue() !== false;
                } catch (guardError) {
                    console.warn('[Live2D Main] 待机动作恢复 guard 失败，跳过恢复:', guardError);
                    return false;
                }
            };

            const initialCharacterName = window.lanlan_config?.lanlan_name;
            if (!initialCharacterName) {
                console.log('[Live2D Main] 没有 lanlan_name，跳过恢复待机动作');
                return;
            }
            if (!canContinue()) {
                console.log('[Live2D Main] 待机动作恢复已被新的交互取消');
                return;
            }

            const response = await fetch('/api/characters');
            const data = await response.json();

            if (window.lanlan_config?.lanlan_name !== initialCharacterName) return;
            if (!canContinue()) {
                console.log('[Live2D Main] 待机动作恢复已被新的交互取消');
                return;
            }

            const charData = data['猫娘']?.[initialCharacterName];
            const hasOwn = (obj: any, key: string) => !!obj && Object.prototype.hasOwnProperty.call(obj, key);
            const reservedLive2D = charData?._reserved?.avatar?.live2d;
            const avatarLive2D = charData?.avatar?.live2d;
            let live2dIdleAnimation: any;
            let hasExplicitIdleAnimation = false;
            if (hasOwn(reservedLive2D, 'idle_animation')) {
                live2dIdleAnimation = reservedLive2D.idle_animation;
                hasExplicitIdleAnimation = true;
            } else if (hasOwn(charData, 'live2d_idle_animation')) {
                live2dIdleAnimation = charData.live2d_idle_animation;
                hasExplicitIdleAnimation = true;
            } else if (hasOwn(avatarLive2D, 'idle_animation')) {
                live2dIdleAnimation = avatarLive2D.idle_animation;
                hasExplicitIdleAnimation = true;
            }
            const live2dModelName = charData?.live2d;
            const workshopFilesUrl = window.Live2DManager?.workshopModelFilesUrl?.(expectedManager?._lastLoadedModelPath);

            if (!workshopFilesUrl && !live2dModelName) {
                console.log('[Live2D Main] 没有模型名称');
                return;
            }

            let modelFilesData: any;
            try {
                const filesResponse = await fetch(workshopFilesUrl || '/api/live2d/model_files/' + encodeURIComponent(live2dModelName));
                modelFilesData = await filesResponse.json();
            } catch (e) {
                console.warn('[Live2D Main] 获取模型文件列表失败:', e);
                return;
            }

            if (window.lanlan_config?.lanlan_name !== initialCharacterName) return;
            if (!canContinue()) {
                console.log('[Live2D Main] 待机动作恢复已被新的交互取消');
                return;
            }

            const motionFiles = modelFilesData?.motion_files || [];
            if (!live2dIdleAnimation) {
                if (hasExplicitIdleAnimation) {
                    if (expectedManager) expectedManager._userIdleAnimations = [];
                    console.log('[Live2D Main] 待机动作已明确清空');
                    return;
                }
                if (motionFiles.length === 1) {
                    const singleMotion = typeof motionFiles[0] === 'string' ? motionFiles[0].trim() : '';
                    if (!singleMotion) {
                        console.log('[Live2D Main] 唯一的 motion 文件名为空，跳过恢复');
                        return;
                    }
                    live2dIdleAnimation = singleMotion;
                    console.log('[Live2D Main] 没有保存的待机动作，使用唯一 motion 作为默认待机动作:', live2dIdleAnimation);
                } else {
                    if (expectedManager) expectedManager._userIdleAnimations = [];
                    console.log('[Live2D Main] 没有保存的待机动作');
                    return;
                }
            }

            console.log('[Live2D Main] 开始恢复待机动作:', live2dIdleAnimation);

            const motionIndex = motionFiles.indexOf(live2dIdleAnimation);
            if (motionIndex < 0) {
                if (expectedManager) expectedManager._userIdleAnimations = [];
                console.log('[Live2D Main] 待机动作不在当前模型的动作列表中:', live2dIdleAnimation);
                return;
            }

            const { manager: live2dManager } = getAvatarRuntime('live2d');
            const live2dModel = live2dManager?.getCurrentModel();
            if (!live2dModel) {
                console.log('[Live2D Main] Live2D 模型未加载，跳过恢复');
                return;
            }

            const internalModel = live2dModel.internalModel;
            if (!internalModel?.motionManager) {
                console.log('[Live2D Main] motionManager 不存在');
                return;
            }

            const motionManager = internalModel.motionManager;
            const groupName = 'PreviewAll';

            const injectSuccess = _injectMotionGroupSafely(live2dModel, groupName, motionFiles);
            if (!injectSuccess) {
                console.log('[Live2D Main] 注入动作组失败，跳过动作恢复');
                return;
            }

            await motionManager.loadMotion(groupName, motionIndex);

            if (window.lanlan_config?.lanlan_name !== initialCharacterName || live2dManager?.getCurrentModel() !== live2dModel) {
                console.log('[Live2D Main] 模型或角色已切换，中止待机动作播放');
                return;
            }
            if (!canContinue()) {
                console.log('[Live2D Main] 待机动作恢复已被新的交互取消');
                return;
            }

            live2dManager._userIdleAnimations = [live2dIdleAnimation];
            // 没保存过、只是因为模型只有一个动作才用它：不算用户选的（表情层据此决定停不停它）
            live2dManager._userIdleAutoPicked = !hasExplicitIdleAnimation;

            const motionInstance = motionManager.motionGroups?.[groupName]?.[motionIndex];
            if (motionInstance) {
                if (typeof motionInstance.setIsLoop === 'function') {
                    motionInstance.setIsLoop(true);
                } else if (motionInstance._loop !== undefined) {
                    motionInstance._loop = true;
                }
            }

            if (live2dManager.hasActiveActionMotion(live2dModel)
                || live2dManager.hasActiveTransientExpression?.(live2dModel)) return;
            const motionState = motionManager.state;
            if (
                (Number(motionState?.currentPriority || 0) === 1 || motionState?.reservedIdleGroup !== undefined)
                && typeof motionManager.stopAllMotions === 'function'
            ) {
                motionManager.stopAllMotions();
            }
            const started = await live2dModel.motion(groupName, motionIndex, 1);
            if (started) {
                console.log('[Live2D Main] 已恢复待机动作并循环播放:', live2dIdleAnimation);
            }
        } catch (error) {
            console.error('[Live2D Main] 恢复待机动作失败:', error);
        }
    }

    // 暴露给全局作用域，供 live2d-init.js 调用
    window.restoreLive2DIdleAnimationOnMainPage = restoreLive2DIdleAnimationOnMainPage;

    // =====================================================================
    // Hide / Show main UI (called when entering/leaving model manager)
    // =====================================================================

    /**
     * Hide main-page model rendering (entering model manager).
     */
    function handleHideMainUI(options?: Record<string, any>): void {
        if (!_isModelHostPage()) return;
        const normalizedOptions = options || {};
        const skipHiddenStateUpdate = normalizedOptions.skipHiddenStateUpdate || normalizedOptions.preserveHiddenState;
        if (!skipHiddenStateUpdate) {
            mainUIHideOwners[getMainUIHideOwner(normalizedOptions)] = true;
            setMainUIHiddenByModelManager(true);
        }
        console.log('[UI] 隐藏主界面并暂停渲染');

        try {
            for (const kind of avatarKinds) {
                const canvas = document.getElementById(kind + '-canvas');
                const preserveLoading = kind === 'mmd' && !!activeMMDReloadCanvasSessionId
                    && canvas?.dataset.mmdLoadingSessionId === activeMMDReloadCanvasSessionId;
                hideAvatarSurface(kind, preserveLoading);
                setAvatarRendering(kind, false);
                if (kind !== 'vrm' && kind !== 'mmd') continue;
                const { manager } = getAvatarRuntime(kind);
                if (manager?._uiUpdateLoopId != null) {
                    cancelAnimationFrame(manager._uiUpdateLoopId);
                    manager._uiUpdateLoopId = null;
                }
                if (manager?._uiLoopIdleTimeout) {
                    clearTimeout(manager._uiLoopIdleTimeout);
                    manager._uiLoopIdleTimeout = null;
                }
            }

            document.querySelectorAll<HTMLElement>(
                '#live2d-floating-buttons, #vrm-floating-buttons, #mmd-floating-buttons, #pngtuber-floating-buttons, ' +
                '#live2d-lock-icon, #vrm-lock-icon, #mmd-lock-icon, #pngtuber-lock-icon, ' +
                '#live2d-return-button-container, #vrm-return-button-container, #mmd-return-button-container, #pngtuber-return-button-container'
            ).forEach(function (el) {
                if (!el.dataset.nekoPreHideDisplay) {
                    const isFloatingButtons = !!(el.id && /-floating-buttons$/.test(el.id));
                    let computedDisplay = '';
                    try {
                        computedDisplay = window.getComputedStyle(el).display || '';
                    } catch (_) {}
                    el.dataset.nekoPreHideDisplay = isFloatingButtons && !el.style.display && computedDisplay === 'none'
                        ? 'flex'
                        : (computedDisplay && computedDisplay !== 'none'
                            ? computedDisplay
                            : (el.style.display || 'none'));
                }
                el.style.display = 'none';
            });
        } catch (error) {
            console.error('[UI] 隐藏主界面失败:', error);
        }
    }

    /**
     * Show main-page model rendering (returning to main page).
     */
    function handleShowMainUI(options?: Record<string, any>): void {
        if (!_isModelHostPage()) return;
        const normalizedOptions = options || {};
        delete mainUIHideOwners[getMainUIHideOwner(normalizedOptions)];
        if (hasMainUIHideOwner()) return;
        setMainUIHiddenByModelManager(false);
        if (window._modelReloadInFlight) {
            console.log('[UI] 模型重载进行中，跳过显示主界面（避免覆盖正在切换的容器）');
            deferredMainUIShowAfterModelReload = Object.assign({}, normalizedOptions);
            return;
        }
        console.log('[UI] 显示主界面并恢复渲染');

        try {
            const currentModelType = window.lanlan_config?.model_type || 'live2d';
            const activeUiPrefix: AvatarKind = window.AvatarRuntimeHost?.forActive?.((adapter: any) => adapter.kind)
                ?? (currentModelType === 'pngtuber' ? 'pngtuber'
                    : currentModelType === 'live3d' ? (window.lanlan_config?.live3d_sub_type?.toLowerCase() === 'mmd' ? 'mmd' : 'vrm')
                    : currentModelType === 'mmd' ? 'mmd' : currentModelType === 'vrm' ? 'vrm' : 'live2d');

            function hideInactiveAvatarRuntime(prefix: AvatarKind): void {
                hideAvatarSurface(prefix, true);
                if (prefix === 'pngtuber') {
                    getAvatarRuntime(prefix).manager?.hide?.();
                    cleanupPNGTuberOverlayUI();
                    const pngtuberContainerToHide = document.getElementById('pngtuber-container');
                    if (pngtuberContainerToHide) {
                        pngtuberContainerToHide.style.display = 'none';
                        pngtuberContainerToHide.style.visibility = 'hidden';
                        pngtuberContainerToHide.classList.add('hidden');
                        pngtuberContainerToHide.style.pointerEvents = 'none';
                    }
                    const pngtuberImageToHide = pngtuberContainerToHide
                        ? (pngtuberContainerToHide.querySelector('.pngtuber-image') as HTMLElement | null)
                        : null;
                    if (pngtuberImageToHide) {
                        pngtuberImageToHide.style.visibility = 'hidden';
                        pngtuberImageToHide.style.pointerEvents = 'none';
                    }
                }
                document.querySelectorAll<HTMLElement>('#' + prefix + '-floating-buttons, #' + prefix + '-lock-icon, #' + prefix + '-return-button-container')
                    .forEach(function (el) {
                        el.style.display = 'none';
                        el.style.visibility = 'hidden';
                        el.style.opacity = '0';
                        delete el.dataset.nekoPreHideDisplay;
                    });
            }

            avatarKinds.forEach(function (prefix) {
                if (prefix !== activeUiPrefix) hideInactiveAvatarRuntime(prefix);
            });
            console.log('[UI] 当前模型类型:', currentModelType);

            if (activeUiPrefix === 'vrm' || activeUiPrefix === 'mmd') {
                const container = document.getElementById(activeUiPrefix + '-container');
                if (container) {
                    container.style.display = 'block';
                    container.classList.remove('hidden');
                }
                const canvas = document.getElementById(activeUiPrefix + '-canvas');
                if (canvas && !canvas.dataset.mmdLoadingSessionId) {
                    canvas.style.visibility = 'visible';
                    if (activeUiPrefix === 'mmd') canvas.style.pointerEvents = 'auto';
                    else if (canvas.style.pointerEvents === 'none') canvas.style.removeProperty('pointer-events');
                }
                setAvatarRendering(activeUiPrefix, true);
                startAvatarUiLoop(getAvatarRuntime(activeUiPrefix).manager);
            } else if (activeUiPrefix === 'pngtuber') {
                const pngtuberContainer = document.getElementById('pngtuber-container');
                if (pngtuberContainer) {
                    pngtuberContainer.style.display = 'block';
                    pngtuberContainer.style.visibility = 'visible';
                    pngtuberContainer.classList.remove('hidden');
                    pngtuberContainer.style.pointerEvents = 'none';
                }
                const pngtuberImage = pngtuberContainer
                    ? (pngtuberContainer.querySelector('.pngtuber-image') as HTMLElement | null)
                    : null;
                if (pngtuberImage) {
                    pngtuberImage.style.visibility = 'visible';
                    pngtuberImage.style.pointerEvents = 'auto';
                }
                const { manager } = getAvatarRuntime('pngtuber');
                if (typeof manager?.show === 'function') manager.show();
                setAvatarRendering('pngtuber', true);
            } else {
                const live2dContainer = document.getElementById('live2d-container');
                if (live2dContainer) {
                    live2dContainer.style.display = 'block';
                    live2dContainer.classList.remove('hidden');
                    console.log('[UI] Live2D 容器已显示，display:', live2dContainer.style.display);
                }

                const live2dCanvas = document.getElementById('live2d-canvas');
                if (live2dCanvas) {
                    live2dCanvas.style.visibility = 'visible';
                    live2dCanvas.style.pointerEvents = 'auto';
                    console.log('[UI] Live2D canvas 已显示，visibility:', live2dCanvas.style.visibility);
                }

                setAvatarRendering('live2d', true);
            }

            const restoringFloatingEls = Array.from(document.querySelectorAll<HTMLElement>(
                '#live2d-floating-buttons, #vrm-floating-buttons, #mmd-floating-buttons, #pngtuber-floating-buttons, ' +
                '#live2d-lock-icon, #vrm-lock-icon, #mmd-lock-icon, #pngtuber-lock-icon'
            )).filter(function (el) {
                return el && el.id && el.id.indexOf(activeUiPrefix + '-') === 0;
            });
            const hiddenFloatingButtonEls: HTMLElement[] = [];
            restoringFloatingEls.forEach(function (el) {
                const restoreDisplay = el.dataset.nekoPreHideDisplay || '';
                const isFloatingButtons = !!(el.id && /-floating-buttons$/.test(el.id));
                if (restoreDisplay && restoreDisplay !== 'none') {
                    if (isFloatingButtons) {
                        el.style.visibility = 'hidden';
                        hiddenFloatingButtonEls.push(el);
                    }
                    el.style.display = isFloatingButtons ? 'flex' : restoreDisplay;
                }
                delete el.dataset.nekoPreHideDisplay;
            });
            if (hiddenFloatingButtonEls.length > 0) {
                requestAnimationFrame(function () {
                    requestAnimationFrame(function () {
                        hiddenFloatingButtonEls.forEach(function (el) {
                            if (!el || !el.isConnected || el.style.display === 'none') return;
                            el.style.removeProperty('visibility');
                        });
                    });
                });
            }
            document.querySelectorAll<HTMLElement>(
                '#live2d-return-button-container, #vrm-return-button-container, #mmd-return-button-container, #pngtuber-return-button-container'
            ).forEach(function (el) {
                if (!el || !el.id || el.id.indexOf(activeUiPrefix + '-') !== 0) {
                    if (el) el.style.display = 'none';
                    return;
                }
                if (!el.getAttribute('data-neko-return-visible')) {
                    el.style.display = 'none';
                }
            });
            if (window.__nekoDeferredVrmCheckAfterMainUIShow && typeof window.checkAndLoadVRM === 'function') {
                // 不提前清除标记：由 checkAndLoadVRM 在越过 _modelReloadInFlight / _isVRMLoading
                // 并实际接手非隐藏检查后清除，防止在途重载或锁冲突导致补跑丢失。
                Promise.resolve(window.checkAndLoadVRM()).catch(function (vrmErr) {
                    console.warn('[UI] 解除隐藏后补跑 VRM 检查失败:', vrmErr);
                });
            }
        } catch (error) {
            console.error('[UI] 显示主界面失败:', error);
        }
    }

    rt.getCrossWindowBus = getCrossWindowBus;
    rt.isElectronCrossWindowBusActive = isElectronCrossWindowBusActive;
    rt.createAppInterpageScopedResources = createAppInterpageScopedResources;
    rt.isDuplicateMessage = isDuplicateMessage;
    rt.getYuiGuideBridgeMessageTimestamp = getYuiGuideBridgeMessageTimestamp;
    rt.shouldBypassYuiGuideMessageDedup = shouldBypassYuiGuideMessageDedup;
    rt.isHighVolumeBroadcastChannelAction = isHighVolumeBroadcastChannelAction;
    rt.isMainUIHiddenByModelManager = isMainUIHiddenByModelManager;
    rt.handleModelManagerWindowState = handleModelManagerWindowState;
    rt.applyTutorialChatIdentityOverride = applyTutorialChatIdentityOverride;
    rt.cleanupLive2DOverlayUI = cleanupLive2DOverlayUI;
    rt.cleanupVRMOverlayUI = cleanupVRMOverlayUI;
    rt.cleanupMMDOverlayUI = cleanupMMDOverlayUI;
    rt.cleanupPNGTuberOverlayUI = cleanupPNGTuberOverlayUI;
    rt.handleMemoryEdited = handleMemoryEdited;
    rt.handleModelReload = handleModelReload;
    rt.handleReloadModelParametersMessage = handleReloadModelParametersMessage;
    rt.handleHideMainUI = handleHideMainUI;
    rt.handleShowMainUI = handleShowMainUI;
}
