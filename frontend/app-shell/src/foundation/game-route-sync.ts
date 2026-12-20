/**
 * static/app/game-route-sync.js
 * Unified, authoritative GameRouteSync for Track 1A (A3.2 deadlock fix).
 *
 * Replaces the duplicated `syncGameWindowStateOnInit` inline blocks in
 * `templates/index.html` and `templates/chat.html` (eliminating unbounded 100ms
 * recursion) and moves authoritative Electron game-route reconciliation to the
 * long-lived Pet window (`index.html`, which owns the real WebSocket and survives
 * compact <-> full chat surface switches and compact view destruction).
 *
 * Contract:
 * - Role selection:
 *   - Electron Pet (`window.__NEKO_IS_ELECTRON_PET__ === true`): unique
 *     authoritative uploader of `reconcile-game-state` commands to main process.
 *   - Electron Chat follower under authoritative snapshot protocol
 *     (`supportsSurfaceSnapshot === true`): NEVER uploads `reconcile-game-state`
 *     and never runs duplicate bootstrap `/api/game/route/active` fetches;
 *     consumes authoritative `STATE_SNAPSHOT` instead.
 *   - Legacy Electron Chat (`supportsSurfaceSnapshot !== true`) & Pure Web:
 *     runs bounded event-driven bootstrap `/api/game/route/active` to emit local
 *     `neko-game-window-state-change` when a game route is already active.
 * - Event-driven bootstrap wait (no unbounded 100ms polling): waits on
 *   `neko:config-injected` / `appStateReady` / `neko:app-state-ready` /
 *   `DOMContentLoaded` with a hard 15s timeout ceiling.
 * - Stale-snapshot guard: compares `window.appState.gameRouteStateRevision`
 *   before and after `/api/game/route/active` fetch and drops late responses.
 * - Forced `active: false` reconciliation: on init, reconnect, and `closed`
 *   events, the authoritative Pet uploader ALWAYS sends
 *   `reconcile-game-state({ active: false })` when no route is active so stale
 *   `drawing-guess` suppressions or `game` leases in main process are cleared.
 *
 * Classic global script; loaded in both `templates/index.html` and
 * `templates/chat.html` (registered in `main_routers/pages_router.py`).
 */
import type * as G from './game-route-types';
import type { FoundationWindow } from './window';

declare const window: FoundationWindow;

export function initGameRouteSync(): void {
    var PROTOCOL_VERSION = 1;
    var INIT_WAIT_TIMEOUT_MS = 15000;
    var READY_EVENT_NAMES = [
        'neko:config-injected',
        'appStateReady',
        'neko:app-state-ready',
        'voice-input-socket-open'
    ];

    function normalizeGameType(value: unknown) {
        if (typeof value !== 'string') return '';
        return value.trim().toLowerCase().replace(/[\s-]+/g, '_');
    }

    function normalizeRoundKey(detail: G.RouteKeys) {
        if (!detail || typeof detail !== 'object') return '';
        var raw = detail.routeInstanceId
            || detail.sdk_route_instance_id
            || detail.roundKey
            || detail.sessionId
            || detail.session_id
            || '';
        return String(raw || '').trim().slice(0, 128);
    }

    function createGameRouteSync(config?: G.RouteOptions) {
        var opts = config && typeof config === 'object' ? config : {};
        var targetWindow = opts.window || window;
        var targetDocument = opts.document || (targetWindow && targetWindow.document) || document;
        var fetchFn = typeof opts.fetch === 'function'
            ? opts.fetch
            : function (url: string, init?: RequestInit) { return targetWindow.fetch(url, init); };
        var nowFn = typeof opts.now === 'function' ? opts.now : function () { return Date.now(); };
        var initWaitTimeoutMs = Number.isFinite(Number(opts.initWaitTimeoutMs))
            ? Math.max(0, Number(opts.initWaitTimeoutMs))
            : INIT_WAIT_TIMEOUT_MS;

        var destroyed = false;
        var started = false;
        var waitingForCharacter = false;
        var readyListenersAttached = false;
        var attachedPageConfigPromise: Promise<unknown> | null = null;
        var waitTimeoutId = 0;
        var bootstrapCompleted = false;
        var activeReconcileGeneration = 0;
        var activeReconcileQueryGen = -1;
        var localClientSeq = 0;
        var localRendererSession = String(nowFn()) + '-game-sync-' + Math.random().toString(36).slice(2, 10);

        var lastReconciled: G.LastReconciliation | null = null;
        var lastActiveRouteDetail: G.RouteDetail | null = null;
        var upstreamSendCount = 0;
        var pendingDomBootstrapEvent: G.RouteDetail | null = null;
        var pendingDomBootstrapLan = '';
        var pendingDomBootstrapAfterDispatch: (() => void) | null = null;
        var pendingDomBootstrapSharedQueryGen = -1;
        var pendingDomBootstrapRouteRev = -1;
        var pendingDomEventListenerAttached = false;

        function getDesktopChatSurface() {
            if (typeof opts.getDesktopChatSurface === 'function') {
                return opts.getDesktopChatSurface();
            }
            try {
                if (targetWindow && targetWindow.nekoDesktopHost && targetWindow.nekoDesktopHost.chatSurface) {
                    return targetWindow.nekoDesktopHost.chatSurface;
                }
                if (targetWindow && targetWindow.nekoChatWindow && targetWindow.nekoChatWindow.chatSurface) {
                    return targetWindow.nekoChatWindow.chatSurface;
                }
            } catch (_) {}
            return null;
        }

        function supportsAuthoritativeSurfaceSnapshot() {
            if (typeof opts.supportsSurfaceSnapshot === 'function') {
                return !!opts.supportsSurfaceSnapshot();
            }
            try {
                var proto = targetWindow && targetWindow.nekoChatSurfaceProtocol;
                if (proto && typeof proto.isSnapshotDriven === 'function' && proto.isSnapshotDriven()) {
                    return true;
                }
            } catch (_) {}
            var surface = getDesktopChatSurface();
            if (surface) {
                if (surface.capabilities && typeof surface.capabilities.supportsSurfaceSnapshot === 'boolean') {
                    return surface.capabilities.supportsSurfaceSnapshot === true;
                }
                if (typeof surface.supportsSurfaceSnapshot === 'boolean') {
                    return surface.supportsSurfaceSnapshot === true;
                }
            }
            try {
                if (targetWindow && targetWindow.nekoChatWindow) {
                    if (targetWindow.nekoChatWindow.capabilities && typeof targetWindow.nekoChatWindow.capabilities.supportsSurfaceSnapshot === 'boolean') {
                        return targetWindow.nekoChatWindow.capabilities.supportsSurfaceSnapshot === true;
                    }
                    if (typeof targetWindow.nekoChatWindow.supportsSurfaceSnapshot === 'boolean') {
                        return targetWindow.nekoChatWindow.supportsSurfaceSnapshot === true;
                    }
                }
            } catch (_) {}
            if (surface && typeof surface.getLatestSnapshot === 'function') {
                return true;
            }
            return false;
        }

        function isElectronPetWindow() {
            try {
                if (targetWindow && targetWindow.__NEKO_IS_ELECTRON_PET__ === true) {
                    return true;
                }
                var html = targetDocument && targetDocument.documentElement;
                var body = targetDocument && targetDocument.body;
                if (
                    (html && html.classList && html.classList.contains('neko-pet-mode'))
                    || (body && body.classList && body.classList.contains('neko-pet-mode'))
                ) {
                    return true;
                }
            } catch (_) {}
            return false;
        }

        function isElectronChatFollowerWindow() {
            if (isElectronPetWindow()) return false;
            try {
                var body = targetDocument && targetDocument.body;
                var isChatTemplate = !!(body && body.classList && body.classList.contains('electron-chat-window'));
                if (!isChatTemplate) return false;
                var isElectronRuntime = !!(
                    (body && body.classList && body.classList.contains('neko-electron-runtime'))
                    || (targetWindow && targetWindow.nekoChatWindow)
                    || getDesktopChatSurface()
                );
                return isElectronRuntime;
            } catch (_) {}
            return false;
        }

        function getRole(): 'pet' | 'electron-chat' | 'web' {
            if (isElectronPetWindow()) return 'pet';
            if (isElectronChatFollowerWindow()) return 'electron-chat';
            return 'web';
        }

        /**
         * In Electron multi-window mode, ONLY the long-lived Pet window (`index.html`)
         * is allowed to upload authoritative `reconcile-game-state` commands to main.
         * Compact/full chat followers never duplicate upstream game route commands.
         */
        function isAuthoritativeUploader() {
            var role = getRole();
            return role === 'pet' || role === 'web';
        }

        function shouldRunBootstrapFetch() {
            var role = getRole();
            if (role === 'pet' || role === 'web') return true;
            // Electron chat follower: skip duplicate bootstrap fetch when main-process
            // authoritative snapshots are active; retain bounded bootstrap only for
            // legacy Electron (#661) where no main-process STATE_SNAPSHOT exists.
            return !supportsAuthoritativeSurfaceSnapshot();
        }

        function readCharacterName() {
            var lan = '';
            try {
                if (targetWindow && targetWindow.appState && typeof targetWindow.appState.lanlan_name === 'string') {
                    lan = targetWindow.appState.lanlan_name.trim();
                }
                if (!lan && targetWindow && targetWindow.lanlan_config && typeof targetWindow.lanlan_config.lanlan_name === 'string') {
                    lan = targetWindow.lanlan_config.lanlan_name.trim();
                }
            } catch (_) {}
            return lan;
        }

        function readGameRouteStateRevision() {
            try {
                if (targetWindow && targetWindow.appState) {
                    return Number(targetWindow.appState.gameRouteStateRevision) || 0;
                }
            } catch (_) {}
            return -1;
        }

        function readSharedQueryGeneration() {
            try {
                if (targetWindow && targetWindow.appState) {
                    var gen = Number(targetWindow.appState.gameRouteQueryGeneration);
                    return Number.isFinite(gen) ? (gen >>> 0) : 0;
                }
            } catch (_) {}
            return -1;
        }

        function advanceSharedQueryGeneration() {
            try {
                if (targetWindow && targetWindow.appState) {
                    var next = ((readSharedQueryGeneration() >>> 0) + 1) >>> 0;
                    targetWindow.appState.gameRouteQueryGeneration = next;
                    return next;
                }
            } catch (_) {}
            return -1;
        }

        function readAppliedQueryGeneration() {
            try {
                if (targetWindow && targetWindow.appState) {
                    var gen = Number(targetWindow.appState.gameRouteAppliedQueryGeneration);
                    return Number.isFinite(gen) ? (gen >>> 0) : 0;
                }
            } catch (_) {}
            return -1;
        }

        function markAppliedQueryGeneration(gen: number) {
            try {
                if (targetWindow && targetWindow.appState && typeof gen === 'number' && gen >= 0) {
                    var next = gen >>> 0;
                    var cur = readAppliedQueryGeneration();
                    if (cur < 0 || next > cur) {
                        targetWindow.appState.gameRouteAppliedQueryGeneration = next;
                    }
                }
            } catch (_) {}
        }

        function isSharedQuerySuperseded(generationAtRequest: number) {
            var appliedSharedGen = readAppliedQueryGeneration();
            if (generationAtRequest >= 0) {
                return appliedSharedGen >= generationAtRequest;
            }
            return appliedSharedGen > 0;
        }

        function readSharedQueryGenerationCharacterName() {
            try {
                if (
                    targetWindow
                    && targetWindow.appState
                    && typeof targetWindow.appState.gameRouteQueryGenerationCharacterName === 'string'
                ) {
                    return targetWindow.appState.gameRouteQueryGenerationCharacterName.trim();
                }
            } catch (_) {}
            return '';
        }

        function setSharedQueryGenerationCharacterName(lan: string) {
            try {
                if (targetWindow && targetWindow.appState) {
                    targetWindow.appState.gameRouteQueryGenerationCharacterName = typeof lan === 'string' ? lan.trim() : '';
                }
            } catch (_) {}
        }

        function hasNewerSharedQueryStarted(generationAtRequest: number) {
            var currentSharedGen = readSharedQueryGeneration();
            if (generationAtRequest >= 0) {
                return currentSharedGen > generationAtRequest;
            }
            return currentSharedGen > 0;
        }

        function hasNewerSharedQueryStartedForLan(generationAtRequest: number, targetLan: string) {
            var normalizedTarget = typeof targetLan === 'string' ? targetLan.trim() : '';
            if (!normalizedTarget) return false;
            if (!hasNewerSharedQueryStarted(generationAtRequest)) return false;
            return readSharedQueryGenerationCharacterName() === normalizedTarget;
        }

        function repairAppStateFromSnapshot(data: G.RouteSnapshot, lan: string, queryGenAtRequest: number) {
            try {
                if (
                    targetWindow
                    && typeof targetWindow.nekoRepairGameRouteAppStateFromSnapshot === 'function'
                ) {
                    targetWindow.nekoRepairGameRouteAppStateFromSnapshot(data, lan, {
                        skipRevisionAdvance: hasNewerSharedQueryStarted(queryGenAtRequest)
                    });
                }
            } catch (_) {}
        }

        function fireLocalGameWindowStateEvent(detail: G.RouteDetail) {
            try {
                if (
                    targetWindow
                    && typeof targetWindow.dispatchEvent === 'function'
                    && typeof targetWindow.CustomEvent === 'function'
                ) {
                    targetWindow.dispatchEvent(new targetWindow.CustomEvent('neko-game-window-state-change', {
                        detail: detail
                    }));
                }
            } catch (_) {}
        }

        function clearPendingDomBootstrapEvent() {
            pendingDomBootstrapEvent = null;
            pendingDomBootstrapLan = '';
            pendingDomBootstrapAfterDispatch = null;
            pendingDomBootstrapSharedQueryGen = -1;
            pendingDomBootstrapRouteRev = -1;
            if (
                pendingDomEventListenerAttached
                && targetDocument
                && typeof targetDocument.removeEventListener === 'function'
            ) {
                targetDocument.removeEventListener('DOMContentLoaded', flushPendingDomBootstrapEvent);
            }
            pendingDomEventListenerAttached = false;
        }

        function flushPendingDomBootstrapEvent() {
            var queued = pendingDomBootstrapEvent;
            var queuedLan = pendingDomBootstrapLan;
            var afterDispatch = pendingDomBootstrapAfterDispatch;
            var queuedSharedGen = pendingDomBootstrapSharedQueryGen;
            var queuedRouteRev = pendingDomBootstrapRouteRev;
            clearPendingDomBootstrapEvent();
            if (destroyed || !queued) return;
            var currentLan = readCharacterName();
            if (queuedLan && currentLan && currentLan !== queuedLan) {
                lastActiveRouteDetail = null;
                return;
            }
            // Only drop a queued DOMContentLoaded local delivery if a NEWER
            // result actually applied (appliedSharedGen > queuedSharedGen) or
            // a live WS/close revision advanced. Never drop just because a
            // newer query started — and `repairAppStateFromSnapshot` already
            // skips advancing gameRouteStateRevision when a newer query is in
            // flight so both `opened` and `closed` flush safely without
            // disturbing an in-flight newer query.
            var appliedSharedGen = readAppliedQueryGeneration();
            if (
                (queuedSharedGen >= 0 && appliedSharedGen > queuedSharedGen)
                || (queuedRouteRev >= 0 && readGameRouteStateRevision() !== queuedRouteRev)
            ) {
                lastActiveRouteDetail = null;
                return;
            }
            fireLocalGameWindowStateEvent(queued);
            if (typeof afterDispatch === 'function') {
                afterDispatch();
            }
        }

        /**
         * Dispatches a local `neko-game-window-state-change` event to same-page
         * consumers (avatar visibility, voice-control bridge, context prompt,
         * chat lease bridge). While the HTML document is still parsing
         * (`readyState === 'loading'`), defer local event delivery until
         * `DOMContentLoaded` so scripts loaded after `game-route-sync.js` have
         * registered their listeners. Pet upstream `reconcile-game-state` is
         * never delayed by this helper.
         */
        function dispatchLocalRouteEvent(
            detail: G.RouteDetail,
            requestLan: string,
            afterDispatch: () => void,
            sharedQueryGenAtRequest: number,
            routeRevisionAtRequest: number
        ) {
            if (destroyed || !detail) return;
            if (
                targetDocument
                && targetDocument.readyState === 'loading'
                && typeof targetDocument.addEventListener === 'function'
            ) {
                pendingDomBootstrapEvent = detail;
                pendingDomBootstrapLan = String(requestLan || '');
                pendingDomBootstrapAfterDispatch = typeof afterDispatch === 'function' ? afterDispatch : null;
                pendingDomBootstrapSharedQueryGen = typeof sharedQueryGenAtRequest === 'number'
                    ? sharedQueryGenAtRequest
                    : -1;
                pendingDomBootstrapRouteRev = typeof routeRevisionAtRequest === 'number'
                    ? routeRevisionAtRequest
                    : -1;
                if (!pendingDomEventListenerAttached) {
                    pendingDomEventListenerAttached = true;
                    targetDocument.addEventListener('DOMContentLoaded', flushPendingDomBootstrapEvent);
                }
                return;
            }
            clearPendingDomBootstrapEvent();
            fireLocalGameWindowStateEvent(detail);
            if (typeof afterDispatch === 'function') {
                afterDispatch();
            }
        }

        function dispatchReconcileGameState(routePayload: G.ReconcileInput): Promise<G.ReconcileReply> {
            if (!isAuthoritativeUploader()) {
                return Promise.resolve({ accepted: false, skipped: true, reason: 'follower-window' });
            }
            var active = !!(routePayload && routePayload.active === true);
            var gameType = active ? normalizeGameType(routePayload.gameType || '') : '';
            var roundKey = active ? normalizeRoundKey(routePayload) : '';

            lastReconciled = {
                active: active,
                gameType: gameType,
                roundKey: roundKey,
                at: nowFn()
            };

            var command: G.ReconcileCommand = {
                protocolVersion: PROTOCOL_VERSION,
                kind: 'reconcile-game-state',
                active: active
            };
            if (active && gameType) command.gameType = gameType;
            if (active && roundKey) command.roundKey = roundKey;

            // Route through shared surface protocol when available so Pet shares one
            // monotonic (rendererSession, clientSeq) stream per webContents.
            try {
                var proto = targetWindow && targetWindow.nekoChatSurfaceProtocol;
                if (
                    proto
                    && typeof proto.dispatchCommand === 'function'
                    && typeof proto.getDesktopChatSurface === 'function'
                    && proto.getDesktopChatSurface()
                ) {
                    upstreamSendCount += 1;
                    return Promise.resolve(proto.dispatchCommand(command));
                }
            } catch (_) {}

            var surface = getDesktopChatSurface();
            if (!surface || typeof surface.dispatchCommand !== 'function') {
                return Promise.resolve({ accepted: false, skipped: true, reason: 'no-desktop-surface' });
            }

            localClientSeq += 1;
            command.clientSeq = localClientSeq;
            command.rendererSession = localRendererSession;
            upstreamSendCount += 1;
            try {
                return Promise.resolve(surface.dispatchCommand(command)).catch(function (error: unknown) {
                    return { accepted: false, error: error };
                });
            } catch (error) {
                return Promise.resolve({ accepted: false, error: error });
            }
        }

        function handleGameWindowStateChange(event: Event & { detail?: G.RouteDetail }) {
            if (destroyed) return;
            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : null;
            if (!detail) return;
            if (detail.__fromGameRouteSyncBootstrap === true) return;
            if (detail.action !== 'opened' && detail.action !== 'closed') return;

            // A live WS route-state event ALWAYS supersedes any in-flight
            // bootstrap `/api/game/route/active` fetch and queued DOMContentLoaded
            // replay. An HTTP WS-reconnect snapshot (`__fromWsReconnectQueryGen`)
            // supersedes an in-flight fetch only when its request generation is
            // at least as new — so an older WS reconnect reply arriving first
            // cannot cancel a newer in-flight GameRouteSync fetch.
            var wsQueryGen = typeof detail.__fromWsReconnectQueryGen === 'number'
                ? detail.__fromWsReconnectQueryGen
                : -1;
            if (wsQueryGen < 0 || wsQueryGen >= activeReconcileQueryGen) {
                activeReconcileGeneration = (activeReconcileGeneration + 1) >>> 0;
            }
            if (wsQueryGen < 0 || wsQueryGen > pendingDomBootstrapSharedQueryGen) {
                clearPendingDomBootstrapEvent();
            }

            if (detail.action === 'opened') {
                lastActiveRouteDetail = Object.assign({}, detail, { action: 'opened' });
            } else {
                lastActiveRouteDetail = null;
            }

            if (!isAuthoritativeUploader()) return;

            if (detail.action === 'opened') {
                dispatchReconcileGameState({
                    active: true,
                    gameType: detail.gameType || '',
                    routeInstanceId: detail.routeInstanceId || '',
                    sessionId: detail.sessionId || ''
                });
            } else {
                dispatchReconcileGameState({ active: false });
            }
        }

        function clearCharacterWaitTimer() {
            waitingForCharacter = false;
            if (waitTimeoutId) {
                try { targetWindow.clearTimeout(waitTimeoutId); } catch (_) {}
                waitTimeoutId = 0;
            }
        }

        function cleanupCharacterWaiters() {
            clearCharacterWaitTimer();
            if (!readyListenersAttached) return;
            readyListenersAttached = false;
            if (targetWindow && typeof targetWindow.removeEventListener === 'function') {
                for (var i = 0; i < READY_EVENT_NAMES.length; i += 1) {
                    targetWindow.removeEventListener(READY_EVENT_NAMES[i], onCharacterMaybeReady);
                }
            }
            if (targetDocument && typeof targetDocument.removeEventListener === 'function') {
                targetDocument.removeEventListener('DOMContentLoaded', onCharacterMaybeReady);
            }
        }

        function reconcileNow(reason: string): Promise<G.ReconciledRoute | { skipped: true; reason: string } | null> {
            if (destroyed) return Promise.resolve(null);
            if (!shouldRunBootstrapFetch()) {
                return Promise.resolve({ skipped: true, reason: 'authoritative-snapshot-follower' });
            }
            var lan = readCharacterName();
            if (!lan) {
                return Promise.resolve(null);
            }
            if (typeof fetchFn !== 'function') {
                return Promise.resolve(null);
            }

            activeReconcileGeneration = (activeReconcileGeneration + 1) >>> 0;
            var generationAtRequest = activeReconcileGeneration;
            var sharedQueryGenerationAtRequest = advanceSharedQueryGeneration();
            setSharedQueryGenerationCharacterName(lan);
            activeReconcileQueryGen = sharedQueryGenerationAtRequest;
            var routeRevisionAtBootstrap = readGameRouteStateRevision();

            return Promise.resolve<Response>(
                fetchFn('/api/game/route/active?lanlan_name=' + encodeURIComponent(lan))
            )
                .then(function (resp): Promise<G.RouteSnapshot> | null {
                    return resp && resp.ok ? resp.json() : null;
                })
                .then<G.ReconciledRoute | null>(function (data) {
                    if (destroyed || generationAtRequest !== activeReconcileGeneration) {
                        return null;
                    }
                    var currentLan = readCharacterName();
                    if (currentLan !== lan) {
                        if (currentLan && !hasNewerSharedQueryStartedForLan(sharedQueryGenerationAtRequest, currentLan)) {
                            reconcileNow('character-switch');
                        }
                        return null;
                    }
                    if (!data || typeof data !== 'object') {
                        return null;
                    }
                    if (
                        routeRevisionAtBootstrap >= 0
                        && readGameRouteStateRevision() !== routeRevisionAtBootstrap
                    ) {
                        if (typeof console !== 'undefined' && typeof console.log === 'function') {
                            console.log('[GameWindow] 忽略晚到的启动路由快照');
                        }
                        return null;
                    }
                    if (isSharedQuerySuperseded(sharedQueryGenerationAtRequest)) {
                        return null;
                    }
                    return applyReconciledPayload(
                        data,
                        lan,
                        sharedQueryGenerationAtRequest,
                        routeRevisionAtBootstrap,
                        reason
                    );
                })
                .catch(function () {
                    // Silent failure: bootstrap network errors must never break ordinary UI.
                    return null;
                });
        }

        function applyReconciledPayload(
            data: G.RouteSnapshot,
            lan: string,
            sharedQueryGenerationAtRequest: number,
            routeRevisionAtBootstrap: number,
            reason: string
        ) {
            markAppliedQueryGeneration(sharedQueryGenerationAtRequest);
            if (data && data.active) {
                var detail: G.RouteDetail = {
                    action: 'opened',
                    lanlanName: data.lanlan_name || lan,
                    gameType: data.game_type || '',
                    sessionId: data.session_id || '',
                    routeInstanceId: data.sdk_route_instance_id || '',
                    __fromGameRouteSyncBootstrap: true
                };
                lastActiveRouteDetail = Object.assign({}, detail);
                dispatchLocalRouteEvent(
                    detail,
                    lan,
                    function () { repairAppStateFromSnapshot(data, lan, sharedQueryGenerationAtRequest); },
                    sharedQueryGenerationAtRequest,
                    routeRevisionAtBootstrap
                );
                if (isAuthoritativeUploader()) {
                    return dispatchReconcileGameState({
                        active: true,
                        gameType: detail.gameType,
                        routeInstanceId: detail.routeInstanceId,
                        sessionId: detail.sessionId
                    }).then(function (reply) {
                        return { active: true, detail: detail, reply: reply, reason: reason || 'reconcile' };
                    });
                }
                return { active: true, detail: detail, reason: reason || 'reconcile' };
            }

            var prevDetail = lastActiveRouteDetail;
            var hadActiveRoute = !!(
                (prevDetail && prevDetail.action === 'opened')
                || (targetWindow && targetWindow.appState && targetWindow.appState.gameRouteActive)
            );
            lastActiveRouteDetail = null;
            if (hadActiveRoute) {
                dispatchLocalRouteEvent(
                    {
                        action: 'closed',
                        lanlanName: lan,
                        gameType: (prevDetail && prevDetail.gameType)
                            || (targetWindow && targetWindow.appState && targetWindow.appState.gameRouteGameType)
                            || '',
                        sessionId: (prevDetail && prevDetail.sessionId)
                            || (targetWindow && targetWindow.appState && targetWindow.appState.gameRouteSessionId)
                            || '',
                        routeInstanceId: (prevDetail && prevDetail.routeInstanceId)
                            || (targetWindow && targetWindow.appState && targetWindow.appState.gameRouteInstanceId)
                            || '',
                        __fromGameRouteSyncBootstrap: true
                    },
                    lan,
                    function () { repairAppStateFromSnapshot(data, lan, sharedQueryGenerationAtRequest); },
                    sharedQueryGenerationAtRequest,
                    routeRevisionAtBootstrap
                );
            } else {
                repairAppStateFromSnapshot(data, lan, sharedQueryGenerationAtRequest);
            }
            // A3.2 forced reconciliation: when backend reports inactive/empty on init
            // or reconnect, Pet MUST still send `reconcile-game-state({ active: false })`
            // so any stale `drawing-guess` suppression or `game` lease in main process
            // is deterministically cleared.
            if (isAuthoritativeUploader()) {
                return dispatchReconcileGameState({ active: false }).then(function (reply) {
                    return { active: false, reply: reply, reason: reason || 'reconcile' };
                });
            }
            return { active: false, reason: reason || 'reconcile' };
        }

        function attachPageConfigReady() {
            if (destroyed || bootstrapCompleted) return;
            try {
                var readyPromise = targetWindow && targetWindow.pageConfigReady;
                if (
                    readyPromise
                    && typeof readyPromise.then === 'function'
                    && readyPromise !== attachedPageConfigPromise
                ) {
                    attachedPageConfigPromise = readyPromise;
                    readyPromise.then(onCharacterMaybeReady, onCharacterMaybeReady);
                }
            } catch (_) {}
        }

        function onCharacterMaybeReady() {
            if (destroyed || bootstrapCompleted) return;
            if (!readCharacterName()) {
                attachPageConfigReady();
                return;
            }
            bootstrapCompleted = true;
            cleanupCharacterWaiters();
            reconcileNow('init');
        }

        function handleExplicitReconcileRequest(event: Event & { detail?: { reason?: string } }) {
            if (destroyed) return;
            var reason = event && event.detail && event.detail.reason ? String(event.detail.reason) : 'request';
            reconcileNow(reason);
        }

        function start() {
            if (started || destroyed) return false;
            started = true;

            if (targetWindow && typeof targetWindow.addEventListener === 'function') {
                targetWindow.addEventListener('neko-game-window-state-change', handleGameWindowStateChange);
                targetWindow.addEventListener('neko:game-route-reconcile-request', handleExplicitReconcileRequest);
            }

            if (!shouldRunBootstrapFetch()) {
                bootstrapCompleted = true;
                return true;
            }

            if (readCharacterName()) {
                bootstrapCompleted = true;
                reconcileNow('init');
                return true;
            }

            // Event-driven wait with hard 15s timer ceiling (eliminates unbounded 100ms recursion).
            waitingForCharacter = true;
            readyListenersAttached = true;
            if (targetWindow && typeof targetWindow.addEventListener === 'function') {
                for (var i = 0; i < READY_EVENT_NAMES.length; i += 1) {
                    targetWindow.addEventListener(READY_EVENT_NAMES[i], onCharacterMaybeReady);
                }
            }
            if (
                targetDocument
                && targetDocument.readyState === 'loading'
                && typeof targetDocument.addEventListener === 'function'
            ) {
                targetDocument.addEventListener('DOMContentLoaded', onCharacterMaybeReady);
            }
            attachPageConfigReady();
            if (targetWindow && typeof targetWindow.setTimeout === 'function') {
                waitTimeoutId = targetWindow.setTimeout(function () {
                    waitTimeoutId = 0;
                    clearCharacterWaitTimer();
                    if (destroyed || bootstrapCompleted) {
                        cleanupCharacterWaiters();
                        return;
                    }
                    var lanAtDeadline = readCharacterName();
                    if (lanAtDeadline) {
                        bootstrapCompleted = true;
                        cleanupCharacterWaiters();
                        reconcileNow('init-timeout-fallback');
                        return;
                    }
                    // If character name is still unavailable past 15s, keep zero timers
                    // running and retain passive ready event listeners + pageConfigReady
                    // subscription so late config loading (e.g. `/` loadPageConfig) still
                    // performs one-shot startup reconciliation.
                    attachPageConfigReady();
                }, initWaitTimeoutMs);
            }
            return true;
        }

        function destroy() {
            if (destroyed) return;
            destroyed = true;
            cleanupCharacterWaiters();
            clearPendingDomBootstrapEvent();
            if (targetWindow && typeof targetWindow.removeEventListener === 'function') {
                targetWindow.removeEventListener('neko-game-window-state-change', handleGameWindowStateChange);
                targetWindow.removeEventListener('neko:game-route-reconcile-request', handleExplicitReconcileRequest);
            }
        }

        return {
            INIT_WAIT_TIMEOUT_MS: INIT_WAIT_TIMEOUT_MS,
            start: start,
            destroy: destroy,
            reconcileNow: reconcileNow,
            dispatchReconcileGameState: dispatchReconcileGameState,
            getRole: getRole,
            isAuthoritativeUploader: isAuthoritativeUploader,
            shouldRunBootstrapFetch: shouldRunBootstrapFetch,
            getActiveRouteDetail: function () {
                if (pendingDomBootstrapEvent) return null;
                return lastActiveRouteDetail ? Object.assign({}, lastActiveRouteDetail) : null;
            },
            getState: function () {
                return {
                    role: getRole(),
                    authoritativeUploader: isAuthoritativeUploader(),
                    started: started,
                    destroyed: destroyed,
                    waitingForCharacter: waitingForCharacter,
                    bootstrapCompleted: bootstrapCompleted,
                    upstreamSendCount: upstreamSendCount,
                    lastReconciled: lastReconciled ? Object.assign({}, lastReconciled) : null
                };
            }
        };
    }

    window.createNekoGameRouteSync = createGameRouteSync;
    window.nekoGameRouteSync = createGameRouteSync();
    window.nekoGameRouteSync.start();
}
