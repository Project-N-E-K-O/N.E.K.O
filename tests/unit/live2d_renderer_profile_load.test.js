const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');
const { loadRuntime, createMao } = require('./fixtures/live2d_runtime_fixture.cjs');

const PROJECT_ROOT = path.resolve(__dirname, '..', '..');
const LIVE2D_CORE_SRC = fs.readFileSync(path.join(PROJECT_ROOT, 'static', 'live2d', 'live2d-core.js'), 'utf8');

// 走真实的 _configureLoadedModel：桌宠窗口里 Cubism renderer 的每帧
// saveProfile/restoreProfile 必须在模型配置完成后被跳过（#3593）。
const runtimePromise = loadRuntime();

async function configureWithRenderer({ pet }) {
    const runtime = await runtimePromise;
    const f = createMao(runtime);
    const previousPet = runtime.context.__NEKO_IS_ELECTRON_PET__;
    runtime.context.__NEKO_IS_ELECTRON_PET__ = pet;
    const calls = { save: 0, restore: 0 };
    const renderer = {
        saveProfile() { calls.save++; },
        restoreProfile() { calls.restore++; },
        // 与 vendored Cubism renderer 一致：drawModel 内部包一层 save/restore
        drawModel() { this.saveProfile(); this.restoreProfile(); },
    };
    f.model.internalModel.renderer = renderer;
    // 只替换 UI/渲染时序相关的依赖，_configureLoadedModel 本体照常执行
    f.manager.pixi_app = { stage: { addChild() {}, removeChild() {} },
        ticker: { start() {}, stop() {} }, view: { style: {} } };
    f.manager.applyModelSettings = () => {};
    f.manager.recordInitialParameters = () => {};
    f.manager._preTickPhysics = async () => {};
    f.manager._waitForModelVisualStability = async () => {};
    f.manager._loadModelDirectoryParameters = async () => ({});
    const options = { minimalEmbed: true, loadEmotionMapping: false, suppressPersistentExpressions: true,
        suppressInitialIdle: true, preferences: { parameters: {} } };
    try {
        await f.manager._configureLoadedModel(f.model, f.manager._lastLoadedModelPath, options, 0);
        assert.equal(f.manager._modelLoadState, 'ready');
        renderer.drawModel();
        return { calls, manager: f.manager };
    } finally {
        runtime.context.__NEKO_IS_ELECTRON_PET__ = previousPet;
        f.release();
    }
}

test('Electron 桌宠窗口：模型配置完成后 drawModel 不再 save/restore WebGL profile', async () => {
    const { calls, manager } = await configureWithRenderer({ pet: true });
    assert.equal(calls.save, 0);
    assert.equal(calls.restore, 0);
    assert.equal(manager._rendererProfileOptimized, true);
});

test('非桌宠页面：模型配置完成后 drawModel 仍然 save/restore WebGL profile', async () => {
    const { calls, manager } = await configureWithRenderer({ pet: false });
    assert.equal(calls.save, 1);
    assert.equal(calls.restore, 1);
    assert.equal(manager._rendererProfileOptimized, false);
});

function createSkipManager({ pet = false, linuxX11 = false } = {}) {
    const PIXI = {
        live2d: { Live2DModel: class Live2DModel {} },
        Ticker: { shared: {}, system: {} },
    };
    const window = {
        PIXI,
        __NEKO_IS_ELECTRON_PET__: pet === true,
        __NEKO_DESKTOP_RUNTIME__: linuxX11 ? { isLinuxX11: true } : undefined,
        innerWidth: 1920,
        innerHeight: 1080,
        screen: { width: 1920, height: 1080 },
        devicePixelRatio: 1,
        location: { hostname: 'localhost', pathname: '/' },
        navigator: { userAgent: 'node' },
        localStorage: { getItem() { return null; }, setItem() {} },
        addEventListener() {},
        removeEventListener() {},
        dispatchEvent() { return true; },
    };
    const document = {
        hidden: false,
        readyState: 'complete',
        getElementById() { return null; },
        addEventListener() {},
        createElement() { return { style: {} }; },
        body: { classList: { contains() { return false; } } },
    };
    const sandbox = {
        window,
        document,
        PIXI,
        console: { log() {}, warn() {}, error() {}, info() {}, debug() {} },
        performance: { now: () => 0 },
        navigator: window.navigator,
        localStorage: window.localStorage,
        setTimeout() { return 0; },
        clearTimeout() {},
        setInterval() { return 0; },
        clearInterval() {},
        requestAnimationFrame() { return 0; },
        cancelAnimationFrame() {},
        CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
    };
    sandbox.globalThis = sandbox;
    sandbox.self = sandbox;
    vm.createContext(sandbox);
    vm.runInContext(LIVE2D_CORE_SRC, sandbox, { filename: 'live2d-core.js' });
    return new window.Live2DManager();
}

function makeSkipModel() {
    const calls = { save: 0, restore: 0 };
    const renderer = {
        saveProfile() { calls.save++; },
        restoreProfile() { calls.restore++; },
        drawModel() { this.saveProfile(); this.restoreProfile(); },
    };
    return { model: { internalModel: { renderer } }, renderer, calls };
}

test('Electron 桌宠窗口跳过 Cubism 每帧 profile save/restore（#3593）', () => {
    const mgr = createSkipManager({ pet: true });
    const { model, renderer, calls } = makeSkipModel();
    mgr._optimizeRendererProfile(model);
    renderer.drawModel();
    assert.equal(calls.save, 0);
    assert.equal(calls.restore, 0);
    assert.equal(renderer.__nekoProfileOptimized, true);
    assert.equal(mgr._rendererProfileOptimized, true);
    assert.equal(typeof renderer.__nekoOriginalSaveProfile, 'function');
    assert.equal(typeof renderer.__nekoOriginalRestoreProfile, 'function');
});

test('Linux X11 桌面运行时仍然跳过 profile save/restore', () => {
    const mgr = createSkipManager({ linuxX11: true });
    const { model, renderer, calls } = makeSkipModel();
    mgr._optimizeRendererProfile(model);
    renderer.drawModel();
    assert.equal(calls.save, 0);
    assert.equal(calls.restore, 0);
});

test('非桌宠、非 X11 页面（模型管理器、预览页、开发单窗口）保持原 save/restore', () => {
    const mgr = createSkipManager();
    const { model, renderer, calls } = makeSkipModel();
    mgr._optimizeRendererProfile(model);
    renderer.drawModel();
    assert.equal(calls.save, 1);
    assert.equal(calls.restore, 1);
    assert.equal(renderer.__nekoProfileOptimized, undefined);
    assert.equal(mgr._rendererProfileOptimized, false);
});

test('重复调用不会把空函数存成原函数', () => {
    const mgr = createSkipManager({ pet: true });
    const { model, renderer } = makeSkipModel();
    const originalSave = renderer.saveProfile;
    mgr._optimizeRendererProfile(model);
    mgr._optimizeRendererProfile(model);
    assert.equal(renderer.__nekoOriginalSaveProfile, originalSave);
});

test('renderer 缺失或不带 save/restore 时安全跳过', () => {
    const mgr = createSkipManager({ pet: true });
    assert.doesNotThrow(() => mgr._optimizeRendererProfile(null));
    assert.doesNotThrow(() => mgr._optimizeRendererProfile({ internalModel: {} }));
    assert.doesNotThrow(() => mgr._optimizeRendererProfile({ internalModel: { renderer: {} } }));
    assert.equal(mgr._rendererProfileOptimized, false);
});
