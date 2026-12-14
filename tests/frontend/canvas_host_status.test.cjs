'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../static/app/app-canvas-host.js'), 'utf8');
const message = '画布状态未能切换。';
const healthy = { context: 'viewport', active: true, ready: true, documentEpoch: 3 };
const settle = () => new Promise(resolve => setImmediate(resolve));
function deferred() {
    let resolve;
    const promise = new Promise(done => { resolve = done; });
    return { promise, resolve };
}

// Minimal standard DOM node semantics, including replacement creating new text
// nodes even when another writer supplies the same text.
class Node {
    constructor(nodeType = 1, value = '') {
        this.nodeType = nodeType; this.value = value; this.parentNode = null; this.childNodes = [];
    }
    get textContent() { return this.nodeType === 3 ? this.value : this.childNodes.map(node => node.textContent).join(''); }
    set textContent(value) {
        if (this.nodeType === 3) this.value = String(value);
        else this.replaceChildren(...(value ? [new Node(3, String(value))] : []));
    }
    appendChild(node) {
        if (node.parentNode) node.parentNode.removeChild(node);
        this.childNodes.push(node); node.parentNode = this; return node;
    }
    removeChild(node) {
        assert.equal(node.parentNode, this);
        this.childNodes.splice(this.childNodes.indexOf(node), 1); node.parentNode = null; return node;
    }
    replaceChildren(...nodes) {
        for (const node of [...this.childNodes]) this.removeChild(node);
        for (const node of nodes) this.appendChild(node);
    }
}

function harness({ initial = Promise.resolve(healthy), acknowledge = () => Promise.resolve(), initialStatus = '', autoReady = true, toast } = {}) {
    const root = new Node(), status = new Node(), events = new Map(), ready = [];
    status.textContent = initialStatus;
    let subscriber, rendererReady;
    const document = { readyState: 'complete', documentElement: { lang: 'zh-CN' },
        createTextNode: value => new Node(3, String(value)),
        getElementById: id => id === 'neko-canvas-root' ? root : status };
    const window = { t: () => message, ...(toast ? { showStatusToast: toast } : {}),
        addEventListener: (name, callback) => events.set(name, callback),
        removeEventListener: name => events.delete(name), dispatchEvent() {},
        CustomEvent: class { constructor(type) { this.type = type; } },
        nekoCanvasHost: { getState: () => initial, subscribe: callback => { subscriber = callback; return () => {}; },
            setActive() { assert.fail('resident status handling cannot toggle the host'); },
            ready(result) { ready.push(result); return acknowledge(); } },
        NekoChatWindow: { mountCanvasSurface(_root, _state, onReady) { rendererReady = onReady; if (autoReady) onReady(); }, unmountCanvasSurface() {} } };
    vm.runInNewContext(source, { window, document, Promise, CustomEvent: window.CustomEvent });
    return { status, document, ready, finish: error => rendererReady(error), locale: () => events.get('localechange')?.(),
        emit: state => subscriber(state), dispose: () => events.get('pagehide')?.() };
}

test('host state errors do not fail an initializing page and its later successful mount can report ready', async () => {
    const h = harness({ initial: Promise.resolve({ ...healthy, error: 'transition-failed' }), autoReady: false });
    await settle(); assert.equal(h.ready.length, 0);
    h.finish(); await settle(); assert.equal(h.ready.length, 1); assert.equal(h.ready[0].ready, true);
});

test('repeated host broadcasts and locale refresh do not repeat a toast until a new error incident', async () => {
    const toasts = [], h = harness({ toast: (...args) => toasts.push(args), initial: Promise.resolve({ context: 'pet', active: true }) });
    await settle();
    const state = { context: 'pet', active: true, error: 'transition-failed' };
    h.emit(state); h.emit(state); h.locale(); assert.equal(toasts.length, 1);
    h.emit({ ...state, error: 'another-failure' }); assert.equal(toasts.length, 2);
    h.emit({ ...state, error: undefined }); h.emit(state); assert.equal(toasts.length, 3);
    assert.equal(h.ready.length, 0);
});

test('a confirmed healthy ready state clears the host error after recovery', async () => {
    const h = harness(); await settle();
    h.emit({ ...healthy, error: 'viewport-host-unavailable' });
    assert.equal(h.status.textContent, message);
    h.emit(healthy);
    assert.equal(h.status.textContent, '');
    assert.equal(h.ready.length, 1); assert.equal(h.ready[0].ready, true);
});

test('an error or a state without confirmed readiness never clears the failure', async () => {
    const h = harness(); await settle();
    h.emit({ ...healthy, error: 'viewport-not-ready' });
    for (const ready of [false, undefined]) {
        h.emit({ ...healthy, ready }); assert.equal(h.status.textContent, message);
    }
    h.emit({ ...healthy, error: 'viewport-bounds-unavailable' });
    assert.equal(h.status.textContent, message);
});

test('healthy host state leaves pre-existing and externally replaced status messages alone', async () => {
    const h = harness({ initialStatus: 'External status' }); await settle();
    assert.equal(h.status.textContent, 'External status');
    for (const replacement of ['Save failed', message]) {
        h.emit({ ...healthy, error: 'viewport-host-unavailable' });
        h.status.textContent = replacement;
        h.emit(healthy);
        assert.equal(h.status.textContent, replacement);
    }
    h.emit({ ...healthy, error: 'viewport-host-unavailable' });
    h.status.childNodes[0].textContent = 'External replacement in the same node';
    h.emit(healthy);
    assert.equal(h.status.textContent, 'External replacement in the same node');
});

test('recovery removes only the host text while preserving another appended message', async () => {
    const h = harness(); await settle();
    h.emit({ ...healthy, error: 'viewport-host-unavailable' });
    h.status.appendChild(h.document.createTextNode('External status'));
    h.emit(healthy);
    assert.equal(h.status.textContent, 'External status');
});

test('a stale initial healthy response cannot clear a newer pushed error', async () => {
    const initial = deferred(), h = harness({ initial: initial.promise });
    h.emit(healthy); h.emit({ ...healthy, error: 'viewport-host-unavailable' });
    initial.resolve(healthy); await settle();
    assert.equal(h.status.textContent, message);
});

test('a late ready acknowledgement cannot clear a newer error', async () => {
    const acknowledgement = deferred(), h = harness({ acknowledge: () => acknowledgement.promise }); await settle();
    h.emit({ ...healthy, error: 'viewport-host-unavailable' });
    acknowledgement.resolve(); await settle();
    assert.equal(h.status.textContent, message);
});

test('a disposed document ignores late healthy host state', async () => {
    const h = harness(); await settle();
    h.emit({ ...healthy, error: 'viewport-host-unavailable' }); h.dispose();
    h.emit(healthy); assert.equal(h.status.textContent, message);
});
