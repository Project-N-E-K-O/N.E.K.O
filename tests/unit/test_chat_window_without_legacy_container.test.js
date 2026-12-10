const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');

function extractStandaloneWindowScript() {
  const html = fs.readFileSync(path.join(ROOT, 'templates/chat.html'), 'utf8');
  const marker = '// 独立窗口：窗口级 resize / 折叠';
  const markerIdx = html.indexOf(marker);
  assert.ok(markerIdx >= 0, 'standalone window controller marker not found');
  const scriptStart = html.lastIndexOf('<script>', markerIdx);
  const scriptEnd = html.indexOf('</script>', markerIdx);
  assert.ok(scriptStart >= 0 && scriptEnd > scriptStart, 'standalone window controller <script> block not found');
  return html.slice(scriptStart + '<script>'.length, scriptEnd);
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...names) { names.forEach((n) => set.add(n)); },
    remove(...names) { names.forEach((n) => set.delete(n)); },
    contains(name) { return set.has(name); },
  };
}

function createStandaloneEnv({ includeLegacyBox = false, legacyBoxDisplay = 'none' } = {}) {
  const windowListeners = new Map();
  const documentListeners = new Map();
  const setBoundsCalls = [];
  const hideCalls = [];
  const showCalls = [];
  const observerCalls = [];
  const attachmentsUpdates = [];

  const bodyClassList = makeClassList();
  const rootClassList = makeClassList();

  const elements = new Map();
  if (includeLegacyBox) {
    elements.set('chat-container', {
      id: 'chat-container',
      classList: makeClassList(),
      style: { display: legacyBoxDisplay },
      addEventListener() {},
      removeEventListener() {},
    });
    elements.set('chat-content-wrapper', {
      id: 'chat-content-wrapper',
      scrollHeight: 100,
      scrollTop: 0,
      clientHeight: 100,
      style: {},
      scrollTo() {},
      addEventListener() {},
    });
  }

  let currentBounds = { x: 100, y: 100, width: 420, height: 220 };
  const W = {
    getBounds: () => Promise.resolve({ ...currentBounds }),
    setBounds: (x, y, width, height) => {
      currentBounds = { x, y, width, height };
      setBoundsCalls.push({ x, y, width, height });
      windowObj.dispatchEvent({ type: 'resize' });
    },
    getWorkArea: () => Promise.resolve({ x: 0, y: 0, width: 1920, height: 1080 }),
    dragStart() {},
    dragStop() {},
    hide() { hideCalls.push(true); },
    show() { showCalls.push(true); },
    isIdleTargetAvailable: () => true,
    getIdleTargetAvailabilityEpoch: () => 1,
    setCompactChatBallTemporarilyHidden() {},
    managesFullChatWorkArea: true,
  };

  const document = {
    hidden: false,
    body: {
      classList: bodyClassList,
      style: {},
      matches: () => true,
    },
    documentElement: {
      classList: rootClassList,
      style: { setProperty() {}, removeProperty() {} },
    },
    getElementById: (id) => elements.get(id) || null,
    addEventListener(type, fn) {
      if (!documentListeners.has(type)) documentListeners.set(type, []);
      documentListeners.get(type).push(fn);
    },
  };

  const windowObj = {
    nekoChatWindow: W,
    screenX: 100,
    screenY: 100,
    outerWidth: 420,
    outerHeight: 220,
    appState: { lanlan_name: 'Lan', gameRouteStateRevision: 0 },
    reactChatWindowHost: {
      getState: () => ({ composerAttachments: [] }),
      setComposerAttachments: (items) => { attachmentsUpdates.push(items); },
    },
    getComputedStyle: (el) => ({ display: el && el.style ? el.style.display : 'block' }),
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = windowListeners.get(type) || [];
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(ev) {
      const list = (windowListeners.get(ev.type) || []).slice();
      for (const fn of list) fn(ev);
      return true;
    },
  };

  class FakeMutationObserver {
    constructor(cb) { this.cb = cb; }
    observe(target, opts) { observerCalls.push({ target, opts }); }
    disconnect() {}
  }

  const pendingTimers = [];
  const context = {
    window: windowObj,
    document,
    console: { log() {}, warn() {}, error() {} },
    MutationObserver: FakeMutationObserver,
    CustomEvent: class CustomEvent {
      constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
      }
    },
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ active: false }) }),
    setTimeout: (fn) => { pendingTimers.push(fn); return pendingTimers.length; },
    clearTimeout() {},
    setInterval: () => 0,
    requestAnimationFrame: (fn) => { setImmediate(() => fn(0)); return 1; },
    cancelAnimationFrame() {},
    performance: { now: () => 0 },
    Promise,
    Math,
    Number,
    String,
    Object,
    Date,
    encodeURIComponent,
  };
  context.globalThis = context;
  vm.runInNewContext(extractStandaloneWindowScript(), context, {
    filename: 'templates/chat.html#standalone-window',
    timeout: 5000,
  });

  return {
    windowObj,
    bodyClassList,
    windowListeners,
    setBoundsCalls,
    hideCalls,
    showCalls,
    observerCalls,
    attachmentsUpdates,
    flushTimers() {
      const batch = pendingTimers.splice(0);
      for (const fn of batch) fn();
    },
  };
}

async function flushMicrotasks() {
  await new Promise((r) => setImmediate(r));
  await new Promise((r) => setImmediate(r));
}

test('chat.html standalone window height sync and React chat events survive removing #chat-container', async () => {
  const env = createStandaloneEnv({ includeLegacyBox: false });

  assert.equal(env.windowObj.__nekoChatMinH, 200);
  assert.ok(env.windowListeners.has('react-chat-window:galgame-mode-change'));
  assert.ok(env.windowListeners.has('react-chat-window:composer-attachments-change'));
  assert.ok(env.windowListeners.has('neko-game-window-state-change'));
  assert.ok(env.windowListeners.has('neko:screenshot-result'));
  assert.equal(env.observerCalls.length, 0);

  // GalGame mode raises minimum height and triggers setBounds even without #chat-container.
  env.bodyClassList.add('galgame-mode-enabled');
  assert.equal(env.windowObj.__nekoChatMinH, 385);
  env.windowObj.dispatchEvent({ type: 'react-chat-window:galgame-mode-change' });
  await flushMicrotasks();
  assert.equal(env.setBoundsCalls.length, 1);
  assert.equal(env.setBoundsCalls[0].height, 385);

  // Composer attachments stacked with GalGame raises minimum height to 495.
  env.bodyClassList.add('composer-has-attachments');
  assert.equal(env.windowObj.__nekoChatMinH, 495);
  env.windowObj.dispatchEvent({ type: 'react-chat-window:composer-attachments-change' });
  await flushMicrotasks();
  assert.equal(env.setBoundsCalls.length, 2);
  assert.equal(env.setBoundsCalls[1].height, 495);

  // Non-drawing-guess game minimize / restore works cleanly without crashing on null box/hdr/wrap.
  env.windowObj.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'opened', gameType: 'soccer' },
  });
  await flushMicrotasks();
  assert.ok(env.setBoundsCalls.some((b) => b.width === 83 && b.height === 83));
  env.windowObj.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'closed', gameType: 'soccer' },
  });
  env.flushTimers();
  await flushMicrotasks();
  assert.ok(env.setBoundsCalls.some((b) => b.width === 420 && b.height === 495));

  // Drawing-guess hide/restore still operates normally.
  env.windowObj.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'opened', gameType: 'drawing_guess' },
  });
  await flushMicrotasks();
  assert.equal(env.hideCalls.length, 1);
  env.windowObj.dispatchEvent({
    type: 'neko-game-window-state-change',
    detail: { action: 'closed', gameType: 'drawing_guess' },
  });
  await flushMicrotasks();
  assert.equal(env.showCalls.length, 1);

  // Screenshot proxy result still reaches React chat host.
  env.windowObj.dispatchEvent({
    type: 'neko:screenshot-result',
    detail: { dataUrl: 'data:image/png;base64,AAAA' },
  });
  assert.equal(env.attachmentsUpdates.length, 1);
  assert.equal(env.attachmentsUpdates[0][0].url, 'data:image/png;base64,AAAA');
});

test('chat.html skips idle MutationObserver on hidden #chat-container wrapper', () => {
  const env = createStandaloneEnv({ includeLegacyBox: true, legacyBoxDisplay: 'none' });
  assert.equal(env.observerCalls.length, 0);
  assert.ok(env.windowListeners.has('react-chat-window:galgame-mode-change'));
});

test('Live2D and PNGTuber main-page probes accept #react-chat-window-root without #chat-container', () => {
  const live2dSrc = fs.readFileSync(path.join(ROOT, 'static/live2d/live2d-ui-buttons.js'), 'utf8');
  const pngtuberSrc = fs.readFileSync(path.join(ROOT, 'static/pngtuber-core.js'), 'utf8');

  assert.equal(
    live2dSrc.includes("!document.getElementById('react-chat-window-root') && !document.getElementById('chat-container')"),
    true,
  );
  assert.equal(
    pngtuberSrc.includes("!document.getElementById('react-chat-window-root') && !document.getElementById('chat-container')"),
    true,
  );
});

test('appButtons.enqueueCapturedScreenshotResult compresses and syncs to React host without legacy screenshot DOM', async () => {
  const buttonsSrc = fs.readFileSync(path.join(ROOT, 'static/app/app-buttons.js'), 'utf8');
  const start = buttonsSrc.indexOf('    function getActiveScreenshotItems()');
  const end = buttonsSrc.indexOf('    mod.ensureImportImageInput =', start);
  assert.ok(start >= 0 && end > start, 'screenshot helpers block not found in app-buttons.js');

  function makeFakeElement(tag) {
    const el = {
      tagName: tag.toUpperCase(),
      id: '',
      className: '',
      innerHTML: '',
      textContent: '',
      src: '',
      alt: '',
      title: '',
      dataset: {},
      style: {},
      children: [],
      scrollLeft: 0,
      scrollWidth: 0,
      classList: makeClassList(),
      appendChild(child) { this.children.push(child); return child; },
      remove() {},
      addEventListener() {},
      querySelector(sel) {
        if (sel === '.screenshot-thumbnail') {
          return this.children.find((c) => c.className === 'screenshot-thumbnail') || null;
        }
        return null;
      },
    };
    return el;
  }

  const reactAttachments = [];
  const toasts = [];
  const compressedCalls = [];
  const env = createStandaloneEnv({ includeLegacyBox: false });
  const S = { screenshotCounter: 0, dom: { screenshotsList: null, screenshotThumbnailContainer: null, screenshotCount: null } };
  const mod = {
    compressScreenshotDataUrlTo720p: async (url) => {
      compressedCalls.push(url);
      return 'data:image/jpeg;base64,COMPRESSED_720P';
    },
    normalizeImageDataUrlForPendingList: async (url) => url,
  };
  const ctx = {
    S,
    U: { isMobile: () => false },
    mod,
    document: { createElement: makeFakeElement },
    window: {
      reactChatWindowHost: {
        getState: () => ({ composerAttachments: [] }),
        setComposerAttachments: (items) => { reactAttachments.push(items); },
      },
      showStatusToast: (msg) => { toasts.push(msg); },
      addEventListener() {},
    },
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ available: false, enabled: false }) }),
    setTimeout: () => 0,
    clearTimeout() {},
    Promise,
    Array,
    Date,
    String,
    JSON,
  };
  ctx.globalThis = ctx;
  vm.runInNewContext(buttonsSrc.slice(start, end), ctx, {
    filename: 'static/app/app-buttons.js#screenshot-helpers',
    timeout: 5000,
  });

  // Wire real appButtons into the chat.html standalone window environment and dispatch screenshot event.
  env.windowObj.appButtons = mod;
  env.windowObj.dispatchEvent({
    type: 'neko:screenshot-result',
    detail: { dataUrl: 'data:image/png;base64,RAW_FULL_RES', originalDataUrl: 'data:image/png;base64,RAW_FULL_RES' },
  });
  await flushMicrotasks();

  assert.deepEqual(compressedCalls, ['data:image/png;base64,RAW_FULL_RES']);
  assert.ok(S.dom.screenshotsList, 'detached fallback screenshotsList should be created lazily');
  assert.equal(reactAttachments.length, 1);
  assert.equal(reactAttachments[0].length, 1);
  assert.equal(reactAttachments[0][0].url, 'data:image/jpeg;base64,COMPRESSED_720P');
  assert.ok(toasts.length >= 1);
});
