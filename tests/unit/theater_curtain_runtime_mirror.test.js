const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');

const projectRoot = path.resolve(__dirname, '..', '..');
const runtimeSource = fs.readFileSync(path.join(projectRoot, 'static', 'app', 'app-theater-runtime.js'), 'utf8');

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
    const emit = runtimeSource.slice(runtimeSource.indexOf('function emitStage(kind, detail) {'));
    assert.match(emit.slice(0, 120), /openStageChannel\(\); openMirrorChannel\(\);/);
});

const vm = require('node:vm');
const mirrorSource = fs.readFileSync(path.join(projectRoot, 'static', 'theater', 'curtain', 'mirror.js'), 'utf8');

test('mirror inputs carry the session of the box shown, and the runtime drops other sessions', () => {
    const sent = [];
    let chan = null;
    class Chan { constructor() { chan = this; } postMessage(m) { sent.push(JSON.parse(JSON.stringify(m))); } }
    const handlers = {};
    const host = {
        setViewProps() {}, openWindow() {}, closeWindow() {},
        setOnTheaterSubmit(fn) { handlers.submit = fn; },
        setOnTheaterSuggestedInputSelect(fn) { handlers.choice = fn; },
        setOnTheaterEnd(fn) { handlers.end = fn; },
    };
    const window = {
        __LANLAN_IS_ELECTRON_PET__: true, reactChatWindowHost: host, BroadcastChannel: Chan,
        setInterval: () => 0,
    };
    window.window = window;
    const document = { getElementById: () => ({ style: {} }), body: { classList: { add() {}, remove() {} } },
        createElement: () => ({}), head: { appendChild() {} } };
    vm.runInContext(mirrorSource, vm.createContext(Object.assign(window, { document })));
    chan.onmessage({ data: { t: 'props', sessionId: 'x', props: { theaterPresentation: { active: true } } } });
    handlers.submit('hello');
    handlers.choice('go left');
    assert.deepEqual(sent.filter((m) => m.t === 'submit' || m.t === 'choice').map((m) => m.sessionId), ['x', 'x']);
    // Runtime side: props carry the session, and inputs of another session are rejected.
    assert.match(runtimeSource, /postMessage\(\{ t: 'props', props: viewProps, sessionId: state\.sessionId \}\)/);
    const handler = runtimeSource.slice(runtimeSource.indexOf('function onMirrorMessage(ev)'));
    assert.match(handler.slice(0, 1400), /if \(m\.sessionId && state\.sessionId && String\(m\.sessionId\) !== String\(state\.sessionId\)\) return;\s*if \(m\.t === 'submit'/);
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
    const handler = runtimeSource.slice(runtimeSource.indexOf('function onMirrorMessage(ev)'));
    assert.match(handler.slice(0, 600), /if \(m\.t === 'alive'\) \{[\s\S]{0,300}if \(m\.sessionId && state\.sessionId && String\(m\.sessionId\) !== String\(state\.sessionId\)\) return;\s*var was = mirrorActive\(\);/);
    assert.match(runtimeSource, /postMessage\(\{ t: 'stop', sessionId: state\.sessionId \}\)/);
});

test('a relayed end whose selector opened in the pet window hands the receipt over by broadcast', () => {
    const fn = runtimeSource.slice(runtimeSource.indexOf('function returnToSelector('));
    assert.match(fn.slice(0, 1400), /if \(!preparedSelector && selectorElsewhere\) \{\s*var relayedReceipt = state\.pendingEnd;\s*sendPendingEnd\(null\);\s*clear\(clearReason\);\s*pendingSelectorEnd = relayedReceipt \? \{target: null, receipt: relayedReceipt\} : null;\s*return true;/);
    // A selector that loads later asks with selector-ready and gets the broadcast receipt again.
    assert.match(runtimeSource, /pendingSelectorEnd\.target === target \|\| pendingSelectorEnd\.target === null/);
    // Each requestEnd keeps its own flag and hands it over right before each returnToSelector call,
    // so a second request entering while the first awaits /end cannot overwrite it.
    const req = runtimeSource.slice(runtimeSource.indexOf('async function requestEnd(options)'));
    const body = req.slice(0, req.indexOf('async function restorePointer()'));
    assert.match(body, /var selectorElsewhere = !!\(options && options\.selectorElsewhere === true\);/);
    const calls = body.match(/return returnToSelector\(/g) || [];
    const handed = body.match(/endSelectorElsewhere = selectorElsewhere;\s*return returnToSelector\(/g) || [];
    assert.ok(calls.length >= 4 && handed.length === calls.length, calls.length + ' calls, ' + handed.length + ' handed over');
    assert.doesNotMatch(body, /endSelectorElsewhere = !!\(options/);
});
