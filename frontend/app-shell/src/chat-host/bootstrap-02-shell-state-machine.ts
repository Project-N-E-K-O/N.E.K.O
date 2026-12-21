/**
 * frontend/app-shell/src/chat-host/bootstrap-02-shell-state-machine.ts
 * Single authoritative renderer shell state machine for surfaceMode
 * ('full' | 'compact' | 'minimized'), restorable mode, compactChatState,
 * visibility, and priority leases (migrated from
 * `static/app/app-react-chat-window/bootstrap-02-shell-state-machine.js`).
 *
 * Contract:
 * - Merges legacy `I.minimized`, `I.state.chatSurfaceMode`, and
 *   `I.state.compactChatState` into one authoritative source so they can never
 *   split or drift apart.
 * - Exposes `Object.defineProperty(I, 'minimized', { get, set })` transition
 *   shim (reads `surfaceMode === 'minimized'`, routes writes through the state
 *   machine with a dev warning) while keeping `window.reactChatWindowHost.getState().minimized`
 *   intact as a read-only public contract.
 * - When Electron authoritative snapshots are enabled (`supportsSurfaceSnapshot`),
 *   forbids local optimistic writes to host-authoritative fields (including
 *   `surfaceMode`, `lastRestorableSurfaceMode`, `visible`, `suppressions`, and
 *   `leases`) and converges strictly through `applyAuthoritativeSnapshot(snapshot)`
 *   (monotonic `seq`, FIFO subscriber delivery).
 * - Pure Web / legacy Electron runs the isomorphic local reducer.
 *
 * Strictly zero top-level side effects: `I.shellStateMachine` and
 * `I.minimized` shim are attached only when `initBootstrapShellStateMachine()` runs.
 */

import type { ChatSurfaceMode } from '@neko/shared-contracts';
import type { LeaseInput, LeaseRelease, LeaseResult, SurfaceRect } from './host-contracts';
import { getChatHostContext, resolveChatHostContext, type ChatHostContext } from './context';

import {
    type ChatSurfaceCommand, type ChatSurfaceCommandResult, type ChatSurfaceOwnerLease,
    type ChatSurfaceSnapshot, type CompactChatState, type MinimizedImplementation, type RestorableChatSurfaceMode,
    CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
    VALID_COMPACT_CHAT_STATES,
    VALID_MINIMIZED_IMPLEMENTATIONS,
} from '@neko/shared-contracts/chat-surface-protocol';

const SURFACE_MODES = ['full', 'compact', 'minimized'] as const;
const RESTORABLE_SURFACE_MODES = ['full', 'compact'] as const;
const COMPACT_CHAT_STATES = VALID_COMPACT_CHAT_STATES;
const SNAPSHOT_EVENT_NAME = CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT;
// Renew halfway through the desktop audio-message TTL (120s), only after a successful reply.
const AUDIO_LEASE_TTL_MS = 120_000;
const AUDIO_LEASE_RENEW_MS = AUDIO_LEASE_TTL_MS / 2;
const AUDIO_RETRY_DELAYS_MS = [5_000, 10_000, 20_000] as const;

export const LEASE_PRIORITIES = Object.freeze({
    'tutorial': 90,
    'theater': 80,
    'audio-message': 70,
    'nekopower-ask': 65,
    'game': 50,
    'idle-dock': 30,
});

export const HARD_VISIBILITY_SUPPRESSIONS = Object.freeze([
    'hide-all',
    'user-closed',
    'drawing-guess',
    'auto-show-suppressed',
    'storage-gate',
]);

type LeaseOwner = keyof typeof LEASE_PRIORITIES;
type RankedLease = ChatSurfaceOwnerLease & { priority: number };
type LeaseMap = Partial<Record<LeaseOwner, RankedLease>>;

// A desktop bridge can deliver numeric strings. The state machine keeps the
// original snapshot for replay and orders updates by the normalized sequence.
type SnapshotInput = {
    [K in keyof ChatSurfaceSnapshot]: K extends 'seq' ? string | number : ChatSurfaceSnapshot[K]
};

interface ShellState {
    surfaceMode: ChatSurfaceMode;
    lastRestorableSurfaceMode: RestorableChatSurfaceMode;
    basePresentation: 'expanded' | 'minimized';
    compactPresentation: string;
    compactChatState: CompactChatState;
    visible: boolean;
    renderActive: boolean;
    suppressions: string[];
    leases: LeaseMap;
    ownerLease: ChatSurfaceOwnerLease | null;
    activeGameRoute: ChatSurfaceSnapshot['activeGameRoute'] | null;
    userOverriddenGameRoundKey: string | null;
    authoritativeSnapshotActive: boolean;
    lastSnapshotSeq: number;
    lastSnapshotEpoch: string | null;
    retiredSnapshotEpochs: Record<string, true>;
    lastSnapshot: SnapshotInput | null;
    initialMinimized: boolean;
    hostKind: string;
    hostKindExplicit: boolean;
    minimizedImplementation: MinimizedImplementation | null;
    hostDragActive: boolean;
    clientSeq: number;
    rendererSession: string;
    deprecatedMinimizedWriteCount: number;
}

type ShellView = Omit<ShellState, 'retiredSnapshotEpochs' | 'lastSnapshot' | 'clientSeq' | 'rendererSession'>
    & { minimized: boolean };
type ModeChange = { previousMode: ChatSurfaceMode; mode: ChatSurfaceMode };
type SnapshotChange = ModeChange & { previousVisible: boolean; visible: boolean; seq: number };
type ShellChange =
    | (SnapshotChange & { kind: 'authoritative-snapshot'; snapshot: SnapshotInput })
    | (ModeChange & { kind: 'local-surface-mode'; source: string })
    | (ModeChange & { kind: 'view-props-surface-mode' })
    | (ModeChange & { kind: 'request-surface-mode'; source: string; owner: string | null })
    | { kind: 'lease-acquired'; owner: LeaseOwner; lease: RankedLease; ownerLease: ChatSurfaceOwnerLease | null }
    | { kind: 'lease-released'; owner: LeaseOwner; ownerLease: ChatSurfaceOwnerLease | null };
type ShellEvent = ShellChange & { state: ShellView };
type ShellListener = (payload: ShellEvent) => void;

interface ModeOptions {
    owner?: string;
    source?: string;
    roundKey?: string;
    force?: boolean;
    fromCompactMinimizeButton?: boolean;
    userAction?: boolean;
    preserveRestorable?: boolean;
    isSameWindowHost?: boolean;
    preserveMinimizedShell?: boolean;
    anchorRect?: SurfaceRect;
}

type SnapshotResult =
    | { applied: false; reason: string; state: ShellView }
    | (SnapshotChange & { applied: true; state: ShellView });
type CommitResult = ModeChange & { state: ShellView } & (
    | { accepted: true; changed: boolean }
    | { accepted: false; delegatedToHost: true }
);
type RequestResult = ModeChange & (
    | { accepted: true; changed: boolean; state: ShellView }
    | { accepted: false; blocked: true; reason: string; ownerLease: ChatSurfaceOwnerLease | null }
    | {
        accepted: false; delegatedToHost: true; requestedMode: ChatSurfaceMode;
        command: ChatSurfaceCommand; promise: Promise<ChatSurfaceCommandResult>;
    }
);

interface SnapshotSource {
    capabilities?: { supportsSurfaceSnapshot?: boolean };
    supportsSurfaceSnapshot?: boolean;
    getLatestSnapshot?(): SnapshotInput | null;
    dispatchCommand?(command: ChatSurfaceCommand): ChatSurfaceCommandResult | Promise<ChatSurfaceCommandResult>;
}
interface AudioLease {
    leaseId: string;
    isCurrentHost: () => boolean;
    timer?: number;
    collapse?: 'pending' | 'dismissed' | 'revoked';
    acquireFailed?: boolean;
    onlyIfVacant?: boolean;
    revokedDuringCollapse?: boolean;
    confirmHandoff?: () => void;
    validUntil?: number;
}
interface AudioRestore {
    lease: AudioLease;
    clientSeq: number;
    previousSeq: number;
    waitingFor?: 'expansion' | 'owner';
}
interface AudioRelease {
    lease: AudioLease;
    status: 'sending' | 'queued' | 'failed';
}
type ShellWindow = Partial<Pick<Window, 'addEventListener' | 'document' | 'setTimeout' | 'clearTimeout'>> & {
    reactChatWindowHost?: unknown;
    __LANLAN_IS_ELECTRON_PET__?: boolean;
    nekoDesktopHost?: { chatSurface?: SnapshotSource };
    // Legacy standby windows can expose just the idle target probe.
    nekoChatWindow?: SnapshotSource & { isIdleTargetAvailable?(): boolean };
};

function isLeaseOwner(value: unknown): value is LeaseOwner {
    return typeof value === 'string' && Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, value);
}

function isInlineSnapshot(result: ChatSurfaceCommandResult): result is ChatSurfaceSnapshot {
    return typeof result.seq === 'number' && result.protocolVersion === 1;
}

export interface ChatShellStateMachineConfig {
    window?: ShellWindow;
    parts?: ChatHostContext;
    eventTarget?: ShellWindow;
    now?: () => number;
    initialSurfaceMode?: ChatSurfaceMode;
    initialRestorableSurfaceMode?: RestorableChatSurfaceMode;
    initialCompactChatState?: CompactChatState;
    coerceMode?: (mode: unknown) => ChatSurfaceMode;
    supportsSurfaceSnapshot?: boolean | (() => boolean);
    isAudioMessageActive?: () => boolean;
    dispatchCommand?: SnapshotSource['dispatchCommand'];
    getDesktopChatSurface?: () => SnapshotSource | null;
    onDeprecatedMinimizedWrite?: (nextMinimized: boolean, meta: { previousMode: string; count: number }) => void;
}

function getDefaultWindow(): ShellWindow {
    if (typeof window !== 'undefined') return window;
    return globalThis;
}

function normalizeSurfaceMode(mode: unknown): ChatSurfaceMode {
    return SURFACE_MODES.find(candidate => candidate === mode) ?? 'compact';
}

function normalizeRestorableSurfaceMode(mode: unknown): RestorableChatSurfaceMode {
    return RESTORABLE_SURFACE_MODES.find(candidate => candidate === mode) ?? 'compact';
}

function normalizeCompactChatState(mode: unknown): CompactChatState {
    return COMPACT_CHAT_STATES.find(candidate => candidate === mode) ?? 'default';
}

function normalizeRoundKey(value: unknown): string {
    if (value === null || value === undefined) return '';
    return String(value).trim();
}

function clonePlainObject<T extends object>(value: T | null | undefined): T | null {
    if (!value || typeof value !== 'object') return null;
    return Object.assign({}, value);
}

function cloneLeasesMap(leases: LeaseMap): LeaseMap {
    const out: LeaseMap = Object.create(null);
    for (const key of Object.keys(leases)) {
        if (isLeaseOwner(key) && leases[key]) out[key] = Object.assign({}, leases[key]);
    }
    return out;
}

function isElectronPetHostWindow(targetWindow: ShellWindow): boolean {
    const win = targetWindow || getDefaultWindow();
    try {
        if (win && win.__LANLAN_IS_ELECTRON_PET__ === true) {
            const body = win.document && win.document.body;
            if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                return true;
            }
        }
    } catch (_) {}
    return false;
}

function mapCommandSource(source: unknown): string {
    if (
        source === 'user-button'
        || source === 'user-ball-click'
        || source === 'hotkey'
        || source === 'tray'
        || source === 'programmatic'
        || source === 'startup-default'
    ) {
        return source;
    }
    if (source === 'user') return 'user-button';
    return 'programmatic';
}

function deriveEffectiveSurfaceModeFromSnapshot(
    snapshot: SnapshotInput,
    coerceMode: (mode: unknown) => ChatSurfaceMode,
): ChatSurfaceMode {
    if (SURFACE_MODES.some(mode => mode === snapshot.effectiveSurfaceMode)) {
        return coerceMode(snapshot.effectiveSurfaceMode);
    }
    if (
        snapshot.compactPresentation === 'minimized-self-ball'
        || snapshot.compactPresentation === 'minimized-external-ball'
    ) {
        return 'minimized';
    }
    return coerceMode(snapshot.surfaceMode);
}

function deriveDesiredPresentationFromState(state: ShellState) {
    let winner: RankedLease | null = null;
    for (const lease of Object.values(state.leases)) {
        if (!lease) continue;
        if (
            lease.owner === 'game'
            && lease.roundKey
            && lease.roundKey === state.userOverriddenGameRoundKey
        ) {
            continue;
        }
        if (
            !winner
            || lease.priority > winner.priority
            || (lease.priority === winner.priority
                && lease.acquiredAt !== undefined && winner.acquiredAt !== undefined
                && lease.acquiredAt > winner.acquiredAt)
        ) {
            winner = lease;
        }
    }
    return {
        ownerLease: winner ? Object.assign({}, winner) : null,
        desired: winner?.desiredPresentation ?? state.basePresentation,
    };
}

export function createChatShellStateMachine(config?: ChatShellStateMachineConfig) {
    const opts: ChatShellStateMachineConfig = config && typeof config === 'object' ? config : {};
    const targetWindow = opts.window || getDefaultWindow();
    let I = resolveChatHostContext(targetWindow, opts.parts);
    let fallbackCoerceFn: ChatHostContext['coerceChatSurfaceModeForHost'] | null = null;
    const nowFn = typeof opts.now === 'function' ? opts.now : () => Date.now();
    const listeners: ShellListener[] = [];
    const notifyQueue: ShellEvent[] = [];
    let isNotifying = false;
    let shimWarnedOnce = false;
    let snapshotBridgeInstalled = false;
    let audioLease: AudioLease | null = null;
    let pendingAudioRestore: AudioRestore | undefined;
    let pendingAudioRelease: AudioRelease | undefined;
    let audioDocumentActive = true;

    const state: ShellState = {
        surfaceMode: normalizeSurfaceMode(opts.initialSurfaceMode || 'compact'),
        lastRestorableSurfaceMode: normalizeRestorableSurfaceMode(opts.initialRestorableSurfaceMode || 'compact'),
        basePresentation: 'expanded',
        compactPresentation: 'expanded',
        compactChatState: normalizeCompactChatState(opts.initialCompactChatState || 'default'),
        visible: false,
        renderActive: false,
        suppressions: [],
        leases: Object.create(null),
        ownerLease: null,
        activeGameRoute: null,
        userOverriddenGameRoundKey: null,
        authoritativeSnapshotActive: false,
        lastSnapshotSeq: -1,
        lastSnapshotEpoch: null,
        retiredSnapshotEpochs: Object.create(null),
        lastSnapshot: null,
        initialMinimized: false,
        hostKind: 'standalone',
        hostKindExplicit: false,
        minimizedImplementation: null,
        hostDragActive: false,
        clientSeq: 0,
        rendererSession: 'shell-' + nowFn() + '-' + Math.floor(Math.random() * 1e6),
        deprecatedMinimizedWriteCount: 0,
    };

    if (state.surfaceMode === 'full' || state.surfaceMode === 'compact') {
        state.lastRestorableSurfaceMode = state.surfaceMode;
    }

    function defaultGetDesktopChatSurface(): SnapshotSource | null {
        if (isElectronPetHostWindow(targetWindow)) {
            return null;
        }
        try {
            return targetWindow && targetWindow.nekoDesktopHost && targetWindow.nekoDesktopHost.chatSurface
                ? targetWindow.nekoDesktopHost.chatSurface
                : null;
        } catch (_) {
            return null;
        }
    }

    function defaultSupportsAuthoritativeSurfaceSnapshot(): boolean {
        try {
            const chatSurface = defaultGetDesktopChatSurface();
            if (chatSurface) {
                if (
                    chatSurface.capabilities
                    && typeof chatSurface.capabilities.supportsSurfaceSnapshot === 'boolean'
                ) {
                    return chatSurface.capabilities.supportsSurfaceSnapshot === true;
                }
                if (typeof chatSurface.supportsSurfaceSnapshot === 'boolean') {
                    return chatSurface.supportsSurfaceSnapshot === true;
                }
            }
            if (targetWindow && targetWindow.nekoChatWindow) {
                if (
                    targetWindow.nekoChatWindow.capabilities
                    && typeof targetWindow.nekoChatWindow.capabilities.supportsSurfaceSnapshot === 'boolean'
                ) {
                    return targetWindow.nekoChatWindow.capabilities.supportsSurfaceSnapshot === true;
                }
                if (typeof targetWindow.nekoChatWindow.supportsSurfaceSnapshot === 'boolean') {
                    return targetWindow.nekoChatWindow.supportsSurfaceSnapshot === true;
                }
            }
            if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function defaultDispatchDesktopCommand(command: ChatSurfaceCommand): Promise<ChatSurfaceCommandResult> {
        try {
            const chatSurface = defaultGetDesktopChatSurface();
            if (chatSurface && typeof chatSurface.dispatchCommand === 'function') {
                return Promise.resolve(chatSurface.dispatchCommand(command));
            }
        } catch (error) {
            return Promise.resolve({ accepted: false, error });
        }
        return Promise.resolve({ accepted: false, reason: 'no-desktop-dispatcher' });
    }

    function coerceMode(mode: unknown): ChatSurfaceMode {
        if (typeof opts.coerceMode === 'function') {
            return normalizeSurfaceMode(opts.coerceMode(mode));
        }
        const liveParts = targetWindow && getChatHostContext(targetWindow);
        const coerceFn =
            (typeof I.coerceChatSurfaceModeForHost === 'function'
                ? I.coerceChatSurfaceModeForHost
                : null)
            || (liveParts && typeof liveParts.coerceChatSurfaceModeForHost === 'function'
                ? liveParts.coerceChatSurfaceModeForHost
                : null)
            || fallbackCoerceFn;
        if (coerceFn) {
            return normalizeSurfaceMode(coerceFn(normalizeSurfaceMode(mode)));
        }
        return normalizeSurfaceMode(mode);
    }

    function coerceRestorable(mode: unknown): RestorableChatSurfaceMode {
        const coerced = coerceMode(mode);
        return coerced === 'minimized' ? normalizeRestorableSurfaceMode(state.lastRestorableSurfaceMode) : coerced;
    }

    function isAuthoritativeSnapshotDriven(): boolean {
        if (state.authoritativeSnapshotActive) return true;
        if (typeof opts.supportsSurfaceSnapshot === 'function') {
            return !!opts.supportsSurfaceSnapshot();
        }
        if (typeof opts.supportsSurfaceSnapshot === 'boolean') {
            return opts.supportsSurfaceSnapshot;
        }
        return defaultSupportsAuthoritativeSurfaceSnapshot();
    }

    function isAudioMessageActiveNow(): boolean {
        if (typeof opts.isAudioMessageActive === 'function') {
            return !!opts.isAudioMessageActive();
        }
        if (typeof I.isAudioMessageActive === 'function') {
            return !!I.isAudioMessageActive();
        }
        return !!(I.state && I.state.audioMessageActive);
    }

    // FIFO drain queue ensures re-entrant transitions inside a subscriber
    // never deliver newer snapshots to downstream subscribers before older ones.
    function notify(change: ShellChange): void {
        const snapshot = getState();
        const payload = Object.assign({ state: snapshot }, change);
        notifyQueue.push(payload);
        if (isNotifying) return;
        isNotifying = true;
        try {
            while (notifyQueue.length > 0) {
                const nextPayload = notifyQueue.shift();
                if (!nextPayload) break;
                const copy = listeners.slice();
                for (let i = 0; i < copy.length; i += 1) {
                    try {
                        copy[i](nextPayload);
                    } catch (error) {
                        if (typeof console !== 'undefined' && typeof console.error === 'function') {
                            console.error('[ChatShellStateMachine] subscriber failed:', error);
                        }
                    }
                }
            }
        } finally {
            isNotifying = false;
        }
    }

    function nextClientSeq(): number {
        state.clientSeq += 1;
        return state.clientSeq;
    }

    function dispatchAuthoritativeCommand(command: ChatSurfaceCommand): Promise<ChatSurfaceCommandResult> {
        const restoringAudio = pendingAudioRestore !== undefined && command.clientSeq === pendingAudioRestore.clientSeq
            && command.kind === 'request-surface-mode' && command.source === 'user-ball-click';
        const audio = command.owner === 'audio-message' || restoringAudio
            || (command.kind === 'request-surface-mode' && command.mode === 'minimized'
                && command.source === 'user-button' && audioLease?.collapse === 'pending')
            ? { lease: audioLease, isCurrentHost: audioLease?.isCurrentHost ?? audioHostGuard() }
            : null;
        const dispatcher = typeof opts.dispatchCommand === 'function'
            ? opts.dispatchCommand
            : defaultDispatchDesktopCommand;
        let resultPromise: Promise<ChatSurfaceCommandResult>;
        try {
            resultPromise = Promise.resolve(dispatcher(command));
        } catch (error) {
            return Promise.resolve({ accepted: false, error });
        }
        return resultPromise.then(function (response) {
            // Desktop also broadcasts snapshots to managed windows. Never replay
            // a stale command reply over a new draft or a replacement document.
            if (audio) {
                const stale = restoringAudio
                    ? pendingAudioRestore?.clientSeq !== command.clientSeq || audio.lease?.leaseId !== audioLease?.leaseId
                    : audio.lease !== audioLease;
                if (stale || !audio.isCurrentHost()) return response;
            }
            if (restoringAudio && response?.accepted === false && (!response.error || response.reason)) {
                pendingAudioRestore = undefined;
            }
            // Contract A6.2: consume returned authoritative snapshot even when accepted === false.
            if (response && typeof response === 'object') {
                if (response.snapshot && typeof response.snapshot === 'object') {
                    applyAuthoritativeSnapshot(response.snapshot);
                } else if (isInlineSnapshot(response)) {
                    applyAuthoritativeSnapshot(response);
                }
            }
            return response;
        }).catch(function (error: unknown) {
            return { accepted: false, error };
        });
    }

    function recomputeDerivedLeases() {
        const derived = deriveDesiredPresentationFromState(state);
        state.ownerLease = derived.ownerLease;
        return derived;
    }

    function getSurfaceMode(): ChatSurfaceMode {
        return coerceMode(state.surfaceMode);
    }

    function isMinimized(): boolean {
        return getSurfaceMode() === 'minimized';
    }

    function getCompactChatState(): CompactChatState {
        return normalizeCompactChatState(state.compactChatState);
    }

    function setCompactChatState(nextCompactState: CompactChatState): CompactChatState {
        state.compactChatState = normalizeCompactChatState(nextCompactState);
        return state.compactChatState;
    }

    function getLastRestorableSurfaceMode(): RestorableChatSurfaceMode {
        return coerceRestorable(state.lastRestorableSurfaceMode);
    }

    function setLastRestorableSurfaceMode(mode: RestorableChatSurfaceMode): RestorableChatSurfaceMode {
        // Hard invariant: never optimistically overwrite restorable mode under Electron snapshot authority.
        if (isAuthoritativeSnapshotDriven()) {
            return getLastRestorableSurfaceMode();
        }
        const coerced = coerceMode(mode);
        if (coerced === 'full' || coerced === 'compact') {
            state.lastRestorableSurfaceMode = coerced;
        }
        return getLastRestorableSurfaceMode();
    }

    function getState(): ShellView {
        const mode = getSurfaceMode();
        return {
            surfaceMode: mode,
            minimized: mode === 'minimized',
            lastRestorableSurfaceMode: getLastRestorableSurfaceMode(),
            basePresentation: state.basePresentation,
            compactPresentation: state.compactPresentation,
            compactChatState: getCompactChatState(),
            visible: state.visible,
            renderActive: state.renderActive,
            suppressions: state.suppressions.slice(),
            ownerLease: clonePlainObject(state.ownerLease),
            leases: cloneLeasesMap(state.leases),
            activeGameRoute: clonePlainObject(state.activeGameRoute),
            userOverriddenGameRoundKey: state.userOverriddenGameRoundKey,
            authoritativeSnapshotActive: isAuthoritativeSnapshotDriven(),
            lastSnapshotSeq: state.lastSnapshotSeq,
            lastSnapshotEpoch: state.lastSnapshotEpoch,
            initialMinimized: state.initialMinimized,
            hostKind: state.hostKind,
            hostKindExplicit: state.hostKindExplicit === true,
            minimizedImplementation: state.minimizedImplementation,
            hostDragActive: state.hostDragActive,
            deprecatedMinimizedWriteCount: state.deprecatedMinimizedWriteCount,
        };
    }

    function applyAuthoritativeSnapshot(snapshot: SnapshotInput): SnapshotResult {
        if (isElectronPetHostWindow(opts.eventTarget || targetWindow)) {
            return { applied: false, reason: 'pet-host-ignored', state: getState() };
        }
        if (typeof I.isValidIncomingSnapshot === 'function') {
            if (!I.isValidIncomingSnapshot(snapshot)) {
                return { applied: false, reason: 'invalid-snapshot', state: getState() };
            }
        } else if (
            !snapshot
            || typeof snapshot !== 'object'
            || Array.isArray(snapshot)
            || (snapshot.protocolVersion !== undefined && Number(snapshot.protocolVersion) !== 1)
        ) {
            return { applied: false, reason: 'invalid-snapshot', state: getState() };
        }
        const seq = Number(snapshot.seq);
        const rawEpoch = snapshot.hostSession !== undefined && snapshot.hostSession !== null
            ? String(snapshot.hostSession).trim()
            : (snapshot.epoch !== undefined && snapshot.epoch !== null ? String(snapshot.epoch).trim() : '');
        const incomingEpoch = rawEpoch || null;
        if (!incomingEpoch && state.lastSnapshotEpoch) {
            return { applied: false, reason: 'stale-epoch', state: getState() };
        }
        if (incomingEpoch && state.retiredSnapshotEpochs[incomingEpoch] === true) {
            return { applied: false, reason: 'stale-epoch', state: getState() };
        }
        const epochChanged = !!(incomingEpoch && state.lastSnapshotSeq >= 0 && incomingEpoch !== state.lastSnapshotEpoch);
        if (
            epochChanged
            && state.lastSnapshotEpoch
            && Number.isFinite(Number(incomingEpoch))
            && Number.isFinite(Number(state.lastSnapshotEpoch))
            && Number(incomingEpoch) < Number(state.lastSnapshotEpoch)
        ) {
            return { applied: false, reason: 'stale-epoch', state: getState() };
        }
        if (!Number.isFinite(seq) || (!epochChanged && seq <= state.lastSnapshotSeq)) {
            return { applied: false, reason: 'stale-seq', state: getState() };
        }

        const previousMode = getSurfaceMode();
        const previousVisible = state.visible;
        if (epochChanged && state.lastSnapshotEpoch) {
            retireAudioLease();
            state.retiredSnapshotEpochs[state.lastSnapshotEpoch] = true;
        }
        const previousSeq = state.lastSnapshotSeq;
        const wasFolded = previousMode === 'minimized' || state.compactPresentation === 'restoring';
        state.lastSnapshotSeq = seq;
        if (incomingEpoch) {
            state.lastSnapshotEpoch = incomingEpoch;
        }
        state.lastSnapshot = clonePlainObject(snapshot);
        state.authoritativeSnapshotActive = true;

        const nextMode = deriveEffectiveSurfaceModeFromSnapshot(snapshot, coerceMode);
        state.surfaceMode = nextMode;

        if (snapshot.surfaceMode === 'full' || snapshot.surfaceMode === 'compact') {
            state.lastRestorableSurfaceMode = coerceRestorable(snapshot.surfaceMode);
        } else if (nextMode === 'full' || nextMode === 'compact') {
            state.lastRestorableSurfaceMode = nextMode;
        }

        if (snapshot.basePresentation === 'minimized' || snapshot.basePresentation === 'expanded') {
            state.basePresentation = snapshot.basePresentation;
        } else {
            state.basePresentation = nextMode === 'minimized' ? 'minimized' : 'expanded';
        }

        if (typeof snapshot.compactPresentation === 'string' && snapshot.compactPresentation) {
            state.compactPresentation = snapshot.compactPresentation;
        } else {
            state.compactPresentation = nextMode === 'minimized' ? 'minimized-self-ball' : 'expanded';
        }

        state.visible = snapshot.visible === true;
        state.renderActive = snapshot.renderActive === true;
        state.suppressions = Array.isArray(snapshot.suppressions) ? snapshot.suppressions.slice() : [];
        const previousOwner = state.ownerLease;
        state.ownerLease = clonePlainObject(snapshot.ownerLease);
        // The desktop broadcasts a successful button collapse before its IPC
        // reply. Only the transition that removed this very lease is proof.
        if (audioLease?.collapse === 'pending' && seq === previousSeq + 1
            && previousOwner?.owner === 'audio-message' && previousOwner.leaseId === audioLease.leaseId
            && snapshot.reason === 'presentation-change' && snapshot.basePresentation === 'minimized'
            && snapshot.effectiveSurfaceMode === 'minimized' && audioLease.isCurrentHost()
            && (snapshot.ownerLease === null || snapshot.ownerLease?.desiredPresentation === 'minimized')) {
            const confirm = audioLease.confirmHandoff;
            retireAudioLease('dismissed');
            confirm?.();
        }
        // A later fold cancels the click even if a passive expansion follows.
        // Geometry-only updates are allowed to overtake its command reply.
        if (!state.visible || nextMode === 'full' || (nextMode === 'minimized' && previousMode !== 'minimized')
            || (state.ownerLease?.owner === 'audio-message' && state.ownerLease.leaseId !== audioLease?.leaseId)) {
            pendingAudioRestore = undefined;
        }
        if (pendingAudioRelease && otherAudioOwner(pendingAudioRelease.lease)) pendingAudioRelease = undefined;
        const restore = pendingAudioRestore;
        // Legacy replies may lack a snapshot. Skip consecutive position updates
        // while the ball stays folded, but never bridge a missing sequence.
        if (restore && wasFolded && state.basePresentation === 'minimized'
            && snapshot.reason === 'bounds-change' && seq === restore.previousSeq + 1) {
            restore.previousSeq = seq;
        }
        // Only the requesting renderer receives the desktop click receipt.
        // An unmarked expansion could be a different window or a programmatic open.
        const receipt = snapshot.ballRestore;
        const confirmedClick = restore && (receipt
            ? receipt.rendererSession === state.rendererSession && receipt.clientSeq === restore.clientSeq
            : restore.waitingFor === 'expansion' && wasFolded && seq === restore.previousSeq + 1);
        const confirmedExpansion = confirmedClick && snapshot.reason === 'mode-change' && snapshot.surfaceMode === 'compact'
            && snapshot.effectiveSurfaceMode === 'compact' && snapshot.basePresentation === 'expanded'
            && (snapshot.compactPresentation === 'expanded' || snapshot.compactPresentation === 'restoring');
        if (restore && snapshot.ownerLease !== undefined && (confirmedExpansion || restore.waitingFor === 'owner')) {
            // Drain any newer fold or sibling takeover in the same snapshot batch first.
            void Promise.resolve().then(() => settleAudioRestore(restore));
        }
        state.leases = Object.create(null);
        if (
            state.ownerLease
            && isLeaseOwner(state.ownerLease.owner)
        ) {
            const ownerKey = state.ownerLease.owner;
            state.leases[ownerKey] = Object.assign(
                { priority: LEASE_PRIORITIES[ownerKey] },
                state.ownerLease,
            );
        }
        if (
            state.ownerLease
            && typeof state.ownerLease.desiredCompactState === 'string'
            && (COMPACT_CHAT_STATES as readonly string[]).indexOf(state.ownerLease.desiredCompactState) >= 0
        ) {
            state.compactChatState = normalizeCompactChatState(state.ownerLease.desiredCompactState);
        }

        state.activeGameRoute = clonePlainObject(snapshot.activeGameRoute);
        state.initialMinimized = snapshot.initialMinimized === true;
        state.hostDragActive = snapshot.hostDragActive === true;

        if (typeof snapshot.hostKind === 'string' && snapshot.hostKind) {
            // Geometry can move pet -> screen -> game without replacing the renderer or its draft.
            state.hostKind = snapshot.hostKind;
            state.hostKindExplicit = true;
        }
        if (
            typeof snapshot.minimizedImplementation === 'string'
            && (VALID_MINIMIZED_IMPLEMENTATIONS as readonly string[]).indexOf(snapshot.minimizedImplementation) >= 0
        ) {
            state.minimizedImplementation = snapshot.minimizedImplementation;
        }

        notify({
            kind: 'authoritative-snapshot',
            previousMode,
            mode: nextMode,
            previousVisible,
            visible: state.visible,
            seq,
            snapshot: Object.assign({}, state.lastSnapshot),
        });
        return {
            applied: true,
            previousMode,
            mode: nextMode,
            previousVisible,
            visible: state.visible,
            seq,
            state: getState(),
        };
    }

    function attachAuthoritativeSnapshotBridge(eventTargetWindow?: ShellWindow): boolean {
        if (snapshotBridgeInstalled) return false;
        const eventTarget = eventTargetWindow || opts.eventTarget || targetWindow;
        if (isElectronPetHostWindow(eventTarget)) return false;
        if (!eventTarget || typeof eventTarget.addEventListener !== 'function') return false;
        snapshotBridgeInstalled = true;
        eventTarget.addEventListener('pagehide', () => {
            audioDocumentActive = false;
            retireAudioLease();
        });
        eventTarget.addEventListener('pageshow', () => { audioDocumentActive = true; });
        eventTarget.addEventListener(SNAPSHOT_EVENT_NAME, function (event: Event & { detail?: SnapshotInput }) {
            const detail = event && event.detail;
            if (detail && typeof detail === 'object') {
                applyAuthoritativeSnapshot(detail);
            }
        });
        if (isAuthoritativeSnapshotDriven()) {
            const chatSurface = typeof opts.getDesktopChatSurface === 'function'
                ? opts.getDesktopChatSurface()
                : defaultGetDesktopChatSurface();
            if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
                try {
                    const cached = chatSurface.getLatestSnapshot();
                    if (cached && typeof cached === 'object') {
                        applyAuthoritativeSnapshot(cached);
                    }
                } catch (_) {}
            }
        }
        return true;
    }

    function canOwnerCollapse(owner?: string, options?: ModeOptions): boolean {
        const collapseOpts = options && typeof options === 'object' ? options : {};
        if (collapseOpts.fromCompactMinimizeButton === true || collapseOpts.force === true) {
            return true;
        }
        if (
            state.leases['audio-message']
            || (state.ownerLease && state.ownerLease.owner === 'audio-message')
            || isAudioMessageActiveNow()
        ) {
            return false;
        }
        const hasOwner = isLeaseOwner(owner);
        if (!hasOwner) {
            return true;
        }
        if (owner === 'game') {
            const requestedRoundKey = normalizeRoundKey(collapseOpts.roundKey);
            const activeGameRoundKey = state.leases.game ? normalizeRoundKey(state.leases.game.roundKey) : '';
            const effectiveRoundKey = requestedRoundKey || activeGameRoundKey;
            if (effectiveRoundKey && effectiveRoundKey === state.userOverriddenGameRoundKey) {
                return false;
            }
        }
        const requesterPriority = LEASE_PRIORITIES[owner];
        if (
            state.ownerLease
            && state.ownerLease.desiredPresentation === 'expanded'
            && Number(state.ownerLease.priority) > requesterPriority
        ) {
            return false;
        }
        for (const lease of Object.values(state.leases)) {
            if (!lease || lease.desiredPresentation !== 'expanded') continue;
            if (lease.priority > requesterPriority) {
                return false;
            }
        }
        return true;
    }

    function recordUserGameOverrideIfApplicable(nextMode: ChatSurfaceMode, options?: ModeOptions): void {
        if (nextMode === 'minimized') return;
        const meta = options && typeof options === 'object' ? options : {};
        if (meta.userAction === false) return;
        const source = String(meta.source || '');
        if (
            source === 'initial-surface-mode'
            || source === 'close-window'
            || source === 'state-chatSurfaceMode-setter'
            || source === 'view-props'
        ) {
            return;
        }
        if (state.leases.game && state.leases.game.roundKey) {
            state.userOverriddenGameRoundKey = normalizeRoundKey(state.leases.game.roundKey);
            recomputeDerivedLeases();
        }
    }

    function commitLocalSurfaceMode(nextMode: ChatSurfaceMode, options?: ModeOptions): CommitResult {
        const commitOpts = options && typeof options === 'object' ? options : {};
        const previousMode = getSurfaceMode();
        if (isAuthoritativeSnapshotDriven()) {
            // Hard invariant: never optimistically mutate surfaceMode when Electron snapshot is authoritative.
            return {
                accepted: false,
                delegatedToHost: true,
                previousMode,
                mode: previousMode,
                state: getState(),
            };
        }
        const normalized = coerceMode(nextMode);
        if (commitOpts.preserveRestorable !== true) {
            if (normalized !== 'minimized') {
                state.lastRestorableSurfaceMode = normalized;
            } else if (previousMode !== 'minimized') {
                state.lastRestorableSurfaceMode = previousMode;
            }
        }
        if (normalized === 'minimized' && commitOpts.owner === 'game') {
            const gameRoundKey = normalizeRoundKey(commitOpts.roundKey);
            if (gameRoundKey && state.userOverriddenGameRoundKey !== gameRoundKey) {
                state.userOverriddenGameRoundKey = null;
            }
        } else {
            recordUserGameOverrideIfApplicable(normalized, commitOpts);
        }
        state.surfaceMode = normalized;
        state.basePresentation = normalized === 'minimized' ? 'minimized' : 'expanded';
        state.compactPresentation = normalized === 'minimized' ? 'minimized-self-ball' : 'expanded';
        if (normalized !== previousMode) {
            notify({
                kind: 'local-surface-mode',
                source: commitOpts.source || 'commit',
                previousMode,
                mode: normalized,
            });
        }
        return {
            accepted: true,
            changed: normalized !== previousMode,
            previousMode,
            mode: normalized,
            state: getState(),
        };
    }

    function applyInitialSurfaceMode(initialMode: RestorableChatSurfaceMode): CommitResult | {
        applied: boolean;
        mode: ChatSurfaceMode;
        lastRestorableSurfaceMode: RestorableChatSurfaceMode;
        preSnapshotDefault?: boolean;
        delegatedToHost?: boolean;
        preservedMinimized?: boolean;
    } {
        const coercedRestorable = coerceRestorable(initialMode);
        if (isAuthoritativeSnapshotDriven()) {
            // Once an authoritative snapshot has arrived, never overwrite locally.
            if (state.lastSnapshotSeq >= 0) {
                return {
                    applied: false,
                    delegatedToHost: true,
                    mode: getSurfaceMode(),
                    lastRestorableSurfaceMode: getLastRestorableSurfaceMode(),
                };
            }
            // Pre-first-frame bootstrap default (e.g. /chat_full with data-initial-chat-surface-mode="full")
            // before the first authoritative snapshot arrives; unconditionally overwritten on first snapshot.
            state.lastRestorableSurfaceMode = coercedRestorable;
            state.surfaceMode = coercedRestorable;
            return {
                applied: true,
                preSnapshotDefault: true,
                mode: coercedRestorable,
                lastRestorableSurfaceMode: coercedRestorable,
            };
        }
        state.lastRestorableSurfaceMode = coercedRestorable;
        // If same-window auto-open already folded the surface before a late storage barrier
        // settled, preserve the folded state instead of forcing it back to bar mode.
        if (getSurfaceMode() === 'minimized') {
            return {
                applied: false,
                preservedMinimized: true,
                mode: 'minimized',
                lastRestorableSurfaceMode: coercedRestorable,
            };
        }
        return commitLocalSurfaceMode(coercedRestorable, {
            source: 'initial-surface-mode',
            preserveRestorable: true,
        });
    }

    function applyViewPropsSurfaceMode(nextMode: ChatSurfaceMode | undefined, options?: ModeOptions): ModeChange & {
        surfaceModeChanged: boolean;
        delegatedToHost?: boolean;
        preservedMinimized?: boolean;
        restorableModeChanged?: boolean;
        restorableMode?: RestorableChatSurfaceMode;
    } {
        const viewOpts = options && typeof options === 'object' ? options : {};
        const normalized = coerceMode(nextMode);
        const previousMode = getSurfaceMode();
        if (isAuthoritativeSnapshotDriven()) {
            // Hard invariant: do not overwrite restorable or active surfaceMode locally under snapshot authority.
            return {
                delegatedToHost: true,
                surfaceModeChanged: false,
                previousMode,
                mode: previousMode,
            };
        }
        // Page-ball hosts (same-window Electron or Web minimized ball): external viewProps updates
        // (e.g. theater performing ticks) remember the target restorable surface without splitting
        // logical surfaceMode away from the minimized DOM shell.
        if (
            previousMode === 'minimized'
            && normalized !== 'minimized'
            && (viewOpts.isSameWindowHost === true || viewOpts.preserveMinimizedShell === true)
        ) {
            const prevRestorable = state.lastRestorableSurfaceMode;
            state.lastRestorableSurfaceMode = normalized;
            return {
                surfaceModeChanged: false,
                preservedMinimized: true,
                restorableModeChanged: prevRestorable !== normalized,
                restorableMode: normalized,
                previousMode,
                mode: 'minimized',
            };
        }
        if (normalized !== 'minimized') {
            state.lastRestorableSurfaceMode = normalized;
        } else if (previousMode !== 'minimized') {
            state.lastRestorableSurfaceMode = previousMode;
        }
        const changed = normalized !== previousMode;
        state.surfaceMode = normalized;
        state.basePresentation = normalized === 'minimized' ? 'minimized' : 'expanded';
        state.compactPresentation = normalized === 'minimized' ? 'minimized-self-ball' : 'expanded';
        if (changed) {
            notify({
                kind: 'view-props-surface-mode',
                previousMode,
                mode: normalized,
            });
        }
        return {
            surfaceModeChanged: changed,
            previousMode,
            mode: normalized,
        };
    }

    function requestSurfaceMode(nextMode: ChatSurfaceMode, options?: ModeOptions): RequestResult {
        const reqOpts = options && typeof options === 'object' ? options : {};
        const target = coerceMode(nextMode);
        const previousMode = getSurfaceMode();

        if (isAuthoritativeSnapshotDriven()) {
            // The native tutorial expansion animation echoes setChatSurfaceMode('compact').
            // The lease already expanded the capsule. A second mode command would persist that
            // temporary presentation as the user's base preference.
            if (target === 'compact' && previousMode === target && !reqOpts.source && !reqOpts.userAction
                && state.ownerLease?.owner === 'tutorial') {
                return { accepted: true, changed: false, previousMode, mode: target, state: getState() };
            }
            // Desktop's button override removes the winning audio lease. Never
            // grant it to automatic collapse or a sibling with a different draft.
            const buttonLease = target === 'minimized' && reqOpts.fromCompactMinimizeButton === true
                && !reqOpts.source && audioLease?.isCurrentHost() && !audioLease.collapse
                && state.ownerLease?.owner === 'audio-message' && state.ownerLease.leaseId === audioLease.leaseId
                ? audioLease : null;
            if (buttonLease) buttonLease.collapse = 'pending';
            // The external ball can publish a restoring (already compact) snapshot before this click arrives.
            const restoringLease = target === 'compact' && reqOpts.source === 'user-ball-click'
                && audioLease?.collapse && audioLease.collapse !== 'revoked'
                && audioLease.isCurrentHost() && state.ownerLease?.owner !== 'audio-message' ? audioLease : null;
            const clientSeq = nextClientSeq();
            const command: ChatSurfaceCommand = {
                protocolVersion: 1,
                clientSeq,
                rendererSession: state.rendererSession,
                kind: 'request-surface-mode',
                mode: target,
                source: buttonLease ? 'user-button' : mapCommandSource(reqOpts.source),
            };
            if (reqOpts.anchorRect) {
                command.anchorRect = Object.assign({}, reqOpts.anchorRect);
            }
            if (buttonLease) command.leaseId = buttonLease.leaseId;
            const restore = restoringLease ? { lease: restoringLease, clientSeq, previousSeq: state.lastSnapshotSeq } : undefined;
            pendingAudioRestore = restore;
            const commandPromise = dispatchAuthoritativeCommand(command);
            if (buttonLease) void commandPromise.then(reply => settleAudioCollapse(buttonLease, reply));
            if (restore) void commandPromise.then(reply => {
                if (reply?.accepted === true) settleAudioRestore(restore);
            });
            return {
                accepted: false,
                delegatedToHost: true,
                previousMode,
                mode: previousMode,
                requestedMode: target,
                command,
                promise: commandPromise,
            };
        }

        if (target === 'minimized' && previousMode !== 'minimized') {
            if (!canOwnerCollapse(reqOpts.owner, reqOpts)) {
                return {
                    accepted: false,
                    blocked: true,
                    reason: 'lease-blocked',
                    previousMode,
                    mode: previousMode,
                    ownerLease: clonePlainObject(state.ownerLease),
                };
            }
        }

        if (target !== 'minimized') {
            state.lastRestorableSurfaceMode = target;
            state.basePresentation = 'expanded';
            recordUserGameOverrideIfApplicable(target, reqOpts);
        } else if (previousMode !== 'minimized') {
            state.lastRestorableSurfaceMode = previousMode;
            if (!reqOpts.owner) {
                state.basePresentation = 'minimized';
            }
        }

        const changed = target !== previousMode;
        state.surfaceMode = target;
        state.compactPresentation = target === 'minimized' ? 'minimized-self-ball' : 'expanded';
        if (changed) {
            notify({
                kind: 'request-surface-mode',
                source: reqOpts.source || 'request',
                owner: reqOpts.owner || null,
                previousMode,
                mode: target,
            });
        }
        return {
            accepted: true,
            changed,
            previousMode,
            mode: target,
            state: getState(),
        };
    }

    function acquireLease(leaseInput?: Partial<LeaseInput> & Pick<ChatSurfaceCommand, 'onlyIfVacant'>): LeaseResult {
        const input = leaseInput && typeof leaseInput === 'object' ? leaseInput : {};
        const owner = String(input.owner || '');
        if (!isLeaseOwner(owner)) {
            return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
        }
        const desiredPresentation = input.desiredPresentation === 'minimized' ? 'minimized' : 'expanded';
        const leaseId = typeof input.leaseId === 'string' && input.leaseId
            ? input.leaseId
            : (owner + ':' + nowFn());
        const normalizedRoundKey = normalizeRoundKey(input.roundKey);

        if (isAuthoritativeSnapshotDriven()) {
            const command: ChatSurfaceCommand = {
                protocolVersion: 1,
                clientSeq: nextClientSeq(),
                rendererSession: state.rendererSession,
                kind: 'acquire-lease',
                owner,
                leaseId,
                desiredPresentation,
            };
            if (owner === 'audio-message' && input.onlyIfVacant) command.onlyIfVacant = true;
            if (input.desiredCompactState) command.desiredCompactState = input.desiredCompactState;
            if (normalizedRoundKey) command.roundKey = normalizedRoundKey;
            const commandPromise = dispatchAuthoritativeCommand(command);
            return {
                accepted: false,
                delegatedToHost: true,
                ownerLease: clonePlainObject(state.ownerLease),
                command,
                promise: commandPromise,
            };
        }

        if (
            owner === 'game'
            && normalizedRoundKey
            && state.userOverriddenGameRoundKey !== normalizedRoundKey
        ) {
            state.userOverriddenGameRoundKey = null;
        }

        const record = {
            owner,
            leaseId,
            priority: LEASE_PRIORITIES[owner],
            desiredPresentation,
            desiredCompactState: input.desiredCompactState ? normalizeCompactChatState(input.desiredCompactState) : undefined,
            roundKey: normalizedRoundKey || undefined,
            acquiredAt: nowFn(),
        };
        state.leases[owner] = record;
        const derived = recomputeDerivedLeases();
        notify({
            kind: 'lease-acquired',
            owner,
            lease: Object.assign({}, record),
            ownerLease: derived.ownerLease,
        });
        return {
            accepted: true,
            lease: Object.assign({}, record),
            ownerLease: derived.ownerLease,
            desiredPresentation: derived.desired,
            effective: !!(derived.ownerLease && derived.ownerLease.owner === owner),
        };
    }

    function renewLease(owner: string, leaseId: string): Promise<ChatSurfaceCommandResult> {
        if (!isAuthoritativeSnapshotDriven() || !leaseId || !isLeaseOwner(owner)) {
            return Promise.resolve({ accepted: false, reason: 'invalid-renewal' });
        }
        return dispatchAuthoritativeCommand({
            protocolVersion: 1,
            clientSeq: nextClientSeq(),
            rendererSession: state.rendererSession,
            kind: 'renew-lease',
            owner,
            leaseId,
        });
    }

    function releaseLease(owner: string, options?: LeaseRelease): LeaseResult {
        const relOpts = options && typeof options === 'object' ? options : {};
        const normalizedOwner = String(owner || '');
        if (!isLeaseOwner(normalizedOwner)) {
            return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
        }
        const normalizedRoundKey = normalizeRoundKey(relOpts.roundKey);

        if (isAuthoritativeSnapshotDriven()) {
            const command: ChatSurfaceCommand = {
                protocolVersion: 1,
                clientSeq: nextClientSeq(),
                rendererSession: state.rendererSession,
                kind: 'release-lease',
                owner: normalizedOwner,
            };
            if (relOpts.leaseId) command.leaseId = String(relOpts.leaseId);
            if (normalizedRoundKey) command.roundKey = normalizedRoundKey;
            const commandPromise = dispatchAuthoritativeCommand(command);
            return {
                accepted: false,
                delegatedToHost: true,
                ownerLease: clonePlainObject(state.ownerLease),
                command,
                promise: commandPromise,
            };
        }

        const existing = state.leases[normalizedOwner];
        if (existing) {
            if (relOpts.leaseId && existing.leaseId !== String(relOpts.leaseId)) {
                return { accepted: false, reason: 'lease-id-mismatch', ownerLease: clonePlainObject(state.ownerLease) };
            }
            if (normalizedRoundKey && existing.roundKey && existing.roundKey !== normalizedRoundKey) {
                return { accepted: false, reason: 'round-key-mismatch', ownerLease: clonePlainObject(state.ownerLease) };
            }
            delete state.leases[normalizedOwner];
        }
        if (normalizedOwner === 'game') {
            state.userOverriddenGameRoundKey = null;
        }
        const derived = recomputeDerivedLeases();
        notify({
            kind: 'lease-released',
            owner: normalizedOwner,
            ownerLease: derived.ownerLease,
        });
        return {
            accepted: true,
            ownerLease: derived.ownerLease,
            desiredPresentation: derived.desired,
        };
    }

    function audioHostGuard() {
        const surface = defaultGetDesktopChatSurface();
        const dispatch = surface?.dispatchCommand;
        const document = targetWindow.document;
        const parts = I;
        const machine = I.shellStateMachine;
        return () => audioDocumentActive && I === parts && I.shellStateMachine === machine && targetWindow.document === document
            && defaultGetDesktopChatSurface() === surface && surface?.dispatchCommand === dispatch
            && isAuthoritativeSnapshotDriven();
    }

    function retireAudioLease(marker?: 'dismissed' | 'revoked') {
        pendingAudioRelease = undefined;
        if (marker !== 'dismissed') pendingAudioRestore = undefined;
        const lease = audioLease;
        if (lease?.timer !== undefined) targetWindow.clearTimeout?.(lease.timer);
        audioLease = lease && marker ? { leaseId: lease.leaseId, isCurrentHost: lease.isCurrentHost, collapse: marker } : null;
    }

    function otherAudioOwner(lease: AudioLease | null) {
        return state.ownerLease?.owner === 'audio-message' && state.ownerLease.leaseId !== lease?.leaseId;
    }

    function captureAudioHandoff() {
        if (!isAuthoritativeSnapshotDriven()) return;
        const lease = audioLease;
        const current = lease?.isCurrentHost ?? audioHostGuard();
        return {
            isCurrent: () => current() && lease === audioLease && !otherAudioOwner(lease),
            // An opted-in desktop can abort the carrier handoff if the main
            // process has already moved this lease to another renderer.
            commit: lease && !lease.collapse ? () => {
                const broadcast = new Promise<boolean>(resolve => { lease.confirmHandoff = () => resolve(true); });
                const result = requestSurfaceMode('minimized', { fromCompactMinimizeButton: true });
                if (!('promise' in result)) return false as const;
                const response = result.promise.then(reply => reply?.accepted === true);
                return Promise.race([broadcast, response]).then(accepted => {
                    lease.confirmHandoff = undefined;
                    return accepted && current() && audioLease?.leaseId === lease.leaseId && !otherAudioOwner(lease);
                });
            } : undefined,
        };
    }

    function settleAudioCollapse(lease: AudioLease, reply: ChatSurfaceCommandResult) {
        if (audioLease !== lease || !lease.isCurrentHost()) return;
        const replaced = otherAudioOwner(lease);
        const collapsed = reply?.accepted === true;
        if (collapsed || replaced || lease.revokedDuringCollapse || reply?.reason === 'lease-not-found') {
            // Keep only a marker for this draft. Late renewal replies and the
            // automatic recording -> preview transition must not reopen it.
            retireAudioLease(collapsed && !replaced ? 'dismissed' : 'revoked');
        } else {
            lease.collapse = undefined;
        }
    }

    function settleAudioRestore(restore: AudioRestore) {
        // A reply without its snapshot must still wait for the actual expansion.
        if (pendingAudioRestore !== restore) return;
        if (state.lastSnapshotSeq <= restore.previousSeq || state.surfaceMode === 'minimized'
            || (state.compactPresentation === 'restoring' && state.basePresentation === 'minimized')) {
            restore.waitingFor = 'expansion';
            return;
        }
        pendingAudioRestore = undefined;
        const lease = restore.lease;
        if (!lease.isCurrentHost() || audioLease?.leaseId !== lease.leaseId
            || audioLease.collapse === 'revoked' || !isAudioMessageActiveNow()) return;
        // The external ball can still be animating after the desktop has
        // committed the expansion. RESTORE_REQUESTED alone keeps the base folded.
        const expanding = state.compactPresentation === 'restoring' && state.lastSnapshot?.basePresentation === 'expanded';
        if (!state.visible || state.surfaceMode !== 'compact' || (state.compactPresentation !== 'expanded' && !expanding)) return;
        const winner = state.ownerLease?.owner;
        if (winner) {
            if (!isLeaseOwner(winner) || winner === 'audio-message') return;
            if (LEASE_PRIORITIES[winner] > LEASE_PRIORITIES['audio-message']) {
                // Only the winning lease is visible. Wait for the higher owner to
                // leave before we can tell whether a sibling already has audio.
                restore.waitingFor = 'owner';
                pendingAudioRestore = restore;
                return;
            }
        }
        retireAudioLease();
        syncAudioMessageLease(true, I.state?.audioMessagePhase, 'restore');
    }

    function scheduleAudioRenewal(lease: AudioLease, reply: ChatSurfaceCommandResult, sentAt: number, retries = 0) {
        // A revoked lease (including explicit user minimize) must never be re-acquired here.
        if (audioLease !== lease) return;
        if (lease.collapse === 'pending' && reply?.reason === 'lease-not-found') {
            // The desktop removes the lease before acknowledging a successful collapse.
            lease.revokedDuringCollapse = true;
            return;
        }
        if (!lease.isCurrentHost()) return retireAudioLease();
        if (reply?.reason === 'lease-not-found' || (lease.onlyIfVacant && reply?.reason === 'lease-id-mismatch')) {
            return retireAudioLease('revoked');
        }
        let delay: number;
        if (reply?.accepted === true) {
            lease.validUntil = sentAt + AUDIO_LEASE_TTL_MS;
            // The host's TTL runs while the IPC reply is in flight.
            delay = Math.max(0, sentAt + AUDIO_LEASE_RENEW_MS - nowFn());
            retries = 0;
        } else {
            // Retry transport errors only after a confirmed grant. A failed
            // request cannot move the host's original expiry forward.
            if (reply?.error == null || reply.reason || retries >= AUDIO_RETRY_DELAYS_MS.length) return;
            delay = AUDIO_RETRY_DELAYS_MS[retries++];
        }
        const validUntil = lease.validUntil;
        if (validUntil === undefined || nowFn() + delay >= validUntil) return;
        lease.timer = targetWindow.setTimeout?.(() => {
            lease.timer = undefined;
            if (audioLease !== lease) return;
            const now = nowFn();
            if (!lease.isCurrentHost()) return retireAudioLease();
            if (now >= validUntil || otherAudioOwner(lease)) return retireAudioLease('revoked');
            void renewLease('audio-message', lease.leaseId)
                .then(result => scheduleAudioRenewal(lease, result, now, retries));
        }, delay);
    }

    function releaseAudioDraft(lease: AudioLease): LeaseResult {
        // An idle notification during delivery requests one follow-up only
        // if this exact release fails. It never starts a timer or reacquires.
        const attempt: AudioRelease = { lease, status: 'sending' };
        pendingAudioRelease = attempt;
        const result = releaseLease('audio-message', { leaseId: lease.leaseId });
        if ('promise' in result) void result.promise.then(reply => {
            if (pendingAudioRelease !== attempt) return;
            if (reply?.accepted || reply?.error == null || reply.reason || !lease.isCurrentHost() || otherAudioOwner(lease)) {
                pendingAudioRelease = undefined;
            } else if (attempt.status === 'queued') {
                releaseAudioDraft(lease);
            } else {
                attempt.status = 'failed';
            }
        });
        return result;
    }

    function syncAudioMessageLease(active: boolean, phase?: string, source?: 'restore'): LeaseResult {
        const release = pendingAudioRelease;
        if (!active && release && release.lease.isCurrentHost() && !otherAudioOwner(release.lease)) {
            if (release.status === 'failed') return releaseAudioDraft(release.lease);
            release.status = 'queued';
            return { accepted: true, desiredPresentation: null };
        }
        const previous = audioLease;
        // The desktop protects a draft, not a recording phase. Preserve the
        // confirmed ID and its heartbeat across preview, sending and retries.
        const sameDraft = previous?.isCurrentHost() ? previous : null;
        if (active === true && sameDraft && (!sameDraft.acquireFailed || sameDraft.collapse || otherAudioOwner(sameDraft))) {
            return { accepted: true, desiredPresentation: null };
        }
        retireAudioLease();
        const phaseKey = 'audio-message:' + String(phase || 'active');
        if (!isAuthoritativeSnapshotDriven()) {
            return active === true
                ? acquireLease({ owner: 'audio-message', leaseId: phaseKey, desiredPresentation: 'expanded' })
                : releaseLease('audio-message');
        }
        // A sibling's initial idle report, or cleanup after navigation, does not own a lease.
        if (active !== true || !audioDocumentActive) {
            return sameDraft && (!sameDraft.collapse || sameDraft.collapse === 'pending')
                ? releaseAudioDraft(sameDraft)
                : { accepted: true, desiredPresentation: null };
        }

        // Desktop keys by owner, so scope renew/release to this renderer and acquisition.
        const lease: AudioLease = sameDraft ?? {
            leaseId: phaseKey + ':' + state.rendererSession + ':' + (state.clientSeq + 1),
            isCurrentHost: audioHostGuard(),
            // Keep the condition across retries. A sibling can acquire in flight.
            onlyIfVacant: source === 'restore',
        };
        audioLease = lease;
        lease.acquireFailed = false;
        const sentAt = nowFn();
        const result = acquireLease({
            owner: 'audio-message',
            leaseId: lease.leaseId,
            desiredPresentation: 'expanded',
            onlyIfVacant: lease.onlyIfVacant,
        });
        if ('promise' in result) void result.promise.then(reply => {
            lease.acquireFailed = reply?.accepted !== true;
            scheduleAudioRenewal(lease, reply, sentAt);
        });
        return result;
    }

    function hasLease(owner: string): boolean {
        if (isLeaseOwner(owner) && state.leases[owner]) return true;
        return !!(state.ownerLease && state.ownerLease.owner === owner);
    }

    function deriveDesiredPresentation() {
        return deriveDesiredPresentationFromState(state);
    }

    function notifyDeprecatedMinimizedWrite(nextMinimized: boolean, previousMode: string): void {
        state.deprecatedMinimizedWriteCount += 1;
        if (typeof opts.onDeprecatedMinimizedWrite === 'function') {
            opts.onDeprecatedMinimizedWrite(nextMinimized, {
                previousMode,
                count: state.deprecatedMinimizedWriteCount,
            });
            return;
        }
        if (!shimWarnedOnce && typeof console !== 'undefined' && typeof console.warn === 'function') {
            shimWarnedOnce = true;
            console.warn(
                '[ChatShellStateMachine] Direct write to I.minimized is deprecated; route transitions through I.shellStateMachine instead.',
            );
        }
    }

    function applyMinimizedShimWrite(nextMinimized: boolean): CommitResult | RequestResult {
        const shouldMinimize = !!nextMinimized;
        const previousMode = getSurfaceMode();
        notifyDeprecatedMinimizedWrite(shouldMinimize, previousMode);

        if (isAuthoritativeSnapshotDriven()) {
            const target = shouldMinimize ? 'minimized' : getLastRestorableSurfaceMode();
            return requestSurfaceMode(target, { source: 'programmatic' });
        }
        if (shouldMinimize) {
            return commitLocalSurfaceMode('minimized', { source: 'minimized-shim' });
        }
        if (previousMode === 'minimized') {
            return commitLocalSurfaceMode(getLastRestorableSurfaceMode(), { source: 'minimized-shim' });
        }
        return {
            accepted: true,
            changed: false,
            previousMode,
            mode: previousMode,
            state: getState(),
        };
    }

    function installMinimizedShim(targetI: ChatHostContext): boolean {
        if (!targetI || typeof targetI !== 'object') return false;
        Object.defineProperty(targetI, 'minimized', {
            configurable: true,
            enumerable: true,
            get: function () {
                return isMinimized();
            },
            set: function (value: boolean) {
                applyMinimizedShimWrite(value);
            },
        });
        return true;
    }

    function bindHostParts(targetI: ChatHostContext): boolean {
        if (!targetI || typeof targetI !== 'object') return false;
        if (typeof I.coerceChatSurfaceModeForHost === 'function') {
            fallbackCoerceFn = I.coerceChatSurfaceModeForHost;
        }
        if (I !== targetI) retireAudioLease();
        I = targetI;
        installMinimizedShim(targetI);

        const initialRestorable = targetI.lastRestorableChatSurfaceMode;
        if (
            (initialRestorable === 'full' || initialRestorable === 'compact')
            && !isAuthoritativeSnapshotDriven()
            && state.lastSnapshotSeq < 0
        ) {
            state.lastRestorableSurfaceMode = initialRestorable;
        }
        Object.defineProperty(targetI, 'lastRestorableChatSurfaceMode', {
            configurable: true,
            enumerable: true,
            get: function () {
                return getLastRestorableSurfaceMode();
            },
            set: function (value: RestorableChatSurfaceMode) {
                setLastRestorableSurfaceMode(value);
            },
        });

        if (targetI.state && typeof targetI.state === 'object') {
            const initialMode = targetI.state.chatSurfaceMode;
            if (
                (SURFACE_MODES as readonly string[]).indexOf(initialMode) >= 0
                && !isAuthoritativeSnapshotDriven()
                && state.lastSnapshotSeq < 0
            ) {
                state.surfaceMode = initialMode;
                if (initialMode === 'full' || initialMode === 'compact') {
                    state.lastRestorableSurfaceMode = initialMode;
                }
            }
            Object.defineProperty(targetI.state, 'chatSurfaceMode', {
                configurable: true,
                enumerable: true,
                get: function () {
                    return getSurfaceMode();
                },
                set: function (value: ChatSurfaceMode) {
                    commitLocalSurfaceMode(value, {
                        source: 'state-chatSurfaceMode-setter',
                        preserveRestorable: true,
                    });
                },
            });

            const initialCompact = targetI.state.compactChatState;
            if ((COMPACT_CHAT_STATES as readonly string[]).indexOf(initialCompact) >= 0 && state.lastSnapshotSeq < 0) {
                state.compactChatState = initialCompact;
            }
            Object.defineProperty(targetI.state, 'compactChatState', {
                configurable: true,
                enumerable: true,
                get: function () {
                    return getCompactChatState();
                },
                set: function (value: CompactChatState) {
                    setCompactChatState(value);
                },
            });
        }
        return true;
    }

    function subscribe(listener: ShellListener): () => void {
        if (typeof listener !== 'function') return function () {};
        listeners.push(listener);
        return function unsubscribe() {
            const idx = listeners.indexOf(listener);
            if (idx >= 0) listeners.splice(idx, 1);
        };
    }

    function setVisible(nextVisible: boolean): boolean {
        if (isAuthoritativeSnapshotDriven()) return state.visible;
        state.visible = nextVisible === true;
        return state.visible;
    }

    function getRendererSession(): string {
        return state.rendererSession;
    }

    function getLastSnapshot(): SnapshotInput | null {
        return clonePlainObject(state.lastSnapshot);
    }

    const api = {
        LEASE_PRIORITIES,
        VALID_MINIMIZED_IMPLEMENTATIONS,
        HARD_VISIBILITY_SUPPRESSIONS,
        getState,
        getLastSnapshot,
        getSurfaceMode,
        isMinimized,
        getCompactChatState,
        setCompactChatState,
        getLastRestorableSurfaceMode,
        setLastRestorableSurfaceMode,
        isAuthoritativeSnapshotDriven,
        attachAuthoritativeSnapshotBridge,
        applyAuthoritativeSnapshot,
        applyInitialSurfaceMode,
        applyViewPropsSurfaceMode,
        commitLocalSurfaceMode,
        requestSurfaceMode,
        acquireLease,
        renewLease,
        releaseLease,
        syncAudioMessageLease,
        captureAudioHandoff,
        hasLease,
        canOwnerCollapse,
        deriveDesiredPresentation,
        dispatchAuthoritativeCommand,
        nextClientSeq,
        getRendererSession,
        setVisible,
        installMinimizedShim,
        bindHostParts,
        subscribe,
    };
    stateMachinePartsRebinders.set(api, function rebindParts(nextParts: ChatHostContext) {
        if (nextParts && typeof nextParts === 'object') {
            if (typeof I.coerceChatSurfaceModeForHost === 'function') {
                fallbackCoerceFn = I.coerceChatSurfaceModeForHost;
            }
            if (I !== nextParts) retireAudioLease();
            I = nextParts;
        }
    });
    return api;
}

const installedStateMachines = new WeakMap<object, ReturnType<typeof createChatShellStateMachine>>();
const stateMachinePartsRebinders = new WeakMap<
    object,
    (nextParts: ChatHostContext) => void
>();

export function initBootstrapShellStateMachine(targetWindow?: ShellWindow) {
    const w = targetWindow || getDefaultWindow();
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getChatHostContext(w);

    const boundCreate = function (config?: ChatShellStateMachineConfig) {
        const merged: ChatShellStateMachineConfig = Object.assign(
            { window: w, parts: I },
            config && typeof config === 'object' ? config : {},
        );
        return createChatShellStateMachine(merged);
    };

    I.SHELL_LEASE_PRIORITIES = LEASE_PRIORITIES;
    I.createChatShellStateMachine = boundCreate;
    const existing =
        (I.shellStateMachine && typeof I.shellStateMachine.attachAuthoritativeSnapshotBridge === 'function'
            ? I.shellStateMachine
            : null)
        || (w && typeof w === 'object' ? installedStateMachines.get(w) : null)
        || null;
    const machine = existing || boundCreate();
    if (existing) {
        const rebind = stateMachinePartsRebinders.get(existing);
        if (rebind) rebind(I);
    }
    if (w && typeof w === 'object') {
        installedStateMachines.set(w, machine);
    }
    I.shellStateMachine = machine;
    machine.installMinimizedShim(I);
    // B3 eager startup hook: attach snapshot listener and hydrate any cached snapshot
    // immediately on init so pre-openWindow pushes are never missed.
    machine.attachAuthoritativeSnapshotBridge(w);
    I.isSurfaceMinimized = function isSurfaceMinimized() {
        return machine.isMinimized();
    };
    return I.shellStateMachine;
}
