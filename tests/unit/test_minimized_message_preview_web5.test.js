'use strict';

/**
 * Behavioral & static contract tests for Track 1A WEB-PR-5:
 * - Zero 500ms polling under protocol v1 (`STATE_SNAPSHOT` visible/hostDragActive sync close + Quadrant-3 shim isolation)
 * - Event-driven viewport convergence (`ResizeObserver(document.documentElement)` + `visualViewport.resize` + `window.resize`)
 *   + single 150ms safety fallback (`SAME_WINDOW_VIEWPORT_FALLBACK_MS`)
 * - A5.1 strict fast-path gate + B7.2 sync re-check + `report-viewport-committed`
 * - Authoritative DIP `bounds` + `workArea` + `zoomFactor` layout (zero squish, zero `placedTooEarly` double-flash)
 * - 240Hz refresh rate & 1366x768 @ 150% DPI (`zoomFactor: 1.5`) & narrow-viewport rapid new replies
 * - All 6 `MinimizedImplementation` variants + all non-standalone `hostKind` values + Pure Web dual-path
 * - V3-9 guardrails (`hostDragActive`, `getGeometry()`, drag handoff probes)
 * - Audit `#4902` item C4 (`openWindow({ source: 'user' })`)
 * - Appendix #8 zero `window.screenX/screenY/screenLeft/screenTop/outerWidth/outerHeight` static guard
 */

const test = require('node:test');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const {
  domainSourcePaths,
  initChatHostInContext,
} = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));

const PARTS_DIR = path.join(ROOT, 'static/app/app-react-chat-window');
const read = (relPath) => fs.readFileSync(path.join(ROOT, relPath), 'utf8').replace(/\r\n/g, '\n');
const CHAT_HTML = read('templates/chat.html');
const OVERLAY_HTML = (() => {
  const { document } = new JSDOM(CHAT_HTML).window;
  return document.getElementById('react-chat-window-overlay').outerHTML;
})();

const BALL = 58;
const VIEW_PAD = 17;

const STANDALONE_MINIMIZED_IMPLEMENTATIONS = [
  'external-ball-opacity-carrier',
  'external-ball-shape-carrier',
  'external-ball-x11-dom-carrier',
  'external-ball-niri-shape-carrier',
  'native-wayland-self-ball',
];

const flush = async () => {
  for (let i = 0; i < 30; i += 1) await Promise.resolve();
};

function installClock(w, { frameMs = 16 } = {}) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const timerHistory = [];
  const intervals = [];
  const add = (fn, delay, kind = 'timeout') => {
    const id = nextId;
    nextId += 1;
    const safeDelay = Math.max(0, Number(delay) || 0);
    const entry = { id, at: now + safeDelay, delay: safeDelay, kind, fn, cleared: false };
    timers.set(id, entry);
    timerHistory.push(entry);
    return id;
  };
  w.setTimeout = (fn, delay) => add(fn, delay, 'timeout');
  w.clearTimeout = (id) => {
    const entry = timers.get(id);
    if (entry) entry.cleared = true;
    timers.delete(id);
  };
  const clock = { frameMs };
  w.requestAnimationFrame = (fn) => add(() => fn(now), clock.frameMs, 'raf');
  w.cancelAnimationFrame = (id) => {
    const entry = timers.get(id);
    if (entry) entry.cleared = true;
    timers.delete(id);
  };
  w.setInterval = (fn, delay) => {
    const entry = { id: -intervals.length - 1, fn, delay: Number(delay) || 0, cleared: false };
    intervals.push(entry);
    return entry.id;
  };
  w.clearInterval = (id) => {
    const entry = intervals.find((item) => item.id === id);
    if (entry) entry.cleared = true;
  };
  return Object.assign(clock, {
    timers,
    timerHistory,
    intervals,
    now: () => now,
    activeTimeouts: () => [...timers.values()].filter((entry) => entry.kind === 'timeout'),
    activeIntervals: () => intervals.filter((entry) => !entry.cleared),
    async advance(ms) {
      const end = now + ms;
      await flush();
      for (;;) {
        const due = [...timers.entries()]
          .filter(([, entry]) => entry.at <= end)
          .sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
        if (!due) break;
        timers.delete(due[0]);
        now = Math.max(now, due[1].at);
        due[1].fn();
        await flush();
      }
      now = end;
    },
  });
}

function makeSnapshot(overrides = {}) {
  return Object.assign(
    {
      protocolVersion: 1,
      seq: 1,
      epoch: 1,
      hostSession: 'host-session-web5',
      reason: 'init',
      visible: true,
      renderActive: true,
      surfaceMode: 'compact',
      basePresentation: 'minimized-self-ball',
      compactPresentation: 'minimized-self-ball',
      effectiveSurfaceMode: 'minimized',
      minimizedImplementation: 'same-window-page-ball',
      suppressions: [],
      ownerLease: null,
      activeGameRoute: null,
      bounds: { x: 800, y: 700, width: 92, height: 92 },
      workArea: { x: 0, y: 0, width: 1920, height: 1040 },
      hostBounds: { x: 0, y: 0, width: 1920, height: 1040 },
      hostKind: 'pet',
      displayId: 'primary',
      zoomFactor: 1,
      viewportRevision: 1,
      initialMinimized: true,
      hostDragActive: false,
      timestamp: 1000,
    },
    overrides,
  );
}

function createFakeVisualViewport(initialWidth, initialHeight) {
  const listeners = new Set();
  const vv = {
    offsetLeft: 0,
    offsetTop: 0,
    width: initialWidth,
    height: initialHeight,
    addEventListener(type, fn, opts) {
      if (type !== 'resize' || typeof fn !== 'function') return;
      const entry = { fn };
      listeners.add(entry);
      if (opts && opts.signal) {
        if (opts.signal.aborted) {
          listeners.delete(entry);
        } else {
          opts.signal.addEventListener('abort', () => listeners.delete(entry), { once: true });
        }
      }
    },
    removeEventListener(type, fn) {
      if (type !== 'resize') return;
      for (const entry of listeners) {
        if (entry.fn === fn) listeners.delete(entry);
      }
    },
    dispatchResize() {
      for (const entry of [...listeners]) entry.fn({ type: 'resize' });
    },
    listenerCount: () => listeners.size,
  };
  return vv;
}

async function createWeb5Harness(t, options = {}) {
  const {
    web = false,
    protocolV1 = !web,
    frameMs = 16,
    hostKind = 'pet',
    hostSession = 'host-session-web5',
    epoch = 1,
    initialSnapshot = true,
    supportsSurfaceSnapshot = protocolV1,
    minimizedImplementation = 'same-window-page-ball',
    zoomFactor = 1,
    workArea = { x: 0, y: 0, width: 1920, height: 1040 },
    initialBounds = { x: 800, y: 700, width: 92, height: 92 },
    initialViewport = null,
    viewportRevision = 1,
    text = { width: 200, height: 200 },
    forceSyncBoundsNoChange = false,
    onSyncBounds = null,
    onDispatchCommand = null,
    reducedMotion = true,
  } = options;

  const dom = new JSDOM(
    `<!doctype html><head><style>
      .neko-minimized-message-frame { --message-max-block-size: 280px; }
      .neko-minimized-card { padding: 12px 0; border: 1px solid; }
      .neko-minimized-message-frame button { margin: 0; }
    </style></head><body class="${web ? '' : 'electron-chat-window neko-electron-runtime'}">${OVERLAY_HTML}</body>`,
    { url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only', pretendToBeVisual: true },
  );
  const w = dom.window;
  t.after(() => w.close());
  if (w.document.readyState !== 'complete') {
    await new Promise((resolve) => w.addEventListener('load', resolve, { once: true }));
  }

  const state = {
    seq: 1,
    epoch,
    hostSession,
    suppressions: [],
    viewportRevision,
    bounds: { ...initialBounds },
    workArea: { ...workArea },
    hostBounds: { ...workArea },
    hostKind,
    minimizedImplementation,
    zoomFactor,
    visible: true,
    hostDragActive: false,
    text: { ...text },
    hideAll: false,
    hiddenFlag: false,
  };

  const page = {
    w,
    state,
    errors: [],
    observers: [],
    syncBoundsCalls: [],
    legacyFitCalls: [],
    commands: [],
    gestures: [],
    openWindowCalls: [],
    setOpenTrueCalls: 0,
    windowBoundsCalls: [],
  };

  page.clock = installClock(w, { frameMs });
  page.shell = w.document.getElementById('react-chat-window-shell');
  page.overlay = w.document.getElementById('react-chat-window-overlay');
  page.bubble = () => w.document.querySelector('.neko-minimized-message-frame');

  const cssInitW = initialViewport ? initialViewport.width : Math.round(state.bounds.width / state.zoomFactor);
  const cssInitH = initialViewport ? initialViewport.height : Math.round(state.bounds.height / state.zoomFactor);
  w.innerWidth = cssInitW;
  w.innerHeight = cssInitH;
  page.visualViewport = createFakeVisualViewport(cssInitW, cssInitH);
  Object.defineProperty(w, 'visualViewport', { configurable: true, value: page.visualViewport });

  Object.defineProperty(w.document, 'hidden', {
    configurable: true,
    get: () => state.hiddenFlag,
  });

  const px = (value) => parseFloat(value) || 0;
  const sizeOf = (element) => {
    if (element.classList.contains('neko-minimized-message-frame')) {
      const available = px(element.style.getPropertyValue('--message-available-inline-size')) || Infinity;
      return [Math.min(state.text.width, available), px(element.style.height) || state.text.height + 26];
    }
    if (element.classList.contains('message-block-text')) return [state.text.width, state.text.height];
    if (element.classList.contains('is-minimized') || element.closest('#react-chat-window-drag-handle')) return [BALL, BALL];
    if (element.id === 'react-chat-window-shell') return [430, 58];
    return [0, 0];
  };
  Object.defineProperty(w.HTMLElement.prototype, 'offsetWidth', { configurable: true, get() { return sizeOf(this)[0]; } });
  Object.defineProperty(w.HTMLElement.prototype, 'offsetHeight', { configurable: true, get() { return sizeOf(this)[1]; } });
  w.Element.prototype.getBoundingClientRect = function getBoundingClientRect() {
    const [width, height] = this instanceof w.HTMLElement ? sizeOf(this) : [0, 0];
    const anchor = this.closest('#react-chat-window-shell') || this;
    const left = px(anchor.style && anchor.style.left);
    const top = px(anchor.style && anchor.style.top);
    return { x: left, y: top, left, top, width, height, right: left + width, bottom: top + height };
  };
  for (const [client, inner] of [['clientWidth', 'innerWidth'], ['clientHeight', 'innerHeight']]) {
    Object.defineProperty(w.document.documentElement, client, { configurable: true, get: () => w[inner] });
  }
  w.document.elementFromPoint = () => null;
  w.Range.prototype.getClientRects = () => [{ left: 0, right: state.text.width, top: 0, width: state.text.width }];

  w.appState = { lanlan_name: 'Lan', gameRouteStateRevision: 0 };
  w.fetch = () => Promise.resolve({ ok: true, json: () => Promise.resolve({ active: false }) });
  w.matchMedia = (query) => ({
    matches: query === '(prefers-reduced-motion: reduce)' ? reducedMotion : true,
    addEventListener() {},
    removeEventListener() {},
    addListener() {},
    removeListener() {},
  });
  if (!reducedMotion) {
    w.HTMLElement.prototype.animate = function animate(_keyframes, animOpts = {}) {
      const duration = Math.max(0, Number(animOpts && animOpts.duration) || 0);
      let settled = false;
      let resolveFinished;
      let rejectFinished;
      const finished = new Promise((resolve, reject) => {
        resolveFinished = resolve;
        rejectFinished = reject;
      });
      const timerId = w.setTimeout(() => {
        if (settled) return;
        settled = true;
        resolveFinished();
      }, duration);
      return {
        finished,
        cancel() {
          if (settled) return;
          settled = true;
          w.clearTimeout(timerId);
          rejectFinished(new Error('Animation cancelled'));
        },
      };
    };
  }
  w.ResizeObserver = class {
    constructor(callback) {
      this.callback = callback;
      this.targets = [];
      this.disconnected = false;
      page.observers.push(this);
    }
    observe(target) { this.targets.push(target); }
    unobserve(target) { this.targets = this.targets.filter((item) => item !== target); }
    disconnect() { this.disconnected = true; this.targets = []; }
  };

  const buildCurrentSnapshot = (reason = 'snapshot') => makeSnapshot({
    seq: state.seq,
    epoch: state.epoch,
    hostSession: state.hostSession,
    suppressions: state.suppressions.slice(),
    reason,
    visible: state.visible,
    bounds: { ...state.bounds },
    workArea: { ...state.workArea },
    hostBounds: { ...state.hostBounds },
    hostKind: state.hostKind,
    minimizedImplementation: state.minimizedImplementation,
    zoomFactor: state.zoomFactor,
    viewportRevision: state.viewportRevision,
    hostDragActive: state.hostDragActive,
  });

  const clampDipBounds = (next) => {
    const wa = state.workArea;
    const width = Math.max(1, Math.min(Math.round(next.width), wa.width));
    const height = Math.max(1, Math.min(Math.round(next.height), wa.height));
    const x = Math.max(wa.x, Math.min(Math.round(next.x), wa.x + wa.width - width));
    const y = Math.max(wa.y, Math.min(Math.round(next.y), wa.y + wa.height - height));
    return { x, y, width, height };
  };

  const applyViewShift = (before, after) => {
    const dx = before.x - after.x;
    const dy = before.y - after.y;
    if (dx || dy) {
      w.dispatchEvent(new w.CustomEvent('neko:same-window-chat-view-shift', { detail: { dx, dy } }));
    }
    return { dx, dy };
  };

  const sameWindowHost = !web && hostKind !== 'standalone';
  if (!web) {
    w.nekoChatWindow = {
      getBounds: () => {
        page.windowBoundsCalls.push('getBounds');
        return Promise.resolve({ ...state.bounds });
      },
      setBounds: (x, y, width, height) => {
        page.windowBoundsCalls.push(['setBounds', x, y, width, height]);
      },
      getWorkArea: () => Promise.resolve({ ...state.workArea }),
      hide: () => {},
      show: () => {},
      isIdleTargetAvailable: () => !state.hideAll,
    };
  }

  if (protocolV1) {
    let currentSnap = initialSnapshot ? buildCurrentSnapshot('init') : null;
    const emitSnapshot = (nextSnap) => {
      currentSnap = nextSnap;
      w.dispatchEvent(new w.CustomEvent('neko:chat-surface-state-snapshot', { detail: { ...currentSnap } }));
    };
    page.pushSnapshot = (overrides = {}) => {
      if (overrides.hostSession !== undefined && overrides.hostSession !== state.hostSession) {
        state.hostSession = overrides.hostSession;
        state.seq = overrides.seq !== undefined ? overrides.seq : 1;
      } else {
        state.seq = overrides.seq !== undefined ? overrides.seq : state.seq + 1;
      }
      if (overrides.epoch !== undefined) state.epoch = overrides.epoch;
      if (overrides.suppressions !== undefined) state.suppressions = overrides.suppressions.slice();
      if (overrides.visible !== undefined) state.visible = overrides.visible;
      if (overrides.hostDragActive !== undefined) state.hostDragActive = overrides.hostDragActive;
      if (overrides.bounds) state.bounds = { ...overrides.bounds };
      if (overrides.workArea) state.workArea = { ...overrides.workArea };
      if (overrides.zoomFactor !== undefined) state.zoomFactor = overrides.zoomFactor;
      if (overrides.viewportRevision !== undefined) state.viewportRevision = overrides.viewportRevision;
      if (overrides.hostKind !== undefined) state.hostKind = overrides.hostKind;
      if (overrides.minimizedImplementation !== undefined) state.minimizedImplementation = overrides.minimizedImplementation;
      const snap = makeSnapshot({ ...currentSnap, ...overrides, epoch: state.epoch, hostSession: state.hostSession, suppressions: state.suppressions.slice(), seq: state.seq });
      emitSnapshot(snap);
      return snap;
    };
    const chatSurface = {
      protocolVersion: 1,
      capabilities: {
        protocolVersion: 1,
        supportsSurfaceSnapshot,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: true,
      },
      getCapabilities: () => ({
        protocolVersion: 1,
        supportsSurfaceSnapshot,
        supportsWorkAreaClamp: true,
        supportsCrossWindowBus: true,
        supportsRelativeCrop: true,
        supportsHostDrag: true,
      }),
      getLatestSnapshot: () => (currentSnap ? { ...currentSnap } : null),
      dispatchCommand: (cmd) => {
        page.commands.push(cmd);
        if (typeof onDispatchCommand === 'function') {
          const override = onDispatchCommand({ cmd, state, currentSnap });
          if (override !== undefined) return override;
        }
        return Promise.resolve(
          currentSnap ? { accepted: true, snapshot: { ...currentSnap } } : { accepted: true },
        );
      },
      getGeometry: () => ({
        bounds: { ...state.bounds },
        workArea: { ...state.workArea },
        hostBounds: { ...state.hostBounds },
        hostKind: state.hostKind,
        displayId: 'primary',
        zoomFactor: state.zoomFactor,
        viewportRevision: state.viewportRevision,
        seq: state.seq,
      }),
      syncBounds: (input, meta) => {
        const reason = (input && input.reason) || (meta && meta.reason) || 'sync';
        const reqBounds = (input && input.bounds) || input;
        page.syncBoundsCalls.push({ reason, targetBounds: { ...reqBounds } });
        const before = { ...state.bounds };
        let after = before;
        let viewportChanged = false;
        if (!forceSyncBoundsNoChange) {
          after = clampDipBounds(reqBounds);
          viewportChanged = after.width !== before.width || after.height !== before.height;
          state.bounds = after;
          if (viewportChanged) {
            state.viewportRevision += 1;
          }
          state.seq += 1;
          currentSnap = buildCurrentSnapshot(reason);
        }
        if (typeof onSyncBounds === 'function') {
          const override = onSyncBounds({ reason, reqBounds, state, buildCurrentSnapshot });
          if (override && typeof override === 'object') {
            if (Object.prototype.hasOwnProperty.call(override, 'snapshot')) {
              currentSnap = override.snapshot;
            }
            if (override.useDefaultShift) {
              const { dx, dy } = applyViewShift(before, after);
              return {
                ...override,
                bounds: override.bounds || { ...after },
                dx,
                dy,
                viewportChanged: override.viewportChanged !== undefined ? override.viewportChanged : viewportChanged,
                viewportRevision: state.viewportRevision,
              };
            }
            return override;
          }
        }
        const { dx, dy } = applyViewShift(before, after);
        return {
          snapshot: { ...currentSnap },
          bounds: { ...after },
          dx,
          dy,
          viewportChanged,
          viewportRevision: state.viewportRevision,
        };
      },
    };
    w.nekoDesktopHost = { chatSurface };
    if (sameWindowHost) {
      w.__NEKO_SAME_WINDOW_CHAT__ = { enabled: true, initialMinimized: true };
      w.__nekoSameWindowChat = {
        enabled: true,
        getBounds: () => ({ ...state.bounds }),
        getWorkArea: () => ({ ...state.workArea }),
        getHostBounds: () => ({ ...state.hostBounds }),
        getGeometry: () => chatSurface.getGeometry(),
        setBounds: (next) => {
          state.bounds = clampDipBounds(next);
          return { ...state.bounds };
        },
        beginHostDrag: () => true,
        moveHostDrag: () => {},
        endHostDrag: () => {},
      };
    }
  } else if (!web) {
    // Quadrant-3 legacy desktop (no nekoDesktopChatSurface)
    if (sameWindowHost) {
      w.__NEKO_SAME_WINDOW_CHAT__ = { enabled: true, initialMinimized: true };
      w.__nekoSameWindowChat = {
        enabled: true,
        getBounds: () => ({ ...state.bounds }),
        getWorkArea: () => ({ ...state.workArea }),
        getHostBounds: () => ({ ...state.hostBounds }),
        fitMinimized({ reason, extraRects = [] }) {
          page.legacyFitCalls.push(reason);
          const rects = [{ left: px(page.shell.style.left), top: px(page.shell.style.top), width: BALL, height: BALL }, ...extraRects];
          const bubble = page.bubble();
          if (bubble && !bubble.hidden) rects.push(bubble.getBoundingClientRect());
          const left = Math.min(...rects.map((r) => r.left)) - VIEW_PAD;
          const top = Math.min(...rects.map((r) => r.top)) - VIEW_PAD;
          const right = Math.max(...rects.map((r) => r.left + r.width)) + VIEW_PAD;
          const bottom = Math.max(...rects.map((r) => r.top + r.height)) + VIEW_PAD;
          const before = { ...state.bounds };
          state.bounds = clampDipBounds({
            x: before.x + left,
            y: before.y + top,
            width: right - left,
            height: bottom - top,
          });
          applyViewShift(before, state.bounds);
          return { ...state.bounds };
        },
      };
    }
  }

  w.NekoChatWindow = { mount: () => {}, unmount: () => {} };
  for (const level of ['log', 'info', 'warn', 'debug']) w.console[level] = () => {};
  w.console.error = (...args) => page.errors.push(args.map(String).join(' '));
  w.addEventListener('error', (event) => {
    event.preventDefault();
    page.errors.push(String((event.error && event.error.stack) || event.message));
  });
  t.after(() => assert.deepEqual(page.errors, []));

  w.addEventListener('react-chat-window:minimized-message-preview-gesture', (event) => {
    page.gestures.push(event.detail);
  });

  if (!web) w.eval(foundationScript('game-route-sync'));
  const vmContext = dom.getInternalVMContext();
  page.parts = initChatHostInContext(vmContext);
  await flush();

  // Spy on createNekoMinimizedMessageView's setOpen(true) to count double-flash regressions.
  const origCreateView = w.createNekoMinimizedMessageView;
  w.createNekoMinimizedMessageView = function wrappedCreateView(cfg) {
    const viewInstance = origCreateView(cfg);
    const origSetOpen = viewInstance.setOpen.bind(viewInstance);
    viewInstance.setOpen = function wrappedSetOpen(next) {
      if (next === true) page.setOpenTrueCalls += 1;
      return origSetOpen(next);
    };
    return viewInstance;
  };

  // Spy on I.openWindow for C4 audit test while keeping real behavior.
  const origOpenWindow = page.parts.openWindow;
  page.parts.openWindow = function spyOpenWindow(opts) {
    page.openWindowCalls.push(opts);
    return origOpenWindow.call(this, opts);
  };

  // Put chat into open + minimized state cleanly.
  w.reactChatWindowHost.openWindow({ auto: true });
  await page.clock.advance(0);
  w.reactChatWindowHost.setChatSurfaceMode('minimized');
  await page.clock.advance(600);
  page.overlay.hidden = false;
  page.parts.minimized = true;
  if (web) {
    page.shell.style.left = '600px';
    page.shell.style.top = '600px';
  } else {
    page.shell.style.left = `${VIEW_PAD}px`;
    page.shell.style.top = `${VIEW_PAD}px`;
  }
  page.syncBoundsCalls.length = 0;
  page.legacyFitCalls.length = 0;
  page.commands.length = 0;
  page.gestures.length = 0;

  page.setMessage = (msg) => {
    page.parts.handleMinimizedChatMessageChange(msg);
  };
  page.hoverBall = async () => {
    const handle = w.document.getElementById('react-chat-window-drag-handle');
    const pointer = (type, init = {}) => Object.assign(
      new w.Event(type, { bubbles: type === 'pointermove' }),
      { pointerId: 1, pointerType: 'mouse', buttons: 0, ...init },
    );
    handle.dispatchEvent(pointer('pointermove', { movementX: 1 }));
    handle.dispatchEvent(pointer('pointerenter'));
    await flush();
  };
  page.isOpen = () => Boolean(page.bubble() && page.bubble().hasAttribute('data-preview-open'));
  page.bubbleSize = () => [page.bubble().offsetWidth, page.bubble().offsetHeight];
  page.setCssViewport = (width, height) => {
    w.innerWidth = width;
    w.innerHeight = height;
    page.visualViewport.width = width;
    page.visualViewport.height = height;
  };
  page.deliverViewportResizeObserver = async (cssW, cssH) => {
    const width = cssW !== undefined ? cssW : Math.round(state.bounds.width / state.zoomFactor);
    const height = cssH !== undefined ? cssH : Math.round(state.bounds.height / state.zoomFactor);
    page.setCssViewport(width, height);
    const rootObserver = page.observers.find(
      (obs) => !obs.disconnected && obs.targets.includes(w.document.documentElement),
    );
    assert.ok(rootObserver, 'expected active ResizeObserver on document.documentElement');
    rootObserver.callback();
    await flush();
  };
  page.deliverVisualViewportResize = async (cssW, cssH) => {
    const width = cssW !== undefined ? cssW : Math.round(state.bounds.width / state.zoomFactor);
    const height = cssH !== undefined ? cssH : Math.round(state.bounds.height / state.zoomFactor);
    page.setCssViewport(width, height);
    page.visualViewport.dispatchResize();
    await flush();
  };
  page.deliverWindowResize = async (cssW, cssH) => {
    const width = cssW !== undefined ? cssW : Math.round(state.bounds.width / state.zoomFactor);
    const height = cssH !== undefined ? cssH : Math.round(state.bounds.height / state.zoomFactor);
    page.setCssViewport(width, height);
    w.dispatchEvent(new w.Event('resize'));
    await flush();
  };

  return page;
}

// =========================================================================
// 1. 240Hz refresh rate: no premature open, event-driven settle, 150ms fallback
// =========================================================================

test('240Hz: ResizeObserver opens immediately and sends report-viewport-committed; no premature 6-frame/80ms open', async (t) => {
  const page = await createWeb5Harness(t, { frameMs: 4, text: { width: 200, height: 200 } });
  page.setMessage({ key: 'reply-240hz', text: 'hello 240hz' });
  await page.hoverBall();

  assert.equal(page.syncBoundsCalls.length, 1);
  assert.equal(page.syncBoundsCalls[0].reason, 'preview-room');
  assert.equal(page.isOpen(), false);

  // 6 frames at 240Hz (24ms) and old 80ms blind wait MUST NOT open prematurely.
  await page.clock.advance(24);
  assert.equal(page.isOpen(), false, 'must not open at 6 frames (24ms @ 240Hz)');
  await page.clock.advance(56);
  assert.equal(page.isOpen(), false, 'must not open at old 80ms blind wait');

  // ResizeObserver on document.documentElement catches up -> immediate single open + commit report.
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);
  assert.equal(page.setOpenTrueCalls, 1, 'zero double-flash: setOpen(true) called once');
  assert.deepEqual(page.bubbleSize(), [200, 226]);

  const commits = page.commands.filter((cmd) => cmd.kind === 'report-viewport-committed');
  assert.equal(commits.length, 1);
  assert.equal(commits[0].viewportRevision, 2);
  assert.equal(commits[0].actualCssWidth, page.visualViewport.width);
  assert.equal(commits[0].actualCssHeight, page.visualViewport.height);

  // Subsequent resize events and benign STATE_SNAPSHOT updates must NOT trigger re-layouts.
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'exactly preview-room + preview-open with zero snapshot-reconcile ping-pong',
  );
  page.pushSnapshot({ reason: 'host-bounds-refresh' });
  await page.deliverWindowResize();
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'zero redundant re-layouts after commit or benign snapshot reconcile',
  );
});

test('240Hz: visualViewport.resize opens immediately without window.resize', async (t) => {
  const page = await createWeb5Harness(t, { frameMs: 4, text: { width: 200, height: 120 } });
  page.setMessage({ key: 'reply-vv', text: 'vv resize' });
  await page.hoverBall();
  assert.equal(page.isOpen(), false);

  await page.deliverVisualViewportResize();
  assert.equal(page.isOpen(), true);
  assert.equal(page.setOpenTrueCalls, 1);
  assert.deepEqual(page.bubbleSize(), [200, 146]);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 1);
});

test('240Hz: 150ms safety fallback lays out once from authoritative DIP bounds without squishing or double-flash', async (t) => {
  const page = await createWeb5Harness(t, { frameMs: 4, text: { width: 200, height: 200 } });
  page.setMessage({ key: 'reply-fallback', text: 'fallback test' });
  await page.hoverBall();

  // Viewport stays stuck at stale 92x92; before 150ms it stays closed.
  await page.clock.advance(140);
  assert.equal(page.isOpen(), false);

  // At 150ms fallback: lays out from authoritative DIP bounds+workArea directly -> full 200x226, zero squish.
  await page.clock.advance(10);
  assert.equal(page.isOpen(), true);
  assert.equal(page.setOpenTrueCalls, 1);
  assert.deepEqual(page.bubbleSize(), [200, 226], 'full size from authoritative DIP bounds even with stale 92x92 viewport');
  assert.equal(
    page.commands.filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'do not report viewport committed when visualViewport did not match at fallback',
  );

  // Late viewport arrival triggers zero re-layout or second open.
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
  );
  await page.deliverWindowResize(page.state.bounds.width, page.state.bounds.height);
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
  );
  assert.equal(page.setOpenTrueCalls, 1);
});

// =========================================================================
// 2. 1366x768 @ 150% DPI (zoomFactor: 1.5) DIP <-> CSS coordinate conversion
// =========================================================================

test('1366x768 @ 150% DPI (zoomFactor 1.5): DIP/CSS scaling across syncBounds, isViewportMatched, placePreview, and view-shift', async (t) => {
  // 1366x720 physical workArea @ 150% DPI -> 911x480 DIP; 92x92 CSS ball view -> 138x138 DIP.
  const page = await createWeb5Harness(t, {
    zoomFactor: 1.5,
    workArea: { x: 0, y: 0, width: 911, height: 480 },
    initialBounds: { x: 500, y: 340, width: 138, height: 138 },
    initialViewport: { width: 92, height: 92 },
    text: { width: 200, height: 100 },
  });

  // Verify same-window-host.js divides DIP view-shift by zoomFactor (1.5):
  // DIP shift (-150, -90) -> CSS shift (-100, -60).
  const leftBefore = parseFloat(page.shell.style.left);
  const topBefore = parseFloat(page.shell.style.top);
  page.w.dispatchEvent(new page.w.CustomEvent('neko:same-window-chat-view-shift', {
    detail: { dx: -150, dy: -90 },
  }));
  assert.equal(parseFloat(page.shell.style.left), leftBefore - 100, 'same-window-host dx divided by zoomFactor 1.5');
  assert.equal(parseFloat(page.shell.style.top), topBefore - 60, 'same-window-host dy divided by zoomFactor 1.5');

  // Restore ball position inside view and open preview.
  page.shell.style.left = `${VIEW_PAD}px`;
  page.shell.style.top = `${VIEW_PAD}px`;
  page.setMessage({ key: 'reply-dpi', text: '150% DPI message' });
  await page.hoverBall();

  assert.equal(page.syncBoundsCalls.length, 1);
  const roomBounds = page.state.bounds;
  const expectedCssW = Math.round(roomBounds.width / 1.5);
  const expectedCssH = Math.round(roomBounds.height / 1.5);
  assert.ok(roomBounds.width > expectedCssW * 1.4, 'syncBounds target is in DIP (scaled by zoomFactor 1.5)');

  // Passing raw DIP dimensions as CSS viewport MUST NOT satisfy isViewportMatched!
  await page.deliverWindowResize(roomBounds.width, roomBounds.height);
  assert.equal(page.isOpen(), false, 'DIP size must not match CSS viewport at zoomFactor 1.5');

  // Passing true CSS dimensions (DIP / 1.5) satisfies isViewportMatched immediately!
  await page.deliverViewportResizeObserver(expectedCssW, expectedCssH);
  assert.equal(page.isOpen(), true);
  assert.deepEqual(page.bubbleSize(), [200, 126]);

  // Verify --message-available-inline-size uses CSS width (roomBounds.width / 1.5 - 16), NOT raw DIP width.
  const availInline = parseFloat(page.bubble().style.getPropertyValue('--message-available-inline-size'));
  assert.ok(
    Math.abs(availInline - (roomBounds.width / 1.5 - 16)) <= 2,
    `expected CSS inline size ~${roomBounds.width / 1.5 - 16}, got ${availInline}`,
  );
  const commit = page.commands.find((c) => c.kind === 'report-viewport-committed');
  assert.ok(commit);
  assert.equal(commit.actualCssWidth, expectedCssW);
  assert.equal(commit.actualCssHeight, expectedCssH);
});

// =========================================================================
// 3. Narrow-viewport rapid new messages (A5.1 gate + coalescing + zero squish)
// =========================================================================

test('narrow stale viewport with rapid incoming replies blocks fast-path, coalesces into one wait, and opens once unsquished', async (t) => {
  // Desktop view is already expanded (400x430) so syncBounds returns viewportChanged: false,
  // while renderer visualViewport is still narrow 88x88.
  const page = await createWeb5Harness(t, {
    initialBounds: { x: 700, y: 260, width: 400, height: 430 },
    initialViewport: { width: 88, height: 88 },
    viewportRevision: 3,
    forceSyncBoundsNoChange: true,
    text: { width: 200, height: 60 },
  });

  page.setMessage({ key: 'rapid-1', text: 'first' });
  await page.hoverBall();

  // A5.1 strict fast-path MUST reject because visualViewport (88x88) != target (400x430).
  assert.equal(page.isOpen(), false, 'narrow stale viewport must never fast-path');
  assert.equal(page.setOpenTrueCalls, 0);

  // Rapid incoming replies while waiting coalesce on the same pendingViewportWait.
  page.state.text = { width: 200, height: 120 };
  page.setMessage({ key: 'rapid-2', text: 'second longer message' });
  page.state.text = { width: 200, height: 190 };
  page.setMessage({ key: 'rapid-3', text: 'third tallest message' });
  assert.equal(page.isOpen(), false, 'still waiting while replies coalesce');
  assert.equal(page.setOpenTrueCalls, 0);

  // Once viewport catches up to 400x430, opens ONCE with latest unsquished content.
  await page.deliverViewportResizeObserver(400, 430);
  assert.equal(page.isOpen(), true);
  assert.equal(page.setOpenTrueCalls, 1, 'coalesced replies trigger single open');
  assert.deepEqual(page.bubbleSize(), [200, 216]);
});

// =========================================================================
// 4. A5.1 strict fast-path gate + B7.2 sync re-check
// =========================================================================

test('A5.1 + B7.2: first open at uncommitted revision settles via B7.2 sync re-check and reports commit; second open hits A5.1 fast-path', async (t) => {
  const page = await createWeb5Harness(t, {
    initialBounds: { x: 700, y: 260, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 5,
    forceSyncBoundsNoChange: true,
    text: { width: 200, height: 100 },
  });

  page.setMessage({ key: 'b72-1', text: 'already matched viewport' });
  await page.hoverBall();

  // First open: viewportRevision 5 !== lastCommittedViewportRevision (-1) -> A5.1 rejects,
  // B7.2 sync re-check (!viewportChanged && isViewportMatched) settles synchronously & commits rev 5!
  assert.equal(page.isOpen(), true);
  assert.equal(page.clock.activeTimeouts().some((entry) => entry.delay === 150), false, 'no 150ms timer left active');
  const firstCommits = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(firstCommits.length, 1);
  assert.equal(firstCommits[0].viewportRevision, 5);

  // Close and reopen at the SAME committed revision 5 -> hits A5.1 fast-path directly (no duplicate commit).
  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(500);
  assert.equal(page.isOpen(), false);
  page.commands.length = 0;

  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(
    page.commands.filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'second open at committed revision 5 uses A5.1 fast-path directly without redundant commit',
  );

  // Close again, shrink visualViewport to mismatched 88x88 while revision stays 5 and viewportChanged stays false.
  // A5.1 MUST still reject fast-path when isViewportMatched() is false!
  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(500);
  assert.equal(page.isOpen(), false);
  page.setCssViewport(88, 88);
  await page.hoverBall();
  assert.equal(page.isOpen(), false, 'A5.1 must reject fast-path on mismatched visualViewport even at committed revision');
  await page.deliverViewportResizeObserver(400, 430);
  assert.equal(page.isOpen(), true);
});

test('B7.2 does NOT short-circuit when viewportChanged is true even if stale visualViewport happens to match target bounds', async (t) => {
  // Start with narrow bounds (92x92) while stale visualViewport ALREADY equals the expanded room size!
  const page = await createWeb5Harness(t, {
    initialBounds: { x: 800, y: 700, width: 92, height: 92 },
    initialViewport: { width: 92, height: 92 },
    viewportRevision: 1,
    text: { width: 200, height: 100 },
  });
  page.setMessage({ key: 'race-1', text: 'initial' });
  await page.hoverBall();
  const roomW = page.state.bounds.width;
  const roomH = page.state.bounds.height;
  // Close via Escape while leaving visualViewport stale at roomW x roomH (simulating tighten not yet delivered).
  page.setCssViewport(roomW, roomH);
  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(500);
  // Desktop shrunk view back to 92x92, but visualViewport is STILL stale at roomW x roomH!
  page.state.bounds = { x: 800, y: 700, width: 92, height: 92 };
  page.setCssViewport(roomW, roomH);

  // Reopen: syncBounds expands 92x92 -> roomW x roomH (viewportChanged === true).
  // B7.2 MUST NOT short-circuit on the stale matching visualViewport, AND the initial
  // ResizeObserver observation with unchanged dimensions must not prematurely settle it!
  await page.hoverBall();
  assert.equal(page.isOpen(), false, 'viewportChanged === true must wait for fresh resize event');
  await page.deliverViewportResizeObserver(roomW, roomH);
  assert.equal(page.isOpen(), false, 'initial ResizeObserver callback with unchanged size must not settle viewportChanged wait');
  await page.deliverWindowResize(roomW, roomH);
  assert.equal(page.isOpen(), true);
});

// =========================================================================
// 5. All 6 MinimizedImplementation variants + all non-standalone hostKinds + Pure Web
// =========================================================================

test('all 5 standalone MinimizedImplementation variants use IPC gesture path and never enter same-window wait', async (t) => {
  for (const impl of STANDALONE_MINIMIZED_IMPLEMENTATIONS) {
    const page = await createWeb5Harness(t, {
      hostKind: 'standalone',
      minimizedImplementation: impl,
      text: { width: 200, height: 80 },
    });
    assert.equal(page.parts.isSameWindowChatHost(), false, `${impl} must not be same-window`);
    assert.equal(page.parts.usesPageMinimizedBall(), false, `${impl} uses desktop-side ball/preview`);

    page.setMessage({ key: `standalone-${impl}`, text: `hello ${impl}` });
    await page.hoverBall();

    assert.equal(page.gestures.length, 1, `${impl} must emit minimized-message-preview-gesture`);
    assert.equal(page.gestures[0].gesture, 'hover');
    assert.equal(page.syncBoundsCalls.length, 0, `${impl} must never call syncBounds`);
    assert.equal(page.bubble(), null, `${impl} must not mount in-page preview frame`);
    assert.equal(
      page.clock.activeTimeouts().some((entry) => entry.delay === 150),
      false,
      `${impl} must never schedule same-window viewport fallback`,
    );
  }
});

test('all non-standalone hostKind values (pet, screen, game) are treated as same-window without hardcoding pet', async (t) => {
  for (const kind of ['pet', 'screen', 'game']) {
    const page = await createWeb5Harness(t, {
      hostKind: kind,
      minimizedImplementation: 'same-window-page-ball',
      text: { width: 200, height: 80 },
    });
    assert.equal(page.parts.isSameWindowChatHost(), true, `hostKind=${kind} must be same-window`);
    assert.equal(page.parts.usesPageMinimizedBall(), true, `hostKind=${kind} uses page ball`);

    page.setMessage({ key: `sw-${kind}`, text: `hello ${kind}` });
    await page.hoverBall();
    assert.equal(page.syncBoundsCalls.length, 1, `hostKind=${kind} reserves room via syncBounds`);
    await page.deliverViewportResizeObserver();
    assert.equal(page.isOpen(), true, `hostKind=${kind} opens in-page preview`);
  }
});

for (const web of [true, false]) {
  test(`minimized ball stays at the screen edge after a missed mouseup (${web ? 'web' : 'same-window'})`, async (t) => {
    const page = await createWeb5Harness(t, { web, initialViewport: web ? { width: 1920, height: 1040 } : null });
    const { w, shell, parts } = page;
    const handle = w.document.getElementById('react-chat-window-drag-handle');
    const rect = handle.getBoundingClientRect();
    const clientY = rect.top + rect.height / 2;
    const viewX = () => web ? 0 : page.state.bounds.x;
    const left = () => web ? shell.getBoundingClientRect().left : viewX();
    const phases = [];
    w.addEventListener('neko:chat-yarn-user-drag', e => phases.push(e.detail.phase));
    const mouse = (type, screenX, buttons) => {
      handle.dispatchEvent(new w.MouseEvent(type, {
        bubbles: true, buttons, screenX, clientX: screenX - viewX(),
        clientY, screenY: clientY + (web ? 0 : page.state.bounds.y),
      }));
    };

    mouse('mousedown', viewX() + rect.left + rect.width / 2, 1);
    mouse('mousemove', 0, 1);
    assert.equal(left(), 0);
    // 在屏幕外松手，页面没收到 mouseup。回到球上的第一帧就不能再挪动它。
    mouse('mousemove', 54, 0);
    assert.equal(left(), 0);
    assert.equal(shell.classList.contains('is-dragging'), false);
    assert.equal(w.document.body.classList.contains('react-chat-window-dragging'), false);
    assert.equal(parts.minimized, true);
    assert.deepEqual(phases, ['start', 'move', 'cancel']);

    mouse('mousedown', 30, 1);
    mouse('mousemove', 80, 1);
    mouse('mouseup', 80, 0);
    assert.equal(left(), 50);
    assert.deepEqual(phases.slice(3), ['start', 'move', 'end']);
  });
}

test('a hover before the desktop release does not cancel a cross-screen ball drag', async (t) => {
  const page = await createWeb5Harness(t);
  const { w, parts } = page;
  const handle = w.document.getElementById('react-chat-window-drag-handle');
  const phases = [];
  w.addEventListener('neko:chat-yarn-user-drag', e => phases.push(e.detail.phase));
  page.setMessage({ key: 'cross-screen', text: 'hello' });
  w.document.elementFromPoint = (x, y) => x === 40 && y === 35 ? handle : null;
  const mouse = (type, clientX, buttons) => {
    handle.dispatchEvent(new w.MouseEvent(type, {
      bubbles: true, buttons, clientX, clientY: 30, screenX: page.state.bounds.x + clientX, screenY: page.state.bounds.y + 30,
    }));
  };

  mouse('mousedown', 30, 1);
  mouse('mousemove', -page.state.bounds.x - 1, 1);
  assert.equal(parts.dragState.hostDrag, true);
  // 换屏后页面先收到悬停，真正的松手坐标稍后才由桌面端送达。
  mouse('mousemove', 30, 0);
  assert.equal(parts.dragState?.hostDrag, true);
  w.dispatchEvent(new w.CustomEvent('neko:same-window-chat-host-drag-release', {
    detail: { clientX: 40, clientY: 35 },
  }));
  assert.equal(parts.dragState, null);
  assert.deepEqual(phases.filter(phase => phase === 'cancel' || phase === 'end'), ['end']);
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);
});

test('Pure Web opens preview synchronously without syncBounds or viewport wait timers', async (t) => {
  const page = await createWeb5Harness(t, { web: true, text: { width: 200, height: 80 } });
  assert.equal(page.parts.isSameWindowChatHost(), false);
  assert.equal(page.parts.usesPageMinimizedBall(), true);

  page.setMessage({ key: 'web-1', text: 'pure web message' });
  await page.hoverBall();

  assert.equal(page.isOpen(), true, 'Pure Web opens synchronously');
  assert.equal(page.syncBoundsCalls.length, 0);
  assert.equal(page.clock.activeTimeouts().some((entry) => entry.delay === 150 || entry.delay === 500), false);
});

// =========================================================================
// 6. Zero 500ms polling in protocol v1 + Quadrant-3 shim isolation
// =========================================================================

test('protocol v1 creates ZERO 500ms polling timers and closes preview synchronously on STATE_SNAPSHOT visible=false and visibilitychange', async (t) => {
  const page = await createWeb5Harness(t, { text: { width: 200, height: 80 } });
  const historyBefore = page.clock.timerHistory.length;
  const intervalsBefore = page.clock.intervals.length;
  page.setMessage({ key: 'no-poll-1', text: 'snapshot driven' });
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);

  // Zero 500ms setTimeout or setInterval polling timers EVER created (even if later cancelled) by preview!
  const created500Timeouts = page.clock.timerHistory
    .slice(historyBefore)
    .filter((entry) => entry.kind === 'timeout' && entry.delay === 500);
  const created500Intervals = page.clock.intervals
    .slice(intervalsBefore)
    .filter((entry) => entry.delay === 500);
  assert.equal(created500Timeouts.length, 0, 'protocol v1 must never create 500ms setTimeout polling timers');
  assert.equal(created500Intervals.length, 0, 'protocol v1 must never create 500ms setInterval polling timers');

  // STATE_SNAPSHOT visible: false closes preview synchronously.
  page.pushSnapshot({ visible: false });
  assert.equal(page.isOpen(), false, 'STATE_SNAPSHOT visible:false closes preview synchronously');

  // Reopen and verify document visibilitychange (document.hidden = true) also closes preview synchronously.
  page.pushSnapshot({ visible: true });
  await page.clock.advance(500);
  page.setCssViewport(page.state.bounds.width, page.state.bounds.height);
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);

  page.state.hiddenFlag = true;
  page.w.document.dispatchEvent(new page.w.Event('visibilitychange'));
  assert.equal(page.isOpen(), false, 'visibilitychange hidden closes preview synchronously');
});

test('Quadrant-3 legacy desktop uses isolated legacy-desktop-shim watchSameWindowPreviewHidden and cleans up timer on close/destroy', async (t) => {
  const page = await createWeb5Harness(t, { protocolV1: false, text: { width: 200, height: 80 } });
  page.setMessage({ key: 'q3-1', text: 'quadrant 3 legacy' });
  await page.hoverBall();
  await page.deliverWindowResize();
  assert.equal(page.isOpen(), true);

  // Legacy mode schedules isolated 500ms watcher via legacy-desktop-shim.js.
  assert.equal(
    page.clock.activeTimeouts().some((entry) => entry.delay === 500),
    true,
    'Quadrant-3 legacy desktop runs isolated 500ms watcher',
  );

  // Desktop hiding chat closes preview on next tick.
  page.state.hideAll = true;
  await page.clock.advance(500);
  assert.equal(page.isOpen(), false);
  assert.equal(
    page.clock.activeTimeouts().some((entry) => entry.delay === 500),
    false,
    '500ms watcher stopped after preview closes',
  );

  // Reopen then destroy shim -> watcher cancelled cleanly.
  page.state.hideAll = false;
  await page.clock.advance(500);
  await page.hoverBall();
  await page.deliverWindowResize();
  assert.equal(page.isOpen(), true);
  assert.equal(page.clock.activeTimeouts().some((entry) => entry.delay === 500), true);
  page.parts.legacyDesktopShim.destroy();
  assert.equal(page.clock.activeTimeouts().some((entry) => entry.delay === 500), false);
});

// =========================================================================
// 7. Audit #4902 item C4: focus_chat passes explicit { source: 'user' }
// =========================================================================

test('C4: clicking focus_chat action on minimized preview calls openWindow({ source: "user" })', async (t) => {
  const page = await createWeb5Harness(t, { text: { width: 200, height: 80 } });
  page.parts.syncAgentTaskBadge([
    {
      id: 'c_c4',
      type: 'task_agent',
      status: 'waiting_user',
      question: { id: 'q_c4', kind: 'confirmation', question: 'Allow edit?' },
      familiar: { title: 'Helper' },
    },
  ]);
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);

  const replyBtn = page.bubble().querySelector('[data-preview-action="focus_chat"]');
  assert.ok(replyBtn, 'expected focus_chat button in preview');
  page.openWindowCalls.length = 0;
  replyBtn.click();

  assert.equal(page.openWindowCalls.length, 1);
  assert.ok(page.openWindowCalls[0] && typeof page.openWindowCalls[0] === 'object', 'expected explicit options object');
  assert.deepEqual(JSON.parse(JSON.stringify(page.openWindowCalls[0])), { source: 'user' });
});

// =========================================================================
// 8. V3-9 guardrails: hostDragActive closes/blocks preview & guards drag/dock
// =========================================================================

test('V3-9: STATE_SNAPSHOT hostDragActive=true synchronously closes open preview and blocks reopening until false', async (t) => {
  const page = await createWeb5Harness(t, { text: { width: 200, height: 80 } });
  page.setMessage({ key: 'v39-1', text: 'host drag guard' });
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);

  // Authoritative hostDragActive: true closes preview immediately.
  page.pushSnapshot({ hostDragActive: true });
  assert.equal(page.isOpen(), false, 'hostDragActive=true closes preview');
  assert.equal(page.parts.isHostDragActive(), true);

  // Hovering while hostDragActive=true must not reopen preview.
  await page.clock.advance(500);
  page.syncBoundsCalls.length = 0;
  await page.hoverBall();
  assert.equal(page.isOpen(), false, 'hover blocked while hostDragActive=true');
  assert.equal(page.syncBoundsCalls.length, 0);

  // Once hostDragActive clears back to false, preview works again.
  page.pushSnapshot({ hostDragActive: false });
  assert.equal(page.parts.isHostDragActive(), false);
  page.setCssViewport(page.state.bounds.width, page.state.bounds.height);
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);
});

// =========================================================================
// 9. Static guards: Appendix #8, V3-6, WEB-PR-5 symbol removal, C4
// =========================================================================

function stripJsComments(source) {
  return source
    .replace(/\/\*[\s\S]*?\*\//g, '')
    .replace(/(^|[^:\\])\/\/[^\n]*/g, '$1');
}

function stripNamedFunctionBlock(source, fnName) {
  const sig = `function ${fnName}(`;
  const start = source.indexOf(sig);
  assert.ok(start >= 0, `expected ${sig} in source`);
  const openBrace = source.indexOf('{', start);
  assert.ok(openBrace > start, `expected opening brace for ${fnName}`);
  let depth = 0;
  let end = -1;
  for (let i = openBrace; i < source.length; i += 1) {
    const ch = source[i];
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        end = i + 1;
        break;
      }
    }
  }
  assert.ok(end > openBrace, `unbalanced braces in ${fnName}`);
  return source.slice(0, start) + source.slice(end);
}

test('static guard (Appendix #8): zero window/targetWindow screenX/screenY/screenLeft/screenTop/outerWidth/outerHeight reads outside legacy-desktop-shim.js readLegacyStandaloneWindowBounds', () => {
  const propPattern = /\b(?:window|targetWindow|self|globalThis)\.(screenX|screenY|screenLeft|screenTop|outerWidth|outerHeight)\b/g;
  const files = domainSourcePaths(PARTS_DIR, { repoRoot: ROOT })
    .map((absPath) => path.relative(ROOT, absPath).split(path.sep).join('/'));
  files.push('templates/chat.html');

  const violations = [];
  for (const relPath of files) {
    const raw = read(relPath);
    const cleaned = stripJsComments(raw);
    if (relPath === 'frontend/app-shell/src/chat-host/legacy-desktop-shim.ts') {
      // Remove ONLY the brace-balanced `readLegacyStandaloneWindowBounds` helper body;
      // the rest of createLegacyDesktopShim (including watchers) must still be scanned.
      const outsideHelper = stripNamedFunctionBlock(cleaned, 'readLegacyStandaloneWindowBounds');
      assert.ok(
        outsideHelper.includes('function watchSameWindowPreviewHidden'),
        'brace-balanced strip must preserve watchSameWindowPreviewHidden for scanning',
      );
      assert.ok(
        outsideHelper.includes('function getFallbackWindowOrigin'),
        'brace-balanced strip must preserve getFallbackWindowOrigin for scanning',
      );
      const matches = [...outsideHelper.matchAll(propPattern)].map((m) => m[0]);
      if (matches.length) violations.push(`${relPath} (outside readLegacyStandaloneWindowBounds): ${matches.join(', ')}`);
      continue;
    }
    const matches = [...cleaned.matchAll(propPattern)].map((m) => m[0]);
    if (matches.length) violations.push(`${relPath}: ${matches.join(', ')}`);
  }
  assert.deepEqual(violations, [], `forbidden window geometry reads found:\n${violations.join('\n')}`);
});

test('static guard (V3-6 + WEB-PR-5 + C4): zero hostKind==="pet", zero legacy preview polling/wait symbols, explicit openWindow({ source: "user" })', () => {
  const files = domainSourcePaths(PARTS_DIR, { repoRoot: ROOT })
    .map((absPath) => path.relative(ROOT, absPath).split(path.sep).join('/'));

  const petHardcodes = [];
  for (const relPath of files) {
    const cleaned = stripJsComments(read(relPath));
    if (/hostKind\s*===?\s*['"]pet['"]|['"]pet['"]\s*===?\s*hostKind/.test(cleaned)) {
      petHardcodes.push(relPath);
    }
  }
  assert.deepEqual(petHardcodes, [], `forbidden hostKind === "pet" hardcode in: ${petHardcodes.join(', ')}`);

  const previewSource = stripJsComments(read('frontend/app-shell/src/chat-host/minimized-message-preview.ts'));
  for (const banned of [
    'watchSameWindowHidden',
    'SAME_WINDOW_HIDDEN_CHECK_MS',
    'SAME_WINDOW_VIEWPORT_WAIT_FRAMES',
    'SAME_WINDOW_VIEWPORT_WAIT_MS',
    'sameWindowViewportWait',
    'placedTooEarly',
  ]) {
    assert.equal(previewSource.includes(banned), false, `minimized-message-preview.js must not contain ${banned}`);
  }
  assert.match(previewSource, /openWindow\(\{\s*source:\s*['"]user['"]\s*\}\)/, 'C4: focus_chat must call openWindow({ source: "user" })');
});

// =========================================================================
// 10. Adversarial edge-case regression guards (verifier #710 findings 1-4)
// =========================================================================

test('Finding 1: syncBounds reply with hostDragActive=true or visible=false aborts showPreview without opening, marking read, or violating V3-9', async (t) => {
  // 1a: hostDragActive=true returned synchronously in syncBounds reply on fast-path-eligible view.
  let dragTriggered = false;
  const dragPage = await createWeb5Harness(t, {
    initialBounds: { x: 700, y: 260, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 2,
    forceSyncBoundsNoChange: true,
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && !dragTriggered) {
        dragTriggered = true;
        state.seq += 1;
        state.hostDragActive = true;
        return {
          snapshot: buildCurrentSnapshot('host-drag-start'),
          bounds: { ...state.bounds },
          dx: 0,
          dy: 0,
          viewportChanged: false,
          viewportRevision: state.viewportRevision,
        };
      }
      return null;
    },
  });
  dragPage.setMessage({ key: 'sync-drag-reply', text: 'must stay unread' });
  await dragPage.hoverBall();

  assert.equal(dragPage.isOpen(), false, 'must not open when syncBounds reply carried hostDragActive=true');
  assert.equal(dragPage.setOpenTrueCalls, 0);
  assert.equal(dragPage.shell.hasAttribute('data-minimized-message-unread'), true, 'message must stay unread');
  assert.deepEqual(
    dragPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'V3-9: must not emit preview-open or preview-closed syncBounds after hostDragActive=true',
  );

  // 1b: visible=false returned synchronously in syncBounds reply after expanding view -> aborts & shrinks back.
  let hiddenTriggered = false;
  const hiddenPage = await createWeb5Harness(t, {
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && !hiddenTriggered) {
        hiddenTriggered = true;
        state.seq += 1;
        state.visible = false;
        return {
          snapshot: buildCurrentSnapshot('hide-all'),
          bounds: { ...state.bounds },
          dx: 0,
          dy: 0,
          viewportChanged: true,
          viewportRevision: state.viewportRevision,
        };
      }
      return null;
    },
  });
  hiddenPage.setMessage({ key: 'sync-hidden-reply', text: 'must stay unread too' });
  await hiddenPage.hoverBall();

  assert.equal(hiddenPage.isOpen(), false);
  assert.equal(hiddenPage.setOpenTrueCalls, 0);
  assert.equal(hiddenPage.shell.hasAttribute('data-minimized-message-unread'), true);
  assert.deepEqual(
    hiddenPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed'],
    'non-drag hide after expanding room must shrink view back cleanly',
  );

  // 1c: cat1PlayHidden becomes true while waiting for viewport -> settle aborts, stays unread, shrinks view.
  const cat1Page = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  cat1Page.setMessage({ key: 'wait-cat1', text: 'cat1 hidden mid-wait' });
  await cat1Page.hoverBall();
  assert.equal(cat1Page.isOpen(), false);
  cat1Page.shell.dataset.nekoCat1PlayHidden = 'true';
  await cat1Page.deliverViewportResizeObserver();
  assert.equal(cat1Page.isOpen(), false, 'settlePendingViewportWait must honor canPreview()');
  assert.equal(cat1Page.shell.hasAttribute('data-minimized-message-unread'), true);
  assert.deepEqual(cat1Page.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);
});

test('Finding 2: 150ms fallback syncs latest viewportRevision; re-entering showPreview while waiting avoids duplicate preview-room and resets fallback timer on revision update', async (t) => {
  // 2a: fallback updates targetRevision from latestGeo before report-viewport-committed.
  const page = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  page.setMessage({ key: 'rev-fallback', text: 'revision sync on fallback' });
  await page.hoverBall();
  assert.equal(page.syncBoundsCalls.length, 1);

  // Re-entering showPreview while waiting MUST NOT fire a second preview-room syncBounds.
  await page.hoverBall();
  assert.deepEqual(page.syncBoundsCalls.map((c) => c.reason), ['preview-room']);

  // Advance to 130ms, push a newer snapshot advancing viewportRevision to 7,
  // and update visualViewport quietly without firing resize/ResizeObserver.
  await page.clock.advance(130);
  assert.equal(page.isOpen(), false);
  page.pushSnapshot({ viewportRevision: 7 });
  // Coalesce a message update while waiting -> updates targetRevision to 7 and resets 150ms fallback timer!
  page.setMessage({ key: 'rev-fallback-2', text: 'updated while waiting' });
  // 20ms later (t=150ms from original hover, only 20ms since reset): MUST still be waiting!
  await page.clock.advance(20);
  assert.equal(page.isOpen(), false, 'coalesced revision update must reset 150ms fallback timer');

  // Quietly match CSS viewport without emitting resize events; at t=280ms (150ms after reset), fallback fires!
  page.setCssViewport(page.state.bounds.width, page.state.bounds.height);
  await page.clock.advance(130);
  assert.equal(page.isOpen(), true);
  const commits = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(commits.length, 1);
  assert.equal(commits[0].viewportRevision, 7, 'fallback must report latest viewportRevision=7');
});

test('Finding 3: stale/out-of-order raw DOM STATE_SNAPSHOT event does not close open preview when protocol v1 rejects it', async (t) => {
  const page = await createWeb5Harness(t, { text: { width: 200, height: 80 } });
  page.setMessage({ key: 'stale-seq', text: 'monotonic snapshot guard' });
  await page.hoverBall();
  await page.deliverViewportResizeObserver();
  assert.equal(page.isOpen(), true);

  // Dispatch a stale DOM snapshot with seq=0 (< current seq) carrying visible:false + hostDragActive:true.
  page.w.dispatchEvent(new page.w.CustomEvent('neko:chat-surface-state-snapshot', {
    detail: makeSnapshot({ seq: 0, visible: false, hostDragActive: true }),
  }));
  assert.equal(page.isOpen(), true, 'protocol-rejected stale DOM snapshot must not close preview');
});

test('Finding 4: cross-display zoomFactor change triggers viewport wait, zoom clamping [0.25, 5] is uniform, and async idle-dock re-checks hostDragActive after await', async (t) => {
  // 4a: same DIP bounds width/height, but zoomFactor changes 1 -> 1.5 in syncBounds reply -> viewportChanged=true!
  let zoomed = false;
  const zoomPage = await createWeb5Harness(t, {
    initialBounds: { x: 400, y: 300, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 1,
    forceSyncBoundsNoChange: true,
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && !zoomed) {
        zoomed = true;
        state.seq += 1;
        state.zoomFactor = 1.5;
        return {
          snapshot: buildCurrentSnapshot('dpi-change'),
          bounds: { ...state.bounds },
          dx: 0,
          dy: 0,
          viewportChanged: false, // Even if host omits viewportChanged, zoomFactor delta forces wait!
          viewportRevision: state.viewportRevision,
        };
      }
      return null;
    },
  });
  zoomPage.setMessage({ key: 'dpi-shift', text: 'cross-display DPI shift' });
  await zoomPage.hoverBall();
  assert.equal(zoomPage.isOpen(), false, 'zoomFactor change 1 -> 1.5 must reject sync fast-path');
  await zoomPage.deliverViewportResizeObserver(Math.round(400 / 1.5), Math.round(430 / 1.5));
  assert.equal(zoomPage.isOpen(), true);

  // 4b: zoomFactor clamping [0.25, 5] matches across getSurfaceGeometry and same-window-host.js.
  zoomPage.pushSnapshot({ zoomFactor: 20 });
  assert.equal(zoomPage.parts.getSurfaceGeometry().zoomFactor, 5, 'zoomFactor clamped to max 5');
  zoomPage.shell.style.left = '100px';
  zoomPage.shell.style.top = '100px';
  zoomPage.w.dispatchEvent(new zoomPage.w.CustomEvent('neko:same-window-chat-view-shift', {
    detail: { dx: 50, dy: 25, zoomFactor: 20 },
  }));
  assert.equal(parseFloat(zoomPage.shell.style.left), 110, 'same-window-host clamps zoomFactor 20 -> 5 (50/5=10)');
  assert.equal(parseFloat(zoomPage.shell.style.top), 105, 'same-window-host clamps zoomFactor 20 -> 5 (25/5=5)');

  zoomPage.pushSnapshot({ zoomFactor: 0.05 });
  assert.equal(zoomPage.parts.getSurfaceGeometry().zoomFactor, 0.25, 'zoomFactor clamped to min 0.25');

  // 4c: async CAT1 pair-move re-checks hostDragActive after await bridge.getBounds() resolves.
  const asyncPage = await createWeb5Harness(t, { protocolV1: false, hostKind: 'standalone' });
  let resolveBounds = null;
  let committed = 0;
  asyncPage.w.nekoChatWindow.getBounds = () => new Promise((resolve) => { resolveBounds = resolve; });
  asyncPage.w.nekoChatWindow.idleDockCommitCollapsedBounds = () => { committed += 1; return Promise.resolve(true); };
  asyncPage.w.nekoChatWindow.setBounds = () => { committed += 1; };
  asyncPage.w.nekoChatWindow.isCollapsed = () => true;
  asyncPage.parts.scheduleElectronCat1PairMoveBounds({ left: 200, top: 200, width: 58, height: 58 }, { force: true });
  await asyncPage.clock.advance(20);
  // Host drag starts while getBounds() promise is still in flight!
  asyncPage.parts.dragState = { hostDrag: true };
  assert.ok(resolveBounds, 'expected in-flight bridge.getBounds() call');
  resolveBounds({ x: 100, y: 100, width: 88, height: 88 });
  await flush();
  assert.equal(committed, 0, 'V3-9: must not write bounds when hostDragActive turns true during await');

  // Control: when hostDragActive stays false, CAT1 pair-move commits normally after await.
  resolveBounds = null;
  asyncPage.parts.dragState = null;
  asyncPage.parts.scheduleElectronCat1PairMoveBounds({ left: 210, top: 210, width: 58, height: 58 }, { force: true });
  await asyncPage.clock.advance(20);
  assert.ok(resolveBounds, 'expected control in-flight bridge.getBounds() call');
  resolveBounds({ x: 100, y: 100, width: 88, height: 88 });
  await flush();
  assert.equal(committed, 1, 'control: CAT1 pair-move commits bounds when hostDragActive is false');
});

test('adv-backend #712-1: authoritative snapshot cat-playground-ball keeps idle target available while hard suppressions disable it', async (t) => {
  const page = await createWeb5Harness(t, {
    hostKind: 'pet',
    initialBounds: { x: 800, y: 700, width: 92, height: 92 },
  });
  page.w.nekoChatWindow.isCollapsed = () => true;
  const publishedStates = [];
  page.w.addEventListener('neko:idle-chat-minimized-state', (e) => {
    publishedStates.push(e.detail);
  });
  const triggerMinimizedStateDispatch = async () => {
    page.parts.electronChatMinimizedStateSignature = null;
    page.w.dispatchEvent(new page.w.Event('resize'));
    await page.clock.advance(20);
    return publishedStates[publishedStates.length - 1];
  };

  // Enter CAT1 playground: desktop sets visible=false + suppressions=['cat-playground-ball'].
  // Idle target MUST remain available (not tear down the CAT1 playground yarn ball!),
  // while preview bubble still refuses to open because visible=false.
  page.pushSnapshot({ visible: false, suppressions: ['cat-playground-ball'] });
  const playgroundEvt = await triggerMinimizedStateDispatch();
  assert.equal(playgroundEvt?.available, true, 'cat-playground-ball must keep idle target available');
  assert.equal(playgroundEvt?.minimized, true, 'cat-playground-ball must keep minimized=true so playground yarn is not torn down');

  page.setMessage({ key: 'playground-hidden', text: 'hidden during playground' });
  await page.hoverBall();
  assert.equal(page.isOpen(), false, 'preview bubble must still stay closed when visible=false during cat-playground-ball');

  // Stacking hard suppressions alongside cat-playground-ball MUST mark idle target unavailable!
  for (const hardSuppression of ['hide-all', 'user-closed', 'auto-show-suppressed', 'drawing-guess', 'storage-gate', 'full-selected']) {
    page.pushSnapshot({ visible: false, suppressions: ['cat-playground-ball', hardSuppression] });
    const suppressedEvt = await triggerMinimizedStateDispatch();
    assert.equal(suppressedEvt?.available, false, `hard suppression "${hardSuppression}" must disable idle target`);
    assert.equal(suppressedEvt?.minimized, false, `hard suppression "${hardSuppression}" must report minimized=false`);
  }

  // Plain visible=false without cat-playground-ball also disables idle target.
  page.pushSnapshot({ visible: false, suppressions: [] });
  const hiddenEvt = await triggerMinimizedStateDispatch();
  assert.equal(hiddenEvt?.available, false, 'plain visible=false without cat-playground-ball must disable idle target');
});

test('adv-backend #712-2: hostSession change resets lastCommittedViewportRevision so fast-path recovers on new session', async (t) => {
  const page = await createWeb5Harness(t, {
    initialBounds: { x: 400, y: 300, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 12,
    forceSyncBoundsNoChange: true,
  });
  page.setMessage({ key: 'sess-1', text: 'first host session at high revision 12' });

  // Session 1: settle and commit viewportRevision=12.
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  let committed = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(committed.length, 1);
  assert.equal(committed[0].viewportRevision, 12);

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);
  assert.equal(page.isOpen(), false);

  // Host rebuilds store with a new hostSession and resets viewportRevision back to 1!
  page.pushSnapshot({
    hostSession: 'host-session-web5-rebuilt',
    seq: 1,
    viewportRevision: 1,
    visible: true,
    bounds: { x: 400, y: 300, width: 400, height: 430 },
  });

  // First open in new session: lastCommittedViewportRevision was reset to -1,
  // so it must settle via B7.2 and report viewportRevision=1 (NOT stay stuck at 12!).
  page.setMessage({ key: 'sess-2a', text: 'second host session rev 1 first open' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  committed = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(committed.length, 2, 'must report commit for new hostSession revision 1');
  assert.equal(committed[1].viewportRevision, 1);

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);
  assert.equal(page.isOpen(), false);

  // Second open in new session at same viewportRevision=1 MUST now hit A5.1 fast-path!
  page.setMessage({ key: 'sess-2b', text: 'second host session rev 1 second open' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  committed = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(committed.length, 2, 'second open at rev 1 in new session must hit A5.1 fast-path (no extra report)');

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);

  // Session 3 ALSO starts at viewportRevision=1 (colliding value 1 === 1 across sessions):
  // must reset and report rev 1 once for session 3 too.
  page.pushSnapshot({
    hostSession: 'host-session-web5-third',
    seq: 1,
    viewportRevision: 1,
    visible: true,
    bounds: { x: 400, y: 300, width: 400, height: 430 },
  });
  page.setMessage({ key: 'sess-3', text: 'third host session colliding rev 1' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  committed = page.commands.filter((c) => c.kind === 'report-viewport-committed');
  assert.equal(committed.length, 3, 'hostSession change with colliding rev=1 must still report commit once');
  assert.equal(committed[2].viewportRevision, 1);
});

test('adv-backend #712-3: Quadrant-3 legacy watchSameWindowPreviewHidden schedules ZERO timers when isIdleTargetAvailable is absent', async (t) => {
  const page = await createWeb5Harness(t, {
    protocolV1: false,
    hostKind: 'pet',
    text: { width: 200, height: 80 },
  });
  delete page.w.nekoChatWindow.isIdleTargetAvailable;
  page.setMessage({ key: 'legacy-no-fn', text: 'legacy shell without isIdleTargetAvailable' });
  const historyBefore = page.clock.timerHistory.length;

  await page.hoverBall();
  await page.deliverWindowResize();
  assert.equal(page.isOpen(), true);

  const timersAfterHover = page.clock.timerHistory.slice(historyBefore);
  const polling500Timers = timersAfterHover.filter((entry) => entry.delay === 500);
  assert.equal(polling500Timers.length, 0, 'legacy shim must not schedule 500ms no-op timer when isIdleTargetAvailable is missing');
  assert.equal(
    page.clock.activeTimeouts().some((entry) => entry.delay === 500),
    false,
    'zero active 500ms polling timers',
  );
});

// =========================================================================
// 11. PR #4945 Round 3 review regression guards
// =========================================================================

test('PR #4945 review: syncBounds rejection fails closed without bypassing to fitMinimized; transport throw falls back only when surface is active', async (t) => {
  // 11a: syncBounds throws with no legacy fitMinimized -> stays closed and unread.
  const throwPage = await createWeb5Harness(t, {
    forceSyncBoundsNoChange: true,
    onSyncBounds: () => {
      throw new Error('syncBounds IPC unavailable');
    },
  });
  throwPage.setMessage({ key: 'sync-throw', text: 'must stay unread on syncBounds throw' });
  await throwPage.hoverBall();
  assert.equal(throwPage.isOpen(), false, 'must stay closed when syncBounds throws and no legacy fallback exists');
  assert.equal(throwPage.setOpenTrueCalls, 0);
  assert.equal(throwPage.shell.hasAttribute('data-minimized-message-unread'), true, 'message must stay unread');

  // 11b: real dual-export environment (__nekoSameWindowChat exposes BOTH syncBounds & legacy fitMinimized).
  // Authoritative { accepted: false } MUST fail closed and NEVER fall through to legacy fitMinimized!
  const rejectPage = await createWeb5Harness(t, {
    forceSyncBoundsNoChange: true,
    onSyncBounds: () => ({ accepted: false, reason: 'busy' }),
  });
  let rejectLegacyCalls = 0;
  rejectPage.w.__nekoSameWindowChat.fitMinimized = () => {
    rejectLegacyCalls += 1;
    rejectPage.state.bounds = { x: 600, y: 400, width: 390, height: 390 };
    return { ...rejectPage.state.bounds };
  };
  rejectPage.setMessage({ key: 'sync-reject', text: 'must stay unread on accepted=false' });
  await rejectPage.hoverBall();
  assert.equal(rejectLegacyCalls, 0, 'explicit accepted:false must never bypass to legacy fitMinimized');
  assert.equal(rejectPage.isOpen(), false, 'must stay closed when syncBounds returns accepted:false');
  assert.equal(rejectPage.setOpenTrueCalls, 0);
  assert.equal(rejectPage.shell.hasAttribute('data-minimized-message-unread'), true, 'message must stay unread');

  // 11c: dual-export with authoritative rejection carrying visible:false snapshot -> zero fitMinimized calls
  // (neither preview-room nor preview-closed).
  const hiddenRejectPage = await createWeb5Harness(t, {
    forceSyncBoundsNoChange: true,
    onSyncBounds: ({ state, buildCurrentSnapshot }) => {
      state.seq += 1;
      state.visible = false;
      return {
        accepted: false,
        reason: 'suppressed',
        snapshot: buildCurrentSnapshot('hide-all'),
      };
    },
  });
  let hiddenLegacyCalls = [];
  hiddenRejectPage.w.__nekoSameWindowChat.fitMinimized = ({ reason }) => {
    hiddenLegacyCalls.push(reason);
    return { ...hiddenRejectPage.state.bounds };
  };
  hiddenRejectPage.setMessage({ key: 'sync-hidden-reject', text: 'must not expand hidden window' });
  await hiddenRejectPage.hoverBall();
  assert.deepEqual(hiddenLegacyCalls, [], 'suppressed visible:false rejection must trigger zero fitMinimized calls');
  assert.equal(hiddenRejectPage.isOpen(), false);
  assert.equal(hiddenRejectPage.shell.hasAttribute('data-minimized-message-unread'), true);

  // 11d: syncBounds transport throw while surface is still visible/minimized/not dragging -> falls back to legacy fitMinimized.
  const fallbackPage = await createWeb5Harness(t, {
    forceSyncBoundsNoChange: true,
    onSyncBounds: () => {
      throw new Error('syncBounds transport error');
    },
  });
  let legacyCalls = 0;
  fallbackPage.w.__nekoSameWindowChat.fitMinimized = ({ reason }) => {
    legacyCalls += 1;
    if (reason === 'preview-room') {
      fallbackPage.state.bounds = { x: 600, y: 400, width: 380, height: 380 };
    }
    return { ...fallbackPage.state.bounds };
  };
  fallbackPage.setMessage({ key: 'sync-fallback', text: 'legacy fallback succeeds on transport throw' });
  await fallbackPage.hoverBall();
  assert.equal(legacyCalls, 1, 'should fall back to api.fitMinimized when syncBounds throws on active surface');
  await fallbackPage.deliverViewportResizeObserver();
  assert.equal(fallbackPage.isOpen(), true, 'preview opens via legacy fitMinimized fallback');
});

test('PR #4945 review: reportViewportCommitted only caches lastCommittedViewportRevision after accepted dispatchCommand in same hostSession', async (t) => {
  let mode = 'reject';
  let deferredResolve = null;
  const page = await createWeb5Harness(t, {
    initialBounds: { x: 400, y: 300, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 5,
    forceSyncBoundsNoChange: true,
    onDispatchCommand: ({ cmd }) => {
      if (cmd.kind !== 'report-viewport-committed') return undefined;
      if (mode === 'reject') return Promise.resolve({ accepted: false, reason: 'command-channel-unavailable' });
      if (mode === 'empty') return Promise.resolve({});
      if (mode === 'throw') return Promise.reject(new Error('ipc lost'));
      if (mode === 'defer') return new Promise((resolve) => { deferredResolve = resolve; });
      return Promise.resolve({ accepted: true });
    },
  });

  // First open: dispatchCommand resolves { accepted: false } -> must NOT cache rev 5.
  page.setMessage({ key: 'commit-1', text: 'first attempt rejected' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 1);

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);
  assert.equal(page.isOpen(), false);

  // Empty object reply `{}` (missing explicit accepted:true / ok:true) must NOT cache rev 5.
  mode = 'empty';
  page.setMessage({ key: 'commit-1b', text: 'empty object reply without ack' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 2, 'must retry after accepted:false');

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);
  assert.equal(page.isOpen(), false);

  // Second open: dispatchCommand rejects -> must retry AND still NOT cache rev 5.
  mode = 'throw';
  page.setMessage({ key: 'commit-2', text: 'second attempt throws' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 3, 'must retry after empty {} reply without ack');

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);

  // Third open: dispatchCommand succeeds -> caches rev 5.
  mode = 'accept';
  page.setMessage({ key: 'commit-3', text: 'third attempt accepted' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 4, 'must retry after rejected promise');

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);

  // Fourth open at same rev 5 -> NOW hits A5.1 fast-path (no 5th report-viewport-committed)!
  page.setMessage({ key: 'commit-4', text: 'fourth hits fast-path' });
  await page.hoverBall();
  assert.equal(page.isOpen(), true);
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 4, 'cached after accepted reply -> fast-path');

  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);

  // Stale in-flight accepted reply from an older hostSession must NOT pollute the new hostSession!
  page.pushSnapshot({
    hostSession: 'host-session-stale-guard-A',
    seq: 1,
    viewportRevision: 2,
    visible: true,
    bounds: { x: 400, y: 300, width: 400, height: 430 },
  });
  mode = 'defer';
  page.setMessage({ key: 'commit-5', text: 'deferred in session A' });
  await page.hoverBall();
  assert.ok(deferredResolve, 'expected deferred dispatchCommand in session A');
  page.w.dispatchEvent(new page.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await page.clock.advance(400);

  // Switch to session B with colliding revision 2 BEFORE session A's reply arrives.
  page.pushSnapshot({
    hostSession: 'host-session-stale-guard-B',
    seq: 1,
    viewportRevision: 2,
    visible: true,
    bounds: { x: 400, y: 300, width: 400, height: 430 },
  });
  deferredResolve({ accepted: true });
  await flush();

  mode = 'accept';
  page.setMessage({ key: 'commit-6', text: 'must still report in session B' });
  await page.hoverBall();
  assert.equal(page.commands.filter((c) => c.kind === 'report-viewport-committed').length, 6, 'stale reply from session A must not cache rev 2 for session B');
});

test('PR #4945 review (Architecture): deferred preview-closed shrink works with real lanlan_frd v1 schema, dual hostDrag release order, and concurrent preview-closed rejection', async (t) => {
  // Case A: Real lanlan_frd v1 schema (surfaceMode:'compact', compactPresentation:'minimized-self-ball',
  // effectiveSurfaceMode:'minimized') preserves pendingDragShrinkCleanup and shrinks when hostDragActive turns false.
  const page = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  const initialBounds = { ...page.state.bounds };
  page.setMessage({ key: 'drag-shrink-1', text: 'expanded before drag' });

  await page.hoverBall();
  assert.deepEqual(page.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  assert.ok(page.state.bounds.height > initialBounds.height, 'view expanded for preview room');

  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: true,
  });
  assert.equal(page.isOpen(), false);
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'V3-9: must not call preview-closed while hostDragActive=true',
  );

  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: false,
  });
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed'],
    'deferred preview-closed shrink must run on real lanlan_frd minimized schema once hostDragActive returns false',
  );
  assert.equal(page.state.bounds.width, initialBounds.width);
  assert.equal(page.state.bounds.height, initialBounds.height);

  // Case B (#741): I.dragState.hostDrag=true when STATE_SNAPSHOT { hostDragActive: false } arrives FIRST,
  // followed by I.stopDrag({}) -> snapshot must NOT swallow pending flag, and stopDrag triggers preview-closed!
  page.syncBoundsCalls.length = 0;
  page.setMessage({ key: 'drag-shrink-dual', text: 'dual-signal release ordering' });
  await page.hoverBall();
  assert.deepEqual(page.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  assert.ok(page.state.bounds.height > initialBounds.height);

  page.parts.dragState = { hostDrag: true, moved: true };
  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: true,
  });
  // Snapshot clears hostDragActive BEFORE stopDrag clears I.dragState.hostDrag:
  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: false,
  });
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'must not call preview-closed while I.dragState.hostDrag is still true',
  );
  // Now stopDrag releases I.dragState.hostDrag -> symmetric resume shrinks view back to ball size!
  page.parts.stopDrag({});
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed'],
    'stopDrag releasing hostDrag must resume deferred preview-closed shrink',
  );
  assert.equal(page.state.bounds.width, initialBounds.width);
  assert.equal(page.state.bounds.height, initialBounds.height);

  // Case C (#754-3): Escape triggers preview-closed while host concurrently enters hostDragActive ->
  // syncBounds rejects with hostDragActive:true -> must re-arm and retry when hostDragActive returns false!
  let rejectCloseOnce = true;
  const racePage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-closed' && rejectCloseOnce) {
        rejectCloseOnce = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        state.seq += 1;
        state.hostDragActive = true;
        return {
          accepted: false,
          reason: 'host-drag-active',
          snapshot: buildCurrentSnapshot('host-drag-start'),
        };
      }
      return null;
    },
  });
  const raceInit = { ...racePage.state.bounds };
  racePage.setMessage({ key: 'drag-shrink-race', text: 'concurrent drag during preview-closed' });
  await racePage.hoverBall();
  assert.deepEqual(racePage.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  // Escape while waiting -> triggers preview-closed, rejected concurrently with hostDragActive:true!
  racePage.w.dispatchEvent(new racePage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(racePage.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);
  assert.equal(racePage.state.bounds.height, 411, 'host rejected first preview-closed during concurrent drag');
  // Drag finishes -> re-armed pendingDragShrinkCleanup retries preview-closed and shrinks cleanly!
  racePage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: false,
  });
  assert.deepEqual(
    racePage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-closed'],
    're-armed cleanup must retry preview-closed once concurrent hostDragActive finishes',
  );
  assert.equal(racePage.state.bounds.width, raceInit.width);
  assert.equal(racePage.state.bounds.height, raceInit.height);

  // Case D: If surface leaves minimized (effectiveSurfaceMode:'compact', compactPresentation:'expanded')
  // before hostDragActive ends, deferred shrink must NOT fire.
  page.syncBoundsCalls.length = 0;
  page.setMessage({ key: 'drag-shrink-2', text: 'unminimized during drag' });
  await page.hoverBall();
  assert.deepEqual(page.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    hostDragActive: true,
  });
  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'expanded',
    effectiveSurfaceMode: 'compact',
    hostDragActive: true,
  });
  page.parts.minimized = false;
  page.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'expanded',
    effectiveSurfaceMode: 'compact',
    hostDragActive: false,
  });
  assert.deepEqual(
    page.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'must not shrink after leaving minimized mode',
  );

  // Case E (#777 Probe 6B): Preview expands -> hostDrag starts -> surface hides (visible:false)
  // -> drag ends while hidden (snapshot hostDragActive:false + stopDrag()) -> surface becomes visible again ->
  // stopDrag() during hidden MUST preserve pendingDragShrinkCleanup so visibility recovery shrinks to ball size!
  const hiddenDragPage = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  const hiddenDragInit = { ...hiddenDragPage.state.bounds };
  hiddenDragPage.setMessage({ key: 'drag-shrink-hidden', text: 'hidden during stopDrag recovery' });
  await hiddenDragPage.hoverBall();
  await hiddenDragPage.deliverViewportResizeObserver();
  assert.equal(hiddenDragPage.isOpen(), true);
  assert.ok(hiddenDragPage.state.bounds.height > hiddenDragInit.height);
  const callsAfterOpen = hiddenDragPage.syncBoundsCalls.map((c) => c.reason);
  assert.deepEqual(callsAfterOpen, ['preview-room', 'preview-open']);

  hiddenDragPage.parts.dragState = { hostDrag: true, moved: true };
  hiddenDragPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: true,
  });
  await flush();
  assert.equal(hiddenDragPage.isOpen(), false, 'preview closes on hostDragActive:true');
  // Surface becomes hidden while drag is still active.
  hiddenDragPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: false,
    hostDragActive: true,
  });
  // Drag finishes while surface is still hidden (both snapshot and stopDrag).
  hiddenDragPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: false,
    hostDragActive: false,
  });
  hiddenDragPage.parts.stopDrag({});
  assert.deepEqual(
    hiddenDragPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'must not emit preview-closed while surface is hidden',
  );
  // Surface becomes visible again (even without repeating hostDragActive:false) -> shrinks back to ball size!
  hiddenDragPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
  });
  assert.deepEqual(
    hiddenDragPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-closed'],
    'visibility recovery after hidden stopDrag must shrink expanded view back to ball size',
  );
  assert.equal(hiddenDragPage.state.bounds.width, hiddenDragInit.width);
  assert.equal(hiddenDragPage.state.bounds.height, hiddenDragInit.height);

  // Case F (#777 defensive): syncBounds('preview-closed') rejects with { accepted: false, reason: 'host-drag-active' }
  // WITHOUT an embedded snapshot -> must still re-arm pendingDragShrinkCleanup and retry on next non-drag snapshot.
  let rejectNoSnapOnce = true;
  const noSnapRacePage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state }) => {
      if (reason === 'preview-closed' && rejectNoSnapOnce) {
        rejectNoSnapOnce = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      return null;
    },
  });
  noSnapRacePage.w._chatAdapterActive = true;
  const noSnapInit = { ...noSnapRacePage.state.bounds };
  noSnapRacePage.setMessage({ key: 'drag-shrink-nosnap', text: 'host-drag-active reject without snapshot' });
  await noSnapRacePage.hoverBall();
  assert.deepEqual(noSnapRacePage.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  noSnapRacePage.w.dispatchEvent(new noSnapRacePage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(noSnapRacePage.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);
  assert.equal(noSnapRacePage.state.bounds.height, 411);
  noSnapRacePage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: false,
  });
  assert.deepEqual(
    noSnapRacePage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-closed'],
    'rejectedReason host-drag-active without embedded snapshot must still re-arm and retry',
  );
  assert.equal(noSnapRacePage.state.bounds.width, noSnapInit.width);
  assert.equal(noSnapRacePage.state.bounds.height, noSnapInit.height);
});

test('PR #4945 review: idle-dock position deferred by hostDragActive automatically retries when hostDragActive becomes false', async (t) => {
  const page = await createWeb5Harness(t, {
    hostKind: 'standalone',
    minimizedImplementation: 'external-ball-opacity-carrier',
    initialBounds: { x: 800, y: 700, width: 88, height: 88 },
  });
  const committedBounds = [];
  page.w.nekoChatWindow.isCollapsed = () => true;
  page.w.nekoChatWindow.idleDockCommitCollapsedBounds = (next) => {
    committedBounds.push({ ...next });
    return Promise.resolve({ ...next });
  };

  // Start host drag BEFORE entering electron idle-dock.
  page.pushSnapshot({ hostDragActive: true });
  page.parts.handleElectronIdleReturnBallState({
    visible: true,
    tier: page.parts.IDLE_DOCK_TIER_CAT2,
    screenRect: { left: 500, top: 400, width: 64, height: 64 },
  });
  await page.clock.advance(40);
  assert.equal(page.parts.electronIdleDockActive, true, 'idle-dock entered active state');
  assert.equal(committedBounds.length, 0, 'V3-9: must not commit dock bounds while hostDragActive=true');
  assert.equal(page.parts.electronIdleDockDeferredByHostDrag, true, 'must record deferred flag');

  // End host drag -> protocol subscriber reschedules idle-dock position and commits bounds!
  page.pushSnapshot({ hostDragActive: false });
  await page.clock.advance(40);
  assert.equal(committedBounds.length, 1, 'deferred idle-dock position must commit after hostDragActive=false');
  assert.equal(page.parts.electronIdleDockDeferredByHostDrag, false);

  // If idle-dock exits while deferred during host drag, ending drag later must NOT commit stale bounds.
  committedBounds.length = 0;
  page.pushSnapshot({ hostDragActive: true });
  page.parts.electronIdleDockDeferredByHostDrag = true;
  await page.parts.exitElectronIdleDock({ preserveCurrentPosition: false });
  assert.equal(page.parts.electronIdleDockDeferredByHostDrag, false, 'exit clears deferred flag');
  page.pushSnapshot({ hostDragActive: false });
  await page.clock.advance(40);
  assert.equal(committedBounds.length, 0, 'stale deferred dock must not commit after exit');
});

test('PR #4945 review R6: visibilitychange retries deferred shrink, rejected preview-room preserves shrink, and initial ResizeObserver observation cannot bypass viewportChanged wait', async (t) => {
  // Subtest A (CodeRabbit pc=4952505525): stopDrag() while document.hidden=true (even when host already
  // reported visible:true) preserves pendingDragShrinkCleanup, and visibilitychange (!document.hidden) retries shrink.
  const visPage = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  const visInit = { ...visPage.state.bounds };
  let docHidden = false;
  Object.defineProperty(visPage.w.document, 'hidden', {
    configurable: true,
    get: () => docHidden,
  });
  visPage.setMessage({ key: 'r6-vis', text: 'document.hidden during stopDrag' });
  await visPage.hoverBall();
  await visPage.deliverViewportResizeObserver();
  assert.equal(visPage.isOpen(), true);
  assert.ok(visPage.state.bounds.height > visInit.height);

  visPage.parts.dragState = { hostDrag: true, moved: true };
  visPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: true,
  });
  await flush();
  assert.equal(visPage.isOpen(), false);
  // Document becomes hidden while host still reports visible:true, then drag ends.
  docHidden = true;
  visPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: false,
  });
  visPage.parts.stopDrag({});
  assert.deepEqual(
    visPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'must not shrink while document.hidden === true',
  );
  // Document becomes visible again without any new host snapshot -> visibilitychange retries shrink!
  docHidden = false;
  visPage.w.document.dispatchEvent(new visPage.w.Event('visibilitychange'));
  assert.deepEqual(
    visPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-closed'],
    'visibilitychange (!document.hidden) must retry deferred shrink without waiting for another snapshot',
  );
  assert.equal(visPage.state.bounds.width, visInit.width);
  assert.equal(visPage.state.bounds.height, visInit.height);

  // Subtest B (CodeRabbit pc=4952505536): preview-closed rejected with host-drag-active -> user hovers
  // and preview-room returns { accepted: false, reason: 'busy' } -> pendingDragShrinkCleanup MUST stay armed.
  let rejectCloseOnce = true;
  let rejectRoomBusyOnce = false;
  const busyPage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state }) => {
      if (reason === 'preview-closed' && rejectCloseOnce) {
        rejectCloseOnce = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      if (reason === 'preview-room' && rejectRoomBusyOnce) {
        rejectRoomBusyOnce = false;
        return { accepted: false, reason: 'busy' };
      }
      return null;
    },
  });
  busyPage.w._chatAdapterActive = true;
  const busyInit = { ...busyPage.state.bounds };
  busyPage.setMessage({ key: 'r6-busy', text: 'busy preview-room must preserve deferred shrink' });
  await busyPage.hoverBall();
  assert.deepEqual(busyPage.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  busyPage.w.dispatchEvent(new busyPage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(busyPage.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);
  assert.equal(busyPage.state.bounds.height, 411);

  // User re-hovers while preview-room is busy -> preview stays closed AND pending shrink flag survives.
  rejectRoomBusyOnce = true;
  await busyPage.hoverBall();
  assert.equal(busyPage.isOpen(), false, 'busy preview-room must not open preview');
  assert.deepEqual(busyPage.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed', 'preview-room']);
  assert.equal(busyPage.state.bounds.height, 571);

  // Next visible non-drag snapshot still triggers deferred preview-closed shrink!
  busyPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: false,
  });
  assert.deepEqual(
    busyPage.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room', 'preview-closed'],
    'pendingDragShrinkCleanup must survive rejected preview-room and shrink on next snapshot',
  );
  assert.equal(busyPage.state.bounds.width, busyInit.width);
  assert.equal(busyPage.state.bounds.height, busyInit.height);

  // Subtest B2 (defensive): pendingDragShrinkCleanup is armed -> preview-room succeeds with viewportChanged:false
  // (view already expanded) AND returns snapshot { visible: false } -> must still try preview-closed, and if
  // the host rejects preview-closed while hidden, re-arm shrink and shrink on visible:true!
  let closeRejectB2 = true;
  let hideOnSecondRoom = false;
  let rejectCloseWhileHidden = false;
  const hiddenRoomPage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-closed' && closeRejectB2) {
        closeRejectB2 = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      if (reason === 'preview-room' && hideOnSecondRoom) {
        hideOnSecondRoom = false;
        rejectCloseWhileHidden = true;
        state.visible = false;
        const snap = buildCurrentSnapshot(reason);
        return {
          accepted: true,
          viewportChanged: false,
          bounds: { ...state.bounds },
          viewportRevision: state.viewportRevision,
          snapshot: snap,
        };
      }
      if (reason === 'preview-closed' && rejectCloseWhileHidden) {
        rejectCloseWhileHidden = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'surface-hidden' };
      }
      return null;
    },
  });
  hiddenRoomPage.w._chatAdapterActive = true;
  const hiddenRoomInit = { ...hiddenRoomPage.state.bounds };
  hiddenRoomPage.setMessage({ key: 'r6-b2', text: 'already-expanded preview-room returns visible:false' });
  await hiddenRoomPage.hoverBall();
  hiddenRoomPage.w.dispatchEvent(new hiddenRoomPage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.equal(hiddenRoomPage.state.bounds.height, 411);

  hideOnSecondRoom = true;
  await hiddenRoomPage.hoverBall();
  assert.equal(hiddenRoomPage.isOpen(), false);
  assert.equal(hiddenRoomPage.state.bounds.height, 411, 'rejected hidden preview-closed preserves expanded bounds until visible');

  hiddenRoomPage.pushSnapshot({
    surfaceMode: 'compact',
    compactPresentation: 'minimized-self-ball',
    effectiveSurfaceMode: 'minimized',
    visible: true,
    hostDragActive: false,
  });
  assert.equal(hiddenRoomPage.state.bounds.width, hiddenRoomInit.width);
  assert.equal(hiddenRoomPage.state.bounds.height, hiddenRoomInit.height);

  // Subtest C (CodeRabbit R2 Additional #1): when viewportChanged=true and CSS viewport ALREADY equals
  // target size at observe() time (stale pre-shrink viewport), the initial ResizeObserver observation
  // with unchanged viewport dimensions MUST NOT prematurely settle or report viewport committed.
  const roPage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room') {
        state.bounds = { x: 500, y: 200, width: 402, height: 411 };
        state.viewportRevision += 1;
        const snap = buildCurrentSnapshot(reason);
        return {
          accepted: true,
          viewportChanged: true,
          bounds: { ...state.bounds },
          viewportRevision: state.viewportRevision,
          snapshot: snap,
        };
      }
      return null;
    },
  });
  // Simulate stale CSS viewport already at 402x411 when bounds expand from ball size -> 402x411.
  roPage.setCssViewport(402, 411);
  roPage.setMessage({ key: 'r6-ro', text: 'stale initial ResizeObserver observation' });
  await roPage.hoverBall();
  assert.equal(roPage.isOpen(), false, 'must skip sync shortcut when viewportChanged === true');
  assert.equal(roPage.commands.filter((c) => c.kind === 'report-viewport-committed').length, 0);

  // Initial ResizeObserver callback fires with unchanged 402x411 -> must be ignored!
  const rootObs = roPage.observers.find((obs) => !obs.disconnected && obs.targets.includes(roPage.w.document.documentElement));
  assert.ok(rootObs, 'expected active ResizeObserver');
  rootObs.callback();
  await flush();
  assert.equal(roPage.isOpen(), false, 'initial ResizeObserver callback with unchanged size must not settle viewportChanged wait');
  assert.equal(roPage.commands.filter((c) => c.kind === 'report-viewport-committed').length, 0, 'must not report commit on stale initial RO observation');

  // Real window resize event (or 150ms fallback) settles the wait cleanly.
  await roPage.deliverWindowResize(402, 411);
  assert.equal(roPage.isOpen(), true, 'real resize settles viewportChanged wait');
  assert.equal(roPage.commands.filter((c) => c.kind === 'report-viewport-committed').length, 1);

  // Subtest D (CodeRabbit pc=4952574886): when preview is already open and a new message arrives,
  // if replaceOpenPreview's reserveSameWindowPreviewRoom() fails (e.g. accepted:false busy),
  // preview closes and the new message remains UNREAD!
  let rejectUpdateRoom = false;
  const updateRejectPage = await createWeb5Harness(t, {
    text: { width: 200, height: 100 },
    onSyncBounds: ({ reason }) => {
      if (reason === 'preview-room' && rejectUpdateRoom) {
        rejectUpdateRoom = false;
        return { accepted: false, reason: 'busy' };
      }
      return null;
    },
  });
  updateRejectPage.setMessage({ key: 'r6-upd-1', text: 'first open message' });
  await updateRejectPage.hoverBall();
  await updateRejectPage.deliverViewportResizeObserver();
  assert.equal(updateRejectPage.isOpen(), true);
  assert.equal(updateRejectPage.shell.hasAttribute('data-minimized-message-unread'), false);

  rejectUpdateRoom = true;
  updateRejectPage.setMessage({ key: 'r6-upd-2', text: 'second longer message rejected during relayout' });
  await flush();
  assert.equal(updateRejectPage.isOpen(), false, 'failed replaceOpenPreview room reserve must close open preview');
  assert.equal(updateRejectPage.shell.hasAttribute('data-minimized-message-unread'), true, 'new message must remain unread when open preview relayout fails');
});

test('PR #4945 verifier #808 P1: aborted showPreview during in-flight 90ms close animation still shrinks same-window view (scenarios A/B/C/D)', async (t) => {
  // Scenario A: preview open -> Escape starts 90ms close animation -> hover mid-close ->
  // syncBounds('preview-room') rejected with hostDragActive=true -> old close .then() invalidated ->
  // must arm pendingDragShrinkCleanup and shrink when hostDragActive returns false.
  let dragRejectRoom = false;
  let expandedA = null;
  const pageA = await createWeb5Harness(t, {
    reducedMotion: false,
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && dragRejectRoom) {
        dragRejectRoom = false;
        state.bounds = { ...expandedA };
        state.seq += 1;
        state.hostDragActive = true;
        return {
          accepted: false,
          reason: 'host-drag-active',
          snapshot: buildCurrentSnapshot('host-drag-active'),
        };
      }
      return null;
    },
  });
  const initA = { ...pageA.state.bounds };
  pageA.setMessage({ key: 'p1-a', text: 'closing animation interrupted by hostDragActive' });
  await pageA.hoverBall();
  await pageA.deliverViewportResizeObserver();
  assert.equal(pageA.isOpen(), true);
  expandedA = { ...pageA.state.bounds };
  assert.ok(expandedA.height > initA.height);

  pageA.w.dispatchEvent(new pageA.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await pageA.clock.advance(30);
  assert.equal(pageA.isOpen(), false, 'view.isOpen() flips synchronously when close animation starts');
  assert.equal(pageA.bubble().hidden, false, 'panel remains visible during 90ms closing animation');

  dragRejectRoom = true;
  await pageA.hoverBall();
  assert.equal(pageA.bubble().hidden, true, 'aborted reopen hides closing panel');
  assert.equal(pageA.isOpen(), false);
  // Advance past the original 90ms animation; V3-9 forbids preview-closed while hostDragActive=true.
  await pageA.clock.advance(100);
  assert.deepEqual(pageA.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-open', 'preview-room']);
  assert.equal(pageA.state.bounds.height, expandedA.height);

  // Ending host drag must execute the deferred preview-closed shrink!
  pageA.pushSnapshot({ hostDragActive: false, visible: true });
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed'],
    'Scenario A: ending drag after mid-close aborted reopen must send preview-closed',
  );
  assert.equal(pageA.state.bounds.width, initA.width);
  assert.equal(pageA.state.bounds.height, initA.height);

  // Scenario B (both immediate-accept and reject-while-hidden->visible recovery):
  // mid-close hover -> syncBounds('preview-room') returns visible:false with viewportChanged:false ->
  // must still trigger requestPreviewClosedShrink() and recover once visible:true if rejected while hidden.
  let hideOnRoomB = false;
  let rejectCloseWhileHiddenB = false;
  let expandedB = null;
  const pageB = await createWeb5Harness(t, {
    reducedMotion: false,
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && hideOnRoomB) {
        hideOnRoomB = false;
        rejectCloseWhileHiddenB = true;
        state.bounds = { ...expandedB };
        state.seq += 1;
        state.visible = false;
        return {
          accepted: true,
          viewportChanged: false,
          bounds: { ...state.bounds },
          viewportRevision: state.viewportRevision,
          snapshot: buildCurrentSnapshot('hidden-during-reopen'),
        };
      }
      if (reason === 'preview-closed' && rejectCloseWhileHiddenB) {
        rejectCloseWhileHiddenB = false;
        state.bounds = { ...expandedB };
        return { accepted: false, reason: 'surface-hidden' };
      }
      return null;
    },
  });
  const initB = { ...pageB.state.bounds };
  pageB.setMessage({ key: 'p1-b', text: 'closing animation interrupted by visible:false without viewportChanged' });
  await pageB.hoverBall();
  await pageB.deliverViewportResizeObserver();
  assert.equal(pageB.isOpen(), true);
  expandedB = { ...pageB.state.bounds };
  assert.ok(expandedB.height > initB.height);

  pageB.w.dispatchEvent(new pageB.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await pageB.clock.advance(30);
  assert.equal(pageB.bubble().hidden, false);

  hideOnRoomB = true;
  await pageB.hoverBall();
  assert.equal(pageB.bubble().hidden, true);
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed'],
    'Scenario B: mid-close visible:false (viewportChanged=false) must still attempt preview-closed',
  );
  await pageB.clock.advance(100);
  assert.equal(pageB.state.bounds.height, expandedB.height, 'rejected hidden preview-closed stays armed until visible');

  pageB.pushSnapshot({ visible: true, hostDragActive: false });
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed', 'preview-closed'],
    'Scenario B: restoring visible:true retries deferred preview-closed shrink',
  );
  assert.equal(pageB.state.bounds.width, initB.width);
  assert.equal(pageB.state.bounds.height, initB.height);

  // Scenario C: mid-close hover -> syncBounds('preview-room') transiently rejected with { accepted: false, reason: 'busy' }
  // while canPreview() stays true -> must hide panel and send preview-closed immediately (no duplicate after 90ms).
  let busyRejectRoomC = false;
  let expandedC = null;
  const pageC = await createWeb5Harness(t, {
    reducedMotion: false,
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state }) => {
      if (reason === 'preview-room' && busyRejectRoomC) {
        busyRejectRoomC = false;
        state.bounds = { ...expandedC };
        return { accepted: false, reason: 'busy' };
      }
      return null;
    },
  });
  const initC = { ...pageC.state.bounds };
  pageC.setMessage({ key: 'p1-c', text: 'closing animation interrupted by busy preview-room rejection' });
  await pageC.hoverBall();
  await pageC.deliverViewportResizeObserver();
  assert.equal(pageC.isOpen(), true);
  expandedC = { ...pageC.state.bounds };
  assert.ok(expandedC.height > initC.height);

  pageC.w.dispatchEvent(new pageC.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await pageC.clock.advance(30);
  assert.equal(pageC.bubble().hidden, false);

  busyRejectRoomC = true;
  await pageC.hoverBall();
  assert.equal(pageC.bubble().hidden, true);
  assert.equal(pageC.isOpen(), false);
  assert.deepEqual(
    pageC.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed'],
    'Scenario C: mid-close busy rejection must immediately send preview-closed',
  );
  assert.equal(pageC.state.bounds.width, initC.width);
  assert.equal(pageC.state.bounds.height, initC.height);

  await pageC.clock.advance(100);
  assert.deepEqual(
    pageC.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed'],
    'Scenario C: invalidated close animation completion must not emit duplicate preview-closed',
  );

  // Scenario D (control): successful reopen during mid-close animation hides panel while waiting for viewport,
  // reopens cleanly when viewport settles, and survives past the invalidated 90ms close animation.
  const pageD = await createWeb5Harness(t, {
    reducedMotion: false,
    text: { width: 200, height: 120 },
  });
  pageD.setMessage({ key: 'p1-d', text: 'successful reopen mid-close animation' });
  await pageD.hoverBall();
  await pageD.deliverViewportResizeObserver();
  assert.equal(pageD.isOpen(), true);
  // Chromium commits the tightened preview-open viewport before close starts.
  pageD.setCssViewport(pageD.state.bounds.width, pageD.state.bounds.height);

  pageD.w.dispatchEvent(new pageD.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await pageD.clock.advance(30);
  assert.equal(pageD.bubble().hidden, false);

  await pageD.hoverBall();
  assert.equal(pageD.bubble().hidden, false, 'stale close callback leaves reopening preview panel visible while awaiting viewport');
  // CodeRabbit R3 Nitpick #1: advance past the 90ms close animation (t=100ms, before 150ms fallback)
  // while STILL awaiting viewport resize — closingGeneration !== previewOpenGeneration must block
  // the stale close callback from hiding the panel or emitting preview-closed.
  await pageD.clock.advance(70);
  assert.equal(
    pageD.syncBoundsCalls.some((c) => c.reason === 'preview-closed'),
    false,
    'Scenario D: stale 90ms close animation completing during viewport wait must not emit preview-closed',
  );
  assert.equal(pageD.bubble().hidden, false, 'Scenario D: panel remains unhidden after stale 90ms animation elapses during wait');
  await pageD.deliverViewportResizeObserver();
  assert.equal(pageD.isOpen(), true);
  assert.equal(pageD.bubble().hidden, false);
});

test('PR #4945 Greptile P1 pc=4953029128: pendingDragShrinkCleanup never re-enters preview-closed inside syncBounds(preview-room) snapshot ingestion', async (t) => {
  // Subtest A: after preview-closed is rejected with host-drag-active, user hovers again and
  // syncBounds('preview-room') SUCCEEDS returning a fresh visible snapshot (higher seq).
  // surfaceProtocol.syncBounds() synchronously ingests reply.snapshot before returning —
  // resumeDeferredMinimizedPreviewShrink() MUST NOT re-enter fitSameWindowView('preview-closed')
  // and squeeze the reopened preview into ball-sized bounds!
  let rejectCloseOnceA = true;
  const pageA = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state }) => {
      if (reason === 'preview-closed' && rejectCloseOnceA) {
        rejectCloseOnceA = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      return null;
    },
  });
  const initA = { ...pageA.state.bounds };
  pageA.w._chatAdapterActive = true;
  pageA.setMessage({ key: 'greptile-a', text: 'reopen with pendingDragShrinkCleanup must not squeeze' });
  await pageA.hoverBall();
  // Dismiss while pending viewport wait -> sends preview-closed, which rejects with host-drag-active.
  pageA.w.dispatchEvent(new pageA.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(pageA.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);
  assert.equal(pageA.bubble().hidden, true);
  assert.equal(pageA.state.bounds.height, 411);
  // Sync CSS viewport to ball size so reopen waits cleanly for expanded room viewport.
  pageA.setCssViewport(initA.width, initA.height);

  // User hovers again: default syncBounds accepts preview-room and returns a fresh visible snapshot
  // with incremented seq -> must NOT emit nested preview-closed during preview-room!
  await pageA.hoverBall();
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room'],
    'Subtest A: fresh visible snapshot inside preview-room reply must NOT trigger nested preview-closed',
  );
  assert.ok(pageA.state.bounds.width > initA.width, 'bounds remain expanded for preview-room');
  assert.ok(pageA.state.bounds.height > initA.height, 'bounds height remains expanded for preview-room');

  await pageA.deliverViewportResizeObserver();
  assert.equal(pageA.isOpen(), true, 'reopened preview opens cleanly');
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room', 'preview-open'],
    'Subtest A: sequence is preview-room -> preview-open without squeezed preview-closed',
  );
  assert.ok(pageA.state.bounds.height > initA.height, 'opened preview bounds are unsqueezed');
  assert.ok(parseFloat(pageA.bubble().style.height) >= 120, 'bubble is not squeezed to ball height');

  // Subtest B: preview-room rejected with { accepted: false, reason: 'busy', snapshot: <fresh visible> }
  // must NOT send nested preview-closed inside syncBounds AND must preserve pendingDragShrinkCleanup
  // for the next standalone visible snapshot.
  let rejectCloseOnceB = true;
  let rejectRoomWithSnapB = false;
  const pageB = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-closed' && rejectCloseOnceB) {
        rejectCloseOnceB = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      if (reason === 'preview-room' && rejectRoomWithSnapB) {
        rejectRoomWithSnapB = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        state.seq += 1;
        return {
          accepted: false,
          reason: 'busy',
          snapshot: buildCurrentSnapshot('busy-visible'),
        };
      }
      return null;
    },
  });
  const initB = { ...pageB.state.bounds };
  pageB.w._chatAdapterActive = true;
  pageB.setMessage({ key: 'greptile-b', text: 'busy preview-room with fresh visible snapshot' });
  await pageB.hoverBall();
  pageB.w.dispatchEvent(new pageB.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.equal(pageB.state.bounds.height, 411);

  rejectRoomWithSnapB = true;
  await pageB.hoverBall();
  assert.equal(pageB.isOpen(), false);
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room'],
    'Subtest B: no nested preview-closed during busy preview-room reply',
  );
  assert.equal(pageB.state.bounds.height, 411);

  pageB.pushSnapshot({ visible: true, hostDragActive: false });
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room', 'preview-closed'],
    'Subtest B: pendingDragShrinkCleanup survives busy preview-room with snapshot and shrinks on next snapshot',
  );
  assert.equal(pageB.state.bounds.width, initB.width);
  assert.equal(pageB.state.bounds.height, initB.height);

  // Subtest C: if rejected preview-room carries a new hostSession snapshot, pendingDragShrinkCleanup
  // is legitimately cleared by hostSession switch (not blindly restored by showPreview).
  let rejectCloseOnceC = true;
  let sessionSwitchOnRoomC = false;
  const pageC = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-closed' && rejectCloseOnceC) {
        rejectCloseOnceC = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      if (reason === 'preview-room' && sessionSwitchOnRoomC) {
        sessionSwitchOnRoomC = false;
        state.hostSession = 'host-session-web5-next';
        state.seq = 1;
        return {
          accepted: false,
          reason: 'session-reset',
          snapshot: buildCurrentSnapshot('session-reset'),
        };
      }
      return null;
    },
  });
  pageC.w._chatAdapterActive = true;
  pageC.setMessage({ key: 'greptile-c', text: 'hostSession switch clears stale pending shrink' });
  await pageC.hoverBall();
  pageC.w.dispatchEvent(new pageC.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(pageC.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);

  sessionSwitchOnRoomC = true;
  await pageC.hoverBall();
  assert.deepEqual(pageC.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed', 'preview-room']);
  // Next snapshot in the new hostSession must NOT send a stale preview-closed from the old session.
  pageC.pushSnapshot({ visible: true, hostDragActive: false });
  assert.deepEqual(
    pageC.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room'],
    'Subtest C: hostSession switch clears pendingDragShrinkCleanup cleanly',
  );

  // Subtest D: hostSession switch + visible:false in rejected preview-room must NOT re-arm
  // pendingDragShrinkCleanup or emit a stale preview-closed in the new hostSession.
  let rejectCloseOnceD = true;
  let sessionHiddenOnRoomD = false;
  const pageD = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-closed' && rejectCloseOnceD) {
        rejectCloseOnceD = false;
        state.bounds = { x: 600, y: 400, width: 402, height: 411 };
        return { accepted: false, reason: 'host-drag-active' };
      }
      if (reason === 'preview-room' && sessionHiddenOnRoomD) {
        sessionHiddenOnRoomD = false;
        state.hostSession = 'host-session-web5-next-hidden';
        state.seq = 1;
        state.visible = false;
        return {
          accepted: false,
          reason: 'session-reset',
          snapshot: buildCurrentSnapshot('session-reset-hidden'),
        };
      }
      return null;
    },
  });
  pageD.w._chatAdapterActive = true;
  pageD.setMessage({ key: 'greptile-d', text: 'hostSession switch + hidden clears stale shrink' });
  await pageD.hoverBall();
  pageD.w.dispatchEvent(new pageD.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.deepEqual(pageD.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-closed']);

  sessionHiddenOnRoomD = true;
  await pageD.hoverBall();
  assert.deepEqual(
    pageD.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room'],
    'Subtest D: hostSession switch + visible:false does not emit stale preview-closed into new session',
  );
  pageD.pushSnapshot({ visible: true, hostDragActive: false });
  assert.deepEqual(
    pageD.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-closed', 'preview-room'],
    'Subtest D: new hostSession becoming visible does not replay stale shrink from previous session',
  );
});

test('PR #4945 CodeRabbit R3: sync preview-open close preserves unread/tasks in both open paths, and global hostDragActive does not forward unhanded touch moveHostDrag', async (t) => {
  // Part 1a (Outside diff #1 — slow path settlePendingViewportWait):
  // preview-room succeeds, viewport settles, then fitSameWindowView('preview-open') receives a
  // synchronous visible:false snapshot -> handleAuthoritativeSnapshot closes preview synchronously ->
  // message MUST stay unread and terminal tasks MUST NOT be marked seen.
  let hideOnOpenSlow = false;
  const slowPage = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-open' && hideOnOpenSlow) {
        hideOnOpenSlow = false;
        state.seq += 1;
        state.visible = false;
        return {
          accepted: false,
          reason: 'surface-hidden',
          snapshot: buildCurrentSnapshot('hidden-on-preview-open'),
        };
      }
      return null;
    },
  });
  const slowSeenBadges = [];
  slowPage.parts.markBallBadgeSeen = (keys) => slowSeenBadges.push(...keys);
  slowPage.parts.syncAgentTaskBadge([
    { id: 'task-r8-slow', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: 'done', familiar: { title: 'Scout' } },
  ]);
  const slowInitialTasks = slowPage.parts.getBallTasksPreview();
  const slowInitialKey = slowInitialTasks[0] && slowInitialTasks[0]._terminalSeenKey;
  assert.ok(slowInitialKey, 'slow path: completed task must produce a non-empty _terminalSeenKey');
  slowPage.setMessage({ key: 'r8-slow-unread', text: 'slow path preview-open hidden must stay unread' });
  await slowPage.hoverBall();
  hideOnOpenSlow = true;
  await slowPage.deliverViewportResizeObserver();
  assert.equal(slowPage.isOpen(), false, 'slow path: preview closed by sync preview-open visible:false snapshot');
  assert.equal(
    slowPage.shell.hasAttribute('data-minimized-message-unread'),
    true,
    'slow path: message remains unread when preview-open synchronously closes preview',
  );
  assert.deepEqual(slowSeenBadges, [], 'slow path: unshown terminal tasks must not be flushed as seen');

  // Recover surface and open+close a second completed task: spy must receive ONLY the followup key,
  // proving both that normal flushing works AND that slowInitialKey never leaked into previewShownTaskKeys.
  slowPage.w._chatAdapterActive = true;
  slowPage.pushSnapshot({ visible: true, hostDragActive: false });
  slowPage.setCssViewport(slowPage.state.bounds.width, slowPage.state.bounds.height);
  slowPage.parts.syncAgentTaskBadge([
    { id: 'task-r8-slow-followup', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: 'done 2', familiar: { title: 'Scout' } },
  ]);
  const slowFollowupTasks = slowPage.parts.getBallTasksPreview();
  const slowFollowupKey = slowFollowupTasks[0] && slowFollowupTasks[0]._terminalSeenKey;
  assert.ok(slowFollowupKey && slowFollowupKey !== slowInitialKey, 'slow path: followup completed task has distinct _terminalSeenKey');
  await slowPage.hoverBall();
  await slowPage.deliverViewportResizeObserver();
  assert.equal(slowPage.isOpen(), true, 'slow path followup: preview opens normally after recovery');
  slowPage.w.dispatchEvent(new slowPage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await slowPage.clock.advance(400);
  assert.equal(slowPage.isOpen(), false);
  assert.deepEqual(
    slowSeenBadges,
    [slowFollowupKey],
    'slow path: closing followup preview flushes only the followup task key (never leaked unshown task key)',
  );

  // Part 1b (Outside diff #1 — fast path showPreview):
  // First commit viewportRevision so second open takes A5.1 sync fast-path, then return
  // hostDragActive:true snapshot on fitSameWindowView('preview-open') -> message MUST stay unread
  // and terminal task MUST NOT leak into previewShownTaskKeys.
  let dragOnOpenFast = false;
  const fastPage = await createWeb5Harness(t, {
    initialBounds: { x: 400, y: 300, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 3,
    forceSyncBoundsNoChange: true,
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-open' && dragOnOpenFast) {
        dragOnOpenFast = false;
        state.seq += 1;
        state.hostDragActive = true;
        return {
          accepted: false,
          reason: 'host-drag-active',
          snapshot: buildCurrentSnapshot('drag-on-fast-open'),
        };
      }
      return null;
    },
  });
  fastPage.w._chatAdapterActive = true;
  const fastSeenBadges = [];
  fastPage.parts.markBallBadgeSeen = (keys) => fastSeenBadges.push(...keys);
  fastPage.setMessage({ key: 'r8-fast-warmup', text: 'warmup to commit viewportRevision=3' });
  await fastPage.hoverBall();
  assert.equal(fastPage.isOpen(), true);
  fastPage.w.dispatchEvent(new fastPage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await fastPage.clock.advance(400);
  assert.equal(fastPage.isOpen(), false);

  fastPage.parts.syncAgentTaskBadge([
    { id: 'task-r8-fast', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: 'done', familiar: { title: 'Scout' } },
  ]);
  const fastInitialTasks = fastPage.parts.getBallTasksPreview();
  const fastInitialKey = fastInitialTasks[0] && fastInitialTasks[0]._terminalSeenKey;
  assert.ok(fastInitialKey, 'fast path: completed task must produce a non-empty _terminalSeenKey');
  fastPage.setMessage({ key: 'r8-fast-unread', text: 'fast path preview-open hostDragActive must stay unread' });
  dragOnOpenFast = true;
  await fastPage.hoverBall();
  assert.equal(fastPage.isOpen(), false, 'fast path: preview closed by sync preview-open hostDragActive snapshot');
  assert.equal(
    fastPage.shell.hasAttribute('data-minimized-message-unread'),
    true,
    'fast path: message remains unread when preview-open synchronously closes preview',
  );
  assert.deepEqual(fastSeenBadges, [], 'fast path: unshown terminal tasks must not be flushed as seen');

  // Recover and open+close a followup completed task: spy must receive ONLY the followup key.
  fastPage.pushSnapshot({ visible: true, hostDragActive: false });
  fastPage.parts.syncAgentTaskBadge([
    { id: 'task-r8-fast-followup', type: 'task_agent', status: 'completed', terminal_at: Date.now(), outcome_brief: 'done 2', familiar: { title: 'Scout' } },
  ]);
  const fastFollowupTasks = fastPage.parts.getBallTasksPreview();
  const fastFollowupKey = fastFollowupTasks[0] && fastFollowupTasks[0]._terminalSeenKey;
  assert.ok(fastFollowupKey && fastFollowupKey !== fastInitialKey, 'fast path: followup completed task has distinct _terminalSeenKey');
  await fastPage.hoverBall();
  assert.equal(fastPage.isOpen(), true, 'fast path followup: preview opens normally after recovery');
  fastPage.w.dispatchEvent(new fastPage.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await fastPage.clock.advance(400);
  assert.equal(fastPage.isOpen(), false);
  assert.deepEqual(
    fastSeenBadges,
    [fastFollowupKey],
    'fast path: closing followup preview flushes only the followup task key (never leaked unshown task key)',
  );

  // Part 2 (Architecture Finding — resize-drag-and-api.js:219):
  // Local touch drag starts WITHOUT calling beginHostDrag (dragState.hostDrag falsy);
  // an unrelated global hostDragActive=true snapshot arrives -> touchmove MUST pause page bounds writes
  // (V3-9) AND MUST NOT call api.moveHostDrag() for the unhanded local touch gesture.
  const dragPage = await createWeb5Harness(t, {
    initialBounds: { x: 800, y: 700, width: 92, height: 92 },
  });
  const moveHostDragCalls = [];
  let allowBeginHostDrag = false;
  dragPage.w.__nekoSameWindowChat.beginHostDrag = () => allowBeginHostDrag;
  dragPage.w.__nekoSameWindowChat.moveHostDrag = (pt) => moveHostDragCalls.push(pt);
  const syncCountBeforeTouch = dragPage.syncBoundsCalls.length;
  const header = dragPage.w.document.getElementById('react-chat-window-drag-handle');
  const makeTouchEvent = (type, clientX, clientY, screenX, screenY) => {
    const ev = new dragPage.w.Event(type, { bubbles: true, cancelable: true });
    Object.defineProperty(ev, 'touches', {
      value: [{ clientX, clientY, screenX, screenY }],
    });
    return ev;
  };
  header.dispatchEvent(makeTouchEvent('touchstart', 30, 30, 830, 730));
  assert.ok(dragPage.parts.dragState && dragPage.parts.dragState.touch === true, 'local touch drag started');
  header.dispatchEvent(new dragPage.w.MouseEvent('mousemove', { bubbles: true, buttons: 0 }));
  assert.equal(dragPage.parts.dragState?.touch, true, 'mouse hover must not cancel a touch drag');
  assert.notEqual(dragPage.parts.dragState.hostDrag, true, 'gesture has not handed off to host drag');

  // Unrelated global host drag activates via authoritative snapshot.
  dragPage.pushSnapshot({ hostDragActive: true });
  dragPage.w.document.dispatchEvent(makeTouchEvent('touchmove', 55, 60, 855, 760));
  assert.equal(moveHostDragCalls.length, 0, 'unhanded local touch drag must NOT forward coordinates to moveHostDrag');
  assert.equal(
    dragPage.syncBoundsCalls.length,
    syncCountBeforeTouch,
    'V3-9: global hostDragActive still blocks local page syncBounds writes',
  );
  dragPage.parts.stopDrag({ suppressClick: true });

  // Control: when local touch drag actually hands off off-screen via beginHostDrag() -> dragState.hostDrag=true,
  // subsequent touchmove DOES forward coordinates to api.moveHostDrag().
  dragPage.pushSnapshot({ hostDragActive: false });
  allowBeginHostDrag = true;
  header.dispatchEvent(makeTouchEvent('touchstart', 30, 30, 830, 730));
  // Move off workArea (clientX = -900 -> x = 800 - 900 = -100 < workArea.x=0) to trigger beginHostDrag.
  dragPage.w.document.dispatchEvent(makeTouchEvent('touchmove', -900, 30, -100, 730));
  assert.equal(dragPage.parts.dragState.hostDrag, true, 'control: off-screen touch drag handed off via beginHostDrag');
  dragPage.w.document.dispatchEvent(makeTouchEvent('touchmove', -920, 45, -120, 745));
  assert.equal(moveHostDragCalls.length, 1, 'control: handed-off touch drag forwards coordinates to moveHostDrag');
  assert.equal(moveHostDragCalls[0].clientX, -920);
  assert.equal(moveHostDragCalls[0].clientY, 45);
  dragPage.parts.stopDrag({ suppressClick: true });
});

test('PR #4945 CodeRabbit R4: B7.2 sync open failure does not hijack long-press gesture, and hostSession switch cancels stale pendingViewportWait', async (t) => {
  // Part A1 (pc=4953533481): viewportChanged=false + CSS viewport already matches + revision not yet
  // committed -> showPreview('pin') enters waitForSameWindowViewport() and hits B7.2 sync settlement.
  // When fitSameWindowView('preview-open') synchronously returns visible:false and closes the preview,
  // showPreview('pin') MUST return false so the long-press timer does NOT call stopDrag or suppress touchend.
  let hideOnB72Open = true;
  const pageA = await createWeb5Harness(t, {
    initialBounds: { x: 400, y: 300, width: 400, height: 430 },
    initialViewport: { width: 400, height: 430 },
    viewportRevision: 5,
    forceSyncBoundsNoChange: true,
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-open' && hideOnB72Open) {
        hideOnB72Open = false;
        state.seq += 1;
        state.visible = false;
        return {
          accepted: false,
          reason: 'surface-hidden',
          snapshot: buildCurrentSnapshot('b72-hidden-on-open'),
        };
      }
      return null;
    },
  });
  let stopDragCallsA = 0;
  const origStopDragA = pageA.parts.stopDrag;
  pageA.parts.stopDrag = (...args) => {
    stopDragCallsA += 1;
    return origStopDragA ? origStopDragA(...args) : undefined;
  };
  pageA.setMessage({ key: 'r9-b72-longpress', text: 'b72 sync close must not hijack long press' });
  const handleA = pageA.w.document.getElementById('react-chat-window-drag-handle');
  const touchDownA = Object.assign(
    new pageA.w.Event('pointerdown', { bubbles: true, cancelable: true }),
    { pointerId: 7, pointerType: 'touch', isPrimary: true, clientX: 24, clientY: 24 },
  );
  handleA.dispatchEvent(touchDownA);
  await pageA.clock.advance(520);
  await flush();
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-closed'],
    'Part A1: long-press timer fired and executed B7.2 preview-open sync close',
  );
  assert.equal(pageA.isOpen(), false, 'Part A1: preview closed synchronously in B7.2');
  assert.equal(stopDragCallsA, 0, 'Part A1: failed B7.2 sync open must NOT invoke stopDrag');
  const touchEndA = new pageA.w.Event('touchend', { bubbles: true, cancelable: true });
  pageA.w.dispatchEvent(touchEndA);
  assert.equal(touchEndA.defaultPrevented, false, 'Part A1: failed B7.2 sync open must NOT preventDefault on touchend');

  // Part A2 (control): normal async wait (viewportChanged=true) keeps pendingViewportWait active,
  // so showPreview('pin') returns true, calls stopDrag({ suppressClick: true }), and suppresses touchend.
  const pageA2 = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  let stopDragCallsA2 = 0;
  const origStopDragA2 = pageA2.parts.stopDrag;
  pageA2.parts.stopDrag = (...args) => {
    stopDragCallsA2 += 1;
    return origStopDragA2 ? origStopDragA2(...args) : undefined;
  };
  pageA2.setMessage({ key: 'r9-async-longpress', text: 'async wait still takes long press' });
  const handleA2 = pageA2.w.document.getElementById('react-chat-window-drag-handle');
  const touchDownA2 = Object.assign(
    new pageA2.w.Event('pointerdown', { bubbles: true, cancelable: true }),
    { pointerId: 8, pointerType: 'touch', isPrimary: true, clientX: 24, clientY: 24 },
  );
  handleA2.dispatchEvent(touchDownA2);
  await pageA2.clock.advance(520);
  await flush();
  assert.equal(pageA2.isOpen(), false, 'Part A2 control: still awaiting viewport resize');
  assert.equal(stopDragCallsA2, 1, 'Part A2 control: async pending wait DOES invoke stopDrag');
  const touchEndA2 = new pageA2.w.Event('touchend', { bubbles: true, cancelable: true });
  pageA2.w.dispatchEvent(touchEndA2);
  assert.equal(touchEndA2.defaultPrevented, true, 'Part A2 control: async pending wait DOES suppress touchend');
  await pageA2.deliverViewportResizeObserver();
  assert.equal(pageA2.isOpen(), true, 'Part A2 control: preview opens once viewport catches up');

  // Part B (Architecture Finding — pendingViewportWait bound to hostSession):
  // Hover starts an async wait in host-session-web5-1; before resize arrives, a new authoritative
  // snapshot switches to host-session-web5-2 while remaining visible, minimized, and not dragging.
  // The stale pending wait MUST be canceled immediately: neither ResizeObserver nor the 150ms fallback
  // may open the preview, mark the message read, emit preview-open/preview-closed, or commit a stale
  // viewportRevision into host-session-web5-2. A fresh hover in host-session-web5-2 then opens normally.
  const pageB = await createWeb5Harness(t, { text: { width: 200, height: 120 } });
  pageB.setMessage({ key: 'r9-session-wait', text: 'stale wait must not settle across hostSession switch' });
  await pageB.hoverBall();
  assert.equal(pageB.isOpen(), false, 'Part B: waiting for resize in session 1');
  assert.deepEqual(pageB.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  const commandsBeforeSwitch = pageB.commands.length;
  const activeObserversBeforeSwitch = pageB.observers.filter(
    (obs) => !obs.disconnected && obs.targets.includes(pageB.w.document.documentElement),
  );
  assert.equal(activeObserversBeforeSwitch.length, 1, 'Part B: active ResizeObserver armed during wait');

  pageB.pushSnapshot({
    hostSession: 'host-session-web5-2',
    seq: 1,
    visible: true,
    hostDragActive: false,
    viewportRevision: 1,
  });
  await flush();
  assert.equal(activeObserversBeforeSwitch[0].disconnected, true, 'Part B: hostSession switch disconnects stale wait ResizeObserver');
  assert.equal(pageB.bubble().hidden, true, 'Part B: panel hidden after stale pending open canceled');

  // Advance past 150ms fallback and dispatch window resize: nothing may settle into session 2.
  pageB.setCssViewport(pageB.state.bounds.width, pageB.state.bounds.height);
  pageB.w.dispatchEvent(new pageB.w.Event('resize'));
  await pageB.clock.advance(200);
  await flush();
  assert.equal(pageB.isOpen(), false, 'Part B: stale wait does not open preview in new hostSession');
  assert.equal(
    pageB.shell.hasAttribute('data-minimized-message-unread'),
    true,
    'Part B: message remains unread after stale wait canceled by hostSession switch',
  );
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part B: no stale preview-open or preview-closed emitted into new hostSession',
  );
  assert.equal(
    pageB.commands.slice(commandsBeforeSwitch).filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'Part B: no stale report-viewport-committed dispatched into new hostSession',
  );

  // Fresh hover in host-session-web5-2 opens cleanly (whether via B7.2 or resize wait).
  pageB.pushSnapshot({
    hostSession: 'host-session-web5-2',
    bounds: { x: 600, y: 400, width: 92, height: 92 },
    visible: true,
    hostDragActive: false,
    viewportRevision: 2,
  });
  pageB.setCssViewport(92, 92);
  await pageB.hoverBall();
  assert.deepEqual(pageB.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-room']);
  await pageB.deliverViewportResizeObserver();
  assert.equal(pageB.isOpen(), true, 'Part B: fresh hover in new hostSession opens cleanly');
});

test('PR #4945 CodeRabbit R5: null-to-non-null hostSession cancels unbound wait (preserving null->null legacy) and hostSession switch closes open relayout preview locally without stale shrink', async (t) => {
  // Part A1 (pc=4953826201): initial snapshot omits hostSession and epoch (null -> 'host-session-first').
  // Hover starts an unbound pendingViewportWait (hostSession: null); when the first sessioned snapshot
  // arrives, treat null -> non-null as a session boundary: cancel wait, hide panel, emit nothing stale,
  // and allow a fresh hover in the new session to open cleanly.
  const pageA1 = await createWeb5Harness(t, {
    hostSession: null,
    epoch: null,
    text: { width: 200, height: 120 },
  });
  const initSnapA1 = pageA1.w.nekoChatSurfaceProtocol.getLatestSnapshot();
  assert.equal(initSnapA1.hostSession, null, 'Part A1: initial snapshot has null hostSession');
  assert.equal(initSnapA1.epoch, null, 'Part A1: initial snapshot has null epoch');

  pageA1.setMessage({ key: 'r10-null-to-session', text: 'unbound wait must cancel when first hostSession arrives' });
  await pageA1.hoverBall();
  assert.equal(pageA1.isOpen(), false, 'Part A1: awaiting viewport resize while hostSession is null');
  assert.deepEqual(pageA1.syncBoundsCalls.map((c) => c.reason), ['preview-room']);
  const cmdsBeforeA1 = pageA1.commands.length;
  const obsA1 = pageA1.observers.filter(
    (obs) => !obs.disconnected && obs.targets.includes(pageA1.w.document.documentElement),
  );
  assert.equal(obsA1.length, 1, 'Part A1: ResizeObserver armed for unbound wait');

  pageA1.pushSnapshot({
    hostSession: 'host-session-first',
    seq: 1,
    visible: true,
    hostDragActive: false,
    viewportRevision: 1,
  });
  await flush();
  assert.equal(obsA1[0].disconnected, true, 'Part A1: null -> host-session-first cancels unbound wait');
  assert.equal(pageA1.bubble().hidden, true, 'Part A1: panel hidden after unbound wait canceled');

  pageA1.setCssViewport(pageA1.state.bounds.width, pageA1.state.bounds.height);
  pageA1.w.dispatchEvent(new pageA1.w.Event('resize'));
  await pageA1.clock.advance(200);
  await flush();
  assert.equal(pageA1.isOpen(), false, 'Part A1: canceled unbound wait does not open preview in first session');
  assert.equal(
    pageA1.shell.hasAttribute('data-minimized-message-unread'),
    true,
    'Part A1: message stays unread after unbound wait canceled',
  );
  assert.deepEqual(
    pageA1.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part A1: no stale preview-open or preview-closed emitted into first session',
  );
  assert.equal(
    pageA1.commands.slice(cmdsBeforeA1).filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'Part A1: no stale report-viewport-committed emitted into first session',
  );

  pageA1.pushSnapshot({
    hostSession: 'host-session-first',
    bounds: { x: 600, y: 400, width: 92, height: 92 },
    visible: true,
    hostDragActive: false,
    viewportRevision: 2,
  });
  pageA1.setCssViewport(92, 92);
  await pageA1.hoverBall();
  await pageA1.deliverViewportResizeObserver();
  assert.equal(pageA1.isOpen(), true, 'Part A1: fresh hover in first session opens cleanly');

  // Part A2 (control — legacy null -> null): hosts that never supply hostSession/epoch keep working.
  const pageA2 = await createWeb5Harness(t, {
    hostSession: null,
    epoch: null,
    text: { width: 200, height: 120 },
  });
  pageA2.setMessage({ key: 'r10-null-to-null', text: 'legacy session-less snapshot must not cancel wait' });
  await pageA2.hoverBall();
  const obsA2 = pageA2.observers.filter(
    (obs) => !obs.disconnected && obs.targets.includes(pageA2.w.document.documentElement),
  );
  assert.equal(obsA2.length, 1, 'Part A2 control: ResizeObserver armed');
  pageA2.pushSnapshot({
    hostSession: null,
    epoch: null,
    visible: true,
    hostDragActive: false,
  });
  await flush();
  assert.equal(obsA2[0].disconnected, false, 'Part A2 control: null -> null keeps wait active');
  await pageA2.deliverViewportResizeObserver();
  assert.equal(pageA2.isOpen(), true, 'Part A2 control: preview opens cleanly on legacy null -> null host');

  // Part A3 (settlePendingViewportWait direct guard for null -> non-null without snapshot event):
  // If getLatestSnapshot() transitions from null to a non-null hostSession without firing a snapshot
  // notification, settlePendingViewportWait() MUST still reject the unbound wait before committing.
  const pageA3 = await createWeb5Harness(t, {
    hostSession: null,
    epoch: null,
    text: { width: 200, height: 120 },
  });
  pageA3.setMessage({ key: 'r10-null-settle-guard', text: 'settle guard rejects null -> non-null hostSession' });
  await pageA3.hoverBall();
  const cmdsBeforeA3 = pageA3.commands.length;
  const origGetLatestA3 = pageA3.w.nekoChatSurfaceProtocol.getLatestSnapshot;
  pageA3.w.nekoChatSurfaceProtocol.getLatestSnapshot = () => ({
    ...origGetLatestA3(),
    hostSession: 'host-session-silent-first',
  });
  await pageA3.deliverViewportResizeObserver();
  assert.equal(pageA3.isOpen(), false, 'Part A3: settlePendingViewportWait rejects null -> non-null wait');
  assert.equal(pageA3.bubble().hidden, true, 'Part A3: panel stays hidden');
  assert.equal(
    pageA3.shell.hasAttribute('data-minimized-message-unread'),
    true,
    'Part A3: message remains unread',
  );
  assert.deepEqual(
    pageA3.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part A3: no preview-open or preview-closed emitted on rejected settle',
  );
  assert.equal(
    pageA3.commands.slice(cmdsBeforeA3).filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'Part A3: no report-viewport-committed emitted on rejected settle',
  );

  // Part B (pc=4953826214): open preview enters open:false relayout wait (preview-update), then
  // hostSession switches before resize arrives. Preview MUST close page-side only (isOpen()===false,
  // panel.hidden===true) with ZERO preview-closed shrink into the new session (even with animations),
  // and a fresh hover in the new session cleanly reserves room and opens.
  const pageB = await createWeb5Harness(t, {
    text: { width: 160, height: 80 },
    reducedMotion: false,
  });
  pageB.setMessage({ key: 'r10-relayout-1', text: 'short reply in session 1' });
  await pageB.hoverBall();
  await pageB.deliverViewportResizeObserver();
  assert.equal(pageB.isOpen(), true, 'Part B: preview open in session 1');
  assert.equal(pageB.bubble().hidden, false, 'Part B: panel visible in session 1');
  assert.deepEqual(pageB.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-open']);

  // Longer reply triggers replaceOpenPreview('preview-update') -> reserves room -> open:false wait!
  pageB.state.text = { width: 260, height: 220 };
  pageB.setMessage({ key: 'r10-relayout-2', text: 'much longer reply triggering relayout viewport wait' });
  await flush();
  assert.equal(pageB.isOpen(), true, 'Part B: preview still marked open during relayout wait');
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room'],
    'Part B: relayout reserved expanded room and entered pendingViewportWait (open: false)',
  );
  const relayoutObs = pageB.observers.filter(
    (obs) => !obs.disconnected && obs.targets.includes(pageB.w.document.documentElement),
  );
  assert.equal(relayoutObs.length, 1, 'Part B: relayout wait armed ResizeObserver');

  const syncCountBeforeSwitchB = pageB.syncBoundsCalls.length;
  const cmdsBeforeSwitchB = pageB.commands.length;
  pageB.pushSnapshot({
    hostSession: 'host-session-relayout-2',
    seq: 1,
    visible: true,
    hostDragActive: false,
    bounds: { x: 600, y: 400, width: 92, height: 92 },
    viewportRevision: 1,
  });
  await flush();

  assert.equal(relayoutObs[0].disconnected, true, 'Part B: hostSession switch cancels relayout ResizeObserver');
  assert.equal(pageB.isOpen(), false, 'Part B: open preview is closed page-side when hostSession switches during relayout wait');
  assert.equal(pageB.bubble().hidden, true, 'Part B: panel hidden immediately on hostSession switch');
  assert.deepEqual(
    pageB.syncBoundsCalls.slice(syncCountBeforeSwitchB),
    [],
    'Part B: ZERO stale preview-closed shrink emitted into new hostSession immediately',
  );

  // Advance past both 90ms close animation and 150ms fallback timer + fire resize.
  pageB.w.dispatchEvent(new pageB.w.Event('resize'));
  await pageB.clock.advance(250);
  await flush();
  assert.equal(pageB.isOpen(), false, 'Part B: preview stays closed after fallback/animation window');
  assert.equal(pageB.bubble().hidden, true, 'Part B: panel stays hidden');
  assert.deepEqual(
    pageB.syncBoundsCalls.slice(syncCountBeforeSwitchB),
    [],
    'Part B: ZERO delayed preview-closed or stale preview-update emitted into new hostSession',
  );
  assert.equal(
    pageB.commands.slice(cmdsBeforeSwitchB).filter((c) => c.kind === 'report-viewport-committed').length,
    0,
    'Part B: ZERO stale report-viewport-committed emitted into new hostSession',
  );

  // Fresh hover in host-session-relayout-2 must reopen cleanly and reserve room in the new session.
  pageB.setCssViewport(92, 92);
  await pageB.hoverBall();
  assert.deepEqual(
    pageB.syncBoundsCalls.slice(syncCountBeforeSwitchB).map((c) => c.reason),
    ['preview-room'],
    'Part B: fresh hover in new hostSession reserves new preview-room (not stuck in view.isOpen() early return)',
  );
  await pageB.deliverViewportResizeObserver();
  assert.equal(pageB.isOpen(), true, 'Part B: fresh hover in new hostSession opens cleanly');
  assert.equal(pageB.bubble().hidden, false, 'Part B: panel visible after reopen in new hostSession');
  assert.deepEqual(
    pageB.syncBoundsCalls.slice(syncCountBeforeSwitchB).map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'Part B: new hostSession completes preview-room -> preview-open cleanly',
  );

  // Part C: open preview WITHOUT pendingViewportWait also closes page-side only on hostSession switch
  // without leaking preview-closed shrink into the new session.
  const syncCountBeforeSwitchC = pageB.syncBoundsCalls.length;
  pageB.pushSnapshot({
    hostSession: 'host-session-idle-open-3',
    seq: 1,
    visible: true,
    hostDragActive: false,
    bounds: { x: 600, y: 400, width: 92, height: 92 },
    viewportRevision: 1,
  });
  await pageB.clock.advance(250);
  await flush();
  assert.equal(pageB.isOpen(), false, 'Part C: idle open preview closes page-side on hostSession switch');
  assert.equal(pageB.bubble().hidden, true, 'Part C: panel hidden immediately');
  assert.deepEqual(
    pageB.syncBoundsCalls.slice(syncCountBeforeSwitchC),
    [],
    'Part C: ZERO stale preview-closed shrink emitted into new hostSession',
  );
  pageB.setCssViewport(92, 92);
  await pageB.hoverBall();
  await pageB.deliverViewportResizeObserver();
  assert.equal(pageB.isOpen(), true, 'Part C: fresh hover reopens cleanly in session 3');
});

test('PR #4945 Greptile P1 pc=4954086384: hostSession change during preview-room never sends preview-closed shrink into replacement host', async (t) => {
  // Part A (replaceOpenPreview): preview is open in session 1 (expanded bounds). A longer reply
  // calls replaceOpenPreview('preview-update') -> reserveSameWindowPreviewRoom(), whose reply
  // returns a new hostSession with replacement bounds (92x92 != expanded -> applied:true &
  // viewportChanged:true). handleAuthoritativeSnapshot closes old preview locally; replaceOpenPreview
  // MUST return false WITHOUT sending preview-closed into the replacement hostSession.
  let switchOnRelayoutRoom = false;
  const replacementBoundsA = { x: 200, y: 150, width: 92, height: 92 };
  const pageA = await createWeb5Harness(t, {
    text: { width: 160, height: 80 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && switchOnRelayoutRoom) {
        switchOnRelayoutRoom = false;
        state.hostSession = 'host-session-replacement-A';
        state.seq = 1;
        state.visible = true;
        state.hostDragActive = false;
        state.bounds = { ...replacementBoundsA };
        state.viewportRevision = 1;
        return {
          accepted: true,
          ok: true,
          viewportChanged: true,
          bounds: { ...replacementBoundsA },
          snapshot: buildCurrentSnapshot('replacement-host-on-relayout-room'),
        };
      }
      return null;
    },
  });
  pageA.setMessage({ key: 'r11-greptile-a1', text: 'short open preview in session 1' });
  await pageA.hoverBall();
  await pageA.deliverViewportResizeObserver();
  assert.equal(pageA.isOpen(), true, 'Part A: preview open in session 1');
  assert.deepEqual(pageA.syncBoundsCalls.map((c) => c.reason), ['preview-room', 'preview-open']);

  switchOnRelayoutRoom = true;
  pageA.state.text = { width: 260, height: 220 };
  pageA.setMessage({ key: 'r11-greptile-a2', text: 'longer reply whose preview-room returns replacement hostSession' });
  await flush();

  assert.equal(pageA.isOpen(), false, 'Part A: old preview closed locally on session switch during preview-room');
  assert.equal(pageA.bubble().hidden, true, 'Part A: panel hidden immediately');
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room'],
    'Part A: MUST NOT emit preview-closed shrink into replacement hostSession',
  );
  assert.deepEqual(
    pageA.state.bounds,
    replacementBoundsA,
    'Part A: replacement host bounds remain completely untouched',
  );

  // Advance past fallback/animation window and verify fresh hover opens cleanly in replacement session.
  await pageA.clock.advance(250);
  await flush();
  assert.deepEqual(
    pageA.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room'],
    'Part A: zero delayed preview-closed emitted into replacement hostSession',
  );
  pageA.setCssViewport(92, 92);
  await pageA.hoverBall();
  await pageA.deliverViewportResizeObserver();
  assert.equal(pageA.isOpen(), true, 'Part A: fresh hover in replacement hostSession opens cleanly');

  // Part B (symmetric showPreview): hover calls reserveSameWindowPreviewRoom(), whose reply returns
  // a new hostSession with visible:false and different bounds (applied:true & viewportChanged:true).
  // showPreview MUST NOT emit preview-closed (nor arm deferred shrink) into the replacement session.
  let switchOnShowRoom = false;
  const replacementBoundsB = { x: 220, y: 180, width: 120, height: 120 };
  const pageB = await createWeb5Harness(t, {
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && switchOnShowRoom) {
        switchOnShowRoom = false;
        state.hostSession = 'host-session-replacement-B';
        state.seq = 1;
        state.visible = false;
        state.hostDragActive = false;
        state.bounds = { ...replacementBoundsB };
        state.viewportRevision = 1;
        return {
          accepted: true,
          ok: true,
          viewportChanged: true,
          bounds: { ...replacementBoundsB },
          snapshot: buildCurrentSnapshot('replacement-hidden-on-show-room'),
        };
      }
      return null;
    },
  });
  pageB.setMessage({ key: 'r11-greptile-b1', text: 'showPreview room reply switches session + hidden' });
  switchOnShowRoom = true;
  await pageB.hoverBall();
  await flush();
  assert.equal(pageB.isOpen(), false, 'Part B: preview does not open on session switch during showPreview room');
  assert.equal(pageB.bubble().hidden, true, 'Part B: panel stays hidden');
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part B: showPreview MUST NOT emit preview-closed into replacement hostSession',
  );
  // Replacement session becoming visible must NOT trigger deferred preview-closed shrink either.
  pageB.pushSnapshot({
    hostSession: 'host-session-replacement-B',
    visible: true,
    hostDragActive: false,
    bounds: { ...replacementBoundsB },
  });
  await flush();
  assert.deepEqual(
    pageB.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part B: replacement session becoming visible does not replay stale preview-closed shrink',
  );
  assert.deepEqual(pageB.state.bounds, replacementBoundsB, 'Part B: replacement host bounds untouched');

  // Part C (same-session control): if view closes synchronously during replaceOpenPreview's
  // preview-room WITHIN THE SAME hostSession while canPreview() stays true and room expanded,
  // replaceOpenPreview still shrinks back via preview-closed.
  let closeSameSessionDuringRoom = false;
  const pageC = await createWeb5Harness(t, {
    text: { width: 160, height: 80 },
    onSyncBounds: ({ reason }) => {
      if (reason === 'preview-room' && closeSameSessionDuringRoom) {
        closeSameSessionDuringRoom = false;
        // Simulate same-session panel close before preview-room reply returns (keeping canPreview() true).
        pageC.bubble().removeAttribute('data-preview-open');
      }
      return null;
    },
  });
  pageC.setMessage({ key: 'r11-greptile-c1', text: 'short open preview in same session' });
  await pageC.hoverBall();
  await pageC.deliverViewportResizeObserver();
  assert.equal(pageC.isOpen(), true);
  closeSameSessionDuringRoom = true;
  pageC.state.text = { width: 260, height: 220 };
  pageC.setMessage({ key: 'r11-greptile-c2', text: 'same-session close during relayout room still shrinks' });
  await flush();
  assert.deepEqual(
    pageC.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-room', 'preview-closed'],
    'Part C control: same-session close during expanded preview-room still shrinks back cleanly',
  );

  // Part D (verifier #903 B3 cold-start hydration): getLatestSnapshot() === null before hover
  // while getGeometry() + syncBounds are ready. syncBounds('preview-room') expands 92x92 -> expanded
  // and returns the first hydrated snapshot with hostSession='host-cold-start-1'. showPreview MUST
  // NOT misclassify first hydration as a session switch (leaving the expanded view stuck at 402x414):
  // it must enter viewport wait, open cleanly on ResizeObserver, and shrink back to 92x92 on Escape.
  const pageD = await createWeb5Harness(t, {
    supportsSurfaceSnapshot: false,
    initialSnapshot: false,
    hostSession: 'host-cold-start-1',
    text: { width: 200, height: 120 },
  });
  const initBoundsD = { ...pageD.state.bounds };
  assert.equal(
    pageD.w.nekoChatSurfaceProtocol.getLatestSnapshot(),
    null,
    'Part D: B3 cold start has null latestSnapshot before first preview-room',
  );
  pageD.setMessage({ key: 'r12-cold-start', text: 'cold start first hydration opens cleanly' });
  await pageD.hoverBall();
  assert.equal(
    pageD.w.nekoChatSurfaceProtocol.getLatestSnapshot()?.hostSession,
    'host-cold-start-1',
    'Part D: preview-room hydrated first hostSession snapshot',
  );
  assert.ok(pageD.state.bounds.height > initBoundsD.height, 'Part D: host expanded view for preview-room');
  const activeObsD = pageD.observers.filter(
    (obs) => !obs.disconnected && obs.targets.includes(pageD.w.document.documentElement),
  );
  assert.equal(activeObsD.length, 1, 'Part D: viewport wait armed (not stuck expanded without wait)');
  await pageD.deliverViewportResizeObserver();
  assert.equal(pageD.isOpen(), true, 'Part D: cold-start preview opens cleanly');
  assert.equal(pageD.bubble().hidden, false, 'Part D: panel visible after cold-start open');
  assert.deepEqual(
    pageD.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open'],
    'Part D: clean preview-room -> preview-open sequence',
  );
  pageD.w.dispatchEvent(new pageD.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await pageD.clock.advance(200);
  await flush();
  assert.equal(pageD.isOpen(), false, 'Part D: Escape closes cold-start preview');
  assert.deepEqual(
    pageD.syncBoundsCalls.map((c) => c.reason),
    ['preview-room', 'preview-open', 'preview-closed'],
    'Part D: Escape shrinks view back cleanly',
  );
  assert.equal(pageD.state.bounds.width, initBoundsD.width, 'Part D: shrunk width restored to ball size');
  assert.equal(pageD.state.bounds.height, initBoundsD.height, 'Part D: shrunk height restored to ball size');

  // Part E (prior session-less snapshot -> first hostSession during showPreview):
  // Unlike cold start (snapBeforeRoom === null), when an earlier session-less snapshot already
  // existed (snapBeforeRoom = { hostSession: null, epoch: null }), transitioning to 'host-first-E'
  // during preview-room IS a session switch (hadPriorSessionContext === true) and must close locally
  // without sending preview-closed into the replacement session.
  let switchNullSnapToFirstE = false;
  const replacementBoundsE = { x: 240, y: 190, width: 110, height: 110 };
  const pageE = await createWeb5Harness(t, {
    hostSession: null,
    epoch: null,
    text: { width: 200, height: 120 },
    onSyncBounds: ({ reason, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && switchNullSnapToFirstE) {
        switchNullSnapToFirstE = false;
        state.hostSession = 'host-first-E';
        state.seq = 1;
        state.visible = false;
        state.bounds = { ...replacementBoundsE };
        state.viewportRevision = 1;
        return {
          accepted: true,
          ok: true,
          viewportChanged: true,
          bounds: { ...replacementBoundsE },
          snapshot: buildCurrentSnapshot('null-snap-to-first-session'),
        };
      }
      return null;
    },
  });
  assert.ok(pageE.w.nekoChatSurfaceProtocol.getLatestSnapshot(), 'Part E: prior session-less snapshot exists');
  assert.equal(pageE.w.nekoChatSurfaceProtocol.getLatestSnapshot().hostSession, null);
  pageE.setMessage({ key: 'r12-prior-null-snap', text: 'prior null-session snapshot -> first session' });
  switchNullSnapToFirstE = true;
  await pageE.hoverBall();
  await flush();
  assert.equal(pageE.isOpen(), false, 'Part E: closed locally on prior-null -> first hostSession');
  assert.deepEqual(
    pageE.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part E: ZERO preview-closed sent into host-first-E',
  );
  assert.deepEqual(pageE.state.bounds, replacementBoundsE, 'Part E: replacement bounds untouched');

  // Part F (in-flight 90ms close animation with null snapBeforeRoom -> first hostSession):
  // When a prior session-less preview is mid-close-animation (wasClosingPanel === true while
  // snapBeforeRoom === null) and a re-hover's preview-room returns a newly attached hostSession
  // with visible: false, hadPriorSessionContext must still be true so showPreview closes locally
  // and never queues a stale preview-closed shrink into the replacement session.
  let emitSnapshotOnRoomF = false;
  const replacementBoundsF = { x: 260, y: 210, width: 112, height: 112 };
  const pageF = await createWeb5Harness(t, {
    supportsSurfaceSnapshot: false,
    initialSnapshot: false,
    reducedMotion: false,
    hostSession: null,
    epoch: null,
    text: { width: 180, height: 110 },
    onSyncBounds: ({ reason, reqBounds, state, buildCurrentSnapshot }) => {
      if (reason === 'preview-room' && emitSnapshotOnRoomF) {
        emitSnapshotOnRoomF = false;
        state.hostSession = 'host-upgraded-F';
        state.seq = 1;
        state.visible = false;
        state.bounds = { ...replacementBoundsF };
        state.viewportRevision += 1;
        return {
          accepted: true,
          ok: true,
          viewportChanged: true,
          bounds: { ...replacementBoundsF },
          viewportRevision: state.viewportRevision,
          snapshot: buildCurrentSnapshot('closing-panel-session-upgrade'),
        };
      }
      // Initial session-less open/close replies omit snapshot so getLatestSnapshot() stays null.
      return {
        accepted: true,
        ok: true,
        snapshot: null,
        useDefaultShift: true,
      };
    },
  });
  pageF.w._chatAdapterActive = true;
  pageF.setMessage({ key: 'r12-closing-panel-f', text: 'in-flight close panel -> new hostSession' });
  await pageF.hoverBall();
  await pageF.deliverViewportResizeObserver();
  assert.equal(pageF.isOpen(), true, 'Part F: initial session-less preview opened');
  assert.equal(pageF.w.nekoChatSurfaceProtocol.getLatestSnapshot(), null, 'Part F: snapshot still null before close');
  // Start 90ms close animation without advancing clock (panel.hidden === false && !view.isOpen()).
  pageF.w.dispatchEvent(new pageF.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await flush();
  assert.equal(pageF.isOpen(), false, 'Part F: preview is closing (view.isOpen() === false)');
  assert.equal(pageF.bubble().hidden, false, 'Part F: panel still visible mid-close-animation (wasClosingPanel === true)');
  assert.equal(pageF.w.nekoChatSurfaceProtocol.getLatestSnapshot(), null, 'Part F: snapBeforeRoom === null');
  pageF.syncBoundsCalls.length = 0;
  emitSnapshotOnRoomF = true;
  await pageF.hoverBall();
  await flush();
  assert.equal(pageF.isOpen(), false, 'Part F: closed locally on closing-panel -> first hostSession');
  assert.equal(pageF.bubble().hidden, true, 'Part F: panel hidden immediately');
  assert.deepEqual(
    pageF.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part F: ZERO preview-closed sent during session switch',
  );
  // Replacement session becoming visible must NOT replay a deferred preview-closed shrink.
  pageF.pushSnapshot({
    hostSession: 'host-upgraded-F',
    visible: true,
    hostDragActive: false,
    bounds: { ...replacementBoundsF },
  });
  await pageF.clock.advance(200);
  await flush();
  assert.deepEqual(
    pageF.syncBoundsCalls.map((c) => c.reason),
    ['preview-room'],
    'Part F: replacement session becoming visible does not replay stale preview-closed shrink',
  );
  assert.deepEqual(pageF.state.bounds, replacementBoundsF, 'Part F: replacement host bounds untouched');
});
