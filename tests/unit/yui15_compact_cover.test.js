'use strict';

const assert = require('node:assert/strict');
const { readFileSync } = require('node:fs');
const { join } = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const source = new vm.Script(readFileSync(join(__dirname, '../../static/tutorial/yui15/cover.js'), 'utf8'),
    { filename: 'tutorial/yui15/cover.js' });
const flush = () => new Promise(resolve => setImmediate(resolve));
const trayOpening = 'neko:day1-systray-intro-opening';
const trayClosed = 'neko:day1-systray-intro-closed';
const snapshot = 'get-snapshot';
const close = { kind: 'request-close', reason: 'programmatic' };
const open = { kind: 'request-open', source: 'auto', requireExpanded: false };

// Run the actual Pet script, replacing just the native command boundary.
// A successful close never changes the user's preferred presentation.
// Each reply carries an independent snapshot, as it does across IPC.
function fixture({ pet = true, top = true, initial = {} } = {}) {
    const w = new EventTarget();
    w.__NEKO_IS_ELECTRON_PET__ = pet;
    w.top = top ? w : {};
    const state = {
        protocolVersion: 1, hostSession: 'desktop', seq: 1, epoch: 1,
        surfaceMode: 'compact', visible: true, basePresentation: 'expanded',
        compactPresentation: 'expanded', ownerLease: null, suppressions: [], ...initial,
    };
    const minimized = state.compactPresentation === 'minimized-external-ball' ? 'minimized-external-ball' : 'minimized-self-ball';
    const calls = [], overrides = [];
    const reply = (accepted = true) => ({ accepted, snapshot: structuredClone(state) });
    function apply(kind) {
        if (kind === close.kind) {
            state.visible = false;
            state.compactPresentation = 'hidden';
            state.seq++;
        } else if (kind === open.kind) {
            if (state.suppressions.length) return reply(false);
            state.visible = true;
            state.compactPresentation = state.basePresentation === 'minimized' ? minimized : 'expanded';
            state.seq++;
        }
        return reply();
    }
    function dispatchCommand(command) {
        calls.push(structuredClone(command));
        const index = overrides.findIndex(entry => entry.kind === command.kind);
        if (index !== -1) return overrides.splice(index, 1)[0].run();
        return Promise.resolve(apply(command.kind));
    }
    const override = (kind, run) => overrides.push({ kind, run });
    function delay(kind) {
        let resolve;
        const pending = new Promise(done => { resolve = done; });
        override(kind, () => pending);
        return (value = apply(kind)) => resolve(value);
    }
    w.nekoChatSurfaceProtocol = { dispatchCommand };

    // Drive deadlines without sleeping. Flush microtasks before the next timer
    // so a successful reply has the chance to cancel its own timeout.
    let now = 10000, next = 0;
    const timers = new Map();
    w.setTimeout = (fn, ms = 0) => {
        timers.set(++next, { fn, at: now + ms });
        return next;
    };
    w.clearTimeout = id => timers.delete(id);
    async function advance(ms) {
        const end = now + ms;
        await flush();
        while (timers.size) {
            const [id, task] = [...timers].sort((a, b) => a[1].at - b[1].at)[0];
            if (task.at > end) break;
            timers.delete(id);
            now = task.at;
            task.fn();
            await flush();
        }
        now = end;
        await flush();
    }
    const clock = class extends Date { static now() { return now; } };
    source.runInNewContext({ window: w, Date: clock, performance: { now: () => now },
        setTimeout: w.setTimeout, clearTimeout: w.clearTimeout });
    return { w, cover: w.NekoYui15Cover, state, calls, reply, apply, override, delay, advance,
        emit: type => w.dispatchEvent(new Event(type)),
        actions: () => calls.filter(c => c.kind !== snapshot),
        reads: () => calls.filter(c => c.kind === snapshot).length };
}

const lease = {owner:'tutorial', leaseId:'tutorial:yui15-first'};
function prepare(f, blocked = () => false) {
    f.w.nekoWindowRole = {pinnedUid:'actor'};
    return f.cover.beforePractice('yui15-first', 'actor', blocked);
}

test('a practice handoff waits for this renderer to release its own lease, once', async () => {
    const f = fixture();
    const previous = await prepare(f);
    f.state.ownerLease = lease;
    const release = f.cover.hold(undefined, previous);
    let done = false;
    f.cover.settled().then(() => { done = true; });
    await f.advance(30);
    assert.equal(done, false);
    assert.deepEqual(f.actions(), []);
    f.state.ownerLease = null;
    await f.advance(100);
    assert.equal(done, true);
    assert.equal(f.state.visible, false);
    await release();
    assert.deepEqual(f.actions(), [close, open]);
    const stale = f.cover.hold(undefined, previous);
    await f.cover.settled();
    await stale();
    assert.deepEqual(f.actions(), [close, open]);
    const again = f.cover.hold(undefined, await prepare(f));
    await f.cover.settled();
    await again();
    assert.deepEqual(f.actions(), [close, open, close, open]);
});

test('a temporarily expanded practice never hides a ball, hidden, full or occupied original window', async () => {
    for (const initial of [
        {basePresentation:'minimized', compactPresentation:'minimized-self-ball'},
        {basePresentation:'minimized', compactPresentation:'minimized-external-ball'},
        {visible:false, compactPresentation:'hidden'}, {surfaceMode:'full'},
        {suppressions:['user-closed']}, {ownerLease:{owner:'audio-message'}},
        {hostDragActive:true}, {activeGameRoute:{active:true}},
    ]) {
        const f = fixture({initial});
        const previous = await prepare(f);
        Object.assign(f.state, {basePresentation:'expanded', compactPresentation:'expanded', visible:true,
            surfaceMode:'compact', suppressions:[], ownerLease:null, hostDragActive:false, activeGameRoute:null});
        const release = f.cover.hold(undefined, previous);
        await f.cover.settled();
        await release();
        assert.deepEqual(f.actions(), [], JSON.stringify(initial));
    }
});

test('post-practice checks stop on takeover, cancellation, a new host or a different identity', async () => {
    for (const change of [
        {ownerLease:{owner:'tutorial', leaseId:'tutorial:yui15-next'}},
        {ownerLease:{owner:'theater'}}, {surfaceMode:'full'}, {visible:false}, {hostDragActive:true},
        {basePresentation:'minimized'}, {compactPresentation:'minimized-self-ball'},
        {epoch:2}, {hostSession:'other'}, {suppressions:['user-closed']}, {activeGameRoute:{active:true}},
        'abort', 'blocked', 'switch', 'protocol',
    ]) {
        const f = fixture();
        const controller = new AbortController();
        let blocked = false;
        const previous = await prepare(f, () => blocked);
        f.state.ownerLease = lease;
        const release = f.cover.hold(controller.signal, previous);
        await flush();
        f.state.ownerLease = null;
        if (change === 'abort') controller.abort();
        else if (change === 'blocked') blocked = true;
        else if (change === 'switch') f.w.nekoWindowRole.pinnedUid = 'other';
        else if (change === 'protocol') f.w.nekoChatSurfaceProtocol = {...f.w.nekoChatSurfaceProtocol};
        else Object.assign(f.state, change);
        await f.advance(1500);
        await release();
        assert.deepEqual(f.actions(), [], JSON.stringify(change));
        assert.ok(f.reads() <= 3, 'must not follow a different lease');
    }
});

test('a stuck or inaccessible practice lease never delays indefinitely or closes later', async () => {
    for (const stuck of ['before', 'during', 'released-late']) {
        const f = fixture();
        let resume;
        if (stuck === 'before') resume = f.delay(snapshot);
        const previous = prepare(f);
        await f.advance(510);
        f.state.ownerLease = lease;
        const release = f.cover.hold(undefined, await previous);
        await flush();
        if (stuck === 'during') resume = f.delay(snapshot);
        await bounded(f, f.cover.settled());
        f.state.ownerLease = null;
        resume?.();
        await f.advance(1000);
        await release();
        assert.deepEqual(f.actions(), []);
    }
});

test('the tray pairs one anchor with its native reopen and never sends a coordinate', async () => {
    for (const mode of ['opened', 'rejected', 'user-closed', 'switched', 'minimized']) {
        const f = fixture({ initial: mode === 'minimized'
            ? { basePresentation:'minimized', compactPresentation:'minimized-self-ball' } : {} });
        const sent = [];
        let uid = 'actor';
        f.w.appChatAvatarState = { getIdentity: () => ({uid}) };
        f.w.nekoCrossWindowBus = { publish(topic, message, {targetScope}) {
            sent.push({topic, targetScope, message:structuredClone(message), issued:f.actions().length});
            return {ok:true};
        } };
        f.emit(trayOpening);
        await f.cover.settled();
        if (mode === 'rejected') f.override(open.kind, () => f.reply(false));
        if (mode === 'switched') uid = 'another';
        if (mode === 'user-closed') f.state.suppressions = ['user-closed'];
        f.emit(trayClosed);
        await f.cover.settled();
        if (mode === 'minimized') {
            assert.deepEqual(sent, []);
            continue;
        }
        assert.deepEqual(sent.map(x => x.issued), [0, mode === 'user-closed' ? 1 : 2]);
        assert.equal(sent[0].message.tutorialRunId, sent[1].message.tutorialRunId);
        assert.deepEqual(sent.map(x => [x.message.fixed,x.message.restore]), [[true,false],[false,mode === 'opened']]);
        for (const {topic,targetScope,message} of sent) {
            assert.equal(topic, 'interpage');
            assert.equal(targetScope, 'chat');
            assert.equal(message.uid, 'actor');
            assert.equal(message.reason, 'yui15-cover');
            assert.equal(message.action, 'yui_guide_set_compact_chat_fixed_layout');
            assert.deepEqual(Object.keys(message).sort(),
                ['action','fixed','reason','restore','timestamp','tutorialRunId','uid']);
        }
    }
});

test('only the top-level desktop Pet can cover a chat surface', async () => {
    for (const options of [{ pet: false }, { pet: 1 }, { top: false }]) {
        const f = fixture(options);
        assert.equal(f.cover, undefined);
        f.emit(trayOpening);
        f.emit(trayClosed);
        await flush();
        assert.deepEqual(f.calls, []);
    }
    const f = fixture();
    delete f.w.nekoChatSurfaceProtocol;
    const release = f.cover.hold();
    await f.cover.settled();
    await release();
    assert.deepEqual(f.calls, []);
});

for (const presentation of ['expanded', 'minimized-self-ball', 'minimized-external-ball']) {
    test('a programmatic cover restores the original ' + presentation + ' presentation', async () => {
        const base = presentation === 'expanded' ? 'expanded' : 'minimized';
        const f = fixture({ initial: { basePresentation: base, compactPresentation: presentation } });
        const release = f.cover.hold();
        await f.cover.settled();
        assert.equal(f.state.visible, false);
        assert.equal(f.state.basePresentation, base);
        await release();
        await release();
        assert.deepEqual(f.actions(), [close, open]);
        assert.equal(f.state.visible, true);
        assert.equal(f.state.compactPresentation, presentation);
        assert.equal(f.state.basePresentation, base);
    });
}

test('an already closed, full, suppressed or leased chat is left alone', async () => {
    for (const initial of [
        { visible: false, compactPresentation: 'hidden' },
        { visible: false, suppressions: ['user-closed'] },
        { compactPresentation: 'hidden' },
        { surfaceMode: 'full' },
        { suppressions: ['hide-all'] },
        { activeGameRoute: { active: true } },
        { ownerLease: { owner: 'game' } },
        { ownerLease: { owner: 'tutorial' } },
    ]) {
        const f = fixture({ initial });
        const release = f.cover.hold();
        await f.cover.settled();
        // A surface which the cover never closed must never be restored.
        Object.assign(f.state, { ownerLease: null, suppressions: [], surfaceMode: 'compact', visible: false });
        await release();
        assert.deepEqual(f.actions(), [], JSON.stringify(initial));
    }
});

test('a change of user intent, host session, epoch, owner or mode defeats automatic restoration', async () => {
    for (const change of [
        { suppressions: ['user-closed'] }, { suppressions: ['hide-all'] },
        { activeGameRoute: { active: true } },
        { ownerLease: { owner: 'audio-message' } }, { surfaceMode: 'full' },
        { visible: true, compactPresentation: 'expanded' },
        { basePresentation: 'minimized' }, { epoch: 2 }, { hostSession: 'new-desktop' },
    ]) {
        const f = fixture();
        const release = f.cover.hold();
        await f.cover.settled();
        Object.assign(f.state, change);
        const current = structuredClone(f.state);
        await release();
        assert.deepEqual(f.actions(), [close], JSON.stringify(change));
        assert.deepEqual(f.state, current);
    }
});

test('overlapping lesson holds and duplicate tray events release only on the last owner', async () => {
    const f = fixture();
    const lesson = new AbortController();
    const release = f.cover.hold(lesson.signal);
    await f.cover.settled();
    f.emit(trayOpening);
    f.emit(trayOpening);
    const second = f.cover.hold();
    lesson.abort();
    await release();
    await second();
    assert.deepEqual(f.actions(), [close]);
    f.emit(trayClosed);
    f.emit(trayClosed);
    await f.cover.settled();
    assert.deepEqual(f.actions(), [close, open]);
    f.emit(trayOpening);
    await f.cover.settled();
    f.emit(trayClosed);
    await f.cover.settled();
    assert.deepEqual(f.actions(), [close, open, close, open]);
});

test('pagehide releases tray and lesson holds once, even if the lesson aborts afterward', async () => {
    const f = fixture();
    const lesson = new AbortController();
    f.emit(trayOpening);
    f.cover.hold(lesson.signal);
    await f.cover.settled();
    f.emit('pagehide');
    await f.cover.settled();
    lesson.abort();
    f.emit(trayClosed);
    await f.cover.settled();
    assert.deepEqual(f.actions(), [close, open]);
});

test('an aborted lesson or an obsolete initial snapshot cannot close chat', async () => {
    const f = fixture();
    const lesson = new AbortController();
    const resume = f.delay(snapshot);
    f.cover.hold(lesson.signal);
    await flush();
    assert.equal(f.reads(), 1);
    lesson.abort();
    resume();
    await f.cover.settled();
    f.cover.hold(lesson.signal);
    await f.cover.settled();
    assert.deepEqual(f.actions(), []);
    assert.equal(f.reads(), 1);
});

test('releasing before a close reply compensates only after the hide is confirmed', async () => {
    const f = fixture();
    const resume = f.delay(close.kind);
    const release = f.cover.hold();
    await flush();
    const done = release();
    await flush();
    assert.deepEqual(f.actions(), [close]);
    resume();
    await done;
    assert.deepEqual(f.actions(), [close, open]);
});

test('a new hold arriving during a release snapshot keeps chat out of the way', async () => {
    const f = fixture();
    const first = f.cover.hold();
    await f.cover.settled();
    const resume = f.delay(snapshot);
    first();
    await flush();
    const second = f.cover.hold();
    resume();
    await f.cover.settled();
    assert.deepEqual(f.actions(), [close]);
    await second();
    assert.deepEqual(f.actions(), [close, open]);
});

test('replacing the protocol while reading prevents commands to either host', async () => {
    for (const restoring of [false, true]) {
        const f = fixture();
        let release;
        if (restoring) {
            release = f.cover.hold();
            await f.cover.settled();
        }
        const resume = f.delay(snapshot);
        if (restoring) release();
        else release = f.cover.hold();
        await flush();
        f.w.nekoChatSurfaceProtocol = { ...f.w.nekoChatSurfaceProtocol };
        resume();
        await f.cover.settled();
        await release();
        assert.deepEqual(f.actions(), restoring ? [close] : []);
    }
});

test('no open is inferred from a rejected, missing, still visible or obsolete close receipt', async () => {
    for (const invalid of [
        () => ({ accepted: false, snapshot: { visible: false } }),
        () => ({ accepted: true }),
        f => f.reply(),
        f => { f.state.epoch++; return f.apply(close.kind); },
        f => { f.state.hostSession = 'replacement'; return f.apply(close.kind); },
    ]) {
        const f = fixture();
        f.override(close.kind, () => invalid(f));
        const release = f.cover.hold();
        await f.cover.settled();
        await release();
        assert.deepEqual(f.actions(), [close]);
    }
});

test('a transient release read failure retries once and honors the new snapshot', async () => {
    for (const failure of ['rejected', 'empty', 'user-closed']) {
        const f = fixture();
        const release = f.cover.hold();
        await f.cover.settled();
        f.override(snapshot, () => {
            if (failure === 'user-closed') f.state.suppressions = ['user-closed'];
            if (failure === 'empty') return { accepted: true, snapshot: null };
            return Promise.reject(new Error('renderer gone'));
        });
        await release();
        assert.equal(f.reads(), 3);
        assert.deepEqual(f.actions(), failure === 'user-closed' ? [close] : [close, open]);
    }
});

test('a dead host never forces a reopen or leaves a stale claim on a later lesson', async () => {
    const f = fixture();
    const release = f.cover.hold();
    await f.cover.settled();
    f.override(snapshot, () => { throw new Error('host unavailable'); });
    f.override(snapshot, () => f.reply(false));
    await release();
    assert.equal(f.reads(), 3);
    assert.deepEqual(f.actions(), [close]);
    const next = f.cover.hold();
    await f.cover.settled();
    await next();
    assert.deepEqual(f.actions(), [close]);
});

test('a rejected close or open does not poison the subsequent lesson', async () => {
    for (const kind of [snapshot, close.kind, open.kind]) {
        const f = fixture();
        f.override(kind, () => f.reply(false));
        const release = f.cover.hold();
        await f.cover.settled();
        await release();
        assert.deepEqual(f.actions(), kind === snapshot ? [] : kind === close.kind ? [close] : [close, open]);
        Object.assign(f.state, { visible: true, compactPresentation: 'expanded' });
        const count = f.actions().length;
        const next = f.cover.hold();
        await f.cover.settled();
        await next();
        assert.deepEqual(f.actions().slice(count), [close, open]);
    }
});

async function bounded(f, promise) {
    let resolved = false;
    promise.then(() => { resolved = true; });
    await f.advance(1500);
    assert.equal(resolved, true, 'lesson must resume within 1500 ms');
}

test('timed out snapshot cannot hide a window after the lesson moves on', async () => {
    const f = fixture();
    const resume = f.delay(snapshot);
    const release = f.cover.hold();
    await bounded(f, f.cover.settled());
    await bounded(f, release());
    resume();
    await flush();
    assert.deepEqual(f.actions(), []);
});

test('a late close compensates only if it was confirmed and still belongs to the same session', async () => {
    for (const outcome of ['same', 'rejected', 'other', 'user-closed']) {
        const f = fixture();
        const resume = f.delay(close.kind);
        const release = f.cover.hold();
        await flush();
        const receipt = outcome === 'rejected' ? f.reply(false) : f.apply(close.kind);
        await bounded(f, release());
        assert.deepEqual(f.actions(), [close]);
        if (outcome === 'other') f.state.hostSession = 'new-desktop';
        if (outcome === 'user-closed') f.state.suppressions = ['user-closed'];
        resume(receipt);
        await flush();
        await f.cover.settled();
        assert.deepEqual(f.actions(), outcome === 'same' ? [close, open] : [close], outcome);
    }
});

test('a late auto-open rechecks the active cover without displacing a new owner', async () => {
    for (const owned of [false, true]) {
        const f = fixture();
        const release = f.cover.hold();
        await f.cover.settled();
        const resume = f.delay(open.kind);
        const done = release();
        await flush();
        // The next overlay initially sees the previous hidden snapshot.
        const releaseNext = f.cover.hold();
        await bounded(f, done);
        assert.equal(f.state.visible, false);
        if (owned) f.state.ownerLease = { owner: 'game' };
        resume();
        await flush();
        await f.cover.settled();
        assert.equal(f.state.visible, owned);
        assert.deepEqual(f.actions(), owned ? [close, open] : [close, open, close]);
        await releaseNext();
        assert.deepEqual(f.actions(), owned ? [close, open] : [close, open, close, open]);
    }
});

test('one overall deadline bounds a pending close followed by two missing release reads', async () => {
    const f = fixture();
    const confirm = f.delay(close.kind);
    const release = f.cover.hold();
    await flush();
    f.delay(snapshot);
    f.delay(snapshot);
    const start = release();
    let returned = false;
    start.then(() => { returned = true; });
    await f.advance(700);
    confirm();
    await f.advance(800);
    assert.equal(returned, true);
    await f.advance(1500);
    assert.equal(f.reads(), 3);
    assert.deepEqual(f.actions(), [close]);
});

test('lost release replies neither trap the caller nor cause a second automatic open', async () => {
    const f = fixture();
    const release = f.cover.hold();
    await f.cover.settled();
    const resumeRead = f.delay(snapshot);
    const resumeOpen = f.delay(open.kind);
    await bounded(f, release());
    assert.equal(f.reads(), 3);
    assert.deepEqual(f.actions(), [close, open]);
    resumeRead();
    resumeOpen();
    await f.advance(2000);
    assert.deepEqual(f.actions(), [close, open]);
});
