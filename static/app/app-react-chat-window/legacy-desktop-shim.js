/**
 * app-react-chat-window/legacy-desktop-shim.js
 * Four-quadrant compatibility lifeline for New Main Repo + Legacy Electron
 * Desktop Shell (#661 / pre-PC-PR-3 where `supportsSurfaceSnapshot !== true`).
 *
 * Responsibilities (STRICTLY gated off when snapshot-driven protocol is active,
 * i.e. `surfaceProtocol.isSnapshotDriven()` is true — either explicit
 * `supportsSurfaceSnapshot === true` or a `chatSurface.getLatestSnapshot` bridge
 * unless explicitly disabled with `supportsSurfaceSnapshot: false`):
 * - When snapshot-driven mode is inactive and `window.nekoChatWindow` exists:
 *   1) Bridges legacy `IDLE_TARGET_AVAILABILITY` / `getIdleTargetAvailabilityEpoch`
 *      queries and `document.visibilitychange` epoch tracking.
 *   2) Implements legacy `drawing_guess` hide/restore with pre-game `wasVisible`
 *      latch, generation guard, and pending-show supersede.
 *   3) Implements legacy standalone-window ordinary game collapse/restore
 *      (83x83 workArea bottom-left placement without legacy DOM containers).
 *   4) Implements legacy deferred same-window game restore when hidden under
 *      older desktop shells that emit no `STATE_SNAPSHOT` DOM event.
 * - When `supportsWorkAreaClamp !== true` and standalone non-full Electron chat
 *   window (not same-window): keeps the legacy `checkBoundsAndSnap` work-area
 *   guard so old desktop shells never strand windows off-screen.
 * - When snapshot-driven mode and `supportsWorkAreaClamp === true` are active:
 *   complete no-op with ZERO timers and ZERO `screenX`/`screenY` polling.
 *
 * Classic global script; loaded after standalone-window-adapter.js and before
 * game-lease-bridge.js (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    var LEGACY_BALL_SIZE = 83;
    var LEGACY_BOUNDS_POLL_MS = 60;
    var LEGACY_RESTORE_CHECK_MS = 300;
    var LEGACY_PREVIEW_HIDDEN_CHECK_MS = 500;
    var LEGACY_BOUNCE_DURATION_MS = 220;

    function createLegacyDesktopShim(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var targetWindow = opts.window || window;
        var targetDocument = opts.document || (targetWindow && targetWindow.document) || document;

        var initialized = false;
        var destroyed = false;
        var documentVisibilityEpoch = 0;

        // Legacy standalone window game collapse state (only used when !sameWindow && legacy desktop).
        var standaloneCollapsed = false;
        var standaloneAnimating = false;
        var standaloneGameActive = false;
        var standaloneGameSnap = null;
        var standalonePendingRestoreBounds = null;
        var standaloneRestoreTimer = 0;

        // Legacy drawing-guess hide/restore state.
        var drawingGuessHiddenSnap = null;
        var drawingGuessHideActive = false;
        var drawingGuessWasVisible = null;
        var drawingGuessHideGeneration = 0;
        var drawingGuessPendingShow = null;
        var drawingGuessBallHidden = false;

        // Legacy same-window deferred restore & hidden preview watch timers
        // (ONLY active when supportsSurfaceSnapshot !== true; ZERO timers in protocol v1).
        var availabilityRestoreTimer = 0;
        var previewHiddenTimer = 0;

        // Legacy work-area snap state (only when supportsWorkAreaClamp !== true && standalone non-full).
        var boundsPollInterval = 0;
        var bounceAnimId = 0;
        var bouncing = false;

        function getProtocol() {
            return opts.surfaceProtocol || I.surfaceProtocol || (targetWindow && targetWindow.nekoChatSurfaceProtocol) || null;
        }

        function getWindowBridge() {
            try {
                return targetWindow && targetWindow.nekoChatWindow ? targetWindow.nekoChatWindow : null;
            } catch (_) {
                return null;
            }
        }

        function isAuthoritativeSnapshotMode() {
            var proto = getProtocol();
            if (proto && typeof proto.isSnapshotDriven === 'function') {
                return proto.isSnapshotDriven();
            }
            return false;
        }

        function isLegacyDesktopActive() {
            return !!getWindowBridge() && !isAuthoritativeSnapshotMode();
        }

        function isSameWindowChat() {
            var proto = getProtocol();
            if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
                return proto.isSameWindowHost();
            }
            if (typeof I.isSameWindowChatHost === 'function') {
                return !!I.isSameWindowChatHost();
            }
            try {
                var flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
                return !!(flag && flag.enabled === true);
            } catch (_) {
                return false;
            }
        }

        function shouldInstallLegacyWorkAreaClamp() {
            var W = getWindowBridge();
            if (!W) return false;
            var proto = getProtocol();
            if (proto && typeof proto.supportsWorkAreaClamp === 'function' && proto.supportsWorkAreaClamp()) {
                return false;
            }
            if (isSameWindowChat()) return false;
            try {
                var body = targetDocument && targetDocument.body;
                if (
                    W.managesFullChatWorkArea === true
                    && body
                    && typeof body.matches === 'function'
                    && body.matches('.neko-electron-runtime[data-chat-host-kind="full"]')
                ) {
                    return false;
                }
            } catch (_) {}
            return true;
        }

        function onVisibilityChange() {
            documentVisibilityEpoch += 1;
        }

        function getVisibilitySnapshot() {
            var visible = !(targetDocument && targetDocument.hidden);
            var epoch = documentVisibilityEpoch;
            var W = getWindowBridge();
            if (W && typeof W.isIdleTargetAvailable === 'function') {
                try {
                    visible = W.isIdleTargetAvailable() === true;
                } catch (_) {
                    visible = false;
                }
            }
            if (W && typeof W.getIdleTargetAvailabilityEpoch === 'function') {
                try {
                    var bridgeEpoch = Number(W.getIdleTargetAvailabilityEpoch());
                    if (Number.isFinite(bridgeEpoch) && bridgeEpoch >= 0) {
                        epoch = bridgeEpoch;
                    }
                } catch (_) {}
            }
            return { visible: visible, epoch: epoch };
        }

        function isIdleTargetAvailable() {
            return getVisibilitySnapshot().visible;
        }

        function consumePendingShowAndCheckVisible() {
            var visibility = getVisibilitySnapshot();
            var pendingShow = drawingGuessPendingShow;
            drawingGuessPendingShow = null;
            return visibility.visible || !!(pendingShow && pendingShow.epoch === visibility.epoch);
        }

        function cancelAvailabilityRestoreTimer() {
            if (availabilityRestoreTimer) {
                try { targetWindow.clearTimeout(availabilityRestoreTimer); } catch (_) {}
                availabilityRestoreTimer = 0;
            }
        }

        function scheduleRestoreWhenAvailable(callback) {
            cancelAvailabilityRestoreTimer();
            if (destroyed || !isLegacyDesktopActive() || typeof callback !== 'function') return false;
            availabilityRestoreTimer = targetWindow.setTimeout(function () {
                availabilityRestoreTimer = 0;
                if (destroyed || !isLegacyDesktopActive()) return;
                callback();
            }, LEGACY_RESTORE_CHECK_MS);
            return true;
        }

        function setStandaloneCollapsedShellClass(collapsed) {
            try {
                var shell = targetDocument && typeof targetDocument.getElementById === 'function'
                    ? targetDocument.getElementById('react-chat-window-shell')
                    : null;
                if (shell && shell.classList) {
                    shell.classList.toggle('neko-e-collapsed', !!collapsed);
                }
            } catch (_) {}
        }

        function moveStandaloneBallToWorkAreaBottomLeft() {
            var W = getWindowBridge();
            if (!W || typeof W.getWorkArea !== 'function' || typeof W.setBounds !== 'function') return;
            Promise.resolve(W.getWorkArea()).then(function (wa) {
                if (destroyed || !wa) return;
                if (!standaloneCollapsed || !standaloneGameActive || !standaloneGameSnap) return;
                W.setBounds(wa.x, wa.y + wa.height - LEGACY_BALL_SIZE, LEGACY_BALL_SIZE, LEGACY_BALL_SIZE);
            }).catch(function () {});
        }

        function collapseStandaloneForGame() {
            if (destroyed || !isLegacyDesktopActive() || isSameWindowChat()) return;
            var W = getWindowBridge();
            if (!W || typeof W.getBounds !== 'function' || typeof W.setBounds !== 'function') return;
            standaloneGameActive = true;
            if (standaloneRestoreTimer) {
                try { targetWindow.clearTimeout(standaloneRestoreTimer); } catch (_) {}
                standaloneRestoreTimer = 0;
                if (standalonePendingRestoreBounds && !standaloneGameSnap) {
                    standaloneGameSnap = {
                        bounds: Object.assign({}, standalonePendingRestoreBounds),
                        wasCollapsed: false
                    };
                    standalonePendingRestoreBounds = null;
                    standaloneCollapsed = true;
                    setStandaloneCollapsedShellClass(true);
                    moveStandaloneBallToWorkAreaBottomLeft();
                    return;
                }
            }
            if (standaloneGameSnap) return;
            if (standaloneAnimating) {
                targetWindow.requestAnimationFrame(collapseStandaloneForGame);
                return;
            }
            Promise.resolve(W.getBounds()).then(function (b0) {
                if (destroyed || !b0 || !standaloneGameActive || standaloneGameSnap) return;
                standaloneGameSnap = {
                    bounds: { x: b0.x, y: b0.y, width: b0.width, height: b0.height },
                    wasCollapsed: standaloneCollapsed
                };
                standaloneCollapsed = true;
                setStandaloneCollapsedShellClass(true);
                moveStandaloneBallToWorkAreaBottomLeft();
            }).catch(function () {});
        }

        function restoreStandaloneAfterGame() {
            standaloneGameActive = false;
            if (destroyed || !isLegacyDesktopActive() || isSameWindowChat()) return;
            var W = getWindowBridge();
            if (!W || typeof W.setBounds !== 'function') return;
            if (!standaloneGameSnap) return;
            if (standaloneAnimating) {
                targetWindow.requestAnimationFrame(restoreStandaloneAfterGame);
                return;
            }
            var snap = standaloneGameSnap;
            standaloneGameSnap = null;
            if (snap.wasCollapsed) {
                if (!standaloneCollapsed) return;
                W.setBounds(snap.bounds.x, snap.bounds.y, snap.bounds.width, snap.bounds.height);
                return;
            }
            var b = snap.bounds;
            standalonePendingRestoreBounds = { x: b.x, y: b.y, width: b.width, height: b.height };
            W.setBounds(b.x, b.y + b.height - LEGACY_BALL_SIZE, LEGACY_BALL_SIZE, LEGACY_BALL_SIZE);
            standaloneRestoreTimer = targetWindow.setTimeout(function () {
                standaloneRestoreTimer = 0;
                standalonePendingRestoreBounds = null;
                if (destroyed || standaloneGameActive) return;
                if (!standaloneCollapsed || standaloneAnimating) return;
                standaloneCollapsed = false;
                setStandaloneCollapsedShellClass(false);
                W.setBounds(b.x, b.y, b.width, b.height);
            }, 100);
        }

        function hideChatForDrawingGuess(isActiveGameFn, sameWindowFallbackMinimizeFn) {
            if (destroyed || !isLegacyDesktopActive()) return;
            var stillActive = typeof isActiveGameFn === 'function' ? !!isActiveGameFn() : true;
            if (!stillActive) return;

            var W = getWindowBridge();
            if (!W || typeof W.hide !== 'function' || typeof W.show !== 'function') {
                if (isSameWindowChat()) {
                    if (typeof sameWindowFallbackMinimizeFn === 'function') {
                        sameWindowFallbackMinimizeFn();
                    }
                } else {
                    collapseStandaloneForGame();
                }
                return;
            }

            if (!drawingGuessHideActive) {
                drawingGuessWasVisible = consumePendingShowAndCheckVisible();
                drawingGuessHideActive = true;
                drawingGuessHideGeneration += 1;
            }
            if (
                typeof W.setCompactChatBallTemporarilyHidden === 'function'
                && (!isSameWindowChat() || drawingGuessWasVisible === true)
            ) {
                W.setCompactChatBallTemporarilyHidden(true);
                drawingGuessBallHidden = true;
            }
            if (drawingGuessHiddenSnap) {
                if (drawingGuessHiddenSnap.wasVisible) W.hide();
                return;
            }
            if (standaloneAnimating) {
                targetWindow.requestAnimationFrame(function () {
                    hideChatForDrawingGuess(isActiveGameFn);
                });
                return;
            }

            var hideGeneration = drawingGuessHideGeneration;
            function hideWithSnap(b0) {
                var activeNow = typeof isActiveGameFn === 'function' ? !!isActiveGameFn() : true;
                if (
                    destroyed
                    || hideGeneration !== drawingGuessHideGeneration
                    || !drawingGuessHideActive
                    || !activeNow
                    || drawingGuessHiddenSnap
                ) {
                    return;
                }
                drawingGuessHiddenSnap = {
                    bounds: b0 ? { x: b0.x, y: b0.y, width: b0.width, height: b0.height } : null,
                    wasVisible: drawingGuessWasVisible === true
                };
                if (drawingGuessHiddenSnap.wasVisible) {
                    W.hide();
                }
            }

            if (typeof W.getBounds !== 'function') {
                hideWithSnap(null);
                return;
            }
            Promise.resolve(W.getBounds()).then(hideWithSnap).catch(function () {
                hideWithSnap(null);
            });
        }

        function restoreChatAfterDrawingGuess(sameWindowFallbackRestoreFn) {
            drawingGuessHideGeneration += 1;
            drawingGuessHideActive = false;
            var snap = drawingGuessHiddenSnap;
            drawingGuessHiddenSnap = null;
            drawingGuessWasVisible = null;

            var W = getWindowBridge();
            if (!W || typeof W.show !== 'function') {
                if (isSameWindowChat()) {
                    if (typeof sameWindowFallbackRestoreFn === 'function') {
                        sameWindowFallbackRestoreFn();
                    }
                } else {
                    restoreStandaloneAfterGame();
                }
                return;
            }
            if (
                typeof W.setCompactChatBallTemporarilyHidden === 'function'
                && (!isSameWindowChat() || drawingGuessBallHidden)
            ) {
                W.setCompactChatBallTemporarilyHidden(false);
            }
            drawingGuessBallHidden = false;
            if (snap && snap.wasVisible) {
                var visibilityBeforeShow = getVisibilitySnapshot();
                drawingGuessPendingShow = { epoch: visibilityBeforeShow.epoch };
                W.show();
            }
            if (!snap) return;
            // Same-window desktop remembers view position while hidden; only write bounds back on standalone windows.
            if (snap.bounds && typeof W.setBounds === 'function' && !isSameWindowChat()) {
                W.setBounds(snap.bounds.x, snap.bounds.y, snap.bounds.width, snap.bounds.height);
            }
        }

        function cancelLegacyPreviewHiddenWatch() {
            if (previewHiddenTimer) {
                try { targetWindow.clearTimeout(previewHiddenTimer); } catch (_) {}
                previewHiddenTimer = 0;
            }
        }

        // Quadrant 3 fallback (New Main Repo + Legacy Desktop Shell pre-PC-PR-3):
        // Old same-window shells emit no STATE_SNAPSHOT when hiding the chat.
        // Strictly a no-op with ZERO timers whenever snapshot-driven protocol v1 is active.
        function watchSameWindowPreviewHidden(onHidden) {
            cancelLegacyPreviewHiddenWatch();
            if (destroyed || isAuthoritativeSnapshotMode() || !isSameWindowChat() || typeof onHidden !== 'function') {
                return function () {};
            }
            var initialBridge = getWindowBridge();
            if (!initialBridge || typeof initialBridge.isIdleTargetAvailable !== 'function') {
                return function () {};
            }
            var active = true;
            function pollOnce() {
                previewHiddenTimer = 0;
                if (!active || destroyed || isAuthoritativeSnapshotMode()) return;
                var W = getWindowBridge();
                if (!W || typeof W.isIdleTargetAvailable !== 'function') {
                    active = false;
                    return;
                }
                var available = true;
                try { available = W.isIdleTargetAvailable() !== false; } catch (_) { available = true; }
                if (!available) {
                    active = false;
                    onHidden();
                    return;
                }
                previewHiddenTimer = targetWindow.setTimeout(pollOnce, LEGACY_PREVIEW_HIDDEN_CHECK_MS);
            }
            pollOnce();
            return function cancelWatch() {
                active = false;
                cancelLegacyPreviewHiddenWatch();
            };
        }

        // Single isolated legacy window-bounds reader (Appendix #8).
        // Never used when protocol v1 `getGeometry()` is available or on same-window hosts.
        function readLegacyStandaloneWindowBounds() {
            var x = Number(targetWindow && targetWindow.screenX);
            var y = Number(targetWindow && targetWindow.screenY);
            if (!Number.isFinite(x)) x = Number(targetWindow && targetWindow.screenLeft);
            if (!Number.isFinite(y)) y = Number(targetWindow && targetWindow.screenTop);
            var width = Number(targetWindow && targetWindow.outerWidth);
            var height = Number(targetWindow && targetWindow.outerHeight);
            return {
                x: Number.isFinite(x) ? x : 0,
                y: Number.isFinite(y) ? y : 0,
                width: Number.isFinite(width) && width > 0 ? width : 0,
                height: Number.isFinite(height) && height > 0 ? height : 0
            };
        }

        function getFallbackWindowOrigin(options) {
            var originOpts = options && typeof options === 'object' ? options : {};
            var proto = getProtocol();
            if (proto && typeof proto.getGeometry === 'function') {
                var geo = null;
                try { geo = proto.getGeometry(); } catch (_) { geo = null; }
                if (geo && geo.bounds && Number.isFinite(Number(geo.bounds.x)) && Number.isFinite(Number(geo.bounds.y))) {
                    return { x: Number(geo.bounds.x), y: Number(geo.bounds.y) };
                }
            }
            if (isSameWindowChat()) {
                return { x: 0, y: 0 };
            }
            if (!originOpts.allowBrowserFallback && !shouldInstallLegacyWorkAreaClamp() && !isLegacyDesktopActive()) {
                return { x: 0, y: 0 };
            }
            var fallback = readLegacyStandaloneWindowBounds();
            return { x: fallback.x, y: fallback.y };
        }

        function checkBoundsAndSnap() {
            if (destroyed || bouncing || standaloneAnimating) return;
            var W = getWindowBridge();
            if (!W || typeof W.getWorkArea !== 'function' || typeof W.setBounds !== 'function') return;
            var legacyBounds = readLegacyStandaloneWindowBounds();
            var bx = legacyBounds.x;
            var by = legacyBounds.y;
            var bw = legacyBounds.width;
            var bh = legacyBounds.height;

            Promise.resolve(W.getWorkArea()).then(function (wa) {
                if (destroyed || !wa || bouncing || standaloneAnimating) return;
                var tx = Math.max(wa.x, Math.min(wa.x + wa.width - bw, bx));
                var ty = Math.max(wa.y, Math.min(wa.y + wa.height - bh, by));
                if (tx === bx && ty === by) return;

                if (bounceAnimId && typeof targetWindow.cancelAnimationFrame === 'function') {
                    targetWindow.cancelAnimationFrame(bounceAnimId);
                    bounceAnimId = 0;
                }
                bouncing = true;
                var startX = bx;
                var startY = by;
                var perf = targetWindow.performance && typeof targetWindow.performance.now === 'function'
                    ? targetWindow.performance
                    : { now: function () { return Date.now(); } };
                var startTime = perf.now();

                function step(now) {
                    if (destroyed) {
                        bounceAnimId = 0;
                        bouncing = false;
                        return;
                    }
                    var elapsed = now - startTime;
                    var progress = Math.min(elapsed / LEGACY_BOUNCE_DURATION_MS, 1);
                    var ease = 1 - Math.pow(1 - progress, 3);
                    var cx = Math.round(startX + (tx - startX) * ease);
                    var cy = Math.round(startY + (ty - startY) * ease);
                    W.setBounds(cx, cy, bw, bh);
                    if (progress < 1) {
                        bounceAnimId = targetWindow.requestAnimationFrame(step);
                    } else {
                        bounceAnimId = 0;
                        bouncing = false;
                    }
                }
                bounceAnimId = targetWindow.requestAnimationFrame(step);
            }).catch(function () {});
        }

        function startLegacyWorkAreaClampWatcher() {
            if (boundsPollInterval || !shouldInstallLegacyWorkAreaClamp()) return false;
            var initialBounds = readLegacyStandaloneWindowBounds();
            var lastX = initialBounds.x;
            var lastY = initialBounds.y;
            var wasMoving = false;
            var stableFrames = 0;

            boundsPollInterval = targetWindow.setInterval(function () {
                var currentBounds = readLegacyStandaloneWindowBounds();
                if (destroyed || bouncing || standaloneAnimating) {
                    lastX = currentBounds.x;
                    lastY = currentBounds.y;
                    wasMoving = false;
                    stableFrames = 0;
                    return;
                }
                var cx = currentBounds.x;
                var cy = currentBounds.y;
                if (cx !== lastX || cy !== lastY) {
                    wasMoving = true;
                    stableFrames = 0;
                    lastX = cx;
                    lastY = cy;
                } else if (wasMoving) {
                    stableFrames += 1;
                    if (stableFrames >= 3) {
                        wasMoving = false;
                        stableFrames = 0;
                        checkBoundsAndSnap();
                    }
                }
            }, LEGACY_BOUNDS_POLL_MS);
            return true;
        }

        function init() {
            if (initialized || destroyed) return false;
            initialized = true;
            if (!isLegacyDesktopActive() && !shouldInstallLegacyWorkAreaClamp()) {
                return false;
            }
            if (targetDocument && typeof targetDocument.addEventListener === 'function') {
                targetDocument.addEventListener('visibilitychange', onVisibilityChange);
            }
            startLegacyWorkAreaClampWatcher();
            return true;
        }

        function destroy() {
            if (destroyed) return;
            destroyed = true;
            cancelAvailabilityRestoreTimer();
            cancelLegacyPreviewHiddenWatch();
            if (standaloneRestoreTimer) {
                try { targetWindow.clearTimeout(standaloneRestoreTimer); } catch (_) {}
                standaloneRestoreTimer = 0;
            }
            standalonePendingRestoreBounds = null;
            setStandaloneCollapsedShellClass(false);
            if (boundsPollInterval) {
                try { targetWindow.clearInterval(boundsPollInterval); } catch (_) {}
                boundsPollInterval = 0;
            }
            if (bounceAnimId && typeof targetWindow.cancelAnimationFrame === 'function') {
                try { targetWindow.cancelAnimationFrame(bounceAnimId); } catch (_) {}
                bounceAnimId = 0;
            }
            if (targetDocument && typeof targetDocument.removeEventListener === 'function') {
                targetDocument.removeEventListener('visibilitychange', onVisibilityChange);
            }
        }

        return {
            isActive: isLegacyDesktopActive,
            isWorkAreaClampActive: function () { return !!boundsPollInterval; },
            isStandaloneCollapsedOrAnimating: function () { return standaloneCollapsed || standaloneAnimating; },
            isDrawingGuessHideActive: function () { return drawingGuessHideActive; },
            getDrawingGuessHiddenSnap: function () { return drawingGuessHiddenSnap ? Object.assign({}, drawingGuessHiddenSnap) : null; },
            getVisibilitySnapshot: getVisibilitySnapshot,
            isIdleTargetAvailable: isIdleTargetAvailable,
            scheduleRestoreWhenAvailable: scheduleRestoreWhenAvailable,
            cancelAvailabilityRestoreTimer: cancelAvailabilityRestoreTimer,
            watchSameWindowPreviewHidden: watchSameWindowPreviewHidden,
            cancelLegacyPreviewHiddenWatch: cancelLegacyPreviewHiddenWatch,
            getFallbackWindowOrigin: getFallbackWindowOrigin,
            collapseStandaloneForGame: collapseStandaloneForGame,
            restoreStandaloneAfterGame: restoreStandaloneAfterGame,
            hideChatForDrawingGuess: hideChatForDrawingGuess,
            restoreChatAfterDrawingGuess: restoreChatAfterDrawingGuess,
            checkBoundsAndSnap: checkBoundsAndSnap,
            init: init,
            destroy: destroy
        };
    }

    I.createLegacyDesktopShim = createLegacyDesktopShim;
    I.legacyDesktopShim = createLegacyDesktopShim();
    window.nekoLegacyDesktopShim = I.legacyDesktopShim;
})();
