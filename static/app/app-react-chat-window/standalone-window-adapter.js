/**
 * app-react-chat-window/standalone-window-adapter.js
 * Standalone Electron chat window min-height adapter (migrated from legacy
 * `templates/chat.html` L792-880 `__nekoChatMinH` + `syncWindowToMinH`).
 *
 * Contract:
 * - Strictly active ONLY for standalone Electron chat windows
 *   (`hostKind === 'standalone'`), never for same-window hosted views
 *   (`hostKind !== 'standalone'`) or pure Web pages.
 * - Preserves `ELECTRON_COLLAPSED_MAX_SIZE = 90` so native 88x88 collapsed
 *   `/chat_full` windows are never misidentified as expanded windows on reload.
 * - Routes bounds adjustments through protocol v1 `request-bounds` when
 *   `supportsSurfaceSnapshot === true`, falling back cleanly to legacy
 *   `window.nekoChatWindow.getBounds()` / `.setBounds()` on older desktop shells.
 *
 * Classic global script; loaded after same-window-host.js and before
 * resize-drag-and-api.js (listed in parts-manifest.json).
 */
(function () {
    'use strict';

    window.reactChatWindowHost = window.reactChatWindowHost || {};
    var I = window.__appReactChatWindowParts || (window.__appReactChatWindowParts = {});

    // NEKO-PC full collapse lands at 88x88; keep 2px DWM/DPI rounding margin.
    // Must not reuse BALL + 4 (87), otherwise reload misidentifies a real 88px ball
    // as an expanded window and stretches it.
    var ELECTRON_COLLAPSED_MAX_SIZE = 90;
    var MIN_H_BASE = 200;
    var MIN_H_GALGAME = 385;
    var MIN_H_ATTACHMENTS = 385;
    var MIN_H_GALGAME_ATTACHMENTS = 495;

    function createStandaloneWindowAdapter(config) {
        var opts = config && typeof config === 'object' ? config : {};
        var targetWindow = opts.window || window;
        var targetDocument = opts.document || (targetWindow && targetWindow.document) || document;
        var initialized = false;
        var destroyed = false;

        function getProtocol() {
            return opts.surfaceProtocol || I.surfaceProtocol || (targetWindow && targetWindow.nekoChatSurfaceProtocol) || null;
        }

        function getMachine() {
            return opts.shellStateMachine || I.shellStateMachine || null;
        }

        function getLegacyShim() {
            return opts.legacyDesktopShim || I.legacyDesktopShim || null;
        }

        function getLegacyWindowBridge() {
            try {
                return targetWindow && targetWindow.nekoChatWindow ? targetWindow.nekoChatWindow : null;
            } catch (_) {
                return null;
            }
        }

        function hasElectronChatBridge() {
            var proto = getProtocol();
            if (proto && typeof proto.isSnapshotDriven === 'function' && proto.isSnapshotDriven()) {
                return true;
            }
            return !!getLegacyWindowBridge();
        }

        function isSameWindowHostedView() {
            var proto = getProtocol();
            if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
                var hostKind = typeof proto.getHostKind === 'function' ? proto.getHostKind() : null;
                if (hostKind !== null) {
                    return hostKind !== 'standalone';
                }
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

        function isStandaloneElectronWindow() {
            if (isElectronPetHost()) return false;
            if (!hasElectronChatBridge()) return false;
            var proto = getProtocol();
            if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
                var hostKind = proto.getHostKind();
                if (hostKind !== null) {
                    return hostKind === 'standalone';
                }
            }
            return !isSameWindowHostedView();
        }

        function isGalgameModeOn() {
            var body = targetDocument && targetDocument.body;
            return !!(body && body.classList && body.classList.contains('galgame-mode-enabled'));
        }

        function hasComposerAttachments() {
            var body = targetDocument && targetDocument.body;
            return !!(body && body.classList && body.classList.contains('composer-has-attachments'));
        }

        function currentMinH() {
            var gal = isGalgameModeOn();
            var att = hasComposerAttachments();
            if (gal && att) return MIN_H_GALGAME_ATTACHMENTS;
            if (gal) return MIN_H_GALGAME;
            if (att) return MIN_H_ATTACHMENTS;
            return MIN_H_BASE;
        }

        function isReactElectronCollapsed() {
            var shell = targetDocument && typeof targetDocument.getElementById === 'function'
                ? targetDocument.getElementById('react-chat-window-shell')
                : null;
            if (shell && shell.classList && (
                shell.classList.contains('neko-e-collapsed')
                || shell.classList.contains('neko-e-animating')
                || shell.classList.contains('is-minimized')
                || shell.classList.contains('is-collapsing')
                || shell.classList.contains('is-expanding')
            )) {
                return true;
            }
            var machine = getMachine();
            if (machine && typeof machine.isMinimized === 'function' && machine.isMinimized()) {
                return true;
            }
            var legacyShim = getLegacyShim();
            if (legacyShim && typeof legacyShim.isStandaloneCollapsedOrAnimating === 'function' && legacyShim.isStandaloneCollapsedOrAnimating()) {
                return true;
            }
            return false;
        }

        function applyLegacyMinHBounds(fallbackMinH) {
            var W = getLegacyWindowBridge();
            if (!W || typeof W.getBounds !== 'function' || typeof W.setBounds !== 'function') return;
            try {
                Promise.resolve(W.getBounds()).then(function (b) {
                    if (destroyed || !b) return;
                    if (!isStandaloneElectronWindow()) return;
                    if (isReactElectronCollapsed()) return;
                    var targetMinH = Number.isFinite(Number(fallbackMinH)) ? Number(fallbackMinH) : currentMinH();
                    if (b.width <= ELECTRON_COLLAPSED_MAX_SIZE && b.height <= ELECTRON_COLLAPSED_MAX_SIZE) return;
                    if (b.height >= targetMinH) return;
                    W.setBounds(b.x, b.y, b.width, targetMinH);
                }).catch(function () {});
            } catch (_) {}
        }

        function syncWindowToMinH() {
            if (destroyed) return;
            if (!isStandaloneElectronWindow()) return;
            if (isReactElectronCollapsed()) return;

            var minH = currentMinH();
            var proto = getProtocol();
            if (proto && typeof proto.isSupported === 'function' && proto.isSupported()) {
                var geom = typeof proto.getGeometry === 'function' ? proto.getGeometry() : null;
                var b = geom && geom.bounds ? geom.bounds : null;
                if (!b) {
                    var snap = typeof proto.getLatestSnapshot === 'function' ? proto.getLatestSnapshot() : null;
                    b = snap && snap.bounds ? snap.bounds : null;
                }
                if (!b) return;
                if (isReactElectronCollapsed()) return;
                if (b.width <= ELECTRON_COLLAPSED_MAX_SIZE && b.height <= ELECTRON_COLLAPSED_MAX_SIZE) return;
                if (b.height >= minH) return;
                Promise.resolve(proto.dispatchCommand({
                    kind: 'request-bounds',
                    bounds: {
                        x: b.x,
                        y: b.y,
                        width: b.width,
                        height: minH
                    },
                    clampToWorkArea: true,
                    reason: 'sync-window-min-height'
                })).then(function (reply) {
                    if (destroyed) return;
                    if (reply && reply.accepted === false && reply.reason === 'unsupported-sender-role') {
                        applyLegacyMinHBounds(currentMinH());
                    }
                }).catch(function () {});
                return;
            }

            applyLegacyMinHBounds(minH);
        }

        function init() {
            if (initialized || destroyed || isElectronPetHost()) return false;
            if (!hasElectronChatBridge()) return false;
            initialized = true;

            try {
                Object.defineProperty(targetWindow, '__nekoChatMinH', {
                    get: currentMinH,
                    configurable: true
                });
            } catch (_) {}

            if (targetWindow && typeof targetWindow.addEventListener === 'function') {
                targetWindow.addEventListener('react-chat-window:galgame-mode-change', syncWindowToMinH);
                targetWindow.addEventListener('react-chat-window:composer-attachments-change', syncWindowToMinH);
            }
            return true;
        }

        function destroy() {
            if (destroyed) return;
            destroyed = true;
            if (initialized && targetWindow && typeof targetWindow.removeEventListener === 'function') {
                targetWindow.removeEventListener('react-chat-window:galgame-mode-change', syncWindowToMinH);
                targetWindow.removeEventListener('react-chat-window:composer-attachments-change', syncWindowToMinH);
            }
        }

        return {
            ELECTRON_COLLAPSED_MAX_SIZE: ELECTRON_COLLAPSED_MAX_SIZE,
            currentMinH: currentMinH,
            isStandaloneElectronWindow: isStandaloneElectronWindow,
            isReactElectronCollapsed: isReactElectronCollapsed,
            syncWindowToMinH: syncWindowToMinH,
            init: init,
            destroy: destroy
        };
    }

    I.createStandaloneWindowAdapter = createStandaloneWindowAdapter;
    I.standaloneWindowAdapter = createStandaloneWindowAdapter();
    window.nekoStandaloneWindowAdapter = I.standaloneWindowAdapter;
})();
