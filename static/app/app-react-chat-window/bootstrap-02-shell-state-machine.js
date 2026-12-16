/**
 * app-react-chat-window/bootstrap-02-shell-state-machine.js
 * Single authoritative renderer shell state machine for surfaceMode
 * ('full' | 'compact' | 'minimized'), restorable mode, and priority leases.
 *
 * Contract:
 * - Merges legacy `I.minimized` and `I.state.chatSurfaceMode` into one state
 *   source so the two can never split or drift apart.
 * - Exposes `Object.defineProperty(I, 'minimized', { get, set })` transition
 *   shim (reads `surfaceMode === 'minimized'`, routes writes through the state
 *   machine with a dev warning) while keeping `window.reactChatWindowHost.getState().minimized`
 *   intact as a read-only public contract.
 * - When Electron authoritative snapshots are enabled (`supportsSurfaceSnapshot`),
 *   forbids local optimistic writes to host-authoritative fields and converges
 *   strictly through `applyAuthoritativeSnapshot(snapshot)` (monotonic `seq`).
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

    function defaultSupportsAuthoritativeSurfaceSnapshot() {
        try {
            var host = window.nekoDesktopHost;
            if (host && host.chatSurface && typeof host.chatSurface.getLatestSnapshot === 'function') {
                return true;
            }
            if (window.nekoChatWindow && window.nekoChatWindow.supportsSurfaceSnapshot === true) {
                return true;
            }
        } catch (_) {}
        return false;
    }

    function defaultDispatchDesktopCommand(command) {
        try {
            var host = window.nekoDesktopHost;
            if (host && host.chatSurface && typeof host.chatSurface.dispatchCommand === 'function') {
                return Promise.resolve(host.chatSurface.dispatchCommand(command));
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
        if (snapshot && SURFACE_MODES.indexOf(snapshot.effectiveSurfaceMode) >= 0) {
            return coerceMode(snapshot.effectiveSurfaceMode);
        }
        if (
            snapshot
            && (
                snapshot.compactPresentation === 'minimized-self-ball'
                || snapshot.compactPresentation === 'minimized-external-ball'
            )
        ) {
            return 'minimized';
        }
        return coerceMode(snapshot ? snapshot.surfaceMode : 'compact');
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
        var shimWarnedOnce = false;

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
            lastSnapshot: null,
            initialMinimized: false,
            hostKind: 'standalone',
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

        function notify(change) {
            if (!listeners.length) return;
            var snapshot = getState();
            var payload = Object.assign({ state: snapshot }, change || {});
            var copy = listeners.slice();
            for (var i = 0; i < copy.length; i += 1) {
                try {
                    copy[i](payload);
                } catch (error) {
                    if (typeof console !== 'undefined' && typeof console.error === 'function') {
                        console.error('[ChatShellStateMachine] subscriber failed:', error);
                    }
                }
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

        function getLastRestorableSurfaceMode() {
            return coerceRestorable(state.lastRestorableSurfaceMode);
        }

        function setLastRestorableSurfaceMode(mode) {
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
                compactChatState: state.compactChatState,
                visible: state.visible,
                renderActive: state.renderActive,
                suppressions: state.suppressions.slice(),
                ownerLease: clonePlainObject(state.ownerLease),
                leases: cloneLeasesMap(state.leases),
                activeGameRoute: clonePlainObject(state.activeGameRoute),
                userOverriddenGameRoundKey: state.userOverriddenGameRoundKey,
                authoritativeSnapshotActive: isAuthoritativeSnapshotDriven(),
                lastSnapshotSeq: state.lastSnapshotSeq,
                initialMinimized: state.initialMinimized,
                hostKind: state.hostKind,
                minimizedImplementation: state.minimizedImplementation,
                hostDragActive: state.hostDragActive,
                deprecatedMinimizedWriteCount: state.deprecatedMinimizedWriteCount
            };
        }

        function applyAuthoritativeSnapshot(snapshot) {
            if (!snapshot || typeof snapshot !== 'object') {
                return { applied: false, reason: 'invalid-snapshot', state: getState() };
            }
            var seq = Number(snapshot.seq);
            if (!Number.isFinite(seq) || seq <= state.lastSnapshotSeq) {
                return { applied: false, reason: 'stale-seq', state: getState() };
            }

            var previousMode = getSurfaceMode();
            state.lastSnapshotSeq = seq;
            state.lastSnapshot = Object.assign({}, snapshot);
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
            state.activeGameRoute = clonePlainObject(snapshot.activeGameRoute);
            state.initialMinimized = snapshot.initialMinimized === true;
            state.hostDragActive = snapshot.hostDragActive === true;

            if (typeof snapshot.hostKind === 'string' && snapshot.hostKind) {
                state.hostKind = snapshot.hostKind;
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
                seq: seq,
                snapshot: state.lastSnapshot
            });
            return {
                applied: true,
                previousMode: previousMode,
                mode: nextMode,
                seq: seq,
                state: getState()
            };
        }

        function canOwnerCollapse(owner, options) {
            var collapseOpts = options && typeof options === 'object' ? options : {};
            if (collapseOpts.fromCompactMinimizeButton === true || collapseOpts.force === true) {
                return true;
            }
            if (state.leases['audio-message'] || isAudioMessageActiveNow()) {
                return false;
            }
            var hasOwner = typeof owner === 'string' && Object.prototype.hasOwnProperty.call(LEASE_PRIORITIES, owner);
            if (!hasOwner) {
                return true;
            }
            if (
                owner === 'game'
                && collapseOpts.roundKey
                && collapseOpts.roundKey === state.userOverriddenGameRoundKey
            ) {
                return false;
            }
            var requesterPriority = LEASE_PRIORITIES[owner];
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
            state.lastRestorableSurfaceMode = coercedRestorable;
            if (isAuthoritativeSnapshotDriven()) {
                return {
                    applied: false,
                    delegatedToHost: true,
                    mode: getSurfaceMode(),
                    lastRestorableSurfaceMode: coercedRestorable
                };
            }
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
                if (normalized !== 'minimized') {
                    state.lastRestorableSurfaceMode = normalized;
                }
                return {
                    delegatedToHost: true,
                    surfaceModeChanged: false,
                    previousMode: previousMode,
                    mode: previousMode
                };
            }
            // Same-window ball: external viewProps updates (e.g. theater performing ticks) remember
            // the target restorable surface without breaking minimized ball state.
            if (previousMode === 'minimized' && normalized !== 'minimized' && viewOpts.isSameWindowHost === true) {
                state.lastRestorableSurfaceMode = normalized;
                return {
                    surfaceModeChanged: false,
                    preservedMinimized: true,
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
                if (
                    reqOpts.userAction !== false
                    && state.leases.game
                    && state.leases.game.roundKey
                ) {
                    state.userOverriddenGameRoundKey = state.leases.game.roundKey;
                    recomputeDerivedLeases();
                }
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
                if (input.roundKey) command.roundKey = String(input.roundKey);
                var commandPromise = dispatchAuthoritativeCommand(command);
                return {
                    accepted: false,
                    delegatedToHost: true,
                    ownerLease: clonePlainObject(state.ownerLease),
                    command: command,
                    promise: commandPromise
                };
            }

            if (owner === 'game' && input.roundKey && state.leases.game && state.leases.game.roundKey !== String(input.roundKey)) {
                state.userOverriddenGameRoundKey = null;
            }

            var record = {
                owner: owner,
                leaseId: leaseId,
                priority: LEASE_PRIORITIES[owner],
                desiredPresentation: desiredPresentation,
                desiredCompactState: input.desiredCompactState ? normalizeCompactChatState(input.desiredCompactState) : undefined,
                roundKey: input.roundKey ? String(input.roundKey) : undefined,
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

            if (isAuthoritativeSnapshotDriven()) {
                var command = {
                    protocolVersion: 1,
                    clientSeq: nextClientSeq(),
                    rendererSession: state.rendererSession,
                    kind: 'release-lease',
                    owner: normalizedOwner
                };
                if (relOpts.leaseId) command.leaseId = String(relOpts.leaseId);
                if (relOpts.roundKey) command.roundKey = String(relOpts.roundKey);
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
                if (relOpts.roundKey && existing.roundKey && existing.roundKey !== String(relOpts.roundKey)) {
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
            return !!state.leases[owner];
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
            if (initialRestorable === 'full' || initialRestorable === 'compact') {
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

        return {
            LEASE_PRIORITIES: LEASE_PRIORITIES,
            VALID_MINIMIZED_IMPLEMENTATIONS: VALID_MINIMIZED_IMPLEMENTATIONS,
            HARD_VISIBILITY_SUPPRESSIONS: HARD_VISIBILITY_SUPPRESSIONS,
            getState: getState,
            getSurfaceMode: getSurfaceMode,
            isMinimized: isMinimized,
            getLastRestorableSurfaceMode: getLastRestorableSurfaceMode,
            setLastRestorableSurfaceMode: setLastRestorableSurfaceMode,
            isAuthoritativeSnapshotDriven: isAuthoritativeSnapshotDriven,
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
    I.isSurfaceMinimized = function isSurfaceMinimized() {
        return I.shellStateMachine.isMinimized();
    };
})();
