/**
 * Shared Avatar Pointer-Events Gate & 3D Floating-UI Dirty-Flag Anchor
 *
 * Exposes two global singletons on `window`:
 *
 * 1. `window.NekoPointerGate`
 *    Declarative, multi-source pointer-events suppression state machine.
 *    Replaces mutually clobbering inline `style.pointerEvents = 'auto'` /
 *    `style.setProperty('pointer-events', 'none', 'important')` /
 *    `style.removeProperty('pointer-events')` writes across drag, peek,
 *    tutorial, overlay overlap, side-panel transitions, and goodbye/return.
 *
 *    Invariants:
 *    - `html, body { pointer-events: none; }` remains the desktop pet
 *      click-through floor; interactive controls opt in via static CSS
 *      (`pointer-events: auto;`), never via inline `style.pointerEvents = 'auto'`.
 *    - Page-level scopes (`acquireScope` / `releaseScope`) are reference-counted
 *      per `(root, scopeClass, reason)` token so overlapping callers never
 *      prematurely drop a body class.
 *    - Element-level blocks (`blockElement` / `unblockElement` / `setElementBlocked`)
 *      maintain canonical sorted reason tokens in `data-neko-pe-reasons` and set
 *      `data-neko-pe-blocked="true"` iff the token set is non-empty. Clearing all
 *      tokens removes both attributes so the element falls back cleanly to static
 *      CSS `pointer-events: auto`.
 *
 * 2. `window.NekoAvatar3DUIAnchor`
 *    Unified dirty-flag floating toolbar & lock-icon anchoring controller shared
 *    symmetrically by VRM (`static/vrm/vrm-ui-buttons.js`) and MMD
 *    (`static/mmd/mmd-ui-buttons.js`).
 *
 *    Invariants:
 *    - Event-driven wake (`resize`, `visualViewport.resize`,
 *      `electron-display-changed`, `neko:popup-visibility-changed`,
 *      `neko-avatar-overlay-visibility-changed`, `neko-avatar-popup-*`,
 *      `neko:yui-guide-floating-toolbar-suppression-change`, pointer/wheel/touch,
 *      and lightweight `MutationObserver` hooks) combined with a pure-math
 *      transform signature and >0.5px projection/lerp delta threshold.
 *    - Steady-state (stationary, settled) ticks execute 0 `getBoundingClientRect()`,
 *      0 `getComputedStyle()`, and 0 inline style writes, then go dormant until
 *      the next wake event or `markDirty()` call.
 *    - Active transition/drag/lerp frames schedule via
 *      `window.nekoFramePacing.requestPacedFrame` (or backend `_idleTickMode` /
 *      `_idleTickFps` timer on non-Pet pages) without chaining an extra rAF inside
 *      timer callbacks.
 */
(function () {
    'use strict';

    const BLOCKED_ATTR = 'data-neko-pe-blocked';
    const REASONS_ATTR = 'data-neko-pe-reasons';

    // =========================================================================
    // Part 1: window.NekoPointerGate
    // =========================================================================

    if (!window.NekoPointerGate) {
        const rootScopeMap = new WeakMap();
        const fallbackScopeMap = new Map();

        function normalizeToken(raw, fallback) {
            const text = raw === undefined || raw === null ? '' : String(raw).trim();
            if (!text) return fallback;
            const collapsed = text.replace(/\s+/g, '-');
            return collapsed || fallback;
        }

        function resolveScopeRoot(root) {
            if (root && root.classList) return root;
            if (typeof document !== 'undefined' && document.body && document.body.classList) {
                return document.body;
            }
            return null;
        }

        function getScopeTable(root) {
            if (!root || typeof root !== 'object') return fallbackScopeMap;
            let table = rootScopeMap.get(root);
            if (!table) {
                table = new Map();
                rootScopeMap.set(root, table);
            }
            return table;
        }

        function acquireScope(scopeClass, reason, root) {
            const cls = normalizeToken(scopeClass, '');
            if (!cls) return false;
            const token = normalizeToken(reason, 'default');
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            let reasons = table.get(cls);
            if (!reasons) {
                reasons = new Set();
                table.set(cls, reasons);
            }
            reasons.add(token);
            if (target && target.classList && !target.classList.contains(cls)) {
                target.classList.add(cls);
            }
            return true;
        }

        function releaseScope(scopeClass, reason, root) {
            const cls = normalizeToken(scopeClass, '');
            if (!cls) return false;
            const token = normalizeToken(reason, 'default');
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            const reasons = table.get(cls);
            if (reasons) {
                reasons.delete(token);
                if (reasons.size > 0) {
                    if (target && target.classList && !target.classList.contains(cls)) {
                        target.classList.add(cls);
                    }
                    return true;
                }
                table.delete(cls);
            }
            if (target && target.classList && target.classList.contains(cls)) {
                target.classList.remove(cls);
            }
            return false;
        }

        function hasScope(scopeClass, root) {
            const cls = normalizeToken(scopeClass, '');
            if (!cls) return false;
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            const reasons = table.get(cls);
            if (reasons && reasons.size > 0) return true;
            return !!(target && target.classList && target.classList.contains(cls));
        }

        function getScopeReasons(scopeClass, root) {
            const cls = normalizeToken(scopeClass, '');
            if (!cls) return [];
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            const reasons = table.get(cls);
            return reasons ? Array.from(reasons).sort() : [];
        }

        function clearScope(scopeClass, root) {
            const cls = normalizeToken(scopeClass, '');
            if (!cls) return;
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            table.delete(cls);
            if (target && target.classList && target.classList.contains(cls)) {
                target.classList.remove(cls);
            }
        }

        function resetAllScopes(root) {
            const target = resolveScopeRoot(root);
            const table = getScopeTable(target);
            table.forEach((_, cls) => {
                if (target && target.classList && target.classList.contains(cls)) {
                    target.classList.remove(cls);
                }
            });
            table.clear();
        }

        function readElementReasons(el) {
            const reasons = new Set();
            if (!el || typeof el.getAttribute !== 'function') return reasons;
            const raw = el.getAttribute(REASONS_ATTR);
            if (!raw) return reasons;
            const parts = String(raw).trim().split(/\s+/);
            for (let i = 0; i < parts.length; i++) {
                if (parts[i]) reasons.add(parts[i]);
            }
            return reasons;
        }

        function writeElementReasons(el, reasons) {
            if (!el) return false;
            if (reasons.size > 0) {
                const serialized = Array.from(reasons).sort().join(' ');
                if (el.getAttribute(REASONS_ATTR) !== serialized) {
                    el.setAttribute(REASONS_ATTR, serialized);
                }
                if (el.getAttribute(BLOCKED_ATTR) !== 'true') {
                    el.setAttribute(BLOCKED_ATTR, 'true');
                }
                return true;
            }
            if (typeof el.hasAttribute === 'function') {
                if (el.hasAttribute(REASONS_ATTR)) el.removeAttribute(REASONS_ATTR);
                if (el.hasAttribute(BLOCKED_ATTR)) el.removeAttribute(BLOCKED_ATTR);
            } else if (typeof el.removeAttribute === 'function') {
                el.removeAttribute(REASONS_ATTR);
                el.removeAttribute(BLOCKED_ATTR);
            }
            return false;
        }

        function maybeClearLegacyInlineNone(el, options) {
            if (!options || options.clearLegacyInlineNone !== true) return;
            if (!el || !el.style || typeof el.style.getPropertyValue !== 'function') return;
            const inlineValue = String(el.style.getPropertyValue('pointer-events') || '').trim().toLowerCase();
            if (inlineValue === 'none' && typeof el.style.removeProperty === 'function') {
                el.style.removeProperty('pointer-events');
            }
        }

        function downgradeImportantInlineAuto(el) {
            if (!el || !el.style) return;
            if (typeof el.style.getPropertyValue !== 'function' ||
                typeof el.style.getPropertyPriority !== 'function' ||
                typeof el.style.setProperty !== 'function') {
                return;
            }
            const inlineValue = String(el.style.getPropertyValue('pointer-events') || '').trim().toLowerCase();
            if (inlineValue === 'auto' && el.style.getPropertyPriority('pointer-events') === 'important') {
                el.style.setProperty('pointer-events', 'auto', '');
            }
        }

        function blockElement(el, reason) {
            if (!el || typeof el.setAttribute !== 'function') return false;
            downgradeImportantInlineAuto(el);
            const token = normalizeToken(reason, 'default');
            const reasons = readElementReasons(el);
            reasons.add(token);
            return writeElementReasons(el, reasons);
        }

        function unblockElement(el, reason, options) {
            if (!el || typeof el.removeAttribute !== 'function') return false;
            const token = normalizeToken(reason, 'default');
            const reasons = readElementReasons(el);
            reasons.delete(token);
            const stillBlocked = writeElementReasons(el, reasons);
            if (!stillBlocked) {
                maybeClearLegacyInlineNone(el, options);
            }
            return stillBlocked;
        }

        function setElementBlocked(el, reason, blocked, options) {
            return blocked
                ? blockElement(el, reason)
                : unblockElement(el, reason, options);
        }

        function isElementBlocked(el, reason) {
            if (!el || typeof el.getAttribute !== 'function') return false;
            const reasons = readElementReasons(el);
            if (reason !== undefined && reason !== null && String(reason).trim() !== '') {
                return reasons.has(normalizeToken(reason, 'default'));
            }
            return reasons.size > 0 || el.getAttribute(BLOCKED_ATTR) === 'true';
        }

        function getElementBlockReasons(el) {
            return Array.from(readElementReasons(el)).sort();
        }

        function clearElementBlocks(el, options) {
            if (!el || typeof el.removeAttribute !== 'function') return;
            writeElementReasons(el, new Set());
            maybeClearLegacyInlineNone(el, options);
        }

        window.NekoPointerGate = Object.freeze({
            BLOCKED_ATTR,
            REASONS_ATTR,
            acquireScope,
            releaseScope,
            hasScope,
            getScopeReasons,
            clearScope,
            resetAllScopes,
            blockElement,
            unblockElement,
            setElementBlocked,
            isElementBlocked,
            getElementBlockReasons,
            clearElementBlocks
        });
    }

    // =========================================================================
    // Part 2: window.NekoAvatar3DUIAnchor
    // =========================================================================

    if (!window.NekoAvatar3DUIAnchor) {
        const PROJECTION_DELTA_MIN_PX = 0.5;
        const LERP_FACTOR = 0.15;
        const MOBILE_UPDATE_INTERVAL_MS = 100;
        const MOUSE_STALE_MS = 1500;
        const MOUSE_STALE_WAKE_BUFFER_MS = 25;
        const POST_INTERACTION_SETTLE_MS = 700;
        const BASE_BUTTON_SIZE = 48;
        const BASE_BUTTON_GAP = 12;
        const BASE_LOCK_ICON_SIZE = 32;
        const HOVER_FADE_THRESHOLD_PX = 60;
        const STATIONARY_FADE_DELAY_MS = 1000;

        function setStyleIfChanged(el, prop, value) {
            if (!el || !el.style) return false;
            if (el.style[prop] === value) return false;
            el.style[prop] = value;
            return true;
        }

        function isMobileViewport() {
            return !!(typeof window.isMobileWidth === 'function' && window.isMobileWidth());
        }

        function isMobileDeviceEnv() {
            if (window.appUtils && typeof window.appUtils.isMobile === 'function' && window.appUtils.isMobile()) {
                return true;
            }
            return typeof navigator !== 'undefined' && /Mobi|Android|iPhone|iPad|iPod/i.test(navigator.userAgent || '');
        }

        function isFloatingToolbarSuppressed() {
            return !!(
                typeof window.isNekoYuiGuideFloatingToolbarSuppressed === 'function'
                && window.isNekoYuiGuideFloatingToolbarSuppressed()
            );
        }

        function rectsDifferMoreThan(a, b, thresholdPx) {
            if (!a || !b) return true;
            return (
                Math.abs(a.left - b.left) > thresholdPx ||
                Math.abs(a.right - b.right) > thresholdPx ||
                Math.abs(a.top - b.top) > thresholdPx ||
                Math.abs(a.bottom - b.bottom) > thresholdPx
            );
        }

        function pointInRect(x, y, rect, expandPx) {
            if (!rect) return false;
            const pad = Number(expandPx) || 0;
            return (
                x >= rect.left - pad &&
                x <= rect.right + pad &&
                y >= rect.top - pad &&
                y <= rect.bottom + pad
            );
        }

        function createController(config) {
            const manager = config.manager;
            const prefix = String(config.prefix || '').toLowerCase();
            const containerId = config.containerId || `${prefix}-floating-buttons`;
            const fadeContainerId = config.fadeContainerId || `${prefix}-container`;
            const getModelRoot = config.getModelRoot;
            const getLockIcon = config.getLockIcon;
            const isLockedFn = config.isLocked;
            const getVisibleButtonCount = config.getVisibleButtonCount;
            const getTickSource = config.getTickSource || (() => manager);
            const getMousePos = config.getMousePos;
            const getMousePosTs = config.getMousePosTs;
            const isButtonsHovered = config.isButtonsHovered;
            const shouldShowLockIcon = config.shouldShowLockIcon;
            const onMetricsUpdate = config.onMetricsUpdate;
            const onNearModelChange = config.onNearModelChange;
            const getNearModel = config.getNearModel;
            const enableHoverFade = config.enableHoverFade === true;
            const debugLabel = config.debugLabel || `${prefix.toUpperCase()} UI`;

            // Dirty flags & caches
            let stopped = false;
            let layoutDirty = true;
            let poseDirty = true;
            let mouseDirty = true;
            let overlayDirty = true;
            let stateDirty = true;
            let lerpActive = false;
            let pointerInteracting = false;
            let settleUntilTs = 0;
            let lastMobileUpdate = 0;

            let cancelScheduledFrame = null;
            let frameScheduled = false;
            let mouseStaleTimer = null;

            let cachedCanvasRect = null;
            let cachedModelBounds = null;
            let cachedVisibleBox = null;
            let cachedToolbarWidth = 70;
            let cachedToolbarHeight = 0;
            let cachedScale = 1;
            let cachedLockRect = null;
            let cachedToolbarRect = null;
            let cachedHasOpenOverlay = false;
            let cachedLockOverlapped = false;
            let lastOverlapCheckLockRect = null;
            let lastLockVisible = null;
            let lastTransformSig = null;

            // Cached DOM element references (re-resolved only when disconnected)
            let cachedButtonsContainer = null;
            let cachedFadeContainer = null;
            let fadeObserver = null;
            let buttonsObserver = null;
            let buttonsResizeObserver = null;
            let lastObservedToolbarWidth = 0;
            let lastObservedToolbarHeight = 0;
            let toolbarSizeStale = false;
            let lastPointerClientX = NaN;
            let lastPointerClientY = NaN;

            // Optional MMD locked-hover-fade state
            let ctrlFadeActive = false;
            let stationaryFadeActive = false;
            let isCtrlPressed = false;
            let hasEnteredHoverRange = false;
            let stationaryFadeTimer = null;

            const trackedListeners = [];

            function nowMs() {
                return (typeof performance !== 'undefined' && typeof performance.now === 'function')
                    ? performance.now()
                    : Date.now();
            }

            function getButtonsContainer() {
                if (cachedButtonsContainer && cachedButtonsContainer.isConnected) {
                    return cachedButtonsContainer;
                }
                cachedButtonsContainer = document.getElementById(containerId);
                attachButtonsObserver(cachedButtonsContainer);
                return cachedButtonsContainer;
            }

            function getFadeContainer() {
                if (cachedFadeContainer && cachedFadeContainer.isConnected) {
                    return cachedFadeContainer;
                }
                cachedFadeContainer = document.getElementById(fadeContainerId);
                attachFadeObserver(cachedFadeContainer);
                return cachedFadeContainer;
            }

            function attachFadeObserver(el) {
                if (fadeObserver) {
                    try { fadeObserver.disconnect(); } catch (_) {}
                    fadeObserver = null;
                }
                if (!el || typeof MutationObserver !== 'function') return;
                try {
                    fadeObserver = new MutationObserver(() => {
                        if (stopped) return;
                        markDirty('state');
                    });
                    fadeObserver.observe(el, { attributes: true, attributeFilter: ['style'] });
                } catch (_) {
                    fadeObserver = null;
                }
            }

            function attachButtonsObserver(el) {
                if (buttonsObserver) {
                    try { buttonsObserver.disconnect(); } catch (_) {}
                    buttonsObserver = null;
                }
                if (buttonsResizeObserver) {
                    try { buttonsResizeObserver.disconnect(); } catch (_) {}
                    buttonsResizeObserver = null;
                }
                lastObservedToolbarWidth = 0;
                lastObservedToolbarHeight = 0;
                if (!el) return;
                if (typeof MutationObserver === 'function') {
                    try {
                        buttonsObserver = new MutationObserver(() => {
                            if (stopped) return;
                            markDirty('state');
                        });
                        buttonsObserver.observe(el, { attributes: true, attributeFilter: ['data-in-tutorial'] });
                    } catch (_) {
                        buttonsObserver = null;
                    }
                }
                if (typeof ResizeObserver === 'function') {
                    const initialW = Number(el.offsetWidth) || (el._nkToolbarSize && Number(el._nkToolbarSize.width)) || 0;
                    const initialH = Number(el.offsetHeight) || (el._nkToolbarSize && Number(el._nkToolbarSize.height)) || 0;
                    if (initialW > 0 && initialH > 0) {
                        lastObservedToolbarWidth = initialW;
                        lastObservedToolbarHeight = initialH;
                    }
                    try {
                        buttonsResizeObserver = new ResizeObserver((entries) => {
                            if (stopped) return;
                            let nextW = Number(el.offsetWidth) || 0;
                            let nextH = Number(el.offsetHeight) || 0;
                            if ((!(nextW > 0) || !(nextH > 0)) && Array.isArray(entries) && entries.length > 0) {
                                const lastEntry = entries[entries.length - 1];
                                const rect = lastEntry && lastEntry.contentRect;
                                if (rect) {
                                    if (!(nextW > 0) && Number.isFinite(rect.width)) nextW = rect.width;
                                    if (!(nextH > 0) && Number.isFinite(rect.height)) nextH = rect.height;
                                }
                            }
                            if (!(nextW > 0) || !(nextH > 0)) return;
                            const hadMeasured = lastObservedToolbarWidth > 0 && lastObservedToolbarHeight > 0;
                            const sizeChanged = !hadMeasured
                                || Math.abs(nextW - lastObservedToolbarWidth) > PROJECTION_DELTA_MIN_PX
                                || Math.abs(nextH - lastObservedToolbarHeight) > PROJECTION_DELTA_MIN_PX;
                            if (!sizeChanged) return;
                            lastObservedToolbarWidth = nextW;
                            lastObservedToolbarHeight = nextH;
                            toolbarSizeStale = false;
                            el._nkToolbarSize = { width: nextW, height: nextH };
                            cachedToolbarRect = null;
                            markDirty('layout');
                        });
                        buttonsResizeObserver.observe(el);
                    } catch (_) {
                        buttonsResizeObserver = null;
                    }
                }
            }

            function clearStationaryFadeTimer() {
                if (stationaryFadeTimer !== null) {
                    clearTimeout(stationaryFadeTimer);
                    stationaryFadeTimer = null;
                }
            }

            function applyHoverFade(forceFade) {
                if (!enableHoverFade) return;
                const container = getFadeContainer();
                if (!container || !container.style) return;
                if (!container.style.transition || container.style.transition.indexOf('opacity') === -1) {
                    container.style.transition = 'opacity 0.3s ease';
                }
                let shouldFade = forceFade !== undefined ? forceFade : (ctrlFadeActive || stationaryFadeActive);
                if (window.lockedHoverFadeEnabled === false) shouldFade = false;
                const nextOpacity = shouldFade ? '0.12' : '1';
                if (setStyleIfChanged(container, 'opacity', nextOpacity)) {
                    stateDirty = true;
                }
            }

            if (enableHoverFade) {
                manager._setMmdLockedHoverFade = applyHoverFade;
            }

            function clearPendingFrame() {
                frameScheduled = false;
                if (typeof cancelScheduledFrame === 'function') {
                    try { cancelScheduledFrame(); } catch (_) {}
                    cancelScheduledFrame = null;
                }
                if (manager._uiLoopIdleTimeout) {
                    clearTimeout(manager._uiLoopIdleTimeout);
                    manager._uiLoopIdleTimeout = null;
                }
            }

            function scheduleNextFrame() {
                if (stopped) return;
                if (manager._uiUpdateLoopId === null || manager._uiUpdateLoopId === undefined) {
                    stop();
                    return;
                }
                if (frameScheduled) return;
                frameScheduled = true;

                const onFrame = () => {
                    frameScheduled = false;
                    cancelScheduledFrame = null;
                    manager._uiLoopIdleTimeout = null;
                    if (stopped) return;
                    if (manager._uiUpdateLoopId === null || manager._uiUpdateLoopId === undefined) {
                        stop();
                        return;
                    }
                    runTick(false);
                };

                const tickSource = getTickSource();
                const isBackendTimerMode = !!(tickSource && tickSource._idleTickMode === true);
                const pacing = window.nekoFramePacing;
                const hasPacedScheduler = !!(pacing && typeof pacing.requestPacedFrame === 'function');

                // Prefer nekoFramePacing.requestPacedFrame whenever available on Pet windows
                // or mocked environments; fall back to direct timer when backend is in idle
                // tick mode on non-Pet pages where nekoFramePacing is absent or inactive.
                if (hasPacedScheduler) {
                    const pacingTimerActive = typeof pacing.currentTimerTickFps === 'function'
                        ? pacing.currentTimerTickFps() != null
                        : true;
                    if (!isBackendTimerMode || pacingTimerActive) {
                        cancelScheduledFrame = pacing.requestPacedFrame(onFrame);
                        return;
                    }
                }

                if (isBackendTimerMode) {
                    const tickFps = Number(tickSource._idleTickFps) > 0 ? Number(tickSource._idleTickFps) : 30;
                    const timeoutId = setTimeout(onFrame, Math.max(4, Math.round(1000 / tickFps)));
                    manager._uiLoopIdleTimeout = timeoutId;
                    cancelScheduledFrame = () => {
                        clearTimeout(timeoutId);
                        if (manager._uiLoopIdleTimeout === timeoutId) {
                            manager._uiLoopIdleTimeout = null;
                        }
                    };
                    return;
                }

                const rafId = requestAnimationFrame(onFrame);
                manager._uiUpdateLoopId = rafId;
                cancelScheduledFrame = () => cancelAnimationFrame(rafId);
            }

            function scheduleMouseStaleWake() {
                if (stopped) return;
                if (mouseStaleTimer !== null) {
                    clearTimeout(mouseStaleTimer);
                    mouseStaleTimer = null;
                }
                const ts = getMousePosTs();
                if (!ts) return;
                const remaining = MOUSE_STALE_MS - (Date.now() - ts) + MOUSE_STALE_WAKE_BUFFER_MS;
                if (remaining <= 0) return;
                mouseStaleTimer = setTimeout(() => {
                    mouseStaleTimer = null;
                    if (stopped) return;
                    mouseDirty = true;
                    scheduleNextFrame();
                }, remaining);
            }

            function extendSettleWindow(durationMs) {
                const target = nowMs() + Math.max(0, Number(durationMs) || 0);
                if (target > settleUntilTs) settleUntilTs = target;
            }

            function markDirty(reason) {
                if (stopped) return;
                if (manager._uiUpdateLoopId === null || manager._uiUpdateLoopId === undefined) {
                    stop();
                    return;
                }
                const kind = reason || 'all';
                if (kind === 'layout') {
                    layoutDirty = true;
                    poseDirty = true;
                    overlayDirty = true;
                    stateDirty = true;
                    cachedCanvasRect = null;
                    cachedLockRect = null;
                } else if (kind === 'pose') {
                    poseDirty = true;
                    extendSettleWindow(POST_INTERACTION_SETTLE_MS);
                } else if (kind === 'mouse') {
                    mouseDirty = true;
                    scheduleMouseStaleWake();
                } else if (kind === 'overlay') {
                    overlayDirty = true;
                    stateDirty = true;
                } else if (kind === 'state') {
                    stateDirty = true;
                } else {
                    layoutDirty = true;
                    poseDirty = true;
                    mouseDirty = true;
                    overlayDirty = true;
                    stateDirty = true;
                    cachedCanvasRect = null;
                    cachedLockRect = null;
                    scheduleMouseStaleWake();
                }
                scheduleNextFrame();
            }

            function readTransformSignature(modelRoot, camera, buttonsContainer, fadeContainer) {
                const pos = modelRoot.position;
                const quat = modelRoot.quaternion;
                const scl = modelRoot.scale;
                const cPos = camera && camera.position;
                const cQuat = camera && camera.quaternion;
                return {
                    modelRoot,
                    mx: pos ? Number(pos.x) || 0 : 0,
                    my: pos ? Number(pos.y) || 0 : 0,
                    mz: pos ? Number(pos.z) || 0 : 0,
                    mqx: quat ? Number(quat.x) || 0 : 0,
                    mqy: quat ? Number(quat.y) || 0 : 0,
                    mqz: quat ? Number(quat.z) || 0 : 0,
                    mqw: quat ? Number(quat.w) || 0 : 0,
                    msx: scl ? Number(scl.x) || 1 : 1,
                    msy: scl ? Number(scl.y) || 1 : 1,
                    msz: scl ? Number(scl.z) || 1 : 1,
                    cx: cPos ? Number(cPos.x) || 0 : 0,
                    cy: cPos ? Number(cPos.y) || 0 : 0,
                    cz: cPos ? Number(cPos.z) || 0 : 0,
                    cqx: cQuat ? Number(cQuat.x) || 0 : 0,
                    cqy: cQuat ? Number(cQuat.y) || 0 : 0,
                    cqz: cQuat ? Number(cQuat.z) || 0 : 0,
                    cqw: cQuat ? Number(cQuat.w) || 0 : 0,
                    czoom: camera && Number.isFinite(camera.zoom) ? camera.zoom : 1,
                    cfov: camera && Number.isFinite(camera.fov) ? camera.fov : 0,
                    caspect: camera && Number.isFinite(camera.aspect) ? camera.aspect : 0,
                    winW: window.innerWidth || 0,
                    winH: window.innerHeight || 0,
                    isMobile: isMobileViewport(),
                    isLocked: !!isLockedFn(),
                    inReturn: !!manager._isInReturnState,
                    suppressed: isFloatingToolbarSuppressed(),
                    inTutorial: !!(
                        (buttonsContainer && buttonsContainer.dataset && buttonsContainer.dataset.inTutorial === 'true')
                        || window.isInTutorial === true
                    ),
                    hovered: !!isButtonsHovered(),
                    fadeOpacity: fadeContainer && fadeContainer.style ? String(fadeContainer.style.opacity || '') : '',
                    snap: !!manager._snapUIPosition,
                    mouseTs: Number(getMousePosTs()) || 0
                };
            }

            function diffTransformSignature(prev, next) {
                if (!prev) {
                    return { poseChanged: true, layoutChanged: true, stateChanged: true, mouseChanged: true };
                }
                const poseChanged = (
                    prev.modelRoot !== next.modelRoot ||
                    prev.mx !== next.mx || prev.my !== next.my || prev.mz !== next.mz ||
                    prev.mqx !== next.mqx || prev.mqy !== next.mqy || prev.mqz !== next.mqz || prev.mqw !== next.mqw ||
                    prev.msx !== next.msx || prev.msy !== next.msy || prev.msz !== next.msz ||
                    prev.cx !== next.cx || prev.cy !== next.cy || prev.cz !== next.cz ||
                    prev.cqx !== next.cqx || prev.cqy !== next.cqy || prev.cqz !== next.cqz || prev.cqw !== next.cqw ||
                    prev.czoom !== next.czoom || prev.cfov !== next.cfov || prev.caspect !== next.caspect
                );
                const layoutChanged = (
                    prev.winW !== next.winW ||
                    prev.winH !== next.winH ||
                    prev.isMobile !== next.isMobile
                );
                const stateChanged = (
                    prev.isLocked !== next.isLocked ||
                    prev.inReturn !== next.inReturn ||
                    prev.suppressed !== next.suppressed ||
                    prev.inTutorial !== next.inTutorial ||
                    prev.hovered !== next.hovered ||
                    prev.fadeOpacity !== next.fadeOpacity ||
                    prev.snap !== next.snap
                );
                const mouseChanged = prev.mouseTs !== next.mouseTs;
                return { poseChanged, layoutChanged, stateChanged, mouseChanged };
            }

            function computeHasOpenOverlay() {
                const popupUi = window.AvatarPopupUI || null;
                if (popupUi && typeof popupUi.hasVisibleOverlay === 'function') {
                    return !!popupUi.hasVisibleOverlay(prefix);
                }
                const nodes = document.querySelectorAll(
                    `[id^="${prefix}-popup-"], [data-neko-sidepanel-owner^="${prefix}-popup-"]`
                );
                for (let i = 0; i < nodes.length; i++) {
                    const el = nodes[i];
                    const style = window.getComputedStyle(el);
                    const opacity = Number.parseFloat(style.opacity || '1');
                    if (style.display === 'none' || style.visibility === 'hidden' || opacity <= 0) continue;
                    const rect = el.getBoundingClientRect();
                    if (rect.width > 0 && rect.height > 0 &&
                        rect.bottom > 0 && rect.right > 0 &&
                        rect.top < window.innerHeight && rect.left < window.innerWidth) {
                        return true;
                    }
                }
                return false;
            }

            function computeLockOverlapped(lockRect) {
                if (!lockRect) return false;
                const popupUi = window.AvatarPopupUI || null;
                if (popupUi && typeof popupUi.isRectOverlappedByVisibleOverlay === 'function') {
                    return !!popupUi.isRectOverlappedByVisibleOverlay(lockRect, prefix);
                }
                const nodes = document.querySelectorAll(
                    `[id^="${prefix}-popup-"], [data-neko-sidepanel-owner^="${prefix}-popup-"]`
                );
                for (let i = 0; i < nodes.length; i++) {
                    const element = nodes[i];
                    const style = window.getComputedStyle(element);
                    const computedOpacity = Number.parseFloat(style.opacity || '1');
                    const targetOpacity = Number.parseFloat(element.style.opacity || style.opacity || '1');
                    if (style.display === 'none' || style.visibility === 'hidden' ||
                        (computedOpacity <= 0 && targetOpacity <= 0)) {
                        continue;
                    }
                    const overlayRect = element.getBoundingClientRect();
                    if (lockRect.right > overlayRect.left && lockRect.left < overlayRect.right &&
                        lockRect.bottom > overlayRect.top && lockRect.top < overlayRect.bottom) {
                        return true;
                    }
                }
                return false;
            }

            function setLockPointerBlocked(lockIcon, reason, blocked, options) {
                if (!lockIcon) return;
                if (window.NekoPointerGate && typeof window.NekoPointerGate.setElementBlocked === 'function') {
                    window.NekoPointerGate.setElementBlocked(lockIcon, reason, blocked, options);
                    return;
                }
                if (blocked) {
                    if (typeof lockIcon.setAttribute === 'function') {
                        lockIcon.setAttribute(BLOCKED_ATTR, 'true');
                    }
                } else if (typeof lockIcon.removeAttribute === 'function') {
                    lockIcon.removeAttribute(BLOCKED_ATTR);
                }
            }

            function updateHoverFadeForMouse(mouse, mouseStale, isLocked, visibleBox) {
                if (!enableHoverFade) return;
                if (!isLocked) {
                    if (stationaryFadeTimer !== null || stationaryFadeActive || ctrlFadeActive) {
                        clearStationaryFadeTimer();
                        stationaryFadeActive = false;
                        ctrlFadeActive = false;
                        hasEnteredHoverRange = false;
                        applyHoverFade();
                    }
                    return;
                }
                if (isMobileDeviceEnv() || !mouse || mouseStale || !visibleBox) return;

                const lockIcon = getLockIcon();
                const buttonsContainer = getButtonsContainer();
                let isOverUi = false;
                if (lockIcon && lockIcon.style.display !== 'none' && cachedLockRect) {
                    if (pointInRect(mouse.x, mouse.y, cachedLockRect, 0)) {
                        isOverUi = true;
                    }
                }
                if (!isOverUi && buttonsContainer && buttonsContainer.style.display !== 'none' && cachedToolbarRect) {
                    if (pointInRect(mouse.x, mouse.y, cachedToolbarRect, 0)) {
                        isOverUi = true;
                    }
                }
                if (isOverUi) {
                    clearStationaryFadeTimer();
                    ctrlFadeActive = false;
                    stationaryFadeActive = false;
                    hasEnteredHoverRange = false;
                    applyHoverFade();
                }

                const dx = Math.max(visibleBox.screenLeft - mouse.x, 0, mouse.x - visibleBox.screenRight);
                const dy = Math.max(visibleBox.screenTop - mouse.y, 0, mouse.y - visibleBox.screenBottom);
                const distToModel = Math.sqrt(dx * dx + dy * dy);
                const isNearModel = distToModel < HOVER_FADE_THRESHOLD_PX;

                if (isNearModel && !isOverUi) {
                    if (!hasEnteredHoverRange) {
                        hasEnteredHoverRange = true;
                        if (stationaryFadeTimer === null && !stationaryFadeActive) {
                            stationaryFadeTimer = setTimeout(() => {
                                stationaryFadeTimer = null;
                                if (stopped) return;
                                stationaryFadeActive = true;
                                applyHoverFade();
                                markDirty('state');
                            }, STATIONARY_FADE_DELAY_MS);
                        }
                    }
                } else {
                    if (stationaryFadeTimer !== null || stationaryFadeActive) {
                        clearStationaryFadeTimer();
                        stationaryFadeActive = false;
                        applyHoverFade();
                    }
                    hasEnteredHoverRange = false;
                }

                ctrlFadeActive = isCtrlPressed && isNearModel && !isOverUi;
                applyHoverFade();
            }

            function hideDesktopUiWhenNoBounds(buttonsContainer, lockIcon) {
                if (buttonsContainer) {
                    setStyleIfChanged(buttonsContainer, 'display', 'none');
                    setStyleIfChanged(buttonsContainer, 'visibility', 'hidden');
                    setStyleIfChanged(buttonsContainer, 'opacity', '0');
                }
                if (lockIcon && !manager._isInReturnState) {
                    setStyleIfChanged(lockIcon, 'display', 'none');
                    setStyleIfChanged(lockIcon, 'visibility', 'hidden');
                    setStyleIfChanged(lockIcon, 'opacity', '0');
                    setLockPointerBlocked(lockIcon, 'overlap', false);
                    setLockPointerBlocked(lockIcon, 'hidden', true);
                }
            }

            function runTick(isSyncFlush, snapImmediate) {
                if (stopped) return;
                if (manager._uiUpdateLoopId === null || manager._uiUpdateLoopId === undefined) {
                    stop();
                    return;
                }

                const modelRoot = getModelRoot();
                if (!modelRoot || !manager.camera || !manager.renderer) {
                    // Stay dormant when model is not yet mounted; wait for next wake/setup.
                    return;
                }

                if (manager._isInReturnState) {
                    const lockIcon = getLockIcon();
                    if (lockIcon) {
                        setLockPointerBlocked(lockIcon, 'overlap', false);
                        setLockPointerBlocked(lockIcon, 'hidden', true);
                    }
                    layoutDirty = false;
                    poseDirty = false;
                    mouseDirty = false;
                    overlayDirty = false;
                    stateDirty = false;
                    lerpActive = false;
                    return;
                }

                const buttonsContainer = getButtonsContainer();
                const fadeContainer = getFadeContainer();
                const lockIcon = getLockIcon();
                const hadPrevSig = lastTransformSig !== null;
                const sig = readTransformSignature(modelRoot, manager.camera, buttonsContainer, fadeContainer);
                const diff = diffTransformSignature(lastTransformSig, sig);

                if (diff.layoutChanged) {
                    layoutDirty = true;
                    poseDirty = true;
                    overlayDirty = true;
                    cachedCanvasRect = null;
                    cachedLockRect = null;
                }
                if (diff.poseChanged) {
                    poseDirty = true;
                    if (hadPrevSig) {
                        extendSettleWindow(400);
                    }
                }
                if (diff.stateChanged) {
                    stateDirty = true;
                }
                if (diff.mouseChanged) {
                    mouseDirty = true;
                }
                lastTransformSig = sig;

                const isAnyDirty = layoutDirty || poseDirty || mouseDirty || overlayDirty || stateDirty || lerpActive;
                if (!isAnyDirty) {
                    // Steady state: 0 getBoundingClientRect(), 0 getComputedStyle(), 0 inline style writes.
                    if (!isSyncFlush && (pointerInteracting || nowMs() < settleUntilTs)) {
                        scheduleNextFrame();
                    }
                    return;
                }

                if (sig.isMobile && !isSyncFlush) {
                    const tNow = nowMs();
                    if (tNow - lastMobileUpdate < MOBILE_UPDATE_INTERVAL_MS) {
                        scheduleNextFrame();
                        return;
                    }
                    lastMobileUpdate = tNow;
                }

                try {
                    // 1. Refresh cached canvasRect & model screen bounds ONLY when layout/pose is dirty
                    let boundsChangedSignificantly = false;
                    if (layoutDirty || !cachedCanvasRect || !(cachedCanvasRect.width > 0) || !(cachedCanvasRect.height > 0)) {
                        const domEl = manager.renderer && manager.renderer.domElement;
                        cachedCanvasRect = domEl && typeof domEl.getBoundingClientRect === 'function'
                            ? domEl.getBoundingClientRect()
                            : null;
                    }
                    if (poseDirty || layoutDirty || !cachedModelBounds) {
                        const nextBounds = typeof manager.getModelScreenBounds === 'function'
                            ? manager.getModelScreenBounds()
                            : null;
                        if (!nextBounds) {
                            cachedModelBounds = null;
                            cachedVisibleBox = null;
                            if (!sig.isMobile) {
                                hideDesktopUiWhenNoBounds(buttonsContainer, lockIcon);
                            }
                            layoutDirty = false;
                            poseDirty = false;
                            mouseDirty = false;
                            overlayDirty = false;
                            stateDirty = false;
                            lerpActive = false;
                            if (!isSyncFlush && (pointerInteracting || nowMs() < settleUntilTs)) {
                                scheduleNextFrame();
                            }
                            return;
                        }
                        if (!cachedModelBounds || layoutDirty || sig.snap ||
                            rectsDifferMoreThan(nextBounds, cachedModelBounds, PROJECTION_DELTA_MIN_PX)) {
                            cachedModelBounds = nextBounds;
                            boundsChangedSignificantly = true;
                        }
                    }

                    if (!cachedCanvasRect || !cachedModelBounds) {
                        return;
                    }

                    const canvasRect = cachedCanvasRect;
                    const canvasWidth = canvasRect.width;
                    const canvasHeight = canvasRect.height;
                    const modelBounds = cachedModelBounds;

                    if (boundsChangedSignificantly || !cachedVisibleBox) {
                        const visibleLeft = Math.max(0, Math.min(canvasWidth, modelBounds.left - canvasRect.left));
                        const visibleRight = Math.max(0, Math.min(canvasWidth, modelBounds.right - canvasRect.left));
                        const visibleTop = Math.max(0, Math.min(canvasHeight, modelBounds.top - canvasRect.top));
                        const visibleBottom = Math.max(0, Math.min(canvasHeight, modelBounds.bottom - canvasRect.top));
                        const visibleHeight = Math.max(1, visibleBottom - visibleTop);
                        cachedVisibleBox = {
                            visibleLeft,
                            visibleRight,
                            visibleTop,
                            visibleBottom,
                            modelScreenHeight: visibleHeight,
                            modelCenterX: canvasRect.left + (visibleLeft + visibleRight) / 2,
                            modelCenterY: canvasRect.top + (visibleTop + visibleBottom) / 2,
                            screenLeft: canvasRect.left + visibleLeft,
                            screenRight: canvasRect.left + visibleRight,
                            screenTop: canvasRect.top + visibleTop,
                            screenBottom: canvasRect.top + visibleBottom
                        };
                    }

                    const vb = cachedVisibleBox;
                    const modelScreenHeight = vb.modelScreenHeight;
                    const modelCenterX = vb.modelCenterX;
                    const modelCenterY = vb.modelCenterY;

                    // 2. Mouse proximity & hover-fade (pure math, 0 DOM layout reads)
                    const mouse = getMousePos();
                    const mouseTs = getMousePosTs();
                    const mouseStale = !mouseTs || (Date.now() - mouseTs > MOUSE_STALE_MS);
                    if (!mouseStale && mouseTs > 0 && mouseStaleTimer === null) {
                        scheduleMouseStaleWake();
                    }
                    const mouseDist = (mouse && !mouseStale)
                        ? Math.hypot(mouse.x - modelCenterX, mouse.y - modelCenterY)
                        : Infinity;
                    const baseThreshold = Math.max(90, Math.min(260, modelScreenHeight * 0.55));
                    const padX = Math.max(60, (vb.visibleRight - vb.visibleLeft) * 0.3);
                    const padY = Math.max(40, (vb.visibleBottom - vb.visibleTop) * 0.2);
                    const mouseInModelRegion = !!(
                        mouse && !mouseStale &&
                        mouse.x >= vb.screenLeft - padX &&
                        mouse.x <= vb.screenRight + padX &&
                        mouse.y >= vb.screenTop - padY &&
                        mouse.y <= vb.screenBottom + padY
                    );

                    if (typeof onMetricsUpdate === 'function') {
                        onMetricsUpdate({
                            modelCenterX,
                            modelCenterY,
                            modelScreenHeight,
                            mouseInModelRegion
                        });
                    }

                    updateHoverFadeForMouse(mouse, mouseStale, sig.isLocked, vb);

                    const showThreshold = baseThreshold;
                    const hideThreshold = baseThreshold * 1.2;
                    const prevNear = getNearModel();
                    let nextNear = prevNear;
                    if (prevNear !== true && (mouseDist <= showThreshold || mouseInModelRegion)) {
                        nextNear = true;
                    } else if (prevNear !== false && mouseDist >= hideThreshold && !mouseInModelRegion) {
                        nextNear = false;
                    } else if (typeof prevNear !== 'boolean') {
                        nextNear = false;
                    }
                    if (nextNear !== prevNear && typeof onNearModelChange === 'function') {
                        onNearModelChange(nextNear);
                    }

                    // 3. Recompute overlay visibility ONLY when overlayDirty
                    if (overlayDirty) {
                        cachedHasOpenOverlay = computeHasOpenOverlay();
                    }

                    // 4. Layout & anchor math (recomputed only when bounds/layout/state/lerp require it)
                    const toolbarUi = window.AvatarPopupUI || null;
                    const desktopCoordsMissing = !sig.isMobile && !!buttonsContainer && (
                        !Number.isFinite(parseFloat(buttonsContainer.style.left)) ||
                        !Number.isFinite(parseFloat(buttonsContainer.style.top))
                    );
                    const desktopLockCoordsMissing = !sig.isMobile && !!lockIcon && (
                        !Number.isFinite(parseFloat(lockIcon.style.left)) ||
                        !Number.isFinite(parseFloat(lockIcon.style.top))
                    );
                    const needsLayoutPass = layoutDirty || boundsChangedSignificantly || stateDirty || lerpActive || !cachedToolbarRect || desktopCoordsMissing;
                    let nextLerpActive = false;
                    let remeasureToolbarNextFrame = false;

                    if (buttonsContainer) {
                        if (needsLayoutPass) {
                            const visibleCount = getVisibleButtonCount();
                            const estimatedToolbarHeight = BASE_BUTTON_SIZE * visibleCount + BASE_BUTTON_GAP * (visibleCount - 1);
                            const targetToolbarHeight = modelScreenHeight / 2;
                            const baseToolbarHeight = toolbarUi && typeof toolbarUi.resolveToolbarHeight === 'function'
                                ? toolbarUi.resolveToolbarHeight(buttonsContainer, estimatedToolbarHeight)
                                : estimatedToolbarHeight;
                            cachedToolbarHeight = baseToolbarHeight;
                            cachedScale = toolbarUi && typeof toolbarUi.getToolbarScale === 'function'
                                ? toolbarUi.getToolbarScale(modelScreenHeight, baseToolbarHeight)
                                : Math.max(0.5, Math.min(1.0, targetToolbarHeight / baseToolbarHeight));
                            if (buttonsContainer._nkToolbarSize && buttonsContainer._nkToolbarSize.width > 0) {
                                cachedToolbarWidth = buttonsContainer._nkToolbarSize.width;
                            }
                            if (buttonsContainer.offsetWidth > 0 && buttonsContainer.offsetHeight > 0) {
                                toolbarSizeStale = false;
                            }
                            if (buttonsContainer._nkToolbarSize &&
                                buttonsContainer._nkToolbarSize.width > 0 &&
                                buttonsContainer._nkToolbarSize.height > 0) {
                                lastObservedToolbarWidth = buttonsContainer._nkToolbarSize.width;
                                lastObservedToolbarHeight = buttonsContainer._nkToolbarSize.height;
                            }
                        }
                        const scale = cachedScale;
                        const baseToolbarHeight = cachedToolbarHeight || (BASE_BUTTON_SIZE * 4 + BASE_BUTTON_GAP * 3);

                        if (sig.isMobile) {
                            if (needsLayoutPass) {
                                cachedLockRect = null;
                            }
                            setStyleIfChanged(buttonsContainer, 'transformOrigin', 'right bottom');
                            const suppressed = sig.suppressed;
                            setStyleIfChanged(buttonsContainer, 'visibility', suppressed ? 'hidden' : 'visible');
                            setStyleIfChanged(buttonsContainer, 'opacity', suppressed ? '0' : '1');
                            setStyleIfChanged(buttonsContainer, 'display', (suppressed || sig.isLocked) ? 'none' : 'flex');
                            if (lockIcon && !manager._isInReturnState) {
                                const shouldShowLock = !!(shouldShowLockIcon && shouldShowLockIcon());
                                setStyleIfChanged(lockIcon, 'display', shouldShowLock ? 'block' : 'none');
                                setStyleIfChanged(lockIcon, 'visibility', shouldShowLock ? 'visible' : 'hidden');
                                setStyleIfChanged(lockIcon, 'opacity', shouldShowLock ? '' : '0');
                            }
                        } else {
                            setStyleIfChanged(buttonsContainer, 'transformOrigin', 'left top');
                            if (needsLayoutPass) {
                                const screenWidth = window.innerWidth;
                                const screenHeight = window.innerHeight;
                                const targetX = toolbarUi && typeof toolbarUi.resolveToolbarLeft === 'function'
                                    ? toolbarUi.resolveToolbarLeft(buttonsContainer, {
                                        left: vb.screenLeft,
                                        right: vb.screenRight
                                    }, screenWidth, scale)
                                    : canvasRect.left + vb.visibleRight * 0.8 + vb.visibleLeft * 0.2;
                                const actualToolbarHeight = baseToolbarHeight * scale;
                                const actualToolbarWidth = 80 * scale;
                                const offsetY = Math.min(modelScreenHeight * 0.1, screenHeight * 0.08);
                                const lockReserve = toolbarUi && typeof toolbarUi.getToolbarLockReserve === 'function'
                                    ? toolbarUi.getToolbarLockReserve(scale)
                                    : 0;
                                const targetY = modelCenterY - (actualToolbarHeight + lockReserve) / 2 - offsetY;
                                const boundedY = Math.max(20, Math.min(targetY, screenHeight - actualToolbarHeight - 20 - lockReserve));
                                const boundedX = Math.max(0, Math.min(targetX, screenWidth - actualToolbarWidth));

                                const rawLeft = parseFloat(buttonsContainer.style.left);
                                let committedLeft = boundedX;
                                let committedTop = boundedY;
                                if (manager._snapUIPosition || snapImmediate || Number.isNaN(rawLeft)) {
                                    setStyleIfChanged(buttonsContainer, 'left', `${boundedX}px`);
                                    setStyleIfChanged(buttonsContainer, 'top', `${boundedY}px`);
                                    manager._snapUIPosition = false;
                                    if (lastTransformSig) lastTransformSig.snap = false;
                                } else {
                                    const currentTop = parseFloat(buttonsContainer.style.top) || boundedY;
                                    const dist = Math.hypot(boundedX - rawLeft, boundedY - currentTop);
                                    if (dist > PROJECTION_DELTA_MIN_PX) {
                                        committedLeft = rawLeft + (boundedX - rawLeft) * LERP_FACTOR;
                                        committedTop = currentTop + (boundedY - currentTop) * LERP_FACTOR;
                                        setStyleIfChanged(buttonsContainer, 'left', `${committedLeft}px`);
                                        setStyleIfChanged(buttonsContainer, 'top', `${committedTop}px`);
                                        if (Math.hypot(boundedX - committedLeft, boundedY - committedTop) > PROJECTION_DELTA_MIN_PX) {
                                            nextLerpActive = true;
                                        }
                                    } else {
                                        committedLeft = rawLeft;
                                        committedTop = currentTop;
                                    }
                                }
                                const measuredW = (buttonsContainer._nkToolbarSize && buttonsContainer._nkToolbarSize.width) || cachedToolbarWidth;
                                cachedToolbarRect = {
                                    left: committedLeft,
                                    top: committedTop,
                                    right: committedLeft + measuredW * scale,
                                    bottom: committedTop + actualToolbarHeight
                                };
                            }

                            const isUiPositionReady =
                                Number.isFinite(parseFloat(buttonsContainer.style.left)) &&
                                Number.isFinite(parseFloat(buttonsContainer.style.top)) &&
                                !manager._snapUIPosition;
                            const shouldShowButtons = !sig.suppressed && isUiPositionReady &&
                                (sig.inTutorial || (!sig.isLocked && (nextNear || sig.hovered || cachedHasOpenOverlay)));
                            const wasButtonsHidden = buttonsContainer.style.display === 'none' || buttonsContainer.style.display === '';
                            setStyleIfChanged(buttonsContainer, 'display', shouldShowButtons ? 'flex' : 'none');
                            setStyleIfChanged(buttonsContainer, 'visibility', shouldShowButtons ? 'visible' : 'hidden');
                            setStyleIfChanged(buttonsContainer, 'opacity', shouldShowButtons ? '1' : '0');
                            if (shouldShowButtons && wasButtonsHidden &&
                                (toolbarSizeStale || !(buttonsContainer._nkToolbarSize && buttonsContainer._nkToolbarSize.height > 0))) {
                                // Toolbar just became visible before ever being measured (or after
                                // its contents changed while hidden): schedule one follow-up layout
                                // pass so resolveToolbarHeight / resolveLockIconPosition capture
                                // the real height once CSS flex layout is available.
                                remeasureToolbarNextFrame = true;
                                nextLerpActive = true;
                            }

                            if (lockIcon && !manager._isInReturnState) {
                                if (needsLayoutPass || !cachedLockRect || desktopLockCoordsMissing) {
                                    const screenWidth = window.innerWidth;
                                    const screenHeight = window.innerHeight;
                                    const actualLockIconSize = BASE_LOCK_ICON_SIZE * scale;
                                    const lockAnchor = toolbarUi && typeof toolbarUi.resolveLockIconPosition === 'function'
                                        ? toolbarUi.resolveLockIconPosition(prefix, actualLockIconSize)
                                        : null;
                                    const lockTargetX = lockAnchor ? lockAnchor.left : canvasRect.left + vb.visibleRight * 0.7 + vb.visibleLeft * 0.3;
                                    const lockTargetY = lockAnchor ? lockAnchor.top : canvasRect.top + vb.visibleTop * 0.3 + vb.visibleBottom * 0.7;

                                    setStyleIfChanged(lockIcon, 'transformOrigin', 'center center');
                                    setStyleIfChanged(lockIcon, 'transform', `scale(${scale})`);

                                    const maxLockX = screenWidth - actualLockIconSize;
                                    const defaultMaxLockY = screenHeight - actualLockIconSize - 20;
                                    const maxLockY = typeof window.getNekoYuiGuideLockIconMaxTop === 'function'
                                        ? window.getNekoYuiGuideLockIconMaxTop(defaultMaxLockY, actualLockIconSize)
                                        : defaultMaxLockY;
                                    const boundedLockX = Math.max(0, Math.min(lockTargetX, maxLockX));
                                    const minLockY = Math.min(20, maxLockY);
                                    const boundedLockY = Math.max(minLockY, Math.min(lockTargetY, maxLockY));

                                    const rawLockLeft = parseFloat(lockIcon.style.left);
                                    let committedLockLeft = boundedLockX;
                                    let committedLockTop = boundedLockY;
                                    if (snapImmediate || Number.isNaN(rawLockLeft)) {
                                        setStyleIfChanged(lockIcon, 'left', `${boundedLockX}px`);
                                        setStyleIfChanged(lockIcon, 'top', `${boundedLockY}px`);
                                    } else {
                                        const currentLockTop = parseFloat(lockIcon.style.top) || boundedLockY;
                                        const lockDist = Math.hypot(boundedLockX - rawLockLeft, boundedLockY - currentLockTop);
                                        if (lockDist > PROJECTION_DELTA_MIN_PX) {
                                            committedLockLeft = rawLockLeft + (boundedLockX - rawLockLeft) * LERP_FACTOR;
                                            committedLockTop = currentLockTop + (boundedLockY - currentLockTop) * LERP_FACTOR;
                                            setStyleIfChanged(lockIcon, 'left', `${committedLockLeft}px`);
                                            setStyleIfChanged(lockIcon, 'top', `${committedLockTop}px`);
                                            if (Math.hypot(boundedLockX - committedLockLeft, boundedLockY - committedLockTop) > PROJECTION_DELTA_MIN_PX) {
                                                nextLerpActive = true;
                                            }
                                        } else {
                                            committedLockLeft = rawLockLeft;
                                            committedLockTop = currentLockTop;
                                        }
                                    }
                                    cachedLockRect = {
                                        left: committedLockLeft,
                                        top: committedLockTop,
                                        right: committedLockLeft + actualLockIconSize,
                                        bottom: committedLockTop + actualLockIconSize
                                    };
                                }

                                const shouldShowLock = !!(
                                    shouldShowLockIcon && shouldShowLockIcon() &&
                                    Number.isFinite(parseFloat(lockIcon.style.left)) &&
                                    Number.isFinite(parseFloat(lockIcon.style.top))
                                );
                                setStyleIfChanged(lockIcon, 'display', shouldShowLock ? 'block' : 'none');
                                setStyleIfChanged(lockIcon, 'visibility', shouldShowLock ? 'visible' : 'hidden');
                                if (!shouldShowLock) {
                                    setStyleIfChanged(lockIcon, 'opacity', '0');
                                }
                            }
                        }

                        // 5. Lock icon overlap detection & declarative NekoPointerGate suppression
                        if (lockIcon) {
                            const isLockVisible = !manager._isInReturnState &&
                                lockIcon.style.display !== 'none' && lockIcon.style.visibility !== 'hidden';
                            if (isLockVisible) {
                                const lockMoved = rectsDifferMoreThan(cachedLockRect, lastOverlapCheckLockRect, PROJECTION_DELTA_MIN_PX);
                                const becameVisible = lastLockVisible !== true;
                                if (overlayDirty || lockMoved || becameVisible) {
                                    let activeLockRect = cachedLockRect;
                                    if (!activeLockRect && typeof lockIcon.getBoundingClientRect === 'function') {
                                        const r = lockIcon.getBoundingClientRect();
                                        activeLockRect = { left: r.left, top: r.top, right: r.right, bottom: r.bottom };
                                        cachedLockRect = activeLockRect;
                                    }
                                    cachedLockOverlapped = computeLockOverlapped(activeLockRect);
                                    lastOverlapCheckLockRect = activeLockRect ? {
                                        left: activeLockRect.left,
                                        top: activeLockRect.top,
                                        right: activeLockRect.right,
                                        bottom: activeLockRect.bottom
                                    } : null;
                                }
                                const fadeOpacityVal = fadeContainer ? parseFloat(fadeContainer.style.opacity) : NaN;
                                const nextLockOpacity = (Number.isFinite(fadeOpacityVal) && fadeOpacityVal < 1)
                                    ? String(fadeOpacityVal)
                                    : (cachedLockOverlapped ? '0.3' : '');
                                setStyleIfChanged(lockIcon, 'opacity', nextLockOpacity);
                                setLockPointerBlocked(lockIcon, 'hidden', false, { clearLegacyInlineNone: true });
                                setLockPointerBlocked(lockIcon, 'overlap', cachedLockOverlapped, { clearLegacyInlineNone: true });
                            } else {
                                setLockPointerBlocked(lockIcon, 'overlap', false);
                                setLockPointerBlocked(lockIcon, 'hidden', true);
                            }
                            lastLockVisible = isLockVisible;
                        }

                        setStyleIfChanged(buttonsContainer, 'transform', `scale(${scale})`);
                    }

                    if (lastTransformSig && fadeContainer && fadeContainer.style) {
                        lastTransformSig.fadeOpacity = String(fadeContainer.style.opacity || '');
                    }
                    layoutDirty = remeasureToolbarNextFrame;
                    poseDirty = false;
                    mouseDirty = false;
                    overlayDirty = false;
                    stateDirty = false;
                    lerpActive = nextLerpActive;
                } catch (error) {
                    if (window.DEBUG_MODE) console.debug(`[${debugLabel}] anchor tick error:`, error);
                    lerpActive = false;
                }

                if (!isSyncFlush && (lerpActive || pointerInteracting || nowMs() < settleUntilTs)) {
                    scheduleNextFrame();
                }
            }

            function addTrackedListener(target, event, handler, options) {
                if (!target || typeof target.addEventListener !== 'function') return;
                target.addEventListener(event, handler, options);
                trackedListeners.push({ target, event, handler, options });
            }

            // Event-driven wake listeners
            const onLayoutEvent = () => markDirty('layout');
            const onToolbarSizeInvalidated = () => {
                toolbarSizeStale = true;
                cachedToolbarRect = null;
                markDirty('layout');
            };
            const onOverlayEvent = () => markDirty('overlay');
            const onStateEvent = () => markDirty('all');
            const onPointerStart = () => {
                pointerInteracting = true;
                extendSettleWindow(POST_INTERACTION_SETTLE_MS);
                markDirty('pose');
            };
            const onPointerMove = (event) => {
                if (pointerInteracting) {
                    poseDirty = true;
                    extendSettleWindow(POST_INTERACTION_SETTLE_MS);
                    mouseDirty = true;
                    scheduleMouseStaleWake();
                    scheduleNextFrame();
                    return;
                }
                const src = (event && event.touches && event.touches.length > 0) ? event.touches[0] : event;
                const clientX = src && typeof src.clientX === 'number' ? src.clientX : NaN;
                const clientY = src && typeof src.clientY === 'number' ? src.clientY : NaN;
                // Frame-pacing invariant #4: synthetic pointermove/mousemove events with
                // unchanged coordinates must NOT wake the dormant anchor loop.
                if (Number.isFinite(clientX) && Number.isFinite(clientY)) {
                    if (clientX === lastPointerClientX && clientY === lastPointerClientY) {
                        return;
                    }
                    lastPointerClientX = clientX;
                    lastPointerClientY = clientY;
                }
                mouseDirty = true;
                scheduleMouseStaleWake();
                scheduleNextFrame();
            };
            const onPointerEnd = () => {
                pointerInteracting = false;
                extendSettleWindow(POST_INTERACTION_SETTLE_MS);
                poseDirty = true;
                scheduleNextFrame();
            };
            const onPointerInteractInterrupt = () => {
                if (!pointerInteracting) return;
                onPointerEnd();
            };
            const onDocumentVisibilityChange = () => {
                if (typeof document !== 'undefined' && document.hidden) {
                    onPointerInteractInterrupt();
                }
            };
            const onWheel = () => {
                extendSettleWindow(POST_INTERACTION_SETTLE_MS);
                markDirty('pose');
            };

            const passiveCapture = { passive: true, capture: true };
            addTrackedListener(window, 'resize', onLayoutEvent);
            addTrackedListener(window, 'electron-display-changed', onLayoutEvent);
            addTrackedListener(window, 'neko-community-entry-visibility-changed', onToolbarSizeInvalidated);
            if (window.visualViewport && typeof window.visualViewport.addEventListener === 'function') {
                addTrackedListener(window.visualViewport, 'resize', onLayoutEvent);
            }

            [
                'neko:popup-visibility-changed',
                'neko-avatar-overlay-visibility-changed',
                'neko-avatar-popup-opening',
                'neko-avatar-popup-opened',
                'neko-avatar-popup-closing',
                'neko-avatar-popup-closed'
            ].forEach((evt) => addTrackedListener(window, evt, onOverlayEvent));

            [
                'neko:yui-guide-floating-toolbar-suppression-change',
                'live2d-goodbye-click',
                `${prefix}-return-click`,
                'live2d-return-click',
                `${prefix}-model-loaded`
            ].forEach((evt) => addTrackedListener(window, evt, onStateEvent));

            addTrackedListener(window, 'pointerdown', onPointerStart, passiveCapture);
            addTrackedListener(window, 'mousedown', onPointerStart, passiveCapture);
            addTrackedListener(window, 'touchstart', onPointerStart, passiveCapture);
            addTrackedListener(window, 'pointermove', onPointerMove, passiveCapture);
            addTrackedListener(window, 'mousemove', onPointerMove, passiveCapture);
            addTrackedListener(window, 'touchmove', onPointerMove, passiveCapture);
            addTrackedListener(window, 'pointerup', onPointerEnd, passiveCapture);
            addTrackedListener(window, 'pointercancel', onPointerEnd, passiveCapture);
            addTrackedListener(window, 'mouseup', onPointerEnd, passiveCapture);
            addTrackedListener(window, 'touchend', onPointerEnd, passiveCapture);
            addTrackedListener(window, 'touchcancel', onPointerEnd, passiveCapture);
            addTrackedListener(window, 'blur', onPointerInteractInterrupt);
            if (typeof document !== 'undefined') {
                addTrackedListener(document, 'visibilitychange', onDocumentVisibilityChange);
            }
            addTrackedListener(window, 'wheel', onWheel, passiveCapture);

            if (enableHoverFade) {
                const onLockedHoverFadeChanged = () => {
                    if (window.lockedHoverFadeEnabled === false) {
                        ctrlFadeActive = false;
                        stationaryFadeActive = false;
                        applyHoverFade();
                    }
                    markDirty('state');
                };
                const onKeyDown = (event) => {
                    if (event.ctrlKey || event.metaKey) {
                        isCtrlPressed = true;
                        if (isLockedFn()) markDirty('mouse');
                    }
                };
                const onKeyUp = (event) => {
                    if (!event.ctrlKey && !event.metaKey) {
                        isCtrlPressed = false;
                        ctrlFadeActive = false;
                        applyHoverFade();
                        markDirty('state');
                    }
                };
                const onBlur = () => {
                    const hadActiveFadeState = isCtrlPressed || ctrlFadeActive ||
                        stationaryFadeActive || stationaryFadeTimer !== null || hasEnteredHoverRange;
                    isCtrlPressed = false;
                    ctrlFadeActive = false;
                    if (isLockedFn()) {
                        if (hadActiveFadeState) applyHoverFade();
                        return;
                    }
                    if (!hadActiveFadeState) return;
                    clearStationaryFadeTimer();
                    stationaryFadeActive = false;
                    applyHoverFade();
                    hasEnteredHoverRange = false;
                    markDirty('state');
                };
                addTrackedListener(window, 'neko-locked-hover-fade-changed', onLockedHoverFadeChanged);
                addTrackedListener(window, 'keydown', onKeyDown);
                addTrackedListener(window, 'keyup', onKeyUp);
                addTrackedListener(window, 'blur', onBlur);
            }

            function stop() {
                if (stopped) return;
                stopped = true;
                clearPendingFrame();
                clearStationaryFadeTimer();
                if (mouseStaleTimer !== null) {
                    clearTimeout(mouseStaleTimer);
                    mouseStaleTimer = null;
                }
                if (fadeObserver) {
                    try { fadeObserver.disconnect(); } catch (_) {}
                    fadeObserver = null;
                }
                if (buttonsObserver) {
                    try { buttonsObserver.disconnect(); } catch (_) {}
                    buttonsObserver = null;
                }
                if (buttonsResizeObserver) {
                    try { buttonsResizeObserver.disconnect(); } catch (_) {}
                    buttonsResizeObserver = null;
                }
                for (let i = 0; i < trackedListeners.length; i++) {
                    const entry = trackedListeners[i];
                    try {
                        entry.target.removeEventListener(entry.event, entry.handler, entry.options);
                    } catch (_) {}
                }
                trackedListeners.length = 0;
                manager._uiUpdateLoopId = null;
                if (manager._uiAnchorController === controller) {
                    manager._uiAnchorController = null;
                }
            }

            function flushNow() {
                if (stopped) return;
                if (manager._uiUpdateLoopId === null || manager._uiUpdateLoopId === undefined) return;
                clearPendingFrame();
                layoutDirty = true;
                poseDirty = true;
                overlayDirty = true;
                stateDirty = true;
                cachedCanvasRect = null;
                cachedLockRect = null;
                manager._uiUpdateLoopId = manager._uiUpdateLoopId || 1;
                runTick(true, true);
                if (!stopped && (lerpActive || pointerInteracting || nowMs() < settleUntilTs)) {
                    scheduleNextFrame();
                }
            }

            const controller = {
                markDirty,
                flushNow,
                tick() { runTick(true, false); },
                stop,
                isStopped() { return stopped; },
                isFrameScheduled() { return frameScheduled; },
                isDirty() {
                    return layoutDirty || poseDirty || mouseDirty || overlayDirty || stateDirty || lerpActive;
                },
                getCachedLockRect() { return cachedLockRect; },
                getCachedToolbarRect() { return cachedToolbarRect; },
                getCachedCanvasRect() { return cachedCanvasRect; }
            };

            // Register synthetic cleanup hook on manager._uiWindowHandlers so
            // cleanupFloatingButtons(), setupFloatingButtonsBase(), and dispose()
            // tear down this controller synchronously without modifying those files.
            manager._uiWindowHandlers = manager._uiWindowHandlers || [];
            manager._uiWindowHandlers.push({
                event: 'neko-ui-anchor-stop',
                handler: stop,
                target: {
                    removeEventListener() {
                        stop();
                    }
                }
            });

            manager._uiUpdateLoopId = 1;
            manager._uiAnchorController = controller;
            manager._updateFloatingButtonsPositionNow = flushNow;
            scheduleNextFrame();

            return controller;
        }

        window.NekoAvatar3DUIAnchor = Object.freeze({
            PROJECTION_DELTA_MIN_PX,
            createController
        });
    }
})();
