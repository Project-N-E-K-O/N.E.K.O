// 同窗（桌面端把聊天页叠在形象窗里）时的聊天页。把 chat.html 的聊天窗那部分页面、它引用的
// app-react-chat-window 各脚本和「独立窗口」那段脚本原样放进 jsdom 里跑，用真实的事件驱动；
// 桌面端的接口、时钟和排版尺寸是替身（jsdom 不排版）。
const test = require('node:test');
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { createRequire } = require('node:module');

const ROOT = path.resolve(__dirname, '../..');
const { JSDOM } = createRequire(path.join(ROOT, 'frontend/react-neko-chat/package.json'))('jsdom');
const read = (file) => fs.readFileSync(path.join(ROOT, file), 'utf8').replace(/\r\n/g, '\n');
const CHAT = read('templates/chat.html');
const SURFACE_SCRIPTS = [...CHAT.matchAll(/<script src="\/(static\/app\/app-react-chat-window\/[^"?]+)/g)].map((match) => match[1]);
// {{ }} 只出现在这几段之外。
const STANDALONE_SCRIPT = [...CHAT.matchAll(/<script>([\s\S]*?)<\/script>/g)]
  .map((match) => match[1])
  .find((script) => script.includes('neko-game-window-state-change'));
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
  w.requestAnimationFrame = (fn) => add(() => fn(now), 16);
  w.cancelAnimationFrame = (id) => timers.delete(id);
  const intervals = [];
  w.setInterval = (fn) => { intervals.push(fn); return -intervals.length; };
  w.clearInterval = () => {};
  return {
    intervals,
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
  };
}

// 桌面端给同窗页面的接口：视图改大小是同步的，页面视口要等 page.deliverViewport() 才跟上。
function installViewApi(w, page) {
  const px = (value) => parseFloat(value) || 0;
  page.view = { x: 600, y: 700, width: 446, height: 74 };
  page.workArea = { x: 0, y: 0, width: 1920, height: 1040 };
  page.fits = [];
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
    prepareExpand() { page.log.push('prepareExpand'); },
    fitMinimized({ reason, extraRects = [] }) {
      page.fits.push(reason);
      const rects = [{ left: px(page.shell.style.left), top: px(page.shell.style.top), width: BALL, height: BALL }, ...extraRects];
      const bubble = page.bubble();
      if (bubble && !bubble.hidden && bubble.hasAttribute('data-preview-open')) rects.push(bubble.getBoundingClientRect());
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
  w.Range.prototype.getClientRects = () => [{ left: 0, right: page.text.width, top: 0, width: page.text.width }];
}

// flag：桌面端注入的 __NEKO_SAME_WINDOW_CHAT__；不给就是各开各的窗口。
// host: false 时不加载聊天窗脚本（页面脚本出错、window.reactChatWindowHost 不在）。
// adapter: true 时连 app-chat-adapter.js 一起加载：它在页面加载完 100 毫秒后自己打开聊天。
async function createPage(t, { flag = { enabled: true }, host = true, adapter = false, barrier = null } = {}) {
  const dom = new JSDOM(`<!doctype html><head><style>
      .neko-minimized-message-frame { padding: 12px 0; border: 1px solid; --message-max-block-size: 280px; }
      .neko-minimized-message-frame button { margin: 0; }
    </style></head><body class="electron-chat-window">${OVERLAY}</body>`, {
    url: 'http://127.0.0.1:48911/chat', runScripts: 'outside-only', pretendToBeVisual: true,
  });
  const w = dom.window;
  t.after(() => w.close());
  if (w.document.readyState !== 'complete') await new Promise((resolve) => w.addEventListener('load', resolve, { once: true }));

  const page = { w, log: [], errors: [], modes: [], text: { width: 200, height: 60 }, observers: [], windowCalls: [] };
  page.clock = installClock(w);
  page.shell = w.document.getElementById('react-chat-window-shell');
  page.overlay = w.document.getElementById('react-chat-window-overlay');
  page.bubble = () => w.document.querySelector('.neko-minimized-message-frame');
  if (flag) w.__NEKO_SAME_WINDOW_CHAT__ = flag;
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
  w.nekoChatWindow = {
    getBounds: () => { page.windowCalls.push(['getBounds']); return Promise.resolve({ x: 10, y: 20, width: 446, height: 74 }); },
    setBounds: (...args) => page.windowCalls.push(['setBounds', ...args]),
    getWorkArea: () => Promise.resolve({ x: 0, y: 0, width: 1920, height: 1040 }),
    hide: () => page.windowCalls.push(['hide']),
    show: () => page.windowCalls.push(['show']),
    isIdleTargetAvailable: () => true,
    setCompactChatBallTemporarilyHidden: (hidden) => page.windowCalls.push(['ballHidden', hidden]),
  };
  w.NekoChatWindow = { mount: (_root, props) => { page.props = props; page.log.push('mount'); }, unmount() {} };
  for (const level of ['log', 'info', 'warn', 'debug']) w.console[level] = () => {};
  w.console.error = (...args) => page.errors.push(args.map(String).join(' '));
  w.addEventListener('error', (event) => { event.preventDefault(); page.errors.push(String((event.error && event.error.stack) || event.message)); });
  t.after(() => assert.deepEqual(page.errors, []));
  w.addEventListener('react-chat-window:chat-surface-mode-change', (event) => page.modes.push(event.detail.mode));

  // 最后一个脚本会删掉内部对象，这里先留一份：测试要用它送气泡内容。
  page.parts = w.__appReactChatWindowParts = {};
  page.start = async () => {
    if (adapter) w.eval(read('static/app/app-chat-adapter.js'));
    if (host) for (const file of SURFACE_SCRIPTS) w.eval(read(file));
    w.eval(STANDALONE_SCRIPT);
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

test('opening a chat that was folded before it was ever shown mounts and shows it', async (t) => {
  const page = await createPage(t);
  await page.start();
  await page.setMode('minimized');
  assert.ok(page.overlay.hidden);
  await page.open({ auto: true });
  await page.settle();
  assert.ok(page.log.includes('mount'));
  assert.ok(isBar(page));
  assert.ok(page.w.document.body.classList.contains('react-chat-window-open'));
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
});

// ---------------------------------------------------------------- 气泡

async function openBubble(t, { text = { width: 200, height: 60 }, workArea = null, ballY = 700 } = {}) {
  const page = await openChat(t);
  await page.setMode('minimized');
  if (workArea) page.workArea = workArea;
  // 视图只包着球。
  page.shell.style.left = `${VIEW_PAD}px`;
  page.shell.style.top = `${VIEW_PAD}px`;
  page.view = { x: 800, y: ballY, width: BALL + 2 * VIEW_PAD, height: BALL + 2 * VIEW_PAD };
  await page.deliverViewport();
  page.text = text;
  page.fits.length = 0;
  page.parts.handleMinimizedChatMessageChange({ key: 'reply-1', text: 'hello' });
  const handle = page.w.document.getElementById('react-chat-window-drag-handle');
  const pointer = (type, init = {}) => Object.assign(new page.w.Event(type, { bubbles: type === 'pointermove' }), { pointerId: 1, pointerType: 'mouse', buttons: 0, ...init });
  // 球刚出现在鼠标底下不弹气泡，鼠标真的动过才算。
  handle.dispatchEvent(pointer('pointermove', { movementX: 1 }));
  handle.dispatchEvent(pointer('pointerenter'));
  await flush();
  // 打开时会把这条消息标成已读，气泡跟着再摆一次；视口一次次跟上，直到不再动。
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
  await page.deliverViewport();
  assert.equal(page.isOpen(), true);
  assert.equal(page.fits[1], 'preview-open');
  assert.deepEqual(page.bubbleSize(), [200, 86]);
  const place = page.bubbleOnScreen();
  await page.quiet();
  assert.deepEqual(page.bubbleOnScreen(), place, 'tightening the view does not move the bubble on screen');
  assert.ok(page.view.height < 324, 'the view only covers the ball and the bubble');
  await page.resizeContent({});
  assert.deepEqual(page.fits, [], 'same size: the view is not opened up for nothing');
});

test('the bubble still opens when the viewport never reports', async (t) => {
  const page = await openBubble(t);
  await page.clock.advance(16 * 5);
  assert.equal(page.isOpen(), false);
  await page.clock.advance(16 * 2);
  assert.equal(page.isOpen(), true);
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
  await capped.resizeContent({ height: 900 });
  assert.deepEqual(capped.fits, []);

  const short = await openBubble(t, { text: { width: 200, height: 400 }, workArea: { x: 0, y: 0, width: 1280, height: 400 }, ballY: 160 });
  await short.quiet();
  const [, height] = short.bubbleSize();
  assert.ok(height >= 72 && height < 280, `squeezed to ${height}px`);
  await short.resizeContent({});
  assert.deepEqual(short.fits, []);
});

// ---------------------------------------------------------------- 样式

test('heights reserved for the open chat do not apply once it is a ball', () => {
  const { document } = new JSDOM(`<!doctype html><head><style>${PAGE_STYLE}</style></head>
    <body class="electron-chat-window galgame-mode-enabled composer-has-attachments">${OVERLAY}</body>`).window;
  const shell = document.getElementById('react-chat-window-shell');
  const count = (selector, pattern) => (selector.match(pattern) || []).length;
  // 生效的那条：先比 id 数、再比 class 数、再比先后（媒体查询里的当作生效）。这几条在源码里都带 !important，
  // jsdom 读不出来，下面另外按文字核对收起后的那条。
  const minHeight = (element) => {
    const rules = [...document.styleSheets[0].cssRules].flatMap((rule) => (rule.selectorText ? [rule] : [...(rule.cssRules || [])]));
    const matched = rules.filter((rule) => rule.style && rule.style.getPropertyValue('min-height') && element.matches(rule.selectorText));
    matched.sort((a, b) => count(a.selectorText, /#[\w-]+/g) - count(b.selectorText, /#[\w-]+/g)
      || count(a.selectorText, /\.[\w-]+/g) - count(b.selectorText, /\.[\w-]+/g));
    return matched.length ? matched.at(-1).style.getPropertyValue('min-height') : null;
  };
  assert.match(PAGE_STYLE, /body:has\(#react-chat-window-shell\.is-minimized\) \{\s*min-height: 0 !important;/);
  const states = ['galgame-mode-enabled', 'composer-has-attachments'];
  for (const classes of [[states[0]], [states[1]], states]) {
    states.forEach((name) => document.body.classList.toggle(name, classes.includes(name)));
    shell.classList.remove('is-minimized');
    assert.notEqual(minHeight(shell), null);
    assert.ok(parseFloat(minHeight(document.body)) >= 385);
    shell.classList.add('is-minimized');
    assert.equal(minHeight(shell), null, classes.join(' + '));
    assert.equal(parseFloat(minHeight(document.body)), 0, classes.join(' + '));
  }
});
