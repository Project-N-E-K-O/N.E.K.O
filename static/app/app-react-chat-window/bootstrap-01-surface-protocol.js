/**
 * app-react-chat-window/bootstrap-01-surface-protocol.js
 * Track 1A Chat Surface Protocol v1 consumer bridge.
 *
 * Responsibilities:
 * - Probes `window.nekoDesktopHost?.chatSurface` capabilities
 *   (`supportsSurfaceSnapshot`, `supportsWorkAreaClamp`, `supportsRelativeCrop`,
 *   `supportsHostDrag`, `supportsCrossWindowBus`).
 * - Closes the B3 first-frame snapshot gap: eagerly attaches
 *   `neko:chat-surface-state-snapshot` listener at module load -> synchronously
 *   hydrates `getLatestSnapshot()` -> falls back to `dispatchCommand({ kind: 'get-snapshot' })`
 *   when no snapshot has arrived yet.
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
 * Classic global script; loaded before bootstrap-02-shell-state-machine.js
 * (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    var PROTOCOL_VERSION = 1;
    var STATE_SNAPSHOT_DOM_EVENT = 'neko:chat-surface-state-snapshot';

    // All 6 MinimizedImplementation values are first-class active implementations
    // throughout Phase 1 (including packaged Win/macOS external ball carriers).
    var VALID_MINIMIZED_IMPLEMENTATIONS = Object.freeze([
        'same-window-page-ball',
        'native-wayland-self-ball',
        'external-ball-x11-dom-carrier',
        'external-ball-niri-shape-carrier',
        'external-ball-opacity-carrier',
        'external-ball-shape-carrier'
    ]);

    var VALID_HOST_KINDS = Object.freeze([
        'pet',
        'screen',
        'game',
        'standalone'
    ]);

    var VALID_SUPPRESSION_REASONS = Object.freeze([
        'hide-all',
        'user-closed',
        'drawing-guess',
        'auto-show-suppressed',
        'full-selected',
        'cat-playground-ball',
        'storage-gate'
    ]);

    var VALID_COMPACT_CHAT_STATES = Object.freeze([
        'default',
        'options',
        'input'
    ]);

    function isValidMinimizedImplementation(value) {
        return typeof value === 'string' && VALID_MINIMIZED_IMPLEMENTATIONS.indexOf(value) >= 0;
    }

    /**
     * Cross-repo hard convention (V3-6):
     * Always determine same-window mode via `hostKind !== 'standalone'`
     * (never hardcode `hostKind === 'pet'`) so Phase 2 screen/game hosts
     * work with zero main-repo changes.
     */
    function isSameWindowHostKind(hostKind) {
        return typeof hostKind === 'string'
            && VALID_HOST_KINDS.indexOf(hostKind) >= 0
            && hostKind !== 'standalone';
    }

    function normalizeRect(raw) {
        if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
        var x = Number(raw.x !== undefined ? raw.x : raw.left);
        var y = Number(raw.y !== undefined ? raw.y : raw.top);
        var width = Number(raw.width);
        var height = Number(raw.height);
        if (![x, y, width, height].every(Number.isFinite) || width <= 0 || height <= 0) {
            return null;
        }
        return {
            x: Math.round(x),
            y: Math.round(y),
            width: Math.max(1, Math.round(width)),
            height: Math.max(1, Math.round(height))
        };
    }

    function cloneSnapshot(snapshot) {
        if (!snapshot || typeof snapshot !== 'object') return null;
        var copy = Object.assign({}, snapshot);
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

    function readDefaultDesktopChatSurface(targetWindow) {
        var win = targetWindow || window;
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

    function readRawCapabilities(targetWindow, chatSurface) {
        var win = targetWindow || window;
        var surface = chatSurface || readDefaultDesktopChatSurface(win);
        var caps = null;
        try {
            if (surface && surface.capabilities && typeof surface.capabilities === 'object') {
                caps = surface.capabilities;
            } else if (win && win.nekoChatWindow && win.nekoChatWindow.capabilities && typeof win.nekoChatWindow.capabilities === 'object') {
                caps = win.nekoChatWindow.capabilities;
            }
        } catch (_) {}
        return { surface: surface, caps: caps };
    }

    function resolveBooleanCapability(targetWindow, chatSurface, key) {
        var win = targetWindow || window;
        var info = readRawCapabilities(win, chatSurface);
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

    function createChatSurfaceProtocol(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var targetWindow = opts.window || window;
        var nowFn = typeof opts.now === 'function' ? opts.now : function () { return Date.now(); };

        var listeners = [];
        var domListenerAttached = false;
        var connected = false;
        var destroyed = false;
        var connectionGeneration = 0;
        var capabilitiesReported = false;
        var capabilitiesReportInFlight = null;
        var initialSnapshotRequested = false;
        var machineUnsubscribe = null;
        var syncingFromIngest = false;

        var latestSnapshot = null;
        var pendingBufferedSnapshot = null;
        var lastSeenEpochKey = null;
        var retiredEpochKeys = Object.create(null);
        var lastSeenSeq = -1;
        var fallbackClientSeq = 0;
        var fallbackRendererSession = String(nowFn()) + '-proto-' + Math.random().toString(36).slice(2, 10);

        function isElectronPetHost() {
            try {
                if (targetWindow && targetWindow.__LANLAN_IS_ELECTRON_PET__ === true) {
                    var body = targetWindow.document && targetWindow.document.body;
                    if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                        return true;
                    }
                }
            } catch (_) {}
            return false;
        }

        function getMachine() {
            return opts.shellStateMachine || I.shellStateMachine || null;
        }

        function getDesktopChatSurface() {
            if (typeof opts.getDesktopChatSurface === 'function') {
                return opts.getDesktopChatSurface();
            }
            return readDefaultDesktopChatSurface(targetWindow);
        }

        function getCapabilities() {
            var surface = getDesktopChatSurface();
            var info = readRawCapabilities(targetWindow, surface);
            var rawVersion = info.caps && Number.isFinite(Number(info.caps.protocolVersion))
                ? Math.floor(Number(info.caps.protocolVersion))
                : (surface && Number.isFinite(Number(surface.protocolVersion)) ? Math.floor(Number(surface.protocolVersion)) : 0);

            var supportsSurfaceSnapshot = resolveBooleanCapability(targetWindow, surface, 'supportsSurfaceSnapshot') === true;
            var supportsWorkAreaClamp = resolveBooleanCapability(targetWindow, surface, 'supportsWorkAreaClamp') === true;
            var supportsCrossWindowBus = resolveBooleanCapability(targetWindow, surface, 'supportsCrossWindowBus') === true;
            var supportsRelativeCrop = resolveBooleanCapability(targetWindow, surface, 'supportsRelativeCrop') === true;
            var supportsHostDrag = resolveBooleanCapability(targetWindow, surface, 'supportsHostDrag') === true;

            return Object.freeze({
                protocolVersion: supportsSurfaceSnapshot ? (rawVersion || PROTOCOL_VERSION) : rawVersion,
                supportsSurfaceSnapshot: supportsSurfaceSnapshot,
                supportsWorkAreaClamp: supportsWorkAreaClamp,
                supportsCrossWindowBus: supportsCrossWindowBus,
                supportsRelativeCrop: supportsRelativeCrop,
                supportsHostDrag: supportsHostDrag
            });
        }

        /**
         * Returns true when the desktop shell explicitly advertises Track 1A
         * v1 protocol (`supportsSurfaceSnapshot === true`).
         */
        function isSupported() {
            return getCapabilities().supportsSurfaceSnapshot === true;
        }

        /**
         * Returns true when the renderer operates in snapshot-authoritative mode:
         * either explicit `supportsSurfaceSnapshot === true`, or a chatSurface
         * bridge exposing `getLatestSnapshot` (unless explicitly disabled with
         * `supportsSurfaceSnapshot: false`).
         */
        function isSnapshotDriven() {
            var surface = getDesktopChatSurface();
            var explicit = resolveBooleanCapability(targetWindow, surface, 'supportsSurfaceSnapshot');
            if (explicit !== null) return explicit === true;
            return !!(surface && typeof surface.getLatestSnapshot === 'function');
        }

        function supportsWorkAreaClamp() {
            return getCapabilities().supportsWorkAreaClamp === true;
        }

        function isValidIncomingSnapshot(snapshot) {
            if (!snapshot || typeof snapshot !== 'object' || Array.isArray(snapshot)) return false;
            var seq = Number(snapshot.seq);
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
                && VALID_HOST_KINDS.indexOf(snapshot.hostKind) < 0
            ) {
                return false;
            }
            return true;
        }

        function nextClientSeq() {
            var machine = getMachine();
            if (machine && typeof machine.nextClientSeq === 'function') {
                return machine.nextClientSeq();
            }
            fallbackClientSeq += 1;
            return fallbackClientSeq;
        }

        function getRendererSession() {
            var machine = getMachine();
            if (machine && typeof machine.getRendererSession === 'function') {
                var session = machine.getRendererSession();
                if (typeof session === 'string' && session) return session;
            }
            return fallbackRendererSession;
        }

        function notifySnapshotListeners(snapshot) {
            var copy = listeners.slice();
            for (var i = 0; i < copy.length; i += 1) {
                var entry = copy[i];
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

        function extractSnapshotEpochKey(snapshot) {
            if (!snapshot || typeof snapshot !== 'object') return null;
            var raw = snapshot.hostSession !== undefined && snapshot.hostSession !== null
                ? String(snapshot.hostSession).trim()
                : (snapshot.epoch !== undefined && snapshot.epoch !== null ? String(snapshot.epoch).trim() : '');
            return raw || null;
        }

        function recordSnapshotCache(frozenSnapshot, incomingEpoch, snapSeq, shouldNotify) {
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

        function isStaleOrDestroyed(genAtEntry) {
            return destroyed || genAtEntry !== connectionGeneration;
        }

        function handleMachineEvent(change) {
            if (destroyed || syncingFromIngest || isElectronPetHost()) return;
            if (!change || change.kind !== 'authoritative-snapshot') return;
            var snap = change.snapshot;
            if (!isValidIncomingSnapshot(snap)) return;
            var snapSeq = Number(snap.seq);
            var incomingEpoch = extractSnapshotEpochKey(snap);
            if (snapSeq === lastSeenSeq && incomingEpoch === lastSeenEpochKey) {
                return;
            }
            recordSnapshotCache(Object.freeze(cloneSnapshot(snap)), incomingEpoch, snapSeq, true);
        }

        function flushPendingBufferedSnapshot(machine) {
            if (!pendingBufferedSnapshot || !machine || typeof machine.applyAuthoritativeSnapshot !== 'function') {
                return false;
            }
            var buffered = pendingBufferedSnapshot;
            pendingBufferedSnapshot = null;
            syncingFromIngest = true;
            try {
                machine.applyAuthoritativeSnapshot(buffered);
            } finally {
                syncingFromIngest = false;
            }
            return true;
        }

        function syncFromMachineIfNewer(shouldNotify) {
            if (destroyed || isElectronPetHost()) return null;
            var genAtEntry = connectionGeneration;
            var machine = getMachine();
            if (!machine) return null;
            // Always let the state machine judge any pre-bootstrap buffered snapshot
            // BEFORE aligning local cache to what the machine actually retained.
            flushPendingBufferedSnapshot(machine);
            if (isStaleOrDestroyed(genAtEntry)) return null;
            if (typeof machine.getLastSnapshot !== 'function') return null;
            var machineSnap = null;
            try {
                machineSnap = machine.getLastSnapshot();
            } catch (_) {
                machineSnap = null;
            }
            if (isStaleOrDestroyed(genAtEntry) || !isValidIncomingSnapshot(machineSnap)) return null;
            var mSeq = Number(machineSnap.seq);
            var mEpoch = extractSnapshotEpochKey(machineSnap);
            if (latestSnapshot && mSeq === lastSeenSeq && mEpoch === lastSeenEpochKey) {
                return latestSnapshot;
            }
            recordSnapshotCache(Object.freeze(cloneSnapshot(machineSnap)), mEpoch, mSeq, !!shouldNotify);
            if (isStaleOrDestroyed(genAtEntry)) return null;
            return latestSnapshot;
        }

        function ensureMachineSubscription() {
            if (destroyed || isElectronPetHost() || machineUnsubscribe) return false;
            var genAtEntry = connectionGeneration;
            var machine = getMachine();
            if (!machine || typeof machine.subscribe !== 'function') return false;
            var unsub = machine.subscribe(handleMachineEvent);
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

        function ingestSnapshot(snapshot) {
            if (destroyed) {
                return { applied: false, reason: 'destroyed' };
            }
            if (isElectronPetHost()) {
                return { applied: false, reason: 'pet-host-ignored' };
            }
            if (!isValidIncomingSnapshot(snapshot)) {
                return { applied: false, reason: 'invalid-snapshot' };
            }
            var genAtEntry = connectionGeneration;
            ensureMachineSubscription();
            if (isStaleOrDestroyed(genAtEntry)) {
                return { applied: false, reason: 'destroyed' };
            }
            var snapSeq = Number(snapshot.seq);
            var incomingEpoch = extractSnapshotEpochKey(snapshot);
            var frozen = Object.freeze(cloneSnapshot(snapshot));

            var machine = getMachine();
            var machineResult = null;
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
                    var ms = typeof machine.getState === 'function' ? machine.getState() : null;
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
                        machineResult: machineResult
                    };
                }
                recordSnapshotCache(frozen, incomingEpoch, snapSeq, true);
                return {
                    applied: true,
                    snapshot: latestSnapshot,
                    machineResult: machineResult
                };
            }

            // Pre-bootstrap-02 buffer path: mirror ChatShellStateMachine epoch/seq monotonicity.
            if (!incomingEpoch && lastSeenEpochKey) {
                return { applied: false, reason: 'stale-epoch' };
            }
            if (incomingEpoch && retiredEpochKeys[incomingEpoch] === true) {
                return { applied: false, reason: 'stale-epoch' };
            }
            var epochChanged = !!(incomingEpoch && lastSeenSeq >= 0 && incomingEpoch !== lastSeenEpochKey);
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
                machineResult: null
            };
        }

        function handleSnapshotDomEvent(event) {
            var detail = event && event.detail;
            if (detail && typeof detail === 'object') {
                ingestSnapshot(detail);
            }
        }

        function attachListener() {
            if (domListenerAttached) return false;
            if (!targetWindow || typeof targetWindow.addEventListener !== 'function') return false;
            domListenerAttached = true;
            targetWindow.addEventListener(STATE_SNAPSHOT_DOM_EVENT, handleSnapshotDomEvent);
            return true;
        }

        function hydrateLatestSnapshotSync() {
            if (destroyed) return null;
            var genAtEntry = connectionGeneration;
            var surface = getDesktopChatSurface();
            if (!surface || typeof surface.getLatestSnapshot !== 'function') {
                return null;
            }
            var cached = null;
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

        function consumeCommandReplySnapshot(reply) {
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

        function dispatchCommand(command) {
            var surface = getDesktopChatSurface();
            if (!surface || typeof surface.dispatchCommand !== 'function') {
                return Promise.resolve({
                    accepted: false,
                    reason: 'command-channel-unavailable',
                    snapshot: latestSnapshot
                });
            }
            var raw = command && typeof command === 'object' ? command : {};
            var payload = Object.assign(
                {
                    protocolVersion: PROTOCOL_VERSION,
                    clientSeq: Number.isFinite(Number(raw.clientSeq)) && Number(raw.clientSeq) > 0
                        ? Math.floor(Number(raw.clientSeq))
                        : nextClientSeq(),
                    rendererSession: typeof raw.rendererSession === 'string' && raw.rendererSession
                        ? raw.rendererSession
                        : getRendererSession()
                },
                raw
            );
            var genAtDispatch = connectionGeneration;
            var promise;
            try {
                promise = Promise.resolve(surface.dispatchCommand(payload));
            } catch (error) {
                return Promise.resolve({ accepted: false, error: error, snapshot: latestSnapshot });
            }
            return promise.then(function (reply) {
                if (!destroyed && genAtDispatch === connectionGeneration) {
                    consumeCommandReplySnapshot(reply);
                }
                return reply;
            }).catch(function (error) {
                return { accepted: false, error: error, snapshot: latestSnapshot };
            });
        }

        function requestInitialSnapshotIfMissing() {
            if (destroyed) {
                return Promise.resolve({ accepted: false, reason: 'destroyed', snapshot: null });
            }
            var genAtEntry = connectionGeneration;
            ensureMachineSubscription();
            if (isStaleOrDestroyed(genAtEntry)) {
                return Promise.resolve({ accepted: false, reason: 'destroyed', snapshot: null });
            }
            if (latestSnapshot) {
                return Promise.resolve({ accepted: true, cached: true, snapshot: latestSnapshot });
            }
            var synced = syncFromMachineIfNewer(true);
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

        function reportClientCapabilities() {
            if (capabilitiesReported) {
                return Promise.resolve({ accepted: true, alreadyReported: true, snapshot: latestSnapshot });
            }
            if (capabilitiesReportInFlight) {
                return capabilitiesReportInFlight;
            }
            if (!isSupported()) {
                return Promise.resolve({ accepted: false, reason: 'snapshot-protocol-unsupported', snapshot: null });
            }
            var genAtReport = connectionGeneration;
            var request = dispatchCommand({
                kind: 'client-capabilities',
                protocolVersionSupported: PROTOCOL_VERSION,
                managesOwnAutoOpen: true
            }).then(function (reply) {
                if (capabilitiesReportInFlight === request) {
                    capabilitiesReportInFlight = null;
                }
                if (!destroyed && genAtReport === connectionGeneration && reply && reply.accepted === true) {
                    capabilitiesReported = true;
                }
                return reply;
            }).catch(function (error) {
                if (capabilitiesReportInFlight === request) {
                    capabilitiesReportInFlight = null;
                }
                return { accepted: false, error: error, snapshot: latestSnapshot };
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
        function connect() {
            destroyed = false;
            var genAtEntry = connectionGeneration;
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
            var machine = getMachine();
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
            var tasks = [];
            if (isSupported()) {
                if (!latestSnapshot && !(machine && typeof machine.getState === 'function' && machine.getState().lastSnapshotSeq >= 0)) {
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

        function getLatestSnapshot() {
            if (latestSnapshot) return latestSnapshot;
            return hydrateLatestSnapshotSync();
        }

        function hasAuthoritativeSnapshot() {
            if (latestSnapshot) return true;
            var machine = getMachine();
            return !!(
                machine
                && typeof machine.getState === 'function'
                && machine.getState().authoritativeSnapshotActive
                && machine.getState().lastSnapshotSeq >= 0
            );
        }

        function getHostKind() {
            var machine = getMachine();
            var ms = machine && typeof machine.getState === 'function' ? machine.getState() : null;
            if (
                ms
                && ms.authoritativeSnapshotActive
                && ms.lastSnapshotSeq >= 0
                && ms.hostKindExplicit === true
                && (ms.lastSnapshotSeq > lastSeenSeq || (ms.lastSnapshotEpoch || null) !== lastSeenEpochKey)
                && VALID_HOST_KINDS.indexOf(ms.hostKind) >= 0
            ) {
                return ms.hostKind;
            }
            var snap = latestSnapshot;
            if (snap && typeof snap.hostKind === 'string' && VALID_HOST_KINDS.indexOf(snap.hostKind) >= 0) {
                return snap.hostKind;
            }
            if (
                ms
                && ms.authoritativeSnapshotActive
                && ms.lastSnapshotSeq >= 0
                && ms.hostKindExplicit === true
                && VALID_HOST_KINDS.indexOf(ms.hostKind) >= 0
            ) {
                return ms.hostKind;
            }
            var surface = getDesktopChatSurface();
            if (surface && typeof surface.getGeometry === 'function') {
                try {
                    var geom = surface.getGeometry();
                    if (geom && typeof geom.hostKind === 'string' && VALID_HOST_KINDS.indexOf(geom.hostKind) >= 0) {
                        return geom.hostKind;
                    }
                } catch (_) {}
            }
            return null;
        }

        function isSameWindowHost() {
            var hostKind = getHostKind();
            if (hostKind !== null) {
                return isSameWindowHostKind(hostKind);
            }
            if (latestSnapshot && latestSnapshot.minimizedImplementation) {
                return latestSnapshot.minimizedImplementation === 'same-window-page-ball';
            }
            try {
                var flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
                var body = targetWindow && targetWindow.document && targetWindow.document.body;
                return !!(flag && flag.enabled === true && body && body.classList && body.classList.contains('electron-chat-window'));
            } catch (_) {
                return false;
            }
        }

        function getGeometry() {
            var surface = getDesktopChatSurface();
            if (surface && typeof surface.getGeometry === 'function') {
                try {
                    var geom = surface.getGeometry();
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
                    seq: Number(latestSnapshot.seq) || 0
                };
            }
            var sameWindowApi = targetWindow && targetWindow.__nekoSameWindowChat;
            if (sameWindowApi && sameWindowApi.enabled === true && typeof sameWindowApi.getGeometry === 'function') {
                try {
                    return sameWindowApi.getGeometry();
                } catch (_) {}
            }
            return null;
        }

        function syncBounds(request, options) {
            var surface = getDesktopChatSurface();
            if (surface && typeof surface.syncBounds === 'function') {
                var reply = surface.syncBounds(request || {}, options || {});
                if (!destroyed && reply && typeof reply === 'object' && reply.snapshot) {
                    ingestSnapshot(reply.snapshot);
                }
                return reply;
            }
            var sameWindowApi = targetWindow && targetWindow.__nekoSameWindowChat;
            if (sameWindowApi && sameWindowApi.enabled === true && typeof sameWindowApi.syncBounds === 'function') {
                var swReply = sameWindowApi.syncBounds(request || {}, options || {});
                if (!destroyed && swReply && typeof swReply === 'object' && swReply.snapshot) {
                    ingestSnapshot(swReply.snapshot);
                }
                return swReply;
            }
            return { snapshot: latestSnapshot, viewportChanged: false };
        }

        function subscribe(listener) {
            if (destroyed || typeof listener !== 'function') return function () {};
            var genAtEntry = connectionGeneration;
            ensureMachineSubscription();
            if (isStaleOrDestroyed(genAtEntry)) return function () {};
            var entry = { listener: listener, active: true };
            listeners.push(entry);
            return function unsubscribe() {
                if (!entry.active) return;
                entry.active = false;
                var idx = listeners.indexOf(entry);
                if (idx >= 0) listeners.splice(idx, 1);
            };
        }

        function destroy() {
            destroyed = true;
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
            for (var i = 0; i < listeners.length; i += 1) {
                if (listeners[i]) listeners[i].active = false;
            }
            listeners.length = 0;
        }

        // B3 eager startup hook: listen immediately at module evaluation time,
        // before bootstrap-02/bootstrap-03/page scripts run (skipped on Electron Pet host).
        if (!isElectronPetHost()) {
            attachListener();
            if (isSnapshotDriven()) {
                hydrateLatestSnapshotSync();
            }
        }

        return {
            PROTOCOL_VERSION: PROTOCOL_VERSION,
            STATE_SNAPSHOT_DOM_EVENT: STATE_SNAPSHOT_DOM_EVENT,
            VALID_MINIMIZED_IMPLEMENTATIONS: VALID_MINIMIZED_IMPLEMENTATIONS,
            VALID_HOST_KINDS: VALID_HOST_KINDS,
            VALID_SUPPRESSION_REASONS: VALID_SUPPRESSION_REASONS,
            VALID_COMPACT_CHAT_STATES: VALID_COMPACT_CHAT_STATES,
            isValidMinimizedImplementation: isValidMinimizedImplementation,
            isValidIncomingSnapshot: isValidIncomingSnapshot,
            isSameWindowHostKind: isSameWindowHostKind,
            normalizeRect: normalizeRect,
            getDesktopChatSurface: getDesktopChatSurface,
            getCapabilities: getCapabilities,
            isSupported: isSupported,
            isSnapshotDriven: isSnapshotDriven,
            supportsWorkAreaClamp: supportsWorkAreaClamp,
            getLatestSnapshot: getLatestSnapshot,
            hasAuthoritativeSnapshot: hasAuthoritativeSnapshot,
            getHostKind: getHostKind,
            isSameWindowHost: isSameWindowHost,
            getGeometry: getGeometry,
            ingestSnapshot: ingestSnapshot,
            dispatchCommand: dispatchCommand,
            requestInitialSnapshotIfMissing: requestInitialSnapshotIfMissing,
            reportClientCapabilities: reportClientCapabilities,
            syncBounds: syncBounds,
            connect: connect,
            subscribe: subscribe,
            destroy: destroy,
            getStatus: function () {
                return {
                    connected: connected,
                    supported: isSupported(),
                    snapshotDriven: isSnapshotDriven(),
                    capabilitiesReported: capabilitiesReported,
                    initialSnapshotRequested: initialSnapshotRequested,
                    lastSeenSeq: lastSeenSeq,
                    lastSeenEpoch: lastSeenEpochKey,
                    hostKind: getHostKind()
                };
            }
        };
    }

    I.SURFACE_PROTOCOL_VERSION = PROTOCOL_VERSION;
    I.VALID_MINIMIZED_IMPLEMENTATIONS = VALID_MINIMIZED_IMPLEMENTATIONS;
    I.VALID_HOST_KINDS = VALID_HOST_KINDS;
    I.isValidMinimizedImplementation = isValidMinimizedImplementation;
    I.isValidIncomingSnapshot = function (snapshot) {
        return !!(I.surfaceProtocol && typeof I.surfaceProtocol.isValidIncomingSnapshot === 'function'
            && I.surfaceProtocol.isValidIncomingSnapshot(snapshot));
    };
    I.isSameWindowHostKind = isSameWindowHostKind;
    I.createChatSurfaceProtocol = createChatSurfaceProtocol;
    I.surfaceProtocol = createChatSurfaceProtocol();
    window.nekoChatSurfaceProtocol = I.surfaceProtocol;
})();
