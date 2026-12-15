// 同窗（桌面端把聊天页叠在形象窗里）时，聊天页里按「独立窗口」写的几段要让开。
// 把源码里的函数原样抽出来跑。
const fs = require('fs');
const path = require('path');
const vm = require('vm');
const assert = require('node:assert/strict');

const root = path.resolve(__dirname, '../..');
const read = (file) => fs.readFileSync(path.join(root, file), 'utf8').replace(/\r\n/g, '\n');
const CHAT = read('templates/chat.html');
const DRAG = read('static/app/app-react-chat-window/resize-drag-and-api.js');
const PREVIEW = read('static/app/app-react-chat-window/minimized-message-preview.js');

function slice(source, from, to) {
  const start = source.indexOf(from);
  const end = source.indexOf(to, start + from.length);
  assert.ok(start >= 0 && end > start, `block not found: ${from}`);
  return source.slice(start, end);
}

const HELPER = slice(CHAT, '        function isSameWindowChat() {', '        var box = document.getElementById');

function windowFor(sameWindow) {
  return sameWindow ? { __NEKO_SAME_WINDOW_CHAT__: { enabled: true } } : {};
}

function createHost({ mode = 'compact', refuses = false, animating = false, pending = null } = {}) {
  const host = {
    mode,
    animating,
    pending,
    calls: [],
    onModeChange() {},
    changeMode(next) {
      host.mode = next;
      host.onModeChange(next);
    },
    getChatSurfaceMode: () => host.mode,
    getPendingChatSurfaceMode: () => host.pending,
    // 和页面一样：动画没放完时先排着，再要回当前的模式就撤掉排着的。
    setChatSurfaceMode(next) {
      host.calls.push(next);
      if (refuses) return;
      if (host.animating) host.pending = next === host.mode ? null : next;
      else if (next !== host.mode) host.changeMode(next);
    },
    finishAnimation() {
      host.animating = false;
      if (host.pending) host.changeMode(host.pending);
      host.pending = null;
    },
  };
  return host;
}

function createGameContext(host, sameWindow = true) {
  let onModeChange;
  const context = {
    window: {
      ...windowFor(sameWindow),
      reactChatWindowHost: host,
      addEventListener: (type, fn) => { if (type === 'react-chat-window:chat-surface-mode-change') onModeChange = fn; },
    },
    W: { getBounds: () => { context.legacy += 1; return new Promise(() => {}); } },
    legacy: 0,
    _gameWindowActive: false,
    _gameMinimizeSnap: null,
    animating: false,
    collapsed: false,
  };
  host.onModeChange = (mode) => onModeChange({ detail: { mode } });
  vm.runInNewContext(HELPER + slice(CHAT, '        var _gameCollapsedSameWindowChat = false;', '        var _drawingGuessChatHiddenSnap = null;'), context);
  return {
    context,
    open(round = 'A') {
      context._gameWindowActive = true;
      context._gameRoundKey = round;
      context._gameMinimizeForGame();
    },
    close() { context._gameWindowActive = false; context._gameRestoreAfterGame(); },
  };
}

function testGameCollapsesAndReopensTheChatItself() {
  const opened = createHost();
  const game = createGameContext(opened);
  game.open();
  game.open();
  assert.deepEqual(opened.calls, ['minimized']);
  game.close();
  assert.deepEqual(opened.calls, ['minimized', 'compact']);
  assert.equal(game.context.legacy, 0, 'the 83px window path must not touch a hosted view');

  const alreadyBall = createHost({ mode: 'minimized' });
  const second = createGameContext(alreadyBall);
  second.open();
  second.close();
  assert.deepEqual(alreadyBall.calls, [], 'a chat the user had collapsed stays collapsed');

  const reopened = createHost();
  const third = createGameContext(reopened);
  third.open();
  reopened.changeMode('compact');
  // 断线重连：同一轮游戏又报了一遍「开着」。
  third.open();
  assert.deepEqual(reopened.calls, ['minimized'], 'the user opened it, a replayed notice must not fold it again');
  // 用户后来自己又收起来了：关游戏不替他打开。
  reopened.changeMode('minimized');
  third.close();
  assert.deepEqual(reopened.calls, ['minimized']);
  assert.equal(reopened.mode, 'minimized');
  // 下一轮游戏照常收放。
  reopened.changeMode('compact');
  third.open();
  third.close();
  assert.deepEqual(reopened.calls, ['minimized', 'minimized', 'compact']);

  const busy = createHost({ refuses: true });
  const fourth = createGameContext(busy);
  fourth.open();
  busy.mode = 'minimized';
  fourth.close();
  assert.deepEqual(busy.calls, ['minimized'], 'it refused to collapse; a later collapse is the user\'s own');

  // 断线期间 A 结束、B 开始：只收得到 B 的「开着」，没有 A 的关闭。
  const swapped = createHost();
  const switched = createGameContext(swapped);
  switched.open('A');
  swapped.changeMode('compact');
  switched.open('A');
  assert.equal(swapped.mode, 'compact');
  switched.open('B');
  assert.equal(swapped.mode, 'minimized', 'a new round folds the chat once');
  swapped.changeMode('compact');
  switched.open('B');
  assert.equal(swapped.mode, 'compact');
  // 局号读不到时，每次「开着」都算同一局。
  switched.close();
  switched.open('');
  swapped.changeMode('compact');
  switched.open('');
  assert.equal(swapped.mode, 'compact');

  // 条还在展开就打开了游戏：收起的请求先排着，放完动画才收，关游戏时照样放开。
  const unfolding = createHost({ animating: true });
  const fifth = createGameContext(unfolding);
  fifth.open();
  unfolding.finishAnimation();
  assert.equal(unfolding.mode, 'minimized');
  fifth.close();
  assert.equal(unfolding.mode, 'compact');

  // 动画没放完游戏就关了：排着的要撤掉，不能关了游戏才收起来。
  const brief = createHost({ animating: true });
  const sixth = createGameContext(brief);
  sixth.open();
  sixth.close();
  brief.finishAnimation();
  assert.equal(brief.mode, 'compact');

  // 排着的收起是用户自己点的：不算我们收的。
  const ownClick = createHost({ animating: true, pending: 'minimized' });
  const seventh = createGameContext(ownClick);
  seventh.open();
  ownClick.finishAnimation();
  seventh.close();
  assert.equal(ownClick.mode, 'minimized');
  assert.deepEqual(ownClick.calls, []);

  const separate = createGameContext(createHost(), false);
  separate.open();
  assert.equal(separate.context.legacy, 1, 'separate windows keep their own path');
}

function testHostedViewIsNotResizedOrSnappedByThePage() {
  for (const sameWindow of [true, false]) {
    const calls = [];
    const intervals = [];
    const context = {
      window: { ...windowFor(sameWindow), screenX: 10, screenY: 10 },
      document: { body: { matches: () => false } },
      W: { getBounds: () => ({ then: (fn) => fn({ x: 1, y: 2, width: 446, height: 74 }) }), setBounds: (...args) => calls.push(args) },
      collapsed: false, resizing: false, animating: false, _bouncing: false, _ballDragging: false,
      isReactElectronCollapsed: () => false,
      currentMinH: () => 385,
      ELECTRON_COLLAPSED_MAX_SIZE: 90,
      setInterval: (fn) => intervals.push(fn),
      checkBoundsAndSnap() {},
    };
    vm.runInNewContext(HELPER
      + slice(CHAT, '        function syncWindowToMinH() {', '        // body class 由 app-react-chat-window')
      + slice(CHAT, '        // 拖拽结束检测：轮询 screenX/screenY', "        console.log('[Chat Standalone] ready');"), context);
    context.syncWindowToMinH();
    assert.equal(calls.length, sameWindow ? 0 : 1, 'the compact bar must not be stretched to 385px');
    assert.equal(intervals.length, sameWindow ? 0 : 1, 'the host keeps the view on screen');
  }
}

function testDrawingGuessDoesNotWriteOldBoundsBack() {
  for (const sameWindow of [true, false]) {
    const calls = [];
    const context = {
      window: windowFor(sameWindow),
      W: { show() {}, setBounds: (...args) => calls.push(args) },
      _drawingGuessChatHideGeneration: 0,
      _drawingGuessChatHideActive: true,
      _drawingGuessChatHiddenSnap: { bounds: { x: 1, y: 2, width: 3, height: 4 }, wasVisible: false },
      _drawingGuessChatWasVisible: false,
      _gameRestoreAfterGame() {},
    };
    vm.runInNewContext(HELPER
      + slice(CHAT, '        function _restoreChatAfterDrawingGuess() {', "        window.addEventListener('neko-game-window-state-change'"), context);
    context._restoreChatAfterDrawingGuess();
    assert.equal(calls.length, sameWindow ? 0 : 1);
  }
}

function testLateViewportDoesNotPushTheBall() {
  for (const sameWindow of [true, false]) {
    let onResize;
    const shell = {
      style: { left: '150px', top: '180px' },
      getBoundingClientRect: () => ({ left: 150, top: 180, width: 58, height: 58 }),
    };
    const context = {
      window: { innerWidth: 92, innerHeight: 92, addEventListener: (_type, fn) => { onResize = fn; } },
      I: {
        minimized: true,
        isSameWindowChatHost: () => sameWindow,
        scheduleCompactMinimizeBallTracking() {},
        getOverlay: () => ({ hidden: false }),
        getShell: () => shell,
        isMobileWidth: () => false,
      },
    };
    vm.runInNewContext(slice(DRAG, "        window.addEventListener('resize', function () {\n            I.scheduleCompactMinimizeBallTracking();", "        window.addEventListener('localechange'"), context);
    onResize();
    // 视图刚为气泡撑大、球在 (150, 180)，92×92 的旧尺寸这时才到。
    assert.deepEqual([shell.style.left, shell.style.top], sameWindow ? ['150px', '180px'] : ['34px', '34px']);
  }
}

function createPreviewContext(sameWindow) {
  const calls = [];
  const context = {
    calls,
    I: { getSameWindowChatApi: () => (sameWindow ? {} : null) },
    view: { isOpen: () => context.open, preferredHeight: () => context.wanted },
    panel: { offsetHeight: 100, offsetWidth: 200 },
    placedPanelWidth: 200,
    open: true,
    wanted: 100,
    sameWindowViewportWait: null,
    SAME_WINDOW_PREVIEW_MAX_HEIGHT: 308,
    Math,
    settleSameWindowViewport: () => context.settles,
    settles: false,
    replaceOpenPreview: (reason) => calls.push(`replace:${reason}`),
    placePreview: () => calls.push('place'),
  };
  vm.runInNewContext(
    slice(PREVIEW, '    function onPreviewContentResize() {', '    function placePreview() {')
    + slice(PREVIEW, '    function onViewportResize() {', "    window.addEventListener('resize', onViewportResize);"),
    context,
  );
  return context;
}

function testBubbleMakesRoomBeforeItGrows() {
  const hosted = createPreviewContext(true);
  hosted.onPreviewContentResize();
  assert.deepEqual(hosted.calls, [], 'same height: the view is not opened up for nothing');
  hosted.wanted = 160;
  hosted.sameWindowViewportWait = {};
  hosted.onPreviewContentResize();
  assert.deepEqual(hosted.calls, [], 'already waiting for the viewport');
  hosted.sameWindowViewportWait = null;
  hosted.onPreviewContentResize();
  assert.deepEqual(hosted.calls.splice(0), ['replace:preview-layout']);
  // 字体晚到，一行字变宽了、高度没变：尾巴要重新对准球。
  hosted.wanted = 100;
  hosted.panel.offsetWidth = 230;
  hosted.onPreviewContentResize();
  assert.deepEqual(hosted.calls.splice(0), ['replace:preview-layout']);
  hosted.placedPanelWidth = 230;
  hosted.wanted = 900;
  hosted.panel.offsetHeight = 308;
  hosted.onPreviewContentResize();
  hosted.open = false;
  hosted.wanted = 160;
  hosted.onPreviewContentResize();
  assert.deepEqual(hosted.calls, [], 'a capped or closed bubble has nothing to do');

  const web = createPreviewContext(false);
  web.onPreviewContentResize();
  assert.deepEqual(web.calls, ['place']);
}

function testTightenedViewDoesNotMoveTheBubble() {
  const hosted = createPreviewContext(true);
  hosted.onViewportResize();
  assert.deepEqual(hosted.calls, []);
  const web = createPreviewContext(false);
  web.onViewportResize();
  assert.deepEqual(web.calls, ['place']);
}

function testRoundComesFromTheGameNotice() {
  for (const [detail, round] of [
    [{ action: 'opened', routeInstanceId: 'route-1', sessionId: 's' }, 'route-1'],
    [{ action: 'opened', sessionId: 's' }, 's'],
    [{ action: 'opened' }, ''],
  ]) {
    let onState;
    const seen = [];
    const context = {
      window: { addEventListener: (_type, fn) => { onState = fn; } },
      String,
      _isDrawingGuessGame: () => false,
      _gameMinimizeForGame: () => seen.push(context._gameRoundKey),
    };
    vm.runInNewContext(slice(CHAT, "        window.addEventListener('neko-game-window-state-change'", '        // Bootstrap reconciliation'), context);
    onState({ detail });
    assert.deepEqual(seen, [round]);
  }
}

testGameCollapsesAndReopensTheChatItself();
testRoundComesFromTheGameNotice();
testHostedViewIsNotResizedOrSnappedByThePage();
testDrawingGuessDoesNotWriteOldBoundsBack();
testLateViewportDoesNotPushTheBall();
testBubbleMakesRoomBeforeItGrows();
testTightenedViewDoesNotMoveTheBubble();
process.stdout.write('chat same-window runtime tests passed\n');
