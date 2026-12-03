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
    // Only a launch from the selector is user-initiated (gal-stage.js may then call her back).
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
