import type { Payload, WebSocketEnvironment } from './types';

export function createGameRouteGuard(
    env: WebSocketEnvironment,
) {
    const { window, S } = env;

    const GAME_ROUTE_ENDED_IDENTITY_LIMIT = 8;
    const GAME_ROUTE_ENDED_IDENTITY_TTL_MS = 2 * 60 * 1000;

    let _gameRouteReconciliationGeneration = 0;

    function gameRouteStateRevision() {
        var revision = Number(S.gameRouteStateRevision);
        return Number.isFinite(revision) ? (revision >>> 0) : 0;
    }

    function advanceGameRouteStateRevision() {
        S.gameRouteStateRevision = (gameRouteStateRevision() + 1) >>> 0;
        return S.gameRouteStateRevision;
    }

    function readSharedGameRouteQueryGeneration() {
        var gen = Number(S.gameRouteQueryGeneration);
        return Number.isFinite(gen) ? (gen >>> 0) : 0;
    }

    function advanceSharedGameRouteQueryGeneration() {
        S.gameRouteQueryGeneration = (readSharedGameRouteQueryGeneration() + 1) >>> 0;
        return S.gameRouteQueryGeneration;
    }

    function readAppliedGameRouteQueryGeneration() {
        var gen = Number(S.gameRouteAppliedQueryGeneration);
        return Number.isFinite(gen) ? (gen >>> 0) : 0;
    }

    function markAppliedGameRouteQueryGeneration(gen: number) {
        var next = Number(gen);
        if (!Number.isFinite(next)) return readAppliedGameRouteQueryGeneration();
        next = next >>> 0;
        if (next > readAppliedGameRouteQueryGeneration()) {
            S.gameRouteAppliedQueryGeneration = next;
        }
        return readAppliedGameRouteQueryGeneration();
    }

    function readCurrentGameRouteCharacterName() {
        var name = '';
        try {
            if (window.appState && typeof window.appState.lanlan_name === 'string') {
                name = window.appState.lanlan_name.trim();
            }
            if (!name && window.lanlan_config && typeof window.lanlan_config.lanlan_name === 'string') {
                name = window.lanlan_config.lanlan_name.trim();
            }
        } catch (_) {}
        return name;
    }

    function pruneRecentlyEndedGameRouteIdentities() {
        var cutoff = Date.now() - GAME_ROUTE_ENDED_IDENTITY_TTL_MS;
        var identities = Array.isArray(S.gameRouteRecentlyEndedIdentities)
            ? S.gameRouteRecentlyEndedIdentities
            : [];
        identities = identities.filter(function (identity) {
            return identity && identity.sessionId && Number(identity.endedAt || 0) > cutoff;
        });
        if (identities.length > GAME_ROUTE_ENDED_IDENTITY_LIMIT) {
            identities = identities.slice(-GAME_ROUTE_ENDED_IDENTITY_LIMIT);
        }
        S.gameRouteRecentlyEndedIdentities = identities;
        return identities;
    }

    function rememberEndedGameRouteIdentity(gameType: string, sessionId: string, routeInstanceId: string) {
        var normalized = {
            gameType: String(gameType || ''),
            sessionId: String(sessionId || ''),
            routeInstanceId: String(routeInstanceId || ''),
            endedAt: Date.now()
        };
        if (!normalized.sessionId) return;
        var identities = pruneRecentlyEndedGameRouteIdentities().filter(function (identity) {
            return identity.gameType !== normalized.gameType
                || identity.sessionId !== normalized.sessionId
                || identity.routeInstanceId !== normalized.routeInstanceId;
        });
        identities.push(normalized);
        if (identities.length > GAME_ROUTE_ENDED_IDENTITY_LIMIT) {
            identities.splice(0, identities.length - GAME_ROUTE_ENDED_IDENTITY_LIMIT);
        }
        S.gameRouteRecentlyEndedIdentities = identities;
    }

    function isRecentlyEndedGameRouteIdentity(gameType: string, sessionId: string, routeInstanceId: string) {
        if (!sessionId) return false;
        var incomingGameType = String(gameType || '');
        var incomingSessionId = String(sessionId || '');
        var incomingRouteInstanceId = String(routeInstanceId || '');
        return pruneRecentlyEndedGameRouteIdentities().some(function (endedIdentity) {
            if (incomingSessionId !== String(endedIdentity.sessionId || '')) return false;
            if (incomingGameType && endedIdentity.gameType
                    && incomingGameType !== String(endedIdentity.gameType)) return false;
            if (!incomingRouteInstanceId) return true;
            return !!endedIdentity.routeInstanceId
                && incomingRouteInstanceId === String(endedIdentity.routeInstanceId);
        });
    }

    // game-window-state reconciliation (see onopen): also run when a read-only
    // page gains control, since game_window_state_change only reaches the
    // Single-source-of-truth appState repair for /api/game/route/active
    // snapshots. Shared between syncGameWindowStateOnWsConnect() and
    // GameRouteSync (static/app/game-route-sync.js) so whichever HTTP reader
    // started latest always preserves appState / proactive-chat / ended_route
    // tombstone consistency when an older concurrent read is dropped.
    function repairGameRouteAppStateFromSnapshot(data: Payload, lan: string, options?: Payload) {
        if (!data || typeof data !== 'object') return;
        var skipRevisionAdvance = !!(options && options.skipRevisionAdvance === true);
        var action = data.active ? 'opened' : 'closed';
        try {
            if (action === 'opened') {
                S.gameRouteActive = true;
                S.gameRouteGameType = data.game_type || '';
                S.gameRouteCharacterName = data.lanlan_name || lan;
                S.gameRouteSessionId = data.session_id || '';
                S.gameRouteInstanceId = data.sdk_route_instance_id || '';
                if (typeof window.stopProactiveChatSchedule === 'function') {
                    S.proactiveChatWasStoppedByGameRoute = !!S.proactiveChatEnabled;
                    window.stopProactiveChatSchedule();
                }
            } else {
                var reconciledWasActive = !!S.gameRouteActive;
                // This branch exists to compensate for a MISSED
                // `closed` event, so there is usually no tombstone
                // for the route being cleared and a late
                // GAME_VOICE_STT_GATE_ACTIVE would re-activate it.
                // Record the identity the SERVER says it finalized,
                // never the page's own: this read can disagree with
                // the socket, and tombstoning a live route rejects
                // its real gate for the rest of the round.
                // Only advance the shared revision when no newer HTTP query
                // is already in flight; older reads are already rejected by
                // gameRouteAppliedQueryGeneration.
                if (!skipRevisionAdvance) {
                    advanceGameRouteStateRevision();
                }
                var reconciledEnded = data.ended_route || null;
                if (reconciledEnded && reconciledEnded.session_id) {
                    rememberEndedGameRouteIdentity(
                        reconciledEnded.game_type || '',
                        reconciledEnded.session_id,
                        reconciledEnded.sdk_route_instance_id || ''
                    );
                }
                S.gameRouteActive = false;
                S.gameRouteGameType = '';
                S.gameRouteCharacterName = '';
                S.gameRouteSessionId = '';
                S.gameRouteInstanceId = '';
                if ((reconciledWasActive || S.proactiveChatWasStoppedByGameRoute)
                        && S.proactiveChatEnabled
                        && typeof window.scheduleProactiveChat === 'function') {
                    window.scheduleProactiveChat();
                }
                S.proactiveChatWasStoppedByGameRoute = false;
            }
        } catch (_) {}
    }
    window.nekoRepairGameRouteAppStateFromSnapshot = repairGameRouteAppStateFromSnapshot;

    // controller and is not copied to read-only pages.
    function syncGameWindowStateOnWsConnect() {
        var lan = readCurrentGameRouteCharacterName();
        if (!lan) return; // greeting 流水线还没解析角色 → 跳过本次，下次 onopen 再来
        _gameRouteReconciliationGeneration = (
            _gameRouteReconciliationGeneration + 1
        ) >>> 0;
        var reconciliationGeneration = _gameRouteReconciliationGeneration;
        var sharedQueryGeneration = advanceSharedGameRouteQueryGeneration();
        S.gameRouteQueryGenerationCharacterName = lan;
        var routeRevisionAtRequest = gameRouteStateRevision();
        fetch('/api/game/route/active?lanlan_name=' + encodeURIComponent(lan))
            .then(function (resp) { return resp && resp.ok ? resp.json() : null; })
            .then(function (data) {
                if (!data || typeof data !== 'object') return;
                var currentLan = readCurrentGameRouteCharacterName();
                if (
                    reconciliationGeneration !== _gameRouteReconciliationGeneration
                    || sharedQueryGeneration <= readAppliedGameRouteQueryGeneration()
                    || gameRouteStateRevision() !== routeRevisionAtRequest
                    || (currentLan && currentLan !== lan)
                ) {
                    console.log('[GameWindow] 忽略晚到的重连路由快照');
                    return;
                }
                markAppliedGameRouteQueryGeneration(sharedQueryGeneration);
                var action = data.active ? 'opened' : 'closed';
                try {
                    window.dispatchEvent(new CustomEvent('neko-game-window-state-change', {
                        detail: {
                            action: action,
                            lanlanName: data.lanlan_name || lan,
                            gameType: data.game_type || '',
                            sessionId: data.session_id || '',
                            routeInstanceId: data.sdk_route_instance_id || '',
                            __fromWsReconnectQueryGen: sharedQueryGeneration
                        }
                    }));
                } catch (_) {}
                // Repair appState from the authoritative snapshot too.
                // The dispatch above is only converted into appState by
                // app-game-voice-control.js, which ONLY index.html loads;
                // chat.html has no listener that writes S.gameRoute*, so
                // without this its route state stays wrong in both
                // directions after a reconnect or reload. Runs after the
                // dispatch so index.html keeps today's ordering and this
                // is an idempotent rewrite there.
                var hasNewerQueryInFlight = readSharedGameRouteQueryGeneration() > sharedQueryGeneration;
                repairGameRouteAppStateFromSnapshot(data, lan, {
                    skipRevisionAdvance: hasNewerQueryInFlight
                });
            })
            .catch(function () {});
    }

    return {
        syncGameWindowStateOnWsConnect, rememberEndedGameRouteIdentity, advanceGameRouteStateRevision,
        isRecentlyEndedGameRouteIdentity, pruneRecentlyEndedGameRouteIdentities,
    };
}
