'use strict';

const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const file = path.resolve(__dirname, '../../static/live2d/face/neko-face-adapter.js');
const adapter = new vm.Script(fs.readFileSync(file, 'utf8'), { filename: file });

// Simulate the renderer and the host independently. A stopped PIXI ticker
// cannot prevent an unrelated renderer from observing temporary coordinates.
function stage() {
    const point = (x, y) => ({ x, y, set(a, b = a) { this.x = a; this.y = b; } });
    const vals = [.67, -.12, .37], defaults = [1, 0, 0];
    const ids = ['ParamEyeLOpen', 'ParamBrowLY', 'ParamMouthOpenY'];
    const core = {
        _model: { parameters: { ids, count: ids.length } },
        getParameterValueByIndex: i => vals[i],
        getParameterDefaultValue: i => defaults[i],
        getParameterMinimumValue: () => -1,
        getParameterMaximumValue: () => 1,
        setParameterValueByIndex(i, value) { vals[i] = value; },
        update() { throw Error('The host wrapper must not run during a measurement'); }
    };
    const model = {
        parent: {}, x: 821, y: 762, scale: point(.23, .27), anchor: point(.45, .86),
        visible: false, mask: { id: 1 }, alpha: .65,
        internalModel: { coreModel: core, width: 1100, height: 1950, settings: { json: { FileReferences: {} } } },
        updateTransform() { this.world = [this.x, this.y, this.scale.x, this.scale.y]; }
    };
    model.updateTransform();
    const timers = [], outputs = [], textures = [], updates = [], resumes = [], writes = [];
    const ticker = { started: true, start() { this.started = true; }, stop() { this.started = false; } };
    const snapshot = () => [model.x, model.y, model.scale.x, model.scale.y, model.anchor.x, model.anchor.y,
        model.visible, model.mask, model.alpha, ...vals, ...model.world, ticker.started];
    const renderer = {
        render(target, {renderTexture, clear}) {
            assert.equal(target, model);
            assert.equal(clear, true);
            assert.equal(ticker.started, false);
            model.updateTransform();
            outputs.push({state: snapshot(), width: renderTexture.width, height: renderTexture.height});
            if (this.failAt === outputs.length) throw Error('render interrupted');
        },
        extract: {
            // Closing an eye or moving a brow must visibly alter the measured image.
            pixels: () => Uint8Array.of(0,0,0,255,255*vals[0],255*vals[1],255*vals[2],255),
            canvas: () => ({})
        }
    };
    const app = {renderer,ticker};
    const scope = {
        PIXI: {RenderTexture: {create({width,height}) {
            const rt = {width,height,freed:0,destroy() { ++this.freed; }};
            textures.push(rt);
            return rt;
        }}},
        live2dManager: {currentModel:model,pixi_app:app},
        setTimeout(resolve, ms) { timers.push({resolve,ms,state:snapshot()}); },
        document: {createElement: () => ({
            getContext: () => ({fillRect(){}, drawImage(){}}), toDataURL: () => 'data:image/jpeg;base64,AA'
        })},
        localStorage: {getItem: () => null, setItem: (k,v) => writes.push([k,v])}
    };
    adapter.runInNewContext(scope);
    const opts = {
        fresh:true, vision:false, pauseTicker:true,
        pause() { ticker.stop(); },
        resume() { ticker.start(); resumes.push(snapshot()); },
        rawUpdate() { assert.equal(this, core); updates.push(vals.slice()); }
    };
    const api = scope.NekoAdapter;
    const profile = () => api.profile(app, model, 'test.model3.json', opts);
    async function waiting() {
        await new Promise(setImmediate);
        assert.deepEqual(timers.map(t=>t.ms),[60]);
        return timers[0];
    }
    const move = () => {
        model.x = 607; model.y = 308;
        model.scale.set(.54, .48); model.anchor.set(.21,.75);
        model.mask = { id: 2 }; model.visible = true;
        vals.splice(0,3,.4,.1,.6);
        model.updateTransform();
        return snapshot();
    };
    return { app, api, scope, model, core, opts, renderer, timers, textures, outputs, writes,
        updates, resumes, snapshot, profile, waiting, move };
}

test('the full profile restores the live avatar before waiting and keeps host changes made during upload', async () => {
    const s = stage(), initial = s.snapshot();
    const result = s.profile();
    const wait = await s.waiting();
    assert.deepEqual(wait.state, initial);
    assert.deepEqual(s.snapshot(), initial);
    assert.equal(s.outputs.length,4);
    assert.deepEqual(s.resumes,[initial]);
    const latest = s.move();
    wait.resolve();
    const profile = await result;
    assert.deepEqual(s.timers.map(t=>t.ms),[60]);
    assert.deepEqual(s.snapshot(),latest);
    assert.equal(s.model.mask,latest[7]);
    assert.deepEqual(s.resumes,[initial,latest]);
    assert.deepEqual(s.updates.at(-1),[.4,.1,.6]);
    assert.equal(profile.cal.area,2);
    assert.equal(profile.cal.browVsEye,1);
    assert(s.outputs.length>8);
    assert(s.outputs.every(o=>o.width===256 && o.height===410 && o.state[0]===128 &&
        o.state[1]===0 && o.state[6] && o.state[7]===null));
    assert.deepEqual(s.textures.map(rt=>rt.freed),[1]);
    assert.equal(s.writes.length,1);
});

test('direct calibration returns the pose synchronously and respects a host that stops its ticker', async () => {
    const s = stage(), initial = s.snapshot();
    const prof = s.api.analyzeStatic({params:[], physics:[], expressions:[], motions:[]});
    const pending = s.api.calibrate(s.app, s.model, prof, {pauseTicker:true, rawUpdate:s.opts.rawUpdate});
    assert.deepEqual(s.snapshot(), initial);
    const timer = await s.waiting();
    s.app.ticker.stop();
    const latest = s.move();
    timer.resolve();
    assert.equal(await pending, prof);
    assert.deepEqual(s.snapshot(), latest);
    assert.equal(s.textures[0].freed, 1);
});

test('a model replacement or release during warm-up cancels the second pass and stale cache write', async () => {
    for (const replace of [
        s => { s.scope.live2dManager.currentModel = {}; },
        s => { s.model.destroyed = true; },
        s => { s.model.internalModel = {coreModel:{}}; },
        s => { s.core._model = null; }
    ]) {
        const s = stage(), pending = s.profile();
        const timer = await s.waiting();
        const latest = s.move();
        replace(s);
        timer.resolve();
        await assert.rejects(pending,/model changed/);
        assert.deepEqual(s.snapshot(),latest);
        assert.equal(s.outputs.length,4);
        assert.equal(s.resumes.length,1);
        assert.deepEqual(s.textures.map(rt=>rt.freed),[1]);
        assert.equal(s.writes.length,0);
    }
});

test('switching while the source loads never starts a stale render', async () => {
    const s=stage();
    s.model.internalModel.settings.json.FileReferences.DisplayInfo='meta.json';
    let answer;
    s.scope.fetch=()=>new Promise(resolve=>{ answer=resolve; });
    const result=s.profile(), latest=s.move();
    s.scope.live2dManager.currentModel=null;
    answer({ok:true,json:async()=>({})});
    await assert.rejects(result,/model changed/);
    assert.deepEqual(s.snapshot(),latest);
    assert.equal(s.textures.length,0);
    assert.equal(s.writes.length,0);
});

test('a render error releases the texture and restores the current pose in either pass', async () => {
    for (const failAt of [1,6]) {
        const s=stage();
        let expected=s.snapshot();
        s.renderer.failAt=failAt;
        const pending=s.profile();
        if (failAt>4) {
            const timer=await s.waiting();
            expected=s.move();
            timer.resolve();
        }
        await assert.rejects(pending,/render interrupted/);
        assert.deepEqual(s.snapshot(),expected);
        assert.deepEqual(s.textures.map(rt=>rt.freed),[1]);
        assert.equal(s.writes.length,0);
    }
});

test('expression capture restores both textures before a network wait, including a failed first render', async () => {
    for (const failAt of [1,3,0]) {
        const s=stage(), initial=s.snapshot();
        s.renderer.failAt=failAt;
        let answer;
        s.scope.fetch=()=>new Promise(resolve=>{ answer=resolve; });
        const prof={ids:{},report:[],exps:[{name:'e',params:[['ParamBrowLY',1,'Add']]}]};
        const pending=s.api.labelExpsByVision(s.app,s.model,prof,s.opts);
        assert.deepEqual(s.snapshot(),initial);
        if (failAt) await assert.rejects(pending,/render interrupted/);
        else {
            await new Promise(setImmediate);
            assert.deepEqual(s.snapshot(),initial);
            const latest=s.move();
            answer({ok:true,json:async()=>({ok:true,text:'{"E1":{"emotion":"shy"}}'})});
            assert.equal(await pending,1);
            assert.deepEqual(s.snapshot(),latest);
        }
        assert.deepEqual(s.textures.map(rt=>rt.freed),failAt===1?[1]:[1,1]);
    }
});
