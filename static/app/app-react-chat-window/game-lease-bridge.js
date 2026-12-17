/**
 * app-react-chat-window/game-lease-bridge.js
 * Local `game` lease and `drawing-guess` bridge for Pure Web and Legacy
 * Electron (#661) modes.
 *
 * Contract:
 * - Under Authoritative Snapshot mode (`surfaceProtocol.isSnapshotDriven()` is true,
 *   i.e. explicit `supportsSurfaceSnapshot === true` or `chatSurface.getLatestSnapshot`
 *   present unless explicitly disabled with `supportsSurfaceSnapshot: false`):
 *   NEVER uploads `reconcile-game-state` (Pet `static/app/game-route-sync.js` is
 *   the sole authoritative uploader) and NEVER executes imperative hide/show/
 *   minimize calls on `neko-game-window-state-change`; consumes authoritative
 *   `STATE_SNAPSHOT` via `ChatShellStateMachine` instead.
 * - Under Pure Web / Legacy Electron mode (when snapshot-driven mode is inactive):
 *   - Routes ordinary mini-game open/close through `ChatShellStateMachine`
 *     `acquireLease({ owner: 'game', roundKey })` / `releaseLease('game')` and
 *     respects `userOverriddenGameRoundKey`.
 *   - Never stores `drawing-guess` inside `leases` (A3.1): delegates legacy
 *     desktop window hide/restore to `legacy-desktop-shim.js`.
 *
 * Classic global script; loaded after legacy-desktop-shim.js and before
 * resize-drag-and-api.js (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    function normalizeGameType(detail) {
        var raw = detail && (detail.gameType || detail.game_type) ? String(detail.gameType || detail.game_type) : '';
        return raw.trim().toLowerCase().replace(/[\s-]+/g, '_');
    }

    function isDrawingGuessGame(detail) {
        return normalizeGameType(detail) === 'drawing_guess';
    }

    function resolveRoundKey(detail) {
        if (!detail || typeof detail !== 'object') return '';
        return String(detail.routeInstanceId || detail.sessionId || '').trim();
    }

    function createGameLeaseBridge(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var targetWindow = opts.window || window;
        var targetDocument = opts.document || (targetWindow && targetWindow.document) || document;

        var initialized = false;
        var destroyed = false;

        var gameWindowActive = false;
        var gameIsDrawingGuess = false;
        var gameRoundKey = '';
        var gameHandledRoundKey = null;
        var gameCollapsedHostChat = false;

        function getProtocol() {
            return opts.surfaceProtocol || I.surfaceProtocol || (targetWindow && targetWindow.nekoChatSurfaceProtocol) || null;
        }

        function getMachine() {
            return opts.shellStateMachine || I.shellStateMachine || null;
        }

        function getLegacyShim() {
            return opts.legacyDesktopShim || I.legacyDesktopShim || null;
        }

        function getHost() {
            return (targetWindow && targetWindow.reactChatWindowHost) || null;
        }

        function isAuthoritativeSnapshotMode() {
            var proto = getProtocol();
            if (proto && typeof proto.isSnapshotDriven === 'function') {
                return proto.isSnapshotDriven();
            }
            var machine = getMachine();
            if (machine && typeof machine.isAuthoritativeSnapshotDriven === 'function') {
                return machine.isAuthoritativeSnapshotDriven();
            }
            return false;
        }

        function isLegacyDesktopMode() {
            var shim = getLegacyShim();
            return !!(shim && typeof shim.isActive === 'function' && shim.isActive());
        }

        function isSameWindowHosted() {
            var proto = getProtocol();
            if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
                return proto.isSameWindowHost();
            }
            if (typeof I.isSameWindowChatHost === 'function') {
                return !!I.isSameWindowChatHost();
            }
            try {
                var flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
                var body = targetDocument && targetDocument.body;
                return !!(flag && flag.enabled === true && body && body.classList && body.classList.contains('electron-chat-window'));
            } catch (_) {
                return false;
            }
        }

        function isChatShown() {
            var shim = getLegacyShim();
            if (shim && isLegacyDesktopMode() && typeof shim.isIdleTargetAvailable === 'function') {
                return shim.isIdleTargetAvailable();
            }
            var overlay = targetDocument && typeof targetDocument.getElementById === 'function'
                ? targetDocument.getElementById('react-chat-window-overlay')
                : null;
            return !!(overlay && !overlay.hidden);
        }

        function isHostChatCollapsing(host) {
            if (!host) return false;
            var mode = typeof host.getChatSurfaceMode === 'function' ? host.getChatSurfaceMode() : '';
            var pending = typeof host.getPendingChatSurfaceMode === 'function' ? host.getPendingChatSurfaceMode() : null;
            if (mode === 'minimized' || pending === 'minimized') return true;
            // Pure-Web full -> minimized defers logical surfaceMode commit across the 420ms
            // collapse animation while marking `#react-chat-window-shell.is-collapsing`.
            var shell = targetDocument && typeof targetDocument.getElementById === 'function'
                ? targetDocument.getElementById('react-chat-window-shell')
                : null;
            return !!(shell && shell.classList && shell.classList.contains('is-collapsing'));
        }

        function isDrawingGuessActiveInLegacyShim() {
            var shim = getLegacyShim();
            return !!(shim && typeof shim.isDrawingGuessHideActive === 'function' && shim.isDrawingGuessHideActive());
        }

        function minimizeHostChatAfterPaint() {
            if (typeof targetWindow.requestAnimationFrame !== 'function') return;
            targetWindow.requestAnimationFrame(function () {
                if (destroyed) return;
                targetWindow.requestAnimationFrame(function () {
                    if (destroyed) return;
                    if (gameWindowActive && !gameIsDrawingGuess && !isDrawingGuessActiveInLegacyShim()) {
                        minimizeHostChatForGame();
                    }
                });
            });
        }

        function minimizeHostChatForGame() {
            var host = getHost();
            if (!host || typeof host.isMounted !== 'function' || !host.isMounted()) return;
            if (gameHandledRoundKey === gameRoundKey) return;

            var machine = getMachine();
            if (machine && typeof machine.getState === 'function') {
                var machineState = machine.getState();
                if (
                    gameRoundKey
                    && machineState
                    && machineState.userOverriddenGameRoundKey === gameRoundKey
                ) {
                    gameHandledRoundKey = gameRoundKey;
                    return;
                }
            }

            gameHandledRoundKey = gameRoundKey;
            var overlay = targetDocument && typeof targetDocument.getElementById === 'function'
                ? targetDocument.getElementById('react-chat-window-overlay')
                : null;
            if (!overlay || overlay.hidden || isHostChatCollapsing(host)) return;

            if (typeof host.setChatSurfaceMode === 'function') {
                host.setChatSurfaceMode('minimized', {
                    owner: 'game',
                    roundKey: gameRoundKey
                });
            }
            gameCollapsedHostChat = isHostChatCollapsing(host);
        }

        function restoreHostChatAfterGame() {
            var shim = getLegacyShim();
            if (shim && typeof shim.cancelAvailabilityRestoreTimer === 'function') {
                shim.cancelAvailabilityRestoreTimer();
            }
            gameHandledRoundKey = null;
            if (!gameCollapsedHostChat) return;

            if (isLegacyDesktopMode() && !isChatShown()) {
                if (shim && typeof shim.scheduleRestoreWhenAvailable === 'function') {
                    shim.scheduleRestoreWhenAvailable(restoreHostChatAfterGame);
                }
                return;
            }

            gameCollapsedHostChat = false;
            var host = getHost();
            if (host && isHostChatCollapsing(host) && typeof host.setChatSurfaceMode === 'function') {
                var targetMode = 'compact';
                var machine = getMachine();
                if (!isSameWindowHosted() && machine && typeof machine.getLastRestorableSurfaceMode === 'function') {
                    targetMode = machine.getLastRestorableSurfaceMode();
                }
                host.setChatSurfaceMode(targetMode);
            }
        }

        function handleGameOpened(detail) {
            gameWindowActive = true;
            gameIsDrawingGuess = isDrawingGuessGame(detail);
            var shim = getLegacyShim();
            if (shim && typeof shim.cancelAvailabilityRestoreTimer === 'function') {
                shim.cancelAvailabilityRestoreTimer();
            }
            gameRoundKey = resolveRoundKey(detail);
            var machine = getMachine();

            if (gameIsDrawingGuess) {
                // A3.1: drawing-guess NEVER enters leases; clear any stale ordinary game lease.
                if (machine && typeof machine.releaseLease === 'function') {
                    machine.releaseLease('game');
                }
                if (shim && isLegacyDesktopMode()) {
                    shim.hideChatForDrawingGuess(
                        function () { return gameWindowActive; },
                        isSameWindowHosted() ? minimizeHostChatForGame : null
                    );
                }
                return;
            }

            // Ordinary mini-game: acquire local 'game' lease in ChatShellStateMachine.
            if (machine && typeof machine.acquireLease === 'function') {
                machine.acquireLease({
                    owner: 'game',
                    leaseId: gameRoundKey ? ('game:' + gameRoundKey) : 'game:active',
                    desiredPresentation: 'minimized',
                    roundKey: gameRoundKey
                });
            }

            if (isLegacyDesktopMode() && !isSameWindowHosted()) {
                // Legacy standalone Electron window keeps its dedicated native 83x83 +
                // `.neko-e-collapsed` path (without switching React surfaceMode to 'minimized',
                // matching the separate-window contract in test_chat_same_window.test.js).
                if (shim && typeof shim.isDrawingGuessHideActive === 'function' && shim.isDrawingGuessHideActive()) {
                    shim.restoreChatAfterDrawingGuess();
                }
                if (shim && typeof shim.collapseStandaloneForGame === 'function') {
                    shim.collapseStandaloneForGame();
                }
                return;
            }

            // Same-window legacy Electron or Pure Web: fold via React shell surface mode.
            var prevDrawingSnap = shim && typeof shim.getDrawingGuessHiddenSnap === 'function'
                ? shim.getDrawingGuessHiddenSnap()
                : null;
            if (isSameWindowHosted() && prevDrawingSnap && prevDrawingSnap.wasVisible) {
                shim.restoreChatAfterDrawingGuess();
                minimizeHostChatAfterPaint();
                return;
            }
            if (isSameWindowHosted() && isDrawingGuessActiveInLegacyShim() && shim) {
                shim.restoreChatAfterDrawingGuess();
            }
            if (!gameWindowActive) return;
            if (isChatShown()) {
                minimizeHostChatForGame();
            } else {
                // If chat is hidden/closed when the round opens, mark round handled so
                // reopening during this round is treated as user intent.
                var overlay = targetDocument && typeof targetDocument.getElementById === 'function'
                    ? targetDocument.getElementById('react-chat-window-overlay')
                    : null;
                var host = getHost();
                if (host && typeof host.isMounted === 'function' && host.isMounted()) {
                    gameHandledRoundKey = gameRoundKey;
                } else if (overlay && !overlay.hidden) {
                    gameHandledRoundKey = gameRoundKey;
                }
            }
        }

        function handleGameClosed() {
            gameWindowActive = false;
            gameIsDrawingGuess = false;
            var machine = getMachine();
            if (machine && typeof machine.releaseLease === 'function') {
                machine.releaseLease('game');
            }
            var shim = getLegacyShim();
            var hadDrawingGuess = !!(
                shim
                && (
                    (typeof shim.isDrawingGuessHideActive === 'function' && shim.isDrawingGuessHideActive())
                    || (typeof shim.getDrawingGuessHiddenSnap === 'function' && shim.getDrawingGuessHiddenSnap())
                )
            );
            if (hadDrawingGuess && shim && typeof shim.restoreChatAfterDrawingGuess === 'function') {
                shim.restoreChatAfterDrawingGuess(isSameWindowHosted() ? restoreHostChatAfterGame : null);
                if (isSameWindowHosted()) {
                    restoreHostChatAfterGame();
                }
                return;
            }
            if (isLegacyDesktopMode() && !isSameWindowHosted()) {
                if (shim && typeof shim.restoreStandaloneAfterGame === 'function') {
                    shim.restoreStandaloneAfterGame();
                }
                return;
            }
            restoreHostChatAfterGame();
        }

        function isElectronPetHost() {
            try {
                if (targetWindow && targetWindow.__LANLAN_IS_ELECTRON_PET__ === true) {
                    var body = targetDocument && targetDocument.body;
                    if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                        return true;
                    }
                }
            } catch (_) {}
            return false;
        }

        function onGameWindowStateChange(event) {
            if (destroyed || isElectronPetHost()) return;
            // New authoritative desktop mode: main process STATE_SNAPSHOT owns all
            // game leases and drawing-guess suppressions (fed by Pet GameRouteSync).
            if (isAuthoritativeSnapshotMode()) return;

            var detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
            if (detail.action === 'opened') {
                handleGameOpened(detail);
            } else if (detail.action === 'closed') {
                handleGameClosed();
            }
        }

        function onSurfaceModeChange(event) {
            if (destroyed || isAuthoritativeSnapshotMode()) return;
            if (event && event.detail && event.detail.mode !== 'minimized') {
                gameCollapsedHostChat = false;
            }
        }

        function onChatClosed() {
            if (destroyed || isAuthoritativeSnapshotMode()) return;
            gameCollapsedHostChat = false;
        }

        function onChatOpened() {
            if (destroyed || isElectronPetHost() || isAuthoritativeSnapshotMode()) return;
            if (isSameWindowHosted() || !isLegacyDesktopMode()) {
                if (gameWindowActive && !gameIsDrawingGuess && !isDrawingGuessActiveInLegacyShim()) {
                    minimizeHostChatAfterPaint();
                }
            }
        }

        function init() {
            if (initialized || destroyed) return false;
            initialized = true;
            if (targetWindow && typeof targetWindow.addEventListener === 'function') {
                targetWindow.addEventListener('neko-game-window-state-change', onGameWindowStateChange);
                targetWindow.addEventListener('react-chat-window:chat-surface-mode-change', onSurfaceModeChange);
                targetWindow.addEventListener('react-chat-window:closed', onChatClosed);
                targetWindow.addEventListener('react-chat-window:opened', onChatOpened);
            }
            // Replay an active route discovered by `game-route-sync.js` before
            // `gameLeaseBridge.init()` registered its DOM listener.
            if (!isElectronPetHost() && !isAuthoritativeSnapshotMode()) {
                try {
                    var sync = targetWindow && targetWindow.nekoGameRouteSync;
                    if (sync && typeof sync.getActiveRouteDetail === 'function') {
                        var activeRoute = sync.getActiveRouteDetail();
                        if (activeRoute && activeRoute.action === 'opened') {
                            handleGameOpened(activeRoute);
                        }
                    }
                } catch (_) {}
            }
            return true;
        }

        function destroy() {
            if (destroyed) return;
            destroyed = true;
            if (initialized && targetWindow && typeof targetWindow.removeEventListener === 'function') {
                targetWindow.removeEventListener('neko-game-window-state-change', onGameWindowStateChange);
                targetWindow.removeEventListener('react-chat-window:chat-surface-mode-change', onSurfaceModeChange);
                targetWindow.removeEventListener('react-chat-window:closed', onChatClosed);
                targetWindow.removeEventListener('react-chat-window:opened', onChatOpened);
            }
        }

        return {
            init: init,
            destroy: destroy,
            isAuthoritativeSnapshotMode: isAuthoritativeSnapshotMode,
            getState: function () {
                return {
                    initialized: initialized,
                    authoritativeSnapshotMode: isAuthoritativeSnapshotMode(),
                    gameWindowActive: gameWindowActive,
                    gameRoundKey: gameRoundKey,
                    gameHandledRoundKey: gameHandledRoundKey,
                    gameCollapsedHostChat: gameCollapsedHostChat
                };
            }
        };
    }

    I.createGameLeaseBridge = createGameLeaseBridge;
    I.gameLeaseBridge = createGameLeaseBridge();
    window.nekoGameLeaseBridge = I.gameLeaseBridge;
})();
