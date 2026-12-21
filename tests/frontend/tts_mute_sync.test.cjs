// What the voice volume tells the backend when she can no longer be heard
// (static/app/app-audio-playback.js, createTtsMuteSync).
//
// The backend field behind POST /api/config/tts_mute is the same one the AI Service
// page's "disable speech" switch writes. So the volume control only undoes what it
// turned off itself, and never treats that switch as "muted" on its own.
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const { test } = require('node:test');
const assert = require('node:assert/strict');

const { readMigratedPartSource } = require('../../static/app-part-test-utils.cjs');
const legacyPath = 'static/app/app-audio-playback.js';
const source = flatDomainScript(legacyPath);

function extractFunction(name, sourceText = source) {
    const start = sourceText.indexOf('function ' + name + '(');
    assert.ok(start >= 0, name + ' must exist');
    let depth = 0;
    for (let i = sourceText.indexOf('{', start); i < sourceText.length; i += 1) {
        if (sourceText[i] === '{') depth += 1;
        else if (sourceText[i] === '}') {
            depth -= 1;
            if (depth === 0) return sourceText.slice(start, i + 1);
        }
    }
    throw new Error('unbalanced braces in ' + name);
}

const createTtsMuteSync = new Function(extractFunction('createTtsMuteSync') + '; return createTtsMuteSync;')();

// A backend that remembers the flag, and a page whose state the test flips.
function fixture(options = {}) {
    const world = {
        silent: false,
        owned: options.owned === true,
        backendMuted: options.backendMuted === true,
        available: options.available !== false,
        calls: [],
        gates: [],
    };
    const request = (method, body) => {
        world.calls.push(method + (body ? ' ' + JSON.stringify(body) : ''));
        const answer = () => {
            if (!world.available) return null;
            if (method === 'POST') world.backendMuted = body.muted;
            return { muted: world.backendMuted };
        };
        if (!options.gated) return Promise.resolve().then(answer);
        // Held until the test lets it through, to interleave user actions with a pending request.
        return new Promise((resolve) => { world.gates.push(() => resolve(answer())); });
    };
    world.sync = createTtsMuteSync({
        isSilent: () => world.silent,
        request,
        getOwned: () => world.owned,
        setOwned: (value) => { world.owned = value; },
    });
    return world;
}

test('muting turns synthesis off and unmuting turns it back on', async () => {
    const world = fixture();
    world.silent = true;
    await world.sync();
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}']);
    assert.equal(world.backendMuted, true);
    assert.equal(world.owned, true);

    world.silent = false;
    await world.sync();
    assert.deepEqual(world.calls.slice(2), ['POST {"muted":false}']);
    assert.equal(world.backendMuted, false);
    assert.equal(world.owned, false);
});

test('nothing is sent while the state has not changed', async () => {
    const world = fixture();
    await world.sync();
    assert.deepEqual(world.calls, []);
    world.silent = true;
    await world.sync();
    await world.sync();
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}']);
});

test('speech already disabled elsewhere is left alone in both directions', async () => {
    // The user turned speech off on the AI Service page; the volume control did not.
    const world = fixture({ backendMuted: true });
    world.silent = true;
    await world.sync();
    assert.deepEqual(world.calls, ['GET']);
    assert.equal(world.owned, false);

    world.silent = false;
    await world.sync();
    assert.deepEqual(world.calls, ['GET']);
    assert.equal(world.backendMuted, true);
});

test('a backend without the interface records nothing and is asked again next time', async () => {
    const world = fixture({ available: false });
    world.silent = true;
    await world.sync();
    assert.deepEqual(world.calls, ['GET']);
    assert.equal(world.owned, false);

    world.available = true;
    await world.sync();
    assert.deepEqual(world.calls.slice(1), ['GET', 'POST {"muted":true}']);
    assert.equal(world.owned, true);
});

test('a failed restore keeps the note so the next attempt still restores', async () => {
    const world = fixture({ owned: true, backendMuted: true });
    world.available = false;
    await world.sync();
    assert.deepEqual(world.calls, ['POST {"muted":false}']);
    assert.equal(world.owned, true);

    world.available = true;
    await world.sync();
    assert.equal(world.backendMuted, false);
    assert.equal(world.owned, false);
});

test('unmuting while the first question is still out does not turn synthesis off', async () => {
    const world = fixture({ gated: true });
    world.silent = true;
    const done = world.sync();
    await Promise.resolve();
    await Promise.resolve();
    assert.deepEqual(world.calls, ['GET']);
    // She can be heard again before the backend answered.
    world.silent = false;
    world.gates.shift()();
    await done;
    assert.deepEqual(world.calls, ['GET']);
    assert.equal(world.backendMuted, false);
    assert.equal(world.owned, false);
});

test('quick mute then unmute is sent in order, one request at a time', async () => {
    const world = fixture({ gated: true });
    world.silent = true;
    const first = world.sync();
    await Promise.resolve();
    await Promise.resolve();
    world.gates.shift()();           // GET answered: not muted
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}']);
    // The user unmutes while the POST is still out: the restore waits for it.
    world.silent = false;
    const second = world.sync();
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}']);
    world.gates.shift()();           // POST true lands
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}', 'POST {"muted":false}']);
    world.gates.shift()();
    await first;
    await second;
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}', 'POST {"muted":false}']);
    assert.equal(world.backendMuted, false);
    assert.equal(world.owned, false);
});

test('another window unmuting while the mute is still out gets synthesis restored here', async () => {
    // That window saw nothing owned yet, so it sent nothing; this window settles it after recording ownership.
    const world = fixture({ gated: true });
    world.silent = true;
    const done = world.sync();
    await Promise.resolve();
    await Promise.resolve();
    world.gates.shift()();           // GET answered: not muted
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}']);
    world.silent = false;            // the shared volume changed under it; no sync() from this window
    world.gates.shift()();           // POST true lands
    await new Promise((resolve) => setImmediate(resolve));
    assert.deepEqual(world.calls, ['GET', 'POST {"muted":true}', 'POST {"muted":false}']);
    world.gates.shift()();
    await done;
    assert.equal(world.backendMuted, false);
    assert.equal(world.owned, false);
});

test('the voice channel reports only settled changes, and silence means muted or zero', () => {
    // Dragging sends previews (not persisted); only a release or the mute button settles.
    const raw = readMigratedPartSource(legacyPath);
    const channel = extractFunction('createVolumeChannel', raw);
    assert.match(channel, /if \(persist !== false\) settled\(\);/);
    assert.match(channel, /isSilent: function \(\) \{ return S\[spec\.mutedField\] === true \|\| !\(S\[spec\.volumeField\] > 0\); \}/);
    assert.ok(raw.includes("onSettled: function () { syncTtsMute(); }"));
    assert.ok(raw.includes("var TTS_MUTE_ENDPOINT = '/api/config/tts_mute';"));
});
