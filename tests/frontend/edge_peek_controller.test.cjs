const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const vm = require('node:vm');
const path = require('node:path');

const FADE_CLASS = 'is-cat1-edge-peek-locked-hover-fade';
const PASSTHROUGH_CLASS = 'is-cat1-edge-peek-passthrough';
const APPEARANCE_ATTR = 'data-neko-goodbye-idle-appearance';

function harness() {
    const listeners = new Map(), timers = new Map();
    let nextTimer = 0, now = 0, observerCallback, observing = false;
    const listen = (type, callback) => {
        const callbacks = listeners.get(type) || [];
        callbacks.push(callback); listeners.set(type, callbacks);
    };
    const classes = new Set(), attributes = new Map();
    const classList = set => ({
        add: name => set.add(name), remove: name => set.delete(name),
        contains: name => set.has(name),
        toggle: (name, enabled) => enabled ? set.add(name) : set.delete(name),
    });
    const art = { getBoundingClientRect: () => ({ left: 0, right: 20, top: 0, bottom: 20 }) };
    const buttonAttributes = new Map();
    const button = {
        isConnected: true, classList: classList(new Set()),
        setAttribute: (key, value) => buttonAttributes.set(key, value),
        removeAttribute: key => buttonAttributes.delete(key),
        getAttribute: key => buttonAttributes.get(key) ?? null,
    };
    const container = {
        isConnected: true, style: { cursor: 'grab' }, classList: classList(classes),
        querySelector: () => art, contains: node => node === button,
        toggleAttribute: (key, value) => value ? attributes.set(key, '') : attributes.delete(key),
        setAttribute: (key, value) => attributes.set(key, value),
        getAttribute: key => attributes.get(key) ?? null,
    };
    const window = {
        edgePeekLockEnabled: true, addEventListener: listen, CustomEvent,
        dispatchEvent(event) { for (const callback of listeners.get(event.type) || []) callback(event); },
        document: { documentElement: {}, addEventListener: listen },
        MutationObserver: class {
            constructor(callback) { observerCallback = callback; }
            observe() { observing = true; }
            disconnect() { observing = false; }
        },
    };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/avatar/avatar-ui-buttons/edge-peek-controller.js'), 'utf8'), {
        window, setTimeout: callback => { timers.set(++nextTimer, callback); return nextTimer; },
        clearTimeout: id => timers.delete(id), Date: { now: () => now },
    });
    return {
        window, button, container, timers,
        get faded() { return container.classList.contains(FADE_CLASS); },
        get passthrough() { return container.classList.contains(PASSTHROUGH_CLASS); },
        controller: window.NekoEdgePeekController,
        emit(type, event = {}) { for (const callback of listeners.get(type) || []) callback(event); },
        fireTimers() { const callbacks = [...timers.values()]; timers.clear(); callbacks.forEach(callback => callback()); },
        advanceClock(ms) { now += ms; },
        remove() { button.isConnected = container.isConnected = false; observerCallback(); },
        get observing() { return observing; },
    };
}

test('ordinary and inactive model locks do not block an unanchored return ball', () => {
    const h = harness();
    const model = {};
    h.window.live2dManager = { isLocked: true, currentModel: model };
    h.window.vrmManager = { isLocked: true, interaction: { isLocked: true } };
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), false);
    const state = h.window.live2dManager._live2DPeekState = { active: true, phase: 'peeking', model };
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), true);
    for (const phase of ['revealing', 'hidden', 'idle']) {
        state.phase = phase;
        assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), false);
    }
    state.phase = 'peeking';
    h.window.live2dManager.currentModel = {};
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), false);
    h.window.live2dManager.currentModel = model;
    h.window.edgePeekLockEnabled = false;
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), false);
});

for (const event of ['blur', 'mouseleave', 'visibilitychange']) {
    for (const faded of [false, true]) {
        test(`${event} clears ${faded ? 'active' : 'pending'} hover fade`, () => {
            const h = harness();
            h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
            h.emit('mousemove', { clientX: 10, clientY: 10 });
            assert.equal(h.timers.size, 1);
            if (faded) { h.fireTimers(); assert.equal(h.faded, true); }
            h.emit(event); h.fireTimers();
            assert.equal(h.faded, false);
            assert.equal(h.timers.size, 0);
            assert.equal(h.controller.isLocked(h.button), true, 'leaving clears fade, not the lock');
        });
    }
}

test('desktop passthrough follows the lock independently of hover fade', () => {
    const h = harness();
    const changes = [];
    h.window.addEventListener('neko:edge-peek-passthrough-changed', (event) => changes.push(event.detail.active));
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    assert.equal(h.passthrough, true);
    assert.equal(h.faded, false);
    h.emit('neko:edge-peek-cursor-move', { detail: { clientX: 10, clientY: 10 } });
    h.fireTimers();
    h.emit('mouseleave', { type: 'mouseleave' });
    h.emit('blur', { type: 'blur' });
    assert.equal(h.faded, true);
    h.emit('neko:edge-peek-cursor-move', { detail: { clientX: 70, clientY: 10 } });
    assert.equal(h.faded, false);
    assert.equal(h.passthrough, true);
    h.window.lockedHoverFadeEnabled = false;
    h.emit('neko-locked-hover-fade-changed');
    h.emit('mousemove', { clientX: 10, clientY: 10 });
    h.fireTimers();
    assert.equal(h.faded, false);
    assert.equal(h.passthrough, true);
    h.controller.applyLock(h.button, false);
    assert.equal(h.passthrough, false);
    assert.deepEqual(changes, [true, false]);
});

for (const boundary of ['blur', 'mouseleave']) {
    test(`${boundary} clears hover fade in a desktop shell without a fresh cursor sample`, () => {
        const h = harness();
        h.window.__NEKO_DESKTOP_RUNTIME__ = { canReadGlobalCursorScreenPoint: true };
        h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
        h.emit('mousemove', { clientX: 10, clientY: 10 });
        h.fireTimers();
        assert.equal(h.faded, true);
        h.emit(boundary, { type: boundary });
        assert.equal(h.faded, false, 'a legacy shell advertises cursor capability without forwarding samples');

        h.emit('neko:edge-peek-cursor-move', { detail: { clientX: 10, clientY: 10 } });
        h.fireTimers();
        assert.equal(h.faded, true);
        h.advanceClock(1000);
        h.emit(boundary, { type: boundary });
        assert.equal(h.faded, false, 'an expired sample cannot replace the DOM boundary');
        assert.equal(h.passthrough, true);
    });

    test(`${boundary} restores visibility if desktop cursor samples stop`, () => {
        const h = harness();
        h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
        const nearCat = { detail: { clientX: 10, clientY: 10 } };
        h.emit('neko:edge-peek-cursor-move', nearCat);
        h.fireTimers();
        h.emit(boundary);
        assert.equal(h.faded, true);

        h.advanceClock(400);
        h.emit('neko:edge-peek-cursor-move', nearCat);
        h.advanceClock(100);
        h.fireTimers();
        assert.equal(h.faded, true, 'a fresh sample keeps the cat faded');

        h.advanceClock(400);
        h.fireTimers();
        assert.equal(h.faded, false, 'the last sample expired without another boundary event');
        assert.equal(h.passthrough, true);
        assert.equal(h.timers.size, 0);
    });
}

test('the breathing-ball appearance keeps its return click', () => {
    const h = harness();
    h.container.setAttribute(APPEARANCE_ATTR, 'ball');
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    assert.equal(h.controller.isLocked(h.button), true);
    assert.equal(h.passthrough, false);
    assert.equal(h.button.getAttribute('tabindex'), null);
    assert.equal(h.button.getAttribute('aria-disabled'), null);
    for (const [type, pointerType, prevented, stopped] of [
        ['pointerdown', 'mouse', true, true], ['mousedown', 'mouse', true, true],
        ['pointerdown', 'touch', false, true], ['touchstart', 'touch', false, true],
        ['click', 'touch', false, false],
    ]) {
        const effects = [];
        h.emit(type, { type, pointerType,
            target: { closest: selector => selector === '.neko-idle-return-btn' ? h.button : null },
            preventDefault() { effects.push('prevented'); },
            stopImmediatePropagation() { effects.push('stopped'); },
        });
        assert.equal(effects.includes('prevented'), prevented, type);
        assert.equal(effects.includes('stopped'), stopped, type);
    }
});

test('a locked cat returns to its previous keyboard and accessibility state when released', () => {
    const h = harness();
    h.button.setAttribute('tabindex', '2');
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    assert.equal(h.button.getAttribute('tabindex'), '-1');
    assert.equal(h.button.getAttribute('aria-disabled'), 'true');

    h.controller.applyLock(h.button, false);
    assert.equal(h.button.getAttribute('tabindex'), '2');
    assert.equal(h.button.getAttribute('aria-disabled'), null);
});

test('an occasional desktop sample does not expire a fade controlled by the page', () => {
    const h = harness();
    const nearCat = { clientX: 10, clientY: 10 };
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('mousemove', nearCat);
    h.fireTimers();
    h.emit('neko:edge-peek-cursor-move', { detail: nearCat });
    assert.equal(h.timers.size, 0);
    h.advanceClock(500);
    h.fireTimers();
    assert.equal(h.faded, true);
});

test('page movement cancels the expiry when it takes over a desktop fade', () => {
    const h = harness();
    const nearCat = { clientX: 10, clientY: 10 };
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('neko:edge-peek-cursor-move', { detail: nearCat });
    h.fireTimers();
    assert.equal(h.timers.size, 1);

    h.emit('mousemove', nearCat);
    assert.equal(h.timers.size, 0);
    h.advanceClock(500);
    h.fireTimers();
    assert.equal(h.faded, true);
});

test('a fade started after native handoff expires when desktop samples stop', () => {
    const h = harness();
    const nearCat = { detail: { clientX: 10, clientY: 10 } };
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('neko:edge-peek-cursor-move', nearCat);
    h.emit('blur');
    assert.equal(h.faded, false);

    h.emit('neko:edge-peek-cursor-move', nearCat);
    h.advanceClock(900);
    h.emit('neko:edge-peek-cursor-move', nearCat);
    h.advanceClock(100);
    h.fireTimers();
    assert.equal(h.faded, true);

    h.advanceClock(400);
    h.fireTimers();
    assert.equal(h.faded, false);
    assert.equal(h.passthrough, true);
});

test('a stale desktop sample cannot start a hover fade', () => {
    const h = harness();
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('neko:edge-peek-cursor-move', { detail: { clientX: 10, clientY: 10 } });
    h.advanceClock(1000);
    h.fireTimers();
    assert.equal(h.faded, false);
    assert.equal(h.timers.size, 0);
});

test('the goodbye appearance event immediately updates a locked edge peek', () => {
    const h = harness();
    const changes = [];
    Object.assign(h.button, {
        dataset: {}, getAttribute: () => null, setAttribute() {}, removeAttribute() {}, querySelector: () => null,
    });
    h.container.querySelector = selector => selector === '.neko-idle-return-btn' ? h.button : null;
    const document = { querySelectorAll: () => [h.container] };
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/app/app-ui/return-transitions.js'), 'utf8'), {
        window: h.window, document,
    });
    const I = h.window.__appUiParts;
    Object.assign(I, {
        NEKO_GOODBYE_IDLE_APPEARANCE_ATTR: APPEARANCE_ATTR,
        NEKO_GOODBYE_IDLE_APPEARANCE_BALL: 'ball',
        NEKO_GOODBYE_IDLE_APPEARANCE_CAT: 'cat',
        normalizeNekoGoodbyeIdleAppearance: mode => mode === 'ball' ? 'ball' : 'cat',
        scheduleIdleReturnBallDesktopBridge() {}, getVisibleIdleReturnBallContainer: () => null,
        publishCatLocalActive() {},
    });
    h.window.addEventListener('neko:edge-peek-passthrough-changed', event => changes.push(event.detail.active));
    I.applyGoodbyeIdleAppearanceToReturnButton(h.container, 'ball');
    h.controller.begin({ button: h.button, container: h.container, mode: 'live2d-edge-peek', phase: 'peeking' });
    assert.equal(h.passthrough, false);

    h.emit('neko:goodbye-idle-appearance', { detail: { mode: 'cat' } });
    assert.equal(h.controller.isLocked(h.button), true);
    assert.equal(h.passthrough, true);
    assert.deepEqual(changes, [true]);

    h.emit('neko:goodbye-idle-appearance', { detail: { mode: 'ball' } });
    assert.equal(h.passthrough, false);
    assert.deepEqual(changes, [true, false]);
});

test('avatar presentation updates passthrough when it changes a locked return button appearance', () => {
    const h = harness();
    h.button.closest = () => h.container;
    h.button.setAttribute = () => {};
    const context = vm.createContext({
        _NEKO_GOODBYE_IDLE_APPEARANCE_ATTR: APPEARANCE_ATTR,
        _NEKO_GOODBYE_IDLE_APPEARANCE_BALL: 'ball', _NEKO_GOODBYE_IDLE_APPEARANCE_CAT: 'cat',
    });
    vm.runInContext(fs.readFileSync(path.join(__dirname, '../../static/avatar/avatar-ui-buttons/idle-assets-and-question.js'), 'utf8'), context);
    context.window = h.window;
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    assert.equal(h.passthrough, true);
    context._setNekoGoodbyeIdleAppearanceForButton(h.button, 'ball');
    assert.equal(h.passthrough, false);
    context._setNekoGoodbyeIdleAppearanceForButton(h.button, 'cat');
    assert.equal(h.passthrough, true);
});

test('removing a locked return ball releases timers, lock state and observer', () => {
    const h = harness();
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('mousemove', { clientX: 10, clientY: 10 });
    assert.equal(h.controller.isAnyLocked(), true);
    assert.equal(h.observing, true);
    h.remove();
    assert.equal(h.controller.isActive(), false);
    assert.equal(h.controller.isAnyLocked(), false);
    assert.equal(h.timers.size, 0);
    assert.equal(h.observing, false);
    assert.equal(h.container.style.cursor, 'grab');
});

test('a same-turn detached ball cannot block input before the observer runs', () => {
    const h = harness();
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.container.isConnected = false;
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), false);
    assert.equal(h.controller.isAnyLocked(), false);
    assert.equal(h.observing, false);
});

for (const type of ['touchstart', 'pointerdown', 'mousedown', 'click']) {
    test(`a locked return button suppresses ${type} events that bypass hit testing`, () => {
        const h = harness();
        h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
        let prevented = false, stopped = false;
        h.emit(type, {
            type, isTrusted: true,
            target: { closest: selector => selector === `.${PASSTHROUGH_CLASS}` && h.passthrough ? h.container : null },
            preventDefault() { prevented = true; },
            stopImmediatePropagation() { stopped = true; },
        });
        assert.equal(stopped, true);
        assert.equal(prevented, true);
    });
}

test('internal return button clicks can recall a locked cat', () => {
    const h = harness();
    h.controller.begin({ button: h.button, container: h.container, phase: 'peeking' });
    h.emit('click', {
        type: 'click', isTrusted: false,
        target: { closest: selector => selector === `.${PASSTHROUGH_CLASS}` ? h.container : null },
        preventDefault() { assert.fail('programmatic recall was prevented'); },
        stopImmediatePropagation() { assert.fail('programmatic recall was intercepted'); },
    });
    assert.equal(h.passthrough, true);
});

test('native edge placements register the controller and hide clears both native and drag-edge locks', () => {
    const h = harness();
    const art = h.container.querySelector();
    art.style = { removeProperty() {} };
    h.button.querySelector = () => art;
    h.container.querySelector = selector => selector === '.neko-idle-return-btn' ? h.button : art;
    h.container.style.removeProperty = function (name) { delete this[name]; };
    h.container.removeAttribute = () => {};
    h.container.setAttribute = () => {};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/app/app-ui/return-transitions.js'), 'utf8'), { window: h.window });
    const I = h.window.__appUiParts;
    I.scheduleIdleReturnBallDesktopBridge = () => {};
    assert.equal(I.applyNekoIdleCat1EdgePeek(h.container, { edge: 'left', left: -20, top: 30 }), true);
    assert.equal(h.controller.isLocked(h.button), true);
    assert.equal(h.controller.getActiveEdge(h.button), 'left');
    h.emit('mousemove', { clientX: 10, clientY: 10 });
    assert.equal(h.timers.size, 1);
    I.hideReturnBallContainer(h.container);
    assert.equal(h.container.isConnected, true);
    assert.equal(h.container.style.display, 'none');
    assert.equal(h.controller.isAnyLocked(), false);
    assert.equal(h.timers.size, 0);
    assert.equal(h.button.classList.contains('is-cat1-edge-peek-left'), false);
    assert.equal(h.observing, false);
    h.container.style.display = 'block';
    h.controller.begin({ button: h.button, container: h.container, mode: 'drag-edge', phase: 'peeking' });
    I.hideReturnBallContainer(h.container);
    assert.equal(h.controller.isAnyLocked(), false, 'the shared hide path also clears renderer drag-edge entries');
});

for (const reason of ['disabled', 'switch-container', 'presentation-takeover']) {
test(`native drag cleanup releases only its edge-peek state: ${reason}`, () => {
    const h = harness();
    const art = h.container.querySelector();
    art.style = { removeProperty() {} };
    h.button.querySelector = () => art;
    h.container.querySelector = selector => selector === '.neko-idle-return-btn' ? h.button : art;
    h.container.style.removeProperty = function () {};
    h.container.removeEventListener = () => {};
    h.container.removeAttribute = () => {};
    h.container.setAttribute = () => {};
    h.container.addEventListener = () => {};
    h.window.removeEventListener = () => {};
    h.window.__NEKO_MULTI_WINDOW__ = true;
    h.window.nekoPetDrag = {};
    const document = { body: { dataset: {} }, documentElement: {}, addEventListener() {}, removeEventListener() {} };
    const context = vm.createContext({ window: h.window, document });
    for (const file of ['return-transitions.js', 'return-window-drag.js']) {
        vm.runInContext(fs.readFileSync(path.join(__dirname, '../../static/app/app-ui', file), 'utf8'), context);
    }
    const I = h.window.__appUiParts;
    I.ensureMultiWindowReturnBallDrag(h.container);
    const oldState = I.multiWindowReturnBallDragState;
    I.applyNekoIdleCat1EdgePeek(h.container, { edge: 'left', left: -20, top: 30 });
    const takenOver = reason === 'presentation-takeover';
    if (takenOver) {
        h.controller.begin({ button: h.button, container: h.container, mode: 'desktop-window', phase: 'peeking' });
    }
    h.emit('mousemove', { clientX: 10, clientY: 10 });
    assert.equal(h.timers.size, 1);
    assert.equal(h.controller.isAnyLocked(), true);
    const nextContainer = { isConnected: true, addEventListener() {} };
    if (reason !== 'switch-container') h.window.__NEKO_DISABLE_NATIVE_RETURN_BALL_DRAG__ = true;
    I.ensureMultiWindowReturnBallDrag(reason === 'switch-container' ? nextContainer : h.container);
    assert.equal(h.container.isConnected, true, 'the old DOM remains connected');
    assert.notEqual(I.multiWindowReturnBallDragState, oldState);
    assert.equal(oldState.dragSessionToken, 1);
    assert.equal(h.controller.isAnyLocked(), takenOver);
    assert.equal(h.controller.shouldBlockReturnBallDrag(h.button, h.container), takenOver);
    assert.equal(h.timers.size, takenOver ? 1 : 0);
    assert.equal(h.button.classList.contains('is-cat1-edge-peek-left'), false);
    assert.equal(h.button.querySelector('.neko-idle-return-art').style.removeProperty !== undefined, true);
    assert.equal(h.observing, takenOver);
    assert.equal(h.container.style.cursor, takenOver ? 'default' : 'grab');
    if (reason === 'switch-container') assert.equal(I.multiWindowReturnBallDragState.container, nextContainer);
    else assert.equal(I.multiWindowReturnBallDragState, null);
    h.fireTimers();
    assert.equal(h.faded, takenOver);
});
}
