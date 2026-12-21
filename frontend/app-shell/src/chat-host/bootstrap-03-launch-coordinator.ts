/**
 * frontend/app-shell/src/chat-host/bootstrap-03-launch-coordinator.ts
 * Unique openWindow coordinator mediating all 6+ concurrent launch sources
 * (migrated from `static/app/app-react-chat-window/bootstrap-03-launch-coordinator.js`).
 *
 * Priority lattice:
 *   auto:0 < interpage:1 < nekopower-ask:2 < audio:3 < theater:4 < tutorial:5 < user:6
 *
 * Invariants:
 * - While `bootPromise` is in flight (`bootPhase === 'booting'`), concurrent
 *   `openWindow` calls monotonically upgrade and coalesce into one merged intent
 *   (lower priority `auto` can never downgrade an explicit caller or drop
 *   `desiredCompactState`).
 * - Monotonic `launchGeneration` invalidates any in-flight `booting` or `ready`
 *   async continuation if `closeWindow()` runs before it completes, preventing
 *   zombie reopen races and protecting subsequent launches.
 * - When an explicit open beats `auto` on a reloaded folded same-window chat,
 *   expands straight into the bar while preserving theater `input` state and
 *   cancelling `initialMinimized` without detouring through ball mode (#4889).
 * - Once `bootPhase === 'ready'`, late `auto` calls (e.g. legacy desktop
 *   `_tryAutoOpen({ auto: true })`) are idempotent no-ops.
 * - `refetchGalgameOptionsAfterOpen()` runs strictly once per `hidden -> open`
 *   transition, never on repeated open calls while already visible.
 * - When Electron authoritative snapshots are enabled (`supportsSurfaceSnapshot`),
 *   closes the first-frame snapshot gap via eager listener + `getLatestSnapshot()`
 *   + `get-snapshot` fallback, dispatches `request-open`, and NEVER optimistically
 *   reveals `overlay.hidden` or fires `opened` / `refetchGalgameOptionsAfterOpen()`
 *   before an authoritative `visible: true` snapshot converges.
 *
 * Strictly zero top-level side effects: `I.launchCoordinator` is attached only
 * when `initBootstrapLaunchCoordinator()` runs.
 */

import type { ChatLaunchSource, ChatSurfaceMode, CompactChatState } from '@neko/shared-contracts';
import {
    VALID_COMPACT_CHAT_STATES, type ChatSurfaceCommandResult, type ChatSurfaceProtocolApi,
    type ChatSurfaceSnapshot,
} from '@neko/shared-contracts/chat-surface-protocol';
import type { createChatShellStateMachine } from './bootstrap-02-shell-state-machine';
import { getChatHostContext, resolveChatHostContext, type ChatHostContext } from './context';
import type { LaunchState, SameWindowChatApi, SurfaceRect } from './host-contracts';
import type { ReactMessageHost } from '../chat/adapter-contracts';
import type { ChatBundle, HostEventMap } from './message-contracts';

export const LAUNCH_SOURCE_PRIORITY = Object.freeze({
    'auto': 0,
    'interpage': 1,
    'nekopower-ask': 2,
    'audio': 3,
    'theater': 4,
    'tutorial': 5,
    'user': 6,
});

const COMPACT_CHAT_STATES = VALID_COMPACT_CHAT_STATES;

type LaunchEvent = Pick<Event, 'preventDefault'> | Pick<Event, 'stopPropagation'>;
export type LaunchOptions = Partial<Pick<NormalizedLaunchIntent,
    'source' | 'auto' | 'requireExpanded' | 'desiredCompactState' | 'tutorialLease'>> | LaunchEvent;
export interface NormalizedLaunchIntent {
    source: ChatLaunchSource;
    priority: number;
    requireExpanded: boolean;
    auto: boolean;
    desiredCompactState: CompactChatState | null;
    mergeCount: number;
    // Local authorization follows the winning intent through asynchronous boot, never into IPC.
    tutorialLease?: Readonly<{ leaseId: string; cancelled: boolean }>;
}

type DesktopSurface = Pick<ChatSurfaceProtocolApi, 'getLatestSnapshot'>;
type LaunchSameWindowApi = Pick<SameWindowChatApi, 'prepareExpand'> & { cancelInitialMinimized?(): void };
type SameWindowFlag = { initialMinimized?: boolean };
type LaunchDocument = { body?: Pick<HTMLElement, 'classList'> | null };
interface LaunchWindow extends Pick<Window, 'innerWidth' | 'innerHeight' | 'dispatchEvent' | 'addEventListener'> {
    document?: LaunchDocument;
    Event?: typeof Event;
    reactChatWindowHost?: Partial<ReactMessageHost>;
    nekoDesktopHost?: { chatSurface?: DesktopSurface };
    isMainUIHiddenByModelManager?(): boolean;
    __NEKO_SAME_WINDOW_CHAT__?: SameWindowFlag;
}
type LaunchMachine = Pick<ReturnType<typeof createChatShellStateMachine>,
    'isAuthoritativeSnapshotDriven' | 'attachAuthoritativeSnapshotBridge' | 'applyAuthoritativeSnapshot'
    | 'getState' | 'nextClientSeq' | 'getRendererSession' | 'dispatchAuthoritativeCommand'
    | 'isMinimized' | 'setVisible' | 'getLastRestorableSurfaceMode' | 'commitLocalSurfaceMode' | 'getSurfaceMode'>;
type LaunchTransition = {
    source?: ChatLaunchSource;
    skipShellCollapseAnimation?: boolean;
    sameWindowInitialMinimized?: boolean;
    desiredCompactState?: CompactChatState;
};
type OpenCommand = {
    protocolVersion: 1;
    clientSeq: number;
    rendererSession: string;
    kind: 'request-open';
    source: ChatLaunchSource;
    requireExpanded: boolean;
    desiredCompactState?: CompactChatState;
};
type LocalCloseToken = {
    groupId: number;
    hasOpenAfter: boolean;
    consumed: boolean;
    settledWithoutSnapshot: boolean;
};
export interface LaunchOutcome {
    opened: boolean;
    wasHidden?: boolean;
    intent?: NormalizedLaunchIntent;
    delegatedToHost?: boolean;
    accepted?: boolean;
    command?: OpenCommand;
    promise?: Promise<ChatSurfaceCommandResult>;
    response?: ChatSurfaceCommandResult;
    error?: unknown;
    ignored?: boolean;
    cancelled?: boolean;
    reason?: 'stale-generation' | 'no-overlay' | 'mount-failed' | 'already-ready-auto';
    deferred?: 'model-manager-hidden' | 'model-pending';
    bootPhase?: LaunchState['bootPhase'];
}

export interface ChatWindowLaunchCoordinatorConfig {
    window?: LaunchWindow;
    document?: LaunchDocument | null;
    parts?: ChatHostContext;
    eventTarget?: Pick<EventTarget, 'addEventListener'>;
    shellStateMachine?: LaunchMachine;
    getDesktopChatSurface?: () => DesktopSurface | null;
    isElectronChatWindow?: () => boolean;
    isSameWindowChatHost?: () => boolean;
    isMainUIHiddenByModelManager?: () => boolean;
    getOverlay?: () => Pick<HTMLElement, 'hidden'> | null;
    getShell?: () => HTMLElement | null;
    getSameWindowChatApi?: () => LaunchSameWindowApi | null;
    getMinimizedSize?: () => number;
    prewarmUserDisplayName?: () => void;
    ensureBundleLoaded?: () => ChatBundle | void | Promise<ChatBundle | void>;
    isMounted?: () => boolean;
    mountWindow?: () => boolean;
    showToast?: (text: string, duration?: number) => void;
    getI18nText?: (key: string, fallback: string) => string;
    dispatchHostEvent?: (name: 'chat-surface-mode-change', detail: HostEventMap['chat-surface-mode-change']) => void;
    dispatchWindowOpened?: () => void;
    refetchGalgameOptionsAfterOpen?: () => void;
    syncChatSurfaceModeUI?: () => void;
    syncCompactSurfaceAnchor?: () => void;
    seedCompactSurfaceAnchorForRender?: () => void;
    scheduleCompactMinimizeBallTracking?: () => void;
    scheduleMobileContentLayout?: () => void;
    restoreFullPosition?: () => void;
    shouldDelayCompactSurfaceOpenForModel?: () => boolean;
    setCompactSurfacePendingModelOpen?: (pending: boolean) => void;
    setChatSurfaceMode?: (mode: ChatSurfaceMode, transitionOptions?: LaunchTransition) => ChatSurfaceMode | void;
    setCompactChatState?: (nextState: CompactChatState) => CompactChatState | void;
    resetCompactChatState?: () => void;
    applyMinimizedShellState?: (minimized: boolean, transitionOptions?: LaunchTransition) => void;
    isShellMinimized?: () => boolean;
    isTheaterPresentationActive?: () => boolean;
    isAuthoritativeCloseTeardownOwed?: () => boolean;
    setSameWindowMinimizedTargetOverride?: (target: SurfaceRect | null) => void;
    getSameWindowFlag?: () => SameWindowFlag | null;
    getViewportWidth?: () => number;
    getViewportHeight?: () => number;
}

function getDefaultWindow(): LaunchWindow {
    if (typeof window !== 'undefined') return window;
    return globalThis;
}

function getDefaultDocument(targetWindow: LaunchWindow): LaunchDocument | null {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
}

function isDomEventLike(value: LaunchOptions): value is LaunchEvent {
    return ('preventDefault' in value && typeof value.preventDefault === 'function')
        || ('stopPropagation' in value && typeof value.stopPropagation === 'function');
}

function normalizeDesiredCompactState(value: unknown): CompactChatState | null {
    return COMPACT_CHAT_STATES.find(candidate => candidate === value) ?? null;
}

export function normalizeLaunchIntent(options?: LaunchOptions): NormalizedLaunchIntent {
    if (!options || typeof options !== 'object' || isDomEventLike(options)) {
        return {
            source: 'user',
            priority: LAUNCH_SOURCE_PRIORITY.user,
            requireExpanded: true,
            auto: false,
            desiredCompactState: null,
            mergeCount: 1,
        };
    }

    let source: ChatLaunchSource;
    if (
        typeof options.source === 'string'
        && Object.prototype.hasOwnProperty.call(LAUNCH_SOURCE_PRIORITY, options.source)
    ) {
        source = options.source;
    } else if (options.auto === true) {
        source = 'auto';
    } else {
        source = 'user';
    }

    const priority = LAUNCH_SOURCE_PRIORITY[source];
    const requireExpanded = source === 'auto'
        ? options.requireExpanded === true
        : options.requireExpanded !== false;

    return {
        source,
        priority,
        requireExpanded,
        auto: !requireExpanded,
        desiredCompactState: normalizeDesiredCompactState(options.desiredCompactState),
        ...(source === 'tutorial' && options.tutorialLease ? { tutorialLease: options.tutorialLease } : {}),
        mergeCount: 1,
    };
}

export function mergeLaunchIntents(
    current: NormalizedLaunchIntent | null,
    incoming: NormalizedLaunchIntent | null,
): NormalizedLaunchIntent | null {
    if (!current) return incoming;
    if (!incoming) return current;

    const winner = incoming.priority >= current.priority ? incoming : current;
    // Plain hints join the current guide. Only a new lease can replace its cancellation guard.
    const tutorialLease = winner.source === 'tutorial' ? incoming.tutorialLease ?? current.tutorialLease : undefined;
    const requireExpanded = !!(current.requireExpanded || incoming.requireExpanded);
    let desiredCompactState = current.desiredCompactState;
    if (
        incoming.desiredCompactState
        && (incoming.priority >= current.priority || !current.desiredCompactState)
    ) {
        desiredCompactState = incoming.desiredCompactState;
    }

    return {
        source: winner.source,
        ...(tutorialLease ? { tutorialLease } : {}),
        priority: winner.priority,
        requireExpanded,
        auto: !requireExpanded,
        desiredCompactState,
        mergeCount: (current.mergeCount || 1) + (incoming.mergeCount || 1),
    };
}

export function createChatWindowLaunchCoordinator(
    config?: ChatWindowLaunchCoordinatorConfig,
) {
    const opts: ChatWindowLaunchCoordinatorConfig = config && typeof config === 'object' ? config : {};
    const targetWindow = opts.window || getDefaultWindow();
    const targetDocument = opts.document || getDefaultDocument(targetWindow);
    const I = resolveChatHostContext(targetWindow, opts.parts);

    let bootPhase: LaunchState['bootPhase'] = 'idle';
    let bootPromise: Promise<LaunchOutcome> | null = null;
    let bootAttemptId = 0;
    let pendingIntent: NormalizedLaunchIntent | null = null;
    let pendingNonTutorialIntent: NormalizedLaunchIntent | null = null;
    let inFlightBoot: {
        intent: NormalizedLaunchIntent;
        fallback: NormalizedLaunchIntent | null;
    } | null = null;
    let pendingLocalCloseTokens: LocalCloseToken[] = [];
    let localCloseGroupSeq = 0;
    let launchGeneration = 0;
    let initialMinimizedHandled = false;
    let pendingDeferredIntent: NormalizedLaunchIntent | null = null;
    let lastResolvedIntent: NormalizedLaunchIntent | null = null;
    let openTransitionsCount = 0;

    function getMachine(): LaunchMachine | undefined {
        return opts.shellStateMachine || I.shellStateMachine;
    }

    function getDesktopChatSurface(): DesktopSurface | null {
        if (typeof opts.getDesktopChatSurface === 'function') {
            return opts.getDesktopChatSurface();
        }
        try {
            return targetWindow && targetWindow.nekoDesktopHost && targetWindow.nekoDesktopHost.chatSurface
                ? targetWindow.nekoDesktopHost.chatSurface
                : null;
        } catch (_) {
            return null;
        }
    }

    function isElectronChatWindow(): boolean {
        if (typeof opts.isElectronChatWindow === 'function') return !!opts.isElectronChatWindow();
        return typeof I.isElectronChatWindow === 'function' ? !!I.isElectronChatWindow() : false;
    }

    function isSameWindowHost(): boolean {
        if (typeof opts.isSameWindowChatHost === 'function') return !!opts.isSameWindowChatHost();
        return typeof I.isSameWindowChatHost === 'function' ? !!I.isSameWindowChatHost() : false;
    }

    function isMainUIHiddenByModelManager(): boolean {
        if (typeof opts.isMainUIHiddenByModelManager === 'function') {
            return !!opts.isMainUIHiddenByModelManager();
        }
        try {
            if (targetWindow && typeof targetWindow.isMainUIHiddenByModelManager === 'function') {
                return !!targetWindow.isMainUIHiddenByModelManager();
            }
        } catch (_) {}
        return !!(
            targetDocument
            && targetDocument.body
            && targetDocument.body.classList
            && targetDocument.body.classList.contains('neko-main-ui-hidden-by-model-manager')
        );
    }

    function getOverlay(): Pick<HTMLElement, 'hidden'> | null {
        if (typeof opts.getOverlay === 'function') return opts.getOverlay();
        return typeof I.getOverlay === 'function' ? I.getOverlay() : null;
    }

    function getShell(): HTMLElement | null {
        if (typeof opts.getShell === 'function') return opts.getShell();
        return typeof I.getShell === 'function' ? I.getShell() : null;
    }

    function getSameWindowChatApi(): LaunchSameWindowApi | null {
        if (typeof opts.getSameWindowChatApi === 'function') return opts.getSameWindowChatApi();
        return typeof I.getSameWindowChatApi === 'function' ? I.getSameWindowChatApi() : null;
    }

    function getMinimizedSize(): number {
        if (typeof opts.getMinimizedSize === 'function') return opts.getMinimizedSize();
        return typeof I.MINIMIZED_SIZE === 'number' && Number.isFinite(I.MINIMIZED_SIZE) ? I.MINIMIZED_SIZE : 58;
    }

    function prewarmUserDisplayName(): void {
        if (typeof opts.prewarmUserDisplayName === 'function') {
            opts.prewarmUserDisplayName();
        } else if (typeof I.prewarmUserDisplayName === 'function') {
            I.prewarmUserDisplayName();
        }
    }

    function ensureBundleLoaded(): Promise<ChatBundle | void> {
        if (typeof opts.ensureBundleLoaded === 'function') {
            return Promise.resolve(opts.ensureBundleLoaded());
        }
        if (typeof I.ensureBundleLoaded === 'function') {
            return Promise.resolve(I.ensureBundleLoaded());
        }
        return Promise.resolve();
    }

    function isMounted(): boolean {
        if (typeof opts.isMounted === 'function') return !!opts.isMounted();
        return !!I.mounted;
    }

    function mountWindow(): boolean {
        if (typeof opts.mountWindow === 'function') return !!opts.mountWindow();
        return typeof I.mountWindow === 'function' ? !!I.mountWindow() : false;
    }

    function showToast(text: string, duration?: number): void {
        if (typeof opts.showToast === 'function') {
            opts.showToast(text, duration);
        } else if (typeof I.showToast === 'function') {
            I.showToast(text, duration);
        }
    }

    function getI18nText(key: string, fallback: string): string {
        if (typeof opts.getI18nText === 'function') return opts.getI18nText(key, fallback);
        if (typeof I.getI18nText === 'function') return I.getI18nText(key, fallback);
        return fallback;
    }

    function dispatchHostEvent(name: 'chat-surface-mode-change', detail: HostEventMap['chat-surface-mode-change']): void {
        if (typeof opts.dispatchHostEvent === 'function') {
            opts.dispatchHostEvent(name, detail);
        } else if (typeof I.dispatchHostEvent === 'function') {
            I.dispatchHostEvent(name, detail);
        }
    }

    function dispatchWindowOpened(): void {
        if (typeof opts.dispatchWindowOpened === 'function') {
            opts.dispatchWindowOpened();
            return;
        }
        const EventCtor = (targetWindow && targetWindow.Event) || (typeof Event === 'function' ? Event : null);
        if (targetWindow && typeof targetWindow.dispatchEvent === 'function' && typeof EventCtor === 'function') {
            targetWindow.dispatchEvent(new EventCtor('react-chat-window:opened'));
        }
    }

    function refetchGalgameOptionsAfterOpen(): void {
        if (typeof opts.refetchGalgameOptionsAfterOpen === 'function') {
            opts.refetchGalgameOptionsAfterOpen();
        } else if (typeof I.refetchGalgameOptionsAfterOpen === 'function') {
            I.refetchGalgameOptionsAfterOpen();
        }
    }

    function syncChatSurfaceModeUI(): void {
        if (typeof opts.syncChatSurfaceModeUI === 'function') {
            opts.syncChatSurfaceModeUI();
        } else if (typeof I.syncChatSurfaceModeUI === 'function') {
            I.syncChatSurfaceModeUI();
        }
    }

    function syncCompactSurfaceAnchor(): void {
        if (typeof opts.syncCompactSurfaceAnchor === 'function') {
            opts.syncCompactSurfaceAnchor();
        } else if (typeof I.syncCompactSurfaceAnchor === 'function') {
            I.syncCompactSurfaceAnchor();
        }
    }

    function seedCompactSurfaceAnchorForRender(): void {
        if (typeof opts.seedCompactSurfaceAnchorForRender === 'function') {
            opts.seedCompactSurfaceAnchorForRender();
        } else if (typeof I.seedCompactSurfaceAnchorForRender === 'function') {
            I.seedCompactSurfaceAnchorForRender();
        }
    }

    function scheduleCompactMinimizeBallTracking(): void {
        if (typeof opts.scheduleCompactMinimizeBallTracking === 'function') {
            opts.scheduleCompactMinimizeBallTracking();
        } else if (typeof I.scheduleCompactMinimizeBallTracking === 'function') {
            I.scheduleCompactMinimizeBallTracking();
        }
    }

    function scheduleMobileContentLayout(): void {
        if (typeof opts.scheduleMobileContentLayout === 'function') {
            opts.scheduleMobileContentLayout();
        } else if (typeof I.scheduleMobileContentLayout === 'function') {
            I.scheduleMobileContentLayout();
        }
    }

    function restoreFullPosition(): void {
        if (typeof opts.restoreFullPosition === 'function') {
            opts.restoreFullPosition();
        } else if (typeof I.restoreFullPosition === 'function') {
            I.restoreFullPosition();
        }
    }

    function shouldDelayCompactSurfaceOpenForModel(): boolean {
        if (typeof opts.shouldDelayCompactSurfaceOpenForModel === 'function') {
            return !!opts.shouldDelayCompactSurfaceOpenForModel();
        }
        return typeof I.shouldDelayCompactSurfaceOpenForModel === 'function'
            ? !!I.shouldDelayCompactSurfaceOpenForModel()
            : false;
    }

    function setCompactSurfacePendingModelOpen(pending: boolean): void {
        if (typeof opts.setCompactSurfacePendingModelOpen === 'function') {
            opts.setCompactSurfacePendingModelOpen(pending);
        } else {
            I.compactSurfacePendingModelOpen = !!pending;
        }
    }

    function setChatSurfaceMode(mode: ChatSurfaceMode, transitionOptions?: LaunchTransition): ChatSurfaceMode | void {
        if (typeof opts.setChatSurfaceMode === 'function') {
            return opts.setChatSurfaceMode(mode, transitionOptions);
        }
        if (typeof I.setChatSurfaceMode === 'function') {
            return I.setChatSurfaceMode(mode, transitionOptions);
        }
        return mode;
    }

    function setCompactChatState(nextState: CompactChatState): CompactChatState | void {
        if (typeof opts.setCompactChatState === 'function') {
            return opts.setCompactChatState(nextState);
        }
        if (typeof I.setCompactChatState === 'function') {
            return I.setCompactChatState(nextState);
        }
        if (I.state) I.state.compactChatState = nextState;
        return nextState;
    }

    function resetCompactChatState(): void {
        if (typeof opts.resetCompactChatState === 'function') {
            opts.resetCompactChatState();
        } else if (typeof I.resetCompactChatState === 'function') {
            I.resetCompactChatState();
        }
    }

    function applyMinimizedShellState(minimized: boolean, transitionOptions?: LaunchTransition): void {
        if (typeof opts.applyMinimizedShellState === 'function') {
            opts.applyMinimizedShellState(minimized, transitionOptions);
        } else if (typeof I.applyMinimizedShellState === 'function') {
            I.applyMinimizedShellState(minimized, transitionOptions);
        }
    }

    function isShellMinimized(): boolean {
        if (typeof opts.isShellMinimized === 'function') return !!opts.isShellMinimized();
        return typeof I.isShellMinimized === 'function' ? !!I.isShellMinimized() : false;
    }

    function isTheaterPresentationActive(): boolean {
        if (typeof opts.isTheaterPresentationActive === 'function') return !!opts.isTheaterPresentationActive();
        return typeof I.isTheaterPresentationActive === 'function' ? !!I.isTheaterPresentationActive() : false;
    }

    function isAuthoritativeCloseTeardownOwed(): boolean {
        if (typeof opts.isAuthoritativeCloseTeardownOwed === 'function') {
            return !!opts.isAuthoritativeCloseTeardownOwed();
        }
        return typeof I.isAuthoritativeCloseTeardownOwed === 'function'
            ? !!I.isAuthoritativeCloseTeardownOwed()
            : false;
    }

    function setSameWindowMinimizedTargetOverride(target: SurfaceRect | null): void {
        if (typeof opts.setSameWindowMinimizedTargetOverride === 'function') {
            opts.setSameWindowMinimizedTargetOverride(target);
        } else {
            I.sameWindowMinimizedTargetOverride = target;
        }
    }

    // First-frame authoritative snapshot closure (B3):
    // 1) eager listener attached on machine bootstrap -> 2) synchronous getLatestSnapshot() ->
    // 3) fallback get-snapshot invoke when no snapshot has been received yet.
    function ensureAuthoritativeSnapshotSynced(): Promise<ChatSurfaceSnapshot | ChatSurfaceCommandResult | null> | null {
        const machine = getMachine();
        if (
            !machine
            || typeof machine.isAuthoritativeSnapshotDriven !== 'function'
            || !machine.isAuthoritativeSnapshotDriven()
        ) {
            return null;
        }
        if (typeof machine.attachAuthoritativeSnapshotBridge === 'function') {
            machine.attachAuthoritativeSnapshotBridge(opts.eventTarget || targetWindow);
        }
        const chatSurface = getDesktopChatSurface();
        if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
            let cached: ChatSurfaceSnapshot | null = null;
            try {
                cached = chatSurface.getLatestSnapshot();
            } catch (_) {}
            if (cached && typeof cached === 'object') {
                machine.applyAuthoritativeSnapshot(cached);
                return Promise.resolve(cached);
            }
        }
        if (machine.getState().lastSnapshotSeq >= 0) {
            return Promise.resolve(null);
        }
        if (typeof machine.dispatchAuthoritativeCommand === 'function') {
            return machine.dispatchAuthoritativeCommand({
                protocolVersion: 1,
                clientSeq: machine.nextClientSeq(),
                rendererSession: machine.getRendererSession(),
                kind: 'get-snapshot',
            });
        }
        return Promise.resolve(null);
    }

    function handleSameWindowInitialMinimized(intent: NormalizedLaunchIntent): boolean {
        if (initialMinimizedHandled) return false;
        initialMinimizedHandled = true;
        const machine = getMachine();
        if (!isSameWindowHost() || (machine && machine.isMinimized())) return false;

        const machineState = machine ? machine.getState() : null;
        const flag = typeof opts.getSameWindowFlag === 'function'
            ? opts.getSameWindowFlag()
            : (targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__);
        const wantsInitialMinimized = !!(
            (machineState && machineState.initialMinimized === true)
            || (flag && flag.initialMinimized === true)
        );
        if (!wantsInitialMinimized) return false;

        if (intent.requireExpanded) {
            // Explicit open beat auto-open on a reloaded ball: expand straight into bar
            // without detouring through ball mode, preserving theater input state and
            // avoiding audio-message collapse lockouts (#4889).
            const sameWindowApi = getSameWindowChatApi();
            if (sameWindowApi) {
                try {
                    if (typeof sameWindowApi.cancelInitialMinimized === 'function') {
                        sameWindowApi.cancelInitialMinimized();
                    }
                } catch (_) {}
                try {
                    if (typeof sameWindowApi.prepareExpand === 'function') {
                        sameWindowApi.prepareExpand();
                    }
                } catch (_) {}
            }
            syncCompactSurfaceAnchor();
            dispatchHostEvent('chat-surface-mode-change', {
                mode: 'compact',
                previousMode: 'minimized',
                desktopBallAlreadyTakenOver: false,
            });
            return true;
        }

        // Pure auto-open on a reloaded folded chat: draw ball centered inside the ball-sized view.
        const size = getMinimizedSize();
        const viewportW = typeof opts.getViewportWidth === 'function' ? opts.getViewportWidth() : targetWindow.innerWidth;
        const viewportH = typeof opts.getViewportHeight === 'function' ? opts.getViewportHeight() : targetWindow.innerHeight;
        setSameWindowMinimizedTargetOverride({
            width: size,
            height: size,
            left: Math.max(0, Math.round((viewportW - size) / 2)),
            top: Math.max(0, Math.round((viewportH - size) / 2)),
        });
        setChatSurfaceMode('minimized', {
            skipShellCollapseAnimation: true,
            sameWindowInitialMinimized: true,
        });
        setSameWindowMinimizedTargetOverride(null);
        return true;
    }

    function emitOpenedTransitionOnce(wasHidden: boolean): void {
        if (!wasHidden) return;
        openTransitionsCount += 1;
        dispatchWindowOpened();
        refetchGalgameOptionsAfterOpen();
    }

    function applyOpenWithIntent(intent: NormalizedLaunchIntent, expectedGeneration?: number): LaunchOutcome {
        if (expectedGeneration !== undefined && expectedGeneration !== launchGeneration) {
            return { opened: false, cancelled: true, reason: 'stale-generation', intent };
        }
        const machine = getMachine();
        const overlay = getOverlay();
        if (!overlay) {
            return { opened: false, reason: 'no-overlay', intent };
        }

        if (!isElectronChatWindow() && isMainUIHiddenByModelManager()) {
            pendingDeferredIntent = mergeLaunchIntents(pendingDeferredIntent, intent) ?? intent;
            return { opened: false, deferred: 'model-manager-hidden', intent: pendingDeferredIntent };
        }

        const wasHidden = !!overlay.hidden;
        const wasMinimized = !!((machine && machine.isMinimized()) || isShellMinimized());
        const authoritative = machine && machine.isAuthoritativeSnapshotDriven();

        if (authoritative) {
            if (intent.source === 'tutorial') {
                // A standalone guide message can arrive before prepare or after teardown.
                // Never write through a game lease or clear a user's close on its behalf.
                const state = machine.getState();
                if (state.suppressions.includes('drawing-guess') || state.suppressions.includes('user-closed')
                    || state.ownerLease?.owner === 'game'
                    || (state.ownerLease?.owner === 'tutorial'
                        ? state.ownerLease.desiredPresentation === 'minimized'
                        : state.activeGameRoute?.active)) {
                    return { opened: false, ignored: true, intent };
                }
            }
            if (!isMounted() && !mountWindow()) {
                showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
                return { opened: false, reason: 'mount-failed', intent };
            }
            initialMinimizedHandled = true;
            // ChatSurfaceCommandV1: request-open.source uses the launch-source enum
            // ('auto'|'user'|'theater'|'tutorial'|'nekopower-ask'|'audio'|'interpage'),
            // distinct from request-surface-mode.source.
            const openCmd: OpenCommand = {
                protocolVersion: 1,
                clientSeq: machine.nextClientSeq(),
                rendererSession: machine.getRendererSession(),
                kind: 'request-open',
                source: intent.source,
                requireExpanded: intent.requireExpanded,
            };
            if (intent.desiredCompactState) {
                openCmd.desiredCompactState = intent.desiredCompactState;
            }
            // Hard invariant (v3 §3.2): never optimistically reveal overlay.hidden or emit
            // opened/refetchGalgameOptionsAfterOpen before authoritative snapshot reports visible:true.
            lastResolvedIntent = intent;
            if (intent.tutorialLease) {
                const owner = machine.getState().ownerLease;
                if (intent.tutorialLease.cancelled || owner?.owner !== 'tutorial'
                    || owner.leaseId !== intent.tutorialLease.leaseId) {
                    return { opened: false, cancelled: true, intent };
                }
            }
            const cmdPromise = machine.dispatchAuthoritativeCommand(openCmd);
            return {
                opened: true,
                delegatedToHost: true,
                wasHidden,
                intent,
                command: openCmd,
                promise: cmdPromise,
            };
        }

        if (wasMinimized && isSameWindowHost() && getShell()) {
            if (!isMounted() && !mountWindow()) {
                showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
                return { opened: false, reason: 'mount-failed', intent };
            }
            // Already folded into a ball before first open; consume initialMinimized so a
            // later auto-open after user expansion cannot fold the bar back down.
            initialMinimizedHandled = true;
            overlay.hidden = false;
            if (targetDocument && targetDocument.body && targetDocument.body.classList) {
                targetDocument.body.classList.add('react-chat-window-open');
            }
            if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);

            if (intent.auto) {
                syncChatSurfaceModeUI();
            } else {
                const targetRestorable = machine
                    ? machine.getLastRestorableSurfaceMode()
                    : 'compact';
                const expandOpts: LaunchTransition = { source: intent.source };
                if (intent.desiredCompactState) {
                    expandOpts.desiredCompactState = intent.desiredCompactState;
                }
                setChatSurfaceMode(targetRestorable, expandOpts);
            }

            lastResolvedIntent = intent;
            emitOpenedTransitionOnce(wasHidden);
            return { opened: true, wasHidden, intent };
        }

        if (wasMinimized) {
            // Non-same-window minimized restore: reset logical surface BEFORE mountWindow()
            // so React mounts the restorable surface instead of the blank minimized body.
            const restoredMode = machine ? machine.getLastRestorableSurfaceMode() : 'compact';
            if (machine) {
                machine.commitLocalSurfaceMode(restoredMode, {
                    source: 'open-from-minimized',
                    preserveRestorable: true,
                });
            }
            if (intent.desiredCompactState && restoredMode === 'compact') {
                setCompactChatState(intent.desiredCompactState);
            } else if (!(restoredMode === 'compact' && isTheaterPresentationActive())) {
                resetCompactChatState();
            }
        } else if (
            intent.desiredCompactState
            && machine
            && machine.getSurfaceMode() === 'compact'
        ) {
            setCompactChatState(intent.desiredCompactState);
        }

        if (machine && machine.getSurfaceMode() === 'compact') {
            seedCompactSurfaceAnchorForRender();
        }

        if ((wasHidden || wasMinimized || !isMounted()) && !mountWindow()) {
            showToast(getI18nText('chat.reactWindowMountFailed', '聊天框挂载失败'), 3000);
            return { opened: false, reason: 'mount-failed', intent };
        }

        if (wasMinimized) {
            overlay.hidden = false;
            if (targetDocument && targetDocument.body && targetDocument.body.classList) {
                targetDocument.body.classList.add('react-chat-window-open');
            }
            if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);
            applyMinimizedShellState(false);
            scheduleMobileContentLayout();
        } else {
            if (shouldDelayCompactSurfaceOpenForModel()) {
                setCompactSurfacePendingModelOpen(true);
                overlay.hidden = true;
                if (targetDocument && targetDocument.body && targetDocument.body.classList) {
                    targetDocument.body.classList.remove('react-chat-window-open');
                }
                return { opened: false, deferred: 'model-pending', intent };
            }
            overlay.hidden = false;
            if (targetDocument && targetDocument.body && targetDocument.body.classList) {
                targetDocument.body.classList.add('react-chat-window-open');
            }
            if (machine && typeof machine.setVisible === 'function') machine.setVisible(true);
            const currentMode = machine ? machine.getSurfaceMode() : 'compact';
            if (currentMode === 'compact') {
                syncCompactSurfaceAnchor();
                scheduleCompactMinimizeBallTracking();
                handleSameWindowInitialMinimized(intent);
            } else if (currentMode === 'full') {
                restoreFullPosition();
            }
            scheduleMobileContentLayout();
        }

        lastResolvedIntent = intent;
        emitOpenedTransitionOnce(wasHidden);
        return { opened: true, wasHidden, intent };
    }

    function intentNeedsUpgrade(
        inFlight: NormalizedLaunchIntent | null,
        incoming: NormalizedLaunchIntent | null,
    ): boolean {
        if (!inFlight || !incoming) return false;
        if (incoming.source === 'auto') return false;
        if (incoming.priority > inFlight.priority) return true;
        if (incoming.tutorialLease && inFlight.source === 'tutorial'
            && incoming.tutorialLease !== inFlight.tutorialLease) return true;
        if (incoming.requireExpanded && !inFlight.requireExpanded) return true;
        if (incoming.desiredCompactState && incoming.desiredCompactState !== inFlight.desiredCompactState) return true;
        return false;
    }

    function removeLocalCloseToken(token: LocalCloseToken): void {
        const idx = pendingLocalCloseTokens.indexOf(token);
        if (idx >= 0) {
            pendingLocalCloseTokens.splice(idx, 1);
        }
    }

    function markLocalCloseTokensReopened(): void {
        for (let i = 0; i < pendingLocalCloseTokens.length; i += 1) {
            pendingLocalCloseTokens[i].hasOpenAfter = true;
        }
    }

    function resolveAuthoritativeOpenOutcome(
        result: LaunchOutcome,
        response: ChatSurfaceCommandResult,
        expectedGeneration: number,
        machine: LaunchMachine | undefined,
    ): LaunchOutcome {
        if (expectedGeneration !== launchGeneration) {
            return {
                opened: false,
                cancelled: true,
                reason: 'stale-generation',
                delegatedToHost: true,
                intent: result.intent,
                command: result.command,
                response,
            };
        }
        const accepted = !(response && response.accepted === false);
        const machineState = machine && typeof machine.getState === 'function' ? machine.getState() : null;
        const appliedVisible = !!(
            machineState
            && machineState.authoritativeSnapshotActive
            && machineState.lastSnapshotSeq >= 0
            && machineState.visible === true
        );
        const needsExpandedGuide = result.intent?.source === 'tutorial' && result.intent.requireExpanded;
        const opened = accepted && appliedVisible && !(needsExpandedGuide && machineState?.minimized);
        return Object.assign({}, result, {
            opened,
            accepted,
            response,
        });
    }

    function queueBootIntent(intent: NormalizedLaunchIntent, base = pendingIntent): void {
        pendingIntent = mergeLaunchIntents(base, intent);
        // Preserve each unsent source's own options, including the first auto
        // open. Late auto calls are filtered before they enter the queue.
        if (intent.source !== 'tutorial') {
            pendingNonTutorialIntent = mergeLaunchIntents(pendingNonTutorialIntent, intent);
        }
    }

    function openWindow(options?: LaunchOptions): Promise<LaunchOutcome> {
        let intent = normalizeLaunchIntent(options);

        if (!isElectronChatWindow() && isMainUIHiddenByModelManager()) {
            pendingDeferredIntent = mergeLaunchIntents(pendingDeferredIntent, intent) ?? intent;
            return Promise.resolve({ opened: false, deferred: 'model-manager-hidden', intent: pendingDeferredIntent });
        }

        const overlay = getOverlay();
        if (!overlay) {
            return Promise.resolve({ opened: false, reason: 'no-overlay', intent });
        }

        if (pendingDeferredIntent) {
            intent = mergeLaunchIntents(pendingDeferredIntent, intent) ?? intent;
            pendingDeferredIntent = null;
        }

        if (bootPhase === 'booting' && bootPromise) {
            if (intent.source !== 'auto') {
                markLocalCloseTokensReopened();
            }
            if (inFlightBoot && intent.source === 'auto') return bootPromise;
            if (!inFlightBoot || pendingIntent) {
                queueBootIntent(intent);
            } else if (intentNeedsUpgrade(inFlightBoot.intent, intent)) {
                queueBootIntent(intent, inFlightBoot.intent);
            } else if (inFlightBoot.intent.source === 'tutorial' && intent.source !== 'tutorial') {
                // The current open satisfies these callers unless the host rejects it.
                inFlightBoot.fallback = mergeLaunchIntents(inFlightBoot.fallback, intent);
            }
            return bootPromise;
        }

        const machine = getMachine();
        if (bootPhase === 'ready') {
            const legacySeparateWindowMinimized = !!(
                isElectronChatWindow()
                && !isSameWindowHost()
                && !(machine && machine.isAuthoritativeSnapshotDriven())
                && !overlay.hidden
                && machine
                && machine.isMinimized()
            );
            // `auto` is strictly a one-shot page-startup trigger (app-chat-adapter.js on load
            // + Electron preload _tryAutoOpen on DOMContentLoaded). Once `bootPhase === 'ready'`,
            // any late `auto` is an idempotent no-op and must not reopen a chat the user already closed.
            if (intent.source === 'auto' && intent.auto && !legacySeparateWindowMinimized) {
                return Promise.resolve({
                    opened: false,
                    ignored: true,
                    reason: 'already-ready-auto',
                    bootPhase,
                    intent,
                });
            }
            const readyGen = launchGeneration;
            markLocalCloseTokensReopened();
            prewarmUserDisplayName();
            return ensureBundleLoaded()
                .then<LaunchOutcome>(function () {
                    if (readyGen !== launchGeneration) {
                        return { opened: false, cancelled: true, reason: 'stale-generation', intent };
                    }
                    const result = applyOpenWithIntent(intent, readyGen);
                    if (result.delegatedToHost && result.promise) {
                        return result.promise.then(function (response: ChatSurfaceCommandResult) {
                            return resolveAuthoritativeOpenOutcome(result, response, readyGen, getMachine());
                        });
                    }
                    return result;
                })
                .catch(function (error: unknown) {
                    if (readyGen !== launchGeneration) {
                        return { opened: false, cancelled: true, reason: 'stale-generation', intent };
                    }
                    if (typeof console !== 'undefined' && typeof console.error === 'function') {
                        console.error('[ReactChatWindow] open failed:', error);
                    }
                    showToast(getI18nText('chat.reactWindowLoadFailed', '聊天框资源加载失败'), 3500);
                    return { opened: false, error, intent };
                });
        }

        bootPhase = 'booting';
        bootAttemptId += 1;
        const thisAttemptId = bootAttemptId;
        queueBootIntent(intent);
        inFlightBoot = null;
        const bootGen = launchGeneration;
        markLocalCloseTokensReopened();
        prewarmUserDisplayName();

        const snapshotSyncPromise = ensureAuthoritativeSnapshotSynced();
        const readyGate = snapshotSyncPromise
            ? Promise.all([ensureBundleLoaded(), snapshotSyncPromise])
            : ensureBundleLoaded();

        function finalizeBootAttempt(outcome: LaunchOutcome): LaunchOutcome {
            if (thisAttemptId === bootAttemptId) {
                inFlightBoot = null;
                bootPromise = null;
                if (outcome && outcome.opened) {
                    bootPhase = 'ready';
                } else if (openTransitionsCount > 0) {
                    bootPhase = 'ready';
                } else if (bootPhase === 'booting') {
                    bootPhase = 'idle';
                }
            }
            return outcome;
        }

        function runAuthoritativeBootIntent(nextIntent: NormalizedLaunchIntent): Promise<LaunchOutcome> {
            if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                return Promise.resolve({ opened: false, cancelled: true, reason: 'stale-generation', intent: nextIntent });
            }
            const attempt = {
                intent: nextIntent,
                fallback: nextIntent.source === 'tutorial' ? pendingNonTutorialIntent : null,
            };
            pendingNonTutorialIntent = null;
            inFlightBoot = attempt;
            function getFallback(): NormalizedLaunchIntent | null {
                // An explicit fallback would clear a close reported in the latest snapshot.
                if (attempt.fallback && getMachine()?.getState().suppressions.includes('user-closed')) return null;
                return attempt.fallback;
            }
            const result = applyOpenWithIntent(nextIntent, bootGen);
            if (!result.opened) {
                const fallback = result.ignored || result.cancelled ? getFallback() : null;
                if (fallback) return runAuthoritativeBootIntent(fallback);
                return Promise.resolve(finalizeBootAttempt(result));
            }
            if (result.delegatedToHost && result.promise) {
                return result.promise.then(function (response: ChatSurfaceCommandResult) {
                    if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                        return {
                            opened: false,
                            cancelled: true,
                            reason: 'stale-generation',
                            delegatedToHost: true,
                            intent: result.intent,
                            command: result.command,
                            response,
                        };
                    }
                    // An accepted command may still be waiting for the native reveal.
                    const fallback = response?.accepted === false ? getFallback() : null;
                    if (pendingIntent) {
                        const upgradedIntent = pendingIntent;
                        pendingIntent = null;
                        pendingNonTutorialIntent = mergeLaunchIntents(fallback, pendingNonTutorialIntent);
                        return runAuthoritativeBootIntent(upgradedIntent);
                    }
                    if (fallback) return runAuthoritativeBootIntent(fallback);
                    const outcome = resolveAuthoritativeOpenOutcome(result, response, bootGen, getMachine());
                    return finalizeBootAttempt(outcome);
                });
            }
            return Promise.resolve(finalizeBootAttempt(result));
        }

        bootPromise = readyGate
            .then<LaunchOutcome>(function () {
                if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                    return { opened: false, cancelled: true, reason: 'stale-generation' };
                }
                const resolvedIntent = pendingIntent || intent;
                pendingIntent = null;
                return runAuthoritativeBootIntent(resolvedIntent);
            })
            .catch(function (error: unknown) {
                if (bootGen !== launchGeneration || thisAttemptId !== bootAttemptId) {
                    return { opened: false, cancelled: true, reason: 'stale-generation' };
                }
                pendingIntent = null;
                pendingNonTutorialIntent = null;
                inFlightBoot = null;
                bootPromise = null;
                bootPhase = 'idle';
                if (typeof console !== 'undefined' && typeof console.error === 'function') {
                    console.error('[ReactChatWindow] open failed:', error);
                }
                showToast(getI18nText('chat.reactWindowLoadFailed', '聊天框资源加载失败'), 3500);
                return { opened: false, error };
            });

        return bootPromise;
    }

    function notifyClosed(reason?: 'user' | 'programmatic', notifyOptions?: { skipHostCommand?: boolean }): void {
        const closeOpts = notifyOptions && typeof notifyOptions === 'object' ? notifyOptions : {};
        launchGeneration += 1;
        bootAttemptId += 1;
        pendingDeferredIntent = null;
        pendingIntent = null;
        pendingNonTutorialIntent = null;
        inFlightBoot = null;
        bootPromise = null;
        if (bootPhase === 'booting') {
            bootPhase = openTransitionsCount > 0 ? 'ready' : 'idle';
        }
        const machine = getMachine();
        if (!machine) return;
        if (
            closeOpts.skipHostCommand !== true
            && typeof machine.isAuthoritativeSnapshotDriven === 'function'
            && machine.isAuthoritativeSnapshotDriven()
            && typeof machine.dispatchAuthoritativeCommand === 'function'
        ) {
            const tailToken = pendingLocalCloseTokens.length > 0
                ? pendingLocalCloseTokens[pendingLocalCloseTokens.length - 1]
                : null;
            const groupId = (tailToken && !tailToken.hasOpenAfter)
                ? tailToken.groupId
                : (localCloseGroupSeq += 1);
            const closeToken = {
                groupId,
                hasOpenAfter: false,
                consumed: false,
                settledWithoutSnapshot: false,
            };
            pendingLocalCloseTokens.push(closeToken);
            Promise.resolve(machine.dispatchAuthoritativeCommand({
                protocolVersion: 1,
                clientSeq: machine.nextClientSeq(),
                rendererSession: machine.getRendererSession(),
                kind: 'request-close',
                reason: reason === 'programmatic' ? 'programmatic' : 'user',
            })).then(function (response: ChatSurfaceCommandResult) {
                const rejected = !!(response && response.accepted === false);
                const hasSnapshot = !!(
                    response && typeof response === 'object'
                    && ((response.snapshot && typeof response.snapshot === 'object')
                        || (typeof response.seq === 'number' && response.protocolVersion === 1))
                );
                const overlayNow = getOverlay();
                const overlayHidden = !overlayNow || !!overlayNow.hidden;
                const closeTeardownOwed = isAuthoritativeCloseTeardownOwed();
                if (rejected || hasSnapshot || (overlayHidden && !closeTeardownOwed)) {
                    removeLocalCloseToken(closeToken);
                } else {
                    closeToken.settledWithoutSnapshot = true;
                }
            }).catch(function () {
                removeLocalCloseToken(closeToken);
            });
            return;
        }
        if (typeof machine.setVisible === 'function') {
            machine.setVisible(false);
        }
    }

    function notifyAuthoritativeHideTeardown(): void {
        if (pendingLocalCloseTokens.length > 0) {
            const groupId = pendingLocalCloseTokens[0].groupId;
            const remaining = [];
            for (let i = 0; i < pendingLocalCloseTokens.length; i += 1) {
                const token = pendingLocalCloseTokens[i];
                if (token.groupId === groupId) {
                    token.consumed = true;
                } else {
                    remaining.push(token);
                }
            }
            pendingLocalCloseTokens = remaining;
            return;
        }
        notifyClosed('programmatic', { skipHostCommand: true });
    }

    function notifyDeferredModelReveal(): void {
        if (bootPhase === 'idle') {
            bootPhase = 'ready';
        }
        openTransitionsCount += 1;
    }

    function notifyAuthoritativeVisibleOpened(wasHidden: boolean): void {
        // Only advance idle -> ready here; when bootPhase === 'booting', keep the active
        // bootPromise in charge so concurrent opens still merge into pendingIntent in causal order.
        if (wasHidden && bootPhase === 'idle') {
            bootPhase = 'ready';
        }
        if (pendingLocalCloseTokens.length > 0) {
            pendingLocalCloseTokens = pendingLocalCloseTokens.filter(function (token) {
                return !token.settledWithoutSnapshot;
            });
        }
        emitOpenedTransitionOnce(wasHidden);
    }

    function handleModelManagerHiddenChange(hidden: boolean): boolean {
        if (isElectronChatWindow()) return false;
        if (hidden || !pendingDeferredIntent) return false;
        const resumed = pendingDeferredIntent;
        pendingDeferredIntent = null;
        openWindow({
            source: resumed.source,
            requireExpanded: resumed.requireExpanded,
            desiredCompactState: resumed.desiredCompactState,
            tutorialLease: resumed.tutorialLease,
        });
        return true;
    }

    function getState(): LaunchState {
        return {
            bootPhase,
            launchGeneration,
            initialMinimizedHandled,
            pendingIntent: pendingIntent ? Object.assign({}, pendingIntent) : null,
            lastResolvedIntent: lastResolvedIntent ? Object.assign({}, lastResolvedIntent) : null,
            pendingDeferredIntent: pendingDeferredIntent ? Object.assign({}, pendingDeferredIntent) : null,
            pendingOpenAfterModelManagerHidden: !!pendingDeferredIntent,
            openTransitionsCount,
        };
    }

    return {
        LAUNCH_SOURCE_PRIORITY,
        normalizeLaunchIntent,
        mergeLaunchIntents,
        openWindow,
        notifyClosed,
        notifyAuthoritativeHideTeardown,
        notifyDeferredModelReveal,
        notifyAuthoritativeVisibleOpened,
        handleModelManagerHiddenChange,
        getState,
    };
}

export function initBootstrapLaunchCoordinator(
    targetWindow?: LaunchWindow,
    targetDocument?: LaunchDocument,
): ReturnType<typeof createChatWindowLaunchCoordinator> {
    const w = targetWindow || getDefaultWindow();
    const doc = targetDocument || getDefaultDocument(w);
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getChatHostContext(w);

    const boundCreate = function (config?: ChatWindowLaunchCoordinatorConfig) {
        const merged: ChatWindowLaunchCoordinatorConfig = Object.assign(
            { window: w, document: doc, parts: I },
            config && typeof config === 'object' ? config : {},
        );
        return createChatWindowLaunchCoordinator(merged);
    };

    I.LAUNCH_SOURCE_PRIORITY = LAUNCH_SOURCE_PRIORITY;
    I.normalizeLaunchIntent = normalizeLaunchIntent;
    I.mergeLaunchIntents = mergeLaunchIntents;
    I.createChatWindowLaunchCoordinator = boundCreate;
    I.launchCoordinator = boundCreate();
    return I.launchCoordinator;
}
