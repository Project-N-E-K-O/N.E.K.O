'use strict';
const test = require('node:test');
const assert = require('node:assert/strict');
const vm = require('node:vm');
const fs = require('node:fs');
const {EventEmitter} = require('node:events');
const {read, loadRuntime} = require('./fixtures/live2d_runtime_fixture.cjs');
const {createFaceFixture} = require('./fixtures/live2d_face_fixture.cjs');

const line = {
    text: '在这儿。', duration: 2, mood: 'happy', cues: [[0, '在这儿。']],
    fps: 60, frames: Array.from({length: 120}, (_, i) => [i < 60 ? .095 : 0, i < 60 ? 230 : 0])
};
const clip = { key: '1-101', line, src: '/static/tutorial/test.mp3', pose: 'ask' };

async function fixture(t, {blocked = false} = {}) {
    const f = await createFaceFixture();
    const {ctx} = f;
    const callbacks = new Set(), subscribers = new Set(), tracks = [], poses = [];
    const controller = new AbortController();
    let gain = .52;
    Object.assign(ctx, { isInTutorial: true, URL, DOMException, appState: {},
        location: new URL('http://localhost/'),
        appVolume: {voice: { gain: () => gain, isSilent: () => !gain,
            subscribe(fn) { subscribers.add(fn); return () => subscribers.delete(fn); } }},
        Audio: class {
            currentTime = 0;
            constructor() { tracks.push(this); }
            play() { return blocked ? Promise.reject(new DOMException('blocked', 'NotAllowedError')) : Promise.resolve(); }
            pause() { this.paused = true; }
            removeAttribute(name) { delete this[name]; }
            load() {}
        }
    });
    await f.frame();
    ctx.nekoFramePacing.requestPacedFrame = fn => {
        callbacks.add(fn);
        return () => callbacks.delete(fn);
    };
    vm.runInContext(read('static/live2d/face/neko-presence.js'), ctx);
    vm.runInContext(read('static/tutorial/yui15/performance.js'), ctx);
    const render = ctx.NekoPresence.apply;
    ctx.NekoPresence.apply = (face, cue) => {
        poses.push({face, ...cue});
        return render(face, cue);
    };
    const player = ctx.Yui15Performance.create({signal: controller.signal, lang: 'zh-CN'});
    t.after(() => { player.dispose(); f.release(); });
    async function advance(ms, seconds) {
        if (seconds != null) tracks.at(-1).currentTime = seconds;
        ctx.clock += ms;
        for (const cb of [...callbacks]) if (callbacks.delete(cb)) cb(ctx.clock);
        f.modelFrame();
        await f.tick();
    }
    return { ...f, player, tracks, poses, advance, controller, subscribers, callbacks,
        volume(v) { gain = v; for (const notify of subscribers) notify(); } };
}

test('the media playhead controls subtitles, #5286 and real Cubism mouth channels', async t => {
    const f = await fixture(t), times = [];
    const {player, tracks, ctx, coordinator, poses, m, model} = f;
    const host = ctx.NekoFaceBridge.face;
    const state = [host.state, host.hostLabel, model.x, model.y, model.rotation, model.scale?.x];
    const done = player.play({...clip, onTime: seconds => times.push(seconds)});
    const audio = tracks[0];
    assert.equal(audio.volume, .52);
    assert.deepEqual(times, [0]);
    assert.equal(coordinator.getActiveSession({avatarId:'main-live2d'}).owner, 'yui15');
    assert.equal(m.hasActiveLipSync(), true);
    await f.advance(45, .38);
    assert.equal(times.at(-1), .38);
    assert.ok(m.mouthValue > .7);
    assert.ok(f.value('ParamMouthOpenY') > .7);
    assert.ok(poses.length);
    assert.notEqual(poses[0].face, host);
    assert.equal(poses[0].face.getTime(), .38);
    assert.equal(poses[0].face.audio.nEnv, 1);
    assert.equal(poses[0].face.plan.s.text, line.text);
    await f.advance(20, 1.3);
    assert.equal(times.at(-1), 1.3);
    assert.ok(m.mouthValue < .01);
    audio.onended();
    await done;
    assert.equal(times.at(-1), 2);
    assert.equal(m.hasActiveLipSync(), false);
    assert.equal(m.mouthValue, 0);
    assert.equal(audio.paused, true);
    assert.equal(coordinator.getActiveSession({avatarId:'main-live2d'}), null);
    assert.deepEqual([host.state, host.hostLabel, model.x, model.y, model.rotation, model.scale?.x], state);
    assert.equal(f.callbacks.size, 0);
    assert.equal(f.subscribers.size, 0);
    const count = poses.length;
    f.modelFrame();
    assert.equal(poses.length, count);
});

test('disableTts applies to recorded lessons and live setting changes without losing the cue clock', async t => {
    const f = await fixture(t);
    let disabled = true, listener;
    f.ctx.NekoSettingsStore = {
        get: key => key === 'disableTts' && disabled,
        subscribe(fn) { listener = fn; return () => { listener = null; }; }
    };
    const times = [];
    const done = f.player.play({...clip, onTime: time => times.push(time)});
    const track = f.tracks[0];
    assert.equal(track.muted, true);
    await f.advance(100, .3);
    assert.equal(times.at(-1), .3);
    disabled = false;
    listener({key:'disableTts'});
    assert.equal(track.muted, false);
    disabled = true;
    listener({key:'disableTts'});
    f.player.setMuted(false);
    assert.equal(track.muted, true);
    track.onended();
    await done;
    assert.equal(listener, null);
    assert.equal(f.subscribers.size, 0);
});

test('muting is local, follows the volume channel and keeps the original performance clock', async t => {
    const f = await fixture(t);
    const done = f.player.play(clip);
    const track = f.tracks[0];
    f.player.setMuted(true);
    assert.equal(track.muted, true);
    await f.advance(100, .3);
    assert.ok(f.m.mouthValue > .5);
    f.volume(0);
    f.player.setMuted(false);
    assert.equal(track.muted, true);
    f.volume(.71);
    assert.equal(track.volume, .71);
    assert.equal(track.muted, false);
    await f.advance(1700, 2);
    assert.equal(f.m.hasActiveLipSync(), true, 'nominal subtitle duration cannot cut off the MP3 tail');
    track.onended();
    await done;
    assert.equal(f.subscribers.size, 0);
});

test('autoplay denial keeps captions and mouth timing, and never replays a late clip', async t => {
    const f = await fixture(t, {blocked: true});
    const times = [];
    const done = f.player.play({...clip, onTime: t => times.push(t)});
    await f.tick();
    assert.equal(f.tracks[0].paused, true);
    await f.advance(420);
    assert.ok(Math.abs(times.at(-1) - .42) < .001);
    assert.ok(f.m.mouthValue > .4);
    await f.advance(1590);
    await done;
    assert.equal(times.at(-1), 2);
    assert.equal(f.callbacks.size, 0);
});

test('no actor and a non-local source degrade to captions until the end of the line', async t => {
    const f = await fixture(t);
    f.ctx.NekoFaceBridge.detach();
    const times = [];
    const done = f.player.play({...clip, src: 'https://other.invalid/audio.mp3', onTime: t => times.push(t)});
    await f.advance(850);
    assert.equal(f.tracks.length, 0);
    assert.equal(f.m.hasActiveLipSync(), false);
    assert.ok(Math.abs(times.at(-1) - .85) < .001);
    await f.advance(1200);
    await done;
    assert.equal(times.at(-1), 2);
});

test('replacing, stopping and aborting a line retire their own callbacks and leases', async t => {
    const f = await fixture(t);
    const interrupted = promise => assert.rejects(promise, {name: 'AbortError'});
    const first = interrupted(f.player.play(clip));
    const late = f.tracks[0].onended;
    const second = interrupted(f.player.play(clip));
    await first;
    late();
    await f.advance(60, .45);
    assert.ok(f.m.mouthValue > .5);
    f.player.stop();
    await second;
    const last = interrupted(f.player.play(clip));
    f.controller.abort();
    await last;
    await interrupted(f.player.play(clip));
    f.player.dispose();
    assert.ok(f.tracks.every(track => track.paused));
    assert.equal(f.m.hasActiveLipSync(), false);
    assert.equal(f.coordinator.getActiveSession({avatarId: 'main-live2d'}), null);
    assert.equal(f.callbacks.size, 0);
    assert.equal(f.subscribers.size, 0);
});

test('an existing action is never cancelled and a subsequent live speech owner keeps its mouth', async t => {
    const f = await fixture(t);
    const force = f.coordinator.acquire({avatarId: 'main-live2d', owner: 'tap', capabilities: ['motion'], priority: 1});
    const earlier = f.player.play(clip);
    await f.advance(100, .2);
    assert.equal(force.cancelled, false);
    assert.equal(f.m.hasActiveLipSync(), false);
    f.tracks[0].onended();
    await earlier;
    f.coordinator.release(force.id);
    const done = f.player.play(clip);
    await f.advance(100, .42);
    assert.ok(f.m.mouthValue > .5);
    const live = {};
    f.m.beginLipSync(live);
    f.m.setMouth(.34, live);
    f.ctx.appState.isPlaying = true;
    await f.advance(100);
    assert.equal(f.tracks.at(-1).paused, true);
    assert.equal(f.m.mouthValue, .34);
    assert.equal(f.coordinator.getActiveSession({avatarId: 'main-live2d'}), null);
    await f.advance(2000);
    await done;
    assert.equal(f.m.endLipSync(live), true);
});

test('an interruption during an onTime callback cannot schedule a stale frame', async t => {
    const f = await fixture(t);
    const done = f.player.play({...clip, onTime: s => { if (s > 0) f.player.dispose(); }});
    const rejected = assert.rejects(done, {name: 'AbortError'});
    await f.advance(90, .21);
    await rejected;
    assert.equal(f.callbacks.size, 0);
    assert.equal(f.m.hasActiveLipSync(), false);
});

test('day 13 acting follows translated syllables and the countdown, even without audio', async t => {
    const f = await fixture(t);
    async function act(key, times, cues) {
        const promise = f.player.play({key, line: {...line, duration: 8, cues}});
        let before = 0;
        const beats = [];
        for (const time of times) {
            await f.advance((time - before) * 1000);
            beats.push(f.poses.at(-1).beat);
            before = time;
        }
        await f.advance((8 - before) * 1000 + 1);
        await promise;
        return beats;
    }
    const [early, blush] = await act('2-1301', [.5, 6], [[0,'A'],[2,'B'],[5.6,'C']]);
    assert.ok(early.flush < .01 && blush.flush >= .8);
    const [side, contact, close] = await act('2-1302', [.7, 3, 6.1], [[0,'A'],[4,'B']]);
    assert.ok(side.gaze < .1 && contact.gaze > .9 && close.flush > .45);
    const [three, two, one, jump, wink] = await act('2-1303', [2, 3.4, 4.7, 6.1, 7.62],
        [[0,'A'],[2,'B'],[3.4,'C'],[4.7,'D'],[6,'E']]);
    assert.ok([three,two,one].every(beat => beat.headY < -6));
    assert.ok(jump.headY > 6 && wink.wink > .85);
});

test('the skip confirmation freezes the subtitle clock, mouth and stage, then resumes once', async t => {
    const f = await fixture(t), stamps = [];
    const done = f.player.play({...clip, onTime: t => stamps.push(t)});
    await f.advance(400, .4);
    f.player.pause();
    f.player.pause();
    assert.equal(f.m.hasActiveLipSync(), false);
    assert.equal(f.coordinator.getActiveSession({avatarId: 'main-live2d'}), null);
    assert.equal(f.tracks[0].paused, true);
    await f.advance(6300);
    assert.deepEqual(stamps, [0, .4]);
    f.player.resume();
    f.player.resume();
    assert.equal(f.callbacks.size, 1);
    assert.equal(f.tracks.length, 1);
    await f.advance(200, .6);
    assert.equal(stamps.at(-1), .6);
    assert.equal(f.m.hasActiveLipSync(), true);
    assert.ok(f.m.mouthValue > .6);
    f.tracks[0].onended();
    await done;
    assert.deepEqual(stamps, [0, .4, .6, 2]);
});

test('paused silent captions resume at the original position and abort while paused', async t => {
    const f = await fixture(t, {blocked: true}), stamps = [];
    const done = f.player.play({...clip, onTime: t => stamps.push(t)});
    await f.tick();
    await f.advance(800);
    f.player.pause();
    await f.advance(5300);
    f.player.resume();
    await f.advance(200);
    assert.ok(Math.abs(stamps.at(-1) - 1) < .001);
    f.player.pause();
    f.controller.abort();
    await assert.rejects(done, {name: 'AbortError'});
    assert.equal(f.callbacks.size, 0);
    assert.equal(f.subscribers.size, 0);
});

test('the candy countdown closes both eyes on every phrase and uses no second camera', async t => {
    const f = await fixture(t);
    f.ctx.isInTutorial = false;
    f.ctx.NekoYui15 = {seatActive: false};
    const seat = {key:'0-1602', line};
    const missing = f.player.play(seat);
    assert.equal(f.m.hasActiveLipSync(), false);
    await f.advance(2001);
    await missing;
    f.ctx.NekoYui15.seatActive = true;
    const shut = f.player.play(seat);
    await f.advance(540);
    assert.equal(f.poses.at(-1).beat.blink, 1);
    assert.ok(f.m.hasActiveLipSync());
    await f.advance(1470);
    await shut;

    for (const second of [1.1, 2.4]) {
        const cues = [[0,'One, two'], [second,'Two and a half'], [3.1,'Three']];
        const counting = f.player.play({key:'0-1603', line:{...line, duration:4, cues}, src:clip.src});
        for (const s of [.13 * second, .59 * second, second + .18, 3.19]) {
            await f.advance(44, s);
            const {beat} = f.poses.at(-1);
            assert.equal(beat.blink, 1);
            assert.ok(beat.headY < -9 && beat.ears > .05);
            assert.equal(beat.camera, undefined);
        }
        f.tracks.at(-1).onended();
        await counting;
    }
    const ask = f.player.play({key:'0-1604', line});
    await f.advance(1610);
    assert.equal(f.poses.at(-1).beat.blink, 1);
    f.ctx.NekoYui15.seatActive = false;
    await f.advance(50);
    assert.equal(f.m.hasActiveLipSync(), false);
    await f.advance(500);
    await ask;
});

function waitForCandy(f) {
    const local = new Set(), remote = new Set();
    const {ctx} = f;
    ctx.isInTutorial = false;
    ctx.NekoYui15 = {seatActive:false};
    ctx.document.addEventListener = (type, fn) => { if (type === 'input') local.add(fn); };
    ctx.document.removeEventListener = (type, fn) => { if (type === 'input') local.delete(fn); };
    ctx.nekoCrossWindowBus = {subscribe(topic, fn) {
        assert.equal(topic, 'neko-face-typing');
        remote.add(fn);
        return () => remote.delete(fn);
    }};
    const owner = new AbortController();
    return {owner, local, remote, start:peek => ctx.Yui15Performance.holdCandy(owner.signal, peek)};
}

test('the quiet wait opens one real Cubism eye only once, with no speech lease or saved pose', async t => {
    const f = await fixture(t);
    const {owner, local, remote, start} = waitForCandy(f);
    const between = start(false);
    assert.equal(f.m.hasActiveLipSync(), false);
    assert.equal(local.size + remote.size, 0);
    await f.advance(40);
    assert.equal(f.poses.at(-1).beat.blink, 1);
    between();
    const stop = start(true);
    assert.equal(local.size, 1);
    assert.equal(remote.size, 1);
    const bus = [...remote][0];
    const eyes = [];
    f.model.internalModel.on('beforeModelUpdate', () =>
        eyes.push([f.value('ParamEyeLOpen'), f.value('ParamEyeROpen')]));
    bus({senderRole:'pet', payload:{seat:true}});
    bus({senderRole:'full-chat', payload:{composer:true}});
    await f.advance(520);
    assert.deepEqual(eyes.at(-1), [0,0]);
    bus({senderRole:'compact-chat', payload:{at:1200, seat:true}});
    await f.advance(340);
    assert.equal(local.size + remote.size, 0, 'no need to watch the remainder of the draft');
    bus({senderRole:'compact-chat', payload:{at:1520, seat:true}});
    await f.advance(160);
    const [left, right] = eyes.at(-1);
    assert.equal(left, 0);
    assert.ok(right > .24 && right < .48, right);
    await f.advance(410);
    assert.deepEqual(eyes.at(-1), [0,0]);
    assert.ok(f.poses.at(-1).beat.headY < -4);
    await f.advance(4140);
    assert.deepEqual(eyes.at(-1), [0,0], 'timed fallback cannot repeat a real edit');
    assert.equal(f.m.hasActiveLipSync(), false);
    assert.equal(f.tracks.length, 0);
    assert.equal(f.callbacks.size, 0);
    const painted = f.poses.length;
    owner.abort();
    stop();
    assert.equal(local.size + remote.size, 0);
    assert.equal(f.coordinator.getActiveSession({avatarId:'main-live2d'}), null);
    f.modelFrame();
    assert.equal(f.poses.length, painted);
    assert.ok(eyes.at(-1).every(n => n > .85), 'loadParameters restores the ordinary eyes');
});

const yuiMoc = require('node:path').resolve(__dirname, '../../static/yui-lolita/yui-lolita.moc3');
test('the rendered Yui iris masks close, peek and reopen after the host automatic blink pass', {
    skip: !fs.existsSync(yuiMoc) && 'Optional Yui model is not installed'
}, async t => {
    const {context:ctx, sdk} = await loadRuntime();
    for (const script of ['live2d/live2d-emotion.js', 'avatar/avatar-performance-stage.js',
        'live2d/face/neko-face.js', 'live2d/face/neko-presence.js', 'tutorial/yui15/performance.js']) {
        vm.runInContext(read('static/' + script), ctx);
    }
    const bytes = fs.readFileSync(yuiMoc), api = ctx.Live2DCubismCore;
    const moc = api.Moc.fromArrayBuffer(bytes.buffer.slice(bytes.byteOffset, bytes.byteOffset + bytes.length));
    const raw = api.Model.fromMoc(moc), core = new sdk.Model(raw);
    t.after(() => { core.release(); moc._release(); });
    const settings = require('../../static/yui-lolita/yui-lolita.model3.json');
    const model = new EventEmitter();
    const im = model.internalModel = Object.assign(new EventEmitter(), {
        coreModel:core, settings:{json:settings, moc:settings.FileReferences.Moc}
    });
    const manager = ctx.live2dManager = new ctx.Live2DManager();
    Object.assign(manager, {currentModel:model, initialParameters:{}, modelName:'yui-lolita'});
    manager.recordInitialParameters();
    manager._validateEyeBlinkGroup(settings, model);
    manager.installMouthOverride();
    assert.equal(manager._autoEyeBlinkEnabled, true);
    Object.assign(manager, {_eyeBlinkState:0, _eyeBlinkTimer:0, _eyeBlinkNextTime:30});
    ctx.NekoFaceBridge = {face:{model, opts:{}}};
    ctx.NekoYui15 = {seatActive:true};
    ctx.nekoFramePacing = {requestPacedFrame(fn) { ctx.next = fn; return () => { ctx.next = null; }; }};
    const {owner, start, remote} = waitForCandy({ctx});

    // Look at the clipping geometry consumed by the renderer. Sampling
    // beforeModelUpdate alone misses a later automatic blink reopening both eyes.
    const d = raw.drawables;
    function maskArea(iris) {
        const [mask] = d.masks[d.ids.indexOf(iris)], v = d.vertexPositions[mask], ix = d.indices[mask];
        let area = 0;
        for (let j = 0; j < ix.length; j += 3) {
            const a = ix[j] * 2, b = ix[j + 1] * 2, c = ix[j + 2] * 2;
            area += Math.abs((v[b] - v[a]) * (v[c + 1] - v[a + 1]) -
                (v[c] - v[a]) * (v[b + 1] - v[a + 1]));
        }
        return area / 2;
    }
    function render(ms) {
        ctx.clock += ms;
        ctx.next?.();
        core.saveParameters();
        im.emit('beforeModelUpdate');
        core.update();
        core.loadParameters();
        return [maskArea('ArtMesh193'), maskArea('ArtMesh215')];
    }
    const open = render(1);
    assert.ok(open.every(area => area > 0));
    const closed = areas => assert.ok(areas.every((area, i) => area < .25 * open[i]));
    const player = ctx.Yui15Performance.create({signal:owner.signal});
    ctx.NekoYui15.seatActive = true;
    const done = player.play({key:'0-1603', line});
    closed(render(660));
    render(1400);
    await done;
    ctx.NekoYui15.seatActive = false;
    start(true);
    closed(render(240));
    [...remote][0]({senderRole:'compact-chat', payload:{seat:true}});
    const [left, right] = render(510);
    assert.ok(left < .25 * open[0] && right > .30 * open[1] && right < .62 * open[1]);
    closed(render(500));
    owner.abort();
    assert.equal(manager._suspendEyeBlinkOverride, false);
    assert.equal(manager._avatarPerformanceEyeBlinkOwner, null);
    assert.deepEqual(render(16), open);
});

test('web edits and a quiet fallback peek once and release on preemption, reduced motion or voice takeover', async t => {
    const f = await fixture(t);
    const {start, local, remote, owner} = waitForCandy(f);
    f.ctx.isNekoFaceSeatInput = event => event?.eligible === true;
    start(true);
    const onInput = [...local][0];
    onInput({eligible:false});
    await f.advance(510);
    assert.equal(f.poses.at(-1).beat.blink, 1);
    onInput({eligible:true});
    await f.advance(530);
    assert.ok(f.poses.at(-1).beat.blink < .7);
    assert.equal(f.m._suspendEyeBlinkOverride, true);
    const preview = f.coordinator.acquire({avatarId:'main-live2d', owner:'preview', priority:10, capabilities:['motion']});
    assert.equal(f.m._avatarPerformanceEyeBlinkOwner, null);
    assert.equal(f.m._suspendEyeBlinkOverride, false);
    assert.equal(local.size + remote.size, 0);
    assert.ok(!start(true));
    f.coordinator.release(preview.id);
    start(true);
    await f.advance(5000);
    assert.ok(f.poses.at(-1).beat.blink < .7);
    assert.equal(local.size + remote.size, 0, 'the fallback also retires both input listeners');
    f.ctx.appState.voiceChatActive = true;
    await f.advance(16);
    assert.equal(local.size + remote.size, 0);
    f.ctx.appState.voiceChatActive = false;
    f.ctx.matchMedia = () => ({matches:true});
    assert.ok(!start(true));
    assert.equal(local.size + remote.size, 0);
    owner.abort();
});

test('a wait restores a previous blink pause and leaves a newer owner alone', async t => {
    const f = await fixture(t);
    const {start, owner} = waitForCandy(f);
    f.m._suspendEyeBlinkOverride = true;
    const release = start(false);
    await f.advance(40);
    release();
    assert.equal(f.m._suspendEyeBlinkOverride, true);
    f.m._suspendEyeBlinkOverride = false;
    start(false);
    await f.advance(40);
    assert.equal(f.m._suspendEyeBlinkOverride, true);
    const newer = {model:f.model};
    f.m._avatarPerformanceEyeBlinkOwner = newer;
    owner.abort();
    assert.equal(f.m._avatarPerformanceEyeBlinkOwner, newer);
    assert.equal(f.m._suspendEyeBlinkOverride, true);
});

test('each candy hiding place gets its own expression on the localized phrase clock', async t => {
    const f = await fixture(t);
    f.ctx.isInTutorial = false;
    f.ctx.NekoYui15 = {seatActive:true};
    async function sample(id, times) {
        const cues = [[0,'Look'], [1.4,'Here']];
        if (id === 1606) cues.push([2.3, 'How?']);
        const done = f.player.play({key:'0-' + id, line:{...line, cues, duration:4}, src:clip.src});
        const beats = [];
        for (const at of times) {
            await f.advance(50, at);
            beats.push(f.poses.at(-1).beat);
        }
        f.tracks.at(-1).onended();
        await done;
        return beats;
    }
    const [offer] = await sample(1601, [.42]);
    assert.ok(offer.headX > 8 && offer.gx > .5);
    const [look, jump, blush] = await sample(1605, [1.01,1.56,2.7]);
    assert.ok(look.headY < -16 && look.gy < -.5);
    assert.ok(jump.headY > 15 && jump.brow > .5);
    assert.ok(blush.purse > .7 && blush.corner < 0 && blush.flush > .8);
    const [first, still, second, up, smile] = await sample(1606, [.22,.37,.52,1.5,2.9]);
    assert.ok(first.earSide < -.4 && second.earSide < -.4 && Math.abs(still.earSide) < .1);
    assert.ok(up.gy > .7 && up.gx < -.65 && up.gaze < .1);
    assert.ok(smile.smile > .8 && smile.gaze > .95);
});

test('preemption and reduced motion preserve the new owner and never start a queued gesture', async t => {
    const f = await fixture(t);
    f.ctx.matchMedia = () => ({matches: true});
    const done = f.player.play(clip);
    await f.advance(100, .32);
    assert.equal(f.poses.length, 0);
    assert.ok(!f.m._avatarPerformanceEyeBlinkOwner);
    assert.ok(!f.m._suspendEyeBlinkOverride);
    assert.ok(f.m.mouthValue > .5);
    const takeover = f.coordinator.acquire({avatarId: 'main-live2d', owner: 'preview', priority: 10, capabilities: ['motion']});
    assert.equal(f.m.hasActiveLipSync(), false);
    await f.advance(120, .44);
    assert.equal(f.m.hasActiveLipSync(), false);
    f.tracks[0].onended();
    await done;
    assert.equal(takeover.cancelled, false);
    f.coordinator.release(takeover.id);
});

test('a tutorial shot requires the exact live motion lease and still yields to input and layout', async t => {
    const f = await fixture(t);
    const {ctx, model, coordinator, m} = f, im = model.internalModel;
    vm.runInContext(read('static/live2d/live2d-presence-motion.js'), ctx);
    ctx.NekoYui15 = {active: true};
    ctx.innerWidth = 1600;
    ctx.innerHeight = 900;
    m._isModelReadyForInteraction = true;
    ctx.isNekoHomeTutorialInteractionLocked = () => true;
    const matrix = {a: 1, d: 1, b: 0, c: 0, tx: 0, ty: 0};
    const draw = function () { return this.drawingMatrix.a; };
    Object.assign(im, {drawingMatrix: {...matrix}, draw});
    m.pixi_app = {renderer: {screen: {width: 1600, height: 900},
        globalUniforms: {uniforms: {projectionMatrix: matrix}}}};
    m.getModelScreenBounds = () => ({left: 1118, top: 225, right: 1600, bottom: 900});
    m.getHeadScreenRectInfo = () => ({rect: {left: 1315, top: 285, right: 1404, bottom: 372}});
    m.getModelDrawableScreenRects = () => [{left: 1259, top: 242, right: 1462, bottom: 500}];
    const lesson = coordinator.acquire({owner:'yui15', avatarId:'main-live2d', capabilities:['motion'], priority:2});
    const camera = ticket => ctx.NekoLive2DPresenceMotion.create(m, {lesson: ticket});
    const shot = {near:1, side:-.3};
    assert.equal(camera().apply(shot), false, 'ordinary gestures remain blocked in a tutorial');
    assert.equal(camera({...lesson}).apply(shot), false, 'a copy of the receipt has no authority');
    for (const veto of ['_isDraggingModel', '_isSnapping', '_live2DPendingWheelSave', 'isLocked']) {
        m[veto] = true;
        assert.equal(camera(lesson).apply(shot), false, veto);
        m[veto] = false;
    }
    const active = camera(lesson);
    assert.equal(active.apply(shot), true);
    assert.ok(im.draw() > 1.5);
    assert.deepEqual(im.drawingMatrix, matrix);
    coordinator.release(lesson.id);
    assert.equal(im.draw(), 1);
    assert.equal(im.draw, draw);
    assert.equal(ctx.NekoLive2DPresenceMotion.inputPoint(model, {}, 1, 1), undefined);
    const done = f.player.play(clip);
    await f.advance(420, .83);
    assert.ok(im.draw() > 1.2);
    f.player.stop();
    await assert.rejects(done, {name:'AbortError'});
    assert.equal(im.draw, draw, 'skip restores the drawing hook immediately');
    assert.equal(ctx.NekoLive2DPresenceMotion.inputPoint(model, {}, 1, 1), undefined);
});

test('all eight dubs return from the warm close-up and jump before the recording ends', async t => {
    const f = await fixture(t);
    const shots = [];
    f.ctx.NekoYui15 = {active:true};
    f.ctx.NekoLive2DPresenceMotion = {create(manager, {lesson}) {
        assert.equal(lesson, f.coordinator.getActiveSession({avatarId:'main-live2d',capability:'motion'}));
        return { apply(value) { shots.push(value); }, reset() {}, destroy() {} };
    }};
    for (const lang of ['zh-CN','zh-TW','en','ja','ko','ru','pt','es']) {
        const bank = require('../../static/tutorial/yui15/dialogue/' + lang + '.json');
        for (const key of ['1-101','1-109','2-1302','2-1303']) {
            const line = bank[key], end = line.duration;
            const moment = key === '2-1302' ? line.cues[1][0] + .12 :
                key === '2-1303' ? line.cues[4][0] + (end - line.cues[4][0]) * .11 :
                end * .36;
            const done = f.player.play({key,line,src:clip.src,pose:'lean'});
            await f.advance(32,.001);
            assert.equal(shots.at(-1).near,0);
            await f.advance(32,moment);
            const peak = shots.at(-1);
            if (key === '2-1302') {
                assert.ok(peak.near > .95, lang);
                await f.advance(32,end - .31);
                const easing = shots.at(-1);
                assert.ok(easing.near > 0 && easing.near < .60, lang);
            } else if (key === '2-1303') assert.ok(peak.bob < -.95,lang);
            else assert.ok(peak.near > .3,lang);
            await f.advance(32,end - .035);
            const rest = shots.at(-1);
            assert.equal(rest.near,0,lang+' '+key);
            assert.ok(Math.abs(rest.bob) < .001);
            f.tracks.at(-1).onended();
            await done;
        }
    }
});

test('user-disabled camera effects stay off through the rest of the line', async t => {
    const f = await fixture(t);
    f.ctx.NekoYui15 = {active:true};
    let enabled = false, applied = 0;
    f.ctx.NekoSettingsStore = {get: key => key === 'live2dPresenceEnabled' ? enabled : undefined};
    f.ctx.NekoLive2DPresenceMotion = {create: () => ({ apply(){ applied++; }, reset() {}, destroy() {} })};
    const done = f.player.play(clip);
    await f.advance(100, .3);
    enabled = true;
    await f.advance(100, .6);
    assert.equal(applied, 0, 'turning effects on cannot teleport an in-progress pose');
    f.tracks[0].onended();
    await done;
});

async function startupFixture(t) {
    const f = await fixture(t), im = f.model.internalModel;
    const files = ['idle1.motion3.json', 'idle2.motion3.json', 'idle3.motion3.json', 'idle4.motion3.json'];
    im.settings.moc = 'yui-lolita.moc3';
    f.m.emotionMapping.motions = {Idle: files};
    f.native.definitions.Idle = files.map(File => ({File}));
    f.native.motionGroups.Idle = [];
    f.native._loadMotion = group => f.load(group === 'Idle' ? 'PreviewAll' : group);
    assert.equal(await f.m.playActionMotion('Idle', 1), true);
    assert.equal(f.native.state.currentPriority, 2);
    return f;
}

test('the first greeting can draw over bundled startup Idle without replacing the running action', async t => {
    const f = await startupFixture(t);
    const operation = f.m._activeActionMotionOperation;
    const done = f.player.play(clip);
    await f.advance(100, .41);
    assert.ok(f.m.mouthValue > .5);
    assert.equal(f.m._activeActionMotionOperation, operation);
    assert.equal(f.native.state.currentGroup, 'Idle');
    f.m._simpleMotionActive = true;
    await f.advance(110, .54);
    assert.equal(f.m.hasActiveLipSync(), false);
    f.tracks.at(-1).onended();
    await done;
    assert.equal(f.m._activeActionMotionOperation, operation);
});

test('a quick start joins the same greeting after calibration without replaying audio', async t => {
    const f = await startupFixture(t), face = f.B.face;
    f.B.face = null;
    const done = f.player.play(clip);
    await f.advance(60, .23);
    assert.equal(f.m.hasActiveLipSync(), false);
    f.B.face = face;
    await f.advance(140, .54);
    assert.ok(f.m.mouthValue > .5);
    assert.equal(f.poses.at(-1).face.getTime(), .54);
    assert.equal(f.tracks.length, 1);
    f.tracks[0].onended();
    await done;
    assert.equal(f.m.hasActiveLipSync(), false);
});

test('a customized, repeated or superseded Idle retains priority over greeting', async t => {
    const f = await startupFixture(t);
    for (const setup of [
        () => { f.m._userIdleAnimations = ['PreviewAll.motion3.json']; },
        () => { f.m._userIdleAnimations = []; f.m._actionMotionGeneration = 2; },
        () => { f.m._actionMotionGeneration = 1; f.m._actionMotionRequestPendingModel = f.model; },
        () => { f.m._actionMotionRequestPendingModel = null; f.m.emotionMapping.motions.Idle[2] = 'custom.motion3.json'; }
    ]) {
        setup();
        const done = f.player.play(clip);
        assert.equal(f.m.hasActiveLipSync(), false);
        f.tracks.at(-1).onended();
        await done;
    }
    assert.equal(f.native.state.currentGroup, 'Idle');
});

test('a chosen looping idle keeps its framing and the tutorial can still speak', async t => {
    const f = await fixture(t);
    await f.chooseIdle();
    let shots = 0;
    f.ctx.NekoLive2DPresenceMotion = {create: () => ({apply() { shots++; }, destroy() {}})};
    const done = f.player.play(clip);
    await f.advance(120, .5);
    assert.equal(shots, 0);
    assert.ok(f.m.mouthValue > .5);
    assert.equal(f.native.state.currentGroup, 'PreviewAll');
    f.tracks[0].onended();
    await done;
});
