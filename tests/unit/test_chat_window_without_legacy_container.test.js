const { readWebSocketSource } = require('../support/websocket-source.cjs');
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const ROOT = path.resolve(__dirname, '../..');
const { runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));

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

function createSessionControlStore(options = {}) {
  const src = fs.readFileSync(path.join(ROOT, 'static/app/session-control-store.js'), 'utf8');
  const win = options.window || {};
  const ctx = {
    window: win,
    document: Object.prototype.hasOwnProperty.call(options, 'document') ? options.document : null,
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    Set,
    Map,
    String,
    Boolean,
    Number,
    Date,
  };
  ctx.globalThis = ctx;
  vm.runInNewContext(src, ctx, { filename: 'static/app/session-control-store.js', timeout: 5000 });
  return win.nekoSessionControl;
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
  const vmContext = vm.createContext(context);
  assertChatTemplateHasNoLegacyInlineController();
  runMigratedPartInContext('static/app/app-react-chat-window/bootstrap-01-surface-protocol.js', vmContext, { repoRoot: ROOT }).initBootstrapSurfaceProtocol();
  runMigratedPartInContext('static/app/app-react-chat-window/standalone-window-adapter.js', vmContext, { repoRoot: ROOT }).initStandaloneWindowAdapter();
  runMigratedPartInContext('static/app/app-react-chat-window/legacy-desktop-shim.js', vmContext, { repoRoot: ROOT }).initLegacyDesktopShim();
  runMigratedPartInContext('static/app/app-react-chat-window/game-lease-bridge.js', vmContext, { repoRoot: ROOT }).initGameLeaseBridge();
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

test('Live2D and PNGTuber main-page probes rely solely on #react-chat-window-root without #chat-container', () => {
  const live2dSrc = fs.readFileSync(path.join(ROOT, 'static/live2d/live2d-ui-buttons.js'), 'utf8');
  const pngtuberSrc = fs.readFileSync(path.join(ROOT, 'static/pngtuber-core.js'), 'utf8');

  assert.equal(
    live2dSrc.includes("if (!document.getElementById('react-chat-window-root'))"),
    true,
  );
  assert.equal(live2dSrc.includes('chat-container'), false);
  assert.equal(
    pngtuberSrc.includes("if (!document.getElementById('react-chat-window-root') || window.isViewerMode)"),
    true,
  );
  assert.equal(pngtuberSrc.includes('chat-container'), false);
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
      isConnected: false,
      classList: makeClassList(),
      listeners: new Map(),
      get innerHTML() { return innerHtmlVal; },
      set innerHTML(v) {
        innerHtmlVal = String(v || '');
        if (innerHtmlVal === '') {
          this.children.forEach((c) => { c.parentNode = null; });
          this.children.length = 0;
        }
      },
      appendChild(child) {
        child.parentNode = this;
        this.children.push(child);
        return child;
      },
      removeChild(child) {
        const idx = this.children.indexOf(child);
        if (idx >= 0) {
          this.children.splice(idx, 1);
          child.parentNode = null;
        }
        return child;
      },
      remove() {
        if (this.parentNode && Array.isArray(this.parentNode.children)) {
          const idx = this.parentNode.children.indexOf(this);
          if (idx >= 0) this.parentNode.children.splice(idx, 1);
        }
        this.parentNode = null;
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

  // Zero legacy DOM controls: neither #sidebar nor #chat-container descendants exist.
  const elements = new Map();
  const statusEl = makeFakeElement('div');
  statusEl.id = 'status';
  statusEl.style.display = 'none';
  elements.set('status', statusEl);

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

  const sessionControl = createSessionControlStore({ document: docObj });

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

  let isMobileMode = false;
  const winObj = {
    appState: S,
    appConst: {},
    appUtils: { isMobile: () => isMobileMode },
    nekoSessionControl: sessionControl,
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

  // 4) All 6 SessionControlStore actions are registered without #sidebar DOM, and voice start failure
  //    cleanly restores React composer + SessionControlStore state + error toast.
  for (const action of ['startVoice', 'startScreenShare', 'stopScreenShare', 'stopVoice', 'resetSession', 'returnSession']) {
    assert.equal(sessionControl.hasAction(action), true, `SessionControlStore must register ${action}`);
  }
  S.isTextSessionActive = false;
  const toastsBeforeVoiceFail = toasts.length;
  assert.equal(sessionControl.startVoice(), true, 'startVoice action should dispatch cleanly without #sidebar DOM');
  await flushMicrotasks();
  await flushMicrotasks();
  assert.deepEqual(composerHiddenCalls, [true, false], 'React composer should hide on start and unhide on catch');
  assert.equal(sessionControl.isMicDisabled(), false, 'mic should be re-enabled in SessionControlStore after failure');
  assert.equal(sessionControl.isMicActive(), false, 'mic active flag should clear in SessionControlStore after failure');
  assert.ok(toasts.length > toastsBeforeVoiceFail, 'error toast should still be shown after catch recovery');

  // 5) captureScreenshotToPendingList enforces non-DOM session state gates (goodbye, recording, text-session-starting)
  //    without relying on the removed #screenshotButton DOM disabled attribute.
  let rawCaptureCalls = 0;
  winObj.appButtons.captureScreenshotDataUrl = async () => {
    rawCaptureCalls += 1;
    return null;
  };
  let goodbyeActive = true;
  winObj.isNekoGoodbyeModeActive = () => goodbyeActive;
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block in goodbye mode');
  assert.equal(rawCaptureCalls, 0);

  goodbyeActive = false;
  let readonlyLocked = true;
  let terminalReadonly = false;
  let terminalHandover = false;
  winObj.nekoReadonlyLock = { isLocked: () => readonlyLocked };
  winObj.nekoTerminalControl = {
    isReadonly: () => terminalReadonly,
    isHandoverPending: () => terminalHandover,
  };
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block when readonly lock is active');
  readonlyLocked = false;
  terminalReadonly = true;
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block when terminal is readonly');
  terminalReadonly = false;
  terminalHandover = true;
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block while terminal handover is pending');
  assert.equal(rawCaptureCalls, 0);
  terminalHandover = false;
  S.isRecording = true;
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block while recording');
  assert.equal(rawCaptureCalls, 0);

  S.isRecording = false;
  winObj.appButtons._textSessionStartPromise = Promise.resolve();
  assert.equal(await winObj.appButtons.captureScreenshotToPendingList(), false, 'captureScreenshotToPendingList must block while initial text session is starting');
  assert.equal(rawCaptureCalls, 0);

  winObj.appButtons._textSessionStartPromise = null;
  await winObj.appButtons.captureScreenshotToPendingList();
  assert.equal(rawCaptureCalls, 1, 'captureScreenshotToPendingList must proceed once session-state gates are clear');

  // 5b) Mobile keeps composer/camera active during voice sessions (mirrors !U.isMobile() in syncVoiceChatComposerHidden).
  isMobileMode = true;
  S.isRecording = true;
  await winObj.appButtons.captureScreenshotToPendingList();
  assert.equal(rawCaptureCalls, 2, 'mobile captureScreenshotToPendingList must remain usable during voice recording');
  isMobileMode = false;
  S.isRecording = false;

  // 5c) Re-entrancy lock spans the entire capture + compression/enqueue lifecycle (not just captureScreenshotDataUrl).
  let releaseEnqueue = null;
  const origEnqueue = winObj.appButtons.enqueueCapturedScreenshotResult;
  winObj.appButtons.captureScreenshotDataUrl = async () => {
    rawCaptureCalls += 1;
    return { dataUrl: 'data:image/png;base64,OVERLAP_1', originalDataUrl: 'data:image/png;base64,OVERLAP_1' };
  };
  winObj.appButtons.enqueueCapturedScreenshotResult = () => new Promise((resolve) => {
    releaseEnqueue = resolve;
  });
  const firstCapturePromise = winObj.appButtons.captureScreenshotToPendingList();
  await flushMicrotasks();
  await flushMicrotasks();
  assert.equal(rawCaptureCalls, 3);
  const overlappingResult = await winObj.appButtons.captureScreenshotToPendingList();
  assert.equal(overlappingResult, false, 'overlapping captureScreenshotToPendingList during async compression/enqueue must be rejected');
  assert.equal(rawCaptureCalls, 3, 'overlapping call must not start a second captureScreenshotDataUrl');
  releaseEnqueue();
  await firstCapturePromise;
  winObj.appButtons.enqueueCapturedScreenshotResult = origEnqueue;

  // 6) Compact-history drop rollback removes temporary attachments from detached screenshotsList (isConnected === false)
  //    and restores only the pre-existing draft attachment when sendTextPayload refuses/fails.
  const draftItem = winObj.appButtons.addScreenshotToList('data:image/jpeg;base64,DRAFT_KEEP', null, { alt: 'draft' });
  assert.equal(draftItem.isConnected, false, 'detached screenshotsList children must have isConnected === false');
  assert.equal(S.dom.screenshotsList.children.length, 1);

  const origNormalize = winObj.appButtons.normalizeHistoryImageForPendingList;
  const origSendTextPayload = winObj.appButtons.sendTextPayload;
  winObj.appButtons.normalizeHistoryImageForPendingList = async (img) => img.url;
  winObj.appButtons.sendTextPayload = async () => false;

  const dropSent = await winObj.appButtons.sendCompactHistoryDropPayload({
    text: 'retry-me',
    images: [{ url: 'data:image/jpeg;base64,TEMP_HISTORY_DROP', alt: 'temp-drop' }],
  });
  assert.equal(dropSent, false);
  assert.equal(S.dom.screenshotsList.children.length, 1, 'failed history-drop temporary item must be removed from detached screenshotsList');
  assert.equal(S.dom.screenshotsList.children[0], draftItem, 'only the original draft attachment should remain after rollback');

  winObj.appButtons.normalizeHistoryImageForPendingList = origNormalize;
  winObj.appButtons.sendTextPayload = origSendTextPayload;
  S.dom.screenshotsList.innerHTML = '';
});

test('templates/index.html hoists hidden <div id="status"> outside deleted #sidebar and removes #chat-container', () => {
  const indexHtml = fs.readFileSync(path.join(ROOT, 'templates/index.html'), 'utf8');
  const chatHtml = fs.readFileSync(path.join(ROOT, 'templates/chat.html'), 'utf8');

  // 1) Life-saving contract: <div id="status" style="display: none;"></div> stays in templates/index.html.
  const statusMatch = indexHtml.match(/<div\s+id=["']status["']([^>]*)><\/div>/);
  assert.ok(statusMatch, 'templates/index.html must retain standalone <div id="status"></div>');
  assert.match(statusMatch[1], /display\s*:\s*none/i, '<div id="status"> must remain hidden via display: none');

  // 2) Neither templates/index.html nor templates/chat.html may contain #sidebar or #chat-container DOM shells.
  const forbiddenDomIds = [
    'sidebar',
    'sidebarbox',
    'chat-container',
    'chatContainer',
    'micButton',
    'muteButton',
    'screenButton',
    'stopButton',
    'resetSessionButton',
    'returnSessionButton',
  ];
  for (const [label, html] of [['templates/index.html', indexHtml], ['templates/chat.html', chatHtml]]) {
    for (const id of forbiddenDomIds) {
      const idRe = new RegExp(`\\bid\\s*=\\s*["']${id}["']`);
      assert.equal(idRe.test(html), false, `${label} must not contain deleted DOM element id="${id}"`);
    }
  }

  // 3) templates/chat.html must preserve Track 1B deferred shells while legacy standalone inline script is stripped by WEB-PR-4.
  assert.match(chatHtml, /id=["']live2d-container["']/, 'templates/chat.html must keep deferred #live2d-container');
  assert.match(chatHtml, /id=["']vrm-container["']/, 'templates/chat.html must keep deferred #vrm-container');
  assert.match(chatHtml, /id=["']subtitle-display["']/, 'templates/chat.html must keep deferred #subtitle-display');
  assert.equal(chatHtml.includes('// 独立窗口：窗口级 resize / 折叠'), false, 'templates/chat.html must have legacy standalone inline script stripped by WEB-PR-4');
});

test('zero-#sidebar/zero-#chat-container runtime runs app.js (#status), app-chat-adapter, surface-floating-controls, and app-terminal-control cleanly', async () => {
  function makeNode(tag, id = '') {
    const classes = new Set();
    const attrs = new Map();
    const styles = new Map();
    const children = [];
    const node = {
      tagName: String(tag || 'div').toUpperCase(),
      id,
      textContent: '',
      innerHTML: '',
      className: '',
      dataset: {},
      children,
      childNodes: children,
      style: {
        setProperty(k, v) { styles.set(k, v); this[k] = v; },
        removeProperty(k) { styles.delete(k); delete this[k]; },
        getPropertyValue(k) { return styles.get(k) || ''; },
      },
      classList: {
        add(...names) { names.forEach((n) => classes.add(n)); },
        remove(...names) { names.forEach((n) => classes.delete(n)); },
        contains(name) { return classes.has(name); },
        toggle(name, force) {
          const next = typeof force === 'boolean' ? force : !classes.has(name);
          if (next) classes.add(name);
          else classes.delete(name);
          return next;
        },
      },
      setAttribute(k, v) { attrs.set(k, String(v)); },
      getAttribute(k) { return attrs.has(k) ? attrs.get(k) : null; },
      removeAttribute(k) { attrs.delete(k); },
      addEventListener() {},
      removeEventListener() {},
      appendChild(child) { children.push(child); child.parentNode = node; return child; },
      querySelector(sel) {
        if (sel === '#status-toast-text') return children.find((c) => c.id === 'status-toast-text') || null;
        if (sel === '#status-toast-close') return children.find((c) => c.id === 'status-toast-close') || null;
        return null;
      },
      querySelectorAll() { return []; },
      closest() { return null; },
      matches() { return false; },
    };
    return node;
  }

  // Active non-legacy DOM only (#status, #status-toast, #live2d-container) — zero #sidebar, zero #chat-container.
  const statusEl = makeNode('div', 'status');
  statusEl.style.display = 'none';
  const statusToastEl = makeNode('div', 'status-toast');
  const live2dContainerEl = makeNode('div', 'live2d-container');
  const live2dCanvasEl = makeNode('canvas', 'live2d-canvas');
  const bodyEl = makeNode('body');
  const docEl = makeNode('html');
  const domMap = new Map([
    ['status', statusEl],
    ['status-toast', statusToastEl],
    ['live2d-container', live2dContainerEl],
    ['live2d-canvas', live2dCanvasEl],
  ]);

  const doc = {
    readyState: 'complete',
    body: bodyEl,
    documentElement: docEl,
    getElementById: (id) => domMap.get(id) || null,
    querySelector: () => null,
    querySelectorAll: () => [],
    createElement: (tag) => makeNode(tag),
    addEventListener() {},
    removeEventListener() {},
  };

  // 1) app.js init_app caches S.dom.statusElement and omits deleted #sidebar / #chat-container DOM fields.
  const appState = { dom: {}, isRecording: false, voiceChatActive: false, isTextSessionActive: false, isSwitchingMode: false };
  const appWin = {
    appState,
    location: { pathname: '/', origin: 'http://localhost:48911' },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
    appUi: { initFloatingButtonListeners() {}, ensureHiddenElements() {}, initFinalUiGuards() {} },
    appButtons: { init() {} },
    appAutostartPrompt: { init() {} },
    appChatAvatar: { init() {} },
    appWebSocket: { connectWebSocket() {} },
    appSettings: { initProactiveChatScheduler() {} },
    appAgent: {},
  };
  appWin.window = appWin;
  const appCtx = {
    window: appWin,
    document: doc,
    console: { log() {}, warn() {}, error() {} },
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    Object,
    Array,
    Date,
    String,
    Number,
    Promise,
  };
  appCtx.globalThis = appCtx;
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, 'static/app/app.js'), 'utf8'), appCtx, {
    filename: 'static/app/app.js',
    timeout: 5000,
  });
  appCtx.init_app();
  assert.equal(appState.dom.statusElement, statusEl, 'app.js must continue caching S.dom.statusElement');
  assert.equal(appState.dom.statusToast, statusToastEl, 'app.js must continue caching S.dom.statusToast');
  for (const removedKey of ['micButton', 'muteButton', 'screenButton', 'stopButton', 'resetSessionButton', 'returnSessionButton', 'chatContainer']) {
    assert.equal(Object.prototype.hasOwnProperty.call(appState.dom, removedKey), false, `app.js must not cache removed S.dom.${removedKey}`);
  }

  // 2) app-chat-adapter.js marks react-chat-adapter-active and routes appendMessage without #chat-container.
  const reactMessages = [];
  const adapterWin = {
    appState: { dom: { statusElement: statusEl }, isRecording: false },
    appChat: { isFirstUserInput: () => false, markFirstUserInput() {} },
    lanlan_config: { lanlan_name: 'Lan' },
    location: { pathname: '/', origin: 'http://localhost:48911' },
    reactChatWindowHost: {
      appendMessage(msg) { reactMessages.push(msg); return msg; },
      openWindow() {},
      getState: () => ({ messages: reactMessages }),
      setPowerDetailHandler() {},
    },
    addEventListener() {},
    removeEventListener() {},
    dispatchEvent() { return true; },
  };
  adapterWin.window = adapterWin;
  const adapterCtx = {
    window: adapterWin,
    document: doc,
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    setTimeout: () => 0,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    Promise,
    Object,
    Array,
    Date,
    String,
    Number,
    JSON,
    Math,
    Set,
    Map,
  };
  adapterCtx.globalThis = adapterCtx;
  vm.runInNewContext(fs.readFileSync(path.join(ROOT, 'static/app/app-chat-adapter.js'), 'utf8'), adapterCtx, {
    filename: 'static/app/app-chat-adapter.js',
    timeout: 5000,
  });
  assert.equal(bodyEl.classList.contains('react-chat-adapter-active'), true, 'app-chat-adapter must mark body without #chat-container');
  adapterWin.appendMessage('hello without legacy container', 'user', true);
  assert.ok(
    reactMessages.some((m) => m && m.role === 'user' && JSON.stringify(m).includes('hello without legacy container')),
    'appendMessage must route messages to React host without #chat-container'
  );

  // 3) bootstrap-goodbye-and-toasts.js + surface-floating-controls.js + app-terminal-control.js
  //    run end-to-end with zero #sidebar / #chat-container DOM and write status text into #status.
  const uiWinListeners = new Map();
  const composerHiddenCalls = [];
  const startVoiceCalls = [];
  const resetCalls = [];
  const uiState = {
    dom: { statusElement: statusEl, statusToast: statusToastEl },
    isRecording: false,
    voiceChatActive: false,
    voiceStartPending: false,
    isSwitchingMode: false,
    isTextSessionActive: false,
    socket: null,
  };
  const uiStore = createSessionControlStore({ document: doc });
  uiStore.registerAction('startVoice', () => { startVoiceCalls.push(true); return true; });
  uiStore.registerAction('resetSession', () => { resetCalls.push(true); return true; });

  const uiWin = {
    appState: uiState,
    appConst: {},
    appUtils: { isMobile: () => false },
    nekoSessionControl: uiStore,
    lanlan_config: { lanlan_name: 'Lan' },
    location: { pathname: '/', origin: 'http://localhost:48911' },
    innerWidth: 1280,
    isMobileWidth: () => false,
    t: (k) => k,
    syncVoiceChatComposerHidden: (hidden) => composerHiddenCalls.push(hidden),
    syncFloatingMicButtonState() {},
    syncFloatingScreenButtonState() {},
    stopMicCapture() {},
    startScreenSharing() {},
    stopScreenSharing() {},
    addEventListener(type, fn) {
      if (!uiWinListeners.has(type)) uiWinListeners.set(type, []);
      uiWinListeners.get(type).push(fn);
    },
    removeEventListener(type, fn) {
      const list = uiWinListeners.get(type) || [];
      const idx = list.indexOf(fn);
      if (idx >= 0) list.splice(idx, 1);
    },
    dispatchEvent(ev) {
      const list = (uiWinListeners.get(ev.type) || []).slice();
      for (const fn of list) fn(ev);
      return true;
    },
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    sessionStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    setTimeout: (fn) => { if (typeof fn === 'function') fn(); return 1; },
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    requestAnimationFrame: (fn) => { if (typeof fn === 'function') fn(0); return 1; },
    cancelAnimationFrame() {},
  };
  uiWin.window = uiWin;

  const observedNodes = [];
  const uiCtx = {
    window: uiWin,
    document: doc,
    lanlan_config: uiWin.lanlan_config,
    console: { log() {}, warn() {}, error() {} },
    CustomEvent: class CustomEvent { constructor(type, init = {}) { this.type = type; this.detail = init.detail; } },
    MutationObserver: class FakeMutationObserver {
      constructor(cb) { this.cb = cb; }
      observe(target, opts) { observedNodes.push({ target, opts }); }
      disconnect() {}
    },
    getComputedStyle: (el) => ({ display: (el && el.style && el.style.display) || 'none', visibility: (el && el.style && el.style.visibility) || 'hidden' }),
    WebSocket: { OPEN: 1 },
    navigator: { userAgent: '' },
    localStorage: uiWin.localStorage,
    sessionStorage: uiWin.sessionStorage,
    setTimeout: (fn) => { if (typeof fn === 'function') fn(); return 1; },
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    requestAnimationFrame: (fn) => { if (typeof fn === 'function') fn(0); return 1; },
    cancelAnimationFrame() {},
    Promise,
    Object,
    Array,
    Date,
    String,
    Number,
    JSON,
    Math,
    Set,
    Map,
    RegExp,
    encodeURIComponent,
  };
  uiWin.getComputedStyle = uiCtx.getComputedStyle;
  uiCtx.globalThis = uiCtx;
  vm.createContext(uiCtx);

  vm.runInContext(fs.readFileSync(path.join(ROOT, 'static/app/app-terminal-control.js'), 'utf8'), uiCtx, {
    filename: 'static/app/app-terminal-control.js',
    timeout: 5000,
  });
  const { runMigratedPartInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
  const uiBootstrapMod = runMigratedPartInContext('static/app/app-ui/bootstrap-goodbye-and-toasts.js', uiCtx, { repoRoot: ROOT });
  const uiRt = uiBootstrapMod.createUiRuntime();
  uiBootstrapMod.initBootstrapGoodbyeAndToasts(uiRt);
  runMigratedPartInContext('static/app/app-ui/model-display.js', uiCtx, { repoRoot: ROOT }).initModelDisplay(uiRt);
  runMigratedPartInContext('static/app/app-ui/return-transitions.js', uiCtx, { repoRoot: ROOT }).initReturnTransitions(uiRt);
  runMigratedPartInContext('static/app/app-ui/return-window-drag.js', uiCtx, { repoRoot: ROOT }).initReturnWindowDrag(uiRt);
  runMigratedPartInContext('static/app/app-ui/surface-floating-controls.js', uiCtx, { repoRoot: ROOT }).initSurfaceFloatingControls(uiRt);
  runMigratedPartInContext('static/app/app-ui/wrapup-final-guards.js', uiCtx, { repoRoot: ROOT }).initWrapupFinalGuards(uiRt);

  // Final UI guards keep hoisted #status hidden and observed even without #sidebar/#sidebarbox.
  assert.doesNotThrow(() => uiWin.appUi.initFinalUiGuards());
  assert.equal(statusEl.style.getPropertyValue('display'), 'none');
  assert.ok(observedNodes.some((entry) => entry.target === statusEl), 'MutationObserver must still watch hoisted #status');

  // Status text chain writes directly into hoisted #status without #sidebar.
  uiWin.showStatusToast('Voice system ready', 3000);
  assert.equal(statusEl.textContent, 'Voice system ready', 'showStatusToast must still write into hoisted #status');

  // Floating controls operate cleanly on SessionControlStore with zero #sidebar / #chat-container DOM.
  assert.doesNotThrow(() => uiWin.appUi.initFloatingButtonListeners());
  uiStore.setScreenState({ active: true }, 'test-screen-active');
  uiWin.dispatchEvent({ type: 'live2d-return-click', detail: {} });
  await flushMicrotasks();
  assert.equal(uiStore.isScreenSharing(), false, 'return click must clear screen sharing via SessionControlStore');
  assert.equal(uiStore.isMicDisabled(), false, 'return click must restore mic enabled via SessionControlStore');
  assert.ok(composerHiddenCalls.includes(false), 'return click must unhide React composer');

  // Terminal control gates returnSession / startVoice and demotes cleanly via SessionControlStore.
  uiStore.patch({ mic: { active: true, recording: true, disabled: true }, screen: { active: true, disabled: false } }, 'pre-demote');
  uiWin.nekoTerminalControl.receive({ event: 'handover_pending' });
  assert.equal(uiWin.nekoTerminalControl.canExecuteSessionAction('returnSession'), false);
  uiWin.nekoTerminalControl.receive({ event: 'role', role: 'readonly' });
  assert.equal(uiStore.isMicActive(), false, 'readonly demote must clear mic active via SessionControlStore');
  assert.equal(uiStore.isScreenSharing(), false, 'readonly demote must clear screen sharing via SessionControlStore');
  assert.equal(uiWin.nekoTerminalControl.canExecuteSessionAction('startVoice'), false);
});

test('static guard: all WEB-PR-2a production files prohibit reintroducing #sidebar, #chat-container, and deleted button IDs', () => {
  const forbiddenPatterns = [
    /#sidebar\b/,
    /#sidebarbox\b/,
    /#chat-container\b/,
    /#chatContainer\b/,
    /['"`]sidebar['"`]/,
    /['"`]sidebarbox['"`]/,
    /['"`]chat-container['"`]/,
    /['"`]chatContainer['"`]/,
    /['"`#]micButton\b/,
    /['"`#]muteButton\b/,
    /['"`#]screenButton\b/,
    /['"`#]stopButton\b/,
    /['"`#]resetSessionButton\b/,
    /['"`#]returnSessionButton\b/,
  ];

  const fullFileTargets = [
    'templates/index.html',
    'static/css/index.css',
    'static/css/dark-mode.css',
    'static/css/tutorial-styles.css',
    'static/css/yui-guide.css',
    'static/app/app.js',
    'static/app/app-chat-adapter.js',
    'static/app/app-character.js',
    'static/app/app-buttons.js',
    'static/app/app-websocket.js',
    'static/app/app-terminal-control.js',
    'static/app/app-ui/surface-floating-controls.js',
  ];

  const { readMigratedPartSource } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
  for (const rel of fullFileTargets) {
    const src = rel === 'static/app/app-websocket.js'
      ? readWebSocketSource()
      : rel.startsWith('static/app/app-ui/')
      ? readMigratedPartSource(rel, { repoRoot: ROOT })
      : fs.readFileSync(path.join(ROOT, rel), 'utf8');
    for (const pattern of forbiddenPatterns) {
      const match = src.match(pattern);
      assert.equal(
        match,
        null,
        `${rel} must not reintroduce legacy #sidebar / #chat-container / hidden button reference (matched: ${match && match[0]})`
      );
    }
  }

  // templates/chat.html: legacy standalone inline script is now stripped, so guard the entire template.
  const chatHtml = fs.readFileSync(path.join(ROOT, 'templates/chat.html'), 'utf8');
  assert.equal(chatHtml.includes('// 独立窗口：窗口级 resize / 折叠'), false, 'templates/chat.html must not reintroduce legacy standalone inline script');
  for (const pattern of forbiddenPatterns) {
    const match = chatHtml.match(pattern);
    assert.equal(
      match,
      null,
      `templates/chat.html must not reintroduce legacy reference (matched: ${match && match[0]})`
    );
  }

  // Preserve public hotkey entrypoints (toggleVoiceSession / toggleScreenShare / triggerScreenshot) intact.
  const commonUiSrc = fs.readFileSync(path.join(ROOT, 'static/common_ui.js'), 'utf8');
  assert.ok(commonUiSrc.includes('window.toggleVoiceSession = function'), 'toggleVoiceSession must remain exposed');
  assert.ok(commonUiSrc.includes('window.toggleScreenShare = function'), 'toggleScreenShare must remain exposed');
  assert.ok(commonUiSrc.includes('window.triggerScreenshot = function'), 'triggerScreenshot must remain exposed');
});

test('common_ui.js executes cleanly without #sidebar/#chat-container DOM, exposes global hotkeys, and routes triggerScreenshot to appButtons', async () => {
  const commonUiSrc = fs.readFileSync(path.join(ROOT, 'static/common_ui.js'), 'utf8');
  const windowListeners = new Map();
  const docListeners = new Map();
  const dispatched = [];
  let screenshotCaptureCalls = 0;
  let tutorialBlocked = false;
  let goodbyeActive = false;
  let readonlyLocked = false;
  let terminalReadonly = false;
  let terminalHandover = false;

  const statusEl = { id: 'status', style: { display: 'none' } };
  let legacyScreenshotButton = null;
  const doc = {
    getElementById: (id) => {
      if (id === 'status') return statusEl;
      if (id === 'screenshotButton') return legacyScreenshotButton;
      return null;
    },
    createElement: (tag) => ({ tagName: String(tag || 'div').toUpperCase(), style: {}, textContent: '', className: '' }),
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    removeEventListener() {},
  };

  const sessionControl = createSessionControlStore({ document: doc });
  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    devicePixelRatio: 1,
    isRecording: false,
    nekoSessionControl: sessionControl,
    appButtons: {
      captureScreenshotToPendingList() {
        screenshotCaptureCalls += 1;
        return Promise.resolve();
      },
    },
    isNekoShortcutBlockedByTutorial: () => tutorialBlocked,
    isNekoGoodbyeModeActive: () => goodbyeActive,
    nekoReadonlyLock: { isLocked: () => readonlyLocked },
    nekoTerminalControl: {
      isReadonly: () => terminalReadonly,
      isHandoverPending: () => terminalHandover,
    },
    addEventListener(type, fn) {
      if (!windowListeners.has(type)) windowListeners.set(type, []);
      windowListeners.get(type).push(fn);
    },
    removeEventListener() {},
    dispatchEvent(ev) {
      dispatched.push(ev);
      const list = (windowListeners.get(ev.type) || []).slice();
      for (const fn of list) fn(ev);
      return true;
    },
  };
  win.window = win;

  class FakeNode {}
  class FakeMutationObserver {
    observe() { throw new Error('MutationObserver must not observe missing chatContentWrapper'); }
    disconnect() {}
  }
  class FakeCustomEvent {
    constructor(type, init = {}) {
      this.type = type;
      this.detail = init.detail;
    }
  }

  const ctx = {
    window: win,
    document: doc,
    Node: FakeNode,
    MutationObserver: FakeMutationObserver,
    CustomEvent: FakeCustomEvent,
    console: { log() {}, warn() {}, error() {} },
    localStorage: { getItem: () => null, setItem() {} },
    setTimeout: (fn) => { if (typeof fn === 'function') fn(); return 1; },
    clearTimeout() {},
    requestAnimationFrame: (fn) => { if (typeof fn === 'function') fn(0); return 1; },
    cancelAnimationFrame() {},
    Promise,
    Object,
    Array,
    Number,
    String,
    Boolean,
    Math,
    Date,
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);

  // 1) Loading full common_ui.js without #chat-container or #sidebar must not throw.
  assert.doesNotThrow(() => {
    vm.runInContext(commonUiSrc, ctx, { filename: 'static/common_ui.js', timeout: 5000 });
  });

  // 2) Legacy #chat-container helpers and observers are removed; lifecycle events remain safe.
  for (const fn of docListeners.get('DOMContentLoaded') || []) {
    await fn();
  }
  assert.doesNotThrow(() => {
    win.dispatchEvent({ type: 'resize' });
    win.dispatchEvent({ type: 'electron-display-changed' });
    assert.equal(ctx.isCollapsed, undefined);
    assert.equal(ctx.scrollToBottom, undefined);
    assert.equal(ctx.addNewMessage, undefined);
    assert.equal(win.ChatDialogSnap, undefined);
  });

  // 3) All 3 Electron global hotkey bridges must be mounted.
  assert.equal(typeof win.toggleVoiceSession, 'function', 'window.toggleVoiceSession must be mounted');
  assert.equal(typeof win.toggleScreenShare, 'function', 'window.toggleScreenShare must be mounted');
  assert.equal(typeof win.triggerScreenshot, 'function', 'window.triggerScreenshot must be mounted');

  // 4) toggleVoiceSession & toggleScreenShare dispatch expected events cleanly.
  win.toggleVoiceSession();
  assert.ok(
    dispatched.some((e) => e.type === 'live2d-mic-toggle' && e.detail && e.detail.active === true),
    'toggleVoiceSession must dispatch live2d-mic-toggle'
  );
  win.isRecording = true;
  win.toggleScreenShare();
  assert.ok(
    dispatched.some((e) => e.type === 'live2d-screen-toggle' && e.detail && e.detail.active === true),
    'toggleScreenShare must dispatch live2d-screen-toggle while recording'
  );

  // 5) triggerScreenshot respects voice-recording and tutorial guards, then falls back to appButtons.captureScreenshotToPendingList().
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked while recording');

  win.isRecording = false;
  tutorialBlocked = true;
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked during tutorial');

  tutorialBlocked = false;
  goodbyeActive = true;
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked during goodbye mode');

  goodbyeActive = false;
  readonlyLocked = true;
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked while readonly lock is active');
  readonlyLocked = false;
  terminalReadonly = true;
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked while terminal is readonly');
  terminalReadonly = false;
  terminalHandover = true;
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 0, 'triggerScreenshot must be blocked while terminal handover is pending');
  terminalHandover = false;

  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 1, 'triggerScreenshot must invoke appButtons.captureScreenshotToPendingList without #screenshotButton');

  // If a legacy #screenshotButton exists and is disabled, respect disabled state instead of falling through.
  legacyScreenshotButton = { disabled: true, click() { throw new Error('disabled screenshotButton must not be clicked'); } };
  win.triggerScreenshot();
  assert.equal(screenshotCaptureCalls, 1, 'disabled legacy #screenshotButton must not bypass disabled guard into appButtons fallback');
  legacyScreenshotButton = null;
});

test('scripts/session_handoff_acceptance.js drives voice bootstrap/stop/restart via nekoSessionControl without #sidebar DOM', async () => {
  const harnessSrc = fs.readFileSync(path.join(ROOT, 'scripts/session_handoff_acceptance.js'), 'utf8');
  assert.doesNotMatch(harnessSrc, /\b(?:micButton|muteButton)\b/, 'session_handoff_acceptance.js must not reference deleted #micButton/#muteButton');

  const doc = { getElementById: () => null };
  const sessionControl = createSessionControlStore({ document: doc });
  const actionLog = [];
  const socketListeners = new Map();
  let reqSeq = 0;

  const S = {
    isRecording: false,
    voiceStartPending: false,
    isPlaying: false,
    voiceChatActive: false,
    socket: {
      readyState: 1,
      send(raw) {
        const msg = JSON.parse(raw);
        if (msg.action === 'start_session') {
          setImmediate(() => {
            S.isRecording = true;
            const list = socketListeners.get('message') || [];
            for (const fn of list) {
              fn({ data: JSON.stringify({ type: 'session_started', request_id: msg.request_id }) });
            }
          });
        }
      },
      addEventListener(type, fn) {
        if (!socketListeners.has(type)) socketListeners.set(type, []);
        socketListeners.get(type).push(fn);
      },
      removeEventListener(type, fn) {
        const list = socketListeners.get(type) || [];
        const idx = list.indexOf(fn);
        if (idx >= 0) list.splice(idx, 1);
      },
    },
  };

  sessionControl.registerAction('startVoice', () => {
    actionLog.push('startVoice');
    reqSeq += 1;
    sessionControl.patch({ mic: { disabled: true, active: true }, mute: { disabled: false } }, 'test-start');
    S.socket.send(JSON.stringify({ action: 'start_session', request_id: `req-${reqSeq}` }));
  });
  sessionControl.registerAction('stopVoice', () => {
    actionLog.push('stopVoice');
    S.isRecording = false;
    sessionControl.patch({ mic: { disabled: false, active: false }, mute: { disabled: true } }, 'test-stop');
    S.socket.send(JSON.stringify({ action: 'pause_session' }));
  });
  sessionControl.patch({ mic: { disabled: false }, mute: { disabled: true } }, 'init');

  const win = {
    appState: S,
    nekoSessionControl: sessionControl,
  };
  win.window = win;

  const ctx = {
    window: win,
    document: doc,
    location: { pathname: '/' },
    WebSocket: { OPEN: 1 },
    performance: { now: () => Date.now() },
    console: { info() {}, warn() {}, log() {}, error() {} },
    setTimeout,
    clearTimeout,
    Promise,
    Date,
    Object,
    Array,
    JSON,
    Error,
  };
  ctx.globalThis = ctx;
  vm.runInNewContext(harnessSrc, ctx, { filename: 'scripts/session_handoff_acceptance.js', timeout: 5000 });

  const run = await win.sessionHandoffAcceptance.run({
    environment: 'browser',
    phase: 'idle',
    repetitions: 1,
    gaps: [0],
    audioTimeoutMs: 30,
  });
  assert.deepEqual(actionLog, ['startVoice', 'stopVoice', 'startVoice'], 'harness must drive bootstrap, stop, and restart through nekoSessionControl');
  assert.equal(run.rows.length, 2);
  assert.equal(run.rows[0].outcome, 'ready');
  assert.equal(run.rows[1].outcome, 'incomplete_audio');
  assert.notEqual(run.outcome, 'failed', 'harness must not fail with UI unavailable without #sidebar DOM');

  // When startVoice is disabled in SessionControlStore, fail fast with a clear error.
  S.isRecording = false;
  sessionControl.patch({ mic: { disabled: true } }, 'disable-mic');
  const blockedRun = await win.sessionHandoffAcceptance.run({
    environment: 'browser',
    phase: 'idle',
    repetitions: 1,
    gaps: [0],
    audioTimeoutMs: 30,
  });
  assert.equal(blockedRun.outcome, 'failed');
  assert.match(blockedRun.reason, /Session control unavailable: startVoice/);
});
