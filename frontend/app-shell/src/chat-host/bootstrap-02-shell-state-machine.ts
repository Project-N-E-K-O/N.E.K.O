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

/* eslint-disable @typescript-eslint/no-explicit-any */

import {
    CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
    VALID_COMPACT_CHAT_STATES,
    VALID_MINIMIZED_IMPLEMENTATIONS,
} from '@neko/shared-contracts/chat-surface-protocol';

const SURFACE_MODES = ['full', 'compact', 'minimized'] as const;
const RESTORABLE_SURFACE_MODES = ['full', 'compact'] as const;
const COMPACT_CHAT_STATES = VALID_COMPACT_CHAT_STATES;
const SNAPSHOT_EVENT_NAME = CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT;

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

export interface ChatShellStateMachineConfig {
    window?: any;
    parts?: Record<string, any>;
    eventTarget?: any;
    now?: () => number;
    initialSurfaceMode?: string;
    initialRestorableSurfaceMode?: string;
    initialCompactChatState?: string;
    coerceMode?: (mode: any) => string;
    supportsSurfaceSnapshot?: boolean | (() => boolean);
    isAudioMessageActive?: () => boolean;
    dispatchCommand?: (command: any) => any;
    getDesktopChatSurface?: () => any;
    onDeprecatedMinimizedWrite?: (nextMinimized: boolean, meta: { previousMode: string; count: number }) => void;
}

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getPartsBag(targetWindow: any, explicitParts?: Record<string, any>): Record<string, any> {
    if (explicitParts && typeof explicitParts === 'object') return explicitParts;
    if (targetWindow && typeof targetWindow === 'object') {
        if (!targetWindow.__appReactChatWindowParts) {
            targetWindow.__appReactChatWindowParts = {};
        }
        return targetWindow.__appReactChatWindowParts;
    }
    return {};
}

function normalizeSurfaceMode(mode: any): string {
    return (SURFACE_MODES as readonly string[]).indexOf(mode) >= 0 ? mode : 'compact';
}

function normalizeRestorableSurfaceMode(mode: any): string {
    return (RESTORABLE_SURFACE_MODES as readonly string[]).indexOf(mode) >= 0 ? mode : 'compact';
}

function normalizeCompactChatState(mode: any): string {
    return (COMPACT_CHAT_STATES as readonly string[]).indexOf(mode) >= 0 ? mode : 'default';
}

function normalizeRoundKey(value: any): string {
    if (value === null || value === undefined) return '';
    return String(value).trim();
}

function clonePlainObject(value: any): any {
    if (!value || typeof value !== 'object') return null;
    return Object.assign({}, value);
}

function cloneLeasesMap(leases: Record<string, any>): Record<string, any> {
    const out: Record<string, any> = Object.create(null);
    const keys = Object.keys(leases);
    for (let i = 0; i < keys.length; i += 1) {
        const key = keys[i];
        if (leases[key]) {
            out[key] = Object.assign({}, leases[key]);
        }
    }
    return out;
}

function isElectronPetHostWindow(targetWindow: any): boolean {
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

function mapCommandSource(source: any): string {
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
    snapshot: any,
    coerceMode: (mode: any) => string,
): string {
    if ((SURFACE_MODES as readonly string[]).indexOf(snapshot.effectiveSurfaceMode) >= 0) {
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

function deriveDesiredPresentationFromState(state: any): { ownerLease: any; desired: string } {
    let winner: any = null;
    const owners = Object.keys(state.leases);
    for (let i = 0; i < owners.length; i += 1) {
        const lease = state.leases[owners[i]];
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
            || (lease.priority === winner.priority && lease.acquiredAt > winner.acquiredAt)
        ) {
            winner = lease;
        }
    }
    return {
        ownerLease: winner ? Object.assign({}, winner) : null,
        desired: winner ? winner.desiredPresentation : state.basePresentation,
    };
}

export function createChatShellStateMachine(config?: ChatShellStateMachineConfig): any {
    const opts: ChatShellStateMachineConfig = config && typeof config === 'object' ? config : {};
    const targetWindow: any = opts.window || getDefaultWindow();
    let I: Record<string, any> = getPartsBag(targetWindow, opts.parts);
    let fallbackCoerceFn: ((mode: any) => any) | null = null;
    const nowFn = typeof opts.now === 'function' ? opts.now : () => Date.now();
    const listeners: Array<(payload: any) => void> = [];
    const notifyQueue: any[] = [];
    let isNotifying = false;
    let shimWarnedOnce = false;
    let snapshotBridgeInstalled = false;

    const state: Record<string, any> = {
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

    function defaultGetDesktopChatSurface(): any {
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

    function defaultDispatchDesktopCommand(command: any): Promise<any> {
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

    function coerceMode(mode: any): string {
        if (typeof opts.coerceMode === 'function') {
            return normalizeSurfaceMode(opts.coerceMode(mode));
        }
        const liveParts = targetWindow && targetWindow.__appReactChatWindowParts;
        const coerceFn =
            (typeof I.coerceChatSurfaceModeForHost === 'function'
                ? I.coerceChatSurfaceModeForHost
                : null)
            || (liveParts && typeof liveParts.coerceChatSurfaceModeForHost === 'function'
                ? liveParts.coerceChatSurfaceModeForHost
                : null)
            || fallbackCoerceFn;
        if (coerceFn) {
            return normalizeSurfaceMode(coerceFn(mode));
        }
        return normalizeSurfaceMode(mode);
    }

    function coerceRestorable(mode: any): string {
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
    function notify(change?: Record<string, any>): void {
        const snapshot = getState();
        const payload = Object.assign({ state: snapshot }, change || {});
        notifyQueue.push(payload);
        if (isNotifying) return;
        isNotifying = true;
        try {
            while (notifyQueue.length > 0) {
                const nextPayload = notifyQueue.shift();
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

    function dispatchAuthoritativeCommand(command: any): Promise<any> {
        const dispatcher = typeof opts.dispatchCommand === 'function'
            ? opts.dispatchCommand
            : defaultDispatchDesktopCommand;
        let resultPromise: Promise<any>;
        try {
            resultPromise = Promise.resolve(dispatcher(command));
        } catch (error) {
            return Promise.resolve({ accepted: false, error });
        }
        return resultPromise.then(function (response: any) {
            // Contract A6.2: consume returned authoritative snapshot even when accepted === false.
            if (response && typeof response === 'object') {
                if (response.snapshot && typeof response.snapshot === 'object') {
                    applyAuthoritativeSnapshot(response.snapshot);
                } else if (typeof response.seq === 'number' && response.protocolVersion === 1) {
                    applyAuthoritativeSnapshot(response);
                }
            }
            return response;
        }).catch(function (error: unknown) {
            return { accepted: false, error };
        });
    }

    function recomputeDerivedLeases(): { ownerLease: any; desired: string } {
        const derived = deriveDesiredPresentationFromState(state);
        state.ownerLease = derived.ownerLease;
        return derived;
    }

    function getSurfaceMode(): string {
        return coerceMode(state.surfaceMode);
    }

    function isMinimized(): boolean {
        return getSurfaceMode() === 'minimized';
    }

    function getCompactChatState(): string {
        return normalizeCompactChatState(state.compactChatState);
    }

    function setCompactChatState(nextCompactState: any): string {
        state.compactChatState = normalizeCompactChatState(nextCompactState);
        return state.compactChatState;
    }

    function getLastRestorableSurfaceMode(): string {
        return coerceRestorable(state.lastRestorableSurfaceMode);
    }

    function setLastRestorableSurfaceMode(mode: any): string {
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

    function getState(): Record<string, any> {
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

    function applyAuthoritativeSnapshot(snapshot: any): Record<string, any> {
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
            state.retiredSnapshotEpochs[state.lastSnapshotEpoch] = true;
        }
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
        state.ownerLease = clonePlainObject(snapshot.ownerLease);
        state.leases = Object.create(null);
        if (
            state.ownerLease
            && typeof state.ownerLease.owner === 'string'
            && Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, state.ownerLease.owner)
        ) {
            const ownerKey = state.ownerLease.owner as keyof typeof LEASE_PRIORITIES;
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
            state.compactChatState = state.ownerLease.desiredCompactState;
        }

        state.activeGameRoute = clonePlainObject(snapshot.activeGameRoute);
        state.initialMinimized = snapshot.initialMinimized === true;
        state.hostDragActive = snapshot.hostDragActive === true;

        if (typeof snapshot.hostKind === 'string' && snapshot.hostKind) {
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
            snapshot: clonePlainObject(state.lastSnapshot),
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

    function attachAuthoritativeSnapshotBridge(eventTargetWindow?: any): boolean {
        if (snapshotBridgeInstalled) return false;
        const eventTarget = eventTargetWindow || opts.eventTarget || targetWindow;
        if (isElectronPetHostWindow(eventTarget)) return false;
        if (!eventTarget || typeof eventTarget.addEventListener !== 'function') return false;
        snapshotBridgeInstalled = true;
        eventTarget.addEventListener(SNAPSHOT_EVENT_NAME, function (event: any) {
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

    function canOwnerCollapse(owner: any, options?: Record<string, any>): boolean {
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
        const hasOwner = typeof owner === 'string' && Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, owner);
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
        const requesterPriority = LEASE_PRIORITIES[owner as keyof typeof LEASE_PRIORITIES];
        if (
            state.ownerLease
            && state.ownerLease.desiredPresentation === 'expanded'
            && Number(state.ownerLease.priority) > requesterPriority
        ) {
            return false;
        }
        const owners = Object.keys(state.leases);
        for (let i = 0; i < owners.length; i += 1) {
            const lease = state.leases[owners[i]];
            if (!lease || lease.desiredPresentation !== 'expanded') continue;
            if (lease.priority > requesterPriority) {
                return false;
            }
        }
        return true;
    }

    function recordUserGameOverrideIfApplicable(nextMode: string, options?: Record<string, any>): void {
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

    function commitLocalSurfaceMode(nextMode: any, options?: Record<string, any>): Record<string, any> {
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

    function applyInitialSurfaceMode(initialMode: any): Record<string, any> {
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

    function applyViewPropsSurfaceMode(nextMode: any, options?: Record<string, any>): Record<string, any> {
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

    function requestSurfaceMode(nextMode: any, options?: Record<string, any>): Record<string, any> {
        const reqOpts = options && typeof options === 'object' ? options : {};
        const target = coerceMode(nextMode);
        const previousMode = getSurfaceMode();

        if (isAuthoritativeSnapshotDriven()) {
            const command: Record<string, any> = {
                protocolVersion: 1,
                clientSeq: nextClientSeq(),
                rendererSession: state.rendererSession,
                kind: 'request-surface-mode',
                mode: target,
                source: mapCommandSource(reqOpts.source),
            };
            if (reqOpts.anchorRect) {
                command.anchorRect = Object.assign({}, reqOpts.anchorRect);
            }
            const commandPromise = dispatchAuthoritativeCommand(command);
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

    function acquireLease(leaseInput?: Record<string, any>): Record<string, any> {
        const input = leaseInput && typeof leaseInput === 'object' ? leaseInput : {};
        const owner = String(input.owner || '');
        if (!Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, owner)) {
            return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
        }
        const desiredPresentation = input.desiredPresentation === 'minimized' ? 'minimized' : 'expanded';
        const leaseId = typeof input.leaseId === 'string' && input.leaseId
            ? input.leaseId
            : (owner + ':' + nowFn());
        const normalizedRoundKey = normalizeRoundKey(input.roundKey);

        if (isAuthoritativeSnapshotDriven()) {
            const command: Record<string, any> = {
                protocolVersion: 1,
                clientSeq: nextClientSeq(),
                rendererSession: state.rendererSession,
                kind: 'acquire-lease',
                owner,
                leaseId,
                desiredPresentation,
            };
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
            priority: LEASE_PRIORITIES[owner as keyof typeof LEASE_PRIORITIES],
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

    function releaseLease(owner: any, options?: Record<string, any>): Record<string, any> {
        const relOpts = options && typeof options === 'object' ? options : {};
        const normalizedOwner = String(owner || '');
        if (!Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, normalizedOwner)) {
            return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
        }
        const normalizedRoundKey = normalizeRoundKey(relOpts.roundKey);

        if (isAuthoritativeSnapshotDriven()) {
            const command: Record<string, any> = {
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

    function syncAudioMessageLease(active: any, phase?: any): Record<string, any> {
        if (active === true) {
            return acquireLease({
                owner: 'audio-message',
                leaseId: 'audio-message:' + String(phase || 'active'),
                desiredPresentation: 'expanded',
            });
        }
        return releaseLease('audio-message');
    }

    function hasLease(owner: string): boolean {
        if (state.leases[owner]) return true;
        return !!(state.ownerLease && state.ownerLease.owner === owner);
    }

    function deriveDesiredPresentation(): { ownerLease: any; desired: string } {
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

    function applyMinimizedShimWrite(nextMinimized: any): Record<string, any> {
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

    function installMinimizedShim(targetI: Record<string, any>): boolean {
        if (!targetI || typeof targetI !== 'object') return false;
        Object.defineProperty(targetI, 'minimized', {
            configurable: true,
            enumerable: true,
            get: function () {
                return isMinimized();
            },
            set: function (value: any) {
                applyMinimizedShimWrite(value);
            },
        });
        return true;
    }

    function bindHostParts(targetI: Record<string, any>): boolean {
        if (!targetI || typeof targetI !== 'object') return false;
        if (typeof I.coerceChatSurfaceModeForHost === 'function') {
            fallbackCoerceFn = I.coerceChatSurfaceModeForHost;
        }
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
            set: function (value: any) {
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
                set: function (value: any) {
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
                set: function (value: any) {
                    setCompactChatState(value);
                },
            });
        }
        return true;
    }

    function subscribe(listener: (payload: any) => void): () => void {
        if (typeof listener !== 'function') return function () {};
        listeners.push(listener);
        return function unsubscribe() {
            const idx = listeners.indexOf(listener);
            if (idx >= 0) listeners.splice(idx, 1);
        };
    }

    function setVisible(nextVisible: any): boolean {
        if (isAuthoritativeSnapshotDriven()) return state.visible;
        state.visible = nextVisible === true;
        return state.visible;
    }

    function getRendererSession(): string {
        return state.rendererSession;
    }

    function getLastSnapshot(): any {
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
        releaseLease,
        syncAudioMessageLease,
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
    stateMachinePartsRebinders.set(api, function rebindParts(nextParts: Record<string, any>) {
        if (nextParts && typeof nextParts === 'object') {
            if (typeof I.coerceChatSurfaceModeForHost === 'function') {
                fallbackCoerceFn = I.coerceChatSurfaceModeForHost;
            }
            I = nextParts;
        }
    });
    return api;
}

const installedStateMachines = new WeakMap<object, any>();
const stateMachinePartsRebinders = new WeakMap<
    object,
    (nextParts: Record<string, any>) => void
>();

export function initBootstrapShellStateMachine(targetWindow?: any): any {
    const w = targetWindow || getDefaultWindow();
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getPartsBag(w);

    const boundCreate = function (config?: ChatShellStateMachineConfig): any {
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
    I.shellStateMachine.installMinimizedShim(I);
    // B3 eager startup hook: attach snapshot listener and hydrate any cached snapshot
    // immediately on init so pre-openWindow pushes are never missed.
    I.shellStateMachine.attachAuthoritativeSnapshotBridge(w);
    I.isSurfaceMinimized = function isSurfaceMinimized() {
        return I.shellStateMachine.isMinimized();
    };
    return I.shellStateMachine;
}
