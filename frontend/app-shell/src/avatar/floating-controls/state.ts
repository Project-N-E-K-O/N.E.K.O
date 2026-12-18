/**
 * frontend/app-shell/src/avatar/floating-controls/state.ts
 * Shared mutable cross-module runtime state and lazy resource-derived constants
 * for `avatar-ui-buttons-base`.
 *
 * Strictly zero top-level side effects: no `window`, `document`, `storage`,
 * timers, or resource registry lookups occur at module evaluation time.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import type { NekoIconsApi } from '../../foundation/neko-icons-types';

declare global {
    interface Window {
        APP_VERSION?: string;
        AvatarButtonMixin?: any;
        NekoCatIdlePresentation?: any;
        NekoCatMindActionProviders?: any;
        NekoCatMindContract?: any;
        NekoCatMindYarnObservationAdapter?: any;
        NekoIcons?: NekoIconsApi;
        NekoSevenDayTutorialState?: any;
        __NEKO_IDLE_RETURN_DRAG_DEBUG?: any;
        __nekoAvatarOrbPopupMarkersInstalled?: boolean;
        __nekoIdleReturnPresentationBridgeBound?: boolean;
        _cleanupNekoFloatingButtonsEntrance?: any;
        clearAvatarSidePanelHoverState?: any;
        computerUseNeedsCaptureStream?: any;
        electronScreen?: any;
        getNekoYuiGuideLockIconMaxTop?: any;
        getSfxGain?: any;
        isMicMuted?: any;
        isNekoShortcutBlockedByTutorial?: any;
        isNekoYuiGuideFloatingToolbarSuppressed?: any;
        isNekoYuiGuideLockSpotlightSafeAreaActive?: any;
        nekoAgentButton?: any;
        nekoCommunityEntry?: any;
        nekoIdleCat1Playground?: any;
        nekoIdleCatAudio?: any;
        nekoYuiGuideFloatingToolbarSuppressed?: boolean;
        nekoYuiGuideLockSpotlightSafeAreaActive?: boolean;
        nekoYuiGuideLockSpotlightSafeAreaBottomPx?: number;
        toggleMicMute?: any;
        toggleScreenShare?: any;
        universalTutorialManager?: any;
        AgentHUD?: any;
    }
}

export interface DesktopChatMinimizedState {
    minimized: boolean;
    screenRect: any;
    updatedAt: number;
    sourceUpdatedAt: number;
    lifecycleSequence: number;
    lifecycleTerminal: boolean;
    expandedRecent: boolean;
}

export interface DesktopCompactSurfaceState {
    visible: boolean;
    screenRect: any;
    updatedAt: number;
    sourceUpdatedAt: number;
    lifecycleSequence: number;
    lifecycleTerminal: boolean;
}

export interface SleepSoundTierEntry {
    readonly srcs: readonly string[];
    readonly volume: number;
}

export interface AvatarBaseSharedState {
    // Viewport bounds cached by idle-playground and exposed via core/playground getters
    playgroundViewportBottomPx: number | null;
    playgroundViewportTopPx: number | null;
    playgroundViewportLeftPx: number | null;
    playgroundViewportRightPx: number | null;
    playgroundViewportBottomRefreshSeq: number;

    // Cross-file counters & image caches
    catMindActionRunSequence: number;
    thoughtBubblePopPreloadImage: any;
    catMindRestChanged: (() => void) | null;

    // Cross-file desktop chat & compact surface tracking
    desktopChatMinimizedState: DesktopChatMinimizedState;
    desktopCompactSurfaceState: DesktopCompactSurfaceState;
    desktopChatPairMoveLastDispatchAt: number;
    desktopChatPairMoveLastDispatchSignature: string;
    compactSurfaceDragging: boolean;
    compactSurfaceSettleTimer: any;

    // Lazily populated inside initCore() after cat-resource-registry is ready
    rapidDragAssetUrl: string;
    returnDragAssetUrlsByTier: Readonly<Record<string, readonly string[]>>;
    playgroundAirAssetUrl: string;
    playAssetUrl: string;
    sleepSoundByTier: Readonly<Record<string, SleepSoundTierEntry>>;
    returnAssetVersion: string;
}

export function createInitialDesktopChatMinimizedState(): DesktopChatMinimizedState {
    return {
        minimized: false,
        screenRect: null,
        updatedAt: 0,
        sourceUpdatedAt: 0,
        lifecycleSequence: 0,
        lifecycleTerminal: false,
        expandedRecent: false,
    };
}

export function createInitialDesktopCompactSurfaceState(): DesktopCompactSurfaceState {
    return {
        visible: false,
        screenRect: null,
        updatedAt: 0,
        sourceUpdatedAt: 0,
        lifecycleSequence: 0,
        lifecycleTerminal: false,
    };
}

export const avatarBaseState: AvatarBaseSharedState = {
    playgroundViewportBottomPx: null,
    playgroundViewportTopPx: null,
    playgroundViewportLeftPx: null,
    playgroundViewportRightPx: null,
    playgroundViewportBottomRefreshSeq: 0,
    catMindActionRunSequence: 0,
    thoughtBubblePopPreloadImage: null,
    catMindRestChanged: null,
    desktopChatMinimizedState: createInitialDesktopChatMinimizedState(),
    desktopCompactSurfaceState: createInitialDesktopCompactSurfaceState(),
    desktopChatPairMoveLastDispatchAt: 0,
    desktopChatPairMoveLastDispatchSignature: '',
    compactSurfaceDragging: false,
    compactSurfaceSettleTimer: 0,
    rapidDragAssetUrl: '',
    returnDragAssetUrlsByTier: Object.freeze({}),
    playgroundAirAssetUrl: '',
    playAssetUrl: '',
    sleepSoundByTier: Object.freeze({}),
    returnAssetVersion: '',
};

/**
 * Resolve the live `window.NekoCatResourceRegistry` without reading `window`
 * during top-level module evaluation.
 */
export function getCatResourceRegistry(): any {
    if (typeof window === 'undefined') return undefined;
    return window.NekoCatResourceRegistry;
}
