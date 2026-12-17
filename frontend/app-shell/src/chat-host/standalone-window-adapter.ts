/**
 * frontend/app-shell/src/chat-host/standalone-window-adapter.ts
 * Standalone Electron chat window min-height adapter (migrated from
 * `static/app/app-react-chat-window/standalone-window-adapter.js`).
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
 * Strictly zero top-level side effects: `I.standaloneWindowAdapter` and
 * `window.nekoStandaloneWindowAdapter` are attached only when
 * `initStandaloneWindowAdapter()` runs.
 */

/* eslint-disable @typescript-eslint/no-explicit-any */

// NEKO-PC full collapse lands at 88x88; keep 2px DWM/DPI rounding margin.
// Must not reuse BALL + 4 (87), otherwise reload misidentifies a real 88px ball
// as an expanded window and stretches it.
export const ELECTRON_COLLAPSED_MAX_SIZE = 90;
const MIN_H_BASE = 200;
const MIN_H_GALGAME = 385;
const MIN_H_ATTACHMENTS = 385;
const MIN_H_GALGAME_ATTACHMENTS = 495;

export interface StandaloneWindowAdapterConfig {
    window?: any;
    document?: any;
    parts?: Record<string, any>;
    surfaceProtocol?: any;
    shellStateMachine?: any;
    legacyDesktopShim?: any;
}

export interface StandaloneWindowAdapterApi {
    ELECTRON_COLLAPSED_MAX_SIZE: number;
    currentMinH: () => number;
    isStandaloneElectronWindow: () => boolean;
    isReactElectronCollapsed: () => boolean;
    syncWindowToMinH: () => void;
    init: () => boolean;
    destroy: () => void;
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

export function createStandaloneWindowAdapter(
    config?: StandaloneWindowAdapterConfig,
): StandaloneWindowAdapterApi {
    const opts = config && typeof config === 'object' ? config : {};
    const targetWindow: any = opts.window || getDefaultWindow();
    const targetDocument: any = opts.document || getDefaultDocument(targetWindow);
    const I: Record<string, any> = getPartsBag(targetWindow, opts.parts);
    let initialized = false;
    let destroyed = false;

    function getProtocol(): any {
        return opts.surfaceProtocol || I.surfaceProtocol || (targetWindow && targetWindow.nekoChatSurfaceProtocol) || null;
    }

    function getMachine(): any {
        return opts.shellStateMachine || I.shellStateMachine || null;
    }

    function getLegacyShim(): any {
        return opts.legacyDesktopShim || I.legacyDesktopShim || null;
    }

    function getLegacyWindowBridge(): any {
        try {
            return targetWindow && targetWindow.nekoChatWindow ? targetWindow.nekoChatWindow : null;
        } catch (_) {
            return null;
        }
    }

    function hasElectronChatBridge(): boolean {
        const proto = getProtocol();
        if (proto && typeof proto.isSnapshotDriven === 'function' && proto.isSnapshotDriven()) {
            return true;
        }
        return !!getLegacyWindowBridge();
    }

    function isSameWindowHostedView(): boolean {
        const proto = getProtocol();
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            const hostKind = typeof proto.getHostKind === 'function' ? proto.getHostKind() : null;
            if (hostKind !== null) {
                return hostKind !== 'standalone';
            }
        }
        if (typeof I.isSameWindowChatHost === 'function') {
            return !!I.isSameWindowChatHost();
        }
        try {
            const flag = targetWindow && targetWindow.__NEKO_SAME_WINDOW_CHAT__;
            return !!(flag && flag.enabled === true);
        } catch (_) {
            return false;
        }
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

    function isStandaloneElectronWindow(): boolean {
        if (isElectronPetHost()) return false;
        if (!hasElectronChatBridge()) return false;
        const proto = getProtocol();
        if (proto && typeof proto.hasAuthoritativeSnapshot === 'function' && proto.hasAuthoritativeSnapshot()) {
            const hostKind = proto.getHostKind();
            if (hostKind !== null) {
                return hostKind === 'standalone';
            }
        }
        return !isSameWindowHostedView();
    }

    function isGalgameModeOn(): boolean {
        const body = targetDocument && targetDocument.body;
        return !!(body && body.classList && body.classList.contains('galgame-mode-enabled'));
    }

    function hasComposerAttachments(): boolean {
        const body = targetDocument && targetDocument.body;
        return !!(body && body.classList && body.classList.contains('composer-has-attachments'));
    }

    function currentMinH(): number {
        const gal = isGalgameModeOn();
        const att = hasComposerAttachments();
        if (gal && att) return MIN_H_GALGAME_ATTACHMENTS;
        if (gal) return MIN_H_GALGAME;
        if (att) return MIN_H_ATTACHMENTS;
        return MIN_H_BASE;
    }

    function isReactElectronCollapsed(): boolean {
        const shell = targetDocument && typeof targetDocument.getElementById === 'function'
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
        const machine = getMachine();
        if (machine && typeof machine.isMinimized === 'function' && machine.isMinimized()) {
            return true;
        }
        const legacyShim = getLegacyShim();
        if (legacyShim && typeof legacyShim.isStandaloneCollapsedOrAnimating === 'function' && legacyShim.isStandaloneCollapsedOrAnimating()) {
            return true;
        }
        return false;
    }

    function applyLegacyMinHBounds(fallbackMinH: number): void {
        const W = getLegacyWindowBridge();
        if (!W || typeof W.getBounds !== 'function' || typeof W.setBounds !== 'function') return;
        try {
            Promise.resolve(W.getBounds()).then(function (b: any) {
                if (destroyed || !b) return;
                if (!isStandaloneElectronWindow()) return;
                if (isReactElectronCollapsed()) return;
                const targetMinH = Number.isFinite(Number(fallbackMinH)) ? Number(fallbackMinH) : currentMinH();
                if (b.width <= ELECTRON_COLLAPSED_MAX_SIZE && b.height <= ELECTRON_COLLAPSED_MAX_SIZE) return;
                if (b.height >= targetMinH) return;
                W.setBounds(b.x, b.y, b.width, targetMinH);
            }).catch(function () {});
        } catch (_) {}
    }

    function syncWindowToMinH(): void {
        if (destroyed) return;
        if (!isStandaloneElectronWindow()) return;
        if (isReactElectronCollapsed()) return;

        const minH = currentMinH();
        const proto = getProtocol();
        if (proto && typeof proto.isSupported === 'function' && proto.isSupported()) {
            const geom = typeof proto.getGeometry === 'function' ? proto.getGeometry() : null;
            let b = geom && geom.bounds ? geom.bounds : null;
            if (!b) {
                const snap = typeof proto.getLatestSnapshot === 'function' ? proto.getLatestSnapshot() : null;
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
                    height: minH,
                },
                clampToWorkArea: true,
                reason: 'sync-window-min-height',
            })).then(function (reply: any) {
                if (destroyed) return;
                if (reply && reply.accepted === false && reply.reason === 'unsupported-sender-role') {
                    applyLegacyMinHBounds(currentMinH());
                }
            }).catch(function () {});
            return;
        }

        applyLegacyMinHBounds(minH);
    }

    function init(): boolean {
        if (initialized || destroyed || isElectronPetHost()) return false;
        if (!hasElectronChatBridge()) return false;
        initialized = true;

        try {
            Object.defineProperty(targetWindow, '__nekoChatMinH', {
                get: currentMinH,
                configurable: true,
            });
        } catch (_) {}

        if (targetWindow && typeof targetWindow.addEventListener === 'function') {
            targetWindow.addEventListener('react-chat-window:galgame-mode-change', syncWindowToMinH);
            targetWindow.addEventListener('react-chat-window:composer-attachments-change', syncWindowToMinH);
        }
        return true;
    }

    function destroy(): void {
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
        destroy: destroy,
    };
}

export function initStandaloneWindowAdapter(
    targetWindow?: any,
    targetDocument?: any,
): StandaloneWindowAdapterApi {
    const w = targetWindow || getDefaultWindow();
    const doc = targetDocument || getDefaultDocument(w);
    w.reactChatWindowHost = w.reactChatWindowHost || {};
    const I = getPartsBag(w);

    const boundCreate = function (config?: StandaloneWindowAdapterConfig): StandaloneWindowAdapterApi {
        const merged: StandaloneWindowAdapterConfig = Object.assign(
            { window: w, document: doc, parts: I },
            config && typeof config === 'object' ? config : {},
        );
        return createStandaloneWindowAdapter(merged);
    };

    I.createStandaloneWindowAdapter = boundCreate;
    I.standaloneWindowAdapter = boundCreate();
    w.nekoStandaloneWindowAdapter = I.standaloneWindowAdapter;
    return I.standaloneWindowAdapter;
}
