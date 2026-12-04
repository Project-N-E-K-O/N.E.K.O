const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const projectRoot = path.resolve(__dirname, '..', '..');
const curtainSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'curtain.js'), 'utf8');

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

function createWindow(bus, clock, { host, runtime, timeouts, active = false }) {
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
    const channels = [];
    class WindowChannel extends bus.Channel {
        constructor(name) { super(name); channels.push(this); }
    }
    const window = {
        document,
        localStorage: { getItem: () => null, setItem() {} },
        BroadcastChannel: WindowChannel,
        location: { pathname: host ? '/' : '/chat' },
        addEventListener(type, fn) { (listeners[type] = listeners[type] || []).push(fn); },
        dispatchEvent(ev) { (listeners[ev.type] || []).forEach((fn) => fn(ev)); },
        CustomEvent: function CustomEvent(type, init) { this.type = type; this.detail = init && init.detail; },
        setInterval(fn, ms) { intervals.push({ fn, ms, next: clock.now + ms, live: true }); return intervals.length; },
        clearInterval(id) { if (intervals[id - 1]) intervals[id - 1].live = false; },
        setTimeout: (fn, ms) => (timeouts ? timeouts.push({ fn, at: clock.now + ms }) : 0),
        clearTimeout(id) { if (timeouts && timeouts[id - 1]) timeouts[id - 1].fn = null; },
        confirm: () => true,
        nekoTheaterTransport: { requestJson: () => Promise.resolve({ ok: false, _status: 503 }) },
        Date: { now: () => clock.now },
        Audio: function Audio() {},
        nekoTheaterRuntime: runtime || { isActive: () => active, refresh: () => refreshes.push(clock.now) },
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
        // The window is gone: no timers, no message handlers.
        kill() { this.tick = () => {}; channels.forEach((c) => c.close()); },
        stageEvents() {
            const seen = [];
            window.addEventListener('neko:gal-stage', (ev) => seen.push(ev.detail));
            return seen;
        },
    };
}

function setup() {
    const clock = { now: 1000 };
    const bus = createBus();
    const host = createWindow(bus, clock, { host: true });
    // The chat window's own runtime runs the show (only the owning window beats).
    const chat = createWindow(bus, clock, { host: false, active: true });
    // The theater's own channel in the chat window (app-theater-runtime.js emitStage).
    const runtimeChannel = new bus.Channel('neko-gal-curtain');
    const emit = (detail) => { chat.stage(detail); runtimeChannel.postMessage(detail); };
    const advance = (ms) => {
        const end = clock.now + ms;
        while (clock.now < end) { clock.now += 250; chat.tick(clock.now); host.tick(clock.now); }
    };
    return { clock, host, chat, emit, advance, runtimeChannel };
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
    const { host, chat, emit, advance, runtimeChannel } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    advance(3000);
    assert.equal(host.curtain.state().active, true);
    chat.kill();
    runtimeChannel.close();
    advance(6000);
    assert.equal(host.curtain.state().active, true, 'not before the timeout');
    advance(6000);
    assert.equal(host.curtain.state().active, false);
});

test('a picture going up and away is announced; a stale beat gets an answer', () => {
    const { host, chat } = setup();
    // The host announces a picture (as syncShowing does after setBg / showCg).
    const hostChannel = new host.window.BroadcastChannel('neko-gal-curtain');
    hostChannel.postMessage({ kind: 'curtain-showing', on: true });
    hostChannel.postMessage({ kind: 'curtain-showing', on: false });
    // Nothing hangs off that announcement any more: narration is never hidden, and only the
    // presence of an answering host window drives the theater's re-render. The answer itself is
    // covered by 'the chat window knows whether a window really shows the curtain'.
    assert.equal(typeof chat.curtain.hidesNarration, 'undefined', 'the narration flag is gone');
    assert.equal(chat.curtain.state().host, false, 'an announcement alone is not a live host');
    chat.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    assert.equal(chat.curtain.state().active, true, 'the theater still runs without the flag');
});

test('narration is never hidden, in either window', () => {
    const { host, chat, emit } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    // The theater used to ask this to decide whether to hide the narration; the flag is gone
    // because the curtain no longer hides anything (the sticky chat box is mirrored instead).
    assert.equal(typeof chat.curtain.hidesNarration, 'undefined');
    assert.equal(typeof host.curtain.hidesNarration, 'undefined');
});

test('a hidden chat window whose timers are throttled still keeps the curtain up', () => {
    const { host, chat, emit, advance } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    advance(3000);
    // Intensive throttling: its timers fire about once a minute, message handlers still run.
    let last = 0;
    const tick = chat.tick;
    chat.tick = (now) => { if (now - last >= 60000) { last = now; tick(now); } };
    advance(10 * 60 * 1000);
    assert.equal(host.curtain.state().active, true, 'pings are answered from the message handler');
    emit({ kind: 'end', reason: 'test' });
    assert.equal(host.curtain.state().active, false);
});

test('a snapshot of another session replaces the show: the old one is closed first', () => {
    const { host, emit } = setup();
    const events = host.stageEvents();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: {} });
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 2, scene: {} });
    assert.deepEqual(events.map((e) => e.kind), ['begin'], 'same session: nothing restarts');
    emit({ kind: 'snapshot', storyId: 's2', sessionId: 'b', revision: 0, scene: {} });
    assert.deepEqual(events.map((e) => e.kind), ['begin', 'end', 'begin']);
    assert.equal(host.curtain.state().active, true);
    assert.equal(host.curtain.state().storyId, 's2');
});

test('a resumed snapshot tells the stage; a new opening does not', () => {
    const { host, emit } = setup();
    const events = host.stageEvents();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 3, scene: {}, resumed: true });
    assert.equal(events[0].kind, 'begin');
    assert.equal(events[0].resumed, true);
    emit({ kind: 'end', reason: 'test' });
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'b', revision: 0, scene: {} });
    assert.equal(events.at(-1).kind, 'begin');
    assert.equal(events.at(-1).resumed, undefined);
});

test('a slow end in the chat window does not close the curtain once the request was taken', async () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const timeouts = [];
    const ends = [];
    const host = createWindow(bus, clock, { host: true, timeouts });
    // The theater runs in the chat window and takes the end request (its end call is slow).
    createWindow(bus, clock, { host: false, runtime: { isActive: () => true, requestEnd: (o) => ends.push(o), refresh() {} } });
    host.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    host.curtain.requestEnd();
    await new Promise((r) => setImmediate(r));
    assert.equal(ends.length, 1);
    assert.equal(ends[0].confirmed, true);
    clock.now += 5000;
    timeouts.forEach((t) => { if (t.fn && t.at <= clock.now) t.fn(); });
    assert.equal(host.curtain.state().active, true, 'the theater decides once it acknowledged');
});

test('an end request nobody takes closes the curtain after the grace period', async () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const timeouts = [];
    const host = createWindow(bus, clock, { host: true, timeouts });
    host.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    host.curtain.requestEnd();
    await new Promise((r) => setImmediate(r));
    clock.now += 2500;
    timeouts.forEach((t) => { if (t.fn && t.at <= clock.now) t.fn(); });
    assert.equal(host.curtain.state().active, false);
});

test('the chat window knows whether a window really shows the curtain', () => {
    // Web /chat_full open by itself: active on the snapshot, but nobody answers the beats.
    const clock = { now: 1000 };
    const alone = createWindow(createBus(), clock, { host: false, active: true });
    alone.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    clock.now += 3000; alone.tick(clock.now);
    assert.equal(alone.curtain.state().active, true);
    assert.equal(alone.curtain.state().host, false);

    // With the pet window: its answer to a beat marks the host present; the theater re-renders.
    const { host, chat, emit, advance } = setup();
    emit({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    advance(1500);
    assert.equal(chat.curtain.state().host, true);
    assert.equal(host.curtain.state().host, true);
    const before = chat.refreshes.length;
    assert.ok(before >= 1);
    host.kill();
    advance(8000);
    assert.equal(chat.curtain.state().host, false, 'a host that stopped answering is gone');
    assert.ok(chat.refreshes.length > before, 'the theater gets its buttons back');
});

test('an end request only ends the session it was made for, and only its own ack counts', async () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const timeouts = [];
    const endsX = [];
    const endsY = [];
    const host = createWindow(bus, clock, { host: true, timeouts });
    // Two chat windows run two shows; the curtain shows session x.
    createWindow(bus, clock, { host: false, runtime: { isActive: () => true, requestEnd: (o) => endsX.push(o), refresh() {},
        getState: () => ({ sessionId: 'x' }) } });
    createWindow(bus, clock, { host: false, runtime: { isActive: () => true, requestEnd: (o) => endsY.push(o), refresh() {},
        getState: () => ({ sessionId: 'y' }) } });
    host.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    host.curtain.requestEnd();
    await new Promise((r) => setImmediate(r));
    assert.equal(endsX.length, 1, 'the show on stage is ended');
    assert.equal(endsY.length, 0, 'the other session never gets a confirmed end');
});

test('an ack for another request does not cancel the unanswered-end close', async () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const timeouts = [];
    const host = createWindow(bus, clock, { host: true, timeouts });
    const stray = new bus.Channel('neko-gal-curtain-end');
    host.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    host.curtain.requestEnd();
    await new Promise((r) => setImmediate(r));
    stray.postMessage({ t: 'ack', id: 'someone-else' });
    stray.postMessage({ t: 'ack' });
    clock.now += 2500;
    timeouts.forEach((t) => { if (t.fn && t.at <= clock.now) t.fn(); });
    assert.equal(host.curtain.state().active, false);
});

test('an idle theater page does not beat for another window\'s show', () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const host = createWindow(bus, clock, { host: true });
    // The real theater window: its runtime runs session a.
    const owner = createWindow(bus, clock, { host: false, runtime: { isActive: () => true, refresh() {}, getState: () => ({ sessionId: 'a' }) } });
    // An idle /chat_full page that loaded curtain.js during an earlier show.
    const idle = createWindow(bus, clock, { host: false });
    const runtimeChannel = new bus.Channel('neko-gal-curtain');
    const snap = { kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: {} };
    owner.stage(snap); runtimeChannel.postMessage(snap); host.stage(snap);
    const tick = (ms) => { const end = clock.now + ms; while (clock.now < end) { clock.now += 250; owner.tick(clock.now); idle.tick(clock.now); host.tick(clock.now); } };
    tick(3000);
    assert.equal(host.curtain.state().active, true);
    owner.kill();   // the real theater window closes
    tick(12000);
    assert.equal(host.curtain.state().active, false, 'the idle page does not keep the orphaned curtain up');
});

test('a selector opened in the pet window is reported with the relayed end', async () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const timeouts = [];
    const ends = [];
    const host = createWindow(bus, clock, { host: true, timeouts });
    host.window.open = () => ({ closed: false });   // the selector opens in the confirm click here
    createWindow(bus, clock, { host: false, runtime: { isActive: () => true, requestEnd: (o) => ends.push(o), refresh() {},
        getState: () => ({ sessionId: 'x' }) } });
    host.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'x', revision: 1, scene: {} });
    host.curtain.requestEnd();
    await new Promise((r) => setImmediate(r));
    assert.equal(ends.length, 1);
    assert.equal(ends[0].selectorElsewhere, true, 'the theater window hands the receipt over instead of opening again');
    assert.equal(ends[0].selector, null);
});

test("another session's traffic does not keep an orphaned curtain up", () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const host = createWindow(bus, clock, { host: true });
    const owner = createWindow(bus, clock, { host: false, active: true });
    const runtimeChannel = new bus.Channel('neko-gal-curtain');
    const other = new bus.Channel('neko-gal-curtain');
    const snap = { kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: {} };
    owner.stage(snap); runtimeChannel.postMessage(snap);
    let n = 0;
    const tick = (ms) => {
        const end = clock.now + ms;
        while (clock.now < end) {
            clock.now += 250; owner.tick(clock.now); host.tick(clock.now);
            // Session b (another window's show) keeps talking.
            other.postMessage({ kind: 'line', sessionId: 'b', revision: 1, index: n++, type: 'dialogue', text: 'hi' });
        }
    };
    tick(3000);
    assert.equal(host.curtain.state().active, true);
    owner.kill(); runtimeChannel.close();
    tick(12000);
    assert.equal(host.curtain.state().active, false, "b's messages are not a heartbeat for show a");
});

test("a host showing another session is not this theater's host", () => {
    const clock = { now: 1000 };
    const bus = createBus();
    const host = createWindow(bus, clock, { host: true });
    const theaterA = createWindow(bus, clock, { host: false, runtime: { isActive: () => true, refresh() {}, getState: () => ({ sessionId: 'a' }) } });
    const theaterB = createWindow(bus, clock, { host: false, runtime: { isActive: () => true, refresh() {}, getState: () => ({ sessionId: 'b' }) } });
    const channel = new bus.Channel('neko-gal-curtain');
    // The host shows session b (it never took a's snapshot).
    const snapB = { kind: 'snapshot', storyId: 's2', sessionId: 'b', revision: 1, scene: {} };
    theaterB.stage(snapB); channel.postMessage(snapB);
    theaterA.stage({ kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: {} });
    const tick = (ms) => { const end = clock.now + ms; while (clock.now < end) { clock.now += 250; theaterA.tick(clock.now); theaterB.tick(clock.now); host.tick(clock.now); } };
    tick(3000);
    assert.equal(theaterB.curtain.state().host, true, 'b has its host');
    assert.equal(theaterA.curtain.state().host, false, "b's host does not count for a");
});

test("a host answer for the previous session does not count for the next one", () => {
    const clock = { now: 1000 };
    const bus = createBus();
    let current = 'a';
    const host = createWindow(bus, clock, { host: true });
    const theater = createWindow(bus, clock, { host: false, runtime: { isActive: () => true, refresh() {}, getState: () => ({ sessionId: current }) } });
    const channel = new bus.Channel('neko-gal-curtain');
    const snapA = { kind: 'snapshot', storyId: 's1', sessionId: 'a', revision: 1, scene: {} };
    theater.stage(snapA); channel.postMessage(snapA);
    for (let i = 0; i < 6; i += 1) { clock.now += 250; theater.tick(clock.now); host.tick(clock.now); }
    assert.equal(theater.curtain.state().host, true, 'a has its host');
    host.kill();                                   // no host for what follows
    current = 'b';
    theater.stage({ kind: 'snapshot', storyId: 's2', sessionId: 'b', revision: 1, scene: {} });
    assert.equal(theater.curtain.state().host, false, "a's answer is not b's");
    // The same session's snapshot keeps a valid answer.
    const h2 = createWindow(bus, clock, { host: true });
    const snapB = { kind: 'snapshot', storyId: 's2', sessionId: 'b', revision: 2, scene: {} };
    channel.postMessage(snapB);
    for (let i = 0; i < 6; i += 1) { clock.now += 250; theater.tick(clock.now); h2.tick(clock.now); }
    assert.equal(theater.curtain.state().host, true, 'a host showing b answers');
    theater.stage(snapB);
    assert.equal(theater.curtain.state().host, true, 'a repeated snapshot of the same session keeps it');
});
