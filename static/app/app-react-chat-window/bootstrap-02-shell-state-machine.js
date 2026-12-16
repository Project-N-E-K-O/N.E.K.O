/**
 * app-react-chat-window/bootstrap-02-shell-state-machine.js
 * Single authoritative renderer shell state machine for surfaceMode
 * ('full' | 'compact' | 'minimized'), restorable mode, compactChatState,
 * visibility, and priority leases.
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
 * Classic global script; loaded before bootstrap-03-launch-coordinator.js and
 * bootstrap-state-and-geometry.js (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    var SURFACE_MODES = ['full', 'compact', 'minimized'];
    var RESTORABLE_SURFACE_MODES = ['full', 'compact'];
    var COMPACT_CHAT_STATES = ['default', 'options', 'input'];
    var SNAPSHOT_EVENT_NAME = 'neko:chat-surface-state-snapshot';

    var LEASE_PRIORITIES = Object.freeze({
        'tutorial': 90,
        'theater': 80,
        'audio-message': 70,
        'nekopower-ask': 65,
        'game': 50,
        'idle-dock': 30
    });

    var VALID_MINIMIZED_IMPLEMENTATIONS = Object.freeze([
        'same-window-page-ball',
        'native-wayland-self-ball',
        'external-ball-x11-dom-carrier',
        'external-ball-niri-shape-carrier',
        'external-ball-opacity-carrier',
        'external-ball-shape-carrier'
    ]);

    var HARD_VISIBILITY_SUPPRESSIONS = Object.freeze([
        'hide-all',
        'user-closed',
        'drawing-guess',
        'auto-show-suppressed',
        'storage-gate'
    ]);

    function normalizeSurfaceMode(mode) {
        return SURFACE_MODES.indexOf(mode) >= 0 ? mode : 'compact';
    }

    function normalizeRestorableSurfaceMode(mode) {
        return RESTORABLE_SURFACE_MODES.indexOf(mode) >= 0 ? mode : 'compact';
    }

    function normalizeCompactChatState(mode) {
        return COMPACT_CHAT_STATES.indexOf(mode) >= 0 ? mode : 'default';
    }

    function normalizeRoundKey(value) {
        if (value === null || value === undefined) return '';
        var str = String(value).trim();
        return str;
    }

    function clonePlainObject(value) {
        if (!value || typeof value !== 'object') return null;
        return Object.assign({}, value);
    }

    function cloneLeasesMap(leases) {
        var out = Object.create(null);
        var keys = Object.keys(leases);
        for (var i = 0; i < keys.length; i += 1) {
            var key = keys[i];
            if (leases[key]) {
                out[key] = Object.assign({}, leases[key]);
            }
        }
        return out;
    }

    function isElectronPetHostWindow(targetWindow) {
        var win = targetWindow || window;
        try {
            if (win && win.__LANLAN_IS_ELECTRON_PET__ === true) {
                var body = win.document && win.document.body;
                if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                    return true;
                }
            }
        } catch (_) {}
        return false;
    }

    function defaultGetDesktopChatSurface() {
        if (isElectronPetHostWindow(window)) {
            return null;
        }
        try {
            return window.nekoDesktopHost && window.nekoDesktopHost.chatSurface
                ? window.nekoDesktopHost.chatSurface
                : null;
        } catch (_) {
            return null;
        }
    }

    function defaultSupportsAuthoritativeSurfaceSnapshot() {
        try {
            var chatSurface = defaultGetDesktopChatSurface();
            if (chatSurface) {
                if (chatSurface.capabilities && typeof chatSurface.capabilities.supportsSurfaceSnapshot === 'boolean') {
                    return chatSurface.capabilities.supportsSurfaceSnapshot === true;
                }
                if (typeof chatSurface.supportsSurfaceSnapshot === 'boolean') {
                    return chatSurface.supportsSurfaceSnapshot === true;
                }
            }
            if (window.nekoChatWindow) {
                if (window.nekoChatWindow.capabilities && typeof window.nekoChatWindow.capabilities.supportsSurfaceSnapshot === 'boolean') {
                    return window.nekoChatWindow.capabilities.supportsSurfaceSnapshot === true;
                }
                if (typeof window.nekoChatWindow.supportsSurfaceSnapshot === 'boolean') {
                    return window.nekoChatWindow.supportsSurfaceSnapshot === true;
                }
            }
            if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function defaultDispatchDesktopCommand(command) {
        try {
            var chatSurface = defaultGetDesktopChatSurface();
            if (chatSurface && typeof chatSurface.dispatchCommand === 'function') {
                return Promise.resolve(chatSurface.dispatchCommand(command));
            }
        } catch (error) {
            return Promise.resolve({ accepted: false, error: error });
        }
        return Promise.resolve({ accepted: false, reason: 'no-desktop-dispatcher' });
    }

    function mapCommandSource(source) {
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

    function deriveEffectiveSurfaceModeFromSnapshot(snapshot, coerceMode) {
        if (SURFACE_MODES.indexOf(snapshot.effectiveSurfaceMode) >= 0) {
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

    function deriveDesiredPresentationFromState(state) {
        var winner = null;
        var owners = Object.keys(state.leases);
        for (var i = 0; i < owners.length; i += 1) {
            var lease = state.leases[owners[i]];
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
            desired: winner ? winner.desiredPresentation : state.basePresentation
        };
    }

    function createChatShellStateMachine(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var nowFn = typeof opts.now === 'function' ? opts.now : function () { return Date.now(); };
        var listeners = [];
        var notifyQueue = [];
        var isNotifying = false;
        var shimWarnedOnce = false;
        var snapshotBridgeInstalled = false;

        var state = {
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
            deprecatedMinimizedWriteCount: 0
        };

        if (state.surfaceMode === 'full' || state.surfaceMode === 'compact') {
            state.lastRestorableSurfaceMode = state.surfaceMode;
        }

        function coerceMode(mode) {
            if (typeof opts.coerceMode === 'function') {
                return normalizeSurfaceMode(opts.coerceMode(mode));
            }
            if (typeof I.coerceChatSurfaceModeForHost === 'function') {
                return normalizeSurfaceMode(I.coerceChatSurfaceModeForHost(mode));
            }
            return normalizeSurfaceMode(mode);
        }

        function coerceRestorable(mode) {
            var coerced = coerceMode(mode);
            return coerced === 'minimized' ? normalizeRestorableSurfaceMode(state.lastRestorableSurfaceMode) : coerced;
        }

        function isAuthoritativeSnapshotDriven() {
            if (state.authoritativeSnapshotActive) return true;
            if (typeof opts.supportsSurfaceSnapshot === 'function') {
                return !!opts.supportsSurfaceSnapshot();
            }
            if (typeof opts.supportsSurfaceSnapshot === 'boolean') {
                return opts.supportsSurfaceSnapshot;
            }
            return defaultSupportsAuthoritativeSurfaceSnapshot();
        }

        function isAudioMessageActiveNow() {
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
        function notify(change) {
            var snapshot = getState();
            var payload = Object.assign({ state: snapshot }, change || {});
            notifyQueue.push(payload);
            if (isNotifying) return;
            isNotifying = true;
            try {
                while (notifyQueue.length > 0) {
                    var nextPayload = notifyQueue.shift();
                    var copy = listeners.slice();
                    for (var i = 0; i < copy.length; i += 1) {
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

        function nextClientSeq() {
            state.clientSeq += 1;
            return state.clientSeq;
        }

        function dispatchAuthoritativeCommand(command) {
            var dispatcher = typeof opts.dispatchCommand === 'function'
                ? opts.dispatchCommand
                : defaultDispatchDesktopCommand;
            var resultPromise;
            try {
                resultPromise = Promise.resolve(dispatcher(command));
            } catch (error) {
                return Promise.resolve({ accepted: false, error: error });
            }
            return resultPromise.then(function (response) {
                // Contract A6.2: consume returned authoritative snapshot even when accepted === false.
                if (response && typeof response === 'object') {
                    if (response.snapshot && typeof response.snapshot === 'object') {
                        applyAuthoritativeSnapshot(response.snapshot);
                    } else if (typeof response.seq === 'number' && response.protocolVersion === 1) {
                        applyAuthoritativeSnapshot(response);
                    }
                }
                return response;
            }).catch(function (error) {
                return { accepted: false, error: error };
            });
        }

        function recomputeDerivedLeases() {
            var derived = deriveDesiredPresentationFromState(state);
            state.ownerLease = derived.ownerLease;
            return derived;
        }

        function getSurfaceMode() {
            return coerceMode(state.surfaceMode);
        }

        function isMinimized() {
            return getSurfaceMode() === 'minimized';
        }

        function getCompactChatState() {
            return normalizeCompactChatState(state.compactChatState);
        }

        function setCompactChatState(nextCompactState) {
            state.compactChatState = normalizeCompactChatState(nextCompactState);
            return state.compactChatState;
        }

        function getLastRestorableSurfaceMode() {
            return coerceRestorable(state.lastRestorableSurfaceMode);
        }

        function setLastRestorableSurfaceMode(mode) {
            // Hard invariant: never optimistically overwrite restorable mode under Electron snapshot authority.
            if (isAuthoritativeSnapshotDriven()) {
                return getLastRestorableSurfaceMode();
            }
            var coerced = coerceMode(mode);
            if (coerced === 'full' || coerced === 'compact') {
                state.lastRestorableSurfaceMode = coerced;
            }
            return getLastRestorableSurfaceMode();
        }

        function getState() {
            var mode = getSurfaceMode();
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
                deprecatedMinimizedWriteCount: state.deprecatedMinimizedWriteCount
            };
        }

        function applyAuthoritativeSnapshot(snapshot) {
            if (isElectronPetHostWindow(opts.eventTarget || window)) {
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
            var seq = Number(snapshot.seq);
            var rawEpoch = snapshot.hostSession !== undefined && snapshot.hostSession !== null
                ? String(snapshot.hostSession).trim()
                : (snapshot.epoch !== undefined && snapshot.epoch !== null ? String(snapshot.epoch).trim() : '');
            var incomingEpoch = rawEpoch || null;
            if (!incomingEpoch && state.lastSnapshotEpoch) {
                return { applied: false, reason: 'stale-epoch', state: getState() };
            }
            if (incomingEpoch && state.retiredSnapshotEpochs[incomingEpoch] === true) {
                return { applied: false, reason: 'stale-epoch', state: getState() };
            }
            var epochChanged = !!(incomingEpoch && state.lastSnapshotSeq >= 0 && incomingEpoch !== state.lastSnapshotEpoch);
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

            var previousMode = getSurfaceMode();
            var previousVisible = state.visible;
            if (epochChanged && state.lastSnapshotEpoch) {
                state.retiredSnapshotEpochs[state.lastSnapshotEpoch] = true;
            }
            state.lastSnapshotSeq = seq;
            if (incomingEpoch) {
                state.lastSnapshotEpoch = incomingEpoch;
            }
            state.lastSnapshot = clonePlainObject(snapshot);
            state.authoritativeSnapshotActive = true;

            var nextMode = deriveEffectiveSurfaceModeFromSnapshot(snapshot, coerceMode);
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
                state.leases[state.ownerLease.owner] = Object.assign(
                    { priority: LEASE_PRIORITIES[state.ownerLease.owner] },
                    state.ownerLease
                );
            }
            if (
                state.ownerLease
                && typeof state.ownerLease.desiredCompactState === 'string'
                && COMPACT_CHAT_STATES.indexOf(state.ownerLease.desiredCompactState) >= 0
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
                && VALID_MINIMIZED_IMPLEMENTATIONS.indexOf(snapshot.minimizedImplementation) >= 0
            ) {
                state.minimizedImplementation = snapshot.minimizedImplementation;
            }

            notify({
                kind: 'authoritative-snapshot',
                previousMode: previousMode,
                mode: nextMode,
                previousVisible: previousVisible,
                visible: state.visible,
                seq: seq,
                snapshot: clonePlainObject(state.lastSnapshot)
            });
            return {
                applied: true,
                previousMode: previousMode,
                mode: nextMode,
                previousVisible: previousVisible,
                visible: state.visible,
                seq: seq,
                state: getState()
            };
        }

        function attachAuthoritativeSnapshotBridge(targetWindow) {
            if (snapshotBridgeInstalled) return false;
            var eventTarget = targetWindow || opts.eventTarget || window;
            if (isElectronPetHostWindow(eventTarget)) return false;
            if (!eventTarget || typeof eventTarget.addEventListener !== 'function') return false;
            snapshotBridgeInstalled = true;
            eventTarget.addEventListener(SNAPSHOT_EVENT_NAME, function (event) {
                var detail = event && event.detail;
                if (detail && typeof detail === 'object') {
                    applyAuthoritativeSnapshot(detail);
                }
            });
            if (isAuthoritativeSnapshotDriven()) {
                var chatSurface = typeof opts.getDesktopChatSurface === 'function'
                    ? opts.getDesktopChatSurface()
                    : defaultGetDesktopChatSurface();
                if (chatSurface && typeof chatSurface.getLatestSnapshot === 'function') {
                    try {
                        var cached = chatSurface.getLatestSnapshot();
                        if (cached && typeof cached === 'object') {
                            applyAuthoritativeSnapshot(cached);
                        }
                    } catch (_) {}
                }
            }
            return true;
        }

        function canOwnerCollapse(owner, options) {
            var collapseOpts = options && typeof options === 'object' ? options : {};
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
            var hasOwner = typeof owner === 'string' && Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, owner);
            if (!hasOwner) {
                return true;
            }
            if (owner === 'game') {
                var requestedRoundKey = normalizeRoundKey(collapseOpts.roundKey);
                var activeGameRoundKey = state.leases.game ? normalizeRoundKey(state.leases.game.roundKey) : '';
                var effectiveRoundKey = requestedRoundKey || activeGameRoundKey;
                if (effectiveRoundKey && effectiveRoundKey === state.userOverriddenGameRoundKey) {
                    return false;
                }
            }
            var requesterPriority = LEASE_PRIORITIES[owner];
            if (
                state.ownerLease
                && state.ownerLease.desiredPresentation === 'expanded'
                && Number(state.ownerLease.priority) > requesterPriority
            ) {
                return false;
            }
            var owners = Object.keys(state.leases);
            for (var i = 0; i < owners.length; i += 1) {
                var lease = state.leases[owners[i]];
                if (!lease || lease.desiredPresentation !== 'expanded') continue;
                if (lease.priority > requesterPriority) {
                    return false;
                }
            }
            return true;
        }

        function recordUserGameOverrideIfApplicable(nextMode, options) {
            if (nextMode === 'minimized') return;
            var meta = options && typeof options === 'object' ? options : {};
            if (meta.userAction === false) return;
            var source = String(meta.source || '');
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

        function commitLocalSurfaceMode(nextMode, options) {
            var commitOpts = options && typeof options === 'object' ? options : {};
            var previousMode = getSurfaceMode();
            if (isAuthoritativeSnapshotDriven()) {
                // Hard invariant: never optimistically mutate surfaceMode when Electron snapshot is authoritative.
                return {
                    accepted: false,
                    delegatedToHost: true,
                    previousMode: previousMode,
                    mode: previousMode,
                    state: getState()
                };
            }
            var normalized = coerceMode(nextMode);
            if (commitOpts.preserveRestorable !== true) {
                if (normalized !== 'minimized') {
                    state.lastRestorableSurfaceMode = normalized;
                } else if (previousMode !== 'minimized') {
                    state.lastRestorableSurfaceMode = previousMode;
                }
            }
            if (normalized === 'minimized' && commitOpts.owner === 'game') {
                var gameRoundKey = normalizeRoundKey(commitOpts.roundKey);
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
                    previousMode: previousMode,
                    mode: normalized
                });
            }
            return {
                accepted: true,
                changed: normalized !== previousMode,
                previousMode: previousMode,
                mode: normalized,
                state: getState()
            };
        }

        function applyInitialSurfaceMode(initialMode) {
            var coercedRestorable = coerceRestorable(initialMode);
            if (isAuthoritativeSnapshotDriven()) {
                // Once an authoritative snapshot has arrived, never overwrite locally.
                if (state.lastSnapshotSeq >= 0) {
                    return {
                        applied: false,
                        delegatedToHost: true,
                        mode: getSurfaceMode(),
                        lastRestorableSurfaceMode: getLastRestorableSurfaceMode()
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
                    lastRestorableSurfaceMode: coercedRestorable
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
                    lastRestorableSurfaceMode: coercedRestorable
                };
            }
            return commitLocalSurfaceMode(coercedRestorable, {
                source: 'initial-surface-mode',
                preserveRestorable: true
            });
        }

        function applyViewPropsSurfaceMode(nextMode, options) {
            var viewOpts = options && typeof options === 'object' ? options : {};
            var normalized = coerceMode(nextMode);
            var previousMode = getSurfaceMode();
            if (isAuthoritativeSnapshotDriven()) {
                // Hard invariant: do not overwrite restorable or active surfaceMode locally under snapshot authority.
                return {
                    delegatedToHost: true,
                    surfaceModeChanged: false,
                    previousMode: previousMode,
                    mode: previousMode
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
                var prevRestorable = state.lastRestorableSurfaceMode;
                state.lastRestorableSurfaceMode = normalized;
                return {
                    surfaceModeChanged: false,
                    preservedMinimized: true,
                    restorableModeChanged: prevRestorable !== normalized,
                    restorableMode: normalized,
                    previousMode: previousMode,
                    mode: 'minimized'
                };
            }
            if (normalized !== 'minimized') {
                state.lastRestorableSurfaceMode = normalized;
            } else if (previousMode !== 'minimized') {
                state.lastRestorableSurfaceMode = previousMode;
            }
            var changed = normalized !== previousMode;
            state.surfaceMode = normalized;
            state.basePresentation = normalized === 'minimized' ? 'minimized' : 'expanded';
            state.compactPresentation = normalized === 'minimized' ? 'minimized-self-ball' : 'expanded';
            if (changed) {
                notify({
                    kind: 'view-props-surface-mode',
                    previousMode: previousMode,
                    mode: normalized
                });
            }
            return {
                surfaceModeChanged: changed,
                previousMode: previousMode,
                mode: normalized
            };
        }

        function requestSurfaceMode(nextMode, options) {
            var reqOpts = options && typeof options === 'object' ? options : {};
            var target = coerceMode(nextMode);
            var previousMode = getSurfaceMode();

            if (isAuthoritativeSnapshotDriven()) {
                var command = {
                    protocolVersion: 1,
                    clientSeq: nextClientSeq(),
                    rendererSession: state.rendererSession,
                    kind: 'request-surface-mode',
                    mode: target,
                    source: mapCommandSource(reqOpts.source)
                };
                if (reqOpts.anchorRect) {
                    command.anchorRect = Object.assign({}, reqOpts.anchorRect);
                }
                var commandPromise = dispatchAuthoritativeCommand(command);
                return {
                    accepted: false,
                    delegatedToHost: true,
                    previousMode: previousMode,
                    mode: previousMode,
                    requestedMode: target,
                    command: command,
                    promise: commandPromise
                };
            }

            if (target === 'minimized' && previousMode !== 'minimized') {
                if (!canOwnerCollapse(reqOpts.owner, reqOpts)) {
                    return {
                        accepted: false,
                        blocked: true,
                        reason: 'lease-blocked',
                        previousMode: previousMode,
                        mode: previousMode,
                        ownerLease: clonePlainObject(state.ownerLease)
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

            var changed = target !== previousMode;
            state.surfaceMode = target;
            state.compactPresentation = target === 'minimized' ? 'minimized-self-ball' : 'expanded';
            if (changed) {
                notify({
                    kind: 'request-surface-mode',
                    source: reqOpts.source || 'request',
                    owner: reqOpts.owner || null,
                    previousMode: previousMode,
                    mode: target
                });
            }
            return {
                accepted: true,
                changed: changed,
                previousMode: previousMode,
                mode: target,
                state: getState()
            };
        }

        function acquireLease(leaseInput) {
            var input = leaseInput && typeof leaseInput === 'object' ? leaseInput : {};
            var owner = String(input.owner || '');
            if (!Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, owner)) {
                return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
            }
            var desiredPresentation = input.desiredPresentation === 'minimized' ? 'minimized' : 'expanded';
            var leaseId = typeof input.leaseId === 'string' && input.leaseId
                ? input.leaseId
                : (owner + ':' + nowFn());
            var normalizedRoundKey = normalizeRoundKey(input.roundKey);

            if (isAuthoritativeSnapshotDriven()) {
                var command = {
                    protocolVersion: 1,
                    clientSeq: nextClientSeq(),
                    rendererSession: state.rendererSession,
                    kind: 'acquire-lease',
                    owner: owner,
                    leaseId: leaseId,
                    desiredPresentation: desiredPresentation
                };
                if (input.desiredCompactState) command.desiredCompactState = input.desiredCompactState;
                if (normalizedRoundKey) command.roundKey = normalizedRoundKey;
                var commandPromise = dispatchAuthoritativeCommand(command);
                return {
                    accepted: false,
                    delegatedToHost: true,
                    ownerLease: clonePlainObject(state.ownerLease),
                    command: command,
                    promise: commandPromise
                };
            }

            if (
                owner === 'game'
                && normalizedRoundKey
                && state.userOverriddenGameRoundKey !== normalizedRoundKey
            ) {
                state.userOverriddenGameRoundKey = null;
            }

            var record = {
                owner: owner,
                leaseId: leaseId,
                priority: LEASE_PRIORITIES[owner],
                desiredPresentation: desiredPresentation,
                desiredCompactState: input.desiredCompactState ? normalizeCompactChatState(input.desiredCompactState) : undefined,
                roundKey: normalizedRoundKey || undefined,
                acquiredAt: nowFn()
            };
            state.leases[owner] = record;
            var derived = recomputeDerivedLeases();
            notify({
                kind: 'lease-acquired',
                owner: owner,
                lease: Object.assign({}, record),
                ownerLease: derived.ownerLease
            });
            return {
                accepted: true,
                lease: Object.assign({}, record),
                ownerLease: derived.ownerLease,
                desiredPresentation: derived.desired,
                effective: !!(derived.ownerLease && derived.ownerLease.owner === owner)
            };
        }

        function releaseLease(owner, options) {
            var relOpts = options && typeof options === 'object' ? options : {};
            var normalizedOwner = String(owner || '');
            if (!Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, normalizedOwner)) {
                return { accepted: false, reason: 'unknown-owner', ownerLease: clonePlainObject(state.ownerLease) };
            }
            var normalizedRoundKey = normalizeRoundKey(relOpts.roundKey);

            if (isAuthoritativeSnapshotDriven()) {
                var command = {
                    protocolVersion: 1,
                    clientSeq: nextClientSeq(),
                    rendererSession: state.rendererSession,
                    kind: 'release-lease',
                    owner: normalizedOwner
                };
                if (relOpts.leaseId) command.leaseId = String(relOpts.leaseId);
                if (normalizedRoundKey) command.roundKey = normalizedRoundKey;
                var commandPromise = dispatchAuthoritativeCommand(command);
                return {
                    accepted: false,
                    delegatedToHost: true,
                    ownerLease: clonePlainObject(state.ownerLease),
                    command: command,
                    promise: commandPromise
                };
            }

            var existing = state.leases[normalizedOwner];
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
            var derived = recomputeDerivedLeases();
            notify({
                kind: 'lease-released',
                owner: normalizedOwner,
                ownerLease: derived.ownerLease
            });
            return {
                accepted: true,
                ownerLease: derived.ownerLease,
                desiredPresentation: derived.desired
            };
        }

        function syncAudioMessageLease(active, phase) {
            if (active === true) {
                return acquireLease({
                    owner: 'audio-message',
                    leaseId: 'audio-message:' + String(phase || 'active'),
                    desiredPresentation: 'expanded'
                });
            }
            return releaseLease('audio-message');
        }

        function hasLease(owner) {
            if (state.leases[owner]) return true;
            return !!(state.ownerLease && state.ownerLease.owner === owner);
        }

        function deriveDesiredPresentation() {
            return deriveDesiredPresentationFromState(state);
        }

        function notifyDeprecatedMinimizedWrite(nextMinimized, previousMode) {
            state.deprecatedMinimizedWriteCount += 1;
            if (typeof opts.onDeprecatedMinimizedWrite === 'function') {
                opts.onDeprecatedMinimizedWrite(nextMinimized, {
                    previousMode: previousMode,
                    count: state.deprecatedMinimizedWriteCount
                });
                return;
            }
            if (!shimWarnedOnce && typeof console !== 'undefined' && typeof console.warn === 'function') {
                shimWarnedOnce = true;
                console.warn(
                    '[ChatShellStateMachine] Direct write to I.minimized is deprecated; route transitions through I.shellStateMachine instead.'
                );
            }
        }

        function applyMinimizedShimWrite(nextMinimized) {
            var shouldMinimize = !!nextMinimized;
            var previousMode = getSurfaceMode();
            notifyDeprecatedMinimizedWrite(shouldMinimize, previousMode);

            if (isAuthoritativeSnapshotDriven()) {
                var target = shouldMinimize ? 'minimized' : getLastRestorableSurfaceMode();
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
                previousMode: previousMode,
                mode: previousMode,
                state: getState()
            };
        }

        function installMinimizedShim(targetI) {
            if (!targetI || typeof targetI !== 'object') return false;
            Object.defineProperty(targetI, 'minimized', {
                configurable: true,
                enumerable: true,
                get: function () {
                    return isMinimized();
                },
                set: function (value) {
                    applyMinimizedShimWrite(value);
                }
            });
            return true;
        }

        function bindHostParts(targetI) {
            if (!targetI || typeof targetI !== 'object') return false;
            installMinimizedShim(targetI);

            var initialRestorable = targetI.lastRestorableChatSurfaceMode;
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
                set: function (value) {
                    setLastRestorableSurfaceMode(value);
                }
            });

            if (targetI.state && typeof targetI.state === 'object') {
                var initialMode = targetI.state.chatSurfaceMode;
                if (SURFACE_MODES.indexOf(initialMode) >= 0 && !isAuthoritativeSnapshotDriven() && state.lastSnapshotSeq < 0) {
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
                    set: function (value) {
                        commitLocalSurfaceMode(value, {
                            source: 'state-chatSurfaceMode-setter',
                            preserveRestorable: true
                        });
                    }
                });

                var initialCompact = targetI.state.compactChatState;
                if (COMPACT_CHAT_STATES.indexOf(initialCompact) >= 0 && state.lastSnapshotSeq < 0) {
                    state.compactChatState = initialCompact;
                }
                Object.defineProperty(targetI.state, 'compactChatState', {
                    configurable: true,
                    enumerable: true,
                    get: function () {
                        return getCompactChatState();
                    },
                    set: function (value) {
                        setCompactChatState(value);
                    }
                });
            }
            return true;
        }

        function subscribe(listener) {
            if (typeof listener !== 'function') return function () {};
            listeners.push(listener);
            return function unsubscribe() {
                var idx = listeners.indexOf(listener);
                if (idx >= 0) listeners.splice(idx, 1);
            };
        }

        function setVisible(nextVisible) {
            if (isAuthoritativeSnapshotDriven()) return state.visible;
            state.visible = nextVisible === true;
            return state.visible;
        }

        function getRendererSession() {
            return state.rendererSession;
        }

        function getLastSnapshot() {
            return clonePlainObject(state.lastSnapshot);
        }

        return {
            LEASE_PRIORITIES: LEASE_PRIORITIES,
            VALID_MINIMIZED_IMPLEMENTATIONS: VALID_MINIMIZED_IMPLEMENTATIONS,
            HARD_VISIBILITY_SUPPRESSIONS: HARD_VISIBILITY_SUPPRESSIONS,
            getState: getState,
            getLastSnapshot: getLastSnapshot,
            getSurfaceMode: getSurfaceMode,
            isMinimized: isMinimized,
            getCompactChatState: getCompactChatState,
            setCompactChatState: setCompactChatState,
            getLastRestorableSurfaceMode: getLastRestorableSurfaceMode,
            setLastRestorableSurfaceMode: setLastRestorableSurfaceMode,
            isAuthoritativeSnapshotDriven: isAuthoritativeSnapshotDriven,
            attachAuthoritativeSnapshotBridge: attachAuthoritativeSnapshotBridge,
            applyAuthoritativeSnapshot: applyAuthoritativeSnapshot,
            applyInitialSurfaceMode: applyInitialSurfaceMode,
            applyViewPropsSurfaceMode: applyViewPropsSurfaceMode,
            commitLocalSurfaceMode: commitLocalSurfaceMode,
            requestSurfaceMode: requestSurfaceMode,
            acquireLease: acquireLease,
            releaseLease: releaseLease,
            syncAudioMessageLease: syncAudioMessageLease,
            hasLease: hasLease,
            canOwnerCollapse: canOwnerCollapse,
            deriveDesiredPresentation: deriveDesiredPresentation,
            dispatchAuthoritativeCommand: dispatchAuthoritativeCommand,
            nextClientSeq: nextClientSeq,
            getRendererSession: getRendererSession,
            setVisible: setVisible,
            installMinimizedShim: installMinimizedShim,
            bindHostParts: bindHostParts,
            subscribe: subscribe
        };
    }

    I.SHELL_LEASE_PRIORITIES = LEASE_PRIORITIES;
    I.createChatShellStateMachine = createChatShellStateMachine;
    I.shellStateMachine = createChatShellStateMachine();
    I.shellStateMachine.installMinimizedShim(I);
    // B3 eager startup hook: attach snapshot listener and hydrate any cached snapshot
    // immediately on load so pre-openWindow pushes are never missed.
    I.shellStateMachine.attachAuthoritativeSnapshotBridge(window);
    I.isSurfaceMinimized = function isSurfaceMinimized() {
        return I.shellStateMachine.isMinimized();
    };
})();
