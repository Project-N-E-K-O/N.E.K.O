import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import test from 'node:test';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { createAutomatic } from '../../static/game/games/watch-together/automatic.mjs';
import { initializeAvatarPlacement } from '../../static/game/games/watch-together/avatar-placement.mjs';
import { clock, when } from '../../static/game/games/watch-together/format.mjs';
import { create as createLive2DHost } from '../../static/game/games/watch-together/live2d-host.mjs';
import {
  mapStageToStep,
  parseWatchTogetherInput,
} from '../../static/game/games/watch-together/presentation.mjs';

test('watch-together format: clock and timestamp helpers', () => {
  assert.equal(clock(0), '0:00');
  assert.equal(clock(9.9), '0:09');
  assert.equal(clock(122), '2:02');
  assert.equal(clock(3725), '1:02:05');
  for (const value of [NaN, -1, null, undefined, '', Infinity]) {
    assert.equal(clock(value), '', String(value));
  }
  assert.equal(when('now'), 'now', 'unparseable values are shown as given');
  assert.equal(when(null), '');
  assert.notEqual(when('2026-09-14T16:01:14+00:00', 'en'), '');
});

test('watch-together automatic: serialized transitions, cancellation, backoff, and permission gate', async () => {
  const timers = new Map();
  let seq = 0;
  let calls = 0;
  let release;
  const schedule = (fn, delay) => {
    timers.set(++seq, { fn, delay });
    return seq;
  };
  const cancel = (id) => timers.delete(id);
  const flush = async () => {
    const [id, task] = timers.entries().next().value;
    timers.delete(id);
    task.fn();
    await new Promise((resolve) => setImmediate(resolve));
  };

  const auto = createAutomatic({
    schedule,
    cancel,
    report() {},
    advance: async (current) => {
      calls++;
      await new Promise((resolve) => {
        release = resolve;
      });
      return current();
    },
  });
  auto.start();
  await flush();
  auto.next();
  auto.next();
  assert.equal(calls, 1);
  auto.stop();
  release();
  await new Promise((resolve) => setImmediate(resolve));
  assert.equal(timers.size, 0, 'stop cancels late work');

  let attempts = 0;
  const retry = createAutomatic({
    schedule,
    cancel,
    report() {},
    advance: async () => ++attempts >= 3,
  });
  retry.start();
  await flush();
  assert.equal([...timers.values()][0].delay, 4000);
  await flush();
  assert.equal([...timers.values()][0].delay, 8000);
  await flush();
  assert.equal(timers.size, 0);
  retry.next();
  await flush();
  assert.equal(attempts, 4);
  retry.stop();

  const blocked = createAutomatic({
    schedule,
    cancel,
    report() {},
    advance: async () => {
      throw Object.assign(Error('gesture'), { name: 'NotAllowedError' });
    },
  });
  blocked.start();
  await flush();
  assert.equal(blocked.enabled, false);
  assert.equal(timers.size, 0, 'permission failure must not endlessly skip videos');
});

test('watch-together Live2D: alternate and absent mouth parameters', async () => {
  const prevPixi = globalThis.PIXI;
  try {
    for (const parameter of ['ParamMouthOpenY', 'ParamMouthOpen', 'ParamA', 'ParamO', null]) {
      let update;
      const writes = [];
      const model = {
        internalModel: {
          coreModel: {
            getParameterIndex: (id) => (id === parameter ? 0 : -1),
            setParameterValueById: (...args) => writes.push(args),
          },
          on: (_event, callback) => {
            update = callback;
          },
        },
        destroy() {},
      };
      globalThis.PIXI = {
        Application: class {
          stage = { addChild() {} };
          destroy() {}
        },
        live2d: { Live2DModel: { from: async () => model } },
      };
      const avatar = createLive2DHost({ append() {} });
      await avatar.setModel({ path: 'model' });
      avatar.mouth(0.7);
      update();
      assert.deepEqual(writes, parameter ? [[parameter, 0.7]] : []);
      avatar.dispose();
    }
  } finally {
    if (prevPixi === undefined) delete globalThis.PIXI;
    else globalThis.PIXI = prevPixi;
  }
});

test('watch-together avatar placement: drag, keyboard resize, viewport clamping, and disposal', () => {
  class Element extends EventTarget {
    style = {
      setProperty(name, value) {
        this[name] = value;
      },
    };
    dataset = {};
    setPointerCapture() {}
    getBoundingClientRect() {
      return {
        left: parseFloat(this.style.left) || 600,
        top: parseFloat(this.style.top) || 10,
        width: parseFloat(this.style.width) || 200,
        height: parseFloat(this.style.height) || 250,
      };
    }
  }
  const prevResizeObserver = globalThis.ResizeObserver;
  const avatar = new Element();
  const handle = new Element();
  let bounds = { width: 1000, height: 700 };
  let resize;
  let disconnected = false;
  const stage = { getBoundingClientRect: () => ({ left: 0, top: 0, ...bounds }) };
  globalThis.ResizeObserver = class {
    constructor(fn) {
      resize = fn;
    }
    observe() {}
    disconnect() {
      disconnected = true;
    }
  };
  try {
    const dispose = initializeAvatarPlacement(stage, avatar, handle);
    function pointer(type, x, y) {
      const event = new Event(type, { cancelable: true });
      Object.assign(event, { button: 0, pointerId: 1, clientX: x, clientY: y });
      avatar.dispatchEvent(event);
    }
    pointer('pointerdown', 650, 100);
    pointer('pointermove', 850, 200);
    pointer('pointerup', 850, 200);
    assert.equal(avatar.style.left, '800px');
    assert.equal(avatar.style.top, '110px');
    assert.equal(avatar.style.bottom, 'auto', 'a placed companion leaves the CSS bottom anchor');
    assert.equal(avatar.dataset.side, 'right');

    const key = new Event('keydown', { cancelable: true });
    Object.assign(key, { key: 'ArrowRight' });
    handle.dispatchEvent(key);
    assert.equal(avatar.style.width, '210px');
    assert.equal(avatar.style.left, '790px');

    const resizeDown = new Event('pointerdown', { cancelable: true });
    Object.assign(resizeDown, { button: 0, pointerId: 1, clientX: 1000, clientY: 300 });
    Object.defineProperty(resizeDown, 'target', { value: handle });
    avatar.dispatchEvent(resizeDown);
    pointer('pointermove', 950, 250);
    pointer('pointerup', 950, 250);
    assert.equal(avatar.style.width, '160px');
    assert.equal(avatar.style.height, '200px');

    bounds = { width: 300, height: 200 };
    resize();
    assert.equal(avatar.style.left, '140px');
    assert.equal(avatar.style.height, '200px');
    assert.equal(avatar.style.top, '0px');

    pointer('pointerdown', 150, 20);
    pointer('pointermove', -500, 20);
    pointer('pointerup', -500, 20);
    assert.equal(avatar.style.left, '0px');
    assert.equal(avatar.dataset.side, 'left', 'the bubble opens toward the roomier side');
    assert.equal(avatar.style['--bubble-room'], '154px');

    const wide = new Event('keydown', { cancelable: true });
    Object.assign(wide, { key: 'ArrowRight' });
    for (let step = 0; step < 13; step++) handle.dispatchEvent(wide);
    assert.equal(avatar.dataset.side, 'top', 'with no room beside her the bubble moves over her head');

    dispose();
    assert.equal(disconnected, true);
  } finally {
    if (prevResizeObserver === undefined) delete globalThis.ResizeObserver;
    else globalThis.ResizeObserver = prevResizeObserver;
  }
});

test('watch-together presentation: input parser and milestone mapping', () => {
  assert.deepEqual(parseWatchTogetherInput(''), { kind: 'empty' });
  assert.deepEqual(parseWatchTogetherInput('   '), { kind: 'empty' });
  assert.deepEqual(parseWatchTogetherInput('BV1GJ411x7h7'), { kind: 'url', url: 'BV1GJ411x7h7' });
  assert.deepEqual(
    parseWatchTogetherInput('https://www.bilibili.com/video/BV1GJ411x7h7?p=2'),
    { kind: 'url', url: 'https://www.bilibili.com/video/BV1GJ411x7h7?p=2' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('https://www.bilibili.com:443/video/BV1GJ411x7h7'),
    { kind: 'url', url: 'https://www.bilibili.com:443/video/BV1GJ411x7h7' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('m.bilibili.com/video/BV1GJ411x7h7'),
    { kind: 'url', url: 'https://m.bilibili.com/video/BV1GJ411x7h7' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('b23.tv/abc123'),
    { kind: 'url', url: 'https://b23.tv/abc123' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('https://www.bilibili.com/video/BV1GJ411x7h7 cats'),
    { kind: 'topic', topic: 'https://www.bilibili.com/video/BV1GJ411x7h7 cats' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('cat videos'),
    { kind: 'topic', topic: 'cat videos' },
  );
  assert.deepEqual(
    parseWatchTogetherInput('BV123'),
    { kind: 'topic', topic: 'BV123' },
  );

  assert.equal(mapStageToStep('searching'), 0);
  assert.equal(mapStageToStep('checking'), 0);
  assert.equal(mapStageToStep('readingVideo'), 0);
  assert.equal(mapStageToStep('downloading'), 1);
  assert.equal(mapStageToStep('extractingFrames'), 2);
  assert.equal(mapStageToStep('extractingHotspots'), 2);
  assert.equal(mapStageToStep('analyzing'), 2);
  assert.equal(mapStageToStep('synthesizing'), 3);
  assert.equal(mapStageToStep('ready'), 4);
  assert.equal(mapStageToStep('unknown_future_stage'), 0);
});

test('watch-together host registration: avatar-renderer granted through the registered factory', async () => {
  const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '../..');
  const read = (file) => fs.readFileSync(path.join(root, file), 'utf8');
  const template = read('templates/watch_together.html');
  const hostModule = read('static/game/games/watch-together/host.mjs');
  const REGISTRATION = '/static/game/games/watch-together/watch-together-neko-host-registration.js';

  const launchStart = template.indexOf('id="neko-minigame-host-launch"');
  const registrationAt = template.indexOf(`<script src="${REGISTRATION}?v={{ static_asset_version }}"></script>`);
  const bootstrapAt = template.indexOf('neko-minigame-same-origin-bootstrap.js');
  assert.ok(
    launchStart >= 0 && registrationAt > launchStart && bootstrapAt > registrationAt,
    'the provider registration must load after the launch node and before the bootstrap consumes it',
  );

  const factoryCall = hostModule.match(/factory\(\{([^}]*)\}\)/)?.[1];
  assert.ok(factoryCall && !/\bavatarHost\b/.test(factoryCall), 'host.mjs still relies on the removed avatarHost injection');
  const globalAt = hostModule.indexOf('window.createWatchTogetherAvatarHost');
  assert.ok(
    globalAt >= 0 && globalAt < hostModule.indexOf('factory({'),
    'host.mjs must define its Avatar host before creating the adapter',
  );
  const requiredCapabilities = hostModule
    .match(/requiredCapabilities:\[([^\]]*)\]/)[1]
    .split(',')
    .map((item) => item.trim().replace(/'/g, ''));
  assert.ok(requiredCapabilities.includes('avatar-renderer'));

  const launchJson = template
    .match(/<script id="neko-minigame-host-launch" type="application\/json">([\s\S]*?)<\/script>/)[1]
    .replaceAll('{{ static_asset_version }}', 'test');
  const classicScripts = [...template.matchAll(/<script src="([^"?]+)(?:\?[^"]*)?"><\/script>/g)]
    .map((match) => match[1])
    .filter((src) => [
      '/static/game/sdk/neko-minigame-avatar-host.js',
      REGISTRATION,
      '/static/game/sdk/neko-minigame-same-origin-bootstrap.js',
    ].includes(src));

  async function compose({ withRegistration }) {
    const origin = 'http://127.0.0.1:48911';
    const runFile = (src) => {
      const file = path.join(root, src.replace(/^\//, ''));
      vm.runInThisContext(fs.readFileSync(file, 'utf8'), { filename: file });
    };
    const launchNode = { textContent: launchJson, remove() {} };
    const container = { style: { getPropertyValue: () => '', setProperty() {}, removeProperty() {} } };
    const windowMock = {
      AbortController,
      URL,
      setTimeout,
      clearTimeout,
      setInterval,
      clearInterval,
      console: { warn() {}, error() {}, log() {} },
      fetch: async () => new Response('{"ok":true}', { headers: { 'content-type': 'application/json' } }),
      navigator: { sendBeacon: () => false, locks: { request: async (_name, _options, callback) => callback() } },
      location: { origin, search: '' },
      localStorage: { getItem: () => null, setItem() {}, removeItem() {}, key: () => null, length: 0 },
      addEventListener() {},
      removeEventListener() {},
      dispatchEvent() {},
      CustomEvent: class {
        constructor(type, options = {}) {
          this.type = type;
          this.detail = options.detail;
        }
      },
      crypto: { getRandomValues: (values) => values.fill(7) },
    };
    windowMock.document = {
      currentScript: null,
      getElementById: (id) => (id === 'neko-minigame-host-launch' ? launchNode : null),
      createElement: () => ({ remove() {} }),
      head: {
        appendChild(script) {
          windowMock.document.currentScript = script;
          try {
            runFile(new URL(script.src || '/static/game/sdk/neko-minigame-same-origin-host.js', origin).pathname);
          } finally {
            windowMock.document.currentScript = null;
          }
          script.onload?.();
        },
      },
    };
    globalThis.window = windowMock;
    for (const src of classicScripts) {
      if (withRegistration || src !== REGISTRATION) runFile(src);
    }

    let avatarHostsCreated = 0;
    windowMock.createWatchTogetherAvatarHost = () => {
      avatarHostsCreated += 1;
      return windowMock.NekoMiniGameAvatarHost.create({
        slots: { companion: { container, createController: () => ({ dispose() {} }) } },
      });
    };
    const factory = await windowMock.nekoMiniGameSameOriginHostReady;
    const transport = factory({ gameType: 'watch-together', gameVersion: '1.0.0', mediaHost: { mount() {} } });
    const handshake = transport.connectGame({
      protocolVersions: ['1'],
      manifest: { id: 'watch-together', version: '1.0.0', requiredCapabilities, optionalCapabilities: [] },
    });
    transport.dispose();
    return { granted: handshake.grantedCapabilities, avatarHostsCreated };
  }

  const prevWindow = globalThis.window;
  try {
    assert.deepEqual(classicScripts, [
      '/static/game/sdk/neko-minigame-avatar-host.js',
      REGISTRATION,
      '/static/game/sdk/neko-minigame-same-origin-bootstrap.js',
    ]);
    const registered = await compose({ withRegistration: true });
    assert.deepEqual(registered.granted, requiredCapabilities);
    assert.equal(registered.avatarHostsCreated, 1);

    const unregistered = await compose({ withRegistration: false });
    assert.equal(
      unregistered.granted.includes('avatar-renderer'),
      false,
      'the negative control unexpectedly granted avatar-renderer without a registered factory',
    );
    assert.equal(unregistered.avatarHostsCreated, 0);
  } finally {
    if (prevWindow === undefined) delete globalThis.window;
    else globalThis.window = prevWindow;
  }
});
