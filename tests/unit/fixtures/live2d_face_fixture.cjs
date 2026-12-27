// The face layer on the real thing: bundled Cubism SDK, the host's own live2d-*.js and
// AvatarPerformance coordinator, the real face engine. Only the profile step (needs a GPU) is faked.
const path = require('node:path');
const vm = require('node:vm');
const { EventEmitter } = require('node:events');
const { read, loadRuntime, createMao } = require('./live2d_runtime_fixture.cjs');

// Every curve holds its value from the first frame, so a motion that stops leaves an obvious pose.
const motionData = (duration, curves, loop = false) => ({
    Version: 3,
    Meta: { Duration: duration, Fps: 30, FadeInTime: 0, FadeOutTime: 0, Loop: loop, AreBeziersRestricted: true,
        CurveCount: Object.keys(curves).length, TotalSegmentCount: Object.keys(curves).length,
        TotalPointCount: Object.keys(curves).length * 2, UserDataCount: 0, TotalUserDataSize: 0 },
    Curves: Object.entries(curves).map(([Id, v]) => ({ Target: 'Parameter', Id, FadeInTime: 0, FadeOutTime: 0, Segments: [0, v, 0, duration, v] }))
});
const MOTIONS = {
    happy: motionData(2, { ParamArmLA01: 12, ParamAngleX: 9 }),
    sad: motionData(2, { ParamArmRA01: 8 }),
    surprised: motionData(1, { ParamCheek: 1 }),
    angry: motionData(1, { ParamArmLA01: -9 }, true),
    Tap: motionData(1, { ParamArmLA01: 5, ParamArmRA01: -6 }),
    Preview: motionData(1, { ParamArmRA01: 7 }),
    PreviewAll: motionData(2, { ParamBodyAngleZ: 4, ParamHandLB: 1 }, true),      // the group the host plays a chosen idle motion in
};
const ARMS = ['ParamArmLA01', 'ParamArmRA01'];

async function createFaceFixture({ idle = false, bridgeSource = read('static/live2d/face/neko-face-bridge.js') } = {}) {
    const runtime = await loadRuntime(), ctx = runtime.context;
    ctx.document.body.classList.remove = () => {};
    // Timers follow the test clock and fire between frames.
    const timers = new Set();
    ctx.setTimeout = (fn, ms = 0) => { const h = { fn, at: ctx.clock + ms }; timers.add(h); return h; };
    ctx.clearTimeout = h => { timers.delete(h); };
    let paced = null;
    ctx.nekoFramePacing = { requestPacedFrame(fn) { paced = fn; return () => { if (paced === fn) paced = null; }; } };
    const run = (source, file) => vm.runInContext(source, ctx, { filename: path.resolve(__dirname, '../../..', file) });
    for (const file of ['static/live2d/live2d-emotion.js', 'static/avatar/avatar-performance-stage.js', 'static/live2d/face/neko-face.js']) run(read(file), file);
    ctx.module = { exports: {} };
    run(bridgeSource, 'static/live2d/face/neko-face-bridge.js');
    const bridge = ctx.module.exports;
    delete ctx.module;

    const f = createMao(runtime), api = ctx.PIXI.live2d, m = f.manager;
    const settings = new api.Cubism4ModelSettings({ ...f.settings, url: 'http://localhost/mao/model.model3.json',
        FileReferences: { ...f.settings.FileReferences, Expressions: [],
            Motions: Object.fromEntries(Object.keys(MOTIONS).map(g => [g, [{ File: g + '.motion3.json' }]])) } });
    const native = new api.Cubism4MotionManager(settings, { motionPreload: api.MotionPreloadStrategy.NONE });
    f.load = async group => runtime.sdk.Motion.create(MOTIONS[group]);
    native._loadMotion = (...args) => f.load(...args);
    const events = new EventEmitter();
    Object.assign(f.model.internalModel, { motionManager: native, settings, on: events.on.bind(events), off: events.off.bind(events) });
    f.model.motion = (...args) => native.startMotion(...args);
    Object.assign(m, { fileReferences: settings.json.FileReferences, emotionMapping: { expressions: {} }, resolveAssetPath: file => file });
    m.recordInitialParameters();
    m.installMouthOverride();
    ctx.live2dManager = m;
    ctx.NekoAdapter = { profile: async () => ({ report: [] }),
        toFaceOpts: () => ({ ids: { eyeLOpen: ['ParamEyeLOpen'], angleX: ['ParamAngleX'], mouthForm: ['ParamMouthForm'] } }) };

    // Same order as the bundled SDK: beforeMotionUpdate, motion, afterMotionUpdate, save, ..., core.update, load.
    f.modelFrame = () => {
        events.emit('beforeMotionUpdate');
        native.update(f.core, ctx.clock / 1000);
        events.emit('afterMotionUpdate');
        f.core.saveParameters();
        events.emit('beforeModelUpdate');
        f.core.update();
        f.core.loadParameters();
    };
    f.faceFrame = () => { const fn = paced; paced = null; if (fn) fn(); };
    f.tick = () => new Promise(resolve => setImmediate(resolve));
    f.frame = async (ms = 1000 / 30) => {
        ctx.clock += ms;
        for (const h of [...timers]) if (h.at <= ctx.clock && timers.delete(h)) h.fn();
        f.modelFrame();
        f.faceFrame();
        await f.tick();
    };
    f.frames = async n => { for (let i = 0; i < n; i++) await f.frame(); };
    f.seconds = s => f.frames(Math.ceil(s * 30));
    f.offset = id => Math.abs(f.value(id) - f.core.getParameterDefaultValue(f.core.getParameterIndex(id)));
    f.playing = () => (native.state.currentPriority > 1 ? native.state.currentGroup : null);
    f.setRandom = fn => { vm.runInContext('Math', ctx).random = fn; };
    f.starts = [];
    native.on('motionStart', group => f.starts.push({ group, held: !!bridge._B.session }));
    const releaseCore = f.release;
    f.release = () => { bridge._B.face && ctx.NekoFaceBridge.detach(); m._cancelAvatarOperations(); native.destroy(); releaseCore(); };
    Object.assign(f, { ctx, bridge, B: bridge._B, m, native, coordinator: ctx.AvatarPerformance.getDefaultCoordinator() });
    // What the main page does with an idle motion the user chose in the model manager.
    f.chooseIdle = async (autoPicked = false) => {
        (await native.loadMotion('PreviewAll', 0)).setIsLoop(true);
        m._userIdleAnimations = ['PreviewAll.motion3.json']; m._userIdleAutoPicked = autoPicked;
        await native.startMotion('PreviewAll', 0, 1);
    };
    if (idle) await f.chooseIdle();
    await bridge._attachNow(m, f.model, '');
    await f.frame();
    return f;
}

module.exports = { createFaceFixture, motionData, MOTIONS, ARMS };
