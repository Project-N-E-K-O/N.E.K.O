const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const curtainSource = fs.readFileSync(path.join(projectRoot, 'static', 'gal', 'gal-curtain.js'), 'utf8');

// Two windows sharing one BroadcastChannel bus and one manual clock: the character's window
// (curtain host) and the desktop chat window (where the theater runs).
function createBus() {
    const objects = [];
    class Channel {
        constructor(name) { this.name = name; this.onmessage = null; this.closed = false; objects.push(this); }
        postMessage(data) {
            const copy = JSON.parse(JSON.stringify(data));
            objects.filter((o) => o !== this && o.name === this.name && !o.closed && o.onmessage)
                .forEach((o) => o.onmessage({ data: copy }));
        }
        close() { this.closed = true; }
    }
    return { Channel };
}

function fakeElement() {
    const classes = new Set();
    return {
        style: {}, children: [], textContent: '', innerHTML: '',
        classList: {
            add: (c) => classes.add(c), remove: (c) => classes.delete(c),
            contains: (c) => classes.has(c), toggle: (c, on) => (on ? classes.add(c) : classes.delete(c)),
        },
        set className(v) { classes.clear(); String(v).split(/\s+/).filter(Boolean).forEach((c) => classes.add(c)); },
        appendChild(n) { this.children.push(n); return n; },
        addEventListener() {}, setAttribute() {}, remove() {},
    };
}

function createWindow(bus, clock, { host }) {
    const listeners = {};
    const intervals = [];
    const body = fakeElement();
    const document = {
        body,
        head: fakeElement(),
        getElementById: (id) => (id === 'live2d-container' ? fakeElement() : null),
        createElement: () => fakeElement(),
        addEventListener() {},
    };
    const refreshes = [];
    const window = {
        document,
        localStorage: { getItem: () => null, setItem() {} },
        BroadcastChannel: bus.Channel,
        location: { pathname: host ? '/' : '/chat' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent(ev) { (listeners[ev.type] || []).forEach((fn) => fn(ev)); },
        CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
        setInterval(fn, ms) { intervals.push({ fn, ms, next: clock.now + ms, live: true }); return intervals.length; },
        clearInterval(id) { if (intervals[id - 1]) intervals[id - 1].live = false; },
        setTimeout: () => 0,
        clearTimeout() {},
        fetch: () => Promise.resolve({ json: () => ({ ok: false }) }),
        Date: { now: () => clock.now },
        Audio: function Audio() {},
        nekoTheaterRuntime: { isActive: () => false, refresh: () => refreshes.push(clock.now) },
    };
    window.window = window;
    vm.createContext(window);
    vm.runInContext(curtainSource, window);
    return {
        window,
        refreshes,
        curtain: window.nekoGalCurtain,
        stage(detail) { window.dispatchEvent(new window.CustomEvent('neko:theater-stage', { detail })); },
        tick(now) {
            intervals.forEach((t) => { while (t.live && t.next <= now) { t.next += t.ms; t.fn(); } });
        },
    };
}

function setup() {
    const clock = { now: 1000 };
    const bus = createBus();
    const host = createWindow(bus, clock, { host: true });
    const chat = createWindow(bus, clock, { host: false });
    // The theater's own channel in the chat window (app-theater-runtime.js emitStage).
    const runtimeChannel = new bus.Channel('neko-gal-curtain');
    const emit = (detail) => { chat.stage(detail); runtimeChannel.postMessage(detail); };
    const advance = (ms) => {
        const end = clock.now + ms;
        while (clock.now < end) { clock.now += 250; chat.tick(clock.now); host.tick(clock.now); }
    };
    return { clock, host, chat, emit, advance };
}

test('the curtain stays up while the chat window beats, and closes with the show', () => {
    const { host, chat, emit, advance } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    assert.equal(host.curtain.state().active, true);
    assert.equal(chat.curtain.state().active, true);
    advance(30000);
    assert.equal(host.curtain.state().active, true, 'beats keep the show alive between sparse lines');
    emit({ kind: 'end', reason: 'test' });
    assert.equal(host.curtain.state().active, false);
    assert.equal(chat.curtain.state().active, false);
});

test('a chat window that dies (no beats, no end) closes the curtain after the timeout', () => {
    const { host, chat, emit, advance } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    advance(3000);
    assert.equal(host.curtain.state().active, true);
    chat.tick = () => {};   // its timers stop running
    advance(6000);
    assert.equal(host.curtain.state().active, true, 'not before the timeout');
    advance(6000);
    assert.equal(host.curtain.state().active, false);
});

test('narration state follows the host window; a stale beat gets an answer', () => {
    const { clock, host, chat, emit } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    assert.equal(chat.curtain.hidesNarration(), false);
    // The host announces a picture (as syncShowing does after setBg / showCg).
    const hostChannel = new host.window.BroadcastChannel('neko-gal-curtain');
    hostChannel.postMessage({ kind: 'curtain-showing', on: true });
    assert.equal(chat.curtain.hidesNarration(), true);
    assert.ok(chat.refreshes.length >= 1, 'the theater re-renders when it flips');
    // The host has no picture: the next beat (showing: true) is answered with on: false.
    clock.now += 1000;
    chat.tick(clock.now);
    assert.equal(chat.curtain.hidesNarration(), false);
    // The host window itself never hid narration (no picture), and the end clears both.
    assert.equal(host.curtain.hidesNarration(), false);
    emit({ kind: 'end', reason: 'test' });
    assert.equal(chat.curtain.hidesNarration(), false);
});
