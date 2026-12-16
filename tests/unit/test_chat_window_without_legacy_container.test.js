const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');

function readModule(relPath) {
  return fs.readFileSync(path.join(ROOT, relPath), 'utf8');
}

function assertChatTemplateHasNoLegacyInlineController() {
  const html = readModule('templates/chat.html');
  assert.equal(html.includes('// 独立窗口：窗口级 resize / 折叠'), false,
    'legacy standalone inline script must be stripped from templates/chat.html');
  assert.equal(html.includes('_gameRestoreTimer'), false);
  assert.equal(html.includes('_drawingGuessChatHiddenSnap'), false);
  assert.equal(html.includes('syncGameWindowStateOnInit'), false);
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
    readyState: 'complete',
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
    removeEventListener(type, fn) {
      const list = documentListeners.get(type) || [];
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
  };

  const pendingTimers = [];
  const windowObj = {
    nekoChatWindow: W,
    document,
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
    setTimeout: (fn) => { pendingTimers.push(fn); return pendingTimers.length; },
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    requestAnimationFrame: (fn) => { setImmediate(() => fn(0)); return 1; },
    cancelAnimationFrame() {},
    performance: { now: () => 0 },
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
    setTimeout: windowObj.setTimeout,
    clearTimeout: windowObj.clearTimeout,
    setInterval: windowObj.setInterval,
    clearInterval: windowObj.clearInterval,
    requestAnimationFrame: windowObj.requestAnimationFrame,
    cancelAnimationFrame: windowObj.cancelAnimationFrame,
    performance: windowObj.performance,
    Promise,
    Math,
    Number,
    String,
    Object,
    Date,
    encodeURIComponent,
  };
  context.globalThis = context;
  assertChatTemplateHasNoLegacyInlineController();
  for (const modPath of [
    'static/app/app-react-chat-window/bootstrap-01-surface-protocol.js',
    'static/app/app-react-chat-window/standalone-window-adapter.js',
    'static/app/app-react-chat-window/legacy-desktop-shim.js',
    'static/app/app-react-chat-window/game-lease-bridge.js',
  ]) {
    vm.runInNewContext(readModule(modPath), context, {
      filename: modPath,
      timeout: 5000,
    });
  }
  windowObj.__appReactChatWindowParts.standaloneWindowAdapter.init();
  windowObj.__appReactChatWindowParts.legacyDesktopShim.init();
  windowObj.__appReactChatWindowParts.gameLeaseBridge.init();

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

test('full appButtons.init() binds React host, compresses screenshots to 720p, and sends attachments without #chat-container', async () => {
  const buttonsSrc = fs.readFileSync(path.join(ROOT, 'static/app/app-buttons.js'), 'utf8');

  function makeFakeElement(tag) {
    let innerHtmlVal = '';
    const el = {
      tagName: String(tag || 'div').toUpperCase(),
      id: '',
      type: '',
      accept: '',
      multiple: false,
      disabled: false,
      value: '',
      className: '',
      textContent: '',
      src: '',
      alt: '',
      title: '',
      width: 0,
      height: 0,
      dataset: {},
      style: {},
      children: [],
      scrollLeft: 0,
      scrollWidth: 0,
      classList: makeClassList(),
      listeners: new Map(),
      get innerHTML() { return innerHtmlVal; },
      set innerHTML(v) {
        innerHtmlVal = String(v || '');
        if (innerHtmlVal === '') this.children.length = 0;
      },
      appendChild(child) {
        child.parentNode = this;
        this.children.push(child);
        return child;
      },
      remove() {
        if (this.parentNode && Array.isArray(this.parentNode.children)) {
          const idx = this.parentNode.children.indexOf(this);
          if (idx >= 0) this.parentNode.children.splice(idx, 1);
        }
      },
      addEventListener(type, fn) {
        if (!this.listeners.has(type)) this.listeners.set(type, []);
        this.listeners.get(type).push(fn);
      },
      removeEventListener() {},
      contains() { return false; },
      querySelector(sel) {
        if (sel === '.screenshot-thumbnail') {
          return this.children.find((c) => c.className === 'screenshot-thumbnail') || null;
        }
        return null;
      },
      getContext(kind) {
        if (kind !== '2d') return null;
        return { fillStyle: '', fillRect() {}, drawImage() {} };
      },
      toDataURL(mime, quality) {
        encodedCalls.push({ width: this.width, height: this.height, mime, quality });
        return `data:${mime};base64,COMPRESSED_${this.width}x${this.height}`;
      },
    };
    return el;
  }

  const encodedCalls = [];
  const reactAttachments = [];
  const sentPayloads = [];
  const toasts = [];
  const composerHiddenCalls = [];
  const hostCallbacks = {};

  // Only keep the non-legacy hidden #sidebar controls (never part of #chat-container).
  // All #chat-container descendants (#textSendButton, #textInputBox, #screenshotButton,
  // #screenshots-list, #screenshot-thumbnail-container, #screenshot-count, #clear-all-screenshots,
  // #text-input-area) are intentionally absent.
  const elements = new Map();
  for (const id of ['micButton', 'muteButton', 'screenButton', 'stopButton', 'resetSessionButton', 'returnSessionButton']) {
    const btn = makeFakeElement('button');
    btn.id = id;
    elements.set(id, btn);
  }

  const windowListeners = new Map();
  const documentListeners = new Map();
  const bodyEl = makeFakeElement('body');
  bodyEl.classList.add('electron-chat-window');
  const docObj = {
    body: bodyEl,
    documentElement: makeFakeElement('html'),
    createElement: makeFakeElement,
    getElementById: (id) => elements.get(id) || null,
    addEventListener(type, fn) {
      if (!documentListeners.has(type)) documentListeners.set(type, []);
      documentListeners.get(type).push(fn);
    },
  };

  const reactChatWindowHost = {
    getState: () => ({ composerAttachments: [] }),
    setComposerAttachments: (items) => { reactAttachments.push(items); },
    setOnComposerSubmit: (fn) => { hostCallbacks.onComposerSubmit = fn; },
    setOnComposerImportImage: (fn) => { hostCallbacks.onComposerImportImage = fn; },
    setOnComposerScreenshot: (fn) => { hostCallbacks.onComposerScreenshot = fn; },
    setOnComposerRemoveAttachment: (fn) => { hostCallbacks.onComposerRemoveAttachment = fn; },
    setOnAvatarInteraction: (fn) => { hostCallbacks.onAvatarInteraction = fn; },
    setHomeTutorialInteractionLocked() {},
    appendOptimisticUserMessage: () => 'opt-msg-1',
    updateMessageStatus() {},
    removeMessage() {},
  };

  const S = {
    screenshotCounter: 0,
    dom: {},
    isTextSessionActive: true,
    isRecording: false,
    voiceChatActive: false,
    proactiveChatEnabled: false,
    socket: {
      readyState: 1,
      send(raw) { sentPayloads.push(JSON.parse(raw)); },
    },
  };

  const winObj = {
    appState: S,
    appConst: {},
    appUtils: { isMobile: () => false },
    reactChatWindowHost,
    lanlan_config: { lanlan_name: 'Lan' },
    t: (key) => key,
    showStatusToast: (msg) => { toasts.push(msg); },
    showVoicePreparingToast() {},
    hideVoicePreparingToast() {},
    syncVoiceChatComposerHidden: (hidden) => { composerHiddenCalls.push(hidden); },
    syncFloatingMicButtonState() {},
    syncFloatingScreenButtonState() {},
    stopRecording() {},
    waitForVoiceConfigSwitchReady: () => Promise.resolve({ timedOut: true }),
    sessionStartIsCurrent: () => false,
    sessionStartSuperseded: () => false,
    hasAnyChatModeEnabled: () => false,
    resetProactiveChatBackoff() {},
    startScreenSharing() {},
    stopScreenSharing() {},
    stopMicCapture() {},
    appendMessage() {},
    setInterval: () => 0,
    clearInterval() {},
    setTimeout: () => 0,
    clearTimeout() {},
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(ev) {
      const list = (windowListeners.get(ev.type) || []).slice();
      for (const fn of list) fn(ev);
      return true;
    },
  };

  class FakeImage {
    set src(val) {
      this._src = val;
      this.naturalWidth = 1920;
      this.naturalHeight = 1080;
      setImmediate(() => { if (typeof this.onload === 'function') this.onload(); });
    }
    get src() { return this._src || ''; }
  }

  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }

  const ctx = {
    window: winObj,
    document: docObj,
    console: { log() {}, warn() {}, error() {}, debug() {} },
    Image: FakeImage,
    CustomEvent: FakeCustomEvent,
    WebSocket: { OPEN: 1 },
    File: class FakeFile {},
    navigator: { userAgent: '' },
    fetch: () => Promise.resolve({ ok: true, json: () => Promise.resolve({ available: false, enabled: false }) }),
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    Promise,
    Array,
    Date,
    Math,
    Number,
    String,
    Object,
    JSON,
    Error,
    encodeURIComponent,
  };
  ctx.globalThis = ctx;

  vm.runInNewContext(buttonsSrc, ctx, {
    filename: 'static/app/app-buttons.js',
    timeout: 5000,
  });

  // 1) Full appButtons.init() completes without throwing even though #chat-container is gone.
  assert.doesNotThrow(() => { winObj.appButtons.init(); });
  assert.equal(winObj.__NEKO_SCREENSHOT_CAPTURE_READY__, true);
  assert.equal(typeof hostCallbacks.onComposerSubmit, 'function');
  assert.equal(typeof hostCallbacks.onComposerScreenshot, 'function');
  assert.equal(typeof hostCallbacks.onComposerRemoveAttachment, 'function');
  assert.ok(S.dom.screenshotsList, 'detached fallback screenshotsList should be initialized');

  // 2) Screenshot proxy result listener migrated to app-buttons.js compresses 1080p -> 720p and syncs React host.
  assert.ok(windowListeners.has('neko:screenshot-result'), 'app-buttons.js must own neko:screenshot-result listener');
  winObj.dispatchEvent({
    type: 'neko:screenshot-result',
    detail: { dataUrl: 'data:image/png;base64,RAW_1080P', originalDataUrl: 'data:image/png;base64,RAW_1080P' },
  });
  await flushMicrotasks();
  await flushMicrotasks();

  assert.equal(encodedCalls.length, 1, 'real compressScreenshotDataUrlTo720p should run');
  assert.equal(encodedCalls[0].width, 1280);
  assert.equal(encodedCalls[0].height, 720);
  assert.equal(encodedCalls[0].mime, 'image/jpeg');
  assert.ok(
    reactAttachments.some((items) => items.length === 1 && items[0].url === 'data:image/jpeg;base64,COMPRESSED_1280x720'),
    'compressed screenshot should be synced to React host composer attachments',
  );
  assert.ok(toasts.length >= 1);

  // 3) Submitting via React composer callback sends both the queued screenshot and text over WebSocket.
  const submitted = await hostCallbacks.onComposerSubmit({
    text: 'hello with screenshot',
    requestId: 'req-no-legacy-1',
    submitMethod: 'enter',
  });
  assert.equal(submitted, true);
  assert.ok(
    sentPayloads.some((p) => p.action === 'stream_data' && p.input_type === 'screen' && p.data === 'data:image/jpeg;base64,COMPRESSED_1280x720'),
    'queued screenshot should be sent over WebSocket with input_type=screen',
  );
  assert.ok(
    sentPayloads.some((p) => p.action === 'stream_data' && p.input_type === 'text' && p.data === 'hello with screenshot'),
    'composer text should be sent over WebSocket',
  );
  assert.equal(S.dom.screenshotsList.children.length, 0, 'pending screenshot list should clear after send');
  assert.deepEqual(reactAttachments[reactAttachments.length - 1], []);

  // 4) Voice start failure (e.g. voice config switch timeout) cleanly restores React composer
  //    and shows error toast even when legacy #text-input-area is absent.
  S.isTextSessionActive = false;
  const micClickListeners = elements.get('micButton').listeners.get('click') || [];
  assert.equal(micClickListeners.length, 1);
  const toastsBeforeVoiceFail = toasts.length;
  await micClickListeners[0]();
  assert.deepEqual(composerHiddenCalls, [true, false], 'React composer should hide on start and unhide on catch');
  assert.equal(elements.get('micButton').disabled, false, 'micButton should be re-enabled after failure');
  assert.ok(toasts.length > toastsBeforeVoiceFail, 'error toast should still be shown after catch recovery');
});
