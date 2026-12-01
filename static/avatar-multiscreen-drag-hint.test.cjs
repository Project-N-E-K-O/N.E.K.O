const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, 'avatar/avatar-multiscreen-drag-hint.js'), 'utf8');

function createElement(tagName, ownerDocument) {
    const listeners = new Map();
    const element = {
        tagName: tagName.toUpperCase(),
        children: [],
        className: '',
        id: '',
        style: {},
        textContent: '',
        attributes: {},
        classList: {
            values: new Set(),
            add(value) {
                this.values.add(value);
            },
            contains(value) {
                return this.values.has(value);
            }
        },
        appendChild(child) {
            this.children.push(child);
            child.parentNode = this;
            if (child.id) ownerDocument._elementsById.set(child.id, child);
            return child;
        },
        remove() {
            if (this.id) ownerDocument._elementsById.delete(this.id);
            if (this.parentNode) {
                this.parentNode.children = this.parentNode.children.filter(child => child !== this);
            }
        },
        setAttribute(name, value) {
            this.attributes[name] = value;
        },
        addEventListener(type, listener) {
            listeners.set(type, listener);
        },
        click() {
            const listener = listeners.get('click');
            if (listener) listener();
        }
    };
    return element;
}

function createDocument() {
    const document = {
        _elementsById: new Map(),
        createElement(tagName) {
            return createElement(tagName, document);
        },
        getElementById(id) {
            return document._elementsById.get(id) || null;
        }
    };
    document.head = createElement('head', document);
    document.body = createElement('body', document);
    return document;
}

function createContext({ displays, getCurrentDisplay, toastBridge, now = Date.now } = {}) {
    const document = createDocument();
    const storage = new Map();
    const currentDisplayGetter = getCurrentDisplay || (async () => displays[0]);
    const window = Object.assign(new EventTarget(), {
        innerWidth: 1000,
        innerHeight: 800,
        localStorage: {
            getItem(key) {
                return storage.has(key) ? storage.get(key) : null;
            },
            setItem(key, value) {
                storage.set(key, String(value));
            }
        },
        electronScreen: {
            async getAllDisplays() {
                return displays;
            },
            async getCurrentDisplay() {
                return currentDisplayGetter();
            },
            async moveWindowToDisplay() {},
            ...toastBridge
        }
    });
    const context = vm.createContext({
        window,
        document,
        Date: { now },
        JSON,
        Number,
        Promise,
        setTimeout() {},
        requestAnimationFrame(callback) {
            callback();
        }
    });
    vm.runInContext(source, context, { filename: 'avatar-multiscreen-drag-hint.js' });
    return { window, document };
}

const twoDisplays = [
    { id: 1, screenX: 0, screenY: 0, width: 1000, height: 800 },
    { id: 2, screenX: 1000, screenY: 0, width: 900, height: 800 }
];

const approachRightEdge = { startScreenX: 620, startScreenY: 400, screenX: 860, screenY: 400 };

for (const action of ['ack', 'never']) {
    test(`the desktop toast returns ${action} so the Pet page persists it`, async () => {
        const requests = [];
        let closeCalls = 0;
        const { window, document } = createContext({
            displays: twoDisplays,
            toastBridge: {
                async openAvatarDragHint(requestId, text) {
                    requests.push({ requestId, text });
                    return action;
                },
                closeAvatarDragHint() { closeCalls += 1; }
            }
        });
        const hint = window.NekoAvatarMultiScreenDragHint;
        assert.equal(await hint.recordPointerEdgeApproach('live2d', approachRightEdge), true);
        assert.equal(requests.length, 1);
        assert.equal(requests[0].text.title, 'Move YUI to another screen');
        assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
        const state = hint._readState();
        assert.equal(action === 'ack' ? state.snoozeUntil > Date.now() : state.never, true);
        assert.equal(closeCalls, 0, 'the toast already closed');
    });
}

test('the native display switch closes the desktop toast and snoozes it for three days', async () => {
    const threeDays = 3 * 24 * 60 * 60 * 1000;
    let currentTime = 100000;
    let failToast;
    const closed = [];
    const { window, document } = createContext({
        displays: twoDisplays,
        now: () => currentTime,
        toastBridge: {
            openAvatarDragHint: () => new Promise(resolve => { failToast = resolve; }),
            closeAvatarDragHint: requestId => closed.push(requestId)
        }
    });
    const hint = window.NekoAvatarMultiScreenDragHint;
    assert.equal(await hint.recordPointerEdgeApproach('live2d', approachRightEdge), true);
    window.dispatchEvent(new Event('neko:pet-display-switched'));
    failToast('fallback');
    await Promise.resolve();
    assert.deepEqual(closed, [1]);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);

    const snoozeUntil = currentTime + threeDays;
    assert.equal(hint._readState().snoozeUntil, snoozeUntil);
    currentTime = snoozeUntil - 1;
    assert.equal(await hint.recordPointerEdgeApproach('live2d', approachRightEdge), false);
    window.dispatchEvent(new Event('neko:pet-display-switched'));
    assert.equal(hint._readState().snoozeUntil, snoozeUntil, 'crossing without an open hint leaves the deadline in place');
    currentTime = snoozeUntil;
    assert.equal(await hint.recordPointerEdgeApproach('live2d', approachRightEdge), true);
});

test('the model display-switch callback snoozes an open inline prompt like the ack button', async () => {
    const currentTime = 100000;
    const { window, document } = createContext({ displays: twoDisplays, now: () => currentTime });
    const hint = window.NekoAvatarMultiScreenDragHint;
    assert.equal(await hint.recordPointerEdgeApproach('live2d', approachRightEdge), true);
    assert.ok(document.getElementById('avatar-multiscreen-drag-hint'));
    hint.markDisplaySwitchSuccess('live2d');
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
    assert.equal(hint._readState().snoozeUntil - currentTime, 3 * 24 * 60 * 60 * 1000);
});

test('pointer events from the drag that already switched displays cannot reopen the hint', async () => {
    const { window, document } = createContext({ displays: twoDisplays });
    const hint = window.NekoAvatarMultiScreenDragHint;
    const pointer = { ...approachRightEdge, startedAt: Date.now() - 100 };
    window.dispatchEvent(new Event('neko:pet-display-switched'));
    assert.equal(await hint.recordPointerEdgeApproach('live2d', pointer), false);
    assert.equal(await hint.recordPointerEdgeRelease('live2d', pointer), false);
    assert.equal(hint._readState().recentMissCount, 0);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
    assert.equal(await hint.recordPointerEdgeApproach('live2d', {
        ...pointer, startedAt: hint._readState().successAt + 1
    }), true);
});

test('a completed display switch prevents an earlier edge check from opening a toast', async () => {
    let resolveDisplay;
    let signalChecking;
    const checking = new Promise(resolve => { signalChecking = resolve; });
    const display = new Promise(resolve => { resolveDisplay = resolve; });
    const { window, document } = createContext({
        displays: twoDisplays,
        getCurrentDisplay() {
            signalChecking();
            return display;
        }
    });
    const hint = window.NekoAvatarMultiScreenDragHint;
    const earlierApproach = hint.recordPointerEdgeApproach('live2d', approachRightEdge);
    await checking;
    hint.markDisplaySwitchSuccess('live2d');
    resolveDisplay(twoDisplays[0]);
    assert.equal(await earlierApproach, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});

test('the inline prompt is shown when the desktop toast is unavailable', async () => {
    let closeCalls = 0;
    const { window, document } = createContext({
        displays: twoDisplays,
        toastBridge: {
            async openAvatarDragHint() { throw new Error('Toast unavailable'); },
            closeAvatarDragHint() { closeCalls += 1; }
        }
    });
    assert.equal(await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('live2d', approachRightEdge), true);
    const prompt = document.getElementById('avatar-multiscreen-drag-hint');
    assert.ok(prompt);
    prompt.children[2].children[1].click();
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
    assert.equal(closeCalls, 0, 'the rejected request already ended');
});

for (const action of ['ack', 'never']) {
    test(`the ${action} button closes the prompt and persists its reminder preference`, async () => {
        const { window, document } = createContext({ displays: twoDisplays });
        const hint = window.NekoAvatarMultiScreenDragHint;
        await hint.recordPointerEdgeApproach('live2d', {
            startScreenX: 620, startScreenY: 400, screenX: 860, screenY: 400
        });
        const prompt = document.getElementById('avatar-multiscreen-drag-hint');
        const actions = prompt.children[2];
        actions.children[action === 'ack' ? 1 : 0].click();

        assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
        const state = hint._readState();
        if (action === 'ack') {
            assert.ok(state.snoozeUntil > Date.now());
            assert.notEqual(state.never, true);
        } else {
            assert.equal(state.never, true);
        }
        assert.equal(await hint.recordDisplaySwitchMiss('live2d'), false);
        assert.equal(await hint.recordDisplaySwitchMiss('live2d'), false);
        assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
    });
}

test('pointer edge release intent shows the drag hint after repeated attempts', async () => {
    const { window, document } = createContext({ displays: twoDisplays });
    const pointer = {
        startScreenX: 820,
        startScreenY: 400,
        screenX: 998,
        screenY: 400
    };

    const first = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('vrm', pointer);
    const second = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('vrm', pointer);

    assert.equal(first, false);
    assert.equal(second, true);
    assert.ok(document.getElementById('avatar-multiscreen-drag-hint'));
});

test('pointer edge approach shows the drag hint immediately on adjacent edge', async () => {
    const { window, document } = createContext({ displays: twoDisplays });

    const result = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('vrm', {
        startScreenX: 620,
        startScreenY: 400,
        screenX: 860,
        screenY: 400
    });

    assert.equal(result, true);
    assert.ok(document.getElementById('avatar-multiscreen-drag-hint'));
});

test('pointer edge approach ignores edges without an adjacent display', async () => {
    const { window, document } = createContext({
        displays: [
            twoDisplays[0],
            { id: 2, screenX: 1000, screenY: 600, width: 900, height: 800 }
        ]
    });

    const result = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('mmd', {
        startScreenX: 620,
        startScreenY: 100,
        screenX: 860,
        screenY: 100
    });

    assert.equal(result, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});

test('pointer edge approach coalesces in-flight checks to the latest pointer', async () => {
    let resolveDisplay;
    const displayReady = new Promise(resolve => {
        resolveDisplay = resolve;
    });
    let currentDisplayCalls = 0;
    const { window, document } = createContext({
        displays: twoDisplays,
        async getCurrentDisplay() {
            currentDisplayCalls += 1;
            await displayReady;
            return twoDisplays[0];
        }
    });

    const first = window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('vrm', {
        startScreenX: 100,
        startScreenY: 400,
        screenX: 180,
        screenY: 400
    });
    const stale = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('vrm', {
        startScreenX: 120,
        startScreenY: 400,
        screenX: 240,
        screenY: 400
    });
    const latest = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeApproach('vrm', {
        startScreenX: 620,
        startScreenY: 400,
        screenX: 860,
        screenY: 400
    });

    assert.equal(stale, false);
    assert.equal(latest, false);
    resolveDisplay();

    assert.equal(await first, true);
    assert.equal(currentDisplayCalls, 2);
    assert.ok(document.getElementById('avatar-multiscreen-drag-hint'));
});

test('pointer edge release intent ignores edge drags without an adjacent display', async () => {
    const { window, document } = createContext({ displays: [twoDisplays[0]] });

    const result = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('mmd', {
        startScreenX: 820,
        startScreenY: 400,
        screenX: 998,
        screenY: 400
    });

    assert.equal(result, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});

test('pointer edge release intent ignores movement away from the edge', async () => {
    const { window, document } = createContext({ displays: twoDisplays });

    const result = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('live2d', {
        startScreenX: 998,
        startScreenY: 400,
        screenX: 900,
        screenY: 400
    });

    assert.equal(result, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});

test('pointer edge release intent ignores releases outside adjacent display span', async () => {
    const { window, document } = createContext({
        displays: [
            twoDisplays[0],
            { id: 2, screenX: 1000, screenY: 600, width: 900, height: 800 }
        ]
    });

    const pointer = {
        startScreenX: 820,
        startScreenY: 100,
        screenX: 998,
        screenY: 100
    };
    const first = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('mmd', pointer);
    const second = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('mmd', pointer);

    assert.equal(first, false);
    assert.equal(second, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});

test('pointer edge release intent keeps secondary edge candidates at corners', async () => {
    const { window, document } = createContext({ displays: twoDisplays });
    const pointer = {
        startScreenX: 900,
        startScreenY: 600,
        screenX: 998,
        screenY: 799
    };

    const first = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('vrm', pointer);
    const second = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('vrm', pointer);

    assert.equal(first, false);
    assert.equal(second, true);
    assert.ok(document.getElementById('avatar-multiscreen-drag-hint'));
});

test('pointer edge release intent skips a miss already recorded during the same drag', async () => {
    const { window, document } = createContext({ displays: twoDisplays });
    const startedAt = Date.now();

    const existingMiss = await window.NekoAvatarMultiScreenDragHint.recordDisplaySwitchMiss('vrm');
    const edgeMiss = await window.NekoAvatarMultiScreenDragHint.recordPointerEdgeRelease('vrm', {
        startedAt,
        startScreenX: 820,
        startScreenY: 400,
        screenX: 998,
        screenY: 400
    });

    assert.equal(existingMiss, false);
    assert.equal(edgeMiss, false);
    assert.equal(document.getElementById('avatar-multiscreen-drag-hint'), null);
});
