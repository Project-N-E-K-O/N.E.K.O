(function initEdgePeekController(global) {
    'use strict';
    if (!global || global.NekoEdgePeekController) return;
    const states = new WeakMap();
    const active = new Set();
    let removalObserver = null;
    const diagnostics = [];
    function trace(stage, detail) {
        diagnostics.push({ time: Date.now(), stage, detail: detail || {} });
        if (diagnostics.length > 80) diagnostics.shift();
    }
    const FADE_CLASS = 'is-cat1-edge-peek-locked-hover-fade';
    const PASSTHROUGH_CLASS = 'is-cat1-edge-peek-passthrough';
    const DESKTOP_CURSOR_SAMPLE_MAX_AGE_MS = 500;
    let lastDesktopCursorSampleAt = -Infinity;
    function isStateLocked(state) {
        return !!state && state.phase === 'peeking' && state.locked === true;
    }
    function key(button) { return button || null; }
    function begin(info) {
        if (!info || !info.button) return null;
        const button = key(info.button);
        const previous = states.get(button);
        if (previous && previous !== info) clear(button);
        const state = Object.assign({ mode: 'desktop-window', phase: 'idle', edge: null, locked: global.edgePeekLockEnabled === true, fadeTimer: 0, fadeActive: false, sourceRunner: null }, info);
        states.set(button, state); active.add(button); sync(state);
        if (!removalObserver && global.MutationObserver && global.document && global.document.documentElement) {
            removalObserver = new global.MutationObserver(pruneDetached);
            removalObserver.observe(global.document.documentElement, { childList: true, subtree: true });
        }
        trace('begin', { phase: state.phase, locked: state.locked, mode: state.mode, hasContainer: !!state.container });
        return state;
    }
    function sync(state) {
        if (!state || !state.container) return;
        state.container.classList.toggle('is-cat1-edge-peek-active', state.phase !== 'idle');
        state.container.classList.toggle('is-cat1-edge-peek-locked', state.locked === true);
        state.container.toggleAttribute('data-edge-peek-locked', state.locked === true);
        const locked = isStateLocked(state);
        if (locked) {
            if (state._previousContainerCursor === undefined) state._previousContainerCursor = state.container.style.cursor;
            state.container.style.cursor = 'default';
        } else if (state._previousContainerCursor !== undefined) {
            state.container.style.cursor = state._previousContainerCursor;
            state._previousContainerCursor = undefined;
        }
        syncPassthrough(state);
    }
    function syncPassthrough(state) {
        const passthrough = isStateLocked(state) && state.container.getAttribute('data-neko-goodbye-idle-appearance') !== 'ball';
        if (state.container.classList.contains(PASSTHROUGH_CLASS) !== passthrough) {
            const button = state.button;
            if (passthrough) {
                state.buttonAttributes = ['tabindex', 'aria-disabled'].map(name => [name, button.getAttribute(name)]);
                button.setAttribute('tabindex', '-1');
                button.setAttribute('aria-disabled', 'true');
            } else if (state.buttonAttributes) {
                for (const [name, value] of state.buttonAttributes) {
                    if (value === null) button.removeAttribute(name);
                    else button.setAttribute(name, value);
                }
                state.buttonAttributes = null;
            }
            state.container.classList.toggle(PASSTHROUGH_CLASS, passthrough);
            global.dispatchEvent(new global.CustomEvent('neko:edge-peek-passthrough-changed', {
                detail: { active: passthrough }
            }));
        }
    }
    function syncAppearance(button) {
        const state = states.get(button);
        if (state?.container) syncPassthrough(state);
    }
    function setPhase(button, phase) { const s=states.get(key(button)); if (!s) return false; s.phase=phase; if (phase !== 'peeking') clearFade(s); sync(s); return true; }
    function applyLock(button, value) { const s=states.get(key(button)); if (!s) return false; s.locked=!!value; if (!s.locked) clearFade(s); sync(s); return true; }
    function setFade(state, active) {
        if (state.fadeActive === active) return;
        state.fadeActive = active;
        state.container.classList.toggle(FADE_CLASS, active);
    }
    function clearDesktopCursorExpiry(state) {
        if (state.cursorExpiryTimer) {
            clearTimeout(state.cursorExpiryTimer);
            state.cursorExpiryTimer = 0;
        }
    }
    function clearFade(state) {
        if (state.fadeTimer) {
            clearTimeout(state.fadeTimer);
            state.fadeTimer = 0;
        }
        clearDesktopCursorExpiry(state);
        state.fadeUsesDesktopCursor = false;
        setFade(state, false);
    }
    function clear(button) {
        const s = states.get(key(button));
        if (!s) return false;
        clearFade(s); s.locked = false; s.phase = 'idle'; sync(s);
        states.delete(key(button)); active.delete(key(button));
        if (!active.size && removalObserver) {
            removalObserver.disconnect(); removalObserver = null;
        }
        return true;
    }
    function pruneDetached() {
        for (const button of active) {
            const state = states.get(button);
            if (button.isConnected === false || (state && state.container && state.container.isConnected === false)) clear(button);
        }
    }
    function cancel(button, options) { return clear(button, options); }
    function find(button) {
        pruneDetached();
        const exact = states.get(key(button));
        if (exact) return exact;
        if (!button) return null;
        for (const candidate of active) {
            const state = states.get(candidate);
            if (!state || !state.container) continue;
            if (state.container === button
                || (state.container.contains && state.container.contains(button))
                || (button.contains && button.contains(state.container))) return state;
        }
        return null;
    }
    function isActive(button) { pruneDetached(); if (button) return !!find(button) && find(button).phase !== 'idle'; return active.size > 0; }
    function isLocked(button) { return isStateLocked(find(button)); }
    function isAnyLocked() {
        pruneDetached();
        for (const button of active) {
            if (isLocked(button)) return true;
        }
        return false;
    }
    function isModelInputLocked() {
        const managers = [global.live2dManager, global.vrmManager, global.mmdManager, global.pngtuberManager];
        return managers.some(function (manager) {
            return !!(manager && (manager.isLocked === true || (manager.interaction && manager.interaction.isLocked === true)));
        });
    }
    function shouldBlockReturnBallDrag(button, container) {
        if (isModelEdgePeekLocked()) return true;
        if (button && isLocked(button)) return true;
        if (container && isLocked(container)) return true;
        if (container && container.getAttribute && container.getAttribute('data-edge-peek-locked') === 'true') return true;
        if (global.edgePeekLockEnabled === true) {
            const nodes = [button, container].filter(Boolean);
            const edgeClasses = [
                'is-cat1-edge-peek-left', 'is-cat1-edge-peek-right', 'is-cat1-edge-peek-top', 'is-cat1-edge-peek-bottom',
                'is-cat1-desktop-window-edge-peek-peeking', 'is-cat1-desktop-window-edge-peek-walking',
                'is-cat1-desktop-window-top-edge-active', 'is-cat1-desktop-window-top-edge-walking'
            ];
            if (nodes.some(node => node.classList && edgeClasses.some(name => node.classList.contains(name)))) return true;
        }
        return false;
    }
    function isModelEdgePeekLocked() {
        const manager = global.live2dManager;
        const state = manager && manager._live2DPeekState;
        return global.edgePeekLockEnabled === true && !!state
            && state.active === true && state.phase === 'peeking'
            && !!state.model && state.model === manager.currentModel
            && !state.model.destroyed && state.model.visible !== false;
    }
    function getActiveMode(button) { const s=find(button); return s && s.phase !== 'idle' ? s.mode : null; }
    function getActiveEdge(button) { const s=find(button); return s && s.phase !== 'idle' ? s.edge : null; }
    function nearArt(state, event) {
        if (!event || !state || state.phase !== 'peeking' || !state.locked || !state.container) return false;
        const art = state.container.querySelector('.neko-idle-return-art');
        if (!art || !art.getBoundingClientRect) return false;
        const r = art.getBoundingClientRect(); const x = event.clientX; const y = event.clientY; const m = 24;
        return x >= r.left - m && x <= r.right + m && y >= r.top - m && y <= r.bottom + m;
    }
    function scheduleFade(state, fromDesktop) {
        if (global.lockedHoverFadeEnabled === false || !state.container) return;
        if (state.fadeActive || state.fadeTimer) {
            if (!fromDesktop && state.fadeUsesDesktopCursor) {
                state.fadeUsesDesktopCursor = false;
                clearDesktopCursorExpiry(state);
            }
            return;
        }
        state.fadeUsesDesktopCursor = fromDesktop;
        state.fadeTimer = setTimeout(function () {
            state.fadeTimer = 0;
            if (state.button.isConnected === false || state.container.isConnected === false ||
                global.lockedHoverFadeEnabled === false || state.phase !== 'peeking' || !state.locked) return;
            if (state.fadeUsesDesktopCursor && desktopCursorSampleTimeLeft() <= 0) return;
            setFade(state, true);
            if (state.fadeUsesDesktopCursor) clearFadeWhenDesktopCursorExpires(state);
        }, 1000);
    }
    function onMouseMove(event, fromDesktop = false) {
        pruneDetached();
        for (const button of active) {
            const state = states.get(button);
            if (!isStateLocked(state)) continue;
            if (nearArt(state, event)) scheduleFade(state, fromDesktop);
            else clearFade(state);
        }
    }
    function onLockChanged() { const enabled=global.edgePeekLockEnabled === true; active.forEach(b=>applyLock(b, enabled)); }
    function onLockedHoverFadeChanged() {
        if (global.lockedHoverFadeEnabled === false) {
            active.forEach(function (button) {
                const state = states.get(button);
                if (state) clearFade(state);
            });
        }
    }
    function getDiagnostics() { return diagnostics.slice(); }
    function resetHoverFade() {
        pruneDetached();
        active.forEach(button => clearFade(states.get(button)));
    }
    function onDesktopCursorMove(event) {
        const point = event.detail;
        if (!Number.isFinite(point?.clientX) || !Number.isFinite(point?.clientY)) return;
        lastDesktopCursorSampleAt = Date.now();
        onMouseMove(point, true);
    }
    function desktopCursorSampleTimeLeft() {
        return DESKTOP_CURSOR_SAMPLE_MAX_AGE_MS - (Date.now() - lastDesktopCursorSampleAt);
    }
    function clearFadeWhenDesktopCursorExpires(state) {
        const remaining = desktopCursorSampleTimeLeft();
        if (remaining <= 0) {
            clearFade(state);
        } else if (!state.cursorExpiryTimer) {
            state.cursorExpiryTimer = setTimeout(function () {
                state.cursorExpiryTimer = 0;
                clearFadeWhenDesktopCursorExpires(state);
            }, remaining);
        }
    }
    function onPointerBoundary() {
        pruneDetached();
        // Native input handoff can emit mouseleave or blur with a stationary
        // cursor. Let the shell drive an active fade until its samples expire.
        for (const button of active) {
            const state = states.get(button);
            if (state.fadeActive) {
                state.fadeUsesDesktopCursor = true;
                clearFadeWhenDesktopCursorExpires(state);
            } else clearFade(state);
        }
    }
    // Keep the locked cat inert for earlier presses and keyboard activation.
    // Tutorial and visit flows can still use the return button programmatically.
    function blockLockedPointerInput(event) {
        const target = event.target;
        if (target?.closest?.(`.${PASSTHROUGH_CLASS}`)) {
            if (event.type === 'click' && event.isTrusted === false) return;
            event.preventDefault();
        } else {
            if (event.type === 'click') return;
            const button = target?.closest?.('.neko-idle-return-btn');
            if (!button || !isLocked(button)) return;
            // Leave default touch behavior enabled so a tap can return from the ball.
            if (event.type !== 'touchstart' && event.pointerType !== 'touch') event.preventDefault();
        }
        event.stopImmediatePropagation();
    }
    global.addEventListener('mousemove', onMouseMove, { capture: true, passive: true });
    global.addEventListener('neko:edge-peek-cursor-move', onDesktopCursorMove);
    global.addEventListener('blur', onPointerBoundary);
    global.addEventListener('mouseleave', onPointerBoundary);
    global.addEventListener('neko-locked-hover-fade-changed', onLockedHoverFadeChanged);
    if (global.document) {
        global.document.addEventListener('mouseleave', onPointerBoundary);
        global.document.addEventListener('visibilitychange', resetHoverFade);
        global.document.addEventListener('pointerdown', blockLockedPointerInput, true);
        global.document.addEventListener('mousedown', blockLockedPointerInput, true);
        global.document.addEventListener('touchstart', blockLockedPointerInput, { capture: true, passive: false });
        global.document.addEventListener('click', blockLockedPointerInput, true);
    }
    global.NekoEdgePeekController = Object.freeze({ begin, setPhase, applyLock, syncAppearance, isActive, isLocked, isAnyLocked, isModelInputLocked, shouldBlockReturnBallDrag, getActiveMode, getActiveEdge, getDiagnostics, record: trace, cancel, clear });
    global.addEventListener('neko-edge-peek-lock-changed', onLockChanged);
})(typeof window !== 'undefined' ? window : null);
