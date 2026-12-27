'use strict';

// The face layer's own emotion motions, on the real SDK and the real host code:
// whatever interrupts them and whenever, the arms come back and nobody else's motion is hurt.

const test = require('node:test');
const assert = require('node:assert/strict');
const { createFaceFixture, motionData, MOTIONS, ARMS } = require('./fixtures/live2d_face_fixture.cjs');

const ARM = 'ParamArmLA01';
const deferred = () => { let resolve; const promise = new Promise(r => { resolve = r; }); return { promise, resolve }; };
async function withFace(run, options) {
    const f = await createFaceFixture(options);
    f.setRandom(() => .5);
    try { assert.ok(f.B.session, 'the face holds the avatar'); await run(f); } finally { f.release(); }
}
const rested = (f, label) => { for (const id of ARMS) assert.ok(f.offset(id) < .01, `${label}: ${id} is back (off by ${f.offset(id)})`); };

test('a host emotion plays the model\'s own motion at normal speed while the face keeps the avatar, then eases back', () => withFace(async f => {
    let applied = null;
    f.setRandom(() => 0);
    assert.equal(await f.m.setEmotion('happy', { onApplied: v => { applied = v; } }), true);
    f.setRandom(() => .5);
    assert.equal(applied, true);
    await f.seconds(1);
    assert.equal(f.playing(), 'happy');
    assert.ok(Math.abs(f.offset(ARM) - 12) < .01, 'the arm follows the motion');
    assert.equal(f.bridge._hostBusy(), '', 'its own motion does not make the face step aside');
    await f.seconds(.8);
    assert.equal(f.playing(), 'happy', 'not at double speed');
    const head = () => f.core.getParameterValueByIndex(f.core.getParameterIndex('ParamAngleX'));
    let prevArm = f.offset(ARM), prevHead = head(), over = false;
    for (let i = 0; i < 40; i++) {
        await f.frame();
        assert.ok(Math.abs(f.offset(ARM) - prevArm) < 2, 'the arm eases back, no jump');
        assert.ok(Math.abs(head() - prevHead) < 2, `nor does the head (${prevHead} -> ${head()})`);
        prevArm = f.offset(ARM); prevHead = head(); over = over || !f.playing();
    }
    assert.ok(over); rested(f, 'finished');
    assert.ok(f.B.session, 'the face never let go');
}));

// Rows: how far the motion has got. Columns: who interrupts.
const PHASES = {
    async loading(f) { const gate = deferred(), load = f.load; f.load = async g => { if (g === 'happy') await gate.promise; return load(g); }; const p = f.m.playMotion('happy'); await f.frames(3); return { gate, p }; },
    async playing(f) { const p = f.m.playMotion('happy'); await f.seconds(1); assert.ok(f.offset(ARM) > 11); return { p }; },
    async 'easing back'(f) { const p = f.m.playMotion('happy'); for (let i = 0; i < 90 && !f.B.fade; i++) await f.frame(); await f.frames(6); assert.ok(f.offset(ARM) > 1 && f.offset(ARM) < 11); return { p }; },
};
const INTERRUPTS = {
    click: f => { f.bridge._yieldToUser(); },
    music: f => { f.ctx.isMusicAudible = () => true; return () => { f.ctx.isMusicAudible = () => false; }; },
    'the theater': f => { f.ctx.nekoGalStage = { state: () => ({ began: true }) }; return () => { f.ctx.nekoGalStage = { state: () => ({ began: false }) }; }; },
    tutorial: f => { f.ctx.isInTutorial = true; return () => { f.ctx.isInTutorial = false; }; },
    'another performance': f => {
        const s = f.coordinator.acquire({ owner: 'x', avatarId: 'main-live2d', capabilities: ['expression', 'motion', 'lookAt'], priority: 5 });
        assert.ok(s); return () => f.coordinator.release(s.id);
    },
};
for (const [phase, start] of Object.entries(PHASES)) for (const [who, interrupt] of Object.entries(INTERRUPTS)) {
    test(`${who} while the motion is ${phase}: the arm comes back and the motion does not resurface`, () => withFace(async f => {
        const { gate, p } = await start(f);
        const n = f.starts.length;
        const end = interrupt(f);
        await f.frames(2);
        assert.ok(f.B.session === null, 'the face let go');
        if (gate) { gate.resolve(); assert.equal(await p, false); }
        await f.seconds(1.5);
        assert.equal(f.playing(), null); assert.equal(f.starts.length, n);
        rested(f, 'interrupted');
        if (end) end();
        await f.seconds(8);
        assert.ok(f.B.session, 'the face is back'); rested(f, 'after');
    }));
}

test('an own request let go while the SDK is starting it does not eat the host\'s request for the very same motion', () => withFace(async f => {
    await f.native.loadMotion('happy', 0);
    const load = f.native.loadMotion, gate = deferred(), entered = deferred();
    let calls = 0;
    f.native.loadMotion = async (...a) => { if (++calls === 2) { entered.resolve(); await gate.promise; } return load.apply(f.native, a); };
    const own = f.m.playMotion('happy');
    await entered.promise;                               // inside SDK startMotion, reservation made
    f.bridge._yieldToUser();
    const host = f.m.playActionMotion('happy', 0);
    await f.frames(2);
    gate.resolve();
    assert.equal(await own, false); assert.equal(await host, true);
    assert.deepEqual(f.starts, [{ group: 'happy', held: false }]);
    await f.seconds(1.5);
    assert.equal(f.playing(), 'happy', 'the host\'s motion runs on');
    await f.seconds(8); rested(f, 'after the host motion');
}));

test('a motion the user bound to "calm" plays; an unsaved, guessed mapping does not', () => withFace(async f => {
    f.setRandom(() => 0);
    delete f.native.settings.json.EmotionMapping;
    f.m.emotionMapping = { expressions: {}, motions: { neutral: ['happy.motion3.json'] } };
    await f.m.setEmotion('neutral'); await f.frames(3);
    assert.equal(f.playing(), null);
    f.native.settings.json.EmotionMapping = f.m.emotionMapping;
    await f.m.setEmotion('neutral'); await f.frames(3);
    assert.equal(f.playing(), 'happy');
}));

test('the face says when it holds the avatar (the music sway goes by it)', () => withFace(async f => {
    assert.equal(f.ctx.NekoFaceBridge.holding, true);
    f.bridge._yieldToUser(); assert.equal(f.ctx.NekoFaceBridge.holding, false);
}));

test('a blush the motion switched on goes off again when it ends', () => withFace(async f => {
    assert.ok(f.B.face.P.cheek, 'the face drives this one too, but only ever upwards');
    assert.equal(await f.m.playMotion('surprised'), true); await f.seconds(.5);
    assert.ok(f.offset('ParamCheek') > .9);
    await f.seconds(2.5);
    assert.ok(f.offset('ParamCheek') < .05, `left at ${f.offset('ParamCheek')}`);
}));

test('a mouth the motion opened closes again, also on a model with its own mouth parameter', () => withFace(async f => {
    const P = f.B.face.P, i = f.core.getParameterIndex('ParamArmRA01');      // stands in for a parameter the host's lip sync does not know
    P.mouthOpen = { id: 'ParamArmRA01', i, min: f.core.getParameterMinimumValue(i), max: f.core.getParameterMaximumValue(i), def: 0 };
    assert.equal(await f.m.playMotion('sad'), true); await f.seconds(1); assert.ok(f.offset('ParamArmRA01') > 7);
    await f.seconds(3); rested(f, 'finished');
}));

// ---- an idle motion the user chose in the model manager

const HAND = 'ParamHandLB';                              // only the idle motion moves it
const idling = f => f.native.state.currentGroup === 'PreviewAll';
const locked = (f, capability) => f.m.isAvatarPerformanceCapabilityLocked(capability);

test('an idle motion the user chose keeps looping while the face does its part', () => withFace(async f => {
    for (let i = 0; i < 12; i++) { await f.seconds(.5); assert.ok(idling(f)); assert.ok(f.offset(HAND) > .99, 'the hand follows it'); }
    assert.ok(locked(f, 'expression') && !locked(f, 'motion'));
    assert.ok(f.B.face.enabled && f.B.session);
    // an emotion motion plays over it, eases back, and the idle motion goes on
    assert.equal(await f.m.playMotion('happy'), true); await f.seconds(1);
    assert.equal(f.playing(), 'happy'); assert.ok(f.offset(ARM) > 11);
    let prev = f.offset(ARM), at = null;
    for (let i = 0; i < 90; i++) { await f.frame(); assert.ok(prev - f.offset(ARM) < 2, 'no jump'); prev = f.offset(ARM); if (at === null && idling(f)) at = i; }
    rested(f, 'finished'); assert.ok(idling(f) && f.offset(HAND) > .99);
}, { idle: true }));

for (const [who, interrupt] of Object.entries(INTERRUPTS)) test(`with a chosen idle motion, ${who} during an emotion motion: the arm comes back and the idle motion goes on`, () => withFace(async f => {
    assert.equal(await f.m.playMotion('happy'), true); await f.seconds(1);
    const end = interrupt(f); await f.frames(2); if (end) { await f.seconds(1); end(); }
    await f.seconds(8);
    rested(f, 'after'); assert.ok(f.B.session, 'the face is back'); assert.ok(idling(f), 'so is the idle motion');
}, { idle: true }));

test('an idle motion the app picked by itself is not a choice: the face stands in for it', () => withFace(async f => {
    await f.chooseIdle(true); await f.seconds(3);
    assert.ok(locked(f, 'motion')); assert.ok(f.B.keepIdle === false);
}));

test('taking over from a running idle motion eases its pose back instead of freezing it', () => withFace(async f => {
    f.bridge._yieldToUser(); f.B.yieldUntil = f.ctx.clock / 1000 + 1.5; f.B.lockRetry = -99;
    await f.chooseIdle(true); await f.seconds(1);
    assert.ok(f.B.session === null && f.offset(HAND) > .99, 'the host plays it');
    let prev = f.offset(HAND);
    for (let i = 0; i < 90; i++) { await f.frame(); assert.ok(prev - f.offset(HAND) < .2, 'no jump'); prev = f.offset(HAND); }
    assert.ok(f.B.session && f.offset(HAND) < .01);
}));

test('choosing an idle motion, or clearing it, takes effect while the face is running', () => withFace(async f => {
    assert.ok(locked(f, 'motion'));
    await f.chooseIdle(); await f.seconds(3);
    assert.ok(idling(f) && f.offset(HAND) > .99 && !locked(f, 'motion') && f.B.session);
    f.m._userIdleAnimations = []; await f.seconds(3);
    assert.ok(!idling(f) && locked(f, 'motion') && f.B.session);
    assert.ok(f.offset(HAND) < .01, `the hand is not left up (${f.offset(HAND)})`);
}));

test('a file that takes 3 s to load still plays; one that takes 16 s is dropped', () => withFace(async f => {
    for (const [secs, plays] of [[3, true], [16, false]]) {
        const gate = deferred(); f.load = async g => { await gate.promise; return f.runtime.sdk.Motion.create(MOTIONS[g]); };
        const group = plays ? 'happy' : 'sad', p = f.m.playMotion(group);
        await f.seconds(secs); gate.resolve();
        assert.equal(await p, plays);
        await f.frames(5);
        assert.equal(f.playing(), plays ? 'happy' : null);
        assert.equal(f.offset(plays ? ARM : 'ParamArmRA01') > 7, plays);
        await f.seconds(3); rested(f, `${secs} s`);
    }
    assert.ok(f.B.session);
}));

test('a file that never arrives does not keep the caller waiting: letting go answers at once, 15 s answers anyway', () => withFace(async f => {
    f.load = () => new Promise(() => {});
    let first = null, second = null;
    f.m.playMotion('happy').then(v => { first = v; });
    await f.frames(3); assert.equal(first, null);
    f.bridge._yieldToUser(); await f.tick();
    assert.equal(first, false);
    await f.seconds(8); assert.ok(f.B.session);
    f.m.playMotion('sad').then(v => { second = v; });
    await f.seconds(14.5); assert.equal(second, null);
    await f.seconds(1); assert.equal(second, false);
}));

test('a file that arrives after the computer slept through the 15 s is not played, even if the timer has not fired yet', () => withFace(async f => {
    const gate = deferred(), load = f.load; f.load = async g => { await gate.promise; return load(g); };
    const p = f.m.playMotion('happy'); await f.frames(2);
    f.ctx.clock += 60000; gate.resolve();
    assert.equal(await p, false); assert.equal(f.starts.length, 0);
}));

test('an emotion asked for on the old model does not start on the new one', () => withFace(async f => {
    const gate = deferred(), load = f.load; f.load = async g => { await gate.promise; return load(g); };
    const p = f.m.playMotion('happy'); await f.frames(2);
    let asked = 0; const real = f.m.playActionMotion; f.m.playActionMotion = (...a) => { asked++; return real.apply(f.m, a); };
    const next = Object.assign({}, f.model); f.m.currentModel = next;      // swapped in, not announced ready yet
    gate.resolve();
    assert.equal(await p, false); assert.equal(asked, 0);
    f.m.currentModel = f.model;
}));

test('detaching from a model that stays on screen puts the face back', () => withFace(async f => {
    const brow = () => f.core.getParameterValueByIndex(f.core.getParameterIndex('ParamBrowLY'));
    const i = f.core.getParameterIndex('ParamBrowLY'); f.core.setParameterValueByIndex(i, .8); f.core.saveParameters();
    f.ctx.NekoFaceBridge.detach();
    await f.frames(2);
    assert.ok(Math.abs(brow()) < .01, `brow left at ${brow()}`);
}));

test('a newer emotion replaces one that is still loading, and is refused while one is playing', () => withFace(async f => {
    const gate = deferred(), load = f.load;
    f.load = async g => { if (g === 'happy') await gate.promise; return load(g); };
    const first = f.m.playMotion('happy');
    await f.frames(3);
    assert.equal(await f.m.playMotion('sad'), true);
    gate.resolve(); assert.equal(await first, false);
    await f.seconds(1);
    assert.equal(await f.m.playMotion('happy'), false, 'one at a time, like the host');
    assert.equal(f.playing(), 'sad'); assert.ok(f.offset('ParamArmRA01') > 7);
    await f.seconds(2); rested(f, 'finished');
    assert.deepEqual(f.starts.map(s => s.group), ['sad']);
}));

test('a motion that never ends is stopped after 15 s without letting go of the avatar', () => withFace(async f => {
    f.load = async () => f.runtime.sdk.Motion.create(motionData(60, { [ARM]: 12 }));
    assert.equal(await f.m.playMotion('happy'), true);
    await f.seconds(14.8); assert.equal(f.playing(), 'happy');
    const session = f.B.session;
    await f.seconds(.3); assert.equal(f.playing(), null);
    assert.ok(f.offset(ARM) > 1, 'eases back, no jump');
    await f.seconds(1); rested(f, 'stopped');
    assert.ok(f.B.session === session, 'never let go');
}));

test('a motion someone forces in is left alone, and its pose is cleaned up before the face returns', () => withFace(async f => {
    await f.m.playMotion('happy'); await f.seconds(.5);
    assert.equal(await f.native.startMotion('Preview', 0, 3), true);
    await f.frames(2);
    assert.ok(f.B.session === null);
    await f.seconds(.8);
    assert.equal(f.playing(), 'Preview');
    await f.seconds(6);
    rested(f, 'after the forced motion'); assert.ok(f.B.session);
}));

test('the face waits for the host to finish easing its own motion back before taking over again', () => withFace(async f => {
    f.bridge._yieldToUser(); f.B.yieldUntil = 0; f.B.lockRetry = -99;
    assert.equal(await f.m.playActionMotion('Tap', 0), true);
    for (let i = 0; i < 60 && !f.B.session; i++) await f.frame();
    assert.ok(f.B.session, 'the face is back');
    rested(f, 'the host\'s motion');
}));

for (const saved of [4, 0]) test(`an arm the user saved at ${saved} still follows the emotion motion, offset by what they saved, and eases back to it`, () => withFace(async f => {
    f.apply({ [ARM]: saved }); f.m.installMouthOverride();
    const arm = () => f.core.getParameterValueByIndex(f.core.getParameterIndex(ARM));
    await f.seconds(.5); assert.ok(Math.abs(arm() - saved) < .01);
    assert.equal(await f.m.playMotion('happy'), true);
    await f.seconds(1); assert.ok(Math.abs(arm() - (12 + saved)) < .01, `with the motion: ${arm()}`);
    let prev = arm();
    for (let i = 0; i < 60; i++) { await f.frame(); assert.ok(Math.abs(arm() - prev) < 2, `no jump (${prev} -> ${arm()})`); prev = arm(); }
    assert.ok(Math.abs(arm() - saved) < .01, `back at the saved value: ${arm()}`);
    assert.equal(await f.m.playMotion('happy'), true); await f.seconds(1);
    f.bridge._yieldToUser(); await f.seconds(1);
    assert.ok(Math.abs(arm() - saved) < .01, `interrupted: ${arm()}`);
}));

test('a motion on the old model does not let the next model\'s motions past the lock', () => withFace(async f => {
    await f.m.playMotion('happy'); await f.frames(2);
    let ran = 0; const next = { internalModel: { coreModel: f.core, motionManager: { update() { ran++; }, state: {} } } };
    f.m.currentModel = next; f.m.installMouthOverride();      // swapped in; the face has not seen a frame yet
    next.internalModel.motionManager.update(f.core, 1);
    assert.equal(ran, 0);
    f.m.currentModel = f.model;
}));

test('switching to another kind of avatar takes the whole layer down', () => withFace(async f => {
    f.m.playMotion('happy'); await f.seconds(.5);
    f.m.currentModel = null;
    await f.frames(2);
    // Compared as booleans: printing the whole layer on a failure would eat all memory.
    assert.deepEqual([f.B.face === null, f.B.session === null, f.B.loop === null], [true, true, true], 'face, session, loop');
    assert.ok(f.m._motionLockOwnerPlaying === null);
    assert.equal(f.coordinator.sessions.size, 0);
    f.m.currentModel = f.model;
}));

test('a brow the user saved in the parameter editor stays where they put it while the face is in charge', () => withFace(async f => {
    const brow = () => f.core.getParameterValueByIndex(f.core.getParameterIndex('ParamBrowLY'));
    await f.seconds(1); assert.ok(Math.abs(brow()) < .2, `resting brow without a saved value (${brow()})`);
    f.apply({ ParamBrowLY: .5 }); f.m.installMouthOverride();
    await f.seconds(1);
    assert.ok(f.B.session); assert.ok(Math.abs(brow() - .5) < .2, `resting brow with .5 saved (${brow()})`);
}));

// ---- which reply an emotion belongs to (the host calls setEmotion without a turn, then says which turn it was, in one go)
const turn = f => {
    const ev = (name, turnId, more) => f.bridge['_on' + name]({ detail: { turnId, ...more } });
    return {
        start: id => ev('TurnStart', id), text: (id, text) => ev('Text', id, { text }), done: id => ev('TurnEnd', id), speak: id => ev('SpeechStart', id), end: id => ev('SpeechEnd', id),
        mood: async (id, emotion) => { f.m.setEmotion(emotion); ev('Emotion', id, { emotion }); await f.tick(); },
        dims: () => (f.B.face.plan ? f.B.face.plan.dims : {}),
        say(id, text) { this.start(id); this.text(id, text); this.speak(id); },
    };
};
const PLAIN = '今天的天气是晴天，气温二十度。';

test('a reply does not start with the emotion of the one before', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN + PLAIN); await f.seconds(.5); await t.mood('A', 'angry'); assert.ok(t.dims().anger > .5);
    await f.seconds(1); t.end('A'); await f.seconds(3);
    t.say('B', PLAIN + PLAIN); await f.seconds(.5); assert.ok(t.dims().anger === 0, 'before the result is in');
    await t.mood('B', 'neutral'); await f.seconds(6); assert.ok(t.dims().anger === 0, 'and after it said calm');
}));

test('a new reply starting does not take the emotion from the one still being spoken; it brings its own', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN.repeat(6)); await f.seconds(.3); await t.mood('A', 'happy');
    t.start('B'); t.text('B', PLAIN); await t.mood('B', 'sad');
    await f.seconds(12); assert.ok(f.B.face.sentIdx > 1 && t.dims().joy > .4 && t.dims().sad === 0, 'A keeps its own');
    t.end('A'); t.speak('B'); await f.seconds(.5); assert.ok(t.dims().sad > .5 && t.dims().joy === 0, 'B is sad from its first sentence');
}));

test('a result that comes after the next reply has begun stays with its own reply', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN); await f.seconds(1); t.end('A'); t.start('B'); await t.mood('A', 'angry');
    t.text('B', PLAIN); t.speak('B'); await f.seconds(.5); assert.ok(t.dims().anger === 0);
}));

test('a result that comes while the face has stepped aside for a click is used from the next sentence on', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN.repeat(8)); await f.seconds(.5); f.bridge._yieldToUser(); assert.ok(f.B.session === null);
    await f.seconds(.5); await t.mood('A', 'happy');
    await f.seconds(9); assert.ok(f.B.session && t.dims().joy > .4, JSON.stringify(t.dims().joy));
}));

test('a very long reply keeps its emotion to the end', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN.repeat(60)); await f.seconds(.3); await t.mood('A', 'happy'); await f.seconds(110);
    assert.ok(f.B.speaking && t.dims().joy > .4);
}));

test('an emotion asked for from elsewhere does not replace the one the reply already has', () => withFace(async f => {
    const t = turn(f);
    t.start('A'); t.text('A', PLAIN); await t.mood('A', 'sad');
    for (const other of ['excited', 'happy', 'neutral']) await f.m.setEmotion(other);
    t.speak('A'); await f.seconds(.5); assert.ok(t.dims().sad > .5 && t.dims().joy === 0);
}));

test('on a read-only terminal, where results come without a turn, they belong to the reply whose text was finished last', () => withFace(async f => {
    const t = turn(f); f.ctx.nekoTerminalControl = { isReadonly: () => true };
    t.say('A', PLAIN.repeat(4)); t.done('A'); await f.seconds(.3);
    t.start('B'); t.text('B', PLAIN); await f.m.setEmotion('happy');      // A's result, while B's text is still coming in
    assert.ok(t.dims().joy > .4); t.done('B'); await f.m.setEmotion('sad');
    await f.seconds(6); assert.ok(t.dims().joy > .4 && t.dims().sad === 0, 'A keeps its own');
    t.end('A'); t.speak('B'); await f.seconds(.5); assert.ok(t.dims().sad > .5 && t.dims().joy === 0, 'B has its own');
}));

test('speech without text does not keep the face of the reply before', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN); await f.seconds(.3); await t.mood('A', 'angry'); await f.seconds(2); t.end('A'); await f.seconds(3);
    assert.ok(f.B.face.dim.anger > .3, 'still fading');
    t.start('B'); t.speak('B'); await f.seconds(8); assert.ok(f.B.speaking && f.B.face.dim.anger < .02, String(f.B.face.dim.anger));
}));

test('a request its caller has already withdrawn is refused; one that is taken plays on after the caller is done with it', () => withFace(async f => {
    f.setRandom(() => 0);
    const gone = new f.ctx.AbortController(); gone.abort();
    assert.deepEqual([await f.m.setEmotion('sad', { isCurrent: () => false }), await f.m.setEmotion('sad', { signal: gone.signal })], [false, false]);
    assert.ok(f.B.own === null && f.B.face.hostLabel == null);
    let pending = true; const gate = deferred(), load = f.load; f.load = async g => { await gate.promise; return load(g); };
    assert.equal(await f.m.setEmotion('happy', { isCurrent: () => pending }), true); pending = false;
    await f.seconds(1); gate.resolve(); await f.frames(5); assert.equal(f.playing(), 'happy');
}));

test('the body goes with the reply too: a result for the next one waits until that one is spoken', () => withFace(async f => {
    f.setRandom(() => 0);
    const t = turn(f);
    t.say('A', PLAIN.repeat(6)); await f.seconds(.3); await t.mood('A', 'happy'); await f.frames(5); assert.equal(f.playing(), 'happy');
    await f.seconds(8); t.start('B'); t.text('B', PLAIN); await t.mood('B', 'sad'); await f.seconds(1);
    assert.ok(f.playing() === null && f.B.speakTurn === 'A');
    t.end('A'); t.speak('B'); await f.frames(5); assert.equal(f.playing(), 'sad');
    await f.seconds(9); t.end('B'); t.start('C'); await t.mood('B', 'angry'); t.speak('C'); await f.frames(5);
    assert.equal(f.playing(), null, 'a result that comes too late moves nothing');
}));

test('an emotion asked for from elsewhere while a reply is spoken shows at once and is gone with the next sentence', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN.repeat(6)); await f.seconds(.3); await t.mood('A', 'sad');
    await f.m.setEmotion('happy'); assert.ok(t.dims().joy > .4);
    const at = f.B.face.sentIdx; while (f.B.face.sentIdx === at) await f.frame();
    assert.ok(t.dims().sad > .5 && t.dims().joy === 0);
}));

test('an emotion from elsewhere is gone with the next sentence of a calm reply too', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN.repeat(6)); await f.seconds(.3); await t.mood('A', 'neutral');
    await f.m.setEmotion('happy'); assert.ok(t.dims().joy > .4);
    const at = f.B.face.sentIdx; while (f.B.face.sentIdx === at) await f.frame();
    assert.equal(t.dims().joy, 0);
}));

test('speech that stalls and goes on keeps the mood of its reply; a result that comes only then is used as well', () => withFace(async f => {
    const t = turn(f), sad = () => f.B.face.dim.sad;
    t.say('A', PLAIN.repeat(4)); t.done('A'); await f.seconds(.3); await t.mood('A', 'sad'); await f.seconds(3);
    t.end('A'); await f.seconds(1); t.speak('A'); await f.seconds(6);
    assert.ok(f.B.face.plan === null && sad() > .4, String(sad()));
    t.end('A'); await f.seconds(20);
    t.say('B', PLAIN); t.done('B'); await f.seconds(1); t.end('B'); await f.seconds(1); t.speak('B'); await f.seconds(3); assert.ok(sad() < .1);
    await t.mood('B', 'sad'); await f.seconds(3); assert.ok(sad() > .4);
}));

test('the same when the result comes while the face has stepped aside', () => withFace(async f => {
    const t = turn(f);
    t.say('A', PLAIN); t.done('A'); await f.seconds(1); f.bridge._yieldToUser(); t.end('A'); await f.seconds(1); t.speak('A');
    await t.mood('A', 'sad'); assert.ok(f.B.session === null);
    await f.seconds(8); assert.ok(f.B.session && f.B.face.plan === null && f.B.face.dim.sad > .4, String(f.B.face.dim.sad));
}));

test('replies waiting to be spoken each keep their motion until it is their turn', () => withFace(async f => {
    f.setRandom(() => 0);
    const t = turn(f), order = [['A', 'happy'], ['B', 'sad'], ['C', 'angry']];
    for (const [id, e] of order) { t.start(id); t.text(id, PLAIN); t.done(id); await t.mood(id, e); }
    await f.frames(5); assert.equal(f.playing(), null, 'nobody is speaking yet');
    f.bridge._yieldToUser();      // stepped aside just as A begins: it comes with the face
    for (const [id, e] of order) {
        t.speak(id); await f.frames(5); if (id === 'A') { assert.equal(f.playing(), null); await f.seconds(5); }
        assert.equal(f.playing(), e, id); await f.seconds(7);
        if (id === 'B') { f.B.waiting = ['C']; t.end('B'); assert.equal(f.B.speakTurn, 'C'); t.start('D'); t.speak('D'); await f.frames(5); assert.equal(f.playing(), null, 'C was cut off as it began'); t.end('D'); f.B.waiting = []; }
        else t.end(id);
    }
}));

test('with a chosen idle motion the face holds no motion lock, and so keeps out while someone else does', () => withFace(async f => {
    await f.seconds(1); assert.ok(f.B.keepIdle);
    const other = f.coordinator.acquire({ owner: 'x', avatarId: 'main-live2d', capabilities: ['motion'], priority: 5 });
    assert.equal(await f.m.playMotion('happy'), false); await f.frames(3); assert.ok(f.playing() !== 'happy');
    f.coordinator.release(other.id); const p = f.m.playMotion('happy'); await f.frames(3); assert.equal(await p, true); assert.equal(f.playing(), 'happy');
}, { idle: true }));

test('a motion that takes long to load does not turn up in the next reply', () => withFace(async f => {
    f.setRandom(() => 0);
    const t = turn(f), gate = deferred(), load = f.load; f.load = async g => { if (g === 'happy') await gate.promise; return load(g); };
    t.say('A', PLAIN); await f.seconds(.3); await t.mood('A', 'happy'); await f.seconds(2); t.end('A');
    t.say('B', PLAIN); await f.frames(3); gate.resolve(); await f.frames(10); assert.equal(f.playing(), null);
    await t.mood('B', 'sad'); await f.frames(5); assert.equal(f.playing(), 'sad');
}));

test('a face that comes while she is speaking joins in; what was said before is not said again', () => withFace(async f => {
    const t = turn(f), TEXT = ['第一句话在这里说完。', '第二句话在这里说完。', '第三句话在这里说完。', '第四句话在这里说完。'];
    f.ctx.NekoFaceBridge.detach();
    t.say('A', TEXT.join('')); t.done('A'); await f.seconds(4); assert.ok(f.B.face === null);
    await f.bridge._attachNow(f.m, f.model, ''); await f.frames(3); await t.mood('A', 'sad'); await f.frames(3);
    assert.ok(f.B.face.state === 'speaking' && t.dims().sad > .5); assert.equal(f.B.tl.cur.text, TEXT[1]);
    const into = f.B.tl.time(f.ctx.clock / 1000) - f.B.tl.cur.start; assert.ok(into > .5 && into < f.B.tl.cur.est + .5, `some way into it, not at its first word (${into})`);
    await f.seconds(6); t.end('A');
    f.ctx.NekoFaceBridge.detach(); t.say('B', PLAIN); t.done('B'); await f.seconds(3); t.end('B');      // said to its end without a face
    await f.bridge._attachNow(f.m, f.model, '');
    for (let i = 0; i < 60; i++) { await f.seconds(.5); assert.ok(!f.B.textOnly); }
}));

test('a motion that waits for its sound is not played either once the next reply has begun', () => withFace(async f => {
    f.setRandom(() => 0);
    const t = turn(f), gate = deferred(), SM = f.ctx.PIXI.live2d.SoundManager, real = {};
    for (const k of ['add', 'addContext', 'addAnalyzer', 'dispose', 'play']) { real[k] = SM[k]; SM[k] = () => ({}); }
    f.native.definitions.happy[0].Sound = 'happy.wav'; f.native.settings.resolveURL = file => file;
    let waits = 0; SM.play = () => { waits++; return gate.promise; };
    t.say('A', PLAIN); await f.seconds(.3); await t.mood('A', 'happy'); await f.frames(3); assert.equal(f.B.own.phase, 'start');
    t.end('A'); t.say('B', PLAIN); await f.frames(3); gate.resolve(); await f.frames(5);
    assert.equal(waits, 1); assert.ok(f.playing() === null && f.B.own === null && f.B.session); rested(f, 'nothing of it stays');
    Object.assign(SM, real);
}));

test('motions that were called off do not count as shown', () => withFace(async f => {
    f.setRandom(() => 0);
    const gate = deferred(), load = f.load; f.load = async g => { await gate.promise; return load(g); };
    f.m.playMotion('happy'); f.m.playMotion('sad'); await f.frames(2); f.bridge._yieldToUser(); gate.resolve(); await f.seconds(7);
    assert.ok(f.B.session); await f.m.setEmotion('happy'); await f.frames(5); assert.equal(f.playing(), 'happy');
}));

test('a reply shown without sound ends with its face; if its sound comes after all, it starts at the beginning', () => withFace(async f => {
    const t = turn(f), TEXT = ['第一句话在这里说完。', '第二句话在这里说完。', '第三句话在这里说完。'];
    const silent = async id => { f.B.sawSpeech = true; f.B.ttsLags = [0]; t.start(id); t.text(id, TEXT.join('')); t.done(id); await f.seconds(5); assert.ok(f.B.textOnly && f.B.tl.line.sentences.length > 1, id); };
    await silent('A'); f.ctx.NekoFaceBridge.detach(); await f.bridge._attachNow(f.m, f.model, ''); await f.frames(3);
    assert.ok(!f.B.textOnly); t.speak('A'); assert.deepEqual([f.B.tl.cur.text, ...f.B.tl.pending], TEXT); await f.seconds(9); t.end('A');
    await silent('B'); await t.mood('B', 'happy'); f.ctx.NekoFaceBridge.detach(); t.say('C', PLAIN); t.end('C'); f.ctx.clock += 120000;
    await f.bridge._attachNow(f.m, f.model, ''); await f.seconds(3); assert.ok(f.B.face.dim.joy < .05, 'two minutes later');
    t.say('D', PLAIN); await f.seconds(3); t.end('D'); for (let i = 0; i < 40; i++) { await f.seconds(.5); assert.ok(!f.B.textOnly); }
}));

test('a reply the user broke off does not move the body any more, even if its motion was still loading', () => withFace(async f => {
    f.setRandom(() => 0);
    const t = turn(f), gate = deferred(), load = f.load; f.load = async g => { await gate.promise; return load(g); };
    t.start('A'); t.text('A', PLAIN); t.done('A'); await t.mood('A', 'happy'); t.speak('A'); await f.frames(3); assert.equal(f.B.own.phase, 'load');
    f.bridge._onSpeechCancel(); await f.frames(2); gate.resolve(); await f.frames(5);
    assert.ok(f.playing() === null && f.B.own === null); await f.m.setEmotion('sad'); await f.frames(5); assert.equal(f.playing(), 'sad', 'what comes later is not held back');
}));

test('sentences that came while a reply was shown without sound are there when its sound comes', () => withFace(async f => {
    const t = turn(f), TEXT = ['第一句话在这里说完。', '第二句话在这里说完。', '第三句话在这里说完。'];
    f.B.sawSpeech = true; f.B.ttsLags = [0]; t.start('A'); t.text('A', TEXT[0] + TEXT[1]); t.done('A'); await f.seconds(3.5); assert.ok(f.B.textOnly);
    t.text('A', TEXT[2]); f.ctx.NekoFaceBridge.detach(); await f.bridge._attachNow(f.m, f.model, ''); t.speak('A');
    assert.deepEqual([f.B.tl.cur.text, ...f.B.tl.pending], TEXT);
}));

test('joining in the middle of a sentence does not catch up on its nods and bounces all at once', () => withFace(async f => {
    const t = turn(f), LAUGH = '哈哈哈哈哈，今天真的是太开心了，所以想和你多说几句。';
    t.say('A', LAUGH); await f.frames(2); const all = f.B.face.cues.length; assert.ok(all > 3); t.end('A');
    f.ctx.NekoFaceBridge.detach(); t.say('B', LAUGH); await f.seconds(2); await f.bridge._attachNow(f.m, f.model, ''); await f.frames(2);
    assert.ok(f.B.tl.cur.text === LAUGH && f.B.face.joined > 1.5 && f.B.face.cues.length < all && f.B.face.cues.every(c => c.at >= f.B.face.joined));
    t.end('B'); t.say('C', '唉，' + PLAIN); await f.frames(2); assert.ok(f.B.face.joined === 0 && f.B.face.cues.some(c => c.at < 0), 'from the start: a sigh begins before its word');
}));
