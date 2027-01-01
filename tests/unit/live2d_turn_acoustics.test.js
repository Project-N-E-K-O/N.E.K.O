'use strict';
const test = require('node:test');
const vm = require('node:vm');
const { read } = require('./fixtures/live2d_runtime_fixture.cjs');
const assert = require('node:assert/strict');
const { createFaceFixture } = require('./fixtures/live2d_face_fixture.cjs');

async function speech(t) {
    const f = await createFaceFixture();
    t.after(() => f.release());
    f.setRandom(() => .5);
    f.ctx.NekoSettingsStore = { get: key => key === 'disableTts' ? true : undefined };
    const sample = Float32Array.from({ length: 2048 }, (_, i) => .16 * Math.sin(2 * Math.PI * 240 * i / 48000));
    f.ctx.appState = { globalAnalyser: {
        fftSize: sample.length, context: { sampleRate: 48000 },
        getFloatTimeDomainData: out => out.set(sample),
    } };
    function send(name, turnId, detail) {
        f.bridge['_on' + name]({ detail: { turnId, ...detail } });
    }
    function reply(id) {
        send('TurnStart', id);
        send('Text', id, { origin: 'chat', text: 'A short reply.', isNewMessage: true });
        send('TurnEnd', id);
    }
    return { f, face: f.B.face, send, reply };
}

test('a replacement that starts in silence cannot inherit a pause or breath from the previous voice', async t => {
    const { f, face, send, reply } = await speech(t);
    reply('A');
    send('SpeechStart', 'A');
    await f.seconds(.56);
    assert.ok(face.audio.voicedFor > .4 && face.audio.f0s.length > 0);
    f.ctx.appState.globalAnalyser = null;
    reply('B');
    send('SpeechStart', 'B');
    await f.seconds(.25);
    assert.equal(face.audio.voicedFor, 0);
    assert.equal(face.audio.nEnv, 0);
    assert.ok(face.audio.silentFor > .18);
    assert.ok(!face.audio.paused, 'the new voice has not sounded yet');
    assert.ok(!face.pulses.some(p => p.kind === 'inhale'));
});

test('new speech forgets old peaks but retains facial animation refractory periods', async t => {
    const { f, face } = await speech(t);
    function beat(env, f0) {
        f.ctx.clock += 17;
        face.onAudio({ env, f0, voiced: true });
    }
    face.speak(null);
    beat(.95, 220);
    face._flash(1);
    face._nod();
    const { lastFlash, lastNod } = face.audio;
    face.speak(null);
    assert.equal(face.audio.lastFlash, lastFlash);
    assert.equal(face.audio.lastNod, lastNod);
    const previous = face.stats.stress;
    for (let i = 0; i < 12; i++) beat(.12, 220);
    beat(.13, 250);
    beat(.11, 250);
    assert.equal(face.stats.stress, previous, 'a quiet syllable is not accented by the previous loud one');
    for (let i = 0; i < 10; i++) beat(.12, 220);
    beat(.65, 250);
    beat(.18, 250);
    assert.equal(face.stats.stress, previous + 1);
    assert.equal(face._stressAt, face.clock);
    face.endSpeech();
    assert.ok(face._stressAt == null);
    assert.equal(face.audio.f0s.length, 0);
});

test('adjacent speech buffers keep one acoustic reference and a real pause can still occur', async t => {
    const { f, face, send, reply } = await speech(t);
    reply('A');
    send('SpeechStart', 'A', { speechId: 'first' });
    await f.seconds(.56);
    const count = face.audio.nEnv;
    send('SpeechStart', 'A', { speechId: 'next' });
    send('SpeechEnd', 'A', { speechId: 'first' });
    await f.frame();
    assert.ok(face.audio.nEnv > count && face.audio.voicedFor > .4);
    f.ctx.appState.globalAnalyser = null;
    await f.seconds(.25);
    assert.equal(face.audio.paused, true);
    assert.ok(face.pulses.some(p => p.kind === 'inhale'));
    send('SpeechEnd', 'A', { speechId: 'next' });
    assert.ok(!face.audio.paused);
    assert.equal(face.audio.silentFor, 0);
});

test('cancellation, muted fallback and late end events cannot contaminate the next speaking turn', async t => {
    const { f, face, send, reply } = await speech(t);
    reply('A');
    send('SpeechStart', 'A');
    await f.seconds(.56);
    reply('queued');
    send('SpeechCancel', 'A', { source: 'user_activity' });
    reply('muted');
    await f.seconds(1.6);
    assert.equal(f.B.speakTurn, 'muted');
    assert.ok(f.B.textOnly);
    assert.equal(face.audio.voicedFor, 0);
    assert.equal(face.audio.f0s.length, 0);
    send('SpeechStart', 'muted');
    await f.seconds(.45);
    const count = face.audio.nEnv;
    assert.ok(count > 0);
    send('SpeechEnd', 'A');
    send('SpeechStart', 'queued');
    await f.frame(26000);
    assert.equal(f.B.speakTurn, 'muted');
    assert.ok(face.audio.nEnv > count);
});

test('tail pitch is a frame-local option and does not feed the normal facial pitch history', async t => {
    const { f, face, send, reply } = await speech(t);
    reply('A');
    send('SpeechStart', 'A');
    const analyser = f.ctx.appState.globalAnalyser;
    const tone = analyser.getFloatTimeDomainData;
    analyser.getFloatTimeDomainData = out => { tone(out); out.fill(0, 0, 1024); };
    const seen = [];
    let stale;
    f.B.presence = {
        update(id, current, frame) {
            seen.push([frame.f0, frame.tailPitch?.() ?? null]);
            if (frame.tailPitch) stale = frame.tailPitch.bind(frame);
        },
        reserves() { return false; }, destroy() {},
    };
    await f.frame(50);
    assert.equal(seen[0][0], 0);
    assert.ok(seen[0][1] > 0);
    assert.equal(stale(), 0);
    assert.equal(face.audio.f0s.length, 0);
    await f.frame(16);
    assert.deepEqual(seen[1], [0, null]);
    analyser.getFloatTimeDomainData = tone;
    await f.frame(50);
    assert.ok(seen[2][0] > 0);
    assert.equal(seen[2][1], null);
    assert.equal(face.audio.f0s.length, 1);
    assert.equal(stale(), 0);
    analyser.getFloatTimeDomainData = out => { tone(out); out.fill(0, 0, 1024); };
    f.B.presence.update = (id, current, frame) => {
        stale = frame.tailPitch.bind(frame);
        throw new Error('retiring model');
    };
    await f.frame(50);
    assert.equal(stale(), 0, 'an interrupted draw also retires the reader');
});

async function quietResumption(t, fps, second, riseAt) {
    const { f, send, reply } = await speech(t);
    f.ctx.NekoFaceBridge.detach();
    f.m._isModelReadyForInteraction = true;
    for (const name of ['neko-everyday', 'neko-presence']) {
        vm.runInContext(read('static/live2d/face/' + name + '.js'), f.ctx);
    }
    const shots = [];
    f.ctx.NekoLive2DPresenceMotion = { create: () => ({
        apply(shot) { shots.push(shot); return true; }, reset() {}, destroy() {},
    }) };
    await f.bridge._attachNow(f.m, f.model, '');
    await f.frame();
    const dt = 1000 / fps;
    const analyser = f.ctx.appState.globalAnalyser;
    const tone = new Float32Array(2048);
    analyser.getFloatTimeDomainData(tone);
    // A single impulse per buffer has energy but no periodic structure.
    analyser.getFloatTimeDomainData = out => out.set(tone);
    reply('A');
    send('Emotion', 'A', { emotion: 'happy' });
    send('SpeechStart', 'A');
    for (let i = 0; i < fps * .85; i++) await f.frame(dt);
    tone.fill(0);
    for (let i = 0; i < fps * .75; i++) await f.frame(dt);
    assert.ok(f.B.face.audio.paused);
    assert.equal(shots.length, 0);
    for (let i = 0; i < fps * .42; i++) {
        tone.fill(0);
        if (i === 0 || (second && i === 1)) {
            const start = i === 0 ? 0 : 1024;
            for (let j = start; j < tone.length; j++) tone[j] = .045 * Math.sin(2 * Math.PI * 240 * j / 48000);
        } else if (i >= riseAt) {
            for (let j = 0; j < tone.length; j++) tone[j] = .25 * Math.sin(2 * Math.PI * 240 * j / 48000);
        } else {
            tone[20] = 1;
        }
        await f.frame(dt);
    }
    return shots.length;
}

test('a measured soft beat uses two distinct frames and ends at 140 ms on slow renderers', async t => {
    for (const fps of [20, 24]) {
        assert.ok(await quietResumption(t, fps, true, Infinity) > 0);
        assert.equal(await quietResumption(t, fps, false, Infinity), 0);
    }
    assert.ok(await quietResumption(t, 24, true, 4) > 0, 'the next syllable at 167 ms is outside the window');
    assert.equal(await quietResumption(t, 24, true, 3), 0, 'the same rise at 125 ms is inside');
});
