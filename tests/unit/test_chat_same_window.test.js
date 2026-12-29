const { flatDomainScript } = require('../helpers/flat-domain-source.cjs');
// 同窗（桌面端把聊天页叠在形象窗里）时的聊天页。把 chat.html 的聊天窗那部分页面、它引用的
// app-react-chat-window 各脚本和「独立窗口」那段脚本原样放进 jsdom 里跑，用真实的事件驱动；
// 桌面端的接口、时钟和排版尺寸是替身（jsdom 不排版）。
const test = require('node:test');
const assert = require('node:assert/strict');
const { foundationScript } = require('../frontend/foundation-source.cjs');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const { initChatHostInContext } = require(path.join(ROOT, 'static/app-part-test-utils.cjs'));
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8').replace(/\r\n/g, '\n');
const CHAT = read('templates/chat.html');
const PAGE_STYLE = CHAT.match(/<style>([\s\S]*?)<\/style>/)[1];

const BALL = 58;
const VIEW_PAD = 17;

function overlayMarkup() {
  const { document } = new JSDOM(CHAT).window;
  return document.getElementById('react-chat-window-overlay').outerHTML;
}
const OVERLAY = overlayMarkup();

const flush = async () => { for (let i = 0; i < 30; i += 1) await Promise.resolve(); };

// 手动走的时钟：页面里的定时器和动画帧都归它管，测试不用真的等。
function installClock(w) {
  let now = 0;
  let nextId = 1;
  const timers = new Map();
  const add = (fn, delay) => { const id = nextId; nextId += 1; timers.set(id, { at: now + Math.max(0, Number(delay) || 0), fn }); return id; };
  w.setTimeout = add;
  w.clearTimeout = (id) => timers.delete(id);
  const clock = { frameMs: 16, noFrames: false };
  w.requestAnimationFrame = (fn) => add(() => fn(now), clock.noFrames ? Infinity : clock.frameMs);
  w.cancelAnimationFrame = (id) => timers.delete(id);
  const intervals = [];
  w.setInterval = (fn) => { intervals.push(fn); return -intervals.length; };
  w.clearInterval = () => {};
  return Object.assign(clock, {
    add,
    intervals,
    resumeFrames() {
      clock.noFrames = false;
      for (const timer of timers.values()) if (timer.at === Infinity) timer.at = now + clock.frameMs;
    },
    async advance(ms) {
      const end = now + ms;
      await flush();
      for (;;) {
        const due = [...timers.entries()].filter(([, timer]) => timer.at <= end).sort((a, b) => a[1].at - b[1].at || a[0] - b[0])[0];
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

// 桌面端给同窗页面的接口：视图改大小是同步的，页面视口要等 page.deliverViewport() 才跟上。
function installViewApi(w, page) {
  const px = (value) => parseFloat(value) || 0;
  page.view = { x: 600, y: 700, width: 446, height: 74 };
  page.workArea = { x: 0, y: 0, width: 1920, height: 1040 };
  page.fits = [];
  page.dragged = [];
  w.innerWidth = page.view.width;
  w.innerHeight = page.view.height;
  const setView = (next) => {
    const width = Math.min(next.width, page.workArea.width);
    const height = Math.min(next.height, page.workArea.height);
    const x = Math.max(page.workArea.x, Math.min(next.x, page.workArea.x + page.workArea.width - width));
    const y = Math.max(page.workArea.y, Math.min(next.y, page.workArea.y + page.workArea.height - height));
    const before = page.view;
    page.view = { x, y, width, height };
    w.dispatchEvent(new w.CustomEvent('neko:same-window-chat-view-shift', { detail: { dx: before.x - x, dy: before.y - y } }));
  };
  page.setView = setView;
  w.__nekoSameWindowChat = {
    enabled: true,
    getBounds: () => ({ ...page.view }),
    getWorkArea: () => ({ ...page.workArea }),
    cancelInitialMinimized() {
      page.log.push('cancelInitialMinimized');
      w.__NEKO_SAME_WINDOW_CHAT__ = { ...w.__NEKO_SAME_WINDOW_CHAT__, initialMinimized: false };
    },
    prepareExpand() {
      page.log.push('prepareExpand');
      setView({ x: page.view.x, y: page.view.y + page.view.height - 74, width: 446, height: 74 });
    },
    // 拖球：页面自己算好位置，只挪视图、不发平移通知。
    setBounds(bounds) {
      page.dragged.push({ ...bounds });
      page.view = { ...bounds };
    },
    fitMinimized({ reason, extraRects = [] }) {
      page.fits.push(reason);
      const rects = [{ left: px(page.shell.style.left), top: px(page.shell.style.top), width: BALL, height: BALL }, ...extraRects];
      const bubble = page.bubble();
      if (bubble && !bubble.hidden) rects.push(bubble.getBoundingClientRect());
      const left = Math.min(...rects.map((r) => r.left)) - VIEW_PAD;
      const top = Math.min(...rects.map((r) => r.top)) - VIEW_PAD;
      const right = Math.max(...rects.map((r) => r.left + r.width)) + VIEW_PAD;
      const bottom = Math.max(...rects.map((r) => r.top + r.height)) + VIEW_PAD;
      setView({ x: page.view.x + left, y: page.view.y + top, width: right - left, height: bottom - top });
    },
  };
}

// jsdom 不排版：气泡和球的尺寸按行内样式和 page.text（气泡里那段字现在多大）算。
function installLayout(w, page) {
  const px = (value) => parseFloat(value) || 0;
  const sizeOf = (element) => {
    if (element.classList.contains('neko-minimized-message-frame')) {
      const available = px(element.style.getPropertyValue('--message-available-inline-size')) || Infinity;
      return [Math.min(page.text.width, available), px(element.style.height) || page.text.height + 26];
    }
    if (element.classList.contains('message-block-text')) return [page.text.width, page.text.height];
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
  w.Range.prototype.getClientRects = () => [{ left: 0, right: page.text.width, top: 0, width: page.text.width }];
}

// 桌面端藏、亮聊天不给页面任何事件，document.hidden 也不变，只有 isIdleTargetAvailable() 的回答变；
// 页面自己要求的那种（你画我猜藏球）回答还要晚一点才变。例外是加载以后还没亮过：document.hidden 是真，也不出帧。
function installWindowApi(w, page) {
  Object.assign(page, { closed: false, hideAll: false, ballHidden: false, windowCalls: [] });
  let shownOnce = true;
  Object.defineProperty(w.document, 'hidden', { configurable: true, get: () => !shownOnce });
  page.notShownYet = () => { shownOnce = false; page.clock.noFrames = true; };
  page.showFirstTime = () => { shownOnce = true; page.clock.resumeFrames(); };
  const record = (name) => (...args) => page.windowCalls.push([name, ...args]);
  w.nekoChatWindow = {
    getBounds: () => { page.windowCalls.push(['getBounds']); return Promise.resolve({ x: 10, y: 20, width: 446, height: 74 }); },
    setBounds: record('setBounds'),
    getWorkArea: () => Promise.resolve({ x: 0, y: 0, width: 1920, height: 1040 }),
    hide: record('hide'),
    show: record('show'),
    isIdleTargetAvailable: () => !(page.closed || page.hideAll || page.ballHidden || w.document.hidden),
    setCompactChatBallTemporarilyHidden(hidden) {
      page.windowCalls.push(['ballHidden', hidden]);
      page.clock.add(() => { page.ballHidden = hidden; }, 50);
    },
  };
}

// flag：桌面端注入的 __NEKO_SAME_WINDOW_CHAT__；不给就是各开各的窗口。web：网页版首页。
// host: false 时不加载聊天窗脚本（页面脚本出错、window.reactChatWindowHost 不在）。
// adapter: true 时连 app-chat-adapter.js 一起加载：它在页面加载完 100 毫秒后自己打开聊天。
async function createPage(t, { flag = { enabled: true }, web = false, host = true, adapter = false, barrier = null } = {}) {
  const dom = new JSDOM(`<!doctype html><head><style>
      .neko-minimized-message-frame { --message-max-block-size: 280px; }
      .neko-minimized-card { padding: 12px 0; border: 1px solid; }
      .neko-minimized-message-frame button { margin: 0; }
    </style></head><body class="${web ? '' : 'electron-chat-window'}">${OVERLAY}</body>`, {
    url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const w = dom.window;
  t.after(() => w.close());
  if (w.document.readyState !== 'complete') await new Promise((resolve) => w.addEventListener('load', resolve, { once: true }));

  const page = { w, log: [], errors: [], modes: [], text: { width: 200, height: 60 }, observers: [], opened: 0 };
  page.clock = installClock(w);
  page.shell = w.document.getElementById('react-chat-window-shell');
  page.overlay = w.document.getElementById('react-chat-window-overlay');
  page.bubble = () => w.document.querySelector('.neko-minimized-message-frame');
  if (flag && !web) w.__NEKO_SAME_WINDOW_CHAT__ = flag;
  installViewApi(w, page);
  installLayout(w, page);
  if (barrier) w.waitForStorageLocationStartupBarrier = () => barrier;
  w.appState = { lanlan_name: 'Lan', gameRouteStateRevision: 0 };
  w.fetch = (url) => (String(url).includes('/api/game/route/active') && page.activeRoute
    ? Promise.resolve({ ok: true, json: () => Promise.resolve(page.activeRoute) })
    : new Promise(() => {}));
  w.matchMedia = () => ({ matches: true, addEventListener() {}, removeEventListener() {}, addListener() {}, removeListener() {} });
  w.ResizeObserver = class {
    constructor(callback) { this.callback = callback; this.targets = []; page.observers.push(this); }
    observe(target) { this.targets.push(target); }
    unobserve() {}
    disconnect() { this.targets = []; }
  };
  if (!web) installWindowApi(w, page);
  w.NekoChatWindow = { mount: (_root, props) => { page.props = props; page.log.push('mount'); }, unmount() {} };
  for (const level of ['log', 'info', 'warn', 'debug']) w.console[level] = () => {};
  w.console.error = (...args) => page.errors.push(args.map(String).join(' '));
  w.addEventListener('error', (event) => { event.preventDefault(); page.errors.push(String((event.error && event.error.stack) || event.message)); });
  t.after(() => assert.deepEqual(page.errors, []));
  w.addEventListener('react-chat-window:opened', () => { page.opened += 1; });
  w.addEventListener('react-chat-window:chat-surface-mode-change', (event) => page.modes.push(event.detail.mode));

  page.start = async (startOpts = {}) => {
    if (adapter) w.eval(flatDomainScript('static/app/app-chat-adapter.js'));
    if (!web) w.eval(foundationScript('game-route-sync'));
    if (startOpts && startOpts.flushAfterRouteSync) {
      await flush();
    }
    if (host) {
      const vmContext = dom.getInternalVMContext();
      page.parts = initChatHostInContext(vmContext);
    }
    await flush();
  };
  page.open = async (options) => { w.reactChatWindowHost.openWindow(options); await page.clock.advance(0); };
  page.mode = () => w.reactChatWindowHost.getChatSurfaceMode();
  page.setMode = async (mode) => { w.reactChatWindowHost.setChatSurfaceMode(mode); await page.settle(); };
  // 动画、排着的切换、隔帧的收起都走完。
  page.settle = () => page.clock.advance(600);
  page.game = async (action, detail = {}) => {
    w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action, gameType: 'soccer', sessionId: 'A', ...detail } }));
    await page.settle();
  };
  page.deliverViewport = async (view = page.view) => {
    w.innerWidth = view.width;
    w.innerHeight = view.height;
    w.dispatchEvent(new w.Event('resize'));
    await flush();
  };
  page.resizeContent = async (text) => {
    page.text = { ...page.text, ...text };
    const observer = page.observers.find((item) => item.targets.some((target) => target.classList.contains('message-block-text')));
    observer.callback();
    await flush();
  };
  return page;
}

async function openChat(t, options) {
  const page = await createPage(t, options);
  await page.start();
  await page.open();
  await page.settle();
  return page;
}

const isBall = (page) => page.mode() === 'minimized' && page.shell.classList.contains('is-minimized') && !page.overlay.hidden;
const isBar = (page) => page.mode() === 'compact' && !page.shell.classList.contains('is-minimized') && !page.overlay.hidden;

test('a chat that loads while a game is running opens as a ball and unfolds when the game closes', async (t) => {
  for (const opens of [1, 2]) {
    const page = await createPage(t);
    // 页面自己查到的「游戏开着」比第一次打开先到。
    page.activeRoute = { active: true, lanlan_name: 'Lan', game_type: 'soccer', session_id: 'A' };
    await page.start();
    await page.clock.advance(0);
    assert.equal(page.mode(), 'compact', 'nothing is on screen yet, so nothing is folded');
    for (let i = 0; i < opens; i += 1) {
      await page.open({ auto: true });
      await page.clock.advance(100);
    }
    await page.settle();
    assert.ok(page.log.includes('mount'));
    assert.ok(isBall(page), `${opens} automatic opens`);
    await page.game('closed');
    assert.ok(isBar(page));
  }
});

test('a bootstrap route fetch that resolves before gameLeaseBridge loads is replayed on init and folds first auto-open', async (t) => {
  const page = await createPage(t);
  page.activeRoute = { active: true, lanlan_name: 'Lan', game_type: 'soccer', session_id: 'EARLY-1' };
  await page.start({ flushAfterRouteSync: true });
  await page.clock.advance(0);
  await page.open({ auto: true });
  await page.settle();
  assert.ok(page.log.includes('mount'));
  assert.ok(isBall(page), 'early resolved bootstrap route must still fold chat on first auto-open');
  await page.game('closed');
  assert.ok(isBar(page));
});

test('a chat that has not been shown since it loaded is folded once it is, when a game is already running', async (t) => {
  for (const opensFirst of [true, false]) {
    const page = await createPage(t);
    page.notShownYet();
    // 「游戏开着」和聊天第一次打开，谁先到都一样。
    if (!opensFirst) page.activeRoute = { active: true, lanlan_name: 'Lan', game_type: 'soccer', session_id: 'A' };
    await page.start();
    await page.open({ auto: true });
    if (opensFirst) await page.game('opened');
    await page.settle();
    assert.deepEqual(page.modes, [], 'nothing is folded while the chat is out of sight');
    page.showFirstTime();
    await page.settle();
    assert.ok(isBall(page), opensFirst ? 'opened first' : 'game seen first');
    await page.game('closed');
    assert.ok(isBar(page));
  }
});

test('a game that closes before the chat opens leaves the chat open', async (t) => {
  const page = await createPage(t);
  await page.start();
  await page.game('opened');
  await page.game('closed');
  await page.open({ auto: true });
  await page.settle();
  assert.ok(isBar(page));
  assert.deepEqual(page.modes, []);
});

test('a chat reloaded while folded stays a ball through both automatic opens', async (t) => {
  const page = await createPage(t, { flag: { enabled: true, initialMinimized: true }, adapter: true });
  await page.start();
  // 桌面端先打开一次，页面自己的那次随后才到。
  await page.open({ auto: true });
  assert.ok(isBall(page));
  const mounts = page.log.length;
  await page.settle();
  assert.equal(page.log.length, mounts);
  assert.ok(isBall(page), 'the second automatic open must not unfold it');
  assert.deepEqual(page.modes, ['minimized']);
  // 教程、小剧场等主动要求打开的，照常从球放出条。
  await page.open();
  await page.settle();
  assert.ok(isBar(page));
});

test('a chat folded before it was ever shown appears as a ball on its own, and as the bar when asked for', async (t) => {
  for (const [auto, initialMinimized] of [[true, false], [false, false], [true, true], [false, true]]) {
    const page = await createPage(t, { flag: { enabled: true, initialMinimized } });
    await page.start();
    await page.setMode('minimized');
    assert.ok(page.overlay.hidden);
    await page.open({ auto });
    await page.settle();
    assert.ok(page.log.includes('mount'));
    assert.ok(page.w.document.body.classList.contains('react-chat-window-open'));
    assert.ok(auto ? isBall(page) : isBar(page));
    assert.equal(page.opened, 1);
    await page.open({ auto: true });
    await page.settle();
    assert.ok(auto ? isBall(page) : isBar(page), 'the other automatic open changes nothing');
    assert.equal(page.opened, 1);
    await page.setMode('compact');
    await page.open({ auto: true });
    await page.settle();
    assert.ok(isBar(page), 'nor does it fold a chat the user has opened');
  }
});

// 重载前收着：桌面端的视图还是球那么大，也还当它收着。
async function reloadedFoldedPage(t) {
  const page = await createPage(t, { flag: { enabled: true, initialMinimized: true } });
  page.setView({ x: 800, y: 700, width: BALL + 2 * VIEW_PAD, height: BALL + 2 * VIEW_PAD });
  await page.start();
  return page;
}

// 桌面端先撤掉「第一次打开画成球」、撑开视图，再收到换回条的通知；中间不画球，也不再按球缩视图。
function assertOpenedStraightAsBar(page) {
  assert.ok(isBar(page));
  assert.deepEqual(page.modes, ['compact']);
  assert.deepEqual(page.log.filter((entry) => entry !== 'mount'), ['cancelInitialMinimized', 'prepareExpand']);
  assert.deepEqual(page.fits, []);
  assert.equal(page.view.width, 446);
}

test('an explicit open that beats the automatic one is not folded back into the reloaded ball', async (t) => {
  const page = await reloadedFoldedPage(t);
  // 桌面端撑开视图时把条该放哪也交给页面（条按锚点摆，只在 chat.html 的 body 有这个类时生效）。
  page.w.document.body.classList.add('subtitle-web-host');
  const api = page.w.__nekoSameWindowChat;
  const { prepareExpand } = api;
  api.prepareExpand = () => {
    prepareExpand();
    page.w.__nekoDesktopCompactLayout = { surface: { left: 23, top: 8, width: 430, height: 58 } };
  };
  const changes = [];
  page.w.addEventListener('react-chat-window:chat-surface-mode-change', (event) => changes.push({
    previousMode: event.detail.previousMode,
    view: page.view.width,
    barLeft: page.shell.style.getPropertyValue('--compact-surface-left'),
  }));
  await page.open();
  await page.settle();
  assertOpenedStraightAsBar(page);
  assert.deepEqual(changes, [{ previousMode: 'minimized', view: 446, barLeft: '23px' }], 'the view and the bar are in place when the desktop hears about it');
  await page.open({ auto: true });
  await page.settle();
  assertOpenedStraightAsBar(page);
});

test('a theater that opens a reloaded ball before the automatic open keeps its input box', async (t) => {
  const page = await reloadedFoldedPage(t);
  page.w.reactChatWindowHost.setViewProps({
    theaterPresentation: { active: true, phase: 'awaiting_player', history: [], suggestedInputs: [] },
    chatSurfaceMode: 'compact',
    compactChatState: 'input',
  });
  await page.open();
  assert.equal(page.props.compactChatState, 'input');
  await page.settle();
  assertOpenedStraightAsBar(page);
  assert.equal(page.props.compactChatState, 'input');
});

test('a voice message does not keep an explicitly opened chat at the size of the reloaded ball', async (t) => {
  const page = await reloadedFoldedPage(t);
  page.parts.state.audioMessageActive = true;
  assert.equal(page.parts.isAudioMessageActive(), true);
  await page.open();
  await page.settle();
  assertOpenedStraightAsBar(page);
});

test('a theater that starts while the chat is a ball unfolds it, and one click is enough afterwards', async (t) => {
  const page = await openChat(t);
  const { reactChatWindowHost: host } = page.w;
  const theater = { theaterPresentation: { active: true, phase: 'performing', history: [], suggestedInputs: [] }, chatSurfaceMode: 'compact' };
  await page.setMode('minimized');
  host.setViewProps(theater);
  await page.open();
  await page.settle();
  assert.ok(isBar(page));
  assert.equal(page.view.width, 446, 'the view is opened up with it');
  // 轮到用户说话时才收着：剧场先要了输入态再打开，第一次展开就得有输入框。
  await page.setMode('minimized');
  host.setViewProps({ ...theater, compactChatState: 'input' });
  await page.open();
  assert.equal(page.props.compactChatState, 'input');
  await page.settle();
  assert.ok(isBar(page));
  // 收着时剧场结束了，再展开是默认态。
  await page.setMode('minimized');
  host.setViewProps({ ...theater, compactChatState: 'input' });
  host.setViewProps({ theaterPresentation: { ...theater.theaterPresentation, active: false } });
  await page.setMode('compact');
  assert.equal(page.props.compactChatState, 'default');
  // 演着的时候用户收成球，剧场每个字都重新渲染一次。
  await page.setMode('minimized');
  host.setViewProps(theater);
  host.setViewProps(theater);
  assert.ok(isBall(page));
  page.parts.toggleMinimized();
  await page.settle();
  assert.ok(isBar(page));

  // 独立窗口照旧：形态跟着传进来的走。
  const separate = await openChat(t, { flag: { enabled: false } });
  await separate.setMode('minimized');
  separate.w.reactChatWindowHost.setViewProps(theater);
  assert.equal(separate.mode(), 'compact');
});

test('a chat that cannot be mounted stays hidden and can be opened later', async (t) => {
  const page = await createPage(t);
  await page.start();
  await page.setMode('minimized');
  const toasts = [];
  page.parts.showToast = (text) => toasts.push(text);
  const { mountWindow } = page.parts;
  page.parts.mountWindow = () => false;
  await page.open();
  assert.equal(toasts.length, 1);
  assert.ok(page.overlay.hidden);
  assert.equal(page.opened, 0);
  page.parts.mountWindow = mountWindow;
  await page.open();
  await page.settle();
  assert.ok(isBar(page));
});

test('reply options are fetched when the chat first appears, not again each time the ball is opened', async (t) => {
  const page = await createPage(t);
  await page.start();
  let fetches = 0;
  page.parts.state.galgameModeEnabled = true;
  page.parts.waitForAssistantBubblesFlushed = () => Promise.resolve();
  page.parts.fetchPendingIcebreakerGalgameHandoffOrLatest = () => { fetches += 1; };
  await page.setMode('minimized');
  await page.open();
  await page.settle();
  assert.equal(fetches, 1);
  await page.setMode('minimized');
  await page.open();
  await page.settle();
  assert.equal(fetches, 1);
});

test('separate windows still unfold on every open', async (t) => {
  const page = await openChat(t, { flag: { enabled: false } });
  await page.setMode('minimized');
  await page.open({ auto: true });
  await page.settle();
  assert.equal(page.mode(), 'compact');
});

test('the chat is folded two frames after it appears, so the ball lands where the bar drew it', async (t) => {
  const page = await createPage(t);
  await page.start();
  await page.game('opened');
  await page.open({ auto: true });
  await page.clock.advance(16);
  assert.ok(isBar(page), 'first frame');
  await page.clock.advance(16);
  assert.ok(isBall(page), 'second frame');
});

test('a late storage confirmation does not put a folded chat back into bar mode', async (t) => {
  let confirm;
  const page = await createPage(t, { flag: { enabled: true, initialMinimized: true }, barrier: new Promise((resolve) => { confirm = resolve; }) });
  await page.start();
  await page.open({ auto: true });
  confirm();
  await page.settle();
  assert.ok(isBall(page));
  await page.open();
  await page.settle();
  assert.ok(isBar(page));
});

test('one round folds the chat once; what the user does afterwards stays', async (t) => {
  const page = await openChat(t);
  await page.game('opened');
  assert.ok(isBall(page));
  // 用户点开了；断线重连把同一局又报了一遍。
  await page.setMode('compact');
  await page.game('opened');
  assert.ok(isBar(page));
  // 断线期间换了一局：收不到上一局的关闭。
  await page.game('opened', { sessionId: 'B' });
  assert.ok(isBall(page));
  await page.game('closed', { sessionId: 'B' });
  assert.ok(isBar(page));
  // 用户展开后自己又收起来的，关游戏不替他打开。
  await page.game('opened');
  await page.setMode('compact');
  await page.setMode('minimized');
  await page.game('closed');
  assert.ok(isBall(page));
  // 游戏打开前就收着的也一样。
  await page.game('opened');
  await page.game('closed');
  assert.ok(isBall(page));
  assert.deepEqual(page.windowCalls.filter(([name]) => name !== 'getBounds'), [], 'the 83px window path must not touch a hosted view');
});

test('rounds are told apart by route id first, then session id', async (t) => {
  const page = await openChat(t);
  await page.game('opened', { routeInstanceId: 'r1' });
  await page.setMode('compact');
  await page.game('opened', { routeInstanceId: 'r1', sessionId: 'other' });
  assert.ok(isBar(page));
  await page.game('opened', { routeInstanceId: 'r2' });
  assert.ok(isBall(page));
  // 局号读不到时，每次「开着」都算同一局。
  await page.game('closed');
  await page.game('opened', { sessionId: '' });
  await page.setMode('compact');
  await page.game('opened', { sessionId: '' });
  assert.ok(isBar(page));
});

test('a game that opens or closes during the unfold animation is settled afterwards', async (t) => {
  const page = await openChat(t);
  const { w } = page;
  const notice = (action) => w.dispatchEvent(new w.CustomEvent('neko-game-window-state-change', { detail: { action, gameType: 'soccer', sessionId: 'A' } }));
  await page.setMode('minimized');
  w.reactChatWindowHost.setChatSurfaceMode('compact');
  notice('opened');
  assert.equal(w.reactChatWindowHost.getPendingChatSurfaceMode(), 'minimized');
  await page.settle();
  assert.ok(isBall(page));
  await page.game('closed');
  assert.ok(isBar(page));

  // 动画没放完游戏就关了：排着的收起要撤掉。
  await page.setMode('minimized');
  w.reactChatWindowHost.setChatSurfaceMode('compact');
  notice('opened');
  notice('closed');
  await page.settle();
  assert.ok(isBar(page));

  // 排着的收起是用户自己点的：不算我们收的。
  await page.setMode('minimized');
  w.reactChatWindowHost.setChatSurfaceMode('compact');
  w.reactChatWindowHost.setChatSurfaceMode('minimized');
  notice('opened');
  await page.settle();
  await page.game('closed');
  assert.ok(isBall(page));
});

test('a chat that refuses to fold during a voice message is not reopened later', async (t) => {
  const page = await openChat(t);
  page.parts.state.audioMessageActive = true;
  await page.game('opened');
  assert.ok(isBar(page));
  page.parts.state.audioMessageActive = false;
  await page.setMode('minimized');
  await page.game('closed');
  assert.ok(isBall(page), 'that fold was the user\'s own');
});

test('closing a chat the game had folded ends the game\'s claim on it', async (t) => {
  const page = await openChat(t);
  await page.game('opened');
  assert.ok(isBall(page));
  page.w.reactChatWindowHost.closeWindow();
  await page.open();
  await page.settle();
  assert.ok(isBar(page), 'reopened in the same round: not folded again');
  await page.setMode('minimized');
  await page.game('closed');
  assert.ok(isBall(page), 'that fold was the user\'s own');
});

test('a chat the user closed and reopens during a game stays open', async (t) => {
  const page = await openChat(t);
  page.w.reactChatWindowHost.closeWindow();
  await page.game('opened');
  assert.deepEqual(page.modes, [], 'a closed chat is not folded behind the scenes');
  await page.open();
  await page.settle();
  assert.ok(isBar(page));
});

test('a game played while the chat is closed or hidden leaves the bar where it was', async (t) => {
  for (const how of ['closed', 'hideAll']) {
    const page = await openChat(t);
    const view = { ...page.view };
    page[how] = true;
    await page.game('opened');
    await page.game('closed');
    page[how] = false;
    await page.settle();
    assert.deepEqual(page.modes, [], how);
    assert.deepEqual(page.view, view);
    assert.ok(isBar(page));
    // 藏着时打开的那一局里，用户自己打开的不收。
    page[how] = true;
    await page.game('opened', { sessionId: 'B' });
    page[how] = false;
    await page.game('opened', { sessionId: 'B' });
    assert.ok(isBar(page));
  }
});

test('a game that ends while everything is hidden unfolds the chat once it is back', async (t) => {
  const page = await openChat(t);
  await page.game('opened');
  page.hideAll = true;
  await page.game('closed');
  await page.settle();
  assert.ok(isBall(page), 'nothing moves while hidden');
  page.hideAll = false;
  await page.settle();
  assert.ok(isBar(page));

  // 等着的时候又开了一局：还是球，等这一局关了再放开。
  await page.game('opened', { sessionId: 'B' });
  page.hideAll = true;
  await page.game('closed', { sessionId: 'B' });
  await page.game('opened', { sessionId: 'C' });
  page.hideAll = false;
  await page.settle();
  assert.ok(isBall(page));
  await page.game('closed', { sessionId: 'C' });
  assert.ok(isBar(page));
});

test('a chat closed during the game is not unfolded behind the scenes; what happens after reopening is the user\'s', async (t) => {
  const page = await openChat(t);
  await page.game('opened');
  page.closed = true;
  await page.game('closed');
  assert.deepEqual(page.modes, ['minimized']);
  // 桌面端重新打开关掉的聊天时，自己让页面放出条。
  page.closed = false;
  await page.setMode('compact');
  await page.setMode('minimized');
  await page.settle();
  assert.ok(isBall(page));
});

test('drawing guess hides and shows the hosted chat without writing old bounds back', async (t) => {
  for (const sameWindow of [true, false]) {
    const page = await openChat(t, { flag: sameWindow ? { enabled: true } : { enabled: false } });
    page.windowCalls.length = 0;
    await page.game('opened', { gameType: 'drawing_guess' });
    await page.game('closed', { gameType: 'drawing_guess' });
    const expected = [['ballHidden', true], ['getBounds'], ['hide'], ['ballHidden', false], ['show']];
    if (!sameWindow) expected.push(['setBounds', 10, 20, 446, 74]);
    assert.deepEqual(page.windowCalls, expected);
    assert.ok(isBar(page));
  }
});

test('a chat folded by a game whose close was lost unfolds after the drawing-guess round that followed', async (t) => {
  const page = await openChat(t);
  await page.game('opened');
  assert.ok(isBall(page));
  await page.game('opened', { gameType: 'drawing_guess', sessionId: 'B' });
  await page.game('closed', { gameType: 'drawing_guess', sessionId: 'B' });
  assert.ok(isBar(page));
  // 那一局的记录也清了：同一个局号再开，照样收。
  await page.game('opened');
  assert.ok(isBall(page));
});

test('a drawing-guess round whose close was lost does not keep the chat hidden through the next game', async (t) => {
  const page = await openChat(t);
  page.windowCalls.length = 0;
  await page.game('opened', { gameType: 'drawing_guess' });
  await page.game('opened', { sessionId: 'B' });
  assert.deepEqual(page.windowCalls.slice(-2), [['ballHidden', false], ['show']]);
  assert.ok(isBall(page));
  await page.game('closed', { sessionId: 'B' });
  assert.ok(isBar(page));

  // 你画我猜还没来得及把聊天藏起来就换了游戏：之后不能再去藏。
  const quick = await openChat(t);
  quick.windowCalls.length = 0;
  for (const detail of [{ gameType: 'drawing_guess', sessionId: 'A' }, { gameType: 'soccer', sessionId: 'B' }]) {
    quick.w.dispatchEvent(new quick.w.CustomEvent('neko-game-window-state-change', { detail: { action: 'opened', ...detail } }));
  }
  await quick.settle();
  assert.ok(!quick.windowCalls.some(([name]) => name === 'hide'));
  assert.ok(isBall(quick));

  // 聊天本来就关着：不去亮它，也不收。
  const closed = await openChat(t);
  closed.windowCalls.length = 0;
  closed.closed = true;
  await closed.game('opened', { gameType: 'drawing_guess' });
  await closed.game('opened', { sessionId: 'B' });
  await closed.game('closed', { sessionId: 'B' });
  assert.deepEqual(closed.windowCalls.filter(([name]) => name !== 'getBounds'), [], 'nor is the ball marked as hidden');
  assert.deepEqual(closed.modes, []);
});

test('a chat opened while drawing guess hides it is not folded', async (t) => {
  const page = await createPage(t);
  await page.start();
  await page.game('opened', { gameType: 'drawing_guess' });
  await page.open({ auto: true });
  await page.settle();
  assert.equal(page.mode(), 'compact');
});

test('separate windows keep their own game path, also when the desktop says same-window is off', async (t) => {
  for (const flag of [null, { enabled: false }]) {
    const page = await openChat(t, { flag });
    page.windowCalls.length = 0;
    await page.game('opened');
    assert.deepEqual(page.windowCalls[0], ['getBounds']);
    assert.ok(!page.modes.includes('minimized'));
  }
});

test('game notices are harmless when the chat scripts did not load', async (t) => {
  const page = await createPage(t, { host: false });
  await page.start();
  await page.game('opened');
  await page.game('closed');
  assert.deepEqual(page.windowCalls, []);
});

test('the page neither stretches nor snaps back a hosted view', async (t) => {
  for (const sameWindow of [true, false]) {
    const page = await openChat(t, { flag: { enabled: sameWindow } });
    page.windowCalls.length = 0;
    const before = page.clock.intervals.length;
    page.w.dispatchEvent(new page.w.CustomEvent('react-chat-window:galgame-mode-change', { detail: { enabled: true } }));
    await page.settle();
    assert.equal(page.windowCalls.some(([name]) => name === 'setBounds'), !sameWindow, 'the bar must not be stretched to 385px');
    assert.equal(page.clock.intervals.length, before);
    assert.equal(page.clock.intervals.some((fn) => String(fn).includes('checkBoundsAndSnap')), !sameWindow);
  }
});

test('a late viewport does not push the hosted ball', async (t) => {
  const page = await openChat(t);
  await page.setMode('minimized');
  // 视图刚为气泡撑大、球在 (150, 180)，92×92 的旧尺寸这时才到。
  page.shell.style.left = '150px';
  page.shell.style.top = '180px';
  await page.deliverViewport({ width: 92, height: 92 });
  assert.deepEqual([page.shell.style.left, page.shell.style.top], ['150px', '180px']);

  const web = await openChat(t, { web: true });
  await web.setMode('minimized');
  web.shell.style.left = '150px';
  web.shell.style.top = '180px';
  await web.deliverViewport({ width: 92, height: 92 });
  assert.deepEqual([web.shell.style.left, web.shell.style.top], ['34px', '34px'], 'on the web the ball is kept inside the page');
});

test('dragging the ball keeps the size the view has now', async (t) => {
  const page = await openChat(t);
  await page.setMode('minimized');
  page.view = { x: 800, y: 600, width: 234, height: 160 };
  const mouse = (type, screenX, screenY) => new page.w.MouseEvent(type, {
    bubbles: true, button: 0, buttons: type === 'mouseup' ? 0 : 1,
    clientX: 30, clientY: 30, screenX, screenY,
  });
  page.w.document.getElementById('react-chat-window-drag-handle').dispatchEvent(mouse('mousedown', 830, 630));
  // 气泡收完，视图缩回只包着球；原点没变，所以没有平移通知。
  page.view = { x: 800, y: 600, width: 92, height: 92 };
  page.w.document.dispatchEvent(mouse('mousemove', 850, 640));
  assert.deepEqual(page.dragged, [{ x: 820, y: 610, width: 92, height: 92 }]);
  page.w.document.dispatchEvent(mouse('mouseup', 850, 640));
});

// ---------------------------------------------------------------- 气泡

async function openBubble(t, { text = { width: 200, height: 60 }, workArea = null, ballY = 700, web = false } = {}) {
  return openBubbleOn(await openChat(t, { web }), { text, workArea, ballY, web });
}

async function openBubbleOn(page, { text = { width: 200, height: 60 }, workArea = null, ballY = 700, web = false } = {}) {
  await page.setMode('minimized');
  if (workArea) page.workArea = workArea;
  if (web) {
    page.shell.style.left = '600px';
    page.shell.style.top = '600px';
    page.view = { x: 0, y: 0, width: 1280, height: 720 };
  } else {
    // 视图只包着球。
    page.shell.style.left = `${VIEW_PAD}px`;
    page.shell.style.top = `${VIEW_PAD}px`;
    page.view = { x: 800, y: ballY, width: BALL + 2 * VIEW_PAD, height: BALL + 2 * VIEW_PAD };
  }
  await page.deliverViewport();
  page.text = text;
  page.fits.length = 0;
  page.parts.handleMinimizedChatMessageChange({ key: 'reply-1', text: 'hello' });
  const handle = page.w.document.getElementById('react-chat-window-drag-handle');
  const pointer = (type, init = {}) => Object.assign(new page.w.Event(type, { bubbles: type === 'pointermove' }), { pointerId: 1, pointerType: 'mouse', buttons: 0, ...init });
  // 球刚出现在鼠标底下不弹气泡，鼠标真的动过才算。
  handle.dispatchEvent(pointer('pointermove', { movementX: 1 }));
  page.hover = async () => { handle.dispatchEvent(pointer('pointerenter')); await flush(); };
  await page.hover();
  // 视口一次次跟上，直到不再动。
  page.quiet = async () => {
    for (let i = 0; i < 4; i += 1) await page.deliverViewport();
    page.fits.length = 0;
  };
  page.isOpen = () => page.bubble().hasAttribute('data-preview-open');
  page.bubbleSize = () => [page.bubble().offsetWidth, page.bubble().offsetHeight];
  page.bubbleOnScreen = () => [page.view.x + parseFloat(page.bubble().style.left), page.view.y + parseFloat(page.bubble().style.top)];
  return page;
}

test('the bubble opens once the viewport has caught up, then the view is tightened', async (t) => {
  const page = await openBubble(t);
  assert.deepEqual(page.fits, ['preview-room']);
  assert.equal(page.isOpen(), false);
  assert.ok(page.bubble().hidden, 'not placed yet, so it does not count towards the view');
  // 只有一边跟上的不算。
  await page.deliverViewport({ width: page.view.width, height: 92 });
  await page.deliverViewport({ width: 92, height: page.view.height });
  assert.equal(page.isOpen(), false);
  await page.deliverViewport();
  assert.equal(page.isOpen(), true);
  assert.deepEqual(page.fits, ['preview-room', 'preview-open'], 'marking the reply as read does not lay it out again');
  assert.deepEqual(page.bubbleSize(), [200, 86]);
  const place = page.bubbleOnScreen();
  await page.quiet();
  assert.deepEqual(page.bubbleOnScreen(), place, 'tightening the view does not move the bubble on screen');
  assert.ok(page.view.height < 324, 'the view only covers the ball and the bubble');
  await page.resizeContent({});
  assert.deepEqual(page.fits, [], 'same size: the view is not opened up for nothing');
});

test('a short message over a ball near the top asks for no room outside the work area', async (t) => {
  for (const ballY of [150, 760]) {
    const page = await openChat(t);
    const rooms = [];
    const fit = page.w.__nekoSameWindowChat.fitMinimized;
    page.w.__nekoSameWindowChat.fitMinimized = (options) => {
      for (const rect of options.extraRects || []) rooms.push({ top: page.view.y + rect.top, bottom: page.view.y + rect.top + rect.height });
      return fit(options);
    };
    await openBubbleOn(page, { text: { width: 200, height: 26 }, ballY });
    const ballTop = ballY + VIEW_PAD;
    assert.equal(rooms.length, 1);
    assert.ok(rooms[0].bottom < ballTop + BALL / 2, 'above the ball: the message fits there');
    assert.ok(rooms[0].top >= page.workArea.y, JSON.stringify(rooms));
    assert.ok(rooms[0].bottom - rooms[0].top >= 26 + 28, 'and still holds the bubble');
  }
});

test('a short message goes above the ball as soon as it fits there', async (t) => {
  for (let ballY = 30; ballY <= 130; ballY += 5) {
    const page = await openChat(t);
    let room = null;
    const fit = page.w.__nekoSameWindowChat.fitMinimized;
    page.w.__nekoSameWindowChat.fitMinimized = (options) => {
      if (options.reason === 'preview-room') room = page.view.y + options.extraRects[0].top;
      return fit(options);
    };
    await openBubbleOn(page, { text: { width: 200, height: 26 }, ballY });
    await page.quiet();
    assert.equal(page.isOpen(), true);
    const ball = page.parts.getMinimizedBallAnchorRect(page.w.document.getElementById('react-chat-window-drag-handle'));
    const free = page.view.y + ball.top - page.workArea.y - 16;      // 8 px of air on either side
    const side = free >= parseFloat(page.bubble().style.height) ? 'above' : 'below';
    assert.equal(page.bubble().dataset.previewSide, side, `ball at ${ballY}, ${free} px free`);
    assert.equal(room < ballY + VIEW_PAD ? 'above' : 'below', side, `room for a ball at ${ballY}`);
  }
});

test('the bubble still opens at the 150ms safety fallback when the viewport never reports, whatever the refresh rate', async (t) => {
  for (const frameMs of [16, 4]) {
    const page = await openChat(t);
    page.clock.frameMs = frameMs;
    const bubble = await openBubbleOn(page);
    await bubble.clock.advance(140);
    assert.equal(bubble.isOpen(), false, `${frameMs} ms per frame must not open early before 150ms fallback`);
    await bubble.clock.advance(10);
    assert.equal(bubble.isOpen(), true);
  }
});

test('a bubble placed at the 150ms fallback uses authoritative bounds without squishing or re-laying out', async (t) => {
  const page = await openBubble(t, { text: { width: 200, height: 200 } });
  const room = { ...page.view };
  await page.clock.advance(150);
  assert.equal(page.isOpen(), true);
  assert.deepEqual(page.bubbleSize(), [200, 226], 'placed from authoritative DIP bounds, never squished against stale 92x92 viewport');
  page.fits.length = 0;
  await page.deliverViewport(room);
  assert.deepEqual(page.fits, [], 'late viewport triggers zero redundant re-layouts');
  for (let i = 0; i < 4; i += 1) await page.deliverViewport();
  assert.deepEqual(page.fits, [], 'subsequent viewport updates trigger zero redundant re-layouts');
  assert.deepEqual(page.bubbleSize(), [200, 226]);

  // 视口一直跟不上：按权威 bounds 一次摆好，不来回重摆。
  const stuck = await openBubble(t, { text: { width: 200, height: 200 } });
  for (let i = 0; i < 6; i += 1) {
    await stuck.clock.advance(150);
    await stuck.deliverViewport({ width: 92, height: 92 });
  }
  assert.equal(stuck.fits.filter((reason) => reason === 'preview-room').length, 1);
});

test('a bubble that was never placed does not open the view up when the viewport arrives late', async (t) => {
  const page = await openBubble(t, { text: { width: 200, height: 200 } });
  assert.deepEqual(page.fits, ['preview-room']);
  // 等视口期间球没了：到时间不摆，也不欠一次补摆。
  page.parts.minimized = false;
  await page.clock.advance(150);
  page.parts.minimized = true;
  assert.equal(page.isOpen(), false);
  page.fits.length = 0;
  const view = { ...page.view };
  await page.deliverViewport({ width: 400, height: 400 });
  assert.deepEqual(page.fits, []);
  assert.deepEqual(page.view, view);

  // 兜底打开以后又关掉的也一样。
  const closed = await openBubble(t, { text: { width: 200, height: 200 } });
  await closed.clock.advance(150);
  assert.equal(closed.isOpen(), true);
  closed.w.dispatchEvent(new closed.w.KeyboardEvent('keydown', { key: 'Escape' }));
  await closed.clock.advance(1000);
  assert.equal(closed.isOpen(), false);
  closed.fits.length = 0;
  await closed.deliverViewport({ width: 400, height: 400 });
  assert.deepEqual(closed.fits, []);
});

test('a viewport that caught up via documentElement ResizeObserver opens the bubble without window.resize', async (t) => {
  const page = await openBubble(t);
  page.w.innerWidth = page.view.width;
  page.w.innerHeight = page.view.height;
  // 不再用 rAF 轮询视口，只靠 ResizeObserver / resize 事件驱动。
  await page.clock.advance(16);
  assert.equal(page.isOpen(), false);
  const rootObserver = page.observers.find((item) => item.targets.includes(page.w.document.documentElement));
  assert.ok(rootObserver, 'expected ResizeObserver on document.documentElement');
  rootObserver.callback();
  await flush();
  assert.equal(page.isOpen(), true);
  assert.deepEqual(page.bubbleSize(), [200, 86]);
  page.fits.length = 0;
  await page.deliverViewport();
  assert.deepEqual(page.fits, [], 'it was placed right, the tightened size needs no second go');
});

test('moving back onto the ball leaves an open bubble where it is', async (t) => {
  const page = await openBubble(t, { text: { width: 200, height: 400 }, workArea: { x: 0, y: 0, width: 1280, height: 400 }, ballY: 160 });
  await page.quiet();
  const before = [page.bubbleSize(), page.bubbleOnScreen(), page.view];
  await page.hover();
  assert.deepEqual(page.fits, []);
  await page.quiet();
  assert.deepEqual([page.bubbleSize(), page.bubbleOnScreen(), page.view], before);
});

test('a new reply lays the open bubble out once', async (t) => {
  const page = await openBubble(t);
  await page.quiet();
  page.text = { width: 200, height: 120 };
  page.parts.handleMinimizedChatMessageChange({ key: 'reply-2', text: 'a longer one' });
  assert.deepEqual(page.fits, ['preview-room']);
  await page.deliverViewport();
  assert.deepEqual(page.fits, ['preview-room', 'preview-update']);
  assert.deepEqual(page.bubbleSize(), [200, 146]);
});

test('room for the bubble is made on the roomier side when neither side fits', async (t) => {
  // 球上方 300、下方 200，气泡想要 280。
  const page = await openBubble(t, { text: { width: 200, height: 400 }, workArea: { x: 0, y: 0, width: 1280, height: 558 }, ballY: 283 });
  await page.quiet();
  const [, height] = page.bubbleSize();
  const [, top] = page.bubbleOnScreen();
  assert.equal(height, 280);
  assert.ok(top + height <= 300, 'above the ball');
});

test('an open bubble goes away when the desktop hides the chat', async (t) => {
  const page = await openBubble(t);
  await page.quiet();
  await page.clock.advance(2000);
  assert.equal(page.isOpen(), true, 'it stays while the chat is on screen');
  page.hideAll = true;
  await page.clock.advance(600);
  assert.equal(page.isOpen(), false);
  assert.equal(page.bubble().hidden, true);
  assert.equal(page.view.width, BALL + 2 * VIEW_PAD, 'the view only covers the ball again');
});

test('on the web the bubble follows its content and the window at once', async (t) => {
  const page = await openBubble(t, { web: true });
  assert.equal(page.isOpen(), true);
  assert.deepEqual(page.bubbleSize(), [200, 86]);
  await page.resizeContent({ height: 120 });
  assert.deepEqual(page.bubbleSize(), [200, 146]);
  await page.deliverViewport({ width: 1280, height: 120 });
  assert.ok(page.bubbleSize()[1] < 146, 'squeezed with the window');
});

test('an open bubble makes room before it grows, and is re-centred when only its width changes', async (t) => {
  const page = await openBubble(t);
  await page.quiet();
  await page.resizeContent({ height: 120 });
  assert.deepEqual(page.fits, ['preview-room']);
  await page.resizeContent({ height: 120 });
  assert.deepEqual(page.fits, ['preview-room'], 'already waiting for the viewport');
  await page.deliverViewport();
  assert.deepEqual(page.bubbleSize(), [200, 146]);
  assert.deepEqual(page.fits, ['preview-room', 'preview-layout']);
  await page.deliverViewport();

  // 字体晚到，一行字变宽了、高度没变。
  const [left] = page.bubbleOnScreen();
  await page.resizeContent({ width: 240 });
  await page.deliverViewport();
  assert.equal(page.bubbleOnScreen()[0], left - 20);
  await page.deliverViewport();
  page.fits.length = 0;
  await page.resizeContent({});
  assert.deepEqual(page.fits, [], 'placed at its new width, nothing left to do');
});

test('the resize left over from tightening the view is not mistaken for the room being ready', async (t) => {
  const page = await openBubble(t);
  await page.quiet();
  await page.resizeContent({ height: 90 });
  await page.deliverViewport();
  assert.deepEqual(page.bubbleSize(), [200, 116]);
  const tightened = { ...page.view };
  // 收紧的尺寸还没送到，内容就变高了。
  await page.resizeContent({ height: 200 });
  await page.deliverViewport(tightened);
  assert.deepEqual(page.bubbleSize(), [200, 116], 'not placed against the small viewport');
  await page.deliverViewport();
  assert.deepEqual(page.bubbleSize(), [200, 226]);
});

test('a bubble that is capped or squeezed by a short screen is not placed again for nothing', async (t) => {
  const capped = await openBubble(t, { text: { width: 200, height: 400 } });
  await capped.quiet();
  assert.deepEqual(capped.bubbleSize(), [200, 280]);
  const copy = capped.bubble().querySelector('.message-block-text').parentElement;
  Object.defineProperty(copy, 'scrollHeight', { value: 900 });
  await capped.resizeContent({ height: 900 });
  assert.deepEqual(capped.fits, []);
  assert.ok(capped.bubble().hasAttribute('data-copy-overflow'), 'the fade at the end still follows the text');

  const short = await openBubble(t, { text: { width: 200, height: 400 }, workArea: { x: 0, y: 0, width: 1280, height: 400 }, ballY: 160 });
  await short.quiet();
  const [, height] = short.bubbleSize();
  assert.ok(height >= 72 && height < 280, `squeezed to ${height}px`);
  await short.resizeContent({});
  assert.deepEqual(short.fits, []);
});

// ---------------------------------------------------------------- 样式

test('heights meant for a chat with its own window do not apply to a hosted view', () => {
  const { document } = new JSDOM(`<!doctype html><head><style>${PAGE_STYLE}</style></head>
    <body class="electron-chat-window galgame-mode-enabled composer-has-attachments">${OVERLAY}</body>`).window;
  const shell = document.getElementById('react-chat-window-shell');
  shell.insertAdjacentHTML('beforeend', `<div class="composer-galgame-slot is-open"></div><div class="composer-attachment-card"></div>
    <div class="full-visit-bar"><i></i></div><textarea class="composer-input"></textarea>`);
  const rules = [...document.styleSheets[0].cssRules]
    .flatMap((rule) => (rule.selectorText ? [rule] : [...(rule.cssRules || [])]))
    .filter((rule) => /galgame-mode-enabled|composer-has-attachments/.test(rule.selectorText || ''));
  const applied = () => rules.filter((rule) => document.querySelector(rule.selectorText));
  assert.equal(rules.length, 12);
  assert.equal(applied().length, rules.length, 'a separate window keeps every one of them');
  document.body.classList.add('neko-same-window-chat');
  assert.deepEqual(applied().map((rule) => rule.selectorText), []);
  // 权重不能变：桌面端收起独立窗口时，靠比这几条高一级的选择器把高度清掉。
  for (const { selectorText } of rules) assert.match(selectorText, /^body[.\w-]+:where\(:not\(\.neko-same-window-chat\)\)(?: #react-chat-window-shell(?![.:[])|$)/);
});
