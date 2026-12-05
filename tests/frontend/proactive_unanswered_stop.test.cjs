const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

// Proactive chat slows down and then stops when nobody answers, and starts
// again when the user does something. Runs the real static/app/app-proactive.js
// in vm contexts; several contexts share one fake BroadcastChannel so the
// multi-window cases go through the real leader election.

// The pytest wrapper copies this file to a temp path, so __dirname may not be the repo.
const fileRoot = path.resolve(__dirname, '..', '..');
const PROJECT_ROOT = fs.existsSync(path.join(fileRoot, 'static')) ? fileRoot : process.cwd();
const source = fs.readFileSync(path.join(PROJECT_ROOT, 'static', 'app', 'app-proactive.js'), 'utf8');

// The defaults the page ships with (owner may change them; the sandbox copy
// in tests/nekobox/frontend/proactive.py must follow).
const SLOWDOWN_AFTER = 5;
const STOP_COUNT = 8;
const STOP_MS = 30 * 60 * 1000;

const BASE_SECONDS = 10;
const M1 = 1.09167;

const clock = { now: 1_000_000 };
const channels = [];
const queue = [];

class FakeBroadcastChannel {
    constructor(name) {
        this.name = name;
        this.onmessage = null;
        channels.push(this);
    }
    postMessage(data) {
        const copy = JSON.parse(JSON.stringify(data));
        for (const peer of channels) {
            if (peer !== this && peer.name === this.name && !peer.closed) {
                queue.push(() => peer.onmessage && peer.onmessage({ data: copy }));
            }
        }
    }
    close() { this.closed = true; }
}

function flush() {
    while (queue.length) queue.shift()();
}

const CHAT = { success: true, action: 'chat', message: 'hi' };
const MODEL_PASS = { success: true, action: 'pass', reason_code: 'PASS_MODEL_PASS' };
const PREEMPTED = { success: true, action: 'pass', reason_code: 'DELIVERY_PREEMPTED' };
const INACTIVE = { success: true, action: 'pass', reason_code: 'PASS_SYSTEM_INACTIVE', system_inactive_reason: 'display_off' };
const FAILED = { success: false, error: 'boom' };

function createWindow(pathname, options = {}) {
    const timers = new Map();
    const intervals = [];
    let nextTimer = 1;
    const listeners = { document: {}, window: {} };
    const fetches = [];
    const appState = {
        proactiveChatEnabled: true,
        proactiveNewsChatEnabled: true,
        proactiveChatInterval: BASE_SECONDS,
        proactiveChatBackoffLevel: 0,
        proactiveChatTimer: null,
        isRecording: false,
        isProactiveChatRunning: false,
        _proactiveStartupDelayApplied: true,
    };
    const focus = { has: options.focused !== false };
    const document = {
        activeElement: null,
        visibilityState: 'visible',
        hasFocus: () => focus.has,
        body: { classList: { contains: () => false }, getAttribute: () => null },
        addEventListener(type, fn) {
            (listeners.document[type] || (listeners.document[type] = [])).push(fn);
        },
        getElementById: () => null,
        querySelector: () => null,
    };
    const window = {
        console: { log() {}, info() {}, debug() {}, warn() {}, error() {} },
        location: { pathname, origin: 'https://local.test' },
        appState,
        appConst: {},
        lastUserInputTime: 0,
        localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
        document,
        navigator: { userAgent: 'node' },
        addEventListener(type, fn) {
            (listeners.window[type] || (listeners.window[type] = [])).push(fn);
        },
        setTimeout(fn, delay) {
            const id = nextTimer++;
            timers.set(id, { fn, delay, due: clock.now + delay });
            return id;
        },
        clearTimeout(id) { timers.delete(id); },
        setInterval(fn) {
            if (!options.captureIntervals) return 0;
            intervals.push(fn);
            return 1000 + intervals.length;
        },
        clearInterval() {},
        fetch(url, opts) {
            fetches.push(url);
            const queued = window.__responses && window.__responses.length ? window.__responses.shift() : null;
            const reply = queued || window.__proactiveResponse || CHAT;
            const status = reply.status || 200;
            // A test may hold the answer back (window.__gate) to act while the request is in flight.
            return Promise.resolve(window.__gate).then(() => ({
                ok: status === 200,
                status,
                json: async () => reply,
                clone() { return this; },
            }));
        },
        BroadcastChannel: FakeBroadcastChannel,
    };
    window.window = window;
    const channelsBefore = channels.length;
    vm.createContext(window);
    window.__clock = clock;
    vm.runInContext('Date.now = () => globalThis.__clock.now;', window);
    vm.runInContext(source, window, { filename: 'static/app/app-proactive.js' });
    // After loading (the window's id is random): no jitter, no slow-zone level-ups.
    vm.runInContext('Math.random = () => 0.5;', window);
    const ownChannels = channels.slice(channelsBefore);
    return {
        window, appState, document, timers, fetches, listeners, focus,
        unload() {
            for (const fn of listeners.window.beforeunload || []) fn({ type: 'beforeunload' });
            for (const channel of ownChannels) channel.close();
        },
        heartbeat() {
            for (const fn of intervals) fn();
        },
        emit(type, event = {}) {
            for (const fn of listeners.document[type] || []) fn(Object.assign({ type }, event));
        },
        emitWindow(type, event = {}) {
            for (const fn of listeners.window[type] || []) fn(Object.assign({ type }, event));
        },
        timer() {
            return appState.proactiveChatTimer ? timers.get(appState.proactiveChatTimer) : undefined;
        },
        scheduledDelay() {
            const timer = this.timer();
            return timer ? timer.delay : null;
        },
        state() {
            return this.window.appProactive._getUnansweredState();
        },
        proactiveFetches() {
            return fetches.filter((url) => url === '/api/proactive_chat').length;
        },
        async fire() {
            const timer = this.timer();
            assert.ok(timer, 'a proactive timer should be armed');
            clock.now = Math.max(clock.now, timer.due);
            timers.delete(appState.proactiveChatTimer);
            await timer.fn();
        },
    };
}

function single(options = {}) {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/', options);
    flush();
    return pet;
}

function normalDelay(level) {
    return BASE_SECONDS * 1000 * Math.pow(M1, level);
}

function multiplierFor(count) {
    return count >= SLOWDOWN_AFTER ? Math.pow(2, count - SLOWDOWN_AFTER + 1) : 1;
}

async function deliver(win, times) {
    for (let i = 0; i < times; i += 1) await win.fire();
}

test('every delivered proactive message counts; waits double after five and the page stops at eight', async () => {
    const pet = single();
    pet.window.scheduleProactiveChat();
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(0)) < 1);
    for (let count = 1; count < STOP_COUNT; count += 1) {
        await pet.fire();
        assert.equal(pet.state().count, count);
        assert.equal(pet.state().stopped, false);
        assert.equal(pet.appState.proactiveChatBackoffLevel, count, 'the existing back-off still climbs');
        const expected = normalDelay(count) * multiplierFor(count);
        assert.ok(Math.abs(pet.scheduledDelay() - expected) < 1,
            `wait after ${count} unanswered: got ${pet.scheduledDelay()}, want ${expected}`);
    }
    await pet.fire();
    assert.equal(pet.proactiveFetches(), STOP_COUNT);
    assert.deepEqual(
        { count: pet.state().count, stopped: pet.state().stopped },
        { count: STOP_COUNT, stopped: true },
    );
    assert.equal(pet.appState.proactiveChatTimer, null, 'no timer after stopping');
    // Whatever asks for a new schedule (a turn ending, a leader recheck) does not restart it.
    pet.window.scheduleProactiveChat();
    assert.equal(pet.appState.proactiveChatTimer, null);
});

test('requests where the backend did not speak are not counted', async () => {
    for (const reply of [MODEL_PASS, PREEMPTED, INACTIVE, FAILED, { status: 409 }, { status: 403 }]) {
        const pet = single();
        pet.window.__proactiveResponse = reply;
        pet.window.scheduleProactiveChat();
        for (let i = 0; i < STOP_COUNT + 2; i += 1) await pet.fire();
        assert.equal(pet.proactiveFetches(), STOP_COUNT + 2, JSON.stringify(reply));
        assert.equal(pet.state().count, 0, `${JSON.stringify(reply)} must not count`);
        assert.equal(pet.state().stopped, false);
        assert.ok(pet.timer(), 'still scheduled');
    }
});

test('passes in between neither count nor break the run of unanswered messages', async () => {
    const pet = single();
    pet.window.__responses = [CHAT, MODEL_PASS, CHAT, { status: 409 }, CHAT];
    pet.window.scheduleProactiveChat();
    await deliver(pet, 5);
    assert.equal(pet.state().count, 3);
});

test('the run stops when the next request would come more than 30 minutes after the first unanswered one', async () => {
    const pet = single();
    pet.appState.proactiveChatInterval = 300;  // above the 120 s target: every wait is 300 s before doubling
    pet.window.scheduleProactiveChat();
    await deliver(pet, 5);  // at 0, 5, 10, 15, 20 minutes after the first
    assert.equal(pet.state().count, 5);
    // The next wait is doubled to 10 minutes, which lands on the 30-minute line.
    assert.equal(pet.state().stopped, true);
    assert.equal(pet.appState.proactiveChatTimer, null);
    assert.equal(pet.proactiveFetches(), 5);
});

test('a tick that fires a little late past the 30-minute line does not send', async () => {
    const pet = single();
    pet.appState.proactiveChatInterval = 290;
    pet.window.scheduleProactiveChat();
    await deliver(pet, 5);  // first at t, fifth at t + 4 * 290 s
    const first = pet.state().since;
    const timer = pet.timer();
    assert.ok(timer, 'the doubled wait still ends before the line');
    assert.ok(timer.due - first < STOP_MS);
    clock.now = first + STOP_MS + 30 * 1000;  // late, but less than one base interval: not system sleep
    await pet.fire();
    assert.equal(pet.proactiveFetches(), 5, 'nothing is sent past the line');
    assert.equal(pet.state().stopped, true);
});

test('a user message clears the run and resumes from the initial pace', async () => {
    const pet = single();
    pet.window.scheduleProactiveChat();
    await deliver(pet, STOP_COUNT);
    assert.equal(pet.state().stopped, true);
    clock.now += 2 * 60 * 60 * 1000;  // back after two hours
    pet.window.resetProactiveChatBackoff();
    assert.deepEqual({ count: pet.state().count, stopped: pet.state().stopped }, { count: 0, stopped: false });
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(0)) < 1, 'initial pace again');
    await pet.fire();
    assert.equal(pet.state().count, 1, 'counting starts over');
});

for (const [label, act] of [
    ['pointerdown', (w) => w.emit('pointerdown')],
    ['keydown', (w) => w.emit('keydown')],
    ['wheel', (w) => w.emit('wheel')],
    ['touchstart', (w) => w.emit('touchstart')],
    ['pointermove while focused', (w) => w.emit('pointermove')],
    ['window focus', (w) => w.emitWindow('focus')],
    ['becoming visible while focused', (w) => w.emit('visibilitychange')],
]) {
    test(`after stopping, ${label} resumes at the initial pace`, async () => {
        const pet = single();
        pet.window.scheduleProactiveChat();
        await deliver(pet, STOP_COUNT);
        assert.equal(pet.appState.proactiveChatTimer, null);
        clock.now += 45 * 60 * 1000;
        act(pet);
        assert.equal(pet.state().stopped, false, label);
        assert.equal(pet.state().count, 0);
        assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
        assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(0)) < 1, `${label}: initial pace`);
    });
}

test('script-made events, and mouse moves or visibility without focus, are not the user', async () => {
    for (const [label, act] of [
        ['untrusted pointerdown', (w) => w.emit('pointerdown', { isTrusted: false })],
        ['untrusted keydown', (w) => w.emit('keydown', { isTrusted: false })],
        ['untrusted focus', (w) => w.emitWindow('focus', { isTrusted: false })],
        ['pointermove without focus', (w) => { w.focus.has = false; w.emit('pointermove'); }],
        ['visible without focus', (w) => { w.focus.has = false; w.emit('visibilitychange'); }],
        ['hidden', (w) => { w.document.visibilityState = 'hidden'; w.emit('visibilitychange'); }],
    ]) {
        const pet = single();
        pet.window.scheduleProactiveChat();
        await deliver(pet, STOP_COUNT);
        act(pet);
        assert.equal(pet.state().stopped, true, label);
        assert.equal(pet.appState.proactiveChatTimer, null, label);
    }
});

test('activity before stopping clears the count but keeps the back-off level and the armed tick', async () => {
    const pet = single();
    pet.window.scheduleProactiveChat();
    await deliver(pet, 3);
    const armed = pet.appState.proactiveChatTimer;
    pet.emit('pointerdown');
    assert.equal(pet.state().count, 0);
    assert.equal(pet.appState.proactiveChatBackoffLevel, 3, 'level untouched: no faster than before');
    assert.equal(pet.appState.proactiveChatTimer, armed, 'tick not rescheduled');
});

test('activity during a doubled wait puts the next tick back on the normal wait', async () => {
    const pet = single();
    pet.window.scheduleProactiveChat();
    await deliver(pet, 6);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(6) * 4) < 1);
    pet.emit('keydown');
    assert.equal(pet.state().count, 0);
    assert.equal(pet.appState.proactiveChatBackoffLevel, 6);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(6)) < 1, 'no longer doubled');
});

test('a stop holds through the fixed-interval mode and through voice-unrelated reschedules', async () => {
    const pet = single();
    pet.window.__proactiveResponse = Object.assign({}, CHAT, { next_schedule_fixed_mode: true });
    pet.window.scheduleProactiveChat();
    await pet.fire();  // switches to fixed mode
    for (let count = 2; count <= STOP_COUNT; count += 1) {
        const expected = BASE_SECONDS * 1000 * multiplierFor(count - 1);
        assert.ok(Math.abs(pet.scheduledDelay() - expected) < 1, `fixed wait before #${count}`);
        await pet.fire();
    }
    assert.equal(pet.state().stopped, true);
    assert.equal(pet.appState.proactiveChatTimer, null);
});

// ------------------------------------------------------------------ windows

function petAndChat() {
    channels.length = 0;
    queue.length = 0;
    clock.now = 1_000_000;
    const pet = createWindow('/', { captureIntervals: true });
    const chat = createWindow('/chat', { captureIntervals: true });
    flush();
    pet.heartbeat();
    chat.heartbeat();
    flush();
    assert.equal(pet.window.isProactiveLeader(), true);
    assert.equal(chat.window.isProactiveLeader(), false);
    chat.window.scheduleProactiveChat();  // follower: leader recheck only
    pet.window.scheduleProactiveChat();
    return { pet, chat };
}

// Fire the leader's ticks while both windows keep their heartbeats (no clock gap
// long enough to look like system sleep).
async function deliverWithHeartbeats(leader, others, times) {
    for (let i = 0; i < times; i += 1) {
        const timer = leader.timer();
        assert.ok(timer);
        while (clock.now + 5000 < timer.due) {
            clock.now += 5000;
            for (const w of [leader, ...others]) w.heartbeat();
            flush();
        }
        await leader.fire();
        flush();
    }
}

test('only the leader sends and counts; the other window keeps a copy of the count', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], 3);
    assert.equal(pet.proactiveFetches(), 3);
    assert.equal(chat.proactiveFetches(), 0, 'follower never sends');
    assert.equal(pet.state().count, 3);
    assert.equal(chat.state().count, 3, 'copy is up to date');
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT - 3);
    assert.equal(chat.state().stopped, true);
    assert.equal(pet.appState.proactiveChatTimer, null);
});

test('activity in the chat window resumes the stopped leader', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT);
    assert.equal(pet.appState.proactiveChatTimer, null);
    chat.emit('pointerdown');
    flush();
    assert.equal(pet.state().stopped, false);
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(0)) < 1, 'leader rescheduled at the initial pace');
    assert.equal(chat.proactiveFetches(), 0);
});

test('a message typed in the chat window resumes the stopped leader', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT);
    chat.window.resetProactiveChatBackoff();
    flush();
    assert.equal(pet.state().stopped, false);
    assert.ok(pet.timer(), 'leader armed again');
});

test('a window taking over after the leader closes stays stopped', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT);
    pet.unload();
    flush();
    assert.equal(chat.window.isProactiveLeader(), true, 'chat took over');
    chat.window.scheduleProactiveChat();
    assert.equal(chat.appState.proactiveChatTimer, null, 'new leader does not start sending');
    assert.equal(chat.state().stopped, true);
    chat.emit('keydown');
    assert.ok(chat.timer(), 'and resumes when the user does something');
    assert.ok(Math.abs(chat.scheduledDelay() - normalDelay(0)) < 1);
});

test('a window taking over mid-run goes on counting from the copy', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], 6);
    pet.unload();
    flush();
    assert.equal(chat.window.isProactiveLeader(), true);
    chat.appState.proactiveChatBackoffLevel = 6;
    chat.window.scheduleProactiveChat();
    assert.ok(Math.abs(chat.scheduledDelay() - normalDelay(6) * 4) < 1, 'still doubled');
    await deliverWithHeartbeats(chat, [], 2);
    assert.equal(chat.state().stopped, true, 'stops after eight in all, not eight more');
});

test('a leader that opens after the others stopped adopts the stop and cancels its tick', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT);
    pet.unload();
    flush();
    // The pet window is opened again: a fresh page that leads at once.
    const pet2 = createWindow('/', { captureIntervals: true });
    pet2.window.scheduleProactiveChat();
    assert.ok(pet2.timer(), 'fresh page arms before it hears anyone');
    flush();  // its announce, chat's reply carrying the stopped count
    assert.equal(pet2.window.isProactiveLeader(), true);
    assert.equal(pet2.state().stopped, true);
    assert.equal(pet2.appState.proactiveChatTimer, null, 'its tick is cancelled');
    assert.equal(pet2.proactiveFetches(), 0);
});

test('voice-mode requests are left to the voice rule and do not touch the count', async () => {
    const pet = single();
    pet.appState.isRecording = true;
    pet.appState._voiceProactiveNoResponseCount = 0;
    pet.window.scheduleProactiveChat();
    for (let i = 0; i < STOP_COUNT + 1; i += 1) await pet.fire();
    assert.equal(pet.proactiveFetches(), STOP_COUNT + 1);
    assert.equal(pet.state().count, 0);
    assert.equal(pet.appState._voiceProactiveNoResponseCount, STOP_COUNT + 1);
});

test('every change to the count reaches the other window at once, not only with the next heartbeat', async () => {
    const { pet, chat } = petAndChat();
    await pet.fire();
    flush();  // no heartbeat in between
    assert.equal(chat.state().count, 1);
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT - 2);
    assert.equal(chat.state().stopped, false);
    await deliverWithHeartbeats(pet, [chat], 1);  // heartbeats only before the last tick
    assert.equal(chat.state().stopped, true, 'the stop itself is broadcast');
});

test('activity with nothing to clear sends nothing to the other windows', async () => {
    const { pet, chat } = petAndChat();
    const sent = [];
    const original = FakeBroadcastChannel.prototype.postMessage;
    FakeBroadcastChannel.prototype.postMessage = function (data) { sent.push(data.type); return original.call(this, data); };
    try {
        chat.emit('pointerdown');
        chat.emit('pointermove');
        pet.emit('keydown');
    } finally {
        FakeBroadcastChannel.prototype.postMessage = original;
    }
    assert.deepEqual(sent.filter((type) => type === 'user_presence'), []);
});

test('an older copy from another window never overwrites a newer one', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], 3);
    chat.emit('pointerdown');  // the user is back: count cleared everywhere
    flush();
    assert.equal(pet.state().count, 0);
    const stale = { count: 7, since: clock.now - 60 * 1000, stopped: true, at: clock.now - 1 };
    const petChannel = channels[0];
    petChannel.onmessage({ data: { type: 'heartbeat', id: 'zzz-old', rank: 1, unanswered: stale } });
    petChannel.onmessage({ data: { type: 'unanswered_state', id: 'zzz-old', rank: 1, unanswered: stale } });
    assert.equal(pet.state().count, 0);
    assert.equal(pet.state().stopped, false);
    assert.ok(pet.timer(), 'still scheduled');
});

test('a malformed copy from another window is ignored', async () => {
    const { pet } = petAndChat();
    const petChannel = channels[0];
    for (const bad of [null, 'x', { count: 'many', since: 0, stopped: true, at: clock.now + 1 },
        { count: 8, since: 0, stopped: 'yes', at: clock.now + 1 }, { count: -1, since: 0, stopped: true, at: clock.now + 1 }]) {
        petChannel.onmessage({ data: { type: 'unanswered_state', id: 'zzz', rank: 1, unanswered: bad } });
    }
    assert.equal(pet.state().stopped, false);
    assert.ok(pet.timer());
});

test('a stopped leader resumes from a heartbeat even when it missed the activity message', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], STOP_COUNT);
    assert.equal(pet.appState.proactiveChatTimer, null);
    chat.emit('pointerdown');  // in the same millisecond as the stop
    queue.length = 0;  // the activity message is lost
    assert.equal(pet.state().stopped, true);
    clock.now += 1000;
    chat.heartbeat();
    flush();
    assert.equal(pet.state().stopped, false);
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0, 'back to the initial pace, as after any activity');
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(0)) < 1, 'rescheduled from the copy at the initial pace');
});

test('a reply while the proactive request is still in flight means that message was answered', async () => {
    for (const act of [(w) => w.window.resetProactiveChatBackoff(), (w) => w.emit('pointerdown')]) {
        const pet = single();
        pet.window.scheduleProactiveChat();
        await deliver(pet, 2);
        let release;
        pet.window.__gate = new Promise((resolve) => { release = resolve; });
        const pending = pet.fire();
        await new Promise((resolve) => setImmediate(resolve));
        act(pet);  // the message reached the page over the socket; the user reacts before the answer
        delete pet.window.__gate;
        release();
        await pending;
        assert.equal(pet.state().count, 0, 'not counted after the reaction');
        await pet.fire();
        assert.equal(pet.state().count, 1, 'the next one counts again');
    }
});

test('a pet window that opens while the chat window is slowed down takes over the longer wait', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], 7);
    pet.unload();
    flush();
    assert.equal(chat.window.isProactiveLeader(), true);
    const pet2 = createWindow('/', { captureIntervals: true });
    pet2.appState.proactiveChatBackoffLevel = 7;
    pet2.window.scheduleProactiveChat();
    assert.ok(Math.abs(pet2.scheduledDelay() - normalDelay(7)) < 1, 'armed before it heard anyone');
    flush();
    assert.equal(pet2.state().count, 7);
    assert.ok(Math.abs(pet2.scheduledDelay() - normalDelay(7) * 8) < 1, 'rescheduled with the inherited x8');
});

test('a cleared copy that arrives only with a heartbeat cancels a doubled wait without touching the level', async () => {
    const { pet, chat } = petAndChat();
    await deliverWithHeartbeats(pet, [chat], 6);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(6) * 4) < 1);
    chat.emit('keydown');
    queue.length = 0;  // the activity message is lost
    clock.now += 1000;
    chat.heartbeat();
    flush();
    assert.equal(pet.state().count, 0);
    assert.equal(pet.appState.proactiveChatBackoffLevel, 6);
    assert.ok(Math.abs(pet.scheduledDelay() - normalDelay(6)) < 1, 'normal wait again');
});

test('a cleared copy with the same stamp as the count it clears still wins', async () => {
    const { pet } = petAndChat();
    await pet.fire();
    const counted = pet.state();
    assert.equal(counted.count, 1);
    channels[0].onmessage({ data: { type: 'heartbeat', id: 'zzz', rank: 1,
        unanswered: { count: 0, since: 0, stopped: false, at: counted.at } } });
    assert.equal(pet.state().count, 0);
    // ... but a copy with a count does not win a tie against the one already held.
    channels[0].onmessage({ data: { type: 'heartbeat', id: 'zzz', rank: 1,
        unanswered: { count: 5, since: 1, stopped: false, at: pet.state().at } } });
    assert.equal(pet.state().count, 0);
});

test('a stop for the 30-minute line also reaches the other window', async () => {
    const { pet, chat } = petAndChat();
    pet.appState.proactiveChatInterval = 300;
    chat.appState.proactiveChatInterval = 300;
    pet.window.scheduleProactiveChat();
    await deliverWithHeartbeats(pet, [chat], 5);
    assert.equal(pet.state().stopped, true);
    assert.equal(chat.state().stopped, true);
    pet.unload();
    flush();
    chat.window.scheduleProactiveChat();
    assert.equal(chat.window.isProactiveLeader(), true);
    assert.equal(chat.appState.proactiveChatTimer, null, 'the window taking over stays stopped');
});

test('a temporary suppression ending (theater over, or another window expired) is not the user', async () => {
    const pet = single();
    let suppressed = false;
    pet.window.nekoTheaterRuntime = { suppressesProactiveChat: () => suppressed };
    pet.window.scheduleProactiveChat();
    await deliver(pet, 3);
    suppressed = true;
    pet.window.appProactive.refreshProactiveSuppression();
    suppressed = false;
    pet.window.appProactive.refreshProactiveSuppression();
    assert.equal(pet.state().count, 3, 'the count survives the suppression');
    assert.equal(pet.appState.proactiveChatBackoffLevel, 0, 'the back-off still restarts as before');
    await deliver(pet, STOP_COUNT - 3);
    assert.equal(pet.state().stopped, true);
    suppressed = true;
    pet.window.appProactive.refreshProactiveSuppression();
    suppressed = false;
    pet.window.appProactive.refreshProactiveSuppression();
    assert.equal(pet.state().stopped, true, 'a stopped run stays stopped');
    assert.equal(pet.appState.proactiveChatTimer, null);
});
