const { readMigratedPartSource } = require('../../static/app-part-test-utils.cjs');
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const projectRoot = path.resolve(__dirname, '..', '..');
const runtimePath = 'static/app/app-theater-runtime.js';
const runtimeSource = readMigratedPartSource(runtimePath, { transpile: false });
const runtimeScript = flatDomainScript(runtimePath);

test('the hidden chat window has its own watchdog for a silent pet window', () => {
    // Not tied to render() or to an incoming heartbeat: armed when the window hides, it releases
    // the mirror once the pet window's heartbeat expires, and stops with the release.
    assert.match(runtimeSource, /mirrorWatch = window\.setInterval\(function \(\) \{[\s\S]{0,160}if \(!mirrorActive\(\)\) releaseMirror\(\);\s*\}, 1000\)/);
    const release = runtimeSource.slice(runtimeSource.indexOf('function releaseMirror()'));
    assert.match(release.slice(0, 200), /window\.clearInterval\(mirrorWatch\)/);
});

test('continued and restored sessions mark their snapshot as resumed; new openings do not', () => {
    assert.match(runtimeSource, /resumed: !!\(options && options\.resumed\), userLaunch: !!\(options && options\.userLaunch\)/);
    // Only a launch from the selector is user-initiated (stage.js may then call her back).
    assert.match(runtimeSource, /applySnapshot\(snapshot, \{ resumed: message\.launch_action === 'continue', userLaunch: true \}\)/);
    const restore = runtimeSource.slice(runtimeSource.indexOf('async function restorePointer()'));
    assert.match(restore.slice(0, 2000), /applySnapshot\(snapshot, \{ resumed: true \}\)/);
});

test('the GAL channels are opened by the first stage message, not at page load', () => {
    // No BroadcastChannel to the curtain / mirror is created at script load.
    assert.doesNotMatch(runtimeSource, /^ {4}try \{ (?:mirrorChan|stageChannel) = new BroadcastChannel/m);
    const emit = runtimeSource.slice(runtimeSource.indexOf('function emitStage<'));
    assert.match(emit.slice(0, 160), /openStageChannel\(\); openMirrorChannel\(\);/);
});

const vm = require('node:vm');
const mirrorSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'mirror.js'), 'utf8');

test('mirror inputs carry the session of the box shown, and the runtime drops other sessions', () => {
    const sent = [];
    let chan = null;
    class Chan { constructor() { chan = this; } postMessage(m) { sent.push(JSON.parse(JSON.stringify(m))); } }
    const handlers = {};
    const openWindowCalls = [];
    const host = {
        setViewProps() {}, openWindow(opts) { openWindowCalls.push(opts); }, closeWindow() {},
        setOnTheaterSubmit(fn) { handlers.submit = fn; },
        setOnTheaterSuggestedInputSelect(fn) { handlers.choice = fn; },
        setOnTheaterEnd(fn) { handlers.end = fn; },
    };
    const window = {
        __LANLAN_IS_ELECTRON_PET__: true, reactChatWindowHost: host, BroadcastChannel: Chan,
        nekoGalCurtain: { enabled: () => true, state: () => ({ active: true, sessionId: 'x' }) },
        setInterval: () => 0,
    };
    window.window = window;
    const document = { getElementById: () => ({ style: {} }), body: { classList: { add() {}, remove() {} } },
        createElement: () => ({}), head: { appendChild() {} } };
    vm.runInContext(mirrorSource, vm.createContext(Object.assign(window, { document })));
    chan.onmessage({ data: { t: 'props', sessionId: 'x', props: { theaterPresentation: { active: true } } } });
    assert.deepEqual(JSON.parse(JSON.stringify(openWindowCalls)), [{ source: 'theater' }]);
    handlers.submit('hello');
    handlers.choice('go left');
    assert.deepEqual(sent.filter((m) => m.t === 'submit' || m.t === 'choice').map((m) => m.sessionId), ['x', 'x']);
    // Runtime side: props carry the session, and inputs of another session are rejected.
    assert.match(runtimeSource, /postMessage\(\{ t: 'props', props: viewProps, sessionId: state\.sessionId \}\)/);
    const handler = runtimeSource.slice(runtimeSource.indexOf('function onMirrorMessage('));
    assert.match(handler.slice(0, 2000), /if \(m\.sessionId && state\.sessionId && String\(m\.sessionId\) !== String\(state\.sessionId\)\) return;\s*if \(m\.t === 'submit'/);
});

test("with two theater windows the mirror keeps the curtain's show: other props, stops and beats are not its", () => {
    const sent = [];
    let chan = null, tick = null;
    class Chan { constructor() { chan = this; } postMessage(m) { sent.push(JSON.parse(JSON.stringify(m))); } }
    const shown = [];
    const host = {
        setViewProps(p) { shown.push(p); }, openWindow() {}, closeWindow() { shown.push('closed'); },
        setOnTheaterSubmit() {}, setOnTheaterSuggestedInputSelect() {}, setOnTheaterEnd() {},
    };
    const curtain = { enabled: () => true, state: () => ({ active: true, sessionId: 'x' }) };
    const window = {
        __LANLAN_IS_ELECTRON_PET__: true, reactChatWindowHost: host, BroadcastChannel: Chan, nekoGalCurtain: curtain,
        setInterval: (fn) => { tick = fn; return 1; },
    };
    window.window = window;
    const document = { getElementById: () => ({ style: {} }), body: { classList: { add() {}, remove() {} } },
        createElement: () => ({}), head: { appendChild() {} } };
    vm.runInContext(mirrorSource, vm.createContext(Object.assign(window, { document })));
    assert.equal(sent.find((m) => m.t === 'alive').sessionId, 'x', 'the heartbeat names the curtain show');
    const active = (text) => ({ theaterPresentation: { active: true, text } });
    chan.onmessage({ data: { t: 'props', sessionId: 'x', props: active('mine') } });
    chan.onmessage({ data: { t: 'props', sessionId: 'y', props: active('theirs') } });
    assert.deepEqual(shown.map((p) => p.theaterPresentation && p.theaterPresentation.text).filter(Boolean), ['mine', 'mine']);
    chan.onmessage({ data: { t: 'stop', sessionId: 'y' } });
    assert.equal(window.nekoGalMirror.active(), true, "the other window's stop leaves this box up");
    sent.length = 0; tick();
    assert.equal(sent[0].sessionId, 'x');
    chan.onmessage({ data: { t: 'stop', sessionId: 'x' } });
    assert.equal(window.nekoGalMirror.active(), false, 'its own stop closes it');
    // The curtain moves on to a replacing show: the mirror asks for its props again.
    curtain.state = () => ({ active: true, sessionId: 'z' });
    sent.length = 0; tick();
    assert.deepEqual(sent, [{ t: 'alive', on: false, sessionId: 'z' }, { t: 'sync' }]);
    sent.length = 0; tick();
    assert.deepEqual(sent, [{ t: 'alive', on: false, sessionId: 'z' }], 'asked once');
    // Runtime side: a heartbeat for another session neither hides nor keeps hidden this window,
    // and its stop names the session.
    const handler = runtimeSource.slice(runtimeSource.indexOf('function onMirrorMessage('));
    // A heartbeat naming no show (a pet window whose curtain shows none) does not count either.
    assert.match(handler.slice(0, 900), /if \(m\.t === 'alive'\) \{[\s\S]{0,500}if \(!m\.sessionId \|\| !state\.sessionId \|\| String\(m\.sessionId\) !== String\(state\.sessionId\)\) return;\s*var was = mirrorActive\(\);/);
    assert.match(runtimeSource, /postMessage\(\{ t: 'stop', sessionId: state\.sessionId \}\)/);
});

test('a pet window whose curtain shows no show takes no box and names no show in its heartbeat', () => {
    // E.g. a page pinned to Alice that turned Bob's show away: the curtain stays down.
    const sent = [];
    let chan = null;
    class Chan { constructor() { chan = this; } postMessage(m) { sent.push(JSON.parse(JSON.stringify(m))); } }
    const shown = [];
    const host = { setViewProps(p) { shown.push(p); }, openWindow() {}, closeWindow() {},
        setOnTheaterSubmit() {}, setOnTheaterSuggestedInputSelect() {}, setOnTheaterEnd() {} };
    const window = {
        __LANLAN_IS_ELECTRON_PET__: true, reactChatWindowHost: host, BroadcastChannel: Chan,
        nekoGalCurtain: { enabled: () => true, state: () => ({ active: false, sessionId: '' }) },
        setInterval: () => 0,
    };
    window.window = window;
    const document = { getElementById: () => ({ style: {} }), body: { classList: { add() {}, remove() {} } },
        createElement: () => ({}), head: { appendChild() {} } };
    vm.runInContext(mirrorSource, vm.createContext(Object.assign(window, { document })));
    assert.equal(sent.find((m) => m.t === 'alive').sessionId, '');
    chan.onmessage({ data: { t: 'props', sessionId: 'bob-1', props: { theaterPresentation: { active: true } } } });
    assert.equal(window.nekoGalMirror.active(), false, "Bob's conversation is not shown here");
    assert.deepEqual(shown, []);
});

test('when the curtain here lets go of the show, the mirror tells that theater window at once', () => {
    const sent = [];
    let chan = null;
    class Chan { constructor() { chan = this; } postMessage(m) { sent.push(JSON.parse(JSON.stringify(m))); } }
    const host = { setViewProps() {}, openWindow() {}, closeWindow() {},
        setOnTheaterSubmit() {}, setOnTheaterSuggestedInputSelect() {}, setOnTheaterEnd() {} };
    let st = { active: true, sessionId: 'x' };
    const window = {
        __LANLAN_IS_ELECTRON_PET__: true, reactChatWindowHost: host, BroadcastChannel: Chan,
        nekoGalCurtain: { enabled: () => true, state: () => st },
        setInterval: () => 0,
    };
    window.window = window;
    const document = { getElementById: () => ({ style: {} }), body: { classList: { add() {}, remove() {} } },
        createElement: () => ({}), head: { appendChild() {} } };
    vm.runInContext(mirrorSource, vm.createContext(Object.assign(window, { document })));
    chan.onmessage({ data: { t: 'props', sessionId: 'x', props: { theaterPresentation: { active: true } } } });
    assert.equal(window.nekoGalMirror.active(), true);
    // The theater window's own stop: its curtain still holds the show, so nothing is reported back.
    chan.onmessage({ data: { t: 'stop', sessionId: 'x' } });
    assert.equal(sent.filter((m) => m.t === 'dropped').length, 0);
    chan.onmessage({ data: { t: 'props', sessionId: 'x', props: { theaterPresentation: { active: true } } } });
    // The curtain closes here (curtain.js stop(): active goes false, then it hides the mirror).
    st = { active: false, sessionId: '' };
    window.nekoGalMirror.hide();
    assert.deepEqual(sent.filter((m) => m.t === 'dropped'), [{ t: 'dropped', sessionId: 'x' }]);
    // Runtime side: 'dropped' for its own show brings its chat window back at once.
    const handler = runtimeSource.slice(runtimeSource.indexOf('function onMirrorMessage('));
    assert.match(handler.slice(0, 2000), /if \(m\.t === 'dropped'\) \{[\s\S]{0,300}if \(m\.sessionId && String\(m\.sessionId\) === String\(state\.sessionId\)\) \{ mirrorAliveAt = 0; releaseMirror\(\); \}/);
});

test('a relayed end whose selector opened in the pet window hands the receipt over by broadcast', () => {
    const fn = runtimeSource.slice(runtimeSource.indexOf('function returnToSelector('));
    assert.match(fn.slice(0, 1400), /if \(!preparedSelector && selectorElsewhere\) \{\s*var relayedReceipt = state\.pendingEnd;\s*sendPendingEnd\(null\);\s*clear\(clearReason\);\s*pendingSelectorEnd = relayedReceipt \? \{target: null, receipt: relayedReceipt\} : null;\s*return true;/);
    // A selector that loads later asks with selector-ready and gets the broadcast receipt again.
    assert.match(runtimeSource, /pendingSelectorEnd\.target === target \|\| pendingSelectorEnd\.target === null/);
    // Each requestEnd keeps its own flag and hands it over right before each returnToSelector call,
    // so a second request entering while the first awaits /end cannot overwrite it.
    const req = runtimeSource.slice(runtimeSource.indexOf('async function requestEnd('));
    const body = req.slice(0, req.indexOf('async function restorePointer()'));
    assert.match(body, /var selectorElsewhere = !!\(options && options\.selectorElsewhere === true\);/);
    const calls = body.match(/return returnToSelector\(/g) || [];
    const handed = body.match(/endSelectorElsewhere = selectorElsewhere;\s*return returnToSelector\(/g) || [];
    assert.ok(calls.length >= 4 && handed.length === calls.length, calls.length + ' calls, ' + handed.length + ' handed over');
    assert.doesNotMatch(body, /endSelectorElsewhere = !!\(options/);
});

test("a cancelled typing block that returns late leaves the next block's typing mark alone", async () => {
    // typeBlock() run on its own: wait() is held by the test so the old block can return after
    // the new one started (a throttled timer after a free input skipped the old reply).
    const start = runtimeScript.indexOf('async function typeBlock(');
    const body = runtimeScript.slice(start, runtimeScript.indexOf('async function playDialogue(', start));
    const waits = [];
    const ctx = vm.createContext({
        state: { queueToken: 1, history: [{ id: 'a', text: '' }, { id: 'b', text: '' }] },
        galTyping: null, galTypeFast: false, TYPEWRITER_INTERVAL_MS: 1,
        render() {}, formatPresentationBlock: (b) => b.text,
        wait: (ms, token) => new Promise((resolve) => waits.push({ token, resolve })),
    });
    vm.runInContext(body.replace('async function typeBlock(', 'globalThis.typeBlock = async function typeBlock('), ctx);
    const old = ctx.typeBlock('a', { text: 'hello' }, 1, false);
    await new Promise(setImmediate);
    assert.ok(ctx.galTyping, 'the old block is typing');
    ctx.state.queueToken = 2;                       // a free input skipped the old reply
    const fresh = ctx.typeBlock('b', { text: 'world' }, 2, false);
    await new Promise(setImmediate);
    const freshMark = ctx.galTyping;
    waits.shift().resolve(false);                  // the old wait returns late
    assert.equal(await old, false);
    assert.equal(ctx.galTyping, freshMark, "the new block's mark survives");
    assert.ok(ctx.galTyping, 'so a click still speeds up the new text');
    // Let the new block finish: it clears its own mark.
    while (waits.length) { waits.shift().resolve(true); await new Promise(setImmediate); }
    assert.equal(await fresh, true);
    assert.equal(ctx.galTyping, null);
});

test("a curtain moved to another theater window's show does not take this show's buttons", () => {
    // galShowActive() run on its own: suggestions and invitations are hidden only for this show.
    const start = runtimeScript.indexOf('function galShowActive() {');
    const body = runtimeScript.slice(start, runtimeScript.indexOf('function galDecision(', start));
    const curtainState = { active: true, host: true, sessionId: 'a' };
    const ctx = vm.createContext({ state: { active: true, sessionId: 'a' }, window: { nekoGalCurtain: { state: () => curtainState } } });
    vm.runInContext(body.replace('function galShowActive(', 'globalThis.galShowActive = function galShowActive('), ctx);
    assert.equal(ctx.galShowActive(), true, 'the curtain shows this show');
    curtainState.sessionId = 'b';
    assert.equal(ctx.galShowActive(), false, "another window's show: this page keeps its buttons");
    curtainState.sessionId = '';
    assert.equal(ctx.galShowActive(), true, 'no session on the curtain yet: as before');
});
