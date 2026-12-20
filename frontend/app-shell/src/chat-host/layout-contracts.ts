import type { ChatSurfaceMode } from '@neko/shared-contracts';
import type { ChatSurfaceBounds, CompactChatState } from '@neko/shared-contracts/chat-surface-protocol';
import type { ChatMessage, PowerDetailRef } from '../chat/adapter-contracts';
import type { CompactResize, SurfaceRect } from './host-contracts';

type Position = Pick<SurfaceRect, 'left' | 'top'>;
export type CompactSize = Pick<SurfaceRect, 'width' | 'height'> & { heightMeasured?: boolean };
export type ScreenRect = Required<SurfaceRect>;
export interface CompactLayout {
    surface: ScreenRect;
    surfaceScreenRect: ScreenRect | null;
    ball: ScreenRect | null;
    workArea: ScreenRect | null;
    windowBounds: (ChatSurfaceBounds & ScreenRect) | null;
    compactChoicePlacement: 'above' | 'below' | null;
}
type SurfaceTransition = {
    owner?: string;
    source?: string;
    reason?: string;
    preservePosition?: boolean;
    skipShellCollapseAnimation?: boolean;
    skipShellExpandAnimation?: boolean;
    forceReconcile?: boolean;
    fromCompactMinimizeButton?: boolean;
    desktopBallAlreadyTakenOver?: boolean;
};

export interface LayoutState {
    BUNDLE_SRC: string;
    STORAGE_LEFT_KEY: string;
    STORAGE_TOP_KEY: string;
    STORAGE_WIDTH_KEY: string;
    STORAGE_HEIGHT_KEY: string;
    chatFontPresetSyncInstalled?: boolean;
    GALGAME_HISTORY_LIMIT: number;
    CHAT_MINIMIZED_BALL_ICON_SRC: string;
    CHAT_MINIMIZED_BALL_ICON_SRCSET: string;
    CHAT_MINIMIZED_BALL_PLAYGROUND_ICON_SRC: string;
    CHAT_MINIMIZED_BALL_LEGACY_FULL_ICON_SRC: string;
    suppressDragReleaseClick: boolean;
    minimized: boolean;
    idleCatPlaygroundActive: boolean;
    idleCatPlaygroundYarnSkinActive: boolean;
    savedShellSize: { width: string; height: string } | null;
    savedShellPosition: Position | null;
    savedExpandedShellPosition: Position | null;
    tutorialChatRequestSeq: number;
    homeTutorialCompactChatStateSnapshot: CompactChatState | null;
    _sortKeySeq: number;

    MOBILE_MESSAGE_MIN_HEIGHT: number;
    DESKTOP_DEFAULT_LEFT_RATIO: number;
    MOBILE_EXPAND_CLICK_GUARD_MS: number;
    MOBILE_EXPAND_CLICK_GUARD_RADIUS: number;
    MOBILE_EXPAND_VISUAL_GUARD_MS: number;
    COMPACT_SURFACE_MAX_WIDTH: number;
    COMPACT_SURFACE_DESKTOP_MIN_WIDTH: number;
    COMPACT_SURFACE_VIEWPORT_PAD_X: number;
    COMPACT_SURFACE_VIEWPORT_PAD_TOP: number;
    COMPACT_SURFACE_VIEWPORT_PAD_BOTTOM: number;
    COMPACT_SURFACE_ELECTRON_DEFAULT_BOTTOM_GAP: number;
    COMPACT_SURFACE_DEFAULT_HEIGHT: number;
    COMPACT_SURFACE_SINGLE_LINE_HEIGHT: number;
    COMPACT_SURFACE_AVATAR_VERTICAL_RATIO: number;
    mobileLayoutFrame: number;
    mobileExpandClickGuard: { clientX: number; clientY: number; expiresAt: number } | null;
    mobileExpandVisualGuardTimer: number;
    compactMinimizeBallFrame: number;
    COMPACT_SURFACE_IDLE_SETTLE_FRAME_COUNT: number;
    compactSurfaceTrackingSettleFramesRemaining: number;
    compactSurfaceAnchorSnapshot: string;
    compactInteractionGeometrySnapshot: string;
    compactSurfaceResizeSession: {
        side: CompactResize['side'];
        anchorLeftScreen: number;
        anchorRightScreen: number;
        anchorTopScreen: number;
    } | null;
    compactSurfaceDesktopResizeActive: boolean;
    compactSurfaceDesktopDragActive: boolean;
    compactSurfaceLegacyBottom: { key: string; bottom: number } | null;
    compactSurfacePendingModelOpen?: boolean;
    sameWindowMinimizedTargetOverride?: SurfaceRect | null;
}

export interface IdleDockState {
    HOME_IDLE_DOCK_GAP: number;
    idleDockSavedPosition: Position | null;
    idleDockMinimizeObserver: MutationObserver | null;
    idleDockTriggeredMinimize: boolean;
    electronIdleDockActive: boolean;
    electronIdleDockTriggeredCollapse: boolean;
    electronIdleDockSavedBounds: ChatSurfaceBounds | null;
    electronIdleDockLastScreenRect: SurfaceRect | null;
    electronIdleDockEntering: boolean;
    electronIdleDockRetryTimer: number;
    electronIdleDockDesired: boolean;
    electronIdleDockGeneration: number;
    electronIdleDockPositionFrame: number;
    electronIdleDockPositionSeq: number;
    electronIdleDockCurrentBounds: ChatSurfaceBounds | null;
    electronIdleDockWorkArea: ChatSurfaceBounds | null;
    electronChatMinimizedStateFrame: number;
    electronChatMinimizedStateTimer: number;
    electronChatMinimizedStateSignature: string;
    electronChatMinimizedStatePublishedAt: number;
    electronCat1PairMoveBoundsFrame: number;
    electronCat1PairMovePendingBounds: SurfaceRect | null;
    electronCat1PairMovePendingForce: boolean;
    electronCat1PairMovePendingReason: string;
    ELECTRON_CHAT_MINIMIZED_STATE_HEARTBEAT_MS: number;
    MINIMIZED_DOWN_OFFSET: number;
    isMinimizeTransitioning: boolean;
    compactUnfoldFrom: { x: number; y: number; seq: number; } | null;
    pendingChatSurfaceMode: { mode: ChatSurfaceMode; transitionOptions: SurfaceTransition; playgroundEntry?: boolean } | null;
    electronChatIdleTargetAvailabilityEpoch?: number;
    electronChatIdleTargetAvailable?: boolean;
    electronChatMinimizedStateFullRateUntil?: number;
    electronChatMinimizedStatePollTick: number;
    electronIdleDockDeferredByHostDrag?: boolean;
    nekoPowerAskWaiting: boolean;
    authoritativeDomReady: boolean;
}

export interface GeometryBindings {
    getCompactSurfaceTarget(layout?: CompactLayout | null): SurfaceRect | null;
    normalizeCompactDomRect(rect: SurfaceRect | null | undefined): ScreenRect | null;
    stopCompactMinimizeBallTracking(): void;
    getMinimizeIcon(): HTMLImageElement | null;
    getRoot(): HTMLElement | null;
    clearMobileContentCap(): void;
    getI18nText(key: string, fallback: string): string;
    getCurrentUserName(): string;
    setTutorialChatRequest(name: string, payload: unknown): boolean;
    handleOpenPowerDetail(ref: PowerDetailRef): void;
    showToast(message: string, duration?: number): void;
    getConfiguredUserNameForStore(): string | undefined;
    getConfiguredAssistantNameForStore(): string | undefined;
    getCatLocalDisplayMessages(): ChatMessage[];
    setChatSurfaceMode(mode: ChatSurfaceMode, options?: SurfaceTransition): ChatSurfaceMode;
    applyMinimizedShellState(minimized: boolean, options?: SurfaceTransition | null): void;
    applySameWindowViewShift(dx: number, dy: number): void;
    isSurfaceMinimized(): boolean;
    handleCompactUnfoldPainted(): void;
    rememberCompactMinimizeBallTargetAnchor(): void;
    captureHomeTutorialCompactChatState(): void;
    restoreHomeTutorialCompactChatState(release?: boolean): void;
    refetchGalgameOptionsAfterOpen(): void;
    isAuthoritativeCloseTeardownOwed(): boolean;
    syncMinimizedChatMessage(options?: { relayout?: boolean }): void;
    handleMinimizedChatMessageChange(next: { key: string; text: string } | null): void;
    getMinimizedBallAnchorRect(handle: Element): ScreenRect;
    ensureMinimizedYarnParts(icon?: Element | null): unknown;
    playMinimizedYarnAppear(): void;
    pingMinimizedYarnBall(): void;
    pinMinimizedYarnGhost(): { x: number; y: number } | null;
    releaseMinimizedYarnGhost(): void;
    armMinimizedYarnEnterGuard(): void;
    syncMinimizedYarnBall(): void;
}

type TaskPreview = { id: string; status: string; title: string; line: string; familiar_title?: string };
export interface BadgeBindings {
    ballBadgeState: { mode: string; label?: string; tasks_preview?: TaskPreview[] };
    getBallTasksPreview(): TaskPreview[];
    markBallBadgeSeen(seenTerminalKeys?: string[]): void;
    syncAgentTaskBadge(tasks: unknown[]): void;
    syncNekoPowerAskBadge(): void;
    handleNekoPowerAskWaitingChange(waiting: boolean): void;
}
