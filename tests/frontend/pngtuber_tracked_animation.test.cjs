const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const source = fs.readFileSync(path.join(__dirname, '../../static/pngtuber-core.js'), 'utf8');

for(const completion of ['setup','load','load-show'])test(`initial idle ${completion} completion preserves a newer committed action clock and return policy`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const md=JSON.parse(JSON.stringify(m.layeredMetadata));md.runtime='layered_canvas';md.layers=[{image:'first.webp'}];md.canvas={width:720,height:960};md.emotion_mappings={happy:2};
 f.setFetch(async()=>({ok:true,json:async()=>md}));m.config={...m.config,adapter:'layered_canvas_v1',layered_metadata:'/meta.json',state_priority:'emotion'};
 m.canvasElement={style:{},getContext:()=>f.context};m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};
 m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.container={classList:{add(){},remove(){}},style:{}};
 for(const method of ['detachDragListeners','clearEmotion','preloadImages','attachSpeechListeners','attachDragListeners','syncLayeredSpeechSlot','syncGlobalConfig','setupFloatingButtons','setupHTMLLockIcon'])m[method]=()=>{};
 let finishInitial,calls=0;m.prepareReviewedEntry=()=>++calls===1?new Promise(r=>finishInitial=r):Promise.resolve([{image:{}}]);
 const loading=completion==='setup'?m.setupLayeredAdapter():m.load(m.config);await flushReviewed();f.images.at(-1).onload();await flushReviewed();
 f.advance(500);m.requestReviewedState(2,{force:true,emotion:'happy',returnToDefaultAfterMs:2500});await flushReviewed();
 const start=m.layeredAnimationStart,deadline=m._reviewedReturnDeadline;
 f.advance(1700);finishInitial([{image:{}}]);assert.equal(await loading,true);
 if(completion==='load-show'){f.advance(1800);m.show();}
 assert.equal(start,500);assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedReturnDeadline,deadline);
 f.advance(2999);assert.equal(m.layeredStateIndex,2);
 f.advance(3000);await flushReviewed();assert.notEqual(m.layeredStateIndex,2);
});

for(const completion of ['setup','load','load-show'])test(`new model ${completion} starts at its entry after preparation without inheriting the old clock`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const md=JSON.parse(JSON.stringify(m.layeredMetadata));md.runtime='layered_canvas';md.layers=[{image:'first.webp'}];md.canvas={width:720,height:960};
 f.setFetch(async()=>({ok:true,json:async()=>md}));m.config={...m.config,adapter:'layered_canvas_v1',layered_metadata:'/new-model/meta.json'};
 m.canvasElement={style:{},getContext:()=>f.context};m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};
 m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.container={classList:{add(){},remove(){}},style:{}};
 for(const method of ['detachDragListeners','clearEmotion','preloadImages','attachSpeechListeners','attachDragListeners','syncLayeredSpeechSlot','syncGlobalConfig','setupFloatingButtons','setupHTMLLockIcon'])m[method]=()=>{};
 m.layeredAnimationStart=1000;f.advance(6000);const previous=m._trackedPlayback;
 let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);
 const loading=completion==='setup'?m.setupLayeredAdapter():m.load(m.config);await flushReviewed();f.images.at(-1).onload();await flushReviewed();
 assert.equal(m.layeredAnimationStart,0,'preparation time must not count as playback');
 f.advance(6150);finish([{image:{}}]);assert.equal(await loading,true);
 assert.notEqual(m._trackedPlayback,previous);assert.equal(m.layeredAnimationStart,6150);
 if(completion==='load-show'){f.advance(6200);m.show();assert.equal(m.layeredAnimationStart,6150);}
});

async function pendingInitialEntryFixture({ realEntries = false, plates = false, pendingLayer = false } = {}) {
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;
 const md=JSON.parse(JSON.stringify(m.layeredMetadata));md.runtime='layered_canvas';md.layers=[{image:'first.webp'}];md.canvas={width:720,height:960};
 if(plates){md.tracked_animations[0].speech_mouth_patches=true;md.tracked_animations[0].frames.forEach((frame,i)=>frame.mouth_patch={image:'mouth/'+i+'.png'});}
 f.setFetch(async()=>({ok:true,json:async()=>md}));m.config={...m.config,adapter:'layered_canvas_v1',layered_metadata:'/pending/meta.json',...(pendingLayer?{idle_image:'/compat.png'}:{})};
 m.canvasElement={style:{},getContext:()=>f.context};m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};
 m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.stopTalkingHopAnimation=m.stopSpeakingBounceAnimation=()=>{};
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};
 f.advance(2000);let finish,rejectInitial,calls=0,prepared;
 if(realEntries){delete m.prepareReviewedEntry;const prepare=m.prepareReviewedEntry.bind(m);m.prepareReviewedEntry=index=>prepare(index).then(entries=>{prepared=entries;return entries;});}
 else m.prepareReviewedEntry=()=>++calls===1?new Promise((resolve,reject)=>{finish=resolve;rejectInitial=reject;}):Promise.resolve([{image:{}}]);
 const loading=m.setupLayeredAdapter();await flushReviewed();const entryOffset=f.images.length;if(!pendingLayer)f.images.at(-1).onload();await flushReviewed();
 return {...f,loading,finish:()=>finish([{image:{name:'initial'}}]),fail:()=>rejectInitial(Error('initial idle A missing')),entryImages:f.images.slice(entryOffset),prepared:()=>prepared};
}

for(const lifecycle of ['pause','hide'])test(`scheduled idle recovery survives ${lifecycle} and reaches a healthy alternate`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 f.fail();assert.equal(await f.loading,true);const recovery=m._reviewedRecovery;assert.ok(recovery);
 f.advance(2100);lifecycle==='pause'?m.pauseRendering():m.hide();assert.equal(m._reviewedRecovery,recovery);
 f.advance(2200);lifecycle==='pause'?m.resumeRendering():m.show();assert.equal(m._reviewedRecovery,recovery);
 delete m.reviewedChooseIdle;m.prepareReviewedEntry=async()=>[{image:{name:'healthy B'}}];
 f.advance(2300);m.reviewedPlaybackTick(2300);await flushReviewed();assert.equal(m.layeredStateIndex,1);
});

for(const lifecycle of ['pause','hide'])test(`model replacement invalidates recovery retained during ${lifecycle}`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 f.fail();assert.equal(await f.loading,true);assert.ok(m._reviewedRecovery);
 f.advance(2100);lifecycle==='pause'?m.pauseRendering():m.hide();
 const replacement=JSON.parse(JSON.stringify(m.layeredMetadata));f.setFetch(async()=>({ok:true,json:async()=>replacement}));m.config.layered_metadata='/replacement/meta.json';
 m.prepareReviewedEntry=async()=>[{image:{name:'new idle'}}];
 const loading=m.setupLayeredAdapter();await flushReviewed();f.images.at(-1).onload();await flushReviewed();assert.equal(await loading,true);
 assert.equal(m._reviewedRecovery,null);f.advance(2200);lifecycle==='pause'?m.resumeRendering():m.show();
 f.advance(2300);m.reviewedPlaybackTick(2300);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m._reviewedRecovery,null);
});

for(const lifecycle of ['pause','hide'])test(`healthy idle does not acquire recovery or rotate after ${lifecycle}`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};
 m.startLayeredBlinkLoop=m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.stopTalkingHopAnimation=m.stopSpeakingBounceAnimation=()=>{};
 f.advance(200);lifecycle==='pause'?m.pauseRendering():m.hide();f.advance(300);lifecycle==='pause'?m.resumeRendering():m.show();
 f.advance(40000);m.reviewedPlaybackTick(40000);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.ok(!m._reviewedRecovery);
});

for(const lifecycle of ['pause','hide'])for(const plates of [false,true])test(`initial frames decoded during ${lifecycle} seed the current playback, plates=${plates}`,async t=>{
 const f=await pendingInitialEntryFixture({realEntries:true,plates}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 assert.ok(f.entryImages.length>0);f.advance(2100);lifecycle==='pause'?m.pauseRendering():m.hide();f.advance(2200);
 for(const image of f.entryImages)image.onload();await flushReviewed();assert.equal(await f.loading,true);
 const entries=f.prepared();assert.equal(entries.length,2);assert.equal(m._trackedPlayback.cache.size,2);
 assert.equal(m._trackedPlayback.cache.get(0),entries[0].image);assert.equal(m._trackedPlayback.mouthPatches.size,plates?2:0);
 assert.equal(m._trackedPlayback.entryPending,false);assert.equal(m.layeredAnimationStart,0);
 lifecycle==='pause'?m.resumeRendering():m.show();const before=f.images.length;m.requestTrackedFrame(0);m.requestTrackedFrame(1);
 assert.equal(f.images.length,before,'prepared frames must not be requested again');
});

for(const index of [0,2])test(`late initial entry cannot overwrite action ${index} committed during preparation`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.prepareReviewedEntry=async()=>[{image:{name:'new action'}}];f.advance(2100);
 m.requestReviewedState(index,{force:true,reviewedIdleEntry:true,returnToDefaultAfterMs:2500});await flushReviewed();
 const playback=m._trackedPlayback,start=m.layeredAnimationStart,deadline=m._reviewedReturnDeadline;
 f.advance(2600);f.finish();assert.equal(await f.loading,true);assert.equal(m._trackedPlayback,playback);
 assert.equal(playback.cache.get(0).name,'new action');assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedReturnDeadline,deadline);
});

for(const lifecycle of ['pause','hide'])for(const readyWhileStopped of [false,true])test(`pending initial clock remains unstarted through ${lifecycle}, readyWhileStopped=${readyWhileStopped}`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 f.advance(2100);lifecycle==='pause'?m.pauseRendering():m.hide();
 assert.equal(m.layeredAnimationStart,0);
 if(readyWhileStopped){f.advance(2600);f.finish();assert.equal(await f.loading,true);assert.equal(m.layeredAnimationStart,0);f.advance(3000);}
 else f.advance(2200);
 lifecycle==='pause'?m.resumeRendering():m.show();
 if(readyWhileStopped)assert.equal(m.layeredAnimationStart,3000);
 else{
  assert.equal(m.layeredAnimationStart,0,'resume must not count time spent decoding');
  assert.equal(m.layeredAnimationFrame,null);
  f.advance(2600);f.finish();assert.equal(await f.loading,true);assert.equal(m.layeredAnimationStart,2600);
 }
});

for(const index of [0,2])test(`action ${index} committed during initial preparation keeps its paused clock and deadline`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 f.advance(2100);m.requestReviewedState(index,{force:true,reviewedIdleEntry:true,returnToDefaultAfterMs:2500});await flushReviewed();
 assert.equal(m.layeredAnimationStart,2100);assert.notEqual(m._trackedPlayback.entryPending,true);
 const deadline=m._reviewedReturnDeadline;
 f.advance(2200);m.pauseRendering();f.advance(2300);m.resumeRendering();
 assert.equal(m.layeredAnimationStart,2200);assert.equal(m._reviewedReturnDeadline,deadline);
 f.advance(2600);f.finish();assert.equal(await f.loading,true);
 assert.equal(m.layeredAnimationStart,2200);assert.equal(m._reviewedReturnDeadline,deadline);
});

test('loop emotion defaults to a finite return while explicit zero holds it',async t=>{
 const f=timedReviewedFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.tracked_animations[2].playback='loop';m.reviewedPick=()=>2;
 m.setLayeredEmotion('happy');await flushReviewed();assert.ok(m._reviewedReturnDeadline>0);
 f.advance(10000);m.reviewedPlaybackTick(10000);await flushReviewed();assert.notEqual(m.layeredStateIndex,2);
 m.setLayeredEmotion('happy',{durationMs:0});await flushReviewed();assert.equal(m._reviewedReturnDeadline,null);
 f.advance(20000);m.reviewedPlaybackTick(20000);await flushReviewed();assert.equal(m.layeredStateIndex,2);
});

function fixture({ fakeTimers = false } = {}) {
    let clock = 100, next = 0;
    let fetchImplementation = () => Promise.reject(Error("unexpected fetch"));
    const callbacks = new Map(), images = [];
    const timers = new Map();
    let timerId = 10000;
    const timerSet = fakeTimers ? (fn, delay = 0) => {
        const id = ++timerId;
        timers.set(id, { at: clock + Math.max(0, Number(delay) || 0), fn });
        return id;
    } : setTimeout;
    const timerClear = fakeTimers ? id => timers.delete(id) : clearTimeout;
    const advance = value => {
        if (!fakeTimers) { clock = value; return; }
        assert.ok(value >= clock, 'the shared test clock cannot move backwards');
        let iterations = 0;
        while (true) {
            const due = [...timers].filter(([, timer]) => timer.at <= value).sort((a, b) => a[1].at - b[1].at)[0];
            if (!due) break;
            assert.ok(++iterations < 10000, 'timer callback loop');
            clock = due[1].at;
            timers.delete(due[0]);
            due[1].fn();
        }
        clock = value;
    };
    class Image {
        removeAttribute() {}
        set src(value) { this.url = value; images.push(this); }
    }
    const window = { location: { pathname: '/' }, lanlan_config: {model_type: 'pngtuber'}, dispatchEvent: () => {} };
    const sandbox = vm.createContext({ window, document: { getElementById: () => null, createElement: () => ({ getContext: () => context }), body: { classList: { contains: () => false } } },
        console, Image, fetch: (...args) => fetchImplementation(...args), Date: class extends Date { static now() { return 1_000_000 + clock; } }, CustomEvent: class { constructor(type, options) { this.type = type; this.detail = options.detail; } }, performance: { now: () => clock },
        requestAnimationFrame: fn => { callbacks.set(++next, fn); return next; },
        cancelAnimationFrame: id => callbacks.delete(id), setTimeout: timerSet, clearTimeout: timerClear });
    vm.runInContext(source, sandbox);
    const manager = new window.PNGTuberManager();
    manager.layeredImages = new Map([[0, { name: 'body' }], [1, { name: 'mouth' }]]);
    const metadata = { tracked_animation: { duration_ms: 2000, mouth_crop: [0, 0, 30, 20],
        frames: Array.from({ length: 20 }, (_, i) => ({ time_ms: i * 100, duration_ms: 100,
            image: `frames/${i}.png`, x: 20, y: 25 })) } };
    manager.initializeTrackedPlayback(metadata, '/model/meta.json');
    const context = new Proxy({}, { get: () => () => {} });
    manager.layeredAnimationStart = 100;
    manager.startTalkingHopAnimation = () => {};
    manager.stopTalkingHopAnimation = () => {};
    manager.syncLayeredSpeechSlot = () => {};
    manager.setState = () => {};
    return { setFetch: fn => { fetchImplementation = fn; }, window, manager, metadata, context, callbacks, images, wallNow: () => 1_000_000 + clock, timers, advance,
        runScript: (src, filename) => vm.runInContext(src, sandbox, { filename })
    };
}

test('rejects a discontinuous frame clock before starting playback', () => {
    const { manager, metadata } = fixture();
    metadata.tracked_animation.frames[1].time_ms = 101;
    assert.throws(() => manager.initializeTrackedPlayback(metadata, '/model/meta.json'), /invalid tracked animation frame/);
});

test('real analyser amplitude drives continuous opening and silence closes it', () => {
    const { manager, callbacks } = fixture();
    let amplitude = 145;
    const analyser = { fftSize: 32, getByteTimeDomainData: data => data.fill(amplitude) };
    assert.equal(manager.startLipSync(analyser), true);
    let id = manager.lipSyncFrame;
    callbacks.get(id)(116);
    assert.ok(manager.lipSyncMouthOpen > 0.4 && manager.lipSyncMouthOpen < 1);
    assert.equal(manager.speakingMouthOpen, true);
    amplitude = 128;
    for (let i = 0; i < 20; i++) { id = manager.lipSyncFrame; callbacks.get(id)(132 + i * 16); }
    assert.ok(manager.lipSyncMouthOpen < 0.001);
    assert.equal(manager.speakingMouthOpen, false);
    manager.stopLipSync();
    assert.equal(manager.lipSyncFrame, null);
    assert.equal(manager.lipSyncMouthOpen, 0);
});

test('PNGTuber model reload and load cancellation retire only simulated speech', async () => {
    const { window, manager, runScript, advance } = fixture({ fakeTimers: true });
    const pacedFrames = new Set();
    Object.assign(window, {
        pngtuberManager: manager,
        appState: { incomingAudioEpoch: 0 },
        appAudioPlayback: { getActiveAvatarModelType: () => 'pngtuber' },
        appVolume: { voice: { isSilent: () => true, subscribe() {} } },
        nekoFramePacing: {
            requestPacedFrame(fn) {
                pacedFrames.add(fn);
                return () => pacedFrames.delete(fn);
            }
        },
        addEventListener() {}
    });
    manager.setState = state => { manager.state = state; };
    manager.setupLayeredAdapter = async () => {};
    const driver = '../../static/app/app-muted-lipsync.js';
    runScript(flatDomainScript(path.join(__dirname, driver)), driver);

    window.appMutedLipSync.appendText('静音时的旧回复', 'old-turn', true);
    assert.ok(manager.speakingMouthTimer);
    const load = manager.load({}, { isCurrent: () => false });
    assert.equal(manager.isSpeaking, false);
    assert.equal(manager.speakingMouthTimer, null);
    assert.equal(pacedFrames.size, 0);
    assert.equal(await load, false);

    window.appMutedLipSync.appendText('新一轮静音回复', 'new-turn', true);
    assert.ok(manager.speakingMouthTimer);
    manager.cancelInFlightLoad();
    assert.equal(manager.isSpeaking, false);
    assert.equal(manager.speakingMouthTimer, null);
    assert.equal(pacedFrames.size, 0);
    advance(260);
    assert.equal(manager.state, 'idle');

    window.appMutedLipSync.appendText('随后收到真实音频', 'audio-turn', true);
    window.appState.lipSyncActive = true;
    manager.startLipSync({ fftSize: 32, getByteTimeDomainData: data => data.fill(145) });
    const audioFrame = manager.lipSyncFrame;
    manager.cancelInFlightLoad();
    assert.ok(manager.isSpeaking);
    assert.equal(manager.lipSyncFrame, audioFrame);
    assert.equal(pacedFrames.size, 0);
    manager.stopSpeakingMouthAnimation();
});

test('speech cancellation releases the mouth gradually without restarting body time', () => {
    const { manager, context } = fixture();
    manager._trackedPlayback.openness = 1;
    manager._trackedPlayback.lastDraw = 100;
    manager.isSpeaking = false;
    manager.drawTrackedPlayback(context, 116);
    assert.ok(manager._trackedPlayback.openness > 0 && manager._trackedPlayback.openness < 1);
    for (let time = 132; time < 1000; time += 16) manager.drawTrackedPlayback(context, time);
    assert.ok(manager._trackedPlayback.openness < 0.001);
    assert.equal(manager.layeredAnimationStart, 100);
});

test('decoded body frames use a bounded cache and stale loads cannot populate a replacement model', async () => {
    const { manager, images, metadata } = fixture();
    for (let i = 1; i < 20; i++) {
        manager.requestTrackedFrame(i);
        images.at(-1).onload();
        await new Promise(resolve => setImmediate(resolve));
    }
    assert.equal(manager._trackedPlayback.cache.size, 12);
    manager.requestTrackedFrame(1);
    const stale = images.at(-1), old = manager._trackedPlayback;
    manager.initializeTrackedPlayback(metadata, '/replacement/meta.json');
    stale.onload();
    await new Promise(resolve => setImmediate(resolve));
    assert.notEqual(manager._trackedPlayback, old);
    assert.equal(manager._trackedPlayback.cache.size, 1);
});


test('idle loop skips settle/hold and joins overlap end to the next cycle without a time jump', () => {
    const { manager } = fixture();
    const data = { duration_ms: 8000, loop: { end_ms: 7000, crossfade_ms: 250 },
        frames: Array.from({ length: 128 }, (_, i) => ({ time_ms: i * 62.5, duration_ms: 62.5 })) };
    for (let elapsed = 0; elapsed < 20000; elapsed += 10) {
        const selection = manager.trackedLoopSelection(data, elapsed);
        assert.ok(data.frames[selection.index].time_ms < 7000);
        assert.ok(selection.mix >= 0 && selection.mix <= 1);
    }
    const before = manager.trackedLoopSelection(data, 6749.99);
    const after = manager.trackedLoopSelection(data, 6750);
    assert.ok(before.mix > 0.999);
    assert.equal(after.mix, 0);
    assert.ok(Math.abs(data.frames[before.blendIndex].time_ms - data.frames[after.index].time_ms) <= 62.5);
});

test('loop blending defaults to the original full duration for other tracked animations', () => {
    const { manager, metadata } = fixture();
    const data = metadata.tracked_animation;
    assert.equal(manager.trackedLoopSelection(data, 1999).index, 19);
    assert.equal(manager.trackedLoopSelection(data, 2000).index, 0);
    assert.equal(manager.trackedLoopSelection(data, 1999).blendIndex, null);
});


test('nonzero loop entry keeps the tail join on the selected matching frame', () => {
    const { manager } = fixture();
    const data = { duration_ms: 7999, loop: { start_ms: 312, end_ms: 6500, crossfade_ms: 62 },
        frames: Array.from({ length: 125 }, (_, i) => ({ time_ms: Math.floor(i * 62.5), duration_ms: Math.floor((i + 1) * 62.5) - Math.floor(i * 62.5) })) };
    const first = manager.trackedLoopSelection(data, 0);
    const before = manager.trackedLoopSelection(data, 6125.999);
    const after = manager.trackedLoopSelection(data, 6126);
    assert.equal(first.index, 5);
    assert.equal(before.index, 103);
    assert.equal(before.blendIndex, 5);
    assert.equal(after.index, 5);
    assert.ok(before.mix > 0.999);
    for (let elapsed = 0; elapsed < 20000; elapsed += 15) {
        const point = manager.trackedLoopSelection(data, elapsed);
        assert.ok(point.index >= 5 && point.index <= 103);
    }
});

function actionFixture(options = {}) {
    const f = fixture(options), m = f.manager;
    const idle = f.metadata.tracked_animation;
    const action = { duration_ms: 80, playback: 'once', lipsync: false, width: 480, height: 640,
        frames: [{time_ms: 0, duration_ms: 80, image: 'angry/0.png', x: 0, y: 0}] };
    f.metadata.canvas = { width: 576, height: 768 };
    f.metadata.state_count = 2;
    f.metadata.state_catalog = [{name: 'idle', state_index: 0}, {name: 'angry', state_index: 1}];
    f.metadata.tracked_animations = { 0: idle, 1: action };
    f.metadata.emotion_mappings = { angry: 1 };
    m.layeredMetadata = f.metadata;
    m.config = {adapter: 'layered_canvas_v1', layered_metadata: '/model/meta.json', state_priority: 'emotion'};
    m.drawLayeredState = () => {};
    m.restartLayeredAnimationLoop = () => { m.layeredAnimationStart = 100; };
    return {...f, action};
}

test('an emotion selects its action timeline and expires back to idle', async () => {
    const {manager: m, action} = actionFixture();
    assert.equal(m.setEmotion('angry'), true);
    assert.equal(m.layeredStateIndex, 1);
    assert.equal(m._trackedPlayback.data, action);
    assert.equal(m._trackedPlayback.cache.size, 0);
    await new Promise(resolve => setTimeout(resolve, 110));
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m.currentEmotion, null);
    assert.equal(m._trackedPlayback.data, m.layeredMetadata.tracked_animation);
});

test('one-shot action holds its last frame, returns to idle, and explicit hold overrides auto-return', async () => {
    const {manager: m, action} = actionFixture();
    assert.equal(m.trackedLoopSelection(action, 5000).index, 0);
    assert.equal(m.playLayeredAnimation('angry'), true);
    await new Promise(resolve => setTimeout(resolve, 110));
    assert.equal(m.layeredStateIndex, 0);
    m.playLayeredAnimation('angry', { returnToDefaultAfterMs: 0 });
    assert.equal(m.layeredStateReturnTimer, null);
    assert.equal(m.layeredStateIndex, 1);
});

test('emotion change during speech preserves speech and stale frame loads cannot replace new action', async () => {
    const {manager: m, images} = actionFixture();
    m.isSpeaking = true;
    m.lipSyncMouthOpen = 0.65;
    m.setEmotion('angry', { durationMs: 0 });
    m.requestTrackedFrame(0);
    const stale = images.at(-1);
    m.clearEmotion();
    stale.onload();
    await new Promise(resolve => setImmediate(resolve));
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m.isSpeaking, true);
    assert.equal(m.lipSyncMouthOpen, 0.65);
    assert.equal(m._trackedPlayback.cache.size, 1);
    assert.equal(m.setEmotion('unknown'), false);
    assert.equal(m.layeredStateIndex, 0);
});

test('untracked action mouths are never overpainted and action geometry scales to model canvas', () => {
    const {manager: m, images} = actionFixture();
    m.playLayeredAnimation('angry', {returnToDefaultAfterMs: 0});
    const calls = [];
    const ctx = new Proxy({}, {get: (_, key) => (...args) => calls.push([key, ...args])});
    m.drawTrackedMouth(ctx, {}, {}, 1);
    assert.equal(calls.length, 0);
    m._trackedPlayback.cache.set(0, {width: 480, height: 640});
    m.drawTrackedPlayback(ctx, 116);
    assert.deepEqual(calls.find(call => call[0] === 'scale'), ['scale', 1.2, 1.2]);
});

test('model scale limits clamp restored, desktop and mobile values without changing offsets', () => {
    const {manager: m, metadata} = fixture();
    m.layeredMetadata = metadata;
    metadata.scale_limits = { min: 0.1, max: 1 };
    m.config = {scale: 3, offset_x: 25, offset_y: 32, mobile_scale: 4};
    assert.equal(m.getActivePlacement().scale, 1);
    m.setActiveScale(5);
    assert.equal(m.config.scale, 1);
    m.setActiveScale(0.01);
    assert.equal(m.config.scale, 0.1);
    assert.equal(m.config.offset_x, 25);
    assert.equal(m.config.offset_y, 32);
    m.getActiveLayoutFields = () => ({scale: 'mobile_scale',offsetX:'mobile_offset_x',offsetY:'mobile_offset_y'});
    assert.equal(m.getActivePlacement().scale, 1);
    m.setActiveScale(2);
    assert.equal(m.config.mobile_scale, 1);
});

test('models without scale metadata retain their previous range and invalid limits are safe', () => {
    const {manager: m, metadata} = fixture();
    m.layeredMetadata = metadata;
    m.config.scale = 4;
    assert.equal(m.getActivePlacement().scale, 4);
    m.setActiveScale(8);
    assert.equal(m.config.scale, 5);
    metadata.scale_limits = {min: 2, max: 1};
    assert.equal(m.clampModelScale(4), 4);
    metadata.scale_limits = {min: NaN, max: -1};
    assert.equal(m.clampModelScale(4), 4);
    metadata.scale_limits = {max: 0.6};
    assert.equal(m.clampModelScale(undefined, 4), 0.6);
    m.layeredMetadata = null;
    assert.equal(m.clampModelScale(4), 4);
});

test('wheel zoom stops at the model maximum and can still zoom out', async () => {
    const {manager: m, metadata} = fixture();
    m.layeredMetadata = metadata;
    metadata.scale_limits = {max: 1};
    m.config.scale = 1;
    let saved = 0;
    m.cancelEdgeSnapAnimation = () => {};
    m.beginModelManagerPositionEditing = () => {};
    m.applyScale = value => m.setActiveScale(value);
    m.snapModelIntoScreen = () => Promise.resolve();
    m.scheduleSaveCurrentConfig = () => {saved++;};
    const event = deltaY => ({deltaY, preventDefault(){},stopPropagation(){}});
    m.handleWheelZoom(event(-100));
    assert.equal(m.config.scale, 1);
    assert.equal(saved, 0);
    m.handleWheelZoom(event(100));
    await new Promise(resolve => setImmediate(resolve));
    assert.ok(m.config.scale < 1);
    assert.equal(saved, 1);
});

function syntheticVowel(first,second){
    const count=2048,rate=12000,excitation=new Float64Array(count);
    for(let n=0;n<count;n++)excitation[n]=n%80===0?1:0;
    let signal=excitation;
    for(const frequency of [first,second]){
        const result=new Float64Array(count),radius=.97,c=2*radius*Math.cos(2*Math.PI*frequency/rate);
        for(let n=0;n<count;n++)result[n]=(1-radius)*signal[n]+c*(result[n-1]||0)-radius*radius*(result[n-2]||0);
        signal=result;
    }
    const peak=Math.max(...signal.map(Math.abs));
    return Uint8Array.from(signal,value=>Math.round(128+value/peak*70));
}

test('equal-level synthetic vowels produce different visemes from their audio resonances',()=>{
    const {manager:m}=fixture();const analyser={context:{sampleRate:12000}};let time=100;
    for(const [expected,formants] of Object.entries({a:[800,1400],e:[550,2100],i:[300,2600],o:[550,1000],u:[350,900]})){
        const bytes=syntheticVowel(...formants);
        m.updateTrackedViseme(bytes,analyser,.2,time);time+=100;
        m.updateTrackedViseme(bytes,analyser,.2,time);time+=100;
        assert.equal(m._trackedViseme,expected);
    }
    assert.equal(m.estimateTrackedFormants(new Uint8Array(2048).fill(128),12000),null);
});

test('timed mouth cues override audio estimates and are cleared when speech stops',()=>{
    const {manager:m}=fixture();
    assert.equal(m.setTrackedVisemeTimeline([{start_ms:0,end_ms:50,viseme:'i'},{start_ms:50,end_ms:100,viseme:'o'},{start_ms:100,end_ms:150,viseme:'closed'}],100),true);
    const bytes=syntheticVowel(800,1400),analyser={context:{sampleRate:12000}};
    m.updateTrackedViseme(bytes,analyser,.3,125);assert.equal(m._trackedViseme,'i');
    m.updateTrackedViseme(bytes,analyser,.3,175);assert.equal(m._trackedViseme,'o');
    m.updateTrackedViseme(bytes,analyser,.3,225);assert.equal(m._trackedViseme,'closed');
    assert.equal(m.setTrackedVisemeTimeline([{start_ms:0,end_ms:50,viseme:'unknown'}]),false);
    m.stopLipSync();assert.equal(m._trackedVisemeTimeline,null);
});

test('wide and round mouth profiles differ in geometry at the same audio opening',()=>{
    const {manager:m}=fixture();const ellipses=[];
    const ctx=new Proxy({}, {get:(_,key)=>(...args)=>{if(key==='ellipse')ellipses.push(args);},set:()=>true});
    m._trackedViseme='i';m.drawTrackedVectorMouth(ctx,{x:20,y:25},.7);
    const wide=ellipses[0];m._trackedPlayback.visemeShape=null;ellipses.length=0;
    m._trackedViseme='u';m.drawTrackedVectorMouth(ctx,{x:20,y:25},.7);
    const round=ellipses[0];assert.ok(wide[2]>round[2]*2);assert.ok(wide[3]<round[3]);
});

test('24fps prefetch requests every next frame instead of skipping to 80ms intervals', () => {
    const { manager, metadata, context, images } = fixture();
    const frames=Array.from({length:24},(_,i)=>({time_ms:Math.round(i*1000/24),
       duration_ms:Math.round((i+1)*1000/24)-Math.round(i*1000/24),image:`frames/${i}.png`,x:20,y:25}));
    metadata.tracked_animation={duration_ms:1000,mouth_crop:[0,0,30,20],frames};
    manager.initializeTrackedPlayback(metadata,'/model/meta.json');
    for(const phase of [0,16,40,41.99,42,82.99,990]){
      manager.initializeTrackedPlayback(metadata,'/model/meta.json');
      images.length=0;manager.drawTrackedPlayback(context,100+phase);
      const urls=images.map(image=>image.url);
      const index=manager.trackedLoopSelection(metadata.tracked_animation,phase).index;
      for(let k=1;k<=5;k++){const i=(index+k)%24;assert.ok(manager._trackedPlayback.cache.has(i)||urls.some(url=>url.endsWith(`/frames/${i}.png`)),`phase ${phase}: missing frame ${i}`)}
      assert.ok(manager._trackedPlayback.pending.size<=6);
    }
});

test('downloaded frames remain pending until asynchronous pixel decoding finishes', async () => {
    const { manager, images } = fixture();
    manager.requestTrackedFrame(1);
    const image=images.at(-1);
    let finishDecode;
    image.decode=()=>new Promise(resolve=>{finishDecode=resolve});
    image.onload();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(manager._trackedPlayback.cache.has(1),false);
    assert.equal(manager._trackedPlayback.pending.has(1),true);
    finishDecode();
    await new Promise(resolve=>setImmediate(resolve));
    assert.equal(manager._trackedPlayback.cache.get(1),image);
    assert.equal(manager._trackedPlayback.pending.has(1),false);
});

test('a decode finishing after a state change cannot flash the previous action into the new cache', async () => {
    const { manager, images, metadata } = fixture();
    manager.requestTrackedFrame(1);
    const image=images.at(-1);let finishDecode;
    image.decode=()=>new Promise(resolve=>{finishDecode=resolve});image.onload();
    await new Promise(resolve=>setImmediate(resolve));
    const previous=manager._trackedPlayback;
    manager.initializeTrackedPlayback(metadata,'/new-action/meta.json');
    finishDecode();await new Promise(resolve=>setImmediate(resolve));
    assert.notEqual(manager._trackedPlayback,previous);
    assert.equal(manager._trackedPlayback.cache.has(1),false);
    assert.equal(manager._trackedPlayback.cache.size,1);
});

test('speech plates cover the baked mouth even during a closed syllable', () => {
    const {manager:m}=fixture(),calls=[];
    m._trackedPlayback.data.speech_mouth_patches=true;
    m._trackedPlayback.data.mouth_renderer='viseme_v1';
    m._trackedPlayback.data.mouth_emotion='sad';m.isSpeaking=true;m._trackedViseme='closed';
    const plate={name:'clean-plate'};m._trackedPlayback.mouthPatches.set('mouth/0.png',plate);
    const ctx=new Proxy({}, {get:(_,key)=>(...args)=>calls.push([key,...args]),set:()=>true});
    m.drawTrackedMouth(ctx,{name:'original-body'},{x:20,y:25,mouth_patch:{image:'mouth/0.png',x:10,y:15,width:30,height:25}},0);
    assert.equal(calls.find(c=>c[0]==='drawImage')[1],plate);
    assert.ok(calls.some(c=>c[0]==='quadraticCurveTo'),'closed speech still draws a lip line');
    calls.length=0;m.isSpeaking=false;
    m.drawTrackedMouth(ctx,{name:'original-body'},{x:20,y:25},0);
    assert.equal(calls.length,0,'silent animation retains its original emotion mouth');
});

test('speech body is not published until its matching plate has decoded', async () => {
    const {manager:m,metadata,images}=fixture();
    metadata.tracked_animation.speech_mouth_patches=true;
    metadata.tracked_animation.frames[1].mouth_patch={image:'mouth/1.png',x:10,y:10,width:30,height:20};
    m.initializeTrackedPlayback(metadata,'/model/meta.json');m.requestTrackedFrame(1);
    const plate=images.find(i=>i.url.endsWith('/mouth/1.png')),body=images.find(i=>i.url.endsWith('/frames/1.png'));
    let finish;plate.decode=()=>new Promise(resolve=>{finish=resolve});body.decode=async()=>{};
    plate.onload();body.onload();await new Promise(resolve=>setImmediate(resolve));
    assert.equal(m._trackedPlayback.cache.has(1),false);
    finish();await new Promise(resolve=>setImmediate(resolve));
    assert.equal(m._trackedPlayback.cache.get(1),body);
    assert.equal(m._trackedPlayback.mouthPatches.get('mouth/1.png'),plate);
});

test('a speech plate decode from an old state cannot populate the next state', async () => {
    const {manager:m,metadata,images}=fixture();metadata.tracked_animation.speech_mouth_patches=true;
    metadata.tracked_animation.frames[1].mouth_patch={image:'mouth/1.png',x:10,y:10,width:30,height:20};
    m.initializeTrackedPlayback(metadata,'/model/meta.json');m.requestTrackedFrame(1);
    let finish;for(const im of images){im.decode=im.url.includes('/mouth/')?()=>new Promise(resolve=>{finish=resolve}):async()=>{};im.onload();}
    await new Promise(resolve=>setImmediate(resolve));m.initializeTrackedPlayback(metadata,'/new/meta.json');
    finish();await new Promise(resolve=>setImmediate(resolve));
    assert.equal(m._trackedPlayback.cache.size,0);assert.equal(m._trackedPlayback.mouthPatches.size,0);
});

test('mouth rotation follows the face for open and closed lips without rotating the skin plate', () => {
    const {manager:m}=fixture(),calls=[];
    m._trackedPlayback.data.speech_mouth_patches=true;
    m._trackedPlayback.data.mouth_renderer='viseme_v1';m.isSpeaking=true;
    m._trackedPlayback.mouthPatches.set('plate',{});
    const frame={x:20,y:25,mouth_rotation:0.1,mouth_patch:{image:'plate',x:10,y:15,width:30,height:25}};
    const ctx=new Proxy({}, {get:(_,key)=>(...args)=>calls.push([key,...args]),set:()=>true});
    for(const amount of [0,0.8]) {
        calls.length=0;m.drawTrackedMouth(ctx,{},frame,amount);
        assert.ok(calls.findIndex(c=>c[0]==='drawImage')<calls.findIndex(c=>c[0]==='rotate'));
        assert.deepEqual(calls.find(c=>c[0]==='translate'),['translate',20,28]);
        assert.deepEqual(calls.find(c=>c[0]==='rotate'),['rotate',0.1]);
        assert.equal(calls.filter(c=>c[0]==='save').length,calls.filter(c=>c[0]==='restore').length);
    }
    calls.length=0;m.drawTrackedVectorMouth(ctx,{x:20,y:25},0.8);
    assert.equal(calls.some(c=>c[0]==='rotate'),false,'legacy frames keep their existing transform');
});

function speechEndFixture(options = {}) {
    const f=actionFixture(options),m=f.manager,restarts=[];
    m.ensureContainer=()=>{};m.applyTransform=()=>{};m.updateLockIconPosition=()=>{};
    m.setState=Object.getPrototypeOf(m).setState;
    m.restartLayeredAnimationLoop=()=>{m.layeredAnimationStart=performance.now();restarts.push(m.layeredStateIndex)};
    m.layeredAnimationFrame=1;
    m.stopSpeakingBounceAnimation=()=>{};
    return {...f,restarts};
}

test('speech end preserves a running tracked emotion and its original expiry', () => {
    // The 160 ms speech cleanup must land while the 350 ms emotion still runs.
    // On the shared clock a stalled runner can not let the expiry overtake it.
    const {manager:m,restarts,advance,wallNow}=speechEndFixture({fakeTimers:true});
    const t0=wallNow()-1_000_000;
    m.setEmotion('angry',{durationMs:350});
    const originalStart=m.layeredAnimationStart,expiry=m.emotionTimer;
    m.setSpeaking(false);
    advance(t0+210);
    assert.equal(m.layeredStateIndex,1);
    assert.equal(m.layeredAnimationStart,originalStart);
    assert.equal(m.emotionTimer,expiry);
    assert.deepEqual(restarts,[1]);
    advance(t0+400);
    assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
    assert.deepEqual(restarts,[1,0]);
});

test('speech end keeps ordinary idle and untracked models return behavior', async () => {
    for(const tracked of [true,false]) {
        const {manager:m,restarts}=speechEndFixture();
        if(!tracked)m._trackedPlayback=null;
        m.state='talking';m.setSpeaking(false);
        await new Promise(r=>setTimeout(r,210));
        assert.equal(m.state,'idle');assert.deepEqual(restarts,[0]);
    }
});

test('a new speech segment cancels the pending idle cleanup', async () => {
    const {manager:m,restarts}=speechEndFixture();
    m.startSpeakingMouthAnimation=()=>{m.isSpeaking=true};
    m.setSpeaking(false);m.setSpeaking(true);
    await new Promise(r=>setTimeout(r,210));
    assert.equal(m.isSpeaking,true);assert.equal(m.returnIdleTimer,null);
    assert.deepEqual(restarts,[]);
});

test('speech cleanup preserves an emotion selected during its delay', async () => {
    const {manager:m,restarts}=speechEndFixture();
    m.setSpeaking(false);m.setEmotion('angry',{durationMs:0});
    const start=m.layeredAnimationStart;
    await new Promise(r=>setTimeout(r,210));
    assert.equal(m.currentEmotion,'angry');assert.equal(m.layeredAnimationStart,start);
    assert.deepEqual(restarts,[1]);m.clearEmotion();
});

test('speech cleanup from the previous model cannot reset a replacement model', async () => {
    const {manager:m,restarts}=speechEndFixture();
    m.setSpeaking(false);m._loadGeneration+=1;
    await new Promise(r=>setTimeout(r,210));
    assert.deepEqual(restarts,[]);assert.equal(m.returnIdleTimer,null);
});


const avatarClickEvent=()=>({preventDefault(){},stopPropagation(){},target:null});

test('clicks without a tracked click action preserve idle and emotion clocks, including repeated clicks', async () => {
    for(const emotion of [false,true]) {
        const {manager:m,restarts}=speechEndFixture();
        if(emotion)m.setEmotion('angry',{durationMs:0});
        const playback=m._trackedPlayback,start=m.layeredAnimationStart;
        restarts.length=0;
        m.showTransientImage=()=>{throw Error('missing click action must not replace the body')};
        m.handleClick(avatarClickEvent());m.handleClick(avatarClickEvent());
        assert.equal(m.clickTimer,null);
        await new Promise(r=>setTimeout(r,650));
        assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
        assert.deepEqual(restarts,[]);assert.equal(m.currentEmotion,emotion?'angry':null);
        if(emotion)m.clearEmotion();
    }
});

test('tracked models with a dedicated click state still play it and return home', async () => {
    const {manager:m,restarts,metadata}=speechEndFixture();
    metadata.state_catalog[1].name='click';
    m.shouldRenderLayer=()=>true;m.stateFrameInfo=()=>({durationMs:40});
    metadata.layers=[{_imageIndex:0}];
    m.handleClick(avatarClickEvent());
    assert.equal(m.layeredStateIndex,1);assert.ok(m.clickTimer);
    await new Promise(r=>setTimeout(r,90));
    assert.equal(m.layeredStateIndex,0);assert.equal(m.clickTimer,null);
    assert.deepEqual(restarts,[1,0]);
});

test('legacy layered models without tracked animation retain click fallback and restore', async () => {
    const {manager:m,restarts}=speechEndFixture();m._trackedPlayback=null;
    let shown=0;m.showTransientImage=()=>{shown++};
    m.handleClick(avatarClickEvent());assert.equal(shown,1);assert.ok(m.clickTimer);
    await new Promise(r=>setTimeout(r,650));assert.deepEqual(restarts,[0]);
});

test('flat image models retain their click image and delayed state restoration', async () => {
    const {manager:m}=fixture();m.isLayeredActive=()=>false;m.config={click_image:'click.png'};
    const shown=[],states=[];m.showTransientImage=src=>shown.push(src);m.setState=state=>states.push(state);
    m.handleClick(avatarClickEvent());assert.deepEqual(shown,['click.png']);
    await new Promise(r=>setTimeout(r,650));assert.deepEqual(states,['idle']);
});


function pointerClickFixture() {
    const f=speechEndFixture(),m=f.manager;
    m.rememberDragScreenPoint=()=>{};m.resetLayeredDragVelocity=()=>{};
    m.setModelDraggingState=()=>{};m.image=null;
    m.getActivePlacement=()=>({scale:1,offsetX:0,offsetY:0});
    return f;
}

test('full stationary pointer down/up/click preserves tracked idle and emotion playback', async () => {
    for(const emotion of [false,true]) {
        const {manager:m,restarts}=pointerClickFixture();
        if(emotion)m.setEmotion('angry',{durationMs:0});
        restarts.length=0;const start=m.layeredAnimationStart,playback=m._trackedPlayback;
        const event={...avatarClickEvent(),button:0,pointerId:7,clientX:100,clientY:100};
        for(let i=0;i<3;i++) {
            m.startDrag(event);assert.equal(m._dragState.moved,false);
            await m.endDrag(event);m.handleClick(event);
        }
        assert.equal(m._dragState,null);assert.equal(m.clickTimer,null);
        assert.equal(m.layeredAnimationStart,start);assert.equal(m._trackedPlayback,playback);
        assert.deepEqual(restarts,[]);
        if(emotion)m.clearEmotion();
    }
});

function viewportRecoveryFixture({ electron = false, imageLoaded = true } = {}) {
    const window = Object.assign(new EventTarget(), {
        location: { pathname: '/' },
        innerWidth: 1920,
        innerHeight: 1080,
        electronScreen: electron ? {} : undefined,
        __LANLAN_IS_ELECTRON_PET__: electron,
        lanlan_config: { model_type: 'pngtuber' },
    });
    const timers = new Map();
    let nextTimerId = 0;
    const context = vm.createContext({
        window,
        CustomEvent,
        document: { getElementById: () => null, querySelector: () => null },
        performance: { now: () => 0 },
        setTimeout(callback) {
            const id = ++nextTimerId;
            timers.set(id, callback);
            return id;
        },
        clearTimeout: (id) => timers.delete(id),
    });
    vm.runInContext(source, context);

    const manager = window.pngtuberManager = new window.PNGTuberManager();
    manager.container = { classList: { add() {}, remove() {} }, style: {} };
    manager.ensureContainer = () => manager.container;
    const image = manager.image = manager.imageElement = Object.assign(new EventTarget(), {
        complete: imageLoaded,
        style: {},
        classList: { toggle() {} },
        getAttribute(name) { return this[name] ?? null; },
        setAttribute(name, value) { this[name] = value; },
        removeAttribute(name) { delete this[name]; },
        getBoundingClientRect() {
            if (!this.complete) return { left: 0, top: 0, width: 0, height: 0 };
            const { offsetX, offsetY } = manager.getActivePlacement();
            return {
                left: window.innerWidth / 2 + offsetX - 130,
                top: window.innerHeight / 2 + offsetY - 160,
                width: 260,
                height: 320,
            };
        },
    });
    Object.assign(manager.config, { offset_x: 800, offset_y: 350 });
    manager.show();

    return {
        manager,
        image,
        window,
        context,
        offsets: () => [manager.config.offset_x, manager.config.offset_y],
        resize(width, height) {
            window.innerWidth = width;
            window.innerHeight = height;
            window.dispatchEvent(new Event('resize'));
        },
        displayChanged(detail) {
            window.dispatchEvent(Object.assign(new Event('electron-display-changed'), { detail }));
        },
        settle() {
            const callbacks = [...timers.values()];
            timers.clear();
            callbacks.forEach((callback) => callback());
        },
    };
}

test('browser resize recovers off-screen placement and keeps reachable offsets', () => {
    const fixture = viewportRecoveryFixture();
    fixture.settle();
    fixture.resize(1600, 920);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [730, 350]);

    fixture.resize(1280, 720);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);
    assert.equal(fixture.manager.getEdgeSnapTarget(), null);

    fixture.resize(1920, 1080);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);
});

test('Electron recovers after system scaling settles and leaves drag and crop placement alone', () => {
    const fixture = viewportRecoveryFixture({ electron: true });
    fixture.settle();

    fixture.resize(640, 480);
    fixture.settle();
    assert.ok(fixture.manager.getEdgeSnapTarget(), 'desktop placement would need recovery at the cropped size');
    assert.deepEqual(fixture.offsets(), [800, 350], 'native crop');
    fixture.displayChanged({ displayId: 1, scaleFactor: 1.25 });
    fixture.displayChanged({ displayId: 2, scaleFactor: 1.5, previousScaleFactor: 1 });
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [800, 350], 'explicit drag to another display');

    fixture.displayChanged({ displayId: 2, scaleFactor: 1.25 });
    fixture.resize(1280, 720);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);

    fixture.manager._isInReturnState = true;
    fixture.displayChanged({ displayId: 2, scaleFactor: 1.5 });
    fixture.resize(160, 160);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320], 'return ball');
});

test('late image load recovers saved placement and hide cancels pending recovery', () => {
    const fixture = viewportRecoveryFixture({ imageLoaded: false });
    fixture.resize(1280, 720);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [800, 350]);

    fixture.image.complete = true;
    fixture.image.dispatchEvent(new Event('load'));
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);

    fixture.resize(1024, 640);
    fixture.manager.hide();
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);
    fixture.manager.show();
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [442, 280]);
});

for (const phase of ['away', 'cat transition', 'model entrance']) {
    test(`return completion retries viewport recovery blocked during ${phase}`, () => {
        const fixture = viewportRecoveryFixture({ electron: true });
        const { manager, window } = fixture;
        fixture.settle();
        manager._isInReturnState = phase === 'away';
        window.isNekoModelCatTransitionActive = () => phase === 'cat transition';
        if (phase === 'model entrance') window._nekoModelReturnEnterPromise = Promise.resolve();

        fixture.displayChanged({ displayId: 1, scaleFactor: 1.5 });
        fixture.resize(1280, 720);
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [800, 350]);

        manager._isInReturnState = false;
        window.isNekoModelCatTransitionActive = () => false;
        window._nekoModelReturnEnterPromise = null;
        window.dispatchEvent(new Event('neko:cat-return-complete'));
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [570, 320]);
    });
}

test('model transition release retries viewport recovery after an earlier cat return completion', () => {
    const fixture = viewportRecoveryFixture({ electron: true });
    const { context, window } = fixture;
    const repoRoot = path.resolve(__dirname, '../..');
    const { runMigratedPartInContext } = require(path.join(repoRoot, 'static/app-part-test-utils.cjs'));
    const rt = { nekoModelCatTransitionToken: 0, mod: {}, S: {} };
    runMigratedPartInContext('static/app/app-ui/return-transitions.js', context, { repoRoot }).initReturnTransitions(rt);
    rt.scheduleIdleReturnBallDesktopBridge = () => {};
    fixture.settle();

    const transition = rt.reserveNekoModelCatTransition('cat-to-model');
    window.dispatchEvent(new Event('neko:cat-return-complete'));
    fixture.displayChanged({ displayId: 1, scaleFactor: 1.5 });
    fixture.resize(1280, 720);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [800, 350]);

    rt.releaseNekoModelCatTransition(transition + 1);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [800, 350]);

    rt.releaseNekoModelCatTransition(transition);
    fixture.settle();
    assert.deepEqual(fixture.offsets(), [570, 320]);
});

for (const gesture of ['pointer', 'touch']) {
    test(`viewport recovery waits for a stationary ${gesture} gesture to finish`, async () => {
        const fixture = viewportRecoveryFixture();
        const { manager } = fixture;
        manager.saveOrStageCurrentConfig = () => assert.fail('automatic recovery must not save the position');
        fixture.settle();
        const event = {
            button: 0, pointerId: 1, clientX: 1700, clientY: 850,
            touches: [{ clientX: 1700, clientY: 850 }, { clientX: 1740, clientY: 850 }],
            preventDefault() {}, stopPropagation() {},
        };
        if (gesture === 'pointer') manager.startDrag(event);
        else manager.startTouchZoom(event);

        fixture.resize(1280, 720);
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [800, 350]);
        if (gesture === 'pointer') await manager.endDrag(event);
        else await manager.endTouchZoom();
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [570, 320]);
    });
}

for (const outcome of ['failed', 'stale']) {
    test(`viewport recovery survives a ${outcome} reload while the model remains visible`, async () => {
        const fixture = viewportRecoveryFixture();
        const { manager } = fixture;
        fixture.settle();
        let current = true;
        let finishAdapter;
        let failAdapter;
        manager.setupLayeredAdapter = () => new Promise((resolve, reject) => {
            finishAdapter = resolve;
            failAdapter = reject;
        });
        const loading = manager.load(manager.config, { isCurrent: () => current });
        fixture.resize(1280, 720);
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [800, 350]);

        if (outcome === 'failed') {
            failAdapter(new Error('adapter load failed'));
            await assert.rejects(loading, /adapter load failed/);
        } else {
            current = false;
            finishAdapter();
            assert.equal(await loading, false);
        }
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [570, 320]);
        fixture.resize(1024, 640);
        fixture.settle();
        assert.deepEqual(fixture.offsets(), [442, 280]);
    });
}

test('pointer release keeps legacy restoration and dedicated tracked drag completion', async () => {
    for(const tracked of [true,false]) {
        const {manager:m,restarts}=pointerClickFixture();
        if(!tracked)m._trackedPlayback=null;
        else m.layeredMetadata.state_catalog[1].name='drag';
        let restored=0,saved=0;m.restoreStateImage=()=>{restored++};
        m.checkAndSwitchDisplayAfterDrag=async()=>false;m.isDragCompletionCurrent=()=>true;
        m.recordDragHintPointerEdgeRelease=async()=>{};m.snapModelIntoScreen=async()=>{};
        m.saveOrStageCurrentConfig=async()=>{saved++};
        m._dragState={pointerId:7,moved:tracked};
        await m.endDrag({...avatarClickEvent(),pointerId:7});
        assert.equal(restored,tracked?0:1);assert.deepEqual(restarts,tracked?[]:[0]);
        assert.equal(saved,tracked?1:0);
        assert.equal(m._suppressNextClick,tracked);
    }
});


test('full position-only drag preserves tracked idle, emotion and speech while saving the new placement', async () => {
    for(const mode of ['idle','emotion','speech','emotion-expiry']) {
        const {manager:m,restarts}=pointerClickFixture();
        if(mode==='emotion'||mode==='emotion-expiry')m.setEmotion('angry',{durationMs:0});
        m.isSpeaking=mode==='speech';m.lipSyncMouthOpen=0.6;
        restarts.length=0;let saved,placement={scale:0.5,offsetX:10,offsetY:20};
        m.getActivePlacement=()=>placement;
        m.setActiveOffsets=(x,y)=>{placement={...placement,offsetX:x,offsetY:y}};
        m.cancelEdgeSnapAnimation=()=>{};m.beginModelManagerPositionEditing=()=>{};
        m.syncGlobalConfig=()=>{};m.rememberModelCenterPointerOffset=()=>{};
        m.recordDragHintPointerEdgeApproach=async()=>{};
        m.startLayeredAnimationLoop=options=>assert.equal(options.preserveTimeline,true);
        m.checkAndSwitchDisplayAfterDrag=async()=>false;m.isDragCompletionCurrent=()=>true;
        m.recordDragHintPointerEdgeRelease=async()=>{};m.snapModelIntoScreen=async()=>{};
        m.saveOrStageCurrentConfig=async()=>{saved={...placement}};
        m.showTransientImage=()=>{throw Error('position-only drag must not replace body')};
        const down={...avatarClickEvent(),button:0,pointerId:7,clientX:100,clientY:100};
        m.startDrag(down);
        m.moveDrag({...down,clientX:140,clientY:160});
        assert.equal(m._dragState.moved,true);
        if(mode==='emotion-expiry')m.clearEmotion();
        const playback=m._trackedPlayback,start=m.layeredAnimationStart;
        const expectedRestarts=restarts.length;
        await m.endDrag({...down,clientX:140,clientY:160});
        assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
        assert.equal(restarts.length,expectedRestarts);
        assert.deepEqual(saved,{scale:0.5,offsetX:50,offsetY:80});
        assert.equal(m.isSpeaking,mode==='speech');assert.equal(m.lipSyncMouthOpen,0.6);
        assert.equal(m._suppressNextClick,true);
        m.handleClick(down);assert.equal(m._suppressNextClick,false);assert.equal(m.clickTimer,null);
        if(mode==='emotion')m.clearEmotion();
    }
});

test('dedicated tracked drag state still takes over and returns to its home state', async () => {
    const {manager:m,restarts,metadata}=pointerClickFixture();
    metadata.state_catalog[1].name='drag';
    m.showDragImage();assert.equal(m.layeredStateIndex,1);
    assert.equal(m.layeredTransientSlots.at(-1).kind,'drag');
    m.checkAndSwitchDisplayAfterDrag=async()=>false;m.isDragCompletionCurrent=()=>true;
    m.recordDragHintPointerEdgeRelease=async()=>{};m.snapModelIntoScreen=async()=>{};
    m.saveOrStageCurrentConfig=async()=>{};
    m._dragState={pointerId:7,moved:true};
    await m.endDrag({...avatarClickEvent(),pointerId:7});
    assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredTransientSlots.length,0);
    assert.ok(restarts.length>=2);
});
function reviewedFixture(options = {}) {
    const f=fixture(options),m=f.manager;
    m.isLayeredActive=()=>true;
    const clip=(playback='once')=>({duration_ms:2000,playback,width:720,height:960,mouth_crop:[0,0,1,1],mouth_renderer:'viseme_v1',lipsync:true,frames:[{time_ms:0,duration_ms:1000,image:'a.png',x:20,y:25},{time_ms:1000,duration_ms:1000,image:'b.png',x:20,y:25}]});
    const groups = {
        idle: [0, 1], happy: [2, 3], drag: [4], leisure: [5],
        'visit-return': [6], 'visit-leave': [7]
    };
    const names = ['idle', 'idle', 'happy', 'happy', 'drag', 'leisure', 'visit-return', 'visit-leave'];
    m.layeredMetadata = {
        state_count: names.length,
        canvas: { width: 720, height: 960 },
        reviewed_actions: { version: 1, groups },
        state_catalog: names.map((group, state_index) => ({ state_index, group })),
        tracked_animations: {
            0: clip('loop'), 1: clip('loop'), 2: clip(), 3: clip(),
            4: clip(), 5: { ...clip(), lipsync: false }, 6: clip(), 7: clip()
        }
    };
    m.layeredMetadata.tracked_animation=m.layeredMetadata.tracked_animations[0];m.layeredStateIndex=0;
    m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');m.layeredAnimationStart=100;
    m.prepareReviewedEntry=async()=>[{image:{name:'prepared'}}];
    m.reviewedChooseIdle=()=>0; // deterministic default; entry-selection tests choose the other variant explicitly.
    m.setLayeredStateIndex=(index,options)=>{assert.equal(options.reviewedCommit,true);m.layeredStateIndex=index;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');m.seedReviewedEntry(options.reviewedEntries);};
    return f;
}
const flushReviewed=()=>new Promise(resolve=>setImmediate(resolve));

for(const home of [0,2])for(const shared of [true,false])for(const policy of ['persistent','remaining','expired'])for(const ending of ['restore','clear','replace'])test(`lifecycle audit: home=${home} shared=${shared} ${policy} ${ending}`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';
 const click=shared?0:3;m.layeredMetadata.state_catalog[click].name='click';
 m.layeredMetadata.reviewed_actions.groups.happy=[home];m.layeredMetadata.reviewed_actions.groups.angry=[5];
 for(const index of [0,2,3,4,5])m.layeredMetadata.tracked_animations[index].playback='loop';
 const duration=policy==='persistent'?0:policy==='remaining'?5000:150;
 m.setEmotion('happy',{durationMs:duration});await flushReviewed();assert.equal(m.currentEmotion,'happy');
 const deadline=m._reviewedReturnDeadline;m.setSpeaking(true);m.handleClick(avatarClickEvent());await flushReviewed();
 assert.equal(m.layeredStateIndex,click);const body=m._trackedPlayback,clock=m.layeredAnimationStart,slot=body.reviewedSlot;
 assert.equal(slot.kind,'click');assert.equal(m.currentEmotion,'happy','a live home keeps its emotion identity during the transient');assert.equal(m.activeLayeredEmotionIndex,home);
 f.advance(clock+100);
 if(ending==='replace'){
  m.setEmotion('angry',{durationMs:0});await flushReviewed();assert.equal(m.layeredStateIndex,5);assert.equal(m.currentEmotion,'angry');assert.equal(m.activeLayeredEmotionIndex,5);
  m.setSpeaking(false);f.advance(8000);await flushReviewed();m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredStateIndex,5);assert.equal(m.currentEmotion,'angry');return;
 }
 if(ending==='clear'){
  m.clearEmotion();await flushReviewed();assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);
  assert.equal(m._trackedPlayback,body,'clearing an emotion must not hand an active click to ongoing speech');assert.equal(body.reviewedSlot,slot);assert.equal(m.layeredAnimationStart,clock);
 }
 const at=clock+body.data.duration_ms+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();
 const retained=ending==='restore'&&policy!=='expired';
 assert.equal(m.currentEmotion,retained?'happy':null);assert.equal(m.activeLayeredEmotionIndex,retained?home:null);
 assert.equal(m.layeredStateIndex,retained?home:4);assert.ok(!m.layeredSlotStack().some(item=>item.kind==='click'));
 if(retained){assert.equal(m._reviewedReturnDeadline,deadline);assert.equal(m._reviewedHoldLast,policy==='persistent');}
 m.setSpeaking(false);f.advance(at+300);await flushReviewed();m.setSpeaking(true);await flushReviewed();
 assert.equal(m.layeredStateIndex,retained?home:4,'the next utterance must use the restored identity');
 if(retained&&deadline){f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);assert.equal(m.layeredStateIndex,4);}
});

for(const policy of ['persistent','expired','replaced'])test(`lifecycle audit: home validity is checked after delayed click decode (${policy})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.reviewed_actions.groups.angry=[5];
 m.layeredMetadata.state_catalog[0].name='click';for(const index of [0,2,4,5])m.layeredMetadata.tracked_animations[index].playback='loop';
 m.setEmotion('happy',{durationMs:policy==='expired'?150:0});await flushReviewed();m.setSpeaking(true);
 const prepare=m.prepareReviewedEntry;let finish;m.prepareReviewedEntry=index=>index===0?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.handleClick(avatarClickEvent());f.advance(500);
 if(policy==='replaced'){m.setEmotion('angry',{durationMs:0});await flushReviewed();}
 finish([{image:{}}]);await flushReviewed();
 assert.equal(m.currentEmotion,policy==='persistent'?'happy':policy==='replaced'?'angry':null);
 assert.equal(m.activeLayeredEmotionIndex,policy==='persistent'?2:policy==='replaced'?5:null);
 assert.equal(m.layeredStateIndex,policy==='replaced'?5:0);
});

test('lifecycle audit: explicit idle return retires the persistent home without stealing a shared click',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.state_catalog[0].name='click';
 for(const index of [0,2,4])m.layeredMetadata.tracked_animations[index].playback='loop';
 m.setEmotion('happy',{durationMs:0});await flushReviewed();m.setSpeaking(true);m.handleClick(avatarClickEvent());await flushReviewed();const body=m._trackedPlayback,clock=m.layeredAnimationStart;
 m.requestReviewedState(0,{force:true,returnToIdle:true});await flushReviewed();assert.equal(m._trackedPlayback,body);assert.equal(m.currentEmotion,null);assert.equal(m.layeredSlotHomeIndex,0);assert.equal(m._reviewedSlotHomePolicy,null);
 const at=clock+body.data.duration_ms+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();assert.equal(m.layeredStateIndex,4);
 m.setSpeaking(false);f.advance(at+300);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
});

for(const shared of [true,false])for(const playback of ['once','loop'])for(const expiry of ['natural','deadline'])test(`shared click review: ${playback} click owns playback until completion (shared=${shared}, ${expiry})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 const click=shared?0:3;m.layeredMetadata.state_catalog[click].name='click';
 m.layeredMetadata.tracked_animations[4].playback='loop';m.setEmotion('happy',expiry==='deadline'?{durationMs:500}:{});await flushReviewed();assert.equal(m.layeredStateIndex,2);
 m.layeredMetadata.tracked_animations[click].playback=playback;m.setSpeaking(true);
 m.handleClick(avatarClickEvent());const queued=m._reviewedQueued;assert.equal(queued.index,click);
 const expiryAt=m.layeredAnimationStart+(expiry==='deadline'?501:2001);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;
 f.advance(expiryAt);m.reviewedPlaybackTick(expiryAt);await flushReviewed();
 assert.equal(m.layeredStateIndex,click);const body=m._trackedPlayback,clock=m.layeredAnimationStart,token=m._reviewedRequest;
 assert.equal(body.reviewedSlot,queued.options.reviewedSlot);assert.equal(body.reviewedSlot.kind,'click');assert.equal(m.isSpeaking,true);
 f.advance(clock+body.data.duration_ms-1);m.reviewedPlaybackTick(clock+body.data.duration_ms-1);await flushReviewed();
 assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,clock);assert.equal(m._reviewedRequest,token);
 body.lastIndex=body.data.frames.length-1;f.advance(clock+body.data.duration_ms+1);m.reviewedPlaybackTick(clock+body.data.duration_ms+1);await flushReviewed();
 assert.ok(!m.layeredSlotStack().some(slot=>slot.kind==='click'));
 assert.equal(m.layeredStateIndex,4,'ongoing speech resumes once the click and finite home have finished');
 assert.equal(m._trackedPlayback.reviewedSlot.kind,'talking');
 m.setSpeaking(false);f.advance(m.layeredAnimationStart+500);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

for(const playback of ['once','loop'])test(`shared click review: repeating a shared ${playback} click keeps its new clock`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.state_catalog[0].name='click';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy',{durationMs:500});await flushReviewed();assert.equal(m.layeredStateIndex,2);m.layeredMetadata.tracked_animations[0].playback=playback;m.setSpeaking(true);m.handleClick(avatarClickEvent());
 f.advance(601);m.reviewedPlaybackTick(601);await flushReviewed();assert.equal(m.layeredStateIndex,0);
 f.advance(800);m.handleClick(avatarClickEvent());await flushReviewed();assert.equal(m.layeredAnimationStart,800);assert.equal(m._trackedPlayback.reviewedSlot.kind,'click');
 f.advance(1000);m.reviewedPlaybackTick(1000);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredAnimationStart,800);
});

for(const next of ['speech-end','queued-action'])test(`shared click review: committed click yields only at the expected handoff (${next})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.state_catalog[0].name='click';
 m.layeredMetadata.tracked_animations[4].playback='loop';m.setEmotion('happy',{durationMs:500});await flushReviewed();m.setSpeaking(true);m.handleClick(avatarClickEvent());
 f.advance(601);m.reviewedPlaybackTick(601);await flushReviewed();const body=m._trackedPlayback,clock=m.layeredAnimationStart;assert.equal(body.reviewedSlot.kind,'click');
 f.advance(800);
 if(next==='speech-end')m.setSpeaking(false);
 else {body.data.playback='once';m.layeredMetadata.tracked_animations[5].playback='loop';m.playLayeredAnimation(6);assert.equal(m._reviewedQueued.index,5);}
 f.advance(1000);m.reviewedPlaybackTick(1000);await flushReviewed();assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,clock);
 body.lastIndex=body.data.frames.length-1;f.advance(clock+body.data.duration_ms+1);m.reviewedPlaybackTick(clock+body.data.duration_ms+1);await flushReviewed();
 assert.equal(m.layeredStateIndex,next==='speech-end'?0:5);assert.ok(!m.layeredSlotStack().some(slot=>slot.kind==='click'));
});

for(const playback of ['once','loop'])test(`shared click review: already-idle return does not steal an owned ${playback} click`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.state_catalog[0].name='click';
 m.layeredMetadata.tracked_animations[4].playback='loop';m.setEmotion('happy',{durationMs:500});await flushReviewed();m.layeredMetadata.tracked_animations[0].playback=playback;
 m.setSpeaking(true);m.handleClick(avatarClickEvent());f.advance(601);m.reviewedPlaybackTick(601);await flushReviewed();const body=m._trackedPlayback,clock=m.layeredAnimationStart,slot=body.reviewedSlot;
 m.requestReviewedState(0,{force:true,returnToIdle:true});await flushReviewed();
 assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,clock);assert.equal(body.reviewedSlot,slot);assert.equal(slot.kind,'click');assert.equal(m.layeredStateIndex,0);
});

test('shared click review: a released stale slot does not block ordinary idle speech recovery',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.tracked_animations[4].playback='loop';
 m._trackedPlayback.reviewedSlot={kind:'click',index:0};m.isSpeaking=true;
 m.requestReviewedState(0,{force:true,returnToIdle:true});await flushReviewed();
 assert.equal(m.layeredStateIndex,4);assert.equal(m._trackedPlayback.reviewedSlot.kind,'talking');
});

for(const [name,start,end,overlap,elapsed,expected] of [
 ['cropped-tail',0,1910,0,1900,[20,0,1,2,3,4]],
 ['natural-end',0,2000,0,1900,[20,0,1,2,3,4]],
 ['cropped-head-and-tail',100,1910,0,1800,[20,2,3,4,5,6]],
 ['crossfade-head-boundaries',0,1910,120,1660,[18,18,0,19,0,19,1,19,2,20,2]],
])test(`review four: prefetch follows actual sample boundaries (${name})`,t=>{
 const f=closureFixture(t),m=f.m,p=m._trackedPlayback;let at=0;
 p.data={...p.data,duration_ms:2000,playback:'loop',loop:{start_ms:start,end_ms:end,crossfade_ms:overlap},
  frames:[50,50,...Array(19).fill(100)].map((duration_ms,i)=>{const frame={time_ms:at,duration_ms,image:`frame-${i}.png`,x:20,y:25};at+=duration_ms;return frame;})};
 const calls=[];m.requestTrackedFrame=index=>calls.push(index);m.reviewedPlaybackTick=()=>{};
 m.layeredAnimationStart=100;m.drawTrackedPlayback(f.context,100+elapsed);
 assert.deepEqual(calls,expected);
});

for(const [limits,expected] of [
 [{min:8,max:6},{min:0.1,max:5}],
 [{min:0.04,max:0.02},{min:0.1,max:5}],
 [{min:0.2,max:2},{min:0.2,max:2}],
 [{min:0.2},{min:0.2,max:5}],
 [{max:0.6},{min:0.1,max:0.6}],
 [{min:NaN,max:0.6},{min:0.1,max:0.6}],
])test(`review four: scale policy validates raw endpoint order (${JSON.stringify(limits)})`,()=>{
 const {manager:m,metadata}=fixture();m.layeredMetadata=metadata;metadata.scale_limits=limits;
 assert.deepEqual(JSON.parse(JSON.stringify(m.getModelScaleLimits())),expected);
 if(limits.min>limits.max){m.setActiveScale(5);m.setActiveScale(4);assert.equal(m.config.scale,4);}
});

for(const playback of ['loop','once'])test(`review four: clearing emotion preserves ${playback} click until completion`,async t=>{
 const f=closureFixture(t),m=f.m;
 m.layeredMetadata.state_catalog[3].name='click';m.layeredMetadata.tracked_animations[2].playback='loop';m.layeredMetadata.tracked_animations[3].playback=playback;
 m.requestReviewedState(2,{emotion:'happy',returnToDefaultAfterMs:0});await flushReviewed();
 m.handleClick(avatarClickEvent());await flushReviewed();assert.equal(m.layeredStateIndex,3);
 const slot=m.layeredSlotStack().at(-1),body=m._trackedPlayback,start=m.layeredAnimationStart;
 f.advance(start+100);
 m.clearEmotion();await flushReviewed();
 assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);assert.equal(m._reviewedSlotHomePolicy,null);
 assert.equal(m.layeredStateIndex,3);assert.equal(m.layeredSlotStack().at(-1),slot);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);
 f.advance(start+body.data.duration_ms-1);m.reviewedPlaybackTick(start+body.data.duration_ms-1);await flushReviewed();assert.equal(m.layeredStateIndex,3);
 body.lastIndex=body.data.frames.length-1;f.advance(start+body.data.duration_ms+1);m.reviewedPlaybackTick(start+body.data.duration_ms+1);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredSlotStack().length,0);assert.equal(m.currentEmotion,null);
});

test('review four: clearing emotion without a transient slot still returns directly to idle',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[2].playback='loop';
 m.requestReviewedState(2,{emotion:'happy',returnToDefaultAfterMs:0});await flushReviewed();m.clearEmotion();await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
});

test('reviewed entry starts only after decode and latest request wins',async()=>{
    const {manager:m}=reviewedFixture();let resolve;const delayed=new Promise(r=>{resolve=r});m.prepareReviewedEntry=index=>index===2?delayed:Promise.resolve([{image:{name:'latest'}}]);
    m.requestReviewedState(2);assert.equal(m.layeredStateIndex,0);m.requestReviewedState(3);await flushReviewed();assert.equal(m.layeredStateIndex,3);
    resolve([{image:{name:'stale'}}]);await flushReviewed();assert.equal(m.layeredStateIndex,3);assert.equal(m._trackedPlayback.cache.get(0).name,'latest');
});
test('reviewed queued action waits for recovery and actual last frame',async()=>{
    const {manager:m,advance}=reviewedFixture();m.requestReviewedState(2);await flushReviewed();m.requestReviewedState(3);assert.equal(m._reviewedQueued.index,3);
    advance(2200);m.reviewedPlaybackTick(2200);await flushReviewed();assert.equal(m.layeredStateIndex,2);
    m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);await flushReviewed();assert.equal(m.layeredStateIndex,3);
});
test('reviewed duplicate state preserves phase and stale model decode cannot commit',async()=>{
    const {manager:m}=reviewedFixture();const old=m._trackedPlayback;m.requestReviewedState(0);await flushReviewed();assert.equal(m._trackedPlayback,old);
    let resolve;m.prepareReviewedEntry=()=>new Promise(r=>{resolve=r});m.requestReviewedState(2);m.layeredMetadata={};resolve([]);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
test('reviewed variants avoid immediate repeat and use only configured states',()=>{
    const {manager:m}=reviewedFixture();for(let i=0;i<30;i++){const prev=m._reviewedLast?.happy,n=m.reviewedPick('happy');assert([2,3].includes(n));if(prev!==undefined)assert.notEqual(n,prev)}assert.equal(m.reviewedPick('absent'),null);
});
test('reviewed guest visit animations require a matched real departure and deduplicate',()=>{
    const {manager:m}=reviewedFixture(),calls=[];m.requestReviewedState=(n)=>{calls.push(n);return true};
    assert.equal(m.handleReviewedVisit({side:'guest',action:'ended',visit_id:'v1'}),false);
    assert.equal(m.handleReviewedVisit({side:'host',action:'departed',visit_id:'v1'}),false);
    assert.equal(m.handleReviewedVisit({side:'guest',action:'departed',visit_id:'v1',recovery:true}),false);
    for(const action of ['pending','started','cancelled'])assert.equal(m.handleReviewedVisit({side:'guest',action,visit_id:'v1'}),false);
    m.handleReviewedVisit({side:'guest',action:'departed',visit_id:'v1'});m.handleReviewedVisit({side:'guest',action:'departed',visit_id:'v1'});m.handleReviewedVisit({side:'guest',action:'ended',visit_id:'wrong'});assert.deepEqual(calls,[7]);
    m.handleReviewedVisit({side:'guest',action:'ended',visit_id:'v1'});m.handleReviewedVisit({side:'guest',action:'ended',visit_id:'v1'});assert.deepEqual(calls,[7,6]);
});
test('committed reviewed leisure yields to speech and legacy data has identity perspective',async()=>{
    const {manager:m,context,window}=reviewedFixture();window.getReviewedPNGTuberActivity=()=>({proactiveEnabled:false,owner:true,busy:false});
    m.requestReviewedState(5,{source:'reviewed-leisure'});await flushReviewed();assert.equal(m.layeredStateIndex,5);
    m.isSpeaking=true;m.reviewedPlaybackTick(200);await flushReviewed();assert.equal(m.layeredStateIndex,0);
    const calls=[];const ctx=new Proxy({},{get:(_,k)=>(...args)=>calls.push([k,...args]),set:()=>true});m._trackedViseme='a';m.drawTrackedVectorMouth(ctx,{x:20,y:25},.8);assert.equal(calls.some(x=>x[0]==='transform'),false);
    for(const amount of [0,.8]){calls.length=0;m.drawTrackedVectorMouth(ctx,{x:20,y:25,mouth_rotation:.1,mouth_perspective:{scale_x:.9,scale_y:.85,shear:.02}},amount);assert(calls.some(x=>x[0]==='transform'));assert.equal(calls.filter(x=>x[0]==='save').length,calls.filter(x=>x[0]==='restore').length)}
});
test('reviewed leisure requires owner, explicit proactive OFF and 30 continuous eligible seconds',()=>{
    const f=reviewedFixture(),m=f.manager,calls=[];m._trackedPlayback.data.duration_ms=999999;
    let activity={proactiveEnabled:true,owner:true,busy:false};f.window.getReviewedPNGTuberActivity=()=>activity;m.requestReviewedState=(index)=>{calls.push(index);return true};
    m.reviewedPlaybackTick(100);m.reviewedPlaybackTick(40000);assert.deepEqual(calls,[]);
    activity.proactiveEnabled=false;activity.owner=false;m.reviewedPlaybackTick(41000);m.reviewedPlaybackTick(80000);assert.deepEqual(calls,[]);
    activity.owner=true;m.reviewedPlaybackTick(81000);m.reviewedPlaybackTick(110999);assert.deepEqual(calls,[]);m.reviewedPlaybackTick(111000);assert.deepEqual(calls,[5]);
    m._reviewedIdleSince=100;activity.busy=true;m.reviewedPlaybackTick(112000);assert.equal(m._reviewedIdleSince,null);
});
test('reviewed drag schedules once without click slot and idle keeps its leisure elapsed time',async()=>{
    const f=reviewedFixture(),m=f.manager;let calls=[];m.requestReviewedState=(index,options)=>{calls.push([index,options.source]);return true};m.showDragImage();assert.deepEqual(calls,[[4,'reviewed-drag']]);
    const g=reviewedFixture(),n=g.manager;g.window.getReviewedPNGTuberActivity=()=>({proactiveEnabled:false,owner:true,busy:false});n._reviewedIdleSince=100;n._reviewedLast={idle:0};for(let i=0;i<2;i++)n.reviewedIdleResources(1).cache.set(i,{name:'warm'});n.reviewedPlaybackTick(4200);await flushReviewed();assert.equal(n.layeredStateIndex,0);assert.equal(n._reviewedIdleSince,100);
});


test('reviewed idle retains all 56 decoded body/plate pairs across loops and state reentry', async()=>{
    const {manager:m,images}=reviewedFixture();
    const frames=Array.from({length:56},(_,i)=>({time_ms:i*40,duration_ms:40,image:`idle/${i}.png`,x:20,y:25,mouth_patch:{image:`plate/${i}.png`}}));
    const data={...m.layeredMetadata.tracked_animations[0],frames,duration_ms:2240,speech_mouth_patches:true};
    m.layeredMetadata.tracked_animations[0]=data;m.layeredMetadata.tracked_animation=data;m._reviewedIdleMetadata=null;
    m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');
    for(let i=0;i<56;i++){
        const before=images.length;m.requestTrackedFrame(i);
        for(const image of images.slice(before))image.onload();
        await flushReviewed();
    }
    assert.equal(m._trackedPlayback.cache.size,56);assert.equal(m._trackedPlayback.mouthPatches.size,56);
    const loaded=images.length,cache=m._trackedPlayback.cache;
    for(let cycle=0;cycle<10;cycle++)for(let i=0;i<56;i++)m.requestTrackedFrame(i);
    assert.equal(images.length,loaded,'ten further loops must not create or decode new images');
    m.layeredStateIndex=2;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');
    m.layeredStateIndex=0;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');
    assert.equal(m._trackedPlayback.cache,cache);assert.equal(m._trackedPlayback.mouthPatches.size,56);
    m.requestTrackedFrame(0);assert.equal(images.length,loaded,'return from emotion reuses the idle entry');
});

test('reviewed idle loader deduplicates pending decode and does not publish into a replacement model',async()=>{
    const {manager:m,images}=reviewedFixture();
    const resource=m.reviewedIdleResources(0);
    const first=m.loadReviewedIdleFrame(resource,0,'/meta.json');
    assert.equal(m.loadReviewedIdleFrame(resource,0,'/meta.json'),first);
    const image=images.at(-1),next={...m.layeredMetadata};
    m.layeredMetadata=next;m.initializeTrackedPlayback(next,'/replacement.json');
    image.onload();await first;
    assert.equal(resource.cache.size,0);assert.equal(m._trackedPlayback.cache.size,0);
    assert.notEqual(m._trackedPlayback.idleResource,resource);
});

test('reviewed idle never rotates variants automatically even when the other clip is fully warm',async()=>{
    const {manager:m}=reviewedFixture();m.warmReviewedIdle=()=>{};
    const next=m.reviewedIdleResources(1);next.cache.set(0,{name:'first'});
    m.reviewedPlaybackTick(4100);await flushReviewed();assert.equal(m.layeredStateIndex,0,'partial entry cannot replace the running idle');
    next.cache.set(1,{name:'last'});
    m.reviewedPlaybackTick(4500);await flushReviewed();assert.equal(m.layeredStateIndex,0,'ready midway through a loop must wait');
    m.reviewedPlaybackTick(6100);await flushReviewed();assert.equal(m.layeredStateIndex,0);
    m.reviewedPlaybackTick(200100);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('reviewed idle cache stays within its reservation budget and one-shot clips keep legacy cache policy',()=>{
    const {manager:m}=reviewedFixture();
    assert.equal(m.reviewedIdleResources(2),null);
    m.layeredMetadata.tracked_animations[1]={...m.layeredMetadata.tracked_animations[1],width:7600,height:7600};
    assert.equal(m.reviewedIdleResources(1),null,'oversized decoded clips must fall back instead of exceeding 432 MiB');
    assert.ok([...m._reviewedIdleResources.values()].reduce((n,r)=>n+r.bytes,0)<=432*1024*1024);
    m.layeredMetadata.reviewed_actions.version=0;assert.equal(m.reviewedIdleResources(0),null);
});


test('reviewed completed action chooses another idle once and clears emotion on either idle index',async()=>{
    const {manager:m,advance}=reviewedFixture();let choices=0;m.reviewedChooseIdle=()=>{choices++;return 1};
    m.requestReviewedState(2);await flushReviewed();m.currentEmotion='happy';m.activeLayeredEmotionIndex=2;
    m._trackedPlayback.lastIndex=1;advance(2200);m.reviewedPlaybackTick(2200);await flushReviewed();
    assert.equal(m.layeredStateIndex,1);assert.equal(choices,1);assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);
    const clock=m.layeredAnimationStart,playback=m._trackedPlayback;
    for(const source of ['speech-cleanup','emotion-clear','api'])m.requestReviewedState(0,{source,force:true,returnToIdle:true});
    await flushReviewed();assert.equal(m.layeredStateIndex,1);assert.equal(choices,1);assert.equal(m.layeredAnimationStart,clock);assert.equal(m._trackedPlayback,playback);
});

test('reviewed queued return retains its sampled idle rather than sampling twice at recovery',async()=>{
    const {manager:m,advance}=reviewedFixture();let choices=0;m.reviewedChooseIdle=()=>{choices++;return 1};
    m.requestReviewedState(2);await flushReviewed();m.requestReviewedState(0,{source:'emotion-clear',returnToIdle:true});
    assert.equal(m._reviewedQueued.index,1);assert.equal(choices,1);assert.equal(m.layeredStateIndex,2);
    m._trackedPlayback.lastIndex=1;advance(2200);m.reviewedPlaybackTick(2200);await flushReviewed();
    assert.equal(m.layeredStateIndex,1);assert.equal(choices,1);
});

test('reviewed idle entry permits repeating the same variant and uses only loop states',()=>{
    const {manager:m}=reviewedFixture();delete m.reviewedChooseIdle;
    m.layeredMetadata.reviewed_actions.groups.idle=[1,2]; // 2 is one-shot, never an idle choice.
    m._reviewedLast={idle:1};for(let i=0;i<10;i++)assert.equal(m.reviewedChooseIdle(),1);
    m.layeredMetadata.reviewed_actions.groups.idle=[0];assert.equal(m.reviewedChooseIdle(),0);
});

test('reviewed redundant idle cancels a pending emotion decode without restarting the visible loop',async()=>{
    const {manager:m}=reviewedFixture();let resolve;m.prepareReviewedEntry=()=>new Promise(r=>{resolve=r});
    const visible=m._trackedPlayback,clock=m.layeredAnimationStart;m.requestReviewedState(2);m.requestReviewedState(0);
    resolve([{image:{name:'stale'}}]);await flushReviewed();assert.equal(m._trackedPlayback,visible);assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredAnimationStart,clock);assert.equal(m._reviewedPreparing,false);
});

test('reviewed loop overlap retains source resolution and applies the same canvas scale as ordinary frames',()=>{
 const {manager:m}=reviewedFixture();m.layeredMetadata.canvas={width:576,height:768};m.reviewedPlaybackTick=()=>{};
 const playback=m._trackedPlayback;playback.data.loop={crossfade_ms:200};playback.cache.set(0,{name:'a'});playback.cache.set(1,{name:'b'});
 const scratch={width:0,height:0,getContext:()=>new Proxy({},{get:()=>()=>{}})};playback.mixCanvas=scratch;m.drawTrackedMouth=()=>{};
 const calls=[];const ctx=new Proxy({},{get:(_,key)=>(...args)=>calls.push([key,...args]),set:()=>true});
 m.drawTrackedPlayback(ctx,1750);assert.equal(scratch.width,720);assert.equal(scratch.height,960);assert(calls.some(c=>c[0]==='scale'&&c[1]===.8&&c[2]===.8));
 m.hasReviewedActions=()=>false;calls.length=0;m.drawTrackedPlayback(ctx,1760);assert.equal(scratch.width,720);assert.equal(scratch.height,960);assert(calls.some(c=>c[0]==='scale'&&c[1]===.8&&c[2]===.8));
});

test('reviewed paused playback rejects API and direct state requests without loading entries',()=>{
 const {manager:m}=reviewedFixture();let loads=0;m.prepareReviewedEntry=async()=>{loads++;return[]};m._renderingPaused=true;
 assert.equal(m.playLayeredAnimation(3),false);assert.equal(m.requestReviewedState(2),false);assert.equal(loads,0);assert.equal(m.layeredStateIndex,0);
});

test('reviewed pause during entry decode cancels the stale commit even after resume',async()=>{
 const {manager:m}=reviewedFixture();let resolve;m.prepareReviewedEntry=()=>new Promise(r=>{resolve=r});
 m.clearLayeredTimers=m.clearLayeredTransientSlot=m.stopSpeakingBounceAnimation=()=>{};
 const visible=m._trackedPlayback,clock=m.layeredAnimationStart;m.requestReviewedState(2);m.pauseRendering();m._renderingPaused=false;
 resolve([]);await flushReviewed();assert.equal(m._trackedPlayback,visible);assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredAnimationStart,clock);assert.equal(m._reviewedPreparing,false);
});


// Integration regressions intentionally retain the real commit and animation-loop methods.
function realReviewedFixture(options = {}) {
    const f = reviewedFixture(options), m = f.manager;
    delete m.setLayeredStateIndex;
    delete m.setState;
    m.drawLayeredState = () => {};
    m.ensureContainer = () => {};
    m.applyTransform = () => {};
    m.updateLockIconPosition = () => {};
    m.startLayeredBreathingLoop = () => {};
    m.stopSpeakingMouthAnimation = () => { m.isSpeaking = false; };
    m.detachLayeredHotkeys = m.detachLayeredPlayEvent = m.detachLayeredPointerTracking = () => {};
    return f;
}

test('real reviewed commit initializes, seeds and starts the selected timeline', async () => {
    const { manager: m, callbacks } = realReviewedFixture();
    m.requestReviewedState(2, { emotion: 'happy' });
    assert.equal(m.currentEmotion, null);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    assert.equal(m._trackedPlayback.data, m.layeredMetadata.tracked_animations[2]);
    assert.equal(m._trackedPlayback.cache.get(0).name, 'prepared');
    assert.equal(m.currentEmotion, 'happy');
    assert.ok(callbacks.has(m.layeredAnimationFrame));
    m.clearLayeredTimers();
});

test('speech completion through real setState preserves idle and return-action clocks', async () => {
    for (const index of [0, 1, 2, 6]) {
        const { manager: m, advance } = realReviewedFixture();
        if (index) {
            if (index === 6) {
                m._reviewedVisit = 'speech-clock';
                m.handleReviewedVisit({ action: 'ended', visit_id: 'speech-clock', side: 'guest' });
            } else m.requestReviewedState(index, { reviewedIdleEntry: index === 1, force: true });
            await flushReviewed();
        }
        m.layeredAnimationStart = 123;
        advance(900);
        m.setSpeaking(false);
        await new Promise(resolve => setTimeout(resolve, 180));
        assert.equal(m.layeredAnimationStart, 123, `state ${index} rewound`);
        assert.equal(m.layeredStateIndex, index);
        m.clearLayeredTimers();
    }
});

test('hidden pending entry never commits or restarts the real loop', async () => {
    const { manager: m } = realReviewedFixture();
    let resolve;
    m.prepareReviewedEntry = () => new Promise(r => { resolve = r; });
    m.requestReviewedState(2);
    m.hide();
    resolve([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m.layeredAnimationFrame, null);
    assert.equal(m._reviewedPreparing, false);
    assert.equal(m.requestReviewedState(3), false);
});

test('leisure eligibility is checked after pending entry decoding, without an event', async () => {
    for (const change of ['speech', 'proactive', 'busy', 'owner', 'drag', 'zoom', 'visit', 'emotion']) {
        const { manager: m, window } = realReviewedFixture();
        const activity = { proactiveEnabled: false, owner: true, busy: false };
        window.getReviewedPNGTuberActivity = () => activity;
        let resolve, events = 0;
        window.dispatchEvent = () => { events++; };
        m.prepareReviewedEntry = () => new Promise(r => { resolve = r; });
        m.requestReviewedState(5, { source: 'reviewed-leisure' });
        if (change === 'speech') m.isSpeaking = true;
        if (change === 'proactive') activity.proactiveEnabled = true;
        if (change === 'busy') activity.busy = true;
        if (change === 'owner') activity.owner = false;
        if (change === 'drag') m._dragState = {};
        if (change === 'zoom') m._touchZoomState = {};
        if (change === 'visit') m._reviewedVisit = 'a';
        if (change === 'emotion') m.currentEmotion = 'happy';
        resolve([{ image: {} }]);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, 0, change);
        assert.equal(events, 0, change);
        assert.equal(m._reviewedPreparing, false, change);
    }
});

test('a queued entry retries transient failure and consumes the queue only on success', async () => {
    const { manager: m, advance } = realReviewedFixture();
    m.requestReviewedState(2);
    await flushReviewed();
    m.requestReviewedState(3);
    let attempts = 0;
    m.prepareReviewedEntry = async () => {
        if (++attempts === 1) throw Error('temporary');
        return [{ image: { name: 'recovered' } }];
    };
    m._trackedPlayback.lastIndex = 1;
    advance(2200);
    m.reviewedPlaybackTick(2200);
    await flushReviewed();
    assert.equal(m._reviewedQueued.index, 3);
    for (let t = 2201; t < 2400; t++) m.reviewedPlaybackTick(t);
    assert.equal(attempts, 1);
    advance(2500);
    m.reviewedPlaybackTick(2500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    assert.equal(m._reviewedQueued, null);
    assert.equal(m._trackedPlayback.cache.get(0).name, 'recovered');
    m.clearLayeredTimers();
});

test('permanent entry failure uses bounded delayed idle recovery instead of per-frame retries', async t => {
    const { manager: m, advance } = realReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();m._trackedPlayback.lastIndex=1;
    let attempts=0;m.prepareReviewedEntry=async()=>{attempts++;throw Error('offline')};
    for(const time of [2200,2500,3100,4200,4500,5100]) {advance(time);m.reviewedPlaybackTick(time);await flushReviewed();}
    const count=attempts;assert.ok(m._reviewedRecovery);
    for(let time=5101;time<5350;time++)m.reviewedPlaybackTick(time);
    await flushReviewed();assert.equal(attempts,count);
    advance(5350);m.reviewedPlaybackTick(5350);await flushReviewed();assert.equal(attempts,count+1);
});

test('frame retries back off and only terminal final-frame failure releases the action', async () => {
    const { manager: m, images, advance } = realReviewedFixture();
    m.requestReviewedState(2);
    await flushReviewed();
    for (const time of [100, 400, 1000]) {
        advance(time);
        m.requestTrackedFrame(1);
        images.at(-1).onerror();
        await flushReviewed();
        if (time < 1000) {
            assert.equal(m._trackedPlayback.failed.has(1), false);
            const before = images.length;
            m.requestTrackedFrame(1);
            assert.equal(images.length, before);
        }
    }
    assert.equal(m._trackedPlayback.failed.has(1), true);
    m.requestReviewedState(3);
    advance(2200);
    m.reviewedPlaybackTick(2200);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    m.clearLayeredTimers();
});

test('explicit zero holds the final frame but does not block the next valid request', async () => {
    const { manager: m, advance } = realReviewedFixture();
    m.playLayeredAnimation(3, { returnToDefaultAfterMs: 0 }); // numeric target is one-based.
    await flushReviewed();
    m._trackedPlayback.lastIndex = 1;
    advance(2500);
    m.reviewedPlaybackTick(2500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    assert.equal(m._reviewedHoldLast, true);
    m.requestReviewedState(3);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    m.clearLayeredTimers();
});

test('failed or paused emotion requests never publish a ghost emotion', async () => {
    const { manager: m } = realReviewedFixture();
    m.prepareReviewedEntry = async () => { throw Error('offline'); };
    m.setLayeredEmotion('happy');
    await flushReviewed();
    assert.equal(m.currentEmotion, null);
    m.pauseRendering();
    assert.equal(m.setLayeredEmotion('happy'), false);
    assert.equal(m.currentEmotion, null);
});

test('metadata validation rejects an invalid unselected clip before the current index changes', () => {
    const { manager: m } = realReviewedFixture();
    m.layeredMetadata.tracked_animations[3].duration_ms = -1;
    assert.throws(() => m.validateReviewedMetadata(m.layeredMetadata), /invalid tracked/);
    assert.throws(() => m.setLayeredStateIndex(3, { reviewedCommit: true }), /invalid tracked/);
    assert.equal(m.layeredStateIndex, 0);
});

test('all production reviewed tracks and groups pass the real runtime validator', t => {
    const { manager: m } = fixture();
    const directory = process.env.NEKO_YUI_RESOURCE_DIR;
    if (!directory) { t.skip('Optional asset release validation: set NEKO_YUI_RESOURCE_DIR to an installed resource directory'); return; }
    const metadata = JSON.parse(fs.readFileSync(path.join(directory, 'metadata.actions.json'), 'utf8'));
    m.validateReviewedMetadata(metadata);
    assert.equal(Object.keys(metadata.tracked_animations).length, 23);
    metadata.reviewed_actions.groups.happy.push(999);
    assert.throws(() => m.validateReviewedMetadata(metadata), /invalid reviewed group/);
});

test('Alt+1 skips visit-only states for reviewed models and retains legacy cycling', () => {
    const { manager: m } = realReviewedFixture();
    m.layeredStateIndex = 5;
    let selected;
    m.setLayeredStateIndex = index => { selected = index; return true; };
    m.cycleLayeredState();
    assert.equal(selected, 0);
    delete m.layeredMetadata.reviewed_actions;
    m.cycleLayeredState();
    assert.equal(selected, 6);
});

test('recovered visit cleanup clears only its own marker without playing a return action', () => {
    const { manager: m } = realReviewedFixture();
    m._reviewedVisit = 'a';
    let requests = 0;
    m.requestReviewedState = () => { requests++; };
    m.handleReviewedVisit({ action: 'ended', visit_id: 'b', side: 'guest', recovery: true });
    assert.equal(m._reviewedVisit, 'a');
    m.handleReviewedVisit({ action: 'ended', visit_id: 'a', side: 'guest', recovery: true });
    assert.equal(m._reviewedVisit, null);
    assert.equal(requests, 0);
});

test('prewarm keeps its batch lock until both workers exit after one failure', async () => {
    const { manager: m } = realReviewedFixture();
    let calls = 0, finish;
    const pending = new Promise(resolve => { finish = resolve; });
    m.loadReviewedIdleFrame = () => ++calls === 1 ? Promise.reject(Error('decode')) : pending;
    m.warmReviewedIdle(0);
    const resource = m.reviewedIdleResources(0), batch = resource.warming;
    await flushReviewed();
    assert.equal(resource.warming, batch);
    m.warmReviewedIdle(0);
    assert.equal(calls, 2);
    m.pauseRendering();
    finish({ image: {} });
    await batch;
    assert.equal(resource.warming, null);
    assert.equal(calls, 2);
});

test('dispose releases decoded-entry promises and snapshots, cancelling late commits', async () => {
    const { manager: m } = realReviewedFixture();
    m.detachSpeechListeners = m.detachDragListeners = () => {};
    m._reviewedEntries = new Map([[0, Promise.resolve([{ image: {} }])]]);
    m._reviewedTransition = { snapshot: {} };
    let finish;
    m.prepareReviewedEntry = () => new Promise(resolve => { finish = resolve; });
    m.requestReviewedState(2);
    m.dispose();
    finish([{ image: {} }]);
    await flushReviewed();
    assert.equal(m._reviewedEntries.size, 0);
    assert.equal(m._reviewedTransition, null);
    assert.equal(m._reviewedSessionMetadata, null);
    assert.equal(m._trackedPlayback, null);
});

test('quiet reviewed idle uses the low-rate driver while speech and transitions remain full-rate', () => {
    const { manager: m } = realReviewedFixture();
    assert.equal(m._layeredAnimationNeedsFullRate(300), false);
    m.isSpeaking = true;
    assert.equal(m._layeredAnimationNeedsFullRate(300), true);
    m.isSpeaking = false;
    m._reviewedTransition = { at: 300 };
    assert.equal(m._layeredAnimationNeedsFullRate(320), true);
    m._reviewedTransition = null;
    m._trackedPlayback.data.loop = { crossfade_ms: 100 };
    assert.equal(m._layeredAnimationNeedsFullRate(1950), true);
});


test('hide/show resumes the selected pose without counting hidden time or replaying', async () => {
    const { manager: m, advance } = realReviewedFixture();
    m.container = { classList: { add() {}, remove() {} }, style: {} };
    m.startLayeredBlinkLoop = m.attachLayeredHotkeys = m.attachLayeredPlayEvent = m.attachLayeredPointerTracking = () => {};
    m.layeredAnimationStart = 100;
    advance(1100);
    m.hide();
    advance(5100);
    m.show();
    assert.equal(5100 - m.layeredAnimationStart, 1000);
    m.clearLayeredTimers();
});

test('typing during leisure decode cancels it and typing during playback interrupts it', async () => {
    const { manager: m, window } = realReviewedFixture();
    const activity = { proactiveEnabled: false, owner: true, busy: false, inputAt: 0 };
    window.getReviewedPNGTuberActivity = () => activity;
    let finish;
    m.prepareReviewedEntry = () => new Promise(resolve => { finish = resolve; });
    m.requestReviewedState(5, { source: 'reviewed-leisure' });
    activity.inputAt = 1000;
    finish([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    m.prepareReviewedEntry = async () => [{ image: {} }];
    m.requestReviewedState(5, { source: 'reviewed-leisure' });
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 5);
    activity.inputAt = 1200;
    m.reviewedPlaybackTick(1500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    m.clearLayeredTimers();
});


function visitBridgeFixture(throws = false) {
    const sandbox = {};
    vm.runInNewContext(fs.readFileSync(path.join(__dirname, '../../static/visit/parent-bridge.js'), 'utf8'), sandbox);
    const messages = [];
    const listeners = {};
    const window = {
        location: { origin: 'http://localhost' }, performance: { now: () => 10 },
        addEventListener(type, fn) { (listeners[type] ||= []).push(fn); }, dispatchEvent() {}, console: { warn() {} },
        setTimeout: () => 1, clearTimeout() {}, setInterval: () => 1, clearInterval() {},
        pngtuberManager: { handleReviewedVisit(msg) { messages.push(msg); if (throws) throw Error('animation failed'); } }
    };
    const document = { getElementById: () => null, querySelector: () => null,
        body: { appendChild() {}, classList: { contains: () => false } },
        createElement: () => ({ style: {}, setAttribute() {}, remove() {} }) };
    const bridge = sandbox.NekoVisitParentBridge.createParentBridge({ window, document });
    const frame = { contentWindow: { postMessage() {} }, style: {}, remove() {} };
    Object.assign(bridge._state, { visitId: 'a', side: 'guest', phase: 'active', frame });
    return { bridge, frame, messages, window, listeners };
}

test('real parent normal-close fallback notifies once and completes bridge teardown', () => {
    const { bridge, frame, messages } = visitBridgeFixture();
    bridge._onFrameMessage({ source: frame.contentWindow, origin: 'http://localhost', data: { t: 'closed', code: 1000 } });
    assert.equal(messages.length, 1);
    assert.equal(messages[0].action, 'ended');
    assert.equal(messages[0].visit_id, 'a');
    assert.equal(bridge._state.frame, null);
    bridge.onStateChange({ type: 'visit_state_change', action: 'ended', visit_id: 'a', side: 'guest' });
    assert.equal(messages.length, 1);
});

test('a throwing model cannot block real parent ended-event teardown', () => {
    const { bridge, messages } = visitBridgeFixture(true);
    bridge.onStateChange({ type: 'visit_state_change', action: 'ended', visit_id: 'a', side: 'guest' });
    assert.equal(messages.length, 1);
    assert.equal(bridge._state.frame, null);
    assert.equal(bridge._state.phase, null);
});


test('a positive explicit API return delay is honored even before the clip ends', async () => {
    const { manager: m, advance } = realReviewedFixture({ fakeTimers: true });
    m.requestReviewedState(2, { returnToDefaultAfterMs: 40 });
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(139);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(140);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    m.clearLayeredTimers();
});


test('a permanently unavailable final mouth plate cannot deadlock the body queue', async () => {
    const { manager: m, images, advance } = realReviewedFixture();
    m.requestReviewedState(2);
    await flushReviewed();
    const data = m._trackedPlayback.data;
    data.speech_mouth_patches = true;
    data.frames[1].mouth_patch = { image: 'plate.png' };
    for (const time of [100, 400, 1000]) {
        advance(time);
        const offset = images.length;
        m.requestTrackedFrame(1);
        images[offset].onerror(); // plate
        images[offset + 1].onload(); // body decodes but is not published without its plate
        await flushReviewed();
        assert.equal(m._trackedPlayback.cache.has(1), false);
    }
    assert.equal(m._trackedPlayback.failed.has(1), true);
    m.requestReviewedState(3);
    advance(2200);
    m.reviewedPlaybackTick(2200);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    m.clearLayeredTimers();
});

test('a transient frame error can recover without resetting the action clock', async () => {
    const { manager: m, images, advance } = realReviewedFixture();
    m.requestReviewedState(2);
    await flushReviewed();
    const start = m.layeredAnimationStart;
    m.requestTrackedFrame(1);
    images.at(-1).onerror();
    await flushReviewed();
    advance(400);
    m.requestTrackedFrame(1);
    images.at(-1).onload();
    await flushReviewed();
    assert.equal(m._trackedPlayback.cache.has(1), true);
    assert.equal(m._trackedPlayback.failed.has(1), false);
    assert.equal(m.layeredAnimationStart, start);
    m.clearLayeredTimers();
});

test('actual input restarts the leisure countdown rather than adding a second quiet window', async t => {
    const { manager: m, window, advance, wallNow } = realReviewedFixture({fakeTimers:true});
    t.after(() => m.clearLayeredTimers());
    const activity = { proactiveEnabled: false, owner: true, busy: false, inputAt: wallNow() };
    window.getReviewedPNGTuberActivity = () => activity;
    const request=m.requestReviewedState.bind(m),leisure=[];
    m.requestReviewedState=(index,options={})=>{if(options.source==='reviewed-leisure')leisure.push(index);return request(index,options);};
    advance(100);
    m.reviewedPlaybackTick(100);
    advance(10100);
    activity.inputAt=wallNow();
    m.reviewedPlaybackTick(10100);
    advance(30100);
    m.reviewedPlaybackTick(30100);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(leisure.length,0);
    advance(40099);
    m.reviewedPlaybackTick(40099);
    assert.equal(leisure.length,0);
    advance(40100);
    m.reviewedPlaybackTick(40100);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 5);
    assert.equal(leisure.length,1);
    m.reviewedPlaybackTick(40101);
    assert.equal(leisure.length,1);
});


test('fallback speech opens on consecutive utterances after stopLipSync closes the viseme', t => {
    const { manager: m, context } = realReviewedFixture({fakeTimers:true});
    delete m.stopSpeakingMouthAnimation;
    t.after(() => { m.stopSpeakingMouthAnimation(); m.clearLayeredTimers(); });
    m._trackedPlayback.cache.set(0, { name: 'decoded body' });
    for (let utterance = 0; utterance < 2; utterance++) {
        m.startSpeakingMouthAnimation();
        m.drawTrackedPlayback(context, 116 + utterance * 200);
        m.drawTrackedPlayback(context, 132 + utterance * 200);
        assert.ok(m._trackedPlayback.openness > 0, `utterance ${utterance + 1} stayed closed`);
        m.stopSpeakingMouthAnimation();
        m._trackedPlayback.openness = 0;
    }
    m.clearLayeredTimers();
});

test('missing-analyser fallback resets a closed viseme without disturbing an active analyser', t => {
    const { manager: m } = realReviewedFixture();
    delete m.stopSpeakingMouthAnimation;
    t.after(() => { m.stopSpeakingMouthAnimation(); m.clearLayeredTimers(); });
    m.stopLipSync();
    assert.equal(m.startLipSync(undefined), false);
    assert.equal(m._trackedViseme, 'a');
    m.stopSpeakingMouthAnimation();
    m.lipSyncFrame = 99;
    m._trackedViseme = 'i';
    m.startSpeakingMouthAnimation();
    assert.equal(m._trackedViseme, 'i');
    m.stopSpeakingMouthAnimation();
    m.clearLayeredTimers();
});


test('explicit return timer hands off to an accepted queued action', async () => {
    const { manager: m, advance } = realReviewedFixture({ fakeTimers: true });
    m.requestReviewedState(2, { returnToDefaultAfterMs: 80 });
    await flushReviewed();
    m.requestReviewedState(3);
    advance(179);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(180);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    m.clearLayeredTimers();
});

test('real commit draws and dispatches only after decoded body and plate are installed', async () => {
    const { manager: m, window } = realReviewedFixture();
    let draws = 0, events = 0;
    m.layeredMetadata.tracked_animations[2].frames[0].mouth_patch = { image: 'plate.png' };
    m.prepareReviewedEntry = async () => [{ image: { name: 'target' }, patch: { name: 'plate' } }];
    m.drawLayeredState = () => {
        draws++;
        assert.equal(m._trackedPlayback.cache.get(0).name, 'target');
        assert.equal(m._trackedPlayback.mouthPatches.get('plate.png').name, 'plate');
    };
    window.dispatchEvent = () => { events++; assert.equal(m._trackedPlayback.cache.get(0).name, 'target'); };
    m.requestReviewedState(2);
    await flushReviewed();
    assert.equal(draws, 1);
    assert.equal(events, 1);
    m.clearLayeredTimers();
});

test('switching to a plain image adapter releases the old reviewed session', async () => {
    const { manager: m } = realReviewedFixture();
    m._reviewedEntries = new Map([[2, Promise.resolve([{ image: {} }])]]);
    m._reviewedTransition = { snapshot: {} };
    m._reviewedVisit = 'a';
    assert.equal(await m.setupLayeredAdapter({ config: { adapter: 'image' } }), false);
    assert.equal(m._reviewedEntries.size, 0);
    assert.equal(m._reviewedTransition, null);
    assert.equal(m._reviewedVisit, null);
    assert.equal(m._trackedPlayback, null);
});

test('a stale adapter setup cannot cancel the newer reviewed session', async () => {
    const { manager: m } = realReviewedFixture();
    const entries = m._reviewedEntries = new Map([[2, Promise.resolve([])]]);
    const token = m._reviewedRequest;
    assert.equal(await m.setupLayeredAdapter({ isCurrentLoad: () => false }), false);
    assert.equal(m._reviewedEntries, entries);
    assert.equal(m._reviewedRequest, token);
});

test('ordinary requests cannot select visit-only actions or forge a source string', async () => {
    const { manager: m } = realReviewedFixture();
    for (const index of [7, 6]) {
        assert.equal(m.requestReviewedState(index, { source: 'api' }), false);
        assert.equal(m.requestReviewedState(index, { source: 'reviewed-visit' }), false);
    }
    assert.equal(m.handleReviewedVisit({ action: 'departed', visit_id: 'a', side: 'guest' }), true);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 7);
    m._trackedPlayback.lastIndex = 1;
    m.layeredAnimationStart = -2500;
    m.handleReviewedVisit({ action: 'ended', visit_id: 'a', side: 'guest' });
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 6);
    m.clearLayeredTimers();
});

test('new typing during leisure retry backoff cancels the original request', async () => {
    const { manager: m, window, advance, wallNow } = realReviewedFixture();
    const activity = { proactiveEnabled: false, owner: true, busy: false, inputAt: 0 };
    window.getReviewedPNGTuberActivity = () => activity;
    let attempts = 0;
    m.prepareReviewedEntry = async () => { attempts++; throw Error('temporary'); };
    m.requestReviewedState(5, { source: 'reviewed-leisure' });
    await flushReviewed();
    activity.inputAt = wallNow();
    advance(500);
    m.reviewedPlaybackTick(500);
    await flushReviewed();
    assert.equal(attempts, 1);
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m._reviewedRetry, null);
});

test('input during a previous action never backdates the next idle countdown', async () => {
    const { manager: m, window, advance, wallNow } = realReviewedFixture();
    const activity = { proactiveEnabled: false, owner: true, busy: false, inputAt: wallNow() };
    window.getReviewedPNGTuberActivity = () => activity;
    advance(10100); // Enter idle ten seconds after the input.
    m._reviewedIdleSince = null;
    m.reviewedPlaybackTick(10100);
    advance(30100);
    m.reviewedPlaybackTick(30100);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    advance(40101);
    m.reviewedPlaybackTick(40101);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 5);
    m.clearLayeredTimers();
});

test('abnormal guest close followed by an ended recovery snapshot clears the real model marker only', async () => {
    const { bridge, frame, messages, window } = visitBridgeFixture();
    const { manager: m } = realReviewedFixture();
    let actions = 0;
    m._reviewedVisit = 'a';
    m.requestReviewedState = () => { actions++; return true; };
    window.pngtuberManager.handleReviewedVisit = msg => { messages.push(msg); return m.handleReviewedVisit(msg); };
    bridge._onFrameMessage({ source: frame.contentWindow, origin: 'http://localhost', data: { t: 'closed', code: 1006 } });
    assert.equal(bridge._state.side, null);
    assert.equal(bridge._state.closedSide, 'guest');
    window.nekoLocalMutationSecurity = { getMutationHeaders: async () => ({ 'X-CSRF-Token': 'token' }) };
    window.fetch = async () => ({ ok: true, json: async () => ({ active: false }) });
    assert.equal(await bridge.recoverAfterReload('YUI', 10000), true);
    assert.equal(m._reviewedVisit, null);
    assert.equal(actions, 0);
    assert.equal(messages[0].recovery, true);
    assert.equal(bridge._state.closedSide, null);
    assert.equal(m.handleReviewedVisit({ action: 'departed', visit_id: 'b', side: 'guest' }), true);
});

test('an ended event without side after abnormal close still cleans a guest visit', () => {
    const { bridge, frame, messages } = visitBridgeFixture();
    bridge._onFrameMessage({ source: frame.contentWindow, origin: 'http://localhost', data: { t: 'closed', code: 1006 } });
    bridge.onStateChange({ type: 'visit_state_change', action: 'ended', visit_id: 'a' });
    assert.equal(messages.length, 1);
    assert.equal(messages[0].side, 'guest');
    assert.equal(messages[0].visit_id, 'a');
});

test('unknown-visit transport close clears only the matching guest session without a return animation', () => {
    const { bridge, frame, messages } = visitBridgeFixture();
    bridge._onFrameMessage({ source: frame.contentWindow, origin: 'http://localhost', data: { t: 'closed', code: 4404 } });
    assert.equal(messages.length, 1);
    assert.equal(messages[0].action, 'ended');
    assert.equal(messages[0].recovery, true);
});


test('recovery invalidating a queued visit action still allows the current action to finish', async () => {
    const { manager: m, advance } = realReviewedFixture();
    m.requestReviewedState(2);
    await flushReviewed();
    m.handleReviewedVisit({ action: 'departed', visit_id: 'a', side: 'guest' });
    assert.equal(m._reviewedQueued.index, 7);
    m.handleReviewedVisit({ action: 'ended', visit_id: 'a', side: 'guest', recovery: true });
    m._trackedPlayback.lastIndex = 1;
    advance(2500);
    m.reviewedPlaybackTick(2500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m._reviewedVisit, null);
    m.clearLayeredTimers();
});


test('reviewed fixture catalog matches disjoint drag and visit groups', () => {
    const { manager: m } = realReviewedFixture();
    const metadata = m.layeredMetadata;
    m.validateReviewedMetadata(metadata);
    const seen = new Set();
    for (const [group, indices] of Object.entries(metadata.reviewed_actions.groups)) {
        for (const index of indices) {
            assert.equal(metadata.state_catalog[index].group, group);
            assert.equal(seen.has(index), false);
            seen.add(index);
        }
    }
    assert.equal(seen.size, metadata.state_count);
});

for (const nextIndex of [4, 3]) {
    test(`queued handoff preserves a newer C request (${nextIndex}) accepted while B decodes`, async t => {
        const { manager: m, window, advance } = realReviewedFixture({ fakeTimers: true });
        t.after(() => m.clearLayeredTimers());
        const committed = [];
        window.dispatchEvent = () => committed.push(m.layeredStateIndex);
        let resolveB;
        const bReady = new Promise(resolve => { resolveB = resolve; });
        m.prepareReviewedEntry = index => index === 3 ? bReady : Promise.resolve([{ image: {} }]);
        m.requestReviewedState(2, { returnToDefaultAfterMs: 80 });
        await flushReviewed();
        m.requestReviewedState(3);
        const bQueue = m._reviewedQueued;
        advance(180);
        await flushReviewed();
        assert.equal(m._reviewedPreparing, true);
        assert.equal(m.layeredStateIndex, 2);
        m.requestReviewedState(nextIndex);
        const cQueue = m._reviewedQueued;
        assert.notEqual(cQueue, bQueue);
        resolveB([{ image: { name: 'decoded B' } }]);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, 3);
        assert.equal(m._reviewedQueued, cQueue);
        m._trackedPlayback.lastIndex = 1;
        advance(2200);
        m.reviewedPlaybackTick(2200);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, nextIndex);
        assert.equal(m._reviewedQueued, null);
        m._trackedPlayback.lastIndex = 1;
        advance(4300);
        m.reviewedPlaybackTick(4300);
        await flushReviewed();
        assert.deepEqual(committed, [2, 3, nextIndex, 0]);
    });
}

test('queued handoff retains newer C through B transient retry', async t => {
    const { manager: m, advance } = realReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let failB, attempts = 0;
    m.prepareReviewedEntry = index => {
        if (index === 3 && ++attempts === 1) return new Promise((_, reject) => { failB = reject; });
        return Promise.resolve([{ image: {} }]);
    };
    m.requestReviewedState(3);
    m.finishReviewedAction();
    m.requestReviewedState(4);
    const cQueue = m._reviewedQueued;
    failB(Error('temporary B decode failure'));
    await flushReviewed();
    advance(400);
    m.reviewedPlaybackTick(400);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    assert.equal(m._reviewedQueued, cQueue);
    m._trackedPlayback.lastIndex = 1;
    advance(2500);
    m.reviewedPlaybackTick(2500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    assert.equal(m._reviewedQueued, null);
});

test('queued handoff does not discard C when B exhausts its retries', async t => {
    const { manager: m, advance } = realReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let failB;
    m.prepareReviewedEntry = index => index === 3
        ? new Promise((_, reject) => { failB = reject; }) : Promise.resolve([{ image: {} }]);
    m.requestReviewedState(3);
    m.finishReviewedAction();
    m.requestReviewedState(4);
    for (const time of [100, 400, 1000]) {
        advance(time);
        if (time !== 100) m.reviewedPlaybackTick(time);
        failB(Error('permanent B decode failure'));
        await flushReviewed();
    }
    assert.equal(m._reviewedQueued.index, 4);
    advance(2100);
    m.reviewedPlaybackTick(2100);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    assert.equal(m._reviewedQueued, null);
});

test('queued handoff consumes its own B request so B never replays on completion', async t => {
    const { manager: m, window, advance } = realReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    const committed = [];
    window.dispatchEvent = () => committed.push(m.layeredStateIndex);
    m.requestReviewedState(2);
    await flushReviewed();
    m.requestReviewedState(3);
    m._trackedPlayback.lastIndex = 1;
    advance(2200);
    m.reviewedPlaybackTick(2200);
    await flushReviewed();
    assert.equal(m._reviewedQueued, null);
    m._trackedPlayback.lastIndex = 1;
    advance(4300);
    m.reviewedPlaybackTick(4300);
    await flushReviewed();
    assert.deepEqual(committed, [2, 3, 0]);
});

for (const durationMs of [0, '0']) {
    test(`emotion duration ${JSON.stringify(durationMs)} holds the reviewed final frame`, async t => {
        const { manager: m, advance } = realReviewedFixture();
        t.after(() => m.clearLayeredTimers());
        m.reviewedPick = () => 2;
        assert.equal(m.setEmotion('happy', { durationMs }), true);
        await flushReviewed();
        m._trackedPlayback.lastIndex = 1;
        advance(2500);
        m.reviewedPlaybackTick(2500);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, 2);
        assert.equal(m._reviewedHoldLast, true);
        assert.equal(m.currentEmotion, 'happy');
        m.requestReviewedState(0);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, 0);
    });
}

test('emotion duration positive value hands off at the requested visible delay', async t => {
    const { manager: m, advance } = realReviewedFixture({ fakeTimers: true });
    t.after(() => m.clearLayeredTimers());
    m.reviewedPick = () => 2;
    m.setEmotion('happy', { durationMs: 80 });
    await flushReviewed();
    assert.equal(m._reviewedReturnDeadline, 180);
    assert.equal(m.layeredStateIndex, 2);
    advance(179);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(180);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
    assert.equal(m.currentEmotion, null);
});

test('emotion duration omitted follows the clip rather than creating a return timer', async t => {
    const { manager: m, advance } = realReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.reviewedPick = () => 2;
    m.setEmotion('happy');
    await flushReviewed();
    assert.equal(m._reviewedReturnDeadline, null);
    assert.equal(m._reviewedHoldLast, false);
    assert.equal(m.layeredStateReturnTimer, null);
    m._trackedPlayback.lastIndex = 1;
    advance(2200);
    m.reviewedPlaybackTick(2200);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});


function timedReviewedFixture() {
    const f = realReviewedFixture({ fakeTimers: true });
    const m = f.manager;
    m.container = { style: { display: 'block' }, classList: { contains: () => false, add() {}, remove() {} } };
    m.attachLayeredHotkeys = m.attachLayeredPlayEvent = m.attachLayeredPointerTracking = () => {};
    return f;
}

test('direct replacement C discards pending B and its old queue without replay', async t => {
    const { manager: m, window, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    const events = [];
    window.dispatchEvent = () => events.push(m.layeredStateIndex);
    m.requestReviewedState(2);
    await flushReviewed();
    let resolveB;
    m.prepareReviewedEntry = index => index === 3
        ? new Promise(resolve => { resolveB = resolve; }) : Promise.resolve([{ image: {} }]);
    m.requestReviewedState(3);
    m._trackedPlayback.lastIndex = 1;
    advance(2100);
    m.reviewedPlaybackTick(2100);
    assert.equal(m._reviewedPreparing, true);
    m.requestReviewedState(4);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    assert.equal(m._reviewedQueued, null);
    resolveB([{ image: { name: 'stale B' } }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    m._trackedPlayback.lastIndex = 1;
    advance(4100);
    m.reviewedPlaybackTick(4100);
    await flushReviewed();
    assert.deepEqual(events, [2, 4, 0]);
});

test('same playing clip accepts emotion hold policy without restarting its clock', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    const start = m.layeredAnimationStart;
    advance(300);
    m.reviewedPick = () => 2;
    m.setEmotion('happy', { durationMs: 0 });
    assert.equal(m.currentEmotion, 'happy');
    assert.equal(m.activeLayeredEmotionIndex, 2);
    assert.equal(m.layeredAnimationStart, start);
    assert.equal(m.layeredStateReturnTimer, null);
    advance(2600);
    m._trackedPlayback.lastIndex = 1;
    m.reviewedPlaybackTick(2600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
});

test('same playing clip starts a new explicit deadline at the policy update', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    const start = m.layeredAnimationStart;
    advance(400);
    m.reviewedPick = () => 2;
    m.setEmotion('happy', { durationMs: 500 });
    assert.equal(m.layeredAnimationStart, start);
    advance(899);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(900);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('same playing clip with no explicit duration leaves its existing deadline intact', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    advance(300);
    m.requestReviewedState(2);
    advance(599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('same clip explicit policy invalidates an older pending replacement', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let resolveB;
    m.prepareReviewedEntry = () => new Promise(resolve => { resolveB = resolve; });
    m.requestReviewedState(3);
    m._trackedPlayback.lastIndex = 1;
    advance(2100);
    m.reviewedPlaybackTick(2100);
    m.reviewedPick = () => 2;
    m.setEmotion('happy', { durationMs: 0 });
    resolveB([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    assert.equal(m._reviewedHoldLast, true);
    assert.equal(m._reviewedQueued, null);
});

test('fallback idle immediately hands off C accepted during its entry decode', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let resolveIdle;
    m.prepareReviewedEntry = index => {
        if (index === 3) return Promise.reject(Error('B unavailable'));
        if (index === 0) return new Promise(resolve => { resolveIdle = resolve; });
        return Promise.resolve([{ image: {} }]);
    };
    m.requestReviewedState(3);
    m.finishReviewedAction();
    await flushReviewed();
    for (const time of [350, 850, 1850]) {
        advance(time);
        m.reviewedPlaybackTick(time);
        await flushReviewed();
    }
    assert.equal(m._reviewedPreparing, true);
    m.requestReviewedState(4);
    assert.equal(m._reviewedQueued.index, 4);
    resolveIdle([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    assert.equal(m._reviewedQueued, null);
});

for (const nextIndex of [4, 5]) {
    test(`retry handoff reads replacement D (${nextIndex}) identity and options together`, async t => {
        const { manager: m, advance } = timedReviewedFixture();
        t.after(() => m.clearLayeredTimers());
        m.requestReviewedState(2);
        await flushReviewed();
        let failB;
        m.prepareReviewedEntry = index => index === 3
            ? new Promise((_, reject) => { failB = reject; }) : Promise.resolve([{ image: {} }]);
        m.requestReviewedState(3);
        m.finishReviewedAction();
        m.requestReviewedState(4, { returnToDefaultAfterMs: 500 });
        for (const time of [100, 350, 850]) {
            advance(time);
            if (time !== 100) m.reviewedPlaybackTick(time);
            failB(Error('B unavailable'));
            await flushReviewed();
        }
        advance(1000);
        m.requestReviewedState(nextIndex, { returnToDefaultAfterMs: 0 });
        const latest = m._reviewedQueued;
        advance(1850);
        m.reviewedPlaybackTick(1850);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, nextIndex);
        assert.equal(m._reviewedHoldLast, true);
        assert.equal(m._reviewedQueued, null);
        assert.equal(m.layeredStateReturnTimer, null);
        assert.equal(latest.options.returnToDefaultAfterMs, 0);
        advance(4000);
        m._trackedPlayback.lastIndex = 1;
        m.reviewedPlaybackTick(4000);
        await flushReviewed();
        assert.equal(m.layeredStateIndex, nextIndex);
    });
}

test('pause/resume re-arms only the remaining explicit return deadline', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    const start = m.layeredAnimationStart;
    advance(300);
    m.pauseRendering();
    advance(500);
    m.resumeRendering();
    assert.equal(m.layeredAnimationStart, start + 200);
    advance(599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('pause past an explicit deadline hands off immediately on resume', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    advance(300);
    m.pauseRendering();
    advance(900);
    m.resumeRendering();
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('repeated pause/resume never extends the explicit deadline', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    for (const [paused, resumed] of [[300, 400], [450, 550]]) {
        advance(paused);
        m.pauseRendering();
        advance(resumed);
        m.resumeRendering();
    }
    advance(599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('pause/resume without an explicit deadline keeps natural completion semantics', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    advance(300);
    m.pauseRendering();
    advance(900);
    m.resumeRendering();
    m._trackedPlayback.lastIndex = 1;
    advance(1000);
    m.reviewedPlaybackTick(1000);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(2699);
    m.reviewedPlaybackTick(2699);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(2700);
    m.reviewedPlaybackTick(2700);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('held-last policy survives pause/resume without a return timer', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 0 });
    await flushReviewed();
    advance(300);
    m.pauseRendering();
    advance(2500);
    m.resumeRendering();
    m._trackedPlayback.lastIndex = 1;
    m.reviewedPlaybackTick(2500);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    assert.equal(m.layeredStateReturnTimer, null);
});

test('hide/show moves the explicit deadline with the frozen body clock', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    advance(300);
    m.hide();
    advance(1300);
    m.show();
    assert.equal(m.layeredAnimationStart, 1100);
    advance(1599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(1600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('deadline fallback does not wait for the natural final frame', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    m.clearLayeredTimers(); // Exercise the render-clock safety net instead of the timer.
    advance(599);
    m.reviewedPlaybackTick(599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(600);
    m.reviewedPlaybackTick(600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('an idle deadline settles once without repeatedly scheduling redundant idle requests', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(1, { reviewedIdleEntry: true, returnToDefaultAfterMs: 500 });
    await flushReviewed();
    advance(600);
    await flushReviewed();
    assert.equal(m._reviewedReturnDeadline, null);
    const token = m._reviewedRequest;
    for (let time = 601; time < 620; time++) m.reviewedPlaybackTick(time);
    assert.equal(m._reviewedRequest, token);
});


test('a direct request from the idle commit event wins over an older queued handoff', async t => {
    const { manager: m, window } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let resolveIdle;
    m.prepareReviewedEntry = index => index === 0
        ? new Promise(resolve => { resolveIdle = resolve; }) : Promise.resolve([{ image: {} }]);
    m.requestReviewedState(0, { force: true, failureFallback: true });
    m.requestReviewedState(4);
    window.dispatchEvent = () => {
        if (m.layeredStateIndex === 0) m.requestReviewedState(5);
    };
    resolveIdle([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 5);
    assert.equal(m._reviewedQueued, null);
});


test('deadline tests retain the real blink initializer that clears layered timers', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    assert.equal(Object.hasOwn(m, 'startLayeredBlinkLoop'), false);
    m.requestReviewedState(2, { returnToDefaultAfterMs: 500 });
    await flushReviewed();
    advance(300);
    m.pauseRendering();
    advance(500);
    m.resumeRendering();
    assert.notEqual(m.layeredStateReturnTimer, null);
    advance(599);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(600);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 0);
});

test('old deadline cannot supersede a newer B request while B is decoding', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 5000 });
    await flushReviewed();
    m._trackedPlayback.lastIndex = 1;
    advance(3100);
    let resolveB;
    m.prepareReviewedEntry = () => new Promise(resolve => { resolveB = resolve; });
    m.requestReviewedState(3);
    const token = m._reviewedRequest;
    advance(5100);
    m.reviewedPlaybackTick(5100);
    assert.equal(m._reviewedRequest, token);
    assert.equal(m._reviewedPreparing, true);
    resolveB([{ image: {} }]);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
});

test('old deadline cannot supersede a newer B request during retry backoff', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2, { returnToDefaultAfterMs: 5000 });
    await flushReviewed();
    m._trackedPlayback.lastIndex = 1;
    advance(5000);
    let attempts = 0;
    m.prepareReviewedEntry = async () => {
        if (++attempts === 1) throw Error('temporary B decode failure');
        return [{ image: {} }];
    };
    m.requestReviewedState(3);
    await flushReviewed();
    const token = m._reviewedRequest;
    advance(5100);
    assert.equal(m._reviewedRequest, token);
    assert.equal(m._reviewedRetry.at, 5250);
    advance(5250);
    m.reviewedPlaybackTick(5250);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    assert.equal(attempts, 2);
});


test('new queued work recovers from exhausted entry and idle-fallback retries', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    const data = m._trackedPlayback.data;
    data.duration_ms = 10000;
    data.frames[0].duration_ms = 5000;
    data.frames[1].time_ms = 5000;
    data.frames[1].duration_ms = 5000;
    const attempts = { action: 0, idle: 0 };
    m.prepareReviewedEntry = async index => {
        if (index === 3) { attempts.action++; throw Error('action unavailable'); }
        if ([0,1].includes(index)) { attempts.idle++; throw Error('idle unavailable'); }
        return [{ image: {} }];
    };
    m.requestReviewedState(3, { force: true });
    await flushReviewed();
    for (const time of [350, 850, 1850, 2100, 2600]) {
        advance(time);
        m.reviewedPlaybackTick(time);
        await flushReviewed();
    }
    assert.ok(m._reviewedRecovery);
    assert.deepEqual(attempts, { action: 3, idle: 3 });
    assert.equal(m.requestReviewedState(4), true);
    assert.equal(m._reviewedRetry, null);
    advance(2700);
    m.reviewedPlaybackTick(2700);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 2);
    advance(10100);
    m._trackedPlayback.lastIndex = 1;
    m.reviewedPlaybackTick(10100);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
    assert.deepEqual(attempts, { action: 3, idle: 3 });
});

test('accepting queued work does not cancel ordinary retry backoff', async t => {
    const { manager: m, advance } = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    m.requestReviewedState(2);
    await flushReviewed();
    let attempts = 0;
    m.prepareReviewedEntry = async index => {
        if (index === 3 && ++attempts === 1) throw Error('temporary');
        return [{ image: {} }];
    };
    m.requestReviewedState(3, { force: true });
    await flushReviewed();
    const retry = m._reviewedRetry;
    m.requestReviewedState(4);
    assert.equal(m._reviewedRetry, retry);
    advance(349);
    m.reviewedPlaybackTick(349);
    await flushReviewed();
    assert.equal(attempts, 1);
    advance(350);
    m.reviewedPlaybackTick(350);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 3);
    assert.equal(m._reviewedQueued.index, 4);
    advance(2350);
    m._trackedPlayback.lastIndex = 1;
    m.reviewedPlaybackTick(2350);
    await flushReviewed();
    assert.equal(m.layeredStateIndex, 4);
});


for (const index of [0, 2]) test(`touch zoom preserves tracked state ${index} and its return deadline`, async t => {
    const {manager:m, advance} = timedReviewedFixture();
    t.after(() => m.clearLayeredTimers());
    if (index) { m.requestReviewedState(index, {returnToDefaultAfterMs:500}); await flushReviewed(); }
    const playback=m._trackedPlayback, start=m.layeredAnimationStart, deadline=m._reviewedReturnDeadline;
    m.setModelDraggingState=()=>{};
    m.restoreStateImage=()=>{throw Error('tracked zoom must not restore/restart')};
    m.restartLayeredAnimationLoop=()=>{throw Error('tracked zoom must not rewind')};
    let saved=0;
    m.snapModelIntoScreen=async()=>{};m.saveOrStageCurrentConfig=async()=>saved++;
    m.isDragCompletionCurrent=()=>true;
    for(const changed of [false,true]) {
        m._touchZoomState={changed};await m.endTouchZoom();
        assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
        assert.equal(m._reviewedReturnDeadline,deadline);
    }
    assert.equal(saved,1);
    if(index) {advance(600);await flushReviewed();assert.equal(m.layeredStateIndex,0);}
});

test('untracked touch zoom retains legacy restore behavior', async () => {
    const {manager:m}=fixture();m._trackedPlayback=null;
    let restored=0,restarted=0;
    m.setModelDraggingState=()=>{};m.updateLockIconPosition=()=>{};
    m.restoreStateImage=()=>restored++;m.restartLayeredAnimationLoop=()=>restarted++;
    m._touchZoomState={changed:false};await m.endTouchZoom();
    assert.equal(restored,1);assert.equal(restarted,1);
});

test('cache pressure retains the displayed body and its matching mouth plate', async () => {
    const {manager:m,images,context}=fixture();
    const p=m._trackedPlayback;p.data.speech_mouth_patches=true;
    p.data.frames.forEach((f,i)=>f.mouth_patch={image:`plates/${i}.png`});
    const body=p.cache.get(0), plate={name:'displayed-mouth'};p.mouthPatches.set('plates/0.png',plate);
    for(let i=1;i<15;i++) {
        m.requestTrackedFrame(i);images.at(-2).onload();images.at(-1).onload();
        await new Promise(resolve=>setImmediate(resolve));
    }
    assert.equal(p.cache.size,12);assert.equal(p.cache.get(0),body);
    assert.equal(p.mouthPatches.get('plates/0.png'),plate);
    const drawn=[];context.drawImage=(image)=>drawn.push(image);
    const ctx=new Proxy({drawImage:(image)=>drawn.push(image)},{get:(o,k)=>o[k]||(()=>{})});
    m.drawTrackedPlayback(ctx,1900);
    assert.ok(drawn.includes(body),'slow next frame keeps the displayed body');
});

test('renderTarget snapshots do not advance state, fetch frames, change mouth clocks or draw main canvas', () => {
    const {manager:m,context}=fixture();
    m.isLayeredActive=()=>true;m.canvasElement={getContext:()=>{throw Error('main canvas touched')}};
    m.layeredMetadata={canvas:{width:720,height:960}};
    m.reviewedPlaybackTick=()=>{throw Error('snapshot advanced action')};
    m.requestTrackedFrame=()=>{throw Error('snapshot loaded frames')};
    const transition={at:10,snapshot:{}};m._reviewedTransition=transition;
    const p=m._trackedPlayback;p.lastDraw=100;p.openness=.3;
    m.drawLayeredState('idle',9999,{canvas:{width:720,height:960,getContext:()=>context},scaleX:1,scaleY:1});
    assert.equal(p.lastIndex,0);assert.equal(p.lastDraw,100);assert.equal(p.openness,.3);
    assert.equal(m._reviewedTransition,transition);
});

for(const order of ['pause-hide-resume-show','hide-pause-show-resume']) test(`overlapping ${order} freezes the body only once`, async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const first=order.startsWith('pause')?'pauseRendering':'hide';
    const second=first==='hide'?'pauseRendering':'hide';
    advance(300);m[first]();advance(500);m[second]();
    advance(900);m[first==='hide'?'show':'resumeRendering']();
    advance(1300);m[second==='hide'?'show':'resumeRendering']();
    assert.equal(m.layeredAnimationStart,1100);
    assert.equal(m._reviewedBodyFrozenAt,null);
});

test('pause keeps legacy model timeline behavior unchanged', () => {
    const {manager:m,advance}=fixture();m.isLayeredActive=()=>false;
    m.container={style:{display:'block'},classList:{contains:()=>false}};
    m.layeredAnimationStart=100;advance(300);m.pauseRendering();advance(900);m.resumeRendering();
    assert.equal(m.layeredAnimationStart,100);
});


for(const explicit of [false,true]) test(`paused queue survives and hands off at ${explicit?'explicit deadline':'natural completion'}`, async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2,explicit?{returnToDefaultAfterMs:500}:{});await flushReviewed();
    m.requestReviewedState(3);const queued=m._reviewedQueued;assert.ok(queued);
    advance(300);m.pauseRendering();m.pauseRendering();advance(900);
    assert.equal(m._reviewedQueued,queued);m.resumeRendering();await flushReviewed();
    if(!explicit) {
        assert.equal(m.layeredStateIndex,2);m._trackedPlayback.lastIndex=1;
        advance(2700);m.reviewedPlaybackTick(2700);await flushReviewed();
    }
    assert.equal(m.layeredStateIndex,3);assert.equal(m._reviewedQueued,null);
});


test('manual drawing while reviewed playback is paused uses the frozen body phase', async t => {
    const {manager:m,advance,context}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();
    const p=m._trackedPlayback;p.cache.set(1,{name:'later'});
    advance(300);m.pauseRendering();advance(1800);
    m.drawTrackedPlayback(context,1800);
    assert.equal(p.lastIndex,0,'show or an explicit redraw cannot skip ahead while paused');
    m.resumeRendering();m.drawTrackedPlayback(context,1800);
    assert.equal(p.lastIndex,0,'resuming uses the same visible phase');
});


test('tracked legacy touch zoom releases a real drag slot but a stationary touch does not replace state', async () => {
    const {manager:m,metadata}=speechEndFixture();
    metadata.state_catalog[1].name='drag';m.setModelDraggingState=()=>{};
    m.isDragCompletionCurrent=()=>true;m.snapModelIntoScreen=async()=>{};m.saveOrStageCurrentConfig=async()=>{};
    m.showDragImage();assert.equal(m.layeredStateIndex,1);
    assert.ok(m.layeredTransientSlots.some(slot=>slot.kind==='drag'));
    m._touchZoomState={changed:true};await m.endTouchZoom();
    assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredTransientSlots.some(slot=>slot.kind==='drag'),false);
    const playback=m._trackedPlayback,start=m.layeredAnimationStart;
    m._touchZoomState={changed:false};await m.endTouchZoom();
    assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
});

test('crossfade snapshot reuses the displayed weights without advancing or requesting frames', () => {
    const {manager:m,context}=fixture();const p=m._trackedPlayback;
    p.data.loop={crossfade_ms:200};p.data.width=720;p.data.height=960;
    m.layeredMetadata={canvas:{width:720,height:960}};
    for(let i=0;i<p.data.frames.length;i++)p.cache.set(i,{index:i});
    const samples=[];let alpha=1;
    const ctx=new Proxy({}, {get:(o,k)=>k==='drawImage'?()=>samples.push(alpha):()=>{},set:(o,k,v)=>{if(k==='globalAlpha')alpha=v;return true}});
    m.drawTrackedPlayback(ctx,1850);
    const selection=p.lastSelection,weights=samples.slice();assert.ok(selection.mix>0&&selection.mix<1);
    assert.equal(weights.length,2);samples.length=0;
    const lastDraw=p.lastDraw,openness=p.openness,lastIndex=p.lastIndex;
    m.requestTrackedFrame=()=>{throw Error('snapshot requested frames')};
    m.reviewedPlaybackTick=()=>{throw Error('snapshot advanced action')};
    m.drawTrackedPlayback(ctx,99999,true);
    assert.deepEqual(samples,weights);assert.equal(p.lastSelection,selection);
    assert.equal(p.lastDraw,lastDraw);assert.equal(p.openness,openness);assert.equal(p.lastIndex,lastIndex);
});


for (const scale of [1,.5]) test(`transition snapshot uses logical bounds at render scale ${scale}`, () => {
    const {manager:m}=fixture();m.hasReviewedActions=()=>true;
    m.layeredCanvasLogicalWidth=720;m.layeredCanvasLogicalHeight=960;
    const snapshot={width:720*scale,height:960*scale};
    m._reviewedTransition={at:100,snapshot};
    const drawn=[];const ctx={save(){},restore(){},drawImage(...args){drawn.push(args)}};
    m.drawReviewedTransition(ctx,140);
    assert.deepEqual(drawn,[[snapshot,0,0,720,960]]);
    assert.equal(ctx.globalAlpha,.5);
});


test('idle entry exhaustion switches to the other healthy idle and clears recovery', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());delete m.reviewedChooseIdle;
    m.requestReviewedState(2);await flushReviewed();m._trackedPlayback.lastIndex=1;
    const attempts=[];m.prepareReviewedEntry=async index=>{attempts.push(index);if(index===0)throw Error('idle-1 down');return [{image:{}}]};
    m.requestReviewedState(0,{force:true,reviewedIdleEntry:true});await flushReviewed();
    for(const time of [350,850,1100]) {advance(time);m.reviewedPlaybackTick(time);await flushReviewed();}
    assert.equal(m.layeredStateIndex,1);assert.deepEqual(attempts,[0,0,0,1]);assert.equal(m._reviewedRecovery,null);
});

test('both unavailable idle entries recover after cooldown without external requests or frame storms', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());delete m.reviewedChooseIdle;
    m.requestReviewedState(2);await flushReviewed();m._trackedPlayback.lastIndex=1;
    let online=false,calls=0;m.prepareReviewedEntry=async()=>{calls++;if(!online)throw Error('offline');return [{image:{}}]};
    m.requestReviewedState(0,{force:true,reviewedIdleEntry:true});await flushReviewed();
    for(const time of [350,850,1100,1350,1850]) {advance(time);m.reviewedPlaybackTick(time);await flushReviewed();}
    assert.equal(calls,6);assert.ok(m._reviewedRecovery);
    for(let time=2000;time<31000;time+=100){advance(time);m.reviewedPlaybackTick(time);await flushReviewed();}
    assert.equal(calls,6,'known unavailable entries remain quarantined');
    online=true;advance(32000);m.reviewedPlaybackTick(32000);await flushReviewed();
    assert.ok([0,1].includes(m.layeredStateIndex));assert.equal(m._reviewedRecovery,null);
});

test('idle frame failure quarantine expires for real tracked frame loads', async t => {
    const {manager:m,images,advance}=realReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const p=m._trackedPlayback;
    for(const time of [100,400,1000]) {advance(time);m.requestTrackedFrame(1);images.at(-1).onerror();await flushReviewed();}
    assert.equal(p.failed.has(1),true);const count=images.length;
    advance(30999);m.requestTrackedFrame(1);assert.equal(images.length,count);
    advance(31000);m.requestTrackedFrame(1);images.at(-1).onload();await flushReviewed();
    assert.equal(p.failed.has(1),false);assert.ok(p.cache.has(1));assert.equal(p.idleResource.failures.has(1),false);
});

test('idle recovery cannot be replaced by an expired action deadline and accepts newer work', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2,{returnToDefaultAfterMs:500});await flushReviewed();
    m._reviewedRecovery={at:5000};const token=m._reviewedRequest;
    advance(700);assert.equal(m._reviewedRequest,token);assert.equal(m.tryReviewedDeadline(700),false);
    m.requestReviewedState(3,{force:true});await flushReviewed();assert.equal(m.layeredStateIndex,3);assert.equal(m._reviewedRecovery,null);
});

test('new visit pending clears a lost old guest marker without a fake return animation', () => {
    const {manager:m}=reviewedFixture();const {bridge,window}=visitBridgeFixture();
    const a='a'.repeat(22),b='b'.repeat(22);bridge._state.visitId=a;
    const events=[];m.requestReviewedState=(index)=>{events.push(index);return true};window.pngtuberManager=m;
    m.handleReviewedVisit({action:'departed',visit_id:a,side:'guest'});
    bridge.onStateChange({type:'visit_state_change',action:'pending',visit_id:b,side:'guest'});
    assert.equal(m._reviewedVisit,null);assert.deepEqual(events,[7]);
    bridge.onStateChange({type:'visit_state_change',action:'departed',visit_id:b,side:'guest'});
    assert.equal(m._reviewedVisit,b);assert.deepEqual(events,[7,7]);
    bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:a,side:'guest'});assert.equal(m._reviewedVisit,b);
    bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:b,side:'guest'});assert.equal(m._reviewedVisit,null);
    assert.equal(events.length,3);
});

for(const source of ['hotkey','alt-one-cycle-hotkey','api']) test(`explicit state zero via ${source} selects idle-1 while automatic return may choose idle-2`, async t => {
    const {manager:m}=realReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(1,{reviewedIdleEntry:true});await flushReviewed();m.reviewedChooseIdle=()=>1;
    if(source==='api')m.playLayeredAnimation('0');else m.setLayeredStateIndex(0,{source});
    await flushReviewed();assert.equal(m.layeredStateIndex,0);
    m.requestReviewedState(2,{force:true});await flushReviewed();m.finishReviewedAction();await flushReviewed();assert.equal(m.layeredStateIndex,1);
});

for(const failedLayer of [false,true]) test(`initial idle decode failure keeps the real layered adapter (${failedLayer?'first body frame':'prefetch'})`, async t => {
    const f=realReviewedFixture(),{manager:m,images}=f;t.after(()=>m.clearLayeredTimers());
    const metadata=JSON.parse(JSON.stringify(m.layeredMetadata));metadata.runtime='layered_canvas';metadata.layers=[{image:'first.webp'}];metadata.canvas={width:720,height:960};
    f.setFetch(async()=>({ok:true,json:async()=>metadata}));
    m.config.adapter='layered_canvas_v1';m.config.idle_image='/compat.png';m.config.layered_metadata='/meta.json';
    m.canvasElement={style:{},getContext:()=>f.context};
    m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};
    m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
    m.prepareReviewedEntry=async()=>{throw Error('first idle prefetch failed')};
    const loaded=m.setupLayeredAdapter();await flushReviewed();
    if(failedLayer){images.at(-1).onerror();await flushReviewed();assert.equal(images.at(-1).url,'/compat.png');}
    images.at(-1).onload();assert.equal(await loaded,true);
    assert.equal(m.layeredMetadata.runtime,'layered_canvas');assert.ok(m._trackedPlayback);assert.ok(m.layeredImages.get(0));
});


test('an explicit same-action policy replaces idle recovery without changing body time', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();const start=m.layeredAnimationStart;
    m._reviewedRecovery={at:5000};advance(300);m.requestReviewedState(2,{returnToDefaultAfterMs:500});
    assert.equal(m._reviewedRecovery,null);assert.equal(m.layeredAnimationStart,start);
    advance(800);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('invalid pending events cannot retire the active guest marker', () => {
    const {manager:m}=reviewedFixture();const {bridge,window}=visitBridgeFixture();window.pngtuberManager=m;
    m._reviewedVisit='a';
    for(const data of [{visit_id:'invalid',side:'guest'},{visit_id:'b'.repeat(22),side:'invalid'}])
        bridge.onStateChange({type:'visit_state_change',action:'pending',...data});
    assert.equal(m._reviewedVisit,'a');assert.equal(bridge._state.visitId,'a');
});


for(const trackedSize of [true,false]) test(`legacy loop renders consistent bounds before during and after crossfade (explicit size ${trackedSize})`, () => {
    const {manager:m}=fixture();const p=m._trackedPlayback;
    m.layeredMetadata={canvas:{width:480,height:640}};
    if(trackedSize){p.data.width=720;p.data.height=960;}
    p.data.loop={crossfade_ms:200};p.data.frames.forEach((_,i)=>p.cache.set(i,{index:i}));
    const calls=[];const ctx=new Proxy({}, {get:(_,key)=>(...args)=>calls.push([key,...args]),set:()=>true});
    const elapsed=[100,1750,1800,1900,3600];
    for(const time of elapsed){
        calls.length=0;m.drawTrackedPlayback(ctx,time+100);
        const scales=calls.filter(c=>c[0]==='scale');
        if(trackedSize)assert.deepEqual(scales,[['scale',2/3,2/3]],`phase ${time}`);
        else assert.equal(scales.length,0,`phase ${time}`);
        if(p.lastSelection.mix>0){
            assert.equal(p.mixCanvas.width,trackedSize?720:480);assert.equal(p.mixCanvas.height,trackedSize?960:640);
            const before=p.lastSelection;calls.length=0;m.drawTrackedPlayback(ctx,99999,true);
            assert.equal(p.lastSelection,before);assert.deepEqual(calls.filter(c=>c[0]==='scale'),scales);
        }
    }
});

function legacyEmotionClockFixture() {
    const f=speechEndFixture({fakeTimers:true}),m=f.manager;
    const loop={...f.action,playback:'loop',duration_ms:1200,lipsync:true,mouth_crop:[0,0,30,20],
        frames:[{...f.action.frames[0],duration_ms:1200}]};
    f.metadata.state_count=3;f.metadata.state_catalog.push({name:'happy',state_index:2});
    f.metadata.tracked_animations[1]=loop;f.metadata.tracked_animations[2]={...f.action};
    f.metadata.emotion_mappings={angry:1,happy:2};
    return {...f,loop};
}
for(const covered of [false,true])test(`optional review: ordinary layered emotion at zero does not block speech (covered=${covered})`,t=>{
 const f=legacyEmotionClockFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.layeredMetadata.emotion_mappings.happy=0;m.layeredMetadata.state_catalog[1].name='talking';m.layeredMetadata.state_catalog[2].name='drag';
 m.setEmotion('happy',{durationMs:0});assert.equal(m.activeLayeredEmotionIndex,0);assert.equal(m.emotionIsActive(),false);
 if(covered)m.setLayeredTransientSlot('drag');assert.equal(m.layeredEmotionHeld(),false);
 m.isSpeaking=true;m.syncLayeredSpeechSlot();if(covered)m.clearLayeredTransientSlot('drag');assert.equal(m.layeredStateIndex,1);
});

test('legacy looping emotion keeps the default five seconds across loops and returns on the exact boundary', () => {
    const {manager:m,advance,loop}=legacyEmotionClockFixture();m.setEmotion('angry');
    assert.equal(m._trackedPlayback.data,loop);
    for(const time of [1300,2500,3700,5099]){advance(time);assert.equal(m.layeredStateIndex,1);assert.equal(m.currentEmotion,'angry');}
    advance(5100);assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
});

for(const durationMs of [0,900]) test(`legacy loop respects explicit emotion duration ${durationMs}`, () => {
    const {manager:m,advance}=legacyEmotionClockFixture();m.setEmotion('angry',{durationMs});
    if(durationMs===0){advance(10000);assert.equal(m.layeredStateIndex,1);assert.equal(m.emotionTimer,null);m.clearEmotion();}
    else {advance(999);assert.equal(m.layeredStateIndex,1);advance(1000);assert.equal(m.layeredStateIndex,0);}
});

test('switching loop emotion to one-shot during speech cancels the old return and preserves speech', () => {
    const {manager:m,advance}=legacyEmotionClockFixture();m.isSpeaking=true;m.lipSyncMouthOpen=.65;
    m.setEmotion('angry');advance(1100);m.setEmotion('happy');
    assert.equal(m.layeredStateIndex,2);assert.equal(m.isSpeaking,true);assert.equal(m.lipSyncMouthOpen,.65);
    advance(1179);assert.equal(m.layeredStateIndex,2);advance(1180);assert.equal(m.layeredStateIndex,0);
    advance(5100);assert.equal(m.layeredStateIndex,0);assert.equal(m.isSpeaking,true);
});

test('switching one-shot to loop cancels the shorter deadline and clearing allows a fresh loop emotion', () => {
    const {manager:m,advance}=legacyEmotionClockFixture();m.setEmotion('happy');advance(140);m.setEmotion('angry');
    advance(180);assert.equal(m.layeredStateIndex,1);advance(5139);assert.equal(m.layeredStateIndex,1);
    advance(5140);assert.equal(m.layeredStateIndex,0);
    m.setEmotion('angry');advance(5200);m.clearEmotion();m.setEmotion('angry');
    advance(10199);assert.equal(m.layeredStateIndex,1);advance(10200);assert.equal(m.layeredStateIndex,0);
});

test('legacy looping emotion pause keeps its existing wall-clock expiry and resumes to idle', () => {
    const {manager:m,advance}=legacyEmotionClockFixture();
    m.container={style:{display:'block'},classList:{contains:()=>false}};
    m.startLayeredBlinkLoop=()=>{};m.startLayeredAnimationLoop=()=>{};
    m.setEmotion('angry');advance(300);m.pauseRendering();advance(5100);
    assert.equal(m.currentEmotion,null);m.resumeRendering();assert.equal(m.layeredStateIndex,0);
});


for(const speaking of [false,true]) for(const first of ['happy','sad','angry','surprised']) for(const second of ['happy','sad','angry','surprised'])
test(`reviewed ${first} -> ${second} -> idle preserves body clocks and speech=${speaking}`, async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const labels=['happy','sad','angry','surprised'];
    labels.forEach((name,i)=>{m.layeredMetadata.reviewed_actions.groups[name]=[i+2];m.layeredMetadata.state_catalog[i+2].group=name;m.layeredMetadata.tracked_animations[i+2].lipsync=true;});
    m.isSpeaking=speaking;m.lipSyncMouthOpen=.6;
    m.setEmotion(first);await flushReviewed();const playback=m._trackedPlayback,start=m.layeredAnimationStart;
    advance(300);m.setEmotion(second);await flushReviewed();
    assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
    assert.equal(m.isSpeaking,speaking);assert.equal(m.lipSyncMouthOpen,.6);
    advance(2200);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);await flushReviewed();
    if(first===second)assert.equal(m.layeredStateIndex,0);
    else {
        assert.equal(m.layeredStateIndex,labels.indexOf(second)+2);assert.equal(m.currentEmotion,second);
        assert.equal(m.isSpeaking,speaking);assert.equal(m.lipSyncMouthOpen,.6);
        advance(4300);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(4300);await flushReviewed();
        assert.equal(m.layeredStateIndex,0);
    }
    assert.equal(m.currentEmotion,null);assert.equal(m.isSpeaking,speaking);
});


for(const touch of [false,true]) test(`released ${touch?'touch zoom':'pointer drag'} does not leave a queued performance`, async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.setModelDraggingState=()=>{};m.rememberDragScreenPoint=()=>{};m.snapModelIntoScreen=async()=>{};m.saveOrStageCurrentConfig=async()=>{};m.isDragCompletionCurrent=()=>true;
    m.checkAndSwitchDisplayAfterDrag=async()=>false;m.recordDragHintPointerEdgeRelease=async()=>{};
    m.requestReviewedState(2,{returnToDefaultAfterMs:0});await flushReviewed();
    const gesture=touch?{changed:true}:{moved:true,pointerId:1};m[touch?'_touchZoomState':'_dragState']=gesture;m.showDragImage();
    assert.equal(m._reviewedQueued.index,4);
    if(touch)await m.endTouchZoom();else await m.endDrag({pointerId:1});
    assert.equal(m._reviewedQueued,null);advance(2400);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2400);await flushReviewed();
    assert.equal(m.layeredStateIndex,2,'expired drag must not release a held emotion');
});

test('an active drag can still hand off after the emotion and returns naturally when released', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();m._dragState={moved:true};m.showDragImage();
    advance(2200);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);await flushReviewed();assert.equal(m.layeredStateIndex,4);
    m.releaseReviewedDrag(m._dragState);m._dragState=null;
    advance(4300);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(4300);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

for(const failure of [false,true]) test(`drag entry ${failure?'failure':'decode'} arriving after gesture ends cannot play or retry`, async t => {
    const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());let finish,fail;
    m.prepareReviewedEntry=()=>new Promise((resolve,reject)=>{finish=resolve;fail=reject});
    const gesture={changed:true};m._touchZoomState=gesture;m.showDragImage();assert.equal(m._reviewedPreparing,true);
    m._touchZoomState=null;m.releaseReviewedDrag(gesture);
    if(failure)fail(Error('late failure'));else finish([{image:{}}]);await flushReviewed();
    assert.equal(m.layeredStateIndex,0);assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedRetry,null);
});

test('queued old drag cannot be revived by a different new gesture', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();m._dragState={moved:true};m.showDragImage();m._dragState={moved:true};
    advance(2200);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('hold-current request supersedes older queued work while later work can still supersede that hold', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();const start=m.layeredAnimationStart;
    m.requestReviewedState(3);m.requestReviewedState(2,{returnToDefaultAfterMs:0});assert.equal(m._reviewedQueued,null);
    advance(2300);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2300);await flushReviewed();assert.equal(m.layeredStateIndex,2);assert.equal(m.layeredAnimationStart,start);
    m.requestReviewedState(3);await flushReviewed();assert.equal(m.layeredStateIndex,3);
});

test('initial preload completion preserves a newer pending emotion and active transient state', async t => {
    const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
    const md=JSON.parse(JSON.stringify(m.layeredMetadata));md.runtime='layered_canvas';md.layers=[{image:'first.webp'}];md.canvas={width:720,height:960};md.emotion_mappings={happy:2};md.state_catalog[1].name='talking';
    f.setFetch(async()=>({ok:true,json:async()=>md}));m.config={...m.config,adapter:'layered_canvas_v1',layered_metadata:'/meta.json',state_priority:'talking'};
    m.canvasElement={style:{},getContext:()=>f.context};m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
    let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);const loading=m.setupLayeredAdapter();await flushReviewed();f.images.at(-1).onload();await flushReviewed();
    const finishInitial=finish;m.isSpeaking=true;m.setEmotion('happy');const pending=m.pendingEmotion;assert.ok(pending);
    delete m.syncLayeredSpeechSlot;m.syncLayeredSpeechSlot();
    const slots=m.layeredTransientSlots;assert.equal(slots.at(-1).kind,'talking');assert.equal(slots.at(-1).index,1);const finishTalking=finish;m.activeLayeredEmotionIndex=2;
    finishInitial([{image:{}}]);assert.equal(await loading,true);assert.equal(m.pendingEmotion,pending);assert.equal(m.layeredTransientSlots,slots);assert.equal(m.activeLayeredEmotionIndex,2);
    finishTalking([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,1);assert.equal(m.layeredTransientSlots.at(-1).kind,'talking');assert.equal(m.isSpeaking,true);
});

for(const delay of [1000,60000,0]) test(`reviewed leisure uses configured idle threshold ${delay}`, () => {
    const {manager:m,window}=reviewedFixture();window.getReviewedPNGTuberActivity=()=>({proactiveEnabled:false,owner:true,busy:false});m.layeredMetadata.reviewed_actions.leisure_idle_ms=delay;
    const calls=[];m.requestReviewedState=index=>{calls.push(index);return true};m.reviewedPlaybackTick(100);
    if(delay>0){m.reviewedPlaybackTick(100+delay-1);assert.equal(calls.length,0);m.reviewedPlaybackTick(100+delay);}
    assert.deepEqual(calls,[5]);
});
for(const delay of [undefined,-1,null,'1000',Infinity]) test(`invalid idle threshold ${String(delay)} preserves thirty seconds`, () => {
    const {manager:m}=reviewedFixture();m.layeredMetadata.reviewed_actions.leisure_idle_ms=delay;assert.equal(m.reviewedLeisureDelay(),30000);
});


for(const touch of [false,true]) test(`starting a new ${touch?'pinch':'pointer gesture'} retires an old queued drag`, async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.setModelDraggingState=()=>{};m.rememberDragScreenPoint=()=>{};m.getActivePlacement=()=>({scale:.5,offsetX:0,offsetY:0});
    m.requestReviewedState(2,{returnToDefaultAfterMs:0});await flushReviewed();m._dragState={moved:true};m.showDragImage();assert.ok(m._reviewedQueued);
    const event={preventDefault(){},stopPropagation(){},button:0,pointerId:2,clientX:10,clientY:10,touches:[{clientX:0,clientY:0},{clientX:20,clientY:20}]};
    if(touch)m.startTouchZoom(event);else m.startDrag(event);
    assert.equal(m._reviewedQueued,null);advance(2300);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2300);await flushReviewed();assert.equal(m.layeredStateIndex,2);
});

test('active pinch is recognized even when another pointer has only pressed without moving', async t => {
    const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());m._dragState={moved:false};m._touchZoomState={changed:true};
    m.showDragImage();await flushReviewed();assert.equal(m.layeredStateIndex,4);
});


test('new positive duration for the active emotion replaces older queued work through the public API', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());m.reviewedPick=()=>2;
    m.setEmotion('happy');await flushReviewed();const start=m.layeredAnimationStart;m.requestReviewedState(3);assert.equal(m._reviewedQueued.index,3);
    advance(300);m.setEmotion('happy',{durationMs:500});assert.equal(m._reviewedQueued,null);assert.equal(m.layeredAnimationStart,start);
    advance(799);await flushReviewed();assert.equal(m.layeredStateIndex,2);
    advance(800);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
});


test('a released gesture cancels a never-resolving drag preparation and unblocks the return deadline', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2,{returnToDefaultAfterMs:500});await flushReviewed();
    const gesture={moved:true};m._dragState=gesture;m.showDragImage();
    m.prepareReviewedEntry=index=>index===4?new Promise(()=>{}):Promise.resolve([{image:{}}]);
    advance(600);await flushReviewed();assert.equal(m._reviewedPreparing,true);
    m._dragState=null;m.releaseReviewedDrag(gesture);assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedPreparingDrag,null);
    advance(601);m.reviewedPlaybackTick(601);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('releasing an old drag does not cancel a newer emotion preparation', async t => {
    const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.prepareReviewedEntry=()=>new Promise(()=>{});const gesture={changed:true};m._touchZoomState=gesture;m.showDragImage();
    m.requestReviewedState(2,{force:true});const token=m._reviewedRequest;m._touchZoomState=null;m.releaseReviewedDrag(gesture);
    assert.equal(m._reviewedRequest,token);assert.equal(m._reviewedPreparing,true);assert.equal(m._reviewedPreparingDrag,null);
});


test('releasing an absent gesture is a no-op even while non-drag work is preparing', () => {
    const {manager:m}=reviewedFixture();m._reviewedPreparing=true;m._reviewedPreparingDrag=null;const token=m._reviewedRequest;
    m.releaseReviewedDrag(undefined);m.releaseReviewedDrag(null);assert.equal(m._reviewedPreparing,true);assert.equal(m._reviewedRequest,token);
});

for (const method of ['setLayeredStateIndex', 'playLayeredAnimation']) test(`explicit idle through ${method} cancels an older pending emotion without restarting idle`, async t => {
    const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const start=m.layeredAnimationStart;let finish;
    m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);
    m.requestReviewedState(2,{emotion:'happy'});assert.equal(m._reviewedPreparing,true);
    m[method](0);assert.equal(m._reviewedPreparing,false);
    finish([{image:{}}]);await flushReviewed();
    assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);assert.equal(m.layeredAnimationStart,start);
});

test('trimmed idle prewarms alternate only when all loop and crossfade samples are cached', () => {
    const {manager:m}=reviewedFixture();const p=m._trackedPlayback;
    p.data.duration_ms=8000;p.data.loop={start_ms:1000,end_ms:7000,crossfade_ms:250};
    p.data.frames=Array.from({length:80},(_,i)=>({time_ms:i*100,duration_ms:100}));p.cache.clear();
    for(let i=10;i<70;i++)p.cache.set(i,{});
    const calls=[];m.warmReviewedIdle=i=>calls.push(i);
    p.cache.delete(10);m.reviewedPlaybackTick(100);assert.deepEqual(calls,[]);
    p.cache.set(10,{});m.reviewedPlaybackTick(101);assert.deepEqual(calls,[1]);
});

test('active guest snapshot restores marker without departure and permits exactly one real return', async t => {
    const {bridge,window,messages}=visitBridgeFixture();const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const id='a'.repeat(22);bridge._state.visitId=id;
    window.pngtuberManager.handleReviewedVisit=msg=>{messages.push(msg);return m.handleReviewedVisit(msg)};
    window.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':'token'})};
    window.fetch=async()=>({ok:true,json:async()=>({active:true,visit_id:id,side:'guest',phase:'active'})});
    const calls=[];m.requestReviewedState=i=>{calls.push(i);return true};
    assert.equal(await bridge.recoverAfterReload('YUI',10000),true);
    assert.equal(m._reviewedVisit,id);assert.deepEqual(calls,[]);
    assert.equal(m.reviewedLeisureEligible({proactiveEnabled:false,owner:true,busy:false}),false);
    m.handleReviewedVisit({action:'ended',side:'guest',visit_id:id});m.handleReviewedVisit({action:'ended',side:'guest',visit_id:id});
    assert.deepEqual(calls,[6]);assert.equal(m._reviewedVisit,null);
});

for(const newer of [false,true]) test(`initial idle failure schedules alternate recovery without overriding newer work (${newer})`, async t => {
    const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
    const md=JSON.parse(JSON.stringify(m.layeredMetadata));md.runtime='layered_canvas';md.layers=[{image:'first.webp'}];md.canvas={width:720,height:960};
    f.setFetch(async()=>({ok:true,json:async()=>md}));m.config={...m.config,adapter:'layered_canvas_v1',layered_metadata:'/meta.json'};
    m.canvasElement={style:{},getContext:()=>f.context};m.initializeLayeredToggleState=()=>{};m.startLayeredBlinkLoop=()=>{};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
    let rejectInitial;m.prepareReviewedEntry=()=>new Promise((_,reject)=>rejectInitial=reject);
    const loading=m.setupLayeredAdapter();await flushReviewed();f.images.at(-1).onload();await flushReviewed();
    const reject=rejectInitial;
    if(newer){m.prepareReviewedEntry=async()=>[{image:{}}];m.requestReviewedState(2,{emotion:'happy'});await flushReviewed();}
    reject(Error('permanent missing idle'));assert.equal(await loading,true);assert.equal(m.hasReviewedActions(),true);
    if(newer){assert.equal(m.layeredStateIndex,2);assert.equal(m._reviewedRecovery,null);return;}
    assert.ok(m._reviewedRecovery);delete m.reviewedChooseIdle;m.prepareReviewedEntry=async()=>[{image:{}}];
    f.advance(351);m.reviewedPlaybackTick(351);await flushReviewed();assert.equal(m.layeredStateIndex,1);
});

test('recovered visit marker remains gated to reviewed models and recovery notifications', () => {
    const {manager:m}=reviewedFixture();const calls=[];m.requestReviewedState=i=>calls.push(i);
    m.handleReviewedVisit({action:'restored',visit_id:'guest',side:'host',recovery:true});assert.equal(m._reviewedVisit,null);
    m.handleReviewedVisit({action:'restored',visit_id:'guest',side:'guest'});assert.equal(m._reviewedVisit,null);
    m.layeredMetadata.reviewed_actions=null;
    m.handleReviewedVisit({action:'restored',visit_id:'guest',side:'guest',recovery:true});assert.equal(m._reviewedVisit,null);assert.deepEqual(calls,[]);
});

test('new live visit invalidates an older in-flight recovery snapshot before marker restoration', async () => {
    const {bridge,window,messages}=visitBridgeFixture();const old='a'.repeat(22),next='b'.repeat(22);bridge._state.visitId=old;
    window.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':'token'})};
    let complete;window.fetch=()=>new Promise(resolve=>complete=resolve);
    const recovery=bridge.recoverAfterReload('YUI',10000);await flushReviewed();
    bridge.onStateChange({type:'visit_state_change',action:'pending',visit_id:next,side:'guest'});
    complete({ok:true,json:async()=>({active:true,visit_id:old,side:'guest',phase:'active'})});
    assert.equal(await recovery,false);assert.equal(messages.some(msg=>msg.action==='restored'),false);
});

for (const queued of [false, true]) test(`same-visit recovery preserves a ${queued ? 'queued' : 'decoding'} departure and plays it once`, async t => {
    const {bridge,window:bridgeWindow,messages}=visitBridgeFixture();
    const {manager:m,window,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const id='a'.repeat(22);bridge._state.visitId=id;
    bridgeWindow.pngtuberManager.handleReviewedVisit=msg=>{messages.push(msg);return m.handleReviewedVisit(msg)};
    bridgeWindow.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':'token'})};
    let deliverSnapshot;bridgeWindow.fetch=()=>new Promise(resolve=>deliverSnapshot=resolve);
    if(queued){m.requestReviewedState(2);await flushReviewed();}
    const events=[];window.dispatchEvent=()=>events.push(m.layeredStateIndex);
    let finishDeparture;m.prepareReviewedEntry=()=>new Promise(resolve=>finishDeparture=resolve);
    const recovery=bridge.recoverAfterReload('YUI',10000);await flushReviewed();
    bridge.onStateChange({type:'visit_state_change',action:'departed',visit_id:id,side:'guest'});
    const permit=m._reviewedVisitPermit;assert.ok(permit);
    if(queued)assert.equal(m._reviewedQueued.index,7);else assert.equal(m._reviewedPreparing,true);
    deliverSnapshot({ok:true,json:async()=>({active:true,visit_id:id,side:'guest',phase:'active'})});
    assert.equal(await recovery,true);assert.equal(messages.at(-1).action,'restored');
    assert.equal(m._reviewedVisitPermit,permit);assert.equal(events.length,0);
    if(queued){advance(2200);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);}
    assert.equal(typeof finishDeparture,'function');finishDeparture([{image:{}}]);await flushReviewed();
    assert.equal(m.layeredStateIndex,7);assert.deepEqual(events,[7]);
    m.handleReviewedVisit({action:'restored',side:'guest',visit_id:id,recovery:true});
    assert.equal(m._reviewedVisitPermit,permit);assert.deepEqual(events,[7]);
});

test('different-visit recovery invalidates an older decoding departure without replaying departure', async t => {
    const {manager:m,window}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);
    const events=[];window.dispatchEvent=()=>events.push(m.layeredStateIndex);
    m.handleReviewedVisit({action:'departed',side:'guest',visit_id:'old'});const oldPermit=m._reviewedVisitPermit;
    m.handleReviewedVisit({action:'restored',side:'guest',visit_id:'new',recovery:true});
    assert.notEqual(m._reviewedVisitPermit,oldPermit);assert.equal(m._reviewedVisitPermit,null);
    finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.deepEqual(events,[]);
    assert.equal(m._reviewedVisit,'new');assert.equal(m._reviewedPreparing,false);
    assert.equal(m.handleReviewedVisit({action:'ended',side:'guest',visit_id:'old'}),false);
    m.prepareReviewedEntry=async()=>[{image:{}}];
    assert.equal(m.handleReviewedVisit({action:'ended',side:'guest',visit_id:'new'}),true);await flushReviewed();
    assert.equal(m.layeredStateIndex,6);assert.deepEqual(events,[6]);
    assert.equal(m.handleReviewedVisit({action:'ended',side:'guest',visit_id:'new'}),false);
});

for(const ended of [false,true]) test(`model readiness restores current guest ownership without resurrecting an ended visit (${ended})`, async t => {
    const {bridge,window,listeners}=visitBridgeFixture();const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    const id='a'.repeat(22);bridge._state.visitId=id;
    window.nekoLocalMutationSecurity={getMutationHeaders:async()=>({'X-CSRF-Token':'token'})};
    window.fetch=async()=>({ok:true,json:async()=>({active:true,visit_id:id,side:'guest',phase:'active'})});
    window.pngtuberManager=null;assert.equal(await bridge.recoverAfterReload('YUI',10000),true);
    if(ended)bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:id,side:'guest'});
    window.pngtuberManager=m;const actions=[];m.requestReviewedState=i=>{actions.push(i);return true};
    for(const fn of listeners['pngtuber-model-loaded'])fn();
    assert.equal(m._reviewedVisit,ended?null:id);assert.deepEqual(actions,[]);
    if(!ended){assert.equal(m.reviewedLeisureEligible({owner:true,busy:false,proactiveEnabled:false}),false);m.handleReviewedVisit({action:'ended',visit_id:id,side:'guest'});assert.deepEqual(actions,[6]);}
});

for(const touch of [false,true]) test(`detaching listeners cancels a stuck ${touch?'pinch':'drag'} entry and releases playback`, async t => {
    const {manager:m,window,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    window.removeEventListener=()=>{};m.image=null;m.cancelEdgeSnapAnimation=()=>{};m.setModelDraggingState=()=>{};
    m._dragListenersAttached=true;const gesture=touch?{changed:true}:{moved:true};
    if(touch)m._touchZoomState=gesture;else m._dragState=gesture;
    let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);m.showDragImage();assert.equal(m._reviewedPreparing,true);
    m.detachDragListeners();assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedPreparingDrag,null);
    finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,0);
    m.prepareReviewedEntry=async()=>[{image:{}}];m.requestReviewedState(2,{returnToDefaultAfterMs:500});await flushReviewed();
    advance(601);m.reviewedPlaybackTick(601);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('loop crossfade retains reviewed state transition for live draws and snapshots', () => {
    const {manager:m,context}=fixture();const p=m._trackedPlayback;p.data.loop={crossfade_ms:200};p.data.width=720;p.data.height=960;
    m.layeredMetadata={canvas:{width:720,height:960}};p.data.frames.forEach((_,i)=>p.cache.set(i,{}));
    const calls=[];m.drawReviewedTransition=(ctx,time,snapshot)=>calls.push({time,snapshot});
    m.drawTrackedPlayback(context,1850);assert.ok(p.lastSelection.mix>0);assert.deepEqual(calls,[{time:1850,snapshot:false}]);
    m.drawTrackedPlayback(context,99999,true);assert.deepEqual(calls.at(-1),{time:1850,snapshot:true});
});

for (const scenario of ['abnormal', 'normal', 'abnormal-then-ended']) {
    test(`model readiness after ${scenario} close restores only an active guest and never replays departure`, async t => {
        const {bridge,frame,window,listeners,messages}=visitBridgeFixture();
        const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
        const id='a'.repeat(22);
        Object.assign(bridge._state,{visitId:id,side:'guest',phase:'active',away:true});
        window.pngtuberManager=null;
        bridge._onFrameMessage({source:frame.contentWindow,origin:'http://localhost',data:{t:'closed',code:scenario==='normal'?1000:1006}});
        assert.equal(bridge._state.visitId,null);
        if(scenario==='abnormal-then-ended')bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:id,side:'guest'});
        const actions=[];m.requestReviewedState=index=>{actions.push(index);return true};
        window.pngtuberManager={handleReviewedVisit:msg=>{messages.push(msg);return m.handleReviewedVisit(msg)}};
        for(const fn of listeners['pngtuber-model-loaded'])fn();
        const active=scenario==='abnormal';
        assert.equal(m._reviewedVisit,active?id:null);assert.deepEqual(actions,[]);
        assert.equal(messages.length,active?1:0);
        if(active){
            assert.equal(messages[0].action,'restored');assert.equal(messages[0].recovery,true);
            assert.equal(m.reviewedLeisureEligible({owner:true,busy:false,proactiveEnabled:false}),false);
            bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:id,side:'guest'});
            assert.deepEqual(actions,[6]);assert.equal(m._reviewedVisit,null);
            bridge.onStateChange({type:'visit_state_change',action:'ended',visit_id:id,side:'guest'});assert.deepEqual(actions,[6]);
        }
    });
}

test('model readiness prefers the current visit over a retained closed identity', () => {
    const {bridge,window,listeners,messages}=visitBridgeFixture();
    Object.assign(bridge._state,{visitId:'b'.repeat(22),side:'host',closedVisitId:'a'.repeat(22),closedSide:'guest',phase:'active',away:true});
    for(const fn of listeners['pngtuber-model-loaded'])fn();assert.deepEqual(messages,[]);
    bridge._state.side='guest';for(const fn of listeners['pngtuber-model-loaded'])fn();
    assert.equal(messages.length,1);assert.equal(messages[0].visit_id,'b'.repeat(22));
});

function longIdleFixture() {
    const f=realReviewedFixture(),m=f.manager;
    for(const index of [0,1]){
        const data=m.layeredMetadata.tracked_animations[index];data.duration_ms=4000;
        data.frames=Array.from({length:20},(_,i)=>({...data.frames[0],image:`idle-${index}/${i}.webp`,time_ms:i*200,duration_ms:200}));
    }
    m.layeredStateIndex=0;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');
    return f;
}

test('repeated idle selections retain only one full loop plus six alternate entry frames', () => {
    const {manager:m}=longIdleFixture();
    for(let n=0;n<8;n++){
        const current=n%2,other=1-current;
        m.layeredStateIndex=current;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');
        const active=m.reviewedIdleResources(current),backup=m.reviewedIdleResources(other);
        for(let i=0;i<20;i++)active.cache.set(i,{i});
        for(let i=0;i<6;i++)backup.cache.set(i,{i});
        assert.equal(active.cache.size,20);assert.ok(backup.cache.size<=6);
        assert.equal([...m._reviewedIdleResources.values()].reduce((sum,r)=>sum+r.cache.size,0),26);
        assert.equal([...m._reviewedIdleResources.values()].reduce((sum,r)=>sum+r.bytes,0),26*(720*960*4+16384));
    }
});

test('late decode from a demoted idle cannot refill its evicted body cache', async () => {
    const {manager:m,images}=longIdleFixture();const old=m.reviewedIdleResources(0);
    const pending=m.loadReviewedIdleFrame(old,8,'/model/meta.json');
    m.layeredStateIndex=1;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');
    images.at(-1).onload();await pending;assert.equal(old.cache.has(8),false);
});

test('alternate idle prewarm decodes only its six entry frames', async () => {
    const {manager:m}=longIdleFixture();const requested=[];
    m.loadReviewedIdleFrame=async(resource,index)=>{requested.push(index);resource.cache.set(index,{})};
    m.warmReviewedIdle(1);await m.reviewedIdleResources(1).warming;
    assert.deepEqual(requested.slice().sort((a,b)=>a-b),[0,1,2,3,4,5]);
    m.warmReviewedIdle(1);assert.equal(requested.length,6);
});

test('Alt+1 can immediately advance through successive reviewed one-shot actions', async t => {
    const {manager:m}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();
    m.cycleLayeredState();await flushReviewed();assert.equal(m.layeredStateIndex,3);
    m.cycleLayeredState();await flushReviewed();assert.equal(m.layeredStateIndex,4);
});

test('identical closed-mouth reviewed idle avoids canvas clearing while deadlines and redraw invalidations remain live', () => {
    const {manager:m,context}=longIdleFixture();delete m.drawLayeredState;
    const canvas={width:576,height:768,getContext:()=>context};m.canvasElement=canvas;
    m.layeredCanvasScaleX=m.layeredCanvasScaleY=1;m.layeredAnimationStart=100;m.isSpeaking=false;
    const p=m._trackedPlayback;p.data.frames.forEach((_,i)=>p.cache.set(i,{}));
    let draws=0,ticks=0;m.drawTrackedPlayback=()=>{draws++;p.lastIndex=0;p.lastSelection={index:0,mix:0};return true};
    m.reviewedPlaybackTick=()=>ticks++;
    m.drawLayeredState('idle',100);m.drawLayeredState('idle',120);assert.equal(draws,1);assert.ok(ticks>0);
    m.isSpeaking=true;m.drawLayeredState('idle',125);assert.equal(draws,2);
    m.isSpeaking=false;m.drawLayeredState('idle',130);assert.equal(draws,3,'speech state changes must redraw');
    canvas.width++;m.drawLayeredState('idle',135);assert.equal(draws,4);
    m._reviewedTransition={at:130};m.drawLayeredState('idle',140);assert.equal(draws,5);
    m._reviewedTransition=null;p.cache.delete(0);m.drawLayeredState('idle',145);assert.equal(draws,6,'missing images must retry rather than freeze');
    const legacy=fixture().manager;legacy.hasReviewedActions=()=>false;legacy.canvasElement=canvas;legacy.isLayeredActive=()=>true;
    let legacyDraws=0;legacy.drawTrackedPlayback=()=>{legacyDraws++;return true};legacy.drawLayeredState('idle',100);legacy.drawLayeredState('idle',120);assert.equal(legacyDraws,2);
});

test('queued action entry is decoded ahead of completion without starting it or blocking the current clock', async t => {
    const {manager:m,advance}=timedReviewedFixture();t.after(()=>m.clearLayeredTimers());
    m.requestReviewedState(2);await flushReviewed();m.requestReviewedState(3);
    const calls=[];m.prepareReviewedEntry=async index=>{calls.push(index);return [{image:{}}]};
    advance(1700);m.reviewedPlaybackTick(1700);await flushReviewed();
    assert.deepEqual(calls,[3]);assert.equal(m.layeredStateIndex,2);assert.equal(m._reviewedPreparing,false);
    m.reviewedPlaybackTick(1750);assert.deepEqual(calls,[3]);
    advance(2200);m._trackedPlayback.lastIndex=1;m.reviewedPlaybackTick(2200);await flushReviewed();assert.equal(m.layeredStateIndex,3);
});

test('promoting an oversized prewarmed idle falls back to the bounded rolling cache', () => {
    const {manager:m}=longIdleFixture();const data=m.layeredMetadata.tracked_animations[1];
    data.duration_ms=40000;data.width=data.height=1000;
    data.frames=Array.from({length:200},(_,i)=>({...data.frames[0],time_ms:i*200,duration_ms:200}));
    assert.ok(m.reviewedIdleResources(1),'six entry frames fit');
    m.layeredStateIndex=1;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');
    assert.equal(m._trackedPlayback.idleResource,null);assert.equal(m._reviewedIdleResources.has(1),false);
    assert.ok([...m._reviewedIdleResources.values()].reduce((n,r)=>n+r.bytes,0)<=432*1024*1024);
});

test('stopped reviewed speech reaches exact silence and resumes stable idle canvas reuse', () => {
    const {manager:m,context}=longIdleFixture();const p=m._trackedPlayback;
    p.data.frames.forEach((_,i)=>p.cache.set(i,{}));m.drawTrackedMouth=()=>{};m.reviewedPlaybackTick=()=>{};
    m.isSpeaking=false;p.openness=.5;p.lastDraw=100;
    for(let i=1;i<=30;i++)m.drawTrackedPlayback(context,100+i*33);
    assert.equal(p.openness,0);
    let paints=0;const ctx=new Proxy({}, {get:(_,key)=>key==='clearRect'?()=>paints++:()=>{}});
    m.canvasElement={width:576,height:768,getContext:()=>ctx};delete m.drawLayeredState;
    m.drawLayeredState('idle',1120);m.drawLayeredState('idle',1130);assert.equal(paints,1);
});

test('silence snapping leaves active speech smoothing, snapshots and legacy models unchanged', () => {
    const {manager:m,context}=longIdleFixture();const p=m._trackedPlayback;p.data.frames.forEach((_,i)=>p.cache.set(i,{}));
    m.drawTrackedMouth=()=>{};m.reviewedPlaybackTick=()=>{};p.openness=.0005;p.lastDraw=100;m.isSpeaking=false;
    m.drawTrackedPlayback(context,133,true);assert.equal(p.openness,.0005);assert.equal(p.lastDraw,100);
    m.isSpeaking=true;m.speakingMouthOpen=true;p.openness=.5;m.drawTrackedPlayback(context,133);assert.ok(p.openness>.5&&p.openness<.7);
    m.isSpeaking=false;m.hasReviewedActions=()=>false;p.openness=.0005;p.lastDraw=133;m.drawTrackedPlayback(context,166);assert.ok(p.openness>0&&p.openness<.0005);
});


test('reviewed idle redraw, cache reuse, speech, transition and snapshot each tick at most once', () => {
    const {manager:m,context}=longIdleFixture();delete m.drawLayeredState;
    m.canvasElement={width:576,height:768,getContext:()=>context};
    m.layeredCanvasScaleX=m.layeredCanvasScaleY=1;m.layeredAnimationStart=100;
    m.drawTrackedMouth=()=>{};
    m._trackedPlayback.data.frames.forEach((_,i)=>m._trackedPlayback.cache.set(i,{}));
    let ticks=0;m.reviewedPlaybackTick=()=>ticks++;
    for(const time of [100,120]){const before=ticks;m.drawLayeredState('idle',time);assert.equal(ticks-before,1);}
    m.isSpeaking=true;let before=ticks;m.drawLayeredState('idle',125);assert.equal(ticks-before,1);
    m.isSpeaking=false;m._reviewedTransition={at:130,canvas:m.canvasElement};
    before=ticks;m.drawLayeredState('idle',140);assert.equal(ticks-before,1);
    m._reviewedTransition=null;before=ticks;
    m.drawLayeredState('idle',145,{canvas:m.canvasElement,scaleX:1,scaleY:1});assert.equal(ticks,before);
});


test('reviewed emotion can explicitly select track zero when idle is another track',async t=>{
 const {manager:m}=realReviewedFixture({fakeTimers:true});t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.reviewed_actions.groups.idle=[1];m.layeredMetadata.reviewed_actions.groups.happy=[0];
 m.layeredStateIndex=1;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');
 assert.equal(m.setEmotion('happy'),true);await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,'happy');
 delete m.reviewedChooseIdle;m.clearEmotion();await flushReviewed();assert.equal(m.layeredStateIndex,1);
});

test('reviewed entry decodes and seeds actual nonzero loop entry before clock commit',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const data=m.layeredMetadata.tracked_animations[2];data.playback='loop';data.duration_ms=3000;
 data.loop={start_ms:1000,end_ms:3000,crossfade_ms:250};
 data.frames=Array.from({length:30},(_,i)=>({image:i+'.png',time_ms:i*100,duration_ms:100,x:0,y:0}));
 delete m.prepareReviewedEntry;m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.ok(f.images.some(x=>x.url.endsWith('12.png')));
 for(const image of f.images)image.onload();await flushReviewed();assert.equal(m.layeredStateIndex,2);
 assert.ok(m._trackedPlayback.cache.has(12));assert.equal(m._trackedPlayback.cache.has(0),false);
 assert.equal(m._trackedPlayback.initialIndex,12);
});

test('legacy state without a track clears old tracked playback',t=>{
 const {manager:m}=realReviewedFixture({fakeTimers:true});t.after(()=>m.clearLayeredTimers());
 const metadata=m.layeredMetadata;delete metadata.reviewed_actions;delete metadata.tracked_animation;
 delete metadata.tracked_animations[7];m.layeredStateIndex=7;m.initializeTrackedPlayback(metadata,'/meta.json');
 assert.equal(m._trackedPlayback,null);
});


test('failed reviewed action recovers to configured nonzero idle rather than emotion zero',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.reviewed_actions.groups.idle=[1];m.layeredStateIndex=1;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');
 delete m.reviewedChooseIdle;m.prepareReviewedEntry=async()=>{throw Error('unavailable action')};
 m.requestReviewedState(2,{force:true,retryAttempt:2});await flushReviewed();assert.equal(m._reviewedRetry.index,1);
 assert.equal(m._reviewedRetry.options.reviewedIdleEntry,true);
});

test('nonzero idle entry indices govern prewarming retention and health checks',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const data=m.layeredMetadata.tracked_animations[1];data.duration_ms=3000;data.loop={start_ms:1000,end_ms:3000,crossfade_ms:250};
 data.frames=Array.from({length:30},(_,i)=>({image:i+'.png',time_ms:i*100,duration_ms:100,x:0,y:0}));
 const resource=m.reviewedIdleResources(1),loaded=[];
 m.loadReviewedIdleFrame=async(r,i)=>{loaded.push(i);r.cache.set(i,{name:i});return {image:{name:i}};};
 m.warmReviewedIdle(1);for(let i=0;i<8;i++){await flushReviewed();f.advance(100+i);}
 await resource.warming;assert.deepEqual(loaded.sort((a,b)=>a-b),[12,13,14,15,16,17]);
 m._reviewedRetainedIdleIndex=1;resource.cache.set(0,{name:'unrelated'});m.retainReviewedIdle(0);
 assert.deepEqual([...resource.cache.keys()].sort((a,b)=>a-b),[12,13,14,15,16,17]);
 resource.failures.set(0,{count:3,at:9999,expires:99999});assert.ok(m.reviewedIdleChoices(true).includes(1));
 resource.failures.set(12,{count:3,at:9999,expires:99999});assert.equal(m.reviewedIdleChoices(true).includes(1),false);
});


test('fractional tracked timing tolerates roundoff with the same bounds as package validation',()=>{
 const {manager:m}=fixture();const data={playback:'once',lipsync:false,duration_ms:.4,
 frames:[[0,.1],[.1,.2],[.3,.1]].map(([time_ms,duration_ms])=>({time_ms,duration_ms,x:0,y:0,image:'body.png'}))};
 assert.doesNotThrow(()=>m.validateTrackedAnimation(data));
 data.frames[2].time_ms=.3001;assert.throws(()=>m.validateTrackedAnimation(data));
 data.frames[2].time_ms=-1e-7;assert.throws(()=>m.validateTrackedAnimation(data));
 data.frames[2].time_ms=.3;data.duration_ms=.4001;assert.throws(()=>m.validateTrackedAnimation(data));
});

test('dispose invalidates outer load awaiting the real initial entry and prevents reattachment',async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());let attached=0;
 for(const method of ['detachSpeechListeners','detachDragListeners','cleanupFloatingButtons','_teardownLockedHoverFade'])m[method]=()=>{};
 m.attachSpeechListeners=m.attachDragListeners=()=>attached++;
 m.ensureContainer=m.setupFloatingButtons=m.setupHTMLLockIcon=m.syncGlobalConfig=m.applyTransform=()=>{};
 m.setupLayeredAdapter=()=>f.loading;m.preloadImages=m.syncLayeredSpeechSlot=m.setState=()=>{};
 const loading=m.load(m.config);await flushReviewed();const generation=m._loadGeneration;
 m.dispose();f.finish();assert.equal(await loading,false);assert.equal(attached,0);assert.ok(m._loadGeneration>generation);
});

for(const lifecycle of ['pause','hide','both'])test(`clearing a held reviewed loop while ${lifecycle} returns to idle after visibility resumes`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='loop';m.setEmotion('happy',{durationMs:0});await flushReviewed();
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};
 m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 if(lifecycle!=='hide')m.pauseRendering();if(lifecycle!=='pause')m.hide();assert.equal(m.clearEmotion(),true);
 if(lifecycle!=='pause')m.show();if(lifecycle!=='hide')m.resumeRendering();await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);assert.equal(m._reviewedClearEmotionMetadata,null);
});

test('deferred emotion clear belongs to its model and never affects a replacement',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m._renderingPaused=true;m.clearEmotion();assert.ok(m._reviewedClearEmotionMetadata);
 m.initializeTrackedPlayback({...m.layeredMetadata},'/replacement.json');assert.equal(m._reviewedClearEmotionMetadata,null);
});

for(const kind of ['talking','click'])test(`released ${kind} slot cannot commit or block newer work after late entry decode`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[2].name=kind;m.layeredMetadata.tracked_animations[2].playback='loop';
 let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);
 assert.equal(m.setLayeredTransientSlot(kind),true);m.clearLayeredTransientSlot(kind);assert.equal(m._reviewedPreparing,false);
 finish([{image:{name:'stale'}}]);await flushReviewed();assert.equal(m.layeredStateIndex,0);
 m.prepareReviewedEntry=async()=>[{image:{name:'new'}}];m.requestReviewedState(3,{force:true});await flushReviewed();assert.equal(m.layeredStateIndex,3);
});

test('a recreated slot has a different identity from an old pending instance',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[2].name='talking';const pending=[];m.prepareReviewedEntry=()=>new Promise(resolve=>pending.push(resolve));
 m.setLayeredTransientSlot('talking');const first=m.layeredSlotStack()[0];m.setLayeredTransientSlot('talking');
 assert.notEqual(m.layeredSlotStack()[0],first);pending[0]([{image:{name:'old'}}]);await flushReviewed();assert.equal(m.layeredStateIndex,0);
 pending[1]([{image:{name:'current'}}]);await flushReviewed();assert.equal(m.layeredStateIndex,2);
});


test('4404 is terminal and rejects a same-visit late departure',()=>{
 const {bridge,frame,messages}=visitBridgeFixture();
 bridge._onFrameMessage({source:frame.contentWindow,origin:'http://localhost',data:{t:'closed',code:4404}});
 const generation=bridge._state.liveGen;
 bridge.onStateChange({type:'visit_state_change',action:'departed',visit_id:'a',side:'guest'});
 assert.equal(messages.length,1);assert.equal(messages[0].action,'ended');assert.equal(bridge._state.away,false);
 assert.equal(bridge._state.endedVisitId,'a');assert.equal(bridge._state.closedVisitId,null);assert.ok(generation>0);
});

test('legacy partial tracked states restore a player after an untracked state',t=>{
 const {manager:m}=realReviewedFixture({fakeTimers:true});t.after(()=>m.clearLayeredTimers());
 delete m.layeredMetadata.reviewed_actions;delete m.layeredMetadata.tracked_animation;delete m.layeredMetadata.tracked_animations[1];
 m.config.layered_metadata='/model/meta.json';m.setLayeredStateIndex(1);assert.equal(m._trackedPlayback,null);
 m.setLayeredStateIndex(0);assert.equal(m._trackedPlayback.data,m.layeredMetadata.tracked_animations[0]);assert.equal(m._trackedPlayback.baseUrl,'/model/meta.json');
});

for(const stage of ['load','decode'])test(`reviewed entry ${stage} timeout clears shared pending work and permits a fresh retry`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.prepareReviewedEntry;
 const pending=m.prepareReviewedEntry(1);const rejected=assert.rejects(pending,/timed out/);await flushReviewed();
 let finish;for(const image of f.images){if(stage==='decode')image.decode=()=>new Promise(r=>finish=r);if(stage==='decode')image.onload();}
 await flushReviewed();f.advance(15101);await rejected;await flushReviewed();
 assert.equal(m._reviewedEntries.has(1),false);const resource=m.reviewedIdleResources(1);assert.equal(resource.pending.size,0);
 const count=f.images.length;f.advance(16000);const retry=m.prepareReviewedEntry(1);await flushReviewed();
 const fresh=f.images.slice(count);assert.ok(fresh.length);for(const image of fresh)image.onload();await retry;
 assert.ok(resource.cache.has(0));if(finish)finish();
});

for(const lifecycle of ['pause','hide'])test(`committed click released during ${lifecycle} returns home without rewinding valid loops`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[2].playback='loop';
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};
 m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.setLayeredTransientSlot('click');await flushReviewed();assert.equal(m.layeredStateIndex,2);
 lifecycle==='pause'?m.pauseRendering():m.hide();assert.ok(m._reviewedSlotNeedsSync);
 lifecycle==='pause'?m.resumeRendering():m.show();await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('a queued request behind a newly committed unbounded loop is handed off',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.requestReviewedState(2,{force:true});await flushReviewed();m.layeredMetadata.tracked_animations[3].playback='loop';
 let finish;m.prepareReviewedEntry=index=>index===3?new Promise(r=>finish=r):Promise.resolve([{image:{}}]);
 m.requestReviewedState(3);m.finishReviewedAction();m.requestReviewedState(5);assert.equal(m._reviewedQueued.index,5);
 finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,5);
});

for(const playback of ['once','loop'])test(`reviewed click ${playback} lifetime begins on commit after slow preparation`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[2].playback=playback;
 let finish;m.prepareReviewedEntry=()=>new Promise(r=>finish=r);m.handleClick(avatarClickEvent());
 assert.equal(m.clickTimer,null);f.advance(2000);assert.equal(m.layeredSlotStack().at(-1)?.kind,'click');
 finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,2);assert.equal(m.layeredAnimationStart,2000);
 m.prepareReviewedEntry=async()=>[{image:{}}];m._trackedPlayback.lastIndex=1;f.advance(4000);m.reviewedPlaybackTick(4000);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.layeredSlotStack().length,0);
});


test('resuming an invalidated click preserves newer accepted queued work',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[2].name='click';m.container={classList:{contains(){return false}},style:{display:'block'}};
 m.setLayeredTransientSlot('click');await flushReviewed();m.requestReviewedState(3,{emotion:'happy'});assert.equal(m._reviewedQueued.index,3);
 m.pauseRendering();m.resumeRendering();await flushReviewed();assert.equal(m.layeredStateIndex,3);
});


test('released pending speech slot preserves an accepted independent queued action',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.requestReviewedState(2,{force:true});await flushReviewed();m.layeredMetadata.state_catalog[4].name='talking';
 let finish;m.prepareReviewedEntry=index=>index===4?new Promise(r=>finish=r):Promise.resolve([{image:{}}]);
 m.setLayeredTransientSlot('talking');m.requestReviewedState(3);assert.equal(m._reviewedQueued.index,3);
 m.clearLayeredTransientSlot('talking');assert.equal(m._reviewedQueued.index,3);
 finish([{image:{}}]);await flushReviewed();m._trackedPlayback.lastIndex=1;f.advance(2200);m.reviewedPlaybackTick(2200);await flushReviewed();
 assert.equal(m.layeredStateIndex,3);
});

test('pending reviewed emotion survives speech-slot completion and idle commit',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setLayeredTransientSlot('talking');await flushReviewed();m.isSpeaking=true;
 assert.equal(m.setEmotion('happy'),true);await flushReviewed();assert.equal(m.layeredStateIndex,4);assert.equal(m.pendingEmotion.name,'happy');
 m.isSpeaking=false;m.clearLayeredTransientSlot('talking');await flushReviewed();assert.equal(m.currentEmotion,null);
 assert.equal(m.flushPendingEmotion(),true);await flushReviewed();assert.equal(m.currentEmotion,'happy');assert.ok([2,3].includes(m.layeredStateIndex));
});

test('a never-finishing later reviewed frame times out and clears its pending slot',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const data=m.layeredMetadata.tracked_animations[2];data.frames=Array.from({length:8},(_,i)=>({image:i+'.png',time_ms:i*100,duration_ms:100,x:0,y:0}));data.duration_ms=800;
 m.layeredStateIndex=2;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');m.requestTrackedFrame(7);assert.ok(m._trackedPlayback.pending.has(7));
 f.advance(15100);await flushReviewed();assert.equal(m._trackedPlayback.pending.has(7),false);assert.equal(m._trackedPlayback.retries.get(7).count,1);
});


for(const fallback of [true,false])test(`initial reviewed layer timeout settles through compatibility fallback (${fallback})`,async t=>{
 const f=await pendingInitialEntryFixture({pendingLayer:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 f.advance(17001);await flushReviewed();const image=f.images.at(-1);assert.equal(image.url,'/compat.png');
 if(fallback){image.onload();await flushReviewed();f.finish();assert.equal(await f.loading,true);assert.equal(m.layeredImages.get(0),image);}
 else {f.advance(32002);await flushReviewed();assert.equal(await f.loading,false);}
});

test('a later reviewed mouth plate decode timeout never publishes an unmatched body',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const data=m.layeredMetadata.tracked_animations[2];data.speech_mouth_patches=true;
 data.frames=Array.from({length:8},(_,i)=>({image:i+'.png',time_ms:i*100,duration_ms:100,x:0,y:0,mouth_patch:{image:'mouth/'+i+'.png'}}));data.duration_ms=800;
 m.layeredStateIndex=2;m.initializeTrackedPlayback(m.layeredMetadata,'/model/meta.json');m.requestTrackedFrame(7);
 for(const image of f.images){if(image.url.includes('mouth/'))image.decode=()=>new Promise(()=>{});image.onload();}
 await flushReviewed();assert.equal(m._trackedPlayback.cache.has(7),false);
 f.advance(15100);await flushReviewed();assert.equal(m._trackedPlayback.pending.has(7),false);assert.equal(m._trackedPlayback.retries.get(7).count,1);assert.equal(m._trackedPlayback.cache.has(7),false);
});


for(const lifecycle of ['pause','hide'])test(`reviewed pending emotion accepted during speech survives ${lifecycle} at voice end`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';m.config.state_priority='talking';
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.setLayeredTransientSlot('talking');await flushReviewed();m.isSpeaking=true;m.setEmotion('happy');
 lifecycle==='pause'?m.pauseRendering():m.hide();m.isSpeaking=false;m.clearLayeredTransientSlot('talking');m.flushPendingEmotion();
 assert.equal(m.pendingEmotion?.name,'happy');lifecycle==='pause'?m.resumeRendering():m.show();await flushReviewed();assert.equal(m.currentEmotion,'happy');
});

for(const priority of ['talking','emotion'])test(`speech slot preempts an incomplete emotion only for ${priority} priority`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());m.config.state_priority=priority;
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 f.advance(300);m.setLayeredTransientSlot('talking');await flushReviewed();assert.equal(m.layeredStateIndex,priority==='talking'?4:2);
});

for(const timing of ['remaining','expired','unlimited','paused','paused-remaining','hidden'])test(`speech slot restores original loop emotion return policy (${timing})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='loop';
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy',timing==='unlimited'?{durationMs:0}:{});await flushReviewed();const deadline=m._reviewedReturnDeadline;
 f.advance(1000);m.setLayeredTransientSlot('talking');await flushReviewed();assert.equal(m.layeredStateIndex,4);
 if(['paused','paused-remaining','hidden'].includes(timing)){
  m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};
  m.startLayeredBlinkLoop=m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
  f.advance(2000);timing==='hidden'?m.hide():m.pauseRendering();
  f.advance(timing==='paused-remaining'?3000:7000);timing==='hidden'?m.show():m.resumeRendering();
 }
 else f.advance(timing==='expired'?6000:3000);
 m.clearLayeredTransientSlot('talking');await flushReviewed();
 if(timing==='expired'||timing==='paused'){assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);}
 else {assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m._reviewedReturnDeadline,timing==='hidden'?deadline+5000:deadline);if(timing==='unlimited')assert.equal(m._reviewedHoldLast,true);}
});

for(const lifecycle of ['pause','hide'])test(`initial idle rejection arriving during ${lifecycle} still recovers to another healthy idle`,async t=>{
 const f=await pendingInitialEntryFixture({realEntries:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 lifecycle==='pause'?m.pauseRendering():m.hide();f.entryImages[0].onerror(Error('idle A unavailable'));for(const image of f.entryImages.slice(1))image.onload();
 assert.equal(await f.loading,true);assert.ok(m._reviewedRecovery);
 m.reviewedChooseIdle=()=>1;m.prepareReviewedEntry=async()=>[{image:{}}];lifecycle==='pause'?m.resumeRendering():m.show();
 const recoveryAt=m._reviewedRecovery.at+1;f.advance(recoveryAt);m.reviewedPlaybackTick(recoveryAt);await flushReviewed();assert.equal(m.layeredStateIndex,1);
});

test('same-track request during initial preparation does not suppress alternate idle recovery',async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.requestReviewedState(m.layeredStateIndex);f.fail();assert.equal(await f.loading,true);assert.ok(m._reviewedRecovery);
});
for(const lifecycle of ['pause','hide'])test(`cancelled in-flight speech home preparation resynchronizes after ${lifecycle}`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.setLayeredTransientSlot('talking');await flushReviewed();assert.equal(m.layeredStateIndex,4);
 const prepare=m.prepareReviewedEntry;let complete;m.prepareReviewedEntry=()=>new Promise(r=>complete=r);
 m.clearLayeredTransientSlot('talking');assert.equal(m._reviewedPreparing,true);
 lifecycle==='pause'?m.pauseRendering():m.hide();assert.equal(m._reviewedSlotNeedsSync,m.layeredMetadata);
 complete([{image:{}}]);await flushReviewed();m.prepareReviewedEntry=prepare;
 lifecycle==='pause'?m.resumeRendering():m.show();await flushReviewed();assert.notEqual(m.layeredStateIndex,4);
});
test('emotion-priority speech respects active looping emotion at track zero',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.idle=[1];m.layeredMetadata.reviewed_actions.groups.happy=[0];
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';m.layeredMetadata.tracked_animations[0].playback='loop';
 m.layeredStateIndex=1;m.initializeTrackedPlayback(m.layeredMetadata,'/meta.json');m.setEmotion('happy',{durationMs:0});await flushReviewed();
 assert.equal(m.emotionIsActive(),true);assert.equal(m.layeredEmotionHeld(),true);m.isSpeaking=true;m.syncLayeredSpeechSlot();await flushReviewed();assert.equal(m.layeredStateIndex,0);
 m.clearEmotion();await flushReviewed();assert.equal(m.layeredEmotionHeld(),false);assert.equal(m.layeredStateIndex,4);
});

for(const succeeds of [true,false])test(`initial idle recovery survives failed replacement but ends on successful replacement (${succeeds})`,async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());let resolve,reject;
 m.prepareReviewedEntry=()=>new Promise((a,b)=>{resolve=a;reject=b});m.requestReviewedState(2,{force:true,emotion:'happy'});
 f.fail();assert.equal(await f.loading,true);assert.ok(m._reviewedRecovery);
 if(succeeds)resolve([{image:{}}]);else reject(Error('replacement unavailable'));await flushReviewed();
 if(succeeds){assert.equal(m.layeredStateIndex,2);assert.equal(m._reviewedRecovery,null);f.advance(2300);m.reviewedPlaybackTick(2300);await flushReviewed();assert.equal(m.layeredStateIndex,2);}
 else assert.ok(m._reviewedRecovery);
});
for(const lifecycle of ['active','pause','hide'])test(`clearing emotion hands ongoing speech to talking and restores idle home (${lifecycle})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.config.state_priority='emotion';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='loop';
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.setEmotion('happy',{durationMs:0});await flushReviewed();m.isSpeaking=true;m.syncLayeredSpeechSlot();assert.equal(m.layeredSlotStack().length,0);
 if(lifecycle==='pause')m.pauseRendering();if(lifecycle==='hide'){m.hide();m.isSpeaking=true;}m.clearEmotion();
 if(lifecycle==='pause')m.resumeRendering();if(lifecycle==='hide')m.show();await flushReviewed();assert.equal(m.layeredStateIndex,4);
 assert.equal(m.layeredSlotHomeIndex,0);assert.equal(m._reviewedSlotHomePolicy,null);
 m.isSpeaking=false;m.syncLayeredSpeechSlot();await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

for(const lifecycle of ['pause','hide'])test(`deferred clear preserves a newer pending emotion through ${lifecycle} and speech end`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.config.state_priority='talking';m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 lifecycle==='pause'?m.pauseRendering():m.hide();m.clearEmotion();m.isSpeaking=true;m.setEmotion('happy');const pending=m.pendingEmotion;assert.equal(pending.name,'happy');
 lifecycle==='pause'?m.resumeRendering():m.show();await flushReviewed();assert.equal(m.pendingEmotion,pending);assert.equal(m.layeredStateIndex,4);
 m.isSpeaking=false;m.syncLayeredSpeechSlot();m.flushPendingEmotion();await flushReviewed();assert.equal(m.currentEmotion,'happy');assert.ok([2,3].includes(m.layeredStateIndex));
});
for(const failure of [false,true])test(`clear emotion invalidates in-flight decode without rewinding talking (failure=${failure})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.config.state_priority='emotion';m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.isSpeaking=true;m.syncLayeredSpeechSlot();await flushReviewed();assert.equal(m.layeredStateIndex,4);const playback=m._trackedPlayback,start=m.layeredAnimationStart;
 let resolve,reject;m.prepareReviewedEntry=()=>new Promise((a,b)=>{resolve=a;reject=b});m.setEmotion('happy');assert.equal(m._reviewedPreparing,true);
 m.clearEmotion();assert.equal(m._reviewedPreparing,false);failure?reject(Error('old decode failed')):resolve([{image:{}}]);await flushReviewed();
 assert.equal(m.currentEmotion,null);assert.equal(m.layeredStateIndex,4);assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedRetry,null);
});
for(const independent of [false,true])test(`clear emotion retires queued/retry emotions while preserving independent work (${independent})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 const options=independent?{source:'slot:click'}:{emotion:'happy'};
 const queued={index:2,options},retry={index:2,options,at:250};m._reviewedQueued=queued;m._reviewedRetry=retry;
 m.clearEmotion({render:false});assert.equal(m._reviewedQueued,independent?queued:null);assert.equal(m._reviewedRetry,independent?retry:null);
});

for(const scenario of ['ordinary','held','paused','speaking','empty'])test(`clearing emotion preserves the full independent action handoff (${scenario})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.container={classList:{contains(){return false}},style:{display:'block'}};
 m.requestReviewedState(2,{force:true,emotion:'happy',...(scenario==='held'?{returnToDefaultAfterMs:0}:{})});await flushReviewed();
 if(scenario!=='empty')m.playLayeredAnimation(5);const queued=m._reviewedQueued;
 if(scenario==='paused')m.pauseRendering();if(scenario==='speaking'){delete m.syncLayeredSpeechSlot;m.isSpeaking=true;m.layeredMetadata.state_catalog[3].name='talking';}
 m.clearEmotion();if(scenario==='paused')m.resumeRendering();
 if(scenario!=='empty')assert.equal(m._reviewedQueued,queued);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();
 assert.equal(m.layeredStateIndex,scenario==='empty'?0:4);assert.equal(m.currentEmotion,null);
 if(scenario!=='empty'){f.advance(6000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(6000);await flushReviewed();assert.equal(m.layeredStateIndex,scenario==='speaking'?3:0);}
});

test('queued click returns to idle after clearing its saved emotion home',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());m.layeredMetadata.state_catalog[4].name='click';
 m.container={classList:{contains(){return false}},style:{display:'block'}};
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();m.showClickImage();const queued=m._reviewedQueued;assert.equal(m.layeredSlotHomeIndex,2);
 m.clearEmotion();assert.equal(m.layeredSlotHomeIndex,0);assert.equal(m._reviewedQueued,queued);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,4);
 f.advance(6000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(6000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
for(const queuedAction of [true,false])test(`committed speech returns to idle without reviving cleared emotion or losing independent work (queued=${queuedAction})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.config.state_priority='talking';m.layeredMetadata.state_catalog[4].name='talking';
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();m.isSpeaking=true;m.syncLayeredSpeechSlot();await flushReviewed();assert.equal(m.layeredStateIndex,4);
 if(queuedAction)m.playLayeredAnimation(4);const queued=m._reviewedQueued;
 m.clearEmotion();assert.equal(m.layeredSlotHomeIndex,0);m.isSpeaking=false;m.syncLayeredSpeechSlot();if(queuedAction)assert.equal(m._reviewedQueued,queued);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,queuedAction?3:0);
 if(queuedAction){f.advance(6000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(6000);await flushReviewed();assert.equal(m.layeredStateIndex,0);}
});

test('ending speech before clearing emotion retires the already queued home restoration',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;
 m.config.state_priority='talking';m.layeredMetadata.state_catalog[4].name='talking';
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();m.isSpeaking=true;m.syncLayeredSpeechSlot();await flushReviewed();assert.equal(m.layeredStateIndex,4);
 m.isSpeaking=false;m.syncLayeredSpeechSlot();assert.equal(m._reviewedQueued.index,2);assert.equal(m._reviewedQueued.options.source,'slot-home');
 m.clearEmotion();assert.equal(m._reviewedQueued.index,0);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
for(const independent of [false,true])test(`clearing emotion classifies queued and retry home requests without cancelling independent same-track work (${independent})`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();
 const options={source:independent?'api':'slot-home'},queued={index:2,options},retry={index:2,options,at:250};m._reviewedQueued=queued;m._reviewedRetry=retry;
 m.clearEmotion({render:false});assert.equal(m._reviewedQueued,independent?queued:null);assert.equal(m._reviewedRetry,independent?retry:null);
});
test('clearing emotion invalidates its home restoration already decoding',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());
 m.requestReviewedState(2,{force:true,emotion:'happy'});await flushReviewed();m.requestReviewedState(4,{force:true,source:'slot:talking'});await flushReviewed();
 let complete;m.prepareReviewedEntry=()=>new Promise(r=>complete=r);m.requestReviewedState(2,{force:true,source:'slot-home'});
 assert.ok(m._reviewedPreparingEmotion);const playback=m._trackedPlayback;m.clearEmotion({render:false});assert.equal(m._reviewedPreparing,false);
 complete([{image:{}}]);await flushReviewed();assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredStateIndex,4);
});

for(const cleanup of ['clear','voice-end'])for(const stage of ['queued','preparing','retry'])test(`implicit ${cleanup} preserves independent ${stage} through actual commit and completion`,async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());delete m.syncLayeredSpeechSlot;delete m.stopSpeakingMouthAnimation;
 f.advance(100);m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.tracked_animations[cleanup==='clear'?2:4].playback=stage==='queued'?'once':'loop';
 if(cleanup==='clear')m.requestReviewedState(2,{force:true,emotion:'happy'});else m.startSpeakingMouthAnimation();await flushReviewed();
 let resolve,reject,calls=0;m.prepareReviewedEntry=index=>index===3&&++calls===1?new Promise((a,b)=>{resolve=a;reject=b}):Promise.resolve([{image:{}}]);
 m.playLayeredAnimation(4);if(stage==='retry'){reject(Error('independent entry temporarily unavailable'));await flushReviewed();}
 const token=m._reviewedRequest,queued=m._reviewedQueued,retry=m._reviewedRetry;
 cleanup==='clear'?m.clearEmotion():m.stopSpeakingMouthAnimation();assert.equal(m._reviewedRequest,token);assert.equal(m._reviewedQueued,queued);assert.equal(m._reviewedRetry,retry);
 if(stage==='queued'){f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();resolve([{image:{}}]);}
 else if(stage==='preparing')resolve([{image:{}}]);
 else{f.advance(500);m.reviewedPlaybackTick(500);}
 await flushReviewed();assert.equal(m.layeredStateIndex,3);assert.equal(m.currentEmotion,null);
 f.advance(7000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(7000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
test('initial idle recovery yields to an independent replacement retry',async t=>{
 const f=await pendingInitialEntryFixture(),m=f.manager;t.after(()=>m.clearLayeredTimers());let reject;
 m.prepareReviewedEntry=()=>new Promise((_,r)=>reject=r);m.requestReviewedState(3,{force:true});f.fail();assert.equal(await f.loading,true);reject(Error('replacement needs retry'));await flushReviewed();
 assert.ok(m._reviewedRecovery);assert.equal(m._reviewedRetry.index,3);m.prepareReviewedEntry=async()=>[{image:{}}];const at=Math.max(m._reviewedRecovery.at,m._reviewedRetry.at)+1;
 f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();assert.equal(m.layeredStateIndex,3);assert.equal(m._reviewedRecovery,null);
});
test('leisure interruption hands off accepted independent work rather than replacing it with idle',async t=>{
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>m.clearLayeredTimers());const activity={owner:true,busy:false,proactiveEnabled:false,inputAt:0};f.window.getReviewedPNGTuberActivity=()=>activity;
 m.requestReviewedState(5,{force:true});await flushReviewed();m.playLayeredAnimation(4);assert.equal(m._reviewedQueued.index,3);activity.busy=true;
 f.advance(300);m.reviewedPlaybackTick(300);await flushReviewed();assert.equal(m.layeredStateIndex,3);
});

function closureFixture(t) {
 const f=realReviewedFixture({fakeTimers:true}),m=f.manager;t.after(()=>{m.stopSpeakingMouthAnimation();m.clearLayeredTimers()});delete m.syncLayeredSpeechSlot;delete m.stopSpeakingMouthAnimation;
 m.container={classList:{add(){},remove(){},contains(){return false}},style:{display:'block'}};m.attachLayeredHotkeys=m.attachLayeredPlayEvent=m.attachLayeredPointerTracking=()=>{};
 m.rememberDragScreenPoint=m.resetLayeredDragVelocity=m.setModelDraggingState=()=>{};m.checkAndSwitchDisplayAfterDrag=async()=>false;m.isDragCompletionCurrent=()=>true;
 m.recordDragHintPointerEdgeRelease=m.snapModelIntoScreen=m.saveOrStageCurrentConfig=async()=>{};m.image=null;
 m.layeredMetadata.state_catalog[4].name='talking';m.layeredMetadata.reviewed_actions.groups.drag=[5];return {...f,m};
}
for(const shared of [true,false])for(const playback of ['once','loop'])for(const duration of [0,1000,3000])for(const late of [false,true])test(`review nineteen: API home survives click and speech (shared=${shared}, ${playback}, duration=${duration}, late=${late})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.tracked_animations[2].playback=shared?playback:'loop';m.layeredMetadata.tracked_animations[4].playback='loop';
 const click=shared?2:3;m.layeredMetadata.state_catalog[click].name='click';m.layeredMetadata.tracked_animations[click].playback=playback;
 m.setSpeaking(true);await flushReviewed();m.playLayeredAnimation(3,{returnToDefaultAfterMs:duration});await flushReviewed();
 const deadline=m._reviewedReturnDeadline;assert.equal(m.layeredStateIndex,2);assert.equal(m._reviewedHoldLast,duration===0);
 f.advance(200);m.handleClick(avatarClickEvent());await flushReviewed();const body=m._trackedPlayback,start=m.layeredAnimationStart;
 const end=start+body.data.duration_ms+1;assert.equal(body.reviewedSlot.kind,'click');f.advance(end);body.lastIndex=body.data.frames.length-1;m.reviewedPlaybackTick(end);await flushReviewed();
 const expiredAtRelease=duration>0&&deadline<=end;
 if(shared){assert.equal(m.layeredStateIndex,4);if(!expiredAtRelease){assert.equal(m._reviewedSlotHomePolicy?.deadline,deadline);assert.equal(m._reviewedSlotHomePolicy?.holdLast,duration===0);}else assert.equal(m.layeredSlotHomeIndex,0);}
 if(late)f.advance(3500);m.setSpeaking(false);f.advance(late?3700:2500);await flushReviewed();
 assert.equal(m.layeredStateIndex,duration&&(late||expiredAtRelease)?0:2);assert.equal(m._reviewedReturnDeadline,duration&&!late&&!expiredAtRelease?deadline:null);
 if(!duration)assert.equal(m._reviewedHoldLast,true);
 if(duration&&!late&&!expiredAtRelease){f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();assert.equal(m.layeredStateIndex,0);}
});
test('review nineteen: idle counters reset before speech decoding takes ownership',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback='loop';
 m.playLayeredAnimation(3,{returnToDefaultAfterMs:0});await flushReviewed();
 m.isSpeaking=true;m._reviewedIdleSince=12;m._reviewedPreserveIdleSince=34;m._reviewedIdleCycle=5;
 const prepare=m.prepareReviewedEntry;let finish;
 m.prepareReviewedEntry=index=>index===4?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.requestReviewedState(0,{force:true,returnToIdle:true});await flushReviewed();assert.equal(m._reviewedPreparingRequest.index,4);
 assert.equal(m._reviewedIdleSince,null);assert.equal(m._reviewedPreserveIdleSince,null);assert.equal(m._reviewedIdleCycle,0);
 finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,4);
});
for(const kind of ['click','drag'])for(const phase of ['preparing','queued','retry'])test(`review nineteen: deferred emotion respects transient ownership (${kind}, ${phase})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 const index=kind==='click'?3:5;m.layeredMetadata.state_catalog[index].name=kind;
 m.layeredMetadata.tracked_animations[4].playback=phase==='queued'?'once':'loop';m.layeredMetadata.tracked_animations[index].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion,prepare=m.prepareReviewedEntry;
 let finish,reject;m.prepareReviewedEntry=i=>i===index?new Promise((a,b)=>{finish=a;reject=b;}):prepare.call(m,i);
 f.advance(200);m.setLayeredTransientSlot(kind);
 if(phase==='retry'){reject(Error('transient entry unavailable'));await flushReviewed();}
 m.setSpeaking(false);f.advance(400);await flushReviewed();assert.equal(m.pendingEmotion,pending);
 if(phase==='queued'){f.advance(2200);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(2200);}
 if(phase==='retry'&&m._reviewedRetry){const at=m._reviewedRetry.at;f.advance(at);m.reviewedPlaybackTick(at);}
 finish([{image:{}}]);await flushReviewed();const body=m._trackedPlayback,start=m.layeredAnimationStart;
 assert.equal(m.layeredStateIndex,index);assert.equal(body.reviewedSlot.kind,kind);assert.equal(m.pendingEmotion,pending);
 m.reviewedPlaybackTick(start+100);await flushReviewed();assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);
 f.advance(start+body.data.duration_ms+1);if(kind==='click')m.reviewedPlaybackTick(start+body.data.duration_ms+1);else m.clearLayeredTransientSlot(kind);
 await flushReviewed();m.reviewedPlaybackTick(start+body.data.duration_ms+2);await flushReviewed();
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m.pendingEmotion,null);
});
for(const kind of ['click','drag'])for(const playback of ['once','loop'])for(const commit of ['before-stop','before-cleanup','after-cleanup'])test(`review nineteen: committed transient keeps deferred emotion (${kind}, ${playback}, ${commit})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 const index=kind==='click'?3:5;m.layeredMetadata.state_catalog[index].name=kind;m.layeredMetadata.tracked_animations[index].playback=playback;m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion,prepare=m.prepareReviewedEntry;
 let finish;m.prepareReviewedEntry=i=>i===index?new Promise(resolve=>finish=resolve):prepare.call(m,i);
 f.advance(200);m.setLayeredTransientSlot(kind);
 if(commit==='before-stop'){finish([{image:{}}]);await flushReviewed();}
 m.setSpeaking(false);
 if(commit==='before-cleanup'){finish([{image:{}}]);await flushReviewed();}
 f.advance(400);await flushReviewed();
 if(commit==='after-cleanup'){finish([{image:{}}]);await flushReviewed();}
 const body=m._trackedPlayback,start=m.layeredAnimationStart;assert.equal(m.layeredStateIndex,index);assert.equal(body.reviewedSlot.kind,kind);
 assert.equal(m.pendingEmotion,pending);assert.equal(m.flushPendingEmotion(),false);assert.equal(m.layeredAnimationStart,start);
 const end=start+body.data.duration_ms+1;f.advance(end);body.lastIndex=body.data.frames.length-1;
 if(kind==='click')m.reviewedPlaybackTick(end);else m.clearLayeredTransientSlot(kind);
 await flushReviewed();m.reviewedPlaybackTick(start+body.data.duration_ms+2);await flushReviewed();
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m.pendingEmotion,null);
});
test('review nineteen: stale playback slot does not block deferred emotion',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.state_catalog[3].name='click';
 m.layeredMetadata.tracked_animations[3].playback=m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});m.setLayeredTransientSlot('click');await flushReviewed();
 assert.equal(m._trackedPlayback.reviewedSlot.kind,'click');m.layeredTransientSlots=[];m.setSpeaking(false);f.advance(400);await flushReviewed();
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m.pendingEmotion,null);
});
for(const playback of ['once','loop'])test(`synchronous speech review: state-event speech owns the committed ${playback} until voice ends`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback=playback;
 f.window.dispatchEvent=event=>{if(event.type==='pngtuber-layered-state-changed'&&event.detail.stateIndex===4&&!m.isSpeaking)m.setSpeaking(true);};
 m.playLayeredAnimation(5,{force:true});await flushReviewed();
 const body=m._trackedPlayback,start=m.layeredAnimationStart,slot=m.layeredSlotStack().at(-1);
 assert.equal(m.isSpeaking,true);assert.equal(slot.kind,'talking');assert.equal(body.reviewedSlot,slot);
 f.advance(3000);body.lastIndex=body.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();
 assert.equal(m.layeredStateIndex,4);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);
 m.setSpeaking(false);m.reviewedPlaybackTick(3100);await flushReviewed();
 assert.ok(!m.layeredSlotStack().some(entry=>entry.kind==='talking'));
 if(playback==='once')assert.equal(m.layeredStateIndex,0);
});
test('synchronous speech review: a committed slot owns playback before the first draw and state event',async t=>{
 const f=closureFixture(t),m=f.m,observations=[];
 const observe=phase=>{if(m.layeredStateIndex===4)observations.push({phase,owned:m._trackedPlayback.reviewedSlot===m.layeredSlotStack().at(-1)});};
 m.drawLayeredState=()=>observe('draw');
 f.window.dispatchEvent=event=>{if(event.type==='pngtuber-layered-state-changed')observe('event');};
 m.setSpeaking(true);await flushReviewed();
 assert.ok(observations.some(row=>row.phase==='draw'));assert.ok(observations.some(row=>row.phase==='event'));
 assert.ok(observations.every(row=>row.owned),JSON.stringify(observations));
});
test('current review: expired shared idle emotion releases speech without retaining emotion identity',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.reviewed_actions.groups.happy=[0];m.layeredMetadata.state_catalog[0].name='talking';
 m.setEmotion('happy',{durationMs:500});await flushReviewed();m.setSpeaking(true);await flushReviewed();const start=m.layeredAnimationStart;
 f.advance(700);m.setSpeaking(false);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);assert.equal(m.layeredAnimationStart,start);
 assert.equal(m.reviewedLeisureEligible({proactiveEnabled:false,owner:true,busy:false}),true);
});
for(const durationMs of [0,1000])test(`home identity review: speech restores shared idle emotion identity (duration=${durationMs})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[0];m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy',{durationMs});await flushReviewed();const deadline=m._reviewedReturnDeadline;
 f.advance(200);m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredStateIndex,4);
 f.advance(400);m.setSpeaking(false);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,'happy');assert.equal(m.activeLayeredEmotionIndex,0);
 assert.equal(m._reviewedReturnDeadline,deadline);assert.equal(m._reviewedHoldLast,durationMs===0);
 m.config.state_priority='emotion';m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredStateIndex,0);m.setSpeaking(false);
 if(durationMs){f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);}
});
for(const ending of ['ordinary-idle','expired','decode-expired'])test(`home identity review: ${ending} still clears a shared idle emotion`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[0];m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy',{durationMs:1000});await flushReviewed();f.advance(200);m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredStateIndex,4);
 let release;
 if(ending==='decode-expired'){
  const prepare=m.prepareReviewedEntry;m.prepareReviewedEntry=index=>{if(index===0&&!release)return new Promise(resolve=>release=resolve);return prepare.call(m,index);};
 }
 if(ending==='ordinary-idle')m.requestReviewedState(0,{force:true,returnToIdle:true});
 else {f.advance(ending==='expired'?1200:400);m.setSpeaking(false);}
 if(ending==='decode-expired'){assert.equal(m._reviewedPreparing,true);f.advance(1200);release([{image:{}}]);}
 await flushReviewed();assert.equal(m.layeredStateIndex,ending==='ordinary-idle'?4:0);assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);
});
test('current review: explicit persistent emotion can commit onto a shared idle index',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.reviewed_actions.groups.happy=[0];m.config.state_priority='emotion';
 m.layeredMetadata.tracked_animations[3].playback='loop';
 m.requestReviewedState(3,{force:true});await flushReviewed();m.setEmotion('happy',{durationMs:0});await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,'happy');assert.equal(m.activeLayeredEmotionIndex,0);assert.equal(m._reviewedHoldLast,true);
 assert.equal(m.reviewedLeisureEligible({proactiveEnabled:false,owner:true,busy:false}),false);
});
test('current review: default once emotion replaces persistent hold policy on the same track',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='once';
 m.setEmotion('happy',{durationMs:0});await flushReviewed();const start=m.layeredAnimationStart;
 f.advance(300);m.setEmotion('happy');await flushReviewed();assert.equal(m._reviewedHoldLast,false);assert.equal(m.layeredAnimationStart,start);
 m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(3000);m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
for(const touch of [false,true])for(const stage of ['queued','preparing','retry'])for(const late of stage==='preparing'?['success','failure']:['none'])test(`review closure: cancelled ${touch?'pinch':'pointer'} ${stage} restores released speech home (${late})`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback=stage==='queued'?'once':'loop';m.setSpeaking(true);await flushReviewed();
 let resolve,reject;m.prepareReviewedEntry=index=>index===5?new Promise((a,b)=>{resolve=a;reject=b}):Promise.resolve([{image:{}}]);
 const gesture=touch?{changed:true}:{moved:true,pointerId:7};m[touch?'_touchZoomState':'_dragState']=gesture;m.showDragImage();
 if(stage==='retry'){reject(Error('controlled gesture retry'));await flushReviewed();}m.setSpeaking(false);
 if(touch)await m.endTouchZoom();else await m.endDrag({pointerId:7});
 if(stage==='preparing'){late==='success'?resolve([{image:{}}]):reject(Error('late cancelled decode'));}await flushReviewed();
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.isSpeaking,false);assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedRetry,null);assert.equal(m._reviewedSlotNeedsSync,null);
});
for(const successor of ['commit','replacement'])test(`review closure: old gesture cancellation cannot rewind a newer ${successor}`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();
 let resolve;m.prepareReviewedEntry=index=>index===5?new Promise(r=>resolve=r):Promise.resolve([{image:{}}]);const gesture={moved:true,pointerId:7};m._dragState=gesture;m.showDragImage();m.setSpeaking(false);
 if(successor==='commit'){m.requestReviewedState(3,{force:true});await flushReviewed();}
 else {m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));m.layeredStateIndex=3;m.initializeTrackedPlayback(m.layeredMetadata,'/replacement/meta.json');}
 const playback=m._trackedPlayback,start=m.layeredAnimationStart;await m.endDrag({pointerId:7});resolve([{image:{}}]);await flushReviewed();assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredStateIndex,3);assert.equal(m.layeredAnimationStart,start);
});
test('review closure: a successful independent drag consumes the deferred return and completes naturally',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();let resolve;
 m.prepareReviewedEntry=index=>index===5?new Promise(r=>resolve=r):Promise.resolve([{image:{}}]);m._dragState={moved:true,pointerId:7};m.showDragImage();m.setSpeaking(false);resolve([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,5);assert.equal(m._reviewedSlotNeedsSync,null);
 const playback=m._trackedPlayback,start=m.layeredAnimationStart;await m.endDrag({pointerId:7});assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
for(const entry of ['setSpeaking','mouth','analyser'])for(const phase of ['preparing','retry','committed'])for(const talkingPlayback of ['once','loop'])test(`review closure: ${entry} interrupts ${phase} click without replay (${talkingPlayback})`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[4].playback=talkingPlayback;let resolve,reject;
 m.prepareReviewedEntry=index=>index===2&&phase!=='committed'?new Promise((a,b)=>{resolve=a;reject=b}):Promise.resolve([{image:{}}]);m.handleClick(avatarClickEvent());
 if(phase==='retry'){reject(Error('controlled click retry'));await flushReviewed();}if(phase==='committed')await flushReviewed();
 if(entry==='setSpeaking')m.setSpeaking(true);else if(entry==='mouth')m.startSpeakingMouthAnimation();else m.startLipSync({fftSize:32,getByteTimeDomainData:buffer=>buffer.fill(128)});
 await flushReviewed();assert.equal(m.layeredStateIndex,4);assert.equal(m.layeredSlotHomeIndex,0);assert.ok(!m.layeredSlotStack().some(slot=>slot.kind==='click'));assert.notEqual(m._reviewedQueued?.options?.source,'slot:click');
 if(phase==='preparing'){resolve([{image:{}}]);await flushReviewed();}m.setSpeaking(false);f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.ok(!m.layeredSlotStack().some(slot=>slot.kind==='click'));assert.notEqual(m._reviewedQueued?.options?.source,'slot:click');
});
for(const playback of ['once','loop'])test(`review closure: first click on the current ${playback} gets a real slot owner and releases it`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[2].playback=playback;
 m.playLayeredAnimation(3,{returnToDefaultAfterMs:0});await flushReviewed();f.advance(400);m.handleClick(avatarClickEvent());await flushReviewed();
 assert.equal(m._trackedPlayback.reviewedSlot,m.layeredSlotStack().at(-1));assert.equal(m.layeredAnimationStart,400);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.ok(!m.layeredSlotStack().some(slot=>slot.kind==='click'));assert.notEqual(m._reviewedQueued?.options?.source,'slot:click');
});

for(const owner of ['leisure','visit'])for(const phase of ['preparing','retry'])for(const completion of phase==='preparing'?['success','failure']:['none'])test(`review closure: invalidated ${owner} ${phase} restores deferred home (${completion})`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();
 const activity={owner:true,busy:false,proactiveEnabled:false,inputAt:0};f.window.getReviewedPNGTuberActivity=()=>activity;
 let resolve,reject;m.prepareReviewedEntry=index=>index===(owner==='visit'?7:5)?new Promise((a,b)=>{resolve=a;reject=b}):Promise.resolve([{image:{}}]);
 if(owner==='visit')m.handleReviewedVisit({action:'departed',visit_id:'closure-visit',side:'guest'});
 else {m.isSpeaking=false;m.requestReviewedState(5,{source:'reviewed-leisure'});m.isSpeaking=true;}
 m.setSpeaking(false);if(phase==='retry'){reject(Error('controlled owner retry'));await flushReviewed();}
 if(owner==='visit')m.handleReviewedVisit({action:'ended',visit_id:'closure-visit',side:'guest',recovery:true});else activity.busy=true;
 if(phase==='preparing'){completion==='success'?resolve([{image:{}}]):reject(Error('invalidated owner failure'));await flushReviewed();}
 else {const at=m._reviewedRetry.at+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();}
 assert.equal(m.layeredStateIndex,0);assert.equal(m._reviewedRetry,null);assert.equal(m._reviewedSlotNeedsSync,null);
});

test('review closure: stopping lower speech does not rewind a newer active click',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();
 f.advance(100);m.handleClick(avatarClickEvent());await flushReviewed();const playback=m._trackedPlayback,start=m.layeredAnimationStart;
 f.advance(500);m.setSpeaking(false);await flushReviewed();assert.equal(m._trackedPlayback,playback);assert.equal(m.layeredAnimationStart,start);assert.equal(m.layeredSlotStack().at(-1).kind,'click');
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
test('review closure: a new click still explicitly restarts its committed click clock',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.handleClick(avatarClickEvent());await flushReviewed();const old=m.layeredSlotStack().at(-1);
 f.advance(500);m.handleClick(avatarClickEvent());await flushReviewed();assert.notEqual(m.layeredSlotStack().at(-1),old);assert.equal(m._trackedPlayback.reviewedSlot,m.layeredSlotStack().at(-1));assert.equal(m.layeredAnimationStart,500);
});

for(const lifecycle of ['pause','hide'])test(`review closure: ${lifecycle} preserves released speech home during return retry`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();
 m.prepareReviewedEntry=index=>index===0?Promise.reject(Error('home unavailable')):Promise.resolve([{image:{}}]);m.setSpeaking(false);await flushReviewed();assert.ok(m._reviewedRetry);
 lifecycle==='pause'?m.pauseRendering():m.hide();assert.equal(m._reviewedSlotNeedsSync,m.layeredMetadata);m.prepareReviewedEntry=async()=>[{image:{}}];
 lifecycle==='pause'?m.resumeRendering():m.show();await flushReviewed();assert.equal(m.layeredStateIndex,0);assert.equal(m._reviewedSlotNeedsSync,null);
});
test('review closure: same-index click release restores original deadline without rewinding',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[2].playback='loop';
 m.playLayeredAnimation(3,{returnToDefaultAfterMs:5000});await flushReviewed();const deadline=m._reviewedReturnDeadline;f.advance(100);m.handleClick(avatarClickEvent());await flushReviewed();const start=m.layeredAnimationStart;
 f.advance(3000);m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedReturnDeadline,deadline);assert.equal(m._trackedPlayback.reviewedSlot,null);
 f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});
test('review closure: exhausted uncommitted click preserves visible emotion and policy',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[3].name='click';m.layeredMetadata.tracked_animations[2].playback='loop';m.requestReviewedState(2,{emotion:'happy',returnToDefaultAfterMs:0});await flushReviewed();const playback=m._trackedPlayback;
 m.prepareReviewedEntry=index=>index===3?Promise.reject(Error('click unavailable')):Promise.resolve([{image:{}}]);m.handleClick(avatarClickEvent());await flushReviewed();
 for(let i=0;i<2;i++){assert.ok(m._reviewedRetry);const at=m._reviewedRetry.at+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();}
 assert.equal(m._trackedPlayback,playback);assert.equal(m.currentEmotion,'happy');assert.equal(m._reviewedHoldLast,true);assert.equal(m._reviewedRetry,null);assert.equal(m.layeredSlotStack().length,0);
});


test('remaining: once speech holds its last frame until real speech end but yields accepted work',async t=>{
 const f=closureFixture(t),m=f.m;m.setSpeaking(true);await flushReviewed();const slot=m.layeredSlotStack().at(-1);
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();
 assert.equal(m.layeredStateIndex,4);assert.equal(m._trackedPlayback.reviewedSlot,slot);assert.equal(m.isSpeaking,true);
 m.playLayeredAnimation(4);await flushReviewed();m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,3);
 m.setSpeaking(false);await flushReviewed();assert.equal(m.layeredStateIndex,3);
});


for(const playback of ['once','loop'])test(`cloud six: explicit same-index ${playback} owns home without restarting speech clock`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback=playback;m.setSpeaking(true);await flushReviewed();const start=m.layeredAnimationStart,old=m._trackedPlayback;
 f.advance(500);m.playLayeredAnimation(5,{returnToDefaultAfterMs:0});await flushReviewed();assert.equal(m._trackedPlayback,old);assert.equal(m.layeredAnimationStart,start);assert.equal(m._trackedPlayback.reviewedSlot,null);assert.equal(m.layeredSlotHomeIndex,4);
 m.setSpeaking(false);await flushReviewed();assert.equal(m.layeredStateIndex,4);assert.equal(m._reviewedHoldLast,true);
});
test('cloud six: speech adopts an already playing once track without resetting its clock',async t=>{
 const f=closureFixture(t),m=f.m;m.playLayeredAnimation(5);await flushReviewed();const start=m.layeredAnimationStart;
 f.advance(500);m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredAnimationStart,start);assert.equal(m._trackedPlayback.reviewedSlot,m.layeredSlotStack().at(-1));assert.equal(m._trackedPlayback.reviewedSlot.kind,'talking');
 f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);await flushReviewed();assert.equal(m.layeredStateIndex,4);m.setSpeaking(false);await flushReviewed();assert.equal(m.layeredStateIndex,4);
});
for(const touch of [false,true])test(`cloud six: exhausted held ${touch?'pinch':'pointer'} restores released speech emotion home`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[2].playback=m.layeredMetadata.tracked_animations[4].playback='loop';m.requestReviewedState(2,{emotion:'happy',returnToDefaultAfterMs:0});await flushReviewed();m.setSpeaking(true);await flushReviewed();
 m.prepareReviewedEntry=index=>index===5?Promise.reject(Error('unavailable drag')):Promise.resolve([{image:{}}]);m[touch?'_touchZoomState':'_dragState']=touch?{changed:true}:{moved:true,pointerId:7};m.showDragImage();m.setSpeaking(false);await flushReviewed();
 for(let i=0;i<2;i++){const at=m._reviewedRetry.at+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();}
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m._reviewedHoldLast,true);assert.equal(m._reviewedRetry,null);
});
for(const completes of [false,true])test(`cloud six: deferred speech arbitration after emotion clear respects independent success=${completes}`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';m.layeredMetadata.tracked_animations[2].playback=m.layeredMetadata.tracked_animations[4].playback='loop';m.requestReviewedState(2,{emotion:'happy',returnToDefaultAfterMs:0});await flushReviewed();m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredStateIndex,2);
 let release;m.prepareReviewedEntry=index=>index===5?new Promise(resolve=>release=resolve):Promise.resolve([{image:{}}]);m._dragState={moved:true,pointerId:7};m.showDragImage();m.clearEmotion();
 if(completes){release([{image:{}}]);await flushReviewed();}await m.endDrag({pointerId:7});await flushReviewed();
 assert.equal(m.layeredStateIndex,completes?5:4);if(!completes){assert.equal(m._trackedPlayback.reviewedSlot.kind,'talking');assert.equal(m.layeredSlotHomeIndex,0);release([{image:{}}]);await flushReviewed();m.setSpeaking(false);await flushReviewed();assert.equal(m.layeredStateIndex,0);}
});

test('cloud six: deferred slot reconciliation preserves an active click above speech',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.state_catalog[2].name='click';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.handleClick({target:null,preventDefault(){},stopPropagation(){}});await flushReviewed();
 const owner=m._trackedPlayback.reviewedSlot,start=m.layeredAnimationStart;assert.equal(owner.kind,'click');
 m._reviewedSlotNeedsSync=m.layeredMetadata;m.flushReviewedSlotSync();await flushReviewed();assert.equal(m.layeredStateIndex,2);assert.equal(m._trackedPlayback.reviewedSlot,owner);assert.equal(m.layeredAnimationStart,start);
});
test('cloud six: same-index slot requests retain speech ownership and original home',async t=>{
 const f=closureFixture(t),m=f.m;m.setSpeaking(true);await flushReviewed();const slot=m._trackedPlayback.reviewedSlot,start=m.layeredAnimationStart;
 m.requestReviewedState(4,{source:'slot:talking',reviewedSlot:slot});await flushReviewed();assert.equal(m._trackedPlayback.reviewedSlot,slot);assert.equal(m.layeredSlotHomeIndex,0);assert.equal(m.layeredAnimationStart,start);
});

test('latest review: idle emotion expiry clears identity without restarting the idle clock',async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.reviewed_actions.groups.happy=[0];m.config.state_priority='emotion';const start=m.layeredAnimationStart;
 m.setEmotion('happy',{durationMs:500});await flushReviewed();assert.equal(m.currentEmotion,'happy');assert.equal(m.activeLayeredEmotionIndex,0);
 f.advance(600);m.reviewedPlaybackTick(600);await flushReviewed();assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);assert.equal(m.layeredAnimationStart,start);
 assert.equal(m.reviewedLeisureEligible({proactiveEnabled:false,owner:true,busy:false}),true);
});
for(const playback of ['once','loop'])for(const end of [300,700])test('latest review: same-index '+playback+' speech suspends the old deadline and restores home at '+end,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.tracked_animations[4].playback=playback;m.playLayeredAnimation(5,{returnToDefaultAfterMs:500});await flushReviewed();const start=m.layeredAnimationStart,deadline=m._reviewedReturnDeadline;
 f.advance(100);m.setSpeaking(true);await flushReviewed();assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedReturnDeadline,null);assert.equal(m.layeredStateReturnTimer,null);
 f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();assert.equal(m.layeredStateIndex,4);assert.equal(m.isSpeaking,true);
 m.setSpeaking(false);await flushReviewed();
 if(end<deadline){assert.equal(m.layeredStateIndex,4);assert.equal(m._reviewedReturnDeadline,deadline);f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();}
 else if(playback==='once'){assert.equal(m._reviewedQueued.index,0);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(3000);m.reviewedPlaybackTick(3000);await flushReviewed();}
 assert.equal(m.layeredStateIndex,0);
});

for(const scenario of [
 {speech:'none',playback:'once',durationMs:350},
 {speech:'active',playback:'once'},
 {speech:'active',playback:'loop'},
 {speech:'active',playback:'once',durationMs:350},
 {speech:'active',playback:'loop',durationMs:0},
 {speech:'ended',playback:'once',durationMs:350},
 {speech:'emotion-priority',playback:'once',durationMs:350}
])test(`speech decode arbitration: same-index takeover ${JSON.stringify(scenario)}`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority=scenario.speech==='emotion-priority'?'emotion':'talking';
 m.layeredMetadata.tracked_animations[4].playback='loop';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback=scenario.playback;
 m.playLayeredAnimation(5,{force:true});await flushReviewed();assert.equal(m.layeredStateIndex,4);
 const body=m._trackedPlayback,start=m.layeredAnimationStart,prepare=m.prepareReviewedEntry;
 let finish,delayed=true;m.prepareReviewedEntry=index=>index===2&&delayed?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.setEmotion('happy',scenario.durationMs===undefined?{}:{durationMs:scenario.durationMs});assert.equal(typeof finish,'function');
 if(scenario.speech!=='none')m.setSpeaking(true);
 if(scenario.speech==='ended')m.setSpeaking(false);
 delayed=false;finish([{image:{name:'decoded happy'}}]);await flushReviewed();
 if(scenario.speech==='ended'){f.advance(300);await flushReviewed();}
 if(scenario.speech==='active'){
  assert.equal(m.layeredStateIndex,4);assert.equal(m.currentEmotion,null);
  assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);assert.equal(body.reviewedSlot.kind,'talking');
  assert.equal(m._reviewedPreparing,false);assert.equal(m.pendingEmotion.name,'happy');assert.equal(m.pendingEmotion.metadata,m.layeredMetadata);
  assert.equal(m.flushPendingEmotion(),false,'speech still owns the visible action');
  m.setSpeaking(false);f.advance(1000);await flushReviewed();
 }
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m.pendingEmotion,null);
 const duration=scenario.durationMs===undefined?(scenario.playback==='loop'?5000:null):scenario.durationMs;
 assert.equal(m._reviewedReturnDeadline,duration>0?m.layeredAnimationStart+duration:null);
 assert.equal(m._reviewedHoldLast,duration===0);
});

for(const first of ['loop','once'])for(const durationMs of [undefined,0,350])test(`deferred mixed emotion keeps caller duration (${first}, ${durationMs})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.layeredMetadata.reviewed_actions.groups.happy=[2,3];m.layeredMetadata.tracked_animations[2].playback=first;
 m.layeredMetadata.tracked_animations[3].playback=first==='loop'?'once':'loop';m._reviewedLast={happy:3};
 m.playLayeredAnimation(5,{force:true});await flushReviewed();
 const prepare=m.prepareReviewedEntry;let finish,delayed=true;
 m.prepareReviewedEntry=index=>index===2&&delayed?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.setEmotion('happy',durationMs===undefined?{}:{durationMs});m.setSpeaking(true);
 delayed=false;finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,4);
 m.setSpeaking(false);f.advance(1000);await flushReviewed();assert.equal(m.layeredStateIndex,3);
 const effective=durationMs===undefined?(first==='loop'?null:5000):durationMs;
 assert.equal(m._reviewedReturnDeadline,effective>0?m.layeredAnimationStart+effective:null);
 assert.equal(m._reviewedHoldLast,effective===0);
 if(durationMs===undefined&&first==='loop'){
  m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(3100);m.reviewedPlaybackTick(3100);await flushReviewed();
  assert.ok(m.layeredMetadata.reviewed_actions.groups.idle.includes(m.layeredStateIndex),'default once returns at its natural end');
 }
});

async function acceptedEmotionPhase(t,phase,options={}){
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback='loop';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 if(phase==='queued'){m.playLayeredAnimation(6,{force:true});await flushReviewed();}
 const prepare=m.prepareReviewedEntry;let finish,first=true;
 m.prepareReviewedEntry=index=>{
  if(index===2&&first){first=false;if(phase==='preparing')return new Promise(resolve=>finish=resolve);if(phase==='retry')return Promise.reject(Error('transient emotion decode failure'));}
  return prepare.call(m,index);
 };
 m.setEmotion('happy',options);await flushReviewed();
 assert.ok(phase==='preparing'?m._reviewedPreparing:phase==='queued'?m._reviewedQueued?.options.emotion:m._reviewedRetry?.options.emotion);
 return {...f,m,finish:async()=>{if(finish){finish([{image:{}}]);await flushReviewed();}}};
}
for(const phase of ['preparing','queued','retry'])for(const durationMs of [undefined,0,350])for(const cancel of ['none','clear','replace','model','clear-after'])test(`accepted emotion handoff (${phase}, ${durationMs}, ${cancel})`,async t=>{
 const f=await acceptedEmotionPhase(t,phase,durationMs===undefined?{}:{durationMs}),m=f.m;
 if(cancel==='clear')m.clearEmotion({render:false});
 if(cancel==='replace'){m.playLayeredAnimation(6,{force:true});await flushReviewed();}
 if(cancel==='model'){m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));m.initializeTrackedPlayback(m.layeredMetadata,'/replacement.json');}
 m.setSpeaking(true);await flushReviewed();await f.finish();
 if(cancel==='none'||cancel==='clear-after'){
  assert.equal(m.pendingEmotion?.name,'happy');assert.equal(m.pendingEmotion.metadata,m.layeredMetadata);assert.equal(m.pendingEmotion.options.durationMs,durationMs);
 }
 if(cancel==='clear-after')m.clearEmotion({render:false});
 m.setSpeaking(false);f.advance(1000);await flushReviewed();
 if(m._reviewedQueued?.options.emotion==='happy'){
  const end=m.layeredAnimationStart+m._trackedPlayback.data.duration_ms+1;m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();
 }
 if(cancel==='none'){
  assert.equal(m.currentEmotion,'happy');assert.equal(m.layeredStateIndex,2);
  assert.equal(m._reviewedReturnDeadline,durationMs>0?m.layeredAnimationStart+durationMs:null);assert.equal(m._reviewedHoldLast,durationMs===0);
 }else assert.notEqual(m.currentEmotion,'happy');
});
for(const order of ['queued-new-emotion','queued-new-action','preparing-new-emotion'])test(`accepted emotion handoff respects request replacement (${order})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.reviewed_actions.groups.angry=[3];
 m.playLayeredAnimation(6,{force:true});await flushReviewed();
 if(order==='preparing-new-emotion')m.setEmotion('angry',{durationMs:350});
 const prepare=m.prepareReviewedEntry;let finish;m.prepareReviewedEntry=index=>index===2?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.requestReviewedState(2,{force:true,emotion:'happy',emotionOptions:{durationMs:350},returnToDefaultAfterMs:350});
 if(order==='queued-new-emotion')m.setEmotion('angry',{durationMs:350});
 if(order==='queued-new-action')m.playLayeredAnimation(4);
 m.setSpeaking(true);await flushReviewed();finish([{image:{}}]);await flushReviewed();m.prepareReviewedEntry=prepare;
 assert.equal(m.pendingEmotion?.name,order==='queued-new-action'?undefined:order==='queued-new-emotion'?'angry':'happy');
 m.setSpeaking(false);f.advance(1000);await flushReviewed();
 if(m._reviewedQueued?.options.emotion){
  const end=m.layeredAnimationStart+m._trackedPlayback.data.duration_ms+1;m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();
 }
 if(order==='queued-new-action')assert.notEqual(m.currentEmotion,'happy');else assert.equal(m.currentEmotion,order==='queued-new-emotion'?'angry':'happy');
});

async function sameTrackEmotionPhase(t,phase,newer,emotionOptions={durationMs:350}){
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.reviewed_actions.groups.angry=[3];
 m.playLayeredAnimation(5,{force:true,returnToDefaultAfterMs:phase==='queued'?1500:500});await flushReviewed();
 const body=m._trackedPlayback,start=m.layeredAnimationStart,prepare=m.prepareReviewedEntry;let finish,reject,first=true;
 m.prepareReviewedEntry=index=>{
  if(phase!=='queued'&&index===2&&first){first=false;if(phase==='retry')return Promise.reject(Error('transient same-track emotion failure'));return new Promise((resolve,fail)=>{finish=resolve;reject=fail;});}
  return prepare.call(m,index);
 };
 m.setEmotion('happy',emotionOptions);assert.equal(m._reviewedQueued.options.emotion,'happy');
 if(phase!=='queued'){f.advance(start+500);await flushReviewed();assert.ok(phase==='retry'?m._reviewedRetry?.options.emotion:m._reviewedPreparing);}
 f.advance(start+600);
 if(newer==='emotion')m.setEmotion('angry',emotionOptions);
 if(newer==='action')m.playLayeredAnimation(4);
 f.advance(start+700);m.setSpeaking(true);await flushReviewed();
 return {...f,m,body,start,finish:async(fail=false)=>{if(finish){if(fail)reject(Error('obsolete emotion decode failed'));else finish([{image:{}}]);await flushReviewed();}}};
}
for(const phase of ['preparing','queued','retry'])for(const newer of ['none','emotion'])for(const durationMs of [undefined,0,350])test(`same-track speech selects current accepted emotion (${phase}, ${newer}, ${durationMs})`,async t=>{
 const f=await sameTrackEmotionPhase(t,phase,newer,durationMs===undefined?{}:{durationMs}),m=f.m;
 assert.equal(m.pendingEmotion?.name,newer==='emotion'?'angry':'happy');assert.equal(m.pendingEmotion.options.durationMs,durationMs);
 assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedRetry,null);assert.equal(m._reviewedQueued,null);
 await f.finish();
 assert.equal(m.pendingEmotion?.name,newer==='emotion'?'angry':'happy');
 assert.equal(m._trackedPlayback,f.body);assert.equal(m.layeredAnimationStart,f.start);assert.equal(m._trackedPlayback.reviewedSlot.kind,'talking');assert.equal(m._reviewedReturnDeadline,null);assert.equal(m.layeredStateReturnTimer,null);
 m.setSpeaking(false);f.advance(1000);await flushReviewed();
 if(m._reviewedQueued?.options.emotion){const end=m.layeredAnimationStart+m._trackedPlayback.data.duration_ms+1;m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();}
 assert.equal(m.currentEmotion,newer==='emotion'?'angry':'happy');assert.equal(m.pendingEmotion,null);
 assert.equal(m._reviewedReturnDeadline,durationMs>0?m.layeredAnimationStart+durationMs:null);assert.equal(m._reviewedHoldLast,durationMs===0);
});
for(const phase of ['preparing','retry'])test(`same-track speech retires an emotion replaced by independent work (${phase})`,async t=>{
 const f=await sameTrackEmotionPhase(t,phase,'action'),m=f.m;
 assert.equal(m.pendingEmotion,null);assert.equal(m._reviewedQueued.index,3);assert.equal(m._reviewedQueued.options.emotion,undefined);
 await f.finish();assert.equal(m.pendingEmotion,null);assert.equal(m._reviewedQueued.index,3);assert.equal(m._trackedPlayback,f.body);assert.equal(m.layeredAnimationStart,f.start);
 m.setSpeaking(false);f.advance(1000);await flushReviewed();
 m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;const end=f.start+f.body.data.duration_ms+1;f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();
 assert.equal(m.layeredStateIndex,3);assert.notEqual(m.currentEmotion,'happy');
});
for(const after of ['voice-ended','clear','model','action'])for(const fail of [false,true])test(`same-track speech ignores obsolete decode after ${after} (failure=${fail})`,async t=>{
 const f=await sameTrackEmotionPhase(t,'preparing','emotion'),m=f.m;
 if(after==='voice-ended'){m.setSpeaking(false);f.advance(1000);await flushReviewed();}
 if(after==='clear')m.clearEmotion({render:false});
 if(after==='model'){m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));m.initializeTrackedPlayback(m.layeredMetadata,'/replacement.json');}
 if(after==='action'){m.clearEmotion({render:false});m.playLayeredAnimation(6,{force:true});await flushReviewed();}
 const body=m._trackedPlayback,start=m.layeredAnimationStart,pending=m.pendingEmotion,queued=m._reviewedQueued,emotion=m.currentEmotion,request=m._reviewedRequest;
 await f.finish(fail);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);assert.equal(m.pendingEmotion,pending);assert.equal(m._reviewedQueued,queued);assert.equal(m.currentEmotion,emotion);assert.equal(m._reviewedRequest,request);
});

for(const phase of ['preparing','queued','retry','preparing-failure','queued-failure'])for(const policy of ['idle','persistent','remaining','expired'])test(`back-to-back speech preserves a pending home (${phase}, ${policy})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 const queued=phase.startsWith('queued');m.layeredMetadata.tracked_animations[2].playback='loop';m.layeredMetadata.tracked_animations[4].playback=queued?'once':'loop';
 if(policy!=='idle'){m.setEmotion('happy',{durationMs:policy==='persistent'?0:policy==='expired'?350:10000});await flushReviewed();}
 const home=m.layeredStateIndex,deadline=m._reviewedReturnDeadline;f.advance(150);m.setSpeaking(true);await flushReviewed();
 const body=m._trackedPlayback,start=m.layeredAnimationStart,prepare=m.prepareReviewedEntry;let finish,reject,first=true;
 m.prepareReviewedEntry=index=>{if(index===home&&first){first=false;if(phase.startsWith('preparing'))return new Promise((resolve,fail)=>{finish=resolve;reject=fail;});if(phase==='retry'||phase==='queued-failure')return Promise.reject(Error('controlled home retry'));}return prepare.call(m,index);};
 f.advance(200);m.setSpeaking(false);await flushReviewed();const pendingHome=queued?m._reviewedQueued:phase==='retry'?m._reviewedRetry:m._reviewedPreparingRequest;assert.equal(pendingHome.options.source,'slot-home');
 f.advance(250);m.setSpeaking(true);await flushReviewed();
 assert.equal(m.layeredSlotHomeIndex,home);if(policy!=='idle')assert.equal(m._reviewedSlotHomePolicy.deadline,deadline);
 if(finish){if(phase==='preparing-failure')reject(Error('obsolete home decode failed'));else finish([{image:{}}]);await flushReviewed();}
 const at=queued?start+body.data.duration_ms+1:700;f.advance(at);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(at);await flushReviewed();
 assert.equal(m.layeredStateIndex,4);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);assert.equal(m._reviewedReturnDeadline,null);assert.equal(m._reviewedQueued,null);
 m.setSpeaking(false);f.advance(at+200);await flushReviewed();
 assert.equal(m.layeredStateIndex,policy==='idle'||policy==='expired'?0:2);
 assert.equal(m.currentEmotion,policy==='idle'||policy==='expired'?null:'happy');
 if(policy==='persistent'||policy==='remaining'){assert.equal(m._reviewedReturnDeadline,deadline);assert.equal(m._reviewedHoldLast,policy==='persistent');}
});

for(const cancel of ['none','clear-before','replace-before','model-before','clear-after','model-after'])test(`different-track speech preserves only current pending emotion (${cancel})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback='loop';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 const prepare=m.prepareReviewedEntry;let finish,delayed=true;
 m.prepareReviewedEntry=index=>index===2&&delayed?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.setEmotion('happy',{durationMs:350});
 if(cancel==='clear-before')m.clearEmotion({render:false});
 if(cancel==='replace-before'){m.playLayeredAnimation(6,{force:true});await flushReviewed();}
 if(cancel==='model-before'){m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));m.initializeTrackedPlayback(m.layeredMetadata,'/replacement.json');}
 m.setSpeaking(true);await flushReviewed();delayed=false;finish([{image:{}}]);await flushReviewed();
 if(cancel==='none'){assert.equal(m.layeredStateIndex,4);assert.equal(m.pendingEmotion?.name,'happy');assert.equal(m.pendingEmotion.metadata,m.layeredMetadata);assert.equal(m.pendingEmotion.options.durationMs,350);}
 if(cancel==='clear-after')m.clearEmotion({render:false});
 if(cancel==='model-after'){m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));m.initializeTrackedPlayback(m.layeredMetadata,'/replacement.json');}
 m.setSpeaking(false);f.advance(1000);await flushReviewed();
 if(cancel==='none'){assert.equal(m.currentEmotion,'happy');assert.equal(m.layeredStateIndex,2);assert.equal(m._reviewedReturnDeadline,m.layeredAnimationStart+350);}
 else assert.notEqual(m.currentEmotion,'happy');
});

for(const moved of [false,true])test(`background position drag preserves tracked body clock (moved=${moved})`,async t=>{
 const f=closureFixture(t),m=f.m;m.layeredMetadata.reviewed_actions.groups.drag=[];
 m.layeredMetadata.tracked_animations[2].playback='loop';m.requestReviewedState(2,{force:true});await flushReviewed();
 const body=m._trackedPlayback,start=m.layeredAnimationStart;m.image={};m.hasMotionLayersForCurrentState=()=>true;
 const window={_modelManagerCurrentAvatarType:'pngtuber',pngtuberManager:m,getComputedStyle:element=>element.style};
 const document={readyState:'loading',addEventListener(){}};
 const adapterSource=fs.readFileSync(path.join(__dirname,'../../static/js/model_manager/background-model-drag.js'),'utf8');
 vm.runInNewContext(adapterSource,{window,document,console,Promise,Math});
 const adapter=window.ModelManagerBackgroundDragController.createBackgroundAdapter({target:m.container});assert.ok(adapter);
 f.advance(900);await adapter.finish(moved);
 assert.equal(m.layeredAnimationStart,start);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredStateIndex,2);
});

for(const phase of ['preparing-success','preparing-failure','retry'])for(const durationMs of [0,10000])test(`optional review: retiring superseded emotion preserves visible identity and home (${phase}, ${durationMs})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[4];m.layeredMetadata.reviewed_actions.groups.angry=[3];
 m.setEmotion('happy',{durationMs});await flushReviewed();assert.equal(m.currentEmotion,'happy');
 const body=m._trackedPlayback,start=m.layeredAnimationStart,deadline=m._reviewedReturnDeadline;
 const prepare=m.prepareReviewedEntry;let finish,reject;
 m.prepareReviewedEntry=index=>index===3?(phase==='retry'?Promise.reject(Error('retry emotion decode')):new Promise((resolve,fail)=>{finish=resolve;reject=fail;})):prepare.call(m,index);
 f.advance(150);m.playLayeredAnimation(4,{force:true,emotion:'angry',returnToDefaultAfterMs:0});await flushReviewed();
 assert.ok(phase==='retry'?m._reviewedRetry?.options.emotion:m._reviewedPreparingEmotion);
 f.advance(160);m.playLayeredAnimation(6);assert.equal(m._reviewedQueued.index,5);
 f.advance(170);m.setSpeaking(true);await flushReviewed();
 assert.equal(m.currentEmotion,'happy');assert.equal(m.activeLayeredEmotionIndex,4);
 assert.equal(m.layeredSlotHomeIndex,4);assert.equal(m._reviewedSlotHomePolicy.deadline,deadline);
 assert.equal(m._reviewedSlotHomePolicy.holdLast,durationMs===0);
 assert.equal(m._reviewedPreparing,false);assert.equal(m._reviewedRetry,null);assert.equal(m.pendingEmotion,null);
 assert.equal(m._reviewedQueued.index,5);assert.equal(m._trackedPlayback,body);assert.equal(m.layeredAnimationStart,start);
 if(finish){if(phase==='preparing-failure')reject(Error('obsolete decode'));else finish([{image:{}}]);await flushReviewed();}
 assert.equal(m.currentEmotion,'happy');assert.equal(m._reviewedQueued.index,5);
 m.setSpeaking(false);await flushReviewed();
 const end=start+body.data.duration_ms+1;body.lastIndex=body.data.frames.length-1;f.advance(end);m.reviewedPlaybackTick(end);await flushReviewed();
 assert.equal(m.layeredStateIndex,5);assert.notEqual(m.currentEmotion,'angry');
});

const hiddenPauseSchedules=[
 ['pause-hide-show-resume',[[2000,'pauseRendering'],[3000,'hide'],[4000,'show'],[4500,'resumeRendering']],0],
 ['pause-hide-resume-show',[[2000,'pauseRendering'],[3000,'hide'],[4000,'resumeRendering'],[4500,'show']],500],
 ['hide-pause-resume-show',[[2000,'hide'],[3000,'pauseRendering'],[4000,'resumeRendering'],[4500,'show']],1500],
 ['hide-pause-show-resume',[[2000,'hide'],[3000,'pauseRendering'],[4000,'show'],[4500,'resumeRendering']],1000],
 ['repeated-hidden-pauses',[[2000,'hide'],[2500,'pauseRendering'],[2600,'pauseRendering'],[3000,'resumeRendering'],[3500,'pauseRendering'],[4000,'resumeRendering'],[4500,'show']],1500],
];
for(const [name,schedule,hiddenMs] of hiddenPauseSchedules)for(const speech of [false,true])test(`optional review: only unpaused hidden time extends emotion deadlines (${name}, speech=${speech})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='loop';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy');await flushReviewed();const deadline=m._reviewedReturnDeadline;
 if(speech){f.advance(1000);m.setSpeaking(true);await flushReviewed();assert.equal(m._reviewedSlotHomePolicy.deadline,deadline);}
 for(const [at,method] of schedule){f.advance(at);m[method]();await flushReviewed();}
 assert.equal(speech?m._reviewedSlotHomePolicy.deadline:m._reviewedReturnDeadline,deadline+hiddenMs);
 if(speech){m.setSpeaking(false);await flushReviewed();}
 assert.equal(m.layeredStateIndex,2);assert.equal(m.currentEmotion,'happy');assert.equal(m._reviewedReturnDeadline,deadline+hiddenMs);
 f.advance(deadline+hiddenMs+1);m.reviewedPlaybackTick(deadline+hiddenMs+1);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);
});

test('optional review: paused then hidden emotion expires during speech without an extension',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[2].playback='loop';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setEmotion('happy');await flushReviewed();
 f.advance(1000);m.setSpeaking(true);await flushReviewed();f.advance(2000);m.pauseRendering();f.advance(3000);m.hide();
 f.advance(7000);m.show();f.advance(8000);m.resumeRendering();await flushReviewed();
 m.setSpeaking(false);await flushReviewed();
 assert.equal(m.layeredStateIndex,0);assert.equal(m.currentEmotion,null);assert.equal(m.activeLayeredEmotionIndex,null);
});

for(const mode of ['different','same','set-index','delayed','failed','newer-emotion'])test(`review nine: explicit action only retires older pending emotion on commit (${mode})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.reviewed_actions.groups.angry=[3];
 m.layeredMetadata.tracked_animations[4].playback=m.layeredMetadata.tracked_animations[5].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion;
 const prepare=m.prepareReviewedEntry;let finish,reject;if(['delayed','failed','newer-emotion'].includes(mode))m.prepareReviewedEntry=()=>new Promise((resolve,fail)=>{finish=resolve;reject=fail;});
 if(mode==='set-index')m.setLayeredStateIndex(4,{source:'api'});else m.playLayeredAnimation(mode==='same'?5:6);
 if(finish){assert.equal(m.pendingEmotion,pending);if(mode==='newer-emotion')m.setEmotion('angry',{durationMs:0});if(mode==='failed')reject(Error('uncommitted action'));else finish([{image:{}}]);}
 await flushReviewed();
 if(mode==='failed')assert.equal(m.pendingEmotion,pending);
 else if(mode==='newer-emotion')assert.equal(m.pendingEmotion.name,'angry');
 else assert.equal(m.pendingEmotion,null);
 m.prepareReviewedEntry=prepare;m.setSpeaking(false);f.advance(300);await flushReviewed();
 if(mode==='failed'){
  assert.equal(m.currentEmotion,null);assert.equal(m.pendingEmotion,pending);
  const at=m._reviewedRetry.at;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();
  assert.equal(m.layeredStateIndex,5);assert.equal(m.pendingEmotion,null);
 }
 else if(mode==='newer-emotion')assert.equal(m.currentEmotion,'angry');
 else assert.equal(m.layeredStateIndex,['same','set-index'].includes(mode)?4:5);
});

for(const expired of [false,true])test(`review nine: cancelled drag restores same-track speech home policy (expired=${expired})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback='loop';
 m.playLayeredAnimation(5,{returnToDefaultAfterMs:500});await flushReviewed();const deadline=m._reviewedReturnDeadline,start=m.layeredAnimationStart;
 f.advance(200);m.setSpeaking(true);await flushReviewed();
 const prepare=m.prepareReviewedEntry;let finish;m.prepareReviewedEntry=index=>index===5?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 f.advance(300);const gesture=m._dragState={moved:true};m.showDragImage();assert.ok(m._reviewedPreparingDrag);
 f.advance(400);m.setSpeaking(false);await flushReviewed();assert.equal(m._reviewedReturnDeadline,null);
 f.advance(expired?700:450);m.releaseReviewedDrag(gesture);m._dragState=null;await flushReviewed();
 if(expired)assert.equal(m.layeredStateIndex,0);
 else {assert.equal(m._reviewedReturnDeadline,deadline);assert.equal(m.layeredAnimationStart,start);f.advance(deadline+1);m.reviewedPlaybackTick(deadline+1);await flushReviewed();assert.equal(m.layeredStateIndex,0);}
 finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,0);
});

test('review nine: independent action still owns handoff after same-track speech release',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.tracked_animations[4].playback=m.layeredMetadata.tracked_animations[5].playback='loop';
 m.playLayeredAnimation(5,{returnToDefaultAfterMs:500});await flushReviewed();f.advance(200);m.setSpeaking(true);await flushReviewed();
 let finish;m.prepareReviewedEntry=()=>new Promise(resolve=>finish=resolve);m.playLayeredAnimation(6);m.setSpeaking(false);await flushReviewed();
 finish([{image:{}}]);await flushReviewed();assert.equal(m.layeredStateIndex,5);assert.equal(m._reviewedSlotNeedsSync,null);
 f.advance(900);m.reviewedPlaybackTick(900);await flushReviewed();assert.equal(m.layeredStateIndex,5);
});

for(const phase of ['preparing','queued','retry'])test(`speech handoff: deferred emotion waits for a newer independent ${phase} action`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];
 m.layeredMetadata.tracked_animations[4].playback=phase==='queued'?'once':'loop';
 m.layeredMetadata.tracked_animations[5].playback='loop';
 m.setSpeaking(true);await flushReviewed();f.advance(150);m.setEmotion('happy',{durationMs:0});
 const pending=m.pendingEmotion,prepare=m.prepareReviewedEntry;let finish,reject;
 m.prepareReviewedEntry=index=>index===5?new Promise((resolve,fail)=>{finish=resolve;reject=fail;}):prepare.call(m,index);
 f.advance(200);assert.equal(m.playLayeredAnimation(6),true);
 if(phase==='retry'){reject(Error('temporary entry failure'));await flushReviewed();assert.ok(m._reviewedRetry);}
 if(phase==='queued')assert.ok(m._reviewedQueued);else if(phase==='preparing')assert.ok(m._reviewedPreparing);
 f.advance(250);m.setSpeaking(false);f.advance(450);await flushReviewed();
 assert.equal(m.pendingEmotion,pending,'voice cleanup must retain the older emotion without replaying it');
 assert.equal(m.currentEmotion,null);
 if(phase==='queued'){f.advance(3000);m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;m.reviewedPlaybackTick(3000);}
 if(phase==='retry')m.reviewedPlaybackTick(450);
 assert.equal(m._reviewedPreparingRequest.index,5);
 finish([{image:{}}]);await flushReviewed();
 assert.equal(m.layeredStateIndex,5);assert.equal(m.pendingEmotion,null);
 m.reviewedPlaybackTick(3100);await flushReviewed();assert.equal(m.layeredStateIndex,5);
});

test('speech handoff: terminal independent failure releases the deferred emotion',async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.tracked_animations[4].playback='loop';
 m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion;
 const prepare=m.prepareReviewedEntry;let reject;
 m.prepareReviewedEntry=index=>index===5?new Promise((_,fail)=>reject=fail):prepare.call(m,index);
 m.playLayeredAnimation(6);m.setSpeaking(false);f.advance(300);await flushReviewed();
 assert.equal(m.pendingEmotion,pending);
 for(let attempt=0;attempt<3;attempt++){
  reject(Error('entry unavailable'));await flushReviewed();
  if(attempt<2){const at=m._reviewedRetry.at;f.advance(at);m.reviewedPlaybackTick(at);}
 }
 m.reviewedPlaybackTick(1000);await flushReviewed();
 assert.equal(m.currentEmotion,'happy');assert.equal(m.layeredStateIndex,2);assert.equal(m.pendingEmotion,null);
});

for(const scenario of ['api-ready-first','no-older-emotion','newer-emotion'])test(`speech handoff: acceptance ordering remains intact (${scenario})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';
 m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.reviewed_actions.groups.angry=[3];
 m.layeredMetadata.tracked_animations[4].playback=m.layeredMetadata.tracked_animations[5].playback='loop';
 m.setSpeaking(true);await flushReviewed();
 if(scenario!=='no-older-emotion')m.setEmotion('happy',{durationMs:0});
 const prepare=m.prepareReviewedEntry;let finish;
 m.prepareReviewedEntry=index=>index===5?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 m.playLayeredAnimation(6);
 if(scenario==='newer-emotion')m.setEmotion('angry',{durationMs:0});
 if(scenario==='api-ready-first'){finish([{image:{}}]);await flushReviewed();}
 m.setSpeaking(false);f.advance(300);await flushReviewed();
 if(scenario!=='api-ready-first'){finish([{image:{}}]);await flushReviewed();}
 assert.equal(m.layeredStateIndex,scenario==='newer-emotion'?3:5);
 assert.equal(m.currentEmotion,scenario==='newer-emotion'?'angry':null);
});

for(const [name,start,end,crossfade,bad,commit,expected] of [
 ['trimmed-tail',0,200,0,2,true,[0,1]],
 ['trimmed-head-tail',200,400,0,4,true,[2,3]],
 ['crossfade-tail',0,600,200,6,true,[2,3,4,0,5,1]],
 ['crossfade-required-head',0,600,200,0,false,[2,3,4,0,5,1]],
])test(`review nine: entry decodes only reachable loop samples (${name})`,async t=>{
 const f=closureFixture(t),m=f.m;m.playLayeredAnimation(3,{force:true});await flushReviewed();
 m.layeredMetadata=JSON.parse(JSON.stringify(m.layeredMetadata));
 const original=m.layeredMetadata.tracked_animations[0];
 m.layeredMetadata.tracked_animations[0]={...original,duration_ms:800,loop:{start_ms:start,end_ms:end,crossfade_ms:crossfade},frames:Array.from({length:8},(_,i)=>({time_ms:i*100,duration_ms:100,image:`crop-${i}.png`,x:20,y:25}))};
 delete m.prepareReviewedEntry;const offset=f.images.length;m.requestReviewedState(0,{force:true,reviewedIdleEntry:true});
 for(const image of f.images.slice(offset)){if(image.url.endsWith(`crop-${bad}.png`))image.onerror(Error('controlled frame failure'));else image.onload();}
 await flushReviewed();assert.equal(m.layeredStateIndex,commit?0:2);
 assert.deepEqual(Array.from(m.reviewedEntryIndices(m.layeredMetadata.tracked_animations[0])),expected);
});

for(const speaking of [false,true])test(`review nine: real leisure admission checks speech before committing (speaking=${speaking})`,async t=>{
 const f=closureFixture(t),m=f.m,events=[];f.window.getReviewedPNGTuberActivity=()=>({proactiveEnabled:false,owner:true,busy:false});
 f.window.dispatchEvent=event=>events.push(event);m.isSpeaking=speaking;const body=m._trackedPlayback;
 assert.equal(m.requestReviewedState(5,{source:'reviewed-leisure'}),!speaking);await flushReviewed();
 assert.equal(m.layeredStateIndex,speaking?0:5);
 if(speaking){assert.equal(m._trackedPlayback,body);assert.equal(events.length,0);}
 else assert.equal(events.filter(event=>event.type==='pngtuber-layered-state-changed').length,1);
});


for(const replacement of ['click','api'])test(`review five: pending emotion settles after replacement (${replacement})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 for(const index of [3,4,5])m.layeredMetadata.tracked_animations[index].playback='loop';
 m.layeredMetadata.state_catalog[3].name='click';
 m.setSpeaking(true);await flushReviewed();f.advance(150);m.setEmotion('happy',{durationMs:0});const pending=m.pendingEmotion;
 const prepare=m.prepareReviewedEntry;let finish;
 m.prepareReviewedEntry=index=>index===5?new Promise(resolve=>finish=resolve):prepare.call(m,index);
 f.advance(200);m.playLayeredAnimation(6);f.advance(250);m.setSpeaking(false);f.advance(450);await flushReviewed();assert.equal(m.pendingEmotion,pending);
 f.advance(500);if(replacement==='click')m.handleClick(avatarClickEvent());else m.playLayeredAnimation(4);await flushReviewed();
 finish([{image:{}}]);await flushReviewed();
 if(replacement==='click'){
  const at=m.layeredAnimationStart+m._trackedPlayback.data.duration_ms+1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();
 }
 m.reviewedPlaybackTick(4000);await flushReviewed();
 const retained=m.pendingEmotion===pending;
 m.setSpeaking(true);await flushReviewed();m.setSpeaking(false);f.advance(5000);await flushReviewed();
 assert.equal(retained,false,'an older pending emotion must not remain stranded after its owning request is replaced and the replacement ends');
});

for(const queuedKind of ['click','api'])test(`review five: terminal failure preserves newer queued ${queuedKind}`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];m.layeredMetadata.state_catalog[3].name='click';
 m.layeredMetadata.tracked_animations[4].playback='once';m.layeredMetadata.tracked_animations[3].playback='loop';
 m.setSpeaking(true);await flushReviewed();f.advance(150);m.setEmotion('happy',{durationMs:0});
 const prepare=m.prepareReviewedEntry;let reject;m.prepareReviewedEntry=index=>index===5?new Promise((_,fail)=>reject=fail):prepare.call(m,index);
 f.advance(200);m.playLayeredAnimation(6,{force:true});f.advance(250);m.setSpeaking(false);f.advance(450);await flushReviewed();
 if(queuedKind==='click')m.handleClick(avatarClickEvent());else m.playLayeredAnimation(4);
 const queued=m._reviewedQueued;assert.equal(queued.index,3);
 for(let attempt=0;attempt<3;attempt++){
  reject(Error('controlled independent entry failure'));await flushReviewed();
  if(attempt<2){const at=m._reviewedRetry.at;f.advance(at);m.reviewedPlaybackTick(at);}
 }
 assert.equal(m._reviewedQueued,queued,'terminal failure must not replace a newer accepted queued action with an older emotion');
 const at=m._reviewedRetry.at;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();
 assert.equal(m.layeredStateIndex,3,'the protected queued action must actually commit');
 if(queuedKind==='click')assert.equal(m._trackedPlayback.reviewedSlot.kind,'click');
});


for(const outcome of ['committed','cancelled'])test(`review five: drag replacement settles pending emotion (${outcome})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='talking';m.layeredMetadata.reviewed_actions.groups.happy=[2];
 m.layeredMetadata.tracked_animations[4].playback='loop';m.setSpeaking(true);await flushReviewed();m.setEmotion('happy',{durationMs:0});
 const prepare=m.prepareReviewedEntry;let finishApi,finishDrag;
 m.prepareReviewedEntry=index=>index===3?new Promise(resolve=>finishApi=resolve):index===5&&outcome==='cancelled'?new Promise(resolve=>finishDrag=resolve):prepare.call(m,index);
 m.playLayeredAnimation(4);m.setSpeaking(false);f.advance(400);await flushReviewed();assert.equal(m.pendingEmotion.name,'happy');
 const gesture=m._dragState={moved:true};m.showDragImage();await flushReviewed();
 if(outcome==='committed'){assert.equal(m.layeredStateIndex,5);assert.equal(m.pendingEmotion,null);}
 m.releaseReviewedDrag(gesture);m._dragState=null;await flushReviewed();m.reviewedPlaybackTick(500);await flushReviewed();
 if(finishDrag)finishDrag([{image:{}}]);finishApi([{image:{}}]);await flushReviewed();
 assert.equal(m.pendingEmotion,null);assert.notEqual(m.layeredStateIndex,3,'the replaced API decode must remain stale');
});

for(const mode of ['natural-once','deadline-once','deadline-loop','shared-idle-deadline','queued-control'])test(`review five: emotion expiry restores ongoing speech (${mode})`,async t=>{
 const f=closureFixture(t),m=f.m;m.config.state_priority='emotion';
 m.layeredMetadata.tracked_animations[4].playback='loop';
 m.layeredMetadata.tracked_animations[2].playback=mode==='deadline-loop'?'loop':'once';
 m.layeredMetadata.tracked_animations[5].playback='loop';
 const shared=mode==='shared-idle-deadline',emotionIndex=shared?0:2,deadline=mode.includes('deadline');
 m.layeredMetadata.reviewed_actions.groups.happy=[emotionIndex];
 m.setEmotion('happy',deadline?{durationMs:500}:{});await flushReviewed();
 m.setSpeaking(true);await flushReviewed();
 assert.equal(m.isSpeaking,true);assert.equal(m.layeredStateIndex,emotionIndex);
 if(mode==='queued-control')m.playLayeredAnimation(6);
 const at=m.layeredAnimationStart+(deadline?501:2001);
 m._trackedPlayback.lastIndex=m._trackedPlayback.data.frames.length-1;f.advance(at);m.reviewedPlaybackTick(at);await flushReviewed();
 assert.equal(m.layeredStateIndex,mode==='queued-control'?5:4);
});

test('idle breathing varies gently, pauses and keeps the feet and UI anchor still', () => {
    const { manager: m } = fixture();
    m.isLayeredActive = () => true;
    m.layeredMetadata = { settings: { states: [{ current_mc_anim: 'bouncy', current_mo_anim: 'bouncy' }] } };
    m.layeredBreathingStart = 100;
    assert.equal(m.stateHasModelMotion('idle'), false);
    assert.equal(m.stateHasModelMotion('talking'), true);
    m.image = { style: {}, clientHeight: 600 };
    m.getActivePlacement = () => ({ offsetX: 0, offsetY: 0, scale: 1 });
    const peaks = [];
    let peak = 0, rests = 0;
    for (let t = 100; t <= 40100; t += 50) {
        const breath = m.currentLayeredBreathingTransform(t);
        assert.equal(breath.y, 0);
        assert.ok(breath.scaleX >= 1 && breath.scaleX <= 1.0016);
        assert.ok(breath.scaleY >= 1 && breath.scaleY <= 1.0028);
        if (breath.scaleY === 1) {
            if (peak) peaks.push(peak);
            peak = 0;
            rests++;
        } else peak = Math.max(peak, breath.scaleY - 1);
        assert.equal(m.modelMotionTransform('idle', t).y, 0);
        for (const anchor of ['center', 'bottom_right']) {
            m.config.position_anchor = anchor;
            m.applyTransform(t);
            const extra = 600 * (m._appliedAnimScaleY - 1);
            const bottomShift = m._appliedAnimOffsetY + (anchor === 'center' ? extra / 2 : 0);
            assert.ok(Math.abs(bottomShift) < 1e-6);
        }
    }
    assert.ok(peaks.length >= 6 && peaks.length <= 8 && rests > 40);
    assert.ok(Math.max(...peaks) - Math.min(...peaks) > 0.0004);
    assert.ok(m.modelMotionTransform('talking', 40150).y < 0);
    m.layeredMetadata.runtime_features = { layered_breathing: false };
    assert.equal(m.currentLayeredBreathingTransform(42000).scaleY, 1);
    m.config.position_anchor = 'center';
    m.setAmbientMotion(8, -9);
    m.image.getBoundingClientRect = () => ({ left: 108, top: 11, width: 350, height: 600 });
    const rect = m.getStableAnchorRect();
    assert.equal(rect.left, 100);
    assert.equal(rect.top, 20);
});

test('a flat PNG reapplies motion cleared while rendering was paused', () => {
    const { manager: m } = fixture();
    m._trackedPlayback = null;
    m.image = { style: {} };
    m.container = { style: {} };
    m.getActivePlacement = () => ({ offsetX: 0, offsetY: 0, scale: 1 });
    m.setAmbientMotion(4, -6);
    const shifted = m.image.style.transform;
    m.pauseRendering();
    m.setAmbientMotion(0, 0);
    assert.equal(m.image.style.transform, shifted);
    m.resumeRendering();
    assert.match(m.image.style.transform, /translate\(0px, 0px\)/);
});
