'use strict';
const assert = require('node:assert/strict');
const { EventEmitter } = require('node:events');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const { apply, sample } = require('../../static/live2d/face/neko-presence.js');
const { loadRuntime } = require('./fixtures/live2d_runtime_fixture.cjs');

const cue = { variant: 'c', chat: true, elapsed: 2.18, weight: .8 };
const layers = {
    202: ['ArtMesh221', 46], 337: ['ArtMesh222', 46], 365: ['ArtMesh226', 46],
    154: ['ArtMesh168', 257], 157: ['ArtMesh171', 257],
    153: ['ArtMesh167', 189], 156: ['ArtMesh170', 189]
};

function fixture() {
    const base = Object.freeze({ R: .95, G: .87, B: .81, A: .8 });
    let reads = 0;
    const core = {
        getParameterCount: () => 137, getDrawableCount: () => 413,
        getDrawableId(i) { reads++; return layers[i]?.[0]; },
        getDrawableVertexCount: i => layers[i]?.[1],
        getMultiplyColor: () => base,
        getOverwriteFlagForModelMultiplyColors: () => false,
        getOverwriteFlagForDrawableMultiplyColors: () => false
    };
    const renderer = Object.create({
        getModel: () => core,
        drawModel(i) { return this.getModel().getMultiplyColor(i); }
    });
    const settings = { moc: 'yui-lolita.moc3' };
    const model = new EventEmitter();
    const im = model.internalModel = { coreModel: core, renderer, settings };
    const face = { core, model, enabled: true, P: {}, clock: 1 };
    return { core, model, im, renderer, settings, face, base, reads: () => reads };
}

test('Yui blush is a single draw, respects cue weight and reuses its verified mesh table', () => {
    const { face, model, base, core, renderer, reads } = fixture();
    const original = core.getMultiplyColor, draw = renderer.drawModel;
    const beat = sample(cue.variant, cue.elapsed, cue.side, cue.chat), amount = beat.flush * beat.look * cue.weight;
    assert.ok(amount > 0);
    apply(face, cue);
    const wrapper = renderer.drawModel;
    assert.notEqual(wrapper, draw);
    assert.equal(core.getMultiplyColor(202), base);
    const painted = renderer.drawModel(202);
    assert.equal(painted.R, base.R);
    assert.equal(painted.A, base.A);
    assert.ok(Math.abs(painted.G - base.G * (1 - .17 * amount)) < 1e-7);
    assert.ok(Math.abs(painted.B - base.B * (1 - .10 * amount)) < 1e-7);
    assert.equal(core.getMultiplyColor, original);
    assert.equal(renderer.drawModel, draw);
    assert.equal(Object.hasOwn(renderer, 'drawModel'), false);
    assert.equal(renderer.drawModel(202), base);
    assert.equal(model.listenerCount('destroy'), 0);
    for (const i of Object.keys(layers).map(Number)) {
        apply(face, cue);
        assert.equal(renderer.drawModel, wrapper);
        assert.ok(renderer.drawModel(i).G < base.G);
    }
    apply(face, cue);
    assert.equal(renderer.drawModel(200), base);
    assert.equal(reads(), 7);
});

test('namesakes with different meshes, other costumes, previews and reserved colors stay untouched', () => {
    for (const change of [
        f => { f.settings.moc = 'other-yui-lolita.moc3'; },
        f => { f.settings.moc = 'yui-origin.moc3'; },
        f => { f.core.getDrawableVertexCount = () => 46; },
        f => { f.core.getDrawableId = () => 'ArtMesh221'; },
        f => { f.face.bigOn = { at: 0 }; },
        f => { f.face._test = { until: 5 }; },
        f => { f.core.getOverwriteFlagForModelMultiplyColors = () => true; },
        f => { f.core.getOverwriteFlagForDrawableMultiplyColors = i => i === 202; }
    ]) {
        const f = fixture();
        change(f);
        apply(f.face, cue);
        assert.equal(f.renderer.drawModel(202), f.base);
        assert.equal(Object.hasOwn(f.renderer, 'drawModel'), false);
    }
});

test('a skipped, preempted, failed or destroyed draw restores the previous hooks', async () => {
    const { face, model, core, renderer, base } = fixture();
    const read = core.getMultiplyColor;
    apply(face, cue);
    await Promise.resolve();
    assert.equal(renderer.drawModel(202), base);
    assert.equal(model.listenerCount('destroy'), 0);
    apply(face, cue);
    face.enabled = false;
    assert.equal(renderer.drawModel(202), base);
    face.enabled = true;
    apply(face, cue);
    model.emit('destroy');
    assert.equal(renderer.drawModel(202), base);
    assert.equal(core.getMultiplyColor, read);
    const broken = fixture();
    const failure = broken.renderer.drawModel = () => { throw new Error('render failed'); };
    const original = broken.core.getMultiplyColor;
    apply(broken.face, cue);
    assert.throws(() => broken.renderer.drawModel(), /render failed/);
    assert.equal(broken.renderer.drawModel, failure);
    assert.equal(broken.core.getMultiplyColor, original);
    assert.equal(broken.model.listenerCount('destroy'), 0);
    apply(face, cue);
    const newer = renderer.drawModel = () => 'new owner';
    await Promise.resolve();
    assert.equal(renderer.drawModel, newer);
});

test('replacement renderer gets a fresh binding, old draw and offscreen renders use the original color', () => {
    const { face, im, renderer, base } = fixture();
    apply(face, cue);
    const fresh = im.renderer = Object.create(Object.getPrototypeOf(renderer));
    assert.equal(renderer.drawModel(202), base);
    apply(face, cue);
    assert.ok(fresh.drawModel(202).G < base.G);
    const previous = global.live2dManager;
    try {
        global.live2dManager = { currentModel: face.model, pixi_app: { renderer: { renderTexture: { current: {} } } } };
        apply(face, cue);
        assert.equal(fresh.drawModel(202), base);
        assert.equal(Object.hasOwn(fresh, 'drawModel'), false);
    } finally {
        if (previous === undefined) delete global.live2dManager;
        else global.live2dManager = previous;
    }
});

const mocPath = path.resolve(__dirname, '../../static/yui-lolita/yui-lolita.moc3');
test('bundled Cubism reads warmer Yui cheeks without touching the saved colors or flags', {
    skip: !fs.existsSync(mocPath) && 'Optional Yui model is not installed'
}, async () => {
    const runtime = await loadRuntime();
    const bytes = fs.readFileSync(mocPath);
    const api = runtime.context.Live2DCubismCore;
    const moc = api.Moc.fromArrayBuffer(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length));
    const core = new runtime.sdk.Model(api.Model.fromMoc(moc));
    try {
        const renderer = { getModel: () => core, drawModel: () => [202, 337, 365].map(read) };
        const model = new EventEmitter();
        model.internalModel = { coreModel: core, renderer, settings: { moc: path.basename(mocPath) } };
        const face = { core, model, P: {}, enabled: true };
        function read(i) {
            const { R, G, B, A } = core.getMultiplyColor(i);
            return [R, G, B, A, core.getOverwriteFlagForDrawableMultiplyColors(i)];
        }
        core.update();
        core.setMultiplyColorByRGBA(337, .9, .4, .25, .6);
        core.setOverwriteFlagForDrawableMultiplyColors(337, true);
        const before = renderer.drawModel();
        apply(face, cue);
        core.update();
        const during = renderer.drawModel();
        assert.ok(during[0][1] < before[0][1] && during[2][2] < before[2][2]);
        assert.deepEqual(during[1], before[1]);
        assert.deepEqual(during.map(c => c[4]), before.map(c => c[4]));
        assert.deepEqual(renderer.drawModel(), before);
        assert.equal(Object.hasOwn(core, 'getMultiplyColor'), false);
    } finally {
        core.release();
        moc._release();
    }
});
