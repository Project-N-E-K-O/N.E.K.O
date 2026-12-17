/**
 * frontend/app-shell/src/chat-host/bootstrap-01-surface-protocol.ts
 * Track 1A Chat Surface Protocol v1 consumer bridge (migrated from
 * `static/app/app-react-chat-window/bootstrap-01-surface-protocol.js`).
 *
 * Responsibilities:
 * - Probes `window.nekoDesktopHost?.chatSurface` capabilities
 *   (`supportsSurfaceSnapshot`, `supportsWorkAreaClamp`, `supportsRelativeCrop`,
 *   `supportsHostDrag`, `supportsCrossWindowBus`).
 * - Closes the B3 first-frame snapshot gap when `initBootstrapSurfaceProtocol()`
 *   runs: eagerly attaches `neko:chat-surface-state-snapshot` listener ->
 *   synchronously hydrates `getLatestSnapshot()` -> falls back to
 *   `dispatchCommand({ kind: 'get-snapshot' })` when no snapshot has arrived yet.
 * - Accepts all 6 first-class `MinimizedImplementation` variants (including
 *   Win/macOS packaged default `external-ball-opacity-carrier` and
 *   `external-ball-shape-carrier`).
 * - Enforces cross-repo same-window convention: ALWAYS `hostKind !== 'standalone'`
 *   (never hardcode `hostKind === 'pet'`).
 * - Enforces A6.2: consumes accompanying `snapshot` from command replies
 *   regardless of whether `accepted` is true or false, forwarding into
 *   `ChatShellStateMachine.applyAuthoritativeSnapshot()`.
 * - Reports `client-capabilities({ protocolVersionSupported: 1, managesOwnAutoOpen: true })`.
 *
 * Strictly zero top-level side effects: `I.surfaceProtocol` and
 * `window.nekoChatSurfaceProtocol` are attached only when
 * `initBootstrapSurfaceProtocol()` executes.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

import {
    CHAT_SURFACE_PROTOCOL_VERSION,
    CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT,
    VALID_COMPACT_CHAT_STATES,
    VALID_HOST_KINDS,
    VALID_MINIMIZED_IMPLEMENTATIONS,
    VALID_SUPPRESSION_REASONS,
    isSameWindowHostKind,
    isValidMinimizedImplementation,
    type ChatSurfaceBounds,
    type ChatSurfaceCapabilities,
    type ChatSurfaceCommand,
    type ChatSurfaceCommandResult,
    type ChatSurfaceHostKind,
    type ChatSurfaceProtocolApi,
    type ChatSurfaceSnapshot,
    type ChatSurfaceSnapshotIngestResult,
} from '@neko/shared-contracts/chat-surface-protocol';

const PROTOCOL_VERSION = CHAT_SURFACE_PROTOCOL_VERSION;
const STATE_SNAPSHOT_DOM_EVENT = CHAT_SURFACE_STATE_SNAPSHOT_DOM_EVENT;

export interface ChatSurfaceProtocolConfig {
    window?: any;
    parts?: Record<string, any>;
    now?: () => number;
    shellStateMachine?: any;
    getDesktopChatSurface?: () => any;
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

export function normalizeRect(raw: any): ChatSurfaceBounds | null {
    if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
    const x = Number(raw.x !== undefined ? raw.x : raw.left);
    const y = Number(raw.y !== undefined ? raw.y : raw.top);
    const width = Number(raw.width);
    const height = Number(raw.height);
    if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
        return null;
    }
    return {
        x: Math.round(x),
        y: Math.round(y),
        width: Math.max(1, Math.round(width)),
        height: Math.max(1, Math.round(height)),
    };
}

const destroyedProtocols = new WeakSet<object>();
const activeProtocols = new WeakMap<object, ChatSurfaceProtocolApi>();
const supersededProtocols = new WeakSet<object>();
const protocolPartsRebinders = new WeakMap<
    ChatSurfaceProtocolApi,
    (nextParts: Record<string, any>) => void
>();

function cloneSnapshot(snapshot: any): any {
    if (!snapshot || typeof snapshot !== 'object') return null;
    const copy = Object.assign({}, snapshot);
    if (snapshot.seq !== undefined) {
        const numericSeq = Number(snapshot.seq);
        if (Number.isFinite(numericSeq)) {
            copy.seq = numericSeq;
        }
    }
    if (Array.isArray(snapshot.suppressions)) {
        copy.suppressions = snapshot.suppressions.slice();
    }
    if (snapshot.ownerLease && typeof snapshot.ownerLease === 'object') {
        copy.ownerLease = Object.assign({}, snapshot.ownerLease);
    }
    if (snapshot.activeGameRoute && typeof snapshot.activeGameRoute === 'object') {
        copy.activeGameRoute = Object.assign({}, snapshot.activeGameRoute);
    }
    if (snapshot.bounds && typeof snapshot.bounds === 'object') {
        copy.bounds = Object.assign({}, snapshot.bounds);
    }
    if (snapshot.workArea && typeof snapshot.workArea === 'object') {
        copy.workArea = Object.assign({}, snapshot.workArea);
    }
    if (snapshot.hostBounds && typeof snapshot.hostBounds === 'object') {
        copy.hostBounds = Object.assign({}, snapshot.hostBounds);
    }
    return copy;
}

function readDefaultDesktopChatSurface(targetWindow: any): any {
    const win = targetWindow || getDefaultWindow();
    try {
        if (win && win.nekoDesktopHost && win.nekoDesktopHost.chatSurface) {
            return win.nekoDesktopHost.chatSurface;
        }
        if (win && win.nekoChatWindow && win.nekoChatWindow.chatSurface) {
            return win.nekoChatWindow.chatSurface;
        }
    } catch (_) {}
    return null;
}

function readRawCapabilities(targetWindow: any, chatSurface: any): { surface: any; caps: any } {
    const win = targetWindow || getDefaultWindow();
    const surface = chatSurface || readDefaultDesktopChatSurface(win);
    let caps: any = null;
    try {
        if (surface && surface.capabilities && typeof surface.capabilities === 'object') {
            caps = surface.capabilities;
        } else if (
            win
            && win.nekoChatWindow
            && win.nekoChatWindow.capabilities
            && typeof win.nekoChatWindow.capabilities === 'object'
        ) {
            caps = win.nekoChatWindow.capabilities;
        }
    } catch (_) {}
    return { surface, caps };
}

function resolveBooleanCapability(targetWindow: any, chatSurface: any, key: string): boolean | null {
    const win = targetWindow || getDefaultWindow();
    const info = readRawCapabilities(win, chatSurface);
    if (info.caps && typeof info.caps[key] === 'boolean') {
        return info.caps[key];
    }
    if (info.surface && typeof info.surface[key] === 'boolean') {
        return info.surface[key];
    }
    try {
        if (win && win.nekoChatWindow && typeof win.nekoChatWindow[key] === 'boolean') {
            return win.nekoChatWindow[key];
        }
    } catch (_) {}
    return null;
}

export function createChatSurfaceProtocol(
    config?: ChatSurfaceProtocolConfig,
): ChatSurfaceProtocolApi {
    const opts: ChatSurfaceProtocolConfig = config && typeof config === 'object' ? config : {};
    const targetWindow: any = opts.window || getDefaultWindow();
    let I: Record<string, any> = getPartsBag(targetWindow, opts.parts);
    let fallbackMachine: any = null;
    const nowFn = typeof opts.now === 'function' ? opts.now : () => Date.now();

    const listeners: Array<{ listener: (snapshot: ChatSurfaceSnapshot) => void; active: boolean }> = [];
    let domListenerAttached = false;
    let connected = false;
    let destroyed = false;
    let connectionGeneration = 0;
    let capabilitiesReported = false;
    let capabilitiesReportInFlight: Promise<ChatSurfaceCommandResult> | null = null;
    let initialSnapshotRequested = false;
    let machineUnsubscribe: (() => void) | null = null;
    let syncingFromIngest = false;

    let latestSnapshot: ChatSurfaceSnapshot | null = null;
    let pendingBufferedSnapshot: ChatSurfaceSnapshot | null = null;
    let lastSeenEpochKey: string | null = null;
    const retiredEpochKeys: Record<string, boolean> = Object.create(null);
    let lastSeenSeq = -1;
    let fallbackClientSeq = 0;
    const fallbackRendererSession =
        String(nowFn()) + '-proto-' + Math.random().toString(36).slice(2, 10);

    function isElectronPetHost(): boolean {
        try {
            if (targetWindow && targetWindow.__LANLAN_IS_ELECTRON_PET__ === true) {
                const body = targetWindow.document && targetWindow.document.body;
                if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                    return true;
                }
            }
        } catch (_) {}
        return false;
    }

    function getMachine(): any {
        const liveParts = targetWindow && targetWindow.__appReactChatWindowParts;
        return (
            opts.shellStateMachine
            || I.shellStateMachine
            || (liveParts && liveParts.shellStateMachine)
            || fallbackMachine
            || null
        );
    }

    function getDesktopChatSurface(): any {
        if (typeof opts.getDesktopChatSurface === 'function') {
            return opts.getDesktopChatSurface();
        }
        return readDefaultDesktopChatSurface(targetWindow);
    }

    function getCapabilities(): ChatSurfaceCapabilities {
        const surface = getDesktopChatSurface();
        const info = readRawCapabilities(targetWindow, surface);
        const rawVersion = info.caps && Number.isFinite(Number(info.caps.protocolVersion))
            ? Math.floor(Number(info.caps.protocolVersion))
            : (surface && Number.isFinite(Number(surface.protocolVersion))
                ? Math.floor(Number(surface.protocolVersion))
                : 0);

        const supportsSurfaceSnapshot =
            resolveBooleanCapability(targetWindow, surface, 'supportsSurfaceSnapshot') === true;
        const supportsWorkAreaClampCap =
            resolveBooleanCapability(targetWindow, surface, 'supportsWorkAreaClamp') === true;
        const supportsCrossWindowBus =
            resolveBooleanCapability(targetWindow, surface, 'supportsCrossWindowBus') === true;
        const supportsRelativeCrop =
            resolveBooleanCapability(targetWindow, surface, 'supportsRelativeCrop') === true;
        const supportsHostDrag =
            resolveBooleanCapability(targetWindow, surface, 'supportsHostDrag') === true;

        return Object.freeze({
            protocolVersion: supportsSurfaceSnapshot ? (rawVersion || PROTOCOL_VERSION) : rawVersion,
            supportsSurfaceSnapshot,
            supportsWorkAreaClamp: supportsWorkAreaClampCap,
            supportsCrossWindowBus,
            supportsRelativeCrop,
            supportsHostDrag,
        });
    }

    /**
     * Returns true when the desktop shell explicitly advertises Track 1A
     * v1 protocol (`supportsSurfaceSnapshot === true`).
     */
    function isSupported(): boolean {
        return getCapabilities().supportsSurfaceSnapshot === true;
    }

    /**
     * Returns true when the renderer operates in snapshot-authoritative mode:
     * either explicit `supportsSurfaceSnapshot === true`, or a chatSurface
     * bridge exposing `getLatestSnapshot` (unless explicitly disabled with
     * `supportsSurfaceSnapshot: false`).
     */
    function isSnapshotDriven(): boolean {
        const surface = getDesktopChatSurface();
        const explicit = resolveBooleanCapability(targetWindow, surface, 'supportsSurfaceSnapshot');
        if (explicit !== null) return explicit === true;
        return !!(surface && typeof surface.getLatestSnapshot === 'function');
    }

    function supportsWorkAreaClamp(): boolean {
        return getCapabilities().supportsWorkAreaClamp === true;
    }

    function isValidIncomingSnapshot(snapshot: any): boolean {
        if (!snapshot || typeof snapshot !== 'object' || Array.isArray(snapshot)) return false;
        const seq = Number(snapshot.seq);
        if (!Number.isFinite(seq) || seq < 0) return false;
        if (
            snapshot.protocolVersion !== undefined
            && Number(snapshot.protocolVersion) !== PROTOCOL_VERSION
        ) {
            return false;
        }
        if (
            snapshot.minimizedImplementation !== undefined
            && snapshot.minimizedImplementation !== null
            && !isValidMinimizedImplementation(snapshot.minimizedImplementation)
        ) {
            return false;
        }
        if (
            snapshot.hostKind !== undefined
            && snapshot.hostKind !== null
            && (VALID_HOST_KINDS as readonly string[]).indexOf(snapshot.hostKind) < 0
        ) {
            return false;
        }
        return true;
    }

    function nextClientSeq(): number {
        const machine = getMachine();
        if (machine && typeof machine.nextClientSeq === 'function') {
            return machine.nextClientSeq();
        }
        fallbackClientSeq += 1;
        return fallbackClientSeq;
    }

    function getRendererSession(): string {
        const machine = getMachine();
        if (machine && typeof machine.getRendererSession === 'function') {
            const session = machine.getRendererSession();
            if (typeof session === 'string' && session) return session;
        }
        return fallbackRendererSession;
    }

    function notifySnapshotListeners(snapshot: ChatSurfaceSnapshot): void {
        const copy = listeners.slice();
        for (let i = 0; i < copy.length; i += 1) {
            const entry = copy[i];
            if (!entry || !entry.active || typeof entry.listener !== 'function') continue;
            try {
                entry.listener(snapshot);
            } catch (error) {
                if (typeof console !== 'undefined' && typeof console.error === 'function') {
                    console.error('[ChatSurfaceProtocol] snapshot listener failed:', error);
                }
            }
        }
    }

    function extractSnapshotEpochKey(snapshot: any): string | null {
        if (!snapshot || typeof snapshot !== 'object') return null;
        const raw = snapshot.hostSession !== undefined && snapshot.hostSession !== null
            ? String(snapshot.hostSession).trim()
            : (snapshot.epoch !== undefined && snapshot.epoch !== null ? String(snapshot.epoch).trim() : '');
        return raw || null;
    }

    function recordSnapshotCache(
        frozenSnapshot: ChatSurfaceSnapshot,
        incomingEpoch: string | null,
        snapSeq: number,
        shouldNotify: boolean,
    ): void {
        if (incomingEpoch && lastSeenEpochKey && incomingEpoch !== lastSeenEpochKey) {
            retiredEpochKeys[lastSeenEpochKey] = true;
        }
        if (incomingEpoch) {
            lastSeenEpochKey = incomingEpoch;
        }
        lastSeenSeq = snapSeq;
        latestSnapshot = frozenSnapshot;
        if (shouldNotify) {
            notifySnapshotListeners(latestSnapshot);
        }
    }

    function isStaleOrDestroyed(genAtEntry: number): boolean {
        return destroyed || genAtEntry !== connectionGeneration;
    }

    function handleMachineEvent(change: any): void {
        if (destroyed || syncingFromIngest || isElectronPetHost()) return;
        if (!change || change.kind !== 'authoritative-snapshot') return;
        const snap = change.snapshot;
        if (!isValidIncomingSnapshot(snap)) return;
        const snapSeq = Number(snap.seq);
        const incomingEpoch = extractSnapshotEpochKey(snap);
        if (snapSeq === lastSeenSeq && incomingEpoch === lastSeenEpochKey) {
            return;
        }
        recordSnapshotCache(Object.freeze(cloneSnapshot(snap)), incomingEpoch, snapSeq, true);
    }

    function flushPendingBufferedSnapshot(machine: any): boolean {
        if (!pendingBufferedSnapshot || !machine || typeof machine.applyAuthoritativeSnapshot !== 'function') {
            return false;
        }
        const buffered = pendingBufferedSnapshot;
        pendingBufferedSnapshot = null;
        syncingFromIngest = true;
        try {
            machine.applyAuthoritativeSnapshot(buffered);
        } finally {
            syncingFromIngest = false;
        }
        return true;
    }

    function syncFromMachineIfNewer(shouldNotify: boolean): ChatSurfaceSnapshot | null {
        if (destroyed || isElectronPetHost()) return null;
        const genAtEntry = connectionGeneration;
        const machine = getMachine();
        if (!machine) return null;
        // Always let the state machine judge any pre-bootstrap buffered snapshot
        // BEFORE aligning local cache to what the machine actually retained.
        flushPendingBufferedSnapshot(machine);
        if (isStaleOrDestroyed(genAtEntry)) return null;
        if (typeof machine.getLastSnapshot !== 'function') return null;
        let machineSnap: any = null;
        try {
            machineSnap = machine.getLastSnapshot();
        } catch (_) {
            machineSnap = null;
        }
        if (isStaleOrDestroyed(genAtEntry) || !isValidIncomingSnapshot(machineSnap)) return null;
        const mSeq = Number(machineSnap.seq);
        const mEpoch = extractSnapshotEpochKey(machineSnap);
        if (latestSnapshot && mSeq === lastSeenSeq && mEpoch === lastSeenEpochKey) {
            return latestSnapshot;
        }
        recordSnapshotCache(Object.freeze(cloneSnapshot(machineSnap)), mEpoch, mSeq, !!shouldNotify);
        if (isStaleOrDestroyed(genAtEntry)) return null;
        return latestSnapshot;
    }

    function ensureMachineSubscription(): boolean {
        if (destroyed || isElectronPetHost() || machineUnsubscribe) return false;
        const genAtEntry = connectionGeneration;
        const machine = getMachine();
        if (!machine || typeof machine.subscribe !== 'function') return false;
        const unsub = machine.subscribe(handleMachineEvent);
        if (isStaleOrDestroyed(genAtEntry)) {
            if (typeof unsub === 'function') {
                try { unsub(); } catch (_) {}
            }
            return false;
        }
        machineUnsubscribe = unsub;
        syncFromMachineIfNewer(true);
        return !isStaleOrDestroyed(genAtEntry);
    }

    function ingestSnapshot(snapshot: any): ChatSurfaceSnapshotIngestResult {
        if (destroyed) {
            return { applied: false, reason: 'destroyed' };
        }
        if (isElectronPetHost()) {
            return { applied: false, reason: 'pet-host-ignored' };
        }
        if (!isValidIncomingSnapshot(snapshot)) {
            return { applied: false, reason: 'invalid-snapshot' };
        }
        const genAtEntry = connectionGeneration;
        ensureMachineSubscription();
        if (isStaleOrDestroyed(genAtEntry)) {
            return { applied: false, reason: 'destroyed' };
        }
        const snapSeq = Number(snapshot.seq);
        const incomingEpoch = extractSnapshotEpochKey(snapshot);
        const frozen: ChatSurfaceSnapshot = Object.freeze(cloneSnapshot(snapshot));

        const machine = getMachine();
        let machineResult: any = null;
        if (machine && typeof machine.applyAuthoritativeSnapshot === 'function') {
            if (pendingBufferedSnapshot) {
                syncFromMachineIfNewer(true);
                if (isStaleOrDestroyed(genAtEntry)) {
                    return { applied: false, reason: 'destroyed' };
                }
            }
            syncingFromIngest = true;
            try {
                machineResult = machine.applyAuthoritativeSnapshot(frozen);
            } finally {
                syncingFromIngest = false;
            }
            if (isStaleOrDestroyed(genAtEntry)) {
                return { applied: false, reason: 'destroyed' };
            }
            if (!machineResult || machineResult.applied !== true) {
                // If ChatShellStateMachine already absorbed this exact snapshot from
                // another entry point (e.g. dispatchAuthoritativeCommand reply) before
                // surfaceProtocol subscribed, align local cache & listeners now.
                const ms = typeof machine.getState === 'function' ? machine.getState() : null;
                if (
                    ms
                    && ms.authoritativeSnapshotActive
                    && ms.lastSnapshotSeq === snapSeq
                    && (ms.lastSnapshotEpoch || null) === incomingEpoch
                    && (lastSeenSeq !== snapSeq || lastSeenEpochKey !== incomingEpoch)
                ) {
                    recordSnapshotCache(frozen, incomingEpoch, snapSeq, true);
                }
                return {
                    applied: false,
                    reason: (machineResult && machineResult.reason) || 'stale-seq',
                    machineResult,
                };
            }
            recordSnapshotCache(frozen, incomingEpoch, snapSeq, true);
            return {
                applied: true,
                snapshot: latestSnapshot,
                machineResult,
            };
        }

        // Pre-bootstrap-02 buffer path: mirror ChatShellStateMachine epoch/seq monotonicity.
        if (!incomingEpoch && lastSeenEpochKey) {
            return { applied: false, reason: 'stale-epoch' };
        }
        if (incomingEpoch && retiredEpochKeys[incomingEpoch] === true) {
            return { applied: false, reason: 'stale-epoch' };
        }
        const epochChanged = !!(incomingEpoch && lastSeenSeq >= 0 && incomingEpoch !== lastSeenEpochKey);
        if (
            epochChanged
            && lastSeenEpochKey
            && Number.isFinite(Number(incomingEpoch))
            && Number.isFinite(Number(lastSeenEpochKey))
            && Number(incomingEpoch) < Number(lastSeenEpochKey)
        ) {
            return { applied: false, reason: 'stale-epoch' };
        }
        if (!epochChanged && snapSeq <= lastSeenSeq) {
            return { applied: false, reason: 'stale-seq' };
        }
        pendingBufferedSnapshot = frozen;
        recordSnapshotCache(frozen, incomingEpoch, snapSeq, true);
        return {
            applied: true,
            snapshot: latestSnapshot,
            machineResult: null,
        };
    }

    function handleSnapshotDomEvent(event: any): void {
        const detail = event && event.detail;
        if (detail && typeof detail === 'object') {
            ingestSnapshot(detail);
        }
    }

    function attachListener(): boolean {
        if (domListenerAttached) return false;
        if (!targetWindow || typeof targetWindow.addEventListener !== 'function') return false;
        domListenerAttached = true;
        targetWindow.addEventListener(STATE_SNAPSHOT_DOM_EVENT, handleSnapshotDomEvent);
        return true;
    }

    function hydrateLatestSnapshotSync(): ChatSurfaceSnapshot | null {
        if (destroyed) return null;
        const genAtEntry = connectionGeneration;
        const surface = getDesktopChatSurface();
        if (!surface || typeof surface.getLatestSnapshot !== 'function') {
            return null;
        }
        let cached: any = null;
        try {
            cached = surface.getLatestSnapshot();
        } catch (_) {
            cached = null;
        }
        if (isStaleOrDestroyed(genAtEntry)) return null;
        if (cached && typeof cached === 'object') {
            ingestSnapshot(cached);
            if (isStaleOrDestroyed(genAtEntry)) return null;
            return latestSnapshot;
        }
        return null;
    }

    function consumeCommandReplySnapshot(reply: any): boolean {
        if (isElectronPetHost()) return false;
        // Contract A6.2: ALWAYS consume the accompanying snapshot regardless of
        // whether `reply.accepted` is true or false.
        if (!reply || typeof reply !== 'object') return false;
        if (reply.snapshot && typeof reply.snapshot === 'object') {
            ingestSnapshot(reply.snapshot);
            return true;
        }
        if (Number(reply.protocolVersion) === PROTOCOL_VERSION && Number.isFinite(Number(reply.seq))) {
            ingestSnapshot(reply);
            return true;
        }
        return false;
    }

    function dispatchCommand(command?: ChatSurfaceCommand): Promise<ChatSurfaceCommandResult> {
        const surface = getDesktopChatSurface();
        if (!surface || typeof surface.dispatchCommand !== 'function') {
            return Promise.resolve({
                accepted: false,
                reason: 'command-channel-unavailable',
                snapshot: latestSnapshot,
            });
        }
        const raw: Record<string, any> = command && typeof command === 'object' ? command : {};
        const payload = Object.assign(
            {
                protocolVersion: PROTOCOL_VERSION,
                clientSeq: Number.isFinite(Number(raw.clientSeq)) && Number(raw.clientSeq) > 0
                    ? Math.floor(Number(raw.clientSeq))
                    : nextClientSeq(),
                rendererSession: typeof raw.rendererSession === 'string' && raw.rendererSession
                    ? raw.rendererSession
                    : getRendererSession(),
            },
            raw,
        );
        const genAtDispatch = connectionGeneration;
        let promise: Promise<any>;
        try {
            promise = Promise.resolve(surface.dispatchCommand(payload));
        } catch (error) {
            return Promise.resolve({ accepted: false, error, snapshot: latestSnapshot });
        }
        return promise.then(function (reply: any): ChatSurfaceCommandResult {
            if (!destroyed && genAtDispatch === connectionGeneration) {
                consumeCommandReplySnapshot(reply);
            }
            if (reply && typeof reply === 'object' && !Array.isArray(reply)) {
                return reply;
            }
            if (reply === true) {
                return { accepted: true, snapshot: latestSnapshot };
            }
            return {
                accepted: false,
                reason: reply === false ? 'command-rejected' : 'empty-command-reply',
                snapshot: latestSnapshot,
            };
        }).catch(function (error: unknown) {
            return { accepted: false, error, snapshot: latestSnapshot };
        });
    }

    function requestInitialSnapshotIfMissing(): Promise<ChatSurfaceCommandResult> {
        if (destroyed) {
            return Promise.resolve({ accepted: false, reason: 'destroyed', snapshot: null });
        }
        const genAtEntry = connectionGeneration;
        ensureMachineSubscription();
        if (isStaleOrDestroyed(genAtEntry)) {
            return Promise.resolve({ accepted: false, reason: 'destroyed', snapshot: null });
        }
        if (latestSnapshot) {
            return Promise.resolve({ accepted: true, cached: true, snapshot: latestSnapshot });
        }
        const synced = syncFromMachineIfNewer(true);
        if (isStaleOrDestroyed(genAtEntry)) {
            return Promise.resolve({ accepted: false, reason: 'destroyed', snapshot: null });
        }
        if (synced) {
            return Promise.resolve({ accepted: true, cached: true, snapshot: latestSnapshot });
        }
        if (!isSnapshotDriven()) {
            return Promise.resolve({ accepted: false, reason: 'snapshot-protocol-unsupported', snapshot: null });
        }
        initialSnapshotRequested = true;
        return dispatchCommand({ kind: 'get-snapshot' });
    }

    function reportClientCapabilities(): Promise<ChatSurfaceCommandResult> {
        if (capabilitiesReported) {
            return Promise.resolve({ accepted: true, alreadyReported: true, snapshot: latestSnapshot });
        }
        if (capabilitiesReportInFlight) {
            return capabilitiesReportInFlight;
        }
        if (!isSupported()) {
            return Promise.resolve({ accepted: false, reason: 'snapshot-protocol-unsupported', snapshot: null });
        }
        const genAtReport = connectionGeneration;
        const request = dispatchCommand({
            kind: 'client-capabilities',
            protocolVersionSupported: PROTOCOL_VERSION,
            managesOwnAutoOpen: true,
        }).then(function (reply: any) {
            if (capabilitiesReportInFlight === request) {
                capabilitiesReportInFlight = null;
            }
            if (!destroyed && genAtReport === connectionGeneration && reply && reply.accepted === true) {
                capabilitiesReported = true;
            }
            return reply;
        }).catch(function (error: unknown) {
            if (capabilitiesReportInFlight === request) {
                capabilitiesReportInFlight = null;
            }
            return { accepted: false, error, snapshot: latestSnapshot };
        });
        capabilitiesReportInFlight = request;
        return request;
    }

    /**
     * Connects protocol v1 to ChatShellStateMachine:
     * 1) ensures DOM snapshot listener is attached
     * 2) flushes any snapshot buffered before bootstrap-02 loaded
     * 3) synchronously reads `getLatestSnapshot()`
     * 4) when `supportsSurfaceSnapshot === true`, fetches `get-snapshot` if
     *    still empty (closing B3) and reports `client-capabilities`.
     */
    let apiRef: ChatSurfaceProtocolApi | null = null;

    function connect(): Promise<unknown[]> {
        if (apiRef && supersededProtocols.has(apiRef)) {
            return Promise.resolve([]);
        }
        destroyed = false;
        if (apiRef) destroyedProtocols.delete(apiRef);
        const genAtEntry = connectionGeneration;
        if (isElectronPetHost()) {
            // Electron Pet (`index.html`) hosts the avatar and authoritative
            // `game-route-sync.js` uploader, NOT the chat surface consumer.
            // Never claim `managesOwnAutoOpen` or mount chat snapshots on Pet.
            connected = true;
            return Promise.resolve([]);
        }
        attachListener();
        ensureMachineSubscription();
        if (isStaleOrDestroyed(genAtEntry)) {
            return Promise.resolve([]);
        }
        const machine = getMachine();
        syncFromMachineIfNewer(true);
        if (isStaleOrDestroyed(genAtEntry)) {
            return Promise.resolve([]);
        }
        if (isSnapshotDriven()) {
            hydrateLatestSnapshotSync();
            if (isStaleOrDestroyed(genAtEntry)) {
                return Promise.resolve([]);
            }
        }
        const tasks: Array<Promise<unknown>> = [];
        if (isSupported()) {
            if (
                !latestSnapshot
                && !(machine && typeof machine.getState === 'function' && machine.getState().lastSnapshotSeq >= 0)
            ) {
                tasks.push(requestInitialSnapshotIfMissing());
                if (isStaleOrDestroyed(genAtEntry)) {
                    return Promise.resolve([]);
                }
            }
            tasks.push(reportClientCapabilities());
            if (isStaleOrDestroyed(genAtEntry)) {
                return Promise.resolve([]);
            }
        }
        connected = true;
        return tasks.length > 0 ? Promise.all(tasks) : Promise.resolve([]);
    }

    function getLatestSnapshot(): ChatSurfaceSnapshot | null {
        if (latestSnapshot) return latestSnapshot;
        return hydrateLatestSnapshotSync();
    }

    function hasAuthoritativeSnapshot(): boolean {
        if (latestSnapshot) return true;
        const machine = getMachine();
        return !!(
            machine
            && typeof machine.getState === 'function'
            && machine.getState().authoritativeSnapshotActive
            && machine.getState().lastSnapshotSeq >= 0
        );
    }

    function getHostKind(): ChatSurfaceHostKind | null {
        const machine = getMachine();
        const ms = machine && typeof machine.getState === 'function' ? machine.getState() : null;
        if (
            ms
            && ms.authoritativeSnapshotActive
            && ms.lastSnapshotSeq >= 0
            && ms.hostKindExplicit === true
            && (ms.lastSnapshotSeq > lastSeenSeq || (ms.lastSnapshotEpoch || null) !== lastSeenEpochKey)
            && (VALID_HOST_KINDS as readonly string[]).indexOf(ms.hostKind) >= 0
        ) {
            return ms.hostKind as ChatSurfaceHostKind;
        }
        const snap = latestSnapshot;
        if (
            snap
            && typeof snap.hostKind === 'string'
            && (VALID_HOST_KINDS as readonly string[]).indexOf(snap.hostKind) >= 0
        ) {
            return snap.hostKind as ChatSurfaceHostKind;
        }
        if (
            ms
            && ms.authoritativeSnapshotActive
            && ms.lastSnapshotSeq >= 0
            && ms.hostKindExplicit === true
            && (VALID_HOST_KINDS as readonly string[]).indexOf(ms.hostKind) >= 0
        ) {
            return ms.hostKind as ChatSurfaceHostKind;
        }
        const surface = getDesktopChatSurface();
        if (surface && typeof surface.getGeometry === 'function') {
            try {
                const geom = surface.getGeometry();
                if (
                    geom
                    && typeof geom.hostKind === 'string'
                    && (VALID_HOST_KINDS as readonly string[]).indexOf(geom.hostKind) >= 0
                ) {
                    return geom.hostKind as ChatSurfaceHostKind;
                }
            } catch (_) {}
        }
        return null;
    }

    function isSameWindowHost(): boolean {
        const hostKind = getHostKind();
        if (hostKind !== null) {
            return isSameWindowHostKind(hostKind);
        }
        if (latestSnapshot && latestSnapshot.minimizedImplementation) {
            return latestSnapshot.minimizedImplementation === 'same-window-page-ball';
        }
        try {
            const flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
            const body = targetWindow && targetWindow.document && targetWindow.document.body;
            return !!(
                flag
                && flag.enabled === true
                && body
                && body.classList
                && body.classList.contains('electron-chat-window')
            );
        } catch (_) {
            return false;
        }
    }

    function getGeometry(): Record<string, unknown> | null {
        const surface = getDesktopChatSurface();
        if (surface && typeof surface.getGeometry === 'function') {
            try {
                const geom = surface.getGeometry();
                if (geom && typeof geom === 'object') return geom;
            } catch (_) {}
        }
        if (latestSnapshot && latestSnapshot.bounds) {
            return {
                bounds: Object.assign({}, latestSnapshot.bounds),
                workArea: latestSnapshot.workArea ? Object.assign({}, latestSnapshot.workArea) : null,
                hostBounds: latestSnapshot.hostBounds ? Object.assign({}, latestSnapshot.hostBounds) : null,
                hostKind: latestSnapshot.hostKind || 'standalone',
                displayId: latestSnapshot.displayId || 'primary',
                zoomFactor: Number(latestSnapshot.zoomFactor) > 0 ? Number(latestSnapshot.zoomFactor) : 1,
                viewportRevision: Number.isFinite(Number(latestSnapshot.viewportRevision))
                    ? Number(latestSnapshot.viewportRevision)
                    : 0,
                seq: Number(latestSnapshot.seq) || 0,
            };
        }
        const sameWindowApi = targetWindow && targetWindow.__nekoSameWindowChat;
        if (sameWindowApi && sameWindowApi.enabled === true && typeof sameWindowApi.getGeometry === 'function') {
            try {
                return sameWindowApi.getGeometry();
            } catch (_) {}
        }
        return null;
    }

    function syncBounds(request?: Record<string, unknown>, options?: Record<string, unknown>): unknown {
        const surface = getDesktopChatSurface();
        if (surface && typeof surface.syncBounds === 'function') {
            const reply = surface.syncBounds(request || {}, options || {});
            if (!destroyed && reply && typeof reply === 'object' && reply.snapshot) {
                ingestSnapshot(reply.snapshot);
            }
            return reply;
        }
        const sameWindowApi = targetWindow && targetWindow.__nekoSameWindowChat;
        if (sameWindowApi && sameWindowApi.enabled === true && typeof sameWindowApi.syncBounds === 'function') {
            const swReply = sameWindowApi.syncBounds(request || {}, options || {});
            if (!destroyed && swReply && typeof swReply === 'object' && swReply.snapshot) {
                ingestSnapshot(swReply.snapshot);
            }
            return swReply;
        }
        return { snapshot: latestSnapshot, viewportChanged: false };
    }

    function subscribe(listener: (snapshot: ChatSurfaceSnapshot) => void): () => void {
        if (destroyed || typeof listener !== 'function') return function () {};
        const genAtEntry = connectionGeneration;
        ensureMachineSubscription();
        if (isStaleOrDestroyed(genAtEntry)) return function () {};
        const entry = { listener, active: true };
        listeners.push(entry);
        return function unsubscribe() {
            if (!entry.active) return;
            entry.active = false;
            const idx = listeners.indexOf(entry);
            if (idx >= 0) listeners.splice(idx, 1);
        };
    }

    function destroy(): void {
        destroyed = true;
        if (apiRef) destroyedProtocols.add(apiRef);
        connectionGeneration = (connectionGeneration + 1) >>> 0;
        capabilitiesReportInFlight = null;
        if (typeof machineUnsubscribe === 'function') {
            try { machineUnsubscribe(); } catch (_) {}
            machineUnsubscribe = null;
        }
        if (domListenerAttached && targetWindow && typeof targetWindow.removeEventListener === 'function') {
            targetWindow.removeEventListener(STATE_SNAPSHOT_DOM_EVENT, handleSnapshotDomEvent);
        }
        domListenerAttached = false;
        connected = false;
        for (let i = 0; i < listeners.length; i += 1) {
            if (listeners[i]) listeners[i].active = false;
        }
        listeners.length = 0;
    }

    // B3 eager startup hook: listen immediately on protocol initialization,
    // before bootstrap-02/bootstrap-03/page scripts run (skipped on Electron Pet host).
    if (!isElectronPetHost()) {
        attachListener();
        if (isSnapshotDriven()) {
            hydrateLatestSnapshotSync();
        }
    }

    const api: ChatSurfaceProtocolApi = {
        PROTOCOL_VERSION,
        STATE_SNAPSHOT_DOM_EVENT,
        VALID_MINIMIZED_IMPLEMENTATIONS,
        VALID_HOST_KINDS,
        VALID_SUPPRESSION_REASONS,
        VALID_COMPACT_CHAT_STATES,
        isValidMinimizedImplementation,
        isValidIncomingSnapshot,
        isSameWindowHostKind,
        normalizeRect,
        getDesktopChatSurface,
        getCapabilities,
        isSupported,
        isSnapshotDriven,
        supportsWorkAreaClamp,
        getLatestSnapshot,
        hasAuthoritativeSnapshot,
        getHostKind,
        isSameWindowHost,
        getGeometry,
        ingestSnapshot,
        dispatchCommand,
        requestInitialSnapshotIfMissing,
        reportClientCapabilities,
        syncBounds,
        connect,
        subscribe,
        destroy,
        getStatus: function () {
            return {
                connected,
                supported: isSupported(),
                snapshotDriven: isSnapshotDriven(),
                capabilitiesReported,
                initialSnapshotRequested,
                lastSeenSeq,
                lastSeenEpoch: lastSeenEpochKey,
                hostKind: getHostKind(),
            };
        },
    };
    apiRef = api;
    protocolPartsRebinders.set(api, function rebindParts(nextParts: Record<string, any>) {
        if (nextParts && typeof nextParts === 'object') {
            if (I && I.shellStateMachine) {
                fallbackMachine = I.shellStateMachine;
            }
            I = nextParts;
        }
    });
    return api;
}

export function initBootstrapSurfaceProtocol(targetWindow?: any): ChatSurfaceProtocolApi {
    const w = targetWindow || getDefaultWindow();
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getPartsBag(w);

    const boundCreate = function (config?: ChatSurfaceProtocolConfig): ChatSurfaceProtocolApi {
        const merged: ChatSurfaceProtocolConfig = Object.assign(
            { window: w, parts: I },
            config && typeof config === 'object' ? config : {},
        );
        return createChatSurfaceProtocol(merged);
    };

    I.SURFACE_PROTOCOL_VERSION = PROTOCOL_VERSION;
    I.VALID_MINIMIZED_IMPLEMENTATIONS = VALID_MINIMIZED_IMPLEMENTATIONS;
    I.VALID_HOST_KINDS = VALID_HOST_KINDS;
    I.isValidMinimizedImplementation = isValidMinimizedImplementation;
    I.isValidIncomingSnapshot = function (snapshot: unknown): boolean {
        return !!(
            I.surfaceProtocol
            && typeof I.surfaceProtocol.isValidIncomingSnapshot === 'function'
            && I.surfaceProtocol.isValidIncomingSnapshot(snapshot)
        );
    };
    I.isSameWindowHostKind = isSameWindowHostKind;
    I.createChatSurfaceProtocol = boundCreate;
    const prevActive = w && typeof w === 'object' ? activeProtocols.get(w) || null : null;
    const candidate =
        (I.surfaceProtocol && typeof I.surfaceProtocol.destroy === 'function'
            ? I.surfaceProtocol
            : null)
        || (w.nekoChatSurfaceProtocol && typeof w.nekoChatSurfaceProtocol.destroy === 'function'
            ? w.nekoChatSurfaceProtocol
            : null)
        || prevActive;
    const reused = !!(candidate && !destroyedProtocols.has(candidate));
    const protocol = reused ? candidate : boundCreate();
    if (reused) {
        const rebind = protocolPartsRebinders.get(protocol);
        if (rebind) rebind(I);
    }
    if (prevActive && prevActive !== protocol) {
        supersededProtocols.add(prevActive);
    }
    if (candidate && candidate !== protocol) {
        supersededProtocols.add(candidate);
    }
    if (w && typeof w === 'object') {
        activeProtocols.set(w, protocol);
    }
    I.surfaceProtocol = protocol;
    w.nekoChatSurfaceProtocol = protocol;
    return protocol;
}
