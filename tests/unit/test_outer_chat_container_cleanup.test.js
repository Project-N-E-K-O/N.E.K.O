'use strict';
const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const REPO_ROOT = path.resolve(__dirname, '..', '..');

const WEB_PR_2B_FILES = Object.freeze([
  'static/common_ui.js',
  'static/jukebox/music_ui.js',
  'static/jukebox/jukebox/shell.js',
  'static/live2d/live2d-ui-buttons.js',
  'static/pngtuber-core.js',
  'static/avatar/avatar-drop-intake.js',
  'static/tutorial/yui-guide/director/chat-performance.js',
  'static/tutorial/yui-guide/director/director-core.js',
  'frontend/app-shell/src/features/app-proactive.js',
]);

// Templates/chat.html retains the deferred WEB-PR-4 standalone inline script
// until #4908 merges; when the marker is present, guard everything before it,
// and once #4908 removes the marker, automatically tighten to the full file.
const CHAT_HTML_WEB_PR_4_MARKER = '// 独立窗口：窗口级 resize / 折叠';

function getChatHtmlGuardScope(chatHtml) {
  const markerIdx = chatHtml.indexOf(CHAT_HTML_WEB_PR_4_MARKER);
  return markerIdx >= 0 ? chatHtml.slice(0, markerIdx) : chatHtml;
}

// Strict zero across all production JS under static/, templates/index.html, and
// templates/chat.html (before WEB-PR-4 marker).
const FORBIDDEN_LEGACY_GET_BY_ID_RE = /getElementById\s*\(\s*['"`](chat-container|chatContainer|chat-content-wrapper|chat-header|toggle-chat-btn)['"`]\s*\)/;

const GET_SIDEBAR_BY_ID_RE = /getElementById\s*\(\s*['"`]sidebar['"`]\s*\)/;

// Explicit shrinking allowlist for getElementById('sidebar') in static/ and frontend/app-shell/src/:
// - model_manager pages legitimately render <aside id="sidebar" class="mm-sidebar">
// - model-display.ts & wrapup-final-guards.ts retain pre-existing defensive hide-only
//   guards outside WEB-PR-2b's 9-file scope.
const ALLOWED_SIDEBAR_GET_BY_ID_FILES = new Set([
  'static/js/model_manager/page-controller.js',
  'static/mmd/mmd-init.js',
  'frontend/app-shell/src/ui/model-display.ts',
  'frontend/app-shell/src/ui/wrapup-final-guards.ts',
]);

const FORBIDDEN_WEB_PR_2B_PATTERNS = Object.freeze([
  /#chat-container\b/,
  /#chatContainer\b/,
  /#chat-content-wrapper\b/,
  /#chat-header\b/,
  /#toggle-chat-btn\b/,
  /['"`]chat-container['"`]/,
  /['"`]chatContainer['"`]/,
  /['"`]chat-content-wrapper['"`]/,
  /['"`]chat-header['"`]/,
  /['"`]toggle-chat-btn['"`]/,
  /#text-input-area\b/,
  /['"`]text-input-area['"`]/,
  /#textInputBox\b/,
  /['"`]textInputBox['"`]/,
  /#screenshot-thumbnail-container\b/,
  /#screenshots-list\b/,
  GET_SIDEBAR_BY_ID_RE,
  /\b_createLegacyImageBubble\b/,
]);

function walkStaticProductionScripts(dirRel = 'static') {
  const results = [];
  const skipTopSegments = new Set(['dist', 'libs', 'locales', 'react', 'vendor']);

  function visit(currentRel) {
    const absDir = path.join(REPO_ROOT, currentRel);
    const entries = fs.readdirSync(absDir, { withFileTypes: true });
    for (const entry of entries) {
      const childRel = path.posix.join(currentRel, entry.name);
      const relParts = childRel.split('/');
      if (entry.isDirectory()) {
        if (relParts.length >= 2 && skipTopSegments.has(relParts[1])) {
          continue;
        }
        visit(childRel);
        continue;
      }
      if (!/\.(?:js|mjs|cjs)$/.test(entry.name)) {
        continue;
      }
      if (/\.test\.(?:js|mjs|cjs)$/.test(entry.name) || entry.name.endsWith('-test-parts.cjs') || entry.name.endsWith('-test-utils.cjs')) {
        continue;
      }
      results.push(childRel);
    }
  }

  visit(dirRel);
  return results.sort();
}

function walkAppShellProductionSources(dirRel = 'frontend/app-shell/src') {
  const results = [];
  function visit(currentRel) {
    const absDir = path.join(REPO_ROOT, currentRel);
    if (!fs.existsSync(absDir)) return;
    const entries = fs.readdirSync(absDir, { withFileTypes: true });
    for (const entry of entries) {
      const childRel = path.posix.join(currentRel, entry.name);
      if (entry.isDirectory()) {
        visit(childRel);
        continue;
      }
      if (!/\.(?:ts|tsx|js|mjs|cjs)$/.test(entry.name)) {
        continue;
      }
      if (/\.test\.(?:ts|tsx|js|mjs|cjs)$/.test(entry.name)) {
        continue;
      }
      results.push(childRel);
    }
  }
  visit(dirRel);
  return results.sort();
}

function readRepoFile(relPath) {
  return fs.readFileSync(path.join(REPO_ROOT, relPath), 'utf8');
}

function makeClassList(initial = []) {
  const set = new Set(initial);
  return {
    add(...names) { names.forEach((n) => set.add(n)); },
    remove(...names) { names.forEach((n) => set.delete(n)); },
    contains(name) { return set.has(name); },
    toggle(name, force) {
      const next = typeof force === 'boolean' ? force : !set.has(name);
      if (next) set.add(name);
      else set.delete(name);
      return next;
    },
  };
}

function extractJsMethodBlock(source, signature) {
  const start = source.indexOf(signature);
  assert.ok(start >= 0, `Method signature not found: ${signature}`);
  const brace = signature.endsWith('{')
    ? start + signature.length - 1
    : source.indexOf('{', start + signature.length);
  assert.ok(brace >= 0, `Opening brace not found for: ${signature}`);

  let depth = 0;
  let quote = null;
  let escaped = false;
  let lineComment = false;
  let blockComment = false;
  for (let i = brace; i < source.length; i += 1) {
    const ch = source[i];
    const next = source[i + 1] || '';
    if (lineComment) {
      if (ch === '\n' || ch === '\r') lineComment = false;
      continue;
    }
    if (blockComment) {
      if (ch === '*' && next === '/') {
        blockComment = false;
        i += 1;
      }
      continue;
    }
    if (!quote && ch === '/' && next === '/') {
      lineComment = true;
      i += 1;
      continue;
    }
    if (!quote && ch === '/' && next === '*') {
      blockComment = true;
      i += 1;
      continue;
    }
    if (quote) {
      if (escaped) {
        escaped = false;
      } else if (ch === '\\') {
        escaped = true;
      } else if (ch === quote) {
        quote = null;
      }
      continue;
    }
    if (ch === '\'' || ch === '"' || ch === '`') {
      quote = ch;
      continue;
    }
    if (ch === '{') depth += 1;
    else if (ch === '}') {
      depth -= 1;
      if (depth === 0) {
        return source.slice(start, i + 1);
      }
    }
  }
  throw new Error(`Unterminated block for: ${signature}`);
}

test('guard self-test: forbidden legacy DOM regexes catch violations and allow modern React selectors', () => {
  const shouldCatchLegacyGetById = [
    "document.getElementById('chat-container')",
    "document.getElementById ('chat-container')",
    'document.getElementById\n("chatContainer")',
    'document.getElementById( `toggle-chat-btn` )',
    "document.getElementById('chat-content-wrapper')",
    "document.getElementById('chat-header')",
  ];
  for (const sample of shouldCatchLegacyGetById) {
    assert.ok(FORBIDDEN_LEGACY_GET_BY_ID_RE.test(sample), `Expected guard to catch: ${sample}`);
  }

  const shouldAllowLegacyGetById = [
    "document.getElementById('react-chat-window-root')",
    "document.getElementById('react-chat-window-shell')",
    "document.getElementById('status')",
    'this.sidebarPauseController.trackPanel(sidePanel);',
    "document.querySelector('#react-chat-window-root .composer-input')",
  ];
  for (const sample of shouldAllowLegacyGetById) {
    assert.equal(FORBIDDEN_LEGACY_GET_BY_ID_RE.test(sample), false, `Unexpected match on: ${sample}`);
    assert.equal(GET_SIDEBAR_BY_ID_RE.test(sample), false, `Unexpected sidebar match on: ${sample}`);
    assert.equal(
      FORBIDDEN_WEB_PR_2B_PATTERNS.some((pattern) => pattern.test(sample)),
      false,
      `Unexpected 9-file pattern match on: ${sample}`
    );
  }

  for (const sample of [
    "const s = document.getElementById('sidebar');",
    'document.getElementById( "sidebar" )',
    "document.getElementById ('sidebar')",
    "document.getElementById\n('sidebar')",
  ]) {
    assert.ok(GET_SIDEBAR_BY_ID_RE.test(sample), `Expected sidebar guard to catch: ${sample}`);
  }

  for (const selectorSample of [
    "document.querySelector('#chat-content-wrapper')",
    "document.querySelector('#chat-header')",
    "document.querySelector('#toggle-chat-btn')",
  ]) {
    assert.ok(
      FORBIDDEN_WEB_PR_2B_PATTERNS.some((pattern) => pattern.test(selectorSample)),
      `Expected 9-file guard to catch CSS selector: ${selectorSample}`
    );
  }

  // Auto-tightening helper: slices pre-marker while WEB-PR-4 inline script exists,
  // and scans the entire file once #4908 removes the marker.
  const preMarkerHtml = `<div>ok</div>\n${CHAT_HTML_WEB_PR_4_MARKER}\nvar box = document.getElementById('chat-container');`;
  assert.equal(FORBIDDEN_LEGACY_GET_BY_ID_RE.test(getChatHtmlGuardScope(preMarkerHtml)), false);
  const postWebPr4Html = `<div>ok</div>\nvar box = document.getElementById('chat-container');`;
  assert.equal(FORBIDDEN_LEGACY_GET_BY_ID_RE.test(getChatHtmlGuardScope(postWebPr4Html)), true);
});

test('static anti-regression guard: zero legacy chat-container getElementById across static/ and templates/index.html (+ chat.html pre-WEB-PR-4)', () => {
  const staticScripts = walkStaticProductionScripts('static');
  assert.ok(staticScripts.length >= 100, `Discovery guard must scan >= 100 static JS files, got ${staticScripts.length}`);
  const appShellSources = walkAppShellProductionSources('frontend/app-shell/src');
  assert.ok(appShellSources.length > 0, 'Discovery guard must scan frontend/app-shell/src TS sources');

  const violations = [];
  const sidebarHits = [];

  for (const rel of [...staticScripts, ...appShellSources]) {
    const src = readRepoFile(rel);
    const legacyMatch = src.match(FORBIDDEN_LEGACY_GET_BY_ID_RE);
    if (legacyMatch) {
      violations.push(`${rel}: ${legacyMatch[0]}`);
    }
    if (GET_SIDEBAR_BY_ID_RE.test(src)) {
      sidebarHits.push(rel);
    }
  }

  // templates/index.html (full file)
  const indexHtml = readRepoFile('templates/index.html');
  const indexLegacy = indexHtml.match(FORBIDDEN_LEGACY_GET_BY_ID_RE);
  if (indexLegacy) violations.push(`templates/index.html: ${indexLegacy[0]}`);
  if (GET_SIDEBAR_BY_ID_RE.test(indexHtml)) sidebarHits.push('templates/index.html');

  // templates/chat.html (auto-tightens from pre-WEB-PR-4 marker to full file once #4908 merges)
  const chatHtml = readRepoFile('templates/chat.html');
  const chatScope = getChatHtmlGuardScope(chatHtml);
  const chatLegacy = chatScope.match(FORBIDDEN_LEGACY_GET_BY_ID_RE);
  if (chatLegacy) violations.push(`templates/chat.html: ${chatLegacy[0]}`);
  if (GET_SIDEBAR_BY_ID_RE.test(chatScope)) sidebarHits.push('templates/chat.html');

  assert.deepEqual(
    violations,
    [],
    `Legacy chat-container/header/toggle-btn getElementById must be zero:\n${violations.join('\n')}`
  );

  const unexpectedSidebarHits = sidebarHits.filter((rel) => !ALLOWED_SIDEBAR_GET_BY_ID_FILES.has(rel));
  assert.deepEqual(
    unexpectedSidebarHits,
    [],
    `Unexpected getElementById('sidebar') outside explicit allowlist:\n${unexpectedSidebarHits.join('\n')}`
  );
});

test('static anti-regression guard: all 9 WEB-PR-2b production files contain zero legacy chat-container/sidebar DOM references', () => {
  for (const rel of WEB_PR_2B_FILES) {
    const src = readRepoFile(rel);
    for (const pattern of FORBIDDEN_WEB_PR_2B_PATTERNS) {
      const match = src.match(pattern);
      assert.equal(
        match,
        null,
        `${rel} must not contain legacy DOM pattern ${pattern} (matched: ${match && match[0]})`
      );
    }
  }
});

test('runtime: common_ui.js loads cleanly without legacy DOM, installs no legacy drag/observer, and enforces triggerScreenshot guards', () => {
  const src = readRepoFile('static/common_ui.js');
  const queriedIds = [];
  const docListeners = new Map();
  const winListeners = new Map();
  const dispatched = [];
  let captureCalls = 0;
  let tutorialBlocked = false;
  let goodbyeActive = false;
  let readonlyLocked = false;
  let terminalReadonly = false;
  let terminalHandover = false;
  let mutationObserverConstructed = 0;

  const doc = {
    getElementById(id) {
      queriedIds.push(id);
      return null;
    },
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
    createElement() {
      throw new Error('common_ui.js must not inject legacy resize styles or DOM nodes');
    },
  };

  const win = {
    isRecording: false,
    nekoSessionControl: { isScreenSharing: () => false },
    appButtons: {
      captureScreenshotToPendingList() {
        captureCalls += 1;
        return Promise.resolve(true);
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
      if (!winListeners.has(type)) winListeners.set(type, []);
      winListeners.get(type).push(fn);
    },
    dispatchEvent(ev) {
      dispatched.push(ev);
      return true;
    },
  };
  win.window = win;

  class FakeMutationObserver {
    constructor() {
      mutationObserverConstructed += 1;
    }
    observe() {}
    disconnect() {}
  }

  const ctx = {
    window: win,
    document: doc,
    MutationObserver: FakeMutationObserver,
    CustomEvent: class CustomEvent {
      constructor(type, init = {}) {
        this.type = type;
        this.detail = init.detail;
      }
    },
    console: { log() {}, warn() {}, error() {}, debug() {} },
    Object,
    Array,
    Boolean,
    String,
    Number,
    Promise,
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: 'static/common_ui.js', timeout: 5000 });

  assert.deepEqual(queriedIds, [], 'common_ui.js top-level must not query deleted legacy DOM IDs');
  assert.equal(mutationObserverConstructed, 0, 'common_ui.js must not create legacy MutationObserver');
  assert.equal(win.ChatDialogSnap, undefined, 'legacy ChatDialogSnap must be removed');
  assert.equal(docListeners.size, 0, 'common_ui.js must not attach legacy DOMContentLoaded/drag listeners');

  // Public Electron hotkeys remain operational and guarded.
  win.toggleVoiceSession();
  assert.equal(dispatched.length, 1);
  assert.equal(dispatched[0].type, 'live2d-mic-toggle');

  goodbyeActive = true;
  win.triggerScreenshot();
  assert.equal(captureCalls, 0, 'triggerScreenshot must remain blocked in goodbye mode');
  goodbyeActive = false;

  readonlyLocked = true;
  win.triggerScreenshot();
  assert.equal(captureCalls, 0, 'triggerScreenshot must remain blocked under readonly lock');
  readonlyLocked = false;

  terminalReadonly = true;
  win.triggerScreenshot();
  assert.equal(captureCalls, 0, 'triggerScreenshot must remain blocked when terminal is readonly');
  terminalReadonly = false;

  terminalHandover = true;
  win.triggerScreenshot();
  assert.equal(captureCalls, 0, 'triggerScreenshot must remain blocked during terminal handover');
  terminalHandover = false;

  tutorialBlocked = true;
  win.triggerScreenshot();
  assert.equal(captureCalls, 0, 'triggerScreenshot must remain blocked during tutorial');
  tutorialBlocked = false;

  win.triggerScreenshot();
  assert.equal(captureCalls, 1, 'triggerScreenshot must route cleanly to appButtons.captureScreenshotToPendingList');
});

test('runtime: jukebox/shell.js setupCloseListener attaches MutationObserver immediately with zero #toggle-chat-btn retries and cleans up via cleanupCloseListener', () => {
  const src = readRepoFile('static/jukebox/jukebox/shell.js');
  const queriedIds = [];
  const timeoutCalls = [];
  const warnings = [];
  const errors = [];
  const observers = [];
  const fakeBody = { tagName: 'BODY' };

  class FakeMutationObserver {
    constructor(cb) {
      this.cb = cb;
      this.observed = [];
      this.disconnected = false;
      observers.push(this);
    }
    observe(target, opts) {
      this.observed.push({ target, opts });
    }
    disconnect() {
      this.disconnected = true;
    }
  }

  const fakeJukebox = {
    State: {
      isOpen: true,
      isHidden: false,
      container: { id: 'jukebox-wrapper-node' },
      observer: null,
      closeListenerButton: null,
      closeListenerHandler: null,
    },
    loadPlaybackPreferences() {},
  };

  const win = {
    Jukebox: fakeJukebox,
    t: (_key, fallback) => fallback || _key,
    __NEKO_JUKEBOX_LAZY_LOADER__: true,
    __NEKO_JUKEBOX_STANDALONE__: false,
  };
  win.window = win;

  const ctx = {
    window: win,
    Jukebox: fakeJukebox,
    document: {
      body: fakeBody,
      getElementById(id) {
        queriedIds.push(id);
        return null;
      },
    },
    MutationObserver: FakeMutationObserver,
    setTimeout(fn, ms) {
      timeoutCalls.push({ fn, ms });
      return timeoutCalls.length;
    },
    clearTimeout() {},
    console: {
      log() {},
      warn(...args) { warnings.push(args); },
      error(...args) { errors.push(args); },
    },
    Object,
    Array,
    String,
    Number,
    Boolean,
    Math,
    Date,
    CustomEvent: class CustomEvent { constructor(type, init) { this.type = type; this.detail = init && init.detail; } },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: 'static/jukebox/jukebox/shell.js', timeout: 5000 });

  fakeJukebox.init();

  assert.equal(timeoutCalls.length, 0, 'setupCloseListener must not schedule dead #toggle-chat-btn retries');
  assert.equal(warnings.length, 0, 'setupCloseListener must not spam missing #toggle-chat-btn warnings');
  assert.equal(errors.length, 0, 'setupCloseListener must not log missing #toggle-chat-btn errors');
  assert.equal(queriedIds.includes('toggle-chat-btn'), false, 'shell.js must not query deleted #toggle-chat-btn');
  assert.equal(queriedIds.includes('chat-container'), false, 'shell.js must not query deleted #chat-container');
  assert.equal(observers.length, 1, 'setupCloseListener must attach document.body MutationObserver immediately');
  assert.equal(observers[0].observed[0].target, fakeBody);

  // Calling setupCloseListener again is idempotent.
  fakeJukebox.setupCloseListener();
  assert.equal(observers.length, 1, 'setupCloseListener must not attach duplicate observers');

  // Observer still detects container removal and flips isOpen = false.
  observers[0].cb([{ type: 'childList', removedNodes: [fakeJukebox.State.container] }]);
  assert.equal(fakeJukebox.State.isOpen, false);

  // cleanupCloseListener (called by jukebox-loader.js on unload) disconnects cleanly.
  fakeJukebox.cleanupCloseListener();
  assert.equal(observers[0].disconnected, true);
  assert.equal(fakeJukebox.State.observer, null);
});

test('runtime: music_ui.js getPreferredMusicMountTarget mounts into React targets and refuses legacy #chat-container fallback', () => {
  const src = readRepoFile('static/jukebox/music_ui.js');
  const targetFnSrc = extractJsMethodBlock(src, 'function getPreferredMusicMountTarget(options = {})');

  let surfaceMode = 'compact';
  let compactMount = null;
  let fullMount = null;
  const legacyChatContainer = { id: 'chat-container' };
  const legacyTextInputArea = { id: 'text-input-area' };

  const ctx = {
    shouldRenderMusicBarInThisSurface: () => true,
    getChatMusicSurfaceMode: () => surfaceMode,
    getCompactMusicMountTarget: () => compactMount,
    getFullMusicMountTarget: () => fullMount,
    MUSIC_CONFIG: { dom: { barId: 'music-player-bar' } },
    document: {
      getElementById(id) {
        if (id === 'chat-container') return legacyChatContainer;
        if (id === 'text-input-area') return legacyTextInputArea;
        return null;
      },
    },
  };
  vm.createContext(ctx);
  vm.runInContext(`${targetFnSrc}\nthis.getPreferredMusicMountTarget = getPreferredMusicMountTarget;`, ctx, {
    filename: 'static/jukebox/music_ui.js#getPreferredMusicMountTarget',
    timeout: 5000,
  });

  // No React mount target -> must return null even if artificial legacy #chat-container exists in DOM.
  assert.equal(ctx.getPreferredMusicMountTarget({ allowInactiveOwner: true }).mountTarget, null);

  // Compact React mount target present -> mounts there.
  compactMount = { id: 'music-player-mount', dataset: { musicPlayerMount: 'compact-surface' } };
  assert.equal(ctx.getPreferredMusicMountTarget({ allowInactiveOwner: true }).mountTarget, compactMount);

  // Full surface mode -> mounts into full React mount target (and returns null without legacy fallback if absent).
  surfaceMode = 'full';
  compactMount = null;
  assert.equal(ctx.getPreferredMusicMountTarget({ allowInactiveOwner: true }).mountTarget, null);
  fullMount = { id: 'music-player-mount', dataset: { musicPlayerMount: 'full-surface' } };
  assert.equal(ctx.getPreferredMusicMountTarget({ allowInactiveOwner: true }).mountTarget, fullMount);
});

test('runtime: live2d-ui-buttons.js and pngtuber-core.js require #react-chat-window-root and ignore artificial #chat-container', () => {
  // 1) Live2D setupHTMLLockIcon & setupFloatingButtons
  const live2dSrc = readRepoFile('static/live2d/live2d-ui-buttons.js');
  const lockStart = live2dSrc.indexOf('Live2DManager.prototype.setupHTMLLockIcon = function(model) {');
  const floatStart = live2dSrc.indexOf('Live2DManager.prototype.setupFloatingButtons = function(model) {', lockStart);
  const nextMethodStart = live2dSrc.indexOf('Live2DManager.prototype.', floatStart + 10);
  assert.ok(lockStart >= 0 && floatStart > lockStart && nextMethodStart > floatStart);
  const live2dSlice = live2dSrc.slice(lockStart, nextMethodStart);

  function runLive2dProbes(hasReactRoot, hasLegacyContainer) {
    const elements = new Map();
    const makeEl = (tag) => ({
      tagName: tag,
      id: '',
      dataset: {},
      style: {},
      classList: makeClassList(),
      appendChild() {},
      addEventListener() {},
      remove() { if (this.id) elements.delete(this.id); },
    });
    const canvas = makeEl('canvas');
    let setupBaseCalled = 0;

    function Live2DManager() {}
    Live2DManager.prototype.setLocked = () => {};
    Live2DManager.prototype.setupFloatingButtonsBase = () => {
      setupBaseCalled += 1;
      const box = makeEl('div');
      box.id = 'live2d-floating-buttons';
      elements.set(box.id, box);
      return box;
    };
    Live2DManager.prototype.attachFloatingButtonsDragAndResize = () => {};

    const doc = {
      body: { appendChild(el) { if (el.id) elements.set(el.id, el); } },
      createElement: makeEl,
      getElementById(id) {
        if (id === 'live2d-canvas') return canvas;
        if (id === 'react-chat-window-root') return hasReactRoot ? { id } : null;
        if (id === 'chat-container') return hasLegacyContainer ? { id } : null;
        return elements.get(id) || null;
      },
      querySelectorAll: () => [],
    };
    const win = {
      isViewerMode: false,
      lanlan_config: { model_type: 'live2d' },
      addEventListener() {},
      removeEventListener() {},
    };
    const ctx = { Live2DManager, document: doc, window: win, console: { log() {}, warn() {}, error() {} }, Date, Object };
    vm.createContext(ctx);
    vm.runInContext(live2dSlice, ctx, { filename: 'static/live2d/live2d-ui-buttons.js', timeout: 5000 });

    const mgr = new Live2DManager();
    mgr.isLocked = true;
    mgr._avatarButtonOptions = {};
    mgr.pixi_app = { ticker: { add() {}, remove() {} } };
    mgr.setupHTMLLockIcon({ parent: true });
    const lockCreated = elements.has('live2d-lock-icon');

    mgr.isLocked = true;
    try {
      mgr.setupFloatingButtons({ parent: true });
    } catch (_) {
      // Subsequent ticker/button rendering needs full manager wiring; we only verify the entry gate.
    }
    return { lockCreated, setupBaseCalled, isLockedAfterGate: mgr.isLocked, pointerEvents: canvas.style.pointerEvents };
  }

  const onlyLegacyL2d = runLive2dProbes(false, true);
  assert.equal(onlyLegacyL2d.lockCreated, false, 'Live2D lock icon must NOT mount when only legacy #chat-container exists');
  assert.equal(onlyLegacyL2d.setupBaseCalled, 0, 'Live2D floating buttons must NOT mount when only legacy #chat-container exists');
  assert.equal(onlyLegacyL2d.isLockedAfterGate, false);
  assert.equal(onlyLegacyL2d.pointerEvents, 'auto');

  const withReactL2d = runLive2dProbes(true, false);
  assert.equal(withReactL2d.lockCreated, true, 'Live2D lock icon must mount with #react-chat-window-root');
  assert.equal(withReactL2d.setupBaseCalled, 1, 'Live2D floating buttons must mount with #react-chat-window-root');

  // 2) PNGTuber setupHTMLLockIcon
  const pngSrc = readRepoFile('static/pngtuber-core.js');
  const pngMethodSrc = extractJsMethodBlock(pngSrc, 'setupHTMLLockIcon()');

  function runPngtuberLock(hasReactRoot, hasLegacyContainer) {
    const elements = new Map();
    const makeEl = (tag) => ({
      tagName: tag,
      id: '',
      dataset: {},
      style: {},
      classList: makeClassList(),
      appendChild() {},
      addEventListener() {},
      remove() { if (this.id) elements.delete(this.id); },
    });
    const doc = {
      body: { appendChild(el) { if (el.id) elements.set(el.id, el); } },
      createElement: makeEl,
      getElementById(id) {
        if (id === 'react-chat-window-root') return hasReactRoot ? { id } : null;
        if (id === 'chat-container') return hasLegacyContainer ? { id } : null;
        return elements.get(id) || null;
      },
    };
    const win = { isViewerMode: false, lanlan_config: { model_type: 'pngtuber' }, APP_VERSION: '1' };
    const ctx = {
      isModelManagerPage: () => false,
      document: doc,
      window: win,
      console: { log() {}, warn() {}, error() {} },
      Date,
      Object,
    };
    vm.createContext(ctx);
    vm.runInContext(`class PngHost { ${pngMethodSrc} }\nthis.PngHost = PngHost;`, ctx, {
      filename: 'static/pngtuber-core.js#setupHTMLLockIcon',
      timeout: 5000,
    });

    const host = new ctx.PngHost();
    host.isLocked = true;
    host.image = { style: {} };
    host.updateLockIconPosition = () => {};
    host.setLocked = () => {};
    host.setupHTMLLockIcon();
    return { lockCreated: elements.has('pngtuber-lock-icon'), isLocked: host.isLocked, pointerEvents: host.image.style.pointerEvents };
  }

  const onlyLegacyPng = runPngtuberLock(false, true);
  assert.equal(onlyLegacyPng.lockCreated, false, 'PNGTuber lock icon must NOT mount when only legacy #chat-container exists');
  assert.equal(onlyLegacyPng.isLocked, false);
  assert.equal(onlyLegacyPng.pointerEvents, 'auto');

  const withReactPng = runPngtuberLock(true, false);
  assert.equal(withReactPng.lockCreated, true, 'PNGTuber lock icon must mount with #react-chat-window-root');
});

test('runtime: avatar-drop-intake.js treats React chat surface as chat drop target and ignores artificial legacy #text-input-area/#textInputBox', () => {
  const src = readRepoFile('static/avatar/avatar-drop-intake.js');
  const docListeners = new Map();
  const createdNodes = new Map();

  function makeEl(tag, id = '') {
    const classes = makeClassList();
    const el = {
      tagName: String(tag || 'div').toUpperCase(),
      nodeType: 1,
      id,
      className: '',
      classList: classes,
      style: {},
      children: [],
      offsetWidth: 180,
      offsetHeight: 36,
      textContent: '',
      setAttribute() {},
      appendChild(child) {
        child.parentElement = el;
        this.children.push(child);
        if (child.id) createdNodes.set(child.id, child);
        return child;
      },
      contains(other) {
        let cur = other;
        while (cur) {
          if (cur === el) return true;
          cur = cur.parentElement || null;
        }
        return false;
      },
      querySelector(sel) {
        if (sel === '.avatar-drop-label') {
          return this.children.find((c) => c.className === 'avatar-drop-label') || null;
        }
        return null;
      },
      closest(selectorList) {
        const parts = String(selectorList).split(',').map((s) => s.trim());
        let cur = el;
        while (cur) {
          for (const sel of parts) {
            if (sel.startsWith('#') && cur.id === sel.slice(1)) return cur;
            if (sel.startsWith('.') && cur.classList.contains(sel.slice(1))) return cur;
          }
          cur = cur.parentElement || null;
        }
        return null;
      },
    };
    if (id) createdNodes.set(id, el);
    return el;
  }

  const reactRoot = makeEl('div', 'react-chat-window-root');
  const reactShell = makeEl('div', 'react-chat-window-shell');
  const reactComposer = makeEl('textarea', '');
  reactComposer.classList.add('composer-input');
  reactRoot.appendChild(reactShell);
  reactShell.appendChild(reactComposer);

  const legacyInputArea = makeEl('div', 'text-input-area');
  const legacyTextInputBox = makeEl('textarea', 'textInputBox');
  legacyInputArea.appendChild(legacyTextInputBox);

  const body = makeEl('body');
  const head = makeEl('head');

  const doc = {
    readyState: 'complete',
    body,
    head,
    documentElement: { clientWidth: 1280, clientHeight: 800 },
    createElement: (tag) => makeEl(tag),
    getElementById: (id) => createdNodes.get(id) || null,
    querySelectorAll: () => [],
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };

  const win = {
    innerWidth: 1280,
    innerHeight: 800,
    document: doc,
    avatarReactionBubble: {
      getActiveAvatarBubbleAnchor: () => ({
        type: 'live2d',
        bounds: { left: 100, top: 100, width: 240, height: 320 },
      }),
    },
    setTimeout: () => 1,
    clearTimeout() {},
    requestAnimationFrame: () => 1,
    cancelAnimationFrame() {},
    getComputedStyle: () => ({ display: 'block', visibility: 'visible', opacity: '1' }),
  };
  win.window = win;

  const ctx = {
    window: win,
    document: doc,
    console: { log() {}, warn() {}, error() {} },
    Array,
    Object,
    Number,
    String,
    RegExp,
    Math,
    Date,
    File: class FakeFile {},
    Element: { prototype: { getBoundingClientRect() { return null; } } },
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: 'static/avatar/avatar-drop-intake.js', timeout: 5000 });

  const dragoverHandler = docListeners.get('dragover')[0];
  assert.equal(typeof dragoverHandler, 'function');

  // 1) Dragging files onto React chat composer must yield to React chat (no preventDefault, no avatar overlay).
  let reactPrevented = false;
  dragoverHandler({
    target: reactComposer,
    clientX: 200,
    clientY: 200,
    dataTransfer: { types: ['Files'], files: [{}], dropEffect: '' },
    preventDefault() { reactPrevented = true; },
    stopPropagation() {},
  });
  assert.equal(reactPrevented, false, 'React chat composer drop must yield to chat surface');

  // 2) Dragging files onto an artificial legacy #textInputBox over the avatar hit rect must NOT be swallowed as chat surface.
  let legacyPrevented = false;
  dragoverHandler({
    target: legacyTextInputBox,
    clientX: 200,
    clientY: 200,
    dataTransfer: { types: ['Files'], files: [{}], dropEffect: '' },
    preventDefault() { legacyPrevented = true; },
    stopPropagation() {},
  });
  assert.equal(legacyPrevented, true, 'Artificial legacy #textInputBox must no longer be treated as chat surface');
  const overlay = createdNodes.get('neko-avatar-drop-overlay');
  assert.ok(overlay && overlay.classList.contains('is-visible'), 'Avatar drop overlay must activate over avatar bounds');
});

test('runtime: yui-guide director ensureChatVisible and target resolvers use React chat exclusively without legacy DOM', async () => {
  const perfSrc = readRepoFile('static/tutorial/yui-guide/director/chat-performance.js');
  const coreSrc = readRepoFile('static/tutorial/yui-guide/director/director-core.js');

  const perfMethods = {};
  const queriedIds = [];
  const overlayEl = { id: 'react-chat-window-overlay', hidden: true };
  let ensureBundleCalls = 0;
  const openWindowCalls = [];

  const ns = {
    extendDirector(obj) { Object.assign(perfMethods, obj); },
    resolveGuideLocale: () => 'zh-CN',
    INTRO_GREETING_REPLY_TEXT: '',
    INTRO_GREETING_REPLY_TEXT_KEY: '',
    DEFAULT_SPOTLIGHT_PADDING: 8,
    clamp: (v, lo, hi) => Math.max(lo, Math.min(hi, v)),
    formatGuideDebugText: (_k, t) => t,
    estimateGuideChatStreamDurationMs: () => 0,
  };
  const perfCtx = {
    window: {
      __YuiGuideDirector: ns,
      reactChatWindowHost: {
        ensureBundleLoaded: async () => { ensureBundleCalls += 1; },
        openWindow: (opts) => { openWindowCalls.push(opts); },
      },
    },
    document: {
      getElementById(id) {
        queriedIds.push(id);
        if (id === 'react-chat-window-overlay') return overlayEl;
        return null;
      },
    },
    console: { log() {}, warn() {}, error() {} },
    Object,
    Array,
    Number,
    String,
    Math,
    Date,
    Promise,
  };
  perfCtx.window.window = perfCtx.window;
  vm.createContext(perfCtx);
  vm.runInContext(perfSrc, perfCtx, {
    filename: 'static/tutorial/yui-guide/director/chat-performance.js',
    timeout: 5000,
  });

  const fakeReactInput = { id: 'react-input-target', focusCalls: 0, focus() { this.focusCalls += 1; } };
  const fakeDirector = {
    waitForElement: async (fn) => fn(),
    getChatInputTarget: () => fakeReactInput,
    getChatWindowTarget: () => null,
  };
  const visibleTarget = await perfMethods.ensureChatVisible.call(fakeDirector);
  assert.equal(visibleTarget, fakeReactInput);
  assert.equal(ensureBundleCalls, 1);
  assert.deepEqual(JSON.parse(JSON.stringify(openWindowCalls)), [{ source: 'tutorial' }]);
  assert.equal(overlayEl.hidden, false);
  assert.deepEqual(
    queriedIds,
    ['react-chat-window-overlay'],
    'ensureChatVisible must only touch #react-chat-window-overlay and never query legacy #chat-container/#text-input-area'
  );

  // Extract director-core.js target resolver methods and verify legacy selectors are excluded.
  const introMethod = extractJsMethodBlock(coreSrc, '        isIntroActivationTarget(target) {');
  const inputTargetMethod = extractJsMethodBlock(coreSrc, '        getChatInputTarget() {');
  const capsuleTargetMethod = extractJsMethodBlock(coreSrc, '        getChatCapsuleInputTarget() {');
  const windowTargetMethod = extractJsMethodBlock(coreSrc, '        getChatWindowTarget() {');
  const introActTargetMethod = extractJsMethodBlock(coreSrc, '        getChatIntroActivationTarget() {');

  const coreCtx = {};
  vm.createContext(coreCtx);
  vm.runInContext(
    `class CoreSlice {
      ${introMethod}
      ${inputTargetMethod}
      ${capsuleTargetMethod}
      ${windowTargetMethod}
      ${introActTargetMethod}
      getChatIntroTarget() { return null; }
    }
    this.CoreSlice = CoreSlice;`,
    coreCtx,
    { filename: 'static/tutorial/yui-guide/director/director-core.js#targets', timeout: 5000 }
  );

  const slice = new coreCtx.CoreSlice();
  const makeClosable = (matchedSelector) => ({
    closest: (sel) => (sel === matchedSelector ? {} : null),
  });
  assert.equal(slice.isIntroActivationTarget(makeClosable('#react-chat-window-root .composer-input')), true);
  assert.equal(slice.isIntroActivationTarget(makeClosable('#text-input-area')), false);
  assert.equal(slice.isIntroActivationTarget(makeClosable('#textInputBox')), false);

  const resolvedSelectors = [];
  slice.resolveElement = (sel) => {
    resolvedSelectors.push(sel);
    if (sel === '#text-input-area') {
      return { getBoundingClientRect: () => ({ width: 300, height: 60 }) };
    }
    return null;
  };
  assert.equal(slice.getChatInputTarget(), null);
  assert.equal(slice.getChatCapsuleInputTarget(), null);
  assert.equal(slice.getChatWindowTarget(), null);
  assert.equal(slice.getChatIntroActivationTarget(), null);
  assert.equal(resolvedSelectors.includes('#text-input-area'), false, 'director-core must not query #text-input-area');
});

test('runtime: app-proactive.js _showMemeBubbles uses React host only and never writes to legacy #chatContainer', () => {
  const src = flatDomainScript('static/app/app-proactive.js');
  const appendedReactMessages = [];
  const warnings = [];
  const legacyChatContainer = {
    id: 'chatContainer',
    children: [],
    appendChild(child) { this.children.push(child); },
    scrollTop: 0,
    scrollHeight: 100,
    offsetParent: {},
  };

  const docListeners = new Map();
  const doc = {
    activeElement: null,
    hasFocus: () => true,
    body: { classList: makeClassList(), getAttribute: () => null },
    documentElement: { getAttribute: () => null },
    getElementById(id) {
      if (id === 'chatContainer') return legacyChatContainer;
      return null;
    },
    querySelector: () => null,
    addEventListener(type, fn) {
      if (!docListeners.has(type)) docListeners.set(type, []);
      docListeners.get(type).push(fn);
    },
  };

  const state = {
    dom: { chatContainer: legacyChatContainer },
    proactiveChatEnabled: true,
    proactiveNewsChatEnabled: false,
    proactiveChatInterval: 60,
    proactiveChatBackoffLevel: 0,
    isRecording: false,
  };

  const win = {
    location: { pathname: '/', origin: 'http://localhost:48911' },
    appState: state,
    appConst: {},
    lanlan_config: { lanlan_name: 'Lan' },
    realisticGeminiCurrentTurnId: 'turn-42',
    reactChatWindowHost: null,
    document: doc,
    localStorage: { getItem: () => null, setItem() {}, removeItem() {} },
    navigator: { userAgent: 'node' },
    addEventListener() {},
    removeEventListener() {},
    setTimeout: () => 1,
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
    console: { log() {}, info() {}, debug() {}, warn(...args) { warnings.push(args.join(' ')); }, error() {} },
  };
  win.window = win;

  const ctx = {
    window: win,
    document: doc,
    localStorage: win.localStorage,
    navigator: win.navigator,
    console: win.console,
    setTimeout: win.setTimeout,
    clearTimeout: win.clearTimeout,
    setInterval: win.setInterval,
    clearInterval: win.clearInterval,
    Date,
    Math,
    Object,
    Array,
    String,
    Number,
    Boolean,
    JSON,
    Promise,
    encodeURIComponent,
  };
  ctx.globalThis = ctx;
  vm.createContext(ctx);
  vm.runInContext(src, ctx, { filename: 'static/app/app-proactive.js', timeout: 5000 });

  assert.equal(win.appProactive._createLegacyImageBubble, undefined, '_createLegacyImageBubble must be removed');

  // 1) Without React host, even when artificial #chatContainer exists, no legacy DOM bubble is appended.
  win.appProactive._showMemeBubbles([{ safeUrl: 'https://example.com/cat.png', title: 'Cat' }], 'turn-42');
  assert.equal(legacyChatContainer.children.length, 0, 'Must not append legacy image bubble to #chatContainer');
  assert.ok(
    warnings.some((msg) => msg.includes('reactChatWindowHost not available')),
    'Should warn cleanly when reactChatWindowHost is unavailable'
  );

  // 2) With React host available, memes route through reactChatWindowHost.appendMessage.
  win.reactChatWindowHost = {
    appendMessage(msg) {
      appendedReactMessages.push(msg);
      return msg;
    },
  };
  win.appProactive._showMemeBubbles([{ safeUrl: 'https://example.com/cat.png', title: 'Cat' }], 'turn-42');
  assert.equal(appendedReactMessages.length, 1);
  assert.equal(appendedReactMessages[0].blocks[0].type, 'image');
  assert.match(appendedReactMessages[0].blocks[0].url, /\/api\/meme\/proxy-image\?url=/);
  assert.equal(legacyChatContainer.children.length, 0);
});
