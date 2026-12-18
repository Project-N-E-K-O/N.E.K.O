/**
 * frontend/app-shell/src/chat-host/game-lease-bridge.ts
 * Local `game` lease and `drawing-guess` bridge for Pure Web and Legacy
 * Electron (#661) modes (migrated from
 * `static/app/app-react-chat-window/game-lease-bridge.js`).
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
 * Strictly zero top-level side effects: `I.gameLeaseBridge` and
 * `window.nekoGameLeaseBridge` are attached only when `initGameLeaseBridge()` runs.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

export interface GameLeaseBridgeConfig {
    window?: any;
    document?: any;
    parts?: Record<string, any>;
    surfaceProtocol?: any;
    shellStateMachine?: any;
    legacyDesktopShim?: any;
}

export interface GameLeaseBridgeState {
    initialized: boolean;
    authoritativeSnapshotMode: boolean;
    gameWindowActive: boolean;
    gameRoundKey: string;
    gameHandledRoundKey: string | null;
    gameCollapsedHostChat: boolean;
}

export interface GameLeaseBridgeApi {
    init: () => boolean;
    destroy: () => void;
    isAuthoritativeSnapshotMode: () => boolean;
    getState: () => GameLeaseBridgeState;
}

function getDefaultWindow(): any {
    if (typeof window !== 'undefined') return window;
    return globalThis as any;
}

function getDefaultDocument(targetWindow: any): any {
    if (targetWindow && targetWindow.document) return targetWindow.document;
    if (typeof document !== 'undefined') return document;
    return null;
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

function normalizeGameType(detail: any): string {
    const raw = detail && (detail.gameType || detail.game_type) ? String(detail.gameType || detail.game_type) : '';
    return raw.trim().toLowerCase().replace(/[\s-]+/g, '_');
}

function isDrawingGuessGame(detail: any): boolean {
    return normalizeGameType(detail) === 'drawing_guess';
}

function resolveRoundKey(detail: any): string {
    if (!detail || typeof detail !== 'object') return '';
    return String(detail.routeInstanceId || detail.sessionId || '').trim();
}

export function createGameLeaseBridge(config?: GameLeaseBridgeConfig): GameLeaseBridgeApi {
    const opts = config && typeof config === 'object' ? config : {};
    const targetWindow: any = opts.window || getDefaultWindow();
    const targetDocument: any = opts.document || getDefaultDocument(targetWindow);
    const I: Record<string, any> = getPartsBag(targetWindow, opts.parts);

    let initialized = false;
    let destroyed = false;

    let gameWindowActive = false;
    let gameIsDrawingGuess = false;
    let gameRoundKey = '';
    let gameHandledRoundKey: string | null = null;
    let gameCollapsedHostChat = false;

    function getProtocol(): any {
        return opts.surfaceProtocol || I.surfaceProtocol || (targetWindow && targetWindow.nekoChatSurfaceProtocol) || null;
    }

    function getMachine(): any {
        return opts.shellStateMachine || I.shellStateMachine || null;
    }

    function getLegacyShim(): any {
        return opts.legacyDesktopShim || I.legacyDesktopShim || null;
    }

    function getHost(): any {
        return (targetWindow && targetWindow.reactChatWindowHost) || null;
    }

    function isAuthoritativeSnapshotMode(): boolean {
        const proto = getProtocol();
        if (proto && typeof proto.isSnapshotDriven === 'function') {
            return proto.isSnapshotDriven();
        }
        const machine = getMachine();
        if (machine && typeof machine.isAuthoritativeSnapshotDriven === 'function') {
            return machine.isAuthoritativeSnapshotDriven();
        }
        return false;
    }

    function isLegacyDesktopMode(): boolean {
        const shim = getLegacyShim();
        return !!(shim && typeof shim.isActive === 'function' && shim.isActive());
    }

    function isSameWindowHosted(): boolean {
        const proto = getProtocol();
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            return proto.isSameWindowHost();
        }
        if (typeof I.isSameWindowChatHost === 'function') {
            return !!I.isSameWindowChatHost();
        }
        try {
            const flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
            const body = targetDocument && targetDocument.body;
            return !!(flag && flag.enabled === true && body && body.classList && body.classList.contains('electron-chat-window'));
        } catch (_) {
            return false;
        }
    }

    function isChatShown(): boolean {
        const shim = getLegacyShim();
        if (shim && isLegacyDesktopMode() && typeof shim.isIdleTargetAvailable === 'function') {
            return shim.isIdleTargetAvailable();
        }
        const overlay = targetDocument && typeof targetDocument.getElementById === 'function'
            ? targetDocument.getElementById('react-chat-window-overlay')
            : null;
        return !!(overlay && !overlay.hidden);
    }

    // A hosted desktop chat page keeps `document.hidden === true` from load until the desktop first
    // shows it. Hiding it later leaves `document.hidden` false, so this is never a user's choice.
    function isWaitingForFirstShow(): boolean {
        return isLegacyDesktopMode() && !!(targetDocument && targetDocument.hidden);
    }

    function isHostChatCollapsing(host: any): boolean {
        if (!host) return false;
        const mode = typeof host.getChatSurfaceMode === 'function' ? host.getChatSurfaceMode() : '';
        const pending = typeof host.getPendingChatSurfaceMode === 'function' ? host.getPendingChatSurfaceMode() : null;
        if (mode === 'minimized' || pending === 'minimized') return true;
        // Pure-Web full -> minimized defers logical surfaceMode commit across the 420ms
        // collapse animation while marking `#react-chat-window-shell.is-collapsing`.
        const shell = targetDocument && typeof targetDocument.getElementById === 'function'
            ? targetDocument.getElementById('react-chat-window-shell')
            : null;
        return !!(shell && shell.classList && shell.classList.contains('is-collapsing'));
    }

    function isDrawingGuessActiveInLegacyShim(): boolean {
        const shim = getLegacyShim();
        return !!(shim && typeof shim.isDrawingGuessHideActive === 'function' && shim.isDrawingGuessHideActive());
    }

    function minimizeHostChatAfterPaint(): void {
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

    function minimizeHostChatForGame(): void {
        const host = getHost();
        if (!host || typeof host.isMounted !== 'function' || !host.isMounted()) return;
        if (gameHandledRoundKey === gameRoundKey) return;

        const machine = getMachine();
        if (machine && typeof machine.getState === 'function') {
            const machineState = machine.getState();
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
        const overlay = targetDocument && typeof targetDocument.getElementById === 'function'
            ? targetDocument.getElementById('react-chat-window-overlay')
            : null;
        if (!overlay || overlay.hidden || isHostChatCollapsing(host)) return;

        if (typeof host.setChatSurfaceMode === 'function') {
            host.setChatSurfaceMode('minimized', {
                owner: 'game',
                roundKey: gameRoundKey,
            });
        }
        gameCollapsedHostChat = isHostChatCollapsing(host);
    }

    function restoreHostChatAfterGame(): void {
        const shim = getLegacyShim();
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
        const host = getHost();
        if (host && isHostChatCollapsing(host) && typeof host.setChatSurfaceMode === 'function') {
            let targetMode = 'compact';
            const machine = getMachine();
            if (!isSameWindowHosted() && machine && typeof machine.getLastRestorableSurfaceMode === 'function') {
                targetMode = machine.getLastRestorableSurfaceMode();
            }
            host.setChatSurfaceMode(targetMode);
        }
    }

    function handleGameOpened(detail: any): void {
        gameWindowActive = true;
        gameIsDrawingGuess = isDrawingGuessGame(detail);
        const shim = getLegacyShim();
        if (shim && typeof shim.cancelAvailabilityRestoreTimer === 'function') {
            shim.cancelAvailabilityRestoreTimer();
        }
        gameRoundKey = resolveRoundKey(detail);
        const machine = getMachine();

        if (gameIsDrawingGuess) {
            // A3.1: drawing-guess NEVER enters leases; clear any stale ordinary game lease.
            if (machine && typeof machine.releaseLease === 'function') {
                machine.releaseLease('game');
            }
            if (shim && isLegacyDesktopMode()) {
                shim.hideChatForDrawingGuess(
                    function () { return gameWindowActive; },
                    isSameWindowHosted() ? minimizeHostChatForGame : null,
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
                roundKey: gameRoundKey,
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
        const prevDrawingSnap = shim && typeof shim.getDrawingGuessHiddenSnap === 'function'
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
        } else if (isWaitingForFirstShow()) {
            // Not hidden by the user: the desktop has not shown this page yet. Fold it once it
            // appears (frames start only then) instead of leaving the bar on top of the game.
            minimizeHostChatAfterPaint();
        } else {
            // If chat is hidden/closed when the round opens, mark round handled so
            // reopening during this round is treated as user intent.
            const overlay = targetDocument && typeof targetDocument.getElementById === 'function'
                ? targetDocument.getElementById('react-chat-window-overlay')
                : null;
            const host = getHost();
            if (host && typeof host.isMounted === 'function' && host.isMounted()) {
                gameHandledRoundKey = gameRoundKey;
            } else if (overlay && !overlay.hidden) {
                gameHandledRoundKey = gameRoundKey;
            }
        }
    }

    function handleGameClosed(): void {
        gameWindowActive = false;
        gameIsDrawingGuess = false;
        const machine = getMachine();
        if (machine && typeof machine.releaseLease === 'function') {
            machine.releaseLease('game');
        }
        const shim = getLegacyShim();
        const hadDrawingGuess = !!(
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

    function isElectronPetHost(): boolean {
        try {
            if (targetWindow && targetWindow.__LANLAN_IS_ELECTRON_PET__ === true) {
                const body = targetDocument && targetDocument.body;
                if (!body || !body.classList || !body.classList.contains('electron-chat-window')) {
                    return true;
                }
            }
        } catch (_) {}
        return false;
    }

    function onGameWindowStateChange(event: any): void {
        if (destroyed || isElectronPetHost()) return;
        // New authoritative desktop mode: main process STATE_SNAPSHOT owns all
        // game leases and drawing-guess suppressions (fed by Pet GameRouteSync).
        if (isAuthoritativeSnapshotMode()) return;

        const detail = event && event.detail && typeof event.detail === 'object' ? event.detail : {};
        if (detail.action === 'opened') {
            handleGameOpened(detail);
        } else if (detail.action === 'closed') {
            handleGameClosed();
        }
    }

    function onSurfaceModeChange(event: any): void {
        if (destroyed || isAuthoritativeSnapshotMode()) return;
        if (event && event.detail && event.detail.mode !== 'minimized') {
            gameCollapsedHostChat = false;
        }
    }

    function onChatClosed(): void {
        if (destroyed || isAuthoritativeSnapshotMode()) return;
        gameCollapsedHostChat = false;
    }

    function onChatOpened(): void {
        if (destroyed || isElectronPetHost() || isAuthoritativeSnapshotMode()) return;
        if (isSameWindowHosted() || !isLegacyDesktopMode()) {
            if (gameWindowActive && !gameIsDrawingGuess && !isDrawingGuessActiveInLegacyShim()) {
                minimizeHostChatAfterPaint();
            }
        }
    }

    function init(): boolean {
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
                const sync = targetWindow && targetWindow.nekoGameRouteSync;
                if (sync && typeof sync.getActiveRouteDetail === 'function') {
                    const activeRoute = sync.getActiveRouteDetail();
                    if (activeRoute && activeRoute.action === 'opened') {
                        handleGameOpened(activeRoute);
                    }
                }
            } catch (_) {}
        }
        return true;
    }

    function destroy(): void {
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
        getState: function (): GameLeaseBridgeState {
            return {
                initialized: initialized,
                authoritativeSnapshotMode: isAuthoritativeSnapshotMode(),
                gameWindowActive: gameWindowActive,
                gameRoundKey: gameRoundKey,
                gameHandledRoundKey: gameHandledRoundKey,
                gameCollapsedHostChat: gameCollapsedHostChat,
            };
        },
    };
}

export function initGameLeaseBridge(
    targetWindow?: any,
    targetDocument?: any,
): GameLeaseBridgeApi {
    const w = targetWindow || getDefaultWindow();
    const doc = targetDocument || getDefaultDocument(w);
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getPartsBag(w);

    const boundCreate = function (config?: GameLeaseBridgeConfig): GameLeaseBridgeApi {
        const merged: GameLeaseBridgeConfig = Object.assign(
            { window: w, document: doc, parts: I },
            config && typeof config === 'object' ? config : {},
        );
        return createGameLeaseBridge(merged);
    };

    I.createGameLeaseBridge = boundCreate;
    I.gameLeaseBridge = boundCreate();
    w.nekoGameLeaseBridge = I.gameLeaseBridge;
    return I.gameLeaseBridge;
}
