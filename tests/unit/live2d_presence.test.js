'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const { sample, apply } = require('../../static/live2d/face/neko-presence.js');
const { createFaceFixture } = require('./fixtures/live2d_face_fixture.cjs');

test('the cushion pose lands on alternate sides and looks up after its second bounce', () => {
    const first = sample('cushion', .4), second = sample('cushion', .96);
    assert.ok(first.headX > 0 && second.headX < 0);
    assert.ok(first.headY < 0 && second.headY < 0);
    assert.ok(first.gy < 0 && second.gy < 0);
    assert.equal(sample('cushion', 1.66).gaze, 1);
    assert.equal(sample('cushion', 2.57), null);
});

function fixture() {
    const P = {}, values = [], writes = [];
    function param(k, min = -1, max = 1, def = 0, value = def) {
        P[k] = { id: 'model_' + k, i: values.length, min, max, def };
        values.push(value);
    }
    for (const ax of ['X', 'Y', 'Z']) param('angle' + ax, -30, 30);
    for (const eye of ['L', 'R']) {
        param('eye' + eye + 'Open', 0, 1.2, 1);
        param('eye' + eye + 'Smile', 0, 1);
        param('brow' + eye + 'Y');
        param('brow' + eye + 'A');
    }
    param('eyeBallX'); param('eyeBallY');
    param('cheek', 0, 1);
    for (const key of ['mouthOpen', 'mouthForm', 'mouthUp', 'mouthDown', 'bodyX']) param(key, 0, 1, 0, .4);
    param('s_star', 0, 1);
    const prof = { sym: { blush: { id: P.cheek.id, on: 1, fade: true } }, blockedIds: [] };
    const core = {
        getParameterCount: () => values.length,
        getParameterValueByIndex: i => values[i],
        setParameterValueByIndex(i, v) {
            assert.ok(Number.isFinite(v));
            writes.push(i);
            values[i] = v;
        }
    };
    const face = { enabled: true, P, prof, core, clock: 3, model: { internalModel: { motionManager: {} } } };
    return { face, P, values, writes, at: k => values[P[k].i] };
}

test('the three beats keep their timing, direction and release at variable frame rates', () => {
    const a = t => sample('a', t), b = t => sample('b', t), c = t => sample('c', t);
    assert.ok(a(.2).gy < 0 && a(.8).gaze === 1 && a(.8).headY > a(.2).headY);
    assert.ok(a(1.85).blink === 1 && a(2.2).smile > .8);
    assert.ok(b(.8).tilt > 12 && b(.8).gaze < .2 && b(1.3).gaze === 1);
    assert.ok(c(.6).tilt < -7 && c(1.2).tilt > 5);
    assert.ok(c(1.3).gaze === 1 && c(2.4).gaze === 0 && c(2.84).gaze > .8);
    assert.ok(c(1.9).flush > a(1.9).flush);
    for (const [variant, duration] of [['a', 3.33], ['b', 3.2], ['c', 3.28]]) {
        for (const t of [-1, 0, NaN, Infinity, duration, 6]) assert.equal(sample(variant, t), null);
        assert.ok(sample(variant, duration - .01).look < .001);
        for (let t = .01; t < duration; t += .017) {
            const l = sample(variant, t, -1), r = sample(variant, t, 1);
            assert.equal(l.gx, -r.gx);
            assert.equal(l.tilt, -r.tilt);
            assert.equal(l.headX, -r.headX);
            for (const k of ['look', 'gaze', 'blink', 'soft', 'smile', 'flush']) {
                assert.ok(l[k] >= 0 && l[k] <= 1, k);
                assert.equal(l[k], r[k]);
            }
        }
    }
});

test('shy chat glances away, closes the eyes, smiles, peeks and settles at the original framing', () => {
    const at = t => sample('c', t, 1, true);
    const contact = at(1.2), down = at(1.58), closed = at(1.83), peeking = at(2.21), returned = at(2.44);
    assert.equal(contact.gaze, 1);
    assert.ok(down.gaze < .05 && down.gy < -.50 && down.corner < -.3);
    assert.ok(closed.blink === 1 && closed.headY < down.headY - 5);
    assert.ok(closed.ears < -.25 && peeking.ears > closed.ears);
    assert.ok(peeking.headY < returned.headY && peeking.blink < .1 && peeking.gy > .3);
    assert.ok(returned.gaze > .85 && returned.smile > .9 && returned.corner > .7);
    assert.ok(closed.flush > contact.flush && returned.flush > .9 && at(3.1).flush < .1);
    for (const variant of ['a','b','c']) {
        for (let frame = 0; frame < 220; frame++) {
            const t = frame / 60;
            const left = sample(variant, t, -1, true), right = sample(variant, t, 1, true);
            if (!left) { assert.equal(right, null); continue; }
            for (const key of ['soft','blink','look','flush','smile','gaze']) {
                assert.ok(left[key] >= 0 && left[key] <= 1, variant + '/' + key + '/' + t);
            }
            for (const key of ['gx','headX','tilt','earSide']) assert.equal(left[key], -right[key]);
        }
    }
});

test('the chat deliveries have different silhouettes and an authored blink protects the return glance', () => {
    const at = (m, t) => sample('c', t, 1, true, m);
    assert.ok(at('curious', .36).blink > .99 && at('curious', 1.8).blink < .3);
    assert.ok(at('soft', 1.7).tilt > 15 && at('soft', 1.7).earSide > .25);
    assert.ok(at('bashful', 1.8).blink > .99 && at('bashful', 2.49).gaze > .85);
    const {face} = fixture();
    face.blink = { last: -8, next: face.clock + .09, double: true };
    apply(face, { variant: 'c', chat: true, manner: 'bashful', elapsed: 1.82 });
    assert.equal(face.blink.last, face.clock);
    assert.equal(face.blink.double, false);
    assert.ok(face.blink.next >= face.clock + .8);
});

test('signed mouth curvature follows the smile while independent lip sync and mapped ear motion stay protected', () => {
    const combo = (voiced, protect) => {
        const s = fixture(), { face, P, values } = s;
        Object.assign(P.mouthForm, { min: -1, max: 1 });
        values[P.mouthForm.i] = 0;
        delete P.mouthUp; delete P.mouthDown;
        const i = values.push(0) - 1;
        P['ear:fold'] = { id: 'fold', min: -1, max: 1, def: 0, i };
        face.prof.ears = [{ id: 'fold', up: -1, side: 'L' }];
        if (protect) face.model.internalModel.motionManager.lipSyncIds = [P.mouthForm.id, 'fold'];
        apply(face, { variant: 'c', elapsed: 1.84, chat: true, voiced });
        assert.equal(s.at('mouthOpen'), .4);
        const ear = values[i];
        apply(face, { variant: 'c', elapsed: 2.35, chat: true, voiced });
        return { corner: s.at('mouthForm'), ear };
    };
    const quiet = combo(false, false), voiced = combo(true, false);
    assert.ok(quiet.corner > .65 && voiced.corner > .25 && voiced.corner < quiet.corner);
    assert.ok(quiet.ear > .3);
    assert.deepEqual(combo(true, true), { corner: 0, ear: 0 });
});

test('mixes one frame in profile space, preserving blinks and live speech even with aliased IDs', () => {
    const cue = { variant: 'b', elapsed: 1.42 };
    const full = fixture(), half = fixture();
    for (const { face, P, values } of [full, half]) {
        // Closed left eye. Right eye opens in the opposite direction.
        values[P.eyeLOpen.i] = 0;
        Object.assign(P.eyeROpen, { min: 0, def: 0, max: 1 });
        values[P.eyeROpen.i] = 0;
        values[P.eyeBallX.i] = .9;
        P.eyeRSmile = P.eyeLSmile;
        P.browLA = P.mouthOpen;
        P.browRA = P.mouthForm;
        P.browLY = P.mouthUp;
        P.browRY = P.mouthDown;
    }
    const before = [...full.values];
    assert.ok(apply(full.face, cue));
    assert.ok(apply(half.face, { ...cue, weight: .5 }));
    assert.equal(full.at('eyeLOpen'), 0);
    assert.ok(full.at('eyeROpen') > 0 && full.at('eyeROpen') < .12);
    assert.ok(full.at('eyeLSmile') > .2 && full.at('cheek') > .2);
    assert.ok(full.at('angleZ') > 7 && full.at('eyeBallX') < 0 && full.at('eyeBallY') > 0);
    assert.equal(new Set(full.writes).size, full.writes.length);
    for (const key of ['mouthOpen', 'mouthForm', 'mouthUp', 'mouthDown', 'bodyX', 's_star']) {
        assert.ok(!full.writes.includes(full.P[key].i));
    }
    for (const key of ['cheek', 'angleX', 'angleY', 'angleZ', 'eyeLSmile', 'eyeROpen']) {
        assert.ok(Math.abs(half.at(key) - (before[full.P[key].i] + full.at(key)) / 2) < 1e-6);
    }
});

test('unsupported or protected channels do not become switches, mouth tracks or fake Cubism parameters', () => {
    const { face, P, writes } = fixture();
    const cue = { variant: 'c', elapsed: 1.63 };
    face.prof.sym.blush.fade = false;
    face.prof.blockedIds.push(P.eyeLSmile.id);
    face.model.internalModel.motionManager.lipSyncIds = [P.eyeRSmile.id];
    P.eyeBallY.i = 999;
    delete P.browRY;
    assert.ok(apply(face, cue));
    for (const k of ['cheek', 'eyeLSmile', 'eyeRSmile', 'eyeBallY']) assert.ok(!writes.includes(P[k].i));
    const reverse = fixture();
    Object.assign(reverse.P.cheek, { min: -1, max: 0 });
    reverse.face.prof.sym.blush.on = -.7;
    apply(reverse.face, cue);
    assert.ok(reverse.at('cheek') < -.3);
    reverse.values[reverse.P.cheek.i] = -.95;
    apply(reverse.face, cue);
    assert.equal(reverse.at('cheek'), -.95, 'already stronger, authored blush wins');
});

test('outside a cue or during another expression the layer is inert', () => {
    const { face, writes, values } = fixture();
    const cue = { variant: 'a', elapsed: 1.4 };
    for (const request of [null, {}, { ...cue, variant: 'invalid' }, { ...cue, weight: 0 },
        { ...cue, weight: NaN }, { ...cue, elapsed: 4 }]) assert.equal(apply(face, request), false);
    for (const override of [{ enabled: false }, { model: { destroyed: true } }, { _test: { until: 5 } },
        { bigOn: { at: 2 } }, { _symOut: { star: .8 } }]) {
        assert.equal(apply({ ...face, ...override }, cue), false);
    }
    values[face.P.s_star.i] = 1;
    assert.equal(apply(face, cue), false, 'preserve a manually selected expression outside #5286');
    assert.deepEqual(writes, []);
});

test('real #5286 and Cubism frame restores immediately after a render, interruption and hand-off', async () => {
    const f = await createFaceFixture();
    try {
        f.setRandom(() => .5);
        const face = f.B.face, ids = ['angleX', 'angleY', 'angleZ', 'eyeLOpen', 'eyeROpen', 'eyeBallX', 'eyeBallY'];
        const read = () => ids.map(k => f.core.getParameterValueByIndex(face.P[k].i));
        let saved, before, drawn, changed, cue;
        const save = f.core.saveParameters;
        f.core.saveParameters = function () {
            save.call(this);
            saved = read();
        };
        f.model.internalModel.on('beforeModelUpdate', () => {
            before = read(); changed = apply(face, cue); drawn = read();
        });
        for (let frame = 0; frame < 45; frame++) {
            cue = { variant: 'b', elapsed: (frame + 1) / 30 };
            await f.frame();
            assert.deepEqual(read(), saved);
        }
        assert.ok(changed);
        assert.ok(Math.abs(drawn[2] - before[2]) > 1);
        cue = null;
        await f.frame();
        assert.equal(changed, false);
        assert.deepEqual(drawn, before);
        cue = { variant: 'a', elapsed: 1.85 };
        await f.frame();
        assert.ok(changed);
        assert.equal(drawn[3], 0);
        assert.deepEqual(read(), saved);
        f.bridge._yieldToUser();
        await f.frame();
        assert.equal(face.enabled, false);
        assert.equal(changed, false);
        assert.deepEqual(drawn, before);
    } finally {
        f.release();
    }
});
