const fs = require('fs');
const path = require('path');
const vm = require('vm');

function assert(condition, message) {
  if (!condition) throw new Error(message);
}

async function main() {
  const { pathToFileURL } = require('node:url');
  const THREE = await import(pathToFileURL(path.resolve(__dirname, '../../static/libs/three.module.js')).href);
  const activeTimers = new Set();
  let loadCalls = 0;
  let destroyCalls = 0;
  const container = { clientWidth: 200, clientHeight: 300 };
  const documentMock = {
    getElementById(id) {
      return id === 'ai-l2d-container' ? container : null;
    },
  };
  const windowMock = {
    THREE,
    AbortController,
    document: documentMock,
    innerWidth: 1280,
    innerHeight: 720,
    console: { log() {}, warn() {}, error() {} },
    setTimeout(callback, delay) {
      const id = setTimeout(() => {
        activeTimers.delete(id);
        callback();
      }, delay);
      activeTimers.add(id);
      return id;
    },
    clearTimeout(id) {
      activeTimers.delete(id);
      clearTimeout(id);
    },
    live2dManager: {
      currentModel: null,
      async initPIXI() {},
      loadModel() {
        loadCalls += 1;
        return new Promise(() => {});
      },
      pauseRendering() {},
      resumeRendering() {},
      destroy() { destroyCalls += 1; },
    },
  };
  global.window = windowMock;
  global.document = documentMock;

  const genericHostPath = path.resolve(
    __dirname,
    '../../static/game/sdk/neko-minigame-avatar-host.js',
  );
  const soccerHostPath = path.resolve(
    __dirname,
    '../../static/game/games/soccer/soccer-avatar-host.js',
  );
  vm.runInThisContext(fs.readFileSync(genericHostPath, 'utf8'), { filename: genericHostPath });
  // Replace only module acquisition; execute the actual soccer loader/controller.
  const soccerSource = fs.readFileSync(soccerHostPath, 'utf8')
    .replace("import('three/addons/loaders/GLTFLoader.js')", "window.loadTestVrmModule('loader')")
    .replace("import('@pixiv/three-vrm')", "window.loadTestVrmModule('vrm')");
  vm.runInThisContext(soccerSource, { filename: soccerHostPath });

  const host = windowMock.createSoccerAvatarHost();
  for (const failure of ['network', 'factory', 'cancelled', 'timeout', 'disposed', 'aborted']) {
    const owner = new AbortController();
    const error = Object.assign(new Error(failure), { code: failure });
    const base = { name: 'Fallback Neko', rendererAvailable: true,
      model: { type: 'mmd', path: '/neko.pmx' },
      fallbackModels: [{ type: 'vrm', path: '/neko.vrm' }, { type: 'live2d', path: '/neko.model3.json' }],
      languagePreference: { resolved: true, locale: 'ja' } };
    let released = 0;
    windowMock.NekoMiniGameDrawingAvatarHost = { create() {
      if (failure === 'factory') throw error;
      return { mount() {}, dispose() { released++; }, async getCharacter() {
        if (failure === 'aborted') owner.abort();
        throw error;
      } };
    } };
    const fallbackHost = windowMock.createSoccerAvatarHost({
      characterSource: { getCharacter: async () => base },
    });
    try {
      if (['network', 'factory'].includes(failure)) {
        const result = await fallbackHost.getCharacter(base.name, { signal: owner.signal });
        assert(result.name === base.name && result.model === null, 'failed metadata advertised the extended model');
        assert(JSON.stringify(result.fallbackModels) === JSON.stringify(base.fallbackModels), 'standard fallbacks were lost');
        assert(result.languagePreference.locale === 'ja', 'fallback lost the trusted language');
      } else {
        const caught = await fallbackHost.getCharacter(base.name, { signal: owner.signal }).catch(cause => cause);
        assert(caught === error, `${failure}: cancellation became a fallback success`);
      }
    } finally { fallbackHost.dispose(); }
    assert(released === (failure === 'factory' ? 0 : 1), 'supplemental host was not released');
  }
  const pendingMount = host.mount({
    slot: 'ai',
    model: { type: 'live2d', path: '/models/stuck.model3.json' },
    viewport: { mode: 'fixed', width: 200, height: 300 },
    fit: { mode: 'contain', align: 'bottom-center', padding: 0, scaleMultiplier: 1 },
    resize: { mode: 'fixed' },
  }).then(() => null, (error) => error);

  for (let index = 0; index < 10 && loadCalls === 0; index += 1) {
    await new Promise((resolve) => setImmediate(resolve));
  }
  assert(loadCalls === 1, 'Live2D model load did not reach the readiness wait');
  assert(activeTimers.size === 1, 'Live2D readiness polling did not own one tracked timer');

  host.dispose();
  const disposeError = await pendingMount;
  assert(disposeError?.code === 'cancelled',
    'disposing a pending soccer Live2D mount did not cancel its readiness wait');
  assert(activeTimers.size === 0, 'soccer Live2D readiness timer survived host disposal');
  assert(destroyCalls === 1, 'pending soccer Live2D manager was not disposed exactly once');

  const flush = async () => {
    for (let index = 0; index < 10; index += 1) {
      await new Promise((resolve) => setImmediate(resolve));
    }
  };
  // Execute the real manager load/fallback/token implementation. Only network,
  // PIXI setup and model configuration are replaced with deterministic gates.
  const live2dPath = path.resolve(__dirname, '../../static/live2d/live2d-model.js');
  const live2dSource = fs.readFileSync(live2dPath, 'utf8');
  // A load retires pending parameter reloads before it starts the download.
  const loadStart = live2dSource.indexOf('Live2DManager.prototype._invalidateParameterReloadTickets =');
  const loadEnd = live2dSource.indexOf('// 获取当前已加载的模型实例', loadStart);
  const loadModel = live2dSource.indexOf('Live2DManager.prototype.loadModel =');
  assert(loadStart !== -1 && loadModel > loadStart && loadEnd > loadModel, 'Live2D load implementation anchors missing');
  const originalFactory = windowMock.createSoccerAvatarHost;
  const originalSetTimeout = windowMock.setTimeout;
  const originalClearTimeout = windowMock.clearTimeout;
  for (const action of ['dispose', 'timeout', 'success']) {
    for (const stage of ['primary', 'fallback', 'fallback-after-cancel', 'configuration', 'rejection']) {
      if (action === 'success' && !['primary', 'configuration'].includes(stage)) continue;
      let now = 1000;
      const timers = new Map();
      const downloads = [];
      let finishConfiguration;
      let configured = 0;
      let published = 0;
      const configGate = new Promise(resolve => { finishConfiguration = resolve; });
      const model = {
        width: 200, height: 300, destroyed: false, releases: 0,
        internalModel: { settings: { url: '/models/late.model3.json' } },
        scale: { x: 1, y: 1, set() {} },
        destroy() { this.releases++; this.destroyed = true; },
      };
      class Live2DManager {
        constructor() { this._activeLoadToken = 0; this.currentModel = null; }
        async initPIXI() { this.pixi_app = {}; }
        _resetDerivedModelMetadata() {}
        async removeModel() { this.currentModel = null; }
        async _configureLoadedModel(_model, _path, _options, token) {
          if (!this._isLoadTokenActive(token)) return;
          if (stage === 'configuration') await configGate;
          if (this._isLoadTokenActive(token)) configured++;
        }
        pauseRendering() {}
        resumeRendering() {}
        destroy() {
          if (this.currentModel) this.currentModel.destroy();
          this.currentModel = null;
          this.pixi_app = null;
        }
      }
      windowMock.location = { pathname: '/soccer' };
      windowMock.setTimeout = callback => { const id = {}; timers.set(id, callback); return id; };
      windowMock.clearTimeout = id => timers.delete(id);
      const context = {
        window: windowMock, document: documentMock, console: windowMock.console,
        Date: { now: () => now }, clearTimeout: windowMock.clearTimeout,
        Live2DManager,
        Live2DModel: { from: requestedPath => new Promise((resolve, reject) => downloads.push({
          resolve(value) { value.internalModel.settings.url = requestedPath; resolve(value); }, reject,
        })) },
      };
      vm.runInNewContext(live2dSource.slice(loadStart, loadEnd), context, { filename: live2dPath });
      vm.runInNewContext(soccerSource, context, { filename: soccerHostPath });
      const manager = windowMock.live2dManager = new Live2DManager();
      const modelPath = stage === 'rejection'
        ? '/static/yui-lolita/yui-lolita.model3.json' : '/models/late.model3.json';
      const lateHost = windowMock.createSoccerAvatarHost({ onAvatarChanged() { published++; } });
      let settled = false;
      const mounting = lateHost.mount({
        slot: 'ai', model: { type: 'live2d', path: modelPath },
        viewport: { mode: 'fixed', width: 200, height: 300 },
        fit: { mode: 'contain' }, resize: { mode: 'fixed' },
      }).then(value => { settled = true; return value; }, error => { settled = true; return error; });
      await flush();
      assert(downloads.length === 1, `${action}/${stage}: primary download not started`);
      if (stage === 'fallback') {
        downloads[0].reject(new Error('primary failed'));
        await flush();
        assert(downloads.length === 2, 'fallback download not started');
      }
      if (stage === 'configuration') {
        downloads[0].resolve(model);
        await flush();
      }
      const tick = () => {
        for (const [id, callback] of [...timers]) { timers.delete(id); callback(); }
      };
      if (action === 'dispose') lateHost.dispose();
      if (action === 'timeout') { now += 20001; tick(); }
      await flush();
      if (action !== 'success') assert(settled, `${action}/${stage}: mount did not settle promptly`);
      const successor = { releases: 0, destroy() { this.releases++; } };
      if (stage === 'rejection') {
        // An abandoned error handler must not clear a newer load's state.
        manager._activeLoadToken++;
        manager.currentModel = successor;
      } else if (action === 'dispose') {
        windowMock.live2dManager = { currentModel: successor, destroy() { successor.destroy(); } };
      }
      if (stage === 'fallback-after-cancel') {
        // Unlike an already-started fallback, a superseded primary failure
        // cannot start a second download on behalf of the former owner.
        downloads[0].reject(new Error('late primary failure'));
        await flush();
        assert(downloads.length === 1, `${action}: cancelled load started a new fallback`);
      } else if (stage === 'rejection') downloads[0].reject(new Error('late default model failure'));
      else if (stage === 'configuration') finishConfiguration();
      else downloads.at(-1).resolve(model);
      await flush();
      tick();
      await flush();
      const result = await mounting;
      if (action === 'success') {
        assert(!result.code && published === 1 && configured === 1, `${stage}: healthy load failed`);
        lateHost.dispose();
      } else {
        assert(published === 0 && configured === 0, `${action}/${stage}: cancelled model configured or published`);
        assert(manager.currentModel === (stage === 'rejection' ? successor : null),
          `${action}/${stage}: late model retained or successor removed`);
      }
      assert(successor.releases === 0, `${action}/${stage}: late cleanup destroyed successor`);
      if (action === 'dispose' && stage !== 'rejection') {
        assert(windowMock.live2dManager.currentModel === successor, `${stage}: replacement manager changed`);
      }
      const noModelDelivered = stage === 'rejection' || stage === 'fallback-after-cancel';
      assert(model.releases === (noModelDelivered ? 0 : 1),
        `${action}/${stage}: unexpected model release count (${model.releases})`);
      assert(timers.size === 0, `${action}/${stage}: readiness timer leaked`);
      lateHost.dispose();
    }
  }
  windowMock.createSoccerAvatarHost = originalFactory;
  windowMock.setTimeout = originalSetTimeout;
  windowMock.clearTimeout = originalClearTimeout;
  for (const slot of ['player', 'ai']) {
    for (const stage of ['init', 'gltf', 'mood', 'idle', 'success']) {
      let release;
      let reached = false;
      const wait = () => {
        reached = true;
        return new Promise((resolve) => { release = resolve; });
      };
      const calls = { added: 0, animated: 0, idle: 0, changed: 0, disposed: 0, released: 0 };
      const vrm = { scene: new THREE.Mesh(new THREE.BoxGeometry(1, 4, 0.5)), meta: { metaVersion: '1' } };
      let manager;
      windowMock.VRMAnimation = class {
        constructor(owner) { this.manager = owner; }
        startLipSync(analyser) { calls.lipStarts = (calls.lipStarts || 0) + 1; calls.analyser = analyser; }
        stopLipSync() { calls.lipStops = (calls.lipStops || 0) + 1; calls.analyser = null; }
        async playVRMAAnimation() {
          calls.idle += 1;
          if (stage === 'idle') await wait();
        }
        dispose() { this.stopLipSync(); }
      };
      class Manager {
        constructor() {
          manager = this;
          this.core = { init: async () => {
            if (stage === 'init') await wait();
            this.scene = { add() { calls.added += 1; }, remove() {} };
            this.camera = new THREE.PerspectiveCamera(30, 1, 0.1, 2000);
            this.camera.position.z = 70;
            this.renderer = { domElement: { style: {} } };
          } };
          this.animation = new windowMock.VRMAnimation(this);
          this.expression = { loadMoodMap: async (modelName) => {
            calls.moodName = modelName;
            if (stage === 'mood') await wait();
          } };
        }
        startAnimateLoop() { calls.animated += 1; this.paused = false; }
        pauseRendering() { this.paused = true; }
        resumeRendering() { this.paused = false; }
        async playVRMAAnimation() {
          calls.idle += 1;
          if (stage === 'idle') await wait();
        }
        dispose() {
          calls.disposed += 1;
          if (this.currentModel) {
            calls.released += 1;
            this.currentModel = null;
          }
        }
      }
      windowMock.VRMManager = Manager;
      windowMock.loadTestVrmModule = async (name) => name === 'loader' ? {
        GLTFLoader: class {
          register() {}
          load(_path, resolve) {
            if (stage === 'gltf') wait().then(() => resolve({ userData: { vrm } }));
            else resolve({ userData: { vrm } });
          }
        },
      } : { VRMLoaderPlugin: class {}, VRMUtils: { deepDispose(scene) {
        assert(scene === vrm.scene, 'late disposal released a different scene');
        calls.released += 1;
      } } };
      const vrmHost = windowMock.createSoccerAvatarHost({ onAvatarChanged() { calls.changed += 1; } });
      const mount = vrmHost.mount({
        slot, model: { type: 'vrm', path: '/models/%E7%8C%AB%E5%A8%98%20%23%2520.VRM' },
        viewport: { mode: 'fixed', width: 200, height: 300 },
        fit: { mode: 'contain', align: 'bottom-center', padding: 0, scaleMultiplier: 1 },
        resize: { mode: 'fixed' },
      }).then((value) => value, (error) => error);
      await flush();
      if (stage === 'success') {
        const controller = await mount;
        assert(!controller.code && controller.getState().ready, `${slot}: healthy VRM mount failed`);
        assert(calls.moodName === '猫娘 #%20', 'mood mapping must decode URL basename exactly once');
        assert(calls.changed === 1 && calls.animated === 1, `${slot}: healthy VRM was not published`);
        const frame = { active: true, mouthFrame: { bins: Array(16).fill(100), rms: 0.2, sampleRate: 12000 } };
        await controller.setSpeechPlayback(frame);
        if (slot === 'player') {
          assert(!calls.lipStarts, 'the human player accepted assistant speech');
          vrmHost.dispose();
          assert(calls.released === 1, 'player VRM was not released');
          continue;
        }
        assert(calls.lipStarts === 1, `${slot}: automatic speech did not reach this VRM manager`);
        await controller.setSpeechPlayback(frame);
        assert(calls.lipStarts === 1, `${slot}: each frame restarted lip sync`);
        controller.pause(); await flush();
        assert(calls.analyser === null, `${slot}: pause retained lip sync`);
        await controller.setSpeechPlayback(frame);
        assert(calls.analyser === null, `${slot}: paused renderer accepted speech`);
        await controller.setModel({ type: 'vrm', path: '/models/paused-replacement.vrm' });
        assert(manager.paused && calls.analyser === null, `${slot}: model replacement lost pause`);
        controller.resume(); await flush();
        await controller.setSpeechPlayback(frame);
        assert(calls.lipStarts === 2, `${slot}: resume did not accept fresh speech`);
        await controller.setModel({ type: 'vrm', path: '/models/replacement.vrm' });
        assert(calls.analyser === null, `${slot}: model change retained old speech`);
        await controller.setSpeechPlayback(frame);
        await controller.setSpeechPlayback({ active: false });
        assert(calls.analyser === null, `${slot}: stop retained speech`);
        await controller.setSpeechPlayback(frame);
        vrmHost.dispose();
        assert(calls.analyser === null, `${slot}: disposal retained speech`);
        assert(calls.released === 3, `${slot}: healthy VRM was not released`);
        continue;
      }
      assert(reached, `${slot}: did not reach ${stage} wait`);
      vrmHost.dispose();
      const error = await mount;
      assert(['cancelled', 'disposed'].includes(error.code),
        `${slot}/${stage}: mount did not cancel promptly: ${error.stack || error}`);
      release();
      await flush();
      assert(calls.changed === 0, `${slot}/${stage}: disposed avatar was published`);
      if (stage === 'init' || stage === 'gltf') {
        assert(calls.added === 0 && calls.animated === 0 && calls.idle === 0,
          `${slot}/${stage}: disposed manager restarted model rendering`);
      }
      if (stage === 'mood') assert(calls.idle === 1, `${slot}: idle restarted after disposal`);
      if (stage === 'init') assert(calls.disposed === 2, `${slot}: late init resources survived`);
      else assert(calls.released === 1, `${slot}/${stage}: VRM scene was not released exactly once`);
      assert(!manager.currentModel, `${slot}/${stage}: disposed manager retained a model`);
      assert(windowMock[slot === 'player' ? 'vrmManager' : 'aiVrmManager'] === null,
        `${slot}/${stage}: disposed manager was restored globally`);
    }
  }
  delete windowMock.VRMAnimation;
  const mouthFrames = new Map();
  let mouthValue = 0;
  const core = {
    getParameterIndex: id => id === 'ParamMouthOpenY' ? 0 : -1,
    setParameterValueById(_id, value) { mouthValue = value; },
  };
  const liveModel = { width: 200, height: 300,
    internalModel: { settings: { url: '/model.json' }, coreModel: core },
    scale: { x: 1, y: 1, set() {} }, position: { set() {} }, anchor: { set() {} } };
  windowMock.live2dManager = { currentModel: liveModel, async initPIXI() {},
    async loadModel() { return liveModel; }, pauseRendering() { this.paused = true; },
    resumeRendering() { this.paused = false; }, destroy() {} };
  windowMock.requestAnimationFrame = callback => { const id = {}; mouthFrames.set(id, callback); return id; };
  windowMock.cancelAnimationFrame = id => mouthFrames.delete(id);
  const liveHost = windowMock.createSoccerAvatarHost();
  const live = await liveHost.mount({ slot: 'ai', model: { type: 'live2d', path: '/model.json' },
    viewport: { mode: 'fixed', width: 200, height: 300 }, resize: { mode: 'fixed' } });
  const speechFrame = { active: true, mouthFrame: { bins: Array(16).fill(100), rms: 0.2, sampleRate: 12000 } };
  await live.setSpeechPlayback(speechFrame);
  assert(mouthValue > 0 && mouthFrames.size === 1, 'Live2D automatic mouth did not start one RAF');
  for (let index = 0; index < 30; index++) await live.setSpeechPlayback(speechFrame);
  assert(mouthFrames.size === 1, 'Live2D playback updates accumulated RAFs');
  live.pause(); await flush();
  assert(mouthValue === 0 && mouthFrames.size === 0, 'Live2D pause did not release mouth');
  windowMock.VRMManager = class {
    constructor() { this.core = { init: async () => { throw new Error('VRM init failed'); } }; }
    dispose() {}
  };
  for (const paused of [true, false]) {
    if (!paused) { live.resume(); await flush(); }
    const error = await live.setModel({ type: 'vrm', path: '/missing.vrm' }).then(
      () => null, failure => failure);
    assert(error && live.getState().ready && live.getState().model.type === 'live2d',
      'failed VRM did not restore Live2D');
    assert(windowMock.live2dManager.paused === paused,
      'failed VRM replacement changed Live2D pause state');
  }
  live.resume(); await flush();
  await live.setSpeechPlayback(speechFrame);
  assert(mouthValue > 0, 'Live2D resume did not accept fresh speech');
  await live.setSpeechPlayback({ active: true, mouthFrame: { ...speechFrame.mouthFrame, bins: Array(512).fill(1) } });
  assert(mouthValue === 0 && mouthFrames.size === 0, 'invalid frames retained Live2D mouth');
  await live.setSpeechPlayback(speechFrame);
  await live.setModel({ type: 'live2d', path: '/model.json' });
  assert(mouthValue === 0 && mouthFrames.size === 0, 'Live2D model change retained mouth');
  await live.setSpeechPlayback(speechFrame);
  liveHost.dispose();
  assert(mouthValue === 0 && mouthFrames.size === 0, 'Live2D disposal retained mouth');
  assert(activeTimers.size === 0, 'provider left readiness timers');
  // Real Three.js projection through both soccer VRM slots: wide assets must
  // fit width as well as height, and resize/manual mode must reach the helper.
  for (const slot of ['player', 'ai']) for (const dims of [[4, 1, 0.5], [1, 4, 0.5]]) {
    const mesh = new THREE.Mesh(new THREE.BoxGeometry(...dims));
    mesh.position.set(4, -3, 2);
    const initialPosition = mesh.position.clone();
    let disposed = 0;
    windowMock.VRMManager = class {
      constructor() {
        this.core = { init: async () => {
          this.scene = new THREE.Scene();
          this.camera = new THREE.PerspectiveCamera(30, 1, 0.1, 2000);
          this.camera.position.set(0, 0, 70);
          this.renderer = { setSize() {}, domElement: { style: {} } };
        } };
      }
      startAnimateLoop() {}
      async playVRMAAnimation() {}
      dispose() { disposed += 1; this.currentModel = null; }
    };
    windowMock.loadTestVrmModule = async name => name === 'loader' ? { GLTFLoader: class {
      register() {}
      load(_path, resolve) { resolve({ userData: { vrm: { scene: mesh, meta: { metaVersion: '1' } } } }); }
    } } : { VRMLoaderPlugin: class {}, VRMUtils: { deepDispose() {} } };
    const projectedHost = windowMock.createSoccerAvatarHost();
    const controller = await projectedHost.mount({ slot, model: { type: 'vrm', path: '/fixture.vrm' },
      viewport: { mode: 'fixed', width: 200, height: 300 }, resize: { mode: 'fixed' },
      fit: { mode: 'contain', align: 'bottom-center', padding: 6 } });
    const layout = controller.getState().layout;
    assert(layout.width <= 188.00001 && layout.height <= 288.00001,
      `${slot}: wide/tall model exceeds contain bounds`);
    assert(Math.abs(layout.y + layout.height - 294) < 0.00001, `${slot}: lost bottom alignment`);
    assert(mesh.position.equals(initialPosition), 'fitting must not translate model/physics coordinates');
    await controller.resize({ width: 300, height: 160 }, { mode: 'height', padding: 6 });
    assert(Math.abs(controller.getState().layout.height - 148) < 0.00001, `${slot}: height policy ignored`);
    await controller.resize({ width: 200, height: 300 }, { autoScale: false });
    const manual = controller.getState().layout;
    await controller.resize({ width: 300, height: 160 }, { autoScale: false });
    assert(Math.abs(controller.getState().layout.height - manual.height) < 0.00001,
      `${slot}: manual model changed pixel size with viewport`);
    projectedHost.dispose();
    assert(disposed === 1, `${slot}: fitted renderer retained after exit`);
    mesh.geometry.dispose(); mesh.material.dispose();
  }
  // Failed candidate preparation must preserve the live scene and camera.
  for (const slot of ['player', 'ai']) for (const paused of [false, true]) {
    const oldScene = new THREE.Mesh(new THREE.BoxGeometry(1, 2, .5));
    const empty = new THREE.Group();
    const singular = oldScene.clone(); singular.scale.y = 0;
    const nonfinite = oldScene.clone(); nonfinite.position.x = Infinity;
    const disposedScenes = [];
    const animations = [];
    windowMock.VRMAnimation = class {
      constructor(owner) { this.manager = owner; animations.push(this); }
      async playVRMAAnimation() { return false; }
      dispose() { this.disposed = true; }
    };
    let manager;
    windowMock.VRMManager = class {
      constructor() {
        manager = this;
        this.core = { init: async () => {
          this.scene = new THREE.Scene();
          this.camera = new THREE.PerspectiveCamera(30, 1, .01, 100);
          this.camera.position.z = 5;
          this.renderer = { setSize() {}, domElement: { style: {} } };
        } };
      }
      startAnimateLoop() { this.paused = false; }
      pauseRendering() { this.paused = true; }
      resumeRendering() { this.paused = false; }
      async playVRMAAnimation() { return false; }
      dispose() { this.currentModel = null; }
    };
    const scenes = { '/old.vrm': oldScene, '/empty.vrm': empty,
      '/singular.vrm': singular, '/nonfinite.vrm': nonfinite };
    windowMock.loadTestVrmModule = async name => name === 'loader' ? { GLTFLoader: class {
      register() {}
      load(path, resolve) { resolve({ userData: { vrm: { scene: scenes[path], meta: { metaVersion: '1' } } } }); }
    } } : { VRMLoaderPlugin: class {}, VRMUtils: { deepDispose(scene) { disposedScenes.push(scene); } } };
    const replacementHost = windowMock.createSoccerAvatarHost();
    const controller = await replacementHost.mount({ slot, model: { type: 'vrm', path: '/old.vrm' },
      viewport: { mode: 'fixed', width: 200, height: 300 }, resize: { mode: 'fixed' } });
    if (paused) { controller.pause(); await flush(); }
    const oldModel = manager.currentModel;
    const oldAnimation = manager.animation;
    const oldCamera = manager.camera.clone();
    for (const path of ['/empty.vrm', '/singular.vrm', '/nonfinite.vrm']) {
      let failure;
      try { await controller.setModel({ type: 'vrm', path }); } catch (error) { failure = error; }
      assert(/bounds|singular|finite/.test(failure?.message), 'invalid geometry was accepted');
      assert(manager.currentModel === oldModel && manager.scene.children.includes(oldScene),
        `${slot}: failed candidate replaced the live model`);
      assert(!disposedScenes.includes(oldScene) && oldScene.visible,
        `${slot}: failed candidate destroyed the old scene`);
      assert(disposedScenes.filter(scene => scene === scenes[path]).length === 1,
        `${slot}: failed candidate was not released exactly once`);
      assert(manager.camera.position.equals(oldCamera.position)
        && manager.camera.quaternion.equals(oldCamera.quaternion), 'failed candidate changed camera');
      assert(manager.paused === paused && controller.getState().ready,
        'failed candidate changed pause/readiness');
      assert(manager.animation === oldAnimation && !oldAnimation.disposed
        && animations.at(-1).disposed, 'failed candidate damaged animation ownership');
    }
    replacementHost.dispose();
    oldScene.geometry.dispose(); oldScene.material.dispose();
  }
  delete windowMock.VRMAnimation;
  // Exercise the real soccer load order with skinned T-pose bounds cached by
  // the engine before its standing animation lowers both arms.
  for (const { slot, paused } of [{ slot: 'player', paused: false },
    { slot: 'ai', paused: false }, { slot: 'ai', paused: true }]) {
    const geometry = new THREE.BufferGeometry();
    geometry.setAttribute('position', new THREE.Float32BufferAttribute(
      [-.2,0,0,.2,0,0,-.2,2,0,.2,2,0,-1.3,1.6,0,1.3,1.6,0], 3));
    geometry.setAttribute('skinIndex', new THREE.Uint16BufferAttribute(
      [0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,0,1,0,0,0,2,0,0,0], 4));
    geometry.setAttribute('skinWeight', new THREE.Float32BufferAttribute(
      Array.from({ length: 6 }, () => [1,0,0,0]).flat(), 4));
    const skin = new THREE.SkinnedMesh(geometry, new THREE.MeshBasicMaterial());
    const hips = new THREE.Bone(), head = new THREE.Bone();
    const leftUpperArm = new THREE.Bone(), rightUpperArm = new THREE.Bone();
    const leftHand = new THREE.Bone(), rightHand = new THREE.Bone();
    head.position.y = 2;
    leftUpperArm.position.set(-.2,1.6,0); rightUpperArm.position.set(.2,1.6,0);
    leftHand.position.x = -1.1; rightHand.position.x = 1.1;
    leftUpperArm.add(leftHand); rightUpperArm.add(rightHand);
    hips.add(head,leftUpperArm,rightUpperArm); skin.add(hips);
    skin.bind(new THREE.Skeleton([hips,leftUpperArm,rightUpperArm,head,leftHand,rightHand]));
    new THREE.Box3().setFromObject(skin);
    const bones = { hips, head, leftUpperArm, rightUpperArm, leftHand, rightHand };
    let manager;
    windowMock.VRMManager = class {
      constructor() {
        manager = this;
        this.core = { init: async () => {
          this.scene = new THREE.Scene();
          this.camera = new THREE.PerspectiveCamera(30, 1, .01, 100);
          this.camera.position.z = 5;
          this.renderer = { setSize() {}, domElement: { style: {} } };
        } };
      }
      startAnimateLoop() { this.paused = false; }
      pauseRendering() { this.paused = true; }
      resumeRendering() { this.paused = false; }
      async playVRMAAnimation(_url, options) {
        if (options.shouldApply && !options.shouldApply()) return false;
        leftUpperArm.rotation.z = Math.PI / 2;
        rightUpperArm.rotation.z = -Math.PI / 2;
        return true;
      }
      dispose() { this.currentModel = null; }
    };
    windowMock.loadTestVrmModule = async name => name === 'loader' ? { GLTFLoader: class {
      register() {}
      load(_path, resolve) { resolve({ userData: { vrm: { scene: skin,
        meta: { metaVersion: '1' }, humanoid: { getRawBoneNode: name => bones[name] } } } }); }
    } } : { VRMLoaderPlugin: class {}, VRMUtils: { deepDispose() {} } };
    const referenceHost = windowMock.createSoccerAvatarHost();
    const controller = await referenceHost.mount({ slot, model: { type: 'vrm', path: '/standing.vrm' },
      viewport: { mode: 'fixed', width: 200, height: 300 }, resize: { mode: 'fixed' },
      fit: { mode: 'contain', align: 'bottom-center', padding: 6 } });
    const initial = controller.getState().layout;
    assert(initial.reference.source === 'standing-reference', `${slot}: soccer fitted before reference readiness`);
    assert(Math.abs(initial.height - 288) < 1e-6, `${slot}: T-pose width still shrinks standing body`);
    leftUpperArm.rotation.z = rightUpperArm.rotation.z = 0;
    await controller.resize({ width: 200, height: 300 });
    assert(Math.abs(controller.getState().layout.height - initial.height) < 1e-6,
      `${slot}: animated resize changed reference size`);
    if (slot === 'ai') {
      if (paused) { controller.pause(); await flush(); }
      for (const stage of ['init', 'load']) {
        const loadError = new Error(`Live2D ${stage} failed`);
        windowMock.live2dManager = { currentModel: null,
          async initPIXI() { if (stage === 'init') throw loadError; },
          async loadModel() { throw loadError; }, destroy() {} };
        const error = await controller.setModel({ type: 'live2d', path: '/missing.json' }).then(
          () => null, failure => failure);
        assert(error && controller.getState().ready && controller.getState().model.type === 'vrm',
          `${stage}: failed Live2D did not restore VRM`);
        await controller.resize({ width: 230, height: 320 });
        await controller.resize({ width: 200, height: 300 });
        const restored = controller.getState().layout;
        assert(restored.reference.source === 'standing-reference'
          && Math.abs(restored.height - initial.height) < 1e-6
          && Math.abs(restored.y - initial.y) < 1e-6,
        `${stage}: restored VRM lost its stable fitting reference`);
        assert(manager.paused === paused, `${stage}: failed replacement changed VRM pause state`);
        assert(activeTimers.size === 0, `${stage}: failed Live2D left readiness timers`);
      }
      windowMock.live2dManager = { currentModel: liveModel, async initPIXI() {},
        async loadModel() { return liveModel; }, pauseRendering() {}, resumeRendering() {}, destroy() {} };
      await controller.setModel({ type: 'live2d', path: '/model.json' });
      const retired = windowMock.NekoMiniGameAvatarHost.fitPerspectiveModel(THREE, skin, manager.camera,
        { width: 200, height: 300 }, { mode: 'contain', padding: 6 });
      assert(retired.reference.source === 'current-pose-fallback' && retired.height < 150,
        'successful Live2D replacement retained old standing reference');
    }
    referenceHost.dispose();
    const rebuilt = windowMock.NekoMiniGameAvatarHost.fitPerspectiveModel(THREE, skin, manager.camera,
      { width: 200, height: 300 }, { mode: 'contain', padding: 6 });
    assert(rebuilt.reference.source === 'current-pose-fallback' && rebuilt.height < 150,
      `${slot}: exit retained old standing reference`);
    windowMock.NekoMiniGameAvatarHost.releasePerspectiveReference(skin, manager.camera);
    geometry.dispose(); skin.material.dispose(); skin.skeleton.dispose();
  }
  // A hidden, paused legacy renderer cannot remain ready after an extended
  // replacement fails. Exercise the actual soccer and generic host controllers.
  for (const previousType of ['live2d', 'vrm']) for (const nextType of ['mmd', 'pngtuber']) {
    for (const paused of [false, true]) for (const failureStage of ['create', 'mount']) {
      const label = `${previousType}->${nextType}/${paused}/${failureStage}`;
      const canvas = { style: {} };
      documentMock.getElementById = id => id === 'ai-l2d-canvas' ? canvas
        : id === 'ai-l2d-container' ? container : null;
      let manager, hostReleases = 0, managerReleases = 0, published = 0;
      const meshes = [];
      if (previousType === 'live2d') {
        manager = windowMock.live2dManager = {
          currentModel: liveModel, async initPIXI() {},
          async loadModel() { return liveModel; },
          pauseRendering() { this.paused = true; },
          resumeRendering() { this.paused = false; },
          destroy() { managerReleases += 1; this.currentModel = null; },
        };
      } else {
        windowMock.VRMManager = class {
          constructor() {
            manager = this;
            this.core = { init: async () => {
              this.scene = new THREE.Scene();
              this.camera = new THREE.PerspectiveCamera(30, 1, .01, 100);
              this.camera.position.z = 5;
              this.renderer = { setSize() {}, domElement: canvas };
            } };
          }
          startAnimateLoop() { this.paused = false; }
          pauseRendering() { this.paused = true; }
          resumeRendering() { this.paused = false; }
          async playVRMAAnimation() {}
          dispose() { managerReleases += 1; this.currentModel = null; }
        };
        windowMock.loadTestVrmModule = async name => name === 'loader' ? { GLTFLoader: class {
          register() {}
          load(_path, resolve) {
            const scene = new THREE.Mesh(new THREE.BoxGeometry(1, 2, .5), new THREE.MeshBasicMaterial());
            meshes.push(scene);
            resolve({ userData: { vrm: { scene, meta: { metaVersion: '1' } } } });
          }
        } } : { VRMLoaderPlugin: class {}, VRMUtils: { deepDispose() {} } };
      }
      let rejectMount;
      const loadError = new Error('extended renderer failed');
      windowMock.NekoMiniGameDrawingAvatarHost = { create() {
        if (failureStage === 'create') throw loadError;
        return {
          mount: () => new Promise((_resolve, reject) => { rejectMount = reject; }),
          dispose() { hostReleases += 1; },
        };
      } };
      const switchingHost = windowMock.createSoccerAvatarHost({ onAvatarChanged() { published += 1; } });
      const original = { type: previousType, path: previousType === 'live2d' ? '/model.json' : '/old.vrm' };
      const avatar = await switchingHost.mount({ slot: 'ai', model: original,
        viewport: { mode: 'fixed', width: 200, height: 300 }, resize: { mode: 'fixed' } });
      assert(avatar.getState().ready && avatar.getState().layout, `${label}: original not ready`);
      if (paused) { avatar.pause(); await flush(); }
      const replacing = avatar.setModel({ type: nextType, path: '/replacement' }).then(
        () => null, error => error);
      await flush();
      if (failureStage === 'mount') {
        assert(rejectMount, `${label}: did not reach extended mount`);
        assert(!avatar.getState().ready && !windowMock.__SoccerAiAvatar.ready,
          `${label}: hidden legacy model remained ready while loading`);
        rejectMount(loadError);
      }
      const failed = await replacing;
      assert(failed, `${label}: failed switch resolved successfully`);
      const state = avatar.getState();
      assert(!state.ready && state.model === null && state.layout === null,
        `${label}: hidden legacy model remained ready`);
      assert(!windowMock.__SoccerAiAvatar.ready && windowMock.__SoccerAiAvatar.type === 'none',
        `${label}: global avatar remained ready`);
      assert(canvas.style.display === 'none' && manager.paused, `${label}: fixture did not retire legacy rendering`);
      assert(published === 1 && !state.speaking && state.paused === paused, `${label}: failure published or changed pause`);
      assert(hostReleases === (failureStage === 'mount' ? 1 : 0), `${label}: failed extension leaked`);
      await avatar.setModel(original);
      assert(avatar.getState().ready && avatar.getState().model.type === previousType
        && windowMock.__SoccerAiAvatar.ready && canvas.style.display === 'block', `${label}: recovery failed`);
      assert(manager.paused === paused && published === 2, `${label}: recovery changed pause/publication`);
      switchingHost.dispose();
      assert(managerReleases === 1 && switchingHost.activeCount === 0
        && switchingHost.pendingCount === 0, `${label}: legacy manager retained after exit`);
      assert(activeTimers.size === 0 && mouthFrames.size === 0, `${label}: timers/animation frames leaked`);
      for (const mesh of meshes) { mesh.geometry.dispose(); mesh.material.dispose(); }
    }
  }
  process.stdout.write('soccer Avatar host cancellation and automatic speech tests passed\n');
}

main().catch((error) => {
  process.stderr.write(`${error.stack || error}\n`);
  process.exitCode = 1;
});
